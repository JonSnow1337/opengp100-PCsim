# perf_emu: the pedal's cycle costs from the real ARM build (phase 5)

The firmware DSP is built for the Cortex-M7 with the firmware's own linker script (so ITCM / OCRAM / SDRAM / flash placement is
the real one) plus a tiny harness (`harness.c`) that builds a chain and runs the real effect processors. Unicorn runs it and
counts instructions and cache misses per memory region (32 KB 4-way I- and D-cache, MPU attributes from `BOARD_ConfigMPU`).
`profile.py` turns the counts into cycles with a few constants fitted to the pedal calibration (`../calibration/*.json`).

    ./setup.sh                      # once: python env (scratch/sim/perfenv2)
    ./build.sh                      # ARM harness -> scratch/sim/arm/perf.elf  (LD=edited.ld ./build.sh OUTDIR for a placement test)
    PY=../../scratch/sim/perfenv2/bin/python
    $PY profile.py --calibration ../calibration/DATE.json --elf ../../scratch/sim/arm/perf.elf --flash ../../scratch/sim/flash.bin \
        --capture ../../scratch/sim/nam_capture.bin [--all --out ../py/gp100sim/costs/profiled.json]
    $PY placement.py --elf OTHER.elf --baseline ../../scratch/sim/arm/perf.elf --model ../py/gp100sim/costs/profiled.json \
        --capture ../../scratch/sim/nam_capture.bin --chain 0:21

Without `--all` it prints counters per calibration chain and the fit (pedal vs model). With `--all` it profiles every effect alone and
writes `profiled.json`, a model file the sim loads like `measured.json` (Tweak tab -> Load model file, or `--model`).
The NAM capture is made from any .nam with `gp100mods.nam.convert.convert_nam`.

Placement experiment: copy `firmware/.../linker/gp100_flexspi.ld`, move a section (e.g. `.ocram_cached` to SDRAM), build with
`LD=...`, compare with `placement.py`. The result is the model's estimate, not a measurement: flash once to confirm.

Limits: instructions are counted, not pipeline-simulated (one CPI for everything, fitted); Unicorn has no double-precision FPU, so
those few instructions are executed in Python (`fp64.py`); the USB interrupt path is not profiled (it lives in the NXP stack, not
in this harness), so the USB share stays the measured constant of the sim model; DMA/bus contention is not modelled.
