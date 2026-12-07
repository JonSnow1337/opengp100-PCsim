"""Ceiling scan: stack the heaviest effects one by one (lifted limit); table units vs real peak, USB audio off and on."""
import sys, json
sys.argv = sys.argv[:1]
src = open(__file__.replace("dsp_ceiling", "dsp_limit")).read().replace("\nmain()\n", "\n")
exec(compile(src, "dsp_limit", "exec"))
import shutil, tempfile
tmp = Path(tempfile.mkdtemp()); flash = tmp / "flash.bin"; shutil.copy(paths.BASE_FLASH, flash)
sim = Sim(flash); sim.boot(); sim.run(0.5)
model_file.load(sim, paths.SIM / "py/gp100sim/costs/profiled.json")
pedal = Client(LocalTransport(sim))
def measure(usb, seeds=(1,2,3), secs=4.0):
    w = dict(peak=0, late=0, passes=1e9)
    for sd in seeds:
        sim.set_param("seed", sd); sim.usb_audio(usb); sim.run(0.5); sim.peak_reset(); a = sim.stats(); sim.run(secs); b = sim.stats()
        w["peak"] = max(w["peak"], b["peak_pct"]); w["late"] += b["late"] - a["late"]; w["passes"] = min(w["passes"], (b["main_passes"]-a["main_passes"])/secs)
    sim.usb_audio(False); return w
SEQ = {"heavy": [(2,12),(1,0),(4,0),(2,18),(2,11),(1,12),(2,32),(1,14)],
       "mixed light": [(2,0),(4,0),(7,0),(8,0),(6,0),(1,1),(5,0),(3,0)]}
res = {}
for label, seq in SEQ.items():
    for n in range(1, len(seq)+1):
        pedal.new_patch()
        for i, b in enumerate(seq[:n]): pedal.insert_block(i, *b)
        tu = sum(table(*b) for b in seq[:n]); m0, m1 = measure(False), measure(True)
        print(f"{label:11} n={n} +{name(*seq[n-1]):18} tbl={tu:3}  noUSB {m0['peak']:5.1f}% late={m0['late']:5} loops/s={m0['passes']:6.0f} | USB {m1['peak']:5.1f}% late={m1['late']:5} loops/s={m1['passes']:6.0f}")
