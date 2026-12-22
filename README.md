# Gameshelf

Gameshelf puts every game on your PC in one library and fills in covers and info for each one. You can play any of them with one click.

| Your library | A game's page | Play stats |
|---|---|---|
| [![Library](screenshots/library.jpg)](screenshots/library.jpg) | [![Game page](screenshots/game-page.jpg)](screenshots/game-page.jpg) | [![Play stats](screenshots/play-stats.jpg)](screenshots/play-stats.jpg) |

## Steam Deck

There's a Steam Deck build with controller-first navigation, a Game Mode tile, EmuDeck/SD card support and a battery saver. In Desktop Mode, open Konsole and run:

```
cd /tmp && curl -LO https://github.com/mechplaysgames/Gameshelf/releases/latest/download/gameshelf-steamdeck.zip && python3 -m zipfile -e gameshelf-steamdeck.zip gs && bash gs/gameshelf/install.sh
```

The installer adds Gameshelf to Steam (Library → Non-Steam) so it opens fullscreen in Game Mode, finds your EmuDeck ROM folders (including on the SD card) and emulator AppImages, and offers to install Chromium if no Chromium-based browser is installed. In Game Mode: D-pad/stick to move, A to select, B to go back, X for a random game, Y to search (STEAM + X opens the keyboard), L1/R1 to switch shelves, Start for controller mode, Select for settings, right stick to scroll.

## Install
Paste this into a terminal:
```bash
curl -L https://github.com/mechplaysgames/Gameshelf/archive/refs/heads/main.tar.gz | tar xz && bash Gameshelf-main/install.sh
```
That's it. Gameshelf opens in its own app window and appears in your app menu, with no accounts or setup. **It keeps itself up to date automatically**, and if an update ever misbehaves you can go back to the version you had (⚙ Settings → Updates). You can turn automatic updates off there too.

The window uses a Chromium-family browser (Chromium, Chrome, Brave, Edge or Vivaldi) in app mode if you have one. Otherwise it uses Firefox with a separate Gameshelf profile, set up as an app window with no tabs or address bar, so it never opens in your own browser.

## What it finds automatically
| Source | How games launch |
|---|---|
| **Steam** (all your library folders) | through Steam |
| **Heroic**: Epic, GOG, Amazon and games you've added to Heroic | through Heroic |
| **Lutris** | through Lutris |
| **Your own game folders** in `~/Games` (each sub-folder is a game) | Windows `.exe` games run through Proton (umu), and Linux programs, AppImages and scripts run directly |
| **ROM folders** in `~/Games` (`PS2 Games`, `N64 Games`, …) | in the matching emulator: PCSX2, DuckStation, Dolphin, mGBA, xemu, RetroArch, … |

Click **＋ Add game** to add anything else: an `.exe`, an AppImage, a ROM, or any command.

## Highlights
- **Game Mode:** ⚙ Settings → Game Mode adds your non-Steam games, with their artwork, to Steam, so they show up in Bazzite's Game Mode and Big Picture. 🎮 couch mode is a living-room view built for the TV and a controller (see **Couch mode** below).
- **One card per game:** if you have a recomp or PC port *and* the original ROM, you see the recomp. The original is listed under **Versions**, and so are copies you own on more than one store or as a different edition (GTA III on Steam and on PS2, Skyrim and Skyrim Special Edition). Play time is added up across all versions. If two versions weren't matched, open the game and use **+ Link another version of this game** under Versions; if two different games were put together, press **Not the same game**.
- **New games show up within seconds:** copy a ROM or a game's folder into one of your game folders and it's in your library about 10 seconds after the copy finishes, no rescan needed. Saves, settings and logs that games and emulators write while you play don't set it off.
- **The best Proton for each Windows game:** Gameshelf applies umu's per-game fixes. If a game crashes at startup, it tries the next Proton version, then remembers the one that works.
- **Performance options for each game:** MangoHud, GameMode, Gamescope with FSR upscaling, HDR and an FPS limit, all in ✎ Edit → Launch. Options for tools that aren't installed are greyed out. **⚙ Settings → Saves → Default performance options** sets defaults for every PC game, including an FPS limit for every PC game (a few below your monitor's refresh rate, e.g. 141 on a 144 Hz screen, keeps frame times smooth); a game's own setting wins, 0 means no limit, and emulators are never limited. On NVIDIA, every game Gameshelf starts gets its own shader cache folder (up to 10 GB, never trimmed by the driver), so compiled shaders survive and stutter on later runs drops. HDR is most reliable with Gamescope on; without it, Windows games use Proton's Wayland mode (on NVIDIA this also needs the Vulkan HDR layer), which can stop Sunshine and the Steam overlay from getting controller input.
- **Recomp updates:** for games that come from GitHub projects, Gameshelf shows **UPDATE** when a new release is out and installs it in one click. It backs up the old version first (on Btrfs the copy takes no extra space), and 🧹 Clean up leftovers lists the older backups.
- **Save backups:** Gameshelf backs up a game's saves before every launch.
  - **PC games** use [Ludusavi](https://github.com/mtkennerly/ludusavi), which you can install in one click from the game's page or ⚙ Settings → Saves. Backups go to `~/Games/Save Backups`.
  - **PS1, PS2 and PS3 games** have the **save vault**, built in: DuckStation's memory cards, PCSX2's memory cards and RPCS3's saves are backed up before each launch (only when something changed), and the last 10 versions of each game are kept in `~/Games/Save Backups/Gameshelf`. On the game page, **Saves → Restore…** lists them; **Put back** restores only that game's saves (found by name and disc ID, or learned from which saves changed while it ran), so other games on the same memory card keep their progress. Your saves from just before are backed up first, so a restore can be undone. A whole memory card that other games share is pointed out before it's restored.
- **Organizing:** mark games as Playing, Backlog, Beaten or Dropped, add them to your own collections, and press 🎲 when you can't decide what to play. Beaten games get a green ✔ on their cover, and **Filters → Hide beaten games** in the sidebar takes them out of your library views (they stay on the ✔ Beaten shelf, and searching `beaten` still finds them).
- **Playtime:** tracked for every game, including ones you start from Steam, Heroic or Lutris directly.
- **Controllers:**
  - **No more double controllers:** while Steam is running it makes a virtual copy of your controller, so games started outside Steam see two. That causes double presses, the wrong Player 1, or a controller that does nothing. Gameshelf hides Steam's copy from every game and emulator it starts, as long as a real controller is connected (using SDL's ignore list, which Proton, Wine and the emulators all follow).
  - **Controller mode per Windows game** (game page → Controller): Automatic; Xbox (for games that only understand Xbox controllers; PlayStation pads are converted); PlayStation (native PS button prompts, light bar and haptics); DualShock 4 mode (a DualSense shown to the game as a PS4 pad); or Steam's layout (Steam's copy with its key mappings). The PlayStation options use GE-Proton 11-4 or newer.
  - **Emulators keep Player 1 on your controller:** if PCSX2's or DuckStation's Player 1 is bound to a controller number that doesn't exist once Steam's copy is hidden (like `SDL-1` with one controller), Gameshelf moves it to your controller before the game starts, keeping a copy of the old settings (`*.before-controller-fix`). The Emulator check points it out too.
  - **Controller support on every game:** full, partial, or keyboard and mouse only, from Steam's store data, or for games Steam doesn't cover, from the game's PCGamingWiki page. Console games count as full. You can correct it on the game page.
  - **Couch mode knows:** a "🎮 Works with a controller" filter in the Library, controller-friendly games first in each system's row, a ⌨ or ◐ mark on games that need a keyboard, and a heads-up before launching a keyboard-only game.
  - `"controller_fixes": false` in config.json turns the launch-time changes off.
- **Couch mode:** a clean, full-screen living-room view for the TV, driven by a controller (or the arrow keys).
  - **Home:** a big "Continue playing" banner with your last game's artwork and **Resume** (or **Quit game** while one is running), then rows like a console dashboard: Continue playing, Your series (games you record), Favorites, Recently added, and one row per system. The background follows the game you're on.
  - **Library:** every game A–Z with a filter per system; LT/RT jump to the next letter.
  - **Search:** an on-screen keyboard you type on with the controller (a real keyboard works too).
  - **Game page:** the game's artwork full screen with a big Play button, time played, last played, last session and recorded parts, plus Favorite, Record with OBS and More (open it in the full Gameshelf).
  - **Button hints** at the bottom match your controller: Xbox letters or PlayStation symbols.
  - **No black boxes:** a game without a cover gets a clean title card in its system's colours, and once a day Gameshelf looks again for covers it couldn't find.
  - **Power menu** (Start): Sleep, Restart, Shut down (press twice), Exit to desktop, menu sounds (off by default) and the screensaver.
  - **Screensaver:** after a few idle minutes (5, 10, 20 or off), a slow, dim pan across your game art with a clock that drifts, easy on OLED TVs.
  - Controls: D-pad/stick to move, A open, B back, X play the highlighted game, Y search, LB/RB switch Home/Library/Search, Start power menu. Open it with ☰ → Couch mode, the tray icon, or `gameshelf --couch`. The Steam Deck keeps the compact couch layout.
  - **Opens when you pick up a controller:** turning a controller on (or plugging one in) opens couch mode, unless a game is running. Many wireless receivers keep a controller "connected" while it's switched off, so the first button press after 5 quiet minutes counts as picking it up too. A controller that was already on when Gameshelf started, Steam's virtual copy, or a wireless drop-out of under 20 seconds doesn't count, and it waits 5 minutes before doing it again. Gameshelf's log says each time why it did or didn't open couch mode. Switch it off in ⚙ Settings → Game Mode.
  - **Leaves the controller to your game:** while a game is running, couch mode ignores the controller, so the menus behind the game don't move when you play. Switch back to Gameshelf (Alt+Tab or the Steam button) or close the game and it listens again; to quit from inside a game, hold Select + Start for the overlay.
- **Its own app window:** Gameshelf opens in its own app (no browser underneath) with a tray icon: Open, Couch mode (full screen), Rescan games. Closing the window hides it to the tray so it reopens instantly; in Steam's Game Mode closing quits. F11 toggles full screen and Ctrl +/− zooms. Gameshelf downloads the app by itself the first time and updates it when a new one is published (it's about 115 MB, and only downloaded again when the app changes). If it can't start on your PC, Gameshelf goes back to the browser window on its own. To use the browser window instead, add `"desktop_app": false` to `~/.config/gameshelf/config.json`.
- **In-game overlay (couch):** while a game is running, hold **Select + Start** on your controller for a second and a small overlay opens on top of the game: the game, how long you've played this session and whether OBS is recording, with **Resume**, **Quit game** (press twice) and **Go to Gameshelf**. Move with the D-pad, choose with A, B or Start resumes. It works in KDE desktop mode (not inside Steam's Game Mode, where only Steam's overlay can draw) and needs Gameshelf's app window. Quit works for games Gameshelf started and for games it sees running from Steam, Heroic or Lutris. Settings in `~/.config/gameshelf/config.json`: `"overlay": false` turns it off, `"overlay_combo"` can be `"select+start"`, `"guide"` or `"guide+select"`, and `"overlay_hold"` is how many seconds to hold.
- **Record with OBS:** switch on **🔴 Record with OBS** on a game's page and OBS records every time you play it — started when the game starts, stopped when it closes, even for games you start from Steam. Each session is saved as `Videos/<Game>/<Series> - Part N.mkv`, numbered on from the parts already there. Pick which OBS profile to record with (a scene collection with the same name is switched to as well) and name the series. If OBS isn't open, Gameshelf opens it minimized; it uses OBS's own WebSocket server and password, and turns the server on in OBS's settings if it's off (only while OBS is closed). A recording you started yourself is never stopped by Gameshelf.
- **A separate Wine setup for each Windows game:** games you add get their own Wine prefix (`~/Games/umu/<game>-<id>`), so fixes, installs and broken settings for one game can't affect another. Windows games you had already played keep the shared prefix they were set up in, so nothing that works changes; a game's page has **Give it its own** (it copies the shared prefix, so saves and settings come along; on Btrfs the copy takes no extra space until something changes). `"prefix_per_game": false` in config.json goes back to one shared prefix.
- **Proton on the game page:** Windows games have a **Windows compatibility** section with the Proton picker (Automatic, GE-Proton/UMU-Proton latest which keep themselves up to date, and every Proton you have installed) and the game's Wine setup.
- **Why a game didn't start:** if a game closes within 30 seconds with an error, Gameshelf reads the end of its log and says why in plain words, such as a missing BIOS or PS3 firmware, a Windows library the game needs, a prefix made by a newer Proton, a drive that isn't mounted, graphics driver (Vulkan) errors, anti-cheat, or a crash, with the line that gave it away, a fix, and **Launch again**.
- **Force quit:** if a game you started from Gameshelf freezes, or closes its window but keeps running in the background (common with Windows games under Proton), press **⏹ Force quit** on its page or in the "Playing…" bar at the top. Press it twice to confirm. Gameshelf closes the game together with the Proton/Wine helpers and emulator processes it started, and nothing else. It works for games started from Steam, Heroic or Lutris too: Gameshelf finds them by Steam's game ID or their install folder, plus the Wine helpers left in that game's prefix, and never touches Steam, Heroic or anything else.
- **Achievements:** each game's page shows its Steam achievements (read from Steam on your PC, no account needed) or, for emulated games, your RetroAchievements (add your username and key in ⚙ Settings → Sources). 🏆 marks games you've 100%ed, and the **Almost 100%** shelf shows games you're close on.
- **Screenshots:** every game's page shows its screenshots: Steam's (including Game Mode), your emulators', and any you took with Print Screen or Spectacle while playing it. 📷 Screenshots shows them all. Any screenshot can become the game page's background.
- **Backup and restore:** ⚙ Settings → Backup saves everything you've set yourself (favorites, statuses, notes, ratings, playtime, the covers you picked, profiles, your wishlist) into one file. Restore it on another PC or a Steam Deck. Gameshelf also keeps a weekly backup on its own.
- **Emulator setup:** 🩺 Health check → **Set up all emulators** installs the missing ones and configures them. Drop BIOS files, Switch keys or PS3 firmware onto the page and Gameshelf puts each one where its emulator looks.
- **📊 Play stats:** total hours, hours per week and per day, your most played games this month and of all time, and time by platform and store.
- **💾 Storage:** how much space each installed game takes, how full each drive is, and a button to open any game's folder.
- **🛒 Wishlist:** add games or import your Steam wishlist. Prices come from Steam, GOG, Epic, Humble, Fanatical and more (via CheapShark), and you get a desktop notification when a game goes on sale or reaches a price you set.
- **ProtonDB and HowLongToBeat:** Windows games show their ProtonDB rating on the card and the game page, and every game page shows how long the game takes to beat.
- **🖼 Change cover:** pick a different cover from console box art, Steam, SteamGridDB and Wikipedia, or use your own image.
- **Recomps are named after the game they play**, for example *Ratchet & Clank (PC Port)*, with the project's own name shown on the game page.
- **🩺 Troubleshoot:** when a game won't start, Gameshelf reads its error logs and the Proton log, explains what went wrong and offers the fix in one click.
- **Fixes for old Windows games** (✎ Edit → Fixes): DirectX 8 mode, the OpenGL renderer, turning off esync/fsync, limiting CPU cores, more memory for 32-bit games, and installing Windows components (D3DX, Visual C++, XAudio, PhysX, .NET and more) with winetricks.
- **🧩 Recomp finder:** spots native PC ports of console games you own as ROMs (Ship of Harkinian, Zelda 64: Recompiled, Starship, SpaghettiKart, sm64coopdx, OpenGOAL and more) and installs them in one click.
- **Install from Heroic:** uninstalled Epic, GOG and Amazon games get an Install button that hands the install to Heroic.
- **⏱ I've got 2 hours:** suggests games you could finish, short games you haven't started, and games to pick back up, using HowLongToBeat times.
- **Ratings and notes:** rate games with stars, keep notes on each game, and sort by your rating.
- **📰 News:** Steam patch notes on each game's page, plus a What's new shelf.
- **🧹 Clean up leftovers:** finds Proton prefixes and shader caches from uninstalled games, plus old GE-Proton versions (each is about 1 GB), and moves the ones you tick to the Trash. The newest two GE-Proton versions, and any version a game in Gameshelf, Steam, Heroic or Lutris is set to use, are always kept.
- **📱 Phone access** (Settings → Phone): browse your library, check wishlist sales and start games on your PC from your phone's browser on the same Wi-Fi, after pairing with a code.
- **🧬 Duplicates:** lists games you have more than once and lets you hide the extras or move them to the Trash. Renamed or moved ROMs keep their play time, favorite and notes.
- **Launchers, tools and add-ons are hidden automatically** (Epic Games Store, Borderless Gaming, dedicated servers, mod tools, soundtracks, and DLC that Steam lists as its own app, like *DOOM Eternal: The Ancient Gods*). Unhide any of them from the Hidden list, and your choice sticks.
- **Drop-in folder:** drop a ROM, disc image or .zip into it and Gameshelf works out the console, unzips it, files it into that console's ROM folder and adds it.
- **Emulator check** (Settings → Emulators): shows which emulator and which settings folder each console uses, and warns about settings that spoil games or recordings: a stretched picture, a widescreen patch that didn't load, a BIOS from the wrong region, a second copy of an emulator with its own separate settings, PS3 firmware missing, or RPCS3 staying open after a game (which keeps play time counting).
- **Emulator settings on the game page** (PS1, PS2 and PS3 games): this game's resolution, picture shape, widescreen and more in DuckStation, PCSX2 or RPCS3, plus RPCS3's patches for your exact version of the game (60 FPS, widescreen and the like). "Default" follows what's set in the emulator itself. Gameshelf reads each disc's ID from the image; for compressed images (CHD) it learns the ID the first time you play from Gameshelf. A copy of each file is kept (`*.before-gameshelf`) before Gameshelf changes it the first time.
- **Widescreen & HD for emulators** (Settings → Emulators): widescreen patches and higher resolution for PCSX2, DuckStation and Dolphin, plus a per-game widescreen switch for PS2 games.
- **👥 Couch co-op, 🆚 Couch versus and 🌐 Online co-op shelves**, from Steam's store tags (and your own tags in ✎ Edit).
- **Profiles:** separate favorites, statuses, ratings, notes and play time for each person, and kids profiles that hide mature games behind a PIN.
- **Cloud copy of save backups** to Google Drive, Dropbox or OneDrive (Settings → Saves), using rclone.
- **Weekly recap:** a Sunday-evening notification with your hours, top game, wishlist sales and game news.
- **Smarter search:** type words like `ps2 coop short`, `unplayed rpg`, `steam gold`, `90s 4★` or `backlog <10h`. They become filter chips; anything else searches titles (put it in quotes to force a text search).
- **📋 Backlog planner:** line up games to finish, see progress and time left from HowLongToBeat (or your own estimate), and when you'll get through the list at your usual weekly hours.
- **🩺 Health check:** one report of anything that would stop a game from starting (missing files, emulators, BIOS, umu-run, recent crashes, missing covers, recomp updates) with fix buttons.
- **🔗 Share my collection:** builds a single web page of your games with covers, search and platform filters to send to friends or put online.

## Speed
Covers are shown as small copies sized for the card (240–640 px wide, a JPEG of a few dozen KB instead of a 300 KB+ original), made once in the background with Pillow, ImageMagick or ffmpeg (whichever your PC has) and kept in `~/.cache/gameshelf/thumbs`; with none of those, the app window makes them itself. The game page and big backgrounds still use the full-size art. Cards that are off screen aren't laid out or drawn until you scroll to them. The app window starts hidden in the tray when you log in, so opening it is instant (⚙ Settings → Updates → *Keep the app window ready in the tray*). Each launch writes a `launch timing:` line to the log with how long every step took. New GE-Proton releases are fetched in the background (checked against their SHA-512) and put where umu looks for them, so the first launch after a release doesn't wait for a ~600 MB download.

## Covers and info
These come from Steam's store, libretro's box-art collection (for ROMs) and Wikipedia (including box art), with no account needed. Covers are kept in `~/.local/share/gameshelf` next to your library, so cache cleaners can't delete them, and any cover file that goes missing is downloaded again automatically. If something matches the wrong game, open it and choose **✎ Edit → Artwork → Find the right game on Steam**, or set your own image. For better art on games that aren't on Steam, add a free SteamGridDB key in **⚙ Settings → Artwork** (make an account at steamgriddb.com, then Preferences → API → generate a key). When you add a key, Gameshelf goes over your non-Steam games once: covers that came from Wikipedia or were missing are replaced, and missing backgrounds and logos are filled in. Console box art, Steam art and anything you picked yourself are left alone, and only close title matches are used.

## Tips
- **Settings → Game folders** lets you add or change folders. Each folder can be a *folder of games*, *one game*, or *ROMs* for a given system.
- **Games on a second drive or SD card:** a game folder can be a shortcut (symlink) to another drive, or a folder of shortcuts to the games (or to each game's folder). If that drive isn't mounted yet (right after login, say), Gameshelf waits up to two minutes for it before its first scan, and leaves those games exactly as they were until the drive is back, instead of treating them as deleted. Sandboxed (Flatpak) emulators are given access to the drive the shortcut points to.
- **Instant detection** watches your game folders with Linux's own file notifications, so it costs nothing while nothing changes. To turn it off, add `"watch_folders": false` to `~/.config/gameshelf/config.json`; Gameshelf then finds new games on its regular scan.
- **Settings → Emulators** sets the command for each system, using `{rom}` for the game file.
- If a game starts the wrong program, go to **✎ Edit → Launch** and pick the right one.
- **Launch options work like Steam's.** In **✎ Edit → Launch → Extra launch options**, plain options such as `-windowed` go after the game. Add `%command%` to run the game inside another tool or set variables, for example `ENABLE_GAMESCOPE_WSI=0 gamescope -r 60 -f -- %command%` or `PROTON_LOG=1 %command%`. For frame caps, MangoHud and Gamescope you can also just use the **Performance** switches on the same screen.
- **Custom command:** to go back to the normal launch, empty the *…or a full command* box and save.
- **Windows games and saves:** all of them share one Proton prefix by default (`~/Games/umu/umu-default`). If a game already has saves in another prefix, set that prefix in **✎ Edit → Launch**.
- **Sidebar:** click a section heading to fold or open it. Gameshelf remembers your choice, and the section for the page you're on always opens.
- **Keyboard and controller:** use the arrows or D-pad to move, Enter or Ⓐ to open or play, Esc or Ⓑ to go back, and Ⓨ to favorite. Press `/` to search.
- **Uninstall:** delete `~/.local/share/gameshelf` (your library, covers and backups: keep a backup file if you might come back), `~/.config/gameshelf`, `~/.cache/gameshelf`, `~/.local/bin/gameshelf` and `~/.local/share/applications/gameshelf.desktop`.

## What's new
- **1.26.3:** bug fixes. Play time no longer counts hours your PC spent asleep with a game open. A note or setting you save while a game runs can't be overwritten by the play time tracker. **Phone access follows the active profile**, so a kids profile hides and blocks the same games on the phone, and phone covers load as small copies. Updating a recomp keeps its helper programs runnable and makes its backup only once the download worked; 🧹 Clean up leftovers lists old recomp backups (the newest one per game is kept). Leaving a kids profile, switching cloud account and setting your own hours in the Backlog planner work in Gameshelf's own window. Couch mode's power menu also waits for games started from Steam, Heroic or Lutris.
- **1.26.2:** **Couch mode no longer reacts to your controller while you're in a game** (before, every press in the game also moved couch mode's menus behind it). It listens again once you switch back to Gameshelf or the game closes.
- **1.26.1:** **A cover you change now shows in the grid right away** (before, the grid could keep the old picture for up to an hour, also in couch mode and on your phone). Pictures that haven't changed stay cached longer, so the grid loads a little faster too.
- **1.26.0:** **Smoother PC games:** on NVIDIA each game gets its own 10 GB shader cache that the driver never trims, and a new FPS limit for every PC game in ⚙ Settings → Saves (a game's own limit still wins; emulators aren't limited). 🧹 Clean up leftovers now lists old GE-Proton versions no game uses. Adding a SteamGridDB key upgrades the art of your non-Steam games right away, without touching art you picked.
- **1.25.2:** **Play works in couch mode again** (since 1.22 it stopped with an error before starting the game, and Quit, the power menu and other couch messages failed the same way). New GE-Proton releases are downloaded in the background as soon as they're out, so Windows games never sit for minutes looking frozen while umu downloads one; if a launch does have to wait for a download, the Playing bar and couch mode say so. A new test checks that every page only calls functions that exist.
- **1.25.1:** until a cover's small copy in exactly the right size is made, the next bigger copy is used instead of the full-size original.
- **1.25:** faster everywhere. Covers in the library, couch mode and the phone page are small copies sized for the card (made once and kept; about 10× less picture work while scrolling). Cards off screen aren't laid out until you scroll to them (a 1,150-game list lays out in 6 ms instead of 73). The app window waits hidden in the tray from login, so Gameshelf and couch mode open instantly, and it brings itself to the front properly on KDE. A game's page opens without regrouping the whole library, launches skip re-reading unchanged save files, and every launch logs how long each step took.
- **1.24.3:** couch mode also opens on the first button press after 5 quiet minutes, for controllers whose receiver keeps them "connected" while they're off (so turning them on was never noticed), and the log says why couch mode did or didn't open.
- **1.24.2:** controllers your PC's browser engine doesn't recognise (like the 8BitDo Ultimate 2 when Steam isn't running) now work in couch mode, the overlay and the library: Gameshelf works out their button layout from what Linux reports about them.
- **1.24.1:** couch mode keeps reading the controller even if handling one press hits an error (before, one error stopped the controller until the page reloaded), starts reading it before the rest of the page has loaded, and writes what it gets from controllers into Gameshelf's log, to track down a controller that doesn't respond.
- **1.24:** the save vault: PS1, PS2 and PS3 saves backed up before every launch, with the last 10 versions kept and one game's saves put back at a time. Updates are tested on a copy of your library before they're installed, a bad one is put back automatically, and ⚙ Settings → Updates can go back to the previous version. Couch mode opens when you turn on a controller. HDR without Gamescope now actually turns on for Windows games, GameMode is greyed out when it isn't installed, PC games without Ludusavi say their saves aren't backed up, and a PS2 disc ID learned from PCSX2's log is only taken when the log is about that game's disc (a wrong one learned before is cleared).
- **1.23:** controllers: Steam's virtual copy hidden from games Gameshelf starts, a controller mode per Windows game (Xbox / PlayStation / DualShock 4 / Steam's layout), emulator Player 1 kept on your controller, and controller support (full / partial / keyboard only) on every game, in couch mode too.
- **1.22.1:** controllers whose stick reports "pushed" while idle (some 8BitDo pads) no longer move the selection by themselves, and Steam's virtual copy of your controller no longer makes presses count twice (couch mode, the overlay and the library).
- **1.22:** a new couch mode for the living room: dashboard rows, full-screen game pages, controller search, power menu, screensaver and button hints that match your controller.
- **1.21:** each new Windows game gets its own Wine setup, Force quit and the overlay work for Steam/Heroic/Lutris games too, Gameshelf explains why a game didn't start, and Proton can be picked on the game page.
- **1.20:** an in-game overlay for the couch: hold Select + Start to resume, quit the game or go back to Gameshelf.
- **1.19.1:** the app window download is checked against GitHub's checksum, and two update checks at once no longer download it twice.
- **1.19:** Gameshelf has its own app window with a tray icon, downloaded and kept up to date by Gameshelf.
- **1.18:** record games with OBS automatically, filed as numbered parts in each game's video folder. The Emulator check no longer reports a missing BIOS when the emulator's own settings point to one.
- **1.17:** the Emulator check now looks inside DuckStation, PCSX2 and RPCS3's settings, and PS1/PS2/PS3 game pages have their own **Emulator settings** section.
- **1.16.2:** a **⏹ Force quit** button for games that freeze or get stuck running after you close them.
- **1.16.1:** a green ✔ on the covers of games you've beaten, and a **Hide beaten games** switch in the sidebar's Filters section (formerly More).
- **1.16:** new games in your folders appear within seconds instead of on the next scan, and different versions of one game (another store, a console copy, a Special or Deluxe Edition) share one card with their play time added up. You can link or split versions yourself on the game's page.
- **1.15.5:** ROM folders that are shortcuts to another drive (a game's own folder linked from elsewhere) are scanned, PS2 `.cue`/`.bin` games appear once (as the `.cue`), an old `.bin` entry no longer lingers next to its `.cue`, and an update can't be installed twice at once.
- **1.15.4:** games on a drive that mounts after login no longer vanish from the library (and come back as "new") when Gameshelf starts first. A renamed ROM or game folder no longer leaves a "not installed" copy behind. Games with your own launch options, fixes, notes or ratings are never dropped by a rescan, and Flatpak emulators can reach games that are shortcuts to another drive.
- **1.15.2–1.15.3:** Steam-style launch options with `%command%` (a `gamescope` in them is skipped in Steam Game Mode, which already runs one), and emptying a game's custom command now puts its normal launch back.
- **1.15:** achievements (Steam and RetroAchievements), a screenshot gallery, and sidebar sections you can fold.
- **1.14:** backup and restore (⚙ Settings → Backup) and gentler use of GitHub's API.
- **1.13:** Steam DLC hidden, more covers found, emulator setup in one click, and a lighter game list.
- **1.11–1.12:** the Steam Deck build, an app window with Firefox, covers that survive cache cleaners, no flicker, and a big cleanup with a test suite.

Every release is listed on the [Releases page](https://github.com/mechplaysgames/Gameshelf/releases).

## How it's built
Gameshelf is built with AI: most of the code is written by Claude, an AI model made by Anthropic. I decide what it should do, use it every day on my own Bazzite PC, and report every bug I hit until it's fixed.

To keep that honest and maintainable:
- **Tests:** over 280 automated tests run on a throwaway fake home folder. They cover library scanning, launching, Steam shortcuts, cleanup safety, upgrades between versions, updates, backups, version matching, the folder watcher, force quit, emulator settings, OBS recording, the app window, the overlay, quitting external games, launch diagnosis, couch mode, controllers, the save vault and going back to an earlier version. GitHub runs them on every change, and a release is only published if they all pass.
- **Safe updates:** before switching to an update, Gameshelf starts the new version on a copy of your library and loads its main pages. If that fails, or the new version won't start afterwards, the previous version is put back automatically and that update isn't installed again by itself. ⚙ Settings → Updates can also go back to the previous version by hand.
- **Open code:** all of it is here, split into small modules (see [RELEASING.md](RELEASING.md) for the map). Read it, run it, fork it.

Found a bug? Open an issue and paste **⚙ Settings → Updates → Copy debug info**. It includes the log lines that show what went wrong.

## License
MIT. See [LICENSE](LICENSE).
