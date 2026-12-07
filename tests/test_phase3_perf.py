"""Phase 3: the performance model reproduces what the pedal measured (notes/NAM_A2_NOTES.md) and its clean/crackle verdicts.
All numbers are % of one 64-frame block (870,748 cycles)."""
import pytest

from gp100sim.transport import LocalTransport

PRE_FX, AMP, CAB = 0, 2, 4
NAM = 21


@pytest.fixture
def pedal(sim, repo_src):
    from gp100mods.editor.protocol import Client
    sim.set_param("seed", 7)
    sim.usb_audio(False)        # the DSP limit follows USB audio: build presets standalone
    sim.run(0.3)
    c = Client(LocalTransport(sim))
    c.new_patch()
    return c


def measure(sim, usb: bool, seconds=3.0):
    sim.usb_audio(usb)
    sim.run(0.5)
    sim.peak_reset()
    before = sim.stats()
    sim.run(seconds)
    s = sim.stats()
    s["late_new"] = s["late"] - before["late"]
    s["blocks_new"] = s["blocks"] - before["blocks"]
    return s


def test_idle(sim, pedal):
    s = measure(sim, usb=False)
    assert s["last_pct"] == pytest.approx(9.5, abs=3)               # pedal: 9.5 %
    s = measure(sim, usb=True)
    assert s["last_pct"] == pytest.approx(13.0, abs=4)               # pedal: 12-13 % with Windows audio


def test_nam_alone_without_windows_audio_is_clean(sim, pedal):
    pedal.insert_block(0, PRE_FX, NAM)
    s = measure(sim, usb=False)
    assert s["late_new"] == 0
    assert s["peak_pct"] == pytest.approx(45, abs=10)                # pedal: 42-45 %


def test_nam_alone_with_windows_audio(sim, pedal):
    pedal.insert_block(0, PRE_FX, NAM)
    s = measure(sim, usb=True)
    assert s["last_pct"] == pytest.approx(63, abs=10)                # pedal: 63 last / 80 peak
    assert s["peak_pct"] == pytest.approx(80, abs=12)


def test_nam_and_cab_with_windows_audio_is_shed_not_crackling(sim, pedal):
    """Before the USB-aware limit this chain crackled (pedal: 90 last / 116 peak). Now the cabinet is switched off while
    Windows audio streams (the preset keeps it), so the NAM runs clean."""
    pedal.insert_block(0, PRE_FX, NAM)
    pedal.insert_block(1, CAB, 0)
    s = measure(sim, usb=True, seconds=6.0)
    assert pedal.diagnostics()["usb_shed"] == 1
    assert s["late_new"] == 0
    assert s["peak_pct"] < 95


def test_nam_and_cab_without_windows_audio_is_clean(sim, pedal):
    pedal.insert_block(0, PRE_FX, NAM)
    pedal.insert_block(1, CAB, 0)
    s = measure(sim, usb=False, seconds=6.0)
    assert s["late_new"] == 0
    assert s["last_pct"] == pytest.approx(75, abs=10)                # pedal: 70-80 %


def test_usb_fix_ideas_can_be_tried(sim, pedal):
    """bInterval 4 (1/4 of the USB interrupts) and 'USB hot path in ITCM' (cheaper interrupt) both lower the load of NAM
    with Windows audio."""
    pedal.insert_block(0, PRE_FX, NAM)
    base = measure(sim, usb=True, seconds=6.0)
    sim.set_param("usb_binterval", 4)
    quarter = measure(sim, usb=True, seconds=6.0)
    sim.set_param("usb_binterval", 1)
    assert quarter["peak_pct"] < base["peak_pct"] - 8
    sim.set_param("usb_cost_scale", 0.5)
    itcm = measure(sim, usb=True, seconds=6.0)
    sim.set_param("usb_cost_scale", 1.0)
    assert itcm["peak_pct"] < base["peak_pct"] - 8


def test_late_blocks_starve_the_main_loop(sim, pedal):
    """Main-loop passes per second drop when the audio interrupt takes more of the CPU."""
    s0 = measure(sim, usb=False)
    passes_idle = s0["main_passes"]
    pedal.insert_block(0, PRE_FX, NAM)
    pedal.insert_block(1, CAB, 0)
    a = sim.stats()["main_passes"]
    sim.usb_audio(True)
    sim.run(3.0)
    heavy = sim.stats()["main_passes"] - a
    sim.usb_audio(False)
    pedal.new_patch()
    b = sim.stats()["main_passes"]
    sim.run(3.0)
    light = sim.stats()["main_passes"] - b
    assert heavy < light


def test_model_can_be_switched_off(sim, pedal):
    pedal.insert_block(0, PRE_FX, NAM)
    pedal.insert_block(1, CAB, 0)
    sim.set_param("model_on", 0)
    s = measure(sim, usb=True)
    sim.set_param("model_on", 1)
    assert s["late_new"] == 0


def _run_calibrate(port, usb, out):
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "gp100sim.calibrate", "--sim-port", str(port), "--usb", usb, "--yes", "--nam-anyway",
                        "--settle", "0.3", "--seconds", "1.0", "--out", str(out)],
                       cwd=str(paths_sim() / "py"), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    import json
    return json.loads(out.read_text())


def paths_sim():
    from gp100sim import paths
    return paths.SIM


def test_calibrate_and_fit_roundtrip(serve, tmp_path, repo_src):
    """calibrate.py runs against the sim over TCP, and fit.py recovers the constants the sim runs with (usb off only here)."""
    from gp100sim import fit
    port, _ = serve
    data = _run_calibrate(port, "off", tmp_path / "off.json")
    names = [c["name"] for c in data["rounds"][0]["chains"]]
    assert names[0] == "empty" and "NAM + cabinet" in names and "8 blocks" in names
    f = fit.fit(data)
    assert f["params"]["base_cycles"] == pytest.approx(82700, rel=0.1)
    assert f["params"]["nam_units"] == pytest.approx(31, abs=4)
    assert f["params"]["nam_cab_factor"] == pytest.approx(1.25, abs=0.2)


def test_calibrate_only_edits_the_working_copy(serve, tmp_path, repo_src):
    from gp100sim.transport import TcpTransport
    from gp100mods.editor.protocol import Client
    port, flash = serve
    import hashlib
    before = hashlib.sha1(flash.read_bytes()).hexdigest()
    _run_calibrate(port, "off", tmp_path / "x.json")
    t = TcpTransport(port=port)
    c = Client(t)
    st = c.status()
    assert st["position"] == 0
    assert c.names(0, 1)[0] == "WAH"           # the stored preset is back
    t.close()
    assert hashlib.sha1(flash.read_bytes()).hexdigest() == before        # nothing was written to flash
