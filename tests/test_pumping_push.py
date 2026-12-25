"""Pumping (well run) push ping checks (no network, no Supabase). Run: python tests/test_pumping_push.py"""
import base64
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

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

ROOT = Path(__file__).resolve().parents[1]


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


def store_with(jeff=True, others=("kyle", "caleb")):
    s = pn.MemoryStore()
    if jeff:
        s.upsert_subscription(ep("jeff1"), "p", "a", "jeff")
    for o in others:
        s.upsert_subscription(ep(o), "p", "a", o)
    s.well_runs = [
        # real-shaped rows from the Pumping page
        {"id": 3, "well": "Main", "on_date": "2026-11-21", "on_time": "08:30:00",
         "off_date": "2026-11-23", "off_time": "16:00:00", "notes": "Pumping into Refuge Pool", "created_by": "jeff"},
        {"id": 1, "well": "South Block", "on_date": "2026-10-04", "on_time": None,
         "off_date": "2026-10-18", "off_time": "04:30:00", "notes": "Unit was full.", "created_by": "Jeff"},
        {"id": 4, "well": "Main", "on_date": "2026-12-24", "on_time": "06:00:00",
         "off_date": None, "off_time": None, "notes": "", "created_by": "kyle"},
        {"id": 5, "well": "South Block", "on_date": None, "on_time": None,
         "off_date": None, "off_time": None, "notes": "Kyle checked it", "created_by": "kyle"},
    ]
    return s


def sent_to(snd):
    return sorted(c["subscription_info"]["endpoint"] for c in snd.calls)


def test_pumping_message_wording():
    assert pn.pumping_message({"well": "Main", "on_date": "2026-11-21", "on_time": "08:30:00",
                               "off_date": "2026-11-23", "off_time": "16:00:00"}) == \
        "Pumping logged: Main well. On Nov 21 at 8:30 AM, off Nov 23 at 4:00 PM (55.5 hrs)."
    # missing on time counts as midnight, like the Pumping page
    assert pn.pumping_message({"well": "South Block", "on_date": "2026-10-04", "on_time": None,
                               "off_date": "2026-10-18", "off_time": "04:30:00"}) == \
        "Pumping logged: South Block well. On Oct 4, off Oct 18 at 4:30 AM (340.5 hrs)."
    assert pn.pumping_message({"well": "Main", "on_date": "2026-12-24", "on_time": "06:00:00"}) == \
        "Pumping logged: Main well. Turned on Dec 24 at 6:00 AM, still running."
    assert pn.pumping_message({"well": "Main", "off_date": "2026-12-24", "off_time": "18:05"}) == \
        "Pumping logged: Main well. Turned off Dec 24 at 6:05 PM."
    assert pn.pumping_message({"well": "South Block"}) == "Pumping logged: South Block well."
    assert pn.pumping_message({}) == "Pumping logged."
    # exactly one hour
    assert pn.pumping_message({"well": "Main", "on_date": "2026-12-01", "on_time": "08:00",
                               "off_date": "2026-12-01", "off_time": "09:00"}).endswith("(1 hr).")
    # noon / midnight clocks
    assert "12:00 PM" in pn.pumping_message({"well": "Main", "on_date": "2026-12-01", "on_time": "12:00"})
    assert "12:15 AM" in pn.pumping_message({"well": "Main", "on_date": "2026-12-01", "on_time": "00:15"})


def test_default_audience_is_jeff_only_even_when_jeff_submits():
    os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)
    s, snd = store_with(), FakeSender()
    r = pn.notify_new_pumping(3, "jeff", store=s, sender=snd)
    assert r["status"] == "sent" and r["audience"] == "jeff"
    assert sent_to(snd) == [ep("jeff1")]
    p = json.loads(snd.calls[0]["data"])
    assert p["title"] == "DD Hunt Tracker" and p["url"] == "/?today=1" and p["tag"] == "pumping-3"
    assert p["body"] == "Pumping logged: Main well. On Nov 21 at 8:30 AM, off Nov 23 at 4:00 PM (55.5 hrs)."
    assert s.events["pumping:3"]["kind"] == "new_pumping"          # logged to push_events like hunts


def test_club_mode_skips_submitter_and_dedupes():
    os.environ["PUSH_NEW_HUNT_AUDIENCE"] = "club"
    try:
        s, snd = store_with(), FakeSender()
        r = pn.notify_new_pumping(3, "kyle", store=s, sender=snd)
        assert r["audience"] == "club"
        assert sent_to(snd) == sorted([ep("jeff1"), ep("caleb")])
        assert pn.notify_new_pumping(3, "kyle", store=s, sender=snd)["status"] == "duplicate"
        assert len(snd.calls) == 2
        assert pn.notify_new_pumping(999, "kyle", store=s, sender=snd)["status"] == "run_not_found"
        assert "pumping:999" not in s.events
        # jeff submits: jeff is skipped, the other members get it
        s2, snd2 = store_with(), FakeSender()
        pn.notify_new_pumping(4, "jeff", store=s2, sender=snd2)
        assert sent_to(snd2) == sorted([ep("kyle"), ep("caleb")])
    finally:
        os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)


def test_pumping_ping_never_carries_names():
    os.environ["PUSH_NEW_HUNT_AUDIENCE"] = "club"
    try:
        for rid in (1, 3, 4, 5):
            s, snd = store_with(), FakeSender()
            pn.notify_new_pumping(rid, "kyle", store=s, sender=snd)
            text = snd.calls[0]["data"].lower()
            assert "kyle" not in text and "caleb" not in text and "jeff" not in text, text
    finally:
        os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)


def test_pumping_keys_do_not_collide_with_hunt_or_survey():
    s, snd = store_with(), FakeSender()
    s.hunts = [{"id": 3, "date": "2026-12-20", "location": "Money", "season": "2026-2027", "mallard": 3}]
    s.surveys = [{"id": 3, "location": "Refuge Hole", "species": ["Mallard"]}]
    assert pn.notify_new_hunt(3, "kyle", store=s, sender=snd)["status"] == "sent"
    assert pn.notify_new_survey(3, "kyle", store=s, sender=snd)["status"] == "sent"
    assert pn.notify_new_pumping(3, "kyle", store=s, sender=snd)["status"] == "sent"
    assert set(s.events) == {"hunt:3", "survey:3", "pumping:3"}
    assert len(snd.calls) == 3


def test_gone_subscription_pruned_on_pumping():
    s = store_with(others=())
    pn.notify_new_pumping(1, "x", store=s, sender=FakeSender(fail_status=404))
    assert s.list_subscriptions() == []


def test_unconfigured_is_quiet():
    key = os.environ.pop("VAPID_PRIVATE_KEY")
    try:
        s = store_with()
        assert pn.notify_new_pumping(3, "jeff", store=s, sender=FakeSender())["status"] == "push_not_configured"
        assert s.events == {}
    finally:
        os.environ["VAPID_PRIVATE_KEY"] = key


def test_app_pings_on_new_run_save_only():
    app = (ROOT / "app.py").read_text()
    save = app.index("new_run_id = save_well_run(new)")
    ping = app.index("notify_new_pumping_async(new_run_id, st.session_state.username)")
    assert save < ping < app.index('st.success("Well run saved")')
    assert app.count("notify_new_pumping_async(") == 2          # definition + the one new-run save
    # edits and deletes never ping
    edit = app.index('save_well_run(upd, run_id=sel["id"])')
    assert "notify_new_pumping_async" not in app[edit:edit + 400]
    dele = app.index("delete_well_run(sel[\"id\"])")
    assert "notify_new_pumping_async" not in app[dele:dele + 400]
    # rainfall saves never ping
    assert app.count("notify_new_survey_async(") == 2          # survey ping unchanged
    assert "notify_new_hunt_async(new_id, st.session_state.username)" in app   # hunt ping unchanged


def test_save_well_run_returns_new_id_sqlite():
    import app  # noqa: F401  (streamlit import; no supabase env)
    assert not app.use_supabase()
    rid = app.save_well_run({"well": "Main", "on_date": "2026-12-24", "on_time": "06:00",
                             "off_date": None, "off_time": None, "notes": "", "created_by": "jeff"})
    assert isinstance(rid, int) and rid > 0
    rid2 = app.save_well_run({"well": "South Block", "on_date": None, "on_time": None,
                              "off_date": None, "off_time": None, "notes": "", "created_by": "jeff"})
    assert rid2 == rid + 1
    assert app.save_well_run({"notes": "edited"}, run_id=rid) is None     # update returns no id


def test_internal_pumping_endpoint():
    import club_auth  # noqa: F401
    import login_server as ls

    ls._store = store_with()
    sent = []
    real = pn._webpush
    pn._webpush = lambda **kw: sent.append(kw)
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ls.LoginHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def call(path, body, headers=None):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        assert call("/internal/pumping-logged", {"run_id": 3}, {"X-Forwarded-For": "1.2.3.4"}) == 403
        assert call("/internal/pumping-logged", {}) == 400
        assert call("/internal/pumping-logged", {"run_id": 3, "submitter": "kyle"}) == 202
        for _ in range(50):
            if sent:
                break
            time.sleep(0.1)
        assert len(sent) == 1
        assert json.loads(sent[0]["data"])["body"].startswith("Pumping logged: Main well.")
    finally:
        pn._webpush = real
        srv.shutdown()


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:
                fails += 1
                print("FAIL", name, repr(exc))
    sys.exit(1 if fails else 0)
