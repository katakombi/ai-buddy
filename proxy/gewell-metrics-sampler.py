#!/usr/bin/env python3
"""Sample gewell /metrics and append prefill/decode throughput rows to a CSV.

Counters are Prometheus style; rates are computed per interval from the
GPU-phase time counters, so they describe device throughput rather than wall
time per request.
"""

import argparse
import subprocess
import sys
import time
import urllib.error
import urllib.request

FIELDS = [
    "timestamp",
    "interval_s",
    "running",
    "waiting",
    "prompt_tokens_total",
    "generation_tokens_total",
    "prefill_tokens_delta",
    "prefill_tok_per_s_gpu",
    "decode_tokens_delta",
    "decode_tok_per_s_gpu",
    "decode_tok_per_s_wall",
    "avg_tpot_ms",
    "avg_ttft_s",
    "mtp_accepted_per_draft",
    "mtp_emitted_tokens_total",
    "prefix_cache_hit_tokens_total",
    "gpu_mem_used_mib",
]

WANT = {
    "vllm:num_requests_running": "running",
    "vllm:num_requests_waiting": "waiting",
    "vllm:prompt_tokens_total": "prompt_tokens_total",
    "vllm:generation_tokens_total": "generation_tokens_total",
    "vllm:time_to_first_token_seconds_sum": "ttft_sum",
    "vllm:time_to_first_token_seconds_count": "ttft_count",
    "vllm:request_time_per_output_token_seconds_sum": "tpot_sum",
    "vllm:request_time_per_output_token_seconds_count": "tpot_count",
    "vllm:spec_decode_num_draft_tokens_total": "draft_tokens",
    "vllm:spec_decode_num_accepted_tokens_total": "accepted_tokens",
    "gewell:mtp_emitted_tokens_total": "mtp_emitted",
    "vllm:prefix_cache_hits_total": "cache_hits",
}


def parse(text):
    """Map the wanted metric names (labels stripped) to floats."""
    out = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, value = line.partition(" ")
        name = name.split("{", 1)[0]
        key = WANT.get(name)
        if key is None and name.startswith("gewell:execution_gpu_seconds_total"):
            if 'phase="prefill"' in line:
                key = "prefill_seconds"
            elif 'phase="decode"' in line:
                key = "decode_seconds"
        if key is not None:
            try:
                out[key] = float(value)
            except ValueError:
                pass
    return out


def gpu_mem_used_mib(gpu):
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits", "-i", str(gpu)],
            capture_output=True, text=True, timeout=10,
        )
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8889)
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--gpu", default="1")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    url = "http://%s:%d/metrics" % (args.host, args.port)
    new_file = False
    try:
        new_file = open(args.out).seek(0, 2) == 0
    except FileNotFoundError:
        new_file = True
    with open(args.out, "a") as out:
        if new_file:
            out.write(",".join(FIELDS) + "\n")
            out.flush()
        prev, prev_t = None, None
        while True:
            now = time.time()
            try:
                sample = parse(urllib.request.urlopen(url, timeout=5).read().decode())
            except (urllib.error.URLError, OSError) as exc:
                sys.stderr.write("metrics unavailable: %s\n" % exc)
                time.sleep(args.interval)
                continue
            if prev is not None:
                dt = max(now - prev_t, 1e-6)
                d = lambda k: sample.get(k, 0.0) - prev.get(k, 0.0)
                prefill_dt, decode_dt = d("prefill_seconds"), d("decode_seconds")
                tpot_c, ttft_c = d("tpot_count"), d("ttft_count")
                draft = d("draft_tokens")
                row = {
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "interval_s": round(dt, 1),
                    "running": int(sample.get("running", 0)),
                    "waiting": int(sample.get("waiting", 0)),
                    "prompt_tokens_total": int(sample.get("prompt_tokens_total", 0)),
                    "generation_tokens_total": int(sample.get("generation_tokens_total", 0)),
                    "prefill_tokens_delta": int(d("prompt_tokens_total")),
                    "prefill_tok_per_s_gpu": round(d("prompt_tokens_total") / prefill_dt, 1) if prefill_dt > 0 else "",
                    "decode_tokens_delta": int(d("generation_tokens_total")),
                    "decode_tok_per_s_gpu": round(d("generation_tokens_total") / decode_dt, 1) if decode_dt > 0 else "",
                    "decode_tok_per_s_wall": round(d("generation_tokens_total") / dt, 1),
                    "avg_tpot_ms": round(d("tpot_sum") / tpot_c * 1000, 2) if tpot_c > 0 else "",
                    "avg_ttft_s": round(d("ttft_sum") / ttft_c, 3) if ttft_c > 0 else "",
                    "mtp_accepted_per_draft": round(d("accepted_tokens") / draft, 3) if draft > 0 else "",
                    "mtp_emitted_tokens_total": int(sample.get("mtp_emitted", 0)),
                    "prefix_cache_hit_tokens_total": int(sample.get("cache_hits", 0)),
                    "gpu_mem_used_mib": gpu_mem_used_mib(args.gpu),
                }
                out.write(",".join(str(row[f]) for f in FIELDS) + "\n")
                out.flush()
            prev, prev_t = sample, now
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
