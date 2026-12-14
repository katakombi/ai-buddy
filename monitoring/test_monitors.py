#!/usr/bin/env python3
"""Monitoring regression tests for the R54/R55 corrections (task 15d.4).

Covers:
  R55  origin-safe redirect handling in BOTH monitors (unit level: foreign
       host, different port, HTTPS-to-HTTP downgrade, explicit-vs-implicit
       default port, unparseable target; integration level with local mock
       endpoints: same-origin redirect keeps the credential, cross-port
       redirect strips it)
  R54  authenticated WebUI check of the staging monitor against a local mock
       endpoint (200 + HyoAI marker, 401 on wrong password, config error
       without the auth file, body_error without the marker) and the guarantee
       that the password never reaches log or state files

All mock endpoints are local and isolated; no production or staging service
is contacted. Run with:  python3 -m unittest discover -s monitoring -v
"""

import base64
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

HYOAI_MARKER_BODY = (b"<html><head><title>HYOAI - Host Your Own AI</title></head>"
                     b"<body>webui</body></html>")


class _MockHandler(BaseHTTPRequestHandler):
    """Configurable local mock endpoint.

    Class attributes (set per server subclass):
      redirect_location  absolute URL the /red path redirects to
      expected_basic     expected "user:pass" string for the / WebUI path
      webui_body          body served for a correct Basic credential
      webui_status         status for a correct Basic credential
    Every request records its Authorization header in server.seen_auth.
    """

    redirect_location = None
    expected_basic = None
    webui_body = HYOAI_MARKER_BODY
    webui_status = 200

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
            auth = self.headers.get("Authorization") or ""
            if self.expected_basic is None:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="mock"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            expected = "Basic " + base64.b64encode(self.expected_basic.encode()).decode()
            if auth == expected:
                self.send_response(self.webui_status)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(self.webui_body)))
                self.end_headers()
                self.wfile.write(self.webui_body)
            else:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="mock"')
                self.send_header("Content-Length", "0")
                self.end_headers()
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


class WebuiAuthCheckTests(_MonitorTestCase):
    """R54: authenticated WebUI check against a local mock endpoint."""

    PASSWORD = "test-webui-password-42"

    def make_monitor(self, base, password=PASSWORD):
        auth_file = os.path.join(self.tmp, "webui-auth")
        if password is not None:
            with open(auth_file, "w", encoding="utf-8") as fh:
                fh.write(password + "\n")
            os.chmod(auth_file, 0o600)
        config = self.write_config(staging, target_base=base,
                                   webui_auth_file=auth_file if password else
                                   os.path.join(self.tmp, "missing-webui-auth"))
        log_dir = os.path.join(self.tmp, "logs-webui")
        monitor = staging.Monitor(config, log_dir)
        monitor.load_config()
        monitor.load_state()
        return monitor, log_dir

    def test_authenticated_fetch_ok_with_marker(self):
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_webui_auth(monitor.load_webui_auth())
        self.assertEqual(status, "ok")
        self.assertEqual(detail.get("status_code"), 200)

    def test_wrong_password_fails(self):
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base, password="wrong-password")
        status, detail = monitor.check_webui_auth(monitor.load_webui_auth())
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("status_code"), 401)

    def test_missing_auth_file_is_config_error(self):
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base, password=None)
        status, detail = monitor.check_webui_auth(monitor.load_webui_auth())
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "config_error")

    def test_missing_marker_is_body_error(self):
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD,
                                   webui_body=b"<html><head><title>Other</title></head></html>")
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, detail = monitor.check_webui_auth(monitor.load_webui_auth())
        self.assertEqual(status, "fail")
        self.assertEqual(detail.get("reason"), "body_error")

    def test_unauthenticated_check_still_expects_401(self):
        # R54 keeps the existing unauthenticated protection check
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD)
        self.addCleanup(server.server_close)
        monitor, _ = self.make_monitor(base)
        status, _ = monitor.check_webui(None)
        self.assertEqual(status, "ok")

    def test_password_never_reaches_logs_or_state(self):
        server, base = _start_mock(expected_basic="monitor:" + self.PASSWORD)
        self.addCleanup(server.server_close)
        monitor, log_dir = self.make_monitor(base)
        monitor.check_webui_auth(monitor.load_webui_auth())
        monitor.record("webui_auth", "ok", {"status_code": 200})
        blob = self.read_outputs(log_dir)
        self.assertNotIn(self.PASSWORD.encode(), blob)
        self.assertNotIn(base64.b64encode(("monitor:" + self.PASSWORD).encode()).decode().encode(), blob)


if __name__ == "__main__":
    unittest.main()