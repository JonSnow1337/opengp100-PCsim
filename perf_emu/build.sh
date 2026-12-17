#!/bin/sh
# Build the ARM profiling harness with the firmware's own linker script (or an edited copy: LD=path).
#   ./build.sh [outdir]        default outdir: out/arm      LD=/path/to/edited.ld ./build.sh out/arm_test
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SIMDIR="$HERE/.."; HERE="$SIMDIR"; . "$SIMDIR/env.sh"; HERE="$SIMDIR/perf_emu"
SRC="$SIM_FW"
OUT="${1:-$SIM_OUT/arm}"
cmake -S "$HERE" -B "$OUT" -DCMAKE_TOOLCHAIN_FILE="$SRC/cmake/arm-none-eabi.cmake" -DGP100_SOURCES="$SRC" ${LD:+-DGP100_LD="$LD"} >/dev/null
cmake --build "$OUT" -j"$(nproc)" 2>&1 | grep -E "error|undefined|ASSERT|region" || true
echo "built $OUT/perf.elf"
