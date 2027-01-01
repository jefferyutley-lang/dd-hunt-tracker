"""Run: python -m pytest tests/test_pressure.py"""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pressure as pm  # noqa: E402

TZ = pm.CLUB_TZ


def series_from(start: datetime, values):
    return [(start + timedelta(hours=i), v) for i, v in enumerate(values)]


def test_shooting_time_is_30_min_before_sunrise():
    sr = datetime(2026, 12, 14, 7, 5, tzinfo=TZ)
    assert pm.shooting_time(sr) == datetime(2026, 12, 14, 6, 35, tzinfo=TZ)


def test_trend_thresholds_vs_previous_day():
    assert pm.trend_for(0.06) == "Rising"
    assert pm.trend_for(0.05) == "Steady"
    assert pm.trend_for(-0.06) == "Falling"
    assert pm.trend_for(-0.02) == "Steady"
    assert pm.trend_for(None) is None


def test_hpa_conversion_and_parse():
    assert round(pm.hpa_to_inhg(1019.2), 2) == 30.10
    assert pm.parse_pressure("30.10") == 30.10
    assert pm.parse_pressure("30.1 inHg") == 30.1
    assert pm.parse_pressure("1015") is None      # hPa typed by mistake is rejected
    assert pm.parse_pressure("") is None


def _lookup(d, now, iem, om, sunrises):
    return pm.lookup_pressure(d, now=now, sunrises=sunrises, iem=iem, om=om)


def test_lookup_prefers_sikeston_and_uses_previous_day_same_time():
    d = date(2026, 12, 14)
    sunrises = {d: datetime(2026, 12, 14, 7, 5, tzinfo=TZ), d - timedelta(days=1): datetime(2026, 12, 13, 7, 4, tzinfo=TZ)}
    iem = [(datetime(2026, 12, 13, 6, 35, tzinfo=TZ), 30.20), (datetime(2026, 12, 14, 6, 35, tzinfo=TZ), 30.05)]
    om = [(datetime(2026, 12, 14, 6, 0, tzinfo=TZ), 29.00)]
    r = _lookup(d, datetime(2026, 12, 14, 12, 0, tzinfo=TZ), iem, om, sunrises)
    assert r["pressure_source"] == "Sikeston KSIK"
    assert r["pressure_inhg"] == 30.05
    assert r["pressure_change_inhg"] == -0.15 and r["pressure_trend"] == "Falling"
    assert r["target_time"].startswith("2026-12-14T06:35")


def test_lookup_falls_back_to_open_meteo_then_blank():
    d = date(2026, 12, 14)
    sunrises = {d: datetime(2026, 12, 14, 7, 5, tzinfo=TZ), d - timedelta(days=1): datetime(2026, 12, 13, 7, 4, tzinfo=TZ)}
    om = [(datetime(2026, 12, 13, 7, 0, tzinfo=TZ), 30.00), (datetime(2026, 12, 14, 7, 0, tzinfo=TZ), 30.10)]
    r = _lookup(d, datetime(2026, 12, 14, 12, 0, tzinfo=TZ), [], om, sunrises)
    assert r["pressure_source"] == "Open-Meteo" and r["pressure_trend"] == "Rising"
    assert _lookup(d, datetime(2026, 12, 14, 12, 0, tzinfo=TZ), [], [], sunrises) is None


def test_before_shooting_time_uses_latest_reading():
    d = date(2026, 12, 14)
    sunrises = {d: datetime(2026, 12, 14, 7, 5, tzinfo=TZ), d - timedelta(days=1): datetime(2026, 12, 13, 7, 4, tzinfo=TZ)}
    iem = [(datetime(2026, 12, 13, 4, 55, tzinfo=TZ), 30.00), (datetime(2026, 12, 14, 4, 55, tzinfo=TZ), 30.12),
           (datetime(2026, 12, 14, 5, 15, tzinfo=TZ), 30.40)]
    r = _lookup(d, datetime(2026, 12, 14, 5, 0, tzinfo=TZ), iem, [], sunrises)
    assert r["early"] is True
    assert r["pressure_observed_at"].startswith("2026-12-14T04:55")
    assert r["pressure_inhg"] == 30.12


def _curve(shape):
    """Hourly series from -48h to +24h around a target, values from shape(h)."""
    target = datetime(2026, 12, 14, 6, 35, tzinfo=TZ)
    return target, [(target + timedelta(hours=h), shape(h)) for h in range(-48, 25)]


def test_phase_bottom_when_low_near_shooting_time():
    target, s = _curve(lambda h: 30.2 - 0.01 * (24 + h) if h < 0 else 30.0 + 0.01 * h)
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_phase"] == "Bottom"
    assert abs(f["pressure_low_48h_hours"]) <= 6


def test_phase_peak_when_high_near_shooting_time():
    target, s = _curve(lambda h: 30.0 + 0.005 * (48 + h) if h < 0 else 30.24 - 0.005 * h)
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_phase"] == "Peak"


def test_phase_rising_behind_front():
    # low about 20 h before shooting time, rising since
    target, s = _curve(lambda h: 30.3 - 0.01 * (48 + h) if h < -20 else 30.02 + 0.008 * (h + 20))
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_phase"] == "Rising"
    assert f["pressure_change_24h"] > 0


def test_phase_falling_front_approaching():
    target, s = _curve(lambda h: 30.4 - 0.006 * (48 + h))
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_phase"] == "Falling"
    assert f["pressure_change_24h"] < 0


def test_phase_steady_small_change():
    target, s = _curve(lambda h: 30.10 + 0.0005 * h)
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_phase"] == "Steady"


def test_phase_pending_until_curve_reaches_after_hunt():
    target = datetime(2026, 12, 29, 6, 39, tzinfo=TZ)
    s = [(target + timedelta(hours=h), 30.1) for h in range(-48, 10)]
    f = pm.derive_curve_fields(s, target, 30.1)
    assert f["pressure_phase"] == "Pending"


def test_curve_changes_and_plus_4h():
    target, s = _curve(lambda h: 30.0 + 0.01 * h)
    f = pm.derive_curve_fields(s, target, pm._value_at(s, target))
    assert f["pressure_change_3h"] == 0.03
    assert f["pressure_change_12h"] == 0.12
    assert f["pressure_change_24h"] == 0.24
    assert f["pressure_change_plus_4h"] == 0.04


def test_manual_fields_and_fill_blank():
    m = pm.manual_fields_full(29.95)
    assert m["pressure_inhg"] == 29.95 and m["pressure_source"] == "manual" and m["pressure_trend"] is None
    out, filled = pm.fill_blank_pressure({"pressure_inhg": 30.0}, lambda: {"pressure_inhg": 29.0})
    assert out["pressure_inhg"] == 30.0 and not filled
    out, filled = pm.fill_blank_pressure({}, lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert not filled


def test_format_pressure():
    row = {"pressure_inhg": 29.71, "pressure_trend": "Falling", "pressure_observed_at": "2026-12-14T06:35-06:00",
           "pressure_source": "Sikeston KSIK"}
    assert pm.format_pressure(row) == "29.71 inHg, falling at 6:35 AM"
    assert pm.format_pressure({"pressure_inhg": None}) == ""


def test_missing_column_error_detection():
    assert pm.is_missing_pressure_column_error(Exception("Could not find the 'pressure_inhg' column of 'hunts' in the schema cache"))
    assert not pm.is_missing_pressure_column_error(Exception("duplicate key"))
