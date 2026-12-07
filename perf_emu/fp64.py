"""Double-precision VFP instructions for Unicorn's Cortex-M7, which only has the single-precision FPU.

The firmware is built for the real M7 (FPv5-D16 with double precision), and newlib's float math uses a few double
instructions. Unicorn reports them as invalid; this handler (UC_HOOK_INSN_INVALID) executes them in Python and steps over them.
Only the instructions the firmware really contains are decoded (checked against the ELF by tools/check_fp64 in profile.py).
Values are plain IEEE doubles; fused multiply-add is done as multiply then add (the results only feed the profile)."""
import math
import struct

import unicorn.arm_const as ac

D0, S0 = ac.UC_ARM_REG_D0, ac.UC_ARM_REG_S0


def _bits_to_d(b):
    return struct.unpack("<d", struct.pack("<Q", b))[0]


def _d_to_bits(v):
    return struct.unpack("<Q", struct.pack("<d", v))[0]


def _bits_to_f(b):
    return struct.unpack("<f", struct.pack("<I", b))[0]


def _f_to_bits(v):
    try:
        return struct.unpack("<I", struct.pack("<f", v))[0]
    except OverflowError:
        return 0x7F800000 if v > 0 else 0xFF800000


def _vfp_expand_imm(imm8):
    sign = (imm8 >> 7) & 1
    b = (imm8 >> 6) & 1
    exp = ((~b & 1) << 10) | ((b * 0xFF) << 2) | ((imm8 >> 4) & 3)
    frac = (imm8 & 0xF) << 48
    return (sign << 63) | (exp << 52) | frac


class Fp64:
    def __init__(self, count_instr=None):
        self.count_instr = count_instr      # called once per emulated instruction (for the instruction count)
        self.executed = 0

    def d(self, uc, n):
        return _bits_to_d(uc.reg_read(D0 + n))

    def setd(self, uc, n, v):
        uc.reg_write(D0 + n, _d_to_bits(v))

    def s(self, uc, n):
        return _bits_to_f(uc.reg_read(S0 + n))

    def sets(self, uc, n, v):
        uc.reg_write(S0 + n, _f_to_bits(v))

    def handle(self, uc, user=None):
        """UC_HOOK_INSN_INVALID callback: True when the instruction was a double-precision VFP one and was executed."""
        pc = uc.reg_read(ac.UC_ARM_REG_PC)
        hw1, hw2 = struct.unpack("<HH", bytes(uc.mem_read(pc, 4)))
        if (hw1 & 0xFF00) != 0xEE00 or (hw2 & 0x0E10) != 0x0A00:          # VFP data processing (coproc 10/11)
            return False
        sz = (hw2 >> 8) & 1                                                # 1: double (for conversions: the double side)
        D = (hw1 >> 6) & 1
        vn, vd = hw1 & 0xF, (hw2 >> 12) & 0xF
        N, M = (hw2 >> 7) & 1, (hw2 >> 5) & 1
        vm = hw2 & 0xF
        d, n, m = (D << 4) | vd, (N << 4) | vn, (M << 4) | vm
        opc1 = (hw1 >> 4) & 0xF                                            # p D q r (bits 23:20)
        op = (hw2 >> 6) & 1
        group = opc1 & 0b1011                                              # p, q, r (D is a register bit)
        if not sz:
            # the only single-precision-encoded instruction the M7 emulation lacks: VCVT.F64.F32 Dd, Sm
            if group == 0b1011 and vn == 7 and ((hw2 >> 6) & 3) == 3:
                self.setd(uc, d, self.s(uc, (vm << 1) | M))
                return self._finish(uc, pc)
            return False
        a, b, dd = self.d(uc, n), self.d(uc, m), self.d(uc, d)
        if group == 0b0000:                                                # VMLA / VMLS
            self.setd(uc, d, dd + (-a * b if op else a * b))
        elif group == 0b0001:                                              # VNMLS (op 0) / VNMLA (op 1)
            self.setd(uc, d, (-dd - a * b) if op else (-dd + a * b))
        elif group == 0b0010:                                              # VMUL / VNMUL
            self.setd(uc, d, -(a * b) if op else a * b)
        elif group == 0b0011:                                              # VADD / VSUB
            self.setd(uc, d, a - b if op else a + b)
        elif group == 0b1000:                                              # VDIV
            self.setd(uc, d, a / b if b else (math.nan if a == 0 or a != a else math.copysign(math.inf, a)))
        elif group == 0b1001:                                              # VFNMS (op 0) / VFNMA (op 1)
            self.setd(uc, d, (-dd - a * b) if op else (-dd + a * b))
        elif group == 0b1010:                                              # VFMA / VFMS
            self.setd(uc, d, dd + (-a * b if op else a * b))
        elif group == 0b1011:                                              # extension space
            opc2, opc3 = vn, (hw2 >> 6) & 3
            if not (opc3 & 1):                                             # VMOV.F64 Dd, #imm
                self.setd_bits(uc, d, _vfp_expand_imm((vn << 4) | vm))
            elif opc2 == 0 and opc3 == 1:
                self.setd(uc, d, b)                                        # VMOV.F64 Dd, Dm
            elif opc2 == 0 and opc3 == 3:
                self.setd(uc, d, abs(b))
            elif opc2 == 1 and opc3 == 1:
                self.setd(uc, d, -b)
            elif opc2 == 1 and opc3 == 3:
                self.setd(uc, d, math.sqrt(b) if b >= 0 else math.nan)
            elif opc2 in (4, 5):                                           # VCMP / VCMPE (opc2 5: against zero)
                self._flags(uc, dd, 0.0 if opc2 == 5 else b)
            elif opc2 == 7 and opc3 == 3:                                  # VCVT.F32.F64 Sd, Dm
                self.sets(uc, (vd << 1) | D, b)
            elif opc2 == 8:                                                # VCVT.F64.S32/U32 Dd, Sm
                raw = uc.reg_read(S0 + ((vm << 1) | M))
                if op and raw & 0x80000000:
                    raw -= 1 << 32
                self.setd(uc, d, float(raw))
            elif opc2 in (0xC, 0xD):                                       # VCVT.U32/S32.F64 Sd, Dm
                iv = 0 if b != b else int(b) if abs(b) < 1e18 else (1 << 40) * (1 if b > 0 else -1)
                if opc2 == 0xD:
                    iv = max(-(1 << 31), min((1 << 31) - 1, iv)) & 0xFFFFFFFF
                else:
                    iv = max(0, min((1 << 32) - 1, iv))
                uc.reg_write(S0 + ((vd << 1) | D), iv)
            else:
                return False
        else:
            return False
        return self._finish(uc, pc)

    def _finish(self, uc, pc):
        uc.reg_write(ac.UC_ARM_REG_PC, (pc + 4) | 1)
        self.executed += 1
        if self.count_instr:
            self.count_instr()
        return True

    def setd_bits(self, uc, n, bits):
        uc.reg_write(D0 + n, bits)

    @staticmethod
    def _flags(uc, a, b):
        if a != a or b != b:
            nzcv = 0b0011
        elif a == b:
            nzcv = 0b0110
        elif a < b:
            nzcv = 0b1000
        else:
            nzcv = 0b0010
        fpscr = uc.reg_read(ac.UC_ARM_REG_FPSCR)
        uc.reg_write(ac.UC_ARM_REG_FPSCR, (fpscr & 0x0FFFFFFF) | (nzcv << 28))
