"""Lemonade Serenade minigame, drawn from a real picture and a recording of it (test helper)."""
import numpy as np

YELLOW = ((254, 236, 104), (255, 215, 94), (254, 189, 76))         # bar colour top / middle / bottom
PINK = ((255, 176, 214), (252, 138, 192), (236, 104, 170))         # while squeezed
GREEN = ((176, 236, 120), (140, 220, 88), (104, 196, 64))
WOOD = ((206, 132, 80), (170, 90, 34))                             # track colour left / right end
RIM, VINE, MARK = (98, 55, 22), (122, 80, 35), (67, 73, 91)


def box(img, x0, y0, x1, y1, col):
    H, W = img.shape[:2]
    x0, x1, y0, y1 = max(0, round(x0)), min(W, round(x1)), max(0, round(y0)), min(H, round(y1))
    if x1 > x0 and y1 > y0:
        img[y0:y1, x0:x1] = col


def lemon(img, ox, oy, rw, rh, fish, bar, bar_w, prog=0.3, drops=0, falling=(), skin=YELLOW, wood=WOOD, dim=1.0):
    """Draw on img, a cut of the rw x rh window whose top left corner is (ox, oy)."""
    ph = 0.0585 * rh
    tw, cx, cy = 12.9 * ph, rw / 2 - ox, 0.857 * rh - oy
    x0, u = cx - tw / 2, ph / 62.0                                   # u: 1 px of the picture
    H, W = img.shape[:2]
    if cy + 90 * u < 0 or cy - 90 * u > H:
        return
    xs = np.arange(max(0, int(x0 - 8 * u)), min(W, int(x0 + tw + 8 * u)))
    s = (xs - x0) / tw
    # vines weave across the track, behind it
    for sign, amp in ((-1, 26), (1, 24)):
        yv = cy + sign * u * (18 + amp * np.abs(np.sin(s * np.pi * 2.6 + (0.3 if sign < 0 else 1.6)))
                              * (np.abs(s - 0.5) > 0.06))
        a, b = max(0, int(yv.min() - 6 * u)), min(H, int(yv.max() + 6 * u) + 1)
        if len(xs) and b > a:
            on = np.abs(np.arange(a, b)[:, None] + 0.5 - yv[None]) <= 5 * u
            img[a:b, xs[0]:xs[-1] + 1][on] = VINE
    for lx in (-0.05, 0.05):                                          # leaves under the middle
        box(img, cx + lx * tw - 10 * u, cy + 34 * u, cx + lx * tw + 10 * u, cy + 56 * u, (104, 222, 70))
    box(img, x0 - 3 * u, cy - 20 * u, x0 + tw + 3 * u, cy + 21 * u, RIM)
    y0, y1 = max(0, round(cy - 16 * u)), min(H, round(cy + 17 * u))
    if len(xs) and y1 > y0:
        t = np.clip(s, 0, 1)[:, None]
        k = np.clip(1 - 0.28 * (np.arange(y0, y1) > cy + 11 * u), 0, 1)[:, None, None]
        img[y0:y1, xs] = ((np.array(wood[0]) * (1 - t) + np.array(wood[1]) * t)[None] * k).astype(np.uint8)
    # bar: pointed like a lemon at both ends, colour runs from top to bottom
    bl, br = x0 + (bar - bar_w / 2) * tw, x0 + (bar + bar_w / 2) * tw
    for y in range(max(0, round(cy - 21 * u)), min(H, round(cy + 21 * u))):
        v = (y + 0.5 - (cy - 21 * u)) / (42 * u)
        a, b, f = (skin[0], skin[1], v * 2) if v < 0.5 else (skin[1], skin[2], v * 2 - 1)
        tip = (2 + 7 * min(1, abs(2 * v - 1) * 1.15) ** 1.6) * u
        box(img, bl + tip, y, br - tip, y + 1, tuple(int(p * (1 - f) + q * f) for p, q in zip(a, b)))
    if bar_w > 0.12:
        dark = tuple(int(c * 0.76) for c in skin[1])                  # the two arrows
        for ax in (bl + 58 * u, br - 58 * u):
            box(img, ax - 13 * u, cy - 1.5 * u, ax + 13 * u, cy + 1.5 * u, dark)
            box(img, ax - 4 * u, cy - 11 * u, ax + 4 * u, cy + 11 * u, dark)
    for i in range(drops):                                            # lemons over the bar while squeezing
        dx = (bl + br) / 2 + (i - (drops - 1) / 2) * 40 * u
        box(img, dx - 14 * u, cy - 78 * u, dx + 14 * u, cy - 40 * u, (252, 212, 72))
    for f, h in falling:                                              # and coming down after it
        dx = x0 + f * tw
        box(img, dx - 9 * u, cy - h * u - 14 * u, dx + 9 * u, cy - h * u, (252, 212, 72))
    fx = x0 + fish * tw
    box(img, fx - 4.5 * u, cy - 31 * u, fx + 4.5 * u, cy + 31 * u, MARK)
    box(img, fx - 30 * u, cy - 88 * u, fx + 30 * u, cy - 42 * u, (252, 212, 72))        # lemon fish
    box(img, cx - 213 * u, cy + 55 * u, cx + 213 * u, cy + 64 * u, (40, 36, 38))
    box(img, cx - 213 * u, cy + 55 * u, cx + (426 * prog - 213) * u, cy + 64 * u, (252, 215, 95))
    if dim != 1.0:
        img[:] = np.clip(img * dim, 0, 255).astype(np.uint8)
