#!/usr/bin/env python3
"""
Gameshelf - one library for every game on your PC.

Finds games automatically from Steam, Heroic (Epic / GOG / Amazon), Lutris, your own game
folders (Windows .exe games, native Linux games, AppImages, recomps) and ROM folders, then
fills in covers, artwork and info. Click Play and it launches the right way for each one.

  gameshelf            open the library window (starts the background service if needed)
  gameshelf serve      run the background service in the foreground (for debugging)
  gameshelf scan       rescan all sources once and exit
"""

from __future__ import annotations

import sys
from pathlib import Path

# The version lives here (the release workflow and older updaters read it from this line).
VERSION = "1.31.0"

# The app itself is split across the gs_*.py files next to this one (lower ones build on higher ones):
#   gs_util      paths, config, small helpers, platform list and Steam Deck detection
#   gs_db        the SQLite library database
#   gs_identify  working out what a ROM or game folder really is
#   gs_steam     Steam: its shortcut file (non-Steam games in Game Mode), library folders, whether it's running
#   gs_sources   importers (Steam, Heroic, Lutris, your folders, ROMs) and library sync
#   gs_watch     watching your game folders (inotify) so new games are added within seconds
#   gs_online    info from the web: ProtonDB, HowLongToBeat, Steam news, co-op/age tags, cover choices
#   gs_metadata  covers, artwork and descriptions; SteamGridDB upgrade when a key is added
#   gs_tuning    making Windows games run well: Proton/umu, performance toggles and defaults, NVIDIA shader cache, game fixes, runtimes, troubleshooting
#   gs_controllers controllers: Steam's copy hidden, controller modes, emulator Player 1, support info
#   gs_diagnose  why a game didn't start, from the end of its log
#   gs_pad       the in-game overlay's controller combo (Select + Start), and couch mode when a controller turns on
#   gs_obs       recording with OBS (obs-websocket) and filing the videos as numbered parts
#   gs_emu       DuckStation/PCSX2/RPCS3 up close: settings folders, disc IDs, settings checks, per-game settings
#   gs_emulators emulators: health check and fixes, widescreen/HD settings
#   gs_saves     save backups (Ludusavi) and cloud copies (rclone)
#   gs_ge        new GE-Proton releases fetched ahead of time (games don't wait for umu to download one)
#   gs_thumbs    small copies of covers, sized for the cards (made once and kept)
#   gs_vault     the save vault: PS1/PS2/PS3 save backups before each launch, put back one game's saves at a time
#   gs_launch    launching games and the self-updater
#   gs_installs  installing and updating games: recomps, GitHub projects, Heroic installs
#   gs_system    autostart, debug info, screenshots, file picker
#   gs_view      how games are grouped (versions) and shaped for the UI
#   gs_wishlist  wishlist and price alerts (prices from CheapShark)
#   gs_profiles  profiles (kids mode) and per-profile favorites, ratings and playtime
#   gs_playtime  playtime: live tracking, stats, weekly recap, backlog planner, "I've got N hours"
#   gs_cleanup   library housekeeping: duplicates, non-games, drop-in folder, leftovers (incl. old GE-Proton), storage, health check
#   gs_sharing   other devices: phone access and the shareable collection page
#   gs_deck      Steam Deck edition: EmuDeck/SteamOS paths and the Game Mode app tile
#   gs_server    the local web server (UI + JSON API)
#   gs_achievements  Steam achievements (local) and RetroAchievements
#   gs_backup    backup & restore (one file, onto this PC or another)
#   gs_migrate   upgrade steps that run once after an update
#   gs_app       background jobs, upgrades between versions and the command line
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gs_app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
