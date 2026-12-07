"""Run perf.elf (the real firmware DSP built for the M7 with the firmware's own linker script) in Unicorn and count what
costs cycles: instructions, I-cache and D-cache misses per memory region, uncached and write-through accesses.

    emu = Emu(elf, flash_image)
    result = emu.run([(family, algo), ...], blocks=8, capture=None)      # -> list of per-block, per-effect counter dicts

Memory attributes follow board/board.c BOARD_ConfigMPU: TCM = no cache; OCRAM 0x20200000-0x2020FFFF non-cacheable,
0x20210000+ write-back write-allocate; flash and SDRAM write-back, NO write-allocate. 32 KB 4-way I- and D-cache, 32-byte lines.
Cycles are NOT computed here (see model.py): this file only counts."""
from __future__ import annotations

import collections
import struct
import subprocess
from pathlib import Path

import capstone
from fp64 import Fp64
from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_MEM_READ,
                     UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ_AFTER, UC_HOOK_MEM_FETCH_UNMAPPED, UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED, UC_HOOK_INSN_INVALID)
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_LR, UC_CPU_ARM_CORTEX_M7

LINE, SETS, WAYS = 32, 128, 4          # 32 KB, 4-way
ITCM, DTCM, OCRAM, FLASH, SDRAM = 0x0, 0x20000000, 0x20200000, 0x60000000, 0x80000000
JOB_STRUCT = "<I16II I I I"           # count, block[8] (family, algo), blocks_to_run, capture_addr, capture_size, status


def region(addr: int) -> str:
    if addr < 0x00020000:
        return "itcm"
    if 0x20000000 <= addr < 0x20020000:
        return "dtcm"
    if 0x20200000 <= addr < 0x20210000:
        return "ocram_nc"
    if 0x20210000 <= addr < 0x20240000:
        return "ocram_c"
    if 0x60000000 <= addr < 0x60800000:
        return "flash"
    if 0x80000000 <= addr < 0x82000000:
        return "sdram"
    return "other"


class Cache:
    """Set-associative LRU cache. access() returns (hit, evicted_dirty)."""

    def __init__(self):
        self.sets = [collections.OrderedDict() for _ in range(SETS)]

    def access(self, addr: int, write: bool, allocate_on_write: bool):
        line = addr // LINE
        s = self.sets[line % SETS]
        tag = line // SETS
        if tag in s:
            s.move_to_end(tag)
            if write:
                s[tag] = True
            return True, False
        if write and not allocate_on_write:
            return False, False
        dirty = False
        if len(s) >= WAYS:
            _, dirty = s.popitem(last=False)
        s[tag] = write
        return False, dirty


def load_elf(path):
    """[(vaddr, bytes)] of the PT_LOAD segments (VMA addresses: the startup copy from flash is skipped) + symbols."""
    data = Path(path).read_bytes()
    e_phoff, = struct.unpack_from("<I", data, 0x1C)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from(
            "<8I", data, e_phoff + i * e_phentsize)
        if p_type == 1 and p_filesz:
            segs.append((p_vaddr, data[p_offset:p_offset + p_filesz]))
    out = subprocess.run(["arm-none-eabi-nm", str(path)], capture_output=True, text=True, check=True).stdout
    syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)
    return segs, syms


class Emu:
    COUNTERS = ("instr", "ic_hit", "ic_miss_flash", "ic_miss_sdram", "rd_hit", "rd_miss_flash", "rd_miss_sdram",
                "rd_miss_ocram_c", "wr_hit", "wr_through_sdram", "wr_through_flash", "wr_alloc_ocram_c", "wb_sdram",
                "wb_ocram_c", "rd_itcm", "rd_dtcm", "wr_itcm", "wr_dtcm", "rd_ocram_nc", "wr_ocram_nc", "rd_other", "wr_other")

    def __init__(self, elf, flash_image=None):
        self.elf = elf
        self.segs, self.syms = load_elf(elf)
        self.flash_image = Path(flash_image).read_bytes() if flash_image else b""
        self.cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)

    def _dp_addresses(self):
        """Addresses of the double-precision VFP instructions in the image (Unicorn's M7 has no double-precision FPU)."""
        if getattr(self, "_dp", None) is None:
            out = subprocess.run(["arm-none-eabi-objdump", "-d", str(self.elf)], capture_output=True, text=True, check=True).stdout
            self._dp = []
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3 and ".f64" in parts[2] and parts[2].startswith("v") and not parts[2].startswith(("vldr", "vstr", "vpush", "vpop")):
                    self._dp.append(int(parts[0].strip().rstrip(":"), 16))
        return self._dp

    def _setup(self):
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M7)
        uc.mem_map(0x00000000, 0x20000)
        uc.mem_map(0x20000000, 0x20000)
        uc.mem_map(0x20200000, 0x40000)
        uc.mem_map(FLASH, 0x800000)
        uc.mem_map(SDRAM, 0x2000000)
        uc.mem_map(0xE000E000, 0x1000)
        if self.flash_image:
            uc.mem_write(FLASH, self.flash_image[:0x800000])
        for vaddr, blob in self.segs:
            uc.mem_write(vaddr, blob)
        return uc

    def run(self, blocks, nblocks=8, capture=None, max_instr=2_000_000_000):
        """blocks: [(family, algo)]. capture: bytes of a NAM capture file or None. Returns list (per audio block) of lists
        (per effect position) of counter dicts, plus the whole-block counters under key 'block'."""
        uc = self._setup()
        # FPU on: CPACR CP10/CP11 full access
        uc.mem_write(0xE000ED88, struct.pack("<I", 0xF << 20))
        cap_addr = 0
        if capture:
            cap_addr = 0x607F0000                    # an unused flash area
            uc.mem_write(cap_addr, capture)
        job = [len(blocks)]
        for i in range(8):
            fam, algo = blocks[i] if i < len(blocks) else (0, 0)
            job += [fam, algo]
        job += [nblocks, cap_addr, len(capture) if capture else 0, 0]
        job_addr = self.syms["perf_job"]
        uc.mem_write(job_addr, struct.pack(JOB_STRUCT, *job))

        icache, dcache = Cache(), Cache()
        C = collections.Counter()
        snaps = []
        decode_cache = {}
        mark_addr = self.syms["perf_mark"] & ~1
        done_addr = self.syms["perf_done"] & ~1

        def on_block(uc, addr, size, ud):
            n = decode_cache.get((addr, size))
            if n is None:
                n = sum(1 for _ in self.cs.disasm(bytes(uc.mem_read(addr, size)), addr))
                decode_cache[(addr, size)] = n
            C["instr"] += n
            r = region(addr)
            if r in ("flash", "sdram"):
                for ln in range(addr // LINE, (addr + size - 1) // LINE + 1):
                    hit, _ = icache.access(ln * LINE, False, True)
                    if hit:
                        C["ic_hit"] += 1
                    else:
                        C["ic_miss_" + r] += 1

        def on_read(uc, access, addr, size, value, ud):
            r = region(addr)
            if r in ("flash", "sdram", "ocram_c"):
                hit, dirty = dcache.access(addr, False, True)
                if hit:
                    C["rd_hit"] += 1
                else:
                    C["rd_miss_" + r] += 1
                    if dirty:
                        C["wb_" + ("ocram_c" if r == "ocram_c" else "sdram")] += 1
            else:
                C["rd_" + r] += 1

        def on_write(uc, access, addr, size, value, ud):
            r = region(addr)
            if r in ("flash", "sdram", "ocram_c"):
                hit, dirty = dcache.access(addr, True, r == "ocram_c")
                if hit:
                    C["wr_hit"] += 1
                elif r == "ocram_c":
                    C["wr_alloc_ocram_c"] += 1
                    if dirty:
                        C["wb_ocram_c"] += 1
                else:
                    C["wr_through_" + r] += 1
            else:
                C["wr_" + r] += 1

        def on_mark(uc, addr, size, ud):
            if addr == mark_addr:
                snaps.append((uc.reg_read(UC_ARM_REG_R0) & 0xFFFF, dict(C)))
            else:
                uc.emu_stop()

        fp = Fp64(lambda: C.update(instr=1))

        def on_dp(uc, addr, size, ud):
            if not fp.handle(uc):
                raise RuntimeError(f"unsupported double-precision instruction at {addr:#x}: {bytes(uc.mem_read(addr, 4)).hex()}")
        for addr in self._dp_addresses():
            uc.hook_add(UC_HOOK_CODE, on_dp, begin=addr, end=addr)
        uc.hook_add(UC_HOOK_BLOCK, on_block)
        uc.hook_add(UC_HOOK_MEM_READ, on_read)
        uc.hook_add(UC_HOOK_MEM_WRITE, on_write)
        uc.hook_add(UC_HOOK_CODE, on_mark, begin=mark_addr, end=mark_addr)
        uc.hook_add(UC_HOOK_CODE, on_mark, begin=done_addr, end=done_addr)
        uc.reg_write(UC_ARM_REG_SP, self.syms["__StackTop"] if "__StackTop" in self.syms else 0x20020000 - 16)
        uc.reg_write(UC_ARM_REG_LR, 0xFFFFFFF0)
        uc.emu_start(self.syms["Reset_Handler"] | 1, 0xFFFFFFF0, count=max_instr)
        status = struct.unpack("<I", uc.mem_read(job_addr + 4 * (1 + 16 + 1 + 2), 4))[0]
        if status != 1:
            raise RuntimeError(f"harness ended with status {status}")
        return self._split(snaps, len(blocks))

    @staticmethod
    def _diff(a, b):
        return {k: b.get(k, 0) - a.get(k, 0) for k in Emu.COUNTERS}

    def _split(self, snaps, n_blocks):
        out, start, effect_start = [], None, {}
        cur = None
        for tag, c in snaps:
            kind, idx = tag & 0xF000, tag & 0xFFF
            if kind == 0xA000:
                cur = {"effects": {}}
                start = c
            elif kind == 0xB000:
                effect_start[idx] = c
            elif kind == 0xE000:
                cur["effects"][idx] = self._diff(effect_start[idx], c)
            elif kind == 0xF000:
                cur["block"] = self._diff(start, c)
                out.append(cur)
        return out
