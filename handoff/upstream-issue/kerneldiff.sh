#!/usr/bin/env bash
# Kernel-symbol diff between the sm_86 and sm_120a cubins of every object.
# A kernel that exists only in the sm_120a image is invisible on Ampere and
# produces cudaErrorNoKernelImageForDevice when launched.
CU=/usr/local/cuda-13.3/bin/cuobjdump
tmp=$(mktemp -d)
for o in $(find /home/holu/gewell-0.3.0/build/CMakeFiles -name "*.cu.o" | sort); do
  rm -f "$tmp"/*.cubin
  ( cd "$tmp" && "$CU" -xelf all "$o" >/dev/null 2>&1 )
  have86=0; have120=0
  for f in "$tmp"/*.sm_86.cubin;   do [[ -e $f ]] && have86=1; done
  for f in "$tmp"/*.sm_120a.cubin; do [[ -e $f ]] && have120=1; done
  [[ $have86 -eq 1 && $have120 -eq 1 ]] || continue
  ( cd "$tmp"
    for f in *.sm_86.cubin;   do "$CU" --dump-elf-symbols "$f" 2>/dev/null | grep -oE '_ZN[0-9A-Za-z_]+|_Z[0-9][0-9A-Za-z_]+'; done | sort -u > /tmp/k86.txt
    for f in *.sm_120a.cubin; do "$CU" --dump-elf-symbols "$f" 2>/dev/null | grep -oE '_ZN[0-9A-Za-z_]+|_Z[0-9][0-9A-Za-z_]+'; done | sort -u > /tmp/k120.txt
    diffonly=$(comm -13 /tmp/k86.txt /tmp/k120.txt | c++filt | grep -vE '^void cub::' | head -8)
    if [[ -n "$diffonly" ]]; then
      echo "=== ${o#/home/holu/gewell-0.3.0/build/}  (kernel symbols only in sm_120a)"
      echo "$diffonly"
    fi )
done
rm -rf "$tmp"
