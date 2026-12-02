#!/usr/bin/env python3
"""Serialize requests to a gewell server that must not see two in-flight requests.

Background: gewell 0.3.0 on sm_86 crashes with
"guard batch MTP proposal: no kernel image is available for execution on the
device" as soon as the MTP cycle handles more than one input at once (two
arriving requests, or one decoding request plus one packed prefill). Single
request MTP is fine and ~1.7x faster than MTP off, so this proxy keeps MTP
usable by letting exactly one request through at a time.

Endpoints /health and /metrics bypass the serialization lock.
"""

import argparse
import http.client
import json
import os
import signal
import sys
import threading
import time

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
              "te", "trailers", "transfer-encoding", "upgrade"}
# Sampling keys that must go away to reach gewell's greedy MTP path.
SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p")


def force_greedy(body):
    """Rewrite a chat request to greedy decoding; returns (body, changed)."""
    if not body:
        return body, False
    try:
        payload = json.loads(body)
    except ValueError:
        return body, False
    if not isinstance(payload, dict):
        return body, False
    changed = any(key in payload for key in SAMPLING_KEYS) or payload.get("temperature") != 0
    for key in SAMPLING_KEYS:
        payload.pop(key, None)
    payload["temperature"] = 0
    return (json.dumps(payload).encode(), True) if changed else (body, False)


class Proxy:
    def __init__(self, upstream_host, upstream_port, greedy=False):
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.greedy = greedy
        self.lock = threading.Semaphore(1)

    def exchange(self, method, path, headers, body):
        conn = http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=None)
        headers = dict(headers)
        forced = False
        if self.greedy and method == "POST" and "/completions" in path:
            body, forced = force_greedy(body)
            if forced:
                headers["content-length"] = str(len(body))
        conn.putrequest(method, path, skip_host=False)
        for name, value in headers.items():
            if name.lower() in HOP_BY_HOP or name.lower() == "host":
                continue
            conn.putheader(name, value)
        conn.putheader("connection", "close")
        conn.endheaders(body)
        return conn, conn.getresponse()


def make_handler(proxy):
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

        def _forward(self):
            length = self.headers.get("content-length")
            body = self.rfile.read(int(length)) if length else None
            bypass = self.path.startswith("/health") or self.path.startswith("/metrics")
            if bypass:
                self._pipe(body)
                return
            waited = time.perf_counter()
            with proxy.lock:
                queued = time.perf_counter() - waited
                self._pipe(body, queued)

        def _pipe(self, body, queued=0.0):
            try:
                conn, resp = proxy.exchange(self.command, self.path, self.headers, body)
            except OSError as exc:
                self.send_error(502, "upstream unavailable: %s" % exc)
                return
            self.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() in HOP_BY_HOP or name.lower() == "server":
                    continue
                self.send_header(name, value)
            self.send_header("x-serialize-queue-seconds", "%.4f" % queued)
            if proxy.greedy:
                self.send_header("x-gewell-greedy", "forced")
            declared = resp.headers.get("content-length")
            if declared is not None and declared.isdigit():
                # Fixed-size answer: keep the original content length.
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
                # Streaming (SSE) or close-delimited: re-chunk and flush per read.
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                while True:
                    chunk = resp.read(8192)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            conn.close()

        do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = _forward

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listen-host", default="0.0.0.0")
    ap.add_argument("--listen-port", type=int, default=8889)
    ap.add_argument("--upstream-host", default="127.0.0.1")
    ap.add_argument("--upstream-port", type=int, default=8890)
    ap.add_argument("--force-greedy", action="store_true",
                    help="rewrite completion requests to greedy decoding "
                         "(needed for MTP on sm_86 with gewell 0.3.0)")
    args = ap.parse_args()

    from http.server import ThreadingHTTPServer
    proxy = Proxy(args.upstream_host, args.upstream_port, args.force_greedy)
    server = ThreadingHTTPServer((args.listen_host, args.listen_port), make_handler(proxy))
    server.daemon_threads = True

    def shutdown(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print("serializing proxy %s:%d -> %s:%d (one request in flight%s)" % (
        args.listen_host, args.listen_port, args.upstream_host, args.upstream_port,
        ", greedy forced" if args.force_greedy else ""), flush=True)
    server.serve_forever()
    os._exit(0)


if __name__ == "__main__":
    main()
