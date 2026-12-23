from time import monotonic, sleep

import pytest

from lyrica import browser_source as bs
from lyrica import dj
from lyrica.lyrics import Lyrics

VIDEO = "mzbqVEe-Hk8"


@pytest.mark.parametrize("title", ["MCR-T at Hungry4 Lisbon 2026",
                                   "Malugi | Awakenings Festival 2026",
                                   "ANHEDONIA | EMERGENT. Exclusive Error Klub III 2026"])
def test_event_titles_accept_confirmed_chapters(monkeypatch, tmp_path, title):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    chapters = "0:00 A - One\n10:00 B - Two\n20:00 C - Three"
    assert len(dj.load(VIDEO, title, 5059, chapters)) == 3


def test_live_reports_require_a_recent_video_clock():
    hit = dict(artist="Alice Deejay", title="Better Off Alone", at=4870, offset=37)
    tab = dict(site="YouTube", external_id=VIDEO, title="Live", artist="channel",
               duration=7326, position=4883, recognition=hit)
    assert bs._Tab.parse(tab, 2).identity.recognition == bs.Recognition(**hit)
    for change in [dict(site="YouTube Music"), dict(external_id=""), dict(position=4910),
                   dict(position=15), dict(recognition=hit | {"audio": "raw"}),
                   dict(recognition=hit | {"offset": float("nan")})]:
        with pytest.raises(ValueError):
            bs._Tab.parse(tab | change, 2)


def test_single_recognition_tracks_clock_reuses_lyrics_and_expires(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    seen = []

    def lookup(candidates, duration, album):
        seen.append((candidates[0].title, duration))
        return Lyrics(lines=[(0, "line")], synced=True)

    monkeypatch.setattr(dj, "fetch_for_candidates", lookup)
    player = dj.Player()

    def observe(position, reading):
        # A live-only test must not race the bundled Hungry4 listing for VIDEO.
        return player.observe("a1b2c3d4e5f", "unofficial", 7326, position, recognition=reading)

    try:
        assert observe(100, "listening").status
        hit = bs.Recognition("Alice Deejay", "Better Off Alone", 100, 32)
        slot = observe(110, hit)
        deadline = monotonic() + 3
        while not slot.ready and monotonic() < deadline:
            sleep(.01)
            assert observe(111, hit) is slot
        assert slot.lyrics and slot.song.position(111) == 43
        again = bs.Recognition(hit.artist, hit.title, 120, 53)
        assert observe(131, again) is slot
        assert slot.song.position(130) == pytest.approx(63.5)
        assert seen == [(hit.title, 0)]
        assert not observe(170, again).song.title
        assert not observe(20, hit).song.title
        assert observe(170, "miss").status == "Sin coincidencia"
        assert observe(180, None) is None
        assert not player.observe("abcdefghijk", "another", 100, 2)
    finally:
        player.close()
