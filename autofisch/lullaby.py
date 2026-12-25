"""
Lullaby's reel  (Dexterity / elderclock).

A white-framed track with the bar inside it, and above it a black half ring (the metronome) with
lit sections and a needle that swings from end to end at one speed. A click while the needle is
over a lit section is a hit (status effect, progress); a click anywhere else is a miss and takes
progress away. So the button may only go DOWN over a lit section, but may come up at any time.
The bar turns dark while the fish is outside of it, the needle is white on some skins and
coloured on others: everything here goes by shapes and by "bright on the black ring".

Measured on the live game at 2560x1369; all sizes are relative to the client height.
"""
from __future__ import annotations

from collections import deque
from typing import List, Optional, Tuple

import numpy as np

from .vision import ReelVision, VisionResult, SEARCH_Y0

REF_H = 1369.0
TRACK_W, TRACK_H = 1036.0, 43.0         # inside of the frame
RING_IN, RING_OUT = 172.0, 205.0        # the black ring around the middle of the track's top line
ANG = np.arange(2.0, 179.0, 1.0)        # 0 = left end, 90 = straight up, 180 = right end
SWING_LO, SWING_HI = 3.0, 177.0         # the needle turns around here
TRACK_RGB = np.array([62.0, 57.0, 73.0], np.float32)


class Metronome:
    """Needle and lit sections. The needle moves so evenly that its place is predicted from the
    last second of sightings: over a lit section it can't be seen well, and effects cover it."""
    SPAN = SWING_HI - SWING_LO

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.speed: Optional[float] = None        # degrees / s
        self._pts: deque = deque(maxlen=240)      # (t, angle)
        self._phase: Optional[Tuple[float, float]] = None    # (t, place on the unfolded swing)
        self._lit: Optional[np.ndarray] = None
        self._stray: deque = deque(maxlen=120)    # needle-like sightings away from the prediction
        self._n = 0
        self.fit_err = 99.0

    # ---- unfolded swing: 0..SPAN going right, SPAN..2 SPAN coming back
    def _fold(self, u):
        u = np.mod(u, 2 * self.SPAN)
        return SWING_LO + np.where(u <= self.SPAN, u, 2 * self.SPAN - u)

    def angle(self, t: float) -> Optional[float]:
        if self._phase is None or self.speed is None:
            return None
        return float(self._fold(self._phase[1] + self.speed * (t - self._phase[0])))

    @property
    def sure(self) -> bool:
        return self._phase is not None and self.fit_err < 5.0 and self._n >= 6

    def look(self, ring: np.ndarray, t: float) -> None:
        """ring = mean brightness of the ring for every angle in ANG."""
        self._n += 1
        pred = self.angle(t)
        near = np.zeros(ANG.size, bool) if pred is None else np.abs(ANG - pred) < 14
        lit = (ring > 88).astype(np.float32)
        if self._lit is None:
            self._lit = 0.6 * lit
        else:
            k = 0.12 if self._n < 40 else 0.006      # sections stay put; effects pass
            self._lit = np.where(near, self._lit, (1 - k) * self._lit + k * lit)
        wall = self._mask(3)
        # the needle: a hump on the black part
        dark = ~wall
        if dark.sum() < 30:
            return
        base = float(np.median(ring[dark]))
        hump = np.where(dark, np.clip(ring - base - 18.0, 0, 120), 0.0)
        seen = None
        if pred is not None and self.sure:
            seen = self._needle(np.where(np.abs(ANG - pred) < 22, hump, 0.0), wall)
            if seen is None:
                off = self._needle(hump, wall)
                if off is not None:
                    self._stray.append((t, off))
        else:
            seen = self._needle(hump, wall)
        if seen is not None:
            self._pts.append((t, seen))
        while self._pts and t - self._pts[0][0] > 1.6:
            self._pts.popleft()
        while self._stray and t - self._stray[0][0] > 0.9:
            self._stray.popleft()
        if len(self._stray) >= 7 and len(self._stray) > 2 * sum(t - q[0] <= 0.9 for q in self._pts):
            self._relock(t)
        self._fit(t)

    @staticmethod
    def _needle(hump: np.ndarray, wall: np.ndarray) -> Optional[float]:
        c = np.convolve(hump, np.ones(9), "same")
        i = int(np.argmax(c))
        if c[i] < 150:
            return None
        a, b = max(0, i - 9), min(ANG.size, i + 10)
        wide = int((hump[max(0, i - 25):i + 26] > 0).sum())
        # whole needle on black, and no flash over a wide piece of the ring
        if wall[a:b].any() or wide > 20:
            return None
        on = np.flatnonzero(hump[a:b] > 0.25 * hump[a:b].max())    # it is hollow: go by its edges
        return float(0.5 * (ANG[a + on[0]] + ANG[a + on[-1]]))

    def _relock(self, t: float) -> None:
        """The needle keeps showing up where it is not expected: start over from those sightings,
        if they make a clean swing by themselves (an effect does not)."""
        old = self._pts, self.speed, self._phase, self.fit_err
        self._pts, self.speed, self._phase, self.fit_err = deque(self._stray, maxlen=240), None, None, 99.0
        self._fit(t)
        if self.sure:
            self._stray.clear()
        else:
            self._pts, self.speed, self._phase, self.fit_err = old

    def _fit(self, now: float) -> None:
        if len(self._pts) < 5:
            return
        p = np.array(self._pts)
        t, a = p[:, 0] - now, p[:, 1]
        if t[-1] - t[0] < 0.06:
            return
        known = self.speed is not None and self.fit_err < 6
        if known:
            speeds = self.speed * np.array([0.96, 0.98, 0.99, 1.0, 1.01, 1.02, 1.04])
        else:
            if t[-1] - t[0] < 0.2 or np.ptp(a) < 25 or len(t) < 7:
                return                              # too little of the swing to tell
            speeds = np.geomspace(90.0, 600.0, 80)
        S = 2 * self.SPAN
        w = speeds[:, None]
        # each sighting allows two places on the unfolded swing; vote for the common start
        u1, u2 = a - SWING_LO - w * t, S - (a - SWING_LO) - w * t
        best = None
        for r in (u1[:, -1:], u2[:, -1:], u1[:, len(t) // 2:len(t) // 2 + 1], u2[:, len(t) // 2:len(t) // 2 + 1]):
            e1 = np.mod(u1 - r + S / 2, S) - S / 2
            e2 = np.mod(u2 - r + S / 2, S) - S / 2
            e = np.where(np.abs(e1) < np.abs(e2), e1, e2)
            m = np.median(e, axis=1, keepdims=True)
            err = np.minimum(np.abs(e - m), 25.0).mean(axis=1)
            i = int(np.argmin(err))
            if best is None or err[i] < best[0]:
                best = (float(err[i]), float(speeds[i]), float(r[i, 0] + m[i, 0]))
        self.fit_err = best[0]
        if not known and best[0] < 6:
            self.speed = None
        if best[0] < 8:
            self.speed = best[1] if self.speed is None else 0.7 * self.speed + 0.3 * best[1]
            self._phase = (now, float(np.mod(best[2], S)))

    # ---- lit sections
    def _mask(self, grow: int = 0) -> np.ndarray:
        m = self._lit > 0.5 if self._lit is not None else np.zeros(ANG.size, bool)
        if grow:
            m = np.convolve(m, np.ones(2 * grow + 1), "same") > 0
        return m

    def zones(self) -> List[Tuple[float, float]]:
        m = np.concatenate([[False], self._mask(), [False]]).astype(np.int8)
        d = np.diff(m)
        out = []
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            if b - a >= 5:
                lo, hi = float(ANG[a]), float(ANG[b - 1])
                out.append((0.0 if lo < 8 else lo, 180.0 if hi > 172 else hi))
        return out

    def in_zone(self, t: float, margin: float = 0.0) -> Optional[int]:
        a = self.angle(t)
        if a is None:
            return None
        for i, (lo, hi) in enumerate(self.zones()):
            if (lo <= 0 or a >= lo + margin) and (hi >= 180 or a <= hi - margin):
                return i
        return None


class LullabyVision(ReelVision):
    """Drop-in for ReelVision that also keeps the metronome (self.metro)."""

    def __init__(self, require_dark: bool = True) -> None:
        self.metro = Metronome()
        self.clock = None                       # tests: time of the frame
        super().__init__(require_dark)

    def reset(self) -> None:
        super().reset()
        self.own = False
        self.progress: Optional[float] = None
        self.dial = False                       # the black ring is there right now
        self._top: Optional[int] = None         # track's top line, search region rows
        self._ref: Optional[np.ndarray] = None
        self._bw: Optional[float] = None
        self._fish: Optional[float] = None
        self._fish_v = 0.0
        self._gone = 0
        self.metro.reset()

    def lock_band(self, client_h: int):
        return None                             # the ring needs the whole region

    def analyze(self, img: np.ndarray, client_w: int, client_h: int,
                region_x: int, row_off: int = 0) -> VisionResult:
        import time
        t = self.clock if self.clock is not None else time.perf_counter()
        self._client_h, self._row_off = client_h, row_off
        self._region_y = int(client_h * SEARCH_Y0) + row_off
        s, cx = client_h / REF_H, client_w / 2.0 - region_x
        res = VisionResult(reason="no framed track")
        while True:
            top = self._find_top(img, s, cx)
            ring = self._ring(img, top, s, cx) if top is not None else None
            if ring is not None or self._top is None:
                break
            self._top = None                    # the reel slides in: not where it was, look everywhere
        if ring is None:
            self.dial = False
            self._gone += 1
            if self._gone > 25:
                self._top, self._fish = None, None
            return res
        self.dial = True
        self.metro.look(ring, t)
        r = self._read(img, top, s, cx)
        if r.present:
            self._gone, self.own, self._top = 0, True, top
        return r

    # ---------------------------------------------------------------- where the frame is
    def _find_top(self, img: np.ndarray, s: float, cx: float) -> Optional[int]:
        """White line, dark track, white line - on whichever side the bar is not."""
        h, w = img.shape[:2]
        th = int(round(TRACK_H * s))
        a, b = 0.29 * TRACK_W * s, 0.42 * TRACK_W * s
        lo, hi = int(0.10 * h), h - th - 4
        if self._top is not None:
            lo, hi = max(lo, self._top - int(16 * s) - 2), min(hi, self._top + int(16 * s) + 3)
        if hi <= lo:
            return None
        best = (0.0, None)
        for x0, x1 in ((cx - b, cx - a), (cx + a, cx + b)):
            x0, x1 = max(0, int(x0)), min(w, int(x1))
            if x1 - x0 < 20:
                continue
            p = np.median(img[lo:hi + th + 4, x0:x1:3].mean(axis=2), axis=1)
            n = hi - lo
            line = np.maximum(p[:-1], p[1:])
            i0, i1 = int(round(4 * s)) + 1, th - int(round(3 * s)) - 1
            cs = np.concatenate([[0.0], np.cumsum(p)])
            ys = np.arange(n)
            inner = (cs[ys + i1] - cs[ys + i0]) / (i1 - i0)
            bot = np.maximum(line[np.minimum(ys + th - 1, line.size - 1)],
                             line[np.minimum(ys + th, line.size - 1)])
            k = np.minimum(line[ys], bot) - inner
            i = int(np.argmax(k))
            if k[i] > best[0] and inner[i] < 135:
                best = (float(k[i]), lo + i)
        return best[1] if best[0] >= 55 else None

    def _ring(self, img: np.ndarray, top: int, s: float, cx: float) -> Optional[np.ndarray]:
        h, w = img.shape[:2]
        th = np.deg2rad(ANG)[:, None]
        rs = np.linspace(RING_IN * s, RING_OUT * s, 9)[None]
        y = np.round(top - np.sin(th) * rs).astype(int)
        x = np.round(cx - np.cos(th) * rs).astype(int)
        if y.min() < -2 or x.min() < 0 or x.max() >= w:
            return None
        ring = img[np.clip(y, 0, h - 1), x].mean(axis=2).mean(axis=1)
        part = ((ANG > 24) & (ANG < 74)) | ((ANG > 106) & (ANG < 156))
        dark = ring[part] < 40
        half = part & (ANG < 90)
        # one side may be under an effect (or lit as a whole)
        frac = max(float(dark.mean()), float((ring[half] < 40).mean()), float((ring[part & ~half] < 40).mean()))
        return ring if frac >= (0.35 if self.own else 0.6) else None

    # ---------------------------------------------------------------- bar, fish, progress
    def _read(self, img: np.ndarray, top: int, s: float, cx: float) -> VisionResult:
        res = VisionResult()
        h, w = img.shape[:2]
        half = 0.5 * TRACK_W * s
        x0, x1 = int(round(cx - half)), int(round(cx + half))
        if x0 < 1 or x1 > w - 2:
            res.reason = "cut off"
            return res
        n = x1 - x0 + 1

        def rows(a: float, b: float) -> np.ndarray:
            ya = int(np.clip(round(top + a * s), 0, h - 1))
            yb = int(np.clip(round(top + b * s), ya + 1, h))
            return img[ya:yb, x0:x1 + 1].astype(np.float32).mean(axis=0)
        inner = 0.5 * (rows(6, 14) + rows(31, 39))
        # ---- colour of the empty track, from the side the bar is not on
        e0, e1 = int(0.075 * n), int(0.12 * n)
        l, r = np.median(inner[e0:e1], axis=0), np.median(inner[n - e1:n - e0], axis=0)
        ref0 = TRACK_RGB if self._ref is None else self._ref
        ref = l if np.abs(l - ref0).max() <= np.abs(r - ref0).max() else r
        if np.abs(ref - ref0).max() < 40:
            self._ref = 0.8 * ref0 + 0.2 * ref
        off = np.abs(inner - ref).max(axis=1)
        m = off > 13
        m[:int(0.07 * n)] &= off[:int(0.07 * n)] > 95      # the ends of the track are decorated
        m[n - int(0.07 * n):] &= off[n - int(0.07 * n):] > 95
        # ---- the fish: a dark upright line that sticks out above and below the bar
        fx, conf = self._marker(rows(-20, -9), rows(51, 58), inner, n, s)
        # ---- the bar
        bar = self._bar(m, off, inner, fx, n, s)
        if bar is None:
            res.reason = "no bar"
            return res
        ba, bb = bar
        if fx is None:
            fx, conf = (self._fish if self._fish is not None else 0.5 * (ba + bb)), 0.3
        res.track_rows, res.track_cols = (top, top + int(round(TRACK_H * s))), (x0, x1)
        res.bar_px = (x0 + ba, x0 + bb)
        d = res.det
        d.active = d.fish_detected = d.bar_detected = True
        d.fish_x, d.fish_confidence = float(np.clip(fx / (n - 1), 0, 1)), conf
        d.bar_left, d.bar_right = ba / (n - 1), bb / (n - 1)
        d.bar_center, d.bar_width = 0.5 * (d.bar_left + d.bar_right), d.bar_right - d.bar_left
        res.present, res.reason = True, ""
        self.progress = self._progress(img, top, s, cx)
        return res

    def _marker(self, up: np.ndarray, low: np.ndarray, inner: np.ndarray, n: int, s: float):
        def dip(v: np.ndarray) -> np.ndarray:
            v = v.mean(axis=1)
            c = np.concatenate([[0.0], np.cumsum(np.pad(v, 40, mode="edge"))])
            i = np.arange(n) + 40
            hw = max(2, int(round(4 * s)))
            mid = (c[i + hw + 1] - c[i - hw]) / (2 * hw + 1)
            g0, g1 = int(round(9 * s)), int(round(16 * s))
            left = (c[i - g0 + 1] - c[i - g1]) / (g1 - g0 + 1)
            right = (c[i + g1 + 1] - c[i + g0]) / (g1 - g0 + 1)
            return np.clip(np.minimum(left, right) - mid, 0, 70)
        a, b = dip(up), dip(low)
        c = np.minimum(a, b) * 1.5 + 0.5 * (a + b)
        if self._fish is not None:
            c = c - np.minimum(60.0, np.abs(np.arange(n) - self._fish) * (100.0 / (0.25 * n)))
        i = int(np.argmax(c))
        if c[i] < 24:
            return None, 0.0
        w = slice(max(0, i - 4), min(n, i + 5))
        k = np.clip(c[w] - 0.5 * c[i], 0, None)
        x = float((np.arange(n)[w] * k).sum() / k.sum())
        self._fish = x
        return x, 0.95

    def _bar(self, m: np.ndarray, off: np.ndarray, inner: np.ndarray, fx, n: int, s: float):
        m = m.copy()
        gap = int(round(24 * s))
        if fx is not None:                       # the marker is part of neither
            a, b = max(0, int(fx - 11 * s)), min(n, int(fx + 12 * s))
            l, r = m[max(0, a - 6):a], m[b:b + 6]
            m[a:b] = (l.size == 0 or l.mean() > 0.5) and (r.size == 0 or r.mean() > 0.5)
        d = np.diff(np.concatenate([[0], m.astype(np.int8), [0]]))
        runs = [list(q) for q in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1)]
        out: List[List[int]] = []
        for q in runs:
            if out and q[0] - out[-1][1] <= max(3, gap // 4):
                out[-1][1] = q[1]
            else:
                out.append(q)
        if not out:
            return None
        # the emblem in the middle of the bar, with the marker on it, can cut the bar in two
        if len(out) > 1:
            big = sorted(sorted(out, key=lambda q: q[0] - q[1])[:2])
            lo, hi = big[0][0], big[1][1]
            hole, wide = big[1][0] - big[0][1], hi - lo + 1
            mid = 0.5 * (big[0][1] + big[1][0])
            if hole <= 80 * s and abs(mid - 0.5 * (lo + hi)) <= 45 * s and wide <= (
                    0.7 * n if self._bw is None else self._bw + 0.05 * n):
                out = [[lo, hi]]
        a, b = max(out, key=lambda q: q[1] - q[0])
        if a <= 0.075 * n:                       # at an end the bar covers the decoration
            a = min(a, self._end(off, a, -1))
            if self._bw is not None and b - a + 1 < self._bw:
                a = max(0, int(round(b + 1 - self._bw)))
        if b >= 0.925 * n:
            b = max(b, self._end(off, b, 1))
            if self._bw is not None and b - a + 1 < self._bw:
                b = min(n - 1, int(round(a - 1 + self._bw)))
        wd = b - a + 1
        if self._bw is not None and abs(wd - self._bw) > 0.035 * n:
            # something covers part of it, or lies next to it: slide the known width along
            k = int(round(self._bw))
            c = np.concatenate([[0], np.cumsum(m)])
            if k < n:
                ins = c[k:] - c[:-k]
                sc = 2 * ins - c[-1]
                good = np.flatnonzero(sc >= sc.max() - 1)
                i = int(good[good.size // 2])
                if ins[i] >= 0.6 * k:
                    self._odd = getattr(self, "_odd", 0) + 1
                    if self._odd > 45 and 0.15 * n < wd < 0.7 * n:
                        self._bw, self._odd = float(wd), 0
                        return int(a), int(b)
                    return i, i + k - 1
            return None
        if not 0.12 * n < wd < 0.99 * n:
            return None
        self._odd = 0
        self._bw = float(wd) if self._bw is None else 0.8 * self._bw + 0.2 * wd
        return int(a), int(b)

    @staticmethod
    def _end(off: np.ndarray, i: int, step: int) -> int:
        """Follow the bar over the decorated end as long as it stays clearly bright."""
        n = off.size
        j = i
        while 0 <= j + step < n and off[j + step] > 95:
            j += step
        return j

    def _progress(self, img: np.ndarray, top: int, s: float, cx: float) -> Optional[float]:
        y = int(round(top + 88 * s))
        half = 284.0 * s
        if y + 3 >= img.shape[0]:
            return None
        row = np.median(img[y - 2:y + 3, int(cx - half):int(cx + half)].astype(np.float32), axis=0)
        ref = np.median(row[-max(4, row.shape[0] // 40):], axis=0)
        if ref.mean() > 120:
            return 1.0
        full = np.abs(row - ref).max(axis=1) > 45
        far = np.flatnonzero(full & (np.cumsum(full) >= 0.9 * np.arange(1, full.size + 1)))
        return float((far[-1] + 1) / full.size) if far.size else 0.0


class BeatSteer:
    """Steers the bar with clicks that all land on the beat: the button goes down once in every lit
    section, and how long it stays down decides where the bar goes. Off the beat it only goes
    down when the fish would otherwise be out of the bar for longer than a miss costs."""
    CLICK_AHEAD = 0.055         # s the game is ahead of the picture when a click arrives
    BAR_LAG = 0.060             # s until a press or release shows in the bar's movement
    MARGIN = 4.0                # degrees inside a section
    TAP = 0.045                 # shortest press
    GAP = 0.040                 # shortest pause between two presses
    FREE = 1.0                  # s after the bite: clicks don't count for the metronome yet
    MISS = 0.22                 # cost of an off-beat click, in seconds of fish outside the bar
    SKIP = 0.05                 # cost of holding through a section instead of hitting it
    STEP = 0.02
    AHEAD = 1.1

    def __init__(self) -> None:
        self.up, self.down = 1.0, 0.95           # the bar's acceleration held / let go (track / s^2)
        self.reset()

    def reset(self) -> None:
        self.hits = self.misses = 0
        self.holding = False
        self._since = -1.0
        self._cmd: deque = deque([(-1e9, False)], maxlen=60)
        self._bar: deque = deque(maxlen=14)
        self._fish: deque = deque(maxlen=14)
        self._done_until = -1.0                 # end of the section already hit

    # ---------------------------------------------------------------- movement so far
    def _held(self, ts: np.ndarray) -> np.ndarray:
        """What the bar felt at these times."""
        c = np.array([q[0] for q in self._cmd])
        v = np.array([q[1] for q in self._cmd])
        return v[np.clip(np.searchsorted(c, ts - self.BAR_LAG, "right") - 1, 0, None)]

    @staticmethod
    def _line(t: np.ndarray, x: np.ndarray) -> Tuple[float, float]:
        """Value and slope at t = 0."""
        if t.size < 3 or t[-1] - t[0] < 0.02:
            return float(x[-1]), 0.0
        m, n = t.mean(), x.mean()
        k = float(((t - m) * (x - n)).sum() / ((t - m) ** 2).sum())
        return float(n - k * m), k

    def _still(self) -> bool:
        x = [q[1] for q in self._bar]
        return max(x) - min(x) < 0.003

    def _state(self, now: float) -> Tuple[float, float, float, float]:
        b = np.array(self._bar)
        t = b[:, 0] - now
        g = np.arange(-0.16, 1e-9, 0.005)
        a = np.where(self._held(now + g), self.up, -self.down)
        # position the bar would have had with these pushes, going back from "now"
        v = -np.cumsum(a[::-1])[::-1] * 0.005
        s = -np.cumsum(v[::-1])[::-1] * 0.005
        x, vel = self._line(t, b[:, 1] - np.interp(t, g, s))
        f = np.array(self._fish)
        _, fv = self._line(f[:, 0] - now, f[:, 1])
        return x, float(np.clip(vel, -2, 2)), float(f[-1, 1]), float(np.clip(fv, -1.2, 1.2))

    # ---------------------------------------------------------------- the beat
    def _beats(self, metro: Metronome, now: float) -> List[Tuple[float, float]]:
        """When a click counts as a hit: (from, to), seconds from now."""
        g = np.arange(0.0, self.AHEAD + 0.2, 0.006)
        a = metro._fold(metro._phase[1] + metro.speed * (now + g + self.CLICK_AHEAD - metro._phase[0]))
        ok = np.zeros(g.size, bool)
        for lo, hi in metro.zones():
            m = min(self.MARGIN, 0.25 * (hi - lo))
            ok |= ((a >= lo + m) | (lo <= 0)) & ((a <= hi - m) | (hi >= 180))
        d = np.diff(np.concatenate([[0], ok.astype(np.int8), [0]]))
        return [(float(g[p]), float(g[q - 1])) for p, q in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1))]

    def _cost(self, st, now: float, half: float, plans: List[List[Tuple[float, float]]]) -> np.ndarray:
        """plans: per plan the times (from, to) the button is down, seconds from now."""
        x, v, f, fv = st
        n = int(self.AHEAD / self.STEP)
        g = np.arange(n) * self.STEP
        past = self._held(now + g)
        H = np.zeros((len(plans), n), bool)
        tc = g - self.BAR_LAG
        P = np.array(plans, np.float64)                      # plans x presses x 2
        for j in range(P.shape[1]):
            H |= (tc[None] >= P[:, j, :1]) & (tc[None] < P[:, j, 1:])
        H = np.where(tc[None] < 0, past[None], H)
        X = np.full(len(plans), x)
        V = np.full(len(plans), v)
        F = np.clip(f + fv * 0.35 * (1 - np.exp(-g / 0.35)), 0.0, 1.0)
        lo, hi = min(0.5, half), max(0.5, 1 - half)
        cost = np.zeros(len(plans))
        for i in range(n):
            V = V + np.where(H[:, i], self.up, -self.down) * self.STEP
            X = X + V * self.STEP
            V = np.where((X < lo) & (V < 0) | (X > hi) & (V > 0), -0.45 * V, V)
            X = np.clip(X, lo, hi)
            best = min(max(F[i], lo), hi)
            e = np.abs(F[i] - X) / half
            cost += self.STEP * (np.where(e > 0.90, 1.0 + (e - 0.90), 0.0)
                                 + 0.25 * ((X - best) / half) ** 2)
        return cost

    def _then(self, beats, after: float) -> List[List[Tuple[float, float]]]:
        """The ways to use the next two sections after a moment (and an average press from then on)."""
        nx = [b for b in beats if b[1] > after + self.GAP][:5]
        s = [max(b[0], after + self.GAP) for b in nx]
        none = (9.0, 9.0)
        if not s:
            return [[none] * 4]
        s += [9.0] * (5 - len(s))
        rest = [(s[i], s[i] + 0.5 * min(0.4, s[i + 1] - s[i])) for i in (2, 3)]
        end0 = min(s[1] - self.GAP, s[0] + 0.5)
        out = []
        for p in (0.0, 0.25, 0.5, 0.75, 1.0):
            a = (s[0], max(s[0] + self.TAP, s[0] + p * (end0 - s[0])))
            end1 = min(s[2] - self.GAP, s[1] + 0.5)
            for q in (0.0, 0.33, 0.66, 1.0):
                out.append([a, (s[1], max(s[1] + self.TAP, s[1] + q * (end1 - s[1])))] + rest)
        return out

    # ---------------------------------------------------------------- every frame
    def update(self, det, metro: Metronome, now: float, reel_t: float) -> bool:
        if det is not None and det.bar_center is not None and det.fish_x is not None:
            self._bar.append((now, det.bar_center))
            if det.fish_confidence >= 0.5 or not self._fish:
                self._fish.append((now, det.fish_x))
            self._half = 0.5 * max(0.05, det.bar_width or 0.3)
        for q in (self._bar, self._fish):
            while len(q) > 1 and now - q[0][0] > 0.13:
                q.popleft()
        if not self._bar or now - self._bar[-1][0] > 0.25:
            return self._go(False, now)
        if det is None and not self.holding:
            return False                            # nothing to see: no new clicks
        st = self._state(now)
        known = metro.sure and bool(metro.zones())
        # no needle yet: any moment is as good as another
        beats = self._beats(metro, now) if known else [(0.12 * i, 0.12 * i + 0.1) for i in range(12)]
        if reel_t < 1.2 and self._still():
            return self._go(False, now)             # the bar is stuck for the first second
        free = reel_t < self.FREE
        in_beat = known and bool(beats) and beats[0][0] <= 0.0
        if not self.holding:
            if now - self._since < self.GAP:
                return False
            if in_beat and now >= self._done_until:
                self._done_until = now + beats[0][1] + 0.05
                self.hits += 0 if free else 1
                return self._go(True, now)
            # off the beat: only when it is worth the penalty
            wait = [[(9.0, 9.0)] + p for p in self._then(beats, -self.GAP)]
            press = [[(0.0, r)] + p for r in (0.06, 0.12, 0.2, 0.3, 0.45) for p in self._then(beats, r)]
            c = self._cost(st, now, self._half, wait + press)
            price = 0.01 if free else self.MISS if known else 0.02
            if c[len(wait):].min() + price < c[:len(wait)].min():
                self.misses += 0 if free or not known else 1
                return self._go(True, now)
            return False
        if now - self._since < self.TAP:
            return True
        nxt = [b for b in beats if b[0] > 0.0]
        opts = [0.0, 0.02, 0.05, 0.09, 0.14, 0.2, 0.28, 0.38, 0.5, 0.7]
        plans, extra = [], []
        for r in opts:
            for p in self._then(beats if r else [b for b in beats if b[0] > 0.0], r):
                plans.append([(0.0, r)] + p)
                # still down when a section begins: that one is not hit
                extra.append(self.SKIP if nxt and r + self.GAP > nxt[0][1] else 0.0)
        c = self._cost(st, now, self._half, plans) + np.array(extra)
        return self._go(plans[int(np.argmin(c))][0][1] > 0.0, now)

    def _go(self, on: bool, now: float) -> bool:
        if on != self.holding:
            self.holding, self._since = on, now
            self._cmd.append((now, on))
        return on
