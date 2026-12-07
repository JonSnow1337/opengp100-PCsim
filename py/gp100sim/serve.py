"""Run the sim as a server for SysEx clients (headless, no audio device):
    python -m gp100sim.serve --flash FLASH [--port 47100] [--speed 1] [--in di.wav]
The firmware runs in virtual pedal time, paced to wall-clock time times --speed. Ctrl-C stops it."""
import argparse
import sys
import time

from . import paths
from .core import Sim
from .transport import DEFAULT_PORT, SimServer


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--flash", required=True)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--speed", type=float, default=1.0, help="virtual seconds per real second")
    ap.add_argument("--in", dest="wav", help="WAV file to play in as the guitar signal (loops)")
    ap.add_argument("--usb-audio", action="store_true", help="model Windows USB audio as running")
    ap.add_argument("--model", help="performance-model JSON (default costs/default.json; e.g. costs/measured.json)")
    a = ap.parse_args(argv)
    sim = Sim(a.flash)
    if a.model:
        from . import model_file
        model_file.load(sim, a.model)
    if a.wav:
        from .testsig import read_wav
        import numpy as np
        w = read_wav(a.wav)
        sim.set_input(np.tile(w, (1, 2))[:, :2] if w.shape[1] == 1 else w)
    if a.usb_audio:
        sim.usb_audio(True)
    rc = sim.boot()
    if rc:
        print(f"firmware startup fault {rc}", file=sys.stderr)
    server = SimServer(sim, a.port)
    print(f"gp100sim: listening on 127.0.0.1:{server.port} (virtual t={sim.now:.2f}s)", flush=True)   # tests read the port from here
    slice_s = 0.005
    last = time.monotonic()
    try:
        while not sim.reset_requested:
            server.service()
            sim.run(slice_s * a.speed)
            last += slice_s
            delay = last - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                last = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    if sim.reset_requested:
        print("the firmware asked for a reset (not simulated); exiting", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
