# Changelog

This file summarizes user-visible changes. See the [implementation history](docs/IMPLEMENTATION_PLAN.md) for design decisions and measurements.

## 0.3.0 - 2026-12-27

- Start the private HTTPS connection while the desktop initializes. Offline playback can read the local cache during verification.
- Show available lyrics before a new cover arrives. Reuse matching covers and compress eligible library responses. Existing 0.2.9 clients and servers remain compatible.
- Read cached lyrics and timing corrections together. Give recently replayed tracks priority when the desktop cache reaches its limit.
- Add a Tailscale path diagnostic for the private library.

## 0.2.9 - 2026-12-26

- Reduce round trips to the private library. A search can return its first asset or final result on the original request, with a one-second wait limit. Older clients and servers still work.
- Account for network time when scheduling early follow-up requests.
- Measure the first visible lyric in a private Windows desktop with `research/benchmark_display.py`.

## 0.2.8 - 2026-12-26

### Performance and reliability

- Connect to a private library over Tailscale HTTPS and reuse verified connections. SSH forwarding remains supported.
- Share one wait budget across lyric candidates and return available results while optional video cuts are pending.
- Keep the overlay responsive during seeks and slow media requests. Interpolate the playback clock at the speed reported by the player.
- Prioritize local DJ chapters, retry incomplete searches and deliver recognition results sooner after a missed match.
- Measure time to the track card and lyrics with the local latency report in `research/latency.py`.

### Added

- Identify tracks within YouTube DJ sets using timed lists, optional audio fingerprints, and saved confirmations. Display recording artwork, lyric availability, and per-occurrence timing corrections.
- Add a Chrome companion for website attribution and optional recognition on the selected YouTube video.
- Support a private Raspberry Pi library for lyrics, artwork, and source-specific offsets. The Windows SSH tunnel can try a Tailscale host before the original address.
- Document provider requests, recognition controls, data retention, and troubleshooting.

### Changed

- Standardize desktop and extension messages, documentation, diagnostics, and contribution templates in English.
- Validate artist aliases, recording editions, and provider responses before applying lyrics or artwork.
- Collapse the lyric panel after three seconds without synchronized content, including during pauses. Restore late results at the current playback position.
- Consolidate the reactive border into a single effect. Preserve the artwork palette at high output levels and vary color across the border profile.
- Render the outer glow behind the panel, reduce corner intensity, and update all edges together after a resize.
- Bound the combined border cache at 48 MiB and update visual baselines with artwork-derived palettes.

## 0.2.7 — 2026-08-18

- Correct window placement on monitors with negative desktop coordinates.
- Resize from the current window position and preserve monitor bounds.
- Avoid synchronous Tk updates during animated resizing once the window handle is available.

## 0.2.6 — 2026-08-18

- Limit the blurred-glyph cache to 2,400 images to prevent bitmap allocation failures.
- Prevent duplicate overlay instances and remove the notification area icon during shutdown.

## 0.2.5 — 2026-08-10

- Synchronize glyph size and halo position during word growth.
- Schedule halo preparation independently and restore expanded glyphs when lines reappear.

## 0.2.4 — 2026-08-10

- Hide fully faded lines and preserve the stacking order of the track card and active lyrics.

## 0.2.3 — 2026-08-10

- Apply halo color after blurring the alpha mask to improve edge rendering.

## 0.2.2 — 2026-08-10

- Reserve space for backing vocals and visual effects in row spacing, wrapping, and panel height.
- Anchor supporting parts to the corresponding lower corner and keep transitions within the canvas.

## 0.2.1 — 2026-08-10

- Maintain word spacing and growth alignment during line movement.
- Adjust supporting vocal positions, transitions, and optical margins.

## 0.2.0 — 2026-08-10

- Add independent word growth, responsive TTML vocal lanes, and alternate searches for vocal timing.
- Improve reactive border contrast and introduce automated visual checks with synthetic baselines.

## 0.1.0

- Introduce the synchronized desktop lyrics overlay.

[Detailed historical change notes](https://github.com/edicius2002/lyrica/blob/7a80cf797ad1e671be32d7b8e63c35765b4cfff6/CHANGELOG.md)
