"""
Was that fish really caught?  (FischMacro / elderclock)

After every catch the game writes "You just caught a ..." over the hotbar. A reel that only vanished from
sight, or a progress bar read wrong, is no catch, so CatchJudge goes by that text. (A pet's "Extra! Your ...
caught a ..." is somebody else's fish.) Until the text was read once, nobody knows whether it can be read on
this PC: then the first impression counts right away and the text only corrects it.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Callable, Optional, Tuple

import numpy as np

from .screentext import plain, read

AREA = (0.20, 0.735, 0.80, 0.885)       # where it is, shares of the game window
CAUGHT = re.compile(r"\bjust ?c ?[a-z0-9]{0,2} ?ug[a-z0-9]{0,2}\b")
Rect = Tuple[int, int, int, int]


def says_caught(lines) -> bool:
    return any(CAUGHT.search(plain(ln.text)) for ln in lines)


class CatchText(threading.Thread):
    """Takes pictures of that place for a few seconds and reads them in order, so a slow reader misses nothing.
    go=False: only pictures for now, reading starts with go()."""

    def __init__(self, rect: Rect, secs: float = 4.0, reader: Optional[Callable] = None, go: bool = True) -> None:
        super().__init__(daemon=True)
        self.rect, self.secs, self.reader = rect, secs, reader or read
        self.seen, self.looks, self.failed = False, 0, False
        self._halt, self._go = threading.Event(), threading.Event()
        self._shots, self._filmed = deque(), False
        if go:
            self._go.set()

    def go(self) -> None:
        self._go.set()

    def stop(self) -> None:
        self._halt.set()
        self._go.set()

    def _film(self) -> None:
        from .engine import mss
        x, y, w, h = self.rect
        a, b, c, d = AREA
        box = {"left": int(x + a * w), "top": int(y + b * h), "width": int((c - a) * w), "height": int((d - b) * h)}
        end = None
        try:
            with mss.mss() as sct:
                while not self._halt.is_set() and not self.seen:
                    if not self._go.is_set():
                        while len(self._shots) > 15:          # not over yet: the last 3 s will do
                            self._shots.popleft()
                    elif end is None:
                        end = time.perf_counter() + self.secs
                    elif time.perf_counter() >= end:
                        break
                    shot = sct.grab(box)
                    self._shots.append(np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4))
                    self._halt.wait(0.2)
        except Exception:
            self.failed = True
        finally:
            self._filmed = True

    def run(self) -> None:
        threading.Thread(target=self._film, daemon=True).start()
        self._go.wait()
        try:
            while not self._halt.is_set():
                if not self._shots:
                    if self._filmed:
                        return
                    self._halt.wait(0.03)
                    continue
                img = self._shots.popleft()
                if says_caught(self.reader(img, 2 if self.rect[3] < 1000 else 1)):
                    self.seen = True
                    return
                self.looks += 1
        except Exception:                        # no text recognition on this PC
            self.failed = True
        finally:
            self._halt.set()
            self._shots.clear()


class CatchJudge:
    """open() at the end of a reel, poll() now and then; both return the change of (caught, got away)."""

    def __init__(self, reader: Optional[Callable] = None) -> None:
        self.reader = reader
        self.trust = False                       # the text was read before: no text = no fish
        self._watch: Optional[CatchText] = None
        self._early: Optional[CatchText] = None  # the bar is gone, maybe the reel is over
        self._first: Optional[bool] = None       # what the progress bar said
        self._said: Optional[bool] = None        # what has been counted so far

    @property
    def busy(self) -> bool:
        """Nothing counted yet for the last reel."""
        return self._watch is not None and self._said is None

    @staticmethod
    def _change(old: Optional[bool], new: Optional[bool]) -> Tuple[int, int]:
        n = lambda v, k: int(v is k)
        return n(new, True) - n(old, True), n(new, False) - n(old, False)

    def peek(self, rect: Rect, gone: bool) -> None:
        """While reeling: is the bar out of sight? The text may come now, and it doesn't stay long."""
        if not gone:
            if self._early is not None:
                self._early.stop()
                self._early = None
        elif self._early is None:
            self._early = CatchText(rect, reader=self.reader, go=False)
            self._early.start()

    def open(self, rect: Rect, first: Optional[bool]) -> Tuple[int, int]:
        """first: True / False as the progress bar had it, None = it couldn't be read."""
        a = self.close()
        self._first, self._said = first, None if self.trust else first
        self.peek(rect, True)
        self._watch, self._early = self._early, None
        self._watch.go()
        b = self._change(None, self._said)
        return a[0] + b[0], a[1] + b[1]

    def poll(self) -> Tuple[int, int]:
        w = self._watch
        if w is None:
            return 0, 0
        if w.seen:
            self.trust, end = True, True
        elif w.is_alive():
            return 0, 0
        elif w.failed:
            self.trust = False
            end = self._first is not False       # as good as it gets: a reel that ended is a catch
        elif self.trust and w.looks >= 3:
            end = False
        else:
            end = self._first is True
        self._watch, old = None, self._said
        self._said = end
        return self._change(old, end)

    def close(self) -> Tuple[int, int]:
        """The next reel is over, or the macro stops: decide now."""
        w = self._watch
        if w is None:
            return 0, 0
        w.stop()
        w.join(0.3)
        if w.is_alive():                         # still reading: go by the progress bar
            self._watch, old, self._said = None, self._said, self._first is True
            return self._change(old, self._said)
        if not w.seen and w.looks < 3 and not w.failed:       # hardly looked
            self._watch, old, self._said = None, self._said, self._first is True
            return self._change(old, self._said)
        return self.poll()
