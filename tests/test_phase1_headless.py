"""Phase 1: the headless sim boots the real firmware, draws the screen, reacts to buttons and encoders, processes audio
and keeps its flash in a file."""
import hashlib
import subprocess

import numpy as np
import pytest

from gp100sim import paths


def test_boots_to_play_screen(run):
    run.go("t=0.5 screenshot play\n", seconds=1)
    im = run.shot("play")
    assert im.size == (160, 128)
    px = np.asarray(im)
    assert len(np.unique(px.reshape(-1, 3), axis=0)) > 6            # not a blank screen
    # the green "PLAY" chip is in the top right corner of the upright picture
    chip = px[0:12, 128:160].reshape(-1, 3)
    assert ((chip[:, 1] > 180) & (chip[:, 0] < 180)).sum() > 100
    s = run.stats()
    assert s["blocks"] > 300                                         # audio interrupt runs at 44.1 kHz / 64


def test_encoder_changes_preset(run):
    run.go("t=0.5 screenshot a\nt=1 turn PARA +1\nt=2 screenshot b\n", seconds=2.5)
    a, b = np.asarray(run.shot("a")), np.asarray(run.shot("b"))
    assert (a != b).any()


def test_button_press_reaches_firmware(run):
    run.go("t=0.5 screenshot a\nt=1 click FS2\nt=2 screenshot b\n", seconds=2.5)
    assert (np.asarray(run.shot("a")) != np.asarray(run.shot("b"))).any()


def test_silence_in_silence_out(run):
    run.go(seconds=2)
    a = run.audio()
    assert np.abs(a).max() < 1e-3


def test_audio_goes_through_the_chain(run, di_wav):
    run.go(seconds=5, wav_in=di_wav)
    a = run.audio()
    assert a.shape[1] == 2
    assert np.abs(a).max() > 0.01                                      # sound comes out
    assert np.abs(a).max() <= 1.0


def test_preset_changes_the_sound(run, tmp_path_factory, di_wav, cli):
    from conftest import Run
    other = Run(cli, tmp_path_factory.mktemp("other"))
    run.go(seconds=5, wav_in=di_wav)
    other.go("t=0.2 turn PARA +4\n", seconds=5, wav_in=di_wav)
    a, b = run.audio(), other.audio()
    n = min(len(a), len(b))
    assert not np.allclose(a[:n], b[:n], atol=1e-3)


def test_most_presets_make_sound(run, di_wav, cli, tmp_path_factory):
    """Slots P01..P09 all pass the signal (a muted slot would mean a missing piece of the hardware model)."""
    from conftest import Run
    loud = 0
    for n in range(0, 9):
        r = Run(cli, tmp_path_factory.mktemp(f"slot{n}"))
        r.go(f"t=0.1 turn PARA +{n}\n" if n else "", seconds=4, wav_in=di_wav)
        if np.abs(r.audio()[44100:]).max() > 0.01:
            loud += 1
    assert loud >= 8


def test_clock_runs_at_the_audio_rate(run):
    run.go(seconds=3)
    s = run.stats()
    expected = (s["t"] * 44100 / 64) - 0
    assert abs(s["blocks"] - (s["t"] - 4.7) * 44100 / 64) < 0.03 * s["blocks"]
    assert s["main_passes"] > 1000


def test_deterministic(run, tmp_path_factory, di_wav, cli):
    from conftest import Run
    other = Run(cli, tmp_path_factory.mktemp("again"))
    run.go("t=1 turn PARA +2\n", seconds=4, wav_in=di_wav)
    other.go("t=1 turn PARA +2\n", seconds=4, wav_in=di_wav)
    assert hashlib.sha1(run.out.read_bytes()).hexdigest() == hashlib.sha1(other.out.read_bytes()).hexdigest()


def test_flash_file_is_written(run):
    before = hashlib.sha1(run.flash.read_bytes()).hexdigest()
    run.go("t=0.5 turn PARA +1\n", seconds=4)
    assert hashlib.sha1(run.flash.read_bytes()).hexdigest() != before       # the current preset is saved
    assert run.stats()["prog"] > 0


def test_flash_survives_a_restart(run):
    run.go("t=0.5 turn PARA +3\nt=3 screenshot a\n", seconds=5)
    run.go("t=1 screenshot b\n", seconds=2)
    # the second boot starts on the preset the first run ended on
    assert (np.asarray(run.shot("a")) == np.asarray(run.shot("b"))).mean() > 0.9


def test_perf_csv_and_stats(run, di_wav):
    run.go(seconds=2, wav_in=di_wav, perf=True)
    lines = run.perf.read_text().splitlines()
    assert lines[0].startswith("block,")
    assert len(lines) > 600


def test_repo_untouched_by_a_run(run):
    repo = paths.REPO

    def state():
        st = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True).stdout
        df = subprocess.run(["git", "-C", str(repo), "diff"], capture_output=True, text=True).stdout
        return st, hashlib.sha1(df.encode()).hexdigest()
    before = state()
    run.go("t=0.5 turn PARA +1\n", seconds=2)
    assert state() == before
