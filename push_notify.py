"""Web Push for DD Hunt Tracker (iPhone Home Screen app, iOS 16.4+).

Plain Python only (no pandas / Streamlit / matplotlib) so it can live inside the
tiny login_server process on the 512 MB Render instance.

What it does
  * new-hunt ping when a hunt report is submitted (audience flag, see below)
  * new wildlife-survey ping when a survey is saved (same audience flag and rules as hunts)
  * new pumping ping when a well run is saved (same audience flag and rules as hunts)
  * sunset + 1 hour reminder to Jeff only, once per club date, only on active
    Missouri South Zone duck-season days (duck_season.py) and only if nothing
    was logged for that date
  * subscription storage (Supabase table push_subscriptions) with dead-endpoint
    cleanup (404/410)

Secrets
  * VAPID_PRIVATE_KEY (Render env var) is read from the environment only. It is
    never logged, committed or returned by any endpoint. The public key is derived
    from it at runtime, so the two can never get out of sync.
  * Subscription push keys (p256dh / auth) are never logged.

Env flags
  PUSH_NEW_HUNT_AUDIENCE   "jeff" (default)  -> new-hunt pings go only to Jeff
                           "club"            -> every subscribed member except the person who submitted
  VAPID_PRIVATE_KEY        raw base64url P-256 private key (required for sending)
  VAPID_SUBJECT            contact URL for the VAPID "sub" claim (default: the app URL)
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from typing import Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from duck_season import is_duck_season_day

CLUB_TZ = ZoneInfo("America/Chicago")
FARM_LAT, FARM_LON = 36.68218, -89.37869
JEFF_USERNAME = "jeff"          # display name for jeff / jeffery.utley@gmail.com / admin@ddhunt.com logins
APP_URL = "https://dd-hunt-tracker.onrender.com"
TODAY_URL = "/?today=1"
SUNSET_DELAY = timedelta(hours=1)
MAX_SUNSET_SEND_ATTEMPTS = 5

# Mirrors hunt_rollup.SPECIES (tests assert they match). Supabase hunts columns.
SPECIES_DB_COLS = ["mallard", "gadwall", "teal", "pintail", "wood_duck", "widgeon",
                   "shoveler", "canvasback", "redhead", "divers", "geese"]

# Only real browser push services may be stored/called (blocks SSRF via a forged endpoint).
ALLOWED_PUSH_HOSTS = ("web.push.apple.com", ".push.apple.com", "fcm.googleapis.com",
                      "android.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com")


def log(msg: str) -> None:
    sys.stderr.write(f"push: {msg}\n")
    sys.stderr.flush()


# ---------------------------------------------------------------- config
def vapid_private_key() -> str | None:
    v = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    return v or None


def vapid_subject() -> str:
    return (os.environ.get("VAPID_SUBJECT") or APP_URL).strip()


_PUB_CACHE: dict[str, str] = {}


def vapid_public_key() -> str | None:
    """Public key as base64url (what PushManager.subscribe wants), derived from the private key."""
    priv = vapid_private_key()
    if not priv:
        return None
    if priv in _PUB_CACHE:
        return _PUB_CACHE[priv]
    try:
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid

        pub = Vapid.from_string(priv).public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        out = base64.urlsafe_b64encode(pub).rstrip(b"=").decode()
    except Exception as exc:
        log(f"could not derive public key ({type(exc).__name__})")
        return None
    _PUB_CACHE[priv] = out
    return out


def push_configured() -> bool:
    return bool(vapid_private_key())


def new_hunt_audience() -> str:
    """'jeff' (default, safe) or 'club'. Read on every send so a Render env change is all it takes."""
    v = (os.environ.get("PUSH_NEW_HUNT_AUDIENCE") or "jeff").strip().lower()
    return "club" if v in ("club", "all", "everyone", "members") else "jeff"


def endpoint_allowed(endpoint: str) -> bool:
    try:
        u = urlparse(endpoint)
    except Exception:
        return False
    if u.scheme != "https" or not u.hostname or len(endpoint) > 2048:
        return False
    host = u.hostname.lower()
    return any(host == h or (h.startswith(".") and host.endswith(h)) for h in ALLOWED_PUSH_HOSTS)


def endpoint_host(endpoint: str) -> str:
    try:
        return urlparse(endpoint).hostname or "?"
    except Exception:
        return "?"


# ---------------------------------------------------------------- stores
def _hunt_total(row: dict) -> int:
    return sum(int(row.get(c) or 0) for c in SPECIES_DB_COLS)


class MemoryStore:
    """In-memory store for tests / local dev without Supabase."""

    def __init__(self, hunts: list[dict] | None = None):
        self.subs: dict[str, dict] = {}
        self.events: dict[str, dict] = {}
        self.hunts: list[dict] = list(hunts or [])
        self.surveys: list[dict] = []
        self.well_runs: list[dict] = []
        self._lock = threading.Lock()

    def upsert_subscription(self, endpoint, p256dh, auth, username, user_agent="") -> None:
        with self._lock:
            old = self.subs.get(endpoint, {})
            self.subs[endpoint] = {"endpoint": endpoint, "p256dh": p256dh, "auth": auth, "username": username,
                                   "user_agent": user_agent, "enabled": True,
                                   "created_at": old.get("created_at") or time.time(), "last_seen": time.time()}

    def get_subscription(self, endpoint):
        return dict(self.subs[endpoint]) if endpoint in self.subs else None

    def delete_subscription(self, endpoint) -> None:
        with self._lock:
            self.subs.pop(endpoint, None)

    def list_subscriptions(self, usernames=None, exclude_usernames=None) -> list[dict]:
        out = []
        for s in list(self.subs.values()):
            if not s.get("enabled", True):
                continue
            u = (s["username"] or "").lower()
            if usernames is not None and u not in {x.lower() for x in usernames}:
                continue
            if exclude_usernames and u in {x.lower() for x in exclude_usernames}:
                continue
            out.append(dict(s))
        return out

    def record_result(self, endpoint, ok: bool, error: str = "") -> None:
        if endpoint in self.subs:
            self.subs[endpoint]["last_ok"] = ok
            self.subs[endpoint]["last_error"] = error

    def claim_event(self, key, kind, detail="") -> bool:
        with self._lock:
            if key in self.events:
                return False
            self.events[key] = {"kind": kind, "detail": detail}
            return True

    def release_event(self, key) -> None:
        with self._lock:
            self.events.pop(key, None)

    def hunt_by_id(self, hunt_id):
        for h in self.hunts:
            if str(h.get("id")) == str(hunt_id):
                return dict(h)
        return None

    def hunts_for_season(self, season) -> list[dict]:
        return [dict(h) for h in self.hunts if h.get("season") == season]

    def hunt_exists_on(self, d: date) -> bool:
        return any(str(h.get("date"))[:10] == d.isoformat() for h in self.hunts)

    def survey_by_id(self, survey_id):
        for sv in self.surveys:
            if str(sv.get("id")) == str(survey_id):
                return dict(sv)
        return None

    def well_run_by_id(self, run_id):
        for wr in self.well_runs:
            if str(wr.get("id")) == str(run_id):
                return dict(wr)
        return None


class SupabaseStore:
    """Supabase-backed store (anon key, RLS policies in supabase_push.sql)."""

    def __init__(self, client):
        self.c = client

    # --- subscriptions
    def upsert_subscription(self, endpoint, p256dh, auth, username, user_agent="") -> None:
        now = datetime.now(ZoneInfo("UTC")).isoformat()
        self.c.table("push_subscriptions").upsert({
            "endpoint": endpoint, "p256dh": p256dh, "auth": auth, "username": username,
            "user_agent": (user_agent or "")[:300], "enabled": True, "last_seen": now,
        }, on_conflict="endpoint").execute()

    def get_subscription(self, endpoint):
        rows = self.c.table("push_subscriptions").select("*").eq("endpoint", endpoint).limit(1).execute().data or []
        return rows[0] if rows else None

    def delete_subscription(self, endpoint) -> None:
        self.c.table("push_subscriptions").delete().eq("endpoint", endpoint).execute()

    def list_subscriptions(self, usernames=None, exclude_usernames=None) -> list[dict]:
        rows = self.c.table("push_subscriptions").select("*").eq("enabled", True).execute().data or []
        out = []
        for s in rows:
            u = (s.get("username") or "").lower()
            if usernames is not None and u not in {x.lower() for x in usernames}:
                continue
            if exclude_usernames and u in {x.lower() for x in exclude_usernames}:
                continue
            out.append(s)
        return out

    def record_result(self, endpoint, ok: bool, error: str = "") -> None:
        try:
            upd = {"last_error": None if ok else error[:200]}
            if ok:
                upd["last_success_at"] = datetime.now(ZoneInfo("UTC")).isoformat()
            self.c.table("push_subscriptions").update(upd).eq("endpoint", endpoint).execute()
        except Exception:
            pass

    # --- once-only events
    def claim_event(self, key, kind, detail="") -> bool:
        try:
            self.c.table("push_events").insert({"event_key": key, "kind": kind, "detail": detail[:200]}).execute()
            return True
        except Exception as exc:
            if "23505" in str(exc) or "duplicate key" in str(exc).lower():
                return False
            raise

    def release_event(self, key) -> None:
        try:
            self.c.table("push_events").delete().eq("event_key", key).execute()
        except Exception:
            pass

    # --- hunts (read-only)
    def _cols(self) -> str:
        return ",".join(["id", "date", "location", "season"] + SPECIES_DB_COLS)

    def hunt_by_id(self, hunt_id):
        rows = self.c.table("hunts").select(self._cols()).eq("id", hunt_id).limit(1).execute().data or []
        return rows[0] if rows else None

    def hunts_for_season(self, season) -> list[dict]:
        return self.c.table("hunts").select(self._cols()).eq("season", season).execute().data or []

    def hunt_exists_on(self, d: date) -> bool:
        rows = self.c.table("hunts").select("id").eq("date", d.isoformat()).limit(1).execute().data or []
        return bool(rows)

    def survey_by_id(self, survey_id):
        rows = (self.c.table("wildlife_surveys")
                .select("id, observed_at, location, wildlife_survey_sightings(species)")
                .eq("id", survey_id).limit(1).execute().data or [])
        if not rows:
            return None
        row = dict(rows[0])
        seen = []
        for sg in row.pop("wildlife_survey_sightings", None) or []:
            sp = (sg.get("species") or "").strip() if isinstance(sg, dict) else ""
            if sp and sp not in seen:
                seen.append(sp)
        row["species"] = seen
        return row

    def well_run_by_id(self, run_id):
        rows = (self.c.table("well_runs")
                .select("id, well, on_date, on_time, off_date, off_time")
                .eq("id", run_id).limit(1).execute().data or [])
        return dict(rows[0]) if rows else None


def default_store():
    """Supabase when configured (same env as the app), otherwise an in-memory store."""
    from club_auth import get_supabase_client, use_supabase

    if use_supabase():
        return SupabaseStore(get_supabase_client())
    return _LOCAL_MEMORY


_LOCAL_MEMORY = MemoryStore()


# ---------------------------------------------------------------- sending
def _webpush(**kw):
    from pywebpush import webpush  # imported lazily: keeps idle memory low

    return webpush(**kw)


def send_one(sub: dict, payload: dict, ttl: int = 6 * 3600, sender: Callable | None = None) -> str:
    """Send one push. Returns 'ok', 'gone' (404/410 - remove it) or 'error'. Never raises."""
    priv = vapid_private_key()
    if not priv:
        return "error"
    sender = sender or _webpush
    info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
    try:
        sender(subscription_info=info, data=json.dumps(payload), vapid_private_key=priv,
               vapid_claims={"sub": vapid_subject()}, ttl=ttl, timeout=15)
        return "ok"
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):
            return "gone"
        log(f"send failed host={endpoint_host(sub['endpoint'])} status={status} type={type(exc).__name__}")
        return "error"


def deliver(subs: list[dict], payload: dict, store, ttl: int = 6 * 3600, sender: Callable | None = None) -> dict:
    """Send to every sub; prune dead ones; record results. Returns {'ok','gone','error'} counts."""
    counts = {"ok": 0, "gone": 0, "error": 0}
    for s in subs:
        res = send_one(s, payload, ttl=ttl, sender=sender)
        counts[res] += 1
        if res == "gone":
            store.delete_subscription(s["endpoint"])
        else:
            store.record_result(s["endpoint"], res == "ok", "" if res == "ok" else "send failed")
    return counts


def make_payload(body: str, tag: str, url: str = TODAY_URL, title: str = "DD Hunt Tracker") -> dict:
    # Apple requires a visible notification for every push: always title + body (never silent).
    return {"title": title, "body": body, "tag": tag, "url": url}


# ---------------------------------------------------------------- new-hunt ping
def hunt_message(location: str, n: int, day_total: int, season_total: int, hunt_date: date, today: date) -> str:
    ducks = f"{n} duck{'s' if n != 1 else ''}"
    head = f"Hunt logged: {location.strip()}, {ducks}." if (location or "").strip() else f"Hunt logged: {ducks}."
    day_label = "Today" if hunt_date == today else f"{hunt_date.strftime('%b')} {hunt_date.day}"
    return f"{head} {day_label}: {day_total}. Season: {season_total}."


def notify_new_hunt(hunt_id, submitter: str = "", store=None, sender: Callable | None = None,
                    today: date | None = None) -> dict:
    """Ping members that a hunt was logged. Dedupes per hunt id; names are never included."""
    if not push_configured():
        return {"status": "push_not_configured"}
    store = store or default_store()
    key = f"hunt:{hunt_id}"
    if not store.claim_event(key, "new_hunt", f"submitter={submitter}"):
        return {"status": "duplicate"}
    hunt = store.hunt_by_id(hunt_id)
    if not hunt:
        store.release_event(key)
        return {"status": "hunt_not_found"}
    hdate = date.fromisoformat(str(hunt["date"])[:10])
    rows = store.hunts_for_season(hunt.get("season"))
    day_total = sum(_hunt_total(r) for r in rows if str(r.get("date"))[:10] == hdate.isoformat())
    season_total = sum(_hunt_total(r) for r in rows)
    today = today or datetime.now(CLUB_TZ).date()
    body = hunt_message(hunt.get("location") or "", _hunt_total(hunt), day_total, season_total, hdate, today)

    audience = new_hunt_audience()
    if audience == "club":
        # members get it; the person who just submitted does not
        subs = store.list_subscriptions(exclude_usernames=[submitter] if submitter else None)
    else:
        # test mode: Jeff only, even when Jeff is the one who submitted (that is the test)
        subs = store.list_subscriptions(usernames=[JEFF_USERNAME])
    if not subs:
        return {"status": "no_subscribers", "audience": audience}
    counts = deliver(subs, make_payload(body, tag=f"hunt-{hunt_id}"), store, sender=sender)
    log(f"new hunt {hunt_id}: audience={audience} sent={counts}")
    return {"status": "sent", "audience": audience, "counts": counts, "body": body}


# ---------------------------------------------------------------- new wildlife-survey ping
SURVEY_MAX_SPECIES = 6


def survey_message(location: str, species: list[str] | None) -> str:
    """Name-free, like the hunt ping: location + what was seen (surveys record species, not counts)."""
    loc = (location or "").strip()
    head = f"Wildlife survey logged: {loc}." if loc else "Wildlife survey logged."
    seen = []
    for sp in species or []:
        sp = (sp or "").strip()
        if sp and sp not in seen:
            seen.append(sp)
    if not seen:
        return f"{head} Nothing tagged."
    shown = ", ".join(seen[:SURVEY_MAX_SPECIES])
    extra = len(seen) - SURVEY_MAX_SPECIES
    if extra > 0:
        shown += f" +{extra} more"
    n = len(seen)
    return f"{head} Seen: {shown} ({n} species)." if n > 1 else f"{head} Seen: {shown}."


def notify_new_survey(survey_id, submitter: str = "", store=None, sender: Callable | None = None) -> dict:
    """Ping members that a wildlife survey was saved. Same audience flag, submitter rule and
    per-id dedupe (push_events key survey:<id>) as the hunt ping; names are never included."""
    if not push_configured():
        return {"status": "push_not_configured"}
    store = store or default_store()
    key = f"survey:{survey_id}"
    if not store.claim_event(key, "new_survey", f"submitter={submitter}"):
        return {"status": "duplicate"}
    try:
        survey = store.survey_by_id(survey_id)
    except Exception:
        store.release_event(key)
        raise
    if not survey:
        store.release_event(key)
        return {"status": "survey_not_found"}
    body = survey_message(survey.get("location") or "", survey.get("species") or [])

    audience = new_hunt_audience()
    if audience == "club":
        subs = store.list_subscriptions(exclude_usernames=[submitter] if submitter else None)
    else:
        subs = store.list_subscriptions(usernames=[JEFF_USERNAME])
    if not subs:
        return {"status": "no_subscribers", "audience": audience}
    counts = deliver(subs, make_payload(body, tag=f"survey-{survey_id}"), store, sender=sender)
    log(f"new survey {survey_id}: audience={audience} sent={counts}")
    return {"status": "sent", "audience": audience, "counts": counts, "body": body}



# ---------------------------------------------------------------- new pumping (well run) ping
def _pump_day(d) -> str:
    dt = date.fromisoformat(str(d)[:10])
    return f"{dt.strftime('%b')} {dt.day}"


def _pump_clock(t) -> str:
    hh, mm = str(t)[:5].split(":")
    h = int(hh)
    return f"{h % 12 or 12}:{mm} {'AM' if h < 12 else 'PM'}"


def _pump_when(d, t) -> str:
    out = _pump_day(d)
    if t:
        out += f" at {_pump_clock(t)}"
    return out


def _pump_hours(run: dict):
    """Runtime in hours, same rule as the Pumping page: a missing time counts as midnight."""
    if not run.get("on_date") or not run.get("off_date"):
        return None
    try:
        def _dt(d, t):
            return datetime.fromisoformat(f"{str(d)[:10]}T{str(t)[:5] if t else '00:00'}")
        hrs = (_dt(run["off_date"], run.get("off_time")) - _dt(run["on_date"], run.get("on_time"))).total_seconds() / 3600
        return max(0.0, hrs)
    except Exception:
        return None


def _pump_hrs_label(h: float) -> str:
    txt = f"{h:.1f}".rstrip("0").rstrip(".")
    return f"{txt} hr" if txt == "1" else f"{txt} hrs"


def pumping_message(run: dict) -> str:
    """Name-free, like the hunt ping. Built only from the well-run fields: well, on/off date and time.
    Notes are left out (free text, can be long)."""
    well = (run.get("well") or "").strip()
    head = f"Pumping logged: {well} well." if well else "Pumping logged."
    on_d, off_d = run.get("on_date"), run.get("off_date")
    if on_d and off_d:
        msg = f"{head} On {_pump_when(on_d, run.get('on_time'))}, off {_pump_when(off_d, run.get('off_time'))}"
        hrs = _pump_hours(run)
        if hrs is not None:
            msg += f" ({_pump_hrs_label(hrs)})"
        return msg + "."
    if on_d:
        return f"{head} Turned on {_pump_when(on_d, run.get('on_time'))}, still running."
    if off_d:
        return f"{head} Turned off {_pump_when(off_d, run.get('off_time'))}."
    return head


def notify_new_pumping(run_id, submitter: str = "", store=None, sender: Callable | None = None) -> dict:
    """Ping members that a well run was saved. Same audience flag, submitter rule and per-id dedupe
    (push_events key pumping:<id>) as the hunt ping; names are never included."""
    if not push_configured():
        return {"status": "push_not_configured"}
    store = store or default_store()
    key = f"pumping:{run_id}"
    if not store.claim_event(key, "new_pumping", f"submitter={submitter}"):
        return {"status": "duplicate"}
    try:
        run = store.well_run_by_id(run_id)
    except Exception:
        store.release_event(key)
        raise
    if not run:
        store.release_event(key)
        return {"status": "run_not_found"}
    body = pumping_message(run)

    audience = new_hunt_audience()
    if audience == "club":
        subs = store.list_subscriptions(exclude_usernames=[submitter] if submitter else None)
    else:
        subs = store.list_subscriptions(usernames=[JEFF_USERNAME])
    if not subs:
        return {"status": "no_subscribers", "audience": audience}
    counts = deliver(subs, make_payload(body, tag=f"pumping-{run_id}"), store, sender=sender)
    log(f"new pumping run {run_id}: audience={audience} sent={counts}")
    return {"status": "sent", "audience": audience, "counts": counts, "body": body}


# ---------------------------------------------------------------- sunset reminder
def fetch_sunset(d: date) -> datetime | None:
    """Sunset for `d` at the farm from Open-Meteo, as a tz-aware America/Chicago datetime."""
    import requests

    try:
        r = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": FARM_LAT, "longitude": FARM_LON, "daily": "sunset",
            "timezone": "America/Chicago", "start_date": d.isoformat(), "end_date": d.isoformat()}, timeout=10)
        r.raise_for_status()
        val = (r.json().get("daily", {}).get("sunset") or [None])[0]
        if not val:
            return None
        return datetime.fromisoformat(val).replace(tzinfo=CLUB_TZ)
    except Exception as exc:
        log(f"sunset lookup failed ({type(exc).__name__})")
        return None


def sunset_message(sunset: datetime) -> str:
    t = sunset.astimezone(CLUB_TZ).strftime("%I:%M %p").lstrip("0")
    return f"Nothing logged for today yet. Sunset was {t}. Open DD Hunt Tracker to log the hunt."


class SunsetState:
    """In-memory helper so the 5-minute loop stays cheap. The real once-per-date guard is the DB claim."""

    def __init__(self):
        self.sunsets: dict[date, datetime] = {}
        self.done: set[date] = set()
        self.attempts: dict[date, int] = {}


def run_sunset_check(now: datetime, store=None, state: SunsetState | None = None,
                     sunset_fn: Callable[[date], datetime | None] = fetch_sunset,
                     sender: Callable | None = None, windows=None) -> str:
    """One pass of the reminder logic. Safe to call as often as you like."""
    state = state or SunsetState()
    now = now.astimezone(CLUB_TZ)
    d = now.date()
    if not is_duck_season_day(d, windows):
        return "off_season"
    if d in state.done:
        return "already_done"
    if not push_configured():
        return "push_not_configured"
    store = store or default_store()
    sunset = state.sunsets.get(d)
    if sunset is None:
        sunset = sunset_fn(d)
        if sunset is None:
            return "no_sunset"
        state.sunsets[d] = sunset
    if now < sunset + SUNSET_DELAY:
        return "too_early"
    if store.hunt_exists_on(d):
        state.done.add(d)
        return "hunt_logged"
    subs = store.list_subscriptions(usernames=[JEFF_USERNAME])
    if not subs:
        return "no_jeff_subscription"       # nothing claimed, so it still goes out once he subscribes
    key = f"sunset:{d.isoformat()}"
    if not store.claim_event(key, "sunset", f"sunset={sunset.isoformat()}"):
        state.done.add(d)
        return "already_sent"
    counts = deliver(subs, make_payload(sunset_message(sunset), tag=f"sunset-{d.isoformat()}"),
                     store, ttl=2 * 3600, sender=sender)
    if counts["ok"] == 0 and counts["error"] > 0:
        state.attempts[d] = state.attempts.get(d, 0) + 1
        if state.attempts[d] < MAX_SUNSET_SEND_ATTEMPTS:
            store.release_event(key)         # transient failure: allow a retry on the next pass
            return "send_failed_will_retry"
    state.done.add(d)
    log(f"sunset reminder {d.isoformat()}: {counts}")
    return "sent"


def scheduler_loop(interval: int = 300, first_delay: int = 45) -> None:
    """Background loop (runs in a daemon thread inside login_server). Quiet outside the season."""
    state = SunsetState()
    time.sleep(first_delay)
    log("sunset scheduler running")
    while True:
        try:
            status = run_sunset_check(datetime.now(CLUB_TZ), state=state)
            if status not in ("off_season", "already_done", "too_early", "hunt_logged"):
                log(f"sunset check: {status}")
        except Exception as exc:
            log(f"sunset check error ({type(exc).__name__})")
        time.sleep(interval)


def start_scheduler() -> threading.Thread:
    t = threading.Thread(target=scheduler_loop, name="sunset-scheduler", daemon=True)
    t.start()
    return t
