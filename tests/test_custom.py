"""D.R.E.D.'s two fish, the profile with picked colours, and counting only real catches. Simulated, no real input."""
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from fakegame import Sim
from autofisch import catchtext, customrod as CR, dred
from autofisch.engine import FischEngine
from autofisch.screentext import Line
from autofisch.skins import DRED_MODE, SkinVision
from autofisch.vision import ReelVision
from test_engine import Rig, eq, fish

TESTS = {}


def post(img, x, y0, y1, w, colours):
    x0 = int(round(x - w / 2))
    for i, y in enumerate(range(max(0, y0), min(img.shape[0], y1))):
        img[y, max(0, x0):x0 + w] = colours[i // 5 % len(colours)]


def dred_reel(img, ox, oy, W, H, f1, f2, bar, bw, prog=0.4):
    s, rng = H / 1080, np.random.default_rng(3)
    cy, half, cx = .8567 * H - oy, .191 * W, W / 2 - ox
    a, b = int(cx - half - 36 * s), int(cx + half + 36 * s)
    for d in range(int(-44 * s), int(45 * s)):
        y, q = int(cy + d), d / s
        if 0 <= y < img.shape[0]:
            v = np.interp(q, np.r_[np.arange(-44, -22), np.arange(23, 45)], dred.TOP + dred.LOW) if abs(q) > 22 \
                else 62 if q < -2 else 150
            img[y, a:b] = np.clip(v + (rng.normal(0, 18, (b - a, 1)) if -2 <= q <= 22 else 0), 0, 255)
    px = lambda v: cx - half + v * 2 * half
    y0, y1 = int(cy - 22 * s), int(cy + 22 * s)
    img[y0:y1, int(px(bar - bw / 2)):int(px(bar + bw / 2))] = 58
    for k, col in ((.25, (200, 10, 10)), (.5, (90, 70, 10)), (.75, (10, 90, 20))):
        x, r = int(px(bar + (k - .5) * bw)), int(11 * s)
        img[int(cy) - r:int(cy) + r, x - r:x + r] = col
    post(img, px(f1), int(cy - 60 * s), int(cy + 55 * s), max(3, int(6 * s)), ((225, 222, 215), (190, 188, 180)))
    post(img, px(f2), int(cy - 60 * s), int(cy + 55 * s), max(3, int(6 * s)), ((120, 150, 230), (60, 90, 200), (150, 170, 235)))
    p, n = int(cy + 66 * s), int(.21 * W)
    img[p:p + max(3, int(8 * s)), int(cx - n / 2):int(cx + n / 2)] = 30
    img[p:p + max(3, int(8 * s)), int(cx - n / 2):int(cx - n / 2 + n * prog)] = 180


def read_dred(W, H):
    v, rng = SkinVision(DRED_MODE), np.random.default_rng(8)
    x, y, w, h = ReelVision.search_region(W, H)
    bg = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
    f1, f2, bar, n = .3, .5, .4, 0
    for i in range(150):
        f1, f2 = (float(np.clip(q + rng.normal(0, .012), .03, .97)) for q in (f1, f2))
        bar = float(np.clip(bar + rng.normal(0, .015), .27, .73))
        img = bg.copy()
        dred_reel(img, x, y, W, H, f1, f2, bar, .54, i / 170)
        r = v.analyze(img, W, H, x)
        assert r.present and v.own, (W, i, r.reason)
        assert abs(r.det.bar_center - bar) < .02, (W, i, r.det.bar_center, bar)
        if abs(f1 - f2) > .04:
            n += 1
            want = (f1 + f2) / 2 if abs(f1 - f2) < .5 else None
            assert want is None or abs(r.det.fish_x - want) < .02, (W, i, r.det.fish_x, f1, f2)
    return f"{n} with the fish apart"


class DredSim(Sim):
    look = "dred"
    both = 0
    frames = 0

    def second(self):
        return float(np.clip(self.fish + .16 * np.sin(self.clock.t * 1.3), .02, .98))

    def draw(self, out, ox, oy, rw, rh):
        if self.phase != "reel":
            return super().draw(out, ox, oy, rw, rh)
        self.phase = "none"
        super().draw(out, ox, oy, rw, rh)
        self.phase = "reel"
        if self.look == "dred":
            f2 = self.second()
            self.frames += 1
            self.both += all(abs(q - self.bar) < self.bar_w / 2 for q in (self.fish, f2))
            dred_reel(out, ox, oy, rw, rh, self.fish, f2, self.bar, self.bar_w, self.prog)
        else:
            candy(out, ox, oy, rw, rh, self.fish, self.bar, self.bar_w, self.prog)


def catch_dred(rect):
    s = DredSim(rect=rect, shakes=1, win_rate=.22, lose_rate=.14, bar_w=.54)
    r = Rig(s, detector_mode=DRED_MODE)
    assert r.run(fish(3), vmax=200), f"stuck: {r.states[-4:]} {r.messages[-3:]}"
    eq((s.fled, r.tel.lost, r.tel.catches), (0, 0, s.won), "lost, lost, caught")
    assert s.both > .85 * s.frames, (s.both, s.frames)
    return f"both fish on the bar {100 * s.both / s.frames:.0f}%"


BAR, STRIPE, FISH = (224, 84, 170), (250, 190, 60), (30, 220, 235)


def candy(img, ox, oy, W, H, f, bar, bw, prog):
    """A skin nobody has read before: striped bar on a light, striped track."""
    s, cy, half, cx = H / 1080, .85 * H - oy, .202 * W, W / 2 - ox
    y0, y1 = int(cy - 20 * s), int(cy + 20 * s)
    a, b = int(cx - half), int(cx + half)
    img[y0:y1, a:b] = np.where((np.arange(b - a) // max(4, int(14 * s)) % 2)[None, :, None], (190, 210, 180), (150, 180, 150))
    p, q = int(cx - half + (bar - bw / 2) * 2 * half), int(cx - half + (bar + bw / 2) * 2 * half)
    img[y0:y1, p:q] = np.where((np.arange(q - p) // max(4, int(18 * s)) % 2)[None, :, None], BAR, STRIPE)
    x, k = int(cx - half + f * 2 * half), max(2, int(3 * s))
    img[int(cy - 34 * s):int(cy + 34 * s), x - k:x + k] = FISH
    n, u = int(.21 * W), int(cy + 52 * s)
    img[u:u + max(3, int(9 * s)), int(cx - n / 2):int(cx + n / 2)] = 24
    img[u:u + max(3, int(9 * s)), int(cx - n / 2):int(cx - n / 2 + n * prog)] = 235


def picked(W, H):
    """The way the window does it: click the bar twice, the fish once."""
    x, y, w, h = ReelVision.search_region(W, H)
    img = np.full((h, w, 3), 90, np.uint8)
    candy(img, x, y, W, H, .2, .6, .4, .3)
    cy, n, half = int(.85 * H - y), int(18 * H / 1080), .202 * W
    left = int(W / 2 - x - half + .4 * 2 * half)
    d = {"tol": 30}
    d["y"], d["h"] = CR.bar_rows(img, left + n // 2, cy + 5, H)
    assert abs(d["y"] - .85) < .006 and abs(d["h"] - 40 / 1080) < .006, d
    d["bar"] = [CR.pick(img, left + n // 2, cy), CR.pick(img, left + n + n // 2, cy)]
    d["fish"] = [CR.pick(img, int(W / 2 - x - half + .2 * 2 * half), cy)]
    assert CR.ready(d) and CR.clean(d) == d, d
    return d


def read_custom(W, H):
    d, rng = picked(W, H), np.random.default_rng(4)
    v = CR.CustomVision(d)
    x, y, w, h = ReelVision.search_region(W, H)
    bg = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
    assert not v.analyze(bg.copy(), W, H, x).present, "sees a reel in the scenery"
    f, bar, e, p = .5, .5, [], []
    for i in range(150):
        f, bar = float(np.clip(f + rng.normal(0, .015), .02, .98)), float(np.clip(bar + rng.normal(0, .015), .2, .8))
        img = bg.copy()
        candy(img, x, y, W, H, f, bar, .4, i / 170)
        r = v.analyze(img, W, H, x)
        assert r.present, (W, i, r.reason)
        e.append((abs(r.det.fish_x - f), abs(r.det.bar_center - bar)))
        if v.progress is not None:
            p.append(abs(v.progress - i / 170))
    e = np.array(e)
    assert e.max() < .03 and len(p) > 100 and np.median(p) < .03, (W, e.max(axis=0), len(p))
    for _ in range(40):
        r = v.analyze(bg.copy(), W, H, x)
    assert not r.present and not v.own
    return f"off by {e.mean():.4f}, at most {e.max():.3f}"


def catch_custom(rect):
    s = DredSim(rect=rect, shakes=1, win_rate=.22, lose_rate=.14)
    s.look = "candy"
    r = Rig(s, detector_mode=CR.CUSTOM_MODE, custom_rod=picked(*rect[2:]))
    assert r.run(fish(3), vmax=200), f"stuck: {r.states[-4:]} {r.messages[-3:]}"
    eq((s.fled, r.tel.lost, r.tel.catches), (0, 0, s.won), "lost, lost, caught")


def bad_settings():
    for d in (None, [], {}, {"bar": "red"}, {"bar": [[1, 2]], "fish": [[1, 2, 3]], "y": .85, "h": .04},
              {"bar": [[1, 2, 3]], "fish": [[1, 2, 3]], "y": "x", "h": .04}, {"tol": float("nan")}):
        assert not CR.ready(d), d
        v = CR.CustomVision(d)
        assert not v.analyze(np.zeros((300, 900, 3), np.uint8), 1280, 720, 300).present


def judge():
    """Text = caught; no text once it could be read = got away, whatever the progress bar said."""
    import mss
    real, now = catchtext.CatchText.run, {"text": ""}

    def run(self):
        while not self._halt.is_set() and self.looks < 4:
            if catchtext.says_caught([Line(now["text"], 0, 0, 1, 1)]):
                self.seen = True
                return
            self.looks += 1
            time.sleep(.01)
    catchtext.CatchText.run = run

    def case(j, first, text):
        now["text"] = text
        tot = np.array(j.open((0, 0, 1280, 720), first))
        said = tuple(tot)
        time.sleep(.15)
        return said, tuple(int(q) for q in tot + j.poll())
    try:
        yes, pet = "You just caught a Shiny Mullet at 1.3kg! (1/51)", "Extra! Your Smudge caught a Driftwood at 0.6kg!"
        j = catchtext.CatchJudge()
        eq(case(j, True, ""), ((1, 0), (1, 0)), "never read, full bar")
        eq(case(j, False, ""), ((0, 1), (0, 1)), "never read, empty bar")
        eq(case(j, None, ""), ((0, 0), (0, 1)), "never read, no idea")
        eq(case(j, False, yes), ((0, 1), (1, 0)), "text corrects it")
        eq(j.trust, True, "trusted")
        eq(case(j, True, ""), ((0, 0), (0, 1)), "bar said caught, the game didn't")
        eq(case(j, True, pet), ((0, 0), (0, 1)), "the pet's fish")
        eq(case(j, None, yes), ((0, 0), (1, 0)), "text only")
        eq(tuple(j.close()), (0, 0), "nothing left")
    finally:
        catchtext.CatchText.run = real


def film(draw, W, H, n=36, half=.202, bw=.4):
    """Pictures like the recorder's: scenery, a reel moving, scenery."""
    rng = np.random.default_rng(5)
    x, y, w, h = ReelVision.search_region(W, H)
    base = Sim(rect=(0, 0, W, H)).bg(W, H)[y:y + h, x:x + w]
    f, b, out, true = .5, .5, [], {}
    for i in range(n + 12):
        img = np.roll(base, i * 2, axis=1).copy()
        if 6 <= i < n + 6:
            f = float(np.clip(f + rng.normal(0, .09), .03, .97))
            b = float(np.clip(b + np.clip(f - b, -.12, .12) + rng.normal(0, .04), bw / 2, 1 - bw / 2))
            draw(img, x, y, W, H, f, b, bw, (i - 6) / n)
            true[i] = W / 2 - x - half * W + b * 2 * half * W, W / 2 - x - half * W + f * 2 * half * W
        out.append(img)
    return out, true


def right(res, true, W):
    n = sum(res.hits[i] is not None and abs((res.hits[i][0] + res.hits[i][1]) / 2 - b) < .02 * W
            and abs(res.hits[i][2] - f) < .02 * W for i, (b, f) in true.items())
    assert n >= .9 * len(true), (n, len(true), res.mode, res.profile)
    return f"{n} of {len(true)}"


def learn_new(W, H):
    from autofisch.learnrod import by_hand, learn
    frames, true = film(candy, W, H)
    r = learn(frames, W, H)
    assert r and r.mode == CR.CUSTOM_MODE and CR.ready(r.profile), r
    note = right(r, true, W)
    d = picked(W, H)
    q = by_hand(frames, W, H, d["bar"][:1], d["fish"], (d["y"], d["h"]))        # one click on a striped bar
    assert q, "shown by hand"
    return note + ", by hand " + right(q, true, W)


def learn_known():
    from autofisch.learnrod import learn
    from fakeskin import skin
    for kind, mode in (("angel", "rod:fallen_divinity"), ("requiem", "rod:requiem")):
        frames, true = film(lambda im, x, y, W, H, f, b, bw, p: skin(im, x, y, W, H, kind, f, b, bw, p), 1280, 720)
        r = learn(frames, 1280, 720)
        assert r and r.mode == mode and r.profile is None, (kind, r and r.mode)


def learn_nothing():
    from autofisch.learnrod import learn
    frames, _ = film(lambda *a: None, 1280, 720)
    assert learn(frames, 1280, 720) is None and learn(frames[:4], 1280, 720) is None and learn([], 1280, 720) is None
    r = learn(frames, 1280, 720, lambda: True)
    assert r is None, "stops when the window is closed"


def rod_name():
    names = {"halibut_harpoon": "halibut", "rod:tempest": "tempest", "rod:depths": "rod of the depths", "x": "pinion"}
    for t, want in (("Empyrean Halibut -Harpoon", "halibut_harpoon"), ("Tempest Halibut Harpoon", "halibut_harpoon"),
                    ("Clever Wise Pinion's Aria", "x"), ("Rod of the Depths", "rod:depths"), ("Equipment Bag", None), ("", None)):
        assert CR.held_rod(["", t], names) == want, (t, CR.held_rod([t], names))
    q = lambda y: {"bar": [[20, 47, 38]], "fish": [[21, 22, 19]], "y": y, "h": .03, "tol": 40}
    assert not CR.ready(q(.8948)) and CR.ready(q(.8567)), "a bar in the text under the reel"


TESTS["rod_name"] = rod_name
TESTS["learn_new_720"] = lambda: learn_new(1280, 720)
TESTS["learn_new_1080"] = lambda: learn_new(1920, 1080)
TESTS["learn_known"] = learn_known
TESTS["learn_nothing"] = learn_nothing
for _s in ((1280, 720), (1920, 1080), (2560, 1369)):
    TESTS[f"read_dred_{_s[0]}"] = lambda s=_s: read_dred(*s)
    TESTS[f"read_custom_{_s[0]}"] = lambda s=_s: read_custom(*s)
TESTS["catch_dred"] = lambda: catch_dred((0, 0, 1280, 720))
TESTS["catch_dred_full_hd"] = lambda: catch_dred((0, 0, 1920, 1080))
TESTS["catch_custom"] = lambda: catch_custom((0, 0, 1280, 720))
TESTS["catch_custom_full_hd"] = lambda: catch_custom((0, 0, 1920, 1080))
TESTS["bad_settings"] = bad_settings
TESTS["judge"] = judge


def short_text():
    """The real thread: the text shows as soon as the bar is gone and is away before the reel counts as over."""
    from autofisch import engine
    class Shot:
        height, width = 20, 20
        def __init__(self, v):
            self.bgra = bytes([v]) * 1600
    class Screen:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def grab(self, box): return Shot(1 if t0 <= time.perf_counter() < t0 + 1.2 else 0)
    class Mss:
        mss = Screen
    def slow(img, k):                                  # a slow PC
        time.sleep(.25)
        return [Line("You just caught a Big Cod" if img[0, 0, 0] else "Click! Hold anywhere!", 0, 0, 1, 1)]
    real, engine.mss = engine.mss, Mss
    try:
        def fish(text_in, first):
            nonlocal t0
            t0 = time.perf_counter() + text_in
            j.peek((0, 0, 1280, 720), True)
            time.sleep(1.4)
            tot = np.array(j.open((0, 0, 1280, 720), first))
            end = time.time() + 12
            while j._watch is not None and time.time() < end:
                time.sleep(.05)
                tot = tot + j.poll()
            return tuple(int(q) for q in tot)
        t0, j = 0, catchtext.CatchJudge(slow)
        j.trust = True
        eq(fish(.1, False), (1, 0), "gone before the reel was over")
        eq(fish(-9, True), (0, 1), "no text at all")
        j.peek((0, 0, 1280, 720), True)                # only a flash: the bar is back
        early = j._early
        j.peek((0, 0, 1280, 720), False)
        early.join(1)
        eq((early.is_alive(), j._early), (False, None), "flash")
    finally:
        engine.mss = real


TESTS["short_text"] = short_text

if __name__ == "__main__":
    pick, bad = sys.argv[1:], 0
    for name, fn in TESTS.items():
        if pick and not any(p in name for p in pick):
            continue
        t = time.perf_counter()
        try:
            note = fn() or ""
            print(f"ok   {name:26s}{time.perf_counter() - t:5.1f}s  {note}", flush=True)
        except Exception as e:
            bad += 1
            print(f"FAIL {name:26s}{type(e).__name__}: {e}", flush=True)
    print("all passed" if not bad else f"{bad} FAILED")
    sys.exit(bool(bad))
