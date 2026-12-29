"""
Dexterity v1.3.1  -  Fisch auto fish, by elderclock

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
VERSION = "1.3.1"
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
            ("appraise", "Start / stop Auto Appraise", "set it up once in its window first", VK_F8),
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
DEFAULT_EQUIP = {AUTO: "no-life", CUSTOM_MODE: "", "pinion": "pinion", "astraeus_serenade": "astraeus",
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
             reeling="MOTION ON CAM 01 - REELING", crt=True, art="cctv.png", page_title="Office",
             hello="Shift starts at 12 AM. Survive until 6.")

THEMES = {
    "Fisch Cyan":       _t("dark", "#0a0d14", "#121826", "#1a2234", "#22d3ee", "#22c55e", "#ef4444", "#f59e0b", "#e6ebf5", "#7b88a1"),
    "Night Shift (Security Cam)": _t("dark", "#030403", "#0b0e0b", "#151b16", "#a8f0b0", "#6dff8a", "#ff2b2b", "#f0d060", "#e4ece2", "#6b786c", **NIGHT),
    "Furry":            _t("light", "#fdf0f7", "#ffffff", "#f8e4f1", "#d6409f", "#1f9d6e", "#e0435f", "#b7791f", "#3b2140", "#8a6b8f", **FURRY),
    "Retro Handheld (Pixel RPG)": _t("dark", "#0b1a0b", "#13281a", "#1f3d24", "#9bbc0f", "#8bac0f", "#e0553a", "#f0d060", "#e2f6c8", "#85a37a", **RPG),
    "Dracula":          _t("dark", "#21222c", "#282a36", "#343746", "#bd93f9", "#50fa7b", "#ff5555", "#ffb86c", "#f8f8f2", "#7b88b8"),
    "One Dark Pro":     _t("dark", "#1b1f27", "#21252b", "#2c313a", "#61afef", "#98c379", "#e06c75", "#e5c07b", "#abb2bf", "#7f8794"),
    "Tokyo Night":      _t("dark", "#13141c", "#1a1b26", "#24283b", "#7aa2f7", "#9ece6a", "#f7768e", "#e0af68", "#c0caf5", "#6b7399"),
    "Catppuccin Mocha": _t("dark", "#11111b", "#1e1e2e", "#313244", "#cba6f7", "#a6e3a1", "#f38ba8", "#f9e2af", "#cdd6f4", "#8a90ad"),
    "Nord":             _t("dark", "#2a303c", "#2e3440", "#3b4252", "#88c0d0", "#a3be8c", "#bf616a", "#ebcb8b", "#eceff4", "#8c9bb5"),
    "Gruvbox Dark":     _t("dark", "#1b1d1e", "#282828", "#3c3836", "#fabd2f", "#b8bb26", "#fb4934", "#fe8019", "#ebdbb2", "#a29585"),
    "Synthwave '84":    _t("dark", "#1a1626", "#262335", "#34294f", "#ff7edb", "#72f1b8", "#fe4450", "#fede5d", "#ffffff", "#9b94c9"),
}
DEFAULT_THEME = "Fisch Cyan"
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
    C["font"] = C["flavor"].get("font", "Segoe UI")


apply_theme(DEFAULT_THEME)


def F(size, weight="normal"):
    return ctk.CTkFont(C["font"], size, weight)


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
    key = (name, size, C["accent"])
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
            r, g, b = _rgb(C["accent"])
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
             "equip_names": dict, "preset_equip": bool, "custom_art": dict, "custom_bg": dict, "appraise": dict, "keys": dict}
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


def nav_icon(name, color, size=18):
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

    def __init__(self, master, values, value, command, width=260, height=34):
        super().__init__(master, fg_color="transparent", width=width, height=height)
        self.values, self.value, self.command = list(values), value, command
        self.btn = ctk.CTkButton(self, text=self._label(value), anchor="w", width=width, height=height,
                                 corner_radius=max(6, C["radius"] - 4) if C["radius"] else 0, fg_color=C["card2"],
                                 hover_color=C["card2_h"], text_color=C["text"], border_width=1,
                                 border_color=C["border"], font=F(11 if C["font"] == "Consolas" else 12),
                                 command=self.toggle)
        self.btn.pack(fill="x")
        self.arrow = ctk.CTkLabel(self.btn, text="\u25BE", width=14, height=16, font=F(16),
                                  text_color=C["text"], fg_color=C["card2"])
        self.arrow.place(relx=1.0, x=-12, rely=0.5, anchor="e")
        self.arrow.bind("<Button-1>", lambda e: self.toggle())
        self.btn.bind("<Enter>", lambda e: self.arrow.configure(fg_color=C["card2_h"]), add="+")
        self.btn.bind("<Leave>", lambda e: self.arrow.configure(fg_color=C["card2"]), add="+")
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
        self.appraiser = self.angler = None
        self._angler_on = False
        self.appr_win = None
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

        self.build()
        self.paint_first(self.root)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.log(f"{APP_NAME} v{VERSION} ready. Equip your rod, then press {self.key('run')}.")
        self.tick()

    @staticmethod
    def paint_first(win):
        """Opened or brought back from the taskbar, a window draws its parts one by one on black.
        Keep it see-through until everything is drawn."""
        busy = [False]

        def shown(ev):
            if ev.widget is not win or busy[0]:
                return
            busy[0] = True
            try:
                win.attributes("-alpha", 0.0)
                win.update()
            except tk.TclError:                              # closed meanwhile
                pass
            finally:
                busy[0] = False
                try:
                    win.attributes("-alpha", 1.0)
                except tk.TclError:
                    pass
        win.bind("<Map>", shown, add="+")

    def set_icon(self):
        """Title bar / taskbar: the Dexterity fish instead of the toolkit's default icon."""
        try:
            from PIL import Image, ImageDraw, ImageTk
            f = next(d / "fish_mask.png" for d in ASSET_DIRS if (d / "fish_mask.png").exists())
            fish = Image.open(f).convert("RGBA").getchannel("A").resize((210, 210), Image.LANCZOS)
            im = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
            ImageDraw.Draw(im).rounded_rectangle((0, 0, 255, 255), 56, fill="#121826")
            im.paste(Image.new("RGBA", (210, 210), "#22d3ee"), (23, 23), fish)
            self._icons = [ImageTk.PhotoImage(im.resize((n, n), Image.LANCZOS)) for n in (64, 32, 16)]
            self.root._iconbitmap_method_called = True        # or customtkinter puts its own back
            self.root.iconphoto(True, *self._icons)
        except Exception:
            pass

    # ----------------------------------------------------------------- engine choice
    def equip_name_for(self, mode):
        names = self.ui.setdefault("equip_names", {})
        if mode not in names:
            legacy = {AUTO: self.cfg.equip_name_auto, "pinion": self.cfg.equip_name_pinion}.get(mode)
            names[mode] = legacy or DEFAULT_EQUIP.get(mode, "")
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
        return ctk.CTkFrame(parent, fg_color=C["card"], corner_radius=C["radius"], border_width=1,
                            border_color=C["border"], **kw)

    def button(self, parent, text, cmd, **kw):
        kw.setdefault("height", 36)
        return ctk.CTkButton(parent, text=text, command=cmd, fg_color=C["card2"],
                             hover_color=C["card2_h"], text_color=C["text"],
                             corner_radius=max(8, C["radius"] - 4), font=F(12), border_width=1,
                             border_color=C["border"], **kw)

    def header(self, parent, text):
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(18, 4))
        ctk.CTkLabel(r, text=text, text_color=C["accent"], font=F(10, "bold"), height=16).pack(side="left")
        tk.Frame(r, bg=C["border"], height=1).pack(side="left", fill="x", expand=True, padx=(10, 0))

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
        kw.setdefault("border_width", 1)
        return ctk.CTkScrollableFrame(parent, fg_color=C["card"], corner_radius=C["radius"],
                                      border_color=C["border"], scrollbar_button_color=C["card2_h"],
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
        self.cam = self.cam_clock = None
        self.switch_vars = []
        self.panel = None
        root.grid_columnconfigure(1, weight=1)
        root.grid_rowconfigure(0, weight=1)
        fl = C["flavor"]

        side = ctk.CTkFrame(root, fg_color=C["card"], corner_radius=0, width=214, border_width=0)
        self.unseen = [w for w in (side,) if self.rebuilding and keep_drawn(w, 0)]
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        if fl.get("traffic"):
            dots = tk.Canvas(side, width=70, height=20, bg=C["card"], highlightthickness=0)
            for i, col in enumerate(("#ff5f57", "#febc2e", "#28c840")):
                dots.create_oval(4 + i * 20, 4, 16 + i * 20, 16, fill=col, outline=blend(col, "#000000", 0.15))
            dots.pack(anchor="w", padx=18, pady=(14, 0))
        if fl.get("cam_map"):
            self.build_cam_side(side)
        logo = ctk.CTkFrame(side, fg_color="transparent")
        if not fl.get("cam_map"):
            logo.pack(fill="x", padx=(16, 12), pady=(16 if not fl.get("traffic") else 8, 2))
        art = None if fl.get("art_big") else theme_art(46)
        if art is not None:
            ctk.CTkLabel(logo, text="", image=art, width=46).pack(side="left", padx=(0, 10))
        words = ctk.CTkFrame(logo, fg_color="transparent")
        words.pack(side="left", fill="x")
        title = (fl.get("icon", "") + " " if fl.get("icon") else "") + fl.get("logo", "DEXTERITY")
        ctk.CTkLabel(words, text=title, font=F(21 if art is not None else 24, "bold"), text_color=C["accent"]).pack(anchor="w")
        ctk.CTkLabel(words, text=fl.get("tag", f"AUTO FISH  v{VERSION}"), font=F(10, "bold"),
                     text_color=C["muted"]).pack(anchor="w")
        self.nav, self._nav_on = {}, {}
        icons = ("Home", "Angler", "Setup", "Keybinds", "Tuning", "Log", "Credits")
        if not fl.get("cam_map"):
            ctk.CTkFrame(side, fg_color=C["border"], height=1).pack(fill="x", padx=18, pady=(16, 10))
        for name in (icons if not fl.get("cam_map") else ()):
            b = ctk.CTkButton(side, text=f"   {name}", image=nav_icon(name, C["text"]), anchor="w",
                              height=34 if fl.get("art_big") else 40,
                              corner_radius=max(8, C["radius"] - 4), fg_color="transparent",
                              hover_color=C["card2"], text_color=C["text"], font=F(13, "bold"),
                              command=lambda n=name: self.show(n))
            b.pack(fill="x", padx=12, pady=2)
            self.nav[name] = b

        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=16)
        self.power = None
        if fl.get("crt"):
            pw = ctk.CTkFrame(side, fg_color=C["card2"], corner_radius=C["radius"])
            pw.pack(side="bottom", fill="x", padx=14, pady=(0, 2))
            self.power = ctk.CTkLabel(pw, text="Power left: 100%", font=F(12, "bold"),
                                      text_color=C["text"], anchor="w")
            self.power.pack(fill="x", padx=12, pady=(10, 2))
            ur = ctk.CTkFrame(pw, fg_color="transparent")
            ur.pack(fill="x", padx=12, pady=(0, 10))
            ctk.CTkLabel(ur, text="Usage:", font=F(12, "bold"), text_color=C["text"]).pack(side="left")
            self.usage = tk.Canvas(ur, width=90, height=18, bg=C["card2"], highlightthickness=0)
            self.usage.pack(side="left", padx=(8, 0))
            self._usage_n = -1
        if fl.get("art_big"):
            big = theme_art(150)
            if big is not None:
                ctk.CTkLabel(side, text="", image=big).pack(side="bottom", pady=(0, 0))
                if fl.get("hello"):
                    bub = ctk.CTkLabel(side, text=fl["hello"], font=F(11, "bold"), text_color=C["accent"],
                                       fg_color=C["card2"], corner_radius=12, wraplength=170)
                    bub.pack(side="bottom", padx=14, pady=(0, 4), ipadx=6, ipady=4)
        ctk.CTkLabel(bottom, text="THEME", text_color=C["muted"], font=F(10, "bold")).pack(anchor="w")
        ts = Select(bottom, list(THEMES), self.ui["theme"], self.set_theme, width=186)
        ts.set(self.ui["theme"])
        ts.pack(fill="x", pady=(4, 12))
        ctk.CTkLabel(bottom, text=f"made by {AUTHOR}" + ("  " + fl["icon"] if fl.get("icon") else ""),
                     text_color=C["muted"], font=F(10)).pack(anchor="w")

        self.content = ctk.CTkFrame(root, fg_color=C["bg"], corner_radius=0)
        if self.rebuilding and keep_drawn(self.content, 0):
            self.unseen.append(self.content)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.logbox = self.check_lbl = self.report_box = None      # made with their pages
        self._viz_key = None
        self.stage = ctk.CTkFrame(self.content, fg_color=C["bg"], corner_radius=0)
        self.stage.pack(fill="both", expand=True, padx=24, pady=20)
        self._on_stage = None
        self.pages = Pages({n: ctk.CTkFrame(self.stage, fg_color=C["bg"], corner_radius=0) for n in icons},
                           {"Home": self.build_home, "Angler": self.build_angler, "Setup": self.build_setup,
                            "Keybinds": self.build_keys, "Tuning": self.build_tuning,
                            "Log": self.build_log, "Credits": self.build_credits})
        for p in self.pages.values():
            keep_drawn(p)
        self.pages["Home"]
        self.build_hud()
        self._shown = {}
        self.show(self.page)
        self.root.after(500, lambda p=self.pages: self._build_ahead(p))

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

    # ----------------------------------------------------------------- security-cam sidebar
    CAMS = (("Home", "01", "OFFICE"), ("Setup", "02", "SETUP"), ("Tuning", "03", "TUNING"),
            ("Log", "04", "LOG ROOM"), ("Credits", "05", "CREDITS"), ("Angler", "06", "ANGLER"),
            ("Keybinds", "07", "KEYBINDS"))

    def build_cam_side(self, side):
        bg = C["card"]
        self.cam_clock = tk.Label(side, text="12:00 AM", bg=bg, fg=C["text"],
                                  font=("Consolas", 24, "bold"), anchor="w")
        self.cam_clock.pack(fill="x", padx=14, pady=(14, 0))
        tk.Label(side, text="NIGHT SHIFT  \u00b7  FISCH", bg=bg, fg=C["muted"],
                 font=("Consolas", 9, "bold"), anchor="w").pack(fill="x", padx=16)
        self.cam = tk.Canvas(side, width=200, height=262, bg=bg, highlightthickness=0, cursor="hand2")
        self.cam.pack(padx=7, pady=(10, 0))
        self.cam_lbl = tk.Label(side, text="", bg=bg, fg=C["text"], font=(C["font"], 13, "bold"), anchor="w")
        self.cam_lbl.pack(fill="x", padx=16, pady=(2, 0))
        self.cam.bind("<Button-1>", self._cam_click)
        self._draw_cam_map()

    def _cam_nodes(self):
        # page -> circle centre on the map
        return {"Home": (148, 44), "Setup": (52, 92), "Tuning": (146, 132), "Log": (52, 164), "Credits": (148, 222),
                "Angler": (48, 28), "Keybinds": (52, 230)}

    def _draw_cam_map(self):
        c = self.cam
        c.delete("all")
        wall = blend(C["card"], C["text"], 0.38)
        lw = 3
        # floor plan (rooms + corridors)
        rooms = ((96, 14, 196, 76), (8, 56, 96, 128), (100, 98, 196, 168), (8, 142, 96, 194),
                 (100, 186, 196, 256), (8, 6, 88, 50), (8, 204, 96, 256))
        for (x0, y0, x1, y1) in rooms:
            c.create_rectangle(x0, y0, x1, y1, outline=wall, width=lw)
        for (x0, y0, x1, y1) in ((96, 40, 96, 52), (96, 120, 100, 120), (60, 128, 60, 142), (60, 194, 60, 204),
                                 (148, 76, 148, 98), (148, 168, 148, 186), (96, 230, 100, 230)):
            c.create_line(x0, y0, x1, y1, fill=C["card"], width=lw + 4)
        # doorways / corridors
        c.create_line(60, 128, 60, 142, fill=wall, width=1, dash=(3, 3))
        c.create_line(60, 194, 60, 204, fill=wall, width=1, dash=(3, 3))
        c.create_line(148, 76, 148, 98, fill=wall, width=1, dash=(3, 3))
        c.create_line(148, 168, 148, 186, fill=wall, width=1, dash=(3, 3))
        c.create_line(96, 92, 120, 92, fill=wall, width=1, dash=(3, 3))
        c.create_line(96, 230, 120, 230, fill=wall, width=1, dash=(3, 3))
        sel = getattr(self, "page", "Home")
        for name, num, _ in self.CAMS:
            x, y = self._cam_nodes()[name]
            on = name == sel
            r = 19 if on else 16
            if on:
                c.create_oval(x - r - 5, y - r - 5, x + r + 5, y + r + 5, fill="#2a5bd7", outline="")
                c.create_polygon(x, y - r - 14, x - 7, y - r - 2, x + 7, y - r - 2, fill="#2a5bd7", outline="")
                c.create_oval(x - 4, y - r - 20, x + 4, y - r - 12, fill="#2a5bd7", outline="")
            c.create_oval(x - r, y - r, x + r, y + r, fill="#f2f2f2", outline="#111111", width=2)
            c.create_oval(x - r + 3, y - r + 3, x + r - 3, y + r - 3, outline="#111111", width=1)
            c.create_text(x, y + 1, text=num, fill="#0b0b0b", font=(C["font"], 15 if on else 13, "bold"))
        label = next((f"CAM {n}  \u00b7  {t}" for p, n, t in self.CAMS if p == sel), "")
        try:
            self.cam_lbl.configure(text=label)
        except Exception:
            pass

    def _cam_click(self, ev):
        for name, (x, y) in self._cam_nodes().items():
            if (ev.x - x) ** 2 + (ev.y - y) ** 2 <= 24 ** 2:
                self.show(name)
                return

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
            self._nav_on[n] = n == name
            col = C["accent"] if n == name else C["text"]
            b.configure(fg_color=C["sel"] if n == name else "transparent", text_color=col,
                        image=nav_icon(n, col))
        if getattr(self, "cam", None) is not None and C["flavor"].get("cam_map"):
            try:
                self._draw_cam_map()
            except Exception:
                pass

    def _park(self, page):
        """Keep a page next to the visible area at its present size (resizing leaves it alone)."""
        w, h = self.stage.winfo_width(), self.stage.winfo_height()
        if w > 1 and h > 1:
            tk.Place.place_configure(page, relx=2, rely=0, relwidth=0, relheight=0, width=w, height=h)
        else:                                        # the window isn't laid out yet
            page.place_forget()

    def page_title(self, parent, text, sub):
        ctk.CTkLabel(parent, text=text, font=F(24, "bold"), text_color=C["text"]).pack(anchor="w")
        ctk.CTkLabel(parent, text=sub, font=F(12), text_color=C["muted"]).pack(anchor="w", pady=(0, 12))

    # ----------------------------------------------------------------- Home
    def build_home(self, page):
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x")
        left = ctk.CTkFrame(top, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text=C["flavor"].get("page_title", "Dashboard"), font=F(24, "bold"),
                     text_color=C["text"]).pack(anchor="w")
        self.status = ctk.CTkLabel(left, text="Ready.", text_color=C["muted"], anchor="w",
                                   justify="left", wraplength=520, font=F(12, "bold"))
        self.status.pack(anchor="w")
        self.pill = ctk.CTkLabel(top, text="IDLE", width=124, height=34, corner_radius=17,
                                 fg_color=C["card2"], text_color=C["muted"], font=F(12, "bold"))
        self.pill.pack(side="right")
        self.night = None
        if C["flavor"].get("crt") and not C["flavor"].get("feed"):
            nb = ctk.CTkFrame(top, fg_color="transparent")
            nb.pack(side="right", padx=(0, 18))
            self.night = ctk.CTkLabel(nb, text="12 AM", font=ctk.CTkFont("Consolas", 30, "bold"),
                                      text_color=C["text"])
            self.night.pack(anchor="e")
            self.night_sub = ctk.CTkLabel(nb, text="Night 1", font=ctk.CTkFont("Consolas", 11, "bold"),
                                          text_color=C["muted"])
            self.night_sub.pack(anchor="e")

        stats = ctk.CTkFrame(page, fg_color="transparent")
        stats.pack(fill="x", pady=(14, 8))
        self.stat = {}
        spec = (("catches", "CAUGHT", C["green"]), ("lost", "GOT AWAY", C["red"]),
                ("rate", "PER HOUR", C["accent"]), ("runtime", "RUNTIME", C["amber"]))
        for i, (key, name, col) in enumerate(spec):
            c = self.card(stats)
            c.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 5, 0 if i == 3 else 5))
            stats.grid_columnconfigure(i, weight=1, uniform="stat")
            head = ctk.CTkFrame(c, fg_color="transparent")
            head.pack(fill="x", padx=14, pady=(12, 0))
            ctk.CTkLabel(head, text="\u25CF", text_color=col, font=F(12)).pack(side="left")
            ctk.CTkLabel(head, text="  " + name, font=F(10, "bold"), text_color=C["muted"]).pack(side="left")
            v = ctk.CTkLabel(c, text="0", font=F(26, "bold"), text_color=C["text"])
            v.pack(anchor="w", padx=14, pady=(2, 12))
            self.stat[key] = v

        viz = self.card(page)
        viz.pack(fill="x", pady=8)
        hdr = ctk.CTkFrame(viz, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(12, 4))
        crt = C["flavor"].get("crt")
        ctk.CTkLabel(hdr, text="CAM 01  \u00b7  LAKE" if crt else "LIVE MINIGAME", text_color=C["muted"],
                     font=F(10, "bold")).pack(side="left")
        self.rec = None
        if crt and not C["flavor"].get("feed"):
            self.rec = ctk.CTkLabel(hdr, text="\u25CF REC", text_color=C["red"], font=F(10, "bold"))
            self.rec.pack(side="left", padx=(12, 0))
        self.viz_info = ctk.CTkLabel(hdr, text="", text_color=C["muted"], font=ctk.CTkFont("Consolas", 11))
        self.viz_info.pack(side="right")
        feed = C["flavor"].get("feed")
        self.viz = tk.Canvas(viz, height=196 if feed else 128,
                             bg=blend(C["card"], "#000000", 0.4) if crt else C["card"], highlightthickness=0, bd=0)
        self._feed_img = None
        self._feed_size = None
        self.viz.pack(fill="x", padx=16, pady=(0, 6))
        leg = ctk.CTkFrame(viz, fg_color="transparent")
        if not feed:
            leg.pack(fill="x", padx=16, pady=(0, 12))
        else:
            ctk.CTkFrame(viz, fg_color="transparent", height=6).pack()
        for txt, col in (("your bar", C["text"]), ("holding", C["green"]), ("fish", C["accent"]),
                         ("catch progress", C["amber"])):
            ctk.CTkLabel(leg, text="\u25A0", text_color=col, width=14, font=F(11)).pack(side="left")
            ctk.CTkLabel(leg, text=txt + "     ", text_color=C["muted"], font=F(10)).pack(side="left")
        self.fps_lbl = ctk.CTkLabel(leg, text="", text_color=C["muted"], font=F(10))
        self.fps_lbl.pack(side="right")

        quick = self.card(page)
        quick.pack(fill="x", pady=8)
        qr = ctk.CTkFrame(quick, fg_color="transparent")
        qr.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(qr, text="ROD", text_color=C["muted"], font=F(10, "bold"), width=46, anchor="w"
                     ).pack(side="left", padx=(0, 6))
        fw = 232 if C["font"] == "Consolas" else 266          # wide letters: leave room for the switches
        self.rod_sel = Select(qr, list(ROD_PROFILES), PROFILE_LABEL[self.cfg.detector_mode],
                              self.set_rod, width=fw)
        self.rod_sel.set(PROFILE_LABEL[self.cfg.detector_mode])
        self.rod_sel.pack(side="left")
        ctk.CTkButton(qr, text="Auto Appraise", width=126, height=32, fg_color=C["card2"],
                      hover_color=C["card2_h"], text_color=C["text"], border_width=1,
                      border_color=C["accent"], font=F(12, "bold"),
                      command=self.open_appraise).pack(side="right")
        ctk.CTkLabel(qr, text="EQUIP", text_color=C["muted"], font=F(10, "bold")).pack(side="left", padx=(14, 6))
        self.apply_equip_name(self.cfg.detector_mode, self.equip_name_for(self.cfg.detector_mode))
        self.equip_var = tk.StringVar(value=self.cfg.equip_rod)
        self._equip_sync = False

        def on_equip(*_):
            if self._equip_sync:
                return
            self.apply_equip_name(self.cfg.detector_mode, self.equip_var.get().strip())
            self.save()
        self.equip_var.trace_add("write", on_equip)
        ctk.CTkEntry(qr, textvariable=self.equip_var, width=60, height=32,
                     corner_radius=max(6, C["radius"] - 4) if C["radius"] else 0, border_width=1, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="left", fill="x", expand=True, padx=(0, 10))
        er = ctk.CTkFrame(quick, fg_color="transparent")
        er.pack(fill="x", padx=16, pady=(4, 8))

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
                tk.Frame(er, bg=C["card"], width=1, height=1).pack(side="left", expand=True, before=sw)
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
        chips = ctk.CTkFrame(quick, fg_color="transparent")
        chips.pack(fill="x", padx=16, pady=(2, 12))
        self.chip = {}
        for key, label in (("pc", "Perfect casts"), ("succ", "Success"), ("notes", "Notes"),
                           ("fps", "Scan")):
            c = ctk.CTkFrame(chips, fg_color=C["card2"], corner_radius=10)
            c.pack(side="left", padx=(0, 8))
            ctk.CTkLabel(c, text=label, text_color=C["muted"], font=F(10)).pack(side="left", padx=(10, 6), pady=5)
            v = ctk.CTkLabel(c, text="-", text_color=C["text"], font=F(11, "bold"))
            v.pack(side="left", padx=(0, 10))
            self.chip[key] = v
        self.spark = tk.Canvas(chips, height=26, width=200, bg=C["card"], highlightthickness=0, bd=0)
        self.spark.pack(side="right")
        ctk.CTkLabel(chips, text="catches / min", text_color=C["muted"], font=F(9)).pack(side="right", padx=(0, 6))

        btns = ctk.CTkFrame(page, fg_color="transparent")
        if C["flavor"].get("feed"):
            self.build_wall_panel(page)
        else:
            btns.pack(fill="x", pady=(10, 4))
        self.main_btn = ctk.CTkButton(btns, text=C["flavor"].get("start", "\u25B6   START") + f"  ({self.key('run')})",
                                      height=58, corner_radius=C["radius"] + 2, font=F(19, "bold"),
                                      fg_color=C["accent"], text_color=C["accent_t"],
                                      hover_color=C["accent_h"], command=self.toggle)
        self.main_btn.pack(side="left", fill="x", expand=True)
        self.prev_btn = ctk.CTkButton(btns, text="\u25C9  Preview", width=150, height=58,
                                      corner_radius=C["radius"] + 2, font=F(14, "bold"),
                                      fg_color=C["card2"], hover_color=C["card2_h"], text_color=C["text"],
                                      border_width=1, border_color=C["border"], command=self.toggle_preview)
        self.prev_btn.pack(side="left", padx=(10, 0))
        if not C["flavor"].get("feed"):
            ctk.CTkLabel(page, text=f"{self.key('run')} start / stop      {self.key('stop')} emergency stop      Preview = watch detection, no clicks",
                         text_color=C["muted"], font=F(11)).pack(pady=(6, 0))
        if C["flavor"].get("skin") == "night":
            ch = tk.Canvas(page, height=30, bg=C["bg"], highlightthickness=0, cursor="hand2")
            ch.pack(fill="x", side="bottom", pady=(0, 2))

            def chev(e=None):
                ch.delete("all")
                w = max(200, ch.winfo_width())
                col = blend(C["bg"], C["text"], 0.55)
                x0, x1 = w * 0.18, w * 0.82
                ch.create_rectangle(x0, 4, x1, 28, fill=blend(C["bg"], C["text"], 0.10),
                                    outline=blend(C["bg"], C["text"], 0.35), width=2)
                for cx in (w * 0.5,):
                    for dy in (0, 8):
                        ch.create_line(cx - 16, 21 - dy, cx, 11 - dy, cx + 16, 21 - dy, fill=col, width=3)
            ch.bind("<Configure>", chev)
            ch.bind("<Button-1>", lambda e: self.show("Log"))

    # ----------------------------------------------------------------- Setup
    def build_setup(self, page):
        self.page_title(page, "Setup", "Three steps and you're fishing.")
        f = self.scroll(page)
        f.pack(fill="both", expand=True)
        steps = (("1", "Open Fisch", "Stand at the water. Windowed or fullscreen both work."),
                 ("2", "Equip your rod", "Hold the rod yourself before pressing Start."),
                 ("3", f"Press {self.key('run')}", "Leave Rod on 'Auto' for any rod skin. Roblox is focused for you."))
        for num, head, text in steps:
            r = ctk.CTkFrame(f, fg_color=C["card2"], corner_radius=C["radius"] - 2)
            r.pack(fill="x", padx=10, pady=6)
            dot = ctk.CTkFrame(r, width=36, height=36, corner_radius=18, fg_color=C["accent"])
            dot.pack(side="left", padx=14, pady=12)
            ctk.CTkLabel(dot, text=num, width=16, height=20, text_color=C["accent_t"], fg_color="transparent",
                         font=F(16, "bold")).place(relx=0.5, rely=0.5, anchor="center")
            col = ctk.CTkFrame(r, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(col, text=head, text_color=C["text"], font=F(14, "bold"), height=22).pack(anchor="w")
            ctk.CTkLabel(col, text=text, text_color=C["muted"], font=F(11), justify="left", height=18,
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
        if self.appraiser is not None:
            self.appraiser.stop()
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
            for tool in (self.appraiser, self.angler, self.scaler):
                if tool is not None:
                    tool.stop()
        elif name == "appraise":
            if appraising:
                self.appraiser.stop()
                return
            self.open_appraise()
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
        r = self.row(f, "Picture for this theme", "Any PNG/JPG/GIF you have - shown in the sidebar and Credits")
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
        self.switch(f, "Use a hotbar item every few minutes", lambda: self.cfg.timed_item,
                    lambda v: setattr(self.cfg, "timed_item", v),
                    sub="Totem, sundial, bait crate... - holds it, clicks once, then takes the rod back")
        yield
        self.entry(f, "Item hotbar slot", "timed_item_key", sub="3-9 (1 is the rod, 2 is the Equipment Bag)")
        self.slider(f, "Use it every", "timed_item_every_min", 1, 60, 59, lambda v: f"{int(v)} min")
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
        self.hud.configure(bg=C["card"])
        self.hud_lbl = tk.Label(self.hud, text="", bg=C["card"], fg=C["text"], padx=16, pady=8,
                                font=(C["font"], 11, "bold"))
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
        if getattr(self, "appr_win", None) is not None:
            try:
                self.appr_win.deiconify()
                self.appr_win.lift()
                return
            except Exception:
                self.appr_win = None
        cfg = self.ui.setdefault("appraise", {"count": 20, "delay": 2.5})
        w = ctk.CTkToplevel(self.root)
        w.title(f"{APP_NAME} - Auto Appraise")
        w.geometry("600x760")
        self.paint_first(w)
        w.configure(fg_color=C["bg"])
        w.attributes("-topmost", True)
        self.appr_win = w

        def closed():
            if self.appraiser is not None:
                self.appraiser.stop()
            self.appr_win = None
            w.destroy()
        w.protocol("WM_DELETE_WINDOW", closed)
        foot = ctk.CTkFrame(w, fg_color=C["card"], corner_radius=C["radius"])      # always in sight
        foot.pack(side="bottom", fill="x", padx=12, pady=(0, 12))
        f = self.scroll(w, border_width=0)
        f.pack(fill="both", expand=True, padx=12, pady=(12, 8))

        def step(num, head, text):
            r = ctk.CTkFrame(f, fg_color="transparent")
            r.pack(fill="x", padx=10, pady=(12, 2))
            dot = ctk.CTkFrame(r, width=28, height=28, corner_radius=14, fg_color=C["accent"])
            dot.pack(side="left", anchor="n", padx=(0, 10), pady=2)
            ctk.CTkLabel(dot, text=num, width=12, height=16, text_color=C["accent_t"], fg_color="transparent",
                         font=F(13, "bold")).place(relx=0.5, rely=0.5, anchor="center")
            col = ctk.CTkFrame(r, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(col, text=head, text_color=C["text"], font=F(13, "bold"), height=20).pack(anchor="w")
            ctk.CTkLabel(col, text=text, text_color=C["muted"], font=F(11), justify="left").pack(anchor="w")
        ctk.CTkLabel(f, text="Auto Appraise  (Appraise Anywhere gamepass)", text_color=C["text"],
                     font=F(15, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        ctk.CTkLabel(f, text="Appraises one fish again and again until it gets a mutation you want.\n"
                             "You need the gamepass, and every appraisal costs C$.",
                     text_color=C["muted"], font=F(11), justify="left").pack(anchor="w", padx=10)
        step("1", "Get your fish ready in Roblox",
             "Put the fish in your hotbar and hold it. Then open your bag and\n"
             "click the fish, so that you can see the Appraise button.")
        step("2", "Show the macro where the buttons are",
             "Press Set, then move your mouse onto the button in Roblox.\n"
             "Don't click, just keep it there for 3 seconds. You only do this once.")
        status = {}
        rows = (("appraise", "Appraise button", None),
                ("confirm", "Yes / confirm button", "only if the game asks you to confirm"))
        for key, label, sub in rows:
            r = self.row(f, label, sub)
            st = ctk.CTkLabel(r, text="", text_color=C["muted"], font=F(11), width=110, anchor="e")
            ctk.CTkButton(r, text="Clear", width=56, fg_color=C["card2"], hover_color=C["card2_h"],
                          text_color=C["text"], font=F(11),
                          command=lambda k=key: (cfg.pop(k, None), self.save(), refresh())).pack(side="right")
            ctk.CTkButton(r, text="Set", width=56, fg_color=C["accent"], hover_color=C["accent_h"],
                          text_color=C["accent_t"], font=F(11, "bold"),
                          command=lambda k=key: pick(k, 3)).pack(side="right", padx=(0, 6))
            st.pack(side="right", padx=(0, 8))
            status[key] = st

        def refresh():
            for k, st in status.items():
                v = cfg.get(k)
                st.configure(text="\u2714 set" if v else "not set",
                             text_color=C["green"] if v else C["muted"])

        def pick(key, left):
            if left > 0:
                status[key].configure(text=f"hover... {left}", text_color=C["amber"])
                w.after(1000, lambda: pick(key, left - 1))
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
        step("3", "Pick the mutations you want",
             "It stops as soon as your fish gets one of them.\n"
             "If you pick none, it never stops for a good one.")
        r = self.row(f, "Stop when it gets")
        picked = ctk.CTkLabel(r, text="", text_color=C["accent"], font=F(11, "bold"))
        ctk.CTkButton(r, text="Clear", width=56, fg_color=C["card2"], hover_color=C["card2_h"],
                      text_color=C["text"], font=F(11),
                      command=lambda: want(None)).pack(side="right")
        picked.pack(side="right", padx=(0, 8))
        chips = {}

        def paint(name):
            on = name in cfg["wanted"]
            chips[name].configure(fg_color=C["accent"] if on else C["card2"],
                                  hover_color=C["accent_h"] if on else C["card2_h"],
                                  text_color=C["accent_t"] if on else C["text"])

        def want(name):
            """Click = on / off; None = all off."""
            old = list(cfg["wanted"])
            cfg["wanted"] = [n for n in known if (n in old) != (n == name)] if name else []
            for n in ([name] if name else old):
                paint(n)
            picked.configure(text=f"{len(cfg['wanted'])} picked")
            self.save()
        for title, group in (("", MUTATIONS), ("Shiny / size", ATTRIBUTES), ("Only during events", EVENT_MUTATIONS)):
            if title:
                ctk.CTkLabel(f, text=title, text_color=C["muted"], font=F(10, "bold"), height=16
                             ).pack(anchor="w", padx=14, pady=(8, 2))
            grid = ctk.CTkFrame(f, fg_color="transparent")
            grid.pack(fill="x", padx=12)
            for i, (name, mult) in enumerate(group):
                grid.grid_columnconfigure(i % 4, weight=1, uniform="m")
                chips[name] = ctk.CTkButton(grid, text=name + (f"  {mult:g}x" if mult else ""), width=60, height=26,
                                            corner_radius=8, font=F(11), command=lambda n=name: want(n))
                chips[name].grid(row=i // 4, column=i % 4, sticky="ew", padx=2, pady=2)
                paint(name)
        picked.configure(text=f"{len(cfg['wanted'])} picked")
        nv = tk.StringVar(value=str(cfg.get("count", 20)))
        dv = tk.StringVar(value=str(cfg.get("delay", 2.5)))
        step("4", "Choose how many times",
             "It stops after this many, even if you didn't get your mutation.")
        r = self.row(f, "How many appraisals")
        ctk.CTkEntry(r, textvariable=nv, width=70, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="right")
        r = self.row(f, "Seconds between appraisals", "raise it if appraisals get skipped")
        ctk.CTkEntry(r, textvariable=dv, width=70, fg_color=C["card2"], border_color=C["border"],
                     text_color=C["text"], font=F(12)).pack(side="right")
        prog = ctk.CTkLabel(foot, text="", text_color=C["text"], font=F(12), wraplength=530, justify="left")
        btn = ctk.CTkButton(foot, text="\u25B6  Start appraising", height=44, fg_color=C["accent"],
                            hover_color=C["accent_h"], text_color=C["accent_t"], font=F(14, "bold"))

        ended = [""]                       # why the last run stopped

        def done(why):
            ended[0] = why
            self.root.after(0, lambda: btn.winfo_exists() and btn.configure(text="\u25B6  Start appraising"))

        def toggle():
            if self.appraiser is not None and self.appraiser.running:
                self.appraiser.stop()
                return
            if not cfg.get("appraise"):
                prog.configure(text="Set the Appraise button first (step 2).", text_color=C["red"])
                return
            self.stop()                    # fishing, a countdown or an equip: never both at once
            if self.angler is not None:
                self.angler.stop()
            try:
                n, d = max(1, int(nv.get())), max(0.8, float(dv.get()))
                if not 0.8 <= float(dv.get() or 0) + 0.8 <= 3600:
                    raise ValueError
                cfg["count"], cfg["delay"] = n, d
            except ValueError:
                prog.configure(text="Count and seconds must be numbers.", text_color=C["red"])
                return
            self.save()
            ended[0] = ""
            self.appraiser = AutoAppraiser(tuple(cfg["appraise"]),
                                           tuple(cfg["confirm"]) if cfg.get("confirm") else None, None,
                                           cfg["count"], cfg["delay"],
                                           lambda m: self.root.after(0, lambda: self.log(m)), done,
                                           wanted=cfg["wanted"])
            self.appraiser.start()
            btn.configure(text=f"\u25A0  Stop ({self.key('stop')})")
            self.log(f"Auto appraise: {cfg['count']} appraisals, {self.key('stop')} to stop")

        def tick():
            if self.appr_win is None:
                return
            a = self.appraiser
            if a is not None:
                seen, why = getattr(a, "last_seen", ""), ended[0]
                looking = a.running and not a.done and not seen and cfg["wanted"]
                fine = a.running or why in ("", "done", "stopped") or why.startswith(("got ", "it already has "))
                prog.configure(text=f"Appraised {a.done} / {a.count}"
                               + ("  - looking at your fish..." if looking else "" if a.running
                                  else f"  - {why or 'finished'}") + (f"   \u00b7   {seen}" if seen else ""),
                               text_color=C["text"] if fine else C["red"])
            w.after(300, tick)
        btn.configure(command=toggle)
        self.appr_toggle = toggle
        btn.pack(fill="x", padx=12, pady=(12, 4))
        ctk.CTkLabel(foot, text=f"Press Start{self._or_key('appraise')}, keep the bag open and leave the mouse alone. "
                                f"{self.key('stop')} stops it.",
                     text_color=C["muted"], font=F(11), height=18).pack(anchor="w", padx=12)
        prog.pack(anchor="w", padx=12, pady=(0, 10))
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
        self.save()
        self.stop()                    # preview, an old countdown or an old equip
        for tool in (self.appraiser, self.angler, self.scaler):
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

    def _send_summary(self):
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
    def draw_viz(self, tel, running):
        c = self.viz
        w = max(80, c.winfo_width())
        d = tel.detection
        live = tel.state in (BotState.REELING, BotState.PREVIEW) and (d.bar_detected or d.fish_detected)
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
        h = int(c.cget("height"))
        pad = 16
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
        elif skin == "rpg":
            c.create_rectangle(pad, y0, w - pad, y1, fill="#c4dc8c", outline="#0f380f", width=3)
        else:
            self._rrect(c, pad - 1, y0 - 1, w - pad + 1, y1 + 1, r + 1, C["border"])
            self._rrect(c, pad, y0, w - pad, y1, r, C["track"])
        if not live:
            msg = ("waiting for the minigame..." if running
                   else "the minigame appears here while reeling or in Preview")
            col = {"night": "#d0d4d0", "furry": "#8a4a7e", "rpg": "#0f380f"}.get(skin, C["muted"])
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
            elif skin == "furry":
                self._rrect(c, X(d.bar_left), y0 - 5, X(d.bar_right), y1 + 5, 14,
                            "#7af5c8" if held else "#ff8fc8")
            else:
                self._rrect(c, X(d.bar_left), y0 - 5, X(d.bar_right), y1 + 5, 7,
                            C["green"] if held else C["text"])
        if d.fish_x is not None:
            fx = X(d.fish_x)
            if skin == "furry":
                self._heart(c, fx, (y0 + y1) / 2 - 2, 11, "#e83e8c")
            elif skin == "rpg":
                spr = self._sprite("rpg", "rpg_fish0.png", 40)
                if spr is not None:
                    c.create_image(fx, (y0 + y1) / 2, image=spr)
                else:
                    c.create_rectangle(fx - 4, y0 - 12, fx + 4, y1 + 12, fill="#0f380f", outline="")
            else:
                self._rrect(c, fx - 4, y0 - 16, fx + 4, y1 + 16, 4, C["accent"])
        prog = getattr(tel, "progress", None)
        if skin == "rpg":
            prog_draw = None              # shown as the fish's HP instead
        else:
            prog_draw = prog
        if prog_draw is not None:
            py = y1 + 26
            self._rrect(c, pad, py, w - pad, py + 7, 3, C["track"])
            if prog > 0.01:
                self._rrect(c, pad, py, pad + span * min(1.0, prog), py + 7, 3,
                            "#ff6fae" if skin == "furry" else C["amber"])
        if d.fish_x is not None and d.bar_left is not None:
            inside = d.bar_left <= d.fish_x <= d.bar_right
            txt = ("ON FISH" if inside else "chasing") + ("   HOLD" if held else "   release")
            if prog is not None:
                txt += f"   {int(prog * 100)}%"
            self.show_val("vizinfo", self.viz_info, text=txt)

    # ----------------------------------------------------------------- night shift: wall panel
    def build_wall_panel(self, page):
        self.panel = tk.Canvas(page, height=104, bg=C["bg"], highlightthickness=0)
        self.panel.pack(fill="x", pady=(10, 2))
        self._panel_key = None
        self._panel_hits = {}
        self.panel.bind("<Configure>", lambda e: self._draw_panel(force=True))
        self.panel.bind("<Button-1>", self._panel_click)
        self.panel.bind("<Motion>", self._panel_motion)
        self.panel.bind("<Leave>", lambda e: setattr(self, "_panel_hover", None))

    def _panel_at(self, x, y):
        for name, (x0, y0, x1, y1) in self._panel_hits.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return name
        return None

    def _panel_click(self, ev):
        name = self._panel_at(ev.x, ev.y)
        acts = {"door": self.toggle, "light": self.toggle_preview,
                "log": lambda: self.show("Log"), "tune": lambda: self.show("Tuning")}
        if name in acts:
            acts[name]()

    def _panel_motion(self, ev):
        self._panel_hover = self._panel_at(ev.x, ev.y)

    def _panel_furry(self, c, w, h, door_on, light_on, phase):
        self._panel_hits = {}
        hov = getattr(self, "_panel_hover", None)

        def paw(name, x0, x1, pad_col, label, sub):
            up = 3 if hov == name else 0
            self._rrect(c, x0 + 3, 6, x1 + 3, h - 2, 26, blend(C["bg"], "#000000", 0.25))
            self._rrect(c, x0, 3 - up, x1, h - 5 - up, 26, C["card"])
            cx, cy = x0 + 58, h // 2 + 6 - up
            toe = blend(pad_col, "#ffffff", 0.15)
            for dx, dy, rr in ((-26, -22, 10), (-9, -32, 11), (9, -32, 11), (26, -22, 10)):
                c.create_oval(cx + dx - rr, cy + dy - rr, cx + dx + rr, cy + dy + rr, fill=toe, outline="")
            c.create_oval(cx - 26, cy - 12, cx + 26, cy + 26, fill=pad_col, outline="")
            c.create_oval(cx - 14, cy - 6, cx - 2, cy + 4, fill=blend(pad_col, "#ffffff", 0.5), outline="")
            c.create_text(x0 + 104, h // 2 - 10 - up, anchor="w", text=label, fill=C["accent"],
                          font=(C["font"], 22, "bold"))
            c.create_text(x0 + 104, h // 2 + 16 - up, anchor="w", text=sub, fill=C["muted"],
                          font=(C["font"], 11, "bold"))
            self._panel_hits[name] = (x0, 0, x1, h)

        split = int(w * 0.6)
        paw("door", 0, split - 8, "#7af5c8" if door_on else "#ff79c6",
            "STOP  >w<" if door_on else "START  :3", f"{self.key('stop')} to stop" if door_on else f"{self.key('run')}  \u00b7  boop to fish")
        paw("light", split + 8, w - 4, "#fff1a8" if light_on else "#c9a8ff", "PEEK",
            "preview on" if light_on else "preview  \u00b7  no clicks")
        # sparkle that walks around the start paw while running
        if door_on:
            a = phase / 12 * 2 * math.pi
            sx, sy = 58 + 46 * math.cos(a), h // 2 + 2 + 40 * math.sin(a)
            self._heart(c, sx, sy, 6, "#ffffff")

    def _panel_rpg(self, c, w, h, door_on, light_on, phase):
        self._panel_hits = {}
        ink, paper = "#0f380f", "#c4dc8c"
        hov = getattr(self, "_panel_hover", None) or "door"
        c.create_rectangle(4, 4, w - 4, h - 4, fill=paper, outline=ink, width=4)
        c.create_rectangle(10, 10, w - 10, h - 10, outline=ink, width=1)
        items = (("door", "STOP" if door_on else "START"), ("light", "PREVIEW" + (" \u2713" if light_on else "")),
                 ("log", "LOG"), ("tune", "TUNING"))
        cw = (w - 40) / 2
        for i, (name, label) in enumerate(items):
            col, row = i % 2, i // 2
            x = 30 + col * cw
            y = 30 + row * 40
            if name == hov and phase == 0:
                c.create_polygon(x, y - 8, x, y + 8, x + 11, y, fill=ink, outline="")
            c.create_text(x + 22, y, anchor="w", text=label, fill=ink, font=("Consolas", 18, "bold"))
            self._panel_hits[name] = (x - 6, y - 18, x + cw - 20, y + 18)

    def _draw_panel(self, force=False):
        c = getattr(self, "panel", None)
        if c is None:
            return
        running = self.bot.is_running if hasattr(self, "bot") else False
        active = running or getattr(self, "starting", False)
        door_on = active and not getattr(self, "preview", False)
        light_on = bool(getattr(self, "preview", False) and running)
        skin = C["flavor"].get("skin", "night")
        phase = int(time.time() * 2.5) % 2 if skin == "rpg" else (int(time.time() * 6) % 12 if skin == "furry" else 0)
        if self.cfg.low_perf:
            phase = 0
        key = (door_on, light_on, c.winfo_width(), phase, getattr(self, "_panel_hover", None))
        if key == self._panel_key and not force:
            return
        self._panel_key = key
        c.delete("all")
        w = max(300, c.winfo_width())
        h = int(c.cget("height"))
        if skin == "furry":
            return self._panel_furry(c, w, h, door_on, light_on, phase)
        if skin == "rpg":
            return self._panel_rpg(c, w, h, door_on, light_on, phase)
        metal, edge, dark = "#3b3f44", "#6c7178", "#17191b"

        def plate(x0, x1):
            c.create_rectangle(x0 + 4, 6, x1 + 4, h - 2, fill="#000000", outline="")
            c.create_rectangle(x0, 2, x1, h - 6, fill=metal, outline=edge, width=2)
            c.create_rectangle(x0 + 6, 8, x1 - 6, h - 12, outline=dark, width=1)
            for (rx, ry) in ((x0 + 12, 14), (x1 - 12, 14), (x0 + 12, h - 18), (x1 - 12, h - 18)):
                c.create_oval(rx - 4, ry - 4, rx + 4, ry + 4, fill="#8a9097", outline=dark)

        def button(name, cx, cy, r, face, glow, label, sub):
            if glow:
                for k, a in ((16, 0.15), (10, 0.3)):
                    c.create_oval(cx - r - k, cy - r - k, cx + r + k, cy + r + k,
                                  fill=blend(metal, face, a), outline="")
            c.create_oval(cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6, fill=dark, outline=edge, width=2)
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=face, outline=blend(face, "#000000", 0.45), width=3)
            c.create_oval(cx - r * 0.55, cy - r * 0.7, cx + r * 0.1, cy - r * 0.25,
                          fill=blend(face, "#ffffff", 0.45), outline="")
            c.create_text(cx + r + 22, cy - 10, text=label, anchor="w", fill="#e9ecef",
                          font=("Bahnschrift Condensed", 22, "bold"))
            c.create_text(cx + r + 22, cy + 16, text=sub, anchor="w", fill="#aab0b6",
                          font=("Consolas", 10, "bold"))
            self._panel_hits[name] = (cx - r - 8, cy - r - 8, cx + r + 170, cy + r + 8)

        self._panel_hits = {}
        split = int(w * 0.62)
        plate(0, split - 8)
        plate(split + 8, w - 4)
        cy = (h - 4) // 2
        door_face = "#2fbf4a" if door_on else "#d7261e"
        button("door", 62, cy, 34, door_face, door_on, "STOP" if door_on else "START",
               f"DOOR  \u00b7  {self.key('stop')} to stop" if door_on else f"DOOR  \u00b7  {self.key('run')}")
        light_face = "#fff6c8" if light_on else "#9aa0a6"
        button("light", split + 62, cy, 30, light_face, light_on, "LIGHT",
               "PREVIEW ON" if light_on else "PREVIEW  \u00b7  no clicks")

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
                img = ImageEnhance.Brightness(img).enhance(0.62)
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
        key = (tuple(bins), C["accent"])
        if key == self._spark_key:
            return
        self._spark_key = key
        c = self.spark
        c.delete("all")
        w, h = int(c.cget("width")), int(c.cget("height"))
        top = max(1, max(bins))
        bw = w / 20.0
        for i, v in enumerate(bins):
            bh = 2 + (h - 4) * v / top if v else 2
            col = C["accent"] if v else C["card2"]
            c.create_rectangle(i * bw + 1, h - bh, (i + 1) * bw - 1, h, fill=col, outline="")

    @staticmethod
    def _rrect(c, x0, y0, x1, y1, r, fill):
        c.create_polygon(rrect_points(x0, y0, x1, y1, r), smooth=True, fill=fill, outline="")

    def tick(self):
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
        self.show_val("pill", self.pill, text=("\u25CF  " if running else "") + name.upper(), text_color=col,
                      fg_color=blend(C["card2"], col, 0.18) if running else C["card2"])
        fl = C["flavor"]
        if self.starting:
            pass
        elif self._equip_pending:
            self.show_val("status", self.status, text=f"Equipping {self.cfg.equip_rod}...  {self.key('stop')} = stop",
                          text_color=C["amber"])
        elif not running:
            self.show_val("status", self.status, text=f"Ready.  Equip your rod and press {self.key('run')}.",
                          text_color=C["muted"])
        else:
            msg = {BotState.CASTING: "Casting...",
                   BotState.WAITING: "Waiting for a bite (shaking)...",
                   BotState.REELING: fl.get("reeling", "Reeling!"),
                   BotState.RECAST_DELAY: fl.get("caught", "Caught one! Recasting...")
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
        self.show_val("fps", self.fps_lbl, text="")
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
                      text=(fl.get("stop", "\u25A0   STOP") + f"  ({self.key('stop')})") if stop_mode else fl.get("start", "\u25B6   START") + f"  ({self.key('run')})",
                      fg_color=C["red"] if stop_mode else C["accent"],
                      hover_color=C["red_h"] if stop_mode else C["accent_h"],
                      text_color=C["red_t"] if stop_mode else C["accent_t"])
        self.show_val("prevbtn", self.prev_btn, fg_color=C["sel"] if self.preview and running else C["card2"])
        if self.page == "Home" and self.root.state() != "iconic":
            self.draw_viz(tel, running)
        if getattr(self, "panel", None) is not None:
            self._draw_panel()
        if self.rec is not None:
            blink = int(time.time() * 2) % 2 == 0
            self.show_val("rec", self.rec, text_color=C["red"] if (blink or not running) else C["card"])
        if self.power is not None:
            left = max(0, 100 - int(el // 36))
            self.show_val("power", self.power, text=f"Power left: {left}%",
                          text_color=C["red"] if left <= 10 else C["text"])
            n = {BotState.REELING: 4, BotState.CASTING: 3, BotState.WAITING: 2,
                 BotState.RECAST_DELAY: 3, BotState.PREVIEW: 2}.get(st, 1)
            if n != self._usage_n:
                self._usage_n = n
                self.usage.delete("all")
                cols = (C["green"], C["green"], C["amber"], C["red"])
                for i in range(n):
                    self.usage.create_rectangle(i * 20, 1, i * 20 + 14, 17, fill=cols[i], outline="")
        if self.cam_clock is not None:
            hour = min(6, int(el // 600))
            mins = int((el % 600) // 10) if hour < 6 else 0
            self.show_val("camclock", self.cam_clock, text=f"{12 if hour == 0 else hour}:{mins:02d} AM",
                          fg=C["green"] if hour >= 6 else C["text"])
        if self.night is not None:
            hour = min(6, int(el // 600))          # every 10 minutes of fishing = one hour
            label = "12 AM" if hour == 0 else f"{hour} AM"
            self.show_val("night", self.night, text=label,
                          text_color=C["green"] if hour >= 6 else C["text"])
            self.show_val("nightsub", self.night_sub,
                          text="6 AM - SHIFT SURVIVED" if hour >= 6 else f"Night {1 + int(el // 3600)}")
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
        if running and not self.preview:
            self.show_val("hud", self.hud_lbl, text=f"\u25CF {name.upper()}   {tel.catches} caught   {self.key('stop')} = stop", fg=col)
            if not self.hud_on:
                rect = find_roblox_client_rect() if IS_WIN else (0, 0, 1200, 800)
                if rect:
                    self.hud.geometry(f"+{rect[0] + rect[2] // 2 - 150}+{rect[1] + 8}")
                self.hud.deiconify()
                self.hud_on = True
        elif self.hud_on:
            self.hud.withdraw()
            self.hud_on = False

    def close(self):
        try:
            for tool in (self.appraiser, self.angler, self.scaler):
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
