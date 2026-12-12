#!/usr/bin/env python3
"""Controllable mock upstream for the multi-host staging validation (task 15a).

A standalone gewell/llama.cpp-style mock used to validate the full chain
client -> gateway -> inference adapter -> upstream WITHOUT touching the real
inference engine. It speaks the subset of the OpenAI surface the adapter
forwards (/v1/models, /metrics, /v1/chat/completions) and adds a small
control plane so tests can switch behaviour per scenario:

  GET  /healthz                liveness probe
  GET  /v1/models              model list
  GET  /metrics                KV capacity metric (gemma4-31b-g32 layout)
  GET  /_state                 current mode settings and counters
  POST /_control               merge JSON settings (mode, delays, stalls, ...)
  POST /v1/chat/completions    mode-driven chat response

Modes for chat completions:
  normal   plain JSON completion
  sse      incremental SSE events (chunked, flushed per event)
  stall    SSE that goes silent mid-stream (dead-upstream simulation)
  delay    sleep before answering (upstream timeout testing)
  error    answer with a configurable error status

Counters that matter for validation:
  active_handlers   requests currently being processed
  client_gone       streams whose peer closed mid-stream (cancellation
                    propagation proof: the upstream connection really died)
  write_failures    non-stream writes to a closed peer

The mock binds loopback only; the control plane is never exposed beyond the
host. Secrets are not involved anywhere.

Run with:  python3 mock-staging.py [--host 127.0.0.1] [--port 18081]
"""

import argparse
import http.server
import json
import signal
import sys
import threading
import time

# KV capacity of the mock gemma pool (2048 MiB), matching the layout the
# adapter derives its context horizon from.
KV_CAPACITY_BYTES = 2147483648


class MockState:
    """Shared, lock-protected mock settings and counters."""

    def __init__(self):
        self.lock = threading.Lock()
        # settings (changed through /_control)
        self.mode = "normal"
        self.delay_seconds = 0.0
        self.stream_events = 3
        self.stream_interval = 0.2
        self.stall_after_events = 1
        self.stall_seconds = 8.0
        self.error_status = 500
        # counters
        self.active_handlers = 0
        self.total_chat_requests = 0
        self.client_gone = 0
        self.write_failures = 0

    def snapshot(self):
        with self.lock:
            return {
                "mode": self.mode,
                "delay_seconds": self.delay_seconds,
                "stream_events": self.stream_events,
                "stream_interval": self.stream_interval,
                "stall_after_events": self.stall_after_events,
                "stall_seconds": self.stall_seconds,
                "error_status": self.error_status,
                "active_handlers": self.active_handlers,
                "total_chat_requests": self.total_chat_requests,
                "client_gone": self.client_gone,
                "write_failures": self.write_failures,
            }


class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = None  # wired in by the server factory

    def log_message(self, fmt, *args):
        # one short line per request; never headers or bodies
        self.server.log("%s %s" % (time.strftime("%H:%M:%S"), fmt % args))

    # -- helpers ---------------------------------------------------------

    def _enter(self):
        with self.state.lock:
            self.state.active_handlers += 1

    def _leave(self):
        with self.state.lock:
            self.state.active_handlers -= 1

    def _settings(self):
        with self.state.lock:
            s = self.state
            return (s.mode, s.delay_seconds, s.stream_events, s.stream_interval,
                    s.stall_after_events, s.stall_seconds, s.error_status)

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            with self.state.lock:
                self.state.write_failures += 1

    def _read_body(self):
        length = int(self.headers.get("content-length") or 0)
        return self.rfile.read(length) if length else b""

    # -- routes ----------------------------------------------------------

    def do_GET(self):
        self._enter()
        try:
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                self._send_json(200, {"status": "ok", "service": "mock-upstream"})
            elif path == "/v1/models":
                self._send_json(200, {"object": "list", "data": [
                    {"id": "gemma-4-31b-g32", "object": "model", "owned_by": "gewell"}]})
            elif path == "/metrics":
                body = ('# HELP gewell kv cache\n'
                        '# TYPE gewell:kv_cache_capacity_bytes gauge\n'
                        'gewell:kv_cache_capacity_bytes{tier="gpu",slot="0"} %d\n'
                        % KV_CAPACITY_BYTES).encode()
                self.send_response(200)
                self.send_header("content-type", "text/plain")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/_state":
                self._send_json(200, self.state.snapshot())
            else:
                self._send_json(404, {"error": {"message": "not found"}})
        finally:
            self._leave()

    def do_POST(self):
        self._enter()
        try:
            path = self.path.split("?", 1)[0]
            if path == "/_control":
                self._handle_control()
            elif path == "/v1/chat/completions":
                self._handle_chat()
            else:
                self._send_json(404, {"error": {"message": "not found"}})
        finally:
            self._leave()

    def _handle_control(self):
        raw = self._read_body()
        try:
            updates = json.loads(raw) if raw else {}
        except ValueError:
            self._send_json(400, {"error": {"message": "invalid JSON"}})
            return
        if not isinstance(updates, dict):
            self._send_json(400, {"error": {"message": "expected a JSON object"}})
            return
        allowed = {"mode", "delay_seconds", "stream_events", "stream_interval",
                   "stall_after_events", "stall_seconds", "error_status"}
        with self.state.lock:
            for name, value in updates.items():
                if name in allowed:
                    setattr(self.state, name, value)
        self._send_json(200, {"status": "ok", "state": self.state.snapshot()})

    def _handle_chat(self):
        raw = self._read_body()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        with self.state.lock:
            self.state.total_chat_requests += 1
        mode, delay, events, interval, stall_after, stall_secs, error_status = self._settings()

        if delay:
            time.sleep(delay)

        if mode == "error":
            self._send_json(error_status, {"error": {"message": "mock upstream error",
                                                     "type": "server_error"}})
            return

        if mode in ("sse", "stall"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-store")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            gone = False
            for i in range(events):
                event_obj = {"id": "chatcmpl-mock",
                             "choices": [{"delta": {"content": "tok%d " % i}}]}
                chunk = ("data: " + json.dumps(event_obj) + "\n\n").encode()
                try:
                    self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    gone = True
                    break
                if mode == "stall" and stall_after and i + 1 == stall_after:
                    # simulate a dead upstream mid-stream: stay silent far
                    # longer than any sane client timeout
                    time.sleep(stall_secs)
                else:
                    time.sleep(interval)
            if not gone:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    gone = True
            if gone:
                with self.state.lock:
                    self.state.client_gone += 1
            return

        # normal mode
        self._send_json(200, {
            "id": "chatcmpl-mock", "object": "chat.completion",
            "model": "gemma-4-31b-g32",
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": "mock answer"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })


class MockServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, state):
        super().__init__(addr, handler)
        handler.state = state
        self.state = state
        self._log_lock = threading.Lock()

    def log(self, message):
        with self._log_lock:
            sys.stderr.write("%s mock %s\n" % (time.strftime("%H:%M:%S"), message))
            sys.stderr.flush()


def main():
    parser = argparse.ArgumentParser(description="AI-Buddy controllable mock upstream (task 15a)")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (keep on loopback)")
    parser.add_argument("--port", type=int, default=18081)
    args = parser.parse_args()

    state = MockState()
    server = MockServer((args.host, args.port), MockHandler, state)

    def shutdown(_signum, _frame):
        sys.stderr.write("mock: signal received, shutting down\n")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    sys.stderr.write("mock upstream listening on %s:%d\n" % (args.host, args.port))
    sys.stderr.flush()
    server.serve_forever()
    server.server_close()


if __name__ == "__main__":
    main()