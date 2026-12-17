#!/bin/sh
# Build the sim (Linux). Output: out/build (override: GP100_SIM_BUILD). Needs the gp100-mods repo (GP100_MODS).
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/env.sh"
cmake -S "$HERE" -B "$SIM_BUILD" -DGP100_SOURCES="$SIM_FW" -DCMAKE_BUILD_TYPE=Release
cmake --build "$SIM_BUILD" -j"$(nproc)"
