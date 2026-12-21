# wave

Light YouTube Music player (WebKitGTK on Linux, Edge WebView2 on Windows), with MPRIS / tray, downloads, audio mixer, listening stats, synced lyrics (lrclib + optional local Whisper sync), and Discord rich presence.

## Install

### Windows (10 / 11)

Open PowerShell and run:

```powershell
irm https://raw.githubusercontent.com/rippelz/wave/main/install.ps1 | iex
```

Or from a cloned repo:

```powershell
.\install.ps1
```

`install.ps1` automatically installs any missing tools via `winget` (Python, `mpv`, `ffmpeg`, `deno`, Edge WebView2 if needed), creates a lightweight venv (`ytmusicapi`, `pywebview`, `yt-dlp`), and sets up a Start Menu & Desktop shortcut plus the `wave` command.

### Linux (Arch)

```sh
sudo pacman -S --needed python-gobject webkit2gtk-4.1 mpv yt-dlp nodejs
./install.sh
```

`install.sh` creates a venv (with system site-packages for PyGObject), installs `ytmusicapi`, and sets up `~/.local/bin/wave`, a desktop entry and the icon.

Login/session data lives in `~/.config/wave` (Linux) or `%APPDATA%\wave` (Windows) and is never stored in the repo.

## Features

- **Account sign-in**: Sign in with Google, import cookies from Firefox- or Chromium-based browsers, and switch between multiple/brand accounts.
- **Audio mixer**: Live speed, pitch, bass, treble, reverb, stereo width, muffle, 8D audio, normalization, presets, and exporting mixed tracks locally.
- **Offline downloads**: Download tracks with metadata and cover art for instant local playback.
- **Synced lyrics**: Automatic lrclib lookup, manual tap-to-sync, and optional local Whisper alignment/generation (`faster-whisper`).
- **Listening stats**: Play counts, streaks, 14-day activity chart, and top artists/albums/tracks.
- **Compact player**: Press **Ctrl+M** (or use the menu / **Compact** button) to switch between the full library window and the compact mini player with fold-out Library, Search, Queue, Lyrics, and Mixer panes plus always-on-top pinning.
