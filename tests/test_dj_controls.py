from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from lyrica import artwork, config, dj, dj_catalog
from lyrica.browser_source import Recognition
from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot

VIDEO = "abcdefghijk"


def test_adjust_and_reopen_local_set_with_repeated_credits(overlay, monkeypatch, tmp_path):
    from lyrica import app

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    o = overlay
    monkeypatch.setattr(o.root, "after", lambda *_: None)
    monkeypatch.setattr(o, "_library", SimpleNamespace(updates=lambda: ()))
    monkeypatch.setattr(o, "_browser_source", None)
    monkeypatch.setattr(o, "_library_sample", None)
    monkeypatch.setattr(o, "_dj", dj.Player())
    monkeypatch.setattr(artwork, "available", lambda: False)
    song = Lyrics(synced=True, lines=[(0, "verse"), (10, "chorus")])
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: song)
    snap = Snapshot(ok=True, playing=True, app="Chrome.UserData.Profile3",
                    title="Marlon Hoffstadt B2B Malugi | Boiler Room London: Club Heart Broken",
                    artist="Boiler Room", duration=5005.121, position=3864,
                    updated_at=datetime.now(UTC))
    monkeypatch.setattr(o.reader, "snapshot", snap)
    now = 10
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now))
    video = dj_catalog.local_id(snap)
    listing = "0:00 ID - ID\n1:04:20 Yak - Reparations\n1:09:10 Yak - Reparations"

    def draw():
        nonlocal now
        for _ in range(6):
            o._tick()
            now += .5
            o.root.update()

    def adjust(seconds):
        o._nudge(seconds)
        draw()

    try:
        assert o._dj.import_text(video, snap.duration, listing)
        draw()
        first = o.track_key
        header = o._dj_header
        assert o.canvas.itemcget(header.delay, "text") == "0.00 s"
        assert o.canvas.coords(header.context)[1] == o.canvas.coords(header.delay)[1]
        assert o.canvas.bbox(header.context)[2] < o.canvas.bbox(header.delay)[0]
        assert not any(o.canvas.type(item) == "oval" for item in o.canvas.find_withtag("dj"))
        adjust(.25)
        adjust(.25)
        assert o.offset == .5 and config.saved_offset(first) == .5
        assert o.canvas.itemcget(o._dj_header.delay, "text") == "+0.50 s"
        assert o.canvas.bbox(o._dj_header.status)[3] < o.canvas.bbox(o._dj_header.delay)[1]
        o.reader.snapshot = replace(snap, position=4155)
        draw()
        assert o.track_key != first and o.offset == 0
        adjust(-60.25)
        assert o.offset == -60.25
        assert o.canvas.itemcget(header.delay, "text") == "-60.25 s"
        o._dj.close()
        o._dj = dj.Player()
        assert o._dj.import_text(video, snap.duration, listing)
        o.reader.snapshot = snap
        draw()
        assert o.offset == .5
        o.reader.snapshot = replace(snap, position=4155)
        draw()
        assert o.offset == -60.25
        adjust(60.25)
        assert o.offset == 0 and config.saved_offset(first) == .5
        o.reader.snapshot = replace(snap, position=0)
        draw()
        assert o.canvas.itemcget(o._dj_header.delay, "state") == "hidden"
        o._nudge(.25)
        assert o.offset == 0
    finally:
        o._dj.close()


def test_audio_detection_follows_listed_appearance_and_clock_jitter(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    p = dj.Player()
    try:
        assert p.import_text(VIDEO, 1800, "01:00 A - First\n3:00 A - First")
        audio = Recognition("A", "First", 86, 12)
        slot = p.observe(VIDEO, "Club", 1800, 100, recognition=audio)
        assert slot.confirmed and slot.key == p.slots[1].key
        config.save_offset(1.5, slot.key)
        assert config.saved_offset(p.slots[2].key) == 0
        independent = dj.Segment(420, 600, "B", "Moon")
        config.save_offset(-1.25, independent.key(VIDEO))
        shifted = replace(independent, start=419.77)
        assert config.saved_offset(dj.remembered_key(VIDEO, shifted)) == -1.25
        assert config.saved_offset(dj.remembered_key("01234567890", shifted)) == 0
        later = replace(independent, start=810)
        assert config.saved_offset(dj.remembered_key(VIDEO, later)) == 0
    finally:
        p.close()


def test_exact_dj_art_rejects_wrong_credits_edits_and_unsafe_hosts():
    url = "https://cdn-images.dzcdn.net/images/cover/" + "a" * 32 + "/500x500-0.jpg"
    row = {"artist": {"name": "Alice DJ"}, "title": "Better Off Alone",
           "album": {"title": "Better Off Alone", "cover_big": url}}
    select = artwork._dj_album
    assert select([row], "Alice Deejay", "Better Off Alone") == url
    assert select([row], "Alice Deejay", "Better Off Alone (Remix)") is None
    assert select([row], "Other", "Better Off Alone") is None
    row["album"]["cover_big"] = "https://example.org/cover.jpg"
    assert select([row], "Alice DJ", "Better Off Alone") is None


@pytest.mark.parametrize("title", ["Coastal sounds", "North B2B West", "En la playa"])
def test_unseen_set_from_music_chapters_without_catalog(title, monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj_catalog, "_SETS", {})
    monkeypatch.setattr(dj_catalog, "public", lambda *_: pytest.fail("unexpected lookup"))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: pytest.fail("unneeded lookup"))
    text = "▶ 0:00 A - North\n02. [4:10] B - South\n10:15 C - Sun\n15:00 D - Moon"
    assert len(dj.load(VIDEO, title, 1200, text)) == 4
    for rejected in ["Mix tutorial", "DJ podcast", "B2B interview", "Gaming festival gameplay"]:
        assert not dj.load(VIDEO, rejected, 1200, text)
    assert not dj.load(VIDEO, "Holiday", 1200, "0:00 A - One\n0:01 B - Two\n0:05 C - Three")


@pytest.mark.parametrize("browser", ["chrome.exe", "Brave"])
def test_set_art_preloads_while_first_cover_is_blocked_and_hides_unsynced_delay(
        overlay, monkeypatch, tmp_path, browser):
    from threading import Event
    from time import monotonic, sleep

    from test_artwork import encoded

    from lyrica.browser_source import BrowserIdentity

    o = overlay
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(o.root, "after", lambda *_: None)
    monkeypatch.setattr(o, "_library", SimpleNamespace(updates=lambda: ()))
    monkeypatch.setattr(o, "_library_sample", None)
    monkeypatch.setattr(o, "_browser_source", SimpleNamespace(
        identity_for=lambda _: BrowserIdentity("youtube", VIDEO)))
    monkeypatch.setattr(o, "_dj", dj.Player())
    snap = Snapshot(ok=True, playing=True, app=browser, title="Club session",
                    duration=1500, position=50, updated_at=datetime.now(UTC))
    monkeypatch.setattr(o.reader, "snapshot", snap)
    slow, release, upcoming = Event(), Event(), Event()
    red, blue = encoded(96, 96), encoded(96, 96, (20, 40, 220))
    calls = []

    def cover(artist, title, *args, **kwargs):
        calls.append(title)
        if title == "First":
            slow.set()
            release.wait(5)
            return red
        if title == "Second":
            upcoming.set()
            return blue
        return None

    monkeypatch.setattr(artwork, "dj_cover", cover)
    try:
        assert o._dj.import_text(VIDEO, 1500, "0:00 A - First\n5:00 B - Second\n10:00 C - Third")
        first, second, third = o._dj.slots
        first.ready = second.ready = third.ready = True
        second.lyrics = Lyrics(plain="words", synced=False)
        third.lyrics = Lyrics(instrumental=True)
        config.save_offset(1.5, first.key)
        o._tick()
        assert slow.wait(1)
        o._nudge(.25)
        assert config.saved_offset(first.key) == 1.5
        assert o.canvas.itemcget(o._dj_header.delay, "state") == "hidden"
        assert upcoming.wait(1)
        deadline = monotonic() + 2
        while monotonic() < deadline and not o._dj.cover_for(second):
            o._tick()
            sleep(.01)
        o.reader.snapshot = replace(snap, position=301)
        o._tick()
        assert o._shown.cover == blue and o._thumb_photo is not None
        assert o._dj_header.cover is None  # prepared art is already opaque
        assert calls.count("Second") == 1
        release.set()
        o._nudge(-.25)
        assert config.saved_offset(second.key) == 0
        assert o.canvas.itemcget(o._dj_header.delay, "state") == "hidden"
        deadline = monotonic() + 3
        while monotonic() < deadline and not o._dj.cover_for(first):
            sleep(.01)
            o._tick()
        assert o._dj.cover_for(first).data == red
        assert o._shown.cover == blue
        o.reader.snapshot = snap
        o._tick()
        assert o._shown.cover == red
        o.reader.snapshot = replace(snap, position=651)
        o._tick()
        o._nudge(.25)
        assert config.saved_offset(third.key) == 0
        assert o._thumb_photo is None
        assert o.canvas.itemcget(o._dj_header.delay, "state") == "hidden"
        third.lyrics = Lyrics(synced=True, lines=[(0, "voice")])
        o._tick()
        assert o.canvas.itemcget(o._dj_header.delay, "state") == "normal"
    finally:
        release.set()
        o._dj.close()


def test_dj_cover_uses_local_fallback_before_network(monkeypatch, tmp_path):
    from test_artwork import encoded

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    data = encoded(120, 120)
    artwork._digest("dj-deezer", "guest", "track").write_bytes(data)
    monkeypatch.setattr(artwork, "best_cover_for_candidates",
                        lambda *_a, **_k: pytest.fail("network before cached sleeve"))
    assert artwork.dj_cover("Guest", "Track", []) == data


def test_dj_cover_checks_both_artists_and_retries_old_misses(monkeypatch, tmp_path):
    from test_artwork import encoded

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    artist, title = "North & South", "Track (Original Mix)"
    url = "https://cdn-images.dzcdn.net/images/cover/" + "a" * 32 + "/500.jpg"
    row = {"id": 42, "artist": {"name": "North"}, "title": title, "duration": 310,
           "album": {"title": "Track", "cover_big": url}}
    detail = {"id": 42, "contributors": [{"name": "North"}, {"name": "South"}]}
    image = encoded(100, 100)
    reply = SimpleNamespace(raise_for_status=lambda: None, json=lambda: detail)
    monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **k: None)
    monkeypatch.setattr(artwork, "_dj_search", lambda *a: [row])
    cover = SimpleNamespace(status_code=200, content=image)
    monkeypatch.setattr(artwork.requests, "get", lambda addr, **kw: cover if addr == url else reply)
    artwork._digest("dj-deezer-miss-v2", artist.lower(), title.lower()).write_bytes(b"")
    assert artwork.dj_cover(artist, title, []) == image
    assert artwork.dj_reference(artist, title) == (310, "Track")
    assert artwork.dj_cover("North & Stranger", title, []) is None
    assert artwork.dj_cover(artist, "Track (Other Remix)", []) is None


def test_remix_and_guest_sleeves_require_matching_credits(monkeypatch):
    url = "https://cdn-images.dzcdn.net/images/cover/" + "b" * 32 + "/500x500-0.jpg"
    remix = {"title": "North (DJ Guest Remix)", "artist": {"name": "Other"},
             "album": {"title": "North", "cover_big": url}}
    assert artwork._dj_album([remix], "DJ Guest", "North") == url
    assert artwork._dj_album([remix], "Guest", "North") is None
    track = {"id": 42, "title": "Song", "artist": {"name": "Artist"},
             "album": {"title": "Song", "cover_big": url}}
    detail = {"id": 42, "contributors": [{"name": "Artist"}, {"name": "Guest"}]}
    reply = SimpleNamespace(raise_for_status=lambda: None, json=lambda: detail)
    monkeypatch.setattr(artwork.requests, "get", lambda *args, **kwargs: reply)
    assert artwork._featured_sleeve([track], "Artist feat. Guest", "Song") == url
    assert artwork._featured_sleeve([track], "Artist feat. Stranger", "Song") is None
    detail["id"] = 99
    assert artwork._featured_sleeve([track], "Artist ft. Guest", "Song") is None


def test_no_delay_for_ordinary_track_without_timed_lyrics(overlay, monkeypatch):
    from lyrica import app

    snap = Snapshot(ok=True, title="Track", artist="Artist", playing=True)
    track = app.Track(snapshot=snap, offset=.75, lyrics_state=app.LYRICS_ABSENT)
    monkeypatch.setattr(overlay, "_shown", track)
    monkeypatch.setattr(overlay, "_loading", track)
    monkeypatch.setattr(overlay, "_library", None)
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    monkeypatch.setattr(config, "save_offset", lambda *_: pytest.fail("unexpected write"))
    overlay.offset = .75
    overlay._nudge(.25)
    assert overlay.offset == .75
    assert "+0.75" not in overlay._card_for(snap)[0]
