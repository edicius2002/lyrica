import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import requests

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


def test_older_library_rejecting_long_delay_keeps_local_edit_and_syncs_next_song(
        tmp_path, monkeypatch):
    from lyrica.library.server import Library, make_server
    from lyrica.library.store import Store

    long, other = song(), song(external="b" * 11)
    database = Store(tmp_path / "pi.sqlite")
    database.register(long)
    database.register(other)
    save = database.set_offset

    def legacy_offset(key, edit):
        if abs(edit["offset_ms"]) > 30_000:
            raise ValueError("invalid offset edit")
        return save(key, edit)

    monkeypatch.setattr(database, "set_offset", legacy_offset)
    remote = Library(database)
    with make_server(remote, "sample-token", 0) as http:
        server = threading.Thread(target=http.serve_forever, daemon=True)
        server.start()
        local = LibraryClient(f"http://127.0.0.1:{http.server_port}", "sample-token", tmp_path)
        try:
            local.edit(long, "", -65_000)
            local.edit(other, "", 250)
            deadline = time.monotonic() + 3
            while database.get_offset(source_track_key(other))["offset_ms"] != 250:
                assert time.monotonic() < deadline
                time.sleep(.01)
            assert ClientStore(local.store.path).offset(long) == -65_000
            assert database.get_offset(source_track_key(long))["offset_ms"] == 0
        finally:
            local.close()
            http.shutdown()
            server.join(1)
            remote.close()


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
            offsets = [75_500, -120_250, 0]
            for gen, (req, offset) in enumerate(zip(items, offsets, strict=True)):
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
            for gen, (req, offset) in enumerate(zip(items, offsets, strict=True), 4):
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


@pytest.mark.parametrize("delta,expected", [(500, 2500), (-2000, 0), (0, 2000),
                                           (29_000, 31_000), (-92_250, -90_250)])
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


def test_link_requires_both_routes_and_keeps_outbox_and_offline_cache(tmp_path, monkeypatch):
    from lyrica.library import client as module

    local = "http://127.0.0.1:43830"
    remote = "https://pi.example.ts.net:43831"
    key = "a" * 32
    store = ClientStore(module.cache_path(tmp_path, local))
    req = song()
    store.remember(req, ready(req), content=True)
    store.edit(req, "session", 123)
    sent = store.claim()
    origins = {local: key, remote: "b" * 32}

    def info(url, token, method, path, **kw):
        assert method == "GET" and path == "/v1/info"
        return 200, {"protocol": 1, "library_id": origins[url]}

    monkeypatch.setattr(module, "request_json", info)
    with pytest.raises(OSError):
        module.link_library(tmp_path, local, remote, "token")
    assert ClientStore(store.path).library_id is None
    origins[remote] = key
    assert module.link_library(tmp_path, local, remote, "token") == key
    origins[remote] = "b" * 32
    client = LibraryClient(remote, "token", tmp_path, library_id=key, legacy_url=local)
    try:
        assert client.store.path == store.path
        assert client.store.cached(req) == ready(req)
        assert client.store.claim() == sent
        with pytest.raises(OSError):
            client._api("PUT", "/v1/player-cover", {})
    finally:
        client.close()
    assert ClientStore(store.path).claim() == sent


@pytest.mark.parametrize("url", [
    "https://example.com", "http://pi.example.ts.net", "https://pi.example.ts.net:444",
    "https://pi.example.ts.net.evil.org", "https://user@pi.example.ts.net",
    "https://pi.example.ts.net/v1", "https://pi.example.ts.net?secret=1",
])
def test_unsafe_remote_origin_rejected(tmp_path, url):
    with pytest.raises(ValueError):
        LibraryClient(url, "token", tmp_path, library_id="a" * 32)


def test_cache_pressure_preserves_active_and_outbox(tmp_path):
    store = ClientStore(tmp_path / "test.sqlite")
    edited, old, active, new = [song(external=k * 11) for k in "abcd"]
    for req in (edited, old, active):
        store.remember(req, ready(req), content=True)
    store.edit(edited, "local", 500)
    store.active = active
    store.budget = 1
    store.remember(new, ready(new), content=True)
    assert store.cached(old) is None
    assert all(store.cached(req) for req in (edited, active, new))
    assert ClientStore(store.path).claim()[1]["offset_ms"] == 500


@pytest.fixture
def private_api(tmp_path, monkeypatch):
    origin = "https://pi.example.ts.net:43831"
    identity = "a" * 32
    api = SimpleNamespace(calls=[], closed=[], respond=lambda path: (200, {}))

    def request(session, method, url, *, json, timeout, headers, allow_redirects):
        assert url.startswith(origin + "/v1/")
        assert timeout == (2, 4) and not allow_redirects
        assert not session.trust_env and session.verify
        expected = {"Authorization": "Bearer test", "X-Lyrica-Library": identity}
        if ((method == "GET" and url.startswith(origin + "/v1/jobs/"))
                or (method == "POST" and url in (origin + "/v1/resolve", origin + "/v1/refresh"))):
            expected["Prefer"] = "wait=1"
            expected["X-Lyrica-Cover"] = "separate"
        assert headers == expected
        assert not session.cookies
        session.cookies.set("discard", "me")
        path = url.removeprefix(origin)
        api.calls.append((session, method, path))
        status, data = api.respond(path)
        if path == "/v1/info":
            data = dict(library_id=identity, protocol=1)
        return SimpleNamespace(status_code=status, headers={"X-Lyrica-Library": identity},
                               json=lambda: data)

    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(requests.Session, "close", lambda session: api.closed.append(session))
    api.client = LibraryClient(origin, "test", tmp_path, library_id=identity)
    try:
        yield api
    finally:
        api.client.close()


@pytest.mark.parametrize("invalid", [None, [], {"protocol": 1, "library_id": 42}])
def test_invalid_probe_can_be_retried(private_api, monkeypatch, invalid):
    client = private_api.client
    with monkeypatch.context() as patch:
        patch.setattr(requests.Session, "request", lambda *a, **kw: SimpleNamespace(
            status_code=200, headers={"X-Lyrica-Library": client.store.library_id},
            json=lambda: invalid))
        with pytest.raises(OSError):
            client._api("GET", "/v1/info")
    assert client._api("GET", "/v1/info")[0] == 200


def test_replay_loses_remote_timing_attribution(private_api):
    api, req = private_api, song()
    api.respond = lambda path: (200, ready(req))
    reply, first = api.client._resolve(req, threading.Event())
    assert first.origin == "library"
    assert "origin" not in reply
    api.client.select(8, req)
    api.client._writes.join()
    replay, = api.client.updates()
    assert replay.origin == "local"
    assert api.client.store.cached(req) == reply


@pytest.mark.parametrize("path", ["/v1/resolve", "/v1/refresh"])
def test_first_post_finishes_search_without_polling_or_persisting_origin(private_api, path):
    api, req = private_api, song()
    api.respond = lambda _: (200, ready(req) | {"lookup_started": True})
    cached = ready(req) if path == "/v1/refresh" else None
    reply, content = api.client._resolve(req, threading.Event(), cached=cached)
    assert content.origin == "lookup"
    assert api.client.store.cached(req) == reply == ready(req)
    assert [(method, url) for _, method, url in api.calls] == [
        ("GET", "/v1/info"), ("POST", path)]


def test_polling_starts_early_then_backs_off_while_the_service_is_busy(private_api, monkeypatch):
    from lyrica.library import client

    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: 0, time_ns=time.time_ns))
    api = private_api
    waits = []
    req = song()

    def reply(path):
        if path == "/v1/info":
            return 200, {}
        if len(waits) < 8:
            return 202, {"job_id": "job"}
        return 200, ready(req)

    api.respond = reply
    cancellation = SimpleNamespace(is_set=lambda: False, wait=waits.append)
    _, content = api.client._resolve(req, cancellation)
    assert content.origin == "lookup"
    assert waits == pytest.approx([.15, .225, .3375, .50625, .759375, .9, .9, .9])
    assert not api.client.offline.is_set()


@pytest.mark.parametrize(("supports_wait", "ready_s", "expected_ms", "polls"), [
    (True, .600, 830, 0), (True, 2.600, 2830, 2), (False, .600, 915, 2),
])
def test_progress_before_full_cover_uses_network_time_and_keeps_post_preview_backoff(
        private_api, monkeypatch, supports_wait, ready_s, expected_ms, polls):
    from lyrica.library import client

    api, req = private_api, song()
    now, waits, previews = 0.0, [], []
    lyrics = {"synced": True, "lines": [[0, "line"]]}
    final = ready(req) | {"lyrics": lyrics}
    monkeypatch.setattr(client, "time", SimpleNamespace(
        monotonic=lambda: now, time=time.time, time_ns=time.time_ns))

    def respond(path):
        nonlocal now
        if path == "/v1/info":
            return 200, {}
        started = now
        now += .230
        pending = {"job_id": "job", "progress": True, "status": "pending"}
        if path in ("/v1/resolve", "/v1/jobs/job?progress=1"):
            # Measure provider time from receipt of the initial POST. An older
            # server returns immediately without honoring the wait preference.
            budget = 1. if supports_wait else 0.
            now += min(budget, max(0., ready_s - started))
            if started + budget < ready_s:
                return 202, pending
            return 202, ready(req) | pending | {"partial": {"lyrics": lyrics}}
        assert path == "/v1/jobs/job"
        return 200, final

    def wait(delay):
        nonlocal now
        waits.append(delay)
        now += delay
        return False

    api.respond = respond
    cancellation = SimpleNamespace(is_set=lambda: False, wait=wait)
    resolved = api.client._resolve(req, cancellation, lambda _: previews.append(now))
    assert resolved[1].origin == "lookup"
    assert previews == pytest.approx([expected_ms / 1000], abs=.001)
    if polls:
        assert waits[0] == 0
    assert waits[-1] == pytest.approx(.15 * 1.5 ** polls)
    assert [path for _, _, path in api.calls] == [
        "/v1/info", "/v1/resolve", *(["/v1/jobs/job?progress=1"] * polls), "/v1/jobs/job"]
    assert api.client.store.cached(req) == final


def test_five_fast_skips_cancel_waits_without_polling_abandoned_jobs(private_api):
    api = private_api
    req = song()
    api.respond = lambda path: (202, {"job_id": "job"}) if path == "/v1/resolve" else (200, {})
    for _ in range(5):
        cancelled = threading.Event()
        cancelled.set()
        assert api.client._resolve(req, cancelled) is None
        assert api.client._resolve(req, SimpleNamespace(
            is_set=lambda: False, wait=lambda _delay: True)) is None
    assert [path for _, _, path in api.calls] == ["/v1/info"] + ["/v1/resolve"] * 5
    assert api.client.store.cached(req) is None
    assert list(api.client.updates()) == []


def test_library_offline_menu_needs_persistent_failure_and_clears_on_reply(
        private_api, monkeypatch):
    from lyrica import tray
    from lyrica.library import client

    api, req = private_api, song()
    now = 0
    monkeypatch.setattr(client, "time", SimpleNamespace(
        monotonic=lambda: now, time_ns=time.time_ns, time=time.time))
    api.client.store.remember(req, ready(req), content=True)
    icon = tray.WindowsTray(library_offline=api.client.offline)

    def menu():
        rows = []
        fake = SimpleNamespace(AppendMenuW=lambda *row: rows.append(row))
        icon._populate_menu(fake, 1)
        return rows

    original = menu()

    def connection_error(_path):
        raise requests.ConnectionError("unreachable")

    api.respond = connection_error
    for now in (0, 0, 1, 3):
        with pytest.raises(requests.ConnectionError):
            api.client._api("POST", "/v1/resolve", req)
        if now < 3:
            assert menu() == original
    failed = menu()
    assert failed[0][1] & tray.MF_GRAYED and failed[0][2] == 0
    assert "offline" in failed[0][3]
    assert failed[2:] == original
    api.client.select(1, req)
    api.client._writes.join()
    cached, = api.client.updates()
    assert cached.origin == "local" and cached.content.release.album == "Album"
    assert menu() == failed
    api.respond = lambda path: (200, {}) if path == "/v1/info" else (202, {"job_id": "job"})
    assert api.client._api("POST", "/v1/resolve", req)[0] == 202
    assert menu() == original


def test_https_reuses_connection_for_probe_poll_and_replacement_worker(private_api):
    api = private_api
    req = song()
    api.respond = lambda path: ((202, {"job_id": "job"}) if path == "/v1/resolve"
                                else (200, ready(req)))
    with ThreadPoolExecutor(1) as worker:
        _, content = worker.submit(api.client._resolve, req, threading.Event()).result(timeout=5)
        assert content.origin == "lookup"
    with ThreadPoolExecutor(1) as worker:
        worker.submit(api.client.dj_listing, {}).result(timeout=5)
    assert [path for _, _, path in api.calls] == [
        "/v1/info", "/v1/resolve", "/v1/jobs/job", "/v1/dj-listings"]
    session = api.calls[0][0]
    assert all(s is session for s, _, _ in api.calls)
    assert not api.closed
    api.client.close()
    assert api.closed == [session]
    with pytest.raises(OSError, match="closed"):
        api.client.dj_listing({})


def test_concurrent_workers_verify_once_and_close_only_idle_sessions(private_api, monkeypatch):
    api = private_api
    probing, waiting = threading.Event(), threading.Event()
    started, finish = threading.Event(), threading.Event()
    verify = api.client._verify

    def verify_worker(session, identity):
        if probing.is_set():
            waiting.set()
        verify(session, identity)

    def respond(path):
        if path == "/v1/info":
            probing.set()
            assert waiting.wait(5)
        elif path == "/v1/resolve":
            started.set()
            assert finish.wait(5)
        else:
            assert started.wait(5)
        return 200, {}

    api.respond = respond
    monkeypatch.setattr(api.client, "_verify", verify_worker)
    with ThreadPoolExecutor(2) as workers:
        active = workers.submit(api.client._api, "POST", "/v1/resolve")
        try:
            assert probing.wait(5)
            workers.submit(api.client.dj_listing, {}).result(timeout=5)
            assert len(api.calls) == 3
            sessions = {path: s for s, _, path in api.calls}
            assert sessions["/v1/info"] is sessions["/v1/resolve"]
            assert sessions["/v1/resolve"] is not sessions["/v1/dj-listings"]
            api.client.close()
            assert api.closed == [sessions["/v1/dj-listings"]]
        finally:
            finish.set()
        assert active.result(timeout=5) == (200, {})
        assert api.closed[-1] is sessions["/v1/resolve"]


def test_failed_probe_can_recover_without_replaying_failed_write(private_api):
    api = private_api

    def respond(path):
        if len(api.calls) == 1 or path == "/v1/dj-listings":
            raise requests.Timeout()
        return 200, {}

    api.respond = respond
    for _ in range(2):
        with pytest.raises(requests.Timeout):
            api.client.dj_listing({}, write=True)
    assert [(method, path) for _, method, path in api.calls] == [
        ("GET", "/v1/info"), ("GET", "/v1/info"), ("PUT", "/v1/dj-listings")]


def test_startup_verification_warms_first_request_without_blocking_local_playback(private_api):
    api, req = private_api, song()
    started, release = threading.Event(), threading.Event()

    def blocked(path):
        if path == "/v1/info":
            started.set()
            assert release.wait(5)
        return 200, {}

    api.respond = blocked
    api.client.store.remember(req, ready(req), content=True)
    api.client._warm_connection()
    try:
        assert started.wait(5)
        api.client.select(1, req)
        api.client._writes.join()
        replay, = api.client.updates()
        assert replay.origin == "local" and replay.content.release.album == "Album"
        assert [path for _, _, path in api.calls] == ["/v1/info"]
    finally:
        release.set()
    api.client.dj_listing({})
    assert [path for _, _, path in api.calls] == ["/v1/info", "/v1/dj-listings"]
    assert api.calls[0][0] is api.calls[1][0]


def test_failed_startup_probe_does_not_disable_retry(private_api):
    api = private_api
    started, release = threading.Event(), threading.Event()

    def offline(path):
        started.set()
        assert release.wait(5)
        raise requests.Timeout()

    api.respond = offline
    api.client._warm_connection()
    try:
        assert started.wait(5)
        warming = api.client._warming
    finally:
        release.set()
    with pytest.raises(requests.Timeout):
        warming.result(timeout=5)
    api.respond = lambda path: (200, {})
    assert api.client.dj_listing({}) == (200, {})
    assert [path for _, _, path in api.calls] == ["/v1/info", "/v1/info", "/v1/dj-listings"]
