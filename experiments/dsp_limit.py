"""DSP-limit experiment: build chains that sit at the firmware's 72-unit limit, run them in a sim whose limit is lifted
(scratch/exp/src), add cheap effects one by one, and see where the sound crackles or the UI starves.
Run with GP100_SIM_OUT=scratch/exp/out (the lifted build). Prints a JSON file, scratch/exp/result.json."""
import json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sim" / "py")); sys.path.insert(0, str(ROOT / "git/gp100-mods/src"))
os.environ.setdefault("GP100_SIM_OUT", str(ROOT / "scratch/exp/out"))
import shutil, tempfile
from gp100sim import paths, model_file
from gp100sim.core import Sim
from gp100sim.transport import LocalTransport
from gp100mods.editor.protocol import Client

CAT = json.loads((ROOT / "git/gp100-mods/src/gp100mods/data/opengp100_catalog.json").read_text())["families"]
FAM = ["Pre FX", "Dist", "Amp", "NR", "Cab", "EQ", "Mod", "Delay", "Reverb"]
def name(f, a):
    if (f, a) == (0, 21): return "Pre FX:NAM"
    try: return f"{FAM[f]}:{CAT[f][a]['name']}"
    except IndexError: return f"{FAM[f]}:#{a}"

# the firmware's charge table (storage/patch_chain.c), units of 10,000 cycles
PRE = [3,4,8,2,4,4,3,4,4,3,3,2,9,8,4,2,5,4,7,3,6,51]
PRE = PRE[:16] + [0]*0
TAB = {0: [3,4,8,2,4,4,3,4,4,3,3,2,9,8,4,2], 1: [24,12,8,11,14,12,14,11,14,15,18,5,20,9,19,9,15,8,2],
 2: [12,18,12,14,16,16,5,9,13,15,11,23,33,16,20,15,18,17,24,18,9,16,13,19,16,16,14,16,13,17,16,13,22,18,19,12,22,19,18,10,6,4,11,3,18,10],
 3: [2,2], 4: [17], 5: [3,3,3], 6: [6,6,5,3,3,4,4,5,4,3,5,3], 7: [9,2,5,3,3,4,3,4,6,3,5,2], 8: [7,6,7,6,6,6,6,6,6,9]}
def table(f, a):
    if (f, a) == (0, 21): return 35
    if f == 0 and a >= 16: return {16: 5, 17: 4, 18: 7, 19: 3, 20: 6}[a]
    if f == 1 and a == 19: return 21
    return TAB[f][a]
BUDGET = 72

BASES = {   # name: blocks, all well inside the real 8-block limit where possible
 "A  calibration chain (gate comp dist amp cab eq mod)": [(3,0),(0,0),(1,0),(2,0),(4,0),(5,0),(6,0)],
 "B  NAM + cab": [(0,21),(4,0)],
 "C  heavy amp + cab + dist": [(1,1),(2,12),(4,0)],
 "D  amp + cab + delay + reverb": [(2,0),(4,0),(7,0),(8,0),(6,0)],
 "E  two amps + cab": [(2,18),(2,11),(4,0)],
 "F  exactly at 72 (amp cab dist delay gate eq)": [(2,12),(4,0),(1,2),(7,0),(3,0),(5,0)],
}
CHEAP = [(3,0),(3,1),(7,1),(0,3),(0,11),(5,0),(0,0),(6,3),(6,9),(7,3)]   # cheapest first (table 2-3 units)

def main():
    tmp = Path(tempfile.mkdtemp()); flash = tmp / "flash.bin"; shutil.copy(paths.BASE_FLASH, flash)
    sim = Sim(flash); assert sim.boot() == 0; sim.run(0.5)
    model_file.load(sim, paths.SIM / "py/gp100sim/costs/profiled.json")
    pedal = Client(LocalTransport(sim))
    print("model params:", {k: round(v, 3) for k, v in sim.params().items() if k in ("usb_u", "base_cycles", "jitter")})

    def measure(usb, seeds=(1, 2, 3), secs=4.0):
        worst = dict(peak=0, last=0, late=0, passes=1e9)
        for sd in seeds:
            sim.set_param("seed", sd); sim.usb_audio(usb); sim.run(0.5); sim.peak_reset()
            a = sim.stats(); sim.run(secs); b = sim.stats()
            worst["peak"] = max(worst["peak"], b["peak_pct"]); worst["last"] = max(worst["last"], b["last_pct"])
            worst["late"] += b["late"] - a["late"]; worst["passes"] = min(worst["passes"], (b["main_passes"] - a["main_passes"]) / secs)
        sim.usb_audio(False)
        return worst

    def build(blocks):
        pedal.new_patch()
        for i, (f, a) in enumerate(blocks): pedal.insert_block(i, f, a)

    def verdict(m):
        if m["passes"] < 100: return "FROZEN"
        if m["late"] > 0: return "CRACKLE"
        if m["peak"] >= 90: return "tight"
        return "clean"

    out = {}
    build([]); out["empty"] = {u: measure(u == "usb") for u in ("nousb", "usb")}
    print("empty:", out["empty"])
    for bname, base in BASES.items():
        units = sum(table(*b) for b in base)
        assert units <= BUDGET, (bname, units)
        # greedy: what the firmware would have allowed on top (cheap effects within 72 units and 8 blocks)
        rec = {"base": [name(*b) for b in base], "table_units": units, "steps": []}
        chain = list(base)
        for extra in [None] + CHEAP:
            if extra is not None:
                if len(chain) >= 8: break
                chain.append(extra)
            try: build(chain)
            except Exception as e: rec["steps"].append({"added": name(*extra), "error": str(e)}); chain.pop(); continue
            tu = sum(table(*b) for b in chain)
            st = {"added": name(*extra) if extra else "-", "blocks": len(chain), "table_units": tu, "firmware_allows": tu <= BUDGET}
            for u in ("nousb", "usb"):
                m = measure(u == "usb"); st[u] = dict(m, verdict=verdict(m))
            rec["steps"].append(st)
            print(f"{bname[:20]:20} +{st['added'][:22]:22} n={len(chain)} tbl={tu:3} fw={'ok ' if st['firmware_allows'] else 'NO '}"
                  f" noUSB {st['nousb']['peak']:5.1f}% {st['nousb']['verdict']:7} | USB {st['usb']['peak']:5.1f}% {st['usb']['verdict']:7} late={st['usb']['late']} loops/s={st['usb']['passes']:.0f}")
            if st["nousb"]["verdict"] in ("CRACKLE", "FROZEN"): break
        out[bname] = rec
    (ROOT / "scratch/exp/result.json").write_text(json.dumps(out, indent=1))
main()
