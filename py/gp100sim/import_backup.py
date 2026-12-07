"""Put your pedal's user data (presets, settings, user cabs, captures) into the sim's flash image.

    python -m gp100sim.import_backup MY.ogpbackup [--flash FILE]     (close the sim window first)

Make the backup with the app: Update pedal tab -> Back up user data (pedal connected, not shared with anything else).
The default flash is the one the window uses (scratch/sim/flash.bin). Only the user-data sectors are replaced;
the factory cabinets, drums and firmware in the image stay as they are. The backup file is only read."""
import argparse
import sys
from pathlib import Path

from . import paths


def import_backup(backup: Path, flash_path: Path) -> None:
    """Replace the user-data sectors of the flash image. Raises SystemExit/ValueError with a readable message."""
    tools = paths.FIRMWARE_SOURCES / "tools"
    if not (tools / "user_backup.py").is_file():
        sys.exit(f"Cannot find the backup tools in {tools}")
    sys.path.insert(0, str(tools))
    import user_backup
    import user_data_v1 as ud
    if not flash_path.exists():
        sys.exit(f"{flash_path} does not exist: start the sim once (or run it with --fresh) first.")
    state, assets = user_backup.open_backup(backup)
    image = user_backup.restore_image((state, assets), ud.SCHEMA)
    flash = bytearray(flash_path.read_bytes())
    offset = 0
    for base, count in ud.RANGES:
        n = count * ud.SECTOR_BYTES
        flash[base:base + n] = image[offset:offset + n]
        offset += n
    flash_path.write_bytes(bytes(flash))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("backup", type=Path)
    ap.add_argument("--flash", type=Path, default=paths.SCRATCH / "flash.bin")
    a = ap.parse_args(argv)
    import_backup(a.backup, a.flash)
    print(f"Imported {a.backup.name} into {a.flash}. Start the sim again.")


if __name__ == "__main__":
    main()
