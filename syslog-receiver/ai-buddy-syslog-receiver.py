#!/usr/bin/env python3
"""UDP syslog receiver for the gateway logs on gpu25 (task 0.1.0-LOG, R110).

The OpenWrt router forwards its logd output over UDP to the WireGuard
backend address; this receiver appends every datagram to a rotating log
file. It binds to the backend address only and is never exposed publicly,
uses the standard library only, and never blocks request handling: the
router side is fire-and-forget UDP, so losing datagrams while the receiver
is down or the router reboots is acceptable by design.

Environment overrides (used by the tests):
  AIBUDDY_SYSLOG_HOST       bind address (default 10.78.0.10)
  AIBUDDY_SYSLOG_PORT       bind port (default 514)
  AIBUDDY_SYSLOG_LOG        log file path
  AIBUDDY_SYSLOG_MAX_BYTES  rotate above this size in bytes
  AIBUDDY_SYSLOG_BACKUPS    number of rotated archives to keep
"""

import os
import socket
import sys

LISTEN_HOST = os.environ.get("AIBUDDY_SYSLOG_HOST", "10.78.0.10")
LISTEN_PORT = int(os.environ.get("AIBUDDY_SYSLOG_PORT", "514"))
LOG_PATH = os.environ.get(
    "AIBUDDY_SYSLOG_LOG",
    os.path.expanduser("~/logs/ai-buddy-gateway-syslog.log"))
MAX_BYTES = int(os.environ.get("AIBUDDY_SYSLOG_MAX_BYTES", 8 * 1024 * 1024))
BACKUPS = int(os.environ.get("AIBUDDY_SYSLOG_BACKUPS", "3"))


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


def main():
    directory = os.path.dirname(LOG_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((LISTEN_HOST, LISTEN_PORT))
    out = RotatingFile(LOG_PATH, MAX_BYTES, BACKUPS)
    sys.stderr.write("syslog receiver listening on %s:%d, log %s\n"
                     % (LISTEN_HOST, LISTEN_PORT, LOG_PATH))
    sys.stderr.flush()
    while True:
        try:
            data, _addr = sock.recvfrom(65535)
        except OSError:
            continue
        out.write(data.decode("utf-8", "replace").rstrip("\r\n"))


if __name__ == "__main__":
    main()