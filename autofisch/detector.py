"""Computer-vision detectors for Roblox Fisch minigame (NumPy-only, zero OpenCV)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
import time
from typing import Optional, Tuple

import numpy as np


@dataclass
class DetectionResult:
    active: bool = False
    fish_detected: bool = False
    bar_detected: bool = False
    fish_x: Optional[float] = None        # Normalized 0.0..1.0 across ROI width
    bar_left: Optional[float] = None      # Normalized 0.0..1.0
    bar_right: Optional[float] = None     # Normalized 0.0..1.0
    bar_center: Optional[float] = None    # Normalized 0.0..1.0
    bar_width: Optional[float] = None     # Normalized 0.0..1.0
    fish_confidence: float = 0.0          # 0.0..1.0
    excl_x: Optional[float] = None        # Optional Halibut (!) badge X (0.0..1.0)
    # Optional Metronome / Clock-Dial mechanic fields (e.g. Lullaby rod & its Compositions)
    metronome_active: bool = False
    metronome_angle: Optional[float] = None      # Needle angle in degrees (0=left 9h, 90=top 12h, 180=right 3h)
    metronome_in_zone: bool = False              # True when needle (with lead) is inside a target box
    metronome_zone_id: Optional[int] = None      # Quantized zone identifier (for 1-click-per-pass latch)
    metronome_box_count: int = 0                 # Number of target boxes currently detected on arch


class BarDetector(ABC):
    """Base interface so future skinned-bar detectors can plug in cleanly."""

    needs_above_strip: bool = False
    above_strip_height_ratio: float = 1.08
    above_strip_width_ratio: float = 0.0
    _in_reel: bool = False

    def set_reeling(self, active: bool) -> None:
        """Inform detector whether the state machine is actively in REELING.

        While WAITING (idle), detectors keep strict width/color thresholds for 0% FP.
        During REELING, detectors relax minimum bar width (~2.5%) so extreme shrink
        debuffs from boss/event fish never cause a loss of focus.
        """
        self._in_reel = bool(active)

    @staticmethod
    def detect_anomaly_bar(
        frame_rgb: np.ndarray,
        last_center: Optional[float] = None,
        last_width: Optional[float] = None,
    ) -> Optional[Tuple[float, float]]:
        """Fallback bar detector ONLY for active REELING when a freeze/ice/tint debuff
        shifts the bar color outside the rod's normal palette.

        Detects a solid, vertically uniform colored/bright/icy/dimmed rectangle inside
        a dark minigame track (strictly verifying dark track flanks so post-catch empty
        water/UI never falsely holds REELING).
        """
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return None

        y1, y2 = int(h * 0.22), int(h * 0.86)
        band = frame_rgb[y1:y2]
        r = band[:, :, 0].astype(np.float32)
        g = band[:, :, 1].astype(np.float32)
        b = band[:, :, 2].astype(np.float32)
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        cmax = np.maximum(np.maximum(r, g), b)
        cmin = np.minimum(np.minimum(r, g), b)
        sat = cmax - cmin

        col_lum = lum.mean(axis=0)
        dark_cols = col_lum <= 48.0
        # Genuine Fisch track has dark interior columns around the bar (unless bar ~95% wide)
        if float(dark_cols.mean()) < 0.08:
            return None
        dark_lum = float(np.median(col_lum[dark_cols]))

        # Frozen (icy blue/cyan), stunned (purple/red/gold), or dimmed gray bar pixels
        # stand cleanly above the dark track background in luminance OR saturation.
        lit_px = (lum >= max(58.0, dark_lum + 32.0)) | ((lum >= 45.0) & (sat >= 42.0))
        col_fill = lit_px.mean(axis=0)
        bar_cols = col_fill >= 0.56
        bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(8, int(w * 0.032))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
        if not runs:
            return None

        min_w = max(12, int(w * 0.025))
        max_w = int(w * 0.94)
        best_run: Optional[Tuple[int, int]] = None
        best_score = -1.0
        for rs, re in runs:
            rw = re - rs + 1
            if rw < min_w or rw > max_w:
                continue
            # Must be a solid horizontal rectangle, NOT thin text or floating particles
            p70_fill = float(np.percentile(col_fill[rs : re + 1], 70))
            if p70_fill < 0.72:
                continue
            # Verify genuine contrast against dark track interior
            run_lum = float(col_lum[rs : re + 1].mean())
            run_sat = float(sat[:, rs : re + 1].mean())
            if (run_lum - dark_lum) < 34.0 and run_sat < 38.0:
                continue
            # Reject noisy water splashes / glowing character effects: real UI bar has
            # smooth interior luminance AND a crisp horizontal top/bottom boundary inside ROI!
            hb_a = lum.shape[0]
            mid_y1 = max(0, hb_a // 4)
            mid_y2 = max(mid_y1 + 2, (3 * hb_a) // 4)
            if float(lum[mid_y1:mid_y2, rs : re + 1].std(axis=0).mean()) > 16.0:
                continue
            top_edge_h = max(2, int(h * 0.18))
            bot_edge_y = min(h - 2, int(h * 0.82))
            t_sl = frame_rgb[:top_edge_h, rs : re + 1].astype(np.float32)
            b_sl = frame_rgb[bot_edge_y:, rs : re + 1].astype(np.float32)
            top_edge_lum = float((0.299 * t_sl[:, :, 0] + 0.587 * t_sl[:, :, 1] + 0.114 * t_sl[:, :, 2]).mean())
            bot_edge_lum = float((0.299 * b_sl[:, :, 0] + 0.587 * b_sl[:, :, 1] + 0.114 * b_sl[:, :, 2]).mean())
            if (run_lum - min(top_edge_lum, bot_edge_lum)) < 24.0:
                continue
            # Require at least one immediate flanking margin to be dark track (rejects bright menus/water)
            fl = max(4, int(w * 0.04))
            l_dark = float(dark_cols[max(0, rs - fl) : rs].mean()) if rs >= 4 else 0.0
            r_dark = float(dark_cols[re + 1 : min(w, re + 1 + fl)].mean()) if (w - 1 - re) >= 4 else 0.0
            if max(l_dark, r_dark) < 0.50:
                continue

            rc = 0.5 * (rs + re) / max(1.0, float(w - 1))
            rw_n = rw / max(1.0, float(w - 1))
            # Strongly prefer candidates near the last known bar center/width
            prox = 1.0
            if last_center is not None:
                prox = max(0.25, 1.4 - abs(rc - last_center) * 2.2)
            w_bonus = 1.0
            if last_width is not None and last_width > 0.02:
                w_bonus = max(0.4, 1.2 - abs(rw_n - last_width) * 1.5)
            sc = p70_fill * prox * w_bonus * (0.5 + min(1.0, rw_n * 3.0))
            if sc > best_score:
                best_score = sc
                best_run = (rs, re)

        if best_run is None:
            return None
        bl = best_run[0] / max(1.0, float(w - 1))
        br = best_run[1] / max(1.0, float(w - 1))
        return (bl, br)

    @staticmethod
    def detect_anomaly_fish(
        frame_rgb: np.ndarray,
        last_fish_x: Optional[float] = None,
    ) -> Optional[float]:
        """Lightweight universal vertical fish-pill rescue during active REELING anomalies."""
        ok, fx, _ = UniversalSkinBarDetector._detect_narrow_slate_fish(frame_rgb)
        if ok and fx is not None:
            return fx
        # Also check tall crisp vertical bright-white or jet-black fish pill (spanning top & bottom!)
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return None
        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)
        top_h = max(3, int(h * 0.20))
        bot_h = max(3, int(h * 0.20))
        # Coral-pink / bright-white / dark-slate vertical pill protruding across top+bottom track rims
        cmax = np.maximum(np.maximum(r, g), b)
        cmin = np.minimum(np.minimum(r, g), b)
        sat = cmax - cmin
        white_p = (r >= 242) & (g >= 242) & (b >= 242) & (sat <= 12)
        coral_p = (r >= 205) & (g >= 100) & (g <= 200) & ((r - g) >= 34) & ((r - b) >= 40)
        slate_p = (r >= 40) & (r <= 112) & (g >= 46) & (g <= 118) & (b >= 62) & (b <= 138) & ((b - r) >= 8)
        for mask in (coral_p, white_p, slate_p):
            col_top = mask[:top_h].mean(axis=0)
            col_mid = mask[top_h : h - bot_h].mean(axis=0)
            col_bot = mask[h - bot_h :].mean(axis=0)
            score = np.where((col_top >= 0.45) & (col_mid >= 0.55) & (col_bot >= 0.45), col_mid + 0.5 * (col_top + col_bot), 0.0)
            if last_fish_x is not None:
                xs_n = np.linspace(0.0, 1.0, w, dtype=np.float32)
                score = score * np.where(np.abs(xs_n - last_fish_x) <= 0.35, 1.25, 0.75)
            # Reject wide bright blobs (> 3% of ROI width) — real fish pill is narrow!
            runs = NormalWhiteBarDetector._find_contiguous_runs(score > 0.0)
            narrow = [run for run in runs if 1 <= (run[1] - run[0] + 1) <= max(10, int(w * 0.03))]
            if narrow:
                best = max(narrow, key=lambda run: float(score[run[0] : run[1] + 1].max()))
                return 0.5 * (best[0] + best[1]) / max(1.0, float(w - 1))
        return None

    @abstractmethod
    def reset(self) -> None:
        """Reset per-catch adaptive state (called between catches)."""

    @abstractmethod
    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        """Analyze cropped ROI frame (H, W, 3) uint8 RGB (+ optional strip above track)."""


class NormalWhiteBarDetector(BarDetector):
    """Adaptive detector for standard white Fisch bar of ANY length/rod.

    - Fish line: vertical slate-blue pill (~RGB 67, 72, 91), robust to diagonal slashes.
    - White bar: dynamic left/right edge measurement, robust to internal arrows (<- ->)
      and partial occlusion by the fish line.
    """

    def __init__(self) -> None:
        self._width_samples: deque[float] = deque(maxlen=9)
        self._known_bar_width: Optional[float] = None
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._last_bar_band: Optional[Tuple[int, int]] = None
        self._fish_miss_frames: int = 0
        self._pending_fish_jump: Optional[float] = None
        self._wide_spike_streak: int = 0
        self._shrink_streak: int = 0

    def reset(self) -> None:
        self._width_samples.clear()
        self._known_bar_width = None
        self._last_fish_x = None
        self._last_bar_center = None
        self._last_bar_band = None
        self._fish_miss_frames = 0
        self._pending_fish_jump = None
        self._wide_spike_streak = 0
        self._shrink_streak = 0

    @staticmethod
    def _find_contiguous_runs(mask_1d: np.ndarray) -> list[Tuple[int, int]]:
        """Return list of (start, end_inclusive) for True runs in a 1D bool array."""
        if not mask_1d.any():
            return []
        padded = np.concatenate(([False], mask_1d, [False]))
        diff = np.diff(padded.astype(np.int8))
        starts = np.where(diff == 1)[0]
        ends = np.where(diff == -1)[0] - 1
        return list(zip(starts.tolist(), ends.tolist()))

    @staticmethod
    def _bridge_small_gaps(mask_1d: np.ndarray, max_gap: int) -> np.ndarray:
        """Fill False gaps of length <= max_gap between True segments."""
        out = mask_1d.copy()
        runs = NormalWhiteBarDetector._find_contiguous_runs(out)
        for i in range(len(runs) - 1):
            gap_start = runs[i][1] + 1
            gap_end = runs[i + 1][0] - 1
            if gap_end >= gap_start and (gap_end - gap_start + 1) <= max_gap:
                out[gap_start : gap_end + 1] = True
        return out

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 10 or w < 40:
            return DetectionResult()

        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)

        # ------------------------------------------------------------------
        # 0. Track sanity check + exact vertical/horizontal track interior:
        #    Locate the real jet-black + pure-white track interior [tx_l..tx_r]
        #    and [track_y1..track_y2] FIRST so slate-blue ocean water outside
        #    or above the track (RGB ~[93,100,119], 100% identical to fish pill!)
        #    can NEVER hijack fish_x to the far-left edge ("mentok kiri")!
        # ------------------------------------------------------------------
        my1, my2 = int(h * 0.14), int(h * 0.94)
        mr, mg, mb = r[my1:my2], g[my1:my2], b[my1:my2]
        mcmax = np.maximum(np.maximum(mr, mg), mb)
        mcmin = np.minimum(np.minimum(mr, mg), mb)
        pure_black_mid = (mr <= 32) & (mg <= 32) & (mb <= 40)
        pure_white_mid = (mr >= 210) & (mg >= 210) & (mb >= 210) & ((mcmax - mcmin) <= 34)
        dim_bar_mid = (
            (mr >= 36) & (mg >= 34) & (mb >= 26)
            & (mcmax <= 212)
            & ((mcmax - mcmin) <= 52)
        )
        # Find genuine horizontal track rows (jet-black + white, or + dimmed during REELING)
        row_track_lit = (pure_black_mid | pure_white_mid).mean(axis=1)
        row_track_any = (pure_black_mid | pure_white_mid | dim_bar_mid).mean(axis=1)
        row_black = pure_black_mid.mean(axis=1)
        min_track_rows = max(8, min(16, int((my2 - my1) * 0.22)))
        if self._in_reel:
            t_row_mask = (row_track_any >= 0.45) & (row_black >= 0.04)
            has_black = float(np.percentile(row_black, 75)) >= 0.04
        else:
            t_row_mask = (row_track_lit >= 0.48) & (row_black >= 0.08)
            has_black = float(np.percentile(row_black, 75)) >= 0.08
        t_row_runs = self._find_contiguous_runs(t_row_mask)
        good_row_runs = [run for run in t_row_runs if (run[1] - run[0] + 1) >= min_track_rows]
        if (not has_black) or (not good_row_runs):
            self._fish_miss_frames += 1
            self._pending_fish_jump = None
            return DetectionResult()

        best_ty = max(good_row_runs, key=lambda run: run[1] - run[0])
        track_y1 = my1 + best_ty[0]
        track_y2 = my1 + best_ty[1]  # inclusive

        # Exact horizontal bounds [tx_l..tx_r] strictly from pure-black + pure-white
        # columns inside track_y1..track_y2 (NEVER includes slate-blue water outside!)
        tb_band = (
            (r[track_y1 : track_y2 + 1] <= 32)
            & (g[track_y1 : track_y2 + 1] <= 32)
            & (b[track_y1 : track_y2 + 1] <= 40)
        ) | (
            (r[track_y1 : track_y2 + 1] >= 210)
            & (g[track_y1 : track_y2 + 1] >= 210)
            & (b[track_y1 : track_y2 + 1] >= 210)
            & (
                (
                    np.maximum(
                        np.maximum(r[track_y1 : track_y2 + 1], g[track_y1 : track_y2 + 1]),
                        b[track_y1 : track_y2 + 1],
                    )
                    - np.minimum(
                        np.minimum(r[track_y1 : track_y2 + 1], g[track_y1 : track_y2 + 1]),
                        b[track_y1 : track_y2 + 1],
                    )
                )
                <= 34
            )
        )
        strict_tb_cols = tb_band.mean(axis=0) >= 0.40
        tb_xs = np.where(strict_tb_cols)[0]
        if len(tb_xs) >= max(24, int(w * 0.25)):
            tx_l = int(tb_xs[0])
            tx_r = int(tb_xs[-1])
        else:
            tx_l = max(2, int(w * 0.015))
            tx_r = min(w - 3, w - 1 - int(w * 0.015))

        # ------------------------------------------------------------------
        # 1. Detect fish vertical indicator line (slate-blue ~ RGB 67, 72, 91)
        #    STRICTLY inside [tx_l..tx_r] and [track_y1-4..track_y2+4], AND
        #    strictly a NARROW vertical pill (<= 2.8% W) — 100% immune to
        #    slate-blue ocean water / stone floors outside or above the track!
        # ------------------------------------------------------------------
        fish_mask = (
            (r >= 40) & (r <= 108)
            & (g >= 46) & (g <= 116)
            & (b >= 62) & (b <= 136)
            & ((b - r) >= 8)
            & ((b - g) >= 2)
            & ((g - r) >= -2)
        )
        # Sample strictly INSIDE [track_y1..track_y2] (zero ocean water above/below track!)
        fy1 = track_y1
        fy2 = track_y2 + 1
        f_band_h = max(1, fy2 - fy1)
        fish_col_counts = fish_mask[fy1:fy2].sum(axis=0).astype(np.float32)

        # Mask strictly INSIDE the horizontal track interior [tx_l..tx_r]
        if tx_l > 0:
            fish_col_counts[:tx_l] = 0.0
        if tx_r + 1 < w:
            fish_col_counts[tx_r + 1 :] = 0.0

        # Reject wide slate-blue patches (> 2.8% of ROI width) — real fish pill is narrow (~4-10px)!
        min_fish_height = max(4.0, f_band_h * 0.36)
        max_pill_w = max(14, int(w * 0.028))
        wide_mask = fish_col_counts >= max(4.0, f_band_h * 0.45)
        for rs, re in self._find_contiguous_runs(wide_mask):
            if (re - rs + 1) > max_pill_w:
                fish_col_counts[rs : re + 1] = 0.0

        # Narrow 3-px smoothing to reinforce the ~4-8px wide vertical pill
        if w >= 5:
            smoothed = (
                0.25 * np.roll(fish_col_counts, 1)
                + 0.50 * fish_col_counts
                + 0.25 * np.roll(fish_col_counts, -1)
            )
            smoothed[0] = 0.0
            smoothed[-1] = 0.0
        else:
            smoothed = fish_col_counts

        peak_x = int(np.argmax(smoothed))
        peak_val = float(smoothed[peak_x])

        fish_detected = peak_val >= min_fish_height
        fish_x: Optional[float] = None
        fish_conf = min(1.0, peak_val / max(1.0, f_band_h * 0.72))

        if fish_detected:
            win_l = max(0, peak_x - 4)
            win_r = min(w, peak_x + 5)
            weights = fish_col_counts[win_l:win_r]
            w_sum = float(weights.sum())
            if w_sum > 0:
                xs = np.arange(win_l, win_r, dtype=np.float32)
                fish_px = float((xs * weights).sum() / w_sum)
            else:
                fish_px = float(peak_x)
            cand_fish_x = fish_px / max(1.0, float(w - 1))
            # Glitch guard: if fish suddenly teleports >28% in 1 frame with weak confidence
            # (e.g. from a slash effect), wait 1 confirmation frame before jumping.
            if (
                self._last_fish_x is not None
                and abs(cand_fish_x - self._last_fish_x) > 0.28
                and fish_conf < 0.65
            ):
                if (
                    self._pending_fish_jump is not None
                    and abs(cand_fish_x - self._pending_fish_jump) < 0.08
                ):
                    fish_x = cand_fish_x
                    self._last_fish_x = fish_x
                    self._pending_fish_jump = None
                else:
                    self._pending_fish_jump = cand_fish_x
                    fish_x = self._last_fish_x
            else:
                fish_x = cand_fish_x
                self._last_fish_x = fish_x
                self._pending_fish_jump = None
            self._fish_miss_frames = 0
        else:
            self._fish_miss_frames += 1
            self._pending_fish_jump = None

        # ------------------------------------------------------------------
        # 2. Detect player bar:
        #    Stage A: Bright white bar (when fish is INSIDE the bar)
        #    Stage B: Dimmed warm-gray bar (~RGB 76,69,54 on jet-black track)
        #             when fish EXITS the bar (fast jump / Anti-Perfect)!
        #    Requires true bar vertical height (>=34% of ROI, solid >=65% fill)
        #    so thin white idle text like "Current Bait: Mist Worms" has 0% FP!
        # ------------------------------------------------------------------
        c_max = np.maximum(np.maximum(r, g), b)
        c_min = np.minimum(np.minimum(r, g), b)
        white_mask = (r >= 198) & (g >= 198) & (b >= 198) & ((c_max - c_min) <= 38)

        # Locate the vertical band of the solid white bar (reject thin bottom bait text!)
        row_white_counts = white_mask.sum(axis=1)
        min_row_white = max(8, int(w * 0.016))
        row_runs = self._find_contiguous_runs(row_white_counts >= min_row_white)

        min_band_h = max(10, min(18, int(h * 0.30)))
        bar_band: Optional[Tuple[int, int]] = None
        if row_runs:
            candidates = [run for run in row_runs if (run[1] - run[0] + 1) >= min_band_h]
            if candidates:
                if fish_detected:
                    fish_rows = np.where(fish_mask[:, peak_x])[0]
                    target_y = float(fish_rows.mean()) if len(fish_rows) > 0 else h * 0.55
                else:
                    target_y = h * 0.55

                bar_band = min(
                    candidates,
                    key=lambda run: abs(((run[0] + run[1]) * 0.5) - target_y)
                    - 0.25 * (run[1] - run[0] + 1),
                )

        bar_detected = False
        bar_left: Optional[float] = None
        bar_right: Optional[float] = None
        bar_center: Optional[float] = None
        bar_width: Optional[float] = None
        best_run: Optional[Tuple[int, int]] = None

        if bar_band is not None:
            y1, y2 = bar_band
            band_h = max(1, y2 - y1 + 1)
            band_white = white_mask[y1 : y2 + 1, :]
            # Solid white bar has >=65% vertical white fill (cleanly ignores mid <- ->
            # arrows while rejecting hollow text letters like "Current Bait:")
            col_ratio = band_white.sum(axis=0) / float(band_h)
            white_cols = col_ratio >= 0.62

            # Bridge the narrow vertical slit created when the fish line overlaps the bar
            max_gap = max(6, int(w * 0.032))
            white_cols = self._bridge_small_gaps(white_cols, max_gap=max_gap)

            col_runs = self._find_contiguous_runs(white_cols)
            min_bar_w = max(8, int(w * 0.014))
            max_bar_w = int(w * 0.95)
            valid_runs = []
            for run in col_runs:
                rw = run[1] - run[0] + 1
                if rw < min_bar_w or rw >= max_bar_w:
                    continue
                # Verify solid interior fill (rejects text bridged across letters)
                if float(np.percentile(col_ratio[run[0] : run[1] + 1], 70)) < 0.70:
                    continue
                valid_runs.append(run)

            if valid_runs:
                best_run = max(valid_runs, key=lambda run: run[1] - run[0])
                self._last_bar_band = (y1, y2)

        # Stage B: Dimmed bar fallback when fish moves OUTSIDE the bar!
        # In Roblox Fisch, the white bar dims to uniform warm-gray (~[76,69,54]) on
        # the pure-black track ([5,5,8]) whenever the fish leaves the bar.
        if best_run is None and (fish_detected or self._known_bar_width is not None):
            if self._last_bar_band is not None:
                dy1, dy2 = self._last_bar_band
            else:
                dy1, dy2 = max(0, int(h * 0.32)), min(h - 1, int(h * 0.92))
            if (dy2 - dy1 + 1) >= max(10, int(h * 0.28)):
                dr = r[dy1 : dy2 + 1]
                dg = g[dy1 : dy2 + 1]
                db_c = b[dy1 : dy2 + 1]
                dcmax = c_max[dy1 : dy2 + 1]
                dcmin = c_min[dy1 : dy2 + 1]

                # Require a genuine jet-black track outside the dimmed bar
                blk_cols = (
                    ((dr <= 32) & (dg <= 32) & (db_c <= 42)).mean(axis=0) >= 0.60
                ).sum()
                if int(blk_cols) >= max(24, int(w * 0.05)):
                    # Dimmed bar is translucent neutral/warm gray (brighter than black track,
                    # dimmer than full white), excluding the slate-blue fish pill outside it!
                    dim_mask = (
                        (~fish_mask[dy1 : dy2 + 1])
                        & (dr >= 36) & (dg >= 34) & (db_c >= 26)
                        & (dcmax <= 215)
                        & ((dcmax - dcmin) <= 55)
                    )
                    dim_ratio = dim_mask.mean(axis=0)
                    # Check outer rows (top 25% + bottom 25%, arrow-free) for smooth UI fill
                    dh = dim_mask.shape[0]
                    oh = max(3, int(dh * 0.25))
                    outer_lum = (
                        (dr[:oh] + dg[:oh] + db_c[:oh]).astype(np.float32) / 3.0
                    )
                    outer_std = outer_lum.std(axis=0)
                    dim_cols = (dim_ratio >= 0.58) & (outer_std <= 24.0)
                    # Restrict dimmed bar strictly inside the horizontal track [tx_l..tx_r]
                    # so ocean water outside the track edges can NEVER spoof a dimmed bar!
                    # [FischMacro patch] A bar parked against a track end hides that end of
                    # the black track, so allow the dimmed run to extend past [tx_l..tx_r]
                    # by up to one bar width (the ROI is tight around the track anyway).
                    if self._known_bar_width is not None:
                        ext = int(self._known_bar_width * w * 1.05)
                    else:
                        ext = int(w * 0.45)
                    lo_b = max(0, tx_l - ext)
                    hi_b = min(w - 1, tx_r + ext)
                    if lo_b > 0:
                        dim_cols[:lo_b] = False
                    if hi_b + 1 < w:
                        dim_cols[hi_b + 1 :] = False
                    # Bridge tiny internal arrow/slit gap without merging outside fish pill
                    dim_cols = self._bridge_small_gaps(dim_cols, max_gap=max(3, int(w * 0.01)))
                    d_runs = self._find_contiguous_runs(dim_cols)
                    min_bar_w = max(8, int(w * 0.014))
                    valid_dim = [
                        run
                        for run in d_runs
                        if min_bar_w <= (run[1] - run[0] + 1) < int(w * 0.95)
                        and float(np.percentile(dim_ratio[run[0] : run[1] + 1], 70)) >= 0.70
                    ]
                    if valid_dim:
                        best_run = max(valid_dim, key=lambda run: run[1] - run[0])

        if best_run is not None:
            left_n = best_run[0] / max(1.0, float(w - 1))
            right_n = best_run[1] / max(1.0, float(w - 1))
            width_n = right_n - left_n

            # Spike guard: only suppress a 1-frame extreme white-slash expansion
            # (>65% wider than established width). If a wider bar persists >=2 frames,
            # accept it immediately (e.g. if rod/bar genuinely changed).
            if (
                fish_detected
                and self._known_bar_width is not None
                and len(self._width_samples) >= 10
                and width_n > self._known_bar_width * 1.65
                and self._last_bar_center is not None
            ):
                self._wide_spike_streak += 1
                if self._wide_spike_streak == 1:
                    prev_l = self._last_bar_center - self._known_bar_width * 0.5
                    prev_r = self._last_bar_center + self._known_bar_width * 0.5
                    if abs(left_n - prev_l) <= abs(right_n - prev_r):
                        right_n = min(1.0, left_n + self._known_bar_width)
                    else:
                        left_n = max(0.0, right_n - self._known_bar_width)
                    width_n = right_n - left_n
                else:
                    # Genuine wider bar persisted -> reset width memory to adapt
                    self._width_samples.clear()
                    self._known_bar_width = width_n
                    self._wide_spike_streak = 0
            else:
                self._wide_spike_streak = 0

            # Adaptive width estimation & edge-occlusion compensation
            # CRITICAL: Only learn bar width when fish_detected is True so random
            # white UI/text during WAITING can never poison _known_bar_width!
            near_left_edge = fish_x is not None and abs(fish_x - left_n) < 0.025
            near_right_edge = fish_x is not None and abs(fish_x - right_n) < 0.025

            # Shrink-debuff fast adaptation: if bar suddenly shrinks <65% of old width
            # for >=3 consecutive frames, accept the new shrunk width immediately instead
            # of hallucinating the old pre-debuff bar width!
            if (
                fish_detected
                and self._known_bar_width is not None
                and width_n < self._known_bar_width * 0.65
            ):
                self._shrink_streak += 1
                if self._shrink_streak >= 3:
                    self._width_samples.clear()
                    self._width_samples.append(width_n)
                    self._known_bar_width = width_n
                    self._shrink_streak = 0
            else:
                self._shrink_streak = 0

            if fish_detected and not (near_left_edge or near_right_edge):
                self._width_samples.append(width_n)
                if len(self._width_samples) >= 3:
                    self._known_bar_width = float(np.median(self._width_samples))
                else:
                    self._known_bar_width = width_n
            elif (
                fish_detected
                and self._known_bar_width is not None
                and width_n < self._known_bar_width * 0.92
            ):
                # Fish is covering one outer edge of the white bar
                if near_left_edge and not near_right_edge:
                    left_n = max(0.0, right_n - self._known_bar_width)
                    width_n = right_n - left_n
                elif near_right_edge and not near_left_edge:
                    right_n = min(1.0, left_n + self._known_bar_width)
                    width_n = right_n - left_n

            bar_detected = True
            bar_left = left_n
            bar_right = right_n
            bar_width = width_n
            bar_center = (left_n + right_n) * 0.5
            self._last_bar_center = bar_center

        # If a tiny bar is momentarily 100% occluded by the fish line, keep center on fish
        if fish_detected and not bar_detected and self._known_bar_width is not None:
            if self._known_bar_width < 0.05 and self._last_bar_center is not None:
                if abs(self._last_bar_center - (fish_x or 0.5)) < 0.06:
                    bar_center = fish_x
                    bar_width = self._known_bar_width

        # Check dark track background sanity to avoid false triggers on bright UI menus.
        # NOTE: Never treat bar_detected alone as active (bright white text/catch popups
        # at the bottom of the screen could otherwise keep REELING stuck after a catch).
        dark_ratio = float(((r < 45) & (g < 45) & (b < 55)).mean())
        active = (fish_detected and bar_detected) or (
            fish_detected and dark_ratio > 0.25
        )

        return DetectionResult(
            active=active,
            fish_detected=fish_detected,
            bar_detected=bar_detected,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
        )


class UniversalSkinBarDetector(BarDetector):
    """Stabilized auto-learning detector for BOTH normal white bars and skinned/animated bars.

    Improvements over v1:
    - 2x horizontal subsampling for high FPS (~2-4 ms/frame instead of 10-14 ms).
    - Tight central track band (avoids diagonal laser beams, top halos, bottom progress bar).
    - Locked bar-width stabilization: locks onto the rod's true bar width per catch so
      pulsing glows/sparkles can never make the bar width bounce around.
    - Temporal continuity prior on fish tracking: prevents lock from jumping onto '< >'
      arrows, sparkles, or animated ring effects.
    - Smooth EMA filtering on bar_center and fish_x so PD velocity stays calm.
    """

    def __init__(self) -> None:
        self._normal = NormalWhiteBarDetector()
        self._width_samples: deque[float] = deque(maxlen=25)
        self._known_bar_width: Optional[float] = None
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._last_bar_left: Optional[float] = None
        self._last_bar_right: Optional[float] = None
        self._width_drift_streak: int = 0
        self._fish_miss_streak: int = 0
        self._pending_fish_jump: Optional[float] = None

    def set_reeling(self, active: bool) -> None:
        self._in_reel = bool(active)
        self._normal.set_reeling(active)

    def reset(self) -> None:
        self._normal.reset()
        self._width_samples.clear()
        self._known_bar_width = None
        self._last_fish_x = None
        self._last_bar_center = None
        self._last_bar_left = None
        self._last_bar_right = None
        self._width_drift_streak = 0
        self._fish_miss_streak = 0
        self._pending_fish_jump = None

    @staticmethod
    def _detect_narrow_slate_fish(
        frame_rgb: np.ndarray,
    ) -> Tuple[bool, Optional[float], float]:
        """Detect classic slate-blue vertical fish line, rejecting wide slate tracks."""
        h, w, _ = frame_rgb.shape
        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)

        fish_mask = (
            (r >= 40) & (r <= 112)
            & (g >= 46) & (g <= 118)
            & (b >= 62) & (b <= 138)
            & ((b - r) >= 8)
            & ((b - g) >= 2)
            & ((g - r) >= -4)
        )
        col_counts = fish_mask.sum(axis=0).astype(np.float32)
        min_h = max(6.0, h * 0.24)

        # Reject if >14% of track columns match slate-blue (e.g. Skeleton Bone slate track)
        if float((col_counts >= min_h).mean()) > 0.14:
            return False, None, 0.0

        if w >= 5:
            smoothed = (
                0.25 * np.roll(col_counts, 1)
                + 0.50 * col_counts
                + 0.25 * np.roll(col_counts, -1)
            )
            smoothed[0] = col_counts[0]
            smoothed[-1] = col_counts[-1]
        else:
            smoothed = col_counts

        margin = max(2, int(w * 0.02))
        smoothed[:margin] = 0.0
        smoothed[-margin:] = 0.0

        peak_x = int(np.argmax(smoothed))
        peak_val = float(smoothed[peak_x])
        if peak_val < min_h:
            return False, None, 0.0

        win_l = max(0, peak_x - 3)
        win_r = min(w, peak_x + 4)
        weights = col_counts[win_l:win_r]
        w_sum = float(weights.sum())
        if w_sum > 0:
            xs = np.arange(win_l, win_r, dtype=np.float32)
            fx = float((xs * weights).sum() / w_sum) / max(1.0, float(w - 1))
        else:
            fx = peak_x / max(1.0, float(w - 1))
        conf = min(1.0, peak_val / max(1.0, h * 0.45))
        return True, fx, conf

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h_orig, w_orig, _ = frame_rgb.shape
        if h_orig < 14 or w_orig < 50:
            return DetectionResult()

        # Fast path ONLY if it's genuinely a classic normal white bar
        slate_ok_full, slate_fx_full, slate_conf_full = self._detect_narrow_slate_fish(frame_rgb)
        if slate_ok_full:
            normal_res = self._normal.detect(frame_rgb)
            if (
                normal_res.fish_detected
                and normal_res.bar_detected
                and normal_res.bar_width is not None
                and normal_res.bar_width >= 0.06
            ):
                return normal_res

        # Downsample horizontally by 2x when wide -> ~4x faster (~2-4ms -> 90+ FPS!)
        work = frame_rgb[:, ::2, :] if w_orig > 340 else frame_rgb
        h, w, _ = work.shape

        # ------------------------------------------------------------------
        # 1. Learn empty track luminance & RGB strictly INSIDE the track
        #    (inner [0.05W..0.95W] ignores outside black cave / angel wings!)
        # ------------------------------------------------------------------
        my1 = int(h * 0.28)
        my2 = int(h * 0.72)
        mid = work[my1:my2, :, :].astype(np.float32)
        if mid.shape[0] < 5:
            return DetectionResult()

        mid_lum = 0.299 * mid[:, :, 0] + 0.587 * mid[:, :, 1] + 0.114 * mid[:, :, 2]
        # Track presence sanity check: on EVERY real Fisch rod (all 7 styles),
        # the horizontal track band in the middle is brighter than the dark outer
        # top/bottom rows (and has a crisp horizontal edge), whereas idle cave/floor/
        # catch-text screens fail this check cleanly.
        full_lum = (
            0.299 * work[:, :, 0].astype(np.float32)
            + 0.587 * work[:, :, 1].astype(np.float32)
            + 0.114 * work[:, :, 2].astype(np.float32)
        )
        edge_rows = max(2, int(h * 0.12))
        outer_lum = 0.5 * (float(full_lum[:edge_rows].mean()) + float(full_lum[-edge_rows:].mean()))
        inner_lum_mean = float(mid_lum.mean())
        row_grad_max = float(np.abs(np.diff(full_lum.mean(axis=1))).max()) if h >= 4 else 0.0
        if (inner_lum_mean < outer_lum + 3.0) and row_grad_max < 15.0:
            return DetectionResult()

        col_lum = mid_lum.mean(axis=0)
        pad_x = max(2, int(w * 0.05))
        inner_lum = col_lum[pad_x : w - pad_x]
        if inner_lum.size < 16:
            return DetectionResult()

        p10_lum = float(np.percentile(inner_lum, 10))
        p75_lum = float(np.percentile(inner_lum, 75))
        p95_lum = float(np.percentile(inner_lum, 95))
        lum_span = p95_lum - p10_lum

        # Reject flat/washed-out white screens (like white explosion frames)
        if p10_lum > 225.0 or lum_span < 16.0:
            return DetectionResult()

        bg_col_mask = np.zeros(w, dtype=bool)
        bg_col_mask[pad_x : w - pad_x] = inner_lum <= (p10_lum + 5.0)
        if bg_col_mask.sum() < 3:
            bg_col_mask[pad_x : w - pad_x] = inner_lum <= (p10_lum + 12.0)
        bg_rgb = np.median(mid[:, bg_col_mask, :], axis=(0, 1))

        # ------------------------------------------------------------------
        # 2. Detect player bar: across ALL 7 Fisch rod skins, the player bar
        #    is brighter than the empty track inside the track rectangle!
        # ------------------------------------------------------------------
        diff = np.abs(mid - bg_rgb[None, None, :]).max(axis=2)  # (bh, w)
        col_p85_diff = np.percentile(diff, 85, axis=0)

        # Solid/bright bars (Normal, Bone, Cyan, Halibut, Angel, Paradise) have
        # (p75 - p10) >= 26; translucent bordered bars (Nova/Astraeus) have < 26.
        if (p75_lum - p10_lum) >= 26.0:
            lum_thresh = p10_lum + max(15.0, lum_span * 0.42)
            bar_cols = col_lum >= lum_thresh
        else:
            # Translucent/dark bordered bar (Nova / Astraeus Purple-Gold)
            bar_cols = (col_p85_diff >= 34.0) | ((diff >= 14.0).mean(axis=0) >= 0.38)

        # Bridge narrow fish-indicator & center emblem gap inside the player bar
        bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(6, int(w * 0.09))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
        min_w = max(8, int(w * (0.025 if self._in_reel else 0.05)))
        max_w = int(w * 0.94)
        valid_runs = [run for run in runs if min_w <= (run[1] - run[0] + 1) <= max_w]

        bar_detected = False
        bar_left: Optional[float] = None
        bar_right: Optional[float] = None
        bar_center: Optional[float] = None
        bar_width: Optional[float] = None

        if valid_runs:
            # Prefer the widest run inside the inner track (avoid far-edge wing slivers)
            best = max(valid_runs, key=lambda run: run[1] - run[0])
            bar_left = best[0] / max(1.0, float(w - 1))
            bar_right = best[1] / max(1.0, float(w - 1))
            bar_width = bar_right - bar_left
            bar_center = (bar_left + bar_right) * 0.5
            bar_detected = True

        # ------------------------------------------------------------------
        # 3. Detect fish vertical indicator (all 7 rod styles!)
        # ------------------------------------------------------------------
        fish_detected = slate_ok_full
        fish_x = slate_fx_full
        fish_conf = slate_conf_full

        if not fish_detected:
            fy1 = int(h * 0.08)
            fy2 = int(h * 0.92)
            fband = work[fy1:fy2, :, :].astype(np.float32)
            fh = fband.shape[0]

            core_r = max(1, int(round(w * 0.006)))
            rim_in = core_r + 1
            rim_out = max(rim_in + 2, int(round(w * 0.022)))
            pad = rim_out + 1

            padded = np.pad(fband, ((0, 0), (pad, pad), (0, 0)), mode="edge")
            cs = np.pad(padded, ((0, 0), (1, 0), (0, 0))).cumsum(axis=1)
            idx = np.arange(w) + pad

            core_rgb = (cs[:, idx + core_r + 1, :] - cs[:, idx - core_r, :]) / float(2 * core_r + 1)
            left_rgb = (cs[:, idx - rim_in + 1, :] - cs[:, idx - rim_out, :]) / float(rim_out - rim_in + 1)
            right_rgb = (cs[:, idx + rim_out + 1, :] - cs[:, idx + rim_in, :]) / float(rim_out - rim_in + 1)

            d_left = np.abs(core_rgb - left_rgb).max(axis=2)
            d_right = np.abs(core_rgb - right_rgb).max(axis=2)
            sym_contrast = np.minimum(d_left, d_right)

            core_lum = 0.299 * core_rgb[:, :, 0] + 0.587 * core_rgb[:, :, 1] + 0.114 * core_rgb[:, :, 2]
            left_lum = 0.299 * left_rgb[:, :, 0] + 0.587 * left_rgb[:, :, 1] + 0.114 * left_rgb[:, :, 2]
            right_lum = 0.299 * right_rgb[:, :, 0] + 0.587 * right_rgb[:, :, 1] + 0.114 * right_rgb[:, :, 2]
            dark_pill = np.minimum(left_lum - core_lum, right_lum - core_lum)

            # Vertical purple/indigo blade detector (e.g. Cyan Sword rod)
            violet_blade = (
                (core_rgb[:, :, 2] >= 120.0)
                & ((core_rgb[:, :, 2] - core_rgb[:, :, 1]) >= 28.0)
            )
            if float(violet_blade.mean(axis=0).mean()) > 0.15:
                violet_blade[:] = False

            pill_rows = (sym_contrast >= 15.0) | (dark_pill >= 11.0) | violet_blade
            col_ratio = pill_rows.mean(axis=0)

            # A real fish indicator spans TOP, MIDDLE, and BOTTOM vertically!
            # Arrows '< >' only appear in the middle 30%, NEVER at top/bottom 24%.
            ext_h = max(2, int(fh * 0.24))
            top_ratio = pill_rows[:ext_h, :].mean(axis=0)
            mid_ratio = pill_rows[ext_h : fh - ext_h, :].mean(axis=0)
            bot_ratio = pill_rows[fh - ext_h :, :].mean(axis=0)
            ext_min = np.minimum(top_ratio, bot_ratio)
            ext_avg = 0.5 * (top_ratio + bot_ratio)

            score = col_ratio + 0.65 * ext_avg + 0.45 * ext_min

            # Ignore extreme outer edges & suppress bar outer borders + '< >' chevron zones
            margin = max(3, int(w * 0.03))
            score[:margin] = 0.0
            score[-margin:] = 0.0
            if bar_detected and bar_left is not None and bar_right is not None:
                bw_now = bar_right - bar_left
                for edge_n, inward_sign in ((bar_left, 1), (bar_right, -1)):
                    ex = int(round(edge_n * (w - 1)))
                    el = max(0, ex - int(w * 0.025))
                    er = min(w, ex + int(w * 0.025) + 1)
                    score[el:er] *= 0.20
                    # On wide bars, down-weight the '<' / '>' arrow zone slightly unless
                    # it has strong full-height vertical extensions (real fish indicator).
                    if bw_now >= 0.35:
                        a1 = ex + inward_sign * int(w * 0.025)
                        a2 = ex + inward_sign * int(w * 0.085)
                        al, ar = max(0, min(a1, a2)), min(w, max(a1, a2) + 1)
                        arrow_mask = ext_min[al:ar] < 0.30
                        score[al:ar] = np.where(arrow_mask, score[al:ar] * 0.45, score[al:ar])

            # Continuity prior around last known fish_x
            if self._last_fish_x is not None and self._fish_miss_streak < 8:
                xs_norm = np.linspace(0.0, 1.0, w, dtype=np.float32)
                prior = 0.30 * np.exp(-0.5 * ((xs_norm - self._last_fish_x) / 0.12) ** 2)
                score = np.where(col_ratio >= 0.26, score + prior, score * 0.5)

            peak_x = int(np.argmax(score))
            peak_col = float(col_ratio[peak_x])
            peak_score = float(score[peak_x])
            med_score = float(np.median(score[margin : w - margin]))

            # Require a localized vertical peak (rejects noisy idle backgrounds / floor stripes)
            has_prior = self._last_fish_x is not None and self._fish_miss_streak < 8
            min_col = 0.30 if has_prior else 0.38
            min_prominence = 0.18 if has_prior else 0.28
            has_vertical_span = float(mid_ratio[peak_x]) >= 0.32 and float(ext_avg[peak_x]) >= 0.20

            if peak_col >= min_col and (peak_score - med_score) >= min_prominence and has_vertical_span:
                wl = max(0, peak_x - 2)
                wr = min(w, peak_x + 3)
                wts = np.maximum(0.0, col_ratio[wl:wr])
                wsum = float(wts.sum())
                if wsum > 0:
                    cand_fx = float((np.arange(wl, wr, dtype=np.float32) * wts).sum() / wsum) / max(1.0, float(w - 1))
                else:
                    cand_fx = peak_x / max(1.0, float(w - 1))

                if (
                    self._last_fish_x is not None
                    and abs(cand_fx - self._last_fish_x) > 0.16
                ):
                    if (
                        self._pending_fish_jump is not None
                        and abs(cand_fx - self._pending_fish_jump) < 0.08
                    ):
                        fish_x = cand_fx
                        self._pending_fish_jump = None
                    else:
                        self._pending_fish_jump = cand_fx
                        fish_x = self._last_fish_x
                elif self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) < 0.10:
                    fish_x = 0.72 * cand_fx + 0.28 * self._last_fish_x
                    self._pending_fish_jump = None
                else:
                    fish_x = cand_fx
                    self._pending_fish_jump = None
                fish_detected = True
                fish_conf = min(1.0, peak_col / 0.70)
                self._last_fish_x = fish_x
                self._fish_miss_streak = 0
            else:
                self._fish_miss_streak += 1
        else:
            self._last_fish_x = fish_x
            self._fish_miss_streak = 0

        # ------------------------------------------------------------------
        # 4. Light smoothing + 1-frame spike guard ONLY (allows genuine
        #    dynamic bar shrinking/expanding like Olympian God Breaker!)
        # ------------------------------------------------------------------
        if fish_detected and bar_detected and bar_left is not None and bar_right is not None and bar_width is not None:
            if (
                self._known_bar_width is not None
                and self._last_bar_left is not None
                and self._last_bar_right is not None
            ):
                rel_diff = abs(bar_width - self._known_bar_width) / max(0.05, self._known_bar_width)
                # Only guard single-frame extreme spikes (>38%); allow gradual real shrinks/expands!
                if rel_diff > 0.38 and self._width_drift_streak == 0:
                    self._width_drift_streak = 1
                    d_l = abs(bar_left - self._last_bar_left)
                    d_r = abs(bar_right - self._last_bar_right)
                    if d_l <= d_r:
                        bar_right = min(1.0, bar_left + self._known_bar_width)
                    else:
                        bar_left = max(0.0, bar_right - self._known_bar_width)
                    bar_width = bar_right - bar_left
                    bar_center = (bar_left + bar_right) * 0.5
                else:
                    self._width_drift_streak = 0
                    self._known_bar_width = 0.70 * bar_width + 0.30 * self._known_bar_width
            else:
                self._known_bar_width = bar_width

            # Light EMA smoothing on bar position eliminates 1-2px glow jitter
            if self._last_bar_center is not None and bar_center is not None:
                if abs(bar_center - self._last_bar_center) < 0.14:
                    smooth_c = 0.72 * bar_center + 0.28 * self._last_bar_center
                    half_w = bar_width * 0.5
                    bar_center = smooth_c
                    bar_left = max(0.0, smooth_c - half_w)
                    bar_right = min(1.0, smooth_c + half_w)

            self._last_bar_center = bar_center
            self._last_bar_left = bar_left
            self._last_bar_right = bar_right

        active = fish_detected and bar_detected
        return DetectionResult(
            active=active,
            fish_detected=fish_detected,
            bar_detected=bar_detected,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
        )


class ColorProfileBarDetector(BarDetector):
    """Fast, rock-solid color-locked detector for specific skinned rods.

    Unlike generic luminance guessing, each rod profile uses the exact RGB color
    signature of its player bar and fish indicator — immune to flying swords,
    explosions, wings, and dynamic bar shrinking/expanding.
    """

    def __init__(self, profile: str) -> None:
        self.profile = profile
        self._fallback = UniversalSkinBarDetector()
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None

    def reset(self) -> None:
        self._fallback.reset()
        self._last_fish_x = None
        self._last_bar_center = None

    @staticmethod
    def _extract_bar_from_cols(
        bar_cols: np.ndarray,
        w: int,
        max_gap_ratio: float = 0.08,
        min_w_ratio: float = 0.04,
        max_w_ratio: float = 0.96,
    ) -> Tuple[bool, Optional[float], Optional[float], Optional[float], Optional[float]]:
        bridged = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(6, int(w * max_gap_ratio))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bridged)
        min_w = max(8, int(w * min_w_ratio))
        max_w = int(w * max_w_ratio)
        valid = [run for run in runs if min_w <= (run[1] - run[0] + 1) <= max_w]
        if not valid:
            return False, None, None, None, None
        best = max(valid, key=lambda run: run[1] - run[0])
        bl = best[0] / max(1.0, float(w - 1))
        br = best[1] / max(1.0, float(w - 1))
        bw = br - bl
        return True, bl, br, (bl + br) * 0.5, bw

    @staticmethod
    def _extract_fish_from_mask(
        fish_mask: np.ndarray,
        min_h_ratio: float = 0.24,
        max_track_frac: float = 0.16,
    ) -> Tuple[bool, Optional[float], float]:
        h, w = fish_mask.shape
        col_counts = fish_mask.sum(axis=0).astype(np.float32)
        min_h = max(5.0, h * min_h_ratio)
        if float((col_counts >= min_h).mean()) > max_track_frac:
            return False, None, 0.0
        if w >= 5:
            sm = 0.25 * np.roll(col_counts, 1) + 0.50 * col_counts + 0.25 * np.roll(col_counts, -1)
            sm[0] = col_counts[0]
            sm[-1] = col_counts[-1]
        else:
            sm = col_counts
        margin = max(2, int(w * 0.02))
        sm[:margin] = 0.0
        sm[-margin:] = 0.0
        px = int(np.argmax(sm))
        pv = float(sm[px])
        if pv < min_h:
            return False, None, 0.0
        wl, wr = max(0, px - 4), min(w, px + 5)
        wts = col_counts[wl:wr]
        wsum = float(wts.sum())
        fx = float((np.arange(wl, wr, dtype=np.float32) * wts).sum() / wsum) / max(1.0, float(w - 1)) if wsum > 0 else px / max(1.0, float(w - 1))
        return True, fx, min(1.0, pv / max(1.0, h * 0.50))

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return DetectionResult()

        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)
        my1, my2 = int(h * 0.25), int(h * 0.75)

        # ------------------------------------------------------------------
        # Profile: Olympian God Breaker / Cyan-Green Sword Rod
        # Tracks real dynamic shrinking/expanding cyan bar & purple sword fish!
        # ------------------------------------------------------------------
        if self.profile == "olympian":
            bar_mask = (g >= 165) & ((b >= 135) | (g >= 195)) & ((b - g) <= 25)
            fish_mask = (b >= 135) & ((b - g) >= 40) & (r >= 55)
            bar_cols = bar_mask[my1:my2, :].mean(axis=0) >= 0.32
            b_ok, bl, br, bc, bw = self._extract_bar_from_cols(bar_cols, w, max_gap_ratio=0.075)
            f_ok, fx, f_conf = self._extract_fish_from_mask(fish_mask, min_h_ratio=0.25)
            return DetectionResult(
                active=(b_ok and f_ok),
                fish_detected=f_ok,
                bar_detected=b_ok,
                fish_x=fx,
                bar_left=bl,
                bar_right=br,
                bar_center=bc,
                bar_width=bw,
                fish_confidence=f_conf,
            )

        # ------------------------------------------------------------------
        # Profile: Halibut Harpoon (pale cream-gold bar + dark harpoon fish)
        # ------------------------------------------------------------------
        if self.profile == "halibut":
            # Pale cream-gold player bar vs darker muted tan track
            bar_mask = (r >= 178) & (g >= 158) & (b >= 92) & ((r - b) >= 40) & ((r - b) <= 115)
            bar_cols = bar_mask[my1:my2, :].mean(axis=0) >= 0.35
            b_ok, bl, br, bc, bw = self._extract_bar_from_cols(bar_cols, w, max_gap_ratio=0.065)
            # Dark vertical harpoon line inside/through the gold bar
            fish_mask = (r <= 72) & (g <= 65) & (b <= 55)
            # Require the dark line to exist inside the track's vertical middle too
            f_ok, fx, f_conf = self._extract_fish_from_mask(fish_mask, min_h_ratio=0.30, max_track_frac=0.10)
            return DetectionResult(
                active=(b_ok and f_ok),
                fish_detected=f_ok,
                bar_detected=b_ok,
                fish_x=fx,
                bar_left=bl,
                bar_right=br,
                bar_center=bc,
                bar_width=bw,
                fish_confidence=f_conf,
            )

        # ------------------------------------------------------------------
        # Profile: Ascended / Angel Gold (bright yellow bar + slate-blue fish)
        # ------------------------------------------------------------------
        if self.profile == "angel_gold":
            bar_mask = (r >= 215) & (g >= 195) & (b <= 170) & ((r - b) >= 60)
            bar_cols = bar_mask[my1:my2, :].mean(axis=0) >= 0.35
            b_ok, bl, br, bc, bw = self._extract_bar_from_cols(bar_cols, w, max_gap_ratio=0.095)
            f_ok, fx, f_conf = UniversalSkinBarDetector._detect_narrow_slate_fish(frame_rgb)
            return DetectionResult(
                active=(b_ok and f_ok),
                fish_detected=f_ok,
                bar_detected=b_ok,
                fish_x=fx,
                bar_left=bl,
                bar_right=br,
                bar_center=bc,
                bar_width=bw,
                fish_confidence=f_conf,
            )

        # ------------------------------------------------------------------
        # Profile: Skeleton Bird Bone (bright ivory bar on slate-blue track)
        # ------------------------------------------------------------------
        if self.profile == "skeleton_bone":
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            # Track must have slate-blue pixels (prevents false triggers when idle)
            track_slate = ((r >= 35) & (r <= 95) & (g >= 40) & (g <= 105) & (b >= 65) & (b <= 135) & ((b - r) >= 15))
            if float(track_slate[my1:my2, :].mean()) < 0.12:
                return DetectionResult()
            bar_mask = (lum >= 190) & (r >= 175) & (g >= 170)
            bar_cols = bar_mask[my1:my2, :].mean(axis=0) >= 0.35
            b_ok, bl, br, bc, bw = self._extract_bar_from_cols(bar_cols, w, max_gap_ratio=0.075)
            # Delegate fish pill localization to stabilized vertical pill detector
            fb = self._fallback.detect(frame_rgb)
            return DetectionResult(
                active=(b_ok and fb.fish_detected),
                fish_detected=fb.fish_detected,
                bar_detected=b_ok,
                fish_x=fb.fish_x,
                bar_left=bl,
                bar_right=br,
                bar_center=bc,
                bar_width=bw,
                fish_confidence=fb.fish_confidence,
            )

        # Nova / Paradise / other skins use our tuned UniversalSkinBarDetector
        return self._fallback.detect(frame_rgb)


class AstraeusSerenadeDetector(BarDetector):
    """Calibrated & verified detector for Astraeus Serenade (Nova/Celestial guitar rod).

    Verified across 587 recorded 1080p gameplay frames (6 catches):
    - Player bar: exact yellow-gold left border ('<' side) and bright violet right
      border ('>' side) -> 0.0004 width std across all catches, immune to slashes & glows.
    - Fish position: glowing yellow/orange orb floating directly above the real fish line
      (completely immune to the white 4-point star attached to the player bar center AND
      completely immune to diagonal slashes inside the bar!).
    """

    needs_above_strip: bool = True

    def __init__(self) -> None:
        self._last_fish_x: Optional[float] = None

    def reset(self) -> None:
        self._last_fish_x = None

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return DetectionResult()

        # 1. Player bar via exact yellow-gold left border + bright violet right border
        y1, y2 = int(h * 0.14), int(h * 0.86)
        r = frame_rgb[y1:y2, :, 0].astype(np.int16)
        g = frame_rgb[y1:y2, :, 1].astype(np.int16)
        b = frame_rgb[y1:y2, :, 2].astype(np.int16)

        yellow_m = (r >= 150) & (g >= 130) & (b <= 125) & ((r - b) >= 50) & ((g - b) >= 30)
        violet_m = (b >= 145) & (r >= 95) & ((b - g) >= 45) & ((r - g) >= 10)

        min_border_h = max(4, int((y2 - y1) * 0.22))
        y_xs = np.where(yellow_m.sum(axis=0) >= min_border_h)[0]
        v_xs = np.where(violet_m.sum(axis=0) >= min_border_h)[0]

        bar_detected = False
        bar_left: Optional[float] = None
        bar_right: Optional[float] = None
        bar_center: Optional[float] = None
        bar_width: Optional[float] = None

        if len(y_xs) > 0 and len(v_xs) > 0:
            bl_px = int(y_xs[0])
            br_px = int(v_xs[-1])
            min_span = int(w * (0.025 if self._in_reel else 0.10))
            if br_px > bl_px + min_span:
                bar_left = bl_px / max(1.0, float(w - 1))
                bar_right = br_px / max(1.0, float(w - 1))
                bar_width = bar_right - bar_left
                bar_center = 0.5 * (bar_left + bar_right)
                bar_detected = True

        # 2. Real fish indicator via glowing yellow/orange orb directly above track
        fish_detected = False
        fish_x: Optional[float] = None
        fish_conf = 0.0

        if above_strip_rgb is not None and above_strip_rgb.shape[0] >= 8 and above_strip_rgb.shape[1] == w:
            # Focus on the lower ~65% of the above-strip (6..40px above track top)
            # where the orb sits, ignoring catch notification text higher up!
            sh = above_strip_rgb.shape[0]
            oy1 = max(0, sh - max(28, int(h * 0.65)))
            oy2 = max(oy1 + 6, sh - 3)
            orb_band = above_strip_rgb[oy1:oy2, :, :]

            or_r = orb_band[:, :, 0].astype(np.int16)
            or_g = orb_band[:, :, 1].astype(np.int16)
            or_b = orb_band[:, :, 2].astype(np.int16)

            orb_m = (or_r >= 190) & (or_g >= 100) & (or_b <= 135) & ((or_r - or_b) >= 75)
            orb_w = np.where(orb_m, (or_r - or_b).astype(np.float32), 0.0)
            col_orb = orb_w.sum(axis=0)

            win = max(5, int(w * 0.025))
            if win < w:
                cs = np.pad(col_orb, (1, 0)).cumsum()
                win_sums = cs[win:] - cs[:-win]
                best_i = int(np.argmax(win_sums))
                orb_px = int(orb_m[:, best_i : best_i + win].sum())
                min_px = max(14, int(orb_band.shape[0] * win * 0.045))
                if orb_px >= min_px:
                    sub_w = col_orb[best_i : best_i + win]
                    ws = float(sub_w.sum())
                    if ws > 0:
                        fx_px = best_i + float((np.arange(win, dtype=np.float32) * sub_w).sum() / ws)
                    else:
                        fx_px = best_i + win * 0.5
                    fish_x = fx_px / max(1.0, float(w - 1))
                    fish_detected = True
                    fish_conf = min(1.0, orb_px / max(1.0, float(min_px * 3)))
                    self._last_fish_x = fish_x

        active = bar_detected and fish_detected
        return DetectionResult(
            active=active,
            fish_detected=fish_detected,
            bar_detected=bar_detected,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
        )


class HalibutHarpoonDetector(BarDetector):
    """Calibrated & verified unified 4-skin detector for Halibut Harpoon.

    Verified across 6,500+ recorded 1080p gameplay frames (Default, Pufferfish,
    Flak Krakenling, and Mastery skins):
    - Default skin: Royal Blue track + Lavender-Blue bar + Blue (!) badge
    - Pufferfish Harpoon skin: Tan-Gold track + Bright Cream-Gold bar + Gold (!) badge
    - Flak Krakenling & Mastery skins: Dark Blue-Teal track + Sea-Green bar + Green (!) badge
    - Strict isolated-circle + black-'!' filter eliminates false triggers from
      glowing fish, flashes, and neon '[Gleebous]' text behind the bar!
    """

    needs_above_strip: bool = True
    above_strip_height_ratio: float = 1.45

    def __init__(self) -> None:
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._last_skin: Optional[str] = None
        self._pending_fish_jump: Optional[float] = None
        self._fish_miss_streak: int = 0

    def reset(self) -> None:
        self._last_fish_x = None
        self._last_bar_center = None
        self._last_skin = None
        self._pending_fish_jump = None
        self._fish_miss_streak = 0

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return DetectionResult()

        # 1. Dynamically locate the horizontal Halibut track band across y=6%..94%
        #    (resilient to tall/offset F2 ROIs, windowed/fullscreen aspect ratios,
        #    daylight/biome translucent tint, and wide high-Control bars!).
        sy1, sy2 = max(0, int(h * 0.06)), min(h, max(int(h * 0.06) + 8, int(h * 0.94)))
        sr = frame_rgb[sy1:sy2, :, 0].astype(np.int16)
        sg = frame_rgb[sy1:sy2, :, 1].astype(np.int16)
        sb = frame_rgb[sy1:sy2, :, 2].astype(np.int16)

        m_def_all = (sb >= 78) & ((sb - sr) >= 26) & ((sb - sg) >= 26) & (sr <= 168) & (sg <= 160)
        m_puf_all = (
            (sr >= 122)
            & (sg >= 102)
            & (sb >= 35)
            & (sb <= 185)
            & ((sr - sb) >= 36)
            & ((sg - sb) >= 24)
            & ((sr - sg) <= 58)
        )
        m_krk_all = (
            (sr <= 95)
            & (sg >= 18)
            & (sg <= 165)
            & (sb >= 16)
            & (sb <= 155)
            & ((sg - sr) >= 6)
            & ((np.maximum(sg, sb) - sr) >= 10)
        )

        min_band_h = max(6, min(14, int(h * 0.12)))
        max_band_h = max(32, int(h * 0.78))
        dark_px_full = (
            (frame_rgb[:, :, 0] <= 55)
            & (frame_rgb[:, :, 1] <= 55)
            & (frame_rgb[:, :, 2] <= 62)
        )
        best_skin: Optional[str] = None
        best_band: Optional[Tuple[int, int]] = None
        best_skin_score = 0.0
        for s_name, s_mask in (("default", m_def_all), ("pufferfish", m_puf_all), ("krakenling", m_krk_all)):
            row_cov = s_mask.mean(axis=1)
            r_runs = NormalWhiteBarDetector._find_contiguous_runs(row_cov >= 0.36)
            for ry1, ry2 in r_runs:
                rh = ry2 - ry1 + 1
                if rh < min_band_h or rh > max_band_h:
                    continue
                mc = float(row_cov[ry1 : ry2 + 1].mean())
                if mc < 0.42:
                    continue
                abs_y1, abs_y2 = sy1 + ry1, sy1 + ry2 + 1
                # Genuine Halibut track (all 4 skins!) is framed top & bottom by crisp
                # dark/black horizontal borders — distinguishes real track from yellow sand,
                # blue sky, or green grass inside a loose/tall F2 ROI!
                top_rim = dark_px_full[max(0, abs_y1 - 6) : min(h, abs_y1 + 2)]
                bot_rim = dark_px_full[max(0, abs_y2 - 2) : min(h, abs_y2 + 6)]
                top_b = float(top_rim.any(axis=0).mean()) if top_rim.size else 0.0
                bot_b = float(bot_rim.any(axis=0).mean()) if bot_rim.size else 0.0
                border_mult = 2.2 if (top_b >= 0.40 and bot_b >= 0.40) else (1.4 if max(top_b, bot_b) >= 0.40 else 0.65)
                # Favor high horizontal purity (mc^2) & realistic track height over tall noisy background!
                sc = (mc * mc) * min(float(rh), 36.0) * border_mult
                if sc > best_skin_score:
                    best_skin_score = sc
                    best_skin = s_name
                    best_band = (abs_y1, abs_y2)

        if best_skin is None or best_band is None:
            return DetectionResult()

        skin = best_skin
        self._last_skin = skin
        band_y1, band_y2 = best_band
        track_h = max(8, band_y2 - band_y1)
        my1, my2 = band_y1, band_y2
        # Trim 12% top/bottom border rows inside the found track band for clean interior RGB
        bh_t = my2 - my1
        if bh_t >= 12:
            trim = max(1, int(bh_t * 0.12))
            my1 += trim
            my2 -= trim
        mr = frame_rgb[my1:my2, :, 0].astype(np.int16)
        mg = frame_rgb[my1:my2, :, 1].astype(np.int16)
        mb = frame_rgb[my1:my2, :, 2].astype(np.int16)

        # 2. Extract player bar using BIOME-INVARIANT relative track-vs-bar contrast
        #    PLUS broadened absolute skin palette fallback (handles lit, dimmed,
        #    CRIT-flashed, shrunk, and wide bars across all 4 Halibut skins!).
        col_r = mr.mean(axis=0).astype(np.float32)
        col_g = mg.mean(axis=0).astype(np.float32)
        col_b = mb.mean(axis=0).astype(np.float32)
        col_lum = (col_r + col_g + col_b) / 3.0

        if skin == "default":
            skin_cols = ((col_b >= 75.0) & ((col_b - col_r) >= 24.0) & ((col_b - col_g) >= 24.0))
            abs_bar_m = (
                (mr >= 58) & (mr <= 168)
                & (mg >= 48) & (mg <= 158)
                & (mb >= 126) & (mb <= 238)
                & ((mb - mr) >= 26)
            )
            rel_bar_cols = np.zeros(w, dtype=bool)
            valid_t = skin_cols & (col_lum > 30.0)
            if int(valid_t.sum()) >= max(20, int(w * 0.15)):
                bg_lum = float(np.percentile(col_lum[valid_t], 14))
                bg_b = float(np.percentile(col_b[valid_t], 14))
                bg_r = float(np.percentile(col_r[valid_t], 14))
                rel_bar_cols = (
                    skin_cols
                    & ((col_lum - bg_lum) >= 16.0)
                    & (((col_b - bg_b) >= 14.0) | ((col_r - bg_r) >= 16.0))
                )
        elif skin == "pufferfish":
            skin_cols = (
                (col_r >= 118.0) & (col_g >= 98.0) & (col_b <= 185.0) & ((col_r - col_b) >= 34.0)
            )
            abs_bar_m = (
                (mr >= 196) & (mg >= 168) & (mb >= 58) & (mb <= 180) & ((mr - mb) >= 52)
            )
            rel_bar_cols = np.zeros(w, dtype=bool)
            valid_t = skin_cols & (col_lum > 55.0)
            if int(valid_t.sum()) >= max(20, int(w * 0.15)):
                bg_r = float(np.percentile(col_r[valid_t], 14))
                bg_g = float(np.percentile(col_g[valid_t], 14))
                rel_bar_cols = (
                    skin_cols
                    & ((col_r - bg_r) >= 22.0)
                    & ((col_g - bg_g) >= 18.0)
                )
        else:
            # Krakenling & Mastery: Track is blue-teal (B > G, G-B ~ -27),
            # Bar is sea-green (G > B, G-B ~ +7..+8) whether lit OR dimmed!
            skin_cols = (
                (col_r <= 95.0)
                & (col_g >= 18.0)
                & (col_b >= 16.0)
                & ((np.maximum(col_g, col_b) - col_r) >= 8.0)
            )
            abs_bar_m = (
                (mr <= 85)
                & (mg >= 22)
                & (mg <= 165)
                & (mb >= 16)
                & (mb <= 145)
                & ((mg - mb) >= -2)
                & ((mg - mr) >= 10)
            )
            rel_bar_cols = np.zeros(w, dtype=bool)
            valid_t = skin_cols & (col_lum > 18.0)
            if int(valid_t.sum()) >= max(20, int(w * 0.15)):
                gb_diff = col_g - col_b
                bg_gb = float(np.percentile(gb_diff[valid_t], 14))
                rel_bar_cols = (
                    skin_cols
                    & ((gb_diff - bg_gb) >= 14.0)
                    & ((col_g - col_r) >= 7.0)
                )

        # Prefer relative track-contrast mask when it finds a clean bar; fall back to
        # broadened absolute mask (e.g. if bar is >86% wide so 14th percentile is inside bar!)
        min_w_hal = max(10, int(w * (0.025 if self._in_reel else 0.05)))
        max_w_hal = int(w * 0.94)

        def _pick_bar_run(col_mask: np.ndarray) -> Optional[Tuple[int, int]]:
            bridged = NormalWhiteBarDetector._bridge_small_gaps(
                col_mask, max_gap=max(6, int(w * 0.06))
            )
            c_runs = NormalWhiteBarDetector._find_contiguous_runs(bridged)
            v_runs = [r for r in c_runs if min_w_hal <= (r[1] - r[0] + 1) <= max_w_hal]
            if not v_runs:
                return None
            if self._last_bar_center is not None and len(v_runs) > 1:
                return max(
                    v_runs,
                    key=lambda r: (r[1] - r[0] + 1)
                    * max(0.35, 1.3 - abs((0.5 * (r[0] + r[1]) / max(1.0, float(w - 1))) - self._last_bar_center)),
                )
            return max(v_runs, key=lambda r: r[1] - r[0])

        best_run = _pick_bar_run(rel_bar_cols)
        if best_run is None:
            best_run = _pick_bar_run(abs_bar_m.mean(axis=0) >= 0.30)
        if best_run is None:
            return DetectionResult()

        bar_left = best_run[0] / max(1.0, float(w - 1))
        bar_right = best_run[1] / max(1.0, float(w - 1))
        bar_width = bar_right - bar_left
        bar_center = 0.5 * (bar_left + bar_right)

        # 3. Extract sharp black vertical harpoon fish indicator anchored to the
        #    discovered Halibut track band (works identically on 1366x768, 16:10,
        #    1080p, AND tall/loose F2 ROIs!)
        pad_f = max(4, int(track_h * 0.55))
        fy1 = max(0, band_y1 - pad_f)
        fy2 = min(h, band_y2 + pad_f)
        fr = frame_rgb[fy1:fy2, :, 0].astype(np.int16)
        fg = frame_rgb[fy1:fy2, :, 1].astype(np.int16)
        fb = frame_rgb[fy1:fy2, :, 2].astype(np.int16)

        if skin == "krakenling":
            fish_m = (fr <= 42) & (fg <= 42) & (fb <= 42) & ((fg - fr) <= 10)
        else:
            fish_m = (fr <= 56) & (fg <= 52) & (fb <= 56)

        fh = fish_m.shape[0]
        col_cnt = fish_m.sum(axis=0).astype(np.float32)
        ext_h = max(3, int(fh * 0.20))
        ext_hits = (fish_m[:ext_h].sum(axis=0) + fish_m[-ext_h:].sum(axis=0)).astype(np.float32)
        score = col_cnt + 1.2 * ext_hits

        if w >= 5:
            sm = 0.25 * np.roll(score, 1) + 0.50 * score + 0.25 * np.roll(score, -1)
        else:
            sm = score
        # Restrict fish search strictly INSIDE the detected horizontal Halibut track
        # bounds so dark cave/water outside the track edges can NEVER spoof the black
        # harpoon fish pill, while still tracking fish pinned 1px from either wall!
        track_xs = np.where(skin_cols)[0]
        if len(track_xs) >= max(20, int(w * 0.30)):
            tx_l = max(1, int(track_xs[0]))
            tx_r = min(w - 1, int(track_xs[-1]))
            sm[:tx_l] = 0.0
            sm[tx_r + 1 :] = 0.0
        else:
            margin = max(4, int(w * 0.025))
            sm[:margin] = 0.0
            sm[-margin:] = 0.0

        # Continuity prior around _last_fish_x prevents falling dark harpoon arrows
        # during CRIT! from stealing fish lock for 1-2 frames!
        if self._last_fish_x is not None and self._fish_miss_streak < 6:
            xs_n = np.linspace(0.0, 1.0, w, dtype=np.float32)
            bonus = (track_h * 0.60) * np.exp(-0.5 * ((xs_n - self._last_fish_x) / 0.12) ** 2)
            sm = np.where(col_cnt >= max(6.0, track_h * 0.45), sm + bonus, sm)

        px = int(np.argmax(sm))
        if float(col_cnt[px]) < max(7.0, track_h * 0.55):
            self._fish_miss_streak += 1
            return DetectionResult(
                active=False,
                fish_detected=False,
                bar_detected=True,
                bar_left=bar_left,
                bar_right=bar_right,
                bar_center=bar_center,
                bar_width=bar_width,
            )

        wl, wr = max(0, px - 3), min(w, px + 4)
        wts = col_cnt[wl:wr]
        wsum = float(wts.sum())
        if wsum > 0:
            cand_fx = (wl + float((np.arange(wr - wl, dtype=np.float32) * wts).sum() / wsum)) / max(
                1.0, float(w - 1)
            )
        else:
            cand_fx = px / max(1.0, float(w - 1))

        # 1-frame jump guard: blocks single-frame falling-arrow / slash glitches cleanly
        if self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) > 0.14:
            if (
                self._pending_fish_jump is not None
                and abs(cand_fx - self._pending_fish_jump) < 0.08
            ):
                fish_x = cand_fx
                self._pending_fish_jump = None
            else:
                self._pending_fish_jump = cand_fx
                fish_x = self._last_fish_x
        elif self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) < 0.08:
            fish_x = 0.78 * cand_fx + 0.22 * self._last_fish_x
            self._pending_fish_jump = None
        else:
            fish_x = cand_fx
            self._pending_fish_jump = None

        # Light bar smoothing removes 1px micro-jitter for cleaner PD control
        if self._last_bar_center is not None and abs(bar_center - self._last_bar_center) < 0.10:
            smooth_c = 0.78 * bar_center + 0.22 * self._last_bar_center
            half_w = bar_width * 0.5
            bar_center = smooth_c
            bar_left = max(0.0, smooth_c - half_w)
            bar_right = min(1.0, smooth_c + half_w)

        fish_conf = min(1.0, float(col_cnt[px]) / max(1.0, fh * 0.70))
        self._last_fish_x = fish_x
        self._last_bar_center = bar_center
        self._fish_miss_streak = 0

        # 4. Multi-scale skin-matched (!) exclamation badge detection above track:
        #    Stitches above_strip_rgb + frame_rgb[:band_y1] so even if a user draws a
        #    loose/tall F2 box that already includes the (!) area inside the ROI,
        #    (!) is STILL reliably detected on 1366x768, 16:10, and 1080p!
        excl_x: Optional[float] = None
        top_cut = max(0, band_y1 - 6)
        top_inside = frame_rgb[:top_cut, :, :] if top_cut >= 4 else None
        if above_strip_rgb is not None and above_strip_rgb.shape[1] == w:
            if top_inside is not None:
                excl_src = np.concatenate([above_strip_rgb, top_inside], axis=0)
            else:
                excl_src = above_strip_rgb
        else:
            excl_src = top_inside

        if excl_src is not None and excl_src.shape[0] >= 16 and excl_src.shape[1] == w:
            ah, aw, _ = excl_src.shape
            ay1 = max(0, ah - max(64, int(track_h * 3.2)))
            ay2 = max(ay1 + 8, ah - 1)
            band = excl_src[ay1:ay2, :, :]
            bh_s = band.shape[0]
            ar = band[:, :, 0].astype(np.int16)
            ag = band[:, :, 1].astype(np.int16)
            ab = band[:, :, 2].astype(np.int16)

            if skin == "default":
                bm = (
                    (ab >= 115)
                    & (ar <= 105)
                    & (ag <= 125)
                    & ((ab - ar) >= 55)
                    & ((ab - ag) >= 45)
                )
            elif skin == "pufferfish":
                # Covers BOTH muted olive-bronze (~121,107,54) AND bright gold flash (~228,199,100)
                bm = (
                    (ar >= 85)
                    & (ag >= 75)
                    & (ab >= 28)
                    & (ab <= 145)
                    & ((ar - ab) >= 34)
                    & ((ag - ab) >= 24)
                    & ((ar - ag) <= 44)
                    & ((ag - ar) <= 18)
                )
            else:
                # Krakenling & Mastery emerald-teal circle (~25..75, 85..135, 65..105)
                bm = (
                    (ag >= 58)
                    & (ag <= 165)
                    & (ar <= 82)
                    & ((ag - ar) >= 22)
                    & ((ag - ab) >= 4)
                )

            # Exclude the fish icon sitting directly above fish_x
            fx_px = int(round(fish_x * (aw - 1)))
            ex_r = max(14, int(aw * 0.042))
            bm_clean = bm.copy()
            bm_clean[:, max(0, fx_px - ex_r) : min(aw, fx_px + ex_r + 1)] = False

            col_b = bm_clean.sum(axis=0).astype(np.int32)
            # Bridge the 4-8px black vertical '!' stroke cutting through the center of the circle!
            col_active = col_b >= max(5, int(bh_s * 0.10))
            col_bridged = NormalWhiteBarDetector._bridge_small_gaps(
                col_active, max_gap=max(6, int(aw * 0.015))
            )
            c_runs = NormalWhiteBarDetector._find_contiguous_runs(col_bridged)

            min_bw = max(14, int(aw * 0.024))
            max_bw = max(48, int(aw * 0.082))
            flank = max(6, int(aw * 0.018))
            best_score = 0.0

            for rs, re in c_runs:
                rw = re - rs + 1
                if rw < min_bw or rw > max_bw:
                    continue
                bval = int(col_b[rs : re + 1].sum())
                # Require solid circular badge area
                min_px = max(110, int(rw * rw * 0.28))
                if bval < min_px:
                    continue

                # Isolation check strictly OUTSIDE the circle's actual edges [rs..re]:
                # rejects wide background water/lava/yellow glow streaks cleanly!
                l0, l1 = max(0, rs - flank - 4), max(0, rs - 4)
                r0, r1 = min(aw, re + 5), min(aw, re + 5 + flank)
                c_dens = float(bval) / max(1, rw * bh_s)
                l_dens = float(col_b[l0:l1].sum()) / max(1, (l1 - l0) * bh_s) if l1 > l0 else 0.0
                r_dens = float(col_b[r0:r1].sum()) / max(1, (r1 - r0) * bh_s) if r1 > r0 else 0.0
                if l_dens > c_dens * 0.42 or r_dens > c_dens * 0.42:
                    continue

                # Symmetry check: both left & right halves of the circle must hold badge color
                mid_x = rs + rw // 2
                left_h = int(col_b[rs:mid_x].sum())
                right_h = int(col_b[mid_x : re + 1].sum())
                if left_h < bval * 0.25 or right_h < bval * 0.25:
                    continue

                # Find vertical bounding box of the badge so '!' check scales to exact circle height!
                sub_bm = bm_clean[:, rs : re + 1]
                row_hits = np.where(sub_bm.any(axis=1))[0]
                if len(row_hits) < max(12, int(rw * 0.45)):
                    continue
                by0, by1 = int(row_hits[0]), int(row_hits[-1])
                circle_h = by1 - by0 + 1
                # Aspect ratio sanity: circular badge has height roughly matching width (0.55..1.55)
                aspect = circle_h / max(1.0, float(rw))
                if aspect < 0.55 or aspect > 1.55:
                    continue

                # Bold black '!' verification right in center 45% of the circle!
                patch = band[by0 : by1 + 1, rs : re + 1]
                plum = (
                    0.299 * patch[:, :, 0].astype(np.float32)
                    + 0.587 * patch[:, :, 1].astype(np.float32)
                    + 0.114 * patch[:, :, 2].astype(np.float32)
                )
                mid_s = plum[:, rw // 4 : max(rw // 4 + 2, (3 * rw) // 4)]
                dark_mask = mid_s < 58.0
                dark_rows = int(dark_mask.any(axis=1).sum())
                dark_px = int(dark_mask.sum())
                if dark_rows >= max(8, int(circle_h * 0.36)) and dark_px >= max(16, int(circle_h * 0.55)):
                    # Prefer strongest, cleanest circular badge
                    sc = float(bval) * (1.0 - abs(1.0 - aspect) * 0.4)
                    if sc > best_score:
                        best_score = sc
                        excl_x = (0.5 * (rs + re)) / max(1.0, float(aw - 1))

        return DetectionResult(
            active=True,
            fish_detected=True,
            bar_detected=True,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
            excl_x=excl_x,
        )


class OlympianGodbreakerDetector(BarDetector):
    """Calibrated & verified unified 2-skin detector for Olympian Godbreaker.

    Verified across 2,025 recorded 1080p gameplay frames:
    - Default skin: Classic black track + white bar + slate-blue fish indicator.
    - Angel's Minigame skin: Light silver-gray track + pure cream-white bar +
      tall warm-tan-bordered pure-white vertical fish pill (immune to green/white
      flashes, winged center emblem, and catch text).
    """

    needs_above_strip: bool = False

    def __init__(self) -> None:
        self._normal = NormalWhiteBarDetector()
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._pending_fish_jump: Optional[float] = None
        self._fish_miss_streak: int = 0
        self._last_skin: Optional[str] = None

    def set_reeling(self, active: bool) -> None:
        self._in_reel = bool(active)
        self._normal.set_reeling(active)

    def reset(self) -> None:
        self._normal.reset()
        self._last_fish_x = None
        self._last_bar_center = None
        self._pending_fish_jump = None
        self._fish_miss_streak = 0
        self._last_skin = None

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return DetectionResult()

        # 1. Fast path: Olympian Godbreaker Default (classic black track + white bar)
        nr = self._normal.detect(frame_rgb)
        min_oly_def_w = 0.025 if self._in_reel else 0.06
        if (
            nr.active
            and nr.fish_detected
            and nr.bar_detected
            and nr.bar_width is not None
            and nr.bar_width >= min_oly_def_w
        ):
            self._last_skin = "default"
            self._last_fish_x = nr.fish_x
            self._last_bar_center = nr.bar_center
            self._fish_miss_streak = 0
            return nr
        if self._in_reel and self._last_skin == "default" and nr.fish_detected:
            self._last_fish_x = nr.fish_x
            return nr

        # 2. Angel's Minigame skin (silver-gray track + pure cream-white bar + warm-bordered white pill)
        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)
        cmax = np.maximum(np.maximum(r, g), b)
        cmin = np.minimum(np.minimum(r, g), b)
        sat = cmax - cmin

        my1, my2 = int(h * 0.28), int(h * 0.84)
        mr, mg, mb, msat = r[my1:my2], g[my1:my2], b[my1:my2], sat[my1:my2]

        # Pure bright cream-white bar interior vs silver-gray track
        bar_m = (mr >= 240) & (mg >= 238) & (mb >= 234) & (msat <= 14)
        silver_m = (
            (mr >= 180)
            & (mr <= 236)
            & (mg >= 178)
            & (mg <= 236)
            & (mb >= 178)
            & (mb <= 238)
            & (msat <= 26)
        )

        # Require both silver track presence AND solid bar presence (kills idle & bright green flashes!)
        if float(silver_m.mean()) < 0.08 or float((bar_m | silver_m).mean()) < 0.45:
            self._fish_miss_streak += 1
            return DetectionResult()

        # Extract player bar (bridge center winged emblem & fish pill gaps)
        bar_cols = bar_m.mean(axis=0) >= 0.40
        bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(10, int(w * 0.115))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
        min_w_oly = max(12, int(w * (0.025 if self._in_reel else 0.08)))
        valid_runs = [run for run in runs if min_w_oly <= (run[1] - run[0] + 1) <= int(w * 0.90)]
        if not valid_runs:
            self._fish_miss_streak += 1
            return DetectionResult()

        best = max(valid_runs, key=lambda run: run[1] - run[0])
        bar_left = best[0] / max(1.0, float(w - 1))
        bar_right = best[1] / max(1.0, float(w - 1))
        bar_width = bar_right - bar_left
        bar_center = 0.5 * (bar_left + bar_right)

        # Detect tall vertical white fish pill flanked by warm tan-gold vertical borders
        white_pill = (r >= 242) & (g >= 242) & (b >= 242) & (sat <= 10)
        warm_rim = (r >= 175) & (g >= 155) & (b <= 212) & ((r - b) >= 16)

        top_h = max(4, int(h * 0.22))
        bot_h = max(4, int(h * 0.22))
        top_w = white_pill[:top_h].mean(axis=0)
        mid_w = white_pill[top_h : h - bot_h].mean(axis=0)
        bot_w = white_pill[h - bot_h :].mean(axis=0)
        rim_col = warm_rim[int(h * 0.20) : int(h * 0.82)].mean(axis=0)

        off1 = max(3, int(w * 0.005))
        off2 = max(7, int(w * 0.014))
        pad = off2 + 1
        rp = np.pad(rim_col, (pad, pad), mode="constant")
        rcs = np.pad(rp, (1, 0)).cumsum()
        idx = np.arange(w) + pad
        l_rim = (rcs[idx - off1 + 1] - rcs[idx - off2]) / float(off2 - off1 + 1)
        r_rim = (rcs[idx + off2 + 1] - rcs[idx + off1]) / float(off2 - off1 + 1)
        both_rims = np.minimum(l_rim, r_rim)

        score = (
            1.4 * np.minimum(top_w, mid_w)
            + 0.8 * bot_w
            + 2.2 * np.minimum(both_rims * 3.0, 1.0)
        )
        margin = max(4, int(w * 0.02))
        score[:margin] = 0.0
        score[-margin:] = 0.0

        if self._last_fish_x is not None and self._fish_miss_streak < 6:
            xs_n = np.linspace(0.0, 1.0, w, dtype=np.float32)
            score = score + 0.45 * np.exp(-0.5 * ((xs_n - self._last_fish_x) / 0.12) ** 2)

        px = int(np.argmax(score))
        if float(mid_w[px]) < 0.62 or (float(top_w[px]) < 0.32 and float(both_rims[px]) < 0.10):
            self._fish_miss_streak += 1
            return DetectionResult(
                active=False,
                fish_detected=False,
                bar_detected=True,
                bar_left=bar_left,
                bar_right=bar_right,
                bar_center=bar_center,
                bar_width=bar_width,
            )

        wl, wr = max(0, px - 4), min(w, px + 5)
        wts = np.maximum(0.0, score[wl:wr])
        wsum = float(wts.sum())
        if wsum > 0:
            cand_fx = (wl + float((np.arange(wr - wl, dtype=np.float32) * wts).sum() / wsum)) / max(
                1.0, float(w - 1)
            )
        else:
            cand_fx = px / max(1.0, float(w - 1))

        # 1-frame jump guard + light smoothing
        if self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) > 0.14:
            if (
                self._pending_fish_jump is not None
                and abs(cand_fx - self._pending_fish_jump) < 0.08
            ):
                fish_x = cand_fx
                self._pending_fish_jump = None
            else:
                self._pending_fish_jump = cand_fx
                fish_x = self._last_fish_x
        elif self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) < 0.08:
            fish_x = 0.78 * cand_fx + 0.22 * self._last_fish_x
            self._pending_fish_jump = None
        else:
            fish_x = cand_fx
            self._pending_fish_jump = None

        if self._last_bar_center is not None and abs(bar_center - self._last_bar_center) < 0.10:
            smooth_c = 0.78 * bar_center + 0.22 * self._last_bar_center
            half_w = bar_width * 0.5
            bar_center = smooth_c
            bar_left = max(0.0, smooth_c - half_w)
            bar_right = min(1.0, smooth_c + half_w)

        self._last_skin = "angel"
        self._last_fish_x = fish_x
        self._last_bar_center = bar_center
        self._fish_miss_streak = 0

        return DetectionResult(
            active=True,
            fish_detected=True,
            bar_detected=True,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=min(1.0, float(score[px]) / 3.0),
        )


class MasterlineDetector(BarDetector):
    """Calibrated & verified unified 2-skin detector for Masterline.

    Verified across 2,000 recorded 1080p gameplay frames:
    - Default skin: Pastel cream-to-ice-cyan gradient player bar + pure white
      vertical fish pill framed by neutral gray borders.
    - Sanctuarium Lucis Seraphim skin: Tall bright neon-gold winged player bar
      (top & bottom gold bands immune to overlapping catch text!) + classic
      slate-blue vertical fish indicator.
    """

    needs_above_strip: bool = False

    def __init__(self) -> None:
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._pending_fish_jump: Optional[float] = None
        self._fish_miss_streak: int = 0
        self._last_skin: Optional[str] = None

    def reset(self) -> None:
        self._last_fish_x = None
        self._last_bar_center = None
        self._pending_fish_jump = None
        self._fish_miss_streak = 0
        self._last_skin = None

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 50:
            return DetectionResult()

        r = frame_rgb[:, :, 0].astype(np.int16)
        g = frame_rgb[:, :, 1].astype(np.int16)
        b = frame_rgb[:, :, 2].astype(np.int16)

        # ------------------------------------------------------------------
        # 1. Sanctuarium Lucis Seraphim (Golden Winged bar + slate-blue fish)
        #    Upper band (0.12H..0.34H) sits strictly ABOVE the thinner golden
        #    honeycomb track, isolating the tall neon-gold player bar cleanly!
        # ------------------------------------------------------------------
        uy1, uy2 = int(h * 0.12), int(h * 0.34)
        ur, ug, ub = r[uy1:uy2], g[uy1:uy2], b[uy1:uy2]
        top_gold = (
            (ur >= 180)
            & (ug >= 160)
            & (ub <= 115)
            & ((ur - ub) >= 100)
            & ((ug - ub) >= 80)
        )

        if float(top_gold.mean()) >= (0.02 if self._in_reel else 0.08):
            f_ok, fx, f_conf = UniversalSkinBarDetector._detect_narrow_slate_fish(frame_rgb)
            if f_ok and fx is not None:
                bar_cols = top_gold.mean(axis=0) >= 0.24
                bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
                    bar_cols, max_gap=max(10, int(w * 0.085))
                )
                runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
                min_w_ml = max(12, int(w * (0.025 if self._in_reel else 0.10)))
                valid_runs = [
                    run for run in runs if min_w_ml <= (run[1] - run[0] + 1) <= int(w * 0.92)
                ]
                if valid_runs:
                    best = max(valid_runs, key=lambda run: run[1] - run[0])
                    bar_left = best[0] / max(1.0, float(w - 1))
                    bar_right = best[1] / max(1.0, float(w - 1))
                    bar_width = bar_right - bar_left
                    bar_center = 0.5 * (bar_left + bar_right)

                    if self._last_bar_center is not None and abs(bar_center - self._last_bar_center) < 0.10:
                        smooth_c = 0.78 * bar_center + 0.22 * self._last_bar_center
                        half_w = bar_width * 0.5
                        bar_center = smooth_c
                        bar_left = max(0.0, smooth_c - half_w)
                        bar_right = min(1.0, smooth_c + half_w)

                    self._last_skin = "lucis"
                    self._last_fish_x = fx
                    self._last_bar_center = bar_center
                    self._fish_miss_streak = 0
                    return DetectionResult(
                        active=True,
                        fish_detected=True,
                        bar_detected=True,
                        fish_x=fx,
                        bar_left=bar_left,
                        bar_right=bar_right,
                        bar_center=bar_center,
                        bar_width=bar_width,
                        fish_confidence=f_conf,
                    )

        # ------------------------------------------------------------------
        # 2. Masterline Default (Pastel Cream-to-Ice-Cyan gradient bar +
        #    pure white vertical fish pill with neutral gray borders)
        # ------------------------------------------------------------------
        my1, my2 = int(h * 0.28), int(h * 0.86)
        mr, mg, mb = r[my1:my2], g[my1:my2], b[my1:my2]
        cmax = np.maximum(np.maximum(mr, mg), mb)
        cmin = np.minimum(np.minimum(mr, mg), mb)

        bar_m = (cmax >= 242) & (mg >= 230) & (cmin >= 182)
        track_m = (cmax >= 165) & (cmax <= 238) & (cmin >= 120) & ((cmax - cmin) <= 65)

        if float(track_m.mean()) < 0.10 or float((bar_m | track_m).mean()) < 0.50:
            self._fish_miss_streak += 1
            return DetectionResult()

        bar_cols = bar_m.mean(axis=0) >= 0.45
        bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(10, int(w * 0.08))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
        min_w_md = max(12, int(w * (0.025 if self._in_reel else 0.10)))
        valid_runs = [run for run in runs if min_w_md <= (run[1] - run[0] + 1) <= int(w * 0.90)]
        if not valid_runs:
            self._fish_miss_streak += 1
            return DetectionResult()

        best = max(valid_runs, key=lambda run: run[1] - run[0])
        bar_left = best[0] / max(1.0, float(w - 1))
        bar_right = best[1] / max(1.0, float(w - 1))
        bar_width = bar_right - bar_left
        bar_center = 0.5 * (bar_left + bar_right)

        fcmax = np.maximum(np.maximum(r, g), b)
        fcmin = np.minimum(np.minimum(r, g), b)
        fsat = fcmax - fcmin

        pure_white = (r >= 248) & (g >= 248) & (b >= 248) & (fsat <= 6)
        gray_rim = (
            (r >= 185)
            & (r <= 232)
            & (g >= 188)
            & (g <= 232)
            & (b >= 188)
            & (b <= 234)
            & (fsat <= 14)
        )

        top_band = pure_white[int(h * 0.08) : int(h * 0.24)].mean(axis=0)
        mid_band = pure_white[int(h * 0.24) : int(h * 0.80)].mean(axis=0)
        bot_band = pure_white[int(h * 0.80) : int(h * 0.96)].mean(axis=0)
        rim_col = gray_rim[int(h * 0.28) : int(h * 0.84)].mean(axis=0)

        off1 = max(3, int(w * 0.005))
        off2 = max(7, int(w * 0.012))
        pad = off2 + 1
        rp = np.pad(rim_col, (pad, pad), mode="constant")
        rcs = np.pad(rp, (1, 0)).cumsum()
        idx = np.arange(w) + pad
        l_rim = (rcs[idx - off1 + 1] - rcs[idx - off2]) / float(off2 - off1 + 1)
        r_rim = (rcs[idx + off2 + 1] - rcs[idx + off1]) / float(off2 - off1 + 1)
        both_rims = np.minimum(l_rim, r_rim)

        score = (
            1.6 * np.minimum(top_band, mid_band)
            + 0.7 * bot_band
            + 2.4 * np.minimum(both_rims * 2.5, 1.0)
        )
        margin = max(4, int(w * 0.02))
        score[:margin] = 0.0
        score[-margin:] = 0.0

        if self._last_fish_x is not None and self._fish_miss_streak < 6:
            xs_n = np.linspace(0.0, 1.0, w, dtype=np.float32)
            score = score + 0.45 * np.exp(-0.5 * ((xs_n - self._last_fish_x) / 0.12) ** 2)

        px = int(np.argmax(score))
        if float(mid_band[px]) < 0.60 or (float(top_band[px]) < 0.30 and float(both_rims[px]) < 0.15):
            self._fish_miss_streak += 1
            return DetectionResult(
                active=False,
                fish_detected=False,
                bar_detected=True,
                bar_left=bar_left,
                bar_right=bar_right,
                bar_center=bar_center,
                bar_width=bar_width,
            )

        wl, wr = max(0, px - 4), min(w, px + 5)
        wts = np.maximum(0.0, score[wl:wr])
        wsum = float(wts.sum())
        if wsum > 0:
            cand_fx = (wl + float((np.arange(wr - wl, dtype=np.float32) * wts).sum() / wsum)) / max(
                1.0, float(w - 1)
            )
        else:
            cand_fx = px / max(1.0, float(w - 1))

        if self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) > 0.14:
            if (
                self._pending_fish_jump is not None
                and abs(cand_fx - self._pending_fish_jump) < 0.08
            ):
                fish_x = cand_fx
                self._pending_fish_jump = None
            else:
                self._pending_fish_jump = cand_fx
                fish_x = self._last_fish_x
        elif self._last_fish_x is not None and abs(cand_fx - self._last_fish_x) < 0.08:
            fish_x = 0.78 * cand_fx + 0.22 * self._last_fish_x
            self._pending_fish_jump = None
        else:
            fish_x = cand_fx
            self._pending_fish_jump = None

        if self._last_bar_center is not None and abs(bar_center - self._last_bar_center) < 0.10:
            smooth_c = 0.78 * bar_center + 0.22 * self._last_bar_center
            half_w = bar_width * 0.5
            bar_center = smooth_c
            bar_left = max(0.0, smooth_c - half_w)
            bar_right = min(1.0, smooth_c + half_w)

        self._last_skin = "default"
        self._last_fish_x = fish_x
        self._last_bar_center = bar_center
        self._fish_miss_streak = 0

        return DetectionResult(
            active=True,
            fish_detected=True,
            bar_detected=True,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=min(1.0, float(score[px]) / 3.0),
        )


class BladeOfGlorpDetector(BarDetector):
    """Dedicated detector for Blade Of Glorp (Default & Mastery).

    Calibrated & verified across 1,100 recorded 1080p frames covering both
    Mastery and Non-Mastery catches, including massive neon yellow-lime and
    purple-green passive laser slashes and passive-proc white-lime flashes.

    - Player bar: solid lime-to-chartreuse horizontal gradient inside the track
      rows (RGB ~[158,217,118] -> [218,252,112]), plus brief bright pastel flash
      frames (~[220,245,175]). Immune to neon slashes & idle text.
    - Fish indicator: crisp 7-9px full-height dark-olive vertical pill
      (~[86,107,60] inside bar) with protruding cap + lime-green fish icon
      directly above the pill (for rock-solid tracking even outside the bar).
    """

    needs_above_strip: bool = True

    def __init__(self) -> None:
        self._last_fish_x: Optional[float] = None
        self._last_bar_center: Optional[float] = None
        self._last_bar_width: Optional[float] = None
        self._fish_miss_streak: int = 0

    def reset(self) -> None:
        self._last_fish_x = None
        self._last_bar_center = None
        self._last_bar_width = None
        self._fish_miss_streak = 0

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 60:
            return DetectionResult()

        # Track vertical band inside the live ROI (~34%..90% of ROI height)
        ty1 = max(0, int(h * 0.34))
        ty2 = min(h, max(ty1 + 6, int(h * 0.90)))
        band = frame_rgb[ty1:ty2]
        r = band[:, :, 0].astype(np.int16)
        g = band[:, :, 1].astype(np.int16)
        b = band[:, :, 2].astype(np.int16)

        # ------------------------------------------------------------------
        # 1. Detect solid lime-chartreuse player bar (rejects neon slashes!)
        # ------------------------------------------------------------------
        lime_std = (
            (g >= 195)
            & (r >= 135) & (r <= 238)
            & (b >= 78) & (b <= 155)
            & ((g - r) >= 16)
            & ((r - b) >= 22)
        )
        # Brief passive-proc bright pastel-lime flash (~2 frames)
        lime_flash = (
            (g >= 232)
            & (r >= 192) & (r <= 238)
            & (b >= 145) & (b <= 218)
            & ((g - r) >= 12)
            & ((r - b) >= 14)
        )
        lime_mask = lime_std | lime_flash
        col_lime = lime_mask.mean(axis=0)

        bar_col_mask = col_lime >= 0.45
        # Bridge narrow internal fish pill (~7-10px) and arrow overlays
        gap_bridge = max(14, int(w * 0.026))
        bridged = NormalWhiteBarDetector._bridge_small_gaps(bar_col_mask, gap_bridge)
        runs = NormalWhiteBarDetector._find_contiguous_runs(bridged)

        min_w_px = max(14, int(w * 0.025)) if self._in_reel else max(36, int(w * 0.07))
        max_w_px = int(w * 0.88)
        best_run: Optional[Tuple[int, int]] = None
        best_score = -1.0
        for rs, re in runs:
            rw = re - rs + 1
            if rw < min_w_px or rw > max_w_px:
                continue
            # Solid rectangular bar has very high vertical fill across its width;
            # during REELING shrink debuffs, a 7-10px fish pill covers more of the bar.
            fill = float(np.percentile(col_lime[rs : re + 1], 70))
            if fill < (0.58 if self._in_reel else 0.72):
                continue
            mean_fill = float(col_lime[rs : re + 1].mean())
            if mean_fill < (0.40 if self._in_reel else 0.62):
                continue
            sc = rw * mean_fill
            if sc > best_score:
                best_score = sc
                best_run = (rs, re)

        if best_run is None:
            self._fish_miss_streak += 1
            return DetectionResult()

        bl, br = best_run
        bar_left = bl / float(w - 1)
        bar_right = br / float(w - 1)
        bar_center = 0.5 * (bar_left + bar_right)
        bar_width = max(0.05, bar_right - bar_left)

        # ------------------------------------------------------------------
        # 2. Detect fish vertical pill:
        #    Stage A: full-height vertical pill cutting cleanly through bar.
        #    Covers ALL 3 Blade Of Glorp pill states:
        #      - Standard dark-olive pill (~RGB 86,107,60)
        #      - Passive slash jet-black pill (~RGB 0,0,0)
        #      - Passive stun bright-white pill (~RGB 245,245,245)
        #    Checking top+bottom bar rows cleanly avoids mid-row <- / -> arrows!
        # ------------------------------------------------------------------
        fish_x: Optional[float] = None
        fish_conf = 0.0

        pill_dark = (
            (~lime_mask)
            & (r <= 145)
            & (g <= 165)
            & (b <= 125)
        )
        # Bright-white stun pill has neutral RGB (low G-B), unlike lime bar (G-B >= 75)
        pill_white = (
            (~lime_mask)
            & (r >= 195)
            & (g >= 195)
            & (b >= 190)
            & ((g - b) <= 38)
            & ((r - b) <= 38)
        )
        pill_mask = pill_dark | pill_white

        # Evaluate full-bar coverage AND arrow-free outer rows (top 32% + bottom 32%)
        bh = pill_mask.shape[0]
        outer_h = max(3, int(bh * 0.32))
        col_pill_full = pill_mask.mean(axis=0)
        col_pill_outer = 0.5 * (
            pill_mask[:outer_h].mean(axis=0) + pill_mask[-outer_h:].mean(axis=0)
        )
        col_pill = np.minimum(col_pill_full, col_pill_outer)

        in_slice = col_pill[bl : br + 1]
        in_mask = in_slice >= 0.62
        in_runs = NormalWhiteBarDetector._find_contiguous_runs(in_mask)

        # Collect valid narrow pill runs (width 2..16 px at 1080p, scaled by w)
        max_pill_w = max(14, int(w * 0.022))
        candidates: list[Tuple[float, float]] = []
        for ps, pe in in_runs:
            pw = pe - ps + 1
            if 2 <= pw <= max_pill_w:
                cx_px = bl + 0.5 * (ps + pe)
                cx_norm = cx_px / float(w - 1)
                strength = float(in_slice[ps : pe + 1].mean())
                candidates.append((cx_norm, strength))

        if candidates:
            if len(candidates) == 1 or self._last_fish_x is None:
                best_c = max(candidates, key=lambda c: c[1])
            else:
                best_c = max(
                    candidates,
                    key=lambda c: c[1] - 0.5 * abs(c[0] - self._last_fish_x),
                )
            fish_x, fish_conf = best_c[0], min(1.0, best_c[1])

        # ------------------------------------------------------------------
        #    Stage B: fish OUTSIDE the lime bar (on dark track, e.g. Anti-Perfect
        #    or fast jump) -> detect protruding pill cap + lime fish icon above!
        # ------------------------------------------------------------------
        if fish_x is None:
            # Combine bottom of above_strip (if available) with top 30% of ROI
            top_roi = frame_rgb[: max(6, int(h * 0.30))]
            if above_strip_rgb is not None and above_strip_rgb.shape[1] == w:
                ab_h = min(above_strip_rgb.shape[0], max(12, int(h * 0.35)))
                icon_band = np.concatenate([above_strip_rgb[-ab_h:], top_roi], axis=0)
            else:
                icon_band = top_roi

            ir = icon_band[:, :, 0].astype(np.int16)
            ig = icon_band[:, :, 1].astype(np.int16)
            ib = icon_band[:, :, 2].astype(np.int16)
            # Pastel lime fish icon silhouette perched right above the pill
            icon_mask = (
                (ig >= 135)
                & (ir >= 90) & (ir <= 218)
                & (ib >= 60) & (ib <= 165)
                & ((ig - ir) >= 14)
                & ((ig - ib) >= 22)
            )
            ic_col = icon_mask.sum(axis=0).astype(np.float32)

            # Protruding pill top cap in rows ~19%..30% of ROI height (dark OR white stun!)
            cap_y1 = max(0, int(h * 0.19))
            cap_y2 = max(cap_y1 + 2, int(h * 0.30))
            cap = frame_rgb[cap_y1:cap_y2]
            cr = cap[:, :, 0].astype(np.int16)
            cg = cap[:, :, 1].astype(np.int16)
            cb = cap[:, :, 2].astype(np.int16)
            cap_dark = (
                ((cr <= 88) & (cg <= 102) & (cb <= 88))
                | ((cr >= 200) & (cg >= 200) & (cb >= 195) & ((cg - cb) <= 35))
            ).mean(axis=0).astype(np.float32)

            win = max(11, int(w * 0.024))
            cs_ic = np.pad(ic_col, (win // 2, win - 1 - win // 2), mode="constant")
            cs_ic = np.pad(cs_ic, (1, 0)).cumsum()
            ic_win = cs_ic[win:] - cs_ic[:-win]

            # Narrow 5px box filter on protruding cap
            k5 = 5
            p_cap = np.pad(cap_dark, (2, 2), mode="constant")
            cap_s = np.convolve(p_cap, np.ones(k5, dtype=np.float32) / k5, mode="valid")

            # Score columns strictly OUTSIDE the inner lime bar (prevents false lock
            # onto the bar's own bright-lime glow above its right edge!)
            combined = ic_win * (0.45 + 0.85 * cap_s)
            pad_in = max(6, int(w * 0.012))
            if (br - bl) > 2 * pad_in:
                combined[bl + pad_in : br - pad_in + 1] = 0.0
            # Ignore far 1.5% border margins
            em = max(4, int(w * 0.015))
            combined[:em] = 0.0
            combined[-em:] = 0.0

            best_x = int(np.argmax(combined))
            min_icon_sum = max(35.0, float(icon_band.shape[0]) * 1.8)
            if float(ic_win[best_x]) >= min_icon_sum:
                # If protruding cap sits right under the tilted fish icon (offset ~-6px),
                # refine to the exact cap center for sub-pixel precision!
                search_l = max(em, best_x - max(10, int(w * 0.018)))
                search_r = min(w - em, best_x + max(6, int(w * 0.010)))
                cap_sub = cap_s[search_l : search_r + 1]
                if len(cap_sub) and float(cap_sub.max()) >= 0.55:
                    refined_x = search_l + int(np.argmax(cap_sub))
                    fish_x = refined_x / float(w - 1)
                else:
                    # Tilted 45-deg fish icon leans ~0.8% right of the vertical pill
                    fish_x = max(0.0, min(1.0, best_x / float(w - 1) - 0.008))
                fish_conf = min(0.95, float(ic_win[best_x]) / (min_icon_sum * 3.0))

        if fish_x is None:
            self._fish_miss_streak += 1
            if self._last_fish_x is not None and self._fish_miss_streak <= 4:
                return DetectionResult(
                    active=True,
                    fish_detected=False,
                    bar_detected=True,
                    fish_x=self._last_fish_x,
                    bar_left=bar_left,
                    bar_right=bar_right,
                    bar_center=bar_center,
                    bar_width=bar_width,
                    fish_confidence=0.25,
                )
            return DetectionResult(
                active=True,
                fish_detected=False,
                bar_detected=True,
                bar_left=bar_left,
                bar_right=bar_right,
                bar_center=bar_center,
                bar_width=bar_width,
            )

        self._last_fish_x = fish_x
        self._last_bar_center = bar_center
        self._last_bar_width = bar_width
        self._fish_miss_streak = 0

        return DetectionResult(
            active=True,
            fish_detected=True,
            bar_detected=True,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
        )


class LullabyDetector(BarDetector):
    """Modular polar-arch metronome detector for Lullaby rod (all Compositions & skins).

    Calibrated on Lullaby [Nameless Illuminator] (Resistant Composition, 761 frames +
    full-arch 1080p capture), and architected generically for ALL Lullaby Composition
    modes (1 box, 2 boxes, 3 boxes at 9/12/3 o'clock, or any custom box angles):

    - Captures the full 180-deg semi-circular clock dial directly above the track ROI
      in a single BitBlt (`above_strip_width_ratio = 0.27`).
    - Dynamically discovers EVERY bright target box along the jet-black semi-circular
      arch (`R_in = 0.1716*W .. R_out = 0.2061*W`, center `(0.500*W, 0.526*H)`).
    - Tracks the sweeping clock needle angle (0=9h, 90=12h, 180=3h) via vivid
      coral-orange spear color + bright-on-black arch contrast, estimates smooth angular
      velocity, and applies ~28ms lead compensation so clicks land dead-center!
    - Also tracks the warm peach-cream player bar (up to 100% Control width!) and
      pinkish-coral fish indicator pill so hybrid bar-tracking works even on narrower bars.
    """

    needs_above_strip: bool = True
    above_strip_height_ratio: float = 3.10
    above_strip_width_ratio: float = 0.27

    _ANGLES_DEG = np.linspace(2.0, 178.0, 177, dtype=np.float32)

    def __init__(self) -> None:
        self._cache_key: Optional[Tuple[int, int, int]] = None
        self._arch_x: Optional[np.ndarray] = None
        self._arch_y: Optional[np.ndarray] = None
        self._arch_valid: Optional[np.ndarray] = None
        self._mid_x: Optional[np.ndarray] = None
        self._mid_y: Optional[np.ndarray] = None
        self._mid_valid: Optional[np.ndarray] = None
        self._far_x: Optional[np.ndarray] = None
        self._far_y: Optional[np.ndarray] = None
        self._far_valid: Optional[np.ndarray] = None

        self._box_ema: Optional[np.ndarray] = None
        self._arch_lum_base: Optional[np.ndarray] = None
        self._prev_angle: Optional[float] = None
        self._prev_angle_t: Optional[float] = None
        self._omega_dps: float = 0.0  # angular velocity in deg/sec
        self._moved_t: Optional[float] = None
        self._lost_t: float = 0.0
        self._still_t: float = 0.0
        self._last_fish_x: Optional[float] = None

    def reset(self) -> None:
        self._box_ema = None
        self._arch_lum_base = None
        self._prev_angle = None
        self._prev_angle_t = None
        self._omega_dps = 0.0
        self._moved_t = None
        self._lost_t = 0.0
        self._still_t = 0.0
        self._last_fish_x = None

    @staticmethod
    def _ring_highpass(sig: np.ndarray, inner: int = 5, outer: int = 16) -> np.ndarray:
        """O(N) 2-sided flanking-mean subtraction: kills wide halos/sky, keeps sharp 3-5 deg needle."""
        n = len(sig)
        pad = np.pad(sig, outer, mode="edge")
        cs = np.concatenate(([0.0], np.cumsum(pad, dtype=np.float64)))
        idx = np.arange(outer, outer + n)
        # Left flank [idx - outer .. idx - inner) + Right flank (idx + inner .. idx + outer]
        l_sum = cs[idx - inner] - cs[idx - outer]
        r_sum = cs[idx + outer + 1] - cs[idx + inner + 1]
        bg = (l_sum + r_sum) / float(2 * (outer - inner))
        return np.maximum(0.0, sig - bg.astype(np.float32))

    @staticmethod
    def _spear_band_score(
        comb_rgb: np.ndarray,
        gx: np.ndarray,
        gy: np.ndarray,
        gv: np.ndarray,
    ) -> np.ndarray:
        """Peak coral-orange spear signal per angle across a radial band."""
        p = comb_rgb[gy, gx].astype(np.float32)
        pr, pg, pb = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        warm = np.clip((pr - pb) - 25.0, 0.0, 180.0) * np.clip((pr - 160.0) / 60.0, 0.0, 1.0)
        rg_ok = np.where((pr >= pg - 5.0) & (pg >= pb - 5.0), 1.0, 0.2)
        return (warm * rg_ok * gv).max(axis=1)

    def _ensure_polar_grid(self, comb_h: int, above_h: int, roi_h: int, w: int) -> None:
        key = (comb_h, above_h, w)
        if self._cache_key == key:
            return
        self._cache_key = key

        cx = w * 0.5003
        cy = float(above_h) + roi_h * 0.526
        r_in = w * 0.1716
        r_out = w * 0.2061

        th = np.deg2rad(self._ANGLES_DEG)[:, None]  # (A, 1)
        ca = -np.cos(th)
        sa = np.sin(th)

        def _make_ring(r_vals: np.ndarray, max_y_lim: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
            rx_g = np.round(cx + ca * r_vals[None, :]).astype(np.int32)
            ry_g = np.round(cy - sa * r_vals[None, :]).astype(np.int32)
            val = (rx_g >= 0) & (rx_g < w) & (ry_g >= 0) & (ry_g <= max_y_lim)
            return np.clip(rx_g, 0, w - 1), np.clip(ry_g, 0, comb_h - 1), val

        # 1. Arch track sampling grid (strictly inside black arch ring R_in..R_out, above peach bar)
        arch_max_y = max(0, above_h - 4)
        arch_rs = np.linspace(r_in + max(3.0, w * 0.005), r_out - max(3.0, w * 0.005), 7, dtype=np.float32)
        self._arch_x, self._arch_y, self._arch_valid = _make_ring(arch_rs, arch_max_y)

        # 2. Outer spear shaft & tip bands (STRICTLY above peach bar so warm bar never mimics needle!)
        mid_rs = np.linspace(r_out + 4.0, r_out + w * 0.024, 6, dtype=np.float32)
        far_rs = np.linspace(r_out + w * 0.022, r_out + w * 0.048, 6, dtype=np.float32)
        self._mid_x, self._mid_y, self._mid_valid = _make_ring(mid_rs, arch_max_y)
        self._far_x, self._far_y, self._far_valid = _make_ring(far_rs, arch_max_y)

    def detect(
        self,
        frame_rgb: np.ndarray,
        above_strip_rgb: Optional[np.ndarray] = None,
    ) -> DetectionResult:
        h, w, _ = frame_rgb.shape
        if h < 12 or w < 60:
            return DetectionResult()

        # ------------------------------------------------------------------
        # 1. Detect Lullaby warm peach-cream player bar (can be up to 100% W!)
        # ------------------------------------------------------------------
        ty1 = max(0, int(h * 0.24))
        ty2 = min(h, max(ty1 + 6, int(h * 0.84)))
        band = frame_rgb[ty1:ty2]
        r = band[:, :, 0].astype(np.int16)
        g = band[:, :, 1].astype(np.int16)
        b = band[:, :, 2].astype(np.int16)

        # Warm peach-cream bar interior (~RGB 250, 215, 165) — also tolerant to
        # slightly cooler/warmer Lullaby skins (bright high-R warm bar)
        peach_mask = (
            (r >= 215)
            & (g >= 170)
            & (b >= 115)
            & ((r - b) >= 18)
            & ((g - b) >= 10)
            & ((r - g) <= 55)
        )
        col_peach = peach_mask.mean(axis=0)
        bar_cols = col_peach >= 0.45
        # Bridge center crossed-spears emblem & vertical fish pill cleanly
        bar_cols = NormalWhiteBarDetector._bridge_small_gaps(
            bar_cols, max_gap=max(16, int(w * 0.085))
        )
        runs = NormalWhiteBarDetector._find_contiguous_runs(bar_cols)
        min_w_px = max(14, int(w * 0.025)) if self._in_reel else max(36, int(w * 0.08))
        valid_runs = [
            run
            for run in runs
            if (run[1] - run[0] + 1) >= min_w_px
            and float(np.percentile(col_peach[run[0] : run[1] + 1], 70)) >= (0.58 if self._in_reel else 0.70)
        ]
        if not valid_runs:
            return DetectionResult()

        best_run = max(valid_runs, key=lambda run: run[1] - run[0])
        bl, br = best_run
        bar_left = bl / float(w - 1)
        bar_right = br / float(w - 1)
        bar_center = 0.5 * (bar_left + bar_right)
        bar_width = max(0.06, bar_right - bar_left)

        # ------------------------------------------------------------------
        # 2. Detect pinkish-coral vertical fish indicator pill inside/outside bar
        # ------------------------------------------------------------------
        # Fish pill has stronger R-G (>=34) & warm coral-pink hue distinct from peach bar
        fr = frame_rgb[:, :, 0].astype(np.int16)
        fg = frame_rgb[:, :, 1].astype(np.int16)
        fb = frame_rgb[:, :, 2].astype(np.int16)
        fish_m = (
            (fr >= 205)
            & (fg >= 105) & (fg <= 198)
            & (fb >= 95) & (fb <= 195)
            & ((fr - fg) >= 34)
            & ((fr - fb) >= 40)
        )
        col_fish = fish_m[max(0, int(h * 0.12)) : min(h, int(h * 0.92))].mean(axis=0).astype(np.float32)
        if w >= 5:
            sm_f = 0.25 * np.roll(col_fish, 1) + 0.50 * col_fish + 0.25 * np.roll(col_fish, -1)
        else:
            sm_f = col_fish
        em = max(4, int(w * 0.015))
        sm_f[:em] = 0.0
        sm_f[-em:] = 0.0
        fpx = int(np.argmax(sm_f))
        fish_x: Optional[float] = None
        fish_detected = False
        fish_conf = 0.0
        if float(sm_f[fpx]) >= 0.35:
            fish_x = fpx / float(w - 1)
            fish_detected = True
            fish_conf = min(1.0, float(sm_f[fpx]) / 0.70)
            self._last_fish_x = fish_x
        elif self._last_fish_x is not None:
            fish_x = self._last_fish_x
            fish_detected = True
            fish_conf = 0.25
        else:
            # On 95-100% wide Lullaby bars, keep center fallback so REELING enters cleanly
            fish_x = bar_center
            fish_detected = True
            fish_conf = 0.30

        # ------------------------------------------------------------------
        # 3. Polar 180-deg Semi-Circular Clock Dial + Target Boxes + Needle
        # ------------------------------------------------------------------
        metronome_active = False
        needle_deg: Optional[float] = None
        in_zone = False
        zone_id: Optional[int] = None
        box_count = 0

        if above_strip_rgb is not None and above_strip_rgb.shape[0] >= 24 and above_strip_rgb.shape[1] == w:
            above_h = above_strip_rgb.shape[0]
            # Zero-copy! All polar rings stay strictly inside above_strip_rgb (y <= above_h - 4)
            comb_rgb = above_strip_rgb
            self._ensure_polar_grid(above_h, above_h, h, w)

            # A) Sample the black circular arch ring (R_in..R_out)
            a_rgb = comb_rgb[self._arch_y, self._arch_x].astype(np.float32)  # (A, 9, 3)
            a_val = self._arch_valid
            a_val_cnt = np.maximum(1.0, a_val.sum(axis=1).astype(np.float32))
            a_lum_px = a_rgb.mean(axis=2)  # (A, 9)
            a_lum = np.where(a_val, a_lum_px, 0.0).sum(axis=1) / a_val_cnt

            # Verify genuine black semi-circular arch is present (kills ALL idle FPs!)
            arch_valid_angles = a_val.any(axis=1)
            if arch_valid_angles.any():
                dark_arch_frac = float((a_lum[arch_valid_angles] <= 32.0).mean())
            else:
                dark_arch_frac = 0.0

            if dark_arch_frac >= 0.20:
                metronome_active = True

                # B) Radial-Continuity High-Pass Spear Tracker + Kinematic Tracking Gate!
                # Run needle tracking FIRST so we can mask out the needle's bright white core
                # before updating stationary target boxes (prevents slow needle turnarounds
                # or frame-1 needle positions from ever creating a fake target box!).
                sm = self._ring_highpass(
                    self._spear_band_score(comb_rgb, self._mid_x, self._mid_y, self._mid_valid)
                )
                sf = self._ring_highpass(
                    self._spear_band_score(comb_rgb, self._far_x, self._far_y, self._far_valid)
                )
                sa_s = self._ring_highpass(
                    self._spear_band_score(comb_rgb, self._arch_x, self._arch_y, self._arch_valid)
                )
                cont = np.sqrt(sm * sf) + 0.50 * np.sqrt(sa_s * sm)

                # Skin-agnostic fallback: any non-orange bright needle crossing empty black arch
                prev_box_mask = (
                    (self._box_ema >= 0.44) & arch_valid_angles
                    if self._box_ema is not None and self._box_ema.shape == a_lum.shape
                    else np.zeros_like(arch_valid_angles)
                )
                arch_needle = np.where(
                    (~prev_box_mask) & arch_valid_angles,
                    np.maximum(0.0, a_lum - 35.0) * 0.25,
                    0.0,
                )
                n_score = cont + self._ring_highpass(arch_needle, inner=4, outer=12)

                now_t = float(time.perf_counter())
                dt_a = (now_t - self._prev_angle_t) if self._prev_angle_t is not None else 0.05
                # Guard tight-loop offline replay where dt_a < 4ms
                eff_dt = max(0.010, min(0.18, dt_a)) if dt_a >= 0.004 else 0.060

                best_ai: Optional[int] = None
                if self._prev_angle is not None and self._lost_t < 0.25:
                    pred_now = max(2.0, min(178.0, self._prev_angle + self._omega_dps * min(eff_dt, 0.10)))
                    gate = max(38.0, 720.0 * eff_dt)
                    g_mask = np.abs(self._ANGLES_DEG - pred_now) <= gate
                    gated = np.where(g_mask, n_score, 0.0)
                    cand_i = int(np.argmax(gated))
                    if float(gated[cand_i]) >= 26.0:
                        best_ai = cand_i
                        self._lost_t = 0.0
                    else:
                        # Needle likely hugging 0..3 or 177..180 horizontal endpoint turnaround
                        self._lost_t += eff_dt
                        needle_deg = float(pred_now)

                if best_ai is None and needle_deg is None:
                    cand_i = int(np.argmax(n_score))
                    if float(n_score[cand_i]) >= 30.0:
                        best_ai = cand_i
                        self._lost_t = 0.0

                if best_ai is not None:
                    # Sub-degree weighted centroid around sharp peak
                    wl = max(0, best_ai - 3)
                    wr = min(len(n_score), best_ai + 4)
                    wts = np.maximum(0.0, n_score[wl:wr] - 8.0)
                    wsum = float(wts.sum())
                    if wsum > 0.0:
                        needle_deg = float((self._ANGLES_DEG[wl:wr] * wts).sum() / wsum)
                    else:
                        needle_deg = float(self._ANGLES_DEG[best_ai])

                    if self._prev_angle is not None and self._prev_angle_t is not None:
                        delta_a = abs(needle_deg - self._prev_angle)
                        # Anti-static-lock: a live metronome needle NEVER freezes in place
                        # for > 180ms; if stuck on a static decoration, release lock cleanly!
                        if delta_a < 1.2:
                            self._still_t += eff_dt
                            if self._still_t >= 0.18:
                                self._lost_t = 1.0
                                self._still_t = 0.0
                        else:
                            self._still_t = 0.0
                        if 0.006 <= dt_a <= 0.18 and delta_a >= 0.3:
                            # [Dexterity] time since the angle last CHANGED: the bot sees each game
                            # frame twice or more, and one loop's dt doubled the speed
                            dt_w = max(dt_a, now_t - (self._moved_t or self._prev_angle_t))
                            inst_w = max(-520.0, min(520.0, (needle_deg - self._prev_angle) / dt_w))
                            self._omega_dps = 0.50 * self._omega_dps + 0.50 * inst_w
                        elif dt_a > 0.18:
                            self._omega_dps = 0.0
                    if self._prev_angle is None or abs(needle_deg - self._prev_angle) >= 0.3:
                        self._moved_t = now_t
                    self._prev_angle = needle_deg
                    self._prev_angle_t = now_t

                # C) Detect stationary bright target boxes/arcs along the 180-deg arch!
                # Supports ANY Composition: 1 box (Strengthening Melody), 3 boxes (Resistant),
                # 90-deg half-arch (Quickening Symphony), 5 boxes, or switching layouts.
                # Mask out BOTH warm-orange pixels AND +-9 deg around the live needle so the
                # needle's bright white core NEVER creates a fake box during slow turnarounds!
                ar, ag, ab = a_rgb[:, :, 0], a_rgb[:, :, 1], a_rgb[:, :, 2]
                is_warm_needle_px = (ar >= 175.0) & ((ar - ab) >= 42.0)
                non_needle_bright = np.where(a_val & (~is_warm_needle_px) & (a_lum_px >= 82.0), 1.0, 0.0)
                box_inst = non_needle_bright.sum(axis=1) / a_val_cnt

                near_needle = (
                    (np.abs(self._ANGLES_DEG - needle_deg) <= 8.5)
                    if needle_deg is not None
                    else np.zeros_like(arch_valid_angles)
                )

                if self._box_ema is None or self._box_ema.shape != box_inst.shape:
                    # Frame 1: initialize outside needle (0.55x so persistent boxes lock by
                    # frame 2 while single-frame flashes cannot linger!)
                    self._box_ema = np.where(near_needle, 0.0, 0.55 * box_inst).astype(np.float32)
                else:
                    # Freeze EMA inside +-8.5 deg of needle so needle neither creates fake boxes
                    # nor erodes real boxes; outside needle, decay swiftly (0.35) so transient
                    # white particles/flashes or switching zones clear within 2 frames!
                    updated = np.where(
                        box_inst >= self._box_ema,
                        0.32 * box_inst + 0.68 * self._box_ema,
                        0.35 * box_inst + 0.65 * self._box_ema,
                    )
                    self._box_ema = np.where(near_needle, self._box_ema, updated)

                # Track running dimmed luminance baseline per angle to detect built-in
                # Lullaby zone-glow (+45..+55 luminance when needle is physically inside a zone)
                if self._arch_lum_base is None or self._arch_lum_base.shape != a_lum.shape:
                    self._arch_lum_base = a_lum.copy()
                else:
                    self._arch_lum_base = np.where(
                        a_lum < self._arch_lum_base,
                        0.28 * a_lum + 0.72 * self._arch_lum_base,
                        0.015 * a_lum + 0.985 * self._arch_lum_base,
                    )

                # Any bright segment >= 6 degrees wide on the black arch is a target zone
                box_mask = (self._box_ema >= 0.44) & arch_valid_angles
                # Bridge gap cleanly where the +-8.5 deg needle mask bisects a box on frame 1!
                box_mask = NormalWhiteBarDetector._bridge_small_gaps(box_mask, max_gap=18)
                b_runs = NormalWhiteBarDetector._find_contiguous_runs(box_mask)
                boxes: list[Tuple[float, float]] = []
                for bs_i, be_i in b_runs:
                    if (be_i - bs_i + 1) >= 6:
                        bs_d = float(self._ANGLES_DEG[bs_i])
                        be_d = float(self._ANGLES_DEG[be_i])
                        # Endpoint extension: zones reaching the horizontal wall (e.g.
                        # Quickening Symphony 0..90 deg or Resistant 9h/3h boxes) continue
                        # all the way to 0/180 deg behind the top rim of the peach bar!
                        if bs_d <= 17.0:
                            bs_d = 0.0
                        if be_d >= 163.0:
                            be_d = 180.0
                        boxes.append((bs_d, be_d))
                box_count = len(boxes)

                if needle_deg is not None:
                    # Predict 22ms ahead for narrow boxes; use actual angle for wide arcs
                    # (wide arcs like Quickening Symphony 0..90 deg have ~350ms dwell so
                    # using actual angle guarantees ZERO early off-beat clicks at the border!)
                    pred_deg = max(0.0, min(180.0, needle_deg + self._omega_dps * 0.022))
                    for bs_d, be_d in boxes:
                        bw_d = be_d - bs_d
                        if bw_d >= 35.0:
                            lo_d = 0.0 if bs_d <= 0.5 else (bs_d + 6.0)
                            hi_d = 180.0 if be_d >= 179.5 else (be_d - 6.0)
                            if lo_d <= needle_deg <= hi_d:
                                in_zone = True
                                zone_id = int(round(0.5 * (bs_d + be_d) / 12.0))
                                break
                        else:
                            open_pad = min(2.0, bw_d * 0.12)
                            lo_d = 0.0 if bs_d <= 0.5 else (bs_d + open_pad)
                            hi_d = 180.0 if be_d >= 179.5 else (be_d - open_pad)
                            # Require actual needle within 8 deg of box so omega spikes never misfire
                            if (lo_d <= pred_deg <= hi_d) and ((bs_d - 8.0) <= needle_deg <= (be_d + 8.0)):
                                in_zone = True
                                zone_id = int(round(0.5 * (bs_d + be_d) / 12.0))
                                break

                    # Self-calibrating zone-glow safety: if needle was momentarily occluded at
                    # an extreme horizontal wall (<6 deg or >174 deg) while a wall-touching
                    # zone is actively glowing +24 lum brighter than its dimmed baseline,
                    # preserve in_zone so controller never unlatches mid-turnaround!
                    if not in_zone and self._lost_t > 0.0:
                        for bs_d, be_d in boxes:
                            if (bs_d <= 0.5 and needle_deg <= 24.0) or (be_d >= 179.5 and needle_deg >= 156.0):
                                z_m = (self._ANGLES_DEG >= max(16.0, bs_d)) & (self._ANGLES_DEG <= min(164.0, be_d)) & arch_valid_angles
                                if z_m.any() and float((a_lum[z_m] - self._arch_lum_base[z_m]).mean()) >= 24.0:
                                    in_zone = True
                                    zone_id = int(round(0.5 * (bs_d + be_d) / 12.0))
                                    break
            else:
                # No black arch visible -> reject idle false positive!
                return DetectionResult()

        return DetectionResult(
            active=True,
            fish_detected=fish_detected,
            bar_detected=True,
            fish_x=fish_x,
            bar_left=bar_left,
            bar_right=bar_right,
            bar_center=bar_center,
            bar_width=bar_width,
            fish_confidence=fish_conf,
            metronome_active=metronome_active,
            metronome_angle=needle_deg,
            metronome_in_zone=in_zone,
            metronome_zone_id=zone_id,
            metronome_box_count=box_count,
        )


def create_detector(mode: str = "normal_white") -> BarDetector:
    """Factory for bar detectors (normal, verified rod profiles, or universal)."""
    if mode == "normal_white":
        return NormalWhiteBarDetector()
    if mode == "astraeus_serenade":
        return AstraeusSerenadeDetector()
    if mode == "halibut_harpoon":
        return HalibutHarpoonDetector()
    if mode == "olympian_godbreaker":
        return OlympianGodbreakerDetector()
    if mode == "masterline":
        return MasterlineDetector()
    if mode == "blade_of_glorp":
        return BladeOfGlorpDetector()
    if mode == "lullaby":
        return LullabyDetector()
    if mode in ("olympian", "halibut", "angel_gold", "skeleton_bone", "nova_guitar", "paradise"):
        return ColorProfileBarDetector(mode)
    if mode == "universal_skin":
        return UniversalSkinBarDetector()
    return NormalWhiteBarDetector()


def detect_halibut_exclamation(
    above_strip_rgb: np.ndarray,
    fish_x: Optional[float] = None,
) -> Optional[float]:
    """Detect the Halibut Harpoon golden (!) badge directly above the track bar.

    Returns normalized X position (0.0..1.0) if a (!) badge is present, else None.
    Excludes the fish icon sitting directly above `fish_x`.
    """
    h, w, _ = above_strip_rgb.shape
    if h < 12 or w < 60:
        return None

    r = above_strip_rgb[:, :, 0].astype(np.int16)
    g = above_strip_rgb[:, :, 1].astype(np.int16)
    b = above_strip_rgb[:, :, 2].astype(np.int16)

    # Round gold-tan (!) badge color (catches both full-brightness and fade-in frames)
    gold = (
        (r >= 115) & (r <= 248)
        & (g >= 102) & (g <= 235)
        & (b >= 45) & (b <= 158)
        & ((r - b) >= 28)
        & ((g - b) >= 20)
    )
    col_gold = gold.sum(axis=0).astype(np.int32)

    # Mask out the fish icon directly above fish_x (within +-5.5% of track width)
    if fish_x is not None:
        fx_px = int(round(fish_x * (w - 1)))
        ex_r = max(8, int(w * 0.055))
        col_gold[max(0, fx_px - ex_r) : min(w, fx_px + ex_r + 1)] = 0

    win = max(8, int(w * 0.036))
    if win >= w:
        return None
    cs = np.pad(col_gold, (1, 0)).cumsum()
    sums = cs[win:] - cs[:-win]

    # Minimum gold pixel area scales with strip resolution
    min_gold = max(45, int((h * win) * 0.14))
    best_idx = int(np.argmax(sums))
    if int(sums[best_idx]) < min_gold:
        return None
    # [Dexterity] a badge stands alone: sand / lava / gold light is just as gold beside it
    off = win + win // 2
    beside = [int(sums[i]) for i in (best_idx - off, best_idx + off) if 0 <= i < len(sums)]
    if beside and max(beside) > 0.7 * int(sums[best_idx]):
        return None

    # Verify a dark exclamation mark '!' exists near the horizontal center of the gold badge
    patch = above_strip_rgb[:, best_idx : best_idx + win]
    p_lum = (
        0.299 * patch[:, :, 0].astype(np.float32)
        + 0.587 * patch[:, :, 1].astype(np.float32)
        + 0.114 * patch[:, :, 2].astype(np.float32)
    )
    mid_slice = p_lum[:, win // 4 : (3 * win) // 4]
    if int((mid_slice < 85.0).sum()) < max(8, int(h * 0.25)):
        return None

    cx = (best_idx + win * 0.5) / max(1.0, float(w - 1))
    return float(max(0.0, min(1.0, cx)))


def _ringed_shake(frame, r, g, b, x1: int, y1: int) -> Optional[Tuple[int, int]]:
    """[Dexterity] The SHAKE circle by its shape: white letters in the middle of a bright ring. Its
    inside is see-through, so over bright water it is not dark enough for the test below."""
    h, w = frame.shape[:2]
    r, g, b = r.astype(np.uint8), g.astype(np.uint8), b.astype(np.uint8)
    lo = np.minimum(np.minimum(r, g), b)
    hi = np.maximum(np.maximum(r, g), b)
    white = (lo >= 200) & (hi - lo <= 30)
    bh, bw = max(6, int(h * 0.011)), max(16, int(h * 0.036))       # the word, in half-size pixels
    if bh >= white.shape[0] or bw >= white.shape[1]:
        return None

    def share(m):
        it = np.zeros((m.shape[0] + 1, m.shape[1] + 1), np.int32)
        np.cumsum(np.cumsum(m, axis=0, dtype=np.int32), axis=1, out=it[1:, 1:])
        it = it[:, ::2]                               # every other column is close enough
        k = bw // 2
        return (it[bh::2, k:] - it[:-bh:2, k:] - it[bh::2, :-k] + it[:-bh:2, :-k]) / float(bh * 2 * k)

    s, dim = share(white), share(hi <= 130)
    s = np.where((s >= 0.05) & (s <= 0.22) & (dim >= 0.70), s, 0.0)       # letters on something dim
    ang = np.linspace(0, 2 * np.pi, 40, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)
    radii = np.arange(0.045, 0.080, 0.0015) * h
    for _ in range(16):
        by, bx = divmod(int(np.argmax(s)), s.shape[1])
        if s[by, bx] <= 0:
            return None
        cx0, cy0 = x1 + 2 * (2 * bx + bw // 2), y1 + 2 * (2 * by + bh // 2)
        for _k in range(3):                           # centre on the letters
            wy, wx = max(0, cy0 - int(0.017 * h)), max(0, cx0 - int(0.043 * h))
            part = frame[wy:cy0 + int(0.017 * h), wx:cx0 + int(0.043 * h)]
            yy, xx = np.nonzero(part.min(axis=2) >= 200)
            if xx.size:
                cx0, cy0 = wx + int(xx.min() + xx.max()) // 2, wy + int(yy.min() + yy.max()) // 2
        for dy in (0, -3, 3):
            for dx in (0, -3, 3):
                xs = np.rint(cx0 + dx + radii[:, None] * ca).astype(int)
                ys = np.rint(cy0 + dy + radii[:, None] * sa).astype(int)
                if xs.min() < 0 or ys.min() < 0 or xs.max() >= w or ys.max() >= h:
                    continue
                ring = frame[ys, xs].max(axis=-1).astype(np.int16)
                k = int(np.argmax(np.median(ring, axis=1)))
                inner = frame[np.rint(cy0 + dy + 0.6 * radii[k] * sa).astype(int),
                              np.rint(cx0 + dx + 0.6 * radii[k] * ca).astype(int)].max(axis=-1).astype(np.int16)
                if float((ring[k] >= 190).mean()) >= 0.85 and float((inner <= 130).mean()) >= 0.75 \
                        and float(np.median(ring[k])) - float(np.median(inner)) >= 90:
                    return int(cx0 + dx), int(cy0 + dy)
        s[max(0, by - bh // 2):by + bh // 2, max(0, bx - bw // 2):bx + bw // 2] = 0.0
    return None


def detect_shake_button(frame_rgb: np.ndarray) -> Optional[Tuple[int, int]]:
    """Detect the white-bordered dark 'SHAKE' circle in a Roblox client screenshot.

    Returns (x, y) relative to frame_rgb if found, else None.
    Uses lightweight downsampled grid scanning (NumPy only).
    """
    h, w, _ = frame_rgb.shape
    if h < 120 or w < 160:
        return None

    # Ignore edges (chat on left, leaderboard on right, hotbar at bottom, top bar)
    x1, x2 = int(w * 0.18), int(w * 0.82)
    y1, y2 = int(h * 0.15), int(h * 0.80)
    sub = frame_rgb[y1:y2:2, x1:x2:2]  # 2x downsample for speed

    r = sub[:, :, 0].astype(np.int16)
    g = sub[:, :, 1].astype(np.int16)
    b = sub[:, :, 2].astype(np.int16)

    # Pure crisp white pixels of the 'SHAKE' text & thin circular ring
    c_max = np.maximum(np.maximum(r, g), b)
    c_min = np.minimum(np.minimum(r, g), b)
    white = (r >= 220) & (g >= 220) & (b >= 220) & ((c_max - c_min) <= 22)
    dark = (r <= 45) & (g <= 45) & (b <= 52)

    sh, sw = white.shape
    # The SHAKE button has a compact cluster of white letters surrounded by dark interior
    # Block size roughly ~48x24 in 2x-downsampled space (~96x48 px at 1080p)
    bh = max(10, int(sh * 0.07))
    bw = max(24, int(sw * 0.12))
    if bh >= sh or bw >= sw:
        return None

    # Integral images for O(1) sliding window sums
    w_int = np.pad(white.astype(np.int32), ((1, 0), (1, 0))).cumsum(axis=0).cumsum(axis=1)
    d_int = np.pad(dark.astype(np.int32), ((1, 0), (1, 0))).cumsum(axis=0).cumsum(axis=1)

    w_sum = w_int[bh:, bw:] - w_int[:-bh, bw:] - w_int[bh:, :-bw] + w_int[:-bh, :-bw]
    d_sum = d_int[bh:, bw:] - d_int[:-bh, bw:] - d_int[bh:, :-bw] + d_int[:-bh, :-bw]

    area = float(bh * bw)
    w_ratio = w_sum / area
    d_ratio = d_sum / area

    # SHAKE text box has ~4%–22% crisp white pixels inside a >=55% dark circular interior
    valid = (w_ratio >= 0.04) & (w_ratio <= 0.24) & (d_ratio >= 0.55)
    ringed = _ringed_shake(frame_rgb, r, g, b, x1, y1)         # [Dexterity]
    if ringed is not None:
        return ringed
    if not valid.any():
        return None

    score = np.where(valid, w_ratio * d_ratio, 0.0)
    idx = int(np.argmax(score))
    by, bx = divmod(idx, score.shape[1])

    cx = x1 + (bx + bw // 2) * 2
    cy = y1 + (by + bh // 2) * 2
    return (int(cx), int(cy))
