"""The simulated pedal's USB identity: OpenGP100 running, or Valeton's recovery program waiting for a firmware file.

The app's real updater (stock_usb_update.py) talks to this over the sim's TCP port, exactly as it talks to a pedal:
it asks for the device record, sends "enter recovery", then sends the firmware sections packet by packet.
What recovery receives is kept in memory; when the device record is accepted and the pedal restarts, it is written into
the flash image (the sim restarts to do that, like Valeton's bootloader starting the new firmware).
The sim's code stays the native build: only the flash content (factory assets, cabs, presets) changes."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from . import paths

SECTION_ADDRESS = {0: 0x80000, 1: 0x680000, 2: 0x700000}
APPLICATION_ERASE = (0x80000, 0x31FAEA)           # what an update of section 0 clears (as make_flash.apply_update)
RECORD_ADDRESS = 0x7FF000
CONTROL = b"\x00"                                  # frames that are not SysEx: b"\x00MODE" asks for "pid:session"
FOREIGN_MARKER = b"GP100-DOOM-IMAGE-1:"           # a Doom image in slot B: not OpenGP100, so nothing here can run it
PRODUCT = {"0021": "OpenGP100", "0022": "VALETON GP100 PRODUCT"}


def updater():
    tools = str(paths.FIRMWARE_SOURCES / "tools")
    if tools not in sys.path:
        sys.path.append(tools)
    import stock_usb_update
    return stock_usb_update


def apply_patch(flash: bytearray, patch: dict) -> None:
    """patch = {"0": hex, ...} sections by destination, plus "record" (hex)."""
    for key, data in patch.items():
        data = bytes.fromhex(data)
        if key == "record":
            flash[RECORD_ADDRESS:RECORD_ADDRESS + len(data)] = data
            continue
        dest = SECTION_ADDRESS[int(key)]
        if int(key) == 0:
            flash[APPLICATION_ERASE[0]:APPLICATION_ERASE[1]] = b"\xff" * (APPLICATION_ERASE[1] - APPLICATION_ERASE[0])
        flash[dest:dest + len(data)] = data


class PedalMode:
    """`flash` = the flash image file (read once, for the device record). `on_restart(patch)` is called when recovery
    finishes an install and starts "the new firmware"; patch is a dict for apply_patch()."""

    def __init__(self, flash, on_restart=None):
        self.u = updater()
        self.on_restart = on_restart
        self.session = int(time.time() * 1000) % 1_000_000_000      # a new number for every start, like a new USB address
        self.foreign = self._foreign_image(flash)       # name of the non-OpenGP100 image in slot B, or ""
        self.mode = "foreign" if self.foreign else "opengp100"
        self.record = self._read_record(flash)
        self.identity = self.u.record_identity(self.record)
        self._clear()

    @staticmethod
    def _foreign_image(flash) -> str:
        try:
            with open(flash, "rb") as f:
                f.seek(APPLICATION_ERASE[0])
                slot = f.read(APPLICATION_ERASE[1] - APPLICATION_ERASE[0])
        except OSError:
            return ""
        i = slot.find(FOREIGN_MARKER)
        return slot[i + len(FOREIGN_MARKER):slot.find(b"\0", i)].decode(errors="replace") if i >= 0 else ""

    def _read_record(self, flash):
        try:
            record = Path(flash).read_bytes()[RECORD_ADDRESS:RECORD_ADDRESS + self.u.RECORD_BYTES]
            self.u.record_identity(record)
            return record
        except (OSError, ValueError):
            return self.u.make_stock_record(bytes(range(1, 9)))

    def _clear(self):
        self.staged, self.destination, self.announced, self.record_written = {}, None, False, False

    @property
    def pid(self):
        return self.u.RECOVERY_PID if self.mode == "recovery" else self.u.NORMAL_PID

    def describe(self) -> bytes:
        pid = "none" if self.mode == "foreign" else self.pid          # Doom has no USB: the PC sees no pedal
        return CONTROL + b"MODE" + f"{pid}:{self.session}".encode()

    def enter_recovery(self):
        self.mode, self.session = "recovery", self.session + 1
        self._clear()

    def leave_recovery(self):
        self.mode, self.session = ("foreign" if self.foreign else "opengp100"), self.session + 1
        self._clear()

    # ---- messages. Returns a list of replies, or None = not for me (the firmware answers).
    def handle(self, message: bytes):
        u = self.u
        if self.mode == "foreign":
            return []                                   # the other firmware does not answer SysEx
        if self.mode == "recovery":
            if message == u.vendor_message(u.STOCK_ENTER_RECOVERY):          # the official app's restart
                self._restart()
                return []
            if message.startswith(u.RECOVERY_PREFIX):
                return self._recovery(message[3], message[4:-1])
            return []
        if not message.startswith(u.VENDOR_PREFIX):
            return None
        address = int.from_bytes(message[9:13], "big")
        if address == u.READ_RECORD:
            return [u.vendor_message(address, 0x12, b"\x01" + u.encode(self.record[:8]) + self.record[8:])]
        if address == u.ENTER_RECOVERY:
            self.enter_recovery()
            return [u.vendor_message(address, 0x12, b"\x01")]
        return None

    def _restart(self):
        if not self.record_written:
            return                                         # without an accepted device record the pedal stays in recovery
        patch = {str(dest): bytes(data).hex() for dest, data in self.staged.items()}
        patch["record"] = self.record.hex()
        self.mode = "opengp100"
        self._clear()
        if self.on_restart:
            self.on_restart(patch)

    def _recovery(self, opcode, data):
        u = self.u
        message = u.recovery_message
        if opcode == 1:
            return [message(1, b"GP100\0" + bytes(12) + u.encode(b"\x5a"))]
        if opcode == 7:
            return [message(7, u.encode(self.identity))]
        if opcode == 6:
            self.announced, self.staged = False, {}
            return [message(6)]
        if opcode == 0x0B:
            self.announced = True
            return []
        if opcode == 0x7f:
            self.destination = data[0]
            self.staged[self.destination] = bytearray()
            return [message(0x7f, data)]
        if opcode == 4:
            nibbles = data[1:-2]
            if self.destination is None or data[-2:] != u.NIBBLES[sum(nibbles) % 256]:
                return [u.NAK]
            self.staged[self.destination] += u.decode(nibbles)
            return [u.ACK]
        if opcode == 2:
            return [u.ACK if self.announced else u.NAK]
        if opcode == 5:
            self.announced = False
            return [u.ACK]
        if opcode == 8:
            record = u.decode(data[:16]) + data[16:]
            if len(record) != u.RECORD_BYTES or u.record_identity(record) != self.identity:
                return [u.NAK]
            self.record, self.record_written = record, True
            return [u.ACK]
        if opcode == 9:
            self._restart()
            return []
        return [u.NAK]
