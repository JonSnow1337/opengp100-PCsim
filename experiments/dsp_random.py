"""Random-chain sweep (lifted-limit build): which table units are safe, USB audio off and on? Worst peak per bucket."""
import sys, random, json
sys.argv = sys.argv[:1]
src = open(__file__.replace("dsp_random", "dsp_limit")).read().replace("\nmain()\n", "\n")
exec(compile(src, "dsp_limit", "exec"))
import shutil, tempfile
tmp = Path(tempfile.mkdtemp()); flash = tmp / "flash.bin"; shutil.copy(paths.BASE_FLASH, flash)
sim = Sim(flash); sim.boot(); sim.run(0.5)
model_file.load(sim, paths.SIM / "py/gp100sim/costs/profiled.json")
pedal = Client(LocalTransport(sim))
def measure(usb, seeds=(1, 2), secs=2.5):
    w = dict(peak=0, late=0, passes=1e9)
    for sd in seeds:
        sim.set_param("seed", sd); sim.usb_audio(usb); sim.run(0.4); sim.peak_reset(); a = sim.stats(); sim.run(secs); b = sim.stats()
        w["peak"] = max(w["peak"], b["peak_pct"]); w["late"] += b["late"] - a["late"]; w["passes"] = min(w["passes"], (b["main_passes"]-a["main_passes"])/secs)
    sim.usb_audio(False); return w
pool = [(f, a) for f in range(9) for a in range(len(TAB[f]))] + [(0, 16), (0, 17), (0, 18), (0, 19), (0, 20), (0, 21)]
random.seed(5); rows = []
N = int(os.environ.get("N", "300"))
for k in range(N):
    n = random.randint(2, 8); chain = []
    nam = False
    for _ in range(n):
        b = random.choice(pool)
        if b == (0, 21):
            if nam: continue
            nam = True
        chain.append(b)
    try:
        pedal.new_patch()
        for i, b in enumerate(chain): pedal.insert_block(i, *b)
    except Exception as e:
        continue
    tu = sum(table(*b) for b in chain)
    m0, m1 = measure(False), measure(True)
    rows.append(dict(units=tu, n=len(chain), chain=[name(*b) for b in chain], no=m0, usb=m1))
json.dump(rows, open(ROOT / "scratch/exp/random.json", "w"))
for lo in range(0, 130, 10):
    sel = [r for r in rows if lo <= r["units"] < lo + 10]
    if not sel: continue
    f = lambda key: (max(r[key]["peak"] for r in sel), sum(1 for r in sel if r[key]["late"] > 0))
    (p0, c0), (p1, c1) = f("no"), f("usb")
    print(f"units {lo:3}-{lo+9:3}  chains {len(sel):3} | no USB worst peak {p0:6.1f}% crackle {c0:3} | USB worst peak {p1:6.1f}% crackle {c1:3}")
