"""Provider cascade with a shared on-disk cache.

Providers are asked in order and the **best** answer wins, not the first one.
Stopping at the first source that replies at all would let a plain-text hit
beat a synced hit from the next source, and the overlay can only page plain
text by playback progress — which looks synchronised while being a guess.

Searching stops as soon as an answer is definitive (see `Lyrics.is_definitive`),
so the extra request is only ever spent when the answer in hand is weak.
"""
import hashlib
import logging
import queue
import threading
import time
from copy import copy
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median

from lyrica import config
from lyrica.artist_names import ArtistReading, artist_cache_mode
from lyrica.lyrics import (
    BACKING_CROSS_SOURCE_ALIGNED,
    Lyrics,
    Precision,
)
from lyrica.metadata import LookupCandidate, as_candidate
from lyrica.providers.base import LyricsProvider, OutcomeKind, ProviderOutcome
from lyrica.providers.cache import (
    CACHE_VERSION,
    CONFIRMED_MISS_TTL_S,
    LEGACY_MIGRATION_BATCH,
    RETRY_BACKOFF_INITIAL_S,
    CacheEntry,
    ProviderState,
    read_entry,
    state_from_outcome,
    write_entry,
)
from lyrica.providers.community import CommunityTtmlProvider
from lyrica.providers.identity import SongQuery, version_qualifiers
from lyrica.providers.lrclib import LrclibProvider
from lyrica.providers.musixmatch import MusixmatchProvider
from lyrica.providers.netease import NeteaseProvider
from lyrica.textmatch import fold

logger = logging.getLogger(__name__)
_wall_time = time.time

__all__ = [
    "CACHE_VERSION",
    "CONFIRMED_MISS_TTL_S",
    "RETRY_BACKOFF_INITIAL_S",
    "fetch_for_candidates",
    "fetch_lyrics",
]


def default_cache_dir() -> Path:
    """Where lyric lookups are cached.

    Under the store `LYRICA_CACHE_DIR` points at, which is all the cache needs
    to follow you between machines: every entry is written once, named by a
    hash of the track, and never modified. Two machines can add different files
    but can never disagree about one — so plain folder sync is enough, and a
    database here would be worse, not better, since a shared SQLite file is
    exactly what concurrent writers corrupt.
    """
    # Deliberately still "cache": renaming it would orphan everything already
    # looked up, and a cache that silently starts empty is worse than a name
    # that is merely unspecific.
    return config.cache_root() / "cache"


CACHE_DIR = default_cache_dir()
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Ordered by expected precision first, then by everything else the sources cost.
#
# The community source leads: word-level, and no token, key or captcha anywhere.
# Musixmatch follows because it carries word-level for far more tracks (13/16
# against 6/10) but throttles and is undocumented, so it is only reached when
# the free word source came up short. LRCLIB then covers line level in ~0.7 s
# with near-total coverage, and NetEase last at ~2.6 s.
#
# The Musixmatch token is stored beside the cache so it survives a restart:
# re-requesting one on every launch is both needless traffic and a good way to
# look like abuse.
PROVIDERS: list[LyricsProvider] = [
    CommunityTtmlProvider(),
    MusixmatchProvider(token_path=CACHE_DIR.parent / "musixmatch-token.json"),
    LrclibProvider(),
    NeteaseProvider(),
]
_LOG_PROVIDERS = frozenset(provider.name for provider in PROVIDERS)

# Nothing may hold a track's lyrics hostage. Every provider has its own request
# timeout, but a stalled connection that never returns would otherwise leave the
# search waiting on a name that is never coming.
OVERALL_TIMEOUT_S = 12.0
# A hybrid is an improvement, never a reason to leave a fresh track blank
# behind a slow community lookup.  Most successful CommunityTTML replies land
# within this small window; after it Richsync is shown as-is.
HYBRID_GRACE_S = 1.5
HYBRID_DURATION_TOLERANCE_S = 2.0
HYBRID_MAX_MEDIAN_RESIDUAL_S = 0.18
HYBRID_MAX_LOCAL_RESIDUAL_S = 0.20
HYBRID_MAX_RATE_DELTA = 0.0015
HYBRID_RATE_MIN_SPAN_S = 30.0
HYBRID_MAX_LINE_JOIN = 4
HYBRID_GROUP_TEXT_RATIO = 0.90
HYBRID_SINGLE_TEXT_RATIO = 0.94
# Equal-duration recordings cannot carry the same lyric sentence many seconds
# apart. Reject that candidate before the comparatively expensive fuzzy text
# comparison; the final clock checks below remain much stricter.
HYBRID_MAX_GROUP_DISTANCE_S = 8.0

# What shape the entries on disk are. Raised whenever a result carries
# something an older entry could not, so the older ones are fetched again
# rather than answering with a hole: backing vocals were parsed, cached
# without, and every replay came back with none of them, because nothing else
# would ever have refreshed an entry whose providers had all been asked.
# 3: entries written while the cascade kept whichever word-timed answer
#    arrived first. Those that lost a race hold a source with no backing
#    vocals, and nothing in the entry says whether it lost one or the other
#    source simply had nothing — so they are all asked again.
# 4: entries written before who sings each line was parsed at all. Same story
#    as 2, and the same answer: an entry whose providers have all been asked is
#    never refreshed by anything else, so the version is what refreshes it.
# 5: parenthetical backing phrases were still part of the lead line. Re-reading
#    them is necessary because cached word timings otherwise have no chance to
#    be separated into the backing channel.
# 6: Richsync parenthetical suffixes were not normalized into the backing
#    channel, even though they carried usable serial word timings.
# 7: backing timing confidence lets short Richsync suffixes use a conservative
#    visual window, while exact TTML backing keeps its normal animation.
# 8: inferred Richsync backing tails gained 250 ms, bounded by the raised
#    1.75 s word cap, so older serial end times must be refreshed.
# 9: sequential Richsync suffixes became their own timeline rows instead of
#    being rendered as overlapping backing layers.
# 10: those suffixes correctly remain in the backing lane, while their lead
#     stays current until the sequential response has finished.
# 11: hybrid backing records cross-source provenance, its affine transform and
#     local residual. Version 12 keeps that payload while adding per-provider
#     outcome freshness and atomic replacement.


def _cache_path(artist: str, title: str, duration: float,
                raw_title: str = "", *,
                artist_reading: ArtistReading | None = None) -> Path:
    key = f"{artist.lower()}|{title.lower()}|{int(duration)}"
    if mode := artist_cache_mode(artist_reading):
        key += "|artist-mode:" + mode
    versions = version_qualifiers(raw_title)
    if versions:
        key += "|versions:" + ",".join(sorted(versions))
    # Naming a file, not protecting anything: the digest just turns arbitrary
    # track text into a safe filename.
    digest = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()
    return CACHE_DIR / (digest + ".json")


def _provider_names() -> list[str]:
    return [p.name for p in PROVIDERS]


def _cache_read(path: Path) -> tuple[Lyrics | None, list[str]]:
    """Return the cached result and which providers produced it.

    Entries written before providers were recorded report an empty list, which
    makes them look unexhausted — correct, since back then there was no way to
    know whether a better source had been asked.
    """
    entry = read_entry(path)
    if entry is None:
        return None, []
    settled = [
        name for name, state in entry.states.items()
        if state.kind in (OutcomeKind.HIT, OutcomeKind.NO_MATCH)
    ]
    return entry.lyrics, [*settled, *entry.legacy_pending]


def _cache_write(path: Path, result: Lyrics | None, asked: list[str]) -> None:
    now = _wall_time()
    kind = OutcomeKind.HIT if result is not None else OutcomeKind.NO_MATCH
    states = {name: ProviderState(kind, now) for name in asked}
    write_entry(path, CacheEntry(result, states), identity={})


def _staged(lyr: Lyrics) -> bool:
    """Whether this answer knows anything about who was singing.

    Backing vocals and named voices come from the same place — the one dialect
    that records either — so they are one property here rather than two tests
    that would always agree. What it separates is a source that transcribed the
    words from one that transcribed the performance.
    """
    return any(lyr.backing) or bool(lyr.voices)


def _better(new: Lyrics | None, best: Lyrics | None) -> bool:
    """Whether `new` should replace `best`.

    Precision first, and then whether the answer knows who was singing. That
    second test is not a refinement: measured against a real cache, Levitating
    was held as `musixmatch/richsync` — the same WORD precision as the source
    that has its twelve backing vocals, and none of them.
    """
    if new is None:
        return False
    if best is None:
        return True
    if new.precision != best.precision:
        return new.precision > best.precision
    return _staged(new) and not _staged(best)


def _line_groups(richsync: Lyrics, community: Lyrics) -> list[tuple[tuple, tuple]]:
    """Best ordered text alignment, including differently split lead lines.

    Richsync commonly writes one long sentence where TTML has two to four
    screen-sized lines. A plain LCS loses that whole region, then has no local
    anchors with which to judge its adlibs. This dynamic alignment can join a
    short consecutive run on either side, while its score still considers the
    whole song before choosing among repeated choruses.
    """
    rows, cols = len(richsync.lines), len(community.lines)

    def key(lines: list, start: int, span: int) -> str:
        return " ".join(fold(lines[i][1]) for i in range(start, start + span))

    rich_keys = {(start, span): key(richsync.lines, start, span)
                 for start in range(rows)
                 for span in range(1, min(HYBRID_MAX_LINE_JOIN, rows - start) + 1)}
    community_keys = {(start, span): key(community.lines, start, span)
                      for start in range(cols)
                      for span in range(
                          1, min(HYBRID_MAX_LINE_JOIN, cols - start) + 1)}

    # covered lines, group count, textual similarity, negative clock distance.
    # Coverage first makes a genuine 1:3 sentence more useful than one small
    # exact fragment; similarity and time settle repeated refrains.
    scores: list[list[tuple | None]] = [
        [None for _ in range(cols + 1)] for _ in range(rows + 1)]
    parents: list[list[tuple | None]] = [
        [None for _ in range(cols + 1)] for _ in range(rows + 1)]
    scores[0][0] = (0, 0, 0.0, 0.0)

    def offer(ri: int, ci: int, score: tuple, parent: tuple) -> None:
        if scores[ri][ci] is None or score > scores[ri][ci]:
            scores[ri][ci], parents[ri][ci] = score, parent

    spans = ([(1, size) for size in range(1, HYBRID_MAX_LINE_JOIN + 1)]
             + [(size, 1) for size in range(2, HYBRID_MAX_LINE_JOIN + 1)])
    for ri in range(rows + 1):
        for ci in range(cols + 1):
            score = scores[ri][ci]
            if score is None:
                continue
            if ri < rows:
                offer(ri + 1, ci, score, (ri, ci, None))
            if ci < cols:
                offer(ri, ci + 1, score, (ri, ci, None))
            for rich_span, community_span in spans:
                if ri + rich_span > rows or ci + community_span > cols:
                    continue
                rich_text = rich_keys[(ri, rich_span)]
                community_text = community_keys[(ci, community_span)]
                if not rich_text or not community_text:
                    continue
                distance = abs(richsync.lines[ri][0]
                               - community.lines[ci][0])
                if distance > HYBRID_MAX_GROUP_DISTANCE_S:
                    continue
                exact = rich_text == community_text
                ratio = (1.0 if exact else SequenceMatcher(
                    None, rich_text, community_text, autojunk=False).ratio())
                threshold = (HYBRID_SINGLE_TEXT_RATIO
                             if rich_span == community_span == 1
                             else HYBRID_GROUP_TEXT_RATIO)
                if not exact and (min(len(rich_text), len(community_text)) < 12
                                  or ratio < threshold):
                    continue
                matched = (score[0] + rich_span + community_span,
                           score[1] + 1, score[2] + ratio,
                           score[3] - distance)
                group = (tuple(range(ri, ri + rich_span)),
                         tuple(range(ci, ci + community_span)))
                offer(ri + rich_span, ci + community_span, matched,
                      (ri, ci, group))

    groups: list[tuple[tuple, tuple]] = []
    ri, ci = rows, cols
    while ri or ci:
        parent = parents[ri][ci]
        if parent is None:
            break
        previous_ri, previous_ci, group = parent
        if group is not None:
            groups.append(group)
        ri, ci = previous_ri, previous_ci
    groups.reverse()
    return groups


def _line_pairs(richsync: Lyrics, community: Lyrics) -> list[tuple[int, int]]:
    """Clock anchors at the beginning of each aligned sequential group."""
    return [(rich_indices[0], community_indices[0])
            for rich_indices, community_indices
            in _line_groups(richsync, community)]


def _hybrid_clock(richsync: Lyrics, community: Lyrics,
                  pairs: list[tuple[int, int]]) -> tuple[float, float, dict] | None:
    """Robust affine CommunityTTML -> Richsync clock and anchor residuals."""
    slopes = []
    for at, (ri, ci) in enumerate(pairs):
        rich_start, community_start = richsync.lines[ri][0], community.lines[ci][0]
        for rj, cj in pairs[at + 1:]:
            community_span = community.lines[cj][0] - community_start
            if community_span >= HYBRID_RATE_MIN_SPAN_S:
                slopes.append((richsync.lines[rj][0] - rich_start) / community_span)
    rate = median(slopes) if slopes else 1.0
    if abs(rate - 1.0) > HYBRID_MAX_RATE_DELTA:
        return None
    offset = median(richsync.lines[ri][0] - rate * community.lines[ci][0]
                    for ri, ci in pairs)
    residuals = {
        (ri, ci): abs(richsync.lines[ri][0]
                      - (offset + rate * community.lines[ci][0]))
        for ri, ci in pairs
    }
    if median(residuals.values()) > HYBRID_MAX_MEDIAN_RESIDUAL_S:
        return None
    return offset, rate, residuals


def _local_alignment_error(community: Lyrics, ci: int,
                           pairs: list[tuple[int, int]], residuals: dict) -> float:
    """Worst residual among the three timeline anchors nearest one adlib."""
    target = community.lines[ci][0]
    nearest = sorted(
        pairs, key=lambda pair: abs(community.lines[pair[1]][0] - target))[:3]
    return max(residuals[pair] for pair in nearest)


def _merge_community_backing(richsync: Lyrics | None, community: Lyrics | None,
                             duration: float) -> Lyrics | None:
    """Attach verified TTML backing to Richsync's more complete lead lyric.

    This is intentionally much stricter than provider title matching.  It
    borrows *absolute* timestamps, so an alternate album/live/remix recording
    is worse than no borrowing at all.  Equal duration, several ordered text
    anchors, and a stable clock offset are all required before any x-bg timing
    crosses from CommunityTTML into the Richsync result.
    """
    if (richsync is None or community is None
            or not richsync.source.startswith("musixmatch/richsync")
            or not community.source.startswith("community-ttml")
            or richsync.precision is not Precision.WORD
            or community.precision is not Precision.WORD
            or not any(community.backing)):
        return None
    recorded = float(getattr(community, "recording_duration", 0.0) or 0.0)
    if (duration > 1 and (recorded <= 1
                          or abs(recorded - duration) > HYBRID_DURATION_TOLERANCE_S)):
        return None

    groups = _line_groups(richsync, community)
    pairs = [(rich_indices[0], community_indices[0])
             for rich_indices, community_indices in groups]
    required = min(3, len(richsync.lines), len(community.lines))
    if len(pairs) < required:
        return None
    clock = _hybrid_clock(richsync, community, pairs)
    if clock is None:
        return None
    offset, rate, residuals = clock

    by_community = {
        ci: rich_indices[0]
        for rich_indices, community_indices in groups if len(rich_indices) == 1
        for ci in community_indices
    }
    backed = [ci for ci, text in enumerate(community.backing) if text]
    if not backed:
        return None

    merged = copy(richsync)
    merged.backing = list(richsync.backing)
    merged.backing_words = [list(words) for words in richsync.backing_words]
    merged.backing_timing = list(richsync.backing_timing)
    merged.backing_modes = list(richsync.backing_modes)
    merged.backing_alignment = list(richsync.backing_alignment)
    while len(merged.backing) < len(merged.lines):
        merged.backing.append("")
    while len(merged.backing_words) < len(merged.lines):
        merged.backing_words.append([])
    while len(merged.backing_timing) < len(merged.lines):
        merged.backing_timing.append("")
    while len(merged.backing_modes) < len(merged.lines):
        merged.backing_modes.append("")
    while len(merged.backing_alignment) < len(merged.lines):
        merged.backing_alignment.append({})
    accepted = 0
    for ci in backed:
        if ci not in by_community:
            continue
        local_error = _local_alignment_error(community, ci, pairs, residuals)
        if local_error > HYBRID_MAX_LOCAL_RESIDUAL_S:
            continue
        ri = by_community[ci]
        transformed = [
            (offset + rate * start, offset + rate * end, text)
            for start, end, text in community.backing_words[ci]
        ]
        if not transformed:
            continue
        existing_text, existing_words = richsync.backing_at(ri)
        if existing_text and existing_words:
            text_ratio = SequenceMatcher(
                None, fold(existing_text), fold(community.backing[ci]),
                autojunk=False).ratio()
            if text_ratio < HYBRID_GROUP_TEXT_RATIO:
                continue
            start_error = abs(existing_words[0][0] - transformed[0][0])
            local_error = max(local_error, start_error)
            if local_error > HYBRID_MAX_LOCAL_RESIDUAL_S:
                continue
            # Richsync owns the lead clock and has a source-native adlib start.
            # TTML supplies its measured internal rhythm and end, shifted by at
            # most the verified 200 ms so the response never jumps entry.
            shift = existing_words[0][0] - transformed[0][0]
            transformed = [(start + shift, end + shift, text)
                           for start, end, text in transformed]
        merged.backing[ri] = community.backing[ci]
        merged.backing_words[ri] = transformed
        merged.backing_timing[ri] = BACKING_CROSS_SOURCE_ALIGNED
        lead_words = merged.words_at(ri)
        lead_end = max((end for _start, end, _text in lead_words), default=0.0)
        merged.backing_modes[ri] = (
            "sequential" if lead_end
            and transformed[0][0] >= lead_end - local_error
            else "overlapping")
        merged.backing_alignment[ri] = {
            "source": community.source,
            "offset": round(offset, 6),
            "rate": round(rate, 9),
            "local_residual": round(local_error, 6),
            "anchors": min(3, len(pairs)),
        }
        accepted += 1
    if not accepted:
        return None
    merged.source = "musixmatch/richsync+community-ttml-adlibs"
    return merged


def _waiting_for_hybrid(best: Lyrics | None,
                        pending: dict[str, LyricsProvider]) -> bool:
    """Whether one half of a possible Richsync/TTML hybrid is still in flight."""
    if best is None:
        return False
    if best.source.startswith("musixmatch/richsync"):
        return "community-ttml" in pending
    if best.source.startswith("community-ttml"):
        return "musixmatch" in pending
    return False


def _nothing_left_to_beat(best: Lyrics | None, remaining: list[LyricsProvider]) -> bool:
    """True when no unasked source could improve on what is already held.

    This is what stops a line-level answer either ending the search while a
    word-level source goes unasked, or forcing every source to be queried on
    every track to find that out.
    """
    if best is None:
        return False
    if best.instrumental and best.exact:
        return True
    ceiling = max((p.max_precision for p in remaining), default=Precision.NONE)
    return best.precision >= ceiling


def _may_add_backing(best: Lyrics | None,
                     pending: list[LyricsProvider]) -> bool:
    """Whether something in flight knows what was sung behind the line.

    Precision is not the whole question, which the first version assumed. Two
    sources can agree on it and disagree on whether anything was sung behind the
    line: measured against a real cache, Levitating was held as
    `musixmatch/richsync` — word-timed, and without the twelve backing vocals
    the other source has for it. The first answer to arrive had won a race it
    should not have been allowed to end.

    Asked only of the sources, never of the readings of a name: this is a
    property of where the words came from, not of what they were asked for.
    """
    if best is None or _staged(best):
        return False
    return any(getattr(p, "carries_backing", False) for p in pending)


def _candidate_is_complete(best: Lyrics | None) -> bool:
    """Whether another reading of the metadata cannot improve the staging.

    Every provider is asked for one reading, but browsers often supply several
    defensible artist/title pairs. Word precision used to stop that outer loop
    even when the result carried no agents or backing vocals; a later reading
    could have reached the TTML performance and was never tried.
    """
    if not _nothing_left_to_beat(best, PROVIDERS):
        return False
    staged_source_exists = any(
        getattr(provider, "carries_backing", False) for provider in PROVIDERS)
    return not staged_source_exists or _staged(best)


def _duration_band(seconds: float) -> str:
    if seconds <= 0:
        return "unknown"
    if seconds < 60:
        return "lt60"
    return "60-600" if seconds <= 600 else "gt600"


def _ask_one(provider: LyricsProvider, artist: str, title: str,
             duration: float, album: str, raw_title: str = "",
             artist_reading: ArtistReading | None = None):
    started = time.monotonic()
    level = logging.INFO
    try:
        if hasattr(provider, "lookup"):
            outcome = provider.lookup(SongQuery(
                artist, title, duration, album, raw_title or title, artist_reading))
        else:
            result = provider.fetch(artist, title, duration, album)
            outcome = (ProviderOutcome.hit(result)
                       if result is not None else ProviderOutcome.no_match())
    except Exception:  # noqa: BLE001 - isolate provider failures without leaking traceback data
        # Exception messages can include the request URL, credentials and query.
        level = logging.WARNING
        outcome = ProviderOutcome.retryable(reason="exception")
    # One event per completed attempt, including replies after the cascade exits.
    elapsed_ms = (time.monotonic() - started) * 1000
    logger.log(level, "provider lookup provider=%s elapsed_ms=%.0f result=%s duration_band=%s",
               provider.name if provider.name in _LOG_PROVIDERS else "other",
               elapsed_ms, outcome.kind.value, _duration_band(duration))
    return provider, outcome


def _ask_providers(artist: str, title: str, duration: float,
                   album: str, *, provider_list: list[LyricsProvider] | None = None,
                   incumbent: Lyrics | None = None,
                   raw_title: str = "",
                   artist_reading: ArtistReading | None = None,
                   deadline: float | None = None,
                   ) -> tuple[Lyrics | None, dict[str, ProviderOutcome]]:
    """Ask every provider at once, keeping the best. Returns it and who answered.

    Asked together rather than in turn. The order still decides *what wins* —
    a word-level answer beats a line-level one wherever it came from — but it
    no longer decides how long the track waits, and that was costing whole
    seconds. Measured over seven tracks: a source that misses is a full round
    trip before the next one starts, so a track whose words live in the second
    provider waited 1508 ms for the first to miss and then 3208 ms more, where
    asking both together answers in 3208 ms.

    The early exit survives, and is what keeps this from being merely faster:
    the moment an answer arrives that nothing outstanding could beat, the rest
    are abandoned and the track has its lyrics.

    The cost is that every provider is now asked on every uncached track rather
    than only until one satisfies the ceiling. Acceptable because the result is
    cached — this is once per track ever, not once per play.
    """
    selected = PROVIDERS if provider_list is None else provider_list
    best: Lyrics | None = incumbent
    outcomes: dict[str, ProviderOutcome] = {}
    pending = {p.name: p for p in selected}
    answers_by_provider: dict[str, Lyrics | None] = {}
    if incumbent is not None:
        if incumbent.source.startswith("musixmatch/richsync"):
            answers_by_provider["musixmatch"] = incumbent
        elif incumbent.source.startswith("community-ttml"):
            answers_by_provider["community-ttml"] = incumbent
    answers: queue.Queue = queue.Queue()

    for provider in selected:
        # Daemon threads and a queue rather than a pool. A pool's shutdown
        # waits for every worker, which would undo the early exit entirely —
        # the answer would be in hand and the call would still sit there until
        # the slowest source finished. These are abandoned instead, and being
        # daemons they cannot hold up the process on the way out.
        threading.Thread(
            target=lambda p=provider, a=artist, ti=title, d=duration, al=album:
                answers.put(_ask_one(p, a, ti, d, al, raw_title, artist_reading)),
            name=f"lyrics-{provider.name}", daemon=True).start()

    if deadline is None:
        deadline = time.monotonic() + OVERALL_TIMEOUT_S
    hybrid_deadline: float | None = None
    while pending:
        try:
            wait_until = min(deadline, hybrid_deadline or deadline)
            provider, outcome = answers.get(
                timeout=max(0.0, wait_until - time.monotonic()))
        except queue.Empty:
            expired = time.monotonic() >= deadline
            logger.info("provider wait result=%s pending=%d duration_band=%s",
                        "deadline" if expired else "hybrid_grace", len(pending),
                        _duration_band(duration))
            if expired:
                # A provider can outlive the cascade's overall deadline. Its
                # late answer is discarded, but its timeout must still feed
                # cache backoff. A shorter hybrid grace is not a failure.
                for name in pending:
                    outcomes[name] = ProviderOutcome.retryable(reason="overall_timeout")
            break
        outcomes[provider.name] = outcome
        pending.pop(provider.name, None)
        result = outcome.lyrics
        answers_by_provider[provider.name] = result
        richsync = answers_by_provider.get("musixmatch")
        community = answers_by_provider.get("community-ttml")
        hybrid = _merge_community_backing(richsync, community, duration)
        if richsync is not None and community is not None:
            # The product decision here is deliberate: Richsync owns the lead
            # lyric.  CommunityTTML may improve it only by passing the strict
            # backing-timing proof above; a near-match must not win a race and
            # replace the fallback with an alternate recording.
            best = hybrid or richsync
        elif hybrid is not None:
            best = hybrid
        elif _better(result, best):
            best = result
        waiting = list(pending.values())
        if (_nothing_left_to_beat(best, waiting) and not _may_add_backing(
                best, waiting) and not _waiting_for_hybrid(best, pending)):
            # Nothing still in flight could improve on this, so the track has
            # its lyrics now. The rest finish into a queue nobody reads.
            break
        if _waiting_for_hybrid(best, pending) and hybrid_deadline is None:
            hybrid_deadline = time.monotonic() + HYBRID_GRACE_S

    return best, outcomes


def _stamp(result: Lyrics | None, artist: str, title: str, *, cached=True) -> Lyrics | None:
    """Record which reading of the metadata produced this answer.

    Set on the way out rather than trusted from the cache, so entries written
    before the field existed carry it too.
    """
    if result is not None:
        result.queried = (artist, title)
        # Ephemeral display metric, excluded from the cache and library payload.
        result._lookup_path = "local_cache" if cached else "search"
    return result


def fetch_lyrics(artist: str, title: str, duration: float = 0.0,
                 album: str = "", *, raw_title: str = "",
                 artist_reading: ArtistReading | None = None, cache=None,
                 deadline: float | None = None) -> Lyrics | None:
    """Best answer any provider has for one artist/title pair, or None.

    The answer is cached, misses included: a track with no lyrics anywhere is
    the common case on SoundCloud, and without caching that the whole cascade
    would run again on every replay.
    """
    if not title:
        return None

    versions = sorted(version_qualifiers(raw_title))
    context = {"artist_reading": artist_reading} if artist_cache_mode(artist_reading) else {}
    cpath = _cache_path(artist, title, duration, raw_title, **context)
    identity = {
        "artist": artist.lower(),
        "title": title.lower(),
        "duration": int(duration),
        "versions": versions,
    }
    if mode := artist_cache_mode(artist_reading):
        identity["artist_mode"] = mode
    entry: CacheEntry | None = None
    if cache is not None or cpath.exists():
        try:
            entry = (read_entry(cpath, identity) if cache is None
                     else cache.read_entry(cpath, identity))
        except (OSError, ValueError, KeyError, TypeError):
            # Keep the unreadable file until a complete replacement is ready;
            # deleting first turns a transient refresh failure into data loss.
            entry = None

    cached = entry.lyrics if entry is not None else None
    states = dict(entry.states) if entry is not None else {}
    providers_by_name = {provider.name: provider for provider in PROVIDERS}
    if entry is not None and entry.legacy_miss:
        pending_names = list(dict.fromkeys([
            *entry.legacy_pending,
            *(name for name in providers_by_name if name not in states),
        ]))
        due = [providers_by_name[name] for name in pending_names
               if name in providers_by_name][:LEGACY_MIGRATION_BATCH]
    else:
        now = _wall_time()
        due = [provider for provider in PROVIDERS
               if provider.name not in states or states[provider.name].due(now)]
        pending_names = list(entry.legacy_pending) if entry is not None else []

    if cached is not None and (_nothing_left_to_beat(cached, due)
                               and not _may_add_backing(cached, due)):
        return _stamp(cached, artist, title)
    # A later reading can have a usable incumbent after an earlier reading
    # spent the track budget. An unstarted lookup establishes no cache state.
    if not due or (deadline is not None and time.monotonic() >= deadline):
        return _stamp(cached, artist, title)

    best, outcomes = _ask_providers(
        artist, title, duration, album,
        provider_list=due,
        incumbent=cached,
        raw_title=raw_title or title,
        deadline=deadline,
        **context,
    )
    # Compatibility for tests and third-party monkeypatches written against
    # the former ``asked: list[str]`` return value.
    if isinstance(outcomes, list):
        legacy_kind = OutcomeKind.HIT if best is not None else OutcomeKind.NO_MATCH
        outcomes = {name: ProviderOutcome(legacy_kind, lyrics=(best if legacy_kind
                    is OutcomeKind.HIT else None)) for name in outcomes}

    now = _wall_time()
    for name, outcome in outcomes.items():
        states[name] = state_from_outcome(outcome, states.get(name), now)
    if entry is not None and entry.legacy_miss:
        answered = set(outcomes)
        pending_names = [name for name in pending_names if name not in answered]
    best = best if _better(best, cached) else cached
    _stamp(best, artist, title, cached=best is cached)
    try:
        writer = write_entry if cache is None else cache.write_entry
        writer(cpath, CacheEntry(
            best,
            states,
            tuple(pending_names),
            bool(pending_names) and entry is not None and entry.legacy_miss,
        ), identity)
    except OSError:
        logger.warning("could not cache provider result")
    return best


def fetch_for_candidates(candidates: list[LookupCandidate | tuple], duration: float = 0.0,
                         album: str = "", *, cache=None) -> Lyrics | None:
    """Best answer across every reading of the metadata.

    Browsers disagree about what their fields mean, so a payload can have
    several defensible readings. They share one deadline for provider waits.
    Later readings can still use the cache until an answer is definitive.
    """
    best: Lyrics | None = None
    deadline = time.monotonic() + OVERALL_TIMEOUT_S
    for value in candidates:
        candidate = as_candidate(value)
        if candidate.artist.rule == 'decorated' and best is not None:
            continue
        artist, title = candidate.artist.name, candidate.title
        context = {}
        if isinstance(value, LookupCandidate) or len(value) > 2:
            context["raw_title"] = candidate.raw_title
        if artist_cache_mode(candidate.artist):
            context["artist_reading"] = candidate.artist
        if cache is not None:
            context["cache"] = cache
        result = fetch_lyrics(artist, title, duration, album, deadline=deadline, **context)
        if _better(result, best):
            best = result
        # Every candidate asks the whole cascade, so the bar to clear here is
        # the best any source could give, not what is left to ask.
        if _candidate_is_complete(best):
            return best
    return best


__all__ = ["PROVIDERS", "Precision", "fetch_for_candidates", "fetch_lyrics"]
