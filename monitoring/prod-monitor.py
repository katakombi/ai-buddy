#!/usr/bin/env python3
"""Production monitor for ai.kombrink.page, running on Uberspace (diphda).

Observation only: this process never restarts, repairs or reconfigures
anything (task 14.0 rule). It performs three HTTP checks against the
production origin and records results as structured data that a future
statistics page can reuse:

  https      every 30 s  TLS-validated GET /healthz, expect 200 + status ok
  ui         every 60 s  GET /, expect 200 and a <title> in the body
  api        every 60 s  GET /llm/v1/models; with a key file present it
                         sends Bearer and expects 200 + a models list,
                         without a key file it expects 401 (gate check)
  asr_health every 60 s  authenticated GET /asr/health, expect 200 +
                         status healthy + ready true (R99 pattern)
  llm_gate   every 60 s  UNauthenticated GET /llm/v1/models, expect 401:
                         proves the gateway authenticates end to end,
                         independent of whether a key file exists
  inference (optional, OFF by default) POST a tiny chat completion;
                     costs GPU time, so it stays disabled unless an
                     operator enables it in the config

Passive log evaluation (no extra requests): every sample event carries
``log_stats`` parsed from the proxy's own server log (request count and
4xx/5xx counts since the previous sample). Queue wait, prefill/decode
speed, cache hit rate and engine uptime are NOT reachable from diphda
with the current topology (gewell /metrics is loopback-only on gpu25,
the gateway logs live in Flint 2's logd); long-term aggregation of them
is a backlog item, not a monitor feature.

Design rules:
- stdlib only, single-threaded sequential loop -> checks can never overlap
- bounded per-request timeouts, bounded log files (tail-kept rotation)
- no secrets in logs: keys are only used inside request headers and are
  never written to any log or state file
- R43/R55: the Authorization credential is stripped before any redirect that
  leaves the origin (foreign host, different port or an HTTPS-to-HTTP
  downgrade), so a monitoring key can never reach another server
- no HTTP endpoint is served by the monitor (no public surface)
- state changes are logged as JSONL events; periodic samples and a JSON
  state snapshot support the later statistics page
- restarted by a cron watchdog (monitor-watchdog.sh), same pattern as the
  staging backend; the monitor itself never touches services

Output files (all under the log directory):
  monitor.log   human-readable lines, size-capped
  events.jsonl  JSONL: state_change + sample events, size-capped
  state.json    current snapshot per check (atomic writes)
"""

import json
import os
import re
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_CONFIG = {
    "target_base": "https://ai.kombrink.page",
    "intervals_seconds": {"https": 30, "ui": 60, "api": 60,
                          "asr_health": 60, "llm_gate": 60},
    "server_log": "~/logs/ai-buddy-prod/server.log",
    "timeouts_seconds": {"request": 15, "inference": 90},
    "inference_check": False,
    "inference_model": "gemma4",
    "inference_prompt": "Reply with exactly: OK",
    "key_file": "~/etc/ai-buddy-monitor/api_key",
    "sample_interval_seconds": 300,
    "log_max_bytes": 262144,
    "events_max_bytes": 1048576,
    "tick_seconds": 5,
}

CHECK_NAMES = ("https", "ui", "api", "asr_health", "llm_gate")

# Request lines of the proxy log (R110): the new completion format carries
# an ISO-8601 UTC millisecond stamp, the method, the path, the final status
# and the total duration; the two older formats stay recognised so historical
# and transition logs keep counting.
_LOG_NEW_LINE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z \S+ \S+ (\d{3}) ")
_LOG_OLD_LINE_RE = re.compile(r'"[A-Z]+ \S+ HTTP/[\d.]+" (\d{3})')
_LOG_PLAIN_LINE_RE = re.compile(r"^\d{2}:\d{2}:\d{2} \S+ \S+$")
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
    safe: the credential is dropped. This handler is the shared R55 code
    correction, kept identical to the staging monitor's copy; deploying it to
    the production monitor requires separate approval.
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
        """Return the API key for authenticated checks, or None.

        The key is read from the configured key file when it exists. It is
        never logged. Absent file -> gate-check mode (expect 401).
        """
        path = os.path.expanduser(self.cfg["key_file"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                key = fh.read().strip()
        except OSError:
            return None
        return key or None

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

    # ----------------------------------------------------------------- checks

    def _request(self, method, path, key=None, body=None, timeout=None):
        """One bounded HTTP request. Returns (status_code, body_prefix, detail)."""
        url = self.cfg["target_base"].rstrip("/") + path
        timeout = timeout if timeout is not None else self.cfg["timeouts_seconds"]["request"]
        headers = {"User-Agent": "aibuddy-prod-monitor/1.0", "Accept": "*/*"}
        if key:
            headers["Authorization"] = "Bearer " + key
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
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

    def check_https(self, key):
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

    def check_ui(self, key):
        status, body, detail = self._request("GET", "/")
        if status == 200:
            if b"<title>" in body.lower():
                return "ok", detail
            detail.update({"reason": "body_error", "detail": "no <title> in body"})
            return "fail", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    def check_api(self, key):
        status, body, detail = self._request("GET", "/llm/v1/models", key=key)
        if key:
            # authenticated mode: expect 200 + a models list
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
        else:
            # gate-check mode: the key gate must answer 401
            if status == 401:
                return "ok", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    def check_asr_health(self, key):
        # R99 pattern, production chain: GET /asr/health with the monitor key
        # runs through the gateway's strip_prefix /asr route to Parakeet's
        # pre-existing GET /health and requires status healthy + ready true.
        # One small authenticated request proves edge -> proxy -> gateway
        # route + service.asr privilege -> WireGuard -> loaded model, without
        # any transcription or inference request.
        if not key:
            detail = {"reason": "config_error", "detail": "no monitor key file"}
            return "fail", detail
        status, body, detail = self._request("GET", "/asr/health", key=key)
        if status == 200:
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                detail.update({"reason": "json_error"})
                return "fail", detail
            if payload.get("status") == "healthy" and payload.get("ready") is True:
                return "ok", detail
            detail.update({"reason": "body_error", "detail": "asr health not ready"})
            return "fail", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    def check_llm_gate(self, key):
        # Unauthenticated request through the full chain must be rejected 401
        # by the gateway (proves the gateway authenticates end to end), even
        # when a key file is present for the authenticated checks.
        status, body, detail = self._request("GET", "/llm/v1/models")
        if status == 401:
            return "ok", detail
        detail.setdefault("reason", "http_status")
        detail["detail"] = "expected 401 (gateway auth)"
        return "fail", detail

    def collect_log_stats(self):
        """Passive evaluation of the proxy server log (no extra requests).

        Counts request lines and 4xx/5xx statuses appended since the previous
        call. The offset is kept in memory; the first call starts at the end
        of the file so historical traffic is not counted. The monitor's own
        requests also appear in the log and are counted as well.
        """
        path = os.path.expanduser(self.cfg["server_log"])
        stats = {"requests": 0, "errors_4xx": 0, "errors_5xx": 0}
        try:
            size = os.path.getsize(path)
        except OSError:
            return stats
        offset = getattr(self, "_log_offset", size)
        if offset > size:  # log was truncated or rotated
            offset = 0
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                chunk = fh.read(1 << 20)
            self._log_offset = offset + len(chunk)
        except OSError:
            return stats
        for line in chunk.decode("utf-8", "replace").splitlines():
            match = _LOG_NEW_LINE_RE.search(line) or _LOG_OLD_LINE_RE.search(line)
            if match:
                stats["requests"] += 1
                code = int(match.group(1))
                if 400 <= code < 500:
                    stats["errors_4xx"] += 1
                elif code >= 500:
                    stats["errors_5xx"] += 1
            elif _LOG_PLAIN_LINE_RE.match(line):
                # the old path-only format carries no status
                stats["requests"] += 1
        return stats

    def check_inference(self, key):
        """Optional, disabled by default: tiny chat completion (GPU cost)."""
        body = {
            "model": self.cfg["inference_model"],
            "messages": [{"role": "user", "content": self.cfg["inference_prompt"]}],
            "max_tokens": 8,
            "stream": False,
        }
        status, resp_body, detail = self._request(
            "POST", "/llm/v1/chat/completions", key=key, body=body, timeout=self.cfg["timeouts_seconds"]["inference"]
        )
        if status == 200:
            return "ok", detail
        detail.setdefault("reason", "http_status")
        return "fail", detail

    # -------------------------------------------------------------------- loop

    def run(self):
        self.load_config()
        self.load_state()
        key = self.load_key()
        mode = "authenticated (key file present)" if key else "gate check (no key file)"
        self._log("monitor started (target=%s, api mode=%s, inference_check=%s)"
                  % (self.cfg["target_base"], mode, self.cfg["inference_check"]))
        self.append_event(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()), "event": "monitor_start",
             "target": self.cfg["target_base"], "api_mode": "key" if key else "gate",
             "inference_check": bool(self.cfg["inference_check"])}
        )

        def handle(signum, frame):
            self.stop = True

        signal.signal(signal.SIGTERM, handle)
        signal.signal(signal.SIGINT, handle)

        checks = {
            "https": lambda: self.check_https(key),
            "ui": lambda: self.check_ui(key),
            "api": lambda: self.check_api(key),
            "asr_health": lambda: self.check_asr_health(key),
            "llm_gate": lambda: self.check_llm_gate(key),
        }
        if self.cfg["inference_check"]:
            if key:
                checks["inference"] = lambda: self.check_inference(key)
            else:
                self._log("inference_check enabled but no key file -> skipped")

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
                sample["log_stats"] = self.collect_log_stats()
                self.append_event(sample)
            time.sleep(self.cfg["tick_seconds"])

        self._log("monitor stopped")
        self.append_event(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()), "event": "monitor_stop"}
        )


def main():
    import argparse

    ap = argparse.ArgumentParser(description="AI-Buddy production monitor (Uberspace)")
    ap.add_argument("--config", default=os.path.expanduser("~/etc/ai-buddy-monitor/config.json"))
    ap.add_argument("--log-dir", default=os.path.expanduser("~/logs/ai-buddy-monitor"))
    args = ap.parse_args()
    Monitor(args.config, args.log_dir).run()


if __name__ == "__main__":
    main()