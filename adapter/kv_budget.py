#!/usr/bin/env python3
"""Dynamic KV-based output budgeting for gewell-style upstreams (task 15d.2a).

Standalone module: no HTTP handler, gateway, authentication or deployment
dependencies -- Python standard library only. It can be copied into another
proxy (e.g. the ZKRD fork) unchanged; the caller injects the metric fetcher.

Responsibilities are separated so each piece is independently testable:

1. ``KvSnapshot``               immutable point-in-time reading of the metrics
2. ``CapacityCache``            metric acquisition + thread-safe cache
3. ``estimate_prompt_tokens``   heuristic prompt size of a finished payload
4. ``decide_budget``            pure, deterministic budget computation
5. ``BudgetDecision``           structured result: effective budget + reason

The budget formula per request (derived from the ZKRD fork's heuristics,
measured 2026-12-04, corrected for review findings R61-R66):

    share = free_tokens // (running + 1)      conservative fair share (R63)
    room  = min(horizon, share)               horizon only when known
    cap   = room - prompt_tokens - margin
    cap   = min(cap, ceiling)                 only when ceiling > 0

``preferred_min`` (4096 by default) is diagnostic only: it is reported in the
decision but never enforced (R62). When no positive budget remains,
``decide_budget`` returns an error decision instead of inflating the cap; the
bounded upstream retry ladder stays the safety net for the remaining races
(R63). A genuinely exhausted pool (free tokens 0) is a controlled error,
never a fallback to the full context horizon (R61).

All engine constants below are specific to gemma4-31b-g32 with fp8 KV on a
24 GiB card. They are NOT universal gewell constants: a different model, KV
quantization or engine needs its own values or an explicit context config.
"""

import dataclasses
import json
import threading
import time

# ---------------------------------------------------------------------------
# engine constants: gemma4-31b-g32, fp8 KV, 24 GiB card (not universal)
# ---------------------------------------------------------------------------

LOCAL_RING_BYTES = 50 * 16 * 1024 * 2 * 272   # 425 MiB per execution (fp8)
GLOBAL_BYTES_PER_TOKEN = 26_240               # 10 full layers, 4 heads, fp8 rows
GLOBAL_PAGE_TOKENS = 256

METRIC_CAPACITY = "gewell:kv_cache_capacity_bytes"
METRIC_FREE = "gewell:kv_cache_free_bytes"
METRIC_USED = "gewell:kv_cache_used_bytes"
METRIC_BUDGET = "gewell:kv_budget_bytes"
METRIC_RUNNING = "vllm:num_requests_running"

# Pool metrics carry a tier label; only the gpu tier is the pool a request
# competes for. budget_bytes and running are unlabelled gauges.
GPU_TIER_METRICS = frozenset({METRIC_CAPACITY, METRIC_FREE, METRIC_USED})
GPU_TIER_MARKER = 'tier="gpu"'
_POOL_KEYS = {METRIC_CAPACITY: "capacity_bytes",
              METRIC_FREE: "free_bytes",
              METRIC_USED: "used_bytes"}
_PLAIN_KEYS = {METRIC_BUDGET: "budget_bytes",
               METRIC_RUNNING: "running"}

# ---------------------------------------------------------------------------
# estimation parameters (estimates, not guaranteed bounds; review finding R65)
# ---------------------------------------------------------------------------

CHARS_PER_TOKEN = 4.0
FRAMING_TOKENS_PER_MESSAGE = 12
IMAGE_TOKENS = 1120


def horizon_from_capacity(capacity_bytes):
    """Context horizon of one request derived from the GPU pool size.

    The per-request execution ring is reserved out of the pool first; the rest
    is made of GLOBAL_PAGE_TOKENS-token pages of GLOBAL_BYTES_PER_TOKEN each.
    Measured 2026-12-04: capacity 3_210_326_016 B -> 105_216 tokens, exactly
    the number gewell itself states in /props (n_ctx) and in its HTTP 400 text.
    Returns 0 for a missing or too-small capacity (caller must then treat the
    horizon as unknown, never as unlimited).
    """
    if not capacity_bytes or capacity_bytes <= 0:
        return 0
    usable = capacity_bytes - LOCAL_RING_BYTES
    if usable <= 0:
        return 0
    return (usable // GLOBAL_BYTES_PER_TOKEN) // GLOBAL_PAGE_TOKENS * GLOBAL_PAGE_TOKENS


def parse_metrics(text):
    """Parse a /metrics exposition into the KV numbers this module uses.

    Returns a dict with any of capacity_bytes / free_bytes / used_bytes /
    budget_bytes / running that were present. Absent metrics are simply not in
    the dict: that is how "missing" is told apart from a real zero (R61).
    Only the gpu tier counts for the pool metrics. Handles both labelled
    (``name{labels} value``) and bare (``name value``) exposition lines.
    """
    got = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        head = line.split("{", 1)[0].split()
        if not head:
            continue                    # not a metric line at all
        name = head[0]                  # the metric name is always first
        if name in _PLAIN_KEYS:
            key = _PLAIN_KEYS[name]
        elif name in _POOL_KEYS:
            if GPU_TIER_MARKER not in line:
                continue                # cpu/other tiers never pollute the pool
            key = _POOL_KEYS[name]
        else:
            continue
        try:
            got[key] = float(line.rsplit(" ", 1)[1])
        except (ValueError, IndexError):
            pass
    return got


# ---------------------------------------------------------------------------
# 1. immutable metric snapshot
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class KvSnapshot:
    """Immutable point-in-time reading of the upstream KV metrics.

    ``taken_at`` uses time.monotonic() (R64: a wall-clock jump must not make a
    snapshot look fresh or stale). ``metrics_present`` is True only when the
    exposition could actually be read and carried at least one known metric,
    so a snapshot can legitimately carry free_tokens == 0 (pool exhausted,
    R61) while a missing exposition yields no snapshot at all.
    """

    capacity_bytes: float = 0.0
    free_bytes: float = 0.0
    used_bytes: float = 0.0
    budget_bytes: float = 0.0
    running: int = 0
    metrics_present: bool = False
    taken_at: float = 0.0

    @property
    def horizon(self):
        """Context horizon in tokens; 0 when the capacity is unknown."""
        return horizon_from_capacity(int(self.capacity_bytes))

    @property
    def free_tokens(self):
        return int(self.free_bytes // GLOBAL_BYTES_PER_TOKEN)

    def age(self, now=None):
        return (time.monotonic() if now is None else now) - self.taken_at


# ---------------------------------------------------------------------------
# 2. metric acquisition and thread-safe cache
# ---------------------------------------------------------------------------

class CapacityCache:
    """Thread-safe, single-flight reader bound to exactly one upstream.

    The ``fetcher`` callable is supplied by the caller and must close over one
    upstream; it returns the raw /metrics exposition text or raises. There is
    no module-level cache instance (R66): one CapacityCache per upstream, and
    the caller owns its lifetime.

    ttl      how long a snapshot is reused for budget decisions
    max_age  a snapshot older than this is never used for decisions (R64);
             beyond it (or without any) snapshot() returns None and the
             caller falls back to static budgeting
    wait_timeout  how long a thread waits for a running fetch before giving
             up and using the last good snapshot (R66: bounded waits)

    Single-flight (R66): while one thread fetches, concurrent callers wait on
    the fetch instead of issuing redundant parallel queries; the fetch runs
    outside the state lock, and no lock is ever held across an inference.
    A failed refresh keeps the last good snapshot usable while it stays
    within max_age.
    """

    def __init__(self, fetcher, ttl=2.0, max_age=10.0, wait_timeout=2.0):
        self._fetcher = fetcher
        self._ttl = float(ttl)
        self._max_age = float(max_age)
        self._wait_timeout = float(wait_timeout)
        self._lock = threading.Lock()
        self._last = None            # last snapshot parsed from a real exposition
        self._fetching = False
        self._done = threading.Event()
        self._done.set()
        self.fetch_count = 0         # diagnostic: real fetches performed

    def snapshot(self):
        """Return a snapshot usable for budget decisions, or None.

        None means "no usable metrics" (never fetched, every fetch failed, or
        the only snapshots are older than max_age) -- the caller must then
        fall back to static budgeting (R64). A snapshot with free_tokens == 0
        is NOT None: an exhausted pool is a real state, not missing metrics
        (R61).
        """
        now = time.monotonic()
        with self._lock:
            snap = self._last
            if snap is not None and snap.metrics_present and snap.age(now) <= self._ttl:
                return snap
            if self._fetching:
                wait_for = self._done
                is_fetcher = False
            else:
                self._fetching = True
                self._done = wait_for = threading.Event()
                is_fetcher = True
        if is_fetcher:
            try:
                text = self._fetcher()
                got = parse_metrics(text) if text else {}
            except Exception:
                got = {}
            # Only store a snapshot when the free-pool metric was actually
            # readable: a partial exposition (capacity without free) must not
            # be mistaken for a real zero (R61). It counts as a failed
            # refresh, keeping the last good snapshot usable within max_age.
            if got and "free_bytes" in got:
                snap = KvSnapshot(
                    capacity_bytes=got.get("capacity_bytes", 0.0),
                    free_bytes=got.get("free_bytes", 0.0),
                    used_bytes=got.get("used_bytes", 0.0),
                    budget_bytes=got.get("budget_bytes", 0.0),
                    running=int(got.get("running", 0) or 0),
                    metrics_present=True,
                    taken_at=time.monotonic())
                with self._lock:
                    self.fetch_count += 1
                    self._last = snap
            with self._lock:
                self._fetching = False
                self._done.set()
        else:
            wait_for.wait(self._wait_timeout)
        with self._lock:
            snap = self._last
        if snap is None or not snap.metrics_present:
            return None
        return snap if snap.age() <= self._max_age else None

    def last_known_horizon(self):
        """Horizon of the last good snapshot, however old (0 when unknown).

        Used by the fallback path to respect a known context limit even when
        the live metrics are unavailable (R64).
        """
        with self._lock:
            snap = self._last
        return snap.horizon if snap is not None and snap.metrics_present else 0


# ---------------------------------------------------------------------------
# 3. prompt-size estimation
# ---------------------------------------------------------------------------

def estimate_prompt_tokens(payload):
    """Rough prompt size of an already finalized request payload (R65).

    Call this AFTER system-prompt injection and any other server-side request
    preparation so the estimate covers what is actually sent. The payload is
    never modified.

    Heuristic (calibrated 2026-12-04 on word text: about 1.0 token per word
    plus chat framing; plain prose runs chars/4):

    * every text content (string, or list part of type "text"): len/CHARS_PER_TOKEN
    * every message costs FRAMING_TOKENS_PER_MESSAGE regardless of role
    * every "image_url" part costs IMAGE_TOKENS; base64 image data is never
      counted as text (the URL string itself is not measured)
    * tool definitions, tool_choice and assistant tool_calls are measured as
      their JSON serialization (chars/CHARS_PER_TOKEN); tool results arrive as
      ordinary messages and are counted there

    These are estimation parameters, not guaranteed bounds (R65): an unusual
    tokenizer, heavy unicode or exotic content can shift the real prompt size
    in either direction. The bounded retry ladder and the upstream's own
    admission check remain the safety net.
    """
    if not isinstance(payload, dict):
        return 0
    messages = payload.get("messages")
    messages = messages if isinstance(messages, list) else []
    chars = 0
    images = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    chars += len(part.get("text") or "")
                elif ptype == "image_url":
                    images += 1         # never measure the (base64) URL string
                # other part types (audio, files) are not estimated here
        tool_calls = message.get("tool_calls")
        if tool_calls:
            try:
                chars += len(json.dumps(tool_calls))
            except (TypeError, ValueError):
                pass
    tool_json = 0
    for key in ("tools", "tool_choice"):
        value = payload.get(key)
        if value:
            try:
                tool_json += len(json.dumps(value))
            except (TypeError, ValueError):
                pass
    tokens = int(chars / CHARS_PER_TOKEN)
    tokens += FRAMING_TOKENS_PER_MESSAGE * len(messages)
    tokens += images * IMAGE_TOKENS
    tokens += int(tool_json / CHARS_PER_TOKEN)
    return tokens


# ---------------------------------------------------------------------------
# 4/5. pure budget decision and its structured result
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class BudgetDecision:
    """Structured outcome of decide_budget() for logging and the response.

    ``effective`` is the max_tokens value that will reach the upstream; it is
    0 when the body was left untouched. It is never null, negative or
    unlimited: an automatic decision either yields >= 1 or action "error".
    ``reason`` is a short machine-readable tag; ``below_preferred`` records
    the diagnostic-only preferred-minimum check (R62). No prompt or tool
    content is ever part of a decision.
    """

    mode: str                  # "fill" | "cap"
    action: str                # kept | filled | capped | fallback | error
    effective: int             # 0 when the body was not modified
    reason: str
    requested: object = None   # the client's raw max_tokens value (diagnostic)
    prompt_tokens: int = 0
    free_tokens: int = -1      # -1 when metrics are unavailable
    horizon: int = 0
    running: int = 0
    snapshot_age: float = -1.0
    preferred_min: int = 4096  # diagnostic only (R62), never enforced
    ceiling: int = -1
    margin: int = 1024
    below_preferred: bool = False

    def log_fields(self):
        """Compact, content-free key=value string for the request log."""
        return ("mode=%s action=%s requested=%r prompt~=%d free~=%d horizon=%d "
                "running=%d age=%.1fs eff=%d reason=%s below_preferred=%s"
                % (self.mode, self.action, self.requested, self.prompt_tokens,
                   self.free_tokens, self.horizon, self.running,
                   self.snapshot_age, self.effective, self.reason,
                   self.below_preferred))


def _decision(mode, action, reason, effective=0, **fields):
    return BudgetDecision(mode=mode, action=action, effective=effective,
                          reason=reason, **fields)


def decide_budget(body, mode, ceiling=-1, margin=1024, fallback=4096,
                  preferred_min=4096, snapshot=None, known_horizon=0):
    """Decide the output cap of a completion request. Pure and deterministic.

    Modes:
      fill -- replace missing/invalid client limits dynamically; a valid
              positive client limit is kept, subject to a positive ceiling
      cap  -- additionally lower a valid positive client limit that cannot
              fit the estimated budget (a client value is never raised)

    Semantics:
      max_tokens -1 (HyoAI's "unlimited") and a missing max_tokens both mean
      automatic budgeting. Invalid values (booleans, 0, negatives, strings,
      floats) are treated as automatic in a controlled way. A positive
      server-side ceiling caps the effective budget; ceiling <= 0 means no
      additional static ceiling, NOT an unlimited KV pool.

    Metrics: ``snapshot`` must be a fresh KvSnapshot (age within the cache's
    max_age) or None. ``known_horizon`` carries the last known context horizon
    (from an older snapshot or an explicit configuration) and is used only in
    the fallback path (R64).

    Returns (new_body, decision). new_body differs from body only when a cap
    was written into it; the effective cap is always >= 1 or the action is
    "error" (the caller then answers with a controlled HTTP error).
    """
    if mode not in ("fill", "cap"):
        raise ValueError("mode must be 'fill' or 'cap', got %r" % (mode,))
    base = {"mode": mode, "ceiling": ceiling, "margin": margin,
            "preferred_min": preferred_min}
    if not body:
        return body, _decision(**base, action="kept", reason="empty-body")
    try:
        payload = json.loads(body)
    except (ValueError, TypeError):
        return body, _decision(**base, action="kept", reason="unparseable-body")
    if not isinstance(payload, dict):
        return body, _decision(**base, action="kept", reason="non-object-body")

    raw = payload.get("max_tokens")
    # booleans are not valid integer limits even though bool is an int subclass
    client_value = (raw if isinstance(raw, int) and not isinstance(raw, bool)
                    and raw > 0 else None)

    # -- valid client limit in fill mode: keep, subject to a positive ceiling
    if client_value is not None and mode == "fill":
        if ceiling > 0 and client_value > ceiling:
            payload["max_tokens"] = ceiling
            return (json.dumps(payload).encode(),
                    _decision(**base, action="capped", effective=ceiling,
                              reason="ceiling", requested=raw,
                              prompt_tokens=estimate_prompt_tokens(payload)))
        return body, _decision(**base, action="kept", reason="client-limit",
                               requested=raw,
                               prompt_tokens=estimate_prompt_tokens(payload))

    prompt = estimate_prompt_tokens(payload)

    # -- metrics unavailable or too old: conservative static fallback (R64)
    if snapshot is None or not snapshot.metrics_present:
        horizon = known_horizon if known_horizon and known_horizon > 0 else 0
        common = dict(base, requested=raw, prompt_tokens=prompt,
                      free_tokens=-1, horizon=horizon, running=0,
                      snapshot_age=-1.0)
        if horizon and prompt >= horizon:
            # fundamentally too large a prompt: a known context limit rules it
            # out even without live metrics (R62 distinction)
            return body, _decision(**common, action="error",
                                   reason="prompt-too-large")
        effective = min(fallback, horizon) if horizon else fallback
        if client_value is not None:
            if mode == "cap" and client_value > effective:
                payload["max_tokens"] = effective
                return (json.dumps(payload).encode(),
                        _decision(**common, action="capped",
                                  effective=effective, reason="fallback-cap"))
            # an explicit (smaller) client limit is kept, never raised (R64)
            return body, _decision(**common, action="kept", reason="client-limit")
        payload["max_tokens"] = effective
        return (json.dumps(payload).encode(),
                _decision(**common, action="fallback", effective=effective,
                          reason="fallback-static"))

    # -- dynamic path: live metrics present
    horizon = snapshot.horizon
    free_tokens = snapshot.free_tokens
    common = dict(base, requested=raw, prompt_tokens=prompt,
                  free_tokens=free_tokens, horizon=horizon,
                  running=snapshot.running, snapshot_age=snapshot.age())

    if free_tokens <= 0:
        # R61: the pool is genuinely exhausted. Never fall back to the full
        # horizon and never treat this as missing metrics.
        reason = ("prompt-too-large" if horizon and prompt >= horizon
                  else "kv-pool-exhausted")
        return body, _decision(**common, action="error", reason=reason)

    # R63: conservative fair share. gewell's admission already reserves the
    # worst case of running requests, so this divisor double-counts on
    # purpose; it is a bounded estimate, not an atomic reservation. The
    # remaining race (concurrent arrivals sharing one running=0 snapshot) is
    # mitigated by the short cache TTL, single-flight and the retry ladder.
    share = free_tokens // max(1, snapshot.running + 1)
    if share <= 0:
        return body, _decision(**common, action="error", reason="kv-pool-exhausted")
    room = min(horizon, share) if horizon else share
    raw_cap = room - prompt - margin
    if raw_cap <= 0:
        # R62: no artificial bump to the preferred minimum. Distinguish a
        # temporary KV shortage from a fundamentally too large prompt.
        if horizon and prompt >= horizon:
            reason = "prompt-too-large"
        else:
            reason = "kv-budget-insufficient"
        return body, _decision(**common, action="error", reason=reason)

    effective = raw_cap
    if ceiling > 0:
        effective = min(effective, ceiling)
    below = effective < preferred_min   # diagnostic only, never enforced (R62)

    if client_value is not None:
        # mode == "cap": a client value is never raised; it is lowered only
        # when it cannot fit the estimated budget (instead of a gewell 400).
        if client_value <= effective:
            return body, _decision(**common, action="kept", reason="client-limit",
                                   below_preferred=below)
        effective = min(client_value, effective)
        payload["max_tokens"] = effective
        reason = "below-preferred-min" if below else "dynamic-cap"
        return (json.dumps(payload).encode(),
                _decision(**common, action="capped", effective=effective,
                          reason=reason, below_preferred=below))

    payload["max_tokens"] = effective
    reason = "below-preferred-min" if below else "dynamic-filled"
    return (json.dumps(payload).encode(),
            _decision(**common, action="filled", effective=effective,
                      reason=reason, below_preferred=below))
