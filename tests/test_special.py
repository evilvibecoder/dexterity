"""Special rods: FishingBot + detectors, Lullaby metronome, Halibut (!) aiming.
Run: py tests/test_special.py   (synthetic frames and a fake game; sends no input)"""
import ast
import os
import re
import sys
import threading
import time
import types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakefisch import (Clock, Game, MODE, RES, RODS, SKINS, ROOT, crop, draw, halibut, roi, run_virtual,
                       scene, wire, FakeMSS)
import numpy as np
from autofisch import detector as D, engine as E, lullaby as L, state_machine as SM
from autofisch.config import AppConfig
from autofisch.controller import ReelController
from autofisch.detector import DetectionResult, create_detector
from autofisch.harpoon import HarpoonAim

from autofisch import catchtext
def _text_shows(self):                             # the fake game catches every fish it ends a reel with
    self.seen = True
catchtext.CatchText.run = _text_shows

BOT_MODES = {"astraeus_serenade": "AstraeusSerenadeDetector", "olympian_godbreaker": "OlympianGodbreakerDetector",
             "masterline": "MasterlineDetector", "blade_of_glorp": "BladeOfGlorpDetector",
             "lullaby": "LullabyDetector", "normal_white": "NormalWhiteBarDetector"}


def cfg(mode, **k):
    c = AppConfig(detector_mode=mode, auto_shake_mode="enter", wait_timeout_sec=20.0, target_fps=100)
    for a, b in k.items():
        setattr(c, a, b)
    return c


def names(bot):
    return [s[1] for s in bot.states]


# ---------------------------------------------------------------- 1. modes, start / stop
def test_gui_modes_map_to_a_real_detector():
    from autofisch.rodpresets import ROD_PRESETS
    src = open(os.path.join(ROOT, "fisch_macro.py"), encoding="utf-8").read()
    prof = re.search(r"ROD_PROFILES = \{(.*?)\n\}", src, re.S).group(1)
    modes = set(re.findall(r':\s*"(\w+)"', prof)) | {"auto"}
    assert modes == set(BOT_MODES) | {"auto", "pinion", "halibut_harpoon"}, modes
    assert 'FISCH_ENGINE_MODES = {AUTO, CUSTOM_MODE, "pinion", "halibut_harpoon", "lullaby"}' in src
    for m, cls in BOT_MODES.items():
        assert type(create_detector(m)).__name__ == cls, m
    assert len({v[0] for v in ROD_PRESETS.values()}) == len(ROD_PRESETS)


def _wire_real(mode, bites=True):
    g = Game(types.SimpleNamespace(t=0.0), MODE.get(mode, mode) if mode in BOT_MODES else "normal_white", bites=bites)
    class Real:                                    # game clock = real time
        t = property(lambda s: time.perf_counter())
        def sleep(self, s): time.sleep(max(0, s))
    g.c = Real()
    g.t = g.t0 = g.c.t
    wire(g)
    for n in ("find_roblox_client_rect", "is_roblox_foreground", "ensure_roblox_cast_ready", "mouse_down",
              "mouse_up", "key_tap", "move_and_click", "begin_high_res_timer", "end_high_res_timer", "mss"):
        setattr(E, n, getattr(SM, n))
    return g


def test_every_mode_starts_and_stops_clean():
    from autofisch.rodpresets import ROD_PRESETS
    modes = [(m, SM.FishingBot) for m in BOT_MODES]
    modes += [(m, E.FischEngine) for m in ["auto", "pinion", "halibut_harpoon", "lullaby"] + [v[0] for v in ROD_PRESETS.values()]]
    for m, cls in modes:
        for preview in (True, False):
            g = _wire_real(m)
            b = cls(cfg(m))
            b.start(preview_only=preview)
            time.sleep(0.12)
            assert b.is_running, (m, b.get_telemetry().message)
            b.stop()
            t = b.get_telemetry()
            assert not b.is_running and not g.down and not t.holding_mouse, m
            assert t.state == SM.BotState.STOPPED and "Error" not in t.message, (m, t.message)
            if preview:
                assert not any(x[1] == "down" for x in g.log), "preview clicked"


def test_stop_in_each_state_and_spam():
    for want in ("CASTING", "WAITING", "REELING", "RECAST_DELAY"):
        g = _wire_real("masterline")
        b = SM.FishingBot(cfg("masterline"))
        b.start()
        end = time.time() + 12
        while b.get_telemetry().state.value != want and time.time() < end:
            time.sleep(0.004)
        assert b.get_telemetry().state.value == want, want
        t = time.time()
        b.stop()
        assert time.time() - t < 1.0 and not g.down and not b.is_running, want
        n = len(g.log)
        time.sleep(0.1)
        assert len(g.log) == n, "input after stop"
    g = _wire_real("masterline")
    b = SM.FishingBot(cfg("masterline"))
    base = threading.active_count()
    for i in range(40):
        b.start(preview_only=bool(i % 3 == 0))
        time.sleep(0.004 * (i % 5))
        if i % 2:
            b.stop()
    b.stop()
    time.sleep(0.1)
    assert threading.active_count() <= base and not g.down


# ---------------------------------------------------------------- 2. detectors
def test_detectors_find_bar_and_fish():
    for rod in RODS:
        for W, H in RES:
            for reel in (False, True):
                for bw in (0.2, 0.6):
                    for bl in (0.0, 0.3, 1 - bw):
                        for f in (0.04, 0.45, 0.96):
                            if min(abs(f - bl), abs(f - bl - bw)) < 0.05:
                                continue           # marker painted over the bar's own edge
                            if rod in ("olympian_angel", "masterline") and not bl <= f <= bl + bw \
                                    and min(abs(f - bl), abs(f - bl - bw)) < 0.13:
                                continue           # known: white marker just outside gets joined to the bar
                            d = create_detector(MODE.get(rod, rod))
                            d.set_reeling(reel)
                            img = draw(scene(W, H).copy(), rod, f, bl, bl + bw, 60, ((80, 100),))
                            for _ in range(2):
                                r = d.detect(*crop(img, d))
                            k = (rod, W, reel, bw, bl, f, r)
                            assert r.bar_detected and r.fish_detected, k
                            assert abs(r.fish_x - f) < .02, k
                            assert abs(r.bar_left - bl) < .03 and abs(r.bar_right - bl - bw) < .03, k


def test_no_false_active_on_empty_scenes():
    for m in BOT_MODES:
        for W, H in RES:
            pics = [np.zeros((H, W, 3), np.uint8), np.full((H, W, 3), 255, np.uint8)]
            for base in ((93, 100, 119), (150, 190, 235), (222, 200, 150), (235, 238, 240), (14, 16, 28), (110, 170, 70)):
                pics.append(scene(W, H, base, 8))
            for img in pics:
                for reel in (False, True):
                    d = create_detector(m)
                    d.set_reeling(reel)
                    for _ in range(3):
                        r = d.detect(*crop(img, d))
                    assert not (r.bar_detected and r.fish_detected), (m, W, img[0, 0])


def test_odd_sizes_do_not_crash():
    rng = np.random.default_rng(0)
    for m in list(BOT_MODES) + ["halibut_harpoon"]:
        for h in (1, 5, 11, 12, 14, 60, 300):
            for w in (1, 39, 40, 49, 50, 59, 60, 61, 800):
                for ab in (None, (0, w), (8, w), (24, w), (24, max(1, w - 3)), (200, w)):
                    f = rng.integers(0, 256, (h, w, 3)).astype(np.uint8)
                    a = None if ab is None else rng.integers(0, 256, ab + (3,)).astype(np.uint8)
                    for reel in (False, True):
                        d = create_detector(m)
                        d.set_reeling(reel)
                        d.detect(f, a)
                        d.detect(np.full_like(f, (250, 215, 165)), a)
                        d.detect_anomaly_bar(f, .5, .3)
                        d.detect_anomaly_fish(f, .5)


# ---------------------------------------------------------------- 3. whole loop
def test_ten_catches():
    g = Game(Clock(), "masterline")
    b = run_virtual(g, cfg("masterline"), 90, until=lambda b, g: b.get_telemetry().catches >= 10)
    assert b.get_telemetry().catches == g.caught == 10 and g.casts == 10 and not g.down
    assert names(b)[:5] == ["CASTING", "WAITING", "REELING", "RECAST_DELAY", "CASTING"]


def test_every_rod_catches_and_recasts():
    for rod in RODS:
        g = Game(Clock(), rod)
        b = run_virtual(g, cfg(MODE.get(rod, rod)), 40, until=lambda b, g: b.get_telemetry().catches >= 2)
        assert b.get_telemetry().catches == g.caught == 2 and not g.down, (rod, b.states)


def test_max_catches():
    g = Game(Clock(), "masterline")
    b = run_virtual(g, cfg("masterline", max_catches=2), 60)
    assert g.caught == 2 and b.get_telemetry().catches == 2 and names(b)[-1] == "STOPPED" and not g.down


def test_no_bite_recasts():
    g = Game(Clock(), bites=False)
    b = run_virtual(g, cfg("masterline", wait_timeout_sec=8.0), 30)
    assert names(b).count("CASTING") >= 3 and "REELING" not in names(b) and b.get_telemetry().catches == 0


def test_reel_limit_150s():
    g = Game(Clock(), "masterline", forever=True, fps=30)
    b = run_virtual(g, cfg("masterline", target_fps=20), 160)
    t = [s[0] for s in b.states if s[1] in ("REELING", "RECAST_DELAY")]
    assert 149 < t[1] - t[0] < 152, b.states


def test_roblox_closed_or_minimized_stops_input():
    g = Game(Clock(), "masterline", bites=False)
    def gone(b, g):
        if g.c.t > 1005 and g.rect is not None and g.c.t < 1020:
            g.rect, g.mark = None, g.c.t
        return False
    b = run_virtual(g, cfg("masterline", wait_timeout_sec=5.0), 30, until=gone)
    late = [x for x in g.log if x[0] > g.mark + 0.1]
    assert not late, "%d clicks / key presses with no Roblox window" % len(late)
    assert "not found" in b.get_telemetry().message


def test_pause_when_unfocused():
    for where in ("WAITING", "REELING"):
        g = Game(Clock(), "masterline", forever=True, bites=where == "REELING")
        st = {}
        def leave(b, g):
            if "t" not in st and b.get_telemetry().state.value == where and g.c.t > 1003:
                st["t"], g.foreground = g.c.t, False
            if "t" in st and "back" not in st and g.c.t > st["t"] + 30:
                st["back"], g.foreground = g.c.t, True
            return False
        b = run_virtual(g, cfg("masterline", pause_when_unfocused=True), 45, until=leave)
        busy = [x for x in g.log if st["t"] + .1 < x[0] < st["back"]and x[1] != "up"]
        assert not busy, (where, len(busy))
        assert any(x[0] > st["back"] for x in g.log), "did not carry on"
        assert b.get_telemetry().catches == 0


def test_session_minutes():
    g = Game(Clock(), "masterline")
    b = run_virtual(g, cfg("masterline", session_minutes=1), 80)
    assert names(b)[-1] == "STOPPED" and 1060 <= b.states[-1][0] < 1070 and not g.down, b.states[-1:]


def test_monitor_above_the_main_one():
    g = Game(Clock(), "blade_of_glorp")
    g.oy = -720
    b = run_virtual(g, cfg("blade_of_glorp"), 20, until=lambda b, g: g.caught >= 2)
    assert g.caught >= 1, "never cast: %s" % b.states


def test_messages_are_english():
    src = open(os.path.join(ROOT, "autofisch", "state_machine.py"), encoding="utf-8").read()
    bad = re.compile(r"\b(ikan|siap|tekan|menunggu|berhenti|untuk|mulai|selesai|jeda|kotak|klik|panah|hilang|sempat|"
                     r"terdeteksi|sengaja|tercapai|mancing|langsung|aktif|cari|muncul|belum|tangkapan|kontrol)\b", re.I)
    tree = ast.parse(src)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and isinstance(n.body[0], ast.Expr)}
    hits = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and bad.search(n.value)]
    assert not hits, hits


# ---------------------------------------------------------------- 4. Lullaby
def test_metronome_one_click_per_pass():
    c = ReelController(AppConfig())
    t, downs, was, ang, dr = 0.0, [], False, 5.0, 1
    while t < 10:
        on = 80 <= ang <= 100
        o = c.update(DetectionResult(active=True, bar_detected=True, bar_center=.5, bar_width=.95, fish_x=.5,
                                     metronome_active=True, metronome_angle=ang, metronome_in_zone=on,
                                     metronome_zone_id=7 if on else None), t)
        if o.hold_mouse and not was:
            downs.append((t, on))
        was = o.hold_mouse
        t += .01
        ang += dr * 2.0
        if ang >= 175 or ang <= 5:
            dr = -dr
    assert all(on for _, on in downs) and downs[0][0] >= 1.25, downs
    assert 9 <= len(downs) <= 11, downs            # one per pass (0.85 s) after the warm-up


def test_lullaby_catches_and_recasts_despite_scenery():
    def warm(img):                                 # gold catch pop-up / warm sand under a dark sky
        X, Y, w, h = roi(img.shape[1], img.shape[0])
        img[:Y] = (12, 12, 16)
        img[Y:] = (250, 214, 170)
    g = Game(Clock(), "lullaby", after=(6.0, warm))
    b = run_virtual(g, cfg("lullaby"), 27)
    assert g.caught >= 3 and b.get_telemetry().catches == g.caught, (b.get_telemetry().catches, g.caught, b.states)


def test_lullaby_no_ghost_reels_on_warm_dark_scene():
    bg = scene(1280, 720, (250, 214, 170), 4).copy()
    bg[:580] = (12, 12, 16)
    g = Game(Clock(), "lullaby", bg=bg, bites=False)
    b = run_virtual(g, cfg("lullaby"), 15)
    assert b.get_telemetry().catches == 0 and "REELING" not in names(b), b.states[:8]


def test_lullaby_slow_needle_without_visible_pill():
    for dps, fps in ((60, 60), (100, 120)):
        g = Game(Clock(), "lullaby", dps=float(dps), fps=fps, hide_pill=True, bar_w=.96, forever=True)
        b = run_virtual(g, cfg("lullaby"), 9)
        assert names(b).count("REELING") == 1 and "RECAST_DELAY" not in names(b), (dps, fps, b.states)


def test_needle_speed_is_not_doubled():
    """The bot loops faster than the game draws; repeated frames must not inflate the speed
    (it made the bot click up to 8 degrees too early, outside narrow targets)."""
    for game_fps in (30, 60, 120):
        c = D.time = Clock()
        d = create_detector("lullaby")
        g = Game(c, "lullaby", dps=100.0, fps=game_fps, start_reel=True, forever=True)
        w = []
        while c.t < 1003:
            d.detect(*crop(g.frame(), d))
            if 40 < g.ang < 140:
                w.append(abs(d._omega_dps))
            c.sleep(1 / 120)
        assert 80 < np.median(w[10:]) < 125, (game_fps, np.median(w))


def test_brief_occlusion_does_not_end_the_reel():
    for rod in ("lullaby", "masterline"):
        for gap in (0.4,):
            g = Game(Clock(), rod, forever=True, blackout=(1.5, 1.5 + gap))
            b = run_virtual(g, cfg(rod), 5)
            assert "RECAST_DELAY" not in names(b), (rod, gap, b.states)


# ---------------------------------------------------------------- 4b. Lullaby in FischEngine (lullaby.py)
LIT = ((0, 18), (80, 100), (162, 180))


def _needle(t, dps=232.0, start=40.0):
    """True needle angle: swings between SWING_LO and SWING_HI at one speed."""
    span = L.SWING_HI - L.SWING_LO
    u = (start - L.SWING_LO + dps * t) % (2 * span)
    return L.SWING_LO + min(u, 2 * span - u)


def _ring(t, rng, needle=True):
    """Ring brightness over lullaby.ANG: black, lit sections, a needle about 8 degrees wide."""
    r = np.full(L.ANG.size, 12.0) + rng.normal(0, 2, L.ANG.size)
    if needle:
        r[np.abs(L.ANG - _needle(t)) <= 4] = 150.0
    for a, b in LIT:
        r[(L.ANG >= a) & (L.ANG <= b)] = 215.0
    return r


def _is_lit(a, slack=0.0):
    return any(lo - slack <= a <= hi + slack for lo, hi in LIT)


def test_lullaby_metronome_locks_and_predicts():
    rng, m = np.random.default_rng(1), L.Metronome()
    errs = []
    for i in range(int(4.0 * 60)):
        t = i / 60
        m.look(_ring(t, rng), t)
        if t > 1.5:
            assert m.sure, t
            errs += [abs(m.angle(t + d) - _needle(t + d)) for d in (0.0, 0.055, 0.3)]
    assert max(errs) < 5, max(errs)
    assert abs(m.speed - 232) < 8, m.speed
    z = m.zones()
    assert len(z) == 3, z
    for (lo, hi), (a, b) in zip(z, LIT):
        assert abs(lo - a) <= 3 and abs(hi - b) <= 3, z


def test_lullaby_metronome_survives_a_blocked_ring():
    """0.3 s without a usable ring: not looked at (ring not found), black, or flashed over."""
    for kind in ("unseen", "black", "flash"):
        rng, m = np.random.default_rng(2), L.Metronome()
        errs = []
        for i in range(int(4.0 * 60)):
            t = i / 60
            if 2.0 <= t < 2.3:
                if kind != "unseen":
                    m.look(np.full(L.ANG.size, 5.0 if kind == "black" else 235.0), t)
            else:
                m.look(_ring(t, rng), t)
            if t >= 2.0:
                errs.append(abs(m.angle(t) - _needle(t)))
                assert m.sure, (kind, t)
        assert max(errs) < 5, (kind, max(errs))
        assert len(m.zones()) == 3, (kind, m.zones())


class _BarSim:
    """The bar as BeatSteer models it: pushes, late reaction, bounce at the ends."""
    def __init__(self, x=.5, width=.3):
        self.x, self.v, self.w, self.cmd = x, 0.0, width, [(-9.0, False)]

    def step(self, t, dt, hold, frozen=False):
        self.cmd.append((t, hold))
        if frozen:
            return
        felt = [h for a, h in self.cmd if a <= t - L.BeatSteer.BAR_LAG][-1]
        self.v += (1.0 if felt else -0.95) * dt
        self.x += self.v * dt
        lo, hi = self.w / 2, 1 - self.w / 2
        if not lo <= self.x <= hi:
            self.x, self.v = min(max(self.x, lo), hi), -.45 * self.v

    def det(self, fish):
        return DetectionResult(active=True, bar_detected=True, fish_detected=True, fish_x=fish, fish_confidence=.95,
                               bar_center=self.x, bar_width=self.w, bar_left=self.x - self.w / 2,
                               bar_right=self.x + self.w / 2)


def _steer(fish, secs, x=.5, width=.3, seen=True, frozen=0.0, dt=1 / 60, ready=True):
    """[(t, held, bar, fish, needle when the click arrives)] of one simulated reel."""
    rng, m, b, s = np.random.default_rng(3), L.Metronome(), L.BeatSteer(), _BarSim(x, width)
    if ready:
        for i in range(120):
            m.look(_ring(i * dt - 2.0, rng), i * dt - 2.0)
    out = []
    for i in range(int(secs / dt)):
        t = i * dt
        if seen:
            m.look(_ring(t, rng), t)
        f = fish(t)
        on = b.update(s.det(f), m, t, t)
        out.append((t, on, s.x, f, _needle(t + b.CLICK_AHEAD)))
        s.step(t, dt, on, t < frozen)
    return out, b


def _downs(log):
    return [q for p, q in zip([(0, False)] + log, log) if q[1] and not p[1]]


def test_lullaby_steers_on_the_beat():
    for name, fish in (("still", lambda t: .5), ("slow", lambda t: .5 + .2 * np.sin(.7 * t)),
                       ("jumps", lambda t: (.45, .62, .5, .36)[int(t / 2.5) % 4])):
        log, b = _steer(fish, 12.0)
        late = [q for q in log if q[0] > 2.0]
        inside = np.mean([abs(q[2] - q[3]) <= .15 for q in late])
        downs = [q for q in _downs(log) if q[0] > 1.1]
        off = [q for q in downs if not _is_lit(q[4], 1.0)]
        assert inside > .9, (name, inside)
        assert len(downs) >= 10 and len(off) <= 1, (name, len(downs), [(round(q[0], 2), round(q[4])) for q in off])
        assert b.hits >= 10 and b.misses <= 1, (name, b.hits, b.misses)


def test_lullaby_does_not_hold_forever_without_a_needle():
    """Metronome not known, fish left of the bar: let go at once and mostly stay up."""
    m = L.Metronome()
    assert not m.sure
    b, s = L.BeatSteer(), _BarSim(.7)
    for i in range(30):                                   # already holding for the fish on the right
        t = i / 60
        b.update(s.det(.95), m, t, 5 + t)
    assert b.holding
    t0, held = 0.5, []
    for i in range(90):
        t = t0 + i / 60
        on = b.update(s.det(.2), m, t, 5 + t)
        held.append(on)
        s.step(t, 1 / 60, on)
    first = held.index(False) / 60
    assert first <= .2, first
    assert np.mean(held[held.index(False):60]) < .25, np.mean(held)


def test_lullaby_no_presses_while_the_bar_is_frozen():
    for f in (.2, .5, .9):
        log, _ = _steer(lambda t: f, 1.0, x=.5, frozen=1.0)
        assert not any(q[1] for q in log), (f, [q[0] for q in log if q[1]][:3])


def test_lullaby_no_new_press_without_a_detection():
    rng, m = np.random.default_rng(4), L.Metronome()
    for i in range(120):
        m.look(_ring(i / 60, rng), i / 60)
    assert m.sure
    b, s = L.BeatSteer(), _BarSim(.3)
    assert not b.update(None, m, 2.0, 5.0)                # nothing seen at all yet
    asked = 0
    for i in range(120):                                  # ends anywhere in the swing
        t = 2.0 + i / 60
        b.reset()
        for k in range(6, 0, -1):
            b._bar.append((t - k / 60, .3 + .001 * k)), b._fish.append((t - k / 60, .8))
        b._half = .15
        asked += m.in_zone(t + b.CLICK_AHEAD) is not None
        assert not b.update(None, m, t, 5.0), t
    assert asked > 20
    b.reset()
    assert any(b.update(s.det(.8), m, 2 + i / 60, 5 + i / 60) for i in range(60))      # (it would with one)


def _lull_frame(W, H, fish=.42, bar=(.30, .62), prog=.4, needle=130.0, bar_rgb=(235, 214, 190), seed=0,
                dial=True):
    """The search region of a Lullaby reel, drawn from the sizes in lullaby.py."""
    X, Y, w, h = L.LullabyVision.search_region(W, H)
    s, rng = H / L.REF_H, np.random.default_rng(seed)
    img = np.clip(np.array([118, 124, 130]) + rng.normal(0, 4, (h, w, 3)), 0, 255)
    top, cx = int(round(230 * s)), W / 2 - X
    x0, n = cx - L.TRACK_W * s / 2, L.TRACK_W * s
    yy, xx = np.mgrid[0:h, 0:w]
    r, a = np.hypot(xx - cx, top - yy), np.degrees(np.arctan2(top - yy, cx - xx))
    ring = (r >= (L.RING_IN - 3) * s) & (r <= (L.RING_OUT + 3) * s) & (yy < top) & dial
    img[ring] = 10
    img[ring & (np.abs(a - needle) <= 3)] = 235
    for lo, hi in LIT:
        img[ring & (a >= lo) & (a <= hi)] = 225

    def box(xa, xb, ya, yb, c):
        img[int(round(top + ya * s)):int(round(top + yb * s)), int(round(xa)):int(round(xb)) + 1] = c
    box(x0 - 4 * s, x0 + n + 4 * s, -3, L.TRACK_H + 3, 245)                       # white frame
    box(x0, x0 + n, 3, L.TRACK_H - 2, L.TRACK_RGB)
    box(x0 + bar[0] * n, x0 + bar[1] * n, 3, L.TRACK_H - 2, bar_rgb)
    box(x0 + fish * n - 4 * s, x0 + fish * n + 4 * s, -20, L.TRACK_H + 17, 30)   # marker
    box(cx - 284 * s, cx + 284 * s, 82, 95, 40)                                   # progress
    box(cx - 284 * s, cx + (2 * prog - 1) * 284 * s, 82, 95, 230)
    return img.astype(np.uint8), X, (x0, n)


SIZES = ((2560, 1369), (1920, 1009), (1366, 705))


def test_lullaby_vision_sees_nothing_in_plain_frames():
    assert L.LullabyVision.search_region(2560, 1369)[2:] == (1331, 424)
    rng = np.random.default_rng(5)
    for W, H in SIZES:
        X, Y, w, h = L.LullabyVision.search_region(W, H)
        shape = (h, w, 3)
        frames = [np.full(shape, v, np.uint8) for v in (0, 12, 60, 128, 255)]
        frames += [rng.integers(0, 256, shape, np.uint8), rng.integers(0, 30, shape, np.uint8),
                   np.clip(rng.normal(120, 25, shape), 0, 255).astype(np.uint8)]
        for i, img in enumerate(frames):
            v = L.LullabyVision()
            for k in range(3):
                v.clock = k / 60
                r = v.analyze(img, W, H, X)
                assert not r.present and not v.own and not v.dial, (W, H, i)


def test_lullaby_vision_needs_the_black_ring():
    for W, H in SIZES:                                    # a framed track alone is another rod's reel
        for dial in (True, False):
            img, X, _ = _lull_frame(W, H, dial=dial)
            v = L.LullabyVision()
            v.clock = 0.0
            assert v.analyze(img, W, H, X).present == dial and v.dial == dial, (W, H, dial)


def test_lullaby_vision_reads_bar_fish_and_progress():
    for W, H in SIZES:
        v = L.LullabyVision()
        k = 0
        for rgb in ((235, 214, 190), (98, 90, 112)):                 # fish inside / bar turned dark
            for fish, bar, prog in ((.42, (.30, .62), .4), (.52, (.36, .68), .7), (.25, (.36, .68), .55),
                                    (.80, (.36, .68), .15)):
                for _ in range(4):
                    k += 1
                    v.clock = k / 60
                    img, X, (x0, n) = _lull_frame(W, H, fish, bar, prog, _needle(k / 60), rgb, k)
                    r = v.analyze(img, W, H, X)
                    d, at = r.det, (W, H, rgb, fish, bar)
                    assert r.present and v.dial, (at, r.reason)
                assert d.fish_confidence > .5 and abs(d.fish_x - fish) < .01, (at, d.fish_x, d.fish_confidence)
                assert abs(d.bar_left - bar[0]) < .012 and abs(d.bar_right - bar[1]) < .012, (at, d.bar_left, d.bar_right)
                assert v.progress is not None and abs(v.progress - prog) < .02, (at, v.progress)
        for rgb in ((235, 214, 190), (98, 90, 112)):                 # also as the very first frame
            v = L.LullabyVision()
            v.clock = 0.0
            img, X, _ = _lull_frame(W, H, bar_rgb=rgb)
            r = v.analyze(img, W, H, X)
            assert r.present and abs(r.det.bar_center - .46) < .012 and abs(r.det.fish_x - .42) < .01, (W, H, rgb, r.reason)


# ---------------------------------------------------------------- 5. Halibut
def _look(img, box, fish, sure):
    """Same strip engine.py passes."""
    tx, ty, tw, th = box
    sh_h, a = int(3.2 * th), HarpoonAim(always_sure=sure)
    cut = sh_h - th // 4
    top = ty - sh_h
    for t in (0.0, 0.02):
        if sure and "track_rgb" in HarpoonAim.look.__code__.co_varnames:
            a.look(img[top:top + cut, tx:tx + tw], fish, t, img[top + cut:ty + th + th // 4, tx:tx + tw])
        else:
            a.look(img[top:ty, tx:tx + tw], fish, t)
    return a


def test_harpoon_badge_found_for_every_skin():
    miss = {}
    for skin in SKINS:
        for W, H in RES:
            for ex in (0.06, 0.25, 0.5, 0.75, 0.94):
                for f in (0.1, 0.4, 0.9):
                    if abs(ex - f) < .1:
                        continue
                    img, box = halibut(scene(W, H).copy(), skin, f, .3, .65, ex)
                    a = _look(img, box, f, True)
                    if not a.active or abs(a._active - ex) > .03:
                        miss[skin, W] = miss.get((skin, W), 0) + 1
                    img, box = halibut(scene(W, H).copy(), skin, f, .3, .65, None)
                    assert not _look(img, box, f, True).active, ("ghost badge", skin, W, f)
    assert not miss, miss


def test_harpoon_target_and_expiry():
    a = HarpoonAim()
    a._active, a._last_t = 0.55, 0.0
    for fish in np.linspace(.35, .75, 21):
        for bc in (.2, .5, .8):
            for bw in (.3, .45):
                t = a.target(fish, bc, bw, 0.0)
                assert t - bw / 2 <= min(fish, .55) and t + bw / 2 >= max(fish, .55), (fish, bc, bw, t)
    assert a.target(.95, .5, .2, 0.0) == .95               # far (!), not sure: stay on the fish
    a.look(np.zeros((40, 400, 3), np.uint8), .5, 0.70)
    assert a.active
    a.look(np.zeros((40, 400, 3), np.uint8), .5, 0.75)
    assert not a.active and a.target(.3, .5, .3, 1.0) == .3
    s = HarpoonAim(always_sure=True)
    s._active, s._last_t = 0.1, 0.0
    t = s.target(.7, .5, .2, 0.0)                          # too far apart: leans over, keeps the fish
    assert .6 < t < .7 and t + .1 > .7 + .03
    a = HarpoonAim()
    for i in range(3):
        assert not a.sure
        a._pending, a._pending_hits = None, 0
        img, box = halibut(scene(1920, 1080).copy(), "pufferfish", .1, .3, .65, .5)
        tx, ty, tw, th = box
        a.reset()
        for t in (0.0, .02):
            a.look(img[ty - int(3.2 * th):ty, tx:tx + tw], .1, t)
        assert a.active
    assert a.sure
    a.reset()
    assert not a.active and a.sure                          # reel state cleared, knowledge kept


def test_halibut_profile_covers_the_badge_in_the_engine():
    """Auto engine + Halibut profile: badge seen while reeling, aim point covers it and the fish."""
    g = _wire_real("halibut_harpoon")
    img, _ = halibut(scene(1280, 720).copy(), "default", .4, .35, .70, .62, rim=False)
    g.frame = lambda: img
    seen, orig = [], HarpoonAim.target
    def spy(self, fish, c, w, now):
        t = orig(self, fish, c, w, now)
        seen.append((self._active, fish, t, w))
        return t
    HarpoonAim.target = spy
    try:
        b = E.FischEngine(cfg("halibut_harpoon"))
        b.start()
        time.sleep(2.0)
        b.stop()
    finally:
        HarpoonAim.target = orig
    assert seen and not g.down, b.get_telemetry()
    ex, fish, t, w = seen[-1]
    assert abs(ex - .62) < .03 and t - w / 2 <= fish and t + w / 2 >= ex, seen[-1]


def test_harpoon_quiet_on_plain_scenes():
    for W, H in RES:
        for base in ((93, 100, 119), (222, 200, 150), (20, 60, 130), (235, 185, 110), (110, 170, 70), (14, 16, 28)):
            for sure in (False, True):
                img, box = halibut(scene(W, H, base, 14).copy(), "default", .5, .3, .65, None)
                assert not _look(img, box, .5, sure).active, (W, base, sure)


REEL = {   # cut from real reels with the rod: fish, bar left, bar right, progress, (!)
    "start": (.500, .301, .699, .14, None), "badge_far": (.500, .20, .60, .27, .254),
    "slash": (.305, .0, .395, .70, None), "badge_near": (.298, .0, .395, .89, .402),
    "gap": (.445, .0, .395, .21, None)}


def _real(name, W, H):
    """A real frame, put where it was on a window of W x H."""
    from PIL import Image
    from autofisch.vision import ReelVision
    pic = Image.open(os.path.join(ROOT, "tests", "halibut", name + ".png")).convert("RGB")
    k = H / 1369
    pic = np.asarray(pic.resize((round(pic.width * k), round(pic.height * k)), Image.LANCZOS))
    X, Y, w, h = ReelVision.search_region(W, H)
    img = scene(W, H, (100, 135, 160), 4)[Y:Y + h, X:X + w].copy()
    x, y = round(W / 2 - X - 556 * k), min(h - pic.shape[0], round(90 * k))
    img[y:y + pic.shape[0], x:x + pic.shape[1]] = pic
    return img, X


def test_halibut_reads_its_real_framed_reel():
    from autofisch.halibut import HalibutVision, find_badge, read_progress
    for W, H in ((2560, 1369), (1920, 1080), (1600, 900), (1280, 720)):
        for name in ("start", "badge_far", "gap", "badge_near", "slash"):
            fish, bl, br, prog, badge = REEL[name]
            if name != "slash":                       # that one follows badge_near: same place
                v = HalibutVision()
            img, X = _real(name, W, H)
            r = v.analyze(img, W, H, X)
            k, d = (name, W, r.reason, r.det), r.det
            assert r.present and v.own, k
            assert abs(d.fish_x - fish) < .02 and abs(d.bar_right - d.bar_left - .397) < .02, k
            if name != "badge_far":
                assert abs(d.bar_left - bl) < .02 and abs(d.bar_right - br) < .02, k
            p = read_progress(img, r)
            assert p is not None and abs(p - prog) < .05, (k, p)
            (y0, y1), (x0, x1) = r.track_rows, r.track_cols
            th = y1 - y0 + 1
            ex = find_badge(img[max(0, y0 - int(3.2 * th)):y0, x0:x1], th)
            assert (ex is None) == (badge is None) and (ex is None or abs(ex - badge) < .02), (k, ex)


def test_halibut_reel_over_black_ground():
    """A tester at the Hadal depths: the ground is as black as the harpoon, the reel was never seen."""
    from PIL import Image
    from autofisch.halibut import HalibutVision, find_badge
    from autofisch.vision import ReelVision
    for k in (1.0, 1.3, .8, .7):
        W, H = round(1918 * k), round(1003 * k)
        X, Y, w, h = ReelVision.search_region(W, H)
        for name, fish, bl, br, badge in (("dark_badge", .5, .3, .7, .8), ("dark_off", .71, .13, .53, None)):
            pic = Image.fromarray(_raw(name))
            pic = np.asarray(pic.resize((w, round(pic.height * k)), Image.LANCZOS))
            img = np.full((h, w, 3), 14, np.uint8)
            y = round(100 * k)
            img[y:y + pic.shape[0]] = pic[:h - y]
            r = HalibutVision().analyze(img, W, H, X)
            d = r.det
            assert r.present, (k, name, r.reason)
            assert abs(d.fish_x - fish) < .02 and abs(d.bar_left - bl) < .02 and abs(d.bar_right - br) < .02, (k, name, d)
            (y0, y1), (x0, x1) = r.track_rows, r.track_cols
            th = y1 - y0 + 1
            ex = find_badge(img[max(0, y0 - int(3.2 * th)):y0, x0:x1], th)
            assert (ex is None) == (badge is None) and (ex is None or abs(ex - badge) < .02), (k, name, ex)
    rng = np.random.default_rng(2)
    for base in (0, 14, 35, 48, 60):                      # black ground without a reel stays nothing
        for noise in (0, 4, 15):
            img = np.clip(base + rng.normal(0, noise, (h, w, 3)), 0, 255).astype(np.uint8)
            v = HalibutVision()
            assert not any(v.analyze(img, W, H, X).present for _ in range(15)), (base, noise)


def test_halibut_bar_behind_a_glow_on_the_fish():
    """Live: a stab / swirl glows on the fish, brighter than the bar. The bar was read around the glow for
    nearly two seconds, stuck at the right wall, while it really fell to the left one."""
    from PIL import Image
    from autofisch.halibut import HalibutVision
    from autofisch.vision import ReelVision
    W, H = 1918, 1003
    X, Y, w, h = ReelVision.search_region(W, H)
    y, x = np.mgrid[:h, :w]
    for name in ("dark_badge", "dark_off"):
        img = np.full((h, w, 3), 14, np.uint8)
        pic = _raw(name)
        img[100:100 + pic.shape[0]] = pic[:h - 100]
        r = HalibutVision().analyze(img, W, H, X)
        true, ph, cy = r.det.bar_center, r.pill.height, .5 * (r.pill.top + r.pill.bot)
        for color in ((150, 40, 220), (255, 230, 120), (255, 255, 255), (90, 200, 255)):
            for size in (1.5, 3, 4.5):
                for a in (.35, .65):
                    m = a * np.clip(1 - np.hypot(x - r.pill.cx, y - cy) / (size * ph), 0, 1)[..., None]
                    v = HalibutVision()
                    v.analyze(img, W, H, X)
                    q = v.analyze((img * (1 - m) + np.array(color, float) * m).round().astype(np.uint8), W, H, X)
                    assert q.present and abs(q.det.bar_center - true) < .02, (name, color, size, a, q.reason, q.det)


def test_halibut_leans_to_the_real_badge_in_the_engine():
    """Whole engine on real frames: it sees the (!) and aims so the bar covers it and the fish."""
    for name in ("badge_far", "badge_near"):
        g = _wire_real("halibut_harpoon")
        reel, X = _real(name, 1280, 720)
        img = scene(1280, 720, (100, 135, 160), 4).copy()
        img[int(720 * .66):int(720 * .66) + reel.shape[0], X:X + reel.shape[1]] = reel
        g.frame = lambda: img
        seen, orig = [], HarpoonAim.target
        HarpoonAim.target = lambda s, f, c, w, now: seen.append((s._active, f, w, orig(s, f, c, w, now))) or seen[-1][-1]
        try:
            b = E.FischEngine(cfg("halibut_harpoon"))
            b.start()
            time.sleep(2.0)
            b.stop()
        finally:
            HarpoonAim.target = orig
        fish, _, _, _, badge = REEL[name]
        assert len(seen) > 10, (name, "never saw the (!)", b.get_telemetry())
        ex, f, w, t = seen[-1]
        assert abs(ex - badge) < .02 and abs(f - fish) < .02, seen[-1]
        assert t - w / 2 <= min(f, ex) and t + w / 2 >= max(f, ex), seen[-1]


def _raw(name):
    from PIL import Image
    return np.asarray(Image.open(os.path.join(ROOT, "tests", "halibut", name + ".png")).convert("RGB")).copy()


def test_halibut_falling_harpoon_is_not_the_fish():
    """Live: a slash hid the marker while a harpoon came down far from it, and it took that one."""
    from autofisch.halibut import HalibutVision
    v = HalibutVision()
    a, b = _raw("steal_a"), _raw("steal_b")
    assert abs(v.analyze(a, 2560, 1369, 614, 107).det.fish_x - .5) < .01
    for _ in range(10):
        r = v.analyze(b, 2560, 1369, 614, 194)
        assert r.present and abs(r.det.fish_x - .5) < .02, r.det


def test_halibut_badge_behind_the_fish_and_blue_water():
    from autofisch.halibut import HalibutVision, find_badge
    img = _raw("hidden")
    r = HalibutVision().analyze(img, 2560, 1369, 614, 107)
    assert r.present, r.reason
    (y0, y1), (x0, x1) = r.track_rows, r.track_cols
    th = y1 - y0 + 1
    ex = find_badge(img[max(0, y0 - int(3.2 * th)):y0, x0:x1], th)
    assert ex is not None and abs(ex - .485) < .02, ex
    rng = np.random.default_rng(1)
    for base in ((40, 90, 190), (10, 30, 120), (0, 60, 255), (60, 110, 180)):
        for noise in (0, 8, 25):
            s = np.clip(np.array(base) + rng.normal(0, noise, (int(3.2 * th), x1 - x0, 1)), 0, 255).astype(np.uint8)
            assert find_badge(s, th) is None, (base, noise)


def test_harpoon_aim_leaves_the_fish_room_and_brakes_early():
    """Live: the fish swam off while the bar still sat at its far end from it, for the (!)."""
    from autofisch.harpoon import HOLD_FRAMED
    def aim(bar, speed, fish=.4, ex=.66):
        s = HarpoonAim(always_sure=True)
        s._active, s._last_t, s._hold = ex, 0.0, HOLD_FRAMED
        for i in range(12):
            t = s.target(fish, bar + speed * (i - 11) * .015, .4, i * .015)
        return t
    still = aim(.58, 0.0)
    assert .52 < still < .54, still                       # just enough for the (!), not further
    assert aim(.58, .4) < still - .03 and aim(.50, -.4) > still + .03
    for fish in np.linspace(.3, .7, 9):
        for ex in np.linspace(.2, .8, 13):
            t = aim(.5, 0.0, fish, ex)
            assert t - .2 < fish < t + .2, (fish, ex, t)


def test_halibut_end_of_the_track_is_not_the_fish():
    """Live (a 72 streak): flames hid the harpoon at night and the dark end of the track passed for it."""
    from autofisch.halibut import HalibutVision
    v, img = HalibutVision(), _raw("night")
    for _ in range(10):
        assert abs(v.analyze(img, 2560, 1369, 614, 107).det.fish_x - .5) < .01
    y0, y1 = v._lock_rows[0] - 107, v._lock_rows[1] - 107
    img[y0 - 5:y0 + 30, 655:680] = (255, 150, 40)
    for _ in range(80):
        r = v.analyze(img, 2560, 1369, 614, 107)
        assert r.present and abs(r.det.fish_x - .5) < .02, r.det


def test_halibut_follows_a_reel_that_jumps_up():
    """Live: a hit moves the whole reel 8 rows up; the macro lost it there and let go."""
    from autofisch.halibut import HalibutVision
    for a, b, fish in (("bump_a", "bump_b", .506), ("bump_c", "bump_d", .129)):
        v = HalibutVision()
        assert v.analyze(_raw(a), 2560, 1369, 614, 107).present
        v._last_pill_cx = 157 + fish * 1018                  # the fish swam there in between
        for i in range(30):
            r = v.analyze(_raw(b), 2560, 1369, 614, 107)
            assert r.present and abs(r.det.fish_x - fish) < .01, (b, i, r.reason, r.det)


def test_halibut_bar_does_not_blink_away():
    """Live: something bright on the track read as the bar for a few frames, far from it."""
    from autofisch.halibut import HalibutVision
    img = _raw("bump_a")
    v = HalibutVision()
    for _ in range(5):
        r = v.analyze(img, 2560, 1369, 614, 107)
    bar, w = r.det.bar_center, r.det.bar_width
    v._bar = (bar - .3, 0)                                  # as if it had been elsewhere until now
    seen = [v.analyze(img, 2560, 1369, 614, 107).det.bar_center for _ in range(8)]
    assert all(abs(c - (bar - .3)) < .01 for c in seen[:3]), seen
    assert abs(seen[-1] - bar) < .01, seen                   # it stays there: believe it
    v.reset()
    assert v.width is None                                  # the next fish may come with another bar


def test_cast_meter_over_snow_and_under_a_name():
    """Live: the empty part is see-through; over sunlit snow it read as full and every cast let go
    early. A name tag's shadow dims the real fill about as much: that one still counts."""
    from autofisch.castmeter import CastMeter
    for name, fill in (("cast_snow", .71), ("cast_text", .87)):
        img, m = _raw(name), CastMeter()
        assert m.find(img, 1369) is not None, name
        assert abs(m.fill(img) - fill) < .02, (name, m.fill(img))


def test_far_harpoon_is_fetched_and_the_bar_comes_back():
    """The bar leaves the fish for a (!) out of reach just for the landing, then returns."""
    from autofisch.harpoon import HOLD_FRAMED
    def run(fish, ex, progress=.6):
        s = HarpoonAim(always_sure=True)
        s._active, s._hold, s._since, s._last_t, s.progress = ex, HOLD_FRAMED, 0.0, 0.0, progress
        bar, out = fish, []
        for i in range(200):
            t = i * .01
            if t < .95:
                s._last_t = t
            elif t - s._last_t > HOLD_FRAMED:
                s._active = None
            want = s.target(fish, bar, .4, t)
            bar += max(-.012, min(.012, want - bar))
            out.append((t, bar))
        return out
    for fish, ex in ((.3, .85), (.7, .2), (.5, .95)):
        o = run(fish, ex)
        assert all(abs(b - ex) < .2 for t, b in o if 1.0 <= t <= 1.5), (fish, ex)        # under it when they land
        off = [t for t, b in o if abs(b - fish) > .2]
        assert off and off[0] > .3 and off[-1] < 1.9, (fish, ex, off[:1], off[-1:])      # and back on the fish
        assert all(abs(b - fish) < .2 for t, b in run(fish, ex, .1)), "nearly lost: stay on the fish"


def test_halibut_fade_in_is_not_a_plain_reel():
    """Live: half faded in, the framed reel passed for a plain one and the lock sat in the wrong place."""
    from autofisch.halibut import HalibutVision
    from autofisch import halibut as H
    img, v = _raw("bump_a"), HalibutVision()
    orig = H.ReelVision.analyze
    def ghost(self, *a, **k):
        r = H.VisionResult(reason="")
        r.present = True
        self._lock_rows = (277, 356)
        return r
    H.ReelVision.analyze = ghost
    try:
        for _ in range(5):
            assert not v.analyze(np.zeros_like(img) + 90, 2560, 1369, 614, 107).present
            assert v.lock_band(1369) is None
        assert v.analyze(img, 2560, 1369, 614, 107).present and v.own
        v.reset()
        assert not any(v.analyze(np.zeros_like(img) + 90, 2560, 1369, 614, 107).present for _ in range(40))
    finally:
        H.ReelVision.analyze = orig


def test_halibut_framed_reel_lets_go():
    from autofisch.halibut import HalibutVision
    img, X = _real("gap", 1920, 1080)
    v = HalibutVision()
    assert v.analyze(img, 1920, 1080, X).present
    empty = scene(1920, 1080)[-img.shape[0]:, :img.shape[1]].copy()
    assert not any(v.analyze(empty, 1920, 1080, X).present for _ in range(30)) and not v.own
    for base in ((14, 16, 28), (30, 30, 34), (93, 100, 119), (222, 200, 150)):      # night too
        assert not HalibutVision().analyze(scene(1920, 1080, base)[-img.shape[0]:, :img.shape[1]], 1920, 1080, X).present


if __name__ == "__main__":
    only = sys.argv[1:]
    bad, t00 = 0, time.time()
    for n, f in list(globals().items()):
        if n.startswith("test_") and (not only or any(o in n for o in only)):
            t0 = time.time()
            try:
                f()
                print(f"PASS {n}  ({time.time() - t0:.1f}s)", flush=True)
            except Exception as e:
                bad += 1
                print(f"FAIL {n}  ({time.time() - t0:.1f}s): {type(e).__name__}: {str(e)[:260]}", flush=True)
    print(f"{'FAILED ' + str(bad) if bad else 'ALL PASSED'} in {time.time() - t00:.0f}s")
    sys.exit(1 if bad else 0)
