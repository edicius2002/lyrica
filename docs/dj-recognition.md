# DJ track identification and data retention

[DJ mode](dj-sets.md) combines timed tracklists, optional audio recognition, and previously confirmed positions. Tracklist detection operates independently of audio capture.

## Tracklist selection

Lyrica considers local imports, playback chapters, bundled lists, and timestamped descriptions. The Chrome companion reads chapter data and timed description entries for the current video. The optional YouTube Data API integration can retrieve descriptions separately.

For videos of at least five minutes, Lyrica checks the title for DJ mixes, B2B performances, live sets, festivals and radio sessions. The Chrome companion also checks the current video's description for `#Set`, `#DJSet`, `#DJMix`, `#LiveSet` and `#FullSet`. It sends a yes/no signal for these tags alongside any timed entries. The description itself stays in Chrome.

For videos of at least 20 minutes, matching channel names also count as evidence. These include Boiler Room, HÖR Berlin, Intercell, Awakenings, Hungry4, Cercle, Mixmag, Tomorrowland, Kiosk Radio, F2F DIGITAL TV and amebe. Automatic detection excludes titles associated with interviews, tutorials and podcasts. Without a title, channel or tag signal, chapter-based detection requires at least 15 minutes, three distinct artists, three distinct titles and three intervals of 30 seconds to 15 minutes.

Bundled examples include Boiler Room London, Malugi at Awakenings, MCR-T at Hungry4, and Six Sex with MCR-T in Ibiza. For a known Chrome session without a video ID, an exact title and channel match with a duration within one second allows display and local adjustments. Seeking requires a confirmed ID.

For a likely set of at least 20 minutes with insufficient metadata, Lyrica can check the public YouTube page. It verifies the ID and duration before accepting data. The parser supports [explicit time ranges](https://www.youtube.com/watch?v=ihSEfhrt_Dg) and can infer title-first credits when the set artist consistently appears on the right.

If the available listing remains insufficient, Lyrica can query [WhatsTheID](https://whatstheid.com/) with the video ID and [SetDigger](https://www.setdigger.com/) with the verified public title in parallel. Each service receives the connection IP address. Without a verified title, only an existing local SetDigger entry is eligible.

For [Intercell](https://www.youtube.com/watch?v=VTfAxGkQi0o), the [SetDigger listing](https://www.setdigger.com/setlists/funk-tribu-b2b-pegassi-at-intercell-klokgebouw-2025) identifies the exact video. Lyrica excludes related videos and requires three distinct credits from SetDigger. The more complete list supplies the timeline. The other source can fill gaps with entries that start inside them. Isolated supplementary marks expire after three minutes.

The [Ibiza set](https://www.youtube.com/watch?v=a4beS2iGv_E) includes eight bundled credits from [MixMachina](https://www.mixmachina.com/set/six-sex-and-mcr-t-boiler-room-ibiza-live-from-earth-a4beS2iGv_E/). A direct request returned HTTP 429 during evaluation. Lyrica does not automate queries to that site.

## Recognition sequence

1. The user activates recognition for one YouTube video. Chrome processes ten-second windows and submits fingerprints to Shazam. Only one recognition request runs at a time. Sampling can continue while a request is pending.
2. A provisional result can initiate artwork and lyric lookups. Configured providers may receive the tentative artist and title. The candidate remains separate from the displayed track and saved history.
3. Two compatible results must agree on artist, title, and progression through the recording. The pair relates video time to recording time. A new confirmation takes precedence over a saved position.
4. Returning to a confirmed interval displays **Saved match**. Without a list or previous evidence, the application cannot anticipate an upcoming track.

## Local storage

The default root is `%LOCALAPPDATA%\Lyrica`. Use `LYRICA_CACHE_DIR` to configure a different cache root.

| File or directory | Content and retention |
| --- | --- |
| `dj/<id>.heard.json` | Up to 384 confirmed pairs, track credits, video duration, and save time. Entries older than 30 days are ignored. |
| `dj/<id>.setdigger.json` | Public listing reusable for seven days for the same video ID and duration. |
| `dj/<id>.sync.json` | Optional recording positions from audio indexing. Online recognition preserves imported lists and existing indexes. |
| `cache` and `covers` | Lyrics and artwork. |
| `settings.json` | Local offsets for individual appearances and video IDs tagged as sets with `Ctrl` + `M`. |

The recognition history contains metadata and timing evidence. Lyrica does not persist the captured audio or fingerprints. To remove the history for a video, close Lyrica and remove its `.heard.json` file. DJ history and per-occurrence offsets remain local when the [shared library](pi-library.md) is enabled.

## Controls

| Setting or action | Effect |
| --- | --- |
| `LYRICA_DJ_PUBLIC_LISTS=0` | Disable public page lookups. A separately configured YouTube Data API key remains independent. |
| `LYRICA_DJ_HISTORY=0` | Disable recognition history reads and writes. |
| `LYRICA_DJ_SETS=0` | Disable desktop DJ mode. |
| Select the active Chrome extension again | Stop audio recognition for the selected video. |
