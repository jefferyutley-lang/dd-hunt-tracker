"""Display "Hunt #" for hunts: 1 = the earliest hunt, then chronological.

The database id is NOT changed. Test data used the early ids, so the first real hunt can be
id 41. Wherever a hunt's id is shown to users we show this computed number instead; the real
id stays the key for edits, deletes, pushes and push_events.

Order: hunt date, then created_at (when the report was saved), then id. Numbered from 1 over
ALL hunts, so filtering a page by season never renumbers anything.
"""
from __future__ import annotations

import pandas as pd

COLUMN = "hunt_no"


def _created_key(s: pd.Series) -> pd.Series:
    """created_at -> naive UTC timestamps (mixed offsets / missing values are fine)."""
    try:
        return pd.to_datetime(s, errors="coerce", utc=True, format="mixed").dt.tz_localize(None)
    except (TypeError, ValueError):
        return pd.to_datetime(s.astype(str), errors="coerce", utc=True).dt.tz_localize(None)


def hunt_number_map(df: pd.DataFrame) -> dict:
    """{real id: Hunt #} for every row of df (df must hold ALL hunts for global numbering)."""
    if df is None or len(df) == 0 or "id" not in df.columns:
        return {}
    d = pd.DataFrame({"id": df["id"].values})
    d["_date"] = pd.to_datetime(df["date"], errors="coerce").dt.tz_localize(None).values if isinstance(
        pd.to_datetime(df["date"], errors="coerce").dtype, pd.DatetimeTZDtype) else pd.to_datetime(df["date"], errors="coerce").values
    d["_created"] = (_created_key(df["created_at"]) if "created_at" in df.columns
                     else pd.Series(pd.NaT, index=df.index)).values
    d["_id"] = pd.to_numeric(df["id"], errors="coerce").values
    d = d.sort_values(["_date", "_created", "_id"], kind="mergesort", na_position="last")
    return {rid: n for n, rid in enumerate(d["id"].tolist(), start=1)}


def add_hunt_numbers(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of df with a hunt_no column (Hunt #)."""
    if df is None or len(df) == 0 or "id" not in df.columns:
        return df
    out = df.copy()
    m = hunt_number_map(out)
    out[COLUMN] = out["id"].map(m).astype(int)
    return out


def hunt_no(df: pd.DataFrame, hunt_id, default=None):
    """Hunt # for one real id, using a df that already has hunt_no (or computing it)."""
    if df is None or len(df) == 0 or "id" not in df.columns:
        return default
    if COLUMN not in df.columns:
        df = add_hunt_numbers(df)
    hit = df[df["id"] == hunt_id]
    if hit.empty:
        try:
            hit = df[df["id"].astype(str) == str(hunt_id)]
        except Exception:
            return default
    return int(hit[COLUMN].iloc[0]) if not hit.empty else default
