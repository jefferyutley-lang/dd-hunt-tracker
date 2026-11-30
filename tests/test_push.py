"""Web push + sunset reminder checks (no network, no Supabase). Run: python tests/test_push.py"""
import base64
import json
import os
import sys
import tempfile
import threading
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DD_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "t.db")
for k in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_ANON_KEY"):
    os.environ.pop(k, None)

from py_vapid import Vapid  # noqa: E402

_v = Vapid()
_v.generate_keys()
os.environ["VAPID_PRIVATE_KEY"] = base64.urlsafe_b64encode(
    _v.private_key.private_numbers().private_value.to_bytes(32, "big")).rstrip(b"=").decode()
os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)

import push_notify as pn  # noqa: E402
from duck_season import SEASON_WINDOWS, is_duck_season_day  # noqa: E402

CT = ZoneInfo("America/Chicago")
EP = "https://web.push.apple.com/AAAA"


def ep(n):
    return f"https://web.push.apple.com/{n}"


class FakeSender:
    def __init__(self, fail_status=None):
        self.calls, self.fail_status = [], fail_status

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.fail_status:
            class R:  # noqa: N801
                status_code = self.fail_status
            e = Exception("push failed")
            e.response = R()
            raise e


def store_with(jeff=True, others=("kyle", "caleb"), hunts=()):
    s = pn.MemoryStore(list(hunts))
    if jeff:
        s.upsert_subscription(ep("jeff1"), "p", "a", "jeff")
    for o in others:
        s.upsert_subscription(ep(o), "p", "a", o)
    return s


def hunt(i, d, loc="South Block", season="2026-2027", **sp):
    row = {"id": i, "date": d, "location": loc, "season": season}
    row.update({c: 0 for c in pn.SPECIES_DB_COLS})
    row.update(sp)
    return row


def at(y, m, d, hh, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=CT)


# ---- season window ----------------------------------------------------------
def test_season_windows():
    yes = [date(2026, 11, 26), date(2026, 11, 29), date(2026, 12, 7), date(2026, 12, 25), date(2027, 1, 30), date(2027, 1, 31)]
    no = [date(2026, 11, 25), date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 6), date(2027, 2, 1), date(2027, 2, 15), date(2028, 1, 31)]
    assert all(is_duck_season_day(d) for d in yes), [d for d in yes if not is_duck_season_day(d)]
    assert not any(is_duck_season_day(d) for d in no), [d for d in no if is_duck_season_day(d)]
    assert SEASON_WINDOWS == [(date(2026, 11, 26), date(2026, 11, 29)), (date(2026, 12, 7), date(2027, 1, 31))]


def test_species_cols_match_rollup():
    import hunt_rollup as hr
    assert pn.SPECIES_DB_COLS == [sp.lower().replace(" ", "_") for sp in hr.SPECIES]


# ---- sunset reminder ---------------------------------------------------------
SUNSET = lambda d: datetime(d.year, d.month, d.day, 16, 51, tzinfo=CT)  # noqa: E731


def check(now, store, state=None, sender=None):
    return pn.run_sunset_check(now, store=store, state=state or pn.SunsetState(), sunset_fn=SUNSET, sender=sender)


def test_sunset_off_season_never_fires_and_never_calls_network():
    s, snd = store_with(), FakeSender()
    called = []
    for d in [date(2026, 11, 30), date(2026, 12, 3), date(2026, 12, 6), date(2027, 2, 1)]:
        r = pn.run_sunset_check(at(d.year, d.month, d.day, 21), store=s, state=pn.SunsetState(),
                                sunset_fn=lambda x: called.append(x), sender=snd)
        assert r == "off_season"
    assert not snd.calls and not called and not s.events


def test_sunset_boundary_plus_one_hour():
    s, snd, st = store_with(), FakeSender(), pn.SunsetState()
    assert check(at(2026, 12, 7, 17, 50, 59), s, st, snd) == "too_early"      # 16:51 + 1h = 17:51
    assert not snd.calls
    assert check(at(2026, 12, 7, 17, 51, 0), s, st, snd) == "sent"
    assert len(snd.calls) == 1


def test_sunset_once_per_date_even_with_many_runs_and_fresh_state():
    s, snd = store_with(), FakeSender()
    st = pn.SunsetState()
    results = [check(at(2026, 12, 8, 18, m), s, st, snd) for m in range(0, 60, 5)]
    assert results.count("sent") == 1 and len(snd.calls) == 1
    # simulate a restart (new in-memory state): the DB claim still stops a second send
    assert check(at(2026, 12, 8, 21), s, pn.SunsetState(), snd) == "already_sent"
    assert len(snd.calls) == 1
    # next day sends again
    assert check(at(2026, 12, 9, 18), s, st, snd) == "sent" and len(snd.calls) == 2


def test_sunset_skipped_when_hunt_logged_and_late_hunt_means_no_second():
    s, snd = store_with(hunts=[hunt(1, "2026-11-29", mallard=5), hunt(2, "2026-11-29", teal=7)]), FakeSender()
    assert check(at(2026, 11, 29, 19), s, None, snd) == "hunt_logged"       # tonight: two hunts already logged
    assert not snd.calls
    s2, snd2, st2 = store_with(), FakeSender(), pn.SunsetState()
    assert check(at(2026, 12, 10, 18), s2, st2, snd2) == "sent"
    s2.hunts.append(hunt(9, "2026-12-10", mallard=3))                        # logged after the reminder
    assert check(at(2026, 12, 10, 19), s2, st2, snd2) == "already_done" and len(snd2.calls) == 1


def test_sunset_goes_only_to_jeff():
    s, snd = store_with(), FakeSender()
    assert check(at(2026, 12, 7, 19), s, None, snd) == "sent"
    assert len(snd.calls) == 1 and snd.calls[0]["subscription_info"]["endpoint"] == ep("jeff1")
    body = json.loads(snd.calls[0]["data"])
    assert body["body"] == "Nothing logged for today yet. Sunset was 4:51 PM. Open DD Hunt Tracker to log the hunt."
    assert body["title"] and body["url"] == "/?today=1"        # visible notification, opens Today


def test_sunset_waits_for_jeff_subscription_without_claiming():
    s, snd = store_with(jeff=False), FakeSender()
    assert check(at(2026, 12, 7, 19), s, None, snd) == "no_jeff_subscription"
    assert not s.events and not snd.calls
    s.upsert_subscription(ep("jeff1"), "p", "a", "jeff")
    assert check(at(2026, 12, 7, 19, 5), s, None, snd) == "sent"


def test_sunset_transient_failure_retries_then_dead_sub_removed():
    s, st = store_with(others=()), pn.SunsetState()
    bad = FakeSender(fail_status=500)
    assert check(at(2026, 12, 7, 19), s, st, bad) == "send_failed_will_retry" and not s.events
    good = FakeSender()
    assert check(at(2026, 12, 7, 19, 5), s, st, good) == "sent" and len(good.calls) == 1
    s2 = store_with(others=())
    gone = FakeSender(fail_status=410)
    assert check(at(2026, 12, 8, 19), s2, None, gone) == "sent"
    assert s2.list_subscriptions() == []                                    # 410 -> subscription removed


def test_sunset_unconfigured_is_quiet():
    key = os.environ.pop("VAPID_PRIVATE_KEY")
    try:
        assert check(at(2026, 12, 7, 19), store_with(), None, FakeSender()) == "push_not_configured"
    finally:
        os.environ["VAPID_PRIVATE_KEY"] = key


# ---- new-hunt ping -----------------------------------------------------------
def test_hunt_message_wording():
    t = date(2026, 11, 28)
    assert pn.hunt_message("South Block", 17, 67, 164, t, t) == "Hunt logged: South Block, 17 ducks. Today: 67. Season: 164."
    assert pn.hunt_message("Money", 1, 1, 1, t, t) == "Hunt logged: Money, 1 duck. Today: 1. Season: 1."
    assert pn.hunt_message("Money", 5, 20, 90, date(2026, 11, 27), t) == "Hunt logged: Money, 5 ducks. Nov 27: 20. Season: 90."


def _hunts():
    return [hunt(1, "2026-11-27", mallard=46), hunt(2, "2026-11-28", "South Block", gadwall=17),
            hunt(3, "2026-11-28", "Bar Pit", mallard=34), hunt(4, "2025-12-01", "Old", mallard=99, season="2025-2026")]


def test_new_hunt_default_is_jeff_only_and_includes_jeff_even_as_submitter():
    os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)
    s, snd = store_with(hunts=_hunts()), FakeSender()
    r = pn.notify_new_hunt(3, "jeff", store=s, sender=snd, today=date(2026, 11, 28))
    assert r["status"] == "sent" and r["audience"] == "jeff"
    assert [c["subscription_info"]["endpoint"] for c in snd.calls] == [ep("jeff1")]
    assert json.loads(snd.calls[0]["data"])["body"] == "Hunt logged: Bar Pit, 34 ducks. Today: 51. Season: 97."


def test_new_hunt_club_mode_skips_submitter_and_dedupes():
    os.environ["PUSH_NEW_HUNT_AUDIENCE"] = "club"
    try:
        s, snd = store_with(hunts=_hunts()), FakeSender()
        r = pn.notify_new_hunt(3, "kyle", store=s, sender=snd, today=date(2026, 11, 28))
        assert r["audience"] == "club"
        got = sorted(c["subscription_info"]["endpoint"] for c in snd.calls)
        assert got == sorted([ep("jeff1"), ep("caleb")])                    # not kyle (the submitter)
        assert pn.notify_new_hunt(3, "kyle", store=s, sender=snd)["status"] == "duplicate"   # save/edit again
        assert len(snd.calls) == 2
        assert pn.notify_new_hunt(999, "kyle", store=s, sender=snd)["status"] == "hunt_not_found"
    finally:
        os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)


def test_notifications_never_carry_names():
    s, snd = store_with(hunts=_hunts()), FakeSender()
    pn.notify_new_hunt(2, "kyle", store=s, sender=snd, today=date(2026, 11, 28))
    text = snd.calls[0]["data"].lower()
    assert "kyle" not in text and "caleb" not in text


def test_gone_subscription_pruned_on_new_hunt():
    s = store_with(others=(), hunts=_hunts())
    pn.notify_new_hunt(1, "x", store=s, sender=FakeSender(fail_status=404), today=date(2026, 11, 27))
    assert s.list_subscriptions() == []


def test_endpoint_allowlist():
    assert pn.endpoint_allowed("https://web.push.apple.com/abc")
    assert pn.endpoint_allowed("https://fcm.googleapis.com/fcm/send/abc")
    assert pn.endpoint_allowed("https://updates.push.services.mozilla.com/wpush/v2/abc")
    for bad in ["http://web.push.apple.com/a", "https://evil.example.com/a", "https://127.0.0.1/a",
                "https://web.push.apple.com.evil.com/a", "https://169.254.169.254/latest"]:
        assert not pn.endpoint_allowed(bad), bad


def test_public_key_derived_and_valid():
    pub = pn.vapid_public_key()
    raw = base64.urlsafe_b64decode(pub + "=" * (-len(pub) % 4))
    assert len(raw) == 65 and raw[0] == 4


# ---- HTTP endpoints (in-process server, mock web push) ------------------------
def test_http_endpoints():
    import club_auth
    import login_server as ls

    ls._store = pn.MemoryStore()
    sent = []
    real = pn._webpush
    pn._webpush = lambda **kw: sent.append(kw)
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ls.LoginHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def call(method, path, body=None, cookie=None, headers=None):
        h = {"Content-Type": "application/json"}
        if cookie:
            h["Cookie"] = f"{club_auth.AUTH_COOKIE}={cookie}"
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode(), r.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), ""

    try:
        tok = club_auth.issue_auth_session("jeff")
        assert call("GET", "/push/config")[0] == 401                               # no cookie
        assert call("POST", "/push/subscribe", {"subscription": {}})[0] == 401
        code, body, _ = call("GET", "/push/config", cookie=tok)
        cfg = json.loads(body)
        assert code == 200 and cfg["configured"] and cfg["audience"] == "jeff" and cfg["username"] == "jeff"
        assert "VAPID" not in body and os.environ["VAPID_PRIVATE_KEY"] not in body
        sub = {"endpoint": ep("dev1"), "keys": {"p256dh": "BPk", "auth": "au"}}
        assert call("POST", "/push/subscribe", {"subscription": {"endpoint": "https://evil.example/x", "keys": sub["keys"]}}, tok)[0] == 400
        assert call("POST", "/push/subscribe", {"subscription": sub}, tok, {"Origin": "https://evil.example"})[0] == 403
        assert call("POST", "/push/subscribe", {"subscription": sub}, tok)[0] == 200
        assert call("POST", "/push/subscribe", {"subscription": sub}, tok)[0] == 200   # idempotent
        assert len(ls._store.list_subscriptions(usernames=["jeff"])) == 1
        code, body, _ = call("POST", "/push/test", {"endpoint": ep("dev1")}, tok)
        assert code == 200 and json.loads(body)["sent"] == 1 and len(sent) == 1
        assert json.loads(sent[0]["data"])["body"].startswith("Test notification")
        assert call("POST", "/push/test", {}, tok)[0] == 429                         # cooldown
        other = club_auth.issue_auth_session("kyle")
        assert call("POST", "/push/unsubscribe", {"endpoint": ep("dev1")}, other)[0] == 200
        assert len(ls._store.list_subscriptions()) == 1                              # not kyle's device: untouched
        assert call("POST", "/push/unsubscribe", {"endpoint": ep("dev1")}, tok)[0] == 200
        assert ls._store.list_subscriptions() == []
        # internal endpoint refuses anything that came through the proxy
        assert call("POST", "/internal/hunt-logged", {"hunt_id": 1}, headers={"X-Forwarded-For": "1.2.3.4"})[0] == 403
        assert call("POST", "/internal/hunt-logged", {"hunt_id": 1})[0] == 202
        # notifications page needs a session
        code, body, _ = call("GET", "/notifications", cookie=tok)
        assert code == 200 and "Turn on notifications" in body and "Home Screen" in body
        code, _, final = call("GET", "/notifications")
        assert "/login" in final
    finally:
        pn._webpush = real
        srv.shutdown()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
