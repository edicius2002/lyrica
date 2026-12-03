import threading
import time
from dataclasses import replace
from types import SimpleNamespace

from conftest import queue_result
from test_library_client import wait_for_content
from test_library_service import ready

from lyrica.library.client import LibraryClient
from lyrica.library.server import Library, make_server
from lyrica.library.store import Store
from lyrica.sessions.base import Snapshot


def test_spotify_displays_player_cover_while_library_identity_is_pending(overlay, monkeypatch):
    from test_artwork import encoded

    writes = []
    library = SimpleNamespace(updates=lambda: (), save_player_cover=lambda *a: writes.append(a))
    monkeypatch.setattr(overlay, "_library", library)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    picture = encoded(64, 64)
    snap = Snapshot(app="Spotify.exe", artist="Bad Bunny", title="Me Porto Bonito",
                    album="Un Verano Sin Ti", session_id="spotify", observation_id="incoming",
                    library_pending=True, ok=True, playing=True)
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    def read_picture(expected):
        assert expected == snap
        return picture

    monkeypatch.setattr(overlay.reader, "read_artwork", read_picture)
    monkeypatch.setattr(overlay._workers, "submit", lambda _, job: queue_result(
        overlay, job(threading.Event())))
    overlay._tick()
    assert overlay._shown.cover == picture and overlay._thumb_photo is not None
    assert writes == []


def test_native_spotify_holds_edits_until_same_observation_is_confirmed(overlay, monkeypatch):
    writes, binds, selected = [], [], []
    library = SimpleNamespace(edit=lambda *a: writes.append(a),
                              bind_nudge=lambda *a: binds.append(a),
                              select=lambda *a: selected.append(a), updates=lambda: (),
                              watch=lambda *_: None)
    monkeypatch.setattr(overlay, "_library", library)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    snap = Snapshot(app="Spotify.exe", title="Water", artist="Artist", ok=True, playing=True,
                    duration=184.414, observation_id="water", library_pending=True)
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    overlay._tick()
    assert overlay._shown.snapshot.title == "Water"
    overlay._nudge(0.25)
    assert writes[-1][0]["duration"] == 0
    assert writes[-1][2] == 250
    later = replace(snap, title="Doomsday", observation_id="doom")
    monkeypatch.setattr(overlay.reader, "snapshot", later)
    # A keypress can arrive before the periodic UI tick sees the new title.
    overlay._nudge(-0.25)
    assert writes[-1][2] == -250
    assert writes[-1][1] != writes[0][1]
    assert selected == []
    confirmed = replace(later, duration=298.053, library_pending=False, playing=False)
    monkeypatch.setattr(overlay.reader, "snapshot", confirmed)
    overlay._tick()
    assert len(selected) == 1
    assert selected[0][1]["duration"] == 298.053
    assert binds == [(selected[0][1], writes[-1][1])]


def test_pending_nudge_on_return_adds_to_existing_delay_without_refetch(tmp_path):
    calls = []

    def fetch(request, _cache):
        calls.append(request["title"])
        return None, dict(title="Doomsday", artist="MF DOOM", album="Operation"), b"cover", 0

    remote = Library(Store(tmp_path / "pi.sqlite"), fetch=fetch)
    legacy = dict(source="spotify", external_id="", app="Spotify.exe", artist="MF DOOM",
                  title="Doomsday", album="Operation", duration=298.053)
    confirmed = dict(legacy, duration=297.999, track_number=2)
    try:
        key = ready(remote, legacy)["track_id"]
        remote.store.set_offset(key, dict(operation_id="old", expected_revision=0, offset_ms=2000))
        with make_server(remote, "test", 0) as http:
            server = threading.Thread(target=http.serve_forever, daemon=True)
            server.start()
            client = LibraryClient(f"http://127.0.0.1:{http.server_port}", "test", tmp_path)
            try:
                client.edit(dict(confirmed, duration=0), "transition", 250)
                client.bind_nudge(confirmed, "transition")
                deadline = time.monotonic() + 5
                while remote.store.get_offset(key) != {"revision": 2, "offset_ms": 2250}:
                    assert time.monotonic() < deadline
                    time.sleep(0.02)
                http.shutdown()
                # A further small duration change still finds this edition while offline.
                repeat = dict(confirmed, duration=298.002)
                result = wait_for_content(client, repeat, 3, lambda u: u.content and not u.pending)
                assert (result.offset_ms, result.content.cover) == (2250, b"cover")
                assert calls == ["Doomsday"]
            finally:
                client.close()
                http.shutdown()
                server.join(1)
    finally:
        remote.close()
