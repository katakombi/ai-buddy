#!/bin/sh
# IMG-01b benchmark harness: controlled CPU-only Teveration measurements.
# Usage: bench.sh <engine-dir> <gguf> <threads> <phase>
# Phases: smoke | timing | stability | quality
set -u
ROOT="$HOME/teveration-eval"
EXE="$ROOT/$1/teveration"
MODEL="$ROOT/dl/$2"
THREADS=$3
PHASE=$4
OUT="$ROOT/results/$1-t$3"
mkdir -p "$OUT"
P1="A lighthouse on a rocky cliff under a stormy sky."
P2="Two cats sitting on a green sofa."
P3="An oil painting of sunflowers in a blue ceramic vase."

# samples the RSS of the engine process every 0.4 s while it runs; the
# zombie state ends the loop because the engine is already done then
sample_rss() {
    pid=$1
    peak=0
    while [ -d "/proc/$pid" ]; do
        state=$(awk '{print $3}' "/proc/$pid/stat" 2>/dev/null)
        [ "$state" = Z ] && break
        rss=$(awk '/VmRSS/ {print $2}' "/proc/$pid/status" 2>/dev/null)
        [ -n "$rss" ] && [ "$rss" -gt "$peak" ] && peak=$rss
        sleep 0.4
    done
    echo "$peak"
}

# reads the RSS of the engine process once after the given delay; the load
# finishes first (about 1.3 s), so this is the idle memory of a loaded model
sample_rss_at() {
    pid=$1
    delay=$2
    sleep "$delay"
    awk '/VmRSS/ {print $2}' "/proc/$pid/status" 2>/dev/null
}

run_timed() {
    label=$1
    shift
    cmd="$EXE t2i --model $MODEL --cpu --threads $THREADS --seed 0 --out $OUT/$label"
    for p in "$@"; do
        cmd="$cmd --prompt '$p'"
    done
    start=$(date +%s.%N)
    eval nice -n 10 "$cmd" >"$OUT/$label.out" 2>"$OUT/$label.err" &
    pid=$!
    # eval runs the engine in a subshell: the engine is its child process
    sleep 0.3
    epid=$(pgrep -P "$pid" | head -1)
    idle=$(sample_rss_at "${epid:-$pid}" 1.6)
    peak=$(sample_rss "${epid:-$pid}")
    wait "$pid"
    code=$?
    end=$(date +%s.%N)
    load=$(sed -n 's/loaded in \([0-9.]*\) s.*/\1/p' "$OUT/$label.err" | head -1)
    imgs=$(sed -n 's/.* (\([0-9.]*\) s).*/\1/p' "$OUT/$label.out" | tr '\n' ' ')
    echo "$label rc=$code wall=$(echo "$end $start" | awk '{printf "%.3f", $1 - $2}') load_s=${load:-?} per_image_s=[$imgs] idle_rss_kb=$idle peak_rss_kb=$peak" \
        >> "$OUT/timings.log"
}

case "$PHASE" in
smoke)
    run_timed smoke "$P1"
    head -2 "$OUT/smoke.err"
    ;;
timing)
    run_timed three "$P1" "$P2" "$P3"
    ;;
stability)
    run_timed stability "$P1" "$P2" "$P3" "$P1" "$P2" "$P3" "$P1" "$P2" \
        "$P3" "$P1" "$P2" "$P3" "$P1" "$P2" "$P3" "$P1" "$P2" "$P3" "$P1" "$P2"
    echo "pictures: $(ls "$OUT/stability" | wc -l)"
    ;;
quality)
    run_timed quality "$P1" "$P2" "$P3"
    ;;
esac