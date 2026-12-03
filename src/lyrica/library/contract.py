"""Wire identities for the shared library. Playback and recording have different keys."""

import hashlib
import json
import math
import re

from lyrica.providers.identity import version_qualifiers
from lyrica.sessions.base import Snapshot

_IDS = {
    "youtube": r"[A-Za-z0-9_-]{11}",
    "youtube_music": r"[A-Za-z0-9_-]{11}",
    "spotify": r"[A-Za-z0-9]{22}",
    "soundcloud": r"[0-9]{1,20}",
    "instagram": r"[A-Za-z0-9_-]{1,64}",
}
_TEXT_FIELDS = ("source", "external_id", "app", "artist", "title", "album")
SPOTIFY_DURATION_TOLERANCE_S = 1.0
MAX_PLAYER_COVER_BYTES = 2 * 1024 * 1024


def is_spotify_app(app: str) -> bool:
    app = app.casefold().replace("/", "\\").rsplit("\\", 1)[-1]
    return app in {"spotify", "spotify.exe", "spotifyab.spotifymusic_zpdnekdrzrea0!spotify"}


def normalize_request(data: dict) -> dict:
    if not isinstance(data, dict) or set(data) - {"track_number"} != {*_TEXT_FIELDS, "duration"}:
        raise ValueError("invalid playback fields")
    result = {}
    for key in _TEXT_FIELDS:
        value = data[key]
        if not isinstance(value, str) or len(value) > 1024 or "\x00" in value:
            raise ValueError(f"invalid {key}")
        result[key] = value.strip()
    source, external = result["source"], result["external_id"]
    if source and source not in _IDS:
        raise ValueError("unknown playback source")
    if external and (not source or not re.fullmatch(_IDS[source], external)):
        raise ValueError("invalid source ID")
    duration = data["duration"]
    if (type(duration) not in (int, float) or not 0 <= duration <= 31_536_000
            or not math.isfinite(duration)):
        raise ValueError("invalid duration")
    result["duration"] = float(duration)
    if "track_number" in data:
        number = data["track_number"]
        if (source != "spotify" or external or not is_spotify_app(result["app"])
                or type(number) is not int or not 0 <= number <= 2**32 - 1):
            raise ValueError("invalid native Spotify track number")
        result["track_number"] = number
    return result


def playback_request(snap: Snapshot, identity=None) -> dict:
    source = identity.source if identity else ""
    external = identity.external_id if identity else ""
    if not source and is_spotify_app(snap.app) and not snap.session_ambiguous:
        source = "spotify"
    request = dict(source=source, external_id=external, app=snap.app,
                   artist=snap.artist, title=snap.title, album=snap.album, duration=snap.duration)
    if source == "spotify" and not external and is_spotify_app(snap.app):
        request["track_number"] = snap.track_number
        if snap.library_pending:
            request["duration"] = 0
    return normalize_request(request)


def _digest(*parts) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _text(value: str) -> str:
    return " ".join(value.casefold().split())


def spotify_metadata_key(request: dict) -> str | None:
    """Group native Spotify observations for matching, including pre-track-number rows."""
    if (request["source"] != "spotify" or request["external_id"]
            or not is_spotify_app(request["app"]) or not request["artist"] or not request["title"]):
        return None
    return _digest("spotify-metadata-v1", _text(request["artist"]), _text(request["title"]),
                   _text(request["album"]))


def match_spotify_observation(request: dict, candidates) -> tuple[str | None, bool]:
    """Only one compatible stored edition may supply a playback correction."""
    group = spotify_metadata_key(request)
    if group is None or request["duration"] <= 0:
        return None, False
    number = request.get("track_number", 0)
    match = None
    for key, saved in candidates:
        if (spotify_metadata_key(saved) != group or saved["duration"] <= 0
                or abs(saved["duration"] - request["duration"]) > SPOTIFY_DURATION_TOLERANCE_S
                or (number and saved.get("track_number") and number != saved["track_number"])):
            continue
        if match is not None and key != match:
            return None, True
        match = key
    return match, False


def source_track_key(request: dict) -> str | None:
    """A durable offset needs either a verified item ID or sufficient source evidence."""
    source = request["source"]
    if not source:
        return None
    if request["external_id"]:
        return _digest("item-v1", source, request["external_id"])
    if not request["artist"] or not request["title"] or request["duration"] <= 0:
        return None
    seed = ("provisional-v1", source, _text(request["app"]), _text(request["artist"]),
            _text(request["title"]), _text(request["album"]), round(request["duration"], 3))
    if request.get("track_number"):
        return _digest(*seed, request["track_number"])
    return _digest(*seed)


def can_bind_player_cover(request: dict) -> bool:
    """A browser thumbnail needs an item ID. Native Spotify uses a confirmed edition."""
    return bool(request["external_id"] or (
        "track_number" in request and request["duration"] > 0 and spotify_metadata_key(request)))


def recording_key(request: dict) -> str:
    """Reuse a compatible recording across services; retain edition and timeline evidence."""
    snap = Snapshot(app=request["app"], artist=request["artist"], title=request["title"],
                    album=request["album"], duration=request["duration"])
    artist, title = snap.norm_artist_title()
    if not artist or not title or snap.duration <= 0:
        return _digest("incomplete-v1", *(request[key] for key in _TEXT_FIELDS), snap.duration)
    # Display/title cleanup can discard "(2011 Remaster)" or a named live take.
    # Two editions may have the same duration and the same broad version tag.
    labels = re.findall(r"\(([^()]*)\)|\[([^\[\]]*)\]", snap.title)
    editions = sorted(_text(a or b) for a, b in labels if version_qualifiers(a or b))
    return _digest("recording-v1", _text(artist), _text(title), _text(snap.album),
                   sorted(version_qualifiers(snap.title)), editions, int(snap.duration))
