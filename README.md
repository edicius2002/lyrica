# Lyrica

Real-time synced lyrics overlay for Windows. Shows line-by-line lyrics for
whatever is playing — Spotify desktop app, or Chrome/Edge with YouTube,
YouTube Music or SoundCloud — in a floating, always-on-top transparent window.

Lyrica checks multiple lyric providers, including [LRCLIB](https://lrclib.net),
and prefers word timings when available. It detects playback through Windows
media sessions (SMTC). You can run lookups locally or use a
[private Raspberry Pi library](docs/pi-library.md).

## Install & run

```powershell
pip install -e .
lyrica
```

`lyrica` opens no console window. `python -m lyrica` does — use `pythonw -m
lyrica` if you start it that way. Everything it has to say goes to
`%LOCALAPPDATA%\Lyrica\lyrica.log` either way, which is also where to look if a
shortcut seems dead or the overlay never appears.

### On a machine without Python

Build a standalone executable and copy that instead:

```powershell
pip install -e .[dev]
pyinstaller lyrica.spec
```

`dist/Lyrica.exe` includes Python and the required packages. It uses the same
cache under `%LOCALAPPDATA%\Lyrica` as the source installation.

The Discogs token is deliberately **not** bundled: it would put a credential
inside a file meant to be handed around. The executable reads one from a `.env`
beside itself or from the environment, and works without one — Apple is the
primary cover source and needs no key.

Play something and the overlay appears at the bottom center of the screen.

When several Windows apps report playback, Lyrica checks their audio levels
across active outputs and follows the player producing sound. Short gaps in
the music keep the current selection stable. If both players are audible or the
mixer gives no clear signal, Lyrica keeps the selected playing session. Windows
helps choose one when playback starts.

| Action | Control |
|---|---|
| Move the overlay | Drag with the mouse |
| Quit | `Esc` or right click |
| Nudge sync offset | `+` / `-` (±0.25 s, remembered per track) |
| Nudge by a whole second | `Ctrl` + `+` / `-` |
| Say the first line starts now | `Enter` (for videos with an intro) |
| Hide / show | `Ctrl`+`Alt`+`K` |
| Quit | `Ctrl`+`Alt`+`Q` |
| Make it bigger / smaller | `Ctrl`+`Alt`+`+` / `Ctrl`+`Alt`+`-` |
| Back to the designed size | `Ctrl`+`Alt`+`0` |

The size shortcuts are global on Windows: they work while Spotify or a browser
has the keyboard, which is the only way they are any use — focusing the overlay
means clicking it, and clicking it seeks to a line. `Esc` and `+` / `-` still
need it focused. On other platforms the size keys need the focus too.

A size chosen this way is remembered, and takes over from `LYRICA_SIZE`. So are
the place you drag the window to and the sync offset of every track you nudge — all of it in
`settings.json` beside the cache.

## How a word lights up

Three things happen as the sweep reaches a word, and each is tunable because
each was arrived at by measurement rather than by taste.

The **front** is the band where a letter is part-way between sung and unsung.
`LYRICA_SWEEP_FEATHER` sets its width in pixels, default 12. A letter is about
18 wide and lasts about 29 ms in fast delivery against a 16 ms frame, so the
useful span is narrow at both ends: at 40 there are two and a half letters in
transition and no boundary at all, only a cloud, and under about 10 the
transition is shorter than one frame and narrowing it further changes nothing
that can be drawn.

The **bloom** is the light a struck word leaves behind. `LYRICA_BLOOM` sets how
long it lasts as a multiple of how long that word is sung for, default 1.0 — the
light drains exactly as the word finishes. Not a number of seconds: the sweep
crossing a word is already on the word's own clock, and a constant put the two
in disagreement, spent before a long word was half lit and still burning after a
short one had gone. `off` removes it.

The **growth** is the word swelling and settling back. `LYRICA_GROWTH` sets it
as a fraction, default 0.14, `off` to remove it. It has its own short motion
clock, independent of the bloom, so a quick word and a held word make the same
readable gesture. Turning the bloom off leaves the growth in place. It has a floor that is not a
matter of taste: below about a tenth, several of its steps render to the same
whole-pixel size and a third of the frames show an identical picture. There is
no room to brighten a word instead — the sung colour is already at 253 of 255 —
so it grows. The neighbouring words breathe apart by the exact horizontal
expansion and return to their original pixels as it settles; the pulse therefore
keeps the resting word gap instead of consuming it.
Transitions reserve the maximum glyph, halo and growth box before a row moves;
a line therefore enters and leaves as complete letters at every frame instead
of relying on low opacity to hide a character crossing the window edge.

Tk cannot scale a text item: its font sizes are integers and a subtle growth
lands on two or three of them. A growing letter is swapped for a resampled
image and swapped back after, which is also why, for as long as a word is
growing, its letters are either sung or unsung with nothing between — baking
the ramp's sixty-four steps into images would have been 21,504 of them.

The bloom is a two-stage gaussian blur: a tight core and a wider, quieter field,
drawn with PIL and handed to the canvas as an image rather than faked with
offset copies of the glyph. That is not only
truer — four copies two pixels apart double every curve — but twenty times
cheaper per frame, since showing a different image costs 0.005 ms where
recolouring four items costs 0.21.

## Who is singing

One dialect of the sources — Apple Music's TTML, which two of the community
providers serve — records more than the words. It says which voice sings each
line, and its head says whether that voice is a person or a group:

    <ttm:agent type="person" xml:id="v1"/>
    <p begin="27.395" ttm:agent="v1">…

In a duet the first two voices the song introduces step off the column, one to
each side, and whatever they sing together stays in the middle. Whoever opens
takes the left, because that is an order a listener can predict; by frequency it
would depend on the whole song, and the singer with the second verse would take
the left half of a duet purely by having more lines. A third voice keeps the
middle too — a duet has two sides, and inventing a third position would be
claiming a third singer.

It is a pair of responsive lanes rather than a hard edge alignment. At the
default `LYRICA_VOICE_STEP=160`, their centres sit near 32% and 68% of the
designed panel: plainly opposite, without sending a short phrase all the way to
a margin. `off` removes the lanes. A line too long to take the whole step takes
what room there is and no more, so nothing ever clips. The fit also reserves a
36 designed-pixel optical margin and the room needed by the growth gesture,
rather than treating the old 8-pixel clipping guard as a visual margin.

A backing vocal answers from the open lane and runs on its own word timings. A
lead in the left lane therefore gets its response on the right, and vice versa;
an unidentified or centred lead keeps the right-hand default. Its lane is a
short eased journey from the lead to its lower outer corner, overlapping that
corner by only 10 designed pixels and remaining at least 44 pixels inside the
panel. The 50-pixel row gap gives the complete italic line, bloom and growth a
band of their own before the next lyric.

Nothing moves for a song with one singer, or for a source that does not say —
which is most of them. The names in that head metadata are never read: they are
the one part of this that could be wrong about a real person, and nothing here
would show them.

## The border reacts to the music

The panel's edge carries a slow light that brightens with what is playing. It
reads the output level from Windows' own endpoint meter — no audio is captured,
no samples reach this process, and there is no extra dependency. A reading costs
0.21 ms and the loop it keeps awake runs at 60 Hz, measured at 1.1 % of a
twelve-core machine.

One border, and it lights every edge at once: a luminance gradient rotating
through the whole of it, wearing the cover's colour. It draws no line — the
light is a falloff sitting behind the panel, which occludes it, so what you see
is the rim that escapes past the silhouette. `LYRICA_BEAM_INTENSITY` adjusts its
visual weight from 0.5 to 2.0, and `LYRICA_BEAM=off` turns it off.

Loud means more light, never less colour. The level moves how much light there
is and nothing else; the cover's hue and its saturation do not move with it. An
earlier version climbed to white at the top of the level range — saturation fell
from 0.29 to 0.07, and since most music sits above 0.6 the border was white
nearly all the time.

Across its own cross-section the light does change colour, and that is what
keeps it from reading as a decal. The fringe carries the cover's colour and the
core burns 45 % of that chroma out, because a source bright enough to blaze at
its centre is white there. Measured at full level: saturation 0.48 out in the
tail, 0.28 seven pixels out, 0.13 at the crest — where a glow whose falloff
lives only in its opacity is one number all the way, which is a sheet of tinted
plastic held over a lamp.

Two styles were removed. `comet` sent a bright head round an otherwise dark ring
and `aurora` rotated neighbouring cover hues; measured, aurora's brightest pixel
was the top-left corner at every phase it was ever asked for, because only its
hue travelled. A spot to look at beside the words is the one thing this light
must not offer.

The border also reads what the music is *doing*, not only how loud it is. How
much the level moves sets how far the gradient swings — a compressed wall of
sound gets an almost even border, something with air between its hits gets a
border with the same air in it — and how often it rises turns the gradient a
little faster.

Neither is a tempo, deliberately. Which multiple of the beat an onset rate
counts cannot be recovered from loudness: a kick with an off-beat hat measured
265 for a track at 128, and folding that into a plausible range turned a 174 BPM
track into 91. A border that is merely busier when the music is cannot be wrong
that way, where one claiming a BPM would be wrong about half the time and
obviously so. See
[`research/viability/probe_envelope_tempo.py`](research/viability/probe_envelope_tempo.py).

It costs about 4 ms a frame at the default panel size, and the loop it keeps
awake all the while is as much of the expense as the drawing.

That cost is paid per pixel of the lit band, so it climbs with the window: 7 ms
a frame at 1.25 scale, 11 at 1.5 and 30 at 2.0, against the 16 ms a 60 Hz frame
has. Above about 1.25 the border no longer fits in a frame — the time goes on
handing bitmaps to Tk and drawing the companion window, not on deciding the
colour. If you run the panel large and the overlay feels heavy, `LYRICA_BEAM=off`
is the lever; a fix for it has not been designed.

While the overlay is drawing it asks Windows for a finer timer than the 15.625 ms
one it hands out by default. Without that, a 33 ms request lands on 46 and the
lyric sweep's frames arrive 7 ms from where they should; with it, 33 ms lands on
34 and that spread falls to half a millisecond. It is released while hidden,
since the finer resolution costs a little power.

What it cannot do is follow a beat. The meter reports loudness and has no
spectrum, so there is nothing in it to find a downbeat with — the gradient turns
at its own rate and only the light answers the music. Looking the tempo up
instead was measured and rejected: see
[`research/viability/probe_bpm.py`](research/viability/probe_bpm.py).

## How solid the panel is

`LYRICA_OPACITY` sets it, between `0.6` and `1.0`, defaulting to `0.90`:

```powershell
$env:LYRICA_OPACITY = "0.95"   # or LYRICA_OPACITY=0.95 in .env
```

Where in that range to sit is taste rather than measurement. For reference,
0.75 is the most translucent value that clears WCAG's 3:1 for large text at
all, and 0.82 the most translucent that clears it with margin — both turned out
to be more see-through than anyone wanted to look at. The default puts 25 of a
white desktop through the panel where 0.82 put 46.

## Delayed or missing lyrics

When a search finishes without synced lyrics, the panel shrinks to a card
with the cover, title and artist. Its width follows the title.

While a search is pending, the panel keeps its current size for up to three
seconds after the new card appears. It then shrinks even if playback is
paused. The search continues in the background. If synced lyrics arrive for
the current track, the panel opens at the current playback position.

## Notification area

There is an icon beside the clock. Left click hides and shows the overlay; right
click opens a menu with the same actions plus **Start with Windows**, which
writes a per-user registry entry and needs no administrator. That item only does
anything for the packaged executable — from a source checkout the command would
have to name an interpreter, a working directory and a module, all of which move
the moment the checkout does, so it is greyed out instead.

Windows files new tray icons under the notification-area chevron rather than
showing them, so look behind the `^` and drag it out if you want it visible. The
log says when it was added.

The taskbar button and the notification-area icon use the same musical note.
Clicking the pinned shortcut opens Lyrica. If the overlay is hidden, clicking
the shortcut again restores the existing window. The notification-area icon
toggles its visibility with a single click.

**If you see several icons**, they are leftovers rather than copies. Windows does
not poll the icons it draws — it drops one when a message to the owning window
goes unanswered, which is what opening the notification area makes it do. So an
instance that ended without saying goodbye leaves an icon that looks live until
it is looked at, and the count collapsing to one as you open the area is that
happening. The endings that used to cause it are fixed; nothing has to be
cleaned up by hand.

Hiding puts the overlay away rather than closing it — `Esc` and right click
destroy the window, which is the right answer for "I am done" and the wrong one
for "not right now". While hidden it stops drawing entirely and only listens for
the shortcut that brings it back.

**If a shortcut does nothing**, another application is almost certainly eating
it. Anything with a low-level keyboard hook — remote desktop tools especially —
can swallow a combination before Windows dispatches it, and `RegisterHotKey`
still reports success, so the overlay cannot tell. Measured here: of twelve
`Ctrl`+`Alt`+letter combinations, ten arrive and `L` and `M` never do. The log
records which shortcuts were claimed at startup.

The overlay is drawn at a size that follows the display's own DPI scale. The
keyboard is the quickest way to change that, and `LYRICA_SIZE` sets where a
machine starts — a multiple of the designed size, between `0.6` and `2.0`:

```powershell
$env:LYRICA_SIZE = "1.4"; lyrica     # or put LYRICA_SIZE=1.4 in .env
```

It multiplies into the display scale rather than resizing the window on its own,
so everything moves together and the layout keeps its proportions. Measured
across 0.6-2.0: the window and the wrap width scale exactly, the rendered text
within 1.8 % and the cover within 1.2 %. Line height tracks within 8 % because
Windows quantises font metrics, and the lines stack from their measured heights
rather than assumed ones, so that absorbs itself.

## Album covers

The overlay withdraws the outgoing picture as soon as it observes a track
change. The incoming card and its cover slot appear together on the first
frame after a 32 ms lyric fade, even when the outgoing song had no lyrics.
If the cover is still missing, the card shows a musical note. A late picture
replaces the note as soon as it is ready.

Lyrica first uses a cover cached under the current matching rules. On a miss,
it checks Apple for the artist and full title, including the album when the
player supplies one. Discogs can supply a matching release or single when a
token is configured. In shared-library mode the server handles catalogue lookups.

If the catalogue has no matching picture, Lyrica requests the selected player's
thumbnail. Windows rechecks the track after reading the image. If the thumbnail
is missing or still belongs to the previous song, the overlay retries while
the same track is selected.

```powershell
setx LYRICA_DISCOGS_TOKEN "your-token-here"
```

The token is read from the environment and never written to disk by Lyrica, so
it cannot end up in the repository. It is sent as a request header rather than
in the URL, since a URL ends up in logs and proxies and a header does not.

### Show which site is playing in Chrome (Windows)

The optional Chrome companion can show the confirmed music service beside the
artist on the track card, for example **Artist · YouTube Music**.
It checks Instagram, YouTube, YouTube Music, Spotify Web
and SoundCloud pages for audio or video playing at normal speed in the main
page. Embedded or inaccessible players can leave the source unidentified. For a reel with
only “Instagram” as its title, Lyrica also checks the duration and playback
position against Windows.

1. In each Chrome profile you use for playback, open `chrome://extensions`,
   enable **Developer mode**, choose **Load unpacked** and select
   [browser/chrome](browser/chrome) from this checkout.
2. Set `LYRICA_BROWSER_SOURCE=1` in Lyrica's `.env` and restart Lyrica.
3. Reload any music tabs that were open during installation and start playback.

The extension sends playback readings to `127.0.0.1:43829` on your computer.
The setting enables Lyrica's listener. Disable the extension in Chrome to
stop it sending readings. For Instagram and for missing or ambiguous readings,
the artist line omits the service label. With this option enabled, a Chrome
track whose entire description is the page title “Instagram” is displayed without a catalogue or lyrics
lookup. A reel's site label alone cannot identify the music in the clip or
where the clip starts in the song.

### DJ sets on YouTube

Focus the Lyrica panel and press **Ctrl+D** to try a 22-second local demo.
Press it again to return to playback early. You can also launch a fresh
instance with `Lyrica.exe --demo-dj`.

Lyrica automatically displays the current track, its source and the set clock.
The panel expands upward for synced lyrics. For likely DJ sets of at least
20 minutes without a usable local listing or chapters, it can send the confirmed
YouTube video ID to WhatsTheID. Set `LYRICA_DJ_PUBLIC_LISTS=0` to disable that lookup.

On Chrome 116 or later, click Lyrica in the extensions menu on a playing YouTube
video to identify songs by audio. The extension processes ten-second windows in
Chrome and sends acoustic fingerprints to Shazam, which can identify the track.
Click again to stop. Switching videos also stops recognition. No microphone is used.
The integration uses an unofficial endpoint and may stop working if it changes.

The Chrome companion can relay timed chapter names for confirmed YouTube videos.
Lyrica can also read a timed tracklist pasted with Ctrl+V, a local CUE file, or a
description retrieved with your YouTube API key. The DJ panel prepares the next
two songs, keeps offsets per appearance and supports optional offline alignment.
See the [DJ setup and audio indexing guide](docs/dj-sets.md).

### Videos that open with an intro (optional)

A lyric timeline is anchored to the release. A music video is not — it opens
with a film, a spoken intro, a countdown — so the words arrive whole seconds
late. `Enter` corrects that in one press and the correction is remembered for
that track, which is all you need if it is occasional.

When Windows identifies the installed YouTube or YouTube Music web app, a
YouTube Data API key enables automatic intro adjustment. A session identified
only as Chrome or Edge uses manual adjustment, even on a YouTube tab.
SponsorBlock's `music_offtopic` category marks stretches of a video outside
the song. When a segment begins at zero, its end marks where the song starts.
Checked against twelve videos by removing every marked
stretch and comparing what was left against the release's own length, eleven
agreed within seven seconds.

```powershell
setx LYRICA_YOUTUBE_KEY "your-key-here"
```

The key can also work out *which* video is playing, which Windows does
not publish: Lyrica searches for the title the player reports and keeps the
result whose length matches, then asks SponsorBlock about it. That question goes
through SponsorBlock's hashed-prefix endpoint, so the service is told four
characters of a digest and answers with every video sharing them — it never
learns what you are listening to.

Two limits worth knowing. About four in ten tracks outside the mainstream have
nobody's annotation, and there `Enter` still applies. And a video whose music is
a longer edit than the record — Thriller's extended dance break is the clear
case — cannot be held in sync by any single correction, because its song is not
the one the lyrics were written against.

## Local cache and shared library

Local lookups use `%LOCALAPPDATA%\Lyrica\cache`. To move the cache root,
set `LYRICA_CACHE_DIR` and restart Lyrica.

```powershell
setx LYRICA_CACHE_DIR "D:\LyricaData"
```

For a shared library, follow the
[Raspberry Pi setup guide](docs/pi-library.md) and keep each Windows client's
SQLite files local. The service shares lyrics, artwork and per-source sync
offsets over SSH. The [optional Tailscale route](docs/pi-library.md#connect-windows)
can reach the same server away from home.

## Architecture

```
src/lyrica/
├─ app.py            tkinter overlay; interpolates position every 100 ms
├─ config.py         one reader per setting, over the environment and .env
├─ lyrics.py         Lyrics model + LRC parser
├─ ttml.py           word-level TTML: agents, backing lines
├─ textmatch.py      title/artist matching for the cascade
├─ sessions/         what is playing, per platform
│  ├─ windows.py     SMTC          ├─ macos.py    MediaRemote
│  └─ base.py        what a reader must answer
├─ providers/        where the words come from
│  ├─ base.py        LyricsProvider interface
│  ├─ lrclib.py      LRCLIB: exact /get → scored fuzzy /search
│  ├─ community.py   community TTML      ├─ musixmatch.py  richsync
│  ├─ netease.py     NetEase, incl. yrc
│  └─ __init__.py    provider cascade + on-disk cache (%LOCALAPPDATA%/Lyrica)
├─ chrome/           the window itself: mode, scale, DWM, clip region
│  └─ layered.py     the WS_EX_LAYERED companion the border's outer half needs
└─ …                 drawing: palette, glass, songcolour, artwork,
                     meter, beam, halo, bloom, lineview, overlay_text, motion
```

The drawing split worth knowing: `beam.py` decides what colour the border is at
each point of its circumference, and `halo.py` decides which pixels that reaches
and how strongly. Neither knows the other's half — `halo` has never heard of
music or palettes, and `beam` has never heard of strips or window handles.

Browser metadata is normalized before lookup: "Artist - Title" splitting and
removal of video-title noise like "(Official Video)".

## Development

```powershell
pip install -e .[dev]
pytest
```

Research notes and source-viability scripts live in `research/`.

## Roadmap

Everything this once listed has shipped — NetEase, the word-by-word layer, the
outline, the packaging — so what is left is what is actually left:

- **A configurable provider order.** Fixed in code today. The current order is
  measured rather than assumed, so this is a preference rather than a fix.
- **A release workflow.** CI tests on both platforms but does not build or
  publish the executable, so `pyinstaller lyrica.spec` is a local step.
- **macOS on real hardware.** There is a session reader and CI compiles it, but
  nobody has watched it read a song. Treat that path as unverified.
- **The border above 1.25 scale.** It misses the frame budget there and the
  overrun is in handing bitmaps to the compositor, not in the arithmetic. See
  the section above; no fix is designed.
- **The border over a light desktop.** Its light is additive, so over white
  there is nothing to add to and the border is not dim but absent. Whether the
  answer is a dark counter-rim, a palette that darkens instead, or accepting
  it, is undecided.
