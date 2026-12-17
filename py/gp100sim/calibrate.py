"""Measure the real pedal (or the sim) with test chains and write calibration/<date>.json. For the model fit see fit.py.

    python -m gp100sim.calibrate [--usb on|off|both] [--settle 3] [--out FILE] [--repo PATH]    # real pedal (Windows or Linux)
    python -m gp100sim.calibrate --sim-port 47100 --yes                                         # against `gp100sim.serve`

What it does to the pedal: it only changes the pedal's WORKING copy of the current preset (new_patch, insert_block, set_enabled)
and reads DIAGNOSTICS. It never saves, never writes flash and never uploads anything; at the end it recalls the stored preset
so the edits are dropped. Needs OpenGP100 (protocol 6). NAM chains use a capture that is already on the pedal (none: skipped).
Windows audio for the pedal changes the numbers a lot: the script asks you to switch it on or off between the two rounds.
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from pathlib import Path

PRE_FX, DIST, AMP, NR, CAB, EQ, MOD, DELAY, REVERB = range(9)
NAM_INDEX = 21


def _import_repo(repo):
    sys.dont_write_bytecode = True
    if repo:
        sys.path.insert(0, str(Path(repo) / "src"))
    else:
        from . import paths
        sys.path.insert(0, str(paths.REPO / "src"))


def connect_pedal():
    from gp100mods import pedal
    from gp100mods.editor import protocol
    state, text = pedal.status()
    if state not in (pedal.OPENGP100, pedal.OPENGP100_NO_RECOVERY):
        raise SystemExit(f"Not measuring: {text}\nThis needs a pedal running OpenGP100 (0.3.4 or newer).")
    u = pedal.updater()
    device = u.discover()[0]
    midi = u.Midi(device)
    midi.__enter__()
    return protocol.Client(protocol.MidiTransport(u, midi, timeout=1.5)), lambda: midi.__exit__(None, None, None)


def build_chains(cat, nam_capture):
    """[(name, [(family, algorithm index), ...])]"""
    chains = [("empty", [])]
    for fam in range(9):
        effects = [e for e in cat.family_effects(fam) if e.index != NAM_INDEX]
        if effects:
            chains.append((f"{cat.families[fam]}: {effects[0].name}", [(fam, effects[0].index)]))
    amps = sorted(cat.effects(AMP), key=lambda e: -e.cost)[:5]
    chains += [(f"heavy amp: {e.name}", [(AMP, e.index)]) for e in amps]
    if nam_capture is not None:
        chains.append(("NAM", [(PRE_FX, NAM_INDEX)]))
        chains.append(("NAM + cabinet", [(PRE_FX, NAM_INDEX), (CAB, cat.effects(CAB)[0].index)]))
    first = lambda fam: [e for e in cat.effects(fam) if e.index != NAM_INDEX][0].index
    chains.append(("8 blocks", [(fam, first(fam)) for fam in (NR, PRE_FX, DIST, AMP, CAB, EQ, MOD, DELAY)]))
    return chains


def measure_chain(client, name, blocks, nam_capture, settle, seconds, log):
    from gp100mods.editor.protocol import PedalError
    client.new_patch()
    built, refused = [], None
    for position, (fam, algo) in enumerate(blocks):
        try:
            client.insert_block(position, fam, algo)
            built.append((fam, algo))
        except PedalError as error:
            refused = str(error)
            break
    if nam_capture is not None and any(f == PRE_FX and a == NAM_INDEX for f, a in built):
        pos = [i for i, (f, a) in enumerate(built) if f == PRE_FX and a == NAM_INDEX][0]
        patch_params = _capture_param_index(client)
        if patch_params is not None:
            client.set_param(pos, patch_params, float(nam_capture))
    time.sleep(settle)
    client.diagnostics(reset_peaks=True)
    d0 = client.diagnostics()
    time.sleep(seconds)
    d1 = client.diagnostics()
    dt = (d1["uptime_ms"] - d0["uptime_ms"]) / 1000.0 or 1.0
    row = {"name": name, "blocks": built, "refused": refused, "cpu_last": d1["cpu_last"], "cpu_peak": d1["cpu_peak"],
           "nam_peak": d1["nam_peak"], "late_blocks": d1["late_tx_blocks"] - d0["late_tx_blocks"],
           "over_budget_blocks": d1["over_budget_blocks"] - d0["over_budget_blocks"],
           "main_loops_per_s": round((d1["main_loops"] - d0["main_loops"]) / dt, 1),
           "audio_blocks_per_s": round((d1["audio_blocks"] - d0["audio_blocks"]) / dt, 1), "seconds": round(dt, 2)}
    log(f"  {name:34s} last {row['cpu_last']:5.1f}  peak {row['cpu_peak']:5.1f}  late {row['late_blocks']:4d}  "
        f"main loops/s {row['main_loops_per_s']:8.1f}" + (f"   (refused: {refused})" if refused else ""))
    return row


def _capture_param_index(client):
    from gp100mods.editor import model
    for e in model.catalog().effects(PRE_FX):
        if e.index == NAM_INDEX:
            for p in e.params:
                if p.name.lower().startswith("capture"):
                    return p.index
    return None


def find_capture(client):
    for slot in range(1, 11):
        try:
            if client.capture_info(slot - 1):
                return slot
        except Exception:
            return None
    return None


def run(client, usb_rounds, settle, seconds, assume_yes, log=print, nam_anyway=False):
    from gp100mods.editor import model
    cat = model.catalog()
    hello = client.hello()
    if hello["protocol"] < 6:
        raise SystemExit("The pedal firmware is too old for this (needs protocol 6).")
    start = client.status()
    nam_capture = find_capture(client)
    if nam_capture is None and nam_anyway:
        nam_capture = 1                      # the sim charges a NAM block whether or not a capture is loaded
    if nam_capture is None:
        log("No NAM capture is stored on the pedal: the NAM chains are skipped (upload one in the app's Captures page).")
    chains = build_chains(cat, nam_capture)
    result = {"date": datetime.datetime.now().isoformat(timespec="seconds"), "hello": hello,
              "start_position": start["position"], "nam_capture_slot": nam_capture, "rounds": []}
    try:
        for usb in usb_rounds:
            if not assume_yes:
                input(f"\nRound: Windows audio for the GP-100 {'ON' if usb else 'OFF'}.\n"
                      f"In Windows Sound settings {'enable' if usb else 'disable'} the GP-100 playback and recording devices, "
                      f"then press Enter. ")
            log(f"\nWindows audio {'on' if usb else 'off'}:")
            rows = [measure_chain(client, n, b, nam_capture, settle, seconds, log) for n, b in chains]
            result["rounds"].append({"usb_audio": usb, "chains": rows})
    finally:
        try:
            client.recall(start["position"])             # drops the edits; the stored preset is untouched
        except Exception as error:                       # noqa: BLE001
            log(f"Could not restore the preset ({error}); switch preset on the pedal to drop the test edits.")
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--usb", choices=["on", "off", "both"], default="both")
    ap.add_argument("--settle", type=float, default=3.0, help="seconds to wait after building a chain")
    ap.add_argument("--seconds", type=float, default=3.0, help="seconds measured per chain")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--repo", help="path of the gp100-mods repo (default: next to this tool)")
    ap.add_argument("--sim-port", type=int, help="measure a running gp100sim.serve instead of a pedal")
    ap.add_argument("--nam-anyway", action="store_true", help="build the NAM chains even without a stored capture (sim)")
    ap.add_argument("--yes", action="store_true", help="do not wait for you to switch Windows audio (sim only makes sense)")
    a = ap.parse_args(argv)
    _import_repo(a.repo)
    if a.sim_port:
        from .transport import TcpTransport
        from gp100mods.editor.protocol import Client
        t = TcpTransport(port=a.sim_port, timeout=5.0)
        client, close = Client(t), t.close
    else:
        client, close = connect_pedal()
    rounds = {"on": [True], "off": [False], "both": [False, True]}[a.usb]
    try:
        result = run(client, rounds, a.settle, a.seconds, a.yes, nam_anyway=a.nam_anyway)
    finally:
        close()
    out = a.out or Path("calibration") / f"{datetime.date.today().isoformat()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
