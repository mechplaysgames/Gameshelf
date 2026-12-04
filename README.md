# Gameshelf

Gameshelf puts every game on your PC in one library and fills in covers and info for each one. You can play any of them with one click.

## Install
Paste this into a terminal:
```bash
curl -L https://github.com/mechplaysgames/Gameshelf/archive/refs/heads/main.tar.gz | tar xz && bash Gameshelf-main/install.sh
```
That's it. Gameshelf opens and appears in your app menu, with no accounts or setup. **It keeps itself up to date automatically.** You can turn that off in ⚙ Settings → Updates.

## What it finds automatically
| Source | How games launch |
|---|---|
| **Steam** (all your library folders) | through Steam |
| **Heroic**: Epic, GOG, Amazon and games you've added to Heroic | through Heroic |
| **Lutris** | through Lutris |
| **Your own game folders** in `~/Games` (each sub-folder is a game) | Windows `.exe` games run through Proton (umu), and Linux programs, AppImages and scripts run directly |
| **ROM folders** in `~/Games` (`PS2 Games`, `N64 Games`, …) | in the matching emulator: PCSX2, DuckStation, Dolphin, mGBA, xemu, RetroArch, … |

Click **＋ Add game** to add anything else: an `.exe`, an AppImage, a ROM, or any command.

## Covers and info
These come from Steam's store, libretro's box-art collection (for ROMs) and Wikipedia, with no account needed. If something matches the wrong game, open it and choose **✎ Edit → Artwork → Find the right game on Steam**, or set your own image. For better art on games that aren't on Steam, add a free SteamGridDB key in **⚙ Settings → Artwork**.

## Tips
- **Settings → Game folders** lets you add or change folders. Each folder can be a *folder of games*, *one game*, or *ROMs* for a given system.
- **Settings → Emulators** sets the command for each system, using `{rom}` for the game file.
- If a game starts the wrong program, go to **✎ Edit → Launch** and pick the right one.
- **Windows games and saves:** all of them share one Proton prefix by default (`~/Games/umu/umu-default`). If a game already has saves in another prefix, set that prefix in **✎ Edit → Launch**.
- **Keyboard and controller:** use the arrows or D-pad to move, Enter or Ⓐ to open or play, Esc or Ⓑ to go back, and Ⓨ to favorite. Press `/` to search.
- **Uninstall:** delete `~/.local/share/gameshelf`, `~/.config/gameshelf`, `~/.cache/gameshelf`, `~/.local/bin/gameshelf` and `~/.local/share/applications/gameshelf.desktop`.
