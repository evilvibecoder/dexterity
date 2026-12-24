Dexterity v1.1  -  Fisch auto fish, by elderclock
=================================================

Auto-fish macro for the Roblox game Fisch. It only looks at the screen and
presses normal mouse/keyboard input - it never touches the game itself.

Quick start
  1. Run Dexterity.exe (Windows may warn about an unknown app: More info > Run anyway).
  2. Open Fisch and stand at the water.
  3. Pick your rod profile, then press F6 to start. F6 or F7 stops.

Rod profiles
  - Auto / any rod: works with any normal rod, any bar color, any world tint.
  - Pinion's Aria (beta): follows the fish and keeps falling notes inside the bar.
  - 33 rod presets (Seraphic, Heaven's, No-Life, Poseidon, Zeus, Kraken, Tempest, Trident,
    Aurora, Voyager, Ancient Idol, Dreambreaker, Apollo's Sunshot, Poseidon's Lance, Lemonade
    Serenade, the Oaths and more): run on the Auto engine and set the rod name for auto-equip, a bite wait that
    fits the rod's lure speed, and the rod's bar size (30% + Control), which is used to throw
    out look-alikes in the scenery. Type in the Rod list to search.
    Not supported yet: Tranquility Rod (4-lane rhythm game), Bellona's Waraxe (two minigames
    at once), Requiem (extra clicks delete the fish).
  - Lemonade Serenade has its own reel (wooden track, lemon bar): pick its preset, Auto can't
    read it. It follows the bar while holding squeezes it, and keeps holding for lemons when
    the fish stays covered anyway.
  - Fishing with the Halibut Harpoon? Pick its own profile: only that one goes for the (!) marks.
  - "(special)" profiles: only for rods with a different minigame. Except for Halibut Harpoon
    they don't use perfect cast, the hotbar item, the rod re-check or the graphics / zoom
    options, and fish that get away are counted as catches.
  - Beams and flashes (Seraphic's Divine Judgement, Voyager, Idol's Judgement) no longer
    end the reel early: it keeps tracking the bar through them.

Auto-equip
  Picking a rod in the Rod list turns this on for that rod. Switch it off on Home if you
  want to hold the rod yourself. "Auto / any rod" doesn't turn it on.
  On start it opens the Equipment Bag (key 2), searches the name in the EQUIP box
  on Home, clicks Equip, closes the bag and holds slot 1. Close your bag before you start.
  It does this once per start, and again if the rod re-check below finds no bites.

Perfect cast
  Holds the cast and lets go at the top of the power meter (any camera zoom).
  If no meter shows up it just casts normally. "Release point" in Tuning fine-tunes it.

Ease of use (Tuning > Ease of use)
  - Pause when you leave Roblox (off by default): lets go of the mouse while you use another window and
    carries on when you click back into Roblox.
  - Re-check the rod after N dry casts: if nothing bites several times in a row, it makes
    sure the rod is still held (re-equips it if Auto-equip is on).
  - Stop after N minutes.
  - Use a hotbar item every few minutes (totem, sundial...): holds that slot, clicks once,
    then takes the rod back.
  - Lower Roblox graphics on start (Shift+F10) and zoom the camera in on start.
  - Webhook alert if the Roblox window closes while fishing.
  - Settings file: export / import your settings (the webhook URL is never included).

Auto Appraise (Appraise Anywhere gamepass)
  Home > Auto Appraise. Open your inventory with the fish selected, then point out the
  Appraise button (and the Yes button if a pop-up asks) by pressing Set and hovering over it
  for 3 seconds. Optional watch spot: it stops when that spot changes (e.g. where a mutation
  tag would show). Set how many appraisals; F7 stops it. Each appraisal costs C$.

Fake-bite protection
  A bite only counts when the same track, at the same place and with the same bar size, is
  seen 4 frames in a row. With a rod preset the bar must also match that rod's size.

Setup check
  Setup > Run setup check tells you if Roblox is found, its size, display scaling, and
  whether screen capture works (a black capture usually means HDR is on).

Low-end PC mode
  Lighter screen scanning, no animations, no debug screenshots. Use it if the game or
  the macro stutters.

Discord webhook
  Tuning > Discord webhook: paste a webhook URL to get your stats every N catches and a
  summary when you stop (optionally with a screenshot). Keep the URL private.

Themes
  Fisch Cyan, Night Shift (security cam), Furry, Retro Handheld (pixel RPG) and a few
  editor themes. Tuning > Theme image lets you put your own picture on a theme.

Sharing
  Share Dexterity_v1.1.zip (the exe + this readme). Don't share the files that appear next to
  the exe after you use it: fischmacro_ui.json holds your webhook URL, fisch_debug has
  screenshots of your game, theme_images has your pictures.

Credits: elderclock. Reel controller and special-rod engine from
Auto-Fishing-Beta by Hafizhvito (MIT License, see LICENSE-autofisch.txt).

License: Copyright (c) 2026 elderclock. All rights reserved. You may run Dexterity for
personal use, but not copy, re-share, modify or re-brand it. See LICENSE.txt.
