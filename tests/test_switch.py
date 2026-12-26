"""One song at a time: what is on screen is always one song's worth."""
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from types import SimpleNamespace

import pytest
from conftest import queue_result

from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot


def _snap(title, artist, key):
    return SimpleNamespace(
        app="Player.exe", ok=True, playing=True, position=1.0, duration=200.0,
        session_id="", session_ambiguous=False, library_pending=False, observation_id="",
        updated_at=datetime.now(UTC), live_position=lambda: 1.0,
        track_key=lambda: key, playback_key=lambda: key,
        is_browser=False, artist=artist, title=title,
        album="", norm_artist_title=lambda: (artist, title),
        lookup_candidates=lambda: [(artist, title)],
        lyrics_candidates=lambda: [(artist, title, title)],
        search_candidates=Snapshot(artist=artist, title=title).search_candidates)


@pytest.fixture
def panel(overlay):
    from lyrica import app as A
    first = A.Track(
        gen=1, snapshot=_snap("Traductor", "Tiago PZK", "k|A"),
        lyrics=Lyrics(lines=[(0.0, "first of A"), (5.0, "last of A")],
                      words=[[], []], synced=True),
        lyrics_state=A.LYRICS_PRESENT, searched=True, cover=b"x")
    overlay._loading = first
    overlay._promote()
    overlay._go_to_line(1, overlay.lyrics)
    overlay.root.update()
    return overlay


def _line(panel):
    view = panel._views.get(panel.line_index)
    return view.text if view is not None else None


@pytest.mark.parametrize(("cover_at", "words_at", "card_at"), [
    (0, 0, 0.032), (0.016, 0.282, 0.032), (1.7, 2.4, 0.032), (0, 0, 0.16),
    (None, 0, 0.032), (float("inf"), 0, 0.032),
], ids=["warm", "cold", "late-provider", "delayed-frame", "confirmed-miss", "still-searching"])
def test_full_transition_schedule_for_early_on_time_and_late_results(
        panel, monkeypatch, cover_at, words_at, card_at):
    from PIL import Image

    from lyrica import app as A

    now = 0.0
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    monkeypatch.setattr(panel._workers, "submit", lambda *_: None)
    monkeypatch.setattr(panel, "_start_cuts", lambda *_: None)
    outgoing = Snapshot(app="chrome.exe", title="Traductor", artist="Tiago PZK", position=7,
                        duration=200, playing=True, ok=True, updated_at=datetime.now(UTC))
    panel._shown.snapshot = panel.reader.snapshot = outgoing
    panel._fetching_key = outgoing.playback_key()
    monkeypatch.setattr(panel, "_browser_source", SimpleNamespace(
        label_for=lambda _: "YouTube", identity_for=lambda _: None))
    panel._tick()
    panel._pending_art = (Image.new("RGB", (12, 12), "red"), None, None)
    panel._apply_art()
    outgoing_cover = panel._thumb_photo
    incoming = _snap("Song B", "Artist B", "k|B")
    incoming.live_position = lambda: 7.0
    panel.reader.snapshot = incoming
    panel._tick()  # starts the lookup and the transition clock
    size = panel.width, panel.height
    reveal_at = max(card_at + 0.25, words_at)
    frames = {0, 0.016, 0.031, 0.032, 0.16, 0.281, 0.282, 0.41, 0.5, 1.7, 2.4, 2.57}
    for now in sorted(frames | {reveal_at}):
        if 0.032 <= now < card_at:
            continue  # Simulate a busy Tk loop missing the normal card-swap frame.
        if now == cover_at:
            result = A.ArtworkResult(A.artwork.Release("Artist B", "Song B", "Album"), b"B",
                                     (Image.new("RGB", (12, 12), "blue"), None, None))
            queue_result(panel, A.WorkerResult(panel.fetch_gen, "artwork", result,
                                              shape_gen=panel._shape_gen))
        elif cover_at is None and now == 0:
            miss = A.ArtworkResult(A.artwork.Release(), None, None)
            queue_result(panel, A.WorkerResult(panel.fetch_gen, "artwork", miss,
                                              shape_gen=panel._shape_gen))
        if now == words_at:
            words = Lyrics(lines=[(0, "intro of B"), (5, "current line of B")], synced=True)
            queue_result(panel, A.WorkerResult(panel.fetch_gen, "lyrics", words))
        panel._tick()
        assert (panel.width, panel.height) == size and panel._collapse is None
        if now < card_at:
            assert panel.canvas.itemcget(panel._title_item, "text") == "Traductor"
            assert panel.canvas.itemcget(panel._artist_item, "text") == "Tiago PZK · YouTube"
            assert panel._thumb_photo is None and _line(panel) == "last of A"
            assert panel.canvas.itemcget(panel._thumb_item, "state") == "hidden"
            assert panel._outgoing_fade_at == 0
        else:
            assert panel.canvas.itemcget(panel._title_item, "text") == "Song B"
            assert panel.canvas.itemcget(panel._artist_item, "text") == "Artist B"
            assert panel._thumb_photo is not outgoing_cover
            has_picture = cover_at is not None and now >= cover_at
            assert (panel._thumb_photo is not None) == has_picture
            assert panel.canvas.itemcget(panel._thumb_item, "state") == (
                "hidden" if has_picture else "normal")
            assert _line(panel) == ("current line of B" if now >= reveal_at else None)
            if now == reveal_at:
                assert panel._lyrics_fade_at == now


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize("pending_identity", [False, True])
def test_card_without_outgoing_lyrics_uses_the_same_cover_cue(
        panel, monkeypatch, cached, pending_identity):
    from PIL import Image

    from lyrica import app as A

    now = 10.0
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    monkeypatch.setattr(panel._workers, "submit", lambda *_: None)
    panel._clear_views()
    panel._shown.lyrics = None
    panel._shown.lyrics_state = A.LYRICS_ABSENT
    panel._forget_cover()
    song = Snapshot(app="Spotify.exe", title="Song B", artist="Artist B", observation_id="B",
                    session_id="confirmed", playing=True, ok=True)
    panel.reader.snapshot = (replace(song, session_id="pending", library_pending=True)
                             if pending_identity else song)
    panel._tick()
    if pending_identity:
        now = 10.01
        panel.reader.snapshot = song
        panel._tick()
    if cached:
        art = (Image.new("RGB", (12, 12), "blue"), None, None)
        queue_result(panel, A.WorkerResult(panel.fetch_gen, "artwork",
                                          A.ArtworkResult(A.artwork.Release(), b"B", art),
                                          panel._shape_gen))
    for frame_time in (10.016, 10.031):
        now = frame_time
        panel._tick()
        assert panel._shown is not panel._loading
        assert panel._thumb_photo is None
        assert panel.canvas.itemcget(panel._thumb_item, "state") == "hidden"
    now = 10.032
    panel._tick()
    assert panel._shown is panel._loading
    assert (panel._thumb_photo is not None) == cached
    assert panel.canvas.itemcget(panel._thumb_item, "state") == ("hidden" if cached else "normal")


@pytest.mark.parametrize("words_at", [0.0, 2.0], ids=["cached", "late"])
def test_secondary_line_fades_in_only_once_on_song_change(panel, monkeypatch, words_at):
    from lyrica import app as A

    now = 0.0
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    monkeypatch.setattr(panel._workers, "submit", lambda *_: None)
    monkeypatch.setattr(panel, "_start_cuts", lambda *_: None)
    panel.reader.snapshot = _snap("Song B", "Artist B", "k|B")
    panel.reader.snapshot.live_position = lambda: 6.0
    panel._tick()
    words = Lyrics(lines=[(0, "previous"), (5, "current"), (9, "upcoming"), (18, "later")],
                  synced=True)
    reveal_at = max(A.OUTGOING_FADE_S + A.CARD_BEFORE_LYRICS_S, words_at)
    contrasts = []
    frames = {0, A.OUTGOING_FADE_S, words_at}
    frames.update(reveal_at + step / 100 for step in range(45))
    for now in sorted(frames):
        if now == words_at:
            queue_result(panel, A.WorkerResult(panel.fetch_gen, "lyrics", words))
        panel._tick()
        if now < reveal_at:
            continue
        assert panel._shown.snapshot.title == "Song B" and _line(panel) == "current"
        preview = panel._views[2]
        item = preview._items[0][2]
        assert panel.canvas.itemcget(item, "state") != "hidden"
        colour = panel.canvas.winfo_rgb(panel.canvas.itemcget(item, "fill"))
        # Tk reports 16-bit colour channels; the palette stores 8-bit channels.
        contrasts.append(sum(abs(c - b * 257)
                             for c, b in zip(colour, preview.palette.backdrop, strict=True)))
    assert contrasts[0] == 0 and contrasts[-1] > 0
    assert any(0 < value < contrasts[-1] for value in contrasts)
    assert all(b >= a for a, b in pairwise(contrasts)), contrasts

    # A preview born on a normal line change still gets its own entrance.
    now = 3.0
    panel.reader.snapshot.live_position = lambda: 10.0
    panel._tick()
    assert _line(panel) == "upcoming" and 3 in panel._incoming_fades


def test_nudging_while_old_words_fade_only_edits_the_incoming_observation(panel, monkeypatch):
    edits = []
    library = SimpleNamespace(updates=lambda: (), edit=lambda *args: edits.append(args))
    monkeypatch.setattr(panel, "_library", library)
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    panel.offset = 2.0
    panel.reader.snapshot = Snapshot(app="Spotify.exe", artist="Singer", title="B",
                                     playing=True, ok=True, library_pending=True,
                                     observation_id="incoming")
    panel._nudge(0.25)
    panel._nudge(0.25)
    panel._align()  # The old song's first line can't align the new song.
    assert panel.offset == 2.0 and _line(panel) == "last of A"
    assert [(r["title"], session, value) for r, session, value in edits] == [
        ("B", "incoming", 250), ("B", "incoming", 500)]


@pytest.mark.parametrize("has_lyrics", [True, False])
@pytest.mark.parametrize("confirmed_after_fade", [False, True])
def test_spotify_transition_uses_cached_lyrics_before_resizing(panel, tmp_path, monkeypatch,
                                                              has_lyrics, confirmed_after_fade):
    from lyrica import app as A
    from lyrica.library.client import LibraryClient
    from lyrica.library.contract import playback_request, source_track_key
    from lyrica.providers.cache import _lyrics_payload

    song = Snapshot(app="Spotify.exe", artist="Singer", title="B", album="Album",
                    duration=180, position=2, updated_at=datetime.now(UTC), playing=True,
                    ok=True, observation_id="incoming")
    request = playback_request(song)
    client = LibraryClient("http://127.0.0.1:43830", "test", tmp_path)
    monkeypatch.setattr(panel, "_library", client)
    now = time.monotonic()
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(client, "watch", lambda *_: None)  # Exercise the offline SQLite copy.
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    # Album art is independent of the cached lyric decision.
    monkeypatch.setattr(panel, "_start_artwork", lambda track, _: setattr(track, "searched", True))
    # A previous backing vocal can already have expanded the lyric column.
    panel._backing_min_height()
    panel._backing_height = panel.height + 18
    panel._resize_window(*panel._target_size())
    full = panel.width, panel.height
    try:
        words = Lyrics(lines=[(0, "words from B")], synced=True)
        client.store.remember(request, dict(track_id=source_track_key(request), revision=0,
                              offset_ms=0, lyrics=_lyrics_payload(words) if has_lyrics else None,
                              release={}, cover=None, cuts=[], retry_at=0), content=True)
        panel.reader.snapshot = replace(song, library_pending=True)
        panel._tick()
        assert not panel._compact and panel._collapse is None
        assert _line(panel) == "last of A"
        assert panel._outgoing_fade_at == now
        start = now
        if not confirmed_after_fade:
            now = start + 0.008
            panel.reader.snapshot = song
            panel._tick()
            client._writes.join()
        now = start + 0.016
        panel._tick()
        assert panel._outgoing_fade_at == start and _line(panel) == "last of A"
        now = start + 0.033
        panel._tick()
        assert panel._shown.snapshot.title == "B"
        if confirmed_after_fade:
            now = start + 0.06
            panel.reader.snapshot = song
            panel._tick()
            client._writes.join()
            panel._tick()
        assert panel._lyrics_state == A.LYRICS_UNKNOWN and _line(panel) is None
        assert (panel.width, panel.height) == full and panel._collapse is None
        now = start + 0.29
        panel._tick()
        if has_lyrics:
            assert not panel._compact and panel._collapse is None
            assert (panel.width, panel.height) == full
            assert _line(panel) == "words from B" and panel._lyrics_fade_at is not None
        else:
            assert panel._compact and panel._collapse is not None
    finally:
        client.close()


@pytest.mark.parametrize(("site", "display"), [
    ("YouTube", "YouTube"), ("YouTube Music", "YouTube Music"),
    ("Spotify Web", "Spotify"), ("SoundCloud", "SoundCloud"), ("Instagram", ""),
])
def test_browser_source_follows_the_displayed_session_and_expires(overlay, monkeypatch,
                                                                 site, display):
    from dataclasses import replace

    from lyrica.app import Track

    snap = Snapshot(app="chrome.exe", title="4 noviosS (Prod. King Doudou)", artist="SIX SEX",
                    playing=True, ok=True)
    overlay._loading = Track(snapshot=snap, searched=True)
    overlay._promote()
    overlay._fetching_key = snap.playback_key()
    monkeypatch.setattr(overlay.reader, "snapshot", snap)
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    labels = iter([site, ""])
    receiver = SimpleNamespace(label_for=lambda _: next(labels), identity_for=lambda _: None)
    monkeypatch.setattr(overlay, "_browser_source", receiver)
    overlay._tick()
    expected_artist = f"SIX SEX · {display}" if display else "SIX SEX"
    assert overlay.canvas.itemcget(overlay._title_item, "text") == "4 noviosS"
    assert overlay.canvas.itemcget(overlay._artist_item, "text") == expected_artist
    assert overlay._source_for_card(snap, snap) == display
    paused = replace(snap, playing=False)
    assert overlay._source_for_card(paused, paused) == display

    # Still the same song, but the browser evidence has expired.
    monkeypatch.setattr(overlay, "_source_check_at", 0)
    overlay._tick()
    assert overlay.canvas.itemcget(overlay._artist_item, "text") == "SIX SEX"

    # The outgoing Chrome card cannot adopt the site of an incoming track.
    other = replace(snap, title="Other song")
    assert overlay._source_for_card(snap, other) == ""
    assert overlay._source_for_card(snap, replace(snap, playing=False)) == ""
    assert overlay._source_for_card(replace(snap, app="Spotify.exe"), other) == ""


def test_bare_instagram_page_title_is_not_a_lyrics_or_catalogue_query(overlay, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(overlay, "_browser_source", object())
    reel = Snapshot(app="Chrome.UserData.Profile3", title="Instagram", ok=True, playing=True)
    assert overlay._lookup_candidates(reel) == []
    song = replace(reel, artist="DEAN")
    assert overlay._lookup_candidates(song) == song.search_candidates()
    native = replace(reel, app="Player.exe")
    assert overlay._lookup_candidates(native) == native.search_candidates()


def _rendered_frame(panel):
    """The visible lyric state that a stopped transport must preserve exactly."""
    return (
        panel.line_index,
        tuple((index, view.y,
               tuple(tuple(panel.canvas.coords(entry[2])) for entry in view._items),
               tuple(panel.canvas.itemcget(entry[2], "fill") for entry in view._items))
              for index, view in sorted(panel._views.items())),
    )


def test_the_outgoing_song_keeps_its_last_line_until_the_next_is_whole(panel):
    # `_start_fetch` used to destroy the column the moment a change was
    # detected, so the final state of a song was its thumbnail, its name and a
    # hole — for as long as the next song's lyrics took to arrive.
    from lyrica import app as A

    assert _line(panel) == "last of A"
    panel._loading = A.Track(gen=2, snapshot=_snap("CHIHIRO", "B", "k|B"),
                             deadline=time.monotonic() + 100)
    assert _line(panel) == "last of A", "the change alone must move nothing"

    panel._loading.lyrics = Lyrics(lines=[(0.0, "first of B")], words=[[]],
                                   synced=True)
    panel._loading.lyrics_state = A.LYRICS_PRESENT
    assert not panel._ready_to_show(), "the cover has not been looked for yet"
    assert _line(panel) == "last of A", "B's words must not sing under A's card"


def test_everything_changes_in_the_same_move(panel):
    from lyrica import app as A

    panel._loading = A.Track(
        gen=2, snapshot=_snap("CHIHIRO", "Billie Eilish", "k|B"),
        lyrics=Lyrics(lines=[(0.0, "first of B")], words=[[]], synced=True),
        lyrics_state=A.LYRICS_PRESENT, searched=True, cover=b"y")
    panel._promote()
    panel._go_to_line(0, panel.lyrics)
    assert _line(panel) == "first of B"
    assert panel._card_for(panel._shown.snapshot) == ("CHIHIRO", "Billie Eilish")
    assert panel.track_key == "k|B"


def test_a_new_song_loads_its_own_remembered_offset(panel, monkeypatch):
    """A's correction must not travel with the outgoing panel into B."""
    from lyrica import app as A

    requested = []
    offsets = {"k|A": -8.0, "k|B": 0.75}
    monkeypatch.setattr(A.config, "saved_offset",
                        lambda key: requested.append(key) or offsets[key])
    monkeypatch.setattr(A, "fetch_for_candidates", lambda *_args: None)
    monkeypatch.setattr(panel, "_start_artwork", lambda _track: None)
    monkeypatch.setattr(panel, "_start_cuts", lambda _track: None)

    started_at = time.monotonic()
    panel._start_fetch(_snap("B", "b", "k|B"))
    finished_at = time.monotonic()

    assert requested == ["k|B"]
    assert panel._loading.offset == 0.75
    assert panel._shown.scene == A.SCENE_OUTGOING
    assert panel._loading.scene == A.SCENE_PREPARING
    assert started_at <= panel._loading.deadline <= finished_at


def test_a_rapid_second_skip_cancels_the_first_transition_deadline(panel, monkeypatch):
    from lyrica import app as A

    now = 20.0
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    panel._outgoing_fade_at = now - 2 * A.OUTGOING_FADE_S
    monkeypatch.setattr(A, "fetch_for_candidates", lambda *_args: None)
    monkeypatch.setattr(panel, "_start_artwork", lambda _track: None)
    monkeypatch.setattr(panel, "_start_cuts", lambda _track: None)

    panel._start_fetch(_snap("C", "c", "k|C"))

    assert panel._outgoing_fade_at is None
    assert panel._loading.snapshot.track_key() == "k|C"
    assert panel._loading.card_at == now + A.OUTGOING_FADE_S
    assert panel._loading.scene == A.SCENE_PREPARING


def test_skipping_again_mid_fade_keeps_the_outgoing_rows_fading(panel, monkeypatch):
    from lyrica import app as A

    now = time.monotonic()
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)
    monkeypatch.setattr(panel._workers, "submit", lambda *_: None)
    monkeypatch.setattr(panel, "_start_cuts", lambda *_: None)
    panel._begin_outgoing_fade()
    fade = panel._outgoing_fade_at
    now += A.OUTGOING_FADE_S / 2
    snap = _snap("C", "c", "k|C")
    panel.reader.snapshot = snap
    panel._tick()
    assert panel._outgoing_fade_at == fade and _line(panel) == "last of A"
    now = fade + A.OUTGOING_FADE_S
    panel._tick()
    assert not panel._views and panel._shown is not panel._loading
    now = panel._loading.card_at
    panel._tick()
    assert not panel._views and panel._shown is panel._loading
    assert panel._collapse is None and not panel._compact


def test_a_seek_does_not_outlive_the_song_it_was_made_on(panel):
    # Its target drove the next song's clock, and did not converge until that
    # song had played as long as the position clicked in the last one.
    from lyrica import app as A

    panel._awaiting_seek = A._PendingSeek(180.0, 0.0, A.SEEK_GRACE_S)
    panel._loading = A.Track(gen=2, snapshot=_snap("B", "b", "k|B"),
                             lyrics_state=A.LYRICS_ABSENT, searched=True)
    panel._promote()
    assert panel._awaiting_seek is None


def test_a_song_with_no_cover_does_not_wear_the_last_one(panel):
    # "The search is over" and "the search found something" are different
    # facts. Treating them as one left the sleeve, the wash, the palette and
    # the border of the previous song up for the whole of this one.
    from lyrica import app as A

    panel._backdrop_item = panel.canvas.create_rectangle(0, 0, 10, 10)
    previous_sleeve = panel.canvas.create_image(0, 0)
    panel._thumb_image = previous_sleeve
    panel._thumb_photo = object()
    panel._loading = A.Track(gen=2, snapshot=_snap("B", "b", "k|B"),
                             lyrics_state=A.LYRICS_ABSENT, searched=True)
    panel._promote()
    assert panel._backdrop_item is None
    assert panel._thumb_photo is None
    assert panel.canvas.itemcget(panel._thumb_item, "state") == "normal"
    assert panel.canvas.itemcget(panel._thumb_item, "text") == "♪"
    assert previous_sleeve not in panel.canvas.find_all()
    assert panel._shown.cover is None


def test_missing_player_art_recovers_after_promotion_and_survives_library_refresh(
        overlay, monkeypatch):
    from test_artwork import encoded

    from lyrica import app as A
    from lyrica.library.client import Content, Update

    snap = Snapshot(app="Spotify.exe", artist="Artist", title="Song", ok=True, session_id="song")
    overlay.reader.snapshot = snap
    overlay._fetching_key = snap.playback_key()
    overlay._loading = A.Track(gen=overlay.fetch_gen, snapshot=snap)
    overlay._promote()
    release = A.artwork.Release("Artist", "Song", "Album")
    queue_result(overlay, A.WorkerResult(overlay.fetch_gen, "artwork",
                                         A.ArtworkResult(release, None, None), overlay._shape_gen))
    now = time.monotonic()
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(overlay.root, "after", lambda *_: None)
    monkeypatch.setattr(overlay._workers, "submit", lambda _, job: queue_result(
        overlay, job(threading.Event())))
    cover = encoded(64, 64)
    reads = []
    monkeypatch.setattr(overlay.reader, "read_artwork", lambda snap: reads.append(snap) or cover)
    monkeypatch.setattr(A.artwork, "best_cover_for_candidates", lambda *_a, **_kw: pytest.fail())
    monkeypatch.setattr(A.artwork, "identify", lambda *_a: pytest.fail())
    overlay._tick()
    assert not reads and overlay._thumb_photo is None
    now += A.PLAYER_ART_RETRY_S
    overlay._tick()
    overlay._tick()
    assert reads == [snap] and overlay._shown.cover == cover
    assert overlay._thumb_photo is not None

    update = Update(overlay.fetch_gen, 0, Content(None, release, None, A.sponsorblock.Cuts()))
    monkeypatch.setattr(overlay, "_library", SimpleNamespace(updates=lambda: [update]))
    overlay._drain_worker_results()
    overlay._apply_art()
    assert reads == [snap] and overlay._shown.cover == cover
    assert overlay._thumb_photo is not None


def test_library_preview_updates_only_its_asset_on_the_visible_card(panel, monkeypatch):
    from test_artwork import encoded

    from lyrica import app as A
    from lyrica.library.client import Content, Update

    track = panel._shown
    monkeypatch.setattr(panel, "fetch_gen", track.gen)
    updates = []
    monkeypatch.setattr(panel, "_library", SimpleNamespace(updates=lambda: iter(updates)))
    monkeypatch.setattr(panel._workers, "submit", lambda _, job: queue_result(
        panel, job(threading.Event())))
    release = A.artwork.Release("Artist", "Song", "Album")
    cover = encoded(64, 64)
    previous = track.lyrics
    updates.append(Update(track.gen, 0, Content(None, release, cover, A.sponsorblock.Cuts()),
                          pending=True, partial="artwork"))
    panel._drain_worker_results()
    panel._apply_art()
    image = panel._thumb_photo
    assert image and track.cover == cover
    assert track.lyrics is previous and track.lyrics_state == A.LYRICS_PRESENT

    lyrics = Lyrics(lines=[(1.0, "new lyrics")], synced=True)
    cuts = A.sponsorblock.Cuts(((0, 2),))
    updates[:] = [Update(track.gen, 750, Content(lyrics, A.artwork.Release(), None, cuts),
                         partial="lyrics")]
    panel._drain_worker_results()
    assert track.lyrics is lyrics and panel._cuts == cuts and panel.offset == 0.75
    assert track.identified == release and panel._thumb_photo is image


def test_new_browser_item_with_identical_metadata_withdraws_the_shown_cover(panel, monkeypatch):
    from PIL import Image

    from lyrica.browser_source import BrowserIdentity

    song = Snapshot(app="Chrome", artist="Artist", title="Song", duration=120,
                    ok=True, playing=True, session_id="unchanged")
    origin = BrowserIdentity("youtube", "aaaaaaaaaaa")
    monkeypatch.setattr(panel, "_browser_source", SimpleNamespace(
        identity_for=lambda _: origin, label_for=lambda _: origin.label))
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    monkeypatch.setattr(panel._workers, "submit", lambda *_: None)
    panel.reader.snapshot = song
    panel._tick()
    panel._promote()
    panel._pending_art = (Image.new("RGB", (12, 12), "red"), None, None)
    panel._apply_art()
    assert panel._thumb_photo is not None
    gen = panel.fetch_gen
    origin = BrowserIdentity("youtube", "bbbbbbbbbbb")
    panel._library_check_at = 0
    panel._tick()
    assert panel.fetch_gen > gen
    assert panel._thumb_photo is None


@pytest.mark.parametrize("empty_middle_card", [True, False])
def test_rapid_skips_reject_both_displayed_and_intermediate_sleeves(
        panel, monkeypatch, empty_middle_card):
    from lyrica import artwork

    def song(title):
        return Snapshot(app="Chrome", artist="Artist", title=title, ok=True, session_id=title)

    jobs = {}
    monkeypatch.setattr(panel._workers, "submit", jobs.__setitem__)
    monkeypatch.setattr(artwork, "best_cover_for_candidates", lambda *a, **k: None)
    monkeypatch.setattr(artwork, "identify", lambda *_: None)
    monkeypatch.setattr(panel, "_art_builder", lambda: lambda data: (data, None, None))
    panel._shown.snapshot = song("A")
    panel._shown.cover = b"A"
    panel._start_fetch(song("B"))
    reads = [b"A", b"C"]
    if empty_middle_card:
        panel._promote()
    else:
        panel._loading.cover = b"B"
        reads.insert(0, b"B")
    answers = iter(reads)
    monkeypatch.setattr(panel.reader, "read_artwork", lambda _: next(answers))
    panel._start_fetch(song("C"))
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda _: False)
    assert jobs["artwork"](cancel).value.cover == b"C"


@pytest.mark.parametrize(("prior_source", "prior_id", "accepted"), [
    ("", "", True), ("youtube", "", True), ("youtube", "bbbbbbbbbbb", False),
    ("soundcloud", "", False),
])
def test_player_cover_is_read_again_when_the_browser_confirms_its_id(
        panel, monkeypatch, prior_source, prior_id, accepted):
    from lyrica import app as A

    snap = Snapshot(app="Chrome", artist="Release - Topic", title="Die Welt Brennt",
                    ok=True, playing=True, session_id="same-session")
    request = {"source": "youtube", "external_id": "aaaaaaaaaaa"}
    panel._loading = A.Track(snapshot=snap, library_request=request,
                             previous_covers=((snap, prior_source, prior_id, b"image"),))
    monkeypatch.setattr(panel.reader, "read_artwork", lambda _: b"image")
    monkeypatch.setattr(panel, "_art_builder", lambda: lambda data: (data, None, None))
    jobs = {}
    monkeypatch.setattr(panel._workers, "submit", jobs.__setitem__)
    panel._start_artwork(panel._loading, player_only=True)
    result = jobs["artwork"](threading.Event()).value
    assert result.cover == (b"image" if accepted else None)
    assert result.from_player == accepted


def test_reel_thumbnail_is_cleared_if_song_art_cannot_be_drawn_yet(panel, monkeypatch):
    from PIL import Image

    from lyrica import app as A
    from lyrica import songcolour

    previous = panel.canvas.create_image(0, 0)
    panel._thumb_image = previous
    monkeypatch.setattr(panel, "_dragging", True)
    song = Snapshot(app="Chrome.UserData.Profile3", artist="joost klein",
                    title="Joost - Filthy Dog (Official Video)", ok=True, playing=True)
    panel._loading = A.Track(gen=2, snapshot=song, searched=True,
                             art=(Image.new("RGB", (20, 20)), None, songcolour.NEUTRAL))
    panel._promote()
    panel._apply_art()
    assert panel._card_for(song)[0] == "Filthy Dog"
    assert previous not in panel.canvas.find_all()
    monkeypatch.setattr(panel, "_dragging", False)
    panel._apply_art()
    assert panel._thumb_image in panel.canvas.find_all()
    assert panel.canvas.itemcget(panel._thumb_item, "state") == "hidden"


def test_cached_query_cannot_restore_the_repeated_video_credit(overlay):
    from lyrica.artwork import Release

    song = Snapshot(app="Chrome.UserData.Profile3", artist="joost klein",
                    title="Joost - Filthy Dog (Official Video)", ok=True)
    overlay._identified = Release()
    overlay.lyrics = Lyrics(queried=("joost klein", "Joost - Filthy Dog"))
    assert overlay._card_for(song)[0] == "Filthy Dog"


@pytest.mark.parametrize("answer", ["player", "cached", "catalogue"])
def test_rooftop_card_uses_the_title_without_channel_or_venue(overlay, answer):
    from lyrica.artwork import Release

    song = Snapshot(app="Chrome.UserData.Profile3", artist="Fred again . .",
                    title="Fred again.. - Rooftop Live (Arun’s Roof, London)", ok=True)
    overlay._identified = (Release("Fred again..", song.title)
                           if answer == "catalogue" else Release())
    overlay.lyrics = Lyrics(queried=(song.artist, song.title)) if answer == "cached" else None
    title, artist = overlay._card_for(song, "YouTube")
    assert title == "Rooftop Live"
    assert artist.endswith(" · YouTube")


def test_a_worker_that_answers_after_its_track_was_abandoned_is_ignored(panel):
    # Background threads publish generation-stamped answers. Once neither the
    # loading nor shown track owns that generation, the UI thread drops it.
    from lyrica import app as A

    stale = panel._loading
    before = stale.lyrics
    panel._loading = A.Track(gen=3, snapshot=_snap("C", "c", "k|C"),
                             deadline=time.monotonic() + 100)
    panel._shown = A.Track(gen=2, snapshot=_snap("B", "b", "k|B"),
                           lyrics_state=A.LYRICS_PRESENT, searched=True)
    queue_result(panel, A.WorkerResult(
        stale.gen, "lyrics",
        Lyrics(lines=[(0.0, "from a song nobody is playing")],
               words=[[]], synced=True)))
    panel._drain_worker_results()
    assert not panel._ready_to_show(), "the abandoned track must not qualify"
    assert stale.lyrics is before


def test_an_unreadable_cover_removes_the_previous_songs_backdrop(panel):
    from lyrica import songcolour

    previous = panel.canvas.create_image(0, 0)
    panel._backdrop_item = previous
    panel._backdrop_photo = object()
    panel._pending_art = (None, None, songcolour.NEUTRAL)

    panel._apply_art()

    assert previous not in panel.canvas.find_all()
    assert panel._backdrop_photo is None


@pytest.mark.parametrize("playing", [True, False])
def test_uncached_song_compacts_while_offline_and_reopens_for_late_lyrics(
        panel, monkeypatch, tmp_path, playing):
    from lyrica import app as A
    from lyrica.library.client import Content, LibraryClient, Update

    now = 10.0
    monkeypatch.setattr(A, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(panel.root, "after", lambda *_: None)
    monkeypatch.setattr(panel, "_start_artwork", lambda *_: None)
    client = LibraryClient("http://127.0.0.1:43830", "test", tmp_path)
    monkeypatch.setattr(panel, "_library", client)
    monkeypatch.setattr(client, "watch", lambda *_: None)
    song = Snapshot(app="Spotify.exe", artist="Singer", title="Live", duration=240,
                    playing=playing, ok=True, observation_id="incoming")
    try:
        panel.reader.snapshot = song
        panel._tick()
        client._writes.join()
        now += 0.04
        panel._tick()
        assert panel._shown.snapshot.title == "Live" and not panel._views
        assert not panel._compact
        now += A.LYRICS_GRACE_S - 0.01
        panel._tick()
        assert not panel._compact
        now += 0.02
        panel._tick()
        now += 1
        panel._tick()
        assert panel._compact and panel._collapse is None
        assert panel._shown.scene == A.SCENE_CARD_ONLY

        words = Lyrics(lines=[(0, "reconnected")], synced=True)
        client._updates.put(Update(panel.fetch_gen, 0, Content(
            words, A.artwork.Release(), None, A.sponsorblock.Cuts())))
        panel._tick()
        now += 1
        panel._tick()
        assert not panel._compact and panel._collapse is None
        assert _line(panel) == "reconnected"
    finally:
        client.close()


def test_an_answer_that_lands_after_the_song_went_up_is_still_heard(panel):
    # A song put up on the deadline goes up not knowing whether it has words,
    # and its answer arrives in the same Track a moment later. Copied at the
    # promotion, that answer was written where nobody looked — so a song with
    # no lyrics stayed expanded until the next track change. Intermittent,
    # because it needs the deadline to beat the provider.
    from lyrica import app as A

    late = A.Track(gen=2, snapshot=_snap("B", "b", "k|B"), searched=True,
                   deadline=time.monotonic() - 1)
    assert late.lyrics_state == A.LYRICS_UNKNOWN
    panel._loading = late
    assert panel._ready_to_show(), "the deadline has passed"
    panel._promote()
    assert panel._shown.scene == A.SCENE_CARD_ONLY
    panel._card_text = ("B", "b")
    panel._retarget_size()
    assert not panel._compact, "nothing is known yet, so nothing moves"

    queue_result(panel, A.WorkerResult(late.gen, "lyrics", None))
    panel._drain_worker_results()                 # the provider answers
    panel.lyrics = panel._shown.lyrics            # what the tick does
    panel._lyrics_state = panel._shown.lyrics_state
    panel._retarget_size()
    assert panel._compact, "it has to act on an answer it asked for"


def test_timeout_fades_the_outgoing_words_before_showing_card_only(panel, monkeypatch):
    from lyrica import app as A

    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming = A.Track(gen=2, snapshot=incoming_snap, searched=True,
                       deadline=time.monotonic() - 1, scene=A.SCENE_PREPARING)
    panel._shown.scene = A.SCENE_OUTGOING
    panel._loading = incoming
    panel.fetch_gen = incoming.gen
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)
    outgoing_line = _line(panel)

    panel._tick()

    assert panel._shown is not incoming
    assert panel._outgoing_fade_at is not None
    assert outgoing_line is not None
    assert _line(panel) == outgoing_line, "the outgoing items vanish only after the fade"

    panel._outgoing_fade_at = time.monotonic() - A.OUTGOING_FADE_S
    panel._tick()

    assert panel._shown is incoming
    assert panel._shown.scene == A.SCENE_CARD_ONLY
    assert not panel._views


def test_a_definite_no_lyrics_answer_fades_before_the_card_contracts(panel,
                                                                     monkeypatch):
    from lyrica import app as A

    incoming_snap = _snap("Instrumental", "B", "k|B")
    incoming = A.Track(
        gen=2, snapshot=incoming_snap, searched=True,
        lyrics_state=A.LYRICS_ABSENT, scene=A.SCENE_PREPARING)
    panel._shown.scene = A.SCENE_OUTGOING
    panel._loading = incoming
    panel.fetch_gen = incoming.gen
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)
    outgoing_line = _line(panel)

    panel._tick()

    assert panel._shown is not incoming, "promotion must wait for the text fade"
    assert panel._outgoing_fade_at is not None
    assert panel._collapse is None, "contraction must not overlap the fade-out"
    assert outgoing_line is not None
    assert _line(panel) == outgoing_line

    panel._outgoing_fade_at = time.monotonic() - A.OUTGOING_FADE_S
    panel._tick()

    assert panel._shown is incoming
    assert panel._shown.scene == A.SCENE_READY
    assert panel._outgoing_fade_at is None
    assert panel._compact
    assert panel._collapse is not None, "contraction begins after the fade settles"
    assert not panel._views


def test_late_lyrics_are_built_at_the_current_line_and_fade_in(panel, monkeypatch):
    from lyrica import app as A

    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming_snap.live_position = lambda: 6.0
    incoming = A.Track(gen=2, snapshot=incoming_snap, searched=True,
                       deadline=time.monotonic() - 1)
    panel._loading = incoming
    panel.fetch_gen = incoming.gen
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    panel._promote(A.SCENE_CARD_ONLY)
    lyrics = Lyrics(lines=[(0.0, "first of B"), (5.0, "second of B")],
                    words=[[], []], synced=True)
    queue_result(panel, A.WorkerResult(incoming.gen, "lyrics", lyrics))
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)

    panel._tick()

    assert panel._shown.scene == A.SCENE_READY
    assert _line(panel) == "second of B"
    assert panel._lyrics_fade_at is not None
    assert not panel._glides
    active = panel._views[panel.line_index]
    assert panel.canvas.itemcget(active._items[0][2], "fill") != active._items[0][3]


def test_lyrics_wait_for_card_expansion_to_finish_before_fading_in(panel, monkeypatch):
    from lyrica import app as A

    # Begin where a lyric-less song leaves the overlay: hugging only its card.
    panel._clear_views()
    panel.line_index = -1
    panel._lyrics_state = A.LYRICS_ABSENT
    panel._compact = True
    panel._resize_window(*panel._target_size())

    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming_snap.live_position = lambda: 6.0
    incoming = A.Track(
        gen=2, snapshot=incoming_snap,
        lyrics=Lyrics(lines=[(0.0, "first of B"), (5.0, "second of B")],
                      words=[[], []], synced=True),
        lyrics_state=A.LYRICS_PRESENT, searched=True)
    panel._loading = incoming
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)

    panel._tick()

    assert panel._collapse is not None, "the card is still expanding"
    assert panel._lyrics_reveal_pending
    assert panel._lyrics_fade_at is None, "the fade clock must not overlap expansion"
    active = panel._views[panel.line_index]
    assert panel.canvas.itemcget(active._items[0][2], "fill") != active._items[0][3]

    collapse = panel._collapse
    panel._collapse = (*collapse[:4],
                       time.monotonic() - (A.COLLAPSE_MS + 10) / 1000,
                       *collapse[5:])
    panel._tick()

    assert panel._collapse is None
    assert not panel._lyrics_reveal_pending
    assert panel._lyrics_fade_at is not None, "fade begins only after final geometry"


def test_late_artwork_and_identity_are_committed_after_promotion(panel):
    from lyrica import app as A

    panel.fetch_gen = panel._shown.gen
    release = A.artwork.Release("Billie Eilish", "CHIHIRO", "HIT ME HARD AND SOFT")
    art = ("thumb", None, "song-colour")
    queue_result(panel, A.WorkerResult(
        panel._shown.gen, "artwork",
        A.ArtworkResult(release, b"late cover", art),
        shape_gen=panel._shape_gen))

    panel._drain_worker_results()

    assert panel._shown.identified is release
    assert panel._shown.cover == b"late cover"
    assert panel._identified is release
    assert panel._pending_art is art
    assert panel._card_raw is None, "the catalogue name must be derived again"


def test_late_cuts_correct_the_shown_track(panel):
    from lyrica import app as A

    panel.fetch_gen = panel._shown.gen
    found = A.sponsorblock.Cuts(((0.0, 21.8),))
    queue_result(panel, A.WorkerResult(panel._shown.gen, "cuts", found))

    panel._drain_worker_results()

    assert panel._shown.cuts is found
    assert panel._cuts is found
    assert panel._cuts_checked is None
    assert panel._cuts_discontinuous is True


def test_a_late_cut_lands_on_the_corrected_line_without_a_glide(panel, monkeypatch):
    from lyrica import app as A

    lyrics = Lyrics(lines=[(0.0, "zero"), (10.0, "ten"), (20.0, "twenty")],
                    words=[[], [], []], synced=True)
    panel._shown.lyrics = panel.lyrics = lyrics
    panel._shown.lyrics_state = A.LYRICS_PRESENT
    panel._lyrics_state = A.LYRICS_PRESENT
    panel.fetch_gen = panel._shown.gen
    snap = panel._shown.snapshot
    snap.live_position = lambda: 25.0
    panel.reader.snapshot = snap
    panel._fetching_key = snap.track_key()
    panel._go_to_line(2, lyrics)
    queue_result(panel, A.WorkerResult(
        panel._shown.gen, "cuts", A.sponsorblock.Cuts(((0.0, 20.0),))))
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)
    calls = []
    original = panel._go_to_line

    def recording(index, lyr, *, animate=None):
        calls.append((index, animate))
        return original(index, lyr, animate=animate)

    monkeypatch.setattr(panel, "_go_to_line", recording)

    panel._tick()

    assert calls == [(0, False)]
    assert panel.line_index == 0
    assert not panel._glides
    assert panel._cut_fade_at is not None


def test_the_shown_track_is_the_state_rather_than_a_copy_of_it(panel):
    from lyrica import app as A

    assert panel._shown.lyrics is panel.lyrics
    assert panel._shown.lyrics_state == panel._lyrics_state
    assert panel._shown.gen == 1 and panel._loading is panel._shown
    assert isinstance(panel._shown, A.Track)


def _forbid_transport_animation(panel, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("a frozen transport must not animate")

    for name in ("_apply_art", "_advance_beam", "_retarget_size",
                 "_advance_collapse", "_refit_views", "_settle_cuts",
                 "_go_to_line", "_show_backing"):
        monkeypatch.setattr(panel, name, forbidden)
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)


def test_a_new_track_freezes_the_outgoing_frame_while_it_loads(panel, monkeypatch):
    incoming = _snap("CHIHIRO", "Billie Eilish", "k|B")
    panel.reader.snapshot = incoming
    panel._fetching_key = "k|A"
    started = []
    monkeypatch.setattr(panel, "_start_fetch", lambda snap: started.append(snap))
    _forbid_transport_animation(panel, monkeypatch)
    before = _rendered_frame(panel)

    panel._tick()

    assert started == [incoming]
    assert panel._shown.snapshot.track_key() == "k|A"
    assert _rendered_frame(panel) == before


@pytest.mark.parametrize("snapshot", [
    pytest.param(_snap("Traductor", "Tiago PZK", "k|A"), id="paused"),
    pytest.param(Snapshot(), id="no-session"),
])
def test_a_paused_or_missing_transport_freezes_every_animation(panel, monkeypatch, snapshot):
    if snapshot.ok:
        snapshot.playing = False
    panel.reader.snapshot = snapshot
    panel._fetching_key = "k|A"
    _forbid_transport_animation(panel, monkeypatch)
    before = _rendered_frame(panel)

    panel._tick()

    assert _rendered_frame(panel) == before


@pytest.mark.parametrize("playing", [True, False], ids=["playing", "paused"])
def test_an_abrupt_new_track_at_zero_never_resets_the_outgoing_lyrics(panel, monkeypatch,
                                                                       playing):
    incoming = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming.position = 0.0
    incoming.playing = playing
    incoming.live_position = lambda: 0.0
    panel.reader.snapshot = incoming
    panel._fetching_key = "k|A"
    monkeypatch.setattr(panel, "_start_fetch", lambda _snap: None)
    _forbid_transport_animation(panel, monkeypatch)
    before = _rendered_frame(panel)

    panel._tick()

    assert _rendered_frame(panel) == before


def test_a_promoted_track_uses_its_own_clock_on_the_same_tick(panel, monkeypatch):
    from lyrica import app as A

    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming_snap.live_position = lambda: 6.0
    incoming = A.Track(
        gen=2, snapshot=incoming_snap,
        lyrics=Lyrics(lines=[(0.0, "first of B"), (5.0, "second of B")],
                      words=[[], []], synced=True),
        lyrics_state=A.LYRICS_PRESENT, searched=True)
    panel._loading = incoming
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = "k|B"
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)

    panel._tick()

    assert _line(panel) == "last of A"
    assert panel._outgoing_fade_at is not None
    panel._outgoing_fade_at = time.monotonic() - A.OUTGOING_FADE_S
    panel._tick()

    assert panel._shown is incoming
    assert panel.track_key == "k|B"
    assert _line(panel) == "second of B"


def test_a_paused_promotion_mounts_lyrics_after_settling_full_geometry(panel,
                                                                      monkeypatch):
    from lyrica import app as A

    panel._clear_views()
    panel.line_index = -1
    panel._lyrics_state = A.LYRICS_ABSENT
    panel._compact = True
    panel._resize_window(*panel._target_size())
    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming_snap.playing = False
    incoming_snap.live_position = lambda: 6.0
    lyrics = Lyrics(
        lines=[(0.0, "first of B"), (5.0, "second of B"),
               (9.0, "third of B waits below")],
        words=[[], [(5.0, 7.0, "second of B")], []], synced=True,
        backing=["", "(echo)", ""],
        backing_words=[[], [(5.5, 6.5, "(echo)")], []])
    incoming = A.Track(
        gen=2, snapshot=incoming_snap, lyrics=lyrics,
        lyrics_state=A.LYRICS_PRESENT, searched=True)
    panel._loading = incoming
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a static mount must not advance animation")

    for name in ("_advance_beam", "_advance_collapse", "_advance_glides"):
        monkeypatch.setattr(panel, name, forbidden)
    monkeypatch.setattr(A.LineView, "advance_bloom", forbidden)
    resize_modes = []
    original_resize = panel._retarget_size
    monkeypatch.setattr(
        panel, "_retarget_size",
        lambda animate=True: (resize_modes.append(animate),
                              original_resize(animate=animate))[1])
    backing_effects = []
    original_backing = panel._show_backing
    monkeypatch.setattr(
        panel, "_show_backing",
        lambda lyr, pos, *, effects=True: (
            backing_effects.append(effects),
            original_backing(lyr, pos, effects=effects))[1])

    panel._tick()

    assert panel._shown is incoming
    assert not panel._compact
    assert (panel.width, panel.height) == panel._target_size()
    assert panel._collapse is None
    assert resize_modes == [False]
    assert _line(panel) == "second of B"
    assert panel._echo is not None and panel._echo.text == "(echo)"
    assert backing_effects == [False]
    assert not panel._glides
    assert not panel._lyrics_reveal_pending
    assert panel._lyrics_fade_at is None
    preview = panel._views[2]
    assert preview._visible
    assert {panel.canvas.itemcget(entry[2], "state")
            for entry in preview._items} == {"normal"}
    target = panel._incoming_preview_colour(2, preview)
    assert 2 in panel._incoming_fades
    assert {panel.canvas.itemcget(entry[2], "fill")
            for entry in preview._items} != {target}
    panel._incoming_fades[2] = (
        id(preview), time.monotonic() - A.INCOMING_FADE_S - 0.01)
    assert not panel._present_incoming_preview()
    assert {panel.canvas.itemcget(entry[2], "fill")
            for entry in preview._items} == {target}


def test_a_paused_no_lyrics_promotion_settles_compact_geometry(panel, monkeypatch):
    from lyrica import app as A

    incoming_snap = _snap("Instrumental", "B", "k|B")
    incoming_snap.playing = False
    incoming = A.Track(
        gen=2, snapshot=incoming_snap, lyrics_state=A.LYRICS_ABSENT,
        searched=True, scene=A.SCENE_PREPARING)
    panel._shown.scene = A.SCENE_OUTGOING
    panel._loading = incoming
    panel.fetch_gen = incoming.gen
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    panel._outgoing_fade_at = time.monotonic() - A.OUTGOING_FADE_S
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)
    monkeypatch.setattr(
        panel, "_advance_beam",
        lambda: (_ for _ in ()).throw(
            AssertionError("a static mount must not advance the beam")))

    panel._tick()

    assert panel._shown is incoming
    assert panel._compact
    assert (panel.width, panel.height) == panel._target_size()
    assert panel._collapse is None
    assert not panel._views


def test_late_paused_lyrics_replace_card_only_with_a_static_scene(panel,
                                                                  monkeypatch):
    from lyrica import app as A

    panel._clear_views()
    panel.line_index = -1
    panel._lyrics_state = A.LYRICS_ABSENT
    panel._compact = True
    panel._resize_window(*panel._target_size())
    incoming_snap = _snap("CHIHIRO", "Billie Eilish", "k|B")
    incoming_snap.playing = False
    incoming_snap.live_position = lambda: 6.0
    incoming = A.Track(gen=2, snapshot=incoming_snap, searched=True)
    panel._loading = incoming
    panel.fetch_gen = incoming.gen
    panel.reader.snapshot = incoming_snap
    panel._fetching_key = incoming_snap.track_key()
    panel._promote(A.SCENE_CARD_ONLY)
    queue_result(panel, A.WorkerResult(
        incoming.gen, "lyrics",
        Lyrics(lines=[(0.0, "first of B"), (5.0, "second of B"),
                      (9.0, "third of B waits below")],
               words=[[], [], []], synced=True)))
    monkeypatch.setattr(panel.root, "after", lambda *_args: None)

    panel._tick()

    assert panel._shown.scene == A.SCENE_READY
    assert not panel._compact
    assert panel._collapse is None
    assert _line(panel) == "second of B"
    assert not panel._lyrics_reveal_pending
    assert panel._lyrics_fade_at is None
    preview = panel._views[2]
    assert preview._visible
    assert {panel.canvas.itemcget(entry[2], "state")
            for entry in preview._items} == {"normal"}
    target = panel._incoming_preview_colour(2, preview)
    assert 2 in panel._incoming_fades
    assert {panel.canvas.itemcget(entry[2], "fill")
            for entry in preview._items} != {target}
    panel._incoming_fades[2] = (
        id(preview), time.monotonic() - A.INCOMING_FADE_S - 0.01)
    assert not panel._present_incoming_preview()
    assert {panel.canvas.itemcget(entry[2], "fill")
            for entry in preview._items} == {target}
