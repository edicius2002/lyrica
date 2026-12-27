"""Opt-in transfer of complete library answers and digest-addressed covers."""

import base64
import hashlib
import threading
from types import SimpleNamespace

import pytest
import requests

from lyrica.library.client import LibraryClient
from lyrica.library.server import Library, make_server
from lyrica.library.store import Store
from lyrica.lyrics import Lyrics
from lyrica.providers.cache import _lyrics_payload

SONG = dict(source="youtube", external_id="abcdefghijk", app="Chrome", title="Song",
            artist="Artist", album="Album", duration=185)
COVER = b"test sleeve" * 4096
DIGEST = hashlib.sha256(COVER).hexdigest()


def lyrics(label):
    return _lyrics_payload(Lyrics(lines=[(i, label) for i in range(100)], synced=True))


@pytest.fixture
def api(tmp_path):
    store = Store(tmp_path / "library.sqlite")
    ticket = store.register(SONG)
    _, (recording, owner, _, _) = store.poll(ticket)
    store.finish(recording, owner, lyrics("first"), {}, COVER, 0)
    library = Library(store)
    with make_server(library, "test", 0) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{http.server_port}"
        client = LibraryClient(url, "test", tmp_path, library_id=store.library_id)
        try:
            yield SimpleNamespace(client=client, store=store, ticket=ticket, url=url,
                                  cancelled=threading.Event())
        finally:
            client.close()
            http.shutdown()
            thread.join()
            library.close()


def test_opt_in_keeps_inline_clients_and_authenticates_cover_route(api):
    auth = {"Authorization": "Bearer test", "X-Lyrica-Library": api.store.library_id}
    job = api.url + "/v1/jobs/" + api.ticket
    legacy = requests.get(job, headers=auth, timeout=3).json()
    assert base64.b64decode(legacy["cover"]) == COVER and "cover_hash" not in legacy
    headers = auth | {"X-Lyrica-Cover": "separate", "Accept-Encoding": "gzip"}
    meta = requests.get(job, headers=headers, timeout=3)
    assert meta.headers["Content-Encoding"] == "gzip"
    assert meta.json()["cover"] is None and meta.json()["cover_hash"] == DIGEST
    assert meta.json()["lyrics"] == legacy["lyrics"]
    assert int(meta.headers["Content-Length"]) < len(meta.content)
    route = api.url + "/v1/covers/" + DIGEST
    assert requests.get(route, timeout=3).status_code == 401
    wrong = auth | {"X-Lyrica-Library": "wrong"}
    assert requests.get(route, headers=wrong, timeout=3).status_code == 412
    for path in ("bad", "0" * 64):
        bad = requests.get(api.url + "/v1/covers/" + path, headers=auth, timeout=3)
        assert bad.status_code == 404
    image = requests.get(route, headers=auth, timeout=3)
    assert image.status_code == 200 and image.headers["X-Lyrica-Library"] == api.store.library_id
    assert image.json()["cover"] == legacy["cover"]


def test_ready_lyrics_arrive_before_art_and_use_the_right_source(api, monkeypatch):
    previews = []
    get = api.store.cover

    def cover(digest):
        assert previews and previews[0]["_origin"] == "library"
        assert previews[0]["lyrics"]["lines"][0] == [0, "first"]
        assert previews[0]["cover"] is None
        return get(digest)

    monkeypatch.setattr(api.store, "cover", cover)
    reply, content = api.client._resolve(SONG, api.cancelled, previews.append)
    assert content.cover == COVER and content.origin == "library"
    assert api.client.store.cached(SONG) == reply
    assert "_origin" not in reply


def test_changed_lyrics_reuse_cached_image_and_unchanged_refresh(api, monkeypatch):
    reply, _ = api.client._resolve(SONG, api.cancelled)
    original = api.client._api

    def without_cover(method, path, *args):
        assert not path.startswith("/v1/covers/")
        return original(method, path, *args)

    monkeypatch.setattr(api.client, "_api", without_cover)
    # A different content version forces a full metadata response.
    cached = reply | {"content_version": "old", "lyrics": lyrics("old")}
    api.client.store.remember(SONG, cached, content=True)
    updated, content = api.client._resolve(SONG, api.cancelled, cached=cached)
    assert content.cover == COVER and content.lyrics.lines[0] == (0, "first")
    assert api.client._resolve(SONG, api.cancelled, cached=updated)[1] is None


def test_failed_cover_preserves_complete_copy_and_rejects_bad_bytes(api, monkeypatch):
    reply, _ = api.client._resolve(SONG, api.cancelled)
    cached = reply | dict(content_version="old", lyrics=lyrics("old"),
                          cover=base64.b64encode(b"previous").decode())
    api.client.store.remember(SONG, cached, content=True)
    previews = []
    monkeypatch.setattr(api.store, "cover", lambda digest: b"mismatch")
    with pytest.raises(OSError, match="mismatched"):
        api.client._resolve(SONG, api.cancelled, previews.append, cached=cached)
    assert previews[0]["lyrics"]["lines"][0] == [0, "first"]
    assert api.client.store.cached(SONG)["cover"] == cached["cover"]
    assert api.client.store.cached(SONG)["content_version"] == "old"


def test_missing_cover_retains_new_lyrics_offline_and_recovers(api, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(api.store, "cover", lambda digest: b"wrong")
        with pytest.raises(OSError, match="mismatched"):
            api.client._resolve(SONG, api.cancelled)
    cached = api.client.store.cached(SONG)
    assert cached["lyrics"] and cached["content_version"] is None and cached["cover"] is None
    _, content = api.client._resolve(SONG, api.cancelled, cached=cached)
    assert content.cover == COVER


def test_cancel_during_lyrics_preview_does_not_download_art(api, monkeypatch):
    calls = []
    monkeypatch.setattr(api.store, "cover", lambda digest: calls.append(digest) or COVER)
    assert api.client._resolve(SONG, api.cancelled, lambda _: api.cancelled.set()) is None
    assert not calls
