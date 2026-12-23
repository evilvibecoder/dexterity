"""Synthetic Fisch frames + a small simulated game on a virtual clock (test helper, no real input)."""
import math
import os
import sys
import types
ROOT = os.environ.get("FISCH_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import numpy as np

RES = [(1280, 720), (1366, 768), (1920, 1080), (2560, 1440)]
RODS = ["astraeus_serenade", "olympian_godbreaker", "olympian_angel", "masterline", "masterline_lucis",
        "blade_of_glorp", "lullaby", "normal_white"]
MODE = {"olympian_angel": "olympian_godbreaker", "masterline_lucis": "masterline"}
_bg = {}


def scene(W, H, base=(96, 128, 134), noise=10, seed=1):
    k = (W, H, base, noise, seed)
    if k not in _bg:
        rng = np.random.default_rng(seed)
        n = rng.integers(-noise, noise + 1, (H // 6 + 1, W // 6 + 1, 1)).repeat(6, 0).repeat(6, 1)[:H, :W]
        _bg[k] = np.clip(np.array(base)[None, None] + n, 0, 255).astype(np.uint8)
    return _bg[k]


def roi(W, H):
    x, y = int(W * .296), int(H * .816)
    return x, y, max(40, int(W * (.704 - .296))), max(14, int(H * (.878 - .816)))


def rect(img, x0, y0, x1, y1, c):
    H, W = img.shape[:2]
    x0, x1, y0, y1 = max(0, int(round(x0))), min(W, int(round(x1))), max(0, int(round(y0))), min(H, int(round(y1)))
    if x1 > x0 and y1 > y0:
        img[y0:y1, x0:x1] = c


def disc(img, cx, cy, r, c):
    H, W = img.shape[:2]
    x0, x1, y0, y1 = max(0, int(cx - r)), min(W, int(cx + r) + 2), max(0, int(cy - r)), min(H, int(cy + r) + 2)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    img[y0:y1, x0:x1][(xx - cx) ** 2 + (yy - cy) ** 2 <= r * r] = c


def draw(img, rod, fish, bl, br, needle=None, boxes=(), pill=True):
    """Paint the minigame of `rod`. fish/bl/br are 0..1 across the capture box."""
    H, W = img.shape[:2]
    X, Y, w, h = roi(W, H)
    def px(u): return X + u * (w - 1)
    t0, t1 = Y + .34 * h, Y + .90 * h                 # track rows
    p0, p1, pw = Y + .17 * h, Y + 1.04 * h, max(5, .0095 * w)
    fx = px(fish)
    if rod in ("normal_white", "olympian_godbreaker"):
        rect(img, X, t0, X + w, t1, (6, 6, 9))
        rect(img, px(bl), t0 - 2, px(br) + 1, t1 + 2, (240, 240, 240))
        if pill:
            rect(img, fx - pw / 2, p0, fx + pw / 2, p1, (67, 72, 91))
    elif rod == "astraeus_serenade":
        rect(img, X, t0, X + w, t1, (28, 20, 48))
        rect(img, px(bl), t0, px(br) + 1, t1, (70, 55, 120))
        rect(img, px(bl), t0, px(bl) + 4, t1, (245, 215, 80))
        rect(img, px(br) - 3, t0, px(br) + 1, t1, (175, 95, 235))
        if pill:
            rect(img, fx - pw / 2, p0, fx + pw / 2, p1, (110, 105, 130))
            disc(img, fx, Y - .28 * h, .13 * h, (255, 190, 70))
    elif rod == "olympian_angel":
        rect(img, X, t0 - .12 * h, X + w, t1 + .04 * h, (208, 208, 212))
        rect(img, px(bl), t0 - .12 * h, px(br) + 1, t1 + .04 * h, (250, 247, 241))
        if pill:
            rect(img, fx - pw * 1.6, p0 - 4, fx + pw * 1.6, p1, (222, 192, 150))
            rect(img, fx - pw / 2, Y, fx + pw / 2, p1, (252, 252, 252))
    elif rod == "masterline":
        rect(img, X, t0 - .06 * h, X + w, t1, (204, 192, 178))
        a, b = int(round(px(bl))), int(round(px(br)))
        t = np.linspace(0, 1, max(1, b - a + 1))[:, None]
        g = (np.array([253, 244, 222]) * (1 - t) + np.array([222, 248, 255]) * t).astype(np.uint8)
        img[int(t0 - .06 * h):int(t1), a:b + 1] = g[None]
        if pill:
            rect(img, fx - pw * 1.6, Y + .04 * h, fx + pw * 1.6, p1, (212, 213, 216))
            rect(img, fx - pw / 2, Y + .04 * h, fx + pw / 2, p1, (254, 254, 254))
    elif rod == "masterline_lucis":
        rect(img, X, Y + .42 * h, X + w, Y + .84 * h, (150, 120, 40))
        rect(img, px(bl), Y + .06 * h, px(br) + 1, Y + .96 * h, (252, 222, 70))
        if pill:
            rect(img, fx - pw / 2, p0, fx + pw / 2, p1, (67, 72, 91))
    elif rod == "blade_of_glorp":
        rect(img, X, t0, X + w, t1, (22, 30, 20))
        a, b = int(round(px(bl))), int(round(px(br)))
        t = np.linspace(0, 1, max(1, b - a + 1))[:, None]
        g = (np.array([158, 217, 118]) * (1 - t) + np.array([218, 252, 112]) * t).astype(np.uint8)
        img[int(t0):int(t1), a:b + 1] = g[None]
        if pill:
            rect(img, fx - pw / 2, p0, fx + pw / 2, p1, (60, 78, 42))
            disc(img, fx + .008 * w, Y - .02 * h, .20 * h, (150, 205, 95))
    elif rod == "lullaby":
        cx, cy = X + w * .5003, Y + h * .526
        ri, ro = w * .1716, w * .2061
        R = int(ro + .06 * w)
        x0, y0, y1 = int(cx - R), int(cy - R), int(cy)
        yy, xx = np.mgrid[y0:y1, x0:x0 + 2 * R]
        dx, dy = xx - cx, cy - yy
        rr = np.hypot(dx, dy)
        ang = np.degrees(np.arctan2(dy, -dx))                 # 0 = left, 90 = top, 180 = right
        sub = img[y0:y1, x0:x0 + 2 * R]
        ring = (rr >= ri) & (rr <= ro)
        sub[ring] = (8, 8, 10)
        for a0, a1 in boxes:
            sub[ring & (ang >= a0) & (ang <= a1)] = (225, 225, 230)
        if needle is not None:
            th = math.radians(needle)
            along = dx * -math.cos(th) + dy * math.sin(th)
            perp = np.abs(dx * math.sin(th) + dy * math.cos(th))
            sub[(along > ri * .5) & (along < ro + .05 * w) & (perp <= max(2, .004 * w))] = (255, 165, 70)
        rect(img, X, t0, X + w, t1, (60, 42, 38))
        rect(img, px(bl), t0 - 2, px(br) + 1, t1 + 2, (250, 215, 165))
        if pill:
            rect(img, fx - pw / 2, p0, fx + pw / 2, p1, (240, 150, 135))
    else:
        raise KeyError(rod)
    return img


def crop(img, det):
    """The (track, strip above) pair FishingBot hands to a detector."""
    H, W = img.shape[:2]
    x, y, w, h = roi(W, H)
    sh = max(24, int(h * det.above_strip_height_ratio), int(w * det.above_strip_width_ratio))
    return img[y:y + h, x:x + w], img[max(0, y - sh):y, x:x + w]


class Clock:
    def __init__(self): self.t = 1000.0
    def perf_counter(self): return self.t
    def time(self): return self.t
    def sleep(self, s): self.t += max(0.0, s)


class Game:
    """cast -> shake -> bite -> reel -> catch, on a virtual clock."""
    def __init__(self, clock, rod="normal_white", W=1280, H=720, bites=True, shakes=3, after=None, reel_need=1.5,
                 bar_w=.34, dps=200.0, boxes=((78, 102),), forever=False, start_reel=False, fps=60.0, bg=None,
                 blackout=None, hide_pill=False):
        self.c, self.rod, self.W, self.H, self.bites, self.need = clock, rod, W, H, bites, shakes
        self.after, self.reel_need, self.bw, self.dps, self.boxes = after, reel_need, bar_w, dps, boxes
        self.forever, self.dt, self.blackout, self.hide_pill = forever, 1 / fps, blackout, hide_pill
        self.bg = scene(W, H) if bg is None else bg
        self.down, self.down_t, self.log, self.casts = False, 0, [], 0
        self.phase, self.t, self.t0 = "idle", clock.t, clock.t
        self.caught, self.hits, self.misses, self.shaken, self.catch_t = 0, 0, 0, 0, -99
        self.reel_lens = []
        if start_reel:
            self._bite()

    def _bite(self):
        self.phase, self.t0, self.bar, self.v, self.prog, self.ang, self.adir = "reel", self.t, .5, 0., 0., 20., 1

    # ---- input from the bot
    def mouse(self, d):
        self.step()
        if d == self.down:
            return
        self.down = d
        self.log.append((self.t, "down" if d else "up", self.phase))
        if d:
            self.down_t = self.t
            if self.phase == "reel" and self.rod == "lullaby" and self.t - self.t0 > 1.2:
                if any(a - 6 <= self.ang <= b + 6 for a, b in self.boxes):
                    self.hits += 1
                    self.prog += self.reel_need / 4
                else:
                    self.misses += 1
        elif self.phase == "idle" and self.t - self.down_t >= .15 and self.t - self.catch_t > .5:
            self.phase, self.t0, self.shaken = "water", self.t, 0
            self.casts += 1

    def key(self, vk, hold_sec=.02):
        self.step()
        self.log.append((self.t, "key", vk))
        if self.phase == "water":
            self.shaken += 1
        self.c.sleep(hold_sec)

    def step(self):
        while self.t + self.dt <= self.c.t:
            self.t += self.dt
            if self.phase == "water":
                if self.t - self.t0 > 30:
                    self.phase = "idle"
                elif self.bites and self.shaken >= self.need and self.t - self.t0 > .8:
                    self._bite()
            elif self.phase == "reel":
                self.v = (self.v + (2.4 if self.down else -2.4) * self.dt) * .995
                self.bar += self.v * self.dt
                lo, hi = self.bw / 2, 1 - self.bw / 2
                if self.bar <= lo or self.bar >= hi:
                    self.bar, self.v = min(hi, max(lo, self.bar)), -.3 * self.v
                self.ang += self.adir * self.dps * self.dt
                if self.ang > 178 or self.ang < 2:
                    self.adir *= -1
                    self.ang = min(178, max(2, self.ang))
                if self.rod != "lullaby":
                    self.prog += self.dt if abs(self.fish - self.bar) < self.bw / 2 else -.4 * self.dt
                if self.prog >= self.reel_need and not self.forever:
                    self.phase, self.catch_t, self.caught = "idle", self.t, self.caught + 1
                    self.reel_lens.append(self.t - self.t0)

    @property
    def fish(self):
        e = self.t - self.t0
        return .5 + .33 * math.sin(e * 1.3) * math.cos(e * .5)

    # ---- screen
    def frame(self):
        self.step()
        key = (self.t, self.phase)
        if getattr(self, "_fkey", None) == key:
            return self._f
        self._fkey, self._f = key, self._frame()
        return self._f

    def _frame(self):
        img = self.bg.copy()
        e = self.t - self.t0
        if self.phase == "reel":
            if not (self.blackout and self.blackout[0] <= e < self.blackout[1]):
                draw(img, self.rod, self.fish, self.bar - self.bw / 2, self.bar + self.bw / 2, self.ang, self.boxes,
                     pill=not self.hide_pill)
        elif self.after is not None and self.catch_t > 0 and self.t - self.catch_t < self.after[0]:
            self.after[1](img)
        return img

    def grab(self, m):
        x, y, w, h = m["left"], m["top"], m["width"], m["height"]
        if w <= 0 or h <= 0:
            raise RuntimeError("bad region %r" % (m,))
        img = self.frame()
        x -= getattr(self, "ox", 0)
        y -= getattr(self, "oy", 0)
        out = np.zeros((h, w, 4), np.uint8)
        ax, ay, bx, by = max(0, x), max(0, y), min(self.W, x + w), min(self.H, y + h)
        if bx > ax and by > ay:
            out[ay - y:by - y, ax - x:bx - x, :3] = img[ay:by, ax:bx, ::-1]
        return types.SimpleNamespace(bgra=out.tobytes(), width=w, height=h)


class FakeMSS:
    def __init__(self, g): self.g = g
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def grab(self, m): return self.g.grab(m)


def wire(game, clock=None, rect="auto"):
    """Point state_machine at the fake game. Returns the module."""
    from autofisch import state_machine as sm, detector as dt
    r = (getattr(game, "ox", 0), getattr(game, "oy", 0), game.W, game.H) if rect == "auto" else rect
    game.focus_calls = 0
    game.rect = r
    game.foreground = True
    sm.find_roblox_client_rect = lambda: game.rect
    sm.is_roblox_foreground = lambda: game.foreground
    sm.get_primary_screen_size = lambda: (game.W, game.H)
    def ready(_r):
        game.focus_calls += 1
        if _r is not None:
            game.foreground = True
    sm.ensure_roblox_cast_ready = ready
    sm.mouse_down = lambda: game.mouse(True)
    sm.mouse_up = lambda: game.mouse(False)
    sm.key_tap = game.key
    sm.move_and_click = lambda x, y, hold_sec=.02: game.key(-1)
    sm.begin_high_res_timer = sm.end_high_res_timer = lambda: None
    f = lambda: FakeMSS(game)
    sm.mss = types.SimpleNamespace(mss=f, MSS=f)
    import time as real
    sm.time = clock or real
    dt.time = clock or real
    return sm


def run_virtual(game, cfg, seconds=60.0, until=None, preview=False, hook=None):
    """Run the bot's whole loop synchronously on the virtual clock."""
    import threading
    clock = game.c
    sm = wire(game, clock)
    bot = sm.FishingBot(cfg)
    ev = threading.Event()
    end = clock.t + seconds
    states = []
    def nap(s, e):
        clock.sleep(s)
        if clock.t > end:
            ev.set()
        return not e.is_set()
    bot._sleep_interruptible = nap
    orig = bot._set_telemetry
    def tele(run_id=None, **kw):
        orig(run_id=run_id, **kw)
        if "state" in kw and (not states or states[-1][1] != kw["state"].value):
            states.append((clock.t, kw["state"].value, kw.get("message", "")))
        if hook:
            hook(bot, kw)
        if clock.t > end or (until and until(bot, game)):
            ev.set()
    bot._set_telemetry = tele
    bot._run_id = 1
    bot._run_loop(preview, ev, 1)
    bot.states = states
    return bot


SKINS = {   # track, bar, badge: the colours HalibutHarpoonDetector documents for each harpoon skin
    "default": ((35, 45, 110), (110, 105, 190), (45, 70, 180)),
    "pufferfish": ((150, 125, 75), (235, 205, 130), (205, 175, 95)),
    "krakenling": ((14, 42, 66), (32, 96, 82), (45, 112, 82)),
}


def halibut(img, skin, fish, bl, br, excl=None, rim=True):
    """Halibut minigame with the live game's reel geometry (ratios from vision.py)."""
    H, W = img.shape[:2]
    track, bar, badge = SKINS[skin]
    ph = .0585 * H
    tw, cy = 12.9 * ph, .852 * H
    x0 = W / 2 - tw / 2
    th = .525 * ph
    def px(u): return x0 + u * tw
    if rim:
        rect(img, x0 - 2, cy - th / 2 - 2, x0 + tw + 2, cy + th / 2 + 2, (12, 12, 14))
    rect(img, x0, cy - th / 2, x0 + tw, cy + th / 2, track)
    rect(img, px(bl), cy - th / 2 - .08 * ph, px(br), cy + th / 2 + .08 * ph, bar)
    fx, pw = px(fish), max(3, .0052 * W)
    rect(img, fx - pw / 2, cy - ph / 2, fx + pw / 2, cy + ph / 2, (10, 10, 10))
    if excl is not None:
        ex, r = px(excl), .021 * tw
        ey = cy - th / 2 - 1.9 * r - .1 * ph
        disc(img, ex, ey, r, badge)
        rect(img, ex - .2 * r, ey - .65 * r, ex + .2 * r, ey + .25 * r, (8, 8, 8))
        rect(img, ex - .2 * r, ey + .4 * r, ex + .2 * r, ey + .72 * r, (8, 8, 8))
    return img, (int(x0), int(round(cy - th / 2)), int(round(tw)), int(round(th)))
