"""Small, quiet sounds for the window's buttons. They are made here from sine waves: no files, no downloads.

Only what the user presses makes a sound, never the fishing. play() returns at once; one thread plays,
and a click during another click replaces it instead of queueing up.
"""
from __future__ import annotations

import io
import threading
import wave
from typing import Dict, List, Optional, Tuple

RATE = 22050
Note = Tuple[float, float, float, float]          # start s, frequency Hz, length s, loudness 0-1

# (soft: every theme) and (vapor: a bit of an old synthesizer, with a small echo)
SOFT: Dict[str, List[Note]] = {
    "tap": [(0, 620, 0.035, 0.7)], "page": [(0, 440, 0.05, 0.6), (0.02, 660, 0.05, 0.4)],
    "on": [(0, 520, 0.05, 0.6), (0.05, 780, 0.07, 0.6)], "off": [(0, 700, 0.05, 0.6), (0.05, 470, 0.07, 0.6)],
    "start": [(0, 392, 0.09, 0.6), (0.08, 523, 0.09, 0.6), (0.16, 784, 0.16, 0.6)],
    "stop": [(0, 523, 0.09, 0.6), (0.08, 392, 0.16, 0.6)],
}
VAPOR: Dict[str, List[Note]] = {
    "tap": [(0, 740, 0.06, 0.6), (0, 1480, 0.03, 0.2)], "page": [(0, 370, 0.12, 0.5), (0.03, 555, 0.12, 0.45), (0.06, 740, 0.12, 0.35)],
    "on": [(0, 466, 0.09, 0.5), (0.07, 698, 0.16, 0.55)], "off": [(0, 698, 0.09, 0.5), (0.07, 466, 0.16, 0.55)],
    "start": [(0, 233, 0.45, 0.4), (0.05, 349, 0.42, 0.4), (0.10, 440, 0.40, 0.4), (0.15, 523, 0.45, 0.45)],
    "stop": [(0, 440, 0.30, 0.4), (0.08, 349, 0.30, 0.4), (0.16, 262, 0.34, 0.45)],
}
KINDS = tuple(SOFT)


def make(kind: str, vapor: bool = False, volume: float = 0.25) -> bytes:
    """The sound as a wav file in memory. volume 0 to 1."""
    import numpy as np
    notes = (VAPOR if vapor else SOFT)[kind]
    tail = 0.22 if vapor else 0.02
    out = np.zeros(int(RATE * (max(s + n for s, _, n, _ in notes) + tail)), np.float64)
    for start, freq, length, loud in notes:
        t = np.arange(int(RATE * length)) / RATE
        bend = 1 + (0.004 * np.sin(2 * np.pi * 5.5 * t) if vapor else 0)                # a worn tape
        tone = np.sin(2 * np.pi * freq * t * bend)
        if vapor:
            tone = 0.72 * tone + 0.28 * np.sin(2 * np.pi * freq * 1.006 * t) + 0.12 * np.sin(4 * np.pi * freq * t)
        shape = np.minimum(1, t / 0.004) * np.exp(-3.2 * t / length) * np.minimum(1, (length - t) / 0.006)
        i = int(RATE * start)
        out[i:i + len(t)] += loud * tone * shape
    if vapor:
        for delay, much in ((0.09, 0.30), (0.18, 0.12)):
            d = int(RATE * delay)
            out[d:] += much * out[:-d].copy()
    peak = max(1.0, float(np.abs(out).max()))
    out = out / peak * min(1.0, max(0.0, volume)) * 0.55                                # never near full scale
    out[-60:] *= np.linspace(1, 0, 60)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((out * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def _speak(data: bytes) -> None:
    import winsound
    winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_NODEFAULT)


class Player:
    def __init__(self, speak=None) -> None:
        self._speak = speak or _speak                                          # looked up now: tests put in a silent one
        self._made: Dict[tuple, bytes] = {}
        self._next: Optional[tuple] = None
        self._wake = threading.Event()
        self._th: Optional[threading.Thread] = None

    def play(self, kind: str, vapor: bool = False, volume: float = 0.25) -> None:
        if kind not in KINDS or volume <= 0:
            return
        self._next = (kind, bool(vapor), round(min(1.0, volume), 2))
        if self._th is None:
            self._th = threading.Thread(target=self._work, daemon=True)
            self._th.start()
        self._wake.set()

    def _work(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            want, self._next = self._next, None
            if want is None:
                continue
            try:
                if want not in self._made:
                    if len(self._made) > 40:
                        self._made.clear()
                    self._made[want] = make(*want)
                self._speak(self._made[want])
            except Exception:                      # no sound card: stay silent
                pass
