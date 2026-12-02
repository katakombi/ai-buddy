#!/usr/bin/env bash
# Per-object fatbin arch images: which build objects lack an sm_86 cubin.
CU=/usr/local/cuda-13.3/bin/cuobjdump
find /home/holu/gewell-0.3.0/build/CMakeFiles -name "*.cu.o" | sort | while read -r o; do
  archs=$("$CU" --list-elf "$o" 2>/dev/null | grep -oE 'sm_[0-9]+a?' | sort -u | tr '\n' ' ')
  [[ -n "$archs" ]] && printf "%-95s %s\n" "${o#/home/holu/gewell-0.3.0/build/}" "$archs"
done
