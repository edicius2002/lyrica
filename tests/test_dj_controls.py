from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from lyrica import artwork, config, dj, dj_catalog
from lyrica.browser_source import Recognition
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
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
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
        for _ in range(3):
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
        adjust(-.25)
        assert o.offset == -.25
        assert o.canvas.itemcget(header.delay, "text") == "-0.25 s"
        o._dj.close()
        o._dj = dj.Player()
        assert o._dj.import_text(video, snap.duration, listing)
        o.reader.snapshot = snap
        draw()
        assert o.offset == .5
        o.reader.snapshot = replace(snap, position=4155)
        draw()
        assert o.offset == -.25
        adjust(.25)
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
    monkeypatch.setattr(dj.youtube, "description_for", lambda _: pytest.fail("unneeded lookup"))
    text = "▶ 0:00 A - North\n02. [4:10] B - South\n10:15 C - Sun\n15:00 D - Moon"
    assert len(dj.load(VIDEO, title, 1200, text)) == 4
    for rejected in ["Mix tutorial", "DJ podcast", "B2B interview", "Gaming festival gameplay"]:
        assert not dj.load(VIDEO, rejected, 1200, text)
    assert not dj.load(VIDEO, "Holiday", 1200, "0:00 A - One\n0:01 B - Two\n0:05 C - Three")
