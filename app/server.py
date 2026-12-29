"""HTTP layer for the Integration Builder. Standard library only.

    python -m app.server            # http://127.0.0.1:8765 (this machine only)
    HOST=0.0.0.0 python -m app.server   # hosted: see Dockerfile and README

All gating rules live in app/state.py; this module only parses requests, resolves the visitor's session and
serialises the result. Credentials (GEMINI_API_KEY) stay in the server process environment.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import json
import os
import sys
import threading
import traceback
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from builder import providers
from builder.sources import list_vendors

from .config import LOOPBACK_HOSTS, Settings
from .limits import LiveQuota
from .sessions import COOKIE, SessionStore
from .state import GateError

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 64_000
MAX_DRAIN = 1_000_000  # an oversized body is read (and discarded) only up to this much before answering 413
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".woff2": "font/woff2",
                 ".png": "image/png", ".ico": "image/x-icon"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                                "base-uri 'none'; form-action 'self'"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "IntegrationBuilder/1.0"
    settings = Settings()
    store: SessionStore  # assigned by configure()
    _new_cookie: str | None = None

    # ---- plumbing
    def log_message(self, fmt, *args):  # one quiet line per request, never the body or the query string
        sys.stderr.write(f"{self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}\n")

    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(name, value)
        if self._new_cookie:
            self.send_header("Set-Cookie", self._new_cookie)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj, headers: dict | None = None):
        self._send(status, json.dumps(obj).encode(), "application/json", headers)

    def _download(self, body: bytes, ctype: str, filename: str):
        self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{filename}"'})

    # ---- request gates
    def _host_allowed(self) -> bool:
        """When bound to this machine only, refuse foreign Host headers (DNS rebinding)."""
        if not self.settings.local_only:
            return True
        return urlsplit("//" + self.headers.get("Host", "")).hostname in LOOPBACK_HOSTS

    def _authorized(self) -> bool:
        if not self.settings.password:
            return True
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            supplied = base64.b64decode(token).decode("utf-8").partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            return False
        return hmac.compare_digest(supplied.encode(), self.settings.password.encode())

    def _same_origin(self) -> bool:
        """Another website open in the same browser must not be able to spend quota or change the session."""
        origin = self.headers.get("Origin")
        return not origin or urlsplit(origin).netloc == self.headers.get("Host", "")

    def _session(self):
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        sid, session, created = self.store.get(jar[COOKIE].value if COOKIE in jar else None)
        if created:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self._new_cookie = f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={self.settings.session_ttl_s}{secure}"
        return session

    def _enter(self):
        """Common checks for every request. Returns (path, session) or None after answering."""
        self._new_cookie = None
        if not self._host_allowed():
            self._json(403, {"error": "unexpected Host header"})
        elif urlsplit(self.path).path == "/healthz":
            self._json(200, {"ok": True})
        elif not self._authorized():
            self._json(401, {"error": "password required"}, {"WWW-Authenticate": 'Basic realm="Integration Builder", charset="UTF-8"'})
        else:
            return urlsplit(self.path).path, self._session()
        return None

    # ---- GET
    def do_GET(self):
        entered = self._enter()
        if not entered:
            return
        path, session = entered
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path.removeprefix("/static/"))
        if path.startswith("/api/"):
            return self._api_get(path, session)
        self._json(404, {"error": "not found"})

    def _static(self, relative: str):
        target = (STATIC / relative).resolve()
        ctype = CONTENT_TYPES.get(target.suffix)
        if not ctype or not target.is_relative_to(STATIC) or not target.is_file():
            return self._json(404, {"error": "not found"})
        cache = {"Cache-Control": "public, max-age=604800, immutable"} if target.suffix == ".woff2" else None
        self._send(200, target.read_bytes(), ctype, cache)

    def _api_get(self, path: str, session):
        if path == "/api/vendors":  # public, read-only: which vendors are configured and which are ready
            return self._json(200, {"vendors": list_vendors()})
        with session.lock:
            if path == "/api/state":
                return self._json(200, self._view(session))
            if path == "/api/evidence":
                wanted = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
                chunk = next((c for c in (session.snapshot or {}).get("chunks", []) if c["id"] == wanted), None)
                return self._json(200 if chunk else 404, chunk or {"error": "unknown evidence id"})
            if path == "/api/connector.py" and session.code:
                return self._send(200, session.code.encode(), "text/plain; charset=utf-8")
            if path == "/api/download/connector.py" and session.code:
                return self._download(session.code.encode(), "text/x-python; charset=utf-8",
                                      f"{session.vendor}_connector_{session.spec_hash[:12]}.py")
            if path == "/api/download/spec.json" and session.generation:
                body = {"spec": session.generation["spec"], "provenance": session.generation["provenance"],
                        "spec_hash": session.spec_hash, "validation": session.validation}
                return self._download(json.dumps(body, indent=1).encode(), "application/json", "connector_spec.json")
            if path == "/api/download/run.json" and session.runs:
                return self._download(json.dumps(session.runs[-1], indent=1).encode(), "application/json",
                                      f"run_{session.runs[-1]['run_id']}.json")
        self._json(404, {"error": "not found"})

    # ---- POST
    def do_POST(self):
        entered = self._enter()
        if not entered:
            return
        path, session = entered
        if not self._same_origin():
            return self._json(403, {"error": "cross-site request refused"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "invalid Content-Length"})
        if length > MAX_BODY:
            self.rfile.read(min(length, MAX_DRAIN))  # let the client finish sending, or it sees a reset instead of our answer
            self.close_connection = True
            return self._json(413, {"error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "invalid JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "expected a JSON object"})

        actions = {
            "/api/source": lambda: session.set_source(str(body.get("url", "")), str(body.get("mode", "captured"))),
            "/api/inputs": lambda: session.set_inputs(list(body.get("datasets", [])), list(body.get("excluded", []))),
            "/api/test": lambda: session.test(str(body.get("scenario", "success"))),
            "/api/credential": lambda: session.set_credential(str(body.get("preset", ""))),
            "/api/fix": lambda: session.apply_fix(str(body.get("fix", ""))),
            "/api/approve": session.approve,
            "/api/reset": session.reset,
        }
        if path == "/api/generate":  # must not hold the session lock: the model call can take minutes
            return self._act(session, lambda: session.generate(str(body.get("mode", "")), str(body.get("provider") or providers.DEFAULT)))
        if path not in actions:
            return self._json(404, {"error": "not found"})
        with session.lock:
            return self._act(session, actions[path])

    def _act(self, session, action):
        status, out = 200, {"ok": True}
        try:
            action()
        except GateError as exc:
            status, out = 409, {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never leak a stack trace to the browser
            traceback.print_exc()
            status, out = 500, {"error": f"internal error: {type(exc).__name__}"}
        with session.lock:
            out["state"] = self._view(session)
        self._json(status, out)

    def _view(self, session) -> dict:
        """The session's state plus facts about this server that the UI needs for honest messaging."""
        quota = session.quota.snapshot() if session.quota else None
        try:
            view = session.view()
        except Exception:  # noqa: BLE001 - a state that cannot be shown is unusable: start this visitor over, never drop the connection
            traceback.print_exc()
            session.reset()
            session._note("This session hit an internal error and was reset. Nothing was deployed or sent anywhere.")
            view = session.view()
        return {**view, "server": {"hosted": not self.settings.local_only,
                                             "password_protected": bool(self.settings.password), "live_quota": quota}}


class Server(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a second process bind a port that is already listening, so a stale copy of the app
    # would keep answering while the new one claims to run. Elsewhere it only permits quick restarts, so keep it there.
    allow_reuse_address = os.name != "nt"


def configure(settings: Settings) -> None:
    Handler.settings = settings
    Handler.store = SessionStore(ttl_s=settings.session_ttl_s, max_sessions=settings.max_sessions,
                                 quota=LiveQuota(settings.live_per_hour))


configure(Settings())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="AI Integration Builder")
    parser.add_argument("--open", action="store_true", help="open the app in your browser")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    configure(settings)
    try:
        httpd = Server((settings.host, settings.port), Handler)
    except OSError as exc:
        raise SystemExit(f"Cannot listen on {settings.host}:{settings.port}: {exc.strerror}.\n"
                         "Another copy of the app may still be running. Stop it, or pick another port (PORT=8766).") from None
    url = f"http://{'127.0.0.1' if settings.local_only else settings.host}:{settings.port}"
    for provider in providers.registry().values():
        gate = provider.status()
        print(f"  {provider.LABEL} ({provider.MODEL}): {'ready' if gate['ready'] else 'not configured - ' + gate['code']}")
        if gate["action"]:
            print(f"    {gate['action']}")
    if not settings.local_only and not settings.password:
        print("  WARNING: this server is reachable from other machines and has no APP_PASSWORD. "
              f"Anyone with the URL can use your Gemini quota (capped at {settings.live_per_hour or 'unlimited'} per hour).")
    print("  Press Ctrl+C to stop.")
    if args.open:
        threading.Timer(0.6, webbrowser.open, [url]).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
