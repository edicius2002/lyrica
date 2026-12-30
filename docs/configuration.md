# Configuration and troubleshooting

Use a local `.env` file or set environment variables before launching Lyrica. Exported values take precedence. The [configuration template](../.env.example) contains optional settings. Keep credentials out of version control.

## Display

| Setting | Default | Effect |
| --- | --- | --- |
| `LYRICA_SIZE` | 1.0 | Scale the panel from 0.6 to 2.0 relative to display scaling. A saved size overrides this setting. |
| `LYRICA_OPACITY` | 0.90 | Set panel opacity from 0.6 to 1.0. |
| `LYRICA_SWEEP_FEATHER` | 12 | Set the width of the word highlight transition in pixels, from 4 to 60. |
| `LYRICA_BLOOM` | 1.0 | Set the glow duration as a multiple of word duration, from 0 to 3. |
| `LYRICA_GROWTH` | 0.14 | Set the maximum fractional increase in word size, from 0 to 0.35. |
| `LYRICA_VOICE_STEP` | 160 | Set the horizontal displacement of the first two vocal parts, from 0 to 240 design pixels. |
| `LYRICA_BEAM` | on | Enable the audio-reactive border. |
| `LYRICA_BEAM_INTENSITY` | 1.0 | Set the intensity of the border and halo, from 0.5 to 2.0. |

Bloom, growth, and voice separation accept `off` independently. Vocal separation depends on the timing source identifying the performers. Long lines use the available width. The border can be difficult to distinguish on light backgrounds. If rendering slows at large scales, reduce the scale or set `LYRICA_BEAM=off`.

<a id="chrome-companion"></a>

## Browser companion

On Windows, Lyrica reads the system media session. On macOS, install [media-control](https://github.com/ungive/media-control) and check that `media-control get` reports the playing browser. Firefox, Zen and Safari can use this path for the set clock and exact bundled listings when they publish media metadata.

For YouTube IDs, chapters and optional audio identification, use a Chromium browser with the required extension APIs (Chromium 116+).

1. In each playback profile open `brave://extensions`, `edge://extensions` or `chrome://extensions` and enable **Developer mode**.
2. Select **Load unpacked** and choose [browser/chrome](../browser/chrome). If already installed, reload Lyrica. In **Extension options**, select your browser if it masks its identity. This is especially useful for Vivaldi, Arc, Chromium and Brave with modified browser identification. The selection stays in the current profile.
3. Set `LYRICA_BROWSER_SOURCE=1` in Lyrica's `.env` file and restart the application.
4. Reload existing media tabs. After an extension update, reload the extension first.

The extension sends playback readings to `127.0.0.1:43829` on the same computer. The setting controls the desktop listener. Lyrica checks the browser family, credits and playback clock. Legacy reports belong to Chrome. Update both Lyrica and the extension for other browsers. Disable the extension to stop sending readings. Ambiguous readings and Instagram sessions omit the website label. An Instagram page title alone cannot identify a recording.

[Audio recognition for DJ sets](dj-sets.md#audio-recognition) requires separate activation. Standard website detection does not start audio capture.

## Artwork and video timing

Apple provides cover artwork without a personal API key. To enable additional Discogs searches, set `LYRICA_DISCOGS_TOKEN` to a [personal access token](https://www.discogs.com/settings/developers). DJ mode can also request matching artwork from Deezer.

When Windows identifies the YouTube or YouTube Music web application, `LYRICA_YOUTUBE_KEY` enables video lookup by title and duration through the YouTube Data API. For automatic introduction adjustment, Lyrica queries SponsorBlock with a four-character hash prefix and considers `music_offtopic` segments that start at zero. This option also enables YouTube description queries for DJ sets.

For a generic browser session, focus the panel and press `Enter` at the first line. A single offset can compensate for an introduction. Extended edits or changes in tempo may require additional timing information.

## Storage and startup

The default data directory is `%LOCALAPPDATA%\Lyrica` on Windows and `~/Lyrica` on macOS. Use `LYRICA_CACHE_DIR` to select another cache root. Keep each client's SQLite files on a local disk. For multiple devices, follow the [shared library guide](pi-library.md#connect-windows).

| Location | Contents |
| --- | --- |
| `cache` and `covers` | Local provider results and artwork |
| `settings.json` | Window position, size, and synchronization offsets |
| `dj` | [Tracklists and recognition history](dj-recognition.md#local-storage) |
| `lyrica.log` | Application diagnostics |

The packaged Windows executable supports **Start with Windows** in the notification area menu. It creates a per-user startup entry. This option is disabled for source installations. Select the notification area icon to toggle visibility or reopen the pinned shortcut to restore a hidden overlay.

## Troubleshooting

- **No overlay appears.** Start playback, check the notification area, and review `%LOCALAPPDATA%\Lyrica\lyrica.log`. The GUI launcher does not open a console.
- **The wrong player is selected.** Pause other audible players. If several sessions produce sound or the mixer provides insufficient evidence, Lyrica retains the selected playing session.
- **Only the track card appears.** After three seconds without synchronized lyrics, the overlay switches to its compact layout. Pending lookups continue during playback and while paused. A successful result reopens the panel at the current position.
- **A shortcut has no effect.** Check the log for registration errors and verify that another application has not reserved the same combination. Focus the overlay for timing adjustments.
