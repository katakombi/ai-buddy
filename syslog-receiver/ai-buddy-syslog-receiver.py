#!/usr/bin/env python3
"""UDP syslog receiver for the gateway logs on gpu25 (task 0.1.0-LOG, R110).

The OpenWrt router forwards its logd output over UDP to the WireGuard
backend address; this receiver persists ONLY the AI-Buddy gateway log
lines (tag `ai-buddy-gateway`, both gateway instances) and only from the
allowed sender addresses, appending them to a rotating log file. It binds
to the backend address only, is never exposed publicly, uses the standard
library only, and never blocks request handling: the router side is
fire-and-forget UDP, so losing datagrams while the receiver is down or
the router reboots is acceptable by design.

Environment overrides (used by the tests and by the deployment):
  AIBUDDY_SYSLOG_HOST       bind address (default 10.78.0.10)
  AIBUDDY_SYSLOG_PORT       bind port (default 5514)
  AIBUDDY_SYSLOG_LOG        log file path
  AIBUDDY_SYSLOG_MAX_BYTES  rotate above this size in bytes
  AIBUDDY_SYSLOG_BACKUPS    number of rotated archives to keep
  AIBUDDY_SYSLOG_ALLOW_IPS  comma-separated sender allowlist (default
                            10.78.0.1 (Flint 2) and 127.0.0.1 (self tests))
"""

import json
import os
import re
import socket
import sys

LISTEN_HOST = os.environ.get("AIBUDDY_SYSLOG_HOST", "10.78.0.10")
LISTEN_PORT = int(os.environ.get("AIBUDDY_SYSLOG_PORT", "5514"))
LOG_PATH = os.environ.get(
    "AIBUDDY_SYSLOG_LOG",
    os.path.expanduser("~/logs/ai-buddy-gateway-syslog.log"))
MAX_BYTES = int(os.environ.get("AIBUDDY_SYSLOG_MAX_BYTES", 8 * 1024 * 1024))
BACKUPS = int(os.environ.get("AIBUDDY_SYSLOG_BACKUPS", "3"))
ALLOW_IPS = frozenset(
    ip.strip() for ip in os.environ.get(
        "AIBUDDY_SYSLOG_ALLOW_IPS", "10.78.0.1,127.0.0.1").split(",")
    if ip.strip())
TAG_PREFIX = "ai-buddy-gateway"

# Syslog tag of a datagram: the token in front of an optional [pid] and the
# colon. Matches the OpenWrt logread form ("... ai-buddy-gateway[15626]: ...")
# and the RFC 3164 remote form ("<13>... host ai-buddy-gateway[15626]: ...").
_TAG_RE = re.compile(r"([A-Za-z0-9_.-]+)(?:\[\d+\])?: ")


def is_gateway_line(line):
    """True only for AI-Buddy gateway log lines.

    The syslog tag decides; lines without a parseable tag fall back to a
    JSON check so gateway lines survive a format change of the router
    forwarding, while plain router logs (kernel, cron, netifd, ...) stay
    out of the persisted archive.
    """
    match = _TAG_RE.search(line)
    if match:
        return match.group(1).startswith(TAG_PREFIX)
    start = line.find("{")
    if start < 0:
        return False
    try:
        record = json.loads(line[start:])
    except ValueError:
        return False
    return isinstance(record, dict) and "level" in record and "msg" in record


class RotatingFile:
    """Append-only file with size-based rotation and reliable reopen.

    The writer rotates itself, so no external truncation can freeze a
    running writer into an unlinked inode; older archives shift to higher
    indices and are dropped beyond the configured backup count.
    """

    def __init__(self, path, max_bytes, backups):
        self.path = path
        self.max_bytes = max(1, max_bytes)
        self.backups = max(1, backups)
        self._fh = open(path, "a", encoding="utf-8")

    def write(self, text):
        self._fh.write(text + "\n")
        self._fh.flush()
        try:
            if os.fstat(self._fh.fileno()).st_size > self.max_bytes:
                self._rotate()
        except OSError:
            pass

    def _rotate(self):
        self._fh.close()
        for index in range(self.backups - 1, 0, -1):
            older = "%s.%d" % (self.path, index)
            if os.path.exists(older):
                os.replace(older, "%s.%d" % (self.path, index + 1))
        os.replace(self.path, "%s.1" % self.path)
        self._fh = open(self.path, "a", encoding="utf-8")

    def close(self):
        try:
            self._fh.close()
        except OSError:
            pass


def handle_datagram(line, peer_ip, out, allow_ips=ALLOW_IPS):
    """Filter one datagram and persist it when it is a gateway log.

    Returns True when the line was written. Datagrams from senders outside
    the allowlist and lines that are not AI-Buddy gateway logs are dropped
    before touching the file.
    """
    if peer_ip not in allow_ips:
        return False
    if not is_gateway_line(line):
        return False
    out.write(line)
    return True


def main():
    directory = os.path.dirname(LOG_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((LISTEN_HOST, LISTEN_PORT))
    out = RotatingFile(LOG_PATH, MAX_BYTES, BACKUPS)
    sys.stderr.write("syslog receiver listening on %s:%d, log %s, "
                     "allow %s\n" % (LISTEN_HOST, LISTEN_PORT, LOG_PATH,
                                     ",".join(sorted(ALLOW_IPS))))
    sys.stderr.flush()
    while True:
        try:
            data, addr = sock.recvfrom(65535)
        except OSError:
            continue
        handle_datagram(data.decode("utf-8", "replace").rstrip("\r\n"),
                        addr[0], out)


if __name__ == "__main__":
    main()