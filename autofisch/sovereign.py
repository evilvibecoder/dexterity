"""Recharge: fills up the Power Level of a Keeperbound rod at the Keepers Altar with Enchant Relics.

You stand at the altar at night with the rod in slot 1 and Enchant Relics in a hotbar slot. Loop:
hold the rod and measure its power (the length of the bar above the hotbar), hold the relic, press E,
read the window the altar opens, click, look whether the power went up.

A relic can't be got back, so it only clicks when the rod has a power bar (only Keeperbound ones do)
and the window says it takes a plain Enchant Relic to refill power. Anything else: Cancel and stop.
On a rod that isn't Keeperbound the same relic would replace its enchant.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Callable, List, Optional, Tuple

import numpy as np

from . import screentext
from .angler import VK_E, AutoAngler, Halt
from .screentext import Line, plain


def like(word: str, want: str, least: float = 0.8) -> bool:
    return SequenceMatcher(None, word, want).ratio() >= least


def has(words: List[str], *want: str) -> bool:
    """These words, one after the other (a letter or two may be read wrong)."""
    n = len(want)
    return any(all(like(words[i + k], want[k]) for k in range(n)) for i in range(len(words) - n + 1))


def power_bar(img: np.ndarray) -> Optional[float]:
    """The power of the held rod (0 to 100) from the length of its thin violet bar above the hotbar,
    None when there is none. Only Keeperbound rods have that bar. img: the whole game window, BGR.
    The bar is centred in the window, so where it starts tells how long it is when full."""
    h, w = img.shape[:2]
    top = int(0.78 * h)
    part = img[top:int(0.96 * h), int(0.15 * w):int(0.85 * w), :3].astype(np.int16)
    b, g, r = part[:, :, 0], part[:, :, 1], part[:, :, 2]
    fill = (b > 210) & (b - g > 65) & (r > 75) & (r - g > -25)
    mid = w / 2 - int(0.15 * w)
    t0, t1 = int(mid - 0.062 * h), int(mid + 0.062 * h)         # the words stand here, over the bar
    rows = []
    for y in range(fill.shape[0]):
        if fill[y, t0 - max(4, int(0.02 * h)):t0].mean() > 0.6:
            words = np.flatnonzero(fill[y, t0:t1])
            fill[y, t0:t0 + (words[-1] + 1 if len(words) else 0)] = True
        x = np.flatnonzero(fill[y])
        if len(x) < 0.01 * h:
            continue
        cut = np.flatnonzero(np.diff(x) > 0.03 * h)             # a mouse pointer may hide a bit
        a, z = np.r_[x[0], x[cut + 1]], np.r_[x[cut], x[-1]]
        k = int(np.argmax(z - a))
        full = 2 * (mid - a[k])
        if 0.36 * h < full < 0.85 * h and z[k] - a[k] <= 1.02 * full:
            inside = fill[y, a[k]:z[k] + 1]
            if inside[: max(3, int(0.3 * full))].mean() > 0.9:
                rows.append((y, a[k], z[k] + 1, full))
    best: List[tuple] = []
    run: List[tuple] = []
    for row in rows:                                            # rows that belong together
        run = run + [row] if run and row[0] == run[-1][0] + 1 and abs(row[1] - run[0][1]) <= 0.002 * h + 1 else [row]
        if len(run) > len(best):
            best = run
    if not best or best[-1][0] + 2 < fill.shape[0] and fill[best[-1][0] + 2:, best[0][1]:best[0][1] + 8][:int(0.006 * h)].mean() > 0.5:
        return None                                             # a slanted stripe goes on below
    if not 0.003 * h <= len(best) <= 0.016 * h + 1:             # thicker: something of the scenery
        return None
    start = float(np.median([q[1] for q in best]))
    end = float(np.median([q[2] for q in best]))
    full = 2 * (mid - start)
    y0, y1 = best[0][0], best[-1][0] + 1
    words = g[y0:y1, max(0, t0):t1]                             # "81% Power" stands on it, always
    if words.max() - np.median(g[y0:y1, int(start):max(int(end), int(start) + 1)]) < 22:
        return None
    rest = b[y0:y1, int(end + 0.006 * h):int(start + full - 0.006 * h)]
    if rest.shape[1] >= 3 and np.median(rest) > 130:            # the empty part is dark
        return None
    return round(min(100.0, max(0.0, 100 * (end - start) / full)), 1)


class Ask:
    """The window of the altar."""

    def __init__(self, lines: List[Line]) -> None:
        self.words = plain(" ".join(ln.text for ln in lines)).split()
        self.yes = self.no = None                        # where its two buttons are
        for ln in lines:
            w = plain(ln.text).split()
            if len(w) == 1 and like(w[0], "cancel"):
                self.no = ln.center
            elif len(w) == 1 and like(w[0], "enchant"):
                self.yes = ln.center
            elif len(w) == 2 and like(w[0], "cancel") and like(w[1], "enchant"):      # read as one line
                self.no, self.yes = (ln.x + int(0.18 * ln.w), ln.center[1]), (ln.x + int(0.80 * ln.w), ln.center[1])
        self.open = self.no is not None and self.yes is not None
        self.refills = has(self.words, "replenish") and has(self.words, "power", "level")
        # "using Enchant Relic": others say "using Cosmic Relic", mutated ones have a word in between
        w = self.words
        self.plain_relic = any(like(w[i], "using") and like(w[i + 1], "enchant") and like(w[i + 2], "relic", 0.6)
                               for i in range(len(w) - 2))


class Recharger(AutoAngler):
    """Works like the Auto Angler (start, stop, running, message, done) and uses its way to look and click."""

    def __init__(self, slot: str, most: int, target: float, log: Callable[[str], None], on_done=None, screen=None,
                 read=screentext.read, pace: float = 1.0) -> None:
        super().__init__(most, False, log, on_done, screen, read, pace)
        self.slot, self.target = str(slot or ""), min(100.0, max(1.0, float(target)))
        self.power: Optional[float] = None

    def _run(self) -> None:
        log, self.log = self.log, lambda m: None
        try:
            super()._run()
        finally:
            self.log = log
            log(f"Recharge: {self.message} ({self.done} relics used)")

    # ---- looking
    def _read_power(self) -> Optional[float]:
        """Two looks that agree."""
        last = None
        for _ in range(8):
            self._ready()
            v = power_bar(self.screen.grab())
            if v is not None and last is not None and abs(v - last) <= 0.7:
                return v
            last = v
            self._sleep(0.15)
        return None

    def _rod_power(self) -> Optional[float]:
        v = self._read_power()
        if v is None:                                    # the rod isn't held (its key would put a held one away)
            self._key(0x31)
            self._sleep(0.8)
            v = self._read_power()
        return v

    def _window(self) -> Optional[Tuple[Ask, bool, bool]]:
        """The window of the altar: (where its buttons are, it takes a plain relic, it says "refills").
        Small words are read in several sizes; what counts is what two looks say."""
        asks: List[Ask] = []
        for i in range(12):
            a = Ask(self._look(0.28, 0.18, 0.72, 0.82, size=(3.0, 2.0, 4.0, 5.0)[i % 4]))
            if a.open:
                if asks and max(abs(a.yes[0] - asks[-1].yes[0]), abs(a.yes[1] - asks[-1].yes[1])) > 12:
                    asks = []                            # still opening
                asks.append(a)
                plain_relic = sum(q.plain_relic for q in asks) >= 2
                refills = any(q.refills for q in asks)
                if plain_relic and refills or len(asks) >= 6:
                    return a, plain_relic, refills
            self._sleep(0.25)
        return (asks[-1], sum(q.plain_relic for q in asks) >= 2, any(q.refills for q in asks)) if len(asks) >= 2 else None

    # ---- the work
    def _work(self) -> str:
        if self.screen is None:
            why = screentext.available()
            if why:
                return f"can't read text on this PC ({why})"
            from .angler import Screen
            self.screen = Screen()
        self.screen.focus()
        if len(self.slot) != 1 or self.slot not in "3456789":
            raise Halt("pick the slot of your Enchant Relics first (3 to 9)")
        self._ready()
        self.message = "Reading your rod's power"
        self.power = self._rod_power()
        if self.power is None:
            raise Halt("can't see your rod's power. Is a Keeperbound rod in slot 1?")
        while True:
            if self.power >= self.target - 0.8:              # it is measured to about half a percent
                return f"done, your rod has {self.power:.0f}% power"
            if self.done >= self.count:
                return f"used {self.done} relics, your rod has {self.power:.0f}% power"
            self.message = f"{self.power:.0f}% power, using a relic"
            self._key(ord(self.slot))
            self._sleep(0.8)
            self._key(VK_E, 0.5)
            seen = self._window()
            if seen is None:
                raise Halt("the altar didn't open. Stand right at it, at night, with relics in that slot")
            ask, plain_relic, refills = seen
            # In a small window the line about the power can't be read. The rod's power bar, seen right
            # before with this rod in the hand, says the same: it is Keeperbound.
            if not plain_relic:
                self._click(ask.no)
                raise Halt("no relic used: only plain Enchant Relics are used, and that slot has something else")
            if not refills and self.screen.rect()[3] >= 1000:
                self._click(ask.no)
                raise Halt("no relic used: the altar's window doesn't say it refills power")
            self._click(ask.yes)
            self.done += 1
            self._sleep(4.0)                             # its show
            before, self.power = self.power, None
            for _ in range(3):
                self.power = self._rod_power()
                if self.power is not None and self.power > before + 0.5:
                    break
                self._sleep(1.5)
            if self.power is None:
                raise Halt("can't see your rod's power any more")
            if self.power <= before + 0.5 and not 38 < before < 63:       # there the words hide the bar's end
                raise Halt(f"the last relic didn't add power ({self.power:.0f}%)")
