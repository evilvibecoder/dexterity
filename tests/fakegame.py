"""A fake Fisch for engine tests: renders frames, reacts to the engine's (blocked) input, and runs
on a virtual clock so minutes of fishing take seconds. No real screen, mouse or window is used."""
import math
import os
import sys
import threading
import time as real_time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from autofisch import SAFETY                                         # noqa: E402  (input lock)
from autofisch import engine as E, win32_utils as W                   # noqa: E402
from fakelemon import GREEN, PINK, YELLOW, lemon as draw_lemon        # noqa: E402
from autofisch.config import AppConfig                                # noqa: E402

NAV_VKS = set(W.NAV_KEY_MAP.values())
_orig = dict(user32=W.user32)


class VClock:
    """Stands in for the `time` module inside engine / win32_utils."""
    def __init__(self, sim, real=False):
        self.t, self.sim, self.real = 1000.0, sim, real
        self.owner = None                                 # only this thread moves the clock

    def _adv(self, dt):
        if self.owner is None or threading.get_ident() == self.owner:
            self.t += dt
            self.sim.update(self.t)

    def perf_counter(self):
        if self.real:
            self.t = real_time.perf_counter()
            self.sim.update(self.t)
            return self.t
        self._adv(2e-6)
        return self.t

    monotonic = perf_counter

    def sleep(self, s):
        if self.real:
            real_time.sleep(s)
        else:
            self._adv(max(0.0, s))

    def time(self):
        return 1.7e9 + self.t

    def strftime(self, *a):
        return real_time.strftime(*a)


class VEvent(threading.Event):
    """Stop flag whose wait() uses the virtual clock."""
    clock = None

    def wait(self, timeout=None):
        if self.clock is None or self.clock.real:
            return super().wait(timeout)
        end = self.clock.t + (timeout or 0)
        while not self.is_set() and self.clock.t < end:
            self.clock.sleep(min(0.01, end - self.clock.t) + 1e-9)
        return self.is_set()


class _User32:
    """Passes everything on to the safety-locked user32, and lets the simulator see the input."""
    def __init__(self, inner, sim):
        self._inner, self._sim = inner, sim

    def SendInput(self, n, ref, size):
        r = self._inner.SendInput(n, ref, size)                       # recorded by the lock
        i = ref._obj
        if i.type == 0:
            self._sim.on_mouse(i.mi.dwFlags, i.mi.dx, i.mi.dy, i.mi.mouseData)
        else:
            vk = int(self._inner.MapVirtualKeyW(i.ki.wScan, 1))       # scan code -> key
            self._sim.on_key(vk, bool(i.ki.dwFlags & W.KEYEVENTF_KEYUP))
        return r

    def GetSystemMetrics(self, n):
        return {76: 0, 77: 0, 78: 4000, 79: 2500, 0: 4000, 1: 2500}.get(n, 0)

    def __getattr__(self, n):
        return getattr(self._inner, n)


class _Shot:
    def __init__(self, rgb):
        self.height, self.width = rgb.shape[:2]
        out = np.zeros((self.height, self.width, 4), np.uint8)
        out[:, :, 0], out[:, :, 1], out[:, :, 2] = rgb[:, :, 2], rgb[:, :, 1], rgb[:, :, 0]
        self.bgra = out.tobytes()


class _MSS:
    def __init__(self, sim):
        self.sim = sim

    def mss(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def close(self):
        pass

    def grab(self, m):
        return self.sim.grab(m["left"], m["top"], m["width"], m["height"])


class Sim:
    def __init__(self, rect=(100, 60, 1280, 720), real=False, seed=1, **kw):
        self.rect = rect                    # None = closed / minimised
        self.foreground = True
        self.minimised = False
        self.clock = VClock(self, real)
        self.last = self.clock.t
        self.rng = np.random.default_rng(seed)
        self.cursor = (0, 0)
        # knobs
        self.shakes = 3                     # prompts before the bite
        self.shake_first = 0.6
        self.shake_arm = 0.0                # a prompt ignores input this long (it is growing in)
        self.shake_gap = 0.25               # pause between a hit and the next prompt
        self.bite_delay = 0.5
        self.outcome = lambda n: "reel"     # "reel" | "instant" | "nobite" for cast number n
        self.fish_speed = 1.0
        self.win_rate, self.lose_rate = 0.30, 0.18
        self.force_lose = lambda n: False
        self.bar_w = 0.40
        self.needs_nav = False
        self.meter = False
        self.grab_ms = 3.0
        self.grab_error = lambda t: False
        self.hooks = []                     # callables(t) run on every clock step
        self.slide_in = 0.0
        self.bar_rgb, self.track_rgb = (240, 240, 240), (22, 24, 30)
        self.flash = lambda t: False        # True = the minigame can't be seen
        self.meter_period = 0.9
        self.cooldown = 0.9                 # clicks do nothing this long after a fish (as in Fisch)
        self.no_bite_without_rod = True
        self.lemon = False                  # Lemonade Serenade: holding squeezes the bar
        self.squeeze_grace = 0.0            # s of letting go that a squeeze survives
        self.__dict__.update(kw)
        # state
        self.phase, self.phase_t = "idle", self.clock.t
        self.slot = 1                       # what's in hand (None = nothing)
        self.item_uses = []
        self.lmb = False
        self.nav = False
        self.nav_taps = 0
        self.keys = []
        self.shift = False
        self.f10 = 0
        self.wheel = 0
        self.casts = 0
        self.won = self.fled = self.instants = 0
        self.cancelled_reels = 0
        self.stray = []                     # input sent while another window was in front
        self.click_hits = 0
        self.fills = []
        self.reel_inside = []
        self.prompt = None
        self.bag = False
        self.grabs = 0
        self._bg = {}

    # ------------------------------------------------------------------ rendering
    def bg(self, w, h):
        if (w, h) not in self._bg:
            r = np.random.default_rng(7)
            # smooth scenery with a few hard edges (the real scene is not pixel noise)
            small = r.integers(95, 175, (h // 60 + 3, w // 60 + 3, 3)).astype(np.float32)
            yy, xx = np.arange(h) / 60.0, np.arange(w) / 60.0
            y0, x0 = yy.astype(int), xx.astype(int)
            fy, fx = (yy - y0)[:, None, None], (xx - x0)[None, :, None]
            big = (small[y0][:, x0] * (1 - fy) * (1 - fx) + small[y0 + 1][:, x0] * fy * (1 - fx)
                   + small[y0][:, x0 + 1] * (1 - fy) * fx + small[y0 + 1][:, x0 + 1] * fy * fx)
            big[:, w // 3:w // 3 + w // 40] -= 25
            big[int(h * 0.72):int(h * 0.735)] -= 20
            big = big + r.normal(0, 0.8, (h, w, 1))
            self._bg[(w, h)] = np.clip(big, 0, 255).astype(np.uint8)
        return self._bg[(w, h)]

    def grab(self, left, top, w, h):
        self.grabs += 1
        if not self.clock.real:
            self.clock._adv(self.grab_ms / 1000.0)
        if self.grab_error(self.clock.t):
            raise RuntimeError("BitBlt failed (fake)")
        out = np.zeros((h, w, 3), np.uint8)
        if self.rect is None:
            return _Shot(out)
        rx, ry, rw, rh = self.rect
        ox, oy = left - rx, top - ry
        x0, x1, y0, y1 = max(0, ox), min(rw, ox + w), max(0, oy), min(rh, oy + h)
        if x1 > x0 and y1 > y0:
            out[y0 - oy:y1 - oy, x0 - ox:x1 - ox] = self.bg(rw, rh)[y0:y1, x0:x1]
        self.draw(out, ox, oy, rw, rh)
        return _Shot(out)

    def draw(self, out, ox, oy, rw, rh):
        t = self.clock.t

        def box(x0, y0, x1, y1, col, a=1.0):
            X0, X1 = max(0, int(round(x0)) - ox), min(out.shape[1], int(round(x1)) - ox)
            Y0, Y1 = max(0, int(round(y0)) - oy), min(out.shape[0], int(round(y1)) - oy)
            if X1 > X0 and Y1 > Y0:
                if a >= 1:
                    out[Y0:Y1, X0:X1] = col
                else:
                    out[Y0:Y1, X0:X1] = (out[Y0:Y1, X0:X1] * (1 - a) + np.array(col) * a).astype(np.uint8)
        # hotbar: 9 slots, white outline round the one in hand
        s = int(0.036 * rw)
        pitch = s + max(2, int(rw * 0.0012))
        for k in range(1, 10):
            cx = rw / 2 + (k - 5) * pitch
            x0, y1 = cx - s / 2, rh - 6
            box(x0, y1 - s, x0 + s, y1, (40, 40, 45))
            if k == self.slot:
                for b in ((x0, y1 - s, x0 + s, y1 - s + 2), (x0, y1 - 2, x0 + s, y1),
                          (x0, y1 - s, x0 + 2, y1), (x0 + s - 2, y1 - s, x0 + s, y1)):
                    box(*b, (250, 250, 250))
        if self.bag:
            box(0.2 * rw, 0.15 * rh, 0.8 * rw, 0.8 * rh, (60, 40, 90))
            for i in range(int(self.typed)):
                box(0.58 * rw + i * 8, 0.235 * rh, 0.58 * rw + i * 8 + 5, 0.255 * rh, (255, 255, 255))
        if self.prompt is not None and self.phase == "shake":
            px, py = self.prompt[0] * rw, self.prompt[1] * rh
            # sizes measured on real prompts: blue ring, dim inside, thin white letters
            for r, col in ((0.0595 * rh, (110, 200, 255)), (0.0535 * rh, (18, 18, 22))):
                for dy in range(int(-r), int(r) + 1):
                    half = math.sqrt(max(0, r * r - dy * dy))
                    box(px - half, py + dy, px + half, py + dy + 1, col)
            for i in range(-5, 6):                          # "SHAKE" lettering
                box(px + i * 0.0072 * rh - 1, py - 0.010 * rh, px + i * 0.0072 * rh + 1,
                    py + 0.010 * rh, (252, 252, 252))
        if self.phase == "charge" and self.meter:
            x, y0, y1 = 0.56 * rw, 0.36 * rh, 0.60 * rh
            wd = max(8, 0.010 * rh)
            box(x - 2, y0 - 2, x + wd + 2, y1 + 2, (8, 8, 8))
            box(x, y0, x + wd, y1, (70, 70, 72))
            box(x, y1 - self.power() * (y1 - y0), x + wd, y1, (245, 245, 245))
        if self.phase == "reel" and self.lemon and not self.flash(t):
            skin = PINK if self.juice > 0.6 else GREEN if self.prog > 0.8 else YELLOW
            draw_lemon(out, ox, oy, rw, rh, self.fish, self.bar, self.bar_w, self.prog, int(self.juice / 0.5),
                       [(x, 100 - 100 * (1 - (at - t) / 0.8)) for x, at in self.rain if at - t < 0.8], skin)
        elif self.phase == "reel" and not self.flash(t):
            u = rh / 1369.0
            cx = rw / 2
            slide = 0.0
            if self.slide_in and t - self.phase_t < self.slide_in:
                slide = (1 - (t - self.phase_t) / self.slide_in) * 0.10 * rh
            cy = 0.857 * rh + slide
            tw = 1034 * u
            x0 = cx - tw / 2
            box(x0, cy - 21 * u, x0 + tw, cy + 21 * u, self.track_rgb, 0.93)
            bl = x0 + (self.bar - self.bar_w / 2) * tw
            box(bl, cy - 27 * u, bl + self.bar_w * tw, cy + 27 * u, self.bar_rgb)
            fx = x0 + self.fish * tw
            box(fx - 6 * u, cy - 40 * u, fx + 6 * u, cy + 40 * u, (67, 75, 91))
            py0 = cy + 21 * u + 50 * u
            box(cx - 278 * u, py0, cx + 278 * u, py0 + 12 * u, (20, 20, 24))
            box(cx - 278 * u, py0, cx - 278 * u + 556 * u * self.prog, py0 + 12 * u, (250, 250, 250))

    # ------------------------------------------------------------------ game rules
    typed = 0

    def go(self, phase):
        self.phase, self.phase_t = phase, self.clock.t

    def power(self):
        p = ((self.clock.t - self.phase_t) / self.meter_period) % 2.0
        return p if p <= 1 else 2 - p

    def new_prompt(self):
        while True:
            p = (float(self.rng.uniform(0.32, 0.68)), float(self.rng.uniform(0.28, 0.60)))
            if self.prompt is None or abs(p[0] - self.prompt[0]) > 0.1:
                self.prompt = p
                return

    def start_reel(self):
        self.go("reel")
        self.fish, self.bar, self.vel, self.prog = 0.5, 0.5, 0.0, 0.35
        self.fish_goal, self.fish_next = 0.5, 0.0
        self._in = [0, 0]
        if self.lemon:
            self.full_w = getattr(self, "full_w", self.bar_w)
            self.bar_w, self.juice, self.idle_t, self.rain = self.full_w, 0.0, 0.0, []

    def update(self, t):
        if t <= self.last:
            return
        prev, self.last = self.last, t
        for h in list(self.hooks):
            h(t)
        el = t - self.phase_t
        if self.phase == "lured":
            if self.kind == "nobite":
                return
            if self.shakes and el >= self.shake_first:
                self.left = self.shakes
                self.new_prompt()
                self.go("shake")
            elif not self.shakes and el >= self.shake_first + self.bite_delay:
                self.start_reel() if self.kind == "reel" else self.instant()
        elif self.phase == "gap" and el >= self.shake_gap:
            self.new_prompt()
            self.go("shake")
        elif self.phase == "bite" and el >= self.bite_delay:
            self.start_reel() if self.kind == "reel" else self.instant()
        elif self.phase == "reel":
            dt = t - prev
            while dt > 0:
                self.reel_step(min(dt, 0.004), t)
                dt -= 0.004
                if self.phase != "reel":
                    break

    def instant(self):
        self.instants += 1
        self.go("idle")

    def reel_step(self, dt, t):
        if t >= self.fish_next:
            self.fish_goal = float(self.rng.uniform(0.12, 0.88))
            self.fish_next = t + float(self.rng.uniform(0.5, 1.3)) / self.fish_speed
        d = self.fish_goal - self.fish
        self.fish += max(-0.45, min(0.45, d * 3)) * self.fish_speed * dt
        self.vel += (2.4 if self.lmb else -2.4) * dt
        self.bar += self.vel * dt
        if self.lemon:                      # measured on a recording of the real rod
            if self.lmb:
                self.juice, self.idle_t = min(2.5, self.juice + dt), 0.0
                self.bar_w = max(self.full_w / 3, self.bar_w - self.full_w * 0.267 * dt)
            else:
                self.idle_t += dt
                if self.idle_t > self.squeeze_grace:
                    k = int(self.juice / 0.5)
                    self.rain += [(self.bar + (i - (k - 1) / 2) * 0.05, t + 0.7 + 0.12 * i) for i in range(k)]
                    self.lemons = getattr(self, "lemons", 0) + k
                    self.juice = 0.0
                    self.bar_w = min(self.full_w, self.bar_w + self.full_w * 1.33 * dt)
            for drop in [d for d in self.rain if t >= d[1]]:
                self.rain.remove(drop)
                if abs(drop[0] - self.bar) <= self.bar_w / 2:
                    self.prog += 0.05
                    self.lemons_hit = getattr(self, "lemons_hit", 0) + 1
        h = self.bar_w / 2
        if self.bar < h:
            self.bar, self.vel = h, -0.25 * self.vel
        if self.bar > 1 - h:
            self.bar, self.vel = 1 - h, -0.25 * self.vel
        inside = abs(self.fish - self.bar) <= h and not self.force_lose(self.casts)
        self._in[0] += inside
        self._in[1] += 1
        self.prog += (self.win_rate if inside else -self.lose_rate) * dt
        if self.prog >= 1 or self.prog <= 0:
            self.won += self.prog >= 1
            self.fled += self.prog <= 0
            self.reel_inside.append(self._in[0] / self._in[1])
            self.go("idle")

    # ------------------------------------------------------------------ input
    def on_mouse(self, flags, dx, dy, data):
        t = self.clock.t
        if flags & W.MOUSEEVENTF_ABSOLUTE:
            self.cursor = (dx * 3999 / 65535.0, dy * 2499 / 65535.0)
        if flags & W.MOUSEEVENTF_WHEEL:
            self.wheel += 1 if data < 2 ** 31 else -1
        if flags & W.MOUSEEVENTF_LEFTDOWN:
            if not self.foreground or self.rect is None:
                self.stray.append((t, "down"))
                self.lmb = True
                return
            self.lmb = True
            if self.phase == "shake" and self.on_prompt():
                self.click_hits += 1
                self.hit()
            elif self.phase in ("idle", "lured", "shake", "gap", "bite") and not self.bag:
                if self.phase == "idle" and self.casts and t - self.phase_t < self.cooldown:
                    pass
                elif self.slot == 1:
                    self.go("charge")
                elif self.slot is not None:
                    self.item_uses.append((t, self.slot))
        if flags & W.MOUSEEVENTF_LEFTUP:
            was, self.lmb = self.lmb, False
            if was and self.phase == "charge":
                self.fills.append(self.power())
                self.casts += 1
                self.kind = self.outcome(self.casts)
                self.prompt = None
                self.go("lured")

    def on_prompt(self):
        if self.prompt is None or self.rect is None:
            return False
        rx, ry, rw, rh = self.rect
        return math.hypot(self.cursor[0] - rx - self.prompt[0] * rw,
                          self.cursor[1] - ry - self.prompt[1] * rh) < 0.095 * rh

    def hit(self):
        if self.clock.t - self.phase_t < self.shake_arm:
            return
        self.left -= 1
        self.go("bite" if self.left <= 0 else "gap")

    def on_key(self, vk, up):
        t = self.clock.t
        if vk == 0x10:
            self.shift = not up
        if up:
            return
        if not self.foreground or self.rect is None:
            self.stray.append((t, vk))
            return
        self.keys.append((t, vk))
        if vk in NAV_VKS:
            self.nav = not self.nav
            self.nav_taps += 1
        elif vk == 0x79 and self.shift:
            self.f10 += 1
        elif vk == 0x32:
            self.bag = not self.bag
            self.typed = 0
        elif self.bag and vk not in (0x0D, 0x08):
            self.typed += 1
        elif 0x31 <= vk <= 0x39 and not self.bag:
            self.slot = None if self.slot == vk - 0x30 else vk - 0x30
        elif vk == 0x0D and self.phase == "shake" and (self.nav or not self.needs_nav):
            self.hit()


def config(**kw):
    c = AppConfig(auto_shake_mode="enter", wait_timeout_sec=20.0, target_fps=120, detector_mode="auto")
    for k, v in kw.items():
        assert hasattr(c, k), k
        setattr(c, k, v)
    return c


class Rig:
    """Engine + simulator wired together."""
    def __init__(self, sim=None, debug_dir=None, **cfg):
        self.sim = sim or Sim()
        self.cfg = config(**cfg)
        s = self.sim
        E.time = W.time = s.clock
        E.mss = _MSS(s)
        W.user32 = _User32(_orig["user32"], s)
        E.find_roblox_client_rect = lambda: s.rect
        E.find_roblox_hwnd = lambda: 1 if (s.rect is not None or s.minimised) else None
        E.is_roblox_foreground = lambda: s.foreground

        def ready(rect):                        # same input as the real one, no real windows
            if rect is None:
                return
            if not s.foreground:
                W.move_cursor(rect[0] + rect[2] // 2, rect[1] + rect[3] * 36 // 100)
                W.mouse_down()
                W.mouse_up()
                s.stray[:] = [x for x in s.stray if x[0] != s.clock.t]
                s.foreground = True
        E.ensure_roblox_cast_ready = ready
        VEvent.clock = s.clock
        self.eng = E.FischEngine(self.cfg, debug_dir)
        self.eng._stop = VEvent()
        self.ev0 = len(SAFETY.events)
        self.states = []
        orig_set = self.eng._set

        def _set(**kw):
            if "state" in kw and (not self.states or self.states[-1][1] != kw["state"]):
                self.states.append((s.clock.t, kw["state"], kw.get("message", "")))
            orig_set(**kw)
            if "message" in kw:
                self.messages.append(kw["message"])
        self.messages = []
        self.eng._set = _set
        orig_loop = self.eng._loop

        def loop(sct, preview):
            s.clock.owner = threading.get_ident()
            orig_loop(sct, preview)
        self.eng._loop = loop

    @property
    def tel(self):
        return self.eng.get_telemetry()

    def events(self):
        return SAFETY.events[self.ev0:]

    def held(self):
        """Is the left button down, going by the input that was really sent?"""
        d = False
        for _, kind, data in self.events():
            if kind == "mouse":
                if data[0] & 2:
                    d = True
                if data[0] & 4:
                    d = False
        return d

    def run(self, until, vmax=600.0, preview=False, wall=90.0, stop=True):
        """Start, run until until(sim) is true (or vmax virtual seconds), stop. True = reached."""
        done = {}
        t0 = self.sim.clock.t

        def hook(t):
            if not done and (until(self) or t - t0 > vmax):
                done["ok"] = t - t0 <= vmax
                if stop:
                    self.eng._stop.set()
        self.sim.hooks.append(hook)
        self.eng.start(preview_only=preview)
        th = self.eng._thread
        th.join(wall)
        assert not th.is_alive(), "engine thread did not finish"
        self.sim.hooks.remove(hook)
        self.elapsed = self.sim.clock.t - t0
        self.eng.stop()
        return done.get("ok", False)
