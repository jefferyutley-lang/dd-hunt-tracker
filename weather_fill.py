"""Fill ONLY the blank weather fields on a hunt report when it is saved.

Pure Python (no Streamlit / database). The caller passes the same helpers the
Auto Weather button uses (Open-Meteo for the farm + USGS river gauge), so the
numbers come from the same sources.

Rules (nothing the member typed is ever overwritten):
  * Wind        - filled only when blank / whitespace.
  * High / Low  - the form starts at 50 / 35. If BOTH are still 50 and 35 they count as
                  "untouched" and are replaced with the farm's high/low. If either number
                  was changed, both of the member's numbers are kept. (If Auto Weather was
                  already tapped for this date, 50/35 is a real reading and is kept.)
  * River level - filled only when blank.
  * Rainfall    - never touched here (it already auto-fills when the date is picked).
A failed lookup leaves the field exactly as entered - no invented numbers.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time
from typing import Callable
from zoneinfo import ZoneInfo

DEFAULT_HIGH = 50
DEFAULT_LOW = 35


def temps_untouched(high, low) -> bool:
    try:
        return int(high) == DEFAULT_HIGH and int(low) == DEFAULT_LOW
    except (TypeError, ValueError):
        return False


def fill_blank_weather(data: dict, get_weather: Callable[[], dict | None], get_river: Callable[[], str | None],
                       auto_weather_tapped: bool = False) -> tuple[dict, list[str], list[str]]:
    """Return (new_data, filled_labels, still_missing_labels). `data` is not modified."""
    out = dict(data)
    filled: list[str] = []
    wind_blank = not str(out.get("wind") or "").strip()
    river_blank = not str(out.get("river_level") or "").strip()
    temps_default = temps_untouched(out.get("temp_high"), out.get("temp_low")) and not auto_weather_tapped

    weather = None
    if wind_blank or temps_default:
        try:
            weather = get_weather()
        except Exception:
            weather = None
    if wind_blank and weather and str(weather.get("wind") or "").strip():
        out["wind"] = str(weather["wind"]).strip()
        filled.append("Wind")
    if temps_default and weather and weather.get("temp_high") is not None and weather.get("temp_low") is not None:
        out["temp_high"] = int(weather["temp_high"])
        out["temp_low"] = int(weather["temp_low"])
        filled.append("High/Low")
    if river_blank:
        try:
            river = get_river()
        except Exception:
            river = None
        if river and str(river).strip():
            out["river_level"] = str(river).strip()
            filled.append("River level")

    missing = []
    if not str(out.get("wind") or "").strip():
        missing.append("Wind")
    if temps_default and "High/Low" not in filled:
        missing.append("High/Low")
    if not str(out.get("river_level") or "").strip():
        missing.append("River level")
    return out, filled, missing


def record_weather_lookup(info: dict, kind: str, lookup: Callable):
    """Keep the actual reading times so the save message can report them."""
    def wrapped():
        result = lookup()
        if kind == "weather":
            info["weather"] = result
        return result
    return wrapped


def usgs_mean_ft(payload) -> float | None:
    """Mean gage height (ft) from a USGS waterservices JSON payload (daily 'dv' or instantaneous 'iv' shape)."""
    try:
        series = (payload or {}).get("value", {}).get("timeSeries", [])
        if not series:
            return None
        vals = []
        for v in series[0].get("values", [{}])[0].get("value", []):
            try:
                f = float(v["value"])
            except (KeyError, TypeError, ValueError):
                continue
            if f > -100:          # USGS uses -999999 for "no data"
                vals.append(f)
        return round(sum(vals) / len(vals), 2) if vals else None
    except Exception:
        return None

# ---------------- AUTO WEATHER READING TIME ----------------
# Single setting for Auto Weather, date-pick rainfall, and save-time fill.
AUTO_WEATHER_TIME = time(9, 0)      # farm / club time (America/Chicago)
WEATHER_TZ = ZoneInfo("America/Chicago")


def weather_now() -> datetime:
    return datetime.now(WEATHER_TZ)


def clock_label(t) -> str:
    if isinstance(t, str):
        t = datetime.fromisoformat(t)
    suffix = "AM" if t.hour < 12 else "PM"
    hour = t.hour % 12 or 12
    return f"{hour}:{t.minute:02d} {suffix}" if t.minute else f"{hour} {suffix}"


def weather_target(target_date: date) -> datetime:
    return datetime.combine(target_date, AUTO_WEATHER_TIME, tzinfo=WEATHER_TZ)


def before_weather_time(target_date: date) -> bool:
    now = weather_now().astimezone(WEATHER_TZ)
    return target_date == now.date() and now.timestamp() < weather_target(target_date).timestamp()


def weather_cutoff(target_date: date) -> datetime:
    """The configured time on the hunt date, or now if today is still before that time."""
    if before_weather_time(target_date):
        return weather_now().astimezone(WEATHER_TZ)
    return weather_target(target_date)


def _number(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _local_time(t) -> datetime:
    # Unix timestamps avoid Open-Meteo's fixed offset across daylight saving time.
    if isinstance(t, (int, float)):
        return datetime.fromtimestamp(t, WEATHER_TZ)
    d = datetime.fromisoformat(t)
    return d.replace(tzinfo=WEATHER_TZ) if d.tzinfo is None else d.astimezone(WEATHER_TZ)


def format_wind(speed, direction) -> str:
    wind_speed = int(round(float(speed)))
    wind_dir = int(round(float(direction)))
    directions = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                  "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return f"{wind_speed} mph {directions[int((wind_dir + 11.25) / 22.5) % 16]}"


def hourly_wind(hourly: dict, target_date: date) -> tuple[str, datetime] | None:
    """Hourly wind at the configured time, or the latest valid reading before it that day."""
    cutoff = weather_cutoff(target_date).timestamp()
    best = None
    for t, speed, direction in zip(hourly.get("time") or [], hourly.get("wind_speed_10m") or [],
                                   hourly.get("wind_direction_10m") or []):
        s, d = _number(speed), _number(direction)
        if s is None or d is None:
            continue
        local = _local_time(t)
        ts = local.timestamp()
        if local.date() == target_date and ts <= cutoff and (best is None or ts > best[0].timestamp()):
            best = (local, s, d)
    return (format_wind(best[1], best[2]), best[0]) if best else None


def rain_end(target_date: date) -> datetime:
    """End of the latest completed hourly rain period, up to the weather cutoff."""
    start = datetime.combine(target_date, time.min, tzinfo=WEATHER_TZ).timestamp()
    cutoff = weather_cutoff(target_date).timestamp()
    hours = max(0, int((cutoff - start) // 3600))
    return datetime.fromtimestamp(start + hours * 3600, WEATHER_TZ)


def hourly_rainfall(hourly: dict, target_date: date) -> float | None:
    """Rain (inches) from local midnight through the weather cutoff.
    Open-Meteo precipitation is the preceding hour's sum, so midnight itself belongs to the previous day."""
    times = hourly.get("time") or []
    precip = hourly.get("precipitation") or []
    if not times or not precip:
        return None
    start = datetime.combine(target_date, time.min, tzinfo=WEATHER_TZ).timestamp()
    end = rain_end(target_date).timestamp()
    values = {}
    for t, p in zip(times, precip):
        ts = _local_time(t).timestamp()
        if start < ts <= end:
            f = _number(p)
            if f is None:
                return None
            values[ts] = f
    expected = int(round((end - start) / 3600))
    if len(values) != expected:
        return None
    return round(sum(values.values()), 2)


def usgs_nearest_ft(payload, target_date: date) -> tuple[float, datetime] | None:
    """Valid instantaneous gage height nearest the weather cutoff on that club-local day."""
    cutoff = weather_cutoff(target_date).timestamp()
    early = before_weather_time(target_date)
    try:
        series = (payload or {}).get("value", {}).get("timeSeries", [])
        if not series:
            return None
        best = None
        for group in series[0].get("values", []):
            for v in group.get("value", []):
                try:
                    f = _number(v.get("value"))
                    local = datetime.fromisoformat(v["dateTime"].replace("Z", "+00:00"))
                    if local.tzinfo is None:
                        local = local.replace(tzinfo=WEATHER_TZ)
                    local = local.astimezone(WEATHER_TZ)
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
                if f is None or f <= -100 or local.date() != target_date:
                    continue
                ts = local.timestamp()
                if early and ts > cutoff:
                    continue
                key = (abs(ts - cutoff), ts)       # earlier reading wins a tie
                if best is None or key < best[0]:
                    best = (key, f, local)
        return (best[1], best[2]) if best else None
    except (AttributeError, TypeError):
        return None


def auto_weather_help() -> str:
    label = clock_label(AUTO_WEATHER_TIME)
    now = weather_now().astimezone(WEATHER_TZ)
    text = (f"Auto Weather uses the wind at {label} Central time on the hunt date and the nearest river gauge reading to that time. "
            f"High and low temperatures are for the whole day. "
            f"Rainfall fills automatically when you pick a date: total from midnight through {label} Central time. ")
    if before_weather_time(now.date()):
        text += (f"It is before {label} today, so today uses the latest readings so far "
                 f"(hourly wind and rainfall through {clock_label(rain_end(now.date()))} Central time). ")
    else:
        text += f"Before {label} today, the latest readings so far are used. "
    return text + "You can still edit everything below."


def auto_weather_note(target_date: date, weather: dict | None = None, river: dict | None = None,
                      has_weather: bool = False, has_rain: bool = False, has_river: bool = False) -> str:
    target = clock_label(AUTO_WEATHER_TIME)
    parts = []
    normal = []
    if has_weather and weather:
        wt = weather.get("wind_time")
        if wt:
            if clock_label(wt) == target:
                normal.append("wind")
            else:
                parts.append(f"Wind as of {clock_label(wt)} Central time")
        else:
            parts.append("Wind is the daily maximum because hourly wind was unavailable")
    if has_river and river is not None:
        rt = river.get("time")
        if rt:
            if clock_label(rt) == target and not river.get("early"):
                normal.append("river level")
            else:
                parts.append(f"River level from the nearest reading at {clock_label(rt)} Central time"
                             if not river.get("early") else
                             f"River level from the latest reading at {clock_label(rt)} Central time")
        else:
            parts.append("River level is the daily reading because a timed gauge reading was unavailable")
    if has_rain:
        end = weather.get("rain_time") if weather and weather.get("rain_time") else None
        label = clock_label(end) if end else clock_label(rain_end(target_date))
        parts.append(f"Rainfall is the total from midnight through {label} Central time")
    if normal:
        joined = " and ".join(normal)
        parts.insert(0, f"{joined[0].upper() + joined[1:]} {'are' if len(normal) > 1 else 'is'} as of {target} Central time")
    prefix = f"It is before {target} Central time; latest readings used. " if before_weather_time(target_date) else ""
    suffix = " High/low temperatures are for the whole day." if has_weather else ""
    return prefix + ". ".join(parts) + ("." if parts else "") + suffix


def save_weather_note(target_date: date, filled: list[str], info: dict) -> str:
    timed = [f for f in filled if f in ("Wind", "River level")]
    weather = info.get("weather")
    parts = []
    if "Wind" in timed and weather and weather.get("wind_time"):
        parts.append(f"wind as of {clock_label(weather['wind_time'])} Central time")
    elif "Wind" in timed:
        parts.append("daily maximum wind (hourly wind unavailable)")
    if "River level" in timed:
        river = info.get("river") or {}
        if river.get("time"):
            parts.append(f"river level as of {clock_label(river['time'])} Central time")
        else:
            parts.append("daily river level (timed gauge reading unavailable)")
    return (" (" + "; ".join(parts) + ")") if parts else ""
