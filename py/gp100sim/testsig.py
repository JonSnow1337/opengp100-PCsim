"""Test signals for the sim: a plucked-string DI-like signal (Karplus-Strong), mono, 44.1 kHz, 24 bit."""
import numpy as np
import wave

RATE = 44100


def pluck(freq: float, seconds: float, amp: float = 0.1, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    period = int(RATE / freq)
    buf = rng.uniform(-1, 1, period)
    out = np.zeros(n)
    for i in range(n):
        j = i % period
        out[i] = buf[j]
        buf[j] = 0.5 * (buf[j] + buf[(j + 1) % period]) * 0.996
    return amp * out / max(1e-9, np.abs(out).max())


def riff(seconds: float = 8.0) -> np.ndarray:
    """E2 A2 D3 G3 chord-ish plucks, one every 1.5 s."""
    out = np.zeros(int(seconds * RATE))
    notes = [82.4, 110.0, 146.8, 196.0, 246.9]
    for k, f in enumerate(notes):
        start = int(k * 1.5 * RATE)
        if start >= len(out):
            break
        p = pluck(f, 1.5, seed=k + 1)
        out[start:start + len(p)] += p[:len(out) - start]
    return out


def write_wav(path, mono: np.ndarray, stereo: bool = False) -> None:
    x = np.clip(mono, -1, 1)
    pcm = (x * 8388607).astype(np.int32)
    if stereo:
        pcm = np.repeat(pcm[:, None], 2, axis=1).reshape(-1)
    raw = bytearray()
    for v in pcm:
        raw += int(v).to_bytes(4, "little", signed=True)[:3]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2 if stereo else 1)
        w.setsampwidth(3)
        w.setframerate(RATE)
        w.writeframes(bytes(raw))


def read_wav(path) -> np.ndarray:
    """Return float array shape (frames, channels)."""
    with wave.open(str(path), "rb") as w:
        ch, width, n = w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    a = np.frombuffer(raw, dtype=np.uint8).reshape(-1, width)
    pad = np.zeros((len(a), 4), dtype=np.uint8)
    pad[:, 4 - width:] = a
    v = pad.view("<i4").reshape(-1).astype(np.float64) / 2147483648.0
    return v.reshape(-1, ch)
