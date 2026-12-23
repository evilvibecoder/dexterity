"""
Keeps following a reel that ReelVision already found  (FischMacro / elderclock).

ReelVision proves the whole minigame again on every frame, so anything drawn over it hides it:
slashes across the fish marker, gifts standing on the track, the bar turning see-through while
it is off the fish. During one reel the minigame does not move though, and the marker keeps its
colour and the bar its width. SteadyReel remembers those from the frames ReelVision was sure
about and only looks for where the marker and the bar are now.
"""

from __future__ import annotations

from collections import deque
from typing import Optional

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .vision import Pill, VisionResult, _column_profile


class SteadyReel:
    COLOR_TOL = 14          # marker colour, per channel
    MIN_MARK = 0.55         # share of the marker that has to show its colour
    NEAR_MARK = 0.20        # ... right where it just was (a slash can lie along it)
    NEED = 2                # sure frames before this may take over
    COAST = 0.8             # s the bar alone is enough while something hides the marker

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._geo = None                       # ty0, ty1, tx0, tx1, top, bot (search-region coords)
        self._pw = 0
        self._color = None
        self._widths: deque = deque(maxlen=41)         # any width ReelVision gave
        self._clean: deque = deque(maxlen=90)          # widths of evenly coloured bars only
        self._same = []                                # latest clean bars, when all equally wide
        self._fish: Optional[float] = None             # last marker column, px from the track's left
        self._fish_t = -1e9
        self._bar: Optional[float] = None      # last bar left edge, px from the track's left end
        self._bar_t = -1e9
        self._sure = 0

    @property
    def ready(self) -> bool:
        return self._sure >= self.NEED

    def _bar_w(self) -> float:
        """Bar width in px. A gift in front of the bar makes it look shorter, never wider (a gift
        beside it would, but then the bar is not one even colour), so the widest clean one counts."""
        if len(self._clean) >= 3:
            return float(np.sort(np.array(self._clean))[-2])
        return float(np.median(self._widths))

    @staticmethod
    def _even(img: np.ndarray, vr: VisionResult) -> bool:
        """The bar is one colour (fish marker and arrows aside)."""
        b0, b1 = vr.bar_px
        y = (vr.track_rows[0] + vr.track_rows[1]) // 2
        third = max(1, (vr.track_rows[1] - vr.track_rows[0]) // 3)
        keep = np.ones(b1 - b0 + 1, bool)
        keep[max(0, vr.pill.x0 - 5 - b0):max(0, vr.pill.x1 + 6 - b0)] = False
        if keep.sum() < 6:
            return False
        for yy in (y - third, y + third):       # above and below the arrows
            row = img[yy, b0:b1 + 1].astype(np.int16)[keep]
            off = np.abs(row - np.median(row, axis=0)).max(axis=1)
            if float((off <= 14).mean()) < 0.93:
                return False
        return True

    def learn(self, vr: VisionResult, img: np.ndarray, row_off: int = 0, now: float = 0.0) -> None:
        """Remember what a sure ReelVision result looks like."""
        p = vr.pill
        ty0, ty1 = vr.track_rows
        tx0, tx1 = vr.track_cols
        self._geo = (ty0 + row_off, ty1 + row_off, tx0, tx1, p.top + row_off, p.bot + row_off)
        self._pw = max(self._pw, p.x1 - p.x0 + 1)
        self._color = np.array(p.color, np.int16)
        self._fish, self._fish_t = p.x0 - tx0, now
        self._sure += 1
        w, left = vr.bar_px[1] - vr.bar_px[0] + 1, float(vr.bar_px[0] - tx0)
        self._widths.append(w)
        if self._even(img, vr):
            self._clean.append(w)
            # the rod really changed the bar's size: same new width over and over while it moves
            if self._same and abs(self._same[-1][0] - w) > 3:
                self._same = []
            self._same = (self._same + [(w, left)])[-15:]
            ls = [q[1] for q in self._same]
            if len(self._same) == 15 and max(ls) - min(ls) > 0.05 * (tx1 - tx0) \
                    and abs(w - self._bar_w()) > 4:
                self._clean.clear()
                self._clean.extend(q[0] for q in self._same)
        if self._bar is None or not self.odd(vr):
            self._bar, self._bar_t = left, now

    def odd(self, vr: VisionResult) -> bool:
        """ReelVision's bar has the wrong width: something on the track was taken for its edge."""
        if len(self._clean) < 5 or self._geo is None:
            return False
        return abs((vr.bar_px[1] - vr.bar_px[0] + 1) - self._bar_w()) \
            > max(4.0, 0.025 * (self._geo[3] - self._geo[2]))

    def track(self, img: np.ndarray, row_off: int = 0, now: float = 0.0) -> VisionResult:
        res = VisionResult(reason="not locked")
        if not self.ready:
            return res
        h, w = img.shape[:2]
        ty0, ty1, tx0, tx1, top, bot = self._geo
        ty0, ty1, top, bot = ty0 - row_off, ty1 - row_off, top - row_off, bot - row_off
        if top < 0 or bot >= h or tx1 >= w:
            res.reason = "band cut off"
            return res
        n = tx1 - tx0 + 1

        # ---- fish marker: the stretch of columns that shows its colour from top to bottom
        part = img[top + 2:bot - 1, tx0:tx1 + 1].astype(np.int16)
        d = np.abs(part - self._color)
        hit = np.maximum(np.maximum(d[..., 0], d[..., 1]), d[..., 2]) <= self.COLOR_TOL
        col = hit.mean(axis=0)
        k = max(1, self._pw)
        cs = np.concatenate([[0.0], np.cumsum(col)])
        box = (cs[k:] - cs[:-k]) / k
        i = int(np.argmax(box))
        coast = False
        if box[i] < self.MIN_MARK:
            near = int(max(3, 0.04 * n)) if now - self._fish_t < self.COAST else -1
            f = int(self._fish or 0)
            lo, hi = max(0, f - near), min(box.shape[0], f + near + 1)
            if near < 0 or hi <= lo:
                res.reason = "no fish marker"
                return res
            i = lo + int(np.argmax(box[lo:hi]))
            if box[i] < self.NEAR_MARK:
                i, coast = min(f, box.shape[0] - 1), True       # hidden: it is still about there
        if coast:
            px0 = i
        else:
            tie = np.flatnonzero(box[max(0, i - k):i + k + 1] >= box[i] - 1e-6) + max(0, i - k)
            px0 = int(round(float(tie.mean())))
        px1 = px0 + k - 1
        if box[i] >= self.MIN_MARK:
            # sticks out of the track at both ends (a dark patch of scenery inside it does not)
            mark = hit[:, px0:px1 + 1].mean(axis=1)
            a, b = max(1, ty0 - top - 3), max(1, bot - ty1 - 3)
            if mark[:a].mean() < 0.3 and mark[-b:].mean() < 0.3:
                res.reason = "marker does not cross track"
                return res

        # ---- bar: the place where a piece of its known width stands out best
        inset = max(1, int((ty1 - ty0) * 0.25))
        band = img[ty0 + inset:ty1 - inset + 1, tx0:tx1 + 1].astype(np.float32).mean(axis=2)
        lum = _column_profile(img, ty0 + inset, ty1 - inset + 1, tx0, tx1 + 1).mean(axis=1)
        q0, q1 = max(0, px0 - 4), min(n - 1, px1 + 4)
        lo_v = lum[q0 - 1] if q0 > 0 else lum[min(n - 1, q1 + 1)]
        hi_v = lum[q1 + 1] if q1 + 1 < n else lo_v
        lum[q0:q1 + 1] = np.linspace(lo_v, hi_v, q1 - q0 + 1)
        bw = int(round(self._bar_w()))
        if not 4 <= bw < n:
            res.reason = "bar too big"
            return res
        base = float(np.percentile(lum, 25))
        white = float((lum > 180).sum()) >= 0.4 * bw
        # track and bar are smooth, a gift standing on the track is a textured model: its columns
        # say nothing about where the bar is
        rough = np.zeros(n, np.float32)
        rough[:-1] = np.abs(band[:, 1:] - band[:, :-1]).mean(axis=0)
        rough += np.abs(band[1:] - band[:-1]).mean(axis=0)
        hw = max(2, n // 140)
        rough = np.median(sliding_window_view(np.pad(rough, hw, mode="edge"), 2 * hw + 1), axis=1)
        other = (rough >= 3.5) & (lum > base + 25.0) & (lum <= 180)
        known = (~other).astype(np.float64)
        c = np.concatenate([[0.0], np.cumsum(lum * known, dtype=np.float64)])
        m = np.concatenate([[0.0], np.cumsum(known)])
        ins, mi = c[bw:] - c[:-bw], m[bw:] - m[:-bw]                    # by left edge 0..n-bw
        inside = ins / np.maximum(mi, 1.0)
        outside = (c[-1] - ins) / np.maximum(m[-1] - mi, 1.0)
        body = np.where(mi >= 0.25 * bw, inside - outside, 0.0)
        g = max(2, int(round(n / 200.0)))
        x = np.arange(n + 1) + g + 1
        cp = np.concatenate([[0.0], np.cumsum(np.pad(lum, g + 1, mode="edge"), dtype=np.float64)])
        op = np.concatenate([[0.0], np.cumsum(np.pad(other, g + 1, mode="edge"), dtype=np.float64)])
        # step[x] = brightness just right of x minus just left of it, x = 0..n
        step = (cp[x + g + 1] - cp[x + 1]) / g - (cp[x - 1] - cp[x - g - 1]) / g
        blind = op[x + g + 1] - op[x - g - 1] > 0                        # a gift covers this edge
        at = np.arange(n - bw + 1)
        cap = max(6.0, float(body.max()))
        left = np.where(blind[:n - bw + 1], 0.45 * cap, np.clip(step[:n - bw + 1], 0, cap))
        right = np.where(blind[bw:n + 1], 0.45 * cap, np.clip(-step[bw:n + 1], 0, cap))
        left[0] = right[-1] = 0.6 * cap         # against a wall there is no step to see
        score = body + 0.5 * (left + right)
        if self._bar is not None:
            score = score - 0.15 * cap * np.minimum(1.0, np.abs(at - self._bar) / (0.25 * n))
        j = int(np.argmax(score))
        sure = box[i] >= self.MIN_MARK
        if body[j] < 8:
            res.reason = "no bar"
            return res
        if not sure:
            # the marker is hidden (or the reel is over and this is scenery): only the same bar
            # counts - white or with some of the marker showing, clear ends, where it can be by now
            moved = abs(j - self._bar) if self._bar is not None else 0.0
            if body[j] < 20 or left[j] + right[j] < cap or not (inside[j] > 180 or box[i] >= self.NEAR_MARK) \
                    or moved > n * (0.03 + 1.2 * min(0.3, now - self._bar_t)):
                res.reason = "no bar"
                return res
        self._bar, self._bar_t = float(j), now
        self._fish = float(px0)
        if sure:
            self._fish_t = now

        res.pill = Pill(x0=tx0 + px0, x1=tx0 + px1, top=top, bot=bot,
                        color=tuple(int(v) for v in self._color), score=float(box[i]))
        res.track_rows, res.track_cols = (ty0, ty1), (tx0, tx1)
        res.bar_px = (tx0 + j, tx0 + j + bw - 1)
        res.bar_contrast = float(body[j])
        span = float(tx1 - tx0)
        o = res.det
        o.fish_detected = o.bar_detected = o.active = True
        o.fish_x = float(np.clip((0.5 * (px0 + px1)) / span, 0.0, 1.0))
        o.fish_confidence = 0.8
        o.bar_left = float(np.clip(j / span, 0.0, 1.0))
        o.bar_right = float(np.clip((j + bw) / span, 0.0, 1.0))
        o.bar_center = 0.5 * (o.bar_left + o.bar_right)
        o.bar_width = o.bar_right - o.bar_left
        res.present = True
        res.reason = ""
        return res
