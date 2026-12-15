"""Tests for staging/serve-staging.py gateway proxy hardening (task 15f.3, R98).

Every test uses a local mock upstream and real HTTP connections only — no
external services and no load against the shared inference backends. The suite
covers the bounded streaming request forward, early gateway rejection handling,
request-framing validation, per-service size limits, connection release after
errors, the unchanged SSE response relay and client cancellation.

Run with:  python3 staging/test_serve_staging.py
"""
import http.client
import importlib.util
import json
import os
import socket
import threading
import time
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, "serve-staging.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("serve_staging_under_test",
                                                  MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ss = _load_module()


def _current_rss_bytes():
    """Current resident set size from /proc/self/statm, or None."""
    try:
        with open("/proc/self/statm", "r") as handle:
            fields = handle.read().split()
        return int(fields[1]) * 4096
    except (OSError, IndexError, ValueError):
        return None


class MockUpstream:
    """A configurable raw-socket HTTP server standing in for the gateway.

    Records, per connection, the request head, headers, body arrival timing
    (first/last byte), whether the body was fully read, and how many SSE
    events were sent. Modes:

      echo         read the body, reply 200 with {"echo": <body>}
      discard      read the body in chunks and drop it, reply 200 {"ok": true}
      sse          stream chunked SSE lines with a delay between each
      early_error  reply with `status` straight after the headers, never read
                   the body (simulates an early gateway 401/403/413/429/503)
    """

    def __init__(self, mode="echo", status=200, sse_events=None, sse_delay=0.0):
        self.mode = mode
        self.status = status
        self.sse_events = sse_events or []
        self.sse_delay = sse_delay
        self.received = []
        self.connections = 0
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        while self._running:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _send_simple(self, conn, status, body):
        conn.sendall(
            b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n" % (status, len(body))
            + body)

    def _handle(self, conn):
        rec = {"headers": {}, "body": b"", "t_headers": None, "t_first": None,
               "t_last": None, "body_fully_read": False, "events_sent": 0,
               "send_error": False}
        self.received.append(rec)
        try:
            f = conn.makefile("rb")
            head = f.readline()
            rec["head"] = head
            rec["t_headers"] = time.monotonic()
            headers = {}
            while True:
                line = f.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                key, _, value = line.partition(b":")
                headers[key.strip().lower().decode()] = value.strip().decode()
            rec["headers"] = headers
            length = int(headers.get("content-length", "0") or 0)

            if self.mode == "early_error":
                # answer before reading any body: the gateway rejected on
                # headers/keys, so the full upload must never be forced
                self._send_simple(conn, self.status,
                                  b'{"error":{"message":"rejected","type":"'
                                  b'invalid_request_error","code":"x"}}')
                rec["body_fully_read"] = False
                return

            # read the body in bounded chunks, recording arrival timing; only
            # the echo mode retains it, so the discard mode keeps the mock's
            # own memory bounded (the memory test then measures the proxy)
            remaining = length
            retain = (self.mode == "echo")
            chunks = []
            while remaining > 0:
                chunk = f.read1(min(65536, remaining))
                if not chunk:
                    break
                now = time.monotonic()
                if rec["t_first"] is None:
                    rec["t_first"] = now
                rec["t_last"] = now
                if retain:
                    chunks.append(chunk)
                remaining -= len(chunk)
            rec["body"] = b"".join(chunks) if retain else b""
            rec["body_fully_read"] = (remaining == 0)

            if self.mode == "sse":
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                for event in self.sse_events:
                    data = event.encode("utf-8") + b"\n\n"
                    conn.sendall(b"%x\r\n" % len(data) + data + b"\r\n")
                    rec["events_sent"] += 1
                    if self.sse_delay:
                        time.sleep(self.sse_delay)
                conn.sendall(b"0\r\n\r\n")
                return

            if self.mode == "echo":
                resp = json.dumps({"echo": rec["body"].decode("utf-8", "replace")}
                                  ).encode("utf-8")
            else:  # discard
                resp = b'{"ok": true}'
            self._send_simple(conn, 200, resp)
        except (OSError, ValueError):
            rec["send_error"] = True
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self._running = False
        try:
            self._sock.close()
        except OSError:
            pass


def _read_simple_response(sock, timeout=8.0):
    """Read a non-chunked HTTP response (status line, headers, body) from a
    raw socket. Returns (status_code, headers, body)."""
    sock.settimeout(timeout)
    f = sock.makefile("rb")
    status_line = f.readline()
    if not status_line:
        return None, {}, b""
    status = int(status_line.split()[1])
    headers = {}
    while True:
        line = f.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        key, _, value = line.partition(b":")
        headers[key.strip().lower().decode()] = value.strip().decode()
    body = b""
    if "content-length" in headers:
        body = f.read(int(headers["content-length"]))
    else:
        body = f.read()
    return status, headers, body


class ProxyTestBase(unittest.TestCase):
    """Starts a mock upstream and a staging server wired to it per test."""

    def setUp(self):
        self.mock = None
        self.server = None
        self.server_thread = None

    def tearDown(self):
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except OSError:
                pass
        if self.mock is not None:
            self.mock.close()
        # let the connection counter settle so later tests start clean
        deadline = time.monotonic() + 2.0
        while ss.StagingServer._conn_count > 0 and time.monotonic() < deadline:
            time.sleep(0.02)

    def start(self, mock=None, mic=True):
        self.mock = mock or MockUpstream(mode="echo")
        self.server = ss.StagingServer(("127.0.0.1", 0), ss.Handler)
        self.server.llm_upstream = ("127.0.0.1", self.mock.port)
        if mic:
            # /asr routes only forward when the mic feature is wired
            self.server.mic = {"dir": "unused", "tag": "<script></script>"}
        self.server_thread = threading.Thread(target=self.server.serve_forever,
                                              daemon=True)
        self.server_thread.start()
        time.sleep(0.05)
        return self.server.server_address[1]

    def http_conn(self, port):
        return http.client.HTTPConnection("127.0.0.1", port, timeout=8)

    def raw_conn(self, port):
        sock = socket.create_connection(("127.0.0.1", port), timeout=8)
        return sock


class TestRegularRequests(ProxyTestBase):
    """Cases 1-3: regular JSON and multipart requests, byte-identical."""

    def test_regular_json_request(self):
        port = self.start(MockUpstream(mode="echo"))
        payload = json.dumps({"model": "gemma-4-31b-g32",
                              "messages": [{"role": "user", "content": "Hi"}]}
                             ).encode()
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/chat/completions", body=payload,
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        body = resp.read()
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(body)["echo"], payload.decode())
        conn.close()

    def test_regular_multipart_audio_upload(self):
        port = self.start(MockUpstream(mode="echo"), mic=True)
        boundary = "----abc123"
        audio = b"RIFF....WAVEfmt " + bytes(range(200))
        parts = (
            b"--" + boundary.encode() + b"\r\n"
            b'Content-Disposition: form-data; name="file"; filename="a.wav"\r\n'
            b"Content-Type: audio/wav\r\n\r\n" + audio + b"\r\n"
            b"--" + boundary.encode() + b"\r\n"
            b'Content-Disposition: form-data; name="response_format"\r\n\r\n'
            b"json\r\n"
            b"--" + boundary.encode() + b"--\r\n")
        conn = self.http_conn(port)
        conn.request("POST", "/asr/v1/audio/transcriptions", body=parts,
                     headers={"Content-Type": "multipart/form-data; boundary="
                              + boundary,
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        body = resp.read()
        self.assertEqual(resp.status, 200)
        # the multipart body arrived byte-identical at the upstream (compare
        # the raw recorded bytes, not a UTF-8 JSON round-trip)
        self.assertEqual(self.mock.received[-1]["body"], parts)
        conn.close()

    def test_body_forwarded_byte_identical(self):
        port = self.start(MockUpstream(mode="echo"))
        payload = os.urandom(4096)
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/completions", body=payload,
                     headers={"Content-Type": "application/octet-stream",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        # the mock echoes what it received; compare against the sent bytes
        self.assertEqual(self.mock.received[-1]["body"], payload)
        conn.close()


class TestStreamingForward(ProxyTestBase):
    """Cases 4-5: incremental forwarding and bounded memory."""

    def test_incremental_forward_before_upload_complete(self):
        # The client drips the body over ~2 s. With streaming the upstream
        # sees the first byte long before the last; with full buffering it
        # would see everything at once at the end (t_last - t_first ~ 0).
        port = self.start(MockUpstream(mode="discard"))
        sock = self.raw_conn(port)
        chunk = b"x" * 65536
        n_chunks = 5
        total = chunk * n_chunks
        head = (b"POST /llm/v1/completions HTTP/1.1\r\n"
                b"Host: ai-dev.kombrink.page\r\n"
                b"Authorization: Bearer k1\r\n"
                b"Content-Type: application/octet-stream\r\n"
                b"Content-Length: " + str(len(total)).encode() + b"\r\n\r\n")
        sock.sendall(head)
        for _ in range(n_chunks):
            sock.sendall(chunk)
            time.sleep(0.4)
        # read the upstream's final response
        sock.sendall(b"")
        status, _headers, _body = _read_simple_response(sock, timeout=8)
        sock.close()
        rec = self.mock.received[-1]
        self.assertTrue(rec["body_fully_read"])
        span = (rec["t_last"] or 0) - (rec["t_first"] or 0)
        # incremental: the first byte arrived well before the last (~1.6 s span)
        self.assertGreater(span, 0.5,
                           "body did not arrive incrementally (span=%.3f)" % span)

    def test_bounded_memory_for_large_upload(self):
        rss0 = _current_rss_bytes()
        if rss0 is None:
            self.skipTest("/proc/self/statm unavailable")
        port = self.start(MockUpstream(mode="discard"))
        size = 16 * 1024 * 1024
        payload = b"y" * size  # allocated before the baseline sample
        rss_before = _current_rss_bytes()
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/completions", body=payload,
                     headers={"Content-Type": "application/octet-stream",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        rss_after = _current_rss_bytes()
        self.assertEqual(self.mock.received[-1]["body_fully_read"], True)
        # streaming uses one 64 KiB chunk buffer; buffering would add ~size
        growth = rss_after - rss_before
        self.assertLess(growth, 4 * 1024 * 1024,
                        "proxy memory grew by %d bytes for a %d byte upload"
                        % (growth, size))


class TestEarlyRejection(ProxyTestBase):
    """Cases 6-8: gateway auth/admission rejections relayed, upload not forced."""

    def test_missing_key_relays_gateway_401(self):
        port = self.start(MockUpstream(mode="early_error", status=401))
        conn = self.http_conn(port)
        # no Authorization header at all
        conn.request("POST", "/llm/v1/chat/completions", body=b"{}",
                     headers={"Content-Type": "application/json",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 401)
        # the request was forwarded without serve-staging adding any auth
        rec = self.mock.received[-1]
        self.assertNotIn("authorization", rec["headers"])
        conn.close()

    def test_missing_privilege_relays_gateway_403(self):
        port = self.start(MockUpstream(mode="early_error", status=403))
        conn = self.http_conn(port)
        conn.request("POST", "/asr/v1/audio/transcriptions", body=b"--x--",
                     headers={"Content-Type": "multipart/form-data",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 403)
        conn.close()

    def test_early_error_during_running_upload(self):
        # The gateway answers 401 as soon as it has the headers, while the
        # client is still dripping a slow body. The proxy must relay the 401
        # and stop forwarding instead of forcing the full upload.
        port = self.start(MockUpstream(mode="early_error", status=401))
        sock = self.raw_conn(port)
        head = (b"POST /llm/v1/chat/completions HTTP/1.1\r\n"
                b"Host: ai-dev.kombrink.page\r\n"
                b"Authorization: Bearer bad\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: 5000000\r\n\r\n")
        sock.sendall(head)
        start = time.monotonic()
        # drip a little, then watch for the early response without finishing
        sock.sendall(b"z" * 1024)
        sock.settimeout(5.0)
        status_line = sock.makefile("rb").readline()
        elapsed = time.monotonic() - start
        sock.close()
        self.assertTrue(status_line.startswith(b"HTTP/1."),
                        "expected an HTTP response, got %r" % status_line)
        self.assertEqual(status_line.split()[1], b"401",
                         "expected early 401, got %r" % status_line)
        # the 401 arrived quickly, long before a 5 MB upload could finish
        self.assertLess(elapsed, 4.0)
        rec = self.mock.received[-1]
        self.assertFalse(rec["body_fully_read"],
                         "proxy forced the full upload despite the early 401")


class TestFramingAndLimits(ProxyTestBase):
    """Cases 9-11: size limits, invalid/duplicate Content-Length, bad framing."""

    def test_asr_oversize_rejected_413(self):
        port = self.start(MockUpstream(mode="echo"), mic=True)
        sock = self.raw_conn(port)
        # declare more than the 16 MiB ASR cap; the proxy rejects on the
        # declared length without reading the body
        sock.sendall(b"POST /asr/v1/audio/transcriptions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Type: audio/wav\r\n"
                     b"Content-Length: 20000000\r\n\r\n")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 413)

    def test_llm_allows_body_under_32mib(self):
        port = self.start(MockUpstream(mode="discard"))
        sock = self.raw_conn(port)
        # 20 MiB is under the LLM cap: the proxy must accept the framing and
        # stream it (we only send the head, then read the upstream response is
        # not required; assert it is not a 413)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Type: application/octet-stream\r\n"
                     b"Content-Length: 20000000\r\n\r\n")
        sock.sendall(b"q" * 1024)
        sock.settimeout(5.0)
        try:
            status_line = sock.makefile("rb").readline()
        except OSError:
            status_line = b""
        sock.close()
        self.assertNotIn(b"413", status_line,
                         "20 MiB LLM body was wrongly rejected")

    def test_llm_oversize_rejected_413(self):
        port = self.start(MockUpstream(mode="echo"))
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Type: application/octet-stream\r\n"
                     b"Content-Length: 40000000\r\n\r\n")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 413)

    def test_invalid_content_length_rejected_400(self):
        port = self.start(MockUpstream(mode="echo"))
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Length: abc\r\n\r\n")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 400)

    def test_duplicate_content_length_rejected_400(self):
        port = self.start(MockUpstream(mode="echo"))
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Length: 5\r\n"
                     b"Content-Length: 5\r\n\r\n"
                     b"12345")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 400)

    def test_transfer_encoding_rejected_400(self):
        port = self.start(MockUpstream(mode="echo"))
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Transfer-Encoding: chunked\r\n\r\n"
                     b"0\r\n\r\n")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 400)

    def test_contradictory_framing_te_plus_cl_rejected_400(self):
        port = self.start(MockUpstream(mode="echo"))
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Transfer-Encoding: chunked\r\n"
                     b"Content-Length: 5\r\n\r\n"
                     b"12345")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 400)


class TestAbortAndSlowUpload(ProxyTestBase):
    """Cases 12-13: aborted upload and slow-drip upload."""

    def test_aborted_upload_handled_cleanly(self):
        port = self.start(MockUpstream(mode="discard"))
        sock = self.raw_conn(port)
        total = 1000000
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Type: application/octet-stream\r\n"
                     b"Content-Length: " + str(total).encode() + b"\r\n\r\n")
        sock.sendall(b"a" * 4096)
        sock.close()  # abort mid-upload
        time.sleep(0.3)
        # the server must stay alive and serve a follow-up request
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/completions", body=b"{}",
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 200)
        conn.close()

    def test_slow_drip_upload_completes(self):
        port = self.start(MockUpstream(mode="discard"))
        sock = self.raw_conn(port)
        chunk = b"z" * 4096
        n_chunks = 8
        total = chunk * n_chunks
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Type: application/octet-stream\r\n"
                     b"Content-Length: " + str(len(total)).encode() + b"\r\n\r\n")
        for _ in range(n_chunks):
            sock.sendall(chunk)
            time.sleep(0.15)
        status, _h, _b = _read_simple_response(sock, timeout=8)
        sock.close()
        self.assertEqual(status, 200)
        self.assertTrue(self.mock.received[-1]["body_fully_read"])


class TestConnectionLifecycle(ProxyTestBase):
    """Cases 14-15: connection release and recovery after rejections."""

    def test_connections_released_after_rejection(self):
        port = self.start(MockUpstream(mode="early_error", status=400))
        for _ in range(5):
            sock = self.raw_conn(port)
            sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                         b"Host: ai-dev.kombrink.page\r\n"
                         b"Authorization: Bearer k1\r\n"
                         b"Content-Length: abc\r\n\r\n")
            _read_simple_response(sock)
            sock.close()
        deadline = time.monotonic() + 3.0
        while ss.StagingServer._conn_count > 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(ss.StagingServer._conn_count, 0,
                         "connections were not released after rejections")

    def test_successful_request_after_rejected_request(self):
        port = self.start(MockUpstream(mode="echo"))
        # a rejected request first (invalid framing)
        sock = self.raw_conn(port)
        sock.sendall(b"POST /llm/v1/completions HTTP/1.1\r\n"
                     b"Host: ai-dev.kombrink.page\r\n"
                     b"Authorization: Bearer k1\r\n"
                     b"Content-Length: abc\r\n\r\n")
        status, _h, _b = _read_simple_response(sock)
        sock.close()
        self.assertEqual(status, 400)
        # then a valid request on a fresh connection succeeds
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/completions", body=b'{"a":1}',
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 200)
        conn.close()


class TestSseRelay(ProxyTestBase):
    """Cases 16-17: SSE streaming unchanged and cancellation propagation."""

    def test_sse_streaming_unchanged(self):
        events = ["data: token%d" % i for i in range(5)]
        port = self.start(MockUpstream(mode="sse", sse_events=events,
                                       sse_delay=0.15))
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/chat/completions",
                     body=b'{"stream":true}',
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        received = b""
        first = time.monotonic()
        first_seen = None
        while True:
            line = resp.readline()
            if not line:
                break
            if first_seen is None and line.startswith(b"data:"):
                first_seen = time.monotonic() - first
            received += line
        conn.close()
        text = received.decode()
        for i in range(5):
            self.assertIn("token%d" % i, text)
        # the first token arrived well before the whole stream finished
        self.assertIsNotNone(first_seen)
        self.assertLess(first_seen, 0.9)

    def test_cancellation_during_generation_closes_upstream(self):
        events = ["data: token%d" % i for i in range(8)]
        port = self.start(MockUpstream(mode="sse", sse_events=events,
                                       sse_delay=0.3))
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/chat/completions",
                     body=b'{"stream":true}',
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "Host": "ai-dev.kombrink.page"})
        resp = conn.getresponse()
        # read one token, then cancel: the client goes away mid-generation
        resp.readline()
        conn.close()
        # give the proxy time to notice the closed client and tear the
        # upstream connection down (it writes per event, so one event cycle)
        time.sleep(1.2)
        rec = self.mock.received[-1]
        # the upstream must have stopped early: not all events were sent,
        # or its sends failed once the proxy closed the connection
        self.assertTrue(rec["events_sent"] < len(events) or rec["send_error"],
                        "upstream kept generating after client cancellation "
                        "(events_sent=%d)" % rec["events_sent"])
        self.assertGreaterEqual(rec["events_sent"], 1)


if __name__ == "__main__":
    unittest.main()