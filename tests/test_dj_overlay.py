from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

from lyrica import dj
from lyrica.browser_source import BrowserIdentity
from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot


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
    monkeypatch.setattr(overlay.reader, "seek", lambda t, s: seek.append((t, s)) or True)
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
