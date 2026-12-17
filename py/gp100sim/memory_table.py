"""Memory use per region of an OpenGP100 ARM build, read from its ELF (needs arm-none-eabi-objdump):
    python -m gp100sim.memory_table path/to/gp100_stock_slot.elf [--out FILE.json]
Regions come from the linker script's MEMORY block; a section counts for the region of its VMA (run address); sections that
are copied from flash at startup (.data, ITCM code) also count in flash by their LMA (load address)."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from . import paths

REGIONS = [("ITCM", 0x00000000, 0x20000), ("DTCM", 0x20000000, 0x20000), ("OCRAM", 0x20200000, 0x40000),
           ("SDRAM", 0x80000000, 0x2000000), ("Flash (firmware part)", 0x60000000, 0x133DDC)]


def linker_regions(script: Path):
    text = script.read_text()
    m = re.search(r"MEMORY\s*{(.*?)}", text, re.S)
    out = {}
    for name, org, length in re.findall(r"(\w+)\s*\(\w+\)\s*:\s*ORIGIN\s*=\s*([^,]+),\s*LENGTH\s*=\s*([^\n/]+)", m.group(1)) if m else []:
        out[name] = (org.strip(), length.strip())
    return out


def sections(elf: Path):
    text = subprocess.run(["arm-none-eabi-objdump", "-h", str(elf)], capture_output=True, text=True, check=True).stdout
    rows = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+[0-9a-f]+\s+2\*\*\d+", line)
        if m and i + 1 < len(lines) and "ALLOC" in lines[i + 1]:
            rows.append((m.group(1), int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16)))
    return rows


def table(elf: Path) -> dict:
    secs = [s for s in sections(elf) if s[1] > 0]
    out = []
    for name, base, size in REGIONS:
        used, top = 0, []
        for sname, ssize, vma, lma in secs:
            addr = lma if name.startswith("Flash") else vma
            if name.startswith("Flash") and not (0x60000000 <= lma < 0x60000000 + size):
                continue
            if base <= addr < base + size:
                used += ssize
                top.append((sname, ssize))
        top.sort(key=lambda t: -t[1])
        out.append({"name": name, "size": size, "used": used, "free": size - used, "top": top[:6]})
    return {"elf": elf.name, "regions": out}


def newest_elf():
    found = sorted(paths.SCRATCH.glob("**/gp100_stock_slot.elf"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("elf", type=Path, nargs="?")
    ap.add_argument("--out", type=Path, default=paths.SCRATCH / "memory.json")
    a = ap.parse_args(argv)
    elf = a.elf or newest_elf()
    if not elf:
        sys.exit("no ELF given and none found under the output folder")
    t = table(elf)
    a.out.write_text(json.dumps(t, indent=1))
    for r in t["regions"]:
        print(f"{r['name']:24s} {r['used']:>9,} of {r['size']:>10,}  free {r['free']:>10,}")
    print(f"({elf}) -> {a.out}")


if __name__ == "__main__":
    main()
