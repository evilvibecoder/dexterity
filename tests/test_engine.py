"""End-to-end tests of FischEngine._loop (Auto profile) against the fake game in fakegame.py.
    py tests/test_engine.py            all tests, in parallel processes
    py tests/test_engine.py name ...   just these, in this process
Exit code 0 = everything passed."""
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakegame import E, W, SAFETY, Rig, Sim, VEvent, config            # noqa: E402
from autofisch.state_machine import BotState as S                      # noqa: E402

TESTS = {}


def test(fn):
    TESTS[fn.__name__] = fn
    return fn


def eq(a, b, what):
    assert a == b, f"{what}: got {a!r}, expected {b!r}"


def quick(**kw):
    """A game with short reels, so tests stay fast."""
    d = dict(win_rate=0.65, lose_rate=0.30, shakes=3)
    d.update(kw)
    return Sim(**d)


def fish(n):
    return lambda r: r.tel.catches + r.tel.lost >= n


def at(sim, cond, action):
    """Run action once, the first time cond(sim) is true."""
    fired = []

    def h(t):
        if not fired and cond(sim):
            fired.append(t)
            action(t)
    sim.hooks.append(h)
    return fired


def later(sim, fired, delay, action):
    done = []

    def h(t):
        if fired and not done and t >= fired[0] + delay:
            done.append(t)
            action(t)
    sim.hooks.append(h)
    return done


def downs(r):
    return [e for e in r.events() if e[1] == "mouse" and e[2][0] & 2]


# ---------------------------------------------------------------------------------- 1. loop
def _soak(seed):
    s = quick(seed=seed, force_lose=lambda n: n % 5 == 0, bar_w=0.30)
    r = Rig(s, target_fps=60)
    ok = r.run(fish(16), vmax=250)
    assert ok, f"stuck: {r.tel}"
    eq((r.tel.catches, r.tel.lost), (s.won, s.fled), "caught/lost counters")
    assert s.fled >= 2 and s.won >= 12, (s.won, s.fled)
    assert not r.held(), "mouse left held"
    assert s.casts <= 17, f"{s.casts} casts for 16 fish"
    return f"{s.won} caught {s.fled} lost, {s.casts} casts, {r.elapsed / 16:.1f} s per fish"


@test
def preset_bar_size_changed_by_an_enchant():
    """The preset says 35 %, the enchanted rod has 60 %: still reeled."""
    s = quick(bar_w=0.60)
    r = Rig(s, expected_bar_width=0.35, detector_mode="rod:trident")
    assert r.run(fish(3), vmax=120), f"stuck: {r.tel}"
    eq((r.tel.catches, s.fled), (s.won, 0), "caught, lost")


def _other_rod(mode, width, bar_w=0.30):
    s = quick(bar_w=bar_w, shakes=1)
    r = Rig(s, expected_bar_width=width, detector_mode=mode)
    assert r.run(fish(2), vmax=90), f"stuck: {r.tel}"
    eq((r.tel.catches, s.fled), (s.won, 0), f"{mode}: caught, lost")


@test
def presets_read_other_rods_too_a():
    """Auto-equip is off and another rod is in the hand: its reel is read all the same."""
    _other_rod("pinion", 0.0)
    _other_rod("lullaby", 0.0)
    _other_rod("rod:heavens", 0.50, 0.25)


@test
def presets_read_other_rods_too_b():
    _other_rod("rod:lemonade_serenade", 0.50)
    _other_rod("rod:stellarwave_melody", 0.40)
    _other_rod("rod:trident", 0.35, 0.65)


@test
def equip_never_over_a_reel():
    """Started during a reel, or switched on during one: the bag stays shut until the fish is in."""
    for late in (False, True):
        s = quick(bar_w=0.40, win_rate=0.2, lose_rate=0.05, shakes=1)
        r = Rig(s, auto_equip=not late, equip_rod="zeus rod")
        if not late:
            s.casts = 1
            s.start_reel()
        over = []

        def hook(t):
            if s.phase == "reel":
                over.append(s.bag)
                if late:
                    r.cfg.auto_equip = True
        s.hooks.append(hook)
        assert r.run(fish(2), vmax=90), f"stuck: {r.tel}"
        eq((any(over), r.tel.catches), (False, s.won), "bag over the reel, caught")
        eq(any(k[1] == 0x32 for k in s.keys), not late, "the bag was used after it")


@test
def stop_in_the_bag_closes_it():
    s = quick()
    r = Rig(s, auto_equip=True, equip_rod="zeus rod")
    assert r.run(lambda r: s.bag and s.typed > 2, vmax=60), "the bag never opened"
    assert not s.bag, "the bag was left open"


class Oath(Sim):
    """Ruinous Oath on a perfect catch: the bar shrinks and turns red, slashes lie over the fish."""
    start_w, end_w, over, until = 0.38, 0.15, 7.0, -1.0

    def start_reel(self):
        super().start_reel()
        self.t0 = self.clock.t
        self.next = self.t0 + 1
        self.bar_w = self.start_w

    def reel_step(self, dt, t):
        self.bar_w = self.start_w + (self.end_w - self.start_w) * min(1, (t - self.t0) / self.over)
        super().reel_step(dt, t)
        if self.phase == "reel" and t >= self.next:
            self.until, self.lean = t + 0.3, float(self.rng.uniform(0.5, 1.2))
            self.next = t + float(self.rng.uniform(0.6, 1.8))

    def draw(self, out, ox, oy, rw, rh):
        if self.phase == "reel":
            k = min(1, (self.clock.t - self.t0) / self.over)
            c = int(245 - 115 * k)
            self.bar_rgb = (248, c, c) if abs(self.fish - self.bar) <= self.bar_w / 2 else (84, 73, 58)
            self.track_rgb = (40, 22, 18)
        super().draw(out, ox, oy, rw, rh)
        if self.phase == "reel" and self.clock.t < self.until:
            u, tw = rh / 1080, 1034 * rh / 1369
            cx, cy = rw / 2 - tw / 2 + self.fish * tw - ox, 0.857 * rh - oy
            for y in range(int(max(0, cy - 60 * u)), int(min(out.shape[0], cy + 60 * u))):
                h, x = (1 - abs(y - cy) / (62 * u)) * 9 * u, cx - (y - cy) * self.lean
                out[y, max(0, int(x - h)):max(0, int(x + h + 1))] = (60, 8, 4)


def _oath(**kw):
    from autofisch.controller import ReelController
    s = Oath(rect=(0, 0, 1280, 720), shakes=1, win_rate=0.07, lose_rate=0.10, **kw)
    r = Rig(s, detector_mode="rod:ruinous_oath")
    off, update = [], ReelController.update

    def look(self, det, now):
        if s.phase == "reel" and det.active and det.bar_center is not None:
            off.append(max(abs(det.bar_center - s.bar), abs(det.bar_width - s.bar_w)))
        return update(self, det, now)
    ReelController.update = look
    try:
        assert r.run(fish(2), vmax=120), f"stuck: {r.tel}"
    finally:
        ReelController.update = update
    eq((r.tel.catches, s.fled), (s.won, 0), "caught, lost")
    off = sorted(off)[int(len(off) * 0.97)]
    assert off < 0.01, f"the bar was read {off:.3f} off"
    assert min(s.reel_inside) > 0.9, s.reel_inside
    return f"bar at most {off:.4f} off, on the fish {min(s.reel_inside):.2f}"


@test
def shrinking_red_bar():
    return _oath()


@test
def shrinking_red_bar_quickly():
    return _oath(over=5.0, end_w=0.18, seed=3)


@test
def soak_a():
    return _soak(1)


@test
def soak_b():
    return _soak(2)


@test
def soak_c():
    return _soak(3)


@test
def lost_message():
    s = quick(force_lose=lambda n: True)
    r = Rig(s)
    seen = []
    r.run(lambda r: seen.append(r.tel.message) or (r.tel.lost >= 1 and r.tel.state == S.CASTING), vmax=60)
    eq(r.tel.lost, 1, "lost")
    assert not any("Caught" in m for m in r.messages), "a lost fish is announced as 'Caught!'"


# ---------------------------------------------------------------------------------- 2. shake
def _mode(mode, key="\\", **kw):
    s = quick(needs_nav=(mode == "navigation"), cooldown=0.2, **kw)   # the live game takes a cast right after a catch
    r = Rig(s, auto_shake_mode=mode, shake_nav_key=key)
    assert r.run(fish(3), vmax=80), f"stuck: {r.tel}"
    eq((r.tel.catches, s.casts), (3, 3), "catches, casts")
    assert not s.nav, "UI navigation left on"
    if mode == "navigation":
        eq(s.nav_taps, 6, "navigation key taps")
        used = {vk for _, vk in s.keys if vk != W.VK_RETURN}
        eq(used, {W.NAV_KEY_MAP[key]}, "nav key")
    if mode == "click":
        eq(s.click_hits, 9, "shake clicks")
    if mode in ("off", "click"):
        eq(s.keys, [], "keys pressed")
    return f"{r.elapsed:.0f} s for 3 fish"


for _n, _a in {"enter": ("enter",), "click": ("click",), "nav_backslash": ("navigation", "\\"),
               "nav_slash": ("navigation", "/"), "nav_semicolon": ("navigation", ";"),
               "nav_backtick": ("navigation", "`")}.items():
    TESTS["shake_" + _n] = (lambda a: lambda: _mode(*a))(_a)
TESTS["shake_off"] = lambda: _mode("off", shakes=0)


def _lemonade(n=4, **kw):
    d = dict(lemon=True, bar_w=0.48, win_rate=0.10, lose_rate=0.10)
    d.update(kw)
    r = Rig(Sim(**d), detector_mode="rod:lemonade_serenade")
    assert r.run(fish(n), vmax=400), f"stuck: {r.states[-4:]} {r.messages[-3:]}"
    s = r.sim
    eq((s.fled, r.tel.lost), (0, 0), "fish lost")
    eq(r.tel.catches, s.won, "catches counted")
    assert min(s.reel_inside) > 0.97, f"fish left the bar: {s.reel_inside}"
    return r, f"on the fish {min(s.reel_inside):.3f}, lemons {getattr(s, 'lemons_hit', 0)}/{getattr(s, 'lemons', 0)}"


@test
def lemonade_reel():
    r, info = _lemonade()
    assert getattr(r.sim, "lemons_hit", 0) >= 4, "never squeezed: " + info
    return info


@test
def lemonade_small_window_grace():
    """Smaller window, narrower bar, and a squeeze that survives short taps."""
    return _lemonade(rect=(0, 0, 1280, 720), bar_w=0.40, squeeze_grace=0.15, seed=5)[1]


@test
def lemonade_wide_full_hd():
    return _lemonade(rect=(0, 0, 1920, 1080), bar_w=0.72, seed=9)[1]


@test
def no_shake_prompt():
    out = []
    for m in ("enter", "navigation", "click"):
        s = quick(shakes=0)
        r = Rig(s, auto_shake_mode=m)
        assert r.run(fish(2), vmax=60), f"{m} stuck: {r.tel}"
        eq((r.tel.catches, s.casts, s.nav), (2, 2, False), m)
        out.append(m)
    return " ".join(out)


@test
def instant_catches():
    s = quick(shakes=5, shake_arm=0.35, outcome=lambda n: "instant" if n <= 3 else "reel")
    r = Rig(s)
    assert r.run(fish(1), vmax=90), r.tel
    eq((s.instants, s.casts, r.tel.catches), (3, 4, 1), "instants, casts, catches")
    return f"{r.elapsed / 4:.1f} s per cast"


@test
def no_bite_timeout():
    s = quick(outcome=lambda n: "nobite" if n <= 2 else "reel")
    r = Rig(s, wait_timeout_sec=6.0)
    assert r.run(fish(1), vmax=60), r.tel
    eq((s.casts, r.tel.catches), (3, 1), "casts, catches")
    waits = [t for t, st, _ in r.states if st == S.CASTING]
    gap = waits[1] - waits[0]
    assert 6.3 < gap < 7.2, gap
    return f"recast after {gap:.1f} s"


# ---------------------------------------------------------------------------------- 3. limits
@test
def max_catches_stops():
    s = quick()
    r = Rig(s, max_catches=2)
    r.run(lambda r: not r.eng.is_running, vmax=100)
    eq((r.tel.catches, s.casts, r.held()), (2, 2, False), "catches, casts, held")


@test
def max_catches_second_start():
    """Start again after 'stop after 2 catches' finished: it should fish 2 more, not 1."""
    s = quick()
    r = Rig(s, max_catches=2)
    r.run(lambda r: False, vmax=100)
    r.eng._stop = VEvent()
    r.run(lambda r: False, vmax=100)
    eq(r.tel.catches, 4, "total catches after two runs of 2")


@test
def session_minutes():
    s = quick()
    r = Rig(s, session_minutes=1, low_perf=True)
    t0 = s.clock.t
    r.run(lambda r: False, vmax=200)
    assert 60 <= r.elapsed < 75, r.elapsed
    eq((s.phase, r.held()), ("idle", False), "stopped between fish")
    assert any("session finished" in m for m in r.messages)
    return f"stopped at {r.elapsed:.0f} s after {r.tel.catches} fish"


@test
def unstick_rod_put_away():
    out = []
    for start in (None, 4):
        s = quick()
        s.slot = start
        r = Rig(s, unstick_after=2, wait_timeout_sec=5.0)
        assert r.run(fish(1), vmax=80), f"slot {start}: never recovered"
        eq(s.slot, 1, "slot in hand")
        out.append(f"{r.elapsed:.0f} s")
    return " / ".join(out)


@test
def unstick_keeps_rod():
    s = quick(outcome=lambda n: "nobite" if n <= 4 else "reel")
    r = Rig(s, unstick_after=2, wait_timeout_sec=4.0)
    assert r.run(fish(1), vmax=80), r.tel
    eq([vk for _, vk in s.keys if vk == 0x31], [], "presses of 1 with the rod out")


@test
def unstick_counts_in_a_row():
    """Instant catches prove the rod works: they must reset the no-bite streak."""
    s = quick(outcome=lambda n: "instant" if n % 2 == 0 else "nobite", shakes=5, shake_arm=0.35)
    r = Rig(s, unstick_after=2, wait_timeout_sec=9.0)

    # no-bite casts have no prompts here, so they really are dry
    r.run(lambda r: s.casts >= 5, vmax=120)
    assert not any("checking the rod" in m for m in r.messages), "rod check although every 2nd cast caught"


# ---------------------------------------------------------------------------------- 3b. focus
def _focus(phase, mode="enter", away=5.0, delay=0.15, **kw):
    s = quick(needs_nav=(mode == "navigation"), **kw)
    r = Rig(s, auto_shake_mode=mode, pause_when_unfocused=True)
    held_away = []
    lost = at(s, lambda s: s.casts >= (0 if phase == "charge" else 1) and s.phase == phase
              and s.clock.t - s.phase_t > delay, lambda t: setattr(s, "foreground", False))
    s.hooks.append(lambda t: held_away.append((round(t - lost[0], 2), s.lmb))
                   if lost and not s.foreground else None)
    later(s, lost, away, lambda t: setattr(s, "foreground", True))
    ok = r.run(fish(3), vmax=120)
    assert ok, f"stuck after focus came back ({phase}): {r.tel} nav={s.nav}"
    assert lost, "focus was never lost"
    assert "Paused - click back into Roblox to continue" in r.messages
    eq(s.stray, [], f"input sent to the other window ({phase})")
    late = [t for t, h in held_away if h]
    assert not late or max(late) < 0.6, f"mouse held {max(late)} s in the other window"
    assert not r.held()
    return s, r, (max(late) if late else 0.0)


@test
def focus_mid_cast():
    s, r, h = _focus("charge")
    return f"mouse released {h:.2f} s after focus loss"


@test
def focus_mid_reel():
    s, r, h = _focus("reel", away=0.8, win_rate=0.35, lose_rate=0.05)
    eq((r.tel.catches, r.tel.lost), (s.won, s.fled), "counters")
    return f"mouse released {h:.2f} s after focus loss, {s.won} caught"


@test
def focus_mid_reel_long():
    s, r, h = _focus("reel", away=20)
    eq(r.tel.catches + r.tel.lost, 3, "fish")


@test
def focus_waiting():
    s, r, h = _focus("shake", delay=0.02)
    return f"{s.casts} casts for 3 fish"


@test
def focus_waiting_between_prompts():
    """Coming back while no prompt shows must not count the time away as 'prompt gone'."""
    s = quick(shakes=6, shake_gap=1.2, shake_arm=0.5)
    r = Rig(s, pause_when_unfocused=True)
    lost = at(s, lambda s: s.phase == "gap" and s.left == 2, lambda t: setattr(s, "foreground", False))
    # the game waits too: hold the gap open while away
    s.hooks.append(lambda t: setattr(s, "phase_t", t) if lost and not s.foreground else None)
    later(s, lost, 6.0, lambda t: setattr(s, "foreground", True))
    assert r.run(fish(1), vmax=60), r.tel
    assert lost, "focus was never lost"
    eq(s.casts, 1, "casts (a second one throws away the fish)")


@test
def focus_waiting_nav():
    s, r, h = _focus("shake", mode="navigation", delay=0.02)
    eq((s.nav, s.casts), (False, 3), "nav left on, casts")


@test
def nav_stop_from_other_window():
    """Stop clicked in the macro's own window during UI navigation, then started again."""
    s = quick(needs_nav=True)
    r = Rig(s, auto_shake_mode="navigation")

    def blur(t):
        s.foreground = False
        r.eng._stop.set()
    at(s, lambda s: s.nav and s.phase == "shake", blur)
    r.run(lambda r: False, vmax=30)
    eq([x for x in s.stray if x[1] != "down"], [], "nav key typed into the other window")
    r.eng._stop = VEvent()
    assert r.run(fish(2), vmax=60), f"never fishes again after the restart (nav={s.nav})"


@test
def nav_window_gone():
    """Minimised (navigation stays on) and closed + reopened (navigation is off again)."""
    for closed in (False, True):
        s = quick(needs_nav=True)
        r = Rig(s, auto_shake_mode="navigation")

        def go(t):
            s.rect, s.minimised = None, not closed
            if closed:
                s.nav = False
                s.go("idle")
        f = at(s, lambda s: s.nav and s.phase == "shake", go)
        later(s, f, 4.0, lambda t: setattr(s, "rect", (100, 60, 1280, 720)))
        assert r.run(fish(2), vmax=80), f"closed={closed}: stuck, nav={s.nav}"
        eq(s.stray, [], "stray input")


# ---------------------------------------------------------------------------------- 3c. item
@test
def timed_item_keys():
    for key in "3456789":
        s = quick()
        r = Rig(s, timed_item=True, timed_item_key=key, timed_item_every_min=1.0)
        assert r.run(fish(1), vmax=60), (key, r.tel)
        eq([k for _, k in s.item_uses], [int(key)], f"item used, key {key}")
        eq(s.slot, 1, "rod back in hand")
    return "3-9 ok"


@test
def timed_item_refused():
    for key in ("0", "1", "2", "x", "12", "2 "):
        s = quick()
        r = Rig(s, timed_item=True, timed_item_key=key, timed_item_every_min=1.0)
        r.run(lambda r: s.phase == "shake", vmax=20)
        eq([hex(vk) for _, vk in s.keys if vk != W.VK_RETURN], [], f"keys pressed for slot {key!r}")
        eq((s.slot, s.bag), (1, False), "rod, bag")


@test
def timed_item_repeats():
    s = quick()
    r = Rig(s, timed_item=True, timed_item_key="5", timed_item_every_min=1.0, low_perf=True)
    r.run(lambda r: len(s.item_uses) >= 2, vmax=100)
    gap = s.item_uses[1][0] - s.item_uses[0][0]
    assert 60 <= gap < 72, gap
    return f"every {gap:.0f} s"


# ---------------------------------------------------------------------------------- 3d. window
def _window(change, back, phase="reel", delay=0.4, gone=3.0, n=3, **kw):
    d = dict(win_rate=0.35, lose_rate=0.04)
    d.update(kw)
    s = quick(**d)
    r = Rig(s)
    first = at(s, lambda s: s.phase == phase and s.clock.t - s.phase_t > delay and s.casts >= 1, change(s))
    if back:
        later(s, first, gone, back(s))
    held = []
    s.hooks.append(lambda t: held.append(t - first[0]) if first and s.rect is None and s.lmb else None)
    assert r.run(fish(n), vmax=150), f"stuck: {r.tel}"
    assert first
    eq((r.tel.catches, r.tel.lost, r.held()), (s.won, s.fled, False), "caught, lost, held")
    return s, r, (max(held) if held else 0.0)


@test
def roblox_minimised_mid_reel():
    s, r, h = _window(lambda s: lambda t: setattr(s, "rect", None),
                      lambda s: lambda t: setattr(s, "rect", (100, 60, 1280, 720)), gone=1.5)
    assert h < 0.8, f"mouse held {h:.2f} s with the window gone"
    return f"released after {h:.2f} s, {s.won} caught"


@test
def roblox_closed_mid_reel():
    def close(s):
        def f(t):
            s.rect = None
            s.go("idle")
        return f
    s = quick()
    r = Rig(s)
    f = at(s, lambda s: s.phase == "reel" and s.clock.t - s.phase_t > 0.5, close(s))
    later(s, f, 30, lambda t: setattr(s, "rect", (0, 0, 1280, 720)))
    assert r.run(lambda r: s.won >= 2 and s.phase == "idle", vmax=90), f"stuck: {r.tel}"
    assert "Roblox window not found" in r.messages and not r.held()
    return f"back fishing, {r.tel.catches} caught {r.tel.lost} lost"


@test
def window_moved_mid_reel():
    s, r, _ = _window(lambda s: lambda t: setattr(s, "rect", (400, 300, 1280, 720)), None)
    return f"{s.won} caught {s.fled} lost"


@test
def window_resized_mid_reel():
    s, r, _ = _window(lambda s: lambda t: setattr(s, "rect", (0, 0, 1600, 900)), None)
    return f"{s.won} caught {s.fled} lost"


@test
def window_resized_waiting():
    s, r, _ = _window(lambda s: lambda t: setattr(s, "rect", (0, 0, 1100, 640)), None, phase="lured",
                      delay=0.2)
    return f"{s.won} caught {s.fled} lost"


# ---------------------------------------------------------------------------------- 4. options
@test
def preview_no_input():
    s = quick()
    r = Rig(s, lower_graphics=True, zoom_in_start=True, auto_equip=True, timed_item=True,
            pause_when_unfocused=True, perfect_cast=True, session_minutes=1)
    s.start_reel()
    s.win_rate = s.lose_rate = 0.02
    seen = []
    r.run(lambda r: seen.append(r.tel.detection.active) or s.clock.t > 1006, preview=True)
    eq(len(r.events()), 0, "input events in preview")
    assert sum(seen) > 0.8 * len(seen), "preview did not show the minigame"


@test
def low_perf():
    s = quick(grab_ms=8)
    r = Rig(s, low_perf=True)
    assert r.run(fish(4), vmax=90), r.tel
    eq((r.tel.catches, r.eng.debug_dir), (4, None), "catches, debug dir")
    return f"{min(s.reel_inside):.0%} on the fish"


@test
def slow_pc_latency():
    s = quick(grab_ms=22, win_rate=0.3)
    r = Rig(s, low_perf=True)
    assert r.run(fish(4), vmax=120), r.tel
    assert r.tel.catches >= 3, r.tel
    return f"{r.tel.catches}/4 caught, {min(s.reel_inside):.0%} worst time on the fish"


@test
def graphics_and_zoom():
    s = quick()
    r = Rig(s, lower_graphics=True, zoom_in_start=True)
    assert r.run(fish(2), vmax=60), r.tel
    eq((s.f10, s.wheel, s.shift), (10, 23, False), "Shift+F10 steps, wheel, shift up")


@test
def perfect_cast_meter():
    s = quick(meter=True)
    r = Rig(s, perfect_cast=True)
    assert r.run(fish(4), vmax=90), r.tel
    f = s.fills[:4]
    assert min(f) >= 0.85, f
    assert r.tel.perfect_casts >= 4, r.tel.perfect_casts
    return "released at " + " ".join(f"{x:.2f}" for x in f)


@test
def quick_recast_without_perfect_cast():
    """Perfect cast off: cast again right after a catch, meter seen or not. A game that ignores such
    early clicks gets the normal wait back after two of them."""
    out = []
    for cooldown, meter in ((0.2, True), (0.2, False), (0.9, True), (0.9, False)):
        s = quick(meter=meter)
        s.cooldown = cooldown
        r = Rig(s, perfect_cast=False)
        ends, gaps, last = [], [], ["idle"]

        def hook(t):
            if s.phase != last[0]:
                if last[0] == "reel":
                    ends.append(t)
                if s.phase == "charge" and ends:
                    gaps.append(t - ends[-1])
                last[0] = s.phase
        s.hooks.append(hook)
        assert r.run(fish(7), vmax=120), (cooldown, r.tel)
        eq((s.casts, r.tel.lost), (7, 0), f"casts, lost with cooldown {cooldown}")
        slow = [g for g in gaps if g > 1.8]
        assert len(slow) == (0 if cooldown < 0.5 else 2) and max(gaps) < 7, (cooldown, gaps)
        assert max(gaps[-3:]) < (0.45 if cooldown < 0.5 else 1.8), (cooldown, gaps)
        out.append(f"{cooldown} -> {gaps[-1]:.2f} s")
    return ", ".join(out)


@test
def quick_cast_taps():
    """Quick cast: a short tap, right after the catch. Taps the game ignores get longer."""
    out = []
    for need in (0.0, 0.25):
        s = quick()
        s.cooldown = 0.2
        r = Rig(s, perfect_cast=False, quick_cast=True, recast_delay_sec=1.25)
        up, orig, tries = [], s.on_mouse, []

        def mouse(flags, dx, dy, data):
            if flags & W.MOUSEEVENTF_LEFTDOWN and s.phase == "idle":
                up.append(s.clock.t)
            if flags & W.MOUSEEVENTF_LEFTUP and s.phase == "charge":
                held = s.clock.t - s.phase_t
                tries.append(held)
                if held < need:
                    s.go("idle"); s.phase_t -= 9; s.lmb = False
                    return
            orig(flags, dx, dy, data)
        s.on_mouse = mouse
        assert r.run(fish(5), vmax=90), (need, r.tel)
        eq((s.casts, r.tel.lost), (5, 0), "casts, lost")
        assert max(tries) < 0.32 and len(tries) == (5 if not need else 6), tries
        out.append(" ".join(f"{t:.2f}" for t in tries))
    return " | ".join(out)


@test
def ignored_cast_is_repeated_soon():
    """The game ignores the first click after a catch: cast again, don't sit out the 20 s wait."""
    out = []
    for mode in ("enter", "navigation", "click"):
        s = quick(meter=True, needs_nav=(mode == "navigation"))
        s.cooldown = 3.0
        r = Rig(s, perfect_cast=True, auto_shake_mode=mode)
        assert r.run(fish(3), vmax=75), (mode, r.tel)
        n = sum("didn't go out" in m for m in r.messages)
        assert n >= 1, (mode, "no quick recast", r.messages[-12:])
        eq(s.casts, 3, mode + " casts")
        out.append(f"{mode} {s.clock.t - 1000:.0f} s")
    return ", ".join(out)


@test
def perfect_cast_no_meter():
    s = quick(meter=False)
    r = Rig(s, perfect_cast=True)
    assert r.run(fish(2), vmax=60), r.tel
    eq((s.casts, r.tel.last_cast_fill), (2, None), "casts, fill")
    c = [t for t, st, _ in r.states if st == S.WAITING][0] - 1000
    assert c < 1.6, c
    return f"cast went out after {c:.1f} s"


# ---------------------------------------------------------------------------------- 5. stop/start
def _real(**cfg):
    s = Sim(real=True, win_rate=0.02, lose_rate=0.0)
    return s, Rig(s, **cfg)


@test
def stop_in_every_state():
    out = {}
    for name, want, cfg in (("casting", lambda s: s.phase == "charge", {}),
                            ("waiting", lambda s: s.phase == "shake", {}),
                            ("nav", lambda s: s.nav, {"auto_shake_mode": "navigation"}),
                            ("reeling", lambda s: s.phase == "reel" and s.clock.t - s.phase_t > 1, {}),
                            ("no window", None, {}),
                            ("graphics", lambda s: s.f10 >= 1, dict(lower_graphics=True, zoom_in_start=True)),
                            ("item", lambda s: len(s.item_uses) > 0, dict(timed_item=True))):
        s, r = _real(**cfg)
        if want is None:
            s.rect = None
        r.eng.start()
        th = r.eng._thread
        t0 = time.time()
        while time.time() - t0 < 8 and not (want(s) if want else time.time() - t0 > 0.4):
            time.sleep(0.003)
        t0 = time.time()
        r.eng.stop()
        out[name] = time.time() - t0
        assert not th.is_alive(), f"{name}: thread still running after stop()"
        n = len(r.events())
        time.sleep(0.15)
        eq(len(r.events()), n, f"{name}: input after stop()")
        assert not r.held() and not s.nav and not s.shift, name
        eq(r.eng.get_telemetry().state, S.STOPPED, name)
    return ", ".join(f"{k} {v:.2f}s" for k, v in out.items())


class NextFish(Sim):
    """A rod that hooks the next fish by itself, and wins with the bar not quite full (Krampus Kutter)."""
    gap, double = 0.9, True

    def reel_step(self, dt, t):
        super().reel_step(dt, t)
        if self.phase == "reel" and self.prog >= 0.90:
            self.won += 1
            self.reel_inside.append(1.0)
            self.go("idle")
            if self.double and self.won % 2:
                self.again = t + self.gap

    def update(self, t):
        if getattr(self, "again", None) and t >= self.again:
            self.again = None
            self.start_reel()
            self.prog = 0.1
        super().update(t)


@test
def next_fish_by_itself_counts():
    s = NextFish(win_rate=0.65, lose_rate=0.30, shakes=3, bar_w=0.5)
    r = Rig(s)
    assert r.run(fish(6), vmax=150), (r.tel, s.won, s.casts)
    eq((r.tel.catches, r.tel.lost), (s.won, s.fled), "caught/lost counters")
    eq(s.casts, 3, "casts for 6 fish")


@test
def a_flash_is_no_second_fish():
    s = quick(bar_w=0.5)
    s.flash = lambda t: s.phase == "reel" and s.prog > 0.6 and (t * 1.3) % 1.0 < 0.5
    r = Rig(s)
    r.run(fish(4), vmax=150)
    eq(r.tel.catches, s.won, "catches")


def _stopped(text, prog, last=None, first_fish=False):
    """Stop is pressed while the bar is at prog; text = what the game shows from 0.5 s later on."""
    from autofisch.screentext import Line
    s = quick(bar_w=0.5)
    r = Rig(s)
    hit = []
    r.eng.judge.reader = lambda img, k: [Line(t, 0, 0, 1, 1) for t in (text if hit and time.time() > hit[0] + .5 else [])]
    r.eng.judge.trust = True
    if last is not None:
        r.eng.judge._last = time.perf_counter() - last

    def until(r):
        if s.phase == "reel" and s.prog >= prog and s.clock.t - s.phase_t > .8:
            hit.append(time.time())
            return True
    assert r.run(until, vmax=60)
    t = time.time()
    while r.eng.judge.counting and time.time() < t + 6:
        time.sleep(.02)
    return r.tel.catches, r.tel.lost


@test
def stop_right_after_the_fish():
    me, old = "You just caught a Giant Trout at 10.8kg", "You just caught a Nice Red Snapper"
    eq(_stopped([me], .72), (1, 0), "caught while stopping")
    eq(_stopped([], .72), (0, 0), "stopped in the middle, nothing caught")
    eq(_stopped([], .96), (0, 0), "nearly full, but the game says nothing")
    eq(_stopped([old], .6, last=5), (0, 0), "only the text of the fish before")
    eq(_stopped([old, me], .6, last=5), (1, 0), "both texts")
    eq(_stopped(["Extra! Your Smudge caught a Tire"], .72), (0, 0), "the pet's")


@test
def start_again_right_after():
    from autofisch.screentext import Line
    s = quick(bar_w=0.5)
    r = Rig(s)
    r.eng.judge.reader = lambda img, k: [Line("You just caught a Cod", 0, 0, 1, 1)] if s.phase == "idle" else []
    r.run(lambda r: s.phase == "reel" and s.prog > .7, vmax=60)
    r.eng._stop = VEvent()
    t = time.time()
    r.eng.start()
    assert time.time() - t < 2, "start waits for the count"
    r.eng._stop.set()
    r.eng.stop()


@test
def start_stop_spam():
    s, r = _real()
    before = threading.active_count()
    for i in range(40):
        r.eng.start(preview_only=(i % 5 == 4))
        r.eng.start()
        time.sleep(0.01 * (i % 8))
        r.eng.stop()
        r.eng.stop()
        assert not r.held(), i
    assert threading.active_count() <= before, "threads left over"


@test
def stop_during_equip_then_start():
    """Stop while auto-equip types a long rod name, then start Preview right away (what the
    Preview button does): the old fishing thread must not come back to life."""
    s, r = _real(auto_equip=True, equip_rod="rod of the forgotten fang of the eternal king")
    r.eng.start()
    old = r.eng._thread
    t0 = time.time()
    while not s.typed and time.time() - t0 < 8:
        time.sleep(0.005)
    assert s.typed, "bag never opened"
    r.eng.stop()
    r.eng.start(preview_only=True)
    time.sleep(0.3)
    n = len(r.events())
    time.sleep(2.5)
    alive, sent = old.is_alive(), len(r.events()) - n
    r.eng.stop()
    old.join(5)
    assert not alive, "two engine threads at once"
    eq(sent, 0, "input while only Preview is on")


# ---------------------------------------------------------------------------------- 5b. errors
def _errors(phase, mode="enter", secs=1.5, **kw):
    s = quick(win_rate=0.35, lose_rate=0.05, needs_nav=(mode == "navigation"))
    r = Rig(s, auto_shake_mode=mode, **kw)
    first = at(s, lambda s: s.phase == phase and s.clock.t - s.phase_t > 0.25, lambda t: None)
    s.grab_error = lambda t: bool(first) and t - first[0] < secs
    held = []
    s.hooks.append(lambda t: held.append(s.lmb) if first and 0.8 < t - first[0] < secs else None)
    ok = r.run(fish(2), vmax=100)
    assert ok, f"did not survive capture errors in {phase}/{mode}: {r.tel.message}"
    assert not any(held), f"mouse held while the screen can't be read ({phase})"
    eq((r.tel.catches, r.tel.lost), (s.won, s.fled), "caught, lost")


@test
def capture_errors_waiting():
    for m in ("enter", "navigation"):
        _errors("shake", m)


@test
def capture_errors_click_mode():
    # only the full-window grab fails: that is the one click mode uses to find the prompt
    s = quick()
    r = Rig(s, auto_shake_mode="click")
    fails = []
    orig = s.grab

    def grab(left, top, w, h):
        if h == s.rect[3] and s.phase == "shake" and len(fails) < 1:
            fails.append(1)
            raise RuntimeError("BitBlt failed (fake)")
        return orig(left, top, w, h)
    s.grab = grab
    assert r.run(fish(2), vmax=60), f"macro stopped: {r.tel.message}"


@test
def capture_errors_reeling():
    held_at_error = 0
    for seed in range(1, 5):                      # some runs lose the screen while holding
        s = quick(win_rate=0.35, lose_rate=0.05, seed=seed)
        r = Rig(s)
        first = at(s, lambda s: s.phase == "reel" and s.lmb and s.clock.t - s.phase_t > 0.4, lambda t: None)
        s.grab_error = lambda t: bool(first) and t - first[0] < 2.0
        held = []
        s.hooks.append(lambda t: held.append(t - first[0]) if first and t - first[0] < 2.0 and s.lmb else None)
        assert r.run(fish(1), vmax=60), r.tel
        worst = max(held) if held else 0
        assert worst < 0.6, f"mouse held {worst:.1f} s while the screen can't be read"


@test
def capture_errors_casting():
    _errors("charge", perfect_cast=True)


# ---------------------------------------------------------------------------------- 6. relock
@test
def relock_slide_in_and_flash():
    """The minigame slides into place and flashes: the strict detector swaps with its spare when
    SteadyReel can't help, and with SteadyReel the readings stay just as right."""
    from autofisch import vision as V
    need, small = E.SteadyReel.NEED, V.SMALL_W
    E.SteadyReel.NEED = 10 ** 9
    V.SMALL_W = 0                               # the look at the doubled picture would help it, too
    small_h, V.SMALL_H = V.SMALL_H, 0
    try:
        n = _slide_and_flash(rect=(0, 0, 1280, 720))
    finally:
        E.SteadyReel.NEED = need
        V.SMALL_W, V.SMALL_H = small, small_h
    assert n >= 2, "the spare detector was never used"
    _slide_and_flash()
    return f"{n} detectors used without SteadyReel"


def _slide_and_flash(**kw):
    s = quick(slide_in=0.6, win_rate=0.35, shakes=1, **kw)
    s.flash = lambda t: s.phase == "reel" and 1.0 < t - s.phase_t < 1.3
    r = Rig(s)
    swaps = []
    orig = E.ReelVision.analyze
    used = []

    def analyze(self, img, w, h, rx, row_off=0):
        vr = orig(self, img, w, h, rx, row_off)
        if vr.present and s.phase == "reel" and s.clock.t - s.phase_t > s.slide_in + 0.05:
            cy = (0.5 * sum(vr.track_rows) + row_off + int(h * 0.66)) / h
            used.append((cy, vr.det.fish_x - s.fish, vr.det.bar_center - s.bar))
        if self.require_dark and vr.present and row_off == 0 and s.phase == "reel":
            swaps.append(id(self))
        return vr
    E.ReelVision.analyze = analyze
    try:
        assert r.run(fish(6), vmax=120), r.tel
    finally:
        E.ReelVision.analyze = orig
    eq((r.tel.catches, r.tel.lost, s.casts), (6, 0, 6), "caught, lost, casts")
    assert max(abs(c - 0.857) for c, _, _ in used) < 0.004, "track found at the wrong height"
    assert max(max(abs(f), abs(b)) for _, f, b in used) < 0.03, "fish / bar read wrong"
    return len(set(swaps))


@test
def harpoons_only_with_the_halibut_profile():
    """Lava and gold gear look like (!) badges: no other rod may look for them."""
    from autofisch.harpoon import HarpoonAim
    orig, seen = HarpoonAim.look, []

    def lava(self, strip, fish_x, now, track_rgb=None, framed=0):   # a badge at the far right, every time
        seen.append(now)
        self._active, self._last_t, self.confirmed = 0.95, now, 9
    HarpoonAim.look = lava
    try:
        for mode in ("auto", "rod:kraken", "pinion", "halibut_harpoon"):
            seen.clear()
            r = Rig(quick(slide_in=0.4, win_rate=0.5), detector_mode=mode)
            r.run(fish(1), vmax=40)
            assert bool(seen) == (mode == "halibut_harpoon"), (mode, len(seen))
            assert mode in ("halibut_harpoon", "pinion") or r.tel.catches == 1, (mode, r.tel)
    finally:
        HarpoonAim.look = orig


@test
def harpoon_strip_offset():
    """The strip above the track must come from the right screen rows (img_oy), and share one
    capture with the reel: every extra capture costs ~11 ms on a real PC."""
    s = quick(slide_in=0.4, win_rate=0.5, rect=(137, 91, 1280, 720))
    s.flash = lambda t: s.phase == "reel" and 0.8 < t - s.phase_t < 1.0
    r = Rig(s, detector_mode="halibut_harpoon")
    got, grabs, last = [], [0], [None]
    orig = s.grab
    th = 42 * 720 / 1369
    top_track = 91 + 0.857 * 720 - th / 2 - th // 4       # Halibut's strip ends just above the track

    def grab(left, top, w, h):
        im = orig(left, top, w, h)
        if 40 < h < 75 and 400 < w < 600 and s.phase == "reel" and s.clock.t - s.phase_t > 0.5:
            grabs[0] += 1
        last[0] = (left, top, np.frombuffer(im.bgra, np.uint8).reshape(im.height, im.width, 4)[..., 2::-1])
        return im
    s.grab = grab
    import numpy as np
    from autofisch.harpoon import HarpoonAim
    look = HarpoonAim.look

    def spy(self, strip, *a, **k):
        if strip is not None and s.phase == "reel" and s.clock.t - s.phase_t > 0.5:
            left, top, im = last[0]
            h = strip.shape[0]
            for y in range(im.shape[0] - h + 1):          # where on screen was it?
                x = next((x for x in range(im.shape[1] - strip.shape[1] + 1)
                          if (im[y, x:x + strip.shape[1]] == strip[0]).all()), None)
                if x is not None and (im[y:y + h, x:x + strip.shape[1]] == strip).all() \
                        and abs(top + y + h - top_track) <= 2.5:
                    got.append((top + y + h, left + x))
                    break
            else:
                got.append((-1, -1))
        return look(self, strip, *a, **k)
    HarpoonAim.look = spy
    try:
        assert r.run(fish(3), vmax=60), r.tel
    finally:
        HarpoonAim.look = look
    assert len(got) > 50, len(got)
    assert grabs[0] <= 0.05 * len(got), f"{grabs[0]} of {len(got)} strips had their own capture"
    bad = [g for g in got if abs(g[0] - top_track) > 2.5]
    assert not bad, f"{len(bad)}/{len(got)} strips off, e.g. {bad[:3]} vs {top_track:.1f}"
    return f"{len(got)} strips, all within 2.5 px, {grabs[0]} with their own capture"


def run_one(name):
    t0 = time.time()
    try:
        return name, True, TESTS[name]() or "", time.time() - t0
    except AssertionError as e:
        return name, False, str(e)[:400], time.time() - t0
    except Exception:
        return name, False, traceback.format_exc()[-900:], time.time() - t0


def main():
    names = sys.argv[1:]
    t0 = time.time()
    if names:
        results = [run_one(n) for n in names]
    else:
        from concurrent.futures import ProcessPoolExecutor
        # stop-time tests want a quiet machine: run them alone at the end
        solo = [n for n in TESTS if n.startswith(("stop_", "start_stop"))]
        with ProcessPoolExecutor(max_workers=max(2, min(10, (os.cpu_count() or 4) - 2)),
                                 max_tasks_per_child=1) as ex:
            results = list(ex.map(run_one, [n for n in TESTS if n not in solo]))
        results += [run_one(n) for n in solo]
    bad = 0
    for name, ok, info, sec in results:
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name:32s} {sec:5.1f}s  {info}")
    print(f"{len(results) - bad}/{len(results)} passed in {time.time() - t0:.0f} s")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
