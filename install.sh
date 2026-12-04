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
install -m 755 "$here/gameshelf.py" "$app/gameshelf.py"
install -m 644 "$here/ui.html" "$app/ui.html"
install -m 644 "$here/phone.html" "$app/phone.html"
install -m 644 "$here/gameshelf.svg" ~/.local/share/icons/hicolor/scalable/apps/gameshelf.svg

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

echo "Installed! Opening Gameshelf…"
echo "(It's also in your app menu. First launch finds your games right away; covers fill in over a few minutes.)"
"$HOME/.local/bin/gameshelf" >/dev/null 2>&1 &
