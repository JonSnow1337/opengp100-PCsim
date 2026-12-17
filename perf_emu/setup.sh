#!/bin/sh
# Python env for the profiler: unicorn 2.0.x (2.1.x corrupts IT blocks when memory hooks are on), capstone, numpy.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/../env.sh"
E="$SIM_OUT/perfenv2"
[ -x "$E/bin/python" ] || python3 -m venv "$E"
"$E/bin/pip" install -q "unicorn==2.0.1.post1" capstone numpy
echo "ready: $E/bin/python"
