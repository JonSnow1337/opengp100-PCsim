"""The sim's USB identity: OpenGP100 -> recovery -> firmware sections received -> restart with a flash patch."""
from gp100sim import paths
from gp100sim.recovery import PedalMode, apply_patch


def test_enter_recovery_and_receive_firmware():
    pm = PedalMode(paths.SCRATCH / "flash.bin")
    u = pm.u
    assert pm.pid == "0021"
    record = pm.handle(u.vendor_message(u.READ_RECORD, 0x11))[0]
    assert record.endswith(u.encode(pm.record[:8]) + pm.record[8:] + b"\xf7")
    before = pm.session
    assert pm.handle(u.vendor_message(u.ENTER_RECOVERY, 0x11)) == [u.vendor_message(u.ENTER_RECOVERY, 0x12, b"\x01")]
    assert pm.pid == "0022" and pm.session != before
    assert pm.handle(u.recovery_message(2, b"")) == [u.NAK]                 # a transfer the official app did not announce
    pm.handle(u.recovery_message(0x0B, b"\x01V210"))
    pm.handle(u.recovery_message(0x7f, b"\x00"))
    assert pm.handle(u.recovery_message(2, b"")) == [u.ACK]
    chunk = u.encode(bytes(range(90)))
    assert pm.handle(u.recovery_message(4, b"\x00" + chunk + u.NIBBLES[sum(chunk) % 256])) == [u.ACK]
    done = []
    pm.on_restart = done.append
    pm.handle(u.vendor_message(u.STOCK_ENTER_RECOVERY))
    assert not done and pm.mode == "recovery"                                # no accepted device record: stays in recovery
    assert pm.handle(u.recovery_message(8, u.encode(pm.record[:8]) + pm.record[8:])) == [u.ACK]
    pm.handle(u.vendor_message(u.STOCK_ENTER_RECOVERY))
    assert pm.mode == "opengp100" and done
    flash = bytearray(b"\x00" * 0x800000)
    apply_patch(flash, done[0])
    assert bytes(flash[0x80000:0x80000 + 90]) == bytes(range(90)) and flash[0x80000 + 90] == 0xff


def test_doom_image_makes_the_sim_a_pedal_without_usb(tmp_path):
    flash = bytearray(b"\xff" * 0x800000)
    flash[0x90000:0x90000 + 24] = b"GP100-DOOM-IMAGE-1:hello\0"
    path = tmp_path / "flash.bin"
    path.write_bytes(bytes(flash))
    pm = PedalMode(path)
    assert pm.mode == "foreign" and pm.foreign == "hello" and pm.describe().startswith(b"\x00MODE" + b"none")
    assert pm.handle(pm.u.vendor_message(pm.u.READ_RECORD, 0x11)) == []     # it does not answer
    pm.enter_recovery()                                                     # footswitch combo at power-on
    assert pm.pid == "0022"
    pm.leave_recovery()
    assert pm.mode == "foreign"
