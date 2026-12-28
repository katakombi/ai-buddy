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

    base  = free_tokens + reclaimable_tokens  R100: evictable idle cache
    base  = min(base, capacity_tokens)        clamped when capacity known
    share = base // (running + 1)             conservative fair share (R63)
    room  = min(horizon, share)               horizon only when known
    cap   = room - prompt_tokens - margin
    cap   = min(cap, ceiling)                 only when ceiling > 0

A missing or unreadable reclaimable metric stays 0, so the base then equals
the old free base (backward compatible).

R130 (shadow evaluation only): the native reserved-growth formula

    shadow_base = base - reserved_growth_tokens   reserved growth subtracted
    shadow_room = min(horizon, shadow_base)        instead of the R63 divisor
    shadow_cap = shadow_room - prompt_tokens - margin

is computed in parallel on the dynamic path and logged, but never applied:
the R100 formula above stays the only one that sets the effective budget.
``reserved_growth_bytes`` (gpu tier) is parsed separately and its presence
is distinguished from a real zero; an inconsistent reading (reserved growth
beyond free or capacity) marks the shadow as invalid, never the primary
decision. Reserved bytes are converted to tokens by rounding UP, so the
shadow is at least as conservative as the byte-exact reservation.

``preferred_min`` (4096 by default) is diagnostic only: it is reported in the
decision but never enforced (R62). When no positive budget remains,
``decide_budget`` returns an error decision instead of inflating the cap; the
bounded upstream retry ladder stays the safety net for the remaining races
(R63). A genuinely exhausted pool (free tokens 0) is a controlled error,
never a fallback to the full context horizon (R61).

Fallback (no usable metrics, R64, formula corrected by R67):

    remaining = horizon - prompt_tokens - margin    horizon only when known
    cap       = min(fallback, remaining), capped by a positive ceiling
    (a missing horizon is NOT an exhausted horizon; a non-positive remainder
     is a controlled prompt-too-large error, never a non-positive cap)

Metric validation (R68): non-finite (nan/inf) or negative metric values are
rejected as unreadable, contradictory pool metrics (free/used beyond capacity)
are a controlled failed reading, and no error path can wedge the cache.

Prompt estimation (R71) covers chat ``messages`` AND the classical
/v1/completions ``prompt`` field (string, string array, token-id array,
nested batch arrays). The decision's ``requested`` field is a privacy-safe
display of the client value (R72), never the raw payload.

All engine constants below are specific to gemma4-31b-g32 with fp8 KV on a
24 GiB card. They are NOT universal gewell constants: a different model, KV
quantization or engine needs its own values or an explicit context config.
"""

import dataclasses
import json
import math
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
METRIC_RECLAIMABLE = "gewell:kv_cache_reclaimable_bytes"
METRIC_RESERVED_GROWTH = "gewell:kv_cache_reserved_growth_bytes"
METRIC_BUDGET = "gewell:kv_budget_bytes"
METRIC_RUNNING = "vllm:num_requests_running"

# Pool metrics carry a tier label; only the gpu tier is the pool a request
# competes for. budget_bytes and running are unlabelled gauges.
GPU_TIER_METRICS = frozenset({METRIC_CAPACITY, METRIC_FREE, METRIC_USED,
                              METRIC_RECLAIMABLE, METRIC_RESERVED_GROWTH})
GPU_TIER_MARKER = 'tier="gpu"'
_POOL_KEYS = {METRIC_CAPACITY: "capacity_bytes",
              METRIC_FREE: "free_bytes",
              METRIC_USED: "used_bytes",
              METRIC_RECLAIMABLE: "reclaimable_bytes",
              METRIC_RESERVED_GROWTH: "reserved_growth_bytes"}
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
            value = float(line.rsplit(" ", 1)[1])
        except (ValueError, IndexError):
            continue
        # R68: float() also accepts nan/inf and negative numbers; an invalid
        # value is treated as missing (R61), never published as data
        if not math.isfinite(value) or value < 0:
            continue
        got[key] = value
    # R68: contradictory pool metrics (free or used beyond capacity) are a
    # controlled failed reading, not data
    capacity = got.get("capacity_bytes")
    if capacity is not None and any(got.get(k) is not None and got[k] > capacity
                                    for k in ("free_bytes", "used_bytes")):
        return {}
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
    reclaimable_bytes: float = 0.0
    reserved_growth_bytes: float = 0.0
    # R130: distinguishes a missing/invalid reserved-growth reading from a
    # real zero: "ok" | "missing" | "invalid" (reserved bytes beyond free
    # or capacity are inconsistent, never data)
    reserved_growth_status: str = "missing"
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

    @property
    def reclaimable_tokens(self):
        """Evictable idle cache blocks in tokens (R100); 0 when unreadable."""
        return int(self.reclaimable_bytes // GLOBAL_BYTES_PER_TOKEN)

    @property
    def reserved_tokens(self):
        """Reserved growth in tokens, rounded UP (R130, conservative).

        A partially covered page still reserves a whole page, so rounding
        up subtracts at least as many tokens as the byte-exact reservation
        covers; rounding down could over-admit the shadow budget. 0 when
        the metric is missing or invalid (status != "ok").
        """
        if self.reserved_growth_status != "ok":
            return 0
        return -(-int(self.reserved_growth_bytes) // GLOBAL_BYTES_PER_TOKEN)

    @property
    def capacity_tokens(self):
        """Physical pool size in tokens; 0 when the capacity is unknown."""
        if not self.capacity_bytes or self.capacity_bytes <= 0:
            return 0
        return int(self.capacity_bytes // GLOBAL_BYTES_PER_TOKEN)

    def age(self, now=None):
        return (time.monotonic() if now is None else now) - self.taken_at


# ---------------------------------------------------------------------------
# 2. metric acquisition and thread-safe cache
# ---------------------------------------------------------------------------

def _reserved_growth_status(got):
    """Classify the parsed reserved-growth reading (R130).

    "missing" when the metric was absent (or rejected as non-finite or
    negative by parse_metrics), "invalid" when the value contradicts the
    pool (reserved growth beyond free bytes or capacity -- reserved pages
    are drawn from the free pool, so this cannot be data), "ok" otherwise.
    Only the shadow formula uses the status; the primary path never does.
    """
    if "reserved_growth_bytes" not in got:
        return "missing"
    reserved = got["reserved_growth_bytes"]
    capacity = got.get("capacity_bytes")
    free = got.get("free_bytes")
    if (capacity is not None and reserved > capacity) or \
            (free is not None and reserved > free):
        return "invalid"
    return "ok"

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
            # R68: every step (fetch, parse, snapshot construction) is inside
            # the guard and the single-flight state is always reset in finally,
            # so no error path can wedge the cache or leave waiters hanging;
            # a failed refresh keeps the last good snapshot and a further
            # refresh stays possible.
            try:
                text = self._fetcher()
                got = parse_metrics(text) if text else {}
                # Only store a snapshot when the free-pool metric was actually
                # readable: a partial exposition (capacity without free) must
                # not be mistaken for a real zero (R61). It counts as a failed
                # refresh, keeping the last good snapshot usable within max_age.
                if got and "free_bytes" in got:
                    snap = KvSnapshot(
                        capacity_bytes=got.get("capacity_bytes", 0.0),
                        free_bytes=got.get("free_bytes", 0.0),
                        used_bytes=got.get("used_bytes", 0.0),
                        reclaimable_bytes=got.get("reclaimable_bytes", 0.0),
                        reserved_growth_bytes=got.get("reserved_growth_bytes",
                                                       0.0),
                        reserved_growth_status=_reserved_growth_status(got),
                        budget_bytes=got.get("budget_bytes", 0.0),
                        running=int(got.get("running", 0) or 0),
                        metrics_present=True,
                        taken_at=time.monotonic())
                    with self._lock:
                        self.fetch_count += 1
                        self._last = snap
            except Exception:
                pass
            finally:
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

def _count_prompt_value(value):
    """Chars/token count of a classical /v1/completions prompt value (R71).

    Supported shapes: a string, an array of strings, an array of token ids
    (one token each) and (batch) nested arrays of those. Unsupported shapes
    (objects, floats, null) contribute nothing -- documented, never raised.
    """
    if isinstance(value, str):
        return len(value), 0
    if isinstance(value, int) and not isinstance(value, bool):
        return 0, 1
    if isinstance(value, list):
        chars = 0
        tokens = 0
        for item in value:
            item_chars, item_tokens = _count_prompt_value(item)
            chars += item_chars
            tokens += item_tokens
        return chars, tokens
    return 0, 0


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
    * a classical /v1/completions "prompt" field (string, string array, token
      id array or nested batch arrays) is counted via _count_prompt_value
      (R71); unsupported prompt shapes contribute nothing

    Unexpected client datatypes (non-string text parts, non-list messages,
    objects as prompt) never raise: they are skipped or contribute nothing.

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
                    text = part.get("text")
                    if isinstance(text, str):
                        chars += len(text)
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
    prompt_chars, prompt_ids = _count_prompt_value(payload.get("prompt"))
    tokens += int(prompt_chars / CHARS_PER_TOKEN)
    tokens += prompt_ids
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
    # privacy-safe display of the client's max_tokens value (R72): a fixed
    # short category or a bounded numeric string, never the raw payload
    requested: str = "missing"
    prompt_tokens: int = 0
    free_tokens: int = -1      # -1 when metrics are unavailable
    reclaimable_tokens: int = 0
    base_tokens: int = -1      # old (free) and new (free+reclaimable) base
    horizon: int = 0
    running: int = 0
    snapshot_age: float = -1.0
    preferred_min: int = 4096  # diagnostic only (R62), never enforced
    ceiling: int = -1
    margin: int = 1024
    below_preferred: bool = False
    # R130 shadow evaluation (dynamic path only; never applied):
    # reserved_growth_bytes / reserved_tokens -1 when missing/invalid,
    # else the parsed value and its conservatively rounded-up token count
    reserved_growth_bytes: float = -1.0
    reserved_tokens: int = -1
    reserved_growth_status: str = "n/a"  # ok | missing | invalid | n/a
    # shadow_raw_cap is the unclamped shadow value (<= 0 = shadow error);
    # shadow_effective_cap applies the client value and ceiling like the
    # primary formula; both -1 when the metric is missing or invalid
    shadow_raw_cap: int = -1
    shadow_effective_cap: int = -1
    shadow_decision: str = "n/a"   # same | diff | rejected-admitted |
                                   # admitted-rejected | rejected-both |
                                   # missing | invalid | n/a

    def log_fields(self):
        """Compact, content-free key=value string for the request log."""
        admitted = "yes" if self.action != "error" else "no"
        if self.shadow_decision in ("same", "diff", "rejected-admitted"):
            shadow_admitted = "yes"
        elif self.shadow_decision in ("admitted-rejected", "rejected-both"):
            shadow_admitted = "no"
        else:  # missing | invalid | n/a: no hypothetical decision
            shadow_admitted = "n/a"
        return ("mode=%s action=%s requested=%s prompt~=%d free~=%d "
                "reclaim~=%d base~=%d horizon=%d running=%d age=%.1fs "
                "eff=%d reason=%s below_preferred=%s "
                "reserved_growth_bytes=%d reserved_tokens=%d "
                "shadow_raw_cap=%d shadow_effective_cap=%d shadow=%s "
                "admitted=%s shadow_admitted=%s"
                % (self.mode, self.action, self.requested, self.prompt_tokens,
                   self.free_tokens, self.reclaimable_tokens, self.base_tokens,
                   self.horizon, self.running, self.snapshot_age,
                   self.effective, self.reason, self.below_preferred,
                   int(self.reserved_growth_bytes), self.reserved_tokens,
                   self.shadow_raw_cap, self.shadow_effective_cap,
                   self.shadow_decision, admitted, shadow_admitted))


def _decision(mode, action, reason, effective=0, **fields):
    return BudgetDecision(mode=mode, action=action, effective=effective,
                          reason=reason, **fields)


def _sanitize_requested(value):
    """Privacy-safe display of a client max_tokens value (R72).

    Only validated numerics or fixed short categories reach a decision: an
    arbitrary client string, list or object must never reach the journal, and
    a huge integer must not produce a huge log line.
    """
    if value is None:
        return "missing"
    if isinstance(value, bool):
        return "invalid"
    if isinstance(value, int):
        if value == -1:
            return "auto"
        if value <= 0:
            return "invalid"
        if value <= 2_147_483_647:
            return str(value)
        return "out-of-range"
    return "invalid"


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
    max_age) or None. ``known_horizon`` carries the best known maximum context
    size (explicit configuration or last physical horizon): it caps the
    fallback budget (R64/R67) and the dynamic room (R69), keeping /props and
    the budget consistent. 0 means unknown, never unlimited.

    Returns (new_body, decision). new_body differs from body only when a cap
    was written into it; the effective cap is always >= 1 or the action is
    "error" (the caller then answers with a controlled HTTP error). Error
    reasons distinguish client faults (prompt-too-large -> HTTP 400) from
    transient resource states (kv-pool-exhausted, kv-budget-insufficient ->
    HTTP 503; task 15d.2b R73).

    R76 (task 15d.4): a prompt is permanently too large exactly when
    ``prompt_tokens + margin >= known maximum context`` -- the same test the
    metrics fallback applies (``remaining <= 0``). The classification is
    therefore identical whether or not live metrics are available, as long as
    the same maximum context limit is known. Boundary convention: a prompt
    whose estimate plus margin exactly equals the horizon is too large
    (zero remaining room).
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
                              reason="ceiling", requested=_sanitize_requested(raw),
                              prompt_tokens=estimate_prompt_tokens(payload)))
        return body, _decision(**base, action="kept", reason="client-limit",
                               requested=_sanitize_requested(raw),
                               prompt_tokens=estimate_prompt_tokens(payload))

    prompt = estimate_prompt_tokens(payload)

    # -- metrics unavailable or too old: conservative static fallback (R64)
    if snapshot is None or not snapshot.metrics_present:
        horizon = known_horizon if known_horizon and known_horizon > 0 else 0
        common = dict(base, requested=_sanitize_requested(raw),
                      prompt_tokens=prompt, free_tokens=-1,
                      reclaimable_tokens=0, base_tokens=-1, horizon=horizon,
                      running=0, snapshot_age=-1.0)
        if horizon:
            # R67: with a known context limit the fallback budget may not
            # exceed the remaining room after prompt and safety margin; a
            # missing horizon is NOT an exhausted horizon and stays a pure
            # static fallback
            remaining = horizon - prompt - margin
            if remaining <= 0:
                # fundamentally too large a prompt: a known context limit
                # rules it out even without live metrics (R62 distinction)
                return body, _decision(**common, action="error",
                                       reason="prompt-too-large")
            effective = min(fallback, remaining)
        else:
            effective = fallback
        if ceiling > 0:
            # R67: a positive server ceiling applies in the fallback too
            effective = min(effective, ceiling)
        if effective <= 0:
            # defensive: never hand a non-positive or unlimited cap onward
            return body, _decision(**common, action="error",
                                   reason="kv-budget-insufficient")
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
    if known_horizon and known_horizon > 0 and (not horizon or known_horizon < horizon):
        # R69: an explicit context configuration (or a smaller known physical
        # horizon) caps the dynamic room too, so the budget never allows a
        # larger context than /props reports
        horizon = known_horizon
    free_tokens = snapshot.free_tokens
    reclaimable_tokens = snapshot.reclaimable_tokens
    # R100: idle (reclaimable) cache blocks are evicted on demand by the
    # engine (allocate_gpu_releasing_idle), so the budget base is the free
    # pool plus the reclaimable pool. A missing metric stays 0 and keeps the
    # old base; the base is clamped to the physical capacity in tokens when
    # the capacity is known, so contradictory readings cannot inflate it.
    base_tokens = free_tokens + reclaimable_tokens
    capacity_tokens = snapshot.capacity_tokens
    if capacity_tokens:
        base_tokens = min(base_tokens, capacity_tokens)
    common = dict(base, requested=_sanitize_requested(raw),
                  prompt_tokens=prompt, free_tokens=free_tokens,
                  reclaimable_tokens=reclaimable_tokens,
                  base_tokens=base_tokens,
                  horizon=horizon, running=snapshot.running,
                  snapshot_age=snapshot.age())

    # R130 shadow evaluation (evaluation only, never applied): compute the
    # native reserved-growth raw cap in parallel to the R100 formula below.
    # shadow_raw <= 0 means the shadow errors; shadow_raw is None when the
    # reserved-growth metric is missing or invalid. The closure classifies
    # the primary/shadow outcome at every dynamic exit below.
    shadow_status = snapshot.reserved_growth_status
    if shadow_status == "ok":
        shadow_base = base_tokens - snapshot.reserved_tokens
        if shadow_base <= 0:
            shadow_raw = 0
        else:
            shadow_room = min(horizon, shadow_base) if horizon else shadow_base
            shadow_raw = shadow_room - prompt - margin
    else:
        shadow_raw = None

    def shadow_fields(action, effective):
        if shadow_status != "ok":
            return {"reserved_growth_bytes": -1.0, "reserved_tokens": -1,
                    "reserved_growth_status": shadow_status,
                    "shadow_raw_cap": -1, "shadow_effective_cap": -1,
                    "shadow_decision": shadow_status}
        if shadow_raw <= 0:
            return {"reserved_growth_bytes": snapshot.reserved_growth_bytes,
                    "reserved_tokens": snapshot.reserved_tokens,
                    "reserved_growth_status": shadow_status,
                    "shadow_raw_cap": shadow_raw,
                    "shadow_effective_cap": -1,
                    "shadow_decision": ("rejected-both" if action == "error"
                                        else "admitted-rejected")}
        shadow_effective = (min(client_value, shadow_raw)
                            if client_value is not None else shadow_raw)
        if ceiling > 0:
            shadow_effective = min(shadow_effective, ceiling)
        # effective == 0 for a kept client limit: compare the client value
        primary_applied = effective if effective else (client_value or 0)
        if action == "error":
            decision = "rejected-admitted"
        elif shadow_effective == primary_applied:
            decision = "same"
        else:
            decision = "diff"
        return {"reserved_growth_bytes": snapshot.reserved_growth_bytes,
                "reserved_tokens": snapshot.reserved_tokens,
                "reserved_growth_status": shadow_status,
                "shadow_raw_cap": shadow_raw,
                "shadow_effective_cap": shadow_effective,
                "shadow_decision": decision}

    if base_tokens <= 0:
        # R61: the pool is genuinely exhausted (nothing free and nothing
        # reclaimable). Never fall back to the full horizon and never treat
        # this as missing metrics.
        # R76: the permanent-shortage test is identical to the fallback's
        # (prompt + margin >= horizon), so the 400-vs-503 classification
        # never depends on whether live metrics happen to be available.
        reason = ("prompt-too-large" if horizon and prompt + margin >= horizon
                  else "kv-pool-exhausted")
        return body, _decision(**common, action="error", reason=reason,
                               **shadow_fields("error", 0))

    # R63: conservative fair share. gewell's admission already reserves the
    # worst case of running requests, so this divisor double-counts on
    # purpose; it is a bounded estimate, not an atomic reservation. The
    # remaining race (concurrent arrivals sharing one running=0 snapshot) is
    # mitigated by the short cache TTL, single-flight and the retry ladder.
    # R100: the share is computed over the reclaimable-aware base.
    share = base_tokens // max(1, snapshot.running + 1)
    if share <= 0:
        return body, _decision(**common, action="error",
                               reason="kv-pool-exhausted",
                               **shadow_fields("error", 0))
    room = min(horizon, share) if horizon else share
    raw_cap = room - prompt - margin
    if raw_cap <= 0:
        # R62: no artificial bump to the preferred minimum. Distinguish a
        # temporary KV shortage from a fundamentally too large prompt.
        # R76: prompt + margin >= horizon (the same test the fallback uses)
        # marks a permanent context shortage (HTTP 400); anything else is a
        # transient shortage (HTTP 503).
        if horizon and prompt + margin >= horizon:
            reason = "prompt-too-large"
        else:
            reason = "kv-budget-insufficient"
        return body, _decision(**common, action="error", reason=reason,
                               **shadow_fields("error", 0))

    effective = raw_cap
    if ceiling > 0:
        effective = min(effective, ceiling)
    below = effective < preferred_min   # diagnostic only, never enforced (R62)

    if client_value is not None:
        # mode == "cap": a client value is never raised; it is lowered only
        # when it cannot fit the estimated budget (instead of a gewell 400).
        if client_value <= effective:
            return body, _decision(**common, action="kept", reason="client-limit",
                                   below_preferred=below,
                                   **shadow_fields("kept", 0))
        effective = min(client_value, effective)
        payload["max_tokens"] = effective
        reason = "below-preferred-min" if below else "dynamic-cap"
        return (json.dumps(payload).encode(),
                _decision(**common, action="capped", effective=effective,
                          reason=reason, below_preferred=below,
                          **shadow_fields("capped", effective)))

    payload["max_tokens"] = effective
    reason = "below-preferred-min" if below else "dynamic-filled"
    return (json.dumps(payload).encode(),
            _decision(**common, action="filled", effective=effective,
                      reason=reason, below_preferred=below,
                      **shadow_fields("filled", effective)))
