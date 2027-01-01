"""
Auto scale  (FischMacro / elderclock).

All reel readers go by where the game normally puts the reel: 85.7 % down, 40.4 % of the window wide,
marker 5.85 % high. When a player's game shows it elsewhere or in another size, Fitter finds the real
reel once and `reel_rect` gives the readers a made-up window in which that reel sits where it belongs.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional, Tuple

import numpy as np
from PIL import Image

from .vision import SMALL_H, SMALL_W, SEARCH_Y0, SEARCH_Y1, TRACK_W, ReelVision

MARK_H, REEL_Y = 0.0585, 0.8567
Rect = Tuple[int, int, int, int]


def valid(fit) -> bool:
    """[window w, h, shift x, y, scale x, y] (shares of the window)."""
    return isinstance(fit, (list, tuple)) and len(fit) == 6 \
        and all(type(v) in (int, float) and abs(v) < 1e5 for v in fit) \
        and fit[0] >= 200 and fit[1] >= 200 and max(abs(fit[2]), abs(fit[3])) <= 3.0 \
        and all(0.3 <= v <= 3.0 for v in fit[4:])


def fits(fit, w: int, h: int) -> bool:
    """Made for a window of this shape? (Another shape: the game lays the reel out anew.)"""
    return valid(fit) and abs((w / max(1, h)) / (fit[0] / fit[1]) - 1) < 0.03


def reel_rect(rect: Rect, fit) -> Rect:
    x, y, w, h = rect
    if not fit or not fits(fit, w, h):
        return rect
    return int(round(x + fit[2] * w)), int(round(y + fit[3] * h)), int(round(fit[4] * w)), int(round(fit[5] * h))


class Fitter:
    """Give it pictures of the whole game window; `result` is set once the same reel was seen moving."""
    SCALES = tuple(1.13 ** k for k in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5))
    WIDE = tuple(1.06 ** k for k in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6))      # and its width, apart
    SHIFT = (0.0, -0.04, 0.04, -0.08, 0.08)
    NEED = 28

    def __init__(self) -> None:
        self.result: Optional[List[float]] = None
        self.usual = False                          # it already sits where it belongs
        self._todo: List[Tuple[float, float, float, float, float]] = []
        self._again = 0
        self._key = None
        self._soft = 0                              # doubled picture: its edges are this many px wider
        self._drop()

    def _drop(self) -> None:
        self._at = None                             # (vision, crop x, y, w, h, made-up w, h, region x)
        self._seen: List[Tuple[float, ...]] = []
        self._miss = 0
        self._edge: List[np.ndarray] = []           # per picture: window columns that belong to the track

    def _look_at_edge(self, img, r) -> None:
        """Columns that show the track's upper and lower edge, over the whole width of the window.
        The bar and the marker hide it, but they are always on the track."""
        y0, y1, ph = self._at[2] + r.track_rows[0], self._at[2] + r.track_rows[1], r.pill.bot - r.pill.top + 1
        o, i = max(2, int(round(0.035 * ph))) + self._soft, max(1, int(round(0.025 * ph))) + self._soft
        if y0 - o < 0 or y1 + o >= img.shape[0]:
            return
        a, b, c, d = (img[y].astype(np.int16) for y in (y0 - o, y0 + i, y1 - i, y1 + o))
        e = np.minimum(np.abs(a - b).max(axis=1), np.abs(c - d).max(axis=1))
        n, k = int(self._at[1] + 0.5 * sum(r.track_cols)), int(5 * ph)
        own = np.zeros(e.size, bool)
        for p, q in (r.bar_px or (0, -1), (r.pill.x0, r.pill.x1)):
            own[max(0, self._at[1] + p - 3):max(0, self._at[1] + q + 4)] = True
        part = e[max(0, n - k):n + k][~own[max(0, n - k):n + k]]
        if part.size < 0.5 * ph:
            return
        self._edge.append((e > max(6.0, 0.3 * float(np.median(part)))) | own)

    def _ends(self, near: float, ph: float) -> Optional[Tuple[float, float]]:
        """First and last column of the track: its edge shows there nearly always, scenery only at times."""
        if len(self._edge) < 5:
            return None
        ix = np.flatnonzero(np.mean(self._edge[-25:], axis=0) > 0.6)
        if ix.size == 0:
            return None
        cut = np.flatnonzero(np.diff(ix) > max(3, 0.25 * ph))
        a, b = ix[np.r_[0, cut + 1]], ix[np.r_[cut, ix.size - 1]]
        k = np.flatnonzero((a <= near) & (b >= near))
        return (float(a[k[0]]), float(b[k[0]])) if k.size else None

    @staticmethod
    def _view(W: int, H: int, s: float, k: float, dx: float, top: float):
        """Crop of the window and the window size to pretend, for a reel s (k times as wide) as large."""
        vh, vw = int(H * s), int(W * s * k)
        c = W / 2 + dx * W
        half = int(max(0.26 * vw, 0.42 * vh))
        x0, x1 = max(0, int(c - half)), min(W, int(c + half))
        y0 = int(top)
        y1 = min(H, y0 + int(vh * SEARCH_Y1) - int(vh * SEARCH_Y0))
        return x0, y0, x1 - x0, y1 - y0, vw, vh, int(round(vw / 2 - (c - x0)))

    def _plan(self, W: int, H: int) -> None:
        for dx in self.SHIFT:
            for s in self.SCALES:
                vh = H * s
                # in a crop of 0.31 vh the marker's middle may be 0.04 - 0.27 vh down
                first = REEL_Y * H - 0.19 * vh
                tops = [first] + [first + d * 0.2 * vh for d in (-1, 1, -2)]
                for i, t in enumerate(tops):
                    if 0.3 * H <= t <= H - 0.16 * vh:
                        self._todo.append((i + abs(np.log(s)) * 4 + abs(dx) * 40, s, 1.0, dx, t))
        # the likeliest ones again and again: the reel may come up any moment
        plan = sorted(self._todo)
        self._todo = []
        for i in range(8, max(9, len(plan)), 8):
            self._todo += plan[:8] + plan[i:i + 8]

    def feed(self, img: np.ndarray, budget: float = 0.25) -> bool:
        """One picture of the whole window. True when done."""
        H, W = img.shape[:2]
        if W < SMALL_W or H < SMALL_H:              # small window: a smaller reel in it would be too blurred
            size, self._soft = [W, H], 2
            W, H = 2 * W, 2 * H
            img = np.asarray(Image.fromarray(img).resize((W, H), Image.BILINEAR))
            if self._feed(img, W, H, budget):
                self.result[:2] = size
            return self.result is not None
        return self._feed(img, W, H, budget)

    def _feed(self, img: np.ndarray, W: int, H: int, budget: float) -> bool:
        if self._at is not None:
            self._follow(img, W, H)
            return self.result is not None
        t0 = time.perf_counter()
        if not self._todo:
            self._plan(W, H)
        while self._todo and time.perf_counter() - t0 < budget:
            _, s, k, dx, top = self._key = self._todo.pop(0)
            self._again = 0
            x, y, w, h, vw, vh, rx = self._view(W, H, s, k, dx, top)
            if h < 0.12 * vh or w < 100:
                continue
            usual = TRACK_W * W / (MARK_H * H)      # track width / marker height
            v = ReelVision(ratios=tuple(usual * k * q for q in ((1.0,) if k != 1.0 else self.WIDE)))
            r = v._plain_look(img[y:y + h, x:x + w], vw, vh, rx, 0)
            if r.present and r.edge_strength > 0.2:
                self._at = (v, x, y, w, h, vw, vh, rx)
                self._note(r)
                break
        return False

    def _note(self, r) -> None:
        _, x, y, *_ = self._at
        p = r.pill
        self._seen.append((x + 0.5 * (r.track_cols[0] + r.track_cols[1] + 1), y + 0.5 * (p.top + p.bot + 1),
                           r.track_cols[1] - r.track_cols[0] + 1, p.bot - p.top + 1,
                           r.det.fish_x, r.det.bar_center))

    def _follow(self, img, W: int, H: int) -> None:
        v, x, y, w, h, vw, vh, rx = self._at
        r = v._plain_look(img[y:y + h, x:x + w], vw, vh, rx, 0)
        if not r.present:
            self._miss += 1
            if self._miss > 6:
                if len(self._seen) >= 5:            # that fish is gone: look there first for the next one
                    self._todo.insert(0, self._key)
                self._drop()
            return
        self._note(r)
        self._look_at_edge(img, r)
        a = np.array(self._seen[-40:])                # not all: it slides in at first
        mid = np.median(a[:, :4], axis=0)
        same = (np.abs(a[:, :4] - mid) <= (4, 4, 0.02 * mid[2] + 2, 3)).all(axis=1)
        need = 10 if self._again else self.NEED         # the second look: it was seen moving already
        if same.sum() >= need and same.mean() > 0.8 and (
                self._again or max(np.ptp(a[same, 4]), np.ptp(a[same, 5])) > 0.1):
            cx, cy, tw, ph = np.mean(a[same, :4], axis=0)
            ends = self._ends(cx, ph)
            if ends is not None and 0.5 * tw <= ends[1] - ends[0] + 1 <= 1.9 * tw:
                was, mid, tw = tw, 0.5 * (ends[0] + ends[1] + 1), ends[1] - ends[0] + 1
                if self._again < 4 and (abs(tw / was - 1) > 0.025 or abs(mid - x - vw / 2 + rx) > 0.006 * W):
                    # it looked for a track of another width: once more, now with the right one
                    self._again += 1
                    self._drop()
                    s = ph / (MARK_H * H)
                    self._key = (0.0, s, tw / (TRACK_W * W) / s, mid / W - 0.5, y)
                    self._at = (ReelVision(ratios=(tw / ph,)), *self._view(W, H, *self._key[1:]))
                    return
                self._done(0.5 * (ends[0] + ends[1] + 1), cy, ends[1] - ends[0] + 1, ph, W, H)
            elif len(self._seen) >= 90:
                self._drop()
        elif len(self._seen) >= 200:                 # nothing moves: a part of the scenery
            self._drop()

    def _done(self, cx, cy, tw, ph, W: int, H: int) -> None:
        kx, ky = tw / (TRACK_W * W), ph / (MARK_H * H)
        kx = 1.0 if abs(kx - 1) < 0.02 else kx
        ky = 1.0 if abs(ky - 1) < 0.04 else ky      # a pixel or two of the marker's height
        dx, dy = cx / W - kx / 2, cy / H - REEL_Y * ky
        dx, dy = (0.0 if abs(cx / W - 0.5) < 0.004 and kx == 1.0 else dx), (0.0 if abs(dy) < 0.012 and ky == 1.0 else dy)
        self.usual = (kx, ky, dx, dy) == (1.0, 1.0, 0.0, 0.0)
        self.result = [W, H, round(float(dx), 5), round(float(dy), 5), round(float(kx), 5), round(float(ky), 5)]


class AutoScale(threading.Thread):
    """Watches the game window for a reel (no clicks, no keys) and calls done(fit | None, text)."""

    def __init__(self, find_rect: Callable, done: Callable, say: Callable, secs: float = 90.0) -> None:
        super().__init__(daemon=True)
        self.find_rect, self.done, self.say, self.secs = find_rect, done, say, secs
        self._halt = threading.Event()
        self.fitter: Optional[Fitter] = None

    @property
    def close(self) -> bool:
        """Something that looks like a reel was seen several times in a row."""
        return self.fitter is not None and len(self.fitter._seen) >= 5

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        try:
            self._watch()
        except Exception as e:
            self.done(None, f"Auto scale stopped: {e}")

    def _watch(self) -> None:
        from .engine import FischEngine, mss
        t0, size, f = time.perf_counter(), None, Fitter()
        self.fitter = f
        with mss.mss() as sct:
            while not self._halt.is_set():
                left = self.secs - (time.perf_counter() - t0)
                if left <= 0:
                    self.done(None, "No reel found. Hook a fish with a normal rod and try again.")
                    return
                rect = self.find_rect()
                if rect is None:
                    self.say("Roblox window not found")
                    self._halt.wait(0.5)
                    continue
                if rect[2:] != size:
                    size, f = rect[2:], Fitter()
                    self.fitter = f
                self.say(f"Found something, checking..." if f._at else f"Looking for your reel ({left:.0f} s)")
                if f.feed(FischEngine._grab(sct, *rect)):
                    self.done(f.result, "Your screen already fits, nothing to change." if f.usual else
                              f"Done: reel {100 * f.result[4]:.0f}% wide, {100 * f.result[5]:.0f}% high of the usual size.")
                    return
                self._halt.wait(0.03 if f._at else 0.005)
        self.done(None, "Auto scale stopped.")
