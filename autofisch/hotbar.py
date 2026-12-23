"""
Hotbar reader for auto-equip (FischMacro / elderclock).

Fisch's hotbar is a centred row of equal slots at the bottom of the screen; the equipped
slot gets a bright white outline. We find that outline box: its width gives the slot pitch
and its position (relative to the screen centre) gives the slot number. The macro only
presses a number key when the wanted rod is NOT already equipped (pressing it again would
put the rod away), and it re-checks after every press.
"""

from __future__ import annotations

from typing import Optional, Tuple

import numpy as np

BAND_Y0, BAND_Y1 = 0.86, 1.0            # bottom band; to the last row: the slot ends ~3 px above it


def band_region(client_w: int, client_h: int) -> Tuple[int, int, int, int]:
    x0, x1 = int(client_w * 0.10), int(client_w * 0.90)
    y0, y1 = int(client_h * BAND_Y0), int(client_h * BAND_Y1)
    return x0, y0, x1 - x0, y1 - y0


def find_outline(img: np.ndarray, client_w: int) -> Optional[Tuple[int, int, int, int]]:
    """White outline box of the equipped slot: (x0, x1, y0, y1) in img coords, or None."""
    h, w = img.shape[:2]
    white = img.astype(np.int16).min(axis=2) >= 210
    col = white.sum(axis=0)
    min_h = max(10, int(h * 0.25))
    cols = np.flatnonzero(col >= min_h)
    if cols.size < 2:
        return None
    lo, hi = min(int(client_w * 0.015), int(h * 0.2)), int(client_w * 0.06)     # h: ultrawide screens
    best = None
    # group adjacent white columns into thin vertical lines
    lines = []
    s = p = int(cols[0])
    for c in cols[1:]:
        c = int(c)
        if c - p > 1:
            lines.append((s, p))
            s = c
        p = c
    lines.append((s, p))
    lines = [ln for ln in lines if ln[1] - ln[0] <= 5]
    for i, a in enumerate(lines):
        for b in lines[i + 1:]:
            gap = b[0] - a[1]
            if gap < lo:
                continue
            if gap > hi:
                break
            ya = np.flatnonzero(white[:, a[0]:a[1] + 1].any(axis=1))
            yb = np.flatnonzero(white[:, b[0]:b[1] + 1].any(axis=1))
            if ya.size < min_h or yb.size < min_h:
                continue
            y0, y1 = max(ya.min(), yb.min()), min(ya.max(), yb.max())
            if y1 - y0 < min_h:
                continue
            # top and bottom edges of the box should be white too
            top = white[max(0, y0 - 3):y0 + 3, a[1] + 1:b[0]].any(axis=0).mean()
            bot = white[max(0, y1 - 2):y1 + 4, a[1] + 1:b[0]].any(axis=0).mean()
            if top < 0.6 or bot < 0.6:
                continue
            score = (y1 - y0) + 50 * (top + bot)
            if best is None or score > best[0]:
                best = (score, a[0], b[1] + 1, int(y0), int(y1))
    if best is None:
        return None
    return best[1], best[2], best[3], best[4]


def equipped_slot(img: np.ndarray, client_w: int, region_x: int, n_slots: int = 9) -> Optional[int]:
    """1-based number of the equipped hotbar slot, or None when nothing looks equipped."""
    box = find_outline(img, client_w)
    if box is None:
        return None
    x0, x1, _, _ = box
    pitch = (x1 - x0) + max(2, int(client_w * 0.0012))
    cx = region_x + 0.5 * (x0 + x1)                 # client x of the box centre
    k = (cx - client_w / 2.0) / pitch + (n_slots + 1) / 2.0
    slot = int(round(k))
    if 1 <= slot <= n_slots and abs(k - slot) < 0.35:
        return slot
    return None
