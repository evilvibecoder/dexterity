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
in fisch_macro.ROD_PROFILES. Not supported: Tranquility Rod (4-lane rhythm game), Bellona's
Waraxe (two minigames at once), Requiem (extra clicks delete the fish).
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

# label -> (mode key, equip search text, lure % or None, control or None, note)
RodPreset = Tuple[str, str, Optional[int], Optional[float], str]

ROD_PRESETS: Dict[str, RodPreset] = {
    # ---- level / endgame rods (normal minigame, big stats)
    "Seraphic Rod": ("rod:seraphic", "seraphic", 95, 0.25,
                     "Divine Judgement beam fills progress: keeps reeling through the flash"),
    "Ethereal Prism Rod": ("rod:ethereal_prism", "ethereal prism", 95, 0.25, "wide bar"),
    "Rod of the Forgotten Fang": ("rod:forgotten_fang", "forgotten fang", 80, 0.22, ""),
    "Heaven's Rod": ("rod:heavens", "heaven", 30, 0.20, "slow lure: waits longer for bites"),
    "Rod of the Eternal King": ("rod:eternal_king", "eternal king", 50, 0.175, ""),
    "No-Life Rod": ("rod:no_life", "no-life", 90, 0.23, "stuns the fish now and then"),
    "Poseidon Rod": ("rod:poseidon", "poseidon rod", 50, 0.20, ""),
    "Zeus Rod": ("rod:zeus", "zeus", 70, 0.05, "narrow bar"),
    "Kraken Rod": ("rod:kraken", "kraken", 60, 0.20, ""),
    "Rod of the Depths": ("rod:depths", "depths", 65, 0.15, ""),
    "Exalted Rod": ("rod:exalted", "exalted", 55, 0.15, ""),
    "Tempest Rod": ("rod:tempest", "tempest", 90, 0.15, ""),
    "Celestial Rod": ("rod:celestial", "celestial", 50, 0.21, ""),
    "Trident Rod": ("rod:trident", "trident", 25, 0.05, "stuns the fish; slow lure"),
    "Auric Rod": ("rod:auric", "auric", 45, 0.05, "narrow bar"),
    "Aurora Rod": ("rod:aurora", "aurora", 10, 0.06, "very slow lure: waits longer for bites"),
    "Precision Rod": ("rod:precision", "precision", 20, None, ""),
    "Voyager Rod": ("rod:voyager", "voyager", None, None,
                    "orbital cannon flash: keeps reeling through it"),
    "Black Fairy Rod": ("rod:black_fairy", "black fairy", None, None, "Soul Judgment stuns the fish"),
    "Omniscient Spinecaster": ("rod:spinecaster", "spinecaster", None, None, ""),
    "Fabulous Rod": ("rod:fabulous", "fabulous", None, None, ""),
    # ---- rods that add something to the normal minigame (handled by the Auto engine)
    "Lemonade Serenade": ("rod:lemonade_serenade", "lemonade", 100, None,
                          "own lemon reel: follows the squeezed bar, holds for lemons when the fish stays covered"),
    "Ancient Idol Rod": ("rod:ancient_idol", "ancient idol", None, None,
                         "Idol's Judgement / Petrification bar above the track: ignored, keeps reeling"),
    "Dreambreaker": ("rod:dreambreaker", "dreambreaker", None, None,
                     "screen dims and controls flip after 20%: detects the flip and follows it"),
    "Apollo's Sunshot": ("rod:apollo", "apollo", None, None, "charge meter above the bar: ignored"),
    "Cupid's Bow": ("rod:cupid", "cupid", None, None, "charge meter above the bar: ignored"),
    "Poseidon's Lance": ("rod:poseidon_lance", "poseidon's lance", None, None,
                         "impales/stuns the fish, waves add progress"),
    "Titanium Rod": ("rod:titanium", "titanium", None, None, "stuns the fish on the bar"),
    "Tidemourner": ("rod:tidemourner", "tidemourner", None, None, "hammer stuns the fish"),
    "Igneous Rupturer": ("rod:igneous", "igneous", None, None, "rocks during the reel: ignored"),
    "Merlin's Staff": ("rod:merlin", "merlin", None, None, "control drops while on the fish"),
    "Luminescent Oath": ("rod:luminescent_oath", "luminescent oath", None, None,
                         "bar shrinks on perfect catches: follows any width"),
    "Ruinous Oath": ("rod:ruinous_oath", "ruinous oath", None, None,
                     "bar shrinks on perfect catches: follows any width"),
}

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
