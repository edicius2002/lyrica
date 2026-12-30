# YouTube DJ sets

Lyrica displays the current track above the set title and video clock. The panel expands for synchronized lyrics and returns to a compact card when the next track has no timing data. The video remains the playback session throughout the set.

## Getting started

1. Set up the [browser companion](configuration.md#browser-companion) on Windows or macOS for video IDs and chapters.
2. Play a YouTube set at normal speed in one audible tab. Expand the description if YouTube has truncated the tracklist.
3. Check the source label on the card. Lyrica can identify a track from a list without capturing audio. For missing or uncertain entries, [enable audio recognition](#audio-recognition) for that video.

If Lyrica misses a set, focus the panel while the YouTube video is playing and press `Ctrl` + `M`. Lyrica remembers the video ID locally. Press the same shortcut to remove the tag and restore automatic detection. The shortcut requires a confirmed video ID and leaves audio capture off unless you have already enabled it.

The DJ card stays visible even when the tracklist search finds nothing. If the browser briefly loses the ID during a pause or seek, the same playback session can keep its card. The retained display alone cannot authorize seeking, tagging or pasting a list.

For an example, open [Boiler Room London at 1:04:24](https://www.youtube.com/watch?v=j6QqIbRPQ34&t=3864s). The bundled [MixMachina listing](https://www.mixmachina.com/set/marlon-hoffstadt-b2b-malugi-boiler-room-london-club-heart-br-j6QqIbRPQ34/) places *Reparations* by Yak between 1:04:20 and 1:09:10. Published timestamps can vary.

For a local demonstration, focus Lyrica and press `Ctrl` + `D`. The 22-second sequence shows a search, a tracklist match, and a fictional track with synchronized lyrics. Press the shortcut again to exit early. The demonstration leaves playback and saved offsets unchanged. With Lyrica closed, run `Lyrica.exe --demo-dj` for the same sequence.

## Reading the card

**DJ set · No video ID** appears when a browser reports a likely set of at least 20 minutes. The panel displays its title and clock. A confirmed video ID enables tracklist lookup and editing.

| Label | Interpretation |
| --- | --- |
| From tracklist | A published or imported timestamp identifies the probable track. |
| Tracklist · Verifying | The listed track remains visible while Lyrica checks an audio candidate. |
| Audio confirmed | Two compatible audio matches identify the recording. |
| Saved match | A previous confirmation covers the current interval. |
| Unidentified | The current interval has no reliable track credit. |
| DJ set · No tracklist | Lyrica recognized a set but could not obtain a usable listing. |

Lyrica prepares lyrics for the current track and the next two entries. It prepares the current and next available covers independently. When available, the recording's album and duration guide the lyric search. The length of a segment in a mix can differ from the release duration. The cover search checks the artist and edition. If the primary catalog lacks a match, Lyrica can query Deezer by artist and title and prefers the single. A music note indicates that no cover could be verified.

**Finding lyrics...** indicates a pending search. **Untimed lyrics** indicates text without synchronized lines. **Lyrics unavailable** means the providers returned no compatible lyrics. **Instrumental** requires an explicit flag on an exact match.

## Audio recognition

Select **Extensions → Lyrica** during playback. Activation applies only to the selected video. Select the extension again to stop. Closing or reloading the tab, switching videos, or starting recognition in another tab also stops the session.

| Extension badge | Status |
| --- | --- |
| DJ | Recognition is active. |
| OK | A track has been confirmed. |
| ! | Recognition encountered an error. Hover over the icon for details. |
| ? | Open a supported YouTube video before activating recognition. |

The extension processes ten-second windows of tab audio in memory. The extension uses shazamio-core to generate fingerprints locally and sends them to an unofficial Shazam endpoint. The service receives a fingerprint, duration, timestamp, and connection IP address. It can identify the recording. The extension does not capture microphone input or send raw audio to Shazam.

When the first two windows agree, identification typically requires about 20–30 seconds. Cuts, loops, tempo changes, and endpoint availability can affect recognition. Without a match, the panel can continue to display a listed track. See [recognition and storage](dj-recognition.md) for provider requests, retention periods, and opt-out settings.

## Synchronization and seeking

Focus Lyrica to adjust a track with synchronized lyrics. Press `+` or `-` on the main keyboard or numeric keypad for 0.25-second increments. Hold `Ctrl` with the main keyboard keys for one-second increments. The lower-right corner shows the signed offset to two decimal places. You can advance or delay lyrics by more than 30 seconds. Returning to zero removes the correction.

Lyrica stores each occurrence separately by video and start position. When lyrics are unavailable, untimed, or loading, the offset remains hidden and cannot be changed. A previous correction remains intact.

Press `Enter` to align the first line with the current position. Selecting a line converts its timestamp to video time. Lyrica rejects destinations outside the current occurrence and selects the closest valid position in a loop. Without timing evidence, it assumes normal speed and a recording start at the listed timestamp. A DJ may introduce a track partway through the recording.

## Manual tracklists

Copy a timed list and press `Ctrl` + `V` with the overlay focused on an identified video. Lyrica reads the clipboard on that command and keeps the pasted list in memory.

For a list you have permission to copy from a site such as 1001Tracklists or MixMachina, you can also paste tab-separated columns in the order time, artist, title. A leading track number and a trailing label are optional. Each row needs its own start time. Lyrica does not need a login or an automated request to that site.

For reuse, save a UTF-8 file at `%LOCALAPPDATA%\Lyrica\dj\VIDEO_ID.txt`. Replace `VIDEO_ID` with the eleven characters after `watch?v=`. If `LYRICA_CACHE_DIR` is set, use its `dj` subdirectory. A single-file `VIDEO_ID.cue` with `PERFORMER`, `TITLE`, and `INDEX 01` for each track is also supported.

```text
0:00 North - Tide (Club Mix) [Label]
03:15 Coast - Mist
06:00 ID - ID
08:45 North - Tide (Club Mix)
```

Unknown intervals clear the previous lyrics. The parser accepts hour fields, track numbers, and bracketed timestamps. It treats a final bracketed field as a label unless it identifies an edition. Local files take priority over generated indexes and remote metadata. Reopen the video after editing a file.

## Optional audio indexing

Use an authorized copy of the set with the same timeline as the video. Run these commands from a source checkout with the project dependencies installed. The indexer reads local files. It does not download videos or capture system or microphone audio.

```powershell
$env:PYTHONPATH = "src"
python -m lyrica.dj_index VIDEO_ID .\set.wav --references .\references
```

Provide 16-bit mono or stereo PCM WAV files. Name each reference `Artist - Title.wav`. Use a small collection containing the actual editions in the set. The indexer reads up to 15 minutes per reference and compares both halves of an eight-second window every four seconds. Two consecutive compatible results establish an interval in `VIDEO_ID.sync.json`. Interpolation accounts for tempo changes. Abrupt discontinuities reset the mapping. A local list can use index points where the credit and interval agree.

Short clips, mashups, and repeated patterns can produce gaps or incorrect positions. The [recorded-video evaluation](../research/dj_eval/REAL.md) used references extracted from the same audio. Its results do not establish accuracy against independent commercial recordings.

### AudD

**This option uploads audio and may incur charges.** Use it only with permission to share the excerpts with [AudD](https://docs.audd.io/). Set `LYRICA_AUDD_TOKEN` and specify a request limit. This example allows up to ten requests from the beginning of the file.

```powershell
python -m lyrica.dj_index VIDEO_ID .\set.wav --audd-limit 10
```

Each request contains eight seconds of mono audio with a four-second overlap. Lyrica interprets the reported position as an estimate of the sample end with one-second resolution. Verify the edition and adjust the offset as needed. Normal playback and local reference indexing do not invoke AudD. Both indexing methods replace an earlier index only after a confirmed match.

### Local word alignment

Install the optional dependency and provide a previously downloaded faster-whisper model.

```powershell
python -m pip install ".[dj-words]"
python -m lyrica.dj_index VIDEO_ID .\set.wav --model .\model
```

Alternatively, supply `VIDEO_ID.words.json` as an array of pairs such as `[[12.5, "light"], [13.1, "returns"]]`. Lyrica compares unique word sequences with word-timed lyrics for an identified recording. It rejects ambiguous sequences and retains acoustic timing when the evidence conflicts. Accuracy depends on transcription quality and the recording edition.
