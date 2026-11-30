"""Run: python tests/test_weather_fill.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from weather_fill import fill_blank_weather  # noqa: E402

W = {"wind": "12 mph NW", "temp_high": 61, "temp_low": 44, "rainfall": 0.1}


def run(data, weather=W, river="7.4 ft", tapped=False):
    calls = {"w": 0, "r": 0}

    def gw():
        calls["w"] += 1
        if isinstance(weather, Exception):
            raise weather
        return weather

    def gr():
        calls["r"] += 1
        return river

    out, filled, missing = fill_blank_weather(data, gw, gr, tapped)
    return out, filled, missing, calls


BASE = {"wind": "", "temp_high": 50, "temp_low": 35, "river_level": "", "rainfall": 0.3, "notes": "x"}


def test_blank_everything_is_filled_and_rain_untouched():
    out, filled, missing, _ = run(BASE)
    assert out["wind"] == "12 mph NW" and out["temp_high"] == 61 and out["temp_low"] == 44 and out["river_level"] == "7.4 ft"
    assert out["rainfall"] == 0.3 and out["notes"] == "x"
    assert filled == ["Wind", "High/Low", "River level"] and missing == []


def test_typed_values_never_overwritten():
    d = dict(BASE, wind="  NW gusty ", river_level="Low", temp_high=52, temp_low=35)   # changed one temp
    out, filled, missing, calls = run(d)
    assert out["wind"] == "  NW gusty " and out["river_level"] == "Low"
    assert (out["temp_high"], out["temp_low"]) == (52, 35) and filled == [] and missing == []
    assert calls == {"w": 0, "r": 0}                    # nothing blank -> no lookups at all


def test_whitespace_counts_as_blank():
    out, filled, _, _ = run(dict(BASE, wind="   ", river_level=" \t", temp_high=40, temp_low=30))
    assert out["wind"] == "12 mph NW" and out["river_level"] == "7.4 ft" and (out["temp_high"], out["temp_low"]) == (40, 30)


def test_only_one_default_number_is_not_default():
    out, filled, _, _ = run(dict(BASE, wind="calm", river_level="ok", temp_high=50, temp_low=36))
    assert (out["temp_high"], out["temp_low"]) == (50, 36) and filled == []


def test_auto_weather_tapped_keeps_5035():
    out, filled, _, _ = run(dict(BASE, wind="8 mph S", river_level="5 ft"), tapped=True)
    assert (out["temp_high"], out["temp_low"]) == (50, 35) and filled == []


def test_failures_leave_fields_as_entered_and_flag_missing():
    out, filled, missing, _ = run(BASE, weather=None, river=None)
    assert out["wind"] == "" and (out["temp_high"], out["temp_low"]) == (50, 35) and out["river_level"] == ""
    assert filled == [] and missing == ["Wind", "High/Low", "River level"]
    out, filled, missing, _ = run(BASE, weather=RuntimeError("boom"), river=None)
    assert filled == [] and "Wind" in missing
    assert BASE == {"wind": "", "temp_high": 50, "temp_low": 35, "river_level": "", "rainfall": 0.3, "notes": "x"}


def test_partial_river_only():
    out, filled, missing, calls = run(dict(BASE, wind="N 5", temp_high=45, temp_low=30))
    assert filled == ["River level"] and calls == {"w": 0, "r": 1} and missing == []


def test_usgs_mean_parser():
    from weather_fill import usgs_mean_ft
    p = {"value": {"timeSeries": [{"values": [{"value": [{"value": "3.0"}, {"value": "4.0"}, {"value": "-999999"}]}]}]}}
    assert usgs_mean_ft(p) == 3.5
    assert usgs_mean_ft({"value": {"timeSeries": []}}) is None and usgs_mean_ft(None) is None
    assert usgs_mean_ft({"value": {"timeSeries": [{"values": [{"value": []}]}]}}) is None


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
