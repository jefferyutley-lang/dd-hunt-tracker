"""Per-day rollup checks. Run: python tests/test_hunt_rollup.py (or pytest)."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hunt_rollup as hr  # noqa: E402


def _hunt(i, date, loc, hunters, **sp):
    row = {"id": i, "date": pd.Timestamp(date), "location": loc, "hunters": hunters, "season": "2026-2027"}
    for c in hr.SPECIES_COLS.values():
        row[c] = 0
    for k, v in sp.items():
        row[k + "_count"] = v
    row["daily_total"] = sum(row[c] for c in hr.SPECIES_COLS.values())
    return row


LIVE_LIKE = pd.DataFrame([
    _hunt(41, "2026-11-21", "South Block", "Caleb\nRiver\nHank\nJack\nHey man\nTripp\nHudson", mallard=4, wood_duck=11, shoveler=1, divers=3),
    _hunt(40, "2026-11-22", "South Block", "River Penick\nCaleb Utley\nHank Violet\nJack Holloway\nHayden Owen\nHudson Day", gadwall=1, wood_duck=18, shoveler=1),
    _hunt(42, "2026-11-27", "South Block", "KP\nAdam\nJosh\nJustin\nCarson\nAndrew\nHarry\nRiver", mallard=7, gadwall=16, teal=5, pintail=1, wood_duck=15, divers=2),
    _hunt(43, "2026-11-28", "South Block", "Andrew\nHarry\nJosh\nJustin\nCarson", mallard=2, gadwall=5, teal=2, wood_duck=7),
    _hunt(44, "2026-11-28", "Bar Pit", "Jeff Utley\nCaleb Utley\nKyle Penick\nRiver Penick\nMcGuire Perkins\nMartin Perkins\nAdam Haley", mallard=6, gadwall=17, teal=9, wood_duck=2),
])


def test_live_like_numbers():
    s = hr.period_stats(LIVE_LIKE)
    assert s["total"] == 135
    assert s["days"] == 4 and s["hunts"] == 5
    assert s["avg_per_day"] == 33.8
    assert s["best_day"] == 50 and s["best_date"] == pd.Timestamp("2026-11-28")
    assert s["hunter_days"] == 7 + 6 + 8 + 12
    assert s["avg_per_hunter_day"] == round(135 / 33, 2)
    d = hr.daily_rollup(LIVE_LIKE)
    assert list(d["ducks"]) == [19, 20, 46, 50]
    assert d.iloc[-1]["locations"] == "South Block, Bar Pit" and d.iloc[-1]["hunts"] == 2


def test_person_on_two_hunts_same_day_counts_once():
    df = pd.DataFrame([
        _hunt(1, "2026-12-01", "South Block", "Sam\nPat\nLee", mallard=10),
        _hunt(2, "2026-12-01", "Bar Pit", "sam \nPat\nKim", teal=8),   # Sam/Pat repeat (case/space-insensitive)
        _hunt(3, "2026-12-02", "Money", "Sam\nLee", wood_duck=6),
    ])
    d = hr.daily_rollup(df)
    assert list(d["hunter_count"]) == [4, 2]           # Sam, Pat, Lee, Kim = 4 on day 1
    s = hr.period_stats(df)
    assert s["days"] == 2 and s["hunts"] == 3 and s["total"] == 24
    assert s["hunter_days"] == 6 and s["avg_per_hunter_day"] == 4.0
    assert s["best_day"] == 18 and s["avg_per_day"] == 12.0
    loc = hr.location_pivot(df).set_index("Location")
    assert loc.loc["South Block", "Days Hunted"] == 1 and loc.loc["Bar Pit", "Days Hunted"] == 1
    assert loc["Days Hunted"].sum() == 3               # location days overlap; season days do not
    assert hr.season_pivot(df).iloc[0]["Days Hunted"] == 2
    w = hr.weekly_rollup(d)
    assert int(w["days"].sum()) == 2 and int(w["ducks"].sum()) == 24


def test_location_days_are_distinct_dates():
    df = pd.DataFrame([
        _hunt(1, "2026-12-01", "Money", "A", mallard=1),
        _hunt(2, "2026-12-01", "Money", "B", mallard=2),   # same blind twice in one day
    ])
    loc = hr.location_pivot(df)
    assert int(loc.iloc[0]["Days Hunted"]) == 1 and int(loc.iloc[0]["Hunts"]) == 2


def test_empty_and_no_hunters():
    assert hr.period_stats(pd.DataFrame())["days"] == 0
    df = pd.DataFrame([_hunt(1, "2026-12-01", "Money", "", mallard=5)])
    s = hr.period_stats(df)
    assert s["total"] == 5 and s["days"] == 1 and s["avg_per_hunter_day"] is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
