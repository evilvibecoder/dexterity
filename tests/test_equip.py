"""Regression tests for everything around the reel (auto-equip, hotbar, cast meter, appraise,
presets, config, win32 input).  Run:  py tests/test_equip.py      (exit code 0 = pass)
DEX_ROOT=<folder> runs the same tests against another copy.  No real input is ever sent: the
input functions are replaced by fakes, on top of the safety lock in autofisch/__init__.py."""
import json, os, stat, sys, tempfile, threading, time, traceback
from pathlib import Path

ROOT = Path(os.environ.get("DEX_ROOT") or Path(__file__).resolve().parent.parent)
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
import autofisch
if not hasattr(autofisch, "SAFETY"):
    sys.exit("safety lock missing: refusing to run")
import numpy as np
from autofisch import engine as E, hotbar as H, appraise as A, win32_utils as W, rodpresets as R
from autofisch.castmeter import CastMeter
from autofisch.config import AppConfig, RoiConfig
import fisch_macro as FM

TMP = Path(tempfile.mkdtemp(prefix="dex_equip_"))
FM.SETTINGS, FM.UI_FILE, FM.DEBUG_DIR = TMP / "s.json", TMP / "ui.json", TMP / "dbg"
FM.messagebox = type("MB", (), {k: staticmethod(lambda *a, **k: None)
                                for k in ("showerror", "showwarning", "showinfo")})
SAFETY = autofisch.SAFETY
TESTS = []
def test(f): TESTS.append(f); return f
def eq(a, b, msg=""): assert a == b, f"{msg}: got {a!r}, wanted {b!r}"


class Patch:
    def __init__(self, obj, **kw): self.o, self.kw = obj, kw
    def __enter__(self):
        self.old = {k: getattr(self.o, k) for k in self.kw}
        for k, v in self.kw.items(): setattr(self.o, k, v)
    def __exit__(self, *a):
        for k, v in self.old.items(): setattr(self.o, k, v)


# ------------------------------------------------------------------ virtual clock + fake game
class Clock:
    def __init__(self): self.t = 100.0; self.hooks = []
    def adv(self, s):
        self.t += max(0, s)
        for h in list(self.hooks): h(self.t)
    def perf_counter(self): return self.t
    def sleep(self, s): self.adv(s)
    def time(self): return 1.7e9 + self.t
    def strftime(self, *a): return "000000"


class Stop:
    def __init__(self, ck): self.c, self.f = ck, False
    def is_set(self): return self.f
    def set(self): self.f = True
    def clear(self): self.f = False
    def wait(self, s=0):
        if not self.f: self.c.adv(s)
        return self.f


RODS = ["Flimsy Rod", "Carbon Rod", "North-Star Rod"]
VK = {0xBD: "-", 0x20: " ", 0xDE: "'", 0xBE: ".", 0xBC: ",", **{c: chr(c).lower() for c in range(65, 91)},
      **{c: chr(c) for c in range(48, 58)}}


def draw_hotbar(img, ox, oy, cw, ch, held, slot=None):
    """Same geometry as the real captures: 1 px outline, 9 slots, bottom edge 3 px above the
    bottom of the window (68 px slots, pitch 69 at 2560x1369)."""
    s = slot or max(24, round(ch * 68 / 1369)); p = s + 1
    y0, left = ch - 2 - s, round(cw / 2 - (8 * p + s) / 2)
    def box(x0, y0, x1, y1, v, fill=None):
        for a, b, c, d in ([(x0, y0, x1, y1)] if fill else
                           [(x0, y0, x1, y0 + 1), (x0, y1 - 1, x1, y1), (x0, y0, x0 + 1, y1), (x1 - 1, y0, x1, y1)]):
            r = img[max(0, b - oy):max(0, d - oy), max(0, a - ox):max(0, c - ox)]
            r[...] = (r * 0.25).astype(np.uint8) if fill else v
    for i in range(9):
        x = left + i * p
        box(x, y0, x + s, y0 + s, 0, fill=True)
        box(x, y0, x + s, y0 + s, 255 if i + 1 == held else 38)


class Game:
    def __init__(self, size=(2560, 1369), bg=70, opens=0.3, bag_open=False, swallow=False, closes=True,
                 held=1, owned=(), current="Flimsy Rod", noise=0):
        self.ck = Clock(); self.w, self.h = size; self.bg, self.opens = bg, opens
        self.open, self.pend, self.swallow, self.closes = bag_open, None, swallow, closes
        self.focus, self.text, self.held, self.cur = False, "", 2 if bag_open else held, current
        self.owned = list(owned) + RODS
        self.leaked, self.keys, self.clicks, self.log, self.noise = [], [], [], [], noise
        self.rng = np.random.default_rng(1); self.ck.hooks.append(self.step)
        self.stop_at = None; self.after_stop = []
        c = AppConfig(auto_equip=True, detector_mode="auto"); self.cfg = c
        self.eng = E.FischEngine(c); self.eng._stop = Stop(self.ck); self.eng._grab = self.grab
        self.rect = (0, 0, self.w, self.h)
    def step(self, t):
        if self.pend and t >= self.pend[0]:
            self.open = self.pend[1]; self.pend = None
            self.held = 2 if self.open else None       # as in the real game
        if self.stop_at and t >= self.stop_at: self.eng._stop.set()
    def shown(self): return [r for r in self.owned if self.text in r.lower()]
    def note(self, e):
        self.log.append(e)
        if self.eng._stop.is_set(): self.after_stop.append(e)
    def key(self, vk, hold_sec=0.025):
        self.note(("key", vk)); self.ck.adv(hold_sec); self.keys.append(vk)
        if self.open and self.focus:
            if vk == 0x0D: self.focus = False
            elif vk == 0x08: self.text = self.text[:-1]
            elif vk in VK and not self.swallow: self.text += VK[vk]
            return
        if vk == 0x32:
            if self.open:
                if self.closes: self.pend = (self.ck.t + 0.2, False)
            elif self.opens is not None: self.pend = (self.ck.t + self.opens, True)
        elif vk == 0x31: self.held = None if self.held == 1 else 1
        elif 0x33 <= vk <= 0x39: self.held = None if self.held == vk - 48 else vk - 48
        elif vk in VK: self.leaked.append(VK[vk])
    def click(self, x, y, hold_sec=0.025):
        fx, fy = x / self.w, y / self.h
        self.note(("click", round(fx, 3), round(fy, 3))); self.clicks.append((fx, fy)); self.ck.adv(.04)
        if not self.open: self.leaked.append("CLICK"); return
        self.focus = abs(fx - .618) < .06 and abs(fy - .245) < .02
        if abs(fx - .3145) < .03 and abs(fy - .6525) < .03 and self.shown(): self.cur = self.shown()[0]
    def grab(self, sct, x, y, w, h):
        im = np.full((h, w, 3), self.bg, np.uint8)
        if self.noise: im = (im + self.rng.integers(0, self.noise, 1, dtype=np.uint8)).astype(np.uint8)
        def rect(fx0, fy0, fx1, fy1, v):
            im[max(0, int(fy0 * self.h) - y):max(0, int(fy1 * self.h) - y),
               max(0, int(fx0 * self.w) - x):max(0, int(fx1 * self.w) - x)] = v
        if self.open:
            im //= 2                                   # the game is dimmed behind the bag
            rect(.2, .2, .8, .7, 25)
            for i, _ in enumerate(self.shown()[:6]):
                rect(.25 + .1 * i, .35, .33 + .1 * i, .68, 120)
            for i in range(len(self.text)): rect(.571 + .005 * i, .238, .574 + .005 * i, .252, 230)
        if y > self.h * .8: draw_hotbar(im, x, y, self.w, self.h, self.held)
        return im
    def patches(self):
        return Patch(E, time=self.ck, key_tap=self.key, move_and_click=self.click,
                     ensure_roblox_cast_ready=lambda r: self.note(("ready",)),
                     mouse_down=lambda: self.note(("down",)), mouse_up=lambda: self.note(("up",)))
    def equip(self, name, full=False):
        self.cfg.equip_rod = name
        with self.patches():
            return self.eng._ensure_rod(None, self.rect, True) if full else self.eng._equip_from_bag(self.rect, None or object())


# ------------------------------------------------------------------ 1. auto-equip
@test
def bag_normal_path_every_preset():
    bad = []
    labels = list(R.ROD_PRESETS) + ["Pinion's Aria", "Lullaby"]
    for lab, name in [(k, v[1]) for k, v in R.ROD_PRESETS.items()] + [("Pinion's Aria", "pinion"), ("Lullaby", "lullaby")]:
        g = Game(owned=sorted(labels, key=lambda s: (s != "Poseidon's Lance", s)))
        ok = g.equip(name, full=True)
        if not (ok and g.cur == lab and not g.open and g.held == 1 and not g.leaked):
            bad.append((lab, name, g.cur, g.open, g.held, g.leaked))
    assert not bad, bad

@test
def rod_of_the_presets_ignore_lookalikes():
    for lab in ("Rod of the Depths", "Rod of the Eternal King", "Rod of the Forgotten Fang"):
        tail = lab.replace("Rod of the ", "")
        g = Game(owned=[f"{tail} Lookalike Rod", lab])
        assert g.equip(R.ROD_PRESETS[lab][1], full=True) and g.cur == lab, (lab, g.cur)

@test
def bag_never_opens():
    g = Game(opens=None); r = g.equip("zeus")
    assert not r and g.cur == "Flimsy Rod" and not g.leaked and g.keys == [0x32], (r, g.log)

@test
def bag_already_open_still_gets_the_right_rod():
    for hide in (False, True):                         # also when the hotbar outline can't be read
        g = Game(bag_open=True, owned=["Zeus Rod"]); g.text = ""
        if hide:
            old = g.grab
            g.eng._grab = lambda s, x, y, w, h: np.zeros((h, w, 3), np.uint8) if y > g.h * .85 else old(s, x, y, w, h)
        assert g.equip("zeus") and g.cur == "Zeus Rod" and not g.open and not g.leaked, (hide, g.cur, g.open, g.leaked)

@test
def bag_slow_to_open_2s():
    g = Game(opens=2.0, owned=["Zeus Rod"]); assert g.equip("zeus") and g.cur == "Zeus Rod" and not g.open

@test
def bag_typing_swallowed_equips_nothing():
    for size in ((2560, 1369), (1280, 720), (800, 600)):
        g = Game(size=size, swallow=True, owned=["Zeus Rod"]); r = g.equip("zeus")
        assert not r and g.cur == "Flimsy Rod" and not g.open, (size, r, g.cur, g.open)

@test
def bag_wont_close_gives_up():
    g = Game(closes=False, owned=["Zeus Rod"]); assert g.equip("zeus")
    eq(g.keys.count(0x32), 4, "bounded number of 2 presses")

@test
def bag_name_with_digit_2_doesnt_toggle():
    g = Game(owned=["Rod 2-B's 22"]); assert g.equip("rod 2-b's 22") and g.cur == "Rod 2-B's 22" and not g.open

@test
def type_text_keeps_searchable_characters():
    for raw, want in [("heaven\u2019s", "heaven's"), ("Pok\u00e9 r\u00f6d", "poke rod"), ("no\u2013life", "no-life"),
                      ("mr. rod", "mr. rod"), ("No-Life 2", "no-life 2"), ("poseidon's lance", "poseidon's lance")]:
        g = Game(bag_open=True); g.focus = True
        with g.patches(): g.eng._type_text(raw)
        eq(g.text, want, raw)

@test
def bag_stop_anywhere_no_more_input():
    bad = []
    for k in range(1, 95):
        g = Game(owned=["Poseidon's Lance"]); g.stop_at = 100 + k * .1
        g.equip("poseidon's lance", full=True)
        inputs = [e for e in g.after_stop if e[0] != "ready"]
        if inputs[-2:] == [("key", 13), ("key", 50)]: inputs = inputs[:-2]        # it closes the bag behind itself
        if len(inputs) > 1 or g.cur not in ("Flimsy Rod", "Poseidon's Lance"): bad.append((k / 10, len(inputs), inputs[:3], g.cur))
    assert not bad, f"{len(bad)} stop times kept sending input, e.g. {max(bad, key=lambda b: b[1])}"

@test
def blank_equip_name_never_equips_another_rod():
    """Zeus preset / legacy detector with an empty Equip box must not fall back to the Auto rod."""
    for mode in ("rod:zeus", "normal_white", "lullaby"):
        g = Game(owned=["No-Life Rod"]); g.cfg.detector_mode = mode; g.equip("")
        eq((g.cur, g.clicks), ("Flimsy Rod", []), mode)
    g = Game(owned=["No-Life Rod"]); g.equip(""); eq(g.cur, "No-Life Rod", "auto still uses equip_name_auto")

# ------------------------------------------------------------------ 2. hotbar
SIZES = [(1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (2560, 1369), (1920, 1009), (800, 600),
         (2560, 1080), (3440, 1440), (3840, 1080), (5120, 1440), (3840, 2160)]

def slot_seen(size, held, bg):
    w, h = size; x, y, bw, bh = H.band_region(w, h)
    im = np.full((bh, bw, 3), 0, np.uint8); im[:] = bg
    draw_hotbar(im, x, y, w, h, held)
    return H.equipped_slot(im, w, x)

@test
def hotbar_every_slot_every_size():
    bad = [(s, k, r) for s in SIZES for k in range(1, 10) for r in [slot_seen(s, k, 60)] if r != k]
    assert not bad, f"{len(bad)}/{len(SIZES) * 9} wrong; sizes {sorted({b[0] for b in bad})}"

@test
def hotbar_nothing_held():
    for s in SIZES:
        for bg in (0, 60, 180, 255): eq(slot_seen(s, None, bg), None, (s, bg))

@test
def ensure_rod_never_puts_a_held_rod_away():
    bad = []
    for s in SIZES:
        for bg in (0, 70, 180, 255):
            g = Game(size=s, bg=bg, held=1)
            with g.patches(): g.eng._ensure_rod(None, g.rect, False)
            if g.held != 1: bad.append((s, bg))
    assert not bad, f"rod put away in {len(bad)}/{len(SIZES) * 4}: {bad[:6]}"

@test
def ensure_rod_takes_rod_out():
    for s in SIZES:
        for bg in (0, 70, 180, 255):
            for held in (None, 3, 9):
                g = Game(size=s, bg=bg, held=held)
                with g.patches(): g.eng._ensure_rod(None, g.rect, False)
                eq(g.held, 1, (s, bg, held))

@test
def timed_item_uses_item_then_rod():
    for key in "3456789":
        g = Game(); g.cfg.timed_item_key = key
        with g.patches(): g.eng._use_timed_item(None, g.rect)
        eq(g.held, 1, key); eq([e[0] for e in g.log].count("down"), [e[0] for e in g.log].count("up"), key)
    for key in ("0", "1", "2", "x", "", None):
        g = Game(); g.cfg.timed_item_key = key
        with g.patches(): g.eng._use_timed_item(None, g.rect)
        if key: eq(g.log, [], key)

# ------------------------------------------------------------------ 3. cast meter (real time)
class Meter:
    def __init__(self, size=(1920, 1080), x=.6, speed=1.2, fps=60, shape="up", bg=70, delay=.1, scale=1.0, drift=0, text=False):
        self.w, self.h = size; self.x, self.speed, self.fps, self.shape, self.bg, self.delay = x, speed, fps, shape, bg, delay
        self.drift, self.text = drift, text; self.t0 = time.perf_counter(); self.mh = int(size[1] * .22 * scale); self.mw = max(9, int(size[1] * .014 * scale))
    def fill(self, t):
        e = max(0, t - self.t0 - self.delay) * self.speed
        if self.shape == "never": return 0.0
        if self.shape == "bounce": e %= 2; return e if e <= 1 else 2 - e
        if self.shape == "wrap": return e % 1.0
        return min(1, e)
    def grab(self, sct, x, y, w, h):
        im = np.full((h, w, 3), self.bg, np.uint8)
        if self.shape != "none":
            mv = int(self.drift * (time.perf_counter() - self.t0))           # the camera is still moving
            X, Y = int(self.w * self.x) - x + mv, int(self.h * .3) - y + mv
            f = self.fill(time.perf_counter())
            def r(x0, y0, x1, y1, v): im[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = v
            r(X - 2, Y - 2, X + self.mw + 2, Y + self.mh + 2, 8); r(X, Y, X + self.mw, Y + self.mh, 62)
            r(X, Y + int(round(self.mh * (1 - f))), X + self.mw, Y + self.mh, 235)
            n = max(3, int(self.mh * .062))                     # the real tube ends in a see-through light tip
            for i in range(n):
                v = min(255, self.bg + int(80 * (1 - i / (n * .7)))) if i < n * .7 else int(self.bg * .6)
                r(X - 2, Y - 2 + i, X + self.mw + 2, Y - 1 + i, max(v, 45))
            r(X - 6, Y - 4, X + self.mw + 6, Y - 2, self.bg)
            if self.text:                                       # a fish name lies over the top part
                for k in range(3): r(X - 20 + 14 * k, Y + int(self.mh * .09), X - 12 + 14 * k, Y + int(self.mh * .15), 255)
        time.sleep(1 / self.fps); return im

def cast(**kw):
    m = Meter(**kw); e = E.FischEngine(AppConfig(perfect_cast=True)); e._grab = m.grab
    m.t0 = time.perf_counter(); r = e._perfect_cast_hold(None, (0, 0, m.w, m.h)); t = time.perf_counter()
    return r, m.fill(t), t - m.t0

@test
def perfect_cast_accuracy():
    out, bad = [], []
    for kw in [dict(speed=s, fps=f) for s in (.7, 1.2, 1.8) for f in (120, 60, 30)] + \
              [dict(x=.36), dict(x=.7), dict(size=(1280, 720)), dict(size=(2560, 1440)), dict(bg=12), dict(bg=200),
               dict(shape="bounce"), dict(shape="wrap"), dict(size=(1280, 720), scale=.6),
               dict(drift=40), dict(drift=-40), dict(text=True), dict(text=True, drift=30, size=(2560, 1440))]:
        r, true, el = cast(**kw); out.append((kw, r, round(true, 3), round(el, 2)))
        if r is None or not .86 <= true <= 1.0: bad.append(out[-1])
    print("     true fill at release:", " ".join(f"{o[2]:.2f}" for o in out))
    assert not bad, bad

@test
def perfect_cast_gives_up():
    r, _, el = cast(shape="none"); assert r is None and el < 1.8, (r, el)
    r, _, el = cast(shape="never"); assert el < 1.8 and (r or 0) < .05, (r, el)

@test
def mouse_always_released():
    """Whole engine thread, stopped at odd moments or with the capture failing."""
    for mode in ("stop", "grab_fails", "rect_lost"):
        for wait in (.03, .1, .5):
            ev = []; m = Meter(speed=.5)
            def grab(*a):
                if mode == "grab_fails": raise RuntimeError("capture failed")
                return m.grab(*a)
            calls = [0]
            def rect():
                calls[0] += 1; return None if mode == "rect_lost" and calls[0] > 1 else (0, 0, 1920, 1080)
            with Patch(E, find_roblox_client_rect=rect, ensure_roblox_cast_ready=lambda r: None, key_tap=lambda *a, **k: None,
                       mouse_down=lambda: ev.append(1), mouse_up=lambda: ev.append(0)):
                e = E.FischEngine(AppConfig(perfect_cast=True, auto_equip=False, detector_mode="auto")); e._grab = grab
                e.start(); time.sleep(wait); th = e._thread; e.stop(); th.join(3)
                assert not th.is_alive() and (not ev or ev[-1] == 0) and not e._mouse_is_down, (mode, wait, ev)

# ------------------------------------------------------------------ 4. appraise
class Sct:
    val = 50; boom = False
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def grab(self, d):
        if Sct.boom: raise RuntimeError("off-screen grab failed")
        return np.full((d["height"], d["width"], 4), Sct.val, np.uint8)

def appr(count=2, watch=None, confirm=None, rect=lambda: (0, 0, 1000, 800), log=None, fg=lambda: True, during=None, pt=(.5, .5)):
    Sct.val, Sct.boom = 50, False; clicks, dones, logs = [], [], []
    a = A.AutoAppraiser(pt, confirm, watch, count, .8, log or logs.append, dones.append); a.delay = .02
    kw = dict(mss=type("M", (), {"mss": Sct}), move_and_click=lambda *p, **k: clicks.append(p),
              find_roblox_client_rect=rect, ensure_roblox_cast_ready=lambda r: None)
    if hasattr(A, "is_roblox_foreground"): kw["is_roblox_foreground"] = fg
    old = threading.excepthook; threading.excepthook = lambda a: None
    try:
        with Patch(A, **kw):
            a.start(); th = a._th
            if during: during(a)
            th.join(6); alive = th.is_alive(); a.stop(); th.join(3)
    finally: threading.excepthook = old
    return a, clicks, dones, alive

@test
def appraise_counts_confirm_stop_watch():
    a, c, d, _ = appr(2, confirm=(.6, .7)); eq((a.done, len(c), d), (2, 4, ["done"])); eq(c[1], (600, 560))
    a, c, d, _ = appr(50, during=lambda a: (time.sleep(.4), a.stop())); eq(d, ["stopped"]); assert len(c) <= 2
    def ch(a): time.sleep(.45); Sct.val = 120
    a, c, d, _ = appr(50, watch=(.2, .2), during=ch); assert "changed" in d[0] and a.done <= 2, (d, a.done)
    a, c, d, _ = appr(rect=lambda: None); eq((c, d), ([], ["Roblox not found"]))

@test
def appraise_window_moved_and_closed():
    n = [0]
    def rect(): n[0] += 1; return (0, 0, 1000, 800) if n[0] < 3 else (-500, 100, 500, 400) if n[0] < 4 else None
    a, c, d, _ = appr(50, rect=rect); eq(c, [(500, 400), (-250, 300)]); eq(d, ["Roblox closed"])

@test
def appraise_errors_still_finish():
    """If capture fails, the Start button must still come back (on_done called)."""
    a, c, d, alive = appr(5, watch=(.2, .2), during=lambda a: setattr(Sct, "boom", True))
    assert not alive and len(d) == 1, f"thread died silently, on_done calls: {d}"
    def bad(m): raise RuntimeError("log failed")
    a, c, d, alive = appr(1, log=bad); assert len(d) == 1, "log() error swallowed on_done"

@test
def appraise_doesnt_click_other_windows():
    fg = [True]
    a, c, d, _ = appr(50, fg=lambda: fg[0], during=lambda a: (time.sleep(.6), fg.__setitem__(0, False), time.sleep(.5),
                      c0.append(1), time.sleep(1.2), a.stop())) if (c0 := []) is not None else None
    assert hasattr(A, "is_roblox_foreground") and len(c) <= 3, f"{len(c)} clicks; keeps clicking while another window is in front"

# ---- appraise until a wanted mutation shows up
def fish_label(tag=None, name="Red Snapper", kg="2.2Kg", col=(150, 90, 230), H=1080, banner=None, junk=False):
    """The label over the character with the bag open, laid out like on the live game (blurred background)."""
    from PIL import Image, ImageDraw, ImageFont
    W = H * 16 // 9; im = Image.new("RGB", (W, H), (90, 84, 80)); d = ImageDraw.Draw(im)
    def put(t, y, size, c, bold=True):
        f = ImageFont.truetype("C:/Windows/Fonts/" + ("segoeuib.ttf" if bold else "segoeuii.ttf"), int(size * H))
        d.text((W / 2, y * H), t, font=f, fill=c, anchor="mm", stroke_width=max(1, H // 540), stroke_fill=(15, 15, 15))
    n = .592 if tag or junk else .561
    if banner: put(banner, .575, .030, (240, 240, 240))
    else:
        put("someone (@player12345)", .528, .017, (170, 170, 170), False)
        if tag: put(tag, .553, .024, col)
        if junk: put("\u2591\u2592\u2591\u2592", .553, .024, (99, 90, 86))
        put(name, n, .035, (120, 230, 140)); put(kg, n + .038, .018, (250, 250, 250))
    return np.asarray(im)[:, :, ::-1]

class LabelSct:
    img = None
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def grab(self, d):
        a = LabelSct.img[d["top"]:d["top"] + d["height"], d["left"]:d["left"] + d["width"]]
        return np.dstack([a, np.full(a.shape[:2], 255, np.uint8)])

def appr_want(shots, wanted, count=20, watch=None, **kw):
    """shots[k] = the label after k appraisals (the last one stays)."""
    from autofisch import screentext
    if screentext.available(): print("   (no text reader here: skipped)"); return None
    clicks, dones = [], []; H, W = shots[0].shape[:2]
    def click(*p, **k): clicks.append(p); LabelSct.img = shots[min(len(clicks), len(shots) - 1)]
    LabelSct.img = shots[0]
    a = A.AutoAppraiser((.40, .68), None, watch, count, .8, lambda m: None, dones.append, wanted=wanted); a.delay = a.PAUSE = .01
    p = dict(mss=type("M", (), {"mss": LabelSct}), move_and_click=click, find_roblox_client_rect=lambda: (0, 0, W, H),
             ensure_roblox_cast_ready=lambda r: None, is_roblox_foreground=lambda: True); p.update(kw)
    with Patch(A, **p):
        a.start(); a._th.join(60); assert not a.running
    return a, len(clicks), dones[0]

@test
def appraise_wanted_stops_on_it():
    L = fish_label
    for H in (720, 1080, 1440):
        r = appr_want([L(H=H), L("Albino", kg="3.1Kg", H=H), L(kg="1.9Kg", H=H), L("Abyssal", kg="2.7Kg", col=(60, 80, 220), H=H), L(kg="9Kg", H=H)], ["Mythical", "Abyssal"])
        if r is None: return
        a, n, why = r; eq((n, a.done, why), (3, 3, "got Abyssal!"), H); assert "Abyssal" in a.last_seen, a.last_seen
    eq(appr_want([L("Shrouded")], ["Shrouded"])[1:], (0, "it already has Shrouded!"), "costs nothing")
    eq(appr_want([L(name="Frozen Pike"), L(name="Frozen Pike", kg="3Kg"), L("Frozen", name="Frozen Pike", kg="4Kg")], ["Frozen"])[1:], (2, "got Frozen!"), "fish named like a mutation")
    eq(appr_want([L(), L(kg="3Kg"), L("Shiny Hexed", kg="4Kg")], ["Shiny"], watch=(.5, .57))[1:], (2, "got Shiny!"))
    eq(appr_want([L(), L(kg="3Kg"), L(kg="4Kg")], ["Shiny"], count=2)[1:], (2, "done"))

@test
def appraise_wanted_never_clicks_blind():
    L = fish_label; blank = np.full((1080, 1920, 3), 80, np.uint8)
    if appr_want([blank], ["Midas"], count=1) is None: return
    a, n, why = appr_want([blank], ["Midas"]); eq(n, 0); assert "can't see" in why, why
    a, n, why = appr_want([L(), blank], ["Midas"]); eq(n, 1); assert "can't see" in why, why
    a, n, why = appr_want([L(), L(banner="The morning has arrived!")], ["Midas"]); eq(n, 1, why)
    a, n, why = appr_want([L(), L(junk=True, kg="3Kg")], ["Midas"]); eq(n, 1, why); assert "can't read" in why, why
    a, n, why = appr_want([L()], ["Midas"]); eq(n, 15, why); assert "nothing changes" in why, why
    from autofisch import screentext
    with Patch(screentext, available=lambda: "no language"):
        n = []; d = []
        with Patch(A, find_roblox_client_rect=lambda: (0, 0, 9, 9), move_and_click=lambda *p: n.append(p)):
            b = A.AutoAppraiser((.4, .6), None, None, 5, 1, lambda m: None, d.append, wanted=["Midas"]); b.start(); b._th.join(5)
        assert not n and "can't read text" in d[0], (n, d)

def bag_shot(tags=(), name="Red Snapper", kg="2.3Kg", H=1009, held=True, dark=None, rod=False, at=None, twin=None, cash=None):
    """A bag that covers the label over the character, and the hotbar: the slot in the hand has a white border."""
    from PIL import Image, ImageDraw, ImageFont
    W = H * 16 // 9; im = Image.new("RGB", (W, H), (150, 152, 150)); d = ImageDraw.Draw(im); t = int(.0665 * H); f = lambda k: ImageFont.truetype("C:/Windows/Fonts/seguisb.ttf", int(k * t))
    d.rectangle((W // 2 - 5 * t, int(.6 * H), W // 2 + 5 * t, int(.9 * H)), fill=(32, 35, 35))
    cols = [(250, 235, 170), (120, 160, 250), (150, 240, 150)][:len(tags)]
    if dark is not None: cols[dark] = (44, 32, 60)
    def tile(x, y, words, kg, cols=()):   # name in white, tags in colour
        d.rectangle((x, y, x + t - 1, y + t - 1), fill=(42, 30, 58)); n = len(words)
        for i, w in enumerate(words):
            d.text((x + t / 2, y + (.535 + (i - (n - 1) / 2) * .195) * t), w, font=f(.18), fill=cols[i] if i < len(cols) else (253, 253, 253), anchor="mm")
        if kg: d.text((x + .97 * t, y + .87 * t), kg, font=f(.17), fill=(179, 179, 179), anchor="rm", stroke_width=1, stroke_fill=(15, 15, 15))
    x = W // 2 - 4 * t; y = int(.64 * H); tile(x, y, ["Mourned", name.split()[0]], "4.4Kg", [(120, 160, 250)])      # another one in the bag
    y = int(.93 * H); hx = x + int(5 * 1.03 * t) if at is None else round(W / 2 + (at - 5) * 1.016 * t - t / 2); x = x if at is None else round(W / 2 - 4 * 1.016 * t - t / 2); tile(x, y, ["Abyssal", "Specter", "Rod"], None)
    tile(hx, y, list(tags) + name.split(), kg, cols)
    if twin: tile(round(W / 2 + (twin - 5) * 1.016 * t - t / 2), y, ["Midas"] + name.split(), "8Kg", [(250, 235, 170)])
    if cash: d.text((.99 * W, .985 * H), f"{cash:,} C$", font=ImageFont.truetype("C:/Windows/Fonts/seguisbi.ttf", int(.028 * H)), fill=(255, 250, 200), anchor="rm")
    if held: q = x if rod else hx; d.rectangle((q, y, q + t - 1, y + t - 1), outline=(255, 255, 255), width=1 + (H < 1300))
    return np.asarray(im)[:, :, ::-1]

@test
def appraise_reads_the_slot_in_the_hand():
    B = bag_shot
    for H in (900, 1009, 1369):
        r = appr_want([B(["Shiny", "Sparkling"], "Moonstone", H=H), B(["Albino"], "Moonstone", "3.1Kg", H=H), B([], "Moonstone", "1.9Kg", H=H), B(["Big", "Mourned"], "Moonstone", "2.7Kg", H=H), B([], "Moonstone", H=H)], ["Mourned"])
        if r is None: return
        eq((r[1], r[2]), (3, "got Mourned!"), H)
    eq(appr_want([B(["Mourned"])], ["Mourned"])[1:], (0, "it already has Mourned!"))
    eq(appr_want([B(), B(["Hexed"], kg="3.4Kg"), B(kg="4.6Kg")], ["Mourned"], count=2)[1:], (2, "done"), "the Mourned one in the bag isn't in the hand")

@test
def appraise_slot_never_clicks_blind():
    B = bag_shot
    for img in (B(held=False), B(rod=True)):
        r = appr_want([img], ["Mourned"])
        if r is None: return
        assert r[1] == 0 and "can't see your fish" in r[2], r
    for tags, dark in ((["Mourned"], 0), (["Shiny", "Mourned"], 1), (["Mourned", "Alpha"], 0)):
        a, n, why = appr_want([B(kg="1.7Kg"), B(tags, dark=dark), B(kg="9.4Kg")], ["Mourned"]); assert n == 1 and why != "done", (tags, dark, n, why)
    a, n, why = appr_want([B()], ["Mourned"]); eq(n, 15, why); assert "nothing changes" in why, why

@test
def appraise_fish_put_away_by_the_roll():
    B = lambda *a, at=4, **k: bag_shot(*a, at=at, **k)
    def run(shots, back=True, **kw):
        keys = []; n = [0]
        def tap(vk, *a, **k):
            keys.append(vk - 0x30)
            if back: LabelSct.img = shots[n[0]][1]
        def click(*p, **k): n[0] = min(n[0] + 1, len(shots) - 1); LabelSct.img = shots[n[0]][0]
        r = appr_want([s[0] for s in shots], ["Mourned"], move_and_click=click, key_tap=tap, **kw)
        return r and (r[0].done, r[2], keys)
    for at in (1, 4, 9):
        two = lambda t, kg, to=at: (B(t, kg=kg, at=to, held=False), B(t, kg=kg, at=to))
        if at == 1: two = lambda t, kg, to=2: (B(t, kg=kg, at=2, held=False), B(t, kg=kg, at=2))
        k = max(at, 2); r = run([(B(kg="1.7Kg", at=k),) * 2, two(["Hexed"], "3.1Kg"), two([], "4.4Kg"), two(["Mourned"], "5.2Kg")])
        if r is None: return
        eq(r, (3, "got Mourned!", [k, k]), "taken out again, never over a wanted one")
    eq(run([(B(kg="1.7Kg"),) * 2, (B(["Hexed"], kg="3Kg", at=6, held=False), B(["Hexed"], kg="3Kg", at=6)), (B(["Mourned"], kg="5Kg", at=6),) * 2]), (2, "got Mourned!", [6]), "it moved to another slot")
    r = run([(B(kg="1.7Kg", twin=6),) * 2, (B(kg="1.7Kg", twin=6, held=False).copy(),) * 2]); eq(r[0], 1, r)
    a = B(kg="1.7Kg", twin=6); gone = B(name="Zzz", kg=None, held=False, twin=None); both = gone.copy(); both[:, int(a.shape[1] * .52):] = a[:, int(a.shape[1] * .52):]
    r = run([(a,) * 2, (both,) * 2]); assert r[0] == 1 and "can't see" in r[1] and not r[2], ("another fish with that name is left alone", r)
    r = run([(B(kg="1.7Kg"),) * 2, (B(["Hexed"], kg="3Kg", held=False),) * 2], back=False); assert r[0] == 1 and "put your fish away" in r[1] and r[2] == [4], r

@test
def appraise_name_under_the_weight():
    """Three tags push the name onto the weight: a tester's run froze there."""
    B = bag_shot; T3 = lambda t, kg, H=1009, n="Moonstone", **k: B(["Shiny", "Sparkling", t], n, kg, H=H, **k)
    for H in (900, 1009, 1369):
        S = lambda kg: B(["Shiny", "Sparkling"], "Moonstone", kg, H=H)
        r = appr_want([S("1.1Kg"), T3("Albino", "2.1Kg", H), T3("Hexed", "2.4Kg", H), T3("Albino", "1.8Kg", H), T3("Mourned", "2.6Kg", H), S("9Kg")], ["Mourned"])
        if r is None: return
        eq(r[1:], (4, "got Mourned!"), H)
        eq(appr_want([T3("Albino", "2.1Kg", H), S("1.4Kg"), T3("Mourned", "3.1Kg", H), S("9Kg")], ["Mourned"])[1:], (2, "got Mourned!"), ("covered from the start", H))
        eq(appr_want([T3("Mourned", "2.1Kg", H)], ["Mourned"])[1:], (0, "it already has Mourned!"), H)
    r = appr_want([B(["Shiny"], "Moonstone"), T3("Mourned", "2.6Kg", dark=2), B([], "Moonstone", "9Kg")], ["Mourned"]); assert r[1] == 1 and r[2] != "done", ("a tag too dark to read is never rolled over", r)
    im = B(["Starforged", "Spirit"], "Halibut Harpoon", None); l = A.read_square(im, A.held_slot(im), None, ""); eq(l.name, "", "a rod with four lines is no fish")
    im = T3("Mourned", "2.1Kg"); l = A.read_square(im, A.held_slot(im), None, "cod"); eq(l.name, "", "another name is too short for that row")

@test
def appraise_tags_in_the_dark():
    """Darkened, Scorched, Abyssal, Alpha ... are nearly as dark as the square, and the name is under the weight."""
    from autofisch import screentext; from autofisch.mutations import find
    import faketile
    if screentext.available() or not faketile.FONTS: print("   (no text reader or no Roblox here: skipped)"); return
    SS = ["Shiny", "Sparkling"]
    for tags, size in ((SS + ["Darkened"], 67), (SS + ["Alpha", "Scorched"], 67), (SS + ["Alpha", "Abyssal"], 67), (SS + ["Alpha", "Albino"], 67),
                       (SS + ["Mourned"], 60), (SS + ["Big", "Mourned"], 72), (SS + ["Alpha", "Mourned"], 91), (["Darkened"], 67), (SS + ["Entrenched"], 67)):
        im, square, _ = faketile.tile(tags, "Moonstone", "2.1Kg", size)
        l = A.read_square(im, square, None, "moonstone", [tags[-1]]); assert any(find(x, [tags[-1]]) for x in l.tags), ("the wanted one is seen", tags, size, l)
        other = "Mourned" if tags[-1] != "Mourned" else "Petrified"
        l = A.read_square(im, square, None, "moonstone", [other]); assert l.name and not l.hidden and not find(" ".join(l.tags), [other]), ("rolls on", tags, size, l)
    im, square, _ = faketile.tile(SS + ["Alpha"], "Moonstone", "2.1Kg", 68); l = A.read_square(im, square, None, "moonstone", ["Mourned"])
    assert l.name and not l.hidden, ("no mutation", l)

@test
def appraise_looks_the_same_but_isnt_stuck():
    """A Driftwood weighs 0.6Kg every time and some things weigh nothing: a roll that changes nothing isn't a wrong button."""
    B = lambda k, tags=(), kg="0.6Kg", name="Driftwood", col=None: bag_shot(tags, name, kg, cash=46454919 - 450 * k)
    for kg in ("0.6Kg", None):
        r = appr_want([B(k, kg=kg) for k in range(8)] + [B(8, ["Midas"], kg), B(9, kg=kg)], ["Midas"])
        if r is None: return
        eq((r[1], r[2]), (8, "got Midas!"), kg)
        r = appr_want([B(0, kg=kg), B(1, ["Hexed"], kg), B(2, kg=kg), B(3, ["Midas"], kg), B(4, kg=kg)], ["Midas"]); eq((r[1], r[2]), (3, "got Midas!"), kg)
        r = appr_want([B(0, kg=kg)], ["Midas"]); eq(r[1], 5, r[2]); assert "nothing changes" in r[2], r          # nothing paid: wrong button
    r = appr_want([bag_shot((), "Specter Rod", None)], ["Midas"]); assert r[1] == 0 and "can't see your fish" in r[2], r
    eq([A.kilo(t) for t in ("0.6Kg", "0.6K9.", "0.61<9.", "2.3K$'.", "1,204.5 Kg", "x3", "67", "Luck")], ["0.6", "0.6", "0.6", "2.3", "1,204.5", "", "", ""])

@test
def appraise_dark_tags_over_the_head():
    """Darkened and Spirit over the character, where there is no square: seen when picked, rolled over when not."""
    from autofisch.mutations import COLOURS
    for H in (720, 1080, 1440):
        for tag in ("Darkened", "Spirit", "Abyssal", "Scorched"):
            L = lambda t=None, kg="0.6Kg": fish_label(t, "Driftwood", kg, COLOURS[tag][0], H)
            r = appr_want([L(), L(kg="0.7Kg"), L(tag, "0.8Kg"), L(kg="0.9Kg")], ["Midas", tag])
            if r is None: return
            eq((r[1], r[2]), (2, f"got {tag}!"), (H, tag))

@test
def appraise_small_squares():
    """A small Roblox window: the weight of a 52 px square is read as "0.61<9."."""
    from autofisch import screentext; from autofisch.mutations import find
    import faketile
    if screentext.available() or not faketile.FONTS: print("   (no text reader or no Roblox here: skipped)"); return
    for size in (52, 56, 60, 67):
        for tags in ([], ["Darkened"], ["Spirit"], ["Shiny", "Darkened"], ["Big", "Spirit"]):
            im, square, _ = faketile.tile(tags, "Driftwood", "0.6Kg", size); want = tags[-1:] or ["Darkened"]
            l = A.read_square(im, square, None, "driftwood", want); assert l.name and not l.hidden, (size, tags, l)
            eq(any(find(t, want) for t in l.tags), bool(tags), (size, tags, l.tags))

@test
def appraise_squares_on_a_real_bag():
    d = Path(os.environ.get("DEX_LABELS", "")) / "slot"
    if not os.environ.get("DEX_LABELS"): print("   (no real pictures given: skipped)"); return
    from PIL import Image; from autofisch.mutations import find
    want = """Giant Naughty|Giant Albino|Giant Mythical|Giant Naughty|Big Naughty|Big Naughty|Big|Big Holly|Big
Big|Glitched Big Nice|Big Nice|Big|Big|Big Northstar|Northstar|Negative|Naughty
Nice|Holly|Squalled|Electric|Translucent|||Nice|
|Naughty|Squalled|Sparkling Naughty|Naughty|Shiny Holly|Glitched Shiny Holly||Mythical"""
    im = np.asarray(Image.open(d / "open.png").convert("RGB"))[:, :, ::-1]
    for y, row in enumerate(want.splitlines()):
        for x, tags in enumerate(row.split("|")):
            l = A.read_square(im, (971 + int(x * 69.1), 1005 + int(y * 69.1), 67)); got = max(l.tags, key=l.tags.count, default="")
            assert l.name == "snook" and l.weight and not l.hidden and bool(got) == bool(tags), (y, x, tags, l)
            for t in tags.split():
                if t in ("Naughty", "Mythical", "Albino", "Negative", "Electric", "Translucent", "Big", "Giant", "Northstar", "Shiny", "Sparkling"):
                    assert t.lower() in got.lower(), (y, x, tags, l)
    for f in ("open.png", "w19.png", "w23.png"):
        l = A.read_slot(np.asarray(Image.open(d / f).convert("RGB"))[:, :, ::-1])
        eq((l.name, set(l.tags), l.weight, l.hidden), ("snook", {"Giant Nice"}, "21.3Kg", False), f)

@test
def appraise_mutation_names():
    from autofisch import mutations as M
    for i, n in enumerate(M.KNOWN):
        eq(M.find(n, [n]), n); hit = M.find(n, [o for o in M.KNOWN if o != n]); assert hit is None, (n, hit)
    for text, want, hit in (("Abyssa1", "Abyssal", 1), ("prismati", "Mythical", 0), ("Mythlcai", "Mythical", 1), ("Si1ver", "Silver", 1),
                            ("Forest Spirit", "Spirit", 0), ("Shiny Spirit", "Spirit", 1), ("Biq", "Big", 0), ("Bigeye", "Big", 0),
                            ("Tiny", "Shiny", 0), ("Bio luminescent", "Bioluminescent", 1), ("Luminescent", "Bioluminescent", 0),
                            ("Ambers", "Amber", 1), ("Super Tanned", "Tanned", 0), ("Goldenly", "Lucky Gold", 0)):
        eq(M.find(text, [want]), want if hit else None, text)
    eq(len(M.MUTATIONS), 33); assert M.maybe("Myt cl", ["Mythical"]) and not M.maybe("Prismatic", ["Mythical"])

@test
def appraise_label_on_real_pictures():
    d = Path(os.environ.get("DEX_LABELS", "")); fs = {"real6/01_picked.png": ("chinook salmon", 1), "real7/01_picked.png": ("walleye", 1),
         "f/1.png": ("snook", 0), "f/1s.png": ("snook", 0), "real/02_picked.png": ("red snap", 0), "real3/01_picked.png": ("trout", 0)}
    if not os.environ.get("DEX_LABELS"): print("   (no real pictures given: skipped)"); return
    from PIL import Image; from autofisch.mutations import find
    for f, (name, tag) in fs.items():
        im = np.asarray(Image.open(d / f).convert("RGB"))[:, :, ::-1]; h, w = im.shape[:2]; x0, y0, x1, y1 = A.label_box(None)
        l = A.read_label(im[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)], h)
        assert name in l.name and not l.hidden and bool(l.tags) == bool(tag), (f, l)
        assert not tag or any(find(t, ["Prismatic"]) for t in l.tags), (f, l)

# ------------------------------------------------------------------ 5. presets + app logic
@test
def presets_valid():
    eq(len({v[0] for v in R.ROD_PRESETS.values()}), len(R.ROD_PRESETS), "unique modes")
    eq(len(FM.PROFILE_LABEL), len(FM.ROD_PROFILES), "unique labels")
    for lab, (mode, name, lure, ctl, note) in R.ROD_PRESETS.items():
        assert R.is_preset(mode) and mode in FM.FISCH_ENGINE_MODES and name.strip() and isinstance(note, str), lab
        assert name in lab.lower(), (lab, name)
        hits = [o for o in FM.ROD_PROFILES if name in o.lower()]
        eq(hits, [lab], "equip search is ambiguous")
        assert R.wait_for_lure(lure) is None or 8 <= R.wait_for_lure(lure) <= 45
        assert ctl is None or .3 <= R.bar_width_for(ctl) <= .7
    eq([R.wait_for_lure(x) for x in (None, 0, 100, 1000, -50)], [None, 45, 26, 10, 45])
    eq([R.bar_width_for(x) for x in (None, 0, 5, -5)], [0.0, .30, .95, .05])
    assert not R.is_preset(None) and not R.is_preset("auto")

class Root:
    def __init__(self): self.q = []
    def after(self, ms, f=None): self.q.append(f)
    def attributes(self, *a): pass

def app(mode="auto"):
    a = FM.App.__new__(FM.App); a.cfg = AppConfig(detector_mode=mode, wait_timeout_sec=20.0)
    a.ui = {"debug": False, "topmost": True}; a.root = Root(); a.sliders = {}; a.starting = 0; a.preview = False
    a.switch_vars = []; a._count_id = a._equip_th = a._equip_eng = a.appraiser = None; a._equip_pending = a._session = False
    a.log = lambda m: None; a.save = lambda: None; a.bot = a.make_bot()
    return a

@test
def set_rod_every_profile():
    a = app(); opened = []; a.open_custom = lambda: opened.append(1)
    for lab, mode in FM.ROD_PROFILES.items():
        a.set_rod(lab); eq(a.cfg.detector_mode, mode); eq(a.cfg.equip_rod, FM.DEFAULT_EQUIP[mode], lab)
        assert isinstance(a.bot, FM.FischEngine if mode in FM.FISCH_ENGINE_MODES else FM.FishingBot)
    eq(opened, [1], "custom rod asks for its colors")
    a.set_rod("Zeus Rod"); a.apply_equip_name("rod:zeus", "my zeus"); a.set_rod("Kraken Rod"); a.set_rod("Zeus Rod")
    eq(a.cfg.equip_rod, "my zeus"); a.apply_equip_name("rod:zeus", ""); eq(a.equip_name_for("rod:zeus"), "")

@test
def set_rod_doesnt_leave_slow_rod_wait_behind():
    a = app(); a.set_rod("Aurora Rod"); eq(a.cfg.wait_timeout_sec, 34.0)
    a.set_rod("Voyager Rod"); eq(a.cfg.wait_timeout_sec, 30.0, "bite wait after Aurora -> Voyager")
    a.set_rod("Aurora Rod"); a.set_rod("Auto / any rod (recommended)"); eq(a.cfg.wait_timeout_sec, 20.0, "after Aurora -> Auto")
    a.cfg.wait_timeout_sec = 33.0; a.set_rod("Pinion's Aria (beta)"); eq(a.cfg.wait_timeout_sec, 33.0, "the player's own wait is kept")

@test
def old_preset_numbers_are_brought_up_to_date():
    a = app(); a.set_rod("Zeus Rod"); new = a.cfg.expected_bar_width, a.cfg.wait_timeout_sec
    a.cfg.expected_bar_width, a.cfg.wait_timeout_sec, a.ui["preset_wait"] = .35, 30.0, [30.0, 20.0]
    a.refresh_preset(); eq((a.cfg.expected_bar_width, a.cfg.wait_timeout_sec), new); eq(a.ui["preset_wait"], [new[1], 20.0])
    a.cfg.wait_timeout_sec = 12.0; a.refresh_preset(); eq(a.cfg.wait_timeout_sec, 12.0, "the player's own wait is kept")

@test
def f7_stops_special_rod_equip():
    a = app("masterline"); a.cfg.auto_equip = True; made = []    # a rod that still runs on FishingBot
    class Eng(E.FischEngine):
        def __init__(s, *x): super().__init__(*x); made.append(s)
        def _equip_from_bag(s, *x): s._stop.wait(1.5); return False
        def _ensure_rod(s, *x, **k): return False
    with Patch(FM, FischEngine=Eng, find_roblox_client_rect=lambda: (0, 0, 1280, 720)):
        a.starting = 1; a.countdown(); time.sleep(.3); a.stop(); time.sleep(.1)
        assert made and made[0]._stop.is_set(), "F7 leaves the equip thread clicking and typing"
        a.starting = 1; a.countdown(); time.sleep(.2); started = []; a.start = lambda: started.append(1); a.toggle()
        assert not started, "F6 during the equip starts a second run instead of stopping"
        time.sleep(.3)

# ------------------------------------------------------------------ 6. config
def cfgfile(text): p = TMP / f"c{time.perf_counter_ns()}.json"; p.write_text(text, encoding="utf-8"); return p

@test
def config_round_trip_missing_unknown_old():
    p = TMP / "rt.json"; c = AppConfig(equip_rod="h\u00e9aven's", kp=9.5, roi=RoiConfig(False, abs_left=-5)); c.save(p)
    eq(AppConfig.load(p), c); eq(AppConfig.load(TMP / "missing.json"), AppConfig()); assert (TMP / "missing.json").exists()
    c = AppConfig.load(cfgfile('{"cast_hold_sec": 0.3, "auto_equip": true, "nope": 1, "roi": {"rel_x1": 0.1, "zz": 2}}'))
    eq((c.cast_hold_sec, c.auto_equip, c.roi.rel_x1, c.unstick_after), (.3, True, .1, 4))
    for t in ("", "{", "[]", "null", "5", '"x"', '{"roi": null}', '{"roi": 5}'): eq(AppConfig.load(cfgfile(t)), AppConfig(), t)

@test
def config_wrong_types_fall_back():
    c = AppConfig.load(cfgfile(json.dumps(dict(target_fps="abc", kp=None, cast_hold_sec="x", equip_rod=5, auto_equip="no",
        detector_mode=["a"], session_minutes={}, wait_timeout_sec=25, max_catches=3.0, roi=dict(rel_x1="x")))))
    d = AppConfig()
    for k in d.__dataclass_fields__: assert isinstance(getattr(c, k), type(getattr(d, k))), (k, getattr(c, k))
    eq((c.target_fps, c.kp, c.wait_timeout_sec, c.max_catches, c.roi.rel_x1), (d.target_fps, d.kp, 25, 3, d.roi.rel_x1))

@test
def config_corrupt_is_backed_up():
    p = cfgfile('{"kp": 9.5, "equip_rod": "zeus", '); AppConfig.load(p)
    assert any("zeus" in q.read_text() for q in TMP.glob(p.name + "*")), "player's settings overwritten with defaults, no copy"

@test
def config_crash_mid_write_keeps_old():
    p = TMP / "atomic.json"; AppConfig(kp=9.5).save(p)
    real = Path.write_text
    def half(self, data, *a, **k): real(self, data[:40], *a, **k); raise OSError("disk full")
    Path.write_text = half
    try: AppConfig(kp=8.0).save(p)
    except OSError: pass
    finally: Path.write_text = real
    eq(AppConfig.load(p).kp, 9.5, "settings after a crash mid-write")

@test
def config_read_only_file_still_starts():
    p = TMP / "ro.json"; AppConfig(kp=9.5, detector_mode="auto").save(p); os.chmod(p, stat.S_IREAD)
    try:
        with Patch(FM, SETTINGS=p): eq(FM.load_engine_config().kp, 9.5)
    finally: os.chmod(p, stat.S_IWRITE)

# ------------------------------------------------------------------ 7. win32
class U32:
    def __init__(self, **kw): self.kw = kw
    def __getattr__(self, n):
        if n in self.kw: return self.kw[n]
        return getattr(REAL, n)
REAL = W.user32

def events(f):
    n = len(SAFETY.events); f(); return SAFETY.events[n:]

@test
def input_events_balanced():
    for vk in [*VK, 0x08, 0x0D, W.VK_OEM_5, *W.NAV_KEY_MAP.values()]:
        ev = events(lambda: W.key_tap(vk, .001)); eq([e[2][2] for e in ev], [8, 10], hex(vk)); eq(ev[0][2][1], ev[1][2][1])
    ev = events(lambda: W.move_and_click(100, 100, .001)); fl = [e[2][0] for e in ev]
    assert fl.count(2) == 1 and fl.count(4) == 1 and fl.index(2) < fl.index(4)
    eq([e[2][3] for e in events(lambda: (W.mouse_wheel(1), W.mouse_wheel(-1)))], [120, 0xFFFFFF88])
    def boom(*a, **k): raise RuntimeError
    with Patch(W, key_tap=boom):
        try: ev = []; n = len(SAFETY.events); W.lower_roblox_graphics(2)
        except RuntimeError: pass
    eq([e[2][2] for e in SAFETY.events[n:]], [8, 10], "Shift released after an error")

@test
def absolute_coordinates_multi_monitor():
    for vx, vy, vw, vh in [(0, 0, 1920, 1080), (-1920, 0, 4480, 1440), (-2560, -1440, 5120, 2880), (0, -1080, 1920, 2160), (0, 0, 7680, 2160)]:
        with Patch(W, user32=U32(GetSystemMetrics=lambda i: {76: vx, 77: vy, 78: vw, 79: vh}[i])):
            for x, y in [(vx, vy), (vx + vw - 1, vy + vh - 1), (vx + vw // 2, vy + vh // 3), (vx + 5, vy + 7)]:
                e = events(lambda: W.move_cursor(x, y))[0][2]
                eq(e[0], 0xC001); px, py = vx + e[1] * vw / 65536, vy + e[2] * vh / 65536
                assert 0 <= e[1] <= 65535 and abs(px - x) <= 1.01 and abs(py - y) <= 1.01, (x, y, px, py)

def poller(seq):
    it = iter(seq); done = threading.Event()
    vk0 = poller.n = getattr(poller, "n", 0x1000) + 1
    def st(vk):
        if vk != vk0: return 0
        try: return next(it)
        except StopIteration: done.set(); return 0
    with Patch(W, user32=U32(GetAsyncKeyState=st)):
        p = W.HotkeyPoller((vk0,)); done.wait(3); return [0x75] * len(p.poll())

D = -32768
@test
def hotkey_edges():
    eq(poller([0, D | 1, D, D, 0, 0]), [0x75], "one press"); eq(poller([0, 1, 0]), [0x75], "tap between polls")
    eq(poller([0, D | 1, 0, D | 1, D, 0]), [0x75] * 2, "two presses"); eq(poller([0, D, D, D]), [0x75], "held")

@test
def hotkey_ignores_press_from_before_launch():
    eq(poller([1, 0, 0]), [], "F6 pressed before the app was opened starts the macro")

@test
def setup_report_cases():
    with Patch(W, find_roblox_hwnd=lambda: None): eq(W.setup_report()[0][0], "bad")
    import mss
    class M(Sct): pass
    Sct.boom = False; Sct.val = 90
    def mon(h, ref): m = ref._obj; m.rcMonitor.left, m.rcMonitor.top, m.rcMonitor.right, m.rcMonitor.bottom = 0, 0, 1920, 1080; return 1
    def rep(rect, icon=0):
        u = U32(IsIconic=lambda h: icon, GetDpiForWindow=lambda h: 144, MonitorFromWindow=lambda h, f: 1, GetMonitorInfoW=mon)
        with Patch(W, user32=u, find_roblox_hwnd=lambda: 1, find_roblox_client_rect=lambda: rect, is_roblox_foreground=lambda: True), Patch(mss, mss=M):
            return " | ".join(f"{a}:{b}" for a, b in W.setup_report())
    assert "minimized" in rep((0, 0, 1, 1), 1); assert "too small" in rep(None); assert "warn:Roblox is small" in rep((0, 0, 900, 600))
    r = rep((0, 0, 1920, 1080)); assert "Fullscreen" in r and "150%" in r and "bad" not in r and "off-screen" not in r, r
    assert "off-screen" not in rep((-8, 0, 1936, 1048)), "maximized window"
    for rc in ((900, 100, 1280, 720), (-600, 100, 1280, 720), (100, 600, 1280, 720)): assert "off-screen" in rep(rc), (rc, rep(rc))


if __name__ == "__main__":
    only = sys.argv[1:]; fails = 0; T0 = time.perf_counter()
    for f in TESTS:
        if only and f.__name__ not in only: continue
        t = time.perf_counter()
        try: f(); s = "PASS"
        except AssertionError as e: s = f"FAIL  {str(e)[:600]}"; fails += 1
        except Exception: s = "ERROR " + traceback.format_exc()[-700:]; fails += 1
        print(f"{f.__name__:46s} {time.perf_counter() - t:5.1f}s  {s}", flush=True)
    print(f"{fails} failed, {time.perf_counter() - T0:.0f}s"); sys.stdout.flush()
    os._exit(1 if fails else 0)
