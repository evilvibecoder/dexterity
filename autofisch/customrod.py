"""
A rod profile of the player's own: the bar and the fish are found by colours picked from a picture of the
reel  (FischMacro / elderclock).

For rod skins that draw their own bar. `custom_rod` in the settings:
  {"bar": [[r, g, b], ...], "fish": [[r, g, b], ...], "y": middle of the track, "h": height of the bar
   (both shares of the window's height), "tol": how far off a colour may be}
"""
from __future__ import annotations

import io
import re
import threading
import time
from typing import Callable, List, Optional, Tuple

import numpy as np

from .fit import REEL_Y
from .skins import SkinVision, _Skin, _runs
from .vision import SEARCH_Y0, ReelVision, VisionResult

CUSTOM_MODE = "custom_rod"
TOL = 30
MOST = 4                                # colours for one thing


def _colours(v) -> bool:
    return isinstance(v, list) and len(v) <= MOST and all(
        isinstance(c, list) and len(c) == 3 and all(type(q) is int and 0 <= q <= 255 for q in c) for c in v)


def on_reel(y: float) -> bool:
    """Is this the height the game draws its reel at?"""
    return abs(y - REEL_Y) <= 0.03


def clean(d) -> dict:
    """Whatever of it makes sense."""
    d, out = d if isinstance(d, dict) else {}, {}
    for k in ("bar", "fish"):
        if _colours(d.get(k)) and d[k]:
            out[k] = d[k]
    num = lambda v: type(v) in (int, float) and v == v
    if num(d.get("y")) and on_reel(d["y"]):
        out["y"] = float(d["y"])
    if num(d.get("h")) and 0.008 <= d["h"] <= 0.12:
        out["h"] = float(d["h"])
    out["tol"] = int(min(90, max(8, d["tol"]))) if num(d.get("tol")) else TOL
    return out


def ready(d) -> bool:
    return all(k in clean(d) for k in ("bar", "fish", "y", "h"))


class _Picked(_Skin):
    name = "custom"
    flat = 14.0

    def __init__(self, d: dict) -> None:
        self.d = d

    def _near(self, I, colours) -> np.ndarray:
        """How far each pixel is from the closest of these colours."""
        out = None
        for c in colours:
            q = np.abs(I - np.array(c, np.int16)).max(axis=2)
            out = q if out is None else np.minimum(out, q)
        return out

    def _shares(self, I, y0, y1) -> Tuple[np.ndarray, np.ndarray]:
        part = I[max(0, y0):y1 + 1]
        b, f, t = self._near(part, self.d["bar"]), self._near(part, self.d["fish"]), self.d["tol"]
        return ((b <= t) & (b <= f)).mean(axis=0), ((f <= t) & (f < b)).mean(axis=0)

    def rows(self, I, s):
        return []

    def bar(self, I, y0, y1, s, width):
        t = max(1, int(0.15 * (y1 - y0)))
        b, _ = self._shares(I, y0 + t, y1 - t)
        runs = [r for r in _runs(b > 0.45, int(24 * s)) if r[1] - r[0] >= 40 * s
                and (b[r[0]:r[1] + 1] > 0.45).mean() > 0.55]
        if not runs:
            return None
        x, y = max(runs, key=lambda r: r[1] - r[0])
        if width and y - x < width - 8 * s and self._fx is not None:     # the fish hides one end
            if abs(self._fx - x) < 16 * s:
                x = int(y - width)
            elif abs(self._fx - y) < 16 * s:
                y = int(x + width)
        return max(0, x), min(I.shape[1] - 1, y)

    _fx: Optional[float] = None

    def fish(self, I, y0, y1, s, bar, last):
        _, f = self._shares(I, y0, y1)
        found = []
        for a, b in _runs(f > 0.4, max(1, int(2 * s))):
            if b - a + 1 <= 30 * s:                       # it is slim; anything wide only has its colour
                q = float(f[a:b + 1].max())
                if last is not None:
                    q -= 0.25 * min(1.0, abs((a + b) / 2 - last) / (90 * s))
                found.append((q, (a + b) / 2))
        self._fx = max(found)[1] if found else None
        return self._fx


class CustomVision(SkinVision):
    """Only looks where the picked bar was; everything else isn't this reel."""

    def __init__(self, d: dict) -> None:
        self.picked = clean(d)
        super().__init__("")

    def _kinds(self, mode):
        return [_Picked(self.picked)]

    def analyze(self, img, client_w, client_h, region_x, row_off=0) -> VisionResult:
        if not ready(self.picked):
            return VisionResult(reason="no colours picked yet")
        fresh = self._rows is None
        if fresh:
            c, h = self.picked["y"] * client_h, max(8.0, self.picked["h"] * client_h)
            y = c - int(client_h * SEARCH_Y0)
            self._rows = int(round(y - h / 2)), int(round(y + h / 2))
        keep = self._rows
        self.own = True                                   # never the plain reader
        r = self._own_look(img, client_w, client_h, region_x, row_off)
        if not r.present and self._skin is None:
            self._rows, self.own = None, False
        elif self._rows is None:
            self._rows = keep if self._skin is not None else None
        return r


def pick(img: np.ndarray, x: int, y: int) -> List[int]:
    """The colour at a spot of the picture: the usual one of 3 x 3 pixels."""
    p = img[max(0, y - 1):y + 2, max(0, x - 1):x + 2].reshape(-1, 3)
    return [int(v) for v in np.median(p, axis=0)]


def bar_rows(img: np.ndarray, x: int, y: int, client_h: int, tol: int = TOL) -> Tuple[float, float]:
    """(middle, height) of what was clicked, as shares of the window; img starts at SEARCH_Y0."""
    c = np.array(pick(img, x, y), np.int16)
    a, b = max(0, x - 3), x + 4
    ok = np.abs(np.median(img[:, a:b].astype(np.int16), axis=1) - c).max(axis=1) <= tol
    top = bot = y
    most, gap = int(0.06 * client_h), max(2, int(0.004 * client_h))
    for sign in (-1, 1):
        q, miss = y, 0
        while 0 <= q + sign < len(ok) and abs(q - y) < most and miss <= gap:
            q += sign
            miss = 0 if ok[q] else miss + 1
        q -= sign * miss
        top, bot = (q, bot) if sign < 0 else (top, q)
    h = bot - top + 1
    if not 0.012 * client_h <= h <= 0.06 * client_h:      # a pattern, or it runs into the scenery
        h = 0.030 * client_h
        top = y - h / 2
    y0 = int(client_h * SEARCH_Y0)
    return float((top + h / 2 + y0) / client_h), float(h / client_h)


def test(d: dict, frames, client_w: int, client_h: int) -> list:
    """What the profile sees in each picture: None or (bar left, bar right, fish x) in picture px."""
    v, out = CustomVision(d), []
    x = ReelVision.search_region(client_w, client_h)[0]
    for img in frames:
        v.reset()
        r = v.analyze(img, client_w, client_h, x)
        out.append((r.bar_px[0], r.bar_px[1], r.pill.cx, r.track_rows) if r.present else None)
    return out


SLOTS = (0.25, 0.945, 0.60, 1.0)             # the left half of the hotbar, shares of the game window


def first_slot(lines, h: float) -> str:
    """The words in the hotbar's first slot, top to bottom: that's where the rod is."""
    ln = [q for q in lines if re.search(r"[A-Za-z]{3}", q.text) and q.w <= 0.06 * h      # buffs are long lines
          and "%" not in q.text and "press" not in q.text.lower()]
    if not ln:
        return ""
    left = min(q.center[0] for q in ln)
    return " ".join(q.text for q in sorted((q for q in ln if q.center[0] < left + 0.03 * h), key=lambda q: q.center[1]))


def held_rod(texts, names: dict) -> Optional[str]:
    """The profile of the rod in slot 1. names: profile -> what the rod is called. The enchant stands above the
    rod's name and can sound like another rod ("Tempest Halibut Harpoon"), so the last name counts."""
    from .screentext import plain
    best = None
    for t in texts:
        t = " " + plain(t) + " "
        for mode, name in names.items():
            n = plain(name)
            k = t.rfind(" " + n) if len(n) >= 4 else -1
            if k >= 0 and (best is None or (k + len(n), len(n)) > best[0]):
                best = (k + len(n), len(n)), mode
        if best:
            return best[1]
    return None


class Recorder(threading.Thread):
    """Keeps pictures of the reel's place while the player fishes by hand. No clicks, no keys."""
    KEEP = 60

    def __init__(self, find_rect: Callable, every: float = 0.33) -> None:
        super().__init__(daemon=True)
        self.find_rect, self.every = find_rect, every
        self.size: Optional[Tuple[int, int]] = None
        self.shots: List[bytes] = []
        self.error = ""
        self.caught = False                       # the game said so: the reel is over
        self.held: list = []                      # what slot 1 says, one text per look
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        from PIL import Image

        from .engine import FischEngine, mss
        try:
            with mss.mss() as sct:
                while not self._halt.wait(self.every):
                    rect = self.find_rect()
                    if rect is None:
                        self.error = "Can't find the Roblox window"
                        continue
                    self.error = ""
                    x, y, w, h = rect
                    if (w, h) != self.size:
                        self.size, self.shots = (w, h), []
                    a, b, c, d = ReelVision.search_region(w, h)
                    buf = io.BytesIO()
                    Image.fromarray(np.ascontiguousarray(FischEngine._grab(sct, x + a, y + b, c, d))
                                    ).save(buf, "JPEG", quality=95, subsampling=0)
                    self.shots = (self.shots + [buf.getvalue()])[-self.KEEP:]
                    self._listen(sct, x, y, w, h)
        except Exception as e:
            self.error = f"Can't read the screen: {e}"


    _n, _clear, _deaf = 0, 0, False

    def _listen(self, sct, x, y, w, h) -> None:
        """Every second: is "You just caught" there? One that was up already at the start doesn't count."""
        self._n += 1
        if self._n % 3 or self._deaf:
            return
        try:
            from .catchtext import AREA, says_caught
            from .screentext import read
            a, b, c, d = AREA
            shot = sct.grab({"left": int(x + a * w), "top": int(y + b * h),
                             "width": int((c - a) * w), "height": int((d - b) * h)})
            img = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
            said = says_caught(read(img, 2 if h < 900 else 1))
            # the text of the catch before may still be up, and one look can miss it
            self.caught = self.caught or said and self._clear >= 3 and len(self.shots) >= 8
            self._clear = max(self._clear, 3) if self._clear >= 3 else 0 if said else self._clear + 1
            if len(self.held) < 12:
                a, b, c, d = SLOTS
                shot = sct.grab({"left": int(x + a * w), "top": int(y + b * h),
                                 "width": int((c - a) * w), "height": int((d - b) * h)})
                img = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
                self.held.append(first_slot(read(img, 2 if h >= 900 else 3), h))
        except Exception:                         # no text recognition on this PC
            self._deaf = True


def unpack(shot: bytes) -> np.ndarray:
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(shot)).convert("RGB"))
