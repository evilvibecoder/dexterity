"""Reels over dark planks with black gaps, half over white sand: every one has to be seen at once.
    py tests/test_dark.py
The ground is made up here (no pictures of anybody's game)."""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), HERE]
W, H = 2560, 1370


def ground(seed):
    """Planks with black gaps between them, next to sand that can be as white as paper."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    v = (yy + xx * rng.uniform(-.3, .3)) % float(rng.uniform(60, 130))
    wood = np.array((92, 66, 72)) + 14 * np.sin(yy / 5 + 3 * np.sin(xx / 90))[..., None] + rng.normal(0, 4, (H, W, 1))
    wood[v < 22] = (14, 11, 13)
    sand = np.array((190, 172, 158)) + 10 * np.sin((xx + yy) / 40)[..., None]
    cut = rng.uniform(.25, .75) * W + .6 * (yy - .84 * H)
    g = np.where(((xx < cut) == bool(seed % 2))[..., None], sand * 1.35, wood)
    return np.clip(g * (.15, .3, .5, .75, 1., 1.3)[seed % 6], 0, 255).astype(np.uint8)


def readers():
    import fakefisch as FF
    import test_reel as TR
    import test_skins as TS
    import test_tryhard as TT
    from autofisch.detector import OlympianGodbreakerDetector
    from autofisch.skins import SkinVision
    from autofisch.vision import ReelVision
    x, y, w, h = ReelVision.search_region(W, H)

    def look(make, draw):
        def go(g, f, l, r):
            i = g[y:y + h, x:x + w].copy()
            i = draw(i, f, l, r)
            return make().analyze(np.ascontiguousarray(i), W, H, x)
        return lambda *a: (lambda q: (q.present, q.det, q.reason))(go(*a))

    def skin(fn):
        def draw(i, f, l, r):
            fn(i, f, (l + r) / 2, r - l)
            return i
        return draw

    def olympian(g, f, l, r):
        v = OlympianGodbreakerDetector()
        d = v.detect(*FF.crop(FF.draw(g.copy(), "olympian_godbreaker", f, l, r), v))
        return d.active and d.fish_detected and d.bar_detected, d, "olympian"
    plain = lambda c: (lambda i, f, l, r: TR.frame(W, H, f, l, r, bg=i.astype(float), ss=1, bar=c)[0])
    yield "normal", look(ReelVision, plain(TR.WHITE))
    yield "normal, tan bar", look(ReelVision, plain((200, 160, 120)))
    yield "tryhard", look(lambda: SkinVision(TT.MODE["tryhard"]), skin(lambda i, f, b, bw: TT.draw(i, x, y, W, H, "tryhard", f, b, bw, .4)))
    yield "fairy", look(lambda: SkinVision(TS.MODE["fairy"]), skin(lambda i, f, b, bw: TS.skin(i, x, y, W, H, "fairy", f, b, bw, .4)))
    yield "olympian", olympian

    # Halibut: the reel out of the project's own samples, cut out along its frame
    import test_special as S
    from autofisch.halibut import HalibutVision
    pic, X = S._real("start", W, H)
    r = HalibutVision().analyze(pic, W, H, X)
    (a, b), (p, q) = r.track_rows, r.track_cols
    th, mid, cx = b - a + 1, (a + b) // 2, (p + q) // 2
    keep = np.zeros(pic.shape[:2], bool)
    n = int(.0585 * H)
    keep[mid - int(.40 * n):mid + int(.42 * n), p:q + 1] = True
    c = slice(mid - n // 2 - 3, mid + n // 2 + 3), slice(cx - 7, cx + 8)
    keep[c] |= pic[c].max(axis=2) < 50

    def halibut(g, f, l, r_):
        back = g[y:y + h, x:x + w].copy()
        gap = slice(mid - n // 2 - 36, mid - n // 2) if g[0, 0, 0] % 2 else slice(mid + n // 2, mid + n // 2 + 36)
        back[gap] = (14, 11, 13)                            # the harpoon seems longer than it is
        i = np.where(keep[..., None], pic, back)
        r = HalibutVision().analyze(np.ascontiguousarray(i), W, H, X)
        return r.present and abs(r.det.bar_left - .301) < .02 and abs(r.det.bar_right - .699) < .02, type("D", (), {
            "fish_x": r.det.fish_x, "bar_left": l, "bar_right": r_}), r.reason
    yield "halibut", halibut


if __name__ == "__main__":
    bad = 0
    grounds = [ground(k) for k in range(12)]
    for name, look in readers():
        miss = []
        for k, g in enumerate(grounds):
            bw = (.3, .4, .5)[k % 3]
            l, r = .5 - bw / 2, .5 + bw / 2                 # how every reel starts
            ok, d, why = look(g, .5, l, r)
            if not ok or abs(d.fish_x - .5) > .03 or abs(d.bar_left - l) > .04 or abs(d.bar_right - r) > .04:
                miss.append((k, why if not ok else (round(d.fish_x, 2), round(d.bar_left, 2), round(d.bar_right, 2))))
        bad += bool(miss)
        print("ok   " if not miss else "FAIL ", name, miss, flush=True)
    print(bad, "failed")
    sys.exit(bool(bad))
