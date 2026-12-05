# Working on Gameshelf and releasing updates

## How the code is laid out

`gameshelf.py` is a small launcher that holds the version number. The app itself is in the `gs_*.py` files next to it:

| File | What's in it |
|---|---|
| `gs_util.py` | paths, config, small helpers, platform list, Steam Deck detection |
| `gs_db.py` | the library database |
| `gs_identify.py` | working out what a ROM or game folder really is |
| `gs_sources.py` | Steam, Heroic, Lutris, your folders and ROMs → the library |
| `gs_metadata.py` | covers, artwork, descriptions, Proton fixes |
| `gs_launch.py` | launching games, the self-updater |
| `gs_tools.py` | Steam shortcuts, performance toggles, project updates, save backups, playtime |
| `gs_system.py` | autostart, debug info, screenshots, emulator health, file picker |
| `gs_view.py` | grouping versions of a game, shaping games for the UI |
| `gs_insights.py` | ProtonDB, HowLongToBeat, storage, stats, wishlist |
| `gs_features.py` | fixes, troubleshooting, recomp finder, news, leftovers, phone access |
| `gs_extras.py` | duplicates, profiles, cloud saves, planner, health check, sharing |
| `gs_deck.py` | the Steam Deck edition |
| `gs_server.py` | the web server and API |
| `gs_app.py` | background jobs, upgrades between versions, command line |
| `ui.html` | the whole interface (one page) |

Keep every app file at the top level, not in a subfolder. Gameshelf 1.10 and older only copy top-level files when they update. A test checks this.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use a throwaway home folder with fake Steam, game folders and ROMs. They never touch your real library. GitHub runs them on every push, and a failing test stops a release from being published.

## Releasing

1. Change `VERSION = "…"` at the top of `gameshelf.py`.
2. Commit and push to `main`.
3. GitHub Actions runs the tests, then publishes release `v<version>` with two downloads: `gameshelf.zip` and `gameshelf-steamdeck.zip`.

Installed copies check for updates when they start and every 6 hours. Each one downloads the zip for its own edition, installs it and restarts. The previous version is kept in `~/.local/share/gameshelf/app.previous`.
