"""Pressure analytics for DD Hunt Tracker (pure pandas, no Streamlit, no database).

Everything is per hunting DAY (all hunts that day combined). No hunter names anywhere.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

import pressure as pm

DAY_PRESSURE_COLUMNS = ["pressure", "pressure_trend", "pressure_change_24h", "pressure_change_3h",
                        "pressure_change_12h", "pressure_change_plus_4h", "pressure_low_48h_hours",
                        "pressure_high_48h_hours", "pressure_phase"]


def _n(v):
    return pm._num_or_none(v)


def _mode(values):
    vals = [v for v in values if isinstance(v, str) and v]
    return max(sorted(set(vals)), key=vals.count) if vals else None


def pressure_daily_from_hunts(hunts: pd.DataFrame) -> pd.DataFrame:
    """One row per hunting day: day ducks + that day's pressure (mean of hunts that have it)."""
    cols = ["date", "ducks", "hunts"] + DAY_PRESSURE_COLUMNS
    if hunts is None or len(hunts) == 0 or "date" not in hunts.columns:
        return pd.DataFrame(columns=cols)
    import hunt_rollup as hr
    d = hunts.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["date"])
    sp = [c for c in hr.SPECIES_COLS.values() if c in d.columns]
    d["_ducks"] = d[sp].apply(pd.to_numeric, errors="coerce").fillna(0).sum(axis=1) if sp else 0
    rows = []
    for day, g in d.groupby("date"):
        row = {"date": day, "ducks": int(g["_ducks"].sum()), "hunts": int(len(g))}
        for c in DAY_PRESSURE_COLUMNS:
            if c == "pressure":
                vals = [x for x in (_n(v) for v in g["pressure_inhg"]) if x is not None] if "pressure_inhg" in g.columns else []
                row[c] = round(sum(vals) / len(vals), 2) if vals else None
            elif c not in g.columns:
                row[c] = None
            elif c in ("pressure_trend", "pressure_phase"):
                row[c] = _mode(list(g[c]))
            else:
                vals = [x for x in (_n(v) for v in g[c]) if x is not None]
                src = "pressure_inhg"
                if c == "pressure":
                    vals = [x for x in (_n(v) for v in g.get(src, pd.Series(dtype=float))) if x is not None]
                row[c] = round(sum(vals) / len(vals), 2) if vals else None
        rows.append(row)
    return pd.DataFrame(rows, columns=cols).sort_values("date").reset_index(drop=True)


def season_days_with_pressure(days: pd.DataFrame, hunts: pd.DataFrame, hist: pd.DataFrame) -> pd.DataFrame:
    """Add per-day pressure columns to season_history day rows (history days carry their own columns)."""
    out = days.copy()
    if out.empty:
        for c in DAY_PRESSURE_COLUMNS:
            out[c] = None
        return out
    hp = pressure_daily_from_hunts(hunts)
    hmap = {r["date"]: r for _, r in hp.iterrows()} if not hp.empty else {}
    xmap = {}
    if hist is not None and len(hist) and "harvest_date" in hist.columns:
        for _, r in hist.iterrows():
            key = pd.to_datetime(r["harvest_date"], errors="coerce")
            if pd.notna(key):
                xmap[key.normalize()] = r
    for c in DAY_PRESSURE_COLUMNS:
        vals = []
        for _, r in out.iterrows():
            src_col = "pressure_inhg" if c == "pressure" else c
            v = None
            hr_ = hmap.get(r["date"])
            if hr_ is not None and c in hr_:
                v = hr_[c]
            if (v is None or (isinstance(v, float) and v != v)) and r["date"] in xmap:
                v = xmap[r["date"]].get(src_col)
            if c not in ("pressure_trend", "pressure_phase"):
                v = _n(v)
            elif not isinstance(v, str):
                v = None
            vals.append(v)
        out[c] = vals
    return out


def by_phase(days: pd.DataFrame, value_col: str = "ducks") -> pd.DataFrame:
    """Average birds per hunting day by swing phase, with day counts."""
    cols = ["Phase", "Avg birds / day", "Days"]
    if days is None or days.empty or "pressure_phase" not in days.columns:
        return pd.DataFrame(columns=cols)
    d = days[days["pressure_phase"].isin(pm.PHASES)].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    g = d.groupby("pressure_phase").agg(avg=(value_col, "mean"), n=(value_col, "size")).reset_index()
    g["avg"] = g["avg"].round(1)
    g = g.rename(columns={"pressure_phase": "Phase", "avg": "Avg birds / day", "n": "Days"})
    g["Phase"] = pd.Categorical(g["Phase"], pm.PHASES, ordered=True)
    return g.sort_values("Phase").reset_index(drop=True)[cols]


def by_phase_season(days: pd.DataFrame) -> pd.DataFrame:
    cols = ["Season", "Phase", "Avg birds / day", "Days"]
    if days is None or days.empty or "pressure_phase" not in days.columns:
        return pd.DataFrame(columns=cols)
    d = days[days["pressure_phase"].isin(pm.PHASES)].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    g = d.groupby(["season", "pressure_phase"]).agg(avg=("birds", "mean"), n=("birds", "size")).reset_index()
    g["avg"] = g["avg"].round(1)
    g = g.rename(columns={"season": "Season", "pressure_phase": "Phase", "avg": "Avg birds / day", "n": "Days"})
    g["Phase"] = pd.Categorical(g["Phase"], pm.PHASES, ordered=True)
    return g.sort_values(["Phase", "Season"]).reset_index(drop=True)[cols]


def good_vs_slow(days: pd.DataFrame, value_col: str = "birds", season_col: str = "season") -> pd.DataFrame:
    """Good day = at or above that season's average birds per hunting day; slow = below. Counts by phase."""
    cols = ["Phase", "Good days", "Slow days", "Good %"]
    if days is None or days.empty or "pressure_phase" not in days.columns:
        return pd.DataFrame(columns=cols)
    d = days[days["pressure_phase"].isin(pm.PHASES)].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    if season_col in d.columns:
        avg = d.groupby(season_col)[value_col].transform("mean")
    else:
        avg = d[value_col].mean()
    d["good"] = d[value_col] >= avg
    rows = []
    for ph in pm.PHASES:
        g = d[d["pressure_phase"] == ph]
        if g.empty:
            continue
        good = int(g["good"].sum())
        rows.append({"Phase": ph, "Good days": good, "Slow days": int(len(g)) - good,
                     "Good %": round(100.0 * good / len(g))})
    return pd.DataFrame(rows, columns=cols)


def curve_frame(rows: list[dict], target: datetime) -> pd.DataFrame:
    """Hourly rows -> DataFrame with hours relative to shooting time."""
    out = []
    for r in rows or []:
        try:
            t = datetime.fromisoformat(str(r["observed_at"]).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=pm.CLUB_TZ)
            v = float(r["pressure_inhg"])
        except Exception:
            continue
        out.append({"time": t.astimezone(pm.CLUB_TZ), "pressure": v, "source": r.get("source"),
                    "hours": round(pm._hours_between(t, target), 2)})
    df = pd.DataFrame(out, columns=["time", "pressure", "source", "hours"])
    return df.sort_values("time").reset_index(drop=True)


def pick_curve(rows: list[dict], preferred: str | None = None) -> list[dict]:
    """Use one source for a curve: the record's source if present, else Sikeston, else Open-Meteo."""
    if not rows:
        return []
    by = {}
    for r in rows:
        by.setdefault(r.get("source"), []).append(r)
    for s in (preferred, pm.STATION_LABEL, pm.OPEN_METEO_LABEL):
        if s and s in by:
            return by[s]
    return next(iter(by.values()))
