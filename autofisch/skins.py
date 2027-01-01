"""
Reels a rod draws itself: Fallen Divinity's angel and devil, Black Fairy, Apollo's Sunshot, Requiem  (FischMacro / elderclock).

The normal reader wants a track darker than the scene and a flat bar, which none of these have. The
places are the usual ones though (same track width, same height on screen), so each reader only has
to know its own bar and marker:
  * angel  - white bar with a gold outline on a white track; the marker is a thin grey line,
  * devil  - grey bar with a thick black outline on a purple track; the marker is a slim dark post,
  * fairy  - dark box with a thin light outline on a guitar neck; the marker is a steel blade,
  * apollo - box with an orange and a yellow arrow, darker than the track or lighter (fish in it);
             the marker is a see-through post with a thin outline. The charge meter above is left alone,
  * requiem - green glass bar with two black arrows; the marker is the same kind of post.
Whatever isn't one of them (the plain reel these rods had before) goes to the normal reader.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from .vision import Pill, ReelVision, VisionResult, SEARCH_Y0

DIVINITY_MODE = "rod:fallen_divinity"
FAIRY_MODE = "rod:black_fairy"
APOLLO_MODE = "rod:apollo"
REQUIEM_MODE = "rod:requiem"
DRED_MODE = "rod:dred"
NEVERMOOR_MODE = "rod:nevermoor"
TRYHARD_MODE = "rod:tryhard"
MIGU_MODE = "rod:migurod"
TRACK_HALF = 0.202              # half the track / client width
CY_MIN, CY_MAX = 0.77, 0.92     # middle of the track / client height


def _runs(mask: np.ndarray, gap: int = 0) -> List[Tuple[int, int]]:
    """[first, last] of every run of True, runs closer than `gap` joined."""
    x = np.flatnonzero(mask)
    if x.size == 0:
        return []
    cut = np.flatnonzero(np.diff(x) > gap + 1)
    return list(zip(x[np.r_[0, cut + 1]].tolist(), x[np.r_[cut, x.size - 1]].tolist()))


class _Skin:
    """One look. read() gets the columns of the track (and a bit more) and says where things are."""
    name = ""
    half = TRACK_HALF       # half the track / client width
    score = 0.0             # how clear the last bar was
    least = 0.05            # the shortest bar / track
    flat = 9.0              # how even the filled part of its progress bar is
    empty = 95.0            # the empty part is darker than this
    below = (18, 108)       # it is somewhere here, px at 1080p under the bar

    def rows(self, I: np.ndarray, s: float) -> List[Tuple[int, int]]:
        """Rows (first, last) the bar may fill, best first."""
        raise NotImplementedError

    def bar(self, I, y0: int, y1: int, s: float, width: Optional[float]) -> Optional[Tuple[int, int]]:
        raise NotImplementedError

    def fish(self, I, y0: int, y1: int, s: float, bar: Tuple[int, int], last: Optional[float]) -> Optional[float]:
        raise NotImplementedError

    def sure(self, I, y0: int, y1: int, s: float, bar: Tuple[int, int]) -> bool:
        """First sight only: bar and track look the way they should, so this is no scenery."""
        return True

    @staticmethod
    def light(part: np.ndarray) -> np.ndarray:
        """How much the progress bar shows up in it."""
        return part.mean(axis=2)

    @staticmethod
    def parts(I, y0, y1, s, bar, reach=0.17):
        """Middle rows of the bar and of the bare track next to it (not its decorated ends)."""
        t, n = max(3, int(10 * s)), I.shape[1]
        band, p = I[y0 + t:y1 - t + 1], int(12 * s)
        lo, hi = int(n * reach), int(n * (1 - reach))
        out = np.concatenate([band[:, lo:max(lo, bar[0] - p)], band[:, min(hi, bar[1] + p):hi]], axis=1)
        return band[:, bar[0] + p:max(bar[0] + p + 1, bar[1] - p)], out


class Angel(_Skin):
    name = "angel"

    @staticmethod
    def _gold(I):
        r, g, b = I[..., 0], I[..., 1], I[..., 2]
        return (r > 185) & (g > 135) & (r - b > 55) & (g - b > 25)

    def rows(self, I, s):
        n = self._gold(I).sum(axis=1).astype(float)
        d0, d1 = int(26 * s), int(48 * s)
        out = []
        for y in range(0, len(n) - d0):
            if n[y] < 90 * s:
                continue
            part = n[y + d0:y + d1 + 1]
            if part.size and part.max() >= 90 * s:
                out.append((min(n[y], part.max()), y, y + d0 + int(part.argmax())))
        out.sort(reverse=True)
        return [(a, b) for _, a, b in out[:1]]

    def bar(self, I, y0, y1, s, width):
        g = self._gold(I[max(0, y0 - 3):y1 + 4])
        k = max(3, int(round(7 * s)))
        both = g[:k].any(axis=0) & g[-k:].any(axis=0)
        runs = [r for r in _runs(both, int(16 * s)) if r[1] - r[0] >= 60 * s]
        if not runs:
            return None
        a, b = max(runs, key=lambda r: r[1] - r[0])
        # the round ends: gold in the middle rows, a little outside the straight lines
        m = g.shape[0] // 2
        mid = g[m - max(1, int(4 * s)):m + max(2, int(5 * s))].mean(axis=0) > 0.5
        lo, hi, c = max(0, a - int(24 * s)), min(len(mid), b + int(24 * s) + 1), (a + b) // 2
        caps = [r for r in _runs(mid[lo:hi], 1) if r[1] - r[0] >= 2]
        left = [lo + r[1] for r in caps if lo + r[1] < c - 20 * s]       # inner side of each cap
        right = [lo + r[0] for r in caps if lo + r[0] > c + 20 * s]
        edge = int(round(9 * s))
        a2 = max(0, left[-1] - edge) if left else max(0, a - int(12 * s))
        b2 = min(len(mid) - 1, right[0] + edge) if right else min(len(mid) - 1, b + int(12 * s))
        if width and abs((b2 - a2) - width) > 6 * s:
            # the gold swirls at both ends of the track run into the bar: trust the inner end
            c = I.shape[1] / 2
            a2, b2 = (a2, int(a2 + width)) if (a2 + b2) / 2 > c else (int(b2 - width), b2)
        return a2, b2

    def sure(self, I, y0, y1, s, bar):
        for part in self.parts(I, y0, y1, s, bar):          # white, inside and outside
            if part.shape[1] > 20 * s and ((part.min(axis=2) > 185)).mean() < 0.8:
                return False
        return True

    def fish(self, I, y0, y1, s, bar, last):
        p = max(3, int(9 * s))
        band = I[y0 + p:y1 - p + 1]
        lum = np.median(band.mean(axis=2), axis=0)
        gold = self._gold(band).mean(axis=0) > 0.2
        k = max(3, int(10 * s))
        pad = np.pad(lum, k, mode="edge")
        n = lum.size
        base = np.minimum(np.max(np.lib.stride_tricks.sliding_window_view(pad, k), axis=1)[:n],
                          np.max(np.lib.stride_tricks.sliding_window_view(pad, k), axis=1)[-n:])
        dip = base - lum
        below = I[y1 + max(2, int(3 * s)):y1 + max(6, int(18 * s))].astype(np.int16)
        if below.shape[0] >= 3:                       # the line goes on under the track
            c = below.mean(axis=(0, 2))
            step = max(3, int(8 * s))
            side = np.minimum(np.roll(c, step), np.roll(c, -step))
            dip = dip + 0.35 * np.clip(side - c, 0, 40)
        dip[gold] = 0
        x = int(np.argmax(dip))
        if dip[x] < 24:
            return None
        near = np.flatnonzero(dip[max(0, x - k):x + k + 1] > 0.5 * dip[x]) + max(0, x - k)
        return float(near.mean())


class Devil(_Skin):
    name = "devil"

    @staticmethod
    def _grey(I):
        hi, lo = I.max(axis=2), I.min(axis=2)
        return (hi - lo <= 14) & (hi > 62) & (hi < 175)

    def rows(self, I, s):
        g, dark = self._grey(I), I.max(axis=2) < 34
        n = g.sum(axis=1)
        out = []
        for a, b in _runs(n >= 80 * s, 1):
            if not 12 * s <= b - a + 1:
                continue
            for y in range(a, max(a + 1, b - int(30 * s))):
                y2 = min(b, y + int(36 * s))
                top, bot = dark[max(0, y - int(7 * s)):y + 2].any(axis=0), dark[y2 - 1:y2 + int(8 * s)].any(axis=0)
                cols = g[y:y2 + 1].mean(axis=0) > 0.6
                out.append((int((top & bot & cols).sum()), y, y2))
        out.sort(reverse=True)
        return [(a, b) for sc, a, b in out[:1] if sc >= 60 * s]

    def bar(self, I, y0, y1, s, width):
        t = max(2, int(5 * s))
        g = self._grey(I[y0 + t:y1 - t + 1]).mean(axis=0) > 0.55
        dark = I.max(axis=2) < 40
        up = dark[max(0, y0 - int(7 * s)):y0 + int(4 * s)].any(axis=0)
        dn = dark[y1 - int(4 * s):y1 + int(8 * s)].any(axis=0)
        runs = [r for r in _runs(g & up & dn, int(22 * s)) if r[1] - r[0] >= 50 * s]
        if not runs:
            return None
        a, b = max(runs, key=lambda r: r[1] - r[0])
        o = int(round(7 * s))                               # the outline belongs to the bar
        a, b = max(0, a - o), min(I.shape[1] - 1, b + o)
        if width and abs((b - a) - width) > 8 * s and b - a < width:
            w = I.shape[1]                                  # one end hidden: slide the known width along
            solid = dark[y0:y1 + 1].mean(axis=0) > 0.7
            left = solid[max(0, a - 4):a + o + 2].any()
            a, b = (a, int(min(w - 1, a + width))) if left else (int(max(0, b - width)), b)
        return a, b

    def fish(self, I, y0, y1, s, bar, last):
        # a bright core with a dark edge on both sides, from above the track to below it
        a, b = max(0, y0 - int(10 * s)), min(I.shape[0], y1 + int(6 * s))
        L = I[a:b].astype(np.float32).mean(axis=2)
        score = np.zeros(L.shape[1], np.float32)
        for k in sorted({max(2, int(round(3 * s))), max(3, int(round(6 * s)))}):
            up = np.minimum(L - np.roll(L, k, axis=1), L - np.roll(L, -k, axis=1))
            up[:, :k] = up[:, -k:] = 0
            score += (up > 8).mean(axis=0)
        score = np.maximum(score, np.maximum(np.roll(score, 1), np.roll(score, -1)))
        if last is not None:
            score = score - 0.15 * np.minimum(1.0, np.abs(np.arange(score.size) - last) / (90 * s))
        best = float(score.max())
        if best < 0.62:
            return None
        near = np.flatnonzero(score >= best - 0.08)
        near = near[np.abs(near - near[0]) <= 6 * s]
        return float(near.mean())


class Fairy(_Skin):
    name = "fairy"

    @staticmethod
    def _line(L, s):
        """Thin lines lighter than both sides: (upright ones, level ones)."""
        k = max(2, int(round(4 * s)))
        up = np.minimum(L - np.roll(L, k, axis=1), L - np.roll(L, -k, axis=1))
        lv = np.minimum(L - np.roll(L, k, axis=0), L - np.roll(L, -k, axis=0))
        up[:, :k] = up[:, -k:] = 0
        lv[:k] = lv[-k:] = 0
        return up, lv

    def rows(self, I, s):
        L = I.astype(np.float32).mean(axis=2)
        _, lv = self._line(L, s)
        n = (lv > 7).sum(axis=1).astype(float)
        dark = (L < 90).mean(axis=1)
        d0, d1 = int(34 * s), int(46 * s) + 1
        out = []
        for y in range(2, len(n) - d0):
            for d in range(d0, d1):
                if y + d < len(n) and min(n[y], n[y + d]) >= 90 * s and dark[y:y + d].mean() > 0.6:
                    out.append((min(n[y], n[y + d]), y, y + d))
        out.sort(reverse=True)
        best = []                                           # a plank's edge gives a dozen that are nearly the same
        for _, a, b in out:
            if all(abs(a - p) + abs(b - q) > 2 for p, q in best):
                best.append((a, b))
                if len(best) == 12:
                    break
        return best

    def bar(self, I, y0, y1, s, width):
        blade = self.fish(I, y0, y1, s, (0, 0), None) if width is None else None
        m = max(2, int(round(4 * s))) + 3                   # the lines need rows around them
        r0 = max(0, y0 - m)
        up, lv = self._line(I[r0:y1 + m + 1].astype(np.float32).mean(axis=2), s)
        y0, y1 = y0 - r0, y1 - r0
        t = max(3, int(5 * s))
        post = (up[y0 + t:y1 - t + 1] > 7).mean(axis=0)
        post = np.maximum(post, np.maximum(np.roll(post, 1), np.roll(post, -1)))
        top = (lv[max(0, y0 - 2):y0 + 3] > 5).any(axis=0).astype(float)
        bot = (lv[y1 - 2:y1 + 3] > 5).any(axis=0).astype(float)
        cs = np.r_[0.0, np.cumsum(0.5 * (top + bot))]
        xs = [int(round((a + b) / 2)) for a, b in _runs(post >= 0.55, 2)]
        if blade is not None:                               # its edges look like sides of the box
            xs = [x for x in xs if abs(x - blade) > 14 * s]
        best = None
        for i, a in enumerate(xs):
            for b in xs[i + 1:]:
                w = b - a
                if not 60 * s <= w <= 720 * s or (width and abs(w - width) > 6 * s):
                    continue
                fill = (cs[b + 1] - cs[a]) / (w + 1)
                # the blade looks like a side of the box too: the widest box with a whole outline
                sc = 1.5 * fill + 0.5 * min(post[a], post[b]) + 0.4 * w / (720 * s)
                if fill >= 0.55 and (best is None or sc > best[0]):
                    best = (sc, a, b)
        if best is None and width:                          # one side hidden (blade, leaves)
            for a in xs:
                for l, r in ((a, int(a + width)), (int(a - width), a)):
                    if l < -4 or r > I.shape[1] + 3:
                        continue
                    l2, r2 = max(0, l), min(I.shape[1] - 1, r)
                    fill = (cs[r2 + 1] - cs[l2]) / (r2 - l2 + 1)
                    if fill >= 0.6 and (best is None or fill > best[0]):
                        best = (fill, l2, r2)
        self.score = best[0] if best else 0.0
        return None if best is None else (best[1], best[2])

    def sure(self, I, y0, y1, s, bar):
        inner, outer = self.parts(I, y0, y1, s, bar)        # dark box, darker neck around it
        k = lambda q: float(np.median(q.mean(axis=2)))
        if not 25 < k(inner) < 80 or np.percentile(inner.mean(axis=2), 80) > 100:
            return False
        return outer.shape[1] <= 20 * s or (k(outer) < 60 and np.percentile(outer.mean(axis=2), 85) < 105)

    def fish(self, I, y0, y1, s, bar, last):
        a, b = y0 - int(26 * s), y1 + int(22 * s)
        if a < 0 or b > I.shape[0]:
            a, b = max(0, a), min(I.shape[0], b)
        band = I[a:b].astype(np.float32)
        L, sat = band.mean(axis=2), band.max(axis=2) - band.min(axis=2)
        steel = ((L > 58) & (sat < 45)).astype(np.float32)
        lo, hi = y0 - a, y1 - a
        inside = steel[lo + 2:hi - 1].mean(axis=0)              # solid steel across the dark neck
        k = max(3, int(9 * s))
        w = np.convolve(inside, np.ones(k) / k, mode="same")
        step = max(5, int(15 * s))
        side = np.minimum(np.roll(w, step), np.roll(w, -step))
        score = w - 0.7 * side
        if last is not None:
            score = score - 0.12 * np.minimum(1.0, np.abs(np.arange(score.size) - last) / (90 * s))
        x = int(np.argmax(score))
        if w[x] < 0.55:
            return None
        near = np.arange(max(0, x - k), min(score.size, x + k + 1))
        v = np.clip(inside[near] - 0.5, 0, None)
        return float((near * v).sum() / max(1e-6, v.sum()))


class Apollo(_Skin):
    """Its bar changes its colour with every charge and with the fish. What stays: its thin bright outline, and
    the arrows 36 px (at 1080p) from its ends. Only one of them shows while the fish is in the bar, and the
    marker can be on that one."""
    name = "apollo"
    flat = 20.0
    END = 36.0

    def __init__(self) -> None:
        self._shape = {}
        self._last: Optional[Tuple[float, float]] = None
        self._tips = (False, False)                         # which arrows were there

    def _solid(self, I, c: float, s: float) -> np.ndarray:
        """Columns where the bar is: it reaches 3 px further up and down than the track, up to its bright line."""
        R = I[..., 0].astype(np.float32)
        H = R.shape[0]

        def row(d):
            y = min(max(c + d * s, 0.0), H - 1.001)
            k = int(y)
            return R[k] * (k + 1 - y) + R[k + 1] * (y - k)
        ok = []
        for sg in (-1, 1):
            ref, inn = row(sg * 14.5), row(sg * 18.0)
            line = np.maximum(np.maximum(row(sg * 19.5), row(sg * 20.3)), row(sg * 21.0))
            ok.append((line - ref > 22) & (inn - ref < 0.5 * (line - ref)))
        return ok[0] & ok[1]

    def _span(self, I, c: float, s: float) -> Optional[Tuple[int, int, float]]:
        """(first, last column, how complete) of the bar without looking at its arrows."""
        best = None
        for q in (0.0, -0.5, 0.5, -1.0, 1.0, -1.5, 1.5):
            m = self._solid(I, c + q, s)
            for a, b in _runs(m, int(20 * s)):              # the marker cuts it in two
                n = float(m[a:b + 1].mean())
                if b - a > 70 * s and n > 0.75 and (best is None or n * (b - a) > 1.02 * best[2] * (best[1] - best[0])):
                    best = (a, b, n)
        return best

    def _arrow(self, s: float) -> np.ndarray:
        """The left arrow, as soft edged as it is on screen."""
        k = round(s, 4)
        if k not in self._shape:
            h, w = 2 * int(round(16 * s)) + 1, 2 * int(round(17 * s)) + 1
            q = 4
            y, x = np.mgrid[0:h * q, 0:w * q]
            y, x = ((y + 0.5) / q - h / 2) / s, ((x + 0.5) / q - w / 2) / s
            head = (np.abs(np.abs(y) - (x + 14)) < 3.1) & (x > -15) & (np.abs(y) < 14)
            shaft = (np.abs(y) < 2.2) & (x > -13) & (x < 14)
            t = (head | shaft).astype(np.float32).reshape(h, q, w, q).mean(axis=(1, 3))
            t -= t.mean()
            self._shape[k] = t / np.sqrt((t * t).sum())
        return self._shape[k]

    def _plane(self, I, s) -> np.ndarray:
        return I[..., 0].astype(np.float32)                 # both arrows are bright in red

    def _match(self, I, s) -> Tuple[np.ndarray, np.ndarray]:
        """How much each place looks like the left / the right arrow (0..1)."""
        t = self._arrow(s)
        h, w = t.shape
        R = self._plane(I, s)
        H, W = R.shape
        out = np.zeros((2, H, W), np.float32)
        if H < h or W < w:
            return out[0], out[1]
        c = np.zeros((H + 1, W + 1))
        c2 = np.zeros((H + 1, W + 1))
        c[1:, 1:] = R.astype(np.float64).cumsum(0).cumsum(1)
        c2[1:, 1:] = (R.astype(np.float64) ** 2).cumsum(0).cumsum(1)
        box = lambda q: q[h:, w:] - q[:-h, w:] - q[h:, :-w] + q[:-h, :-w]
        dev = np.sqrt(np.maximum(box(c2) - box(c) ** 2 / (h * w), 1.0))
        dev = np.maximum(dev, 9.0 * np.sqrt(h * w))             # too faint to be one
        shape = (H + h, W + w)
        F = np.fft.rfft2(R, shape)
        for i, k in enumerate((t, t[:, ::-1])):
            m = np.fft.irfft2(F * np.conj(np.fft.rfft2(k, shape)), shape)[:H - h + 1, :W - w + 1]
            out[i, h // 2:h // 2 + m.shape[0], w // 2:w // 2 + m.shape[1]] = m / dev
        return out[0], out[1]

    @staticmethod
    def _colour(I, y: int, x: int, s: float) -> Tuple[float, float]:
        """(green / red, blue / red) of the brightest spots of an arrow."""
        k = max(3, int(12 * s))
        p = I[max(0, y - k):y + k + 1, max(0, x - k):x + k + 1].reshape(-1, 3).astype(float)
        p = p[np.argsort(p[:, 0])[-max(4, len(p) // 20):]].mean(axis=0)
        return p[1] / max(1.0, p[0]), p[2] / max(1.0, p[0])

    def rows(self, I, s):
        L, R = self._match(I, s)
        h, out = int(round(20 * s)), []
        for y in np.argsort(np.maximum(L.max(axis=1), R.max(axis=1)))[::-1][:8]:
            if max(L[y].max(), R[y].max()) < 0.6:
                break
            if all(abs(int(y) - h - a) > 1 for a, _ in out):
                out.append((int(y) - h, int(y) + h))
        return out[:4]

    def bar(self, I, y0, y1, s, width):
        c, m = (y0 + y1) // 2, int(round(16 * s)) + 2
        a0 = max(0, c - m)
        L, R = (q[max(0, c - a0 - 2):c - a0 + 3].max(axis=0) for q in self._match(I[a0:c + m + 1], s))
        e, n = self.END * s, I.shape[1]
        a, b = int(L.argmax()), int(R.argmax())
        la, rb = float(L[a]), float(R[b])
        fits = lambda w: not width or abs(w - width) < 8 * s
        span, hit = self._span(I, (y0 + y1) / 2, s), None
        if span is not None:                                # is there an arrow where it should be?
            l, r, full = span
            k = int(4 * s) + 1
            near = lambda q, x: float(q[max(0, int(x) - k):max(1, int(x) + k + 1)].max())
            tl, tr = near(L, l + e), near(R, r - e)
            if max(tl, tr) > 0.55:
                hit = (l, r)
                if not fits(r - l) and max(tl, tr) > 0.55:  # the marker hides one end: trust the arrow's
                    hit = (l, l + width) if tl >= tr else (r - width, r)
                self.score, self._tips = max(tl, tr) + full, (tl > 0.55, tr > 0.55)
        if hit is None and la > 0.55 and rb > 0.55 and b - a > 20 * s and fits(b - a + 2 * e):
            hit, self.score, self._tips = (a - e, b + e), la + rb, (True, True)
        if hit is None and width and span is not None and abs(span[1] - span[0] - width) < 24 * s:
            l, r, full = span                               # no arrow at all, but it is as wide as the bar
            if not fits(r - l) and self._last is not None:  # one end is hidden: the one that seems to have jumped
                l, r = (l, l + width) if abs(l - self._last[0]) <= abs(r - self._last[1]) else (r - width, r)
            hit, self.score, self._tips = (l, r), full, (False, False)
        if hit is None and width and max(la, rb) > 0.6:
            l = a - e if la >= rb else b + e - width
            hit, self.score, self._tips = (l, l + width), max(la, rb), (la >= rb, la < rb)
        if hit is None:
            return None
        self._last = hit
        return max(0, int(round(hit[0]))), min(n - 1, int(round(hit[1])))

    def sure(self, I, y0, y1, s, bar):
        c, e = (y0 + y1) // 2, int(self.END * s)
        if not any(self._tips) or self.score < 1.2:
            return False
        good = True                                         # orange on the left, yellow on the right
        if self._tips[0]:
            g, b = self._colour(I, c, bar[0] + e, s)
            good &= 0.45 < g < 0.78 and b < 0.6
        if self._tips[1]:
            g, b = self._colour(I, c, bar[1] - e, s)
            good &= 0.76 < g < 1.0 and b < 0.72
        return good

    def fish(self, I, y0, y1, s, bar, last):
        c = (y0 + y1) / 2
        rows = lambda a, b: I[max(0, int(round(c + a * s))):max(0, int(round(c + b * s)))].astype(np.float32).mean(axis=2)
        d = 5.0 * s

        def post(L):                                        # darker than both its thin outlines
            if L.shape[0] < 1:
                return np.zeros(I.shape[1], np.float32)
            k = max(1, int(round(2 * s)))
            pad = np.pad(L, ((0, 0), (k, k)), mode="edge")
            mid = np.mean([pad[:, i:i + L.shape[1]] for i in range(2 * k + 1)], axis=0)
            side = np.minimum(*(np.max([np.roll(L, sg * int(q), axis=1) for q in {np.floor(d), np.ceil(d)}], axis=0)
                                for sg in (1, -1)))
            return (np.clip(side - mid - 4, 0, 16) / 16).mean(axis=0)
        up, on, dn, off = post(rows(-31, -22)), post(rows(-16, 17)), post(rows(23, 28)), post(rows(32, 40))
        # it goes from above the track to below it and ends there (a gap in the planks goes on)
        score = 0.35 * up + 0.4 * on + 0.25 * dn - 0.15 * off
        if last is not None:
            score = score - 0.12 * np.minimum(1.0, np.abs(np.arange(score.size) - last) / (90 * s))
        w = int(6 * s)
        score[:w] = score[-w:] = 0
        x = int(score.argmax())
        if score[x] < 0.36 or on[x] < 0.3:
            return None
        near = np.arange(max(0, x - w // 2), min(score.size, x + w // 2 + 1))
        v = np.clip(score[near] - 0.5 * score[x], 0, None)
        return float((near * v).sum() / max(1e-6, v.sum()))


class Requiem(Apollo):
    name = "requiem"
    END = 37.5

    def _plane(self, I, s):
        """Black arrows on a bar that gets lighter from top to bottom: how much darker than their row."""
        G = I[..., 1].astype(np.float32)
        k = max(3, int(24 * s))
        c = np.cumsum(np.pad(G, ((0, 0), (k + 1, k)), mode="edge"), axis=1)
        return (c[:, 2 * k + 1:] - c[:, :-2 * k - 1]) / (2 * k + 1) - G

    def _solid(self, I, c, s):
        """Its green glass."""
        a = max(0, int(round(c + 5 * s)))
        G = I[a:max(a + 1, int(round(c + 15 * s)))].astype(np.float32).mean(axis=0)
        return (G[:, 1] - G[:, 0] > 35) & (G[:, 1] > 95)

    def sure(self, I, y0, y1, s, bar):
        c, p = (y0 + y1) // 2, int(56 * s)
        a, b = bar[0] + p, bar[1] - p
        if not any(self._tips) or self.score < 1.3 or b - a < 10 * s:
            return False
        glass = lambda u, v: float(np.median(I[c + int(u * s):c + int(v * s), a:b].max(axis=2)))
        top, low = glass(-14, -7), glass(8, 15)
        _, bare = self.parts(I, y0, y1, s, bar, 0.02)       # lighter below, on a dark track
        return low > 115 and low > 1.2 * top and (bare.shape[1] <= 20 * s or float(np.median(bare.max(axis=2))) < 0.75 * low)


def _dred() -> _Skin:
    from .dred import Dred
    return Dred()


def _nevermoor() -> _Skin:
    from .nevermoor import Nevermoor
    return Nevermoor()


def _tryhard() -> _Skin:
    from .tryhard import Tryhard
    return Tryhard()


def _migu() -> _Skin:
    from .migu import Migu
    return Migu()


SKINS = {DIVINITY_MODE: (Angel, Devil), FAIRY_MODE: (Fairy,), APOLLO_MODE: (Apollo,), REQUIEM_MODE: (Requiem,),
         DRED_MODE: (_dred,), NEVERMOOR_MODE: (_nevermoor,), TRYHARD_MODE: (_tryhard,), MIGU_MODE: (_migu,)}


class SkinVision(ReelVision):
    """Drop-in for ReelVision: the rod's own reel first, the plain one if it isn't there."""
    COAST = 8                       # frames the marker or the bar may be hidden

    def __init__(self, mode: str) -> None:
        self.skins = self._kinds(mode)
        super().__init__()

    def _kinds(self, mode: str) -> List[_Skin]:
        return [c() for c in SKINS[mode]]

    def reset(self) -> None:
        super().reset()
        self.own = False
        self._skin: Optional[_Skin] = None
        self._rows: Optional[Tuple[int, int]] = None          # rows of the bar, search region
        self.widths: List[float] = []
        self._fish: Optional[float] = None
        self._bar: Optional[Tuple[int, int]] = None
        self._blind = 0
        self.progress: Optional[float] = None
        self._prog_miss = 0
        self._prog_dy: Optional[int] = None                   # progress bar: rows below the bar

    def lock_band(self, client_h: int) -> Optional[Tuple[int, int]]:
        if not self.own or self._rows is None:
            return super().lock_band(client_h)
        s = client_h / 1080.0
        return max(0, self._rows[0] - int(40 * s)), self._rows[1] + int(112 * s)

    def _read_progress(self, img, cw: int, s: float, cx: float, y1: int) -> Optional[float]:
        """One sharp filled / empty step in a flat row under the track, the same on several rows."""
        own = getattr(self._skin, "progress", None)
        if own is not None:
            return own(img, cx, cw, s, y1 - self._skin.HALF_H * s)
        half = 0.105 * cw
        x0, x1 = int(cx - half), int(cx + half)
        if x0 < 0 or x1 > img.shape[1]:
            return None
        lo, hi = y1 + int(self._skin.below[0] * s), min(img.shape[0], y1 + int(self._skin.below[1] * s))
        if self._prog_dy is not None:
            lo, hi = max(lo, y1 + self._prog_dy - 1), min(hi, y1 + self._prog_dy + 2)
        if hi - lo < 2:
            return None
        L = self._skin.light(img[lo:hi, x0:x1].astype(np.float32))
        n = L.shape[1]
        c1, c2 = np.cumsum(L, axis=1), np.cumsum(L * L, axis=1)
        i = np.arange(3, n - 3)
        na, nb = i + 1.0, n - i - 1.0
        ma, mb = c1[:, i] / na, (c1[:, -1:] - c1[:, i]) / nb
        sse = c2[:, -1:] - na * ma * ma - nb * mb * mb
        k = np.argmin(sse, axis=1)
        r = np.arange(len(k))
        ok = (np.sqrt(np.maximum(sse[r, k], 0) / n) < self._skin.flat) & (ma[r, k] - mb[r, k] > 28) & (mb[r, k] < self._skin.empty)
        best = None
        for a, b in _runs(ok, 0):
            q = k[a:b + 1]
            if (b - a + 1 >= max(2, 3 * s) or self._prog_dy is not None) and q.max() - q.min() <= 4 * s + 2:
                g = float((ma[r, k] - mb[r, k])[a:b + 1].mean())
                if best is None or g > best[0]:
                    best = (g, float(np.median(q)) + 1, (a + b) // 2 + lo - y1)
        if best is None:
            return None
        self._prog_dy = best[2]
        return min(1.0, best[1] / n)

    def analyze(self, img: np.ndarray, client_w: int, client_h: int,
                region_x: int, row_off: int = 0) -> VisionResult:
        if self._lock_rows is not None and not self.own:       # the plain reel is up
            return super().analyze(img, client_w, client_h, region_x, row_off)
        r = self._own_look(img, client_w, client_h, region_x, row_off)
        return r if r.present or self._skin is not None or r.reason == "hidden" \
            else super().analyze(img, client_w, client_h, region_x, row_off)

    def _own_look(self, img: np.ndarray, client_w: int, client_h: int, region_x: int, row_off: int) -> VisionResult:
        s = client_h / 1080.0
        half = (self._skin or self.skins[0]).half * client_w
        cx = client_w / 2.0 - region_x
        x0, x1 = max(0, int(round(cx - half))), min(img.shape[1], int(round(cx + half)) + 1)
        I = img[:, x0:x1].astype(np.int16)
        top = int(client_h * SEARCH_Y0) + row_off
        for skin in ([self._skin] if self._skin is not None else self.skins):
            r = self._look(skin, I, s, client_h, top, row_off, x0)
            if r is not None:
                self.own = True
                p = self._read_progress(img, client_w, s, cx, r.track_rows[1])
                if p is None and self._prog_dy is not None:
                    self._prog_miss += 1
                    if self._prog_miss > 10:
                        self._prog_dy = None                # look for it again
                else:
                    self._prog_miss = 0
                self.progress = p
                return r
        if self._skin is not None:
            self._blind += 1
            if self._blind > 3 * self.COAST:
                self.reset()
            return VisionResult(reason="hidden")
        return VisionResult(reason="no bar in these colours")

    def _look(self, skin: _Skin, I, s: float, ch: int, top: int, row_off: int, x0: int) -> Optional[VisionResult]:
        if self._rows is not None:
            y0, y1 = self._rows[0] - row_off, self._rows[1] - row_off
            pad = int(5 * s)
            cands = [(y0, y1)] if y0 >= 0 and y1 < I.shape[0] else []
            lo, hi = max(0, y0 - pad - int(10 * s)), min(I.shape[0], y1 + pad + int(10 * s) + 1)
            moved = lambda: [(a + lo, b + lo) for a, b in skin.rows(I[lo:hi], s)]
        else:
            lo = max(0, int(CY_MIN * ch) - top - int(24 * s))
            hi = min(I.shape[0], int(CY_MAX * ch) - top + int(24 * s))
            if hi - lo < 40 * s:
                return None
            cands = [(a + lo, b + lo) for a, b in skin.rows(I[lo:hi], s)]
            moved = list
        w = float(np.median(self.widths)) if len(self.widths) >= 4 else None
        bar, at, locked = None, None, self._skin is not None
        for where in (cands, None):
            best = -1.0
            for y0, y1 in (where if where is not None else moved()):
                b = skin.bar(I, y0, y1, s, w)
                if b is not None and skin.score > best and (locked or skin.sure(I, y0, y1, s, b)):
                    bar, at, best = b, (y0, y1), skin.score
            if bar is not None:
                break
        n = I.shape[1]
        if bar is None or not skin.least * n <= bar[1] - bar[0] <= 0.95 * n:
            bar = None
            if not locked or self._bar is None or self._rows is None or self._blind >= self.COAST:
                return None
            at = (self._rows[0] - row_off, self._rows[1] - row_off)
        fish = skin.fish(I, at[0], at[1], s, bar or self._bar, self._fish)
        if fish is None and (not locked or self._fish is None or self._blind >= self.COAST or bar is None):
            return None
        self._blind = 0 if bar is not None and fish is not None else self._blind + 1
        if bar is not None:
            if fish is not None:
                self.widths = (self.widths + [float(bar[1] - bar[0])])[-60:]
            self._bar = bar
            self._skin, self._rows = skin, (at[0] + row_off, at[1] + row_off)
        if fish is not None:
            self._fish = fish
        bar, fx = self._bar, self._fish
        y0, y1 = at
        ph = int(62 * s)
        mid = (y0 + y1) // 2
        res = VisionResult(present=True, track_rows=(y0, y1), track_cols=(x0, x0 + n - 1),
                           bar_px=(x0 + bar[0], x0 + bar[1]), bar_contrast=60.0, edge_strength=1.0)
        res.pill = Pill(x0=int(x0 + fx - 3 * s), x1=int(x0 + fx + 3 * s), top=mid - ph // 2, bot=mid + ph // 2,
                        color=(0, 0, 0), score=1.0)
        self._lock_rows = (res.pill.top + row_off, res.pill.bot + row_off)
        self._lock_cols = res.track_cols
        self._client_h = ch
        d, span = res.det, float(n - 1)
        d.active = d.fish_detected = d.bar_detected = True
        d.fish_x = float(np.clip(fx / span, 0.0, 1.0))
        d.fish_confidence = 0.95 if fish is not None else 0.5
        d.bar_left, d.bar_right = float(np.clip(bar[0] / span, 0, 1)), float(np.clip(bar[1] / span, 0, 1))
        d.bar_center, d.bar_width = 0.5 * (d.bar_left + d.bar_right), d.bar_right - d.bar_left
        return res
