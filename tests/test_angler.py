"""Auto Angler against a pretend Angler and real pictures.   py tests/test_angler.py"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PIL import Image
from autofisch import angler as A, screentext
from autofisch.screentext import Line

bad = 0
def check(name, ok, info=""):
    global bad
    bad += not ok
    print(("ok   " if ok else "FAIL ") + name, "" if ok else info)

# ---------------------------------------------------------------- sentences
P = lambda t: A.parse(t)
check("ask", P("36,801 Angler [Quests] Did you get the Snook? Yeah, here it is!") == A.Say("ask", "Snook"))
check("ask, two words", P("Did you get the Great White Shark? Not yet.").fish == "Great White Shark")
check("need", P("I need you to find a Red Snapper in Moosewood.") == A.Say("need", "Red Snapper", place="Moosewood"))
check("offer", P("Psst! I may have a job for you...").kind == "offer")
check("wait", P("I don't have any new jobs yet. Come back in 113 seconds!") == A.Say("wait", seconds=113))
check("wait, number missed", P("I don't have any new joys yet. Come back in") == A.Say("wait"))
check("half a sentence", P("Did you get the Sno") is None and P("Psst!") is None and P("I need you to find a Red") is None)
check("hold", P("I don't see it. Hold out the Snook so I can see it.") == A.Say("hold", "Snook"))
check("thanks", P('"Angler Quest" was completed!').kind == "thanks")
for t, w in (("Angler {Quests/ Oid you get the Snook?", "Snook"), ("Did yau get the Red Snapper?", "Red Snapper"), ("tsl Oid you get the SnookO", "Snook"),
             ("Did you get the Snoo k?", "Snook"), ("Oid yau get the Trout 1. [\"Yeah, here it is!", "Trout")):
    check("misread ask: " + t, P(t) == A.Say("ask", w), P(t))
for t, k in (("I don't have any new jabs yet. Come back in 113 seconds!", "wait"), ("I don't have any jobs yet- Como back in 113 seconds!", "wait"), ("don't have any new jors yet.", "wait"),
             ("I need you Io find a Red Snapper in Moosewo d.", "need"), ("Alrightt well, come back vv'hen you're done", "bye"), ("Alright, well, come back when you ire done...", "bye"),
             ("Why don't you corne back later for another j", "thanks"), ("Why don't you come bac later for another jo ?", "thanks")):
    check("misread: " + t, P(t) is not None and P(t).kind == k, P(t))
check("misread wait keeps the seconds", P("I don't have any new jabs yet. Come back in 113 seconds!").seconds == 113)
for t in ("Did you get the Red", "Did you get the Bo", "Did you", "Talk Shipwright Not yet", "Hello you there?", "Yeah, here it is!"):
    check("not a sentence: " + t, P(t) is None, P(t))
check("the answer is enough when the fish is known", A.parse('l. "Yeah, here it is!"', "Snook") == A.Say("ask", "Snook") and A.parse("Did you get the Red", "Snook") is None)
check("nothing", P("Shipwright Talk 36,801") is None)

# ---------------------------------------------------------------- real pictures
if screentext.available() is None:
    pic = lambda n: np.asarray(Image.open(Path(__file__).parent / "angler" / f"{n}.png").convert("RGB"))[:, :, ::-1]
    for n, want in (("ask", A.Say("ask", "Snook")), ("need", A.Say("need", "Red Snapper", place="Moosewood")), ("wait", A.Say("wait", seconds=113))):
        got = A.parse(A.rows_of(screentext.read(A.clear(pic(n)), 2)))
        check(f"picture {n}", got == want, got)
    L = screentext.read(pic("bag"), 2)
    bag = A.find_bag(L)
    check("bag found", bag is not None and abs(bag.u - 1) < 0.02, bag)
    fish = A.fish_in(L, bag, "Snook")
    at = [(round((f.pos[0] - bag.x - 117) / 69.1) + 1, round((f.pos[1] - bag.y - 69) / 69.1) + 1) for f in fish if f.plain]
    check("only the plain ones", at == [(5, 3), (9, 3), (1, 4), (2, 4), (3, 4)], at)
    check("another fish isn't there", A.fish_in(L, bag, "Red Snapper") == [])
    L = screentext.read(pic("one"), 2)
    bag = A.find_bag(L)
    f = A.fish_in(L, bag, "Walleye")
    check("one fish, weight not readable", len(f) == 1 and not f[0].plain and A.stacks(L, bag) == 1, (f, L))
    class Pic:                              # a still picture instead of the game
        def __init__(s, im): s.im = np.ascontiguousarray(np.asarray(im)[:, :, ::-1])
        def rect(s): return (0, 0, s.im.shape[1], s.im.shape[0])
        def ready(s): return True
        def grab(s): return s.im
    WIN = lambda n: np.asarray(Image.open(Path(__file__).parent / "angler" / f"{n}.png").convert("RGB"))
    def window(n, H, x, y):                 # the cut-out back at its place in a 2560 x 1369 window, then that window made smaller
        full = np.full((1369, 2560, 3), 90, np.uint8); a = WIN(n); full[y:y + a.shape[0], x:x + a.shape[1]] = a
        return Image.fromarray(full).resize((round(2560 * H / 1369), H), Image.LANCZOS)
    for H in (1080, 1008, 900, 768, 720):
        for n, w in (("ask", ("ask", "Snook")), ("need", ("need", "Red Snapper")), ("wait", ("wait", ""))):
            a = A.AutoAngler(1, False, print, screen=Pic(window(n, H, 990, 330))); got = a._hear(True)
            check(f"{n} in a window {H} high", got is not None and (got.kind, got.fish) == w, got)
        W = H * 16 // 9; im = window("bag", 1369, 820, 900).crop(((2560 - W) // 2, 1369 - H, (2560 - W) // 2 + W, 1369))      # the bag keeps its size
        a = A.AutoAngler(1, False, print, screen=Pic(im)); b = a._bag(True)
        L = a._page(b)[0] if b else []; f = [round(q.pos[0]) for q in (A.fish_in(L, b, "Snook") if b else []) if q.plain]
        check(f"bag in a window {H} high", b is not None and abs(b.u - 1) < .02 and len(f) == 5, (b, f))
    for H in (1080, 900, 768, 720):          # should the bag shrink after all: never a special one as plain
        a = A.AutoAngler(1, False, print, screen=Pic(window("bag", H, 820, 900))); b = a._bag(True)
        f = a._agreed(A.fish_in(a._look(*a._bag_box(), size=3.0), b, "Snook"), b, "Snook") if b else []
        at = [(round((q.pos[0] - b.x) / b.u / 69.1 - 117 / 69.1) + 1, round((q.pos[1] - b.y) / b.u / 69.1 - 1) + 1) for q in f if q.plain]
        check(f"shrunk bag {H}: only plain ones", b is not None and set(at) <= {(5, 3), (9, 3), (1, 4), (2, 4), (3, 4)} and (at or H < 1000), (b, at))
    hid = [Line("View", 1642, 961, 40, 14), Line("52 Items \u2022 48 Stacks", 962, 970, 170, 14)]
    b = A.find_bag(hid); check('bag found with "Sort By" covered', b is not None and abs(b.x - 889) < 4 and abs(b.u - 1) < .02, b)
else:
    print("skip pictures:", screentext.available())

# ---------------------------------------------------------------- a pretend game
BAG = A.Bag(888, 968, 1.0)
class Game:
    def __init__(s, fish, quests, wrong=False, cool=2):
        s.fish, s.quests, s.wrong, s.cool = list(fish), list(quests), wrong, cool
        s.taken = s.open = s.typing = False; s.query = ""; s.held = None; s.talk = None; s.wait = 0; s.top = 0
        s.given, s.clicks, s.keys, s.front = [], [], 0, True
    def rect(s): return (0, 0, 2560, 1369)
    def focus(s): pass
    def ready(s): return s.front
    def close(s): pass
    def grab(s): return np.zeros((1369, 2560, 3), np.uint8)
    def hover(s, x, y): pass
    def wheel(s, n): s.top = max(0, min(s.top - 25 * n, max(0, 69.1 * ((len(s.page()) + 8) // 9 - 4))))
    def spots(s):
        for i, f in enumerate(s.page()):
            x, y = BAG.cell(i % 9, i // 9, -s.top)
            if BAG.y + 20 < y < BAG.y + 330: yield f, x, y
    def key(s, vk, hold=0):
        assert s.front, "key while Roblox is not in front"
        s.keys += 1
        if s.typing and vk != A.VK_ENTER:
            s.query = s.query[:-1] if vk == A.VK_BACK else s.query + chr(vk).lower()
        elif vk == A.VK_ENTER: s.typing = False
        elif vk == A.VK_E:
            if s.wait > 0: s.talk = "wait"; s.wait -= 1
            elif s.taken: s.talk = "ask"
            else: s.talk = "offer"
        elif vk == A.VK_G: s.open = not s.open
    def page(s): return [f for f in s.fish if s.query and s.query in f.lower()]
    def click(s, x, y):
        assert s.front, "click while Roblox is not in front"
        s.clicks.append((x, y))
        if s.open:
            assert y > BAG.y - 5, f"clicked above the list {x, y}"
            s.typing = abs(y - BAG.at(*A.SEARCH)[1]) < 15 and x > 1290
            if not s.typing:
                for f, cx, cy in list(s.spots()):
                    if abs(x - cx) < 34 and abs(y - cy) < 34:
                        s.held = "Trout" if s.wrong else None if s.held == f else f; break
        elif s.talk == "offer": s.talk, s.taken = "need", True
        elif s.talk == "ask" and y < 700:
            if s.held and s.held.lower().endswith(s.quests[0].lower()):
                s.given.append(s.held); s.fish.remove(s.held); s.held = None
                s.quests.append(s.quests.pop(0)); s.taken = False; s.talk = "thanks"; s.wait = s.cool
            else: s.talk = "hold"
        else: s.talk = "bye"
    def lines(s):
        mid = lambda t, x, y, h=10: Line(t, int(x - 4 * len(t)), int(y - h / 2), 8 * len(t), h)
        out = []
        if s.open:
            out += [mid("Sort By", 888, 968), mid("View", 1661, 968), mid("Sell All", 1306, 928), mid(f"{len(s.page())} Items \u2022 {len(s.page())} Stacks", 1040, 977), Line(s.query, 1291, 972, 8 * len(s.query), 10)]
            for f, cx, cy in s.spots():
                out += [mid(f.replace("Naughty ", ""), cx, cy + (8 if "Naughty" in f else 0)), mid("4.6Kg", cx + 15, cy + 27)]
        elif s.talk:
            q = s.quests[0]
            out.append(mid({"offer": "Psst! I may have a job for you...", "need": f"I need you to find a {q} in Moosewood.",
                "ask": f"Did you get the {q}?", "wait": "I don't have any new jobs yet. Come back in 1 seconds!", "bye": "Alright, well, come back when you're done...",
                "hold": f"I don't see it. Hold out the {q} so I can see it.", "thanks": "Why don't you come back later for another job?"}[s.talk], 1290, 440, 24))
            if s.talk == "ask": out += [mid('1. ["Yeah, here it is!"]', 1396, 691, 28), mid('2. ["Not yet."]', 1356, 721, 28)]
            if s.talk == "offer": out += [mid('1. ["What\'s the job?"]', 1420, 691, 28), mid('2. ["I don\'t have time right now."]', 1470, 725, 28)]
        if s.held: out.append(mid(s.held, 1280, 750, 40))
        return out

def play(game, count=0, special=False, sec=20, poke=None):
    logs = []
    a = A.AutoAngler(count, special, logs.append, screen=game, pace=0.002)
    def look(x0=0., y0=0., x1=1., y1=1., words=None, big=False, size=0.):
        a._ready()
        return [l for l in game.lines() if x0 * 2560 <= l.center[0] <= x1 * 2560 and y0 * 1369 <= l.center[1] <= y1 * 1369]
    a._look = look
    a.start(); end = time.time() + sec
    while a.running and time.time() < end:
        if poke: poke(a, game)
        time.sleep(0.005)
    late = a.running
    a.stop(); a._th.join(3)
    return a, game, "TIMEOUT" if late else logs[-1]

a, g, why = play(Game(["Snook", "Big Snook", "Snook", "Red Snapper"], ["Snook", "Red Snapper"]), count=3)
check("three quests", g.given == ["Snook", "Red Snapper", "Snook"] and a.done == 3 and "all quests done" in why, (g.given, why))
a, g, why = play(Game(["Trout"], ["Snook"]))
check("fish missing: stops and names it", "you have no Snook. Catch one from Moosewood" in why and a.missing and not g.given and not g.open, why)
a, g, why = play(Game(["Shiny Snook", "Naughty Snook"], ["Snook"]))
check("special fish are kept", "is a special one" in why and "Snook" in why and not g.given and g.held is None, (why, g.given, g.held))
a, g, why = play(Game(["Shiny Snook"], ["Snook"]), count=1, special=True)
check("special fish when allowed", g.given == ["Shiny Snook"], (why, g.given))
class Turns(Game):
    turns = 0
    def wheel(s, n): s.turns += 1; super().wheel(n)
a, g, why = play(Turns(["Shiny Snook", "Snook"], ["Snook"]), count=1, special=True)
check("one row: no scrolling, the plain one goes first", g.given == ["Snook"] and g.turns == 0, (why, g.given, g.turns))
a, g, why = play(Turns(["Shiny Snook"] * 60 + ["Snook"], ["Snook"]), count=1, special=True)
check("long list: still scrolls to the plain one", g.given == ["Snook"] and g.turns > 0, (why, g.given, g.turns))
a, g, why = play(Turns(["Shiny Snook"] * 5 + ["Golden Cave Snook"] * 60, ["Snook"]), count=1, special=True)
check("special one further up, other fish after it", g.given == ["Shiny Snook"], (why, g.given))
for sp in (False, True):
    a, g, why = play(Game(["Candy Cane Carp"] * 6, ["Carp"]), count=1, special=sp)
    check(f"Candy Cane Carp is no Carp (special {sp})", not g.given and g.held is None and "Candy Cane Carp is another fish" in why and "you have no Carp" in why, (why, g.given, g.held))
    a, g, why = play(Game(["Candy Cane Carp"] * 6 + ["Carp"], ["Carp"]), count=1, special=sp)
    check(f"the real Carp between them (special {sp})", g.given == ["Carp"], (why, g.given))
a, g, why = play(Game(["Candy Cane Carp", "Shiny Albino Carp"], ["Carp"]), count=1, special=True)
check("a special Carp next to them", g.given == ["Shiny Albino Carp"], (why, g.given))
for t, w in (("Candy Cane", False), ("cand9 cane", False), ("Shiny", True), ("Shlny Albino", True), ("Jingle Bell", True), ("Candy", True), ("Golden Cave", False), ("Great White", False), ("", True)):
    check(f"only tags: {t}", A.tags_only(t) is w)
for t, w in (("Carp", "plain"), ("Candy Cane Carp", "other"), ("@andy Cane Carp", "other"), ("Shiny Carp", "special"), ("Trout", "")):
    check(f"in hand: {t}", A.AutoAngler._held([Line(t, 900, 700, 160, 24)], "Carp") == w, A.AutoAngler._held([Line(t, 900, 700, 160, 24)], "Carp"))
a, g, why = play(Game(["Snook"], ["Snook"], wrong=True))
check("wrong fish in hand: nothing given", not g.given and "nothing was handed in" in why, (why, g.given))
many = ["Naughty Trout", "Brown Trout", "Shiny Trout"] * 40
a, g, why = play(Game(many + ["Trout"] + ["Naughty Trout"] * 5, ["Trout"]), count=1)
check("scrolls to the only plain one", g.given == ["Trout"] and a.done == 1, (why, g.given))
a, g, why = play(Game(many, ["Trout"]))
check("scrolls, all special: nothing given", not g.given and "is a special one" in why and not g.open, (why, g.given))
g = Game(["Trout"] + many, ["Trout"]); g.top = 400
a, g, why = play(g, count=1)
check("list was left scrolled down", g.given == ["Trout"], (why, g.given))
g = Game(["Snook"], ["Snook"]); g.held = "Snook"
a, g, why = play(g, count=1)
check("fish already in hand", g.given == ["Snook"], (why, g.given))
class Sly(Game):                           # a tag that can't be seen in the bag, only over the character
    def lines(s): return super().lines() + ([Line("mattt (@somebody)", 1180, 690, 200, 14), Line("Naughty", 1230, 710, 90, 20)] if s.held else [])
a, g, why = play(Sly(["Snook"], ["Snook"]))
check("special after all: put back", not g.given and g.held is None and "put back" in why, (why, g.given, g.held))
class Mute(Game):
    def key(s, vk, hold=0): s.keys += 1
a, g, why = play(Mute(["Snook"], ["Snook"]))
check("no Angler near", "can't see the Angler" in why, why)
class Dim(Game):                           # small window: "Did you get the ...?" can't be read, its answers can
    zooms = 0
    def wheel(s, n):
        if not s.open: s.zooms += 1
        else: super().wheel(n)
    def lines(s): return [l for l in super().lines() if "Did you get" not in l.text]
a, g, why = play(Dim(["Snook", "Trout"], ["Snook"]), count=1)
check("question can't be read: bag opened, fish given, no zooming", g.given == ["Snook"] and g.zooms == 0, (why, g.given, g.zooms))
class Blind(Dim):                          # after claiming the quest nothing at all can be read
    def lines(s): return [l for l in super().lines() if s.talk != "ask" or l.center[1] > 740]
a, g, why = play(Blind(["Snook"], ["Snook"]), count=1)
check("nothing readable: bag opened, then a clear stop", g.held == "Snook" and not g.given and "can't read it" in why and g.zooms <= 2, (why, g.held, g.zooms))
class Again(Game):                         # an older quest, not claimed in this run
    def __init__(s, *a): super().__init__(*a); s.taken = True
a, g, why = play(Again(["Snook"], ["Snook"]), count=1)
check("older quest", g.given == ["Snook"], why)
class Typo(Game):                          # the first sentence is misread
    def lines(s): return [Line(l.text.replace("find a Snook", "find a Snaak"), l.x, l.y, l.w, l.h) for l in super().lines()]
a, g, why = play(Typo(["Snook"], ["Snook"]), count=1)
check("name misread at first: asked again", g.given == ["Snook"], why)
class Fog(Game):                           # the bag opens but can't be read
    gs = 0
    def key(s, vk, hold=0): s.gs += vk == A.VK_G; super().key(vk, hold)
    def grab(s): return np.full((1369, 2560, 3), 30 if s.open else 150, np.uint8)
    def lines(s): return [] if s.open else super().lines()
a, g, why = play(Fog(["Snook"], ["Snook"]))
check("bag open but unreadable: closed once, clear stop", "can't read your bag" in why and g.gs == 2 and not g.open, (why, g.gs))
state = {}
def away(a, g):
    if g.keys >= 3 and "n" not in state:
        g.front = False; time.sleep(0.05); state["n"] = g.keys, len(g.clicks); time.sleep(0.15)
        state["still"] = state["n"] == (g.keys, len(g.clicks)); state["msg"] = a.message; g.front = True
a, g, why = play(Game(["Snook"], ["Snook"]), count=1, poke=away)
check("pauses while Roblox isn't in front", state.get("still") and "Paused" in state["msg"] and a.done == 1, (state, why))
a, g, why = play(Game(["Snook"] * 9, ["Snook"], cool=10 ** 6), poke=lambda a, g: a.done and a.stop())
check("stop during the wait", "stopped" in why and a.done == 1, why)
print("ALL PASSED" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
