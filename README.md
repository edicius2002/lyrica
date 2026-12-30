# Lyrica

[![CI](https://github.com/edicius2002/lyrica/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/edicius2002/lyrica/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)

Lyrica displays synchronized lyrics in a floating, always-on-top window. It follows Spotify and browser playback, highlights individual words when timing data is available, and displays the current track within supported YouTube DJ sets.

[Installation](#installation) · [Controls](#controls) · [Configuration](docs/configuration.md) · [DJ sets](docs/dj-sets.md) · [Shared library](docs/pi-library.md) · [Changelog](CHANGELOG.md)

## Features

- **Playback detection.** Lyrica reads Windows media sessions for Spotify, YouTube, YouTube Music, and SoundCloud. When several players are active, it uses audio levels to select the audible session.
- **Synchronized lyrics.** Lyrica compares provider results against recording metadata. It supports line and word timing, multiple vocal parts, and manual synchronization offsets.
- **Adaptive display.** Album artwork informs the color palette. A compact track card remains visible when synchronized lyrics are unavailable.
- **DJ sets.** Timed tracklists identify individual tracks. Optional audio recognition in compatible Chromium browsers can confirm a recording and its playback position.
- **Local storage.** The application caches lyrics and artwork on the device. An optional private library can share recording data across computers.

## Installation

Use Windows 10 or 11 with Python 3.11 or later, Tk, and Git. Run the following commands in PowerShell.

```powershell
git clone https://github.com/edicius2002/lyrica.git
Set-Location lyrica
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\lyrica.exe
```

Select an installed Python version if it differs from 3.11. Start playback in Spotify, Chrome, or Edge. The overlay appears near the bottom of the display. The notification area icon controls visibility.

Windows is the primary desktop platform. On macOS, use Python 3.11+ with Tk and install [media-control](https://github.com/ungive/media-control). From the repository root, run the following commands in Terminal. Live playback on macOS remains unverified.

```sh
brew install media-control
python3 -m venv .venv
.venv/bin/python -m pip install .
LYRICA_BROWSER_SOURCE=1 .venv/bin/lyrica
```

Brave and other supported browsers can display long DJ sets from system metadata alone. For video identification and chapter delivery, load the [browser companion](docs/configuration.md#browser-companion).

## Controls

| Action | Control |
| --- | --- |
| Move the overlay | Drag the panel |
| Seek to a synchronized line when supported | Select the line |
| Adjust lyric timing by 0.25 seconds | `+` or `-` |
| Adjust lyric timing by one second | `Ctrl` + `+` or `Ctrl` + `-` |
| Align the first line with the current position | `Enter` |
| Show or hide the overlay | `Ctrl` + `Alt` + `K` |
| Increase or decrease the display size | `Ctrl` + `Alt` + `+` or `Ctrl` + `Alt` + `-` |
| Restore the default size | `Ctrl` + `Alt` + `0` |
| Exit | `Esc`, right-click the panel, or press `Ctrl` + `Alt` + `Q` |

On Windows, the shortcuts that use `Ctrl` + `Alt` are global. Focus the overlay to use the other keyboard controls. Lyrica saves the window position, scale, and timing adjustments between sessions.

## Optional integrations

| Integration | Purpose | Setup |
| --- | --- | --- |
| Browser companion | Identify the active website and relay YouTube chapters | [Browser configuration](docs/configuration.md#browser-companion) |
| DJ mode | Display track changes, artwork, and synchronized lyrics within a set | [DJ set guide](docs/dj-sets.md) |
| Raspberry Pi library | Share lyrics, artwork, and source-specific offsets over a private connection | [Library deployment](docs/pi-library.md) |

## Configuration and privacy

Copy [.env.example](.env.example) to `.env` to customize the application. Environment variables take precedence. Restart Lyrica after changing settings.

Lyrics and artwork providers may receive artist names, track titles, and recording metadata. For eligible DJ sets, public tracklist services may receive a YouTube video ID or title. Audio recognition requires a manual action in the extension for the selected video. The extension calculates fingerprints locally and sends them to Shazam. The extension does not access the microphone.

See [configuration and troubleshooting](docs/configuration.md) and [DJ lookups and data retention](docs/dj-recognition.md) for storage locations, network requests, and opt-out settings.

## Development

From the repository root, activate the virtual environment created during installation. The extension tests also require Node.js.

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
ruff check .
python -m pytest -q
node --test browser/chrome/tests/companion.test.mjs browser/chrome/tests/recognition.test.mjs
```

To build a standalone Windows executable, run `pyinstaller lyrica.spec`. The output is `dist\Lyrica.exe`. The executable includes Python and the application dependencies. Supply credentials separately through environment variables or a local `.env` file beside the executable.

Run `dist\Lyrica.exe --check-package` to check the packaged resources, playback
clocks and a temporary SQLite store. A zero exit code indicates success. This
check skips the overlay, single-instance notification, media controls and network.

See the [documentation index](docs/README.md) for architecture, integration contracts, and evaluation reports.

## License

Lyrica is distributed under the [GNU General Public License, version 3 or later](LICENSE). The browser companion includes [shazamio-core](browser/chrome/vendor/shazamio-core/README.md) under its own license.
