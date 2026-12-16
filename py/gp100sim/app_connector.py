"""For the app's Editor: GP100_EDITOR_CONNECTOR=gp100sim.app_connector:connect (port from GP100_SIM_PORT, default 47100)."""
import os

from gp100mods.app.editor_worker import NotReady
from gp100mods.editor import protocol

from . import paths
from .transport import DEFAULT_PORT, TcpTransport


def connect():
    try:
        t = TcpTransport("127.0.0.1", int(os.environ.get("GP100_SIM_PORT", DEFAULT_PORT)), timeout=0.7)
    except OSError as e:
        raise NotReady(f"The simulator is not listening yet ({e}).") from e
    return protocol.Client(t), t.close


def system():
    """For the Update pedal tab (pedal.updater() uses it when GP100_EDITOR_CONNECTOR is set): the sim looks like a pedal on USB.
    It is OpenGP100 or, after "enter recovery", Valeton's recovery; the app's own updater runs unchanged."""
    import socket
    import struct
    import threading

    from gp100mods.pedal import portable

    from .recovery import PRODUCT
    port = int(os.environ.get("GP100_SIM_PORT", DEFAULT_PORT))
    os.environ.setdefault("XDG_STATE_HOME", str(paths.SCRATCH / "state"))      # the sim's device records stay out of the real ones

    def frames(conn):
        while True:
            head = b""
            while len(head) < 4:
                chunk = conn.recv(4 - len(head))
                if not chunk:
                    return
                head += chunk
            (size,) = struct.unpack(">I", head)
            body = b""
            while len(body) < size:
                chunk = conn.recv(size - len(body))
                if not chunk:
                    return
                body += chunk
            yield body

    def mode():
        """(pid, session) or None when the sim is not running (or restarting)."""
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.7) as conn:
                conn.sendall(struct.pack(">I", 5) + b"\x00MODE")
                conn.settimeout(0.7)
                for body in frames(conn):
                    if body.startswith(b"\x00MODE"):
                        pid, _, session = body[5:].decode().partition(":")
                        return None if pid == "none" else (pid, session)
        except OSError:
            pass
        return None

    def usb():
        m = mode()
        return [portable.UsbPedal(m[0], PRODUCT[m[0]], "sim", m[1])] if m else []

    class Port:
        def __init__(self):
            self.callback, self.conn = None, None

        def get_ports(self):
            m = mode()
            return [PRODUCT[m[0]] + " 0"] if m else []

        def ignore_types(self, **_):
            pass

        def set_callback(self, callback):
            self.callback = callback

        def open_port(self, index):
            self.conn = socket.create_connection(("127.0.0.1", port), timeout=2)
            self.conn.settimeout(None)
            threading.Thread(target=self._read, args=(self.conn,), daemon=True).start()

        def _read(self, conn):
            try:
                for body in frames(conn):
                    if self.callback and body[:1] == b"\xf0":
                        self.callback((list(body), 0.0), None)
            except OSError:
                pass

        def send_message(self, message):
            self.conn.sendall(struct.pack(">I", len(message)) + bytes(message))

        def close_port(self):
            if self.conn:
                self.conn.close()

        def delete(self):
            pass

    class Library:
        MidiIn = MidiOut = Port

    return portable._System(usb=usb, rtmidi=Library)
