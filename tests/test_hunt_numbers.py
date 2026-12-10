import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hunt_numbers as hn


def df(rows):
    return pd.DataFrame(rows, columns=["id", "date", "created_at"])


def test_first_real_hunt_is_one_despite_high_id():
    d = df([(41, "2026-11-21", "2026-11-21T23:00:00+00:00"),
            (42, "2026-11-27", "2026-11-27T23:00:00+00:00"),
            (45, "2026-12-05", "2026-12-05T23:00:00+00:00")])
    assert hn.hunt_number_map(d) == {41: 1, 42: 2, 45: 3}


def test_same_day_ordered_by_created_at_then_id():
    d = df([(50, "2026-11-28", "2026-11-28T22:00:00+00:00"),
            (49, "2026-11-28", "2026-11-28T14:00:00+00:00"),
            (48, "2026-11-21", "2026-11-21T14:00:00+00:00")])
    assert hn.hunt_number_map(d) == {48: 1, 49: 2, 50: 3}
    tie = df([(7, "2026-11-28", None), (5, "2026-11-28", None)])
    assert hn.hunt_number_map(tie) == {5: 1, 7: 2}


def test_backdated_entry_slots_in_by_date_not_id():
    # entered later (higher id, later created_at) but for an earlier hunt date
    d = df([(41, "2026-11-27", "2026-11-27T20:00:00+00:00"),
            (60, "2026-11-21", "2026-12-01T20:00:00+00:00")])
    assert hn.hunt_number_map(d) == {60: 1, 41: 2}


def test_mixed_timestamp_formats_and_missing():
    d = df([(1, "2026-11-28", "2026-11-28 20:00:00"),
            (2, "2026-11-28", "2026-11-28T15:00:00-06:00"),
            (3, "2026-11-28", None)])
    # 2 = 21:00 UTC, 1 = 20:00 UTC, 3 missing -> last
    assert hn.hunt_number_map(d) == {1: 1, 2: 2, 3: 3}


def test_add_column_and_lookup():
    d = df([(41, "2026-11-21", None), (42, "2026-11-22", None)])
    out = hn.add_hunt_numbers(d)
    assert list(out["hunt_no"]) == [1, 2]
    assert "hunt_no" not in d.columns
    assert hn.hunt_no(out, 42) == 2
    assert hn.hunt_no(out, 99, default=99) == 99
    assert hn.add_hunt_numbers(pd.DataFrame()).empty
