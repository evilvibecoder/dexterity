"""Keeps an Aurora going with totems from the hotbar.

Fisch shows the time of day at the bottom right, in a row of small icons above the level: the
season is the last one, left of it a sun (day) or a moon (night), and further left the weather.
A mint zigzag there (or in the row above) is a running Aurora Borealis. The icons are hidden
while the line is out.

An Aurora Totem only works at night and the aurora lasts until morning. A Sundial Totem turns
day into night. Totems are used up and Aurora Totems are dear, so everything here gives up
rather than guess: see TotemPlanner.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

DAY, NIGHT = "day", "night"

# ---------------------------------------------------------------- reading the icons
# 24x24 pictures of the icons, one hex digit per pixel, cut from 2560x1369 screenshots of the game
_NIGHT = (
    "00000000000000000000000000000000001223332200000000000000048bdefedb710000000000017decbabefd810000"
    "00000019ec84215cd71000000000019eb40001ae81000000000007eb200005db2000000000004dd500001ae600000000"
    "00007e9100003cc2000000000001bd4000006e91000000000001dc2000008e70000000000001ec1000008f6000000000"
    "0001ec1000008f60000000000001dd3000007e70000000000001bd5000006d810000000000007ea100003cb200000000"
    "00004dd500001ae600000000000018ec200005db40000000000001aeb40001aea200000000000019ed84215ce8100000"
    "000000017decbabefe92000000000000048bdeffeb710000000000000012233332000000000000000000000000000000"
)
_DAY = (
    "000000000002300000000000000000000009f20000000000000000000009f20000000000000153000004710000153000"
    "0004db2000000000006da1000002aa2000111100006c70000000120016addc820002000000000003aedcccec71000000"
    "00000019eb41128dd40000000000006db3000007da2000000000009d50000001ad4000002cc600bd200000008e501bc8"
    "2cc600bd200000008e501bc80000009d50000001ad4000000000005db2000007da10000000000009ec62149dd4000000"
    "00000003aedccdec710000000000120015addc82000200000002aa2000011100006c70000004db2000000000006da100"
    "000153000004610000153000000000000009f20000000000000000000009f20000000000000000000002300000000000"
)
_AURORA = (
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000019200"
    "0000000000000000003cf2000000018c2000000007ef900000002bffd2000002bfe500000006efa9fd20005efb200000"
    "007fe6008fd219fe70000000009c300008feefc30000000000410000008ff91000000000000000000007500000000000"
    "0000040000000000000000000002ce600000000000000000005efff70000000000000000009e64ef70000002abbbb100"
    "0062003ef700004efffff20000000003ef7007ff70000000000000003df89fd4000000000000000002dffb2000000000"
    "00000000002c910000000000000000000001000000000000000000000000000000000000000000000000000000000000"
)

CELL = 24                                     # template size; an icon's place in the row is 26 wide
PLACE = 26 / 24                               # from one icon to the next, in template sizes
UNIT = 48 / 1369                              # template size on screen, in window heights
SIZES = (0.80, 0.87, 0.94, 1.0, 1.07, 1.15, 1.24)
MATCH, AURORA_MATCH = 0.78, 0.72              # how alike an icon has to be (1 = the same)
NO_AURORA = 0.50                              # nothing looks more like the aurora icon than this: none


@dataclass(frozen=True)
class Look:
    time: Optional[str] = None                # "day", "night" or None = can't tell
    aurora: Optional[bool] = None             # None = can't tell


UNKNOWN = Look()


def hud_region(client_w: int, client_h: int) -> Tuple[int, int, int, int]:
    """Where the icons are: x, y, w, h in the window."""
    w = min(client_w, int(round(client_h * 0.42)))
    y = int(client_h * 0.76)
    return client_w - w, y, w, client_h - y


def _picture(code: str) -> np.ndarray:
    return np.array([int(c, 16) for c in code], np.float32).reshape(CELL, CELL) / 15.0


def _resize(a: np.ndarray, w: int, h: int) -> np.ndarray:
    from PIL import Image
    return np.asarray(Image.fromarray(a.astype(np.float32), "F").resize((w, h), Image.BOX if h < a.shape[0]
                                                                          else Image.BILINEAR))


def _windows(a: np.ndarray, n: int) -> np.ndarray:
    """Sum over every n x n window."""
    c = np.pad(a.astype(np.float64).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    return c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]


def _alike(img: np.ndarray, tpl: np.ndarray, min_contrast: float) -> np.ndarray:
    """How much every window of img looks like tpl, -1..1 (0 where there is hardly any contrast)."""
    n = tpl.shape[0]
    t = tpl - tpl.mean()
    H, W = img.shape
    s = (H + n, W + n)
    corr = np.fft.irfft2(np.fft.rfft2(img, s) * np.fft.rfft2(t[::-1, ::-1], s), s)[n - 1:H, n - 1:W]
    var = np.maximum(_windows(img * img, n) - _windows(img, n) ** 2 / (n * n), 0)
    spread = np.sqrt((t * t).sum())
    flat = np.sqrt(var) < spread * min_contrast
    return np.where(flat, 0.0, corr / (np.sqrt(var) * spread + 1e-6))


def _best(img: np.ndarray, tpl: np.ndarray, contrast: float, sizes=SIZES):
    """(score, x, y, size) of the most alike window, x and y being its middle."""
    best = (0.0, 0.0, 0.0, CELL)
    for k in sizes:
        n = int(round(CELL * k))
        if min(img.shape) <= n:
            continue
        m = _alike(img, _resize(tpl, n, n), contrast)
        y, x = np.unravel_index(int(m.argmax()), m.shape)
        if m[y, x] > best[0]:
            best = (float(m[y, x]), x + n / 2, y + n / 2, n)
    return best


_TPL = {DAY: _picture(_DAY), NIGHT: _picture(_NIGHT)}
_AUR = _picture(_AURORA)


def read_hud(img: np.ndarray, client_h: int) -> Look:
    """img: hud_region() of the window (RGB or BGR)."""
    h, w = img.shape[:2]
    f = 1.0 / (UNIT * client_h) * CELL        # to the size the templates have
    if client_h < 400 or h < 40 or w < 40:
        return UNKNOWN
    rgb = img[:, :, :3].astype(np.float32)
    W, H = int(round(w * f)), int(round(h * f))
    white = _resize(rgb.min(axis=2), W, H)
    found = {k: _best(white, t, 70.0) for k, t in _TPL.items()}
    when = max(found, key=lambda k: found[k][0])
    score, x, y, n = found[when]
    if score < MATCH or score - found[NIGHT if when == DAY else DAY][0] < 0.15:
        return UNKNOWN
    # the time is the last but one: exactly one more white icon between it and the edge
    step = n * PLACE
    if not 1.2 * step < W - x < 2.6 * step:
        return UNKNOWN
    y0, y1 = max(0, int(y - n / 2)), int(y + n / 2)
    season = white[y0:y1, int(x + step - n / 2):int(x + step + n / 2)]
    bright = season > season.min() + 0.6 * (white[y0:y1, int(x - n / 2):int(x + n / 2)].max() - season.min())
    if season.size == 0 or not 0.06 < bright.mean() < 0.6 or np.ptp(season) < 70:
        return UNKNOWN
    # the weather is further left, or in the rows above when there is much of it
    mint = np.clip(rgb[:, :, 1] - np.maximum(rgb[:, :, 0], rgb[:, :, 2]), 0, None)
    mint = _resize(mint, W, H)[:int(y + 0.75 * n)]
    same = tuple(n / CELL * k for k in (0.93, 1.0, 1.07))
    a = _best(mint, _AUR, 30.0, same)[0]
    aurora = True if a >= AURORA_MATCH else False if a < NO_AURORA else None
    return Look(when, aurora)


# ---------------------------------------------------------------- what the game says
def read_notice(lines) -> Optional[str]:
    """What a message on screen (screentext lines) says about the totem:
    "sacred" = refused, an event is on; "busy" = refused, another totem is running; "aurora" = started."""
    from .screentext import plain
    text = " ".join(plain(getattr(ln, "text", ln)) for ln in lines)
    if "too sacred" in text or "keepers will not" in text:
        return "sacred"
    if "already using a totem" in text:
        return "busy"
    if "borealis" in text and ("tonight is" in text or "has begun" in text or "to start aurora" in text):
        return "aurora"
    return None


# ---------------------------------------------------------------- what to do next
NOTHING, SUNDIAL, WAIT_NIGHT, AURORA, GIVE_UP = "nothing", "sundial", "wait for night", "aurora", "give up"


@dataclass(frozen=True)
class Step:
    do: str
    why: str


class TotemPlanner:
    """Decides, never acts. next(now, look) says what to do; used(now, what) tells it that a totem was
    clicked, refused(why) that the game said no or that the slot didn't hold it.

    * nothing is used while the time of day or the aurora can't be read
    * a Sundial once per day and an Aurora Totem once per night: never the same one again before the
      sky has changed, whatever became of the first
    * no Aurora Totem late in the night or in a night of unknown age: it only lasts until morning
    * after `max_auroras` Aurora Totems (and one Sundial more than that) it is over, and after a totem
      did nothing two times"""

    GAP = 75.0                  # between two totems of a kind (a Sundial has a cooldown of 1 min)
    SMALL_GAP = 8.0             # between any two
    SUNDIAL_WAIT = 90.0         # it has to be night by then
    AURORA_WAIT = 30.0          # the icon has to be there by then
    FRESH = 300.0               # a night lasts 12.5 min: use an Aurora Totem in its first 5

    def __init__(self, sundial: bool = True, max_auroras: int = 3) -> None:
        self.sundial = sundial
        self.max_auroras = max(0, int(max_auroras))
        self.count = {SUNDIAL: 0, AURORA: 0}
        self.failed = {SUNDIAL: 0, AURORA: 0}
        self.over: Optional[str] = None       # why it gave up
        self._last = {SUNDIAL: -1e9, AURORA: -1e9}
        self._spent = {SUNDIAL: False, AURORA: False}   # used in this day / this night
        self._pending: Optional[str] = None   # used, its effect not seen yet
        self._day_seen: Optional[float] = None

    def used(self, now: float, what: str) -> None:
        self.count[what] += 1
        self._last[what] = now
        self._spent[what] = True
        self._pending = what

    def refused(self, why: str) -> None:
        """The totem just used did nothing for sure."""
        if self._pending:
            self._fail(why)

    def stop(self, why: str) -> None:
        self.over = self.over or why

    def _fail(self, why: str) -> None:
        what, self._pending = self._pending, None
        self.failed[what] += 1
        if self.failed[what] >= 2:
            self.stop(f"the {what} totem did not work twice ({why})")

    def next(self, now: float, look: Look) -> Step:
        if self.over:
            return Step(GIVE_UP, self.over)
        if look.time not in (DAY, NIGHT) or look.aurora is None:
            return Step(NOTHING, "can't read the time of day")
        self._learn(now, look)
        if self.over:
            return Step(GIVE_UP, self.over)
        if look.aurora:
            return Step(NOTHING, "aurora is on")
        if self._pending == AURORA:
            return Step(NOTHING, "waiting for the aurora to show")
        if self.count[AURORA] >= self.max_auroras:
            self.stop(f"used all {self.max_auroras} aurora totems of this session")
            return Step(GIVE_UP, self.over)
        return self._by_day(now) if look.time == DAY else self._by_night(now)

    def _learn(self, now: float, look: Look) -> None:
        """What the new look says about the last totem and about the sky."""
        if self._pending == SUNDIAL:
            if look.time == NIGHT:
                self._pending, self.failed[SUNDIAL] = None, 0
            elif now - self._last[SUNDIAL] > self.SUNDIAL_WAIT:
                self._fail("it stayed day")
        elif self._pending == AURORA:
            if look.aurora:
                self._pending, self.failed[AURORA] = None, 0
            elif look.time == DAY or now - self._last[AURORA] > self.AURORA_WAIT:
                self._fail("no aurora came")
        if look.time == DAY:
            self._day_seen = now
            self._spent[AURORA] = False
        else:
            self._spent[SUNDIAL] = False

    def _wait(self, now: float, what: str) -> float:
        return max(self._last[what] + self.GAP, max(self._last.values()) + self.SMALL_GAP) - now

    def _by_day(self, now: float) -> Step:
        if not self.sundial:
            return Step(WAIT_NIGHT, "no sundial slot: waiting for the night")
        if self._spent[SUNDIAL]:
            return Step(WAIT_NIGHT, "sundial used, waiting for the night")
        if self.count[SUNDIAL] > self.max_auroras:
            return Step(WAIT_NIGHT, "no more sundials this session: waiting for the night")
        if self._wait(now, SUNDIAL) > 0:
            return Step(WAIT_NIGHT, "too soon for another sundial")
        return Step(SUNDIAL, "it is day")

    def _by_night(self, now: float) -> Step:
        if self._spent[AURORA]:
            return Step(NOTHING, "one aurora totem a night: waiting for the next one")
        if self._day_seen is None or now - self._day_seen > self.FRESH:
            return Step(NOTHING, "this night may be nearly over: saving the totem for the next one")
        if self._wait(now, AURORA) > 0:
            return Step(NOTHING, "too soon for another totem")
        return Step(AURORA, "it is night")


# ---------------------------------------------------------------- doing it, between two fish
def slot_key(value) -> Optional[str]:
    """A hotbar slot that can hold a totem: "3".."9" (1 is the rod, 2 the Equipment Bag)."""
    key = str(value or "").strip()
    return key if len(key) == 1 and key in "3456789" else None


def slots_only(img: np.ndarray, client_w: int, client_h: int) -> np.ndarray:
    """hotbar.band_region() of the window; without the "Press (G) To Open" line when that is in the
    way: it stands right above slot 5 and hides its outline from hotbar.find_outline()."""
    from .hotbar import find_outline
    if find_outline(img, client_w) is None:
        low = img[-int(round(client_h * 0.0535)):]
        if find_outline(low, client_w) is not None:
            return low
    return img


def held_name(img: np.ndarray, client_w: int, read=None) -> str:
    """What is written on the lit hotbar slot, or "". img: slots_only() of the window."""
    from . import screentext
    box = lit_box(img, client_w)
    if box is None:
        return ""
    x0, x1, y0, y1 = box
    tile = img[y0 + 2:y1 - 1, x0 + 2:x1 - 2, :3]
    from PIL import Image
    pic = Image.fromarray(np.ascontiguousarray(tile))
    seen = []
    for side in (150, 200, 270):              # one size may miss a line of the small text
        big = pic.resize((max(8, round(pic.width * side / pic.height)), side), Image.LANCZOS)
        seen += [ln.text for ln in (read or screentext.read)(np.asarray(big))]
    return screentext.plain(" ".join(seen))


def lit_box(img: np.ndarray, client_w: int) -> Optional[Tuple[int, int, int, int]]:
    """The white outline of the slot in the hand: (x0, x1, y0, y1). Like hotbar.find_outline, but text
    that stands above the hotbar in line with a slot's edge (bait, "Press (G) To Open") can't hide it,
    and bright scenery behind the hotbar is no outline."""
    h, w = img.shape[:2]
    low = img.min(axis=2)
    white, grey = low >= 210, (low >= 26) & (img.max(axis=2) <= 34)     # an unlit slot's line is 30, 30, 30
    least = max(10, int(h * 0.25))

    def lines(white):                         # {x: (top, bottom)}: white with something darker right of it
        edge, found = white[:, :-1] & ~white[:, 1:], []
        for x in np.flatnonzero(edge.sum(axis=0) >= least):
            col = np.concatenate(([0], edge[:, x].astype(np.int8), [0]))
            on, off = np.flatnonzero(np.diff(col) == 1), np.flatnonzero(np.diff(col) == -1)
            k = int(np.argmax(off - on))
            t, b = int(on[k]), int(off[k]) - 1
            if b - t + 1 < least:
                continue
            found.append((int(x), t, b))
        return found
    left = lines(white)
    right = [(w - 1 - x, t, b) for x, t, b in lines(white[:, ::-1])] if left else []
    good = []
    for xa, ta, ba in left:
        for xb, tb, bb in right:
            wide, t, b = xb - xa + 1, min(ta, tb), max(ba, bb)   # a count ("x264") may hide a part of one line
            high = b - t + 1
            if min(ba, bb) - max(ta, tb) + 1 < least or not 0.8 <= wide / high <= 1.35 or wide > client_w * 0.06:      # slots are square
                continue
            ends = [white[max(0, y - 3):y + 4, xa + 1:xb].any(axis=0).mean() for y in (t, b)]
            # an unlit slot on a bright background: its own grey line runs all along the inside
            ring = [grey[t:b + 1, xa + 1:xa + 3].any(axis=1).mean(), grey[t:b + 1, xb - 2:xb].any(axis=1).mean(),
                    grey[t:t + 2, xa + 1:xb].any(axis=0).mean(), grey[b - 1:b + 1, xa + 1:xb].any(axis=0).mean()]
            if min(ends) >= 0.6 and sorted(ring)[1] < 0.7:
                good.append((sum(ends), xa, xb + 1, t, b))
    if not good:
        return None
    best = max(good, key=lambda g: g[0])
    if any(abs(g[1] + g[2] - best[1] - best[2]) > best[2] - best[1] for g in good):
        return None                           # two slots look lit: can't tell
    return best[1:]


def lit_spot(img: np.ndarray, client_w: int, region_x: int) -> Optional[int]:
    """Where the slot in the hand is, in half slots right of the middle of the screen, or None. Empty slots
    are left out of the hotbar and the rest moves together, so a place alone is no slot number."""
    box = lit_box(img, client_w)
    if box is None:
        return None
    pitch = (box[1] - box[0]) + max(2, int(client_w * 0.0012))
    k = 2.0 * (region_x + 0.5 * (box[0] + box[1]) - client_w / 2.0) / pitch
    return int(round(k)) if abs(k - round(k)) < 0.45 and abs(k) < 9 else None


def lit_slot(img: np.ndarray, client_w: int, region_x: int, n_slots: int = 9) -> Optional[int]:
    """Number of the slot in the hand when no slot is empty, or None."""
    k = lit_spot(img, client_w, region_x)
    k = None if k is None else k + n_slots + 1
    return k // 2 if k is not None and k % 2 == 0 and 1 <= k // 2 <= n_slots else None


def names_totem(text: str, what: str) -> bool:
    """The text on a slot is that of the wanted totem (a letter or two may be read wrong)."""
    from difflib import SequenceMatcher
    from .screentext import plain
    want = "sundial" if what == SUNDIAL else "aurora"
    words = plain(text).split()
    alike = lambda a, b: SequenceMatcher(None, a, b).ratio() >= 0.75
    return any(alike(w, want) for w in words) and any(alike(w, "totem") for w in words)


def other_totem(text: str, what: str) -> bool:
    """The text on a slot is clearly that of another totem. Text that can't be read says nothing."""
    from .screentext import plain
    words = plain(text).split()
    others = {"sundial", "aurora", "tempest", "smokescreen", "windset", "meteor", "eclipse", "clearcast", "avalanche",
              "starfall", "blizzard", "borealis", "kraken", "megalodon", "scylla", "mutation", "shiny", "sparkling"}
    return not names_totem(text, what) and "totem" in words and bool(others & set(words) - {what})


SETTLE = 1.5                                  # s after a fish before the game lets go of the rod
BUSY = "the next fish is on already"


class StillHeld(Exception):
    """The totem can't be put away, so the next cast would use another one."""


def use_slot(engine, sct, rect, key: str, what: str) -> Optional[str]:
    """Hold what is in hotbar slot `key`, click once, take the rod again. Call it only between two fish.
    The player picked the slot, so its number counts; the name only says no when it is clearly another
    totem. Clicks only when that slot is lit: else the click would cast. None = clicked, else why not."""
    from .hotbar import band_region
    from .win32_utils import ensure_roblox_cast_ready, is_roblox_foreground, key_tap
    if slot_key(key) is None:
        return "pick a hotbar slot from 3 to 9"
    rx, ry, rw, rh = rect
    bx, by, bw, bh = band_region(rw, rh)

    def look():
        img = engine._grab(sct, rx + bx, ry + by, bw, bh)[-int(round(rh * 0.0535)):]      # only the slots
        return img, lit_spot(img, rw, bx)
    def could_be(k):
        """Can the slot be there, whichever of the others are empty?"""
        return k is not None and int(key) - 9 <= k <= int(key) - 1
    def back():
        """The rod again: press 1 until a slot left of the totem's is lit. The next click must not use
        another totem. False = the totem is still held."""
        nonlocal mine
        if mine is None:
            time.sleep(0.2)
            k = look()[1]
            if k == before or not could_be(k):
                engine._ensure_rod(sct, rect, equip_first=False)
                return True
            mine = k                          # stopped before it was seen
        last = mine - 1                       # an empty slot that fills up moves the totem there
        for n in range(6):
            for _ in range(4):
                k = look()[1]
                if k is not None and (k < mine - 1 or k < mine and k != last):
                    return True
                time.sleep(0.1)               # also after Stop: nobody wants to start with a totem in the hand
            last = k
            if n < 5:
                key_tap(0x31, hold_sec=0.03)
                time.sleep(0.5)
        if k is not None and k >= mine - 1:
            return False
        engine._ensure_rod(sct, rect, equip_first=False)
        return look()[1] != mine
    before = mine = None                      # mine: where the totem's slot is, what lights up when its key is pressed
    if not engine._sleep(SETTLE):
        return "stopped"
    judge = getattr(engine, "judge", None)
    if judge is not None:                     # was the last fish caught? Don't make the count wait for the totem
        engine._count(judge.poll())
    ensure_roblox_cast_ready(rect)
    reeling, pressed, problem = getattr(engine, "_reel_showing", None), False, None
    try:
        for _ in range(4):                    # one more than needed: the first press puts away a totem already held
            if reeling is not None and reeling(sct, rect, every=True):       # some rods hook two fish in a row
                problem = BUSY
                break
            before = look()[1]
            if before is None:
                time.sleep(0.15)
                before = look()[1]
            if before is None and not pressed:    # the rod may be held unseen: 1 shows it or puts it away
                key_tap(0x31, hold_sec=0.03)
                pressed = True
                if not engine._sleep(0.5):
                    problem = "stopped"
                    break
                before = look()[1]
                before = look()[1]
            key_tap(ord(key), hold_sec=0.03)
            pressed = True
            for _ in range(7):
                if not engine._sleep(0.2):
                    problem = "stopped"
                    break
                img, now = look()
                if now != before and could_be(now):
                    mine = now
                    break
            if problem or mine is not None:
                break
        if problem is None and mine is None:
            problem = f"slot {key} did not light up: is it empty?"
        if problem is None and not engine._sleep(0.4):            # let it arrive in the hand
            problem = "stopped"
        if problem is None:
            try:
                name = held_name(slots_only(img, rw, rh), rw)
            except Exception:                 # no text recognition on this PC: the slot number will do
                name = ""
            if other_totem(name, what):
                problem = f"slot {key} holds another totem"
            elif not is_roblox_foreground():
                problem = "Roblox is not in front"
            elif reeling is not None and reeling(sct, rect, every=True):
                problem = BUSY
            elif look()[1] != mine:           # a late key press may have put it away
                problem = f"slot {key} did not stay lit"
            elif engine._stop.is_set():
                problem = "stopped"
        if problem is None:
            engine._hold(True)
            engine._sleep(0.08)
            engine._hold(False)
            engine._sleep(2.5)                # the totem is held up for about 2 s
    finally:
        if not engine._stop.is_set():         # the next cast would bring Roblox to the front anyway
            ensure_roblox_cast_ready(rect)
        if (pressed or problem is None) and is_roblox_foreground() and not back():
            raise StillHeld(f"take the rod in your hand: the {what} totem is still held")
    return problem


class TotemRunner:
    """One per session. step() is called by the engine each time it is about to cast."""

    EVERY = 20.0                # look at the sky at most this often
    PATIENCE = 2.0              # the icons fade in again after a fish

    def __init__(self, config) -> None:
        self.keys = {SUNDIAL: slot_key(getattr(config, "totem_sundial_key", "")) if getattr(config, "totem_sundial", True) else None,
                     AURORA: slot_key(getattr(config, "totem_aurora_key", ""))}
        self.planner = TotemPlanner(self.keys[SUNDIAL] is not None, int(getattr(config, "totem_max", 3) or 0))
        if self.keys[AURORA] is None:
            self.planner.stop("pick the Aurora Totem's hotbar slot (3 to 9)")
        elif self.keys[AURORA] == self.keys[SUNDIAL]:
            self.planner.stop("the two totems need two different slots")
        self.last = Step(NOTHING, "")
        self._problems = 0
        self._look_t = -1e9
        self.seen = UNKNOWN                       # for the window: the last sky, when, and this night's story
        self.seen_at = 0.0
        self.story: list = []                     # [("day" | "sundial" | "night" | "aurora", clock time)]

    def _tell(self, what: str) -> None:
        """Remember it for the window. A new day, or a night after an aurora, starts a new story."""
        story = list(self.story)
        order = ("day", "sundial", "night", "aurora")
        if story and order.index(what) <= max(order.index(k) for k, _ in story):
            if what in (story[-1][0], "night"):
                return
            story = []
        self.story = story + [(what, time.time())]

    def look(self, engine, sct, rect) -> Look:
        """Two looks in a row that say the same, else UNKNOWN."""
        rx, ry, rw, rh = rect
        x, y, w, h = hud_region(rw, rh)
        before, end = UNKNOWN, time.perf_counter() + self.PATIENCE
        while time.perf_counter() < end:
            seen = read_hud(engine._grab(sct, rx + x, ry + y, w, h), rh)
            if seen == before and seen.time and seen.aurora is not None:
                return seen
            before = seen
            if not engine._sleep(0.3):
                break
        return UNKNOWN

    def step(self, engine, sct, rect) -> Step:
        now = time.perf_counter()
        if self.planner.over or now - self._look_t < self.EVERY:
            return Step(GIVE_UP, self.planner.over) if self.planner.over else self.last
        self._look_t = now
        try:
            sky = self.look(engine, sct, rect)
            if sky.time:
                self.seen, self.seen_at = sky, time.time()
                self._tell("day" if sky.time == DAY else "night")
            self.last = step = self.planner.next(now, sky)
            if step.do in (SUNDIAL, AURORA) and not engine._stop.is_set():
                engine._set(message=f"Using the {step.do} totem: {step.why}")
                problem = use_slot(engine, sct, rect, self.keys[step.do], step.do)
                if problem == "stopped":
                    pass
                elif problem:                 # nothing was used, but trying on and on helps no one
                    self._look_t = time.perf_counter() - self.EVERY + 5      # soon again
                    self._problems += problem != BUSY
                    if self._problems >= 4:
                        self.planner.stop(problem)
                else:
                    self._problems = 0
                    self.planner.used(time.perf_counter(), step.do)
                    self._tell("sundial" if step.do == SUNDIAL else "aurora")
                    said = self._notice(engine, sct, rect)
                    if said in ("sacred", "busy"):
                        self.planner.refused("the game refused it")
        except StillHeld as e:                # the one thing that does: casting would use another totem
            self.planner.stop(str(e))
            engine._set(message=f"Stopped - {e}")
            engine._stop.set()
        except Exception as e:                # a totem must never stop the fishing
            self.planner.stop(f"totems are off: {e}")
        if self.planner.over:
            self.last = Step(GIVE_UP, self.planner.over)
            engine._set(message=f"Auto totem stopped - {self.planner.over}")
        return self.last

    @staticmethod
    def _notice(engine, sct, rect) -> Optional[str]:
        """What the game wrote about it. Without the chat on the left: old messages stay there."""
        from .screentext import read
        rx, ry, rw, rh = rect
        x = int(rw * 0.25)
        try:
            return read_notice(read(engine._grab(sct, rx + x, ry, rw - 2 * x, rh)))
        except Exception:
            return None
