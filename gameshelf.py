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
VERSION = "1.32.1"

# The app itself is in the gs_*.py files next to this one. RELEASING.md lists what each one does.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gs_app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
