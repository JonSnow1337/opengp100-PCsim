"""SysEx transports for the sim. They have the same `exchange` / `raw_exchange` as the app's
gp100mods.editor.protocol.MidiTransport, so `protocol.Client(SimTransport(...))` edits the sim like a pedal.

  LocalTransport(sim)        in the same process (tests, calibrate): runs the sim until the reply is there
  TcpTransport(host, port)   to a running `python -m gp100sim.serve` (frames: 4 byte big-endian length + raw SysEx F0..F7)
"""
from __future__ import annotations

import queue
import socket
import struct
import threading
import time

VENDOR_PREFIX = bytes.fromhex("f0 21 25 7f 47 50 2d 64")
END = b"\xf7"
DEFAULT_PORT = 47100


def vendor_message(address: int, message_class: int = 0x12, data: bytes = b"") -> bytes:
    return VENDOR_PREFIX + bytes([message_class]) + address.to_bytes(4, "big") + data + END


def encode(data: bytes) -> bytes:
    return bytes(n for b in data for n in (b >> 4, b & 15))


def decode(data: bytes) -> bytes:
    if len(data) % 2 or any(b > 15 for b in data):
        raise ValueError("invalid nibble-encoded reply")
    return bytes(hi << 4 | lo for hi, lo in zip(data[::2], data[1::2]))


class _Base:
    timeout = 2.0

    def _send_recv(self, message: bytes, prefix: bytes, wait_reply: bool) -> bytes:
        raise NotImplementedError

    def exchange(self, address: int, message_class: int, raw: bytes) -> bytes:
        prefix = vendor_message(address)[:-1]
        reply = self._send_recv(vendor_message(address, message_class, encode(raw)), prefix, True)
        return decode(reply[len(prefix):-1])

    def raw_exchange(self, address: int, message_class: int, payload: bytes, reply: bool = True) -> bytes:
        prefix = vendor_message(address)[:-1]
        got = self._send_recv(vendor_message(address, message_class, payload), prefix, reply)
        return got[len(prefix):-1] if reply else b""


class LocalTransport(_Base):
    """`sim` is a gp100sim.core.Sim. Time in the sim advances while it waits."""

    def __init__(self, sim, timeout: float = 2.0):
        self.sim, self.timeout = sim, timeout

    def _send_recv(self, message, prefix, wait_reply):
        self.sim.midi_in(message)
        if not wait_reply:
            self.sim.run(0.02)
            return b""
        waited = 0.0
        while waited < self.timeout:
            self.sim.run(0.002)
            waited += 0.002
            while (out := self.sim.midi_out()) is not None:
                if out.startswith(prefix):
                    return out
        raise TimeoutError("the simulated pedal did not reply")


class LiveTransport(_Base):
    """For a sim whose firmware runs in its own thread (live window): send, then wait for the answer in wall-clock time."""

    def __init__(self, sim, timeout: float = 2.0, lock: threading.Lock | None = None):
        self.sim, self.timeout = sim, timeout
        self.lock = lock or threading.Lock()          # share it with SimServer so that only one of them reads the answers

    def _send_recv(self, message, prefix, wait_reply):
        with self.lock:
            self.sim.midi_in(message)
            if not wait_reply:
                return b""
            end = time.monotonic() + self.timeout
            while time.monotonic() < end:
                while (out := self.sim.midi_out()) is not None:
                    if out.startswith(prefix):
                        return out
                time.sleep(0.002)
        raise TimeoutError("the simulated pedal did not reply")


class TcpTransport(_Base):
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT, timeout: float = 5.0):
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)

    def close(self):
        self.sock.close()

    def _read(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("the simulator closed the connection")
            data += chunk
        return data

    def _send_recv(self, message, prefix, wait_reply):
        self.sock.sendall(struct.pack(">I", len(message)) + message)
        if not wait_reply:
            return b""
        end = time.monotonic() + self.timeout
        while time.monotonic() < end:
            self.sock.settimeout(max(0.05, end - time.monotonic()))
            (size,) = struct.unpack(">I", self._read(4))
            frame = self._read(size)
            if frame.startswith(prefix):
                return frame
        raise TimeoutError("the simulated pedal did not reply")


class SimServer:
    """TCP side of the sim. Sockets live in their own threads; the thread that runs the sim calls `service()` between
    run slices (it moves requests into the sim and answers go back to the connection that is open)."""

    def __init__(self, sim, port: int = DEFAULT_PORT, host: str = "127.0.0.1", io_lock: threading.Lock | None = None,
                 pedal=None):
        self.sim = sim
        self.pedal = pedal                            # recovery.PedalMode: device record, recovery mode, firmware update
        self.io_lock = io_lock or threading.Lock()
        self.requests: queue.Queue[bytes] = queue.Queue()
        self.clients: list[socket.socket] = []
        self.lock = threading.Lock()
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with self.lock:
                self.clients.append(conn)
            threading.Thread(target=self._reader, args=(conn,), daemon=True).start()

    def _reader(self, conn):
        try:
            while self.running:
                head = b""
                while len(head) < 4:
                    chunk = conn.recv(4 - len(head))
                    if not chunk:
                        raise ConnectionError
                    head += chunk
                (size,) = struct.unpack(">I", head)
                if size > 65536:
                    raise ConnectionError
                body = b""
                while len(body) < size:
                    chunk = conn.recv(size - len(body))
                    if not chunk:
                        raise ConnectionError
                    body += chunk
                if body.startswith(b"\x00"):                  # not SysEx: "what are you" (USB product + session)
                    if self.pedal and body == b"\x00MODE":
                        reply = self.pedal.describe()
                        conn.sendall(struct.pack(">I", len(reply)) + reply)
                    elif self.pedal and body == b"\x00RECOVERY":      # the footswitch combo at power-on (scripts, tests)
                        self.pedal.enter_recovery()
                    continue
                self.requests.put(body)
        except (ConnectionError, OSError):
            with self.lock:
                if conn in self.clients:
                    self.clients.remove(conn)
            conn.close()

    def service(self):
        """Call from the sim's thread (headless) or from a timer thread (live window)."""
        outs = []
        while True:
            try:
                request = self.requests.get_nowait()
            except queue.Empty:
                break
            replies = self.pedal.handle(request) if self.pedal else None
            if replies is None:
                self.sim.midi_in(request)
            else:
                outs += replies
        if not self.io_lock.acquire(blocking=False):
            self._send(outs)
            return
        try:
            while (out := self.sim.midi_out()) is not None:
                outs.append(out)
        finally:
            self.io_lock.release()
        self._send(outs)

    def _send(self, outs):
        for out in outs:
            frame = struct.pack(">I", len(out)) + out
            with self.lock:
                clients = list(self.clients)
            for c in clients:
                try:
                    c.sendall(frame)
                except OSError:
                    pass

    def close(self):
        self.running = False
        self.srv.close()
        with self.lock:
            for c in self.clients:
                c.close()
SimTransport = TcpTransport            # the name used in notes/PLAN_sim.md
