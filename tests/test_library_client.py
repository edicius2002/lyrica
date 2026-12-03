import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from lyrica import app, artwork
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
                cover_match_version=artwork.COVER_MATCH_VERSION,
                release=dict(artist="Singer", title="Song", album="Album"))


def test_unresolved_edition_has_unknown_lyrics_on_first_lookup_and_cached_replay(
        tmp_path, monkeypatch):
    req = native()
    answer = dict(ready(req), identity_ambiguous=True, track_id=None)
    monkeypatch.setattr(LibraryClient, "_api", lambda *args: (200, answer))
    client = LibraryClient("http://127.0.0.1", "test", tmp_path)
    try:
        reply = wait_for_content(client, req, 1, lambda u: u.content and u.content.release.album)
        assert reply.pending
        client.select(2, req)
        client._writes.join()
        assert next(client.updates()).pending
    finally:
        client.close()


@pytest.mark.parametrize(("retry_at", "pending"), [(0, False), (1, True)])
def test_offline_selection_distinguishes_a_cached_negative_from_one_due_for_refresh(
        tmp_path, retry_at, pending):
    client = LibraryClient("http://127.0.0.1", "test", tmp_path)
    try:
        req = song()
        client.store.remember(req, dict(ready(req), retry_at=retry_at), content=True)
        client.select(1, req)
        client._writes.join()
        assert next(client.updates()).pending is pending
    finally:
        client.close()


def test_default_local_mode_requires_no_library_url_or_token(monkeypatch):
    monkeypatch.delenv("LYRICA_LIBRARY_TOKEN", raising=False)
    monkeypatch.delenv("LYRICA_LIBRARY_URL", raising=False)
    assert LibraryClient.configured() is None
    monkeypatch.setenv("LYRICA_LIBRARY_URL", "  ")
    assert LibraryClient.configured() is None


def test_previous_pi_service_can_finish_a_new_clients_watch(tmp_path, monkeypatch):
    req = song()
    paths = []

    def api(self, method, path, payload=None):
        paths.append(path)
        if method == "POST":
            return 202, {"status": "pending", "job_id": "a" * 64}
        return 200, ready(req)

    monkeypatch.setattr(LibraryClient, "_api", api)
    client = LibraryClient("http://127.0.0.1", "test", tmp_path)
    try:
        update = wait_for_content(client, req, 1, lambda u: u.content and not u.pending)
        assert update.content.release.album == "Album"
        assert paths == ["/v1/resolve", "/v1/jobs/" + "a" * 64]
    finally:
        client.close()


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


def test_offline_player_cover_reaches_pi_and_stays_with_its_video_after_restart(tmp_path,
                                                                               monkeypatch):
    from test_artwork import encoded

    from lyrica.library.client import Content
    from lyrica.library.server import Library, make_server
    from lyrica.library.store import Store

    image = encoded(150, 83)
    video = song()
    other = song(external="b" * 11)
    db = Store(tmp_path / "pi.db")
    remote = Library(db, fetch=lambda *_: (None, {}, None, 0))
    with make_server(remote, "sample", 0) as http:
        url = f"http://127.0.0.1:{http.server_port}"
        local = LibraryClient(url, "sample", tmp_path)
        def disconnected(*_args):
            raise OSError("offline")

        monkeypatch.setattr(local, "_api", disconnected)
        try:
            local.save_player_cover(dict(video, external_id=""), image)
            local.save_player_cover(video, image)
            local._writes.join()
            with local.store.db() as conn:
                assert conn.execute("SELECT count(*) FROM pending_covers").fetchone()[0] == 1
        finally:
            local.close()
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        local = LibraryClient(url, "sample", tmp_path)
        try:
            deadline = time.monotonic() + 8
            while not (local.store.cached(video) or {}).get("cover"):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            assert Content.parse(local.store.cached(video)).cover == image
            with Store(db.path).transaction(write=False) as conn:
                assert conn.execute("SELECT data FROM covers").fetchone()[0] == image
            update = wait_for_content(local, other, 1, lambda u: u.content and not u.pending)
            assert update.content.cover is None
        finally:
            local.close()
            http.shutdown()
            thread.join()
            remote.close()


def native(duration=199.8, number=1):
    return dict(source="spotify", external_id="", app="Spotify.exe", artist="Singer",
                title="Song", album="Album", duration=duration, track_number=number)


def test_native_offline_replay_reads_compatible_content_and_edits_canonical_id(tmp_path):
    store = ClientStore(tmp_path / "client.sqlite")
    first, replay = native(), native(200.4)
    canonical = source_track_key(native(199.7))
    response = dict(ready(first, -250, 3), track_id=canonical)
    store.remember(first, response, content=True)
    assert store.cached(replay) == response
    assert store.offset(replay) == -250
    assert store.cached(native(200.4, 2)) is None
    assert store.cached(native(202)) is None
    store.edit(replay, "session", 0)
    assert store.offset(first) == 0
    request, edit, target = store.claim(with_target=True)
    assert (request, edit["expected_revision"], target) == (replay, 3, None)
    store.remember(replay, response, content=True)
    store = ClientStore(tmp_path / "client.sqlite")
    assert store.claim(with_target=True) == (replay, edit, canonical)
    store.acknowledge(replay, edit, dict(offset_ms=0, revision=4), False)
    assert store.offset(first) == store.offset(replay) == 0
    assert store.claim() is None


@pytest.mark.parametrize("ambiguous", [False, True])
def test_native_flush_resolves_before_put_and_retains_ambiguous_edit(
        tmp_path, monkeypatch, ambiguous):
    calls = []
    req = native()
    canonical = source_track_key(native(200.1))
    resolved = dict(ready(req), track_id=None if ambiguous else canonical,
                    identity_ambiguous=ambiguous)

    def api(self, method, path, payload=None):
        calls.append((method, path))
        if method == "POST":
            return 200, resolved
        return 200, dict(offset_ms=0, revision=1)

    monkeypatch.setattr(LibraryClient, "_api", api)
    client = LibraryClient("http://127.0.0.1", "test", tmp_path)
    try:
        client.edit(req, "session-a", 0)
        client._writes.join()
        deadline = time.monotonic() + 3
        while True:
            with client.store.db() as db:
                if db.execute("SELECT count(*) FROM edits").fetchone()[0] == 0:
                    break
            assert time.monotonic() < deadline
            time.sleep(0.01)
        expected = [("POST", "/v1/resolve")]
        if not ambiguous:
            expected.append(("PUT", f"/v1/source-tracks/{canonical}/offset"))
        assert calls == expected
        if ambiguous:
            with client.store.db() as db:
                assert tuple(db.execute("SELECT session,desired FROM unbound").fetchone()) == (
                    "session-a", 0)
    finally:
        client.close()


def test_native_multiple_editions_and_incomplete_request_hold_original_session(tmp_path):
    store = ClientStore(tmp_path / "queue.sqlite")
    earlier = native(number=0)
    store.remember(earlier, dict(ready(earlier, 500, 1), track_id=source_track_key(native())),
                   content=True)
    for number in (1, 2):
        req = native(number=number)
        store.remember(req, ready(req, number * 500, 1), content=True)
    for i, req in enumerate((native(number=0), native(duration=0))):
        assert store.cached(req) is None
        assert store.offset(req) == 0
        assert store.remote_track(req) is None
        store.edit(req, f"session-{i}", 0)
    assert store.claim() is None
    with store.db() as db:
        assert [tuple(row) for row in db.execute("SELECT session,desired FROM unbound")] == [
            ("session-0", 0), ("session-1", 0)]


@pytest.mark.parametrize("same_target", [False, True])
def test_client_upgrade_retains_sent_native_operation_and_guards_target(tmp_path, same_target):
    path = tmp_path / "old.sqlite"
    req = native(number=0)
    del req["track_number"]
    old_id = source_track_key(req)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE tracks(id TEXT PRIMARY KEY,request TEXT NOT NULL,
                                revision INTEGER NOT NULL,offset INTEGER NOT NULL);
            CREATE TABLE edits(track TEXT PRIMARY KEY,desired INTEGER NOT NULL,
                               base INTEGER NOT NULL,operation TEXT NOT NULL,
                               sent INTEGER,conflict INTEGER NOT NULL DEFAULT 0);
        """)
        db.execute("INSERT INTO tracks VALUES(?,?,2,500)", (old_id, json.dumps(req)))
        db.execute("INSERT INTO edits VALUES(?,0,2,'old-operation',250,0)", (old_id,))
    store = ClientStore(path)
    assert store.offset(native(number=0)) == 0
    request, edit, target = store.claim(with_target=True)
    assert (request, target) == (req, None)
    assert edit == dict(expected_revision=2, offset_ms=250, operation_id="old-operation")
    confirmed = old_id if same_target else source_track_key(native(200.2, 0))
    store.remember(req, dict(ready(req, 500, 2), track_id=confirmed), content=True)
    if same_target:
        assert store.claim(with_target=True) == (req, edit, old_id)
        store.acknowledge(req, edit, dict(offset_ms=250, revision=3), False)
        _, newer = store.claim()
        assert (newer["offset_ms"], newer["expected_revision"]) == (0, 3)
    else:
        assert store.claim() is None
        with store.db() as db:
            assert tuple(db.execute("SELECT operation,sent,desired,conflict FROM edits").fetchone()
                         ) == ("old-operation", 250, 0, 1)


@pytest.mark.parametrize("delta,expected", [(500, 2500), (-2000, 0), (0, 2000), (29_000, 30_000)])
def test_native_pending_nudge_uses_remote_baseline_and_freezes_once(tmp_path, delta, expected):
    path = tmp_path / "client.sqlite"
    store = ClientStore(path)
    req = native()
    waiting = dict(req, duration=0)
    store.edit(waiting, "play-A", 250)
    store.edit(waiting, "play-A", delta)  # The overlay sends accumulated keypresses.
    other = dict(req, title="Song B")
    store.bind_nudge(other, "play-A")
    store.bind_nudge(req, "play-B")
    assert store.claim() is None
    store.bind_nudge(req, "play-A")
    store.bind_nudge(req, "play-A")  # Receiving confirmation again must have no effect.
    store = ClientStore(path)
    assert store.claim(with_target=True)[2] is None
    canonical = source_track_key(native(200.2))
    resolved = dict(ready(req, 2000, 5), track_id=canonical)
    store.remember(req, resolved, content=True)
    store.remember(req, resolved, content=True)
    assert store.offset(req) == expected
    _, op, target = store.claim(with_target=True)
    assert (target, op["offset_ms"], op["expected_revision"]) == (canonical, expected, 5)
    # A retry after a lost acknowledgement must send precisely the original request.
    store = ClientStore(path)
    store.remember(req, dict(resolved, offset_ms=expected, revision=6), content=True)
    assert store.claim(with_target=True) == (req, op, target)
    store.acknowledge(req, op, {"offset_ms": expected, "revision": 6}, False)
    assert store.claim() is None
    assert store.offset(req) == expected


def test_native_pending_nudge_projects_offline_and_preserves_conflicting_remote_edit(tmp_path):
    store = ClientStore(tmp_path / "client.sqlite")
    first, replay = native(), native(200.1)
    canonical = source_track_key(first)
    store.remember(first, ready(first, 2000, 5), content=True)
    store.edit(dict(replay, duration=0), "a", 250)
    store.bind_nudge(replay, "a")
    assert store.offset(first) == store.offset(replay) == 2250
    store.remember(replay, dict(ready(replay, 3000, 6), track_id=canonical), content=True)
    _, op = store.claim()
    assert (op["offset_ms"], op["expected_revision"]) == (3250, 6)
    store.acknowledge(replay, op, {"offset_ms": 4000, "revision": 7}, True)
    assert store.offset(replay) == 3250
    assert store.claim() is None
    with store.db() as db:
        assert tuple(db.execute("SELECT offset,revision FROM tracks").fetchone()) == (4000, 7)


def test_native_pending_nudge_preserves_an_already_sent_operation(tmp_path):
    store = ClientStore(tmp_path / "client.sqlite")
    first, replay = native(), native(200.1)
    canonical = source_track_key(first)
    store.remember(first, ready(first, 2000, 5), content=True)
    store.edit(first, "old", 2250)
    _, already_sent = store.claim()
    store.edit(dict(replay, duration=0), "new", 250)
    store.bind_nudge(replay, "new")
    assert store.offset(replay) == 2500
    store.remember(replay, dict(ready(replay, 2000, 5), track_id=canonical), content=True)
    assert store.claim() == (first, already_sent)
    store.acknowledge(first, already_sent, {"offset_ms": 2250, "revision": 6}, False)
    _, later = store.claim()
    assert later["operation_id"] != already_sent["operation_id"]
    assert (later["offset_ms"], later["expected_revision"]) == (2500, 6)
