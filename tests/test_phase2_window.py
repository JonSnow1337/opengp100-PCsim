"""Window renders offscreen with the null audio backend (subprocess: one Sim per process)."""
import os, subprocess, sys
from pathlib import Path

PY = Path(__file__).resolve().parents[1] / "py"


def test_window_screenshot(tmp_path):
    shot = tmp_path / "w.png"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(PY))
    r = subprocess.run([sys.executable, "-m", "gp100sim", "--backend", "null", "--port", "0", "--fresh", "--screenshot", str(shot)],
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert shot.stat().st_size > 20000
