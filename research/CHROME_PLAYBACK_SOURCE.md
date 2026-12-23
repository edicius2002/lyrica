# Identifying the playback website in Chrome

Windows can report `chrome.exe` and media metadata without identifying a website. Title formatting is insufficient because the same player can publish channel credits, artist names, or combined titles. This report records integration experiments. See [Chrome companion setup](../docs/configuration.md#chrome-companion) for the supported configuration.

## Integration options

| Option | Evidence and constraints |
| --- | --- |
| Web Scrobbler 3.24.0 | A local webhook received connector labels, tab identity, playback events, and video identifiers. Duplicate starts and transitional metadata require validation. |
| WebNowPlaying 3.1.0 | Protocol v3 supplied site, author, title, position, and distinct player identifiers. No general video ID field was established. |
| Manual tab selection | A user gesture and temporary tab access identify the selected page. Background playback requires a new selection when the source changes. |
| Automatic companion | Restricted site permissions and content scripts can correlate audible tabs with Windows readings. Chrome's audible indicator can persist after playback stops or a tab is muted. |
| Native messaging | A registered Windows host and extension permission provide an alternative to a loopback listener. |

Correlate playback state, normalized credits, duration, and position. Retain a generic browser identity when the evidence supports more than one candidate. Require a confirmed video ID before applying video-specific timing. Discard prior associations at track changes and during receiver outages.

## Test conditions

Temporary profiles isolated the experiments from normal browsing. A local HTTP receiver collected Web Scrobbler events. A separate test receiver implemented WebNowPlaying protocol v3. Controlled pages supplied identical metadata and distinct IDs. The tests compared page clocks, the Windows session reader, and extension observations. A diagnostic profile also permitted independent checks of page state.

- **Web Scrobbler.** With all YouTube categories and forced recognition enabled, *Never Gonna Give You Up* produced two `nowplaying` events, one pause, and one resume for the same tab and ID `dQw4w9WgXcQ`. Two controlled pages with identical credits produced distinct tab and video IDs. The first headless run did not play the public YouTube Music page.
- **WebNowPlaying.** A public Google for Developers video supplied a title, author, and advancing position. Two YouTube tabs had separate player identifiers. One cover URL contained the video ID. A duration discrepancy with one video element remained unexplained. The Windows session reported `chrome.exe` and `OPENED` during one reading. SoundCloud produced no measurable active playback in this run.
- **Chromium 153.** A Manifest V3 extension restricted to two local origins queried audible tabs while a third page remained in the foreground. As playback started, stopped, and closed, the counts progressed through one, two, one, and zero. Global headless muting was disabled. This establishes tab detection independently of Windows session attribution.

## Simultaneous playback and transitions

| Scenario | Measurement | Implication |
| --- | --- | --- |
| Public YouTube Music, Chrome for Testing 158.0.8127.88 | *Dirty Disco* advanced from 2.416 to 4.916 s. The extension reported `Ap1fDjCXQrU`. Windows reported TheSilentDubstep and Zomboy - Dirty Disco. | Both readings normalize to Zomboy and Dirty Disco. |
| YouTube and YouTube Music in one window | Clocks advanced from 2.566 to 5.375 s and 6.333 to 9.143 s. Windows exposed only the Rick Astley session. | Windows session enumeration can omit an audible tab. |
| YouTube paused | Windows retained the paused session while YouTube Music advanced from 14.578 to 16.693 s. | Selecting a new audible player requires its own playback clock. |
| Two controlled tracks with identical credits and duration | Both matched until playback state distinguished paused B from active A. | Keep the site unresolved when two candidates remain. |
| Same-document changes and receiver loss | B changed to C and the reader followed. After receiver shutdown, Windows showed D and there were no new matching events. | Clear the C association before evaluating D. |
| Advertisement | The active video lasted 125.7 s and Windows reported the advertisement title. | A page URL can still identify the requested music during an advertisement. |

### Navigation without a reload

A YouTube mix switched from Rick Astley to Laura Branigan's *Self Control*. The tab ID and `performance.timeOrigin` remained constant. The second video advanced from 2.02 to 3.83 seconds without an advertisement.

| Event | Credit | Reported ID |
| --- | --- | --- |
| 1 | Rick Astley | `dQw4w9WgXcQ` |
| 2 | Rick Astley | `dQw4w9WgXcQ` |
| 3 | Laura Branigan | `dQw4w9WgXcQ` |
| 4 | Laura Branigan | `RP0_8J7uxhs` |

The third event retained the old URL. Deduplicating solely by tab or accepting the first new credit could apply the wrong timing.

### Background tabs and embedded players

With another tab active, *Dirty Disco* advanced from 2.99 to 24.12 seconds. Web Scrobbler identified the background video and tab. In the official SoundCloud widget, *Flickermood* by Forss advanced from 1.62 to 11.66 seconds. Windows reported the correct credit and Web Scrobbler emitted no events. A separate frame reader limited to `w.soundcloud.com` recovered the tab, link, `/tracks/293`, and credit. The widget API measured 1.87 to 11.91 seconds. The production companion observes the main document.

Anonymous Spotify Web and SoundCloud sessions encountered sign-in prompts. A 29.7-second Spotify preview advanced in Windows without a measurable media element in the companion. The source remained Chrome.

## Instagram and attribution limits

Two public NASA reels exposed the document title Instagram without musical credits. Windows initially returned zero duration and a 1601 timestamp. Later readings supplied usable clocks. For the second reel, the page reported 1.70 seconds and Windows 1.78 seconds with matching durations of 79.479 seconds. Background detection also succeeded.

A competing unknown audible tab suspended attribution. A switch to a 38.605-second reel with the same title required new clock agreement. Pausing cleared the attribution. A YouTube control produced 3.16 seconds in the page and 3.21 seconds in Windows. Generated audio at 1.5× invalidated attribution until playback resumed and advanced at 1×. A muted tab still marked audible remained uncertain.

The historical overlay test showed Chrome with Instagram and YouTube Music labels while artwork and lyric lookups were isolated. The website alone identifies neither the song nor its position in a reel. A bare Instagram title without artist or album is excluded from catalog queries. A credited song named Instagram remains eligible.

## References

- [Web Scrobbler webhook](https://github.com/web-scrobbler/web-scrobbler/wiki/Webhook-API)
- [Chrome tabs API](https://developer.chrome.com/docs/extensions/reference/api/tabs)
- [Windows media properties](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssessionmediaproperties)
- [Webhook implementation](https://github.com/web-scrobbler/web-scrobbler/blob/master/src/core/scrobbler/webhook-scrobbler.ts)
- [WebNowPlaying supported websites](https://wnp.keifufu.dev/supported-sites)
- [WebNowPlaying CLI](https://wnp.keifufu.dev/cli/getting-started)
- [Player definition](https://github.com/keifufu/WebNowPlaying-Library/blob/main/include/wnp.h)
- [activeTab permission](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)
- [Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)
- [Content scripts](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts)
- [Media Session](https://www.w3.org/TR/mediasession/)
- [Audible tab indicator](https://developer.chrome.com/docs/extensions/reference/api/tabs#property-Tab-audible)
- [Frame scripts](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts#frames)
- [YouTube connector](https://github.com/web-scrobbler/web-scrobbler/blob/master/src/connectors/youtube.ts)
- [YouTube Music connector](https://github.com/web-scrobbler/web-scrobbler/blob/master/src/connectors/youtube-music.ts)
- [Chrome diagnostic profiles](https://developer.chrome.com/blog/remote-debugging-port)
- [First NASA reel](https://www.instagram.com/reel/Dd1gQBsCWE8/)
- [Second NASA reel](https://www.instagram.com/reel/C4JFJPMpt85/)
