"""
D.R.E.D.'s reel  (FischMacro / elderclock).

A metal rail with a dark panel (three lamps on it) as the bar and two fish at once: a white post and a
flickering blue one. Progress is only quick with both on the bar, so SkinVision gets the middle between them
as "the fish", or the one that is easier to keep when they are too far apart for the bar.
Measured on public videos of the rod.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from .skins import _Skin, _runs

# Brightness of the rail's rows from its middle, px at 1080p: above the panel (-44 .. -23) and below (23 .. 44).
TOP = (85, 103, 116, 125, 125, 124, 125, 104, 46, 30, 28, 31, 87, 119, 122, 118, 136, 190, 206, 204, 203, 184)
LOW = (33, 34, 32, 29, 27, 27, 26, 64, 101, 53, 30, 28, 27, 27, 26, 26, 26, 26, 27, 28, 40, 64)


class Dred(_Skin):
    name = "dred"
    half = 0.191                # half the way the bar can go / client width
    score = 1.0

    def __init__(self) -> None:
        self.posts: List[float] = []
        self._pick: Optional[float] = None

    @staticmethod
    def _at(I, y: float, s: float, a: float, b: float) -> np.ndarray:
        lo, hi = int(round(y + a * s)), int(round(y + b * s))
        return I[max(0, lo):max(1, lo + 1, hi)].astype(np.float32)

    def rows(self, I, s):
        """Where the rail's stripes are."""
        n = I.shape[1]
        L = np.median(I[:, int(0.04 * n):int(0.96 * n)].astype(np.float32).mean(axis=2), axis=1)
        d = np.r_[np.arange(-44, -22), np.arange(23, 45)].astype(np.float32)
        t = np.r_[TOP, LOW].astype(np.float32)
        t = (t - t.mean()) / t.std()
        y = np.arange(len(L), dtype=np.float32)
        found = []
        for c in np.arange(45 * s, len(L) - 45 * s, 1.0):
            v = np.interp(c + d * s, y, L)
            q = float(v.std())
            if q > 12:
                found.append((float(((v - v.mean()) / q * t).mean()), c))
        if not found:
            return []
        best, c = max(found)
        return [(int(round(c - 22 * s)), int(round(c + 22 * s)))] if best > 0.8 else []

    def _dark(self, I, y0, y1, s) -> np.ndarray:
        """Outside the panel the rail is much lighter below its middle than above it."""
        c = (y0 + y1) / 2
        d = self._at(I, c, s, 3, 13).mean(axis=(0, 2)) - self._at(I, c, s, -20, -10).mean(axis=(0, 2))
        k = max(1, int(round(3 * s)))
        d = np.convolve(np.pad(d, k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), mode="valid")
        return d < 23

    def bar(self, I, y0, y1, s, width):
        runs = [r for r in _runs(self._dark(I, y0, y1, s), int(28 * s)) if r[1] - r[0] >= 90 * s]
        return max(runs, key=lambda r: r[1] - r[0]) if runs else None

    def sure(self, I, y0, y1, s, bar):
        d = self._dark(I, y0, y1, s)
        out = np.r_[d[:max(0, bar[0] - int(8 * s))], d[bar[1] + int(8 * s):]]
        return out.size > 60 * s and out.mean() < 0.35 and d[bar[0]:bar[1] + 1].mean() > 0.6

    def fish(self, I, y0, y1, s, bar, last):
        """Both posts cross the rail's flat stripes above and below the panel."""
        c = (y0 + y1) / 2
        part = np.concatenate([self._at(I, c, s, -44, -24), self._at(I, c, s, 25, 43)])
        off = np.abs(part - np.median(part, axis=1, keepdims=True)).max(axis=2)
        score = np.clip(off - 14, 0, 40).mean(axis=0) / 40 * (off > 18).mean(axis=0)
        k = max(1, int(round(2 * s)))
        score = np.convolve(score, np.ones(2 * k + 1) / (2 * k + 1), mode="same")
        found: List[float] = []
        for _ in range(2):
            x = int(score.argmax())
            if score[x] < 0.22:
                break
            a, b = max(0, x - int(5 * s)), min(score.size, x + int(5 * s) + 1)
            w = score[a:b]
            found.append(float((np.arange(a, b) * w).sum() / w.sum()))
            score[max(0, x - int(11 * s)):x + int(11 * s) + 1] = 0
        self.posts = sorted(found)
        if not found:
            return None
        if len(found) == 1:
            self._pick = found[0]
            return found[0]
        l, r = self.posts
        if r - l < bar[1] - bar[0] - 16 * s:
            self._pick = None
            return (l + r) / 2
        at = self._pick if self._pick is not None else (bar[0] + bar[1]) / 2     # stay with one of them
        self._pick = l if abs(l - at) <= abs(r - at) else r
        return self._pick
