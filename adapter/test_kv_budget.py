#!/usr/bin/env python3
"""Tests for the dynamic KV-based output budget module (task 15d.2a).

Deterministic unit tests for the pure budget computation plus thread-safety
and cache-behaviour tests with fake fetchers. Run from the adapter directory:

    python3 -m unittest test_kv_budget -v
"""

import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kv_budget as kb  # noqa: E402  (unit-tested pure functions)

# The measured pool of the production/staging gewell instance:
# capacity 3_210_326_016 B -> horizon 105_216 tokens (gewell's own n_ctx).
CAPACITY_BYTES = 3_210_326_016
HORIZON_TOKENS = 105_216
FREE_TOKENS = 74_073
FREE_BYTES = FREE_TOKENS * kb.GLOBAL_BYTES_PER_TOKEN


def make_body(messages=None, **extra):
    payload = {"model": "gemma-4-31b-g32",
               "messages": messages if messages is not None
               else [{"role": "user", "content": "Hi"}]}
    payload.update(extra)
    return json.dumps(payload).encode()


def make_snapshot(free_bytes=FREE_BYTES, capacity_bytes=CAPACITY_BYTES,
                  running=0, metrics_present=True, age=0.0,
                  reserved_growth_bytes=0.0, reserved_growth_status="ok"):
    return kb.KvSnapshot(capacity_bytes=capacity_bytes, free_bytes=free_bytes,
                         used_bytes=0.0,
                         reserved_growth_bytes=reserved_growth_bytes,
                         reserved_growth_status=reserved_growth_status,
                         budget_bytes=0.0, running=running,
                         metrics_present=metrics_present,
                         taken_at=time.monotonic() - age)


def sent_cap(body, decision):
    """The max_tokens value actually written into the returned body."""
    if decision.effective == 0:
        return None
    return json.loads(body).get("max_tokens")


class HorizonTests(unittest.TestCase):
    def test_known_capacity_gives_known_horizon(self):
        self.assertEqual(kb.horizon_from_capacity(CAPACITY_BYTES), HORIZON_TOKENS)

    def test_missing_or_small_capacity_gives_zero(self):
        self.assertEqual(kb.horizon_from_capacity(0), 0)
        self.assertEqual(kb.horizon_from_capacity(None), 0)
        self.assertEqual(kb.horizon_from_capacity(kb.LOCAL_RING_BYTES), 0)
        self.assertEqual(kb.horizon_from_capacity(kb.LOCAL_RING_BYTES - 1), 0)

    def test_snapshot_horizon_and_free_tokens(self):
        snap = make_snapshot()
        self.assertEqual(snap.horizon, HORIZON_TOKENS)
        self.assertEqual(snap.free_tokens, FREE_TOKENS)


class ParseMetricsTests(unittest.TestCase):
    def test_gpu_tier_only_and_bare_gauges(self):
        text = "\n".join([
            "# comment line",
            'gewell:kv_cache_capacity_bytes{tier="gpu"} 3210326016',
            'gewell:kv_cache_capacity_bytes{tier="cpu"} 99999999999',
            'gewell:kv_cache_free_bytes{tier="gpu"} 1943675520',
            'gewell:kv_cache_free_bytes{tier="cpu"} 88888888888',
            'gewell:kv_cache_used_bytes{tier="gpu"} 1266650496',
            'gewell:kv_budget_bytes 2147483648',
            'vllm:num_requests_running 2',
            'gewell:some_other_metric 5',
            'malformed line without value',
        ])
        got = kb.parse_metrics(text)
        self.assertEqual(got["capacity_bytes"], 3210326016.0)   # gpu tier only
        self.assertEqual(got["free_bytes"], 1943675520.0)
        self.assertEqual(got["used_bytes"], 1266650496.0)
        self.assertEqual(got["budget_bytes"], 2147483648.0)
        self.assertEqual(got["running"], 2.0)                   # bare gauge parsed
        self.assertNotIn("some_other_metric", got)

    def test_absent_metrics_are_not_zeros(self):
        # R61: "missing" must stay distinguishable from a real zero
        got = kb.parse_metrics('vllm:num_requests_running 0')
        self.assertIn("running", got)
        self.assertNotIn("free_bytes", got)
        self.assertNotIn("capacity_bytes", got)


class EstimatePromptTests(unittest.TestCase):
    def test_framing_per_message_and_text_chars(self):
        payload = {"messages": [{"role": "system", "content": "You are a buddy."},
                                {"role": "user", "content": "Hi"}]}
        # 17 + 2 chars -> int(19/4) = 4, plus 2 messages * 12 framing
        self.assertEqual(kb.estimate_prompt_tokens(payload), 4 + 24)

    def test_payload_is_never_modified(self):
        payload = {"messages": [{"role": "user", "content": "Hi"}],
                   "tools": [{"type": "function", "function": {"name": "f"}}]}
        before = json.dumps(payload, sort_keys=True)
        kb.estimate_prompt_tokens(payload)
        self.assertEqual(json.dumps(payload, sort_keys=True), before)

    def test_tool_definitions_and_tool_calls_counted(self):
        base = {"messages": [{"role": "user", "content": "Hi"}]}
        without = kb.estimate_prompt_tokens(base)
        with_tools = dict(base, tools=[{"type": "function",
                                        "function": {"name": "current_time",
                                                     "description": "x" * 400}}])
        with_call = {"messages": [
            {"role": "assistant", "tool_calls": [
                {"type": "function", "function": {"name": "f", "arguments": "{}"}}]},
            {"role": "tool", "content": "result text"}]}
        self.assertGreater(kb.estimate_prompt_tokens(with_tools), without)
        self.assertGreater(kb.estimate_prompt_tokens(with_call),
                           kb.estimate_prompt_tokens({"messages": []}))

    def test_image_costs_fixed_tokens_not_base64_length(self):
        big_url = "data:image/png;base64," + "A" * 200_000
        payload = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "What is this?"},
            {"type": "image_url", "image_url": {"url": big_url}}]}]}
        # 14 chars -> 3, one message -> 12, one image -> 1120; the 200k-char
        # base64 blob must NOT be counted as text
        self.assertEqual(kb.estimate_prompt_tokens(payload), 3 + 12 + kb.IMAGE_TOKENS)

    def test_multimodal_text_parts_counted(self):
        payload = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "alpha"},
            {"type": "text", "text": "beta"}]}]}
        # 9 chars -> 2, one message -> 12
        self.assertEqual(kb.estimate_prompt_tokens(payload), 2 + 12)

    def test_non_dict_payload_is_zero(self):
        self.assertEqual(kb.estimate_prompt_tokens(None), 0)
        self.assertEqual(kb.estimate_prompt_tokens([1, 2]), 0)


class DecideBudgetFillModeTests(unittest.TestCase):
    def test_missing_limit_filled_dynamically(self):
        body, decision = kb.decide_budget(make_body(), "fill",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "filled")
        self.assertEqual(decision.effective, FREE_TOKENS - 12 - 1024)
        self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 1024)
        self.assertEqual(decision.reason, "dynamic-filled")
        self.assertFalse(decision.below_preferred)

    def test_minus_one_is_automatic(self):
        # HyoAI spells "unlimited" as -1; it must be budgeted, never forwarded
        body, decision = kb.decide_budget(make_body(max_tokens=-1), "fill",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "filled")
        self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 1024)

    def test_explicit_positive_limit_kept(self):
        body, decision = kb.decide_budget(make_body(max_tokens=512), "fill",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "kept")
        self.assertEqual(decision.effective, 0)
        self.assertEqual(json.loads(body)["max_tokens"], 512)   # untouched

    def test_positive_ceiling_caps_effective_budget(self):
        body, decision = kb.decide_budget(make_body(), "fill", ceiling=1024,
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "filled")
        self.assertEqual(sent_cap(body, decision), 1024)

    def test_positive_ceiling_caps_client_limit_in_fill_mode(self):
        body, decision = kb.decide_budget(make_body(max_tokens=200_000), "fill",
                                          ceiling=1024, snapshot=make_snapshot())
        self.assertEqual(decision.action, "capped")
        self.assertEqual(sent_cap(body, decision), 1024)
        self.assertEqual(decision.reason, "ceiling")

    def test_ceiling_minus_one_is_not_unlimited_kv(self):
        # ceiling <= 0 removes the static ceiling, not the KV budget: the
        # dynamic room still bounds the decision
        body, decision = kb.decide_budget(make_body(), "fill", ceiling=-1,
                                          snapshot=make_snapshot())
        self.assertLess(sent_cap(body, decision), 200_000)
        self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 1024)

    def test_margin_is_applied(self):
        body, decision = kb.decide_budget(make_body(), "fill", margin=2048,
                                          snapshot=make_snapshot())
        self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 2048)


class DecideBudgetCapModeTests(unittest.TestCase):
    def test_large_client_limit_capped_to_budget(self):
        body, decision = kb.decide_budget(make_body(max_tokens=200_000), "cap",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "capped")
        self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 1024)

    def test_small_client_limit_never_raised(self):
        body, decision = kb.decide_budget(make_body(max_tokens=512), "cap",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "kept")
        self.assertEqual(decision.effective, 0)
        self.assertEqual(json.loads(body)["max_tokens"], 512)

    def test_client_limit_within_budget_kept(self):
        body, decision = kb.decide_budget(make_body(max_tokens=50_000), "cap",
                                          snapshot=make_snapshot())
        self.assertEqual(decision.action, "kept")
        self.assertEqual(json.loads(body)["max_tokens"], 50_000)


class InvalidValueTests(unittest.TestCase):
    def test_boolean_is_not_a_valid_limit(self):
        # bool is an int subclass but must not pass as a valid limit
        for value in (True, False):
            body, decision = kb.decide_budget(make_body(max_tokens=value), "fill",
                                              snapshot=make_snapshot())
            self.assertEqual(decision.action, "filled", value)
            self.assertGreaterEqual(sent_cap(body, decision), 1)

    def test_invalid_values_treated_as_automatic(self):
        for value in (0, -5, "2048", 2048.5, None):
            with self.subTest(max_tokens=value):
                body, decision = kb.decide_budget(make_body(max_tokens=value),
                                                  "fill", snapshot=make_snapshot())
                self.assertEqual(decision.action, "filled", value)
                self.assertEqual(sent_cap(body, decision), FREE_TOKENS - 12 - 1024)

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            kb.decide_budget(make_body(), "static", snapshot=make_snapshot())

    def test_empty_and_unparseable_bodies_kept(self):
        for raw in (b"", b"not json", b"[1, 2]", b'"text"'):
            body, decision = kb.decide_budget(raw, "fill", snapshot=make_snapshot())
            self.assertEqual(decision.action, "kept")
            self.assertEqual(decision.effective, 0)
            self.assertEqual(body, raw)


class R61ExhaustedPoolTests(unittest.TestCase):
    def test_zero_free_kv_is_error_not_horizon_fallback(self):
        # a genuinely exhausted pool must NOT fall back to the full horizon
        body, decision = kb.decide_budget(
            make_body(), "fill",
            snapshot=make_snapshot(free_bytes=0))
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-pool-exhausted")
        self.assertLess(decision.effective, 1)

    def test_tiny_free_below_one_token_is_exhausted(self):
        body, decision = kb.decide_budget(
            make_body(), "fill",
            snapshot=make_snapshot(free_bytes=kb.GLOBAL_BYTES_PER_TOKEN - 1))
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-pool-exhausted")

    def test_exhausted_pool_with_huge_prompt_reports_prompt_too_large(self):
        huge = "x" * (HORIZON_TOKENS * 4)
        body, decision = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": huge}]), "fill",
            snapshot=make_snapshot(free_bytes=0))
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "prompt-too-large")


class R62MinimumBudgetTests(unittest.TestCase):
    def test_budget_below_preferred_min_is_not_enforced(self):
        # 5000 free tokens -> room 5000 - 12 - 1024 = 3964 < preferred 4096:
        # the decision keeps 3964 and only records the diagnostic flag
        body, decision = kb.decide_budget(
            make_body(), "fill",
            snapshot=make_snapshot(free_bytes=5000 * kb.GLOBAL_BYTES_PER_TOKEN))
        self.assertEqual(decision.action, "filled")
        self.assertEqual(sent_cap(body, decision), 3964)
        self.assertTrue(decision.below_preferred)
        self.assertEqual(decision.preferred_min, 4096)

    def test_no_positive_budget_yields_controlled_error(self):
        # 1000 free tokens -> room 1000 - 12 - 1024 < 0: controlled error,
        # never a silent bump to 4096
        body, decision = kb.decide_budget(
            make_body(), "fill",
            snapshot=make_snapshot(free_bytes=1000 * kb.GLOBAL_BYTES_PER_TOKEN))
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-budget-insufficient")

    def test_prompt_too_large_vs_temporary_shortage_distinguished(self):
        # prompt fits the horizon but the free share is too small: a
        # temporary KV shortage, not a fundamental prompt problem
        body, decision = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": "x" * 40_000}]),
            "fill",
            snapshot=make_snapshot(free_bytes=2000 * kb.GLOBAL_BYTES_PER_TOKEN))
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-budget-insufficient")
        # the same prompt against a full horizon would be fine
        body2, decision2 = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": "x" * 40_000}]),
            "fill", snapshot=make_snapshot())
        self.assertEqual(decision2.action, "filled")


class R63ParallelSplitTests(unittest.TestCase):
    def test_conservative_share_divisor(self):
        # share = free // (running + 1): running 3 -> a quarter of the pool
        snap = make_snapshot(running=3)
        body, decision = kb.decide_budget(make_body(), "fill", snapshot=snap)
        self.assertEqual(decision.running, 3)
        self.assertEqual(decision.effective, FREE_TOKENS // 4 - 12 - 1024)

    def test_share_rounding_to_zero_is_exhausted(self):
        # fewer free tokens than participants: every share rounds to 0
        snap = kb.KvSnapshot(capacity_bytes=CAPACITY_BYTES,
                             free_bytes=2 * kb.GLOBAL_BYTES_PER_TOKEN,
                             running=5, metrics_present=True,
                             taken_at=time.monotonic())
        body, decision = kb.decide_budget(make_body(), "fill", snapshot=snap)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-pool-exhausted")

    def test_parallel_decisions_are_consistent(self):
        cache = kb.CapacityCache(lambda: self._exposition(), ttl=2.0,
                                 max_age=10.0, wait_timeout=2.0)
        results = []
        errors = []

        def run():
            try:
                snap = cache.snapshot()
                body, decision = kb.decide_budget(make_body(), "cap",
                                                  snapshot=snap)
                results.append(decision)
            except Exception as exc:            # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        for decision in results:
            self.assertEqual(decision.action, "filled")
            self.assertEqual(decision.effective, FREE_TOKENS - 12 - 1024)

    @staticmethod
    def _exposition():
        return ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'vllm:num_requests_running 0\n' % (CAPACITY_BYTES, FREE_BYTES))


class R64FallbackTests(unittest.TestCase):
    def test_missing_metrics_fall_back_to_static_budget(self):
        body, decision = kb.decide_budget(make_body(), "fill", snapshot=None)
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), 4096)
        self.assertEqual(decision.free_tokens, -1)
        self.assertEqual(decision.snapshot_age, -1.0)

    def test_fallback_respects_known_horizon(self):
        # R67: the fallback budget is min(fallback, horizon - prompt - margin),
        # not min(fallback, horizon): 2048 - 12 - 1024 = 1012
        body, decision = kb.decide_budget(make_body(), "fill", known_horizon=2048,
                                          snapshot=None)
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), 1012)

    def test_fallback_keeps_explicit_smaller_client_limit(self):
        body, decision = kb.decide_budget(make_body(max_tokens=512), "cap",
                                          snapshot=None)
        self.assertEqual(decision.action, "kept")
        self.assertEqual(json.loads(body)["max_tokens"], 512)

    def test_fallback_caps_large_client_limit(self):
        # R67: with known horizon 2048 the fallback budget is
        # min(fallback, horizon - prompt - margin) = 1012, and a large client
        # limit is capped to it in cap mode
        body, decision = kb.decide_budget(make_body(max_tokens=200_000), "cap",
                                          known_horizon=2048, snapshot=None)
        self.assertEqual(decision.action, "capped")
        self.assertEqual(sent_cap(body, decision), 1012)

    def test_fallback_prompt_over_known_horizon_is_error(self):
        huge = "x" * (8192 * 4)
        body, decision = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": huge}]), "fill",
            known_horizon=8192, snapshot=None)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "prompt-too-large")


class CapacityCacheTests(unittest.TestCase):
    def test_never_fetched_or_always_failing_is_none(self):
        cache = kb.CapacityCache(lambda: (_ for _ in ()).throw(OSError("down")),
                                 ttl=2.0, max_age=10.0)
        self.assertIsNone(cache.snapshot())
        self.assertEqual(cache.fetch_count, 0)
        self.assertEqual(cache.last_known_horizon(), 0)

    def test_successful_fetch_is_cached_until_ttl(self):
        calls = []

        def fetcher():
            calls.append(1)
            return CapacityCacheTests._exposition()

        cache = kb.CapacityCache(fetcher, ttl=0.2, max_age=10.0)
        snap = cache.snapshot()
        self.assertIsNotNone(snap)
        self.assertTrue(snap.metrics_present)
        cache.snapshot()
        cache.snapshot()
        self.assertEqual(len(calls), 1)          # served from cache

    def test_failed_refresh_keeps_last_good_within_max_age(self):
        state = {"fail": False}

        def fetcher():
            if state["fail"]:
                raise OSError("metrics endpoint gone")
            return CapacityCacheTests._exposition()

        cache = kb.CapacityCache(fetcher, ttl=0.01, max_age=10.0)
        self.assertIsNotNone(cache.snapshot())
        state["fail"] = True
        time.sleep(0.03)                          # ttl expired, fetch will fail
        snap = cache.snapshot()
        self.assertIsNotNone(snap)                # last good still within max_age
        self.assertEqual(cache.fetch_count, 1)

    def test_stale_snapshot_beyond_max_age_is_none(self):
        state = {"fail": False}

        def fetcher():
            if state["fail"]:
                raise OSError("down")
            return CapacityCacheTests._exposition()

        cache = kb.CapacityCache(fetcher, ttl=0.01, max_age=0.05)
        self.assertIsNotNone(cache.snapshot())
        state["fail"] = True
        time.sleep(0.09)                          # older than max_age
        self.assertIsNone(cache.snapshot())

    def test_empty_exposition_does_not_create_snapshot(self):
        cache = kb.CapacityCache(lambda: "# nothing here\n", ttl=2.0, max_age=10.0)
        self.assertIsNone(cache.snapshot())
        self.assertEqual(cache.last_known_horizon(), 0)

    def test_single_flight_avoids_redundant_fetches(self):
        def fetcher():
            time.sleep(0.3)
            return CapacityCacheTests._exposition()

        cache = kb.CapacityCache(fetcher, ttl=2.0, max_age=10.0, wait_timeout=2.0)
        results = []
        threads = [threading.Thread(target=lambda: results.append(cache.snapshot()))
                   for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(results), 4)
        for snap in results:
            self.assertIsNotNone(snap)
        self.assertEqual(cache.fetch_count, 1)   # one fetch served all four

    def test_wait_for_running_fetch_is_bounded(self):
        def fetcher():
            time.sleep(1.0)
            return CapacityCacheTests._exposition()

        cache = kb.CapacityCache(fetcher, ttl=2.0, max_age=10.0, wait_timeout=0.1)
        first = threading.Thread(target=cache.snapshot)
        first.start()
        time.sleep(0.05)                          # let the first fetch start
        started = time.monotonic()
        cache.snapshot()                          # waits at most ~0.1 s
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5)             # bounded, not the full 1.0 s
        first.join(timeout=5)

    @staticmethod
    def _exposition():
        return ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'vllm:num_requests_running 0\n' % (CAPACITY_BYTES, FREE_BYTES))


class SystemPromptIntegrationTests(unittest.TestCase):
    def test_estimate_covers_injected_system_prompt(self):
        # R65: the estimate must see the finalized payload, i.e. the body
        # AFTER the system prompt was injected
        payload = json.loads(make_body())
        without = kb.estimate_prompt_tokens(payload)
        payload["messages"] = [{"role": "system", "content": "You are a buddy."}] \
            + payload["messages"]
        with_prompt = kb.estimate_prompt_tokens(payload)
        self.assertEqual(with_prompt - without, 17 // 4 + 12)

    def test_decide_uses_final_body(self):
        # the caller passes the finalized body; a longer final prompt shrinks
        # the decision accordingly
        small, small_decision = kb.decide_budget(make_body(), "fill",
                                                 snapshot=make_snapshot())
        long_payload = json.loads(make_body())
        long_payload["messages"].append({"role": "user", "content": "x" * 40_000})
        long_body = json.dumps(long_payload).encode()
        long_, long_decision = kb.decide_budget(long_body, "fill",
                                                snapshot=make_snapshot())
        self.assertLess(long_decision.effective, small_decision.effective)
        # the extra message adds its 40k chars (chars/4) plus one framing block
        self.assertEqual(long_decision.prompt_tokens - small_decision.prompt_tokens,
                         40_000 // 4 + kb.FRAMING_TOKENS_PER_MESSAGE)


class R67FallbackFormulaTests(unittest.TestCase):
    """R67: the fallback budget respects the remaining context room."""

    def test_fallback_near_exhausted_context_limits_budget(self):
        # the review example: horizon 105216, prompt ~103000, margin 1024 --
        # the fallback may not exceed the remaining room (~1192), not 4096
        prompt = "x" * 412_000          # ~103000 estimated text tokens
        body, decision = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": prompt}]), "fill",
            known_horizon=HORIZON_TOKENS, snapshot=None)
        remaining = HORIZON_TOKENS - decision.prompt_tokens - 1024
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), remaining)
        self.assertLess(sent_cap(body, decision), 4096)

    def test_fallback_with_positive_ceiling(self):
        # R67: a positive server ceiling applies in the fallback too
        body, decision = kb.decide_budget(make_body(), "fill", ceiling=2048,
                                          snapshot=None)
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), 2048)

    def test_fallback_ceiling_combined_with_known_horizon(self):
        # remaining 48964 is above the 2048 ceiling: the ceiling wins
        body, decision = kb.decide_budget(make_body(), "cap", ceiling=2048,
                                          known_horizon=50_000, snapshot=None)
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), 2048)

    def test_fallback_non_positive_remaining_is_error(self):
        # horizon 5000, prompt ~4512, margin 1024 -> remaining is negative:
        # a controlled error, never a non-positive or unlimited cap
        prompt = "x" * 18_000
        body, decision = kb.decide_budget(
            make_body(messages=[{"role": "user", "content": prompt}]), "fill",
            known_horizon=5000, snapshot=None)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "prompt-too-large")
        self.assertEqual(decision.effective, 0)


class R68MetricValidationTests(unittest.TestCase):
    """R68: invalid metrics are rejected, never published, never wedge."""

    def test_nan_free_rejected(self):
        got = kb.parse_metrics('gewell:kv_cache_free_bytes{tier="gpu"} nan\n')
        self.assertNotIn("free_bytes", got)

    def test_inf_and_negative_values_rejected(self):
        for value in ("inf", "-inf", "-100"):
            got = kb.parse_metrics(
                'gewell:kv_cache_free_bytes{tier="gpu"} %s\n' % value)
            self.assertNotIn("free_bytes", got, value)
        self.assertNotIn("capacity_bytes", kb.parse_metrics(
            'gewell:kv_cache_capacity_bytes{tier="gpu"} -5\n'))
        self.assertNotIn("running", kb.parse_metrics(
            'vllm:num_requests_running -1\n'))
        self.assertNotIn("running", kb.parse_metrics(
            'vllm:num_requests_running nan\n'))

    def test_contradictory_metrics_rejected_as_whole(self):
        # free beyond capacity cannot be real data: controlled failed reading
        got = kb.parse_metrics(
            'gewell:kv_cache_capacity_bytes{tier="gpu"} 1000\n'
            'gewell:kv_cache_free_bytes{tier="gpu"} 2000\n')
        self.assertEqual(got, {})

    def test_valid_metrics_still_parse(self):
        got = kb.parse_metrics(
            'gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
            'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
            'vllm:num_requests_running 2\n' % (CAPACITY_BYTES, FREE_BYTES))
        self.assertEqual(got["capacity_bytes"], float(CAPACITY_BYTES))
        self.assertEqual(got["running"], 2.0)

    def test_cache_never_publishes_invalid_snapshot(self):
        # a nan free value must not become a usable snapshot (old behaviour
        # let NaN flow into the budget as if the pool were at the horizon)
        exposition = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                      'gewell:kv_cache_free_bytes{tier="gpu"} nan\n' % CAPACITY_BYTES)
        valid = (self._valid_exposition())
        state = {"text": exposition}
        cache = kb.CapacityCache(lambda: state["text"], ttl=0.0, max_age=10.0)
        self.assertIsNone(cache.snapshot())
        state["text"] = valid
        snap = cache.snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap.free_tokens, FREE_TOKENS)
        self.assertEqual(cache.fetch_count, 1)

    def test_cache_survives_invalid_running_gauge(self):
        # the old snapshot construction called int(nan) outside its guard and
        # wedged the cache permanently; now the invalid gauge is filtered
        exposition = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                      'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                      'vllm:num_requests_running nan\n' % (CAPACITY_BYTES, FREE_BYTES))
        cache = kb.CapacityCache(lambda: exposition, ttl=0.0, max_age=10.0)
        snap = cache.snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap.running, 0)
        self.assertEqual(snap.free_tokens, FREE_TOKENS)

    def test_cache_recovers_after_fetcher_exception(self):
        state = {"fail": True}

        def fetcher():
            if state["fail"]:
                raise OSError("metrics unavailable")
            return self._valid_exposition()

        cache = kb.CapacityCache(fetcher, ttl=0.0, max_age=10.0)
        self.assertIsNone(cache.snapshot())
        state["fail"] = False
        self.assertIsNotNone(cache.snapshot())
        self.assertEqual(cache.fetch_count, 1)

    def test_waiters_are_notified_on_fetch_error(self):
        # a waiting thread must return promptly when the fetch fails, not
        # after the full wait timeout
        def slow_failure():
            time.sleep(0.3)
            raise OSError("metrics unavailable")

        cache = kb.CapacityCache(slow_failure, ttl=0.0, max_age=10.0,
                                 wait_timeout=5.0)
        result = {}

        def waiter():
            result["snap"] = cache.snapshot()

        fetcher_thread = threading.Thread(target=cache.snapshot, daemon=True)
        waiter_thread = threading.Thread(target=waiter, daemon=True)
        fetcher_thread.start()
        time.sleep(0.05)
        waiter_thread.start()
        waiter_thread.join(timeout=3.0)
        self.assertFalse(waiter_thread.is_alive(), "waiter was not notified")
        self.assertIsNone(result.get("snap"))
        fetcher_thread.join(timeout=3.0)

    @staticmethod
    def _valid_exposition():
        return ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'vllm:num_requests_running 0\n' % (CAPACITY_BYTES, FREE_BYTES))


class R71PromptFormatTests(unittest.TestCase):
    """R71: classical completions prompts and broken payloads."""

    def test_completions_string_prompt(self):
        payload = {"model": "gemma-4-31b-g32", "prompt": "x" * 4000}
        self.assertEqual(kb.estimate_prompt_tokens(payload), 1000)

    def test_completions_token_id_list(self):
        payload = {"model": "gemma-4-31b-g32", "prompt": [1, 2, 3, 4, 5]}
        self.assertEqual(kb.estimate_prompt_tokens(payload), 5)

    def test_completions_nested_batch(self):
        payload = {"model": "gemma-4-31b-g32", "prompt": ["ab", [1, 2]]}
        self.assertEqual(kb.estimate_prompt_tokens(payload), 2)

    def test_unsupported_prompt_shapes_contribute_nothing(self):
        for prompt in ({"a": 1}, 5.5, None, True):
            payload = {"model": "gemma-4-31b-g32", "prompt": prompt}
            self.assertEqual(kb.estimate_prompt_tokens(payload), 0, repr(prompt))

    def test_prompt_and_messages_combined(self):
        payload = {"model": "gemma-4-31b-g32",
                   "messages": [{"role": "user", "content": "Hi"}],
                   "prompt": "x" * 400}
        # 100 prompt tokens + 12 framing for the one message
        self.assertEqual(kb.estimate_prompt_tokens(payload), 112)

    def test_broken_multimodal_text_part_does_not_raise(self):
        payload = {"messages": [{"role": "user",
                                 "content": [{"type": "text", "text": 123}]}]}
        # the broken text part contributes no chars; the message still costs
        # its framing block
        self.assertEqual(kb.estimate_prompt_tokens(payload),
                         kb.FRAMING_TOKENS_PER_MESSAGE)

    def test_non_list_messages_and_non_string_content_do_not_raise(self):
        self.assertEqual(kb.estimate_prompt_tokens({"messages": "oops"}), 0)
        self.assertEqual(kb.estimate_prompt_tokens(
            {"messages": [{"role": "user", "content": 5}]}),
            kb.FRAMING_TOKENS_PER_MESSAGE)
        self.assertEqual(kb.estimate_prompt_tokens(
            {"messages": [{"role": "user",
                           "content": [{"type": "image_url"}, "bare-string"]}]}),
            kb.IMAGE_TOKENS + kb.FRAMING_TOKENS_PER_MESSAGE)


class R72LogPrivacyTests(unittest.TestCase):
    """R72: only validated numerics or fixed categories reach the log."""

    def test_marker_string_never_appears_in_log(self):
        body = make_body(max_tokens="LEAK-MARKER-XYZ-123")
        _, decision = kb.decide_budget(body, "cap")
        self.assertNotIn("LEAK-MARKER-XYZ-123", decision.log_fields())
        self.assertEqual(decision.requested, "invalid")

    def test_list_payload_never_appears_in_log(self):
        body = make_body(max_tokens=["secret", "list"])
        _, decision = kb.decide_budget(body, "fill")
        self.assertNotIn("secret", decision.log_fields())
        self.assertEqual(decision.requested, "invalid")

    def test_huge_integer_log_line_stays_bounded(self):
        body = make_body(max_tokens=10 ** 4000)
        _, decision = kb.decide_budget(body, "cap")
        self.assertLess(len(decision.log_fields()), 500)
        self.assertEqual(decision.requested, "out-of-range")

    def test_categories_and_valid_numbers(self):
        cases = [(None, "missing"), (-1, "auto"), (True, "invalid"),
                 (0, "invalid"), (-5, "invalid"), (512, "512")]
        for value, expected in cases:
            body = make_body(**({} if value is None else {"max_tokens": value}))
            _, decision = kb.decide_budget(body, "fill")
            self.assertEqual(decision.requested, expected, repr(value))


class R69DynamicHorizonTests(unittest.TestCase):
    """R69: the known context limit caps the dynamic room as well."""

    def test_known_horizon_smaller_than_physical_caps_room(self):
        # physical horizon 105216, known limit 8192: room <= 8192
        _, decision = kb.decide_budget(make_body(), "cap", known_horizon=8192,
                                       snapshot=make_snapshot())
        self.assertEqual(decision.effective, 8192 - decision.prompt_tokens - 1024)

    def test_known_horizon_larger_than_physical_has_no_effect(self):
        # physical horizon 105216 with 74073 free tokens: share is the
        # effective yardstick, a larger known limit changes nothing
        _, decision = kb.decide_budget(make_body(), "cap", known_horizon=200_000,
                                       snapshot=make_snapshot())
        self.assertEqual(decision.effective, FREE_TOKENS - decision.prompt_tokens - 1024)


class R76ClassificationTests(unittest.TestCase):
    """R76: a permanent context shortage (HTTP 400) is classified identically
    with and without live metrics; a transient shortage stays HTTP 503."""

    HORIZON = 10_000
    MARGIN = 1_024
    # maximum admissible prompt estimate: HORIZON - MARGIN = 8_976

    @staticmethod
    def _body_for_prompt_tokens(tokens):
        # one message: prompt = int(chars / 4) + 12 framing tokens
        chars = (tokens - kb.FRAMING_TOKENS_PER_MESSAGE) * 4
        return make_body(messages=[{"role": "user", "content": "x" * chars}],
                         max_tokens=-1)

    def _assert_classified(self, tokens, expect_too_large):
        body = self._body_for_prompt_tokens(tokens)
        self.assertEqual(kb.estimate_prompt_tokens(json.loads(body)), tokens)
        # dynamic path with plenty of free KV room
        _, decision = kb.decide_budget(body, "cap", margin=self.MARGIN,
                                       snapshot=make_snapshot(
                                           free_bytes=50_000 * kb.GLOBAL_BYTES_PER_TOKEN),
                                       known_horizon=self.HORIZON)
        if expect_too_large:
            self.assertEqual(decision.action, "error")
            self.assertEqual(decision.reason, "prompt-too-large")
        else:
            self.assertNotEqual(decision.action, "error")
        # fallback path without metrics: identical classification
        _, decision = kb.decide_budget(body, "cap", margin=self.MARGIN,
                                       snapshot=None, known_horizon=self.HORIZON)
        if expect_too_large:
            self.assertEqual(decision.action, "error")
            self.assertEqual(decision.reason, "prompt-too-large")
        else:
            self.assertNotEqual(decision.action, "error")

    def test_below_boundary_is_not_permanent(self):
        self._assert_classified(self.HORIZON - self.MARGIN - 1, False)

    def test_on_boundary_is_permanent(self):
        self._assert_classified(self.HORIZON - self.MARGIN, True)

    def test_above_boundary_is_permanent(self):
        self._assert_classified(self.HORIZON - self.MARGIN + 1, True)

    def test_exhausted_pool_large_prompt_is_too_large(self):
        body = self._body_for_prompt_tokens(self.HORIZON - self.MARGIN)
        _, decision = kb.decide_budget(body, "cap", margin=self.MARGIN,
                                       snapshot=make_snapshot(free_bytes=0),
                                       known_horizon=self.HORIZON)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "prompt-too-large")

    def test_exhausted_pool_small_prompt_is_transient(self):
        body = self._body_for_prompt_tokens(5_000)
        _, decision = kb.decide_budget(body, "cap", margin=self.MARGIN,
                                       snapshot=make_snapshot(free_bytes=0),
                                       known_horizon=self.HORIZON)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-pool-exhausted")

    def test_transient_shortage_with_room_stays_insufficient(self):
        # the prompt fits the horizon but the current pool is too small
        body = self._body_for_prompt_tokens(5_000)
        _, decision = kb.decide_budget(body, "cap", margin=self.MARGIN,
                                       snapshot=make_snapshot(
                                           free_bytes=1_000 * kb.GLOBAL_BYTES_PER_TOKEN),
                                       known_horizon=self.HORIZON)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-budget-insufficient")


class R100ReclaimableBaseTests(unittest.TestCase):
    """Reclaimable-aware budget base (R100, task 0.1.0-KVRECLAIM)."""

    MARGIN = 1024
    PROMPT = 12   # one message "Hi": 2 chars / 4 + 12 framing tokens

    def snap(self, free_tokens, reclaim_tokens=0,
             capacity_bytes=CAPACITY_BYTES, running=0):
        return kb.KvSnapshot(
            capacity_bytes=capacity_bytes,
            free_bytes=free_tokens * kb.GLOBAL_BYTES_PER_TOKEN,
            used_bytes=0.0,
            reclaimable_bytes=reclaim_tokens * kb.GLOBAL_BYTES_PER_TOKEN,
            budget_bytes=0.0, running=running, metrics_present=True,
            taken_at=time.monotonic())

    def test_idle_cache_blocks_make_room_again(self):
        # free alone is too tight for the prompt, the idle cache covers it
        snap = self.snap(30247, 75000)
        body, decision = kb.decide_budget(make_body(), "fill",
                                          margin=self.MARGIN,
                                          snapshot=snap,
                                          known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision.action, "filled")
        self.assertEqual(decision.reason, "dynamic-filled")
        self.assertEqual(decision.effective,
                         HORIZON_TOKENS - self.PROMPT - self.MARGIN)
        self.assertEqual(sent_cap(body, decision), decision.effective)
        self.assertEqual(decision.free_tokens, 30247)
        self.assertEqual(decision.reclaimable_tokens, 75000)
        self.assertEqual(decision.base_tokens, 105247)

    def test_parallel_requests_still_share_the_base(self):
        snap = self.snap(30247, 75000, running=1)
        body, decision = kb.decide_budget(make_body(), "fill",
                                          margin=self.MARGIN,
                                          snapshot=snap,
                                          known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision.effective,
                         (105247 // 2) - self.PROMPT - self.MARGIN)
        snap2 = self.snap(30247, 75000, running=2)
        _, decision2 = kb.decide_budget(make_body(), "fill",
                                        margin=self.MARGIN,
                                        snapshot=snap2,
                                        known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision2.effective,
                         (105247 // 3) - self.PROMPT - self.MARGIN)

    def test_concurrent_decisions_on_one_snapshot(self):
        # two decisions reading the same snapshot do not reserve each other
        snap = self.snap(30247, 75000, running=1)
        first, _ = kb.decide_budget(make_body(), "fill", margin=self.MARGIN,
                                    snapshot=snap,
                                    known_horizon=HORIZON_TOKENS)
        second, decision = kb.decide_budget(make_body(), "fill",
                                            margin=self.MARGIN,
                                            snapshot=snap,
                                            known_horizon=HORIZON_TOKENS)
        self.assertEqual(sent_cap(first, _), sent_cap(second, decision))
        self.assertEqual(decision.effective,
                         (105247 // 2) - self.PROMPT - self.MARGIN)

    def test_missing_metric_keeps_the_old_base(self):
        text = "\n".join([
            'gewell:kv_cache_capacity_bytes{tier="gpu"} %d' % CAPACITY_BYTES,
            'gewell:kv_cache_free_bytes{tier="gpu"} %d'
            % (1000 * kb.GLOBAL_BYTES_PER_TOKEN),
        ])
        got = kb.parse_metrics(text)
        self.assertNotIn("reclaimable_bytes", got)
        snap = self.snap(1000)
        _, decision = kb.decide_budget(make_body(), "fill",
                                       margin=self.MARGIN, snapshot=snap,
                                       known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-budget-insufficient")
        self.assertEqual(decision.reclaimable_tokens, 0)
        self.assertEqual(decision.base_tokens, 1000)
        # the same request succeeds once the idle cache is counted
        snap_r = self.snap(1000, 75000)
        _, decision_r = kb.decide_budget(make_body(), "fill",
                                         margin=self.MARGIN, snapshot=snap_r,
                                         known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision_r.action, "filled")

    def test_invalid_reclaimable_metric_is_ignored(self):
        text = "\n".join([
            'gewell:kv_cache_capacity_bytes{tier="gpu"} %d' % CAPACITY_BYTES,
            'gewell:kv_cache_free_bytes{tier="gpu"} %d'
            % (1000 * kb.GLOBAL_BYTES_PER_TOKEN),
            'gewell:kv_cache_reclaimable_bytes{tier="gpu"} -5',
            'gewell:kv_cache_reclaimable_bytes{tier="gpu"} nan',
            'gewell:kv_cache_reclaimable_bytes{tier="gpu"} inf',
        ])
        got = kb.parse_metrics(text)
        self.assertNotIn("reclaimable_bytes", got)
        self.assertEqual(kb.KvSnapshot().reclaimable_tokens, 0)

    def test_base_is_clamped_to_the_physical_capacity(self):
        capacity = 4096 * kb.GLOBAL_BYTES_PER_TOKEN
        snap = self.snap(3000, 2000, capacity_bytes=capacity)
        self.assertEqual(snap.capacity_tokens, 4096)
        _, decision = kb.decide_budget(make_body(), "fill",
                                       margin=self.MARGIN, snapshot=snap,
                                       known_horizon=0)
        self.assertEqual(decision.base_tokens, 4096)
        self.assertEqual(decision.effective, 4096 - self.PROMPT - self.MARGIN)

    def test_exhaustion_needs_free_and_reclaimable_to_be_zero(self):
        _, decision = kb.decide_budget(make_body(), "fill",
                                       margin=self.MARGIN,
                                       snapshot=self.snap(0, 0),
                                       known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-pool-exhausted")
        _, decision_r = kb.decide_budget(make_body(), "fill",
                                         margin=self.MARGIN,
                                         snapshot=self.snap(0, 75000),
                                         known_horizon=HORIZON_TOKENS)
        self.assertEqual(decision_r.action, "filled")

    def test_log_line_carries_old_and_new_base(self):
        _, decision = kb.decide_budget(make_body(), "fill",
                                       margin=self.MARGIN,
                                       snapshot=self.snap(30247, 75000),
                                       known_horizon=HORIZON_TOKENS)
        fields = decision.log_fields()
        self.assertIn("free~=30247", fields)
        self.assertIn("reclaim~=75000", fields)
        self.assertIn("base~=105247", fields)
        _, fallback = kb.decide_budget(make_body(), "fill",
                                       margin=self.MARGIN, snapshot=None,
                                       known_horizon=HORIZON_TOKENS)
        self.assertIn("reclaim~=0", fallback.log_fields())
        self.assertIn("base~=-1", fallback.log_fields())

    def test_cache_stores_reclaimable_from_the_exposition(self):
        text = "\n".join([
            'gewell:kv_cache_capacity_bytes{tier="gpu"} %d' % CAPACITY_BYTES,
            'gewell:kv_cache_free_bytes{tier="gpu"} %d'
            % (30247 * kb.GLOBAL_BYTES_PER_TOKEN),
            'gewell:kv_cache_reclaimable_bytes{tier="gpu"} %d'
            % (75000 * kb.GLOBAL_BYTES_PER_TOKEN),
            'gewell:kv_cache_reclaimable_bytes{tier="cpu"} 99999999999',
        ])
        cache = kb.CapacityCache(fetcher=lambda: text)
        snap = cache.snapshot()
        self.assertEqual(snap.reclaimable_tokens, 75000)
        self.assertEqual(snap.free_tokens, 30247)


class R130ShadowTests(unittest.TestCase):
    """Reserved-growth shadow evaluation (R130): parsing, status, formula."""

    def test_parse_reserved_growth_gpu_tier_only(self):
        text = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_reserved_growth_bytes{tier="cpu"} %d\n'
                % (CAPACITY_BYTES, FREE_BYTES, 2 * kb.GLOBAL_BYTES_PER_TOKEN,
                   99 * kb.GLOBAL_BYTES_PER_TOKEN))
        got = kb.parse_metrics(text)
        self.assertEqual(got["reserved_growth_bytes"],
                         2 * kb.GLOBAL_BYTES_PER_TOKEN)

    def test_parse_missing_vs_valid_zero(self):
        got = kb.parse_metrics('gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                               % FREE_BYTES)
        self.assertNotIn("reserved_growth_bytes", got)
        got = kb.parse_metrics(
            'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} 0\n')
        self.assertEqual(got["reserved_growth_bytes"], 0.0)

    def test_parse_rejects_negative_and_nonfinite(self):
        for bad in ("-1", "nan", "inf"):
            got = kb.parse_metrics(
                'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} %s\n' % bad)
            self.assertNotIn("reserved_growth_bytes", got)

    def test_reserved_status_ok_missing_invalid(self):
        self.assertEqual(kb._reserved_growth_status(
            {"reserved_growth_bytes": 10.0, "free_bytes": 100.0}), "ok")
        self.assertEqual(kb._reserved_growth_status({}), "missing")
        # reserved pages are drawn from the free pool: beyond free is invalid
        self.assertEqual(kb._reserved_growth_status(
            {"reserved_growth_bytes": 101.0, "free_bytes": 100.0}), "invalid")
        self.assertEqual(kb._reserved_growth_status(
            {"reserved_growth_bytes": 101.0, "capacity_bytes": 100.0}),
            "invalid")

    def test_reserved_tokens_round_up(self):
        snap = make_snapshot(reserved_growth_bytes=kb.GLOBAL_BYTES_PER_TOKEN + 1)
        self.assertEqual(snap.reserved_tokens, 2)
        snap = make_snapshot(reserved_growth_bytes=2 * kb.GLOBAL_BYTES_PER_TOKEN)
        self.assertEqual(snap.reserved_tokens, 2)
        snap = make_snapshot(reserved_growth_bytes=0.0)
        self.assertEqual(snap.reserved_tokens, 0)
        snap = make_snapshot(reserved_growth_status="missing")
        self.assertEqual(snap.reserved_tokens, 0)

    def test_shadow_admits_where_divisor_rejects(self):
        # the 42-error pattern: running=1 halves the base; with no actual
        # reserved growth the native formula still fits the prompt
        body = make_body([{"role": "user", "content": "x" * 40_000}],
                         max_tokens=6096)
        snap = make_snapshot(free_bytes=17_029 * kb.GLOBAL_BYTES_PER_TOKEN,
                             running=1, reserved_growth_bytes=0.0)
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.reason, "kv-budget-insufficient")
        self.assertEqual(decision.shadow_decision, "rejected-admitted")
        self.assertGreater(decision.shadow_effective_cap, 0)

    def test_shadow_rejects_where_divisor_admits(self):
        # reserved growth nearly exhausts the free pool; the divisor still
        # admits, the native formula correctly errors
        body = make_body()
        snap = make_snapshot(
            free_bytes=10_000 * kb.GLOBAL_BYTES_PER_TOKEN, running=0,
            reserved_growth_bytes=9_900 * kb.GLOBAL_BYTES_PER_TOKEN)
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.action, "filled")
        self.assertEqual(decision.shadow_decision, "admitted-rejected")
        self.assertEqual(decision.shadow_effective_cap, -1)

    def test_shadow_same_and_diff(self):
        body = make_body(max_tokens=100)
        snap = make_snapshot(running=0, reserved_growth_bytes=0.0)
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.action, "kept")   # client value fits both
        self.assertEqual(decision.shadow_decision, "same")
        self.assertEqual(decision.shadow_effective_cap, 100)  # applied client value
        snap = make_snapshot(running=0,
                             reserved_growth_bytes=5_000 * kb.GLOBAL_BYTES_PER_TOKEN)
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.action, "kept")   # client value fits both
        self.assertEqual(decision.shadow_decision, "same")
        snap = make_snapshot(running=1,
                             reserved_growth_bytes=5_000 * kb.GLOBAL_BYTES_PER_TOKEN)
        _, decision = kb.decide_budget(make_body(), "cap", snapshot=snap)
        self.assertEqual(decision.action, "filled")
        self.assertEqual(decision.shadow_decision, "diff")
        self.assertNotEqual(decision.shadow_effective_cap, decision.effective)

    def test_shadow_missing_and_invalid(self):
        body = make_body()
        snap = make_snapshot(reserved_growth_status="missing")
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.shadow_decision, "missing")
        self.assertEqual(decision.shadow_effective_cap, -1)
        self.assertEqual(decision.reserved_growth_bytes, -1.0)
        snap = make_snapshot(reserved_growth_status="invalid")
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.shadow_decision, "invalid")
        self.assertEqual(decision.reserved_growth_bytes, -1.0)

    def test_shadow_never_changes_primary(self):
        body = make_body(max_tokens=30_000)
        _, plain = kb.decide_budget(
            body, "cap", snapshot=make_snapshot(running=1))
        _, shadowed = kb.decide_budget(
            body, "cap", snapshot=make_snapshot(
                running=1,
                reserved_growth_bytes=20_000 * kb.GLOBAL_BYTES_PER_TOKEN))
        self.assertEqual(plain.effective, shadowed.effective)
        self.assertEqual(plain.action, shadowed.action)
        self.assertEqual(plain.reason, shadowed.reason)

    def test_shadow_ceiling_and_client_value(self):
        body = make_body(max_tokens=30_000)
        snap = make_snapshot(running=0, reserved_growth_bytes=0.0)
        _, decision = kb.decide_budget(body, "cap", ceiling=2_000,
                                       snapshot=snap)
        self.assertEqual(decision.effective, 2_000)
        self.assertEqual(decision.shadow_effective_cap, 2_000)
        self.assertEqual(decision.shadow_decision, "same")

    def test_shadow_rejected_both(self):
        body = make_body()
        snap = make_snapshot(free_bytes=2 * kb.GLOBAL_BYTES_PER_TOKEN,
                             running=5,
                             reserved_growth_bytes=2 * kb.GLOBAL_BYTES_PER_TOKEN)
        _, decision = kb.decide_budget(body, "cap", snapshot=snap)
        self.assertEqual(decision.action, "error")
        self.assertEqual(decision.shadow_decision, "rejected-both")

    def test_fallback_path_shadow_na(self):
        _, decision = kb.decide_budget(make_body(), "cap", snapshot=None)
        self.assertEqual(decision.shadow_decision, "n/a")
        self.assertEqual(decision.shadow_effective_cap, -1)
        self.assertEqual(decision.reserved_growth_status, "n/a")

    def test_log_fields_carry_shadow(self):
        snap = make_snapshot(running=1,
                             reserved_growth_bytes=100 * kb.GLOBAL_BYTES_PER_TOKEN)
        _, decision = kb.decide_budget(make_body(), "cap", snapshot=snap)
        fields = decision.log_fields()
        self.assertIn("reserved_growth_bytes=%d" % (100 * kb.GLOBAL_BYTES_PER_TOKEN), fields)
        self.assertIn("reserved_tokens=%d" % decision.reserved_tokens, fields)
        self.assertIn("shadow_raw_cap=%d" % decision.shadow_raw_cap, fields)
        self.assertIn("shadow_effective_cap=%d" % decision.shadow_effective_cap, fields)
        self.assertIn("shadow=%s" % decision.shadow_decision, fields)
        self.assertIn("admitted=yes shadow_admitted=yes", fields)
        self.assertIn("age=%.1fs" % decision.snapshot_age, fields)

    def test_shadow_raw_and_effective_caps_differ_under_ceiling(self):
        # raw cap is unclamped; effective applies the ceiling like the
        # primary formula, so the two differ when the ceiling binds
        snap = make_snapshot(running=0, reserved_growth_bytes=0.0)
        _, decision = kb.decide_budget(make_body(max_tokens=30_000), "cap",
                                       ceiling=2_000, snapshot=snap)
        self.assertGreater(decision.shadow_raw_cap, 2_000)
        self.assertEqual(decision.shadow_effective_cap, 2_000)
        self.assertEqual(decision.reserved_tokens, 0)
        self.assertEqual(decision.reserved_growth_bytes, 0.0)

    def test_shadow_uses_same_snapshot_no_extra_fetch(self):
        text = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} %d\n'
                % (CAPACITY_BYTES, FREE_BYTES, 10 * kb.GLOBAL_BYTES_PER_TOKEN))
        cache = kb.CapacityCache(lambda: text, ttl=2.0, max_age=10.0)
        snap1 = cache.snapshot()
        _, d1 = kb.decide_budget(make_body(), "cap", snapshot=snap1)
        snap2 = cache.snapshot()
        _, d2 = kb.decide_budget(make_body(), "cap", snapshot=snap2)
        self.assertEqual(cache.fetch_count, 1)  # one fetch served both
        self.assertEqual(d1.shadow_decision, d2.shadow_decision)
        self.assertEqual(d1.shadow_raw_cap, d2.shadow_raw_cap)

    def test_cache_snapshot_carries_reserved_status(self):
        text = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} %d\n'
                % (CAPACITY_BYTES, FREE_BYTES, 123 * kb.GLOBAL_BYTES_PER_TOKEN))
        cache = kb.CapacityCache(lambda: text, ttl=2.0, max_age=10.0)
        snap = cache.snapshot()
        self.assertEqual(snap.reserved_growth_status, "ok")
        self.assertEqual(snap.reserved_growth_bytes,
                         123 * kb.GLOBAL_BYTES_PER_TOKEN)
        text = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} %d\n'
                % (CAPACITY_BYTES, FREE_BYTES))
        cache = kb.CapacityCache(lambda: text, ttl=2.0, max_age=10.0)
        self.assertEqual(cache.snapshot().reserved_growth_status, "missing")
        text = ('gewell:kv_cache_capacity_bytes{tier="gpu"} %d\n'
                'gewell:kv_cache_free_bytes{tier="gpu"} 100\n'
                'gewell:kv_cache_reserved_growth_bytes{tier="gpu"} 101\n'
                % CAPACITY_BYTES)
        cache = kb.CapacityCache(lambda: text, ttl=2.0, max_age=10.0)
        self.assertEqual(cache.snapshot().reserved_growth_status, "invalid")


if __name__ == "__main__":
    unittest.main()
