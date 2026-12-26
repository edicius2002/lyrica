import base64
import json
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest
import requests

from lyrica import artwork, providers, sponsorblock
from lyrica.library.contract import normalize_request, source_track_key
from lyrica.library.server import Library, make_server
from lyrica.library.store import BusyError, Store
from lyrica.lyrics import Lyrics, Precision
from lyrica.providers.base import ProviderOutcome


def observation(source="youtube", external="abcdefghijk", **change):
    return dict(source=source, external_id=external, app="Chrome", title="Song",
                artist="Artist", album="Album", duration=185) | change


def ready(lib, request):
    status, data = lib.resolve(request)
    deadline = time.monotonic() + 8
    while status == 202 and time.monotonic() < deadline:
        time.sleep(0.01)
        status, data = lib.poll(data["job_id"])
    assert status == 200
    return data


def hit():
    return ProviderOutcome.hit(Lyrics(lines=[(1.0, "first")], synced=True, source="test"))


@pytest.mark.parametrize("wait_on_post", [True, False])
def test_prefer_wait_returns_completion_without_another_round_trip(tmp_path, wait_on_post):
    gate = threading.Event()

    def fetch(request, cache):
        gate.wait(4)
        return None, {}, None, 0

    library = Library(Store(tmp_path / "remote.sqlite"), fetch=fetch)
    with make_server(library, "test", 0) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{http.server_port}/v1/"
        headers = {"Authorization": "Bearer test"}
        prefer = headers | {"Prefer": "wait=1"}
        release = threading.Timer(0.25, gate.set)
        try:
            if wait_on_post:
                release.start()
            result = requests.post(url + "resolve", json=observation(), timeout=3,
                                   headers=prefer if wait_on_post else headers)
            if not wait_on_post:
                assert result.status_code == 202
                release.start()
                result = requests.get(url + "jobs/" + result.json()["job_id"],
                                      headers=prefer, timeout=3)
            assert result.status_code == 200
            assert result.json()["status"] == "ready"
            if wait_on_post:
                assert result.json()["lookup_started"] is True
        finally:
            gate.set()
            release.cancel()
            http.shutdown()
            thread.join()
            library.close()


@pytest.mark.parametrize("first", ["lyrics", "cover"])
def test_client_receives_first_asset_while_other_is_blocked(tmp_path, monkeypatch, first):
    from lyrica.library.client import LibraryClient

    gate = threading.Event()
    started = threading.Event()

    def asset(kind, result):
        if kind != first:
            started.set()
            gate.wait(8)
        return result

    monkeypatch.setattr(providers, "fetch_for_candidates",
                        lambda *a, **kw: asset("lyrics", hit().lyrics))
    monkeypatch.setattr(artwork, "best_cover_for_candidates",
                        lambda *a, **kw: asset("cover", b"sleeve"))
    monkeypatch.setattr(artwork, "identify", lambda *a: artwork.Release("Artist", "Song"))
    monkeypatch.setattr(sponsorblock, "cuts_for", lambda _: sponsorblock.Cuts(((0, 2),)))
    service = Library(Store(tmp_path / "remote.sqlite"), video_cuts=True)
    request = observation()
    service.store.register(request)
    service.store.set_offset(source_track_key(request), dict(
        expected_revision=0, offset_ms=750, operation_id="saved"))
    with make_server(service, "test", 0) as http:
        server = threading.Thread(target=http.serve_forever, daemon=True)
        server.start()
        client = LibraryClient(f"http://127.0.0.1:{http.server_port}", "test", tmp_path)
        cancel = threading.Event()
        watch = threading.Thread(target=client.watch, args=(1, request, cancel))
        watch.start()
        try:
            assert started.wait(2)
            deadline = time.monotonic() + 2
            while True:
                early = next(client.updates(), None)
                if early:
                    break
                assert time.monotonic() < deadline, "first asset waited for the other lookup"
                time.sleep(0.01)
            if first == "lyrics":
                assert early.content.lyrics.lines == [(1, "first")]
                assert early.content.cuts.spans == ((0, 2),)
            else:
                assert early.content.cover == b"sleeve" and early.pending
            assert early.offset_ms == 750
            assert client.store.cached(request) is None
            status, job = service.resolve(request)
            assert status == 202
            status, legacy = service.poll(job["job_id"])
            assert status == 202 and "partial" not in legacy
            gate.set()
            deadline = time.monotonic() + 2
            while not (final := client.store.cached(request)):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            assert final["lyrics"]["lines"] == [[1, "first"]]
            assert base64.b64decode(final["cover"]) == b"sleeve"
        finally:
            gate.set()
            cancel.set()
            watch.join(3)
            client.close()
            http.shutdown()
            server.join()
            service.close()


def test_cover_outage_backs_off_across_restart_then_recovers(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(providers, "fetch_for_candidates", lambda *a, **kw: hit().lyrics)
    monkeypatch.setattr(artwork, "identify", lambda *a: artwork.Release())
    monkeypatch.setattr(artwork, "fetch_cover_discogs", lambda *a: None)
    calls = []

    def apple(*a, **kw):
        calls.append(1)
        if len(calls) <= 2:
            raise artwork.Unreachable
        return b"back online"

    monkeypatch.setattr(artwork, "fetch_cover", apple)
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    for delay in (30, 60, 0):
        service = Library(Store(tmp_path / "pi.db"))
        try:
            reply = ready(service, observation())
            assert reply["lyrics"]["lines"] == [[1, "first"]]
            if delay:
                assert reply["retry_at"] == clock + delay
                assert ready(service, observation()) == reply
                clock += delay + 1
            else:
                assert reply["retry_at"] == 0
                assert base64.b64decode(reply["cover"]) == b"back online"
        finally:
            service.close()
    assert len(calls) == 3


def test_lyric_refresh_respects_confirmed_cover_miss(tmp_path, simulated, monkeypatch):
    calls = []
    monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **kw: calls.append(1))
    simulated.outcome = ProviderOutcome.unavailable(retry_after=90)
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    monkeypatch.setattr(providers, "_wall_time", lambda: clock)
    service = Library(Store(tmp_path / "pi.db"))
    try:
        assert ready(service, observation())["retry_at"] == clock + 90
        due = clock + artwork.MISS_TTL_S
        clock += 91
        simulated.outcome = hit()
        recovered = ready(service, observation())
        assert recovered["lyrics"] and recovered["retry_at"] == due and calls == [1]
    finally:
        service.close()


def test_legacy_cover_is_withheld_and_rechecked_on_resolve(tmp_path, simulated, monkeypatch):
    from lyrica.library.client import Content

    lib = Library(Store(tmp_path / "old.db"))
    try:
        first = ready(lib, observation())
        first.pop("cover_match_version")
        offline = Content.parse(first)
        assert offline.lyrics and offline.cover is None
        with lib.store.transaction() as db:
            db.execute("UPDATE recordings SET result=json_remove(result,'$.cover_match_version')")
        monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **kw: None)
        updated = ready(lib, observation())
        assert updated["cover"] is None and updated["lyrics"] == first["lyrics"]
    finally:
        lib.close()


@pytest.fixture
def simulated(monkeypatch):
    class Provider:
        name = "test"
        max_precision = Precision.LINE
        carries_backing = False
        calls = 0
        outcome = None

        def lookup(self, query):
            self.calls += 1
            return self.outcome

    provider = Provider()
    provider.outcome = hit()
    monkeypatch.setattr(providers, "PROVIDERS", [provider])
    monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **kw: b"cover")
    monkeypatch.setattr(artwork, "identify", lambda *a: artwork.Release("Artist", "Song", "Album"))
    return provider


def test_provider_results_survive_restart_and_track_offsets_stay_separate(tmp_path, simulated):
    path = tmp_path / "library.db"
    yt = observation()
    spotify = observation("spotify", "A" * 22, app="Spotify.exe")
    other = observation("youtube", "abcdefghijl")
    first = Library(Store(path))
    try:
        song = ready(first, yt)
        assert song["lyrics"]["lines"] == [[1, "first"]]
        assert song["retry_at"] == 0 and song["cover"] == "Y292ZXI="
        edit = dict(offset_ms=2000, expected_revision=0, operation_id="operation-1")
        assert first.store.set_offset(song["track_id"], edit) == (
            200, {"revision": 1, "offset_ms": 2000})
    finally:
        first.close()
    second = Library(Store(path))
    try:
        tracks = [ready(second, request) for request in (spotify, other, yt)]
        assert len({t["track_id"] for t in tracks}) == 3
        assert [t["offset_ms"] for t in tracks] == [0, 0, 2000]
        assert second.store.set_offset(song["track_id"], edit)[1]["revision"] == 1
        status, conflict = second.store.set_offset(song["track_id"], edit | {"operation_id": "new"})
        assert status == 409 and conflict == {"revision": 1, "offset_ms": 2000}
        assert ready(second, observation("", ""))["track_id"] is None
        assert simulated.calls == 1
        with second.store.transaction() as db:
            assert db.execute("SELECT count(*) FROM covers").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM provider_cache").fetchone()[0] == 1
    finally:
        second.close()


def test_two_simultaneous_resolves_share_work_but_report_their_own_offset(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def get(request, cache):
        calls.append(request)
        started.set()
        release.wait(5)
        return None, {}, None, 0

    library = Library(Store(tmp_path / "lib.db"), fetch=get)
    try:
        a, b = observation(), observation("spotify", "A" * 22)
        status, first = library.resolve(a)
        assert status == 202 and started.wait(2)
        status, second = library.resolve(b)
        assert status == 202 and first["job_id"] != second["job_id"]
        release.set()
        ready(library, a)
        assert library.poll(first["job_id"])[1]["track_id"] != library.poll(
            second["job_id"])[1]["track_id"]
        assert len(calls) == 1
    finally:
        release.set()
        library.close()


@pytest.mark.parametrize("outcome,days", [
    (ProviderOutcome.no_match(), True),
    (ProviderOutcome.unavailable(retry_after=90), False),
])
def test_negative_and_temporary_results_have_independent_due_dates(tmp_path, simulated,
                                                                  outcome, days):
    simulated.outcome = outcome
    library = Library(Store(tmp_path / "library.db"))
    try:
        before = time.time()
        answer = ready(library, observation())
        assert answer["lyrics"] is None
        delay = answer["retry_at"] - before
        assert 604799 <= delay <= 604805 if days else 89 <= delay <= 95
        assert ready(library, observation())["retry_at"] == answer["retry_at"]
        with library.store.transaction() as db:
            db.execute("UPDATE recordings SET retry_at=1")
        assert ready(library, observation())["lyrics"] is None
        assert simulated.calls == 1  # SQLite provider state also suppresses a redundant call.
    finally:
        library.close()


def test_crash_and_late_worker_cannot_overwrite_reclaimed_job(tmp_path):
    first = Store(tmp_path / "library.db")
    ticket = first.register(observation())
    _, job1 = first.poll(ticket)
    with pytest.raises(RuntimeError), first.transaction() as db:
        db.execute("DELETE FROM tickets")
        raise RuntimeError("simulated interrupted transaction")
    with first.transaction() as db:
        db.execute("UPDATE recordings SET lease_until=0")
    restarted = Store(first.path)
    _, job2 = restarted.poll(ticket)
    first.finish(*job1[:2], None, {}, b"obsolete", 0)
    restarted.finish(*job2[:2], None, {}, b"fresh", 0)
    answer, new_job = restarted.poll(ticket)
    assert new_job is None and answer["cover"] == "ZnJlc2g="


def test_busy_commit_retries_saving_the_same_provider_answer(tmp_path, simulated, monkeypatch):
    store = Store(tmp_path / "library.db")
    finish = store.finish
    attempts = []

    def contested(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise BusyError
        finish(*args)

    monkeypatch.setattr(store, "finish", contested)
    library = Library(store)
    try:
        assert ready(library, observation())["lyrics"]["lines"] == [[1, "first"]]
        assert attempts[0] == attempts[1] and simulated.calls == 1
    finally:
        library.close()


def test_cuts_belong_to_the_confirmed_video_even_with_a_shared_recording(tmp_path, simulated,
                                                                         monkeypatch):
    monkeypatch.setattr(sponsorblock, "cuts_for", lambda video: sponsorblock.Cuts(
        ((0, 12),) if video.endswith("k") else ((0, 2),)))
    library = Library(Store(tmp_path / "library.db"), video_cuts=True)
    try:
        assert ready(library, observation())["cuts"] == [(0, 12)]
        assert ready(library, observation(external="abcdefghijl"))["cuts"] == [(0, 2)]
        assert ready(library, observation("spotify", "A" * 22))["cuts"] == []
        assert ready(library, observation(external=""))["cuts"] == []
        assert simulated.calls == 1
    finally:
        library.close()


def test_slow_video_cuts_do_not_block_lyrics_and_are_reused_on_retry(
        tmp_path, simulated, monkeypatch):
    release = threading.Event()
    started = threading.Event()
    calls = []

    def slow(video):
        calls.append(video)
        started.set()
        release.wait(8)
        return sponsorblock.Cuts(((0, 4),))

    monkeypatch.setattr(sponsorblock, "cuts_for", slow)
    library = Library(Store(tmp_path / "library.db"), video_cuts=True)
    try:
        with ThreadPoolExecutor(1) as worker:
            try:
                first = worker.submit(ready, library, observation())
                assert started.wait(3)
                reply = first.result(timeout=1)
                assert reply["lyrics"]["lines"] == [[1, "first"]]
                assert reply["cover"] and reply["cuts"] == []
                assert 0 < reply["retry_at"] - time.time() <= 3
                assert ready(library, observation())["cuts"] == []
                assert calls == ["abcdefghijk"]
            finally:
                release.set()
        later = ready(library, observation())
        assert later["cuts"] == [(0, 4)]
        assert later["content_version"] != reply["content_version"]
        assert calls == ["abcdefghijk"] and simulated.calls == 1
    finally:
        library.close()


def test_video_cuts_saturation_drops_excess_work_and_does_not_stall_shutdown(
        tmp_path, monkeypatch):
    from lyrica.library import server

    release = threading.Event()
    calls = []

    def slow(video):
        calls.append(video)
        release.wait(8)
        return sponsorblock.Cuts()

    monkeypatch.setattr(sponsorblock, "cuts_for", slow)
    monkeypatch.setattr(server, "_CUT_WORKERS", 1)
    library = Library(Store(tmp_path / "library.db"), video_cuts=True)
    monkeypatch.setattr(library.store, "video_for_ticket", lambda ticket: ticket)
    with ThreadPoolExecutor(1) as worker:
        try:
            for video in ("abcdefghijk", "abcdefghijl", "abcdefghijm"):
                fields = {"retry_at": 1}
                library._add_cuts(video, fields)
                assert fields == {"cuts": [], "retry_at": 1}
            assert len(library._cut_jobs) == 1
            worker.submit(library.close).result(timeout=1)
            assert not library._cut_jobs
            assert calls == ["abcdefghijk"]
        finally:
            release.set()
            library.close()


def test_transient_video_failure_retries_but_cached_miss_keeps_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    calls = []

    def get(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise requests.ConnectionError()
        response = requests.Response()
        response.status_code = 404
        return response

    monkeypatch.setattr(requests, "get", get)
    library = Library(Store(tmp_path / "library.db"), video_cuts=True)
    try:
        ticket = library.store.register(observation())
        failure, absent, cached = ({"retry_at": 0} for _ in range(3))
        start = time.time()
        for response in (failure, absent, cached):
            library._add_cuts(ticket, response)
            assert response["cuts"] == []
        assert len(calls) == 2
        assert start + 30 <= failure["retry_at"] <= time.time() + 30
        assert start + sponsorblock.TTL_S <= absent["retry_at"] <= cached["retry_at"]
    finally:
        library.close()


def test_legacy_offsets_bind_once_only_to_compatible_spotify_tracks(tmp_path, simulated):
    store = Store(tmp_path / "library.db")
    with store.transaction() as db:
        db.executemany("INSERT INTO legacy_offsets VALUES(?,?,?)", [
            ("Chrome|Artist|Song", "", 500),
            ("Spotify.exe|Artist|Song", "spotify", -250),
        ])
    service = Library(store)
    try:
        track = observation("spotify", "", app="Spotify.exe")
        original = ready(service, track)
        assert original["offset_ms"] == -250
        assert ready(service, track | {"duration": 270})["offset_ms"] == 0
        assert ready(service, observation())["offset_ms"] == 0
        store.set_offset(original["track_id"], dict(
            expected_revision=1, offset_ms=0, operation_id="reset"))
        assert ready(service, track)["offset_ms"] == 0
    finally:
        service.close()


def test_native_spotify_reuses_v1_track_recording_and_offset_across_jitter(tmp_path, simulated):
    path = tmp_path / "library.db"
    legacy = observation("spotify", "", app="Spotify.exe", duration=185.95)
    library = Library(Store(path))
    try:
        original = ready(library, legacy)
        track = original["track_id"]
        assert track == source_track_key(legacy)
        library.store.set_offset(track, dict(offset_ms=1250, expected_revision=0,
                                             operation_id="legacy-edit"))
    finally:
        library.close()
    # Reopen an actual v1 source_tracks layout. Its observations have no track_number.
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX spotify_editions")
        db.execute("ALTER TABLE source_tracks DROP COLUMN spotify_key")
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO legacy_offsets VALUES(?,?,?)", (
            "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify|Artist|Song", "spotify", -500))

    library = Library(Store(path))
    try:
        replay = legacy | dict(app="SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
                               duration=186.15, track_number=2)
        answer = ready(library, replay)
        assert (answer["track_id"], answer["offset_ms"], answer["revision"]) == (track, 1250, 1)
        assert answer["lyrics"] == original["lyrics"] and answer["cover"] == original["cover"]
        assert simulated.calls == 1
        assert ready(library, legacy)["track_id"] == track
        with library.store.transaction(write=False) as db:
            assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM legacy_offset_bindings").fetchone()[0] == 0
            stored = json.loads(db.execute("SELECT observation FROM source_tracks").fetchone()[0])
            assert stored["duration"] == 185.95 and stored["track_number"] == 2
        # Calibration remains relative to the original reading, even after several replays.
        different = ready(library, legacy | {"duration": 187.1, "track_number": 2})
        assert different["track_id"] != track and different["offset_ms"] == 0
    finally:
        library.close()


def test_spotify_collisions_keep_editions_and_existing_adjustments_separate(tmp_path, simulated):
    service = Library(Store(tmp_path / "library.db"))
    try:
        track = observation("spotify", "", app="Spotify", track_number=2)
        first = ready(service, track)
        second = ready(service, track | {"track_number": 7})
        assert first["track_id"] != second["track_id"]
        for result, value in ((first, 250), (second, -500)):
            service.store.set_offset(result["track_id"], dict(
                expected_revision=0, offset_ms=value, operation_id=str(value)))
        calls = simulated.calls
        ambiguous = ready(service, track | {"track_number": 0, "duration": 185.1})
        assert ambiguous["track_id"] is None and ambiguous["identity_ambiguous"] is True
        assert ambiguous["lyrics"] is None and ambiguous["cover"] is None
        assert ready(service, track)["offset_ms"] == 250
        assert ready(service, track | {"track_number": 7})["offset_ms"] == -500
        assert simulated.calls == calls
        with service.store.transaction(write=False) as db:
            assert db.execute("SELECT count(*) FROM source_tracks").fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 2
    finally:
        service.close()


def test_spotify_overlapping_legacy_rows_remain_ambiguous_even_on_exact_duration(tmp_path):
    store = Store(tmp_path / "library.db")
    request = observation("spotify", "", app="Spotify")
    for duration, value in [(185.5, 700), (185.9, -250)]:
        old = request | {"duration": duration}
        store.register(old)
        store.set_offset(source_track_key(old), dict(expected_revision=0, offset_ms=value,
                                                      operation_id=str(value)))
    assert store.register(request | {"duration": 185.5, "track_number": 2}) is None
    with store.transaction(write=False) as db:
        offsets = [r[0] for r in db.execute("SELECT offset_ms FROM source_tracks")]
        assert sorted(offsets) == [-250, 700]


def test_pending_native_spotify_requests_do_not_register_or_fetch(tmp_path, simulated):
    library = Library(Store(tmp_path / "library.db"))
    try:
        pending = observation("spotify", "", app="Spotify", duration=0, track_number=0)
        for artist, title in [("Artist", "Song"), ("", "")]:
            status, answer = library.resolve(pending | {"artist": artist, "title": title})
            assert status == 200 and answer["identity_pending"]
            assert answer["track_id"] is None
            assert answer["lyrics"] is None and answer["cover"] is None
        with library.store.transaction(write=False) as db:
            assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0
        assert simulated.calls == 0
    finally:
        library.close()


def test_warm_spotify_resolution_reads_through_a_wal_writer(tmp_path, simulated):
    library = Library(Store(tmp_path / "library.db"))
    try:
        native = observation("spotify", "", app="Spotify", duration=184.95, track_number=2)
        expected = ready(library, native)
        with library.store.transaction():
            assert library.resolve(native | {"duration": 185.15}) == (200, expected)
        assert simulated.calls == 1
    finally:
        library.close()


def test_simultaneous_native_spotify_first_plays_register_one_edition(tmp_path):
    store = Store(tmp_path / "library.db")
    request = observation("spotify", "", app="Spotify.exe", track_number=2)
    start = threading.Barrier(4)

    def register(duration):
        start.wait(3)
        return store.register(request | {"duration": duration})

    with ThreadPoolExecutor(max_workers=4) as pool:
        tickets = list(pool.map(register, (184.96, 185.05, 185.1, 185.2)))
    assert len(set(tickets)) == 1
    with store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM source_tracks").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 1


def test_unnamed_instagram_reel_never_queries_for_a_song_called_instagram(tmp_path, simulated):
    library = Library(Store(tmp_path / "library.db"))
    try:
        reel = observation("instagram", "abc", title="Instagram", artist="", album="")
        data = ready(library, reel)
        assert data["track_id"] and data["lyrics"] is None and simulated.calls == 0
        assert data["cover"] is None and not data["release"]["title"]
    finally:
        library.close()


def test_http_token_required_and_offset_zero_is_a_revision(tmp_path, simulated):
    library = Library(Store(tmp_path / "library.db"))
    token = secrets.token_urlsafe()
    httpd = make_server(library, token, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def call(method, path, body=None, auth=token):
        conn = HTTPConnection(*httpd.server_address, timeout=3)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, {
                "Authorization": f"Bearer {auth}", "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        assert call("POST", "/v1/resolve", {}, auth="wrong")[0] == 401
        assert call("POST", "/v1/resolve", {"unknown": 1})[0] == 400
        status, pending = call("POST", "/v1/resolve", observation())
        assert status == 202
        ready(library, observation())
        status, result = call("GET", "/v1/jobs/" + pending["job_id"])
        assert status == 200
        from test_artwork import encoded

        upload = dict(request=observation(), cover=base64.b64encode(encoded(40, 40)).decode())
        assert call("PUT", "/v1/player-cover", upload, auth="wrong")[0] == 401
        assert call("PUT", "/v1/player-cover", dict(upload, cover="eA=="))[0] == 400
        assert call("PUT", "/v1/player-cover",
                    dict(upload, request=observation(external="")))[0] == 409
        assert call("PUT", "/v1/player-cover", upload)[0] == 200
        assert call("PUT", "/v1/player-cover", upload)[0] == 200
        assert ready(library, observation())["cover"] == result["cover"]  # catalogue still wins
        path = "/v1/source-tracks/" + result["track_id"] + "/offset"
        assert call("GET", path) == (200, {"revision": 0, "offset_ms": 0})
        edit = dict(offset_ms=-250, expected_revision=0, operation_id="edit")
        assert call("PUT", path, edit) == call("PUT", path, edit) == (
            200, {"revision": 1, "offset_ms": -250})
        assert call("PUT", path, dict(offset_ms=0, expected_revision=1, operation_id="reset")) == (
            200, {"revision": 2, "offset_ms": 0})
    finally:
        httpd.shutdown()
        thread.join()
        httpd.server_close()
        library.close()


def test_delayed_player_cover_does_not_rebind_updated_video_metadata(tmp_path):
    from lyrica.library.contract import recording_key

    store = Store(tmp_path / "pi.db")
    first = observation(title="Old metadata")
    current = observation(title="Corrected metadata")
    store.register(first)
    store.register(current)
    assert store.save_player_cover(first, b"old image")
    assert not store.save_player_cover(dict(first, title="Unknown observation"), b"unbound")
    with store.transaction(write=False) as db:
        assert db.execute("SELECT recording FROM source_tracks").fetchone()[0] == recording_key(
            current)


def test_http_readers_progress_while_an_independent_writer_holds_the_wal(tmp_path, simulated):
    store = Store(tmp_path / "library.db")
    library = Library(store)
    request = observation()
    result = ready(library, request)
    finished = store.register(normalize_request(request))
    pending = store.register(observation(external="bbbbbbbbbbb", title="pending"))
    store.poll(pending)  # Simulate a worker with a valid lease.
    unclaimed = store.register(observation(external="ccccccccccc", title="unclaimed"))
    token = secrets.token_urlsafe()
    httpd = make_server(library, token, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def call(path, body=None):
        conn = HTTPConnection(*httpd.server_address, timeout=4)
        try:
            conn.request("POST" if body else "GET", path, json.dumps(body) if body else None,
                         {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Retry-After")
        finally:
            conn.close()

    writer = sqlite3.connect(store.path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE source_tracks SET offset_ms=500")
        assert call("/v1/jobs/" + finished)[:2] == (200, result)
        assert call("/v1/resolve", request)[:2] == (200, result)
        assert call("/v1/jobs/" + pending)[0] == 202
        offset = "/v1/source-tracks/" + result["track_id"] + "/offset"
        assert call(offset)[:2] == (200, {"revision": 0, "offset_ms": 0})
        status, _, retry_after = call("/v1/jobs/" + unclaimed)
        assert status == 503 and int(retry_after) > 0
        writer.rollback()
        assert call("/v1/jobs/" + unclaimed)[0] == 202
    finally:
        writer.close()
        httpd.shutdown()
        thread.join()
        httpd.server_close()
        library.close()


def test_two_clients_refresh_content_and_reject_wrong_library(tmp_path, monkeypatch):
    from lyrica.library.client import LibraryClient, request_json, verify_library

    path = tmp_path / "server.sqlite"
    identity = Store(path).library_id
    lib = Library(Store(path), video_cuts=True)
    monkeypatch.setattr(providers, "fetch_for_candidates", lambda *a, **kw: hit().lyrics)
    monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **kw: b"cover")
    monkeypatch.setattr(artwork, "identify", lambda *a: artwork.Release("Artist", "Song"))
    monkeypatch.setattr(sponsorblock, "cuts_for", lambda _: sponsorblock.Cuts(()))
    req = observation()
    with make_server(lib, "token", 0) as http:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}"
        a, b = [LibraryClient(url, "token", tmp_path / d, library_id=identity) for d in "ab"]
        try:
            assert verify_library(url, "token") == identity
            with pytest.raises(OSError):
                verify_library(url, "wrong-token")
            cancel = threading.Event()
            first, _ = a._resolve(req, cancel)
            second, _ = b._resolve(req, cancel)
            assert first["content_version"] == second["content_version"]
            target = "/v1/source-tracks/" + first["track_id"] + "/offset"
            edit = dict(expected_revision=0, offset_ms=750, operation_id="test-operation")
            with pytest.raises(OSError):
                request_json(url, "token", "PUT", target, edit, "0" * 32)
            assert a._api("PUT", target, edit)[0] == 200
            refreshed, content = b._resolve(req, cancel, cached=second)
            assert content is None and b.store.offset(req) == 750
            monkeypatch.setattr(sponsorblock, "cuts_for", lambda _: sponsorblock.Cuts(((0, 1),)))
            updated, content = b._resolve(req, cancel, cached=refreshed)
            assert content.cuts.spans == ((0, 1),)
            assert updated["content_version"] != first["content_version"]
            assert updated["revision"] == refreshed["revision"]
        finally:
            a.close()
            b.close()
            http.shutdown()
            lib.close()
