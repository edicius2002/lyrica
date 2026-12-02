import threading
import time
from types import SimpleNamespace

import pytest

from lyrica import app
from lyrica.library.client import ClientStore, LibraryClient
from lyrica.library.contract import playback_request, source_track_key
from lyrica.sessions import Snapshot


def song(source="youtube", external="a" * 11):
    snap = Snapshot(app="Chrome.UserData.Profile3", artist="Singer", title="Song", duration=200)
    identity = SimpleNamespace(source=source, external_id=external) if source else None
    return playback_request(snap, identity)


def ready(req, offset=0, revision=0):
    return dict(status="ready", track_id=source_track_key(req), offset_ms=offset,
                revision=revision, lyrics=None, cover=None, retry_at=0,
                release=dict(artist="Singer", title="Song", album="Album"))


def test_default_local_mode_requires_no_library_url_or_token(monkeypatch):
    monkeypatch.delenv("LYRICA_LIBRARY_TOKEN", raising=False)
    monkeypatch.delenv("LYRICA_LIBRARY_URL", raising=False)
    assert LibraryClient.configured() is None
    monkeypatch.setenv("LYRICA_LIBRARY_URL", "  ")
    assert LibraryClient.configured() is None


@pytest.mark.parametrize(("url", "token"), [
    ("http://127.0.0.1:43830", ""), ("http://localhost", "bad\x00token"),
    ("http://example.com:43830", "test"), ("http://@127.0.0.1", "test"),
    ("http://127.0.0.1:bad", "test"), ("http://127.0.0.1:70000", "test"),
])
def test_invalid_library_settings_fail_before_creating_a_store(tmp_path, url, token):
    with pytest.raises(ValueError):
        LibraryClient(url, token, tmp_path)
    assert not (tmp_path / "library").exists()


def test_offsets_are_per_verified_source_and_video_and_survive_restart(tmp_path):
    path = tmp_path / "client.sqlite"
    store = ClientStore(path)
    youtube, spotify, other = song(), song("spotify", "S" * 22), song(external="b" * 11)
    for req, ms in [(youtube, 2000), (spotify, -250), (other, 0)]:
        store.remember(req, ready(req), content=True)
        store.edit(req, "", ms)
        sent_req, op = store.claim()
        assert sent_req == req
        store.acknowledge(req, op, {"offset_ms": ms, "revision": 1}, False)
    store = ClientStore(path)
    assert [store.offset(r) for r in [youtube, spotify, other, youtube]] == [2000, -250, 0, 2000]
    assert store.claim() is None


def test_lost_ack_replays_same_operation_before_later_zero(tmp_path):
    path = tmp_path / "client.sqlite"
    req = song()
    store = ClientStore(path)
    store.edit(req, "", 2000)
    _, first = store.claim()
    store.edit(req, "", 750)
    store.edit(req, "", 0)
    store = ClientStore(path)
    assert store.claim() == (req, first)
    store.acknowledge(req, first, {"offset_ms": 2000, "revision": 1}, False)
    _, reset = store.claim()
    assert reset["operation_id"] != first["operation_id"]
    assert (reset["offset_ms"], reset["expected_revision"]) == (0, 1)
    store.acknowledge(req, reset, {"offset_ms": 0, "revision": 2}, False)
    assert not store.claim()


def test_unknown_edits_wait_for_their_session_and_conflicts_keep_both_values(tmp_path):
    store = ClientStore(tmp_path / "queue.sqlite")
    req = song()
    store.edit(song("", ""), "session-a", 750)
    store.edit(req, "session-b", 0, bind=True)
    assert store.claim() is None
    store.remember(req, ready(req, -500, 3))
    store.edit(req, "session-a", 0, bind=True)
    _, op = store.claim()
    assert op["expected_revision"] == 0
    store.acknowledge(req, op, {"offset_ms": -500, "revision": 3}, True)
    assert store.claim() is None
    assert store.offset(req) == 750
    with store.db() as db:
        assert list(db.execute("SELECT offset,revision FROM tracks").fetchone()) == [-500, 3]
    store.edit(req, "session-a", 500)
    _, op = store.claim()
    assert (op["offset_ms"], op["expected_revision"]) == (500, 3)


def wait_for_content(client, req, generation, predicate):
    cancelled = threading.Event()
    client.select(generation, req)
    worker = threading.Thread(target=client.watch, args=(generation, req, cancelled), daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            for update in client.updates():
                if update.generation == generation and predicate(update):
                    return update
            time.sleep(0.005)
        pytest.fail("no matching library reply")
    finally:
        cancelled.set()
        worker.join(2)


def test_cached_song_is_reusable_without_tunnel_and_revision_checked_on_reconnect(
        tmp_path, monkeypatch):
    req = song()
    calls = []
    online = True

    def api(self, method, path, payload=None):
        calls.append((method, path))
        if not online:
            raise OSError("SSH disconnected")
        if path == "/v1/resolve":
            return 200, ready(req, -250, 1)
        assert path.endswith("/offset")
        return 200, {"offset_ms": 1000, "revision": 2}

    monkeypatch.setattr(LibraryClient, "_api", api)
    url = "http://127.0.0.1:43830"
    client = LibraryClient(url, "test", tmp_path)
    try:
        u = wait_for_content(client, req, 1, lambda u: u.offset_ms == -250)
        assert u.content.release.album == "Album"
        online = False
        u = wait_for_content(client, req, 2, lambda u: not u.pending)
        assert u.content.release.album == "Album"
        assert calls == [("POST", "/v1/resolve")]
    finally:
        client.close()
    online = True
    client = LibraryClient(url, "test", tmp_path)
    try:
        assert wait_for_content(client, req, 3, lambda u: u.offset_ms == 1000)
        assert [method for method, _ in calls] == ["POST", "GET"]
    finally:
        client.close()


def test_remote_mode_uses_new_generation_for_two_videos_with_identical_metadata(
        overlay, monkeypatch):
    saved = []
    binds = []
    api = SimpleNamespace(watch=lambda *_: None, select=lambda *_: None, updates=lambda: (),
                          edit=lambda *args: saved.append(args),
                          bind=lambda *args: binds.append(args))
    monkeypatch.setattr(overlay, "_library", api)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    snap = Snapshot(app="chrome.exe", title="Clip", artist="Artist", duration=180,
                    playing=True, ok=True)
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    identity = None
    browser = SimpleNamespace(identity_for=lambda _: identity, label_for=lambda _: "")
    monkeypatch.setattr(overlay, "_browser_source", browser)
    monkeypatch.setattr(app, "fetch_for_candidates", lambda *_: pytest.fail("desktop provider"))
    monkeypatch.setattr(overlay, "_start_cuts", lambda *_: pytest.fail("desktop lookup"))
    overlay._tick()
    overlay._promote()
    overlay._set_offset(1.5)
    assert saved[0][0]["source"] == ""
    identity = SimpleNamespace(source="youtube", external_id="a" * 11)
    overlay._library_check_at = 0
    overlay._tick()
    gen = overlay.fetch_gen
    assert binds == [(overlay._loading.library_request, saved[0][1])]
    identity = SimpleNamespace(source="youtube", external_id="b" * 11)
    overlay._library_check_at = 0
    overlay._tick()
    assert overlay.fetch_gen == gen + 1
    assert overlay._loading.library_request["external_id"] == "b" * 11
    assert overlay._loading.offset == 0
    overlay._promote()
    monkeypatch.setattr(overlay.reader, "snapshot", Snapshot())
    overlay._set_offset(-2)
    assert len(saved) == 1


def test_real_loopback_service_shares_one_recording_and_recovers_three_offsets(tmp_path):
    from lyrica.library.server import Library, make_server
    from lyrica.library.store import Store
    from lyrica.lyrics import Lyrics
    from lyrica.providers.cache import _lyrics_payload

    fetched = []

    def fetch(req, _cache):
        fetched.append(req)
        lyric = Lyrics(lines=[(0.1, "first")], synced=True)
        return _lyrics_payload(lyric), dict(artist="Singer", title="Song", album="Demo"), None, 0

    database = Store(tmp_path / "pi.sqlite")
    remote = Library(database, fetch=fetch)
    items = [song(), song("spotify", "S" * 22), song(external="b" * 11)]
    with make_server(remote, "sample-token", 0) as http:
        server = threading.Thread(target=http.serve_forever, daemon=True)
        server.start()
        local = LibraryClient(f"http://127.0.0.1:{http.server_port}", "sample-token", tmp_path)
        try:
            for gen, (req, offset) in enumerate(zip(items, [2000, -250, 0], strict=True)):
                update = wait_for_content(local, req, gen, lambda u: not u.pending and u.content)
                assert update.content.lyrics.lines == [(0.1, "first")]
                local.edit(req, "", offset)
                deadline = time.monotonic() + 3
                while database.get_offset(source_track_key(req)) != {
                        "revision": 1, "offset_ms": offset}:
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
            assert len(fetched) == 1
            http.shutdown()
            server.join(1)
            for gen, (req, offset) in enumerate(zip(items, [2000, -250, 0], strict=True), 4):
                update = wait_for_content(local, req, gen, lambda u: not u.pending and u.content)
                assert update.offset_ms == offset
                assert update.content.lyrics.lines == [(0.1, "first")]
        finally:
            local.close()
            http.shutdown()
            server.join(1)
            remote.close()
