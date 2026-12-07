"""Profile the calibration chains in Unicorn and fit the cycle model to the pedal's measurements.

    perfenv2/bin/python profile.py --calibration ../calibration/2026-12-07.json --elf ../../scratch/sim/arm/perf.elf \
        --flash ../../scratch/sim/flash.bin --capture ../../scratch/sim/nam_capture.bin --out ../py/gp100sim/costs/profiled.json

Output: counters per chain (steady state, per 64-frame block) and the fitted constants (cycles per instruction, penalty per
cache miss by memory region). Needs unicorn 2.0.x (2.1.x breaks IT blocks when memory hooks are on)."""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emu import Emu  # noqa: E402

BUDGET = 870748.0
NAM = (0, 21)

# the counters the cycle model uses, grouped; fitted penalty per group (cycles per event)
FEATURES = {
    "instr": ["instr"],
    "miss_sdram": ["ic_miss_sdram", "rd_miss_sdram"],
    "miss_flash": ["ic_miss_flash", "rd_miss_flash"],
    "miss_ocram": ["rd_miss_ocram_c", "wr_alloc_ocram_c"],
    "wr_through_sdram": ["wr_through_sdram"],
    "writeback": ["wb_sdram", "wb_ocram_c"],
}


# Penalties the calibration cannot separate from the instruction cost (too few OCRAM-heavy chains): fixed from the notes'
# estimate (OCRAM line fill 10-30 cycles; 12 makes NAM in OCRAM match the pedal) instead of being fitted.
FIXED = {"miss_ocram": 12.0}


def steady(blocks, skip=3):
    rows = blocks[skip:] or blocks[-1:]
    keys = rows[0]["block"].keys()
    return {k: sum(r["block"][k] for r in rows) / len(rows) for k in keys}


def feature_vector(c):
    return [sum(c.get(k, 0) for k in keys) for keys in FEATURES.values()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--calibration", type=Path, required=True)
    ap.add_argument("--elf", type=Path, required=True)
    ap.add_argument("--flash", type=Path, required=True)
    ap.add_argument("--capture", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--blocks", type=int, default=8)
    ap.add_argument("--no-anchor", action="store_true", help="do not add the old NAM-in-SDRAM measurement to the fit")
    ap.add_argument("--all", action="store_true", help="profile every effect alone and write the cost table to --out")
    ap.add_argument("--repo", type=Path, help="repo root for the effect catalog (--all); default: next to the sim")
    a = ap.parse_args(argv)
    cal = json.loads(a.calibration.read_text())
    off = next(r for r in cal["rounds"] if not r["usb_audio"])
    capture = a.capture.read_bytes() if a.capture else None
    emu = Emu(a.elf, a.flash)
    base_pct = next(c for c in off["chains"] if c["name"] == "empty")["cpu_last"]
    base = base_pct / 100.0 * BUDGET
    rows = []
    for chain in off["chains"]:
        blocks = [tuple(b) for b in chain["blocks"]]
        if not blocks:
            continue
        if NAM in blocks and capture is None:
            continue
        result = emu.run(blocks, nblocks=a.blocks, capture=capture)
        c = steady(result)
        measured = chain["cpu_last"] / 100.0 * BUDGET - base          # cycles above the empty chain
        rows.append((chain["name"], blocks, c, measured))
        print(f"{chain['name']:28} instr {c['instr']:9.0f}  measured {measured:9.0f}  "
              + " ".join(f"{k}={v:.0f}" for k, v in c.items() if k != "instr" and v and not k.startswith(("rd_dtcm", "wr_dtcm", "rd_itcm", "wr_itcm", "ic_hit", "rd_hit", "wr_hit"))),
              flush=True)
    if not a.no_anchor:
        # the earlier NAM build with its history in SDRAM (notes/NAM_A2_NOTES.md sections 3 and 5): measured on the pedal about
        # 750,000 cycles per block, counted in the emulator at 363,000 instructions, 2,236 line fills, 6,175 write-through words, 363 write-backs
        rows.append(("anchor: old NAM in SDRAM", [], {"instr": 363000, "rd_miss_sdram": 2236, "wr_through_sdram": 6175, "wb_sdram": 363}, 750000.0))
    X = np.array([feature_vector(c) for _, _, c, _ in rows], dtype=float)
    y = np.array([m for *_, m in rows], dtype=float)
    print("\nfit (non-negative least squares) over", len(rows), "chains")
    names = list(FEATURES)
    fixed_cols = [names.index(k) for k in FIXED]
    y_adj = y - sum(X[:, names.index(k)] * v for k, v in FIXED.items())
    free = [i for i in range(len(names)) if i not in fixed_cols]
    coef = np.zeros(len(names))
    coef[free] = nnls(X[:, free], y_adj)
    for k, v in FIXED.items():
        coef[names.index(k)] = v
    for name, v in zip(FEATURES, coef):
        print(f"  {name:18} {v:8.2f} cycles")
    pred = X @ coef
    for (name, _, _, m), p in zip(rows, pred):
        print(f"  {name:28} measured {m:9.0f}  model {p:9.0f}  ({(p - m) / BUDGET * 100:+.1f} points)")
    cost = lambda c: float(np.dot(feature_vector(c), coef))
    if a.all and a.out:
        write_cost_table(a, emu, capture, coef, base, cost)
    elif a.out:
        a.out.write_text(json.dumps({"base_cycles": base, "penalty": dict(zip(FEATURES, map(float, coef))),
                                     "features": FEATURES}, indent=1))
        print("wrote", a.out)


def write_cost_table(a, emu, capture, coef, base, cost):
    """Profile every effect alone (and NAM + cabinet) with the fitted penalties -> a model file the sim loads."""
    repo = a.repo or Path(__file__).resolve().parents[2] / "git" / "gp100-mods"
    sys.path.insert(0, str(repo / "src"))
    from gp100mods.editor import model
    cat = model.catalog()
    table, cycles = {}, {}
    for fam in range(9):
        for e in cat.family_effects(fam):
            if (fam, e.index) == NAM:
                continue
            try:
                c = steady(emu.run([(fam, e.index)], nblocks=a.blocks))
            except Exception as err:                       # noqa: BLE001
                print(f"  {fam}:{e.index} {e.name}: skipped ({err})")
                continue
            cycles[(fam, e.index)] = cost(c)
            table[f"{fam}:{e.index}"] = round(cycles[(fam, e.index)] / 10000.0, 1)
            print(f"  {fam}:{e.index:<3} {cat.families[fam]:>16} {e.name:22} {cycles[(fam, e.index)] / BUDGET * 100:5.1f} %", flush=True)
    params = {"base_cycles": round(base)}
    if capture:
        nam = cost(steady(emu.run([NAM], nblocks=a.blocks, capture=capture)))
        cab_index = cat.effects(4)[0].index
        both = cost(steady(emu.run([NAM, (4, cab_index)], nblocks=a.blocks, capture=capture)))
        cab = cycles.get((4, cab_index))
        params["nam_units"] = round(nam / 10000.0, 1)
        if cab:
            params["nam_cab_factor"] = round(1.0 + max(0.0, both - nam - cab) / cab, 2)
    a.out.write_text(json.dumps({"_comment": "profiled from the ARM build in Unicorn (sim/perf_emu), fitted to the pedal calibration",
                                 "params": params, "effect_costs": table,
                                 "penalty_cycles": dict(zip(FEATURES, map(float, coef)))}, indent=1))
    print("wrote", a.out, len(table), "effects")


def nnls(X, y, iters=20000):
    """Tiny non-negative least squares (projected gradient with column scaling), no scipy needed."""
    scale = np.maximum(X.max(axis=0), 1.0)
    Xs = X / scale
    w = np.zeros(X.shape[1])
    step = 1.0 / (np.linalg.norm(Xs, 2) ** 2 + 1e-9)
    for _ in range(iters):
        w = np.maximum(0.0, w - step * (Xs.T @ (Xs @ w - y)))
    return w / scale


if __name__ == "__main__":
    main()
