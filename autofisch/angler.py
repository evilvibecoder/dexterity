"""Auto Angler: does the Angler's fish quests one after another.

You stand next to an Angler. Loop: talk (E) -> read which fish is wanted -> look for it in the
bag (G) -> hold it -> talk again and hand it in -> wait until the Angler has a new job.
Small windows blur the words, so a sentence is matched loosely and read in several ways.

Handing in a fish can't be undone, so:
- only plain fish are used unless special ones are allowed (shiny, big, mutated...);
- the name over the character's head must be the wanted fish before "Yeah, here it is!" is clicked;
- in the bag nothing above the list is ever clicked (Sell All, Appraise and Enchant are there).

Screen reading + normal clicks and keys only.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, List, Optional, Tuple

import numpy as np

from . import screentext
from .mutations import KNOWN, find
from .screentext import Line, plain

VK_E, VK_G, VK_ENTER, VK_BACK = 0x45, 0x47, 0x0D, 0x08

COLS, ROWS = 9, 4
# bag layout in "bag units": 1 unit = 1 px in a 2560 x 1369 client; origin = middle of "Sort By"
SPAN = 773.0                              # "Sort By" -> "View"
ITEMS = 74.0                              # "Sort By" -> where "52 Items" starts
SEARCH = (642, 8)                         # right end of the search box: the caret goes to the end
CELL0, PITCH = (117, 69), 69.1            # middle of the first fish, distance between fish
WEIGHT = 27.4                             # "4.6Kg" is this far below the middle of its fish
LIST = (36, 317)                          # top and bottom of the list


class Stopped(Exception):
    pass


class Halt(Exception):
    """Can't go on; the text tells the user why."""


def clear(img: np.ndarray) -> np.ndarray:
    """The Angler's words are bright, in any colour, over the game: make them black on white."""
    v = 255 - np.clip((img.max(axis=2).astype(np.int16) - 110) * 2, 0, 255).astype(np.uint8)
    return np.repeat(v[:, :, None], 3, axis=2)


def colour(img: np.ndarray) -> np.ndarray:
    """Coloured words over something grey or white: black on white."""
    v = img.astype(np.int16)
    v = 255 - np.clip((v.max(axis=2) - v.min(axis=2)) * 3, 0, 255).astype(np.uint8)
    return np.repeat(v[:, :, None], 3, axis=2)


def alike(a: str, b: str) -> float:
    return SequenceMatcher(None, plain(a), plain(b)).ratio()


def rows_of(lines: List[Line]) -> str:
    """The lines as running text: top to bottom, left to right in a row."""
    rows: List[List[Line]] = []
    for ln in sorted(lines, key=lambda l: l.center[1]):
        if rows and abs(ln.center[1] - rows[-1][0].center[1]) < 0.6 * max(ln.h, rows[-1][0].h):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    return " ".join(l.text for r in rows for l in sorted(r, key=lambda l: l.x))


@dataclass
class Say:
    kind: str                             # ask / offer / need / wait / hold / thanks / bye
    fish: str = ""
    seconds: int = 0
    place: str = ""


def _name(text: str) -> str:
    """"Snoo k" -> "Snook": the reader sometimes splits off the last letter."""
    return re.sub(r"(?<=[a-z]) ([a-z])(?= |$)", r"\1", text.strip(" .-'"))


NAME = r"([\w' .\-]+?)"
YES = r"here ?[i'l]?t\b|\bye[aeo]h\b"


def parse(text: str, known: str = "") -> Optional[Say]:
    """What the Angler says right now (the words come in one by one: None until it makes sense).
    Small text is misread ("Oid yau get"), so only the shape of a sentence has to fit.
    known: the fish of the open quest; then the answer "Yeah, here it is!" is enough."""
    t = re.sub(r"\s+", " ", text.replace("\u2019", "'"))
    # the end is a "?" (also read as "SnookO") or the answers below it
    m = re.search(r"\b[DdOo0][il1][dl] ?y\wu [gq]e[tl] [tl]h[ea] " + NAME + r"(?: ?\?|(?<=[a-z])[O07](?= |$)"
                  r"| ?(?:[\[\"(\u2014]|\b[12]\.|(?i:" + YES + r"|\bnot yet)))", t)
    if m and len(plain(m.group(1))) >= 3:
        return Say("ask", _name(m.group(1)))
    if re.search(r"fish went ext", t, re.I):
        return Say("bye")
    m = re.search(r"h[oa]ld [oa]ut [tl]h[ea] " + NAME + " s[oa] ", t, re.I)
    if m:
        return Say("hold", _name(m.group(1)))
    m = re.search(r"need y\wu [til1][o0a] (?:find|get|catch)(?: me)? (?:an? )?" + NAME
                  + r" (?:in|at|from|around|near) ([\w' \-]*)", t, re.I)
    if m:
        place = re.match(r"(?:the )?([A-Z][\w'\-]+(?: (?:of|the|[A-Z][\w'\-]+))*)", m.group(2))
        return Say("need", _name(m.group(1)), place=place.group(1) if place else "")
    m = re.search(r"any n\w{1,4} j\w{1,3}s?\b|have any .{0,12}yet\b|\bback,? in .{0,8}sec", t, re.I)
    if m:
        m = re.search(r"\b(\d{1,3})\b[^0-9]*se", t[m.start():], re.I)
        return Say("wait", seconds=int(m.group(1)) if m else 0)
    if re.search(r"may have a j\wb|the ?j\wb\W*\?", t, re.I):
        return Say("offer")
    if re.search(r"was c\w{1,3}pleted|\bba\w{1,2} ?later for an", t, re.I):
        return Say("thanks")
    if re.search(r"en you.{0,3}re d[oa]ne", t, re.I):
        return Say("bye")
    if known and re.search(YES, t, re.I):
        return Say("ask", known)
    return None


@dataclass
class Bag:
    x: float                              # origin on the picture
    y: float
    u: float                              # size of one unit in pixels

    def at(self, ux: float, uy: float) -> Tuple[int, int]:
        return int(round(self.x + ux * self.u)), int(round(self.y + uy * self.u))

    def cell(self, col: int, row: int, shift: float = 0.0) -> Tuple[int, int]:
        return self.at(CELL0[0] + col * PITCH, CELL0[1] + row * PITCH + shift)


def find_bag(lines: List[Line]) -> Optional[Bag]:
    """The open bag, from its two headings; None when it is closed."""
    right = [l for l in lines if alike(l.text, "View") > 0.7 and len(plain(l.text)) <= 6]
    for a in lines:
        if alike(a.text, "Sort By") > 0.8:
            x, span = a.center[0], SPAN
        elif re.search(r"\d ?[il1]tems\b", a.text, re.I):         # "Sort By" is hidden by another window
            x, span = a.x, SPAN - ITEMS
        else:
            continue
        for b in right:
            dx, dy = b.center[0] - x, abs(b.center[1] - a.center[1])
            if dx > 150 and dy < 0.03 * dx:
                u = dx / span
                return Bag(b.center[0] - SPAN * u, b.center[1] if span < SPAN else (a.center[1] + b.center[1]) / 2, u)
    return None


@dataclass
class Fish:
    pos: Tuple[int, int]
    text: str
    plain: bool                           # nothing but the name on it
    other: bool = False                   # another fish whose name ends the same: Candy Cane Carp isn't a Carp


def tags_only(words: str) -> bool:
    """Is this nothing but tags ("Shiny Albino")? "Candy" is one, but "Candy Cane" isn't."""
    w = plain(words).split()
    ok = [True] + [False] * len(w)
    for i in range(len(w)):
        for k in (1, 2, 3):
            if ok[i] and i + k <= len(w):
                part = " ".join(w[i:i + k])
                got = find(part, KNOWN)
                ok[i + k] |= got is not None and alike(got, part) >= (0.8 if len(part) > 4 else 1)     # "Cave" isn't "Mace"
    return ok[-1]


def scrolled(lines: List[Line], bag: Bag) -> Optional[float]:
    """How far the rows are from their places at the top of the list, from the weights."""
    turns = []
    for ln in lines:
        y = (ln.center[1] - bag.y) / bag.u
        if re.fullmatch(r"[\d.,]+ ?kg", ln.text.strip(), re.I) and LIST[0] < y < LIST[1]:
            turns.append(((y - WEIGHT - CELL0[1]) / PITCH) * 2 * np.pi)
    if len(turns) < 1:
        return None
    mean = np.exp(1j * np.array(turns)).mean()
    if abs(mean) < 0.9:                       # they don't agree: still moving
        return None
    return float(np.angle(mean) / (2 * np.pi) * PITCH)


def stacks(lines: List[Line], bag: Bag) -> Optional[int]:
    """How many tiles the search found, from "52 Items - 48 Stacks"."""
    for ln in lines:
        m = re.search(r"([\dOo]+) ?st[a-z]cks?", ln.text, re.I)
        if m and abs(ln.center[1] - bag.y) < 25 * bag.u:
            return int(re.sub("[Oo]", "0", m.group(1)))
    return None


def rows_shift(lines: List[Line], bag: Bag) -> Optional[float]:
    n = stacks(lines, bag)
    return 0.0 if n is not None and n <= COLS * ROWS else scrolled(lines, bag)    # few fish: can't scroll


def fish_in(lines: List[Line], bag: Bag, name: str) -> List[Fish]:
    """The wanted fish on the bag page that is showing, in order."""
    out = []
    want = plain(name)
    shift = rows_shift(lines, bag)
    if shift is None:
        return out
    for row in range(-1, ROWS + 1):
        y = CELL0[1] + row * PITCH + shift
        if y - 30 < LIST[0] or y + 30 > LIST[1]:                    # cut off at the edge
            continue
        for col in range(COLS):
            cx, cy = bag.cell(col, row, shift)
            r = 0.5 * PITCH * bag.u
            mine = [l for l in lines if abs(l.center[0] - cx) < r and abs(l.center[1] - cy) < r]
            words = [l for l in mine if l.center[1] < cy + 15 * bag.u                  # not the weight
                     and not re.fullmatch(r"[x\u00d7]? ?\d+", l.text.strip(), re.I)    # not "x2"
                     and l.center[1] > cy - 26 * bag.u]
            if not words:
                continue
            text = plain(rows_of(words))
            tail = " ".join(text.split()[-len(want.split()):])
            if alike(tail, want) < 0.85:
                continue
            # A tag the reader can't see (dark red "Naughty") still pushes the name down: a plain
            # fish has its name exactly in the middle.
            mid = (min(l.y for l in words) + max(l.y + l.h for l in words)) / 2
            only = len(text.split()) == len(want.split()) and alike(text, want) >= 0.85
            extra = " ".join(text.split()[:-len(want.split())])
            out.append(Fish((cx, cy), text, only and abs(mid - cy) < 4.5 * bag.u, bool(extra) and not tags_only(extra)))
    return out


class Screen:
    """The real game. The tests use a pretend one with the same methods."""

    def __init__(self) -> None:
        import mss
        self.sct = mss.mss()

    def rect(self):
        from .win32_utils import find_roblox_client_rect
        return find_roblox_client_rect()

    def focus(self) -> None:
        """Bring the game to the front without a click: a click would cast a rod that is out."""
        from .win32_utils import ensure_roblox_cast_ready, find_roblox_hwnd, user32
        if not self.ready():
            user32.SetForegroundWindow(find_roblox_hwnd())
            time.sleep(0.3)
        if not self.ready():
            ensure_roblox_cast_ready(self.rect())

    def ready(self) -> bool:
        from .win32_utils import is_roblox_foreground
        return is_roblox_foreground()

    def grab(self) -> np.ndarray:
        x, y, w, h = self.rect()
        return np.asarray(self.sct.grab({"left": x, "top": y, "width": w, "height": h}))[:, :, :3]

    def click(self, x: int, y: int) -> None:
        from .win32_utils import move_and_click
        r = self.rect()
        move_and_click(r[0] + x, r[1] + y)

    def hover(self, x: int, y: int) -> None:
        from .win32_utils import move_cursor
        r = self.rect()
        move_cursor(r[0] + x, r[1] + y)

    def key(self, vk: int, hold: float = 0.04) -> None:
        from .win32_utils import key_tap
        key_tap(vk, hold)

    def wheel(self, notches: int) -> None:
        from .win32_utils import mouse_wheel
        mouse_wheel(notches)

    def close(self) -> None:
        self.sct.close()


KEYS = {" ": 0x20, "'": 0xDE, "-": 0xBD, ".": 0xBE}


class AutoAngler:
    def __init__(self, count: int, special: bool, log: Callable[[str], None],
                 on_done: Optional[Callable[[str], None]] = None, screen=None,
                 read=screentext.read, pace: float = 1.0) -> None:
        self.count, self.special = max(0, int(count)), bool(special)      # count 0 = no limit
        self.log, self.on_done = log, on_done
        self.screen, self.read, self.pace = screen, read, pace
        self.done = 0
        self.fish = self.place = ""
        self.missing = False                    # stopped because the fish isn't in the bag
        self.message = "Starting"
        self._zoomed = 0
        self._stop = threading.Event()
        self._th: Optional[threading.Thread] = None

    # ---- start / stop
    @property
    def running(self) -> bool:
        return self._th is not None and self._th.is_alive()

    def start(self) -> None:
        if not self.running:
            self._stop.clear()
            self._zoomed = 0
            self._th = threading.Thread(target=self._run, daemon=True)
            self._th.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            why = self._work()
        except Stopped:
            why = "stopped"
        except Halt as e:
            why = str(e)
        except Exception as e:                      # never die silently
            why = f"error: {e}"
        self.message = why[:1].upper() + why[1:]
        try:
            self.log(f"Auto angler: {why} ({self.done} done)")
        finally:
            if self.on_done:
                self.on_done(why)

    # ---- small steps
    def _sleep(self, sec: float) -> None:
        if self._stop.wait(sec * self.pace):
            raise Stopped

    def _ready(self) -> None:
        """Before every click and key: only ever into Roblox."""
        told = False
        while True:
            if self._stop.is_set():
                raise Stopped
            if self.screen.rect() is None:
                raise Halt("Roblox closed")
            if self.screen.ready():
                return
            if not told:
                told, self.message = True, "Paused: click on Roblox to go on"
            self._sleep(0.3)

    def _key(self, vk: int, hold: float = 0.04) -> None:
        self._ready()
        self.screen.key(vk, hold)

    def _click(self, pos: Tuple[int, int]) -> None:
        self._ready()
        self.screen.click(*pos)

    def _look(self, x0=0.0, y0=0.0, x1=1.0, y1=1.0, words=None, big=False, size=0.0) -> List[Line]:
        """Read a part of the game window; places are in window pixels. size: enlarge smoothly."""
        self._ready()
        img = self.screen.grab()
        h, w = img.shape[:2]
        ax, ay = int(x0 * w), int(y0 * h)
        part = img[ay:int(y1 * h), ax:int(x1 * w)]
        if size:
            from PIL import Image
            part = np.ascontiguousarray(part[:, :, :3])
            part = np.asarray(Image.fromarray(part).resize((int(part.shape[1] * size), int(part.shape[0] * size)), Image.BICUBIC))
        scale = 1 if size or big and h >= 1000 or h >= 1800 else 2
        k = size or 1
        return [Line(l.text, int(round(l.x / k)) + ax, int(round(l.y / k)) + ay, int(round(l.w / k)), int(round(l.h / k)))
                for l in self.read(words(part) if words else part, scale)]

    def _middle(self, x0: float, y0: float, x1: float, y1: float, px: int, up: int = 0):
        """A part of the window, but at least px to both sides of the middle (and `up` px high from
        the bottom): the game keeps its panels the same size in small windows."""
        w, h = self.screen.rect()[2:]
        return (max(0.0, min(x0, 0.5 - px / w)), max(0.0, min(y0, 1 - up / h)) if up else y0,
                min(1.0, max(x1, 0.5 + px / w)), y1)

    def _dialog(self, way: int = 0) -> List[Line]:
        """way: 0 = the usual, 1... = other ways to read small or blurred words."""
        words, size = ((clear, 0), (clear, 3.0), (None, 3.0), (clear, 4.0))[way % 4]
        return self._look(*self._middle(0.385, 0.12, 0.66, 0.62, 330), words=words, size=size)

    # ---- talking
    def _talk(self) -> Say:
        """Press E and wait for a whole sentence."""
        for _ in range(4):
            self._key(VK_E, 0.06)
            say = self._listen(4.0)
            if say is not None:
                return say
            self._zoom_in()
        raise Halt("can't see the Angler talking, or can't read it. Stand right next to them so that E Talk shows, "
                   "zoom the camera in a bit or make the Roblox window bigger")

    def _hear(self, others: bool) -> Optional[Say]:
        for way in range(4 if others else 1):
            say = parse(rows_of(self._dialog(way)), self.fish)
            if say is not None:
                return say
        return None

    def _listen(self, sec: float, kinds: Tuple[str, ...] = ()) -> Optional[Say]:
        last = None
        for i in range(int(sec / 0.35)):
            self._sleep(0.35)
            say = self._hear(i % 3 == 2)                     # now and then: read it in other ways too
            if (say is None or say.kind not in kinds) and "thanks" in kinds:      # the "Angler Quest was completed!" banner
                say = parse(rows_of(self._look(*self._middle(0.36, 0.70, 0.64, 0.86, 260)))) or say
            if say is not None and (not kinds or say.kind in kinds):
                if say == last:                     # twice the same: the sentence is finished
                    return self._sure(say)
                last = say
        return self._sure(last)

    def _sure(self, say: Optional[Say]) -> Optional[Say]:
        """The fish's name is typed into the search: take the spelling that most readings agree on."""
        if say is not None and say.kind in ("ask", "need"):
            names = [say.fish]
            for way in range(1, 4):
                other = parse(rows_of(self._dialog(way)))
                if other is not None and other.kind == say.kind and alike(other.fish, say.fish) > 0.6:
                    names.append(other.fish)
            say.fish = max(names, key=lambda n: (names.count(n), n == say.fish))
        return say

    KEYS_OF = {"Yeah, here it is!": YES, "Not yet.": r"\bn\wt ?ye|\byet\W*\w?$", "What's the job?": r"the ?j\wb\b",
               "Nevermind.": r"never ?m|\bmind\b"}

    def _choose(self, answer: str) -> bool:
        """Click one of the numbered answers."""
        tiny = self.screen.rect()[3] < 1000
        for i in range(10):
            hits = [ln for way in (range(4) if tiny else (i,)) for ln in self._dialog(way)
                    if plain(answer) in plain(ln.text) or alike(ln.text, answer) > 0.75
                    or re.search(self.KEYS_OF[answer], ln.text.strip(), re.I)]
            if hits:                                # a box that is too tall reaches into the next answer
                self._click(min(hits, key=lambda l: l.h).center)
                return True
            self._sleep(0.3)
        return False

    ZOOMS = 2                                       # in a whole run: further in, the camera ends up in the head

    def _zoom_in(self) -> None:
        """The words are small when the camera is far out."""
        if self._zoomed >= self.ZOOMS:
            return
        self._zoomed += 1
        self._ready()
        h, w = self.screen.grab().shape[:2]
        self.screen.hover(w // 2, int(0.36 * h))
        self.screen.wheel(1)
        self._sleep(0.5)

    # ---- the bag
    def _bag_box(self):
        return self._middle(0.25, 0.55, 0.78, 1.0, 500, 480)

    def _bag(self, others: bool = False) -> Optional[Bag]:
        for size in (0, 3.0, 4.0) if others else (0,):
            bag = find_bag(self._look(*self._bag_box(), size=size))
            if bag is not None:
                return bag
        return None

    def _panel(self) -> float:
        """How bright the place of the list is: the open bag makes it dark."""
        self._ready()
        img = self.screen.grab()
        h, w = img.shape[:2]
        return float(img[max(0, h - 330):max(1, h - 130), w // 2 - min(300, w // 4):w // 2 + min(300, w // 4)].mean())

    def _open_bag(self) -> Bag:
        bag = self._bag(True)
        for _ in range(3):
            if bag is not None:
                return bag
            before = self._panel()
            self._key(VK_G)
            for i in range(5):
                self._sleep(0.35)
                bag = self._bag(i == 4)
                if bag is not None:
                    return bag
            if self._panel() < 0.75 * before:       # it is open, but can't be read: don't press G on and on
                self._key(VK_G)
                raise Halt("can't read your bag. Move other windows off it or make the Roblox window bigger")
        raise Halt("the bag didn't open (G)")

    def _close_bag(self) -> None:
        for _ in range(3):
            if self._bag(True) is None:
                return
            self._key(VK_G)
            self._sleep(0.7)
        raise Halt("the bag didn't close (G)")

    def _search(self, bag: Bag, name: str) -> None:
        for _ in range(3):
            self._click(bag.at(*SEARCH))
            self._sleep(0.3)
            for _ in range(32):
                self._key(VK_BACK, 0.01)
                self._sleep(0.012)
            for ch in name.lower():
                vk = ord(ch.upper()) if ch.isalnum() and ch.isascii() else KEYS.get(ch)
                if vk:
                    self._key(vk, 0.02)
                    self._sleep(0.045)
            self._key(VK_ENTER)                     # leaves the box, the caret goes away
            self._sleep(0.9)
            x0, y0 = bag.at(395, -12)
            x1, y1 = bag.at(700, 28)
            for size in (0, 3.0, 4.0):
                got = rows_of([l for l in self._look(*self._bag_box(), size=size)
                               if x0 < l.center[0] < x1 and y0 < l.center[1] < y1])
                if alike(got, name) >= 0.75:
                    return
        raise Halt("couldn't type into the bag's search")

    def _pick(self, name: str) -> bool:
        """Hold the wanted fish. False: none in the bag that may be used."""
        bag = self._open_bag()
        self._search(bag, name)
        special, other, unread = "", "", False
        short, before = self._to_top(bag), None
        for _page in range(80):
            lines, now = self._page(bag)
            total = stacks(lines, bag)
            found = fish_in(lines, bag, name)
            for words, big, size in ((clear, True, 0), (clear, False, 0), (None, True, 0), (None, False, 3.0), (None, False, 4.0)):
                if found or total == 0:
                    break                           # else: maybe misread, look in other ways
                more = self._look(*self._bag_box(), words=words, big=big, size=size)
                found = fish_in(more, bag, name)
            if bag.u < 0.85 and any(f.plain for f in found):      # tiny: a hidden tag moves the name by 4 px only
                found = self._agreed(found, bag, name)
            unread = unread or (total != 0 and not found)
            mine = [f for f in found if not f.other]
            special = special or (mine[-1].text.title() if mine else "")
            other = other or next((f.text.title() for f in found if f.other), "")
            good = [f for f in mine if f.plain]
            if good:
                return self._take(good[-1], name)   # sorted by weight: the lightest one here
            if short or now == before:              # end of the list
                break
            before = now
            self._wheel(bag, -1)
        if self.special and special and not mine:   # it was further up
            self._to_top(bag)
            before = None
            for _page in range(80):
                lines, now = self._page(bag)
                mine = [f for f in fish_in(lines, bag, name) if not f.other]
                if mine or now == before:
                    break
                before = now
                self._wheel(bag, -1)
        if self.special and mine:
            return self._take(mine[-1], name)
        self._only_special, self._other = special, other
        self._unread = unread and not special and not other
        return False

    def _to_top(self, bag: Bag) -> bool:
        """The list stays where it was scrolled to: go to the top. True: one row, nothing to scroll."""
        before = None
        for _ in range(12):
            lines, now = self._page(bag)
            if 0 < len(now) <= 8 and stacks(lines, bag) == len(now):
                return True
            if now == before:
                break
            before = now
            self._wheel(bag, 10)
        return False

    def _agreed(self, found: List[Fish], bag: Bag, name: str) -> List[Fish]:
        """In a tiny bag a fish only counts as plain when two enlarged pictures say so too."""
        more = [fish_in(self._look(*self._bag_box(), size=size), bag, name) for size in (3.0, 4.0)]
        near = lambda f, g: max(abs(f.pos[0] - g.pos[0]), abs(f.pos[1] - g.pos[1])) < 0.4 * PITCH * bag.u
        return [Fish(f.pos, f.text, f.plain and all(any(near(f, g) and g.plain for g in m) for m in more), f.other) for f in found]

    def _page(self, bag: Bag):
        """What the list shows once it stands still, and a short form of it for comparing."""
        for _ in range(4):
            lines = self._look(*self._bag_box(), size=0 if bag.u >= 0.85 else 3.0)
            if rows_shift(lines, bag) is not None:
                break
            self._sleep(0.25)                       # still moving (or empty)
        top, end = bag.at(0, LIST[0])[1], bag.at(0, LIST[1])[1]
        return lines, sorted((plain(l.text), (l.center[1] + 2) // 6) for l in lines
                             if top < l.center[1] < end and re.search(r"\dkg$", l.text, re.I))

    def _wheel(self, bag: Bag, notches: int) -> None:
        self._ready()
        self.screen.hover(*bag.at(CELL0[0] + 4 * PITCH, 175))
        for _ in range(abs(notches)):
            self._ready()
            self.screen.wheel(1 if notches > 0 else -1)
            self._sleep(0.03)
        self.screen.hover(*bag.at(76, 175))         # beside the fish: no price tag over them
        self._sleep(0.45)

    def _take(self, fish: Fish, name: str) -> bool:
        """Click the fish and make sure it is in hand (read while the bag still blurs the game)."""
        for _ in range(3):
            self._click(fish.pos)
            self._sleep(0.6)
            held = self._holding(name)
            if held == "other":
                self._click(fish.pos)               # put it away again
                raise Halt(f"that wasn't a {name} but another fish, so it was put back")
            if held == "special" and not self.special:
                self._click(fish.pos)               # put it away again
                raise Halt(f"that {name} turned out to be a special one, so it was put back")
            if held:
                return True                         # else: it was in hand already and was put away
        raise Halt(f"can't see the {name} in your hand, so nothing was handed in")

    def _holding(self, name: str) -> str:
        """"plain", "special", "other" (another fish) or "": the name of the held fish floats over the character, a
        special fish has its tag on a line of its own between the player's name and the fish's.
        One reading can miss that line, so "plain" needs a few more that don't see it either."""
        box = self._middle(0.36, 0.40, 0.64, 0.66, 330)
        for words, big in ((clear, True), (None, True), (colour, True), (None, False), (clear, False)) * 2:
            got = self._held(self._look(*box, words=words, big=big), name)
            if got == "plain" and any(self._held(self._look(*box, words=w, size=k), name) == "special"
                                      for w, k in ((clear, 3.0), (None, 3.0), (clear, 4.0))):
                return "special"
            if got:
                return got
            self._sleep(0.1)
        return ""

    @staticmethod
    def _held(lines: List[Line], name: str) -> str:
        for ln in lines:
            got = plain(ln.text)
            if "?" in ln.text:
                continue
            if alike(got, name) >= 0.8:
                over = [l for l in lines if len(plain(l.text)) >= 3 and 0.5 * ln.h < ln.center[1] - l.center[1] < 3.2 * ln.h]
                tag = any(find(l.text, KNOWN) for l in over if "@" not in l.text and "(" not in l.text)
                return "special" if tag or len({round(l.center[1] / max(8, ln.h)) for l in over}) >= 2 else "plain"
            if got.endswith(" " + plain(name)) or alike(" ".join(got.split()[-len(plain(name).split()):]), name) >= 0.8:
                return "special" if tags_only(" ".join(got.split()[:-len(plain(name).split())])) else "other"
        return ""

    # ---- the loop
    def _work(self) -> str:
        own = self.screen is None
        if own:
            why = screentext.available()
            if why:
                return f"can't read text on this PC ({why})"
            self.screen = Screen()
        try:
            if self.screen.rect() is None:
                return "Roblox not found"
            self.screen.focus()
            self._sleep(0.4)
            if self._bag() is not None:
                self._close_bag()
            misses = 0
            while not self.count or self.done < self.count:
                before = self.done
                self._step()
                misses = 0 if self.done > before or self._waited else misses + 1
                if misses >= 6:
                    return "the Angler didn't take the fish"
            return "all quests done"
        except Halt:
            if self.screen.rect() is not None and self._bag() is not None:
                self._close_bag()
            raise
        finally:
            if own:
                self.screen.close()

    def _step(self) -> None:
        self._waited = False
        self.message = "Talking to the Angler"
        say = self._talk()
        if say.kind == "wait":
            self._waited = True
            left = say.seconds + 1 if say.seconds else 15
            while left > 0:
                self.message = f"Next quest in {left} s"
                self._sleep(1.0)
                left -= 1
            return
        if say.kind == "offer":
            if not self._choose("What's the job?"):
                return
            say = self._listen(6.0, ("need",)) or say
            if say.kind == "need":
                self.fish, self.place = say.fish, say.place
                self.log(f"Auto angler: new quest, {say.fish}" + (f" from {say.place}" if say.place else ""))
                self._sleep(3.0)                    # let the talk end
                if self._hand_in(say.fish, first=True):
                    return
                self._ask_again(say.fish)
            return                                  # not understood: the next talk asks for the fish
        if say.kind == "hold":
            self._choose("Nevermind.")
        if say.kind != "ask":
            self._sleep(1.5)
            return
        if alike(say.fish, self.fish) < 0.8:
            self.place = ""                         # an older quest: it no longer says where
        self.fish = say.fish
        self._choose("Not yet.")
        self._sleep(2.2)
        self._hand_in(say.fish)

    def _ask_again(self, name: str) -> None:
        """The fish of a new quest isn't in the bag. Was its name read right? Asking is free."""
        self.message = "Talking to the Angler"
        try:
            say = self._talk()
        except Halt:
            raise self._none(name)
        if say.kind != "ask":
            raise self._none(name)
        self._choose("Not yet.")
        self._sleep(2.2)
        if alike(say.fish, name) > 0.95:
            raise self._none(name)
        self.fish = say.fish
        self._hand_in(say.fish)

    def _none(self, name: str) -> Halt:
        self.missing = True
        if self._unread:
            return Halt(f"couldn't read the {name} in your bag. Press Start to try again")
        where = f" from {self.place}" if self.place else ""
        if self._other and not self._only_special:
            return Halt(f"you have no {name}: {self._other} is another fish. Catch a {name}{where}, "
                        "then press Start again: the quest stays open")
        return Halt(f"your {name} is a special one ({self._only_special}), so it was kept. "
                    "Turn on \"Also hand in special fish\" to use it" if self._only_special
                    else f"you have no {name}. Catch one{where}, then press Start again: the quest stays open")

    def _hand_in(self, name: str, first: bool = False) -> bool:
        """False: a new quest's fish wasn't found (first=True only)."""
        self.message = f"Looking for {name} in your bag"
        self._only_special, self._other, self._unread = "", "", False
        found = self._pick(name)
        self._close_bag()
        if not found:
            if first and not self._only_special and not self._unread:
                return False
            raise self._none(name)
        self.message = f"Handing in {name}"
        say = self._talk()
        if say.kind != "ask" or alike(say.fish, name) < 0.8:
            return True
        if not self._choose("Yeah, here it is!"):
            return True
        say = self._listen(9.0, ("thanks", "hold"))
        if say is not None and say.kind == "thanks":
            self.done += 1
            self.fish = ""                          # the next question is about another fish
            self.log(f"Auto angler: handed in {name} (quest {self.done})")
        elif say is not None:
            self._choose("Nevermind.")
        self._sleep(2.0)
        return True
