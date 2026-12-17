"""Club login: Adam's email aliases, password whitespace trimming, failed-login logging."""
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DD_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "t.db")
for k in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_ANON_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

import club_auth  # noqa: E402
from club_auth import (  # noqa: E402
    CLUB_USERS,
    authenticate,
    club_display_name,
    failed_login_log_line,
    login_failure_reason,
)

ADAM_PW = CLUB_USERS["adam"]["pw"]
ADAM_EMAILS = ["adam@adamhaleyrealty.com", "adam@haleyauctionsandrealty.com"]

ADAM_USERNAMES = [
    "adam",
    "Adam",
    "ADAM",
    " adam ",
    "adam@adamhaleyrealty.com",
    "adam@haleyauctionsandrealty.com",
    "Adam@AdamHaleyRealty.com",
    "  ADAM@HALEYAUCTIONSANDREALTY.COM  ",
    "\tadam@adamhaleyrealty.com\n",
]

PW_SPACES = [" " + ADAM_PW, ADAM_PW + " ", "  " + ADAM_PW + "  ", "\t" + ADAM_PW + "\n"]


def test_adam_aliases_share_password_and_role():
    for email in ADAM_EMAILS:
        assert CLUB_USERS[email] == CLUB_USERS["adam"]


@pytest.mark.parametrize("username", ADAM_USERNAMES)
def test_adam_usernames_authenticate_and_map_to_adam(username):
    result = authenticate(username, ADAM_PW)
    assert result is not None
    login_key, display, role = result
    assert display == "adam"
    assert role == CLUB_USERS["adam"]["role"]
    assert club_display_name(login_key) == "adam"


def test_existing_email_aliases_still_map_as_before():
    assert authenticate("JEFFERY.UTLEY@GMAIL.COM", CLUB_USERS["jeff"]["pw"])[1] == "jeff"
    assert authenticate("calebjutley@icloud.com", CLUB_USERS["caleb"]["pw"])[1] == "caleb"
    assert authenticate("penick.river@icloud.com", CLUB_USERS["penick"]["pw"])[1] == "penick"


@pytest.mark.parametrize("pw", PW_SPACES)
@pytest.mark.parametrize("username", ["adam"] + ADAM_EMAILS)
def test_password_leading_trailing_whitespace_is_accepted(username, pw):
    result = authenticate(username, pw)
    assert result is not None
    assert result[1] == "adam"


def test_wrong_password_or_capitalization_still_fails():
    assert authenticate("adam", ADAM_PW + "x") is None
    assert authenticate("adam", ADAM_PW.capitalize()) is None
    assert authenticate("adam", ADAM_PW.upper()) is None
    assert authenticate("adam", "") is None
    assert authenticate("adam", None) is None
    assert authenticate("adam", "   ") is None
    # inner whitespace is not ignored
    assert authenticate("adam", ADAM_PW[:2] + " " + ADAM_PW[2:]) is None


def test_unknown_email_still_fails():
    assert authenticate("adam@example.com", ADAM_PW) is None


def test_failure_reason():
    assert login_failure_reason("nobody") == "unknown_user"
    assert login_failure_reason("") == "unknown_user"
    assert login_failure_reason(None) == "unknown_user"
    assert login_failure_reason(" Adam ") == "bad_password"
    assert login_failure_reason("ADAM@ADAMHALEYREALTY.COM") == "bad_password"


def test_failed_login_log_line_has_username_and_reason_not_password():
    line = failed_login_log_line("  Adam@AdamHaleyRealty.com ", "login page")
    assert "username='Adam@AdamHaleyRealty.com'" in line
    assert "reason=bad_password" in line
    assert ADAM_PW not in line.lower()

    line = failed_login_log_line("someone@example.com", "login page")
    assert "username='someone@example.com'" in line
    assert "reason=unknown_user" in line


def test_failed_login_log_line_truncates_username_and_strips_control_chars():
    line = failed_login_log_line("x" * 200)
    assert "x" * 80 in line
    assert "x" * 81 not in line
    line = failed_login_log_line("bad\nuser\rname")
    assert "\n" not in line and "\r" not in line


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def test_login_server_logs_failed_attempt_without_password(monkeypatch, capsys):
    """Drive the real login server over HTTP on loopback."""
    monkeypatch.setattr(club_auth, "use_supabase", lambda: False)
    import login_server

    server = ThreadingHTTPServer(("127.0.0.1", 0), login_server.LoginHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(_NoRedirect)
    wrong = ADAM_PW + "-wrong"

    def post(user, pw):
        data = urllib.parse.urlencode({"username": user, "password": pw, "stay_logged_in": "1"}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/login", data=data, method="POST")
        try:
            r = opener.open(req)
            return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    try:
        status, body = post(" Adam@AdamHaleyRealty.com ", wrong)
        assert status == 200 and "Invalid login" in body
        status, body = post("ghost", ADAM_PW)
        assert status == 200 and "Invalid login" in body
        # success: email alias + password padded with spaces -> 303 redirect
        status, _ = post("adam@haleyauctionsandrealty.com", " " + ADAM_PW + " ")
        assert status == 303
    finally:
        server.shutdown()
        server.server_close()

    err = capsys.readouterr().err
    assert "login failed (login page): username='Adam@AdamHaleyRealty.com' reason=bad_password" in err
    assert "login failed (login page): username='ghost' reason=unknown_user" in err
    assert wrong not in err
    assert ADAM_PW not in err
    # exactly the two failures are logged; the successful login is not logged as failed
    assert err.count("login failed") == 2


def test_app_fallback_form_uses_authenticate_and_logs_failures():
    src = (Path(__file__).resolve().parents[1] / "app.py").read_text()
    assert "result = authenticate(u, p)" in src
    assert '_failed_login_log_line(u, "app fallback")' in src
    assert 'rec["pw"] == p' not in src
