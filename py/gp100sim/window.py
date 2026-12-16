"""Simulator window:  python -m gp100sim [--flash FILE] [--wav FILE | --input device] [--backend null] [--port 47100]
(from ~/gp100/sim/py with the repo's .venv; on Windows with the Windows .venv of the app, which has PySide6).

Left: the pedal screen (4x) and the controls. Right: Audio, Performance and Tweak panels.
Keys: Z / X footswitch - / +, Left / Right turn PARA, Return press PARA (hold = long press), U J / I K / O L quick knobs 1 2 3 up / down,
      G Global, M Drum, E Edit, V Save, Esc Exit."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import shutil
import struct
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from . import model_file, paths
from .core import Sim
from .live import SOURCE_DEVICE, SOURCE_LOOP, SOURCE_SILENCE, Live
from .transport import DEFAULT_PORT, LiveTransport, SimServer

SCALE = 4
FAMILIES = ["Pre FX", "Drive", "Amp", "Noise", "Cab", "EQ", "Mod", "Delay", "Reverb"]
KEYS = {Qt.Key_Z: ("FS1", None), Qt.Key_X: ("FS2", None), Qt.Key_G: ("GLOBAL", None), Qt.Key_M: ("DRUM", None),
        Qt.Key_E: ("EDIT", None), Qt.Key_V: ("SAVE", None), Qt.Key_Escape: ("EXIT", None), Qt.Key_Return: ("PARA", None),
        Qt.Key_Enter: ("PARA", None)}
TURN_KEYS = {Qt.Key_Left: ("PARA", -1), Qt.Key_Right: ("PARA", 1), Qt.Key_U: ("QUICK_1", 1), Qt.Key_J: ("QUICK_1", -1),
             Qt.Key_I: ("QUICK_2", 1), Qt.Key_K: ("QUICK_2", -1), Qt.Key_O: ("QUICK_3", 1), Qt.Key_L: ("QUICK_3", -1)}


def effect_namer():
    """name(family, algorithm) from the app's catalog when the repo is there, else plain numbers."""
    try:
        sys.dont_write_bytecode = True
        src = str(paths.REPO / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from gp100mods.editor import model
        cat = model.catalog()
        return lambda f, a: (cat.by_index(f, a).name if hasattr(cat, "by_index") else next((e.name for e in cat.effects(f) if e.index == a), f"{f}:{a}"))
    except Exception:                              # noqa: BLE001
        return lambda f, a: f"{f}:{a}"


class ScreenWidget(QtWidgets.QWidget):
    """The 160x128 panel picture, scaled."""

    def __init__(self, sim):
        super().__init__()
        self.sim, self.image, self.frames = sim, None, -1
        self.setFixedSize(160 * SCALE, 128 * SCALE)

    def refresh(self):
        n = self.sim.display_frames()
        if n == self.frames:
            return
        self.frames = n
        px = np.ascontiguousarray(self.sim.screen())
        self.image = QtGui.QImage(px.data, 160, 128, 160 * 3, QtGui.QImage.Format_RGB888).copy()
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(10, 12, 16))
        if self.image is not None:
            p.drawImage(self.rect(), self.image)


class Knob(QtWidgets.QWidget):
    """A knob: the mouse wheel turns it, pressing it presses the encoder (hold = long press)."""

    def __init__(self, label, on_turn, on_press=None, size=72):
        super().__init__()
        self.label, self.on_turn, self.on_press, self.angle, self.down = label, on_turn, on_press, 0.0, False
        self.setFixedSize(size, size + 16)
        self.setToolTip("mouse wheel turns" + (", click presses (hold = long press)" if on_press else ""))

    def wheelEvent(self, e):
        steps = 1 if e.angleDelta().y() > 0 else -1
        self.angle += steps * 18
        self.on_turn(steps)
        self.update()

    def mousePressEvent(self, e):
        if self.on_press:
            self.down = True
            self.on_press(True)
            self.update()

    def mouseReleaseEvent(self, e):
        if self.on_press and self.down:
            self.down = False
            self.on_press(False)
            self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = QtCore.QRectF(4, 4, self.width() - 8, self.width() - 8)
        p.setBrush(QtGui.QColor(70, 74, 82) if self.down else QtGui.QColor(44, 48, 56))
        p.setPen(QtGui.QPen(QtGui.QColor(200, 150, 60), 2))
        p.drawEllipse(r)
        p.save()
        p.translate(r.center())
        p.rotate(self.angle)
        p.setPen(QtGui.QPen(QtGui.QColor(240, 240, 240), 3))
        p.drawLine(0, 0, 0, int(-r.width() / 2 + 6))
        p.restore()
        p.setPen(QtGui.QColor(200, 200, 200))
        p.drawText(QtCore.QRect(0, self.width(), self.width(), 16), Qt.AlignCenter, self.label)


class LoadGraph(QtWidgets.QWidget):
    """Block load history: % of the 1.45 ms block per audio block; red = late block (crackle)."""

    def __init__(self, seconds=8, per_second=30):
        super().__init__()
        self.last = deque(maxlen=seconds * per_second)
        self.peak = deque(maxlen=seconds * per_second)
        self.late = deque(maxlen=seconds * per_second)
        self.setMinimumSize(380, 130)

    def add(self, last, peak, late):
        self.last.append(last); self.peak.append(peak); self.late.append(late)
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(18, 20, 26))
        h, w, top = self.height(), self.width(), 130.0
        y = lambda v: h - 14 - (h - 20) * min(v, top) / top
        p.setPen(QtGui.QPen(QtGui.QColor(90, 90, 40), 1, Qt.DashLine))
        p.drawLine(0, int(y(100)), w, int(y(100)))
        p.drawLine(0, int(y(93.75)), w, int(y(93.75)))
        p.setPen(QtGui.QColor(150, 150, 150))
        for v in (0, 50, 100):
            p.drawText(2, int(y(v)) - 1, f"{v}%")
        n = len(self.last)
        if n < 2:
            return
        step = w / max(1, self.last.maxlen - 1)
        for series, color in ((self.peak, QtGui.QColor(140, 100, 40)), (self.last, QtGui.QColor(90, 200, 110))):
            p.setPen(QtGui.QPen(color, 2))
            pts = [QtCore.QPointF(i * step, y(v)) for i, v in enumerate(series)]
            p.drawPolyline(pts)
        p.setPen(QtGui.QPen(QtGui.QColor(230, 60, 60), 3))
        for i, late in enumerate(self.late):
            if late:
                p.drawLine(int(i * step), h - 12, int(i * step), h - 2)


class Window(QtWidgets.QMainWindow):
    restartWith = QtCore.Signal(list)         # from the server thread: restart the sim with these extra arguments
    installLine = QtCore.Signal(str)          # progress text of "Install firmware file..."

    def __init__(self, sim: Sim, live: Live, args, pedal=None):
        super().__init__()
        self.sim, self.live, self.args, self.pedal = sim, live, args, pedal
        self.restartWith.connect(self.restart)
        self.installLine.connect(lambda text: self.tweak_status.setText(text))
        self.namer = effect_namer()
        self.io_lock = threading.Lock()
        self.server = None
        self.setWindowTitle("GP-100 simulator (OpenGP100 on the PC)")
        self.last_late, self.last_blocks, self.last_passes, self.last_t = 0, 0, 0, time.monotonic()
        self.flash_late_until = 0.0
        root = QtWidgets.QWidget()
        self.setCentralWidget(root)
        lay = QtWidgets.QHBoxLayout(root)
        left = QtWidgets.QVBoxLayout()
        lay.addLayout(left)
        self.screen = ScreenWidget(sim)
        left.addWidget(self.screen)
        left.addLayout(self._controls())
        self.late_label = QtWidgets.QLabel("")
        left.addWidget(self.late_label)
        left.addStretch(1)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._audio_tab(), "Audio")
        self.tabs.addTab(self._perf_tab(), "Performance")
        self.tabs.addTab(self._tweak_tab(), "Tweak")
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)
        self.setFocusPolicy(Qt.StrongFocus)

    # ---- controls
    def _controls(self):
        grid = QtWidgets.QGridLayout()
        knobs = QtWidgets.QHBoxLayout()
        for i, name in enumerate(("QUICK_1", "QUICK_2", "QUICK_3")):
            knobs.addWidget(Knob(f"Quick {i + 1}", lambda s, n=name: self.turn(n, s)))
        knobs.addWidget(Knob("PARA", lambda s: self.turn("PARA", s), lambda down: self.sim.button("PARA", down), size=84))
        grid.addLayout(knobs, 0, 0, 1, 8)
        row = QtWidgets.QHBoxLayout()
        for label, name in (("Global", "GLOBAL"), ("Drum", "DRUM"), ("Exit", "EXIT"), ("Edit", "EDIT"), ("Save", "SAVE"),
                            ("FS −", "FS1"), ("FS +", "FS2")):
            b = QtWidgets.QPushButton(label)
            b.setFocusPolicy(Qt.NoFocus)
            b.pressed.connect(lambda n=name: self.sim.button(n, True))
            b.released.connect(lambda n=name: self.sim.button(n, False))
            row.addWidget(b)
        grid.addLayout(row, 1, 0, 1, 8)
        exp = QtWidgets.QHBoxLayout()
        exp.addWidget(QtWidgets.QLabel("Expression"))
        self.exp = QtWidgets.QSlider(Qt.Horizontal)
        self.exp.setRange(0, 4095)
        self.exp.setValue(2048)
        self.exp.setFocusPolicy(Qt.NoFocus)
        self.exp.valueChanged.connect(self.sim.expression)
        exp.addWidget(self.exp)
        grid.addLayout(exp, 2, 0, 1, 8)
        return grid

    def turn(self, name, steps):
        self.sim.lib.sim_encoder_step_ex(__import__("gp100sim.core", fromlist=["ENCODERS"]).ENCODERS[name], steps, 400)

    def keyPressEvent(self, e):
        if e.isAutoRepeat():
            return
        if e.key() in KEYS:
            self.sim.button(KEYS[e.key()][0], True)
        elif e.key() in TURN_KEYS:
            self.turn(*TURN_KEYS[e.key()])
        else:
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.isAutoRepeat():
            return
        if e.key() in KEYS:
            self.sim.button(KEYS[e.key()][0], False)
        else:
            super().keyReleaseEvent(e)

    # ---- audio tab
    def _audio_tab(self):
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.backend_label = QtWidgets.QLabel(f"audio backend: {self.live.backend}")
        f.addRow(self.backend_label)
        self.source = QtWidgets.QComboBox()
        self.source.addItems(["Guitar input (sound card)", "WAV loop", "Silence"])
        self.source.currentIndexChanged.connect(self.apply_audio)
        f.addRow("Input source", self.source)
        self.in_dev, self.out_dev = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        self.in_dev.addItems(["(default)"] + self.live.devices(False))
        self.out_dev.addItems(["(default)"] + self.live.devices(True))
        f.addRow("Input device", self.in_dev)
        f.addRow("Output device", self.out_dev)
        self.in_ch = QtWidgets.QComboBox()
        self.in_ch.addItems(["Left channel (mono guitar)", "Right channel", "Stereo"])
        self.in_ch.currentIndexChanged.connect(lambda i: self.live.set_input_mode(i))
        f.addRow("Input channel", self.in_ch)
        self.buf = QtWidgets.QComboBox()
        self.buf.addItems(["64", "128", "256", "512", "1024"])
        self.buf.setCurrentText("256")
        f.addRow("Sound card buffer (frames)", self.buf)
        self.lat = QtWidgets.QComboBox()
        self.lat.addItems(["low (4 blocks)", "normal (8 blocks)", "safe (16 blocks)"])
        self.lat.setCurrentIndex(1)
        self.lat.currentIndexChanged.connect(lambda i: self.sim.lib.sim_live_set_target_blocks((4, 8, 16)[i]))
        f.addRow("Queue ahead of the card", self.lat)
        self.excl = QtWidgets.QCheckBox("Exclusive mode (Windows, lowest latency)")
        f.addRow(self.excl)
        reopen = QtWidgets.QPushButton("Apply devices / buffer")
        reopen.clicked.connect(self.reopen)
        f.addRow(reopen)
        self.trim = QtWidgets.QSlider(Qt.Horizontal)
        self.trim.setRange(-300, 300)
        self.trim.valueChanged.connect(lambda v: (self.live.set_trim_db(v / 10), self.trim_label.setText(f"{v / 10:+.1f} dB")))
        self.trim_label = QtWidgets.QLabel("+0.0 dB")
        row = QtWidgets.QHBoxLayout(); row.addWidget(self.trim); row.addWidget(self.trim_label)
        f.addRow("Input gain trim", row)
        wav = QtWidgets.QPushButton("Choose WAV for the loop...")
        wav.clicked.connect(self.choose_wav)
        f.addRow(wav)
        self.in_meter, self.out_meter = QtWidgets.QProgressBar(), QtWidgets.QProgressBar()
        for m in (self.in_meter, self.out_meter):
            m.setRange(-60, 0); m.setFormat("%v dB")
        f.addRow("Input level", self.in_meter)
        f.addRow("Output level", self.out_meter)
        self.rec = QtWidgets.QPushButton("Record output")
        self.rec.setCheckable(True)
        self.rec.toggled.connect(self.toggle_record)
        f.addRow(self.rec)
        self.audio_status = QtWidgets.QLabel("")
        f.addRow(self.audio_status)
        return w

    def apply_audio(self, *_):
        i = self.source.currentIndex()
        self.live.set_source((SOURCE_DEVICE, SOURCE_LOOP, SOURCE_SILENCE)[i])

    def reopen(self):
        was = self.live.thread is not None and self.live.thread.is_alive()
        if was:
            self.live.stop()
        use_input = self.source.currentIndex() == 0
        try:
            self.live.open(self.in_dev.currentIndex() - 1, self.out_dev.currentIndex() - 1, int(self.buf.currentText()),
                           self.excl.isChecked(), use_input)
            self.live.start()
            self.apply_audio()
            self.audio_status.setText("")
        except OSError as e:
            self.audio_status.setText(str(e))

    def choose_wav(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "WAV file (guitar, mono or stereo)", "", "WAV (*.wav)")
        if path:
            self.load_wav(path)

    def load_wav(self, path):
        from .testsig import read_wav
        w = read_wav(path)
        self.live.set_loop(w if w.shape[1] == 2 else np.repeat(w, 2, axis=1))
        self.source.setCurrentIndex(1)

    def toggle_record(self, on):
        if on:
            self.live.record_start()
            self.rec.setText("Stop recording")
        else:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save the recording", "recording.wav", "WAV (*.wav)")
            if path and not self.live.record_stop(path):
                self.audio_status.setText("could not write the recording")
            self.rec.setText("Record output")

    # ---- performance tab
    def _perf_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.graph = LoadGraph()
        v.addWidget(self.graph)
        self.perf_text = QtWidgets.QLabel("")
        self.perf_text.setTextFormat(Qt.RichText)
        v.addWidget(self.perf_text)
        self.chain = QtWidgets.QTableWidget(0, 3)
        self.chain.setHorizontalHeaderLabels(["Effect", "Family", "Cost (% of block)"])
        self.chain.horizontalHeader().setStretchLastSection(True)
        self.chain.setMaximumHeight(210)
        v.addWidget(self.chain)
        self.pool_label = QtWidgets.QLabel("")
        v.addWidget(self.pool_label)
        self.mem = QtWidgets.QTableWidget(0, 4)
        self.mem.setHorizontalHeaderLabels(["Memory", "Used (bytes)", "Size", "Free"])
        self.mem.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.mem)
        self.load_memory()
        return w

    def load_memory(self, path=None):
        path = Path(path or paths.SCRATCH / "memory.json")
        self.mem.setRowCount(0)
        if not path.exists():
            self.mem.setRowCount(1)
            self.mem.setItem(0, 0, QtWidgets.QTableWidgetItem("run: python -m gp100sim.memory_table ELF"))
            return
        data = json.loads(path.read_text())
        for r in data["regions"]:
            row = self.mem.rowCount()
            self.mem.insertRow(row)
            for c, text in enumerate((r["name"], f"{r['used']:,}", f"{r['size']:,}", f"{r['free']:,}")):
                self.mem.setItem(row, c, QtWidgets.QTableWidgetItem(text))

    # ---- tweak tab
    def _tweak_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.usb = QtWidgets.QCheckBox("Windows USB audio is on (the pedal is the Windows sound device)")
        self.usb.toggled.connect(self.sim.usb_audio)
        v.addWidget(self.usb)
        f = QtWidgets.QFormLayout()
        v.addLayout(f)
        self.spins = {}
        for name, value in self.sim.params().items():
            s = QtWidgets.QDoubleSpinBox()
            s.setDecimals(3); s.setRange(0, 1e9); s.setSingleStep(0.01 if value < 5 else 100.0)
            s.setValue(value)
            s.valueChanged.connect(lambda val, n=name: self.sim.set_param(n, val))
            self.spins[name] = s
            f.addRow(name, s)
        row = QtWidgets.QHBoxLayout()
        for text, slot in (("Load model file...", self.load_model), ("Reset constants", self.reset_model),
                           ("Save to flash (SysEx save)", self.save_flash), ("Restart sim", self.restart)):
            b = QtWidgets.QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            row.addWidget(b)
        v.addLayout(row)
        row2 = QtWidgets.QHBoxLayout()
        for text, slot in (("Import pedal backup (.ogpbackup)...", self.import_backup),
                           ("Start over with factory presets", self.start_fresh)):
            b = QtWidgets.QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            row2.addWidget(b)
        v.addLayout(row2)
        row3 = QtWidgets.QHBoxLayout()
        self.recovery_btn = QtWidgets.QPushButton("Enter recovery mode")
        self.install_btn = QtWidgets.QPushButton("Send firmware file (.bin)...")
        for b, slot in ((self.recovery_btn, self.toggle_recovery), (self.install_btn, self.install_firmware)):
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            row3.addWidget(b)
        v.addLayout(row3)
        self.mode_label = QtWidgets.QLabel("")
        v.addWidget(self.mode_label)
        self.tweak_status = QtWidgets.QLabel("")
        v.addWidget(self.tweak_status)
        v.addStretch(1)
        return w

    def refresh_spins(self):
        for name, value in self.sim.params().items():
            self.spins[name].blockSignals(True)
            self.spins[name].setValue(value)
            self.spins[name].blockSignals(False)

    def load_model(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Model file", str(model_file.COSTS), "JSON (*.json)")
        if path:
            model_file.load(self.sim, path)
            self.refresh_spins()
            self.tweak_status.setText(f"loaded {path}")

    def reset_model(self):
        self.sim.lib.sim_perf_reset_defaults()
        model_file.load(self.sim)
        self.refresh_spins()

    def save_flash(self):
        """The firmware's own save (a flash write: the output ramps to silence and the main loop stalls, like on the pedal)."""
        try:
            from gp100mods.editor.protocol import Client
            Client(LiveTransport(self.sim, lock=self.io_lock)).save()
            self.tweak_status.setText("saved the current preset (flash written)")
        except Exception as e:                       # noqa: BLE001
            self.tweak_status.setText(f"save failed: {e}")

    def restart(self, extra=()):
        self.live.stop()
        argv = [a for a in sys.argv[1:] if a not in ("--fresh",)]
        for option in ("--import-backup", "--flash-patch"):      # drop an earlier one together with its value
            while option in argv:
                i = argv.index(option)
                del argv[i:i + 2]
        # sys.argv[0] is the path of __main__.py when started with -m: run it as a module again, or the relative imports fail
        # Popen quotes arguments with spaces correctly on Windows (os.execv does not); this process ends at once so the flash file is free
        subprocess.Popen([sys.executable, "-m", "gp100sim"] + argv + list(extra))
        os._exit(0)

    def import_backup(self):
        """Needs the flash file closed, so the sim restarts and does the import before it opens the flash."""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Pedal backup (Update pedal tab -> Back up user data)", "", "OpenGP100 user-data backup (*.ogpbackup)")
        if path:
            self.restart(["--import-backup", path])

    def toggle_recovery(self):
        """Like the pedal: while in recovery it only answers the updater (the app's Update tab sees "Pedal in recovery mode")."""
        if self.pedal is None:
            return
        if self.pedal.mode == "recovery":
            self.pedal.leave_recovery()
        else:
            self.pedal.enter_recovery()
        self.refresh_mode()

    def refresh_mode(self):
        recovery = self.pedal is not None and self.pedal.mode == "recovery"
        self.recovery_btn.setText("Leave recovery mode" if recovery else "Enter recovery mode")
        if self.pedal is not None and self.pedal.mode == "foreign":
            self.mode_label.setText(f"<b style='color:#e0a030'>{self.pedal.foreign.upper()} firmware is in slot B</b> (not simulated "
                                    "here; the PC version of it runs on its own). The pedal has no USB and no answers. "
                                    "\"Enter recovery mode\" is the footswitch combo at power-on; from there install OpenGP100.")
            return
        self.mode_label.setText("<b style='color:#e0a030'>RECOVERY MODE</b>: the firmware is not answering. Send a firmware "
                                "file here or from the app's Update pedal tab." if recovery else "")

    def install_firmware(self):
        """Send an update file through the same updater and USB path the app uses (over the sim's own TCP port)."""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "OpenGP100 firmware file", "", "Firmware (*.bin);;All files (*)")
        if not path or not self.args.port:
            return
        os.environ["GP100_EDITOR_CONNECTOR"] = "gp100sim.app_connector:connect"
        os.environ["GP100_SIM_PORT"] = str(self.args.port)
        self.install_btn.setEnabled(False)

        def work():
            try:
                from gp100mods import pedal
                pedal.install(Path(path), lambda m: self.installLine.emit(str(m)))
            except Exception as e:                       # noqa: BLE001
                self.installLine.emit(f"Install failed: {e}")
            self.install_btn.setEnabled(True)
            self.refresh_mode()
        threading.Thread(target=work, daemon=True).start()

    def start_fresh(self):
        if QtWidgets.QMessageBox.question(self, "Start over", "Throw away the sim's presets and settings and start from the "
                                          "factory image?") == QtWidgets.QMessageBox.Yes:
            self.restart(["--fresh"])

    # ---- periodic update
    def start_server(self, port):
        try:
            self.server = SimServer(self.sim, port, io_lock=self.io_lock, pedal=self.pedal)
        except OSError as e:
            self.audio_status.setText(f"SysEx port {port} not available: {e}")
            return
        threading.Thread(target=self._serve_loop, daemon=True).start()

    def _serve_loop(self):
        while self.server and self.server.running:
            self.server.service()
            time.sleep(0.002)

    def tick(self):
        self.screen.refresh()
        self.refresh_mode()
        s = self.sim.stats()
        now = time.monotonic()
        late_new = s["late"] > self.last_late
        if late_new:
            self.flash_late_until = now + 0.5
        self.last_late = s["late"]
        self.graph.add(s["last_pct"], s["peak_pct"], late_new)
        dt = max(1e-3, now - self.last_t)
        if dt > 0.4:
            passes = (s["main_passes"] - self.last_passes) / dt
            self.last_passes, self.last_t = s["main_passes"], now
            self.passes_per_s = passes
            self.refresh_chain()
        ls = self.live.stats()
        self.late_label.setText(
            ("<span style='color:#e04040;font-weight:bold'>LATE BLOCK (crackle)</span>" if now < self.flash_late_until else "") +
            f"  load {s['last_pct']:.0f}% (peak {s['peak_pct']:.0f}%)  late {s['late']}  sound card underruns {ls['underruns']}")
        self.perf_text.setText(
            f"<b>Pedal model:</b> last block {s['last_pct']:.1f}% &nbsp; peak {s['peak_pct']:.1f}% &nbsp; over budget {s['over_budget']} "
            f"&nbsp; <span style='color:{'#e04040' if s['late'] else '#40c060'}'>late blocks {s['late']}</span><br>"
            f"main loop {getattr(self, 'passes_per_s', 0):.0f} passes/s &nbsp; USB interrupts take {self.sim.usb_share() * 100:.0f}% "
            f"&nbsp; flash erases {s['flash_erases']} programs {s['flash_programs']}")
        for meter, v in ((self.in_meter, ls["in_peak"]), (self.out_meter, ls["out_peak"])):
            meter.setValue(int(max(-60.0, 20 * np.log10(max(v, 1e-4)))))
        if self.live.error:
            self.audio_status.setText(f"sim thread stopped: {self.live.error}")

    def refresh_chain(self):
        rows = self.sim.last_chain()
        budget = self.sim.stats()["budget"] or 1
        self.chain.setRowCount(len(rows))
        pool = 0
        for i, (fam, algo, cycles) in enumerate(rows):
            for c, text in enumerate((self.namer(fam, algo), FAMILIES[fam] if fam < len(FAMILIES) else str(fam), f"{100 * cycles / budget:.1f}")):
                self.chain.setItem(i, c, QtWidgets.QTableWidgetItem(text))
            pool += self.sim.lib.sim_effect_state_bytes(fam, algo)
        self.pool_label.setText(f"Effect state pool: {pool:,} of 3,145,728 bytes used by this chain")

    def closeEvent(self, e):
        self.timer.stop()
        if self.server:
            self.server.close()
        self.live.stop()
        super().closeEvent(e)


def default_flash(fresh: bool) -> Path:
    path = paths.SCRATCH / "flash.bin"
    if fresh or not path.exists():
        if not paths.BASE_FLASH.exists():
            from . import make_flash
            saved, sys.argv = sys.argv, ["make_flash"]
            make_flash.main()
            sys.argv = saved
        shutil.copy(paths.BASE_FLASH, path)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--flash", type=Path, help="flash image (default scratch/sim/flash.bin; writes persist there)")
    ap.add_argument("--fresh", action="store_true", help="start from the factory image again")
    ap.add_argument("--wav", type=Path, help="play this WAV in a loop as the guitar signal")
    ap.add_argument("--input", choices=["device", "wav", "silence"], default=None)
    ap.add_argument("--backend", help="'null' = no sound card (timer driven)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="SysEx TCP port (0 = off)")
    ap.add_argument("--model", type=Path, help="performance model JSON")
    ap.add_argument("--import-backup", type=Path, help="first put this .ogpbackup (pedal user data) into the flash image")
    ap.add_argument("--flash-patch", type=Path, help="first write what the sim's recovery received into the flash image")
    ap.add_argument("--screenshot", type=Path, help="run 3 s, save the window to this PNG and quit (tests)")
    a = ap.parse_args(argv)
    flash = a.flash or default_flash(a.fresh)
    import_msg = ""
    if a.import_backup:
        from .import_backup import import_backup
        try:
            import_backup(a.import_backup, flash)
            import_msg = f"Imported {a.import_backup.name}."
        except (SystemExit, ValueError, OSError) as e:
            import_msg = f"Backup import failed: {e}"
            print(import_msg, file=sys.stderr)
    if a.flash_patch:
        from .recovery import apply_patch
        try:
            image = bytearray(flash.read_bytes())
            apply_patch(image, json.loads(a.flash_patch.read_text()))
            flash.write_bytes(bytes(image))
            import_msg = "Firmware file installed (flash content; the code is the native build)."
        except (OSError, ValueError) as e:
            import_msg = f"Install failed: {e}"
            print(import_msg, file=sys.stderr)
    from .recovery import PedalMode
    pedal = PedalMode(flash)
    sim = Sim(flash)
    model_file.load(sim, a.model)
    if sim.boot():
        print("firmware startup fault", file=sys.stderr)
    app = QtWidgets.QApplication(sys.argv[:1])
    try:
        live = Live(sim, a.backend)
        live.open(use_input=(a.input or ("wav" if a.wav else "device")) == "device" and a.backend != "null", buffer_frames=256)
    except OSError as e:
        print(f"no usable sound card ({e}); using a silent timer-driven device", file=sys.stderr)
        live = Live(sim, "null")
        live.open(use_input=False, buffer_frames=512)
    win = Window(sim, live, a, pedal)
    def finished(patch):                                     # runs in the server thread
        path = paths.SCRATCH / "flash_patch.json"
        path.write_text(json.dumps(patch))
        win.restartWith.emit(["--flash-patch", str(path)])
    pedal.on_restart = finished
    if import_msg:
        win.tabs.setCurrentIndex(2)
        win.tweak_status.setText(import_msg)
    if a.wav:
        win.load_wav(str(a.wav))
    elif (a.input or "device") == "silence" or a.backend == "null":
        win.source.setCurrentIndex(2)
    win.apply_audio()
    live.start()
    if a.port:
        win.start_server(a.port)
    win.show()
    if a.screenshot:
        QtCore.QTimer.singleShot(3000, lambda: (win.grab().save(str(a.screenshot)), win.close()))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
