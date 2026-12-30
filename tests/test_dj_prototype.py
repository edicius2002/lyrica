from dataclasses import replace
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

from lyrica import dj, dj_card, dj_catalog, dj_demo
from lyrica.browser_source import BrowserIdentity, Recognition
from lyrica.sessions import Snapshot

VIDEO = "j6QqIbRPQ34"
SET = Snapshot(app="Chrome.UserData.Profile3", artist="Boiler Room",
               title="Marlon Hoffstadt B2B Malugi | Boiler Room London: Club Heart Broken",
               duration=5005.121, ok=True, playing=True, position=3864)


def test_boiler_room_boundaries_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: 1 / 0)
    assert dj_catalog.local_id(SET) == VIDEO
    for change in (dict(title="Another"), dict(artist="Other"), dict(duration=5000)):
        assert not dj_catalog.local_id(replace(SET, **change))
    songs = dj.load(VIDEO, SET.title, SET.duration)
    for t, name in [(3859.8, "Move My Body"), (3864, "Reparations"), (4150, "Here We Go")]:
        active = next(s for s in songs if s.start <= t < s.end)
        assert active.title.startswith(name)
        if name == "Reparations":
            assert active.artist == "Yak"
            assert active.position(t) == 4
            assert dj_card.clock(t) == "1:04:24"


def test_public_timestamps_are_bound_to_duration_and_expire(monkeypatch):
    page = """<script type="application/ld+json">{"duration":"PT1H23M26S"}</script>
    <li class="row tl-row" data-start="3860" data-verified="1" data-identified="1">
    <a data-share-at="3860" data-share-name="Yak – Reparations"></a></li>
    <a data-share-at="3910" data-share-name="Other – Lost"></a>
    <li class="row tl-row" data-start="4350" data-verified="0" data-identified="1">
    <a data-share-at="4350" data-share-name="Other – Fake"></a></li>"""
    assert not dj_catalog._parse_page(page, 900)
    songs = dj.parse(dj_catalog._parse_page(page, 5005), 5005)
    assert len(songs) == 2 and songs[0].title == "Reparations"
    assert songs[0].end == 4040 and not songs[1].title
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "0")
    monkeypatch.setattr(dj_catalog, "_public", lambda *_: 1 / 0)
    assert dj_catalog.public(VIDEO, 5005) == ("", "", "")


def test_demo_expands_for_words_then_returns_to_player(overlay, monkeypatch):
    from lyrica import app

    o = overlay
    now = 30
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(o.root, "after", lambda *_: None)
    monkeypatch.setattr(o.reader, "snapshot", Snapshot())
    monkeypatch.setattr(o, "_library", None)
    monkeypatch.setattr(o, "_demo", dj_demo.Demo(now))
    monkeypatch.setattr(o, "_start_artwork", lambda *_: None)
    monkeypatch.setattr(app, "fetch_for_candidates", lambda *_: None)

    def step(t):
        nonlocal now
        now = 30 + t
        o._tick()
        o.root.update()

    step(0)
    step(1)
    assert o._compact and o.track_key == "demo/search"
    step(3.3)
    step(7)
    assert o._card_text == ("Reparations", "Yak")
    assert o.canvas.itemcget(o._dj_header.status, "text") == "From tracklist"
    assert "1:04:24" in o.canvas.itemcget(o._dj_header.context, "text")
    assert o.height == o._thumb_size + o._card_y * 2
    step(9.5)
    assert o._compact and not o.lyrics
    assert o._card_text == ("First Light", "Vera Sur")
    assert "Audio confirmed" in o.canvas.itemcget(o._dj_header.status, "text")
    step(11.1)
    step(12)
    step(13)
    assert not o._compact and o.lyrics.synced and o.line_index == 1
    assert o.canvas.bbox(o._title_item)[2] < o.canvas.bbox(o._dj_header.status)[0]
    step(23)
    assert o._demo is None and not o._shown.mix
    assert o.canvas.itemcget(o._dj_header.status, "state") == "hidden"


def test_known_set_fallback_is_display_only_and_audio_can_override(overlay, monkeypatch):
    o = overlay
    monkeypatch.setattr(o, "_dj", dj.Player())
    monkeypatch.setattr(o, "_browser_source", None)
    monkeypatch.setattr(o, "_library_sample", None)
    snap = replace(SET, updated_at=datetime.now(UTC))
    assert o._video_for_mix(snap, display=True) == VIDEO
    assert not o._video_for_mix(snap)
    assert not o._video_for_mix(replace(snap, session_ambiguous=True), display=True)
    hit = Recognition("Yak", "Reparations", 3850, 8)
    ident = BrowserIdentity("youtube", VIDEO, recognition=hit)
    monkeypatch.setattr(o, "_browser_source", SimpleNamespace(identity_for=lambda _: ident))
    # Player.close() leaves in-flight calls running. Keep this lookup from
    # reaching the following test's provider after the patch is restored.
    queried = Event()
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: queried.set())
    monkeypatch.setattr(dj.artwork, "dj_reference", lambda *_: None)
    try:
        assert o._video_for_mix(replace(snap)) == VIDEO
        live = o._dj.observe(VIDEO, snap.title, snap.duration, 3864, recognition=o._dj_recognition)
        assert live.confirmed and live.song.position(3864) == 22
        assert queried.wait(3)
    finally:
        o._dj.close()
