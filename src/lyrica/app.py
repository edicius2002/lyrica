"""Lyrica — an always-on-top synced lyrics overlay.

Reads whatever is playing from the platform's media session and shows the
lyrics over everything else, swept word by word.

Run:      python -m lyrica   (or the `lyrica` console script)
Keys:     Esc = quit | right click = quit | drag with mouse = move
          +/- = nudge this track's sync offset by ±0.25 s, remembered
          Ctrl +/- = the same by ±1 s | Enter = the first line starts now
                (these need the overlay focused)
Global:   Ctrl+Alt+K = hide/show | Ctrl+Alt+Q = quit
          Ctrl+Alt+plus / Ctrl+Alt+minus = resize | Ctrl+Alt+0 = designed size
"""
import logging
import logging.handlers
import math
import os
import re
import sys
import threading
import time
import tkinter as tk
import uuid
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from tkinter import font as tkfont
from typing import ClassVar

from lyrica import (
    APP_ICON,
    artwork,
    autostart,
    config,
    dj,
    dj_card,
    dj_catalog,
    dj_demo,
    glass,
    hotkeys,
    instance,
    motion,
    songcolour,
    sponsorblock,
    tray,
    youtube,
)
from lyrica import (
    beam as beam_mod,
)
from lyrica import chrome as chrome_mod
from lyrica import (
    meter as meter_mod,
)
from lyrica import palette as palette_mod
from lyrica.browser_source import BrowserSource
from lyrica.library.client import Content, LibraryClient
from lyrica.library.contract import is_spotify_app, playback_request, source_track_key
from lyrica.lineview import LineView
from lyrica.lyrics import (
    BACKING_CROSS_SOURCE_ALIGNED,
    BACKING_INFERRED,
    BACKING_SOURCE_EXACT,
    PARENTHETICAL_SUFFIX,
    Lyrics,
    progress_in,
)
from lyrica.overlay_text import OUTLINE_COLOUR, measure, split_for_wrapping
from lyrica.providers import fetch_for_candidates
from lyrica.sessions import Snapshot, clean_title, create_reader
from lyrica.sessions.browsers import browser_family
from lyrica.workers import TrackWorkers, WorkerResult

# Logical pixels at 96 dpi; scaled by the chrome's DPI factor at startup.
#
# Three lines: the one before, the one being sung, and the one coming. The
# height follows from that plus the card and a fade band at each edge — it is
# derived, not chosen, and shrinking the count is what shrinks the window.
WIDTH, HEIGHT = 900, 320
WRAP = 760
# A backing line occupies the lower corner between two main rows. The gap keeps
# the actual glyph boxes separate; their soft outer halos may meet, but the
# echo is layered behind both lead rows so that light can never cover letters.
ROW_GAP = 50

# The band at each edge where a line fades away. Shallower now that only one
# line sits either side: deep enough to read as a fade rather than a cut,
# shallow enough that the neighbours are still properly legible.
FADE_ZONE = 42
# The next lyric is a readable preview, not edge decoration. This is the
# medium presence the established 1 -> 1 layout has at its normal lower slot.
# Keep it as an explicit floor so wrapping and font metrics cannot turn 1 -> 2
# or 2 -> 2 into an effectively invisible incoming row.
INCOMING_VISIBILITY_FLOOR = 0.80
# A newly exposed preview dissolves in only once the rising active row has
# cleared it.  This keeps the two glyph boxes from ever being painted on top of
# each other without sacrificing the active row's complete natural glide.
INCOMING_FADE_S = 0.22

# The established resting anchor remains the preference, not a guarantee of
# room for every font and wrap. Backing metadata reserves measured space before
# rendering; only a constrained pair moves from these ordinary targets.
# Whole-pixel targets agree with LineView.move_to's rounded canvas movement.
ANCHOR = 0.45


def _anchor_y(height: int) -> int:
    """Where the line being sung rests, in whole pixels, for a given height.

    One place rather than three. `move_to` shifts by a rounded delta, so a row
    only ever stands on a whole pixel; taking the fraction here is what keeps
    every resting target stacked off this one somewhere a row can actually be.
    """
    return round(height * ANCHOR)

FONT_TITLE = ("Segoe UI Semibold", -20)
FONT_ARTIST = ("Segoe UI", -16)
THUMB_SIZE = 62

# One size for every lyric line. A role change that also changed size would
# force a relayout, which is a rebuild wearing a different name — and lines
# reading as louder or quieter rather than bigger or smaller is what the
# reference does anyway.
FONT_LINE = ("Segoe UI", -30, "bold")

# What a backing vocal is drawn in. Smaller and, through `Palette.quieter`, a
# rung further down the ladder — it is being sung by somebody standing behind
# the singer, and it should look it.
FONT_ECHO = ("Segoe UI", -20, "italic")

# Keep a backing vocal visibly separate from the lead and slightly dimmer. On
# the same baseline it reads as part of the main lyric; with the lead's exact
# colour it reads as its unsung half.
ECHO_KEEP = 0.72
# Clear canvas between the response's box and its neighbour's, on top of what
# the ink either side already claims. It used to be the whole separation, which
# is why there was none: two is less than the three pixels a grown lead glyph
# reaches plus the two the response reaches, so the two boxes overlapped by
# construction in every frame the ad-lib was ever drawn in. The padding is now
# added by `_place_backing_y`, and this is only the gap you can see.
ECHO_VERTICAL_GAP = 2

# How long a backing line takes to arrive and to leave, in seconds. It has its
# own window inside the line — it answers a phrase rather than lasting as long
# as one — so it comes and goes on that window rather than on the line's.
ECHO_FADE_S = 0.30
# A transformed TTML clock is locally verified but not source-native. Keep its
# presentation transition inside the same 150-200 ms error budget instead of
# giving it the full direct-TTML preview on top of alignment uncertainty.
ECHO_ALIGNED_FADE_S = 0.15
# Richsync has only word starts; its final token can therefore receive a
# near-zero inferred duration.  Only a genuinely microscopic *whole ad-lib*
# receives the conservative path: most serial Richsync timings, including
# N95's, are visually sound and retain the normal TTML-like animation.
ECHO_INFERRED_MAX_SOURCE_S = 0.15
ECHO_INFERRED_FADE_S = 0.10
# A Richsync suffix can infer to only a few frames.  Four hundred and fifty
# milliseconds is long enough to read without making the fallback feel like a
# separate lyric line; source timestamps remain untouched.
ECHO_INFERRED_MIN_VISIBLE_S = 0.45
# Lead lyrics are previewed because they must be read before the voice. A small
# backing response is perceived rather than read and already owns a fade-in;
# advancing its entire clock by the lead's 150 ms made aligned adlibs end early.
BACKING_SOURCE_LEAD_S = 0.05
BACKING_ALIGNED_LEAD_S = 0.0

# A late SponsorBlock answer can move the recording clock by whole seconds.
# Landing on the corrected row is honest; scrolling every intervening row is
# not.  The replacement scene rises out of the wash just long enough to make
# the discontinuity read as deliberate rather than as a flash.
CUT_CORRECTION_FADE_S = 0.12

# A timed-out lookup has two deliberate visual moves: the outgoing words sink
# into the wash before the incoming card replaces them, and lyrics that answer
# afterwards rise from that same wash already laid out at their current time.
OUTGOING_FADE_S = 0.032  # Two 60 Hz ticks leave an intermediate lyric frame.
LYRICS_FADE_S = 0.16


@lru_cache(maxsize=256)
def _backing_label(text: str) -> str:
    """Hide editorial wrappers only when they enclose the entire response."""
    if re.fullmatch(r"\s*(?:\([^()]+\)\s*)+", text):
        label = " ".join(part.strip() for part in re.findall(r"\(([^()]+)\)", text))
        return label.strip() or text
    return text


_INTERJECTIONS = frozenset(
    "ah ahh ay eh ey ha hey huh ja mm mmm oh ohh ooh uh woo woah yeah yeh yah".split()
)


@lru_cache(maxsize=256)
def _split_line_echo(text: str) -> tuple[str, str]:
    """Recognize a short response without changing the source transcript."""
    suffix = PARENTHETICAL_SUFFIX.search(text)
    if not suffix:
        return text, ""
    lead = text[:suffix.start()].rstrip()
    if "(" in lead or ")" in lead:
        return text, ""
    label = _backing_label(suffix.group().strip())
    before = re.findall(r"\w+", lead.casefold())
    after = re.findall(r"\w+", label.casefold())
    if not before or not after or "(" in label or ")" in label:
        return text, ""
    repeated = len(after) <= 5 and before[-len(after):] == after
    interjection = len(after) <= 2 and all(word in _INTERJECTIONS for word in after)
    return (lead, label) if repeated or interjection else (text, "")


def _line_parts(lyr: Lyrics, index: int) -> tuple[str, str]:
    """Display-only split for line timing. Never compete with provider timing."""
    if not 0 <= index < len(lyr.lines):
        return "", ""
    text = lyr.lines[index][1]
    if not lyr.synced or lyr.words_at(index) or lyr.backing_at(index)[0] or "(" not in text:
        return text, ""
    return _split_line_echo(text)


@lru_cache(maxsize=128)
def _estimate_echo(start: float, following: float | None, lead: str, label: str):
    """Estimate a display clock from the line interval, never from frame time.

    Leave the early part of the row to the lead. Limit the estimated vocal
    span so an instrumental break cannot stretch an echo across the silence.
    """
    tokens = label.split()
    count = len(lead.split()) + len(tokens)
    span = max(3.2, 0.50 * count)
    if following is not None and following > start:
        span = min(span, following - start)
    fade = min(ECHO_ALIGNED_FADE_S, span * 0.10)
    end = start + span - fade - min(LINE_LEAD_S, span * 0.06)
    share = span * len(tokens) / count
    duration = min(span * 0.60, 0.35 + 0.40 * len(tokens), max(0.55, share))
    onset = end - duration
    # Longer words get more of the sweep, with a softer weight than a
    # per-letter split so short syllables still have a visible pulse.
    weights = [math.sqrt(max(1, sum(ch.isalnum() for ch in token))) for token in tokens]
    total = sum(weights)
    clock = []
    cursor = onset
    for token, weight in zip(tokens, weights, strict=True):
        stop = cursor + duration * weight / total
        clock.append((cursor, stop, token))
        cursor = stop
    return tuple(clock), onset - fade, end, fade


def _needs_inferred_backing_fallback(lyr: Lyrics, line_index: int) -> bool:
    """Whether Richsync inferred a microscopic final backing token."""
    if lyr.backing_timing_at(line_index) != BACKING_INFERRED:
        return False
    _text, words = lyr.backing_at(line_index)
    return bool(words and words[-1][1] - words[-1][0]
                <= ECHO_INFERRED_MAX_SOURCE_S)


def _backing_lead_s(lyr: Lyrics, line_index: int) -> float:
    """Small provenance-aware perceptual lead for a backing clock."""
    if not lyr.backing_at(line_index)[1]:
        return 0.0
    timing = lyr.backing_timing_at(line_index)
    if timing == BACKING_SOURCE_EXACT:
        return BACKING_SOURCE_LEAD_S
    if timing in (BACKING_CROSS_SOURCE_ALIGNED, BACKING_INFERRED):
        return BACKING_ALIGNED_LEAD_S
    return 0.0


def _backing_window(lyr: Lyrics, line_index: int) -> tuple[float, float, float]:
    """Effective open, visible-end and fade duration for one backing line."""
    _text, words = lyr.backing_at(line_index)
    if not words:
        return 0.0, 0.0, ECHO_FADE_S
    timing = lyr.backing_timing_at(line_index)
    inferred = timing == BACKING_INFERRED
    short_final = _needs_inferred_backing_fallback(lyr, line_index)
    if short_final:
        fade_s = ECHO_INFERRED_FADE_S
    elif timing == BACKING_CROSS_SOURCE_ALIGNED:
        fade_s = ECHO_ALIGNED_FADE_S
    else:
        fade_s = ECHO_FADE_S
    visible_end = words[-1][1]
    if inferred:
        # Richsync starts are useful but its final duration is inferred. Base
        # the safety floor on that final token, not on the whole multi-word
        # response, whose long prefix used to hide a near-zero tail.
        visible_end = max(visible_end,
                          words[-1][0] + ECHO_INFERRED_MIN_VISIBLE_S)
    opens = words[0][0] if inferred else words[0][0] - fade_s
    return opens, visible_end, fade_s


def _display_line_index(lyr: Lyrics, pos: float) -> int:
    """Lead row to display, holding it through a sequential response."""
    index = lyr.line_index_at(pos + LINE_LEAD_S)
    while index > 0:
        previous = index - 1
        _text, backing_words = lyr.backing_at(previous)
        _opens, visible_end, _fade = _backing_window(lyr, previous)
        if (lyr.backing_mode_at(previous) != "sequential" or not backing_words
                or pos + _backing_lead_s(lyr, previous) >= visible_end):
            break
        # The response remains small and below this preceding lead, but must
        # not be visually overlaid by the following lead line.
        index = previous
    return index

# Backing vocals hang from the lower outer corner of the line they answer. The
# inset lets the two boxes meet visually without laying one word over another.
ECHO_CORNER_INSET = 10
ECHO_SAFE_MARGIN = 44
ECHO_ENTRY_LANE = 0.55
ECHO_EXIT_LANE = 0.75

# A voice may lean towards an edge, but neither its outline nor its maximum
# growth should read as touching the glass. Eight pixels was only a clipping
# guard; this is an optical margin.
VOICE_SAFE_MARGIN = 36

SLOW_TICK_MS = 100
FAST_TICK_MS = 16   # 60 Hz; measured at ~1% of this machine with stable items

# Drop the blur while dragging. Everything measurable inside the process came
# back clean — the move lands in ~2.4 ms, the loop stalls twice in eight
# seconds — which leaves the compositor's own work, outside this process and
# not measurable from here. Switching the effect costs 0.006 ms, so this is
# cheap to try and cheap to turn off if it makes no difference.
SUSPEND_GLASS_WHILE_DRAGGING = True

# Lyrics feel late when they land exactly on the beat: you read a line as it
# begins, so it has to be there fractionally before the voice. better-lyrics
# settled on the same correction, and those numbers are adopted, not guessed.
# On startup there is no outgoing card. Let the first lookup settle briefly.
FIRST_CARD_WAIT_S = 1.0
PLAYER_ART_RETRY_S = 15.0
# Let the new cover and credits settle before bringing in the words.
CARD_BEFORE_LYRICS_S = 0.25
# Reserve the lyric column through normal lookups, even on a cold cache.
LYRICS_GRACE_S = 3.0

LINE_LEAD_S = 0.115
WORD_LEAD_S = 0.150

# How many lines either side of the current one are kept on screen. One, so the
# view is the line before, the line now, and the line next — and nothing else
# competing for the glance.
CONTEXT = 1

# How much one press of the resize keys moves the size. A tenth: coarse enough
# that a couple of presses is a visible change, fine enough that the range is
# not crossed by accident.
SIZE_STEP = 0.1

# How long the size has to stand still before it is written down. `save_size` is
# a read-modify-write of the whole settings file — `read_text`, `json.loads`,
# `json.dumps`, `write_text` — done synchronously inside the render tick, and
# `cache_root` deliberately allows that file to live in a synced folder, where a
# sync client or an antivirus turns a sub-millisecond write into tens of them.
# Folding a burst already spared the presses inside one tick; this spares the
# bursts, so holding the key down writes once, when the hand stops. Longer than
# a comfortable key repeat and short enough that nobody quits inside it.
SIZE_SETTLE_MS = 700

# The border runs at the same rate as the lyric sweep. It was 30 Hz while the
# loop could not keep an even 30 — measured at 22, with frames landing 2 ms
# apart from where they belonged. Now that the scheduler holds a millisecond,
# 60 Hz costs about half a millisecond a frame more and there is no reason to
# animate one thing on the panel more coarsely than another.
BEAM_TICK_MS = FAST_TICK_MS

# What a track's lyrics are known to be. Three states rather than two, and the
# third is the whole point: `None` lyrics means both "still asking" and "nobody
# has any", and a panel that collapsed on the first would shrink and grow again
# on every single track change.
LYRICS_UNKNOWN, LYRICS_PRESENT, LYRICS_ABSENT = "unknown", "present", "absent"

# The visual lifecycle of a track change. OUTGOING and PREPARING coexist on
# different Track objects while a lookup is in flight; CARD_ONLY is specifically
# an incoming track promoted by the deadline before its lyric answer; READY has
# a definite lyric answer, including a definite absence.
SCENE_OUTGOING = "outgoing"
SCENE_PREPARING = "preparing"
SCENE_CARD_ONLY = "card_only"
SCENE_READY = "ready"

# The panel with nothing to say: the card, and the same margin under it as
# above it. Everything else was the room the lyrics needed.
COMPACT_MIN_WIDTH = 260
COLLAPSE_MS = 320

# How far the pointer may travel and still count as a click rather than a drag.
CLICK_SLACK = 4

# How close the reported position must come before a seek is considered landed.
# Generous, because the player moves to roughly where it was asked rather than
# exactly, and because playback keeps running while the request travels.
SEEK_SETTLED_S = 2.5
SEEK_GRACE_S = 2.0

logger = logging.getLogger(__name__)


def _between(low: tuple, high: str, k: float) -> str:
    """A colour `k` of the way from a backdrop to one of the palette's own."""
    k = max(0.0, min(1.0, k))
    return glass.hex_of(tuple(a + (b - a) * k for a, b in
                              zip(low, glass.rgb_of(high), strict=True)))


@dataclass
class _PendingSeek:
    """Temporary player clock while an accepted seek reaches the timeline."""

    video: float
    updated_at: float
    deadline: float
    rate: float = 0.0


@dataclass
class _PlaybackTiming:
    """Only bounded categories and monotonic times, never player metadata."""

    detected_at: float
    source: str
    path: str
    card_ms: int | None = None

    @staticmethod
    def source_for(snap, request, mix):
        if mix:
            return "dj"
        source = (request or {}).get("source")
        if source in ("youtube", "youtube_music", "spotify", "soundcloud", "instagram"):
            return source
        if is_spotify_app(snap.app):
            return "spotify"
        if getattr(snap, "is_youtube", False):
            return "youtube"
        return "browser" if snap.is_browser else "other"


@dataclass
class Track:
    """Everything one song owns while it is being assembled.

    Workers return immutable, generation-stamped events. The render thread is
    the only writer here, so readiness is observed as a coherent UI state and a
    late result can still be committed after this object has been promoted.
    Results whose generation no longer names the track being assembled are
    simply discarded; the outgoing frame stays frozen once a successor exists.

    `searched` is not `cover is not None`. "The search is over" and "the search
    found something" are different facts, and treating them as one is what let a
    song with no cover of its own wear the previous song's for its whole
    duration.
    """

    gen: int = 0
    snapshot: Snapshot = field(default_factory=Snapshot)
    offset: float = 0.0
    lyrics: Lyrics | None = None
    lyrics_state: str = LYRICS_UNKNOWN
    scene: str = SCENE_READY
    identified: artwork.Release = field(default_factory=artwork.Release)
    cuts: sponsorblock.Cuts = field(default_factory=sponsorblock.Cuts)
    cover: bytes | None = None
    # Keep the last known sleeve with its owner across intervening empty cards.
    previous_covers: tuple[tuple[Snapshot, str, str, bytes], ...] = ()
    retry_art_at: float | None = None
    art: tuple | None = None
    searched: bool = False
    # How long this song may take before it goes up with whatever it has. Its
    # own, not the overlay's: a deadline left outside meant a track assembled
    # after another one was already overdue inherited an expired one and went
    # up half-made.
    deadline: float = 0.0
    lyrics_at: float = 0.0  # Earliest reveal on a song change; zero for startup.
    compact_at: float = float("inf")
    library_request: dict | None = None
    edit_session: str = ""
    offset_edited: bool = False
    bindable: bool = True
    mix: dj.Slot | None = None
    timing: _PlaybackTiming | None = None

    @property
    def can_sync(self) -> bool:
        return (self.lyrics_state == LYRICS_PRESENT and self.lyrics is not None
                and not self.lyrics.instrumental)

    @property
    def whole(self) -> bool:
        """Whether this song is ready to be put up as one thing."""
        return self.searched and self.lyrics_state != LYRICS_UNKNOWN

    @property
    def card_at(self) -> float:
        """Reserve the outgoing fade interval even when there are no rows to fade."""
        return self.deadline + OUTGOING_FADE_S if self.lyrics_at else 0.0

    @property
    def visible_lyrics_state(self) -> str:
        if time.monotonic() < self.lyrics_at:
            return LYRICS_UNKNOWN
        return self.lyrics_state


@dataclass(frozen=True)
class ArtworkResult:
    identified: artwork.Release
    cover: bytes | None
    art: tuple | None
    from_player: bool = False


def transport_is_live(track: Track, snap: Snapshot) -> bool:
    """Whether ``snap`` may advance the track currently on screen.

    The latest media-session report can already name the next song while the
    panel is deliberately holding the previous one during its background
    lookup. Letting that new clock drive the old lyrics makes them sing to a
    recording that is no longer playing. A paused or unavailable session has
    no moving clock either, so its last rendered frame remains the truth.
    """
    return (snap.ok and snap.playing and track.snapshot.ok
            and snap.playback_key() == track.snapshot.playback_key())


def should_animate(step: int | None, dragging: bool) -> bool:
    """Whether a move between lines should glide or simply land.

    A move within the visible column animates, in either direction — going back
    a line should travel just as the next one does. A longer jump is a
    discontinuity, and animating one is how a view ends up chasing itself across
    a song.

    Never while the window is being dragged. The whole lyric column is dirty for
    every frame of a glide, and on top of a moving window that measured 5.41 ms
    a frame against 1.39 for the sweep alone, with a worst case of 45 ms —
    nearly three frames, which is what a hand feels as a stutter. Nobody follows
    a 460 ms glide while moving the panel it is drawn on.
    """
    return step is not None and 0 < step <= CONTEXT and not dragging


def compact_target(state: str, currently_compact: bool) -> bool:
    """Whether the panel should be compact, given what is known about the words.

    Three states, and the third has to stay a third all the way here. Collapsing
    reads `UNKNOWN` as "not absent" the moment it is a bool, so a track with no
    lyrics followed by another track with no lyrics would expand for the second
    or so the search takes and then collapse again — the panel bouncing between
    two songs that both had nothing to show.
    """
    if state == LYRICS_UNKNOWN:
        return currently_compact        # no opinion; keep whatever it is
    return state == LYRICS_ABSENT


def lyrics_state(lyr: Lyrics | None) -> str:
    """What a finished search means for the panel.

    Unsynced counts as absent. Plain words with no timings are never drawn, so
    a panel holding room for them would be holding room for nothing — and this
    is only ever called once a search has finished, which is what keeps
    `UNKNOWN` meaning "still asking" rather than "nobody has any".
    """
    return (LYRICS_PRESENT if lyr and lyr.synced and lyr.lines
            else LYRICS_ABSENT)


def _scaled_font(spec: tuple, scale: float) -> tuple:
    family, size, *rest = spec
    return (family, round(size * scale), *rest)


def _font_that_fits_width(font: tuple, measured: float, available: float) -> tuple:
    """Scale a Tk font down just enough to keep one measured row in its box."""
    if measured <= available or not font or len(font) < 2:
        return font
    size = int(font[1])
    if not size:
        return font
    # Tk uses a negative size for pixels. Leave a one-pixel reduction even
    # when rounding says the old size would do, so the next measurement makes
    # progress instead of rebuilding the same overflowing row forever.
    reduced = min(abs(size) - 1, int(abs(size) * available / measured))
    reduced = max(1, reduced)
    return (font[0], -reduced if size < 0 else reduced, *font[2:])


def _single_row_width(pieces: list, font: tuple) -> int:
    """Measure the exact unwrapped row shape LineView will later construct.

    Takes the pieces rather than the text, because where a row may break is a
    property of the writing and not of the size it is set at, and this is
    called once per size tried.
    """
    font_obj = tkfont.Font(font=font)
    key = tuple(sorted(font_obj.actual().items()))
    space = measure(font_obj, key, " ")
    width = 0
    for index, (piece, glued) in enumerate(pieces):
        if index and not glued:
            width += space
        width += measure(font_obj, key, piece)
    return width


def _card_title(title: str) -> str:
    """Hide parenthetical details and production credits on the card only."""
    text = title
    while "(" in text:
        reduced = re.sub(r"\s*\([^()]*\)", "", text)
        if reduced == text:
            break
        text = reduced
    text = re.sub(r"\s*\[(?:prod\.?\s+|produced by\s+)[^\[\]]+\]|"
                  r"\s+[·|–—-]\s+(?:prod\.?\s+|produced by\s+).+$",
                  "", text, flags=re.IGNORECASE).strip()
    if text != title:
        text = re.sub(r"\s+[·|–—-]$", "", text).strip()
    return (text or title).replace("(", "").replace(")", "")


def _font_for_single_row(text: str, font: tuple, available: float) -> tuple:
    """Choose an unwrapped font before any canvas items are constructed."""
    # Split once, outside the loop. The pieces do not depend on the font, and a
    # long ad-lib walks up to eight sizes before it fits — which was eight
    # passes over the same string, each one scanning it character by character
    # in the unspaced-script branch.
    pieces = split_for_wrapping(text)
    fitted = font
    for _attempt in range(8):
        measured = _single_row_width(pieces, fitted)
        smaller = _font_that_fits_width(fitted, measured, available)
        if smaller == fitted:
            return fitted
        fitted = smaller
    return fitted


class Overlay:
    _library: LibraryClient | None = None

    def __init__(self):
        self.reader = create_reader(interval=0.5)
        self._browser_source = (
            BrowserSource() if os.getenv("LYRICA_BROWSER_SOURCE") == "1"
            else None
        )
        self._source_snapshot = None
        self._source_check_at = 0.0
        self._source_label = ""
        self._library = LibraryClient.configured()
        self._library_sample = None
        self._dj_chapters = ""
        self._dj_recognition = None
        self._dj_tagged = False
        self._demo = None
        self._library_check_at = 0.0
        self._library_request = None
        self.hotkeys = hotkeys.create_listener()
        self.meter = meter_mod.create_meter()
        self.beam = None
        self._beam_at = None
        self.tray = tray.create_tray(
            autostart=autostart.enabled(), can_autostart=autostart.available(),
            library_offline=self._library.offline if self._library else None)
        self.lyrics: Lyrics | None = None
        self.track_key = ""
        self.fetch_gen = 0
        self._workers = TrackWorkers()
        self._dj = dj.Player(self._library) if os.getenv("LYRICA_DJ_SETS") != "0" else None
        self.offset = 0.0 if self._library else config.saved_offset()
        self.line_index = -1

        self._views: dict[int, LineView] = {}
        self._glides: dict[int, motion.Glide] = {}
        self._targets: dict[int, float] = {}
        self._relay_hold: set[int] = set()
        self._incoming_fades: dict[int, tuple[int, float | None]] = {}
        self._header_text = None
        self._dragging = False
        self._drag_at = (None, None)
        self._press_at = (0, 0)
        self._press_y = 0
        self._moved = False
        self._pending_art = None
        self._shape_gen = 0
        self._shape_changed = threading.Event()
        self._identified = artwork.Release()
        self._backdrop_item = None
        self._backdrop_photo = None
        self._thumb_image = None
        self._thumb_photo = None
        self._card_text = None
        self._card_measured = None
        self._card_width = 0
        self._card_raw = None
        self._awaiting_seek: _PendingSeek | None = None
        self._static_mount_pending = False
        self._scale_gliding = False
        # A size chosen but not yet written down, and the timer that will write
        # it. See `_remember_size_later`.
        self._size_unsaved: float | None = None
        self._size_save_after: str | None = None
        self._hidden = False
        self._closing = False
        self._lyrics_state = LYRICS_UNKNOWN
        self._compact = False
        self._collapse = None
        self._views_width = 0
        self._echo = None
        self._echo_line = -1
        self._echo_side = 0
        self._echo_origin_lean = 0.0
        self._echo_target_lean = 0.0
        self._echo_words: list = []
        self._echo_fade_s = ECHO_FADE_S
        self._echo_opens = 0.0
        self._echo_ends = 0.0
        self._echo_blocked: tuple | None = None
        self._feather = config.sweep_feather()
        self._bloom = config.bloom_factor()
        self._growth = config.growth_factor()
        self._sides: dict = {}
        self._sides_of: Lyrics | None = None
        # A step, not an alignment: the reference pushes one voice to each edge,
        # which works in a full-height view and does not here, because this
        # panel's width comes from its own longest line — a short line aligned
        # outright ends up against the margin, and the eye crosses the whole
        # panel every time the singers trade.
        self._voice_step = config.voice_step()
        self._shown = Track(searched=True, lyrics_state=LYRICS_ABSENT)
        self._loading = self._shown
        self._fetching_key = ""
        self._cuts = sponsorblock.Cuts()
        self._cuts_checked = None
        self._cuts_discontinuous = False
        self._cut_fade_at: float | None = None
        self._outgoing_fade_at: float | None = None
        self._lyrics_fade_at: float | None = None
        self._lyrics_reveal_pending = False
        # The scene state the last wash was painted over. See
        # `_hold_text_scene_washed`.
        self._presented_scene: tuple | None = None

        # Before Tk exists: Tk reads the display metrics when the root window is
        # created, so declaring DPI awareness afterwards leaves it holding
        # virtualised numbers and every geometry it reports is off by the scale.
        # The display's own scale, times whatever size the user asked for. They
        # multiply because they are the same kind of quantity: both say how many
        # device pixels a designed unit is worth, and folding them together here
        # means every measurement downstream is scaled once, by one number.
        self._dpi_scale = chrome_mod.prepare()
        self._size = config.size_scale()
        scale_hint = self._dpi_scale * self._size

        self.root = tk.Tk()
        if sys.platform == "win32":
            self.root.withdraw()
        self.root.title("Lyrica")
        self.root.overrideredirect(True)
        if sys.platform == "win32":
            self.root.iconbitmap(str(APP_ICON))
        self.root.attributes("-topmost", True)

        # Chrome decides how the window composites, and everything visual
        # follows from that: glass adds light and needs no outline, keyed
        # replaces colour and cannot survive without one.
        self.chrome = chrome_mod.setup(self.root, scale_hint)
        self.palette = palette_mod.for_chrome(self.chrome)
        scale = self.chrome.scale

        self.width = self.chrome.px(WIDTH)
        self.height = self.chrome.px(HEIGHT)
        self.wrap = self.chrome.px(WRAP)
        self.row_gap = self.chrome.px(ROW_GAP)
        self.f_title = _scaled_font(FONT_TITLE, scale)
        self.f_artist = _scaled_font(FONT_ARTIST, scale)
        self.f_line = _scaled_font(FONT_LINE, scale)
        self.f_echo = _scaled_font(FONT_ECHO, scale)
        # Made once. Creating a Font is a round trip into Tk, and these were
        # being rebuilt on every tick just to measure a string.
        self._title_font = tkfont.Font(font=self.f_title)
        self._artist_font = tkfont.Font(font=self.f_artist)
        self.anchor_y = _anchor_y(self.height)

        # Clamped rather than computed and trusted: screen metrics and window
        # size can disagree about whether they are logical or device pixels, and
        # the failure is the overlay sitting half off the bottom of the screen.
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self._start_x = max(0, (sw - self.width) // 2)
        self._start_y = max(0, min(sh - self.height - self.chrome.px(80),
                                   sh - self.height))
        # Where it was left, if it was left anywhere reachable. Clamped rather
        # than trusted: a position saved on a monitor since unplugged is a
        # window nobody can see and nobody can drag back. Across the whole
        # desktop, not the primary screen, or a second monitor is unreachable.
        dleft, dtop, dwidth, dheight = chrome_mod.desktop_bounds(self.root)
        place, centre = config.saved_place(), config.saved_centre()
        if place is not None:
            wanted = (place[0] - self.width // 2, place[1])
        elif centre is not None:
            # Written before the vertical anchor was corrected; read the way it
            # was written so an upgrade keeps the position it had.
            wanted = (centre[0] - self.width // 2, centre[1] - self.height // 2)
        else:
            wanted = None
        if wanted is not None:
            self._start_x = max(dleft, min(wanted[0], dleft + dwidth - self.width))
            self._start_y = max(dtop, min(wanted[1], dtop + dheight - self.height))
        # The user's stable position is a horizontal centre and a top edge.
        # Size changes derive geometry from this anchor; they do not overwrite
        # it with the centre of whichever size happened to be visible last.
        self._place_anchor = (
            self._start_x + self.width // 2, self._start_y)
        chrome_mod.place(self.root, self._start_x, self._start_y,
                         self.width, self.height)

        self.canvas = tk.Canvas(self.root, width=self.width, height=self.height,
                                bg=self.chrome.background,
                                highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="both", expand=True)

        if sys.platform == "win32":
            from lyrica.chrome import windows
            windows.show_in_taskbar(self.root)
            self.root.deiconify()

        # Only now that the window is its final size: the region is in device
        # pixels and clips whatever it was applied to.
        self.root.update_idletasks()
        chrome_mod.shape(self.root, self.chrome, self.width, self.height)

        self._build_frame()
        self._bind()

    def _bind(self):
        for widget in (self.root, self.canvas):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._drag_end)
            widget.bind("<Button-3>", lambda e: self._close())
        self.root.bind("<Escape>", lambda e: self._close())
        self.root.bind("<plus>", lambda e: self._nudge(+0.25))
        self.root.bind("<minus>", lambda e: self._nudge(-0.25))
        self.root.bind("<KP_Add>", lambda e: self._nudge(+0.25))
        self.root.bind("<KP_Subtract>", lambda e: self._nudge(-0.25))
        # A whole second, for the scale a video intro works at.
        self.root.bind("<Control-plus>", lambda e: self._nudge(+1.0))
        self.root.bind("<Control-minus>", lambda e: self._nudge(-1.0))
        self.root.bind("<Return>", lambda e: self._align())
        self.root.bind("<Control-v>", lambda e: self._paste_mix())
        self.root.bind("<Control-m>", lambda e: self._toggle_mix_tag())
        self.root.bind("<Control-d>", lambda e: self._toggle_demo())
        # Size. These are the fallback: they need the overlay focused, which
        # means clicking it, which seeks. The global shortcuts are what anyone
        # actually uses on Windows; this is what a platform without them gets.
        # Several spellings per direction because which one arrives depends on
        # the keyboard — `plus` needs Shift on most layouts, so `equal` is the
        # key under the finger, and the numeric pad sends its own names again.
        #
        # `<Control-plus>` and `<Control-minus>` are deliberately not among
        # them. They are the whole-second nudge bound above, and `bind` replaces
        # rather than adds, so listing them here quietly took that nudge away:
        # the combination the README documents as a whole second of sync resized
        # the panel instead, and a whole second was unreachable. Splitting them
        # by name is the rule that keeps holding — `plus` and `minus` are the
        # offset, with Control and without it, and every other spelling is the
        # size — and it costs the size keys nothing that Control is not already
        # a modifier for: `Ctrl` `=` is still the key under the finger going up,
        # and the pad still covers both directions on any layout.
        for sequence in ("<Control-equal>", "<Control-KP_Add>"):
            self.root.bind(sequence, lambda e: self._resize(+SIZE_STEP))
        for sequence in ("<Control-underscore>", "<Control-KP_Subtract>"):
            self.root.bind(sequence, lambda e: self._resize(-SIZE_STEP))
        self.root.bind("<Control-0>", lambda e: self._resize_to(1.0))

    # What a size request means, as (absolute size, step). A base of `None` is
    # "from wherever the panel is now"; `reset` is the one that names a size
    # outright, which is why it cancels whatever was asked for before it in the
    # same burst. Kept apart from `ACTIONS` because these are folded rather than
    # dispatched — see `_drain_actions`.
    SIZE_ACTIONS: ClassVar[dict] = {
        "bigger": (None, +SIZE_STEP),
        "smaller": (None, -SIZE_STEP),
        "reset": (1.0, 0.0),
    }

    ACTIONS: ClassVar[dict] = {
        "toggle": lambda self: self._toggle_visible(),
        "show": lambda self: self._show_from_launcher(),
        "quit": lambda self: self._close(),
        "autostart": lambda self: self._toggle_autostart(),
        # Named with nothing to call. This table is also the list of actions the
        # shortcut table and the tray menu are checked against, so the size ones
        # have to appear in it; giving them a handler as well would be a second
        # definition of a size step that nothing ever reaches.
        **dict.fromkeys(SIZE_ACTIONS),
    }

    def _close(self) -> None:
        """Ask for the overlay to go away, without pulling it out from under us.

        Destroying the root where the request arrives is what a shortcut or a
        tray click used to do, and both are drained from inside the tick — so
        the rest of that tick carried on measuring text and recolouring a canvas
        that no longer existed, throwing TclError from an `after` callback. The
        request is recorded here and acted on at the top of the loop, where
        nothing follows it.
        """
        # Before the loop stops, because the deferred write is scheduled on that
        # loop: a size chosen and then quit within `SIZE_SETTLE_MS` would have
        # its timer destroyed along with the root and be forgotten. Losing the
        # last size on exit is the one regression deferring it could cause, so
        # every way out flushes — here for the ordinary quit, and again after
        # `mainloop` returns for the ways that never reach this method.
        self._flush_size()
        self._closing = True

    def _drain_actions(self) -> None:
        """Act on whatever the shortcuts and the tray icon asked for.

        Both name the same actions, so neither has to be told what the other
        can do. Drained on the tick rather than delivered from the threads that
        produced them: everything these touch is a Tk widget, and Tk is only
        safe on the thread that made it.

        The size requests in a burst are folded into one. A poll hands back
        everything that has queued since the last tick, and each step used to be
        a whole `_apply_scale` — a settings write, a new clip region, the ring
        rebuilt, every view destroyed and the cover derived again, 35-45 ms —
        with no frame drawn between them, so N presses painted N-1 sizes that
        nobody could see. Crossing 0.6 to 2.0 is fourteen of them: half a second
        of a panel that does not answer, for one visible result.

        Everything else keeps the order it was pressed in, and a pending size
        goes in before it rather than being carried past it, so a burst still
        happens in the sequence it was asked for.
        """
        base: float | None = None       # named by `reset`, which cancels the rest
        step = 0.0

        def apply_size() -> None:
            nonlocal base, step
            if base is None and step == 0.0:
                return
            self._resize_to((self._size if base is None else base) + step)
            base, step = None, 0.0

        for source in (self.hotkeys, self.tray):
            for action in source.poll():
                size = self.SIZE_ACTIONS.get(action)
                if size is not None:
                    if size[0] is None:
                        step += size[1]
                    else:
                        base, step = size
                    continue
                handler = self.ACTIONS.get(action)
                if handler:
                    apply_size()
                    handler(self)
        apply_size()

    def _toggle_autostart(self) -> None:
        state = autostart.set_enabled(not autostart.enabled())
        self.tray.set_autostart(state)

    def _build_frame(self):
        """The parts that never move: the card.

        There is no edge highlight. It was built on the belief that this
        surface only ever adds light, so a dim grey could not darken anything.
        Sampling the actual pixels disproved that: against a plate reading 58,
        the highlight's own rows measured 67, 50 and 35 — the lower two are
        darker than what they sit on, which is why the top edge looked like a
        badly drawn black line rather than a soft one.

        Correcting the levels would have kept a decoration that has now caused
        two visible faults. Removing it is the smaller thing on screen and the
        smaller thing to explain.
        """
        # The card: cover, title beside it, artists under the title. Laid out
        # left to right but centred as a group, so it stays put while its own
        # contents change width from song to song.
        self._card_y = self.chrome.px(14)
        self._thumb_size = self.chrome.px(THUMB_SIZE)
        self._thumb_item = self.canvas.create_text(
            0, 0, text="♪", font=self.f_title, fill=self.palette.artist, state="hidden")
        self._title_item = self.canvas.create_text(
            0, 0, text="", anchor="w", font=self.f_title, fill=self.palette.title)
        self._artist_item = self.canvas.create_text(
            0, 0, text="", anchor="w", font=self.f_artist, fill=self.palette.artist)

        self._dj_header = dj_card.Header(self.canvas)

        # Laid before the card and the lines so it can never sit on top of a
        # word; it lives at the very edge, where nothing else is drawn.
        if config.beam_on() and self.chrome.washed:
            # The half of the border that falls outside the window needs a
            # window of its own to fall onto, because this one is clipped to a
            # one-bit rounded rectangle and light does not have edges. None is
            # still a working border — the inward half of it, ending where it
            # always used to.
            self.beam = beam_mod.Beam(self.canvas, self.width, self.height,
                                      self.chrome.px(chrome_mod.CORNER_RADIUS),
                                      self.chrome.scale,
                                      config.beam_intensity(),
                                      glow=chrome_mod.glow_surface(self.root))
            self.beam.place(self.root.winfo_x(), self.root.winfo_y())

        # Lyrics must be gone before they reach the card. Without this the
        # outermost line arrives at the top still faintly visible and overlaps
        # it, and the card is the one thing on screen that never moves.
        self._content_top = self._card_y + self._thumb_size + self.chrome.px(12)

    def _lay_out_card(self, title: str, artists: str) -> None:
        """Place the card's parts and centre the group."""
        if getattr(self, "_dj_header", None) and self._shown.mix:
            self._dj_header.layout(self)
            return
        gap = self.chrome.px(10)
        title_font, artist_font = self._title_font, self._artist_font
        # Measured once per pair of strings at a given scale. `measure` is a
        # round trip into Tk for an answer that cannot change while the words
        # and the font do not, and this runs on every frame of a resize — where
        # the scale is fixed, so the short-circuit still holds through one.
        #
        # The scale is in the key rather than invalidated from `_apply_scale`,
        # because a cache only the resize path knows to clear is a cache that
        # will one day be missed, and this one was: `_apply_scale` dropped the
        # other two card caches and never this one, so every resize centred the
        # card on a width measured at the previous font.
        key = (title, artists, self.chrome.scale)
        if key != self._card_measured:
            self._card_measured = key
            self._card_width = max(title_font.measure(title),
                                   artist_font.measure(artists))
        # The cover's space is reserved whether or not it has arrived, so the
        # card does not shuffle sideways the moment it does.
        cover = self._thumb_size + gap

        # Centred in the panel, and free to be again. The trembling this went
        # through was never the centring: it was the *window* travelling left to
        # hold its own centre while the card travelled right inside it by
        # exactly as much, two movers applied by two different things that had
        # to cancel in the same repaint. The window holds its left edge through
        # a move now, so the card is the only thing moving and has nothing to
        # cancel against — it simply slides to the middle as the panel opens,
        # and back to the margin as it shuts.
        #
        # Halved the same way the window's is anyway, so the two agree at every
        # width instead of disagreeing by a pixel on the odd ones.
        block = self._thumb_size + gap + self._card_width
        left = max(self.chrome.px(12), self.width // 2 - block // 2)
        top = self._card_y

        self.canvas.coords(self._thumb_item, left + self._thumb_size // 2,
                           top + self._thumb_size // 2)
        # Placed from the number that was just computed, not read back out of
        # the canvas. Asking where the slot ended up is a round trip whose
        # answer can lag by a frame, which put the cover a step behind the box
        # it belongs in every time the panel was moving.
        if self._thumb_image is not None:
            self.canvas.coords(self._thumb_image, left, top)
        text_x = left + cover
        # Both text rows share the cover's vertical centre, so the pair reads as
        # one block rather than as two lines that happen to sit near a square.
        mid = top + self._thumb_size / 2
        self.canvas.coords(self._title_item, text_x,
                           mid - artist_font.metrics("linespace") / 2)
        self.canvas.coords(self._artist_item, text_x,
                           mid + title_font.metrics("linespace") / 2)

    # --- interaction ---
    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()
        self._drag_at = (self.root.winfo_x(), self.root.winfo_y())
        self._press_at = (e.x_root, e.y_root)
        self._press_y = e.y
        self._moved = False
        self._dragging = True
        # The blur is *not* dropped here. Doing it on the press meant every
        # click flashed the panel, including clicks meant only to seek — the
        # window changed colour for the length of a tap. It waits until the
        # pointer has actually travelled.

    def _drag_move(self, e):
        x, y = e.x_root - self._dx, e.y_root - self._dy
        if (x, y) == self._drag_at:
            return          # motion events repeat; moving to where we already are stutters
        self._drag_at = (x, y)
        # A hand never holds perfectly still, so a few pixels of travel is still
        # a click. Without the slack, seeking would almost never fire.
        px, py = self._press_at
        if not self._moved and (abs(e.x_root - px) > CLICK_SLACK
                                or abs(e.y_root - py) > CLICK_SLACK):
            self._moved = True
            # Now it is a drag rather than a click, so the blur can go.
            if SUSPEND_GLASS_WHILE_DRAGGING:
                chrome_mod.suspend_effects(self.root, self.chrome, True)
        chrome_mod.move(self.root, x, y)
        if self.beam is not None:
            # The cheaper of the two moves: the light outside the panel has
            # not changed, only where it is. Photographed mid-drag, the panel
            # sits exactly in the middle of its own light.
            self.beam.follow(x, y)

    def _remember_where(self) -> None:
        """Keep the horizontal middle and the top edge — the two that survive.

        Not the corner, because the window has two widths and a corner is only
        true for the one it was taken at. Not the vertical middle either, and
        that half was wrong until review caught it: a collapse holds the *top*
        so the card does not move, so a middle saved while the panel was
        compact belonged to a 114 px window and reopening at 375 put it 130 px
        too high.
        """
        x, top = self._drag_at
        if x is None or top is None:
            x, top = self.root.winfo_x(), self.root.winfo_y()
        self._place_anchor = (x + self.width // 2, top)
        config.save_place(*self._place_anchor)

    def _drag_end(self, _e):
        was_dragging = self._moved
        self._dragging = False
        if was_dragging and SUSPEND_GLASS_WHILE_DRAGGING:
            chrome_mod.suspend_effects(self.root, self.chrome, False)
        if not self._moved:
            self._seek_to_line_at(self._press_y)
            return
        # Written when the hand stops, not while it moves: a drag issues
        # hundreds of positions and only the last one is a decision.
        self._remember_where()
        self._follow_monitor_dpi()

    def _follow_monitor_dpi(self) -> None:
        """Take the scale of the monitor the panel was dropped on.

        The display scale is read once, before Tk exists, and it is the
        primary screen's. Declaring per-monitor awareness is what stops Windows
        stretching the window for us, so on a desk whose screens disagree the
        panel keeps the pixel count of the screen it left: physically half
        again too small crossing 120 dpi to 144, and answered by reaching for
        the size keys — a resize to undo a resize nobody asked for.

        Asked when the hand lets go rather than watched for. Intercepting
        `WM_DPICHANGED` means subclassing Tk's window procedure, which is a
        great deal of machinery for a question that only has a new answer when
        the window has just been carried somewhere, and this is already the
        point where a drag becomes a decision.

        `None` is Windows declining to say, and is not the same as 96 dpi. The
        scale already in hand is right until something proves otherwise, so an
        unanswered question changes nothing — flattening the refusal to 1.0
        would turn a correct 1.25 into a visibly small panel.
        """
        scale = chrome_mod.dpi_for_window(self.root)
        if scale is None or abs(scale - self._dpi_scale) < 1e-6:
            return
        logger.info("display scale %.2f -> %.2f", self._dpi_scale, scale)
        self._dpi_scale = scale
        # Through the same path the size keys take, so the panel travels to its
        # corrected size instead of appearing at it under the cursor that just
        # dropped it.
        self._apply_scale(glide=True)

    def _toggle_demo(self):
        self._demo = None if self._demo else dj_demo.Demo(time.monotonic())

    def _video_for_mix(self, snap: Snapshot, *, display=False) -> str:
        if (not self._dj or not snap.ok or snap.session_ambiguous
                or not browser_family(snap.app)):
            return ""
        request = self._library_observation(snap)
        if request and request["source"] == "youtube" and request["external_id"]:
            return request["external_id"]
        # Exact local metadata can display known sets without granting seek or edit rights.
        if display and (not request or request["source"] in ("", "youtube")):
            return dj_catalog.local_id(snap)
        return ""

    def _toggle_mix_tag(self):
        if not self._demo:
            video = self._video_for_mix(self.reader.snapshot)
            if video:
                self._dj.toggle_tag(video)

    def _observe_mix(self, snap: Snapshot) -> dj.Slot | None:
        video = self._video_for_mix(snap, display=True)
        reading = self._dj_recognition
        duration = snap.duration
        previous = self._loading.snapshot
        # Browsers can drop the video ID while pausing, seeking or resampling. Keep
        # the existing display only. Controls still require _video_for_mix.
        if (not video and self._dj.video_id and snap.ok and not snap.session_ambiguous
                and self._loading.mix
                and snap.playback_key() == previous.playback_key()
                and (not snap.duration or abs(snap.duration - previous.duration) <= 1)
                and (self._library_request or {}).get("source", "") in ("", "youtube")):
            video = self._dj.video_id
            reading = self._dj.reading
            duration = duration or previous.duration
        if not video:
            if self._dj.video_id:
                self._dj.reset()
            # OS metadata alone can identify a set, never a specific upload.
            # Leave the player unbound and skip all listing and history work.
            if (not snap.ok or snap.session_ambiguous or not browser_family(snap.app)
                    or (self._library_request or {}).get("source", "") not in ("", "youtube")
                    or duration < 1200 or not dj.likely_set(snap.title, duration, snap.artist)):
                return None
            slot = self._loading.mix
            if (slot and slot.key == "browser/set" and previous.duration == duration
                    and previous.playback_key() == snap.playback_key()):
                return slot
            return dj.Slot("browser/set", dj.Segment(0, duration, "DJ set", ""),
                           ready=True, status="DJ set · No video ID")
        previous_candidate = self._dj.candidate
        mix = self._dj.observe(video, snap.title, duration, snap.live_position(),
                               self._dj_chapters, reading, channel=snap.artist,
                               tagged=self._dj_tagged)
        candidate = self._dj.candidate
        if candidate and candidate is not previous_candidate and artwork.available():
            self._dj.prepare_covers(candidate, max(600, self._thumb_size * 4),
                                    self._shape_gen, self._art_builder())
        return mix

    def _paste_mix(self):
        if self._demo:
            return
        snap = self.reader.snapshot
        video = self._video_for_mix(snap)
        if not video:
            return
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        if not self._dj.import_text(video, snap.duration, text):
            logger.info("No timed DJ chapters found")

    def _recording_position(self, at: float) -> float:
        mix = self._shown.mix
        return mix.song.position(at) if mix else self._cuts.to_song(at)

    def _song_position(self, snap: Snapshot) -> float:
        pending = self._awaiting_seek
        return self._recording_position(pending.video if pending else snap.live_position())

    def _advance_seek(self, snap: Snapshot) -> None:
        pending = self._awaiting_seek
        if pending is None:
            return
        if not snap.ok or snap.playback_key() != self._shown.snapshot.playback_key():
            self._awaiting_seek = None
            return
        now = time.monotonic()
        pending.video += (now - pending.updated_at) * pending.rate
        pending.updated_at = now
        pending.rate = getattr(snap, "playback_rate", 1.0) if snap.playing else 0.0
        # Compare recording clocks. Only the renderer adds the manual offset.
        reported = self._recording_position(snap.live_position())
        if (now >= pending.deadline
                or abs(reported - self._recording_position(pending.video)) <= SEEK_SETTLED_S):
            self._awaiting_seek = None
            self._static_mount_pending = True

    def _mix_is_current(self, *, local_offset=False) -> bool:
        snap = self.reader.snapshot
        mix = self._shown.mix
        return (self._shown is self._loading and mix is not None
                and snap.playback_key() == self._shown.snapshot.playback_key()
                and mix.song.title and not snap.session_ambiguous
                and self._video_for_mix(snap, display=local_offset) == self._dj.video_id
                and mix.song.start <= snap.live_position() < mix.song.end)

    def _seek_to_line_at(self, y: int) -> None:
        """Jump to whichever line was clicked, if the player will allow it."""
        if self._shown is not self._loading:
            return
        lyr = self.lyrics
        if lyr is None or not lyr.synced:
            return
        for index, view in self._views.items():
            if view.y <= y <= view.y + view.height and index < len(lyr.lines):
                target = lyr.lines[index][0] - self.offset
                video = self._cuts.to_video(target)
                if self._shown.mix:
                    if not self._mix_is_current():
                        return
                    video = self._shown.mix.song.seek(target, self.reader.snapshot.live_position())
                    if video is None:
                        return
                self._request_seek(max(0.0, video))
                return

    def _request_seek(self, destination: float) -> None:
        gen, snapshot = self._shown.gen, self._shown.snapshot
        seek = self.reader.seek

        def request(_cancelled):
            if seek(destination, snapshot):
                return WorkerResult(gen, "seek", (destination, time.monotonic()))
            return None

        self._workers.submit("seek", request)

    def _go_to_line(self, index: int, lyr: Lyrics, *, animate: bool | None = None) -> None:
        """Make `index` the current line, animating when the move is small."""
        previous_index = self.line_index
        step = abs(index - previous_index) if previous_index >= 0 else None
        self.line_index = index
        # If this row first appeared as a preview, it is the same LineView now
        # becoming active. Its entrance fade must stop owning the colour while
        # its existing canvas items continue their rise into the active slot.
        self._incoming_fades.pop(index, None)
        indices = self._visible_indices(len(lyr.lines))
        self._ensure_views(indices, lyr)
        self._ensure_backing_height()
        move = should_animate(step, self._dragging) if animate is None else animate
        previous = self._views.get(previous_index)
        active = self._views.get(index)
        self._relay_hold = (
            {previous_index, index}
            if (move and step == 1 and previous is not None and active is not None
                and previous.height > previous.line_height
                and active.height > active.line_height)
            else set())
        self._retarget(indices, animate=move)
        self._restyle(indices)

    def _nudge(self, dt: float):
        snap = self.reader.snapshot
        if self._demo:
            if self._shown.can_sync and self._shown.mix and self._shown.mix.key.startswith("demo/"):
                self.offset = self._shown.offset = self.offset + dt
            return
        if self._shown.mix or self._loading.mix:
            self._set_offset(self.offset + dt)
            return
        if self._library and snap.ok and snap.library_pending:
            # Key events may precede the next display tick. Start this edit at
            # the new song's offset rather than adding to the outgoing song.
            self._observe_source_track(snap)
            self._set_offset(self._loading.offset + dt, track=self._loading)
            return
        self._set_offset(self.offset + dt)

    def _align(self):
        """Take this moment as the song's first line.

        A video with an intro runs ahead of a lyric timeline written for the
        release, and the gap is whole seconds — one measured video was twenty.
        Nothing in the metadata says how many: every synced record for that song
        starts at 00:02.17 whatever duration it claims, so the timeline is the
        release's and the intro is invisible to it. Correcting twenty seconds a
        quarter at a time is eighty keypresses; the position the video is at when
        the first words are sung is the whole answer, in one.
        """
        lyr = self.lyrics
        snap = self.reader.snapshot
        if lyr is None or not lyr.lines or not snap.ok:
            return
        # Manual alignment must use the actual player, even during seek preview.
        self._set_offset(lyr.lines[0][0] - self._recording_position(snap.live_position()))

    def _set_offset(self, seconds: float, *, track: Track | None = None):
        target = track or self._shown
        if target.lyrics_state == LYRICS_ABSENT or (target.lyrics and target.lyrics.instrumental):
            return
        if not config.valid_offset(seconds):
            return
        if self._shown.mix or self._loading.mix:
            if not target.can_sync or not self._mix_is_current(local_offset=True):
                return
            config.save_offset(seconds, self._shown.mix.key)
            self._shown.offset = seconds
        elif self._library:
            snap = self.reader.snapshot
            track = track or self._shown
            if (not snap.ok or track is not self._loading or not track.library_request
                    or snap.playback_key() != track.snapshot.playback_key()
                    or self._library_observation(snap) != track.library_request):
                return
            track.offset = seconds
            track.offset_edited = True
            self._library.edit(track.library_request, track.edit_session, round(seconds * 1000))
            if track is not self._shown:
                return
        else:
            config.save_offset(seconds, self.track_key)
        self.offset = seconds

    # --- collapsing to the card ---
    def _card_span(self) -> int:
        """How wide the card's own contents are, cover and text together.

        Measured rather than assumed, because it is the song title that decides
        it and that changes with every track.
        """
        title, artists = self._card_text or ("", "")
        text = max(self._title_font.measure(title),
                   self._artist_font.measure(artists))
        return self._thumb_size + self.chrome.px(10) + text

    def _target_size(self) -> tuple[int, int]:
        """What the window should be, given whether there are lyrics to show.

        Compact hugs the card: its height is the cover plus the same margin
        under it as above, and its width follows the title rather than being
        fixed, so a short name gets a small panel instead of a wide one with
        space nobody is using.
        """
        full = (self.chrome.px(WIDTH), self.chrome.px(HEIGHT))
        if not self._compact:
            return full[0], max(full[1], self._backing_min_height())
        height = self._card_y * 2 + self._thumb_size
        if self._shown.mix:
            return self.chrome.px(640), height
        width = self._card_span() + self.chrome.px(12) * 2
        return (max(self.chrome.px(COMPACT_MIN_WIDTH), min(width, full[0])),
                height)

    def _want_compact(self) -> bool:
        if self._shown.mix:
            return self._lyrics_state != LYRICS_PRESENT
        # An offline library may keep retrying for the entire song. Release
        # the empty space without marking the lookup complete: CARD_ONLY
        # still needs to reveal any lyrics that arrive after reconnection.
        if (self._lyrics_state == LYRICS_UNKNOWN and self._shown.scene == SCENE_CARD_ONLY
                and time.monotonic() >= self._shown.compact_at):
            return True
        return compact_target(self._lyrics_state, self._compact)

    def _retarget_size(self, animate: bool = True) -> None:
        """Start moving toward the size the current state calls for.

        Driven by the size rather than by the state. Comparing states instead
        was correct about *when* to collapse and blind to the compact panel's
        width, which is measured from the card: two lyric-less tracks in a row
        left the second one wearing the first one's width, so a long title was
        truncated inside a panel sized for a short one.
        """
        compact = self._want_compact()
        if compact and not self._compact:
            self._backing_height = 0
        self._compact = compact
        target = self._target_size()
        if self._collapse is not None and self._collapse[2:4] == target:
            # Already on its way there. Re-arming would rebuild the animation
            # with a fresh start time on every tick, which pins it at its first
            # frame and leaves the window exactly where it began.
            return
        if (self.width, self.height) == target:
            self._collapse = None
            return
        if not animate:
            self._collapse = None
            self._resize_window(*target)
            return
        # The left edge, held for the whole move, and taken once. Holding the
        # centre meant the window travelled left while the card travelled right
        # inside it by exactly as much — two movers, applied by two different
        # things, that have to cancel in the same repaint to look still. The
        # arithmetic cancelled and the repaints did not, and the card shook.
        # Nothing cancels now: the window stays where it is and unfolds to the
        # right, and the only thing moving is the card finding its place.
        self._collapse = (self.width, self.height, *target, time.monotonic(),
                          self.root.winfo_x(), self.root.winfo_y(),
                          self.chrome.scale)
        # One region for the whole move, big enough for either end of it. A
        # region wider than the window clips nothing, so the panel is never cut
        # short of itself; the corners are square while it travels and rounded
        # again the moment it lands.
        chrome_mod.shape(self.root, self.chrome,
                         max(self.width, target[0]), max(self.height, target[1]))

    def _advance_collapse(self) -> bool:
        """Move one frame along the collapse. True while it is still going."""
        if self._collapse is None:
            return False
        from_w, from_h, to_w, to_h, started, left, top, from_scale = self._collapse
        elapsed = (time.monotonic() - started) * 1000
        done = elapsed >= COLLAPSE_MS
        t = motion.cubic_bezier(1.0 if done else elapsed / COLLAPSE_MS,
                                motion.RESIZE_CURVE)
        # The ring is the one thing that can follow a scale the whole way. Its
        # widths and its corner are arithmetic, so they take the same curve the
        # window does; the text cannot, because Tk font sizes are integers and
        # the staircase that produces is the reason word growth is drawn from
        # images in the first place. So the border travels and the words wait.
        radius = None
        if from_scale != self.chrome.scale:
            live = from_scale + (self.chrome.scale - from_scale) * t
            radius = max(1, round(chrome_mod.CORNER_RADIUS * live))
            if self.beam is not None:
                self.beam.set_scale(live)
        height = round(from_h + (to_h - from_h) * t)
        if self._shown.mix and from_scale == self.chrome.scale:
            top += from_h - height
        self._resize_window(round(from_w + (to_w - from_w) * t),
                            height, settling=done,
                            anchor=(left, top), radius=radius)
        if not done:
            return True
        self._collapse = None
        self._scale_gliding = False
        return False

    def _resize_window(self, width: int, height: int,
                       settling: bool = True,
                       anchor: tuple | None = None,
                       radius: int | None = None) -> None:
        """Put the window at a size, keeping the card exactly where it is.

        The top edge and the horizontal centre are held. The card lives at the
        top, so anchoring there means the one thing still on screen does not
        move while everything below it goes away.

        `radius` is the corner the ring is drawn to, for a move that is also
        changing scale; the panel's own corner comes from the clip region and
        is square for the whole of a move anyway.
        """
        if (width, height) == (self.width, self.height) and not settling \
                and radius is None:
            # Two frames of a curve can round to the same pixel. Skipping the
            # work is right for a move that is only travelling, and wrong for
            # the frame that lands — that one still owes the window its exact
            # clip region — and wrong while a scale is moving, which changes
            # the ring even when the window has not caught up.
            return
        old_centre = (self.root.winfo_x() + self.width // 2,
                      self.root.winfo_y() + self.height // 2)
        # A move in progress passes its own anchor: the left edge it started
        # from, held for the whole of it. Anything else is a one-off, and keeps
        # the horizontal centre — a panel that changes size once should stay
        # where it looked like it was.
        if anchor is None:
            keep = self.root.winfo_x() + self.width // 2 - width // 2
            top = self.root.winfo_y()
        else:
            keep, top = anchor
        self.width, self.height = width, height
        self.anchor_y = _anchor_y(self.height)
        # Clamp against the monitor that already owns the panel, including its
        # lower edge.  The old code guarded only the top and horizontal virtual
        # desktop: a compact card parked near the taskbar expanded downward off
        # screen, leaving the current row clipped at the edge and the upcoming
        # row wholly outside the monitor even though both were valid on-canvas.
        edge, dtop, dwidth, dheight = chrome_mod.monitor_bounds(
            self.root, *old_centre)
        x = max(edge, min(keep, edge + dwidth - width))
        top = max(dtop, min(top, dtop + dheight - height))
        chrome_mod.place(self.root, x, top, width, height)
        self.canvas.configure(width=width, height=height)
        # The border is rebuilt every frame, because it is geometry and not
        # decoration: its segments are laid out for a particular width, so one
        # left behind stays drawn around the panel's old outline while the panel
        # grows away from it — which reads as the border sliding left. It costs
        # about a millisecond and a half, which is affordable; the two below
        # were what took a resize frame to 30.8 ms against a budget of 16.
        if self.beam is not None:
            self.beam.reshape(width, height,
                              self.chrome.px(chrome_mod.CORNER_RADIUS)
                              if radius is None else radius)
            # After the reshape, never before: the surface outside the panel is
            # sized from the geometry that was just built, and placing it first
            # would present the previous frame's light at this frame's position.
            self.beam.place(x, top)
        if settling:
            # `SetWindowRgn` repaints the whole window synchronously and is most
            # of that cost on its own. It cannot simply be left stale either,
            # because it is what the window is *clipped to*: held at the shape
            # the panel was leaving, it showed a small box at the new left edge
            # that snapped open on landing. A region larger than the window
            # clips nothing, so `_retarget_size` sets one big enough for the
            # whole move before it starts, and this puts the exact one back.
            chrome_mod.shape(self.root, self.chrome, width, height)
            self.root.update_idletasks()
        title, artists = self._card_text or ("", "")
        self._lay_out_card(title, artists)
        self._place_thumb()
        # The anchor moved, so the lines have to. `_retarget` is otherwise only
        # reached from `_go_to_line`, so a column placed against the compact
        # anchor at the start of an expansion stayed there for the whole growth
        # — the active line drawn over the card, its neighbours above
        # `_content_top` and painted invisible, until the next lyric arrived.
        if self._views and self.line_index in self._views:
            self._retarget(sorted(self._views), animate=False)
            # Position and presentation are one geometry-dependent state.
            # An upcoming row may have been hidden while the panel was compact;
            # moving it into the expanded canvas without restyling leaves its
            # Tk items hidden until that row becomes active.
            self._restyle()

    # --- showing and hiding ---
    def _show_from_launcher(self) -> None:
        if self._hidden:
            self._toggle_visible()
        else:
            self.root.deiconify()
        self.root.lift()

    def _toggle_visible(self) -> None:
        """Put the overlay away, or bring it back.

        Hidden rather than closed. `Esc` and right click destroy the window,
        which is the right answer for "I am done" and the wrong one for "not
        during this call" — there is no way back from it but relaunching.
        """
        self._hidden = not self._hidden
        if self._hidden:
            self.root.withdraw()
            # It is a separate window, so `withdraw` says nothing to it. Left
            # out of this it would be the only thing still on screen: a ring of
            # light round a panel that is not there.
            if self.beam is not None:
                self.beam.visible(False)
            chrome_mod.hold_timer_resolution(False)
            logger.info("overlay hidden")
            return

        chrome_mod.hold_timer_resolution(True)
        self.root.deiconify()
        # Re-asserted rather than assumed. Mapping a window again puts it back
        # in the z-order as an ordinary one, so without this it returns *behind*
        # whatever was in front — which looks exactly like the shortcut having
        # done nothing at all.
        self.root.attributes("-topmost", True)
        self.root.update_idletasks()
        chrome_mod.shape(self.root, self.chrome, self.width, self.height)
        if self.beam is not None:
            # Both halves of the same re-assertion. Mapping a window again puts
            # it back in the z-order as an ordinary one, so the companion has to
            # be told again where it belongs — under the panel — as well as that
            # it exists.
            self.beam.visible(True)
            self.beam.behind(chrome_mod.window_handle(self.root))
            self.beam.place(self.root.winfo_x(), self.root.winfo_y())
        # Nothing was drawn while it was away, so whatever line is playing now
        # is not the one on screen. Forgetting which it was makes the next tick
        # place them without animating, rather than gliding through however many
        # lines went past while nobody was looking.
        self.line_index = -1
        logger.info("overlay shown")

    # --- size ---
    def _resize(self, delta: float) -> None:
        self._resize_to(self._size + delta)

    def _resize_to(self, size: float) -> None:
        size = round(config.clamp_size(size), 2)
        if abs(size - self._size) < 1e-6:
            return          # already at the limit; rebuilding would only flicker
        self._size = size
        self._remember_size_later(size)
        self._apply_scale(glide=True)

    def _remember_size_later(self, size: float) -> None:
        """Write the chosen size down once the size stops changing.

        Same rule as the window position, which `config` states in as many
        words: settings are written when a hand stops moving rather than in a
        loop. A drag has a button release to say when that is; the size keys
        have nothing, so the timer is restarted by each press and only the press
        nobody follows gets as far as the disk.

        `save_size` itself is unchanged and still the only writer — what moves
        is when it runs, off the render tick, where a settings file in a synced
        folder was charging the frame for someone else's I/O.
        """
        self._size_unsaved = size
        if self._size_save_after is not None:
            self.root.after_cancel(self._size_save_after)
        self._size_save_after = self.root.after(SIZE_SETTLE_MS, self._flush_size)

    def _flush_size(self) -> None:
        """Write a size that is still owed to the disk, if there is one.

        Safe to call twice and safe to call with the root already gone: it
        cancels its own timer and touches nothing but `config`.
        """
        if self._size_save_after is not None:
            try:
                self.root.after_cancel(self._size_save_after)
            except tk.TclError:         # the interpreter is already gone
                pass
            self._size_save_after = None
        if self._size_unsaved is None:
            return
        size, self._size_unsaved = self._size_unsaved, None
        config.save_size(size)

    def _apply_scale(self, glide: bool = False) -> None:
        """Rebuild every measurement against the new scale.

        Everything the layout knows is derived from `chrome.px()` and the
        scaled fonts, so this recomputes exactly the same things `__init__`
        did — which is the reason it can be this short, and the reason to keep
        the two lists next to each other if either ever grows.

        `glide` hands the window and the ring to the collapse animation
        instead of putting them at the new size outright. Only those two can
        take the journey: they are arithmetic, and the ring is cheap to relay
        now that it is pooled rather than rebuilt. The words cannot, so they
        are rebuilt once when it lands.
        """
        was = (self.width, self.height, self.chrome.scale)
        scale = self._dpi_scale * self._size
        self.chrome = replace(self.chrome, scale=scale)

        old_centre = (self.root.winfo_x() + self.width // 2,
                      self.root.winfo_y() + self.height // 2)
        # Where the panel *is*, not where it was last dragged to. Those are the
        # same thing only until something moves it without a hand: a compact
        # card expanding into a lyric panel takes its own anchor, and either can
        # be pulled off its top by a monitor edge. Growing from the remembered
        # drag instead moved the panel out from under the eye watching it — and
        # made a press of `+` followed by a press of `-` land somewhere the
        # panel had never been.
        #
        # The trade is that a clamp is no longer temporary: grow until the
        # bottom edge stops it, shrink again, and the panel stays where the edge
        # left it rather than springing back down. That is the half worth
        # keeping — the panel is visibly against the edge, so staying there is
        # what the screen already shows.
        place = (self.root.winfo_x() + self.width // 2, self.root.winfo_y())
        self.wrap = self.chrome.px(WRAP)
        self.row_gap = self.chrome.px(ROW_GAP)
        self.f_title = _scaled_font(FONT_TITLE, scale)
        self.f_artist = _scaled_font(FONT_ARTIST, scale)
        self.f_line = _scaled_font(FONT_LINE, scale)
        self.f_echo = _scaled_font(FONT_ECHO, scale)
        self._title_font = tkfont.Font(font=self.f_title)
        self._artist_font = tkfont.Font(font=self.f_artist)
        self._card_y = self.chrome.px(14)
        self._thumb_size = self.chrome.px(THUMB_SIZE)
        self._content_top = self._card_y + self._thumb_size + self.chrome.px(12)
        # After the fonts and the cover, because a compact panel's width is
        # measured from the card and both have just changed. A collapse in
        # flight is abandoned: it was interpolating toward a size from the old
        # scale, and its destination no longer exists.
        self._collapse = None
        target = self._target_size()

        # Grow or shrink from the last place the user chose: horizontal centre
        # and top edge. The old on-screen centre selects the current monitor;
        # the saved place remains the anchor even when a larger size has to be
        # temporarily clamped at an edge.
        x, y = chrome_mod.place_in_monitor(
            self.root, place, target, old_centre)
        if glide and target != was[:2]:
            # Landed on the same corner it would have jumped to, so the move
            # arrives exactly where the jump did and nothing drifts. One region
            # for the whole of it, big enough for either end — the same trick
            # `_retarget_size` uses, and the reason the panel's own corners are
            # square while it travels. The ring keeps its rounded ones, and is
            # now the only thing drawing them.
            chrome_mod.shape(self.root, self.chrome,
                             max(was[0], target[0]), max(was[1], target[1]))
            self._collapse = (*was[:2], *target, time.monotonic(), x, y, was[2])
            # Nothing is written into the column while it travels. The lines
            # below have already been destroyed for the new fonts, and letting
            # the next tick lay them out again would put text sized for the
            # window it is going to inside the window it is still in: growing,
            # a line was wider than the panel carrying it and hung out past the
            # border for the whole of the move.
            self._scale_gliding = True
        else:
            self.width, self.height = target
            self.anchor_y = _anchor_y(self.height)
            chrome_mod.place(self.root, x, y, self.width, self.height)
            self.canvas.configure(width=self.width, height=self.height)
            # After the geometry, never before: the clip region is in device
            # pixels and does not track the window, so applying it early clips
            # the window to whatever size it used to be.
            self.root.update_idletasks()
            chrome_mod.shape(self.root, self.chrome, self.width, self.height)
            # The ring is laid out once for a size and only recoloured after
            # that, so a scale change leaves it tracing the previous window:
            # inset well inside the panel after growing, clipped off the edge
            # after shrinking.
            #
            # The widths come first because `reshape` insets the path by half
            # the halo, so a ring relaid before its thickness is known traces
            # the right outline at the wrong offset from a corner radius that
            # already scaled.
            if self.beam is not None:
                self.beam.set_scale(self.chrome.scale)
                self.beam.reshape(self.width, self.height,
                                  self.chrome.px(chrome_mod.CORNER_RADIUS))
                self.beam.place(x, y)

        self.canvas.itemconfigure(self._thumb_item, font=self.f_title)
        self.canvas.itemconfigure(self._title_item, font=self.f_title)
        self.canvas.itemconfigure(self._artist_item, font=self.f_artist)
        # Both text caches, and the second one is not optional. The card is
        # only laid out again when its *text* changes, so invalidating the
        # fitted text alone leaves a resize where the text happens to come out
        # identical — which is most of them — holding its old coordinates while
        # the cover is rebuilt at the new size and placed into them. Measured at
        # 1.4x: the title started 20 px inside the cover.
        #
        # There is a third card cache, the measured width, and it is *not*
        # cleared here on purpose: it is keyed by the scale, so a resize misses
        # it without anyone having to remember this line. Listing it here as
        # well would only give the same fault two places to be forgotten in.
        self._card_raw = None
        self._card_text = None

        # The lines cannot be resized in place: a LineView lays its characters
        # out once, at the font and wrap width it was built with. Dropping them
        # and forgetting which line was current makes the next tick rebuild and
        # place them without animating, which is what a resize should look like.
        self._clear_backing()
        for view in self._views.values():
            view.destroy()
        self._views.clear()
        self._glides.clear()
        self._targets.clear()
        self._relay_hold.clear()
        self._incoming_fades.clear()
        self.line_index = -1
        # The promise the line above makes — that the next tick puts them back —
        # is only kept while the transport is moving. Paused, `render_lyrics` is
        # gated off and nothing else rebuilds a column that has not changed
        # scene, so a size change left the words gone until playback resumed or
        # the song did. The tick is the only place that knows whether it is
        # going to render; this just tells it there is nothing left on screen.
        self._static_mount_pending = True

        # Both images depend on the window size. Rebuild away from the Tk loop.
        self._reshape_art()
        # The size it is going to, which during a glide is not the size it is:
        # the window is still the old one until the animation has walked it
        # there, and a log that named the old one read as the press having done
        # nothing.
        logger.info("overlay size %.2f (%dx%d)", self._size, *target)

    # --- lyrics ---
    def _track_for_result(self, gen: int) -> Track | None:
        """The still-relevant track a worker generation belongs to."""
        if self._loading.gen == gen:
            return self._loading
        return None

    def _queue_art_build(self, track: Track, data: bytes) -> None:
        """Rasterise known cover bytes for the current window shape."""
        gen, shape_gen = track.gen, self._shape_gen
        build = self._art_builder()

        def work(_cancelled):
            return WorkerResult(gen, "art", (data, build(data)), shape_gen)

        self._workers.submit("art", work)

    def _drain_worker_results(self) -> None:
        """Commit background answers on the only thread that renders them."""
        if self._library:
            for update in self._library.updates():
                track = self._track_for_result(update.generation)
                if track is None:
                    continue
                if not track.offset_edited:
                    track.offset = update.offset_ms / 1000
                    if track is self._shown:
                        self.offset = track.offset
                content = update.content
                if content is not None:
                    if update.partial != "artwork":
                        track.lyrics = content.lyrics
                        if track.timing and content.lyrics is not None:
                            track.timing.path = {
                                "local": "local_cache", "library": "pi", "lookup": "search",
                            }.get(getattr(update, "origin", ""), "library")
                        track.lyrics_state = LYRICS_UNKNOWN if update.pending else lyrics_state(
                            content.lyrics)
                        track.cuts = content.cuts
                        if track is self._shown:
                            self._cuts_discontinuous |= track.cuts.spans != self._cuts.spans
                            self._cuts, self._cuts_checked = track.cuts, None
                    if update.partial == "lyrics":
                        # On first launch there is no outgoing scene to fade.
                        # Do not spend the initial card wait on a deferred cover.
                        if (track is not self._shown and not self._shown.snapshot.ok
                                and not track.lyrics_at and track.lyrics_state == LYRICS_PRESENT):
                            track.deadline = 0.0
                        continue
                    track.identified = content.release
                    if track is self._shown:
                        self._identified = content.release
                        self._card_raw = None
                    if not content.cover or track.cover != content.cover:
                        self._start_artwork(track, content)
        for result in self._workers.drain():
            track = self._track_for_result(result.gen)
            if track is None:
                continue

            if result.kind == "seek":
                if track is self._shown:
                    video, accepted = result.value
                    self._awaiting_seek = _PendingSeek(video, accepted, accepted + SEEK_GRACE_S)
                    self._static_mount_pending = True
                continue

            if result.kind == "lyrics":
                track.lyrics = result.value
                if track.timing:
                    origin = getattr(result.value, "_lookup_path", "")
                    track.timing.path = origin if origin in ("local_cache", "search") else "local"
                track.lyrics_state = lyrics_state(result.value)
                continue

            if result.kind == "cuts":
                found = result.value
                track.cuts = found
                # Do not disturb the deliberately frozen outgoing scene once a
                # newer track is assembling. If this is still the current song,
                # the corrected clock is consumed below without a row glide.
                if track is self._shown and result.gen == self.fetch_gen:
                    changed = found.spans != self._cuts.spans
                    self._cuts, self._cuts_checked = found, None
                    self._cuts_discontinuous = self._cuts_discontinuous or changed
                continue

            if result.kind == "artwork":
                answer = result.value
                track.identified = answer.identified
                track.cover = answer.cover
                if (answer.from_player and answer.cover and self._library and track.bindable
                        and track is self._loading and track.library_request
                        and not track.snapshot.library_pending):
                    self._library.save_player_cover(track.library_request, answer.cover)
                track.art = None
                track.searched = True
                if (answer.cover is None and not track.mix and track.snapshot.session_id
                        and not track.snapshot.session_ambiguous):
                    track.retry_art_at = time.monotonic() + PLAYER_ART_RETRY_S
                if result.shape_gen == self._shape_gen and track is not self._shown:
                    track.art = answer.art
                elif result.shape_gen != self._shape_gen and answer.cover:
                    # The fetch is still useful; only its raster dimensions are
                    # stale. Rebuild from the bytes rather than throwing the
                    # whole late answer away after a resize.
                    self._queue_art_build(track, answer.cover)

                if track is self._shown and result.gen == self.fetch_gen:
                    self._identified = answer.identified
                    self._card_raw = None
                    self._pending_art = None
                    if result.shape_gen == self._shape_gen and answer.art is not None:
                        self._offer_art(result.gen, result.shape_gen, answer.art)
                    elif answer.cover is None:
                        if self._thumb_image is not None or self._backdrop_item is not None:
                            self._forget_cover()
                continue

            if result.kind == "art" and result.shape_gen == self._shape_gen:
                data, art = result.value
                if data != track.cover:
                    continue  # A library refresh replaced the bytes during this resize.
                if track is self._shown and result.gen == self.fetch_gen:
                    self._offer_art(result.gen, result.shape_gen, art)
                else:
                    track.art = art

    @staticmethod
    def _is_unnamed_reel(snap: Snapshot) -> bool:
        return (bool(browser_family(snap.app)) and snap.title.strip().casefold() == "instagram"
                and not snap.artist.strip() and not snap.album.strip())

    def _lookup_candidates(self, snap: Snapshot):
        # Artist-less reels often publish the document title as the entire
        # media description. A catalogue hit for the song "Instagram" would
        # supply an unrelated cover, artist and lyrics to that reel.
        if self._browser_source is not None and self._is_unnamed_reel(snap):
            return []
        return snap.search_candidates()

    def _start_fetch(self, snap: Snapshot, request: dict | None = None,
                     mix: dj.Slot | None = None):
        """Begin assembling the track that is now playing.

        Workers stamp their results with this track's generation. The tick
        withdraws the outgoing picture immediately and lets the old lyric
        rows finish their transition before promoting the new card.
        """
        # The fade belongs to the rows still on screen. A second skip or a
        # newly confirmed Spotify identity must not brighten them again.
        detected_at = time.monotonic()
        faded = (self._outgoing_fade_at is not None and
                 detected_at >= self._outgoing_fade_at + OUTGOING_FADE_S)
        if self._lyrics_reveal_pending or faded:
            self._clear_views()
            self.line_index = -1
            self._outgoing_fade_at = None
        elif self._lyrics_fade_at is not None or self._cut_fade_at is not None:
            self._fade_text_scene(1.0)
        self._lyrics_fade_at = None
        self._lyrics_reveal_pending = False
        self._cut_fade_at = None
        self.fetch_gen += 1
        self._workers.new_track()
        self._awaiting_seek = None
        self._pending_art = None
        self._shown.scene = SCENE_OUTGOING
        previous = self._loading
        loading = Track(gen=self.fetch_gen, snapshot=snap,
                        offset=0.0 if self._library else config.saved_offset(snap.track_key()),
                        scene=SCENE_PREPARING)
        loading.library_request = request
        if snap.ok and not (mix and mix.key.startswith("demo/")):
            loading.timing = _PlaybackTiming(
                detected_at, _PlaybackTiming.source_for(snap, request, mix),
                "dj" if mix else "library" if self._library else "local")
        # A fast skip can have two different sleeves in flight: the one on
        # screen and the fetched one that has yet to be promoted.
        prior_covers = [(track.snapshot, (track.library_request or {}).get("source", ""),
                         (track.library_request or {}).get("external_id", ""),
                         track.cover) for track in (previous, self._shown) if track.cover]
        for entry in (*prior_covers, *previous.previous_covers):
            if entry not in loading.previous_covers:
                loading.previous_covers += (entry,)
                if len(loading.previous_covers) == 2:
                    break
        if self._shown.snapshot.ok:
            loading.deadline = detected_at
            loading.lyrics_at = loading.deadline + OUTGOING_FADE_S + CARD_BEFORE_LYRICS_S
        else:
            loading.deadline = detected_at + FIRST_CARD_WAIT_S
        same_session = previous.snapshot.playback_key() == snap.playback_key()
        prior_request = previous.library_request or {}
        confirmed = previous.snapshot.library_pending and not snap.library_pending
        same_source = request is not None and prior_request.get("source", "") in (
            "", request["source"])
        if (same_session and previous.snapshot.ok and not prior_request.get("external_id")
                and (confirmed or same_source)):
            # Confirmation can restart lookup, but the original change owns the reveal time.
            loading.deadline = previous.deadline
            loading.lyrics_at = previous.lyrics_at
            if not mix and not previous.mix:
                # An identity confirmation belongs to the original playback
                # change, even if its card was already drawn.
                loading.timing = previous.timing
                if loading.timing:
                    loading.timing.source = _PlaybackTiming.source_for(snap, request, mix)
        self._loading = loading

        gen = loading.gen

        if not snap.ok and previous.mix and previous.mix.key.startswith("demo/"):
            loading.searched = True
            loading.lyrics_state = LYRICS_ABSENT
            loading.lyrics_at = 0
            return

        if mix:
            # Keep the original snapshot for Windows seek validation. A chapter
            # never owns the parent video's cover, SponsorBlock cuts or library ID.
            loading.mix = mix
            loading.offset = config.saved_offset(mix.key)
            if mix.key.startswith("demo/"):
                loading.offset = 0.0
                loading.cover = dj_demo.cover(mix.key)
                self._queue_art_build(loading, loading.cover)
            elif artwork.available():
                self._dj.prepare_covers(mix, max(600, self._thumb_size * 4),
                                        self._shape_gen, self._art_builder())
                if not mix.song.title and snap.session_id:
                    self._start_artwork(loading, player_only=True)
            loading.searched = True
            loading.deadline = detected_at
            loading.lyrics_at = 0
            self._clear_views()
            self.line_index = -1
            self._outgoing_fade_at = None
            return

        if self._library:
            loading.edit_session = snap.observation_id or uuid.uuid4().hex
            loading.bindable = not snap.session_ambiguous
            if snap.library_pending:
                if snap.session_id and loading.bindable:
                    self._start_artwork(loading, player_only=True)
                if not self._shown.snapshot.ok:
                    self._promote(SCENE_CARD_ONLY)
                return
            if request is None:
                loading.searched = True
                return
            if (same_session and previous.library_request and not source_track_key(request)
                    and source_track_key(previous.library_request)):
                # Attribution was lost. An identical title may now be coming
                # from another tab; retain subsequent unbound edits for review.
                loading.bindable = False
            if (previous.offset_edited and previous.bindable and loading.bindable
                    and previous.library_request
                    and same_session
                    and not source_track_key(previous.library_request)
                    and source_track_key(request)):
                if previous.snapshot.library_pending:
                    self._library.bind_nudge(request, previous.edit_session)
                else:
                    self._library.bind(request, previous.edit_session)
                loading.offset = previous.offset
            self._library.select(gen, request)
            self._workers.submit("library", lambda cancel: self._library.watch(gen, request,
                                                                                cancel))
            return

        def work(_cancelled):
            found = fetch_for_candidates(self._lookup_candidates(snap), snap.duration,
                                         snap.album)
            return WorkerResult(gen, "lyrics", found)

        self._workers.submit("lyrics", work)
        self._start_artwork(loading)
        self._start_cuts(loading)

    def _start_cuts(self, loading: "Track") -> None:
        """Find out which parts of this video are not the song.

        A lyric timeline is anchored to the release; a music video opens with a
        film or a spoken intro and the words arrive whole seconds late. This is
        the only thing in the process that knows how many, and it knows because
        somebody wrote it down.

        Not waited for. A track whose answer arrives late is a track whose
        lyrics jump once into place, which is better than a card held back.
        """
        snap = loading.snapshot
        if not snap.is_youtube or not youtube.api_key():
            return
        gen, title, duration = loading.gen, snap.title, snap.duration

        def work(cancelled):
            video_id = youtube.video_id_for(title, duration)
            if not video_id or cancelled.is_set():
                return
            found = sponsorblock.cuts_for(video_id)
            if found is None:
                return
            if found.intro:
                logger.info("video intro duration %.1fs", found.intro)
            return WorkerResult(gen, "cuts", found)

        self._workers.submit("cuts", work)

    def _start_artwork(self, loading: "Track", library_content: Content | None = None, *,
                       player_only: bool = False) -> None:
        """Fetch and prepare the cover off the render thread.

        Decoding an image takes long enough to drop frames if it happened
        inline, and it only needs doing once a track.
        """
        loading.retry_art_at = None
        if not artwork.available():
            loading.searched = True
            return

        snap = loading.snapshot
        player_only = player_only or snap.library_pending
        candidates = self._lookup_candidates(snap)
        album = snap.album
        shape_gen = self._shape_gen
        shape_changed = self._shape_changed
        gen = loading.gen
        build = self._art_builder()
        wanted = max(600, self._thumb_size * 4)
        read_artwork = self.reader.read_artwork
        stale_covers = []
        request = loading.library_request or {}
        source, item = request.get("source", ""), request.get("external_id", "")
        for owner, owner_source, owner_id, pixels in loading.previous_covers:
            # The browser can supply the video ID after Windows supplies the
            # metadata and artwork. Re-read it against the current session.
            compatible_source = not owner_source or owner_source == source
            same_item = (owner.playback_key() == snap.playback_key()
                         and compatible_source and (not owner_id or owner_id == item))
            shared_album = (snap.artist and snap.album and snap.artist.casefold()
                            == owner.artist.casefold() and snap.album.casefold()
                            == owner.album.casefold())
            conflicting_item = owner_id and (owner_id != item or not compatible_source)
            if owner.app == snap.app and not same_item and (conflicting_item or not shared_album):
                stale_covers.append(pixels)
        current_cover = loading.cover
        current_release = loading.identified
        retry_player = bool(snap.session_id) and not snap.session_ambiguous

        def work(cancelled):
            # One cover, shown once. Fetching the good one first and only
            # falling back to the player's own means nothing is ever replaced on
            # screen. Showing the local thumbnail immediately was faster, but
            # the swap to the sharp one was visible — and a cover that changes
            # under you reads worse than one that arrives a moment late.
            data = None
            from_player = False
            if library_content is not None:
                data = library_content.cover or current_cover
            elif not player_only:
                data = artwork.best_cover_for_candidates(candidates, album, size=wanted)
            if not data and not cancelled.is_set():
                data = read_artwork(snap)
                # The title and thumbnail are independent Windows publications.
                if retry_player and not player_only:
                    for delay in (0.25, 0.75, 1.5):
                        if data and data not in stale_covers:
                            break
                        if cancelled.wait(delay):
                            return None
                        data = read_artwork(snap)
                if data in stale_covers:
                    data = None
                from_player = bool(data)
            if cancelled.is_set():
                return None
            # After the cover, because the search both need has then run and its
            # answer is on disk. Kept even when no cover was found: a track can
            # be named by a catalogue that has no picture of it.
            named = current_release
            if library_content is not None:
                named = library_content.release
            elif not player_only:
                named = artwork.identify(candidates, album)
            identified = named or artwork.Release()
            if cancelled.is_set():
                return None
            art = build(data) if data and not shape_changed.is_set() else None
            # Last, and whatever the outcome. Saying the search is over is not
            # the same as saying it found something, and conflating the two is
            # what let a track with no cover of its own keep the last one's for
            # as long as it played.
            return WorkerResult(gen, "artwork", ArtworkResult(identified, data, art, from_player),
                                shape_gen=shape_gen)

        self._workers.submit("artwork", work)

    def _offer_art(self, gen: int, shape: int, art: tuple) -> None:
        """Take images built off the render thread, if they are still current.

        Two ways they may not be. The track can have changed, which `gen`
        catches; and the window can have been resized while they were being
        built, which `shape` catches — those images are the wrong size and the
        resize has already built the right ones.
        """
        if gen == self.fetch_gen and shape == self._shape_gen:
            self._pending_art = art

    def _reshape_art(self) -> None:
        """Rebuild the cover for the size the window has now.

        Bumping the generation is the point as much as the rebuild: the artwork
        worker may be part-way through building images for the size the window
        had a moment ago, and without a mark to check it would land after this
        one and put them back.
        """
        self._shape_gen += 1
        self._shape_changed.set()
        self._shape_changed = threading.Event()
        self._pending_art = None
        self._loading.art = None
        if self._loading.cover:
            self._queue_art_build(self._loading, self._loading.cover)

    def _art_builder(self):
        """Capture dimensions on the Tk thread so jobs need no overlay reference."""
        thumb_size = self._thumb_size
        backdrop = ((self.chrome.px(WIDTH), self.chrome.px(HEIGHT))
                    if self.chrome.washed else None)

        def build(data: bytes) -> tuple:
            # Both images share the full decode. Colour extraction uses its
            # own reduced-resolution decode and is cached across resizes.
            decoded = artwork.decode(data)
            return (artwork.make_thumbnail(data, thumb_size, decoded=decoded),
                    artwork.make_backdrop(data, *backdrop, decoded=decoded)
                    if backdrop else None,
                    songcolour.extract(data))

        return build

    def _apply_art(self) -> None:
        """Put prepared images on the canvas, on the render thread."""
        if self._pending_art is None or self._dragging:
            # Measured at 1.0 ms for the backdrop and 0.02 ms for the cover, so
            # this is not the guard against stutter it was once written as —
            # the old comment claimed 15 ms. It stays because it costs nothing:
            # a cover that waits for the hand to stop is never noticed, and the
            # decoding it waits on already happened off this thread.
            return
        thumb, backdrop, song = self._pending_art
        self._pending_art = None
        try:
            from PIL import ImageTk
        except ImportError:
            return

        # Held, not just drawn: Tk keeps only a weak claim on an image, so
        # dropping the reference blanks it.
        photo = ImageTk.PhotoImage(backdrop.image) if backdrop is not None else None
        if self._backdrop_item is not None:
            self.canvas.delete(self._backdrop_item)
            self._backdrop_item = None
        self._backdrop_photo = photo
        if photo is not None:
            self._backdrop_item = self.canvas.create_image(0, 0, image=photo, anchor="nw")
            self.canvas.tag_lower(self._backdrop_item)

        # The palette follows the cover, and the fade follows the wash the cover
        # actually left on the glass — a line dims into what is behind it rather
        # than toward a level guessed once and applied to every song.
        self._adopt_palette(palette_mod.for_song(
            self.chrome, song, backdrop.colour if backdrop else (0, 0, 0)))

        if thumb is not None:
            photo = ImageTk.PhotoImage(thumb.convert("RGBA") if self._shown.mix else thumb)
            if self._thumb_image is not None:
                self.canvas.delete(self._thumb_image)
            self._thumb_image = self.canvas.create_image(0, 0, image=photo, anchor="nw")
            self._thumb_photo = photo
            if self._shown.mix:
                self._dj_header.reveal_cover(thumb, photo, time.monotonic(),
                                             ready=self._dj_header.slot is not self._shown.mix)
        else:
            if self._thumb_image is not None:
                self.canvas.delete(self._thumb_image)
            self._thumb_image = None
            self._thumb_photo = None
        # Put the cover where the layout already says it goes. Waiting for the
        # card text to change would leave it at the origin whenever a new cover
        # arrives for the same song — which is most of the time, since the
        # cover is fetched after the title is already on screen.
        self._place_thumb()

    def _adopt_palette(self, pal) -> None:
        """Switch every coloured thing over to a new palette.

        The glyphs snap rather than cross-fading. A fade would have to run for
        several hundred milliseconds over every character on screen, and it
        would land in the middle of a sweep — where a colour drifting under the
        front is far more noticeable than one that simply changed while the
        cover was appearing anyway.
        """
        if pal is self.palette:
            return
        self.palette = pal
        logger.debug("palette hue=%.0f strength=%.2f sweep dE=%.1f",
                     pal.hue, pal.strength, pal.sweep_de)
        # The backing line is coloured from the palette too, and was not being
        # switched over: it kept the outgoing song's tint after the new cover
        # had already repainted everything else.
        self._clear_backing()
        self.canvas.itemconfigure(self._thumb_item, fill=pal.artist)
        self.canvas.itemconfigure(self._title_item, fill=pal.title)
        self.canvas.itemconfigure(self._artist_item, fill=pal.artist)
        for view in self._views.values():
            view.set_palette(pal)
        self._restyle()

    def _place_thumb(self) -> None:
        """Move the cover image onto the slot the layout reserved for it."""
        show_note = self._shown is self._loading and self._shown.snapshot.ok and (
            self._thumb_image is None)
        self.canvas.itemconfigure(self._thumb_item, state="normal" if show_note else "hidden")
        if self._thumb_image is None:
            return
        box = self.canvas.coords(self._thumb_item)
        if len(box) >= 2:
            half = self._thumb_size // 2
            self.canvas.coords(self._thumb_image, box[0] - half, box[1] - half)

    def _promote(self, scene: str | None = None, *, fade_lyrics: bool = False) -> None:
        """Put the assembled track up — all of it, in one assignment each.

        The panel used to switch four times: the card on one clock, the lyric
        column on another, the panel's size on a third and the collapse on a
        fourth. Everything a song owns changes here and nowhere else, so there
        is no interval in which two songs are on screen at once.
        """
        track = self._loading
        state = track.visible_lyrics_state
        track.scene = SCENE_CARD_ONLY if state == LYRICS_UNKNOWN else (scene or SCENE_READY)
        if track.scene == SCENE_CARD_ONLY:
            track.compact_at = time.monotonic() + LYRICS_GRACE_S
        self._shown = track
        self.track_key = track.mix.key if track.mix else track.snapshot.track_key()
        self.offset = track.offset
        # Also read afresh from `_shown` on every tick, because an answer can
        # land after the promotion. Set here as well so the size and the column
        # are right on the frame the song goes up, rather than on the next one.
        self.lyrics = track.lyrics
        self._lyrics_state = state
        self._identified = track.identified
        self._cuts, self._cuts_checked = track.cuts, None
        self._pending_art, track.art = track.art, None
        # A seek belongs to the song it was made on. Left behind, the target of
        # a click near the end of one track drove the next one's clock and did
        # not converge until that track had played as long.
        self._awaiting_seek = None
        self._cuts_discontinuous = False
        self._cut_fade_at = None
        self._outgoing_fade_at = None
        # From a card-only panel the window must make room first. Building the
        # rows while it expands is useful — they track the changing anchor —
        # but revealing them at the same time makes the text look attached to
        # the stretching edge. Keep it in the wash until expansion has landed.
        expanding_for_lyrics = (
            state == LYRICS_PRESENT and self._compact)
        self._lyrics_reveal_pending = expanding_for_lyrics
        self._lyrics_fade_at = (
            time.monotonic() if fade_lyrics and state == LYRICS_PRESENT
            and not expanding_for_lyrics else None)
        self._clear_views()
        self.line_index = -1
        self._card_raw = None       # so the card re-derives against the new song
        if self._pending_art is None or self._dragging:
            self._forget_cover()

    def _forget_cover(self) -> None:
        """Drop the last song's cover, for a song that has none of its own.

        Its own case rather than a silent absence. Leaving the images up was
        indistinguishable from a slow answer, so a track no catalogue has wore
        the previous track's sleeve, wash, palette and border for as long as it
        played.
        """
        if self._backdrop_item is not None:
            self.canvas.delete(self._backdrop_item)
            self._backdrop_item = self._backdrop_photo = None
        if self._thumb_image is not None:
            self.canvas.delete(self._thumb_image)
        self._thumb_image = self._thumb_photo = None
        self._dj_header.cover = None
        self._place_thumb()
        self._adopt_palette(palette_mod.for_song(self.chrome, None))

    def _ready_to_show(self) -> bool:
        """Whether this track's card may go up yet.

        The three things that make up a card arrive at three different times.
        Measured cold, from a track change: the player's own words are there
        within a tick, the cover and the catalogue's name land together at about
        a second, and the lyrics at about one and a half. So the panel used to
        put up a name, change it to a different name a second later, and grow a
        thumbnail beside it — three separate events for one song starting.

        A song change uses that cadence even when the result is cached. At
        startup a complete first track can appear immediately. Late assets
        join the incoming card as they arrive.
        """
        return Overlay._promotion_scene(self) is not None

    def _promotion_scene(self) -> str | None:
        """The incoming scene that may be shown now, or None while preparing."""
        track = self._loading
        if time.monotonic() < track.deadline and (track.lyrics_at or not track.whole):
            return None
        if track.visible_lyrics_state == LYRICS_UNKNOWN:
            return SCENE_CARD_ONLY
        return SCENE_READY

    def _settle_cuts(self, lyr: Lyrics, snap: Snapshot) -> None:
        """Refuse a set of cuts the recording cannot fit inside the video.

        Checked here rather than where they arrive because it takes the lyrics,
        and the two are fetched in parallel. Once per set: the answer cannot
        change while the track does not.
        """
        if self._cuts_checked is self._cuts or not self._cuts.spans or not lyr.lines:
            return
        end = lyr.lines[-1][0]
        for fewer in (self._cuts, self._cuts.leading(), sponsorblock.Cuts()):
            if fewer.fits(end, snap.duration):
                if fewer.spans != self._cuts.spans:
                    logger.info("cuts %s leave no room for a %.0fs recording in "
                                "a %.0fs video; keeping %s", self._cuts.spans,
                                end, snap.duration, fewer.spans)
                    self._cuts = fewer
                break
        self._cuts_checked = self._cuts

    def _resolved_name(self) -> tuple:
        """What the song turned out to be called, or () while nothing is known.

        Three readings, weakest last. A catalogue that recognised the track
        knows its name; failing that, the reading that found the lyrics is the
        closest thing to one, since naming the card any other way contradicts
        the lyrics on screen — the panel read "BillieEilishVEVO — Billie Eilish
        - CHIHIRO" over a word-timed match found as "Billie Eilish — CHIHIRO";
        failing both, the player's own words are all anyone knows.
        """
        # A catalogue entry first: it is a record of what the track is, where
        # the reading below is only the wording that happened to find it.
        named = self._identified
        if named:
            return (named.artist, named.title)
        lyr = self.lyrics
        resolved = getattr(lyr, "resolved", ()) if lyr is not None else ()
        if len(resolved) == 2 and all(resolved):
            return resolved
        queried = getattr(lyr, "queried", ()) if lyr is not None else ()
        return queried if len(queried) == 2 and all(queried) else ()

    def _source_for_card(self, shown: Snapshot, current: Snapshot) -> str:
        if self._library and self._shown is not self._loading:
            return ""
        if (self._browser_source is None or not shown.ok or not browser_family(shown.app)
                or not current.ok or current.session_ambiguous
                or current.playback_key() != shown.playback_key()):
            self._source_snapshot = None
            self._source_label = ""
            return ""
        if not current.playing:
            # The displayed track keeps its confirmed credit when paused.
            if (self._source_snapshot is not None
                    and self._source_snapshot.playback_key() == current.playback_key()):
                return self._source_label
            self._source_snapshot = None
            self._source_label = ""
            return ""
        now = time.monotonic()
        if current is not self._source_snapshot or now >= self._source_check_at:
            site = self._browser_source.label_for(current)
            self._source_label = {
                "YouTube": "YouTube", "YouTube Music": "YouTube Music",
                "Spotify Web": "Spotify", "SoundCloud": "SoundCloud",
            }.get(site, "")
            self._source_check_at = now + 0.5
            self._source_snapshot = current
        return self._source_label

    def _card_for(self, snap: Snapshot, source: str = "") -> tuple[str, str]:
        # Short-circuited on the raw inputs. Measuring text costs a round trip
        # into Tk, and this runs on every tick where the song changes a few
        # times an hour — a millisecond spent re-deriving an unchanged string
        # is a millisecond mouse events spend queued.
        found = self._resolved_name()
        delay = self.offset if self.offset and lyrics_state(self.lyrics) == LYRICS_PRESENT else 0
        raw = (snap.ok, snap.artist, snap.title, found, round(delay, 2), source)
        if raw == self._card_raw:
            return self._card_text or ("", "")
        self._card_raw = raw

        if not snap.ok:
            return "", ""
        if (found and not self._identified
                and not getattr(self.lyrics, "resolved", ())):
            readings = [c.artist.rule for c in snap.search_candidates()
                        if (c.artist.name, c.title) == found]
            if readings and all(rule in ('vevo', 'decorated') for rule in readings):
                found = ()
            elif snap.is_browser and found == (snap.artist, clean_title(snap.title)):
                # A cached query may still contain the full video title.
                # Display the current reading of those same player fields.
                found = ()
        artist, title = found or snap.norm_artist_title()
        title = _card_title(title)
        if found and snap.is_browser and title == _card_title(clean_title(snap.title)):
            title = _card_title(snap.norm_artist_title()[1])
        artist = artist.replace("(", "").replace(")", "")
        if delay:
            title += f"   [{delay:+.2f}s]"
        limit = self.wrap - self._thumb_size
        if source:
            # Keep the site readable even beside a long list of artist credits.
            suffix = f" · {source}"
            room = limit - self._artist_font.measure(suffix)
            artist = (self._fit(artist, self._artist_font, room) + suffix
                      if artist and room >= self._artist_font.measure("…") else source)
        return (self._fit(title, self._title_font, limit),
                self._fit(artist, self._artist_font, limit))

    def _fit(self, text: str, font_obj: tkfont.Font, limit: int) -> str:
        """Shorten text that will not fit, rather than letting it overflow.

        Truncated, not wrapped: a second line would change the card's height
        from song to song, and the card is what everything else is measured
        from.
        """
        if not text:
            return text
        if font_obj.measure(text) <= limit:
            return text
        room = limit - font_obj.measure("…")
        cut = len(text)
        while cut > 0 and font_obj.measure(text[:cut]) > room:
            cut -= 1
        return text[:cut].rstrip() + "…"

    # --- the line pool ---
    def _clear_views(self):
        self._clear_backing()
        for view in self._views.values():
            view.destroy()
        self._views.clear()
        self._glides.clear()
        self._targets.clear()
        self._relay_hold.clear()
        self._incoming_fades.clear()

    def _visible_indices(self, count: int) -> list[int]:
        if self.line_index < 0:
            return [0] if count else []
        lo = max(0, self.line_index - CONTEXT)
        hi = min(count - 1, self.line_index + CONTEXT)
        return list(range(lo, hi + 1))

    def _ensure_views(self, indices: list[int], lyr: Lyrics) -> None:
        """Create what has come into view, drop what has left it.

        Everything already on screen is left alone — that is the whole point.
        A line that was next becomes the line that is current by being the same
        items in a new place, not by being replaced by a copy of itself.
        """
        for index in list(self._views):
            if index not in indices:
                self._views.pop(index).destroy()
                self._glides.pop(index, None)
                self._targets.pop(index, None)
                self._incoming_fades.pop(index, None)

        sides = self._voice_sides(lyr)
        for index in indices:
            if index in self._views:
                continue
            text, _response = _line_parts(lyr, index)
            words = lyr.words_at(index)
            # Born off the bottom when it is arriving from below, so its first
            # movement is the same rise as the lines already on screen.
            start_y = self.height if index > self.line_index else -self.chrome.px(60)
            view = LineView(
                self.canvas, self.width // 2, start_y, text, words,
                font=self.f_line, wrap=self.wrap, palette=self.palette,
                scale=self.chrome.scale, feather=self._feather,
                bloom=self._bloom, growth=self._growth,
                lean=sides.get(lyr.voice_at(index), 0)
                * self.chrome.px(self._voice_step))
            # A row used to be born beyond the window and enter letter by
            # letter. Fading hid most of it, but at intermediate opacity the
            # edge still cut a glyph. Its first position now contains the full
            # maximum-growth box; every later glide lies between safe endpoints.
            view.move_to(self._safe_view_y(view, start_y))
            self._views[index] = view
            if index > self.line_index:
                self._incoming_fades[index] = (id(view), None)
            self._fit_view(view)
        self._views_width = self.width

    def _voice_sides(self, lyr: Lyrics) -> dict:
        """Which way each of this song's voices leans, worked out once.

        Kept against the object rather than the track, because the lyrics are
        what the answer is about: a song whose words arrive late replaces this
        `Lyrics` and gets asked again, and one that never changes is asked once
        however many thousand ticks it plays for.
        """
        if lyr is not self._sides_of:
            self._sides_of, self._sides = lyr, lyr.voice_sides()
        return self._sides

    def _fit_view(self, view: LineView) -> None:
        """Let a line take its voice's step, as far as the margins allow."""
        if not view.lean:
            return
        margin = self.chrome.px(VOICE_SAFE_MARGIN)
        view.fit(margin, self.width - margin)

    def _safe_view_y(self, view: LineView, wanted: float) -> float:
        """Nearest vertical position whose complete visual box is on-canvas."""
        pad = view.effect_padding
        low = float(pad)
        high = float(self.height - view.height - pad)
        if high < low:
            # A pathological multi-row line taller than the panel cannot be
            # made to fit by choosing an edge. Centre it, which loses equally
            # at both ends instead of silently preferring half of one glyph.
            return (self.height - view.height) / 2
        return max(low, min(float(wanted), high))

    def _show_backing(self, lyr: Lyrics, pos: float, *, effects: bool = True) -> None:
        """Draw what is sung behind the active line, on its lower corner.

        It sits below the line without joining the main column's row stack, so
        its arrival never pushes the lyrics up or down. Horizontally it occupies
        the outer lower corner opposite the lead, close to the line's final
        letters rather than to the panel edge.

        Both provider-timed responses and estimated line suffixes use the
        same sweep, growth, halo and entry/exit motion.
        """
        # Its own window before the current line's. A backing vocal that is
        # still leaving stopped belonging to whichever line is active by then —
        # it was answering the one before, and an ad-lib usually answers the end
        # of a phrase, so the line moves on exactly as it is fading. Tying it to
        # the line is what made it vanish mid-fade instead of sinking away.
        if self._echo is not None and self._advance_backing(pos, effects=effects):
            self._order_text_layers()
            return
        self._clear_backing(preserve_block=True)

        text, words = lyr.backing_at(self.line_index)
        if not text:
            _lead, text = _line_parts(lyr, self.line_index)
        active = self._views.get(self.line_index)
        if not text or active is None:
            return
        block_key = (id(lyr), self.line_index, self.width, self.height, self.row_gap,
                     self.f_echo, self._growth, self._bloom, self.palette.outline)
        if self._echo_blocked == block_key:
            return
        label = _backing_label(text)
        if words:
            opens, visible_end, fade_s = _backing_window(lyr, self.line_index)
        else:
            index = self.line_index
            following = lyr.lines[index + 1][0] if index + 1 < len(lyr.lines) else None
            words, opens, visible_end, fade_s = _estimate_echo(
                lyr.lines[index][0], following, active.text, label)
        if not opens <= pos <= visible_end + fade_s:
            return
        active_side = self._voice_sides(lyr).get(lyr.voice_at(self.line_index), 0)
        # The supporting voice answers from the open lane. A centred or
        # unidentified lead keeps the established right-side placement.
        echo_side = -active_side if active_side else 1
        if label != text:
            # Some providers give a parenthesis its own clock. Keep the
            # original visibility window but sweep only the visible tokens.
            words = [(start, end, visible) for start, end, token in words
                     if (visible := token.replace("(", "").replace(")", "")).strip()]
        echo_font, _height = self._backing_metrics(label)
        # Backing vocals are a single responding voice, never a second lyric
        # block. Keep the designed echo size consistently; only a genuinely
        # long response is reduced enough to remain inside the safe width. Its
        # final size is known now, so canvas glyphs and effects are built once.
        self._echo = LineView(
            self.canvas, self.width // 2, active.y + active.height, label, words,
            font=echo_font, wrap=10**9,
            palette=self.palette.dimmed(ECHO_KEEP),
            scale=self.chrome.scale, bloom=self._bloom, growth=self._growth)
        self._echo_line, self._echo_words = self.line_index, words
        self._echo_fade_s, self._echo_opens, self._echo_ends = fade_s, opens, visible_end
        self._echo_side = echo_side
        active_left, active_right = active._row_spans[-1]
        echo_left = min(a for a, _b in self._echo._row_spans)
        echo_right = max(b for _a, b in self._echo._row_spans)
        echo_width = echo_right - echo_left
        inset = self.chrome.px(ECHO_CORNER_INSET)
        origin = (active_left + active_right) / 2
        target = (active_right - inset + echo_width / 2
                  if echo_side > 0
                  else active_left + inset - echo_width / 2)
        middle = self.width / 2
        self._echo_origin_lean = origin - middle
        self._echo_target_lean = target - middle
        if not self._advance_backing(pos, effects=effects):
            # A very tall lead at the lower edge can leave no honest lane for
            # the response. Missing it is preferable to drawing it through the
            # main lyric or through the following row.
            moving_anchor = self.line_index in self._glides
            self._clear_backing()
            # An incoming row starts near the lower edge and gains room as it
            # glides to the anchor. Retry on the next frame instead of turning
            # that temporary lack of space into a whole-line suppression.
            if not moving_anchor:
                self._echo_blocked = block_key
            return
        self._echo_blocked = None
        self._order_text_layers()

    def _place_backing_y(self, anchor: LineView | None) -> bool:
        """Hang the echo in its reserved band, checking the actual frame's ink.

        Soft halos may meet; glyphs need their own padding plus clearance on
        both sides. A preview yields its band only while completely hidden.
        A departing response stops at the card as its lead fades away; after
        a skip removes that lead, visible main rows may require another safe
        position. Neither operation changes the response's clock.

        False means the actual viewport cannot contain this response safely
        (for example an externally compressed panel or an oversized block).
        Layout reserves supported one/two-row combinations before this check.
        """
        gap = self.chrome.px(ECHO_VERTICAL_GAP)
        lane_top = (anchor.y + anchor.height + gap
                    + anchor.glyph_padding + self._echo.glyph_padding
                    if anchor is not None else self._echo.y)
        lane_top = max(lane_top, getattr(self, "_content_top", 0)
                       + self._echo.effect_padding)
        lane_bottom = self.height - self._echo.effect_padding
        # The row it must not cross is the one after the line it answers, which
        # is not always the one after the active line: a response outlives its
        # own line, and by then the row below it is the line now being sung.
        below = self._views.get(self._echo_line + 1)
        if anchor is None and self._views:
            below = self._views.get(self.line_index)
        if (below is self._views.get(getattr(self, "line_index", -1) + 1)
                and self._preview_waiting(getattr(self, "line_index", -1) + 1)
                and self._backing_space(self.line_index)):
            below = None
        if below is not None:
            lane_bottom = min(lane_bottom,
                              below.glyph_vertical_span()[0] - gap
                              - self._echo.glyph_padding)
        if anchor is None:
            lane_top = max(getattr(self, "_content_top", 0) + self._echo.effect_padding,
                           min(lane_top, lane_bottom - self._echo.height))
            # A rapid second promotion can remove the original lead while an
            # intermediate outgoing row is still visible. Its ink is an
            # obstacle too, without making it the response's new owner.
            for index, view in self._views.items():
                if index < self.line_index and view._visible:
                    lane_top = max(lane_top, view.glyph_vertical_span()[1]
                                   + gap + self._echo.glyph_padding)
        if self._echo.height > lane_bottom - lane_top + 0.5:
            return False
        wanted = lane_top
        safe = self._safe_view_y(self._echo, wanted)
        safe_top = safe
        safe_bottom = safe + self._echo.height
        if safe_top < lane_top - 0.5 or safe_bottom > lane_bottom + 0.5:
            return False
        # The lane itself is relative to the lead. A moving following row no
        # longer pulls the response upward through the line it belongs to.
        self._echo.move_to(safe)
        return True

    def _advance_backing(self, pos: float, *, effects: bool = True) -> bool:
        """Carry the backing through its own window. False once it is spent.

        It follows the line it answers while that line is on screen, then
        holds where it can safely finish after the column has moved on.
        """
        words = self._echo_words
        if not words:
            return False
        opens = self._echo_opens
        closes = self._echo_ends + self._echo_fade_s
        if not opens <= pos <= closes:
            return False
        anchor = self._views.get(self._echo_line)
        if not self._place_backing_y(anchor):
            return False
        # Enter from the lead towards its corner and settle there with an
        # ordinary ease-in-out. On departure it yields only a quarter of that
        # short journey, so the response remains attached to the phrase.
        if pos < words[0][0]:
            phase = (pos - opens) / self._echo_fade_s
            lane = ECHO_ENTRY_LANE + (1.0 - ECHO_ENTRY_LANE) * motion.cubic_bezier(
                phase, motion.RESIZE_CURVE)
        elif pos > self._echo_ends:
            phase = (pos - self._echo_ends) / self._echo_fade_s
            lane = 1.0 - (1.0 - ECHO_EXIT_LANE) * motion.cubic_bezier(
                phase, motion.RESIZE_CURVE)
        else:
            lane = 1.0
        self._echo.lean = (self._echo_origin_lean
                           + (self._echo_target_lean - self._echo_origin_lean)
                           * lane)
        margin = self.chrome.px(ECHO_SAFE_MARGIN)
        self._echo.fit(margin, self.width - margin)
        pal = self._echo.palette
        if pos < words[0][0]:
            self._echo.set_active(False)
            self._echo.show_inactive(_between(pal.backdrop, pal.unsung,
                                              (pos - opens) / self._echo_fade_s))
        elif pos > self._echo_ends:
            # Struck first, so `set_active(False)` puts back any letter still
            # standing in for itself before the colour takes over.
            self._echo.set_active(False)
            self._echo.show_inactive(_between(pal.backdrop, pal.sung,
                                              (closes - pos) / self._echo_fade_s))
        else:
            self._echo.set_active(True)
            word, fraction = progress_in(words, pos)
            self._echo.show_sweep(word, fraction)
            if effects:
                self._echo.advance_bloom(time.monotonic())
        return True

    def _clear_backing(self, *, preserve_block: bool = False) -> None:
        if self._echo is not None:
            self._echo.destroy()
        self._echo, self._echo_line, self._echo_side = None, -1, 0
        self._echo_origin_lean = self._echo_target_lean = 0.0
        self._echo_words: list = []
        self._echo_fade_s = ECHO_FADE_S
        self._echo_opens = 0.0
        self._echo_ends = 0.0
        if not preserve_block:
            self._echo_blocked = None

    def _order_text_layers(self) -> None:
        """Keep opaque fading glyphs below the text they must never cover."""
        active = self._views.get(self.line_index)
        if self._echo is not None:
            # Its wide translucent halo may enter a neighbour's visual box,
            # but it remains behind every main lyric glyph. This preserves the
            # designed echo size without letting its light muddy either row.
            self._echo.raise_layer()
        for index, view in self._views.items():
            if index != self.line_index:
                view.raise_layer()
        if active is not None:
            active.raise_layer()

        # Lyric views are created after the permanent card, so without an
        # explicit order even a fully faded (background-coloured) glyph can
        # punch black letter shapes through the title or artist.
        if self._shown.mix:
            self.canvas.tag_raise("dj")
        for item in (self._thumb_item, self._thumb_image,
                     self._title_item, self._artist_item):
            if item is not None:
                self.canvas.tag_raise(item)

    def _refit_views(self) -> None:
        """Keep the lines centred on the window they are actually in.

        Two answers, because the width changes in two circumstances. While the
        panel is still moving the lines are only shifted, which is cheap and
        leaves the vertical glide alone. Once it settles they are rebuilt, since
        the wrap width moved as well and no amount of shifting answers that.
        """
        if self.width == self._views_width or not self._views:
            return
        if self._collapse is not None:
            for view in self._views.values():
                view.recentre(self.width // 2)
                # Re-clipped rather than carried: the box the step is bounded
                # by is narrower mid-collapse than the one it was granted in,
                # and a line holding its full step through that would be the
                # one thing on screen crossing the margin.
                self._fit_view(view)
            return
        self._views_width = self.width
        self._clear_backing()
        for view in self._views.values():
            view.destroy()
        self._views.clear()
        self._glides.clear()
        self._targets.clear()
        self._relay_hold.clear()
        self.line_index = -1        # the next tick builds them at the new width

    def _multiline_relay_slots(
            self, indices: list[int]) -> tuple[float, float, float] | None:
        """Fixed top, middle and bottom positions for a wrapped hand-off."""
        active = self._views.get(self.line_index)
        if active is None or active.height <= active.line_height:
            return None
        neighbours = [self._views[index] for index in indices
                      if abs(index - self.line_index) == 1
                      and index in self._views
                      and self._views[index].height > self._views[index].line_height]
        if not neighbours:
            return None
        pair = [active, *neighbours]
        top = float(max(view.effect_padding for view in pair))
        bottom = float(min(self.height - view.height - view.effect_padding
                           for view in pair))
        if bottom <= top:
            return None
        step = (bottom - top) / 2
        required = max(
            upper.height + upper.glyph_padding + lower.glyph_padding + 1
            for upper in pair for lower in pair)
        if step < required:
            return None
        return top, top + step, bottom

    def _backing_metrics(self, text: str) -> tuple[tuple, int]:
        """Cache the final single-row font and its real Tk height, without views.

        Keep only the current font/width's measurements; resizing invalidates
        them and repeated layout frames never create fonts or canvas items.
        """
        key = (id(self.lyrics), self.f_echo, self.width, self.chrome.scale)
        if getattr(self, "_backing_metric_key", None) != key:
            self._backing_metric_key = key
            self._backing_metric_cache = {}
        cache = self._backing_metric_cache
        if text not in cache:
            available = max(1.0, self.width - 2 * self.chrome.px(ECHO_SAFE_MARGIN))
            font = _font_for_single_row(text, self.f_echo, available)
            cache[text] = (font, tkfont.Font(font=font).metrics("linespace"))
        return cache[text]

    def _backing_min_height(self) -> int:
        """Keep room for backing vocals across consecutive expanded lyric scenes."""
        key = (self.chrome.scale, getattr(self, "wrap", None))
        if getattr(self, "_backing_height_key", None) != key:
            self._backing_height_key = key
            self._backing_height = 0
        return self._backing_height

    def _ensure_backing_height(self) -> None:
        """Two supported wrapped rows must fit without shrinking either voice.

        Tiny display sizes retain an unscaled soft halo. If that consumes the
        last pixels, grow the viewport by the measured deficit before painting.
        Pathological longer blocks still use the non-overlapping fallback.
        """
        self._backing_min_height()
        active = self._views.get(self.line_index)
        below = self._views.get(self.line_index + 1)
        space = self._backing_space(self.line_index)
        tail = self._backing_tail_clearance()
        upcoming = self._backing_space(self.line_index + 1)
        if (not (space or tail or upcoming) or active is None or below is None
                or any(v.height > 2 * v.line_height for v in (active, below))):
            return
        required = math.ceil(self._content_top + max(active.effect_padding,
                                                    tail + active.glyph_padding)
                             + active.height + active.glyph_padding + (space or 1)
                             + below.glyph_padding + below.height
                             + self._backing_bottom_room(self.line_index + 1, below))
        self._backing_height = max(self._backing_height, required)
        if required > self.height and not self._compact and self._collapse is None:
            positions = {i: v.y for i, v in self._views.items()}
            targets, glides = self._targets.copy(), self._glides.copy()
            self._resize_window(self.width, required, settling=True)
            # Resizing normally seats rows immediately. Here the new line's
            # retarget still owes its glide from the old preview position.
            self._targets, self._glides = targets, glides
            for index, y in positions.items():
                self._views[index].move_to(y)

    def _backing_geometry(self, index: int) -> tuple[int, int, int] | None:
        """Single-row height, ink padding and canvas padding at the final size."""
        echo = getattr(self, "_echo", None)
        if echo is not None and index == self._echo_line:
            return echo.height, echo.glyph_padding, echo.effect_padding
        lyr = getattr(self, "lyrics", None)
        if lyr is None or index < 0:
            return None
        text, _words = lyr.backing_at(index)
        if not text:
            _lead, text = _line_parts(lyr, index)
        if not text:
            return None
        from lyrica import bloom
        _font, height = self._backing_metrics(_backing_label(text))
        growth = height * self._growth / 2
        halo = bloom.OUTER_RADIUS if self._bloom > 0 and self.palette.glow else 0
        return (height, math.ceil(max(self.palette.outline, growth)),
                math.ceil(max(self.palette.outline, halo) + growth))

    def _backing_space(self, index: int) -> float:
        """Ink height plus both clearances, reserved for the lead's lifetime."""
        geometry = self._backing_geometry(index)
        if geometry is None:
            return 0.0
        height, pad, _effect = geometry
        space = height + 2 * pad + 2 * self.chrome.px(ECHO_VERTICAL_GAP)
        upper, lower = self._views.get(index), self._views.get(index + 1)
        if (upper is not None and lower is not None
                and any(v.height > 2 * v.line_height for v in (upper, lower))):
            required = (self._content_top + upper.effect_padding + upper.height
                        + upper.glyph_padding + space + lower.glyph_padding
                        + lower.height + lower.effect_padding)
            if required > self.height:
                # Unsupported taller blocks never enlarge the viewport. Decide
                # before rendering so suppressing an impossible echo leaves
                # the ordinary main preview readable, not waiting forever.
                return 0.0
        return space

    def _backing_tail_clearance(self) -> float:
        """Keep an outgoing response below the card even after its lead fades."""
        index = self.line_index - 1
        if getattr(self, "_echo", None) is not None and self._echo_line < self.line_index:
            index = self._echo_line
        geometry = self._backing_geometry(index)
        if geometry is None:
            return 0.0
        height, pad, effect = geometry
        return effect + height + pad + self.chrome.px(ECHO_VERTICAL_GAP)

    def _backing_bottom_room(self, index: int, view: LineView) -> float:
        """Reserve an upcoming lead's response before that lead is promoted."""
        geometry = self._backing_geometry(index)
        if geometry is None:
            return view.effect_padding
        height, pad, effect = geometry
        return max(view.effect_padding, view.glyph_padding
                   + self.chrome.px(ECHO_VERTICAL_GAP) + pad + height + effect)

    def _reserve_backing_targets(self, targets: dict[int, float]) -> None:
        """Move the active/preview pair only as far as measured ink requires.

        Prefer the established preview slot. Spend spare space below it first,
        then lift the lead, bounded by the card. No-ad-lib scenes are untouched.
        """
        index = self.line_index
        space = self._backing_space(index)
        tail = self._backing_tail_clearance()
        upcoming = self._backing_space(index + 1)
        if not (space or tail or upcoming):
            return
        active = self._views[index]
        below = self._views.get(index + 1)
        floor = self._content_top + max(active.effect_padding, tail + active.glyph_padding)
        if below is not None and index + 1 in targets:
            distance = active.height + active.glyph_padding + (space or 1) + below.glyph_padding
            bottom = self.height - below.height - self._backing_bottom_room(index + 1, below)
            targets[index + 1] = min(bottom, max(targets[index + 1], floor + distance))
            targets[index] = max(floor, min(targets[index], targets[index + 1] - distance))
        elif space:
            height, ink, pad = self._backing_geometry(index)
            # Include the echo's halo at the canvas edge, not between glyphs.
            bottom = (self.height - active.height - active.glyph_padding
                      - self.chrome.px(ECHO_VERTICAL_GAP) - ink - height - pad)
            targets[index] = max(floor, min(targets[index], bottom))
        else:
            targets[index] = max(floor, targets[index])

    def _row_targets(self, indices: list[int]) -> dict[int, float]:
        """Resting row positions, including fixed wrapped relay slots."""
        slots = self._multiline_relay_slots(indices)
        active_y = slots[1] if slots is not None else self.anchor_y
        targets = {self.line_index: self._safe_view_y(
            self._views[self.line_index], active_y)}

        cursor = active_y
        for index in sorted((i for i in indices if i < self.line_index),
                            reverse=True):
            view = self._views[index]
            if (slots is not None and index == self.line_index - 1
                    and view.height > view.line_height):
                cursor = slots[0]
            else:
                cursor -= view.height + self.row_gap
            targets[index] = self._safe_view_y(view, cursor)

        cursor = active_y
        upper = self._views[self.line_index]
        for index in sorted(i for i in indices if i > self.line_index):
            view = self._views[index]
            if (slots is not None and index == self.line_index + 1
                    and view.height > view.line_height):
                cursor = slots[2]
            else:
                cursor += upper.height + self.row_gap
            targets[index] = self._safe_view_y(view, cursor)
            upper = view
            cursor = targets[index]
        self._reserve_backing_targets(targets)
        return targets

    def _retarget(self, indices: list[int], animate: bool) -> None:
        """Place the active line and stack the rest around its relay slots."""
        if self.line_index not in self._views:
            return
        targets = self._row_targets(indices)
        for index in sorted(indices):
            view = self._views[index]
            # A view seen for the first time starts from wherever it was born,
            # so it travels in with the rest. Snapping it into place was what
            # made arriving lines land on top of lines still moving.
            previous = self._targets.get(index, view.y)
            target = targets[index]
            self._targets[index] = target
            if not animate:
                view.move_to(target)
                self._glides.pop(index, None)
            elif abs(previous - target) >= 1:
                # Displacement decaying, not a position being driven: a change
                # landing mid-glide adds to the journey instead of restarting it.
                remaining = self._glides[index].offset() if index in self._glides else 0.0
                distance = previous - target + remaining
                duration, curve = self._row_glide_motion(index, view, distance)
                self._glides[index] = motion.Glide(
                    distance, duration, curve)

    def _row_glide_motion(self, index: int, view: LineView,
                          distance: float = 0.0) -> tuple[float, tuple]:
        """Clock and curve for one row, coupling multi-row neighbours.

        Ordinarily the stagger is the motion's character. Two wrapped rows
        amplify its relative displacement enough for the new active line to
        catch the outgoing one, though. Use the ordinary weighted curve and
        request its full 45 ms drag, reducing only the unsafe fraction against
        the actual visual clearance between these two views.
        """
        active = self._views.get(self.line_index)
        both_multiline = (
            active is not None
            and view.height > view.line_height
            and active.height > active.line_height)
        adjacent_pair = abs(index - self.line_index) == 1 and both_multiline
        active_has_pair = (
            index == self.line_index and both_multiline
            and any(abs(other - index) == 1
                    and other_view.height > other_view.line_height
                    for other, other_view in self._views.items()))
        slots = self._multiline_relay_slots(sorted(self._views))
        relay_step = slots[1] - slots[0] if slots is not None else None
        base_duration = (motion.multiline_duration(
            relay_step if relay_step is not None else abs(distance),
            view.line_height, self.row_gap)
            if active_has_pair or adjacent_pair else motion.DURATION_MS)
        if active_has_pair:
            return base_duration, motion.MULTILINE_CURVE
        if adjacent_pair:
            if relay_step is None:
                nominal_gap = self.row_gap
            elif index < self.line_index:
                nominal_gap = relay_step - view.height
            else:
                nominal_gap = relay_step - active.height
            clearance = max(0.0, nominal_gap - active.glyph_padding
                            - view.glyph_padding - 1)
            stagger = motion.safe_stagger(
                abs(distance), clearance, base_duration,
                motion.MULTILINE_STAGGER_MS, motion.MULTILINE_CURVE)
            return base_duration + stagger, motion.MULTILINE_CURVE
        return motion.row_duration(index, self.line_index), motion.SCROLL_CURVE

    def _advance_glides(self) -> bool:
        moving = False
        settled = False
        for index, glide in list(self._glides.items()):
            view = self._views.get(index)
            if view is None:
                del self._glides[index]
                continue
            offset = glide.offset()
            view.move_to(self._targets[index] + offset)
            if glide.done:
                view.move_to(self._targets[index])
                del self._glides[index]
                settled = True
            else:
                moving = True
        self._keep_gliding_rows_apart()
        relay_hold = self._relay_hold
        relay_finished = (bool(relay_hold)
                          and not any(index in self._glides
                                      for index in relay_hold))
        if relay_finished:
            relay_hold.clear()
        # One final restyle is required after settling: held multiline rows
        # remain fully visible during the relay and disappear only now.
        return moving or settled or relay_finished

    def _seat_preview_below_active(self, index: int, view: LineView) -> bool:
        """Seat the upcoming row at its slot and cap the active row above it.

        One implementation for the two places that need it: the collision guard
        inside the glide step, and the frame-boundary contract at the end of the
        tick. They carried near-identical copies that differed on a single line
        — where the preview is pinned — so whichever ran last silently decided
        the frame, and which one that was depended on whether the scene happened
        to be stable. The resting target wins, because that is the answer the
        frame-boundary contract was already imposing on every ordinary frame.

        Resolve the overlap by advancing the active row upward, never by
        ejecting the preview below the canvas. True once the two glyph boxes are
        clear of each other. A row that is still gliding is never jumped: the
        preview waits dissolved until the rise has cleared it, and that is the
        separation `_present_incoming_preview` starts its entrance fade on.

        Both callers run in an ordinary frame, and neither is the redundant one
        — checked, because a second call that is a no-op by construction looks
        like one that can go:

        * They cover different frames. The glide step is inside `render_lyrics`,
          so it does not run at all while playback is paused or the scene was
          mounted statically; the frame contract does, and is the only seating
          those frames get. The contract in turn is gated on a stable scene, so
          it does not run while any presentation fade is in flight; the glide
          step does, and is the only seating *those* frames get.
        * The order matters inside the glide step. Capping the active row is
          what the two separation loops below then chain their spans off, so
          seating after them instead of before would space every other row
          against an active row that has not been capped yet.
        * The scene can change between them without anything having moved.
          `_restyle` runs in between and sets each row's growth, and
          `glyph_padding` is derived from it, so two boxes clear of each other
          at the glide step can be overlapping by the frame boundary.

        The repeat is cheap where it is redundant, which is what makes leaving
        it right: every step here is arithmetic on numbers already held, and
        `move_to` returns without touching the canvas when the distance rounds
        to zero. A settled frame therefore costs no Tcl at all.
        """
        view.move_to(self._safe_view_y(view, self._targets.get(index, view.y)))
        active = self._views.get(self.line_index)
        if active is None:
            return True
        active.move_to(self._safe_view_y(active, active.y))
        active_bottom = active.glyph_vertical_span()[1]
        preview_top = view.glyph_vertical_span()[0]
        reservation = self._backing_space(self.line_index)
        if (active_bottom + reservation > preview_top
                and self.line_index not in self._glides):
            wanted = active.y - math.ceil(active_bottom + reservation - preview_top)
            tail = self._backing_tail_clearance()
            if reservation or tail:
                floor = self._content_top + max(active.effect_padding,
                                                tail + active.glyph_padding)
                wanted = max(floor, wanted)
            active.move_to(self._safe_view_y(active, wanted))
            active_bottom = active.glyph_vertical_span()[1]
        separated = active_bottom + reservation <= preview_top
        if reservation and not separated:
            self._incoming_fades[index] = (id(view), None)
        return separated

    def _preview_waiting(self, index: int) -> bool:
        """Only a completely dissolved preview may yield its band to an echo."""
        marker = getattr(self, "_incoming_fades", {}).get(index)
        view = getattr(self, "_views", {}).get(index)
        return (index > getattr(self, "line_index", -1) and view is not None
                and marker is not None and marker == (id(view), None))

    def _keep_gliding_rows_apart(self) -> None:
        """Keep staggered row trajectories from crossing the active row.

        A regular multi-row relay pre-bounds its stagger against the available
        gap, so this is chiefly the fallback for a new line change interrupting
        an older glide. In that case anchor the active view and push rows above
        and below away only for the overlapping part of that frame; their
        individual glides still determine every other pixel of the journey.
        """
        ordered = sorted(self._views)
        if self.line_index not in self._views:
            return
        active_at = ordered.index(self.line_index)
        active = self._views[self.line_index]

        # The active row and the next chronological row are both mandatory, and
        # a new active row begins where it used to wait — at the lower slot the
        # newly created preview is also born into.
        incoming_index = self.line_index + 1
        incoming = self._views.get(incoming_index)
        if incoming is not None and self._is_incoming_context(incoming_index):
            self._seat_preview_below_active(incoming_index, incoming)

        lower_top = active.glyph_vertical_span()[0]
        for index in reversed(ordered[:active_at]):
            view = self._views[index]
            _top, bottom = view.glyph_vertical_span()
            space = self._backing_space(index)
            if (getattr(self, "_echo", None) is not None
                    and self._echo_line < index == self.line_index - 1):
                space = max(space, self._backing_space(self._echo_line))
            if bottom + space > lower_top:
                view.move_to(view.y - math.ceil(bottom + space - lower_top))
            lower_top = view.glyph_vertical_span()[0]

        upper_bottom = active.glyph_vertical_span()[1]
        for index in ordered[active_at + 1:]:
            view = self._views[index]
            top, _bottom = view.glyph_vertical_span()
            if top < upper_bottom:
                wanted = view.y + math.ceil(upper_bottom - top)
                if index == incoming_index and self._is_incoming_context(index):
                    wanted = self._safe_view_y(view, wanted)
                view.move_to(wanted)
            upper_bottom = view.glyph_vertical_span()[1]

    def _text_scene_views(self) -> list:
        """Every row a presentation fade owns, the backing vocal included."""
        views = list(self._views.values())
        if self._echo is not None:
            views.append(self._echo)
        return views

    @staticmethod
    def _text_scene_state(views: list) -> tuple:
        """What decides the colour Tk is currently holding for every glyph.

        A `LineView` writes a glyph's fill only when its own `_state` changes:
        `show_inactive` and `show_sweep` both return early otherwise, and
        `set_palette` and `set_active` clear that state rather than repainting.
        So an unchanged `_state`, over an unchanged palette and an unchanged
        count of items, says nothing has touched a fill since this was last
        read — which is what lets a constant progress be applied once instead
        of once per frame.

        The views go in by object rather than by `id`, so a row rebuilt at the
        address of the one it replaced cannot pass for it.
        """
        return tuple((view, view._state, view.palette.backdrop,
                      len(view._items), len(view._outline))
                     for view in views)

    def _hold_text_scene_washed(self) -> None:
        """Keep the scene at the backdrop while the panel expands into it.

        The expansion runs for `COLLAPSE_MS`, about twenty frames, and asked
        for progress 0.0 on every one of them — the same colour written to the
        same ~180 glyphs and their outline rings, twenty times, sharing the
        frame with the most expensive thing the app does. Applied once now, and
        again only when a renderer has actually repainted something.
        """
        if self._presented_scene == self._text_scene_state(
                self._text_scene_views()):
            return
        self._fade_text_scene(0.0)

    def _fade_text_scene(self, progress: float) -> None:
        """Present every lyric glyph between the wash and its true colour."""
        # `entry[3]` remains the renderer's target colour. Only the colour sent
        # to Tk is blended, so the ordinary sweep can keep calculating its true
        # state while this short presentation effect catches up with it.
        #
        # Two savings, because a scene is a great many items: three rows of
        # sixty characters is ~180 texts, and in keyed mode each character
        # carries a ring of outline copies as well, so the same frame is well
        # over a thousand more.
        #
        # `_between` parses a hex colour and formats another, and it was asked
        # once per item for an answer that depends only on the target colour.
        # A frame holds a handful of those — the ramp's two ends, whatever the
        # feather is passing through, `palette.side`, the outline's black — so
        # it is memoised for the length of the call.
        #
        # And when every glyph of a row lands on the same presented colour it
        # is written by the row's own tag in one Tcl call rather than one per
        # item. That is not the rare case: it is every inactive row, and it is
        # every frame of a wash, where the blend collapses to the backdrop
        # whatever each glyph was heading for. Same trick, and the same reason,
        # as `present_inactive` and `set_visible` inside `LineView`.
        canvas = self.canvas
        views = self._text_scene_views()
        for view in views:
            backdrop = view.palette.backdrop
            shown: dict[str, str] = {}
            for entry in view._items:
                target = entry[3]
                if target not in shown:
                    shown[target] = _between(backdrop, target, progress)
            presented = set(shown.values())
            if len(presented) == 1:
                canvas.itemconfigure(view._text_tag, fill=presented.pop())
            elif presented:
                for entry in view._items:
                    canvas.itemconfigure(entry[2], fill=shown[entry[3]])
            if view._outline:
                # Every copy in the ring is the same black at the same
                # progress, so there is nothing here to iterate at all.
                canvas.itemconfigure(
                    view._outline_tag,
                    fill=_between(backdrop, OUTLINE_COLOUR, progress))
        # Only 0.0 is ever held for more than a frame, so that is the only one
        # worth remembering; anything else recorded here would be compared
        # against once and never match.
        self._presented_scene = (
            self._text_scene_state(views) if progress == 0.0 else None)

    def _advance_fade(self, started: float | None, duration: float,
                      *, appearing: bool) -> tuple[bool, float | None]:
        """Advance one text-scene fade and return (still_moving, new_start)."""
        if started is None:
            return False, None
        now = time.monotonic()
        done = now >= started + duration
        progress = motion.cubic_bezier(
            1.0 if done else (now - started) / duration, motion.RESIZE_CURVE)
        self._fade_text_scene(progress if appearing else 1.0 - progress)
        if done:
            return False, None
        return True, started

    def _begin_outgoing_fade(self) -> None:
        """Settle non-colour effects before the outgoing lyrics dissolve."""
        for view in self._views.values():
            view.set_active(False)
        if self._echo is not None:
            self._echo.set_active(False)
        self._outgoing_fade_at = (self._loading.deadline if self._loading.lyrics_at
                                  else time.monotonic())

    def _advance_outgoing_fade(self) -> bool:
        moving, self._outgoing_fade_at = self._advance_fade(
            self._outgoing_fade_at, OUTGOING_FADE_S, appearing=False)
        return moving

    def _advance_lyrics_fade(self) -> bool:
        if self._lyrics_fade_at is None:
            return False
        moving, self._lyrics_fade_at = self._advance_fade(
            self._lyrics_fade_at, LYRICS_FADE_S, appearing=True)
        if not moving:
            # The scene has already revealed this row. A preview still hidden
            # behind a backing vocal keeps its entrance for when there is room.
            index = self.line_index + 1
            preview = self._views.get(index)
            if preview is not None and preview._visible:
                self._incoming_fades.pop(index, None)
        return moving

    def _advance_cut_fade(self) -> bool:
        """Bring a clock-corrected scene out of the wash without scrolling it."""
        moving, self._cut_fade_at = self._advance_fade(
            self._cut_fade_at, CUT_CORRECTION_FADE_S, appearing=True)
        return moving

    def _mount_static_lyrics(self, snap: Snapshot) -> None:
        """Build one truthful paused frame without advancing presentation time.

        A promotion is still a visual state change when the player is paused:
        its card, geometry and words all belong together.  What pause forbids
        is motion, not construction.  This path therefore lands directly at
        the target size and reported playback position, with no beam, glides,
        bloom or transition clocks.  The word sweep is painted once at that
        position and remains frozen until live transport resumes.
        """
        self._retarget_size(animate=False)
        self._collapse = None
        self._glides.clear()
        self._cuts_discontinuous = False
        self._cut_fade_at = None
        self._lyrics_reveal_pending = False
        self._lyrics_fade_at = None

        lyr = self.lyrics
        if self._lyrics_state == LYRICS_UNKNOWN or lyr is None or not lyr.synced or not lyr.lines:
            self._clear_views()
            self.line_index = -1
            return

        self._settle_cuts(lyr, snap)
        pos = self._song_position(snap) + self.offset
        index = _display_line_index(lyr, pos)
        waiting = index < 0
        if waiting:
            index = 0
        self._go_to_line(index, lyr, animate=False)
        self._glides.clear()

        active = self._views.get(self.line_index)
        if active is not None:
            if waiting:
                active.show_inactive(self.palette.unsung)
            elif active.words:
                word, fraction = lyr.word_progress_at(
                    self.line_index, pos + WORD_LEAD_S)
                active.show_sweep(word, fraction)
            else:
                active.show_lit()

        backing_pos = pos + _backing_lead_s(lyr, self.line_index)
        self._show_backing(lyr, backing_pos, effects=False)
        # A previous scene may have left presentation colours between the wash
        # and their targets. Static mounting has no fade clock to finish them.
        self._fade_text_scene(1.0)

    # --- render ---
    def _library_observation(self, snap: Snapshot) -> dict | None:
        now = time.monotonic()
        if self._library_sample is snap and now < self._library_check_at:
            return self._library_request
        previous = self._library_sample
        self._library_sample = snap
        self._library_check_at = now + 0.5
        if (not snap.observation_id and not snap.playing and not snap.session_ambiguous
                and previous and previous.ok
                and snap.playback_key() == previous.playback_key()):
            return self._library_request
        identity = self._browser_source.identity_for(snap) if self._browser_source else None
        self._dj_chapters = getattr(identity, "chapters", "")
        self._dj_recognition = getattr(identity, "recognition", None)
        self._dj_tagged = getattr(identity, "dj_set", False)
        try:
            self._library_request = playback_request(snap, identity)
        except ValueError:
            self._library_request = None
        return self._library_request

    def _observe_source_track(self, snap: Snapshot) -> None:
        request = self._library_observation(snap)
        if not self._library and request and not request["external_id"]:
            request = None
        if snap.session_ambiguous:
            self._loading.bindable = False
        if (self._loading.mix or snap.playback_key() != self._fetching_key
                or request != self._loading.library_request
                or snap.session_ambiguous != self._loading.snapshot.session_ambiguous
                or snap.library_pending != self._loading.snapshot.library_pending):
            self._fetching_key = snap.playback_key()
            self._start_fetch(snap, request)

    def _record_playback_latency(self, frame_started: float, now: float) -> None:
        """Record each stage once, after Tk has been given a visible frame."""
        track = self._shown
        timing = track.timing
        if track is not self._loading or timing is None:
            return
        if timing.card_ms is None:
            if not self._card_text or not self._card_text[0]:
                return
            timing.card_ms = round((now - timing.detected_at) * 1000)
            logger.info("playback latency source=%s path=%s stage=card elapsed_ms=%d",
                        timing.source, timing.path, timing.card_ms)
        if self._lyrics_state != LYRICS_PRESENT or self._lyrics_reveal_pending:
            return
        # The first fade frame can still be identical to the backdrop.
        if ((self._lyrics_fade_at is not None and frame_started <= self._lyrics_fade_at)
                or (self._cut_fade_at is not None and frame_started <= self._cut_fade_at)):
            return
        view = self._views.get(self.line_index)
        if view is not None and view._visible:
            logger.info("playback latency source=%s path=%s stage=lyrics elapsed_ms=%d card_ms=%d",
                        timing.source, timing.path, round((now - timing.detected_at) * 1000),
                        timing.card_ms)
            track.timing = None

    def _tick(self):
        frame_started = time.monotonic()
        self._drain_actions()
        if self._closing:
            # Before the root, because half the border is not a widget: it is a
            # window of its own with a GDI bitmap in it, and destroying the Tk
            # side first would leave the light on screen with nothing under it
            # until the process actually ended.
            self._drop_beam()
            # Nothing may run after this: every line below touches a widget.
            self.root.destroy()
            return
        if self._hidden:
            # Nothing to draw and nobody watching. The session reader keeps
            # polling on its own thread, so this stays cheap without going
            # stale: bringing it back resyncs on the very next tick.
            self.root.after(SLOW_TICK_MS, self._tick)
            return

        preview = self._demo.frame(time.monotonic()) if self._demo else None
        if self._demo and not preview:
            self._demo = None
        snap, mix = preview or (self.reader.snapshot, None)
        if not preview and self._dj:
            mix = self._observe_mix(snap)
        if mix:
            if (mix is not self._loading.mix or snap.playback_key() != self._fetching_key
                    or (self._shown is self._loading and self.track_key != mix.key)):
                self._fetching_key = snap.playback_key()
                self._start_fetch(snap, mix=mix)
            if not preview and mix.song.title and self._loading.cover is None:
                cover = self._dj.cover_for(mix)
                if cover:
                    track = self._loading
                    track.cover = cover.data
                    if cover.shape != self._shape_gen:
                        self._queue_art_build(track, cover.data)
                    elif track is self._shown:
                        self._offer_art(track.gen, cover.shape, cover.art)
                    else:
                        track.art = cover.art
            if mix.ready:
                self._loading.lyrics = mix.lyrics
                self._loading.lyrics_state = lyrics_state(mix.lyrics)
        elif snap.ok and (self._library or (self._browser_source and browser_family(snap.app))):
            self._observe_source_track(snap)
        elif not snap.ok and self._shown.mix and self._shown.mix.key.startswith("demo/"):
            self._fetching_key = ""
            self._start_fetch(Snapshot())
            self._promote()
        elif self._library:
            self._loading.bindable = False
            self._fetching_key = ""
            self._library_sample = None
            self._library_request = None
        elif not snap.ok:
            self._fetching_key = ""
        elif (self._loading.mix or snap.playback_key() != self._fetching_key
              or snap.library_pending != self._loading.snapshot.library_pending
              or snap.session_ambiguous != self._loading.snapshot.session_ambiguous):
            self._fetching_key = snap.playback_key()
            self._start_fetch(snap)
        # After observing the session change. A result for the outgoing track
        # can land in the same tick as the new snapshot; advancing the
        # generation first keeps that late answer from repainting the frame we
        # deliberately froze.
        self._drain_worker_results()
        self._advance_seek(snap)
        retry_art_at = self._loading.retry_art_at
        if (retry_art_at is not None and time.monotonic() >= retry_art_at
                and snap.ok and snap.playback_key() == self._loading.snapshot.playback_key()):
            self._start_artwork(self._loading, player_only=True)
        interval = SLOW_TICK_MS
        promoted = False
        if self._loading is not self._shown:
            target_scene = self._promotion_scene()
            card_due = target_scene is not None and time.monotonic() >= self._loading.card_at
            if self._outgoing_fade_at is not None:
                if self._advance_outgoing_fade():
                    interval = FAST_TICK_MS
                elif card_due:
                    # A delayed frame still gives the new card time on screen
                    # before its words begin to appear.
                    if self._loading.lyrics_at:
                        self._loading.lyrics_at = max(
                            self._loading.lyrics_at, time.monotonic() + CARD_BEFORE_LYRICS_S)
                    self._promote(
                        target_scene,
                        fade_lyrics=(target_scene == SCENE_READY
                                     and self._loading.lyrics_state == LYRICS_PRESENT))
                    promoted = True
                else:
                    # A further skip started a new lookup during the fade.
                    # Its own answer or deadline decides when to show the card.
                    self._clear_views()
                    self.line_index = -1
            elif (target_scene is not None and (self._views or self._echo)
                  and (not self._loading.lyrics_at or not card_due)
                  and (snap.playing or self._loading.visible_lyrics_state != LYRICS_PRESENT)):
                # Freeze and dissolve the old rows before mounting the next
                # song at its own playback position, even on a warm cache hit.
                self._begin_outgoing_fade()
                self._advance_outgoing_fade()
                interval = FAST_TICK_MS
            elif card_due:
                self._promote(target_scene, fade_lyrics=(
                    snap.playing and self._shown.snapshot.ok
                    and self._loading.lyrics_state == LYRICS_PRESENT))
                promoted = True
            elif target_scene is not None:
                # Use the same frame cadence as a visible outgoing fade.
                interval = FAST_TICK_MS
        # Read from the shown track rather than kept as a copy of it. A song put
        # up on the deadline goes up not knowing whether it has words, and its
        # answer lands in the same `Track` a moment later — copied at the
        # promotion, that answer was written where nobody looked, and a song
        # with no lyrics stayed expanded until the next track change. It is the
        # same song, so there is nothing crossed about hearing it out.
        self._lyrics_state = self._shown.visible_lyrics_state
        self.lyrics = self._shown.lyrics
        late_reveal = False
        scene_changed = promoted
        if (self._shown.scene == SCENE_CARD_ONLY
                and self._lyrics_state != LYRICS_UNKNOWN):
            self._shown.scene = SCENE_READY
            scene_changed = True
            if self._lyrics_state == LYRICS_PRESENT:
                # CARD_ONLY contains no lyric items. The first render below
                # builds the right three rows directly at the current playback
                # time, then this clock reveals them as one scene.
                if self._compact:
                    self._lyrics_reveal_pending = True
                    self._lyrics_fade_at = None
                else:
                    self._lyrics_fade_at = time.monotonic()
                late_reveal = True

        # The old visual state may be held while the next track is assembling,
        # but it must never move to the next track's clock. The same gate stops
        # every time-based visual when playback is paused or the session drops.
        current_source = self._library is None or self._loading is self._shown
        live_transport = current_source and transport_is_live(self._shown, snap)
        if (snap.ok and not snap.session_ambiguous
                and self._shown is self._loading
                and self._shown.snapshot.playback_key() == snap.playback_key()):
            if self._pending_art is not None:
                self._apply_art()
        elif self._thumb_image is not None or self._backdrop_item is not None:
            # During a DJ transition the outgoing title still owns its sleeve.
            # Promotion swaps both together or clears the sleeve on a miss.
            same_set = (self._shown is not self._loading and self._shown.mix and mix
                        and not snap.session_ambiguous
                        and self._shown.snapshot.playback_key() == snap.playback_key())
            if not same_set:
                self._forget_cover()
        elif self._shown is not self._loading:
            self.canvas.itemconfigure(self._thumb_item, state="hidden")
        shown = self._shown.snapshot if self._shown.snapshot.ok else snap
        card = self._card_text
        if self._shown is self._loading or not self._shown.snapshot.ok or card is None:
            if self._shown.mix:
                card = self._dj_header.text(self, shown)
            else:
                card = self._card_for(shown, self._source_for_card(shown, snap))
        header_changed = self._dj_header.slot is not self._shown.mix
        self._dj_header.sync(self, snap if current_source else shown, time.monotonic())
        if card != self._card_text or header_changed:
            self._card_text = card
            title, artists = card
            self.canvas.itemconfigure(self._title_item, text=title)
            self.canvas.itemconfigure(self._artist_item, text=artists)
            self._lay_out_card(title, artists)
            self._place_thumb()

        paused_current = (
            current_source and snap.ok and not snap.playing and self._shown.snapshot.ok
            and snap.playback_key() == self._shown.snapshot.playback_key())
        # A resize asks for exactly what a promotion asks for: the whole scene
        # built again, at the size and font it has now. Consumed whatever the
        # answer is, because a live transport rebuilds through the render below
        # and a mount would only be the same frame twice.
        gliding = self._scale_gliding and self._collapse is not None
        # Held, not spent, while the panel is still travelling: mounting now
        # would build the scene into a window that is not the one it was sized
        # for. Read against the collapse as well as the flag, so a glide that
        # ended by any road other than its own last frame cannot strand it.
        rescaled = self._static_mount_pending and not gliding
        if not gliding:
            self._static_mount_pending = False
        static_mounted = paused_current and (
            scene_changed or rescaled or self._want_compact() != self._compact)
        if static_mounted:
            self._mount_static_lyrics(snap)
        elif live_transport:
            if self._advance_beam():
                interval = BEAM_TICK_MS
            self._retarget_size()
            if self._advance_collapse():
                interval = FAST_TICK_MS
            self._refit_views()
        if self._collapse is not None and not live_transport:
            # A size the keyboard asked for still has to arrive when nothing is
            # playing. Until a resize could arm one, the only thing that did was
            # a track changing, so reaching this exclusively through the live
            # branch cost nothing; now a panel paused halfway through a move
            # stays halfway through it, which is worse than never having moved.
            if self._advance_collapse():
                interval = FAST_TICK_MS
            self._refit_views()

        # `_advance_collapse` clears its clock only after applying the exact
        # final geometry. Start the lyric clock after that point, never on the
        # last resize frame, so the two effects cannot visually overlap.
        if (self._lyrics_reveal_pending and not self._compact
                and self._collapse is None):
            self._lyrics_reveal_pending = False
            self._lyrics_fade_at = time.monotonic()

        lyr = self.lyrics
        lyrics_revealing = (
            self._lyrics_reveal_pending or self._lyrics_fade_at is not None)
        render_lyrics = (self._lyrics_state != LYRICS_UNKNOWN and not static_mounted and not gliding
                         and (live_transport or late_reveal or lyrics_revealing))
        if render_lyrics and lyr is not None and lyr.synced and lyr.lines:
            self._settle_cuts(lyr, snap)
            # Through the cuts first: the player's position is a place in a
            # video, and the lyrics are written against the recording. Without
            # any they are the same number.
            pos = self._song_position(snap) + self.offset
            index = _display_line_index(lyr, pos)
            # Before the first line there is no active line, and the panel used
            # to sit empty until the singing started — which on a video with a
            # twenty-second intro is twenty seconds of the overlay pretending it
            # knows less than it does. The song is identified and its words are
            # already here, so the first line waits on screen instead, unlit.
            waiting = index < 0
            if waiting:
                index = 0
            corrected = self._cuts_discontinuous
            if corrected:
                # A late intro/outro answer is a clock discontinuity, like a
                # seek. Land on the truthful row in one frame; gliding through
                # the intervening lyrics would briefly present every one as if
                # it were being sung.
                self._glides.clear()
                if not lyrics_revealing:
                    self._cut_fade_at = time.monotonic()
                self._cuts_discontinuous = False
            if index != self.line_index:
                self._go_to_line(
                    index, lyr,
                    animate=False if corrected or late_reveal else None)

            if self._advance_glides():
                # Brightness follows position, so it has to be recomputed while
                # anything is still moving — otherwise a line would travel out
                # of the frame at full strength and be clipped rather than fade.
                self._restyle()
                interval = FAST_TICK_MS
            active = self._views.get(self.line_index)
            if active is None:
                pass
            elif waiting:
                # Held at the unsung level whether or not it has word timings:
                # nothing has been sung yet, and that is precisely what it says.
                active.show_inactive(self.palette.unsung)
            elif active.words:
                word, fraction = lyr.word_progress_at(self.line_index,
                                                      pos + WORD_LEAD_S)
                active.show_sweep(word, fraction)
                # Advanced every frame rather than only when the front moves:
                # the bloom is a decay in time, and between two words the front
                # stands still while the light behind it still has to drain.
                if (self._cut_fade_at is None and not lyrics_revealing
                        and active.advance_bloom(time.monotonic())) or word >= 0:
                    interval = FAST_TICK_MS
            else:
                # No word timing for this line: light all of it. Leaving it dim
                # would say none of it has been sung, about the line playing.
                active.show_lit()
            # Outside every branch, so a line with no word timings takes its
            # backing down instead of leaving the last one frozen over it.
            if self._cut_fade_at is None:
                backing_pos = pos + _backing_lead_s(lyr, self.line_index)
                self._show_backing(
                    lyr, backing_pos, effects=not lyrics_revealing)
                if self._echo is not None:
                    interval = FAST_TICK_MS
            else:
                self._clear_backing()
            if self._advance_cut_fade():
                interval = FAST_TICK_MS
            if self._lyrics_reveal_pending:
                # The renderer updates true target colours on every frame;
                # overwrite only their presentation colour until the resize
                # has completely settled. Only when it has actually updated
                # one, though — see `_hold_text_scene_washed`.
                self._hold_text_scene_washed()
                if live_transport and self._collapse is not None:
                    interval = FAST_TICK_MS
            elif self._advance_lyrics_fade():
                interval = FAST_TICK_MS

        # A stable lyric scene always contains the current row and the
        # immediately upcoming row. This is a frame contract, not an animation:
        # keep it outside the live-render branch so it also runs when playback
        # is paused or the scene was mounted statically after a restart.
        # Presentation fades and geometry changes can alter Tk's real fill/state
        # while LineView still caches the intended colour, so reassert it after
        # every other renderer has had its turn.
        stable_lyrics_scene = (
            lyr is not None and lyr.synced and bool(lyr.lines)
            and self._lyrics_state == LYRICS_PRESENT
            and self._outgoing_fade_at is None
            and not self._lyrics_reveal_pending
            and self._lyrics_fade_at is None
            and self._cut_fade_at is None)
        if stable_lyrics_scene and self._present_incoming_preview():
            interval = FAST_TICK_MS

        if self._shown.mix and self._dj_header.advance(self, time.monotonic(), live_transport):
            interval = FAST_TICK_MS

        # Tk's timer starts after drawing. Target a start-to-start interval,
        # then cap it by the absolute card deadline without charging work twice.
        now = time.monotonic()
        if self._shown.timing is not None:
            self._record_playback_latency(frame_started, now)
        delay = interval - round((now - frame_started) * 1000)
        if self._shown is not self._loading and self._loading.lyrics_at:
            delay = min(delay, math.ceil((self._loading.card_at - now) * 1000))
        self.root.after(max(1, delay), self._tick)

    def _present_incoming_preview(self) -> bool:
        """Guarantee the next lyric below; true while its fade is moving."""
        incoming_index = self.line_index + 1
        incoming = self._views.get(incoming_index)
        if incoming is None or not self._is_incoming_context(incoming_index):
            return False
        if (self._backing_space(self.line_index) or self._backing_tail_clearance()
                or self._backing_space(incoming_index)):
            height = self.height
            self._ensure_backing_height()
            if self.height != height:
                # A late ink/style change can consume the last reserved
                # pixels. Apply the same measured viewport policy here as at
                # line creation, including a scene mounted while paused.
                self._retarget(sorted(self._views), animate=bool(self._glides))
        # Final-frame geometry contract.  The collision guard runs earlier in
        # the tick, but a newly active view and a newly created preview share
        # the lower slot and later layout work can displace the preview again,
        # so the seating is asserted once more here. Once settled it is a no-op.
        separated = self._seat_preview_below_active(incoming_index, incoming)
        if getattr(self, "_echo", None) is not None:
            # Seating can move a lead after its echo was painted (including
            # paused frames and a late restyle). Carry the reservation and the
            # actual echo together through this final geometry boundary.
            self._keep_gliding_rows_apart()
            if not self._place_backing_y(self._views.get(self._echo_line)):
                self._clear_backing()
        target_colour = self._incoming_preview_colour(incoming_index, incoming)
        incoming_fades = self._incoming_fades
        marker = incoming_fades.get(incoming_index)
        fading = False
        colour = target_colour
        if (marker is not None and marker[0] == id(incoming)
                and self.palette.washed):
            started = marker[1]
            if started is None and separated:
                started = time.monotonic()
                incoming_fades[incoming_index] = (id(incoming), started)
            if started is None:
                progress = 0.0
                fading = True
            else:
                elapsed = time.monotonic() - started
                progress = min(1.0, elapsed / INCOMING_FADE_S)
                fading = progress < 1.0
                if not fading:
                    incoming_fades.pop(incoming_index, None)
            eased = motion.cubic_bezier(progress, motion.RESIZE_CURVE)
            colour = _between(self.palette.backdrop, target_colour, eased)
        elif marker is not None and not separated and self._backing_space(self.line_index):
            colour = glass.hex_of(self.palette.backdrop)
            fading = True
        elif marker is not None:
            incoming_fades.pop(incoming_index, None)
        # This is deliberately reasserted at every stable frame.  Tk's actual
        # item state and fill can be changed by a presentation effect without
        # changing LineView's target caches; the tag-based implementation is a
        # constant two Tcl calls regardless of how long the wrapped line is.
        incoming.present_inactive(colour)
        if self._preview_waiting(incoming_index) and self._backing_space(self.line_index):
            # A colour-keyed panel cannot dissolve into its desktop backdrop:
            # hide outlines too until the reserved band is actually clear.
            incoming.set_visible(False)
        # This wrote a presentation colour over the whole row without changing
        # anything a `LineView` records, which is exactly the case
        # `_text_scene_state` cannot see. Say so, rather than let a later wash
        # read an unchanged scene and leave this row lit.
        self._presented_scene = None
        return fading

    def _drop_beam(self) -> None:
        """Take the border down, both halves of it. Safe to call twice.

        The canvas half needs a live interpreter to let go of its items and the
        companion half does not, so this is written to survive a root that has
        already gone: the loop can end because something destroyed it, and a
        layered window nobody destroyed is a ring of light left on the desktop.
        """
        beam, self.beam = self.beam, None
        if beam is None:
            return
        try:
            beam.destroy()
        except tk.TclError:
            # `Ring.destroy` takes the companion down first for exactly this
            # case, so what is lost here is a canvas item on a canvas that no
            # longer exists.
            logger.debug("the border's canvas was already gone", exc_info=True)

    def _advance_beam(self) -> bool:
        """Move the border light. True while it needs the loop kept awake."""
        if self.beam is None:
            return False
        now = time.monotonic()
        dt = min(0.25, now - (self._beam_at or now))
        self._beam_at = now
        character = self.meter.character(dt or 1 / 60)
        if self._shown.mix:
            self._dj_header.level = character.level
        self.beam.advance(dt, character, self.palette)
        return True

    def _visibility(self, view: LineView) -> float:
        """How present a line is, from where it sits rather than from its index.

        A line fades as it nears either edge and is gone before it reaches one.
        That is what stops a line ever being seen half-clipped by the frame: it
        has already faded out by the time the edge would cut it.

        The upper edge reserves the card lane, so even a soft halo must be gone
        before entering it. At the lower edge the complete halo is already kept
        on-canvas by ``_safe_view_y``; fade against the grown glyph box there.
        A wrapped upcoming row otherwise lands with its halo exactly at the
        canvas edge and is assigned zero visibility despite all of its text
        being safely present.
        """
        fade = max(1, self.chrome.px(FADE_ZONE))
        top, _visual_bottom = view.visual_vertical_span()
        _glyph_top, bottom = view.glyph_vertical_span()
        room = min((top - self._content_top) / fade,
                   (self.height - bottom) / fade, 1.0)
        return max(0.0, room)

    def _single_row_context_visibility(self, view: LineView) -> float:
        """Visibility the upcoming row would receive in a 1 -> 1 layout."""
        fade = max(1, self.chrome.px(FADE_ZONE))
        wanted = self.anchor_y + view.line_height + self.row_gap
        low = float(view.effect_padding)
        high = float(self.height - view.line_height - view.effect_padding)
        reference_y = max(low, min(wanted, high))
        top = reference_y - view.effect_padding
        bottom = reference_y + view.line_height + view.glyph_padding
        room = min((top - self._content_top) / fade,
                   (self.height - bottom) / fade, 1.0)
        return max(0.0, room)

    def _context_visibility(self, index: int, view: LineView) -> float:
        """Consistent preview strength for incoming one- or two-row lyrics."""
        visibility = self._visibility(view)
        if self._is_incoming_context(index):
            visibility = max(
                visibility, self._single_row_context_visibility(view),
                INCOMING_VISIBILITY_FLOOR)
        return visibility

    def _incoming_preview_colour(self, index: int, view: LineView) -> str:
        """A readable but clearly subordinate colour for the next lyric."""
        if not self.palette.washed:
            return self.palette.far
        return self.palette.faded(
            abs(index - self.line_index), self._context_visibility(index, view))

    def _is_incoming_context(self, index: int) -> bool:
        """Whether a neighbouring row is waiting below or rising into place."""
        glide = self._glides.get(index)
        entering_from_below = glide is None or glide.distance >= 0
        waiting = self._preview_waiting(index)
        return index > self.line_index and (entering_from_below or waiting)

    def _relay_outgoing_visibility(self, index: int, view: LineView) -> float:
        """Fade a wrapped outgoing row before it enters the card's lane.

        A fixed three-slot relay deliberately sends the outgoing row farther
        than the ordinary lyric lane can display. Start from its actual resting
        position at full strength and reach zero exactly when the complete
        visual box touches ``_content_top``. The glide may then finish behind
        the reserved lane, but no lyric pixel can appear beneath the cover or
        either card label.
        """
        glide = self._glides.get(index)
        target = self._targets.get(index)
        if glide is None or target is None:
            return 0.0
        start_y = target + glide.distance
        hidden_y = self._content_top + view.effect_padding
        span = start_y - hidden_y
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (view.y - hidden_y) / span))

    def _restyle(self, indices: list[int] | None = None) -> None:
        for index in (indices if indices is not None else list(self._views)):
            view = self._views.get(index)
            if view is None:
                continue
            active = index == self.line_index
            view.set_active(active)
            if active:
                view.set_visible(True)
                continue
            if index in self._relay_hold and index in self._glides:
                visibility = self._relay_outgoing_visibility(index, view)
                view.set_visible(visibility > 0.0)
                view.show_inactive(self.palette.faded(
                    abs(index - self.line_index), visibility))
                continue
            visibility = self._context_visibility(index, view)
            view.set_visible(visibility > 0.0)
            # The immediate upcoming lyric is reading context, not part of the
            # active sweep. Keep it above the legibility floor while retaining
            # a visibly quieter rung; the frame-boundary presenter applies the
            # same target and owns only its short entrance fade.
            colour = (self._incoming_preview_colour(index, view)
                      if self._is_incoming_context(index)
                      else self.palette.faded(
                          abs(index - self.line_index), visibility))
            if self._preview_waiting(index) and self._backing_space(self.line_index):
                view.set_visible(False)
            view.show_inactive(colour)
        self._order_text_layers()

    def run(self):
        """Draw until asked to stop, and put everything away whichever way it ends.

        The teardown is in a `finally` because it used to sit on the far side of
        `mainloop`, so any ending other than a quit skipped all of it — and one
        of the things skipped is the `NIM_DELETE` for the notification-area icon,
        which Windows then keeps drawing until something makes it ask the owning
        window whether it is still there.
        """
        self.reader.start()
        self.hotkeys.start()
        self.tray.start()
        chrome_mod.hold_timer_resolution(True)
        try:
            if self._browser_source is not None:
                self._browser_source.start()
            self._tick()
            self.root.mainloop()
        finally:
            if self._browser_source is not None:
                self._browser_source.stop()
            self._workers.close()
            if self._dj:
                self._dj.close()
            if self._library:
                self._library.close()
            # Every exit, not only the one that goes through `_close`: the loop
            # can also end because the root was destroyed from under it, or
            # because it raised, and a size still owed to the disk must not
            # leave with it. First in the block because it is the only one that
            # writes anything down.
            self._flush_size()
            # Every exit again, and for the same reason: the companion glow is
            # not owned by the Tk root, so an ending that never reached
            # `_drop_beam` would leave its window behind.
            self._drop_beam()
            chrome_mod.hold_timer_resolution(False)
            self.tray.stop()
            self.hotkeys.stop()
            self.reader.stop()
            self.meter.close()


def setup_logging() -> Path:
    """Send logs to a rotating file and return its path.

    The overlay has no console: started from the Start menu or a packaged
    executable, anything written to stderr goes nowhere. Without a file, the
    handled exceptions would be logged into the void, which is worse than not
    logging them because the code reads as though failures are being recorded.
    """
    log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Lyrica"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "lyrica.log"
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=512_000, backupCount=2, encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    ))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return path


def main():
    setup_logging()
    # Before the window, because a second overlay is a second always-on-top
    # panel over the same lyrics and a second icon in the notification area.
    if not instance.claim():
        tray.request_show()
        logger.info("Lyrica is already running; requested its overlay")
        return
    try:
        # Before anything reads a token: the .env is the fallback for values that
        # must not be committed, and an exported variable still wins over it.
        config.load()
        # The border uses element-wise NumPy operations. Starting a BLAS worker
        # pool reserves hundreds of MiB on many-core machines for no matrix work.
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        panel = Overlay()
        if "--demo-dj" in sys.argv:
            panel._toggle_demo()
        panel.run()
    finally:
        instance.release()


if __name__ == "__main__":
    main()
