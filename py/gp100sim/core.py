"""ctypes wrapper of the sim library (libgp100sim.so / gp100sim.dll). One sim per process: the firmware's state is global
and its flash and SDRAM sit at fixed addresses."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

import numpy as np

from . import paths

BLOCK_FRAMES = 64
RATE = 44100
DISPLAY_W, DISPLAY_H = 128, 160

BUTTONS = {"FOOTSWITCH_MINUS": 0, "FOOTSWITCH_PLUS": 1, "GLOBAL": 2, "DRUM": 3, "EXIT": 4, "EDIT": 5, "SAVE": 6, "PARA": 7,
           "FS1": 0, "FS2": 1}
ENCODERS = {"QUICK_1": 0, "QUICK_2": 1, "QUICK_3": 2, "PARA": 3}

READ_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32))
WRITE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32))


class _Io(ctypes.Structure):
    _fields_ = [("user", ctypes.c_void_p), ("read_block", READ_CB), ("write_block", WRITE_CB)]


class Sim:
    _instance = None

    def __init__(self, flash: str | os.PathLike, lib: str | os.PathLike | None = None):
        if Sim._instance is not None:
            raise RuntimeError("only one Sim per process")
        Sim._instance = self
        self.lib = ctypes.CDLL(str(lib or paths.LIB))
        L = self.lib
        L.sim_init.argtypes = [ctypes.c_char_p, ctypes.c_int]
        L.sim_boot.restype = ctypes.c_int
        L.sim_run_seconds.argtypes = [ctypes.c_double]
        L.sim_now_seconds.restype = ctypes.c_double
        L.sim_button.argtypes = [ctypes.c_int, ctypes.c_int]
        L.sim_encoder_step_ex.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        L.sim_expression.argtypes = [ctypes.c_int]
        L.sim_midi_in.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        L.sim_midi_out.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        L.sim_midi_out.restype = ctypes.c_size_t
        L.sim_usb_audio_set.argtypes = [ctypes.c_int]
        L.sim_perf_set.argtypes = [ctypes.c_char_p, ctypes.c_double]
        L.sim_perf_get.argtypes = [ctypes.c_char_p]
        L.sim_perf_get.restype = ctypes.c_double
        L.sim_perf_set_cost.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_double]
        L.sim_perf_last_usb_share.restype = ctypes.c_double
        L.sim_perf_param_name.argtypes = [ctypes.c_int]
        L.sim_perf_param_name.restype = ctypes.c_char_p
        L.sim_display_pixels.restype = ctypes.POINTER(ctypes.c_uint16)
        L.sim_display_frames.restype = ctypes.c_uint32
        L.sim_display_on.restype = ctypes.c_int
        L.sim_main_passes.restype = ctypes.c_uint32
        L.sim_reset_requested.restype = ctypes.c_int
        L.sim_flash_erase_count.restype = ctypes.c_uint32
        L.sim_flash_program_count.restype = ctypes.c_uint32
        self.flash = str(flash)
        rc = L.sim_init(self.flash.encode(), 0)
        if rc:
            raise OSError(f"cannot open the flash image {flash} (code {rc}); it must be an 8 MB file")
        self.audio_in: np.ndarray | None = None
        self._in_pos = 0
        self.gain = 1.0
        self.capture = False
        self._out: list[np.ndarray] = []
        self._io = _Io(None, READ_CB(self._read), WRITE_CB(self._write))
        L.sim_set_io(ctypes.byref(self._io))
        self.booted = False

    # ---- audio
    def _read(self, _user, block):
        n = BLOCK_FRAMES
        out = np.ctypeslib.as_array(block, shape=(n * 2,))
        if self.audio_in is None or self._in_pos >= len(self.audio_in):
            out[:] = 0
        else:
            seg = self.audio_in[self._in_pos:self._in_pos + n]
            if len(seg) < n:
                seg = np.vstack([seg, np.zeros((n - len(seg), 2))])
            out[:] = np.clip(np.rint(seg.reshape(-1) * self.gain * 8388607.0), -8388608, 8388607).astype(np.int32)
        self._in_pos += n

    def _write(self, _user, block):
        if self.capture:
            self._out.append(np.ctypeslib.as_array(block, shape=(BLOCK_FRAMES * 2,)).astype(np.float64).reshape(-1, 2) / 8388608.0)

    def set_input(self, audio: np.ndarray | None, gain_db: float = 0.0):
        """audio: float array (frames, 2) or (frames,) mono; None = silence. Starts from the first block after this call."""
        if audio is not None and audio.ndim == 1:
            audio = np.repeat(audio[:, None], 2, axis=1)
        self.audio_in, self._in_pos, self.gain = audio, 0, 10 ** (gain_db / 20)

    def start_capture(self):
        self.capture, self._out = True, []

    def take_output(self) -> np.ndarray:
        out = np.vstack(self._out) if self._out else np.zeros((0, 2))
        self._out = []
        return out

    # ---- running
    def boot(self) -> int:
        rc = self.lib.sim_boot()
        self.booted = True
        return rc

    def run(self, seconds: float):
        self.lib.sim_run_seconds(seconds)

    @property
    def now(self) -> float:
        return self.lib.sim_now_seconds()

    @property
    def reset_requested(self) -> bool:
        return bool(self.lib.sim_reset_requested())

    def stats(self) -> dict:
        s = (ctypes.c_uint32 * 8)()
        self.lib.sim_audio_get_stats(s)
        b = s[0] or 1
        return {"budget": s[0], "last": s[1], "peak": s[2], "last_pct": 100.0 * s[1] / b, "peak_pct": 100.0 * s[2] / b,
                "over_budget": s[3], "late": s[4], "blocks": s[5], "main_passes": self.lib.sim_main_passes(),
                "flash_erases": self.lib.sim_flash_erase_count(), "flash_programs": self.lib.sim_flash_program_count()}

    def peak_reset(self):
        self.lib.sim_audio_peak_reset()

    # ---- controls
    def button(self, name: str | int, down: bool):
        self.lib.sim_button(BUTTONS[name] if isinstance(name, str) else name, int(down))

    def click(self, name: str, hold_s: float = 0.12):
        self.button(name, True)
        self.run(hold_s)
        self.button(name, False)
        self.run(0.05)

    def turn(self, name: str, steps: int, interval_ticks: int = 1100):
        self.lib.sim_encoder_step_ex(ENCODERS[name], steps, interval_ticks)
        self.run(abs(steps) * interval_ticks * 200e-6 + 0.1)

    def expression(self, value: int):
        self.lib.sim_expression(value)

    # ---- display
    def screen(self) -> np.ndarray:
        """Upright picture, shape (128, 160, 3) uint8."""
        raw = np.ctypeslib.as_array(self.lib.sim_display_pixels(), shape=(DISPLAY_H, DISPLAY_W)).copy()
        up = np.rot90(raw, 1)          # memory is the picture rotated clockwise: rotate it back
        r = ((up >> 11) & 31) * 255 // 31
        g = ((up >> 5) & 63) * 255 // 63
        b = (up & 31) * 255 // 31
        return np.stack([r, g, b], axis=-1).astype(np.uint8)

    def display_frames(self) -> int:
        return self.lib.sim_display_frames()

    # ---- MIDI / SysEx
    def midi_in(self, data: bytes):
        self.lib.sim_midi_in(bytes(data), len(data))

    def midi_out(self) -> bytes | None:
        buf = ctypes.create_string_buffer(4096)
        n = self.lib.sim_midi_out(buf, 4096)
        return buf.raw[:n] if n else None

    # ---- model
    def set_param(self, name: str, value: float):
        if self.lib.sim_perf_set(name.encode(), float(value)) != 0:
            raise KeyError(f"unknown model parameter {name}")

    def get_param(self, name: str) -> float:
        return self.lib.sim_perf_get(name.encode())

    def params(self) -> dict:
        out, i = {}, 0
        while True:
            name = self.lib.sim_perf_param_name(i)
            if not name:
                return out
            out[name.decode()] = self.lib.sim_perf_get(name)
            i += 1

    def set_cost(self, family: int, algorithm: int, units: float):
        self.lib.sim_perf_set_cost(family, algorithm, units)

    def usb_audio(self, on: bool):
        self.lib.sim_usb_audio_set(int(on))

    def last_chain(self):
        fam, alg = (ctypes.c_int * 16)(), (ctypes.c_int * 16)()
        cyc = (ctypes.c_double * 16)()
        n = self.lib.sim_perf_last_chain(fam, alg, cyc, 16)
        return [(fam[i], alg[i], cyc[i]) for i in range(n)]

    def usb_share(self) -> float:
        return self.lib.sim_perf_last_usb_share()
