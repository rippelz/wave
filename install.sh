#!/usr/bin/env bash
# Install wave for the current user: venv, launcher, desktop entry, icon.
# System deps (Arch): python-gobject webkit2gtk-4.1 mpv yt-dlp (node optional)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 -m venv --system-site-packages "$HERE/.venv"
"$HERE/.venv/bin/pip" install -q -r "$HERE/requirements.txt"

mkdir -p ~/.local/bin ~/.local/share/applications \
  ~/.local/share/icons/hicolor/scalable/apps ~/.local/share/icons/hicolor/256x256/apps
cat > ~/.local/bin/wave <<LAUNCH
#!/usr/bin/env bash
# wave: light YouTube music client ($HERE)
unset APPDIR APPIMAGE ARGV0 OWD
case ":\$PATH:" in *":\$HOME/.local/bin:"*) ;; *) export PATH="\$HOME/.local/bin:\$PATH" ;; esac
# one instance: raise the running one
if busctl --user status org.mpris.MediaPlayer2.wave >/dev/null 2>&1; then
  exec busctl --user call org.mpris.MediaPlayer2.wave /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2 Raise
fi
exec "$HERE/.venv/bin/python" "$HERE/wave.py" "\$@"
LAUNCH
chmod +x ~/.local/bin/wave
cp "$HERE/icon.svg" ~/.local/share/icons/hicolor/scalable/apps/wave.svg
cp "$HERE/icon.png" ~/.local/share/icons/hicolor/256x256/apps/wave.png
cat > ~/.local/share/applications/wave.desktop <<DESK
[Desktop Entry]
Name=wave
Comment=Light YouTube music player
Exec=$HOME/.local/bin/wave
Icon=wave
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Player;
StartupWMClass=wave
DESK
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache -q -f -t ~/.local/share/icons/hicolor 2>/dev/null || true
echo "wave installed: run 'wave' or launch it from your app menu."
