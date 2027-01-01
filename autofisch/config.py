from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"


@dataclass
class RoiConfig:
    """Region of Interest for the fishing track bar.

    If `use_relative` is True, values are fractions (0.0..1.0) of the Roblox
    client area (automatically works across resolutions & windowed/fullscreen).
    If False, values are absolute screen pixels (set by manual calibration).
    """

    use_relative: bool = True
    # Tight defaults matching all 7 Fisch rod tracks (Roblox client area)
    rel_x1: float = 0.296
    rel_y1: float = 0.816
    rel_x2: float = 0.704
    rel_y2: float = 0.878
    # Absolute pixel coordinates (used when user calibrates manually with F2)
    abs_left: int = 0
    abs_top: int = 0
    abs_width: int = 0
    abs_height: int = 0


@dataclass
class AppConfig:
    # Loop & timing
    speed_preset: str = "medium"  # "turbo", "fast", "medium", "slow", "custom"
    cast_hold_sec: float = 0.45
    post_cast_delay_sec: float = 0.10
    recast_delay_sec: float = 0.80
    wait_timeout_sec: float = 6.0
    reel_end_grace_sec: float = 0.45
    target_fps: int = 100
    max_catches: int = 0  # 0 = unlimited, >0 = stop automatically after N catches

    # Auto-shake: "off", "navigation", "click"
    auto_shake_mode: str = "off"
    shake_interval_sec: float = 0.14
    shake_nav_key: str = "\\"

    # Reeling PD Controller (normalized coordinates 0.0..1.0)
    kp: float = 2.6
    kd: float = 0.38
    fish_vel_weight: float = 0.65
    deadband: float = 0.008
    edge_snap_ratio: float = 0.45
    reel_clicks: str = "spam"              # "spam" = quick clicks all the time, "smooth" = as few as needed

    # Anti-Perfect Catch: intentionally slip outside bar briefly once per catch
    avoid_perfect_catch: bool = False

    # Halibut Harpoon Auto-CRIT: shift bar under the golden (!) badge above the track
    halibut_auto_crit: bool = True

    # Detector mode: "auto" (FischMacro v6 vision), "pinion", rod profiles, "universal_skin"
    detector_mode: str = "normal_white"

    # [FischMacro] Perfect cast: watch the cast meter and release at the top
    perfect_cast: bool = False
    perfect_cast_target: float = 0.93      # meter fill (0..1) to release at, latency-compensated

    # [Dexterity] Quick cast: just a tap instead of holding (perfect cast goes first if both are on)
    quick_cast: bool = False

    # [FischMacro] Auto-equip through the Equipment Bag (key 2 -> search -> Equip)
    auto_equip: bool = False
    equip_name_auto: str = "no-life"       # rod searched for with the "Auto" profile
    equip_name_pinion: str = "pinion"      # rod searched for with the Pinion's Aria profile
    equip_rod: str = ""                    # rod searched for right now (follows the Rod preset)
    hotbar_slots: int = 9
    low_perf: bool = False

    # [Dexterity] ease-of-use / reliability
    pause_when_unfocused: bool = False          # pause (and let go of the mouse) while you use another window
    unstick_after: int = 4                 # re-check / re-equip the rod after N casts in a row with no bite (0 = off)
    session_minutes: int = 0               # stop after this many minutes (0 = never)
    timed_item: bool = False               # use a hotbar item (totem, sundial...) every N minutes
    timed_item_key: str = "3"
    timed_item_every_min: float = 15.0
    totem_auto: bool = False               # keep an aurora going: see totems.py
    totem_sundial: bool = True             # by day: use a Sundial Totem, else wait for the night
    totem_sundial_key: str = ""            # hotbar slot 3-9 ("" = no Sundial: wait for the night)
    totem_aurora_key: str = ""             # hotbar slot 3-9
    recharge_key: str = ""                 # Enchant Relics in hotbar slot 3-9: see sovereign.py
    recharge_max: int = 5
    totem_aurora_pic: str = ""            # what the slot looks like, for small windows
    totem_sundial_pic: str = ""
    recharge_target: int = 95
    totem_max: int = 3                     # Aurora Totems per session at most
    expected_bar_width: float = 0.0        # from the rod preset (0 = unknown)
    lower_graphics: bool = False           # Shift+F10 a few times when starting
    reel_fit: list = field(default_factory=list)    # auto scale: see fit.py (empty = the usual place)
    custom_rod: dict = field(default_factory=dict)  # colours picked by the player: see customrod.py
    zoom_in_start: bool = False            # scroll the camera in when starting

    # First-run onboarding tutorial popup (shown once until skipped/completed)
    tutorial_seen: bool = False

    # ROI
    roi: RoiConfig = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.roi is None:
            self.roi = RoiConfig()
        elif isinstance(self.roi, dict):
            self.roi = RoiConfig(**self.roi)

    def save(self, path: Optional[Path] = None) -> None:
        target = path or CONFIG_PATH
        data = asdict(self)
        tmp = target.with_name(target.name + ".tmp")          # a crash mid-write can't ruin the settings
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def _save_quietly(self, target: Path) -> None:
        try:
            self.save(target)
        except OSError:                                       # read-only file/folder: run without saving
            pass

    @staticmethod
    def _typed(cls, raw: dict) -> dict:
        """Known keys whose value has the right type (whole floats count as ints)."""
        out, ref = {}, cls()
        for k, v in raw.items():
            if k not in cls.__dataclass_fields__ or k == "roi":
                continue
            want = type(getattr(ref, k))
            if want in (int, float) and type(v) in (int, float) and abs(v) < 1e12:
                out[k] = want(v)
            elif type(v) is want and want not in (int, float):
                out[k] = v
        return out

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "AppConfig":
        target = path or CONFIG_PATH
        if not target.exists():
            cfg = cls()
            cfg._save_quietly(target)
            return cfg
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            roi_data = raw.pop("roi", None)
            filtered = cls._typed(cls, raw)
            if isinstance(roi_data, dict):
                filtered["roi"] = RoiConfig(**cls._typed(RoiConfig, roi_data))
            cfg = cls(**filtered)
            # Auto-upgrade legacy Turbo/Fast configs that clipped Fisch's post-catch cooldown or bite wait
            if cfg.speed_preset == "turbo" and (
                (abs(cfg.cast_hold_sec - 0.20) < 0.01 and abs(cfg.recast_delay_sec - 0.52) < 0.01)
                or (
                    abs(cfg.cast_hold_sec - 0.28) < 0.01
                    and abs(cfg.recast_delay_sec - 0.68) < 0.01
                    and abs(cfg.wait_timeout_sec - 2.8) < 0.05
                )
            ):
                cfg.cast_hold_sec = 0.28
                cfg.recast_delay_sec = 0.68
                cfg.wait_timeout_sec = 3.6
                cfg.post_cast_delay_sec = 0.08
                cfg.reel_end_grace_sec = 0.35
                cfg._save_quietly(target)
            elif cfg.speed_preset == "fast" and (
                (abs(cfg.cast_hold_sec - 0.22) < 0.01 and abs(cfg.recast_delay_sec - 0.58) < 0.01)
                or (
                    abs(cfg.cast_hold_sec - 0.32) < 0.01
                    and abs(cfg.recast_delay_sec - 0.75) < 0.01
                    and abs(cfg.wait_timeout_sec - 3.5) < 0.05
                )
            ):
                cfg.cast_hold_sec = 0.32
                cfg.recast_delay_sec = 0.75
                cfg.wait_timeout_sec = 4.2
                cfg.post_cast_delay_sec = 0.08
                cfg.reel_end_grace_sec = 0.38
                cfg._save_quietly(target)
            return cfg
        except Exception:
            try:                                             # keep the unreadable file for the player
                target.with_name(target.name + ".bad").write_bytes(target.read_bytes())
            except OSError:
                pass
            cfg = cls()
            cfg._save_quietly(target)
            return cfg
