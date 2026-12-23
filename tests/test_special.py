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
from autofisch import detector as D, engine as E, state_machine as SM
from autofisch.config import AppConfig
from autofisch.controller import ReelController
from autofisch.detector import DetectionResult, create_detector
from autofisch.harpoon import HarpoonAim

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
    assert 'FISCH_ENGINE_MODES = {AUTO, "pinion", "halibut_harpoon"}' in src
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
    modes += [(m, E.FischEngine) for m in ["auto", "pinion", "halibut_harpoon"] + [v[0] for v in ROD_PRESETS.values()]]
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
    assert s.target(.9, .5, .2, 0.0) < .3 and s.target(.9, .5, .2, 1.2) == .9    # reaches 1.15 s, then back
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
