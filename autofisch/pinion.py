"""
Pinion's Aria support (FischMacro / elderclock) - BETA.

Pinion's Aria has its own reel minigame (Fisch wiki, Fischipedia):
  * notes fall onto the track every 2 s, speeding up to every 1 s;
  * a note is caught when it lands inside your bar (+progress, +control, slower fish),
    a missed note costs progress and makes the fish faster;
  * 7 notes in a row -> "Resonance" (the fish follows your bar).
Look of the minigame (as measured by other open macros from real footage): the usual dark
track, a bar with a cyan outline, a white bird icon above the track marking the fish, and
lavender notes falling from above the track.

PinionVision finds the track by its own shape (like ReelVision), the bar by its cyan outline
(falling back to the color-agnostic two-cut segmentation), the fish by the bird icon and
the notes in the band above the track. NoteTracker turns note sightings into landing times
and picks where the bar must be.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from .detector import DetectionResult
from .vision import (SEARCH_X0, SEARCH_X1, SEARCH_Y0, SEARCH_Y1, ReelVision, VisionResult)

TRACK_H = 0.0305          # track height / client height (42 / 1369)
TRACK_HALF_W = 0.202      # track half width / client width
NOTE_BAND = 0.60          # how far above the track notes can be (client heights)
NOTE_BLIND = 0.06         # notes can't be seen this close above the track (client heights)
NOTE_COAST = 0.15         # keep a falling note this long without seeing it (seconds)
CLICK_LAG = 0.060         # click -> bar reacts on screen (median of 420 clicks in real recordings)
PIN_Y0, PIN_Y1 = 0.22, 0.97     # capture rows (client height fractions)


class PinionVision:
    """Pinion's Aria minigame: light lavender track, translucent bar that sticks out a few
    pixels above and below the track, a vivid vertical marker line (cyan->violet) that runs
    well past the track on both sides, and notes falling from above."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._rows = None          # last track rows (in full-capture coordinates)
        self._fails = 0

    def lock_band(self, client_h: int, with_notes: bool = True):
        """Rows of the full capture worth grabbing once the track is known (None = grab all)."""
        if self._rows is None:
            return None
        ty0, ty1 = self._rows
        th = ty1 - ty0 + 1
        top = ty0 - (int(NOTE_BAND * client_h) + 4 if with_notes else int(0.03 * client_h))
        return max(0, top), ty1 + int(2.2 * th)

    @staticmethod
    def bite_band(client_h: int):
        """While waiting for a bite only the lower part of the capture matters."""
        return max(0, int((SEARCH_Y0 - PIN_Y0) * client_h) - 8)

    @staticmethod
    def search_region(client_w: int, client_h: int) -> Tuple[int, int, int, int]:
        x0, x1 = int(client_w * SEARCH_X0), int(client_w * SEARCH_X1)
        y0, y1 = int(client_h * PIN_Y0), int(client_h * SEARCH_Y1)
        return x0, y0, x1 - x0, y1 - y0

    def _find_rows(self, img, cx, half, client_h, row_off=0):
        y_from = max(0, int((SEARCH_Y0 - PIN_Y0) * client_h) - 4 - row_off)
        strip = img[max(0, y_from):, max(0, cx - half):cx + half:3].astype(np.int16)
        lum = strip.sum(axis=2)
        mn = strip.min(axis=2)
        light = (mn >= 100) & (lum >= 385)        # track, or the bar on it (also when it turns red)
        frac = light.mean(axis=1)
        good = frac >= 0.75
        lo_h, hi_h = int(0.022 * client_h), int(0.042 * client_h)
        best = None
        y = 0
        n = good.size
        while y < n:
            if good[y]:
                e = y
                while e + 1 < n and good[e + 1]:
                    e += 1
                h = e - y + 1
                if lo_h <= h <= hi_h:
                    sc = float(frac[y:e + 1].mean())
                    if best is None or sc > best[2]:
                        best = (y, e, sc)
                y = e + 1
            else:
                y += 1
        if best is None:
            best = self._rows_by_edges(lum, lo_h, hi_h)   # glowing scene (Resonance etc.)
            if best is None:
                return None
        elif best[1] - best[0] + 1 > 1.1 * TRACK_H * client_h:
            best = self._trim_glow(lum, best, client_h)
        return best[0] + max(0, y_from), best[1] + max(0, y_from)

    @staticmethod
    def _trim_glow(lum, best, client_h):
        """Too tall: the track's glow on a bright scene (snow, sand) was counted as track.
        Keep the part between the two sharpest steps that are one track height apart."""
        y0, y1 = best[0], best[1]
        lo, hi = max(0, y0 - 3), min(lum.shape[0], y1 + 4)
        m = np.percentile(lum[lo:hi], 20, axis=1) / 3.0        # ignores the bar and the marker
        d = np.zeros(m.size)
        d[1:-1] = m[2:] - m[:-2]
        want = TRACK_H * client_h
        top = None
        for h in range(int(round(0.92 * want)), int(round(1.08 * want)) + 1):
            if m.size - h <= 1:
                break
            up, dn = d[1:m.size - h], -d[h:m.size - 1]
            sc = np.where(np.minimum(up, dn) >= 8, up + dn, 0)
            t = int(sc.argmax())
            if sc[t] > 0 and (top is None or sc[t] > top[0]):
                top = (sc[t], t + 1, t + h)
        return best if top is None else (lo + top[1], lo + top[2])

    @staticmethod
    def _rows_by_edges(lum, lo_h, hi_h):
        """Fallback: the track is a plateau with a sharp brightness step at its top and bottom,
        even when the area around it glows."""
        m = np.percentile(lum, 20, axis=1) / 3.0   # low percentile ignores the (wide) bar and marker
        n = m.size
        if n < hi_h + 6:
            return None
        up = np.zeros(n)
        dn = np.zeros(n)
        up[2:n - 1] = m[3:] - m[1:n - 2]          # rise entering row y
        dn[2:n - 1] = m[1:n - 2] - m[3:]          # fall after row y
        tops = np.flatnonzero(up >= 25)
        best = None
        for t in tops:
            lo, hi = t + lo_h - 1, min(n - 2, t + hi_h)
            if lo >= hi:
                continue
            seg = dn[lo:hi]
            b = lo + int(np.argmax(seg))
            if seg.max() < 25:
                continue
            plateau = m[t + 1:b]
            if plateau.size < 3 or plateau.std() > 12:
                continue
            sc = min(up[t], dn[b])
            if best is None or sc > best[2]:
                best = (int(t), int(b), float(sc))
        return best

    def analyze(self, img: np.ndarray, client_w: int, client_h: int, region_x: int, row_off: int = 0):
        res, notes = self._analyze(img, client_w, client_h, region_x, row_off)
        if res.present and res.track_rows is not None:
            self._rows = (res.track_rows[0] + row_off, res.track_rows[1] + row_off)
            self._fails = 0
        else:
            self._fails += 1
            if self._fails >= 8:
                self._rows = None
        return res, notes

    def notes_band(self, client_h: int):
        """Rows (full-capture coordinates) where notes fall, or None before the track is known."""
        g = getattr(self, "_geom", None)
        if g is None or self._rows is None:
            return None
        ty0 = g[0]
        top, bot = max(0, ty0 - int(NOTE_BAND * client_h)), max(0, ty0 - int(0.05 * client_h))
        return (top, bot) if bot > top else None

    def detect_notes(self, img: np.ndarray, row_off: int, client_h: int):
        """Notes in a separate capture of notes_band() (same columns as the main capture)."""
        g = getattr(self, "_geom", None)
        if g is None:
            return []
        ty0, a, b, span, fish = g
        return self._scan_notes(img, row_off, ty0, a, b, span, fish, client_h)

    @staticmethod
    def _scan_notes(band_img, band_top, ty0, a, b, span, fish, client_h):
        notes = []
        band = band_img[::2, a:b + 1:2].astype(np.int16)
        if band.size == 0:
            return notes
        rr, gg, bb = band[..., 0], band[..., 1], band[..., 2]
        m = (bb > 215) & (gg > 165) & (bb >= rr) & ((bb - gg >= 8) | (rr > 200))
        if fish is not None:                       # the marker's bird sits right above the track
            fx = int(fish * span / 2)
            k = int(0.05 * span / 2)
            m[-int(0.04 * client_h / 2):, max(0, fx - k):fx + k + 1] = False
        # split the hits into separate blobs: by column, then by row, then by column again, so a
        # note above another one (or above/below bright scenery) is not merged with it
        cgap, rgap = max(2, int(0.01 * span / 2)), max(2, int(0.008 * client_h / 2))
        for s0, e0 in _groups(m.any(axis=0), cgap):
            for r0, r1 in _groups(m[:, s0:e0].any(axis=1), rgap):
                for c0, c1 in _groups(m[r0:r1, s0:e0].any(axis=0), cgap):
                    blob = m[r0:r1, s0 + c0:s0 + c1]
                    if blob.sum() < 6 or (c1 - c0) > 0.11 * span / 2:
                        continue
                    ys = np.flatnonzero(blob.any(axis=1))
                    bottom = band_top + (r0 + int(ys.max())) * 2
                    notes.append((((2 * s0 + c0 + c1) / 2) * 2 / span,
                                  max(0.0, (ty0 - bottom) / client_h)))
        return notes

    def _analyze(self, img: np.ndarray, client_w: int, client_h: int, region_x: int, row_off: int = 0):
        res = VisionResult()
        notes: List[Tuple[float, float]] = []
        H, W = img.shape[:2]
        cx = int(client_w / 2 - region_x)
        exp = 0.404 * client_w
        if not (0 < cx < W):
            res.reason = "bad region"
            return res, notes
        rows = self._find_rows(img, cx, int(0.17 * client_w), client_h, row_off)
        if rows is None:
            res.reason = "no light track"
            return res, notes
        ty0, ty1 = rows
        th = ty1 - ty0 + 1
        mid = img[(ty0 + ty1) // 2].astype(np.int16)
        ml = mid.sum(axis=1)
        inside = float(np.median(ml[max(0, cx - int(0.15 * client_w)):cx + int(0.15 * client_w)]))
        okm = ml >= 0.62 * inside
        a = cx
        while a > 0 and okm[a - 1]:
            a -= 1
        b = cx
        while b < W - 1 and okm[b + 1]:
            b += 1
        if not (0.85 * exp <= (b - a) <= 1.12 * exp):
            # fall back to the known geometry (track is centred and 0.404 W wide)
            a, b = int(cx - exp / 2), int(cx + exp / 2)
            if a < 0 or b >= W:
                res.reason = "track ends"
                return res, notes
        span = float(b - a)
        # ---- marker: vivid column running well above AND below the track
        o1, o2 = max(2, int(0.25 * th)), max(4, int(0.6 * th))
        if ty0 - o2 < 0 or ty1 + o2 >= H:
            res.reason = "track at edge"
            return res, notes
        def vivid(block):
            blk = block.astype(np.int16)
            bb = blk[..., 2]
            mn = blk.min(axis=2)
            return ((bb >= 230) & (bb - mn >= 45)).mean(axis=0)
        above = vivid(img[ty0 - o2:ty0 - o1, a:b + 1])
        below = vivid(img[ty1 + o1:ty1 + o2, a:b + 1])
        cand = np.flatnonzero(((above >= 0.5) & (below >= 0.25)) | ((above >= 0.25) & (below >= 0.5)))
        fish = None
        if cand.size:
            # take the tightest cluster
            groups = _groups(np.isin(np.arange(b - a + 1), cand), 3)
            g = max(groups, key=lambda t: (above[t[0]:t[1]].sum() + below[t[0]:t[1]].sum()))
            if g[1] - g[0] <= 0.03 * span:
                fish = ((g[0] + g[1] - 1) / 2.0) / span
        # ---- bar: bright just outside the track's top and bottom edges
        def bright_row(y, y_bg):
            r = img[y, a:b + 1].astype(np.int16)
            bg = img[y_bg, a:b + 1].astype(np.int16).sum(axis=1)
            s_ = r.sum(axis=1)
            # bright, and clearly brighter than the scene just beyond it (works on glowing scenes)
            return (s_ >= 375) & (r.min(axis=1) >= 95) & (s_ >= bg + 60)
        gap = max(10, int(0.3 * th))
        top = bright_row(max(0, ty0 - 3), max(0, ty0 - gap))
        bot = bright_row(min(H - 1, ty1 + 3), min(H - 1, ty1 + gap))
        barm = top & bot
        if fish is not None:
            k = int(0.015 * span) + 2
            fx = int(fish * span)
            barm[max(0, fx - k):fx + k + 1] = False
        gs = _groups(barm, max(3, int(0.03 * span), 2 * (int(0.015 * span) + 2) + 4))
        bar = None
        if gs:
            g = max(gs, key=lambda t: t[1] - t[0])
            w = (g[1] - g[0]) / span
            if 0.06 <= w <= 0.85:
                bar = (g[0] / span, (g[1] - 1) / span)
        res.track_rows = (ty0, ty1)
        res.track_cols = (a, b)
        if bar is None or fish is None:
            res.reason = "no bar" if bar is None else "no marker"
            return res, notes
        # if the marker sits inside the bar, the gap we cut out is part of the bar
        bl, br = bar
        d = res.det
        d.active = d.fish_detected = d.bar_detected = True
        d.fish_x = float(fish)
        d.bar_left, d.bar_right = float(bl), float(br)
        d.bar_center = (bl + br) / 2.0
        d.bar_width = br - bl
        d.fish_confidence = 1.0
        res.present = True
        # ---- notes falling in the band above the track
        self._geom = (ty0 + row_off, a, b, span, fish)
        n_top = max(0, ty0 - int(NOTE_BAND * client_h))
        n_bot = max(0, ty0 - int(0.05 * client_h))
        if n_bot > n_top:
            notes = self._scan_notes(img[n_top:n_bot], n_top, ty0, a, b, span, fish, client_h)
        return res, notes


def _groups(mask: np.ndarray, gap: int):
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    out = []
    s = p = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - p > gap:
            out.append((s, p + 1))
            s = i
        p = i
    out.append((s, p + 1))
    return out


class NoteTracker:
    """Tracks falling notes and decides where the bar centre must be."""

    def __init__(self) -> None:
        self.notes = []            # dicts: x, dist, speed, t
        self.speed = 0.65          # client heights per second (learned)
        self.caught = 0
        self.missed = 0

    def update(self, seen: List[Tuple[float, float]], now: float, bar: Optional[Tuple[float, float]],
               fish: Optional[float] = None):
        new, used = [], set()
        for x, dist in seen:
            best = None
            for i, o in enumerate(self.notes):
                gap = now - o["t"]
                off = abs(dist - (o["dist"] - self.speed * gap))      # vs where it should be by now
                if i in used or abs(o["x"] - x) >= 0.03 or o["dist"] < dist - 0.01 \
                        or off > 0.03 + 1.5 * self.speed * gap:
                    continue
                score = abs(o["x"] - x) + off
                if best is None or score < best[0]:
                    best = (score, i)
            if best is None:
                new.append({"x": x, "dist": dist, "t": now, "first": dist, "t0": now, "moving": False})
                continue
            used.add(best[1])
            o = self.notes[best[1]]
            if o["first"] - dist >= 0.006:
                o["moving"] = True                    # really falling (world objects don't move)
            if now - o["t0"] >= 0.08:                 # over its whole fall: repeated frames cancel out
                sp = (o["first"] - dist) / (now - o["t0"])
                if 0.05 < sp < 5.0:
                    self.speed = 0.85 * self.speed + 0.15 * sp
            o.update(x=0.7 * o["x"] + 0.3 * x, dist=dist, t=now)
            new.append(o)
        for i, o in enumerate(self.notes):
            if i in used or not o["moving"]:
                continue
            # not seen this time: still above the blind strip over the track -> a missed look, keep it
            if o["dist"] - self.speed * (now - o["t"]) > NOTE_BLIND:
                if now - o["t"] <= NOTE_COAST:
                    new.append(o)
            elif bar is not None:                     # reached the track = landed
                if bar[0] <= o["x"] <= bar[1]:
                    self.caught += 1
                else:
                    self.missed += 1
        self.notes = new

    def target(self, fish: float, bar_c: float, bar_w: float, now: float) -> Tuple[float, bool]:
        """Bar-centre target: follow the fish, but be under each note when it lands.
        Notes win: once a note is close enough that we must start moving, the bar goes to it
        (keeping the fish inside too when both fit)."""
        half = bar_w / 2.0
        margin = max(0.012, 0.25 * half)
        best = None
        for o in self.notes:
            if not o["moving"]:
                continue
            t_land = o["dist"] / max(0.05, self.speed) - (now - o["t"])
            if t_land < -0.05:
                continue
            travel = abs(o["x"] - bar_c) * 1.7 + 0.32           # time we need to get there
            if t_land <= travel + 1.0 and (best is None or t_land < best[0]):
                best = (t_land, o["x"])
        if best is None:
            return fish, False
        nx = best[1]
        # bar centres that keep the NOTE inside
        note_lo = max(half, nx - (half - margin))
        note_hi = min(1.0 - half, nx + (half - margin))
        if note_lo > note_hi:
            note_lo = note_hi = min(max(nx, half), 1.0 - half)
        # if the fish fits too, keep it in; otherwise the note wins
        slack = 0.03
        lo, hi = max(note_lo, fish - (half + slack)), min(note_hi, fish + (half + slack))
        if lo <= hi:
            return min(max(nx, lo), hi), True
        return min(max(nx, note_lo), note_hi), True
