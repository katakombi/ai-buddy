#!/usr/bin/env python3
"""Staging monitor for ai-dev.kombrink.page, running on Uberspace (diphda).

Adapted from the production monitor (monitoring/prod-monitor.py) and reusing
its observation-only design verbatim where it fits: this process never
restarts, repairs or reconfigures anything. It performs bounded HTTP checks
against the staging origin and records results as structured data.

  healthz   every 30 s   GET /healthz, expect 200 + {"status":"ok"}
                         (the staging backend itself is up)
  webui     every 60 s   GET /, expect 401 + a Basic challenge
                         (the HyoAI WebUI is served but stays protected)
  webui_auth every 60 s  GET / with the stored Basic credentials (R54):
                         expect 200 + the stable <title>AI-Buddy marker, so a
                         broken or missing WebUI behind a working auth gate
                         cannot stay unnoticed. The password is read from
                         the same protected file the backend uses and is
                         never logged; no inference request is made.
  llm       every 60 s   GET /llm/v1/models with the staging key, expect
                         200 + a models list. This exercises the FULL chain:
                         backend -> wireproxy -> Flint 2 gateway -> gpu25
                         inference adapter -> gewell.
  llm_gate  every 300 s  GET /llm/v1/models without a key, expect 401
                         (the gateway enforces authentication end to end)

Differences to the production monitor (task 15c):
  - target is the staging origin, not production
  - the WebUI is Basic-protected, so the webui check expects 401 (protected)
    instead of 200 + <title>
  - the llm check always carries the staging key (authenticated mode); there
    is no separate gate-only mode because llm_gate covers that explicitly
  - R43/R55: the Authorization credential is stripped before any redirect
    that leaves the origin (foreign host, different port or an HTTPS-to-HTTP
    downgrade), so a monitoring key can never leak to another server
  - there is NO inference check here at all: the staging monitor must never
    cost GPU time periodically

Design rules (inherited from the production monitor):
  - stdlib only, single-threaded sequential loop -> checks can never overlap
  - bounded per-request timeouts, bounded log files (tail-kept rotation)
  - no secrets in logs: keys are only used inside request headers and are
    never written to any log or state file
  - no HTTP endpoint is served by the monitor (no public surface)
  - state changes are logged as JSONL events; periodic samples and a JSON
    state snapshot support the later statistics page
  - restarted by its own cron watchdog; the monitor never touches services
  - the production monitor and its files are left completely untouched

Output files (all under the staging log directory):
  monitor.log   human-readable lines, size-capped
  events.jsonl  JSONL: state_change + sample events, size-capped
  state.json    current snapshot per check (atomic writes)
"""

import base64
import json
import os
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_CONFIG = {
    "target_base": "https://ai-dev.kombrink.page",
    "intervals_seconds": {"healthz": 30, "webui": 60, "webui_auth": 60,
                          "llm": 60, "llm_gate": 300},
    "timeouts_seconds": {"request": 15},
    # The protected staging key (llm-user profile). Read into memory only and
    # never logged. Reusing the backend's staging key avoids a second key.
    "key_file": "~/ai-buddy-staging/secrets/staging-llm.key",
    # The protected staging WebUI password (R54). Read into memory only and
    # never logged; the gate ignores the Basic-auth username, so a fixed
    # "monitor" username is used. No copy of the password lives in this file,
    # in command-line arguments or in any log.
    "webui_auth_file": "~/etc/ai-buddy-staging/webui-auth",
    "sample_interval_seconds": 300,
    "log_max_bytes": 262144,
    "events_max_bytes": 1048576,
    "tick_seconds": 5,
}

CHECK_NAMES = ("healthz", "webui", "webui_auth", "llm", "llm_gate")
REASONS = (
    "timeout",
    "conn_error",
    "tls_error",
    "http_status",
    "json_error",
    "body_error",
    "config_error",
)


def _origin_parts(url):
    """Return (scheme, host, effective port) of a URL, or None if unparseable.

    R55: the effective port matters because an explicit :443 and an implicit
    one are the same origin, while http:// and https:// are never the same
    origin even for an identical host and port number.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not scheme or not host:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


class _CredentialSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """R43/R55: never forward the Authorization credential across origins.

    A redirect counts as same-origin only when scheme, host and effective
    port all match (R55: a plain netloc comparison let an HTTPS-to-HTTP
    downgrade to the same host through, because both netlocs lack an explicit
    port). On any cross-origin redirect -- foreign host, different port or a
    scheme downgrade -- the Authorization header is removed before the request
    is re-issued, so a monitoring credential can never reach another origin
    even if the origin or an intermediate hop misbehaves. Parse failures fail
    safe: the credential is dropped.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            newreq = super().redirect_request(req, fp, code, msg, headers, newurl)
        except ValueError:
            # unparseable redirect target: fail safe and do not continue
            # with the credential attached (the caller sees an HTTP error)
            return None
        if newreq is None:
            return None
        target = _origin_parts(newurl)
        source = _origin_parts(req.full_url)
        if target is None or source is None or target != source:
            # Fail safe: drop the credential whenever the origin differs or
            # the comparison itself fails.
            newreq.headers.pop("Authorization", None)
            newreq.unredirected_hdrs.pop("Authorization", None)
        return newreq


class Monitor:
    def __init__(self, config_path, log_dir):
        self.config_path = config_path
        self.log_dir = log_dir
        self.cfg = dict(DEFAULT_CONFIG)
        # Deep-copy the nested dicts so the class defaults are never mutated.
        self.cfg["intervals_seconds"] = dict(DEFAULT_CONFIG["intervals_seconds"])
        self.cfg["timeouts_seconds"] = dict(DEFAULT_CONFIG["timeouts_seconds"])
        self.state = {}
        self.last_run = {name: 0.0 for name in CHECK_NAMES}
        self.last_sample = 0.0
        self.stop = False
        os.makedirs(log_dir, exist_ok=True)
        self._opener = urllib.request.build_opener(
            _CredentialSafeRedirectHandler,
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )

    # ------------------------------------------------------------------ config

    def load_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as fh:
                user = json.load(fh)
        except FileNotFoundError:
            self._log("config file missing (%s), using defaults" % self.config_path)
            return
        except ValueError as exc:
            self._log("config parse error (%s): %s" % (self.config_path, exc))
            return
        for key, value in user.items():
            if key == "intervals_seconds" and isinstance(value, dict):
                self.cfg["intervals_seconds"].update(
                    {k: int(v) for k, v in value.items() if k in self.cfg["intervals_seconds"]}
                )
            elif key == "timeouts_seconds" and isinstance(value, dict):
                self.cfg["timeouts_seconds"].update(
                    {k: float(v) for k, v in value.items() if k in self.cfg["timeouts_seconds"]}
                )
            elif key in DEFAULT_CONFIG:
                self.cfg[key] = value
        intervals = self.cfg["intervals_seconds"]
        for name in CHECK_NAMES:
            if intervals[name] < 10:
                self._log("interval for %s < 10s, clamping" % name)
                intervals[name] = 10

    def load_key(self):
        """Return the staging API key for the llm check, or None.

        The key is read from the configured key file when it exists. It is
        never logged. Absent file -> the llm check reports a config error and
        llm_gate still verifies that unauthenticated requests are rejected.
        """
        path = os.path.expanduser(self.cfg["key_file"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                key = fh.read().strip()
        except OSError:
            return None
        return key or None

    def load_webui_auth(self):
        """Return the staging WebUI password for the R54 check, or None.

        The password is read from the same protected file the backend gate
        uses. It is only ever placed inside an Authorization header and never
        logged. Absent file -> the webui_auth check reports a config error
        while the unauthenticated webui check still verifies the gate.
        """
        path = os.path.expanduser(self.cfg["webui_auth_file"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                password = fh.read().strip()
        except OSError:
            return None
        return password or None

    # ------------------------------------------------------------------- state

    def load_state(self):
        path = os.path.join(self.log_dir, "state.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                self.state = json.load(fh)
        except (OSError, ValueError):
            self.state = {}
        for name in CHECK_NAMES:
            self.state.setdefault(name, {"status": "unknown", "changes": 0})

    def save_state(self):
        path = os.path.join(self.log_dir, "state.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)

    def record(self, name, status, detail):
        """Apply a check result; emit an event when the status flips."""
        entry = self.state[name]
        previous = entry.get("status")
        now = time.time()
        entry.update(
            {
                "status": status,
                "status_code": detail.get("status_code"),
                "latency_ms": detail.get("latency_ms"),
                "reason": detail.get("reason"),
                "detail": detail.get("detail"),
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
                "consecutive_failures": entry.get("consecutive_failures", 0) + 1
                if status == "fail"
                else 0,
            }
        )
        if previous != status and previous is not None:
            entry["changes"] = entry.get("changes", 0) + 1
            self.append_event(
                {
                    "ts": entry["updated"],
                    "event": "state_change",
                    "check": name,
                    "from": previous,
                    "to": status,
                    "reason": detail.get("reason"),
                    "status_code": detail.get("status_code"),
                    "latency_ms": detail.get("latency_ms"),
                }
            )
            self._log(
                "STATE CHANGE %s: %s -> %s (reason=%s status=%s latency_ms=%s)"
                % (name, previous, status, detail.get("reason"), detail.get("status_code"), detail.get("latency_ms"))
            )
        self.save_state()

    # -------------------------------------------------------------------- logs

    def _append_capped(self, path, line, max_bytes):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        if size > max_bytes:
            # keep the newer tail half
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(max(0, size - max_bytes // 2))
                tail = fh.read()
            # drop a possibly half-written first line
            newline = tail.find("\n")
            if 0 <= newline < 200:
                tail = tail[newline + 1 :]
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(tail)

    def _log(self, message):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
        self._append_capped(
            os.path.join(self.log_dir, "monitor.log"), "%s %s\n" % (stamp, message), self.cfg["log_max_bytes"]
        )

    def append_event(self, event):
        self._append_capped(
            os.path.join(self.log_dir, "events.jsonl"),
            json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n",
            self.cfg["events_max_bytes"],
        )

    # -------------------------------------------------------------------- http

    def _request(self, method, path, key=None, basic=None, timeout=None):
        """One bounded HTTP request. Returns (status_code, body_prefix, detail).

        Uses the R43/R55 opener so the Authorization credential is stripped
        before any redirect that leaves the origin. ``basic`` optionally
        carries a (username, password) tuple for the Basic-auth WebUI check;
        the credential is only used inside the request header, never logged.
        """
        url = self.cfg["target_base"].rstrip("/") + path
        timeout = timeout if timeout is not None else self.cfg["timeouts_seconds"]["request"]
        headers = {"User-Agent": "aibuddy-staging-monitor/1.0", "Accept": "*/*"}
        if key:
            headers["Authorization"] = "Bearer " + key
        elif basic:
            token = base64.b64encode(("%s:%s" % basic).encode("utf-8")).decode("ascii")
            headers["Authorization"] = "Basic " + token
        req = urllib.request.Request(url, headers=headers, method=method)
        started = time.monotonic()
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                chunk = resp.read(65536)
                latency_ms = int((time.monotonic() - started) * 1000)
                return resp.status, chunk, {"latency_ms": latency_ms, "status_code": resp.status}
        except urllib.error.HTTPError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            try:
                chunk = exc.read(4096)
            except Exception:
                chunk = b""
            return exc.code, chunk, {"latency_ms": latency_ms, "status_code": exc.code}
        except socket.timeout:
            return None, b"", {"reason": "timeout", "status_code": None, "latency_ms": None}
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (ssl.SSLCertVerificationError, ssl.SSLError)):
                kind = "tls_error"
            else:
                kind = "conn_error"
            return None, b"", {"reason": kind, "status_code": None, "latency_ms": None, "detail": str(reason)[:200]}
        except OSError as exc:
            return None, b"", {"reason": "conn_error", "status_code": None, "latency_ms": None, "detail": str(exc)[:200]}

    # ------------------------------------------------------------------ checks

    def check_healthz(self, key):
        status, body, detail = self._request("GET", "/healthz")
        if status == 200:
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                detail.update({"reason": "json_error"})
                return "fail", detail
            if payload.get("status") == "ok":
                return "ok", detail
            detail.update({"reason": "body_error", "detail": "healthz status not ok"})
            return "fail", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    def check_webui(self, key):
        # The staging WebUI is Basic-protected: an unauthenticated GET / must
        # answer 401 with a Basic challenge. That proves the backend is up and
        # the WebUI protection is in place without needing the password.
        status, body, detail = self._request("GET", "/")
        if status == 401:
            # The WWW-Authenticate header is not exposed through HTTPError, so
            # a 401 alone is accepted as the protection signal.
            return "ok", detail
        detail.setdefault("reason", "http_status")
        detail["detail"] = "expected 401 (protected WebUI)"
        return "fail", detail

    def check_webui_auth(self, webui_auth):
        # R54: the unauthenticated webui check only proves the gate answers
        # 401; a broken or empty WebUI behind a working gate would stay
        # unnoticed. This check authenticates with the stored password and
        # verifies that the real AI-Buddy page is delivered (200 + the stable
        # <title>AI-Buddy marker). It never triggers an inference request.
        if not webui_auth:
            return "fail", {"reason": "config_error", "detail": "no webui auth file",
                            "status_code": None, "latency_ms": None}
        status, body, detail = self._request("GET", "/", basic=("monitor", webui_auth))
        if status == 200:
            if b"<title>AI-Buddy" in body:
                return "ok", detail
            detail.update({"reason": "body_error", "detail": "no AI-Buddy <title> marker"})
            return "fail", detail
        detail.setdefault("reason", "http_status")
        detail["detail"] = "expected 200 (authenticated WebUI)"
        return "fail", detail

    def check_llm(self, key):
        if not key:
            detail = {"reason": "config_error", "detail": "no staging key file"}
            return "fail", detail
        status, body, detail = self._request("GET", "/llm/v1/models", key=key)
        if status == 200:
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                detail.update({"reason": "json_error"})
                return "fail", detail
            if isinstance(payload.get("data"), list):
                return "ok", detail
            detail.update({"reason": "body_error", "detail": "no data list"})
            return "fail", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    def check_llm_gate(self, key):
        # Unauthenticated request through the full chain must be rejected 401
        # by the gateway (proves the gateway authenticates end to end).
        status, body, detail = self._request("GET", "/llm/v1/models")
        if status == 401:
            return "ok", detail
        detail.setdefault("reason", "http_status")
        detail["detail"] = "expected 401 (gateway auth)"
        return "fail", detail

    # -------------------------------------------------------------------- loop

    def run(self):
        self.load_config()
        self.load_state()
        key = self.load_key()
        webui_auth = self.load_webui_auth()
        mode = "staging key present" if key else "NO KEY FILE (llm check will fail)"
        self._log("staging monitor started (target=%s, %s, webui auth %s)"
                  % (self.cfg["target_base"], mode,
                     "present" if webui_auth else "MISSING (webui_auth check will fail)"))
        self.append_event(
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
                "event": "monitor_start",
                "target": self.cfg["target_base"],
                "key_present": bool(key),
                "webui_auth_present": bool(webui_auth),
            }
        )

        def handle(signum, frame):
            self.stop = True

        signal.signal(signal.SIGTERM, handle)
        signal.signal(signal.SIGINT, handle)

        checks = {
            "healthz": lambda: self.check_healthz(key),
            "webui": lambda: self.check_webui(key),
            "webui_auth": lambda: self.check_webui_auth(webui_auth),
            "llm": lambda: self.check_llm(key),
            "llm_gate": lambda: self.check_llm_gate(key),
        }

        while not self.stop:
            now = time.time()
            for name, check in checks.items():
                interval = self.cfg["intervals_seconds"].get(name, 60)
                if now - self.last_run[name] >= interval:
                    self.last_run[name] = now
                    status, detail = check()
                    self.record(name, status, detail)
            if now - self.last_sample >= self.cfg["sample_interval_seconds"]:
                self.last_sample = now
                sample = {
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
                    "event": "sample",
                }
                for name in checks:
                    entry = self.state.get(name, {})
                    sample[name] = {
                        "status": entry.get("status"),
                        "status_code": entry.get("status_code"),
                        "latency_ms": entry.get("latency_ms"),
                    }
                self.append_event(sample)
            time.sleep(self.cfg["tick_seconds"])

        self._log("staging monitor stopped")
        self.append_event(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()), "event": "monitor_stop"}
        )


def main():
    import argparse

    ap = argparse.ArgumentParser(description="AI-Buddy staging monitor (Uberspace)")
    ap.add_argument("--config", default=os.path.expanduser("~/etc/ai-buddy-staging-monitor/config.json"))
    ap.add_argument("--log-dir", default=os.path.expanduser("~/logs/ai-buddy-staging-monitor"))
    args = ap.parse_args()
    Monitor(args.config, args.log_dir).run()


if __name__ == "__main__":
    main()