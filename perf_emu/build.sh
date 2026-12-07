#!/bin/sh
# Build the ARM profiling harness with the firmware's own linker script (or an edited copy: LD=path).
#   ./build.sh [outdir]        default outdir: scratch/sim/arm      LD=/path/to/edited.ld ./build.sh scratch/sim/arm_test
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${GP100_SOURCES:-$HERE/../../git/gp100-mods/firmware/opengp100/sources}"
OUT="${1:-$HERE/../../scratch/sim/arm}"
cmake -S "$HERE" -B "$OUT" -DCMAKE_TOOLCHAIN_FILE="$SRC/cmake/arm-none-eabi.cmake" -DGP100_SOURCES="$SRC" ${LD:+-DGP100_LD="$LD"} >/dev/null
cmake --build "$OUT" -j"$(nproc)" 2>&1 | grep -E "error|undefined|ASSERT|region" || true
echo "built $OUT/perf.elf"
