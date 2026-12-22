#!/usr/bin/env bash
# Gameshelf installer - no root needed. Works on Bazzite, SteamOS and most Linux desktops.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="$HOME/.local/share/gameshelf/app"

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "Gameshelf needs Python 3.9 or newer."; exit 1
fi

# stop an older copy that's still running
pkill -f "gameshelf/app/gameshelf.py serve" 2>/dev/null || true

mkdir -p "$app" ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
# the app is gameshelf.py plus its gs_*.py modules, and the main page's code and look (.js/.css)
rm -f "$app"/gs_*.py   # drop modules an older version had
for f in "$here"/*.py "$here"/*.js "$here"/*.css; do
  [ -f "$f" ] && install -m 644 "$f" "$app/$(basename "$f")"
done
chmod 755 "$app/gameshelf.py"
rm -rf "$app/__pycache__"
install -m 644 "$here/ui.html" "$app/ui.html"
install -m 644 "$here/phone.html" "$app/phone.html"
install -m 644 "$here/overlay.html" "$app/overlay.html"
install -m 644 "$here/couch.html" "$app/couch.html"
install -m 644 "$here/gameshelf.svg" ~/.local/share/icons/hicolor/scalable/apps/gameshelf.svg
[ -d "$here/deck" ] && mkdir -p "$app/deck" && cp -r "$here/deck/." "$app/deck/"
[ -f "$here/EDITION" ] && install -m 644 "$here/EDITION" "$app/EDITION"
edition="$(cat "$app/EDITION" 2>/dev/null || echo desktop)"

cat > ~/.local/bin/gameshelf <<EOF
#!/usr/bin/env bash
exec python3 "$app/gameshelf.py" "\$@"
EOF
chmod +x ~/.local/bin/gameshelf

cat > ~/.local/share/applications/gameshelf.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Gameshelf
GenericName=Game Library
Comment=All your games from every store in one place
Exec=$HOME/.local/bin/gameshelf
Icon=gameshelf
Terminal=false
Categories=Game;
StartupWMClass=Gameshelf
Actions=rescan;

[Desktop Action rescan]
Name=Rescan games
Exec=$HOME/.local/bin/gameshelf scan
EOF
update-desktop-database ~/.local/share/applications 2>/dev/null || true

if [ "$edition" = "deck" ]; then
  echo
  echo "Setting up Gameshelf for Steam Deck…"
  # the Gameshelf window needs a Chromium-based browser
  if ! command -v chromium >/dev/null 2>&1 && ! flatpak info org.chromium.Chromium >/dev/null 2>&1 && ! flatpak info com.google.Chrome >/dev/null 2>&1; then
    a=n; [ -t 0 ] && read -r -p "Gameshelf opens in a Chromium window. Install Chromium from Flathub now? [Y/n] " a
    if [ "${a:-y}" != "n" ] && [ "${a:-y}" != "N" ]; then flatpak install --user -y flathub org.chromium.Chromium || true; fi
  fi
  set +e
  "$HOME/.local/bin/gameshelf" deck-setup; rc=$?
  if [ $rc -eq 2 ] && [ ! -t 0 ]; then
    echo "Steam is open, so Gameshelf wasn't added to Game Mode yet — do it in Gameshelf → Settings → Steam Deck."
  elif [ $rc -eq 2 ]; then
    read -r -p "Steam needs to close for a moment to add Gameshelf to Game Mode. Close Steam now? [Y/n] " a || a=y
    if [ "${a:-y}" != "n" ] && [ "${a:-y}" != "N" ]; then
      steam -shutdown >/dev/null 2>&1; for i in $(seq 1 60); do pgrep -x steam >/dev/null || break; sleep 1; done
      "$HOME/.local/bin/gameshelf" deck-setup && (steam >/dev/null 2>&1 &)
    else
      echo "OK — you can add it later in Gameshelf → Settings → Steam Deck."
    fi
  fi
  set -e
  echo "In Game Mode you'll find Gameshelf under Library → Non-Steam."
fi

echo "Installed! Opening Gameshelf…"
echo "(It's also in your app menu. First launch finds your games right away; covers fill in over a few minutes.)"
"$HOME/.local/bin/gameshelf" >/dev/null 2>&1 &
