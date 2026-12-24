"""Physics-aware PD reeling controller for Fisch."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

from .config import AppConfig
from .detector import DetectionResult


@dataclass
class ControlOutput:
    hold_mouse: bool
    error: float
    bar_vel: float
    fish_vel: float
    signal: float
    breaking_perfect: bool = False
    chasing_crit: bool = False
    metronome_hit: bool = False
    blind_tracking: bool = False
    controls_inverted: bool = False
    want_move_right: bool = False


class ReelController:
    """Computes whether Left Mouse should be held or released each frame.

    Fisch bar physics behave like a 1D double integrator (holding accelerates right,
    releasing accelerates left). A PD controller with smoothed velocity estimates
    prevents oscillation/overshoot across all rod bar widths.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._prev_bar: Optional[float] = None
        self._prev_fish: Optional[float] = None
        self._prev_fresh_t: Optional[float] = None
        self._last_fresh_fish_t: Optional[float] = None
        self._bar_vel: float = 0.0
        self._fish_vel: float = 0.0
        self._holding: bool = False
        self._last_flip_t: float = -1.0

        # Anti-Perfect Catch state (resets every catch)
        self._reel_start_t: Optional[float] = None
        self._perfect_broken: bool = False
        self._break_start_t: Optional[float] = None
        self._break_dir_right: Optional[bool] = None
        self._break_cooldown_until: float = 0.0
        self._outside_since_t: Optional[float] = None

        # Halibut Auto-CRIT (!) hold memory + 2-frame confirmation debounce:
        # 1) Requires 2 consecutive matching frames to confirm a new (!) (blocks 1-frame noise!)
        # 2) Holds the (!) drop zone for 0.90s AFTER the badge disappears while arrows fall!
        self._active_excl_x: Optional[float] = None
        self._excl_last_seen_t: Optional[float] = None
        self._pending_excl_x: Optional[float] = None
        self._pending_excl_hits: int = 0
        self._crit_chase_start_t: Optional[float] = None
        self._crit_handoff_until: float = 0.0
        self._smooth_target_x: Optional[float] = None

        # Lullaby Metronome timing latch (1 clean click per sweep pass per target box)
        self._metro_hit_zone: Optional[int] = None
        self._metro_tap_until: float = 0.0
        self._metro_cooldown_until: float = 0.0
        self._metro_outside_since: Optional[float] = None

        # Anti-Boss v2 adaptive physics & anomaly resilience (zero overhead on normal fish)
        self._est_bar_accel: float = 2.40          # Online bar acceleration estimate (clamped 1.2..5.5)
        self._prev_bar_vel: float = 0.0
        self._last_good_bar_t: Optional[float] = None
        self._blind_bar_c: Optional[float] = None  # Bounded dead-reckoning ONLY when bar is invisible >60ms
        self._blind_vel: float = 0.0
        self._blind_last_t: Optional[float] = None
        self._controls_inverted: bool = False
        self._inv_score: float = 0.0
        self._inv_cooldown_until: float = 0.0
        self._reclicks_during_inv: int = 0

    def reset(self) -> None:
        self._prev_bar = None
        self._prev_fish = None
        self._prev_fresh_t = None
        self._last_fresh_fish_t = None
        self._bar_vel = 0.0
        self._fish_vel = 0.0
        self._holding = False
        self._last_flip_t = -1.0
        self._reel_start_t = None
        self._perfect_broken = False
        self._break_start_t = None
        self._break_dir_right = None
        self._break_cooldown_until = 0.0
        self._outside_since_t = None
        self._active_excl_x = None
        self._excl_last_seen_t = None
        self._pending_excl_x = None
        self._pending_excl_hits = 0
        self._crit_chase_start_t = None
        self._crit_handoff_until = 0.0
        self._smooth_target_x = None
        self._metro_hit_zone = None
        self._metro_tap_until = 0.0
        self._metro_cooldown_until = 0.0
        self._metro_outside_since = None
        self._est_bar_accel = 2.40
        self._prev_bar_vel = 0.0
        self._last_good_bar_t = None
        self._blind_bar_c = None
        self._blind_vel = 0.0
        self._blind_last_t = None
        self._controls_inverted = False
        self._inv_score = 0.0
        self._inv_cooldown_until = 0.0
        self._reclicks_during_inv = 0

    def force_hold(self, now: float) -> None:
        """The engine keeps the button down although update() would let go."""
        if not self._holding:
            self._holding, self._last_flip_t = True, now

    def notify_watchdog_reclick(self, now: float, pinned: bool = False) -> None:
        """Called when state_machine forces a hardware click re-sync.

        Distinguishes dropped clicks (immediately fixed by 1 re-click) from
        genuine Inverted Controls (continues accelerating wrong way AFTER re-click!).
        """
        if self._inv_score > 0.02 or pinned:
            self._reclicks_during_inv += 1
            # give the re-click time to work: only wrong-way motion AFTER it proves inversion
            self._inv_score = min(self._inv_score, 0.12)

    def _apply_inversion(self, want_right: bool) -> bool:
        return (not want_right) if self._controls_inverted else want_right

    def update(self, det: DetectionResult, now: float) -> ControlOutput:
        if self._reel_start_t is None:
            self._reel_start_t = now

        # ------------------------------------------------------------------
        # Metronome / Clock-Dial Mode (e.g. Lullaby rod & all Compositions):
        # NEVER press LMB off-beat (misses subtract progress & buff time!).
        # Only press LMB when the sweeping needle enters a target box, once
        # per pass through each box; release after a crisp ~65ms tap (or hold
        # slightly longer only if a narrower bar needs to slide right toward fish).
        # ------------------------------------------------------------------
        if det.metronome_active:
            bar_c_m = det.bar_center if det.bar_center is not None else 0.5
            fish_x_m = det.fish_x if det.fish_x is not None else bar_c_m
            bar_w_m = det.bar_width if det.bar_width is not None else 0.85
            err_m = fish_x_m - bar_c_m

            hit_now = False
            # Fisch ignores metronome taps in the first ~1.2 s after the hook, so don't spend them
            warmup = (now - self._reel_start_t) < 1.25
            if det.metronome_in_zone and det.metronome_zone_id is not None and not warmup:
                self._metro_outside_since = None
                if (
                    det.metronome_zone_id != self._metro_hit_zone
                    and now >= self._metro_cooldown_until
                ):
                    self._holding = True
                    self._metro_hit_zone = det.metronome_zone_id
                    self._metro_tap_until = now + 0.065
                    self._metro_cooldown_until = now + 0.16
                    hit_now = True
            else:
                # Debounce exit slightly (~45ms) so a 1-frame visual flash inside a wide
                # zone (e.g. Quickening Symphony) never unlatches & double-clicks!
                if self._metro_hit_zone is not None:
                    if self._metro_outside_since is None:
                        self._metro_outside_since = now
                    elif (now - self._metro_outside_since) >= 0.045:
                        self._metro_hit_zone = None
                        self._metro_outside_since = None

            if self._holding and now >= self._metro_tap_until:
                # Hybrid hold: if bar is narrower (<78%) and fish is well to the right,
                # keep holding smoothly while still inside safe gap before next beat
                need_push_right = (bar_w_m < 0.78) and (err_m > 0.07) and (not det.metronome_in_zone)
                if not need_push_right:
                    self._holding = False

            return ControlOutput(
                hold_mouse=self._holding,
                error=err_m,
                bar_vel=0.0,
                fish_vel=0.0,
                signal=1.0 if self._holding else 0.0,
                metronome_hit=hit_now,
            )

        # Track real camera bar vs invisible/blinking bar blind-drift estimator:
        # 1) When det.bar_detected is True (99.9% of frames), use 100% real camera bar_c.
        # 2) ONLY when bar vanishes >60ms while fish is still alive (boss invisible/blink
        #    passive), run a conservative damped drift estimator so the bar shadows the
        #    moving fish instead of freezing bar_c & slamming endlessly into a wall!
        if det.fish_detected and det.fish_x is not None:
            self._last_fresh_fish_t = now
            fish_x = det.fish_x
        else:
            fish_x = self._prev_fish

        bar_w = det.bar_width if det.bar_width is not None else 0.14
        blind_tracking = False
        # ONLY enter blind-tracking if a REAL detector fish hit (conf >= 0.55) is
        # visibly present on screen (genuine invisible/blinking boss passive).
        # NEVER activate after a catch ends or on low-confidence fallback hits!
        fish_alive_for_blind = (
            det.fish_detected and det.fish_confidence >= 0.55
        ) or (
            self._blind_bar_c is not None
            and self._last_fresh_fish_t is not None
            and (now - self._last_fresh_fish_t) < 0.20
        )
        if det.bar_detected and det.bar_center is not None:
            bar_c = det.bar_center
            self._last_good_bar_t = now
            self._blind_bar_c = None
            self._blind_last_t = None
        elif (
            fish_alive_for_blind
            and self._prev_bar is not None
            and self._last_good_bar_t is not None
            and (now - self._last_good_bar_t) >= 0.06
        ):
            # Bar genuinely vanished (invisible/blinking boss passive) -> conservative drift
            blind_tracking = True
            if self._blind_bar_c is None:
                self._blind_bar_c = self._prev_bar
                self._blind_vel = max(-1.8, min(1.8, self._bar_vel * 0.75))
                self._blind_last_t = now
            dt_bl = max(0.0, min(0.05, now - (self._blind_last_t or now)))
            self._blind_last_t = now
            if dt_bl > 0.0:
                a_bl = max(1.0, min(2.8, self._est_bar_accel * 0.85))
                push_dir = -1.0 if self._controls_inverted else 1.0
                acc_dir = push_dir if self._holding else -push_dir
                self._blind_vel = (self._blind_vel + acc_dir * a_bl * dt_bl) * (0.94 ** (dt_bl * 60.0))
                self._blind_vel = max(-2.2, min(2.2, self._blind_vel))
                half_w_bl = bar_w * 0.5
                next_bl = self._blind_bar_c + self._blind_vel * dt_bl
                if next_bl <= half_w_bl:
                    next_bl = half_w_bl
                    self._blind_vel = max(0.0, self._blind_vel)
                elif next_bl >= 1.0 - half_w_bl:
                    next_bl = 1.0 - half_w_bl
                    self._blind_vel = min(0.0, self._blind_vel)
                self._blind_bar_c = next_bl
            bar_c = self._blind_bar_c
            self._bar_vel = self._blind_vel
        else:
            bar_c = self._prev_bar

        if fish_x is None or bar_c is None:
            return ControlOutput(
                hold_mouse=self._holding,
                error=0.0,
                bar_vel=self._bar_vel,
                fish_vel=self._fish_vel,
                signal=0.0,
                want_move_right=self._apply_inversion(self._holding),
            )

        # Estimate smoothed velocities ONLY from real camera measurements.
        # Skip brief (<30ms) exact duplicate frames from 60fps Roblox vs 85-100fps bot
        # so bar_vel doesn't sawtooth, while guaranteeing >=30ms always updates cleanly
        # (prevents any frozen-frame / wall deadlock!).
        if self._prev_fresh_t is None:
            if det.bar_detected and det.bar_center is not None:
                self._prev_bar = bar_c
            if det.fish_detected and det.fish_x is not None:
                self._prev_fish = fish_x
            self._prev_fresh_t = now
        else:
            dt_f = now - self._prev_fresh_t
            is_brief_dup = (
                det.bar_detected
                and det.bar_center is not None
                and det.fish_detected
                and det.fish_x is not None
                and bar_c == self._prev_bar
                and fish_x == self._prev_fish
                and dt_f < 0.030
            )
            if not is_brief_dup and 0.004 <= dt_f <= 0.25:
                if self._prev_bar is not None and det.bar_detected and det.bar_center is not None:
                    inst_bv = max(-4.5, min(4.5, (bar_c - self._prev_bar) / dt_f))
                    # Instant post-bounce velocity snap: if a bouncy boss or wall flips
                    # bar velocity sharply opposite to _bar_vel, jump alpha -> 0.78 so
                    # braking reacts in 1 frame (~10ms) instead of 60ms EMA lag!
                    is_sharp_bounce = (inst_bv * self._bar_vel) < -0.18
                    alpha_b = 0.78 if is_sharp_bounce else min(0.55, dt_f / (dt_f + 0.032))
                    prev_bv = self._bar_vel
                    self._bar_vel = (1.0 - alpha_b) * self._bar_vel + alpha_b * inst_bv

                    # Online acceleration & Inverted-Control proof (strictly mid-track,
                    # steady hold >=0.12s, zero wall interference!)
                    bar_l_c = det.bar_left if det.bar_left is not None else (bar_c - bar_w * 0.5)
                    bar_r_c = det.bar_right if det.bar_right is not None else (bar_c + bar_w * 0.5)
                    away_from_walls = (bar_l_c > 0.035) and (bar_r_c < 0.965)
                    steady_hold_dt = now - self._last_flip_t
                    if away_from_walls and steady_hold_dt >= 0.09 and not is_sharp_bounce:
                        inst_acc = (self._bar_vel - prev_bv) / dt_f
                        expected_sign = (
                            (-1.0 if self._controls_inverted else 1.0)
                            if self._holding
                            else (1.0 if self._controls_inverted else -1.0)
                        )
                        signed_acc = inst_acc * expected_sign
                        signed_vel = self._bar_vel * expected_sign
                        # Learn real bar acceleration magnitude for slippery/heavy auto-damping
                        if signed_acc >= 0.70 and abs(inst_acc) <= 8.0:
                            self._est_bar_accel = 0.90 * self._est_bar_accel + 0.10 * min(5.5, max(1.2, signed_acc))

                        # Strict physics-proven Inverted Control detector:
                        # Only accumulates when steady >=0.14s away from walls AND bar is BOTH
                        # moving AND accelerating further in the OPPOSITE direction!
                        if now >= self._inv_cooldown_until and steady_hold_dt >= 0.14:
                            if signed_vel <= -0.28 and signed_acc <= -0.60:
                                self._inv_score += dt_f
                            elif signed_acc >= 0.40 or signed_vel >= 0.25:
                                self._inv_score = max(0.0, self._inv_score - 2.5 * dt_f)
                                if self._inv_score == 0.0:
                                    self._reclicks_during_inv = 0
                            # Flip ONLY after sustained wrong-way acceleration surviving a
                            # watchdog re-click (0.32s) OR unambiguous 0.48s mid-track flight!
                            if (self._inv_score >= 0.32 and self._reclicks_during_inv >= 1) or self._inv_score >= 0.48:
                                self._controls_inverted = not self._controls_inverted
                                self._inv_score = 0.0
                                self._reclicks_during_inv = 0
                                self._inv_cooldown_until = now + 0.80
                                self._holding = not self._holding
                                self._last_flip_t = now
                    elif not away_from_walls and now >= self._inv_cooldown_until and steady_hold_dt >= 0.22:
                        # Opposite-wall pin proof: if pinned on the WRONG wall even AFTER
                        # watchdog already sent a hardware re-click!
                        want_right_cur = self._apply_inversion(self._holding)
                        pinned_wrong_wall = (
                            (want_right_cur and bar_l_c <= 0.025)
                            or ((not want_right_cur) and bar_r_c >= 0.975)
                        )
                        if pinned_wrong_wall and self._reclicks_during_inv >= 1 and abs(self._bar_vel) < 0.05:
                            self._inv_score += dt_f
                            if self._inv_score >= 0.30:
                                self._controls_inverted = not self._controls_inverted
                                self._inv_score = 0.0
                                self._reclicks_during_inv = 0
                                self._inv_cooldown_until = now + 0.80
                                self._holding = not self._holding
                                self._last_flip_t = now
                        else:
                            self._inv_score = max(0.0, self._inv_score - 1.5 * dt_f)

                    self._prev_bar_vel = self._bar_vel

                alpha_f = min(0.45, dt_f / (dt_f + 0.045))
                if self._prev_fish is not None and det.fish_detected and det.fish_x is not None:
                    inst_fv = max(-4.0, min(4.0, (fish_x - self._prev_fish) / dt_f))
                    self._fish_vel = (1.0 - alpha_f) * self._fish_vel + alpha_f * inst_fv
                if det.bar_detected and det.bar_center is not None:
                    self._prev_bar = bar_c
                if det.fish_detected and det.fish_x is not None:
                    self._prev_fish = fish_x
                self._prev_fresh_t = now
            elif dt_f > 0.25:
                self._bar_vel = 0.0
                self._fish_vel = 0.0
                if det.bar_detected and det.bar_center is not None:
                    self._prev_bar = bar_c
                if det.fish_detected and det.fish_x is not None:
                    self._prev_fish = fish_x
                self._prev_fresh_t = now

        error = fish_x - bar_c

        # ------------------------------------------------------------------
        # Optional Anti-Perfect Catch: geometry-aware, retry-capable gentle
        # slip so EVERY catch cleanly breaks Perfect Catch by stepping just
        # slightly outside the bar (~0.09s), then immediately resuming PD.
        # ------------------------------------------------------------------
        if self.config.avoid_perfect_catch and not self._perfect_broken:
            bar_l = det.bar_left if det.bar_left is not None else (bar_c - bar_w * 0.5)
            bar_r = det.bar_right if det.bar_right is not None else (bar_c + bar_w * 0.5)
            clear_margin = 0.018
            outside_confirm_sec = 0.09
            is_outside = (fish_x < bar_l - clear_margin) or (fish_x > bar_r + clear_margin)

            if is_outside:
                if self._outside_since_t is None:
                    self._outside_since_t = now
                elif (now - self._outside_since_t) >= outside_confirm_sec:
                    self._perfect_broken = True
                    self._break_start_t = None
                    self._break_dir_right = None
            else:
                self._outside_since_t = None

            if not self._perfect_broken and (now - self._reel_start_t) >= 0.08:
                # Check which sides can physically place the bar outside fish_x on [0, 1]
                can_clear_right = fish_x <= (1.0 - bar_w - clear_margin)
                can_clear_left = fish_x >= (bar_w + clear_margin)

                if now >= self._break_cooldown_until:
                    if self._break_start_t is not None:
                        # If fish moved and made the current direction infeasible, pivot immediately
                        if self._break_dir_right and not can_clear_right:
                            if can_clear_left:
                                self._break_dir_right = False
                                self._break_start_t = now
                            else:
                                self._break_start_t = None
                                self._break_dir_right = None
                        elif (not self._break_dir_right) and not can_clear_left:
                            if can_clear_right:
                                self._break_dir_right = True
                                self._break_start_t = now
                            else:
                                self._break_start_t = None
                                self._break_dir_right = None
                    elif can_clear_right or can_clear_left:
                        # Start slip toward whichever feasible side requires the shortest travel
                        if can_clear_right and can_clear_left:
                            dist_right = max(0.0, (fish_x + clear_margin + bar_w * 0.5) - bar_c)
                            dist_left = max(0.0, bar_c - (fish_x - clear_margin - bar_w * 0.5))
                            self._break_dir_right = dist_right <= dist_left
                        else:
                            self._break_dir_right = can_clear_right
                        self._break_start_t = now

                    if self._break_start_t is not None:
                        if (now - self._break_start_t) < 0.85:
                            push_right = bool(self._break_dir_right)
                            # Aim PD gently just past the bar edge ("keluar sedikit aja")
                            # so the bar pre-brakes instead of flying far across the track.
                            # Keep target unclamped so near-wall slips don't stop 1px short!
                            overshoot_pad = 0.018
                            if push_right:
                                slip_target = fish_x + bar_w * 0.5 + clear_margin + overshoot_pad
                            else:
                                slip_target = fish_x - bar_w * 0.5 - clear_margin - overshoot_pad
                            slip_err = slip_target - bar_c
                            slip_sig = (
                                max(2.8, self.config.kp) * slip_err
                                - max(0.36, self.config.kd) * self._bar_vel
                            )
                            if slip_sig > 0.005:
                                self._holding = self._apply_inversion(True)
                            elif slip_sig < -0.005:
                                self._holding = self._apply_inversion(False)

                            return ControlOutput(
                                hold_mouse=self._holding,
                                error=error,
                                bar_vel=self._bar_vel,
                                fish_vel=self._fish_vel,
                                signal=slip_sig,
                                breaking_perfect=True,
                                blind_tracking=blind_tracking,
                                controls_inverted=self._controls_inverted,
                                want_move_right=slip_sig > 0.0,
                            )
                        else:
                            # Safety cap hit without confirming outside: recover progress briefly
                            # via normal PD, then automatically retry (never falsely give up!)
                            self._break_start_t = None
                            self._break_dir_right = None
                            self._break_cooldown_until = now + 0.30

        # ------------------------------------------------------------------
        # Optional Halibut Harpoon Auto-CRIT (!):
        # 1. Remember (!) position for 0.72s AFTER the badge disappears so the
        #    bar stays underneath until falling harpoon arrows finish landing.
        # 2. Continuous 3-zone joint geometry maximizes SIMULTANEOUS coverage
        #    of BOTH fish (|) AND (!) inside the bar with rock-steady parking
        #    (eliminates bouncing / "mental-mentul" on wide Halibut bars!).
        # ------------------------------------------------------------------
        crit_hold_after_sec = 0.72
        raw_target_x = fish_x
        chasing_crit = False
        joint_parked = False

        if self.config.halibut_auto_crit:
            if det.excl_x is not None:
                if (
                    self._active_excl_x is not None
                    and abs(det.excl_x - self._active_excl_x) < 0.08
                ):
                    # Same confirmed (!) badge -> lightly smooth position & refresh timer
                    self._active_excl_x = 0.65 * det.excl_x + 0.35 * self._active_excl_x
                    self._excl_last_seen_t = now
                    self._pending_excl_x = None
                    self._pending_excl_hits = 0
                else:
                    # New (!) candidate -> require 2 consecutive matching frames to confirm
                    if (
                        self._pending_excl_x is not None
                        and abs(det.excl_x - self._pending_excl_x) < 0.05
                    ):
                        self._pending_excl_hits += 1
                    else:
                        self._pending_excl_x = det.excl_x
                        self._pending_excl_hits = 1

                    if self._pending_excl_hits >= 2:
                        self._active_excl_x = det.excl_x
                        self._excl_last_seen_t = now
                        self._crit_chase_start_t = None
                        self._pending_excl_x = None
                        self._pending_excl_hits = 0
            else:
                self._pending_excl_x = None
                self._pending_excl_hits = 0
                if (
                    self._active_excl_x is not None
                    and self._excl_last_seen_t is not None
                    and (now - self._excl_last_seen_t) > crit_hold_after_sec
                ):
                    # Falling arrows have finished -> clear memory and return smoothly to fish
                    self._active_excl_x = None
                    self._excl_last_seen_t = None
                    self._crit_chase_start_t = None

            if self._active_excl_x is not None:
                excl_x = self._active_excl_x
                dist = abs(excl_x - fish_x)
                half_b = bar_w * 0.5
                m_both = min(0.026, bar_w * 0.10)
                lo_j = max(half_b, max(fish_x, excl_x) - (half_b - m_both))
                hi_j = min(1.0 - half_b, min(fish_x, excl_x) + (half_b - m_both))

                if lo_j <= hi_j:
                    # Zone 1: BOTH fish (|) AND (!) fit comfortably with safety margin!
                    # Park calmly near current bar_c inside [lo_j, hi_j] (gently biased
                    # toward the balanced midpoint) so the bar glides in and STAYS STILL
                    # covering both simultaneously instead of oscillating left-right!
                    mid_j = 0.5 * (lo_j + hi_j)
                    clamped_c = max(lo_j, min(hi_j, bar_c))
                    raw_target_x = 0.72 * clamped_c + 0.28 * mid_j
                    joint_parked = (lo_j - 0.008) <= bar_c <= (hi_j + 0.008)
                    chasing_crit = True
                    self._crit_chase_start_t = None
                elif dist <= bar_w * 0.92:
                    # Zone 2: Tight simultaneous fit (dist <= 92% of bar_w -> >=4% margin
                    # on both ends!): center squarely on the midpoint so BOTH (|) and (!)
                    # stay safely inside the bar at the same time for max progress + CRIT!
                    joint_c = 0.5 * (fish_x + excl_x)
                    raw_target_x = max(half_b, min(1.0 - half_b, joint_c))
                    chasing_crit = True
                    self._crit_chase_start_t = None
                else:
                    # Zone 3: Far (!): keep (!) safely inside the bar edge (~14% of bar_w
                    # margin) so the falling arrow ALWAYS lands a CRIT while stretching
                    # the bar as close as physically possible toward fish (|)!
                    if self._crit_chase_start_t is None:
                        self._crit_chase_start_t = now
                    if (now - self._crit_chase_start_t) <= 1.15:
                        toward_fish = 1.0 if fish_x > excl_x else -1.0
                        edge_off = max(0.02, half_b - min(0.038, bar_w * 0.14))
                        far_c = excl_x + toward_fish * edge_off
                        raw_target_x = max(half_b, min(1.0 - half_b, far_c))
                        chasing_crit = True
        else:
            self._active_excl_x = None
            self._excl_last_seen_t = None
            self._crit_chase_start_t = None

        # Instant sprint toward new (!) targets (zero start delay so arrows never miss!),
        # with light smoothing only for small jitter and brief 0.18s handoff back to fish.
        if chasing_crit:
            self._crit_handoff_until = now + 0.18
        if self._smooth_target_x is None:
            target_x = raw_target_x
        elif chasing_crit and abs(raw_target_x - self._smooth_target_x) < 0.08:
            target_x = 0.55 * raw_target_x + 0.45 * self._smooth_target_x
        elif (not chasing_crit) and now < self._crit_handoff_until and abs(raw_target_x - self._smooth_target_x) > 0.025:
            target_x = 0.45 * raw_target_x + 0.55 * self._smooth_target_x
        else:
            target_x = raw_target_x
        self._smooth_target_x = target_x

        error = target_x - bar_c
        # [Dexterity] latency compensation for slow PCs: the click lands L seconds after
        # the frame was taken, so aim where fish and bar will be by then. latency_extra is
        # only the delay ABOVE a fast PC's (set by the engine), so fast PCs are unchanged.
        L = float(getattr(self, "latency_extra", 0.0) or 0.0)
        if L > 0.0:
            bar_pred = min(1.0, max(0.0, bar_c + self._bar_vel * L))
            tgt_pred = target_x if chasing_crit else min(1.0, max(0.0, target_x + self._fish_vel * L))
            error = tgt_pred - bar_pred

        # Wall / ankle snap: ONLY snap to extreme wall when we have a fresh fish
        # reading (<0.12s old) so a momentarily occluded fish at the edge NEVER
        # keeps the bar pinned endlessly against the left or right wall!
        fish_is_fresh = (
            det.fish_detected
            or (self._last_fresh_fish_t is not None and (now - self._last_fresh_fish_t) < 0.12)
        )
        edge_margin = max(0.025, min(0.135, bar_w * self.config.edge_snap_ratio))
        if fish_is_fresh and target_x <= edge_margin:
            want_r = False
            new_hold = self._apply_inversion(want_r)
            if new_hold != self._holding:
                self._holding = new_hold
                self._last_flip_t = now
            return ControlOutput(
                self._holding,
                error,
                self._bar_vel,
                self._fish_vel,
                -1.0,
                chasing_crit=chasing_crit,
                blind_tracking=blind_tracking,
                controls_inverted=self._controls_inverted,
                want_move_right=want_r,
            )
        if fish_is_fresh and target_x >= (1.0 - edge_margin):
            want_r = True
            new_hold = self._apply_inversion(want_r)
            if new_hold != self._holding:
                self._holding = new_hold
                self._last_flip_t = now
            return ControlOutput(
                self._holding,
                error,
                self._bar_vel,
                self._fish_vel,
                1.0,
                chasing_crit=chasing_crit,
                blind_tracking=blind_tracking,
                controls_inverted=self._controls_inverted,
                want_move_right=want_r,
            )

        # Soft deadzone on fish_vel suppresses 1-2px detector flicker when fish is steady;
        # tighten deadzone & raise feedforward when bar shrinks super narrow (<9%) so
        # steady-state tracking lag stays strictly inside the tiny bar half-width!
        narrow_frac = max(0.0, min(1.0, (0.09 - bar_w) / 0.065)) if bar_w < 0.09 else 0.0
        fv_dz = 0.08 - 0.055 * narrow_frac
        fv = self._fish_vel
        fv_clean = 0.0 if abs(fv) < fv_dz else math.copysign(abs(fv) - fv_dz, fv)
        fw_eff = min(0.95, self.config.fish_vel_weight + 0.28 * narrow_frac)
        target_vel = 0.0 if chasing_crit else (fw_eff * fv_clean)

        # Passive bounded gain scheduling:
        # 1) Narrow/shrunk bar (<9%): stronger centering + damping so tiny bar tracks tightly.
        # 2) Wide bar (>18%, e.g. Halibut ~30-35%) & Auto-CRIT: calibrated time-optimal
        #    stopping curve (quadratic v|v|/(2a) + matched linear lead) so the bar sprints
        #    fast to (!) and parks dead-steady with ZERO bouncing ("mental-mentul")!
        # 3) Slippery/fast bar (>3.0 accel): stronger velocity damping; heavy/slow: earlier brake.
        narrow_kp_boost = 1.0 + 0.65 * narrow_frac
        narrow_kd_boost = 1.0 + 0.35 * narrow_frac
        wide_frac = max(0.0, min(1.0, (bar_w - 0.18) / 0.16)) if bar_w > 0.18 else 0.0
        crit_or_wide = max(wide_frac, 0.85 if (chasing_crit or now < self._crit_handoff_until) else 0.0)
        accel_scale = max(0.85, min(1.45, math.sqrt(self._est_bar_accel / 2.40)))

        # Keep linear kd well-balanced with quadratic brake_k so long sprints arrive
        # fast (never short-stopping early!) while near-target parking is rock-steady.
        near_target = abs(error) < max(0.06, bar_w * 0.28)
        wide_kd_boost = 1.0 + ((0.30 if near_target else 0.08) * crit_or_wide)
        kd_eff = self.config.kd * min(1.65, narrow_kd_boost * wide_kd_boost * accel_scale)

        if blind_tracking:
            kp_eff = self.config.kp * 0.75
        elif joint_parked:
            # Already covering BOTH (|) and (!) with margin -> prioritize velocity=0 parking!
            kp_eff = self.config.kp * 0.75
        elif crit_or_wide > 0.0 and near_target:
            kp_eff = self.config.kp * (1.0 - 0.12 * crit_or_wide)
        else:
            kp_eff = self.config.kp * narrow_kp_boost

        # Calibrated quadratic stopping distance: arrives fast & brakes right on target!
        a_phys = max(1.5, min(4.2, self._est_bar_accel))
        stop_frac = 0.48 + 0.18 * crit_or_wide
        brake_k = max(0.08, min(0.18, (stop_frac / (2.0 * a_phys)) * narrow_kd_boost))

        # Relative quadratic stopping brake reduces overshoot on fast fish jumps & bouncy bars
        rel_v = self._bar_vel - target_vel
        brake_pos = brake_k * rel_v * abs(rel_v)
        signal = kp_eff * (error - brake_pos) + kd_eff * (target_vel - self._bar_vel)

        # Tight clean deadband + Roblox-safe minimum pulse width (20ms for tiny shrunk bars,
        # 26ms normal — calmly wider deadband when parked inside a wide/CRIT overlap zone).
        if joint_parked and abs(self._bar_vel) < 0.20:
            db = max(0.014, min(0.022, self.config.deadband * 2.0))
        elif crit_or_wide >= 0.45 and abs(error) < bar_w * 0.22 and abs(self._bar_vel) < 0.18:
            db = max(0.010, min(0.016, self.config.deadband * 1.4))
        else:
            db = min(self.config.deadband, 0.004)
        cur_want_right = self._apply_inversion(self._holding)
        want_right = cur_want_right
        if signal > db:
            want_right = True
        elif signal < -db:
            want_right = False

        desired_hold = self._apply_inversion(want_right)
        min_dwell = 0.020 if bar_w < 0.08 else 0.026
        if desired_hold != self._holding:
            urgent_err = 0.075 if crit_or_wide >= 0.45 else 0.05
            if abs(error) > urgent_err or (now - self._last_flip_t) >= min_dwell:
                self._holding = desired_hold
                self._last_flip_t = now

        return ControlOutput(
            hold_mouse=self._holding,
            error=error,
            bar_vel=self._bar_vel,
            fish_vel=self._fish_vel,
            signal=signal,
            chasing_crit=chasing_crit,
            blind_tracking=blind_tracking,
            controls_inverted=self._controls_inverted,
            want_move_right=self._apply_inversion(self._holding),
        )
