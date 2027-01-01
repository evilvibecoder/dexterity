"""
Tryhard Rod's reel  (FischMacro / elderclock).

The usual reel in other colours: a see-through dark track, a dark red post as the marker and a short bar
that is bright red with the fish in it and hardly redder than the track without; hits and procs make it glow
pink, magenta or green. It is as see-through as the track, so the scenery shows in it. What always stays is a
white arrow near the end the bar is heading for (both arrows at the start).
Measured on public videos of the rod. `Post` has the parts migu.py uses too.
"""
from __future__ import annotations

from typing import Optional, Tuple

import numpy as np

from .skins import _Skin
from .vision import _max3

THROUGH = 0.25          # how much of the scenery shows in the track
STICK = 0.6


def _smooth(v: np.ndarray, k: int) -> np.ndarray:
    """Running mean over 2k+1 places along the first axis."""
    if k < 1:
        return v
    p = np.pad(v, [(k + 1, k)] + [(0, 0)] * (v.ndim - 1), mode="edge")
    c = np.cumsum(p, axis=0, dtype=np.float64)
    return ((c[2 * k + 1:] - c[:-2 * k - 1]) / (2 * k + 1)).astype(np.float32)


class Post(_Skin):
    """A reel of the usual size whose marker is an upright post. Sizes in px at 1080p from the track's middle."""
    HALF = 15.5             # half the height of the track (between its light lines, if it has some)
    COLOUR = (0, 0, 0)      # of the post
    NEAR = 60.0             # this far from it is another colour
    CLEAR = 10.0            # how much the post differs from what is next to it
    ARROW = 0.0             # how much an arrow in the right place counts
    below = (24, 37)
    KEEP = 0.4              # how much the width of the last bars counts

    def __init__(self) -> None:
        self.gain = self.contrast = self.post = 0.0
        self._fish: Optional[float] = None
        self._seen = None                                                # the last look for the post
        self._was: Optional[float] = None                                # middle of the last bar

    @staticmethod
    def _rows(I, c: float, s: float, a: float, b: float) -> np.ndarray:
        lo = min(I.shape[0] - 1, max(0, int(round(c + a * s))))
        return I[lo:max(lo + 1, int(round(c + b * s)))].astype(np.float32)

    # ---- the track: its upper and its lower edge in as many columns as possible
    def _track(self, I, cs, s: float) -> np.ndarray:
        """Share of the columns that show both edges of a track with its middle at c, for every c."""
        n = I.shape[1]
        r0, r1 = max(0, int(min(cs) - 20 * s)), int(max(cs) + 20 * s) + 1
        L = I[r0:r1, int(0.02 * n):int(0.98 * n):3].astype(np.float32).mean(axis=2)
        k = max(1, int(round(2 * s)))
        d = L[k:] - L[:-k]
        t = np.maximum(4.0, 0.4 * np.percentile(np.abs(d), 90, axis=1))[:, None]
        down, up = (d < -t).mean(axis=1), (d > t).mean(axis=1)
        wide = lambda v: np.maximum(v, np.maximum(np.roll(v, 1), np.roll(v, -1)))
        y = r0 + np.arange(len(d)) + k / 2
        return np.minimum(np.interp(np.asarray(cs) - self.HALF * s, y, wide(down)),
                          np.interp(np.asarray(cs) + self.HALF * s, y, wide(up)))

    def rows(self, I, s):
        cs = np.arange(24 * s, I.shape[0] - 24 * s, 0.5)
        if cs.size < 10:
            return []
        out = [(float(q), float(c)) for q, c in zip(self._track(I, cs, s), cs) if q > 0.2]
        out.sort(reverse=True)
        best, h = [], int(round(20 * s))
        for q, c in out:
            if all(abs(c - o) > 4 * s for o in best):
                best.append(int(round(c)))
            if len(best) == 4:
                break
        return [(c - h, c + h) for c in best]

    # ---- the post
    def _post(self, I, c: float, s: float, last: Optional[float]) -> Tuple[float, float]:
        """(place, how good) of the marker."""
        if self._seen is not None and self._seen[0] is I and self._seen[1:3] == (c, last):
            return self._seen[3]
        self._seen = (I, c, last, self._find(I, c, s, last))
        return self._seen[3]

    def _find(self, I, c: float, s: float, last: Optional[float]) -> Tuple[float, float]:
        k, w = max(1, int(round(3.5 * s))), max(3, int(round(12 * s)))
        good, own = [], np.asarray(self.COLOUR, np.float32)
        for a, b in ((-29, -21), (-12, 12), (22, 30), (36, 42)):
            P = self._rows(I, c, s, a, b)
            P = P[::max(1, len(P) // 6)]                                 # a few of the rows will do
            P = _smooth(P.transpose(1, 0, 2), k)                         # (columns, rows, 3)
            d = P[w:] - P[:-w]
            L, R = np.concatenate([-d[:w], d]), np.concatenate([-d, d[-w:]])     # one side only at the ends
            aL, aR = np.abs(L), np.abs(R)
            line = _max3(np.minimum(aL, aR) * (L * R > 0))
            step = np.minimum(_max3(aL), _max3(aR))                      # on the end of the bar, or a glow
            near = np.clip(2 - _max3(np.abs(P - own)) / self.NEAR, 0, 1)
            good.append((np.clip(np.maximum(line, 0.6 * np.minimum(step, self.CLEAR)) / self.CLEAR, 0, 1) * near).mean(axis=1))
        score = 0.3 * good[0] + 0.4 * good[1] + 0.3 * good[2] - 0.4 * good[3]        # it ends there, a sword goes on
        if last is not None:
            score = score - 0.12 * np.minimum(1.0, np.abs(np.arange(score.size) - last) / (90 * s))
        x = int(score.argmax())
        if good[1][x] < 0.3:
            return float(x), 0.0
        near = np.arange(max(0, x - w // 2), min(score.size, x + w // 2 + 1))
        v = np.clip(score[near] - 0.6 * score[x], 0, None)
        return float((near * v).sum() / max(1e-6, v.sum())), float(score[x])

    def _arrows(self, I, c: float, s: float) -> np.ndarray:
        """White strokes across the middle of the bar, per column."""
        m = self._rows(I, c, s, -12, 13).min(axis=2)
        k = max(1, int(round(3 * s)))
        a = np.clip((m[m.shape[0] // 2 - 1:m.shape[0] // 2 + 2].max(axis=0) - np.median(m, axis=0)) / 60, 0, 1)
        return _smooth(a, k)

    # ---- the bar: the part of the track that looks different
    def _look(self, I, c: float, s: float) -> np.ndarray:
        """What each column looks like: its colour, and what sticks out above and below the track there."""
        up, dn = self._rows(I, c, s, -26, -22).mean(axis=0), self._rows(I, c, s, 22, 26).mean(axis=0)
        mid = np.median(self._rows(I, c, s, -11, 11), axis=0) - THROUGH * 0.5 * (up + dn)
        top = self._rows(I, c, s, -19, -16.5).mean(axis=0) - up
        low = self._rows(I, c, s, 17, 19.5).mean(axis=0) - dn
        return np.concatenate([mid, STICK * top, STICK * low], axis=1)

    def bar(self, I, y0, y1, s, width):
        c = (y0 + y1) / 2
        x, self.post = self._post(I, c, s, self._fish)
        hide = x if self.post >= 0.42 else self._fish
        F = self._look(I, c, s)
        n = F.shape[0]
        if hide is not None:                                             # look past the post
            p = int(round(10 * s))
            a, b = max(0, int(hide) - p), min(n - 1, int(hide) + p)
            l, r = F[a] if a > 0 else F[b], F[b] if b < n - 1 else F[a]
            t = np.linspace(0, 1, b - a + 1)[:, None]
            F[a:b + 1] = l * (1 - t) + r * t
        step = max(1, n // 150)
        m = n // step
        G = F[:m * step].reshape(m, step, -1).mean(axis=1).astype(np.float64)
        c1 = np.vstack([np.zeros((1, G.shape[1])), np.cumsum(G, axis=0)])
        tot, all2 = c1[-1], float((G * G).sum())
        i, j = np.triu_indices(m + 1, max(2, int(0.025 * m)))
        w = (j - i).astype(np.float64)
        keep = w <= 0.9 * m
        i, j, w = i[keep], j[keep], w[keep]
        A = c1[j] - c1[i]
        cost = all2 - (A * A).sum(axis=1) / w - ((tot - A) ** 2).sum(axis=1) / (m - w)
        base = max(1e-6, all2 - float((tot * tot).sum()) / m)
        rate = cost / base
        if self.ARROW:
            q = self._arrows(I, c, s)
            e = np.minimum(0.137 * w * step, 36 * s)
            at = lambda v: q[np.clip(v, 0, n - 1).astype(int)]
            rate = rate - self.ARROW * np.maximum(at(i * step + e), at(j * step - e))
        if width:
            rate = rate + self.KEEP * np.minimum(1.0, np.abs(w * step - width) / (0.35 * width))
            if self._was is not None:                                    # nor does it jump
                rate = rate + 0.2 * np.minimum(1.0, np.abs((i + j) * step / 2 - self._was) / (120 * s))
        b = int(rate.argmin())
        a, z = int(i[b]) * step, int(j[b]) * step
        self.gain = 1.0 - cost[b] / base
        ins = A[b] / w[b]
        self.contrast = float(np.abs(ins - (tot - A[b]) / (m - w[b])).max())
        if self.contrast < 7:
            return None
        g = np.zeros(n)
        k = max(1, int(round(2 * s)))
        g[k:-k] = np.abs(F[2 * k:] - F[:-2 * k]).sum(axis=1)

        def edge(v):
            if v <= step or v >= n - 2 * step:
                return v
            lo, hi = max(k, v - step - 2), min(n - k, v + step + 3)
            return lo + int(g[lo:hi].argmax())
        a, z = edge(a), edge(z)
        self.score = self.gain + self.post + 1.5 * float(self._track(I, [c], s)[0])
        return a, min(n - 1, z)

    def fish(self, I, y0, y1, s, bar, last):
        self._was = (bar[0] + bar[1]) / 2
        x, self.post = self._post(I, (y0 + y1) / 2, s, self._fish)
        if self.post < 0.42:
            return None
        self._fish = x
        return x


class Tryhard(Post):
    name = "tryhard"
    COLOUR = (56, 8, 14)
    ARROW = 0.35
    least = 0.025                       # the bar can be as short as this much of the track
    flat = 20.0

    @staticmethod
    def light(part):
        """Its progress bar: how red it is."""
        return part[..., 0] - 0.5 * (part[..., 1] + part[..., 2])

    def sure(self, I, y0, y1, s, bar):
        c = (y0 + y1) / 2
        edges = float(self._track(I, [c], s)[0])
        if self.post < 0.65 or self.gain < 0.25 or edges < 0.35:
            return False
        inner, outer = self.parts(I, y0, y1, s, bar, 0.02)
        if outer.shape[1] < 20 * s:
            return False
        t = np.median(outer.reshape(-1, 3), axis=0)
        over = np.median(np.concatenate([self._rows(I, c, s, -26, -20), self._rows(I, c, s, 20, 26)]).mean(axis=2))
        red = t[0] > max(t[1], t[2]) + 6                    # the scenery can hide that
        return t.mean() < 75 and t.mean() < 0.9 * over and (red or (self.post > 0.8 and edges > 0.5))
