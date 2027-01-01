"""Recharge against a pretend altar, drawn here and read with Windows' own text reader."""
import os, sys, time, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from autofisch.sovereign import Ask, Recharger, power_bar
from autofisch.screentext import Line

W, H = 1920, 1080


class Altar:
    """gain: power per relic. kind: what its window says. SAFE: nothing here touches the real mouse or keys."""
    def __init__(s, power=80.0, gain=5.0, kind="refill", relic="Enchant Relic", size=(W, H), held=True, opens=True):
        s.power, s.gain, s.kind, s.relic, s.size, s.opens = power, gain, kind, relic, size, opens
        s.hand, s.window, s.used, s.enchanted, s.cancelled, s.front = "1" if held else "", False, 0, 0, 0, True
    def rect(s): return (0, 0) + s.size
    def focus(s): pass
    def ready(s): return s.front
    def close(s): pass
    def key(s, vk, hold=0.04):
        c = chr(vk)
        if c in "123456789": s.hand = "" if s.hand == c else c
        elif c == "E" and s.hand == "5" and s.opens: s.window = True
    def boxes(s):                               # sizes as in the game at 1920 x 1080
        w, h = s.size; k = h / 1080
        return [(int(w / 2 + a * k), int(h * .47 + 22 * k), int(w / 2 + b * k), int(h * .47 + 50 * k)) for a, b in ((-118, -10), (10, 118))]
    def click(s, x, y):
        assert s.window, "clicked without a window"
        no, yes = s.boxes()
        if no[0] <= x <= no[2] and no[1] <= y <= no[3]: s.cancelled += 1
        elif yes[0] <= x <= yes[2] and yes[1] <= y <= yes[3]:
            s.used += 1
            if s.kind == "refill": s.power = min(100, s.power + s.gain)
            else: s.enchanted += 1
        else: raise AssertionError(f"clicked beside the buttons: {x}, {y}")
        s.window, s.hand = False, ""
    def grab(s):
        w, h = s.size; k = h / 1080; im = Image.new("RGB", (w, h), (36, 34, 70)); d = ImageDraw.Draw(im)
        f = lambda n: ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", max(7, int(n * k)))
        if s.hand == "1" and s.kind != "enchant_nobar":
            y0, y1, x0, full = int(h * .9148), int(h * .9222), w / 2 - 242 * k, 484 * k
            d.rectangle((x0, y0, x0 + full, y1), fill=(12, 20, 45))
            e = max(1, full * s.power / 100)
            for x in range(int(e)): d.line((x0 + x, y0, x0 + x, y1), fill=(int(105 + 95 * x / e), int(82 + 14 * x / e), 248))
            d.text((w / 2, (y0 + y1) / 2), f"{s.power:g}% Power", font=f(12), fill="white", anchor="mm", stroke_width=1, stroke_fill="black")
        if s.window:
            d.rounded_rectangle((w / 2 - 134 * k, h * .47 - 87 * k, w / 2 + 134 * k, h * .47 + 66 * k), 4, fill=(24, 82, 56))
            t = lambda y, x, n: d.text((w / 2, h * .47 + y * k), x, font=f(n), fill="white" if n > 12 else (175, 200, 185), anchor="mm")
            t(-68, "Pick what to do with your Test", 15)
            d.text((w / 2 - 22 * k, h * .47 - 51 * k), "Rod using", font=f(15), fill="white", anchor="rm"); d.text((w / 2 - 17 * k, h * .47 - 51 * k), s.relic, font=f(15), fill=(80, 230, 190), anchor="lm")
            t(-22, "replenish its Power Level by 5%." if s.kind == "refill" else "get a new random one", 11)
            for b, x in zip(s.boxes(), ("Cancel", "Enchant")): d.rectangle(b, outline=(90, 230, 180) if x == "Enchant" else (225, 70, 105), fill=(16, 45, 38) if x == "Enchant" else (45, 14, 26)); d.text(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), x, font=f(17), fill=(90, 230, 180) if x == "Enchant" else (225, 70, 105), anchor="mm")
        return np.asarray(im)[:, :, ::-1]


def go(a, slot="5", most=10, target=95):
    r = Recharger(slot, most, target, lambda m: None, screen=a, pace=.02); r.start(); r._th.join(50); assert not r.running, "still running"; return r


def fills_up():
    a = Altar(80); r = go(a); assert (a.used, a.power, r.done) == (3, 95, 3), (a.used, a.power, r.message)
def takes_the_rod_first():
    a = Altar(90, held=False); r = go(a); assert a.used == 1 and a.power == 95, r.message
def keeps_to_the_limit():
    a = Altar(10); r = go(a, most=2); assert a.used == 2 and "sed 2" in r.message, r.message
def full_uses_nothing():
    a = Altar(97.4); r = go(a); assert a.used == 0 and "97%" in r.message, r.message
def never_enchants():
    a = Altar(50, kind="enchant"); r = go(a); assert a.used == 0 and a.cancelled == 1 and "doesn't say" in r.message, r.message
def dear_relics_are_safe():
    for z in ((1920, 1080), (1280, 720)):
      for n in ("Exalted Relic", "Cosmic Relic", "Sovereign Relic", "Twisted Relic", "Shiny Enchant Relic"):
        a = Altar(50, relic=n, size=z); r = go(a); assert a.used == 0 and a.cancelled == 1 and "plain" in r.message, (n, r.message)
def no_power_nothing_done():
    a = Altar(50); a.key = lambda vk, hold=0: setattr(a, "hand", ""); a.hand = ""; r = go(a); assert a.used == 0 and "an't see" in r.message, r.message
def altar_shut():
    a = Altar(50, opens=False); r = go(a); assert a.used == 0 and "didn't open" in r.message, r.message
def useless_relic_stops():
    a = Altar(70, gain=0); r = go(a); assert a.used == 1 and "didn't add" in r.message, r.message
def bad_slot():
    for s in ("", "1", "2", "55", "x"): a = Altar(50); assert go(a, slot=s).done == 0 and a.used == 0
def other_sizes():
    for z in ((1280, 720), (1366, 768), (1600, 900), (2560, 1369), (3840, 2160)):
        a = Altar(90, size=z); r = go(a); assert a.used == 1 and a.power == 95, (z, a.used, r.message)
def through_the_middle():                      # the words hide where the bar ends
    a = Altar(38, size=(1280, 720)); r = go(a, target=70); assert 6 <= a.used <= 7 and a.power >= 68, (a.used, a.power, r.message)
def no_bar_never_uses():                       # a rod that isn't Keeperbound has no power bar
    for z in ((1280, 720), (1920, 1080)):
        a = Altar(50, size=z, kind="enchant_nobar"); r = go(a); assert a.used == a.enchanted == 0 and not a.window and "an't see" in r.message, r.message
def stops_at_once():
    a = Altar(5, gain=.1); r = Recharger("5", 99, 95, lambda m: None, screen=a, pace=.2); r.start(); time.sleep(2); r.stop(); t = time.time(); r._th.join(5); assert not r.running and time.time() - t < 1.5
def bar_lengths():
    for z in ((1280, 720), (1366, 768), (1920, 1080), (2560, 1369)):
        for p in (6, 12, 33, 45, 50, 57, 62, 81, 94, 98.5, 100):
            v = power_bar(Altar(p, size=z).grab()); assert v is not None and abs(v - p) <= (9 if 38 < p < 63 else 1.5), (z, p, v)
        for a in (Altar(50, held=False, size=z), Altar(50, kind="enchant_nobar", size=z)): assert power_bar(a.grab()) is None
    assert power_bar(np.full((720, 1280, 3), 250, np.uint8)) is None and power_bar(np.full((720, 1280, 3), (250, 90, 120), np.uint8)) is None
def readings():
    L = lambda t: [Line(t, 0, 0, 100, 10)]
    a = lambda t: Ask(L(t) + L("Cancel") + L("Enchant")); assert not Ask(L("using Enchant Relic")).open and a("rod using Enchant Reuc x1").plain_relic
    for bad in ("using Cosmic Relic", "using Shiny Enchant Relic", "using Exalted Relic", "using Twisted Relic", "enchant your rod"): assert not a(bad).plain_relic, bad

if __name__ == "__main__":
    bad = 0; T = [f for n, f in list(globals().items()) if callable(f) and getattr(f, "__module__", "") == "__main__" and n not in ("go", "Altar") and (len(sys.argv) < 2 or n in sys.argv[1:])]
    for f in T:
        t = time.time()
        try: f(); print(f"ok   {f.__name__} {time.time() - t:.1f}s", flush=True)
        except Exception: bad += 1; print("FAIL", f.__name__, traceback.format_exc()[-500:], flush=True)
    print(f"{len(T) - bad}/{len(T)} passed"); sys.exit(bool(bad))
