# MTP + sampled decoding (temperature > 0) fails on sm_86: "guard batch MTP proposal: no kernel image is available for execution on the device"

## Summary

On an RTX 3090 (`sm_86`) with the `gemma4-31b-g32-v1` bundle, every request with
`temperature > 0` fails as soon as MTP is enabled (`--mtp-depth 1..5`), while
greedy requests (`temperature = 0`) work fine and are much faster. The server
returns HTTP 500 and the process exits:

```
guard batch MTP proposal: no kernel image is available for execution on the device
```

Ampere is listed as supported in the 0.3.0 release notes (fused SM86
FlashAttention-2 prefill kernels), so this looks like a missing Ampere device
image on the sampled MTP proposal path rather than an unsupported configuration.
Without MTP (`--mtp-depth 0`) sampled decoding works correctly, which is the
workaround currently in use — it costs about 40 % of decode throughput
(54 tok/s with MTP vs 32 tok/s without).

## Environment

| | |
|---|---|
| gewell | 0.3.0 release (self-built from the release tree, `gewell --version` → `gewell 0.3.0`) |
| GPU | 2 × RTX 3090 24 GB, inference on the second one, `sm_86` |
| driver | 580.178.04 |
| CUDA toolkit | 13.3 (CUDA 13.1 cannot compile on this distro: `crt/math_functions.h` vs glibc 2.43) |
| host compiler | GCC 15.2.0, CMake 4.2.3, Ninja |
| OS | Ubuntu 26.04.1 LTS, glibc 2.43, x86_64 |
| model | `LeDissolution/Gemma-4-31B-it-Gewell_G32` (manifest schema 7, `gemma4-31b-g32-v1`), verified with `gewell verify` (sha256 `a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d`) |
| assistant | `LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8` |
| vision | `vision.safetensors` from the G32 repo (works, incl. image requests) |

Build flags: default architecture settings from `CMakeLists.txt` (no
`-DGEWELL_CUDA_ARCHITECTURE` override), plus
`-DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.3/bin/nvcc` and
`-DCUDNN_ROOT=<venv>/lib/python3.14/site-packages/nvidia/cudnn`.
See `build-info.txt`, `system-info.txt`.

## Reproduce

`./repro-mtp-sm86.sh` (adjust `GEWELL_HOME` / model paths) starts one server and
sends a greedy then a sampled request. Fresh log: `artifacts/repro-minimal.log`.

```bash
build/gewell serve-http \
  --model-dir /path/gemma4-31b-g32 \
  --vision /path/gemma4-31b-g32/vision.safetensors \
  --assistant /path/assistant-w8/model.safetensors \
  --mtp-depth 5 --kv-local-format fp8 --kv-global-format fp8 \
  --kv-cache-gpu-mib 2048 --max-batch 1 \
  --model gemma-4-31b-g32 --host 127.0.0.1 --port 8899

curl -s localhost:8899/v1/chat/completions -H 'content-type: application/json' \
  -d '{"model":"gemma-4-31b-g32","messages":[{"role":"user","content":"What does a GPU do? One sentence."}],"temperature":0.6,"max_tokens":40}'
```

## Matrix (`./matrix.sh`, log in `artifacts/matrix.log`)

| case | mtp-depth | KV | `temperature=0` | `temperature=0.6` |
|---|---:|---|---|---|
| A | 5 | fp8 | OK 35 tok | **FAIL** guard batch MTP proposal |
| B | 1 | fp8 | OK 35 tok | **FAIL** same |
| C | 2 | fp8 | OK 35 tok | **FAIL** same |
| D | 3 | fp8 | OK 33 tok | **FAIL** same |
| E | 5 | bf16 | OK 35 tok | **FAIL** same |
| F (control) | 0 | fp8 | OK 30 tok | OK 30 tok |

Independent of depth, of KV storage format, and of concurrency: a *single*
request with `temperature > 0` already fails (also with `--max-batch 1`, also
when requests are strictly serialized in front of the server, also with
`top_p`/`top_k` variants). `CUDA_LAUNCH_BLOCKING=1` does not move the error: it
still surfaces at the `cudaGetLastError()` in
`src/models/gemma4/31b/sm120/mtp/cycle.cu:304`, i.e. inside the proposal group
(`build_probability_row` / `sample_probability_row` / `copy_safe_token` /
`mtp_sampling::sample_compact_distributions`).

## Evidence that a device image is missing for Ampere

`cuobjdump --list-elf build/gewell` reports 46 `sm_120a` cubins but only 27
cubins each for `sm_80/86/89/90`. Per-object audit (`objarch.sh` →
`artifacts/objects-arch.txt`, `artifacts/objects-missing-sm86.txt`) lists 21
objects compiled `sm_120a`-only:

```
gewell_gemma4_31b_sm120:   runtime_backend.cu, kernels/linear.cu, mtp/target.cu,
                           mtp/cycle_sm120.cu, replay_metrics.cu, weight_qdq.cu
gewell_cuda_quantized_linear: fp8_linear.cu, nvfp4_linear.cu
gewell_gemma4_31b_fp8_attention: kernels/prefill_fp8_attention.cu
gewell_gemma4_26b_a4b_sm120 (9 objects), gewell_embeddinggemma2_sm120 (2 objects)
```

The dual-arch objects are complete: for every object that has both images, the
kernel symbol sets of the `sm_86` and `sm_120a` cubins are identical
(`kerneldiff.sh`, `artifacts/kernel-arch-diff.txt` is empty) — in particular all
`mtp_sampling` kernels in `src/runtime/sampling.cu`
(`compact_candidates_kernel<…>`, `sample_cdf_kernel`, …) exist for `sm_86`.

So the failing launch must come from one of the 21 `sm_120a`-only objects, and
45 of their symbols are reachable from code that is built for `sm_86`
(`artifacts/symbols-reachable-from-sm86.txt`), among them:

```
gewell::mtp_cycle::Cycle::run(...)                     # defined in mtp/cycle_sm120.cu only
gewell::mtp_cycle::make_31b_batch_target(...)          # defined in mtp/cycle_sm120.cu only
gewell::fp8::Plan::run(...)                            # fp8_linear.cu only
gewell::nvfp4::Plan::run(...)                          # nvfp4_linear.cu only
gewell::prefill_primitives::Fp8Attention::Fp8Attention # prefill_fp8_attention.cu only
```

`gewell_gemma4_31b_sm120` is `gewell_cuda_target(...)`
(`CUDA_ARCHITECTURES "120a-real"`, `CMakeLists.txt:234-242`) and is linked into
the final `gewell` binary next to the G32 library (`CMakeLists.txt:439`), so the
Ampere executable carries a static library that has no Ampere device code at all.
Excerpt of all of this: `artifacts/source-context.txt`.

## What I would guess

The greedy MTP path stays inside dual-arch code and works; the sampled proposal
path evidently reaches into one of those 120a-only objects (most plausibly
`mtp/cycle_sm120.cu` / `mtp/target.cu` or the FP8/NVFP4 linear plans), which
have no `sm_86` image → `cudaErrorNoKernelImageForDevice`. Options I see:

1. build `gewell_gemma4_31b_sm120` (at least the MTP cycle/target/linear TUs)
   with `gewell_cuda_dual_arch_target`, or
2. keep them 120a-only but select a dual-arch sampled proposal implementation on
   `sm < 89`, and/or
3. fail early and clearly at startup ("MTP with sampling requires sm_89+")
   instead of dying on the first request — currently the process exits after the
   failed request and answers further requests with `503 model_not_ready`.

## Workaround in use

`--mtp-depth 0` (MTP off) on Ampere: sampled decoding and `--max-batch 2` work,
decode drops from 54 to 32 tok/s per request. Keeping MTP on would force greedy
decoding, which is not acceptable for chat. Details and full throughput table:
`measurements.txt`.

## Files in this archive

```
ISSUE.md                    this text
repro-mtp-sm86.sh           minimal reproducer (greedy vs sampled, one server)
matrix.sh                   the six-case matrix above
objarch.sh                  per-object fatbin architecture audit
kerneldiff.sh               kernel symbol diff sm_86 vs sm_120a per object
build-info.txt              exact configure/build commands
system-info.txt             GPU, driver, nvcc, gcc, cmake, os
measurements.txt            throughput with/without MTP
artifacts/repro-minimal.log fresh minimal reproduction log
artifacts/matrix.log        fresh matrix log
artifacts/source-context.txt  relevant source and CMake excerpts
artifacts/objects-arch.txt  arch images per object file
artifacts/objects-missing-sm86.txt   the 21 120a-only objects
artifacts/symbols-reachable-from-sm86.txt  120a-only symbols referenced by sm_86 code
artifacts/fatbin-raw.txt, fatbin-tu-arch.txt, kernel-arch-diff.txt
```
