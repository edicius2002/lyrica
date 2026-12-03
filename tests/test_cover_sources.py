"""Choosing a cover, and keeping the token out of everything (offline)."""
import pytest
import requests

from lyrica import artwork
from lyrica.artwork import _closest, discogs_token, fetch_cover_discogs


class FakeResponse:
    def __init__(self, payload=None, content=b"", status=200):
        self._payload, self.content, self.status_code = payload, content, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


# --- matching ---------------------------------------------------------------

def test_the_right_track_is_chosen():
    results = [{"artistName": "The Weeknd", "trackName": "Blinding Lights",
                "collectionName": "After Hours"}]
    assert _closest(results, "The Weeknd", "Blinding Lights", "After Hours") is results[0]


def test_a_stranger_is_rejected_rather_than_shown():
    # Someone else's cover over your lyrics is worse than the small correct one
    # already on screen.
    results = [{"artistName": "Someone Else", "trackName": "A Different Song"}]
    assert _closest(results, "The Weeknd", "Blinding Lights", "") is None


def test_a_title_match_alone_is_not_enough():
    # Songs share titles constantly.
    results = [{"artistName": "A Cover Band", "trackName": "Blinding Lights"}]
    assert _closest(results, "The Weeknd", "Blinding Lights", "") is None


def test_no_results_matches_nothing():
    assert _closest([], "A", "B", "") is None


def test_album_cannot_compensate_for_artist_mismatch():
    records = [{'artistName': 'Queensryche', 'trackName': 'Song',
                'collectionName': 'Album'}]
    assert _closest(records, 'Queen', 'Song', 'Album') is None


def test_cover_vevo_matching_requires_context():
    from lyrica.artist_names import ArtistReading
    records = [{'artistName': 'Billie Eilish', 'trackName': 'Song'}]
    assert _closest(records, 'BillieEilish', 'Song', '') is None
    assert _closest(records, 'BillieEilish', 'Song', '', artist_reading=ArtistReading(
        'BillieEilish', 'BillieEilishVEVO', 'vevo')) is records[0]


def test_cached_match_is_revalidated(tmp_path, monkeypatch):
    import hashlib
    import json
    monkeypatch.setattr(artwork, '_match_dir', lambda: tmp_path)
    digest = hashlib.sha1(b'queen|song|album', usedforsecurity=False).hexdigest()
    path = tmp_path / (digest + '.json')
    path.write_text(json.dumps({'artistName': 'Queensryche', 'trackName': 'Song',
                               'collectionName': 'Album', '_score': 5}), encoding='utf-8')
    monkeypatch.setattr(artwork.requests, 'get', lambda *a, **k: FakeResponse(payload={
        'results': [{'artistName': 'Queen', 'trackName': 'Song', 'collectionName': 'Album'}]}))
    assert artwork._apple_match('Queen', 'Song', 'Album')['artistName'] == 'Queen'


# --- the token --------------------------------------------------------------

def test_no_token_means_the_source_is_simply_absent(monkeypatch):
    monkeypatch.delenv("LYRICA_DISCOGS_TOKEN", raising=False)
    assert discogs_token() == ""
    assert fetch_cover_discogs("A", "B") is None


def test_a_blank_token_counts_as_absent(monkeypatch):
    # Set-but-empty is how a shell reports an unset variable often enough that
    # treating it as real would send an unauthenticated request every track.
    monkeypatch.setenv("LYRICA_DISCOGS_TOKEN", "   ")
    assert discogs_token() == ""


def test_the_token_never_reaches_the_network_without_being_asked(monkeypatch):
    monkeypatch.delenv("LYRICA_DISCOGS_TOKEN", raising=False)

    def explode(*a, **k):
        raise AssertionError("no request should be made without a token")

    monkeypatch.setattr(artwork.requests, "get", explode)
    assert fetch_cover_discogs("A", "B") is None


def test_the_token_is_sent_as_a_header_not_a_query_parameter(monkeypatch):
    # A URL ends up in logs, proxies and error messages; a header does not.
    seen = {}

    def fake_get(url, params=None, headers=None, **kwargs):
        seen["params"] = params or {}
        seen["headers"] = headers or {}
        return FakeResponse(payload={"results": []})

    monkeypatch.setenv("LYRICA_DISCOGS_TOKEN", "secret-value")
    monkeypatch.setattr(artwork.requests, "get", fake_get)
    fetch_cover_discogs("A", "B")

    assert "secret-value" not in str(seen["params"])
    assert "secret-value" in seen["headers"].get("Authorization", "")


# --- responses --------------------------------------------------------------

@pytest.fixture
def wired(monkeypatch):
    state = {"results": [], "image": b"binary-image-data"}

    def fake_get(url, params=None, headers=None, **kwargs):
        if url == artwork.DISCOGS_URL:
            return FakeResponse(payload={"results": state["results"]})
        return FakeResponse(content=state["image"])

    monkeypatch.setenv("LYRICA_DISCOGS_TOKEN", "t")
    monkeypatch.setattr(artwork.requests, "get", fake_get)
    return state


def test_a_release_with_a_scan_returns_its_image(wired):
    wired["results"] = [{"title": "A - B", "cover_image": "https://example.invalid/cover.jpg"}]
    assert fetch_cover_discogs("A", "B") == b"binary-image-data"


def test_the_placeholder_icon_is_skipped(wired):
    # Discogs serves a generic record icon when a release has no scan at all.
    wired["results"] = [{"title": "A - B", "cover_image": "https://example.invalid/spacer.gif"},
                        {"title": "A - B", "cover_image": "https://example.invalid/real.jpg"}]
    assert fetch_cover_discogs("A", "B") == b"binary-image-data"


def test_releases_without_any_image_are_a_miss(wired):
    wired["results"] = [{"cover_image": ""}, {}]
    assert fetch_cover_discogs("A", "B") is None


def test_a_network_failure_says_so_rather_than_answering(monkeypatch):
    # Not a miss: a miss is believed for a fortnight, and a dropped connection
    # is not evidence that nobody has the cover.
    monkeypatch.setenv("LYRICA_DISCOGS_TOKEN", "t")
    monkeypatch.setattr(artwork.requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    with pytest.raises(artwork.Unreachable):
        fetch_cover_discogs("A", "B")


def test_discogs_image_outage_does_not_create_a_negative_cover_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_DISCOGS_TOKEN", "t")
    monkeypatch.setattr(artwork, "cover_dir", lambda: tmp_path)
    monkeypatch.setattr(artwork, "fetch_cover", lambda *a, **kw: None)
    image = FakeResponse(status=503)

    def get(url, **kwargs):
        if url == artwork.DISCOGS_URL:
            return FakeResponse({"results": [{"title": "A - B", "cover_image": "https://x/img"}]})
        return image

    monkeypatch.setattr(artwork.requests, "get", get)
    with pytest.raises(artwork.Unreachable):
        artwork.best_cover_for_candidates([("A", "B")], raise_on_unreachable=True)
    image = FakeResponse(content=b"scan")
    assert artwork.best_cover_for_candidates([("A", "B")]) == b"scan"


# --- the order the sources are asked in -------------------------------------

@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(artwork, "cover_dir", lambda: tmp_path)


def test_the_quicker_source_is_asked_first(isolated_cache, monkeypatch):
    # Timed on four tracks: Apple answered in 339-925 ms against Discogs'
    # 1086-1198 ms, and where both answered Apple returned the larger image
    # twice of three — once by fifteen times, 166 KB against 11 KB.
    asked = []
    monkeypatch.setattr(artwork, "fetch_cover",
                        lambda *a, **k: asked.append("apple") or b"apple bytes")
    monkeypatch.setattr(artwork, "fetch_cover_discogs",
                        lambda *a, **k: asked.append("discogs") or b"discogs bytes")
    got = artwork.best_cover("Daft Punk", "Aerodynamic", "Discovery")
    assert got == b"apple bytes"
    assert asked == ["apple"], "the slower source should not have been asked"


def test_the_slower_source_covers_what_the_quicker_one_misses(isolated_cache,
                                                              monkeypatch):
    # The one track of four Apple had no cover for at all was a Latin release
    # Discogs answered with 97 KB. That is the whole reason it stays in the
    # cascade rather than being dropped for being slower.
    monkeypatch.setattr(artwork, "fetch_cover", lambda *a, **k: None)
    monkeypatch.setattr(artwork, "fetch_cover_discogs",
                        lambda *a, **k: b"discogs bytes")
    got = artwork.best_cover("Aventura", "Todavia", "God's Project")
    assert got == b"discogs bytes"


# --- naming the track from the catalogue ------------------------------------

def test_a_partial_title_cannot_supply_a_different_recordings_picture():
    results = [{"artistName": "The Weeknd", "trackName": "Blinding Lights (Remix)"}]
    match = artwork._closest(results, "The Weeknd", "Blinding Lights", "")
    assert match is None


def test_same_song_on_a_different_release_cannot_supply_the_picture():
    results = [{"artistName": "Artist", "trackName": "Song", "collectionName": "Compilation"}]
    assert _closest(results, "Artist", "Song", "Original album") is None


def test_album_match_accepts_omitted_accents_but_keeps_edition_labels():
    from lyrica.artwork import _closest

    song = dict(artistName="Arcángel", trackName="Pa' Que La Pases Bien",
                collectionName="El Fenómeno")
    assert _closest([song], "Arcangel", song["trackName"], "El Fenomeno") == song
    assert _closest([song], "Arcangel", song["trackName"], "El Fenomeno (Deluxe)") is None


def test_player_without_album_does_not_pick_between_competing_releases():
    single = {"artistName": "Artist", "trackName": "Song", "collectionName": "Single"}
    album = dict(single, collectionName="Album")
    assert _closest([single, album], "Artist", "Song", "") is None
    assert _closest([single, album], "Artist", "Song", "Album") is album


def test_a_shared_guest_cannot_supply_another_artists_cover():
    results = [{"artistName": "Other feat. Guest", "trackName": "Song"}]
    assert _closest(results, "Artist feat. Guest", "Song", "") is None


def test_cover_search_keeps_the_remaster_year_removed_from_the_card(monkeypatch):
    from lyrica.sessions import Snapshot

    calls = []
    monkeypatch.setattr(artwork, "best_cover", lambda a, t, *args, **kw: calls.append(t))
    song = Snapshot(artist="Artist", title="Song (2011 Remaster)")
    artwork.best_cover_for_candidates(song.search_candidates())
    assert calls == ["Song (2011 Remaster)"]


def test_discogs_rejects_an_unrelated_release(wired):
    wired["results"] = [{"title": "A - B remix", "cover_image": "https://x/wrong"}]
    assert fetch_cover_discogs("A", "B") is None


def test_an_exact_match_renames_the_song(monkeypatch):
    results = [{"artistName": "Tiago PZK & Myke Towers", "trackName": "Traductor",
                "collectionName": "Gotti"}]
    match = artwork._closest(results, "Tiago PZK", "Traductor", "")
    monkeypatch.setattr(artwork, "_apple_match", lambda *a, **k: match)
    named = artwork.identify([("Tiago PZK", "Traductor")])
    assert (named.artist, named.title, named.album) == \
        ("Tiago PZK & Myke Towers", "Traductor", "Gotti")


def test_naming_walks_the_readings_like_the_cover_does(monkeypatch):
    asked = []

    def match(artist, title, album=""):
        asked.append(artist)
        if artist != "Billie Eilish":
            return None
        return {"artistName": "Billie Eilish", "trackName": "CHIHIRO",
                "collectionName": "HIT ME HARD AND SOFT", "_score": 5.0}

    monkeypatch.setattr(artwork, "_apple_match", match)
    named = artwork.identify([("BillieEilishVEVO", "Billie Eilish - CHIHIRO"),
                              ("Billie Eilish", "CHIHIRO")])
    assert named.album == "HIT ME HARD AND SOFT"
    assert asked == ["BillieEilishVEVO", "Billie Eilish"]


def test_a_source_that_cannot_be_reached_does_not_stop_the_next_reading(monkeypatch):
    def match(artist, title, album=""):
        if artist == "BillieEilishVEVO":
            raise artwork.Unreachable
        return {"artistName": "Billie Eilish", "trackName": "CHIHIRO", "_score": 5.0}

    monkeypatch.setattr(artwork, "_apple_match", match)
    assert artwork.identify([("BillieEilishVEVO", "x"), ("Billie Eilish", "y")])


def test_nothing_recognised_names_nothing(monkeypatch):
    monkeypatch.setattr(artwork, "_apple_match", lambda *a, **k: None)
    assert not artwork.identify([("A", "B")])


# --- the search that serves both --------------------------------------------

@pytest.fixture
def isolated_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))


def test_one_search_serves_the_cover_and_the_name(isolated_matches, monkeypatch):
    # Two callers want the same answer. Asking twice would double every track's
    # network cost to learn nothing new.
    searches = []
    hit = {"results": [{"artistName": "Air", "trackName": "La Femme d'Argent",
                        "artworkUrl100": "http://x/100x100.jpg"}]}
    monkeypatch.setattr(artwork.requests, "get",
                        lambda *a, **k: searches.append(1) or FakeResponse(hit))
    artwork._apple_match("Air", "La Femme d'Argent")
    artwork._apple_match("Air", "La Femme d'Argent")
    assert len(searches) == 1


def test_a_track_no_catalogue_has_is_not_asked_about_twice(isolated_matches,
                                                           monkeypatch):
    searches = []
    monkeypatch.setattr(artwork.requests, "get",
                        lambda *a, **k: searches.append(1) or FakeResponse({"results": []}))
    assert artwork._apple_match("Nobody", "Nothing") is None
    assert artwork._apple_match("Nobody", "Nothing") is None
    assert len(searches) == 1


def test_a_search_that_could_not_be_made_is_not_remembered(isolated_matches,
                                                           monkeypatch):
    # A dropped connection says nothing about whether the catalogue has it, and
    # caching it as a miss would be the album-silencing bug in another place.
    searches = []

    def down(*_a, **_k):
        searches.append(1)
        raise requests.ConnectionError()

    monkeypatch.setattr(artwork.requests, "get", down)
    for _ in range(2):
        with pytest.raises(artwork.Unreachable):
            artwork._apple_match("Air", "La Femme d'Argent")
    assert len(searches) == 2


# --- accents are a disagreement between sources, not information -------------

def test_the_cover_is_found_without_the_accents():
    # A browser reports "Despecha" where the catalogue holds "DESPECHÁ". Keeping
    # the accent made those neither equal nor substrings, and the track was lost
    # outright.
    results = [{"artistName": "ROSALÍA", "trackName": "DESPECHÁ",
                "collectionName": "MOTOMAMI +"}]
    assert artwork._closest(results, "Rosalia", "Despecha", "") is results[0]
    assert artwork._closest(results, "ROSALÍA", "DESPECHÁ", "") is results[0]


def test_folding_does_not_let_a_stranger_through():
    results = [{"artistName": "Karaoke Band", "trackName": "DESPECHÁ"}]
    assert artwork._closest(results, "Rosalia", "Despecha", "") is None


def test_a_script_that_is_not_latin_survives_folding():
    # NetEase and the community source both answer with Chinese and Japanese
    # titles, which a transliterator would flatten to nothing.
    from lyrica.textmatch import fold

    assert fold("千本桜") == "千本桜"
    assert fold("夜に駆ける") == "夜に駆ける"
    assert fold("Ａｎｇｅｌ") == "angel", "fullwidth forms do fold, and should"
