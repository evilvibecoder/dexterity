"""
Lemonade Serenade's reel  (FischMacro / elderclock).

The rod draws its own minigame: a bright wooden track with a dark rim, vines around it and a
lemon-shaped bar that turns pink or green at times. ReelVision wants a track darker than the
scene, so it never finds this one. LemonVision goes by what stays the same whatever the colours:
  * the fish marker, a one-coloured upright line crossing the track,
  * the rim: along the track the edge rows are much darker than the inside, while the bar covers
    the rim and is the same colour all the way,
  * the bar is one piece that differs from the wood.

Holding squeezes the bar (to about a third of its width in 2.5 s) and gathers a lemon every half
second; letting go gives the width back and rains the lemons, and every one the bar catches adds
progress. LemonSqueeze holds on when that is free: when the bar, resting against the right end,
covers the fish anyway.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from .vision import (Pill, ReelVision, TRACK_H_PER_PILL, TRACK_W_PER_PILL, VisionResult, PILL_CY_MAX,
                     PILL_CY_MIN, PILL_W_MAX, _best_segment, _column_profile, _refine_edge, find_pills)

MARK_RGB = (67, 73, 91)         # the marker's usual colour (only a second way to find it)
RIM_TOP = (0.262, 0.300)        # rows of the rim, in marker heights from the middle of the track
RIM_BOT = (0.290, 0.335)
RIM_DARK = 0.80                 # rim / inside brightness: wood 0.45 - 0.65, bar 0.9 - 1.1


class LemonVision(ReelVision):
    """Drop-in for ReelVision (same region, same lock) that reads the lemon reel."""
    COLOR_TOL = 22
    COAST = 12                  # frames the marker may be hidden (a falling lemon)

    def reset(self) -> None:
        super().reset()
        self._color: Optional[np.ndarray] = None
        self._pw = 0
        self._hidden = 0

    def analyze(self, img: np.ndarray, client_w: int, client_h: int,
                region_x: int, row_off: int = 0) -> VisionResult:
        center = client_w / 2.0 - region_x
        self._client_h = client_h
        self._region_y = int(client_h * 0.66) + row_off
        self._row_off = row_off
        last = VisionResult(reason="no fish marker")
        coast = None
        if self._lock_rows is not None and self._color is not None:
            for p in self._locked_pill(img):
                r = self._read(img, p, center)
                if r.present and not self._hidden:
                    return self._keep(r, p, row_off)
                if r.present:
                    coast = (r, p)              # hidden, or its colour changed: look again first
                last = r
        for find in (lambda: find_pills(img, client_w, client_h), lambda: self._by_color(img, client_w, client_h)):
            pills = [p for p in find()
                     if PILL_CY_MIN <= (self._region_y + 0.5 * (p.top + p.bot)) / client_h <= PILL_CY_MAX]
            # the real one is as tall as the window says; scenery comes in any size
            pills.sort(key=lambda p: abs(p.height / (0.0585 * client_h) - 1.0) - 0.02 * p.score)
            if coast is not None:
                pills = [p for p in pills if abs(p.top - coast[1].top) <= 3 and abs(p.bot - coast[1].bot) <= 3]
            for p in pills[:8]:
                r = self._read(img, p, center)
                if r.present:
                    self._hidden = 0
                    return self._keep(r, p, row_off)
                last = r
        if coast is not None:
            return self._keep(*coast, row_off)
        self._on_miss()
        return last

    def _keep(self, r: VisionResult, p: Pill, row_off: int) -> VisionResult:
        self._lock_rows = (p.top + row_off, p.bot + row_off)
        self._lock_cols = r.track_cols
        self._last_pill_cx = p.cx
        if not self._hidden:
            self._color = np.array(p.color, np.int16)
            self._pw = max(self._pw, p.x1 - p.x0 + 1)
        self._miss = 0
        return r

    # ---------------------------------------------------------------- marker
    def _locked_pill(self, img: np.ndarray) -> List[Pill]:
        """The marker where the reel is known to be: its colour from top to bottom of one spot."""
        top, bot = self._lock_rows[0] - self._row_off, self._lock_rows[1] - self._row_off
        tx0, tx1 = self._lock_cols
        if top < 0 or bot >= img.shape[0]:
            return []
        part = img[top + 2:bot - 1, tx0:tx1 + 1].astype(np.int16)
        d = np.abs(part - self._color)
        col = (np.maximum(np.maximum(d[..., 0], d[..., 1]), d[..., 2]) <= self.COLOR_TOL).mean(axis=0)
        k = max(1, self._pw)
        cs = np.concatenate([[0.0], np.cumsum(col)])
        box = (cs[k:] - cs[:-k]) / k
        best = float(box.max())
        if best >= 0.5:              # a lemon in front of it leaves a bit more than half
            self._hidden = 0
            i = int(round(float(np.flatnonzero(box >= best - 1e-6).mean())))
        else:
            self._hidden += 1
            if self._hidden > self.COAST or self._last_pill_cx is None:
                return []
            i = int(round(self._last_pill_cx - tx0 - 0.5 * (k - 1)))
        return [Pill(x0=tx0 + i, x1=tx0 + i + k - 1, top=top, bot=bot,
                     color=tuple(int(v) for v in self._color), score=best)]

    def _by_color(self, img: np.ndarray, cw: int, ch: int) -> List[Pill]:
        """Markers of the usual colour, for pictures too noisy for find_pills."""
        d = np.abs(img.astype(np.int16) - np.array(MARK_RGB, np.int16))
        hit = np.maximum(np.maximum(d[..., 0], d[..., 1]), d[..., 2]) <= self.COLOR_TOL
        ph = 0.0585 * ch
        cols = np.flatnonzero(hit.sum(axis=0) >= 0.8 * ph)
        out: List[Pill] = []
        if cols.size == 0:
            return out
        for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
            if not 2 <= g.size <= max(4, PILL_W_MAX * cw):
                continue
            rows = np.flatnonzero(hit[:, g].mean(axis=1) >= 0.5)
            for run in np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1):
                if 0.85 * ph <= run.size <= 1.18 * ph:
                    mid = np.median(img[run[0]:run[-1] + 1, g].reshape(-1, 3), axis=0)
                    out.append(Pill(x0=int(g[0]), x1=int(g[-1]), top=int(run[0]), bot=int(run[-1]),
                                    color=tuple(int(v) for v in mid), score=1.0))
        return out

    # ---------------------------------------------------------------- track + bar
    def _read(self, img: np.ndarray, pill: Pill, center: float) -> VisionResult:
        res = VisionResult(pill=pill)
        h, w = img.shape[:2]
        ph = pill.height
        cy = 0.5 * (pill.top + pill.bot) + 0.01 * ph
        half = 0.5 * TRACK_W_PER_PILL * ph

        def rows(a: float, b: float) -> Tuple[int, int]:
            y0 = int(round(cy + a * ph))
            return y0, max(y0 + 1, int(round(cy + b * ph)) + 1)
        i0, i1 = rows(-0.17, 0.12)
        t0, t1 = rows(-RIM_TOP[1], -RIM_TOP[0])
        b0, b1 = rows(*RIM_BOT)
        if t0 < 0 or b1 > h:
            res.reason = "cut off"
            return res
        if not center - half * 1.04 <= pill.cx <= center + half * 1.04:
            res.reason = "marker outside track area"
            return res
        inside = _column_profile(img, i0, i1, 0, w)
        lum = inside.mean(axis=1)
        top_l = img[t0:t1].astype(np.float32).mean(axis=2).min(axis=0)
        bot_l = img[b0:b1].astype(np.float32).mean(axis=2).min(axis=0)
        rim_l = np.maximum(top_l, bot_l)
        dark = (rim_l < RIM_DARK * lum) | (lum - rim_l >= 14)        # a flash lifts both: go by the step

        # ---- track ends: symmetric, the strongest pair of steps near the expected width
        if self._lock_cols is not None:
            tx0, tx1 = self._lock_cols
        else:
            g = np.zeros(w, np.float32)
            g[2:-2] = np.abs(inside[4:] - inside[:-4]).max(axis=1)
            g[max(0, pill.x0 - 4):pill.x1 + 5] = 0.0         # the marker's own edges are no track end
            best, use = -1.0, half
            for hw in range(int(half * 0.965), int(half * 1.035) + 1):
                xl, xr = int(round(center - hw)), int(round(center + hw))
                if xl < 3 or xr > w - 4:
                    continue
                e = float(min(g[xl - 1:xl + 2].max(), 60) + min(g[xr - 1:xr + 2].max(), 60))
                if e > best:
                    best, use = e, hw
            tx0, tx1 = int(round(center - use)), int(round(center + use))
        tx0, tx1 = max(0, tx0), min(w - 1, tx1)
        n = tx1 - tx0 + 1
        if n < 40:
            res.reason = "track too short"
            return res

        # ---- bar: the piece whose colour differs most, with the marker painted out
        prof = inside[tx0:tx1 + 1].copy()
        q0, q1 = max(0, pill.x0 - tx0 - 3), min(n - 1, pill.x1 - tx0 + 3)
        if q1 >= q0:
            a = prof[q0 - 1] if q0 > 0 else prof[min(n - 1, q1 + 1)]
            b = prof[q1 + 1] if q1 + 1 < n else a
            t = np.linspace(0.0, 1.0, q1 - q0 + 1, dtype=np.float32)[:, None]
            prof[q0:q1 + 1] = a[None] * (1 - t) + b[None] * t
        step = max(1, n // 160)
        coarse = prof[:(n // step) * step].reshape(-1, step, 3).mean(axis=1)
        seg = _best_segment(coarse, max(2, int(0.05 * coarse.shape[0])))
        if seg is None or seg[2] < 0.45 or seg[3] < 25:
            res.reason = "no bar"
            return res
        ba = _refine_edge(prof, seg[0] * step, step + 3) if seg[0] > 0 else 0
        bb = _refine_edge(prof, seg[1] * step, step + 3) if seg[1] < coarse.shape[0] else n

        # ---- the rim tells wood and bar apart (and all of this from scenery)
        rim = dark[tx0:tx1 + 1]
        use = np.ones(n, bool)
        use[max(0, q0 - 2):q1 + 3] = False
        use[:4] = use[-4:] = False
        pad = max(3, int(0.12 * ph))                     # the bar's pointed ends show some rim
        in_bar, wood = np.zeros(n, bool), np.ones(n, bool)
        in_bar[ba + pad:bb - pad] = True
        wood[max(0, ba - 3):bb + 3] = False
        in_bar &= use
        wood &= use
        if in_bar.sum() < 4 or wood.sum() < 4:
            res.reason = "bar too small" if in_bar.sum() < 4 else "bar too big"
            return res
        rb, rw = float(rim[in_bar].mean()), float(rim[wood].mean())
        if rb > rw and (ba <= 0.03 * n) != (bb >= 0.97 * n):
            ba, bb = (bb, n) if ba <= 0.03 * n else (0, ba)      # resting on one end: the other piece
            rb, rw = rw, rb
        res.edge_frac = rw
        if rb > 0.25 or rw < 0.6:
            res.reason = f"no rim around the track ({rw:.2f}/{rb:.2f})"
            return res
        if not 0.08 * n <= bb - ba <= 0.92 * n:
            res.reason = "bar size wrong"
            return res

        res.track_cols, res.bar_px = (tx0, tx1), (tx0 + ba, tx0 + bb - 1)
        ht = 0.5 * TRACK_H_PER_PILL * ph
        res.track_rows = (int(round(cy - ht)), int(round(cy + ht)))
        res.bar_contrast, res.edge_strength = seg[3], rw
        span, d = float(tx1 - tx0), res.det
        d.fish_detected = d.bar_detected = d.active = True
        d.fish_x = float(np.clip((pill.cx - tx0) / span, 0.0, 1.0))
        d.fish_confidence = 0.5 if self._hidden else 0.95
        d.bar_left, d.bar_right = float(ba / span), float(min(1.0, bb / span))
        d.bar_center = 0.5 * (d.bar_left + d.bar_right)
        d.bar_width = d.bar_right - d.bar_left
        res.present = True
        return res


class LemonSqueeze:
    """Decides when to keep holding for lemons. Only when it costs nothing: a held bar ends up
    against the right end, so the fish has to be where even the squeezed bar covers it."""
    LONGEST = 2.6               # s: the fifth lemon is there after 2.5
    ROOM_START = 0.10           # how far inside the resting bar the fish must be (share of the track)
    ROOM_STOP = 0.045
    REACT = 0.16                # s between letting go and the bar being wider again
    REST = 0.9                  # s of normal steering afterwards: the lemons are coming down

    def __init__(self) -> None:
        self.squeezes = 0
        self.reset()

    def reset(self) -> None:
        self.since: Optional[float] = None
        self._rest_until = 0.0
        self._fish: Optional[Tuple[float, float]] = None
        self._vel = 0.0

    @property
    def active(self) -> bool:
        return self.since is not None

    def update(self, det, now: float, seen: bool = True) -> bool:
        """True = keep the button down, whatever the steering says."""
        if not seen or det.fish_x is None or det.bar_width is None:
            return self.active and self._fish is not None and now - self._fish[1] < 0.12
        if self._fish is not None and now > self._fish[1]:
            dt = now - self._fish[1]
            if dt < 0.25:
                k = min(0.6, dt / (dt + 0.05))
                self._vel += k * (max(-2.0, min(2.0, (det.fish_x - self._fish[0]) / dt)) - self._vel)
            else:
                self._vel = 0.0
        self._fish = (det.fish_x, now)
        # the left edge of the bar once it rests on the right end, and the fish by the time we react
        room = det.fish_x + min(0.0, self._vel) * self.REACT - (1.0 - det.bar_width)
        on_bar = det.bar_left + 0.01 < det.fish_x < det.bar_right - 0.01
        at_end = det.bar_right > 0.97
        if self.active:
            el = now - self.since
            # not going right although held: the click got lost
            lost = el > 0.7 and det.bar_right < 0.75
            slips = det.fish_x > det.bar_right - 0.02 and not at_end and det.fish_x > 0.9
            if el >= self.LONGEST or room < self.ROOM_STOP or lost or slips:
                self.since, self._rest_until = None, now + self.REST
        elif now >= self._rest_until and on_bar and room >= self.ROOM_START and self._vel > -0.25 \
                and (at_end or det.fish_x < 0.90):      # it bounces off the end once: mind the far right
            self.since = now
            self.squeezes += 1
        return self.active
