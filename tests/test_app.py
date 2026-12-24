"""Whole-app regression test for fisch_macro.App.   py tests/test_app.py [name-filter]

Everything is headless: windows are never mapped, input goes to the safety lock, hotkeys,
dialogs, Roblox window and screen capture are stubs, settings live in a temp folder.
DEX_ROOT=<folder> runs the same tests against another copy of the source.
"""
import json, os, sys, tempfile, threading, time, traceback, types, shutil, gc
import http.server
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(os.environ.get("DEX_ROOT") or Path(__file__).resolve().parent.parent)
sys.path.insert(0, str(ROOT))
os.environ["NO_PROXY"] = "127.0.0.1"
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import autofisch
SAFETY = autofisch.SAFETY                      # refuse to run without the safety lock
import tkinter as tk
import numpy as np

# ---------------------------------------------------------------- never show or focus a window
VIS = {"deiconify": 0}; BG = []
def _nop(self, *a, **k):
    if not int(self.tk.call("winfo", "exists", self._w)): raise tk.TclError("bad window path name")   # like the real one
    VIS["deiconify"] += 1
tk.Wm.deiconify = tk.Wm.wm_deiconify = _nop
_top_init = tk.Toplevel.__init__
def _tinit(self, *a, **k):
    _top_init(self, *a, **k); self.tk.call("wm", "withdraw", self._w)
tk.Toplevel.__init__ = _tinit
_tk_init = tk.Tk.__init__
def _kinit(self, *a, **k):
    _tk_init(self, *a, **k); self.tk.call("wm", "withdraw", self._w)
    # a Tcl background error opens a modal, topmost "Application Error" window: record it instead
    self.tk.createcommand("tkerror", lambda *m: BG.append(" ".join(map(str, m))) or "")
tk.Tk.__init__ = _kinit
tk.Misc.focus_set = tk.Misc.focus = tk.Misc.focus_force = lambda self: None
tk.Misc.lift = tk.Misc.tkraise = lambda self, *a: None
_attrs = tk.Wm.wm_attributes
TOP = {}
def _wa(self, *a, **k):
    if len(a) == 2 and a[0] == "-topmost":
        TOP[str(self)] = self.tk.getboolean(a[1]); return ""
    return _attrs(self, *a, **k)
tk.Wm.wm_attributes = tk.Wm.attributes = _wa
_state = tk.Wm.wm_state
FAKE_STATE = [None]
def _st(self, newstate=None):
    if newstate in ("normal", "zoomed"): return ""
    if newstate is None and FAKE_STATE[0]: return FAKE_STATE[0]
    return _state(self, newstate)
tk.Wm.wm_state = tk.Wm.state = _st

import mss
RECT = [(0, 0, 1280, 720)]
class _Shot:
    def __init__(s, w, h):
        s.width, s.height, s.size = w, h, (w, h)
        s.bgra = bytes(w * h * 4); s.rgb = bytes(w * h * 3)
    @property
    def __array_interface__(s):
        return dict(version=3, shape=(s.height, s.width, 4), typestr="|u1", data=s.bgra)
class FakeMSS:
    def __enter__(s): return s
    def __exit__(s, *a): return False
    def grab(s, r): return _Shot(int(r["width"]), int(r["height"]))
    def close(s): pass
mss.mss = lambda *a, **k: FakeMSS()

import fisch_macro as fm
import autofisch.engine as eng_mod, autofisch.appraise as appr_mod, autofisch.state_machine as sm_mod
for m in (fm, eng_mod, appr_mod, sm_mod):
    if hasattr(m, "find_roblox_client_rect"):
        m.find_roblox_client_rect = lambda: RECT[0]
fm.setup_report = lambda: [("ok", "fine"), ("warn", "hm"), ("bad", "no")]
fm.get_cursor_pos = lambda: (640, 360)

class FakeKeys:
    q = []
    def __init__(s, codes): pass
    def poll(s): h, FakeKeys.q = FakeKeys.q, []; return h
fm.HotkeyPoller = FakeKeys
DLG = []; PICK = [""]
from tkinter import messagebox, filedialog
for n in ("showwarning", "showerror", "showinfo", "askyesno"):
    setattr(messagebox, n, lambda *a, _n=n, **k: DLG.append((_n,) + a))
filedialog.askopenfilename = filedialog.asksaveasfilename = lambda *a, **k: PICK[0]

# ---------------------------------------------------------------- helpers
RES = []; ERRS = []
def check(name, ok, detail=""):
    RES.append((name, bool(ok), str(detail)[:400]))
    if not ok: print("  FAIL", name, "|", str(detail)[:400])
    return ok

TMP = Path(tempfile.mkdtemp(prefix="dex_"))
def fresh_dir():
    d = Path(tempfile.mkdtemp(dir=TMP))
    fm.BASE_DIR, fm.SETTINGS, fm.UI_FILE = d, d / "fischmacro_settings.json", d / "fischmacro_ui.json"
    fm.DEBUG_DIR, fm.CUSTOM_DIR = d / "fisch_debug" / "v6", d / "theme_images"
    fm.CUSTOM_ART.clear()
    return d

def mk(ui=None, new=True, raw_ui=None, raw_cfg=None):
    if new: fresh_dir()
    if ui is not None: fm.UI_FILE.write_text(json.dumps(ui), encoding="utf-8")
    if raw_ui is not None: fm.UI_FILE.write_bytes(raw_ui)
    if raw_cfg is not None: fm.SETTINGS.write_bytes(raw_cfg)
    fm._ART_CACHE.clear(); fm.Select._open = None; FakeKeys.q = []
    app = fm.App()
    app.root.report_callback_exception = lambda *e: ERRS.append("".join(traceback.format_exception(*e)))
    return app

def pump(app, sec, until=None):
    end = time.time() + sec; tid = [None]
    def kick():                       # repeats: CTk's first mainloop() runs an update() that can eat one quit
        app.root.quit(); tid[0] = app.root.after(20, kick)
    kick()
    try:
        while time.time() < end:
            app.root.mainloop()
            if until and until(): return True
        return bool(until and until())
    finally: app.root.after_cancel(tid[0])

def kill(app):
    try: app.close()
    except Exception as e: ERRS.append("close: " + repr(e))

def walk(w):
    yield w
    for c in w.winfo_children(): yield from walk(c)

def texts(w):
    out = []
    for x in walk(w):
        if isinstance(x, fm.ctk.CTkLabel): out.append(x.cget("text"))
    return out

def rows(page):
    """label -> [controls] for every labelled row / switch text"""
    out = {}
    for w in walk(page):
        if isinstance(w, (fm.ctk.CTkSwitch, fm.ctk.CTkEntry, fm.ctk.CTkButton, fm.Select)):
            t = texts(w.master)
            lab = (w.cget("text") if isinstance(w, (fm.ctk.CTkSwitch, fm.ctk.CTkButton)) else "") or (t[0] if t else "")
            out.setdefault(lab, []).append(w)
    return out

def ctl(page, label, cls):
    for w in walk(page):
        if isinstance(w, cls):
            t = texts(w.master)
            if label in t or (hasattr(w, "_text") and getattr(w, "_text") == label): return w
    raise KeyError(label)

def disk(): return json.loads(fm.SETTINGS.read_text("utf-8")), json.loads(fm.UI_FILE.read_text("utf-8"))
def logtxt(app): return "".join(app.log_lines)
def settext(e, s): e.delete(0, "end"); e.insert(0, s)

class StubBot:
    made = []
    def __init__(s, *a): s.run = False; s.tel = eng_mod.EngineTelemetry(); s.calls = []; StubBot.made.append(s)
    is_running = property(lambda s: s.run)
    def start(s, preview_only=False):
        s.calls.append(("start", preview_only))
        if s.run: return
        s.run = True; s.tel.state = fm.BotState.PREVIEW if preview_only else fm.BotState.CASTING
    def stop(s): s.calls.append(("stop",)); s.run = False; s.tel.state = fm.BotState.STOPPED
    def get_telemetry(s): return s.tel
def stub(app):
    app.make_bot = lambda: StubBot(); app.bot = StubBot(); return app.bot

TESTS = []
def test(f): TESTS.append(f); return f

# ================================================================ 1 themes
@test
def themes_pages():
    app = mk()
    n0 = len(ERRS); low = []
    for name in fm.THEMES:
        app.ui["theme"] = name; app.rebuild()
        for p in ("Home", "Setup", "Tuning", "Log", "Credits"):
            app.show(p); app._tick_ui(); app.root.update_idletasks()
            if app.page != p: check(f"show {p}", False)
        C = fm.C
        for a, b in (("text","bg"),("text","card"),("text","card2"),("muted","bg"),("muted","card"),("muted","card2"),
                     ("accent","card"),("accent","bg"),("accent","sel"),("accent_t","accent"),("red_t","red"),
                     ("log_fg","log_bg"),("text","sel"),("green","card"),("red","card"),("amber","card"),
                     ("accent_t","accent_h"),("red_t","red_h"),("text","card2_h"),("green","card2"),("amber","bg"),
                     ("amber","card2"),("accent","card2")):
            r = fm.contrast(C[a], C[b])
            if r < 3: low.append(f"{name}: {a} on {b} {r:.2f}")
        art = C["flavor"].get("art", "fish_mask.png")
        check(f"art {name}", fm.theme_art(46) is not None, art)
        if C["flavor"].get("feed"):
            app.show("Home"); app.root.update_idletasks()
            check(f"feed {name}", app._feed_photo(600, 196) is not None)
    print("  low contrast:", *low, sep="\n     ")
    # the cam map exists in code, no shipped theme turns it on: check it works anyway
    fm.THEMES["_cam"] = dict(fm.THEMES["Night Shift (Security Cam)"]); fm.THEMES["_cam"]["flavor"] = dict(fm.NIGHT, cam_map=True)
    app.ui["theme"] = "_cam"; app.rebuild()
    for n, (x, y) in app._cam_nodes().items():
        app._cam_click(types.SimpleNamespace(x=x, y=y)); check(f"cam {n}", app.page == n)
    app._tick_ui(); del fm.THEMES["_cam"]; app.ui["theme"] = fm.DEFAULT_THEME
    check("no callback errors in themes", len(ERRS) == n0, ERRS[n0:])
    kill(app)

# ================================================================ 2 controls
@test
def select_widget():
    app = mk(); stub(app); s = app.rod_sel; root = app.root
    for lab, mode in fm.ROD_PROFILES.items():
        if mode in ("auto", "pinion", "rod:kraken"): s.open()
        s.choose(lab)
        c, u = disk()
        if not (app.cfg.detector_mode == mode == c["detector_mode"] and app.cfg.equip_rod == fm.DEFAULT_EQUIP[mode] == c["equip_rod"]):
            check(f"rod {lab}", False, (c["detector_mode"], app.cfg.equip_rod))
        if mode.startswith("rod:"):
            _, _, lure, ct, _ = fm.PRESET_BY_MODE[mode]
            if abs(app.cfg.expected_bar_width - fm.bar_width_for(ct)) > 1e-6: check(f"bar width {lab}", False)
        elif app.cfg.expected_bar_width: check(f"bar width {lab}", False)
    check("all rods applied", True)
    s.open(); drawn = lambda: [s.list.itemcget(i, "text") for i in s.list.find_all() if s.list.type(i) == "text"]
    btns = lambda: [t for t in drawn() if t in fm.ROD_PROFILES]
    settext(s.root_focus, "pos"); s._fill("pos"); check("search", len(btns()) == 2, btns())
    s._fill("zzzz"); check("no results text", drawn() == ["no match"], drawn())
    s._fill("x" * 5000); s._fill("[("); s._fill("")
    check("search clears", len(btns()) == len(fm.ROD_PROFILES))
    ev = types.SimpleNamespace(y=s._rh + 5, delta=-120)
    s._hover(s._row_at(ev.y)); check("row under the mouse lights up", len(s.list.find_withtag("hot")) == 1)
    s._fill("pos"); want = s.shown[1]; s._click(ev); check("clicking a row picks it", s.value == want and s.popup is None, (s.value, want)); s.open()
    s._fill("pos"); s._click(types.SimpleNamespace(y=s._rh * 5)); check("clicking below the rows does nothing", s.popup is not None); s._fill("")
    s._outside(types.SimpleNamespace(widget=s.popup)); check("click inside keeps open", s.popup is not None)
    s._outside(types.SimpleNamespace(widget=app.content)); check("click outside closes", s.popup is None and fm.Select._open is None)
    s.toggle(); s.toggle(); check("toggle closes", s.popup is None)
    s.open(); app.show("Tuning"); check("page change closes", s.popup is None)
    # wait timeout must not stick from a slow rod
    app.set_rod("Auto / any rod (recommended)"); w0 = app.cfg.wait_timeout_sec
    app.set_rod("Aurora Rod"); app.set_rod("Auto / any rod (recommended)")
    print("  note: bite wait after Aurora -> Auto:", app.cfg.wait_timeout_sec, "(preset-derived, was", w0, ")")
    kill(app)

@test
def preset_turns_on_auto_equip():
    any_rod = "Auto / any rod (recommended)"
    app = mk(); stub(app); app.cfg.auto_equip = False; app.sync_switches()
    shown = lambda: all(bool(v.get()) == bool(get()) for v, get in app.switch_vars)
    state = lambda: (app.cfg.auto_equip, disk()[0]["auto_equip"], app.cfg.equip_rod)
    app.rod_sel.choose("Kraken Rod"); check("preset turns it on", state() == (True, True, "kraken") and shown(), state())
    app.rod_sel.choose(fm.PROFILE_LABEL["pinion"])
    check("own-minigame rod too", state() == (True, True, "pinion") and shown(), state())
    app.rod_sel.choose(any_rod); check("any rod: back off", state()[:2] == (False, False) and shown(), state())
    app.rod_sel.choose("Kraken Rod"); app.set_auto_equip(False); app.save(); app.rod_sel.choose(any_rod); check("switched off by hand stays off", not app.cfg.auto_equip)
    app.set_auto_equip(True); app.rod_sel.choose("Kraken Rod"); app.rod_sel.choose(any_rod); check("player's own on stays on", app.cfg.auto_equip and shown())
    app.set_auto_equip(False); app.rod_sel.choose("Kraken Rod"); app.set_auto_equip(True); app.rod_sel.choose(any_rod); check("on by hand after a preset stays on", app.cfg.auto_equip)
    app.set_auto_equip(False); app.apply_equip_name("rod:zeus", ""); app.rod_sel.choose("Zeus Rod"); check("no rod name: stays off", not app.cfg.auto_equip)
    app.rod_sel.choose("Legacy white-bar detector"); check("legacy detector: stays off", not app.cfg.auto_equip)
    app.rod_sel.choose("Kraken Rod"); app.root.update(); kill(app)
    app = mk(new=False); stub(app); app.rod_sel.choose(any_rod); check("remembered after a restart", not app.cfg.auto_equip)
    f = fm.BASE_DIR / "eq.json"; PICK[0] = str(f)
    app.rod_sel.choose("Kraken Rod"); app.export_settings(); kill(app)
    app = mk(); stub(app); app.import_settings(); app.rod_sel.choose(any_rod); check("import: preset's on goes back off", not app.cfg.auto_equip)
    app.set_auto_equip(True); app.export_settings(); app.set_auto_equip(False); app.rod_sel.choose("Kraken Rod")
    app.import_settings(); app.rod_sel.choose(any_rod); check("import: on by hand stays on", app.cfg.auto_equip)
    said = []; app.log = said.append; app.rod_sel.choose("Legacy white-bar detector"); check("log doesn't claim it is off", app.cfg.auto_equip and "off" not in said[0], said); kill(app)

@test
def pages_on_demand():
    """Pages are built when first needed; everything must work before and after that."""
    app = mk(); stub(app); n0 = len(ERRS)
    check("only Home is built at start", set(app.pages.todo) == {"Setup", "Tuning", "Log", "Credits"}, app.pages.todo)
    app.log("Catch #1"); app._tick_ui(); app.set_style("Aggressive (fast fish)"); app.set_rod("Kraken Rod"); app.run_setup_check()
    T = app.pages["Tuning"]; check("Tuning shows what was set earlier", abs(app.sliders["kp"][0].get() - app.cfg.kp) < .06 and abs(app.sliders["wait_timeout_sec"][0].get() - app.cfg.wait_timeout_sec) < 1)
    app.show("Log"); check("earlier log lines are there", "Catch #1" in app.logbox.get("1.0", "end"))
    app._tick_ui(); check("Roblox check filled in", "Roblox window" in app.check_lbl.cget("text"), app.check_lbl.cget("text"))
    app.bot.run = True; app.rebuild(); pump(app, 1); check("not built ahead while fishing", "Tuning" in app.pages.todo, app.pages.todo)
    app.bot.run = False; pump(app, 4, lambda: not app.pages.todo); check("built ahead when idle", not app.pages.todo, app.pages.todo)
    check("no errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def theme_switch_cleans_up():
    """Old widgets are deleted bit by bit after a switch; switching again meanwhile must be fine."""
    app = mk(); stub(app); pump(app, 2, lambda: not app.pages.todo); n0 = len(ERRS)
    count = lambda: sum(1 for _ in walk(app.root))
    tops = lambda: len(app.root.winfo_children())
    app.set_theme("Nord"); pump(app, 6, lambda: tops() == 3 and not app.pages.todo); base = count(); check("old widgets are gone", tops() == 3, app.root.winfo_children())
    for name in ("Dracula", "Nord", "Furry", "Nord", "Tokyo Night", "Dracula", "Nord"):
        app.set_theme(name); pump(app, .15)
    pump(app, 8, lambda: tops() == 3 and not app.pages.todo)
    check("quick switching leaves nothing behind", tops() == 3 and count() == base, (tops(), count(), base))
    app.set_theme("Dracula"); pump(app, .12); kill(app); check("no errors, also when closing right after", len(ERRS) == n0, ERRS[n0:])

SW = {"Auto-equip rod": "auto_equip", "Perfect cast": "perfect_cast", "Low-end PC mode": "low_perf",
      "Anti-perfect catch": "avoid_perfect_catch", "Pause when you leave Roblox": "pause_when_unfocused",
      "Use a hotbar item every few minutes": "timed_item", "Lower Roblox graphics on start": "lower_graphics",
      "Zoom the camera in on start": "zoom_in_start", "Halibut Harpoon: chase the (!) harpoons": "halibut_auto_crit"}
USW = {"Attach a screenshot": "webhook_shot", "Keep this window on top": "topmost", "Save debug snapshots": "debug",
       "Webhook alert if Roblox closes": "webhook_crash"}
SL = {"wait_timeout_sec": (4, 60), "max_catches": (0, 500), "perfect_cast_target": (.8, .99), "kp": (.8, 6), "kd": (.05, 1.2),
      "fish_vel_weight": (0, 1.2), "unstick_after": (0, 10), "session_minutes": (0, 480), "timed_item_every_min": (1, 60)}

@test
def controls_persist():
    app = mk(); stub(app); tp = app.pages["Tuning"]; n0 = len(ERRS)
    for lab, attr in SW.items():
        w = ctl(tp, lab, fm.ctk.CTkSwitch); a = getattr(app.cfg, attr); w.toggle(); b = getattr(app.cfg, attr)
        check(f"switch {lab}", b == (not a) and disk()[0][attr] == b, (a, b))
        check(f"reload {attr}", getattr(fm.load_engine_config(), attr) == b)
    for lab, key in USW.items():
        w = ctl(tp, lab, fm.ctk.CTkSwitch); a = app.ui.get(key, True); w.toggle()
        check(f"switch {lab}", app.ui[key] == (not a) and disk()[1][key] == app.ui[key]); w.toggle()
    check("all sliders covered", set(app.sliders) == set(SL), set(app.sliders) ^ set(SL))
    for attr, ends in SL.items():
        s, val, fmt = app.sliders[attr]
        for v in ends:
            s.set(v); s._command(v)
            check(f"slider {attr}={v}", abs(getattr(app.cfg, attr) - v) < 1e-6 and disk()[0][attr] == getattr(app.cfg, attr))
    bad = [(v / 100, app.sliders["perfect_cast_target"][2](v / 100)) for v in range(80, 100)
           if app.sliders["perfect_cast_target"][2](v / 100) != f"{v}%"]
    check("release point label exact", not bad, bad)
    for l, vals in fm.SPEEDS.items():
        app.set_speed(l); check(f"speed {l}", (app.cfg.cast_hold_sec, app.cfg.recast_delay_sec, app.cfg.post_cast_delay_sec, app.cfg.reel_end_grace_sec) == vals and disk()[1]["speed"] == l)
    for l, vals in fm.CONTROL_STYLES.items():
        app.set_style(l); check(f"style {l}", (app.cfg.kp, app.cfg.kd, app.cfg.fish_vel_weight) == vals and disk()[1]["style"] == l
                                and abs(app.sliders["kp"][0].get() - vals[0]) < .06)
    for l, m in fm.SHAKE_MODES.items():
        app.set_shake(l); check(f"shake {l}", disk()[0]["auto_shake_mode"] == m)
    # entries
    e = [w for w in walk(app.pages["Home"]) if isinstance(w, fm.ctk.CTkEntry)][0]
    for t in ("kraken", "", "  spaced  ", "\u9b5a\U0001F41F\"'\\", "x" * 5000):
        settext(e, t); check(f"equip entry {t[:8]!r}", app.cfg.equip_rod == t.strip() and disk()[0]["equip_rod"] == t.strip())
    e = ctl(tp, "Send every N catches", fm.ctk.CTkEntry)
    for t, want in (("7", 7), ("0", 1), ("-4", 1), ("", 1), ("abc", 1), ("9" * 40, int("9" * 40))):
        settext(e, t); check(f"every {t[:6]!r}", disk()[1]["webhook_every"] == want, disk()[1].get("webhook_every"))
    e = ctl(tp, "Item hotbar slot", fm.ctk.CTkEntry)
    for t in ("5", "", "zz", "9" * 3000):
        settext(e, t); check(f"slot {t[:6]!r}", disk()[0]["timed_item_key"] == t)
    e = ctl(tp, "Webhook URL", fm.ctk.CTkEntry); settext(e, " https://x/api/webhooks/1/a "); check("url saved", disk()[1]["webhook_url"] == "https://x/api/webhooks/1/a")
    app.run_setup_check(); app.open_debug(); app.clear_log(); app.reset_roi(); app.test_cast(); app.test_shake()
    pump(app, 2.2); check("test cast ran", "Test cast sent" in logtxt(app) and "Enter sent" in logtxt(app), logtxt(app))
    c0, u0 = dict(vars(app.cfg)), dict(app.ui); kill(app)
    app2 = mk(new=False); c1 = dict(vars(app2.cfg)); c0.pop("roi"); c1.pop("roi")
    check("fresh app has same config", c0 == c1, [k for k in c0 if c0[k] != c1[k]])
    check("fresh app has same ui", {k: v for k, v in u0.items() if k != "geometry"} == {k: v for k, v in app2.ui.items() if k != "geometry"})
    check("no callback errors in controls", len(ERRS) == n0, ERRS[n0:]); kill(app2)

@test
def duplicate_controls_sync():
    app = mk(); stub(app); H, T = app.pages["Home"], app.pages["Tuning"]
    for h, t, attr in (("Auto-equip", "Auto-equip rod", "auto_equip"), ("Low-end PC", "Low-end PC mode", "low_perf"), ("Perfect cast", "Perfect cast", "perfect_cast")):
        a, b = ctl(H, h, fm.ctk.CTkSwitch), ctl(T, t, fm.ctk.CTkSwitch)
        b.toggle(); check(f"{attr}: Tuning -> Home", bool(a.get()) == getattr(app.cfg, attr) == bool(b.get()), (a.get(), b.get(), getattr(app.cfg, attr)))
        a.toggle(); check(f"{attr}: Home -> Tuning", bool(a.get()) == getattr(app.cfg, attr) == bool(b.get()), (a.get(), b.get(), getattr(app.cfg, attr)))
    w = ctl(T, "Halibut Harpoon: chase the (!) harpoons", fm.ctk.CTkSwitch)
    if w.get(): w.toggle()
    app.set_rod("Halibut Harpoon (special)"); check("harpoon switch follows rod", bool(w.get()) == app.cfg.halibut_auto_crit)
    kill(app)

@test
def settings_reach_engine():
    src = {n: (ROOT / "autofisch" / f"{n}.py").read_text("utf-8") for n in ("engine", "state_machine", "controller")}
    for a in list(SW.values()) + list(SL) + ["timed_item_key", "auto_shake_mode", "cast_hold_sec", "recast_delay_sec", "post_cast_delay_sec", "reel_end_grace_sec", "equip_rod"]:
        rd = [n for n, s in src.items() if a in s]
        if not {"engine", "state_machine"} <= set(rd) and "controller" not in rd: print(f"  {a}: read only by {rd}")
        check(f"{a} is read somewhere", rd)
    # debug switch really stops / starts snapshots on the next run
    app = mk()
    app.set_debug(False); app.bot.start(True); time.sleep(.3); check("debug off stays off", app.bot.debug_dir is None, app.bot.debug_dir); app.bot.stop()
    app.set_debug(True); app.bot.start(True); time.sleep(.3); check("debug on works", app.bot.debug_dir is not None); app.bot.stop()
    # an empty EQUIP box must never fall back to another rod
    typed = []
    for rod in ("Kraken Rod", "Legacy white-bar detector", "Pinion's Aria (beta)", "Auto / any rod (recommended)"):
        app.set_rod(rod); app.equip_var.set("")
        e = eng_mod.FischEngine(app.cfg, None); e._type_text = typed.append; e._sleep = lambda s: True
        n = [0]
        def patch(*a, n=n): n[0] += 1; return np.full((4, 4, 3), (n[0] % 2) * 100, np.int16)
        e._bag_patch = patch; e._equip_from_bag((0, 0, 1280, 720), FakeMSS())
        check(f"empty equip name types nothing: {rod}", not typed, typed); typed.clear()
    kill(app)

# ================================================================ 3 start / stop
@test
def start_stop():
    app = mk(); b = stub(app); n0 = len(ERRS)
    FakeKeys.q = [fm.VK_F6]; pump(app, .3); check("F6 starts countdown", app.starting and "Starting in" in app.status.cget("text"))
    FakeKeys.q = [fm.VK_F7]; pump(app, 2.6); check("F7 cancels countdown", not b.calls and not app.starting, b.calls)
    FakeKeys.q = [fm.VK_F6]; t = time.time(); pump(app, 4, lambda: b.run); d1 = time.time() - t
    check("started once", b.calls == [("start", False)], b.calls); check("not topmost while fishing", not TOP["."])
    pump(app, .2); check("hud on", app.hud_on); FakeKeys.q = [fm.VK_F6]; pump(app, .2)
    check("F6 stops", not b.run and TOP["."] and not app.hud_on)
    # quick start / stop / start: the countdown must keep its length
    b.calls.clear(); app.toggle(); app.toggle(); app.toggle(); t = time.time(); pump(app, 4, lambda: b.run); d2 = time.time() - t
    check("countdown not shortened by quick restart", d2 > d1 - .4, (d1, d2)); check("one start", b.calls.count(("start", False)) == 1, b.calls)
    app.set_theme("Furry"); pump(app, .3); check("theme switch keeps running", b.run and app.ui["theme"] == "Furry"); pump(app, .2)
    app.set_rod("Zeus Rod"); check("rod switch stops old bot", not b.run and app.bot is not b and not app.bot.run)
    b = app.bot
    app.toggle_preview(); pump(app, .2); check("preview on", b.run and app.preview)
    app.toggle(); pump(app, 2.6)
    check("START while previewing starts fishing", b.run and not app.preview, b.calls); app.stop(); check("stopped", not b.run)
    # preview pressed during the countdown must not turn into clicking
    b.calls.clear(); app.start(); app.toggle_preview(); pump(app, 2.6)
    check("preview cancels countdown", ("start", False) not in b.calls, b.calls); app.stop()
    RECT[0] = None; DLG.clear(); app.toggle(); check("not found warns", DLG and not app.starting and not b.run, DLG); RECT[0] = (0, 0, 1280, 720)
    check("no callback errors in start/stop", len(ERRS) == n0, ERRS[n0:]); app.set_theme(fm.DEFAULT_THEME); pump(app, .1); kill(app)

@test
def equip_race():
    app = mk(); app.set_rod("Masterline (special)"); app.cfg.auto_equip = True; b = stub(app); live = [0, 0]; stopped = []
    def slow(self, rect, sct=None):
        live[0] += 1; live[1] = max(live)
        for _ in range(100):
            if not self._sleep(.02): stopped.append(1); break
        live[0] -= 1
    o1, o2 = eng_mod.FischEngine._equip_from_bag, eng_mod.FischEngine._ensure_rod
    eng_mod.FischEngine._equip_from_bag = slow; eng_mod.FischEngine._ensure_rod = lambda *a, **k: True
    try:
        app.toggle(); pump(app, 4, lambda: live[0] == 1)
        app._tick_ui(); check("UI busy while equipping", "Ready" not in app.status.cget("text"), app.status.cget("text"))
        app.toggle(); check("F6 while equipping stops", not app.starting and not app._equip_pending, (app.starting, app._equip_pending))
        app.stop(); pump(app, .4); check("F7 stops the equip input itself", live[0] == 0, live)
        app.start(); pump(app, 6, lambda: b.run); pump(app, 1)
        check("no two equips at once", live[1] == 1, live); check("one start", b.calls.count(("start", False)) == 1, b.calls)
    finally:
        eng_mod.FischEngine._equip_from_bag, eng_mod.FischEngine._ensure_rod = o1, o2
    kill(app)

@test
def engine_restart_thread():
    """stop() gives up after 2 s; a thread still busy (typing) must not come back on restart."""
    app = mk(); e = app.bot; real = eng_mod.FischEngine._ensure_rod; n = [0]
    def busy(self, *a, **k): n[0] += 1; time.sleep(3.0 if n[0] == 1 else 0); return True
    eng_mod.FischEngine._ensure_rod = busy; app.cfg.auto_equip = True
    try:
        e.start(); pump(app, .3); t0 = e._thread; e.stop(); e.start(); t1 = e._thread; pump(app, 2.0)
        check("old engine thread is gone after restart", not t0.is_alive() and t1.is_alive(), (t0.is_alive(), t1.is_alive()))
        e.stop(); time.sleep(.2); check("no engine threads left", not any(t.is_alive() for t in (t0, t1)))
    finally: eng_mod.FischEngine._ensure_rod = real
    kill(app)

@test
def bot_finishes_itself():
    app = mk(ui={"topmost": True, "webhook_url": "https://discord.com/api/webhooks/1/SECRET"}); b = stub(app); sent = []
    app.send_webhook = lambda t, force=False: sent.append(t)
    app.start(); pump(app, 4, lambda: b.run); pump(app, .2)
    b.tel.catches = 5; pump(app, .2); b.tel.message = "Done - 5 catches"; b.run = False; b.tel.state = fm.BotState.STOPPED; pump(app, .4)
    check("idle after self-finish", app.pill.cget("text") == "IDLE" and not app.hud_on and "START" in app.main_btn.cget("text"))
    check("summary webhook after self-finish", len(sent) == 1 and "Caught: **5**" in sent[0], sent)
    check("topmost restored after self-finish", TOP["."]); check("reason logged", "Done - 5 catches" in logtxt(app))
    app.stop(); pump(app, .1); check("no double summary", len(sent) <= 1, sent)
    # second session: rate uses this session's catches only
    app.start(); pump(app, 4, lambda: b.run); app.started_at = time.time() - 120; b.tel.catches = 6; app._tick_ui()
    check("per-hour counts this session only", int(app.stat["rate"].cget("text")) <= 35, app.stat["rate"].cget("text"))
    app.stop(); check("manual stop sends summary", len(sent) == 2, sent); kill(app)

@test
def max_catches_second_session():
    cfg = fm.AppConfig(max_catches=5, detector_mode="auto"); e = eng_mod.FischEngine(cfg, None)
    # the total carries over; the limit itself counts per start (test_engine: max_catches_second_start)
    e._telemetry.catches = 5; e.start(); time.sleep(.5); run, c = e.is_running, e.get_telemetry().catches; e.stop()
    check("limit starts over on the next start", run and c == 5, f"running {run}, total {c}")

# ================================================================ 4 webhook
class Hook(http.server.BaseHTTPRequestHandler):
    got = []; mode = 204
    def do_POST(s):
        body = s.rfile.read(int(s.headers["Content-Length"])); Hook.got.append((s.path, s.headers["Content-Type"], body))
        if Hook.mode == "slow": time.sleep(2.5); return
        s.send_response(Hook.mode); s.end_headers()
    def log_message(s, *a): pass

@test
def webhook():
    import urllib.request as ur
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hook); threading.Thread(target=srv.serve_forever, daemon=True).start()
    R, U = ur.Request, ur.urlopen; tmo = []
    ur.Request = lambda url, *a, **k: R(url.replace("https://discord.com", f"http://127.0.0.1:{srv.server_port}"), *a, **k)
    def uo(r, timeout=None): tmo.append(timeout); return U(r, timeout=1 if Hook.mode == "slow" else timeout)
    ur.urlopen = uo
    SEC = "TOKENSECRET"; url = f"https://discord.com/api/webhooks/123/{SEC}"
    app = mk(ui={"webhook_url": url, "webhook_every": 3}); b = stub(app)
    try:
        app.send_webhook("hello \u00e9 \U0001F41F", force=True); ok = pump(app, 5, lambda: "Webhook sent" in logtxt(app))
        check("sent + logged", ok, logtxt(app)); p, ct, body = Hook.got[-1]
        check("multipart with png", ct.startswith("multipart/form-data") and b"\x89PNG" in body and b"attachment://catch.png" in body)
        js = json.loads(body.split(b"\r\n\r\n")[1].split(b"\r\n--")[0]); check("payload text", js["embeds"][0]["description"].startswith("hello \u00e9"))
        check("has timeout", tmo[-1] == 12)
        app.ui["webhook_shot"] = False; app.send_webhook("x"); pump(app, 3, lambda: len(Hook.got) == 2)
        check("json without shot", Hook.got[-1][1] == "application/json" and json.loads(Hook.got[-1][2])["embeds"][0]["description"] == "x")
        app.start(); pump(app, 4, lambda: b.run); Hook.got.clear()
        for i in range(1, 8): b.tel.catches = i; pump(app, .12)
        pump(app, 1.5, lambda: len(Hook.got) >= 2); d = [json.loads(x[2])["embeds"][0]["description"] for x in Hook.got]
        check("every 3 catches", len(d) == 2 and any("3 catches!" in x for x in d) and any("6 catches!" in x for x in d), d)
        # minimised window: triggers must still fire
        Hook.got.clear(); FAKE_STATE[0] = "iconic"; pump(app, .4)
        for i in (8, 9, 10): b.tel.catches = i; pump(app, .35)
        pump(app, 1, lambda: Hook.got); check("every-N while minimised", len(Hook.got) == 1, len(Hook.got)); FAKE_STATE[0] = None
        # a jump over the multiple must not lose it
        Hook.got.clear(); b.tel.catches = 13; pump(app, 1, lambda: Hook.got); check("every-N with a jump 10 -> 13", len(Hook.got) == 1, len(Hook.got))
        Hook.got.clear(); app.stop(); pump(app, 2, lambda: Hook.got); check("summary on stop", len(Hook.got) == 1 and b"Session ended" in Hook.got[0][2])
        app.start(); pump(app, 4, lambda: b.run); Hook.got.clear(); RECT[0] = None; pump(app, 13, lambda: Hook.got)
        check("roblox closed alert", len(Hook.got) == 1 and b"Roblox closed" in Hook.got[0][2], Hook.got); pump(app, 2); check("alert only once", len(Hook.got) == 1)
        RECT[0] = (0, 0, 1280, 720); app.ui["webhook_url"] = ""; app.stop(); app.ui["webhook_url"] = url
        for m in (429, 500, "slow"):
            Hook.mode = m; app.clear_log(); t = time.time(); app.send_webhook("x", force=True); dt = time.time() - t
            pump(app, 4, lambda: "failed" in logtxt(app)); check(f"{m} logged, not blocking", "Webhook failed" in logtxt(app) and dt < .2, (dt, logtxt(app)))
            check(f"{m} hides url", SEC not in logtxt(app), logtxt(app))
        Hook.mode = 204
        for bad in (f"https://discord.com/api/webhooks/123/{SEC} x", f"https://discord.com/api/webhooks/123/{SEC}\u00e9", f"https://[bad/api/webhooks/1/{SEC}",
                    f"https://host:9{SEC}/api/webhooks/1/x", f"https://discord.invalid/api/webhooks/1/{SEC}", "nonsense", "http://discord.com/api/webhooks/1/" + SEC):
            app.ui["webhook_url"] = bad; app.clear_log(); app.send_webhook("x", force=True); pump(app, 4, lambda: len(app.log_lines) > 0)
            check(f"bad url {bad[:28]} logged", app.log_lines); check(f"bad url {bad[:14]}..{bad[-3:]} hides token", SEC not in logtxt(app), logtxt(app))
    finally:
        ur.Request, ur.urlopen = R, U; FAKE_STATE[0] = None; RECT[0] = (0, 0, 1280, 720); srv.shutdown()
    kill(app)

# ================================================================ 5 export / import
@test
def export_import():
    app = mk(ui={"webhook_url": "https://discord.com/api/webhooks/1/TOKENSECRET"}); stub(app); f = fm.BASE_DIR / "exp.json"
    app.set_theme("Nord"); app.set_rod("Kraken Rod"); app.equip_var.set("my kraken"); app.cfg.kp = 5.0; app.cfg.low_perf = True; app.ui["webhook_crash"] = False
    PICK[0] = str(f); app.export_settings(); s = f.read_text("utf-8"); check("export has no url", "TOKENSECRET" not in s and "webhook_url" not in s)
    check("export has crash-alert switch", '"webhook_crash"' in s); kill(app)
    app = mk(ui={"webhook_url": "https://discord.com/api/webhooks/2/MINE"}); stub(app); app.start(); pump(app, 4, lambda: app.bot.run); b = app.bot
    app.import_settings(); pump(app, .2); check("import while running stops", not b.run)
    check("round trip", app.cfg.detector_mode == "rod:kraken" and app.cfg.equip_rod == "my kraken" and app.cfg.kp == 5.0 and app.cfg.low_perf and app.ui["theme"] == "Nord", (app.cfg, app.ui))
    check("own url kept", app.ui["webhook_url"].endswith("MINE"))
    app.start(); app.import_settings(); pump(app, 2.6); check("import during countdown cancels it", not app.bot.run); app.stop()
    bads = {"empty": "", "garbage": "\x00\xff{{", "list": "[1,2]", "null": "null", "foreign": '{"hello":1}', "eng list": '{"engine":[1]}', "ui list": '{"ui":[1]}',
            "types": json.dumps({"engine": {"kp": "x", "max_catches": "9", "detector_mode": 5, "low_perf": 1, "auto_equip": "yes", "max_catches ": 2}}),
            "ranges": json.dumps({"engine": {"kp": 1e300, "wait_timeout_sec": -5, "max_catches": -3, "auto_shake_mode": "zzz", "detector_mode": "zzz", "unstick_after": True}}),
            "nan": '{"engine":{"kp":NaN,"wait_timeout_sec":Infinity}}',
            "ui types": json.dumps({"ui": {"equip_names": "abc", "topmost": "banana", "speed": 5, "style": ["a"], "webhook_every": "abc", "debug": {}}}),
            "ui theme list": json.dumps({"ui": {"theme": ["x"]}}), "ui extra": json.dumps({"ui": {"custom_art": "zz", "custom_bg": [1], "geometry": "zz", "appraise": 5}})}
    for k, v in bads.items():
        f.write_text(v, encoding="utf-8"); e0 = len(ERRS); DLG.clear(); err = ""
        try:
            app.import_settings(); pump(app, .15); app._tick_ui(); app.start(); app.countdown(); app.stop()
        except Exception as e: err = repr(e)
        check(f"import {k}", not err and len(ERRS) == e0, err or ERRS[e0:])
        app.stop()
        if k == "foreign": check("foreign file is refused", DLG, "says 'Settings imported', nothing changed")
        kill(app); err = ""
        try: app = mk(new=False)
        except Exception as e:
            err = repr(e); app = mk()
        check(f"app opens again after importing {k}", not err, err); stub(app)
    kill(app)

# ================================================================ 6 images
@test
def images():
    from PIL import Image
    app = mk(ui={"theme": "Furry"}); stub(app); d = fm.BASE_DIR; Image.new("RGBA", (300, 200), (255, 0, 0, 90)).save(d / "alpha.png"); Image.new("RGB", (64, 64), (0, 0, 255)).save(d / "blue.png")
    (d / "bad.png").write_bytes(b"\x89PNG not really"); (d / "zero.png").write_bytes(b"")
    white = Image.new("RGB", (4000, 3000), "white"); white.paste((200, 0, 0), (1500, 1000, 2500, 2000)); white.save(d / "white.png")
    def corner():
        app._last_catch_t = 0; s = app._sprite("furry", fm.CUSTOM_ART.get("Furry") or "furry_char.png", 92); return tuple(s._PhotoImage__photo.get(40, 25)) if s else None
    for pk in ("pick_art", "pick_bg"):
        for n, good in (("alpha.png", 1), ("bad.png", 0), ("zero.png", 0), ("missing.png", 0), ("white.png", 1), ("blue.png", 1)):
            PICK[0] = str(d / n); app.clear_log(); t = time.time(); getattr(app, pk)(); dt = time.time() - t; pump(app, .15)
            check(f"{pk} {n}", ("Couldn't load" in logtxt(app)) == (not good), logtxt(app)); check(f"{pk} {n} fast", dt < 3, f"UI frozen {dt:.1f} s")
            if pk == "pick_art" and n == "alpha.png": corner()
        app._tick_ui()
    check("feed shows the new picture", corner() == (0, 0, 255), corner())
    PICK[0] = ""; app.pick_art(); app.pick_bg(); kill(app)
    app = mk(new=False); stub(app); check("custom art kept", "Furry" in fm.CUSTOM_ART and fm.theme_art(46) is not None); app._tick_ui()
    (fm.CUSTOM_DIR / "Furry.png").write_bytes(b"x"); (fm.CUSTOM_DIR / "Furry_bg.png").write_bytes(b"x"); fm._ART_CACHE.clear(); app.rebuild(); app._tick_ui()
    check("damaged saved art falls back", fm.theme_art(46) is not None); check("damaged saved feed falls back", app._feed_photo(500, 196) is not None)
    shutil.rmtree(fm.CUSTOM_DIR); fm._ART_CACHE.clear(); app.rebuild(); app._tick_ui(); check("deleted art falls back", fm.theme_art(46) is not None and app._feed_photo(400, 196) is not None)
    app.reset_art(); app.pick_bg(reset=True); pump(app, .1); check("reset", not disk()[1]["custom_art"] and not disk()[1]["custom_bg"]); app.set_theme(fm.DEFAULT_THEME); pump(app, .1); kill(app)

# ================================================================ 7 broken settings files
@test
def broken_ui_file(): broken_files("ui")
@test
def broken_engine_file(): broken_files("cfg")

def broken_files(only):
    J = lambda o: json.dumps(o).encode()
    ui = {"empty": b"", "garbage": b"\x00\xff\xfe{", "half": b'{"theme": "No', "keep": J({"keep": "me"}), "list": b"[]", "list2": b"[1,2]", "num": b"5", "null": b"null", "theme null": J({"theme": None}),
          "theme list": J({"theme": ["a"]}), "style list": J({"style": []}), "speed dict": J({"speed": {}}), "art str": J({"custom_art": "x", "custom_bg": 7}), "art vals": J({"custom_art": {"Fisch Cyan": 5}, "custom_bg": {"Night Shift (Security Cam)": 5}, "theme": "Night Shift (Security Cam)"}),
          "geom": J({"geometry": "banana"}), "geom int": J({"geometry": 5}), "topmost": J({"topmost": "banana"}), "equip str": J({"equip_names": "x"}), "equip null": J({"equip_names": None}), "equip vals": J({"equip_names": {"auto": None}}),
          "every": J({"webhook_every": "abc"}), "url": J({"webhook_url": 5}), "appraise": J({"appraise": 5}), "appraise pts": J({"appraise": {"appraise": "zz", "count": None}}), "deep": b"[" * 100000}
    cfg = {"empty": b"", "garbage": b"\x00\xff\xfe{", "half": b'{"kp": 2.', "keep": J({"keep": "me"}), "list": b"[]", "null": b"null", "str kp": J({"kp": "fast"}), "null kp": J({"kp": None}), "mode list": J({"detector_mode": []}), "mode str": J({"detector_mode": "zz"}),
           "roi": J({"roi": 5}), "roi vals": J({"roi": {"rel_x1": "a"}}), "max": J({"max_catches": "9"}), "shake": J({"auto_shake_mode": ["x"]}), "equip": J({"equip_rod": 5, "equip_name_auto": None}), "key": J({"timed_item_key": 7}), "nan": b'{"kp": NaN, "max_catches": Infinity}'}
    for kind, d in ((only, {"ui": ui, "cfg": cfg}[only]),):
        for k, raw in d.items():
            e0 = len(ERRS); err = ""; app = None
            try:
                app = mk(**{"raw_" + kind: raw}); stub(app); app._tick_ui(); app.show("Tuning"); app.bot.run = True; app.bot.tel.catches = 1; app._tick_ui(); app._tick_ui(); app.bot.run = False
                app.open_appraise(); app.appr_win.destroy(); app.appr_win = None
                pump(app, .1)
            except Exception as e: err = repr(e) + traceback.format_exc()[-300:]
            check(f"opens with {kind} file: {k}", not err and len(ERRS) == e0, err or ERRS[e0:])
            if kind == "cfg" and app and k in ("empty", "garbage", "half", "keep", "list"):
                check(f"cfg {k}: usable defaults", app.cfg.detector_mode == "auto" and app.cfg.auto_shake_mode == "enter" and app.cfg.wait_timeout_sec == 20, (app.cfg.detector_mode, app.cfg.auto_shake_mode, app.cfg.wait_timeout_sec))
            if app: kill(app)
            else:
                try: tk._default_root.destroy()
                except Exception: pass
    if only == "ui": return
    # read-only settings (e.g. copied from a CD / protected folder)
    fresh_dir(); fm.SETTINGS.write_text(json.dumps({"kp": 2.0})); os.chmod(fm.SETTINGS, 0o444); err = ""
    try: kill(mk(new=False))
    except Exception as e: err = repr(e)
    os.chmod(fm.SETTINGS, 0o666); check("opens with a read-only settings file", not err, err)
    # the "keep me" clue: does the app stay open?
    app = mk(raw_ui=J({"keep": "me"}), raw_cfg=J({"keep": "me"})); pump(app, 9); check("still open 9 s after keep:me", app.root.winfo_exists()); check("keep:me preserved in ui", disk()[1].get("keep") == "me"); kill(app)

# ================================================================ 8 live view
@test
def odd_telemetry():
    from autofisch.detector import DetectionResult as D
    app = mk(); b = stub(app); b.run = True; T = eng_mod.EngineTelemetry; S = fm.BotState
    dets = [D(), D(bar_detected=True), D(fish_detected=True, fish_x=.5), D(bar_detected=True, fish_detected=True, fish_x=.5, bar_left=.4, bar_right=.6, bar_center=.5, bar_width=.2),
            D(bar_detected=True, fish_detected=True, fish_x=-3, bar_left=9, bar_right=-9), D(bar_detected=True, bar_left=0, bar_right=0)]
    for th in ("Fisch Cyan", "Night Shift (Security Cam)", "Furry", "Retro Handheld (Pixel RPG)"):
        app.ui["theme"] = th; app.rebuild(); err = set()
        for st in S:
            for d in dets:
                for p in (None, 0.0, .5, 1.0, 7.0, -1.0):
                    b.tel = T(state=st, detection=d, progress=p, catches=10**9, lost=10**9, fps=1e9, message="")
                    try: app._tick_ui()
                    except Exception as e: err.add((repr(e), st.name, str(p)))
        check(f"odd telemetry {th}", not err, sorted(err)[:3])
    app.catch_times = [time.time() - i for i in range(5000)]; app.draw_spark(); app.ui["theme"] = fm.DEFAULT_THEME; b.run = False; kill(app)

@test
def soak():
    import tracemalloc
    from autofisch.detector import DetectionResult as D
    app = mk(ui={"theme": "Furry"}); b = stub(app); app.pages["Log"]; b.run = True; app.started_at = time.time(); ti = [0]; real = app._tick_ui; bad = []
    def tk_():
        ti[0] += 1; i = ti[0]; b.tel.state = fm.BotState.REELING if i % 60 < 40 else fm.BotState.WAITING; b.tel.catches = i // 60; b.tel.message = "m"
        x = (i % 50) / 50; b.tel.detection = D(bar_detected=True, fish_detected=True, fish_x=x, bar_left=max(0, x - .1), bar_right=min(1, x + .1)); b.tel.progress = x
        try: real()
        except Exception as e: bad.append(repr(e))
    app._tick_ui = tk_
    def snap(): gc.collect(); return (len(app.viz.find_all()), len(app.root.tk.splitlist(app.root.tk.call("after", "info"))), len(app.root._tclCommands or []), len(app.root.tk.splitlist(app.root.tk.call("image", "names"))))
    tracemalloc.start(); pump(app, 5); a = snap(); m0 = tracemalloc.get_traced_memory()[0]; pump(app, float(os.environ.get("SOAK", 40))); z = snap(); m1 = tracemalloc.get_traced_memory()[0]; tracemalloc.stop()
    print("  soak:", ti[0], "ticks", a, "->", z, f"mem {(m1 - m0) / 1024:+.0f} KB")
    check("soak no exception", not bad, bad[:2]); check("soak no growth", z[0] < a[0] + 60 and z[1] <= a[1] + 5 and z[2] <= a[2] + 12 and z[3] <= a[3] + 3 and m1 - m0 < 1.5e6, (a, z, m1 - m0))
    for i in range(1500): app.log(f"line {i}")
    n = int(app.logbox.index("end").split(".")[0]); check("log box stays bounded", n < 700, f"{n} lines")
    b.run = False; app._tick_ui = real; app.ui["theme"] = fm.DEFAULT_THEME; kill(app)

@test
def no_error_popups():
    """Tk opens a modal 'Application Error' window for every Tcl background error (needs no crash)."""
    app = mk(); stub(app); pump(app, 1); hit = {}
    def step(n, f):
        BG.clear(); f(); pump(app, 1.2)
        if BG: hit.setdefault(n, []).append(BG[0].split('"')[1].lstrip("0123456789"))
    def rod(lab):
        app.rod_sel.open(); pump(app, 1); app.rod_sel.choose(lab)
    def appr():
        app.open_appraise(); pump(app, 1); w = app.appr_win; w.tk.call(w.protocol("WM_DELETE_WINDOW"))
    def appr_theme():
        app.open_appraise(); pump(app, 1); app.set_theme("Dracula")
    for i in range(3):
        step("pick a rod", lambda: rod("Kraken Rod")); step("switch theme", lambda: app.set_theme(("Nord", "Furry", "Dracula")[i])); step("close Auto Appraise", appr)
    step("switch theme with Auto Appraise open", appr_theme)
    check("no Application Error window", not hit, hit); kill(app)

@test
def close_running():
    app = mk(); app.cfg.auto_equip = False; e = app.bot; app.start(); pump(app, 4, lambda: e.is_running); pump(app, .8); th = e._thread; t = time.time(); SAFETY.events.clear(); app.close()
    check("close while running stops the engine", not th.is_alive() and time.time() - t < 3 and not e._mouse_is_down); time.sleep(.3); n = len(SAFETY.events); time.sleep(.5); check("no input after close", len(SAFETY.events) == n)
    others = [t.name for t in threading.enumerate() if not t.daemon and t is not threading.main_thread()]; check("nothing keeps the process alive", not others, others)

# ================================================================ 9 appraise
@test
def appraise():
    app = mk(); b = stub(app); n0 = len(ERRS); B = fm.ctk.CTkButton; clicks = []
    appr_mod.move_and_click = lambda x, y: clicks.append((x, y)); appr_mod.ensure_roblox_cast_ready = lambda r: True; appr_mod.is_roblox_foreground = lambda *a: True
    app.open_appraise(); w = app.appr_win; app.open_appraise(); check("opened twice = one window", app.appr_win is w); pump(app, .4)
    st = [x for x in walk(w) if isinstance(x, B) and "Start appraising" in x.cget("text")][0]
    st.invoke(); check("needs a point", app.appraiser is None and any("Set the Appraise" in t for t in texts(w)))
    sets = [x for x in walk(w) if isinstance(x, B) and x.cget("text") == "Set"]; sets[0].invoke(); pump(app, 3.6, lambda: "appraise" in app.ui["appraise"] and "appraise" in disk()[1].get("appraise", {}))
    check("point saved", app.ui["appraise"].get("appraise") == [.5, .5], app.ui["appraise"])
    fm.get_cursor_pos = lambda: (9999, 9999); sets[1].invoke(); pump(app, 3.6, lambda: "not on Roblox" in texts(w)); check("off-window point refused", "confirm" not in app.ui["appraise"]); fm.get_cursor_pos = lambda: (640, 360)
    ents = [x for x in walk(w) if isinstance(x, fm.ctk.CTkEntry)]
    for c, d in (("x", "1"), ("", ""), ("3", "zz"), ("5", "nan"), ("5", "inf")):
        settext(ents[0], c); settext(ents[1], d); st.invoke(); ok = app.appraiser is None; pump(app, .1); check(f"count {c!r} delay {d!r} refused", ok)
        if not ok: app.appraiser.stop(); pump(app, 1.2, lambda: not app.appraiser.running); app.appraiser = None
    settext(ents[0], "2"); settext(ents[1], "0.8"); st.invoke(); pump(app, 5, lambda: app.appraiser and not app.appraiser.running); pump(app, .5)
    check("2 appraisals = 2 clicks", len(clicks) == 2 and app.appraiser.done == 2, clicks); check("button back to Start", "Start" in st.cget("text")); check("logged", "done (2 appraised)" in logtxt(app))
    settext(ents[0], "50"); st.invoke(); pump(app, .5); FakeKeys.q = [fm.VK_F7]; pump(app, 1.5); check("F7 stops appraise", not app.appraiser.running)
    # both macros must never click at the same time
    st.invoke(); pump(app, .4); app.start(); pump(app, 2.8); check("fishing and appraise never run together (start)", not (b.run and app.appraiser.running)); app.stop(); app.appraiser.stop(); pump(app, 1)
    app.start(); st.invoke(); pump(app, 2.8); check("fishing and appraise never run together (countdown)", not (b.run and app.appraiser.running)); app.stop(); app.appraiser.stop(); pump(app, 1)
    st.invoke(); pump(app, .4); a = app.appraiser; w.protocol("WM_DELETE_WINDOW"); w.tk.call(w.protocol("WM_DELETE_WINDOW")); pump(app, 1.3)
    check("closing the window stops it", not a.running and app.appr_win is None); app.open_appraise(); check("opens again", app.appr_win is not None and app.appr_win is not w)
    app.set_theme("Nord"); pump(app, .3); app.open_appraise(); check("opens after theme switch", app.appr_win is not None and app.appr_win.winfo_exists()); pump(app, .4)
    check("no callback errors in appraise", len(ERRS) == n0, ERRS[n0:]); kill(app)

# ---------------------------------------------------------------- run
def run(names):
    for t in TESTS:
        if t.__name__ not in names: continue
        print("==", t.__name__, flush=True); t1 = time.time(); e0 = len(ERRS); RECT[0] = (0, 0, 1280, 720); FAKE_STATE[0] = None
        try: t()
        except Exception: check(t.__name__ + " crashed", False, traceback.format_exc()[-900:]); print(traceback.format_exc())
        print(f"   {time.time() - t1:.1f} s" + (f"  callback errors: {len(ERRS) - e0}" if len(ERRS) > e0 else ""), flush=True)
        for e in ERRS[e0:][:3]: print("   ", e[-300:])
    bad = [r for r in RES if not r[1]]
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"RESULT {len(RES) - len(bad)} passed, {len(bad)} failed", flush=True)
    os._exit(1 if bad else 0)

if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        import faulthandler; faulthandler.dump_traceback_later(90, repeat=True, file=open(os.environ["FH"], "a") if os.environ.get("FH") else sys.__stdout__)
        run(sys.argv[2:])
    import subprocess
    flt = sys.argv[1:]; t0 = time.time(); shutil.rmtree(TMP, ignore_errors=True)
    todo = [t.__name__ for t in TESTS if not flt or any(f in t.__name__ for f in flt)]
    slow = ["broken_ui_file", "broken_engine_file", "soak", "themes_pages", "export_import", "webhook", "no_error_popups", "controls_persist"]
    todo.sort(key=lambda n: slow.index(n) if n in slow else 99)
    rc = 0; ok = 0; live = []; bad = []
    while todo or live:
        while todo and len(live) < 3:                       # each test gets its own process
            n = todo.pop(0); f = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
            live.append((n, f, subprocess.Popen([sys.executable, __file__, "--worker", n], stdout=f, stderr=subprocess.DEVNULL), time.time()))
        for it in list(live):
            n, f, p, t1 = it
            if p.poll() is None and time.time() - t1 > 200: p.kill(); p.wait(); bad.append(n + ": timed out")
            if p.poll() is None: continue
            live.remove(it); f.seek(0); out = f.read(); print(out, end="", flush=True)
            r = [l for l in out.splitlines() if l.startswith("RESULT")]
            if not r: bad.append(f"{n}: died, exit code {p.returncode}")
            else: ok += int(r[0].split()[1])
            bad += [l.strip() for l in out.splitlines() if l.startswith("  FAIL")]
        time.sleep(.1)
    print(f"\n{ok} passed, {len(bad)} failed in {time.time() - t0:.0f} s  (root {ROOT})")
    for b in bad: print("  ", b[:220])
    sys.exit(1 if bad else 0)
