"""Reel vision / controller / progress regression tests.   py tests/test_reel.py

Offline: draws its own frames, uses a fake clock and a fake game; sends no input.
DEXTERITY_SRC=<folder> tests another copy. Real captures are used only when ../captures exists.
"""
import csv, glob, os, sys, time, types, unittest
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.environ.get("DEXTERITY_SRC") or os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

import numpy as np
from autofisch import engine as eng
from autofisch.config import AppConfig
from autofisch.controller import ReelController
from autofisch.detector import DetectionResult
from autofisch.vision import ReelVision

E = eng.FischEngine
CAP = os.path.join(HERE, "..", "..", "captures")
WHITE = (241, 241, 241)


# ------------------------------------------------------------------ drawing
def scene(kind, w, h, seed=0):
    if kind == "tex":                      # rocky ground: every row is full of small edges
        n = np.random.default_rng(seed).normal(0, 1, (h // 2 + 1, w // 2 + 1))
        return np.array((100, 85, 100.)) + n.repeat(2, 0).repeat(2, 1)[:h, :w, None] * 14
    col = {"flat": (95, 110, 120), "dark": (8, 20, 30), "bright": (200, 225, 228)}[kind]
    b = np.full((h, w, 3), col, float)
    if kind == "bright":                   # the soft shadow the game draws behind the minigame
        b *= (1 - 0.35 * np.exp(-((np.arange(w) - w / 2) / (0.2 * w)) ** 4))[None, :, None]
    return b


def frame(W, H, fish, bl, br, prog=.4, kind="flat", bar=WHITE, tint=None, ss=3, bg=None):
    x0, y0, w, h = ReelVision.search_region(W, H)
    b = (scene(kind, w, h) if bg is None else bg.copy()).repeat(ss, 0).repeat(ss, 1)
    ph = .0585 * H; cx = W / 2 - x0; cy = .835 * H - y0; tw = 12.93 * ph; th = .5125 * ph

    def box(xa, ya, xb, yb):
        r = [max(0, round(v * ss)) for v in (ya, yb, xa, xb)]
        return slice(r[0], r[1]), slice(r[2], r[3])
    tx = cx - tw / 2
    b[box(tx, cy - th / 2, tx + tw, cy + th / 2)] *= .34
    out = .08 * ph
    b[box(tx + bl * tw, cy - th / 2 - out, tx + br * tw, cy + th / 2 + out)] = bar
    fx, pw = tx + fish * tw, .13 * ph
    b[box(fx - pw / 2, cy - ph / 2, fx + pw / 2, cy + ph / 2)] = (67, 75, 91)
    ya, yb, hw = cy + th / 2 + 1.24 * th, cy + th / 2 + 1.5 * th, .27 * tw
    b[box(cx - hw, ya, cx + hw, yb)] *= .3
    b[box(cx - hw, ya, cx - hw + 2 * hw * prog, yb)] = 255
    if ss > 1:
        b = b.reshape(h, ss, w, ss, 3).mean((1, 3))
    if tint:
        b = b * (1 - tint[0]) + np.array(tint[1], float) * tint[0]
    return np.clip(b, 0, 255).round().astype(np.uint8), x0


def look(W, H, fish, bl, br, loose=False, **kw):
    im, x0 = frame(W, H, fish, bl, br, **kw)
    return im, ReelVision(not loose).analyze(im, W, H, x0)


def det(f, b, w):
    return DetectionResult(active=True, fish_detected=True, bar_detected=True, fish_x=float(f),
                           bar_left=b - w / 2, bar_right=b + w / 2, bar_center=b, bar_width=w,
                           fish_confidence=.9)


# ------------------------------------------------------------------ fake game driven by the real engine loop
class FakeGame:
    """Virtual clock + bar physics measured on real reel logs (0.86 track/s^2, ~45 ms click lag)."""
    W, H = 1280, 720

    def __init__(self, kind="flat", acc=.86, w=.5, invert_at=None, ignore=False, cost=.004):
        self.t = 100.; self.kind, self.acc, self.w = kind, acc, w
        self.invert_at, self.ignore, self.cost = invert_at, ignore, cost
        self.x = .5; self.v = 0.; self.hold = False; self.q = deque(); self.pt = self.t
        self.prog = .2; self.on = None; self.over = None; self.inside = []
        self.bg = scene(kind, *ReelVision.search_region(self.W, self.H)[2:])

    def fish(self, s):
        return .5 + .22 * np.sin(1.1 * s) + .12 * np.sin(2.3 * s)

    def press(self, down):
        self.q.append((self.t + .045, down))

    def step(self):
        while self.pt < self.t:
            self.pt += .002
            while self.q and self.q[0][0] <= self.pt:
                self.hold = self.q.popleft()[1]
            if self.on is None or self.over is not None or self.pt < self.on:
                continue
            s = self.pt - self.on
            a = self.acc if (self.hold and not self.ignore) else -self.acc
            if self.invert_at is not None and s > self.invert_at:
                a = -a
            self.v += a * .002; self.x += self.v * .002
            lo, hi = self.w / 2, 1 - self.w / 2
            if self.x < lo: self.x, self.v = lo, -.35 * self.v
            if self.x > hi: self.x, self.v = hi, -.35 * self.v
            ok = abs(self.fish(s) - self.x) <= self.w / 2
            self.inside.append(ok)
            self.prog += (.12 if ok else -.15) * .002
            if not 0 < self.prog < 1:
                self.over = self.pt

    def grab(self, sct, left, top, width, height):
        self.step()
        x0, y0, w, h = ReelVision.search_region(self.W, self.H)
        if self.on is not None and self.on <= self.t and self.over is None:
            im, _ = frame(self.W, self.H, self.fish(self.t - self.on), self.x - self.w / 2,
                          self.x + self.w / 2, prog=self.prog, ss=1, bg=self.bg)
        else:
            im = self.bg.clip(0, 255).astype(np.uint8)
        self.t += self.cost
        return np.ascontiguousarray(im[max(0, top - y0):top - y0 + height, max(0, left - x0):left - x0 + width])


def play(game, limit=40.):
    """Run one fish through FischEngine._loop on the fake game; returns (catches, lost, engine)."""
    cfg = AppConfig(); cfg.halibut_auto_crit = False; cfg.pause_when_unfocused = False
    e = E(cfg)
    e._wait_saved = 99; e._debug_saved = 99
    e.LOG = []

    class Stop:
        def is_set(self):
            t = e._telemetry
            return t.catches + t.lost > 0 or game.t > 100 + limit

        def wait(self, s):
            game.t += max(s, .0005); return self.is_set()
    e._stop = Stop()
    e._grab = game.grab
    clock = types.SimpleNamespace(perf_counter=lambda: game.t, strftime=time.strftime, time=time.time,
                                  sleep=lambda s: setattr(game, "t", game.t + s))
    first = [True]

    def down():
        game.press(True)

    def up():
        game.press(False)
        if game.on is None and not first[0]:
            game.on = game.t + 1.0
        first[0] = False
    new = dict(time=clock, mouse_down=down, mouse_up=up, find_roblox_client_rect=lambda: (0, 0, game.W, game.H),
               ensure_roblox_cast_ready=lambda *a, **k: None, is_roblox_foreground=lambda: True,
               key_tap=lambda *a, **k: None)
    old = {k: getattr(eng, k) for k in new}
    try:
        for k, v in new.items(): setattr(eng, k, v)
        e._loop(None, False)
    finally:
        for k, v in old.items(): setattr(eng, k, v)
    return e._telemetry.catches, e._telemetry.lost, e


class Vision(unittest.TestCase):
    def check(self, W, H, f, bl, br, tol=.02, **kw):
        im, r = look(W, H, f, bl, br, **kw)
        self.assertTrue(r.present, r.reason)
        for got, want in ((r.det.fish_x, f), (r.det.bar_left, bl), (r.det.bar_right, br)):
            self.assertAlmostEqual(got, want, delta=tol)
        return im, r

    def test_sizes_widths_scenes(self):
        for W, H in ((1280, 720), (1366, 768), (1920, 1080), (3440, 1440)):
            for kind in ("flat", "tex", "bright", "dark"):
                for w, c, f in ((.1, .3, .7), (.34, .5, .45), (.5, .5, .5), (.55, .35, .2)):
                    with self.subTest(size=(W, H), kind=kind, w=w):
                        self.check(W, H, f, c - w / 2, c + w / 2, kind=kind)

    def test_wide_bar_at_wall_is_not_mirrored(self):
        for kind in ("tex", "flat"):
            for bl in (0., .5):
                for loose in (False, True):
                    with self.subTest(kind=kind, bl=bl, loose=loose):
                        self.check(1920, 1080, .23, bl, bl + .5, kind=kind, loose=loose)

    def test_fish_at_the_ends(self):
        for W, H in ((1920, 1080), (1600, 900), (2560, 1440)):
            for f, bl in ((.99, 0.), (.01, .66), (.99, .33), (.01, .33)):
                with self.subTest(size=(W, H), f=f, bl=bl):
                    self.check(W, H, f, bl, bl + .34)

    def test_4_to_3_windows(self):
        for W, H in ((800, 600), (1024, 768)):
            for f, bl in ((.05, .3), (.5, .33), (.95, .1)):
                with self.subTest(size=(W, H), f=f):
                    self.check(W, H, f, bl, bl + .34, tol=.025)

    def test_bar_colours_and_tints(self):
        for bar in (WHITE, (200, 60, 50), (90, 160, 70), (60, 60, 70), (255, 215, 0)):
            self.check(1920, 1080, .6, .2, .54, bar=bar)
        for tint in ((.6, (255, 255, 255)), (.4, (255, 0, 0)), (.5, (90, 40, 200))):
            self.check(1920, 1080, .6, .2, .54, tint=tint, loose=True)

    def test_nothing_there(self):
        for im in (np.zeros((0, 0, 3), np.uint8), np.zeros((1, 1, 3), np.uint8), np.zeros((335, 999, 3), np.uint8),
                   np.full((335, 999, 3), 255, np.uint8), scene("tex", 999, 335).clip(0, 255).astype(np.uint8),
                   np.random.default_rng(1).integers(0, 255, (335, 999, 3), np.uint8)):
            r = ReelVision().analyze(im, 1920, 1080, 460)
            self.assertFalse(r.present)
            self.assertEqual(E._find_progress(im, r, None), (None, None))

    def test_lock_follows(self):
        v = ReelVision(); W, H = 1280, 720
        for i in range(25):
            f, b = .5 + .4 * np.sin(i / 4), .5 + .24 * np.sin(i / 5)
            im, x0 = frame(W, H, f, b - .25, b + .25, kind="tex")
            band = v.lock_band(H) or (0, im.shape[0])
            r = v.analyze(np.ascontiguousarray(im[band[0]:band[1]]), W, H, x0, row_off=band[0])
            self.assertTrue(r.present, (i, r.reason))
            self.assertAlmostEqual(r.det.fish_x, f, delta=.02)
            self.assertAlmostEqual(r.det.bar_left, b - .25, delta=.02)


class Progress(unittest.TestCase):
    def test_values(self):
        for W, H in ((1280, 720), (1920, 1080), (2560, 1440)):
            for kind in ("flat", "tex", "bright", "dark"):
                f = None
                for p in (.08, .3, .55, .9, 1.):
                    im, r = look(W, H, .5, .25, .75, prog=p, kind=kind)
                    self.assertTrue(r.present, r.reason)
                    got, f2 = E._find_progress(im, r, f)
                    f = f2 or f
                    with self.subTest(size=(W, H), kind=kind, p=p):
                        self.assertIsNotNone(got)
                        self.assertAlmostEqual(got, p, delta=.04)

    def test_white_flash_is_not_full(self):
        im, r = look(1920, 1080, .5, .25, .75, prog=.2)
        _, f = E._find_progress(im, r, None)
        self.assertIsNone(E._find_progress(np.full_like(im, 255), r, f)[0])


class Reel(unittest.TestCase):
    """The real engine loop against the fake game."""
    def test_caught(self):
        for kind in ("dark", "bright", "tex"):
            with self.subTest(kind=kind):
                g = FakeGame(kind); c, l, _ = play(g)
                self.assertEqual((c, l, g.prog >= 1), (1, 0, True))
                self.assertGreater(np.mean(g.inside), .9)

    def test_lost(self):
        for kind in ("dark", "bright", "tex"):
            with self.subTest(kind=kind):
                g = FakeGame(kind, w=.2, ignore=True); c, l, _ = play(g)
                self.assertEqual((c, l, g.prog <= 0), (0, 1, True))

    def test_inverted_controls(self):
        for acc, w in ((2.4, .3), (.86, .5)):
            with self.subTest(acc=acc, w=w):
                g = FakeGame("flat", acc=acc, w=w, invert_at=1.5); c, l, _ = play(g)
                self.assertEqual((c, l), (1, 0))


class Control(unittest.TestCase):
    def follow(self, lag, extra, dt, w=.25, acc=2.4, seeds=6):
        out = []
        for s in range(seeds):
            c = ReelController(AppConfig()); c.latency_extra = extra
            x, v, hold, q, nx, ok = .5, 0., False, deque(), 0., []
            for i in range(5000):
                t = i * .002
                f = .5 + .2 * np.sin(1.05 * t + s) + .15 * np.sin(2.1 * t + 2 * s)
                while q and q[0][0] <= t: hold = q.popleft()[1]
                if t >= nx:
                    nx = t + dt
                    q.append((t + lag, c.update(det(f, x, w), t + 5).hold_mouse))
                v += (acc if hold else -acc) * .002; x += v * .002
                if x < w / 2: x, v = w / 2, -.35 * v
                if x > 1 - w / 2: x, v = 1 - w / 2, -.35 * v
                if t > 1: ok.append(abs(f - x) <= w / 2)
            out.append(np.mean(ok))
        return float(np.mean(out))

    def test_fast_pc(self):
        self.assertGreater(self.follow(.05, 0., 1 / 70), .97)

    def test_latency_compensation_helps(self):
        dt = .035
        extra = max(0., min(.13, 1.8 * (.030 + .5 * dt) - .022))       # engine formula
        off, on = self.follow(.080, 0., dt), self.follow(.080, extra, dt)
        self.assertGreater(on, off + .03, (off, on))

    def test_missing_data(self):
        c = ReelController(AppConfig())
        for i in range(20):
            self.assertIn(c.update(DetectionResult(), i * .02).hold_mouse, (True, False))


@unittest.skipUnless(os.path.isdir(CAP), "no real captures here")
class RealCaptures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PIL import Image
        cls.r = {}
        for f in sorted(glob.glob(os.path.join(CAP, "v6", "*.png")) + glob.glob(os.path.join(CAP, "*reel.png"))):
            im = np.asarray(Image.open(f).convert("RGB"))
            if im.shape[1] == 2560: im = im[903:1327, 614:1945]
            cls.r[os.path.basename(f)[:-4]] = (im, ReelVision().analyze(im, 2560, 1369, 614))

    def test_minigames_found(self):
        want = [n for n in self.r if n.endswith(("reelstart", "flash")) or (n.endswith("_reel") and "no_" not in n)]
        # looked at by eye: these also show a real minigame, every other wait/reelmiss/no_reel does not
        want += ["140308_468_wait", "213322_946_reelmiss", "214440_989_reelmiss", "235848_no_reel"]
        self.assertEqual(sorted(n for n, (_, r) in self.r.items() if r.present), sorted(want))

    def test_bar_side(self):
        for n, bl in (("212735_779_flash", .01), ("212848_494_flash", 0.), ("214434_188_flash", .5),
                      ("214446_896_flash", 0.)):
            self.assertAlmostEqual(self.r[n][1].det.bar_left, bl, delta=.02, msg=n)

    def test_progress(self):
        for n, (im, r) in self.r.items():
            if not r.present: continue
            best = 0                              # truth: pure-white run from the container's left end
            for y in range(r.track_rows[1] + 40, min(422, r.track_rows[1] + 75)):
                w = (im[y, 392:941] >= 250).all(1); best = max(best, len(w) if w.all() else int(w.argmin()))
            got = E._find_progress(im, r, None)[0]
            self.assertIsNotNone(got, n)
            self.assertAlmostEqual(got, best / 549., delta=.03, msg=n)


class Shake(unittest.TestCase):
    """The SHAKE button, among other white text; also low, far to the side and see-through."""
    @staticmethod
    def frame(w, h, at=None, seed=0):
        from PIL import Image, ImageDraw, ImageFont
        im = Image.fromarray(np.clip(scene("tex", w, h, seed), 0, 255).astype(np.uint8))
        d = ImageDraw.Draw(im, "RGBA")
        font = lambda k: ImageFont.load_default(max(8, int(k * h)))
        for i in range(8):                                     # quest list
            d.text((.02 * w, (.35 + .03 * i) * h), "Satisfy Lumeris in the Coral Cave again", (255,) * 3, font(.018))
        d.rectangle((.05 * w, .08 * h, .4 * w, .3 * h), (10, 13, 20, 255))      # a dark window on top
        d.text((.34 * w, .16 * h), "0:00:00", (255,) * 3, font(.03))
        d.text((.5 * w, .9 * h), "You just caught a Cod", (255,) * 3, font(.03), anchor="mm")
        if at:
            x, y, r = at[0] * w, at[1] * h, .058 * h
            d.ellipse((x - r, y - r, x + r, y + r), (0, 0, 0, 165), (110, 200, 255, 255), max(2, int(.006 * h)))
            r = .049 * h
            d.ellipse((x - r, y - r, x + r, y + r), None, (190, 190, 190, 255), 1)
            d.text((x, y), "SHAKE", (255,) * 3, font(.0243), anchor="mm")
        return np.asarray(im)

    def test_found_everywhere(self):
        from autofisch.detector import detect_shake_button
        for w, h in ((2560, 1369), (1920, 1009), (1280, 720)):
            for x, y in ((.78, .81), (.21, .64), (.47, .54), (.6, .2), (.88, .5)):
                got = detect_shake_button(self.frame(w, h, (x, y)))
                self.assertIsNotNone(got, (w, h, x, y))
                self.assertLess(max(abs(got[0] - x * w), abs(got[1] - y * h)), .02 * h, (w, h, x, y))

    def test_other_text_is_not_shake(self):
        from autofisch.detector import detect_shake_button
        for w, h in ((2560, 1369), (1920, 1009), (1280, 720)):
            for seed in range(3):
                self.assertIsNone(detect_shake_button(self.frame(w, h, None, seed)), (w, h, seed))


if __name__ == "__main__":
    unittest.main(verbosity=1)
