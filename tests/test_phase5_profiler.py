"""Phase 5: the ARM profiler (perf_emu). Needs scratch/sim/perfenv2 (perf_emu/setup.sh), arm-none-eabi-gcc and the sim flash image."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PERF = ROOT / "sim" / "perf_emu"
PY = ROOT / "scratch" / "sim" / "perfenv2" / "bin" / "python"
FLASH = ROOT / "scratch" / "sim" / "flash.bin"

pytestmark = pytest.mark.skipif(not (PY.exists() and shutil.which("arm-none-eabi-gcc") and FLASH.exists()),
                                reason="needs perf_emu/setup.sh, arm-none-eabi-gcc and the sim flash image")


@pytest.fixture(scope="module")
def elf():
    path = ROOT / "scratch" / "sim" / "arm" / "perf.elf"
    subprocess.run([str(PERF / "build.sh")], check=True, capture_output=True)
    assert path.exists()
    return path


def profile(elf, chain):
    code = f"""
import sys, json
sys.path.insert(0, {str(PERF)!r})
from emu import Emu
from profile import steady
print(json.dumps(steady(Emu({str(elf)!r}, {str(FLASH)!r}).run({chain!r}, nblocks=5))))
"""
    out = subprocess.run([str(PY), "-c", code], check=True, capture_output=True, text=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_effect_counts_are_plausible(elf):
    c = profile(elf, [(1, 0)])                       # Penesas distortion
    assert 120_000 < c["instr"] < 230_000
    assert c["ic_hit"] > 10_000                      # code runs from cached SDRAM


def test_more_effects_more_instructions(elf):
    one = profile(elf, [(2, 0)])["instr"]
    two = profile(elf, [(2, 0), (1, 0)])["instr"]
    assert two > one * 1.5


def test_repo_untouched():
    repo = ROOT / "git" / "gp100-mods"
    out = subprocess.run(["git", "-C", str(repo), "status", "--short"], capture_output=True, text=True).stdout
    assert out.strip() == ""
