"""
Halibut Harpoon's reel  (FischMacro / elderclock).

The rod draws its own minigame: a framed track (dark line, gold, dark line above and below), a
bar inside the frame that is only a little lighter than the track, and a black harpoon as the
fish marker. ReelVision needs a plain dark track with a bar that sticks out, so it never finds
this one. Measured on the live game at 2560x1369; everything is relative to the harpoon's length.

Every five seconds a round (!) mark shows above the track for a moment and a volley of harpoons
comes down on it. They only count while the fish is inside the bar.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np

from .vision import (Pill, ReelVision, VisionResult, PILL_CY_MAX, PILL_CY_MIN, SEARCH_Y0,
                     _best_segment, _refine_edge)

MARK_H = 0.0585             # harpoon length / client height
HALF_W = 6.36               # half the inside of the track, in harpoon lengths
DARK = 50                   # brightest channel of the harpoon
STEP = 0.05                 # the fish never moves further than this between two frames (of the track)
FAR_FRAMES = 10             # ... unless the marker stays at the new place this long
END_GAP = 0.05              # its middle never gets nearer to the track's end (dark lines there)
SCENE_FRAMES = 8            # a dark upright seen this often beside the fish is scenery
BAR_STEP = 0.08             # the bar never moves further than this between two frames
BAR_HOLD = 5                # ... unless it is still over there after this many
PLAIN_FRAMES = 10           # looks in a row before a reel without the frame is believed
NEW_WIDTH = 40              # frames in a row with another bar width before believing it
# half width of the harpoon by height, both in harpoon lengths
OUT_Y = (0.3, 0.48, 0.5, 0.55, 0.61, 0.64, 0.69, 0.71, 0.76, 0.81, 0.87, 0.94)
OUT_W = (0.05, 0.05, 0.115, 0.11, 0.075, 0.05, 0.05, 0.15, 0.16, 0.14, 0.09, 0.05)


class HalibutVision(ReelVision):
    """Drop-in for ReelVision. Other skins of the rod may use a plainer reel: when the framed one
    is not there, the normal search gets its turn."""
    COAST = 90                  # frames the harpoon may be hidden while the frame is still there

    def __init__(self, require_dark: bool = True) -> None:
        self.framed_seen = False                # this rod draws the framed reel: nothing else is it
        self._plain = 0                         # times in a row only a plain reel was found
        super().__init__(require_dark)

    def reset(self) -> None:
        super().reset()
        self.own = False
        self.width = None                                  # another bait or rod: another bar
        self._hidden = 0
        self._far: Optional[Tuple[float, int]] = None      # marker far from the fish, frames there
        self._scene: Dict[int, int] = {}                   # dark uprights seen beside the fish: place, frames
        self._bar: Optional[Tuple[float, int]] = None      # middle of the bar, frames it has been held
        self._other: Tuple[float, int] = (0.0, 0)          # another bar width, frames in a row
        self._tone: Optional[np.ndarray] = None            # colour of the bar minus colour of the track

    def analyze(self, img: np.ndarray, client_w: int, client_h: int,
                region_x: int, row_off: int = 0) -> VisionResult:
        self._client_h = client_h
        self._region_y = int(client_h * SEARCH_Y0) + row_off
        self._row_off = row_off
        center = client_w / 2.0 - region_x
        last = VisionResult(reason="no fish marker")
        far = None
        marks = self._marks(img, client_h, center)
        for p in marks:
            if self.own and self._last_pill_cx is not None:
                gone = abs(p.cx - self._last_pill_cx) / (2.0 * HALF_W * MARK_H * client_h)
                if gone > STEP + 0.003 * self._hidden and not self._settled(p.cx, client_h):
                    far = p.cx if far is None else far      # a harpoon coming down, not the fish
                    continue
            r = self._framed(img, p, center)
            if not r.present and not self.own and r.reason.startswith(("no frame", "only one line", "cut off")):
                p, r = self._along(img, p, center, r)
            if r.present:
                self._hidden = 0
                self._far = None
                for q in marks:                             # the track's end at night, a post behind it
                    if abs(q.cx - p.cx) > 0.25 * MARK_H * client_h:
                        k = int(round(q.cx / 4.0))
                        self._scene[k] = self._scene.get(k, 0) + 1
                return self._keep(r, p, row_off)
            last = r
        if not self.own:
            for p in self._inside_a_frame(img, client_h, center):
                r = self._framed(img, p, center)
                if r.present:
                    self._hidden, self._far = 0, None
                    return self._keep(r, p, row_off)
        if far is None:
            self._far = None
        elif self._far is not None and abs(self._far[0] - far) <= 0.25 * MARK_H * client_h:
            self._far = (far, self._far[1] + 1)
        else:
            self._far = (far, 1)
        if self.own:
            # the harpoon is covered up, or the reel is over: the frame tells which
            self._hidden += 1
            if self._hidden <= self.COAST and self._last_pill_cx is not None:
                top, bot = self._lock_rows[0] - row_off, self._lock_rows[1] - row_off
                cx = self._outline(img, top, bot, self._last_pill_cx)
                if cx is not None:
                    self._hidden = 0
                cx = self._last_pill_cx if cx is None else cx
                p = Pill(int(round(cx - 3.5)), int(round(cx + 3.5)), top, bot, (20, 15, 24), 0.0)
                r = self._framed(img, p, center)
                if r.present:
                    r.det.fish_confidence = 0.5
                    return self._keep(r, p, row_off)
                r = self._moved(img, client_h, center)
                if r is not None:
                    return r
            self._on_miss()
            if self._lock_rows is None:
                self.own = False
            return last
        if self.framed_seen:
            return last
        r = super().analyze(img, client_w, client_h, region_x, row_off)
        if r.present:
            # while the framed reel fades in, parts of it can pass for a plain one, and that lock is
            # in the wrong place: a plain reel has to be all there is for a moment
            self._plain += 1
            if self._plain < PLAIN_FRAMES:
                r.present, r.reason = False, "plain reel? looking again"
                super().reset()
        elif self._plain < PLAIN_FRAMES:
            self._plain = 0
        return r if r.present or r.pill is not None else last

    def _along(self, img: np.ndarray, p: Pill, center: float, r: VisionResult) -> Tuple[Pill, VisionResult]:
        """Something dark right above or below the harpoon (gaps between planks) makes it look longer, so
        its place up and down is a guess: the frame tells where it really is."""
        n, a, b = p.height, int(p.x0), int(p.x1) + 1
        dark = (img[:, a:b].max(axis=2) < DARK).mean(axis=1)
        cs = np.r_[0.0, np.cumsum(dark)]
        best, pb = r, p
        for d in range(3, int(0.6 * n), 3):
            for top in (p.top - d, p.top + d):
                if top < 0 or top + n > img.shape[0] or (cs[top + n] - cs[top]) / n < 0.9 or not \
                        PILL_CY_MIN <= (self._region_y + top + 0.5 * n) / self._client_h <= PILL_CY_MAX:
                    continue
                q = Pill(p.x0, p.x1, top, top + n - 1, p.color, p.score)
                s = self._framed(img, q, center)
                if s.present and (not best.present or s.edge_frac > best.edge_frac):
                    best, pb = s, q
            if best.present and d > pb.top - p.top + 6 and d > p.top - pb.top + 6:
                break
        return pb, best

    def _inside_a_frame(self, img: np.ndarray, ch: int, center: float) -> List[Pill]:
        """Dark wood is full of black uprights. The gold frame is not: find that, then the harpoon in it."""
        n = int(round(MARK_H * ch))
        half = HALF_W * n
        x0, x1 = int(round(center - half)), int(round(center + half))
        if x0 < 0 or x1 >= img.shape[1] or img.shape[0] < n + 2:
            return []
        use = np.r_[x0 + int(0.12 * half):x0 + int(0.84 * half):6, x0 + int(1.16 * half):x0 + int(1.88 * half):6]
        lum = img[:, use].mean(axis=2, dtype=np.float32)
        h, found = img.shape[0], []
        for t in range(0, h - n + 1, 2):
            c = t + 0.5 * (n - 1) + 0.02 * n
            if not PILL_CY_MIN <= (self._region_y + t + 0.5 * n) / ch <= PILL_CY_MAX or c - 0.4 * n < 0 or c + 0.4 * n + 1 > h:
                continue
            q = []
            for s in (-1, 1):
                def pick(a, b):
                    lo, hi = (c + a * n, c + b * n) if s > 0 else (c - b * n, c - a * n)
                    return lum[int(round(lo)):int(round(hi)) + 1]
                gold = pick(0.24, 0.345).max(axis=0)
                line = np.maximum(pick(0.19, 0.265).min(axis=0), pick(0.31, 0.40).min(axis=0))
                q.append(float(((gold - line > 0.35 * gold) & (gold > 25)).mean()))
                if q[0] < 0.5:
                    break
            if min(q) >= 0.5 and sum(q) >= 1.2:
                found.append((sum(q), t))
        out: List[Pill] = []
        for _q, t in sorted(found, reverse=True)[:3]:
            dark = (img[t:t + n, x0:x1 + 1].max(axis=2) < DARK)
            full, side = dark.mean(axis=0), dark[int(0.06 * n):int(0.42 * n)].mean(axis=0)
            m = max(3, int(0.085 * n))
            cols = np.flatnonzero(full >= 0.88)
            if cols.size == 0:
                continue
            for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
                by = [side[c] for c in (g[0] - m, g[-1] + m) if 0 <= c < side.size]
                if 2 <= g.size <= max(5, int(0.20 * n)) and by and max(by) <= 0.75:
                    out.append(Pill(x0=x0 + int(g[0]), x1=x0 + int(g[-1]), top=t, bot=t + n - 1,
                                    color=(20, 15, 24), score=float(full[g].mean())))
        return out

    def _settled(self, cx: float, ch: int) -> bool:
        """A marker far from the last place has to stay there for a while to be the fish."""
        k = int(round(cx / 4.0))
        if sum(self._scene.get(i, 0) for i in (k - 1, k, k + 1)) >= SCENE_FRAMES:
            return False                                    # it was there next to the fish: scenery
        a = self._far
        return a is not None and abs(a[0] - cx) <= 0.25 * MARK_H * ch and a[1] >= FAR_FRAMES

    def _moved(self, img: np.ndarray, ch: int, center: float) -> Optional[VisionResult]:
        """The game bumps the whole reel up or down a little (hits, the end of a catch): find the
        frame again a few rows away instead of taking the reel for finished."""
        rows, best = self._lock_rows, None
        reach = 2.0 * HALF_W * MARK_H * ch * (STEP + 0.003 * self._hidden)
        for dy in (-3, 3, -6, 6, -9, 9, -12, 12):
            self._lock_rows = (rows[0] + dy, rows[1] + dy)
            top, bot = self._lock_rows[0] - self._row_off, self._lock_rows[1] - self._row_off
            if top < 0 or bot >= img.shape[0]:
                continue
            near = [p for p in self._marks(img, ch, center) if abs(p.cx - self._last_pill_cx) <= reach]
            cx = self._last_pill_cx
            for p in near[:2] + [Pill(int(round(cx - 3.5)), int(round(cx + 3.5)), top, bot, (20, 15, 24), 0.0)]:
                r = self._framed(img, p, center)
                if r.present:
                    if best is None or r.edge_frac > best[0].edge_frac + 0.02:
                        best = (r, p)
                    break
        self._lock_rows = rows
        return None if best is None else self._keep(best[0], best[1], self._row_off)

    def _keep(self, r: VisionResult, p: Pill, row_off: int) -> VisionResult:
        self.own = self.framed_seen = True
        self._plain = 0
        self._bar = r.bar_mid
        self._lock_rows = (p.top + row_off, p.bot + row_off)
        self._lock_cols = r.track_cols
        self._last_pill_cx = p.cx
        self._miss = 0
        return r

    # ---------------------------------------------------------------- the harpoon
    @staticmethod
    def _outline(img: np.ndarray, top: int, bot: int, last: float) -> Optional[float]:
        """The harpoon behind a slash (some enchants draw one along it for half a second): the slash
        hides the shaft, but barbs and tip still show beside it. Pixels of the slash count neither
        for nor against a place. None when no place clearly fits best."""
        ph = float(bot - top + 1)
        reach, m = int(round(0.45 * ph)), int(round(0.16 * ph))
        x0 = int(round(last)) - reach - m
        n, wide = 2 * reach + 1, 2 * (reach + m) + 1
        if top < 0 or bot >= img.shape[0] or x0 < 0 or x0 + wide > img.shape[1]:
            return None
        r0, r1 = int(0.30 * ph), int(0.94 * ph)
        win = img[top + r0:top + r1, x0:x0 + wide].astype(np.int16)
        yy = (np.arange(r0, r1) + 0.5) / ph
        dark = win.max(axis=2) < DARK
        back = np.median(win, axis=1, keepdims=True)                  # track or bar in that row
        dark &= back.max(axis=2) >= DARK                             # not the lines of the frame
        plain = (win.max(axis=2) >= DARK) & (np.abs(win - back).max(axis=2) <= 40)
        hw = np.interp(yy, OUT_Y, OUT_W)
        xx = np.abs(np.arange(-m, m + 1)) / ph
        inside = (xx[None] <= hw[:, None]).astype(np.float32)
        near = (xx[None] > hw[:, None] + 0.015).astype(np.float32)

        def fit(a: np.ndarray, k: np.ndarray) -> np.ndarray:
            v = np.lib.stride_tricks.sliding_window_view(a.astype(np.float32), 2 * m + 1, axis=1)
            return np.einsum("yxk,yk->x", v, k)
        di, pi, do, po = fit(dark, inside), fit(plain, inside), fit(dark, near), fit(plain, near)
        sc = di / np.maximum(di + pi, 1.0) - do / np.maximum(do + po, 1.0)
        sc[di < 0.12 * inside.sum()] = -1.0                           # too little of it to tell
        i = int(np.argmax(sc))
        far = np.abs(np.arange(n) - i) > 0.07 * ph
        if sc[i] < 0.70 or sc[i] - sc[far].max() < 0.12:
            return None
        top_ = np.flatnonzero(sc >= sc[i] - 0.02)
        top_ = top_[np.abs(top_ - i) <= 0.05 * ph]
        return x0 + m + float(top_.mean())

    def _marks(self, img: np.ndarray, ch: int, center: float) -> List[Pill]:
        """Thin black uprights as long as the harpoon, best first."""
        ph = MARK_H * ch
        half = HALF_W * ph
        x0, x1 = max(0, int(center - half - 4)), min(img.shape[1], int(center + half + 5))
        lock = None
        if self.own and self._lock_rows is not None:
            lock = (self._lock_rows[0] - self._row_off, self._lock_rows[1] - self._row_off)
        n = int(round(ph))
        y0 = 0
        if lock is not None:                                          # only the rows that matter
            y0 = max(0, lock[0] - 2)
            img = img[y0:max(y0, lock[0] + 3 + n)]
        sub = img[:, x0:x1]
        dark = np.maximum(np.maximum(sub[..., 0], sub[..., 1]), sub[..., 2]) < DARK
        if dark.shape[0] < n + 2:
            return []
        cs = np.zeros((dark.shape[0] + 1, dark.shape[1]), np.int32)
        np.cumsum(dark, axis=0, out=cs[1:])
        out: List[Pill] = []
        if lock is not None:
            tops = [t for t in range(lock[0] - 2 - y0, lock[0] + 3 - y0) if 0 <= t and t + n <= dark.shape[0]]
        else:
            tops = [t for t in range(0, dark.shape[0] - n + 1, 2)
                    if PILL_CY_MIN <= (self._region_y + t + 0.5 * n) / ch <= PILL_CY_MAX]
        if not tops:
            return []
        t = np.array(tops)
        frac = (cs[t + n] - cs[t]) / float(n)                       # (tops, cols)
        need = 0.80 if lock is not None else 0.92
        best = frac.max(axis=0)
        cols = np.flatnonzero(best >= need)
        if cols.size == 0:
            return []
        wmax = max(5, int(0.20 * n))
        found = []                                                   # its columns, its first row in the cut
        for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
            if g.size > wmax:                                         # a black scene around the reel
                found += self._in_the_dark(frac[:, g[0]:g[-1] + 1], t, n, wmax, int(g[0]))
            elif g.size >= 2:
                k = int(np.argmax(frac[:, g].mean(axis=1)))
                same = np.flatnonzero(frac[:, g].mean(axis=1) >= frac[k, g].mean() - 1e-6)
                found.append((g, int(round(float(t[same].mean())))))
        for g, top in found:
            # the shaft is thin at the top: beside it the frame, track or bar shows
            a, b = top + int(0.06 * n), top + int(0.42 * n)
            m = max(3, int(0.085 * n))
            side = 0
            for c in (g[0] - m, g[-1] + m):
                if 0 <= c < dark.shape[1]:
                    side = max(side, float(dark[a:b, c].mean()))
            if side > 0.75 and lock is None:
                # something dark right above it: take the place along the upright with the brightest sides
                fit = np.flatnonzero((frac[:, g].mean(axis=1) >= 0.9) & (np.abs(t - top) <= 0.6 * n))
                cc = [c for c in (g[0] - m, g[-1] + m) if 0 <= c < dark.shape[1]]
                if fit.size and cc:
                    ya, yb = t[fit] + int(0.06 * n), t[fit] + int(0.42 * n)
                    v = ((cs[yb][:, cc] - cs[ya][:, cc]) / float(max(1, int(0.42 * n) - int(0.06 * n)))).max(axis=1)
                    k = int(v.argmin())
                    side, top = float(v[k]), int(t[fit[k]])
            if side > 0.75:
                continue
            cx = x0 + 0.5 * (g[0] + g[-1])
            sc = float(best[g].mean())
            if self._last_pill_cx is not None:
                sc -= abs(cx - self._last_pill_cx) / (2.0 * half)
            out.append(Pill(x0=x0 + int(g[0]), x1=x0 + int(g[-1]), top=y0 + top, bot=y0 + top + n - 1,
                            color=(20, 15, 24), score=sc))
        out.sort(key=lambda p: -p.score)
        return out[:6]

    @staticmethod
    def _in_the_dark(frac: np.ndarray, t: np.ndarray, n: int, wmax: int, x: int) -> List[Tuple[np.ndarray, int]]:
        """Where the ground is as black as the harpoon, every column has a dark piece of its length
        somewhere. Only at the reel is there something brighter on both sides of it."""
        m = max(4, int(0.22 * n))                                     # past the barbs
        if frac.shape[1] <= 2 * m + 2:
            return []
        beside = np.maximum(frac[:, :-2 * m], frac[:, 2 * m:])
        hit = (frac[:, m:-m] >= 0.80) & (beside <= 0.65)              # 0.80: a slash may cross it
        out: List[Tuple[np.ndarray, int]] = []
        rows = np.flatnonzero(hit.any(axis=1))
        if rows.size == 0:
            return out
        for q in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):       # the reel, things below it
            cols = np.flatnonzero(hit[q].any(axis=0))
            for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
                if not 2 <= g.size <= wmax:
                    continue
                # above and below it is all black: the reel is in the middle of the places that fit best
                sub = hit[np.ix_(q, g)].mean(axis=1) >= 0.5
                if not sub.any():
                    continue
                side = np.where(sub, beside[np.ix_(q, g)].mean(axis=1), 9.0)
                same = q[side <= side.min() + 0.5 / n]
                out.append((g + m + x, int(round(float(t[same].mean())))))
        return out

    # ---------------------------------------------------------------- frame + bar
    def _framed(self, img: np.ndarray, pill: Pill, center: float) -> VisionResult:
        res = VisionResult(pill=pill)
        h, w = img.shape[:2]
        ph = float(pill.height)
        cy = 0.5 * (pill.top + pill.bot) + 0.02 * ph
        half = HALF_W * ph
        tx0, tx1 = int(round(center - half)), int(round(center + half))
        if tx0 < 0 or tx1 >= w or not tx0 + END_GAP * ph <= pill.cx <= tx1 - END_GAP * ph:
            res.reason = "marker outside track area"
            return res
        n = tx1 - tx0 + 1

        def rows(a: float, b: float) -> Tuple[int, int]:
            y0 = int(round(cy + a * ph))
            return y0, max(y0 + 1, int(round(cy + b * ph)) + 1)
        if rows(-0.40, 0)[0] < 0 or rows(0, 0.40)[1] > h:
            res.reason = "cut off"
            return res

        # ---- the frame: a bright line between two dark ones, above and below, all along
        ok, shine = [], []
        for s in (-1, 1):
            def pick(a, b):
                y0, y1 = rows(a, b) if s > 0 else rows(-b, -a)
                return lum[y0 - base:y1 - base]
            base = rows(0.19, 0)[0] if s > 0 else rows(-0.40, 0)[0]
            end = rows(0, 0.40)[1] if s > 0 else rows(0, -0.19)[1]
            lum = img[base:end, tx0:tx1 + 1:2].sum(axis=2, dtype=np.uint16) / np.float32(3.0)
            gold = pick(0.24, 0.345).max(axis=0)
            line_in = pick(0.19, 0.265).min(axis=0)
            line_out = pick(0.31, 0.40).min(axis=0)
            ok.append((gold - np.maximum(line_in, line_out) > 0.35 * gold) & (gold > 25))
            shine.append(gold)
        use = np.ones(n, bool)
        use[:int(0.06 * n)] = use[-int(0.06 * n):] = False           # corner pieces
        use[int(0.42 * n):int(0.58 * n)] = False                      # ornament in the middle
        use[max(0, pill.x0 - tx0 - 10):max(0, pill.x1 - tx0 + 11)] = False
        use = use[::2]
        ft, fb = float(ok[0][use].mean()), float(ok[1][use].mean())
        res.edge_frac = res.edge_strength = min(ft, fb)
        if min(ft, fb) < 0.6 or ft + fb < 1.4:
            res.reason = f"no frame around the track ({ft:.2f}/{fb:.2f})"
            return res

        # one of the lines with wood grain below or above it is not a frame: both are about as bright
        a, b = (float(np.median(g[use])) for g in shine)
        if min(a, b) < 0.5 * max(a, b):
            res.reason = f"only one line of the frame ({a:.0f}/{b:.0f})"
            return res

        # ---- the bar: go by the rows beside the pattern that runs along the middle
        a0, a1 = rows(-0.15, -0.06)
        b0, b1 = rows(0.08, 0.17)
        prof = np.median(np.concatenate([img[a0:a1, tx0:tx1 + 1], img[b0:b1, tx0:tx1 + 1]]), axis=0).astype(np.float32)
        m = max(6, int(0.15 * ph))                                    # the harpoon's barbs
        q0, q1 = max(0, int(pill.cx) - tx0 - m), min(n - 1, int(pill.cx) - tx0 + m)
        if q1 >= q0:
            a = prof[q0 - 1] if q0 > 0 else prof[min(n - 1, q1 + 1)]
            b = prof[q1 + 1] if q1 + 1 < n else a
            f = np.linspace(0.0, 1.0, q1 - q0 + 1, dtype=np.float32)[:, None]
            prof[q0:q1 + 1] = a[None] * (1 - f) + b[None] * f
        cut = max(2, int(0.006 * n))                                  # shaded track ends
        prof[:cut], prof[-cut:] = prof[cut], prof[-cut - 1]
        step = max(1, n // 100)
        coarse = np.median(prof[:(n // step) * step].reshape(-1, step, 3), axis=1)
        seg = _best_segment(coarse, max(2, int(0.08 * coarse.shape[0])))
        ends = self._ends(prof, q0, q1, ph)
        if ends is not None and (seg is None or seg[2] < 0.5 or seg[3] < 12
                                 or abs(seg[0] * step - ends[0]) > 0.02 * n
                                 or abs(seg[1] * step - ends[1]) > 0.02 * n):
            # a glow on the fish (stabs, swirls) is brighter than the bar, but has no sharp ends
            return self._publish(res, pill, cy, ph, tx0, tx1, ends[0], ends[1], float(np.abs(self._tone).max()),
                                 (sum(ends) / (2.0 * n), 0))
        if seg is None or seg[2] < 0.5 or seg[3] < 12:
            res.reason = "no bar"
            return res
        ba = _refine_edge(prof, seg[0] * step, step + 3) if seg[0] > 0 else 0
        bb = _refine_edge(prof, seg[1] * step, step + 3) if seg[1] < coarse.shape[0] else n
        at_l, at_r = ba <= 0.03 * n, bb >= 0.97 * n
        if at_l and at_r:
            res.reason = "bar too big"
            return res
        if at_l or at_r:
            # resting on one end the bar and the rest could be swapped
            other = (bb, n) if at_l else (0, ba)
            if self.width is not None:
                swap = abs((other[1] - other[0]) / n - self.width) < abs((bb - ba) / n - self.width)
            else:
                swap = float(coarse.mean(axis=1)[max(0, other[0] // step):other[1] // step].mean()) \
                    > float(coarse.mean(axis=1)[ba // step:bb // step].mean())
            if swap:
                ba, bb = other
        wd = (bb - ba) / float(n)
        if not 0.08 <= wd <= 0.92:
            res.reason = "bar size wrong"
            return res
        if not at_l and not at_r:
            if self.width is None or abs(wd - self.width) <= 0.02:
                self.width = wd if self.width is None else 0.93 * self.width + 0.07 * wd
                self._other = (0.0, 0)
                rest = np.r_[prof[cut:max(cut + 1, ba - 6)], prof[min(n - cut - 1, bb + 6):n - cut]]
                tone = np.median(prof[ba + 6:bb - 6], axis=0) - np.median(rest, axis=0)
                self._tone = tone if self._tone is None else 0.9 * self._tone + 0.1 * tone
            else:                                             # did the bar itself change?
                self._other = (wd, self._other[1] + 1 if abs(wd - self._other[0]) <= 0.01 else 1)
                if self._other[1] >= NEW_WIDTH:
                    self.width, self._other = wd, (0.0, 0)
        was = self._bar[0] if self.own and self._bar is not None else None
        if self.width is not None and abs(wd - self.width) > max(0.008, 3.0 / n) and self.own:
            # an edge is hidden (a slash, the harpoon): the bar keeps its size. The right edge is the
            # one that leaves the bar near its last place; else trust the clearer one
            size = int(round(self.width * n))
            right = (max(0, bb - size), max(0, bb - size) + size)     # going by its right edge
            left = (min(n, ba + size) - size, min(n, ba + size))      # ... by its left edge
            if was is not None:
                off = [abs((q[0] + q[1]) / (2.0 * n) - was) for q in (left, right)]
                pick = right if off[1] < off[0] else left
            else:
                dv = np.abs(np.diff(prof.mean(axis=1), prepend=prof[:1].mean()))
                sl = dv[max(0, ba - 4):ba + 5].max() if ba > 0 else 0.0
                sr = dv[max(0, bb - 4):bb + 5].max() if bb < n else 0.0
                pick = right if at_l or sl < sr and not at_r else left
            ba, bb = pick
        mid, held = (ba + bb) / (2.0 * n), 0
        if was is not None and abs(mid - was) > BAR_STEP and self._bar[1] < BAR_HOLD and self.width:
            mid, held = was, self._bar[1] + 1                 # something else for a moment
            size = int(round(self.width * n))
            ba = min(max(0, int(round(was * n - 0.5 * size))), n - size)
            bb = ba + size
        return self._publish(res, pill, cy, ph, tx0, tx1, ba, bb, seg[3], (mid, held))

    def _ends(self, prof: np.ndarray, q0: int, q1: int, ph: float) -> Optional[Tuple[int, int]]:
        """The bar by its two ends: a sharp step up and, one bar further, the same step down.
        None when no place clearly fits (or its size and colour aren't known yet)."""
        if self.width is None or self._tone is None:
            return None
        n, size = prof.shape[0], int(round(self.width * prof.shape[0]))
        power = float((self._tone ** 2).sum())
        if power < 150 or not 0 < size < n - 8:
            return None
        e, k = max(3, int(round(0.05 * ph))), max(3, int(round(0.05 * ph)))   # past the dark rim, columns averaged
        cs = np.zeros((n + 1, 3), np.float32)
        np.cumsum(prof, axis=0, out=cs[1:])
        at = np.arange(n + 1)

        def mean(a: np.ndarray, c: np.ndarray) -> np.ndarray:
            a, c = np.clip(a, 0, n), np.clip(c, 0, n)
            return (cs[c] - cs[a]) / np.maximum(c - a, 1)[:, None]
        up = (mean(at + e, at + e + k) - mean(at - e - k, at - e)) @ self._tone / power      # 1 = the bar starts here
        blind = (at >= q0 - e - k) & (at <= q1 + e + k)                 # the harpoon is in front of this end
        up[blind] = np.nan
        slack = max(2, int(round(0.004 * n)))
        best, second, place = -1.0, -1.0, None
        s = np.arange(0, n - size + 1)
        wall = e + k
        left = np.where(s < wall, np.nan, up[s])                        # an end at the wall has no step
        cand = []
        for d in range(-slack, slack + 1):
            j = np.clip(s + size + d, 0, n)
            cand.append(np.where(j > n - wall, np.nan, -up[j]))
        right = np.fmax.reduce(cand)
        both = np.fmin(left, right)                                      # the weaker end counts
        both = np.where(np.isnan(both), -1.0, np.minimum(both, 1.3))
        one = np.isnan(left) | np.isnan(right)
        both = np.where(one, both - 0.15, both)                          # only one end to go by
        i = int(np.argmax(both))
        best = float(both[i])
        far = np.abs(s - i) > 0.03 * n
        second = float(both[far].max()) if far.any() else -1.0
        if best < 0.45 or best - second < 0.2:
            return None
        near = np.flatnonzero((both >= best - 0.08) & ~far)
        place = int(round(float(near.mean())))
        return place, place + size

    @staticmethod
    def _publish(res: VisionResult, pill: Pill, cy: float, ph: float, tx0: int, tx1: int,
                 ba: int, bb: int, contrast: float, bar_mid: Tuple[float, int]) -> VisionResult:
        res.bar_mid = bar_mid
        res.track_cols, res.bar_px = (tx0, tx1), (tx0 + ba, tx0 + bb - 1)
        res.track_rows = (int(round(cy - 0.2625 * ph)), int(round(cy + 0.2625 * ph)))
        res.bar_contrast = contrast
        span, d = float(tx1 - tx0), res.det
        d.fish_detected = d.bar_detected = d.active = True
        d.fish_x = float(np.clip((pill.cx - tx0) / span, 0.0, 1.0))
        d.fish_confidence = 0.95
        d.bar_left, d.bar_right = float(ba / span), float(min(1.0, bb / span))
        d.bar_center = 0.5 * (d.bar_left + d.bar_right)
        d.bar_width = d.bar_right - d.bar_left
        res.present = True
        return res


def read_progress(img: np.ndarray, vr: VisionResult) -> Optional[float]:
    """Progress under the framed track. The fill is a colour run with flames on its end, so go by
    the empty part: one dark colour from the right end up to the fill."""
    ty0, ty1 = vr.track_rows
    tx0, tx1 = vr.track_cols
    ph = (ty1 - ty0) / 0.525
    y, cx, half = int(0.5 * (ty0 + ty1) + 1.0 * ph), 0.5 * (tx0 + tx1), 3.38 * ph
    if y + 2 >= img.shape[0]:
        return None
    row = np.median(img[y - 1:y + 2, int(cx - half):int(cx + half)].astype(np.int16), axis=0)
    n = row.shape[0]
    ref = np.median(row[-max(3, n // 40):], axis=0)
    if ref.max() > 75:
        return 1.0 if ref.max() - ref.min() > 60 else None            # filled to the end
    full = np.abs(row - ref).max(axis=1) > 30
    # a slash crossing the empty part is not progress: nearly everything up to the end is filled
    far = np.flatnonzero(full & (np.cumsum(full) >= 0.9 * np.arange(1, n + 1)))
    return float((far[-1] + 1) / n) if far.size else 0.0


def find_badge(strip: np.ndarray, track_h: float) -> Optional[float]:
    """The (!) above the framed track: a one-coloured disc with a dark rim and a dark "!" in it.
    strip = the rows right above the track, as wide as the track. Returns its place 0..1."""
    ph = track_h / 0.525
    r = 0.36 * ph
    h, w = strip.shape[:2]
    cy = h - 0.61 * ph
    pad = int(r * 1.5) + 2
    if cy - r < 1 or w < 4 * r:
        return None
    img = np.pad(strip[int(cy - r):int(cy + r) + 1].astype(np.int16), ((0, 0), (pad, pad), (0, 0)), mode="edge")
    mid = img.shape[0] // 2
    n = w

    def at(dx: float, dy: float) -> np.ndarray:
        """Colour at (x + dx r, middle + dy r) for every column x of the strip."""
        a, y = pad + int(round(dx * r)), int(round(mid + dy * r))
        return img[y, a:a + n]

    def lum(c: np.ndarray) -> np.ndarray:
        return c.sum(axis=1) / 3.0
    face = np.stack([at(-0.5, -0.4), at(0.5, -0.4), at(-0.6, 0.0), at(0.6, 0.0), at(-0.45, 0.2), at(0.45, 0.2)])
    med = np.median(face, axis=0)
    even = (np.abs(face - med).max(axis=2) <= 26).sum(axis=0) >= 5
    stem = np.stack([lum(at(0.0, -0.45)), lum(at(0.0, -0.2)), lum(at(0.0, 0.05))]).max(axis=0)
    fl = lum(med)
    color = med.max(axis=1) - med.min(axis=1)
    out = np.minimum(np.abs(at(-1.3, 0.0) - med).max(axis=1), np.abs(at(1.3, 0.0) - med).max(axis=1))
    rim = np.maximum(np.stack([lum(at(d, 0.0)) for d in (-0.92, -0.97, -1.02)]).min(axis=0),
                     np.stack([lum(at(d, 0.0)) for d in (0.92, 0.97, 1.02)]).min(axis=0))
    hit = even & (stem < 0.55 * fl) & (fl > 30) & (color > 35) & (out > 25) & (rim < 0.75 * fl)
    xs = np.flatnonzero(hit)
    if xs.size == 0:
        return _badge_edge(img, mid, pad, r, n)
    g = max(np.split(xs, np.flatnonzero(np.diff(xs) > 3) + 1), key=len)
    return float(0.5 * (g[0] + g[-1]) / max(1, n - 1))


def _badge_edge(img: np.ndarray, mid: int, pad: int, r: float, n: int) -> Optional[float]:
    """The blue (!) half behind the fish icon: go by the round edge that still shows."""
    red, green, blue = img[..., 0], img[..., 1], img[..., 2]
    m = (blue - green > 55) & (blue - red > 55) & (blue > 2 * green) & (blue > 2 * red)     # sky is paler
    m[:, :pad] = m[:, pad + n:] = False
    if m.sum() < 0.35 * r * r:
        return None
    cols = np.flatnonzero(m.sum(axis=0) >= 2)
    if cols.size == 0 or cols[-1] - cols[0] > 2.3 * r:            # one spot of its size, not a blue scene
        return None
    dy = np.arange(img.shape[0]) - mid
    rows = np.flatnonzero(np.abs(dy) <= 0.75 * r)
    face = 0.92 * r                                             # without the dark rim
    arc = np.sqrt(face * face - dy[rows].astype(np.float32) ** 2)
    m = m[rows]
    some = m.any(axis=1)
    if some.mean() < 0.7:
        return None
    left = np.where(some, m.argmax(axis=1), -9999) + arc
    right = np.where(some, m.shape[1] - 1 - m[:, ::-1].argmax(axis=1), -9999) - arc
    best, cx = 0.0, None
    for c in (left, right):                                     # where each row puts the middle
        x = float(np.median(c[some]))
        fit = float((np.abs(c - x) <= max(1.5, 0.09 * r)).mean())
        if fit > best:
            best, cx = fit, x
    if best < 0.7 or not 0 <= cx - pad < n:
        return None
    return float((cx - pad) / max(1, n - 1))
