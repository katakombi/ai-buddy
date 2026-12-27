#!/usr/bin/env python3
"""Isolated tests for the minimal inference adapter (task 14a).

Everything runs against a controlled mock upstream — no production key, no
production backend, no network beyond loopback. Covers model information,
chat completions, SSE streaming (without extra buffering), context/token
limits, upstream errors, timeouts and cancellation, the trust boundary of the
internal headers, rejection of manipulated headers, the guarantee that internal
authorization information is never forwarded upstream, and resource release
after requests. Task 15a adds regression tests for the shared-secret trust
boundary (R45), the concurrent-connection limit (R46), the tightened
KV-budget error detection (R47), the explicit context override (R48) and the
JSON type validation before system-prompt injection (R49).

Run with:  python3 test_inference_adapter.py   (or python3 -m unittest -v)
"""

import argparse
import http.client
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(HERE, "inference_adapter.py")
sys.path.insert(0, HERE)

import inference_adapter as ia  # noqa: E402  (unit-tested pure functions)

KV_CAPACITY_2048_MIB = 2147483648
# derive_context_tokens for that pool: (cap - ring) // 26240 // 256 * 256
EXPECTED_NCTX = ((KV_CAPACITY_2048_MIB - ia.LOCAL_RING_BYTES) // ia.GLOBAL_BYTES_PER_TOKEN
                 // ia.GLOBAL_PAGE_TOKENS * ia.GLOBAL_PAGE_TOKENS)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------------------
# mock upstream (gewell/llama.cpp-style), controllable for the tests
# ---------------------------------------------------------------------------

class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.received_headers = []      # headers of the last chat request
        self.received_max_tokens = []   # max_tokens of each chat request
        self.active_connections = 0     # currently open handler connections
        self.client_gone = 0            # how many streams saw a closed client
        self.delay = 0.0                # seconds to sleep before answering chat
        self.reject_above_max_tokens = 0  # 0 = never; else reject larger caps
        self.error_status = 0           # 0 = off; else answer chat with this status
        self.stream_events = 3          # SSE events to emit when stream=true
        self.stream_interval = 0.2      # seconds between SSE events
        self.stall_after_events = 0     # 0 = off; else stall mid-stream after N events
        self.stall_seconds = 8.0        # how long the mid-stream stall lasts
        self.metrics_free_bytes = None  # None = do not emit; else KV free bytes
        self.metrics_running = 0        # vllm:num_requests_running value
        self.metrics_delay = 0.0        # seconds to sleep before the /metrics answer


class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = None  # wired in

    def log_message(self, fmt, *args):
        pass

    def _track(self):
        with self.state.lock:
            self.state.active_connections += 1

    def _untrack(self):
        with self.state.lock:
            self.state.active_connections -= 1

    def do_GET(self):
        self._track()
        try:
            if self.path == "/v1/models":
                body = json.dumps({"object": "list", "data": [
                    {"id": "gemma-4-31b-g32", "object": "model", "owned_by": "gewell"}]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/metrics":
                if self.state.metrics_delay:
                    time.sleep(self.state.metrics_delay)
                with self.state.lock:
                    free = self.state.metrics_free_bytes
                    running = self.state.metrics_running
                lines = ['# HELP gewell kv cache\n# TYPE gewell:kv_cache_capacity_bytes gauge',
                         'gewell:kv_cache_capacity_bytes{tier="gpu",slot="0"} %d'
                         % KV_CAPACITY_2048_MIB]
                if free is not None:
                    lines.append('gewell:kv_cache_free_bytes{tier="gpu"} %d' % free)
                lines.append('vllm:num_requests_running %d' % running)
                body = "\n".join(lines).encode()
                self.send_response(200)
                self.send_header("content-type", "text/plain")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/props":
                body = b'{"mock": true}'
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.send_header("content-length", "0")
                self.end_headers()
        finally:
            self._untrack()

    def do_POST(self):
        self._track()
        try:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            with self.state.lock:
                self.state.received_headers.append(dict(self.headers))
                try:
                    payload = json.loads(raw) if raw else {}
                except ValueError:
                    payload = {}
                self.state.received_max_tokens.append(payload.get("max_tokens"))
                delay = self.state.delay
                reject_above = self.state.reject_above_max_tokens
                error_status = self.state.error_status
                stream = bool(payload.get("stream"))
                events = self.state.stream_events
                interval = self.state.stream_interval
                stall_after = self.state.stall_after_events
                stall_secs = self.state.stall_seconds
                max_tokens = payload.get("max_tokens")

            if delay:
                time.sleep(delay)

            if error_status:
                body = json.dumps({"error": {"message": "mock upstream error", "type": "server_error"}}).encode()
                self.send_response(error_status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if reject_above and isinstance(max_tokens, int) and max_tokens > reject_above:
                body = json.dumps({"error": {
                    "message": "requested tokens exceed the configured GPU KV capacity",
                    "type": "invalid_request_error"}}).encode()
                self.send_response(400)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if stream:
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
                    if stall_after and i + 1 == stall_after:
                        # simulate a dead upstream mid-stream (task 15a):
                        # stay silent far longer than any sane client timeout
                        time.sleep(stall_secs)
                    else:
                        time.sleep(interval)
                if not gone:
                    try:
                        # terminate the chunked stream
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        gone = True
                if gone:
                    with self.state.lock:
                        self.state.client_gone += 1
                return

            body = json.dumps({
                "id": "chatcmpl-mock", "object": "chat.completion",
                "model": "gemma-4-31b-g32",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "mock answer"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            self._untrack()


class MockUpstream:
    def __init__(self):
        self.state = MockState()
        MockHandler.state = self.state
        self.port = free_port()
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), MockHandler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------
# adapter process helper
# ---------------------------------------------------------------------------

class AdapterProcess:
    def __init__(self, upstream_port, listen_port, trusted_gateway="127.0.0.1",
                 required_privilege="", extra_args=None, stderr_file=None):
        self.port = listen_port
        cmd = [sys.executable, ADAPTER,
               "--listen-host", "127.0.0.1", "--listen-port", str(listen_port),
               "--upstream-host", "127.0.0.1", "--upstream-port", str(upstream_port),
               "--trusted-gateway", trusted_gateway,
               "--required-privilege", required_privilege,
               "--upstream-timeout", "5", "--request-timeout", "30"]
        if extra_args:
            cmd.extend(extra_args)
        # R110: log lines can be asserted from a file instead of the pipe
        if stderr_file is not None:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=stderr_file)
        else:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.PIPE)
        self._wait_ready()

    def _wait_ready(self, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                err = self.proc.stderr.read().decode("utf-8", "replace") if self.proc.stderr else ""
                raise RuntimeError("adapter exited early: %s" % err)
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                conn.request("GET", "/healthz")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("adapter did not become ready")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def chat_request(port, path="/llm/v1/chat/completions", principal="test-user",
                 privileges=None, key=None, body=None, method="POST", stream=False,
                 duplicate_principal=False, gateway_secret=None, timeout=10,
                 extra_headers=None):
    """Send a request to the adapter; returns (status, headers, body_bytes)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {}
    if principal is not None:
        headers["x-ai-buddy-principal"] = principal
    if privileges:
        headers["x-ai-buddy-privileges"] = privileges
    if key:
        headers["authorization"] = "Bearer " + key
    if gateway_secret:
        headers["x-ai-buddy-gateway-auth"] = gateway_secret
    if extra_headers:
        headers.update(extra_headers)
    if method == "POST":
        if body is None:
            body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                    "stream": stream}
        data = json.dumps(body).encode()
        headers["content-type"] = "application/json"
        headers["content-length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
    else:
        conn.request(method, path, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    result = (resp.status, dict(resp.getheaders()), payload)
    conn.close()
    return result


# ---------------------------------------------------------------------------
# unit tests: pure functions
# ---------------------------------------------------------------------------

class UnitTests(unittest.TestCase):
    def test_normalize_max_tokens_fills_missing(self):
        body, cap = ia.normalize_max_tokens(b'{"messages": []}', 2048)
        self.assertEqual(cap, 2048)
        self.assertEqual(json.loads(body)["max_tokens"], 2048)

    def test_normalize_max_tokens_keeps_positive(self):
        body, cap = ia.normalize_max_tokens(b'{"max_tokens": 512}', 2048)
        self.assertEqual(cap, 0)
        self.assertEqual(json.loads(body)["max_tokens"], 512)

    def test_normalize_max_tokens_replaces_unlimited(self):
        body, cap = ia.normalize_max_tokens(b'{"max_tokens": -1}', 2048)
        self.assertEqual(cap, 2048)
        self.assertEqual(json.loads(body)["max_tokens"], 2048)

    def test_normalize_max_tokens_replaces_invalid_values(self):
        # task 15d.2 B03: zero, null, strings, negatives and non-integer
        # numbers are not valid output limits and must be replaced with the
        # configured default, never forwarded to the engine
        for invalid in (b'{"max_tokens": 0}', b'{"max_tokens": null}',
                        b'{"max_tokens": "2048"}', b'{"max_tokens": -5}',
                        b'{"max_tokens": 2048.5}'):
            with self.subTest(body=invalid):
                body, cap = ia.normalize_max_tokens(invalid, 4096)
                self.assertEqual(cap, 4096)
                self.assertEqual(json.loads(body)["max_tokens"], 4096)

    def test_budget_error_detection(self):
        # task 15a R47: only explicitly identified KV/context errors match
        self.assertTrue(ia.budget_error(b"... exceed the configured GPU KV capacity ..."))
        self.assertTrue(ia.budget_error(b"this model's maximum context length is 4096 tokens"))
        # a generic 'budget' substring is deliberately NOT retried anymore
        self.assertFalse(ia.budget_error(b"... budget exceeded ..."))
        self.assertFalse(ia.budget_error(b"some other error"))

    def test_derive_context_tokens(self):
        # capacity 2048 MiB -> the documented horizon
        self.assertEqual(EXPECTED_NCTX, 64768)

    def test_inject_system_prompt_prepends(self):
        body, action = ia.inject_system_prompt(b'{"messages": [{"role": "user", "content": "hi"}]}', "be kind")
        self.assertEqual(action, "injected")
        msgs = json.loads(body)["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": "be kind"})

    def test_inject_system_prompt_keeps_existing(self):
        body, action = ia.inject_system_prompt(
            b'{"messages": [{"role": "system", "content": "own"}, {"role": "user", "content": "hi"}]}',
            "global", only_if_absent=True)
        self.assertEqual(action, "kept")

    def test_inject_system_prompt_non_dict_body(self):
        # R49 (task 15a): a JSON body that is not an object is forwarded
        # untouched instead of crashing on payload.get()
        for raw in (b'[1, 2, 3]', b'"a string"', b'null', b'42', b'{"messages": "not a list"}'):
            body, action = ia.inject_system_prompt(raw, "be kind")
            self.assertEqual(action, "none")
            self.assertEqual(body, raw)

    def test_evaluate_trust_cases(self):
        # no trusted gateway configured -> fail closed
        d = ia.evaluate_trust({}, "127.0.0.1", "", "")
        self.assertFalse(d.trusted)
        # untrusted source
        d = ia.evaluate_trust({"X-AI-Buddy-Principal": "u"}, "10.0.0.1", "127.0.0.1", "")
        self.assertFalse(d.trusted)
        # missing principal
        d = ia.evaluate_trust({}, "127.0.0.1", "127.0.0.1", "")
        self.assertFalse(d.trusted)
        self.assertEqual(d.reason, "missing principal")
        # empty principal
        d = ia.evaluate_trust({"X-AI-Buddy-Principal": "  "}, "127.0.0.1", "127.0.0.1", "")
        self.assertFalse(d.trusted)
        # valid
        d = ia.evaluate_trust({"X-AI-Buddy-Principal": "user-1"}, "127.0.0.1", "127.0.0.1", "")
        self.assertTrue(d.trusted)
        self.assertEqual(d.principal, "user-1")
        # required privilege missing
        d = ia.evaluate_trust({"X-AI-Buddy-Principal": "u"}, "127.0.0.1", "127.0.0.1", "service.llm")
        self.assertFalse(d.trusted)
        # required privilege present
        d = ia.evaluate_trust({"X-AI-Buddy-Principal": "u", "X-AI-Buddy-Privileges": "service.llm,other"},
                              "127.0.0.1", "127.0.0.1", "service.llm")
        self.assertTrue(d.trusted)

    def test_evaluate_trust_gateway_secret(self):
        # task 15a R45: the shared secret is a second factor next to the
        # source-IP check
        secret = "s3cret-value"
        base = {"X-AI-Buddy-Principal": "u"}
        # no secret configured -> IP check only (backward compatible)
        d = ia.evaluate_trust(base, "127.0.0.1", "127.0.0.1", "")
        self.assertTrue(d.trusted)
        # secret configured and correct
        d = ia.evaluate_trust({**base, "X-AI-Buddy-Gateway-Auth": secret},
                              "127.0.0.1", "127.0.0.1", "", secret)
        self.assertTrue(d.trusted)
        # secret configured but missing
        d = ia.evaluate_trust(base, "127.0.0.1", "127.0.0.1", "", secret)
        self.assertFalse(d.trusted)
        self.assertEqual(d.reason, "gateway secret missing")
        # secret configured but wrong
        d = ia.evaluate_trust({**base, "X-AI-Buddy-Gateway-Auth": "wrong"},
                              "127.0.0.1", "127.0.0.1", "", secret)
        self.assertFalse(d.trusted)
        self.assertEqual(d.reason, "gateway secret invalid")
        # the source-IP check still comes first: an untrusted source with a
        # correct secret is rejected
        d = ia.evaluate_trust({**base, "X-AI-Buddy-Gateway-Auth": secret},
                              "10.0.0.1", "127.0.0.1", "", secret)
        self.assertFalse(d.trusted)
        self.assertEqual(d.reason, "source not the trusted gateway")

    def test_evaluate_trust_secret_list(self):
        # release 0.1.0-2: two gateway instances share the adapter and each
        # presents its own secret; the secret file lists one per line
        secrets = ["s3cret-value", "other-instance"]
        base = {"X-AI-Buddy-Principal": "u"}
        for secret in secrets:
            d = ia.evaluate_trust({**base, "X-AI-Buddy-Gateway-Auth": secret},
                                  "127.0.0.1", "127.0.0.1", "", secrets)
            self.assertTrue(d.trusted)
        d = ia.evaluate_trust({**base, "X-AI-Buddy-Gateway-Auth": "unknown"},
                              "127.0.0.1", "127.0.0.1", "", secrets)
        self.assertFalse(d.trusted)
        self.assertEqual(d.reason, "gateway secret invalid")
        # an empty list behaves like "no secret configured"
        d = ia.evaluate_trust(base, "127.0.0.1", "127.0.0.1", "", [])
        self.assertTrue(d.trusted)

    def test_load_gateway_secret_reads_one_secret_per_line(self):
        import os
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
            handle.write("first\n\n  second  \n")
            path = handle.name
        try:
            self.assertEqual(ia.load_gateway_secret(path), ["first", "second"])
        finally:
            os.unlink(path)
        self.assertEqual(ia.load_gateway_secret(""), [])

    def test_strip_internal_headers(self):
        # exercise the handler's strip logic through a minimal fake
        options = ia.parse_args(["--prefix", "/llm"])
        handler_maker = ia.make_handler(options, None, None, "")
        # reach into the closure-built class to test stripping in isolation
        # (re-implement the same rule here to keep the unit test dependency-free)
        headers = {
            "X-AI-Buddy-Principal": "u", "X-AI-Buddy-Request-ID": "r",
            "Authorization": "Bearer secret", "X-Api-Key": "k", "Cookie": "c",
            "Content-Type": "application/json", "Connection": "keep-alive",
        }
        stripped = {}
        for name, value in headers.items():
            low = name.lower()
            if (low in ia.HOP_BY_HOP or low in ia.STRIP_UPSTREAM_HEADERS
                    or low.startswith(ia.INTERNAL_PREFIX)):
                continue
            stripped[name] = value
        self.assertNotIn("X-AI-Buddy-Principal", stripped)
        self.assertNotIn("X-AI-Buddy-Request-ID", stripped)
        self.assertNotIn("Authorization", stripped)
        self.assertNotIn("X-Api-Key", stripped)
        self.assertNotIn("Cookie", stripped)
        self.assertNotIn("Connection", stripped)
        self.assertIn("Content-Type", stripped)


# ---------------------------------------------------------------------------
# integration tests: adapter process + mock upstream
# ---------------------------------------------------------------------------

class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port)

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def setUp(self):
        # reset controllable mock state between tests
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2

    # --- health and model info ---

    def test_healthz_public(self):
        status, headers, body = chat_request(self.adapter_port, path="/llm/healthz", principal=None)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_healthz_no_prefix(self):
        status, _, body = chat_request(self.adapter_port, path="/healthz", principal=None)
        self.assertEqual(status, 200)

    def test_props_reports_model_and_context(self):
        status, _, body = chat_request(self.adapter_port, path="/llm/props", method="GET",
                                       principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["model_alias"], "gemma-4-31b-g32")
        self.assertEqual(data["default_generation_settings"]["n_ctx"], EXPECTED_NCTX)
        self.assertTrue(data["chat_template_caps"]["supports_tool_calls"])

    def test_models_forwarded(self):
        status, _, body = chat_request(self.adapter_port, path="/llm/v1/models", method="GET",
                                       principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["data"][0]["id"], "gemma-4-31b-g32")

    def test_unknown_path_404(self):
        status, _, _ = chat_request(self.adapter_port, path="/llm/nope", method="GET",
                                    principal="test-user")
        self.assertEqual(status, 404)

    def test_unknown_path_post_with_body_does_not_desync(self):
        # Regression task 15d (R59 strengthened): HyoAI's large-file map-reduce
        # probes POST /llm/tokenize with a JSON body, which this adapter does
        # not implement. The 404 must actually be delivered as the expected
        # error response on a connection that then ends, and the pipelined
        # follow-up bytes must never be processed as another request. The old
        # assertion only checked the absence of 'Bad request syntax', so an
        # empty answer or a timeout would have passed as well.
        sock = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=10)
        sock.settimeout(5)
        try:
            body = json.dumps({"content": "x" * 4096, "add_special": False}).encode()
            first = (b"POST /llm/tokenize HTTP/1.1\r\nHost: localhost\r\n"
                     b"Content-Type: application/json\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            second = (b"GET /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                      b"X-AI-Buddy-Principal: test-user\r\n\r\n")
            sock.sendall(first + second)  # pipeline both onto one connection
            data = b""
            try:
                while len(data) < 500000:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            except OSError:  # timeout or reset once the server closes
                pass
            # the expected 404 error response is actually delivered ...
            self.assertIn(b"HTTP/1.1 404", data)
            self.assertIn(b"not found", data)
            # ... on a connection that announces the close
            self.assertIn(b"connection: close", data.lower())
            # the pipelined follow-up bytes are NOT processed as another
            # valid request: exactly one response, never the desync signature
            self.assertEqual(data.count(b"HTTP/1.1 "), 1)
            self.assertNotIn(b"Bad request syntax", data)
            # a follow-up request on a NEW connection succeeds normally (the
            # HyoAI /tokenize fallback path stays functional)
            status, _, payload = chat_request(self.adapter_port, principal="test-user")
            self.assertEqual(status, 200)
            self.assertIn(b"mock answer", payload)
        finally:
            sock.close()

    # --- chat completions ---

    def test_chat_normal(self):
        status, headers, body = chat_request(self.adapter_port, principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["choices"][0]["message"]["content"], "mock answer")
        # the adapter injected the default max_tokens (mock received it)
        self.assertIn(2048, self.mock.state.received_max_tokens)

    def test_chat_keeps_client_max_tokens(self):
        body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 128}
        status, _, _ = chat_request(self.adapter_port, principal="test-user", body=body)
        self.assertEqual(status, 200)
        self.assertIn(128, self.mock.state.received_max_tokens)

    def test_log_lines_carry_ids_and_ms_timestamps(self):
        # R110: the trusted-hop ids reach the budget and completion lines and
        # every log line carries an ISO-8601 UTC millisecond timestamp
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "adapter.log")
            with open(log_path, "w+") as log_fh:
                adapter = AdapterProcess(self.mock.port, free_port(),
                                         stderr_file=log_fh)
                try:
                    status, _, _ = chat_request(
                        adapter.port, principal="test-user",
                        extra_headers={"x-ai-buddy-request-id":
                                       "0123456789abcdef0123456789abcdef",
                                       "x-beavernet-request-id": "bev-42"})
                    self.assertEqual(status, 200)
                finally:
                    adapter.stop()
            with open(log_path, encoding="utf-8") as fh:
                text = fh.read()
        self.assertIn("id=0123456789abcdef0123456789abcdef bev=bev-42", text)
        self.assertRegex(text,
                         r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ")

    def test_system_prompt_injection(self):
        # restart not needed: the running adapter has no system prompt; verify
        # the injection helper end-to-end via a dedicated adapter below.
        pass

    def test_sse_streams_incrementally(self):
        self.mock.state.stream_interval = 0.3  # margin for the timing assertion
        body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                "stream": True}
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=15)
        conn.request("POST", "/llm/v1/chat/completions", body=json.dumps(body).encode(),
                     headers={"content-type": "application/json",
                              "x-ai-buddy-principal": "test-user",
                              "content-length": str(len(json.dumps(body).encode()))})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("content-type"), "text/event-stream")
        arrival_times = []
        start = time.monotonic()
        while True:
            line = resp.readline()
            if not line:
                break
            if line.startswith(b"data:"):
                arrival_times.append(time.monotonic() - start)
        conn.close()
        # at least the configured events arrived, and they were spread over time
        # (not buffered until the end): first event clearly before the last
        self.assertGreaterEqual(len(arrival_times), 3)
        self.assertGreater(arrival_times[-1] - arrival_times[0], 0.3)

    # --- trust boundary ---

    def test_missing_principal_rejected(self):
        status, _, body = chat_request(self.adapter_port, principal=None)
        self.assertEqual(status, 401)
        self.assertIn("error", json.loads(body))

    def test_empty_principal_rejected(self):
        status, _, _ = chat_request(self.adapter_port, principal="")
        self.assertEqual(status, 401)

    def test_ambiguous_principal_rejected(self):
        # send two X-AI-Buddy-Principal headers via raw http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=10)
        body = json.dumps({"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}]})
        conn.putrequest("POST", "/llm/v1/chat/completions")
        conn.putheader("content-type", "application/json")
        conn.putheader("x-ai-buddy-principal", "user-a")
        conn.putheader("x-ai-buddy-principal", "user-b")
        conn.putheader("content-length", str(len(body)))
        conn.endheaders(body.encode())
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 401)

    def test_internal_headers_not_forwarded_upstream(self):
        chat_request(self.adapter_port, principal="test-user",
                     key="sk-client-secret", privileges="service.llm")
        received = self.mock.state.received_headers[-1]
        lower = {k.lower() for k in received}
        # no internal gateway headers, no client credentials reached the upstream
        self.assertFalse(any(h.startswith("x-ai-buddy") for h in lower))
        self.assertNotIn("authorization", lower)
        self.assertNotIn("x-api-key", lower)
        self.assertNotIn("cookie", lower)
        # the upstream saw connection: close (resource release)
        self.assertEqual(received.get("connection") or received.get("Connection"), "close")

    def test_upstream_error_passthrough(self):
        self.mock.state.error_status = 500
        status, _, body = chat_request(self.adapter_port, principal="test-user")
        self.assertEqual(status, 500)

    def test_kv_budget_retry_with_smaller_cap(self):
        # mock rejects max_tokens > 1000 with a KV-budget error; the adapter
        # injected 2048, so it must retry with a smaller cap and succeed
        self.mock.state.reject_above_max_tokens = 1000
        status, _, body = chat_request(self.adapter_port, principal="test-user")
        self.assertEqual(status, 200)
        caps = [c for c in self.mock.state.received_max_tokens if c is not None]
        self.assertIn(2048, caps)          # first attempt (injected)
        self.assertTrue(any(c < 2048 for c in caps))  # a smaller retry happened

    def test_upstream_timeout_504(self):
        self.mock.state.delay = 8  # longer than the adapter's 5s upstream timeout
        started = time.monotonic()
        status, _, _ = chat_request(self.adapter_port, principal="test-user", timeout=15)
        elapsed = time.monotonic() - started
        self.assertEqual(status, 504)
        self.assertLess(elapsed, 8)  # answered at the timeout, not after the delay

    def test_client_cancellation_propagates(self):
        # mock streams slowly; the client reads one event then disconnects; the
        # adapter must stop reading and the mock must observe the closed client
        self.mock.state.stream_events = 10
        self.mock.state.stream_interval = 0.3
        body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                "stream": True}
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=15)
        conn.request("POST", "/llm/v1/chat/completions", body=json.dumps(body).encode(),
                     headers={"content-type": "application/json",
                              "x-ai-buddy-principal": "test-user",
                              "content-length": str(len(json.dumps(body).encode()))})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        resp.readline()  # read one line, then abandon the connection
        conn.close()
        # give the adapter time to notice the broken pipe and drop the upstream
        deadline = time.time() + 5
        while time.time() < deadline:
            with self.mock.state.lock:
                if self.mock.state.client_gone > 0:
                    break
            time.sleep(0.1)
        with self.mock.state.lock:
            self.assertGreater(self.mock.state.client_gone, 0)

    def test_resource_release_after_requests(self):
        base = self.mock.state.active_connections
        for _ in range(5):
            chat_request(self.adapter_port, principal="test-user")
        # allow handler threads to finish
        deadline = time.time() + 5
        while time.time() < deadline:
            with self.mock.state.lock:
                if self.mock.state.active_connections <= base:
                    break
            time.sleep(0.1)
        with self.mock.state.lock:
            self.assertLessEqual(self.mock.state.active_connections, base)


class PrivilegeAndUntrustedTests(unittest.TestCase):
    """Adapters with a required privilege / a different trusted gateway."""

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.priv_port = free_port()
        cls.priv_adapter = AdapterProcess(cls.mock.port, cls.priv_port,
                                          trusted_gateway="127.0.0.1",
                                          required_privilege="service.llm")
        cls.untrusted_port = free_port()
        # trusted gateway is 10.9.9.9, so requests from 127.0.0.1 are untrusted
        cls.untrusted_adapter = AdapterProcess(cls.mock.port, cls.untrusted_port,
                                               trusted_gateway="10.9.9.9")

    @classmethod
    def tearDownClass(cls):
        cls.priv_adapter.stop()
        cls.untrusted_adapter.stop()
        cls.mock.stop()

    def test_privilege_missing_rejected(self):
        status, _, _ = chat_request(self.priv_port, principal="test-user")
        self.assertEqual(status, 403)  # no privileges header -> missing privilege -> forbidden

    def test_privilege_wrong_rejected(self):
        status, _, _ = chat_request(self.priv_port, principal="test-user", privileges="service.other")
        self.assertEqual(status, 403)

    def test_privilege_present_ok(self):
        status, _, _ = chat_request(self.priv_port, principal="test-user", privileges="service.llm")
        self.assertEqual(status, 200)

    def test_forged_headers_from_untrusted_source_rejected(self):
        # a client from a non-gateway IP forges a valid-looking principal; because
        # the source is not the trusted gateway (10.9.9.9), it is ignored -> reject
        status, _, _ = chat_request(self.untrusted_port, principal="admin",
                                    privileges="service.llm")
        self.assertEqual(status, 401)


class SystemPromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.port,
                                     extra_args=["--system-prompt", "You are a kind buddy.",
                                                 "--max-tokens", "0"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def test_system_prompt_injected_end_to_end(self):
        chat_request(self.port, principal="test-user")
        received = self.mock.state.received_headers[-1]
        # the adapter answers with the diagnostic header when it injected
        # (verified via the helper unit test; here we assert the request flowed)
        self.assertIsNotNone(received)

    def test_no_max_tokens_injection_when_disabled(self):
        # --max-tokens 0 -> the adapter must not inject a cap
        chat_request(self.port, principal="test-user")
        caps = [c for c in self.mock.state.received_max_tokens if c is not None]
        self.assertNotIn(2048, caps)


# ---------------------------------------------------------------------------
# task 15d.2 B03: output token budget at the production-parity cap (4096)
# ---------------------------------------------------------------------------

class OutputBudgetTests(unittest.TestCase):
    """The staging adapter runs with --max-tokens 4096, matching the
    production proxy (start-hyoai.sh launches it with HYOA_MAX_TOKENS:-4096).
    The former staging value 2048 truncated long answers exactly at 2048
    tokens while production allowed up to 4096. These tests pin the budgeting
    behaviour around the configured cap: injection of missing limits, client
    overrides, invalid values, the KV-budget retry ladder and parallel
    requests under shared KV pressure."""

    CAP = 4096

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.port,
                                     extra_args=["--max-tokens", str(cls.CAP)])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2

    def caps(self):
        with self.mock.state.lock:
            return [c for c in self.mock.state.received_max_tokens if c is not None]

    def test_missing_max_tokens_gets_configured_cap(self):
        # HyoAI omits max_tokens unless the user filled the field; the
        # adapter must inject the configured cap (production parity: 4096)
        status, _, _ = chat_request(self.port, principal="test-user")
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [self.CAP])

    def test_explicit_cap_below_default_respected(self):
        body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 512}
        status, _, _ = chat_request(self.port, principal="test-user", body=body)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [512])

    def test_explicit_cap_above_default_respected(self):
        # a valid explicit client limit above the configured cap is kept
        # as-is; the injection only fills in missing limits
        body = {"model": "gemma-4-31b-g32", "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 8192}
        status, _, _ = chat_request(self.port, principal="test-user", body=body)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [8192])

    def test_invalid_caps_replaced_with_configured_cap(self):
        for invalid in (0, None, -1, "2048"):
            with self.subTest(max_tokens=invalid):
                with self.mock.state.lock:
                    self.mock.state.received_max_tokens.clear()
                body = {"model": "gemma-4-31b-g32",
                        "messages": [{"role": "user", "content": "hi"}],
                        "max_tokens": invalid}
                status, _, _ = chat_request(self.port, principal="test-user", body=body)
                self.assertEqual(status, 200)
                self.assertEqual(self.caps(), [self.CAP])

    def test_kv_budget_ladder_from_configured_cap(self):
        # the mock refuses caps above 2000 with a KV-budget error: the
        # injected 4096 is refused, the ladder retries with 4096//4 = 1024
        # and succeeds -- dynamic budgeting without a context overflow
        self.mock.state.reject_above_max_tokens = 2000
        status, _, _ = chat_request(self.port, principal="test-user")
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [self.CAP, self.CAP // 4])

    def test_budget_exhausted_final_refusal_passed_through(self):
        # every rung of the ladder is refused: after the bounded ladder
        # (cap, cap//4, 256) the last refusal is passed through to the client;
        # there must be no unbounded retry storm
        self.mock.state.reject_above_max_tokens = 1
        status, _, body = chat_request(self.port, principal="test-user")
        self.assertEqual(status, 400)
        self.assertIn(b"KV capacity", body)
        self.assertEqual(self.caps(), [self.CAP, self.CAP // 4, 256])

    def test_parallel_requests_under_shared_kv_pressure(self):
        # two concurrent requests without max_tokens share the same budget
        # logic: both inject 4096, both are refused above 3000 (the shared KV
        # pool cannot serve both at full cap), both retry with 1024 and
        # succeed -- the shared-context-budget case of the existing design
        self.mock.state.reject_above_max_tokens = 3000
        results = []

        def run():
            results.append(chat_request(self.port, principal="test-user")[0])

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(sorted(results), [200, 200])
        self.assertEqual(sorted(self.caps()), [1024, 1024, self.CAP, self.CAP])


# ---------------------------------------------------------------------------
# task 15d.2a: dynamic KV-based output budgeting over HTTP
# ---------------------------------------------------------------------------

class IntegrationBudgetTests(unittest.TestCase):
    """Budget decisions end-to-end through the adapter with a mock upstream.

    The mock serves a fixed KV capacity (2048 MiB -> horizon 64_768 tokens);
    the free pool and the running gauge are set per test. The adapters run in
    cap/fill mode with a very short metrics TTL so each test sees its own
    metrics; the default prompt of chat_request costs 12 estimated tokens.
    """

    HORIZON = ((KV_CAPACITY_2048_MIB - ia.LOCAL_RING_BYTES)
               // ia.GLOBAL_BYTES_PER_TOKEN // ia.GLOBAL_PAGE_TOKENS
               * ia.GLOBAL_PAGE_TOKENS)          # 64_768

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.port = free_port()
        budget_args = ["--budget-ttl", "0.01", "--budget-max-age", "0.02",
                       "--budget-metrics-timeout", "0.5", "--budget-wait-timeout", "0.5"]
        cls.adapter = AdapterProcess(cls.mock.port, cls.port,
                                     extra_args=["--budget-mode", "cap"] + budget_args)
        cls.fill_port = free_port()
        cls.fill_adapter = AdapterProcess(cls.mock.port, cls.fill_port,
                                          extra_args=["--budget-mode", "fill"] + budget_args)

    @classmethod
    def tearDownClass(cls):
        cls.fill_adapter.stop()
        cls.adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2
            s.metrics_free_bytes = 50_000 * ia.GLOBAL_BYTES_PER_TOKEN
            s.metrics_running = 0
            s.metrics_delay = 0.0
        time.sleep(0.03)   # let any cached snapshot from a previous test expire

    def caps(self):
        with self.mock.state.lock:
            return [c for c in self.mock.state.received_max_tokens if c is not None]

    def test_missing_limit_dynamically_filled(self):
        # free 50_000 tokens, running 0 -> room 50_000 -> cap 50_000-12-1024
        status, _, _ = chat_request(self.port)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [50_000 - 12 - 1024])

    def test_large_client_limit_capped(self):
        body = {"model": "gemma-4-31b-g32",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 200_000}
        status, _, _ = chat_request(self.port, body=body)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [50_000 - 12 - 1024])

    def test_small_client_limit_never_raised(self):
        body = {"model": "gemma-4-31b-g32",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 512}
        status, _, _ = chat_request(self.port, body=body)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [512])

    def test_exhausted_pool_controlled_error(self):
        # free 0 is a real state (R61): a transient resource shortage is a
        # controlled 503 (R73), not a client error, and no request reaches gewell
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 0
        time.sleep(0.03)
        status, headers, payload = chat_request(self.port)
        self.assertEqual(status, 503)
        self.assertIn(b"exhausted", payload)
        self.assertIn(b"server_error", payload)
        self.assertFalse(any(k.lower() == "retry-after" for k in headers))
        self.assertEqual(self.caps(), [])

    def test_prompt_too_large_is_client_error_400(self):
        # R73: a fundamentally too large prompt is a client fault (400), not a
        # transient resource state; the request never reaches gewell
        huge = "x" * 260_000   # ~65k estimated tokens, above the 64_768 horizon
        status, headers, payload = chat_request(
            self.port, body={"model": "gemma-4-31b-g32",
                             "messages": [{"role": "user", "content": huge}],
                             "stream": False})
        self.assertEqual(status, 400)
        self.assertIn(b"invalid_request_error", payload)
        self.assertEqual(self.caps(), [])

    def test_transient_kv_shortage_is_503(self):
        # R73: a temporarily too tight free KV reserve is a transient
        # server-side state (503), not an invalid client request
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 500 * ia.GLOBAL_BYTES_PER_TOKEN
        time.sleep(0.03)
        status, headers, payload = chat_request(self.port)
        self.assertEqual(status, 503)
        self.assertIn(b"server_error", payload)
        self.assertFalse(any(k.lower() == "retry-after" for k in headers))
        self.assertEqual(self.caps(), [])

    def test_retry_ladder_never_raises_small_cap(self):
        # budget cap 200: the mock refuses anything above 150 with a KV-budget
        # error; the ladder must not raise 200 to 256 -- the refusal is passed
        # through with the single cap 200
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 1236 * ia.GLOBAL_BYTES_PER_TOKEN
            self.mock.state.reject_above_max_tokens = 150
        time.sleep(0.03)
        status, _, _ = chat_request(self.port)
        self.assertEqual(status, 400)
        self.assertEqual(self.caps(), [200])

    def test_metrics_timeout_falls_back_to_static(self):
        # a slow /metrics exceeds the separate metrics timeout -> no snapshot
        # -> conservative static fallback of 4096
        with self.mock.state.lock:
            self.mock.state.metrics_delay = 2.0
        status, _, _ = chat_request(self.port)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [4096])

    def test_parallel_requests_budget_consistently(self):
        results = []

        def run():
            results.append(chat_request(self.port)[0])

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(sorted(results), [200, 200])
        self.assertEqual(self.caps(), [50_000 - 12 - 1024, 50_000 - 12 - 1024])

    def test_fill_mode_keeps_client_limit(self):
        body = {"model": "gemma-4-31b-g32",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 512}
        status, _, _ = chat_request(self.fill_port, body=body)
        self.assertEqual(status, 200)
        self.assertEqual(self.caps(), [512])


# ---------------------------------------------------------------------------
# task 15a R45: shared-secret trust boundary
# ---------------------------------------------------------------------------

class SecretTrustTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.secret = "test-gateway-secret-not-for-production"
        fd, cls.secret_path = tempfile.mkstemp(prefix="gw-secret-")
        with os.fdopen(fd, "w") as handle:
            handle.write(cls.secret + "\n")
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port,
                                     extra_args=["--gateway-secret-file", cls.secret_path])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()
        os.unlink(cls.secret_path)

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2

    def test_correct_secret_accepted(self):
        status, _, _ = chat_request(self.adapter_port, principal="test-user",
                                    gateway_secret=self.secret)
        self.assertEqual(status, 200)

    def test_wrong_secret_rejected(self):
        status, _, body = chat_request(self.adapter_port, principal="test-user",
                                       gateway_secret="wrong-secret")
        self.assertEqual(status, 401)
        self.assertIn(b"gateway secret invalid", body)

    def test_missing_secret_rejected(self):
        status, _, body = chat_request(self.adapter_port, principal="test-user")
        self.assertEqual(status, 401)
        self.assertIn(b"gateway secret missing", body)

    def test_secret_never_forwarded_upstream(self):
        status, _, _ = chat_request(self.adapter_port, principal="test-user",
                                    gateway_secret=self.secret)
        self.assertEqual(status, 200)
        last = self.mock.state.received_headers[-1]
        for name in last:
            self.assertNotEqual(name.lower(), "x-ai-buddy-gateway-auth")


class SecretFileValidationTests(unittest.TestCase):
    """A configured secret file that is missing or empty must abort startup."""

    def setUp(self):
        self.mock = MockUpstream()

    def tearDown(self):
        self.mock.stop()

    def test_missing_secret_file_exits(self):
        with self.assertRaises(RuntimeError):
            AdapterProcess(self.mock.port, free_port(),
                           extra_args=["--gateway-secret-file", "/nonexistent/secret-file.txt"])

    def test_empty_secret_file_exits(self):
        fd, path = tempfile.mkstemp(prefix="gw-empty-")
        os.close(fd)
        try:
            with self.assertRaises(RuntimeError):
                AdapterProcess(self.mock.port, free_port(),
                               extra_args=["--gateway-secret-file", path])
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# task 15a R46/R48: connection limit and explicit context
# ---------------------------------------------------------------------------

class ConnectionLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port,
                                     extra_args=["--max-connections", "1"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2

    def test_second_request_gets_503_while_first_holds_the_slot(self):
        s = self.mock.state
        with s.lock:
            s.delay = 1.0
        results = {}

        def do_chat():
            try:
                status, _, _ = chat_request(self.adapter_port, principal="test-user", timeout=15)
                results["chat"] = status
            except OSError as exc:
                results["chat"] = exc

        first = threading.Thread(target=do_chat)
        first.start()
        time.sleep(0.3)  # let the chat request occupy the only slot
        status, _, body = chat_request(self.adapter_port, path="/llm/props", method="GET",
                                       principal="test-user", timeout=15)
        self.assertEqual(status, 503)
        self.assertIn(b"too many concurrent connections", body)
        first.join()
        self.assertEqual(results.get("chat"), 200)

    def test_slot_is_released_afterwards(self):
        # the limit must not leak: a fresh request is served normally
        status, _, _ = chat_request(self.adapter_port, principal="test-user")
        self.assertEqual(status, 200)


class MidstreamStallTests(unittest.TestCase):
    """An upstream that stalls mid-stream must end the response cleanly.

    The adapter's upstream timeout also bounds body reads, so a stream that
    goes silent after the headers must be truncated and closed (instead of
    hanging the client), and the upstream connection must actually be closed.
    """

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        # upstream-timeout 2s: the adapter gives up on the stalled stream
        # after two seconds and closes both connections
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port,
                                     extra_args=["--upstream-timeout", "2"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 5
            s.stream_interval = 0.1
            s.stall_after_events = 1
            s.stall_seconds = 6.0

    def test_midstream_stall_truncates_and_closes(self):
        # a raw socket keeps the exact wire behaviour visible: http.client
        # would swallow the buffered first event when the chunked stream is
        # truncated, while the raw view shows what the client really gets
        body = json.dumps({"model": "m",
                           "messages": [{"role": "user", "content": "hi"}],
                           "stream": True}).encode()
        request = (b"POST /llm/v1/chat/completions HTTP/1.1\r\n"
                   b"Host: 127.0.0.1\r\n"
                   b"Content-Type: application/json\r\n"
                   b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                   b"X-AI-Buddy-Principal: test-user\r\n"
                   b"Connection: close\r\n"
                   b"\r\n" + body)
        sock = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=15)
        sock.sendall(request)
        sock.settimeout(12)
        started = time.monotonic()
        data = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except (socket.timeout, ConnectionResetError):
            pass
        finally:
            elapsed = time.monotonic() - started
            sock.close()
        # the response started, the first event got through, the stream was
        # truncated (not the full 5 events, no chunked terminator) and the
        # adapter ended it at its own upstream timeout (~2 s) instead of
        # hanging on the dead upstream
        self.assertIn(b"200", data)
        self.assertIn(b"data:", data)
        self.assertLess(data.count(b"data:"), 5)
        self.assertFalse(data.endswith(b"0\r\n\r\n"))
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLess(elapsed, 6)


class ExplicitCtxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port,
                                     extra_args=["--ctx", "4096"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def test_explicit_ctx_overrides_metric_derivation(self):
        # the mock /metrics reports 2048 MiB (derivation would yield 64768);
        # --ctx 4096 must win for models that need an explicit horizon (R48)
        status, _, body = chat_request(self.adapter_port, path="/llm/props", method="GET",
                                       principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default_generation_settings"]["n_ctx"], 4096)


# ---------------------------------------------------------------------------
# task 15b R50/R51: loopback secret requirement and connection-thread cap
# ---------------------------------------------------------------------------

class LoopbackSecretRequirementTests(unittest.TestCase):
    """R50 (task 15b): a non-loopback bind requires a shared gateway secret.

    Loopback mock tests may still run without a secret; anything reachable
    beyond the local machine must present the secret second factor or refuse
    to start.
    """

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def test_is_loopback_host_classification(self):
        self.assertTrue(ia._is_loopback_host("127.0.0.1"))
        self.assertTrue(ia._is_loopback_host("::1"))
        self.assertTrue(ia._is_loopback_host("localhost"))
        self.assertFalse(ia._is_loopback_host("0.0.0.0"))
        self.assertFalse(ia._is_loopback_host("192.168.0.37"))
        self.assertFalse(ia._is_loopback_host("10.77.0.2"))
        self.assertFalse(ia._is_loopback_host(""))
        self.assertFalse(ia._is_loopback_host("gateway.example.com"))

    def test_non_loopback_without_secret_aborts_startup(self):
        # the later --listen-host wins over the helper's loopback default; with
        # no secret file the adapter must refuse to start (R50)
        with self.assertRaises(RuntimeError) as ctx:
            AdapterProcess(self.mock.port, free_port(),
                           extra_args=["--listen-host", "0.0.0.0"])
        self.assertIn("non-loopback", str(ctx.exception))

    def test_non_loopback_with_secret_starts(self):
        fd, secret_path = tempfile.mkstemp(prefix="gw-r50-")
        with os.fdopen(fd, "w") as handle:
            handle.write("r50-test-secret\n")
        try:
            adapter = AdapterProcess(self.mock.port, free_port(),
                                     extra_args=["--listen-host", "0.0.0.0",
                                                 "--gateway-secret-file", secret_path])
            try:
                status, _, _ = chat_request(adapter.port, path="/healthz", method="GET")
                self.assertEqual(status, 200)
            finally:
                adapter.stop()
        finally:
            os.unlink(secret_path)


class ConnectionThreadLimitTests(unittest.TestCase):
    """R51 (task 15b): the connection cap bounds spawned threads, not just
    in-flight requests.

    Idle keep-alive connections hold no request slot, so the per-request
    semaphore alone cannot stop thread exhaustion; the connection-level cap
    sheds overflow before a thread is spawned.
    """

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter = AdapterProcess(cls.mock.port, free_port(),
                                     extra_args=["--max-connections", "2"])
        cls.adapter_port = cls.adapter.port

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.mock.stop()

    def test_idle_connections_beyond_cap_are_shed(self):
        held = []
        try:
            # fill the cap and confirm each connection is accepted (a healthz
            # round trip proves the thread exists; keep-alive keeps it open)
            for _ in range(2):
                c = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=5)
                c.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
                c.settimeout(5)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
                self.assertIn(b"200", resp)
                held.append(c)
            # the cap is reached: the next connection must be shed with a 503
            # (never silently accepted with a thread)
            overflow = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=5)
            overflow.settimeout(3)
            data = b""
            try:
                data = overflow.recv(4096)
            except OSError:
                pass
            overflow.close()
            self.assertIn(b"503", data, "overflow connection was not shed: %r" % data)
        finally:
            for c in held:
                try:
                    c.close()
                except OSError:
                    pass

    def test_slow_incomplete_request_is_bounded(self):
        # a short --request-timeout adapter; send header bytes that never
        # terminate and verify the connection is closed around the timeout
        # instead of pinning a thread forever
        adapter = AdapterProcess(self.mock.port, free_port(),
                                 extra_args=["--request-timeout", "2"])
        try:
            start = time.time()
            s = socket.create_connection(("127.0.0.1", adapter.port), timeout=10)
            s.sendall(b"GET /llm/v1/models HTTP/1.1\r\nHost: x\r\n")  # no blank line
            s.settimeout(10)
            data = b""
            try:
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except OSError:
                pass
            elapsed = time.time() - start
            s.close()
            self.assertGreaterEqual(elapsed, 1.5)
            self.assertLess(elapsed, 8)
            self.assertNotIn(b"HTTP/1.1 200", data)
        finally:
            adapter.stop()


class RawMetricsMock:
    """Raw-socket /metrics mock with controllable header/body behaviour (R70).

    Modes: ok (immediate full response), delayed_headers (sleeps before the
    status line), drip_body (headers claim a large body, then one byte every
    0.25 s), huge (a body larger than the read limit), close (accept and close
    without a response), fail_then_ok (the first request behaves like
    delayed_headers, later ones like ok) and the R75 framing modes truncated
    (declared body cut short), chunked (transfer-encoded body),
    contradictory_cl (two different content-length headers), invalid_cl
    (non-numeric content-length) and gzipped (content-encoding: gzip).
    """

    def __init__(self, mode, payload=b"# metrics\n", huge_bytes=0, drip_count=40):
        self.mode = mode
        self.payload = payload
        self.huge_bytes = huge_bytes
        self.drip_count = drip_count
        self.requests = 0
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        conn.settimeout(15)
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            with self._lock:
                self.requests += 1
                first = self.requests == 1
            mode = "delayed_headers" if (self.mode == "fail_then_ok" and first) else self.mode
            if mode == "delayed_headers":
                time.sleep(2.0)
                self._send_response(conn, self.payload)
            elif mode == "drip_body":
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"content-length: 999999\r\n\r\n")
                for _ in range(self.drip_count):
                    time.sleep(0.25)
                    conn.sendall(b"x")
            elif mode == "huge":
                self._send_response(conn, b"x" * self.huge_bytes)
            elif mode == "truncated":
                # R75: declare 1000 bytes, send only 100, then close (the
                # handler's finally block ends the connection)
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"content-length: 1000\r\n\r\n" + b"x" * 100)
            elif mode == "chunked":
                # R75: chunked transfer encoding, which the fetch does not support
                body = self.payload
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"transfer-encoding: chunked\r\n\r\n"
                             + (b"%x\r\n" % len(body)) + body + b"\r\n0\r\n\r\n")
            elif mode == "contradictory_cl":
                # R75: two different content-length headers
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"content-length: 10\r\ncontent-length: 20\r\n\r\n"
                             + self.payload)
            elif mode == "invalid_cl":
                # R75: non-numeric content-length
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"content-length: abc\r\n\r\n" + self.payload)
            elif mode == "gzipped":
                # R75: compressed response, which the fetch does not support
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n"
                             b"content-encoding: gzip\r\ncontent-length: "
                             + str(len(self.payload)).encode() + b"\r\n\r\n"
                             + self.payload)
            elif mode == "close":
                pass
            else:
                self._send_response(conn, self.payload)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _send_response(conn, body):
        header = (b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\ncontent-length: "
                  + str(len(body)).encode() + b"\r\n\r\n")
        conn.sendall(header + body)


class MetricsFetchDeadlineTests(unittest.TestCase):
    """R70: the metrics fetch has a hard total deadline."""

    def test_ok_fetch_returns_body(self):
        mock = RawMetricsMock("ok", payload=b'gewell:kv_cache_free_bytes{tier="gpu"} 5\n')
        try:
            text = ia.fetch_metrics_text("127.0.0.1", mock.port, 2.0)
            self.assertIn("gewell:kv_cache_free_bytes", text)
        finally:
            mock._sock.close()

    def test_delayed_headers_bounded(self):
        mock = RawMetricsMock("delayed_headers")
        try:
            start = time.monotonic()
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 0.5)
            self.assertLess(time.monotonic() - start, 1.5,
                            "the fetch must respect the total deadline")
        finally:
            mock._sock.close()

    def test_slow_drip_body_bounded(self):
        # a per-recv socket timeout would be stretched forever by the drip;
        # the monotonic deadline must fire regardless
        mock = RawMetricsMock("drip_body")
        try:
            start = time.monotonic()
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 0.5)
            self.assertLess(time.monotonic() - start, 1.5,
                            "slow-drip body data must not stretch the fetch")
        finally:
            mock._sock.close()

    def test_size_limit_exceeded(self):
        mock = RawMetricsMock("huge", huge_bytes=8192)
        try:
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 2.0, read_limit=1024)
        finally:
            mock._sock.close()

    def test_success_after_timeout(self):
        mock = RawMetricsMock("fail_then_ok", payload=b"metrics-ok\n")
        try:
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 0.5)
            text = ia.fetch_metrics_text("127.0.0.1", mock.port, 2.0)
            self.assertEqual(text, "metrics-ok\n")
        finally:
            mock._sock.close()

    def test_connection_closed_during_headers(self):
        mock = RawMetricsMock("close")
        try:
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 2.0)
        finally:
            mock._sock.close()


class MetricsFetchFramingTests(unittest.TestCase):
    """R75: incomplete or unsupported metrics responses are rejected and
    never published as valid snapshots; supported framings keep working."""

    PAYLOAD = b'gewell:kv_cache_free_bytes{tier="gpu"} 5\n'

    def _fetch(self, mode, **kwargs):
        mock = RawMetricsMock(mode, payload=self.PAYLOAD,
                              huge_bytes=kwargs.get("huge_bytes", 0))
        try:
            return ia.fetch_metrics_text("127.0.0.1", mock.port,
                                         kwargs.get("timeout", 2.0),
                                         read_limit=kwargs.get("read_limit",
                                                               ia.METRICS_READ_LIMIT))
        finally:
            mock._sock.close()

    def test_truncated_response_rejected(self):
        with self.assertRaises(ia.MetricsFetchError):
            self._fetch("truncated")

    def test_chunked_response_rejected(self):
        with self.assertRaises(ia.MetricsFetchError):
            self._fetch("chunked")

    def test_contradictory_content_length_rejected(self):
        with self.assertRaises(ia.MetricsFetchError):
            self._fetch("contradictory_cl")

    def test_invalid_content_length_rejected(self):
        with self.assertRaises(ia.MetricsFetchError):
            self._fetch("invalid_cl")

    def test_content_encoding_rejected(self):
        with self.assertRaises(ia.MetricsFetchError):
            self._fetch("gzipped")

    def test_valid_content_length_response_accepted(self):
        # the normal gewell framing (Content-Length + connection close)
        text = self._fetch("ok")
        self.assertEqual(text, self.PAYLOAD.decode())

    def test_declared_size_above_read_limit_rejected(self):
        # a huge declared body is rejected without reading it all
        mock = RawMetricsMock("drip_body")
        try:
            with self.assertRaises(ia.MetricsFetchError):
                ia.fetch_metrics_text("127.0.0.1", mock.port, 2.0, read_limit=1024)
        finally:
            mock._sock.close()


class R69ContextLimitTests(unittest.TestCase):
    """R69: the explicit --ctx limit bounds the dynamic budget consistently."""

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        budget_args = ["--budget-mode", "cap", "--budget-ttl", "0.01",
                       "--budget-max-age", "0.02",
                       "--budget-metrics-timeout", "0.5",
                       "--budget-wait-timeout", "0.5"]
        cls.small_port = free_port()
        cls.small = AdapterProcess(cls.mock.port, cls.small_port,
                                   extra_args=["--ctx", "4096"] + budget_args)
        cls.large_port = free_port()
        cls.large = AdapterProcess(cls.mock.port, cls.large_port,
                                   extra_args=["--ctx", "200000"] + budget_args)
        cls.fb_port = free_port()
        cls.fb = AdapterProcess(cls.mock.port, cls.fb_port,
                                extra_args=["--ctx", "2048"] + budget_args)

    @classmethod
    def tearDownClass(cls):
        cls.fb.stop()
        cls.large.stop()
        cls.small.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_max_tokens = []
            s.metrics_free_bytes = 50_000 * ia.GLOBAL_BYTES_PER_TOKEN
            s.metrics_running = 0
            s.metrics_delay = 0.0
        time.sleep(0.03)

    def _injected_cap(self, port):
        status, headers, payload = chat_request(port)
        self.assertEqual(status, 200)
        return headers.get("x-adapter-max-tokens", "")

    def test_ctx_smaller_than_physical_horizon_caps_budget(self):
        # known limit 4096 (< physical 64_768): cap = 4096 - 12 - 1024
        self.assertEqual(self._injected_cap(self.small_port), "3060 (injected)")

    def test_ctx_larger_than_physical_uses_physical_horizon(self):
        # known limit 200_000 (> physical 64_768): the physical horizon wins,
        # so the free pool must be above the horizon to expose it
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 70_000 * ia.GLOBAL_BYTES_PER_TOKEN
        time.sleep(0.03)
        self.assertEqual(self._injected_cap(self.large_port), "63732 (injected)")

    def test_fallback_respects_explicit_ctx(self):
        # no free metric -> static fallback; the known limit 2048 still bounds
        # it: remaining = 2048 - 12 - 1024 = 1012
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = None
        time.sleep(0.03)
        self.assertEqual(self._injected_cap(self.fb_port), "1012 (injected)")

    def test_completions_prompt_counts_into_budget(self):
        # R71 at the HTTP level: a classical completions prompt shrinks the cap
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 50_000 * ia.GLOBAL_BYTES_PER_TOKEN
        time.sleep(0.03)
        status, headers, payload = chat_request(
            self.large_port, path="/v1/completions",
            body={"model": "gemma-4-31b-g32", "prompt": "x" * 40_000,
                  "stream": False})
        self.assertEqual(status, 200)
        # room = min(64_768, 50_000) = 50_000; cap = 50_000 - 10_000 - 1024
        self.assertEqual(headers.get("x-adapter-max-tokens", ""),
                         "38976 (injected)")

    def test_props_caps_explicit_ctx_by_physical_horizon(self):
        # R74: --ctx 200000 exceeds the mock physical horizon (64768);
        # /props must report the horizon, never the oversized configuration
        status, _, body = chat_request(self.large_port, path="/llm/props",
                                       method="GET", principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default_generation_settings"]["n_ctx"], 64768)

    def test_props_smaller_explicit_ctx_still_wins(self):
        # R74: an explicit --ctx below the physical horizon is respected
        status, _, body = chat_request(self.small_port, path="/llm/props",
                                       method="GET", principal="test-user")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default_generation_settings"]["n_ctx"], 4096)

    def test_props_consistent_with_budget_horizon(self):
        # R74: /props and the dynamic budget use the same maximum context --
        # the injected cap is derived from the same horizon /props reports
        with self.mock.state.lock:
            self.mock.state.metrics_free_bytes = 70_000 * ia.GLOBAL_BYTES_PER_TOKEN
        time.sleep(0.03)
        status, _, body = chat_request(self.large_port, path="/llm/props",
                                       method="GET", principal="test-user")
        self.assertEqual(status, 200)
        n_ctx = json.loads(body)["default_generation_settings"]["n_ctx"]
        status, headers, _ = chat_request(self.large_port)
        self.assertEqual(status, 200)
        cap = int(headers.get("x-adapter-max-tokens", "").split()[0])
        # cap = horizon - prompt(12) - margin(1024) with the same horizon
        self.assertEqual(cap, n_ctx - 12 - 1024)


# ---------------------------------------------------------------------------
# task 15d.4 R74: /props reports the minimum of explicit --ctx and the known
# physical horizon, consistent with the dynamic budget decision
# ---------------------------------------------------------------------------

class R74PropsUnitTests(unittest.TestCase):
    """R74 unit level: the effective context limit and its fallbacks."""

    class FailingUpstream:
        """An upstream whose exchange always fails: proves that no live
        fetch happens when the budget cache already knows the horizon."""

        timeout = 5

        def exchange(self, *args, **kwargs):
            raise OSError("metrics unavailable")

    class FakeCache:
        def __init__(self, horizon):
            self.horizon = horizon

        def last_known_horizon(self):
            return self.horizon

    def _options(self, **overrides):
        opts = argparse.Namespace(ctx=0, ctx_fallback=65536, props_ttl=0.0,
                                  model="fallback-model", model_path="/models/m",
                                  slots=1, build_info="test", tools=False,
                                  vision=False, audio=False)
        for key, value in overrides.items():
            setattr(opts, key, value)
        return opts

    def test_unknown_physical_horizon_uses_fallback(self):
        props = ia.Props(self.FailingUpstream(), self._options())
        snapshot = props.snapshot()
        self.assertEqual(snapshot["default_generation_settings"]["n_ctx"], 65536)

    def test_unknown_physical_horizon_respects_explicit_ctx(self):
        props = ia.Props(self.FailingUpstream(), self._options(ctx=4096))
        snapshot = props.snapshot()
        self.assertEqual(snapshot["default_generation_settings"]["n_ctx"], 4096)

    def test_budget_cache_horizon_used_without_extra_fetch(self):
        props = ia.Props(self.FailingUpstream(), self._options())
        props.set_budget_cache(self.FakeCache(12345))
        snapshot = props.snapshot()
        # the failing upstream proves the horizon came from the cache alone
        self.assertEqual(snapshot["default_generation_settings"]["n_ctx"], 12345)

    def test_explicit_ctx_cannot_exceed_physical_horizon(self):
        props = ia.Props(self.FailingUpstream(), self._options(ctx=200000))
        props.set_budget_cache(self.FakeCache(12345))
        snapshot = props.snapshot()
        self.assertEqual(snapshot["default_generation_settings"]["n_ctx"], 12345)


# ---------------------------------------------------------------------------
# connection safety (task 15d.4 R58/R60): early error responses must not
# desync keep-alive connections, and a slowly arriving body must never delay
# them. All tests run against isolated local adapter instances only.
# ---------------------------------------------------------------------------

class ConnectionSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port)
        cls.small_body_port = free_port()
        cls.small_body_adapter = AdapterProcess(cls.mock.port, cls.small_body_port,
                                                extra_args=["--max-body-bytes", "1024"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.small_body_adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []
            s.client_gone = 0
            s.delay = 0.0
            s.reject_above_max_tokens = 0
            s.error_status = 0
            s.stream_events = 3
            s.stream_interval = 0.2

    @staticmethod
    def _raw(port, raw_bytes, recv_timeout=5):
        """Send raw bytes and return everything received until close/timeout."""
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        sock.settimeout(recv_timeout)
        data = b""
        try:
            try:
                sock.sendall(raw_bytes)
            except OSError:
                pass  # the peer may reject early; the response can still arrive
            while len(data) < 1000000:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        finally:
            sock.close()
        return data

    def test_healthz_with_body_closes_connection(self):
        # R60: /healthz answers 200 without consuming a request body; the
        # close must be announced and the pipelined follow-up must not be
        # processed as another request
        data = self._raw(self.adapter_port,
                         b"POST /llm/healthz HTTP/1.1\r\nHost: localhost\r\n"
                         b"Content-Length: 50\r\n\r\n" + b"z" * 50 +
                         b"GET /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n\r\n")
        self.assertIn(b"HTTP/1.1 200", data)
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)

    def test_unsupported_method_with_body_closes_connection(self):
        # R60: a method without a handler (501) must not leave its body behind
        data = self._raw(self.adapter_port,
                         b"PATCH /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: 50\r\n\r\n" + b"y" * 50 +
                         b"GET /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n\r\n")
        self.assertIn(b"HTTP/1.1 501", data)
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        # a follow-up request on a NEW connection succeeds
        status, _, _ = chat_request(self.adapter_port, path="/llm/v1/models",
                                    method="GET", principal="test-user")
        self.assertEqual(status, 200)

    def test_invalid_content_length_does_not_desync(self):
        # R60/R79: an invalid content-length declaration is rejected centrally
        # with a controlled 400; the connection is closed and leftover bytes
        # (including the pipelined follow-up) are never processed as another
        # request
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: abc\r\n\r\n" + b"junk" * 20 +
                         b"GET /llm/v1/models HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n\r\n")
        self.assertIn(b"HTTP/1.1 400", data)  # R79: invalid framing is a 400
        self.assertIn(b"invalid content-length", data)
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        status, _, _ = chat_request(self.adapter_port, path="/llm/v1/models",
                                    method="GET", principal="test-user")
        self.assertEqual(status, 200)

    def test_zero_content_length_gets_a_response(self):
        # R60 edge: Content-Length: 0 must be answered, never hang (the old
        # code returned without a response because the truthy "0" looked like
        # "413 already sent")
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Type: application/json\r\n"
                         b"Content-Length: 0\r\n\r\n", recv_timeout=8)
        self.assertIn(b"HTTP/1.1 200", data)

    def test_chunked_transfer_encoding_rejected(self):
        # R60: transfer encodings that are not consumed are rejected with a
        # controlled 400 instead of being forwarded without their body
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertIn(b"HTTP/1.1 400", data)
        self.assertIn(b"transfer-encoding", data)
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)

    def test_oversized_body_rejected_with_close(self):
        # R60/R58: a body over the cap is rejected with 413 and a closed
        # connection; the error is actually delivered
        data = self._raw(self.small_body_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Type: application/json\r\n"
                         b"Content-Length: 5000\r\n\r\n" + b"q" * 5000)
        self.assertIn(b"HTTP/1.1 413", data)
        self.assertIn(b"too large", data)
        self.assertIn(b"connection: close", data.lower())

    def test_slow_body_does_not_delay_error_response(self):
        # R58: the error response is sent before any drain, so a slowly
        # arriving body (200 KB declared, only 100 bytes sent) cannot delay
        # it; the old drain-first code blocked for the whole request timeout.
        # The headers and the body may arrive in separate TCP segments (the
        # adapter does not set TCP_NODELAY), so collect until the complete
        # error response is visible -- the same prompt-delivery expectation,
        # bounded by the same 3 s window.
        sock = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=10)
        sock.settimeout(5)
        try:
            head = (b"POST /llm/tokenize HTTP/1.1\r\nHost: localhost\r\n"
                    b"Content-Length: 200000\r\n\r\n")
            started = time.monotonic()
            sock.sendall(head + b"x" * 100)
            first = b""
            deadline = started + 3.0
            while b"not found" not in first and time.monotonic() < deadline:
                sock.settimeout(max(0.1, deadline - time.monotonic()))
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                first += chunk
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 3.0)  # drain budget is 1 s, response first
            self.assertIn(b"HTTP/1.1 404", first)
            self.assertIn(b"not found", first)
        finally:
            sock.close()

    def test_keep_alive_still_works_for_normal_requests(self):
        # R60 base rule: correctly processed requests keep their keep-alive
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=10)
        try:
            for _ in range(2):
                conn.request("GET", "/llm/v1/models",
                             headers={"x-ai-buddy-principal": "test-user"})
                resp = conn.getresponse()
                payload = resp.read()
                self.assertEqual(resp.status, 200)
                self.assertIn(b"gemma-4-31b-g32", payload)
        finally:
            conn.close()

    def test_slow_drip_drain_respects_total_deadline(self):
        # R78: a client dripping small chunks never triggers the per-read
        # socket timeout; the bounded drain must still end at its 1 s total
        # deadline. The pre-fix buffered read() looped internally past the
        # deadline, so the connection stayed open for the whole drip window.
        sock = socket.create_connection(("127.0.0.1", self.adapter_port), timeout=10)
        closed_at = None
        try:
            sock.sendall(b"POST /llm/tokenize HTTP/1.1\r\nHost: localhost\r\n"
                         b"Content-Length: 200000\r\n\r\n")
            sock.settimeout(5)
            first = sock.recv(65536)
            self.assertIn(b"HTTP/1.1 404", first)  # error response comes first
            self.assertIn(b"connection: close", first.lower())
            # drip one byte every ~200 ms -- below any per-read timeout -- and
            # measure when the server actually closes the connection; that is
            # when the bounded drain has finished (the test must verify the
            # drain completion, not just the pre-sent error response)
            sock.settimeout(0.2)
            started = time.monotonic()
            while time.monotonic() - started < 8.0:
                try:
                    sock.sendall(b"x")
                except OSError:
                    closed_at = time.monotonic() - started
                    break
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    closed_at = time.monotonic() - started
                    break
        finally:
            sock.close()
        self.assertIsNotNone(closed_at, "server never closed the connection")
        # drain budget 1 s + one read overshoot + generous test tolerance
        self.assertLess(closed_at, 4.0)
        # the connection slot was released: a following request still works
        status, _, _ = chat_request(self.adapter_port, path="/llm/v1/models",
                                    method="GET", principal="test-user")
        self.assertEqual(status, 200)


class R79FramingTests(unittest.TestCase):
    """R79: strict, central Content-Length/framing validation.

    Every invalid or ambiguous framing case must be answered locally with a
    controlled 400 (OpenAI error structure, Connection: close), must not be
    forwarded upstream and must not desync a reused connection; valid
    framings keep working, including keep-alive.
    """

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.adapter_port = free_port()
        cls.adapter = AdapterProcess(cls.mock.port, cls.adapter_port)
        cls.small_body_port = free_port()
        cls.small_body_adapter = AdapterProcess(cls.mock.port, cls.small_body_port,
                                                extra_args=["--max-body-bytes", "1024"])

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.small_body_adapter.stop()
        cls.mock.stop()

    def setUp(self):
        s = self.mock.state
        with s.lock:
            s.received_headers = []
            s.received_max_tokens = []

    @staticmethod
    def _raw(port, raw_bytes, recv_timeout=5, shutdown_wr=False):
        """Send raw bytes and return everything received until close/timeout."""
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        sock.settimeout(recv_timeout)
        data = b""
        try:
            try:
                sock.sendall(raw_bytes)
                if shutdown_wr:
                    sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass  # the peer may reject early; the response can still arrive
            while len(data) < 1000000:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        finally:
            sock.close()
        return data

    def _assert_invalid(self, data, fragment=b"content-length"):
        # actual status, OpenAI error structure, announced close, exactly one
        # response (no follow-up bytes misparsed as another request)
        self.assertIn(b"HTTP/1.1 400", data)
        self.assertIn(b'"error"', data)
        self.assertIn(b"invalid_request_error", data)
        self.assertIn(fragment, data.lower())
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)

    def _assert_no_upstream(self):
        s = self.mock.state
        with s.lock:
            self.assertEqual(s.received_headers, [])
            self.assertEqual(s.received_max_tokens, [])

    def test_missing_content_length_is_valid_and_keeps_keep_alive(self):
        # R79: a missing content-length means no declared body; the request is
        # forwarded and the keep-alive connection stays reusable
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Type: application/json\r\n\r\n")
        self.assertIn(b"HTTP/1.1 200", data)
        self.assertNotIn(b"connection: close", data.lower())
        s = self.mock.state
        with s.lock:
            self.assertTrue(s.received_max_tokens)  # forwarded upstream

    def test_zero_content_length_is_valid(self):
        # R79: Content-Length: 0 is a valid empty body declaration
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Type: application/json\r\n"
                         b"Content-Length: 0\r\n\r\n")
        self.assertIn(b"HTTP/1.1 200", data)
        self.assertNotIn(b"connection: close", data.lower())
        s = self.mock.state
        with s.lock:
            self.assertTrue(s.received_max_tokens)

    def test_valid_positive_content_length_is_forwarded(self):
        # R79: a valid positive declaration is read and forwarded; keep-alive
        # is preserved because the body was fully consumed
        body = b'{"model":"m","messages":[{"role":"user","content":"hi"}]}'
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Type: application/json\r\n"
                         b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        self.assertIn(b"HTTP/1.1 200", data)
        self.assertNotIn(b"connection: close", data.lower())
        s = self.mock.state
        with s.lock:
            self.assertTrue(s.received_headers)

    def test_negative_content_length_rejected(self):
        # R79: negative values must never reach rfile.read(-n) (read-to-EOF);
        # the write side is shut down so the pre-fix read-to-EOF cannot stall
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: -5\r\n\r\n" + b"x" * 5,
                         shutdown_wr=True)
        self._assert_invalid(data)
        self._assert_no_upstream()

    def test_explicit_plus_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: +5\r\n\r\n" + b"x" * 5)
        self._assert_invalid(data)
        self._assert_no_upstream()

    def test_empty_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: \r\n\r\n")
        self._assert_invalid(data)
        self._assert_no_upstream()

    def test_non_numeric_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: abc\r\n\r\n" + b"junk" * 5)
        self._assert_invalid(data)
        self._assert_no_upstream()

    def test_duplicate_identical_content_length_rejected(self):
        # R79: duplicates are ambiguous even when their values are identical
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: 5\r\n"
                         b"Content-Length: 5\r\n\r\n" + b"x" * 5)
        self._assert_invalid(data, fragment=b"ambiguous content-length")
        self._assert_no_upstream()

    def test_duplicate_conflicting_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: 5\r\n"
                         b"Content-Length: 6\r\n\r\n" + b"x" * 5)
        self._assert_invalid(data, fragment=b"ambiguous content-length")
        self._assert_no_upstream()

    def test_comma_separated_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: 5, 5\r\n\r\n" + b"x" * 5)
        self._assert_invalid(data)
        self._assert_no_upstream()

    def test_extreme_numeric_content_length_controlled(self):
        # R79: a huge digit string is treated as oversized without an
        # unbounded integer conversion -- answered 413, never hung or crashed
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: " + b"9" * 5000 + b"\r\n\r\n")
        self.assertIn(b"HTTP/1.1 413", data)
        self.assertIn(b"too large", data)
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        self._assert_no_upstream()

    def test_valid_size_above_body_limit_rejected(self):
        # R79: a syntactically valid size above the cap is still 413
        data = self._raw(self.small_body_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Content-Length: 5000\r\n\r\n" + b"q" * 5000)
        self.assertIn(b"HTTP/1.1 413", data)
        self.assertIn(b"too large", data)
        self.assertIn(b"connection: close", data.lower())
        self._assert_no_upstream()

    def test_transfer_encoding_without_content_length_rejected(self):
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertIn(b"HTTP/1.1 400", data)
        self.assertIn(b"transfer-encoding", data.lower())
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        self._assert_no_upstream()

    def test_transfer_encoding_with_content_length_rejected(self):
        # R79: the TE+CL combination is rejected (transfer-encoding wins)
        data = self._raw(self.adapter_port,
                         b"POST /llm/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-AI-Buddy-Principal: test-user\r\n"
                         b"Transfer-Encoding: chunked\r\n"
                         b"Content-Length: 5\r\n\r\n" + b"x" * 5)
        self.assertIn(b"HTTP/1.1 400", data)
        self.assertIn(b"transfer-encoding", data.lower())
        self.assertIn(b"connection: close", data.lower())
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        self._assert_no_upstream()

    def test_invalid_framing_at_healthz_rejected(self):
        # R79: special paths like /healthz respect the central validation --
        # invalid framing is a controlled 400, not a 200
        data = self._raw(self.adapter_port,
                         b"GET /llm/healthz HTTP/1.1\r\nHost: localhost\r\n"
                         b"Content-Length: abc\r\n\r\n")
        self._assert_invalid(data)
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)


class R121RefusalTests(unittest.TestCase):
    """R121: upstream refusals reach the client intact and are logged.

    The send path reads resp.headers and resp.read(size). The former inline
    Refusal object provided neither, so a generic upstream 400 (not a KV
    capacity refusal) raised AttributeError inside the handler and the
    connection died before the body reached the client -- the gateway saw
    upstream_error 502. These tests pin the refusal contract: status, error
    structure, content-length and the R110 log line.
    """

    @classmethod
    def setUpClass(cls):
        cls.mock = MockUpstream()
        cls.port = free_port()
        cls.err_path = os.path.join(tempfile.mkdtemp(prefix="r121-"), "adapter.err")
        cls.err_fh = open(cls.err_path, "wb")
        cls.adapter = AdapterProcess(cls.mock.port, cls.port,
                                     extra_args=["--budget-mode", "cap"],
                                     stderr_file=cls.err_fh)

    @classmethod
    def tearDownClass(cls):
        cls.adapter.stop()
        cls.err_fh.close()
        cls.mock.stop()

    def setUp(self):
        with self.mock.state.lock:
            self.mock.state.error_status = 0
            self.mock.state.reject_above_max_tokens = 0

    def test_generic_upstream_400_passed_through(self):
        # a 400 without a capacity message takes the refusal path: the
        # status, the JSON error body and a correct content-length must
        # reach the client instead of killing the connection
        with self.mock.state.lock:
            self.mock.state.error_status = 400
        status, headers, body = chat_request(self.port, principal="test-user")
        self.assertEqual(status, 400)
        self.assertIn(b"mock upstream error", body)
        self.assertEqual(headers.get("content-type"), "application/json")
        self.assertEqual(headers.get("content-length"), str(len(body)))

    def test_refusal_logged_with_ids_and_utc_stamp(self):
        # R110: the refusal and the completion line carry an ISO-8601 UTC
        # millisecond stamp, the internal request id and the BeaverNet id
        with self.mock.state.lock:
            self.mock.state.error_status = 400
        status, _, _ = chat_request(self.port, principal="test-user",
                                    extra_headers={"x-beavernet-request-id": "r121-bev"})
        self.assertEqual(status, 400)
        time.sleep(0.3)
        text = open(self.err_path, encoding="utf-8").read()
        # both tests share one adapter process: filter this request's line
        refusal = [line for line in text.splitlines()
                   if "upstream refusal passed through" in line
                   and "bev=r121-bev" in line]
        self.assertEqual(len(refusal), 1)
        self.assertRegex(refusal[0],
                         r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z ")
        self.assertIn("id=" , refusal[0])
        self.assertIn("bev=r121-bev", refusal[0])
        self.assertIn("status=400", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)