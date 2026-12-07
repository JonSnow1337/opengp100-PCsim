"""Placement experiment: how many cycles does a chain take with this ELF (built with an edited linker script)?

    perfenv2/bin/python placement.py --elf scratch/sim/arm_sdram/perf.elf --model ../py/gp100sim/costs/profiled.json \
        --capture scratch/sim/nam_capture.bin --chain 0:21 [--chain 4:0 ...] [--baseline scratch/sim/arm/perf.elf]

Prints the predicted cost of the chain (cycles and % of the block budget above the idle chain) for each ELF."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emu import Emu  # noqa: E402
from profile import BUDGET, FEATURES, feature_vector, steady  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--elf", type=Path, required=True)
    ap.add_argument("--baseline", type=Path, help="a second ELF to compare with (the unedited build)")
    ap.add_argument("--model", type=Path, required=True, help="profiled.json (has the fitted penalties)")
    ap.add_argument("--flash", type=Path, default=Path(__file__).resolve().parents[2] / "scratch/sim/flash.bin")
    ap.add_argument("--capture", type=Path)
    ap.add_argument("--chain", action="append", required=True, help="FAMILY:ALGORITHM, repeat for a chain, e.g. 0:21 --chain 4:0")
    ap.add_argument("--blocks", type=int, default=6)
    a = ap.parse_args(argv)
    data = json.loads(a.model.read_text())
    pen = data["penalty_cycles"]
    base = data["params"]["base_cycles"]
    chain = [tuple(int(x) for x in c.split(":")) for c in a.chain]
    capture = a.capture.read_bytes() if a.capture else None
    for label, elf in (("baseline", a.baseline), ("this build", a.elf)):
        if elf is None:
            continue
        c = steady(Emu(elf, a.flash).run(chain, nblocks=a.blocks, capture=capture))
        cycles = sum(pen[name] * v for name, v in zip(FEATURES, feature_vector(c)))
        misses = {k: round(v) for k, v in c.items() if v and k.split("_")[0] in ("ic", "rd", "wr", "wb") and "hit" not in k and "tcm" not in k}
        print(f"{label:11} {cycles:9.0f} cycles = {cycles / BUDGET * 100:5.1f} % of the block  (idle chain {base / BUDGET * 100:.1f} % -> total "
              f"{(cycles + base) / BUDGET * 100:.1f} %)   instr {c['instr']:.0f}  {misses}")


if __name__ == "__main__":
    main()
