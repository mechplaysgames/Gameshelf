# Working on Gameshelf and releasing updates

## How the code is laid out

`gameshelf.py` is a small launcher that holds the version number. The app itself is in the `gs_*.py` files next to it, listed here so that each file only builds on the ones above it:

| File | What's in it |
|---|---|
| `gs_util.py` | paths, config, small helpers, platform list and Steam Deck detection |
| `gs_db.py` | the SQLite library database |
| `gs_archive.py` | zipped ROMs (.zip/.7z): what's inside, and unpacking one for an emulator that can't open archives |
| `gs_identify.py` | working out what a ROM or game folder really is |
| `gs_steam.py` | Steam: its shortcut file (non-Steam games in Game Mode), library folders, whether it's running |
| `gs_sources.py` | importers (Steam, Heroic, Lutris, your folders, ROMs) and library sync |
| `gs_stores.py` | more importers: itch.io, Bottles, and EA/Ubisoft/Battle.net games inside Wine prefixes |
| `gs_watch.py` | watching your game folders (inotify) so new games are added within seconds |
| `gs_online.py` | info from the web: ProtonDB, HowLongToBeat, Steam news, co-op/age tags, cover choices |
| `gs_metadata.py` | covers, artwork and descriptions; one-time SteamGridDB upgrade when a key is added |
| `gs_tuning.py` | making Windows games run well: Proton/umu, performance toggles and defaults (FPS limit for every PC game), NVIDIA shader cache, game fixes, runtimes, troubleshooting |
| `gs_emulators.py` | emulators: health check and fixes, widescreen/HD settings |
| `desktop/` | Gameshelf's own app window (Electron, tray icon). Built by `.github/workflows/desktop.yml` when it changes and published on the `desktop-app` pre-release; the updater downloads it from there |
| `gs_controllers.py` | controllers: hiding Steam's virtual copy, controller modes, emulator Player 1, controller support info |
| `gs_diagnose.py` | why a game didn't start: plain-words explanations from its log |
| `gs_pad.py` | listening for the overlay's controller combo (reads /dev/input), and opening couch mode when a controller turns on (reads /sys) or is picked up after a quiet spell |
| `couch.html` | couch mode: the living-room view at /couch |
| `phone.html` | the phone page: browse, start and quit games from a phone on the same Wi-Fi (served by `gs_sharing.py`) |
| `overlay.html` | the in-game overlay page, shown by the app window |
| `padmap.js` | shared by the pages: reads a controller in the standard layout, including controllers the browser doesn't recognise (their raw layout comes from `gs_controllers.layouts`) |
| `gs_obs.py` | recording with OBS (a small obs-websocket client), filing the videos, highlights and chapters |
| `gs_emu.py` | DuckStation/PCSX2/RPCS3 up close: settings folders, disc IDs, settings checks, per-game settings |
| `gs_displays.py` | display profiles: which screen is in use, spotting a Sunshine stream, per-screen options |
| `gs_live.py` | changing settings while a game runs, from the in-game overlay: FPS limit and MangoHud (a MangoHud settings file for each game), volume (PipeWire) |
| `gs_patch.py` | ROM patcher: IPS, BPS, UPS, PPF, xdelta |
| `gs_discs.py` | disc check: PS1/PS2 images against Redump's list, PS3 copies for missing parts |
| `gs_discord.py` | Discord status over Discord's local socket |
| `gs_saves.py` | save backups (Ludusavi) and the cloud copy: uploading, and getting it back on another PC (rclone) |
| `gs_ge.py` | fetching each new GE-Proton release in the background, and spotting a launch that's waiting for one |
| `gs_thumbs.py` | small copies of covers for the library, couch mode and the phone page (made once in the background, or by the app window) |
| `gs_saveplaces.py` | where Dolphin, PPSSPP, Ryujinx, RetroArch, mGBA and melonDS keep a game's saves |
| `gs_vault.py` | the save vault: versioned save backups of emulated games before each launch, putting back one game's saves |
| `gs_launch.py` | launching games, launch history and the self-updater (self-test before switching, going back to the previous version) |
| `gs_installs.py` | installing and updating games: recomps, GitHub projects, Heroic installs |
| `gs_system.py` | autostart, debug info, screenshots, file picker |
| `gs_view.py` | how games are grouped (versions) and shaped for the UI |
| `gs_wishlist.py` | wishlist and price alerts (prices from CheapShark) |
| `gs_profiles.py` | profiles (kids mode) and per-profile favorites, ratings and playtime |
| `gs_playtime.py` | playtime: live tracking, stats, weekly recap, backlog planner, "I've got N hours" |
| `gs_cleanup.py` | library housekeeping: duplicates, non-games, drop-in folder, leftovers (incl. old GE-Proton versions), storage, health check |
| `gs_uninstall.py` | uninstalling from a game's page: your own files to the Trash, store games through their store |
| `gs_sharing.py` | other devices: phone access and the shareable collection page |
| `gs_deck.py` | Steam Deck edition: EmuDeck/SteamOS paths and the Game Mode app tile |
| `gs_server.py` | the local web server (UI + JSON API) |
| `gs_achievements.py` | Steam achievements (read from Steam's files on this PC) and RetroAchievements |
| `gs_backup.py` | backup & restore: one file with everything you've set, onto this PC or another |
| `gs_recover.py` | a damaged `library.db`: repairing it, or starting again from the weekly backup |
| `gs_migrate.py` | upgrade steps that run once after an update (add one here when a release changes stored data) |
| `gs_app.py` | background jobs, upgrades between versions and the command line |
| `ui.html` | the main page: its frame, and the list of files it loads (`ui.css` for the look, then the `ui-*.js` files in this order) |
| `ui-core.js` | basics every other part uses: talking to the server, messages and undo, the library's data, sorting, smart collections, groups |
| `ui-library.js` | the sidebar, the grid and list, the right-click menu, selecting several games |
| `ui-game.js` | a game's page |
| `ui-dialogs.js` | windows on top of the page: adding and editing a game |
| `ui-settings.js` | the Settings window |
| `ui-pages.js` | Home, play stats and correcting play time, year in review, storage, wishlist |
| `ui-tools.js` | cover picker, troubleshooting, recomps, duplicates, profiles, planner, health check, sharing |
| `ui-app.js` | status, command bar, shortcuts, keyboard and controller, start-up |

The `ui-*.js` files share one scope, like one long file. A new one goes in `ui.html` and in `UI_PARTS` in `gs_server.py`.

Keep every app file at the top level, not in a subfolder. Gameshelf 1.10 and older only copy top-level files when they update. A test checks this.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use a throwaway home folder with fake Steam, game folders and ROMs. They never touch your real library. GitHub runs them on every push, and a failing test stops a release from being published.

`tests/test_browser.py` clicks through the real pages in headless Chromium. To run it yourself: `pip install playwright && playwright install chromium` (without them it's skipped). When a check fails, a picture of the page is saved in `browser-failures/`; on GitHub it's attached to the failed run.

## Releasing

1. Update `README.md`: the feature list or tips for anything new or changed, plus a line under **What's new**.
2. Change `VERSION = "…"` at the top of `gameshelf.py`.
3. Commit and push to `main`.
4. GitHub Actions runs the tests, then publishes `v<version>` as a **test version** (a pre-release) with two downloads: `gameshelf.zip` and `gameshelf-steamdeck.zip`. Only copies with ⚙ Settings → Updates → *Get test versions first* install it.
5. Use it for a while. When you're happy: GitHub → **Actions** → **Give a version to everyone** → **Run workflow** (leave the box empty for the newest test version). Everyone else's copy picks it up within 6 hours. (Or: Releases → the version → Edit → untick *Set as a pre-release*.)

Not happy? Fix it and release the next version; the one before never reaches anyone else. To skip the test step, for an urgent fix, put `[everyone]` in the commit message.

Installed copies check for updates when they start and every 6 hours. Each one downloads the zip for its own edition, installs it and restarts. The previous version is kept in `~/.local/share/gameshelf/app.previous`.
