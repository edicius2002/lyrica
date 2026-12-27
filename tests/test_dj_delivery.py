"""DJ playback against blocked fake providers and a delayed private library."""

from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
import requests

from lyrica import dj, dj_cache, dj_catalog, youtube

TRACKS = "0:00 A - First\n4:00 B - Second\n8:00 C - Third"
MERGED = "0:00 A - Different\n2:00 D - Next\n4:00 B - Second\n8:00 C - Third"
VIDEO = "abcdefghijk"


def wait_for(read):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        value = read()
        if value:
            return value
        sleep(.005)
    pytest.fail("DJ result did not arrive")


def close_player(player):
    # In production close() cancels queued work without blocking the UI. Let
    # in-flight lookups finish before pytest restores the real providers.
    player.close()

    def idle():
        for workers in (player.workers, player.listings, player._sharing):
            with workers._lock:
                if workers._active:
                    return False
        return True

    wait_for(idle)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "1")
    monkeypatch.setenv("LYRICA_DJ_ARCHIVES", "0")
    monkeypatch.setenv("LYRICA_DJ_SHARED_CACHE", "1")
    monkeypatch.setattr(requests.Session, "request", lambda *_a, **_kw: pytest.fail("network"))
    monkeypatch.setattr(youtube, "api_key", lambda: "")
    monkeypatch.setattr(youtube, "metadata_for", lambda _: ("", "DJ set"))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)


@pytest.mark.parametrize(("slow", "early", "at_two_minutes"), [
    ("_public", TRACKS, "Next"),
    ("_additional", TRACKS, "First"),
    ("_additional", TRACKS.replace("4:00", "2:00 ID - ID\n4:00"), "Next"),
])
def test_first_reliable_list_is_visible_while_the_other_is_blocked(
        monkeypatch, slow, early, at_two_minutes):
    release = Event()
    writes = []

    def blocked(*_):
        release.wait(10)
        return MERGED

    def shared(body, write):
        if write:
            writes.append(body)
        return 404, {}

    for source in ("_public", "_additional"):
        monkeypatch.setattr(dj_catalog, source, blocked if source == slow else lambda *_: early)
    player = dj.Player(SimpleNamespace(dj_listing=shared))
    try:
        def observe(at=30):
            return player.observe(VIDEO, "DJ set", 1800, at)

        wait_for(lambda: observe().song.title == "First")
        first = observe()
        assert not writes and not player.slots
        release.set()
        wait_for(lambda: (observe(), player.slots)[1])
        assert observe() is first
        # The secondary list can fill a gap but cannot split a primary credit.
        assert observe(121).song.title == at_two_minutes
        assert observe(241).song.title == "Second"
        rows = wait_for(lambda: writes)[0]["rows"]
        assert [row[3] for row in rows if row[0] <= 121 < row[1]] == [at_two_minutes]
    finally:
        release.set()
        close_player(player)


def test_archive_preview_keeps_artist_order_until_other_lists_finish(monkeypatch):
    release = Event()
    monkeypatch.setenv("LYRICA_DJ_ARCHIVES", "1")
    archive = [(0, "One - zwilling."), (90, "Two - KACHU2k"), (180, "Three - Absrismusic")]
    monkeypatch.setattr(dj_catalog.dj_archives, "lookup", lambda *_: archive)
    monkeypatch.setattr(dj_catalog, "_additional", lambda *_: "")

    def blocked(*_):
        release.wait(10)
        return ""

    monkeypatch.setattr(dj_catalog, "_public", blocked)
    player = dj.Player()
    try:
        def observe():
            return player.observe("-Lpk02lBkSw", "DJ set", 1800, 30)

        wait_for(lambda: observe().song.title == "One")
        assert not player.slots
        release.set()
        wait_for(lambda: (observe(), player.slots)[1])
        assert player.slots[0].song.title == "One"
    finally:
        release.set()
        close_player(player)


def test_five_changes_keep_only_the_newest_waiting_share(monkeypatch):
    started, release = Event(), Event()
    writes, threads = [], []
    videos = [str(i) * 11 for i in range(6)]
    monkeypatch.setattr(youtube, "metadata_for", lambda _: (TRACKS, "DJ set"))

    def library(body, write):
        threads.append(get_ident())
        if write:
            writes.append(body["video"])
            started.set()
            release.wait(10)
        return 404, {}

    player = dj.Player(SimpleNamespace(dj_listing=library))
    try:
        for video in videos:
            wait_for(lambda v=video: player.observe(v, "DJ set", 1800, 30).song.title == "First")
            assert started.wait(2)
            assert dj_cache.read(dict(video=video, seconds=1800, profile="public"), None)
        assert writes == videos[:1]
        release.set()
        wait_for(lambda: len(writes) >= 2)
        assert writes == [videos[0], videos[-1]]
        assert get_ident() not in threads
    finally:
        release.set()
        close_player(player)


def test_new_chapters_cancel_preview_and_discard_late_share(monkeypatch):
    release = Event()
    writes = []

    def additional(*_):
        release.wait(10)
        return MERGED

    monkeypatch.setattr(dj_catalog, "_public", lambda *_: TRACKS)
    monkeypatch.setattr(dj_catalog, "_additional", additional)
    monkeypatch.setattr(dj_cache, "save", lambda *_a, **_kw: writes.append(True))
    player = dj.Player()
    try:
        def observe(chapters=""):
            return player.observe(VIDEO, "DJ set", 1800, 30, chapters)

        wait_for(lambda: observe().song.title == "First")
        local = TRACKS.replace("First", "Native")
        wait_for(lambda: observe(local).song.title == "Native")
        release.set()

        def idle():
            with player.listings._lock:
                return not player.listings._active

        wait_for(idle)
        assert observe(local).song.title == "Native"
        assert not writes
    finally:
        release.set()
        close_player(player)
