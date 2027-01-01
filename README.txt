Dexterity v1.3.2  -  Fisch auto fish, by elderclock
===================================================

Auto-fish macro for the Roblox game Fisch. It only looks at the screen and
presses normal mouse/keyboard input - it never touches the game itself.

Discord (help, bug reports, updates): https://discord.gg/YUw2Y9B7XR

Quick start
  1. Run Dexterity.exe (Windows may warn about an unknown app: More info > Run anyway).
  2. Open Fisch and stand at the water.
  3. Pick your rod profile, then press F6 to start. F6 or F7 stops.
     Other keys: the Keybinds page.

Rod profiles
  - Auto / any rod: works with any normal rod, any bar color, any world tint.
  - Pinion's Aria (beta): follows the fish and keeps falling notes inside the bar.
  - 43 rod presets (Seraphic, Heaven's, No-Life, Poseidon, Zeus, Kraken, Tempest, Trident,
    Aurora, Voyager, Fallen Divinity, Evil Pitchfork, Ancient Idol, Dreambreaker, Apollo's Sunshot, Poseidon's Lance, Lemonade
    Serenade, the Oaths, Nevermoor, Tryhard, MiguRod and more): run on the Auto engine and set the rod name for auto-equip, a bite wait that
    fits the rod's lure speed, and the rod's bar size (30% + Control), which is used to throw
    out look-alikes in the scenery. Type in the Rod list to search.
    Not supported yet: Tranquility Rod (4-lane rhythm game).
  - Custom rod (set up your own): for rods and skins with their own bar. Press Start, reel in one
    fish by hand, and it finds the bar and the fish by itself. Say yes if it's right. If not, click
    your bar and the fish in the picture. See-through bars and bars with a color gradient are hard
    for it.
  - D.R.E.D.: two fish at once, it keeps both on the bar.
  - Bellona's Waraxe reels both fish at once: left mouse button for the left one, right mouse
    button for the right one. Leave the mouse alone while it does.
  - Stellarwave Melody clicks the zodiac signs in order while it keeps the fish covered.
  - Fallen Divinity (angel and devil), Black Fairy and Apollo's Sunshot have reels of their own:
    pick their preset.
  - Requiem: pick its preset. Every click adds progress there, but quick ones snap the line, so
    it clicks slowly and evenly. Smooth reeling makes no difference for it. If your line snaps
    anyway, tell me on Discord.
  - Oppressor parries the balls by itself: it covers the landing spot and right-clicks (the game's
    default key for it). Its rod can't be got in the game any more.
  - Nevermoor, Tryhard Rod and MiguRod read their own reels: pick their preset. Tryhard's bar is
    tiny, a Control enchant helps a lot. MiguRod's slashes aren't dodged and its counter key isn't pressed.
    These eleven rods were made from videos and pictures, not tried with the real rods.
  - Ruinous Oath and Luminescent Oath: follows the bar while it shrinks (and turns red) on a
    perfect catch.
  - Lemonade Serenade has its own reel (wooden track, lemon bar): pick its preset, Auto can't
    read it. It follows the bar while holding squeezes it, and keeps holding for lemons when
    the fish stays covered anyway.
  - Fishing with the Halibut Harpoon? Pick its own profile: only that one goes for the (!) marks.
  - "(special)" profiles: only for rods with a different minigame. Except for Halibut Harpoon
    they don't use perfect cast, the hotbar item, the rod re-check or the graphics / zoom
    options.
  - Beams and flashes (Seraphic's Divine Judgement, Voyager, Idol's Judgement) no longer
    end the reel early: it keeps tracking the bar through them.

Auto-equip
  Picking a rod in the Rod list turns this on for that rod. Switch it off on Home if you
  want to hold the rod yourself. "Auto / any rod" doesn't turn it on
  and can't know your rod: type its name in the marked box on Home.
  On start it opens the Equipment Bag (key 2), searches the name in the box
  on Home, clicks Equip, closes the bag and holds slot 1. Close your bag before you start.
  Another rod in your hand than the picked one? Its reel is read all the same.
  Switching it on or off while you fish counts from the next Start on.
  It does this once per start, and again if the rod re-check below finds no bites.

Perfect cast
  Holds the cast and lets go at the top of the power meter (any camera zoom).
  If no meter shows up it just casts normally. "Release point" in Tuning fine-tunes it.
  Turned off, it casts again right after a catch instead of waiting (Speed "Slow" keeps its wait).

Quick cast (switch on Home)
  Just taps to cast instead of holding, and casts again right after a catch. The line lands
  close by, so stand right at the water. Turns Perfect cast off, and the other way round.

Reeling
  Quick little taps keep the bar on the fish. Smooth reeling (switch on Home) brings back the
  older way: long smooth holds with fewer clicks. Rods with their own reel on the beat (Lullaby)
  don't use either.

Ease of use (Tuning > Ease of use)
  - Pause when you leave Roblox (off by default): lets go of the mouse while you use another window and
    carries on when you click back into Roblox.
  - Re-check the rod after N dry casts: if nothing bites several times in a row, it makes
    sure the rod is still held (re-equips it if Auto-equip is on).
  - Stop after N minutes.
  - Lower Roblox graphics on start (Shift+F10) and zoom the camera in on start.
  - Webhook alert if the Roblox window closes while fishing.
  - Settings file: export / import your settings (the webhook URL is never included).

Totems (the Totems tab, off by default)
  Auto-Aurora uses an Aurora Totem when the moon icon shows at the bottom right, Auto-Totem skips
  the day with a Sundial Totem. Put them in hotbar slots 3 to 9 and pick those slots: it uses what is in
  the slot you picked, unless it clearly reads another totem there. It waits a moment after a catch, never
  uses more than you allow, and stops if a totem does nothing.
  Aurora Totems are expensive (about 500,000 C$), so try it with one first.
  The timer there uses any other hotbar item every few minutes, then takes the rod back.

Recharge (the Totems tab)
  Refills the power of a Keeperbound rod. Stand at the Keepers Altar at night with the rod in slot 1
  and Enchant Relics in a slot from 3 to 9, pick that slot and press Start. A used relic can't be
  got back, so it only uses one when the altar's window says it refills power, only plain Enchant
  Relics (about 5% each), never more than you allow, and it stops if the power doesn't go up.
  Needs Windows' own text reader (English). Works in small windows too, down to 1280 x 720.

Auto Angler (the Angler tab)
  Does the Angler's fish quests one after another with fish that are already in your bag.
  Stand right next to an Angler so that "E Talk" shows, then press Start. F7 stops it.
  Only plain fish are handed in unless you allow special ones (shiny, big, mutated). It stops
  and names the fish when you don't have it. A Candy Cane Carp is no Carp. Needs Windows' own text reader (English).

Auto Appraise (Appraise Anywhere gamepass)
  The Auto Appraise tab. Open your inventory with the fish selected, then point out the
  Appraise button by pressing Set and hovering over it for 3 seconds. Click the mutations you want: it reads your fish in the hotbar and
  stops as soon as the fish has one of them. Put the fish in a hotbar slot, hold it and open the bag. It also stops
  when it can't read the label, so it doesn't roll a good mutation away. Needs Windows' own text
  reader (English). If a roll puts the fish away, it takes it out again with its hotbar number.
  Without mutations picked it does all of them and doesn't stop for a good one.
  Set how many appraisals at most. F8 starts and stops it, F7 stops everything; F6 is only for fishing. Each appraisal costs C$.

Counting catches
  A fish counts when the game says "You just caught a ...". Without Windows' own text reader
  (English) it goes by the progress bar under the reel.

Auto scale (Setup tab)
  Runs by itself while you fish if two bites in a row show no reel it can read. You can also do it
  by hand if the macro doesn't react to your reel at all. Press the button, hook a fish by hand with a
  normal rod and move the bar a little. It finds the reel on your screen and fits the macro to it;
  it never clicks. "Back to normal" undoes it. Do it again if you change your screen's shape.

Fake-bite protection
  A bite only counts when the same track, at the same place and with the same bar size, is
  seen 4 frames in a row. With a rod preset the bar must also match that rod's size.

Setup check
  Setup > Run setup check tells you if Roblox is found, its size, display scaling, and
  whether screen capture works (a black capture usually means HDR is on).

Updates
  Dexterity looks on GitHub for a new version and shows it at the bottom left. Press Update, then
  Restart: your settings stay. Setup > "Update by itself" does it for you while you are not fishing.

Status strip
  One line over the game says what it does and how it goes. Switch it off in Tuning.

Low-end PC mode
  Lighter screen scanning, no animations, no debug screenshots. Use it if the game or
  the macro stutters.

Discord webhook
  Tuning > Discord webhook: paste a webhook URL to get your stats every N catches and a
  summary when you stop (optionally with a screenshot). Keep the URL private.

Themes
  Still Water (new), Lantern Lake (new, with Gloam), Vaporwave (new, animated), Fisch Cyan, Night Shift (security cam), Furry, Retro Handheld (pixel RPG) and a few
  editor themes. Tuning > Theme image lets you put your own picture on a theme.

Sharing
  Share Dexterity_v1.3.2.zip (the exe + this readme). Don't share the files that appear next to
  the exe after you use it: fischmacro_ui.json holds your webhook URL, fisch_debug has
  screenshots of your game, theme_images has your pictures,
  dexterity_update is a download of the updater.

Credits: elderclock. Reel controller and special-rod engine from
Auto-Fishing-Beta by Hafizhvito (MIT License, see LICENSE-autofisch.txt).

License: Copyright (c) 2026 elderclock. All rights reserved. You may run Dexterity for
personal use, but not copy, re-share, modify or re-brand it. See LICENSE.txt.
