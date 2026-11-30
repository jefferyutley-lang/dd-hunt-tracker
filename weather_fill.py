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

from typing import Callable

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
