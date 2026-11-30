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


def test_best_hunt_is_single_hunt_not_day():
    s = hr.period_stats(LIVE_LIKE)
    # Best DAY is Nov 28 (50 = 16 + 34 across two blinds); best HUNT is Nov 27 South Block (46)
    assert s["best_day"] == 50
    assert s["best_hunt_ducks"] == 46 and s["best_hunt_location"] == "South Block"
    assert s["best_hunt_date"] == pd.Timestamp("2026-11-27")
    assert hr.best_hunt_caption(s) == "South Block \u2014 Nov 27"


def test_best_hunt_same_blind_twice_same_day_not_combined():
    df = pd.DataFrame([
        _hunt(1, "2026-12-01", "Money", "A", mallard=20),
        _hunt(2, "2026-12-01", "Money", "B", teal=15),     # same blind, same day: 35 as a day, but two hunts
        _hunt(3, "2026-12-02", "Bar Pit", "C", wood_duck=22),
    ])
    s = hr.period_stats(df)
    assert s["best_day"] == 35
    assert s["best_hunt_ducks"] == 22 and s["best_hunt_location"] == "Bar Pit"
    assert s["best_hunt_date"] == pd.Timestamp("2026-12-02")


def test_best_hunt_tie_prefers_latest_date_then_higher_id():
    df = pd.DataFrame([
        _hunt(5, "2026-12-01", "Money", "", mallard=10),
        _hunt(6, "2026-12-03", "Bar Pit", "", mallard=10),
        _hunt(9, "2026-12-03", "Pool 1", "", teal=10),
    ])
    s = hr.period_stats(df)
    assert s["best_hunt_ducks"] == 10 and s["best_hunt_date"] == pd.Timestamp("2026-12-03")
    assert s["best_hunt_location"] == "Pool 1" and s["best_hunt_id"] == 9
    e = hr.period_stats(pd.DataFrame())
    assert e["best_hunt_ducks"] == 0 and e["best_hunt_date"] is None and hr.best_hunt_caption(e) == ""


def test_today_summary():
    df = pd.concat([LIVE_LIKE, pd.DataFrame([
        _hunt(46, "2026-11-29", "South Block", "x", gadwall=2, teal=4, widgeon=1),
        _hunt(47, "2026-11-29", "Money", "y", mallard=2, gadwall=1, teal=2),
    ])], ignore_index=True)
    t = hr.today_summary(df, "2026-11-29")
    assert t["has_today"] and t["today_ducks"] == 12 and t["today_hunts"] == 2
    assert t["today_locations"] == "South Block, Money"
    assert t["season_total"] == 147 and t["season_days"] == 5 and t["season_avg"] == 29.4
    assert t["best_day"] == 50 and t["best_hunt_ducks"] == 46
    n = hr.today_summary(df, "2026-11-30")
    assert not n["has_today"] and n["today_ducks"] == 0 and n["season_total"] == 147
    assert hr.season_label(pd.Timestamp("2027-01-15")) == "2026-2027"
    z = hr.today_summary(pd.DataFrame(), "2026-12-07")
    assert z["season_total"] == 0 and not z["has_today"]


def test_weather_parsing():
    assert hr.parse_wind("26 mph WSW") == (26.0, "WSW")
    assert hr.parse_wind("10 SW") == (10.0, "SW")
    assert hr.parse_wind("8 mph SE") == (8.0, "SE")
    assert hr.parse_wind("  ") == (None, None) and hr.parse_wind(None) == (None, None)
    assert hr.parse_river_ft("7.4 ft") == 7.4 and hr.parse_river_ft("Normal 7.2 ft - falling") == 7.2
    assert hr.parse_river_ft("") is None


def _wx(i, d, loc, wind, hi, lo, river, rain, **sp):
    r = _hunt(i, d, loc, "", **sp)
    r.update({"wind": wind, "temp_high": hi, "temp_low": lo, "river_level": river, "rainfall": rain})
    return r


def test_weather_flags_unverified_and_missing():
    df = pd.DataFrame([
        _wx(1, "2026-11-28", "South Block", "10 mph SSW", 60, 34, "7.1 ft", 0.0, mallard=17),
        _wx(2, "2026-11-28", "Bar Pit", "", 50, 35, "", 0.0, gadwall=34),       # 50/35 default, no wind, no river
        _wx(3, "2026-11-29", "Money", "", 50, 35, "", 0.48, teal=5),             # nothing verified
    ])
    h = hr.weather_per_hunt(df)
    assert list(h["temps_ok"]) == [True, False, False] and list(h["wind_ok"]) == [True, False, False]
    assert h.loc[1, "missing"] == "wind, high/low (default 50/35), river"
    assert pd.isna(h.loc[1, "high"]) and h.loc[0, "high"] == 60
    d = hr.weather_daily(df)
    assert list(d["ducks"]) == [51, 5]                        # day ducks still count every hunt
    assert d.loc[0, "high"] == 60 and d.loc[0, "wind_mph"] == 10 and d.loc[0, "wind_dir"] == "SSW", d.loc[0].to_dict()
    assert d.loc[0, "missing"] == "" and d.loc[1, "missing"] == "high/low, wind, river"
    assert pd.isna(d.loc[1, "high"]) and d.loc[1, "rain"] == 0.48
    assert hr.weather_daily(pd.DataFrame()).empty


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
