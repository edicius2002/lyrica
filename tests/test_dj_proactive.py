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
    monkeypatch.delenv("LYRICA_DJ_HISTORY", raising=False)
    monkeypatch.setattr(dj.youtube, "description_for", lambda _: "")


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
        assert replay.song.title == "One" and replay.status == "Audio guardado"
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
    monkeypatch.setattr(dj_catalog, "_public", lambda *_: "00:20 X - One")
    monkeypatch.setattr(dj_catalog, "_setdigger", lambda *_: good)
    result = dj.load(VIDEO, "DJ set", 3600)
    assert result[0].title == "Track 0"
    assert sum(bool(s.title) for s in result) == 3

    monkeypatch.setattr(dj_catalog, "_setdigger", lambda *_: pytest.fail("unexpected retry"))
    assert dj_catalog.public(VIDEO, 3600)[1] == good
    assert not dj_catalog.public(VIDEO, 1800)[1]


def test_second_list_fills_only_holes_and_keeps_original_song_start():
    base = dj.parse("00:00 A - One\n2:00 ID - ID\n5:00 B - Two", 600)
    other = dj.parse("1:00 C - Earlier\n3:00 D - Later", 600)
    songs = dj._complete_list(base, other)
    assert [(s.start, s.end, s.title) for s in songs] == [
        (0, 120, "One"), (120, 180, ""), (180, 300, "Later"), (300, 600, "Two")]
