"""Turn the playing track's artwork into a backdrop for the glass.

The point is colour, not the picture. Blurred past recognition and darkened
hard, the artwork reads as the song having a hue rather than as an image sitting
behind the words — which is what stops it competing with the lyrics for
attention.

Additive composition does most of the work: a heavily darkened image adds a
faint wash of its own colour through the frosted plate instead of painting over
it. That is why the brightness here can be so low and still be visible at all.
"""
import hashlib
import io
import json
import logging
import os
import re
import time
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import requests

from lyrica import config
from lyrica.artist_names import (
    ArtistReading,
    artist_cache_mode,
    release_artist_relation,
    resolved_name,
)
from lyrica.metadata import LookupCandidate, as_candidate
from lyrica.providers.identity import version_qualifiers
from lyrica.textmatch import fold

logger = logging.getLogger(__name__)

# Apple's public catalogue search. No key, no registration, and the size is
# part of the image URL, so asking for a large one is a substitution.
SEARCH_URL = "https://itunes.apple.com/search"
HEADERS = {"User-Agent": "lyrica/0.3.0 (personal overlay)"}

# The open fallback. Also keyless, but slower and patchier — good exactly where
# a commercial catalogue is not.
DISCOGS_URL = "https://api.discogs.com/database/search"
COVER_MATCH_VERSION = 2
_failed_searches: ContextVar[set[str] | None] = ContextVar("failed_searches", default=None)


@contextmanager
def catalogue_lookup():
    """Share transient search failures between one track's release and cover lookups."""
    token = _failed_searches.set(set())
    try:
        yield
    finally:
        _failed_searches.reset(token)

# Downscaled brutally before blurring. A 30-pixel-wide image blurred and scaled
# back up is both far faster and softer than blurring at full size, and detail
# is exactly what is being thrown away.
SAMPLE_WIDTH = 32
BLUR_RADIUS = 8

# Where the wash is scaled to land: the 95th-percentile channel of every
# backdrop, whatever the cover started at. High enough to read as the song
# having a hue, low enough that the unlit line stands off it — which a fixed
# brightness factor could not promise, because it has to be picked for the
# brightest sleeve and is then wrong for all the others.
#
# Halved from 30, which is the cheapest of the three ways the unlit text was
# made to read: it gives up the song's colour in the *background*, where losing
# it costs a reader nothing, rather than in the words, where losing it was the
# complaint. The unlit line's contrast over the wash went from 2.24:1 at worst
# to 4.31:1 with the text itself unchanged.
BACKDROP_CAP = 14


class Unreachable(Exception):
    """A source could not be asked, as opposed to answering that it has nothing.

    The difference matters only here, but it matters a lot: a recorded miss is
    believed for a fortnight and is written under the album key, so treating one
    dropped connection as an answer leaves a whole record with no cover for two
    weeks. A source that could not be reached records nothing and is simply
    asked again next time.
    """


def _artist_context(reading: ArtistReading | None) -> dict:
    return {"artist_reading": reading} if artist_cache_mode(reading) else {}


def _artist_cache_suffix(reading: ArtistReading | None) -> str:
    mode = artist_cache_mode(reading)
    return "|artist-mode:" + mode if mode else ""


def fetch_cover(artist: str, title: str, album: str = "", size: int = 600, *,
                artist_reading: ArtistReading | None = None) -> bytes | None:
    """A high-resolution cover from Apple's public catalogue search.

    The media session's own thumbnail is whatever the player felt like
    publishing — often 64 or 100 pixels, which looks soft the moment it is
    drawn at any size. This endpoint needs no key and returns a URL whose
    dimensions are part of the path, so asking for a larger one is a string
    substitution rather than an upscale.

    Returns None when the catalogue has no matching sleeve. A failed download
    raises Unreachable so it can be retried on a later lookup.
    """
    best = _apple_match(artist, title, album, **_artist_context(artist_reading))
    if best is None:
        return None
    url = best.get("artworkUrl100") or best.get("artworkUrl60") or ""
    if not url:
        return None
    # The size lives in the filename, so a bigger one is a substitution.
    for token in ("100x100", "60x60"):
        url = url.replace(token, f"{size}x{size}")
    try:
        image = requests.get(url, headers=HEADERS, timeout=10)
        image.raise_for_status()
        if not image.content:
            raise Unreachable
        return image.content
    except requests.RequestException:
        logger.debug("cover download failed", exc_info=True)
        raise Unreachable from None


def _match_dir() -> Path:
    # A legacy entry only retained the winning result. Its discarded siblings
    # can no longer tell us whether several different releases matched.
    path = config.cache_root() / "matches" / f"v{COVER_MATCH_VERSION}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _apple_match(artist: str, title: str, album: str = "", *, cached_only=False,
                 artist_reading: ArtistReading | None = None) -> dict | None:
    """The catalogue entry that looks like this track, or None.

    Cached, because two callers want it — the cover and the name — and a search
    that ran for one should not run again for the other. Misses are cached too:
    a track no catalogue has is the ordinary case for a live set or a mix.
    """
    query = " ".join(part for part in (artist, title) if part).strip()
    if not query:
        return None
    path = _match_dir() / (hashlib.sha1(
        (f"{artist.lower()}|{title.lower()}|{album.lower()}"
         + _artist_cache_suffix(artist_reading)).encode(),
        usedforsecurity=False).hexdigest() + ".json")
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached == {} and time.time() - path.stat().st_mtime < MISS_TTL_S:
            return None
    except (OSError, ValueError):
        pass
    else:
        if isinstance(cached, dict):
            checked = _closest([cached], artist, title, album, **_artist_context(artist_reading))
            if checked is not None:
                return checked

    if cached_only:
        return None
    failed = _failed_searches.get()
    if failed is not None and query in failed:
        raise Unreachable
    try:
        r = requests.get(SEARCH_URL,
                         params={"term": query, "entity": "song", "limit": 3},
                         headers=HEADERS, timeout=8)
        r.raise_for_status()
        results = r.json().get("results") or []
    except (requests.RequestException, ValueError):
        logger.debug("cover search failed for %r", query, exc_info=True)
        if failed is not None:
            failed.add(query)
        # Not written to the cache: a search that could not be made says nothing
        # about whether the catalogue has the track.
        raise Unreachable from None

    best = _closest(results, artist, title, album, **_artist_context(artist_reading))
    try:
        path.write_text(json.dumps(best or {}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.debug("could not cache the catalogue match", exc_info=True)
    return best


def _release_title_key(title: str) -> str:
    # Spotify can omit accents (El Fenomeno). Keep edition labels and punctuation.
    return "".join(c for c in unicodedata.normalize("NFD", title.strip().casefold())
                   if not unicodedata.combining(c))


def _closest(results: list, artist: str, title: str, album: str, *,
                artist_reading: ArtistReading | None = None):
    """Pick the result that looks like the track, or nothing.

    A search always answers with something; showing a stranger's cover over
    someone's lyrics is worse than showing the small one the player gave us.
    """
    want_title = fold(title)
    if not want_title:
        return None
    want_album = _release_title_key(album)
    exact, credited = [], []
    for item in results:
        if not isinstance(item, dict):
            continue
        relation = release_artist_relation(artist_reading or artist, item.get("artistName") or "")
        if relation in ("mismatch", "unknown") or fold(item.get("trackName")) != want_title:
            continue
        if album and _release_title_key(item.get("collectionName") or "") != want_album:
            continue
        pool = exact if relation in ("exact", "channel_alias") else credited
        pool.append(item)
    matches = exact or credited
    if not matches:
        return None
    releases = {_release_title_key(item.get("collectionName") or "") for item in matches}
    if len(releases) > 1:
        return None
    return matches[0]


def discogs_token() -> str:
    """The token, if the user set one. Read from the environment, never stored.

    A credential in a config file inside the repository is a credential waiting
    to be committed, so this one only ever lives in the environment of whoever
    chose to provide it.
    """
    return os.environ.get("LYRICA_DISCOGS_TOKEN", "").strip()


def fetch_cover_discogs(artist: str, title: str, album: str = "") -> bytes | None:
    """A cover from Discogs, if a token is configured.

    Worth having for what a commercial catalogue skips — obscure pressings,
    vinyl, special editions — and worth being honest about: the images are
    collector scans, so they range from excellent to a crooked photograph of a
    sleeve. That is why this runs after Apple rather than instead of it.

    Searches for the release rather than the track: Discogs is organised around
    physical objects, and a single is a release of its own.
    """
    token = discogs_token()
    if not token:
        return None
    query = " ".join(part for part in (artist, album or title) if part).strip()
    if not query:
        return None
    try:
        r = requests.get(DISCOGS_URL,
                         params={"q": query, "type": "release", "per_page": 5},
                         headers={**HEADERS, "Authorization": f"Discogs token={token}"},
                         timeout=10)
        r.raise_for_status()
        results = r.json().get("results") or []
    except (requests.RequestException, ValueError):
        # Deliberately quiet about the response: a failed auth reply can carry
        # the token back, and this goes to a log file.
        logger.debug("discogs search failed")
        raise Unreachable from None

    unreachable = False
    for item in results:
        if not isinstance(item, dict):
            continue
        credit, _, release = (item.get("title") or "").partition(" - ")
        if (not release or release_artist_relation(artist, credit) not in ("exact", "credit")
                or _release_title_key(release) != _release_title_key(album or title)):
            continue
        url = item.get("cover_image") or ""
        # Discogs serves a generic record icon when a release has no scan.
        if not url or "spacer.gif" in url:
            continue
        try:
            image = requests.get(url, headers=HEADERS, timeout=10)
            if image.status_code == 200 and image.content:
                return image.content
            if image.status_code not in (404, 410):
                unreachable = True
        except requests.RequestException:
            unreachable = True
    if unreachable:
        raise Unreachable
    return None


def cover_dir() -> Path:
    path = config.cache_root() / "covers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _digest(*parts: str) -> Path:
    key = json.dumps([COVER_MATCH_VERSION, *parts], ensure_ascii=False)
    return cover_dir() / (
        hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest() + ".img")


def _cover_path(artist: str, title: str, album: str, *,
                artist_reading: ArtistReading | None = None) -> Path:
    """The per-track key. Every track gets one; it is the fallback."""
    return _digest("track", artist.lower(), title.lower(), album.lower(),
                   artist_cache_mode(artist_reading))


def _album_path(artist: str, album: str, *,
                artist_reading: ArtistReading | None = None) -> Path | None:
    """The per-album key, where the player named an album.

    Cover art belongs to a release, not to a track, and keying it by track made
    every song on an album pay its own network round trip for the same picture.
    Measured on this machine's cache: 52 stored covers were 34 distinct images,
    one of them written six times — 18 fetches of roughly a second each that a
    release-shaped key would have answered from disk.
    """
    if not album or not resolved_name(artist, album):
        return None
    return _digest("album", artist.lower(), album.lower(), artist_cache_mode(artist_reading))


# How long a recorded miss is believed. Misses have to be recorded or a track
# no source has would re-ask every source on every replay — but they are also
# indistinguishable from a network that was down, and keying by album means one
# bad minute can silence a whole record. Believing them for a fortnight keeps
# the saving and puts a bound on the damage.
MISS_TTL_S = 14 * 24 * 3600


def _read(path: Path | None) -> bytes | None:
    """Bytes for a hit, b"" for a live recorded miss, None for nothing usable."""
    if path is None:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data:
        return data
    try:
        if time.time() - path.stat().st_mtime > MISS_TTL_S:
            return None         # stale miss: worth asking again
    except OSError:
        return None
    return b""


def cached_cover(artist: str, title: str, album: str = "", *,
                artist_reading: ArtistReading | None = None) -> bytes | None:
    """A cover already on disk, or None.

    Both keys use the current matching rules. Older image bytes contain no
    catalogue metadata with which to recheck the match.
    """
    context = _artist_context(artist_reading)
    for path in (_album_path(artist, album, **context),
                 _cover_path(artist, title, album, **context)):
        data = _read(path)
        if data:
            return data
    return None


def _recorded_miss(artist: str, title: str, album: str, *,
                artist_reading: ArtistReading | None = None) -> bool:
    context = _artist_context(artist_reading)
    return any(_read(p) == b"" for p in
               (_album_path(artist, album, **context),
                _cover_path(artist, title, album, **context)))


def store_cover(artist: str, title: str, album: str, data: bytes | None, *,
                artist_reading: ArtistReading | None = None) -> None:
    """Keep a cover for next time. Misses are kept too.

    Written under the album key when there is one, so the rest of the record is
    already answered before it is ever played.
    """
    context = _artist_context(artist_reading)
    path = (_album_path(artist, album, **context)
            or _cover_path(artist, title, album, **context))
    try:
        path.write_bytes(data or b"")
    except OSError:
        logger.debug("could not cache the cover", exc_info=True)


def best_cover(artist: str, title: str, album: str = "", size: int = 600, *,
                artist_reading: ArtistReading | None = None,
                raise_on_unreachable: bool = False) -> bytes | None:
    """The best cover any configured source has, or None.

    Disk first, so a track played before appears instantly rather than after a
    network round trip. That is the path that matters — it costs 0.06 ms, and
    everything after it costs about a second.

    Then Apple, which is both quicker and usually better. Timed on four tracks:
    339-925 ms against Discogs' 1086-1198 ms, and where both answered, Apple
    returned the larger image twice of three — once by fifteen times, 166 KB
    against 11 KB. It also needs no token, so it is what works when none is
    configured.

    Discogs last, and it earns its place on exactly what a commercial catalogue
    skips. In the same four, the one track Apple had no cover for at all was a
    Latin release Discogs answered with 97 KB. The images are collector scans,
    so they range from excellent to a crooked photograph of a sleeve — good
    insurance, poor default.
    """
    if not (artist or title):
        return None
    cached = cached_cover(artist, title, album, **_artist_context(artist_reading))
    if cached is not None:
        return cached
    if _recorded_miss(artist, title, album, **_artist_context(artist_reading)):
        return None     # asked before and nobody had it

    data, unreachable = None, False
    context = _artist_context(artist_reading)
    for ask in (lambda: fetch_cover(artist, title, album, size=size, **context),
                lambda: fetch_cover_discogs(artist, title, album)):
        try:
            data = ask()
        except Unreachable:
            # Ask the next source anyway: Apple being down is no reason not to
            # try Discogs, and before this the `or` chain skipped it.
            unreachable = True
            continue
        if data:
            break
    if data or not unreachable:
        store_cover(artist, title, album, data, **_artist_context(artist_reading))
    elif raise_on_unreachable:
        raise Unreachable
    return data


def _catalogue_title(candidate: LookupCandidate) -> str:
    """Keep edition evidence that display cleanup removes, including remaster years."""
    if version_qualifiers(candidate.raw_title) != version_qualifiers(candidate.title):
        return candidate.raw_title
    return candidate.title


@dataclass(frozen=True)
class Release:
    """What a catalogue says a track is. Empty when none recognised it."""

    artist: str = ""
    title: str = ""
    album: str = ""

    def __bool__(self) -> bool:
        return bool(self.artist and self.title)


def identify(candidates: list, album: str = "") -> Release:
    """What the catalogue calls this track, across every reading of the metadata.

    A browser gives the channel's words for a song, and those are a description
    of a video rather than a name for a track: "Tiago PZK, Myke Towers -
    Traductor (Video Oficial)". A catalogue that recognises the same track knows
    what it is actually called, who is actually credited, and — the part nothing
    else in the process has for a browser at all — which record it came from.

    The search this needs has already run for the cover, and its answer is
    cached, so this costs nothing on top in the ordinary case.
    """
    for value in candidates:
        candidate = as_candidate(value)
        artist_reading = candidate.artist
        artist, title = candidate.artist.name, _catalogue_title(candidate)
        try:
            item = _apple_match(artist, title, album, **_artist_context(artist_reading))
        except Unreachable:
            continue
        if item and resolved_name(item.get("artistName") or "", item.get("trackName") or ""):
            return Release(artist=(item.get("artistName") or "").strip(),
                           title=(item.get("trackName") or "").strip(),
                           album=(item.get("collectionName") or "").strip())
    return Release()


def best_cover_for_candidates(
    candidates: list, album: str = "", size: int = 600, *, raise_on_unreachable: bool = False,
) -> bytes | None:
    """The best cover for the first reading of the metadata that has one.

    The same ranked readings the lyrics are looked up with, for the same reason.
    A browser puts the channel in the artist field — "BillieEilishVEVO" where
    the performer is "Billie Eilish" — and no catalogue has a release under a
    channel name, so asking only the first reading left every video from a label
    channel wearing the video's own letterboxed thumbnail. Measured on one:
    the first reading found nothing in 482 ms, the second found 38 KB.

    The Pi requests Unreachable when at least one lookup failed and none found
    an image. A later candidate with a cover still wins over an earlier outage.
    """
    unreachable = False
    for value in candidates:
        candidate = as_candidate(value)
        artist_reading = candidate.artist
        artist, title = candidate.artist.name, _catalogue_title(candidate)
        try:
            data = best_cover(artist, title, album, size=size, raise_on_unreachable=True,
                              **_artist_context(artist_reading))
        except Unreachable:
            unreachable = True
            continue
        if data:
            return data
    if unreachable and raise_on_unreachable:
        raise Unreachable
    return None


def _dj_artist(name):
    return re.sub(r"\bdeejay\b", "dj", fold(name))


def _dj_album(results, artist, title):
    """An exact track can appear on compilations. Prefer its own single."""
    found = {}
    remixes = set()
    for row in results:
        if not isinstance(row, dict):
            continue
        credit, album = row.get("artist"), row.get("album")
        if not isinstance(credit, dict) or not isinstance(album, dict):
            continue
        name, track, release = credit.get("name"), row.get("title"), album.get("title")
        if not all(isinstance(s, str) and s.strip() for s in (name, track, release)):
            continue
        url = album.get("cover_big")
        if (isinstance(url, str) and re.fullmatch(
                r"https://[a-z0-9-]+\.dzcdn\.net/images/cover/[0-9a-f]{32}/[\w.-]+\.jpg", url)):
            if _dj_artist(name) == _dj_artist(artist) and fold(track) == fold(title):
                found.setdefault(fold(release), url)
            elif (fold(track) == fold(f"{title} ({artist} Remix)")
                  and re.search(r"\([^()]+ remix\)$", track, re.IGNORECASE)):
                # A DJ list can bill the remixer instead of the original act.
                remixes.add(url)
    if not found and len(remixes) == 1:
        return next(iter(remixes))
    if fold(title) in found:
        return found[fold(title)]
    return next(iter(found.values())) if len(found) == 1 else None


_DJ_COLLAB = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|&)\s+", re.IGNORECASE)


def _featured_sleeve(rows, artist, title):
    """Search rows often omit collaborators. Verify every credit on the recording."""
    parts = _DJ_COLLAB.split(artist, maxsplit=1)
    if len(parts) != 2:
        return None
    main, guest = parts
    url = _dj_album(rows, main, title)
    if not url:
        return None
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("id")) is not int
                or not isinstance(row.get("title"), str) or fold(row["title"]) != fold(title)
                or not isinstance(row.get("artist"), dict)
                or _dj_artist(str(row["artist"].get("name", ""))) != _dj_artist(main)
                or not isinstance(row.get("album"), dict) or row["album"].get("cover_big") != url):
            continue
        reply = requests.get(f"https://api.deezer.com/track/{row['id']}",
                             headers=HEADERS, timeout=4, allow_redirects=False)
        reply.raise_for_status()
        detail = reply.json()
        if not isinstance(detail, dict) or detail.get("id") != row["id"]:
            return None
        credits = detail.get("contributors")
        if not isinstance(credits, list):
            return None
        names = {fold(c["name"]) for c in credits if isinstance(c, dict)
                 and isinstance(c.get("name"), str)}
        return url if {fold(main), fold(guest)} <= names else None
    return None


def _dj_release(rows, artist, title, url):
    """A matching sleeve alone is insufficient: compilations can share art."""
    choices = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, album, seconds = row.get("artist"), row.get("album"), row.get("duration")
        if (not isinstance(name, dict) or not isinstance(album, dict)
                or not isinstance(name.get("name"), str) or not isinstance(row.get("title"), str)
                or not isinstance(album.get("title"), str) or type(seconds) is not int
                or not 1 < seconds < 86400 or not url or album.get("cover_big") != url):
            continue
        if _dj_artist(name["name"]) == _dj_artist(artist) and fold(row["title"]) == fold(title):
            choices.add((seconds, album["title"]))
    return next(iter(choices)) if len(choices) == 1 else None


def _dj_detail_path(artist, title):
    return _match_dir() / (_digest("dj-recording", artist.casefold(), title.casefold()).stem
                           + ".json")


def _verified_sleeve(rows, artist, title):
    url = _dj_album(rows, artist, title)
    credited = artist
    if not url:
        url = _featured_sleeve(rows, artist, title)
        if url:
            credited = _DJ_COLLAB.split(artist, maxsplit=1)[0]
    reference = _remember_dj_release(rows, artist, title, url, credited=credited)
    return url, reference


def _remember_dj_release(rows, artist, title, url, *, credited=None):
    reference = _dj_release(rows, credited or artist, title, url)
    if reference:
        try:
            path = _dj_detail_path(artist, title)
            path.write_text(json.dumps([artist, title, *reference]), encoding="utf8")
        except OSError:
            logger.debug("Cannot cache DJ recording")
    return reference


def dj_reference(artist, title, *, upgrade=False):
    """Release duration and album, never inferred from the length of the DJ segment."""
    try:
        apple = _apple_match(artist, title, cached_only=True)
        if apple and fold(apple["artistName"]) == fold(artist):
            ms = apple.get("trackTimeMillis")
            if type(ms) is int and 1000 < ms < 86400000:
                return round(ms / 1000), apple.get("collectionName") or ""
        path = _dj_detail_path(artist, title)
        if path.is_file():
            a, t, seconds, album = json.loads(path.read_text(encoding="utf8"))
            if (isinstance(a, str) and isinstance(t, str) and fold(a) == fold(artist)
                    and fold(t) == fold(title) and type(seconds) is int and 1 < seconds < 86400
                    and isinstance(album, str)):
                return seconds, album
        # Older cached images lack the recording details. Backfill off the UI
        # thread only after the image is displayed, never block its first paint.
        if not upgrade or not _read(_digest("dj-deezer", artist.casefold(), title.casefold())):
            return None
        rows = _dj_search(artist, title)
        if rows:
            return _verified_sleeve(rows, artist, title)[1]
    except (requests.RequestException, TypeError, ValueError, OSError, RecursionError):
        logger.debug("DJ recording metadata unavailable")
    return None


def _dj_search(artist, title):
    reply = requests.get("https://api.deezer.com/search",
                         params={"q": f"{artist} {title}", "limit": 10},
                         headers=HEADERS, timeout=5)
    reply.raise_for_status()
    payload = reply.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return None
    return payload["data"]


def dj_cover(artist, title, candidates, *, size=600):
    """Only recording art. Never substitute the player thumbnail or another mix."""
    path = _digest("dj-deezer", artist.casefold(), title.casefold())
    cached = _read(path)
    if cached and decode(cached) is not None:
        return cached
    data = best_cover_for_candidates(candidates, "", size=size)
    if data and decode(data) is not None:
        return data
    # Retry old misses for joint credits, keeping unrelated negative entries.
    version = "v3" if " & " in artist else "v2"
    miss = _digest(f"dj-deezer-miss-{version}", artist.casefold(), title.casefold())
    if _read(miss) == b"":
        return None
    try:
        rows = _dj_search(artist, title)
        if rows is None:
            return None
        url, _ = _verified_sleeve(rows, artist, title)
        if not url:
            miss.write_bytes(b"")
            return None
        image = requests.get(url, headers=HEADERS, timeout=6, allow_redirects=False)
        if image.status_code != 200 or not image.content or decode(image.content) is None:
            return None
    except (requests.RequestException, OSError, ValueError):
        return None
    try:
        path.write_bytes(image.content)
    except OSError:
        logger.debug("Could not cache DJ cover")
    return image.content


def available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


# A cover this far from square is a photograph of a sleeve rather than the
# sleeve, and cropping it to a square would cut the artwork instead of framing
# it. Past this, the whole image is fitted and the gap filled instead.
SQUARE_ENOUGH = 1.08


def decode(data: bytes):
    """The cover decoded once, for everything built from it to share.

    A resize rebuilds the thumbnail and the backdrop from the same bytes, and
    each used to open the JPEG for itself. Measured on a busy 600x600 cover
    (265 KB): 3.54 ms per decode, against 19.7 ms for the whole of what a
    resize derives — so the repeated decoding was most of a fifth of the work,
    and it runs on the UI thread with a hand still on the keys.

    What comes back is a plain in-memory RGB image, not an open file. The
    `with` happens here and `convert` loads the pixels before it closes, so a
    borrower holds no handle and — the part that matters — has nothing it needs
    to close. Ownership stays with whoever called this.

    None when there is nothing decodable, which is the same answer the callers
    below gave before and for the same reasons: a missing cover is cosmetic.
    """
    if not data:
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data)) as source:
            return source.convert("RGB")
    except Exception:
        logger.debug("could not decode artwork", exc_info=True)
        return None


def _rgb(decoded, data: bytes):
    """The image to work from: the one lent to us, or one decoded here.

    A lent image is borrowed, never owned. It is not closed — the `with` that
    used to live in each caller has moved into `decode`, so there is no handle
    here to close and no way to close one out from under the next function.

    It is not copied either, when it is already RGB, because `convert` on a
    600x600 RGB image costs 0.41 ms and doing it twice would give back a
    quarter of what sharing the decode saves. That is safe only because
    everything downstream of here reads: `crop`, `resize` and `copy` return new
    images and `getpixel` returns a number. Anything added later that changes
    an image *in place* — `thumbnail`, `draft`, `paste`, `putpixel` — must be
    given a copy first. `draft` especially: it re-decodes a JPEG at a lower
    resolution destructively, so one call on a borrowed image would hand every
    later function a degraded cover, and the damage would surface nowhere near
    the line that caused it.
    """
    if decoded is None:
        return decode(data)
    if decoded.mode == "RGB":
        return decoded
    return decoded.convert("RGB")


def make_thumbnail(data: bytes, size: int, decoded=None):
    """A small square cover for the header, sharp and whole.

    Nearly-square art is cropped, which keeps its proportions and fills the
    box. Anything further off is fitted inside instead, on a background taken
    from its own edge — cropping a 500x453 scan to a square loses the sides of
    the sleeve, and losing part of the artwork is worse than a little padding
    nobody will notice behind a rounded corner.

    `decoded` is an image from `decode`, lent by a caller that is building more
    than one thing from these bytes. Given one, the bytes are not decoded
    again; the image is only read from, and closing it stays the caller's
    business. Without one this decodes for itself exactly as it always did.
    """
    if size <= 0 or (decoded is None and not data):
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        image = _rgb(decoded, data)
        if image is None:
            return None
        ratio = max(image.width, image.height) / max(1, min(image.width, image.height))
        if ratio <= SQUARE_ENOUGH:
            side = min(image.width, image.height)
            left = (image.width - side) // 2
            top = (image.height - side) // 2
            square = image.crop((left, top, left + side, top + side))
            return square.resize((size, size), Image.LANCZOS)

        fitted = image.copy()
        fitted.thumbnail((size, size), Image.LANCZOS)
        # The corner pixel, so the padding reads as part of the sleeve rather
        # than as a black bar around it.
        canvas = Image.new("RGB", (size, size), image.getpixel((0, 0)))
        canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
        return canvas
    except Exception:
        logger.debug("could not build a thumbnail", exc_info=True)
        return None


def _peak(sample) -> int:
    """The 95th percentile of the largest channel across the wash.

    The 95th rather than the maximum, because one blown highlight in a corner
    should not darken the whole window, and rather than the mean because the
    mean is dragged down by the dark half of any cover and says nothing about
    where text will actually struggle.
    """
    raw = sample.tobytes()
    if not raw:
        return 0
    peaks = sorted(max(raw[i], raw[i + 1], raw[i + 2])
                   for i in range(0, len(raw) - 2, 3))
    return peaks[min(len(peaks) - 1, int(len(peaks) * 0.95))]


def _mean(sample) -> tuple:
    raw = sample.tobytes()
    count = len(raw) // 3
    if not count:
        return (0, 0, 0)
    return tuple(round(sum(raw[c::3]) / count) for c in range(3))


@dataclass(frozen=True)
class Backdrop:
    """The cover wash, plus what it measures out to."""
    image: object       # PIL, window-sized; converted to Tk on the render thread
    colour: tuple       # the mean wash — what a line fading out dissolves into
    peak: int           # B95 after capping, for the log


def make_backdrop(data: bytes, width: int, height: int,
                  decoded=None) -> "Backdrop | None":
    """A blurred, darkened, window-sized wash, or None if it cannot be made.

    The darkening is measured per cover, not fixed. A single brightness factor
    has to be chosen for the brightest sleeve there is, which leaves every dark
    one needlessly dimmer than it could be, and still fails whenever a cover is
    brighter than the one the factor was picked against. Scaling each cover so
    its 95th-percentile channel lands on `BACKDROP_CAP` puts every backdrop at
    the same measured level instead, whatever it started at — which is what the
    text contrast is actually a function of.

    Only ever darkens. A cover already below the cap is left alone: lifting it
    would amplify JPEG noise in the shadows to buy contrast it already has.

    Returns PIL rather than Tk images because converting has to happen on the
    thread owning the widget, and this is called off it.

    `decoded` is an image from `decode`, lent by a caller building more than one
    thing from these bytes — the thumbnail wants the same full-resolution decode
    this does. It is read, never closed and never modified; see `_rgb`.
    """
    if decoded is None and not data:
        return None
    try:
        from PIL import Image, ImageEnhance, ImageFilter
    except ImportError:
        return None

    image = _rgb(decoded, data)
    if image is None:
        return None

    try:
        # Cover the window rather than fit it: letterboxing would put hard
        # edges into something whose whole job is to have none.
        ratio = max(width / image.width, height / image.height)
        sample = image.resize(
            (max(1, int(image.width * ratio / SAMPLE_WIDTH)),
             max(1, int(image.height * ratio / SAMPLE_WIDTH))),
            Image.BILINEAR)
        sample = sample.filter(ImageFilter.GaussianBlur(BLUR_RADIUS))

        peak = _peak(sample)
        if peak > BACKDROP_CAP:
            sample = ImageEnhance.Brightness(sample).enhance(BACKDROP_CAP / peak)
            peak = _peak(sample)

        stretched = sample.resize((max(1, width), max(1, height)), Image.BICUBIC)
        return Backdrop(stretched, _mean(sample), peak)
    except Exception:
        logger.debug("could not build a backdrop", exc_info=True)
        return None
