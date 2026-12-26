"""Speculative hits must never become visible or persistent before verification."""
from time import monotonic, sleep

import pytest

from lyrica import artwork, dj, dj_history
from lyrica.browser_source import Recognition, _Tab
from lyrica.lyrics import Lyrics

VIDEO = "acbdef12345"
FIRST = Recognition("Artist", "One", 100, 30, candidate=True)
SECOND = Recognition("Artist", "One", 110, 40.5, first=(100, 30))


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "0")
    monkeypatch.setenv("LYRICA_DJ_ARCHIVES", "0")
    monkeypatch.delenv("LYRICA_DJ_HISTORY", raising=False)
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))


def test_report_distinguishes_pending_hit_and_consistent_windows():
    fields = dict(artist="Artist", title="One", at=110, offset=40.5)
    tab = dict(site="YouTube", external_id=VIDEO, title="Set", artist="Station",
               duration=3600, position=121)

    def parse(**extra):
        return _Tab.parse(dict(tab, recognition=fields | extra), 2).identity.recognition

    assert parse(candidate=True).candidate
    assert parse(first=[100, 30]) == SECOND
    for extra in [dict(candidate=1), dict(first=[0, 0]), dict(first=[100, 10]),
                  dict(first=[100, 30], candidate=True), dict(first=[float("nan"), 30])]:
        with pytest.raises(ValueError):
            parse(**extra)


def test_prewarm_is_invisible_and_confirmation_reuses_work(monkeypatch):
    player = dj.Player()
    calls = []
    song = Lyrics(lines=[(0, "One")], synced=True)
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: calls.append("lyrics") or song)
    monkeypatch.setattr(artwork, "dj_cover", lambda *a, **kw: calls.append("art") or b"cover")

    def see(at, reading):
        return player.observe(VIDEO, "Live from Ibiza", 3600, at, recognition=reading)

    try:
        assert not see(110, FIRST).song.title
        player.prepare_covers(player.candidate, 600, 5, lambda _: ("image",))
        deadline = monotonic() + 3
        while not player.candidate.ready or not player.cover_for(player.candidate):
            assert not see(111, FIRST).song.title
            assert monotonic() < deadline
            sleep(.01)
        assert dj_history.history(VIDEO, 3600) == []
        prepared = player.candidate
        slot = see(121, SECOND)
        assert slot is prepared and slot.confirmed and slot.lyrics is song
        assert slot.song.position(120) == pytest.approx(51)
        assert player.cover_for(slot).data == b"cover"
        assert sorted(calls) == ["art", "lyrics"]
        player.history_job.result(timeout=3)
        assert not see(130, None).song.title
    finally:
        player.close()
    player = dj.Player()
    try:
        see(109, None)
        if player.history_job:
            player.history_job.result(timeout=3)
        replay = see(109, None)
        assert replay.song.title == "One" and replay.status == "Saved match"
        assert replay.key == slot.key
        assert not see(99, None).song.title
        assert not see(120, None).song.title
        assert not see(121, FIRST).song.title
        assert not see(124, "miss").song.title and player.candidate is None
    finally:
        player.close()


def test_history_respects_duration_expiry_overlap_and_privacy(monkeypatch):
    assert not dj_history.history(VIDEO, 3600, FIRST)
    assert dj_history.history(VIDEO, 3600, SECOND) == [SECOND]
    assert not dj_history.history(VIDEO, 3500)
    assert not dj_history.history("00000000000", 3600)
    other = Recognition("Guest", "New", 111, 81, first=(101, 71))
    assert dj_history.history(VIDEO, 3600, other) == [other]
    assert not (dj.directory() / f"{VIDEO}.sync.json").exists()
    monkeypatch.setenv("LYRICA_DJ_HISTORY", "0")
    assert not dj_history.history(VIDEO, 3600, SECOND)
    monkeypatch.delenv("LYRICA_DJ_HISTORY")
    now = dj_history.time.time()
    monkeypatch.setattr(dj_history.time, "time", lambda: now + dj_history.TTL + 10)
    assert not dj_history.history(VIDEO, 3600)


def test_candidate_does_not_override_a_list_and_unsupported_guess_is_discarded(monkeypatch):
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    p = dj.Player()
    try:
        assert p.import_text(VIDEO, 3600, "0:00 Listed - Existing")
        assert p.observe(VIDEO, "Session", 3600, 112, recognition=FIRST).song.title == "Existing"
        assert p.observe(VIDEO, "Session", 3600, 113, recognition="miss").song.title == "Existing"
        assert p.candidate is None
        assert not dj_history.history(VIDEO, 3600)
    finally:
        p.close()


def test_ibiza_only_for_the_right_video_and_duration():
    songs = dj.load("a4beS2iGv_E", "live session", 1688.5)
    assert sum(bool(s.title) for s in songs) == 8
    assert next(s for s in songs if s.start <= 265 < s.end).title == "CLUBHOUSE"
    assert not dj.load("a4beS2iGv_E", "live session", 1800)

def test_setdigger_requires_own_video_and_timed_rows(monkeypatch):
    import html
    import json

    from lyrica import dj_catalog

    def page(key, timestamps):
        rows = [[0, {"artist": [0, "DJ"], "title": [0, f"Track {i}"],
                     "timestamp": [0, at]}] for i, at in enumerate(timestamps)]
        body = {"setlist": [0, {"videoId": [0, key], "tracks": [1, rows]}],
                "related": [0, {"videoId": [0, VIDEO]}]}
        return '<astro-island props="' + html.escape(json.dumps(body)) + '"></astro-island>'

    parse = dj_catalog._parse_setdigger
    stamps = [0, 100, 390]
    good = parse(page(VIDEO, stamps), VIDEO, 600)
    assert not parse(page("12345678901", stamps), VIDEO, 600)
    assert not parse(page(VIDEO, stamps), VIDEO, 300)
    assert not parse(page(VIDEO, [0, -1, 34]), VIDEO, 600)
    songs = dj.parse(good, 600)
    assert songs[1].title == "Track 1" and songs[1].end == 280
    assert not songs[2].title
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "1")
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "DJ set"))
    monkeypatch.setattr(dj_catalog, "_public", lambda *_: "00:20 X - One\n1:00 ID")
    monkeypatch.setattr(dj_catalog, "_setdigger", lambda *_: good)
    result = dj.load(VIDEO, "DJ set", 3600)
    assert result[0].title == "Track 0"
    assert result[0].end == 20
    assert result[1] == dj.Segment(20, 60, "X", "One")
    assert sum(bool(s.title) for s in result) == 4

    monkeypatch.setattr(dj_catalog, "_setdigger", lambda *_: pytest.fail("unexpected retry"))
    assert dj_catalog.public(VIDEO, 3600)[1] == good
    assert not dj_catalog.public(VIDEO, 1800)[1]


def test_second_list_fills_only_holes_and_keeps_original_song_start():
    base = dj.parse("00:00 A - One\n2:00 ID - ID\n5:00 B - Two", 600)
    other = dj.parse("1:00 C - Earlier\n3:00 D - Later", 600)
    songs = dj._complete_list(base, other)
    assert [(s.start, s.end, s.title) for s in songs] == [
        (0, 120, "One"), (120, 180, ""), (180, 300, "Later"), (300, 600, "Two")]


def test_adjacent_release_annotations_in_public_lists_are_one_occurrence(monkeypatch):
    from lyrica import dj_catalog

    text = """0:00 Pegassi - Spectral Bells (unreleased)
2:00 Pegassi - Spectral Bells
4:55 Karish - Drowning (unreleased)
5:30 KARISH - Drowning
8:12 Karish - Drowning (Guest Remix)
10:00 Artist - unreleased
11:00 Pegassi - Spectral Bells"""
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "1")
    monkeypatch.setattr(dj_catalog, "video_info", lambda *_: ("", "DJ set"))
    monkeypatch.setattr(dj_catalog, "public", lambda *_: ("", text, ""))
    songs = dj.load(VIDEO, "DJ Set", 1800)
    assert [(s.start, s.end, s.title) for s in songs] == [
        (0, 295, "Spectral Bells"), (295, 492, "Drowning"),
        (492, 600, "Drowning (Guest Remix)"), (600, 660, ""),
        (660, 1800, "Spectral Bells")]
    assert len(dj.parse("0:00 A - Same\n2:00 A - Same", 300)) == 2


def test_replay_of_connected_windows_does_not_restart_the_card(monkeypatch):
    calls = []
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: calls.append(1))
    dj_history.history(VIDEO, 3600, SECOND)
    later = Recognition("Artist", "One", 131, 62.55, first=(110, 40.5))
    dj_history.history(VIDEO, 3600, later)
    p = dj.Player()
    try:
        def show(at):
            return p.observe(VIDEO, "Live from Ibiza", 3600, at)
        show(102)
        if p.history_job:
            p.history_job.result(timeout=3)
        first = show(103)
        assert first.song.title == "One"
        assert show(117) is first
        assert show(137) is first
        assert show(137).song.position(137) == pytest.approx(68.85)
        assert not show(142).song.title
    finally:
        p.close()


def test_credit_and_duration_are_checked_on_the_recording_not_the_video(monkeypatch):
    from lyrica import dj_card

    song = dj.Segment(0, 295, "Pegassi", "Spectral Bells")
    match = (194, "Spectral Bells")
    captured = []

    def lookup(candidates, seconds, album):
        captured.append((seconds, album))
        return record

    monkeypatch.setattr(dj, "fetch_for_candidates", lookup)
    monkeypatch.setattr(artwork, "dj_reference", lambda *_: match)
    record = Lyrics(synced=True, lines=[(2, "words")], resolved=("Pegassi", "Spectral Bells"))
    assert dj._resolve(VIDEO, song)[1] is record
    assert captured == [match]
    for fields in [("Another", song.title), (song.artist, "Other"),
                   (song.artist, "Spectral Bells (Guest Remix)")]:
        record.resolved = fields
        assert dj._resolve(VIDEO, song)[1] is None
    record.resolved = (song.artist, song.title)
    record.lines = [(250, "wrong version")]
    assert dj._resolve(VIDEO, song)[1] is None
    slot = dj.Slot("a", song)
    assert dj_card.lyric_label(slot) == "Finding lyrics..."
    slot.ready = True
    assert dj_card.lyric_label(slot) == ""
    slot.lyrics = Lyrics()
    assert dj_card.lyric_label(slot) == ""
    slot.lyrics = Lyrics(plain="Text")
    assert dj_card.lyric_label(slot) == "Untimed lyrics"
    record = Lyrics(instrumental=True, exact=False)
    assert dj._resolve(VIDEO, song)[1] is None
    record.exact = True
    slot.lyrics = dj._resolve(VIDEO, song)[1]
    assert dj_card.lyric_label(slot) == "Instrumental"


def test_named_remixes_cannot_borrow_the_original_or_a_different_remix(monkeypatch):
    song = dj.Segment(10, 210, "B", "Water (First Remix)")
    result = Lyrics(synced=True, lines=[(1, "hello")])
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: result)
    for title in ["Water", "Water (Other Remix)", "Water (Radio Edit)"]:
        result.resolved = ("B", title)
        assert dj._recording_lyrics(song) is None
    result.resolved = ("B", song.title)
    assert dj._recording_lyrics(song) is result


def test_deezer_credits_and_duration_must_match_the_same_edition():
    url = "https://cdn-images.dzcdn.net/images/cover/" + "a" * 32 + "/500.jpg"
    one = {"artist": {"name": "A"}, "title": "Title", "duration": 185,
           "album": {"title": "Release", "cover_big": url}}
    rows = [one, dict(one, title="Title (Live)", duration=200)]
    assert artwork._remember_dj_release(rows, "A", "Title", url) == (185, "Release")
    assert artwork.dj_reference("A", "Title") == (185, "Release")
    assert not artwork.dj_reference("B", "Title")
    assert not artwork._dj_release([*rows, dict(one, duration=254)], "A", "Title", url)


def test_candidate_keeps_list_identity_until_two_matches(monkeypatch):
    from lyrica import dj_card

    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    player = dj.Player()
    try:
        assert player.import_text(VIDEO, 3600, "0:00 Listed - Existing")
        listed = player.observe(VIDEO, "Session", 3600, 112, recognition=FIRST)
        assert listed.song.title == "Existing" and "Verifying" in dj_card.badge(listed)[0]
        live = player.observe(VIDEO, "Session", 3600, 122, recognition=SECOND)
        assert live.song.title == "One" and "Audio confirmed" in dj_card.badge(live)[0]
        assert player.observe(VIDEO, "Session", 3600, 210, recognition="error") is listed
        assert dj_card.badge(listed)[0] == "Tracklist · Audio error"
        player.observe(VIDEO, "Session", 3600, 215)
        assert dj_card.badge(listed)[0] == "From tracklist"
    finally:
        player.close()


def test_public_remixer_field_does_not_become_the_song_title():
    songs = dj._public_tracks("8:12 Blow ya mind - (Nato Rework) (unreleased)", 900)
    assert songs[0].artist == "Nato"
    assert songs[0].title == "Blow ya mind (Nato Rework)"
