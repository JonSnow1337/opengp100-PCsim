"""Live mode: sound card <-> sim, firmware running in its own thread (see c/sim_live.c)."""
from __future__ import annotations

import ctypes
import threading

import numpy as np

SOURCE_SILENCE, SOURCE_DEVICE, SOURCE_LOOP = 0, 1, 2


class Live:
    def __init__(self, sim, backend: str | None = None):
        self.sim, self.lib = sim, sim.lib
        L = self.lib
        L.sim_live_init.argtypes = [ctypes.c_char_p]
        L.sim_live_device_count.argtypes = [ctypes.c_int]
        L.sim_live_device_name.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        L.sim_live_backend_name.restype = ctypes.c_char_p
        L.sim_live_open.argtypes = [ctypes.c_int] * 5
        L.sim_live_set_trim_db.argtypes = [ctypes.c_float]
        L.sim_live_set_loop.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        L.sim_live_stats.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_float)]
        L.sim_live_record_stop.argtypes = [ctypes.c_char_p]
        self.thread: threading.Thread | None = None
        self.error = None
        if L.sim_live_init(backend.encode() if backend else None):
            raise OSError("no audio backend available")

    @property
    def backend(self) -> str:
        return self.lib.sim_live_backend_name().decode()

    def devices(self, playback: bool) -> list[str]:
        out = []
        for i in range(self.lib.sim_live_device_count(int(playback))):
            buf = ctypes.create_string_buffer(256)
            self.lib.sim_live_device_name(int(playback), i, buf, 256)
            out.append(buf.value.decode(errors="replace"))
        return out

    def open(self, capture_index=-1, playback_index=-1, buffer_frames=128, exclusive=False, use_input=True):
        rc = self.lib.sim_live_open(capture_index, playback_index, buffer_frames, int(exclusive), int(use_input))
        if rc:
            raise OSError(f"cannot open the audio device (code {rc})")

    def start(self):
        if self.lib.sim_live_start():
            raise OSError("cannot start the audio device")
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.lib.sim_live_run()
        except Exception as e:                       # noqa: BLE001
            self.error = e

    def stop(self):
        self.lib.sim_live_stop_request()
        if self.thread:
            self.thread.join(timeout=3)
        self.lib.sim_live_close()

    def set_source(self, source: int):
        self.lib.sim_live_set_source(source)

    def set_input_mode(self, mode: int):
        self.lib.sim_live_set_input_mode(mode)

    def set_trim_db(self, db: float):
        self.lib.sim_live_set_trim_db(db)

    def set_loop(self, stereo: np.ndarray | None):
        if stereo is None:
            self.lib.sim_live_set_loop(None, 0)
            return
        a = np.ascontiguousarray(np.repeat(stereo[:, None], 2, axis=1) if stereo.ndim == 1 else stereo, dtype=np.float32)
        self.lib.sim_live_set_loop(a.ctypes.data, len(a))

    def stats(self) -> dict:
        s = (ctypes.c_uint32 * 4)()
        p = (ctypes.c_float * 2)()
        self.lib.sim_live_stats(s, p)
        return {"underruns": s[0], "overruns": s[1], "starved": s[2], "queued_frames": s[3], "in_peak": p[0], "out_peak": p[1]}

    def record_start(self):
        self.lib.sim_live_record_start()

    def record_stop(self, path) -> bool:
        return self.lib.sim_live_record_stop(str(path).encode()) == 0
