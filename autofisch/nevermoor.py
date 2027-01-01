"""
The Nevermoor's reel  (FischMacro / elderclock).

An ice bar with a white outline on a navy track, and an indigo post with a fish on top as the marker. They are
solid, so the colours stay the same in snow, night and grass. Icicles fall over the track (white or light blue,
as bright as the bar): they need no key, but can hide an end of the bar or the marker for a moment.
Colours and sizes measured on public 1080p videos of the rod.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from .skins import _Skin, _runs


class Nevermoor(_Skin):
    name = "nevermoor"
    HALF_H = 20.0               # half the bar's height, px at 1080p

    def __init__(self) -> None:
        self._at = 0                                        # where the bar began last

    @staticmethod
    def _navy(I):
        r, g, b = I[..., 0], I[..., 1], I[..., 2]
        return (r < 62) & (g < 80) & (b > 38) & (b < 125) & (b - r > 22) & (b > g + 12)

    @staticmethod
    def _ice(I):
        r, g, b = I[..., 0], I[..., 1], I[..., 2]
        return (b > 205) & (g > 150) & (r > 115) & (b - r > 22)

    @staticmethod
    def _post(I):
        r, g, b = I[..., 0], I[..., 1], I[..., 2]
        return (b > 140) & (r > 45) & (r < 125) & (g < 130) & (b - g > 62) & (abs(r - g) < 40)

    def rows(self, I, s):
        """The rows that are ice or navy nearly from end to end."""
        n = I.shape[1]
        mid = I[:, int(0.02 * n):int(0.98 * n)]
        full = (self._navy(mid) | self._ice(mid)).mean(axis=1) > 0.55
        h, out = int(round(self.HALF_H * s)), []
        for a, b in _runs(full, 1):
            if 22 * s <= b - a + 1 <= 48 * s:
                c = int(round((a + b) / 2))
                out.append((abs(b - a + 1 - 34 * s), c - h, c + h))
        return [(a, b) for _, a, b in sorted(out)]

    @staticmethod
    def _mid(I, y0, y1, s):
        t = int(8 * s)
        return I[max(0, y0 + t):max(1, y1 - t + 1)]

    def bar(self, I, y0, y1, s, width):
        band = self._mid(I, y0, y1, s)
        if band.shape[0] < 3:
            return None
        lit = (band.min(axis=0).max(axis=1) > 0) & (np.median(band[..., 1], axis=0) > 145)     # ice, arrow or icicle
        n = lit.size
        runs = [r for r in _runs(lit, int(16 * s)) if r[1] - r[0] >= 20 * s]        # the marker cuts it in two
        if not runs:
            return None
        self.score = 1.0
        if not width:
            best = max(runs, key=lambda r: r[1] - r[0])
            self._at = best[0]
            return best
        w = int(round(width))
        for a, b in runs:
            if abs(b - a - w) <= 4 * s:
                self._at = a
                return a, b
        # an icicle on the track, or over one end: the place where the known width fits best
        c = np.r_[0, np.cumsum(lit)]
        best = None
        for a in {q for r in runs for q in (r[0], r[1] - w)}:
            if -3 * s <= a and a + w <= n - 1 + 3 * s:
                a = min(max(a, 0), n - 1 - w)
                inside = int(c[a + w + 1] - c[a])
                fit = 2 * inside - int(c[-1]) - 0.2 * abs(a - self._at)      # both ends may fit: it can't jump
                if best is None or fit > best[0]:
                    best = (fit, a, inside / (w + 1))
        if best is None or best[2] < 0.6:
            return None
        self._at = best[1]
        return best[1], best[1] + w

    def sure(self, I, y0, y1, s, bar):
        band = self._mid(I, y0, y1, s)
        p = int(10 * s)
        inner = band[:, bar[0] + p:max(bar[0] + p + 1, bar[1] - p)]
        outer = np.concatenate([band[:, p:max(p, bar[0] - p)], band[:, bar[1] + p:max(bar[1] + p, band.shape[1] - p)]], axis=1)
        return self._ice(inner).mean() > 0.6 and outer.shape[1] > 20 * s and self._navy(outer).mean() > 0.5

    def fish(self, I, y0, y1, s, bar, last):
        """It goes from above the bar to below it."""
        a, b = max(0, y0 - int(9 * s)), min(I.shape[0], y1 + int(7 * s))
        full = self._post(I[a:b]).mean(axis=0)
        k = max(3, int(round(8 * s)))
        w = np.convolve(full, np.ones(k) / k, mode="same")
        x = int(w.argmax())
        if w[x] < 0.45:
            return None
        near = np.arange(max(0, x - k), min(w.size, x + k + 1))
        v = np.clip(full[near] - 0.3, 0, None)
        return float((near * v).sum() / max(1e-6, v.sum()))

    def progress(self, I, cx: float, cw: int, s: float, c: float) -> Optional[float]:
        """Blue up to where it is filled. Snow and sparks may cover some of it."""
        x0, x1 = int(round(cx - 0.1093 * cw)), int(round(cx + 0.1093 * cw))
        y0, y1 = int(round(c + 55 * s)), int(round(c + 60 * s)) + 1
        if x0 < 0 or x1 > I.shape[1] or y1 > I.shape[0]:
            return None
        p = np.median(I[y0:y1, x0:x1].astype(np.float32), axis=0)
        if (p[:, 2] > 205).mean() > 0.08:                   # an icicle or its flash is on it
            return None
        full = (p[:, 2] - p[:, 1] > 48) & (p[:, 2] > 100)
        n = full.size
        good = np.r_[0, np.cumsum(full)] + np.r_[np.cumsum(~full[::-1])[::-1], 0]       # filled left, empty right of it
        k = int(good.argmax())
        return k / n if good[k] >= 0.8 * n else None
