"""
Learns a rod's reel from pictures of one catch  (FischMacro / elderclock).

First every reader Dexterity has gets a try: most reels can be read already. If none fits, the bar and the
fish are looked for by how they behave: the bar is a wide piece of the track that keeps its width while it
moves, the fish is a thin line that moves on its own. The result is a custom_rod profile (see customrod.py).
"""
from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import numpy as np

from . import customrod as CR
from .fit import REEL_Y
from .skins import TRACK_HALF
from .vision import SEARCH_Y0, ReelVision

NEED = 8                                    # pictures with a reel, at least
Hit = Tuple[float, float, float, Tuple[int, int]]        # bar left, right, fish (px), rows


class Learned:
    def __init__(self, mode: str, hits: list, profile: Optional[dict] = None) -> None:
        self.mode, self.hits, self.profile = mode, hits, profile
        self.found = sum(h is not None for h in hits)
        ix = [i for i, h in enumerate(hits) if h is not None]
        self.span = ix[-1] - ix[0] + 1 if ix else 0          # pictures from the first to the last hit

    @property
    def share(self) -> float:
        return self.found / self.span if self.span else 0.0

    @property
    def best(self) -> int:
        """A picture that shows it well: bar and fish apart from the ends, in the middle of the reel."""
        ix = [i for i, h in enumerate(self.hits) if h is not None]
        return ix[len(ix) // 2] if ix else 0


def readers() -> list:
    """(profile, new reader), the ones that say the most about the rod first."""
    from .engine import LEMON_MODE
    from .halibut import HalibutVision
    from .lemon import LemonVision
    from .pinion import PinionVision
    from .skins import SKINS, SkinVision
    from .stellar import STELLAR_MODE, StellarVision
    out: List[Tuple[str, Callable]] = [(m, lambda m=m: SkinVision(m)) for m in SKINS]
    return out + [(LEMON_MODE, LemonVision), (STELLAR_MODE, StellarVision), ("pinion", PinionVision),
                  ("auto", ReelVision), ("halibut_harpoon", HalibutVision)]


def _hits(vision, frames, W, H, own=False, fresh=True) -> list:
    x, out = ReelVision.search_region(W, H)[0], []
    sx, sy, sw, sh = vision.search_region(W, H)
    rx, ry, rw, rh = ReelVision.search_region(W, H)
    if (sx, sy) != (rx, ry):                             # this one looks at another part of the window
        if sx < rx or sy < ry:
            pad = max(0, rx - sx), max(0, ry - sy)
        else:
            pad = None
    else:
        pad = (0, 0)
    for img in frames:
        hit = None
        try:
            part, dx, dy = img, 0, 0
            if pad is None:
                part, dx, dy = img[sy - ry:, sx - rx:sx - rx + sw], sx - rx, sy - ry
            elif pad != (0, 0):
                part = np.pad(img, ((pad[1], 0), (pad[0], max(0, sx + sw - rx - rw)), (0, 0)))
                dx, dy = -pad[0], -pad[1]
            if fresh:
                vision.reset()
            r = vision.analyze(np.ascontiguousarray(part), W, H, sx if pad != (0, 0) else x)
            r = r[0] if isinstance(r, tuple) else r
            if r.present and r.track_cols and (not own or getattr(vision, "own", True)):
                a, b = r.track_cols
                q = lambda v: a + v * (b - a) + dx
                hit = q(r.det.bar_left), q(r.det.bar_right), q(r.det.fish_x), (r.track_rows[0] + dy, r.track_rows[1] + dy)
        except Exception:
            hit = None
        out.append(hit)
    return out


def _steady(hits, W: int, sure: bool = False) -> bool:
    """A bar that keeps its width and moves; scenery does neither. sure: this reader knows its own reel by its
    looks, so it need not have moved."""
    h = [q for q in hits if q is not None]
    if len(h) < NEED:
        return False
    w, c = np.array([q[1] - q[0] for q in h]), np.array([q[0] + q[1] for q in h]) / 2
    return bool(np.mean(np.abs(w - np.median(w)) < 0.02 * W) > 0.6 and (sure or c.std() > 0.004 * W))


def _alive(hits, W: int) -> bool:
    """The fish goes its own way: something that keeps its place on the bar is only drawn on it."""
    h = [q for q in hits if q is not None]
    if len(h) < 4:
        return False
    off = np.array([q[2] - (q[0] + q[1]) / 2 for q in h])
    return bool(np.percentile(off, 85) - np.percentile(off, 15) > 0.012 * W
                and np.median(np.abs(np.diff(off))) > 0.002 * W)              # scenery that slides by keeps its shape


def known(frames, W: int, H: int, stop: Callable = lambda: False) -> Optional[Learned]:
    """The reader that sees the reel in the most pictures, or None."""
    from .skins import SKINS
    few = frames[::max(1, len(frames) // 24)]
    tries = []
    for mode, make in readers():
        if stop():
            return None
        h = _hits(make(), few, W, H, own=mode in SKINS)
        tries.append((sum(q is not None for q in h), mode, make))
    top = max(t[0] for t in tries)
    if top < 3:
        return None
    for n, mode, make in tries:                         # nearly as good and simpler: that one
        if n >= max(3, 0.9 * top):
            if stop():
                return None
            both = [Learned(mode, _hits(make(), frames, W, H, own=mode in SKINS, fresh=q)) for q in (True, False)]
            both = [r for r in both if r.found >= NEED and r.share >= 0.6 and _steady(r.hits, W, mode != "auto")]
            if both:
                return max(both, key=lambda r: r.found)
    return None


# ------------------------------------------------------------------------------------------ colours
def _groups(px: np.ndarray, k: int) -> np.ndarray:
    """k typical colours (k-means, started from colours far apart)."""
    px = px[np.linspace(0, len(px) - 1, min(len(px), 6000)).astype(int)].astype(np.float32)
    c = [np.median(px, axis=0)]
    d = np.full(len(px), 1e9)
    for _ in range(k - 1):
        d = np.minimum(d, np.abs(px - c[-1]).max(axis=1))
        far = np.flatnonzero(d >= np.percentile(d, 98))
        c.append(px[far[len(far) // 2]])
    c = np.array(c)
    for _ in range(8):
        own = np.abs(px[:, None] - c[None]).max(axis=2).argmin(axis=1)
        for i in range(len(c)):
            if (own == i).any():
                c[i] = np.median(px[own == i], axis=0)
    return c


def _longest(row: np.ndarray, gap: int) -> Tuple[int, int]:
    """Longest stretch of True, small gaps allowed: (first, last + 1)."""
    ix = np.flatnonzero(row)
    if ix.size == 0:
        return 0, 0
    cut = np.flatnonzero(np.diff(ix) > gap)
    a, b = ix[np.r_[0, cut + 1]], ix[np.r_[cut, ix.size - 1]] + 1
    k = int((b - a).argmax())
    return int(a[k]), int(b[k])


def by_moving(frames, W: int, H: int, stop: Callable = lambda: False) -> Optional[Learned]:
    x0 = ReelVision.search_region(W, H)[0]
    cy, hh = int(REEL_Y * H) - int(SEARCH_Y0 * H), max(3, int(0.011 * H))
    a, b = int(W / 2 - 1.02 * TRACK_HALF * W) - x0, int(W / 2 + 1.02 * TRACK_HALF * W) - x0
    n = b - a
    few = frames[::max(1, len(frames) // 40)]
    P = np.stack([np.median(f[cy - hh:cy + hh + 1, a:b], axis=0) for f in few]).astype(np.int16)      # picture, column
    P = P[:, :: max(1, n // 400)]
    m = P.shape[1]
    cols = _groups(P.reshape(-1, 3), 10)
    own = np.abs(P[:, :, None] - cols[None, None]).max(axis=3).argmin(axis=2)
    near = [own == i for i in range(len(cols))]
    bars = []
    for i in range(len(cols)):
        for j in range(i, len(cols)):
            if stop():
                return None
            mask = near[i] | near[j]
            if i != j and min(near[i].mean(), near[j].mean()) < 0.02:
                continue
            r = np.array([_longest(q, int(0.03 * m)) for q in mask])
            w = r[:, 1] - r[:, 0]
            ok = (w > 0.10 * m) & (w < 0.80 * m)
            if ok.sum() < NEED:
                continue
            mid = float(np.median(w[ok]))
            ok &= np.abs(w - mid) < 0.09 * m
            if ok.sum() < NEED:
                continue
            c = r[ok].mean(axis=1)
            if c.std() < 0.02 * m:
                continue
            inside = np.mean([mask[t, r[t, 0]:r[t, 1]].mean() for t in np.flatnonzero(ok)])
            alone = np.mean([w[t] / max(1, mask[t].sum() + (1 - inside) * w[t]) for t in np.flatnonzero(ok)])
            bars.append((ok.mean() * inside * min(1.0, alone) - 0.03 * (i != j) - 0.5 * np.std(w[ok]) / m, i, j, r, ok))
    bars.sort(key=lambda q: -q[0])
    best = None
    step = n / m
    for _, i, j, r, ok in bars[:4]:
        if stop():
            return None
        bar = [[int(v) for v in cols[q]] for q in sorted({i, j})]
        # what is thin and neither bar nor track
        rest = np.array([(~(near[i] | near[j])[t]).sum() for t in range(len(few))])
        seen: List[list] = []                                # [colour, pictures]
        big = [q for q in range(len(cols)) if near[q].mean() > 0.12]
        for t in np.flatnonzero(ok & (rest > 0)):
            odd = ~np.isin(own[t], [i, j] + big)
            odd |= np.minimum.reduce([np.abs(P[t] - cols[q]).max(axis=1) for q in {i, j, *big}]) > 45
            ix = np.flatnonzero(odd)
            if ix.size == 0:
                continue
            for run in np.split(ix, np.flatnonzero(np.diff(ix) > 1) + 1):
                if len(run) * step > 0.012 * W:
                    continue
                c = P[t, run[len(run) // 2]]
                for s in seen:
                    if np.abs(s[0] - c).max() <= 30:
                        s[1].append(t)
                        break
                else:
                    seen.append([c, [t]])
        seen.sort(key=lambda s: -len(set(s[1])) + 0.5 * (len(s[1]) - len(set(s[1]))))
        t = int(np.flatnonzero(ok)[ok.sum() // 2])
        k = int(a + step * r[t].mean())
        y, h = CR.bar_rows(few[t], k, cy, H)
        if abs(y - REEL_Y) > 0.02:
            y, h = REEL_Y, 0.034
        for c, _ in seen[:4]:
            for tol in (18, 28, 40):
                if stop():
                    return None
                d = {"bar": bar, "fish": [[int(v) for v in c]], "y": float(y), "h": float(h), "tol": tol}
                sample = few[::max(1, len(few) // 12)]
                got = CR.test(d, sample, W, H)
                q = sum(v is not None for v in got) / len(sample)
                f = np.abs(P - np.array(d["fish"][0])).max(axis=2) <= tol
                f &= ~(near[i] | near[j])
                more = (np.diff(f.astype(np.int8), axis=1) > 0).sum(axis=1)[ok] - 1       # it is there once
                q -= 0.12 * min(3.0, float(np.maximum(0, more).mean())) + tol / 400
                if q > 0 and not _alive(got, W):
                    continue
                if best is None or q > best[0]:
                    best = q, d
    if best is None or best[0] < 0.2:
        return None
    res = Learned(CR.CUSTOM_MODE, CR.test(best[1], frames, W, H), best[1])
    return res if res.found >= NEED and res.share >= 0.6 and _steady(res.hits, W) and _alive(res.hits, W) else None


def by_hand(frames, W: int, H: int, bar: list, fish: list, rows, stop: Callable = lambda: False) -> Optional[Learned]:
    """The player clicked one spot of the bar and the fish: finds out how strict to be, and a striped bar's
    other colour."""
    few = frames[::max(1, len(frames) // 16)]
    c = int(rows[0] * H) - int(SEARCH_Y0 * H)
    a = int(W / 2 - TRACK_HALF * W) - ReelVision.search_region(W, H)[0]
    P = np.concatenate([f[c - 3:c + 4, a:a + int(2 * TRACK_HALF * W)].reshape(-1, 3)[::5] for f in few])
    more = [[int(v) for v in q] for q in _groups(P, 7)]
    best = None
    for extra in [None] + more:
        if extra is not None and (best and best[0] > 0.6 or min(np.abs(np.array(extra) - q).max() for q in bar + fish) < 25):
            continue
        for tol in (18, 28, 40, 55):
            if stop():
                return None
            d = CR.clean({"bar": bar + ([extra] if extra else []), "fish": fish, "y": rows[0], "h": rows[1], "tol": tol})
            got = CR.test(d, few, W, H)
            q = sum(v is not None for v in got) / len(few) - tol / 400 - 0.1 * (extra is not None)
            if best is None or q > best[0]:
                best = q, d
    if best is None or not CR.ready(best[1]):
        return None
    res = Learned(CR.CUSTOM_MODE, CR.test(best[1], frames, W, H), best[1])
    good = res.found >= NEED and res.share >= 0.6 and _steady(res.hits, W) and _alive(res.hits, W)
    return res if good else None


def learn(frames, W: int, H: int, stop: Callable = lambda: False) -> Optional[Learned]:
    if len(frames) < NEED:
        return None
    return known(frames, W, H, stop) or by_moving(frames, W, H, stop)
