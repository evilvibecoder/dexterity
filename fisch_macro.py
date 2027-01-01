"""
Dexterity v1.3.2  -  Fisch auto fish, by elderclock

Macro for the Roblox game Fisch. It only reads the screen and sends normal
mouse / keyboard input; it never touches the game's memory.

v6: brand-new color-agnostic reel vision + engine (works with any rod color and any
environment tint), instant-catch handling, refined GUI with in-window dropdowns,
macOS and Furry themes.

Special-rod profiles use the "autofisch" engine by Hafizhvito/Auto-Fishing-Beta (MIT,
see LICENSE-autofisch.txt); the reel controller also comes from it.

Windows only.   F6 = start / stop    F7 = emergency stop
"""

import http.client
import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

# The windowed exe has no console, so these are None and any library that prints a warning would
# crash the app (customtkinter does when its fonts can't load, e.g. in a very long folder path).
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

if sys.argv[1:2] == ["--finish-update"]:         # second half of an update, before any window
    from autofisch.updater import finish
    sys.exit(finish(sys.argv[2:]))

IS_WIN = os.name == "nt"
if IS_WIN:
    from autofisch.win32_utils import enable_dpi_awareness
    enable_dpi_awareness()                      # before any window is created

import _tkinter
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

from autofisch.config import AppConfig, RoiConfig
from autofisch.engine import FischEngine
from autofisch.fit import AutoScale, fits, valid as valid_fit
from autofisch.customrod import (CUSTOM_MODE, Recorder as CustomRecorder, bar_rows as custom_rows, clean as custom_clean, held_rod,
                                 on_reel,
                                 pick as custom_pick, ready as custom_ready, unpack as custom_unpack)
from autofisch.angler import AutoAngler
from autofisch.appraise import AutoAppraiser, to_rel
from autofisch.mutations import ATTRIBUTES, EVENT_MUTATIONS, MUTATIONS
from autofisch.state_machine import BotState, FishingBot
from autofisch.updater import Updater
from autofisch.win32_utils import (
    HotkeyPoller,
    VK_RETURN,
    ensure_roblox_cast_ready,
    find_roblox_client_rect,
    get_cursor_pos,
    key_tap,
    mouse_down,
    mouse_up,
    setup_report,
)

APP_NAME = "Dexterity"
VERSION = "1.3.2"
AUTHOR = "elderclock"
BETA_TESTERS = ("noe_mei", "w1se")       # shown on the Credits page

BASE_DIR = Path(os.path.dirname(sys.executable if getattr(sys, "frozen", False)
                                else os.path.abspath(__file__)))
SETTINGS = BASE_DIR / "fischmacro_settings.json"
UI_FILE = BASE_DIR / "fischmacro_ui.json"
DEBUG_DIR = BASE_DIR / "fisch_debug" / "v6"
ASSET_DIRS = [Path(getattr(sys, "_MEIPASS", BASE_DIR)) / "assets", BASE_DIR / "assets",
              Path(os.path.dirname(os.path.abspath(__file__))) / "assets"]
VK_F6, VK_F7, VK_F8 = 0x75, 0x76, 0x77
# keys that can be picked: none that Fisch, Roblox (F9, F11) or the macro itself (F10) use
KEY_NAMES = {**{0x6F + n: f"F{n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 12)},
             0x2D: "Insert", 0x2E: "Delete", 0x24: "Home", 0x23: "End", 0x21: "Page Up", 0x22: "Page Down",
             0x13: "Pause", **{0x60 + n: f"Num {n}" for n in range(10)},
             0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /"}
# what each key does: (setting, label, note, usual key; 0 = none)
KEYBINDS = (("run", "Start / stop fishing", None, VK_F6),
            ("stop", "Stop everything", "always stops fishing, Auto Appraise and Auto Angler", VK_F7),
            ("appraise", "Start / stop Auto Appraise", "set it up once on its page first", VK_F8),
            ("angler", "Start / stop Auto Angler", "not set = only with its button", 0))

# ---- choices ---------------------------------------------------------------------------------
AUTO = "auto"
ROD_PROFILES = {
    "Auto / any rod (recommended)": AUTO,
    "Custom rod (set up your own)": CUSTOM_MODE,
    "Pinion's Aria (beta)": "pinion",
    "Astraeus Serenade (special)": "astraeus_serenade",
    "Halibut Harpoon (special)": "halibut_harpoon",
    "Olympian Godbreaker (special)": "olympian_godbreaker",
    "Masterline (special)": "masterline",
    "Blade of Glorp (special)": "blade_of_glorp",
    "Lullaby (special)": "lullaby",
    "Legacy white-bar detector": "normal_white",
}
from autofisch.rodpresets import OLD_SEARCH, ROD_PRESETS, PRESET_BY_MODE, bar_width_for, is_preset, wait_for_lure
_legacy = ROD_PROFILES.pop("Legacy white-bar detector")
for _lab, (_mode, _eq, _lure, _ctl, _note) in ROD_PRESETS.items():
    ROD_PROFILES[_lab] = _mode
ROD_PROFILES["Legacy white-bar detector"] = _legacy
PROFILE_LABEL = {v: k for k, v in ROD_PROFILES.items()}
# what auto-equip types into the Equipment Bag search for each preset (editable on Home)
DEFAULT_EQUIP = {AUTO: "", CUSTOM_MODE: "", "pinion": "pinion", "astraeus_serenade": "astraeus",
                 "halibut_harpoon": "halibut", "olympian_godbreaker": "olympian",
                 "masterline": "masterline", "blade_of_glorp": "glorp", "lullaby": "lullaby",
                 "normal_white": ""}
DEFAULT_EQUIP.update({v[0]: v[1] for v in ROD_PRESETS.values()})
FISCH_ENGINE_MODES = {AUTO, CUSTOM_MODE, "pinion", "halibut_harpoon", "lullaby"} | {v[0] for v in ROD_PRESETS.values()}
SPEEDS = {   # cast_hold, recast_delay, post_cast, reel_end_grace
    "Turbo": (0.28, 0.68, 0.08, 0.35),
    "Fast": (0.32, 0.75, 0.08, 0.38),
    "Medium": (0.45, 0.80, 0.10, 0.45),
    "Slow (laggy PCs)": (0.75, 1.25, 0.15, 0.60),
}
CONTROL_STYLES = {   # kp, kd, fish_vel_weight
    "Balanced": (2.6, 0.38, 0.65),
    "Aggressive (fast fish)": (3.4, 0.45, 0.80),
    "Smooth (wide bar)": (1.9, 0.32, 0.50),
}
SHAKE_MODES = {"Enter (recommended)": "enter", "UI Navigation (\\ + Enter)": "navigation",
               "Click SHAKE button": "click", "Off (100% lure)": "off"}
SHAKE_LABEL = {v: k for k, v in SHAKE_MODES.items()}
STATE_TEXT = {BotState.STOPPED: "Idle", BotState.PREVIEW: "Preview", BotState.CASTING: "Casting",
              BotState.WAITING: "Waiting", BotState.REELING: "Reeling", BotState.RECAST_DELAY: "Caught"}


# ---------------------------------------------------------------------------------------------
# Themes: 10 base colors each, everything else is derived.  "flavor" adds per-theme touches.
# ---------------------------------------------------------------------------------------------
def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(c):
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, round(v)))) for v in c)


def blend(a, b, t):
    ca, cb = _rgb(a), _rgb(b)
    return _hex([ca[i] + (cb[i] - ca[i]) * t for i in range(3)])


def _lum(h):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = _rgb(h)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _t(mode, bg, card, card2, accent, green, red, amber, text, muted, **flavor):
    return dict(mode=mode, bg=bg, card=card, card2=card2, accent=accent, green=green, red=red,
                amber=amber, text=text, muted=muted, flavor=flavor)


FURRY = dict(logo="DEXTERITY", tag="paws & reels  OwO", icon="\u2661", start="\u2661  START",
             caught="Caught one! >w<", reeling="Reeling~  (=^.^=)", radius=22,
             art_big=True, hello="hewwo! ready to fish? :3", skin="furry", feed=True, feed_bg="furry_bg.png",
             art="furry_char.png")
RPG = dict(logo="DEXTERITY", tag="POCKET ANGLER  \u00b7  LV 99", font="Consolas", radius=0, skin="rpg", feed=True,
           feed_bg="rpg_bg.png", start="\u25BA START", stop="\u25A0 STOP", page_title="ADVENTURE",
           caught="Gotcha! The fish was caught!", reeling="The fish is fighting back!", art="rpg_fish0.png")
MAC = dict(traffic=True, radius=12, font="SF Pro Display", art="mac_icon.png")
NIGHT = dict(logo="DEXTERITY", tag="NIGHT SHIFT // CAM SYSTEM", font="Bahnschrift Condensed", radius=3,
             start="CLOCK IN", stop="CLOCK OUT", feed=True, skin="night", feed_bg="night_bg.png", caught="CATCH LOGGED. RECASTING.",
             reeling="MOTION ON CAM 01 - REELING", crt=True, art="cctv.png", app_icon="night_fish.png", page_title="Office",
             hello="Shift starts at 12 AM. Survive until 6.")

STILL = dict(side="#131516", tag="")

BLOCKS = dict(tag="Fishing with Gloam", radius=0, art="block_face.png", app_icon="block_fish.png", skin="blocks", feed=True, feed_bg="block_bg.png",
              caught="Got one! Casting again...", reeling="Big one on the line!")

VAPOR = dict(tag="Endless summer", radius=10, art="vapor_logo.png", skin="vapor", feed=True, caught="Got one. Casting again...")

THEMES = {
    "Still Water":      _t("dark", "#17191b", "#1e2123", "#2a2e31", "#f2cf63", "#9ed08c", "#f08a7c", "#f2cf63", "#f1f2f2", "#b1b7bb", **STILL),
    "Fisch Cyan":       _t("dark", "#0a0d14", "#121826", "#1a2234", "#22d3ee", "#22c55e", "#ef4444", "#f59e0b", "#e6ebf5", "#7b88a1"),
    "Night Shift (Security Cam)": _t("dark", "#030403", "#0b0e0b", "#151b16", "#a8f0b0", "#6dff8a", "#ff2b2b", "#f0d060", "#e4ece2", "#6b786c", **NIGHT),
    "Furry":            _t("light", "#fdf0f7", "#ffffff", "#f8e4f1", "#d6409f", "#1f9d6e", "#e0435f", "#b7791f", "#3b2140", "#8a6b8f", **FURRY),
    "Retro Handheld (Pixel RPG)": _t("dark", "#0b1a0b", "#13281a", "#1f3d24", "#9bbc0f", "#8bac0f", "#e0553a", "#f0d060", "#e2f6c8", "#85a37a", **RPG),
    "Lantern Lake":     _t("dark", "#1a1528", "#241c36", "#352a4c", "#f0b429", "#7fd08a", "#ff7a6b", "#ffc861", "#f6ecdf", "#b3a5bd", **BLOCKS),
    "Vaporwave":        _t("dark", "#150a29", "#1e1038", "#331d5a", "#ff7ad4", "#62efc4", "#ff7a8c", "#ffd37a", "#fbeeff", "#bfa8dc", **VAPOR),
    "Dracula":          _t("dark", "#21222c", "#282a36", "#343746", "#bd93f9", "#50fa7b", "#ff5555", "#ffb86c", "#f8f8f2", "#7b88b8"),
    "One Dark Pro":     _t("dark", "#1b1f27", "#21252b", "#2c313a", "#61afef", "#98c379", "#e06c75", "#e5c07b", "#abb2bf", "#7f8794"),
    "Tokyo Night":      _t("dark", "#13141c", "#1a1b26", "#24283b", "#7aa2f7", "#9ece6a", "#f7768e", "#e0af68", "#c0caf5", "#6b7399"),
    "Catppuccin Mocha": _t("dark", "#11111b", "#1e1e2e", "#313244", "#cba6f7", "#a6e3a1", "#f38ba8", "#f9e2af", "#cdd6f4", "#8a90ad"),
    "Nord":             _t("dark", "#2a303c", "#2e3440", "#3b4252", "#88c0d0", "#a3be8c", "#bf616a", "#ebcb8b", "#eceff4", "#8c9bb5"),
    "Gruvbox Dark":     _t("dark", "#1b1d1e", "#282828", "#3c3836", "#fabd2f", "#b8bb26", "#fb4934", "#fe8019", "#ebdbb2", "#a29585"),
    "Synthwave '84":    _t("dark", "#1a1626", "#262335", "#34294f", "#ff7edb", "#72f1b8", "#fe4450", "#fede5d", "#ffffff", "#9b94c9"),
}
DEFAULT_THEME = "Still Water"
PAGES = ("Home", "Auto Appraise", "Angler", "Totems", "Setup", "Keybinds", "Tuning", "Log", "Credits")
C = {}          # current palette


def apply_theme(name):
    t = THEMES.get(name, THEMES[DEFAULT_THEME])
    dark = t["mode"] == "dark"
    C.clear()
    C.update(t)
    C["theme_name"] = name if name in THEMES else DEFAULT_THEME
    C["flavor"] = dict(t.get("flavor") or {})
    C["card2_h"] = blend(t["card2"], t["text"], 0.10)
    C["accent_h"] = blend(t["accent"], "#ffffff" if dark else "#000000", 0.16)
    C["red_h"] = blend(t["red"], "#ffffff" if dark else "#000000", 0.16)
    best = lambda bg: max(("#ffffff", "#0b0e14"), key=lambda c: contrast(c, bg))
    C["accent_t"] = best(t["accent"])
    C["red_t"] = best(t["red"])
    C["border"] = blend(t["card"], t["text"], 0.10 if dark else 0.14)
    C["log_bg"] = blend(t["card"], "#000000", 0.35) if dark else t["card2"]
    C["log_fg"] = blend(t["text"], t["muted"], 0.25)
    C["sel"] = blend(t["card2"], t["accent"], 0.28 if dark else 0.16)
    C["track"] = blend(t["card2"], "#000000", 0.25) if dark else blend(t["card2"], "#000000", 0.08)
    C["radius"] = C["flavor"].get("radius", 14)
    for _ in range(12):                              # small texts stay readable on every surface
        if min(contrast(C["muted"], t[k]) for k in ("bg", "card", "card2")) >= 4.5:
            break
        C["muted"] = blend(C["muted"], t["text"], 0.15)
    C["font"] = C["flavor"].get("font", "Segoe UI")
    # the look: a side bar, "air" above the water line and "water" below it
    C["air"], C["water"] = t["card"], t["bg"]
    C["side"] = C["flavor"].get("side") or (blend(t["bg"], "#000000", 0.18) if dark else blend(t["bg"], t["text"], 0.05))
    C["line"] = blend(t["card"], t["text"], 0.10 if dark else 0.14)


apply_theme(DEFAULT_THEME)


WIN11 = IS_WIN and sys.getwindowsversion().build >= 22000      # has Segoe UI Variable


def F(size, weight="normal"):
    size += 2 if size < 14 else 0                    # nothing smaller than 12
    if WIN11 and C["font"] == "Segoe UI":
        return ctk.CTkFont("Segoe UI Variable Text Semibold" if weight == "bold" else "Segoe UI Variable Text", size)
    return ctk.CTkFont(C["font"], size, weight)


def FD(size, light=False):
    """Letters for titles and big numbers."""
    if WIN11 and C["font"] == "Segoe UI":
        return ctk.CTkFont("Segoe UI Variable Display " + ("Semil" if light else "Semib"), size)
    return ctk.CTkFont(C["font"], size, "normal" if light else "bold")


_ART_CACHE = {}
CUSTOM_ART = {}          # theme name -> image file the user picked
CUSTOM_DIR = BASE_DIR / "theme_images"


def _cut_white_bg(im):
    """Make a plain white/near-white background transparent (flood from the corners only)."""
    try:
        from PIL import ImageDraw
        w, h = im.size
        corners = [(1, 1), (w - 2, 1), (1, h - 2), (w - 2, h - 2)]
        if not all(min(im.getpixel(p)[:3]) > 235 and im.getpixel(p)[3] > 200 for p in corners):
            return im
        mark = (255, 0, 254, 255)
        for p in corners:
            if im.getpixel(p) != mark:
                ImageDraw.floodfill(im, p, mark, thresh=40)
        data = [(0, 0, 0, 0) if px == mark else px for px in im.getdata()]
        im.putdata(data)
        bb = im.getbbox()
        return im.crop(bb) if bb else im
    except Exception:
        return im


def _square(img):
    w, h = img.size
    n = max(w, h)
    from PIL import Image
    out = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    out.paste(img, ((n - w) // 2, (n - h) // 2))
    return out


def theme_art(size, which=None):
    """CTkImage of the current theme's art (the fish badge is tinted with the accent)."""
    name = which or C["flavor"].get("art", "fish_mask.png")
    custom = None if which else CUSTOM_ART.get(C.get("theme_name", ""))
    if custom and Path(custom).exists():
        key = (custom, size)
        if key not in _ART_CACHE:
            try:
                from PIL import Image
                im = _square(Image.open(custom).convert("RGBA"))
                _ART_CACHE[key] = ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
            except Exception:
                _ART_CACHE[key] = None
        if _ART_CACHE[key] is not None:
            return _ART_CACHE[key]
    key = (name, size, C["text"])
    if key in _ART_CACHE:
        return _ART_CACHE[key]
    img = None
    try:
        from PIL import Image
        for d in ASSET_DIRS:
            f = d / name
            if f.exists():
                img = Image.open(f).convert("RGBA")
                break
        if img is not None and name == "fish_mask.png":
            r, g, b = _rgb(C["text"])
            solid = Image.new("RGBA", img.size, (r, g, b, 255))
            solid.putalpha(img.getchannel("A"))
            img = solid
        if img is not None:
            img = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
    except Exception:
        img = None
    _ART_CACHE[key] = img
    return img


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------
def clean_config(cfg, fallback=None):
    """Wrong types / impossible numbers in a hand-edited or old file -> back to the default."""
    base = fallback or AppConfig()
    for k in AppConfig.__dataclass_fields__:
        if k == "roi":
            continue
        d, v = getattr(base, k), getattr(cfg, k)
        if k == "reel_fit":                      # auto scale's measurement: whole or not at all
            setattr(cfg, k, list(v) if valid_fit(v) else [])
            continue
        if k == "custom_rod":
            setattr(cfg, k, custom_clean(v) if v else {})
            continue
        num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if isinstance(d, bool) or isinstance(d, str):
            ok = type(v) is type(d)
        elif isinstance(d, int):
            ok = num and math.isfinite(v) and 0 <= v <= 1e6
            v = int(v) if ok else v
        else:
            ok = num and math.isfinite(v) and 0 <= v <= 1e4
            v = float(v) if ok else v
        setattr(cfg, k, v if ok else d)
    if cfg.auto_shake_mode not in SHAKE_LABEL:
        cfg.auto_shake_mode = "enter"
    if cfg.detector_mode not in PROFILE_LABEL:
        cfg.detector_mode = AUTO
    r0 = RoiConfig()
    if any(isinstance(getattr(cfg.roi, k), bool) != isinstance(getattr(r0, k), bool)
           or not isinstance(getattr(cfg.roi, k), (int, float)) for k in RoiConfig.__dataclass_fields__):
        cfg.roi = r0
    return cfg


def load_engine_config():
    try:            # missing, empty, damaged or somebody else's file: use the app's own defaults
        fresh = "detector_mode" not in json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        fresh = True
    try:
        cfg = AppConfig.load(SETTINGS)
    except Exception:                       # e.g. a read-only folder
        cfg = AppConfig()
    if fresh:
        cfg.auto_shake_mode = "enter"
        cfg.wait_timeout_sec = 20.0
        cfg.target_fps = 120
        cfg.detector_mode = AUTO
    clean_config(cfg)
    try:
        cfg.save(SETTINGS)
    except Exception:
        pass
    return cfg


def clean_ui(d):
    """Drop interface settings of the wrong type (they would stop the app from opening)."""
    kinds = {"theme": str, "speed": str, "style": str, "topmost": bool, "debug": bool, "webhook_url": str,
             "webhook_every": int, "webhook_shot": bool, "webhook_crash": bool, "geometry": str,
             "equip_names": dict, "preset_equip": bool, "custom_art": dict, "custom_bg": dict, "appraise": dict, "keys": dict, "sounds": bool, "sound_vol": int}
    for k, t in kinds.items():
        if k in d and type(d[k]) is not t:
            del d[k]
    for k in ("equip_names", "custom_art", "custom_bg"):
        if k in d:
            d[k] = {a: b for a, b in d[k].items() if isinstance(b, str)}
    if "appraise" in d:
        for k in ("appraise", "confirm"):
            p = d["appraise"].get(k)
            if p is not None and not (isinstance(p, list) and len(p) == 2
                                      and all(isinstance(q, (int, float)) for q in p)):
                del d["appraise"][k]
        d["appraise"].pop("watch", None)          # from older versions
    keys = {}
    for name, _, _, usual in KEYBINDS:
        vk = d.get("keys", {}).get(name, usual)
        keys[name] = vk if type(vk) is int and (vk in KEY_NAMES or vk == 0 and name != "stop") else usual
    used = [vk for vk in keys.values() if vk]
    d["keys"] = keys if len(set(used)) == len(used) else {name: usual for name, _, _, usual in KEYBINDS}
    if not re.fullmatch(r"\d+x\d+([+-]-?\d+){2}", d.get("geometry", "")):
        d.pop("geometry", None)
    for k, ok, dflt in (("theme", THEMES, DEFAULT_THEME), ("speed", SPEEDS, "Medium"),
                        ("style", CONTROL_STYLES, "Balanced")):
        if d.get(k) not in ok:
            d[k] = dflt
    d["sound_vol"] = min(100, max(5, d.get("sound_vol", 25)))
    d.setdefault("topmost", False)
    d.setdefault("debug", True)
    return d


def load_ui():
    d = {"theme": DEFAULT_THEME, "speed": "Medium", "style": "Balanced", "topmost": False,
         "debug": True, "ui_v": 6}
    try:
        d.update(json.loads(UI_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    if d.get("top_off") is not True:       # on by default until 1.3.1: off once, then as the player sets it
        d["topmost"], d["top_off"] = False, True
    d["upgraded"] = d.get("ui_v") != 6
    if d["upgraded"]:               # upgrading from v5: keep theme, refresh the rest
        d["ui_v"] = 6
        d["debug"] = True
    renamed = {"Furry UwU": "Furry", "Furry Pastel": "Furry"}
    if isinstance(d["theme"], str):
        d["theme"] = renamed.get(d["theme"], d["theme"])
    for key in ("custom_art", "custom_bg"):
        m = d.get(key)
        m = m if isinstance(m, dict) else {}
        for old, new in renamed.items():
            if old in m and new not in m:
                m[new] = m[old]
        d[key] = {k: v for k, v in m.items() if k not in renamed}
    return clean_ui(d)


def save_ui(d):
    try:
        UI_FILE.write_text(json.dumps(d, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------------------------
# In-window dropdown (no OS menu -> never closes by itself, works while topmost)
# ---------------------------------------------------------------------------------------------
def rrect_points(x0, y0, x1, y1, r):
    """Points of a rounded rectangle for create_polygon(..., smooth=True)."""
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
            x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


ICONS = {"Home": 0xE80F, "Auto Appraise": 0xE8EC, "Angler": 0xE716, "Totems": 0xE708, "Setup": 0xE90F,
         "Keybinds": 0xE765, "Tuning": 0xE9E9, "Log": 0xE8A4, "Credits": 0xE734, "eye": 0xE7B3, "down": 0xE896,
         "sun": 0xE706, "timer": 0xE916, "scale": 0xE740}
ICON_FILES = ("SegoeIcons.ttf", "segmdl2.ttf")       # Windows 11, Windows 10


def nav_icon(name, color, size=20):
    """An icon from Windows' own icon letters; drawn by hand where they are missing."""
    key = ("glyph", name, color, size)
    if key in _ART_CACHE:
        return _ART_CACHE[key]
    from PIL import Image, ImageDraw, ImageFont
    for f in ICON_FILES if IS_WIN else ():
        try:
            n = size * 4
            im = Image.new("RGBA", (n, n), _rgb(color) + (0,))
            ImageDraw.Draw(im).text((n / 2, n / 2), chr(ICONS[name]), anchor="mm", fill=_rgb(color) + (255,),
                                    font=ImageFont.truetype(os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", f), n))
            _ART_CACHE[key] = ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
            return _ART_CACHE[key]
        except Exception:
            continue
    return drawn_icon(name, color, size)


def drawn_icon(name, color, size=18):
    """Sidebar icon drawn in one colour; all the same size, so the page names line up."""
    key = ("nav", name, color, size)
    if key in _ART_CACHE:
        return _ART_CACHE[key]
    try:
        from PIL import Image, ImageDraw
        n = 192                                   # drawn big, scaled down smoothly
        im = Image.new("RGBA", (n, n), _rgb(color) + (0,))
        d = ImageDraw.Draw(im)
        ink, w = _rgb(color) + (255,), 18

        def line(*pts):
            d.line(pts, fill=ink, width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):
                d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=ink)

        def ring(x, y, rad):
            d.ellipse((x - rad, y - rad, x + rad, y + rad), outline=ink, width=w)
        if name == "Home":
            line((22, 98), (96, 28), (170, 98))
            line((44, 90), (44, 166), (148, 166), (148, 90))
            line((96, 166), (96, 122))
        elif name == "Angler":                    # a fish hook
            ring(118, 34, 16)
            line((118, 52), (118, 122))
            d.arc((34, 76, 127, 169), 0, 180, fill=ink, width=w)
            line((43, 122), (43, 92))
            line((43, 92), (66, 112))
        elif name == "Setup":
            ring(96, 96, 78)
            line((60, 98), (86, 124), (134, 72))
        elif name == "Keybinds":                  # a keyboard
            d.rounded_rectangle((12, 42, 180, 150), 22, outline=ink, width=w)
            for x in (54, 96, 138):
                d.ellipse((x - 11, 70, x + 11, 92), fill=ink)
            line((62, 120), (130, 120))
        elif name == "Tuning":
            for y, x in ((44, 126), (96, 66), (148, 116)):
                line((24, y), (x - 34, y)) if x - 34 > 30 else None
                line((x + 34, y), (168, y))
                ring(x, y, 24)
        elif name == "Log":
            for y in (44, 96, 148):
                d.ellipse((18, y - 13, 44, y + 13), fill=ink)
                line((76, y), (168, y))
        else:                                     # Credits
            pts = []
            for q in range(10):
                a, rad = -math.pi / 2 + q * math.pi / 5, 82 if q % 2 == 0 else 38
                pts.append((96 + rad * math.cos(a), 102 + rad * math.sin(a)))
            line(*pts, pts[0], pts[1])
        im = im.resize((size * 4, size * 4), Image.LANCZOS)
        _ART_CACHE[key] = ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
    except Exception:
        _ART_CACHE[key] = None
    return _ART_CACHE[key]


class Select(ctk.CTkFrame):
    """Dropdown inside the window. The list is one canvas, so long lists open at once."""
    _open = None
    ROW = 32

    def __init__(self, master, values, value, command, width=260, height=34, color=None):
        super().__init__(master, fg_color="transparent", width=width, height=height)
        self.values, self.value, self.command = list(values), value, command
        self.color = color or C["card2"]
        self.btn = ctk.CTkButton(self, text=self._label(value), anchor="w", width=width, height=height,
                                 corner_radius=8 if C["radius"] else 0, fg_color=self.color,
                                 hover_color=C["card2_h"], text_color=C["text"], border_width=0,
                                 font=F(11 if C["font"] == "Consolas" else 12),
                                 command=self.toggle)
        self.btn.pack(fill="x")
        self.arrow = ctk.CTkLabel(self.btn, text="\u25BE", width=14, height=16, font=F(16),
                                  text_color=C["text"], fg_color=self.color)
        self.arrow.place(relx=1.0, x=-12, rely=0.5, anchor="e")
        self.arrow.bind("<Button-1>", lambda e: self.toggle())
        self.btn.bind("<Enter>", lambda e: self.arrow.configure(fg_color=C["card2_h"]), add="+")
        self.btn.bind("<Leave>", lambda e: self.arrow.configure(fg_color=self.color), add="+")
        self.popup = None
        self.shown = []

    @staticmethod
    def _label(v):
        return f"{v}"

    def set(self, v):
        self.value = v
        self.btn.configure(text=self._label(v))

    def toggle(self):
        if Select._open is self:
            self.close()
        else:
            self.open()

    def open(self):
        if Select._open is not None:
            Select._open.close()
        root = self.winfo_toplevel()
        root.update_idletasks()                          # its real width, even right after a page change
        scale = self._sc = ctk.ScalingTracker.get_widget_scaling(self)
        w = max(200, int(self.winfo_width() / scale))
        pop = ctk.CTkFrame(root, width=w, fg_color=C["card"], corner_radius=max(8, C["radius"] - 2),
                           border_width=1, border_color=C["accent"])
        if len(self.values) > 12:
            sr = ctk.CTkFrame(pop, fg_color="transparent")
            sr.pack(fill="x", padx=8, pady=(8, 2))
            ctk.CTkLabel(sr, text="Find", text_color=C["muted"], font=F(11)).pack(side="left", padx=(6, 8))
            ent = ctk.CTkEntry(sr, height=30, fg_color=C["card2"], border_color=C["border"],
                               text_color=C["text"], font=F(12))
            ent.pack(side="left", fill="x", expand=True)
            ent.bind("<KeyRelease>", lambda e: self._fill(ent.get()))
            self.root_focus = ent
        rows = min(9, len(self.values))
        long_list = len(self.values) > 9
        body = ctk.CTkFrame(pop, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=5, pady=5)
        self._cw = int((w - 12 - (16 if long_list else 0)) * scale)
        self._rh = int(self.ROW * scale)
        c = self.list = tk.Canvas(body, width=self._cw, height=rows * self._rh, bg=C["card"],
                                  highlightthickness=0, bd=0, cursor="hand2", yscrollincrement=self._rh)
        c.pack(side="left", fill="both", expand=True)
        if long_list:
            bar = ctk.CTkScrollbar(body, command=c.yview, width=14, height=rows * self.ROW,
                                   fg_color="transparent", button_color=C["card2_h"],
                                   button_hover_color=C["muted"])
            bar.pack(side="right", fill="y", padx=(2, 0))
            c.configure(yscrollcommand=bar.set)
        c.bind("<Motion>", lambda e: self._hover(self._row_at(e.y)))
        c.bind("<Leave>", lambda e: self._hover(None))
        c.bind("<Button-1>", self._click)
        c.bind("<MouseWheel>", self._scroll)
        self._pop = pop
        self._fill("")
        if long_list and self.value in self.shown:       # open at the chosen one
            c.yview_moveto(max(0, self.shown.index(self.value) - rows // 2) / len(self.shown))
        pop.update_idletasks()
        x = (self.winfo_rootx() - root.winfo_rootx()) / scale
        y = (self.winfo_rooty() - root.winfo_rooty() + self.winfo_height() + 4) / scale
        ph = pop.winfo_reqheight() / scale
        rh = root.winfo_height() / scale
        if y + ph > rh - 6:
            y = max(6, (self.winfo_rooty() - root.winfo_rooty()) / scale - ph - 4)
        pop.place(x=x, y=y)
        pop.lift()
        self.popup = pop
        Select._open = self
        self._bind = root.bind("<ButtonPress-1>", self._outside, add="+")
        self._bindw = root.bind("<MouseWheel>", self._wheel, add="+")
        self._binde = root.bind("<Escape>", lambda e: self.close(), add="+")
        if len(self.values) > 12:
            try:
                self.root_focus.focus_set()
            except Exception:
                pass

    def _fill(self, query):
        """Draw the rows that match what was typed."""
        c, rh, sc = self.list, self._rh, self._sc
        ql = query.strip().lower()
        self.shown = [v for v in self.values if ql in v.lower()] if ql else list(self.values)
        self._hot = None
        c.delete("all")
        font = (C["font"], -max(8, round(12 * sc)))
        for i, v in enumerate(self.shown):
            y = i * rh
            if v == self.value:
                c.create_polygon(rrect_points(1, y + 1, self._cw - 1, y + rh - 1, 8 * sc), smooth=True,
                                 fill=C["sel"], outline="")
                c.create_text(10 * sc, y + rh / 2, anchor="w", text="\u2713", fill=C["accent"], font=font)
            c.create_text(28 * sc, y + rh / 2, anchor="w", text=v, fill=C["text"], font=font)
        if not self.shown:
            c.create_text(12 * sc, rh / 2, anchor="w", text="no match", fill=C["muted"], font=font)
        c.configure(scrollregion=(0, 0, self._cw, max(1, len(self.shown)) * rh))
        c.yview_moveto(0)

    def _row_at(self, y):
        i = int(self.list.canvasy(y) // self._rh)
        return i if 0 <= i < len(self.shown) else None

    def _hover(self, i):
        if i == self._hot:
            return
        self._hot = i
        self.list.delete("hot")
        if i is not None and self.shown[i] != self.value:
            y = i * self._rh
            self.list.create_polygon(rrect_points(1, y + 1, self._cw - 1, y + self._rh - 1, 8 * self._sc),
                                     smooth=True, fill=C["card2_h"], outline="", tags="hot")
            self.list.tag_lower("hot")

    def _click(self, ev):
        i = self._row_at(ev.y)
        if i is not None:
            self.choose(self.shown[i])

    def _scroll(self, ev):
        if len(self.shown) * self._rh > self.list.winfo_height():
            self.list.yview_scroll(-1 if ev.delta > 0 else 1, "units")
            self._hover(self._row_at(ev.y))

    def _wheel(self, ev):
        if self.popup is not None and str(ev.widget).startswith(str(self.popup)):
            return                                   # scrolling the list itself
        self.close()

    def _outside(self, ev):
        if self.popup is None:
            return
        w = str(ev.widget)
        if w.startswith(str(self.popup)) or w.startswith(str(self.btn)):
            return
        self.close()

    def choose(self, v):
        self.close()
        self.set(v)
        self.command(v)

    def close(self):
        root = self.winfo_toplevel()
        try:
            root.unbind("<ButtonPress-1>", self._bind)
            root.unbind("<MouseWheel>", self._bindw)
            root.unbind("<Escape>", self._binde)
        except Exception:
            pass
        if self.popup is not None:
            try:
                self.popup.destroy()
            except Exception:
                pass
        self.popup = None
        if Select._open is self:
            Select._open = None


def keep_drawn(frame, alpha=255):
    """Let Windows keep this frame's finished picture (a layered child window), so bringing it into
    view shows it at once instead of drawing its controls one after another.
    With alpha 0 it is drawn unseen, on top of what is there. False when that isn't possible."""
    if not IS_WIN:
        return False
    try:
        import ctypes
        u, h = ctypes.windll.user32, ctypes.c_void_p(frame.winfo_id())
        u.SetWindowLongW(h, -20, u.GetWindowLongW(h, -20) | 0x80000)        # WS_EX_LAYERED
        if u.SetLayeredWindowAttributes(h, 0, alpha, 2):                    # LWA_ALPHA
            return True
        u.SetWindowLongW(h, -20, u.GetWindowLongW(h, -20) & ~0x80000)       # drawn the usual way
    except Exception:
        pass
    return False


class Checks(tk.Canvas):
    """Many small tick boxes on one canvas: opens at once, where a widget for each would take a while."""

    def __init__(self, master, items, is_on, click):
        self.sc = ctk.ScalingTracker.get_widget_scaling(master)
        super().__init__(master, bg=C["air"], highlightthickness=0, bd=0, height=10, cursor="hand2")
        self.items_, self.is_on, self.click = list(items), is_on, click
        self._wide = 0
        self.bind("<Configure>", lambda e: e.width != self._wide and self.draw())
        self.bind("<Button-1>", self._press)

    def set_items(self, items):
        self.items_ = list(items)
        self.draw()

    def draw(self):
        s, w = self.sc, self.winfo_width()
        if w < 50:
            return
        self._wide = w
        self.cols = max(2, int(w // (152 * s)))
        self.cw, self.rh = w / self.cols, 30 * s
        self.delete("all")
        plain, bold = F(12), F(12, "bold")
        for i, (name, mult) in enumerate(self.items_):
            x, y, on = (i % self.cols) * self.cw, (i // self.cols + 0.5) * self.rh, self.is_on(name)
            b = 8 * s
            self.create_polygon(rrect_points(x + 1, y - b, x + 1 + 2 * b, y + b, 5 * s), smooth=True, width=1.5 * s,
                                fill=C["accent"] if on else C["air"], outline=C["accent"] if on else C["muted"])
            if on:
                self.create_line(x + 1 + .5 * b, y, x + 1 + .85 * b, y + .4 * b, x + 1 + 1.5 * b, y - .45 * b,
                                 fill=C["accent_t"], width=2 * s)
            fam, size = (bold if on else plain).cget("family"), 14
            t = self.create_text(x + 26 * s, y, anchor="w", text=name, fill=C["text"], font=(fam, -round(size * s)))
            if mult:
                self.create_text(self.bbox(t)[2] + 5 * s, y, anchor="w", text=f"{mult:g}x", fill=C["muted"],
                                 font=(plain.cget("family"), -round(12 * s)))
        self.configure(height=int(-(-len(self.items_) // self.cols) * self.rh) + 2)

    def _press(self, ev):
        if not self._wide:
            return
        i = int(ev.y // self.rh) * self.cols + int(ev.x // self.cw)
        if 0 <= i < len(self.items_):
            self.click(self.items_[i][0])
            self.draw()


class Pages(dict):
    """The pages by name. Each one is built the first time it is needed.
    A builder that yields can also be built piece by piece (step), without freezing the window."""

    def __init__(self, frames, builders):
        super().__init__(frames)
        self.todo = dict(builders)
        self._part = {}                              # pages being built: name -> running builder

    def __getitem__(self, name):
        while name in self.todo:
            self.step(name)
        return super().__getitem__(name)

    def done(self, name):
        return name not in self.todo

    def step(self, name):
        """Build the next piece of a page."""
        if name not in self._part:
            self._part[name] = self.todo[name](super().__getitem__(name)) or iter(())
        try:
            next(self._part[name])
        except StopIteration:
            self.todo.pop(name, None)
            del self._part[name]
        except Exception:
            self.todo.pop(name, None)
            self._part.pop(name, None)
            raise


# ---------------------------------------------------------------------------------------------
class App:
    def __init__(self):
        self.cfg = load_engine_config()
        self.ui = load_ui()
        CUSTOM_ART.update(self.ui.get("custom_art") or {})
        if self.ui.pop("upgraded", False):          # v5 -> v6: switch to the new Auto engine once
            self.cfg.detector_mode = AUTO
            self.cfg.target_fps = 120
            self.cfg.save(SETTINGS)
            save_ui(self.ui)
        apply_theme(self.ui["theme"])
        ctk.set_appearance_mode(C["mode"])

        self.root = ctk.CTk(fg_color=C["bg"])
        # a timer of a widget that was just closed makes Tk open a modal "Application Error" window
        self.root.tk.createcommand("tkerror", lambda *m: "")
        self.root.title(f"{APP_NAME} v{VERSION}  \u00b7  Fisch Macro  \u00b7  by {AUTHOR}")
        self.root.geometry(self.ui.get("geometry") or "1000x780")
        self.root.minsize(940, 720)
        self.set_icon()
        self.root.attributes("-topmost", self.ui["topmost"])

        self.refresh_preset()
        self.bot = self.make_bot()
        self.hotkeys = HotkeyPoller(self.key_codes()) if IS_WIN else None
        self._key_wait = None          # the keybind that waits for its new key
        self.scaler = None                  # auto scale, while it looks for the reel
        self.appraiser = self.angler = self.charger = None
        self._charge_on = self._remembering = False
        self.slot_pics = {}
        self._player = self._unseen_since = None
        self.no_pic = None
        self._angler_on = False
        self._appr_ended = ""            # why the last appraising stopped
        self._appr_on = False
        self.started_at = None
        self.starting = 0
        self._count_id = None          # the pending countdown step
        self._equip_pending = False
        self._equip_eng = None
        self._equip_th = None
        self._session = False          # a fishing session is on (cleared by stop / self-finish)
        self._session_c0 = 0           # catches when it began
        self.preview = False
        self.page = "Home"
        self.rebuilding = False
        self.log_lines = []
        self.last_state = None
        self.last_catches = 0
        self.last_lost = 0
        self.catch_times = []
        self._spark_key = None
        self.sliders = {}
        self._shown = {}
        self._roblox_ok = None
        self._roblox_t = 0.0

        self.updater = Updater(BASE_DIR, VERSION, auto=lambda: self.ui.get("auto_update", False), busy=self.is_busy)
        self.build()
        self.root.bind("<ButtonPress-1>", self._click_sound, add="+")
        self.paint_first(self.root, lambda: self._pages_away(), lambda: self._pages_back())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.log(f"{APP_NAME} v{VERSION} ready. Equip your rod, then press {self.key('run')}.")
        if self.updater.result:                       # how the last update went
            self.log(self.updater.result.get("text", ""))
        self.tick()

    @staticmethod
    def paint_first(win, away=None, back=None):
        """Opened or brought back from the taskbar, a window draws its parts one by one on black.
        It is see-through before it comes up and shows once everything is drawn, so nothing flashes.
        away: called when it was minimised, back: when it is in view again."""
        job = [None]

        def alpha(v):
            try:
                win.attributes("-alpha", v)
            except tk.TclError:                              # closed meanwhile
                pass

        def hide():
            job[0] = None
            try:
                if win.state() != "iconic":
                    return
            except tk.TclError:
                return
            alpha(0.0)
            if away is not None:
                away()

        def gone(ev):
            if ev.widget is win and job[0] is None:
                job[0] = win.after(250, hide)                # after Windows' own animation

        def shown(ev):
            if ev.widget is not win:
                return
            try:
                if job[0] is not None:
                    win.after_cancel(job[0])
                    job[0] = None
                    if float(win.attributes("-alpha")) > 0.9:      # back at once: it was never hidden
                        return
                end = time.perf_counter() + 1.2              # update() alone may never end while timers keep coming
                win.update_idletasks()
                while win.tk.dooneevent(2) and time.perf_counter() < end:       # 2: don't wait for more
                    pass
            except tk.TclError:
                return
            finally:
                alpha(1.0)
            if back is not None:
                win.after(20, back)
        alpha(0.0)
        win.bind("<Unmap>", gone, add="+")
        win.bind("<Map>", shown, add="+")

    def _pages_away(self):
        """Minimised: take the pages out that wait beside the visible one. Windows would redraw them all first."""
        for name, page in self.pages.items():
            if self.pages.done(name) and page is not self._on_stage:
                page.place_forget()

    def _pages_back(self):
        """In view again: put them back one at a time, so each opens at once."""
        if self.root.state() == "iconic":
            return
        for name, page in self.pages.items():
            if self.pages.done(name) and page is not self._on_stage and not page.winfo_manager():
                self._park(page)
                if page.winfo_manager():
                    self.root.after(10, self._pages_back)
                return

    def set_icon(self):
        """Title bar / taskbar: the theme's own fish or picture instead of the toolkit's default icon."""
        try:
            from PIL import Image, ImageDraw, ImageTk
            box, own = Image.new("RGBA", (256, 256), (0, 0, 0, 0)), CUSTOM_ART.get(C["theme_name"])
            art = C["flavor"].get("app_icon") or C["flavor"].get("art", "fish_mask.png")      # always a fish (Furry: its own)
            f = Path(own) if own and Path(own).exists() else next((d / art for d in ASSET_DIRS if (d / art).exists()), None)
            if f is None:
                art, f = "fish_mask.png", next(d / "fish_mask.png" for d in ASSET_DIRS if (d / "fish_mask.png").exists())
            pic = Image.open(f).convert("RGBA")
            if art == "fish_mask.png" and f.name == art:           # the fish, in the theme's colour
                solid = Image.new("RGBA", pic.size, _rgb(C["accent"]) + (255,))
                solid.putalpha(pic.getchannel("A"))
                pic = solid
            pic = pic.crop(pic.getchannel("A").getbbox())
            k = 218 / max(pic.size)
            pic = pic.resize((max(1, round(pic.width * k)), max(1, round(pic.height * k))), Image.LANCZOS)
            im = box
            ImageDraw.Draw(im).rounded_rectangle((0, 0, 255, 255), 56, fill=C["card"])
            im.alpha_composite(pic, ((256 - pic.width) // 2, (256 - pic.height) // 2))
            self._icons = [ImageTk.PhotoImage(im.resize((n, n), Image.LANCZOS)) for n in (64, 32, 16)]
            self.root._iconbitmap_method_called = True        # or customtkinter puts its own back
            self.root.iconphoto(True, *self._icons)
        except Exception:
            pass

    # ----------------------------------------------------------------- engine choice
    def equip_name_for(self, mode):
        names = self.ui.setdefault("equip_names", {})
        if mode not in names:
            legacy = {AUTO: self.cfg.equip_name_auto if self.cfg.auto_equip or self.cfg.equip_name_auto != "no-life" else "", "pinion": self.cfg.equip_name_pinion}.get(mode)
            names[mode] = legacy or DEFAULT_EQUIP.get(mode, "")
        elif mode == AUTO and names[mode] == "no-life" and not self.cfg.auto_equip:
            names[mode] = ""                              # the old made-up name, not one the player typed
        elif mode in OLD_SEARCH and str(names[mode]).strip().lower() == OLD_SEARCH[mode]:
            names[mode] = DEFAULT_EQUIP[mode]
        return names[mode]

    def refresh_preset(self):
        """Settings from an older version still hold that preset's old numbers."""
        if not is_preset(self.cfg.detector_mode) or self.cfg.detector_mode not in PRESET_BY_MODE:
            return
        _lab, _eq, lure, ctl, _note = PRESET_BY_MODE[self.cfg.detector_mode]
        self.cfg.expected_bar_width = bar_width_for(ctl)
        wt, pre = wait_for_lure(lure), self.ui.get("preset_wait")
        if wt and isinstance(pre, list) and len(pre) == 2 and pre[0] == self.cfg.wait_timeout_sec:
            self.cfg.wait_timeout_sec = float(wt)        # the player's own wait stays
            self.ui["preset_wait"] = [float(wt), pre[1]]

    def apply_equip_name(self, mode, name):
        """Store the rod for a preset (also in the original settings the engine reads)."""
        self.ui.setdefault("equip_names", {})[mode] = name
        if mode == AUTO:
            self.cfg.equip_name_auto = name
        elif mode == "pinion":
            self.cfg.equip_name_pinion = name
        if mode == self.cfg.detector_mode:
            self.cfg.equip_rod = name

    def set_auto_equip(self, on):
        """The player's own choice: picking "Auto / any rod" later leaves it alone."""
        self.cfg.auto_equip = bool(on)
        self.ui.pop("preset_equip", None)
        if on and self.bot.is_running:
            self.log("Auto-equip counts from the next Start on.")

    def auto_equip_for_rod(self, mode):
        """A named rod turns Auto-equip on. "Auto / any rod" is no particular rod, so there it
        goes back off if only a preset had turned it on."""
        if mode == AUTO or not self.cfg.equip_rod:
            if self.ui.pop("preset_equip", None) is True:
                self.cfg.auto_equip = False
        elif not self.cfg.auto_equip:
            self.cfg.auto_equip = True
            self.ui["preset_equip"] = True

    def set_perfect(self, on):
        self.cfg.perfect_cast = bool(on)
        if on:
            self.cfg.quick_cast = False                 # one or the other

    def set_quick(self, on):
        self.cfg.quick_cast = bool(on)
        if on:
            self.cfg.perfect_cast = False

    def make_bot(self):
        if self.cfg.detector_mode in FISCH_ENGINE_MODES:
            return FischEngine(self.cfg, DEBUG_DIR if self.ui.get("debug") else None)
        return FishingBot(self.cfg)

    # ----------------------------------------------------------------- small helpers
    def show_val(self, key, widget, **kw):
        """configure() only when something changed (keeps the UI smooth)."""
        if self._shown.get(key) != kw:
            self._shown[key] = kw
            widget.configure(**kw)

    def card(self, parent, **kw):
        return ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0, **kw)

    def button(self, parent, text, cmd, **kw):
        kw.setdefault("height", 36)
        return ctk.CTkButton(parent, text=text, command=cmd, fg_color=C["card2"],
                             hover_color=C["card2_h"], text_color=C["text"],
                             corner_radius=8 if C["radius"] else 0, font=F(12, "bold"), border_width=0, **kw)

    def header(self, parent, text):
        tk.Frame(parent, bg=C["line"], height=1).pack(fill="x", padx=14, pady=(20, 0))
        ctk.CTkLabel(parent, text=text.capitalize() if text.isupper() else text, text_color=C["text"], font=F(17, "bold"), height=24
                     ).pack(anchor="w", padx=14, pady=(14, 4))

    def row(self, parent, label, sub=None):
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=6)
        left = ctk.CTkFrame(r, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text=label, text_color=C["text"], font=F(12), height=20).pack(anchor="w")
        if sub:
            ctk.CTkLabel(left, text=sub, text_color=C["muted"], font=F(10), height=16).pack(anchor="w")
        return r

    def scroll(self, parent, **kw):
        kw.setdefault("border_width", 0)
        return ctk.CTkScrollableFrame(parent, fg_color=C["air"], corner_radius=0, scrollbar_button_color=C["card2_h"],
                                      scrollbar_button_hover_color=C["muted"], **kw)

    def switch_widget(self, parent, text, var, cmd):
        off = blend(C["card2"], C["text"], 0.22)
        knob = "#ffffff" if C["mode"] == "dark" else blend(C["muted"], C["text"], 0.35)   # seen on white
        return ctk.CTkSwitch(parent, text=text, variable=var, command=cmd, switch_width=38, switch_height=20,
                             border_width=0, fg_color=off, progress_color=C["accent"], button_color=knob,
                             button_hover_color=knob, text_color=C["text"], font=F(12))

    def select(self, parent, label, values, current, cmd, sub=None, width=260):
        r = self.row(parent, label, sub)
        s = Select(r, values, current, cmd, width=width)
        s.set(current)
        s.pack(side="right")
        return s

    def slider(self, parent, label, attr, lo, hi, steps, fmt, sub=None):
        r = self.row(parent, label, sub)
        val = ctk.CTkLabel(r, text=fmt(getattr(self.cfg, attr)), text_color=C["accent"],
                           font=F(12, "bold"), width=70, anchor="e")
        val.pack(side="right")

        def on(v):
            cur = getattr(self.cfg, attr)
            v = int(round(v)) if isinstance(cur, int) and not isinstance(cur, bool) else round(float(v), 3)
            setattr(self.cfg, attr, v)
            val.configure(text=fmt(v))
            self.save()
        s = ctk.CTkSlider(parent, from_=lo, to=hi, number_of_steps=steps, command=on,
                          fg_color=C["card2"], progress_color=C["accent"], button_color=C["accent"],
                          button_hover_color=C["accent_h"], height=16)
        s.set(getattr(self.cfg, attr))
        s.pack(fill="x", padx=14, pady=(0, 6))
        self.sliders[attr] = (s, val, fmt)

    def entry(self, parent, label, attr, sub=None):
        r = self.row(parent, label, sub)
        var = tk.StringVar(value=str(getattr(self.cfg, attr) or ""))

        def on(*_):
            setattr(self.cfg, attr, var.get().strip())
            self.save()
        var.trace_add("write", on)
        ctk.CTkEntry(r, textvariable=var, width=200, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="right")

    def switch(self, parent, label, get, set_, sub=None):
        r = self.row(parent, label, sub)
        var = tk.BooleanVar(value=bool(get()))
        self.switch_vars.append((var, get))

        def cb():
            set_(var.get())
            self.save()
            self.sync_switches()
        sw = self.switch_widget(r, "", var, cb)
        sw.configure(width=38)
        sw.pack(side="right")

    def sync_switches(self):
        """The same setting can have a switch on Home and one in Tuning: show the same thing."""
        for var, get in self.switch_vars:
            if var.get() != bool(get()):
                var.set(bool(get()))

    def save(self):
        try:
            self.cfg.save(SETTINGS)
        except Exception:
            pass
        save_ui(self.ui)

    def _log_insert(self, line):
        stamp, _, msg = line.partition("] ")
        tag = "good" if msg.startswith("Catch #") else "bad" if msg.startswith("Fish got away") else ()
        self.logbox.insert("end", stamp + "] ", "time")
        self.logbox.insert("end", msg, tag)

    def log(self, msg):
        line = time.strftime("[%H:%M:%S] ") + msg + "\n"
        self.log_lines.append(line)
        del self.log_lines[:-500]
        try:
            self.logbox.configure(state="normal")
            self._log_insert(line)
            extra = int(self.logbox.index("end-1c").split(".")[0]) - 501
            if extra > 0:
                self.logbox.delete("1.0", f"{extra + 1}.0")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        except Exception:
            pass

    # ----------------------------------------------------------------- layout
    def build(self):
        root = self.root
        self.switch_vars = []
        root.grid_columnconfigure(1, weight=1)
        root.grid_rowconfigure(0, weight=1)
        fl = C["flavor"]

        side = ctk.CTkFrame(root, fg_color=C["side"], corner_radius=0, width=204, border_width=0)
        self.unseen = [w for w in (side,) if self.rebuilding and keep_drawn(w, 0)]
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        side.pack_propagate(False)
        logo = ctk.CTkFrame(side, fg_color="transparent")
        logo.pack(fill="x", padx=(22, 8), pady=(20, 20))
        art = theme_art(34)
        if art is not None:
            ctk.CTkLabel(logo, text="", image=art, width=34).pack(side="left", padx=(0, 10))
        words = ctk.CTkFrame(logo, fg_color="transparent")
        words.pack(side="left", fill="x")
        ctk.CTkLabel(words, text="Dexterity", font=FD(19), text_color=C["text"], height=22).pack(anchor="w")
        if fl.get("tag"):
            ctk.CTkLabel(words, text=(lambda s: s.capitalize() if s.isupper() else s)(fl["tag"].split("  ")[0]), font=F(10), text_color=C["muted"], height=14).pack(anchor="w")
        def home(w):                          # the logo takes you home
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda e: self.show("Home"))
            for k in w.winfo_children():
                if isinstance(k, (ctk.CTkFrame, ctk.CTkLabel)):
                    home(k)
        home(logo)
        self.nav, self._nav_on, self._nav_bar = {}, {}, {}
        icons = PAGES
        for name in icons:
            if name == "Setup":
                tk.Frame(side, bg=C["line"], height=1).pack(fill="x", padx=24, pady=9)
            line = ctk.CTkFrame(side, fg_color="transparent", corner_radius=0, height=40)
            line.pack(fill="x")
            bar = tk.Frame(line, bg=C["side"], width=3)
            bar.pack(side="left", fill="y", pady=8)
            b = ctk.CTkButton(line, text=f"  {name}", image=nav_icon(name, C["muted"]), anchor="w", height=40,
                              corner_radius=0, fg_color="transparent", hover_color=C["air"], text_color=C["muted"],
                              font=F(13), border_spacing=0, command=lambda n=name: self.show(n))
            b.pack(side="left", fill="both", expand=True, padx=(14, 0))
            self.nav[name], self._nav_bar[name] = b, (line, bar)

        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=(22, 16), pady=18)
        self.ver_lbl = ctk.CTkLabel(bottom, text=self._version_line(), text_color=C["muted"], font=F(11), height=18, cursor="hand2",
                                    wraplength=164, justify="left")
        self.ver_lbl.pack(anchor="w", pady=(0, 8))
        self.ver_lbl.bind("<Button-1>", lambda e: self.updater.check())       # a click looks again
        ctk.CTkLabel(bottom, text="Theme", text_color=C["muted"], font=F(11), height=18).pack(anchor="w")
        ts = Select(bottom, list(THEMES), self.ui["theme"], self.set_theme, width=166, color=C["air"])
        ts._label = lambda v: v.split(" (")[0]
        ts.set(self.ui["theme"])
        ts.pack(fill="x", pady=(5, 0))
        self.side_note = ctk.CTkFrame(side, fg_color="transparent")        # room for "a new version is ready"
        self.build_update_note()

        self.content = ctk.CTkFrame(root, fg_color=C["air"], corner_radius=0)
        if self.rebuilding and keep_drawn(self.content, 0):
            self.unseen.append(self.content)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.logbox = self.check_lbl = self.report_box = None      # made with their pages
        self._viz_key = None
        self.stage = ctk.CTkFrame(self.content, fg_color=C["air"], corner_radius=0)
        self.stage.pack(fill="both", expand=True)
        self._on_stage = None
        inner = self._inner
        self.pages = Pages({n: ctk.CTkFrame(self.stage, fg_color=C["air"], corner_radius=0) for n in icons},
                           {"Home": self.build_home, "Auto Appraise": self.build_appraise,
                            "Angler": inner(self.build_angler), "Totems": inner(self.build_totems),
                            "Setup": inner(self.build_setup),
                            "Keybinds": inner(self.build_keys), "Tuning": inner(self.build_tuning),
                            "Log": inner(self.build_log), "Credits": inner(self.build_credits)})
        for p in self.pages.values():
            keep_drawn(p)
        self.pages["Home"]
        self.build_hud()
        self._shown = {}
        self.show(self.page)
        self.root.after(500, lambda p=self.pages: self._build_ahead(p))

    @staticmethod
    def _inner(builder):
        """Most pages keep away from the edges; Home and Auto Appraise reach them."""
        def build(page):
            f = ctk.CTkFrame(page, fg_color="transparent", corner_radius=0)
            f.pack(fill="both", expand=True, padx=(26, 14), pady=(28, 16))
            return builder(f)
        return build

    def _build_ahead(self, pages):
        """Build the other pages one by one while nothing is going on, so they open at once."""
        if pages is not self.pages or not pages.todo:
            return
        busy = self.bot.is_running or self.starting or self._equip_pending
        if not busy:
            try:
                name = next(iter(pages.todo))
                pages.step(name)
                if name not in pages.todo and pages[name] is not self._on_stage:
                    self._park(pages[name])          # laid out now, so its first opening is quick too
            except Exception:
                pass
        self.root.after(1000 if busy else 30, lambda: self._build_ahead(pages))

    def show(self, name):
        if Select._open is not None:
            Select._open.close()
        self.page = name
        page = self.pages[name]
        old, self._on_stage = self._on_stage, page
        # The other pages wait beside the visible one, already laid out: nothing has to be built up
        # again (or shows half painted) when they come into view.
        tk.Place.place_configure(page, relx=0, rely=0, relwidth=1, relheight=1, width=0, height=0)
        if old is not None and old is not page:
            self._park(old)
        for n, b in self.nav.items():
            if self._nav_on.get(n) == (n == name):
                continue
            on = self._nav_on[n] = n == name
            col = C["text"] if on else C["muted"]
            line, bar = self._nav_bar[n]
            line.configure(fg_color=C["air"] if on else "transparent")
            bar.configure(bg=C["accent"] if on else C["side"])
            b.configure(text_color=col, font=F(13, "bold" if on else "normal"), image=nav_icon(n, C["accent"] if on else C["muted"]))

    def _park(self, page):
        """Keep a page next to the visible area at its present size (resizing leaves it alone)."""
        w, h = self.stage.winfo_width(), self.stage.winfo_height()
        if w > 1 and h > 1:
            tk.Place.place_configure(page, relx=2, rely=0, relwidth=0, relheight=0, width=w, height=h)
        else:                                        # the window isn't laid out yet
            page.place_forget()

    def page_title(self, parent, text, sub):
        ctk.CTkLabel(parent, text=text, font=FD(30), text_color=C["text"], height=38).pack(anchor="w", padx=14)
        ctk.CTkLabel(parent, text=sub, font=F(13), text_color=C["muted"], height=22).pack(anchor="w", padx=14, pady=(3, 10))

    # ----------------------------------------------------------------- Home
    def _ready_text(self):
        if self._needs_name():
            return "Type your rod's name below, or turn Auto-equip off." if self.cfg.auto_equip else \
                "Stand at the water and hold your rod, then press Start."
        return "Stand at the water, then press Start."

    def _needs_name(self):
        """'Any rod' can't know which rod to look for in the bag."""
        return self.cfg.detector_mode == AUTO and not (self.cfg.equip_rod or "").strip()

    def _mark_equip(self):
        """An empty rod name can't be missed: a hint in the box, a frame around it and a line of text."""
        need = self._needs_name()
        hot = need and self.cfg.auto_equip
        self.show_val("equipbox", self.equip_ent, border_color=C["accent"] if need else C["card2"])
        self.show_val("equiplab", self.equip_lab,
                      text="Type your rod's name here" if need else "Equip this rod from the bag",
                      text_color=C["accent"] if need else C["muted"])
        if self._equip_hint != need:
            self._equip_hint = need
            self.equip_ph.place(x=12, rely=0.5, anchor="w") if need else self.equip_ph.place_forget()
        return hot

    def build_home(self, page):
        air = ctk.CTkFrame(page, fg_color=C["air"], corner_radius=0)
        air.pack(fill="x")
        top = ctk.CTkFrame(air, fg_color="transparent")
        top.pack(fill="x", padx=40, pady=(28, 14))
        self.main_btn = ctk.CTkButton(top, text="\u25B6   Start fishing", height=58, width=236, corner_radius=10 if C["radius"] else 0,
                                      font=FD(19), fg_color=C["accent"], text_color=C["accent_t"],
                                      hover_color=C["accent_h"], command=self.toggle)
        self.main_btn.pack(side="right", anchor="n")
        self.prev_btn = ctk.CTkButton(top, text="  Preview", image=nav_icon("eye", C["muted"]), width=120, height=58,
                                      corner_radius=10 if C["radius"] else 0, font=F(13, "bold"), fg_color=C["air"],
                                      hover_color=C["card2"], text_color=C["muted"], command=self.toggle_preview)
        self.prev_btn.pack(side="right", anchor="n", padx=(8, 10))
        left = ctk.CTkFrame(top, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        self.pill = ctk.CTkLabel(left, text="Ready to fish", font=FD(30), text_color=C["text"], height=38, anchor="w")
        self.pill.pack(anchor="w")
        self.status = ctk.CTkLabel(left, text="", text_color=C["muted"], anchor="w", justify="left", height=22,
                                   wraplength=400, font=F(13))
        self.status.pack(anchor="w", pady=(3, 0))
        sc = ctk.ScalingTracker.get_widget_scaling(self.root)
        left.bind("<Configure>", lambda e: self.show_val("wrap", self.status, wraplength=max(180, int(e.width / sc) // 10 * 10 - 6)))

        # the live reel: it lies on the water line, across the whole page, and takes the room that is left
        self.viz = tk.Canvas(page, height=150, bg=C["water"], highlightthickness=0, bd=0)
        self._feed_img = self._feed_size = self._reel = None
        water = ctk.CTkFrame(page, fg_color=C["water"], corner_radius=0)
        water.pack(side="bottom", fill="x")
        self.viz.pack(fill="both", expand=True)
        w = ctk.CTkFrame(water, fg_color="transparent")
        w.pack(fill="x", padx=40, pady=(4, 22))
        cr = ctk.CTkFrame(w, fg_color="transparent")
        cr.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(cr, text="Catch", text_color=C["muted"], font=F(12), height=20).pack(side="left", padx=(0, 14))
        self.viz_info = ctk.CTkLabel(cr, text="", text_color=C["muted"], font=F(12), height=20, width=150, anchor="e")
        self.viz_info.pack(side="right")
        self.prog_lbl = ctk.CTkLabel(cr, text="", text_color=C["text"], font=F(12, "bold"), height=20, width=48)
        self.prog_lbl.pack(side="right", padx=(8, 0))
        self.prog = ctk.CTkProgressBar(cr, height=6, corner_radius=3, border_width=0, fg_color=C["card2"],
                                       progress_color=C["card2"])
        self.prog.set(0)
        self.prog.pack(side="left", fill="x", expand=True)
        self._prog_v = 0.0

        nums = ctk.CTkFrame(w, fg_color="transparent")
        nums.pack(fill="x", pady=(0, 16))
        self.stat = {}
        for i, (key, name) in enumerate((("catches", "caught"), ("lost", "got away"), ("rate", "per hour"), ("runtime", "runtime"))):
            nums.grid_columnconfigure(i, weight=1, uniform="stat")
            self.stat[key] = ctk.CTkLabel(nums, text="0", font=FD(36, light=True), text_color=C["text"], height=42)
            self.stat[key].grid(row=0, column=i, sticky="w")
            ctk.CTkLabel(nums, text=name, font=F(12), text_color=C["muted"], height=20).grid(row=1, column=i, sticky="w")
        tk.Frame(w, bg=C["line"], height=1).pack(fill="x")

        qr = ctk.CTkFrame(w, fg_color="transparent")
        qr.pack(fill="x", pady=(14, 14))
        qr.grid_columnconfigure(0, weight=3, uniform="rod")
        qr.grid_columnconfigure(1, weight=2, uniform="rod")
        ctk.CTkLabel(qr, text="Rod", text_color=C["muted"], font=F(12), height=20).grid(row=0, column=0, sticky="w")
        self.rod_sel = Select(qr, list(ROD_PROFILES), PROFILE_LABEL[self.cfg.detector_mode], self.set_rod, width=300, height=38)
        self.rod_sel.set(PROFILE_LABEL[self.cfg.detector_mode])
        self.rod_sel.grid(row=1, column=0, sticky="ew", pady=(5, 0), padx=(0, 24))
        self.equip_lab = ctk.CTkLabel(qr, text="", text_color=C["muted"], font=F(12), height=20)
        self.equip_lab.grid(row=0, column=1, sticky="w")
        self.apply_equip_name(self.cfg.detector_mode, self.equip_name_for(self.cfg.detector_mode))
        self.equip_var = tk.StringVar(value=self.cfg.equip_rod)
        self._equip_sync = False

        def on_equip(*_):
            if self._equip_sync:
                return
            self.apply_equip_name(self.cfg.detector_mode, self.equip_var.get().strip())
            self.save()
        self.equip_var.trace_add("write", on_equip)
        self.equip_ent = ctk.CTkEntry(qr, textvariable=self.equip_var, height=38, corner_radius=8 if C["radius"] else 0,
                                      border_width=2, fg_color=C["card2"], border_color=C["card2"], text_color=C["text"], font=F(13))
        self.equip_ent.grid(row=1, column=1, sticky="ew", pady=(5, 0))
        # an entry that follows a variable can't show a hint of its own
        self.equip_ph = ctk.CTkLabel(self.equip_ent, text="for example: kraken", text_color=C["muted"], fg_color=C["card2"],
                                     font=F(13), height=22, cursor="xterm")
        self.equip_ph.bind("<Button-1>", lambda e: self.equip_ent.focus_set())
        self._equip_hint = None

        er = ctk.CTkFrame(w, fg_color="transparent")
        er.pack(fill="x", pady=(0, 14))

        def quick_switch(text, get, set_, log=None):
            var = tk.BooleanVar(value=bool(get()))

            def cb():
                set_(var.get())
                self.save()
                self.sync_switches()
                if log:
                    self.log(log(var.get()))
            sw = self.switch_widget(er, text, var, cb)
            sw.pack(side="left")
            self.switch_vars.append((var, get))
            if text != "Low-end PC":
                tk.Frame(er, bg=C["water"], width=1, height=1).pack(side="left", expand=True, before=sw)
        for text, get, set_, log in (
                ("Low-end PC", lambda: self.cfg.low_perf, lambda v: setattr(self.cfg, "low_perf", v),
                 lambda on: "Low-end PC mode " + ("on: lighter scanning, no animations, no debug files" if on else "off")
                 + (" (applies on next start)" if self.bot.is_running else "")),
                ("Auto-equip", lambda: self.cfg.auto_equip, self.set_auto_equip,
                 lambda on: "Auto-equip " + ("on" if on else "off")),
                ("Perfect cast", lambda: self.cfg.perfect_cast, self.set_perfect,
                 lambda on: "Perfect cast " + ("on" if on else "off")),
                ("Quick cast", lambda: self.cfg.quick_cast, self.set_quick,
                 lambda on: "Quick cast " + ("on: just taps to cast" if on else "off")),
                ("Smooth reeling", lambda: self.cfg.reel_clicks == "smooth", self.set_smooth, None)):
            quick_switch(text, get, set_, log)
        tk.Frame(w, bg=C["line"], height=1).pack(fill="x")

        ex = ctk.CTkFrame(w, fg_color="transparent")
        ex.pack(fill="x", pady=(12, 0))
        self.chip = {}
        for key, label in (("pc", "Perfect casts"), ("succ", "Success"), ("notes", "Notes"), ("fps", "Scan")):
            c = ctk.CTkFrame(ex, fg_color="transparent")
            c.pack(side="left", padx=(0, 24))
            ctk.CTkLabel(c, text=label, text_color=C["muted"], font=F(12), height=20).pack(side="left", padx=(0, 6))
            self.chip[key] = ctk.CTkLabel(c, text="-", text_color=C["text"], font=F(12, "bold"), height=20)
            self.chip[key].pack(side="left")
        self.spark = tk.Canvas(ex, height=22, width=130, bg=C["water"], highlightthickness=0, bd=0)
        self.spark.pack(side="right")
        ctk.CTkLabel(ex, text="Per minute", text_color=C["muted"], font=F(12), height=20).pack(side="right", padx=(0, 10))

    # ----------------------------------------------------------------- Setup
    def slot_row(self, parent, label, attr, sub=None):
        """Pick a hotbar slot, 3 to 9 (1 is the rod, 2 the bag)."""
        s = self.slot_buttons(self.row(parent, label, sub), attr)
        s.pack(side="right")
        return s

    def slot_buttons(self, r, attr):
        if str(getattr(self.cfg, attr)) not in "3456789" or not getattr(self.cfg, attr):
            setattr(self.cfg, attr, "")

        def on(v):
            setattr(self.cfg, attr, v)
            self.save()
        s = ctk.CTkSegmentedButton(r, values=list("3456789"), command=on, height=34, font=F(12, "bold"), corner_radius=8 if C["radius"] else 0,
                                   border_width=2, fg_color=C["card2"], unselected_color=C["card2"], unselected_hover_color=C["card2_h"],
                                   selected_color=C["accent"], selected_hover_color=C["accent_h"], text_color=C["text"], dynamic_resizing=True)
        s.set(getattr(self.cfg, attr))
        paint = lambda *_: [b.configure(text_color=C["accent_t"] if n == getattr(self.cfg, attr) else C["text"], width=34)
                            for n, b in s._buttons_dict.items()]
        s.configure(command=lambda v: (on(v), paint()))
        paint()
        return s

    def build_totems(self, page):
        for k in ("tottitle", "totsub", "totbtn", "chargebtn", "chargelbl"):
            self._shown.pop(k, None)
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", padx=14)
        self.totem_btn = ctk.CTkButton(top, text="", width=176, height=50, corner_radius=8 if C["radius"] else 0, font=F(14, "bold"),
                                       command=self.toggle_totems)
        self.totem_btn.pack(side="right", padx=(12, 0))
        left = ctk.CTkFrame(top, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        self.totem_title = ctk.CTkLabel(left, text="Totems", font=FD(27), text_color=C["text"], height=36, anchor="w")
        self.totem_title.pack(fill="x")
        self.totem_lbl = ctk.CTkLabel(left, text="", font=F(12), text_color=C["muted"], height=20, anchor="w", justify="left", wraplength=500)
        self.totem_lbl.pack(fill="x", pady=(2, 0))
        s = ctk.ScalingTracker.get_widget_scaling(self.root)
        self.night = tk.Canvas(page, bg=C["air"], highlightthickness=0, bd=0, height=round(178 * s))
        self.night.pack(fill="x", pady=(6, 4))
        self._night_key = None
        self.night.bind("<Configure>", lambda e: self.draw_night())
        yield
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        self.totem_row(f, "sun", "Auto-Totem", "Day? Uses a Sundial to skip to night.", "Sundial slot", "totem_sundial_key", "totem_sundial")
        self.totem_row(f, "Totems", "Auto-Aurora", "Night? Uses an Aurora Totem.", "Aurora slot", "totem_aurora_key", "totem_auto")
        self.slider(f, "Aurora Totems at most", "totem_max", 1, 20, 19, lambda v: f"{int(v)} per run", sub="They cost about 500,000 C$ each")
        yield
        r = self.icon_row(f, "eye", "Day or night icon", "Stand in the game with no reel open, then press Look")
        self.button(r, "Look", self.look_at_sky, width=90).pack(side="right")
        self.sky_lbl = ctk.CTkLabel(r, text="", text_color=C["text"], font=F(12, "bold"))
        self.sky_lbl.pack(side="right", padx=12)
        yield
        self.header(f, "Recharge a Keeperbound rod")
        ctk.CTkLabel(f, text=("Stand at the Keepers Altar at night, rod in slot 1 and Enchant Relics in the slot below, then press Start. "
                              "It only uses a relic when the altar says it refills power, and only plain Enchant Relics (about 5% each)."),
                     text_color=C["muted"], font=F(12), justify="left", wraplength=620).pack(anchor="w", padx=14, pady=(0, 4))
        self.slot_row(f, "Enchant Relics are in slot", "recharge_key")
        self.slider(f, "Refill up to", "recharge_target", 10, 100, 90, lambda v: f"{int(v)}%")
        self.slider(f, "Use at most", "recharge_max", 1, 30, 29, lambda v: f"{int(v)} relics")
        r = ctk.CTkFrame(f, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(8, 0))
        self.charge_btn = self.button(r, "", self.toggle_recharge, width=190, height=40)
        self.charge_btn.configure(fg_color=C["accent"], hover_color=C["accent_h"], text_color=C["accent_t"])
        self.charge_btn.pack(side="left")
        self.charge_lbl = ctk.CTkLabel(r, text="", text_color=C["text"], font=F(12), wraplength=420, justify="left")
        self.charge_lbl.pack(side="left", padx=14)
        yield
        self.totem_row(f, "timer", "Use another item on a timer", "Between two fish: takes it, clicks, takes the rod again.", "Slot", "timed_item_key", "timed_item")
        self.slider(f, "Use it every", "timed_item_every_min", 1, 60, 59, lambda v: f"{int(v)} min")

    def icon_row(self, parent, icon, label, sub):
        tk.Frame(parent, bg=C["line"], height=1).pack(fill="x", padx=14, pady=(8, 0))
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(r, text="", image=nav_icon(icon, C["text"]), width=24).pack(side="left", padx=(0, 14))
        left = ctk.CTkFrame(r, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text=label, text_color=C["text"], font=F(13, "bold"), height=20).pack(anchor="w")
        ctk.CTkLabel(left, text=sub, text_color=C["muted"], font=F(11), height=16).pack(anchor="w")
        return r

    def totem_row(self, parent, icon, label, sub, slot, key, attr):
        """Icon, what it does, its hotbar slot and its switch, all in one line."""
        r = self.icon_row(parent, icon, label, sub)
        get = lambda: getattr(self.cfg, attr)
        var = tk.BooleanVar(value=bool(get()))
        self.switch_vars.append((var, get))

        def cb():
            setattr(self.cfg, attr, var.get())
            self.save()
            self.sync_switches()
        sw = self.switch_widget(r, "", var, cb)
        sw.configure(width=38)
        sw.pack(side="right", padx=(14, 0))
        self.slot_buttons(r, key).pack(side="right")
        ctk.CTkLabel(r, text=slot, text_color=C["muted"], font=F(11)).pack(side="right", padx=(8, 10))

    def toggle_totems(self):
        self.cfg.totem_auto = not self.cfg.totem_auto
        self.save()
        self.sync_switches()
        self._totem_tick()

    def _totem_words(self):
        """(title, line below) of the page: what the totems are doing."""
        run = getattr(getattr(self.bot, "engine", self.bot), "totems", None) if self.bot.is_running else None
        if not self.cfg.totem_auto:
            return "Totems are off", "Keeps an aurora over your fishing spot: Sundial by day, Aurora Totem by night."
        if not self.cfg.totem_aurora_key:
            return "Which slot?", "Pick the hotbar slot of your Aurora Totem below."
        if run is None:
            return "Ready for tonight", "Starts together with fishing."
        if run.planner.over:
            return "Totems stopped", run.planner.over[:1].upper() + run.planner.over[1:] + "."
        seen, story = getattr(run, "seen", None), getattr(run, "story", [])
        if seen is None or not seen.time:
            return "Looking at the sky", "Runs by itself while you fish."
        last = story[-1][0] if story else ""
        title = ("It's day" if seen.time == "day" else "It's night") + \
            (", Sundial used" if last == "sundial" else ", Aurora totem used" if last == "aurora" else ", aurora is on" if seen.aurora else "")
        if getattr(run.last, "why", "").startswith("this night") and not seen.aurora:
            return title, "It can't know how long this night lasts yet, so it saves the Aurora Totem for the next one."
        ago = max(0, int(time.time() - run.seen_at))
        ago = f"{ago // 5 * 5} seconds" if ago < 60 else f"{ago // 60} min"
        return title, f"Runs by itself while you fish. Last look at the sky: {ago} ago."

    def _totem_tick(self):
        title, sub = self._totem_words()
        self.show_val("tottitle", self.totem_title, text=title)
        self.show_val("totsub", self.totem_lbl, text=sub)
        on = self.cfg.totem_auto
        self.show_val("totbtn", self.totem_btn, text="Turn off totems" if on else "Turn on totems", fg_color=C["text"] if on else C["accent"],
                      hover_color=blend(C["text"], C["air"], 0.15) if on else C["accent_h"], text_color=C["air"] if on else C["accent_t"])
        self.draw_night()

    def draw_night(self):
        """The night as a line with four stops. Only drawn again when something happened."""
        c = self.night
        w, h = c.winfo_width(), c.winfo_height()
        if w < 200 or h < 60:
            return
        run = getattr(getattr(self.bot, "engine", self.bot), "totems", None) if self.bot.is_running else None
        story = tuple(getattr(run, "story", ()))
        stops = [k for k in ("day", "sundial", "night", "aurora") if k != "sundial" or self.cfg.totem_sundial]
        key = (w, h, story, tuple(stops), bool(self.cfg.totem_auto))
        if key == self._night_key:
            return
        self._night_key = key
        c.delete("all")
        s = ctk.ScalingTracker.get_widget_scaling(self.root)
        y, dim, when = round(98 * s), blend(C["air"], C["text"], 0.30), dict(story)
        X = {k: 32 * s + i * (w - 150 * s) / (len(stops) - 1) for i, k in enumerate(stops)}
        c.create_line(0, y, w, y, fill=dim, width=max(1, round(s)))
        last = next((k for k in reversed(stops) if k in when), None)
        for a, b in zip(stops, stops[1:]):
            if a in when and b in when:
                c.create_line(X[a], y, X[b], y, fill=C["accent"], width=round(3 * s))
        fam = F(13).cget("family")
        names = {"day": ("Day seen", "Day"), "sundial": ("Sundial used", "Sundial"), "night": ("Night seen", "Night"), "aurora": ("Aurora used", "Aurora")}
        for k in stops:
            on, r = k in when, 6 * s
            c.create_oval(X[k] - r, y - r, X[k] + r, y + r, fill=C["accent"] if on else C["air"], outline=C["accent"] if on else dim, width=round(2 * s))
            c.create_text(X[k] - r, y + 42 * s, anchor="w", text=names[k][0 if on else 1], fill=C["text"] if on else C["muted"], font=(fam, -round(13 * s), "bold"))
            if on:
                c.create_text(X[k] - r, y + 61 * s, anchor="w", text=time.strftime("%I:%M %p", time.localtime(when[k])).lstrip("0"),
                              fill=C["muted"], font=(fam, -round(12 * s)))
        at = last or "night"
        img = self._sky_photo("sun" if at in ("day", "sundial") else "moon", round(50 * s), C["text"] if last else dim)
        if img is not None:
            c.create_image(X[at], y - 50 * s, image=img)
        if last:
            for i, half in enumerate((20, 25, 14)):
                c.create_line(X[at] - half * s, y + (13 + 5 * i) * s, X[at] + half * s, y + (13 + 5 * i) * s, fill=blend(C["air"], C["text"], (0.45, 0.3, 0.18)[i]), width=max(1, round(1.5 * s)))

    def _sky_photo(self, what, size, color):
        k = ("sky", what, size, color)
        cache = self.__dict__.setdefault("_sprites", {})
        if k not in cache:
            cache[k] = None
            try:
                import math
                from PIL import Image, ImageDraw, ImageTk
                n = size * 4
                m = Image.new("L", (n, n), 0)
                d = ImageDraw.Draw(m)
                if what == "moon":
                    d.ellipse((n * .06, n * .06, n * .94, n * .94), fill=255)
                    d.ellipse((n * .36, n * -.06, n * 1.12, n * .70), fill=0)
                else:
                    d.ellipse((n * .28, n * .28, n * .72, n * .72), fill=255)
                    for i in range(8):
                        a, b = math.cos(i * math.pi / 4), math.sin(i * math.pi / 4)
                        d.line((n / 2 + a * n * .33, n / 2 + b * n * .33, n / 2 + a * n * .46, n / 2 + b * n * .46), fill=255, width=n // 16)
                im = Image.new("RGBA", (n, n), _rgb(color) + (255,))
                im.putalpha(m)
                cache[k] = ImageTk.PhotoImage(im.resize((size, size), Image.LANCZOS))
            except Exception:
                pass
        return cache[k]

    def toggle_recharge(self):
        if self.charger is not None and self.charger.running:
            self.charger.stop()
            return
        from autofisch.sovereign import Recharger
        self.stop()                                # never two things clicking at once
        for tool in (self.appraiser, self.angler, self.scaler, self.charger):
            if tool is not None:
                tool.stop()
        self.charger = Recharger(self.cfg.recharge_key, self.cfg.recharge_max, self.cfg.recharge_target,
                                 lambda m: self.root.after(0, lambda: self.log(m)))
        self.root.attributes("-topmost", False)    # this window must not cover the altar's
        self.charger.start()
        self.root.lower()
        self._charge_on = True
        self.log(f"Recharge: started, {self.key('stop')} to stop")

    def _charge_tick(self):
        a = self.charger
        on = a is not None and a.running
        if self._charge_on and not on:             # it ended: show why
            self._charge_on = False
            self.root.attributes("-topmost", self.ui["topmost"] and not self.bot.is_running)
            if not self.bot.is_running and not a._stop.is_set():
                self.show("Totems")
                self.root.lift()
        if self.pages.done("Totems"):
            self.show_val("chargebtn", self.charge_btn, text=f"\u25A0  Stop  ({self.key('stop')})" if on else "\u25B6  Start recharging")
            self.show_val("chargelbl", self.charge_lbl, text="" if a is None else a.message + (f"  \u00b7  {a.done} used" if on else ""))

    def look_at_sky(self):
        rect = find_roblox_client_rect() if IS_WIN else None
        text = "Roblox not found"
        if rect:
            try:
                import mss
                import numpy as np
                from autofisch.totems import hud_region, read_hud
                x, y, w, h = hud_region(rect[2], rect[3])
                with mss.mss() as sct:
                    img = np.asarray(sct.grab({"left": rect[0] + x, "top": rect[1] + y, "width": w, "height": h}))[:, :, :3]
                see = read_hud(img, rect[3])
                text = "Can't see the icon" if see.time is None else ("Day" if see.time == "day" else "Night") + \
                    (", aurora is on" if see.aurora else "")
            except Exception as e:
                self.log(f"Day / night: {e}")
                text = "Could not look"
        self.sky_lbl.configure(text=text)

    # ----------------------------------------------------------------- updates
    def is_busy(self):
        """Anything that must not be cut off by a restart."""
        return bool(self.starting or self._equip_pending or self.bot.is_running or self.scaler is not None
                    or any(t is not None and t.running for t in (self.appraiser, self.angler, self.charger)))

    def build_update_note(self):
        """Bottom of the side bar: only there while there is something to say."""
        f = self.side_note
        tk.Frame(f, bg=C["line"], height=1).pack(fill="x", pady=(0, 12))
        self.up_head = ctk.CTkLabel(f, text="", text_color=C["text"], font=F(12, "bold"), height=20, anchor="w")
        self.up_head.pack(fill="x")
        self.up_text = ctk.CTkLabel(f, text="", text_color=C["muted"], font=F(11), wraplength=162, justify="left", anchor="w")
        self.up_text.pack(fill="x", pady=(2, 8))
        self.up_btn = ctk.CTkButton(f, text="", height=36, corner_radius=8 if C["radius"] else 0, fg_color=C["accent"],
                                    hover_color=C["accent_h"], text_color=C["accent_t"], font=F(13, "bold"), command=self._update_click)
        self._up_shown = None

    def _update_click(self):
        u = self.updater
        (u.restart if u.state == "ready" else u.install if u.state in ("new", "error") and u.version else u.check)()

    def _version_line(self):
        """Says "up to date" only when GitHub really answered in the last day."""
        u = self.updater
        if u.state == "checking":
            say = "looking..."
        elif u.version and u.state not in ("idle", "latest"):
            say = f"{u.version} is out"
        elif u.state == "error":
            say = "couldn't look"
        elif not u.up_to_date():
            say = ""
        else:
            say = "up to date" if re.fullmatch(r"[\d.]+", VERSION) else "test version"
        return f"v{VERSION}" + (f"  \u00b7  {say}" if say else "")

    def _show_update(self):
        u = self.updater
        line = self._version_line()
        if line != self.ver_lbl.cget("text"):
            self.ver_lbl.configure(text=line, text_color=C["accent"] if line.endswith("is out") else C["muted"])
        now = (u.state, u.text, u.percent, u.version, self.ui.get("auto_update", False))
        if now == self._up_shown:
            return
        self._up_shown = now
        show = u.state in ("new", "downloading", "unpacking", "ready", "restarting") or (u.state == "error" and u.version)
        if show:
            head, text, btn = {
                "new": (f"Version {u.version} is out", f"You have {VERSION}", "Update"),
                "downloading": (f"Getting {u.version}", f"{u.percent}%  you can go on fishing", ""),
                "unpacking": (f"Getting {u.version}", "Almost there", ""),
                "ready": (f"Version {u.version} is ready", "Restarts Dexterity. Your settings stay.", "Restart"),
                "restarting": ("Restarting", "One moment", "")}.get(u.state, ("Update didn't work", u.text, "Try again"))
            self.up_head.configure(text=head)
            self.up_text.configure(text=text)
            if btn:
                self.up_btn.configure(text=btn)
                self.up_btn.pack(fill="x")
            else:
                self.up_btn.pack_forget()
            if not self.side_note.winfo_manager():
                self.side_note.pack(side="bottom", fill="x", padx=(22, 16))
        elif self.side_note.winfo_manager():
            self.side_note.pack_forget()
        if self.pages.done("Setup"):
            self.up_state.configure(text={"checking": "Looking...", "latest": f"You have the newest version ({VERSION})", "idle": f"You have {VERSION}",
                                          "error": u.text or "Could not look"}.get(u.state, f"Version {u.version} is out"))

    # ----------------------------------------------------------------- Setup
    def build_setup(self, page):
        self.page_title(page, "Setup", "Three steps and you're fishing.")
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        steps = (("1", "Open Fisch", "Stand at the water. Windowed or fullscreen both work."),
                 ("2", "Equip your rod", "Hold the rod yourself before pressing Start."),
                 ("3", f"Press {self.key('run')}", "Leave Rod on 'Auto' for any rod skin. Roblox is focused for you."))
        for num, head, text in steps:
            tk.Frame(f, bg=C["line"], height=1).pack(fill="x", padx=14, pady=(10, 0))
            r = ctk.CTkFrame(f, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=(14, 2))
            ctk.CTkLabel(r, text=num, width=44, height=30, anchor="nw", text_color=C["text"], font=FD(28, light=True)
                         ).pack(side="left", anchor="n")
            col = ctk.CTkFrame(r, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(col, text=head, text_color=C["text"], font=F(17, "bold"), height=24).pack(anchor="w")
            ctk.CTkLabel(col, text=text, text_color=C["muted"], font=F(12), justify="left", height=20,
                         wraplength=560).pack(anchor="w")
        yield
        self.header(f, "CHECK")
        self._shown.pop("check", None)
        self.check_lbl = ctk.CTkLabel(f, text="", text_color=C["text"], font=F(12), anchor="w")
        self.check_lbl.pack(fill="x", padx=14)
        self.button(f, "Run setup check  (window size, scaling, screen capture)",
                    self.run_setup_check).pack(fill="x", padx=14, pady=(6, 3))
        self.report_box = ctk.CTkFrame(f, fg_color="transparent", height=1)
        self.report_box.pack(fill="x", padx=14)
        self.header(f, "AUTO SCALE")
        ctk.CTkLabel(f, text=("Only if the macro doesn't react to your reel. Press the button, then hook a fish by hand with "
                              "a normal rod and move the bar a little. It finds the reel and fits the macro to your screen."),
                     text_color=C["muted"], font=F(11), justify="left", wraplength=600).pack(anchor="w", padx=14)
        r = ctk.CTkFrame(f, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(6, 3))
        self.scale_btn = self.button(r, "Auto scale", self.toggle_scale)
        self.scale_btn.pack(side="left", fill="x", expand=True)
        self.button(r, "Back to normal", self.reset_scale, width=130).pack(side="left", padx=(6, 0))
        self.scale_lbl = ctk.CTkLabel(f, text=self.scale_text(), text_color=C["text"], font=F(12), anchor="w",
                                      justify="left", wraplength=600)
        self.scale_lbl.pack(fill="x", padx=14)
        if self.scaler is not None:
            self.scale_btn.configure(text="Stop auto scale")
        self.header(f, "RECOMMENDED GAME SETTINGS")
        ctk.CTkLabel(f, text=("\u2022 Roblox app (not the browser), any size from 1280x720 up\n"
                              "\u2022 Fisch menu: Camera Shake off, Performance Mode on\n"
                              "\u2022 Turn off Higher Brightness / Higher Saturation\n"
                              "\u2022 HDR off in Windows if the setup check says capture is black\n"
                              "\u2022 Stand still at the water facing it, rod in slot 1"),
                     text_color=C["muted"], font=F(11), justify="left").pack(anchor="w", padx=14)
        yield
        self.header(f, "UPDATES")
        self.switch(f, "Update by itself", lambda: self.ui.get("auto_update", False), lambda v: self.ui.__setitem__("auto_update", v),
                    sub="Gets new versions from GitHub and starts them while you are not fishing. Off: it only tells you")
        r = self.row(f, "Version", None)
        self.button(r, "Check now", lambda: self.updater.check(), width=110).pack(side="right")
        self.up_state = ctk.CTkLabel(r, text="", text_color=C["muted"], font=F(12))
        self.up_state.pack(side="right", padx=12)
        self._up_shown = None
        yield
        self.header(f, "TEST")
        for txt, cmd in (("Test cast  (your character should cast)", self.test_cast),
                         ("Test shake  (presses Enter in Roblox)", self.test_shake),
                         ("Preview detection  (no clicks)", self.toggle_preview)):
            self.button(f, txt, cmd).pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(f, text=("Tip: start a reel by hand and press Preview - the live minigame on the "
                              "Home page should show your bar and the fish."),
                     text_color=C["muted"], font=F(11), justify="left", wraplength=600
                     ).pack(anchor="w", padx=14, pady=(10, 12))

    # ----------------------------------------------------------------- Keybinds
    def build_keys(self, page):
        self.page_title(page, "Keybinds", "They work while Roblox is in front, too.")
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        self.header(f, "KEYS")
        self.key_btns = {}
        for name, label, sub, usual in KEYBINDS:
            r = self.row(f, label, sub)
            if name != "stop":
                ctk.CTkButton(r, text="Clear", width=56, fg_color=C["card2"], hover_color=C["card2_h"],
                              text_color=C["text"], font=F(11),
                              command=lambda n=name: self.set_key(n, 0)).pack(side="right")
            self.key_btns[name] = ctk.CTkButton(r, text=self.key(name), width=130, fg_color=C["card2"],
                                                hover_color=C["card2_h"], text_color=C["text"], font=F(12, "bold"),
                                                command=lambda n=name: self.ask_key(n))
            self.key_btns[name].pack(side="right", padx=(0, 6 if name != "stop" else 62))
        self.key_lbl = ctk.CTkLabel(f, text="Click a key, then press the new one.", text_color=C["muted"], font=F(11), anchor="w")
        self.key_lbl.pack(fill="x", padx=14, pady=(6, 12))

    # ----------------------------------------------------------------- Angler
    def build_angler(self, page):
        self.page_title(page, "Auto Angler", "Does the Angler's fish quests for you, one after another.")
        cfg = self.ui.setdefault("angler", {})
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        self.header(f, "HOW IT WORKS")
        ctk.CTkLabel(f, text=("1. Catch some fish first: it hands in fish that are already in your bag.\n"
                              "2. Stand right next to an Angler, so that \"E Talk\" shows.\n"
                              f"3. Press Start and leave the mouse alone. {self.key('stop')} stops it any time.\n"
                              "It takes the quest, finds the fish, hands it in and waits for the next one (about 2 min)."),
                     text_color=C["muted"], font=F(11), justify="left").pack(anchor="w", padx=14)
        self.header(f, "OPTIONS")
        r = self.row(f, "How many quests", "0 = keep going until you stop it. If you don't have the fish, it stops and tells you which one")
        nv = tk.StringVar(value=str(cfg.get("count", 0)))
        ctk.CTkEntry(r, textvariable=nv, width=70, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="right")
        self.switch(f, "Also hand in special fish", lambda: cfg.get("special", False),
                    lambda v: cfg.__setitem__("special", bool(v)),
                    "Off: only plain fish are used, never shiny, big or mutated ones")
        yield
        self.angler_btn = ctk.CTkButton(f, text="\u25B6  Start Auto Angler", height=44, fg_color=C["accent"],
                                        hover_color=C["accent_h"], text_color=C["accent_t"], font=F(14, "bold"),
                                        command=lambda: self.toggle_angler(nv.get()))
        self.angler_btn.pack(fill="x", padx=14, pady=(16, 6))
        self.angler_lbl = ctk.CTkLabel(f, text="", text_color=C["text"], font=F(12), justify="left", wraplength=600)
        self.angler_lbl.pack(anchor="w", padx=14, pady=(0, 12))
        self._angler_tick(self.angler_btn, self.angler_lbl)

    def _angler_tick(self, btn, lbl):
        if not btn.winfo_exists():                 # the theme was changed: a new page has its own
            return
        a = self.angler
        if a is not None:
            on = a.running
            if self._angler_on and not on:
                self._angler_on = False
                self.root.attributes("-topmost", self.ui["topmost"] and not self.bot.is_running)
                if not self.bot.is_running and not a._stop.is_set():      # it ended by itself: show why
                    self.show("Angler")
                    self.root.lift()
                    self.root.bell()
            text = f"\u25A0  Stop  ({self.key('stop')})" if on else "\u25B6  Start Auto Angler"
            if btn.cget("text") != text:
                btn.configure(text=text)
            text = f"{a.message}\nQuests done: {a.done}" + (f" / {a.count}" if a.count else "")
            if lbl.cget("text") != text:
                lbl.configure(text=text, text_color=C["amber"] if a.missing and not on else C["text"])
        self.root.after(300, lambda: self._angler_tick(btn, lbl))

    def toggle_angler(self, count="0"):
        if self.angler is not None and self.angler.running:
            self.angler.stop()
            return
        try:
            n = int(str(count).strip() or 0)
            if not 0 <= n <= 9999:
                raise ValueError
        except ValueError:
            self.angler_lbl.configure(text="How many quests must be a number.", text_color=C["red"])
            return
        cfg = self.ui.setdefault("angler", {})
        cfg["count"] = n
        self.save()
        self.stop()                                # never two things clicking at once
        for tool in (self.appraiser, self.charger):
            if tool is not None:
                tool.stop()
        self.angler = AutoAngler(n, cfg.get("special", False), lambda m: self.root.after(0, lambda: self.log(m)))
        self.root.attributes("-topmost", False)    # this window must not cover the Angler's words
        self.angler.start()
        self.root.lower()
        self._angler_on = True
        self.log(f"Auto angler: started, {self.key('stop')} to stop")

    # ----------------------------------------------------------------- keybinds
    def key(self, name):
        return KEY_NAMES.get(self.ui["keys"][name], "not set")

    def key_codes(self):
        return tuple(vk for vk in self.ui["keys"].values() if vk)

    def ask_key(self, name):
        """The next key pressed in this window becomes the keybind."""
        self._key_done()
        self._key_wait, self._key_t = name, time.time()
        self.key_btns[name].configure(text="press a key...", fg_color=C["accent"], text_color=C["accent_t"])
        self.key_lbl.configure(text="F1-F8, F12, Insert, Delete, Home, End, Page Up / Down, Pause or the number pad. Esc = cancel.",
                               text_color=C["muted"])
        self.root.focus_force()
        self._key_bind = self.root.bind("<KeyPress>", self._key_pressed, add="+")

    def _key_done(self):
        if self._key_wait is None:
            return
        name, self._key_wait = self._key_wait, None
        self.root.unbind("<KeyPress>", self._key_bind)
        if self.hotkeys is not None:
            self.hotkeys.set_keys(self.key_codes())       # and forget what was pressed meanwhile
        if self.key_btns[name].winfo_exists():
            self.key_btns[name].configure(text=self.key(name), fg_color=C["card2"], text_color=C["text"])

    def _key_pressed(self, e):
        if self._key_wait is None:
            return
        vk, name = e.keycode, self._key_wait
        if vk == 0x1B:
            self._key_done()
            self.key_lbl.configure(text="Click a key, then press the new one.", text_color=C["muted"])
            return
        other = next((label for n, label, _, _ in KEYBINDS if n != name and self.ui["keys"][n] == vk), None)
        if vk not in KEY_NAMES or other:
            self.key_lbl.configure(text=f"{KEY_NAMES[vk]} is already used for: {other}" if other else
                                   "That key can't be used (Fisch, Roblox or typing needs it). Try another one.",
                                   text_color=C["red"])
            return
        self.set_key(name, vk)

    def set_key(self, name, vk):
        self._key_done()
        if self.ui["keys"][name] == vk:
            return
        self.ui["keys"][name] = vk
        self.save()
        if self.hotkeys is not None:
            self.hotkeys.set_keys(self.key_codes())
        self.log(f"Keybind: {next(b[1] for b in KEYBINDS if b[0] == name)} = {self.key(name)}")
        self.root.after(20, self.rebuild)                 # the keys are written in many places

    def hotkey(self, vk):
        name = next((n for n, k in self.ui["keys"].items() if k == vk), None)
        appraising = self.appraiser is not None and self.appraiser.running
        if name == "run":
            if self.angler is not None and self.angler.running:
                self.angler.stop()
            elif appraising:
                self.log(f"Auto Appraise is running: {self.key('stop')} stops it")
            else:
                self.toggle()
        elif name == "stop":
            self.stop()
            for tool in (self.appraiser, self.angler, self.scaler, self.charger):
                if tool is not None:
                    tool.stop()
        elif name == "appraise":
            if appraising:
                self.appraiser.stop()
                return
            self.pages["Auto Appraise"]                   # its texts live there
            self.appr_toggle()
        elif name == "angler":
            self.pages["Angler"]                          # its texts live there
            self.toggle_angler(self.ui.get("angler", {}).get("count", 0))

    # ----------------------------------------------------------------- Tuning
    def build_tuning(self, page):
        self.page_title(page, "Tuning", "Defaults are tested - change only if something is off.")
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        self.header(f, "GENERAL")
        self.select(f, "Speed", list(SPEEDS), self.ui["speed"], self.set_speed,
                    sub="How fast it casts and recasts")
        self.select(f, "Shake", list(SHAKE_MODES),
                    SHAKE_LABEL.get(self.cfg.auto_shake_mode, "Enter (recommended)"), self.set_shake,
                    sub="Enter just presses Enter - no UI navigation")
        self.switch(f, "Smooth reeling", lambda: self.cfg.reel_clicks == "smooth", self.set_smooth,
                    sub="The older way: long smooth holds. Off = quick little taps (default)")
        yield
        self.slider(f, "Max wait for a bite", "wait_timeout_sec", 4, 60, 56, lambda v: f"{v:.0f} s",
                    sub="Recasts after this long. Raise it for slow-lure rods.")
        self.slider(f, "Stop after N catches", "max_catches", 0, 500, 500,
                    lambda v: "never" if int(v) == 0 else f"{int(v)}")
        self.header(f, "THEME IMAGE")
        yield
        r = self.row(f, "Picture for this theme", "Any PNG/JPG/GIF you have - shown in the sidebar, on Credits and as the fish in the live reel")
        ctk.CTkButton(r, text="Reset", width=70, fg_color=C["card2"], hover_color=C["card2_h"],
                      text_color=C["text"], font=F(12), command=self.reset_art).pack(side="right")
        ctk.CTkButton(r, text="Choose image...", width=130, fg_color=C["accent"], hover_color=C["accent_h"],
                      text_color=C["accent_t"], font=F(12, "bold"),
                      command=self.pick_art).pack(side="right", padx=(0, 8))
        if C["flavor"].get("feed"):
            r = self.row(f, "Camera feed background", "Any picture you like behind the live view")
            ctk.CTkButton(r, text="Reset", width=70, fg_color=C["card2"], hover_color=C["card2_h"],
                          text_color=C["text"], font=F(12), command=lambda: self.pick_bg(reset=True)).pack(side="right")
            ctk.CTkButton(r, text="Choose image...", width=130, fg_color=C["accent"], hover_color=C["accent_h"],
                          text_color=C["accent_t"], font=F(12, "bold"),
                          command=self.pick_bg).pack(side="right", padx=(0, 8))
        self.header(f, "DISCORD WEBHOOK")
        r = self.row(f, "Webhook URL", "Discord channel > Edit > Integrations > Webhooks > Copy URL")
        wv = tk.StringVar(value=self.ui.get("webhook_url", ""))

        def on_url(*_):
            self.ui["webhook_url"] = wv.get().strip()
            self.save()
        wv.trace_add("write", on_url)
        ctk.CTkEntry(r, textvariable=wv, width=260, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(11), show="\u2022").pack(side="right")
        yield
        r = self.row(f, "Send every N catches", "Also sends a summary when you stop")
        ev_ = tk.StringVar(value=str(self.ui.get("webhook_every", 10)))

        def on_every(*_):
            try:
                self.ui["webhook_every"] = max(1, int(ev_.get()))
                self.save()
            except ValueError:
                pass
        ev_.trace_add("write", on_every)
        ctk.CTkEntry(r, textvariable=ev_, width=70, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="right")
        self.switch(f, "Attach a screenshot", lambda: self.ui.get("webhook_shot", True),
                    lambda v: self.ui.__setitem__("webhook_shot", v), sub="Picture of the Roblox window")
        r = self.row(f, "Test it", None)
        ctk.CTkButton(r, text="Send test message", width=160, fg_color=C["card2"], hover_color=C["card2_h"],
                      text_color=C["text"], font=F(12), border_width=1, border_color=C["border"],
                      command=lambda: self.send_webhook("Test from Dexterity - webhook works!", force=True)
                      ).pack(side="right")
        yield
        self.header(f, "AUTO EQUIP")
        self.switch(f, "Auto-equip rod", lambda: self.cfg.auto_equip,
                    self.set_auto_equip,
                    sub="On start: opens the Equipment Bag (key 2), searches the rod and equips it")
        self.row(f, "Which rod", "Set it in the EQUIP box on Home - each Rod preset remembers its own rod")
        yield
        self.header(f, "PERFECT CAST")
        self.switch(f, "Perfect cast", lambda: self.cfg.perfect_cast,
                    self.set_perfect,
                    sub="Holds the cast and lets go at the top of the power meter")
        self.slider(f, "Release point", "perfect_cast_target", 0.80, 0.99, 19, lambda v: f"{int(v * 100)}%",
                    sub="Lower it if casts land late, raise it if they land early")
        yield
        self.header(f, "REEL CONTROL")
        self.select(f, "Style", list(CONTROL_STYLES), self.ui["style"], self.set_style)
        self.slider(f, "Responsiveness (kp)", "kp", 0.8, 6.0, 52, lambda v: f"{v:.2f}")
        yield
        self.slider(f, "Braking (kd)", "kd", 0.05, 1.2, 46, lambda v: f"{v:.2f}")
        self.slider(f, "Follow fish speed", "fish_vel_weight", 0.0, 1.2, 24, lambda v: f"{v:.2f}")
        self.header(f, "OPTIONS")
        yield
        self.switch(f, "Low-end PC mode", lambda: self.cfg.low_perf,
                    lambda v: setattr(self.cfg, "low_perf", v),
                    sub="Lighter screen scanning, no animations, no debug screenshots")
        self.switch(f, "Anti-perfect catch", lambda: self.cfg.avoid_perfect_catch,
                    lambda v: setattr(self.cfg, "avoid_perfect_catch", v), sub="Slip off the fish once per catch")
        self.switch(f, "Keep this window on top", lambda: self.ui["topmost"], self.set_topmost)
        self.switch(f, "Button sounds", lambda: self.ui.get("sounds", True), lambda v: self.ui.__setitem__("sounds", v),
                    sub="Quiet clicks in this window. The fishing itself never makes a sound")
        r_ = self.row(f, "Sound volume")
        vol = ctk.CTkLabel(r_, text=f"{self.ui.get('sound_vol', 25)}%", text_color=C["accent"], font=F(12, "bold"), width=70, anchor="e")
        vol.pack(side="right")

        def on_vol(v):
            self.ui["sound_vol"] = int(round(v))
            vol.configure(text=f"{int(round(v))}%")
            self.save()
        sl = ctk.CTkSlider(f, from_=5, to=100, number_of_steps=19, command=on_vol, fg_color=C["card2"], progress_color=C["accent"],
                           button_color=C["accent"], button_hover_color=C["accent_h"], height=16)
        sl.set(self.ui.get("sound_vol", 25))
        sl.bind("<ButtonRelease-1>", lambda e: self.sound("tap"))
        sl.pack(fill="x", padx=14, pady=(0, 6))
        self.switch(f, "Status strip over the game", lambda: self.ui.get("strip", True),
                    lambda v: self.ui.__setitem__("strip", v), sub="One line of text at the top: what it does, your fish, the time")
        yield
        self.switch(f, "Save debug snapshots", lambda: self.ui.get("debug", True), self.set_debug,
                    sub="Saves a few minigame frames to fisch_debug\\v6 to help fix problems")
        self.header(f, "EASE OF USE")
        self.switch(f, "Pause when you leave Roblox", lambda: self.cfg.pause_when_unfocused,
                    lambda v: setattr(self.cfg, "pause_when_unfocused", v),
                    sub="Lets go of the mouse while you use another window; carries on when you click back")
        yield
        self.slider(f, "Re-check the rod after N dry casts", "unstick_after", 0, 10, 10,
                    lambda v: "off" if int(v) == 0 else f"{int(v)} casts",
                    sub="No bite that many times in a row: makes sure the rod is still held (re-equips with Auto-equip)")
        self.slider(f, "Stop after", "session_minutes", 0, 480, 96,
                    lambda v: "never" if int(v) == 0 else f"{int(v)} min",
                    sub="Ends the session between fish")
        self.switch(f, "Lower Roblox graphics on start", lambda: self.cfg.lower_graphics,
                    lambda v: setattr(self.cfg, "lower_graphics", v),
                    sub="Presses Shift+F10 a few times (needs Graphics Mode: Manual) - smoother on low-end PCs")
        yield
        self.switch(f, "Zoom the camera in on start", lambda: self.cfg.zoom_in_start,
                    lambda v: setattr(self.cfg, "zoom_in_start", v),
                    sub="Scrolls all the way in, then a little back out, like most Fisch macros")
        self.switch(f, "Webhook alert if Roblox closes", lambda: self.ui.get("webhook_crash", True),
                    lambda v: self.ui.__setitem__("webhook_crash", v),
                    sub="Pings your webhook when Roblox disappears while fishing (crash / disconnect)")
        self.header(f, "SETTINGS FILE")
        yield
        r = self.row(f, "Share or back up your settings", "Your webhook URL is never put in the file")
        ctk.CTkButton(r, text="Import...", width=90, fg_color=C["card2"], hover_color=C["card2_h"],
                      text_color=C["text"], font=F(12), command=self.import_settings).pack(side="right")
        ctk.CTkButton(r, text="Export...", width=90, fg_color=C["accent"], hover_color=C["accent_h"],
                      text_color=C["accent_t"], font=F(12, "bold"),
                      command=self.export_settings).pack(side="right", padx=(0, 8))
        self.header(f, "SPECIAL RODS")
        r = self.row(f, "Custom rod", "For rods and skins with their own bar: reel in one fish and Dexterity learns it")
        self.button(r, "Set up...", self.open_custom, width=110).pack(side="right")
        self.switch(f, "Halibut Harpoon: chase the (!) harpoons", lambda: self.cfg.halibut_auto_crit,
                    lambda v: setattr(self.cfg, "halibut_auto_crit", v),
                    sub="Halibut profile only: moves the bar under the (!) marks, keeps the fish inside")
        yield
        self.button(f, "Reset special-rod capture box", self.reset_roi).pack(fill="x", padx=14, pady=(6, 14))

    def build_log(self, page):
        head = ctk.CTkFrame(page, fg_color="transparent")
        head.pack(fill="x")
        tl = ctk.CTkFrame(head, fg_color="transparent")
        tl.pack(side="left", fill="x", expand=True)
        self.page_title(tl, "Log", "What the macro is doing.")
        self.button(head, "Open debug folder", self.open_debug, width=150).pack(side="right", padx=(8, 0))
        self.button(head, "Clear", self.clear_log, width=80).pack(side="right")
        self.logbox = ctk.CTkTextbox(page, fg_color=C["log_bg"], text_color=C["log_fg"],
                                     font=ctk.CTkFont("Consolas", 11), corner_radius=C["radius"],
                                     border_width=1, border_color=C["border"])
        self.logbox.pack(fill="both", expand=True)
        self.logbox.tag_config("time", foreground=C["muted"])
        self.logbox.tag_config("good", foreground=C["green"])
        self.logbox.tag_config("bad", foreground=C["red"])
        for line in self.log_lines:
            self._log_insert(line)
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def build_credits(self, page):
        box = self.card(page)
        box.pack(fill="both", expand=True)
        fl = C["flavor"]
        art = theme_art(130)
        if art is not None:
            ctk.CTkLabel(box, text="", image=art).pack(pady=(30, 0))
        ctk.CTkLabel(box, text=(fl.get("icon", "") + " " if fl.get("icon") else "") + "DEXTERITY",
                     font=F(46, "bold"), text_color=C["accent"]).pack(pady=(8 if art else 48, 0))
        ctk.CTkLabel(box, text="Fisch Auto Fish", font=F(16), text_color=C["muted"]).pack(pady=(0, 24))
        ctk.CTkLabel(box, text="CREATED BY", font=F(10, "bold"), text_color=C["muted"]).pack()
        ctk.CTkLabel(box, text=AUTHOR, font=F(32, "bold"), text_color=C["text"]).pack(pady=(0, 24))
        if BETA_TESTERS:
            ctk.CTkLabel(box, text="BETA TESTERS", font=F(10, "bold"), text_color=C["muted"]).pack()
            ctk.CTkLabel(box, text="  \u00b7  ".join(BETA_TESTERS), font=F(23, "bold"), text_color=C["text"],
                         wraplength=560).pack(pady=(2, 24))
        ctk.CTkLabel(box, text=f"Version {VERSION}", text_color=C["muted"], font=F(11)).pack()
        ctk.CTkLabel(box, text=("Reel controller & special-rod engine: Auto-Fishing-Beta by Hafizhvito "
                                "(MIT License)\ngithub.com/Hafizhvito/Auto-Fishing-Beta"),
                     text_color=C["muted"], justify="center", font=F(11)).pack(pady=(22, 0))


    def build_hud(self):
        self.hud = tk.Toplevel(self.root)
        self.hud.withdraw()
        self.hud.overrideredirect(True)
        self.hud.attributes("-topmost", True)
        self.hud.attributes("-alpha", 0.92)
        self._hud_at = None
        self.hud.configure(bg=C["side"])
        self.hud_lbl = tk.Label(self.hud, text="", bg=C["side"], fg=C["text"], padx=18, pady=7, font=(C["font"], 11))
        self.hud_lbl.pack()
        self.hud_on = False
        if IS_WIN:
            try:   # click-through, never takes focus
                import ctypes
                u = ctypes.windll.user32
                self.hud.update_idletasks()
                hwnd = u.GetParent(self.hud.winfo_id()) or self.hud.winfo_id()
                u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x80 | 0x20 | 0x80000)
            except Exception:
                pass

    # ----------------------------------------------------------------- settings actions
    def clear_log(self):
        self.log_lines = []
        try:
            self.logbox.configure(state="normal")
            self.logbox.delete("1.0", "end")
            self.logbox.configure(state="disabled")
        except Exception:
            pass

    def open_debug(self):
        try:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            if IS_WIN:
                os.startfile(str(DEBUG_DIR))
        except Exception as e:
            self.log(f"Could not open folder: {e}")

    def set_rod(self, label):
        mode = ROD_PROFILES[label]
        if self.bot.is_running:
            self.stop()
        self.cfg.detector_mode = mode
        if mode == "halibut_harpoon":
            self.cfg.halibut_auto_crit = True        # chase the (!) harpoon marks by default
            self.sync_switches()
        note = ""
        self.cfg.expected_bar_width = 0.0
        pre = self.ui.pop("preset_wait", None)       # [the preset's wait, the player's own wait]
        if isinstance(pre, list) and len(pre) == 2 and self.cfg.wait_timeout_sec == pre[0] \
                and type(pre[1]) in (int, float):
            self.cfg.wait_timeout_sec = float(pre[1])
        own_wait = self.cfg.wait_timeout_sec
        if is_preset(mode):
            _lab, _eq, lure, ctl, note = PRESET_BY_MODE[mode]
            self.cfg.expected_bar_width = bar_width_for(ctl)
            wt = wait_for_lure(lure)
            if wt:
                self.cfg.wait_timeout_sec = float(wt)
                self.ui["preset_wait"] = [float(wt), own_wait]
                note = (note + "; " if note else "") + f"bite wait {wt}s"
        if "wait_timeout_sec" in self.sliders:
            sl, val, fmt = self.sliders["wait_timeout_sec"]
            sl.set(self.cfg.wait_timeout_sec)
            val.configure(text=fmt(self.cfg.wait_timeout_sec))
        self.apply_equip_name(mode, self.equip_name_for(mode))
        if getattr(self, "equip_var", None) is not None:
            self._equip_sync = True
            self.equip_var.set(self.cfg.equip_rod)
            self._equip_sync = False
        self.auto_equip_for_rod(mode)
        self.sync_switches()
        self.save()
        self.bot = self.make_bot()
        self.log(f"Rod profile: {label}" + (f"  ({note})" if note else "")
                 + (f"  (auto-equip on: {self.cfg.equip_rod})" if self.cfg.auto_equip and self.cfg.equip_rod
                    else "" if self.cfg.auto_equip else "  (auto-equip off)"))
        if mode not in FISCH_ENGINE_MODES:
            self.log("Not used with this rod: perfect cast, hotbar item, rod re-check, graphics / zoom.")
        if mode == CUSTOM_MODE and not getattr(self, "_from_setup", False):
            self.open_custom()

    # ----------------------------------------------------------------- auto appraise (gamepass)
    def _or_key(self, name):
        return f" or {self.key(name)}" if self.ui["keys"][name] else ""

    def open_appraise(self):
        self.show("Auto Appraise")

    def build_appraise(self, page):
        cfg = self.ui.setdefault("appraise", {"count": 20, "delay": 2.5})
        foot = ctk.CTkFrame(page, fg_color=C["water"], corner_radius=0)              # always in sight
        foot.pack(side="bottom", fill="x")
        f = self.scroll(page)
        f.pack(fill="both", expand=True, padx=(26, 10), pady=(28, 0))
        self.page_title(f, "Auto Appraise", "Appraises one fish again and again until it gets a mutation you want. "
                                            "Needs the Appraise Anywhere gamepass.")

        def step(num, head, text):
            tk.Frame(f, bg=C["line"], height=1).pack(fill="x", padx=14, pady=(10, 0))
            r = ctk.CTkFrame(f, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=(14, 2))
            ctk.CTkLabel(r, text=num, width=44, height=30, anchor="nw", text_color=C["text"], font=FD(28, light=True)
                         ).pack(side="left", anchor="n")
            col = ctk.CTkFrame(r, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(col, text=head, text_color=C["text"], font=F(17, "bold"), height=24).pack(anchor="w")
            ctk.CTkLabel(col, text=text, text_color=C["muted"], font=F(12), justify="left", height=20, wraplength=620).pack(anchor="w")
            return col

        def line(col, label, sub=None):
            r = ctk.CTkFrame(col, fg_color="transparent")
            r.pack(fill="x", pady=(8, 0))
            ctk.CTkLabel(r, text=label, text_color=C["text"], font=F(12), height=20).pack(side="left")
            if sub:
                ctk.CTkLabel(r, text=sub, text_color=C["muted"], font=F(12), height=20).pack(side="left", padx=(8, 0))
            return r
        step("1", "Hold your fish",
             "Put it in your hotbar and hold it. Then open your bag and click the fish, so that you see the Appraise button.")
        col = step("2", "Show where the buttons are",
                   "Press Set, then rest your mouse on the button in Roblox for 3 seconds. Don't click. You only do this once.")
        status = {}
        for key, label, sub in (("appraise", "Appraise button", None),
                                ("confirm", "Yes / confirm button", "only if the game asks you to confirm")):
            r = line(col, label, sub)
            self.button(r, "Set", lambda k=key: pick(k, 3), width=72, height=34).pack(side="right")
            ctk.CTkButton(r, text="Clear", width=56, height=34, fg_color="transparent", hover_color=C["card2"],
                          text_color=C["muted"], font=F(12), command=lambda k=key: (cfg.pop(k, None), self.save(), refresh())
                          ).pack(side="right", padx=(0, 6))
            status[key] = ctk.CTkLabel(r, text="", text_color=C["muted"], font=F(12, "bold"), width=110, anchor="e")
            status[key].pack(side="right", padx=(0, 6))

        def refresh():
            for k, st in status.items():
                v = cfg.get(k)
                st.configure(text="\u2714 set" if v else "not set", text_color=C["accent"] if v else C["muted"])

        def pick(key, left):
            if not page.winfo_exists():
                return
            if left > 0:
                status[key].configure(text=f"hover... {left}", text_color=C["amber"])
                self.root.after(1000, lambda: pick(key, left - 1))
                return
            rect = find_roblox_client_rect() if IS_WIN else None
            pt = to_rel(rect, *get_cursor_pos()) if rect else None
            if pt is None:
                status[key].configure(text="not on Roblox", text_color=C["red"])
                return
            cfg[key] = list(pt)
            self.save()
            refresh()
        refresh()
        known = [n for group in (MUTATIONS, ATTRIBUTES, EVENT_MUTATIONS) for n, _ in group]
        have = cfg.get("wanted")
        cfg["wanted"] = [n for n in known if n in have] if isinstance(have, list) else []
        col = step("3", "Which mutations do you want to keep?",
                   "It stops as soon as your fish gets one of them. If you pick none, it never stops for a good one.")
        yield
        r = ctk.CTkFrame(col, fg_color="transparent")
        r.pack(fill="x", pady=(8, 6))
        picked = ctk.CTkLabel(r, text="", text_color=C["accent"], font=F(12, "bold"), height=28)

        def want(name):
            """Click = on / off; None = all off."""
            old = cfg["wanted"]
            cfg["wanted"] = [n for n in known if (n in old) != (n == name)] if name else []
            picked.configure(text=f"{len(cfg['wanted'])} picked")
            self.save()
            if name is None:
                checks.draw()
        groups = {"All year": MUTATIONS, "Shiny and size": ATTRIBUTES, "Events": EVENT_MUTATIONS}
        tabs = {}

        def tab(name):
            for n, (b, u) in tabs.items():
                b.configure(text_color=C["text"] if n == name else C["muted"])
                u.configure(bg=C["accent"] if n == name else C["air"])
            checks.set_items(groups[name])
        for name in groups:
            t = ctk.CTkFrame(r, fg_color="transparent")
            t.pack(side="left", padx=(0, 18))
            b = ctk.CTkButton(t, text=name, width=20, height=26, fg_color="transparent", hover_color=C["card2"],
                              text_color=C["muted"], font=F(12, "bold"), command=lambda n=name: tab(n))
            b.pack()
            u = tk.Frame(t, bg=C["air"], height=2)
            u.pack(fill="x", padx=5)
            tabs[name] = (b, u)
        ctk.CTkButton(r, text="Clear all", width=70, height=28, fg_color="transparent", hover_color=C["card2"],
                      text_color=C["muted"], font=F(12), command=lambda: want(None)).pack(side="right")
        picked.pack(side="right", padx=(0, 8))
        checks = self.appr_checks = Checks(col, MUTATIONS, lambda n: n in cfg["wanted"], want)
        self.appr_tab, self.appr_want = tab, want
        checks.pack(fill="x", pady=(0, 16))
        tab("All year")
        picked.configure(text=f"{len(cfg['wanted'])} picked")

        nv = self.appr_count = tk.StringVar(value=str(cfg.get("count", 20)))
        dv = self.appr_delay = tk.StringVar(value=str(cfg.get("delay", 2.5)))
        fr = ctk.CTkFrame(foot, fg_color="transparent")
        fr.pack(fill="x", padx=40, pady=(16, 16))
        btn = self.appr_btn = ctk.CTkButton(fr, text="", height=58, width=236, corner_radius=10 if C["radius"] else 0,
                                            fg_color=C["accent"], hover_color=C["accent_h"], text_color=C["accent_t"], font=FD(19))
        btn.pack(side="right", padx=(16, 0))
        ctk.CTkLabel(fr, text="4", width=44, height=30, anchor="nw", text_color=C["text"], font=FD(28, light=True)
                     ).pack(side="left", anchor="n")
        lf = ctk.CTkFrame(fr, fg_color="transparent")
        lf.pack(side="left", fill="x", expand=True)
        r = ctk.CTkFrame(lf, fg_color="transparent")
        r.pack(anchor="w")
        box = dict(width=58, height=34, border_width=0, corner_radius=8 if C["radius"] else 0, fg_color=C["card2"], text_color=C["text"], font=F(13))
        ctk.CTkLabel(r, text="Stop after", text_color=C["text"], font=F(17, "bold")).pack(side="left", padx=(0, 10))
        ctk.CTkEntry(r, textvariable=nv, **box).pack(side="left")
        ctk.CTkLabel(r, text="tries,", text_color=C["text"], font=F(12)).pack(side="left", padx=(8, 8))
        ctk.CTkEntry(r, textvariable=dv, **box).pack(side="left")
        ctk.CTkLabel(r, text="seconds apart", text_color=C["text"], font=F(12)).pack(side="left", padx=8)
        prog = self.appr_lbl = ctk.CTkLabel(lf, text="", text_color=C["muted"], font=F(12), wraplength=430, justify="left", height=20)
        prog.pack(anchor="w", pady=(5, 0))
        shown = {}                                       # this page's own: an old page may still be there for a moment

        def put(name, widget, **kw):
            if shown.get(name) != kw:
                shown[name] = kw
                widget.configure(**kw)
        said = [""]                                      # what was wrong with the numbers, until the next start

        def done(why):
            self._appr_ended = why

        def toggle():
            if self.appraiser is not None and self.appraiser.running:
                self.appraiser.stop()
                return
            if not cfg.get("appraise"):
                said[0] = "Set the Appraise button first (step 2)."
                return
            self.stop()                    # fishing, a countdown or an equip: never both at once
            for tool in (self.angler, self.charger):
                if tool is not None:
                    tool.stop()
            try:
                n, d = max(1, int(nv.get())), max(0.8, float(dv.get()))
                if not 0.8 <= float(dv.get() or 0) + 0.8 <= 3600:
                    raise ValueError
                cfg["count"], cfg["delay"] = n, d
            except ValueError:
                said[0] = "Tries and seconds must be numbers."
                return
            self.save()
            said[0] = self._appr_ended = ""
            self.appraiser = AutoAppraiser(tuple(cfg["appraise"]),
                                           tuple(cfg["confirm"]) if cfg.get("confirm") else None, None,
                                           cfg["count"], cfg["delay"],
                                           lambda m: self.root.after(0, lambda: self.log(m)), done,
                                           wanted=cfg["wanted"])
            self.root.attributes("-topmost", False)      # this window must not cover the bag
            self.appraiser.start()
            self.root.lower()
            self._appr_on = True
            self.log(f"Auto appraise: {cfg['count']} appraisals, {self.key('stop')} to stop")

        def tick():
            if not btn.winfo_exists():                   # the theme was changed: a new page has its own
                return
            a = self.appraiser
            on = a is not None and a.running
            if self._appr_on and not on:                 # it ended: show why
                self._appr_on = False
                self.root.attributes("-topmost", self.ui["topmost"] and not self.bot.is_running)
                if not self.bot.is_running and self._appr_ended != "stopped":
                    self.show("Auto Appraise")
                    self.root.lift()
            text = f"\u25A0   Stop   {self.key('stop')}" if on else "\u25B6   Start appraising" + \
                (f"   {self.key('appraise')}" if self.ui["keys"]["appraise"] else "")
            put("btn", btn, text=text, fg_color=C["text"] if on else C["accent"],
                hover_color=blend(C["text"], C["air"], 0.12) if on else C["accent_h"], text_color=C["air"] if on else C["accent_t"])
            text, bad = "Each try costs C$. Keep the bag open and leave the mouse alone.", False
            if said[0]:
                text, bad = said[0], True
            elif a is not None:
                seen, why = getattr(a, "last_seen", ""), self._appr_ended
                looking = on and not a.done and not seen and cfg["wanted"]
                bad = not (on or why in ("", "done", "stopped") or why.startswith(("got ", "it already has ")))
                text = f"Appraised {a.done} / {a.count}" + ("  - looking at your fish..." if looking else "" if on
                                                            else f"  - {why or 'finished'}") + (f"   \u00b7   {seen}" if seen else "")
            put("lbl", prog, text=text, text_color=C["red"] if bad else C["text"] if a is not None else C["muted"])
            self.root.after(300, tick)
        btn.configure(command=toggle)
        self.appr_toggle = toggle
        tick()

    # ----------------------------------------------------------------- a rod profile of the player's own
    def open_custom(self):
        """Set up a rod with its own bar: reel in one fish by hand, say yes. Clicking colours is only the backup."""
        if getattr(self, "cust_win", None) is not None:
            try:
                self.cust_win.deiconify()
                self.cust_win.lift()
                return
            except Exception:
                self.cust_win = None
        import numpy as np
        from PIL import Image, ImageTk
        from autofisch.learnrod import NEED, by_hand, learn
        w = ctk.CTkToplevel(self.root)
        w.title(f"{APP_NAME} - Custom rod")
        w.geometry("700x430")
        self.paint_first(w)
        w.configure(fg_color=C["bg"])
        w.transient(self.root)               # stays above the macro, but not above the game
        self.cust_win = w
        st = {"rec": None, "shots": [], "size": None, "job": 0, "res": None, "i": 0, "k": 1.0, "step": "",
              "bar": [], "fish": [], "ids": [], "skin": False}
        names = {m: n for m, n in DEFAULT_EQUIP.items() if n and m != AUTO}
        live = lambda: self.cust_win is w

        def quiet():                         # nothing of the last step goes on
            st["job"] += 1
            for a in st["ids"]:
                try:
                    w.after_cancel(a)
                except Exception:
                    pass
            st["ids"] = []
            if st["rec"] is not None:
                st["rec"].stop()
                st["rec"] = None
                self.root.attributes("-topmost", self.ui["topmost"])

        def closed():
            quiet()
            self.cust_win = None
            w.destroy()
        w.protocol("WM_DELETE_WINDOW", closed)
        box = ctk.CTkFrame(w, fg_color=C["card"], corner_radius=C["radius"])
        box.pack(fill="both", expand=True, padx=12, pady=12)
        head = ctk.CTkLabel(box, text="", text_color=C["text"], font=F(19, "bold"))
        head.pack(pady=(18, 2), padx=20)
        sub = ctk.CTkLabel(box, text="", text_color=C["muted"], font=F(13), justify="center", wraplength=610)
        sub.pack(padx=20)
        pic = tk.Canvas(box, width=640, height=206, bg=C["card2"], highlightthickness=0)
        sl = ctk.CTkSlider(box, from_=0, to=1, number_of_steps=1, button_color=C["accent"], progress_color=C["accent"],
                           button_hover_color=C["accent_h"], fg_color=C["card2"], width=640,
                           command=lambda v: look(int(round(v))))
        foot = ctk.CTkFrame(box, fg_color="transparent")
        foot.pack(side="bottom", pady=(8, 18))

        def step(name, title, text, buttons, picture=False, slider=False):
            st["step"] = name
            head.configure(text=title)
            sub.configure(text=text)
            pic.pack_forget()
            sl.pack_forget()
            if picture:
                pic.pack(pady=(12, 4))
                pic.configure(cursor="tcross" if name == "click" else "")
            if slider:
                sl.pack(pady=(2, 0))
            for ch in foot.winfo_children():
                ch.destroy()
            for i, (label, cmd) in enumerate(buttons):
                b = self.button(foot, label, cmd, width=190 if i == 0 else 150)
                if i == 0:
                    b.configure(fg_color=C["accent"], hover_color=C["accent_h"], text_color=C["accent_t"],
                                font=F(14, "bold"), height=44)
                b.pack(side="left", padx=6)

        def look(i, hit=None):
            """Shows one picture, with what was found in it."""
            if not st["shots"]:
                return
            st["i"] = i = max(0, min(len(st["shots"]) - 1, i))
            im = Image.fromarray(custom_unpack(st["shots"][i]))
            st["arr"], st["k"] = np.asarray(im), im.width / 640
            hh = int(im.height / st["k"])
            pic.configure(height=hh)
            pic.delete("all")
            st["img"] = ImageTk.PhotoImage(im.resize((640, hh)), master=pic)
            pic.create_image(0, 0, image=st["img"], anchor="nw")
            if hit:
                a, b, x, (y0, y1) = hit
                q = 1 / st["k"]
                pic.create_rectangle(a * q, y0 * q - 2, b * q, y1 * q + 2, outline="#39ff6a", width=3)
                pic.create_line(x * q, y0 * q - 16, x * q, y1 * q + 16, fill="#ff3df0", width=3)

        def start():
            quiet()
            st["skin"] = False
            known = custom_ready(self.cfg.custom_rod)
            step("start", "Set up your rod", ("Your rod is set up already. Do it again if it doesn't fish well.\n\n" if known else "")
                 + "Press Start, then hook a fish and reel it in by hand.\n"
                   "Dexterity watches and finds your bar and the fish by itself.", [("Start", record)])

        def record():
            quiet()
            self.stop()
            self.root.attributes("-topmost", False)          # don't cover the reel
            st["rec"] = rec = CustomRecorder(find_roblox_client_rect)
            rec.start()
            step("watch", "Go reel in one fish by hand", "I'm watching. It goes on by itself once you caught it.",
                 [("I'm done", done), ("Cancel", start)])
            tick()

        def tick():
            rec = st["rec"]
            if rec is None or not live():
                return
            mode = None if st["skin"] else held_rod(list(rec.held), names)
            if mode in PROFILE_LABEL:
                quiet()
                w.deiconify()
                w.lift()
                step("have", "I know this rod", f"You're holding a rod Dexterity already has a profile for:\n"
                     f"{PROFILE_LABEL[mode]}\n\nThere's nothing to set up.",
                     [("Yes, use it", lambda: use(mode)), ("It has its own bar skin", own_skin)])
                return
            if rec.caught:
                done()
                return
            sub.configure(text=rec.error or "I'm watching. It goes on by itself once you caught it.")
            st["ids"] = [w.after(300, tick)]

        def own_skin():
            st["skin"] = True
            record()

        def done():
            rec = st["rec"]
            quiet()
            st["shots"], st["size"], st["bar"], st["fish"] = list(rec.shots), rec.size, [], []
            w.deiconify()
            w.lift()
            if len(st["shots"]) < NEED:
                step("none", "I didn't see a reel", rec.error or "That was too short. Press Start before you hook the fish.",
                     [("Try again", record)])
                return
            work("Looking at your reel...", lambda frames, W, H, stop: learn(frames, W, H, stop),
                 keep=bool(self.ui.get("debug")))

        def work(title, fn, keep=False):
            """Away from the window's own thread."""
            st["job"] += 1
            job, shots, size, out = st["job"], list(st["shots"]), st["size"], []
            step("think", title, "This takes a few seconds.", [])

            def run():
                if keep:
                    try:                         # to look at when it didn't work; only the newest one is kept
                        d = DEBUG_DIR.parent / "setup"
                        d.mkdir(parents=True, exist_ok=True)
                        for p in d.glob("reel_*.jpg"):
                            p.unlink()
                        for i, s in enumerate(shots):
                            (d / f"reel_{i:02d}.jpg").write_bytes(s)
                    except OSError:
                        pass
                try:
                    out.append(fn([custom_unpack(s) for s in shots], *size, lambda: st["job"] != job))
                except Exception as e:
                    self.last_custom_error = repr(e)
                    out.append(None)

            def wait():
                if st["job"] != job or not live():
                    return
                if out:
                    ask(out[0])
                else:
                    st["ids"] = [w.after(100, wait)]
            threading.Thread(target=run, daemon=True).start()
            wait()

        def ask(res):
            st["res"] = res
            if res is None:
                mine = bool(st["bar"])
                click_step("I couldn't follow those colors. See-through bars change color all the time.\n"
                           "Try another spot of the bar." if mine else "I couldn't find it by myself. Show me:")
                return
            if res.mode == CUSTOM_MODE:
                more = "The green box should be on your bar and the pink line on the fish."
            else:
                name = PROFILE_LABEL.get(res.mode, res.mode)
                name = "Auto / any rod" if res.mode == AUTO else name
                more = f"Dexterity can read this reel already, with the profile \"{name}\"."
            step("ask", "Is this right?", more, [("Yes, use it", yes), ("No, I'll show you", lambda: click_step("")),
                                                 ("Start over", start)], picture=True)
            film([i for i, h in enumerate(res.hits) if h is not None], 0)

        def film(ix, n):
            if st["step"] != "ask" or not live():
                return
            i = ix[n % len(ix)]
            look(i, st["res"].hits[i])
            st["ids"] = [w.after(330, lambda: film(ix, n + 1))]

        def yes():
            use(st["res"].mode, st["res"].profile)

        def use(mode, profile=None):
            if mode == CUSTOM_MODE:
                self.cfg.custom_rod = custom_clean(profile)
                self.save()
            label = PROFILE_LABEL[mode]
            closed()
            self._from_setup = True
            try:
                self.set_rod(label)
                self.rebuild_rod(label)
            finally:
                self._from_setup = False
            self.log("Your rod is set up. Start when you're ready.")

        def click_step(why):
            quiet()
            n, res = len(st["shots"]), st["res"]
            st["bar"], st["fish"] = [], []
            sl.configure(to=max(1, n - 1), number_of_steps=max(1, n - 1))
            sl.set(res.best if res else n // 2)
            step("click", "Click your bar", (why + "\n" if why else "") + "Move the slider until you see the reel, then click the bar.",
                 [("Start over", start)], picture=True, slider=True)
            look(res.best if res else n // 2)

        def click(ev):
            if st["step"] != "click":
                return
            arr, x, y = st["arr"], int(ev.x * st["k"]), int(ev.y * st["k"])
            if not (0 <= x < arr.shape[1] and 0 <= y < arr.shape[0]):
                return
            if not st["bar"]:
                rows = custom_rows(arr, x, y, st["size"][1])
                if not on_reel(rows[0]):
                    sub.configure(text="That's not on the reel. Move the slider until you see the reel, then click the bar.")
                    return
                st["bar"], st["rows"] = [custom_pick(arr, x, y)], rows
                mark(ev, "bar")
                head.configure(text="Now click the fish")
                sub.configure(text="Click the thin line that moves over the bar.")
                return
            c = custom_pick(arr, x, y)
            if max(abs(a - b) for a, b in zip(c, st["bar"][0])) < 12:
                sub.configure(text="That's the bar's color. Click right on the thin line, or move the slider.")
                return
            st["fish"] = [c]
            mark(ev, "fish")
            bar, fish, rows = list(st["bar"]), list(st["fish"]), st["rows"]
            work("Checking your colors...", lambda frames, W, H, stop: by_hand(frames, W, H, bar, fish, rows, stop))

        def mark(ev, tag):
            pic.create_oval(ev.x - 7, ev.y - 7, ev.x + 7, ev.y + 7, outline="#39ff6a" if tag == "bar" else "#ff3df0", width=3)
        pic.bind("<Button-1>", click)
        start()

    def rebuild_rod(self, label):
        """Show a rod that was picked elsewhere in the list on Home."""
        sel = getattr(self, "rod_sel", None)
        if sel is not None:
            try:
                sel.set(label)
            except Exception:
                pass

    # ----------------------------------------------------------------- auto scale
    def scale_text(self):
        fit = self.cfg.reel_fit
        if not fit:
            return "Now: normal"
        return f"Now: reel {100 * fit[4]:.0f}% wide, {100 * fit[5]:.0f}% high, for a {fit[0]:.0f}x{fit[1]:.0f} window"

    def _scale_say(self, text):
        try:
            self.scale_lbl.configure(text=text)
        except Exception:                        # the page was built anew
            pass

    def _scale_busy(self, on):
        try:
            self.scale_btn.configure(text="Stop auto scale" if on else "Auto scale")
        except Exception:
            pass

    def toggle_scale(self):
        """Watches the game for a reel the player fishes by hand; no clicks, no keys."""
        if self.scaler is not None:
            self.scaler.stop()
            return
        self.stop()
        for tool in (self.appraiser, self.angler):
            if tool is not None:
                tool.stop()

        def later(call, *a):
            try:
                self.root.after(0, lambda: call(*a))
            except Exception:                    # the window was closed meanwhile
                pass
        self.scaler = me = AutoScale(find_roblox_client_rect,
                                     lambda fit, text: later(self._scale_done, me, fit, text),
                                     lambda text: later(self._scale_say, text))
        self._scale_busy(True)
        self.log("Auto scale: hook a fish by hand now")
        me.start()

    def _scale_done(self, scaler, fit, text):
        if self.scaler is not scaler:
            return
        self.scaler = None
        self._scale_busy(False)
        if fit is not None:
            self.cfg.reel_fit = [] if fit == [fit[0], fit[1], 0.0, 0.0, 1.0, 1.0] else fit
            self.save()
        self._scale_say(text)
        self.log("Auto scale: " + text)

    def reset_scale(self):
        if self.scaler is not None:
            self.scaler.stop()
        self.cfg.reel_fit = []
        self.save()
        self._scale_say(self.scale_text())
        self.log("Auto scale: back to normal")

    def run_setup_check(self):
        self.pages["Setup"]                          # the report goes on that page
        for ch in list(self.report_box.winfo_children()):
            ch.destroy()
        try:
            rows = setup_report() if IS_WIN else [("warn", "Windows only")]
        except Exception as e:
            rows = [("bad", f"Check failed: {e}")]
        icon = {"ok": ("\u2714", C["green"]), "warn": ("\u26A0", C["amber"]), "bad": ("\u2716", C["red"])}
        for st, text in rows:
            ic, col = icon.get(st, icon["warn"])
            ctk.CTkLabel(self.report_box, text=f"{ic}  {text}", text_color=col, font=F(12),
                         anchor="w", justify="left", wraplength=600).pack(fill="x")
        bad = sum(1 for st, _ in rows if st == "bad")
        self.log("Setup check: " + ("all good" if not bad else f"{bad} problem(s) - see Setup page"))

    EXPORT_UI = ("theme", "speed", "style", "topmost", "debug", "equip_names", "webhook_every",
                 "webhook_shot", "webhook_crash", "preset_equip")

    def export_settings(self):
        path = filedialog.asksaveasfilename(parent=self.root, title="Export settings",
                                            defaultextension=".json", initialfile="dexterity_settings.json",
                                            filetypes=[("Dexterity settings", "*.json")])
        if not path:
            return
        from dataclasses import asdict
        ui = {k: v for k, v in self.ui.items()
              if k in self.EXPORT_UI}
        data = {"dexterity": VERSION, "engine": asdict(self.cfg), "ui": ui}
        data["engine"].pop("reel_fit", None)         # belongs to this screen
        try:
            Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
            self.log(f"Settings exported to {Path(path).name}")
        except Exception as e:
            messagebox.showerror("Export failed", str(e), parent=self.root)

    def import_settings(self):
        path = filedialog.askopenfilename(parent=self.root, title="Import settings",
                                          filetypes=[("Dexterity settings", "*.json")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not (isinstance(data.get("engine"), dict)
                                                  or isinstance(data.get("ui"), dict)):
                raise ValueError("It isn't a Dexterity settings file.")
            before = replace(self.cfg)
            eng = data.get("engine") if isinstance(data.get("engine"), dict) else {}
            valid = AppConfig.__dataclass_fields__.keys()
            for k, v in eng.items():
                if k in valid and k not in ("roi", "tutorial_seen", "reel_fit"):
                    cur = getattr(self.cfg, k)
                    if cur is None or isinstance(v, type(cur)) or (isinstance(cur, float) and isinstance(v, int)):
                        setattr(self.cfg, k, v)
            clean_config(self.cfg, before)
            new = data.get("ui") if isinstance(data.get("ui"), dict) else {}
            if not (isinstance(new.get("theme"), str) and new["theme"] in THEMES):
                new.pop("theme", None)
            clean_ui(self.ui)
            if "auto_equip" in eng:                  # who turned it on comes with the file too
                self.ui.pop("preset_equip", None)
            self.ui.update({k: v for k, v in clean_ui({**self.ui, **new}).items() if k in self.EXPORT_UI})
        except Exception as e:
            messagebox.showerror("Import failed", f"That file couldn't be read.\n{e}", parent=self.root)
            return
        self.stop()
        self.save()
        self.bot = self.make_bot()
        self.log(f"Settings imported from {Path(path).name}")
        self.rebuild()

    def set_speed(self, label):
        ch, rd, pc, gr = SPEEDS[label]
        self.cfg.cast_hold_sec, self.cfg.recast_delay_sec = ch, rd
        self.cfg.post_cast_delay_sec, self.cfg.reel_end_grace_sec = pc, gr
        self.ui["speed"] = label
        self.save()

    def set_style(self, label):
        kp, kd, fv = CONTROL_STYLES[label]
        self.cfg.kp, self.cfg.kd, self.cfg.fish_vel_weight = kp, kd, fv
        self.ui["style"] = label
        for attr in ("kp", "kd", "fish_vel_weight"):
            if attr not in self.sliders:
                continue
            s, lbl, fmt = self.sliders[attr]
            s.set(getattr(self.cfg, attr))
            lbl.configure(text=fmt(getattr(self.cfg, attr)))
        self.save()

    def set_smooth(self, on):
        self.cfg.reel_clicks = "smooth" if on else "spam"
        self.log("Reeling: " + ("smooth" if on else "quick taps"))

    def set_shake(self, label):
        self.cfg.auto_shake_mode = SHAKE_MODES[label]
        self.save()

    def set_topmost(self, v):
        self.ui["topmost"] = v
        self.root.attributes("-topmost", v)

    def set_debug(self, v):
        self.ui["debug"] = v
        if isinstance(self.bot, FischEngine):
            self.bot.debug_dir = self.bot._debug_home = DEBUG_DIR if v else None

    def reset_roi(self):
        self.cfg.roi = RoiConfig()
        self.save()
        self.log("Special-rod capture box reset.")

    # ----------------------------------------------------------------- discord
    def send_webhook(self, text, force=False):
        url = (self.ui.get("webhook_url") or "").strip()
        if not url.startswith("https://") or "/api/webhooks/" not in url:
            if force:
                self.log("Paste a Discord webhook URL first (Tuning > Discord webhook).")
            return
        shot = bool(self.ui.get("webhook_shot", True))

        def work():
            import urllib.request
            import uuid
            try:
                png = None
                if shot and IS_WIN:
                    try:
                        import io
                        import mss
                        from PIL import Image
                        rect = find_roblox_client_rect()
                        if rect:
                            with mss.mss() as sct:
                                g = sct.grab({"left": rect[0], "top": rect[1], "width": rect[2], "height": rect[3]})
                            im = Image.frombytes("RGB", g.size, g.rgb)
                            im.thumbnail((1280, 1280))
                            buf = io.BytesIO()
                            im.save(buf, "PNG")
                            png = buf.getvalue()
                    except Exception:
                        png = None
                payload = {"username": "Dexterity", "embeds": [{
                    "title": "Dexterity \u00b7 Fisch", "description": text, "color": 0x22d3ee,
                    "footer": {"text": f"by {AUTHOR}"}}]}
                if png:
                    payload["embeds"][0]["image"] = {"url": "attachment://catch.png"}
                    b = uuid.uuid4().hex
                    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
                            f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n"
                            f"--{b}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"catch.png\"\r\n"
                            f"Content-Type: image/png\r\n\r\n").encode() + png + f"\r\n--{b}--\r\n".encode()
                    ctype = f"multipart/form-data; boundary={b}"
                else:
                    body = json.dumps(payload).encode()
                    ctype = "application/json"
                req = urllib.request.Request(url, data=body, method="POST",
                                             headers={"Content-Type": ctype, "User-Agent": "Dexterity/7 (+fisch)"})
                urllib.request.urlopen(req, timeout=12).read()
                if force:
                    self.root.after(0, lambda: self.log("Webhook sent."))
            except Exception as e:
                # some errors quote the address (it is a secret): only show safe ones
                msg = f"HTTP {e.code}" if hasattr(e, "code") else (
                    "that URL isn't valid" if isinstance(e, (ValueError, http.client.InvalidURL)) else
                    "no answer from Discord" if isinstance(e, OSError) else type(e).__name__)
                self.root.after(0, lambda: self.log(f"Webhook failed: {msg}"))
        threading.Thread(target=work, daemon=True).start()

    def _webhook_summary(self, tel, header):
        lost = getattr(tel, "lost", 0)
        el = (time.time() - self.started_at) if self.started_at else 0
        rate = int(max(0, tel.catches - self._session_c0) / (el / 3600)) if el > 60 else 0
        hh, rem = divmod(int(el), 3600)
        return (f"**{header}**\nCaught: **{tel.catches}**   Got away: {lost}\n"
                f"Per hour: {rate}   Runtime: {hh}:{rem // 60:02d}\n"
                f"Perfect casts: {getattr(tel, 'perfect_casts', 0)}")

    def pick_art(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title="Pick an image for this theme",
                                          filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp")])
        if not path:
            return
        try:
            from PIL import Image
            im = Image.open(path).convert("RGBA")
            im.thumbnail((512, 512))                 # first: cutting a full-size photo takes minutes
            im = _cut_white_bg(im)
            CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
            safe = "".join(ch for ch in self.ui["theme"] if ch.isalnum()) or "theme"
            dest = CUSTOM_DIR / f"{safe}.png"
            im.save(dest)
        except Exception as e:
            self.log(f"Couldn't load that image: {e}")
            return
        CUSTOM_ART[self.ui["theme"]] = str(dest)
        _ART_CACHE.clear()
        self.__dict__.pop("_sprites", None)          # same file name, new picture
        self.ui["custom_art"] = dict(CUSTOM_ART)
        self.save()
        self.log("Theme image set.")
        self.root.after(20, self.rebuild)

    def pick_bg(self, reset=False):
        bgs = dict(self.ui.get("custom_bg") or {})
        if reset:
            bgs.pop(self.ui["theme"], None)
        else:
            from tkinter import filedialog
            path = filedialog.askopenfilename(parent=self.root, title="Pick a background picture",
                                              filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp")])
            if not path:
                return
            try:
                from PIL import Image
                im = Image.open(path).convert("RGB")
                im.thumbnail((1920, 1080))
                CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
                safe = "".join(ch for ch in self.ui["theme"] if ch.isalnum()) or "theme"
                dest = CUSTOM_DIR / f"{safe}_bg.png"
                im.save(dest)
            except Exception as e:
                self.log(f"Couldn't load that image: {e}")
                return
            bgs[self.ui["theme"]] = str(dest)
        self.ui["custom_bg"] = bgs
        self.save()
        self._feed_size = None
        self.log("Feed background " + ("reset." if reset else "set."))

    def reset_art(self):
        CUSTOM_ART.pop(self.ui["theme"], None)
        _ART_CACHE.clear()
        self.ui["custom_art"] = dict(CUSTOM_ART)
        self.save()
        self.root.after(20, self.rebuild)

    def set_theme(self, name):
        self.ui["theme"] = name
        self.save()
        self.root.after(20, self.rebuild)

    @staticmethod
    def _parts(tops):
        """The controls inside old frames one by one, then the frames themselves."""
        def inside(w):
            for ch in reversed(w.winfo_children()):      # last first: nothing has to move up
                if isinstance(ch, ctk.CTkFrame):
                    yield from inside(ch)
                elif isinstance(ch, (ctk.CTkLabel, ctk.CTkButton, ctk.CTkSwitch, ctk.CTkSlider, ctk.CTkEntry)):
                    yield ch
                elif isinstance(ch, (tk.Frame, tk.Canvas)):        # a scrolling page keeps its rows in here
                    yield from inside(ch)
        for w in tops:
            yield from inside(w)
        yield from tops

    def _sweep(self, parts):
        """Delete hidden old widgets for a few ms at a time, so the window never freezes."""
        end = time.perf_counter() + 0.008
        try:
            for w in parts:
                w.destroy()
                if time.perf_counter() > end:
                    self.root.after(12, lambda: self._sweep(parts))
                    return
        except tk.TclError:                  # another theme switch (or closing) already deleted them all
            pass

    def rebuild(self):
        if self.rebuilding:                          # picked another one while this one is drawn
            self.root.after(50, self.rebuild)
            return
        self.rebuilding = True
        try:
            self._rebuild()
        finally:
            self.rebuilding = False

    def _draw_unseen(self, longest=0.6):
        """Draw the new look while the old one is still in view: only drawing, no timers or keys."""
        end = time.perf_counter() + longest
        self.root.update_idletasks()
        while time.perf_counter() < end and self.root.tk.dooneevent(
                _tkinter.WINDOW_EVENTS | _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT):
            pass

    def _title_bar(self):
        """Dark or light title bar, like the theme."""
        if IS_WIN:
            try:
                import ctypes
                h, on = ctypes.windll.user32.GetParent(self.root.winfo_id()), ctypes.c_int(C["mode"] == "dark")
                ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(h), 20, ctypes.byref(on), 4)
            except Exception:
                pass

    def _rebuild(self):
        if Select._open is not None:
            Select._open.close()
        apply_theme(self.ui["theme"])
        try:
            self.hud.destroy()
        except Exception:
            pass
        old = []
        for w in self.root.winfo_children():
            if w.winfo_manager() == "grid":
                old.append(w)                        # stays in view until the new look is ready
            else:
                w.destroy()
        if ctk.get_appearance_mode().lower() != C["mode"]:
            calls = ctk.AppearanceModeTracker.callback_list      # don't recolour the old look first
            calls[:] = [f for f in calls if getattr(f, "__self__", None) is self.root]
            self.root._deactivate_windows_window_header_manipulation = True     # it hides the window for that
            self._title_bar()
        ctk.set_appearance_mode(C["mode"])
        self.set_icon()
        self.sliders = {}
        self.build()
        if self.unseen:
            self._tick_ui()                          # its numbers and texts too
            self._draw_unseen()
            for w in self.unseen:
                keep_drawn(w)
        self.root.configure(fg_color=C["bg"])
        for w in old:
            w.grid_remove()                          # deleted bit by bit later (it's slow)
        if old:
            self.root.after(60, lambda: self._sweep(self._parts(old)))

    # ----------------------------------------------------------------- run control
    def toggle(self):
        if self.starting or self._equip_pending or (self.bot.is_running and not self.preview):
            self.stop()
        else:
            self.start()

    def start(self):
        if IS_WIN and find_roblox_client_rect() is None:
            messagebox.showwarning("Roblox not found", "Open Fisch in Roblox first.", parent=self.root)
            return
        if self.cfg.auto_equip and not self.cfg.equip_rod.strip() and self.cfg.detector_mode == AUTO:
            self.show("Home")                             # which rod? it can't know
            self.root.lift()
            self.equip_ent.focus_set()
            self.log("Type your rod's name on Home first, or turn Auto-equip off.")
            return
        self.save()
        self.stop()                    # preview, an old countdown or an old equip
        for tool in (self.appraiser, self.angler, self.scaler, self.charger):
            if tool is not None:
                tool.stop()
        self.starting = 3
        self.countdown()

    def countdown(self):
        self._count_id = None
        if not self.starting:
            return
        if self.starting > 1:
            self.status.configure(text=f"Starting in {self.starting - 1}...  Equip your rod!",
                                  text_color=C["amber"])
            self.starting -= 1
            self._count_id = self.root.after(1000, self.countdown)
            return
        if self._equip_th is not None and self._equip_th.is_alive():
            self._count_id = self.root.after(100, self.countdown)      # cancelled equip still winding down
            return
        self.starting = 0
        self._session, self._session_c0 = True, self.bot.get_telemetry().catches
        self.root.attributes("-topmost", False)
        self.started_at = time.time()
        if self.cfg.auto_equip and self.cfg.detector_mode not in FISCH_ENGINE_MODES and IS_WIN:
            # the special-rod engine has no equip step of its own: do it once, then start
            eng = self._equip_eng = FischEngine(self.cfg, None)
            def equip_then_start():
                try:
                    rect = find_roblox_client_rect()
                    if rect:
                        import mss
                        with mss.mss() as sct:
                            eng._equip_from_bag(rect, sct)
                            # the bag only equips it: take it out of slot 1 like the Auto engine does
                            if eng._sleep(0.4):
                                eng._ensure_rod(sct, rect, equip_first=False)
                except Exception as e:
                    msg = str(e)
                    self.root.after(0, lambda: self.log(f"Auto-equip failed: {msg}"))

                def go():
                    if self._equip_pending and self._equip_eng is eng:   # not cancelled with F7 meanwhile
                        self._equip_pending = False
                        self.bot.start(preview_only=False)
                        self.log("Started.")
                self.root.after(0, go)
            self._equip_pending = True
            self.log(f"Equipping {self.cfg.equip_rod}...")
            self._equip_th = threading.Thread(target=equip_then_start, daemon=True)
            self._equip_th.start()
            return
        self.bot.start(preview_only=False)
        self.log("Started.")

    def toggle_preview(self):
        if self.bot.is_running and self.preview:
            self.stop()
            return
        self.stop()                    # also cancels a countdown / equip
        self.preview = True
        self.started_at = None
        self.bot.start(preview_only=True)
        self.log("Preview on: watching the minigame, no clicks.")

    def stop(self):
        self.starting = 0
        if self._count_id is not None:
            self.root.after_cancel(self._count_id)
            self._count_id = None
        self._equip_pending = False
        if self._equip_eng is not None:
            self._equip_eng._stop.set()               # stop typing / clicking in the bag too
            self._equip_eng = None
        if self.bot.is_running:
            was_fishing = not self.preview
            self.bot.stop()
            self.log("Stopped.")
            if was_fishing:
                self._send_summary()
        self._session = False
        self.preview = False
        self.root.attributes("-topmost", self.ui["topmost"])

    def _send_summary(self, tries=0):
        judge = getattr(self.bot, "judge", None)
        if judge is not None and judge.counting and not self.starting and tries < 40:    # the last fish may still come in
            self.root.after(200, lambda: self._send_summary(tries + 1))
            return
        if self.ui.get("webhook_url"):
            try:
                self.send_webhook(self._webhook_summary(self.bot.get_telemetry(), "Session ended"))
            except Exception:
                pass

    def _finished_by_itself(self):
        """The bot ended without Stop (max catches, time limit, error): same clean-up as Stop."""
        self._session = False
        self.log("Finished: " + (self.bot.get_telemetry().message or "stopped"))
        self._send_summary()
        self.root.attributes("-topmost", self.ui["topmost"])

    def test_cast(self):
        def work():
            rect = find_roblox_client_rect()
            if rect is None:
                self.root.after(0, lambda: self.log("Roblox not found."))
                return
            ensure_roblox_cast_ready(rect)
            mouse_up()
            time.sleep(0.04)
            mouse_down()
            time.sleep(self.cfg.cast_hold_sec)
            mouse_up()
            self.root.after(0, lambda: self.log("Test cast sent. No cast? Equip your rod."))
        self.log("Test cast in 1 second...")
        self.root.after(1000, lambda: threading.Thread(target=work, daemon=True).start())

    def test_shake(self):
        def work():
            rect = find_roblox_client_rect()
            if rect is None:
                return
            ensure_roblox_cast_ready(rect)
            key_tap(VK_RETURN, hold_sec=0.02)
            self.root.after(0, lambda: self.log("Enter sent to Roblox."))
        self.root.after(800, lambda: threading.Thread(target=work, daemon=True).start())

    # ----------------------------------------------------------------- live view
    def draw_reel(self, tel, running):
        """The live reel on the water line. Everything is made once and only moved after that."""
        c, d = self.viz, tel.detection
        w, h = c.winfo_width(), c.winfo_height()
        if w < 80 or h < 40:
            return
        live = tel.state in (BotState.REELING, BotState.PREVIEW) and (d.bar_detected or d.fish_detected)
        s = ctk.ScalingTracker.get_widget_scaling(self.root)
        y = round(h * 0.60)
        R = self._reel
        if R is None or R["size"] != (w, h):
            c.delete("all")
            c.create_rectangle(0, 0, w, y, fill=C["air"], outline="")
            deep, mid = C["water"], blend(C["water"], C["text"], 0.32)
            R = self._reel = {"size": (w, h), "key": None, "shown": None,
                              "line": c.create_line(0, y, w, y, fill=mid, width=max(1, round(2 * s)))}
            R["glow"] = [c.create_line(0, 0, 0, 0, fill=blend(deep, C["accent"], a), width=3 * s, capstyle="round", tags="live")
                         for a in (0.36, 0.24, 0.14, 0.08)]
            R["rip"] = [(c.create_line(0, 0, 0, 0, fill=blend(deep, C["text"], a), width=1.5 * s, tags="live"),
                         c.create_line(0, 0, 0, 0, fill=blend(deep, C["text"], a), width=1.5 * s, tags="live"))
                        for a in (0.34, 0.24, 0.16, 0.10)]
            R["bar"] = c.create_line(0, 0, 0, 0, fill=C["accent"], width=24 * s, capstyle="round", tags="live")
            R["edge"] = c.create_line(0, 0, 0, 0, fill=deep, width=7 * s, tags=("live", "fish"))
            R["mark"] = c.create_line(0, 0, 0, 0, fill=C["text"], width=3 * s, tags=("live", "fish"))
            img = self._fish_photo(int(min(76 * s, y - 40 * s)))
            R["fish"] = c.create_image(0, 0, image=img, anchor="s", tags=("live", "fish")) if img is not None else None
            R["text"] = c.create_text(w // 2, y + (h - y) * 0.48, fill=C["muted"], font=(F(13).cget("family"), -round(15 * s)))
        msg = "Your bar and the fish show up here while reeling" if not running else \
            "" if live else "Looking for a reel..." if tel.state == BotState.PREVIEW else "Waiting for the next fish"
        if R["shown"] != (live, msg):
            R["shown"] = (live, msg)
            c.itemconfigure("live", state="normal" if live else "hidden")
            c.itemconfigure(R["text"], text=msg)
        prog = getattr(tel, "progress", None) if live else None
        self._show_progress(prog)
        if not live:
            self.show_val("vizinfo", self.viz_info, text="")
            return
        key = (d.bar_left, d.bar_right, d.fish_x, tel.holding_mouse)
        if key == R["key"]:
            return
        R["key"] = key
        pad = 40 * s
        X = lambda u: pad + max(0.0, min(1.0, u)) * (w - 2 * pad)
        if d.bar_left is not None and d.bar_right is not None:
            a, b = X(d.bar_left) + 12 * s, X(d.bar_right) - 12 * s
            b = max(a + 1, b)
            c.coords(R["bar"], a, y, b, y)
            c.itemconfigure(R["bar"], fill=C["accent"] if tel.holding_mouse else blend(C["accent"], C["water"], 0.22))
            low = getattr(self.cfg, "low_perf", False)
            for k, g in enumerate(R["glow"]):
                i = (0, 10, 24, 42)[k] * s
                c.coords(g, *((-9, -9, -9, -9) if low or b - a < 2 * i + 4 else (a + i, y + (21 + 8 * k) * s, b - i, y + (21 + 8 * k) * s)))
            for k, (g, q) in enumerate(R["rip"]):
                wd, dy = (60, 104, 158, 220)[k] * s, y + (16, 25, 36, 49)[k] * s
                c.coords(g, *((-9, -9, -9, -9) if low else (a - wd * .9, dy, a - wd * .35, dy)))
                c.coords(q, *((-9, -9, -9, -9) if low else (b + wd * .35, dy, b + wd * .9, dy)))
        if d.fish_x is not None:
            f = X(d.fish_x)
            c.coords(R["edge"], f, y - 26 * s, f, y + 13 * s)
            c.coords(R["mark"], f, y - 32 * s, f, y + 13 * s)
            if R["fish"] is not None:
                c.coords(R["fish"], f, y - 34 * s)
        if d.fish_x is not None and d.bar_left is not None and d.bar_right is not None:
            on = d.bar_left <= d.fish_x <= d.bar_right
            self.show_val("vizinfo", self.viz_info, text=("On the fish" if on else "Chasing it") + (", holding" if tel.holding_mouse else ""))

    def _fish_photo(self, size):
        """The theme's picture for the live reel."""
        if size < 16:
            return None
        k = ("reelfish", C["theme_name"], size, CUSTOM_ART.get(C["theme_name"]))
        cache = self.__dict__.setdefault("_sprites", {})
        if k not in cache:
            cache[k] = None
            try:
                from PIL import Image, ImageTk
                custom = CUSTOM_ART.get(C["theme_name"])
                f = custom if custom and Path(custom).exists() else next(d / "fish_mask.png" for d in ASSET_DIRS if (d / "fish_mask.png").exists())
                im = Image.open(f).convert("RGBA")
                if f is not custom:
                    im = im.crop(im.getchannel("A").getbbox())
                    solid = Image.new("RGBA", im.size, _rgb(C["text"]) + (255,))
                    solid.putalpha(im.getchannel("A"))
                    im = solid
                im.thumbnail((size, size), Image.LANCZOS)
                cache[k] = ImageTk.PhotoImage(im)
            except Exception:
                pass
        return cache[k]

    def draw_viz(self, tel, running):
        if not C["flavor"].get("skin"):
            return self.draw_reel(tel, running)
        if C["flavor"]["skin"] == "vapor":
            return self.draw_vapor(tel, running)
        c = self.viz
        w = max(80, c.winfo_width())
        d = tel.detection
        live = tel.state in (BotState.REELING, BotState.PREVIEW) and (d.bar_detected or d.fish_detected)
        self._show_progress(getattr(tel, "progress", None) if live else None)
        if C["flavor"].get("skin") or C["flavor"].get("crt"):
            if C["flavor"].get("skin") == "night" and not running:       # only static: half the rate
                self._viz_skip = not getattr(self, "_viz_skip", False)
                if self._viz_skip:
                    return
        else:                                        # nothing moves by itself: draw changes only
            key = (w, bool(running), live) + ((d.bar_left, d.bar_right, d.fish_x, tel.holding_mouse,
                                               getattr(tel, "progress", None)) if live else ())
            if key == self._viz_key:
                return
            self._viz_key = key
        c.delete("all")
        h = max(150, c.winfo_height())
        pad = 40
        y0, y1 = 40, 72
        r = 8
        crt = C["flavor"].get("crt")
        skin = C["flavor"].get("skin")
        if crt:
            self._crt_bg(c, w, h, running)
            r = 2
            if C["flavor"].get("feed"):
                y0, y1 = h - 80, h - 50
        elif skin == "furry":
            self._furry_feed(c, w, h, running, tel)
            y0, y1 = h - 84, h - 56
            r = 14
        elif skin == "blocks":
            y0, y1 = h - 58, h - 30
            self._block_feed(c, w, h, live, d, pad, y0)
            r = 0
        elif skin == "rpg":
            self._rpg_feed(c, w, h, running, tel)
            y0, y1 = h - 86, h - 64
            r = 0
        if skin == "night":
            c.create_rectangle(pad, y0, w - pad, y1, fill="#000000", stipple="gray50",
                               outline=blend(C["card"], C["text"], 0.5), width=1)
        elif skin == "furry":
            self._rrect(c, pad, y0, w - pad, y1, r, "#ffffff")
            self._rrect(c, pad + 3, y0 + 3, w - pad - 3, y1 - 3, r - 3, "#fde3f1")
        elif skin == "blocks":
            c.create_rectangle(pad, y0, w - pad, y1, fill="#1a1528", outline="#0f0c18", width=4)
        elif skin == "rpg":
            c.create_rectangle(pad, y0, w - pad, y1, fill="#c4dc8c", outline="#0f380f", width=3)
        else:
            self._rrect(c, pad - 1, y0 - 1, w - pad + 1, y1 + 1, r + 1, C["border"])
            self._rrect(c, pad, y0, w - pad, y1, r, C["track"])
        if not live:
            msg = ("waiting for the minigame..." if running
                   else "the minigame appears here while reeling or in Preview")
            col = {"night": "#d0d4d0", "furry": "#8a4a7e", "rpg": "#0f380f", "blocks": "#d9cbe0"}.get(skin, C["muted"])
            c.create_text(w // 2, (y0 + y1) // 2, text=msg, fill=col, font=(C["font"], 10, "bold"))
            self.show_val("vizinfo", self.viz_info, text="")
            return
        span = w - 2 * pad

        def X(u):
            return pad + max(0.0, min(1.0, u)) * span
        held = tel.holding_mouse
        if d.bar_left is not None and d.bar_right is not None:
            if skin == "rpg":
                c.create_rectangle(X(d.bar_left), y0 - 4, X(d.bar_right), y1 + 4,
                                   fill="#306230" if held else "#8bac0f", outline="#0f380f", width=3)
            elif skin == "blocks":
                a, b = X(d.bar_left), X(d.bar_right)
                for q in ((a, y0 - 4, b, y1 + 4, "#6b4a10"), (a + 3, y0 - 1, b - 3, y1 + 1, "#f0b429" if held else "#c8932a"),
                          (a + 3, y0 - 1, b - 3, y0 + 4, "#ffdf87" if held else "#e0b050"), (a + 3, y1 - 4, b - 3, y1 + 1, "#a8761a")):
                    if q[2] > q[0]:
                        c.create_rectangle(*q[:4], fill=q[4], outline="")
            elif skin == "furry":
                self._rrect(c, X(d.bar_left), y0 - 5, X(d.bar_right), y1 + 5, 14,
                            "#7af5c8" if held else "#ff8fc8")
            else:
                self._rrect(c, X(d.bar_left), y0 - 5, X(d.bar_right), y1 + 5, 7,
                            C["green"] if held else C["text"])
        if d.fish_x is not None:
            fx = X(d.fish_x)
            if skin == "blocks":
                spr = self._sprite("rpg", "block_fish.png", 48)
                if spr is not None:
                    c.create_image(fx, (y0 + y1) / 2, image=spr)
            elif skin == "furry":
                self._heart(c, fx, (y0 + y1) / 2 - 2, 11, "#e83e8c")
            elif skin == "rpg":
                spr = self._sprite("rpg", "rpg_fish0.png", 40)
                if spr is not None:
                    c.create_image(fx, (y0 + y1) / 2, image=spr)
                else:
                    c.create_rectangle(fx - 4, y0 - 12, fx + 4, y1 + 12, fill="#0f380f", outline="")
            else:
                self._rrect(c, fx - 4, y0 - 16, fx + 4, y1 + 16, 4, C["accent"])
        if d.fish_x is not None and d.bar_left is not None:
            inside = d.bar_left <= d.fish_x <= d.bar_right
            self.show_val("vizinfo", self.viz_info, text=("On the fish" if inside else "Chasing it") + (", holding" if held else ""))

    def _show_progress(self, prog):
        v = min(1.0, max(0.0, prog or 0.0))
        if abs(v - self._prog_v) >= 0.004 or (v == 0) != (self._prog_v == 0):
            self._prog_v = v
            self.prog.configure(progress_color=C["text"] if v else C["card2"])      # empty: no dot at the start
            self.prog.set(v)
        self.show_val("proglbl", self.prog_lbl, text=f"{int(v * 100)}%" if prog is not None else "")

    def _feed_photo(self, w, h):
        """Background picture for the camera feed: cover-fit, dimmed, with scanlines baked in."""
        if self._feed_size == (w, h) and self._feed_img is not None:
            return self._feed_img
        self._feed_size = (w, h)
        self._feed_img = None
        try:
            from PIL import Image, ImageTk, ImageEnhance
            src = None
            custom = (self.ui.get("custom_bg") or {}).get(self.ui["theme"])
            bgname = C["flavor"].get("feed_bg", "night_bg.png")
            for f in ([Path(custom)] if custom else []) + [d / bgname for d in ASSET_DIRS]:
                try:
                    src = Image.open(f).convert("RGB")
                    break
                except Exception:                    # missing or damaged: next one
                    continue
            if src is None:
                return None
            sw, sh = src.size
            k = max(w / sw, h / sh)
            src = src.resize((max(w, int(sw * k)), max(h, int(sh * k))), Image.LANCZOS)
            l, t = (src.width - w) // 2, (src.height - h) // 2
            img = src.crop((l, t, l + w, t + h))
            if C["flavor"].get("skin") == "night":
                img = ImageEnhance.Brightness(img).enhance(0.85)
                lines = Image.new("L", (w, h), 255)
                px = lines.load()
                for y in range(0, h, 3):
                    for x in range(w):
                        px[x, y] = 150
                img = Image.composite(img, Image.new("RGB", (w, h), (0, 0, 0)), lines)
            self._feed_img = ImageTk.PhotoImage(img)
        except Exception:
            self._feed_img = None
        return self._feed_img

    def _sprite(self, key, path_or_name, size):
        """PhotoImage cache for feed sprites (custom theme picture or a bundled asset)."""
        cache = self.__dict__.setdefault("_sprites", {})
        k = (key, path_or_name, size)
        if k in cache:
            return cache[k]
        img = None
        try:
            from PIL import Image, ImageTk
            p = Path(path_or_name)
            if not p.exists():
                p = next((d / path_or_name for d in ASSET_DIRS if (d / path_or_name).exists()), None)
            if p is not None:
                im = Image.open(p).convert("RGBA")
                im.thumbnail((size, size), Image.NEAREST if "rpg" in str(path_or_name) else Image.LANCZOS)
                img = ImageTk.PhotoImage(im)
        except Exception:
            img = None
        cache[k] = img
        return img

    def _furry_feed(self, c, w, h, running, tel):
        photo = self._feed_photo(w, h)
        if photo is not None:
            c.create_image(0, 0, image=photo, anchor="nw")
        t = time.time()
        # floating hearts (more of them right after a catch)
        burst = max(0.0, 1.6 - (t - getattr(self, "_last_catch_t", 0)))
        n = (7 if not self.cfg.low_perf else 0) + int(burst * 10)
        for i in range(n):
            ph = (t * (0.18 + 0.03 * (i % 4)) + i * 0.137) % 1.0
            x = (i * 97 + 40) % max(60, w - 40) + 20 + 10 * math.sin(t * 2 + i)
            y = h - ph * (h + 30)
            sz = 6 + (i % 3) * 3
            col = ("#ff6fae", "#ffffff", "#c98bff", "#ffb3d1")[i % 4]
            self._heart(c, x, y, sz, col)
        # the theme picture bobbing in the corner
        pic = CUSTOM_ART.get(C.get("theme_name", ""))
        if not (pic and Path(pic).exists()):
            pic = C["flavor"].get("art")
        if pic:
            spr = self._sprite("furry", pic, 92)
            if spr is not None:
                bob = 0 if self.cfg.low_perf else 4 * math.sin(t * 3.2)
                c.create_image(w - 70, 56 + bob, image=spr)
        c.create_text(16, 14, anchor="nw", text="\u2661 live minigame", fill="#7a3f6e",
                      font=(C["font"], 11, "bold"))

    @staticmethod
    def _heart(c, x, y, r, col):
        c.create_oval(x - r, y - r * 0.6, x, y + r * 0.3, fill=col, outline="")
        c.create_oval(x, y - r * 0.6, x + r, y + r * 0.3, fill=col, outline="")
        c.create_polygon(x - r * 0.98, y - 0.05 * r, x + r * 0.98, y - 0.05 * r, x, y + r * 1.05,
                         fill=col, outline="")

    def _block_feed(self, c, w, h, live, d, pad, y0):
        photo = self._feed_photo(w, h)
        if photo is not None:
            c.create_image(0, 0, image=photo, anchor="nw")
        t = 0.0 if self.cfg.low_perf else time.time()
        deck = y0 - 34                                   # top of the dock
        for x in (28, 120, 198):
            c.create_rectangle(x, deck + 10, x + 12, y0 - 6, fill="#3b2433", outline="")
        c.create_rectangle(0, deck, 220, deck + 14, fill="#6e4438", outline="")
        c.create_rectangle(0, deck, 220, deck + 4, fill="#94604a", outline="")
        for x in range(44, 220, 44):
            c.create_rectangle(x, deck, x + 2, deck + 14, fill="#4d2f30", outline="")
        size = max(60, min(220, deck - 14))
        pic = CUSTOM_ART.get(C["theme_name"])            # the player's own picture takes Gloam's place
        own = bool(pic and Path(pic).exists())
        fx = pad + max(0.0, min(1.0, d.fish_x)) * (w - 2 * pad) if live and d.fish_x is not None else w * 0.62
        fy = y0 - 40 + (0 if live else 2 * math.sin(t * 2.2))
        if own:
            spr = self._sprite("guy", pic, size)
            if spr is None:
                return
            gw, gh = spr.width(), spr.height()
            hx, hy = 70 + gw * 0.93, deck + 6 - gh * 0.45     # his hand, the tip of the rod
            tx, ty = hx + gh * 0.62, hy - gh * 0.42 + (gh * 0.10 if live else 0) + (5 * math.sin(t * 9) if live else 0)
            c.create_image(70, deck + 6, image=spr, anchor="sw")
            for col, wd in (("#2a1a22", 6), ("#a56be0", 3)):
                c.create_line(hx - 10, hy + 10, hx + (tx - hx) * 0.55, hy + (ty - hy) * 0.7, tx, ty, fill=col, width=wd)
        else:
            spr = self._sprite("guy", "block_man_pull.png" if live and int(t * 5) % 3 else "block_man_idle.png", int(size * 1.459))
            if spr is None:
                return
            gw, gh = spr.width(), spr.height()
            up = 0 if live else round(1.5 + 1.5 * math.sin(t * 1.6))
            tx, ty = (0.984, 0.617) if live and int(t * 5) % 3 else (0.984, 0.435)
            tx, ty = 26 + gw * tx, deck + 8 - up - gh * (1 - ty)
            c.create_image(26, deck + 8 - up, image=spr, anchor="sw")
            for k in range(0 if self.cfg.low_perf else 9):               # fireflies
                a = t * (0.35 + 0.07 * (k % 3)) + k * 2.1
                x, y = 40 + (k * 53) % 330 + 16 * math.sin(a), deck - 20 - (k * 37) % 150 + 10 * math.cos(a * 1.3)
                s = 2 + (k % 2)
                c.create_rectangle(x, y, x + s, y + s, fill="#ffe08a" if math.sin(a * 3) > -0.3 else "#a8763c", outline="")
        fx = max(fx, tx + 8)
        c.create_line(tx, ty, (tx + fx) / 2, (ty + fy) / 2 + (4 if live else 26), fx, fy, fill="#f6ecdf", smooth=True)
        c.create_rectangle(fx - 4, fy - 6, fx + 4, fy, fill="#ff6a55", outline="")
        c.create_rectangle(fx - 4, fy, fx + 4, fy + 4, fill="#f6ecdf", outline="")
        for k in (1, 2):
            c.create_rectangle(fx - 12 * k - 6, fy + 5 + 4 * k, fx + 12 * k + 6, fy + 7 + 4 * k, fill="#d99a98", outline="") if live or k == 1 else None

    def draw_vapor(self, tel, running):
        """Sunset over a neon grid. The picture is made once per size, the moving parts are only moved."""
        c, d = self.viz, tel.detection
        w, h = c.winfo_width(), c.winfo_height()
        if w < 120 or h < 80:
            return
        live = tel.state in (BotState.REELING, BotState.PREVIEW) and (d.bar_detected or d.fish_detected)
        low = bool(self.cfg.low_perf)
        self._show_progress(getattr(tel, "progress", None) if live else None)
        s = ctk.ScalingTracker.get_widget_scaling(self.root)
        hy, y = round(h * 0.56), round(h * 0.80)
        pic = CUSTOM_ART.get(C["theme_name"])
        R = self._reel
        if R is None or R["size"] != (w, h, pic) or "grid" not in R:
            c.delete("all")
            own = (self.ui.get("custom_bg") or {}).get(self.ui["theme"])
            photo = self._feed_photo(w, h) if own else self._vapor_photo(w, h, hy)
            if photo is not None:
                c.create_image(0, 0, image=photo, anchor="nw")
            R = self._reel = {"size": (w, h, pic), "shown": None, "t": None}
            R["stars"] = [c.create_oval(x, q, x + 2 * s, q + 2 * s, fill="#ffe6fb", outline="") for x, q in
                          ((w * (0.03 + 0.055 * k + (0.32 if k > 5 else 0)), hy * (0.06 + (k * 0.23) % 0.42)) for k in range(12))]
            R["grid"] = [c.create_line(0, -9, w, -9, fill="#ff5fc8") for _ in range(7)]
            R["glint"] = [c.create_line(-9, -9, -9, -9, fill="#ffd0a8", width=2 * s) for _ in range(4)]
            R["track"] = c.create_line(30 * s, y, w - 30 * s, y, fill="#12062a", width=26 * s, capstyle="round")
            R["glow"] = c.create_line(0, 0, 0, 0, fill="#8a2f8f", width=30 * s, capstyle="round", tags="live")
            R["bar"] = c.create_line(0, 0, 0, 0, fill="#ff6fd0", width=20 * s, capstyle="round", tags="live")
            R["shine"] = c.create_line(0, 0, 0, 0, fill="#ffc4ee", width=3 * s, capstyle="round", tags="live")
            R["mark"] = c.create_line(0, 0, 0, 0, fill="#5ef0f8", width=3 * s, tags="live")
            f = pic if pic and Path(pic).exists() else "vapor_fish.png"
            spr = self._sprite("vapor", f, int(min(92 * s, h * 0.30)))
            R["fish"] = c.create_image(-999, -999, image=spr) if spr is not None else None
            R["text"] = c.create_text(w // 2, y, fill="#e3c8ff", font=(F(12).cget("family"), -round(13 * s), "bold"))
        msg = "" if live else "Waiting for the next fish" if running else "Your bar and the fish show up here while reeling"
        if R["shown"] != (live, msg):
            R["shown"] = (live, msg)
            c.itemconfigure("live", state="normal" if live else "hidden")
            c.itemconfigure(R["text"], text=msg)
        t = 0.0 if low else time.time() % 3600
        if t != R["t"]:                                  # everything that moves by itself
            R["t"] = t
            for k, g in enumerate(R["grid"]):
                z = ((k + t * 0.45) % 7) / 7
                q = hy + (h - hy) * z ** 2.3
                c.coords(g, 0, q, w, q)
                c.itemconfigure(g, fill=blend("#3b1466", "#ff5fc8", 0.15 + 0.75 * z), width=1 if z < 0.6 else 2)
            for k, g in enumerate(R["glint"]):           # the sun on the water
                q, half = hy + (5 + 8 * k) * s, (54 - 11 * k) * s * (0.8 + 0.2 * math.sin(t * 2 + k * 1.7))
                c.coords(g, w / 2 - half, q, w / 2 + half, q)
            for k, g in enumerate(R["stars"]):
                c.itemconfigure(g, fill=blend("#5b2a86", "#ffe6fb", 0.5 + 0.5 * math.sin(t * 1.4 + k * 2.3)))
        if R["fish"] is not None and not live:
            u = (t % 8) / 2.6                            # every 8 s it jumps over the sun
            if low:
                c.coords(R["fish"], w * 0.72, hy - 4 * s)
            elif u < 1:
                c.coords(R["fish"], w * (0.68 - 0.36 * u), hy + h * 0.10 - h * 1.36 * u * (1 - u))
            else:
                c.coords(R["fish"], -999, -999)
        if not live:
            self.show_val("vizinfo", self.viz_info, text="")
            return
        pad = 30 * s
        X = lambda v: pad + max(0.0, min(1.0, v)) * (w - 2 * pad)
        if d.bar_left is not None and d.bar_right is not None:
            a = X(d.bar_left) + 10 * s
            b = max(a + 1, X(d.bar_right) - 10 * s)
            for k in ("glow", "bar"):
                c.coords(R[k], a, y, b, y)
            c.coords(R["shine"], a, y - 6 * s, b, y - 6 * s)
            c.itemconfigure(R["bar"], fill="#ff6fd0" if tel.holding_mouse else "#a86bf0")
            c.itemconfigure(R["glow"], fill="#8a2f8f" if tel.holding_mouse else "#4c2a86")
        if d.fish_x is not None:
            f = X(d.fish_x)
            c.coords(R["mark"], f, y - 20 * s, f, y + 15 * s)
            if R["fish"] is not None:
                c.coords(R["fish"], f, y - h * 0.22 + (0 if low else 3 * s * math.sin(t * 5)))
        if d.fish_x is not None and d.bar_left is not None and d.bar_right is not None:
            on = d.bar_left <= d.fish_x <= d.bar_right
            self.show_val("vizinfo", self.viz_info, text=("On the fish" if on else "Chasing it") + (", holding" if tel.holding_mouse else ""))

    def _vapor_photo(self, w, h, hy):
        """Sky, striped sun, hills, palms and the grid's still lines, drawn for exactly this size."""
        try:
            from PIL import Image, ImageDraw, ImageTk
            mix = lambda a, b, t: tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
            sky = [(28, 12, 66), (74, 24, 118), (168, 44, 146), (248, 104, 150), (255, 176, 132)]
            col = Image.new("RGB", (1, h))
            for y in range(h):
                if y < hy:
                    q = y / hy * (len(sky) - 1)
                    i = min(int(q), len(sky) - 2)
                    col.putpixel((0, y), mix(sky[i], sky[i + 1], q - i))
                else:
                    col.putpixel((0, y), mix((66, 22, 104), (20, 8, 44), min(1, (y - hy) / (h - hy) * 1.5)))
            im = col.resize((w, h))
            n = 2                                         # drawn twice as large: smooth edges
            r = int(hy * 0.43)
            sun = Image.new("RGB", (1, 2 * r))
            for y in range(2 * r):
                sun.putpixel((0, y), mix((255, 232, 120), (255, 70, 160), y / (2 * r)))
            m = Image.new("L", (2 * r * n, 2 * r * n), 0)
            q = ImageDraw.Draw(m)
            q.ellipse((0, 0, 2 * r * n - 1, 2 * r * n - 1), fill=255)
            for k in range(5):                            # the gaps get wider further down
                y = r * n * (1.02 + 0.19 * k)
                q.rectangle((0, y, 2 * r * n, y + r * n * (0.025 + 0.018 * k)), fill=0)
            im.paste(sun.resize((2 * r, 2 * r)), (w // 2 - r, hy - int(r * 1.72)), m.resize((2 * r, 2 * r), Image.LANCZOS))
            over = Image.new("RGBA", (w * n, h * n), (0, 0, 0, 0))
            o = ImageDraw.Draw(over)
            step = w * n / 26                             # low hills, left and right of the sun
            tops = [0.10, 0.17, 0.12, 0.24, 0.15, 0.20, 0.09, 0.13, 0.05, 0.02]
            for side in (0, 1):
                pts = [((w * n - k * step) if side else k * step, (hy - hy * v) * n) for k, v in enumerate(tops)]
                o.polygon(pts + [(pts[-1][0], hy * n), (pts[0][0], hy * n)], fill=(58, 18, 98, 255))
                o.line(pts, fill=(94, 240, 248, 150), width=n)
            for x in range(-14, 15):                      # lines to the vanishing point
                o.line((w * n / 2 + x * w * n * 0.018, hy * n, w * n / 2 + x * w * n * 0.13, h * n), fill=(196, 64, 190, 120), width=n)
            o.line((0, hy * n, w * n, hy * n), fill=(255, 150, 220, 255), width=n)
            for px, size, lean in ((0.055, 0.50, 1), (0.125, 0.36, 1), (0.945, 0.54, -1), (0.875, 0.34, -1)):
                x0, y0, tall, dark = w * n * px, hy * n + h * n * 0.05, h * n * size, (22, 6, 44, 255)
                trunk = [(x0 + lean * tall * 0.16 * (k / 12) ** 2, y0 - tall * k / 12) for k in range(13)]
                o.line(trunk, fill=dark, width=max(2, int(tall * 0.035)))
                tx, ty = trunk[-1]
                for k, turn in enumerate((-172, -148, -118, -90, -62, -32, -8)):      # leaves that hang over
                    a, long = math.radians(turn), tall * (0.34 if k % 2 else 0.30)
                    leaf = [(tx + long * u * math.cos(a), ty + long * u * math.sin(a) + long * 0.75 * u * u) for u in (j / 8 for j in range(9))]
                    low_ = [(p[0], p[1] + tall * 0.055 * math.sin(math.pi * j / 8)) for j, p in enumerate(leaf)]
                    o.polygon(leaf + low_[::-1], fill=dark)
            over = over.resize((w, h), Image.LANCZOS)
            im.paste(over, (0, 0), over)
            self._feed_size, self._feed_img = None, ImageTk.PhotoImage(im)
            return self._feed_img
        except Exception:
            return None

    # ----------------------------------------------------------------- sounds
    def sound(self, kind):
        if self.ui.get("sounds", True):
            if self._player is None:
                from autofisch.sounds import Player
                self._player = Player()
            self._player.play(kind, C["flavor"].get("skin") == "vapor", self.ui.get("sound_vol", 25) / 100)

    def _click_sound(self, e):
        """Something of this window was clicked: which sound fits? Text, sliders and boxes to type in stay silent."""
        try:
            self._sound_for(e.widget)
        except tk.TclError:                              # the click closed it
            pass

    def _sound_for(self, w):
        for _ in range(5):
            if w is None or isinstance(w, (str, ctk.CTkEntry, ctk.CTkSlider, ctk.CTkTextbox, tk.Tk, tk.Toplevel)):
                return
            if isinstance(w, ctk.CTkSwitch):
                return self.sound("on" if w.get() else "off")
            if isinstance(w, ctk.CTkButton):
                if w.cget("state") == "disabled":
                    return
                if w is self.main_btn:
                    return self.sound("stop" if self.starting or self._equip_pending or (self.bot.is_running and not self.preview) else "start")
                return self.sound("page" if w in self.nav.values() else "tap")
            if isinstance(w, (Select, Checks)):
                return self.sound("tap")
            w = getattr(w, "master", None)

    def _rpg_feed(self, c, w, h, running, tel):
        photo = self._feed_photo(w, h)
        if photo is not None:
            c.create_image(0, 0, image=photo, anchor="nw")
        t = time.time()
        ink, paper = "#0f380f", "#c4dc8c"
        # fish sprite swimming in the lake
        frame = int(t * 3) % 2
        fx = (t * 60) % (w + 160) - 80 if not self.cfg.low_perf else w * 0.7
        spr = self._sprite("rpg", f"rpg_fish{0 if int((t * 60) // (w + 160)) % 2 == 0 else 1}.png", 72)
        if spr is not None:
            c.create_image(fx, h - 112 + (3 if frame else 0), image=spr)
        # enemy box (top-left): fish HP = what is left to catch
        prog = getattr(tel, "progress", None)
        reeling = tel.state == BotState.REELING
        bx0, by0, bx1, by1 = 12, 10, 232, 58
        c.create_rectangle(bx0, by0, bx1, by1, fill=paper, outline=ink, width=3)
        c.create_text(bx0 + 10, by0 + 12, anchor="w", text="WILD FISH" if reeling else "NO BITE YET",
                      fill=ink, font=("Consolas", 11, "bold"))
        c.create_text(bx1 - 10, by0 + 12, anchor="e", text=":L??", fill=ink, font=("Consolas", 10, "bold"))
        c.create_text(bx0 + 10, by0 + 33, anchor="w", text="HP", fill=ink, font=("Consolas", 10, "bold"))
        hp = 1.0 - (prog if (prog is not None and reeling) else 0.0)
        c.create_rectangle(bx0 + 34, by0 + 27, bx1 - 12, by0 + 39, fill="#3a5a2a", outline=ink, width=2)
        col = "#48c048" if hp > 0.5 else ("#e0c030" if hp > 0.2 else "#e04030")
        c.create_rectangle(bx0 + 36, by0 + 29, bx0 + 36 + (bx1 - 12 - bx0 - 38) * hp, by0 + 37, fill=col, outline="")
        # dialogue box with typewriter text
        msg = self.status.cget("text") if hasattr(self, "status") else ""
        if msg != getattr(self, "_rpg_msg", None):
            self._rpg_msg, self._rpg_msg_t = msg, t
        shown = msg[:int((t - self._rpg_msg_t) * 40)]
        dy0 = h - 46
        c.create_rectangle(8, dy0, w - 8, h - 6, fill=paper, outline=ink, width=3)
        c.create_rectangle(13, dy0 + 5, w - 13, h - 11, outline=ink, width=1)
        c.create_text(24, dy0 + 20, anchor="w", text=shown, fill=ink, font=("Consolas", 12, "bold"))
        if len(shown) >= len(msg) and int(t * 2) % 2 == 0:
            c.create_polygon(w - 30, h - 24, w - 20, h - 24, w - 25, h - 17, fill=ink, outline="")

    def _crt_bg(self, c, w, h, running):
        """Security-camera look: scanlines, corner brackets, static, timestamp."""
        import random
        base = blend(C["card"], "#000000", 0.4)
        line = blend(base, C["accent"], 0.07)
        photo = self._feed_photo(w, h) if C["flavor"].get("feed") else None
        if photo is not None:
            c.create_image(0, 0, image=photo, anchor="nw")
        else:
            for y in range(0, h, 4):
                c.create_line(0, y, w, y, fill=line)
        k = 12
        col = blend(base, C["text"], 0.55)
        for (x, y, dx, dy) in ((4, 4, 1, 1), (w - 4, 4, -1, 1), (4, h - 4, 1, -1), (w - 4, h - 4, -1, -1)):
            c.create_line(x, y, x + dx * k, y, fill=col, width=2)
            c.create_line(x, y, x, y + dy * k, fill=col, width=2)
        speck = blend(base, C["text"], 0.35)
        for _ in range(0 if self.cfg.low_perf else (26 if running else 60)):
            x, y = random.randint(0, w), random.randint(0, h)
            c.create_rectangle(x, y, x + random.choice((1, 2)), y + 1, fill=speck, outline="")
        if random.random() < 0.08 and not self.cfg.low_perf:          # rolling glitch bar
            gy = random.randint(0, h)
            c.create_rectangle(0, gy, w, gy + 3, fill=blend(base, C["text"], 0.12), outline="")
        if C["flavor"].get("feed"):
            el = (time.time() - self.started_at) if (running and self.started_at and not self.preview) else 0
            hour = min(6, int(el // 600))
            c.create_text(w - 18, 12, anchor="ne", text=("12 AM" if hour == 0 else f"{hour} AM"),
                          fill="#ffffff", font=("Consolas", 26, "bold"))
            c.create_text(w - 18, 46, anchor="ne", text=f"Night {1 + int(el // 3600)}",
                          fill="#d6d6d6", font=("Consolas", 12, "bold"))
            if int(time.time() * 2) % 2 == 0 or not running:
                c.create_oval(14, 14, 26, 26, fill=C["red"], outline="")
            c.create_text(32, 20, anchor="w", text="CAM 01  LAKE", fill="#ffffff", font=("Consolas", 11, "bold"))
        else:
            c.create_text(w - 22, 14, anchor="e", text="CAM01  " + time.strftime("%I:%M:%S %p"),
                          fill=col, font=("Consolas", 9, "bold"))

    def draw_spark(self):
        """Catches per minute over the last 20 minutes."""
        now = time.time()
        bins = [0] * 20
        for t in self.catch_times:
            k = int((now - t) // 60)
            if 0 <= k < 20:
                bins[19 - k] += 1
        key = (tuple(bins), C["accent"], self.spark.winfo_width())
        if key == self._spark_key:
            return
        self._spark_key = key
        c = self.spark
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        top = max(1, max(bins))
        bw = w / 20.0
        for i, v in enumerate(bins):
            bh = 2 + (h - 4) * v / top if v else 2
            col = C["accent"] if v and i > 18 else C["muted"] if v else C["card2"]
            c.create_rectangle(i * bw + 1, h - bh, (i + 1) * bw - 1, h, fill=col, outline="")

    @staticmethod
    def _rrect(c, x0, y0, x1, y1, r, fill):
        c.create_polygon(rrect_points(x0, y0, x1, y1, r), smooth=True, fill=fill, outline="")

    def tick(self):
        if self.updater.poll():                       # the new version takes over
            self.close()
            return
        try:
            if self._key_wait is not None and (self.page != "Keybinds" or time.time() - self._key_t > 8):
                self._key_done()                  # never leave the stop key switched off
            if self.hotkeys is not None:
                for vk in self.hotkeys.poll():
                    if self._key_wait is None:
                        self.hotkey(vk)
        except Exception:
            pass
        low = bool(getattr(self.cfg, "low_perf", False))
        hidden = False
        try:
            hidden = self.root.state() == "iconic"
            if hidden or float(self.root.attributes("-alpha")) > 0.1:
                self._unseen_since = None
            elif self._unseen_since is None:
                self._unseen_since = time.monotonic()
            elif time.monotonic() - self._unseen_since > 4:      # never stay see-through, whatever happened
                self.root.attributes("-alpha", 1.0)
        except Exception:
            pass
        if not self.rebuilding:          # minimised too: the webhook triggers live in here
            try:
                self._tick_ui()
            except Exception:
                pass
        self.root.after(250 if hidden else (110 if low else 40), self.tick)

    def _tick_ui(self):
        running = self.bot.is_running        # before the numbers, so the last catch is counted
        tel = self.bot.get_telemetry()
        st = tel.state if running else BotState.STOPPED
        name = STATE_TEXT.get(st, str(st))
        col = {BotState.REELING: C["green"], BotState.WAITING: C["amber"], BotState.CASTING: C["accent"],
               BotState.RECAST_DELAY: C["green"], BotState.PREVIEW: C["accent"]}.get(st, C["muted"])
        head = {BotState.CASTING: "Casting", BotState.WAITING: "Waiting for a bite", BotState.REELING: "Reeling in a fish",
                BotState.RECAST_DELAY: "Caught one" if tel.message.startswith("Caught") else "Casting again",
                BotState.PREVIEW: "Preview"}.get(st, name) if running else \
            "Starting" if self.starting else "Getting your rod" if self._equip_pending else "Ready to fish"
        self.show_val("pill", self.pill, text=head)
        self._mark_equip()
        self._show_update()
        self._charge_tick()
        if self.page == "Totems":
            self._totem_tick()
        fl = C["flavor"]
        if self.starting:
            pass
        elif self._equip_pending:
            self.show_val("status", self.status, text=f"Equipping {self.cfg.equip_rod}...  {self.key('stop')} = stop",
                          text_color=C["amber"])
        elif not running:
            self.show_val("status", self.status, text=self._ready_text(),
                          text_color=C["muted"])
        else:
            msg = {BotState.CASTING: "Casting...",
                   BotState.WAITING: "Waiting for a bite (shaking)...",
                   BotState.REELING: fl.get("reeling", f"Leave the mouse alone. {self.key('stop')} stops everything."),
                   BotState.RECAST_DELAY: fl.get("caught", "Casting again...")
                   if tel.message.startswith("Caught") else tel.message or "Recasting...",
                   BotState.PREVIEW: "Preview - no clicks."}.get(st, name)
            if not tel.roblox_found:
                msg = "Can't find the Roblox window."
            elif tel.message and st in (BotState.WAITING, BotState.PREVIEW):
                msg = tel.message
            self.show_val("status", self.status, text=msg, text_color=C["text"])
        if running and st != self.last_state:
            self.log(STATE_TEXT.get(st, str(st)) + (f" - {tel.message}" if tel.message and st != BotState.REELING else ""))
        self.last_state = st if running else None
        lost = getattr(tel, "lost", 0)
        if getattr(self.bot, "new_fit", None) is not None:      # the engine found the reel in another place / size
            self.bot.new_fit = None
            self.save()
            self._scale_say(self.scale_text())
            self.log("Your reel sits elsewhere on the screen: fitted by itself. " + self.scale_text())
        if tel.catches != self.last_catches:
            if tel.catches > self.last_catches:
                self.log(f"Catch #{tel.catches}")
                self.catch_times.append(time.time())
                self._last_catch_t = time.time()
                every = int(self.ui.get("webhook_every", 10) or 10)
                if self.ui.get("webhook_url") and tel.catches // every > self.last_catches // every \
                        and not self.preview:
                    self.send_webhook(self._webhook_summary(tel, f"{tel.catches} catches!"))
            self.last_catches = tel.catches
        if lost != self.last_lost:
            if lost > self.last_lost:
                self.log("Fish got away.")
            self.last_lost = lost
        el = (time.time() - self.started_at) if (running and self.started_at and not self.preview) else 0
        hh, rem = divmod(int(el), 3600)
        mm, ss = divmod(rem, 60)
        self.show_val("s_c", self.stat["catches"], text=str(tel.catches))
        self.show_val("s_l", self.stat["lost"], text=str(lost))
        self.show_val("s_t", self.stat["runtime"], text=f"{hh}:{mm:02d}:{ss:02d}")
        self.show_val("s_r", self.stat["rate"], text=str(int(max(0, tel.catches - self._session_c0) / (el / 3600))) if el > 60 else "0")
        pcs = getattr(tel, "perfect_casts", 0)
        self.show_val("c_pc", self.chip["pc"], text=str(pcs) if self.cfg.perfect_cast or pcs else "off")
        tot = tel.catches + lost
        self.show_val("c_succ", self.chip["succ"], text=f"{100 * tel.catches // tot}%" if tot else "-")
        nc, nm = getattr(tel, "notes_caught", 0), getattr(tel, "notes_missed", 0)
        self.show_val("c_notes", self.chip["notes"],
                      text=f"{nc} / {nc + nm}" if self.cfg.detector_mode == "pinion" else "-")
        self.show_val("c_fps", self.chip["fps"], text=f"{tel.fps:.0f} fps" if running else "-")
        if self.page == "Home":
            self.draw_spark()
        active = running or self.starting or self._equip_pending
        stop_mode = active and not self.preview
        self.show_val("mainbtn", self.main_btn,
                      text=("\u25A0   Stop fishing" + f"   {self.key('run')}") if stop_mode else "\u25B6   Start fishing" + f"   {self.key('run')}",
                      fg_color=C["text"] if stop_mode else C["accent"],
                      hover_color=blend(C["text"], C["air"], 0.12) if stop_mode else C["accent_h"],
                      text_color=C["air"] if stop_mode else C["accent_t"])
        self.show_val("prevbtn", self.prev_btn, text="  Stop preview" if self.preview and running else "  Preview",
                      fg_color=C["sel"] if self.preview and running else C["air"])
        if self.page == "Home" and self.root.state() != "iconic":
            self.draw_viz(tel, running)
        if self._session and not running and not self._equip_pending:
            self._finished_by_itself()
        now = time.time()
        if now - self._roblox_t > 1.0:
            self._roblox_t = now
            self._roblox_ok = (not IS_WIN) or find_roblox_client_rect() is not None
            if running and not self.preview and not self._roblox_ok:
                self._gone_n = getattr(self, "_gone_n", 0) + 1
                if self._gone_n == 10 and self.ui.get("webhook_crash", True) and self.ui.get("webhook_url"):
                    try:
                        self.send_webhook(self._webhook_summary(tel, "\u26A0 Roblox closed or disconnected"))
                    except Exception:
                        pass
            else:
                self._gone_n = 0
        if self.check_lbl is not None:
            self.show_val("check", self.check_lbl,
                      text="\u2714  Roblox window found" if self._roblox_ok else "\u2716  Roblox window not found",
                      text_color=C["green"] if self._roblox_ok else C["red"])
        if running and not self.preview and self.ui.get("strip", True):
            tot = tel.catches + lost
            parts = [f"\u25CF  {name}", f"{tel.catches} caught"]
            if lost:
                parts.append(f"{lost} got away")
            if el > 60:
                parts.append(f"{int(max(0, tel.catches - self._session_c0) / (el / 3600))} per hour")
            if tot > 4:
                parts.append(f"{100 * tel.catches // tot}% success")
            parts += [f"{hh}:{mm:02d}:{ss:02d}", f"{self.key('stop')} stops"]
            self.show_val("hud", self.hud_lbl, text="      ".join(parts))
            if not self.hud_on:
                self.hud.deiconify()
                self.hud_on = True
            if len(parts) != getattr(self, "_hud_n", 0) or now == self._roblox_t:      # once a second: stays in the middle
                self._hud_n = len(parts)
                rect = find_roblox_client_rect() if IS_WIN else (0, 0, 1200, 800)
                if rect:
                    at = f"+{rect[0] + (rect[2] - self.hud_lbl.winfo_reqwidth()) // 2}+{rect[1] + 8}"
                    if at != getattr(self, "_hud_at", None):
                        self._hud_at = at
                        self.hud.geometry(at)
        elif self.hud_on:
            self.hud.withdraw()
            self.hud_on = False

    def close(self):
        try:
            for tool in (self.appraiser, self.angler, self.scaler, self.charger):
                if tool is not None:
                    tool.stop()
            if self._equip_eng is not None:
                self._equip_eng._stop.set()
            self.bot.stop()
        except Exception:
            pass
        try:
            self.ui["geometry"] = self.root.geometry()
        except Exception:
            pass
        self.save()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
