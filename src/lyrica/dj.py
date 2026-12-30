"""YouTube DJ sets. Keep the player's clock and identity separate from each song."""
import json
import logging
import os
import re
from bisect import bisect_right
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event

from lyrica import artwork, config, dj_cache, dj_catalog, youtube
from lyrica.artist_names import release_artist_relation
from lyrica.browser_source import Recognition
from lyrica.dj_history import history
from lyrica.dj_words import align
from lyrica.lyrics import Lyrics
from lyrica.providers import fetch_for_candidates
from lyrica.providers.identity import validate_identity, version_qualifiers
from lyrica.sessions.base import Snapshot
from lyrica.textmatch import fold
from lyrica.workers import TrackWorkers, WorkerResult

logger = logging.getLogger(__name__)
_VIDEO = re.compile(r"[a-zA-Z0-9_-]{11}")
_TIME = r"(?:(?:\d{1,3}):)?\d{1,3}:[0-5]\d"
_NON_MUSIC = re.compile(
    r"\b(?:podcast|tutorial|interview|entrevista|walkthrough|gameplay|documentary|"
    r"masterclass|audiobook|webinar|product review|reaction|how to)\b", re.IGNORECASE)
_MIX = re.compile(r"\b(?:dj[\s-]*(?:set|mix)|mega\s*(?:mix|mashup)|mashup|"
                  r"b2b|back to back|live (?:at|from)|radio show|guest mix|set completo|"
                  r"boiler room|festival|(?:full|live)[\s-]*set|sesi[oó]n|session|nonstop|"
                  r"enganchados|set en vivo|set de dj)\b|#set\b|\[\s*set\s*\]|\(\s*set\s*\)",
                  re.IGNORECASE)
_SET_CHANNELS = {"boiler room", "hor berlin", "intercell", "awakenings", "hungry4",
                 "cercle", "mixmag", "tomorrowland", "kiosk radio", "f2f digital tv", "amebe"}
_SET_EVENT = re.compile(r"\b(?:intercell|h[oö]r berlin|awakenings|tomorrowland|kiosk radio|"
                        r"f2f|face 2 face|fun club by exil|rooftop live)\b",
                        re.IGNORECASE)
_SKIP = {"id", "unknown", "?", "???", "intro", "outro", "sponsor", "interview", "ad"}
_VERSION = re.compile(r"\b(?:remix|mix|edit|version|live|acoustic|extended|dub|"
                      r"acapella|instrumental|bootleg|rework|mashup|radio)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    artist: str
    title: str
    # Absolute video second and the corresponding second of the reference recording.
    anchors: tuple[tuple[float, float], ...] = ()

    def key(self, video_id: str) -> str:
        return f"dj/{video_id}/{self.start:.3f}/{self.artist}/{self.title}"

    def _clock(self, at: float) -> tuple[float, float]:
        pts = self.anchors
        if not pts:
            return -self.start, 1.0
        i = max(0, bisect_right(pts, at, key=lambda p: p[0]) - 1)
        x, y = pts[i]
        # An implausible slope marks an edit. Don't stretch time across a loop.
        for j in (i + 1, i - 1):
            if 0 <= j < len(pts):
                u, v = pts[j]
                rate = (v - y) / (u - x)
                if .88 <= rate <= 1.12:
                    return y - rate * x, rate
        return y - x, 1.0

    def position(self, video: float) -> float:
        offset, rate = self._clock(video)
        return offset + video * rate

    def seek(self, song: float, now: float) -> float | None:
        candidates = []
        for at in (self.start, *(x for x, _ in self.anchors)):
            offset, rate = self._clock(at)
            video = (song - offset) / rate
            if self.start <= video < self.end and abs(self.position(video) - song) < .01:
                candidates.append(video)
        return min(candidates, key=lambda t: abs(t - now), default=None)


def _credit(label: str) -> tuple[str, str]:
    label = label.strip(" -–—|")
    # MixesDB puts the record label last. Retain the edition of the recording.
    tail = re.search(r"\s+\[([^\[\]]{1,100})\]$", label)
    if tail and not _VERSION.search(tail[1]):
        label = label[:tail.start()]
    fields = re.split(r"\s+[-–—|/]\s+", label, maxsplit=1)
    if (len(fields) != 2 or "://" in label or "www." in label.casefold()
            or any(not s.strip() or s.casefold() in _SKIP or len(s) > 200 for s in fields)):
        return "", ""
    return fields[0], fields[1]


def _seconds(stamp: str) -> int:
    parts = [int(s) for s in stamp.split(":")]
    if len(parts) == 3 and parts[1] >= 60:
        return -1
    return sum(n * 60**i for i, n in enumerate(reversed(parts)))


def _title_first(credits, set_title):
    # Reverse the entire list only when multiple tracks credit the billed
    # performer on the right. A repeated track alone is not evidence.
    name = " " + fold(set_title) + " "

    def billed(field):
        parts = re.split(r"\s*(?:&|,|\bfeat\.?)\s*", field, flags=re.IGNORECASE)
        return any(len(part) >= 3 and f" {part} " in name for part in map(fold, parts))

    return (sum(billed(right) for _, right in credits) >= 2
            and not any(billed(left) for left, _ in credits))


def parse(text: str, duration: float, *, set_title: str = "") -> list[Segment]:
    """Read timed chapters or a single-file CUE. Unknown rows end the preceding song."""
    rows = {}
    ends = {}
    cue = bool(re.search(r"(?im)^\s*TRACK\s+\d+\s+AUDIO", text))
    if cue and len(re.findall(r"(?im)^\s*FILE\s", text)) > 1:
        return []
    artist = title = ""
    for raw in text.splitlines()[:2000]:
        line = raw.strip()
        if not line or len(line) > 600:
            continue
        if cue:
            tag, _, value = line.partition(" ")
            if tag.upper() == "TRACK":
                artist = title = ""
            elif tag.upper() == "PERFORMER":
                artist = value.strip().strip('"')
            elif tag.upper() == "TITLE":
                title = value.strip().strip('"')
            match = re.fullmatch(r"INDEX\s+01\s+(\d{1,4}):([0-5]\d):(\d\d)", line, re.IGNORECASE)
            if not match or int(match[3]) >= 75:
                continue
            at = int(match[1]) * 60 + int(match[2]) + int(match[3]) / 75
            label = f"{artist} - {title}"
        else:
            # Pasted table rows can include a track number and a trailing label.
            fields = line.split("\t")
            if len(fields) >= 4 and fields[0].isdigit():
                fields = fields[1:]
            if len(fields) >= 3 and re.fullmatch(_TIME, fields[0]):
                line = f"{fields[0]} {fields[1].strip()} - {fields[2].strip()}"
            line = re.sub(r"^(?:\d+[.)]|[-*\u2022\u25b6])\s*", "", line)
            if match := re.fullmatch(rf"\[?({_TIME})\]?\s+(.+)", line):
                stamp, label = match.groups()
            elif match := re.fullmatch(rf"(.+?)\s+\[({_TIME})\]", line):
                label, stamp = match.groups()
            else:
                continue
            at = _seconds(stamp)
            # Chrome may strip the first separator in "start - end title - artist".
            if span := re.fullmatch(rf"[-\u2013\u2014]?\s*({_TIME})\s+(.+)", label):
                end = _seconds(span[1])
                if not at < end <= duration + 2:
                    continue
                ends[at] = end
                label = span[2]
        if 0 <= at < duration:
            credit = _credit(label)
            rows[at] = credit if rows.get(at, credit) == credit else ("", "")
    reverse = bool(set_title and not cue and _title_first(set(rows.values()), set_title))
    times = sorted(rows)
    songs = []
    for start, boundary in zip(times, [*times[1:], duration], strict=False):
        artist, title = rows[start]
        if reverse:
            artist, title = title, artist
        credit = Snapshot(artist=artist, title=title).norm_artist_title()
        end = min(ends.get(start, boundary), boundary)
        songs.append(Segment(start, end, *credit))
        if end < boundary:
            songs.append(Segment(end, boundary, "", ""))
    return songs


def directory() -> Path:
    return config.cache_root() / "dj"


def _read(path: Path) -> str:
    if path.is_file() and path.stat().st_size <= 2_000_000:
        return path.read_text(encoding="utf-8-sig")
    return ""


def _anchors(rows, song):
    points = {}
    for x, y in rows:
        if (type(x) in (int, float) and type(y) in (int, float)
                and song.start <= x < song.end and 0 <= y < 86400):
            points[x] = y
    return tuple(sorted(points.items()))


def _merge(video_id, duration, songs, data):
    # Match by recording AND overlap. The start of a detected passage is seldom
    # the exact chapter boundary. Never borrow a repeated song's other anchors.
    catalog = {}
    by_key = data.get("anchors", {})
    for detected in parse(data.get("tracklist", ""), duration):
        if detected.title:
            name = (fold(detected.artist), fold(detected.title))
            pts = _anchors(by_key.get(detected.key(video_id), []), detected)
            catalog.setdefault(name, []).extend(pts)
    result = []
    for song in songs:
        name = fold(song.artist), fold(song.title)
        pts = by_key.get(song.key(video_id), catalog.get(name, []))
        result.append(replace(song, anchors=_anchors(pts, song)))
    return result


def likely_set(title: str, duration: float, channel: str = "", *, tagged: bool = False) -> bool:
    if duration < 300 or _NON_MUSIC.search(title):
        return False
    if tagged or _MIX.search(title):
        return True
    # Don't mistake an individual recording's edition for a full mix.
    if re.search(r"(?i)\bmix\b", title) and not re.search(
            r"(?i)\b(?:original|extended|club|radio|dub|vocal|instrumental) mix\b", title):
        return True
    # Event channels also publish short clips of individual performances.
    return duration >= 1200 and (
        fold(channel) in _SET_CHANNELS or bool(_SET_EVENT.search(title))
        or bool(re.search(r"(?i)\b(?:techno|house|trance|hardstyle|reggaeton|vinyl) set\b|"
                          r"(?:\bat\b|[@|]).*\b20\d\d\b", title)))


def _native_listing(video_id, title, duration, chapters, as_set):
    """Return None only when a public lookup could still supply a listing."""
    if duration < 300 or _NON_MUSIC.search(title):
        return []
    known = dj_catalog.bundled(video_id, duration)
    likely = as_set or likely_set(title, duration)
    songs = parse(chapters, duration, set_title=title)
    credits = {(fold(s.artist), fold(s.title)) for s in songs if s.title}
    # Unlabelled uploads need a credible sequence of music-length chapters.
    dense = (duration >= 900 and len({a for a, _ in credits}) >= 3
             and len({t for _, t in credits}) >= 3
             and sum(30 <= s.end - s.start <= 900 for s in songs if s.title) >= 3)
    if len(credits) >= 3 and (likely or dense):
        return songs
    if known:
        return parse(known, duration)
    return None if likely else []


def _remote_listing(video_id, title, duration, library, cancelled, preview, defer):
    public = duration >= 1200 and os.getenv("LYRICA_DJ_PUBLIC_LISTS") != "0"
    profile = "public"
    if youtube.api_key():
        profile = "api" if os.getenv("LYRICA_DJ_COMMENTS") == "0" else "comments"
    # Disabled public lookups must also avoid sending the video to the Pi.
    shared = library if public else None
    cacheable = public or profile != "public"
    if not public:
        profile += "-youtube"
    elif os.getenv("LYRICA_DJ_ARCHIVES") != "0":
        # An old negative cache entry cannot speak for the new providers.
        profile += "-archives"
    key = dict(video=video_id, seconds=round(duration), profile=profile)
    if cacheable:
        cached = dj_cache.read(key, shared)
        if cached is not None:
            return [Segment(start, min(end, duration), artist, name)
                    for start, end, artist, name in cached if start < duration]
    if cancelled.is_set():
        return []
    songs, complete = _lookup_listing(video_id, title, duration, public, cancelled, preview)
    if cacheable and (songs or complete) and not cancelled.is_set():
        dj_cache.save(key, songs, shared, complete=complete, defer=defer)
    return songs


def _comment_tracks(text, duration, title):
    # Each comment stands on its own. Ignore contacts, prose and external links.
    lines = [line for line in text.splitlines() if "@" not in line and "://" not in line]
    songs = parse("\n".join(lines), duration, set_title=title)
    credits = {(fold(s.artist), fold(s.title)) for s in songs
               if s.artist and s.title and s.end - s.start >= 30}
    if len(credits) < 3:
        return []
    return songs


def _lookup_listing(video_id, title, duration, public, cancelled, preview):
    metadata = (dj_cache.metadata(video_id, duration, "api", lambda: youtube.metadata_for(video_id))
                if youtube.api_key() else youtube.metadata_for(video_id))
    complete = metadata is not None
    description, public_title = metadata or ("", "")
    if not description and not public_title and public and not cancelled.is_set():
        description, public_title = dj_cache.metadata(
            video_id, duration, "page", lambda: dj_catalog.video_info(video_id, duration))
    songs = parse(description, duration, set_title=title)
    if len({(s.artist, s.title) for s in songs if s.title}) >= 3:
        return songs, True
    if metadata is not None and not cancelled.is_set():
        for page in youtube.comment_pages(video_id):
            if page is None or cancelled.is_set():
                complete = False
                break
            best = max((_comment_tracks(text, duration, title) for text in page),
                       key=lambda rows: sum(bool(song.title) for song in rows), default=[])
            if best:
                return best, True
    if public and not cancelled.is_set():
        options = {"preview": preview} if preview else {}
        primary, extra, archive = dj_catalog.public(video_id, duration, public_title, **options)
        complete = complete and None not in (primary, extra, archive) and bool(public_title)
        songs = _public_tracks(primary or "", duration)
        for text, community in ((extra, False), (archive, True)):
            if not text:
                continue
            supplement = _public_tracks(text, duration)
            if community:
                supplement = _orient_credits(video_id, supplement, public_title)
            if len({(fold(s.artist), fold(s.title)) for s in supplement if s.title}) >= 3:
                songs = _complete_list(songs, supplement)
        return songs if any(s.title for s in songs) else [], complete
    return [], complete


def _public_tracks(text, duration):
    """A release annotation and its adjacent catalog credit may mark one play."""
    songs = []
    annotated = False
    for song in parse(text, duration):
        title = re.sub(r"\s+\(unreleased\)$", "", song.title, flags=re.IGNORECASE)
        flagged = title != song.title
        if flagged:
            title = title.rstrip(" -\u2013\u2014")
        # Some contributors put the track in the artist field and the
        # remixer in parentheses. Keep the edition in the lookup title.
        remix = re.fullmatch(r"\((.+?) (remix|rework|bootleg|edit)\)", title, re.IGNORECASE)
        if remix and song.artist:
            song = replace(song, artist=remix[1], title=f"{song.artist} {title}")
        elif title.casefold() in {"unreleased", "(unreleased)", "unknown track"}:
            song = replace(song, artist="", title="")
        elif flagged:
            song = replace(song, title=title)
        if (songs and song.title and annotated != flagged and songs[-1].end == song.start
                and fold(songs[-1].artist) == fold(song.artist)
                and fold(songs[-1].title) == fold(song.title)):
            songs[-1] = replace(songs[-1], end=song.end)
            annotated = False
        else:
            songs.append(song)
            annotated = flagged
    return songs


def _orient_credits(video, songs, title):
    """Community lists can mix title-first and artist-first lines."""
    # Artist credits cross-checked on PlayedNext. The SoundCloud recordings
    # have different clocks, so never import their offsets into YouTube.
    artists = {
        "-Lpk02lBkSw": {"kachu2k", "absrismusic", "eargasm god", "zwilling", "dvaid"},
        "Q3gN-k5z1dg": {"stoltenhoff", "boltcore", "ueberrest", "noimage"},
        "GWfHs278AlA": {"reformist"},  # Bandcamp confirms the artist on Shake Ya Hips.
    }.get(video, set())
    credits = {(s.artist, s.title) for s in songs if s.title}
    reverse = (_title_first(credits, title)
               or len({fold(right) for _, right in credits} & artists) >= 3)
    result = []
    for song in songs:
        left, right = song.artist, song.title
        likely_title = _VERSION.search(right) or fold(left) in artists
        if fold(right) in artists or (reverse and not likely_title):
            song = replace(song, artist=right, title=left)
        result.append(song)
    return result


def _complete_list(base, supplement):
    """Earlier providers own their intervals. Fill gaps without shifting a clock."""
    if not any(s.title for s in base):
        return supplement
    if not supplement:
        return base
    if base[0].start > 0:
        base = [Segment(0, base[0].start, "", ""), *base]
    result = []
    for span in base:
        if span.title:
            result.append(span)
            continue
        cursor = span.start
        for song in supplement:
            if not song.title or not cursor <= song.start < span.end:
                continue
            if cursor < song.start:
                result.append(Segment(cursor, song.start, "", ""))
            cursor = min(span.end, song.end)
            result.append(replace(song, end=cursor))
        if cursor < span.end:
            result.append(Segment(cursor, span.end, "", ""))
    return result


def load(video_id: str, title: str, duration: float, chapters: str = "", *,
         as_set: bool = False, library=None, local_only=False,
         cancelled: Event | None = None, preview=None, defer=None) -> list[Segment] | None:
    """Local imports win. In local-only mode, None requests a remote lookup."""
    if not _VIDEO.fullmatch(video_id) or not 0 < duration < 86400:
        return []
    base = directory() / video_id
    try:
        local = _read(base.with_suffix(".txt")) or _read(base.with_suffix(".cue"))
        raw = _read(base.with_suffix(".sync.json"))
        data = json.loads(raw) if raw else {}
        if local or data.get("tracklist"):
            songs = parse(local or data["tracklist"], duration, set_title=title if local else "")
        else:
            songs = _native_listing(video_id, title, duration, chapters, as_set)
            if songs is None:
                if local_only:
                    return None
                cancelled = cancelled or Event()

                def publish(text, *, archive_title=None):
                    if not text or cancelled.is_set() or preview.done():
                        return
                    rows = _public_tracks(text, duration)
                    if archive_title is not None:
                        rows = _orient_credits(video_id, rows, archive_title)
                    if len({(fold(s.artist), fold(s.title)) for s in rows if s.title}) >= 3:
                        preview.set_result(_merge(video_id, duration, rows, data) if data else rows)

                songs = _remote_listing(video_id, title, duration, library, cancelled,
                                        publish if preview is not None else None, defer)
        if data:
            songs = _merge(video_id, duration, songs, data)
        if songs and songs[0].start > 0:
            songs.insert(0, Segment(0, songs[0].start, "", ""))
        return songs if any(s.title for s in songs) else []
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        logger.warning("Could not read DJ tracklist for %s", video_id)
        return []


@dataclass
class Slot:
    key: str
    song: Segment
    lyrics: Lyrics | None = None
    ready: bool = False
    status: str = ""
    confirmed: bool = False
    reviewed: bool = False


def remembered_key(video: str, song: Segment) -> str:
    """Re-identifying audio may move its estimated start by a few seconds."""
    key = song.key(video)
    stored = config.settings().get("offsets")
    if not isinstance(stored, dict) or key in stored:
        return key
    prefix = f"dj/{video}/"
    matches = []
    for candidate in stored:
        if candidate.startswith(prefix):
            start, _, credit = candidate[len(prefix):].partition("/")
            if credit.casefold() != f"{song.artist}/{song.title}".casefold():
                continue
            try:
                if abs(float(start) - song.start) <= 8:
                    matches.append(candidate)
            except ValueError:
                continue
    return matches[0] if len(matches) == 1 else key


def _recording_lyrics(song, reference=None):
    readings = Snapshot(artist=song.artist, title=song.title).search_candidates()
    seconds, album = reference or (0, "")
    lyrics = fetch_for_candidates(readings, seconds, album)
    if not lyrics or (lyrics.instrumental and not lyrics.exact):
        return None
    if lyrics.resolved:
        artist, title = lyrics.resolved
        identity = validate_identity(requested_artist=song.artist, requested_title=song.title,
                                     returned_artist=artist, returned_title=title)
        if (not identity.accepted or release_artist_relation(song.artist, artist) == "mismatch"
                or version_qualifiers(song.title) != version_qualifiers(title)):
            return None
        # Two named remixes can share the same base title and the "remix" tag.
        if (re.search(r"\b(?:remix|rework|bootleg|mix|edit)\b", song.title, re.IGNORECASE)
                and fold(song.title) != fold(title)):
            return None
    if seconds and lyrics.lines and lyrics.lines[-1][0] > seconds + 5:
        return None
    return lyrics


def _resolve(video_id, song):
    reference = artwork.dj_reference(song.artist, song.title)
    lyrics = _recording_lyrics(song, reference)
    if lyrics and lyrics.words:
        try:
            raw = _read(directory() / f"{video_id}.words.json")
            if raw:
                heard = [(x, w) for x, w in json.loads(raw)
                         if song.start <= x < song.end and isinstance(w, str)]
                points = align(lyrics, sorted(heard))
                if points:
                    # Don't let a contradictory transcription replace an audio lock.
                    if not song.anchors or all(abs(song.position(x) - y) < 1.5 for x, y in points):
                        song = replace(song, anchors=points)
        except (OSError, ValueError, TypeError, RecursionError):
            logger.warning("Invalid timed transcript for DJ video %s", video_id)
    return song, lyrics


def _recording(hit, end):
    points = ((hit.at, hit.offset),)
    if hit.first:
        points = (hit.first, *points)
    x, y = points[0]
    return Segment(max(0, x - y), end, hit.artist, hit.title, points)


def _same_recording(song, hit):
    return ((song.artist, song.title) == (hit.artist, hit.title)
            and song.start <= hit.at
            and (hit.at < song.end or (hit.first is not None and hit.first[0] < song.end))
            and abs(song.position(hit.at) - hit.offset) < 4)


@dataclass
class _Cover:
    lane: str
    data: bytes | None = None
    art: tuple | None = None
    shape: int | None = None


class Player:
    """One bounded worker pool per overlay, independent of song changes in a set."""

    def __init__(self, library=None):
        self.library = library
        self.workers = TrackWorkers()
        self.listings = TrackWorkers()
        self._sharing = TrackWorkers()
        self._preview = self._preview_slot = None
        saved = config.settings().get("dj_sets", [])
        if not isinstance(saved, list):
            saved = []
        self.tagged = {v for v in saved if isinstance(v, str) and _VIDEO.fullmatch(v)}
        self._signals = None
        self._covers = {}
        self.disk = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dj-history")
        self.history_job = None
        self.heard = []
        self.candidate = self.replay = None
        self.video_id = ""
        self.slots = []
        self.index = None
        self.pending = {}
        self.pasted = None
        self.chapters = ""
        self.live = None
        self.reading = None
        self.searching = None
        self.unlisted = None

    def close(self):
        self._sharing.close()
        self.listings.close()
        self.workers.close()
        self.disk.shutdown(wait=False)

    def reset(self):
        self.listings.new_track()
        self._preview = self._preview_slot = None
        self.workers.new_track()
        self._signals = None
        self._covers.clear()
        self.history_job = self.candidate = self.replay = None
        self.heard = []
        self.video_id = ""
        self.slots = []
        self.index = None
        self.pending.clear()
        self.live = self.reading = self.searching = self.unlisted = None

    def toggle_tag(self, video_id: str) -> None:
        """Toggle a local override for this video only. Removing it restores detection."""
        if not _VIDEO.fullmatch(video_id):
            return
        self.tagged.symmetric_difference_update({video_id})
        config.save_setting("dj_sets", sorted(self.tagged))
        if self.video_id == video_id and not self.slots:
            self.reset()

    def import_text(self, video_id, duration, text):
        """A deliberate paste replaces this set in memory until the video changes."""
        if not _VIDEO.fullmatch(video_id) or len(text) > 200_000:
            return False
        songs = parse(text, duration)
        if not any(s.title for s in songs):
            return False
        if songs[0].start > 0:
            songs.insert(0, Segment(0, songs[0].start, "", ""))
        self.reset()
        self.video_id = video_id
        self.pasted = (video_id, songs)
        self.history_job = self.disk.submit(history, video_id, duration)
        self.slots = [Slot(s.key(video_id), s, ready=not s.title) for s in songs]
        return True

    def prepare_covers(self, slot, size, shape, build):
        """Keep the playing and next credited sleeves ready, plus one for a seek back."""
        self._prepare_cover(slot.song, size, shape, build)
        if self.index is not None and self.slots[self.index] is slot:
            for upcoming in self.slots[self.index + 1:self.index + 3]:
                if upcoming.song.title:
                    self._prepare_cover(upcoming.song, size, shape, build)
                    break

    def _prepare_cover(self, song, size, shape, build):
        if not song.title:
            return
        credit = song.artist, song.title
        if credit in self._covers:
            self._covers[credit] = self._covers.pop(credit)
            return
        # Evict the least recently used entry. A slow download in another
        # lane never holds up the next transition or a jump back.
        if len(self._covers) == 3:
            lane = self._covers.pop(next(iter(self._covers))).lane
        else:
            lane = f"cover-{len(self._covers)}"
        entry = self._covers[credit] = _Cover(lane)

        def fetch(cancelled):
            readings = Snapshot(artist=song.artist, title=song.title).search_candidates()
            data = artwork.dj_cover(*credit, readings, size=size)
            if not data or cancelled.is_set():
                return None
            return WorkerResult(0, lane, (entry, data, build(data)), shape)

        self.workers.submit(lane, fetch)

    def cover_for(self, slot):
        entry = self._covers.get((slot.song.artist, slot.song.title))
        return entry if entry and entry.data else None

    def _queue(self, i):
        slot = self.slots[i]
        lane = f"dj-{i % 3}"
        if slot.ready or self.pending.get(lane) == i or slot is self._preview_slot:
            return
        self.pending[lane] = i
        self._fetch_slot(slot, lane)

    def _fetch_slot(self, slot, lane):
        video = self.video_id

        def fetch(cancelled):
            try:
                answer = _resolve(video, slot.song)
            except Exception:  # noqa: BLE001 - finish the slot even when a provider fails
                logger.warning("DJ lyric lookup failed for listed segment")
                answer = slot.song, None
            return WorkerResult(0, lane, (slot, answer))

        self.workers.submit(lane, fetch)

    def _lookup(self, slot, lane):
        song = slot.song

        def lookup(cancelled):
            try:
                reference = artwork.dj_reference(song.artist, song.title)
                lyrics = _recording_lyrics(song, reference)
            except Exception:  # noqa: BLE001 - retain the identified song without lyrics
                logger.warning("DJ lyric lookup failed")
                lyrics = None
            return WorkerResult(0, lane, (slot, lyrics))

        self.workers.submit(lane, lookup)

    def _review(self, slot):
        # The cover lookup can finish after the first lyric query. On a miss
        # make one more attempt with the verified recording length and album.
        if not slot.ready or slot.reviewed or not slot.song.title:
            return slot
        entry = self.cover_for(slot)
        if not entry or (slot.lyrics and slot.lyrics.is_definitive):
            return slot
        slot.reviewed = True
        song = slot.song
        lane = "verify-" + entry.lane

        def check(cancelled):
            reference = artwork.dj_reference(song.artist, song.title, upgrade=True)
            if not reference or cancelled.is_set():
                return None
            lyrics = _recording_lyrics(song, reference)
            return WorkerResult(0, lane, (slot, lyrics)) if lyrics else None

        self.workers.submit(lane, check)
        return slot

    def _remembered(self, at, duration):
        if self.history_job and self.history_job.done():
            self.heard = self.history_job.result()
            self.history_job = None
        match = next((h for h in self.heard if h.first[0] <= at < h.at + 10), None)
        if match is None:
            self.replay = None
            return None
        song = _recording(match, min(duration, match.at + 10))
        if self.replay and _same_recording(self.replay.song, match):
            self.replay.song = song
        else:
            self.replay = Slot(remembered_key(self.video_id, song), song,
                               status="Saved match", confirmed=True)
            self._lookup(self.replay, "replay")
        return self.replay

    def _listen(self, result, duration, at):
        if isinstance(result, Recognition) and not result.at <= at < result.at + 38:
            result = "listening"
        if result == self.reading:
            return self.live
        if isinstance(result, Recognition):
            stage = "candidate" if result.candidate else "paired" if result.first else "legacy"
            logger.info("DJ audio %s at %.1fs", stage, result.at)
        else:
            logger.info("DJ audio %s", result or "off")
        previous, prepared = self.live, self.candidate
        self.candidate = None
        self.reading = result
        if isinstance(result, Recognition) and result.candidate:
            song = _recording(result, min(duration, result.at + 38))
            self.candidate = Slot(song.key(self.video_id), song)
            self._lookup(self.candidate, "live")
            # A guess can warm the caches but never replace a listed song.
            result = "listening"
        if not isinstance(result, Recognition):
            status = {"listening": "Verifying..." if self.candidate else "Identifying...",
                      "error": "Shazam unavailable",
                      "miss": "No match"}.get(result)
            self.live = (Slot(f"dj/{self.video_id}/{result}", Segment(0, duration, "", ""),
                              ready=True, status=status) if status else None)
            return self.live
        if result.first:
            self.history_job = self.disk.submit(history, self.video_id, duration, result)
        song = _recording(result, min(duration, result.at + 38))
        if previous and _same_recording(previous.song, result):
            prior = previous.song
            anchors = dict(prior.anchors + song.anchors)
            points = tuple(sorted(anchors.items())[-6:])
            previous.song = replace(prior, end=song.end, anchors=points)
            return previous
        key = remembered_key(self.video_id, song)
        if (prepared and result.first == prepared.song.anchors[0]
                and _same_recording(prepared.song, result)):
            prepared.key, prepared.song, prepared.confirmed = key, song, True
            self.live = prepared
        else:
            self.live = Slot(key, song, confirmed=True)
            self._lookup(self.live, "live")
        return self.live

    def _defer_share(self, write):
        # One running write and the newest waiting one. A newer video may
        # supersede a queued share, but its validated local copy is durable.
        def save(_cancelled):
            write()

        self._sharing.submit("share", save)

    def _check_listing(self, title, duration, channel, tagged, chapters):
        """A late tag or chapter list can upgrade the card without restarting live audio."""
        video_id = self.video_id
        signals = title, channel, duration, tagged
        refresh = self._signals is None or (chapters and chapters != self.chapters)
        if signals != self._signals and not (self.searching or self.unlisted):
            if video_id in self.tagged or likely_set(title, duration, channel, tagged=tagged):
                self.searching = Slot(f"dj/{video_id}/search", Segment(0, duration, "", ""),
                                      ready=True, status="Finding track...")
                refresh = True
        self._signals = signals
        if refresh:
            # Invalidate even a ready remote answer before draining it. Local
            # files and chapters have their own lane, independent of live audio
            # and any HTTP request still waiting for a response.
            self.listings.new_track()
            self._preview = self._preview_slot = None
            self.chapters = chapters
            as_set = bool(self.searching or self.unlisted)
            self.listings.submit("local", lambda _: WorkerResult(
                0, "local", load(video_id, title, duration, chapters, as_set=as_set,
                                 local_only=True)))
        for result in self.listings.drain():
            if result.value is None:
                self._preview = Future()
                self.listings.submit("remote", lambda cancel, preview=self._preview: WorkerResult(
                    0, "remote", load(video_id, title, duration, as_set=True,
                                      library=self.library, cancelled=cancel,
                                      preview=preview, defer=self._defer_share)))
                continue
            self._preview = None
            if self.searching and not result.value:
                self.unlisted = self.searching
                self.unlisted.status = "DJ set · No tracklist"
            self.searching = None
            self.slots = [Slot(s.key(video_id), s, ready=not s.title) for s in result.value]

    def _preview_at(self, at):
        # Keep a credit already on screen until its interval ends. The merged
        # list governs subsequent tracks and gets the usual lyric prefetch.
        if self._preview_slot:
            current = self._preview_slot.song
            if current.start <= at < current.end:
                return self._preview_slot
            self._preview_slot = None
        if self._preview is None or not self._preview.done():
            return None
        rows = self._preview.result()
        i = bisect_right(rows, at, key=lambda s: s.start) - 1
        if i >= 0 and rows[i].title and at < rows[i].end:
            song = rows[i]
            self._preview_slot = Slot(song.key(self.video_id), song)
            self._fetch_slot(self._preview_slot, "preview")
        return self._preview_slot

    def observe(self, video_id: str, title: str, duration: float, at: float,
                chapters: str = "", recognition: Recognition | str | None = None, *,
                channel: str = "", tagged: bool = False) -> Slot | None:
        if video_id != self.video_id:
            self.reset()
            if _VIDEO.fullmatch(video_id) and duration > 0:
                self.video_id = video_id
                self.history_job = self.disk.submit(history, video_id, duration)
                if self.pasted and self.pasted[0] == video_id:
                    self.slots = [Slot(s.key(video_id), s, ready=not s.title)
                                  for s in self.pasted[1]]
                else:
                    self.pasted = None
        if not self.video_id:
            return None
        if not self.slots:
            self._check_listing(title, duration, channel, tagged, chapters)
        for result in self.workers.drain():
            if result.kind.startswith("cover-"):
                entry, data, art = result.value
                entry.data, entry.art, entry.shape = data, art, result.shape_gen
            elif result.kind in ("live", "replay") or result.kind.startswith("verify-"):
                slot, lyrics = result.value
                slot.lyrics = lyrics
                slot.ready = True
            else:
                self.pending.pop(result.kind, None)
                slot, answer = result.value
                song, slot.lyrics = answer
                # A merged listing can shorten the active preview interval.
                slot.song = replace(song, end=slot.song.end)
                slot.ready = True
        live = self._listen(recognition, duration, at)
        if not live or not live.song.title:
            live = self._remembered(at, duration) or live
        if live and live.song.title:
            # A timed listing supplies a stable occurrence even if the DJ changed tempo.
            for listed in self.slots:
                song = listed.song
                if (song.start <= at < song.end and fold(song.artist) == fold(live.song.artist)
                        and fold(song.title) == fold(live.song.title)):
                    live.key = listed.key
                    break
            return self._review(live)
        preview = self._preview_at(at)
        if not self.slots:
            return self._review(preview) if preview else live or self.searching or self.unlisted
        i = max(0, bisect_right(self.slots, at, key=lambda s: s.song.start) - 1)
        if self.index != i:
            if preview:
                merged = self.slots[i]
                if merged.key == preview.key:
                    self.slots[i] = preview
                    preview.song = replace(preview.song, end=merged.song.end)
                elif merged.song.end < preview.song.end:
                    preview.song = replace(preview.song, end=merged.song.end)
            self.index = i
            for j in range(i, min(i + 3, len(self.slots))):
                self._queue(j)
        listed = self.slots[i]
        if preview:
            return self._review(preview)
        if not listed.song.title:
            return live or listed
        listed.status = ""
        if live:
            hint = {"error": "Audio error", "miss": "No match"}
            state = "Verifying" if self.candidate else hint.get(self.reading, "Listening")
            listed.status = "Tracklist · " + state
        return self._review(listed)
