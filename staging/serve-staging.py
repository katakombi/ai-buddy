#!/usr/bin/env python3
"""Minimal staging web backend for ai-dev.kombrink.page (Uberspace diphda).

Serves a static status page behind a Bearer-key gate, a public /healthz
probe, and (task 15b) a transparent /llm/* forward to the AI-Buddy gateway
on Flint 2 through the local wireproxy tunnel. The gateway performs API-key
authentication and privilege enforcement centrally, so the backend keeps no
second key store for LLM requests.

Design rules (task 14.0, hardened in task 15b):
- stdlib only; binds 0.0.0.0 because the Uberspace platform proxy cannot
  reach loopback-only user listeners (verified 2026-12-12: gitea :::3000
  and the production tunnel 0.0.0.0:8888 are proxied fine, while a
  127.0.0.1-only backend got 502). Isolation comes from the Uberspace
  host firewall: port 8887 is not opened via `uberspace port`, so only
  the web proxy can reach it — the same exposure pattern as gitea. The
  key gate protects the status page.
- fail-closed key gate for the status page: an unreadable/missing key store
  rejects everything except /healthz and the forwarded /llm/* surface
- /llm/* is a transparent streaming proxy (request body and SSE, client
  cancellation propagated upstream, bounded timeouts, no extra buffering).
  It deliberately does NOT apply the backend key gate, because the gateway
  authenticates the caller; there is no second LLM key store here.
- no secrets ever logged; request lines only, and query strings are stripped
  from logs (task 15b R38)
- bounded parallelism and socket timeouts (task 15b R39); the status-page
  key store is thread-safe and strictly validated (task 15b R43/R44)
"""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import signal
import socket
import sys
import threading
import time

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
# Local wireproxy tunnel forward to the Flint 2 gateway (task 15b). An empty
# value disables /llm/* forwarding (used while the gateway is not running).
DEFAULT_LLM_UPSTREAM = "127.0.0.1:18889"
MAX_LLM_BODY = 32 * 1024 * 1024
LLM_CONNECT_TIMEOUT = 10.0
LLM_READ_TIMEOUT = 300.0
MAX_CONNECTIONS = 32
REQUEST_TIMEOUT = 120.0
SERVICE = "aibuddy-staging"
# Bind targets accepted by the guard in main() (see module docstring).
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0")
# Headers never forwarded to the gateway: hop-by-hop, client-set forwarding
# headers and internal authorization headers. Task 15b: a client must not be
# able to forge identity or client IP; the gateway sets its own X-AI-Buddy-*
# headers from the connection and authenticates the API key itself. The
# caller's Authorization/x-api-key ARE forwarded (the gateway needs them).
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate",
              "proxy-authorization", "te", "trailers", "transfer-encoding",
              "upgrade"}


class KeyStore:
    """mtime-cached status-page key store; fails closed when unreadable.

    Thread-safe (task 15b R43): a lock serializes reloads and digest reads so
    concurrent requests never observe a half-updated digest set. Entries are
    strictly validated (task 15b R44): a malformed store fails closed instead
    of crashing a request thread.
    """

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._mtime = None
        self._digests = set()

    def _reload(self):
        with self._lock:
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
            if not isinstance(data, dict):
                self._mtime = None
                self._digests = set()
                return False
            digests = set()
            keys = data.get("keys")
            if not isinstance(keys, list):
                keys = []
            for entry in keys:
                if not isinstance(entry, dict):
                    continue
                value = entry.get("value")
                digest = entry.get("sha256")
                if isinstance(value, str) and value:
                    digests.add(hashlib.sha256(value.encode("utf-8")).hexdigest())
                elif isinstance(digest, str) and digest:
                    digests.add(digest.lower())
            self._digests = digests
            self._mtime = st.st_mtime
            return True

    def check(self, candidate):
        if not candidate:
            return False
        if not self._reload():
            return False
        with self._lock:
            digests = self._digests
        cand = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        return any(hmac.compare_digest(cand, known) for known in digests)


class StagingServer(ThreadingHTTPServer):
    daemon_threads = True
    # task 15b R39: bound concurrent connections so slow or abusive clients
    # cannot exhaust threads. The cap is enforced before a thread is spawned;
    # overflow connections are shed with a 503 instead.
    max_connections = MAX_CONNECTIONS
    _conn_count = 0
    _conn_lock = threading.Lock()
    # (host, port) of the local wireproxy forward to the gateway, or None to
    # disable /llm/* forwarding (wired in main()).
    llm_upstream = None

    def process_request(self, request, client_address):
        with StagingServer._conn_lock:
            if StagingServer._conn_count >= self.max_connections:
                self._shed(request)
                return
            StagingServer._conn_count += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with StagingServer._conn_lock:
                StagingServer._conn_count -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with StagingServer._conn_lock:
                StagingServer._conn_count -= 1

    def _shed(self, request):
        body = b'{"error":{"message":"server overloaded","type":"server_error"}}'
        try:
            request.settimeout(1.0)
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Connection: close\r\n\r\n" + body)
        except OSError:
            pass
        finally:
            try:
                request.close()
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "aibuddy-staging/0.1"
    sys_version = ""
    store = None  # wired in main()
    status_dir = None

    def setup(self):
        # task 15b R39: arm the connection timeout before the request line and
        # headers are parsed, so a slow or incomplete request cannot pin a
        # thread indefinitely.
        super().setup()
        try:
            self.connection.settimeout(REQUEST_TIMEOUT)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        # task 15b R38: log the path only — never the query string, headers or
        # credentials.
        path = (self.path or "").split("?", 1)[0]
        sys.stderr.write("%s %s %s\n" % (time.strftime("%H:%M:%S"), self.command, path))
        sys.stderr.flush()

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
        # task 15b: /llm/* is forwarded transparently to the gateway, which
        # performs API-key authentication and privilege enforcement. The
        # backend applies no key gate here (no second LLM key store).
        if path == "/llm" or path.startswith("/llm/"):
            self._proxy_llm()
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

    def _proxy_llm(self):
        """Forward /llm/* to the gateway through the local wireproxy tunnel.

        Streams the response back without extra buffering (SSE line by line),
        propagates client cancellation by closing the upstream connection, and
        bounds connect/read timeouts. Never logs headers, bodies or keys.
        """
        upstream = self.server.llm_upstream
        if not upstream:
            self._error(503, "llm forwarding disabled", "server_error")
            return
        host, port = upstream
        length_header = self.headers.get("content-length")
        try:
            length = int(length_header) if length_header else 0
        except ValueError:
            length = 0
        if length > MAX_LLM_BODY:
            self._error(413, "request body too large", "request_too_large")
            return
        body = self.rfile.read(length) if length else b""

        headers = {}
        for name, value in self.headers.items():
            low = name.lower()
            if low in HOP_BY_HOP or low.startswith("x-ai-buddy-") \
                    or low.startswith("x-forwarded-") or low == "x-real-ip":
                continue
            headers[name] = value
        if body:
            headers["content-length"] = str(len(body))

        conn = None
        try:
            # http.client takes a single scalar timeout (create_connection
            # rejects tuples), so connect with the short timeout and then raise
            # the per-operation timeout for the response: SSE reads may
            # legitimately wait a long time between events.
            conn = http.client.HTTPConnection(host, port, timeout=LLM_CONNECT_TIMEOUT)
            conn.connect()
            if conn.sock is not None:
                conn.sock.settimeout(LLM_READ_TIMEOUT)
            conn.request(self.command, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
        except socket.timeout:
            self._error(504, "gateway timeout", "gateway_timeout")
            if conn is not None:
                conn.close()
            return
        except OSError:
            self._error(502, "gateway unavailable", "server_error")
            if conn is not None:
                conn.close()
            return

        self.send_response(resp.status)
        for name, value in resp.getheaders():
            if name.lower() in HOP_BY_HOP or name.lower() == "content-length":
                continue
            self.send_header(name, value)
        declared = resp.headers.get("content-length")
        try:
            if declared is not None and declared.isdigit():
                self.send_header("content-length", declared)
                self.end_headers()
                remaining = int(declared)
                while remaining > 0:
                    chunk = resp.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            else:
                # server-sent events: forward line by line as they arrive,
                # chunked, with no extra buffering or pacing
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    self.wfile.write(b"%x\r\n" % len(line) + line + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except socket.timeout:
            # the gateway went silent mid-response: headers (and possibly part
            # of the body) are already on the wire, so end the stream and close
            # rather than hang on a dead upstream
            self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            # client cancelled: stop reading the gateway and close the upstream
            # connection so the cancellation propagates to the adapter/upstream
            pass
        finally:
            if conn is not None:
                conn.close()


def main():
    ap = argparse.ArgumentParser(description="AI-Buddy staging backend (diphda)")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--keys-file", default=DEFAULT_KEYS)
    ap.add_argument("--status-dir", default=DEFAULT_STATUS_DIR)
    ap.add_argument("--llm-upstream", default=DEFAULT_LLM_UPSTREAM,
                    help="host:port of the local wireproxy forward to the gateway; "
                         "empty disables /llm/* forwarding")
    args = ap.parse_args()
    if args.host not in ALLOWED_HOSTS:
        sys.exit("refusing to bind host %r (allowed: %s)" % (args.host, ", ".join(ALLOWED_HOSTS)))
    llm_upstream = None
    if args.llm_upstream:
        try:
            llm_host, llm_port = args.llm_upstream.rsplit(":", 1)
            llm_upstream = (llm_host, int(llm_port))
        except ValueError:
            sys.exit("invalid --llm-upstream %r (expected host:port)" % args.llm_upstream)
    Handler.store = KeyStore(args.keys_file)
    Handler.status_dir = args.status_dir
    httpd = StagingServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    httpd.llm_upstream = llm_upstream

    def terminate(signum, frame):
        # shutdown() must not run inside the signal handler's thread
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    sys.stderr.write("%s listening on %s:%d (llm-upstream=%s)\n"
                     % (SERVICE, args.host, args.port, args.llm_upstream or "disabled"))
    sys.stderr.flush()
    httpd.serve_forever()


if __name__ == "__main__":
    main()