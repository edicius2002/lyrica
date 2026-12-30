from dataclasses import replace
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import pytest

from lyrica import dj
from lyrica.browser_source import BrowserIdentity
from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot


@pytest.mark.parametrize("browser", ["Brave", "msedge.exe", "com.brave.Browser",
                                     "org.mozilla.firefox", "com.apple.Safari"])
def test_browser_set_without_video_has_clock_but_no_identity(overlay, monkeypatch, browser):
    from lyrica import app

    monkeypatch.setattr(app.artwork, "available", lambda: False)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    monkeypatch.setattr(overlay, "_library", None)
    monkeypatch.setattr(overlay, "_browser_source", None)
    snap = Snapshot(ok=True, playing=True, app=browser, artist="Kobosil",
                    title="KOBOSIL - EMOTIONAL SCHRANZ SET (live @ HIVE Festival 2026)",
                    duration=5010.681, position=1232, updated_at=datetime.now(UTC))
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    overlay._tick()
    slot = overlay._shown.mix
    assert slot and slot.status == "DJ set · No video ID"
    assert not overlay._dj.video_id and not overlay._video_for_mix(snap)
    assert "20:32" in overlay.canvas.itemcget(overlay._dj_header.context, "text")
    overlay.reader.snapshot = replace(snap, position=1300)
    overlay._tick()
    assert overlay._shown.mix is slot
    for change in (dict(duration=120), dict(session_ambiguous=True), dict(app="Spotify.exe"),
                   dict(title="A podcast about DJ sets")):
        assert overlay._observe_mix(replace(snap, **change)) is None


@pytest.mark.parametrize("browser", ["chrome.exe", "Brave", "com.brave.Browser"])
def test_set_card_survives_missing_browser_samples(overlay, monkeypatch, tmp_path, browser):
    from lyrica import app

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(app.artwork, "available", lambda: False)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    monkeypatch.setattr(overlay, "_library", None)
    monkeypatch.setattr(overlay, "_library_sample", None)
    monkeypatch.setattr(overlay, "_dj", dj.Player())
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    normal = []
    monkeypatch.setattr(overlay, "_observe_source_track", normal.append)
    video = BrowserIdentity("youtube", "abcdefghijk")
    monkeypatch.setattr(overlay, "_browser_source", SimpleNamespace(
        identity_for=lambda _: identity, label_for=lambda _: "YouTube"))
    snap = Snapshot(ok=True, playing=True, app=browser, title="Sunset",
                    duration=1800, position=150, observation_id="one", updated_at=datetime.now(UTC))
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    try:
        assert overlay._dj.import_text(video.external_id, 1800, "0:00 A - First")
        for identity in (video, None, BrowserIdentity("youtube"), video):
            overlay.reader.snapshot = replace(snap)
            overlay._tick()
            assert not normal
            assert overlay._shown.mix and overlay._shown.mix.song.title == "First"
            assert overlay._dj_header.slot is overlay._shown.mix
            if identity != video:
                assert not overlay._video_for_mix(overlay.reader.snapshot)
        identity = None
        overlay.reader.snapshot = replace(snap, observation_id="two")
        overlay._tick()
        assert normal == [overlay.reader.snapshot]
    finally:
        overlay._dj.close()


def test_description_tag_can_arrive_late_and_disappear(overlay, monkeypatch, tmp_path):
    from lyrica import app

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(app.artwork, "available", lambda: False)
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))
    monkeypatch.setattr(overlay, "_dj", dj.Player())
    monkeypatch.setattr(overlay, "_library_sample", None)
    monkeypatch.setattr(overlay, "_browser_source",
                        SimpleNamespace(identity_for=lambda _: identity))
    snap = Snapshot(ok=True, playing=True, app="chrome.exe", title="Sunset", duration=900)
    try:
        identity = BrowserIdentity("youtube", "abcdefghijk")
        assert overlay._observe_mix(snap) is None
        identity = replace(identity, dj_set=True)
        slot = overlay._observe_mix(replace(snap))
        assert slot is not None
        identity = replace(identity, dj_set=False)
        assert overlay._observe_mix(replace(snap)) is slot
        identity = replace(identity, external_id="abcdefghij0")
        assert overlay._observe_mix(replace(snap)) is None
        monkeypatch.setattr(overlay.reader, "snapshot", replace(snap))
        overlay._toggle_mix_tag()
        assert overlay._observe_mix(overlay.reader.snapshot)
        overlay._toggle_mix_tag()
        assert overlay._observe_mix(overlay.reader.snapshot) is None
    finally:
        overlay._dj.close()


def test_dj_playback_uses_real_transport_and_local_per_appearance_offsets(
        overlay, monkeypatch, tmp_path):
    from lyrica import app as a

    monkeypatch.setattr(a.artwork, "available", lambda: False)
    video = "abcdefghijk"
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    monkeypatch.setattr(overlay, "_library", SimpleNamespace(updates=lambda: ()))
    monkeypatch.setattr(overlay, "_browser_source", SimpleNamespace(
        identity_for=lambda _: BrowserIdentity("youtube", video), label_for=lambda _: "YouTube"))
    snap = Snapshot(ok=True, playing=True, app="chrome.exe", title="Pop DJ mix", duration=900,
                    position=610, updated_at=datetime.now(UTC))
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    monkeypatch.setattr(overlay, "_dj", dj.Player())
    monkeypatch.setattr(overlay, "_library_sample", None)
    monkeypatch.setattr(overlay.root, "clipboard_get", lambda: (
        "0:00 A - Intro song\n10:00 B - Repeat\n11:00 B - Repeat\n"))
    song = Lyrics(synced=True, lines=[(0, "hello"), (10, "verse"), (90, "out")])
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: song)
    seek = []
    asked = Event()

    def request(t, s):
        seek.append((t, s))
        asked.set()
        return True

    monkeypatch.setattr(overlay.reader, "seek", request)
    now = 20
    monkeypatch.setattr(a, "time", SimpleNamespace(monotonic=lambda: now))
    try:
        overlay._paste_mix()
        for _ in range(100):
            overlay._tick()
            if overlay.lyrics is song:
                break
            now += .5
            overlay.root.update()
        assert overlay.line_index == 1 and overlay._card_text[0] == "Repeat"
        y = overlay._views[1].y + 1
        overlay._seek_to_line_at(y)
        assert asked.wait(2)
        assert seek == [(610, snap)]
        overlay._nudge(.25)
        assert overlay.offset == .25
        first = overlay.track_key
        overlay.reader.snapshot = replace(snap, position=664)
        for _ in range(6):
            now += 1
            overlay._tick()
        assert overlay.track_key != first and overlay.offset == 0
        assert overlay.line_index == 0
    finally:
        overlay._dj.close()



def test_live_card_replaces_video_without_chapters(overlay, monkeypatch, tmp_path):
    from lyrica import app as a
    from lyrica.browser_source import Recognition

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    monkeypatch.setattr(overlay, "_library", SimpleNamespace(updates=lambda: ()))
    monkeypatch.setattr(a.artwork, "available", lambda: False)
    reading = Recognition("Alice Deejay", "Better Off Alone", 4870, 32)
    identity = BrowserIdentity("youtube", "mzbqVEe-Hk8", recognition=reading)
    monkeypatch.setattr(overlay, "_browser_source", SimpleNamespace(
        identity_for=lambda _: identity, label_for=lambda _: "YouTube"))
    snap = Snapshot(ok=True, playing=True, app="Chrome.UserData.Profile3",
                    title="MCR-T at Hungry4 Lisbon 2026", artist="Hungry4",
                    duration=7326, position=4882, updated_at=datetime.now(UTC))
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    monkeypatch.setattr(overlay, "_dj", dj.Player())
    monkeypatch.setattr(overlay, "_library_sample", None)
    song = Lyrics(synced=True, lines=[(0, "first"), (40, "second"), (50, "third")])
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: song)
    now = 100
    monkeypatch.setattr(a, "time", SimpleNamespace(monotonic=lambda: now))
    try:
        for _ in range(100):
            overlay._tick()
            now += .5
            overlay.root.update()
            if overlay.lyrics is song and overlay.line_index == 1:
                break
        assert overlay._card_text[0] == reading.title
        assert reading.artist in overlay._card_text[1]
        assert overlay._shown.snapshot is snap
        assert overlay.line_index == 1
    finally:
        overlay._dj.close()
