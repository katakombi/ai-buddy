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
                  running=0, metrics_present=True, age=0.0):
    return kb.KvSnapshot(capacity_bytes=capacity_bytes, free_bytes=free_bytes,
                         used_bytes=0.0, budget_bytes=0.0, running=running,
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
        body, decision = kb.decide_budget(make_body(), "fill", known_horizon=2048,
                                          snapshot=None)
        self.assertEqual(decision.action, "fallback")
        self.assertEqual(sent_cap(body, decision), 2048)

    def test_fallback_keeps_explicit_smaller_client_limit(self):
        body, decision = kb.decide_budget(make_body(max_tokens=512), "cap",
                                          snapshot=None)
        self.assertEqual(decision.action, "kept")
        self.assertEqual(json.loads(body)["max_tokens"], 512)

    def test_fallback_caps_large_client_limit(self):
        # known horizon 2048 is below the 4096 fallback: the fallback budget
        # is min(fallback, known_horizon) = 2048, and a large client limit is
        # capped to it in cap mode
        body, decision = kb.decide_budget(make_body(max_tokens=200_000), "cap",
                                          known_horizon=2048, snapshot=None)
        self.assertEqual(decision.action, "capped")
        self.assertEqual(sent_cap(body, decision), 2048)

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


if __name__ == "__main__":
    unittest.main()
