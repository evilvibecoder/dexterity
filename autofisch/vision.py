"""
Color-agnostic reel minigame vision for Fisch  (FischMacro / elderclock).

Nothing here depends on what color the bar, the track or the world is. It uses the
minigame's *shape*, which every rod skin and every environment tint keeps:

  * Fish marker  - an opaque, flat-colored vertical pill that is ~0.058 x client height
                   tall and ~0.005 x width wide. It is drawn on top of everything and
                   crosses the track's top and bottom edges. A pixel column of the pill
                   is perfectly constant from top to bottom, while every other column
                   changes color where it crosses the track edges. Tints, flashes and
                   overlays keep a flat region flat, so this survives any color change.
  * Track        - a horizontal band centred on the pill (its height is ~0.51 x pill
                   height) and centred horizontally on the game window. Its ends are
                   found as the strongest symmetric pair of vertical edges.
  * Bar          - the single contiguous segment of the track whose color differs most
                   from the rest of the track (optimal two-cut segmentation of the
                   per-column colors). Any bar color works, as long as it differs from
                   the track.

Positions are returned normalized to the track: 0.0 = left end, 1.0 = right end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

from .detector import DetectionResult

# Geometry measured on the real game (2560x1369 client) - all as ratios, so they scale.
PILL_H_MIN = 0.050          # pill height / client height (real: 0.0585)
PILL_H_MAX = 0.068
PILL_W_MIN = 0.0016         # pill core width / client width
PILL_W_MAX = 0.0120
TRACK_H_PER_PILL = 0.525    # track edge-to-edge / pill height (42 / 80)
TRACK_W_PER_PILL = 12.9     # track width / pill height   (1034 / 80)
TRACK_W = 0.404             # track width / client width (775 px at 1920x1080, 1034 at 2560x1369)
CONST_TOL = 4               # max per-channel change between neighbouring rows for "flat"
BLACK = 14                  # scene this dark (mean of r, g, b): a see-through dark track can't be told from it
DIM = 90                    # dark scene: a track with a colour of its own may be hardly darker
CLEAR_BAR = 110             # bar this much brighter than the track: clear enough for the two cases above

# Where to look, relative to the game window (generous on purpose).
SEARCH_X0, SEARCH_X1 = 0.24, 0.76
SEARCH_Y0, SEARCH_Y1 = 0.66, 0.97
SMALL_W, SMALL_H = 1500, 860    # game windows below this: what can't be read is looked at again twice as large
PILL_CY_MIN, PILL_CY_MAX = 0.70, 0.93   # pill centre / client height (seen: 0.79 - 0.86)


def track_ratios(client_w: int, client_h: int) -> Tuple[float, ...]:
    """Track width / pill height to expect, likeliest first. The track grows with the window's width,
    the marker with its height: a maximized window has the usual ratio, full screen is 5 % off, 4:3 and
    ultrawide are far off."""
    r = TRACK_W * client_w / (0.0585 * max(1, client_h))
    off = 0.0 if (client_w, client_h) == (1920, 1080) else abs(r / TRACK_W_PER_PILL - 1)    # 1080p stays as in 1.3.1
    return (TRACK_W_PER_PILL,) if off < 0.03 else (TRACK_W_PER_PILL, r) if off < 0.08 else (r, TRACK_W_PER_PILL)


@dataclass
class Pill:
    x0: int        # first / last flat column (ROI coords)
    x1: int
    top: int       # first / last row of the flat run
    bot: int
    color: Tuple[int, int, int]
    score: float

    @property
    def cx(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def height(self) -> int:
        return self.bot - self.top + 1


@dataclass
class VisionResult:
    present: bool = False
    det: DetectionResult = field(default_factory=DetectionResult)
    pill: Optional[Pill] = None
    track_rows: Optional[Tuple[int, int]] = None      # ROI rows
    track_cols: Optional[Tuple[int, int]] = None      # ROI cols
    bar_px: Optional[Tuple[int, int]] = None           # ROI cols
    bar_contrast: float = 0.0
    edge_strength: float = 0.0
    track_mad: float = 0.0
    dark_ratio: float = 0.0
    edge_frac: float = 0.0
    ends_seen: float = 0.0        # how clearly the track's ends are there, not just expected there
    reason: str = ""


# ------------------------------------------------------------------------------------------
# Pill (fish marker) search
# ------------------------------------------------------------------------------------------
def _max3(d: np.ndarray) -> np.ndarray:
    """d.max(axis=-1) for a colour axis; much faster than numpy's reduce over 3 items."""
    return np.maximum(np.maximum(d[..., 0], d[..., 1]), d[..., 2])


def find_pills(img: np.ndarray, client_w: int, client_h: int,
               x_lo: int = 0, x_hi: Optional[int] = None) -> List[Pill]:
    """Find flat-colored vertical pills in an RGB uint8 image (rows x cols x 3)."""
    h, w = img.shape[:2]
    if x_hi is None:
        x_hi = w
    if h < 8 or x_hi - x_lo < 8:
        return []
    sub = img[:, x_lo:x_hi].astype(np.int16)
    # 3-tap horizontal box (x3) suppresses capture noise / dithering; a flat pill stays flat
    sm = sub.copy()
    sm[:, 1:-1] = sub[:, :-2] + sub[:, 1:-1] + sub[:, 2:]
    sm[:, 0] *= 3
    sm[:, -1] *= 3
    flat = _max3(np.abs(sm[1:] - sm[:-1])) <= 3 * CONST_TOL              # (h-1, ww)
    ww = flat.shape[1]
    min_run = max(6, int(client_h * PILL_H_MIN))
    max_run = int(client_h * PILL_H_MAX) + 2

    # collect every flat vertical run whose length fits a pill: (col, end_row, length)
    n_rows = flat.shape[0]
    cols = np.zeros((ww, n_rows + 2), np.int8)              # one row per column, padded with "not flat"
    cols[:, 1:-1] = flat.T
    step = cols[:, 1:] != cols[:, :-1]                      # True where a run starts / has ended
    where = np.flatnonzero(step)                            # start, end, start, end ... per column
    if where.size == 0:
        return []
    starts, ends_ = where[0::2], where[1::2]
    sl = ends_ - starts
    keep = (sl >= min_run) & (sl <= max_run)
    if not keep.any():
        return []
    sl = sl[keep]
    sc, se = np.divmod(ends_[keep], n_rows + 1)             # pixel rows [end-run, end]
    smid = np.clip(se - sl // 2, 0, h - 1)
    scol = sub[smid, sc]                                                  # (k, 3)

    # chain runs in neighbouring columns that line up and share a color
    groups = []          # each: [c0, c1, list_of_ends, list_of_lens, last_end, last_len, last_color]
    active = []
    i, k = 0, sc.size
    while i < k:
        c = sc[i]
        j = i
        while j < k and sc[j] == c:
            j += 1
        new_active = []
        for t in range(i, j):
            e, ln, col = int(se[t]), int(sl[t]), scol[t]
            match = None
            for g in active:
                if g[1] == c - 1 and abs(g[4] - e) <= 10 and abs(g[5] - ln) <= 12 \
                        and int(np.abs(g[6] - col).max()) <= 6:
                    match = g
                    break
            if match is None:
                match = [c, c, [], [], e, ln, col]
                groups.append(match)
            match[1] = c
            match[2].append(e)
            match[3].append(ln)
            match[4], match[5], match[6] = e, ln, col
            new_active.append(match)
        active = new_active
        i = j

    min_w = max(1, int(round(client_w * PILL_W_MIN)))
    max_w = max(min_w + 1, int(round(client_w * PILL_W_MAX)))
    pills: List[Pill] = []
    for g0, g1, ends, lens, _e, _l, _c in groups:
        gw = g1 - g0 + 1
        if gw < min_w or gw > max_w:
            continue
        mid = (g0 + g1) // 2
        length = int(np.median(lens))
        end = int(np.median(ends))
        top, bot = end - length, end
        if top < 0 or bot >= h:
            continue
        # pill proportions: ~12 x 80 px on the real game (core width / height ~ 0.08 - 0.16)
        if not (0.06 <= (gw + 2) / float(length) <= 0.25):   # +2: the 3-tap smoothing eats 1px per side
            continue
        ym = (top + bot) // 2
        color = sub[ym, mid]
        # Neighbour columns just outside the pill must look different from the pill ...
        side = max(3, gw // 2 + 2)
        xl, xr = g0 - side, g1 + side
        contrasts = []
        crossings = 0
        for xn in (xl, xr):
            if xn < 0 or xn >= ww:
                continue
            nb = sub[top:bot + 1, xn]
            contrasts.append(float(np.abs(nb - color).max(axis=1).mean()))
            # ... and should cross a horizontal structure (track / bar edges) within the pill rows
            nd = np.abs(nb[1:] - nb[:-1]).max(axis=1)
            if (nd > 6).sum() >= 2:
                crossings += 1
        if not contrasts:
            continue
        cmin = min(contrasts)
        if cmin < 10 and crossings == 0:
            continue
        if cmin < 6:
            continue
        score = gw * 0.2 + min(cmin, 80) / 8.0 + crossings * 2.0
        pills.append(Pill(x0=x_lo + g0, x1=x_lo + g1, top=top, bot=bot,
                          color=(int(color[0]), int(color[1]), int(color[2])), score=score))
    return pills


# ------------------------------------------------------------------------------------------
# Track + bar
# ------------------------------------------------------------------------------------------
def _row_edge_fraction(img: np.ndarray, y: int, c0: int, c1: int) -> float:
    """Fraction of columns with a horizontal edge between rows y-1 and y (contrast-adaptive)."""
    if y <= 1 or y >= img.shape[0] - 1 or c1 - c0 < 8:
        return 0.0
    a = img[y - 2, c0:c1].astype(np.int16)
    b = img[y + 1, c0:c1].astype(np.int16)
    d = _max3(np.abs(a - b))
    t = max(3.0, 0.45 * float(np.percentile(d, 90)))
    return float((d > t).mean())


def _row_edge_fraction_sharp(img: np.ndarray, y: int, c0: int, c1: int) -> float:
    """Like _row_edge_fraction but between adjacent rows y-1 and y (keeps close edges apart)."""
    if y <= 0 or y >= img.shape[0] or c1 - c0 < 8:
        return 0.0
    diff = img[y - 1, c0:c1].astype(np.int16) - img[y, c0:c1].astype(np.int16)
    d = _max3(np.abs(diff))
    t = max(3.0, 0.45 * float(np.percentile(d, 90)))
    # a real edge changes in ONE direction along the row; scene texture goes both ways
    s = diff.sum(axis=1)
    return float(max(((d > t) & (s > 0)).mean(), ((d > t) & (s < 0)).mean()))


def _column_profile(img: np.ndarray, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
    band = img[r0:r1, c0:c1]
    if band.shape[0] >= 5:
        k = band.shape[0]                                       # the median, by sorting (faster on uint8)
        srt = np.sort(band.reshape(k, -1).T, axis=1)            # contiguous runs of k values
        mid = srt[:, k // 2].astype(np.float32)
        if k % 2 == 0:
            mid = 0.5 * (mid + srt[:, k // 2 - 1])
        return mid.reshape(band.shape[1:]).astype(np.float32)   # (cols, 3)
    return band.mean(axis=0).astype(np.float32)


def _sq3(v: np.ndarray) -> np.ndarray:
    """(v ** 2).sum(axis=-1) for a colour axis, faster."""
    a, b, c = v[..., 0], v[..., 1], v[..., 2]
    return a * a + b * b + c * c


def _best_segment(prof: np.ndarray, min_len: int) -> Optional[Tuple[int, int, float, float]]:
    """Optimal single segment [a, b) whose color differs from the rest (two-cut fit).

    Returns (a, b, gain, contrast) or None. gain = fraction of variance explained.
    """
    n = prof.shape[0]
    if n < min_len + 2:
        return None
    s1 = np.concatenate([np.zeros((1, 3), np.float64), np.cumsum(prof, axis=0, dtype=np.float64)])
    s2 = np.concatenate([np.zeros((1,), np.float64),
                         np.cumsum((prof.astype(np.float64) ** 2).sum(axis=1))])
    tot1, tot2 = s1[-1], s2[-1]
    sse_all = tot2 - (tot1 ** 2).sum() / n
    if sse_all <= 1e-6:
        return None
    a = np.arange(n + 1)[:, None]
    b = np.arange(n + 1)[None, :]
    nb = (b - a).astype(np.float64)
    valid = nb >= min_len
    no = n - nb
    sb1 = s1[None, :, :] - s1[:, None, :]                     # (n+1, n+1, 3)
    sb2 = s2[None, :] - s2[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        sse_b = sb2 - _sq3(sb1) / np.where(nb > 0, nb, 1)
        so1 = tot1[None, None, :] - sb1
        so2 = tot2 - sb2
        sse_o = np.where(no > 0, so2 - _sq3(so1) / np.where(no > 0, no, 1), 0.0)
    cost = np.where(valid, sse_b + sse_o, np.inf)
    idx = int(np.argmin(cost))
    ia, ib = divmod(idx, n + 1)
    if not np.isfinite(cost[ia, ib]):
        return None
    gain = 1.0 - float(cost[ia, ib]) / float(sse_all)
    nbar = ib - ia
    mbar = sb1[ia, ib] / max(1, nbar)
    if n - nbar > 0:
        mout = (tot1 - sb1[ia, ib]) / (n - nbar)
        contrast = float(np.abs(mbar - mout).max())
    else:
        contrast = 999.0
    return ia, ib, gain, contrast


def _refine_edge(prof: np.ndarray, guess: int, radius: int) -> int:
    n = prof.shape[0]
    lo, hi = max(1, guess - radius), min(n - 1, guess + radius)
    if hi <= lo:
        return guess
    d = np.abs(prof[lo:hi + 1] - prof[lo - 1:hi]).max(axis=1)
    return int(lo + int(np.argmax(d)))


class ReelVision:
    """Stateful analyzer: give it each captured search-region frame."""

    def __init__(self, require_dark: bool = True, ratios: Optional[Tuple[float, ...]] = None) -> None:
        self.ratios = ratios                   # track width / marker height to try (auto scale)
        self.require_dark = require_dark       # Pinion's Aria has a light track
        self._big: Optional["ReelVision"] = None        # reads the doubled picture of a small window
        self.reset()

    def reset(self) -> None:
        self._rest = 0                         # frames until the next look at the doubled picture
        if self._big is not None:
            self._big.reset()
        self._lock_rows: Optional[Tuple[int, int]] = None    # pill rows while locked
        self._lock_cols: Optional[Tuple[int, int]] = None    # track cols while locked
        self._last_pill_cx: Optional[float] = None
        self._track_cache = None
        self._miss = 0
        self._client_h = 1
        self._region_y = 0
        self._row_off = 0
        self._ratio: Optional[float] = None      # track width / pill height, once a reel was read

    # The capture region for a given game window: (left, top, width, height) in client px.
    @staticmethod
    def search_region(client_w: int, client_h: int) -> Tuple[int, int, int, int]:
        x0, x1 = int(client_w * SEARCH_X0), int(client_w * SEARCH_X1)
        half = int(client_h * 0.42)             # 4:3 windows: the track is wider than 52 %
        x0, x1 = max(0, min(x0, client_w // 2 - half)), min(client_w, max(x1, client_w // 2 + half))
        y0, y1 = int(client_h * SEARCH_Y0), int(client_h * SEARCH_Y1)
        return x0, y0, x1 - x0, y1 - y0

    def lock_band(self, client_h: int) -> Optional[Tuple[int, int]]:
        """Rows of the search region worth capturing while locked (pill +- margin and the
        progress bar below the track), or None when not locked."""
        if self._lock_rows is None:
            return None
        ph = self._lock_rows[1] - self._lock_rows[0]
        top = self._lock_rows[0] - int(client_h * 0.025)
        bot = self._lock_rows[1] + int(ph * 0.75) + int(client_h * 0.02)
        return max(0, top), bot

    def analyze(self, img: np.ndarray, client_w: int, client_h: int,
                region_x: int, row_off: int = 0) -> VisionResult:
        """img = RGB uint8 capture of search_region(); region_x = its left edge in client px."""
        r = self._plain_look(img, client_w, client_h, region_x, row_off)
        if r.present or (client_w >= SMALL_W and client_h >= SMALL_H) or min(img.shape[:2]) < 8:
            return r
        # Small window: the marker is only 4 - 6 px wide and blurred, too thin for the tests above.
        # That look is slow, so while there is nothing to see it is done every third time only.
        if self._rest > 0:
            self._rest -= 1
            return r
        if self._big is None:
            self._big = ReelVision(self.require_dark, self.ratios)
        big = np.asarray(Image.fromarray(img).resize((2 * img.shape[1], 2 * img.shape[0]), Image.BILINEAR))
        b = self._big._plain_look(big, 2 * client_w, 2 * client_h, 2 * region_x, 2 * row_off)
        if not b.present:
            self._rest = 2
            return r
        p = b.pill
        b.pill = Pill(p.x0 // 2, p.x1 // 2, p.top // 2, p.bot // 2, p.color, p.score)
        b.track_rows, b.track_cols, b.bar_px = (tuple(v // 2 for v in q) for q in (b.track_rows, b.track_cols, b.bar_px))
        self.hold(b, row_off)
        self._lock_rows, self._lock_cols = (b.pill.top + row_off, b.pill.bot + row_off), b.track_cols
        return b

    def _plain_look(self, img: np.ndarray, client_w: int, client_h: int, region_x: int, row_off: int) -> VisionResult:
        h, w = img.shape[:2]
        center_x = client_w / 2.0 - region_x                 # window centre in ROI coords
        self._client_h = client_h
        self._region_y = int(client_h * SEARCH_Y0) + row_off
        self._row_off = row_off

        # ---- 1. pill candidates (restricted to the locked band when we have one)
        r_lo, r_hi = 0, h
        if self._lock_rows is not None:
            pad = int(client_h * 0.02)
            r_lo = max(0, self._lock_rows[0] - row_off - pad)
            r_hi = min(h, self._lock_rows[1] - row_off + pad + 1)
        x_lo, x_hi = 0, w
        if self._lock_cols is not None:
            x_lo = max(0, self._lock_cols[0] - 6)
            x_hi = min(w, self._lock_cols[1] + 7)
        pills = find_pills(img[r_lo:r_hi], client_w, client_h, x_lo, x_hi)
        for p in pills:
            p.top += r_lo
            p.bot += r_lo
        if self._last_pill_cx is not None:
            pills.sort(key=lambda p: abs(p.cx - self._last_pill_cx))
        else:
            pills.sort(key=lambda p: -p.score)

        last = VisionResult(reason="no fish marker")
        for p in pills[:6]:
            if self._ratio:
                r = self._try_pill(img, p, center_x, self._ratio)
            else:
                qs = self.ratios or track_ratios(client_w, client_h)
                got = [(self._try_pill(img, p, center_x, q), q) for q in qs]
                close = len(qs) == 2 and qs[0] == TRACK_W_PER_PILL       # the other one only if its ends are really there
                r, ratio = max(got, key=lambda g: (g[0].present, g[0].ends_seen >= 999 if close else g[0].ends_seen))
                if r.present and (r.ends_seen >= 999 or len(got) == 1):
                    self._ratio = ratio
            if r.present:
                self._track_cache = (p.top + row_off, p.bot + row_off, r.track_rows[0] + row_off,
                                     r.track_rows[1] + row_off, r.edge_strength)
                self._lock_rows = (p.top + row_off, p.bot + row_off)
                self._lock_cols = r.track_cols
                self._last_pill_cx = p.cx
                self._miss = 0
                return r
            last = r
        self._on_miss()
        return last

    def _try_pill(self, img: np.ndarray, pill: Pill, center_x: float,
                  ratio: float = TRACK_W_PER_PILL) -> VisionResult:
        res = VisionResult(pill=pill)
        h, w = img.shape[:2]
        ph = pill.height
        cy_rel = (self._region_y + 0.5 * (pill.top + pill.bot)) / float(self._client_h)
        if not (PILL_CY_MIN <= cy_rel <= PILL_CY_MAX):
            res.reason = "marker at wrong height"
            return res
        cy = 0.5 * (pill.top + pill.bot) + 0.01 * ph
        half_t = 0.5 * TRACK_H_PER_PILL * ph
        exp_hw = 0.5 * ratio * ph
        sc0 = int(max(0, center_x - exp_hw * 0.95))
        sc1 = int(min(w, center_x + exp_hw * 0.95))
        if sc1 - sc0 < 20 or not (center_x - exp_hw * 1.05 <= pill.cx <= center_x + exp_hw * 1.05):
            res.reason = "marker outside track area"
            return res

        # ---- 2. track rows = strongest horizontal edges near the expected rows
        # The bar sticks out ~0.08*ph beyond the track, so near each expected track edge
        # there can be two edges (bar outside, track inside): take the innermost one.
        def edge_runs(lo: int, hi: int):
            ys = list(range(lo, hi + 1))
            fs = [_row_edge_fraction_sharp(img, y, sc0, sc1) for y in ys]
            fmax = max(fs) if fs else 0.0
            thr = max(0.10, 0.35 * fmax)      # a wide bar hides most of the track edge
            runs, cur = [], []
            for y, f in zip(ys, fs):
                if f >= thr:
                    cur.append((y, f))
                elif cur:
                    runs.append(cur)
                    cur = []
            if cur:
                runs.append(cur)
            return [(int(round(sum(y for y, _ in r) / len(r))), max(f for _, f in r)) for r in runs]

        span_out = max(3, int(round(0.12 * ph)))
        span_in = max(2, int(round(0.06 * ph)))
        cached = self._track_cache
        ro = self._row_off
        if cached is not None and abs(cached[0] - ro - pill.top) <= 1 and abs(cached[1] - ro - pill.bot) <= 1:
            ty0, ty1, f0, f1 = cached[2] - ro, cached[3] - ro, cached[4], cached[4]
        else:
            et = int(round(cy - half_t))
            eb = int(round(cy + half_t)) + 1
            top_runs = edge_runs(et - span_out, et + span_in)
            bot_runs = edge_runs(eb - span_in, eb + span_out)
            if not top_runs or not bot_runs:
                res.reason = "no track around marker"
                return res
            # pick the edge pair whose spacing best matches the track height (the bar is
            # ~0.17*ph taller, so its edges lose); ties go to the stronger pair
            exp_h = TRACK_H_PER_PILL * ph
            best = None
            for yt, ft in top_runs:
                for ybb, fb in bot_runs:
                    sc = abs((ybb - yt) - exp_h) - 2.0 * min(ft, fb)
                    if best is None or sc < best[0]:
                        best = (sc, yt, ft, ybb, fb)
            _, ty0, f0, yb, f1 = best
            ty1 = yb - 1
        # pitch black all around: only the bar's own edges show, and it is taller than the track
        rows = [y for y in (pill.top - 3, pill.top - 2, pill.bot + 2, pill.bot + 3) if 0 <= y < h]
        black = bool(rows) and float(np.median(img[rows, sc0:sc1].mean(axis=2))) < BLACK
        # (half of it dark is enough: one of the two edges is then the bar's)
        if ty1 + 1 - ty0 > TRACK_H_PER_PILL * ph + (0.04 * ph if black else max(4.0, 0.06 * ph)):
            ty0, ty1 = int(round(cy - half_t)), int(round(cy + half_t))
        elif cached is None:                                  # one edge where it should be, the other the bar's
            e0, e1 = int(round(cy - half_t)), int(round(cy + half_t))
            far, near = max(3.0, 0.05 * ph), max(1.0, 0.03 * ph)
            if e0 - ty0 >= far and abs(ty1 - e1) <= near:
                ty0 = e0
            elif ty1 - e1 >= far and abs(ty0 - e0) <= near:
                ty1 = e1
        res.edge_strength = min(f0, f1)
        if min(f0, f1) < 0.10 or ty1 - ty0 < 4:
            res.reason = "no track around marker"
            return res
        if not (pill.top < ty0 and pill.bot > ty1):
            res.reason = "marker does not cross track"
            return res
        # the marker sticks out equally above and below the track
        if abs((ty0 - pill.top) - (pill.bot - ty1)) > max(4.0, 0.12 * ph):
            res.reason = "marker not centred on track"
            return res
        res.track_rows = (ty0, ty1)

        # ---- 3. track ends
        inset = max(1, int((ty1 - ty0) * 0.25))
        r0, r1 = ty0 + inset, ty1 - inset + 1
        full = _column_profile(img, r0, r1, 0, w)
        I = img.astype(np.int16)
        # outside (just above / below) vs inside rows, per column
        o_off = max(2, int(round(0.035 * ph)))
        i_off = max(1, int(round(0.025 * ph)))
        ya, yb2 = max(0, ty0 - o_off), min(h - 1, ty1 + o_off)
        ya2, yb3 = max(0, ya - 1), min(h - 1, yb2 + 1)
        top_d = np.maximum(np.abs(I[ya] - I[min(h - 1, ty0 + i_off)]).max(axis=1),
                           np.abs(I[ya2] - I[min(h - 1, ty0 + i_off + 1)]).max(axis=1))
        bot_d = np.maximum(np.abs(I[yb2] - I[max(0, ty1 - i_off)]).max(axis=1),
                           np.abs(I[yb3] - I[max(0, ty1 - i_off - 1)]).max(axis=1))
        grad_v = np.zeros(w, np.float32)
        grad_v[2:-2] = np.abs(full[4:] - full[:-4]).max(axis=1)
        if self._lock_cols is not None:
            tx0, tx1 = self._lock_cols
        else:
            # contrast-adaptive threshold from the typical track-vs-outside difference
            mid = slice(int(max(0, center_x - exp_hw * 0.9)), int(min(w, center_x + exp_hw * 0.9)))
            t_e = max(3.0, 0.35 * float(np.percentile(np.minimum(top_d[mid], bot_d[mid]), 50)))
            he = (top_d > t_e) & (bot_d > t_e)
            hw_lo, hw_hi = int(exp_hw * 0.85), int(exp_hw * 1.15)
            run_need = max(6, int(ph * 0.25))

            def scan(direction: int) -> Optional[int]:
                for hw in range(hw_hi, hw_lo - 1, -1):
                    x = int(round(center_x + direction * hw))
                    xs = x - direction * np.arange(run_need)
                    if xs.min() < 0 or xs.max() >= w:
                        continue
                    if he[xs].all():
                        return hw
                return None
            cand = [v for v in (scan(-1), scan(1))
                    if v is not None and abs(v - exp_hw) <= 0.035 * exp_hw]
            res.ends_seen = 999.0 if cand else 0.0
            if cand:
                hw_use = max(cand)
            else:
                # strongest symmetric pair of vertical edges within +-3.5% of the expected width
                best_e, hw_use = -1.0, exp_hw
                for hw in range(int(exp_hw * 0.965), int(exp_hw * 1.035) + 1):
                    xl, xr = int(round(center_x - hw)), int(round(center_x + hw))
                    if xl < 3 or xr > w - 4:
                        continue
                    e = float(grad_v[xl - 1:xl + 2].max() + grad_v[xr - 1:xr + 2].max())
                    if e > best_e:
                        best_e, hw_use = e, hw
                res.ends_seen = best_e
                if black and best_e < 12:                # no ends to be seen either
                    hw_use = exp_hw
            # a fish parked at the very end hides that track end: the track reaches past it
            hw_use = max(hw_use, min(abs(pill.cx - center_x) + 0.5 * (pill.x1 - pill.x0), exp_hw * 1.05))
            tx0 = int(round(center_x - hw_use))
            tx1 = int(round(center_x + hw_use))
        tx0, tx1 = max(0, tx0), min(w - 1, tx1)
        if tx1 - tx0 < 20 or not (tx0 - 3 <= pill.cx <= tx1 + 3):
            res.reason = "track too short"
            return res
        res.track_cols = (tx0, tx1)

        # ---- 4. bar: two-cut segmentation of the track's per-column color
        prof = full[tx0:tx1 + 1].copy()
        n = prof.shape[0]
        p0 = max(0, pill.x0 - tx0 - 3)
        p1 = min(n - 1, pill.x1 - tx0 + 3)
        if p1 >= p0:
            left = prof[p0 - 1] if p0 > 0 else prof[min(n - 1, p1 + 1)]
            right = prof[p1 + 1] if p1 + 1 < n else left
            t = np.linspace(0.0, 1.0, p1 - p0 + 1, dtype=np.float32)[:, None]
            prof[p0:p1 + 1] = left[None, :] * (1 - t) + right[None, :] * t
        step = max(1, n // 160)
        coarse = prof[: (n // step) * step].reshape(-1, step, 3).mean(axis=1)
        seg = _best_segment(coarse, max(2, int(0.035 * coarse.shape[0])))
        if seg is None:
            res.reason = "no bar"
            return res
        a, b, gain, contrast = seg
        res.bar_contrast = contrast
        if gain < 0.45 or contrast < 10:
            res.reason = "no bar (flat track)"
            return res
        ba = _refine_edge(prof, a * step, step + 2) if a > 0 else 0
        bb = _refine_edge(prof, b * step, step + 2) if b < coarse.shape[0] else n
        # A bar parked against one end makes "segment" and "the rest" interchangeable.
        # The track shows its horizontal edges; the bar (which sticks out) does not.
        near_l, near_r = ba <= 0.03 * n, bb >= 0.97 * n
        if near_l != near_r:
            edge_amt = np.minimum(top_d, bot_d)[tx0:tx1 + 1].astype(np.float32)
            mask = np.ones(n, bool)
            mask[max(0, p0 - 2):p1 + 3] = False
            seg = np.zeros(n, bool)
            seg[ba:bb] = True
            other = np.zeros(n, bool)
            if near_l:
                other[bb:] = True
            else:
                other[:ba] = True
            sm, om = seg & mask, other & mask
            if black:                                            # nothing but the bar is bright there
                if prof[seg].mean() < prof[other].mean():
                    ba, bb = (bb, n) if near_l else (0, ba)
            elif sm.sum() >= 3 and om.sum() >= 3:
                if float(edge_amt[sm].mean()) > float(edge_amt[om].mean()):
                    # the "segment" has the track's edges -> the bar is the other piece
                    ba, bb = (bb, n) if near_l else (0, ba)
        if bb - ba < 0.03 * n:
            res.reason = "bar too small"
            return res
        if bb - ba > 0.85 * n:
            res.reason = "bar too big"
            return res
        bl_px, br_px = tx0 + ba, tx0 + bb - 1
        res.bar_px = (bl_px, br_px)

        # ---- 5. validation (kills look-alikes such as text, fish models, signs)
        # 5a. uncovered track columns must show both horizontal track edges
        cols = np.ones(w, bool)
        cols[:tx0 + 2] = False
        cols[tx1 - 1:] = False
        cols[max(0, bl_px - 4):br_px + 5] = False
        cols[max(0, pill.x0 - 4):pill.x1 + 5] = False
        if cols.sum() >= max(8, 0.06 * (tx1 - tx0)):
            # every 3rd column is plenty for these medians (3x cheaper on slow PCs)
            cidx = np.nonzero(cols)[0][::3]
            inside = I[r0:r1][:, cidx]
            out_rows = [y for y in (ty0 - o_off - 1, ty0 - o_off, ty1 + o_off, ty1 + o_off + 1)
                        if 0 <= y < h]
            outside = I[out_rows][:, cidx]
            ts = float(np.abs(np.median(inside, axis=(0, 1)) - np.median(outside, axis=(0, 1))).max())
            # the track is a see-through dark strip: it always darkens what is behind it
            lin = float(np.median(inside.mean(axis=2)))
            lout = float(np.median(outside.mean(axis=2)))
            res.dark_ratio = lin / max(1.0, lout)
            # real game: inside/outside brightness is 0.27-0.36 everywhere (even in flashes)
            barc = float(np.median(prof[ba + 2:max(ba + 3, bb - 2)].mean(axis=1)))
            clear = barc - lin >= CLEAR_BAR
            if clear and lout < BLACK:
                pass                                     # nothing left to compare the track with
            elif self.require_dark and not (lin <= 0.62 * lout and lout - lin >= 3) \
                    and not (clear and lout < DIM and lin <= 0.9 * lout and ts >= 8):
                res.reason = "track not darker than scene"
                return res
            if not self.require_dark and ts < 12:
                res.reason = "track blends into scene"
                return res
            t_e = max(3.0, 0.35 * ts)
            frac = float(((top_d[cols] > t_e) & (bot_d[cols] > t_e)).mean())
            if frac < 0.5 and clear:
                # black gaps behind the reel can't show its edges: only the rest of the ground counts
                lit = cols & (I[out_rows].mean(axis=(0, 2)) >= BLACK)
                if lit.sum() >= max(12, 0.1 * (tx1 - tx0)):
                    shade = I[out_rows][:, lit].mean(axis=(0, 2)) - I[r0:r1][:, lit].mean(axis=(0, 2))
                    t_l = np.maximum(3.0, 0.35 * shade)
                    frac = float(((top_d[lit] > t_l) & (bot_d[lit] > t_l) & (shade >= 3)).mean())
            res.edge_frac = frac
            if frac < 0.5 and not (clear and lout < BLACK):
                res.reason = f"track edges weak ({frac:.2f})"
                return res
        # 5b. bar side edges must run the full track height (unless at a track end)
        t_b = max(6.0, 0.35 * contrast)
        for xe, inner in ((bl_px, 1), (br_px, -1)):
            if (inner == 1 and xe <= tx0 + 3) or (inner == -1 and xe >= tx1 - 3):
                continue
            xi, xo = xe + inner * 3, xe - inner * 4
            if not (0 <= xi < w and 0 <= xo < w):
                continue
            if pill.x0 - 6 <= xe <= pill.x1 + 6:
                continue
            col_d = np.abs(I[ty0:ty1 + 1, xi] - I[ty0:ty1 + 1, xo]).max(axis=1)
            if float((col_d > t_b).mean()) < 0.7:
                res.reason = "bar edge not vertical"
                return res

        # 5b2. the uncovered track is fairly even compared with the bar contrast
        ucols = np.ones(n, bool)
        ucols[max(0, ba - 4):bb + 4] = False
        ucols[max(0, p0 - 2):p1 + 3] = False
        ucols[:3] = False
        ucols[-3:] = False
        res.track_mad = 0.0
        if ucols.sum() >= 8:
            up = prof[ucols]
            res.track_mad = float(np.median(np.abs(up - np.median(up, axis=0)).max(axis=1)))
            if res.track_mad > max(4.0, 0.10 * contrast) and 0.2 < res.dark_ratio <= 0.5 and res.edge_frac >= 0.6:
                # it is see-through: half over sand and half over dark wood it has two tones, as the ground has
                ys = [y for y in (ty0 - o_off - 1, ty0 - o_off, ty1 + o_off, ty1 + o_off + 1) if 0 <= y < h]
                ground = I[ys][:, tx0:tx1 + 1].mean(axis=0)[ucols]
                rest = up - res.dark_ratio * ground
                res.track_mad = float(np.median(np.abs(rest - np.median(rest, axis=0)).max(axis=1)))
            if res.track_mad > max(4.0, 0.10 * contrast):
                res.reason = "track not even"
                return res

        # 5c. the bar sticks out a little above and below the track (any bar color)
        bcols = np.zeros(w, bool)
        bcols[bl_px + 3:br_px - 2] = True
        bcols[max(0, pill.x0 - 5):pill.x1 + 6] = False
        if bcols.sum() >= 6:
            pin, pout = max(1, int(round(0.03 * ph))), max(4, int(round(0.14 * ph)))
            votes = []
            for edge_y, sgn, inner_y in ((ty0, -1, ty0 + pin), (ty1, 1, ty1 - pin)):
                yi, yo = edge_y + sgn * pin, edge_y + sgn * pout
                if not (0 <= yo < h and 0 <= yi < h):
                    continue
                prot = I[yi][bcols]
                d_in = np.abs(prot - I[inner_y][bcols]).max(axis=1)
                d_out = np.abs(prot - I[yo][bcols]).max(axis=1)
                votes.append(float((d_in < d_out).mean()))
            if votes and min(votes) < 0.5:
                res.reason = "bar shape wrong"
                return res

        # ---- 6. publish (normalized to the track)
        span = float(tx1 - tx0)
        d = res.det
        d.fish_detected = True
        d.fish_x = float(np.clip((pill.cx - tx0) / span, 0.0, 1.0))
        d.fish_confidence = float(min(1.0, 0.55 + res.edge_strength))
        bl = float(np.clip((bl_px - tx0) / span, 0.0, 1.0))
        br = float(np.clip((br_px + 1 - tx0) / span, 0.0, 1.0))
        d.bar_detected = True
        d.bar_left, d.bar_right = bl, br
        d.bar_center = 0.5 * (bl + br)
        d.bar_width = br - bl
        d.active = True
        res.present = True
        return res

    def hold(self, r: VisionResult, row_off: int = 0) -> None:
        """SteadyReel still sees the reel: keep the lock although this frame could not be proven."""
        self._miss = 0
        self._last_pill_cx = r.pill.cx
        if self._lock_rows is None:
            self._lock_rows = (r.pill.top + row_off, r.pill.bot + row_off)
            self._lock_cols = r.track_cols

    def _on_miss(self) -> None:
        self._miss += 1
        if self._miss >= 6:          # forget the lock after a few empty frames
            self._lock_rows = None
            self._lock_cols = None
            self._last_pill_cx = None
            self._track_cache = None
            self._ratio = None
