"""Rod presets for popular high-level rods.

Every preset here runs on the Auto engine (it reads any bar colour and width), so a preset only
sets what differs per rod: the name auto-equip searches for in the Equipment Bag, how long to
wait for a bite (from the rod's lure speed), and a note shown in the log.

Stats are from public tier lists / the Fisch wiki (Dec 2026) and can change with game updates.
Rods whose minigame works differently (notes, harpoons, metronome...) keep their own engines
in fisch_macro.ROD_PROFILES.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

# label -> (mode key, equip search text, lure % or None, note)
RodPreset = Tuple[str, str, Optional[int], str]

ROD_PRESETS: Dict[str, RodPreset] = {
    "Seraphic Rod": ("rod:seraphic", "seraphic", 95,
                     "Divine Judgement beam: keeps reeling through the flash"),
    "Ethereal Prism Rod": ("rod:ethereal_prism", "ethereal prism", 95, "wide bar"),
    "Rod of the Forgotten Fang": ("rod:forgotten_fang", "forgotten fang", 80, ""),
    "Heaven's Rod": ("rod:heavens", "heaven", 30, "slow lure: waits longer for bites"),
    "Rod of the Eternal King": ("rod:eternal_king", "eternal king", 50, ""),
    "No-Life Rod": ("rod:no_life", "no-life", 90, ""),
    "Poseidon Rod": ("rod:poseidon", "poseidon", 50, ""),
    "Zeus Rod": ("rod:zeus", "zeus", 70, "narrow bar"),
    "Kraken Rod": ("rod:kraken", "kraken", 60, ""),
    "Rod of the Depths": ("rod:depths", "depths", 65, ""),
    "Exalted Rod": ("rod:exalted", "exalted", 55, ""),
    "Tempest Rod": ("rod:tempest", "tempest", 90, ""),
    "Celestial Rod": ("rod:celestial", "celestial", 50, ""),
    "Trident Rod": ("rod:trident", "trident", 25, "stuns the fish; slow lure"),
    "Auric Rod": ("rod:auric", "auric", 45, "narrow bar"),
    "Aurora Rod": ("rod:aurora", "aurora", 10, "very slow lure: waits longer for bites"),
    "Voyager Rod": ("rod:voyager", "voyager", None, "orbital cannon flash: keeps reeling through it"),
    "Ancient Idol Rod": ("rod:ancient_idol", "ancient idol", None,
                         "Idol's Judgement bar: keeps reeling underneath it"),
    "Black Fairy Rod": ("rod:black_fairy", "black fairy", None, ""),
    "Omniscient Spinecaster": ("rod:spinecaster", "spinecaster", None, ""),
    "Fabulous Rod": ("rod:fabulous", "fabulous", None, ""),
    "Precision Rod": ("rod:precision", "precision", 20, ""),
}

PRESET_BY_MODE = {v[0]: (k,) + v[1:] for k, v in ROD_PRESETS.items()}


def is_preset(mode: str) -> bool:
    return isinstance(mode, str) and mode.startswith("rod:")


def wait_for_lure(lure: Optional[int]) -> Optional[int]:
    """Bite-wait timeout (s) for a lure speed: fast lure = short wait, slow lure = long wait."""
    if lure is None:
        return None
    return int(max(8, min(45, round(40.0 / (1.0 + lure / 100.0) + 6))))
