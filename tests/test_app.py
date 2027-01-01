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
import autofisch.sounds as _snd; SAID = []; _snd._speak = SAID.append      # tests are silent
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
    def __init__(s, codes): FakeKeys.codes = tuple(codes)
    def set_keys(s, codes): FakeKeys.codes = tuple(codes); FakeKeys.q = []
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

@test
def auto_angler_tab():
    app = mk(); app.show("Angler"); made = []
    class Fake:
        def __init__(s, n, special, log): s.count, s.special, s.done, s.message, s.running, s.missing, s._stop = n, special, 0, "Talking", False, False, threading.Event(); made.append(s)
        def start(s): s.running = True
        def stop(s): s.running = False
    old, fm.AutoAngler = fm.AutoAngler, Fake
    try:
        app.toggle_angler("abc"); check("count must be a number", not made and "number" in app.angler_lbl.cget("text"))
        app.toggle_angler("3"); check("starts", made[0].running and made[0].count == 3 and made[0].special is False)
        app.toggle_angler("3"); check("same button stops", len(made) == 1 and not made[0].running)
        app.show("Home"); app.toggle_angler("1"); made[-1].running, made[-1].missing = False, True; app._angler_tick(app.angler_btn, app.angler_lbl)
        check("shows why it ended", app.page == "Angler" and app.angler_lbl.cget("text_color") == fm.C["amber"]); del made[1]
        app.toggle_angler("0"); app.start(); check("fishing stops the angler", not made[1].running); app.stop()
        app.set_theme("Nord"); app.show("Angler"); check("survives a theme change", app.page == "Angler" and app.angler_btn.winfo_exists())
    finally:
        fm.AutoAngler = old

# ================================================================ 1 themes
@test
def themes_pages():
    app = mk()
    n0 = len(ERRS); low = []
    for name in fm.THEMES:
        app.ui["theme"] = name; app.rebuild()
        for p in fm.PAGES:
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
    app.ui["theme"] = fm.DEFAULT_THEME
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
def rod_of_the_types_full_name():
    """"depths" alone also finds other rods, so these type the whole name, old settings included."""
    old = {"rod:depths": "depths", "rod:eternal_king": "eternal king", "rod:forgotten_fang": "forgotten fang"}
    for ui in ({}, {"equip_names": dict(old)}):
        app = mk(ui=ui); stub(app)
        for lab in ("Rod of the Depths", "Rod of the Eternal King", "Rod of the Forgotten Fang"):
            app.rod_sel.choose(lab)
            check(f"{lab} full name", app.cfg.equip_rod == app.equip_var.get() == lab.lower(), app.cfg.equip_rod)
        app.equip_var.set("my own"); app.rod_sel.choose("Kraken Rod"); app.rod_sel.choose("Rod of the Forgotten Fang")
        check("typed by hand is kept", app.cfg.equip_rod == "my own", app.cfg.equip_rod); kill(app)

@test
def pages_stay_laid_out():
    """Switching pages only moves them into view: exactly one is on the stage, at the stage's size."""
    app = mk(); stub(app); names = list(app.pages)
    def seen():
        app.root.update(); s = app.stage
        return [n for n in names if (f := dict.__getitem__(app.pages, n)).winfo_manager() and f.winfo_x() < s.winfo_width()]
    def fits(): p, s = app.pages[app.page], app.stage; return (p.winfo_x(), p.winfo_y(), p.winfo_width(), p.winfo_height()) == (0, 0, s.winfo_width(), s.winfo_height())
    for size in ("1000x780", "1240x860", "960x740"):
        app.root.geometry(size); app.root.update()
        for n in names + names[::-1]:
            app.show(n); check(f"only {n} is seen at {size}", seen() == [n] and fits(), (seen(), fits()))
    app.show("Tuning"); app.set_theme("Furry"); pump(app, .3)
    check("same page after a theme change", seen() == ["Tuning"] and fits(), seen())
    app.show("Tuning"); check("showing the open page again keeps it", seen() == ["Tuning"], seen()); kill(app)

@test
def pages_on_demand():
    """Pages are built when first needed; everything must work before and after that."""
    app = mk(); stub(app); n0 = len(ERRS)
    check("only Home is built at start", set(app.pages.todo) == set(fm.PAGES) - {"Home"}, app.pages.todo)
    app.log("Catch #1"); app._tick_ui(); app.set_style("Aggressive (fast fish)"); app.set_rod("Kraken Rod"); app.run_setup_check()
    T = app.pages["Tuning"]; check("Tuning shows what was set earlier", abs(app.sliders["kp"][0].get() - app.cfg.kp) < .06 and abs(app.sliders["wait_timeout_sec"][0].get() - app.cfg.wait_timeout_sec) < 1)
    app.show("Log"); check("earlier log lines are there", "Catch #1" in app.logbox.get("1.0", "end"))
    app._tick_ui(); check("Roblox check filled in", "Roblox window" in app.check_lbl.cget("text"), app.check_lbl.cget("text"))
    app.bot.run = True; app.rebuild(); pump(app, 1); check("not built ahead while fishing", "Tuning" in app.pages.todo, app.pages.todo)
    app.bot.run = False; pump(app, 10, lambda: not app.pages.todo); check("built ahead when idle", not app.pages.todo, app.pages.todo)
    check("no errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def theme_switch_cleans_up():
    """Old widgets are deleted bit by bit after a switch; switching again meanwhile must be fine."""
    app = mk(); stub(app); pump(app, 2, lambda: not app.pages.todo); n0 = len(ERRS)
    count = lambda: sum(1 for _ in walk(app.root))
    tops = lambda: len(app.root.winfo_children())
    app.set_theme("Nord"); pump(app, 25, lambda: tops() == 3 and not app.pages.todo); base = count(); check("old widgets are gone", tops() == 3, app.root.winfo_children())
    for name in ("Dracula", "Nord", "Furry", "Nord", "Tokyo Night", "Dracula", "Nord"):
        app.set_theme(name); pump(app, .15)
    pump(app, 30, lambda: tops() == 3 and not app.pages.todo)
    check("quick switching leaves nothing behind", tops() == 3 and count() == base, (tops(), count(), base))
    app.set_theme("Dracula"); pump(app, .12); kill(app); check("no errors, also when closing right after", len(ERRS) == n0, ERRS[n0:])

SW = {"Auto-equip rod": "auto_equip", "Perfect cast": "perfect_cast", "Low-end PC mode": "low_perf",
      "Anti-perfect catch": "avoid_perfect_catch", "Pause when you leave Roblox": "pause_when_unfocused",
      "Lower Roblox graphics on start": "lower_graphics",
      "Zoom the camera in on start": "zoom_in_start", "Halibut Harpoon: chase the (!) harpoons": "halibut_auto_crit"}
TSW = {"Use another item on a timer": "timed_item", "Auto-Aurora": "totem_auto", "Auto-Totem": "totem_sundial"}
USW = {"Update by itself": "auto_update", "Status strip over the game": "strip", "Button sounds": "sounds", "Attach a screenshot": "webhook_shot", "Keep this window on top": "topmost", "Save debug snapshots": "debug",
       "Webhook alert if Roblox closes": "webhook_crash"}
SL = {"wait_timeout_sec": (4, 60), "max_catches": (0, 500), "perfect_cast_target": (.8, .99), "kp": (.8, 6), "kd": (.05, 1.2),
      "fish_vel_weight": (0, 1.2), "unstick_after": (0, 10), "session_minutes": (0, 480), "timed_item_every_min": (1, 60), "totem_max": (1, 20), "recharge_max": (1, 30), "recharge_target": (10, 100)}

@test
def controls_persist():
    app = mk(); stub(app); tp = app.pages["Tuning"]; to = app.pages["Totems"]; n0 = len(ERRS)
    for lab, attr in {**SW, **TSW}.items():
        w = ctl(to if lab in TSW else tp, lab, fm.ctk.CTkSwitch); a = getattr(app.cfg, attr); w.toggle(); b = getattr(app.cfg, attr)
        check(f"switch {lab}", b == (not a) and disk()[0][attr] == b, (a, b))
        check(f"reload {attr}", getattr(fm.load_engine_config(), attr) == b)
    for lab, key in USW.items():
        w = ctl(app.pages["Setup"] if key == "auto_update" else tp, lab, fm.ctk.CTkSwitch); a = app.ui.get(key, key != "auto_update"); w.toggle()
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
    for lab, key in (("Auto-Aurora", "totem_aurora_key"), ("Auto-Totem", "totem_sundial_key"), ("Enchant Relics are in slot", "recharge_key"), ("Use another item on a timer", "timed_item_key")):
        e = ctl(to, lab, fm.ctk.CTkSegmentedButton)
        for t in "3975":
            e._buttons_dict[t].invoke(); check(f"{lab} {t}", disk()[0][key] == t == getattr(app.cfg, key) and e.get() == t and e._buttons_dict[t].cget("text_color") == fm.C["accent_t"])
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
    src = {n: (ROOT / "autofisch" / f"{n}.py").read_text("utf-8") for n in ("engine", "state_machine", "controller", "totems", "sovereign")}
    for a in list(SW.values()) + list(TSW.values()) + ["totem_sundial_key", "totem_aurora_key"] + [k for k in SL if not k.startswith("recharge")] + ["timed_item_key", "auto_shake_mode", "cast_hold_sec", "recast_delay_sec", "post_cast_delay_sec", "reel_end_grace_sec", "equip_rod"]:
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
    app = mk(ui={"topmost": True, "top_off": True}); b = stub(app); n0 = len(ERRS)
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
    app = mk(ui={"topmost": True, "top_off": True, "webhook_url": "https://discord.com/api/webhooks/1/SECRET"}); b = stub(app); sent = []
    app.send_webhook = lambda t, force=False: sent.append(t)
    app.start(); pump(app, 4, lambda: b.run); pump(app, .2)
    b.tel.catches = 5; pump(app, .2); b.tel.message = "Done - 5 catches"; b.run = False; b.tel.state = fm.BotState.STOPPED; pump(app, .4)
    check("idle after self-finish", app.pill.cget("text") == "Ready to fish" and not app.hud_on and "Start" in app.main_btn.cget("text"))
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
                app.open_appraise()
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
    for th in ("Fisch Cyan", "Night Shift (Security Cam)", "Furry", "Retro Handheld (Pixel RPG)", "Lantern Lake", "Vaporwave"):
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
        app.open_appraise(); pump(app, 1); app.show("Home")
    def appr_theme():
        app.open_appraise(); pump(app, 1); app.set_theme("Dracula")
    for i in range(3):
        step("pick a rod", lambda: rod("Kraken Rod")); step("switch theme", lambda: app.set_theme(("Nord", "Furry", "Dracula")[i])); step("open and leave Auto Appraise", appr)
    step("switch theme with Auto Appraise open", appr_theme)
    check("no Application Error window", not hit, hit); kill(app)

@test
def close_running():
    app = mk(); app.cfg.auto_equip = False; e = app.bot; app.start(); pump(app, 4, lambda: e.is_running); pump(app, .8); th = e._thread; t = time.time(); SAFETY.events.clear(); app.close()
    check("close while running stops the engine", not th.is_alive() and time.time() - t < 3 and not e._mouse_is_down); time.sleep(.3); n = len(SAFETY.events); time.sleep(.5); check("no input after close", len(SAFETY.events) == n)
    others = [t.name for t in threading.enumerate() if not t.daemon and t is not threading.main_thread()]; check("nothing keeps the process alive", not others, others)

# ================================================================ 9 appraise
@test
def mutation_picker():
    app = mk(raw_ui=json.dumps({"theme": "Nord", "appraise": {"count": 3, "delay": .8, "appraise": [.5, .5], "wanted": ["Abyssal", "nonsense", 7]}}).encode())
    n0 = len(ERRS); stub(app); B = fm.ctk.CTkButton; pump(app, .5); made = []
    class Fake:
        def __init__(s, *a, **k): s.done, s.count, s.running, s.last_seen = 0, a[3], False, "Hexed Cod"; made.append(k)
        def start(s): pass
        def stop(s): pass
    real, fm.AutoAppraiser = fm.AutoAppraiser, Fake
    try:
        app.open_appraise(); w = app.pages["Auto Appraise"]; pump(app, .5); ck = app.appr_checks
        names = lambda: [ck.itemcget(i, "text") for i in ck.find_all() if ck.type(i) == "text"]
        def click(n):
            i = [m for m, _ in ck.items_].index(n); ck._press(types.SimpleNamespace(x=(i % ck.cols + .3) * ck.cw, y=(i // ck.cols + .5) * ck.rh)); pump(app, .1)
        check("unknown names dropped", app.ui["appraise"]["wanted"] == ["Abyssal"], app.ui["appraise"])
        for tab, g in (("All year", fm.MUTATIONS), ("Shiny and size", fm.ATTRIBUTES), ("Events", fm.EVENT_MUTATIONS)):
            app.appr_tab(tab); pump(app, .2); check(f"all shown: {tab}", all(n in names() for n, _ in g), names())
        marks = lambda: len([i for i in ck.find_all() if ck.type(i) == "line"])
        app.appr_tab("All year"); pump(app, .2); check("tick only at the picked one", marks() == 1, marks())
        click("Hexed"); check("tick drawn", marks() == 2, marks()); click("Abyssal"); app.appr_tab("Shiny and size"); click("Shiny")
        check("click = on / off", app.ui["appraise"]["wanted"] == ["Hexed", "Shiny"] and "2 picked" in texts(w), app.ui["appraise"])
        ck._press(types.SimpleNamespace(x=5, y=9999)); check("a click below does nothing", len(app.ui["appraise"]["wanted"]) == 2)
        [x for x in walk(w) if isinstance(x, B) and "Start appraising" in x.cget("text")][0].invoke(); pump(app, .5)
        check("picks reach the appraiser", list(made[-1]["wanted"]) == ["Hexed", "Shiny"], made)
        check("shows what it reads", any("Hexed Cod" in t for t in texts(w)), texts(w))
        [x for x in walk(w) if isinstance(x, B) and x.cget("text") == "Clear all"][-1].invoke()
        check("clear", app.ui["appraise"]["wanted"] == [], app.ui["appraise"])
    finally: fm.AutoAppraiser = real
    check("no callback errors in the picker", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def reel_and_cast_switches_and_solid_window():
    app = mk(); n0 = len(ERRS); check("spam click by default", app.cfg.reel_clicks == "spam")
    app.set_smooth(False); app.save(); check("spam saved", json.loads(fm.SETTINGS.read_text())["reel_clicks"] == "spam")
    app.set_smooth(True); check("smooth can be picked in Tuning", app.cfg.reel_clicks == "smooth"); pump(app, .5)
    sw = lambda n: [x for x in walk(app.pages["Home"]) if isinstance(x, fm.ctk.CTkSwitch) and x.cget("text") == n][0]
    c = app.cfg; c.perfect_cast = True; app.sync_switches(); sw("Quick cast").toggle()
    check("quick cast turns perfect cast off", c.quick_cast and not c.perfect_cast and not sw("Perfect cast").get() and sw("Quick cast").get())
    sw("Perfect cast").toggle(); check("and the other way round", c.perfect_cast and not c.quick_cast and not sw("Quick cast").get())
    sw("Smooth reeling").toggle(); check("smooth switch on Home", c.reel_clicks == "spam" and not sw("Smooth reeling").get(), c.reel_clicks)
    seen = []; real = app.root.update_idletasks; app.root.update_idletasks = lambda: (seen.append(float(app.root.attributes("-alpha"))), real())
    for _ in range(3): app.root.attributes("-alpha", 0.0); app.root.event_generate("<Map>"); pump(app, .2)      # brought back from the taskbar
    del app.root.update_idletasks
    check("see-through while it is painted", len(seen) >= 3 and seen[0] == 0.0, seen); check("solid afterwards", float(app.root.attributes("-alpha")) == 1.0)
    check("no callback errors on restore", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def keybinds():
    from types import SimpleNamespace as NS
    app = mk(raw_ui=json.dumps({"theme": "Nord", "appraise": {"count": 3, "delay": .8, "appraise": [.5, .5], "confirm": [.1, .1], "watch": [.2, .2]}}).encode()); b = stub(app); n0 = len(ERRS)
    check("usual keys", app.ui["keys"] == {"run": 0x75, "stop": 0x76, "appraise": 0x77, "angler": 0}, app.ui["keys"]); check("poller has them", FakeKeys.codes == (0x75, 0x76, 0x77), FakeKeys.codes)
    check("confirm kept, old watch dropped", set(app.ui["appraise"]) == {"count", "delay", "appraise", "confirm"}, app.ui["appraise"])
    made = []
    class Fake:
        running = False; done = 0; count = 3; last_seen = ""
        def __init__(s, *a, **k): made.append(s); s.a = a
        def start(s): s.running = True
        def stop(s): s.running = False
    real, fm.AutoAppraiser = fm.AutoAppraiser, Fake
    try:
        press = lambda vk, t=.4: (FakeKeys.q.append(vk), pump(app, t))
        press(fm.VK_F8); check("F8 starts the appraiser", made and made[-1].running and not b.run); check("confirm spot handed over, no watch spot", made[-1].a[1:3] == ((.1, .1), None), made[-1].a)
        press(fm.VK_F6); check("F6 leaves the appraiser alone", made[-1].running and not app.starting and not b.run)
        press(fm.VK_F8); check("F8 stops it", not made[-1].running and len(made) == 1)
        press(fm.VK_F8); press(fm.VK_F7); check("F7 stops it too", len(made) == 2 and not made[-1].running)
        t = " ".join(texts(app.pages["Auto Appraise"])); check("window: confirm button, no watch spot, names the key", "Yes / confirm button" in t and "Watch" not in t and "F8" in app.appr_btn.cget("text"), t[:300])
        app.show("Keybinds"); pump(app, .5); ev = lambda vk: app._key_pressed(NS(keycode=vk))
        app.ask_key("run"); press(fm.VK_F6, .2); check("no start while a key is picked", not app.starting)
        ev(0x45); check("letters refused", app.ui["keys"]["run"] == 0x75 and "can't be used" in app.key_lbl.cget("text"))
        ev(0x79); check("F10 refused", app.ui["keys"]["run"] == 0x75)
        ev(0x77); check("a used key is refused", app.ui["keys"]["run"] == 0x75 and "already used" in app.key_lbl.cget("text"))
        ev(0x1B); check("Esc cancels", app._key_wait is None and app.ui["keys"]["run"] == 0x75)
        app.ask_key("run"); ev(0x72); pump(app, 1); check("changed and saved", app.ui["keys"]["run"] == 0x72 and disk()[1]["keys"]["run"] == 0x72 and 0x72 in FakeKeys.codes and 0x75 not in FakeKeys.codes, FakeKeys.codes)
        app.show("Home"); pump(app, .4); check("shown on the button", "F3" in app.main_btn.cget("text"), app.main_btn.cget("text"))
        press(fm.VK_F6); check("the old key does nothing", not app.starting); press(0x72); check("the new one starts", bool(app.starting)); press(fm.VK_F7); check("F7 cancels", not app.starting)
        app.set_key("appraise", 0); pump(app, 1); n = len(made); press(fm.VK_F8); check("cleared key does nothing", len(made) == n)
        app.show("Keybinds"); pump(app, .3); app.ask_key("stop"); app.show("Home"); pump(app, .3); check("leaving the page ends the picking", app._key_wait is None)
        check("no callback errors", len(ERRS) == n0, ERRS[n0:])
    finally: fm.AutoAppraiser = real
    kill(app)
    for raw in ({"run": 0x75, "stop": 0x75}, {"stop": 0}, {"run": "F6"}, {"run": 0x41}, 5):
        k = fm.clean_ui({"theme": "Nord", "keys": raw})["keys"] if raw != 5 else fm.clean_ui({"keys": 5})["keys"]
        check(f"bad keys {raw} fixed", k["stop"] == 0x76 and k["run"] == 0x75, k)

@test
def appraise():
    app = mk(); b = stub(app); n0 = len(ERRS); B = fm.ctk.CTkButton; clicks = []
    appr_mod.move_and_click = lambda x, y: clicks.append((x, y)); appr_mod.ensure_roblox_cast_ready = lambda r: True; appr_mod.is_roblox_foreground = lambda *a: True
    app.open_appraise(); w = app.pages["Auto Appraise"]; pump(app, .4)
    st = [x for x in walk(w) if isinstance(x, B) and "Start appraising" in x.cget("text")][0]
    st.invoke(); check("needs a point", app.appraiser is None and (pump(app, .5) or True) and any("Set the Appraise" in t for t in texts(w)))
    sets = [x for x in walk(w) if isinstance(x, B) and x.cget("text") == "Set"]; sets[0].invoke(); pump(app, 3.6, lambda: "appraise" in app.ui["appraise"] and "appraise" in disk()[1].get("appraise", {}))
    check("point saved", app.ui["appraise"].get("appraise") == [.5, .5], app.ui["appraise"])
    fm.get_cursor_pos = lambda: (9999, 9999); sets[0].invoke(); pump(app, 3.6, lambda: "not on Roblox" in texts(w)); check("off-window point refused", len(sets) == 2 and app.ui["appraise"]["appraise"] == [.5, .5]); fm.get_cursor_pos = lambda: (640, 360)
    sets[1].invoke(); pump(app, 3.6, lambda: "confirm" in app.ui["appraise"] and "confirm" in disk()[1].get("appraise", {})); check("Yes / confirm spot picked and saved", app.ui["appraise"].get("confirm") == [.5, .5] and disk()[1]["appraise"].get("confirm") == [.5, .5], app.ui["appraise"]); app.ui["appraise"].pop("confirm", None)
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
    st.invoke(); pump(app, .4); a = app.appraiser; app.show("Home"); app.set_theme("Nord"); pump(app, .6)
    check("goes on after a page and theme change", a.running); app.open_appraise(); w = app.pages["Auto Appraise"]; pump(app, .6)
    st = [x for x in walk(w) if isinstance(x, B) and "Stop" in x.cget("text")]; check("the new page can stop it", len(st) == 1); st[0].invoke(); pump(app, 1.3); check("stopped", not a.running)
    check("no callback errors in appraise", len(ERRS) == n0, ERRS[n0:]); kill(app)

# ---------------------------------------------------------------- run
@test
def any_rod_needs_a_name():
    app = mk(); b = stub(app); n0 = len(ERRS); pump(app, .3)
    check("starts empty", app.cfg.equip_rod == app.equip_var.get() == "", app.cfg.equip_rod)
    hint = lambda: (bool(app.equip_ph.winfo_manager()), "Type your rod" in app.equip_lab.cget("text"), app.equip_ent.cget("border_color") == fm.C["accent"])
    check("hint, text and frame", hint() == (True, True, True), hint())
    app.set_auto_equip(True); app.show("Log"); app.start(); check("does not start without a name", not app.starting and not app._equip_pending and app.page == "Home" and "Type your rod" in logtxt(app))
    app.equip_var.set("kraken"); pump(app, .2); check("hint goes away", hint() == (False, False, False), hint())
    app.rod_sel.choose("Zeus Rod"); pump(app, .2); check("presets need none", app.cfg.equip_rod and not hint()[0]); app.rod_sel.choose("Auto / any rod (recommended)"); pump(app, .2); check("own name kept", app.cfg.equip_rod == "kraken")
    app.equip_var.set(""); app.set_auto_equip(False); pump(app, .2); app.start(); check("without Auto-equip it starts", bool(app.starting)); app.stop()
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)
    J = json.dumps
    app = mk(raw_ui=J({"equip_names": {"auto": "no-life"}}).encode(), raw_cfg=J({"auto_equip": False, "equip_rod": "no-life"}).encode()); check("the old made-up name goes", app.cfg.equip_rod == "", app.cfg.equip_rod); kill(app)
    app = mk(raw_ui=J({"equip_names": {"auto": "my rod"}}).encode(), raw_cfg=J({"equip_rod": "my rod"}).encode()); check("a typed name stays", app.cfg.equip_rod == "my rod", app.cfg.equip_rod); kill(app)

@test
def totem_page():
    import autofisch.totems as tt
    from types import SimpleNamespace as NS
    app = mk(); b = stub(app); n0 = len(ERRS); w = app.root; [w.tk.call("wm", *q) for q in (("overrideredirect", w._w, 1), ("geometry", w._w, "1040x800-6000-6000"), ("deiconify", w._w))]; app.show("Totems"); pump(app, .5); title = lambda: app.totem_title.cget("text"); words = lambda: [app.night.itemcget(i, "text") for i in app.night.find_all() if app.night.type(i) == "text"]
    check("off", title() == "Totems are off" and "Turn on" in app.totem_btn.cget("text"), title()); app.totem_btn.invoke(); pump(app, .2)
    check("on", app.cfg.totem_auto and disk()[0]["totem_auto"] and "Turn off" in app.totem_btn.cget("text") and ctl(app.pages["Totems"], "Auto-Aurora", fm.ctk.CTkSwitch).get() == 1); check("asks for the slot", title() == "Which slot?")
    app.cfg.totem_aurora_key, app.cfg.totem_sundial_key = "6", "5"; pump(app, .2); check("ready", title() == "Ready for tonight" and "Day" in words() and "Day seen" not in words(), (words(), app.night.winfo_width(), app.night.winfo_height(), app._night_key))
    b.run = True; b.totems = tt.TotemRunner(app.cfg); pump(app, .2); check("looking", title() == "Looking at the sky", title())
    q = b.totems; q.seen, q.seen_at = tt.Look("night", True), time.time() - 12
    for k in ("day", "day", "sundial", "night", "night", "aurora"): q._tell(k)
    pump(app, .2); check("whole night", title() == "It's night, Aurora totem used" and "10 seconds ago" in app.totem_lbl.cget("text") and all(x in words() for x in ("Day seen", "Sundial used", "Night seen", "Aurora used")) and [k for k, _ in q.story] == ["day", "sundial", "night", "aurora"], (title(), words()))
    q._tell("night"); check("the same night goes on", len(q.story) == 4); q._tell("day"); check("a new day", [k for k, _ in q.story] == ["day"])
    q.planner.stop("no totems left"); pump(app, .2); check("says why it stopped", title() == "Totems stopped" and "No totems left" in app.totem_lbl.cget("text")); b.run = False
    app.set_theme("Nord"); pump(app, .5); app.show("Totems"); pump(app, .3); check("fine after a theme change", title() == "Ready for tonight" and len(words()) >= 4)
    logo = [w for w in walk(next(x for x in walk(app.root) if x is app.nav["Home"]).master.master) if isinstance(w, fm.ctk.CTkLabel) and w.cget("text") == "Dexterity"]; check("a logo", len(logo) == 1, len(logo)); w.tk.call("wm", "deiconify", w._w); pump(app, .6); logo[0]._label.event_generate("<Button-1>", x=5, y=5); pump(app, .5); check("the logo goes home", app.page == "Home", app.page)
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def escape_closes_a_list():
    app = mk(); n0 = len(ERRS); app.show("Home"); pump(app, .3)
    sel = app.rod_sel
    sel.open(); pump(app, .2); check("open", sel.popup is not None); check("bound", sel._binde in app.root.bind("<Escape>")); app.root.tk.call(sel._binde, *["0"] * (len(app.root._subst_format) - 5), str(app.root), "2", "0", "0", "0"); pump(app, .2); check("closed by Escape", sel.popup is None)
    sel.open(); pump(app, .2); check("opens again", sel.popup is not None); sel.close(); check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def recharge():
    import autofisch.sovereign as sv
    app = mk(); b = stub(app); n0 = len(ERRS); made = []; app.show("Totems"); pump(app, .3)
    class Fake:
        def __init__(s, slot, most, target, log): s.a = (slot, most, target); s.done, s.message, s.running, s._stop = 0, "Reading", False, threading.Event(); made.append(s)
        def start(s): s.running = True
        def stop(s): s.running = False; s._stop.set()
    real, sv.Recharger = sv.Recharger, Fake
    try:
        app.cfg.recharge_key, app.cfg.recharge_max, app.cfg.recharge_target = "4", 7, 90
        app.charge_btn.invoke(); pump(app, .3); check("starts with the settings", made[0].running and made[0].a == ("4", 7, 90), made[0].a); check("button stops", "Stop" in app.charge_btn.cget("text") and "Reading" in app.charge_lbl.cget("text")); check("counts as busy", app.is_busy())
        FakeKeys.q = [fm.VK_F7]; pump(app, .5); check("F7 stops it", not made[0].running and "Start" in app.charge_btn.cget("text"))
        app.charge_btn.invoke(); app.start(); check("fishing stops it", not made[1].running); app.stop()
        app.charge_btn.invoke(); app.show("Home"); made[2].running, made[2].message = False, "Done, 95% power"; pump(app, .4); check("shows how it ended", app.page == "Totems" and "95%" in app.charge_lbl.cget("text"))
        app.charge_btn.invoke(); app.set_theme("Nord"); pump(app, .5); app.show("Totems"); pump(app, .3); check("the new page can stop it", "Stop" in app.charge_btn.cget("text")); app.charge_btn.invoke(); check("stopped", not made[3].running)
    finally: sv.Recharger = real
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def update_note():
    app = mk(); stub(app); n0 = len(ERRS); u = app.updater; did = []
    u.check = lambda manual=True: did.append("check"); u.install = lambda: did.append("install"); u.restart = lambda: did.append("restart"); app.show("Setup"); pump(app, .2)
    seen = lambda: bool(app.side_note.winfo_manager())
    check("nothing to say: not there", not seen())
    for st, word, btn, act in (("new", "is out", "Update", "install"), ("downloading", "Getting", "", ""), ("unpacking", "Getting", "", ""), ("ready", "ready", "Restart", "restart"), ("error", "didn't work", "Try again", "install")):
        u.version = "9.9.9"; u.state, u.text, u.percent = st, "why", 40; app._show_update()
        check(f"note: {st}", seen() and word in app.up_head.cget("text") and bool(app.up_btn.winfo_manager()) == bool(btn) and (not btn or app.up_btn.cget("text") == btn), app.up_head.cget("text"))
        if btn: app.up_btn.invoke(); check(f"click: {st}", did[-1] == act, did)
    app.set_theme("Furry"); pump(app, .5); check("still there in a new theme", seen() and "didn't work" in app.up_head.cget("text"))
    u.version = ""; u.state = "latest"; app._show_update(); check("gone again", not seen()); check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def opens_without_a_flash():
    app = mk(); stub(app); n0 = len(ERRS); pump(app, 12, lambda: not app.pages.todo); w = app.root; al = [1.0]; st = ["normal"]; seen = []
    w.attributes = lambda *a: al[0] if len(a) == 1 else (al.__setitem__(0, a[1]), seen.append(a[1])); w.state = lambda *a: st[0]
    out = lambda: [n for n in app.pages if app.pages[n] is not app._on_stage and app.pages[n].winfo_manager()]; k = len(out())
    st[0] = "iconic"; w.event_generate("<Unmap>"); pump(app, .5); check("minimised: see-through, other pages out", al[0] == 0 and not out(), (al, out()))
    app.show("Log"); app._pages_away(); st[0] = "normal"; w.event_generate("<Map>"); check("in view once drawn", seen == [0.0, 1.0], seen)
    app.show("Tuning"); pump(app, 4, lambda: len(out()) >= k); check("other pages are back", len(out()) == k and app._on_stage is app.pages["Tuning"], (k, out()))
    seen.clear(); st[0] = "iconic"; w.event_generate("<Unmap>"); st[0] = "normal"; w.event_generate("<Map>"); pump(app, .5); check("back at once: never hidden", 0.0 not in seen and al[0] == 1, seen)
    al[0] = 0.0; w.event_generate("<Unmap>"); w.event_generate("<Map>"); check("hidden and shown quickly while see-through", al[0] == 1)
    al[0] = 0.0; app.tick(); check("not shown too early", al[0] == 0); app._unseen_since -= 5; app.tick(); check("never stays see-through", al[0] == 1)
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def vaporwave():
    app = mk(); stub(app); n0 = len(ERRS); icon = app._icons[0]; app.set_theme("Vaporwave"); pump(app, .5)
    check("the icon follows the theme", app._icons[0] is not icon)
    app.show("Home"); T = fm.BotState; tel = types.SimpleNamespace(state=T.STOPPED, progress=None, holding_mouse=False, detection=types.SimpleNamespace(bar_detected=False, fish_detected=False, bar_left=None, bar_right=None, fish_x=None))
    c = app.viz; c.winfo_width = lambda: 800; c.winfo_height = lambda: 360
    app.draw_vapor(tel, False); R = app._reel; n = len(c.find_all()); y = c.coords(R["grid"][2]); time.sleep(.1); app.draw_vapor(tel, False)
    check("the grid moves", c.coords(R["grid"][2]) != y); check("nothing is drawn twice", len(c.find_all()) == n and app._reel is R)
    app.cfg.low_perf = True; app.draw_vapor(tel, False); y = c.coords(R["grid"][2]); time.sleep(.05); app.draw_vapor(tel, False); check("a low-end PC gets a still picture", c.coords(R["grid"][2]) == y)
    d = tel.detection; tel.state = T.REELING; d.bar_detected = d.fish_detected = True; d.bar_left, d.bar_right, d.fish_x = .4, .6, .5; tel.progress = .5; app.draw_vapor(tel, True)
    a, b = c.coords(R["bar"])[0], c.coords(R["bar"])[2]; f = c.coords(R["mark"])[0]; check("bar and fish are where the game has them", a < f < b and abs(f - 400) < 2 and app.viz_info.cget("text") == "On the fish", (a, f, b))
    d.fish_x = .9; app.draw_vapor(tel, True); check("off the bar", c.coords(R["mark"])[0] > b and app.viz_info.cget("text") == "Chasing it")
    d.bar_left = d.bar_right = None; app.draw_vapor(tel, True); app.set_theme("Still Water"); pump(app, .3); check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def button_sounds():
    from autofisch import sounds as S
    import io, wave
    for v in (False, True):
        for k in S.KINDS:
            w = wave.open(io.BytesIO(S.make(k, v, 1.0))); x = np.frombuffer(w.readframes(w.getnframes()), "<i2"); q = np.abs(np.frombuffer(S.make(k, v, .25)[44:], "<i2")).max()
            check(f"{k} {v}: short, quiet, no crack at the end", len(x) / S.RATE < .9 and np.abs(x).max() < 20000 and q < 5000 and abs(int(x[0])) < 300 and abs(int(x[-1])) < 300, (len(x) / S.RATE, int(np.abs(x).max()), int(q)))
    app = mk(); stub(app); n0 = len(ERRS); got = []; app._player = types.SimpleNamespace(play=lambda k, v, vol: got.append((k, v, vol)))
    ev = lambda w: app._click_sound(types.SimpleNamespace(widget=w)); app.show("Tuning"); pump(app, .5)
    ev(app.nav["Home"]._canvas); check("page button", got.pop() == ("page", False, .25), got)
    ev(app.main_btn._canvas); check("start button", got.pop()[0] == "start")
    sw = ctl(app.pages["Tuning"], "Button sounds", fm.ctk.CTkSwitch); ev(sw._canvas); check("switch", got.pop()[0] == "on")
    ev(app.root); ev("menu"); ev(ctl(app.pages["Tuning"], "Webhook URL", fm.ctk.CTkEntry)._entry); check("window, text box: silent", not got, got)
    app.ui["sounds"] = False; ev(app.main_btn._canvas); check("switched off: silent", not got)
    app.ui["sounds"] = True; app.set_theme("Vaporwave"); pump(app, .5); ev(app.nav["Log"]._canvas); check("own sounds in Vaporwave", got.pop() == ("page", True, .25))
    P = S.Player(speak=lambda b: (_ for _ in ()).throw(OSError("no sound card"))); P.play("tap"); time.sleep(.2); check("no sound card: carries on", P._th.is_alive())
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def version_line():
    app = mk(); stub(app); n0 = len(ERRS); u = app.updater; did = []; u.check = lambda manual=True: did.append(1); v = "v" + fm.VERSION
    def line(st, ver="", **mem):
        u.state, u.version = st, ver; u._mem.clear(); u._mem.update(mem); app._show_update(); return app.ver_lbl.cget("text")
    now = time.time()
    check("never looked: only the version", line("idle") == v, app.ver_lbl.cget("text"))
    check("looked", line("idle", checked=now - 60, version="1.3.1").endswith(("up to date", "test version")))
    check("looked long ago: no claim", line("idle", checked=now - 90000, version="1.3.1") == v)
    check("newer but not offered: no claim", line("idle", checked=now, version="9.9.9") == v)
    check("looking", line("checking").endswith("looking...")); check("no answer", line("error").endswith("couldn't look"))
    for st in ("new", "downloading", "unpacking", "ready", "error"): check(f"newer: {st}", line(st, "9.9.9", checked=now, version="9.9.9").endswith("9.9.9 is out"))
    check("stands out", app.ver_lbl.cget("text_color") == fm.C["accent"])
    for th in list(fm.THEMES):
        app.set_theme(th); pump(app, .15); line("idle", checked=now, version="1.3.1"); app.root.update_idletasks()
        w = app.ver_lbl; room = w.master.winfo_children()[-1].winfo_reqwidth()       # the theme picker under it
        for t in (w.cget("text"), "v1.3.2-beta  \u00b7  test version", "v1.3.2-beta  \u00b7  1.3.10 is out"):
            w.configure(text=t); app.root.update_idletasks(); check(f"fits: {th} {t[-12:]}", 0 < w.winfo_reqwidth() <= room, (w.winfo_reqwidth(), room))
    app.ver_lbl._label.event_generate("<Button-1>"); app.root.update(); check("click looks again", bool(did))
    check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)

@test
def auto_scale():
    app = mk(); b = stub(app); n0 = len(ERRS); made = []
    class Fake:
        def __init__(s, find, done, say): s.done, s.say, s.halted = done, say, False; made.append(s)
        def start(s): s.say("Looking for your reel (90 s)")
        def stop(s): s.halted = True; s.done(None, "Auto scale stopped.")
    old, fm.AutoScale = fm.AutoScale, Fake
    try:
        app.show("Setup"); pump(app, .5); check("starts as normal", app.scale_lbl.cget("text") == "Now: normal")
        app.toggle_scale(); pump(app, .2); check("looks for the reel", made and "Looking" in app.scale_lbl.cget("text") and "Stop" in app.scale_btn.cget("text"), app.scale_lbl.cget("text"))
        app.toggle_scale(); pump(app, .2); check("second click stops it", made[0].halted and app.scaler is None and app.scale_btn.cget("text") == "Auto scale")
        app.toggle_scale(); FakeKeys.q = [fm.VK_F7]; pump(app, .5); check("F7 stops it", made[1].halted and app.scaler is None)
        fit = [1280, 720, .1, .16, .8, .8]
        app.toggle_scale(); made[2].done(fit, "Done"); pump(app, .3); check("measurement saved", app.cfg.reel_fit == fit and disk()[0].get("reel_fit") == fit, app.cfg.reel_fit)
        made[2].done([1280, 720, 0, 0, 1, .5], "late"); pump(app, .2); check("a late answer is ignored", app.cfg.reel_fit == fit)
        app.toggle_scale(); made[3].done(None, "No reel found."); pump(app, .2); check("nothing found: the old one stays", app.cfg.reel_fit == fit and "No reel" in app.scale_lbl.cget("text"))
        app.set_theme("Nord"); pump(app, .5); app.show("Setup"); pump(app, .5); check("shown after a rebuild", "80% wide" in app.scale_lbl.cget("text"), app.scale_lbl.cget("text"))
        app.reset_scale(); pump(app, .2); check("back to normal", app.cfg.reel_fit == [] and app.scale_lbl.cget("text") == "Now: normal")
        app.toggle_scale(); made[4].done([1280, 720, 0., 0., 1., 1.], "fits"); pump(app, .2); check("already fits: nothing stored", app.cfg.reel_fit == [])
        app.toggle_scale(); app.start(); pump(app, .3); check("fishing stops it", made[5].halted and app.scaler is None); app.stop()
        check("no callback errors", len(ERRS) == n0, ERRS[n0:]); kill(app)
        for bad in (5, "x", [1], [1, 2, 3, 4, 5, 6], [1280, 720, 0, 0, "a", 1], {"a": 1}, None):
            c = fm.AppConfig(); c.reel_fit = bad; check(f"bad measurement {bad} dropped", fm.clean_config(c).reel_fit == [], c.reel_fit)
    finally: fm.AutoScale = old

@test
def on_top_is_off_by_default():
    app = mk(); check("new player: off", app.ui["topmost"] is False and not TOP["."]); kill(app)
    app = mk(ui={"topmost": True, "theme": "Nord"}); check("older settings: off once, rest kept", app.ui["topmost"] is False and app.ui["theme"] == "Nord")
    app.set_topmost(True); app.save(); kill(app); app = mk(new=False); check("turned on again: stays on", app.ui["topmost"] is True and TOP["."]); kill(app)

@test
def custom_rod_window():
    import io
    from PIL import Image
    sys.path.insert(0, str(Path(__file__).parent)); import test_custom as TC
    from fakeskin import skin
    from autofisch.learnrod import Learned
    W, H = 1280, 720; x, y, w0, h0 = TC.ReelVision.search_region(W, H); rng = np.random.default_rng(4)
    def film(draw, n=26):
        out, f, b = [], .5, .5
        for i in range(n):
            img = np.full((h0, w0, 3), 90, np.uint8)
            if i > 3:
                f = float(np.clip(f + rng.normal(0, .1), .05, .95)); b = float(np.clip(b + (f - b) * .4 + rng.normal(0, .04), .2, .8)); draw(img, f, b, i / 40)
            q = io.BytesIO(); Image.fromarray(img).save(q, "JPEG", quality=95, subsampling=0); out.append(q.getvalue())
        return out, (f, b)
    candy, last = film(lambda im, f, b, p: TC.candy(im, x, y, W, H, f, b, .4, p))
    angel, _ = film(lambda im, f, b, p: skin(im, x, y, W, H, "angel", f, b, .4, p))
    now = {"shots": candy, "caught": False, "held": []}
    class Rec:
        def __init__(s, f): s.shots, s.size, s.error, s.caught = now["shots"], (W, H), "", now["caught"]; s.held = now["held"]
        def start(s): pass
        def stop(s): pass
    app = mk(); stub(app); n0 = len(ERRS); real, fm.CustomRecorder = fm.CustomRecorder, Rec; B = fm.ctk.CTkButton; LAB = fm.PROFILE_LABEL
    btn = lambda t: [q for q in walk(app.cust_win) if isinstance(q, B) and t in q.cget("text")]
    says = lambda t: any(t in q for q in texts(app.cust_win))
    canvas = lambda: [q for q in walk(app.cust_win) if type(q) is tk.Canvas and q.winfo_manager() and int(q.cget("width")) == 640][0]
    until = lambda t: (pump(app, 25, lambda: says(t)), says(t))[1]
    try:
        app.set_rod(LAB[fm.CUSTOM_MODE]); pump(app, .5); w = app.cust_win
        check("picking it opens the setup", w is not None and says("Set up your rod")); check("stays above the macro", str(w.tk.call("wm", "transient", w._w)) == ".")
        btn("Start")[0].invoke(); pump(app, .5); check("says what to do", says("Go reel in one fish")); check("doesn't cover the game", not TOP["."])
        btn("I'm done")[0].invoke(); check("finds an unknown bar by itself", until("Is this right?") and says("green box"), texts(w))
        check("nothing saved before the yes", not fm.custom_ready(app.cfg.custom_rod)); btn("Yes")[0].invoke(); pump(app, .5); d = app.cfg.custom_rod
        check("yes saves it and closes", fm.custom_ready(d) and disk()[0]["custom_rod"] == d and app.cust_win is None and app.cfg.detector_mode == fm.CUSTOM_MODE, d)
        # a reel it knows: takes that profile. The catch text ends the recording
        now.update(shots=angel, caught=True); app.open_custom(); check("set up already", says("set up already")); btn("Start")[0].invoke()
        check("goes on by itself, knows the reel", until("Is this right?") and says("can read this reel already"), texts(app.cust_win)); btn("Yes")[0].invoke(); pump(app, .5)
        check("known reel: its own profile", app.cfg.detector_mode == "rod:fallen_divinity" and app.cust_win is None, app.cfg.detector_mode)
        # holding a rod it has a profile for: no reel needed, unless it has a skin
        now.update(held=["", "Empyrean Halibut -Harpoon"]); app.open_custom(); btn("Start")[0].invoke(); check("sees which rod it is", until("I know this rod") and says("Halibut"), texts(app.cust_win))
        btn("own bar skin")[0].invoke(); pump(app, .5); check("own skin: records anyway", until("Is this right?"), texts(app.cust_win)); btn("Start over")[0].invoke()
        btn("Start")[0].invoke(); until("I know this rod"); btn("Yes, use it")[0].invoke(); pump(app, .5); check("known rod: its profile", app.cfg.detector_mode == "halibut_harpoon" and app.cust_win is None, app.cfg.detector_mode); now["held"] = []
        # showing it by hand
        now.update(shots=candy, caught=False); app.open_custom(); btn("Start")[0].invoke(); btn("I'm done")[0].invoke(); until("Is this right?"); btn("No, I'll")[0].invoke(); pump(app, .2)
        w = app.cust_win; w.tk.call("wm", "overrideredirect", w._w, 1); w.tk.call("wm", "geometry", w._w, "700x500-6000-6000"); w.tk.call("wm", "deiconify", w._w); pump(app, .3)      # clicks need a layout
        sl = [q for q in walk(app.cust_win) if isinstance(q, fm.ctk.CTkSlider)][0]; sl.set(25); sl._command(25)
        k = w0 / 640; half = .202 * W; px = lambda v: (W / 2 - x - half + v * 2 * half) / k; cy = (.85 * H - y) / k; f, b = last; at = b + (.12 if f < b else -.12)
        tap = lambda v: (canvas().event_generate("<Button-1>", x=int(px(v)), y=int(cy)), pump(app, .2))
        canvas().event_generate("<Button-1>", x=300, y=12); pump(app, .2); check("a click beside the reel says so", says("not on the reel") and says("Click your bar"), texts(app.cust_win))
        tap(at); check("then the fish", says("Now click the fish")); tap(at + .003); check("same colour twice: says so", says("Now click the fish")); tap(f)
        check("two clicks are enough", until("Is this right?"), texts(app.cust_win)); btn("Start over")[0].invoke()
        now["shots"] = candy[:3]; btn("Start")[0].invoke(); btn("I'm done")[0].invoke(); check("too short: says so", says("didn't see a reel"))
        now["shots"] = [candy[0]] * 20; btn("Try again")[0].invoke(); btn("I'm done")[0].invoke(); check("no reel: asks to be shown", until("Click your bar"), texts(app.cust_win))
        w = app.cust_win; w.tk.call(w.protocol("WM_DELETE_WINDOW")); app.set_theme("Nord"); pump(app, .5); check("no errors", len(ERRS) == n0 and not getattr(app, "last_custom_error", None), ERRS[n0:] or getattr(app, "last_custom_error", None))
        app.bot = types.SimpleNamespace(**{a: getattr(app.bot, a) for a in ("is_running", "get_telemetry", "stop") if hasattr(app.bot, a)})
        app.cfg.reel_fit = [1280, 720, .1, .1, .8, .8]; app.bot.new_fit = app.cfg.reel_fit; app._tick_ui()
        check("fit found while fishing is saved", disk()[0]["reel_fit"][2] == .1 and "fitted by itself" in logtxt(app))
    finally: fm.CustomRecorder = real; kill(app)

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
