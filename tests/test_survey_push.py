"""Wildlife-survey push ping checks (no network, no Supabase). Run: python tests/test_survey_push.py"""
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
    s.surveys = [
        {"id": 7, "location": "Refuge Hole", "species": ["Mallard", "Gadwall", "Deer"]},
        {"id": 8, "location": "Money", "species": []},
        {"id": 9, "location": "Train Wreck",
         "species": ["Mallard", "Teal", "Pintail", "Widgeon", "Shoveler", "Geese", "Turkey", "Coyote"]},
    ]
    return s


def sent_to(snd):
    return sorted(c["subscription_info"]["endpoint"] for c in snd.calls)


def test_survey_message_wording():
    assert pn.survey_message("Refuge Hole", ["Mallard", "Gadwall", "Deer"]) == \
        "Wildlife survey logged: Refuge Hole. Seen: Mallard, Gadwall, Deer (3 species)."
    assert pn.survey_message("Money", ["Mallard"]) == "Wildlife survey logged: Money. Seen: Mallard."
    assert pn.survey_message("Money", []) == "Wildlife survey logged: Money. Nothing tagged."
    long = pn.survey_message("Train Wreck", ["A", "B", "C", "D", "E", "F", "G", "H"])
    assert long == "Wildlife survey logged: Train Wreck. Seen: A, B, C, D, E, F +2 more (8 species)."


def test_default_audience_is_jeff_only_even_when_jeff_submits():
    os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)
    s, snd = store_with(), FakeSender()
    r = pn.notify_new_survey(7, "jeff", store=s, sender=snd)
    assert r["status"] == "sent" and r["audience"] == "jeff"
    assert sent_to(snd) == [ep("jeff1")]
    p = json.loads(snd.calls[0]["data"])
    assert p["title"] == "DD Hunt Tracker" and p["url"] == "/?today=1" and p["tag"] == "survey-7"
    assert p["body"] == "Wildlife survey logged: Refuge Hole. Seen: Mallard, Gadwall, Deer (3 species)."
    assert s.events["survey:7"]["kind"] == "new_survey"          # logged to push_events like hunts


def test_club_mode_skips_submitter_and_dedupes():
    os.environ["PUSH_NEW_HUNT_AUDIENCE"] = "club"
    try:
        s, snd = store_with(), FakeSender()
        r = pn.notify_new_survey(7, "kyle", store=s, sender=snd)
        assert r["audience"] == "club"
        assert sent_to(snd) == sorted([ep("jeff1"), ep("caleb")])
        assert pn.notify_new_survey(7, "kyle", store=s, sender=snd)["status"] == "duplicate"
        assert len(snd.calls) == 2
        assert pn.notify_new_survey(999, "kyle", store=s, sender=snd)["status"] == "survey_not_found"
        assert "survey:999" not in s.events
    finally:
        os.environ.pop("PUSH_NEW_HUNT_AUDIENCE", None)


def test_survey_ping_never_carries_names():
    s, snd = store_with(), FakeSender()
    pn.notify_new_survey(7, "kyle", store=s, sender=snd)
    text = snd.calls[0]["data"].lower()
    assert "kyle" not in text and "caleb" not in text and "jeff" not in text


def test_survey_and_hunt_keys_do_not_collide():
    s, snd = store_with(), FakeSender()
    s.hunts = [{"id": 7, "date": "2026-12-20", "location": "Money", "season": "2026-2027", "mallard": 3}]
    assert pn.notify_new_hunt(7, "kyle", store=s, sender=snd)["status"] == "sent"
    assert pn.notify_new_survey(7, "kyle", store=s, sender=snd)["status"] == "sent"
    assert set(s.events) == {"hunt:7", "survey:7"}


def test_gone_subscription_pruned_on_survey():
    s = store_with(others=())
    pn.notify_new_survey(8, "x", store=s, sender=FakeSender(fail_status=404))
    assert s.list_subscriptions() == []


def test_unconfigured_is_quiet():
    key = os.environ.pop("VAPID_PRIVATE_KEY")
    try:
        s = store_with()
        assert pn.notify_new_survey(7, "jeff", store=s, sender=FakeSender())["status"] == "push_not_configured"
        assert s.events == {}
    finally:
        os.environ["VAPID_PRIVATE_KEY"] = key


def test_app_calls_survey_ping_after_save_only():
    app = (ROOT / "app.py").read_text()
    save = app.index("sid = add_wildlife_survey(")
    ping = app.index("notify_new_survey_async(sid, st.session_state.username)")
    assert save < ping < app.index('st.success(f"Survey #{sid} saved')
    assert app.count("notify_new_survey_async(") == 2          # definition + the one survey save
    assert "notify_new_hunt_async(new_id, st.session_state.username)" in app   # hunt ping unchanged


def test_internal_survey_endpoint():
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
        assert call("/internal/survey-logged", {"survey_id": 7}, {"X-Forwarded-For": "1.2.3.4"}) == 403
        assert call("/internal/survey-logged", {}) == 400
        assert call("/internal/survey-logged", {"survey_id": 7, "submitter": "kyle"}) == 202
        for _ in range(50):
            if sent:
                break
            time.sleep(0.1)
        assert len(sent) == 1
        assert json.loads(sent[0]["data"])["body"].startswith("Wildlife survey logged: Refuge Hole.")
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
