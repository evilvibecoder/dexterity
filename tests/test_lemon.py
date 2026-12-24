"""Lemonade Serenade: reading its reel and deciding when to squeeze. Run: py tests/test_lemon.py
(drawn frames only; sends no input)"""
import os
import sys
import types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakefisch import scene                                            # noqa: E402  (sets the path)
import numpy as np                                                     # noqa: E402
from fakelemon import GREEN, PINK, YELLOW, lemon                       # noqa: E402
from autofisch.lemon import LemonSqueeze, LemonVision as LV            # noqa: E402


def frame(W, H, fish, bar, bw, base=(110, 116, 124), **kw):
    X, Y, w, h = LV.search_region(W, H)
    img = scene(W, H, base)[Y:Y + h, X:X + w].copy()
    if fish is not None:
        lemon(img, X, Y, W, H, fish, bar, bw, **kw)
    return img


def look(v, img, W, H):
    X, _, _, h = LV.search_region(W, H)
    b = v.lock_band(H)
    b0, b1 = (b[0], min(h, b[1])) if b else (0, h)
    return v.analyze(np.ascontiguousarray(img[b0:b1]), W, H, X, row_off=b0)


def right(r, fish, bar, bw):
    d = r.det
    return r.present and abs(d.fish_x - fish) < .02 and abs(d.bar_left - bar + bw / 2) < .035 \
        and abs(d.bar_right - bar - bw / 2) < .035


def test_reads_every_size_colour_and_place():
    for W, H in ((1024, 768), (1280, 720), (1920, 1080), (2560, 1369)):
        for base in ((20, 22, 30), (235, 225, 230), (150, 90, 45), (250, 215, 100)):
            for skin in (YELLOW, PINK, GREEN):
                for bw in (.72, .48, .16):
                    for bar in (bw / 2 + .005, .5, 1 - bw / 2 - .005):
                        for f in (.03, .45, .97):
                            r = look(LV(), frame(W, H, f, bar, bw, base, skin=skin), W, H)
                            assert right(r, f, bar, bw), (W, base, bw, bar, f, r.reason, r.det)


def test_nothing_on_plain_scenes():
    for W, H in ((1280, 720), (2560, 1369)):
        for base in ((20, 22, 30), (110, 116, 124), (235, 225, 230), (150, 90, 45)):
            assert not look(LV(), frame(W, H, None, 0, 0, base), W, H).present


def test_follows_a_squeeze_to_both_ends():
    for W, H in ((1280, 720), (2560, 1369)):
        v = LV()
        for i in range(120):
            bw = .48 - .32 * min(1, i / 60) if i < 80 else min(.48, .16 + .03 * (i - 80))
            bar = min(1 - bw / 2, .3 + i * .012)
            f = min(1.0, max(0.0, .5 + .6 * np.sin(i / 14)))
            fall = [(f, 40 - i % 60)]                                  # a lemon passes the marker
            r = look(v, frame(W, H, f, bar, bw, skin=PINK if 20 < i < 80 else YELLOW, falling=fall,
                              dim=1 - .4 * np.sin(i / 120 * np.pi)), W, H)
            assert r.present and abs(r.det.fish_x - f) < .03, (W, i, f, r.reason, r.det)


def test_lets_go_when_the_reel_ends():
    v = LV()
    assert look(v, frame(1280, 720, .5, .5, .48), 1280, 720).present
    left = [look(v, frame(1280, 720, None, 0, 0), 1280, 720).present for _ in range(20)]
    assert not any(left[13:]) and v.lock_band(720) is None


def det(fish, w, right=1.0):
    return types.SimpleNamespace(fish_x=fish, bar_width=w, bar_left=right - (w or 0), bar_right=right)


def test_squeeze_only_when_the_fish_stays_covered():
    s, t = LemonSqueeze(), 10.0
    assert not s.update(det(.3, .48, .6), t)                           # fish on the left: never
    assert not s.update(det(.55, .48, .8), t + 1)                      # too close to the bar's edge
    s.reset()
    w, t0, held = .48, 20.0, 0
    for i in range(400):
        t = t0 + i / 100
        if not s.update(det(.80, w), t):
            break
        held, w = t - t0, max(.16, w - .128 / 100)
        assert 1 - w < .80 - .03, "let go too late"
    assert held > 1.5, held
    assert not s.update(det(.80, .48), t + .3) and s.update(det(.80, .48), t + 1.2)     # rests in between


def test_squeeze_gives_up():
    s = LemonSqueeze()
    for i in range(100):
        on = s.update(det(.70, .48, .72), i / 100)
    assert not on, "held although the bar does not move right"
    s.reset()
    assert s.update(det(.8, .48), 5.0)
    assert not s.update(det(None, None), 5.5, seen=False), "held blind"


if __name__ == "__main__":
    bad = 0
    for n, f in list(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f()
                print("PASS", n)
            except Exception as e:
                bad += 1
                print("FAIL", n, type(e).__name__, str(e)[:400])
    print("ALL PASSED" if not bad else f"{bad} FAILED")
    sys.exit(1 if bad else 0)
