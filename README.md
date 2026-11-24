# wave

Light YouTube Music player (GTK + WebKit), with MPRIS, tray, synced lyrics (lrclib) and Discord rich presence.

## Install (Arch)

```sh
sudo pacman -S --needed python-gobject webkit2gtk-4.1 mpv yt-dlp nodejs
./install.sh
```

`install.sh` creates a venv (with system site-packages for PyGObject), installs `ytmusicapi`, and sets up `~/.local/bin/wave`, a desktop entry and the icon.

Login/session data lives in `~/.config/wave` and is never stored in the repo.
