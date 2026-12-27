#!/usr/bin/env python3
"""Minimal inference adapter for the AI-Buddy production path (task 14a).

A lean, stdlib-only sibling of the existing hyoai-serve.py proxy. It speaks
the OpenAI-compatible LLM surface that HyoAI needs and forwards it to a
gewell/llama.cpp-style upstream, adding only the compatibility logic that
production V1 actually requires:

  - GET  /props                 llama.cpp-style capability answer (model info)
  - GET  /v1/models             model list (forwarded to the upstream)
  - POST /v1/chat/completions   chat with max_tokens normalisation, optional
                                server-side system-prompt injection, KV-budget
                                retry with a smaller cap, and SSE streaming
  - POST /v1/completions        same treatment as chat completions
  - GET  /healthz               simple health probe (public, non-sensitive)

What this adapter deliberately does NOT do (those jobs belong to the gateway
or stay out of production V1): no API-key store or validation, no rate
limiting, no resource pool / fair sharing, no user management, no WebUI
serving, no ASR/TTS/image generation, no tool orchestration. The HyoAI clock
("current_time") tool runs entirely in the browser; this adapter only passes
the OpenAI tool-calling fields through untouched.

Trust boundary (task 14a, hardened in task 15a R45):
  The gateway may attach internal authorization headers (X-AI-Buddy-Principal,
  X-AI-Buddy-Privileges, X-AI-Buddy-Request-ID, X-AI-Buddy-Client-IP) and,
  when configured, the shared-secret header X-AI-Buddy-Gateway-Auth. This
  adapter trusts them ONLY when the request originates from the explicitly
  configured --trusted-gateway address AND, when --gateway-secret-file is
  set, carries the matching shared secret. The source-IP check alone is
  deliberately not treated as a sufficient guarantee; the secret is a second,
  independent factor. On protected endpoints a missing, ambiguous or invalid
  principal is rejected. The internal headers, the shared secret and the
  client's own credentials are NEVER forwarded to the upstream and never
  logged. Task 15b R50: a non-loopback bind must run with a shared secret —
  a missing or empty secret aborts the start instead of falling back to the
  source-IP-only mode (loopback mock tests may still omit it).

Resource discipline (task 15a R46, task 15b R51):
  ThreadingHTTPServer with daemon threads, a cap on concurrently processed
  requests (--max-connections; excess requests get 503) and — since one thread
  is spawned per connection, which the per-request cap does not bound — a cap
  on concurrent connection threads enforced before a thread is spawned
  (overflow connections are shed with a 503). Bounded upstream and request
  timeouts (the request timeout is armed before header parsing), a request body
  size cap, and the upstream connection is closed after every request so
  nothing leaks.
"""

import argparse
import hmac
import http.client
import http.server
import ipaddress
import json
import os
import re
import signal
import socket
import sys
import threading
import time
import urllib.parse

import kv_budget  # dynamic KV-based output budgeting (task 15d.2a)
from kv_budget import (METRIC_CAPACITY as CAPACITY_METRIC,  # noqa: F401
                       GLOBAL_BYTES_PER_TOKEN, GLOBAL_PAGE_TOKENS,
                       LOCAL_RING_BYTES)

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

# Headers that must not cross a proxy boundary (RFC 7230).
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
}

# Internal gateway authorization headers: trusted only from the gateway, never
# forwarded upstream.
INTERNAL_PREFIX = "x-ai-buddy-"

# Client credentials are consumed at the edge; they are never passed to the
# (unauthenticated, loopback) upstream either.
STRIP_UPSTREAM_HEADERS = {"authorization", "x-api-key", "cookie"}

# gewell KV-capacity derivation (task 15a R48, consolidated in task 15d.2a):
# the constants now live in kv_budget.py and are MODEL-SPECIFIC. They were
# derived for gemma4-31b-g32 with fp8 KV on gewell (verified against the
# gewell startup event): kv 2048 MiB -> 64,512 tokens, 4096 MiB -> 146,432
# tokens per request. The per-request sliding-window ring is reserved out of
# the same pool, so the usable horizon is (pool - ring) / bytes_per_token,
# floored to whole 256-token global pages. A different model, KV quantization
# or engine needs its own constants or an explicit --ctx value; there is
# deliberately no generic model abstraction. The names above are re-exported
# so existing callers and tests keep working.

ERROR_JSON = "application/json; charset=utf-8"


def utc_ms_stamp():
    """ISO-8601 UTC timestamp with millisecond precision (R110)."""
    now = time.time()
    return "%s.%03dZ" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)),
                         int((now % 1.0) * 1000))


def log(message):
    sys.stderr.write("%s %s\n" % (utc_ms_stamp(), message))
    sys.stderr.flush()


def error_body(message, code="invalid_request_error", err_type=None):
    return json.dumps({"error": {"message": message, "type": err_type or "invalid_request_error",
                                 "code": code}}).encode()


# ---------------------------------------------------------------------------
# token-limit logic (carried over from the production proxy)
# ---------------------------------------------------------------------------

def normalize_max_tokens(body, default):
    """Fill in the output cap a request leaves out.

    HyoAI only sends max_tokens when the user filled the field, and its
    "unlimited" entry is -1, which gewell rejects (1..context). gewell itself
    defaults to 256 tokens, which cuts answers off silently. Returns
    (body, cap) where cap is 0 when nothing was changed.
    """
    if not body:
        return body, 0
    try:
        payload = json.loads(body)
    except ValueError:
        return body, 0
    if not isinstance(payload, dict):
        return body, 0
    current = payload.get("max_tokens")
    if isinstance(current, int) and current > 0:
        return body, 0
    payload["max_tokens"] = default
    return json.dumps(payload).encode(), default


def budget_error(resp_body):
    """True when the upstream refused because prompt plus output exceed the
    KV/context budget (task 15a R47).

    Only explicitly identified capacity errors match: gewell's own
    KV-capacity refusal and the standard vLLM/OpenAI context-length refusal.
    A generic 'budget' substring is deliberately NOT matched so unrelated
    errors are never retried; adding a pattern requires the exact upstream
    error text.
    """
    return (b"exceed the configured GPU KV capacity" in resp_body
            or b"maximum context length" in resp_body)


# Controlled error answers for dynamic budget decisions (task 15d.2a, HTTP
# semantics corrected by task 15d.2b R73): the heuristic never lets a null,
# negative or unlimited cap reach gewell, and a decision without a positive
# budget is answered here instead of being sent. A fundamentally too large
# prompt is a client error (400); a temporarily exhausted or too tight KV
# pool is a transient server-side resource state (503), not an invalid
# request. No Retry-After is sent because no meaningfully bounded wait time
# is available; no automatic retries are introduced.
BUDGET_ERROR_MESSAGES = {
    "kv-pool-exhausted": "the KV cache pool is exhausted; retry shortly",
    "kv-budget-insufficient": "no output budget remains for this request; "
                              "the available KV capacity is too tight",
    "prompt-too-large": "the prompt alone exceeds the available context budget",
}
BUDGET_ERROR_STATUS = {
    "prompt-too-large": (400, "invalid_request_error"),
    "kv-pool-exhausted": (503, "server_error"),
    "kv-budget-insufficient": (503, "server_error"),
}

class RefusalResponse:
    """Upstream-response stand-in for a refused (non-capacity) 400 body (R121).

    The send path reads status, reason, getheaders(), headers and read(size).
    The former inline class provided only getheaders() and a no-argument
    read(), so resp.headers raised AttributeError and the refusal connection
    died before the body reached the client (the gateway saw upstream_error
    502). Declaring content-length keeps the body on the exact-length branch;
    the refused upstream status, error structure and headers are unchanged.
    """

    def __init__(self, body):
        self.status = 400
        self.reason = "Bad Request"
        self._body = body
        self.headers = {"content-type": "application/json",
                        "content-length": str(len(body))}

    def getheaders(self):
        return list(self.headers.items())

    def read(self, size=-1):
        if size is None or size < 0:
            data, self._body = self._body, b""
            return data
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def readline(self):
        line, sep, rest = self._body.partition(b"\n")
        self._body = rest
        return line + sep


METRICS_READ_LIMIT = 1024 * 1024   # bound the /metrics exposition size (R64)

# R58 (task 15d.4): bounds for the best-effort request-body drain that early
# error responses may perform. A size limit alone does not bound the wait --
# a slowly sending client could stall a full-body drain indefinitely -- so
# both the drained bytes and the total drain time are capped.
REJECT_DRAIN_LIMIT = 65536
REJECT_DRAIN_SECONDS = 1.0

# R79 (task 15d.5a): strict request-framing validation. Only ASCII decimal
# digits are accepted for Content-Length; duplicates, signs, comma-separated
# lists, empty or non-numeric values are rejected as ambiguous instead of
# being guessed.
CONTENT_LENGTH_RE = re.compile(r"[0-9]+")


class MetricsFetchError(Exception):
    """The /metrics fetch failed, exceeded its deadline or size limit (R70)."""


def fetch_metrics_text(host, port, timeout, read_limit=METRICS_READ_LIMIT):
    """GET /metrics with a hard TOTAL deadline (R70) and validated framing (R75).

    A per-recv socket timeout does not bound the total fetch duration: an
    upstream that dribbles small amounts of data keeps every individual read
    alive. This implementation tracks a monotonic deadline across connect,
    response headers and body; every socket operation is re-armed with the
    remaining time, the response size is bounded by read_limit, and the
    connection is always closed. The fetch runs synchronously in the calling
    thread -- no background threads are created. Inference timeouts are not
    affected.

    Framing validation (R75): only plain HTTP/1.x responses are accepted.
    Chunked transfer encoding, content encodings, contradictory or invalid
    Content-Length headers raise MetricsFetchError, and a body shorter than
    the declared Content-Length (truncated response) is rejected instead of
    being published as a snapshot. Supported upstream assumptions: the
    endpoint terminates the response with either a correct Content-Length or
    a connection close -- gewell's /metrics does both (Connection: close plus
    Content-Length, verified 2026-12-14). DNS resolution itself is NOT
    bounded by the deadline, so the upstream must be an IP literal (the
    adapter is always configured that way). A fuller general HTTP client was
    deliberately NOT implemented (disproportionate complexity for one local
    endpoint); the remaining limitation is documented in adapter/README.md.
    """
    timeout = max(0.001, float(timeout))
    deadline = time.monotonic() + timeout

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise MetricsFetchError("metrics fetch deadline exceeded")
        return left

    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        raise MetricsFetchError("metrics connect failed: %s" % exc)
    try:
        try:
            sock.settimeout(remaining())
            request = ("GET /metrics HTTP/1.1\r\nHost: %s:%d\r\n"
                       "Accept: text/plain\r\nConnection: close\r\n\r\n" % (host, port))
            sock.sendall(request.encode("ascii"))
            head = b""
            while b"\r\n\r\n" not in head:
                sock.settimeout(remaining())
                chunk = sock.recv(4096)
                if not chunk:
                    raise MetricsFetchError("connection closed during metrics headers")
                head += chunk
                if len(head) > read_limit:
                    raise MetricsFetchError("metrics response headers exceed the read limit")
            header_blob, _, body = head.partition(b"\r\n\r\n")
            status = header_blob.split(b"\r\n", 1)[0].decode("ascii", "replace")
            parts = status.split(" ", 2)
            if len(parts) < 2 or not parts[1].startswith("2"):
                raise MetricsFetchError("unexpected metrics status: %s" % status.strip())

            # R75: validate the response framing before trusting the body
            content_lengths = []
            content_encoding = None
            transfer_encoding = None
            for line in header_blob.split(b"\r\n")[1:]:
                name, _, value = line.partition(b":")
                low = name.decode("ascii", "replace").strip().lower()
                val = value.decode("ascii", "replace").strip()
                if low == "content-length":
                    content_lengths.append(val)
                elif low == "content-encoding":
                    content_encoding = val
                elif low == "transfer-encoding":
                    transfer_encoding = val
            if transfer_encoding:
                raise MetricsFetchError("unsupported transfer encoding: %s" % transfer_encoding)
            if content_encoding:
                raise MetricsFetchError(
                    "compressed metrics responses are not supported: %s" % content_encoding)
            declared_length = None
            if content_lengths:
                if len(set(content_lengths)) > 1:
                    raise MetricsFetchError("contradictory content-length headers")
                try:
                    declared_length = int(content_lengths[0])
                except ValueError:
                    raise MetricsFetchError("invalid content-length: %s" % content_lengths[0])
                if declared_length > read_limit:
                    raise MetricsFetchError("metrics response exceeds the read limit")

            if declared_length is not None:
                # read exactly the declared number of bytes; an early EOF is
                # a truncated response and must never become a snapshot
                while len(body) < declared_length:
                    sock.settimeout(remaining())
                    chunk = sock.recv(min(65536, declared_length - len(body)))
                    if not chunk:
                        raise MetricsFetchError(
                            "truncated metrics response: %d of %d bytes"
                            % (len(body), declared_length))
                    body += chunk
                    if len(body) > read_limit:
                        raise MetricsFetchError("metrics response exceeds the read limit")
            else:
                # no Content-Length and no chunked framing: the response ends
                # with the connection close (the request asked for it and
                # gewell honours Connection: close)
                while True:
                    sock.settimeout(remaining())
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    body += chunk
                    if len(body) > read_limit:
                        raise MetricsFetchError("metrics response exceeds the read limit")
            return body.decode("utf-8", "replace")
        except TimeoutError:
            # the per-operation socket timeout fired: the total deadline is up
            raise MetricsFetchError("metrics fetch deadline exceeded")
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# upstream connection
# ---------------------------------------------------------------------------

class Upstream:
    """A gewell/llama.cpp-style upstream with bounded timeouts."""

    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout

    def exchange(self, method, rest, headers, body, timeout=None):
        """Open one upstream request; returns (conn, response).

        The caller must close conn. A bounded socket timeout applies to the
        connect, the response headers and every body read, so a stuck upstream
        cannot pin a worker thread forever; normal SSE token streams emit far
        more often than the timeout and are never cut off. `timeout` overrides
        the instance timeout for this single exchange (used by the bounded
        /metrics fetches of the budget cache, task 15d.2a R64).
        """
        conn = http.client.HTTPConnection(self.host, self.port,
                                          timeout=self.timeout if timeout is None else timeout)
        conn.putrequest(method, rest, skip_host=False)
        for name, value in headers.items():
            if name.lower() in HOP_BY_HOP or name.lower() == "host":
                continue
            conn.putheader(name, value)
        conn.putheader("connection", "close")
        conn.endheaders(body)
        return conn, conn.getresponse()


def fetch_capacity(upstream, timeout=None):
    """Read the GPU KV pool size from gewell's own /metrics output."""
    eff = timeout if timeout is not None else upstream.timeout
    conn, resp = upstream.exchange("GET", "/metrics", {"accept": "text/plain"}, None)
    try:
        conn.timeout = eff
        body = resp.read().decode("utf-8", "replace")
    finally:
        conn.close()
    pattern = re.compile(r'^%s\{[^}]*tier="gpu"[^}]*\}\s+([0-9.]+)' % re.escape(CAPACITY_METRIC),
                         re.MULTILINE)
    match = pattern.search(body)
    return int(float(match.group(1))) if match else None


def derive_context_tokens(upstream):
    """Context horizon of one request, taken from the live KV pool size."""
    try:
        capacity = fetch_capacity(upstream)
    except (OSError, ValueError):
        return None
    if not capacity:
        return None
    return kv_budget.horizon_from_capacity(capacity)


# ---------------------------------------------------------------------------
# model information (llama.cpp-style /props)
# ---------------------------------------------------------------------------

class Props:
    """Answers GET /props so HyoAI reads real capabilities (context size,
    modalities, tool support) from the server that is actually running instead
    of trusting a static config entry. Cached for props_ttl seconds."""

    def __init__(self, upstream, options, budget_cache=None):
        self.upstream = upstream
        self.options = options
        self.budget_cache = budget_cache
        self.cached = None
        self.fetched_at = 0.0

    def set_budget_cache(self, budget_cache):
        """R74: share the dynamic budget cache so /props and the budget
        decisions agree on the physical context horizon without extra metric
        fetches (static mode keeps no cache and derives as before)."""
        self.budget_cache = budget_cache

    def _physical_horizon(self):
        """Best known physical context horizon, or None when unknown.

        R74: prefers the dynamic budget cache's last known horizon (free, no
        extra fetch); otherwise one bounded live fetch, the pre-existing
        behaviour. The dynamic FREE reserve is never reported as a context
        size -- only the pool capacity horizon.
        """
        if self.budget_cache is not None:
            horizon = self.budget_cache.last_known_horizon()
            if horizon > 0:
                return horizon
        return derive_context_tokens(self.upstream)

    def model_alias(self):
        conn, resp = self.upstream.exchange("GET", "/v1/models", {"accept": "application/json"}, None)
        try:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        finally:
            conn.close()
        rows = data.get("data") or []
        return rows[0]["id"] if rows and isinstance(rows[0], dict) else self.options.model

    def snapshot(self):
        if self.cached and time.time() - self.fetched_at < self.options.props_ttl:
            return self.cached
        # R74: the effective maximum context is the smaller of the explicit
        # --ctx configuration and the known physical horizon; an explicit
        # --ctx may never exceed what the KV pool can actually hold, and the
        # dynamic budget (R69) uses the same minimum. Unknown capacity keeps
        # the existing fallback to --ctx-fallback.
        limits = []
        if self.options.ctx > 0:
            limits.append(self.options.ctx)
        physical = self._physical_horizon()
        if physical and physical > 0:
            limits.append(physical)
        n_ctx = min(limits) if limits else self.options.ctx_fallback
        try:
            alias = self.model_alias()
        except (OSError, ValueError):
            alias = self.options.model
        body = {
            "model_path": self.options.model_path,
            "model_alias": alias,
            "total_slots": self.options.slots,
            "build_info": self.options.build_info,
            "default_generation_settings": {"n_ctx": int(n_ctx)},
            "chat_template_caps": {"supports_tool_calls": bool(self.options.tools)},
            "modalities": {"vision": bool(self.options.vision), "audio": bool(self.options.audio)},
        }
        self.cached = body
        self.fetched_at = time.time()
        return body


# ---------------------------------------------------------------------------
# system-prompt injection (carried over from the production proxy)
# ---------------------------------------------------------------------------

def _is_loopback_host(host):
    """True only when the bind address is unambiguously loopback.

    Task 15b R50: everything that is not a literal loopback address or
    'localhost' (including 0.0.0.0, LAN addresses and hostnames) counts as
    non-loopback and therefore requires a shared gateway secret.
    """
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.strip().lower() == "localhost"


def load_gateway_secret(path):
    """Read the gateway secrets from a protected file (task 15a R45).

    Returns the configured secrets as a list, one per non-empty line, so
    that two gateway instances can share the adapter while each presenting
    its own secret. Returns [] when no file is configured (source-IP-only
    mode). A configured file must exist, be readable and contain at least
    one non-empty line; the secrets themselves are never logged and never
    leave the adapter (the header they are carried in is stripped before
    the upstream request).
    """
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        sys.exit("cannot read --gateway-secret-file: %s" % exc)
    secrets = [line.strip() for line in lines if line.strip()]
    if not secrets:
        sys.exit("--gateway-secret-file %r is empty" % path)
    return secrets


def load_system_prompt(text):
    """Resolve --system-prompt: inline text, @file reference, or empty."""
    if not text:
        return ""
    if text.startswith("@"):
        try:
            with open(text[1:], "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError as exc:
            sys.exit("cannot read --system-prompt file: %s" % exc)
    return text.strip()


def inject_system_prompt(body, prompt, only_if_absent=False):
    """Prepend prompt as a system message to a chat request body.

    Returns (body_bytes, action) with action one of "injected", "kept", "none".
    The prompt is placed first and kept byte-identical so it stays inside the
    upstream's prefix-cache hit region; a conversation's own system prompt is
    kept right after it. A history that already carries the prompt is left alone.
    """
    if not body or not prompt:
        return body, "none"
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body, "none"
    if not isinstance(payload, dict):
        # R49 (task 15a): only JSON objects can carry a messages list;
        # anything else is forwarded untouched instead of crashing here.
        return body, "none"
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return body, "none"
    first = messages[0] if messages else None
    if isinstance(first, dict) and first.get("role") == "system":
        if first.get("content") == prompt:
            return body, "kept"
        if only_if_absent:
            return body, "kept"
    payload["messages"] = [{"role": "system", "content": prompt}] + messages
    return json.dumps(payload).encode(), "injected"


# ---------------------------------------------------------------------------
# trust boundary
# ---------------------------------------------------------------------------

class TrustDecision:
    __slots__ = ("trusted", "principal", "reason")

    def __init__(self, trusted, principal, reason):
        self.trusted = trusted
        self.principal = principal
        self.reason = reason


def evaluate_trust(headers, client_ip, trusted_gateway, required_privilege, gateway_secret=""):
    """Decide whether a request carries valid internal authorization.

    The internal X-AI-Buddy-* headers are trusted only when the request source
    is the configured gateway address. When gateway secrets are configured
    (task 15a R45) the request must additionally present one of them in
    X-AI-Buddy-Gateway-Auth; the source-IP check alone is deliberately not a
    sufficient guarantee. gateway_secret accepts a single secret (str) or a
    list of secrets (one per configured gateway instance). A missing,
    ambiguous (duplicated) or empty principal is invalid; when a privilege is
    required it must be present in X-AI-Buddy-Privileges.
    """
    if not trusted_gateway:
        return TrustDecision(False, None, "no trusted gateway configured")
    if client_ip != trusted_gateway:
        return TrustDecision(False, None, "source not the trusted gateway")

    if gateway_secret:
        accepted = (gateway_secret if isinstance(gateway_secret, (list, tuple))
                    else [gateway_secret])
        presented = [v for k, v in headers.items() if k.lower() == "x-ai-buddy-gateway-auth"]
        if len(presented) == 0:
            return TrustDecision(False, None, "gateway secret missing")
        if len(presented) > 1:
            return TrustDecision(False, None, "ambiguous gateway secret")
        candidate = presented[0].strip()
        matched = False
        for secret in accepted:
            if hmac.compare_digest(candidate, secret.strip()):
                matched = True
        if not matched:
            return TrustDecision(False, None, "gateway secret invalid")

    principals = [v for k, v in headers.items() if k.lower() == "x-ai-buddy-principal"]
    if len(principals) == 0:
        return TrustDecision(False, None, "missing principal")
    if len(principals) > 1:
        return TrustDecision(False, None, "ambiguous principal")
    principal = principals[0].strip()
    if not principal:
        return TrustDecision(False, None, "empty principal")

    if required_privilege:
        priv_values = [v for k, v in headers.items() if k.lower() == "x-ai-buddy-privileges"]
        if not priv_values:
            return TrustDecision(False, principal, "missing privileges")
        granted = set()
        for value in priv_values:
            for part in re.split(r"[,\s]+", value):
                part = part.strip()
                if part:
                    granted.add(part)
        if required_privilege not in granted:
            return TrustDecision(False, principal, "missing privilege %s" % required_privilege)

    return TrustDecision(True, principal, "ok")


# ---------------------------------------------------------------------------
# request handler
# ---------------------------------------------------------------------------

def make_handler(options, upstream, props, system_prompt_text, gateway_secret=""):
    prefix = options.prefix.rstrip("/")
    max_body = options.max_body_bytes
    # R46 (task 15a): cap the number of concurrently processed requests so a
    # burst cannot exhaust threads, memory or upstream capacity. Idle
    # keep-alive connections hold no slot; an in-flight request (including an
    # SSE stream) holds exactly one.
    conn_sem = threading.BoundedSemaphore(max(1, options.max_connections))

    # Dynamic KV budgeting (task 15d.2a): exactly one cache, bound to this
    # upstream (R66); in static mode no cache is created at all.
    budget_cache = None
    if options.budget_mode != "static":
        def _fetch_metrics():
            # R70: a hard total deadline for the whole fetch (connect, headers
            # and body) instead of a per-recv socket timeout that a slow-drip
            # upstream could stretch indefinitely
            return fetch_metrics_text(options.upstream_host,
                                      options.upstream_port,
                                      options.budget_metrics_timeout,
                                      read_limit=METRICS_READ_LIMIT)

        budget_cache = kv_budget.CapacityCache(
            _fetch_metrics, ttl=options.budget_ttl,
            max_age=options.budget_max_age,
            wait_timeout=options.budget_wait_timeout)
        # R74: /props and the dynamic budget must agree on the maximum
        # context; sharing the cache avoids a second metric fetch
        props.set_budget_cache(budget_cache)

        def _known_context_limit():
            # R69: the best known maximum context size -- the explicit --ctx
            # override and the last physical horizon, whichever is smaller --
            # so the dynamic budget and /props agree on the maximum context
            limits = []
            if options.ctx > 0:
                limits.append(options.ctx)
            physical = budget_cache.last_known_horizon()
            if physical > 0:
                limits.append(physical)
            return min(limits) if limits else 0

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            # request lines only; never headers, bodies or credentials.
            # R110: ISO-8601 UTC millisecond timestamp.
            sys.stderr.write("%s %s\n" % (utc_ms_stamp(), fmt % args))

        def setup(self):
            # R51 (task 15b): arm the connection timeout before the request
            # line and headers are parsed, so a slow or incomplete request
            # cannot pin a thread indefinitely; the per-request settimeout in
            # _route() only took effect after header parsing had already run.
            super().setup()
            try:
                self.connection.settimeout(options.request_timeout)
            except OSError:
                pass

        # ---------- helpers ----------

        def _client_ip(self):
            return self.client_address[0]

        def _respond(self, status, body, ctype=ERROR_JSON, extra=None):
            self.send_response(status)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(body)))
            self.send_header("cache-control", "no-store")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _validate_framing(self):
            """R79: central, unambiguous request-framing validation.

            Returns True when the framing is unambiguous -- then
            self._validated_body_length holds the body extent and is reused
            consistently by the body read, the reject drain and the
            connection-reuse rule. Returns False after sending a controlled
            400 for invalid or ambiguous framing; in that case no body is
            drained (the extent is unknown), the connection is closed and the
            request is never forwarded upstream.

            Rules: transfer-encoding is unsupported and rejected (also in
            combination with content-length); a missing content-length means
            no declared body; content-length must be a single non-negative
            decimal integer -- duplicate headers (even with identical values),
            comma-separated lists, explicit signs, empty or non-numeric values
            are rejected instead of guessed; extremely large digit strings are
            treated as oversized without an unbounded integer conversion.
            """
            self._framing_invalid = False
            self._validated_body_length = None
            if self.headers.get_all("transfer-encoding"):
                # unsupported framing, with or without a content-length
                self._framing_invalid = True
                self._reject(400, error_body("transfer-encoding is not supported",
                                             "invalid_request_error"), drain=False)
                return False
            cl_values = self.headers.get_all("content-length")
            if not cl_values:
                self._validated_body_length = 0  # no declared body
                return True
            if len(cl_values) > 1:
                # duplicates are ambiguous even when their values are equal
                self._framing_invalid = True
                self._reject(400, error_body("ambiguous content-length",
                                             "invalid_request_error"), drain=False)
                return False
            value = cl_values[0].strip()
            if not CONTENT_LENGTH_RE.fullmatch(value):
                # negative, signed, comma-separated, empty or non-numeric
                self._framing_invalid = True
                self._reject(400, error_body("invalid content-length",
                                             "invalid_request_error"), drain=False)
                return False
            # controlled handling of extreme values: leading zeros carry no
            # size, and a digit string wider than the body cap is certainly
            # oversized -- no unbounded integer conversion for huge inputs
            digits = value.lstrip("0") or "0"
            if len(digits) > len(str(max_body)):
                self._validated_body_length = max_body + 1  # certainly oversized
            else:
                self._validated_body_length = int(digits)
            return True

        def _reject(self, status, body, ctype=ERROR_JSON, extra=None, drain=True):
            """Answer an error for a request that may carry a body.

            The error response is sent FIRST, so a slowly arriving request
            body can never delay it (R58). Afterwards at most
            REJECT_DRAIN_LIMIT bytes are drained within a total budget of
            REJECT_DRAIN_SECONDS -- purely to keep the socket clean, with no
            background threads -- and the connection is then closed, so unread
            request bytes can never be misread as the start of the next
            request on a reused keep-alive socket. Without this an early error
            -- the 404 to HyoAI's POST /tokenize probe, for example -- left
            its body in the socket and desynced the following
            /v1/chat/completions request into a 'Bad request syntax' 400
            (task 15d). The previous unbounded full-body drain could be stalled
            by a slow client for the whole request timeout; both the drained
            bytes and the total drain time are now capped. R79: invalid or
            ambiguous request framing is answered with drain=False because the
            body extent is unknown -- the connection is closed anyway, so the
            unread bytes can never desync a reused socket.
            """
            self._reject_sent = True
            self.close_connection = True
            headers = {"connection": "close"}
            headers.update(extra or {})
            self._respond(status, body, ctype, extra=headers)
            if drain:
                self._drain_request_bounded()

        def _drain_request_bounded(self):
            """Bounded best-effort drain of a rejected request body (R58/R78).

            Reads at most REJECT_DRAIN_LIMIT bytes within a total budget of
            REJECT_DRAIN_SECONDS. Every round performs a single underlying
            socket read via read1(), which returns as soon as any data is
            available instead of looping until a full buffer arrives; the
            socket timeout is re-armed from the remaining monotonic deadline
            before every round and restored afterwards. A buffered read(n)
            would internally keep reading until n bytes arrive, so a slowly
            dripping client could stretch the drain past its budget; with
            read1() plus the per-round deadline the whole drain is bounded by
            the deadline plus one read. Any timeout or reset simply ends the
            drain -- the connection is closed by the caller either way.
            """
            length_int = getattr(self, "_validated_body_length", 0) or 0
            if not (0 < length_int <= max_body):
                return  # nothing sensible to drain (absent, invalid or oversized)
            deadline = time.monotonic() + REJECT_DRAIN_SECONDS
            remaining = min(length_int, REJECT_DRAIN_LIMIT)
            read1 = getattr(self.rfile, "read1", None)
            saved_timeout = None
            try:
                saved_timeout = self.connection.gettimeout()
                while remaining > 0:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    try:
                        self.connection.settimeout(left)
                        if read1 is not None:
                            chunk = read1(min(65536, remaining))
                        else:
                            chunk = self.rfile.read(min(65536, remaining))
                    except OSError:
                        break  # timeout or reset: the drain budget is spent
                    if not chunk:
                        break  # EOF
                    remaining -= len(chunk)
            finally:
                try:
                    self.connection.settimeout(saved_timeout)
                except (OSError, TypeError, ValueError):
                    pass

        def _read_body(self):
            """Read the request body, enforcing the size cap. Returns None and
            sends 413 when the body is too large. The per-request consumed flag
            (R60) is set only when the full declared body was actually read.

            R79: the body length comes from the central framing validation
            (_validate_framing, run once per request before dispatch) and is
            never re-parsed here, so the body read, the reject drain and the
            connection-reuse rule all agree on one validated extent.
            """
            length_int = getattr(self, "_validated_body_length", None)
            if length_int is None:
                # defensive: validation did not run for this request (the
                # routed paths always run it first); treat as absent and let
                # the R60 rule decide whether the connection may be reused
                return None
            if length_int > max_body:
                self._reject(413, error_body("request body too large", "request_too_large"))
                return None
            if not length_int:
                return None
            body = self.rfile.read(length_int)
            if len(body) == length_int:
                self._request_body_consumed = True
            return body

        def _request_body_unconsumed(self):
            """R60: True when a declared request body was not fully and
            unambiguously consumed, so the connection must not be reused.

            R79: when the central framing validation ran, its validated length
            is authoritative; the raw-header fallback only covers requests the
            base class answered before routing (for example 501 for an
            unsupported method).
            """
            if getattr(self, "_request_body_consumed", False):
                return False
            if getattr(self, "_framing_invalid", False):
                return True  # ambiguous/invalid framing was rejected; never reuse
            length = getattr(self, "_validated_body_length", None)
            if length is not None:
                return length > 0
            headers = getattr(self, "headers", None)
            if headers is None:
                return False  # request line never parsed; nothing declared
            if headers.get_all("transfer-encoding"):
                return True  # chunked or other framing that is not consumed here
            cl_values = headers.get_all("content-length") or []
            if not cl_values:
                return False
            if len(cl_values) > 1:
                return True  # ambiguous declaration: the extent is unknown
            try:
                return int(cl_values[0]) > 0
            except ValueError:
                return True  # invalid declaration: the extent is unknown

        def handle_one_request(self):
            # R60: reset the per-request flags (the base implementation
            # refreshes self.headers for every request on this connection)
            self._request_body_consumed = False
            self._reject_sent = False
            # R79: per-request framing state (set by _validate_framing)
            self._validated_body_length = None
            self._framing_invalid = False
            try:
                super().handle_one_request()
            finally:
                # R60 base rule: the connection may only be reused for further
                # requests when any declared request body was fully and
                # unambiguously consumed; otherwise leftover bytes would desync
                # the next request on this keep-alive socket. Correctly
                # processed requests keep their keep-alive unchanged.
                if not self.close_connection and self._request_body_unconsumed():
                    self.close_connection = True

        def _strip_internal_headers(self, headers):
            """Drop hop-by-hop, internal authorization and client-credential
            headers so nothing sensitive crosses to the upstream."""
            out = {}
            for name, value in headers.items():
                low = name.lower()
                if low in HOP_BY_HOP or low in STRIP_UPSTREAM_HEADERS or low.startswith(INTERNAL_PREFIX):
                    continue
                out[name] = value
            return out

        # ---------- routing ----------

        def _route(self):
            # bound the whole request so a stuck client cannot pin a thread
            try:
                self.connection.settimeout(options.request_timeout)
            except OSError:
                pass

            # R79: central framing validation first -- unsupported transfer
            # encodings and invalid or ambiguous content-length declarations
            # are rejected with a controlled 400 (no drain, connection closed,
            # never forwarded upstream) before any early return, special path
            # (like /healthz) or upstream forwarding; the validated body
            # length is computed once here and reused consistently
            if not self._validate_framing():
                return

            path = self.path.split("?", 1)[0]
            if prefix and path.startswith(prefix + "/"):
                rest = path[len(prefix):] or "/"
            elif prefix and path == prefix:
                rest = "/"
            else:
                rest = path

            # the health probe stays answerable even when all request slots
            # are busy, so load never turns the adapter into a false-down
            if rest == "/healthz" or rest == "/":
                # R60: a declared request body is not consumed here, so the
                # close is announced instead of silently dropping keep-alive
                extra = None
                if self.headers.get("content-length") or self.headers.get("transfer-encoding"):
                    extra = {"connection": "close"}
                self._respond(200, json.dumps({"status": "ok", "service": "inference-adapter"}).encode(),
                              ERROR_JSON, extra=extra)
                return

            if not conn_sem.acquire(blocking=False):
                self._reject(503, error_body("too many concurrent connections", "server_overloaded",
                                             "server_error"))
                log("rejected %s %s from %s: connection limit reached" % (self.command, rest, self._client_ip()))
                return
            try:
                self._dispatch(rest)
            finally:
                conn_sem.release()

        def _dispatch(self, rest):
            # R110: the internal request id and the external BeaverNet id
            # travel over the trusted hop from the gateway; both appear in
            # the budget and completion log lines and carry no content.
            self._request_id = (self.headers.get("x-ai-buddy-request-id")
                                or "-")[:64]
            self._beavernet_id = (self.headers.get("x-beavernet-request-id")
                                  or "-")[:64]
            if rest.rstrip("/") not in ("/props", "/v1/models", "/v1/chat/completions", "/v1/completions"):
                self._reject(404, error_body("not found", "invalid_request_error"))
                return

            # protected endpoint: require valid internal authorization
            decision = evaluate_trust(self.headers, self._client_ip(),
                                      options.trusted_gateway, options.required_privilege,
                                      gateway_secret)
            if not decision.trusted:
                # a valid principal without the required privilege is forbidden
                # (403); anything else lacks valid authorization (401)
                status = 403 if decision.reason.startswith("missing privilege") else 401
                self._reject(status, error_body("unauthorized: %s" % decision.reason, "invalid_api_key"),
                             extra={"www-authenticate": 'Bearer realm="ai-buddy-adapter"'})
                log("rejected %s %s from %s: %s" % (self.command, rest, self._client_ip(), decision.reason))
                return

            self._inference(rest, decision)

        # ---------- inference ----------

        def _inference(self, rest, decision):
            started = time.monotonic()
            # only completion requests carry a body; GET endpoints must not block
            # on a (possibly malformed or absent) content-length
            if self.command == "POST":
                body = self._read_body()
                if body is None and getattr(self, "_reject_sent", False):
                    return  # the error response (413) was already sent
                # a None body WITHOUT a sent rejection (absent, zero,
                # ambiguous or invalid content-length) continues: the request
                # is forwarded without a body and the R60 rule closes the
                # connection afterwards when the extent was not unambiguous
            else:
                body = None

            # /props is answered locally (model info); /v1/models and the
            # completion endpoints are forwarded to the upstream
            if self.command in ("GET", "HEAD") and rest.rstrip("/") == "/props":
                payload = json.dumps(props.snapshot()).encode()
                self._respond(200, payload, ERROR_JSON)
                return

            is_models = rest.rstrip("/") == "/v1/models"
            is_completions = "/completions" in rest
            if is_models:
                if self.command not in ("GET", "HEAD"):
                    self._respond(405, error_body("method not allowed", "invalid_request_error"),
                                  extra={"allow": "GET, HEAD"})
                    return
            elif is_completions:
                if self.command != "POST":
                    self._respond(405, error_body("method not allowed", "invalid_request_error"),
                                  extra={"allow": "POST"})
                    return
            else:
                self._respond(404, error_body("not found", "invalid_request_error"))
                return

            # system prompt injection FIRST, so a dynamic budget decision
            # estimates the finalized payload that is actually sent (R65)
            system_action = "none"
            if "/chat/completions" in rest and system_prompt_text:
                body, system_action = inject_system_prompt(body, system_prompt_text,
                                                           options.system_prompt_if_absent)

            injected_cap = 0
            if is_completions:
                if budget_cache is not None:
                    # dynamic KV-based budgeting (task 15d.2a): the module
                    # decides on the finalized body and never lets a null,
                    # negative or unlimited cap reach the upstream
                    body, budget_decision = kv_budget.decide_budget(
                        body, options.budget_mode,
                        ceiling=options.budget_ceiling,
                        margin=options.budget_margin,
                        fallback=options.budget_fallback,
                        preferred_min=options.budget_preferred_min,
                        snapshot=budget_cache.snapshot(),
                        known_horizon=_known_context_limit())
                    log("budget %s id=%s bev=%s"
                        % (budget_decision.log_fields(), self._request_id,
                           self._beavernet_id))
                    if budget_decision.action == "error":
                        # R73: client fault (400) vs transient resource state
                        # (503); the request is never forwarded to gewell
                        status, err_type = BUDGET_ERROR_STATUS.get(
                            budget_decision.reason, (503, "server_error"))
                        self._respond(status, error_body(
                            BUDGET_ERROR_MESSAGES.get(budget_decision.reason,
                                                      "output budget unavailable"),
                            err_type), extra={})
                        return
                    injected_cap = budget_decision.effective
                elif options.max_tokens:
                    # legacy static injection (the pre-15d.2a behaviour)
                    body, injected_cap = normalize_max_tokens(body, options.max_tokens)

            try:
                conn, resp = self._upstream_try(rest, body, injected_cap)
            except socket.timeout:
                self._respond(504, error_body("upstream timeout", "gateway_timeout"),
                              extra={})
                log("upstream timeout for %s %s" % (self.command, rest))
                return
            except OSError as exc:
                self._respond(502, ("upstream unavailable: %s" % exc).encode(), "text/plain; charset=utf-8")
                return

            self.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() in HOP_BY_HOP or name.lower() in ("server", "content-length"):
                    continue
                self.send_header(name, value)
            if getattr(self, "_injected_cap", 0):
                self.send_header("x-adapter-max-tokens", "%d (injected)" % self._injected_cap)
            if system_action != "none":
                self.send_header("x-adapter-system-prompt", "%s (%d chars)" % (system_action, len(system_prompt_text)))
            if decision.principal:
                self.send_header("x-adapter-principal", decision.principal)
            declared = resp.headers.get("content-length")
            try:
                if declared is not None and declared.isdigit():
                    self.send_header("content-length", declared)
                    self.end_headers()
                    remaining = int(declared)
                    while remaining > 0:
                        chunk = resp.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                else:
                    # server-sent events: forward line by line as they arrive,
                    # chunked, with no extra pacing or buffering (task 14a)
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        self.wfile.write(b"%x\r\n" % len(line) + line + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except socket.timeout:
                # the upstream went silent mid-response (task 15a): the
                # response headers (and possibly part of the body) are already
                # on the wire, so the only clean outcome is to end the stream
                # here and close the connection — the client sees a truncated
                # response instead of hanging on a dead upstream, and the
                # upstream connection is closed in the finally block.
                self.close_connection = True
                log("upstream stream timeout %s %s" % (self.command, rest))
            except (BrokenPipeError, ConnectionResetError):
                # client went away: stop reading the upstream and let it see the
                # closed connection (cancellation propagation)
                log("client cancelled %s %s" % (self.command, rest))
            finally:
                if conn is not None:
                    conn.close()
            log("%s %s principal=%s status=%d %dms id=%s bev=%s"
                % (self.command, rest, decision.principal, resp.status,
                   int((time.monotonic() - started) * 1000),
                   self._request_id, self._beavernet_id))

        def _upstream_try(self, rest, body, injected_cap):
            """Ask upstream; when only the injected cap caused a KV-budget refusal,
            retry the same request with a smaller cap (the prefix cache makes the
            second prefill cheap). A 400 the client asked for is passed through."""
            current = body
            # bounded ladder, strictly decreasing: a retry may never raise a
            # cap the dynamic decision or the client already reduced
            caps = [injected_cap]
            for candidate in (max(injected_cap // 4, 256), 256):
                if candidate < caps[-1]:
                    caps.append(candidate)
            conn = resp = None
            for index, cap in enumerate(caps):
                if index:
                    payload = json.loads(current)
                    payload["max_tokens"] = cap
                    current = json.dumps(payload).encode()
                # set exactly one Content-Length: drop every client-supplied one
                # (header case varies) and use the length of the body actually
                # sent, which differs from the client's when a cap was injected
                headers = {k: v for k, v in self._strip_internal_headers(dict(self.headers)).items()
                           if k.lower() != "content-length"}
                headers["content-length"] = str(len(current)) if current is not None else "0"
                conn, resp = upstream.exchange(self.command, rest, headers, current)
                if resp.status != 400 or not injected_cap or cap == caps[-1]:
                    self._injected_cap = cap
                    return conn, resp
                refused = resp.read()
                conn.close()
                if not budget_error(refused):
                    self._injected_cap = cap
                    log("upstream refusal passed through %s %s status=400 id=%s bev=%s"
                        % (self.command, rest, self._request_id, self._beavernet_id))
                    return None, RefusalResponse(refused)
            return conn, resp

        def do_GET(self):
            self._route()

        def do_HEAD(self):
            self._route()

        def do_POST(self):
            self._route()

        def do_PUT(self):
            self._route()

        def do_DELETE(self):
            self._route()

        def do_OPTIONS(self):
            self._route()

    return Handler


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="AI-Buddy minimal inference adapter (task 14a)")
    parser.add_argument("--listen-host", default="127.0.0.1",
                        help="bind address; keep on loopback unless a trusted gateway is configured")
    parser.add_argument("--listen-port", type=int, default=8886)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=8889)
    parser.add_argument("--prefix", default="/llm",
                        help="gateway route prefix to strip; both prefixed and bare paths are accepted")
    parser.add_argument("--trusted-gateway", default="",
                        help="source IP whose X-AI-Buddy-* headers are trusted; empty = protected endpoints reject all")
    parser.add_argument("--gateway-secret-file", default="",
                        help="file with the shared secret the trusted gateway must present in "
                             "X-AI-Buddy-Gateway-Auth (empty = source-IP check only)")
    parser.add_argument("--required-privilege", default="",
                        help="privilege that must be present in X-AI-Buddy-Privileges (empty = not required)")
    parser.add_argument("--max-connections", type=int, default=16,
                        help="maximum number of concurrently processed requests; excess requests get 503")
    parser.add_argument("--max-tokens", type=int, default=2048,
                        help="output cap injected when the request has none (0: never inject); "
                             "static mode only -- dynamic modes use the --budget-* options")
    parser.add_argument("--budget-mode", choices=("static", "fill", "cap"),
                        default="static",
                        help="static: legacy --max-tokens injection; fill/cap: dynamic "
                             "KV-based budgeting via kv_budget (fill replaces missing or "
                             "invalid limits, cap additionally lowers client limits that "
                             "cannot fit the estimated budget)")
    parser.add_argument("--budget-ceiling", type=int, default=-1,
                        help="positive: cap every effective output budget; -1: no additional "
                             "static ceiling (the KV budget still applies)")
    parser.add_argument("--budget-margin", type=int, default=1024,
                        help="safety margin subtracted from the available KV room")
    parser.add_argument("--budget-fallback", type=int, default=4096,
                        help="static budget used when live metrics are unavailable or too old")
    parser.add_argument("--budget-preferred-min", type=int, default=4096,
                        help="diagnostic-only preferred minimum; reported but never enforced")
    parser.add_argument("--budget-ttl", type=float, default=2.0,
                        help="cache TTL for the metric snapshots used in budget decisions")
    parser.add_argument("--budget-max-age", type=float, default=10.0,
                        help="snapshots older than this are never used for decisions")
    parser.add_argument("--budget-metrics-timeout", type=float, default=2.0,
                        help="short, separate socket timeout for /metrics fetches")
    parser.add_argument("--budget-wait-timeout", type=float, default=2.0,
                        help="bounded wait for a running metric fetch instead of a "
                             "redundant parallel query")
    parser.add_argument("--ctx", type=int, default=0,
                        help="context tokens to report in /props (0: derive from the upstream /metrics)")
    parser.add_argument("--ctx-fallback", type=int, default=65536,
                        help="context tokens to report when the upstream cannot be asked")
    parser.add_argument("--slots", type=int, default=1, help="max-batch reported as total_slots")
    parser.add_argument("--model", default="gemma-4-31b-g32", help="model id reported as alias")
    parser.add_argument("--model-path", default="/home/holu/models/gewell/gemma4-31b-g32",
                        help="model path reported in /props")
    parser.add_argument("--build-info", default="gewell (see build/gewell --version)")
    parser.add_argument("--vision", action="store_true", default=True)
    parser.add_argument("--no-vision", dest="vision", action="store_false")
    parser.add_argument("--audio", action="store_true", default=False)
    parser.add_argument("--tools", action="store_true", default=True)
    parser.add_argument("--no-tools", dest="tools", action="store_false")
    parser.add_argument("--system-prompt", default="",
                        help="inject this prompt server-side, inline or @file")
    parser.add_argument("--system-prompt-if-absent", action="store_true",
                        help="leave a conversation's own system prompt alone")
    parser.add_argument("--props-ttl", type=float, default=15.0)
    parser.add_argument("--upstream-timeout", type=float, default=120.0,
                        help="bounded socket timeout for upstream connect/response/body reads")
    parser.add_argument("--request-timeout", type=float, default=300.0,
                        help="bounded per-request timeout on the listen side")
    parser.add_argument("--max-body-bytes", type=int, default=32 * 1024 * 1024)
    return parser.parse_args(argv)


class AdapterServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # R51 (task 15b): ThreadingHTTPServer spawns one thread per connection and
    # the per-request semaphore (R46) does not bound thread creation — many
    # idle keep-alive connections would each pin a thread. Cap concurrent
    # connections before a thread is spawned and shed the overflow without one.
    max_connections = 16
    _conn_count = 0
    _conn_lock = threading.Lock()

    def process_request(self, request, client_address):
        with AdapterServer._conn_lock:
            if AdapterServer._conn_count >= self.max_connections:
                self._shed_connection(request)
                return
            AdapterServer._conn_count += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with AdapterServer._conn_lock:
                AdapterServer._conn_count -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with AdapterServer._conn_lock:
                AdapterServer._conn_count -= 1

    def _shed_connection(self, request):
        """Reject an overflow connection without spawning a thread. Best-effort
        minimal 503 (the small response is kernel-buffered, so the accept loop
        does not stall), then close."""
        # same message the per-request cap (R46) uses, so both layers of the
        # --max-connections limit answer identically
        body = error_body("too many concurrent connections", "server_overloaded", "server_error")
        try:
            request.settimeout(1.0)
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"content-type: application/json\r\n"
                b"content-length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"connection: close\r\n\r\n" + body)
        except OSError:
            pass
        finally:
            try:
                request.close()
            except OSError:
                pass


def main(argv=None):
    options = parse_args(argv)
    gateway_secret = load_gateway_secret(options.gateway_secret_file)
    # R50 (task 15b): a non-loopback bind is reachable beyond the local
    # machine, so the shared-secret second factor is mandatory. A missing or
    # empty secret aborts the start instead of silently downgrading to the
    # source-IP-only mode; loopback mock tests may still run without one.
    if not _is_loopback_host(options.listen_host) and not gateway_secret:
        sys.exit("refusing to start: --listen-host %r is not loopback; a "
                 "non-empty --gateway-secret-file is required for non-loopback "
                 "binds (task 15b R50)" % options.listen_host)
    upstream = Upstream(options.upstream_host, options.upstream_port, options.upstream_timeout)
    props = Props(upstream, options)
    system_prompt_text = load_system_prompt(options.system_prompt)
    handler = make_handler(options, upstream, props, system_prompt_text, gateway_secret)
    server = AdapterServer((options.listen_host, options.listen_port), handler)
    server.max_connections = max(1, options.max_connections)

    def shutdown(_signum, _frame):
        log("signal received, shutting down")
        # shutdown() must not run inside the signal handler's thread
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log("inference adapter listening on %s:%d (upstream %s:%d, trusted-gateway=%r, secret-auth=%s, max-connections=%d)"
        % (options.listen_host, options.listen_port, options.upstream_host, options.upstream_port,
           options.trusted_gateway, "on" if gateway_secret else "off", options.max_connections))
    server.serve_forever()
    server.server_close()


if __name__ == "__main__":
    main()