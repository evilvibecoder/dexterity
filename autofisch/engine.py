"""
FischMacro reel engine v6  (elderclock)

Cast -> shake (Enter) -> reel -> recast, driven by the color-agnostic ReelVision.
The PD reel controller is Hafizhvito's ReelController (MIT); everything else here is new.

Flow fixes over the old engine:
  * The minigame must be seen in 2 frames in a row before reeling starts (no ghost bars),
    and the reel only ends after the minigame has been gone for 0.35 s (no early exits).
  * Instant catches: when the shake prompt was seen and then disappears for a while without
    any minigame showing up, the rod is ready again -> recast right away instead of waiting
    for the long timeout.
  * Swallowed clicks: if the bar keeps moving the wrong way for 0.3 s, the press is re-sent.
"""

from __future__ import annotations

import csv
import os
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

import numpy as np

from .config import AppConfig
from .controller import ReelController
from .detector import DetectionResult, detect_shake_button
from .halibut import HalibutVision, read_progress
from .harpoon import HarpoonAim
from .lemon import LemonSqueeze, LemonVision
from .lullaby import BeatSteer, LullabyVision
from .oppressor import OPP_MODE, Parry
from .rodpresets import RESIZES
from .requiem import PacedSteer
from .skins import REQUIEM_MODE, SKINS, SkinVision
from .fit import AutoScale, reel_rect
from .catchtext import CatchJudge
from .customrod import CUSTOM_MODE, CustomVision
from .stellar import STELLAR_MODE, StellarVision, ZodiacWheel
from .state_machine import BotState, BotTelemetry
from .vision import SEARCH_Y0, ReelVision
from .waraxe import WAR_MODE, TwinReel
from .castmeter import CastMeter
from .steady import SteadyReel
from .hotbar import band_region, equipped_slot
from .totems import TotemRunner
from .pinion import CLICK_LAG, NoteTracker, PinionVision
from .win32_utils import (
    NAV_KEY_MAP,
    VK_OEM_5,
    VK_RETURN,
    begin_high_res_timer,
    end_high_res_timer,
    ensure_roblox_cast_ready,
    find_roblox_client_rect,
    find_roblox_hwnd,
    get_cursor_pos,
    is_roblox_foreground,
    lower_roblox_graphics,
    zoom_camera_in,
    key_tap,
    mouse_down,
    mouse_up,
    move_and_click,
    move_cursor,
    right_down,
    right_up,
)

try:
    import mss
except Exception:          # pragma: no cover
    mss = None


@dataclass
class EngineTelemetry(BotTelemetry):
    progress: Optional[float] = None
    reel_time: float = 0.0
    lost: int = 0
    vision_reason: str = ""
    notes_caught: int = 0
    notes_missed: int = 0
    perfect_casts: int = 0
    last_cast_fill: Optional[float] = None


LEMON_MODE = "rod:lemonade_serenade"


class QuickRecast:
    """Without perfect cast: cast again the moment a fish is in. The live game takes that click; if
    it ever doesn't (twice), go back to the normal wait for the rest of the session."""

    def __init__(self) -> None:
        self.ignored = 0
        self.after_fish = False

    @property
    def on(self) -> bool:
        return self.ignored < 2

    def wait(self, normal: float, tap: bool = False) -> float:
        self.after_fish = True
        return 0.0 if self.on and (tap or normal <= 0.9) else normal    # longer = the player's own choice

    def tap(self) -> float:
        """Shortest click that casts. Live: 0.15 s always did, 0.10 s now and then, 0.06 s never."""
        return 0.18 + 0.10 * min(2, self.ignored)


class FischEngine:
    """Same public surface as autofisch.state_machine.FishingBot."""

    CONFIRM_FRAMES = 4          # same track, same bar size, 4 frames in a row (no fake bites)
    ODD_FRAMES = 10         # another bar size than the preset says (other rod in hand, enchants): ~0.25 s
    SPARE_FRAMES = 20       # a normal reel although the preset's rod has one of its own: ~0.45 s
    PEEK = 2.0              # s to wait for a reel that seemed to be on already at the start
    LOST_AFTER = 0.65           # minigame must be gone this long before the reel counts as over
    NO_CAST_RETRY = 2.5          # s without meter, prompt or minigame = the game ignored the cast
    NO_CAST_PLAIN = 5.0          # the same without perfect cast, where the meter is easily missed
    SHAKE_GONE_RECAST = 2.2      # s without a shake prompt after one was seen
    MAX_REEL = 90.0

    def __init__(self, config: AppConfig, debug_dir: Optional[Path] = None) -> None:
        self.config = config
        self.debug_dir = debug_dir
        self._debug_home = debug_dir
        self._lock = threading.Lock()
        self._telemetry = EngineTelemetry(message="Ready")
        self._thread: Optional[threading.Thread] = None
        self._stale: Optional[threading.Thread] = None     # thread that outlived stop()
        self._stop = threading.Event()
        self._mouse_is_down = False
        self._right_is_down = False
        self._nav_active = False
        self._debug_saved = 0
        self._wait_saved = 0
        self._cast_saved = 0
        self.judge = CatchJudge()               # was it really caught? see catchtext.py
        self._reel = None                       # the reel that is going on: see _on_hook
        self._scaler: Optional[AutoScale] = None
        self._scales = 0
        self.new_fit = None                     # auto scale found the reel elsewhere: for the window to save

    # ---------------------------------------------------------------- public API
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_telemetry(self) -> EngineTelemetry:
        with self._lock:
            t = self._telemetry
            return EngineTelemetry(
                state=t.state, fps=t.fps, catches=t.catches, holding_mouse=t.holding_mouse,
                roi_rect=t.roi_rect, roblox_found=t.roblox_found, detection=t.detection,
                control=t.control, message=t.message, progress=t.progress,
                reel_time=t.reel_time, lost=t.lost, vision_reason=t.vision_reason,
                notes_caught=t.notes_caught, notes_missed=t.notes_missed,
                perfect_casts=t.perfect_casts, last_cast_fill=t.last_cast_fill)

    def _prune_debug(self) -> None:
        try:
            if self.debug_dir is not None and self.debug_dir.exists():
                files = sorted(self.debug_dir.iterdir(), key=lambda p: p.stat().st_mtime)
                for old in files[:-150]:
                    old.unlink()
        except Exception:
            pass

    def start(self, preview_only: bool = False) -> None:
        if self.is_running:
            return
        if self._stale is not None:             # a slow stop() gave up waiting: let that thread end
            self._stale.join(timeout=10.0)      # first, or clearing _stop would bring it back to life
            if self._stale.is_alive():
                self._set(message="Still stopping - try again in a moment")
                return
            self._stale = None
        self.judge.settle()
        self._reel = None
        self._debug_saved = 0
        self._wait_saved = 0
        self._cast_saved = 0
        self._prune_debug()
        self._stop.clear()
        with self._lock:
            t0 = self._telemetry
            keep_c, keep_l = t0.catches, t0.lost
            self._telemetry = EngineTelemetry(catches=keep_c, lost=keep_l, perfect_casts=t0.perfect_casts,
                                              state=BotState.PREVIEW if preview_only else BotState.CASTING)
        self._thread = threading.Thread(target=self._run, args=(preview_only,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._scaler is not None:
            self._scaler.stop()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                self._stale = self._thread
        self._thread = None
        self._release_all()
        with self._lock:
            self._telemetry.state = BotState.STOPPED
            self._telemetry.holding_mouse = False
            self._telemetry.message = "Stopped"

    def reload_detector(self) -> None:      # kept for API compatibility
        pass

    # ---------------------------------------------------------------- helpers
    def _set(self, **kw) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self._telemetry, k, v)

    def _count(self, change: Tuple[int, int]) -> int:
        """Adds (caught, got away) to the totals; returns the catches."""
        with self._lock:
            self._telemetry.catches = max(0, self._telemetry.catches + change[0])
            self._telemetry.lost = max(0, self._telemetry.lost + change[1])
            return self._telemetry.catches

    def _on_hook(self):
        """(window, progress) of the reel that was still going when the loop ended."""
        r, self._reel = self._reel, None
        if r is None or r[2] - r[1] < 0.6:
            return None
        rect, _start, seen, hist = r
        return rect, max([p for t, p in hist if t >= seen - 1.0], default=0.0)

    def _find_scale(self) -> None:
        """A bite, but no reel: maybe this game shows it in another place or size. Look for it."""
        if self._scales >= 5 or (self._scaler is not None and self._scaler.is_alive()):
            return
        self._scales += 1

        def done(fit, _text):
            if fit is None or self._stop.is_set() or self._telemetry.state == BotState.REELING:
                return
            fit = [] if fit[2:] == [0.0, 0.0, 1.0, 1.0] else fit
            if fit != self.config.reel_fit:
                self.config.reel_fit = self.new_fit = fit
        self._scaler = AutoScale(find_roblox_client_rect, done, lambda _t: None, secs=60.0)
        self._scaler.start()

    @property
    def _fitting(self) -> bool:
        """Auto scale is looking at something that may be the reel right now: don't cast over it."""
        s = self._scaler
        return s is not None and s.is_alive() and s.close

    def _hold(self, on: bool) -> None:
        if on and not self._mouse_is_down:
            mouse_down()
            self._mouse_is_down = True
        elif not on and self._mouse_is_down:
            mouse_up()
            self._mouse_is_down = False

    def _hold_right(self, on: bool, again: bool = False) -> None:
        """Right mouse button: Bellona's Waraxe steers its second reel with it."""
        if again and on == self._right_is_down:         # Roblox may have swallowed the last one
            if on:
                right_up()
            else:
                right_down()
            time.sleep(0.010)
            self._right_is_down = not on
        if on and not self._right_is_down:
            right_down()
        elif not on and self._right_is_down:
            right_up()
        self._right_is_down = on

    def _click_sign(self, rect, x: int, y: int) -> None:
        """Stellarwave: one click on a zodiac sign, then the cursor goes back off the reel."""
        rx, ry, rw, rh = rect
        self._hold(False)
        cx, cy = get_cursor_pos()                       # a safe spot, picked when the reel came up
        if not (0.22 * rw <= cx - rx <= 0.78 * rw and 0.16 * rh <= cy - ry <= 0.60 * rh):
            cx, cy = rx + rw // 2, ry + int(0.36 * rh)
        move_and_click(x, y)
        time.sleep(0.008)
        move_cursor(cx, cy)

    def _reclick(self, hold: bool) -> None:
        """Re-send a press/release that Roblox may have swallowed."""
        if hold:
            mouse_up()
            time.sleep(0.012)
            mouse_down()
            self._mouse_is_down = True
        else:
            mouse_down()
            time.sleep(0.010)
            mouse_up()
            self._mouse_is_down = False

    def _release_all(self) -> None:
        try:
            if self._mouse_is_down:
                mouse_up()
            if self._right_is_down:
                right_up()
        except Exception:
            pass
        self._mouse_is_down = self._right_is_down = False
        # only while Roblox is in front: elsewhere the key would be typed into another app and
        # Roblox would stay in UI navigation (kept in _nav_active, so the next start knows)
        if self._nav_active and is_roblox_foreground():
            try:
                key_tap(NAV_KEY_MAP.get(self.config.shake_nav_key, VK_OEM_5), hold_sec=0.03)
            except Exception:
                pass
            self._nav_active = False

    def _sleep(self, sec: float) -> bool:
        return not self._stop.wait(max(0.0, sec))

    @staticmethod
    def _grab(sct, left: int, top: int, width: int, height: int) -> np.ndarray:
        raw = sct.grab({"left": left, "top": top, "width": width, "height": height})
        arr = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
        return np.ascontiguousarray(arr[:, :, 2::-1])

    def _save_debug(self, img: np.ndarray, tag: str) -> None:
        if self.debug_dir is None or (self._debug_saved >= 40 and tag != "flip"):
            return
        self._debug_saved += 1
        path = self.debug_dir / f"{time.strftime('%H%M%S')}_{int(time.time() * 1000) % 1000:03d}_{tag}.png"

        def work():
            try:
                from PIL import Image
                self.debug_dir.mkdir(parents=True, exist_ok=True)
                Image.fromarray(img).save(path)
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _progress_row(img: np.ndarray, y: int, x0: int, x1: int, gap: int):
        """Read one row as the progress bar: (fill or None, True when an edge proves it)."""
        if y - gap < 0 or y + 2 >= img.shape[0]:
            return None, False
        row = img[y, x0:x1, :3].astype(np.int16)
        n = row.shape[0]
        k = max(2, n // 40)
        ref_l, ref_r = np.median(row[:k], axis=0), np.median(row[-k:], axis=0)
        diff = float(np.abs(ref_l - ref_r).sum())
        if diff >= 150 and ref_l.sum() > ref_r.sum():
            # part filled: ONE sharp step, the left colour before it and the right one after.
            # nearest colour, not "differs from the right end": the empty part is see-through
            left = np.abs(row - ref_l).sum(axis=1) < np.abs(row - ref_r).sum(axis=1)
            fill = int(left.sum())
            if float((left == (np.arange(n) < fill)).mean()) < 0.97:
                return None, False
            a, b = row[max(0, fill - 3)], row[min(n - 1, fill + 2)]
            if float(np.abs(a - b).sum()) < 0.6 * diff:
                return None, False
            return fill / float(n), True
        lum = row.mean(axis=1)
        above = float(np.median(img[y - gap, x0:x1, :3]))
        lo, hi = np.percentile(lum, 3), np.percentile(lum, 97)
        if lo > 200 and hi - lo < 25 and lo - above >= 25:      # even white, scene is not
            return 1.0, False
        if hi < 100 and hi - lo < 50:
            return 0.0, False
        return None, False

    @staticmethod
    def _find_progress(img: np.ndarray, vr, known_f: Optional[float]):
        """Progress under the track, found by looking for the row with one sharp filled/empty
        step instead of assuming a fixed offset (it changes with camera zoom / UI scale).
        Returns (fill 0..1 or None, offset factor used or None)."""
        try:
            ty0, ty1 = vr.track_rows
            tx0, tx1 = vr.track_cols
            th = ty1 - ty0 + 1
            cx = 0.5 * (tx0 + tx1)
            half = 0.27 * (tx1 - tx0) * 0.97
            x0, x1 = int(cx - half), int(cx + half)
            if x0 < 0 or x1 >= img.shape[1] or x1 - x0 < 20:
                return None, None
            gap = max(3, int(0.3 * th))
            read = FischEngine._progress_row
            if known_f is not None:
                p, _ = read(img, int(ty1 + known_f * th), x0, x1, gap)
                if p is not None:
                    return p, known_f
            full = []
            hits = []
            for ff in np.arange(0.7, 2.05, 0.05):
                p, sure = read(img, int(ty1 + ff * th), x0, x1, gap)
                if sure:
                    # the bar is a rectangle: same fill on several rows (a slanted scene
                    # edge moves sideways from row to row)
                    if hits and abs(hits[-1][-1][1] - p) < 0.012 and ff - hits[-1][-1][0] < 0.06:
                        hits[-1].append((float(ff), p))
                    else:
                        hits.append([(float(ff), p)])
                elif p == 1.0:
                    full.append(float(ff))
            run = max(hits, key=len) if hits else []
            if len(run) >= 3:
                f, p = run[len(run) // 2]           # middle of the bar, not its edge
                return p, f
            # an all-dark row could be anything (night scene): never guess "empty"
            return (1.0 if full else None), None
        except Exception:
            return None, None

    @staticmethod
    def _read_progress(img: np.ndarray, vr, below: float = 1.45) -> Optional[float]:
        """Fill of the progress bar under the track (0..1), color-agnostic."""
        try:
            ty0, ty1 = vr.track_rows
            tx0, tx1 = vr.track_cols
            th = ty1 - ty0 + 1
            y = int(ty1 + 1.38 * th)
            cx = 0.5 * (tx0 + tx1)
            half = 0.27 * (tx1 - tx0)
            x0, x1 = int(cx - half * 0.97), int(cx + half * 0.97)
            if y >= img.shape[0] or x0 < 0 or x1 >= img.shape[1]:
                return None
            y = int(ty1 + below * th)
            row = np.median(img[max(0, y - 2):y + 3, x0:x1].astype(np.int16), axis=0)
            lum = row.mean(axis=1)
            # colour-aware: the right end is always "empty"; filled = clearly different colour
            n = row.shape[0]
            k = max(3, n // 25)
            ref_r = np.median(row[-k:], axis=0)
            ref_l = np.median(row[:k], axis=0)
            if float(np.abs(ref_l - ref_r).sum()) >= 60:
                dist = np.abs(row - ref_r).sum(axis=1)
                return float((dist >= 60).mean())
            lo, hi = float(np.percentile(lum, 1)), float(np.percentile(lum, 99))
            if hi - lo < 40:
                tint = float(np.median(row.max(axis=1) - row.min(axis=1)))
                if lo > 150 and tint < 35:          # all white = full
                    return 1.0
                if hi < 100 or (tint >= 35 and lo > 120):   # all dark, or all tinted (Pinion empty)
                    return 0.0
                return None
            filled = lum > 0.5 * (lo + hi)
            return float(filled.mean())
        except Exception:
            return None

    # ---------------------------------------------------------------- main loop
    def _run(self, preview: bool) -> None:
        if mss is None:
            self._set(message="mss missing", state=BotState.STOPPED)
            return
        begin_high_res_timer()
        try:
            with mss.mss() as sct:
                self._loop(sct, preview)
        except Exception as e:                       # never leave the mouse held
            self._set(message=f"Error: {e}")
        finally:
            self._release_all()
            self.judge.finish(self._count, self._on_hook())
            end_high_res_timer()
            self._set(state=BotState.STOPPED, holding_mouse=False)

    def _loop(self, sct, preview: bool) -> None:
        cfg = self.config
        pinion = cfg.detector_mode == "pinion"
        lemon = cfg.detector_mode == LEMON_MODE          # a reel of its own: see lemon.py
        vision = PinionVision() if pinion else self._new_vision()
        equip = bool(cfg.auto_equip)            # as it was at the start: switched later, it's for the next one
        skinned = cfg.detector_mode in SKINS or cfg.detector_mode == CUSTOM_MODE              # Fallen Divinity, Black Fairy: see skins.py
        parry = Parry() if cfg.detector_mode == OPP_MODE else None      # The Oppressor's balls: oppressor.py
        paced = PacedSteer() if cfg.detector_mode == REQUIEM_MODE else None     # slow, even clicks: requiem.py
        parry_t = 0.0                           # special key (right button) down since
        squeeze = LemonSqueeze()
        lull = cfg.detector_mode == "lullaby"             # metronome: see lullaby.py
        beat = BeatSteer()
        stellar = cfg.detector_mode == STELLAR_MODE       # Zodiac Wheel: see stellar.py
        wheel = ZodiacWheel()
        twin = TwinReel(cfg) if cfg.detector_mode == WAR_MODE else None     # two reels at once: waraxe.py
        # second look while reeling: beams / flashes (Seraphic's Divine Judgement, Voyager...)
        # light up the track and shake the screen, which the strict detector rejects
        custom = cfg.detector_mode == CUSTOM_MODE         # only the picked colours count
        vision_loose = None if pinion or lemon or lull or stellar or custom else ReelVision(require_dark=False)
        # fresh strict detector (no lock) for when the locked band loses the bar - e.g. the
        # minigame sliding into place at the start of a reel; it re-locks on the right spot
        vision_relock = None if pinion or lull or stellar else self._new_vision()
        # follows the reel through slashes, gifts and a see-through bar (Krampus-Kutter ...)
        steady = None if pinion or lemon or lull or stellar or custom else SteadyReel(cfg.detector_mode in RESIZES)     # (Lemonade's bar keeps changing size)
        # These four read nothing but their own reel. With another rod in hand (auto-equip off, or the
        # rod isn't in the bag) a normal one comes up: read that one the normal way.
        own_only = (pinion, lemon, lull, stellar)
        own_kit = (vision, vision_loose, vision_relock, steady)
        spare = ReelVision() if any(own_only) else None
        spare_on, spare_ok = False, False       # it reads this reel; it has read a whole one
        seen_w: Optional[float] = None          # bar size of the last whole reel
        unseen = 0                              # bites in a row without a reel in sight
        reel_read = False                       # the last bite's reel was read: it is where it is looked for
        # rods with a reel of their own: auto scale knows only the plain one
        fit_auto = type(vision) is ReelVision and twin is None
        self._scales = 0
        reel_w = 0.0
        checked = preview                       # looked for a reel that is on already at the start
        peek_t: Optional[float] = None
        proven_t = 0.0                          # when ReelVision last proved the reel itself
        loose_hits = 0
        session_t0 = time.perf_counter()
        catches0 = self._telemetry.catches      # totals carry over between starts
        had_focus = False
        paused_t: Optional[float] = None
        dry_casts = 0
        recast_msg = "Recasting..."
        item_t = -1e9
        self.totems = totems = TotemRunner(cfg) if getattr(cfg, "totem_auto", False) else None
        prepped = False
        strict_w: Optional[float] = None       # last bar width the strict detector saw
        strict_cols = None                      # last track columns the strict detector saw
        prog_f: Optional[float] = None          # where the progress bar sits (x track height)
        prog_hist: deque = deque(maxlen=120)
        # Halibut profile only: lava, sand and gold gear look like (!) badges with other rods
        halibut = cfg.detector_mode == "halibut_harpoon"
        harpoon = HarpoonAim(always_sure=halibut)
        harp_on = halibut and bool(getattr(cfg, "halibut_auto_crit", True))
        harp_tick = 0
        relocks = 0
        proc_ema, dt_ema, last_loop_t = 0.006, 0.010, None   # for latency compensation
        img_oy = 0                              # client y of the captured image's top row
        notes = NoteTracker()
        ctrl = ReelController(cfg)
        state = BotState.PREVIEW if preview else BotState.CASTING
        state_t = time.perf_counter()
        rect: Optional[Tuple[int, int, int, int]] = None
        rect_t = 0.0
        confirm = 0
        last_seen = 0.0
        reel_start = 0.0
        back_t, back_p, low = 0.0, 0.0, 0       # the bar was away: since when it's back, progress before, low readings
        last_shake_tap = 0.0
        shake_check_t = 0.0
        shake_seen_t: Optional[float] = None
        shake_last_t = 0.0
        shake_pts = []
        meter_known = False                 # this rod shows a cast meter
        no_meter, line_out, cast_retries = False, False, 0
        quick = QuickRecast()               # without perfect cast
        confirm_key = None
        equipped_once = False
        wait_save_t = time.perf_counter()
        progress = None
        fps_n, fps_t, fps = 0, time.perf_counter(), 0.0
        bar_hist = []                 # (t, bar_center) during reel for click watchdog
        last_reclick = 0.0
        flips_saved = 0
        err_t: Optional[float] = None           # since when captures have been failing
        csv_rows = []
        note_tick = 0
        frame_budget = 1.0 / max(30, int(cfg.target_fps or 120))
        low = bool(getattr(cfg, "low_perf", False))
        self.debug_dir = None if low else self._debug_home
        if low:                                   # low-end PCs: 60 fps reel scan, debug off
            frame_budget = max(frame_budget, 1.0 / 60.0)
        harp_every = 3 if low else 2              # look for harpoons every so many frames
        strip_top = None                          # client row where the last harpoon strip began
        wait_budget = 1.0 / (24.0 if low else 45.0)   # bite detection needs only ~3 frames

        while not self._stop.is_set():
            loop_t = time.perf_counter()
            now = loop_t
            if rect is None or now - rect_t > 0.5:
                rect = find_roblox_client_rect()
                rect_t = now
            if rect is None:
                self._hold(False)
                if self._nav_active and find_roblox_hwnd() is None:
                    self._nav_active = False    # closed (not just minimised): navigation is off again
                self._set(roblox_found=False, message="Roblox window not found", state=state)
                if not self._sleep(0.25):
                    break
                continue
            rx, ry, rw, rh = rect

            # ------------------------------------------------ pause while you use another window
            if not preview and getattr(cfg, "pause_when_unfocused", False):
                fg = is_roblox_foreground()
                if fg:
                    had_focus = True
                    if paused_t is not None:          # back in Roblox: carry on where we were
                        gap = now - paused_t
                        state_t += gap
                        shake_last_t += gap
                        paused_t = None
                        if state == BotState.REELING:
                            last_seen = now
                elif had_focus:
                    if paused_t is None:
                        paused_t = now
                        self._hold(False)
                        self._hold_right(False)
                    self._set(message="Paused - click back into Roblox to continue", roblox_found=True)
                    if not self._sleep(0.2):
                        break
                    continue

            # ------------------------------------------------ camera / graphics prep, once per start
            if not prepped and not preview and state == BotState.CASTING:
                prepped = True
                if getattr(cfg, "lower_graphics", False) or getattr(cfg, "zoom_in_start", False):
                    self._set(message="Preparing the camera", roblox_found=True)
                    ensure_roblox_cast_ready(rect)
                    if getattr(cfg, "lower_graphics", False):
                        lower_roblox_graphics(10, self._stop.is_set)
                    if getattr(cfg, "zoom_in_start", False):
                        zoom_camera_in(2, self._stop.is_set)
                    if not self._sleep(0.3):
                        break

            # ------------------------------------------------ session time limit (between fish)
            mins = int(getattr(cfg, "session_minutes", 0) or 0)
            if mins and state == BotState.CASTING and now - session_t0 >= mins * 60:
                self._set(message=f"Done - {mins} min session finished")
                break

            # ------------------------------------------------ CASTING
            # a reel is on already: no bag, no keys and no cast over it, with or without auto-equip
            if state == BotState.CASTING and not checked:
                checked = True
                if self._reel_showing(sct, rect, every=True):
                    vision.reset()
                    state, state_t = BotState.WAITING, time.perf_counter()
                    peek_t = state_t
                    confirm, no_meter, line_out = 0, False, True
                    continue
            # auto-equip runs ONCE per start: pressing 1 again later would put the rod away
            if state == BotState.CASTING and equip and cfg.auto_equip and not equipped_once:
                equipped_once = True
                self._set(state=state, message="Equipping rod...", roblox_found=True)
                ok = self._ensure_rod(sct, rect, equip_first=True)
                if not ok:
                    self._set(message="Couldn't confirm the rod is equipped - check the hotbar slot")
            if state == BotState.CASTING and getattr(cfg, "timed_item", False):
                every = max(1.0, float(getattr(cfg, "timed_item_every_min", 15.0))) * 60.0
                if now - item_t >= every:
                    item_t = now
                    self._use_timed_item(sct, rect)
                    if self._stop.is_set():
                        break
            if state == BotState.CASTING and totems is not None:
                t = time.perf_counter()
                totems.step(self, sct, rect)
                if self._stop.is_set():
                    break
                if time.perf_counter() - t > 0.3 and self._reel_showing(sct, rect, every=True):
                    vision.reset()                                 # a fish bit meanwhile: reel, don't cast
                    state, state_t = BotState.WAITING, time.perf_counter()
                    peek_t = state_t
                    confirm, no_meter, line_out = 0, False, True
                    continue
            ua = int(getattr(cfg, "unstick_after", 0) or 0)
            if state == BotState.CASTING and ua and dry_casts >= ua:
                dry_casts = 0
                if self._reel_showing(sct, rect, every=True):       # it was only seen late: reel first
                    vision.reset()
                    state, state_t = BotState.WAITING, time.perf_counter()
                    peek_t = state_t
                    confirm, no_meter, line_out = 0, False, True
                    continue
                self._set(state=state, message="No bites for a while - checking the rod", roblox_found=True)
                self._ensure_rod(sct, rect, equip_first=equip and bool(cfg.auto_equip))
                if self._stop.is_set():
                    break
            if state == BotState.CASTING:
                self._set(state=state, message="Casting", roblox_found=True,
                          detection=DetectionResult(), progress=None)
                ensure_roblox_cast_ready(rect)
                mouse_up()
                self._mouse_is_down = False
                if not self._sleep(0.04):
                    break
                self._hold(True)
                self._set(holding_mouse=True)
                if cfg.perfect_cast:
                    fill = self._perfect_cast_hold(sct, rect)
                    self._set(last_cast_fill=fill)
                    no_meter = fill is None and meter_known
                    meter_known = meter_known or fill is not None
                    if fill is not None:
                        cast_retries = 0
                    if fill is not None and fill >= 0.96:
                        with self._lock:
                            self._telemetry.perfect_casts += 1
                    if self._stop.is_set():
                        break
                else:
                    tap = bool(getattr(cfg, "quick_cast", False))
                    seen = self._plain_cast_hold(sct, rect, quick.tap() if tap else cfg.cast_hold_sec)
                    if self._stop.is_set():
                        break
                    # the catch text can hide the meter, so not seeing it proves little
                    no_meter = (quick.after_fish or tap) and quick.on and not seen
                    quick.after_fish = False
                self._hold(False)
                self._set(holding_mouse=False)
                if not self._sleep(cfg.post_cast_delay_sec):
                    break
                vision.reset()
                state, state_t = BotState.WAITING, time.perf_counter()
                confirm = 0
                shake_seen_t, shake_last_t, last_shake_tap = None, 0.0, 0.0
                shake_pts = []
                line_out = False
                continue

            catches = self._count(self.judge.poll())
            if cfg.max_catches and catches - catches0 >= cfg.max_catches and state != BotState.REELING:
                self._set(message=f"Done - {catches - catches0} catches")
                break
            # ------------------------------------------------ RECAST DELAY
            if state == BotState.RECAST_DELAY:
                self._set(state=state, message=recast_msg)
                if cfg.max_catches and self.judge.busy:       # was that the last one?
                    if not self._sleep(0.05):
                        break
                    continue
                wait = cfg.recast_delay_sec if cfg.perfect_cast else quick.wait(
                    cfg.recast_delay_sec, bool(getattr(cfg, "quick_cast", False)))
                if not self._sleep(wait):
                    break
                state, state_t = BotState.CASTING, time.perf_counter()
                # some rods hook the next fish by themselves: reel it, there is nothing to cast
                if not pinion and self._reel_showing(sct, rect):
                    vision.reset()
                    state = BotState.WAITING
                    confirm, no_meter, line_out = 0, False, True
                    shake_seen_t, shake_last_t, last_shake_tap = None, 0.0, 0.0
                    shake_pts = []
                continue

            fx, fy, fw, fh = rect
            rx, ry, rw, rh = reel_rect(rect, cfg.reel_fit)      # from here on: the reel's own window
            # ------------------------------------------------ two reels at once (Bellona's Waraxe)
            if twin is not None and state == BotState.WAITING:
                try:
                    tx, ty, tw, th = twin.region(rw, rh)
                    both = twin.find(self._grab(sct, rx + tx, ry + ty, tw, th), rw, rh, tx)
                except Exception:
                    both = False                      # the capture below reports it
                if both:
                    self._exit_nav()
                    ensure_roblox_cast_ready(rect)
                    won, lost = self._twin_reel(sct, rect, twin, frame_budget)
                    twin.reset()
                    dry_casts = cast_retries = 0
                    with self._lock:
                        self._telemetry.catches += won
                        self._telemetry.lost += lost
                        catches = self._telemetry.catches
                    said = {0: "Fish got away", 1: "Caught!", 2: "Caught both!"}[min(2, won)]
                    self._set(holding_mouse=False, detection=DetectionResult(), message=said)
                    if cfg.max_catches and catches - catches0 >= cfg.max_catches:
                        self._set(message=f"Done - {catches - catches0} catches")
                        break
                    recast_msg = said + " Recasting..."
                    state, state_t = BotState.RECAST_DELAY, time.perf_counter()
                    vision.reset()
                    continue

            # ------------------------------------------------ capture + vision
            seen_notes = []
            tall, tall_y = None, 0         # one capture that also holds the rows above the reel
            try:
                if pinion:
                    sx, sy, sw, sh = PinionVision.search_region(rw, rh)
                    if state == BotState.REELING:
                        band = vision.lock_band(rh, with_notes=False)   # notes are grabbed apart
                        b0, b1 = band if band is not None else (0, sh)
                    else:                              # waiting / preview: only the reel area
                        b0, b1 = PinionVision.bite_band(rh), sh
                    b1 = min(sh, b1)
                    # a capture takes the same time however big it is: get the notes with it
                    top = b0
                    if state == BotState.REELING and b0 > 0 and (note_tick + 1) % 2 == 0:
                        nb = vision.notes_band(rh)
                        if nb is not None:
                            top = max(0, min(b0, nb[0]))
                    tall, tall_y = self._grab(sct, rx + sx, ry + sy + top, sw, b1 - top), top
                    img = tall[b0 - top:]
                    vr, seen_notes = vision.analyze(img, rw, rh, sx, row_off=b0)
                    img_y = sy + b0
                    # notes: a separate, larger grab only every few frames (they fall slowly)
                    if state == BotState.REELING and vr.present:
                        note_tick += 1
                        nb = vision.notes_band(rh) if note_tick % 2 == 0 else None
                        if nb is not None and b0 > 0:
                            if tall_y <= nb[0] and nb[1] <= tall_y + tall.shape[0]:
                                nimg = tall[nb[0] - tall_y:nb[1] - tall_y]
                            else:
                                nimg = self._grab(sct, rx + sx, ry + sy + nb[0], sw, nb[1] - nb[0])
                            seen_notes = vision.detect_notes(nimg, nb[0], rh)
                        elif b0 > 0:
                            seen_notes = None              # no fresh look this frame
                else:
                    sx, sy, sw, sh = vision.search_region(rw, rh)
                    band = vision.lock_band(rh) if state == BotState.REELING else None
                    if band is not None and band[1] - band[0] < sh:
                        b0, b1 = band[0], min(sh, band[1])
                        # a capture takes the same time however big it is: when the harpoon
                        # check is due, get the strip above the track with it
                        top = b0
                        if harp_on and strip_top is not None and (harp_tick + 1) % harp_every == 0:
                            top = max(-sy, min(b0, strip_top - sy - 4))
                        tall, tall_y = self._grab(sct, rx + sx, ry + sy + top, sw, b1 - top), sy + top
                        img = tall[b0 - top:]
                        vr = vision.analyze(img, rw, rh, sx, row_off=b0)
                        img_oy = sy + b0
                    else:
                        img = self._grab(sct, rx + sx, ry + sy, sw, sh)
                        vr = vision.analyze(img, rw, rh, sx)
                        img_oy = img_y = sy
                    recheck = False
                    # Halibut's framed reel: its reader copes with things in front by itself
                    framed = getattr(vision, "own", False) or getattr(vision, "framed_seen", False)
                    if state == BotState.REELING and steady is not None and not framed:
                        ro = img_oy - sy
                        if vr.present:
                            proven_t = now
                        elif now - proven_t > 0.3:      # followed for long: is it still right there?
                            recheck = True
                            proven_t = now + 0.1        # at most every 0.4 s, a capture is slow
                        if not vr.present or steady.odd(vr, now):
                            vr0 = steady.track(img, ro, now)
                            if vr.present:
                                steady.learn(vr, img, ro, now)
                            elif vr0.present:
                                vision.hold(vr0, ro)
                            if vr0.present:
                                vr = vr0
                        else:
                            steady.learn(vr, img, ro, now)
                    if state == BotState.REELING and (recheck or not vr.present) and band is not None \
                            and vision_relock is not None:
                        img3 = self._grab(sct, rx + sx, ry + sy, sw, sh)
                        vision_relock.reset()
                        if skinned:
                            vision_relock.widths = list(vision.widths)
                        if halibut:
                            vision_relock.width = vision.width
                            vision_relock.framed_seen = vision.framed_seen
                        vr3 = vision_relock.analyze(img3, rw, rh, sx)
                        if vr3.present:
                            if steady is not None and not getattr(vision_relock, "own", False):
                                steady.learn(vr3, img3, 0, now)
                        if vr3.present and not (vr.present and steady is not None and steady.odd(vr3, now)):
                            img, vr, img_oy = img3, vr3, sy
                            vision, vision_relock = vision_relock, vision   # keep the good lock
                            relocks += 1
                    if vr.present and vr.det.bar_width is not None:
                        strict_w = float(vr.det.bar_width)
                        strict_cols = vr.track_cols
                    if state == BotState.REELING and not vr.present and vision_loose is not None and not framed:
                        # flash / beam / screen shake: full area, relaxed brightness test
                        img2 = self._grab(sct, rx + sx, ry + sy, sw, sh)
                        vr2 = vision_loose.analyze(img2, rw, rh, sx)
                        ref_w = strict_w or float(getattr(cfg, "expected_bar_width", 0.0) or 0.0)
                        if vr2.present and ref_w > 0 and vr2.det.bar_width is not None \
                                and abs(vr2.det.bar_width - ref_w) > 0.12:
                            vr2.present = False           # wrong shape: not our bar
                        if vr2.present and strict_cols is not None and vr2.track_cols is not None \
                                and (abs(vr2.track_cols[0] - strict_cols[0]) > 0.03 * rw
                                     or abs(vr2.track_cols[1] - strict_cols[1]) > 0.03 * rw):
                            vr2.present = False           # somewhere else on screen: not our track
                        if vr2.present:
                            img, vr = img2, vr2
                            img_oy = sy
                            loose_hits += 1
                            if loose_hits in (1, 40):
                                self._save_debug(img2, "flash")
            except Exception:
                if err_t is None:
                    err_t = now
                elif now - err_t > 0.15:            # blind: never keep the mouse held
                    self._hold(False)
                    self._set(holding_mouse=False, message="Can't read the screen - retrying")
                if not self._sleep(0.05):
                    break
                continue
            err_t = None
            det = vr.det
            fps_n += 1
            if now - fps_t >= 0.5:
                fps = fps_n / (now - fps_t)
                fps_n, fps_t = 0, now
            if vr.present:
                if pinion:
                    p = self._read_progress(img, vr, 1.25)
                elif lull or stellar:
                    p = vision.progress
                elif skinned and vision.own:
                    p = vision.progress
                elif getattr(vision, "own", False):
                    p = read_progress(img, vr)
                else:
                    p, f = self._find_progress(img, vr, prog_f)
                    if f is not None:
                        prog_f = f
                if p is not None:
                    progress = p
                    prog_hist.append((now, p))

            if stellar and vr.present:                # from the first sign on: their order counts
                wheel.look(img, vr, rw, rh, sx, now)

            # ------------------------------------------------ PREVIEW
            if state == BotState.PREVIEW:
                self._set(state=state, fps=fps, roblox_found=True, detection=det,
                          holding_mouse=False, progress=progress if vr.present else None,
                          vision_reason=vr.reason,
                          message="Minigame found" if vr.present else f"Watching ({vr.reason})")
                self._pace(loop_t, frame_budget)
                continue

            # ------------------------------------------------ WAITING (shake + bite)
            if state == BotState.WAITING:
                # the minigame must be seen in a row, at the same place (no ghosts)
                bw = float(det.bar_width or 0.0) if vr.present else 0.0
                exp_w = float(getattr(cfg, "expected_bar_width", 0.0) or 0.0)
                need = self.CONFIRM_FRAMES
                spared = False
                if spare is not None and not vr.present:
                    cut = int(rh * SEARCH_Y0) - img_y          # the same picture, from the normal reel's top on
                    vs = spare.analyze(img[max(0, cut):], rw, rh, sx)
                    if vs.present:
                        vr, det, spared = vs, vs.det, True
                        bw = float(det.bar_width or 0.0)
                        need = self.CONFIRM_FRAMES if spare_ok else self.SPARE_FRAMES
                elif vr.present and exp_w > 0 and abs(bw - exp_w) > 0.15 \
                        and (seen_w is None or abs(bw - seen_w) > 0.15):
                    # Another rod than the preset's, or an enchant: the bar has another size. That must
                    # never keep the reel from being seen, but look longer (scenery doesn't last).
                    need = self.ODD_FRAMES
                if vr.present and (confirm == 0 or (confirm_key is not None and
                                   abs(vr.track_rows[0] - confirm_key[0]) <= 3 and
                                   abs(vr.track_cols[0] - confirm_key[1]) <= 4 and
                                   abs(vr.track_cols[1] - confirm_key[2]) <= 4 and
                                   abs(bw - confirm_key[3]) <= 0.04)):
                    confirm += 1
                    confirm_key = (vr.track_rows[0], vr.track_cols[0], vr.track_cols[1], bw)
                else:
                    confirm = 1 if vr.present else 0
                    confirm_key = ((vr.track_rows[0], vr.track_cols[0], vr.track_cols[1], bw)
                                   if vr.present else None)
                if now - wait_save_t > 20.0 and self._wait_saved < 8:
                    wait_save_t = now
                    self._wait_saved += 1
                    self._save_debug(img, "wait")
                if confirm >= need:
                    if spared:                            # a normal reel: everything the normal way
                        spare_on = True
                        pinion = lemon = lull = stellar = False
                        vision, spare = spare, None
                        vision_loose, vision_relock = ReelVision(require_dark=False), ReelVision()
                        steady = SteadyReel()
                    reel_w = bw
                    peek_t = None
                    if self._scaler is not None:
                        self._scaler.stop()
                    self._exit_nav()
                    ensure_roblox_cast_ready(rect)
                    mouse_up()
                    self._mouse_is_down = False
                    ctrl.reset()
                    if paced is not None:
                        paced.reset(False, now)
                    nc, nm = notes.caught, notes.missed      # session totals, like the other stats
                    notes = NoteTracker()
                    notes.caught, notes.missed = nc, nm
                    state, state_t = BotState.REELING, now
                    reel_start = last_seen = now
                    back_t, back_p, low = now, 0.0, 0
                    last_loop_t = None
                    prog_f = None
                    strip_top = None
                    harpoon.reset()
                    squeeze.reset()
                    beat.reset()
                    if parry is not None:
                        parry.reset()
                    dry_casts = unseen = 0
                    cast_retries = 0
                    loose_hits = 0
                    strict_w = float(det.bar_width) if det.bar_width is not None else None
                    if vision_loose is not None:
                        vision_loose.reset()
                    if steady is not None:
                        steady.reset()
                    proven_t = now
                    bar_hist.clear()
                    csv_rows = []
                    progress = None
                    self._save_debug(img, "reelstart")
                    continue

                elapsed = now - state_t
                if peek_t is not None and elapsed >= self.PEEK and confirm == 0:
                    peek_t = None                         # it wasn't a reel: start as usual
                    state, state_t = BotState.CASTING, now
                    continue
                latest = float(cfg.wait_timeout_sec) + 8.0
                mode = cfg.auto_shake_mode
                if mode == "enter":
                    if elapsed >= 0.45 and now - last_shake_tap >= cfg.shake_interval_sec:
                        key_tap(VK_RETURN, hold_sec=0.018)
                        last_shake_tap = now
                elif mode == "navigation":
                    last_shake_tap = self._nav_step(now, state_t, last_shake_tap)
                elif mode == "click" and now - last_shake_tap >= max(0.18, cfg.shake_interval_sec):
                    try:
                        pos = detect_shake_button(self._grab(sct, fx, fy, fw, fh))
                    except Exception:                 # one failed capture must not end the macro
                        pos = None
                    if pos is not None:
                        move_and_click(fx + pos[0], fy + pos[1])
                        line_out = True
                        shake_last_t = now
                        if shake_seen_t is None:
                            shake_seen_t = now
                    last_shake_tap = now

                # instant-catch detector: shake prompt seen, then gone, and no minigame
                if mode in ("enter", "navigation") and now - shake_check_t >= (0.5 if low else 0.3):
                    shake_check_t = now
                    try:
                        full = self._grab(sct, fx, fy, fw, fh)
                        pos = detect_shake_button(full)
                        if pos is not None:
                            line_out = True
                            shake_pts.append(pos)
                            xs = [q[0] for q in shake_pts]
                            ys = [q[1] for q in shake_pts]
                            # real SHAKE prompts jump around; a look-alike in the scene stays put
                            spread = max(max(xs) - min(xs), max(ys) - min(ys))
                            if len(shake_pts) >= 3 and spread >= 0.03 * fw:
                                shake_last_t = now
                                if shake_seen_t is None:
                                    shake_seen_t = now
                            elif shake_seen_t is not None and spread >= 0.03 * fw:
                                shake_last_t = now
                    except Exception:
                        pass
                # first reel, or the last one was not seen: when the usual place stays empty, look for it at once
                if fit_auto and not reel_read and confirm == 0 and elapsed >= 1.0 and (
                        now - shake_last_t >= 0.8 if shake_seen_t is not None else elapsed >= 4.0):
                    self._find_scale()
                fitting = self._fitting and elapsed < latest
                if shake_seen_t is not None and now - shake_last_t >= self.SHAKE_GONE_RECAST \
                        and not vr.present and not fitting:
                    self._exit_nav()
                    recast_msg = "Instant catch / no minigame - recasting"
                    unseen += 1
                    reel_read = False
                    if unseen >= 2 and fit_auto:
                        self._find_scale()
                    dry_casts = 0                     # the rod is out and working
                    state, state_t = BotState.RECAST_DELAY, now
                    continue

                # right after a catch the game sometimes ignores the cast: don't sit out the timeout
                if no_meter and not line_out and mode in ("enter", "navigation", "click") \
                        and cast_retries < 2 and not vr.present \
                        and elapsed >= (self.NO_CAST_RETRY if cfg.perfect_cast else self.NO_CAST_PLAIN):
                    self._exit_nav()
                    if not cfg.perfect_cast:
                        quick.ignored += 1
                    cast_retries += 1
                    no_meter = False
                    self._set(message="That cast didn't go out - casting again")
                    state, state_t = BotState.CASTING, now
                    continue

                timeout = float(cfg.wait_timeout_sec)
                if elapsed >= timeout and not fitting:
                    self._exit_nav()
                    self._set(message="No bite - recasting")
                    dry_casts += 1
                    reel_read = False
                    state, state_t = BotState.CASTING, now
                    continue
                self._set(state=state, fps=fps, roblox_found=True, detection=det,
                          holding_mouse=False, vision_reason=vr.reason, progress=None,
                          message=f"Waiting for a bite ({elapsed:.0f}s)")
                self._pace(loop_t, wait_budget)
                continue

            # ------------------------------------------------ REELING
            if state == BotState.REELING:
                if self._right_is_down and time.perf_counter() - parry_t > 0.03:
                    self._hold_right(False)
                if vr.present:
                    if now - last_seen >= 0.2:            # back after a while: still the same reel?
                        back_t, low = now, 0
                        back_p = max([p for t, p in prog_hist if last_seen - 1.0 <= t <= last_seen], default=0.0)
                    last_seen = now
                    if back_p >= 0.6 and now - back_t < 1.5 and progress is not None:
                        low = low + 1 if prog_hist and prog_hist[-1][0] == now \
                            and progress <= min(0.4, back_p - 0.4) else 0
                        if low >= 4:                      # nearly full, now nearly empty: the next fish
                            self._count(self.judge.next_up())
                            self._write_csv(csv_rows)
                            csv_rows = []
                            prog_hist.clear()
                            harpoon.reset()
                            squeeze.reset()
                            reel_start, back_p = back_t, 0.0
                gone = now - last_seen
                self._reel = (rect, reel_start, last_seen, prog_hist)
                self.judge.peek(rect, gone >= 0.1)
                lost_after = self.LOST_AFTER
                if progress is not None and 0.35 <= progress < 0.95:
                    lost_after = 1.4                  # mid-reel: a flash, not the end
                elif progress is not None and progress >= 0.95 and not cfg.perfect_cast and quick.on:
                    lost_after = 0.25                 # full bar and gone: caught, on to the next cast
                if gone >= lost_after or now - reel_start > self.MAX_REEL:
                    self._hold(False)
                    self._hold_right(False)
                    self._reel = None
                    dur = last_seen - reel_start
                    recent = [pp for tt, pp in prog_hist if tt >= last_seen - 1.0]
                    best_p = max(recent) if recent else progress
                    # None = no idea; only the game's own text can tell then
                    caught = (best_p >= 0.5) if best_p is not None else None
                    prog_hist.clear()
                    if dur >= 0.6 or caught:              # else a blip, not a real reel
                        catches = self._count(self.judge.open(rect, caught))
                    caught = None if self.judge.busy else caught
                    self._write_csv(csv_rows)
                    self._set(holding_mouse=False, detection=DetectionResult(),
                              message="Caught!" if caught else "Fish got away" if caught is False
                              else "Reel over, checking the catch")
                    recast_msg = "Caught! Recasting..." if caught else "Fish got away - recasting" \
                        if caught is False else "Reel over - recasting"
                    state, state_t = BotState.RECAST_DELAY, now
                    if dur >= 1.0:
                        seen_w, reel_read = reel_w, True
                    if spare_on:                          # the preset's own reel may come next
                        spare_ok, spare_on = spare_ok or dur >= 1.0, False
                        pinion, lemon, lull, stellar = own_only
                        spare = vision
                        spare.reset()
                        vision, vision_loose, vision_relock, steady = own_kit
                    vision.reset()
                    continue

                if vr.present or gone < 0.25:
                    cdet = det if vr.present else DetectionResult()
                    if pinion and vr.present and det.bar_center is not None:
                        if seen_notes is not None:
                            notes.update(seen_notes, now, (det.bar_left, det.bar_right), det.fish_x)
                        tgt, _committed = notes.target(det.fish_x, det.bar_center, det.bar_width, now)
                        cdet = DetectionResult(active=True, fish_detected=True, bar_detected=True,
                                               fish_x=tgt, bar_left=det.bar_left, bar_right=det.bar_right,
                                               bar_center=det.bar_center, bar_width=det.bar_width,
                                               fish_confidence=det.fish_confidence)
                        self._set(notes_caught=notes.caught, notes_missed=notes.missed)
                    if harp_on and vr.present and det.bar_center is not None and det.fish_x is not None:
                        harp_tick += 1
                        if harp_tick % harp_every == 0 and vr.track_rows and vr.track_cols:
                            ty0, ty1 = vr.track_rows
                            tx0, tx1 = vr.track_cols
                            th = max(4, ty1 - ty0 + 1)
                            sh_h = int(3.2 * th)
                            top = img_oy + ty0 - sh_h
                            if top >= 0 and tx1 - tx0 > 60:
                                trk = None
                                cut = sh_h - th // 4         # Halibut profile: the track too
                                ext = th + 2 * (th // 4) if harpoon.always_sure else 0
                                rows = cut + ext if ext else sh_h
                                strip_top = top
                                try:
                                    if tall is not None and tall_y <= top \
                                            and top + rows <= tall_y + tall.shape[0]:
                                        strip = np.ascontiguousarray(
                                            tall[top - tall_y:top - tall_y + rows, tx0:tx1])
                                    else:
                                        strip = self._grab(sct, rx + sx + tx0, ry + top, tx1 - tx0, rows)
                                    if getattr(vision, "own", False):
                                        strip = strip[:sh_h]          # right down to the framed track
                                    elif ext:
                                        strip, trk = strip[:cut], strip[cut:]
                                except Exception:
                                    strip = None
                                was = harpoon.confirmed
                                harpoon.look(strip, det.fish_x, now, trk,
                                             framed=th if getattr(vision, "own", False) else 0)
                                if harpoon.confirmed > was:
                                    if harpoon.confirmed == 1:
                                        self._set(message="Halibut harpoons spotted - covering the (!)")
                                    if self._debug_saved < 40 and harpoon.confirmed <= 3 and strip is not None:
                                        self._save_debug(strip, "harpoon")
                        if harpoon.active:
                            harpoon.progress = progress
                            tgt = harpoon.target(det.fish_x, det.bar_center, det.bar_width or 0.3, now)
                            cdet = DetectionResult(active=True, fish_detected=True, bar_detected=True,
                                                   fish_x=tgt, bar_left=det.bar_left, bar_right=det.bar_right,
                                                   bar_center=det.bar_center, bar_width=det.bar_width,
                                                   fish_confidence=det.fish_confidence)
                    if parry is not None and vision.own:
                        parry.look(img, vr, sx, img_oy, rw, rh, now)
                        if parry.press(time.perf_counter()):
                            self._hold_right(True)        # a tap: let go a few frames later
                            parry_t = time.perf_counter()
                        if vr.present and det.fish_x is not None and det.bar_center is not None:
                            tgt = parry.target(det.fish_x, det.bar_center, det.bar_width or 0.3, now)
                            if tgt is not None:
                                cdet = DetectionResult(active=True, fish_detected=True, bar_detected=True,
                                                       fish_x=tgt, bar_left=det.bar_left, bar_right=det.bar_right,
                                                       bar_center=det.bar_center, bar_width=det.bar_width,
                                                       fish_confidence=det.fish_confidence)
                    # how late is this frame? (capture + processing + half a loop), minus
                    # what a fast PC has anyway -> the controller leads by the difference
                    if stellar and vr.present and (progress is None or progress < 0.95):
                        spot = wheel.next_click(now)
                        if spot is not None:
                            self._click_sign(rect, rx + spot[0], ry + spot[1])
                            wheel.clicked(now)
                            bar_hist.clear()
                            last_reclick = time.perf_counter()
                    proc = time.perf_counter() - loop_t
                    proc_ema = 0.85 * proc_ema + 0.15 * proc
                    if last_loop_t is not None:
                        dt_ema = 0.85 * dt_ema + 0.15 * min(0.2, loop_t - last_loop_t)
                    last_loop_t = loop_t
                    ctrl.latency_extra = max(0.0, min(0.13, 1.8 * (proc_ema + 0.5 * dt_ema) - 0.022
                                                      + (CLICK_LAG if pinion else 0.0)))
                    if paced is not None:
                        ok = vr.present and det.bar_center is not None and det.fish_x is not None
                        hold = paced.update(det.bar_center if ok else None, det.fish_x if ok else None,
                                            det.bar_width if ok else None, time.perf_counter())
                    elif lull:
                        hold = beat.update(det if vr.present else None, vision.metro, now, now - reel_start)
                        if not hold and now - last_reclick > 0.25:
                            mouse_up()                # a lost release would keep the bar going right
                            last_reclick = now
                    else:
                        was_flip = ctrl._wall_flip_t
                        out = ctrl.update(cdet, now)
                        hold = bool(out.hold_mouse)
                        if ctrl._wall_flip_t not in (None, was_flip) and flips_saved < 6:
                            flips_saved += 1              # what made the bar look stuck at a wall?
                            self._save_debug(img, "flip")
                    if lemon and squeeze.update(det, now, vr.present) and not hold:
                        hold = True                       # gathering lemons
                        ctrl.force_hold(now)
                    if paced is None and not vr.present and progress is not None and progress >= 0.95:
                        hold = hold and self._mouse_is_down   # just caught: a new click would cast
                    self._hold(hold)
                    # swallowed-click watchdog
                    if vr.present and det.bar_center is not None and not lull and paced is None:
                        bar_hist.append((now, det.bar_center, det.bar_left, det.bar_right))
                        while bar_hist and now - bar_hist[0][0] > 0.30:
                            bar_hist.pop(0)
                        if len(bar_hist) >= 6 and now - last_reclick > 0.45 \
                                and now - ctrl._last_flip_t > 0.50:
                            dv = bar_hist[-1][1] - bar_hist[0][1]
                            at_right = (det.bar_right or 0) >= 0.985
                            at_left = (det.bar_left or 1) <= 0.015
                            want_right = hold != getattr(ctrl, "_controls_inverted", False)
                            # resting on the wrong wall counts too: a lost click (or flipped
                            # controls) leaves the bar there without moving at all
                            pinned = abs(dv) < 0.005 and (at_left if want_right else at_right) \
                                and not (at_left and at_right)
                            if squeeze.active and not at_left:
                                pass                      # bouncing off the end: clicking again drops the lemons
                            elif pinned or (want_right and dv < -0.02 and not at_right) \
                                    or (not want_right and dv > 0.02 and not at_left):
                                self._reclick(hold)
                                last_reclick = now
                                ctrl.notify_watchdog_reclick(now, pinned)   # inverted controls
                    if len(csv_rows) < 20000:
                        csv_rows.append((round(now - reel_start, 4), det.fish_x, det.bar_left,
                                         det.bar_right, int(self._mouse_is_down), int(vr.present),
                                         None if progress is None else round(progress, 3)))
                else:
                    # minigame flickered out: keep the last input briefly, then let go
                    if paced is not None and paced.held:
                        paced.reset(False, time.perf_counter())
                    self._hold(False)
                    if gone > 0.15 and self._debug_saved < 40 and int(gone * 100) % 10 == 0:
                        self._save_debug(img, "reelmiss")

                self._set(state=state, fps=fps, roblox_found=True, detection=det,
                          holding_mouse=self._mouse_is_down, progress=progress,
                          reel_time=now - reel_start, vision_reason=vr.reason,
                          message=f"Reeling on the beat: {beat.hits} hit, {beat.misses} missed" if lull else "Reeling")
                self._pace(loop_t, frame_budget)
                continue

    # ---------------------------------------------------------------- Bellona's Waraxe
    def _twin_reel(self, sct, rect, twin: TwinReel, budget: float) -> Tuple[int, int]:
        """Both reels to the end: left button for the left one, right button for the right one.
        Returns (caught, got away)."""
        cfg = self.config
        rx, ry, rw, rh = reel_rect(rect, cfg.reel_fit)
        t0 = rect_t = last = time.perf_counter()
        frames, fps, fps_t, lag, away, err_t = 0, 0.0, t0, 0.0, 0.0, None
        try:
            while not self._stop.is_set():
                loop_t = time.perf_counter()
                now = loop_t - away                       # time spent in another window doesn't count
                if loop_t - rect_t > 0.5:
                    rect_t, r = loop_t, find_roblox_client_rect()
                    r = r and reel_rect(r, cfg.reel_fit)
                    if r is None or r[2:] != (rw, rh):
                        break                             # closed or resized: start over
                    rx, ry = r[:2]
                if getattr(cfg, "pause_when_unfocused", False) and not is_roblox_foreground():
                    self._hold(False)
                    self._hold_right(False)
                    self._set(message="Paused - click back into Roblox to continue")
                    if not self._sleep(0.2):
                        break
                    away += time.perf_counter() - loop_t
                    continue
                x, y, w, h = twin.region(rw, rh)
                b0, b1 = twin.band(rh) or (0, h)
                try:
                    left, right = twin.update(
                        self._grab(sct, rx + x, ry + y + b0, w, b1 - b0), b0, rw, rh, x, now, lag,
                        lambda: self._grab(sct, rx + x, ry + y, w, h))
                    err_t = None
                except Exception:
                    err_t = err_t or loop_t
                    if loop_t - err_t > 0.15:             # blind: never keep the buttons held
                        self._hold(False)
                        self._hold_right(False)
                    if loop_t - err_t > 5.0 or not self._sleep(0.05):
                        break
                    continue
                if twin.gone(now):
                    break
                if 0 in twin.reclicks and left == self._mouse_is_down:
                    self._reclick(left)
                self._hold(left)
                self._hold_right(right, 1 in twin.reclicks)
                took = time.perf_counter() - loop_t
                lag = 0.85 * lag + 0.15 * max(0.0, min(0.13, 1.8 * (took + 0.5 * min(0.2, loop_t - last)) - 0.022))
                last = loop_t
                frames += 1
                if loop_t - fps_t >= 0.5:
                    fps, frames, fps_t = frames / (loop_t - fps_t), 0, loop_t
                k = 0 if twin.present[0] or not twin.present[1] else 1
                self._set(state=BotState.REELING, fps=fps, roblox_found=True, detection=twin.sides[k],
                          holding_mouse=self._mouse_is_down or self._right_is_down, progress=twin.progress[k],
                          reel_time=now - t0, vision_reason="", message="Reeling two fish" if all(twin.present)
                          else "Reeling")
                self._pace(loop_t, budget)
        finally:
            self._hold(False)
            self._hold_right(False)
        got = twin.results()
        return sum(got), len(got) - sum(got)

    # ---------------------------------------------------------------- auto equip
    # Equipment Bag layout (client fractions, measured on the live game)
    BAG_SEARCH = (0.618, 0.245)       # "Search Rods..." box
    BAG_FIRST_EQUIP = (0.3145, 0.6525)  # [Equip] on the first rod card

    def _type_text(self, text: str) -> None:
        text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
        for ch in unicodedata.normalize("NFKD", text).lower():       # e with accent -> e
            if self._stop.is_set():
                return
            if "a" <= ch <= "z":
                vk = ord(ch.upper())
            elif "0" <= ch <= "9":
                vk = ord(ch)
            elif ch == "-":
                vk = 0xBD
            elif ch == " ":
                vk = 0x20
            elif ch == "'":
                vk = 0xDE
            elif ch == ".":
                vk = 0xBE
            elif ch == ",":
                vk = 0xBC
            else:
                continue
            key_tap(vk, hold_sec=0.02)
            time.sleep(0.045)                            # slow enough for Roblox text boxes

    def _bag_patch(self, sct, rect, fx: float, fy: float, fw: float, fh: float):
        rx, ry, rw, rh = rect
        w, h = max(8, int(fw * rw)), max(8, int(fh * rh))
        x, y = int(rx + fx * rw - w / 2), int(ry + fy * rh - h / 2)
        return self._grab(sct, x, y, w, h).astype(np.int16)

    @staticmethod
    def _diff(a, b) -> float:
        if a is None or b is None or a.shape != b.shape:
            return 0.0
        return float(np.abs(a - b).mean())

    def _bag_is_open(self, sct, rect, area, world: float) -> bool:
        """After pressing 2: did the bag open, or was it open already and just closed?
        Open = its hotbar slot is lit; closed = nothing is held and the game is bright again."""
        rx, ry, rw, rh = rect
        bx, by, bw, bh = band_region(rw, rh)
        lit = 0
        for _ in range(5):
            try:
                img = self._grab(sct, rx + bx, ry + by, bw, bh)
                slot = equipped_slot(img, rw, bx, int(getattr(self.config, "hotbar_slots", 9)))
            except Exception:
                slot = None
            lit = lit + 1 if slot is not None else 0     # twice in a row: not one that is fading out
            if lit >= 2:
                return True
            if not self._sleep(0.15):
                return False
        return float(self._bag_patch(sct, rect, *area).mean()) < 1.1 * world

    def _equip_from_bag(self, rect, sct=None) -> bool:
        """Key 2 opens the Equipment Bag; type the rod into its search, click Equip, close it.
        Every step is checked on screen; if typing doesn't show up, nothing is equipped
        (so a wrong rod is never picked) and the bag is closed again."""
        cfg = self.config
        name = (getattr(cfg, "equip_rod", "") or "").strip()
        if not name and cfg.detector_mode in ("auto", "pinion"):   # other presets: blank = don't equip
            name = cfg.equip_name_pinion if cfg.detector_mode == "pinion" else cfg.equip_name_auto
        name = (name or "").strip()
        if not name:
            return False
        own = sct is None
        if own:
            import mss
            sct = mss.mss()
        try:
            rx, ry, rw, rh = rect
            sx, sy = self.BAG_SEARCH
            ex, ey = self.BAG_FIRST_EQUIP
            PANEL = (0.45, 0.45, 0.40, 0.30)               # middle of the rod cards
            WORLD = (0.50, 0.77, 0.40, 0.08)               # the game below the bag: dimmed while it is open
            ensure_roblox_cast_ready(rect)
            opened = False                                 # also: it still has to be closed
            for _press in range(2):
                closed_ref = self._bag_patch(sct, rect, *PANEL)
                world = float(self._bag_patch(sct, rect, *WORLD).mean())
                key_tap(0x32, hold_sec=0.03)               # 2 = Equipment Bag
                changed = False
                for _ in range(12):                        # wait (up to ~2.4 s) for it to appear
                    if not self._sleep(0.2):
                        return False
                    if self._diff(self._bag_patch(sct, rect, *PANEL), closed_ref) > 12:
                        changed = True
                        break
                if not changed:
                    break
                if self._bag_is_open(sct, rect, WORLD, world):
                    opened = True
                    break
                # it was open already and that press closed it: press once more
            if not opened:
                self._set(message="Equipment Bag didn't open - equip the rod yourself")
                return False
            if not self._sleep(0.4):                       # let the cards finish loading
                return False
            typed = False
            for attempt in range(3):
                move_and_click(int(rx + sx * rw), int(ry + sy * rh))
                if not self._sleep(0.35):
                    return False
                for _ in range(30):                        # clear old search text
                    if self._stop.is_set():
                        return False
                    key_tap(0x08, hold_sec=0.008)
                    time.sleep(0.01)
                time.sleep(0.15)
                before = self._bag_patch(sct, rect, sx, sy, 0.10, 0.03)
                self._type_text(name)
                if not self._sleep(0.35):
                    return False
                after = self._bag_patch(sct, rect, sx, sy, 0.10, 0.03)
                if self._diff(after, before) > 2.0:        # the text really landed
                    typed = True
                    break
            key_tap(0x0D, hold_sec=0.02)                   # Enter: leave the search box
            if not self._sleep(0.8):                       # results filter in
                return False
            if typed:
                move_and_click(int(rx + ex * rw), int(ry + ey * rh))
                if not self._sleep(0.7):
                    return False
            else:
                self._set(message="Couldn't type into the bag search - rod not changed")
            open_ref = self._bag_patch(sct, rect, *PANEL)  # what the open bag looks like now
            for _ in range(3):                             # close the bag and make sure it closed
                key_tap(0x32, hold_sec=0.03)
                opened = False
                if not self._sleep(0.7):
                    return False
                # closed = the middle of the screen no longer looks like the open bag
                if self._diff(self._bag_patch(sct, rect, *PANEL), open_ref) > 12:
                    break
                key_tap(0x0D, hold_sec=0.02)               # still open: drop text focus, try again
                time.sleep(0.2)
            return typed
        finally:
            if opened and is_roblox_foreground():          # stopped half way: an open bag hides the game
                key_tap(0x0D, hold_sec=0.02)
                time.sleep(0.1)
                key_tap(0x32, hold_sec=0.03)
            if own:
                sct.close()

    @staticmethod
    def _slot1_went_dark(before, after, client_w: int, region_x: int) -> bool:
        h = before.shape[0]
        s = h * 0.355                                  # slot size: 68 px of a 1369 px tall window
        cx = client_w / 2.0 - region_x
        x0, x1 = max(0, int(cx - 4.7 * s)), int(cx - 3.3 * s)
        a, b = (i[int(h - 1.1 * s):, x0:x1].min(axis=2).astype(np.int16) for i in (before, after))
        fell, rose = int((a - b > 100).sum()), int((b - a > 100).sum())
        return fell >= 1.5 * s and fell > 2 * rose

    def _ensure_rod(self, sct, rect, equip_first: bool) -> bool:
        """Equip the profile's rod from the bag, then make sure slot 1 (the rod) is held.
        1 is pressed only when the hotbar clearly shows another slot (or nothing) held -
        never on a guess, because pressing it while the rod is out puts the rod away."""
        if equip_first:
            self._equip_from_bag(rect, sct)
            if self._stop.is_set():
                return False
        rx, ry, rw, rh = rect
        bx, by, bw, bh = band_region(rw, rh)
        img = before = None
        for attempt in range(3):
            if self._stop.is_set():
                return False
            seen = []
            for _ in range(3):                         # a few looks: UI effects can hide the outline
                try:
                    img = self._grab(sct, rx + bx, ry + by, bw, bh)
                    seen.append(equipped_slot(img, rw, bx, int(getattr(self.config, "hotbar_slots", 9))))
                except Exception:
                    seen.append(None)
                time.sleep(0.05)
            if 1 in seen:
                return True
            if all(v is None for v in seen) and attempt > 0:
                # can't tell. If slot 1's bright outline went dark after our press, the rod was
                # already out and we just put it away: take it out again. Otherwise leave it alone.
                try:
                    if self._slot1_went_dark(before, img, rw, bx):
                        key_tap(0x31, hold_sec=0.03)
                        return self._sleep(0.7)
                except Exception:
                    pass
                return True
            before = img
            ensure_roblox_cast_ready(rect)
            key_tap(0x31, hold_sec=0.03)               # 1 = hold the rod
            if not self._sleep(0.7):
                return False
        return False

    def _use_timed_item(self, sct, rect) -> None:
        """Hold the item in the chosen hotbar slot, click to use it, then take the rod again."""
        key = str(getattr(self.config, "timed_item_key", "3") or "3").strip()[:1]
        if not key.isdigit() or key in ("0", "1", "2"):
            if key == "2":
                self._set(message="Timed item skipped: slot 2 is the Equipment Bag - use 3-9")
            return
        self._set(message=f"Using the item in slot {key}")
        ensure_roblox_cast_ready(rect)
        key_tap(ord(key), hold_sec=0.03)
        if not self._sleep(0.6):
            return
        self._hold(True)
        self._sleep(0.08)
        self._hold(False)
        if not self._sleep(2.0):                      # totems play a short animation
            return
        self._ensure_rod(sct, rect, equip_first=False)

    # ---------------------------------------------------------------- perfect cast
    def _new_vision(self) -> ReelVision:
        """The reader for the picked rod's reel (Pinion's Aria has its own way in)."""
        mode = self.config.detector_mode
        return LemonVision() if mode == LEMON_MODE else LullabyVision() if mode == "lullaby" \
            else HalibutVision() if mode == "halibut_harpoon" \
            else SkinVision(mode) if mode in SKINS \
            else CustomVision(self.config.custom_rod) if mode == CUSTOM_MODE \
            else StellarVision() if mode == STELLAR_MODE \
            else ReelVision()

    def _reel_showing(self, sct, rect, every: bool = False) -> bool:
        """The reel minigame is on screen right now (two looks, same place). every = the normal reel
        counts too when the preset's rod has one of its own."""
        mode = self.config.detector_mode
        if every and mode == "pinion" and self._shows(sct, rect, PinionVision()):
            return True
        return self._reel_showing_own(sct, rect) or (
            every and mode in ("lullaby", LEMON_MODE, STELLAR_MODE) and self._shows(sct, rect, ReelVision()))

    def _shows(self, sct, rect, vision) -> bool:
        rx, ry, rw, rh = reel_rect(rect, self.config.reel_fit)
        seen = []
        try:
            sx, sy, sw, sh = vision.search_region(rw, rh)
            for _ in range(2):
                vision.reset()
                img = self._grab(sct, rx + sx, ry + sy, sw, sh)
                vr = vision.analyze(img, rw, rh, sx)
                vr = vr[0] if isinstance(vr, tuple) else vr
                if not vr.present:
                    return False
                seen.append((*vr.track_rows, *vr.track_cols))
        except Exception:
            return False
        return max(abs(a - b) for a, b in zip(*seen)) <= 4

    def _reel_showing_own(self, sct, rect) -> bool:
        rx, ry, rw, rh = reel_rect(rect, self.config.reel_fit)
        try:
            if self.config.detector_mode == WAR_MODE:
                twin = TwinReel(self.config)
                tx, ty, tw, th = twin.region(rw, rh)
                for _ in range(twin.CONFIRM):
                    if twin.find(self._grab(sct, rx + tx, ry + ty, tw, th), rw, rh, tx):
                        return True
                    if not twin.seen:
                        break
            return self._shows(sct, rect, self._new_vision())
        except Exception:
            return False

    def _plain_cast_hold(self, sct, rect, hold: float) -> bool:
        """Mouse is already down. Hold for `hold` s; True when the cast meter was seen, so the
        game surely took the click."""
        rx, ry, rw, rh = rect
        mx, my, mw, mh = CastMeter.region(rw, rh)
        t0 = time.perf_counter()
        seen = False
        while not self._stop.is_set():
            left = hold - (time.perf_counter() - t0)
            if left <= 0:
                break
            if seen or left < 0.13 or hold - left < 0.10:       # a look takes ~0.1 s
                self._sleep(min(left, 0.05))
                continue
            try:
                seen = CastMeter().find(self._grab(sct, rx + mx, ry + my, mw, mh), rh) is not None
            except Exception:
                seen = False
        return seen

    def _perfect_cast_hold(self, sct, rect) -> Optional[float]:
        """Mouse is already down. Watch the cast meter and return when it is time to let go.
        Returns the fill fraction at release (None if the meter was never seen)."""
        rx, ry, rw, rh = rect
        mx, my, mw, mh = CastMeter.region(rw, rh)
        target = float(getattr(self.config, "perfect_cast_target", 0.93))
        t0 = time.perf_counter()
        box = None
        tall = []                           # measured heights of the whole tube
        last_find = 0.0
        hist = []
        jumps = 0
        fills = []
        peak, gain = 0.0, 1.0
        result = None
        img = None
        while not self._stop.is_set():
            now = time.perf_counter()
            el = now - t0
            if el > (4.5 if peak >= 0.6 else 2.6):      # it goes up and down: a missed top comes again
                break
            # meter found but it never starts filling (camera too far out, or a rod
            # without a power meter): stop waiting and cast normally
            if box is not None and el > 0.9 and not any(x > 0.02 for x in fills):
                break
            try:
                # (re)find the tube now and then; keep the tallest box
                # whole tube already? (~20 x as tall as wide, however far out the camera is) A new
                # search takes ~0.14 s: in the middle of the climb it can miss the top
                good = box is not None and (box[3] - box[2]) >= min(0.14 * rh, 18 * (box[1] - box[0] + 1))
                stuck = box is not None and el > 0.45 and not any(x > 0.02 for x in fills[-8:])
                if box is None or ((not good or stuck) and now - last_find > 0.25 and el < 1.0):
                    last_find = now
                    img = self._grab(sct, rx + mx, ry + my, mw, mh)
                    m = CastMeter()
                    b = m.find(img, rh)
                    if b is not None and (box is None or stuck or (b[3] - b[2]) > (box[3] - box[2]) + 2):
                        box, tall = b, []
                    if box is None and el > 0.15 and self.config.detector_mode != "pinion" \
                            and self._reel_showing(sct, rect):
                        break                           # a fish is already on the line
                    if box is None:
                        if el > 1.0:
                            break                       # no meter: just cast
                        continue
                xl, xr, top, bot = box
                # Grab a bit around it and look again: the camera is often still moving after a
                # catch, so the tube slides by several pixels while it fills.
                pad = max(8, 2 * (xr - xl))
                gx0, gy0 = max(0, xl - pad), max(0, min(top - int(0.24 * (bot - top)),
                                                            bot - 24 * (xr - xl + 2)))   # text hides the top?
                gx1, gy1 = min(mw, xr + pad), min(mh, bot + int(0.06 * (bot - top)) + 4)
                strip = self._grab(sct, rx + mx + gx0, ry + my + gy0, gx1 - gx0, gy1 - gy0)
                m2 = CastMeter()
                b = m2.find(strip, rh)
                old = (xl - gx0, xr - gx0, top - gy0, bot - gy0)
                if b is not None and abs((b[1] - b[0]) - (xr - xl)) <= 3 and b[3] - b[2] >= 0.6 * (bot - top):
                    box = (b[0] + gx0, b[1] + gx0, b[2] + gy0, b[3] + gy0)
                    tall.append(m2.full_height(strip))
                else:
                    m2.box = old
                    m2.follow(strip)
                    if not tall:
                        tall.append(m2.full_height(strip))
                rows = m2.fill_rows(strip)
                tips = [x for x, seen in tall if seen]
                full = float(np.median(tips)) if tips else float(np.percentile([x for x, _ in tall], 70))
                f = None if rows is None else min(1.0, gain * rows / full)
            except Exception:
                break
            if f is None:
                continue
            # white text the fill has just reached reads as fill: no meter jumps that far at once
            if len(hist) >= 3 and jumps < 6 and f > hist[-1][1] + 0.06 + 5.0 * (now - hist[-1][0]):
                jumps += 1
                continue
            jumps = 0
            fills.append(round(f, 3))
            hist.append((now, f))
            peak = max(peak, f)
            if gain == 1.0 and 0.6 <= peak < 0.94 and f < peak - 0.12:
                gain = 0.94 / peak                      # it turned there: that was the top
            hist = hist[-8:]
            if len(hist) >= 2 and f < hist[-2][1] - 0.25:
                hist = hist[-1:]                        # meter wrapped: wait for the next climb
                continue
            # speed of the fill: a line through the last readings (single steps are jumpy, the
            # game draws fewer frames than are captured here)
            v, lead = 0.0, 0.06
            pts = [q for q in hist if now - q[0] <= 0.15]
            if len(pts) >= 3 and pts[-1][0] - pts[0][0] > 0.012:
                ts = np.array([q[0] - now for q in pts])
                v = min(4.0, max(0.0, float(np.polyfit(ts, [q[1] for q in pts], 1)[0])))
                gap = (pts[-1][0] - pts[0][0]) / (len(pts) - 1)
                lead = 0.06 + min(0.03, 0.5 * max(0.0, gap - 0.015))        # slow PC: older pictures
            # measured on the live game: a click lands ~60 ms after the picture it is based on, and
            # everything that lands within ~4 % of a full tube is PERFECT. Aim at full.
            aim = target + 0.065
            if f + v * lead >= aim or f >= target:
                left = aim - f - v * lead
                if left > 0 and v > 0.25:       # the tip hides the last few %: wait them out
                    self._sleep(min(0.2, left / v))
                    f = min(1.0, f + left)
                result = min(1.0, max(f, 1.0 - abs(1.0 - f - v * lead)))
                break
        if result is None and hist:
            result = hist[-1][1]
        self._log_cast(box, result, fills, img if box is None else None)
        return result

    def _log_cast(self, box, result, fills, img) -> None:
        if self.debug_dir is None:
            return
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            log = self.debug_dir / "casts.csv"
            if log.exists() and log.stat().st_size > 200_000:      # keep the log small
                log.write_text("".join(log.read_text(errors="ignore").splitlines(True)[-300:]))
            with open(log, "a", newline="") as f:
                f.write(f"{time.strftime('%H:%M:%S')},{box},{result},{' '.join(map(str, fills[-40:]))}\n")
            if img is not None and self._cast_saved < 6:
                self._cast_saved += 1
                self._save_debug(img, "castmiss")
        except Exception:
            pass

    # ---------------------------------------------------------------- misc
    def _pace(self, loop_t: float, budget: float) -> None:
        left = budget - (time.perf_counter() - loop_t)
        if left > 0.0005:
            time.sleep(left)

    def _exit_nav(self) -> None:
        if self._nav_active:
            key_tap(NAV_KEY_MAP.get(self.config.shake_nav_key, VK_OEM_5), hold_sec=0.03)
            self._nav_active = False

    def _nav_step(self, now: float, state_t: float, last: float) -> float:
        nav_vk = NAV_KEY_MAP.get(self.config.shake_nav_key, VK_OEM_5)
        if not self._nav_active:
            if now - state_t >= 0.45:
                key_tap(nav_vk, hold_sec=0.03)
                self._nav_active = True
                return now
            return last
        if now - last >= self.config.shake_interval_sec:
            key_tap(VK_RETURN, hold_sec=0.018)
            return now
        return last

    def _write_csv(self, rows) -> None:
        if self.debug_dir is None or not rows:
            return
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            files = sorted(self.debug_dir.glob("*_reel.csv"))
            for old in files[:-40]:
                try:
                    old.unlink()
                except Exception:
                    pass
            with open(self.debug_dir / f"{time.strftime('%H%M%S')}_reel.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["t", "fish", "bar_l", "bar_r", "hold", "seen", "progress"])
                w.writerows(rows)
        except Exception:
            pass
