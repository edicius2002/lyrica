from dataclasses import replace
from types import SimpleNamespace

import pytest

from lyrica.library.contract import (
    normalize_request,
    playback_request,
    recording_key,
    source_track_key,
)
from lyrica.sessions.base import Snapshot


def test_sources_share_a_recording_but_keep_separate_offsets():
    snap = Snapshot(app="Chrome.UserData.Profile3", artist="Artist",
                    title="Artist - Song (Official Video)", duration=120.2)
    youtube = playback_request(snap, SimpleNamespace(source="youtube", external_id="Abcdefghijk"))
    music = dict(youtube, source="youtube_music")
    second = dict(youtube, external_id="Other012345")
    spotify = playback_request(replace(snap, app="Spotify.exe", title="Song"))
    assert len({recording_key(r) for r in (youtube, music, second, spotify)}) == 1
    assert len({source_track_key(r) for r in (youtube, music, second, spotify)}) == 4
    assert source_track_key(dict(youtube, artist="", duration=0)) == source_track_key(youtube)
    assert source_track_key(playback_request(snap)) is None
    assert source_track_key(dict(spotify, duration=0)) is None
    assert recording_key(dict(spotify, title="Song (2011 Remaster)")) != recording_key(
        dict(spotify, title="Song (2020 Remaster)"))


@pytest.mark.parametrize("change", [
    {"source": "youtube", "external_id": "https://example.org"},
    {"source": "unknown"}, {"duration": float("nan")}, {"duration": True}, {"token": "x"},
    {"track_number": 3}, {"source": "spotify", "app": "Spotify", "track_number": True},
    {"source": "spotify", "app": "Spotify.exe", "track_number": -1},
])
def test_invalid_playback_fields(change):
    base = playback_request(Snapshot())
    with pytest.raises(ValueError):
        normalize_request(base | change)


def test_native_spotify_matches_a_unique_edition_across_a_second_boundary():
    from lyrica.library.contract import match_spotify_observation

    req = playback_request(Snapshot(app="Spotify.exe", artist="MF DOOM", album="Operation",
                                    title="Doomsday", duration=298.001))
    saved = dict(req, duration=297.999)
    assert match_spotify_observation(req, [("saved", saved)]) == ("saved", False)
    assert match_spotify_observation(req, [("a", saved), ("b", req)]) == (None, True)
    assert match_spotify_observation(req, [("live", dict(saved, album="Live"))]) == (None, False)
    assert match_spotify_observation(
        dict(req, track_number=2), [("another", dict(saved, track_number=3))]) == (None, False)
    assert match_spotify_observation(req, [("short", dict(saved, duration=185))]) == (None, False)


def test_track_numbers_disambiguate_identical_metadata_without_changing_legacy_ids():
    req = playback_request(Snapshot(app="Spotify.exe", artist="Singer", title="Intro",
                                    album="Collection", duration=90))
    legacy = {k: v for k, v in req.items() if k != "track_number"}
    assert normalize_request(legacy) == legacy
    assert req["track_number"] == 0 and source_track_key(req) == source_track_key(legacy)
    numbers = {source_track_key(dict(req, track_number=n)) for n in (2, 8)}
    assert len(numbers) == 2
