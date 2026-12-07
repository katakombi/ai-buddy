# bf16-GPU-Microbenchmark (gpu25)

Minimaler Benchmark für BFloat16-Rechenleistung und Speicherbandbreite auf
den RTX-3090-Karten von gpu25. Keine Modellgewichte, kein Netzwerk zur
Laufzeit; torch liegt in einer privaten venv, sonst bleibt das System sauber.

## Aufbau

- `bench.py` — der Benchmark: Matmul-TFLOPS (bf16/fp16/fp32) und Copy-
  Bandbreite (bf16/fp32) pro GPU, Median der zeitgemessenen Iterationen.
- `setup.sh` — legt `.venv` (Python 3.12) an und installiert das cu126-torch-
  Wheel. Idempotent.
- `.venv/` — private virtuelle Umgebung (nicht in git).

## Verwendung auf gpu25

```bash
cd ~/bf16bench
./setup.sh                      # einmalig
.venv/bin/python bench.py --gpu 0
.venv/bin/python bench.py       # alle GPUs
.venv/bin/python bench.py --iters 100 --json results.json
```

## Die Zahlen lesen

- Auf einer **freien** Karte laufen. Auf gpu25 gehören beide Karten normally
  strata (GPU 0) und gewell (GPU 1); vorher `nvidia-smi` prüfen — Werte unter
  Last sind nicht vergleichbar.
- `matmul bf16` ist die Kernzahl: dichte BF16-Tensor-Core-Leistung. Die
  fp16/fp32-Zeilen sind der Referenzrahmen (auf Ampere laufen fp16-Tensor-
  Cores mit gleicher Rate wie bf16; fp32 ohne Tensor-Cores).
- `copy` zeigt die erreichbare Device-Speicherbandbreite (Lese- + Schreib-
  trafik pro Iteration).
- Scratch-Footprint bleibt weit unter 2 GB, der Benchmark koexistiert also
  speichertechnisch mit einer belegten Karte — performanztechnisch nicht.

## Sync

Quelle der Wahrheit ist `tools/bf16bench/` im aibuddy-Monorepo:

```bash
rsync -a tools/bf16bench/bench.py tools/bf16bench/setup.sh gpu25:~/bf16bench/
```