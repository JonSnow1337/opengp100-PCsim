import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py"))
from gp100sim import paths, testsig  # noqa: E402


@pytest.fixture(scope="session")
def cli():
    if not paths.CLI.exists():
        pytest.skip(f"build the sim first: {paths.SIM}/build.sh")
    if not paths.BASE_FLASH.exists():
        pytest.skip("no base flash image: python -m gp100sim.make_flash")
    return paths.CLI


REPO_SRC = paths.REPO / "src"


@pytest.fixture(scope="session")
def repo_src():
    """The app's modules (gp100mods.editor.protocol) from the repo, imported without writing anything there."""
    sys.dont_write_bytecode = True
    if str(REPO_SRC) not in sys.path:
        sys.path.insert(0, str(REPO_SRC))
    return REPO_SRC


@pytest.fixture(scope="session")
def sim(cli, tmp_path_factory, repo_src):
    """THE in-process sim of this test run (the firmware's state is global: only one per process)."""
    if not paths.LIB.exists():
        pytest.skip("shared library not built")
    from gp100sim.core import Sim
    flash = tmp_path_factory.mktemp("insim") / "flash.bin"
    shutil.copy(paths.BASE_FLASH, flash)
    s = Sim(flash)
    assert s.boot() == 0
    s.run(0.5)
    return s


@pytest.fixture
def serve(cli, tmp_path):
    """A `python -m gp100sim.serve` subprocess on a free port, fast (speed 20). Yields (port, flash_path)."""
    import subprocess
    flash = tmp_path / "flash.bin"
    shutil.copy(paths.BASE_FLASH, flash)
    proc = subprocess.Popen([sys.executable, "-m", "gp100sim.serve", "--flash", str(flash), "--port", "0", "--speed", "20"],
                            cwd=str(paths.SIM / "py"), stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    assert "listening" in line, line
    port = int(line.split("127.0.0.1:")[1].split()[0])
    yield port, flash
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="session")
def di_wav(tmp_path_factory):
    p = tmp_path_factory.mktemp("sig") / "di.wav"
    testsig.write_wav(p, testsig.riff(6.0), stereo=True)
    return p


class Run:
    def __init__(self, cli, tmp):
        self.cli, self.tmp = cli, tmp
        self.flash = tmp / "flash.bin"
        shutil.copy(paths.BASE_FLASH, self.flash)
        self.out = None
        self.stdout = ""

    def go(self, script="", seconds=None, wav_in=None, out=True, perf=False, extra=()):
        args = [str(self.cli), "--flash", str(self.flash), "--screens", str(self.tmp), "--scale", "1"]
        if script:
            (self.tmp / "script.txt").write_text(script)
            args += ["--script", str(self.tmp / "script.txt")]
        if seconds is not None:
            args += ["--seconds", str(seconds)]
        if wav_in:
            args += ["--in", str(wav_in)]
        if out:
            self.out = self.tmp / "out.wav"
            args += ["--out", str(self.out)]
        if perf:
            self.perf = self.tmp / "perf.csv"
            args += ["--perf", str(self.perf)]
        args += list(extra)
        r = subprocess.run(args, capture_output=True, text=True, timeout=300)
        self.stdout = r.stdout + r.stderr
        assert r.returncode == 0, self.stdout
        return self

    def stats(self):
        """Last 'stats' line as dict."""
        line = [l for l in self.stdout.splitlines() if l.startswith("t=") and "budget=" in l][-1]
        d = dict(re.findall(r"(\w+)=([\d.]+)", line))
        return {k: float(v) for k, v in d.items()}

    def audio(self):
        return testsig.read_wav(self.out)

    def shot(self, name):
        from PIL import Image
        return Image.open(self.tmp / f"{name}.png").convert("RGB")


@pytest.fixture
def run(cli, tmp_path):
    return Run(cli, tmp_path)
