# GP-100 PC simulator

The real OpenGP100 firmware C runs natively on the PC. Only the hardware is replaced. A pedal-clock model decides which
audio blocks are "late" (the crackle).

![The simulator window](docs/window.png)

## Setup

You need:
- **The OpenGP100 repo**, [gp100-mods](https://github.com/JonSnow1337/gp100-mods). The sim compiles its firmware sources and the Editor connection uses its app code.
  Clone it next to this folder (`gp100-mods/` and `gp100-sim/` side by side) or set `GP100_MODS=/path/to/gp100-mods`.
- **Linux or WSL** with `cmake` and a C compiler. For the Windows build also `python3 -m venv` (it installs zig).
- **Python 3** with `PySide6`, `numpy` and `pytest` (the gp100-mods venv has them).
- **An OpenGP100 update `.bin`** (a gp100-mods release, or built from it).
- Optional: **your own 8 MB SPI flash dump** of the pedal, to start with your pedal's settings (otherwise factory settings, e.g. master volume 50).
  Never share a dump.

## Build and run

    ./build.sh                                   # Linux build -> out/build
    ./build-windows.sh                           # Windows cross-build (zig) -> out/win/build
    cd py
    python -m gp100sim.make_flash --update OPENGP100.bin [--dump DUMP.bin]    # flash image -> out/flash_base.bin
    python -m gp100sim [--wav guitar.wav] [--backend null] [--fresh]         # the window: sound, screen, knobs, panels

Output goes to `out/` (override with `GP100_SIM_OUT`). To use other firmware sources set `GP100_SOURCES`.
Tests: `python -m pytest -q tests` (about 1 min, after the build and make_flash).

Headless: `out/build/gp100sim-cli --flash F --in di.wav --out out.wav --script steps.txt --screens DIR --perf perf.csv`.
SysEx over TCP (port 47100, 4-byte length + raw SysEx): started by the window, or `python -m gp100sim.serve --flash F`.
Calibration against a pedal: `python -m gp100sim.calibrate` then `python -m gp100sim.fit FILE.json` (read-only on the pedal).

Window keys: Z/X footswitch, Left/Right turn PARA, Return PARA, U J / I K / O L quick knobs, G Global, M Drum, E Edit, V Save, Esc Exit.

Phase 5 (cycle costs from the real ARM build, placement experiments): `perf_emu/README.md`.
