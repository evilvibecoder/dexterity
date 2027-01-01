"""Odd window shapes and auto scale: the reel moved, larger, smaller or wider than usual."""
import os
import sys
import threading
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from fakegame import Rig, Sim
from test_engine import eq, fish
from autofisch.config import AppConfig
from autofisch.fit import Fitter, fits, reel_rect, valid
from autofisch.vision import ReelVision

TESTS = {}


def reel(img, ox, oy, cx, cy, tw, ph, bar, fish_x, bw=.4, prog=.4):
    """The plain reel: middle (cx, cy), track tw wide, marker ph high; img begins at (ox, oy)."""
    u, x0, H, W = ph / 80, cx - tw / 2, *img.shape[:2]

    def box(a, b, c, d, col, al=1.):
        a, c = max(0, int(round(a - ox))), min(W, int(round(c - ox)))
        b, d = max(0, int(round(b - oy))), min(H, int(round(d - oy)))
        if c > a and d > b:
            img[b:d, a:c] = (img[b:d, a:c] * (1 - al) + np.array(col) * al).astype(np.uint8)
    box(x0, cy - 21 * u, x0 + tw, cy + 21 * u, (22, 24, 30), .93)
    bl, f, p, py = x0 + (bar - bw / 2) * tw, x0 + fish_x * tw, .27 * tw, cy + 71 * u
    box(bl, cy - 27 * u, bl + bw * tw, cy + 27 * u, (240, 240, 240))
    box(f - 6 * u, cy - 40 * u, f + 6 * u, cy + 40 * u, (67, 75, 91))
    box(cx - p, py, cx + p, py + 12 * u, (20, 20, 24))
    box(cx - p, py, cx - p + 2 * p * prog, py + 12 * u, (250, 250, 250))


def place(W, H, kx, ky, dx, dy):
    return (.5 + dx) * W, (.857 + dy) * H, .404 * W * kx, .0585 * H * ky


def shape(W, H):
    bg, v = Sim(rect=(0, 0, W, H)).bg(W, H), ReelVision()
    x, y, w, h = v.search_region(W, H)
    for i in range(20):
        f, b, im = .5 + .3 * np.sin(i / 6), .5 + .2 * np.sin(i / 9 + 1), bg.copy()
        reel(im, 0, 0, *place(W, H, 1, 1, 0, 0), b, f)
        r = v.analyze(im[y:y + h, x:x + w].copy(), W, H, x)
        assert r.present and abs(r.det.fish_x - f) < .02 and abs(r.det.bar_center - b) < .02, (i, r.reason)


def finding(W, H, kx=1., ky=1., dx=0., dy=0.):
    """Looks through the window, then the normal reader works inside the window it was given."""
    bg, F, t0, n = Sim(rect=(0, 0, W, H)).bg(W, H), Fitter(), time.perf_counter(), 0
    at = place(W, H, kx, ky, dx, dy)

    def shot(i):
        im, f, b = bg.copy(), .5 + .3 * np.sin(i / 9), .5 + .2 * np.sin(i / 13 + 1)
        reel(im, 0, 0, *at, b, f)
        return im, f, b
    while not F.feed(shot(n)[0]):
        n += 1
        assert time.perf_counter() - t0 < 45, "not found"
    took, v = time.perf_counter() - t0, ReelVision()
    rx, ry, rw, rh = reel_rect((0, 0, W, H), F.result)
    x, y, w, h = v.search_region(rw, rh)
    for i in range(20):
        im, f, b = shot(i * 3)
        cut = np.zeros((h, w, 3), np.uint8)
        X, Y = max(0, rx + x), max(0, ry + y)
        part = im[Y:min(H, ry + y + h), X:min(W, rx + x + w)]
        cut[Y - ry - y:Y - ry - y + part.shape[0], X - rx - x:X - rx - x + part.shape[1]] = part
        r = v.analyze(cut, rw, rh, x)
        assert r.present and abs(r.det.fish_x - f) < .02 and abs(r.det.bar_center - b) < .02, (F.result, i, r.reason)
    eq(F.usual, (kx, ky, dx, dy) == (1., 1., 0., 0.), f"sits as usual {F.result}")
    return f"{F.result[2:]} in {took:.1f} s"


def quiet():
    """No reel, or a picture of one that doesn't move: no result."""
    W, H = 1280, 720
    bg = Sim(rect=(0, 0, W, H)).bg(W, H)
    still = bg.copy()
    reel(still, 0, 0, *place(W, H, 1.2, 1.2, 0, -.05), .5, .4)
    for im in (bg, still):
        F, t0 = Fitter(), time.perf_counter()
        while time.perf_counter() - t0 < 12:
            assert not F.feed(im), F.result


def rules():
    eq(reel_rect((10, 20, 1920, 1080), []), (10, 20, 1920, 1080), "nothing set")
    f = [1920, 1080, .1, -.2, .8, .8]
    eq(reel_rect((10, 20, 1920, 1080), f), (202, -196, 1536, 864), "moved")
    eq(reel_rect((0, 0, 960, 540), f), (96, -108, 768, 432), "same shape, half the size")
    eq(reel_rect((0, 0, 1080, 1080), f), (0, 0, 1080, 1080), "other shape: not used")
    for bad in (None, 5, [1], [1920, 1080, 0, 0, 0, 1], [1920, 1080, "a", 0, 1, 1], [0, 0, 0, 0, 1, 1],
                [1920, 1080, 0, 0, float("nan"), 1], [1920, 1080, float("inf"), 0, 1, 1], [1920, 1080, True, 0, 1, 1]):
        assert not valid(bad) and not fits(bad, 1920, 1080), bad
        eq(reel_rect((0, 0, 1920, 1080), bad), (0, 0, 1920, 1080), bad)


class OddSim(Sim):
    """A game that shows its reel elsewhere."""
    odd = (1., 1., 0., 0.)

    def draw(self, out, ox, oy, rw, rh):
        ph, self.phase = self.phase, "none" if self.phase == "reel" else self.phase
        super().draw(out, ox, oy, rw, rh)
        self.phase = ph
        if ph == "reel":
            reel(out, ox, oy, *place(rw, rh, *self.odd), self.bar, self.fish, self.bar_w, self.prog)


def catching(W, H, odd=(1., 1., 0., 0.), fit=None):
    s = OddSim(rect=(30, 20, W, H), shakes=2, odd=odd)
    r = Rig(s, detector_mode="auto", reel_fit=fit or [], perfect_cast=False)
    assert r.run(fish(3), vmax=150), f"stuck: {r.messages[-3:]}"
    eq((s.fled, r.tel.catches), (0, s.won), "lost, caught")


class SafeSim(OddSim):
    """In real time; auto scale grabs from a thread of its own."""
    def __init__(self, **kw):
        self.busy = threading.RLock()
        super().__init__(real=True, **kw)

    def grab(self, *a):
        with self.busy:
            return super().grab(*a)

    def update(self, t):
        with self.busy:
            super().update(t)


def by_itself(W, H, odd):
    """The reel sits elsewhere and nothing is set: the first ones are fitted and caught without a button."""
    s = SafeSim(rect=(30, 20, W, H), shakes=2, odd=odd, lose_rate=.1)
    r = Rig(s, detector_mode="auto", perfect_cast=False, wait_timeout_sec=6.0)
    s.clock.perf_counter()                       # real time from here on
    assert r.run(lambda q: s.won + s.fled >= 3, vmax=55, wall=70), f"stuck: {r.messages[-3:]}"
    f = r.cfg.reel_fit
    assert f and abs(f[4] - odd[0]) < .02 and abs(f[5] - odd[1]) < .05, f
    assert s.won >= 2, (s.won, s.fled)
    return f"{f[2:]} won {s.won} of 3"


for _s in ((1920, 1080), (1366, 768), (1680, 1050), (1440, 1080), (1280, 1024), (1024, 768), (2560, 1080), (3440, 1440),
           (3840, 1080), (1100, 1000), (800, 600)):
    TESTS["shape_%dx%d" % _s] = lambda s=_s: shape(*s)
for _i, _a in enumerate(((1920, 1080), (1920, 1080, .8, .8), (1920, 1080, 1.25, 1.25, 0, -.05), (1280, 720, .7, .7, 0, .05),
                         (2560, 1440, .6, .6, 0, .06), (1920, 1080, 1, 1, 0, -.2), (1920, 1080, 1, 1, .04, 0),
                         (1920, 1080, .75, 1, 0, 0), (1440, 1080, 1.3, 1, 0, 0), (3440, 1440, .74, 1, 0, 0),
                         (1920, 1080, 1.4, 1.4, 0, -.06))):
    TESTS[f"find_{_i}"] = lambda a=_a: finding(*a)
TESTS["quiet"] = quiet
TESTS["rules"] = rules
TESTS["catch_4_3"] = lambda: catching(1024, 768)
TESTS["catch_ultrawide"] = lambda: catching(1720, 720)
TESTS["catch_moved"] = lambda: catching(1280, 720, (.8, .8, 0, -.1), [1280, 720, .1, .857 - .1 - .8567 * .8, .8, .8])
TESTS["auto_smaller"] = lambda: by_itself(1920, 1080, (.8, .8, 0, -.1))
TESTS["auto_larger"] = lambda: by_itself(1280, 720, (1.25, 1.25, 0, -.05))

if __name__ == "__main__":
    pick, bad = sys.argv[1:], 0
    for name, f in TESTS.items():
        if pick and not any(p in name for p in pick):
            continue
        t = time.time()
        try:
            print(f"ok    {name}  {f() or ''}  ({time.time() - t:.0f} s)", flush=True)
        except Exception as e:
            bad += 1
            print(f"FAIL  {name}  {type(e).__name__}: {str(e)[:400]}", flush=True)
    print(f"{bad} failed", flush=True)
    os._exit(1 if bad else 0)
