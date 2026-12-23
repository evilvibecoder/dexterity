"""Halibut Harpoon support for the Auto engine.

Halibut's harpoons land on a spot marked with a gold (!) badge above the track; a harpoon only
counts while the fish is inside the bar there. This finds the badge (detector.py's
detect_halibut_exclamation, tuned on real Halibut frames) and moves the aim point so the bar
covers the fish AND the (!) when both fit. Aiming logic ported from the legacy controller.

It also runs with any other rod: the badge needs a gold circle with a black "!" seen on 2
frames in a row, and until harpoons have been confirmed a few times it only ever aims where
the fish stays inside the bar, so a lookalike in the scenery can't pull the bar off the fish.
"""
from __future__ import annotations

from typing import Optional

from .detector import HalibutHarpoonDetector, detect_halibut_exclamation

HOLD_AFTER = 0.72          # keep covering the spot this long after the badge goes (arrows landing)
SURE_AFTER = 3             # confirmed badges before far (!) are chased too (it's a Halibut)


class HarpoonAim:
    def __init__(self, always_sure: bool = False) -> None:
        self.always_sure = always_sure
        # the badge is gold only on the Pufferfish skin; default is blue, Krakenling/Mastery green
        self._skins = HalibutHarpoonDetector() if always_sure else None
        self.confirmed = 0                 # badges confirmed this session
        self.reset()

    def reset(self) -> None:
        if self._skins is not None:
            self._skins.reset()
        self._active: Optional[float] = None
        self._pending: Optional[float] = None
        self._pending_hits = 0
        self._last_t: Optional[float] = None
        self._far_t: Optional[float] = None

    @property
    def sure(self) -> bool:
        return self.always_sure or self.confirmed >= SURE_AFTER

    @property
    def active(self) -> bool:
        return self._active is not None

    def look(self, strip_rgb, fish_x: Optional[float], now: float, track_rgb=None) -> None:
        """Feed one capture of the strip above the track (same width as the track).
        track_rgb = the track just below it (Halibut profile only: finds every skin's badge)."""
        ex = None
        try:
            if strip_rgb is not None and strip_rgb.shape[0] >= 12:
                ex = detect_halibut_exclamation(strip_rgb, fish_x)
            if ex is None and self._skins is not None and track_rgb is not None:
                ex = self._skins.detect(track_rgb, strip_rgb).excl_x
        except Exception:
            ex = None
        if ex is not None:
            if self._active is not None and abs(ex - self._active) < 0.08:
                self._active = 0.65 * ex + 0.35 * self._active
                self._last_t = now
                self._pending, self._pending_hits = None, 0
                return
            if self._pending is not None and abs(ex - self._pending) < 0.05:
                self._pending_hits += 1
            else:
                self._pending, self._pending_hits = ex, 1
            if self._pending_hits >= 2:
                self._active, self._last_t, self._far_t = ex, now, None
                self._pending, self._pending_hits = None, 0
                self.confirmed += 1
        else:
            self._pending, self._pending_hits = None, 0
            if self._active is not None and self._last_t is not None and now - self._last_t > HOLD_AFTER:
                self._active, self._last_t, self._far_t = None, None, None

    def target(self, fish_x: float, bar_c: float, bar_w: float, now: float) -> float:
        """Where the bar should aim: the fish, or a point that also covers the (!)."""
        if self._active is None or bar_w <= 0:
            return fish_x
        ex = self._active
        half = bar_w * 0.5
        m = min(0.026, bar_w * 0.10)
        lo = max(half, max(fish_x, ex) - (half - m))
        hi = min(1.0 - half, min(fish_x, ex) + (half - m))
        if lo <= hi:                                   # both fit with margin: park calmly
            mid = 0.5 * (lo + hi)
            c = max(lo, min(hi, bar_c))
            self._far_t = None
            return 0.72 * c + 0.28 * mid
        if abs(ex - fish_x) <= bar_w * 0.92:           # tight fit: centre between them
            self._far_t = None
            return max(half, min(1.0 - half, 0.5 * (fish_x + ex)))
        if not self.sure:                              # far (!) and not sure it's a Halibut
            return fish_x
        if self._far_t is None:
            self._far_t = now
        if now - self._far_t <= 1.15:                  # reach for it briefly, edge toward fish
            toward = 1.0 if fish_x > ex else -1.0
            edge = max(0.02, half - min(0.038, bar_w * 0.14))
            return max(half, min(1.0 - half, ex + toward * edge))
        return fish_x
