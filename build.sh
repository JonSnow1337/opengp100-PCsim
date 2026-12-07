#!/bin/sh
# Build the sim (Linux). Output goes to ~/gp100/scratch/sim/build, never into sim/ or the repo.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${GP100_SIM_BUILD:-$HERE/../scratch/sim/build}"
FW="${GP100_SOURCES:-$HERE/../git/gp100-mods/firmware/opengp100/sources}"
cmake -S "$HERE" -B "$OUT" -DGP100_SOURCES="$FW" -DCMAKE_BUILD_TYPE=Release
cmake --build "$OUT" -j"$(nproc)"
