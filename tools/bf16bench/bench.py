#!/usr/bin/env python3
"""Minimal bf16 GPU microbenchmark.

Measures, per selected GPU:
  - matmul throughput in bf16 / fp16 / fp32 (TFLOPS, dense square matmul)
  - device memory bandwidth (GB/s, large bf16 and fp32 copies)

The script never touches the network and needs no model weights; it only
allocates scratch tensors. Run it on an idle GPU: numbers taken while another
process owns the card are meaningless.

Usage:
    python bench.py                # all GPUs
    python bench.py --gpu 1        # one GPU
    python bench.py --iters 100    # more iterations per measurement
    python bench.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import time
from datetime import datetime, timezone

import torch

# Scratch sizes: 8192^2 matmuls are compute-bound on a 24 GB card (a few
# hundred MB of scratch), copies use 512 MiB of bf16 so each copy moves
# ~1 GiB of traffic per iteration.
MATMUL_N = 8192
COPY_ELEMENTS = 2 ** 28  # bf16 -> 512 MiB tensor, fp32 -> 1 GiB tensor
DTYPES = {
    "bf16": torch.bfloat16,
    "fp16": torch.float16,
    "fp32": torch.float32,
}


def bench_matmul(device: torch.device, dtype: torch.dtype, iters: int) -> float:
    """Dense square matmul throughput in TFLOPS (median of the timed run)."""
    a = torch.randn(MATMUL_N, MATMUL_N, device=device, dtype=dtype)
    b = torch.randn(MATMUL_N, MATMUL_N, device=device, dtype=dtype)
    for _ in range(5):  # warmup: allocator, clocks, kernel selection
        a @ b
    torch.cuda.synchronize(device)
    samples = []
    for _ in range(iters):
        start = time.perf_counter()
        a @ b
        torch.cuda.synchronize(device)
        samples.append(time.perf_counter() - start)
    samples.sort()
    median = samples[len(samples) // 2]
    flops = 2.0 * MATMUL_N ** 3
    return flops / median / 1e12


def bench_copy(device: torch.device, dtype: torch.dtype, iters: int) -> float:
    """Device memory bandwidth in GB/s for a same-dtype copy (read+write)."""
    src = torch.empty(COPY_ELEMENTS, device=device, dtype=dtype)
    dst = torch.empty(COPY_ELEMENTS, device=device, dtype=dtype)
    for _ in range(3):
        dst.copy_(src)
    torch.cuda.synchronize(device)
    samples = []
    for _ in range(iters):
        start = time.perf_counter()
        dst.copy_(src)
        torch.cuda.synchronize(device)
        samples.append(time.perf_counter() - start)
    samples.sort()
    median = samples[len(samples) // 2]
    bytes_moved = 2.0 * COPY_ELEMENTS * torch.empty(0, dtype=dtype).element_size()
    return bytes_moved / median / 1e9


def gpu_name(index: int) -> str:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader", "-i", str(index)],
            capture_output=True, text=True, timeout=10, check=True,
        )
        return out.stdout.strip()
    except Exception:
        return "unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description="Minimal bf16 GPU microbenchmark")
    parser.add_argument("--gpu", type=int, default=None,
                        help="GPU index to benchmark (default: all visible GPUs)")
    parser.add_argument("--iters", type=int, default=50,
                        help="timed iterations per measurement (default 50)")
    parser.add_argument("--json", type=str, default=None,
                        help="optional path to write the raw results as JSON")
    args = parser.parse_args()

    if not torch.cuda.is_available():
        raise SystemExit("no CUDA device visible to torch")

    indexes = [args.gpu] if args.gpu is not None else list(range(torch.cuda.device_count()))
    results = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": platform.node(),
        "torch": torch.__version__,
        "gpus": [],
    }
    print(f"torch {torch.__version__}, cuda {torch.version.cuda}, "
          f"driver-reported GPUs: {torch.cuda.device_count()}")
    for index in indexes:
        device = torch.device(f"cuda:{index}")
        torch.cuda.set_device(device)
        entry = {"index": index, "name": gpu_name(index), "matmul_tflops": {}, "copy_gbps": {}}
        print(f"\nGPU {index}: {entry['name']}")
        for label, dtype in DTYPES.items():
            tflops = bench_matmul(device, dtype, args.iters)
            entry["matmul_tflops"][label] = round(tflops, 2)
            print(f"  matmul {label}: {tflops:8.2f} TFLOPS")
        for label in ("bf16", "fp32"):
            gbps = bench_copy(device, DTYPES[label], args.iters)
            entry["copy_gbps"][label] = round(gbps, 1)
            print(f"  copy    {label}: {gbps:8.1f} GB/s")
        results["gpus"].append(entry)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2)
        print(f"\nresults written to {args.json}")


if __name__ == "__main__":
    main()