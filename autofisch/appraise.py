"""Auto appraise for the Appraise Anywhere gamepass.

With the gamepass, Fisch puts an "Appraise" button in your inventory, so no NPC walk is needed.
Like other Fisch appraisal macros, the buttons are pointed out once (hover + countdown) and
saved as fractions of the Roblox window, so they keep working if the window size changes.

Loop: [click Appraise] -> [click Yes, if set] -> wait -> look at the watch spot -> repeat.
Stops after N appraisals, when the watch spot changes (e.g. a mutation tag appears on the fish
card), when Roblox goes away, or with F7 / Stop.

With `wanted` mutations the big label over the character is read instead (held fish, bag open):
    player's name / Mutation / FISH NAME / weight
before every click. An appraisal costs C$ and wipes the mutation that is there, so it never clicks
on when it can't tell what the fish has. With some cameras the bag covers that label, so the slot
in the hand (white border in the hotbar) is read first: tags in colour, the fish's name in white.
A roll can put the fish away: then it is looked up in the hotbar and taken out again with its number.

Screen reading + normal clicks only.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from . import screentext
from .mutations import COLOURS, KNOWN, OUTLINED, ROLLED, find, maybe
from .rodpresets import ROD_PRESETS
from .screentext import Line, plain
from .win32_utils import (ensure_roblox_cast_ready, find_roblox_client_rect, is_roblox_foreground, key_tap,
                          move_and_click)

try:
    import mss
except Exception:          # pragma: no cover
    mss = None

Point = Tuple[float, float]          # fraction of the Roblox client area


def to_screen(rect, p: Point) -> Tuple[int, int]:
    rx, ry, rw, rh = rect
    return int(rx + p[0] * rw), int(ry + p[1] * rh)


def to_rel(rect, x: int, y: int) -> Optional[Point]:
    rx, ry, rw, rh = rect
    fx, fy = (x - rx) / max(1, rw), (y - ry) / max(1, rh)
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        return None
    return round(fx, 4), round(fy, 4)


def grab_patch(sct, rect, p: Point, half: int = 10) -> np.ndarray:
    x, y = to_screen(rect, p)
    img = np.asarray(sct.grab({"left": x - half, "top": y - half, "width": 2 * half, "height": 2 * half}))
    return img[:, :, :3].astype(np.int16)


def patch_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a - b).mean())


# ---- the label over the character. Sizes are fractions of the window height, measured on the live game.
LABEL = (0.34, 0.40, 0.66, 0.665)             # where it is with the bag open (x0, y0, x1, y1)
BIG = 0.022                                   # the fish's name is at least this tall
TAG = (0.022, 0.050)                          # the mutation is this far above the fish's name ...
ABOVE = (0.053, 0.075)                        # ... and then the player's name is pushed up to here


_KILO = re.compile(r"(\d[\d.,]*?|[.,]\d+) ?(?:k|[1l|]<|<)\S{0,3}$", re.I)       # "0.6K9.", "0.61<9": small ones are misread


def kilo(text: str) -> str:
    """The number of a weight, "" if the text doesn't end in one."""
    m = _KILO.search(text.strip())
    return m.group(1).strip(".,") if m else ""


# what a hotbar square can hold that is no fish: only that has no weight in most cases
TOOLS = ("rod", "harpoon", "bag", "satchel", "whistle", "mirror", "balloon", "totem", "radar", "gps", "glider", "conch",
         "potion", "lantern", "tidebreaker", "terminus", "crate", "relic", "key", "pickaxe", "flippers", "tank")
_RODS = tuple(plain(v[1]) for v in ROD_PRESETS.values() if v[1])


def is_tool(name: str) -> bool:
    name = plain(name)
    return any(w in TOOLS or any(alike(w, t) > 0.8 for t in TOOLS if len(t) > 4) for w in name.split()) \
        or any(len(r) > 3 and f" {r} " in f" {name} " for r in _RODS if r != "nevermoor") \
        or name.endswith("nevermoor")         # a mutation too, but then the fish's name comes after it


MONEY = (0.70, 0.93, 1.0, 1.0)                # your C$, bottom right (x0, y0, x1, y1)


def read_money(img: np.ndarray, read=None) -> Optional[int]:
    """Your C$, from that part of the window (BGR)."""
    read = read or screentext.read
    for scale in (1, 2):
        for l in read(np.ascontiguousarray(img[:, :, :3]), scale):
            m = re.search(r"(\d{1,3}(?:[., ]\d{3})+|\d+) ?[c(\u20ac][s$5]", l.text, re.I)
            if m:
                return int(re.sub(r"\D", "", m.group(1)))
    return None


def alike(a: str, b: str) -> float:
    return SequenceMatcher(None, plain(a), plain(b)).ratio()


@dataclass
class Label:
    name: str = ""                            # "" = no fish label found
    tags: List[str] = field(default_factory=list)      # every reading of the line above the name
    weight: str = ""
    hidden: bool = False                      # there is a tag, but it can't be read
    pic: Optional[np.ndarray] = None          # the corner with the weight, for when it can't be read
    held: bool = True                         # False = in the hotbar, but not in the hand

    @property
    def text(self) -> str:
        return " ".join(t for t in (max(self.tags, key=self.tags.count, default=""), self.name, self.weight) if t)

    def same(self, other: "Label") -> bool:
        if bool(self.tags) != bool(other.tags) or self.tags and alike(self.tags[0], other.tags[0]) <= 0.7:
            return False
        if not (self.weight and other.weight) and self.pic is not None and other.pic is not None:
            return self.pic.shape == other.pic.shape and float(np.abs(self.pic - other.pic).mean()) < 6.0
        return self.weight == other.weight


def label_box(watch: Optional[Point]) -> Tuple[float, float, float, float]:
    """The part of the window to read; a watch spot is the middle of the fish's name."""
    if not watch:
        return LABEL
    x, y = watch
    return max(0.0, x - 0.16), max(0.0, y - 0.16), min(1.0, x + 0.16), min(1.0, y + 0.10)


def _views(img: np.ndarray):
    """The picture as it is, bright words on their own, and coloured words on their own."""
    v = img.astype(np.int16)
    top, low = v.max(axis=2), v.min(axis=2)
    yield img
    for m in ((top - 110) * 2, (top - low) * 3):
        yield np.repeat((255 - np.clip(m, 0, 255)).astype(np.uint8)[:, :, None], 3, axis=2)


def _sharp(img: np.ndarray, y0: float, y1: float, cx: float, H: int) -> float:
    """How much writing there is between two rows (the open bag blurs the game behind it)."""
    step = max(1, int(round(H / 684)))
    half = int(0.107 * H)
    p = img[max(0, int(y0)):max(0, int(y1)), max(0, int(cx) - half):int(cx) + half].astype(float).mean(axis=2)
    ny, nx = p.shape[0] // step, p.shape[1] // step
    if ny < 2 or nx < 8:
        return 0.0
    p = p[:ny * step, :nx * step].reshape(ny, step, nx, step).mean(axis=(1, 3))
    return float((np.abs(p[:, 2:] - 2 * p[:, 1:-1] + p[:, :-2]) > 30).mean())


def read_label(img: np.ndarray, H: int, read=None, wanted: Sequence[str] = ()) -> Label:
    """img: the part of the window with the label (BGR); H: height of the whole window."""
    read = read or screentext.read
    img = np.ascontiguousarray(img[:, :, :3])
    scales = (1, 2) if H >= 1000 else (2, 3)
    lines = [(i, l) for i, (v, k) in enumerate((v, k) for v in _views(img) for k in scales) for l in read(v, k)]
    mid = lambda l: (l.y + l.h / 2) / H
    kg = [l for _, l in lines if re.search(r"\d ?kg$", l.text.strip(), re.I)]
    big = [(i, l) for i, l in lines if l.h >= BIG * H and len(plain(l.text)) >= 3 and len(l.text.split()) <= 5
           and not re.search(r"\d ?kg$", l.text.strip(), re.I)]
    best: List = []                           # the tallest words that at least two readings agree on
    tall = lambda group: float(np.median([l.h for _, l in group]))
    for _, a in big:
        near = [(i, l) for i, l in big if abs(mid(l) - mid(a)) < 0.015 and abs(l.center[0] - a.center[0]) < 0.04 * H]
        if len({i for i, _ in near}) >= 2 and (not best or tall(near) > tall(best)):
            best = near
    if not best:
        return Label()
    ny = float(np.median([mid(l) for _, l in best]))
    cx = float(np.median([l.center[0] for _, l in best]))
    names = [plain(l.text) for _, l in best]
    out = Label(max(names, key=lambda n: (names.count(n), len(n))))
    for l in kg:
        if 0.015 < mid(l) - ny < 0.06:
            out.weight = l.text.strip()
    for _, l in lines:
        up = ny - mid(l)
        if TAG[0] <= up <= TAG[1] and abs(l.center[0] - cx) < 0.05 * H and "@" not in l.text \
                and "(" not in l.text and len(plain(l.text)) >= 3 and len(l.text.split()) <= 4:
            out.tags.append(l.text.strip())
    if not out.weight and (len(out.name.split()) > 3 or sum("!" in l.text for _, l in best) * 2 > len(best)):
        return Label()                        # "The morning has arrived!" is on top of it
    pushed = _sharp(img, (ny - ABOVE[1]) * H, (ny - ABOVE[0]) * H, cx, H) >= 0.12
    if not pushed:
        out.tags = []                         # that was the player's own name
    out.hidden = pushed and not out.tags
    if wanted and not any(find(t, KNOWN) for t in out.tags):       # Darkened, Spirit ... hardly show there
        y0, y1, x0, x1 = (int(max(0, q)) for q in ((ny - 0.054) * H, (ny - 0.012) * H, cx - 0.12 * H, cx + 0.12 * H))
        part = img[y0:y1, x0:x1, ::-1].astype(np.float32)
        for tag in (w for w in wanted if w in COLOURS) if part.size else ():
            if _find_tag(part, tag, read, (int(1.5 * len(part)), int(2.5 * len(part)))):
                out.tags, out.hidden = [tag], False
                break
    return out


def held_slot(img: np.ndarray) -> Optional[Tuple[int, int, int]]:
    """The hotbar slot in the hand has a white border: its left, top and size in pixels."""
    H, W = img.shape[:2]
    top = int(0.88 * H)
    white = img[top:, :, :3].min(axis=2) > 200
    for y in range(white.shape[0] - 10):
        edge = np.flatnonzero(np.diff(np.concatenate([[0], white[y].astype(np.int8), [0]])))
        for a, b in zip(edge[::2], edge[1::2]):
            if not (0.04 * H <= b - a <= 0.09 * H and 0.2 * W < a < 0.8 * W):
                continue
            n = int((b - a) * 0.6)
            sides = [white[y:y + n, x:x + 4] for x in (a - 2, b - 2)]      # a border of 1 px is enough
            if y + n <= white.shape[0] and all(q.any(axis=1).mean() > 0.85 for q in sides):
                return int(a), top + y, int(b - a)
    return None


def _read_square(img: np.ndarray, x: int, y: int, t: int, read) -> List[List[Line]]:
    """The words on a tile, read at three sizes; places are parts of the tile."""
    from PIL import Image
    crop = Image.fromarray(np.ascontiguousarray(img[max(0, y - 1):y + t + 1, max(0, x - 1):x + t + 1, ::-1]))
    out = []
    for size in (200, 270, 340) if t >= 58 else (270, 340, 420):
        k = size / t
        big = crop.resize((int(crop.width * k), int(crop.height * k)), Image.BICUBIC)
        got = read(np.ascontiguousarray(np.asarray(big)[:, :, ::-1]), 1)
        out.append([Line(l.text.strip(), l.x / size, l.y / size, l.w / size, l.h / size) for l in got
                    if len(plain(l.text)) >= 2 and not re.fullmatch(r"[x\u00d7*\"]? ?\d+", l.text.strip(), re.I)])
    return out


def _coloured(img: np.ndarray, x: int, y: int, t: int, line: Line) -> List[Tuple[str, bool]]:
    """The words of a line, and if they are in colour: tags are, the fish's own name is white."""
    out, at, n = [], 0, max(1, len(line.text))
    for word in line.text.split():
        at = line.text.index(word, at)
        a, b = (line.x + line.w * q / n for q in (at, at + len(word)))
        at += len(word)
        p = img[max(0, int(y - 1 + line.y * t)):int(y + (line.y + line.h) * t),
                max(0, int(x - 1 + a * t)):int(x + b * t), :3].astype(np.int16).reshape(-1, 3)
        if len(p):
            top, low = p.max(axis=1), p.min(axis=1)
            lit = top >= np.percentile(top, 88)
            out.append((word, float(np.median((top - low)[lit] / np.maximum(1, top[lit]))) > 0.055))
    return out


PITCH = 1.016                                 # from one hotbar square to the next, in squares
MIDDLE = 0.535                                # the words are around this height of a square


UNSEEN = "fish"                               # its name when the weight is on top of it from the start


def _row_width(img: np.ndarray, square: Tuple[int, int, int], y: float) -> float:
    """How wide the white words around height y are (they are centred, so the left end is enough:
    the weight covers the right one). Parts of the square."""
    x0, y0, t = square
    p = img[y0 + int((y - 0.06) * t):y0 + int((y + 0.05) * t), x0 + 2:x0 + t // 2, :3].astype(np.int16)
    top, low = p.max(axis=2), p.min(axis=2)
    cols = np.flatnonzero(((low > 165) & (top - low < 45)).any(axis=0))        # not the green ring
    return 1.0 - 2 * (cols[0] + 2) / t if len(cols) else 0.0


def _corner(img: np.ndarray, square: Tuple[int, int, int]) -> np.ndarray:
    """Where the weight is written."""
    x, y, t = square
    return img[y + int(0.80 * t):y + int(0.93 * t), x + int(0.62 * t):x + int(0.97 * t), :3].astype(np.int16)


def _has_weight(img: np.ndarray, square: Tuple[int, int, int]) -> bool:
    """A weight is grey; a rod with a long name has none."""
    p = _corner(img, square)
    top = p.max(axis=2)
    return float(((np.abs(top - 178) < (14 if square[2] >= 58 else 28)) & (top - p.min(axis=2) < 22)).mean()) > 0.06


# ---- tags in the dark: Darkened, Scorched, Abyssal ... are hardly lighter than the square, but each tag
# always has its own colour and a black outline, so look for one colour at a time.
def _in_colour(tile: np.ndarray, colour) -> np.ndarray:
    """How much of each pixel is letters of this colour (RGB): 0 = none, 1 = all."""
    line = 18.0                               # the outline
    p, c = tile - line, np.array(colour, np.float32) - line
    n = max(1.0, float(np.linalg.norm(c)))
    part = p @ c / n ** 2
    off = np.linalg.norm(p - part[..., None] * c, axis=2)
    return np.clip(part, 0, 1) * np.clip(1 - off / 30, 0, 1)


def _shades(name: str) -> List[Tuple[int, int, int]]:
    c = COLOURS[name]
    return list(c) if len(c) == 1 else [tuple((a + b) // 2 for a, b in zip(*c)), *c]


def _find_tag(tile: np.ndarray, name: str, read, sizes=()) -> Optional[Line]:
    """Where the tag `name` is written on the square (RGB, float), as parts of it."""
    from PIL import Image, ImageFilter
    sizes = sizes or ((200, 340) if len(tile) > 62 else (200, 270, 340))
    shots = [255 - 255 * _in_colour(tile, c) for c in _shades(name)]
    if name in OUTLINED:                      # the white line around the letters, and what is inside of it
        low = tile.min(axis=2)
        shots += [255 - np.clip((low - 60) * 1.6, 0, 255), np.clip((low - 60) * 1.6, 0, 255),
                  255 - np.clip((low - 110) * 2.4, 0, 255)]
        up = Image.fromarray(low.astype(np.uint8)).resize((4 * low.shape[1], 4 * low.shape[0]), Image.BICUBIC)
        for k in (9, 13, 17):
            shut = np.asarray(up.filter(ImageFilter.MaxFilter(k)).filter(ImageFilter.MinFilter(k))).astype(np.float32)
            shots.append(255 - np.clip((shut - np.asarray(up)) * 1.6, 0, 255))
    for shot in shots:
        for size in sizes:
            wide = round(size * tile.shape[1] / tile.shape[0])
            big = np.asarray(Image.fromarray(shot.astype(np.uint8)).resize((wide, size), Image.BICUBIC))
            for l in read(np.repeat(big[:, :, None], 3, axis=2), 1):
                if find(l.text, [name]):
                    return Line(name, l.x / wide, l.y / size, l.w / wide, l.h / size)
    return None


LETTER = 0.088                                # width of one letter of a fish's name, in squares


def _last_row(img: np.ndarray, square: Tuple[int, int, int], name: str) -> bool:
    """The end of the fish's name, in white, at the bottom of its square with the weight on top of it."""
    if not _has_weight(img, square):
        return False
    wide = max(_row_width(img, square, y) for y in np.arange(0.70, 0.90, 0.03))
    if name in ("", UNSEEN):
        return wide > 0.15
    words = name.split()
    return any(0.62 < wide / (LETTER * len(" ".join(words[k:]))) < 1.5 for k in range(len(words)))


def _open_part(t: int, readings, first: str, wanted: Sequence[str] = ()) -> np.ndarray:
    """The part of a square where a tag can be that hasn't been read yet (True)."""
    free = np.ones((t, t), bool)
    free[:int(0.10 * t)] = free[int(0.76 * t):] = False
    free[:int(0.22 * t), :int(0.20 * t)] = False         # the slot's number
    free[:, :max(2, int(0.045 * t))] = free[:, -max(2, int(0.045 * t)):] = False      # its border
    name = first.split() if first not in ("", UNSEEN) else []
    for lines in readings:
        for l in lines:
            at, n = 0, max(1, len(l.text))
            whole = name and alike(l.text, " ".join(name)) > 0.7
            for word in l.text.split():
                at = l.text.index(word, at)
                x0, x1 = (l.x + l.w * q / n for q in (at, at + len(word)))
                at += len(word)
                if whole or find(word, KNOWN) and not find(word, wanted) or any(alike(word, w) > 0.7 for w in name):
                    free[max(0, int((l.y - 0.02) * t)):int((l.y + l.h + 0.02) * t) + 1,
                         max(0, int((x0 - 0.03) * t)):int((x1 + 0.03) * t) + 1] = False
    return free


def _cant_be(tile: np.ndarray, name: str, free: np.ndarray) -> bool:
    """There isn't nearly enough of this tag's colour in the part that hasn't been read."""
    if name in OUTLINED:
        ink = (tile.min(axis=2) > 72) & (tile.max(axis=2) - tile.min(axis=2) < 45)
    else:
        ink = np.max([_in_colour(tile, c) for c in _shades(name)], axis=0) > 0.45
    ink &= free
    t = len(tile)
    rows = max(3, int(0.17 * t))              # the best band as high as one row of words
    cols = max(int(ink[y:y + rows].any(axis=0).sum()) for y in range(0, t - rows, 2))
    return cols < 0.30 * 0.075 * min(12, len(name)) * t


def _all_read(readings, own: Sequence[str]) -> bool:
    """Every row of words was read, except for the end of the name if the weight is on top of it. The rows
    are around the same height of every square, so a row that is missing above them shows."""
    rows: List[float] = []
    ends = []
    for l in sorted((l for q in readings for l in q), key=lambda l: l.y + l.h / 2):
        y = l.y + l.h / 2
        mine = [o for w in l.text.split() for o in own if alike(w, o) > 0.7]
        if not mine and not find(l.text, KNOWN):
            continue
        if own and own[-1] in mine:
            ends.append(y)
        if not rows or y - rows[-1] > 0.10:
            rows.append(y)
    if not rows or max(np.diff(rows), default=0) > 0.27:
        return False
    last = 2 * 0.52 - rows[0]                 # where the name has to end
    if ends:
        return abs(last - float(np.median(ends))) < 0.08
    return last > 0.76 and last - rows[-1] < 0.27


def _by_colour(img: np.ndarray, square: Tuple[int, int, int], first: str, wanted: Sequence[str], read,
               readings, out: Label) -> Label:
    """The held fish again, one colour at a time. A fish has one mutation at most: as soon as that is known
    nothing else on it matters. If it can't be found: better stop than roll over a wanted one."""
    x, y, t = square
    ours = [w for w in first.split() if len(w) > 2] if first != UNSEEN else []
    if not out.name and not _last_row(img, square, first) and not (_has_weight(img, square) and any(
            alike(w, o) > 0.75 for q in readings for l in q for w in l.text.split() for o in ours)):
        return out                            # not surely our fish
    tile = img[y:y + t, x:x + t, 2::-1].astype(np.float32)
    free = _open_part(t, readings, out.name or first, wanted)
    extra = []                                # tags that aren't rolled, but dark as well
    for tag in ("Alpha", "Naughty"):
        if not any(find(l.text, [tag]) for q in readings for l in q) and not _cant_be(tile, tag, free):
            extra += filter(None, [_find_tag(tile, tag, read)])
    if extra:
        readings = [*readings, extra]
        free = _open_part(t, readings, out.name or first, wanted)
    read_well = extra + [l for q in readings for l in q if all(find(w, KNOWN) for w in l.text.split())]
    known = lambda l: any(abs(l.y + l.h / 2 - e.y - e.h / 2) < 0.06 and l.x > e.x - 0.08 and l.x + l.w < e.x + e.w + 0.08
                          for e in read_well)
    name = out.name or first or UNSEEN
    own = first.split() if first not in ("", UNSEEN) else [] if name == UNSEEN else name.split()
    said = [" ".join(w for w in l.text.split() if all(alike(w, o) < 0.7 for o in own)) for q in readings for l in q]
    for tag in (*wanted, *ROLLED):            # it was read, only the rest of the square wasn't clear
        if any(find(text, [tag]) for text in said):
            return Label(name, [tag], out.weight)
    colour = [w for w in wanted if w in COLOURS]
    maybes = [w for w in colour if not _cant_be(tile, w, free)]
    # words on it that are no tag and no part of the name could be a wanted one, badly read
    odd = any(len(plain(w)) >= 4 and not find(w, KNOWN) and not re.search(r"\d|k.?$", w, re.I)
              and not any(plain(w)[1:-1] in o or alike(w, o) > 0.5 for o in own)
              for q in readings for l in q if l.y + l.h / 2 < 0.76 and not known(l) for w in l.text.split())
    clear = len(colour) == len(wanted) and not maybes and not odd
    if clear and out.name and not out.hidden:
        return out
    for tag in maybes + [r for r in ROLLED if r not in maybes and not _cant_be(tile, r, free)]:
        if _find_tag(tile, tag, read):
            return Label(name, [tag], out.weight)
    if clear and _all_read(readings, own):    # no mutation at all
        tags = dict.fromkeys(find(w, KNOWN) for q in readings for l in q for w in l.text.split()
                             if find(w, KNOWN) and all(alike(w, o) < 0.7 for o in own))
        return Label(name, [" ".join(tags)] if tags else [], out.weight)
    return Label(name, out.tags, out.weight, hidden=True)


def _name_covered(img: np.ndarray, square: Tuple[int, int, int], readings, first: str) -> Label:
    """Three tags push the fish's name down onto the weight ("Moonst2.1Kg"). The rows above it can
    still be read; the last one has to be as wide as the rest of the name, so no tag hides there."""
    seen = []
    for lines in readings:
        rows = sorted((l for l in lines if l.y + l.h / 2 < 0.76), key=lambda l: l.y)
        mids = [l.y + l.h / 2 for l in rows]
        if len(rows) < 2 or any(abs(l.x + l.w / 2 - 0.5) > 0.12 for l in rows):
            continue
        step = float(np.median(np.diff(mids)))
        last = mids[-1] + step
        if not 0.13 < step < 0.24 or max(np.diff(mids)) > 1.4 * step or abs((mids[0] + last) / 2 - MIDDLE) > 0.05:
            continue                          # something in between or above can't be read
        words = [w for l in rows for w in _coloured(img, *square, l)]
        size = float(np.median([l.w / max(1, len(l.text)) for l in rows]))
        width = _row_width(img, square, last)
        texts = [plain(w) for w, _ in words]
        if first:
            name = first.split()
            k = next((k for k in range(min(len(name) - 1, len(texts)), 0, -1)
                      if alike(" ".join(texts[-k:]), " ".join(name[:k])) > 0.8), 0)
            rest = len(" ".join(name[k:]))
            if abs(width / size - rest) > max(1.6, 0.22 * rest):
                continue
            seen.append((first, " ".join(w for w, _ in words[:len(words) - k])))
        elif width > 1.5 * size:
            tags = [w for w, tag in words if tag or find(w, KNOWN)]
            seen.append((UNSEEN, " ".join(tags)))
    if len(seen) < 2 or not _has_weight(img, square):
        return Label()
    return Label(seen[0][0], [t for _, t in seen if t])


def read_square(img: np.ndarray, square: Tuple[int, int, int], read=None, first: Optional[str] = None,
                wanted: Sequence[str] = ()) -> Label:
    """A fish on its square (left, top, size) in the hotbar or the bag. img: BGR.
    first: the fish's name if known, "" = it is a fish; then its name may be covered by the weight."""
    read = read or screentext.read
    readings = _read_square(img, *square, read)
    out = _read_fish(img, square, readings, read)
    if first is not None and out.name:        # the real name is under the weight: that is a tag in white
        tag = find(out.name, KNOWN)
        if tag and tag not in first.title() and len(out.name) < len(tag) + 3:
            out = Label()
    if first is not None and (not out.name or first and alike(out.name[-len(first):], first) < 0.5):
        out = _name_covered(img, square, readings, first)
    if first is not None and wanted and (out.hidden or not any(find(tag, ROLLED) for tag in out.tags)):
        out = _by_colour(img, square, first, wanted, read, readings, out)
    out.pic = _corner(img, square).max(axis=2) if out.name else None
    return out


def _read_fish(img: np.ndarray, square: Tuple[int, int, int], readings, read) -> Label:
    names, weights, tags, low = [], [], [], []
    blurry = _has_weight(img, square)         # "1.4Kg" read as "1 LKq": it is there, only not to be trusted
    for lines in readings:
        if blurry:
            lines = [l for l in lines if kilo(l.text) or not (l.x > 0.45 and l.y + l.h / 2 > 0.80
                                                              and re.search(r"k.{0,2}$", l.text, re.I))]
        weights += [k + "Kg" for k in (kilo(l.text) for l in lines) if k]
        lines = sorted((l for l in lines if not kilo(l.text)), key=lambda l: l.y)
        words = [w for l in lines for w in _coloured(img, *square, l)]
        if not words:
            continue
        mids = [l.y + l.h / 2 for l in lines]
        # a tag too dark to read still pushes the rest down, or leaves a hole
        low.append((mids[0] + mids[-1]) / 2 > MIDDLE + 0.05 or any(q - p > 0.29 for p, q in zip(mids, mids[1:]))
                   or any(abs(l.x + l.w / 2 - 0.5) > 0.12 for l in lines))
        last = max((i for i, (_, tag) in enumerate(words) if tag), default=-1) + 1
        while last < len(words) - 1 and find(words[last][0], KNOWN):
            last += 1                         # "Albino" is white too
        names.append(plain(" ".join(w for w, _ in words[last:])))
        if last:
            tags.append(" ".join(w for w, _ in words[:last]))
    name = max(names, key=lambda n: (names.count(n), len(n)), default="")
    if len(name) < 3 or not (weights or blurry) and is_tool(name):       # some items have no weight, a rod hasn't either
        return Label()
    out = Label(name, tags, max(weights, key=weights.count, default=""), sum(low) * 2 > len(low))
    if out.hidden:                            # "Naughty" is dark red on black: only the colour, much brighter
        x, y, t = square
        p = img[max(0, y - 1):y + t + 1, max(0, x - 1):x + t + 1].astype(np.int16)
        p = np.clip((p.max(axis=2) - p.min(axis=2) - 14) * 7, 0, 255).astype(np.uint8)
        got = [w for lines in _read_square(np.repeat(p[:, :, None], 3, axis=2), 1, 1, t, read)
               for l in lines for w in l.text.split()]
        seen = plain(" ".join(tags)).split()
        dark = [k for k in (find(w, KNOWN) for w in got if all(alike(w, o) < 0.6 for o in seen)) if k]
        if dark and dark.count(max(dark, key=dark.count)) >= 2:
            word = max(dark, key=dark.count)
            out.tags = [f"{t} {word}" for t in tags] or [word]
            out.hidden = False
        else:                                 # "(No)rthstar": it starts dark
            for i, tag in enumerate(tags):
                for w in tag.split():
                    end = plain(w)[1:]
                    whole = [k for k in KNOWN if len(end) >= 5 and plain(k).endswith(end)]
                    whole = [find(w, KNOWN)] if find(w, KNOWN) else whole
                    if whole and len(plain(whole[0])) > len(plain(w)):
                        out.tags[i] = tag.replace(w, whole[0])
                        out.hidden = False
    return out


def read_slot(img: np.ndarray, read=None) -> Label:
    """The fish in the hand, from its hotbar slot. img: the whole window (BGR)."""
    slot = held_slot(img)
    return read_square(img[:, :, :3], slot, read) if slot else Label()


def slot_number(slot: Tuple[int, int, int], W: int) -> Optional[int]:
    """The key of a hotbar square (left, top, size): 9 of them, in the middle of the window."""
    k = (slot[0] + slot[2] / 2 - W / 2) / (slot[2] * PITCH) + 5
    return round(k) if 0.7 < k < 9.3 and abs(k - round(k)) < 0.3 else None


def other_slots(slot: Tuple[int, int, int], W: int) -> List[Tuple[int, int, int]]:
    n = slot_number(slot, W)
    return [(int(round(slot[0] + (i - n) * slot[2] * PITCH)), slot[1], slot[2])
            for i in range(1, 10) if i != n] if n else []


class AutoAppraiser:
    def __init__(self, appraise_pt: Point, confirm_pt: Optional[Point], watch_pt: Optional[Point],
                 count: int, delay: float, log: Callable[[str], None],
                 on_done: Optional[Callable[[str], None]] = None, *, wanted: Sequence[str] = ()) -> None:
        self.appraise_pt, self.confirm_pt, self.watch_pt = appraise_pt, confirm_pt, watch_pt
        self.count, self.delay = max(1, int(count)), max(0.8, float(delay))
        self.log, self.on_done = log, on_done
        self.done = 0
        self.wanted = tuple(wanted)
        self.last_seen = ""                   # what the label said last, for the window
        self._stop = threading.Event()
        self._th: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._th is not None and self._th.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def stop(self) -> None:
        self._stop.set()

    def _finish(self, why: str) -> None:
        try:
            self.log(f"Auto appraise: {why} ({self.done} appraised)")
        finally:
            if self.on_done:
                self.on_done(why)

    def _run(self) -> None:
        try:
            why = self._work()
        except Exception as e:                     # never die silently: the Start button must come back
            why = f"error: {e}"
        self._finish(why)

    def _work(self) -> str:
        if mss is None:
            return "screen capture missing"
        if self.wanted:
            why = screentext.available()
            if why:
                return f"can't read text on this PC ({why})"
        rect = find_roblox_client_rect()
        if rect is None:
            return "Roblox not found"
        ensure_roblox_cast_ready(rect)
        time.sleep(0.2)
        with mss.mss() as sct:
            if self.wanted:
                return self._until_wanted(sct)
            base = grab_patch(sct, rect, self.watch_pt) if self.watch_pt else None
            while not self._stop.is_set() and self.done < self.count:
                rect = find_roblox_client_rect()
                if rect is None:
                    return "Roblox closed"
                if not is_roblox_foreground():         # another window is in front: don't click on it
                    if self._stop.wait(0.3):
                        break
                    continue
                move_and_click(*to_screen(rect, self.appraise_pt))
                if self._stop.wait(0.45):
                    break
                if self.confirm_pt:
                    move_and_click(*to_screen(rect, self.confirm_pt))
                if self._stop.wait(self.delay):
                    break
                self.done += 1
                if base is not None:
                    now = grab_patch(sct, rect, self.watch_pt)
                    d = patch_diff(base, now)
                    if d >= 18.0:
                        return "the watch spot changed - check your fish!"
        return "stopped" if self._stop.is_set() else "done"

    # ---- until a wanted mutation shows up
    PAUSE = 0.35                              # between two looks at the same label

    def _look(self, sct, rect) -> Label:
        rx, ry, rw, rh = rect
        x0, y0, x1, y1 = label_box(self.watch_pt)
        img = np.asarray(sct.grab({"left": rx + int(x0 * rw), "top": ry + int(y0 * rh),
                                   "width": int((x1 - x0) * rw), "height": int((y1 - y0) * rh)}))
        if self._slot is not False:           # keep to one place: they are written differently
            whole = np.asarray(sct.grab({"left": rx, "top": ry, "width": rw, "height": rh}))
            slot = held_slot(whole)
            label = read_square(whole[:, :, :3], slot, None, self._first or "", self.wanted) if slot else Label()
            if label.name and (not self._first or self._is_it(label)):
                self._slot, self._at = True, slot
                if self._twins is None and label.name != UNSEEN:       # another fish with this name: never mix them up
                    self._twins = any(alike(read_square(whole[:, :, :3], s).name, label.name) > 0.7
                                      for s in other_slots(slot, rw))
                return label
            if self._slot:
                return self._put_away(whole, rw) or self._over_head(img, rh)
        label = read_label(img, rh, None, self.wanted)
        if label.name:
            self._slot = False
        return label

    def _money(self, sct, rect) -> Optional[int]:
        rx, ry, rw, rh = rect
        x0, y0, x1, y1 = MONEY
        return read_money(np.asarray(sct.grab({"left": rx + int(x0 * rw), "top": ry + int(y0 * rh),
                                               "width": int((x1 - x0) * rw), "height": int((y1 - y0) * rh)})))

    def _is_it(self, label: Label) -> bool:
        return bool(label.name and self._first) and alike(label.name[-len(self._first):], self._first) >= 0.5

    def _put_away(self, whole: np.ndarray, W: int) -> Optional[Label]:
        """The fish is no longer in the hand: look for it in the hotbar."""
        for slot in [self._at] + ([] if self._twins else other_slots(self._at, W)):
            label = read_square(whole[:, :, :3], slot, None, self._first if slot == self._at else None,
                                self.wanted)
            if self._is_it(label):
                self._at, label.held = slot, False
                return label
        return None

    def _over_head(self, img: np.ndarray, H: int) -> Label:
        label = read_label(img, H, None, self.wanted)
        return label if self._is_it(label) else Label()

    def _check(self, sct, before: Optional[Label]):
        """(why to stop, label). Looks again until the label can be read and has changed."""
        label, tries, unsure, away = Label(), 0, True, 0
        while tries < (20 if unsure else 6):  # the game's announcements can cover it for some seconds
            if tries and self._stop.wait(self.PAUSE):
                return "stopped", label
            rect = find_roblox_client_rect()
            if rect is None:
                return "Roblox closed", label
            if not is_roblox_foreground():    # something else may be on top of the label
                if self._stop.wait(0.3):
                    return "stopped", label
                continue
            tries += 1
            label, unsure = self._look(sct, rect), True
            if label.name and self._first and not self._is_it(label):
                label = Label()               # some other text: the fish itself never changes
            if not label.name:
                if tries >= 3 and self.done:
                    self.last_seen = "can't read your fish, looking again"
                continue
            self.last_seen = label.text
            for tag in label.tags:
                hit = find(tag, self.wanted)
                if hit:
                    self.last_seen = " ".join(filter(None, (hit, label.name, label.weight)))
                    return f"got {hit}!", label
            # some rods and events write it in front of the fish's name; a fish may be called
            # "Frozen ..." itself, so only a word that wasn't there at first counts
            if self._first is None and label.name != UNSEEN:
                if label.hidden:
                    continue                  # maybe that was the tag, not the name
                self._first = label.name
            first = self._first or label.name
            hit = find(label.name, [w for w in self.wanted if not find(first, [w])])
            if hit and len(label.name.split()) > len(first.split()):
                return f"got {hit}!", label
            if label.hidden or any(maybe(t, self.wanted) for t in label.tags):
                continue                      # not sure: look again
            if not label.held:                # the game may take it out by itself: give it a moment
                away += 1
                key = slot_number(self._at, rect[2])
                if away == 3 and key and not self._stop.is_set() and is_roblox_foreground():
                    key_tap(0x30 + key)
                continue
            unsure = False
            if before is not None and label.same(before):
                if tries >= 3 and self._cash:  # paid, so that is the new result: it just looks like the last one
                    now = self._money(sct, rect)
                    if now is not None and 0.5 * self._cash < now < self._cash:
                        self._paid = True
                        return None, label
                continue                      # the new result may not be there yet
            return None, label
        if not label.name:
            rect = find_roblox_client_rect()
            if rect is not None and rect[3] < 780:
                return ("can't see your fish - the words are too small, make the Roblox window bigger, "
                        "hold the fish and keep the bag open"), label
            return ("can't see your fish - put it in a hotbar slot, hold it "
                    "and keep the bag open"), label
        if label.hidden or any(maybe(t, self.wanted) for t in label.tags):
            return "this may be a mutation you picked, but I can't read it - check your fish!", label
        if not label.held:
            return "the game put your fish away - hold it again and press Start", label
        return None, label                    # nothing new

    def _until_wanted(self, sct) -> str:
        self._first: Optional[str] = None
        self._at: Optional[Tuple[int, int, int]] = None      # the fish's square in the hotbar
        self._twins: Optional[bool] = None    # the hotbar has another fish with the same name
        self._slot: Optional[bool] = None     # read the hotbar slot (True) or the label (False)
        self._cash: Optional[int] = None      # your C$ before the roll
        self._paid = False
        why, label = self._check(sct, None)
        if why:
            return why.replace("got ", "it already has ", 1) if why.startswith("got ") else why
        same = 0
        while self.done < self.count:
            rect = find_roblox_client_rect()
            if rect is None:
                return "Roblox closed"
            if self._stop.is_set():
                return "stopped"
            if not is_roblox_foreground():
                if self._stop.wait(0.3):
                    return "stopped"
                why, label = self._check(sct, None)          # look again: anything may have happened
                if why:
                    return why
                continue
            self._cash, self._paid = self._money(sct, rect), False
            move_and_click(*to_screen(rect, self.appraise_pt))
            if self._stop.wait(0.45):
                return "stopped"
            if self.confirm_pt:
                move_and_click(*to_screen(rect, self.confirm_pt))
            if self._stop.wait(self.delay):
                return "stopped"
            self.done += 1
            before = label
            why, label = self._check(sct, before)
            if why:
                return why
            same = same + 1 if label.same(before) and not self._paid else 0
            # some things weigh the same every time, or nothing at all: without C$ to go by, give it longer
            if same >= (5 if self._cash else 15):
                return "nothing changes on the fish - check the Appraise button and your C$"
        return "done"
