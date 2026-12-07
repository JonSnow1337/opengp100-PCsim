"""Load a performance-model JSON (costs/default.json, costs/measured.json) into a running Sim."""
import json
from pathlib import Path

COSTS = Path(__file__).resolve().parent / "costs"


def load(sim, path=None) -> dict:
    measured = COSTS / "measured.json"          # fitted from a pedal calibration (fit.py); preferred when present
    path = Path(path) if path else (measured if measured.exists() else COSTS / "default.json")
    data = json.loads(path.read_text())
    for name, value in data.get("params", {}).items():
        sim.set_param(name, value)
    for key, units in data.get("effect_costs", {}).items():
        family, algo = (int(x) for x in key.split(":"))
        sim.set_cost(family, algo, float(units))
    return data
