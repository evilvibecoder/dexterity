"""
Cast power meter reader for perfect casts (FischMacro / elderclock).

While the mouse is held, Fisch shows a tall thin tube next to the character: a near-black
outline on both sides, a dark-grey empty part and a white fill that climbs from the bottom
(green tip at the top). Releasing when the fill is near the top gives "PERFECT!".

The tube is found by its two long, near-black vertical outlines a few pixels apart - that
shape doesn't depend on the world behind it.
"""

from __future__ import annotations

from typing import Optional, Tuple

import numpy as np


class CastMeter:
    def __init__(self) -> None:
        self.box: Optional[Tuple[int, int, int, int]] = None    # x_left, x_right, top, bottom
        self.tip: Optional[int] = None      # first row of the green tip, when find() needed it

    @staticmethod
    def region(client_w: int, client_h: int) -> Tuple[int, int, int, int]:
        x0, x1 = int(client_w * 0.25), int(client_w * 0.85)
        y0, y1 = int(client_h * 0.05), int(client_h * 0.90)
        return x0, y0, x1 - x0, y1 - y0

    @staticmethod
    def inside(xl: int, xr: int, skip: int) -> slice:
        """Columns inside the tube, `skip` px off the left outline. With the camera far out only
        2-3 px are left between the outlines: use all of them."""
        return slice(xl + 1, xr) if xr - xl <= 4 else slice(xl + skip, xr - 1)

    def find(self, img: np.ndarray, client_h: int) -> Optional[Tuple[int, int, int, int]]:
        """Locate the tube in an RGB capture of region(). Returns (xl, xr, top, bottom).

        Per row, the tube reads [near-black outline][brighter, even interior][near-black outline].
        Counting that pattern over rows finds the tube even on a dark (night) background,
        because the interior is always much brighter than the outline."""
        self.tip = None
        h, w = img.shape[:2]
        step = 2
        lum = img[::step].max(axis=2).astype(np.int16)                 # (h/2, w)
        black = lum <= 35
        black = black | np.concatenate([black[:, 1:], np.zeros((black.shape[0], 1), bool)], axis=1)
        gap_lo = max(3, int(client_h * 0.0022))    # tiny when the camera is zoomed out
        gap_hi = max(gap_lo + 3, int(client_h * 0.030))   # big when the camera is zoomed in
        best = None
        for g in range(gap_lo, gap_hi + 1, 2):     # outlines are widened by 1 px, so step 2 is enough
            if g >= w - 1:
                break
            a = black[:, :w - g]
            b = black[:, g:]
            s1, s2, s3 = lum[:, g // 3:w - g + g // 3], lum[:, g // 2:w - g + g // 2], \
                lum[:, (2 * g) // 3:w - g + (2 * g) // 3]
            lo = np.minimum(np.minimum(s1, s2), s3)
            hi = np.maximum(np.maximum(s1, s2), s3)
            pat = a & b & (lo >= 44) & (hi - lo <= 95)          # the fill is shaded left->right
            cnt = pat.sum(axis=0)
            x = int(np.argmax(cnt))
            if best is None or cnt[x] > best[0]:
                best = (int(cnt[x]), x, g, pat[:, x])
        if best is None:
            return None
        count, x, g, col = best
        if count * step < client_h * 0.06:
            return None
        rows = np.flatnonzero(col)
        # longest stretch of pattern rows (allow small breaks)
        runs, s0, prev = [], rows[0], rows[0]
        for r in rows[1:]:
            if r - prev > 4:
                runs.append((s0, prev))
                s0 = r
            prev = r
        runs.append((s0, prev))
        top, bot = max(runs, key=lambda t: t[1] - t[0])
        if (bot - top) * step < client_h * 0.06:
            return None
        x0, x1 = int(x), int(x + g)
        top, bot = int(top * step), int(bot * step + step)
        # The pattern can miss the empty (dark) part of the tube on dark backgrounds.
        # Extend along the outlines while the inside stays a bit brighter than them.
        full = img.max(axis=2).astype(np.int16)
        cm = (x0 + x1) // 2
        if g <= 4:                      # tiny tube: the widened outline can be 1 px off, and that counts
            part = full[top:bot]
            if x0 + 1 < x1 - 1 and np.median(part[:, x0]) > 35 >= np.median(part[:, x0 + 1]):
                x0 += 1
            if x1 + 1 < img.shape[1] and np.median(part[:, x1]) > 35 >= np.median(part[:, x1 + 1]):
                x1 += 1

        def ok(y: int) -> bool:
            ol = min(full[y, max(0, x0 - 1):x0 + 2].min(), 255)
            orr = min(full[y, max(0, x1 - 1):x1 + 2].min(), 255)
            inner = int(np.median(full[y, self.inside(x0, x1, 2)]))
            return ol <= 35 and orr <= 35 and inner >= max(ol, orr) + 10

        limit = int(client_h * 0.30)
        for direction in (-1, 1):
            y = top - 1 if direction < 0 else bot
            miss = 0
            last_ok = top if direction < 0 else bot - 1
            while 0 <= y < h and abs(y - (top if direction < 0 else bot)) < limit:
                if ok(y):
                    last_ok = y
                    miss = 0
                else:
                    miss += 1
                    if miss > 3:
                        break
                y += direction
            if direction < 0:
                top = last_ok
                # A fish name written across the tube interrupts its outline. The tube is always
                # ~20 x as tall as wide, so a shorter one goes on above the text.
                wide = x1 - x0 + 2
                tip = self._tip_row(img, x0, x1, top, max(0, bot - int(21.6 * wide))) \
                    if wide >= 12 and bot - top < 18.0 * wide else None
                if tip is not None:
                    # Its green tip is in sight: that is the real top. It is the foot that is cut off
                    # (catch picture over it), and going on would end in the name tag.
                    top = min(top, tip + int(1.2 * wide))
                    self.tip = tip
                elif bot - top < 18.0 * wide:
                    y, run = top - 4, 0
                    while y >= 0 and bot - y <= 21.6 * wide:
                        run = run + 1 if ok(y) else 0
                        if run >= 4:            # no stop here: there can be two lines of text
                            top = y
                        y -= 1
            else:
                bot = last_ok + 1
        self.box = (x0, x1, top, bot)
        return self.box

    def _tip_row(self, img: np.ndarray, xl: int, xr: int, top: int, high: int) -> Optional[int]:
        """First row of the green light tip above row `top` (None: not seen)."""
        if xl < 8 or xr + 8 >= img.shape[1] or top - high < 6:
            return None

        def green(part: np.ndarray) -> np.ndarray:
            mid = np.median(part.astype(np.int16), axis=1)
            return mid[:, 1] - np.maximum(mid[:, 0], mid[:, 2]) >= 35
        on = green(img[high:top, self.inside(xl, xr, 3)]) & ~green(img[high:top, xl - 7:xl - 2]) \
            & ~green(img[high:top, xr + 4:xr + 9])
        run = 0
        for i in range(len(on) - 1, -1, -1):        # from the tube upwards
            if on[i]:
                run += 1
            elif run >= 5:
                return high + i + 1
            else:
                run = 0
        return None

    def follow(self, img: np.ndarray) -> None:
        """find() saw nothing (text lies across the tube): the camera may still have slid it by a
        few pixels, so put the known box back on the two outlines."""
        xl, xr, top, bot = self.box
        dark = (img[max(0, top):bot].max(axis=2) <= 35).mean(axis=0)

        def score(d: int) -> float:
            return float(min(dark[xl + d], dark[xr + d])) if xl + d >= 0 and xr + d < len(dark) else 0.0
        d = max((0, -1, 1, -2, 2, -3, 3), key=score)
        if score(d) >= 0.5 and score(d) > score(0) + 0.25:
            self.box = (xl + d, xr + d, top, bot)

    # The top ~6 % of the tube is a see-through light tip without the black outline, so find()
    # stops below it.
    TIP = 0.062

    def full_height(self, img: np.ndarray) -> Tuple[float, bool]:
        """Height of the whole tube, tip included: (height, True when the tip itself was seen)."""
        xl, xr, top, bot = self.box
        if self.tip is not None:
            return float(bot - self.tip), False      # exact, but only for this cut-off box
        h = bot - top
        guess = h * (1.0 + self.TIP), False
        g = xr - xl
        ya = max(0, top - int(0.22 * h))              # text over the tube can hide more than the tip
        if xl - g < 0 or xr + g + 1 >= img.shape[1] or top - ya < 6:
            return guess
        lo = img[ya:top + 2].min(axis=2).astype(np.int16)
        inner = lo[:, self.inside(xl, xr, 3)]
        out = np.concatenate([lo[:, xl - g:xl - 2], lo[:, xr + 4:xr + g + 1]], axis=1)
        d = np.median(inner, axis=1) - np.median(out, axis=1)     # the tip only adds light
        flat = inner.max(axis=1) - inner.min(axis=1) <= 40
        fade = max(4, int(0.03 * h))
        # waves and lights above the tube can look like the tip too: it is only ~6 % of the tube
        wide = g + 2
        tallest = 1.10 * h if h >= 18.0 * wide else 23.0 * wide
        for i in range(2, len(d) - fade):
            if bot - (ya + i) > tallest:
                continue
            if d[i] >= 30 and flat[i] and abs(d[i - 2]) <= 14 and d[i + fade] <= d[i] - 20:
                return float(bot - (ya + i)), True
        return guess

    def fill_rows(self, img: np.ndarray) -> Optional[int]:
        """Height in pixels of the white fill of the tube in self.box."""
        f = self.fill(img)
        return None if f is None else int(round(f * (self.box[3] - self.box[2])))

    def fill(self, img: np.ndarray) -> Optional[float]:
        """Fill fraction 0..1 of the tube found by find() (same capture geometry)."""
        if self.box is None:
            return None
        xl, xr, top, bot = self.box
        if bot - top < 10 or xr - xl < 3:
            return None
        inner = img[top:bot, self.inside(xl, xr, 2)].astype(np.int16)
        if inner.size == 0:
            return None
        lum = np.median(inner.min(axis=2), axis=1)                     # per row
        bright = lum >= 150
        n = bright.shape[0]
        # contiguous bright run from the bottom (allow a couple of rows of anti-aliasing)
        k = 0
        miss = 0
        # Zoomed in, the tube reaches down into that banner: the foot of the fill is shaded below
        # 150. Go up through it while it is grey and only gets lighter; sharp steps end it.
        foot = n - 1
        mid = np.median(inner, axis=1)
        grey = mid.max(axis=1) - mid.min(axis=1) <= 45
        while foot >= 0 and not bright[foot] and lum[foot] >= 40 and grey[foot] \
                and lum[foot] >= lum[min(n - 1, foot + 3)] - 18:
            foot -= 1
        if not (foot >= 5 and (lum[foot - 5:foot + 1] >= 145).all()):
            foot = n - 1                        # that was no shaded fill
        for i in range(foot, -1, -1):
            if bright[i]:
                k = n - i
                miss = 0
            else:
                miss += 1
                if miss > 3:
                    break
        # the "You caught ..." banner lays a soft shadow over the meter: the fill gets greyer
        # row by row there, while its real end is one sharp step down to the empty part
        near = 3 if n >= 200 else 1             # small tube: the same shadow is a few rows high
        i = n - 1 - k
        while k >= 8 and i >= 0 and lum[i] >= 80 and lum[i] >= lum[min(n - 1, i + near)] - 18:
            k = n - i
            i -= 1
        # A fish name can lie across the fill: it goes on above the text. Only the fill makes whole
        # rows bright (letters leave gaps, the empty part is dark).
        if k >= 4:
            whole = np.percentile(inner.min(axis=2), 15, axis=1) >= 130
            i, run, gap = n - 1 - k, 0, int(max(24, 0.16 * n))
            last = i
            while i >= 0 and last - i <= gap:
                run = run + 1 if whole[i] else 0
                if run >= 6:
                    last, k = i, n - i
                i -= 1
            i = n - 1 - k
            while i >= 0 and lum[i] >= 80 and lum[i] >= lum[min(n - 1, i + near)] - 18:
                k = n - i
                i -= 1
        return k / float(n)
