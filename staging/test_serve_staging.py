"""Tests for staging/serve-staging.py gateway proxy hardening (tasks 15f.3
and 15f.4: R98, R100, R107-R109, R97).

Every test uses a local mock upstream and real HTTP connections only — no
external services and no load against the shared inference backends. The suite
covers the bounded streaming request forward, early gateway rejection handling,
request-framing validation, per-service size limits, connection release after
errors, the unchanged SSE response relay and client cancellation, upload
pauses over the check cap (R107), the strict total deadline (R108), Expect and
interim-response handling (R109), the ASR routing decoupling (R100) and the
mic-wiring regressions (R97).

Run with:  python3 staging/test_serve_staging.py
"""
import base64
import http.client
import importlib.util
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
      error_after_body  read `error_after_bytes`, then reply with `status`
                   while the client may still be paused mid-upload (R107)
      interim_then_ok   send an interim 100 Continue after the headers, then
                   read the body and reply 200 {"echo": <body>} (R109)
      stall        never read the body (tiny receive window), so the proxy
                   send blocks until the upload deadline expires (R108)
    """

    def __init__(self, mode="echo", status=200, sse_events=None, sse_delay=0.0,
                 error_after_bytes=0):
        self.mode = mode
        self.status = status
        self.sse_events = sse_events or []
        self.sse_delay = sse_delay
        self.error_after_bytes = error_after_bytes
        self.received = []
        self.connections = 0
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if mode == "stall":
            # tiny advertised receive window so the proxy send blocks quickly
            try:
                self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            except OSError:
                pass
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

            if self.mode == "error_after_body":
                # R107 coverage: read only the first bytes, then reject while
                # the client may still be paused mid-upload
                want = self.error_after_bytes
                got = 0
                while got < want:
                    chunk = f.read1(min(65536, want - got))
                    if not chunk:
                        break
                    got += len(chunk)
                    now = time.monotonic()
                    if rec["t_first"] is None:
                        rec["t_first"] = now
                    rec["t_last"] = now
                self._send_simple(conn, self.status,
                                  b'{"error":{"message":"rejected","type":"'
                                  b'invalid_request_error","code":"x"}}')
                rec["body"] = b""
                rec["body_fully_read"] = False
                return

            if self.mode == "interim_then_ok":
                # R109: an interim 1xx answer precedes the final response;
                # the proxy must keep streaming the body and skip the interim
                conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
                rec["sent_interim"] = True

            if self.mode == "stall":
                # R108: never read the body, so the proxy send blocks until
                # the upload deadline expires; the connection closes with it
                rec["body_fully_read"] = False
                end = time.monotonic() + 10.0
                while time.monotonic() < end and self._running:
                    time.sleep(0.1)
                return

            # read the body in bounded chunks, recording arrival timing; only
            # the echo mode retains it, so the discard mode keeps the mock's
            # own memory bounded (the memory test then measures the proxy)
            remaining = length
            retain = self.mode in ("echo", "interim_then_ok")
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

            if self.mode in ("echo", "interim_then_ok"):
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
            # the mic wiring only controls the UI tag and the /mic/* assets;
            # /asr/* always forwards to the gateway (task 15f.4, R100)
            self.server.mic = {"dir": "unused", "tag": "<script></script>"}
        else:
            self.server.mic = None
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


def _drip_post(port, chunks, pause=0.0, settle=0.0,
               path="/llm/v1/chat/completions", expect=None, declare=None,
               defer_shutdown=False, observe=8.0):
    """Raw-socket POST that drips chunks with pauses between them.

    Returns a dict with status/headers/body/sent/error and t_resp (seconds
    from start until the response was fully read). Send errors after the
    first chunk are tolerated so a test can still read an early gateway
    answer that arrived while the client was paused.
    """
    total = sum(len(c) for c in chunks)
    body_length = total if declare is None else declare
    out = {"status": None, "headers": {}, "body": b"", "sent": 0,
           "error": None, "t_resp": None, "send_error": None}
    sock = socket.create_connection(("127.0.0.1", port), timeout=observe + 5)
    t0 = time.monotonic()
    try:
        head = ("POST %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                "Content-Type: application/octet-stream\r\n"
                "Content-Length: %d\r\n" % (path, port, body_length))
        if expect:
            head += "Expect: %s\r\n" % expect
        head += "\r\n"
        sock.sendall(head.encode())
        for i, chunk in enumerate(chunks):
            try:
                sock.sendall(chunk)
                out["sent"] += len(chunk)
            except OSError as exc:
                out["send_error"] = repr(exc)
            if i < len(chunks) - 1 and pause:
                time.sleep(pause)
        if settle:
            time.sleep(settle)
        if not defer_shutdown:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        status, headers, body = _read_simple_response(sock, timeout=observe)
        out["status"], out["headers"], out["body"] = status, headers, body
        out["t_resp"] = time.monotonic() - t0
    except OSError as exc:
        out["error"] = repr(exc)
        out["t_resp"] = time.monotonic() - t0
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return out


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _get(port, path, timeout=5.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _wait_healthy(port, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            status, _body = _get(port, "/healthz", timeout=1.0)
            if status == 200:
                return True
        except OSError:
            time.sleep(0.1)
    return False


MIC_TAG = ('<script src="/mic/mic.js" defer '
           'data-asr="/asr/v1/audio/transcriptions" '
           'data-max-seconds="60"></script>\n')


class TestUploadPauses(ProxyTestBase):
    """R107: uploads with pauses over the 2 s check cap must complete."""

    def test_upload_with_pause_over_check_cap_completes(self):
        port = self.start()
        chunks = [b"A" * 2000, b"B" * 2000]
        out = _drip_post(port, chunks, pause=3.0, observe=8.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 200)
        rec = self.mock.received[0]
        self.assertTrue(rec["body_fully_read"])
        self.assertEqual(rec["body"], chunks[0] + chunks[1])

    def test_upload_with_repeated_timeouts_completes(self):
        port = self.start()
        chunks = [b"A" * 2000, b"B" * 2000, b"C" * 2000]
        out = _drip_post(port, chunks, pause=2.5, observe=10.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 200)
        rec = self.mock.received[0]
        self.assertTrue(rec["body_fully_read"])
        self.assertEqual(len(rec["body"]), 6000)

    def test_early_rejection_during_upload_pause(self):
        mock = MockUpstream(mode="error_after_body", status=401,
                            error_after_bytes=2000)
        port = self.start(mock=mock)
        # the client sends one chunk and then pauses; the gateway rejects
        # after the first chunk, so the 401 must arrive without any full
        # upload and the mock must never see the rest of the body
        out = _drip_post(port, [b"A" * 2000], settle=3.0,
                         defer_shutdown=True, observe=6.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 401)
        rec = mock.received[0]
        self.assertFalse(rec["body_fully_read"])


class TestDeadlineStrictness(ProxyTestBase):
    """R108: the total upload deadline is enforced strictly."""

    def setUp(self):
        super().setUp()
        self._saved_upload_timeout = ss.UPLOAD_TIMEOUT

    def tearDown(self):
        ss.UPLOAD_TIMEOUT = self._saved_upload_timeout
        super().tearDown()

    def test_incomplete_upload_aborts_with_504_at_deadline(self):
        ss.UPLOAD_TIMEOUT = 3.0
        port = self.start()
        # 2000 bytes declared, only 1000 sent: the deadline must fire while
        # the client waits, answered with a controlled 504
        out = _drip_post(port, [b"A" * 1000], declare=2000,
                         defer_shutdown=True, observe=6.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 504)
        self.assertGreater(out["t_resp"], 1.5)
        self.assertLess(out["t_resp"], 5.0)
        rec = self.mock.received[0]
        self.assertFalse(rec["body_fully_read"])

    def test_followup_request_succeeds_after_deadline_abort(self):
        ss.UPLOAD_TIMEOUT = 3.0
        port = self.start()
        out = _drip_post(port, [b"A" * 1000], declare=2000,
                         defer_shutdown=True, observe=6.0)
        self.assertEqual(out["status"], 504)
        conn = self.http_conn(port)
        payload = b'{"ping": true}'
        conn.request("POST", "/llm/v1/chat/completions", body=payload,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertIn(b"ping", body)

    def test_stalled_gateway_aborts_at_deadline(self):
        ss.UPLOAD_TIMEOUT = 4.0
        mock = MockUpstream(mode="stall")
        port = self.start(mock=mock)
        out = _drip_post(port, [bytes(65536)], observe=9.0)
        # controlled abort: no success, the deadline was enforced (not an
        # instant failure) and the mock never got the full body
        self.assertNotEqual(out["status"], 200)
        self.assertGreaterEqual(out["t_resp"], 3.0)
        rec = mock.received[0]
        self.assertFalse(rec["body_fully_read"])


class TestExpectAndInterim(ProxyTestBase):
    """R109: Expect is not forwarded; interim 1xx never aborts an upload."""

    def test_expect_header_not_forwarded(self):
        port = self.start()
        out = _drip_post(port, [b"X" * 500], expect="100-continue",
                         observe=6.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 200)
        headers = self.mock.received[0]["headers"]
        self.assertNotIn("expect", headers,
                         "Expect must not be negotiated with the gateway")
        self.assertTrue(self.mock.received[0]["body_fully_read"])

    def test_interim_100_during_paused_upload_completes(self):
        mock = MockUpstream(mode="interim_then_ok")
        port = self.start(mock=mock)
        chunks = [b"A" * 2000, b"B" * 2000]
        out = _drip_post(port, chunks, pause=3.0, observe=9.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 200)
        rec = mock.received[0]
        self.assertTrue(rec.get("sent_interim"), "mock did not send the 100")
        self.assertTrue(rec["body_fully_read"])
        self.assertEqual(rec["body"], chunks[0] + chunks[1])


class TestAsrRoutingDecoupling(ProxyTestBase):
    """R100: /asr/* forwards independently of the mic wiring."""

    def test_asr_proxied_without_mic_wiring(self):
        port = self.start(mic=False)
        out = _drip_post(port, [b"audio-bytes"],
                         path="/asr/v1/audio/transcriptions", observe=6.0)
        self.assertIsNone(out["error"], "upload failed: %s" % out["error"])
        self.assertEqual(out["status"], 200)
        self.assertTrue(self.mock.received[0]["body_fully_read"])
        self.assertTrue(self.mock.received[0]["head"]
                        .startswith(b"POST /asr/v1/audio/transcriptions"))

    def test_asr_oversize_rejected_without_mic_wiring(self):
        port = self.start(mic=False)
        out = _drip_post(port, [], path="/asr/v1/audio/transcriptions",
                         declare=17 * 1024 * 1024, observe=6.0)
        self.assertIsNone(out["error"], "request failed: %s" % out["error"])
        self.assertEqual(out["status"], 413)

    def test_mic_assets_gated_without_mic_wiring(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = self.start(mic=False)
            self.server.hyoai_dir = tmp
            status, _body = _get(port, "/mic/mic.js")
            self.assertEqual(status, 404)


class TestMicWiring(ProxyTestBase):
    """R97: mic tag injection, asset serving and the main() mic.js gate."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.hyoai = os.path.join(self._tmp.name, "hyoai")
        os.makedirs(self.hyoai)
        with open(os.path.join(self.hyoai, "index.html"), "w",
                  encoding="utf-8") as handle:
            handle.write("<!DOCTYPE html><html><head>"
                         "<title>AI-Buddy Test</title></head>"
                         "<body><p>content</p></body></html>\n")
        self.config = os.path.join(self._tmp.name, "config.json")
        with open(self.config, "w", encoding="utf-8") as handle:
            json.dump({"appName": "AIBuddy"}, handle)

    def tearDown(self):
        self._tmp.cleanup()
        super().tearDown()

    def _wire(self, port, mic):
        self.server.hyoai_dir = self.hyoai
        self.server.config_path = self.config
        self.server.mic = mic
        return port

    def test_mic_tag_injected_exactly_once(self):
        port = self._wire(self.start(mic=False),
                          {"dir": self.hyoai, "tag": MIC_TAG})
        status, body = _get(port, "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertEqual(text.count("/mic/mic.js"), 1,
                         "the mic tag must appear exactly once")
        self.assertIn('data-asr="/asr/v1/audio/transcriptions"', text)
        self.assertIn("<title>AI-Buddy Test</title>", text)

    def test_no_mic_tag_without_wiring(self):
        port = self._wire(self.start(mic=False), None)
        status, body = _get(port, "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertNotIn("/mic/mic.js", text)
        self.assertIn("<title>AI-Buddy Test</title>", text)

    def test_normal_webui_delivery_unchanged(self):
        port = self._wire(self.start(mic=False), None)
        conn = self.http_conn(port)
        conn.request("GET", "/")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", resp.getheader("Content-Type") or "")
        resp.read()
        conn.request("GET", "/config.json")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.read().decode("utf-8"))
        conn.close()
        self.assertEqual(payload.get("appName"), "AIBuddy")

    def test_main_mic_gate_and_asset_serving(self):
        mic_with = os.path.join(self._tmp.name, "mic_with")
        mic_without = os.path.join(self._tmp.name, "mic_without")
        os.makedirs(mic_with)
        os.makedirs(mic_without)
        with open(os.path.join(mic_with, "mic.js"), "w",
                  encoding="utf-8") as handle:
            handle.write("// test mic.js marker\n")
        with open(os.path.join(mic_with, "strings.de.json"), "w",
                  encoding="utf-8") as handle:
            handle.write('{"demo": "value"}')
        keys = os.path.join(self._tmp.name, "keys.json")
        with open(keys, "w", encoding="utf-8") as handle:
            json.dump({"keys": [{"value": "test-key"}]}, handle)
        status_dir = os.path.join(self._tmp.name, "status")
        os.makedirs(status_dir)
        procs = []

        def run(mic_dir):
            port = _free_port()
            proc = subprocess.Popen(
                [sys.executable, MODULE_PATH, "--host", "127.0.0.1",
                 "--port", str(port), "--llm-upstream", "",
                 "--hyoai-dir", self.hyoai,
                 "--config-file", os.path.join(self._tmp.name, "absent.json"),
                 "--mic-dir", mic_dir, "--mic-max-seconds", "45",
                 "--keys-file", keys, "--status-dir", status_dir],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(proc)
            self.assertTrue(_wait_healthy(port), "server did not start")
            return port, proc

        try:
            # run 1: mic.js present -> tag injected, assets served, bad
            # paths rejected
            port, proc = run(mic_with)
            status, body = _get(port, "/")
            self.assertEqual(status, 200)
            text = body.decode("utf-8")
            self.assertEqual(text.count("/mic/mic.js"), 1)
            self.assertIn('data-asr="/asr/v1/audio/transcriptions"', text)
            self.assertIn('data-max-seconds="45"', text)
            status, body = _get(port, "/mic/mic.js")
            self.assertEqual(status, 200)
            self.assertIn(b"test mic.js marker", body)
            self.assertEqual(_get(port, "/mic/strings.de.json")[0], 200)
            self.assertEqual(_get(port, "/mic/evil.js")[0], 404)
            self.assertEqual(_get(port, "/mic/strings.de.xml")[0], 404)
            self.assertEqual(_get(port, "/mic/../keys.json")[0], 404)
            proc.terminate()
            proc.wait(timeout=5)

            # run 2: no mic.js -> no injection, assets not served
            port2, proc2 = run(mic_without)
            status, body = _get(port2, "/")
            self.assertEqual(status, 200)
            self.assertNotIn("/mic/mic.js", body.decode("utf-8"))
            self.assertEqual(_get(port2, "/mic/mic.js")[0], 404)
            proc2.terminate()
            proc2.wait(timeout=5)
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


class R110LoggingTests(ProxyTestBase):
    """Request-logging rework (R110): ids, UTC-ms timestamps, completion
    lines including streaming aborts, and the rotating log sink."""

    STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

    class CapturingSink:
        def __init__(self):
            self.lines = []

        def write(self, line):
            self.lines.append(line)

    def setUp(self):
        super().setUp()
        self._prev_sink = ss.LOG_SINK
        self.sink = self.CapturingSink()
        ss.LOG_SINK = self.sink

    def tearDown(self):
        ss.LOG_SINK = self._prev_sink
        super().tearDown()

    def test_utc_ms_stamp_format(self):
        self.assertRegex(ss.utc_ms_stamp(), self.STAMP_RE)

    def test_bevernet_id_validation(self):
        self.assertEqual(ss.clean_bevernet_id("abc-123_X.Y"), "abc-123_X.Y")
        self.assertEqual(ss.clean_bevernet_id("a" * 64), "a" * 64)
        self.assertEqual(ss.clean_bevernet_id("a" * 65), "")
        self.assertEqual(ss.clean_bevernet_id("ab c"), "")
        self.assertEqual(ss.clean_bevernet_id(""), "")
        self.assertEqual(ss.clean_bevernet_id(None), "")

    def test_format_request_line_fields(self):
        line = ss.format_request_line("2026-12-23T00:00:00.000Z", "POST",
                                      "/llm/v1/chat/completions", 200, 1.5,
                                      "ab12", "bev1", False)
        self.assertEqual(
            line,
            "2026-12-23T00:00:00.000Z POST /llm/v1/chat/completions "
            "200 dur=1.500s id=ab12 bev=bev1")
        aborted = ss.format_request_line("2026-12-23T00:00:00.000Z", "GET",
                                         "/", 200, 0.5, "ab12", "", True)
        self.assertTrue(aborted.endswith(" ab=1"))

    def test_log_sink_rotates_without_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "server.log")
            sink = ss.LogSink(path, max_bytes=120, backups=2)
            for index in range(30):
                sink.write("line-%03d" % index)
            self.assertTrue(os.path.exists(path + ".1"))
            self.assertTrue(os.path.exists(path + ".2"))
            self.assertLessEqual(os.path.getsize(path), 120)
            sink.write("after-rotation")
            with open(path, encoding="utf-8") as handle:
                self.assertIn("after-rotation", handle.read())
            sink.close()

    def test_ids_forwarded_and_completion_logged(self):
        port = self.start(MockUpstream(mode="echo"))
        payload = json.dumps({"model": "m", "messages": []}).encode()
        conn = self.http_conn(port)
        conn.request("POST", "/llm/v1/chat/completions?x=1", body=payload,
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1",
                              "X-BeaverNet-Request-Id": "bev-42"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        # the completion line is written when the handler finishes, which can
        # lag the client's read by a scheduling slice
        deadline = time.monotonic() + 3.0
        while not any(" /llm/v1/chat/completions " in l
                       for l in self.sink.lines) \
                and time.monotonic() < deadline:
            time.sleep(0.02)
        headers = self.mock.received[0]["headers"]
        rid = headers.get("x-ai-buddy-request-id")
        self.assertRegex(rid or "", r"^[0-9a-f]{32}$")
        self.assertEqual(headers.get("x-beavernet-request-id"), "bev-42")
        line = [l for l in self.sink.lines
                if " /llm/v1/chat/completions " in l][-1]
        self.assertRegex(line, r" id=" + rid)
        self.assertIn("bev=bev-42", line)
        self.assertIn(" 200 dur=", line)
        self.assertNotIn("x=1", line)  # the query string stays out of the log

    def test_streaming_abort_still_logged(self):
        port = self.start(MockUpstream(mode="sse", sse_delay=0.05,
                                       sse_events=["data: e%d" % i
                                                   for i in range(40)]))
        sock = self.raw_conn(port)
        payload = json.dumps({"model": "m", "stream": True,
                              "messages": []}).encode()
        sock.sendall(b"POST /llm/v1/chat/completions HTTP/1.1\r\n"
                     b"Host: h\r\nContent-Type: application/json\r\n"
                     b"Content-Length: %d\r\n\r\n" % len(payload) + payload)
        sock.settimeout(2)
        got = b""
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            got += chunk
        sock.close()
        deadline = time.monotonic() + 3.0
        while not any("ab=1" in l for l in self.sink.lines) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
        lines = [l for l in self.sink.lines if "ab=1" in l]
        self.assertTrue(lines)
        self.assertIn(" 200 dur=", lines[0])

    def test_real_ip_forwarded_from_edge(self):
        port = self.start(MockUpstream(mode="echo"))
        conn = self.http_conn(port)
        conn.request("GET", "/llm/v1/models",
                     headers={"Authorization": "Bearer k1"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.mock.received[0]["headers"].get("x-real-ip"),
                         "127.0.0.1")

    def test_real_ip_prefers_valid_forwarded_for(self):
        port = self.start(MockUpstream(mode="echo"))
        conn = self.http_conn(port)
        conn.request("GET", "/llm/v1/models",
                     headers={"Authorization": "Bearer k1",
                              "X-Forwarded-For": "203.0.113.7, 198.51.100.1"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.mock.received[0]["headers"].get("x-real-ip"),
                         "203.0.113.7")

    def test_real_ip_falls_back_on_invalid_forwarded_for(self):
        port = self.start(MockUpstream(mode="echo"))
        conn = self.http_conn(port)
        conn.request("GET", "/llm/v1/models",
                     headers={"Authorization": "Bearer k1",
                              "X-Forwarded-For": "not-an-ip"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.mock.received[0]["headers"].get("x-real-ip"),
                         "127.0.0.1")

    def test_images_path_forwarded_to_gateway(self):
        port = self.start(MockUpstream(mode="echo"))
        conn = self.http_conn(port)
        conn.request("POST", "/images/v1/images/generations",
                     body=b'{"prompt":"x"}',
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer k1"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(body)["echo"], b'{"prompt":"x"}'.decode())
        # the completion line is written when the handler finishes, which can
        # lag the client's read by a scheduling slice
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if any(" /images/v1/images/generations " in l for l in self.sink.lines):
                break
            time.sleep(0.05)
        self.assertTrue(any(" /images/v1/images/generations " in l
                            for l in self.sink.lines))

    def test_shed_connection_logged(self):
        port = self.start(MockUpstream(mode="echo"))
        previous = ss.StagingServer.max_connections
        ss.StagingServer.max_connections = 0
        try:
            conn = self.http_conn(port)
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 503)
        finally:
            ss.StagingServer.max_connections = previous
        self.assertTrue(any(" 503 dur=" in l for l in self.sink.lines))


class R112ImageTests(ProxyTestBase):
    """IMG-02: the /img/store gate and the public /img/<id>.png serving."""

    PNG = b"\x89PNG\r\n\x1a\n" + b"payload" * 8

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.images_dir = os.path.join(self.tmp.name, "images")
        os.makedirs(self.images_dir)
        self.key_file = os.path.join(self.tmp.name, "keys.json")
        with open(self.key_file, "w", encoding="utf-8") as fh:
            json.dump({"keys": [{"value": "testkey"}]}, fh)
        self._prev_store = ss.Handler.store
        ss.Handler.store = ss.KeyStore(self.key_file)
        self._prev_sink = ss.LOG_SINK
        self.sink = R110LoggingTests.CapturingSink()
        ss.LOG_SINK = self.sink

    def tearDown(self):
        ss.Handler.store = self._prev_store
        ss.LOG_SINK = self._prev_sink
        self.tmp.cleanup()
        super().tearDown()

    def start_with_images(self):
        port = self.start(MockUpstream(mode="echo"))
        self.server.images_dir = self.images_dir
        return port

    def store(self, port, data, key="testkey", body=None):
        conn = self.http_conn(port)
        payload = body if body is not None else json.dumps({"data": data}).encode()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer %s" % key
        conn.request("POST", "/img/store", body=payload, headers=headers)
        resp = conn.getresponse()
        out = (resp.status, resp.getheader("Content-Type"), resp.read())
        conn.close()
        return out

    def test_store_requires_a_key(self):
        port = self.start_with_images()
        status, _, body = self.store(port, base64.b64encode(self.PNG).decode(), key=None)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_api_key")

    def test_store_and_public_serve_roundtrip(self):
        port = self.start_with_images()
        status, _, body = self.store(port, base64.b64encode(self.PNG).decode())
        self.assertEqual(status, 200)
        url = json.loads(body)["url"]
        self.assertRegex(url, r"^/img/[0-9a-f]{32}\.png$")
        conn = self.http_conn(port)
        conn.request("GET", url)
        resp = conn.getresponse()
        served = resp.read()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "image/png")
        self.assertEqual(served, self.PNG)
        conn.close()
        self.assertTrue(any(" /img/store 200 " in l for l in self.sink.lines))

    def test_store_accepts_a_data_url(self):
        port = self.start_with_images()
        data_url = "data:image/png;base64," + base64.b64encode(self.PNG).decode()
        status, _, body = self.store(port, data_url)
        self.assertEqual(status, 200)

    def test_store_rejects_non_png_and_bad_base64(self):
        port = self.start_with_images()
        status, _, _ = self.store(port, base64.b64encode(b"not a png").decode())
        self.assertEqual(status, 400)
        status, _, _ = self.store(port, "!!!not-base64!!!")
        self.assertEqual(status, 400)

    def test_store_rejects_oversized_body(self):
        port = self.start_with_images()
        previous = ss.IMG_MAX_BODY
        ss.IMG_MAX_BODY = 16
        try:
            status, _, _ = self.store(port, base64.b64encode(self.PNG).decode())
        finally:
            ss.IMG_MAX_BODY = previous
        self.assertEqual(status, 413)

    def test_store_without_a_configured_directory_fails_closed(self):
        port = self.start(MockUpstream(mode="echo"))
        self.server.images_dir = None
        status, _, _ = self.store(port, base64.b64encode(self.PNG).decode())
        self.assertEqual(status, 503)

    def test_retention_drops_the_oldest_images(self):
        port = self.start_with_images()
        previous = ss.IMG_MAX_FILES
        ss.IMG_MAX_FILES = 2
        try:
            urls = []
            for index in range(3):
                status, _, body = self.store(
                    port, base64.b64encode(self.PNG + bytes([index])).decode())
                self.assertEqual(status, 200)
                urls.append(json.loads(body)["url"])
                os.utime(os.path.join(self.images_dir,
                                      urls[-1].rsplit("/", 1)[1]),
                         (1000 + index, 1000 + index))
            stored = sorted(os.listdir(self.images_dir))
            self.assertEqual(len(stored), 2)
            self.assertNotIn(urls[0].rsplit("/", 1)[1], stored)
        finally:
            ss.IMG_MAX_FILES = previous

    def test_serve_rejects_foreign_and_unknown_ids(self):
        port = self.start_with_images()
        status, _, body = self.store(port, base64.b64encode(self.PNG).decode())
        self.assertEqual(status, 200)
        url = json.loads(body)["url"]
        for bad in ("/img/not-an-id.png", "/img/../../etc/passwd",
                    "/img/%s.png" % ("a" * 32)):
            conn = self.http_conn(port)
            conn.request("GET", bad)
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 404, bad)
            conn.close()
        conn = self.http_conn(port)
        conn.request("HEAD", url)
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.read(), b"")
        conn.close()

    def test_store_accepts_a_client_supplied_id(self):
        port = self.start_with_images()
        img_id = "0123456789abcdef0123456789abcdef"
        status, _, body = self.store(
            port,
            base64.b64encode(self.PNG).decode(),
            body=json.dumps(
                {"data": base64.b64encode(self.PNG).decode(), "id": img_id}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["url"], "/img/%s.png" % img_id)
        conn = self.http_conn(port)
        conn.request("GET", "/img/%s.png" % img_id)
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.read(), self.PNG)
        conn.close()


if __name__ == "__main__":
    unittest.main()