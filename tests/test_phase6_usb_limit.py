"""Phase 6: the DSP limit follows USB audio, and a heavy standalone preset cannot lock the pedal when USB audio starts.
Percentages are of one 64-frame block. Uses the profiled cost model (every effect has its own cost)."""
import random

import pytest

from gp100sim import paths, model_file
from gp100sim.transport import LocalTransport

PRE_FX, DIST, AMP, NR, CAB, EQ, MOD, DELAY, REVERB = range(9)
NAM = (PRE_FX, 21)
CAL_CHAIN = [(NR, 0), (PRE_FX, 0), (DIST, 0), (AMP, 0), (CAB, 0), (EQ, 0), (MOD, 0)]      # 67 units, froze the pedal with USB audio


@pytest.fixture
def pedal(sim, repo_src):
    from gp100mods.editor.protocol import Client
    model_file.load(sim, paths.SIM / "py/gp100sim/costs/profiled.json")
    sim.set_param("seed", 7)
    sim.usb_audio(False)
    sim.run(0.3)
    c = Client(LocalTransport(sim))
    c.new_patch()
    yield c
    sim.usb_audio(False)
    sim.run(0.3)
    c.new_patch()


def build(pedal, chain):
    pedal.new_patch()
    for i, (f, a) in enumerate(chain):
        pedal.insert_block(i, f, a)


def measure(sim, seconds=2.0, settle=0.6):
    sim.run(settle)                      # the moment streaming starts may glitch once; the steady state must be clean
    sim.peak_reset()
    a = sim.stats()
    sim.run(seconds)
    b = sim.stats()
    return {"peak": b["peak_pct"], "late": b["late"] - a["late"], "loops": (b["main_passes"] - a["main_passes"]) / seconds}


def test_heavy_standalone_preset_survives_usb_audio(sim, pedal):
    """The 7 block chain is allowed standalone (67 units). The pedal measured 121 % peak and 5 main loops/s with USB audio
    (UI dead). With the safety net it must stay clean and responsive, and come back in full when streaming stops."""
    build(pedal, CAL_CHAIN)
    standalone = measure(sim)
    assert standalone["late"] == 0 and standalone["peak"] < 95
    sim.usb_audio(True)
    streaming = measure(sim)
    diag = pedal.diagnostics()
    assert diag["usb_audio"] and diag["usb_shed"] > 0           # blocks were switched off (and the screen says so)
    assert streaming["late"] == 0, streaming                      # no crackle
    assert streaming["peak"] < 100, streaming
    assert streaming["loops"] > 2000, streaming                   # the UI keeps running
    assert len(pedal.read_patch()) > 0 and pedal.status()["blocks"] == len(CAL_CHAIN)   # the stored preset is untouched
    sim.usb_audio(False)
    back = measure(sim)
    assert not pedal.diagnostics()["usb_audio"] and pedal.diagnostics()["usb_shed"] == 0
    assert back["peak"] == pytest.approx(standalone["peak"], abs=6)   # all blocks run again


def test_edits_follow_the_streaming_state(sim, pedal):
    from gp100mods.editor.protocol import PedalError
    build(pedal, [(AMP, 0), (CAB, 0), (DELAY, 0), (REVERB, 0)])        # 45 units
    sim.usb_audio(True)
    sim.run(0.3)
    with pytest.raises(PedalError):
        pedal.insert_block(4, EQ, 0)                                   # over the USB audio limit: refused
    sim.usb_audio(False)
    sim.run(0.3)
    pedal.insert_block(4, EQ, 0)                                       # fine again


def heavy_chains(pedal, count, seed):
    """Random chains that the pedal accepts standalone, as many units as it allows."""
    from gp100mods.editor.protocol import PedalError
    rnd = random.Random(seed)
    pool = [(DIST, a) for a in range(19)] + [(AMP, a) for a in range(46)] + [(CAB, 0), (REVERB, 0), (REVERB, 3), (DELAY, 0), (MOD, 0), (PRE_FX, 0), NAM]
    for _ in range(count):
        pedal.new_patch()
        chain = []
        for _ in range(20):
            b = rnd.choice(pool)
            try:
                pedal.insert_block(len(chain), *b)
                chain.append(b)
            except PedalError:
                pass
            if len(chain) == 8:
                break
        yield chain


@pytest.mark.parametrize("usb_limit", [36, 45])
def test_no_preset_can_lock_the_pedal(sim, pedal, usb_limit):
    """Many heavy presets built standalone (right up to the limit), then USB audio starts, and presets are recalled while
    it streams. Never a dead UI. At 36 units also never a crackle in steady state; the default (45) is a compromise the
    owner chose after pedal tests, the model may crackle on the very worst chains there."""
    pedal.set_dsp_limits(76, usb_limit)
    worst = {"peak": 0, "loops": 1e9}
    for n, chain in enumerate(heavy_chains(pedal, 60, seed=3)):
        sim.usb_audio(False)
        sim.run(0.3)
        sim.usb_audio(True)
        m = measure(sim, seconds=1.0, settle=0.5)
        if usb_limit <= 36:
            assert m["late"] == 0, (n, chain, m)
        assert m["loops"] > 1000, (n, chain, m)
        worst["peak"] = max(worst["peak"], m["peak"])
        worst["loops"] = min(worst["loops"], m["loops"])
        sim.usb_audio(False)
    if usb_limit <= 36:
        assert worst["peak"] < 100, worst


def test_usb_sound_card_off_refuses_streams(sim, pedal):
    """"Use pedal as USB sound card" unticked: the host cannot start a stream, so the pedal keeps its full standalone limit
    and nothing is switched off; a stream that already runs is not stopped; ticking it again allows new streams."""
    build(pedal, CAL_CHAIN)                                  # 67 units: over the USB audio limit, fine standalone
    pedal.set_usb_audio(False)
    sim.usb_audio(True)                                      # the host tries to start streaming: refused
    m = measure(sim)
    d = pedal.diagnostics()
    assert d["usb_refused"] and not d["usb_audio"] and d["usb_shed"] == 0
    assert m["late"] == 0 and m["peak"] < 95                  # no USB load, whole chain runs
    sim.usb_audio(False)
    pedal.set_usb_audio(True)
    sim.usb_audio(True)                                      # allowed again: the stream starts, the net switches blocks off
    sim.run(0.6)
    d = pedal.diagnostics()
    assert not d["usb_refused"] and d["usb_audio"] and d["usb_shed"] > 0 and d["usb_shed_ids"]
    pedal.set_usb_audio(False)                               # a running stream is not stopped
    sim.run(0.4)
    d = pedal.diagnostics()
    assert d["usb_refused"] and d["usb_audio"] and d["usb_shed"] > 0
    sim.usb_audio(False)
    pedal.set_usb_audio(True)


def test_usb_sound_card_off_gives_the_full_limit_for_edits(sim, pedal):
    from gp100mods.editor.protocol import PedalError
    pedal.set_usb_audio(False)
    sim.usb_audio(True)
    sim.run(0.3)
    build(pedal, [(AMP, 0), (CAB, 0), (DELAY, 0), (REVERB, 0)])            # 45 units: over the USB limit, fine now
    pedal.insert_block(4, EQ, 0)
    sim.usb_audio(False)
    pedal.set_usb_audio(True)


def test_dsp_limits_can_be_changed_for_experiments(sim, pedal):
    """The app can change both limits live (RAM only): a chain over the default limit is accepted, and what runs follows."""
    from gp100mods.editor.protocol import PedalError
    heavy = [(AMP, 12), (DIST, 0), (CAB, 0), (AMP, 18)]                   # 33 + 24 + 17 + 24 = 98 units
    build(pedal, heavy[:3])                                                # 74: fine
    with pytest.raises(PedalError):
        pedal.insert_block(3, *heavy[3])                                   # 98 > 76
    pedal.set_dsp_limits(110, 60)
    sim.run(0.3)
    d = pedal.diagnostics()
    assert (d["limit_standalone"], d["limit_usb"]) == (110, 60)
    pedal.insert_block(3, *heavy[3])                                       # now accepted
    sim.usb_audio(True)                                                    # the USB limit (60) applies to what runs
    sim.run(0.6)
    assert pedal.diagnostics()["usb_shed"] > 0
    sim.usb_audio(False)
    with pytest.raises(PedalError):
        pedal.set_dsp_limits(30, 40)                                       # a USB limit above the other is refused
    pedal.set_dsp_limits(76, 36)
    sim.run(0.3)
    d = pedal.diagnostics()
    assert (d["limit_standalone"], d["limit_usb"]) == (76, 36)
