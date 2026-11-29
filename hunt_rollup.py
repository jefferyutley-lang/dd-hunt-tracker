"""
Per-day rollups for DD Hunt Tracker.

A club "hunting day" is one calendar date, no matter how many hunts (blinds /
locations) were logged that date. Every club-level rollup in the app and in
reports.py goes through this module so the math lives in one place.

Hunt rows stay per hunt (Hunt History, edit/delete, hunt log, eBird). Only the
rollups (cards, trends, pivots, reports) are per day.

Rules:
- Ducks / species: summed over all hunts on the date.
- Locations: unique names for the date, joined.
- Hunters: only a COUNT is produced. Distinct hunters per date (a person on two
  hunts the same day counts once). No per-person statistics are computed here.
- Weather, river, notes stay on the individual hunt rows.

Pure pandas, no Streamlit, no database access.
"""
from __future__ import annotations

import pandas as pd

SPECIES = ["Mallard", "Gadwall", "Teal", "Pintail", "Wood Duck",
           "Widgeon", "Shoveler", "Canvasback", "Redhead", "Divers", "Geese"]
SPECIES_COLS = {sp: sp.lower().replace(" ", "_") + "_count" for sp in SPECIES}

DAILY_COLUMNS = ["date", "season", "hunts", "locations", "hunter_count", "ducks"] + list(SPECIES_COLS.values())


def parse_hunters(raw) -> list[str]:
    """Names on one hunt record (newline or ' | ' separated, or a list)."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    if isinstance(raw, list):
        return [str(h).strip() for h in raw if str(h).strip()]
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    parts = text.split("\n") if "\n" in text else (text.split(" | ") if " | " in text else [text])
    return [p.strip() for p in parts if p.strip()]


def _key(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def distinct_hunter_count(raw_values) -> int:
    """Distinct people across several hunt records (case/space-insensitive)."""
    seen = set()
    for raw in raw_values:
        for n in parse_hunters(raw):
            seen.add(_key(n))
    return len(seen)


def _clean_dates(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    return d.dropna(subset=["date"])


def _row_ducks(d: pd.DataFrame) -> pd.Series:
    if "daily_total" in d.columns:
        return d["daily_total"].fillna(0).astype(int)
    cols = [c for c in SPECIES_COLS.values() if c in d.columns]
    return d[cols].fillna(0).sum(axis=1).astype(int)


def daily_rollup(df: pd.DataFrame) -> pd.DataFrame:
    """One row per hunting date, oldest first.

    Columns: date, season, hunts, locations, hunter_count, ducks, <species>_count...
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=DAILY_COLUMNS)
    d = _clean_dates(df)
    if d.empty:
        return pd.DataFrame(columns=DAILY_COLUMNS)
    d["_ducks"] = _row_ducks(d)
    if "id" in d.columns:
        d = d.sort_values(["date", "id"])
    else:
        d = d.sort_values("date")
    sp_cols = [c for c in SPECIES_COLS.values() if c in d.columns]
    rows = []
    for day, g in d.groupby("date", sort=True):
        locs = []
        for loc in g["location"].fillna("").astype(str) if "location" in g.columns else []:
            loc = loc.strip()
            if loc and loc not in locs:
                locs.append(loc)
        season = None
        if "season" in g.columns:
            s = g["season"].dropna()
            season = s.iloc[0] if len(s) else None
        row = {
            "date": day,
            "season": season,
            "hunts": int(len(g)),
            "locations": ", ".join(locs) if locs else "-",
            "hunter_count": distinct_hunter_count(g["hunters"]) if "hunters" in g.columns else 0,
            "ducks": int(g["_ducks"].sum()),
        }
        for c in SPECIES_COLS.values():
            row[c] = int(g[c].fillna(0).sum()) if c in sp_cols else 0
        rows.append(row)
    return pd.DataFrame(rows, columns=DAILY_COLUMNS)


def _avg_per_hunter_day(daily: pd.DataFrame):
    """Birds per hunter-day, using only days that listed at least one hunter."""
    listed = daily[daily["hunter_count"] > 0]
    hd = int(listed["hunter_count"].sum())
    return round(float(listed["ducks"].sum()) / hd, 2) if hd else None


def period_stats(df: pd.DataFrame) -> dict:
    """Club-level stats for a period, per hunting day."""
    daily = daily_rollup(df)
    days = len(daily)
    ducks = int(daily["ducks"].sum()) if days else 0
    if days:
        best_row = daily.sort_values(["ducks", "date"], ascending=[False, False]).iloc[0]
        best, best_date = int(best_row["ducks"]), best_row["date"]
        best_locs = best_row["locations"]
    else:
        best, best_date, best_locs = 0, None, ""
    return {
        "total": ducks,
        "days": days,
        "hunts": int(len(df)) if df is not None else 0,
        "avg_per_day": round(ducks / days, 1) if days else 0,
        "best_day": best,
        "best_date": best_date,
        "best_locations": best_locs,
        "hunter_days": int(daily["hunter_count"].sum()) if days else 0,
        "avg_per_hunter_day": _avg_per_hunter_day(daily) if days else None,
    }


def species_totals(df: pd.DataFrame) -> dict:
    """Species totals (sum of every hunt - identical per hunt or per day)."""
    if df is None or df.empty:
        return {sp: 0 for sp in SPECIES}
    return {sp: int(df[SPECIES_COLS[sp]].fillna(0).sum()) if SPECIES_COLS[sp] in df.columns else 0 for sp in SPECIES}


def top_species_label(row) -> str:
    best, cnt = "", 0
    for sp in SPECIES:
        v = row.get(SPECIES_COLS[sp], 0) or 0
        if v > cnt:
            best, cnt = sp, v
    return f"{best} {int(cnt)}" if cnt else "-"


def recent_days(daily: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    return daily.sort_values("date", ascending=False).head(n)


def top_days(daily: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    return daily.sort_values(["ducks", "date"], ascending=[False, False]).head(n)


def weekly_rollup(daily: pd.DataFrame) -> pd.DataFrame:
    """Ducks and days hunted per Monday-start week."""
    if daily is None or daily.empty:
        return pd.DataFrame(columns=["week_start", "Week", "ducks", "days"])
    d = daily.copy()
    d["week_start"] = d["date"] - pd.to_timedelta(d["date"].dt.dayofweek, unit="D")
    w = d.groupby("week_start").agg(ducks=("ducks", "sum"), days=("date", "nunique")).reset_index().sort_values("week_start")
    w["Week"] = w["week_start"].dt.strftime("Week of %b %d")
    return w[["week_start", "Week", "ducks", "days"]]


PIVOT_COLUMNS = ["Days Hunted", "Hunts", "Ducks", "Hunter-Days", "Birds / Hunter-Day", "Avg Birds / Day"]


def _pivot_row(ducks: int, days: int, hunts: int, hunter_days: int, listed_ducks: int) -> dict:
    return {
        "Days Hunted": days,
        "Hunts": hunts,
        "Ducks": ducks,
        "Hunter-Days": hunter_days,
        "Birds / Hunter-Day": round(listed_ducks / hunter_days, 2) if hunter_days else None,
        "Avg Birds / Day": round(ducks / days, 1) if days else None,
    }


def location_pivot(df: pd.DataFrame) -> pd.DataFrame:
    """Per location: days hunted = distinct DATES at that location.

    Hunter-days = distinct hunters per (date, location), summed. A hunter at two
    blinds on one date counts once at each blind here, but once in the day total.
    """
    cols = ["Location"] + PIVOT_COLUMNS
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    d = _clean_dates(df)
    d["_ducks"] = _row_ducks(d)
    d["_loc"] = d["location"].fillna("").astype(str).str.strip().replace("", "-")
    out = []
    for loc, g in d.groupby("_loc"):
        hd = listed = 0
        for _, gd in g.groupby("date"):
            n = distinct_hunter_count(gd["hunters"]) if "hunters" in gd.columns else 0
            hd += n
            if n:
                listed += int(gd["_ducks"].sum())
        out.append({"Location": loc, **_pivot_row(int(g["_ducks"].sum()), int(g["date"].nunique()), int(len(g)), hd, listed)})
    res = pd.DataFrame(out, columns=cols)
    return res.sort_values(["Ducks", "Location"], ascending=[False, True]).reset_index(drop=True)


def season_pivot(df: pd.DataFrame) -> pd.DataFrame:
    cols = ["Season"] + PIVOT_COLUMNS
    daily = daily_rollup(df)
    if daily.empty:
        return pd.DataFrame(columns=cols)
    out = []
    for sea, g in daily.assign(season=daily["season"].fillna("-")).groupby("season"):
        listed = g[g["hunter_count"] > 0]
        out.append({"Season": sea, **_pivot_row(int(g["ducks"].sum()), int(len(g)), int(g["hunts"].sum()),
                                                  int(g["hunter_count"].sum()), int(listed["ducks"].sum()))})
    res = pd.DataFrame(out, columns=cols)
    return res.sort_values("Season", ascending=False).reset_index(drop=True)
