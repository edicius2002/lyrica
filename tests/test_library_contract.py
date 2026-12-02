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
])
def test_invalid_playback_fields(change):
    base = playback_request(Snapshot())
    with pytest.raises(ValueError):
        normalize_request(base | change)
