"""Run: python -m pytest tests/test_pressure_analytics.py"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pressure_analytics as pa  # noqa: E402


def days():
    return pd.DataFrame({
        "season": ["2025-26"] * 4 + ["2026-27"] * 3,
        "date": pd.to_datetime(["2025-11-22", "2025-11-23", "2025-11-28", "2025-11-29",
                                "2026-11-21", "2026-11-22", "2026-11-27"]),
        "birds": [16, 30, 18, 46, 19, 20, 5],
        "pressure": [30.0, 30.1, 29.9, 30.2, 30.1, 29.9, 29.8],
        "pressure_phase": ["Falling", "Rising", "Peak", "Rising", "Falling", "Bottom", "Pending"],
    })


def test_by_phase_counts_days_and_skips_pending():
    bp = pa.by_phase(days(), "birds")
    assert set(bp["Phase"].astype(str)) == {"Falling", "Rising", "Peak", "Bottom"}
    assert int(bp["Days"].sum()) == 6
    r = bp[bp["Phase"].astype(str) == "Rising"].iloc[0]
    assert r["Days"] == 2 and r["Avg birds / day"] == 38.0


def test_good_vs_slow_uses_season_average():
    gs = pa.good_vs_slow(days())
    assert int(gs["Good days"].sum() + gs["Slow days"].sum()) == 6
    rising = gs[gs["Phase"] == "Rising"].iloc[0]
    assert rising["Good days"] == 2


def test_daily_from_hunts_averages_pressure_per_day():
    h = pd.DataFrame({"id": [1, 2, 3], "date": ["2026-11-28", "2026-11-28", "2026-11-29"],
                      "mallard_count": [3, 4, 2], "pressure_inhg": [29.8, 29.9, 30.0],
                      "pressure_phase": ["Steady", "Steady", "Bottom"], "pressure_trend": ["Steady"] * 3})
    d = pa.pressure_daily_from_hunts(h)
    assert len(d) == 2
    first = d[d["date"] == pd.Timestamp("2026-11-28")].iloc[0]
    assert first["ducks"] == 7 and first["pressure"] == 29.85 and first["pressure_phase"] == "Steady"


def test_no_hunter_names_in_outputs():
    for df in (pa.by_phase(days(), "birds"), pa.by_phase_season(days()), pa.good_vs_slow(days())):
        assert not any("hunter" in str(c).lower() for c in df.columns)
