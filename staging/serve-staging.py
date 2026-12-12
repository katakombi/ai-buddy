#!/usr/bin/env python3
"""Minimal staging web backend for ai-dev.kombrink.page (Uberspace diphda).

Serves a static status page behind a Bearer-key gate plus a public
/healthz probe. Functional AI endpoints are NOT deployed yet: gated
unknown paths answer OpenAI-style 404s so the API surface stays
predictable for future tasks.

Design rules (task 14.0):
- stdlib only; binds 0.0.0.0 because the Uberspace platform proxy cannot
  reach loopback-only user listeners (verified 2026-12-12: gitea :::3000
  and the production tunnel 0.0.0.0:8888 are proxied fine, while a
  127.0.0.1-only backend got 502). Isolation comes from the Uberspace
  host firewall: port 8887 is not opened via `uberspace port`, so only
  the web proxy can reach it — the same exposure pattern as gitea. The
  key gate protects the content.
- fail-closed key gate: an unreadable/missing key store rejects everything
  except /healthz
- key semantics match the production proxy (Authorization: Bearer or
  x-api-key, plaintext 'value' or 'sha256' digest entries, mtime cache,
  constant-time compare)
- no secrets ever logged; request lines only
"""

import argparse
import hashlib
import hmac
import json
import os
import signal
import sys
import threading

try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:  # Python 3.6 fallback (diphda default python3)
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

DEFAULT_KEYS = os.path.expanduser("~/etc/ai-buddy-staging/keys.json")
DEFAULT_STATUS_DIR = os.path.expanduser("~/ai-buddy-staging/status")
DEFAULT_PORT = 8887
DEFAULT_HOST = "0.0.0.0"
SERVICE = "aibuddy-staging"
# Bind targets accepted by the guard in main() (see module docstring).
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0")


class KeyStore:
    """mtime-cached staging key store; fails closed when unreadable."""

    def __init__(self, path):
        self.path = path
        self._mtime = None
        self._digests = set()

    def _reload(self):
        try:
            st = os.stat(self.path)
        except OSError:
            self._mtime = None
            self._digests = set()
            return False
        if self._mtime is not None and self._mtime == st.st_mtime:
            return True
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            self._mtime = None
            self._digests = set()
            return False
        digests = set()
        for entry in data.get("keys") or []:
            value = entry.get("value")
            digest = entry.get("sha256")
            if value:
                digests.add(hashlib.sha256(value.encode("utf-8")).hexdigest())
            elif digest:
                digests.add(str(digest).lower())
        self._digests = digests
        self._mtime = st.st_mtime
        return True

    def check(self, candidate):
        if not candidate:
            return False
        if not self._reload():
            return False
        cand = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        return any(hmac.compare_digest(cand, known) for known in self._digests)


class Handler(BaseHTTPRequestHandler):
    server_version = "aibuddy-staging/0.1"
    sys_version = ""
    store = None  # wired in main()
    status_dir = None

    def _client_key(self):
        auth = self.headers.get("Authorization", "")
        if auth[:7].lower() == "bearer ":
            return auth[7:].strip()
        return self.headers.get("x-api-key", "").strip() or None

    def _send(self, code, body=b"", content_type="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _json(self, code, obj, extra=None):
        self._send(code, json.dumps(obj).encode("utf-8"), extra=extra)

    def _error(self, code, message, ctype, extra=None):
        self._json(code, {"error": {"message": message, "type": "invalid_request_error", "code": ctype}}, extra)

    def do_GET(self):
        self._route()

    def do_HEAD(self):
        self._route()

    def do_POST(self):
        self._route()

    def do_PUT(self):
        self._route()

    def do_DELETE(self):
        self._route()

    def do_OPTIONS(self):
        self._route()

    def _route(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._json(200, {"status": "ok", "env": "staging", "service": SERVICE})
            return
        if not self.store.check(self._client_key()):
            self._error(
                401,
                "missing or unknown staging api key",
                "invalid_api_key",
                {"WWW-Authenticate": 'Bearer realm="ai-buddy-staging"'},
            )
            return
        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(self.status_dir, "index.html"), "rb") as fh:
                    body = fh.read()
            except OSError:
                self._error(500, "status page unavailable", "server_error")
                return
            self._send(200, body, "text/html; charset=utf-8")
            return
        self._error(404, "not found", "invalid_request_error")


def main():
    ap = argparse.ArgumentParser(description="AI-Buddy staging backend (diphda)")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--keys-file", default=DEFAULT_KEYS)
    ap.add_argument("--status-dir", default=DEFAULT_STATUS_DIR)
    args = ap.parse_args()
    if args.host not in ALLOWED_HOSTS:
        sys.exit("refusing to bind host %r (allowed: %s)" % (args.host, ", ".join(ALLOWED_HOSTS)))
    Handler.store = KeyStore(args.keys_file)
    Handler.status_dir = args.status_dir
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True

    def terminate(signum, frame):
        # shutdown() must not run inside the signal handler's thread
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    sys.stderr.write("%s listening on %s:%d\n" % (SERVICE, args.host, args.port))
    sys.stderr.flush()
    httpd.serve_forever()


if __name__ == "__main__":
    main()