#!/usr/bin/env python3
"""Offline tests for the AI-Buddy gateway syslog receiver (R110)."""

import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "receiver", os.path.join(HERE, "ai-buddy-syslog-receiver.py"))
receiver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receiver)

GATEWAY_LOCAL = ('Wed Dec 23 12:16:37 2026 daemon.err ai-buddy-gateway[15626]:'
                 ' {"time":"2026-12-23T11:16:37.566418297Z","level":"INFO",'
                 '"msg":"request","request_id":"a2d969f5","status":200}')
GATEWAY_REMOTE = ('<13>Dec 23 12:16:37 10.78.0.1 ai-buddy-gateway[15626]:'
                  ' {"time":"2026-12-23T11:16:37.566418297Z","level":"INFO",'
                  '"msg":"request","request_id":"a2d969f5","status":200}')
GATEWAY_PROD_TAG = ('Wed Dec 23 12:16:37 2026 daemon.err ai-buddy-gateway-prod'
                    '[15627]: {"level":"INFO","msg":"request"}')
KERNEL_LINE = "Wed Dec 23 12:16:37 2026 kern.err kernel: [ 1234.5] eth0 link up"
CRON_LINE = "Wed Dec 23 12:16:38 2026 cron.info cron[123]: (root) CMD (run-parts)"
NETIFD_LINE = "Wed Dec 23 12:16:39 2026 daemon.info netifd: aibuddy_backend (1): up"
UNTAGGED_JSON = '{"level":"INFO","msg":"boot","request_id":"ff"}'
UNTAGGED_PLAIN = "just a plain router line without any syslog tag"


class FilterTests(unittest.TestCase):
    def test_gateway_lines_are_recognised(self):
        for line in (GATEWAY_LOCAL, GATEWAY_REMOTE, GATEWAY_PROD_TAG,
                     UNTAGGED_JSON):
            self.assertTrue(receiver.is_gateway_line(line), line)

    def test_other_logs_are_dropped(self):
        for line in (KERNEL_LINE, CRON_LINE, NETIFD_LINE, UNTAGGED_PLAIN, ""):
            self.assertFalse(receiver.is_gateway_line(line), line)


class HandleDatagramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "syslog.log")
        self.out = receiver.RotatingFile(self.path, 1 << 20, 3)
        self.addCleanup(self.out.close)
        self.addCleanup(self.tmp.cleanup)

    def lines(self):
        with open(self.path, encoding="utf-8") as fh:
            return fh.read().splitlines()

    def test_allowed_sender_gateway_line_is_persisted(self):
        self.assertTrue(receiver.handle_datagram(
            GATEWAY_LOCAL, "10.78.0.1", self.out,
            allow_ips=frozenset({"10.78.0.1"})))
        self.assertEqual(self.lines(), [GATEWAY_LOCAL])

    def test_sender_outside_allowlist_is_dropped(self):
        self.assertFalse(receiver.handle_datagram(
            GATEWAY_LOCAL, "10.78.0.99", self.out,
            allow_ips=frozenset({"10.78.0.1"})))
        self.assertFalse(receiver.handle_datagram(
            GATEWAY_LOCAL, "10.78.0.1", self.out,
            allow_ips=frozenset({"10.78.0.2"})))
        self.assertEqual(self.lines(), [])

    def test_non_gateway_line_from_allowed_sender_is_dropped(self):
        self.assertFalse(receiver.handle_datagram(
            KERNEL_LINE, "10.78.0.1", self.out,
            allow_ips=frozenset({"10.78.0.1"})))
        self.assertEqual(self.lines(), [])

    def test_default_allowlist_contains_flint_and_loopback(self):
        self.assertIn("10.78.0.1", receiver.ALLOW_IPS)
        self.assertIn("127.0.0.1", receiver.ALLOW_IPS)

    def test_default_port_is_5514(self):
        self.assertEqual(receiver.LISTEN_PORT, 5514)


class RotatingFileTests(unittest.TestCase):
    def test_rotation_keeps_writer_usable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "syslog.log")
            out = receiver.RotatingFile(path, 40, 2)
            self.addCleanup(out.close)
            for index in range(10):
                out.write("line-%02d-padding-padding" % index)
            self.assertTrue(os.path.exists(path))
            self.assertTrue(os.path.exists(path + ".1"))
            out.write("after-rotation")
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines()[-1], "after-rotation")


if __name__ == "__main__":
    unittest.main()