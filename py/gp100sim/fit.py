"""Turn calibration/*.json (from calibrate.py) into a model file (costs/measured.json) the sim loads.

    python -m gp100sim.fit calibration/2026-12-08.json [--out costs/measured.json]

Method (all percentages are % of one block = budget cycles):
  base_cycles       = cpu_last of the empty chain, Windows audio off
  usb_u             = 1 - mean over chains of last(off) / last(on)
  usb_sigma         = from peak/last of the chains with Windows audio on: peak = work / (1 - (u + 3 sigma))
  effect cost       = (cpu_last(off) x budget - base) / 10,000 for a one-effect chain (units of 10,000 cycles); with Windows
                      audio only: cpu_last x (1 - u) first
  nam_units         = same for the NAM chain; nam_cab_factor from the NAM + cabinet chain
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

BUDGET = 870748.0


def fit(data: dict) -> dict:
    off = next((r for r in data["rounds"] if not r["usb_audio"]), None)
    on = next((r for r in data["rounds"] if r["usb_audio"]), None)
    params, costs, notes = {}, {}, []
    ref = off or on
    empty = next(c for c in ref["chains"] if c["name"] == "empty")
    u = 0.0
    if off and on:
        # one reading per chain is noisy (the USB share changes block to block): average the on/off ratio over all chains
        on_by = {c["name"]: c for c in on["chains"]}
        ratios = [c["cpu_last"] / on_by[c["name"]]["cpu_last"] for c in off["chains"]
                  if c["name"] in on_by and on_by[c["name"]]["cpu_last"] > 0 and not c["refused"]]
        u = max(0.0, 1.0 - sum(ratios) / len(ratios)) if ratios else 0.0
        params["usb_u"] = round(u, 3)
        heavy = [c for c in on["chains"] if c["cpu_last"] > 0 and c["cpu_peak"] > c["cpu_last"]]
        sigmas = []
        for c in heavy:
            raw = c["cpu_last"] / 100.0 * (1.0 - u)                 # work as a share of the budget
            if raw > 0.2:
                u_peak = 1.0 - raw / (c["cpu_peak"] / 100.0)
                sigmas.append(max(0.0, (u_peak - u) / 3.0))
        if sigmas:
            params["usb_sigma"] = round(sum(sigmas) / len(sigmas), 3)
    scale = 1.0 if ref is off else (1.0 - u)
    if off:                                         # jitter: peak over ~2000 blocks is about +3 sigma of the work
        spreads = sorted((c["cpu_peak"] / c["cpu_last"] - 1.0) / 3.0 for c in off["chains"]
                         if c["cpu_last"] > 20 and c["blocks"] and not c["refused"])
        if spreads:
            params["jitter"] = round(spreads[len(spreads) // 2], 3)
    if ref["chains"]:                               # main loop: cycles left per pass, median over chains
        per_pass = sorted((1.0 - c["cpu_last"] / 100.0 * scale) * BUDGET * 689.1 / c["main_loops_per_s"]
                          for c in ref["chains"] if c["main_loops_per_s"] > 0)
        params["main_loop_pass_cycles"] = params["main_loop_work_cycles"] = round(per_pass[len(per_pass) // 2])
    params["base_cycles"] = round(empty["cpu_last"] / 100.0 * BUDGET * scale)
    base = params["base_cycles"]
    nam_units = cab_units = None
    for c in ref["chains"]:
        raw = c["cpu_last"] / 100.0 * BUDGET * scale
        if c["refused"] or len(c["blocks"]) != 1:
            continue
        fam, algo = c["blocks"][0]
        units = max(0.0, (raw - base) / 10000.0)
        if fam == 0 and algo == 21:
            nam_units = units
        else:
            costs[f"{fam}:{algo}"] = round(units, 1)
        if fam == 4:
            cab_units = units
    if nam_units is not None:
        params["nam_units"] = round(nam_units, 1)
        both = next((c for c in ref["chains"] if c["name"] == "NAM + cabinet" and not c["refused"]), None)
        if both and cab_units:
            raw = both["cpu_last"] / 100.0 * BUDGET * scale
            params["nam_cab_factor"] = round(1.0 + max(0.0, (raw - base - nam_units * 10000.0 - cab_units * 10000.0)) / (cab_units * 10000.0), 2)
    return {"_comment": f"fitted from a calibration run of {data.get('date')}", "params": params, "effect_costs": costs}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("calibration", type=Path)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "costs" / "measured.json")
    a = ap.parse_args(argv)
    result = fit(json.loads(a.calibration.read_text()))
    a.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(result["params"], indent=1))
    print(f"{len(result['effect_costs'])} effect costs; wrote {a.out}")


if __name__ == "__main__":
    main()
