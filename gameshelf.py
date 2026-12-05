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
VERSION = "1.12.0"

# The app itself is split across the gs_*.py files next to this one:
#   gs_util      paths, config, helpers, platforms, Steam Deck detection
#   gs_db        the library database
#   gs_identify  what a ROM / game folder really is
#   gs_sources   Steam, Heroic, Lutris, folders, ROMs -> library
#   gs_metadata  covers, artwork, descriptions, Proton fixes
#   gs_launch    launching games, self-updater
#   gs_tools     Steam shortcuts, performance, project updates, save backups, playtime
#   gs_system    autostart, debug info, screenshots, emulator health, file picker
#   gs_view      grouping versions, shaping games for the UI
#   gs_insights  ProtonDB, HowLongToBeat, storage, stats, wishlist
#   gs_features  fixes, troubleshoot, recomp finder, news, leftovers, phone
#   gs_extras    duplicates, profiles, cloud saves, planner, health check, sharing, ...
#   gs_deck      Steam Deck edition
#   gs_server    web server + API
#   gs_app       background jobs + command line
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gs_app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
