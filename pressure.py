"""Barometric pressure for DD Hunt Tracker.

Reading time: legal shooting time = 30 minutes before sunrise at the farm
(36.68218, -89.37869) on the record's date. Sunrise comes from Open-Meteo daily=sunrise,
the same source and farm coordinates the sunset reminder uses for sunset.

Sources (free, no API key):
  1. Sikeston Memorial Airport KSIK (about 18 mi from the farm), altimeter setting in inHg,
     from the Iowa Environmental Mesonet ASOS archive. Nearest reading to the target time
     (within 90 minutes).
  2. Open-Meteo pressure_msl (sea-level pressure, hPa -> inHg): historical archive for past
     dates, forecast API for today. Nearest hourly value.
  Both fail -> no pressure (the field stays blank; nothing is invented).

Trend: rising / steady / falling compared with the same time the previous day, +/-0.06 inHg.
Both readings always come from the same source.

If today's shooting time hasn't come yet, the latest actual reading is used and flagged
(early=True) so the screen can label its time.

Pure Python + requests. No Streamlit, no database.
"""
from __future__ import annotations

import csv
import io
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import requests

FARM_LAT, FARM_LON = 36.68218, -89.37869
CLUB_TZ = ZoneInfo("America/Chicago")
HPA_PER_INHG = 33.8638866667
SHOOTING_BEFORE_SUNRISE = timedelta(minutes=30)
TREND_THRESHOLD = 0.06
MAX_GAP = timedelta(minutes=90)
STATION = "SIK"
STATION_LABEL = "Sikeston KSIK"
OPEN_METEO_LABEL = "Open-Meteo"
MANUAL_LABEL = "manual"
PRESSURE_COLUMNS = ["pressure_inhg", "pressure_change_inhg", "pressure_trend", "pressure_observed_at", "pressure_source"]
TRENDS = ["Rising", "Steady", "Falling"]
TIMEOUT = 15


def hpa_to_inhg(v) -> float | None:
    try:
        return None if v is None else float(v) / HPA_PER_INHG
    except (TypeError, ValueError):
        return None


def trend_for(change: float | None) -> str | None:
    if change is None:
        return None
    if change >= TREND_THRESHOLD - 1e-9:
        return "Rising"
    if change <= -TREND_THRESHOLD + 1e-9:
        return "Falling"
    return "Steady"


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo is not None else t.replace(tzinfo=CLUB_TZ)


# ------------------------------------------------------------------ sunrise / shooting time
_sunrise_cache: dict[date, datetime] = {}
_cache_lock = threading.Lock()


def _parse_sun(payload) -> dict[date, datetime]:
    out = {}
    daily = (payload or {}).get("daily") or {}
    for d, s in zip(daily.get("time") or [], daily.get("sunrise") or []):
        if s:
            out[date.fromisoformat(d)] = datetime.fromisoformat(s).replace(tzinfo=CLUB_TZ)
    return out


def fetch_sunrises(start: date, end: date, today: date | None = None) -> dict[date, datetime]:
    """{date: sunrise at the farm (tz-aware CT)} for start..end inclusive. Missing dates are absent."""
    today = today or datetime.now(CLUB_TZ).date()
    got: dict[date, datetime] = {}
    with _cache_lock:
        for i in range((end - start).days + 1):
            d = start + timedelta(days=i)
            if d in _sunrise_cache:
                got[d] = _sunrise_cache[d]
    missing = [start + timedelta(days=i) for i in range((end - start).days + 1)
               if start + timedelta(days=i) not in got]
    if not missing:
        return got
    urls = []
    if missing[0] < today:
        urls.append("https://archive-api.open-meteo.com/v1/archive")
    urls.append("https://api.open-meteo.com/v1/forecast")
    if urls[0].endswith("forecast"):
        urls.append("https://archive-api.open-meteo.com/v1/archive")
    for url in urls:
        still = [d for d in missing if d not in got]
        if not still:
            break
        try:
            r = requests.get(url, params={
                "latitude": FARM_LAT, "longitude": FARM_LON, "daily": "sunrise", "timezone": "America/Chicago",
                "start_date": still[0].isoformat(), "end_date": still[-1].isoformat()}, timeout=TIMEOUT)
            if r.status_code == 200:
                got.update({d: t for d, t in _parse_sun(r.json()).items() if d in still})
        except Exception:
            pass
    with _cache_lock:
        _sunrise_cache.update(got)
    return got


def shooting_time(sunrise: datetime) -> datetime:
    """Legal shooting time: 30 minutes before sunrise."""
    return (sunrise.astimezone(timezone.utc) - SHOOTING_BEFORE_SUNRISE).astimezone(CLUB_TZ)


# ------------------------------------------------------------------ station / model series
def _iem_rows(text: str) -> list[tuple[datetime, float]]:
    out = []
    for row in csv.DictReader(io.StringIO(text or "")):
        try:
            v = float(row.get("alti"))
        except (TypeError, ValueError):
            continue
        try:
            t = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M")
        except (KeyError, TypeError, ValueError):
            continue
        out.append((t.replace(tzinfo=CLUB_TZ), v))
    return sorted(out, key=lambda x: x[0])


def fetch_iem(start: datetime, end: datetime) -> list[tuple[datetime, float]]:
    """Sikeston altimeter readings (CT, inHg) between start and end."""
    s = start.astimezone(CLUB_TZ)
    e = end.astimezone(CLUB_TZ)
    params = [("station", STATION), ("data", "alti"),
              ("sts", s.isoformat(timespec="minutes")), ("ets", e.isoformat(timespec="minutes")),
              ("tz", "America/Chicago"), ("format", "onlycomma"), ("missing", "M"),
              ("report_type", "3"), ("report_type", "4")]
    try:
        r = requests.get("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py", params=params, timeout=TIMEOUT * 2)
        if r.status_code != 200:
            return []
        return _iem_rows(r.text)
    except Exception:
        return []


def _om_rows(payload) -> list[tuple[datetime, float]]:
    h = (payload or {}).get("hourly") or {}
    out = []
    for t, v in zip(h.get("time") or [], h.get("pressure_msl") or []):
        p = hpa_to_inhg(v)
        if p is not None:
            out.append((datetime.fromisoformat(t).replace(tzinfo=CLUB_TZ), p))
    return sorted(out, key=lambda x: x[0])


def fetch_open_meteo(start: datetime, end: datetime, today: date | None = None) -> list[tuple[datetime, float]]:
    """Open-Meteo hourly sea-level pressure (CT, inHg): archive for past days, forecast for today."""
    today = today or datetime.now(CLUB_TZ).date()
    s, e = start.astimezone(CLUB_TZ).date(), end.astimezone(CLUB_TZ).date()
    rows: dict[datetime, float] = {}
    jobs = []
    if s < today:
        jobs.append(("https://archive-api.open-meteo.com/v1/archive", s, min(e, today - timedelta(days=1))))
    if e >= today:
        jobs.append(("https://api.open-meteo.com/v1/forecast", max(s, today), e))
    for url, a, b in jobs:
        try:
            r = requests.get(url, params={
                "latitude": FARM_LAT, "longitude": FARM_LON, "hourly": "pressure_msl",
                "timezone": "America/Chicago", "start_date": a.isoformat(), "end_date": b.isoformat()}, timeout=TIMEOUT)
            if r.status_code == 200:
                for t, v in _om_rows(r.json()):
                    rows[t] = v
        except Exception:
            pass
    # The archive can lag a few days behind: fill recent past days it doesn't have yet from the forecast API.
    if s < today:
        last_past = min(e, today - timedelta(days=1))
        have_days = {t.date() for t in rows}
        if any((s + timedelta(days=i)) not in have_days for i in range((last_past - s).days + 1)):
            try:
                r = requests.get("https://api.open-meteo.com/v1/forecast", params={
                    "latitude": FARM_LAT, "longitude": FARM_LON, "hourly": "pressure_msl",
                    "timezone": "America/Chicago", "past_days": 92, "forecast_days": 1}, timeout=TIMEOUT)
                if r.status_code == 200:
                    for t, v in _om_rows(r.json()):
                        if t.date() not in have_days and s <= t.date() <= last_past:
                            rows[t] = v
            except Exception:
                pass
    return sorted(rows.items(), key=lambda x: x[0])


def nearest(series: list[tuple[datetime, float]], target: datetime, max_gap: timedelta = MAX_GAP,
            not_after: datetime | None = None):
    """Reading closest to target within max_gap (optionally only readings at or before not_after)."""
    tu = target.astimezone(timezone.utc)
    best = None
    for t, v in series:
        if not_after is not None and t.astimezone(timezone.utc) > not_after.astimezone(timezone.utc):
            continue
        gap = abs(t.astimezone(timezone.utc) - tu)
        if gap <= max_gap and (best is None or gap < best[0]):
            best = (gap, t, v)
    return None if best is None else (best[1], best[2])


def latest(series: list[tuple[datetime, float]], now: datetime, max_age: timedelta = timedelta(hours=3)):
    nu = now.astimezone(timezone.utc)
    past = [(t, v) for t, v in series if t.astimezone(timezone.utc) <= nu
            and nu - t.astimezone(timezone.utc) <= max_age]
    return max(past, key=lambda x: x[0].astimezone(timezone.utc)) if past else None


# ------------------------------------------------------------------ lookup
def _result(value, change, observed, source, target, early):
    return {
        "pressure_inhg": round(float(value), 2),
        "pressure_change_inhg": None if change is None else round(float(change), 2),
        "pressure_trend": trend_for(None if change is None else round(float(change), 2)),
        "pressure_observed_at": observed.astimezone(CLUB_TZ).isoformat(timespec="minutes"),
        "pressure_source": source,
        "target_time": target.astimezone(CLUB_TZ).isoformat(timespec="minutes"),
        "early": bool(early),
    }


def lookup_pressure(d: date, now: datetime | None = None, sunrises: dict | None = None,
                    iem: list | None = None, om: list | None = None) -> dict | None:
    """Pressure for record date d at legal shooting time. Returns a dict or None.

    sunrises / iem / om let a batch caller (backfill) pass pre-fetched data.
    """
    now = (now or datetime.now(CLUB_TZ)).astimezone(CLUB_TZ)
    today = now.date()
    if d > today:
        return None
    prev = d - timedelta(days=1)
    if sunrises is None:
        sunrises = fetch_sunrises(prev, d, today)
    if d not in sunrises:
        return None
    target = shooting_time(sunrises[d])
    prev_target = shooting_time(sunrises[prev]) if prev in sunrises else None
    early = d == today and now < target

    win_start = (prev_target or target - timedelta(days=1)) - timedelta(hours=3)
    win_end = max(target, now) + timedelta(hours=3) if d == today else target + timedelta(hours=3)

    sources = []
    sources.append((STATION_LABEL, iem if iem is not None else None, fetch_iem))
    sources.append((OPEN_METEO_LABEL, om if om is not None else None, lambda a, b: fetch_open_meteo(a, b, today)))
    for label, series, fetcher in sources:
        if series is None:
            series = fetcher(win_start, win_end)
        if not series:
            continue
        if early:
            cur = latest(series, now)
            if cur is None:
                continue
            ref_time = (cur[0].astimezone(timezone.utc) - timedelta(days=1)).astimezone(CLUB_TZ)
        else:
            cur = nearest(series, target)
            if cur is None:
                continue
            ref_time = prev_target
        change = None
        if ref_time is not None:
            ref = nearest(series, ref_time)
            if ref is not None:
                change = cur[1] - ref[1]
        return _result(cur[1], change, cur[0], label, target, early)
    return None


# ------------------------------------------------------------------ record helpers
def db_fields(res: dict | None) -> dict:
    """The five stored columns from a lookup result (all None when res is None)."""
    if not res:
        return {c: None for c in PRESSURE_COLUMNS}
    return {c: res.get(c) for c in PRESSURE_COLUMNS}


def parse_pressure(text) -> float | None:
    """Typed pressure -> inHg (2 decimals) if plausible (27.00-32.00), else None."""
    s = str(text or "").strip().lower().replace("inhg", "").replace('"', "").strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if 27.0 <= v <= 32.0:
        return round(v, 2)
    return None


def manual_fields(value: float) -> dict:
    return {"pressure_inhg": round(float(value), 2), "pressure_change_inhg": None, "pressure_trend": None,
            "pressure_observed_at": None, "pressure_source": MANUAL_LABEL}


def fill_blank_pressure(data: dict, lookup: Callable[[], dict | None]) -> tuple[dict, bool]:
    """Fill pressure only when the record has none. Returns (new_data, filled). Never raises."""
    out = dict(data)
    if out.get("pressure_inhg") is not None:
        return out, False
    try:
        res = lookup()
    except Exception:
        res = None
    if not res or res.get("pressure_inhg") is None:
        return out, False
    out.update(db_fields(res))
    return out, True


def _fmt_time(iso) -> str:
    try:
        t = datetime.fromisoformat(str(iso))
        return t.strftime("%I:%M %p").lstrip("0")
    except Exception:
        return ""


def format_pressure(row, with_source: bool = False) -> str:
    """'30.10 inHg, rising' (adds the reading time when it was taken before shooting time)."""
    try:
        v = row.get("pressure_inhg")
    except AttributeError:
        return ""
    if v is None or v == "":
        return ""
    try:
        if v != v:  # NaN
            return ""
        s = f"{float(v):.2f} inHg"
    except (TypeError, ValueError):
        return ""
    tr = row.get("pressure_trend")
    if isinstance(tr, str) and tr:
        s += f", {tr.lower()}"
    src = row.get("pressure_source")
    obs = row.get("pressure_observed_at")
    if obs and src != MANUAL_LABEL:
        tm = _fmt_time(obs)
        if tm:
            s += f" at {tm}"
    if with_source and isinstance(src, str) and src:
        s += f" ({src})"
    return s


def is_missing_pressure_column_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "pressure_" in text and (
        "column" in text or "pgrst204" in text or "42703" in text or "schema cache" in text
    )


def strip_pressure(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in ALL_PRESSURE_COLUMNS}


SQLITE_COLUMN_TYPES = {
    "pressure_inhg": "REAL", "pressure_change_inhg": "REAL", "pressure_trend": "TEXT",
    "pressure_observed_at": "TEXT", "pressure_source": "TEXT",
    "pressure_change_3h": "REAL", "pressure_change_12h": "REAL", "pressure_change_24h": "REAL",
    "pressure_change_plus_4h": "REAL", "pressure_low_48h": "REAL", "pressure_low_48h_hours": "REAL",
    "pressure_high_48h": "REAL", "pressure_high_48h_hours": "REAL", "pressure_phase": "TEXT",
}


# ================================================================== pressure curve + swing phase
# The hourly curve runs from CURVE_HOURS_BEFORE before to CURVE_HOURS_AFTER after legal shooting time.
CURVE_HOURS_BEFORE = 48
CURVE_HOURS_AFTER = 24

# ---- Phase thresholds (one place; change here only) --------------------------------------------
# All times are hours relative to legal shooting time (negative = before).
PHASE_CONFIG = {
    # Bottom: the lowest reading of the curve is within this many hours of shooting time.
    "bottom_within_h": 6,
    # Peak: the highest reading of the curve is within this many hours of shooting time.
    "peak_within_h": 6,
    # Rising: the low happened before shooting time, no more than this many hours earlier,
    # and pressure has risen at least "rising_min_rise" inHg since that low.
    "rising_low_within_h": 36,
    "rising_min_rise": 0.06,
    # Falling: pressure dropped at least this much over the 24 h before shooting time.
    "falling_24h_drop": 0.06,
    # Steady: the 24 h change is smaller than this (either direction) and nothing above matched.
    "steady_24h_change": 0.06,
}
PHASES = ["Falling", "Bottom", "Rising", "Peak", "Steady"]
PHASE_PENDING = "Pending"
PHASE_LABELS = {
    "Falling": "Falling (front approaching)",
    "Bottom": "Bottom (front passing)",
    "Rising": "Rising (behind front)",
    "Peak": "Peak (high overhead)",
    "Steady": "Steady",
    "Pending": "Pending (needs readings after the hunt)",
}
CURVE_COLUMNS = [
    "pressure_change_3h", "pressure_change_12h", "pressure_change_24h", "pressure_change_plus_4h",
    "pressure_low_48h", "pressure_low_48h_hours", "pressure_high_48h", "pressure_high_48h_hours",
    "pressure_phase",
]
ALL_PRESSURE_COLUMNS = PRESSURE_COLUMNS + CURVE_COLUMNS


def curve_window(target: datetime) -> tuple[datetime, datetime]:
    tu = target.astimezone(timezone.utc)
    return ((tu - timedelta(hours=CURVE_HOURS_BEFORE)).astimezone(CLUB_TZ),
            (tu + timedelta(hours=CURVE_HOURS_AFTER)).astimezone(CLUB_TZ))


def hourly_curve(series: list[tuple[datetime, float]], target: datetime) -> list[tuple[datetime, float]]:
    """One reading per clock hour (the one nearest the hour, within 30 min), from -48 h to +24 h."""
    start, end = curve_window(target)
    tu = target.astimezone(timezone.utc)
    out = []
    h = -CURVE_HOURS_BEFORE
    while h <= CURVE_HOURS_AFTER:
        hour_t = (tu + timedelta(hours=h)).astimezone(CLUB_TZ)
        # snap to the clock hour in local time
        snapped = hour_t.replace(minute=0, second=0, microsecond=0)
        if hour_t.minute >= 30:
            snapped = snapped + timedelta(hours=1)
        hit = nearest(series, snapped, timedelta(minutes=30))
        if hit is not None and start - timedelta(minutes=30) <= hit[0] <= end + timedelta(minutes=30):
            if not out or out[-1][0] != hit[0]:
                out.append((hit[0], round(float(hit[1]), 3)))
        h += 1
    return out


def _value_at(series, t: datetime, max_gap: timedelta = MAX_GAP):
    hit = nearest(series, t, max_gap)
    return None if hit is None else hit[1]


def _shift(t: datetime, hours: float) -> datetime:
    return (t.astimezone(timezone.utc) + timedelta(hours=hours)).astimezone(CLUB_TZ)


def _hours_between(a: datetime, b: datetime) -> float:
    return (a.astimezone(timezone.utc) - b.astimezone(timezone.utc)).total_seconds() / 3600.0


def curve_complete(curve: list[tuple[datetime, float]], target: datetime) -> bool:
    """True when the curve reaches about +24 h after shooting time (phase can be finalized)."""
    if not curve:
        return False
    return _hours_between(curve[-1][0], target) >= CURVE_HOURS_AFTER - 1.5


def classify_phase(p0, change_24h, low_hours, high_hours, complete: bool, cfg: dict | None = None) -> str | None:
    """Swing phase at shooting time. Priority: Bottom, Peak, Rising, Falling, Steady.

    Bottom / Peak / Rising need readings after shooting time, so an incomplete curve is Pending.
    """
    cfg = cfg or PHASE_CONFIG
    if not complete:
        return PHASE_PENDING
    if change_24h is None:
        return None
    if low_hours is not None and abs(low_hours) <= cfg["bottom_within_h"]:
        return "Bottom"
    if high_hours is not None and abs(high_hours) <= cfg["peak_within_h"]:
        return "Peak"
    if (low_hours is not None and -cfg["rising_low_within_h"] <= low_hours < -cfg["bottom_within_h"]
            and change_24h is not None and change_24h >= cfg["rising_min_rise"]):
        return "Rising"
    if change_24h is not None and change_24h <= -cfg["falling_24h_drop"] + 1e-9:
        return "Falling"
    if change_24h is not None and abs(change_24h) < cfg["steady_24h_change"]:
        return "Steady"
    # rose over 24 h but no low in the prior 36 h (e.g. a slow climb): call it Rising if it rose
    if change_24h is not None and change_24h >= cfg["rising_min_rise"]:
        return "Rising"
    return "Steady"


def derive_curve_fields(series: list[tuple[datetime, float]], target: datetime, p0: float | None,
                        now: datetime | None = None) -> dict:
    """Curve-derived fields for one record from one source's series (same source as p0)."""
    out = {c: None for c in CURVE_COLUMNS}
    if not series or p0 is None:
        return out
    curve = hourly_curve(series, target)
    for hrs, col in ((3, "pressure_change_3h"), (12, "pressure_change_12h"), (24, "pressure_change_24h")):
        v = _value_at(series, _shift(target, -hrs))
        if v is not None:
            out[col] = round(p0 - v, 2)
    plus4_t = _shift(target, 4)
    if now is None or plus4_t <= now:
        v = _value_at(series, plus4_t)
        if v is not None:
            out["pressure_change_plus_4h"] = round(v - p0, 2)
    if curve:
        lo = min(curve, key=lambda x: (x[1], abs(_hours_between(x[0], target))))
        hi = max(curve, key=lambda x: (x[1], -abs(_hours_between(x[0], target))))
        out["pressure_low_48h"] = round(lo[1], 2)
        out["pressure_low_48h_hours"] = round(_hours_between(lo[0], target), 1)
        out["pressure_high_48h"] = round(hi[1], 2)
        out["pressure_high_48h_hours"] = round(_hours_between(hi[0], target), 1)
    complete = curve_complete(curve, target)
    out["pressure_phase"] = classify_phase(p0, out["pressure_change_24h"], out["pressure_low_48h_hours"],
                                           out["pressure_high_48h_hours"], complete)
    return out


def _curve_days_covered(curve, start: datetime, end: datetime) -> bool:
    return bool(curve)


def lookup_pressure_full(d: date, now: datetime | None = None, sunrises: dict | None = None,
                         iem: list | None = None, om: list | None = None) -> dict | None:
    """lookup_pressure + curve-derived fields + the hourly curve rows (same source throughout).

    If the Sikeston reading at shooting time exists but Sikeston's curve stops well short of
    +24 h (station outage) and the day is over, the whole lookup is redone from Open-Meteo so
    the reading, trend and curve still come from one source.

    Returns the lookup dict with CURVE_COLUMNS added and "curve": [(datetime, inHg), ...], or None.
    """
    now = (now or datetime.now(CLUB_TZ)).astimezone(CLUB_TZ)
    today = now.date()
    if d > today:
        return None
    prev = d - timedelta(days=1)
    if sunrises is None:
        sunrises = fetch_sunrises(prev, d, today)
    if d not in sunrises:
        return None
    target = shooting_time(sunrises[d])
    win_start, win_end = curve_window(target)
    win_start, win_end = _shift(win_start, -2), _shift(win_end, 2)
    if iem is None:
        iem = fetch_iem(win_start, win_end)
    if om is None:
        om = fetch_open_meteo(win_start, win_end, today)

    def build(label, series):
        res = lookup_pressure(d, now=now, sunrises=sunrises,
                              iem=series if label == STATION_LABEL else [],
                              om=series if label == OPEN_METEO_LABEL else [])
        if not res or res["pressure_source"] != label:
            return None
        res.update(derive_curve_fields(series, target, res["pressure_inhg"], now=now))
        res["curve"] = hourly_curve(series, target)
        res["curve_source"] = label
        return res

    res = build(STATION_LABEL, iem) if iem else None
    if res is not None:
        curve = res["curve"]
        day_over = d < today
        short = (not curve) or _hours_between(curve[-1][0], target) < CURVE_HOURS_AFTER - 3
        if day_over and short and om:
            alt = build(OPEN_METEO_LABEL, om)
            if alt is not None and alt["curve"] and _hours_between(alt["curve"][-1][0], target) >= CURVE_HOURS_AFTER - 3:
                alt["note"] = "Sikeston curve incomplete (station gap); Open-Meteo used for this record"
                return alt
        return res
    return build(OPEN_METEO_LABEL, om) if om else None


def db_fields_full(res: dict | None) -> dict:
    if not res:
        return {c: None for c in ALL_PRESSURE_COLUMNS}
    return {c: res.get(c) for c in ALL_PRESSURE_COLUMNS}


def curve_rows(res: dict | None) -> list[dict]:
    """Rows for pressure_hourly from a full lookup result."""
    if not res or not res.get("curve"):
        return []
    return [{"observed_at": t.astimezone(CLUB_TZ).isoformat(timespec="minutes"),
             "pressure_inhg": round(float(v), 3), "source": res.get("curve_source") or res.get("pressure_source")}
            for t, v in res["curve"]]


def manual_fields_full(value: float) -> dict:
    out = {c: None for c in ALL_PRESSURE_COLUMNS}
    out.update(manual_fields(value))
    return out


def curve_rows_iso(res: dict | None) -> list[dict]:
    """curve_rows that also accepts curve points whose time is already an ISO string (cached lookups)."""
    if not res or not res.get("curve"):
        return []
    rows = []
    for t, v in res["curve"]:
        ts = t if isinstance(t, str) else t.astimezone(CLUB_TZ).isoformat(timespec="minutes")
        rows.append({"observed_at": ts, "pressure_inhg": round(float(v), 3),
                     "source": res.get("curve_source") or res.get("pressure_source")})
    return rows


def _num_or_none(v):
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def describe_reading(row) -> str:
    """Short line under the pressure box: '30.09 inHg at 6:35 AM, falling vs yesterday (-0.16) - Sikeston KSIK'."""
    v = _num_or_none(row.get("pressure_inhg") if row is not None else None)
    if v is None:
        return ""
    parts = [f"{v:.2f} inHg"]
    tm = _fmt_time(row.get("pressure_observed_at")) if row.get("pressure_observed_at") else ""
    if tm and row.get("pressure_source") != MANUAL_LABEL:
        parts[0] += f" at {tm}"
    tr = row.get("pressure_trend")
    ch = _num_or_none(row.get("pressure_change_inhg"))
    if isinstance(tr, str) and tr:
        parts.append(f"{tr.lower()} vs yesterday" + (f" ({ch:+.2f})" if ch is not None else ""))
    ph = row.get("pressure_phase")
    if isinstance(ph, str) and ph:
        parts.append("phase: " + PHASE_LABELS.get(ph, ph).lower() if ph != PHASE_PENDING else "phase pending")
    src = row.get("pressure_source")
    line = ", ".join(parts)
    if isinstance(src, str) and src:
        line += f" — {src}"
    if row.get("early"):
        line += " (latest reading; shooting time hasn't come yet)"
    return line


def shooting_time_for(d: date) -> datetime | None:
    s = fetch_sunrises(d, d)
    return shooting_time(s[d]) if d in s else None


def rederive_from_curve(curve: list[tuple[datetime, float]], target: datetime, source: str,
                        observed_at: str | None = None) -> dict:
    """Recompute curve fields (and phase) from stored hourly rows of one source.

    p0 is the curve reading nearest shooting time. Trend vs the previous day uses the curve only when
    it reaches back 24 h (it starts 48 h before), so it is recomputed too.
    """
    p0 = _value_at(curve, target)
    out = {c: None for c in CURVE_COLUMNS}
    if p0 is None:
        return out
    out.update(derive_curve_fields(curve, target, p0, now=None))
    return out
