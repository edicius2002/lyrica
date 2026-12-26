"""Offline checks for library calls on the display path."""
import requests

from lyrica import artwork
from lyrica.library import server
from lyrica.library.store import ProviderCache, Store


def test_skipped_candidate_is_retryable_without_a_negative_cache_row(tmp_path):
    store = Store(tmp_path / "library.db")
    cache = ProviderCache(store, "recording", "owner")
    assert cache.read_entry(tmp_path / "unvisited", {}) is None
    retry = server._next_lyrics_retry(cache.entries.values(), 100)
    assert retry == 100 + server.RETRY_BACKOFF_INITIAL_S
    with store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM provider_cache").fetchone()[0] == 0


def test_catalogue_failure_is_shared_for_one_lookup_only(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    calls = []

    def unavailable(url, **kwargs):
        assert url == artwork.SEARCH_URL
        calls.append(kwargs["params"]["term"])
        raise requests.Timeout

    monkeypatch.setattr(artwork.requests, "get", unavailable)
    monkeypatch.setattr(artwork, "fetch_cover_discogs", lambda *_: None)
    for attempt in (1, 2):
        _, cover, retry_at, backoff = server._lookup_artwork([("Artist", "Track")], "", {})
        assert cover is None and retry_at > 0 and backoff > 0
        assert calls == ["Artist Track"] * attempt


def test_catalogue_failure_preserves_other_candidates_and_discogs(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    calls = []

    def unavailable(url, **kwargs):
        calls.append(kwargs["params"]["term"])
        raise requests.Timeout

    monkeypatch.setattr(artwork.requests, "get", unavailable)
    monkeypatch.setattr(artwork, "fetch_cover_discogs",
                        lambda artist, *_: b"cover" if artist == "Band" else None)
    _, data, retry, _ = server._lookup_artwork([("Artist", "Track"), ("Band", "Song")], "", {})
    assert (data, retry) == (b"cover", 0)
    assert calls == ["Artist Track", "Band Song"]


def test_explicit_video_cuts_setting_wins_over_youtube_key(monkeypatch):
    monkeypatch.setenv("LYRICA_YOUTUBE_KEY", "example")
    monkeypatch.delenv("LYRICA_LIBRARY_VIDEO_CUTS", raising=False)
    assert server._video_cuts_enabled()
    monkeypatch.setenv("LYRICA_LIBRARY_VIDEO_CUTS", "0")
    assert not server._video_cuts_enabled()
    monkeypatch.delenv("LYRICA_YOUTUBE_KEY")
    monkeypatch.setenv("LYRICA_LIBRARY_VIDEO_CUTS", "1")
    assert server._video_cuts_enabled()
