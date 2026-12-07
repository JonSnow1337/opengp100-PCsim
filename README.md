# GP-100 PC simulator

The real OpenGP100 firmware C runs natively on the PC. Only the hardware is replaced. A pedal-clock model decides which
audio blocks are "late" (the crackle). Plan: `notes/PLAN_sim.md`. Status and limits: `notes/SIM_MORNING_REPORT.md`.
Outside the git repo on purpose; builds against `git/gp100-mods/firmware/opengp100/sources`. Output goes to `scratch/sim/`.

Use the repo venv (`PY=~/gp100/git/gp100-mods/.venv/bin/python`).

    ./build.sh                                   # Linux build -> scratch/sim/build
    ./build-windows.sh                           # Windows cross-build (zig) -> scratch/sim/win/build
    cd py && $PY -m gp100sim.make_flash          # flash image (Valeton dump + flashable update) -> scratch/sim/flash_base.bin
    cd py && $PY -m gp100sim [--wav guitar.wav] [--backend null] [--fresh]    # the window (sound, screen, knobs, panels)
    $PY -m pytest -q tests                       # all tests (about 1 min)

Headless: `scratch/sim/build/gp100sim-cli --flash F --in di.wav --out out.wav --script steps.txt --screens DIR --perf perf.csv`.
SysEx over TCP (port 47100, 4-byte length + raw SysEx): started by the window, or `python -m gp100sim.serve --flash F`.
Calibration against a pedal: `python -m gp100sim.calibrate` then `python -m gp100sim.fit FILE.json` (read-only on the pedal).

Window keys: Z/X footswitch, Left/Right turn PARA, Return PARA, U J / I K / O L quick knobs, G Global, M Drum, E Edit, V Save, Esc Exit.

Phase 5 (cycle costs from the real ARM build, placement experiments): `perf_emu/README.md`.
