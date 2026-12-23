#!/bin/sh
# IMG-01b driver: runs the staged Teveration matrix sequentially.
cd "$HOME/teveration-eval" || exit 1
for eng in t1 t2; do
    if [ "$eng" = t2 ]; then
        gg=Teveration-2.gguf
    else
        gg=Teveration-1-balanced.gguf
    fi
    for th in 2 4 6 8; do
        sh bench.sh "$eng" "$gg" "$th" timing
    done
done
for eng in t1 t2; do
    if [ "$eng" = t2 ]; then
        gg=Teveration-2.gguf
    else
        gg=Teveration-1-balanced.gguf
    fi
    sh bench.sh "$eng" "$gg" 8 stability
    sh bench.sh "$eng" "$gg" 8 quality
done
echo MATRIX-DONE