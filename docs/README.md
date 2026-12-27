# Lyrica documentation

## Installation and operation

| Guide | Scope |
| --- | --- |
| [Installation and controls](../README.md) | System requirements, installation, shortcuts, and packaging |
| [Configuration](configuration.md) | Display settings, browser integration, storage, and troubleshooting |
| [YouTube DJ sets](dj-sets.md) | Tracklists, recognition, lyric timing, and offline indexing |
| [DJ display states](dj-display.md) | Track transitions, source labels, and the local demonstration |
| [DJ recognition and retention](dj-recognition.md) | Network requests, local history, and opt-out settings |
| [Raspberry Pi library](pi-library.md) | Deployment, Tailscale HTTPS, SSH connectivity, offline operation, and backups |

## Architecture

The playback reader produces a snapshot of the selected media session. The application binds lookups and seeks to that session. Providers validate recording identity, rank lyric results, and cache reusable data. The overlay renders the selected recording against the playback clock.

| Component | Responsibility |
| --- | --- |
| [Sessions](../src/lyrica/sessions) | Platform-specific media sessions and playback metadata |
| [Chrome companion](../browser/chrome) and [desktop listener](../src/lyrica/browser_source.py) | Website attribution, external identifiers, and optional recognition |
| [Providers](../src/lyrica/providers) | Recording validation, lyric retrieval, ranking, and caching |
| [Lyrics](../src/lyrica/lyrics.py) and [TTML](../src/lyrica/ttml.py) | Line timing, individual words, vocal roles, and backing parts |
| [DJ playback](../src/lyrica/dj.py) and [catalog](../src/lyrica/dj_catalog.py) | Video timelines, track evidence, recording positions, and preloading |
| [Overlay](../src/lyrica/app.py) and [window management](../src/lyrica/chrome) | Presentation, timing, scaling, controls, and compositing |
| [Library](../src/lyrica/library) | Client synchronization, storage, service requests, and migration |

See the [recording identity contract](song-identity-sessions-cache.md), [rendering reference](rendering.md), and [visual baselines](visual-baselines/README.md).

## Performance checks

Run `python research/latency.py "%LOCALAPPDATA%\Lyrica\lyrica.log"` in Command Prompt to summarize the current desktop log. In PowerShell use `python research/latency.py "$env:LOCALAPPDATA\Lyrica\lyrica.log"`. On the Pi, pipe `journalctl --user -u lyrica-library -o cat` to `python3 research/latency.py` from the source checkout.

The report groups desktop times by source, delivery path and stage. The clock starts at desktop detection. The card and first visible lyric are separate events. Provider attempts are grouped by duration band and outcome. Late provider responses may outlive the shared deadline. The report omits track identifiers and only processes local input.

## Engineering records

These documents describe the assumptions and results of individual studies. For current application behavior, consult the operational guides above.

- [Implementation history and decision log](IMPLEMENTATION_PLAN.md)
- [Session and cache plan](superpowers/plans/2026-09-07-song-identity-sessions-cache.md)
- [Artist normalization design](superpowers/specs/2026-09-12-artist-normalization-design.md) and [implementation record](superpowers/plans/2026-09-12-artist-normalization.md)
- [Shared library design](superpowers/plans/2026-12-01-raspberry-pi-library.md)
- [Private HTTPS rollout and recovery checks](superpowers/plans/2026-12-23-pi-tailscale.md)
- [Provider evaluation](../research/VIABILITY.md) and [artist channel conventions](../research/ARTIST_CHANNEL_SUFFIXES.md)
- [Browser session measurements](../research/BROWSER_SESSIONS.md), [Chrome attribution](../research/CHROME_PLAYBACK_SOURCE.md), and [Spotify identity](../research/SPOTIFY_TRACK_IDENTITY.md)
- [DJ synchronization experiments](../research/dj_eval/README.md) and [recorded-video evaluation](../research/dj_eval/REAL.md)
