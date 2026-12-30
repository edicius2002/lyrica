# DJ track identification and data retention

[DJ mode](dj-sets.md) combines timed tracklists, optional audio recognition, and previously confirmed positions. Tracklist detection operates independently of audio capture.

## Tracklist selection

Local imports, playback chapters and bundled lists take priority. Lyrica checks them independently of public lookups. A valid chapter list can replace a pending search while a set is playing. A late response from the earlier search cannot overwrite those chapters.

The [YouTube Data API](https://developers.google.com/youtube/data/getting-started) is optional. Enable it in your Google Cloud project, restrict a personal API key to YouTube Data API v3 and set `LYRICA_YOUTUBE_KEY` in the desktop application's private `.env` file. Restart Lyrica. Keep the key out of the extension, repository and library database.

For an identified set, Lyrica uses the confirmed video ID directly. One `videos.list` request retrieves its title and description. If the description lacks three distinct credits, Lyrica can check up to two pages of 100 top-level [comments](https://developers.google.com/youtube/data/reference/rest/v3/commentThreads/list), ordered by relevance. Each candidate list must come from one comment on that video and contain at least three distinct credits lasting 30 seconds or more. Lyrica stops at the first page with a usable list. These steps use at most three [quota units](https://developers.google.com/youtube/data/determine_quota_cost) per uncached lookup. DJ lookups do not require a text search. Without a key, the companion and public tracklist services still work.

For videos of at least five minutes, Lyrica checks the title for DJ mixes, B2B performances, live sets, festivals and radio sessions. The browser companion also checks the current video's description for `#Set`, `#DJSet`, `#DJMix`, `#LiveSet` and `#FullSet`. It sends a yes/no signal for these tags alongside any timed entries. The description itself stays in the browser.

For videos of at least 20 minutes, matching channel names also count as evidence. These include Boiler Room, HÖR Berlin, Intercell, Awakenings, Hungry4, Cercle, Mixmag, Tomorrowland, Kiosk Radio, F2F DIGITAL TV and amebe. Automatic detection excludes titles associated with interviews, tutorials and podcasts. Without a title, channel or tag signal, chapter-based detection requires at least 15 minutes, three distinct artists, three distinct titles and three intervals of 30 seconds to 15 minutes.

Bundled examples include Boiler Room London, Malugi at Awakenings, MCR-T at Hungry4, and Six Sex with MCR-T in Ibiza. For a supported browser session without a video ID, an exact title and channel match with a duration within one second allows display and local adjustments. Seeking requires a confirmed ID. For other likely sets of at least 20 minutes, Lyrica can display a local clock without sending the title to tracklist providers.

For a likely set of at least 20 minutes with insufficient metadata, Lyrica can check the public YouTube page. It verifies the ID and duration before accepting data. The parser supports [explicit time ranges](https://www.youtube.com/watch?v=ihSEfhrt_Dg) and can infer title-first credits when the set artist consistently appears on the right.

If a set of at least 20 minutes still lacks a list, Lyrica checks WhatsTheID, SetDigger and public archives in parallel. Each service receives the connection IP address.

- [WhatsTheID MCP](https://whatstheid.com/developers/mcp) accepts the video ID. Lyrica requires the matching ID and duration and uses only verified identifications with exact timestamps.
- [SetDigger](https://www.setdigger.com/claude/) receives a lookup based on the verified public title. If the direct listing is missing, the MCP search can suggest up to three other pages. Only a timed listing bound to the exact video qualifies. Untimed preview tracks cannot establish a position.
- [tube.yt](https://tube.yt/about) receives the video ID. Lyrica checks both video URLs and the duration in the page metadata. The visible tracklist supplies the times, including unidentified transitions that the structured clips can omit.
- [FullDJSet](https://fulldjset.com/artists/cloudy/tracklists) is a fallback for missing or sparse archive lists. A name derived from the public YouTube title selects one artist page. Only the section with the exact video thumbnail ID and matching duration qualifies. Both archives allow a two-second difference for rounding. The client never requests the thumbnails or media.

The built-in MCP client makes read-only calls. It needs no AI subscription, model, paid scan or service login. Lyrica limits each provider to 10 calls per minute and 100 per hour per process. Multiple devices may share a provider's IP limit. A rate limit delays further calls to that provider. Shazam remains a separate manual action.

For [Intercell](https://www.youtube.com/watch?v=VTfAxGkQi0o), the [SetDigger listing](https://www.setdigger.com/setlists/funk-tribu-b2b-pegassi-at-intercell-klokgebouw-2025) identifies the exact video. Lyrica excludes related videos and requires three distinct credits from SetDigger. WhatsTheID supplies the primary timeline. SetDigger fills gaps first, followed by archive entries. Each supplement needs at least three distinct credits. Only entries starting in an open interval qualify. Their end times are clipped at the next known transition, and isolated public marks expire after three minutes.

Archive entries can come from listeners. Unknown tracks, doubtful edits marked with a question mark and contact links leave a gap. Artist credits from PlayedNext help distinguish the artist and title on [Cologne](https://playednext.com/mixes/583436-serafina-bootshaus-2025) and [ADE](https://playednext.com/mixes/583273-adrian-mills-amsterdam-dance-event-2024). The client does not contact PlayedNext or transfer timestamps across recordings. The two listings differ in length from the YouTube versions, and direct requests returned HTTP 429 during evaluation.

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
| `dj/listings.sqlite` | Public track intervals, YouTube titles and timed description lines for seven days. Completed searches without a list expire after six hours. A partial hit during an outage stays local for 15 minutes. Failed searches without results are retried on the next lookup. |
| `dj/<id>.sync.json` | Optional recording positions from audio indexing. Online recognition preserves imported lists and existing indexes. |
| `cache` and `covers` | Lyrics and artwork. |
| `settings.json` | Local offsets for individual appearances and video IDs tagged as sets with `Ctrl` + `M`. |

The recognition history contains metadata and timing evidence. Lyrica does not persist the captured audio or fingerprints. To remove the history for a video, close Lyrica and remove its `.heard.json` file. DJ history and per-occurrence offsets remain local when the [shared library](pi-library.md) is enabled.

## Private library cache

Update and restart the [library service](pi-library.md) on the Pi to enable sharing. The service creates its SQLite table on first use. The desktop reads and writes through authenticated `POST` and `PUT` requests to `/v1/dj-listings`. Older servers and offline connections fall back to local lookups. Each entry is scoped to a YouTube ID, rounded duration and lookup configuration. Reuse preserves the original expiry. Expired rows are ignored and removed during later writes.

The archive lookup uses separate cache keys so an older miss cannot hide a newly supported listing. A client with a cached miss can pick up a positive result from another device. Between competing writes, the library keeps the list with more named intervals and breaks ties by expiry. A 404 response containing `unknown route` means the service needs an upgrade. A 404 containing `not cached` means the route works and that recording has no entry yet.

Only public artist names, titles and time intervals accompany the cache key and expiry. Raw comments, YouTube descriptions, keys, manual imports, tags, offsets, audio and fingerprints stay out of the shared DJ cache. Only use trusted devices with the private library token.

During playback, the first eligible public list can supply a preview while the remaining providers finish. The current credit stays in place until its interval ends. Subsequent tracks use the merged list. After local validation, the desktop queues public cache writes in the background. Only the newest pending write is retained when another write is already running.

## Controls

| Setting or action | Effect |
| --- | --- |
| `LYRICA_DJ_PUBLIC_LISTS=0` | Disable public page lookups, MCP and DJ library sharing. A separately configured YouTube Data API key remains independent. |
| `LYRICA_DJ_ARCHIVES=0` | Skip tube.yt and FullDJSet and use the original public cache profile. |
| `LYRICA_DJ_COMMENTS=0` | Skip comment queries while retaining YouTube metadata lookup. |
| `LYRICA_DJ_MCP=0` | Use the original public listing pages without MCP. |
| `LYRICA_DJ_SHARED_CACHE=0` | Keep public DJ listings local even when the library is configured. |
| `LYRICA_DJ_HISTORY=0` | Disable recognition history reads and writes. |
| `LYRICA_DJ_SETS=0` | Disable desktop DJ mode. |
| Select the active Chrome extension again | Stop audio recognition for the selected video. |
