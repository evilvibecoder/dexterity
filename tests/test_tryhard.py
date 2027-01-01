"""Tryhard Rod and MiguRod: reading their reels, and whole catches with them. The reels are drawn after public
videos."""
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from fakegame import Sim
from autofisch.rodpresets import PRESET_BY_MODE, ROD_PRESETS
from autofisch.skins import MIGU_MODE, TRYHARD_MODE, SkinVision
from autofisch.vision import ReelVision
from test_engine import Rig, eq, fish

MODE = {"tryhard": TRYHARD_MODE, "migu": MIGU_MODE}
TESTS = {}


def draw(img, ox, oy, rw, rh, kind, f, bar, bar_w, prog=.3, right=True, glow=False, signs=()):
    u, H, W = rh / 1080, img.shape[0], img.shape[1]
    cx, cy, tw = rw / 2 - ox, .8556 * rh - oy, .404 * rw
    x0 = cx - tw / 2

    def box(a, b, c, d, col, k=1.0):
        a, c, b, d = max(0, round(a)), min(W, round(c)), max(0, round(b)), min(H, round(d))
        if c > a and d > b:
            img[b:d, a:c] = (img[b:d, a:c] * (1 - k) + np.array(col) * k).astype(np.uint8)
    if cy + 140 * u < 0 or cy - 90 * u > H:
        return
    bl, br, fx, ins = x0 + (bar - bar_w / 2) * tw, x0 + (bar + bar_w / 2) * tw, x0 + f * tw, abs(f - bar) <= bar_w / 2
    if kind == "tryhard":
        box(x0, cy - 15.5 * u, x0 + tw, cy + 15.5 * u, (40, 14, 18), .75)
        box(bl, cy - 20 * u, br, cy + 20 * u, (205, 25, 140) if glow else (205, 0, 5) if ins else (75, 0, 6), .95 if ins or glow else .8)
        e = min(.137 * (br - bl), 36 * u)
        c, sg = (br - e, 1) if right else (bl + e, -1)
        for y in range(round(cy - 6 * u), round(cy + 6 * u) + 1):
            r = abs(y + .5 - cy) / u
            a, b = (-7, 7) if r < 1.3 else (7 - r - 2, 7 - r + 1)
            a, b = (a, b) if sg > 0 else (-b, -a)
            box(c + a * u, y, c + b * u, y + 1, (235, 215, 215))
        box(fx - 7 * u, cy - 32 * u, fx + 7 * u, cy + 31 * u, (56, 4, 10), .92)
        on, off = (240, 25, 15), (50, 12, 18)
    else:
        box(x0, cy - 16 * u, x0 + tw, cy + 16 * u, (250, 225, 228))
        box(x0 + 2 * u, cy - 14 * u, x0 + tw - 2 * u, cy + 14 * u, (214, 60, 88))
        box(bl, cy - 20 * u, br, cy + 20 * u, (252, 226, 180))
        box(bl + 2 * u, cy - 18 * u, br - 2 * u, cy + 18 * u, (222, 158, 98))
        for x in np.arange(bl + 24 * u, br - 12 * u, 33 * u):
            for y in range(round(cy - 13 * u), round(cy + 13 * u)):
                d = (y - cy) * .4
                box(x + d - 6 * u, y, x + d + 6 * u, y + 1, (250, 214, 160))
        for p in signs:
            box(x0 + p * tw - 7 * u, cy - 17 * u, x0 + p * tw + 7 * u, cy + 20 * u, (70, 8, 16))
            box(x0 + p * tw - 4 * u, cy - 14 * u, x0 + p * tw + 4 * u, cy + 4 * u, (240, 60, 66))
        box(fx - 4.5 * u, cy - 32 * u, fx + 4.5 * u, cy + 30 * u, (252, 214, 202))
        on, off = (255, 255, 255), (165, 100, 75)
    a, b = cx - .11 * rw, cx + .11 * rw
    box(a, cy + 46 * u, b, cy + 54 * u, off)
    box(a, cy + 46 * u, a + (b - a) * prog, cy + 54 * u, on)


class TrySim(Sim):
    look = "tryhard"

    def draw(self, out, ox, oy, rw, rh):
        if self.phase != "reel":
            return super().draw(out, ox, oy, rw, rh)
        self.phase = "none"
        super().draw(out, ox, oy, rw, rh)
        self.phase = "reel"
        if not self.flash(self.clock.t):
            draw(out, ox, oy, rw, rh, self.look, self.fish, self.bar, self.bar_w, self.prog, right=self.lmb)


def reading(kind, W, H, bw):
    rng, v = np.random.default_rng(5), SkinVision(MODE[kind])
    x, y, w, h = ReelVision.search_region(W, H)
    bg = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
    bar, f, vb, vf, e, took = .5, .5, 0., 0., [], []
    for i in range(200):
        vb, vf = np.clip(vb + rng.normal(0, .003), -.015, .015), np.clip(vf + rng.normal(0, .003), -.013, .013)
        if kind == "migu" and i in (70, 130):                                   # a slash cuts a piece off
            bw *= .7
        bar, f = bar + vb, f + vf
        if not bw / 2 <= bar <= 1 - bw / 2:
            bar, vb = float(np.clip(bar, bw / 2, 1 - bw / 2)), -vb / 2
        if not .02 <= f <= .98:
            f, vf = float(np.clip(f, .02, .98)), -vf / 2
        img = bg.copy()
        draw(img, x, y, W, H, kind, f, bar, bw, i / 210, right=vb > 0, glow=i % 60 > 50, signs=(.3, .7) if i % 50 > 30 else ())
        t = time.perf_counter()
        r = v.analyze(img, W, H, x)
        took.append(time.perf_counter() - t)
        assert r.present and v.own, (kind, W, i, r.reason)
        e.append((abs(r.det.fish_x - f), abs(r.det.bar_left - bar + bw / 2), abs(r.det.bar_right - bar - bw / 2)))
    e = np.array(e)
    assert np.percentile(e, 95) < .015 and (e.max(axis=1) > .05).mean() < .02, (kind, W, np.percentile(e, 95, axis=0), e.max(axis=0))
    return f"off by {e.mean():.4f}, at most {e.max():.3f}, {1000 * np.median(took):.1f} ms a frame"


def catching(kind, rect, **kw):
    s = TrySim(rect=rect, shakes=1, win_rate=.22, lose_rate=.14, **kw)
    s.look = kind
    r = Rig(s, detector_mode=MODE[kind])
    assert r.run(fish(3), vmax=250), f"stuck: {r.states[-4:]} {r.messages[-3:]}"
    eq((s.fled, r.tel.lost, r.tel.catches), (0, 0, s.won), "lost, lost, caught")
    return f"3 of 3, on the fish {min(s.reel_inside):.2f}"


def plain(mode):
    s = Sim(rect=(0, 0, 1280, 720), shakes=1)
    r = Rig(s, detector_mode=mode)
    assert r.run(fish(3), vmax=200), f"stuck: {r.messages[-3:]}"
    eq((s.fled, r.tel.catches), (0, s.won), "lost, caught")


def scenery():
    for W, H in ((1280, 720), (1920, 1080), (2560, 1440)):
        x, y, w, h = ReelVision.search_region(W, H)
        bg = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
        for m in MODE.values():
            v = SkinVision(m)
            assert not v.analyze(bg.copy(), W, H, x).present and not v.own


def presets():
    eq(ROD_PRESETS["Tryhard Rod"][:2], (TRYHARD_MODE, "tryhard rod"), "tryhard")
    eq(ROD_PRESETS["MiguRod"][:2], (MIGU_MODE, "migurod"), "migu")
    assert all(m in PRESET_BY_MODE for m in MODE.values())


for _k, _w in (("tryhard", .17), ("migu", .40)):
    for _s in ((1920, 1080), (2560, 1440), (1280, 720)):
        TESTS[f"read_{_k}_{_s[0]}"] = lambda k=_k, s=_s, w=_w: reading(k, *s, w)
TESTS["read_tryhard_herculean"] = lambda: reading("tryhard", 1920, 1080, .13)
TESTS["read_tryhard_controlled"] = lambda: reading("tryhard", 1920, 1080, .08)
TESTS["catch_tryhard"] = lambda: catching("tryhard", (0, 0, 1280, 720), bar_w=.17)
TESTS["catch_tryhard_full_hd"] = lambda: catching("tryhard", (0, 0, 1920, 1080), bar_w=.13, seed=3)
TESTS["catch_migu"] = lambda: catching("migu", (0, 0, 1280, 720), bar_w=.40)
TESTS["catch_migu_full_hd"] = lambda: catching("migu", (0, 0, 1920, 1080), bar_w=.25, seed=3)
TESTS["plain_tryhard"] = lambda: plain(TRYHARD_MODE)
TESTS["plain_migu"] = lambda: plain(MIGU_MODE)
TESTS["scenery"] = scenery
TESTS["presets"] = presets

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
