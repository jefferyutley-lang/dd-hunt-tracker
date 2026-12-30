#!/usr/bin/env python3
"""Backfill barometric pressure for DD Hunt Tracker.

DRY RUN BY DEFAULT: reads records, looks up pressure, and writes proposed values to CSV.
Nothing is written to the database unless --apply is given (and even then only pressure
columns that are still NULL are filled, plus hourly curve rows upserted).

Records: public.hunts, public.wildlife_surveys, public.season_daily_harvest.
Reading time: legal shooting time = 30 min before sunrise at the farm on the record's date.
Sources: Sikeston KSIK (Iowa Environmental Mesonet), fallback Open-Meteo pressure_msl.

No notifications are sent: this script never calls the push service.

Examples:
  python scripts/backfill_pressure.py --from-json records.json --out-dir ./out      # dry run from an export
  python scripts/backfill_pressure.py --out-dir ./out                               # dry run reading Supabase (read-only)
  python scripts/backfill_pressure.py --apply                                       # write (only after approval)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pressure as pm  # noqa: E402

TABLES = {
    "hunts": "date",
    "wildlife_surveys": "observed_at",
    "season_daily_harvest": "harvest_date",
}
OUT_COLUMNS = ["table", "id", "date", "shooting_time"] + pm.ALL_PRESSURE_COLUMNS + ["early", "curve_hours", "note"]


def load_records_json(path: str) -> dict[str, list[dict]]:
    d = json.loads(Path(path).read_text())
    return {t: list(d.get(t) or []) for t in TABLES}


def _client():
    from supabase import create_client
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if not url or not key:
        raise SystemExit("SUPABASE_URL / SUPABASE_KEY are not set; use --from-json for a dry run from an export.")
    return create_client(url, key)


def load_records_supabase() -> dict[str, list[dict]]:
    c = _client()
    out = {}
    for t, col in TABLES.items():
        out[t] = c.table(t).select("*").order(col).execute().data or []
    return out


def record_date(table: str, r: dict) -> date:
    col = TABLES[table]
    v = r.get(col) or (r.get("survey_date") if table == "wildlife_surveys" else None)
    return date.fromisoformat(str(v)[:10])


class Batch:
    """Fetch each source once for the whole date range, then look up per date."""

    def __init__(self, dates: list[date]):
        self.today = datetime.now(pm.CLUB_TZ).date()
        lo, hi = min(dates) - timedelta(days=4), min(max(dates) + timedelta(days=2), self.today)
        self.sunrises = pm.fetch_sunrises(lo, hi, self.today)
        start = datetime.combine(lo, datetime.min.time(), tzinfo=pm.CLUB_TZ)
        end = datetime.combine(hi + timedelta(days=1), datetime.min.time(), tzinfo=pm.CLUB_TZ)
        self.iem = pm.fetch_iem(start, end)
        self.om = pm.fetch_open_meteo(start, end, self.today)
        self.cache: dict[date, dict | None] = {}

    def get(self, d: date):
        if d not in self.cache:
            self.cache[d] = pm.lookup_pressure_full(d, sunrises=self.sunrises, iem=self.iem, om=self.om)
        return self.cache[d]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-json", help="records export {hunts:[...], wildlife_surveys:[...], season_daily_harvest:[...]}")
    ap.add_argument("--out-dir", default=".", help="where to write the dry-run CSVs")
    ap.add_argument("--apply", action="store_true", help="write to Supabase (default: dry run, no writes)")
    args = ap.parse_args(argv)

    recs = load_records_json(args.from_json) if args.from_json else load_records_supabase()
    dates = sorted({record_date(t, r) for t in TABLES for r in recs[t]})
    if not dates:
        print("No records.")
        return 0
    batch = Batch(dates)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    proposed = []
    hourly: dict[tuple[str, str], dict] = {}
    for t in TABLES:
        for r in recs[t]:
            d = record_date(t, r)
            res = batch.get(d)
            row = {"table": t, "id": r.get("id"), "date": d.isoformat()}
            existing = r.get("pressure_inhg")
            if existing is not None:
                row.update({c: r.get(c) for c in pm.ALL_PRESSURE_COLUMNS})
                row["note"] = "already has pressure; left unchanged"
            elif res:
                row.update(pm.db_fields_full(res))
                row["shooting_time"] = res.get("target_time")
                row["early"] = res.get("early")
                row["curve_hours"] = len(res.get("curve") or [])
                row["note"] = ""
                for cr in pm.curve_rows_iso(res):
                    hourly[(cr["observed_at"], cr["source"])] = cr
            else:
                row.update(pm.db_fields_full(None))
                row["note"] = "no pressure from Sikeston or Open-Meteo"
            proposed.append(row)

    p_csv = out_dir / "pressure_backfill_dry_run.csv"
    with p_csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=OUT_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for row in proposed:
            w.writerow(row)
    h_csv = out_dir / "pressure_hourly_dry_run.csv"
    with h_csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["observed_at", "pressure_inhg", "source"])
        w.writeheader()
        for k in sorted(hourly, key=lambda k: (k[0], k[1])):
            w.writerow(hourly[k])

    by_src: dict[str, int] = {}
    blanks = 0
    for row in proposed:
        s = row.get("pressure_source") or "(blank)"
        by_src[s] = by_src.get(s, 0) + 1
        blanks += row.get("pressure_inhg") is None
    print(f"{'DRY RUN - nothing written. ' if not args.apply else ''}records: {len(proposed)}; by source: {by_src}; blank: {blanks}")
    print(f"hourly rows: {len(hourly)}")
    print(f"wrote {p_csv}\nwrote {h_csv}")

    if args.apply:
        c = _client()
        n = 0
        for row in proposed:
            if row.get("pressure_inhg") is None or row.get("note", "").startswith("already"):
                continue
            upd = {col: row.get(col) for col in pm.ALL_PRESSURE_COLUMNS}
            c.table(row["table"]).update(upd).eq("id", row["id"]).is_("pressure_inhg", "null").execute()
            n += 1
        if hourly:
            c.table("pressure_hourly").upsert(list(hourly.values()), on_conflict="observed_at,source").execute()
        print(f"applied pressure to {n} records and upserted {len(hourly)} hourly rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
