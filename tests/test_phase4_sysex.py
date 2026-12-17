"""Phase 4: the app's own editor client (gp100mods.editor.protocol.Client) edits the simulated pedal, in process and over
TCP, and the edit shows on the screen and in the sound."""
import numpy as np
import pytest

from gp100sim import paths
from gp100sim.transport import LocalTransport, TcpTransport


@pytest.fixture
def tcp_client(serve, repo_src):
    from gp100mods.editor.protocol import Client
    port, _ = serve
    t = TcpTransport(port=port)
    yield Client(t)
    t.close()


def test_hello_status_names_over_tcp(tcp_client):
    h = tcp_client.hello()
    assert h["protocol"] >= 6 and h["max_blocks"] == 8
    assert tcp_client.status()["blocks"] == 8
    assert tcp_client.names(0, 1)[0] == "WAH"
    assert len(tcp_client.read_patch()) == h["record_bytes"]


def test_diagnostics_over_tcp(tcp_client):
    d = tcp_client.diagnostics()
    assert d["budget_cycles"] == 870748
    assert d["audio_blocks"] > 10 and d["audio_errors"] == 0 and d["fault"] == 0


def test_edit_over_tcp_reaches_the_firmware(tcp_client):
    from gp100mods.editor import protocol
    tcp_client.new_patch()
    assert tcp_client.status()["blocks"] == 0
    tcp_client.insert_block(0, 2, 2)                    # amplifier model 2
    assert tcp_client.status()["blocks"] == 1
    patch = tcp_client.read_patch()
    assert patch != b""
    tcp_client.set_fields("Sim test", 50, 120)
    assert tcp_client.status()["modified"] is True


def test_error_codes_come_back(tcp_client):
    from gp100mods.editor.protocol import PedalError
    with pytest.raises(PedalError):
        tcp_client.remove_block(100)                    # nothing there


def test_two_clients_do_not_mix_replies(serve, repo_src):
    from gp100mods.editor.protocol import Client
    port, _ = serve
    a, b = TcpTransport(port=port), TcpTransport(port=port)
    ca, cb = Client(a), Client(b)
    assert ca.hello()["protocol"] == cb.hello()["protocol"]
    a.close(); b.close()


def test_local_transport_and_screen(sim, repo_src):
    from gp100mods.editor.protocol import Client
    c = Client(LocalTransport(sim))
    before = sim.screen().copy()
    c.recall(3)
    sim.run(1.0)
    assert c.status()["position"] == 3
    after = sim.screen()
    assert (before != after).any()                       # the Play screen shows the other preset


def test_edit_changes_the_sound(sim, repo_src):
    """A new chain with an amplifier and a cabinet vs. an empty chain."""
    from gp100mods.editor.protocol import Client
    from gp100sim import testsig
    c = Client(LocalTransport(sim))
    sig = testsig.riff(3.0)
    c.new_patch()
    sim.run(0.3)
    sim.set_input(sig)
    sim.start_capture()
    sim.run(3.0)
    dry = sim.take_output()
    c.insert_block(0, 2, 2)                              # amp
    c.insert_block(1, 4, 0)                              # cabinet
    sim.run(0.3)
    sim.set_input(sig)
    sim.start_capture()
    sim.run(3.0)
    wet = sim.take_output()
    n = min(len(dry), len(wet))
    assert np.abs(dry).max() > 0.0
    peak = max(np.abs(dry).max(), np.abs(wet).max())
    assert np.abs(wet[:n] - dry[:n]).max() > 0.1 * peak  # clearly different (the level depends on the master volume)
    assert np.sqrt((wet ** 2).mean()) != pytest.approx(np.sqrt((dry ** 2).mean()), rel=0.05)
