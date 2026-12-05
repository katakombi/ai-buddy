#!/usr/bin/env python3
"""Measure gewell prefill and decode throughput through the HTTP API.

Uses streaming so time-to-first-token is observed directly. Prefill is measured
with a repeated long prompt (cold prefix, then cache hit) and max_tokens=1;
decode is measured on a short prompt with a fixed output length.
"""

import argparse
import json
import time
import urllib.request

DECODE_PROMPT = "Explain in a few sentences what a GPU does when it runs a neural network."
PARAGRAPH = (
    "The sliding window attention layer keeps an exact local history while the "
    "periodic global layer compresses the whole sequence into compact key and "
    "value rows. "
)


def request(base, payload, stream):
    """Return (ttft_seconds, total_seconds, usage, first_chars, chunk_count)."""
    req = urllib.request.Request(
        base.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    start = time.perf_counter()
    ttft, usage, text, chunks = None, {}, "", 0
    if not stream:
        with urllib.request.urlopen(req, timeout=600) as resp:
            body = json.load(resp)
        usage = body.get("usage", {})
        text = body["choices"][0]["message"]["content"]
        return None, time.perf_counter() - start, usage, text, 1
    with urllib.request.urlopen(req, timeout=600) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunks += 1
            obj = json.loads(data)
            if obj.get("usage"):
                usage = obj["usage"]
            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
            piece = delta.get("content") or ""
            if piece and ttft is None:
                ttft = time.perf_counter() - start
            text += piece
    return ttft, time.perf_counter() - start, usage, text, chunks


def run(base, model, messages, max_tokens):
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    return request(base, payload, True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-url", default="http://127.0.0.1:8889")
    ap.add_argument("--model", default="gemma-4-31b-g32")
    ap.add_argument("--prompt-tokens", type=int, default=4000,
                    help="approximate long-prefill prompt size (1 token ~ 0.9 word)")
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--repeats", type=int, default=3)
    args = ap.parse_args()

    with urllib.request.urlopen(args.base_url.rstrip("/") + "/health", timeout=10) as resp:
        print("health: %s" % resp.read().decode().strip())

    print("\n=== decode (%d output tokens, short prompt) ===" % args.max_tokens)
    for i in range(args.repeats):
        ttft, total, usage, text, chunks = run(args.base_url, args.model,
                                               [{"role": "user", "content": DECODE_PROMPT}], args.max_tokens)
        out = usage.get("completion_tokens", 0)
        decode_s = max(total - (ttft or 0), 1e-6)
        print("  run %d: prompt %s tok, output %s tok, ttft %.3f s, decode %.1f tok/s, "
              "e2e %.1f tok/s, chunks %d" % (
                  i + 1, usage.get("prompt_tokens"), out, ttft or 0,
                  max(out - 1, 1) / decode_s, out / total, chunks))

    words = int(args.prompt_tokens * 1.1)
    long_text = (PARAGRAPH + " ") * (words // len(PARAGRAPH.split()))
    print("\n=== prefill (cold, then prefix-cache hits, max_tokens=1) ===")
    for i in range(args.repeats):
        ttft, total, usage, text, chunks = run(args.base_url, args.model,
                                               [{"role": "user", "content": long_text}], 1)
        pt = usage.get("prompt_tokens", 0)
        print("  run %d: prompt %s tok, ttft %.3f s -> prefill %.1f tok/s" % (
            i + 1, pt, ttft or 0, pt / max(ttft or 0, 1e-6)))

    print("\nmodel id used: %s" % args.model)


if __name__ == "__main__":
    main()
