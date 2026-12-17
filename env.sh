# Sourced by build.sh and build-windows.sh: finds the OpenGP100 sources and the output folder.
# Overrides: GP100_SOURCES (firmware sources), GP100_MODS (gp100-mods repo), GP100_SIM_OUT, GP100_SIM_BUILD.
if [ -n "$GP100_SOURCES" ]; then SIM_FW="$GP100_SOURCES"
else
  SIM_FW=""
  for d in "${GP100_MODS:-}" "$HERE/../gp100-mods" "$HERE/../git/gp100-mods"; do
    [ -n "$d" ] && [ -d "$d/firmware/opengp100/sources" ] && { SIM_FW="$d/firmware/opengp100/sources"; break; }
  done
  [ -n "$SIM_FW" ] || { echo "OpenGP100 sources not found. Clone https://github.com/JonSnow1337/gp100-mods next to this folder or set GP100_MODS=/path/to/gp100-mods" >&2; exit 1; }
fi
if [ -n "$GP100_SIM_OUT" ]; then SIM_OUT="$GP100_SIM_OUT"
elif [ -d "$HERE/../scratch" ]; then SIM_OUT="$HERE/../scratch/sim"
else SIM_OUT="$HERE/out"; fi
SIM_BUILD="${GP100_SIM_BUILD:-$SIM_OUT/build}"
