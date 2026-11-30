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


def best_hunt(df: pd.DataFrame) -> dict:
    """The single hunt row with the most ducks. Hunts are NEVER combined, even when the
    same blind was hunted twice on one date. Ties: most recent date, then higher id."""
    empty = {"best_hunt_ducks": 0, "best_hunt_location": "", "best_hunt_date": None, "best_hunt_id": None}
    if df is None or len(df) == 0:
        return empty
    d = _clean_dates(df)
    cols = [c for c in SPECIES_COLS.values() if c in d.columns]
    if d.empty or not cols:
        return empty
    d = d.copy()
    d["_ducks"] = d[cols].fillna(0).sum(axis=1).astype(int)
    d["_id"] = pd.to_numeric(d["id"], errors="coerce").fillna(-1) if "id" in d.columns else -1
    row = d.sort_values(["_ducks", "date", "_id"], ascending=[False, False, False]).iloc[0]
    return {
        "best_hunt_ducks": int(row["_ducks"]),
        "best_hunt_location": str(row.get("location") or "").strip(),
        "best_hunt_date": row["date"],
        "best_hunt_id": None if row["_id"] == -1 else int(row["_id"]),
    }


def best_hunt_caption(st: dict) -> str:
    """'South Block - Nov 27' (empty when there is no hunt)."""
    d = st.get("best_hunt_date")
    if d is None or not st.get("best_hunt_ducks"):
        return ""
    loc = st.get("best_hunt_location") or ""
    day = f"{d.strftime('%b')} {d.day}"
    return f"{loc} \u2014 {day}" if loc else day


def period_stats(df: pd.DataFrame) -> dict:
    """Club-level stats for a period, per hunting day (plus the single best hunt)."""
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
        **best_hunt(df),
    }


def season_label(d) -> str:
    """Duck season label for a date, e.g. 2026-11-29 -> '2026-2027' (same rule as the app)."""
    return f"{d.year}-{d.year + 1}" if d.month >= 9 else f"{d.year - 1}-{d.year}"


def today_summary(df: pd.DataFrame, today) -> dict:
    """Numbers for the Today section: today as ONE hunting day + season to date.
    No hunter names - only counts. `today` is the club-local date."""
    today = pd.Timestamp(today).normalize()
    season = season_label(today)
    empty = pd.DataFrame() if df is None else df
    if len(empty) and "season" in empty.columns:
        sdf = empty[empty["season"] == season]
    else:
        sdf = empty
    daily = daily_rollup(sdf) if len(sdf) else daily_rollup(pd.DataFrame())
    row = daily[daily["date"] == today]
    has = len(row) > 0
    r = row.iloc[0] if has else None
    stats = period_stats(sdf)
    return {
        "today": today, "season": season, "has_today": has,
        "today_ducks": int(r["ducks"]) if has else 0,
        "today_hunts": int(r["hunts"]) if has else 0,
        "today_locations": r["locations"] if has else "",
        "today_top_species": top_species_label(r) if has else "-",
        "season_total": stats["total"], "season_days": stats["days"], "season_avg": stats["avg_per_day"],
        "best_day": stats["best_day"], "best_date": stats["best_date"], "best_locations": stats["best_locations"],
        **{k: stats[k] for k in ("best_hunt_ducks", "best_hunt_location", "best_hunt_date", "best_hunt_id")},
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


# ---------------------------------------------------------------- harvest vs weather
# Weather is stored per hunt (free-text wind / river). These helpers parse it and roll it up.
# Counts and conditions only - no hunter names. Missing / unverified weather is FLAGGED and left out
# of the numbers instead of being guessed. The form's untouched default 50/35 is treated as unverified.
import re as _re

_DEFAULT_TEMPS = (50, 35)


def parse_wind(text) -> tuple:
    """'26 mph WSW' -> (26.0, 'WSW'); '10 SW' -> (10.0, 'SW'); blank -> (None, None)."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None, None
    t = str(text).strip()
    if not t or t in ("-", "—"):
        return None, None
    m = _re.search(r"(\d+(?:\.\d+)?)", t)
    d = _re.search(r"\b([NSEW]{1,3})\b", t.upper())
    return (float(m.group(1)) if m else None), (d.group(1) if d else None)


def parse_river_ft(text):
    """'7.4 ft' / 'Normal 7.2 ft - falling' -> 7.4 / 7.2; blank -> None."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    m = _re.search(r"(-?\d+(?:\.\d+)?)\s*(?:ft|feet|')?", str(text))
    return float(m.group(1)) if m else None


def _num(v):
    try:
        f = float(v)
        return None if pd.isna(f) else f
    except (TypeError, ValueError):
        return None


def weather_per_hunt(df: pd.DataFrame) -> pd.DataFrame:
    """One row per hunt: ducks + parsed weather + what is missing. Hunt ids only, no names."""
    cols = ["id", "date", "location", "ducks", "wind_text", "wind_mph", "wind_dir", "high", "low",
            "river_ft", "rain", "temps_ok", "wind_ok", "river_ok", "missing"]
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=cols)
    d = _clean_dates(df)
    rows = []
    sp_cols = [c for c in SPECIES_COLS.values() if c in d.columns]
    for _, r in d.iterrows():
        mph, wdir = parse_wind(r.get("wind"))
        hi, lo = _num(r.get("temp_high")), _num(r.get("temp_low"))
        temps_ok = hi is not None and lo is not None and (int(hi), int(lo)) != _DEFAULT_TEMPS
        river = parse_river_ft(r.get("river_level"))
        wind_ok = mph is not None
        miss = [n for n, ok in (("wind", wind_ok), ("high/low (default 50/35)", temps_ok), ("river", river is not None)) if not ok]
        rows.append({
            "id": r.get("id"), "date": r["date"], "location": str(r.get("location") or "").strip(),
            "ducks": int(sum(int(r.get(c) or 0) for c in sp_cols)),
            "wind_text": str(r.get("wind") or "").strip(), "wind_mph": mph, "wind_dir": wdir,
            "high": hi if temps_ok else None, "low": lo if temps_ok else None,
            "river_ft": river, "rain": _num(r.get("rainfall")),
            "temps_ok": temps_ok, "wind_ok": wind_ok, "river_ok": river is not None,
            "missing": ", ".join(miss),
        })
    return pd.DataFrame(rows, columns=cols).sort_values(["date", "id"]).reset_index(drop=True)


def _mean(s, digits=1):
    s = pd.to_numeric(s, errors="coerce").dropna()
    return round(float(s.mean()), digits) if len(s) else None


def weather_daily(df: pd.DataFrame) -> pd.DataFrame:
    """One row per hunting day: day ducks (all hunts) + that day's weather (average of the hunts that have it)."""
    cols = ["date", "locations", "hunts", "ducks", "high", "low", "wind_mph", "wind_dir", "river_ft", "rain", "missing"]
    h = weather_per_hunt(df)
    if h.empty:
        return pd.DataFrame(columns=cols)
    out = []
    for date_, g in h.groupby("date"):
        dirs = [x for x in g["wind_dir"] if isinstance(x, str) and x]
        miss = []
        if not g["temps_ok"].any():
            miss.append("high/low")
        if not g["wind_ok"].any():
            miss.append("wind")
        if not g["river_ok"].any():
            miss.append("river")
        out.append({
            "date": date_, "locations": ", ".join(dict.fromkeys(x for x in g["location"] if x)),
            "hunts": len(g), "ducks": int(g["ducks"].sum()),
            "high": _mean(g["high"]), "low": _mean(g["low"]), "wind_mph": _mean(g["wind_mph"]),
            "wind_dir": max(set(dirs), key=dirs.count) if dirs else None,
            "river_ft": _mean(g["river_ft"]), "rain": _mean(g["rain"], 2), "missing": ", ".join(miss),
        })
    return pd.DataFrame(out, columns=cols).sort_values("date").reset_index(drop=True)
