#!/usr/bin/env python3
"""Tiny stdlib HTTP server for the native HTML club login page.

Serves GET/POST /login and GET /logout on loopback. nginx proxies those
paths here so iOS can save passwords after a real form POST + 303 redirect.
"""

from __future__ import annotations

import html
import json
import os
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import push_notify

from club_auth import (
    AUTH_COOKIE,
    SESSION_HOURS,
    authenticate,
    failed_login_log_line,
    clear_cookie_header,
    issue_auth_session,
    lookup_auth_session,
    normalize_token,
    record_login,
    revoke_auth_session,
    set_cookie_header,
)

LOGIN_HTML_PATH = Path(__file__).parent / "login.html"
NOTIFICATIONS_HTML_PATH = Path(__file__).parent / "notifications.html"
MAX_JSON_BYTES = 8192
_TEST_COOLDOWN_S = 8
_last_test: dict[str, float] = {}
_store = None
_store_lock = threading.Lock()


def get_push_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = push_notify.default_store()
        return _store
INVALID_LOGIN_MSG = "Invalid login. Please use your assigned username and password."
SESSION_ERROR_MSG = "Could not start a signed-in session. Please try again."


def _load_login_html() -> str:
    return LOGIN_HTML_PATH.read_text(encoding="utf-8")


def render_login_page(error: str | None = None, username: str = "") -> bytes:
    page = _load_login_html()
    if error:
        err_block = f'<p class="error" role="alert">{html.escape(error)}</p>\n'
    else:
        err_block = ""
    page = page.replace("__ERROR_BLOCK__", err_block)
    page = page.replace("__USERNAME_VALUE__", html.escape(username, quote=True))
    return page.encode("utf-8")


def cookie_is_secure(handler: BaseHTTPRequestHandler) -> bool:
    proto = (handler.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if proto == "https":
        return True
    return handler.headers.get("X-Forwarded-Ssl", "").lower() == "on"


def read_auth_cookie(handler: BaseHTTPRequestHandler) -> str | None:
    raw = handler.headers.get("Cookie") or ""
    cookies = SimpleCookie()
    try:
        cookies.load(raw)
    except Exception:
        return None
    morsel = cookies.get(AUTH_COOKIE)
    if not morsel:
        return None
    return normalize_token(morsel.value)


class LoginHandler(BaseHTTPRequestHandler):
    server_version = "DDLogin/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        # Avoid logging query strings or form bodies; path + status only.
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_html(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, cookie_header: str | None = None) -> None:
        body = b""
        self.send_response(303)
        self.send_header("Location", location)
        if cookie_header:
            self.send_header("Set-Cookie", cookie_header)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    # ---- web push helpers -------------------------------------------------
    def _session_user(self) -> str | None:
        """Signed-in member (display name) from the dd_stay cookie, same check the app uses."""
        token = read_auth_cookie(self)
        row = lookup_auth_session(token) if token else None
        return (row or {}).get("username")

    def _send_json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_JSON_BYTES:
            return None
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return None
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").lower()
        return origin.lower().split("://", 1)[-1] == host

    def _handle_notifications_page(self) -> None:
        if not self._session_user():
            self._redirect("/login")
            return
        self._send_html(200, NOTIFICATIONS_HTML_PATH.read_bytes())

    def _handle_push_get(self, path: str) -> None:
        user = self._session_user()
        if not user:
            self._send_json(401, {"error": "Please sign in again."})
            return
        if path == "/push/config":
            self._send_json(200, {
                "configured": push_notify.push_configured(),
                "publicKey": push_notify.vapid_public_key(),
                "audience": push_notify.new_hunt_audience(),
                "username": user,
            })
            return
        self._send_json(404, {"error": "Not found"})

    def _handle_push_post(self, path: str) -> None:
        if path == "/internal/hunt-logged":
            self._handle_internal_hunt()
            return
        if path == "/internal/survey-logged":
            self._handle_internal_survey()
            return
        if path == "/internal/pumping-logged":
            self._handle_internal_pumping()
            return
        user = self._session_user()
        if not user:
            self._send_json(401, {"error": "Please sign in again."})
            return
        if not self._same_origin():
            self._send_json(403, {"error": "Bad origin"})
            return
        body = self._read_json()
        if body is None:
            self._send_json(400, {"error": "Bad request"})
            return
        if not push_notify.push_configured():
            self._send_json(503, {"error": "Notifications are not set up on the server yet."})
            return
        store = get_push_store()
        try:
            if path == "/push/subscribe":
                sub = body.get("subscription") or {}
                endpoint = str(sub.get("endpoint") or "")
                keys = sub.get("keys") or {}
                p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
                if not push_notify.endpoint_allowed(endpoint) or not p256dh or not auth or len(p256dh) > 200 or len(auth) > 100:
                    self._send_json(400, {"error": "Invalid subscription"})
                    return
                store.upsert_subscription(endpoint, p256dh, auth, user, self.headers.get("User-Agent") or "")
                push_notify.log(f"subscribed user={user} host={push_notify.endpoint_host(endpoint)}")
                self._send_json(200, {"ok": True})
            elif path == "/push/unsubscribe":
                endpoint = str(body.get("endpoint") or "")
                existing = store.get_subscription(endpoint) if endpoint else None
                if existing and (existing.get("username") or "").lower() == user.lower():
                    store.delete_subscription(endpoint)
                    push_notify.log(f"unsubscribed user={user}")
                self._send_json(200, {"ok": True})
            elif path == "/push/test":
                now = time.time()
                if now - _last_test.get(user, 0) < _TEST_COOLDOWN_S:
                    self._send_json(429, {"error": "Please wait a few seconds between tests."})
                    return
                _last_test[user] = now
                subs = store.list_subscriptions(usernames=[user])
                endpoint = str(body.get("endpoint") or "")
                if endpoint:
                    subs = [x for x in subs if x["endpoint"] == endpoint]
                payload = push_notify.make_payload("Test notification: DD Hunt Tracker notifications are working.", tag="dd-test")
                counts = push_notify.deliver(subs, payload, store, ttl=600) if subs else {"ok": 0, "gone": 0, "error": 0}
                self._send_json(200, {"sent": counts["ok"], "gone": counts["gone"], "failed": counts["error"]})
            else:
                self._send_json(404, {"error": "Not found"})
        except Exception as exc:
            push_notify.log(f"{path} error ({type(exc).__name__})")
            self._send_json(500, {"error": "Something went wrong. Please try again."})

    def _handle_internal_hunt(self) -> None:
        """Called by the Streamlit app (same container) right after a hunt is saved. Loopback only;
        nginx has no route to /internal/, and requests carrying a proxy header are refused."""
        ip = self.client_address[0]
        if ip not in ("127.0.0.1", "::1") or self.headers.get("X-Forwarded-For"):
            self._send_json(403, {"error": "forbidden"})
            return
        body = self._read_json() or {}
        hunt_id = body.get("hunt_id")
        if hunt_id is None or not str(hunt_id).isdigit():
            self._send_json(400, {"error": "hunt_id required"})
            return
        submitter = str(body.get("submitter") or "")[:60]

        def work():
            try:
                push_notify.notify_new_hunt(int(hunt_id), submitter, store=get_push_store())
            except Exception as exc:
                push_notify.log(f"new-hunt notify error ({type(exc).__name__})")

        threading.Thread(target=work, daemon=True).start()
        self._send_json(202, {"queued": True})

    def _handle_internal_survey(self) -> None:
        """Called by the Streamlit app (same container) right after a wildlife survey is saved.
        Loopback only, same guard as /internal/hunt-logged."""
        ip = self.client_address[0]
        if ip not in ("127.0.0.1", "::1") or self.headers.get("X-Forwarded-For"):
            self._send_json(403, {"error": "forbidden"})
            return
        body = self._read_json() or {}
        survey_id = body.get("survey_id")
        if survey_id is None or not str(survey_id).isdigit():
            self._send_json(400, {"error": "survey_id required"})
            return
        submitter = str(body.get("submitter") or "")[:60]

        def work():
            try:
                push_notify.notify_new_survey(int(survey_id), submitter, store=get_push_store())
            except Exception as exc:
                push_notify.log(f"new-survey notify error ({type(exc).__name__})")

        threading.Thread(target=work, daemon=True).start()
        self._send_json(202, {"queued": True})

    def _handle_internal_pumping(self) -> None:
        """Called by the Streamlit app (same container) right after a well run is saved.
        Loopback only, same guard as /internal/hunt-logged."""
        ip = self.client_address[0]
        if ip not in ("127.0.0.1", "::1") or self.headers.get("X-Forwarded-For"):
            self._send_json(403, {"error": "forbidden"})
            return
        body = self._read_json() or {}
        run_id = body.get("run_id")
        if run_id is None or not str(run_id).isdigit():
            self._send_json(400, {"error": "run_id required"})
            return
        submitter = str(body.get("submitter") or "")[:60]

        def work():
            try:
                push_notify.notify_new_pumping(int(run_id), submitter, store=get_push_store())
            except Exception as exc:
                push_notify.log(f"new-pumping notify error ({type(exc).__name__})")

        threading.Thread(target=work, daemon=True).start()
        self._send_json(202, {"queued": True})

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/notifications":
            self._handle_notifications_page()
            return
        if path.startswith("/push/"):
            self._handle_push_get(path)
            return
        if path in ("/health", "/login/health"):
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/logout":
            self._handle_logout()
            return
        if path in ("/login", "/login/"):
            token = read_auth_cookie(self)
            if token and lookup_auth_session(token):
                self._redirect("/")
                return
            self._send_html(200, render_login_page())
            return
        self.send_error(404)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/logout":
            self._handle_logout()
            return
        if path.startswith("/push/") or path in ("/internal/hunt-logged", "/internal/survey-logged", "/internal/pumping-logged"):
            self._handle_push_post(path)
            return
        if path not in ("/login", "/login/"):
            self.send_error(404)
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        # Login form is tiny; reject anything oversized.
        if length < 0 or length > 4096:
            self._send_html(200, render_login_page(INVALID_LOGIN_MSG))
            return
        raw = self.rfile.read(length) if length else b""
        try:
            form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
        except Exception:
            form = {}

        username = (form.get("username") or [""])[0]
        password = (form.get("password") or [""])[0]
        stay_vals = form.get("stay_logged_in") or []
        stay = any(v in ("1", "on", "true", "yes") for v in stay_vals)

        result = authenticate(username, password)
        if not result:
            sys.stderr.write(failed_login_log_line(username, "login page") + "\n")
            sys.stderr.flush()
            self._send_html(200, render_login_page(INVALID_LOGIN_MSG, username=username))
            return

        login_key, display, _role = result
        old = read_auth_cookie(self)
        if old:
            revoke_auth_session(old)

        days = None if stay else (SESSION_HOURS / 24)
        token = issue_auth_session(display, days=days)
        if not token:
            self._send_html(200, render_login_page(SESSION_ERROR_MSG, username=username))
            return

        record_login(display, login_key=login_key)
        self._redirect("/", set_cookie_header(token, stay=stay, secure=cookie_is_secure(self)))

    def _handle_logout(self) -> None:
        token = read_auth_cookie(self)
        revoke_auth_session(token)
        self._redirect("/login", clear_cookie_header(cookie_is_secure(self)))

    def do_HEAD(self) -> None:
        # Used only so simple health probes work; body omitted.
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/login/health", "/login", "/login/"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        self.send_error(404)


def main() -> None:
    host = os.environ.get("LOGIN_HOST", "127.0.0.1")
    port = int(os.environ.get("LOGIN_PORT", "8502"))
    if not LOGIN_HTML_PATH.is_file():
        sys.stderr.write(f"Missing login page: {LOGIN_HTML_PATH}\n")
        sys.exit(1)
    server = ThreadingHTTPServer((host, port), LoginHandler)
    sys.stderr.write(f"Login server listening on {host}:{port}\n")
    if os.environ.get("PUSH_SCHEDULER", "1") != "0":
        push_notify.start_scheduler()     # sunset + 1h reminder checker (daemon thread, idle outside the season)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
