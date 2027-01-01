"""Auto Weather 9 AM readings. All HTTP is mocked.
Run: python -m pytest tests/test_auto_weather_9am.py
"""
import ast
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import weather_fill as wf  # noqa: E402

TZ = ZoneInfo("America/Chicago")
DAY = date(2026, 12, 27)


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def json(self):
        return self.payload


def local(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


def river_payload(rows):
    return {"value": {"timeSeries": [{"values": [{"value": [
        {"dateTime": t.isoformat(), "value": str(v)} for t, v in rows
    ]}]}]}}


@pytest.fixture
def env(monkeypatch):
    state = SimpleNamespace(now=local(date(2026, 12, 31), 12), calls=[], null_rain=set(),
                            null_wind=set(), status=200, river=[], fallback_river=21.0, river_fail=False)

    def get(url, params=None, timeout=None):
        parsed = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        q.update(params or {})
        state.calls.append((url, q))
        if "waterservices.usgs.gov" in url:
            if "/dv/" in url:
                return Response(river_payload([(local(DAY, 0), state.fallback_river)]))
            if state.river_fail and q.get("startDT", "").count(":") == 2:
                raise TimeoutError("mock timeout")
            if q.get("startDT", "").count(":") == 1:
                return Response(river_payload([(local(DAY, 0), state.fallback_river)]))
            return Response(river_payload(state.river))
        if "open-meteo.com" in url:
            if state.status != 200:
                return Response({}, state.status)
            d = date.fromisoformat(q["start_date"]) if "start_date" in q else state.now.date()
            start = local(d, 0)
            end = local(d + timedelta(days=1), 0)
            times = list(range(int(start.timestamp()), int(end.timestamp()), 3600))
            speed, direction, rain = [], [], []
            for t in times:
                lt = datetime.fromtimestamp(t, TZ)
                speed.append(None if lt.hour in state.null_wind else lt.hour + 0.2)
                direction.append(315 if lt.hour <= 9 else 180)
                value = 1.0 if t == int(start.timestamp()) else (0.01 if lt.hour <= 9 else 0.10)
                rain.append(None if lt.hour in state.null_rain else value)
            return Response({
                "daily": {"temperature_2m_max": [51.2], "temperature_2m_min": [35.8],
                          "wind_speed_10m_max": [25], "winddirection_10m_dominant": [270]},
                "hourly": {"time": times, "wind_speed_10m": speed,
                           "wind_direction_10m": direction, "precipitation": rain},
            })
        raise AssertionError("Unexpected HTTP request: " + url)

    monkeypatch.setattr(wf, "weather_now", lambda: state.now)
    tree = ast.parse((ROOT / "app.py").read_text())
    names = {"get_river_level_usgs", "_get_river_level_usgs_daily",
             "get_weather_open_meteo", "get_rainfall_open_meteo"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    g = dict(date=date, datetime=datetime, timedelta=timedelta, ZoneInfo=ZoneInfo, CLUB_TZ=TZ,
             club_today=lambda: state.now.date(), requests=SimpleNamespace(get=get), weather_fill=wf)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT / "app.py"), "exec"), g)
    state.app = g
    return state


def test_past_date_uses_9am_archive_and_daily_temperatures(env):
    w = env.app["get_weather_open_meteo"](DAY)
    assert w["wind"] == "9 mph NW"
    assert (w["temp_high"], w["temp_low"]) == (51, 36)
    assert w["wind_time"] == "2026-12-27T09:00:00-06:00"
    assert w["rainfall"] == 0.09
    assert env.app["get_rainfall_open_meteo"](DAY) == 0.09
    assert all(u.startswith("https://archive-api.open-meteo.com/") for u, _ in env.calls)
    for _, q in env.calls:
        assert q["timezone"] == "America/Chicago"
        assert q["precipitation_unit"] == "inch"
        assert q["timeformat"] == "unixtime"
        assert q["latitude"] == "36.68218" and q["longitude"] == "-89.37869"
    q = env.calls[0][1]
    assert q["wind_speed_unit"] == "mph"
    assert "wind_speed_10m" in q["hourly"] and "wind_direction_10m" in q["hourly"]


@pytest.mark.parametrize("hour,minute", [(9, 0), (9, 1), (18, 30)])
def test_today_at_or_after_9am_stays_at_9am(env, hour, minute):
    env.now = local(DAY, hour, minute)
    w = env.app["get_weather_open_meteo"](DAY)
    assert w["wind"] == "9 mph NW" and w["rainfall"] == 0.09
    assert env.app["get_rainfall_open_meteo"](DAY) == 0.09
    assert all(u.startswith("https://api.open-meteo.com/") for u, _ in env.calls)


def test_today_before_9am_uses_latest_readings_and_reports_times(env):
    env.now = local(DAY, 7, 40)
    env.river = [(local(DAY, 6), 8.0), (local(DAY, 7, 30), 8.24), (local(DAY, 8), 9.0)]
    w = env.app["get_weather_open_meteo"](DAY)
    details = {}
    river = env.app["get_river_level_usgs"](DAY, details=details)
    assert w["wind"] == "7 mph NW"
    assert w["rainfall"] == env.app["get_rainfall_open_meteo"](DAY) == 0.07
    assert river == "8.2 ft"
    note = wf.auto_weather_note(DAY, w, details, has_weather=True, has_rain=True, has_river=True)
    assert "before 9 AM" in note
    assert "Wind as of 7 AM" in note
    assert "7:40" not in note and "7:30 AM" in note
    assert "midnight through 7 AM" in note
    assert "7 AM" in wf.auto_weather_help()


def test_today_just_after_midnight(env):
    env.now = local(DAY, 0, 20)
    w = env.app["get_weather_open_meteo"](DAY)
    assert w["wind"] == "0 mph NW"
    assert w["rainfall"] == env.app["get_rainfall_open_meteo"](DAY) == 0.0


@pytest.mark.parametrize("day,hours", [
    (date(2026, 10, 20), 9),
    (date(2026, 3, 8), 8),
    (date(2026, 11, 1), 10),
])
def test_daylight_saving_uses_actual_central_time(env, day, hours):
    w = env.app["get_weather_open_meteo"](day)
    assert w["wind"] == "9 mph NW"
    assert datetime.fromisoformat(w["wind_time"]).hour == 9
    assert w["rainfall"] == round(hours / 100, 2)


def test_river_nearest_reading_ignores_invalid_and_other_days(env):
    env.river = [
        (local(DAY, 8, 15), 10.1),
        (local(DAY, 9, 10), 11.26),
        (local(DAY, 9), -999999),
        (local(DAY, 9), "bad"),
        (local(DAY - timedelta(days=1), 9), 30),
        (local(DAY + timedelta(days=1), 9), 40),
    ]
    details = {}
    assert env.app["get_river_level_usgs"](DAY, details=details) == "11.3 ft"
    assert details["time"] == "2026-12-27T09:10:00-06:00"
    assert len(env.calls) == 1 and "/iv/" in env.calls[0][0]
    assert env.calls[0][1]["sites"] == "07024175"
    assert env.calls[0][1]["parameterCd"] == "00065"


def test_river_exact_and_tie(env):
    env.river = [(local(DAY, 9), 12.47), (local(DAY, 10), 13)]
    assert env.app["get_river_level_usgs"](DAY) == "12.5 ft"
    env.river = [(local(DAY, 9, 15), 13), (local(DAY, 8, 45), 12)]
    assert env.app["get_river_level_usgs"](DAY) == "12.0 ft"


@pytest.mark.parametrize("fail", [False, True])
def test_river_unavailable_falls_back_to_daily(env, fail):
    env.river_fail = fail
    details = {}
    assert env.app["get_river_level_usgs"](DAY, details=details) == "21.0 ft"
    assert any("/dv/" in u for u, _ in env.calls)
    note = wf.auto_weather_note(DAY, river=details, has_river=True)
    assert "daily reading" in note


def test_missing_wind_and_rain(env):
    env.null_wind = {9}
    w = env.app["get_weather_open_meteo"](DAY)
    assert w["wind"] == "8 mph NW"
    assert "Wind as of 8 AM" in wf.auto_weather_note(DAY, w, has_weather=True)
    env.null_wind = set(range(24))
    w = env.app["get_weather_open_meteo"](DAY)
    assert w["wind"] == "25 mph W" and w["temp_high"] == 51
    assert "daily maximum" in wf.auto_weather_note(DAY, w, has_weather=True)
    env.null_rain = {4}
    assert env.app["get_rainfall_open_meteo"](DAY) is None
    assert env.app["get_weather_open_meteo"](DAY)["rainfall"] is None


def test_api_failure_and_future_rain(env):
    env.status = 429
    assert env.app["get_weather_open_meteo"](DAY) is None
    assert env.app["get_rainfall_open_meteo"](DAY) is None
    env.calls.clear()
    assert env.app["get_rainfall_open_meteo"](date(2027, 1, 2)) is None
    assert env.calls == []


def test_save_fill_uses_same_readings_and_keeps_manual_values(env):
    env.now = local(DAY, 6, 10)
    env.river = [(local(DAY, 6), 12.0), (local(DAY, 9), 15.0)]
    info = {}
    blank = dict(wind="", temp_high=50, temp_low=35, river_level="", rainfall=0.02)
    out, filled, missing = wf.fill_blank_weather(
        blank,
        wf.record_weather_lookup(info, "weather", lambda: env.app["get_weather_open_meteo"](DAY)),
        wf.record_weather_lookup(info, "river", lambda: env.app["get_river_level_usgs"](
            DAY, details=info.setdefault("river", {}))),
    )
    assert out == dict(wind="6 mph NW", temp_high=51, temp_low=36, river_level="12.0 ft", rainfall=0.02)
    assert not missing
    note = wf.save_weather_note(DAY, filled, info)
    assert "wind as of 6 AM" in note and "river level as of 6 AM" in note

    env.calls.clear()
    manual = dict(wind="South breeze", temp_high=48, temp_low=34, river_level="11 ft", rainfall=0.5)
    out, filled, _ = wf.fill_blank_weather(
        manual, lambda: env.app["get_weather_open_meteo"](DAY),
        lambda: env.app["get_river_level_usgs"](DAY))
    assert out == manual and filled == [] and env.calls == []


def test_single_constant_changes_all_readings(env, monkeypatch):
    monkeypatch.setattr(wf, "AUTO_WEATHER_TIME", time(8, 0))
    env.river = [(local(DAY, 8), 7.0), (local(DAY, 9), 9.0)]
    w = env.app["get_weather_open_meteo"](DAY)
    details = {}
    assert w["wind"] == "8 mph NW"
    assert env.app["get_rainfall_open_meteo"](DAY) == w["rainfall"] == 0.08
    assert env.app["get_river_level_usgs"](DAY, details=details) == "7.0 ft"
    assert "8 AM" in wf.auto_weather_help()


def test_normal_messages(env):
    w = env.app["get_weather_open_meteo"](DAY)
    env.river = [(local(DAY, 9), 12.3)]
    details = {}
    env.app["get_river_level_usgs"](DAY, details=details)
    note = wf.auto_weather_note(DAY, w, details, has_weather=True, has_rain=True, has_river=True)
    assert "Wind and river level are as of 9 AM Central time" in note
    assert "midnight through 9 AM" in note
    assert "High/low temperatures are for the whole day" in note


def test_form_and_save_use_shared_helpers():
    src = (ROOT / "app.py").read_text()
    assert "get_rainfall_open_meteo(hunt_date)" in src
    assert src.count("get_rainfall_open_meteo(hunt_date)") == 2
    assert 'record_weather_lookup(' in src
    assert "get_weather_open_meteo(_hd)" in src
    assert "get_river_level_usgs(_hd" in src
