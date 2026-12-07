#!/bin/sh
# Cross-build the sim for Windows (x86_64) with zig from pip. Output: ~/gp100/scratch/sim/win/build (libgp100sim.dll, gp100sim-cli.exe).
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
S="$HERE/../scratch/sim"; W="$S/win"; Z="$S/zigenv"
mkdir -p "$W"
[ -x "$Z/bin/python" ] || { python3 -m venv "$Z" && "$Z/bin/pip" install -q ziglang; }
for t in "cc:zigcc.sh" "ar:zigar.sh" "ranlib:zigranlib.sh"; do
  printf '#!/bin/sh\nexec %s/bin/python -m ziglang %s %s"$@"\n' "$Z" "${t%%:*}" "$([ "${t%%:*}" = cc ] && echo '-target x86_64-windows-gnu ')" > "$W/${t##*:}"
  chmod +x "$W/${t##*:}"
done
cat > "$W/toolchain.cmake" <<T
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_C_COMPILER $W/zigcc.sh)
set(CMAKE_AR $W/zigar.sh)
set(CMAKE_RANLIB $W/zigranlib.sh)
set(CMAKE_C_COMPILER_WORKS 1)
T
cmake -S "$HERE" -B "$W/build" -DCMAKE_TOOLCHAIN_FILE="$W/toolchain.cmake" -DCMAKE_BUILD_TYPE=Release \
  -DGP100_SOURCES="${GP100_SOURCES:-$HERE/../git/gp100-mods/firmware/opengp100/sources}"
cmake --build "$W/build" -j"$(nproc)"
