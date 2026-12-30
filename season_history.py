"""Season history + year-over-year comparison for DD Hunt Tracker.

Past seasons that were kept as daily club totals (no locations, no hunters) live in
public.season_daily_harvest (SQLite fallback: season_daily_harvest). They are NOT in
public.hunts, so they never affect Hunt # numbering, push notifications, the hunt log
or per-hunt stats.

Comparisons are per hunting DAY (one calendar date = one day, however many blinds were
hunted). "Birds" = ducks + geese, the same way the app's daily totals count them, so a
season's "year total" (2025-26: 794 ducks + 5 geese = 799) lines up with the app.

Pure pandas, no Streamlit, no database access. No hunter names anywhere.
"""
from __future__ import annotations

import pandas as pd

import hunt_rollup as hr

DAY_COLUMNS = ["season", "date", "ducks", "geese", "geese_species", "birds", "youth", "corp", "note",
               "high", "low", "wind_mph", "wind_dir", "river_ft", "rain"]
PRESSURE_DAY_COLUMNS = ["pressure", "pressure_trend", "pressure_change_24h", "pressure_phase"]

SHORT_LABEL = {"2025-2026": "2025-26", "2026-2027": "2026-27", "2027-2028": "2027-28"}


def short_season(label) -> str:
    """'2026-2027' -> '2026-27'; '2025-26' stays."""
    s = str(label or "")
    return SHORT_LABEL.get(s, s)


def season_start_year(label) -> int | None:
    try:
        return int(str(label)[:4])
    except (TypeError, ValueError):
        return None


def _b(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "t", "true", "yes")
    if v is None:
        return False
    try:
        if pd.isna(v):
            return False
    except (TypeError, ValueError):
        pass
    return bool(v)


def history_days(hist: pd.DataFrame) -> pd.DataFrame:
    """season_daily_harvest rows -> one row per day in DAY_COLUMNS."""
    if hist is None or len(hist) == 0:
        return pd.DataFrame(columns=DAY_COLUMNS)
    h = hist.copy()
    out = pd.DataFrame(index=h.index)
    out["season"] = h["season"].map(short_season)
    out["date"] = pd.to_datetime(h["harvest_date"], errors="coerce").dt.normalize()
    out["ducks"] = pd.to_numeric(h["ducks"], errors="coerce").fillna(0).astype(int)
    out["geese"] = pd.to_numeric(h["geese"], errors="coerce").fillna(0).astype(int) if "geese" in h.columns else 0
    out["geese_species"] = h["geese_species"].fillna("").astype(str) if "geese_species" in h.columns else ""
    out["birds"] = out["ducks"] + out["geese"]
    out["youth"] = h["youth"].map(_b) if "youth" in h.columns else False
    out["corp"] = h["corp"].map(_b) if "corp" in h.columns else False
    out["note"] = h["note"].fillna("").astype(str) if "note" in h.columns else ""
    out["high"] = pd.to_numeric(h["high_temp"], errors="coerce") if "high_temp" in h.columns else None
    out["low"] = pd.to_numeric(h["low_temp"], errors="coerce") if "low_temp" in h.columns else None
    out["wind_mph"] = pd.to_numeric(h["wind_mph"], errors="coerce") if "wind_mph" in h.columns else None
    out["wind_dir"] = h["wind_dir"] if "wind_dir" in h.columns else None
    out["river_ft"] = pd.to_numeric(h["river_ft"], errors="coerce") if "river_ft" in h.columns else None
    out["rain"] = pd.to_numeric(h["rainfall"], errors="coerce") if "rainfall" in h.columns else None
    return out.dropna(subset=["date"]).sort_values(["season", "date"]).reset_index(drop=True)[DAY_COLUMNS]


def hunts_days(hunts: pd.DataFrame) -> pd.DataFrame:
    """App hunts (get_all_hunts_df shape) -> one row per hunting day per season in DAY_COLUMNS."""
    if hunts is None or len(hunts) == 0:
        return pd.DataFrame(columns=DAY_COLUMNS)
    daily = hr.daily_rollup(hunts)
    wx = hr.weather_daily(hunts)
    d = daily[["date", "season", "ducks"]].copy()
    d["geese"] = daily["geese_count"].fillna(0).astype(int) if "geese_count" in daily.columns else 0
    # daily_rollup "ducks" is the hunt total of every species column, geese included
    d["birds"] = d["ducks"].astype(int)
    d["ducks"] = d["birds"] - d["geese"]
    d = d.merge(wx[["date", "high", "low", "wind_mph", "wind_dir", "river_ft", "rain"]], on="date", how="left")
    d["season"] = [short_season(s) if isinstance(s, str) and s else short_season(hr.season_label(dt))
                   for s, dt in zip(d["season"], d["date"])]
    notes = hunts.copy()
    notes["date"] = pd.to_datetime(notes["date"], errors="coerce").dt.normalize()
    youth_dates = set()
    if "notes" in notes.columns:
        youth_dates = set(notes.loc[notes["notes"].fillna("").astype(str).str.contains("youth", case=False), "date"])
    d["geese_species"] = ""
    d["youth"] = d["date"].isin(youth_dates)
    d["corp"] = False
    # short day notes for the Season over Season view: skip youth remarks (shown as the Youth flag)
    day_notes = {}
    if "notes" in notes.columns:
        for dt, txt in zip(notes["date"], notes["notes"].fillna("").astype(str)):
            txt = txt.strip()
            if txt and "youth" not in txt.lower():
                day_notes.setdefault(dt, [])
                if txt not in day_notes[dt]:
                    day_notes[dt].append(txt)
    d["note"] = ["; ".join(day_notes.get(dt, [])) for dt in d["date"]]
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    return d.sort_values(["season", "date"]).reset_index(drop=True)[DAY_COLUMNS]


def all_season_days(hunts: pd.DataFrame, hist: pd.DataFrame) -> pd.DataFrame:
    """History days + hunt days. If a season exists in both, the hunt rows win."""
    a = hunts_days(hunts)
    b = history_days(hist)
    if not a.empty and not b.empty:
        b = b[~b["season"].isin(set(a["season"]))]
    parts = [x for x in (a, b) if not x.empty]
    out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=DAY_COLUMNS)
    return out.sort_values(["season", "date"]).reset_index(drop=True)


def regular_days(days: pd.DataFrame) -> pd.DataFrame:
    """Days that count as hunting days: youth season days are left out (Jeff's note counts regular-season days)."""
    if days is None or days.empty or "youth" not in days.columns:
        return days
    return days[~days["youth"].map(_b)]


def season_summary(days: pd.DataFrame) -> dict:
    """Birds include youth birds and geese; days hunted and avg/day count regular-season days only."""
    if days is None or days.empty:
        return {"birds": 0, "ducks": 0, "geese": 0, "days": 0, "youth_days": 0, "avg": 0.0, "best": 0, "best_date": None}
    best = days.sort_values(["birds", "date"], ascending=[False, False]).iloc[0]
    birds = int(days["birds"].sum())
    n = int(len(regular_days(days)))
    return {"birds": birds, "ducks": int(days["ducks"].sum()), "geese": int(days["geese"].sum()),
            "days": n, "youth_days": int(len(days)) - n, "avg": round(birds / n, 1) if n else 0.0,
            "best": int(best["birds"]), "best_date": best["date"]}


def season_day_index(d, season: str) -> int:
    """Days since Nov 1 of the season's first year (calendar alignment across seasons)."""
    y = season_start_year(season)
    return int((pd.Timestamp(d).normalize() - pd.Timestamp(year=y, month=11, day=1)).days)


def cumulative(days: pd.DataFrame) -> pd.DataFrame:
    d = days.sort_values("date").copy()
    d["cum"] = d["birds"].cumsum()
    d["idx"] = [season_day_index(x, s) for x, s in zip(d["date"], d["season"])]
    return d


def through_same_date(days: pd.DataFrame, season: str, as_of) -> dict:
    """Season totals through the same calendar point as as_of (month/day), e.g. last season through Dec 15."""
    s = days[days["season"] == season]
    as_of = pd.Timestamp(as_of)
    y = season_start_year(season)
    cutoff_year = y if as_of.month >= 7 else y + 1
    try:
        cutoff = pd.Timestamp(year=cutoff_year, month=as_of.month, day=as_of.day)
    except ValueError:
        cutoff = pd.Timestamp(year=cutoff_year, month=as_of.month, day=28)
    part = s[s["date"] <= cutoff]
    reg = regular_days(part)
    return {"birds": int(part["birds"].sum()), "ducks": int(part["ducks"].sum()),
            "days": int(len(reg)), "youth_days": int(len(part)) - int(len(reg)), "cutoff": cutoff}


MONTHS = [(11, "Nov"), (12, "Dec"), (1, "Jan")]


def monthly(days: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for season, g in days.groupby("season"):
        for m, name in MONTHS:
            rows.append({"Season": season, "Month": name, "Birds": int(g.loc[g["date"].dt.month == m, "birds"].sum())})
    return pd.DataFrame(rows, columns=["Season", "Month", "Birds"])


DIR8 = {"N": "N", "NNE": "N", "NE": "NE", "ENE": "E", "E": "E", "ESE": "E", "SE": "SE", "SSE": "S",
        "S": "S", "SSW": "S", "SW": "SW", "WSW": "W", "W": "W", "WNW": "W", "NW": "NW", "NNW": "N"}
DIR8_ORDER = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def by_wind_direction(days: pd.DataFrame) -> pd.DataFrame:
    d = days.dropna(subset=["wind_dir"]).copy()
    d["Wind from"] = d["wind_dir"].map(lambda x: DIR8.get(str(x).upper()))
    d = d.dropna(subset=["Wind from"])
    if d.empty:
        return pd.DataFrame(columns=["Season", "Wind from", "Avg birds / day", "Days"])
    g = d.groupby(["season", "Wind from"]).agg(avg=("birds", "mean"), days=("birds", "size")).reset_index()
    g["avg"] = g["avg"].round(1)
    g = g.rename(columns={"season": "Season", "avg": "Avg birds / day", "days": "Days"})
    g["Wind from"] = pd.Categorical(g["Wind from"], DIR8_ORDER, ordered=True)
    return g.sort_values(["Wind from", "Season"]).reset_index(drop=True)


TEMP_BANDS = ["Below 32°", "32–44°", "45–59°", "60° and up"]


def temp_band(high) -> str | None:
    if high is None or pd.isna(high):
        return None
    h = float(high)
    if h < 32:
        return TEMP_BANDS[0]
    if h < 45:
        return TEMP_BANDS[1]
    if h < 60:
        return TEMP_BANDS[2]
    return TEMP_BANDS[3]


def by_temp_band(days: pd.DataFrame) -> pd.DataFrame:
    d = days.copy()
    d["High temp"] = d["high"].map(temp_band)
    d = d.dropna(subset=["High temp"])
    if d.empty:
        return pd.DataFrame(columns=["Season", "High temp", "Avg birds / day", "Days"])
    g = d.groupby(["season", "High temp"]).agg(avg=("birds", "mean"), days=("birds", "size")).reset_index()
    g["avg"] = g["avg"].round(1)
    g = g.rename(columns={"season": "Season", "avg": "Avg birds / day", "days": "Days"})
    g["High temp"] = pd.Categorical(g["High temp"], TEMP_BANDS, ordered=True)
    return g.sort_values(["High temp", "Season"]).reset_index(drop=True)
