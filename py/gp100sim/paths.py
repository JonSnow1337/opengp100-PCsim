"""Where things are. Everything can be overridden with environment variables."""
import os
from pathlib import Path

ROOT = Path(os.environ.get("GP100_ROOT", Path(__file__).resolve().parents[3]))     # ~/gp100
SIM = ROOT / "sim"
SCRATCH = Path(os.environ.get("GP100_SIM_OUT", ROOT / "scratch" / "sim"))
BUILD = SCRATCH / "build"
CLI = BUILD / "gp100sim-cli"
LIB = BUILD / ("libgp100sim.dll" if os.name == "nt" else "libgp100sim.so")
BASE_FLASH = SCRATCH / "flash_base.bin"
REPO = ROOT / "git" / "gp100-mods"
FIRMWARE_SOURCES = REPO / "firmware" / "opengp100" / "sources"

DUMP = Path(os.environ.get("GP100_SIM_DUMP", ROOT / "firmware" / "official" / "valeton_spi_flash.bin"))
UPDATE = Path(os.environ.get("GP100_SIM_UPDATE", ROOT / "firmware" / "builds" / "opengp100" / "GP100_opengp100-0.3.9_saveas.bin"))
PRESETS_FROM = Path(os.environ.get("GP100_SIM_PRESETS", ROOT / "scratch" / "baseline" / "generated" / "opengp100_bundled_drums_presets.bin"))
