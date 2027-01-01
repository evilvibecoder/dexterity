"""The Nevermoor's reel. The drawn one proves that the code runs and steers; the real frames (nm_frames, cut from
public videos, not shipped) prove the reading. Without that folder those tests say so and pass."""
import os
import sys
import time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from fakegame import Sim
from autofisch.appraise import is_tool
from autofisch.rodpresets import PRESET_BY_MODE
from autofisch.skins import NEVERMOOR_MODE, SKINS, SkinVision
from autofisch.vision import ReelVision
from test_engine import Rig, eq, fish

TESTS = {}


def draw(img, ox, oy, rw, rh, f, bar, bw, prog, ice=None):
    """The reel with the colours of the videos; ice = where an icicle hangs over it (0..1)."""
    u, H, W = rh / 1080, img.shape[0], img.shape[1]
    cy, tw = 0.8567 * rh - oy, 0.404 * rw
    x0 = rw / 2 - ox - tw / 2

    def box(a, b, c, d, col):
        a, c, b, d = max(0, round(a)), min(W, round(c)), max(0, round(b)), min(H, round(d))
        if c > a and d > b:
            img[b:d, a:c] = col
    box(x0, cy - 17 * u, x0 + tw, cy + 17 * u, (17, 31, 66))
    for i in range(0, int(tw / (24 * u))):
        box(x0 + i * 24 * u, cy - 6 * u, x0 + (i * 24 + 9) * u, cy + 6 * u, (34, 48, 88))
    l, r = x0 + (bar - bw / 2) * tw, x0 + (bar + bw / 2) * tw
    box(l, cy - 20 * u, r, cy + 20 * u, (211, 233, 255))
    box(l + 3 * u, cy - 17 * u, r - 3 * u, cy + 2 * u, (152, 212, 253))
    box(l + 3 * u, cy + 2 * u, r - 3 * u, cy + 17 * u, (168, 190, 253))
    if ice is not None:
        x = x0 + ice * tw
        box(x - 22 * u, 0, x + 22 * u, cy + 60 * u, (225, 240, 255))
    fx = x0 + f * tw
    box(fx - 6 * u, cy - 33 * u, fx + 6 * u, cy + 31 * u, (48, 66, 134))
    box(fx - 4 * u, cy - 32 * u, fx + 4 * u, cy + 30 * u, (84, 84, 207))
    a, w = rw / 2 - ox - 0.1093 * rw, 0.2186 * rw
    box(a, cy + 53 * u, a + w, cy + 62 * u, (20, 26, 40))
    box(a, cy + 53 * u, a + prog * w, cy + 62 * u, (55, 82, 155))


class NeverSim(Sim):
    icicles = False

    def draw(self, out, ox, oy, rw, rh):
        if self.phase != "reel":
            return super().draw(out, ox, oy, rw, rh)
        self.phase = "none"
        super().draw(out, ox, oy, rw, rh)
        self.phase = "reel"
        t = self.clock.t
        ice = (0.37 * int(t / 1.5)) % 1 if self.icicles and t % 1.5 < .3 else None
        draw(out, ox, oy, rw, rh, self.fish, self.bar, self.bar_w, self.prog, ice)


def reading(W, H):
    rng, v = np.random.default_rng(5), SkinVision(NEVERMOOR_MODE)
    x, y, w, h = ReelVision.search_region(W, H)
    bg = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
    e, p = [], []
    for i in range(150):
        bar, f = .5 + .27 * np.sin(i / 17), .5 + .45 * np.sin(i / 23 + 1)
        img = bg.copy()
        draw(img, x, y, W, H, f, bar, .42, i / 160, rng.uniform() if i % 30 > 22 else None)
        r = v.analyze(img, W, H, x)
        assert r.present and v.own, (W, i, r.reason)
        e.append((abs(r.det.fish_x - f), abs(r.det.bar_center - bar)))
        if v.progress is not None:
            p.append(abs(v.progress - i / 160))
    e = np.array(e)
    assert e.max() < .03 and len(p) > 100 and np.median(p) < .01, (e.max(axis=0), len(p), np.median(p))
    return f"off by {e.mean():.4f}, at most {e.max():.3f}"


def catching(rect, icicles, **kw):
    s = NeverSim(rect=rect, shakes=1, win_rate=.22, lose_rate=.14, **kw)
    s.icicles = icicles
    r = Rig(s, detector_mode=NEVERMOOR_MODE)
    assert r.run(fish(3), vmax=200), f"stuck: {r.states[-4:]} {r.messages[-3:]}"
    eq((s.fled, r.tel.lost, r.tel.catches), (0, 0, s.won), "lost, lost, caught")
    assert min(s.reel_inside) > .85, s.reel_inside
    return f"3 of 3, on the fish {min(s.reel_inside):.2f}"


def plain():
    s = Sim(rect=(0, 0, 1280, 720), shakes=1)
    r = Rig(s, detector_mode=NEVERMOOR_MODE)
    assert r.run(fish(3), vmax=200), f"stuck: {r.messages[-3:]}"
    eq((s.fled, r.tel.catches), (0, s.won), "lost, caught")


def names():
    assert PRESET_BY_MODE[NEVERMOOR_MODE][1] == "nevermoor" and NEVERMOOR_MODE in SKINS
    assert is_tool("Nevermoor") and is_tool("Starforged Spirit Nevermoor")
    assert not is_tool("Nevermoor Salmon") and not is_tool("Giant Nevermoor Salmon")


def real():
    from PIL import Image
    if not os.path.isdir(os.path.join(ROOT, "nm_frames")):
        return "no real frames here: not checked"
    sys.path.insert(0, ROOT)
    from nm_labels import L, NONE
    shot = lambda k: np.asarray(Image.open(os.path.join(ROOT, "nm_frames", k + ".png")))
    e = []
    for k, want in L.items():
        v = SkinVision(NEVERMOOR_MODE)
        r = v.analyze(shot(k), 1920, 1080, 460)
        assert r.present and v.own, (k, r.reason)
        a, w, d = r.track_cols[0], r.track_cols[1] - r.track_cols[0], r.det
        e.append(np.abs(np.subtract([a + q * w for q in (d.bar_left, d.bar_right, d.fish_x)], want)))
    assert np.max(e) < 4, np.max(e, axis=0)
    for k in NONE:
        v = SkinVision(NEVERMOOR_MODE)
        v.analyze(shot(k), 1920, 1080, 460)
        assert not v.own, k
    return f"{len(e)} frames, at most {np.max(e):.1f} px off; nothing on {len(NONE)} others"


for _s in ((1920, 1080), (2560, 1369), (1280, 720)):
    TESTS[f"read_{_s[0]}"] = lambda s=_s: reading(*s)
TESTS["real"] = real
TESTS["names"] = names
TESTS["catch"] = lambda: catching((0, 0, 1280, 720), False)
TESTS["catch_icicles"] = lambda: catching((0, 0, 1920, 1080), True, seed=3)
TESTS["plain"] = plain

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
