import json
import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import season_history as yoy

SEED = json.load(open(os.path.join(ROOT, "season_history_seed.json")))


def hist():
    return pd.DataFrame(SEED)


def test_seed_matches_jeffs_note():
    d = yoy.history_days(hist())
    assert len(d) == 39
    assert int(d["ducks"].sum()) == 794
    assert int(d["geese"].sum()) == 5
    assert int(d["birds"].sum()) == 799
    assert int(d["youth"].sum()) == 2
    assert sorted(d.loc[d["corp"], "date"].dt.strftime("%m-%d")) == ["01-15", "01-16", "12-11", "12-12"]
    assert d.loc[d["note"] == "WE DID IT", "date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-01-22"]
    assert d["high"].notna().all() and d["wind_dir"].notna().all() and d["river_ft"].notna().all()


def hunts():
    rows = [
        # date, location, mallard, geese, notes
        ("2026-11-21", "South Block", 19, 0, "Sunday Youth Hunt"),
        ("2026-11-28", "South Block", 16, 0, ""),
        ("2026-11-28", "Bar Pit", 34, 0, ""),
        ("2026-12-08", "Bar Pit", 0, 1, ""),
        ("2026-12-14", "Willow", 19, 0, ""),
    ]
    return pd.DataFrame([{"id": i + 1, "date": d, "location": l, "mallard_count": m, "geese_count": g,
                          "daily_total": m + g, "notes": n, "season": "2026-2027", "hunters": "",
                          "wind": "10 mph N", "temp_high": 40, "temp_low": 30, "river_level": "3 ft", "rainfall": 0}
                         for i, (d, l, m, g, n) in enumerate(rows)])


def test_hunts_roll_up_per_day_and_split_geese():
    d = yoy.hunts_days(hunts())
    assert len(d) == 4
    day = d[d["date"] == "2026-11-28"].iloc[0]
    assert day["birds"] == 50 and day["ducks"] == 50
    g = d[d["date"] == "2026-12-08"].iloc[0]
    assert g["geese"] == 1 and g["ducks"] == 0 and g["birds"] == 1
    assert bool(d[d["date"] == "2026-11-21"].iloc[0]["youth"])
    assert set(d["season"]) == {"2026-27"}


def test_same_point_last_season():
    days = yoy.all_season_days(hunts(), hist())
    assert sorted(days["season"].unique()) == ["2025-26", "2026-27"]
    b = yoy.through_same_date(days, "2025-26", "2026-12-15")
    # 11 dates through Dec 15 last season, 2 of them youth days -> 9 regular days
    assert b["birds"] == 254 and b["days"] == 9 and b["youth_days"] == 2 and b["cutoff"] == pd.Timestamp("2025-12-15")
    a = yoy.through_same_date(days, "2026-27", "2026-12-15")
    assert a["birds"] == 19 + 50 + 1 + 19


def test_history_season_does_not_duplicate_logged_season():
    h = hunts()
    both = hist().copy()
    both["season"] = "2026-27"
    days = yoy.all_season_days(h, both)
    assert set(days["season"]) == {"2026-27"}
    assert len(days) == 4


def test_alignment_and_breakdowns():
    days = yoy.all_season_days(hunts(), hist())
    c = yoy.cumulative(days[days["season"] == "2025-26"])
    assert c["idx"].iloc[0] == 21  # Nov 22 is 21 days after Nov 1
    assert int(c["cum"].iloc[-1]) == 799
    m = yoy.monthly(days)
    assert set(m["Month"]) == {"Nov", "Dec", "Jan"}
    wd = yoy.by_wind_direction(days)
    assert set(wd["Wind from"]).issubset(set(yoy.DIR8_ORDER))
    tb = yoy.by_temp_band(days)
    assert set(tb["High temp"]).issubset(set(yoy.TEMP_BANDS))


def test_day_counts_exclude_youth_days_but_birds_include_them():
    d = yoy.history_days(hist())
    sm = yoy.season_summary(d)
    assert sm["birds"] == 799
    assert sm["days"] == 37 and sm["youth_days"] == 2
    assert sm["avg"] == 21.6


def test_current_season_day_count_excludes_youth_too():
    days = yoy.all_season_days(hunts(), hist())
    sm = yoy.season_summary(days[days["season"] == "2026-27"])
    assert sm["days"] == 3 and sm["youth_days"] == 1
    assert sm["birds"] == 19 + 50 + 1 + 19
