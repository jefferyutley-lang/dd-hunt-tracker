"""Blind drop-downs: "Old Money" and "Train Wreck" are offered next to "Money".

Run: python -m pytest tests/test_blind_dropdowns.py
"""
import ast
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import hunt_rollup as hr  # noqa: E402

NEW = ["Old Money", "Train Wreck"]


def _module_lists():
    """Read the option lists straight from app.py (importing app.py runs Streamlit)."""
    tree = ast.parse((ROOT / "app.py").read_text())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("LOCATION_OPTIONS", "WILDLIFE_LOCATION_OPTIONS", "FARM_PLAN_LOCATIONS"):
                out[name] = ast.literal_eval(node.value)
    return out


def _location_picker_calls():
    tree = ast.parse((ROOT / "app.py").read_text())
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "location_picker"]


def _after_money(opts):
    i = opts.index("Money")
    return opts[i:i + 3]


def test_hunt_report_list_has_new_blinds_next_to_money():
    opts = _module_lists()["LOCATION_OPTIONS"]
    for n in NEW:
        assert opts.count(n) == 1
    assert _after_money(opts) == ["Money", "Old Money", "Train Wreck"]
    assert opts[-1] == "Other..."


def test_wildlife_survey_list_has_new_blinds_next_to_money():
    opts = _module_lists()["WILDLIFE_LOCATION_OPTIONS"]
    for n in NEW:
        assert opts.count(n) == 1
    assert _after_money(opts) == ["Money", "Old Money", "Train Wreck"]
    assert opts[-1] == "Other..."


def test_existing_options_unchanged():
    lists = _module_lists()
    assert [o for o in lists["LOCATION_OPTIONS"] if o not in NEW] == [
        "South Block", "Money", "Refuge", "Willow", "Bar Pit", "Bar Plot", "Black Bayou", "Pool 1", "Other..."]
    assert [o for o in lists["WILDLIFE_LOCATION_OPTIONS"] if o not in NEW] == [
        "South Block", "Money", "Refuge", "Willow", "Bar Pit", "Black Bayou", "Pool 1", "Bar Plot",
        "Bayou Plot", "Sunflower Patch", "Redneck Deer Blind", "Other..."]
    # Farm Plans is a per-plot notes list, not a blind drop-down: left as it was.
    assert lists["FARM_PLAN_LOCATIONS"] == [
        "Pool 1", "Money", "Willow", "Refuge", "South Block", "Bar Pit",
        "Black Bayou", "Bayou Plot", "Bar Plot", "Sunflower Patch"]


def test_every_location_picker_uses_one_of_the_two_lists():
    """Submit Report and Edit Hunt use the default LOCATION_OPTIONS; Wildlife Survey passes
    WILDLIFE_LOCATION_OPTIONS. No picker may use a separate hard-coded list."""
    calls = _location_picker_calls()
    assert len(calls) == 3
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        if "options" in kw:
            assert isinstance(kw["options"], ast.Name) and kw["options"].id == "WILDLIFE_LOCATION_OPTIONS"
    assert sum(1 for c in calls if "options" not in {k.arg for k in c.keywords}) == 2


def _hunt(i, date, loc, hunters, ducks):
    row = {"id": i, "date": pd.Timestamp(date), "location": loc, "hunters": hunters, "season": "2026-2027"}
    for c in hr.SPECIES_COLS.values():
        row[c] = 0
    row["mallard_count"] = ducks
    row["daily_total"] = ducks
    return row


def test_location_stats_handle_new_blinds():
    df = pd.DataFrame([
        _hunt(1, "2026-12-05", "Money", "Jeff Utley\nCaleb Utley", 6),
        _hunt(2, "2026-12-05", "Old Money", "Adam Haley\nJustin Owen", 4),
        _hunt(3, "2026-12-06", "Train Wreck", "Jeff Utley", 3),
        _hunt(4, "2026-12-06", "Old Money", "Caleb Utley", 2),
    ])
    piv = hr.location_pivot(df).set_index("Location")
    assert set(piv.index) == {"Money", "Old Money", "Train Wreck"}
    assert int(piv.loc["Old Money", "Ducks"]) == 6
    assert int(piv.loc["Old Money", "Days Hunted"]) == 2
    assert int(piv.loc["Train Wreck", "Ducks"]) == 3
    assert int(piv.loc["Money", "Ducks"]) == 6
    daily = hr.daily_rollup(df)
    assert len(daily) == 2  # still per hunting day
    day1 = daily[daily["date"] == pd.Timestamp("2026-12-05")].iloc[0]
    assert "Money" in day1["locations"] and "Old Money" in day1["locations"]
