"""Auto appraise for the Appraise Anywhere gamepass.

With the gamepass, Fisch puts an "Appraise" button in your inventory, so no NPC walk is needed.
Like other Fisch appraisal macros, the buttons are pointed out once (hover + countdown) and
saved as fractions of the Roblox window, so they keep working if the window size changes.

Loop: [click Appraise] -> [click Yes, if set] -> wait -> look at the watch spot -> repeat.
Stops after N appraisals, when the watch spot changes (e.g. a mutation tag appears on the fish
card), when Roblox goes away, or with F7 / Stop.

Screen reading + normal clicks only.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional, Tuple

import numpy as np

from .win32_utils import ensure_roblox_cast_ready, find_roblox_client_rect, is_roblox_foreground, move_and_click

try:
    import mss
except Exception:          # pragma: no cover
    mss = None

Point = Tuple[float, float]          # fraction of the Roblox client area


def to_screen(rect, p: Point) -> Tuple[int, int]:
    rx, ry, rw, rh = rect
    return int(rx + p[0] * rw), int(ry + p[1] * rh)


def to_rel(rect, x: int, y: int) -> Optional[Point]:
    rx, ry, rw, rh = rect
    fx, fy = (x - rx) / max(1, rw), (y - ry) / max(1, rh)
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        return None
    return round(fx, 4), round(fy, 4)


def grab_patch(sct, rect, p: Point, half: int = 10) -> np.ndarray:
    x, y = to_screen(rect, p)
    img = np.asarray(sct.grab({"left": x - half, "top": y - half, "width": 2 * half, "height": 2 * half}))
    return img[:, :, :3].astype(np.int16)


def patch_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a - b).mean())


class AutoAppraiser:
    def __init__(self, appraise_pt: Point, confirm_pt: Optional[Point], watch_pt: Optional[Point],
                 count: int, delay: float, log: Callable[[str], None],
                 on_done: Optional[Callable[[str], None]] = None) -> None:
        self.appraise_pt, self.confirm_pt, self.watch_pt = appraise_pt, confirm_pt, watch_pt
        self.count, self.delay = max(1, int(count)), max(0.8, float(delay))
        self.log, self.on_done = log, on_done
        self.done = 0
        self._stop = threading.Event()
        self._th: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._th is not None and self._th.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def stop(self) -> None:
        self._stop.set()

    def _finish(self, why: str) -> None:
        try:
            self.log(f"Auto appraise: {why} ({self.done} appraised)")
        finally:
            if self.on_done:
                self.on_done(why)

    def _run(self) -> None:
        try:
            why = self._work()
        except Exception as e:                     # never die silently: the Start button must come back
            why = f"error: {e}"
        self._finish(why)

    def _work(self) -> str:
        if mss is None:
            return "screen capture missing"
        rect = find_roblox_client_rect()
        if rect is None:
            return "Roblox not found"
        ensure_roblox_cast_ready(rect)
        time.sleep(0.2)
        with mss.mss() as sct:
            base = grab_patch(sct, rect, self.watch_pt) if self.watch_pt else None
            while not self._stop.is_set() and self.done < self.count:
                rect = find_roblox_client_rect()
                if rect is None:
                    return "Roblox closed"
                if not is_roblox_foreground():         # another window is in front: don't click on it
                    if self._stop.wait(0.3):
                        break
                    continue
                move_and_click(*to_screen(rect, self.appraise_pt))
                if self._stop.wait(0.45):
                    break
                if self.confirm_pt:
                    move_and_click(*to_screen(rect, self.confirm_pt))
                if self._stop.wait(self.delay):
                    break
                self.done += 1
                if base is not None:
                    now = grab_patch(sct, rect, self.watch_pt)
                    d = patch_diff(base, now)
                    if d >= 18.0:
                        return "the watch spot changed - check your fish!"
        return "stopped" if self._stop.is_set() else "done"
