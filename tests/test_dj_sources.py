"""Public DJ lookups, bounded retries and sharing between personal devices."""

import json
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from types import SimpleNamespace

import pytest
import requests

from lyrica import dj, dj_cache, dj_catalog, dj_mcp, youtube
from lyrica.library.client import LibraryClient
from lyrica.library.server import Library, make_server
from lyrica.library.store import Store

VIDEO = "abcdefghijk"
KEY = dict(video=VIDEO, seconds=3600, profile="public")
TRACKS = "0:00 A - First\n4:00 B - Second\n8:00 C - Third"


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    for key in ("LYRICA_YOUTUBE_KEY", "LYRICA_DJ_COMMENTS", "LYRICA_DJ_PUBLIC_LISTS",
                "LYRICA_DJ_MCP", "LYRICA_DJ_SHARED_CACHE"):
        monkeypatch.delenv(key, raising=False)
    request = requests.Session.request

    def loopback(session, method, url, **kwargs):
        assert url.startswith("http://127.0.0.1:")
        return request(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", loopback)


def comment(text, video=VIDEO):
    return {"snippet": {"videoId": video,
                        "topLevelComment": {"snippet": {"textDisplay": text}}}}


def test_partial_lookups_are_short_lived_and_never_shared(monkeypatch):
    now = 100
    monkeypatch.setattr(dj_cache, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "Event"))
    monkeypatch.setattr(dj_catalog, "public", lambda *_: (TRACKS, None))
    shared = []
    library = SimpleNamespace(dj_listing=lambda body, write: (404, shared.append(write)))
    assert dj.load(VIDEO, "DJ set", 3600, library=library)
    assert shared == [False]
    assert dj_cache.read(KEY, None)
    now += 900
    assert dj_cache.read(KEY, None) is None


def test_richer_shared_listing_supersedes_local_miss_and_survives_a_late_write():
    expires = int(time.time()) + 600
    rows = [[0, 120, "A", "First"], [120, 240, "B", "Second"]]
    with closing(sqlite3.connect(":memory:")) as db:
        library = SimpleNamespace(
            dj_listing=lambda body, write: dj_cache.exchange(db, body, write=write))
        dj_cache.save(KEY, [], None)
        dj_cache.exchange(db, dict(KEY, rows=rows, expires=expires), write=True)
        dj_cache.exchange(db, dict(KEY, rows=rows[:1], expires=expires + 1), write=True)
        assert dj_cache.read(KEY, library) == rows
        assert dj_cache.read(KEY, None) == rows


def test_paste_timed_columns_without_network():
    text = "1\t0:00\tA\tOpening\tLabel\n4:00\tB\tNext\n8:00\tID\tID"
    assert dj.parse(text, 900) == [
        dj.Segment(0, 240, "A", "Opening"), dj.Segment(240, 480, "B", "Next"),
        dj.Segment(480, 900, "", "")]


def test_metadata_retains_only_timed_lines_until_expiry(monkeypatch):
    now = 100
    monkeypatch.setattr(dj_cache, "time", SimpleNamespace(time=lambda: now))
    calls = []

    def fetch():
        calls.append(1)
        return "Personal note\n1:02 Link - https://example.org\n" + TRACKS, "Public title"

    for at in (100, 100 + 7 * 86400 - 1, 100 + 7 * 86400):
        now = at
        assert dj_cache.metadata(VIDEO, 3600, "api", fetch) == (TRACKS, "Public title")
    assert len(calls) == 2
    assert b"Personal note" not in (dj.directory() / "listings.sqlite").read_bytes()


def test_disabled_cache_and_service_failure_do_not_block_the_local_list(monkeypatch):
    requests_made = []

    def missing(*_a, **_kw):
        requests_made.append(1)
        raise OSError

    library = SimpleNamespace(dj_listing=missing)
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "Title"))
    monkeypatch.setattr(dj_catalog, "public", lambda *_: (TRACKS, ""))
    assert dj.load(VIDEO, "DJ Set", 3600, library=library)
    assert len(requests_made) == 2
    monkeypatch.setenv("LYRICA_DJ_SHARED_CACHE", "0")
    assert dj.load("bbbbbbbbbbb", "DJ Set", 3600, library=library)
    assert len(requests_made) == 2


def test_rate_limit_observes_retry_after(monkeypatch):
    from contextlib import nullcontext

    response = SimpleNamespace(status_code=429, headers={"Retry-After": "900"})
    session = SimpleNamespace(post=lambda *_a, **_kw: nullcontext(response))
    monkeypatch.setattr(dj_mcp, "_retry", {})
    monkeypatch.setattr(dj_mcp, "time", SimpleNamespace(monotonic=lambda: 10))
    with pytest.raises(ValueError):
        dj_mcp._post(session, dj_mcp._WHATS, "tools/call", {}, 2)
    assert dj_mcp._retry[dj_mcp._WHATS] == 910
    assert not dj_mcp._reserve(dj_mcp._WHATS)


def test_comments_stop_at_a_credible_list_and_skip_unrelated_videos(monkeypatch):
    monkeypatch.setenv("LYRICA_YOUTUBE_KEY", "test")
    calls = []

    def get(url, params):
        calls.append(url)
        if url == youtube.VIDEOS_URL:
            assert params["id"] == VIDEO
            return {"items": [{"id": VIDEO, "snippet": {"title": "Original title",
                                                        "description": "No listing"}}]}
        assert url == youtube.COMMENTS_URL and params["videoId"] == VIDEO
        assert params["order"] == "relevance" and params["maxResults"] == 100
        if "pageToken" not in params:
            return {"items": [comment(TRACKS, "aaaaaaaaaaa"),
                              comment("0:00 A - One\n0:01 B - Two\n0:02 C - Three")],
                    "nextPageToken": "second"}
        assert params["pageToken"] == "second"
        return {"items": [comment(TRACKS + "\nContact me @private")], "nextPageToken": "third"}

    monkeypatch.setattr(youtube, "_get", get)
    for _ in range(2):
        songs = dj.load(VIDEO, "DJ set", 3600)
        assert [song.title for song in songs] == ["First", "Second", "Third"]
    assert calls == [youtube.VIDEOS_URL, youtube.COMMENTS_URL, youtube.COMMENTS_URL]
    assert b"@private" not in (dj.directory() / "listings.sqlite").read_bytes()


def test_comments_are_optional_and_bounded(monkeypatch):
    calls = []

    def get(_url, params):
        calls.append(params)
        return {"items": [comment(TRACKS)], "nextPageToken": "next"}

    monkeypatch.setattr(youtube, "_get", get)
    assert not list(youtube.comment_pages(VIDEO))
    monkeypatch.setenv("LYRICA_YOUTUBE_KEY", "test")
    assert not list(youtube.comment_pages("../bad"))
    monkeypatch.setenv("LYRICA_DJ_COMMENTS", "0")
    assert not list(youtube.comment_pages(VIDEO))
    assert not calls
    monkeypatch.delenv("LYRICA_DJ_COMMENTS")
    assert list(youtube.comment_pages(VIDEO)) == [[TRACKS], [TRACKS]]
    assert len(calls) == 2


def test_whats_only_verifies_matching_video_clock_and_exact_timed_credits(monkeypatch):
    entry = dict(start_seconds=0, artist="A", title="First", status="identified",
                 verified=True, approximate=False)
    info = dict(video_id=VIDEO, duration="1:00:00")
    data = dict(video_id=VIDEO, found=True, set=info, tracks=[
        entry, dict(entry, start_seconds=40, verified=False),
        dict(entry, start_seconds=50, approximate=True),
        dict(entry, start_seconds=None), dict(entry, start_seconds=60, title="https://bad")])

    def call(host, tool, args):
        assert host == "https://whatstheid.com/mcp" and tool == "get_set_tracklist"
        assert args == {"set": VIDEO}
        return {"structuredContent": data}

    monkeypatch.setattr(dj_mcp, "_call", call)
    songs = dj.parse(dj_catalog._public(VIDEO, 3600), 3600)
    assert songs[0] == dj.Segment(0, 40, "A", "First")
    assert not any(song.title for song in songs[1:])
    assert dj_catalog._public(VIDEO, 3500) is None
    info["video_id"] = "xxxxxxxxxxx"
    assert dj_catalog._public(VIDEO, 3600) is None


def test_setdigger_search_only_supplies_safe_slug_candidates(monkeypatch):
    slugs = []

    def page(video, duration, slug):
        slugs.append(slug)
        assert video == VIDEO and duration == 3600
        return TRACKS if slug == "right" else ""

    def call(host, tool, args):
        assert host == "https://mcp.setdigger.com/mcp" and tool == "search_setlists"
        assert args["query"] == "Guest"
        return {"content": [{"type": "text", "text": (
            "https://wrong.example/setlists/bad\nhttps://www.setdigger.com/setlists/../bad\n"
            "  https://www.setdigger.com/setlists/right?utm_source=mcp")}]}

    monkeypatch.setattr(dj_catalog, "_setdigger_page", page)
    monkeypatch.setattr(dj_mcp, "_call", call)
    assert dj_catalog._setdigger(VIDEO, 3600, "Guest at Club") == TRACKS
    assert slugs == ["guest-at-club", "right"]


def test_mcp_transport_supports_json_and_events_with_limits(monkeypatch):
    data = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"ok": True}}).encode()
    for mime, lines in [("application/json", [data]),
                        ("text/event-stream", [b"event: message", b"data: " + data, b""])]:
        response = SimpleNamespace(headers={"Content-Type": mime},
                                   iter_lines=lambda chunk_size, stream=lines: iter(stream))
        assert dj_mcp._result(response, 2) == {"ok": True}
        with pytest.raises(ValueError):
            dj_mcp._result(response, 1)
    monkeypatch.setattr(dj_mcp, "_MAX_BYTES", 10)
    with pytest.raises(ValueError):
        dj_mcp._result(response, 2)


def test_mcp_minute_and_hour_limits_are_independent_per_service(monkeypatch):
    now = 0
    monkeypatch.setattr(dj_mcp, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(dj_mcp, "_calls", {dj_mcp._WHATS: deque(), dj_mcp._DIGGER: deque()})
    monkeypatch.setattr(dj_mcp, "_retry", {})
    for _ in range(10):
        assert all(dj_mcp._reserve(dj_mcp._WHATS) for _ in range(10))
        assert not dj_mcp._reserve(dj_mcp._WHATS)
        now += 60
    assert not dj_mcp._reserve(dj_mcp._WHATS)
    assert dj_mcp._reserve(dj_mcp._DIGGER)
    now = 3600
    assert dj_mcp._reserve(dj_mcp._WHATS)


def test_confirmed_miss_expires_and_cannot_block_chapters_or_a_new_key(monkeypatch):
    now = 1000
    calls = []
    monkeypatch.setattr(dj_cache, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "Event"))
    monkeypatch.setattr(dj_catalog, "public", lambda *_: calls.append(1) or ("", ""))
    assert not dj.load(VIDEO, "DJ set", 3600)
    assert not dj.load(VIDEO, "DJ set", 3600)
    assert dj.load(VIDEO, "DJ set", 3600, TRACKS)
    assert calls == [1]
    now += 6 * 3600
    assert not dj.load(VIDEO, "DJ set", 3600)
    assert calls == [1, 1]
    monkeypatch.setenv("LYRICA_YOUTUBE_KEY", "test")
    monkeypatch.setattr(youtube, "metadata_for", lambda _: (TRACKS, "Title"))
    assert len(dj.load(VIDEO, "DJ set", 3600)) == 3


def test_transient_miss_and_disabled_providers_do_not_create_negative_cache(monkeypatch):
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "Event"))
    monkeypatch.setattr(dj_catalog, "public", lambda *_: (None, ""))
    assert not dj.load(VIDEO, "DJ set", 3600)
    assert dj_cache.read(KEY, None) is None
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "0")
    assert not dj.load(VIDEO, "DJ set", 3600, library=object())
    assert dj_cache.read(KEY, None) is None


def test_two_devices_share_public_timing_but_not_private_imports(tmp_path, monkeypatch):
    service = Library(Store(tmp_path / "library.sqlite"))
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "Event"))
    with make_server(service, "test", 0) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{http.server_port}"
        clients = [LibraryClient(endpoint, "test", tmp_path / name) for name in ("one", "two")]
        try:
            monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path / "one"))
            monkeypatch.setattr(dj_catalog, "public", lambda *_: (TRACKS, ""))
            expected = dj.load(VIDEO, "DJ set", 3600, library=clients[0])
            assert len(expected) == 3
            (dj.directory() / f"{VIDEO}.txt").write_text("0:00 My - Private", encoding="utf8")
            assert dj.load(VIDEO, "DJ set", 3600, library=clients[0])[0].title == "Private"
            monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path / "two"))
            monkeypatch.setattr(dj_catalog, "public", lambda *_: pytest.fail("repeat lookup"))
            assert dj.load(VIDEO, "DJ set", 3600, library=clients[1]) == expected
            assert dj_cache.read(dict(KEY, seconds=3500), clients[1]) is None
            assert dj_cache.read(KEY, None)
        finally:
            for client in clients:
                client.close()
            http.shutdown()
            thread.join()
            service.close()


def test_cache_rejects_private_fields_invalid_rows_and_overlong_lifetimes():
    now = int(time.time())
    body = dict(KEY, rows=[[0, 3600, "A", "One"]], expires=now + 60)
    with closing(sqlite3.connect(":memory:")) as db:
        for invalid in [dict(audio="private"), dict(seconds=True), dict(video="../bad"),
                        dict(rows=[[0, 3600, "A", "https://bad"]]),
                        dict(rows=[[0, 130, "A", "One"], [120, 180, "B", "Two"]]),
                        dict(expires=now + 8 * 86400)]:
            with pytest.raises(ValueError):
                dj_cache.exchange(db, body | invalid, write=True)
        dj_cache.exchange(db, body, write=True)
        dj_cache.exchange(db, dict(body, rows=[]), write=True)
        assert dj_cache.exchange(db, KEY, write=False) == (200, body)
