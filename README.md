# wave

Light YouTube Music player (GTK + WebKit), with MPRIS, tray, downloads, audio mixer, listening stats, synced lyrics (lrclib + optional local Whisper sync), Discord rich presence, and a toggleable Moonglass desktop theme.

## Install (Arch)

```sh
sudo pacman -S --needed python-gobject webkit2gtk-4.1 mpv yt-dlp nodejs
./install.sh
```

`install.sh` creates a venv (with system site-packages for PyGObject), installs `ytmusicapi`, and sets up `~/.local/bin/wave`, a desktop entry and the icon.

Login/session data lives in `~/.config/wave` and is never stored in the repo.

## Features

- **Account sign-in**: Sign in with Google, import cookies from Firefox- or Chromium-based browsers, and switch between multiple/brand accounts.
- **Audio mixer**: Live speed, pitch, bass, treble, reverb, stereo width, muffle, 8D audio, normalization, presets, and exporting mixed tracks locally.
- **Offline downloads**: Download tracks with metadata and cover art for instant local playback.
- **Synced lyrics**: Automatic lrclib lookup, manual tap-to-sync, and optional local Whisper alignment/generation (`faster-whisper`).
- **Listening stats**: Play counts, streaks, 14-day activity chart, and top artists/albums/tracks.
- **Compact player**: Press **Ctrl+M** (or use the menu / **Compact** button) to switch between the full library window and the compact mini player with fold-out Library, Search, Queue, Lyrics, and Mixer panes plus always-on-top pinning.

## Moonglass theme

Open **Settings → Theme** and toggle **Moonglass theme** on or off at any time.

When enabled, wave switches to the Aero-inspired Moonglass Dusk player shell
with a desktop toolbar, breadcrumbs, library tree, **Songs / Artists / Albums /
Playlists** views, Selawik font, and installed MoonglassAero desktop icons when
available (with system fonts and built-in icons as fallbacks). Window
decorations, translucency, and always-on-top behavior depend on the desktop
compositor. Custom `user.css` still loads last.
