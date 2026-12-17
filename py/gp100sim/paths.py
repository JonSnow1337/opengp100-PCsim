"""Where things are. Everything can be overridden with environment variables.

GP100_MODS     the gp100-mods repo (firmware sources + app). Default: next to the sim folder.
GP100_SIM_OUT  build output and flash images. Default: sim/out
GP100_SIM_DUMP / GP100_SIM_UPDATE / GP100_SIM_PRESETS   inputs of make_flash (see README)
"""
import os
from pathlib import Path

SIM = Path(__file__).resolve().parents[2]
_PARENT = SIM.parent


def _find_repo():
    if os.environ.get("GP100_MODS"):
        return Path(os.environ["GP100_MODS"])
    for cand in (_PARENT / "gp100-mods", _PARENT / "git" / "gp100-mods"):
        if cand.is_dir():
            return cand
    return _PARENT / "gp100-mods"


REPO = _find_repo()
FIRMWARE_SOURCES = REPO / "firmware" / "opengp100" / "sources"
# Author's workspace layout (sim/ next to scratch/): keep output there, outside the sim folder.
_WORKSPACE = (_PARENT / "scratch").is_dir()
SCRATCH = Path(os.environ.get("GP100_SIM_OUT", _PARENT / "scratch" / "sim" if _WORKSPACE else SIM / "out"))
BUILD = SCRATCH / "build"
CLI = BUILD / "gp100sim-cli"
LIB = BUILD / ("libgp100sim.dll" if os.name == "nt" else "libgp100sim.so")
BASE_FLASH = SCRATCH / "flash_base.bin"


def _opt(env, workspace_rel, fallback):
    if os.environ.get(env):
        return Path(os.environ[env])
    p = _PARENT / workspace_rel
    return p if _WORKSPACE and p.exists() else fallback


DUMP = _opt("GP100_SIM_DUMP", "firmware/official/valeton_spi_flash.bin", SIM / "valeton_spi_flash.bin")
UPDATE = _opt("GP100_SIM_UPDATE", "firmware/builds/opengp100/GP100_opengp100-0.3.9_saveas.bin", SIM / "opengp100.bin")
PRESETS_FROM = _opt("GP100_SIM_PRESETS", "scratch/baseline/generated/opengp100_bundled_drums_presets.bin", SIM / "presets.bin")
