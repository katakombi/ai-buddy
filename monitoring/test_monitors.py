#!/usr/bin/env python3
"""Monitoring regression tests for the R54/R55 corrections (task 15d.4).

Covers:
  R55  origin-safe redirect handling in BOTH monitors (unit level: foreign
       host, different port, HTTPS-to-HTTP downgrade, explicit-vs-implicit
       default port, unparseable target; integration level with local mock
       endpoints: same-origin redirect keeps the credential, cross-port
       redirect strips it)
  R54  staging WebUI check against a local mock endpoint: the WebUI is served
       publicly (no Basic auth, comparable to production), so the unauthenticated
       check expects 200 + the AI-Buddy <title> marker (body_error without the
       marker, http_status failure on a non-200 status), plus the guarantee that
       the staging key never reaches log or state files

All mock endpoints are local and isolated; no production or staging service
is contacted. Run with:  python3 -m unittest discover -s monitoring -v
"""

import importlib.util
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


staging = _load_module("staging_monitor_under_test", "staging-monitor.py")
prod = _load_module("prod_monitor_under_test", "prod-monitor.py")

AI_BUDDY_MARKER_BODY = (b"<html><head><title>AI-Buddy</title></head>"
                     b"<body>webui</body></html>")

# Parakeet-style health payload as returned by its pre-existing GET /health,
# which the gateway's strip_prefix /asr route forwards to (R99).
ASR_HEALTH_BODY = json.dumps(
    {
        "status": "healthy",
        "ready": True,
        "models": ["parakeet-primeline-de"],
        "loaded": ["parakeet-primeline-de"],
        "default_model": "parakeet-primeline-de",
    }
).encode()

MODELS_BODY = json.dumps({"data": [{"id": "gemma4"}]}).encode()


class _MockHandler(BaseHTTPRequestHandler):
    """Configurable local mock endpoint.

    Class attributes (set per server subclass):
      redirect_location  absolute URL the /red path redirects to
      webui_body          body served for the / WebUI path (public, no auth)
      webui_status         status served for the / WebUI path
    Every request records its Authorization header in server.seen_auth.
    """

    redirect_location = None
    webui_body = AI_BUDDY_MARKER_BODY
    webui_status = 200
    asr_health_body = ASR_HEALTH_BODY
    asr_health_status = 200

    def log_message(self, fmt, *args):
        pass  # keep test output clean

    def _record(self):
        self.server.seen_auth.append(self.headers.get("Authorization"))

    def do_GET(self):
        self._record()
        if self.path == "/red":
            self.send_response(302)
            self.send_header("Location", getattr(self.server, "redirect_location", None))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/target":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            body = b"target-ok"
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/":
            # The staging WebUI is served publicly (no Basic auth gate).
            self.send_response(self.webui_status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(self.webui_body)))
            self.end_headers()
            self.wfile.write(self.webui_body)
            return
        if self.path == "/asr/health":
            # Stands in for Parakeet's pre-existing GET /health reached
            # through the gateway's strip_prefix /asr route (R99).
            self.send_response(self.asr_health_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(self.asr_health_body)))
            self.end_headers()
            self.wfile.write(self.asr_health_body)
            return
        if self.path == "/llm/v1/models":
            # Stands in for the gateway's authenticated /llm route: with a
            # Bearer header the model list is served, without one the gate
            # must answer 401 (models_unauth_status overrides for failure
            # tests).
            if self.headers.get("Authorization"):
                status, body = 200, MODELS_BODY
            else:
                status, body = getattr(self, "models_unauth_status", 401), MODELS_BODY
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _start_mock(**attrs):
    handler = type("Mock", (_MockHandler,), dict(attrs))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.seen_auth = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


class _MonitorTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="monitor-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write_config(self, module, **overrides):
        path = os.path.join(self.tmp, "config.json")
        cfg = {"target_base": "https://example.invalid"}
        cfg.update(overrides)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        return path

    def read_outputs(self, log_dir):
        blob = b""
        for name in ("monitor.log", "events.jsonl", "state.json"):
            try:
                with open(os.path.join(log_dir, name), "rb") as fh:
                    blob += fh.read()
            except OSError:
                pass
        return blob


class RedirectOriginUnitTests(unittest.TestCase):
    """R55: origin comparison and credential stripping at handler level."""

    def _redirect(self, module, source_url, newurl, authorization="Bearer test-key"):
        handler = module._CredentialSafeRedirectHandler()
        req = urllib.request.Request(source_url, headers={"Authorization": authorization})
        return handler.redirect_request(req, None, 302, "Found", {}, newurl)

    def test_same_origin_https_default_port_explicit(self):
        # https://host/x -> https://host:443/y is the SAME origin (the old
        # netloc comparison wrongly treated "host" != "host:443")
        for module in (staging, prod):
            newreq = self._redirect(module, "https://host/x", "https://host:443/y")
            self.assertEqual(newreq.get_header("Authorization"), "Bearer test-key")

    def test_foreign_host_strips_credential(self):
        for module in (staging, prod):
            newreq = self._redirect(module, "https://host/x", "https://other.example/y")
            self.assertIsNone(newreq.get_header("Authorization"))

    def test_different_port_strips_credential(self):
        for module in (staging, prod):
            newreq = self._redirect(module, "https://host/x", "https://host:8443/y")
            self.assertIsNone(newreq.get_header("Authorization"))

    def test_https_to_http_downgrade_strips_credential(self):
        # R55 core case: same host, netloc identical, but scheme downgraded
        for module in (staging, prod):
            newreq = self._redirect(module, "https://host/x", "http://host/y")
            self.assertIsNone(newreq.get_header("Authorization"))

    def test_http_to_https_upgrade_strips_credential(self):
        for module in (staging, prod):
            newreq = self._redirect(module, "http://host/x", "https://host/y")
            self.assertIsNone(newreq.get_header("Authorization"))

    def test_unparseable_target_strips_credential(self):
        # an unparseable redirect target fails safe: the handler declines the
        # redirect entirely (None -> the caller sees an HTTP error) instead of
        # continuing with the credential attached
        for module in (staging, prod):
            newreq = self._redirect(module, "https://host/x", "not a url at all")
            self.assertIsNone(newreq)

    def test_origin_parts_effective_port(self):
        parts = staging._origin_parts
        self.assertEqual(parts("https://host/x"), ("https", "host", 443))
        self.assertEqual(parts("https://host:443/x"), ("https", "host", 443))
        self.assertEqual(parts("http://host/x"), ("http", "host", 80))
        self.assertEqual(parts("http://host:80/x"), ("http", "host", 80))
        self.assertEqual(parts("https://HOST:8443/x"), ("https", "host", 8443))
        self.assertIsNone(parts("not a url"))
        self.assertIsNone(parts("/relative/path"))


class RedirectIntegrationTests(_MonitorTestCase):
    """R55: end-to-end through the monitor request path with mock endpoints."""

    def test_same_origin_redirect_keeps_credential(self):
        server_a, base_a = _start_mock()
        self.addCleanup(server_a.server_close)
        # /red on A redirects to /target on the SAME origin (A itself)
        server_a.redirect_location = base_a + "/target"
        monitor = staging.Monitor(self.write_config(staging, target_base=base_a),
                                  os.path.join(self.tmp, "logs-a"))
        monitor.load_config()
        self.assertEqual(monitor.cfg["target_base"], base_a)  # never the real origin
        status, body, _ = monitor._request("GET", "/red", key="test-key")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"target-ok")
        self.assertIn("Bearer test-key", [a for a in server_a.seen_auth if a])

    def test_cross_port_redirect_strips_credential(self):
        server_a, base_a = _start_mock()
        server_b, base_b = _start_mock()
        self.addCleanup(server_a.server_close)
        self.addCleanup(server_b.server_close)
        server_a.redirect_location = base_b + "/target"
        monitor = staging.Monitor(self.write_config(staging, target_base=base_a),
                                  os.path.join(self.tmp, "logs-b"))
        monitor.load_config()
        self.assertEqual(monitor.cfg["target_base"], base_a)  # never the real origin
        status, body, _ = monitor._request("GET", "/red", key="test-key")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"target-ok")
        # the foreign endpoint must never have seen the credential
        self.assertNotIn("Bearer test-key", server_b.seen_auth)
        self.assertTrue(all(a is None for a in server_b.seen_auth))

    def test_prod_monitor_uses_origin_safe_handler(self):
        # the shared R55 correction is wired into the production monitor too
        # (code prepared and tested; deployment needs separate approval)
        server_a, base_a = _start_mock()
        server_b, base_b = _start_mock()
        self.addCleanup(server_a.server_close)
        self.addCleanup(server_b.server_close)
        server_a.redirect_location = base_b + "/target"
        monitor = prod.Monitor(self.write_config(prod, target_base=base_a),
                               os.path.join(self.tmp, "logs-p"))
        monitor.load_config()
        self.assertEqual(monitor.cfg["target_base"], base_a)  # never the real origin
        status, _, _ = monitor._request("GET", "/red", key="prod-key")
        self.assertEqual(status, 200)
        self.assertNotIn("Bearer prod-key", server_b.seen_auth)


class WebuiCheckTests(_MonitorTestCase):
    """Public WebUI check against a local mock endpoint.

    The staging WebUI is served without Basic auth (comparable to the
    production WebUI), so the unauthenticated webui check expects 200 + the
    stable AI-Buddy <title> marker. No credential and no inference request.
    """

    def make_monitor(self, base):
        config = self.write_config(staging, target_base=base)
        log_dir = os.path.join(self.tmp, "logs-webui")
        monitor = staging.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        return monitor, log_dir

    def test_public_fetch_ok_with_marker(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_webui(None)
        self.assertEqual(status, "ok")
        self.assertEqual(detail.get("status_code"), 200)

    def test_missing_marker_is_body_error(self):
        server, base = _start_mock(webui_body=b"<html><head><title>Other</title></head></html>")
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_webui(None)
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "body_error")

    def test_non_200_status_fails(self):
        server, base = _start_mock(webui_status=500)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_webui(None)
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("status_code"), 500)

    def test_key_never_reaches_logs_or_state(self):
        # The staging llm key is the remaining secret; it must only ever live
        # inside a request header, never in a log or state file.
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        key_file = os.path.join(self.tmp, "staging.key")
        with open(key_file, "w", encoding="utf-8") as fh:
            fh.write("test-staging-key-77\n")
        config = self.write_config(staging, target_base=base, key_file=key_file)
        log_dir = os.path.join(self.tmp, "logs-webui")
        monitor = staging.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        key = monitor.load_key()
        status, detail = monitor.check_llm(key)
        monitor.record("llm", status, detail)
        blob = self.read_outputs(log_dir)
        self.assertNotIn(key.encode(), blob)


class AsrCheckTests(_MonitorTestCase):
    """R99 lightweight ASR chain check against a local mock endpoint.

    The mock serves /asr/health, standing in for Parakeet's pre-existing
    GET /health reached through the gateway's strip_prefix route. The check
    needs no audio transcription and no inference: one small authenticated
    GET proves edge -> backend -> wireproxy -> gateway route + service.asr
    privilege -> WireGuard backend -> loaded model.
    """

    def make_monitor(self, base):
        config = self.write_config(staging, target_base=base)
        log_dir = os.path.join(self.tmp, "logs-asr")
        monitor = staging.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        return monitor, log_dir

    def test_healthy_ready_payload_is_ok(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_asr_health("test-key")
        self.assertEqual(status, "ok")
        self.assertEqual(detail.get("status_code"), 200)
        # the staging key must actually travel as a bearer token
        self.assertIn("Bearer test-key", server.seen_auth)

    def test_not_ready_payload_is_body_error(self):
        body = json.dumps({"status": "healthy", "ready": False}).encode()
        server, base = _start_mock(asr_health_body=body)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_asr_health("test-key")
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "body_error")

    def test_non_200_status_fails(self):
        server, base = _start_mock(asr_health_status=503)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_asr_health("test-key")
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("status_code"), 503)

    def test_missing_key_is_config_error(self):
        # Without a key the check fails closed with config_error: an expected
        # 401 would NOT prove that Parakeet is available (R99).
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_asr_health(None)
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "config_error")

    def test_key_never_reaches_logs_or_state(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        key_file = os.path.join(self.tmp, "staging-asr.key")
        with open(key_file, "w", encoding="utf-8") as fh:
            fh.write("test-staging-key-88\n")
        config = self.write_config(staging, target_base=base, key_file=key_file)
        log_dir = os.path.join(self.tmp, "logs-asr")
        monitor = staging.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        key = monitor.load_key()
        status, detail = monitor.check_asr_health(key)
        monitor.record("asr_health", status, detail)
        blob = self.read_outputs(log_dir)
        self.assertNotIn(key.encode(), blob)

    def test_asr_health_registered_with_default_interval(self):
        self.assertIn("asr_health", staging.CHECK_NAMES)
        self.assertEqual(
            staging.DEFAULT_CONFIG["intervals_seconds"].get("asr_health"), 60
        )


class ProdChainCheckTests(_MonitorTestCase):
    """Release 0.1.0-FINAL section 5: the production monitor checks the
    authenticated LLM endpoint, the unauthenticated gate and the ASR health
    endpoint, plus passive log evaluation without extra requests."""

    def make_monitor(self, base, **overrides):
        config = self.write_config(prod, target_base=base, **overrides)
        log_dir = os.path.join(self.tmp, "logs-prod")
        monitor = prod.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        return monitor

    def test_llm_gate_ok_when_gateway_rejects_unauthenticated(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor = self.make_monitor(base)
        status, detail = monitor.check_llm_gate(None)
        self.assertEqual(status, "ok")
        self.assertEqual(detail.get("status_code"), 401)

    def test_llm_gate_fails_when_unauthenticated_is_accepted(self):
        server, base = _start_mock(models_unauth_status=200)
        self.addCleanup(server.server_close)
        monitor = self.make_monitor(base)
        status, detail = monitor.check_llm_gate(None)
        self.assertEqual(status, "fail")

    def test_asr_health_ok_with_key(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor = self.make_monitor(base)
        status, _ = monitor.check_asr_health("test-key")
        self.assertEqual(status, "ok")

    def test_asr_health_not_ready_is_body_error(self):
        not_ready = json.dumps({"status": "healthy", "ready": False}).encode()
        server, base = _start_mock(asr_health_body=not_ready)
        self.addCleanup(server.server_close)
        monitor = self.make_monitor(base)
        status, detail = monitor.check_asr_health("test-key")
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "body_error")

    def test_asr_health_without_key_is_config_error(self):
        server, base = _start_mock()
        self.addCleanup(server.server_close)
        monitor = self.make_monitor(base)
        status, detail = monitor.check_asr_health(None)
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "config_error")

    def test_collect_log_stats_counts_since_last_call(self):
        log_path = os.path.join(self.tmp, "server.log")
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write('127.0.0.1 - - [20/Dec/2026:10:00:00 +0100] '
                     '"GET /llm/v1/models HTTP/1.1" 200 -\n')
        monitor = self.make_monitor("https://example.invalid",
                                    server_log=log_path)
        first = monitor.collect_log_stats()
        self.assertEqual(first, {"requests": 0, "errors_4xx": 0,
                                 "errors_5xx": 0})
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write('127.0.0.1 - - [20/Dec/2026:10:01:00 +0100] '
                     '"GET / HTTP/1.1" 200 -\n')
            fh.write('127.0.0.1 - - [20/Dec/2026:10:02:00 +0100] '
                     '"GET /llm/v1/models HTTP/1.1" 401 -\n')
            fh.write('127.0.0.1 - - [20/Dec/2026:10:03:00 +0100] '
                     '"POST /llm/v1/chat/completions HTTP/1.1" 500 -\n')
        second = monitor.collect_log_stats()
        self.assertEqual(second, {"requests": 3, "errors_4xx": 1,
                                  "errors_5xx": 1})

    def test_collect_log_stats_recognises_all_formats(self):
        log_path = os.path.join(self.tmp, "server.log")
        with open(log_path, "w", encoding="utf-8"):
            pass  # the file must exist so the offset starts at its end
        monitor = self.make_monitor("https://example.invalid",
                                    server_log=log_path)
        monitor.collect_log_stats()  # start at the end of the empty file
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("2026-12-23T10:00:00.000Z GET /llm/v1/models 200 "
                     "dur=0.010s id=ab12 bev=-\n")
            fh.write("2026-12-23T10:00:01.000Z POST /llm/v1/chat/completions "
                     "401 dur=0.002s id=cd34 bev=bev-9\n")
            fh.write("2026-12-23T10:00:02.000Z POST /llm/v1/chat/completions "
                     "503 dur=0.003s id=ef56 bev=- ab=1\n")
            fh.write("10:00:03 GET /\n")
            fh.write('127.0.0.1 - - [23/Dec/2026:10:00:04 +0100] '
                     '"GET /config.json HTTP/1.1" 200 -\n')
            fh.write("not a request line\n")
        stats = monitor.collect_log_stats()
        self.assertEqual(stats, {"requests": 5, "errors_4xx": 1,
                                 "errors_5xx": 1})

    def test_new_checks_registered_with_default_intervals(self):
        for name in ("asr_health", "llm_gate"):
            self.assertIn(name, prod.CHECK_NAMES)
            self.assertEqual(
                prod.DEFAULT_CONFIG["intervals_seconds"].get(name), 60)


if __name__ == "__main__":
    unittest.main()