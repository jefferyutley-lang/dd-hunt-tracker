import io
import math
from pathlib import Path

from PIL import Image

import blinds

MAP = Path(__file__).resolve().parent.parent / "farm_maps" / "overview-labeled-key.png"


def by_name(name):
    return next(b for b in blinds.BLINDS if b["name"] == name)


def test_four_blinds_with_jeffs_bearings():
    assert [b["name"] for b in blinds.BLINDS] == ["Train Wreck", "Old Money", "Refuge Wheat", "Willow"]
    expected = {"Train Wreck": ("S", 180), "Old Money": ("WNW", 300),
                "Refuge Wheat": ("SSE", 150), "Willow": ("WSW", 240)}
    for name, (facing, deg) in expected.items():
        b = by_name(name)
        assert (b["facing"], b["degrees"]) == (facing, deg)
        assert blinds.compass_point(deg) == facing


def test_water_notes():
    assert by_name("Refuge Wheat")["water"] == 'About 2" water'
    assert by_name("Willow")["water"] == "Shin-deep water"
    assert by_name("Train Wreck")["water"] == ""
    assert by_name("Old Money")["water"] == ""


def test_units():
    assert by_name("Train Wreck")["unit"] == "Money"
    assert by_name("Old Money")["unit"] == "Money"
    assert by_name("Refuge Wheat")["unit"] == "Refuge"
    assert by_name("Willow")["unit"] == "Willow"


def test_arrow_points_true_bearing():
    # north up, east right
    (_, _), (x, y) = blinds._arrow_points(0, 0, 0, 10)
    assert abs(x) < 1e-9 and y < 0
    (_, _), (x, y) = blinds._arrow_points(0, 0, 90, 10)
    assert x > 0 and abs(y) < 1e-9
    (_, _), (x, y) = blinds._arrow_points(0, 0, 180, 10)
    assert abs(x) < 1e-9 and y > 0
    (_, _), (x, y) = blinds._arrow_points(0, 0, 240, 10)  # WSW: left and down
    assert x < 0 and y > 0
    (_, _), (x, y) = blinds._arrow_points(0, 0, 300, 10)  # WNW: left and up
    assert x < 0 and y < 0


def test_compass_svg_contains_arrow():
    svg = blinds.compass_svg(150)
    assert svg.startswith("<svg") and "<polygon" in svg and ">N<" in svg


def test_cards_html_lists_all_blinds_and_depths():
    h = blinds.blinds_section_html()
    for b in blinds.BLINDS:
        assert b["name"] in h
        assert f"{b['degrees']}\u00b0" in h
    assert "Shin-deep water" in h and "2&quot; water" in h or '2" water' in h


def test_annotated_map_keeps_source_unchanged_and_draws_markers():
    before = MAP.read_bytes()
    png = blinds.annotate_map(MAP)
    assert MAP.read_bytes() == before
    img = Image.open(io.BytesIO(png)).convert("RGB")
    l, t, r, b = blinds.MAP_CROP
    assert img.size == (r - l, b - t)
    colors = {c for _, c in img.getcolors(maxcolors=1_000_000)}
    for hexc in blinds.BLIND_COLORS:
        rgb = tuple(int(hexc[i:i + 2], 16) for i in (1, 3, 5))
        assert rgb in colors


def test_spots_are_inside_their_units_not_on_roads():
    # every blind has a spot, and the Willow spot is inside Willow (left of the NE boundary road)
    for b in blinds.BLINDS:
        assert b["map_xy"] is not None
    x, y = by_name("Willow")["map_xy"]
    assert x < 1400 and 500 < y < 620
    # spots stay inside the displayed crop
    l, t, r, b = blinds.MAP_CROP
    for bl in blinds.BLINDS:
        bx, by = bl["map_xy"]
        assert l < bx < r and t < by < b


def test_missing_map_returns_none(tmp_path):
    assert blinds.annotate_map(tmp_path / "nope.png") is None
