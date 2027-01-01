"""
MiguRod's reel  (FischMacro / elderclock).

A pink track with a light outline, a loaf of bread as the bar and a pale pink post as the marker. Slashes, shown
beforehand by (!) signs in the track, cut pieces off the bar; the piece that falls off is not part of it any more.
Measured on public videos of the rod. The warnings aren't dodged and Final Battle's counter key isn't pressed.
"""
from __future__ import annotations

import numpy as np

from .tryhard import Post


class Migu(Post):
    name = "migu"
    HALF = 14.0
    COLOUR = (250, 215, 204)
    CLEAR = 22.0
    KEEP = 0.05                         # cuts make the bar shorter
    least = 0.03
    flat = 22.0                         # its progress bar goes from red to gold
    empty = 165.0

    def _look(self, I, c, s):
        """The upper part only: a piece that was cut off drops out of there at once."""
        return np.median(self._rows(I, c, s, -13, -7), axis=0)

    def sure(self, I, y0, y1, s, bar):
        if self.post < 0.55 or self.gain < 0.5 or self.contrast < 25:
            return False
        inner, outer = self.parts(I, y0, y1, s, bar, 0.02)
        if outer.shape[1] < 20 * s:
            return False
        if self.post > 0.8 and self.gain > 0.6 and self._track(I, [(y0 + y1) / 2], s)[0] > 0.4:
            return True                                     # the rod's skins colour the rest, the post stays
        r, g, b = np.median(outer.reshape(-1, 3), axis=0)
        r2, g2, b2 = np.median(inner.reshape(-1, 3), axis=0) if inner.size else (0, 0, 0)
        return r > 150 and r - g > 80 and r - b > 60 and g2 - g > 40 and r2 > b2 + 40       # pink, and bread
