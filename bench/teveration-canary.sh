#!/bin/sh
# IMG-01b: measures Gewell latency on loopback (no auth, no production
# traffic involved). Two warm probes, then N measured ones; the caller runs
# it before, during and after the CPU load phase to see the impact.
probe() {
    curl -s -X POST -H "Content-Type: application/json" \
        -d '{"model":"gemma-4-31b-g32","messages":[{"role":"user","content":"hi"}],"max_tokens":4}' \
        -o /dev/null -w "%{time_total}\n" http://127.0.0.1:8889/v1/chat/completions
}
probe > /dev/null
probe > /dev/null
i=0
while [ "$i" -lt "$1" ]; do
    probe
    i=$((i + 1))
done