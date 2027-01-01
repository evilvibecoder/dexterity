"""Rod presets for popular high-level rods.

Every preset here runs on the Auto engine: it reads the minigame from the screen whatever its
colours (rod skins, enchants, weather and event tints all change them), so a preset sets what
really differs per rod:
  * the name auto-equip searches for in the Equipment Bag,
  * how long to wait for a bite (from the rod's lure speed),
  * the expected bar width (Fisch: bar = 30% of the track + the rod's Control; e.g. Control
    0.10 -> 40%, 0.25 -> 55%). Used as a sanity check while a beam or flash hides the minigame.
    None = the rod changes its bar size during the reel, so no check.
  * a note about what the rod does to the minigame.

Stats/passives: Fisch wiki (fischipedia.org) and public rod lists, Dec 2026. Game updates can
change them. Rods whose minigame is a different game altogether (Pinion's notes, Halibut's
harpoons, Lullaby's metronome, Astraeus, Olympian, Masterline, Glorp) keep their own profiles
in fisch_macro.ROD_PROFILES. Rods here with a reel of their own: Lemonade Serenade (lemon.py),
Fallen Divinity, Black Fairy, Apollo's Sunshot (skins.py), Requiem (skins.py, requiem.py), Bellona's Waraxe (waraxe.py), Stellarwave Melody
(stellar.py), Oppressor (oppressor.py), D.R.E.D. (dred.py), Tryhard Rod (tryhard.py), MiguRod (migu.py). Not supported: Tranquility Rod (4-lane rhythm game).
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

# label -> (mode key, equip search text, lure % or None, control or None, note)
RodPreset = Tuple[str, str, Optional[int], Optional[float], str]

ROD_PRESETS: Dict[str, RodPreset] = {
    # ---- level / endgame rods (normal minigame, big stats)
    "Seraphic Rod": ("rod:seraphic", "seraphic", 100, 0.25,
                     "Divine Judgement beam fills progress: keeps reeling through the flash"),
    "Ethereal Prism Rod": ("rod:ethereal_prism", "ethereal prism", 95, 0.25, "wide bar"),
    "Fallen Divinity": ("rod:fallen_divinity", "fallen divinity", 111, None,
                        "reads the angel and the devil reel (and the plain one)"),
    "Rod of the Forgotten Fang": ("rod:forgotten_fang", "rod of the forgotten fang", 80, 0.22, ""),
    "Heaven's Rod": ("rod:heavens", "heaven", 65, 0.20, ""),
    "Rod of the Eternal King": ("rod:eternal_king", "rod of the eternal king", 50, 0.175, ""),
    "No-Life Rod": ("rod:no_life", "no-life", 100, 0.28, "stuns the fish now and then"),
    "Poseidon Rod": ("rod:poseidon", "poseidon rod", 75, 0.20, ""),
    "Zeus Rod": ("rod:zeus", "zeus", 85, 0.13, ""),
    "Kraken Rod": ("rod:kraken", "kraken", 60, 0.20, ""),
    "Rod of the Depths": ("rod:depths", "rod of the depths", 75, 0.15, ""),
    "Evil Pitchfork": ("rod:evil_pitchfork", "evil pitchfork", 150, None,
                       "dark red track; slashes stun the fish. Narrow bar without Control enchants"),
    "Exalted Rod": ("rod:exalted", "exalted", 55, 0.15, ""),
    "Tempest Rod": ("rod:tempest", "tempest", 90, 0.15, ""),
    "Celestial Rod": ("rod:celestial", "celestial", 50, 0.21, ""),
    "Trident Rod": ("rod:trident", "trident", 35, 0.05, "stuns the fish now and then"),
    "Auric Rod": ("rod:auric", "auric", 45, 0.05, "narrow bar"),
    "Aurora Rod": ("rod:aurora", "aurora", 45, 0.06, "narrow bar"),
    "Precision Rod": ("rod:precision", "precision", 65, 0.05, "bar is quicker while the fish is off it"),
    "Voyager Rod": ("rod:voyager", "voyager", 70, 0.08,
                    "orbital cannon flash: keeps reeling through it"),
    "Black Fairy Rod": ("rod:black_fairy", "black fairy", 188, None, "reads its guitar reel; Soul Judgment stuns the fish"),
    "Omniscient Spinecaster": ("rod:spinecaster", "spinecaster", 120, 0.05, "the crow pulls the fish into the bar"),
    "Fabulous Rod": ("rod:fabulous", "fabulous", 100, None, "bar grows after every third slash: follows any width"),
    # ---- rods that add something to the normal minigame (handled by the Auto engine)
    "Lemonade Serenade": ("rod:lemonade_serenade", "lemonade", 100, None,
                          "own lemon reel: follows the squeezed bar, holds for lemons when the fish stays covered"),
    "Bellona's Waraxe": ("rod:bellonas_waraxe", "bellona's waraxe", 65, 0.20,
                         "two fish at once: left button for the left one, right button for the right one"),
    "Stellarwave Melody": ("rod:stellarwave_melody", "stellarwave melody", 88, None,
                           "clicks the zodiac signs in order while it keeps the fish covered"),
    "D.R.E.D.": ("rod:dred", "d.r.e.d", 145, None, "two fish at once: keeps both on the bar"),
    "Nevermoor": ("rod:nevermoor", "nevermoor", 120, 0.12,
                  "reads its own ice reel; icicles fall by themselves (no key), keeps reeling through them"),
    "Oppressor": ("rod:oppressor", "oppressor", 300, 0.10,
                  "covers the landing spot and parries with a right click"),
    "Ancient Idol Rod": ("rod:ancient_idol", "ancient idol", 80, None,
                         "Idol's Judgement / Petrification bar above the track: ignored, keeps reeling"),
    "Dreambreaker": ("rod:dreambreaker", "dreambreaker", 120, 0.23,
                     "screen dims and controls flip after 40%: detects the flip and follows it"),
    "Apollo's Sunshot": ("rod:apollo", "apollo", 80, 0.10, "reads its own reel; the charge meter goes off by itself"),
    "Cupid's Bow": ("rod:cupid", "cupid", 120, None, "charge meter above the bar: ignored"),
    "Poseidon's Lance": ("rod:poseidon_lance", "poseidon's lance", 85, 0.00,
                         "impales/stuns the fish, waves add progress"),
    "Titanium Rod": ("rod:titanium", "titanium", 100, 0.30, "stuns the fish on the bar"),
    "Tidemourner": ("rod:tidemourner", "tidemourner", 50, 0.40, "hammer stuns the fish"),
    "Igneous Rupturer": ("rod:igneous", "igneous", 60, 0.30, "rocks during the reel: ignored"),
    "Merlin's Staff": ("rod:merlin", "merlin", 80, None, "control drops while on the fish"),
    "Luminescent Oath": ("rod:luminescent_oath", "luminescent oath", 85, None,
                         "bar shrinks on perfect catches: follows any width"),
    "Requiem": ("rod:requiem", "requiem", 120, 0.10,
                "own green reel: slow even clicks (each one adds progress), never quick ones - those snap the line"),
    "Tryhard Rod": ("rod:tryhard", "tryhard rod", 80, None,
                    "reads its own dark red reel. Tiny bar: get Control from an enchant (Magnitude Might, Herculean)"),
    "MiguRod": ("rod:migurod", "migurod", 427, None,
                "reads its own bread reel and the bar the slashes cut; doesn't dodge them or press the counter key"),
    "Ruinous Oath": ("rod:ruinous_oath", "ruinous oath", 95, None,
                     "bar shrinks and turns red on perfect catches: follows it"),
}

# The bar of these gets smaller or bigger during the reel.
RESIZES = ("rod:ruinous_oath", "rod:luminescent_oath", "rod:merlin", "rod:fabulous", "rod:migurod")

# Search texts from v1.3 and older that also matched other rods: settings that still hold one get
# the preset's full name instead.
OLD_SEARCH = {"rod:forgotten_fang": "forgotten fang", "rod:eternal_king": "eternal king",
              "rod:depths": "depths"}

PRESET_BY_MODE = {v[0]: (k,) + v[1:] for k, v in ROD_PRESETS.items()}


def is_preset(mode: str) -> bool:
    return isinstance(mode, str) and mode.startswith("rod:")


def wait_for_lure(lure: Optional[int]) -> Optional[int]:
    """Bite-wait timeout (s) for a lure speed: fast lure = short wait, slow lure = long wait."""
    if lure is None:
        return None
    return int(max(8, min(45, round(40.0 / (1.0 + lure / 100.0) + 6))))


def bar_width_for(control: Optional[float]) -> float:
    """Expected bar width as a fraction of the track (0 = unknown)."""
    if control is None:
        return 0.0
    return max(0.05, min(0.95, 0.30 + float(control)))
