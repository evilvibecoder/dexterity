"""Continuous fishing state machine with live telemetry and zero disk writes."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import threading
import time
from typing import Dict, Optional, Tuple

import mss
import numpy as np

from .catchtext import CatchJudge
from .config import AppConfig
from .controller import ControlOutput, ReelController
from .detector import (
    DetectionResult,
    create_detector,
    detect_shake_button,
)
from .win32_utils import (
    NAV_KEY_MAP,
    VK_OEM_5,
    VK_RETURN,
    begin_high_res_timer,
    end_high_res_timer,
    ensure_roblox_cast_ready,
    find_roblox_client_rect,
    get_primary_screen_size,
    is_roblox_foreground,
    key_tap,
    mouse_down,
    mouse_up,
    move_and_click,
)


class BotState(str, Enum):
    STOPPED = "STOPPED"
    PREVIEW = "PREVIEW"        # Monitor detection only (no clicks)
    CASTING = "CASTING"
    WAITING = "WAITING"        # Waiting for bite (+ optional Auto-Shake)
    REELING = "REELING"
    RECAST_DELAY = "RECAST_DELAY"


@dataclass
class BotTelemetry:
    state: BotState = BotState.STOPPED
    fps: float = 0.0
    catches: int = 0
    holding_mouse: bool = False
    roi_rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
    roblox_found: bool = False
    detection: DetectionResult = field(default_factory=DetectionResult)
    control: Optional[ControlOutput] = None
    message: str = "Ready. Press Start."
    lost: int = 0


class FishingBot:
    """Runs the fishing automation loop in a dedicated background thread."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._detector = create_detector(config.detector_mode)
        self._controller = ReelController(config)

        self._lock = threading.Lock()
        self._telemetry = BotTelemetry()
        self.judge = CatchJudge()       # was it really caught? see catchtext.py
        self._stop_event: threading.Event = threading.Event()
        self._run_id: int = 0
        self._thread: Optional[threading.Thread] = None

        self._mode: str = "stopped"  # "stopped" | "auto" | "preview"
        self._mouse_is_down: bool = False
        self._nav_active: bool = False
        self._nav_last_toggle_t: float = 0.0
        self._nav_recovery_count: int = 0
        # [FischMacro] vertical ROI follow: the minigame's height varies a little between
        # reels, so while not reeling we locate the dark track and shift the tight ROI.
        self._y_shift_px: int = 0
        self._y_scan_t: float = 0.0
        self._y_locked: bool = False

    # ------------------------------------------------------------------
    # Public control API
    # ------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def mode(self) -> str:
        return self._mode

    def get_telemetry(self) -> BotTelemetry:
        with self._lock:
            return BotTelemetry(
                state=self._telemetry.state,
                fps=self._telemetry.fps,
                catches=self._telemetry.catches,
                holding_mouse=self._telemetry.holding_mouse,
                roi_rect=self._telemetry.roi_rect,
                roblox_found=self._telemetry.roblox_found,
                detection=self._telemetry.detection,
                control=self._telemetry.control,
                message=self._telemetry.message,
                lost=self._telemetry.lost,
            )

    def start(self, preview_only: bool = False) -> None:
        if self.is_running:
            self.stop()
        self.judge.settle()
        # Recreate detector in case user changed detector_mode in settings
        self._detector = create_detector(self.config.detector_mode)
        self._mode = "preview" if preview_only else "auto"
        if not preview_only:
            with self._lock:
                # Reset catch counter automatically if previous run already hit its target
                if self.config.max_catches > 0 and self._telemetry.catches >= self.config.max_catches:
                    self._telemetry.catches = 0

        # Give EVERY thread its own immutable stop_event + run_id so an old thread
        # can NEVER survive a restart or overwrite telemetry (fixes PREVIEW<->REELING flicker!).
        stop_ev = threading.Event()
        with self._lock:
            self._run_id += 1
            run_id = self._run_id
            self._stop_event = stop_ev

        self._thread = threading.Thread(
            target=self._run_loop,
            args=(preview_only, stop_ev, run_id),
            name=f"AutoFischLoop-{run_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._run_id += 1
            stop_ev = self._stop_event
        stop_ev.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._mode = "stopped"
        self._safe_release_inputs(force_mouse_up=True)
        self._set_telemetry(
            state=BotState.STOPPED,
            holding_mouse=False,
            message="Stopped.",
        )

    def _count(self, change: Tuple[int, int]) -> int:
        with self._lock:
            self._telemetry.catches = max(0, self._telemetry.catches + change[0])
            self._telemetry.lost = max(0, self._telemetry.lost + change[1])
            return self._telemetry.catches

    def reset_catches(self) -> None:
        with self._lock:
            self._telemetry.catches = 0

    def reload_detector(self) -> None:
        """Hot-swap the active detector when user switches Profil Rod in GUI."""
        new_det = create_detector(self.config.detector_mode)
        with self._lock:
            self._detector = new_det

    # ------------------------------------------------------------------
    # Safe Win32 input wrappers
    # ------------------------------------------------------------------
    def _set_mouse(self, hold: bool) -> None:
        if hold and not self._mouse_is_down:
            mouse_down()
            self._mouse_is_down = True
        elif not hold and self._mouse_is_down:
            mouse_up()
            self._mouse_is_down = False

    def _force_reclick_mouse(
        self,
        hold: bool,
        roblox_rect: Optional[Tuple[int, int, int, int]],
    ) -> None:
        """Recover when Roblox swallowed a mouse_down/up edge or cursor left Roblox.

        CRITICAL: On Windows, sending a bare LEFTUP when the OS thinks LMB is
        already UP is silently ignored by Roblox if Roblox missed the earlier UP
        (causing bar to stay glued to the RIGHT wall!). Sending a tiny down->up
        pulse forces a guaranteed fresh falling edge in Roblox!
        """
        ensure_roblox_cast_ready(roblox_rect)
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

    def _exit_ui_navigation(self) -> bool:
        was_active = self._nav_active
        if self._nav_active:
            nav_vk = NAV_KEY_MAP.get(self.config.shake_nav_key, VK_OEM_5)
            key_tap(nav_vk, hold_sec=0.030)
            self._nav_active = False
        self._nav_last_toggle_t = 0.0
        self._nav_recovery_count = 0
        return was_active

    def _nav_shake_step(
        self,
        now: float,
        state_entered: float,
        last_shake_time: float,
    ) -> float:
        """One tick of UI-Navigation auto-shake. Returns updated last_shake_time.

        STRICTLY ZERO movement keys (no W/A/S/D, no Up/Down) so the character can
        NEVER move even 1 pixel. Only uses the UI Navigation toggle ('\\') + 'Enter'.

        Sequence:
        1. Wait 0.45s after cast so the bobber lands and ShakeUI spawns.
        2. Tap '\\' once to enter Roblox UI Navigation (auto-focuses SHAKE).
        3. After a 0.06s settle pause, tap ONLY 'Enter' at `shake_interval_sec`.
        4. Self-healing recovery (still zero movement keys!): if still stuck in
           WAITING after 1.8s (e.g. inverted toggle or slow cast), tap '\\' once
           to resync, and at most once more 0.7s later if ShakeUI spawned late.
        """
        nav_vk = NAV_KEY_MAP.get(self.config.shake_nav_key, VK_OEM_5)

        if not self._nav_active:
            if (now - state_entered) >= 0.45:
                key_tap(nav_vk, hold_sec=0.030)
                self._nav_active = True
                self._nav_last_toggle_t = now
                self._nav_recovery_count = 0
                return now
            return last_shake_time

        # Brief settle pause right after toggling UI Navigation ON
        if (now - self._nav_last_toggle_t) < 0.06:
            return last_shake_time

        # Desync / late-spawn recovery using ONLY the nav toggle key (never 'S')
        if self._nav_recovery_count == 0 and (now - self._nav_last_toggle_t) >= 1.80:
            key_tap(nav_vk, hold_sec=0.030)
            self._nav_last_toggle_t = now
            self._nav_recovery_count = 1
            return now
        if self._nav_recovery_count == 1 and (now - self._nav_last_toggle_t) >= 0.70:
            key_tap(nav_vk, hold_sec=0.030)
            self._nav_last_toggle_t = now
            self._nav_recovery_count = 2
            return now

        if (now - last_shake_time) < self.config.shake_interval_sec:
            return last_shake_time
        key_tap(VK_RETURN, hold_sec=0.018)
        return now

    def _safe_release_inputs(self, force_mouse_up: bool = False) -> None:
        try:
            if self._mouse_is_down or force_mouse_up:
                mouse_up()
            self._mouse_is_down = False
            # [Dexterity] only while Roblox is in front: elsewhere the key goes to another app and
            # Roblox stays in UI navigation (_nav_active is kept, so the next start knows)
            if is_roblox_foreground():
                self._exit_ui_navigation()
        except Exception:
            self._mouse_is_down = False
            self._nav_active = False

    def _sleep_interruptible(self, seconds: float, stop_ev: threading.Event) -> bool:
        """Sleep up to `seconds`, returning False early if stop was requested."""
        if seconds <= 0:
            return not stop_ev.is_set()
        return not stop_ev.wait(timeout=seconds)

    # ------------------------------------------------------------------
    # ROI computation
    # ------------------------------------------------------------------
    def resolve_roi(self) -> Tuple[Dict[str, int], Optional[Tuple[int, int, int, int]]]:
        """Return (mss monitor dict for track bar ROI, Roblox client rect or None)."""
        roblox_rect = find_roblox_client_rect()
        roi_cfg = self.config.roi

        if not roi_cfg.use_relative and roi_cfg.abs_width >= 40 and roi_cfg.abs_height >= 12:
            monitor = {
                "left": int(roi_cfg.abs_left),
                "top": int(roi_cfg.abs_top),
                "width": int(roi_cfg.abs_width),
                "height": int(roi_cfg.abs_height),
            }
            return monitor, roblox_rect

        if roblox_rect is not None:
            rx, ry, rw, rh = roblox_rect
        else:
            sw, sh = get_primary_screen_size()
            rx, ry, rw, rh = 0, 0, sw, sh

        left = int(rx + rw * roi_cfg.rel_x1)
        top = int(ry + rh * roi_cfg.rel_y1) + self._y_shift_px
        width = max(40, int(rw * (roi_cfg.rel_x2 - roi_cfg.rel_x1)))
        height = max(14, int(rh * (roi_cfg.rel_y2 - roi_cfg.rel_y1)))
        return {"left": left, "top": top, "width": width, "height": height}, roblox_rect

    def _update_y_shift(self, sct, roblox_rect) -> None:
        """[FischMacro] Find the reel track's bottom edge and shift the ROI to match."""
        roi_cfg = self.config.roi
        if not roi_cfg.use_relative or self._y_locked:
            return
        now = time.perf_counter()
        if now - self._y_scan_t < 0.25:
            return
        self._y_scan_t = now
        if roblox_rect is not None:
            rx, ry, rw, rh = roblox_rect
        else:
            sw, sh = get_primary_screen_size()
            rx, ry, rw, rh = 0, 0, sw, sh
        y0, y1 = int(rh * 0.74), int(rh * 0.94)
        x0, x1 = int(rw * 0.32), int(rw * 0.68)
        try:
            img = self._grab_rgb(sct, {"left": rx + x0, "top": ry + y0,
                                       "width": x1 - x0, "height": y1 - y0})
        except Exception:
            return
        r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
        black = ((r <= 32) & (g <= 32) & (b <= 42)).mean(axis=1)
        rows = black >= 0.25
        best = None
        run_start = None
        for i, v in enumerate(list(rows) + [False]):
            if v and run_start is None:
                run_start = i
            elif not v and run_start is not None:
                ln = i - run_start
                if rh * 0.022 <= ln <= rh * 0.06 and (best is None or ln > best[1] - best[0]):
                    best = (run_start, i - 1)
                run_start = None
        if best is None:
            return
        track_bottom = y0 + best[1]
        nominal_bottom = int(rh * (roi_cfg.rel_y2 - 0.0015))
        shift = track_bottom - nominal_bottom
        if abs(shift) <= int(rh * 0.06):
            self._y_shift_px = int(shift)

    def _grab_rgb(self, sct: mss.mss, region: Dict[str, int]) -> np.ndarray:
        raw = sct.grab(region)
        # mss returns BGRA uint8 buffer -> zero-copy view then slice BGR->RGB
        arr = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
        return arr[:, :, 2::-1]

    def _set_telemetry(self, run_id: Optional[int] = None, **kwargs) -> None:
        with self._lock:
            if run_id is not None and run_id != self._run_id:
                return
            for k, v in kwargs.items():
                setattr(self._telemetry, k, v)

    # ------------------------------------------------------------------
    # Main state-machine loop
    # ------------------------------------------------------------------
    def _run_loop(
        self,
        preview_only: bool,
        stop_ev: threading.Event,
        run_id: int,
    ) -> None:
        detector = self._detector
        detector.reset()
        self._controller.reset()

        state = BotState.PREVIEW if preview_only else BotState.CASTING
        hook_rect = None                         # the game window while reeling
        state_entered = time.perf_counter()
        last_seen_bar = 0.0
        last_seen_fish = 0.0
        lull_real_t = 0.0          # [Dexterity] last frame with REAL Lullaby evidence
        lull_last_ang = None
        lull_ok = False            # [Dexterity] real evidence seen while waiting for a bite
        reel_t0 = 0.0
        session_t0 = time.perf_counter()
        had_focus = False
        away_t: Optional[float] = None
        confirm_frames = 0
        last_shake_time = 0.0
        fps_frames = 0
        fps_t0 = time.perf_counter()
        fps_val = 0.0
        # Stuck-at-edge / dropped-click watchdog state during REELING
        stuck_hold_val: Optional[bool] = None
        stuck_since_t: float = 0.0
        stuck_start_bar: Optional[float] = None
        last_reclick_t: float = 0.0
        last_good_bar_c: Optional[float] = None
        last_good_bar_w: Optional[float] = None
        last_good_fish_x: Optional[float] = None
        last_fish_moved_t: float = 0.0
        fish_move_anchor_x: Optional[float] = None
        frozen_reclick_streak: int = 0
        first_cycle: bool = True
        lmb_desync_frames: int = 0

        begin_high_res_timer()
        try:
            mss_cls = getattr(mss, "MSS", mss.mss)
            with mss_cls() as sct:
                while not stop_ev.is_set():
                    loop_t0 = time.perf_counter()
                    done = self._count(self.judge.poll())
                    limit = int(self.config.max_catches)
                    if limit > 0 and done >= limit and state != BotState.REELING and not preview_only:
                        self._mode = "stopped"
                        self._set_telemetry(run_id=run_id, state=BotState.STOPPED, holding_mouse=False,
                                            message=f"Done - {limit} catches")
                        break
                    # Support live hot-swap of Profil Rod while Preview/Auto is running
                    with self._lock:
                        cur_det = self._detector
                    if cur_det is not detector:
                        detector = cur_det
                        detector.reset()
                        detector.set_reeling(state == BotState.REELING)
                        self._controller.reset()

                    if not preview_only:
                        self._y_locked = state == BotState.REELING
                    if state != BotState.REELING:
                        self._update_y_shift(sct, find_roblox_client_rect())
                    roi_mon, roblox_rect = self.resolve_roi()
                    roi_tuple = (
                        roi_mon["left"],
                        roi_mon["top"],
                        roi_mon["width"],
                        roi_mon["height"],
                    )

                    # [Dexterity] same as the Auto engine: never click or type while Roblox is
                    # closed / minimized, nor (option) while another window is in use
                    if not preview_only:
                        away = None
                        if roblox_rect is None:
                            away = "Roblox window not found"
                        elif self.config.pause_when_unfocused:
                            if is_roblox_foreground():
                                had_focus = True
                            elif had_focus:
                                away = "Paused - click back into Roblox to continue"
                        if away is not None:
                            if away_t is None:
                                away_t = loop_t0
                                self._set_mouse(False)
                            self._set_telemetry(run_id=run_id, roblox_found=roblox_rect is not None,
                                                holding_mouse=False, message=away)
                            if not self._sleep_interruptible(0.2, stop_ev):
                                break
                            continue
                        if away_t is not None:         # back: carry on where we were
                            gap = loop_t0 - away_t
                            away_t = None
                            state_entered += gap
                            last_seen_bar += gap
                            last_seen_fish += gap
                            lull_real_t += gap
                        mins = int(self.config.session_minutes or 0)
                        if mins and state == BotState.CASTING and loop_t0 - session_t0 >= mins * 60:
                            self._mode = "stopped"
                            self._set_telemetry(run_id=run_id, state=BotState.STOPPED, holding_mouse=False,
                                                message=f"Done - {mins} min session finished")
                            break

                    # Frame capture + detection (in RAM only, zero disk usage).
                    # If the active detector needs the strip above
                    # the track, capture both in ONE single fast BitBlt call!
                    want_above = detector.needs_above_strip
                    above_rgb: Optional[np.ndarray] = None
                    try:
                        if want_above:
                            strip_h = max(
                                24,
                                int(roi_mon["height"] * detector.above_strip_height_ratio),
                                int(roi_mon["width"] * detector.above_strip_width_ratio),
                            )
                            # [Dexterity] screens above the main one have negative y
                            y_min = min(0, roblox_rect[1] if roblox_rect else roi_mon["top"])
                            comb_top = max(y_min, roi_mon["top"] - strip_h)
                            actual_above_h = roi_mon["top"] - comb_top
                            comb_mon = {
                                "left": roi_mon["left"],
                                "top": comb_top,
                                "width": roi_mon["width"],
                                "height": actual_above_h + roi_mon["height"],
                            }
                            comb_rgb = self._grab_rgb(sct, comb_mon)
                            above_rgb = comb_rgb[:actual_above_h, :, :] if actual_above_h >= 8 else None
                            frame_rgb = comb_rgb[actual_above_h:, :, :]
                        else:
                            frame_rgb = self._grab_rgb(sct, roi_mon)
                    except Exception:
                        # Handle transient capture hiccup (e.g., window resize/minimize)
                        if not self._sleep_interruptible(0.15, stop_ev):
                            break
                        continue

                    if stop_ev.is_set():
                        break

                    det = detector.detect(frame_rgb, above_strip_rgb=above_rgb)

                    # [Dexterity] no (!) scan here: only the Halibut rod has harpoons

                    now = time.perf_counter()

                    # FPS counter
                    fps_frames += 1
                    if now - fps_t0 >= 0.5:
                        fps_val = fps_frames / (now - fps_t0)
                        fps_frames = 0
                        fps_t0 = now

                    # ------------------------------------------------------
                    # Mode 1: PREVIEW ONLY (monitor detection without input)
                    # ------------------------------------------------------
                    if preview_only:
                        if det.fish_detected and det.bar_detected:
                            crit_tag = " + [CRIT !]" if det.excl_x is not None else ""
                            msg = f"Preview: bar and fish found!{crit_tag}"
                        elif det.bar_detected:
                            msg = "Preview: bar found, looking for the fish..."
                        elif det.fish_detected:
                            msg = "Preview: fish found, no bar (check the Rod preset)..."
                        else:
                            msg = "Preview: waiting for the minigame..."
                        self._set_telemetry(
                            run_id=run_id,
                            state=BotState.PREVIEW,
                            fps=fps_val,
                            holding_mouse=False,
                            roi_rect=roi_tuple,
                            roblox_found=roblox_rect is not None,
                            detection=det,
                            control=None,
                            message=msg,
                        )
                        self._pace_loop(loop_t0)
                        continue

                    # ------------------------------------------------------
                    # Mode 2: FULL AUTOMATION STATE MACHINE
                    # ------------------------------------------------------
                    if state == BotState.CASTING:
                        self._safe_release_inputs(force_mouse_up=True)
                        detector.reset()
                        detector.set_reeling(False)
                        self._controller.reset()

                        # Only allow manual mid-catch jump on the very first loop after
                        # pressing F1 (never right after RECAST_DELAY where a fading bar
                        # could otherwise skip casting!)
                        if first_cycle and det.fish_detected and det.bar_detected and (
                            self.config.detector_mode != "lullaby" or det.fish_confidence >= 0.5
                        ):
                            first_cycle = False
                            ensure_roblox_cast_ready(roblox_rect)
                            mouse_up()
                            self._mouse_is_down = False
                            detector.set_reeling(True)
                            stuck_hold_val = None
                            stuck_start_bar = None
                            lmb_desync_frames = 0
                            frozen_reclick_streak = 0
                            last_good_bar_c = det.bar_center
                            last_good_bar_w = det.bar_width
                            last_good_fish_x = det.fish_x
                            fish_move_anchor_x = det.fish_x
                            last_fish_moved_t = now
                            state = BotState.REELING
                            state_entered = now
                            last_seen_bar = now
                            last_seen_fish = now
                            lull_real_t = reel_t0 = now
                            lull_last_ang = None
                            continue
                        first_cycle = False

                        # Make sure Roblox is focused & cursor is inside safe center viewport
                        # (away from Chat, Leaderboard, Topbar, Hotbar, and Auto-FISCH GUI)
                        ensure_roblox_cast_ready(roblox_rect)
                        # Guaranteed clean rising edge (>=2 full 60 FPS Roblox frames) before cast
                        mouse_up()
                        self._mouse_is_down = False
                        if not self._sleep_interruptible(0.035, stop_ev):
                            break

                        self._set_telemetry(
                            run_id=run_id,
                            state=BotState.CASTING,
                            fps=fps_val,
                            holding_mouse=True,
                            roi_rect=roi_tuple,
                            roblox_found=roblox_rect is not None,
                            detection=det,
                            control=None,
                            message=f"Casting ({self.config.cast_hold_sec:.2f}s)...",
                        )
                        self._set_mouse(True)
                        if not self._sleep_interruptible(self.config.cast_hold_sec, stop_ev):
                            break
                        self._set_mouse(False)
                        if not self._sleep_interruptible(self.config.post_cast_delay_sec, stop_ev):
                            break

                        state = BotState.WAITING
                        state_entered = time.perf_counter()
                        confirm_frames = 0
                        lull_ok, lull_last_ang = False, None
                        last_shake_time = 0.0
                        continue

                    elif state == BotState.WAITING:
                        # Require 3 consecutive frames (~30ms) with fish + bar so the
                        # entrance slide-in finishes before the first REELING click fires
                        if det.fish_detected and det.bar_detected:
                            confirm_frames += 1
                            # [Dexterity] Lullaby: warm + dark scenery passes for bar + arch,
                            # so also wait for the fish pill or a moving needle
                            if self.config.detector_mode == "lullaby":
                                real, lull_last_ang = self._lullaby_real(det, lull_last_ang)
                                lull_ok = lull_ok or real
                            if confirm_frames >= 3 and (
                                lull_ok or self.config.detector_mode != "lullaby"
                            ):
                                exited_nav = self._exit_ui_navigation()
                                if exited_nav:
                                    # Brief settle pause so Roblox finishes closing UI Nav
                                    # before the first REELING mouse_down() fires
                                    if not self._sleep_interruptible(0.04, stop_ev):
                                        break
                                ensure_roblox_cast_ready(roblox_rect)
                                mouse_up()
                                self._mouse_is_down = False
                                detector.reset()
                                detector.set_reeling(True)
                                self._controller.reset()
                                stuck_hold_val = None
                                stuck_start_bar = None
                                lmb_desync_frames = 0
                                frozen_reclick_streak = 0
                                last_good_bar_c = det.bar_center
                                last_good_bar_w = det.bar_width
                                last_good_fish_x = det.fish_x
                                fish_move_anchor_x = det.fish_x
                                state = BotState.REELING
                                now_enter = time.perf_counter()
                                state_entered = now_enter
                                last_seen_bar = now_enter
                                last_seen_fish = now_enter
                                last_fish_moved_t = now_enter
                                lull_real_t = reel_t0 = now_enter
                                lull_last_ang = None
                                continue
                        else:
                            confirm_frames = 0
                            lull_ok, lull_last_ang = False, None

                        # Optional Auto-Shake (off by default for 100% lure rods)
                        shake_mode = self.config.auto_shake_mode
                        if shake_mode == "navigation":
                            last_shake_time = self._nav_shake_step(
                                now, state_entered, last_shake_time
                            )
                        elif shake_mode == "enter":
                            # [FischMacro] plain Enter spam (no UI-navigation toggle)
                            if (now - state_entered) >= 0.45 and (
                                now - last_shake_time
                            ) >= self.config.shake_interval_sec:
                                key_tap(VK_RETURN, hold_sec=0.018)
                                last_shake_time = now
                        elif shake_mode == "click":
                            if (now - last_shake_time) >= max(0.18, self.config.shake_interval_sec):
                                if roblox_rect is not None:
                                    rx, ry, rw, rh = roblox_rect
                                else:
                                    sw, sh = get_primary_screen_size()
                                    rx, ry, rw, rh = 0, 0, sw, sh
                                full_mon = {"left": rx, "top": ry, "width": rw, "height": rh}
                                full_rgb = self._grab_rgb(sct, full_mon)
                                pos = detect_shake_button(full_rgb)
                                if pos is not None:
                                    move_and_click(rx + pos[0], ry + pos[1])
                                last_shake_time = now

                        # Timeout failsafe -> recast (wait briefly if UI Nav just closed
                        # so Roblox doesn't swallow the next cast click!).
                        # When Auto-Shake is active (<100% Lure), guarantee at least 5.5s
                        # so Turbo/Fast short timeouts never interrupt shaking mid-way.
                        elapsed_wait = now - state_entered
                        effective_timeout = float(self.config.wait_timeout_sec)
                        if shake_mode != "off":
                            effective_timeout = max(effective_timeout, 5.5)
                        if elapsed_wait >= effective_timeout:
                            exited_nav = self._exit_ui_navigation()
                            if exited_nav:
                                if not self._sleep_interruptible(0.06, stop_ev):
                                    break
                            state = BotState.CASTING
                            state_entered = time.perf_counter()
                            self._set_telemetry(
                                run_id=run_id,
                                state=BotState.CASTING,
                                message="No bite - recasting",
                            )
                            continue

                        wait_label = (
                            f"Waiting for a bite ({elapsed_wait:.0f}s)"
                            if shake_mode == "off"
                            else f"Waiting for a bite, shaking ({elapsed_wait:.0f}s)"
                        )
                        self._set_telemetry(
                            run_id=run_id,
                            state=BotState.WAITING,
                            fps=fps_val,
                            holding_mouse=False,
                            roi_rect=roi_tuple,
                            roblox_found=roblox_rect is not None,
                            detection=det,
                            control=None,
                            message=wait_label,
                        )

                    elif state == BotState.REELING:
                        # Anomaly rescue (ONLY while actively REELING): if a boss/event
                        # freeze, ice-tint, or color-shift breaks the rod's normal bar
                        # palette, rescue tracking via universal contrast-bar fallback.
                        # CRITICAL: NEVER fabricate det.fish_detected on empty post-catch
                        # water when NO anomaly bar was found — otherwise blind_tracking
                        # would hold LMB after the catch ends and cause stuttered/missed casts!
                        anomaly_rescued = False
                        if not det.bar_detected and not det.metronome_active:
                            if det.fish_detected or (now - last_seen_bar) < 0.25:
                                ab = detector.detect_anomaly_bar(
                                    frame_rgb, last_good_bar_c, last_good_bar_w
                                )
                                if ab is not None:
                                    det.bar_left = ab[0]
                                    det.bar_right = ab[1]
                                    det.bar_width = max(0.025, ab[1] - ab[0])
                                    det.bar_center = 0.5 * (ab[0] + ab[1])
                                    det.bar_detected = True
                                    det.active = True
                                    anomaly_rescued = True
                                    # Only rescue fish pill when a real anomaly bar was confirmed!
                                    if not det.fish_detected:
                                        af = detector.detect_anomaly_fish(frame_rgb, last_good_fish_x)
                                        if af is not None:
                                            det.fish_x = af
                                            det.fish_detected = True
                                            det.fish_confidence = 0.40

                        if det.fish_detected and (det.bar_detected or det.fish_confidence >= 0.55):
                            last_seen_fish = now
                            if det.fish_x is not None:
                                last_good_fish_x = det.fish_x
                                if det.fish_confidence >= 0.55:
                                    if fish_move_anchor_x is None:
                                        fish_move_anchor_x = det.fish_x
                                    elif abs(det.fish_x - fish_move_anchor_x) >= 0.008:
                                        fish_move_anchor_x = det.fish_x
                                        last_fish_moved_t = now
                        if det.active or det.bar_detected:
                            last_seen_bar = now
                            if det.bar_center is not None:
                                last_good_bar_c = det.bar_center
                            if det.bar_width is not None:
                                last_good_bar_w = det.bar_width

                        # End quickly (~0.35-0.45s) when BOTH fish & bar disappear cleanly;
                        # if fish is actively MOVING while a boss hides/blinks the bar, keep
                        # REELING alive up to 4.5s (static idle BG can never fake motion!).
                        if roblox_rect:
                            hook_rect = roblox_rect
                            self.judge.peek(roblox_rect, now - last_seen_bar >= 0.1 or now - last_seen_fish >= 0.2)
                        bar_gone = (now - last_seen_bar) >= self.config.reel_end_grace_sec
                        fish_still_alive = (now - last_seen_fish) < 0.25
                        fish_moving_alive = fish_still_alive and ((now - last_fish_moved_t) < 1.50)
                        bar_gone_limit = (
                            4.50
                            if fish_moving_alive
                            else max(1.10, self.config.reel_end_grace_sec + 0.65)
                        )
                        bar_gone_hard = (now - last_seen_bar) >= bar_gone_limit
                        fish_gone_long = (now - last_seen_fish) >= max(
                            0.60, self.config.reel_end_grace_sec + 0.25
                        )
                        should_end = (bar_gone and not fish_still_alive) or bar_gone_hard or fish_gone_long
                        # [Dexterity] Lullaby: after the catch, warm scenery / the gold catch
                        # pop-up can pass for the cream bar and a dark scene for the arch, so
                        # the reel never "ended". Only REAL evidence keeps it going: the fish
                        # pill actually seen, or the metronome needle actually moving.
                        if self.config.detector_mode == "lullaby":
                            real, lull_last_ang = self._lullaby_real(det, lull_last_ang)
                            if real:
                                lull_real_t = now
                            if now - lull_real_t >= 1.5:
                                should_end = True
                        if reel_t0 and now - reel_t0 >= 150.0:
                            should_end = True      # safety: no reel lasts this long

                        if not should_end:
                            # Catch-ending clean release: once BOTH bar & fish vanish for >=0.08s
                            # (not a 1-frame flicker and not an invisible-bar boss where fish is
                            # still visible), release LMB immediately so Roblox gets a clean
                            # mouse_up() right as the minigame closes — zero stray clicks!
                            both_vanished_cleanly = (
                                (not det.bar_detected)
                                and (not det.fish_detected)
                                and (not det.metronome_active)
                                and (now - last_seen_bar) >= 0.08
                                and (now - last_seen_fish) >= 0.08
                            )
                            if both_vanished_cleanly:
                                self._set_mouse(False)
                                self._set_telemetry(
                                    run_id=run_id,
                                    state=BotState.REELING,
                                    fps=fps_val,
                                    holding_mouse=False,
                                    roi_rect=roi_tuple,
                                    roblox_found=roblox_rect is not None,
                                    detection=det,
                                    control=None,
                                    message="Finishing the catch...",
                                )
                                self._pace_loop(loop_t0)
                                continue

                            ctrl = self._controller.update(det, now)
                            # Display confirmed/held (!) drop-zone marker only when Auto-CRIT is on
                            if self.config.halibut_auto_crit:
                                det.excl_x = self._controller._active_excl_x
                            else:
                                det.excl_x = None
                            self._set_mouse(ctrl.hold_mouse)

                            # Universal bidirectional stuck-at-wall / slow-bar-safe / freeze-break
                            # watchdog (inversion-aware via ctrl.want_move_right!).
                            # Relies on REAL camera bar motion rather than OS async key state so
                            # swapped buttons / touchpads never cause spurious re-clicks.
                            # Skipped in metronome mode (Lullaby) where clicks MUST stay on-beat!
                            reclicked = False
                            freeze_breaking = False
                            if (
                                not det.metronome_active
                                and det.bar_detected
                                and det.bar_center is not None
                            ):
                                bc = det.bar_center
                                bw = det.bar_width if det.bar_width is not None else 0.14
                                want_r = ctrl.want_move_right
                                at_right_wall = bc >= (1.0 - bw * 0.5 - 0.030)
                                at_left_wall = bc <= (bw * 0.5 + 0.030)
                                strong_intent = (
                                    (
                                        want_r
                                        and (ctrl.signal >= 0.06 or ctrl.error >= 0.045)
                                        and not at_right_wall
                                    )
                                    or (
                                        (not want_r)
                                        and (ctrl.signal <= -0.06 or ctrl.error <= -0.045)
                                        and not at_left_wall
                                    )
                                )
                                if (
                                    not strong_intent
                                    or stuck_hold_val != want_r
                                    or stuck_start_bar is None
                                ):
                                    stuck_hold_val = want_r
                                    stuck_since_t = now
                                    stuck_start_bar = bc
                                    if not strong_intent:
                                        frozen_reclick_streak = 0
                                else:
                                    progress = (
                                        (bc - stuck_start_bar)
                                        if want_r
                                        else (stuck_start_bar - bc)
                                    )
                                    if progress >= 0.010:
                                        stuck_since_t = now
                                        stuck_start_bar = bc
                                        frozen_reclick_streak = 0
                                    elif progress >= 0.003:
                                        # Slow/heavy bar debuff IS creeping in the right direction:
                                        # allow generous 0.38s before assuming stuck (0 false re-clicks!)
                                        frozen_reclick_streak = 0
                                        if (now - stuck_since_t) >= 0.38 and (now - last_reclick_t) >= 0.30:
                                            self._force_reclick_mouse(ctrl.hold_mouse, roblox_rect)
                                            self._controller.notify_watchdog_reclick(now)
                                            stuck_since_t = now
                                            stuck_start_bar = bc
                                            last_reclick_t = now
                                            reclicked = True
                                    else:
                                        # Dead-still frozen bar, dropped click, or inverted control:
                                        # 1st unstick at 0.16s; if dead-still >=2x (boss Freeze Bar!),
                                        # switch to brisk 0.12s (~8/s) freeze-break pulses!
                                        is_frozen_solid = (
                                            frozen_reclick_streak >= 2
                                            and abs(bc - stuck_start_bar) < 0.003
                                            and abs(ctrl.error) >= 0.06
                                        )
                                        wait_lim = 0.12 if is_frozen_solid else 0.16
                                        cd_lim = 0.12 if is_frozen_solid else 0.22
                                        if (now - stuck_since_t) >= wait_lim and (now - last_reclick_t) >= cd_lim:
                                            self._force_reclick_mouse(ctrl.hold_mouse, roblox_rect)
                                            self._controller.notify_watchdog_reclick(now)
                                            self._controller._bar_vel = 0.0
                                            stuck_since_t = now
                                            stuck_start_bar = bc
                                            last_reclick_t = now
                                            frozen_reclick_streak += 1
                                            reclicked = True
                                            freeze_breaking = is_frozen_solid

                            if det.metronome_active:
                                ang_txt = f"{det.metronome_angle:.0f}°" if det.metronome_angle is not None else "-"
                                if ctrl.metronome_hit or ctrl.hold_mouse:
                                    reel_msg = f"Lullaby Metronome: {ang_txt} [HIT!] ({det.metronome_box_count} targets)"
                                else:
                                    reel_msg = f"Lullaby Metronome: {ang_txt} ({det.metronome_box_count} targets)"
                            elif ctrl.controls_inverted:
                                reel_msg = "Controls are flipped - following the flip"
                            elif ctrl.blind_tracking:
                                reel_msg = "Bar hidden - predicting where it is"
                            elif freeze_breaking:
                                reel_msg = "Bar frozen - clicking to free it"
                            elif reclicked:
                                reel_msg = "Bar was stuck - clicked again"
                            elif anomaly_rescued:
                                reel_msg = "Bar changed colour - still tracking"
                            elif ctrl.breaking_perfect:
                                reel_msg = "Anti-perfect: slipping off the fish briefly"
                            elif ctrl.chasing_crit:
                                reel_msg = "Harpoon (!): holding the bar under it"
                            else:
                                reel_msg = "Reeling"
                            self._set_telemetry(
                                run_id=run_id,
                                state=BotState.REELING,
                                fps=fps_val,
                                holding_mouse=ctrl.hold_mouse,
                                roi_rect=roi_tuple,
                                roblox_found=roblox_rect is not None,
                                detection=det,
                                control=ctrl,
                                message=reel_msg,
                            )
                        else:
                            # Minigame ended cleanly
                            self._set_mouse(False)
                            detector.set_reeling(False)
                            total_catches = self._count(self.judge.open(roblox_rect, None) if roblox_rect
                                                        else (1, 0))

                            # Check target catch limit (0 = unlimited)
                            limit = int(self.config.max_catches)
                            if limit > 0 and total_catches >= limit:
                                self._mode = "stopped"
                                self._set_telemetry(
                                    run_id=run_id,
                                    state=BotState.STOPPED,
                                    holding_mouse=False,
                                    message=f"Done - {limit} catches",
                                )
                                break

                            state = BotState.RECAST_DELAY
                            state_entered = now
                            continue

                    elif state == BotState.RECAST_DELAY:
                        self._set_mouse(False)
                        delay = max(0.0, float(self.config.recast_delay_sec))
                        self._set_telemetry(
                            run_id=run_id,
                            state=BotState.RECAST_DELAY,
                            fps=fps_val,
                            holding_mouse=False,
                            roi_rect=roi_tuple,
                            roblox_found=roblox_rect is not None,
                            detection=det,
                            control=None,
                            message=(
                                "Reel over - recasting" if self.judge.busy
                                else "Caught! Recasting..."
                                if delay <= 0.01
                                else f"Caught! Recasting in {delay:.2f}s..."
                            ),
                        )
                        if not self._sleep_interruptible(delay, stop_ev):
                            break
                        state = BotState.CASTING
                        state_entered = time.perf_counter()
                        continue

                    self._pace_loop(loop_t0)
        except Exception as exc:
            self._mode = "stopped"
            self._set_telemetry(
                run_id=run_id,
                state=BotState.STOPPED,
                holding_mouse=False,
                message=f"Error: {exc}",
            )
        finally:
            if not preview_only:
                self._safe_release_inputs()
            # stopped with a fish on: the game may still say it was caught
            on = not preview_only and state == BotState.REELING and hook_rect is not None
            self.judge.finish(self._count, (hook_rect, 0.0) if on else None)
            end_high_res_timer()

    def _lullaby_real(self, det: DetectionResult, last_ang: Optional[float]):
        """[Dexterity] (real Lullaby evidence this frame?, needle angle to compare with next).
        The angle is kept until the needle is 2+ degrees away from it, so a slow needle or a
        high frame rate (under 2 degrees per frame) still counts as moving."""
        ang = det.metronome_angle if det.metronome_active else None
        moving = ang is not None and last_ang is not None and abs(ang - last_ang) >= 2.0
        if ang is not None and (moving or last_ang is None):
            last_ang = ang
        return (det.fish_detected and det.fish_confidence >= 0.5) or moving, last_ang

    def _pace_loop(self, loop_t0: float) -> None:
        target_dt = 1.0 / max(20, int(self.config.target_fps))
        elapsed = time.perf_counter() - loop_t0
        rem = target_dt - elapsed
        if rem > 0.001:
            time.sleep(rem)
