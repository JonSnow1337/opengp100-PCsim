"""Build the sim's flash image: a flashable OpenGP100 update file applied the way Valeton's bootloader does
(sections 0, 2, 3) onto a blank flash, or onto your own SPI flash dump (optional). Inputs are only read. Usage:
    python -m gp100sim.make_flash --update GP100_opengp100-X.bin [--dump spi_flash.bin] [--out flash.bin]
The result holds the factory cabinets, drum banks and factory presets; user data starts empty. Without a dump the
firmware starts with its factory settings (for example master volume 50); a dump brings your pedal's settings."""
import argparse
import struct
from pathlib import Path

SEC_DEST = {0: 0x80000, 2: 0x680000, 3: 0x700000}
FLASH_SIZE = 0x800000


PRESET_AREA = (0x1CC000, 0x2CC000)     # boot animation + factory preset block


def apply_update(flash: bytearray, update: bytes, only_range=None) -> None:
    body = update[0x30:]
    for index, dest in SEC_DEST.items():
        offset, size = struct.unpack_from("<II", body, 8 * index)
        if only_range is None:
            if index == 0:
                flash[0x80000:0x31FAEA] = b"\xff" * (0x31FAEA - 0x80000)
            flash[dest:dest + size] = body[offset:offset + size]
        elif dest <= only_range[0] and only_range[1] <= dest + size:
            start = only_range[0] - dest + offset
            flash[only_range[0]:only_range[1]] = body[start:start + only_range[1] - only_range[0]]


def build(dump: bytes | None, update: bytes, presets_from: bytes | None = None) -> bytes:
    if dump is None:
        dump = b"\xff" * FLASH_SIZE                      # blank flash: the firmware falls back to factory settings
    if len(dump) != FLASH_SIZE:
        raise SystemExit(f"flash dump must be {FLASH_SIZE} bytes")
    flash = bytearray(dump)
    apply_update(flash, update)
    if presets_from is not None:
        apply_update(flash, presets_from, PRESET_AREA)
    return bytes(flash)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    from .paths import DUMP, UPDATE, PRESETS_FROM, BASE_FLASH
    parser.add_argument("--dump", type=Path, default=DUMP if DUMP.exists() else None,
                        help="optional: your own 8 MB SPI flash dump (brings your pedal's settings)")
    parser.add_argument("--update", type=Path, default=UPDATE)
    parser.add_argument("--presets-from", type=Path, default=PRESETS_FROM if PRESETS_FROM.exists() else None,
                        help="another update file: take its factory presets and boot animation")
    parser.add_argument("--out", type=Path, default=BASE_FLASH)
    args = parser.parse_args()
    for name, path in (("--dump", args.dump), ("--update (an OpenGP100 .bin, see README)", args.update)):
        if path is not None and not path.exists():
            raise SystemExit(f"missing {name}: {path}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    extra = args.presets_from.read_bytes() if args.presets_from else None
    args.out.write_bytes(build(args.dump.read_bytes() if args.dump else None, args.update.read_bytes(), extra))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
