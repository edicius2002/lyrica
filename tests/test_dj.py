"""DJ sets retain the video transport while songs change underneath it."""
from threading import Event, get_ident
from time import monotonic, sleep

import pytest
from dj_helpers import close_player

from lyrica import dj
from lyrica.lyrics import Lyrics


def test_official_or_fan_chapters_keep_edits_and_distinguish_repeated_tracks():
    songs = dj.parse("""Tracklist
    1. [0:00:00] Chicane - Sunstroke (Disco Citizens Evolution Mix) [Modena]
    04:59 - Lufthaus – To The Light [Armada]
    7:00 ID - ID
    09:00 Chicane - Sunstroke (Disco Citizens Evolution Mix) [Modena]
    13:00 Someone - Impossible
    """, 720)
    assert len(songs) == 4
    assert songs[0].title == "Sunstroke (Disco Citizens Evolution Mix)"
    assert songs[1].artist == "Lufthaus" and songs[1].title == "To The Light"
    assert songs[1].end == 420 and not songs[2].title
    assert songs[3].end == 720
    assert songs[0].key("abcdefghijk") != songs[3].key("abcdefghijk")


def test_cue_clock_counts_cd_frames_and_blocks_conflicting_marks():
    assert dj.parse('TRACK 01 AUDIO\nPERFORMER "A"\nTITLE "B"\nINDEX 01 03:10:30',
                    300)[0].start == 190.4
    assert not dj.parse('00:00 A - B\n00:00 C - D', 300)[0].artist


def test_clock_corrects_tempo_in_both_directions_and_contains_seeks():
    song = dj.Segment(600, 780, "A", "B", ((600, 45), (650, 97), (710, 159.4)))
    assert song.position(720) == pytest.approx(169.8)
    assert song.seek(169.8, 725) == pytest.approx(720)
    assert song.seek(5, 710) is None
    assert song.seek(250, 710) is None
    loop = dj.Segment(0, 140, "A", "B", ((0, 0), (60, 60), (80, 64), (120, 104)))
    assert loop.position(75) == 75
    assert loop.position(90) == 74
    assert loop.seek(74, 90) == 90



def wait_for(read):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        result = read()
        if result:
            return result
        sleep(.01)
    pytest.fail("worker did not publish a DJ result")


VIDEO = "abcdefghijk"


@pytest.mark.parametrize("change_video, private_file", [(False, False), (True, False),
                                                         (True, True)])
def test_local_listing_bypasses_blocked_lookup_and_wins_when_it_finishes(
        monkeypatch, tmp_path, change_video, private_file):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    monkeypatch.setattr(dj.youtube, "api_key", lambda: "")
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", "DJ set"))
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "1")
    started, release = Event(), Event()
    reads, lookups, writes = [], [], []
    original_read = dj._read

    def read(path):
        reads.append(get_ident())
        return original_read(path)

    def public(video, *_, preview=None):
        lookups.append(video)
        started.set()
        release.wait(10)
        return "0:00 A - Stale\n2:00 B - Second\n4:00 C - Third", "", ""

    monkeypatch.setattr(dj, "_read", read)
    monkeypatch.setattr(dj.dj_catalog, "public", public)
    monkeypatch.setattr(dj.dj_cache, "save", lambda *a, **kw: writes.append(a))
    player = dj.Player()
    try:
        def observe(video, chapters=""):
            return player.observe(video, "DJ set", 1800, 42, chapters)

        wait_for(lambda: (observe(VIDEO), started.is_set())[1])
        current = "01234567890" if change_video else VIDEO
        if private_file:
            (dj.directory() / f"{current}.txt").write_text("0:00 Singer - Private")
        chapters = "0:00 A - Local\n2:00 B - Second\n4:00 C - Third"
        expected = "Private" if private_file else "Local"
        wait_for(lambda: observe(current, chapters).song.title == expected)
        assert reads and get_ident() not in reads
        assert lookups == [VIDEO]
        release.set()

        def finished():
            with player.listings._lock:
                return "remote" not in player.listings._active

        wait_for(finished)
        assert not player.listings.drain()
        assert observe(current, chapters).song.title == expected
        assert not writes
    finally:
        release.set()
        close_player(player)


def test_preload_survives_song_change_and_unknowns_stop_display(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    (tmp_path / "dj").mkdir()
    (tmp_path / "dj" / f"{VIDEO}.txt").write_text(
        "0:00 A - First\n0:35 B - Second\n1:00 ID - ID\n1:30 A - First\n")
    seen = []

    def fetch(candidates, duration, album):
        seen.append((candidates[0].title, duration))
        return Lyrics(lines=[(0, candidates[0].title)], synced=True)

    monkeypatch.setattr(dj, "fetch_for_candidates", fetch)
    player = dj.Player()
    try:
        def observe(t):
            return player.observe(VIDEO, "Free session", 160, t)
        first = wait_for(lambda: observe(2))
        wait_for(lambda: observe(2) and first.ready and len(seen) == 2)
        assert sorted(seen) == [("First", 0), ("Second", 0)]
        assert wait_for(lambda: observe(35).lyrics).lines[0][1] == "Second"
        assert observe(75).ready and observe(75).lyrics is None
        assert observe(95).key != first.key
        assert observe(5).key == first.key
        assert player.observe("01234567890", "Another", 160, 2) is None
        assert player.observe("", "", 0, 0) is None
    finally:
        close_player(player)


def test_auto_mix_requires_evidence_and_valid_video_id(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    calls = []
    chapters = "0:00 A - B\n2:00 C - D\n3:20 E - F\n"

    def describe(key):
        calls.append(key)
        return chapters, ""

    monkeypatch.setattr(dj.youtube, "metadata_for", describe)
    assert not dj.load("../bad", "DJ set", 900)
    assert not dj.load(VIDEO, "Camera setup", 900)
    assert not calls
    assert len(dj.load(VIDEO, "House DJ mix", 900)) == 3
    assert calls == [VIDEO]


def test_word_alignment_links_unique_phrases_but_not_repeated_choruses():
    from lyrica.dj_words import align

    words = "mi casa mira hacia el verde bosque de la ciudad".split()
    track = Lyrics(words=[[(40 + i * .5, 40.5 + i * .5, w) for i, w in enumerate(words)]])
    spoken = [(602 + i * .5 / 1.04, w) for i, w in enumerate(words)]
    points = align(track, spoken)
    assert len(points) >= 2
    assert dj.Segment(600, 700, "A", "B", points).position(610) == pytest.approx(48.32)
    track.words.append([(x + 30, y + 30, w) for x, y, w in track.words[0]])
    assert not align(track, spoken)


def test_indexed_recording_is_used_without_a_published_tracklist(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    dj.directory().mkdir()
    title = "Live session"
    song = dj.Segment(60, 120, "Mar", "Viento")
    data = {"tracklist": "1:00 Mar - Viento\n2:00 ID - ID",
            "anchors": {song.key(VIDEO): [[65, 40], [85, 60.8]]}}
    (dj.directory() / f"{VIDEO}.sync.json").write_text(json.dumps(data))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: pytest.fail("unneeded API call"))
    items = dj.load(VIDEO, title, 1000)
    assert not items[0].title and not items[2].title
    assert items[1].position(90) == pytest.approx(66)


def test_local_chapters_accept_confirmed_audio_even_if_marks_differ(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    dj.directory().mkdir()
    song = dj.Segment(64, 100, "Mar", "Viento")
    (dj.directory() / f"{VIDEO}.txt").write_text("1:00 Mar - Viento\n2:00 Rio - Luz")
    data = {"tracklist": "1:04 Mar - Viento\n1:40 ID - ID",
            "anchors": {song.key(VIDEO): [[64, 30], [84, 51]]}}
    (dj.directory() / f"{VIDEO}.sync.json").write_text(json.dumps(data))
    items = dj.load(VIDEO, "Set", 300)
    assert items[1].position(74) == 40.5
    assert items[2].position(125) == 5


def test_youtube_only_returns_the_description_of_the_requested_video(monkeypatch):
    monkeypatch.setattr(dj.youtube, "api_key", lambda: "dummy")
    monkeypatch.setattr(dj.youtube, "_get", lambda *_: {"items": [
        {"id": "other", "snippet": {"description": "not ours"}},
        {"id": VIDEO, "snippet": {"description": "our chapters"}}]})
    assert dj.youtube.metadata_for(VIDEO) == ("our chapters", "")
    assert dj.youtube.metadata_for("other") == ("", "")


def test_auto_mix_does_not_override_a_normal_song_with_three_generic_labels(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: (
        "0:00 Intro\n0:30 Camera - Setup\n1:20 ID - ID\n3:20 Outro", ""))
    assert not dj.load(VIDEO, "Mix tutorial", 900)


def test_native_chapters_can_identify_a_set_without_sending_a_query(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: pytest.fail("unneeded API call"))
    native = "0:00 A - Test\n02:00 B - Test\n5:30 C - Test"
    assert len(dj.load(VIDEO, "House DJ Set", 900, native)) == 3
    assert not dj.load(VIDEO, "Home movies", 900, native)


def test_ranged_chapters_with_title_first_and_uncredited_gaps(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: pytest.fail("unneeded lookup"))
    rows = """00:00 - 01:00 North - Guest
    01:00 - 03:00 South - DJ Example
    37:10 - 41:00 CLUBHOUSE - MCR-T & Six Sex & Victoria
    41:00 - 44:25 East - DJ Example & Guest"""
    for text in [rows, rows.replace(" - ", " ", 1), rows.replace(":00 - ", ":00 ")]:
        songs = dj.load(VIDEO, "DJ Example - Live From Medellin", 3181.021, text)
        assert songs[0] == dj.Segment(0, 60, "Guest", "North")
        assert songs[2] == dj.Segment(180, 2230, "", "")
        assert songs[3] == dj.Segment(2230, 2460, "MCR-T & Six Sex & Victoria", "CLUBHOUSE")
        assert songs[-1] == dj.Segment(2665, 3181.021, "", "")
    normal = dj.parse("0:00 - 2:10 Artist - Song\n2:30 - 3:11 B - Moon", 200)
    assert normal[0] == dj.Segment(0, 130, "Artist", "Song")
    assert normal[1] == dj.Segment(130, 150, "", "")


def test_likely_live_set_keeps_dj_card_without_a_list_and_accepts_late_chapters(
        monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))
    monkeypatch.setenv("LYRICA_DJ_PUBLIC_LISTS", "0")
    p = dj.Player()
    try:
        def observe(chapters=""):
            return p.observe(VIDEO, "MCR-T - Live From Medellin", 3181.021, 2300, chapters)

        observe()
        wait_for(lambda: (observe(), p.searching is None)[1])
        slot = observe()
        assert slot and not slot.song.title and "DJ" in slot.status
        rows = "00:00 A - First\n03:00 B - Second\n37:10 C - Third"
        assert wait_for(lambda: observe(rows).song.title) == "Third"
        assert p.observe("9876543210a", "Camera setup", 3181, 2300) is None
    finally:
        close_player(p)


def test_short_dj_set_keeps_card_when_search_finishes(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))
    player = dj.Player()
    try:
        def observe():
            return player.observe(VIDEO, "Sunset DJ Set", 900, 42)

        observe()
        wait_for(lambda: (observe(), player.searching is None)[1])
        slot = observe()
        assert slot and "No tracklist" in slot.status
    finally:
        close_player(player)


@pytest.mark.parametrize("title,channel", [
    ("CLOUDY F2F ADRIÁN MILLS F2F AZYR | FACE 2 FACE: ADE", "F2F DIGITAL TV"),
    ("GALOPP | Fun Club by EXIL | Playground Edition in Zurich", "amebe"),
    ("Sunset [SET]", ""),
    ("Bajo el sol #DJSET", ""),
    ("Sesion de verano", ""),
    ("Noche en Lima", "HÖR BERLIN"),
    ("Guest | Intercell", ""),
    ("Sunrise", "Boiler Room"),
    ("Fred again.. - Rooftop Live (Arun’s Roof, London)", "Fred again . ."),
])
def test_set_signals_reach_card_and_tracklist_search(title, channel, monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: (
        "0:00 A - First\n2:00 B - Second\n4:00 C - Third", ""))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    player = dj.Player()
    try:
        def observe():
            return player.observe(VIDEO, title, 1800, 42, channel=channel)

        assert observe() is not None
        assert wait_for(lambda: observe().song.title) == "First"
    finally:
        close_player(player)


def test_set_signals_exclude_spoken_content_and_individual_editions():
    assert not dj.likely_set("Guest interview", 3600, "Boiler Room")
    assert not dj.likely_set("A - First (Extended Mix)", 380)
    assert not dj.likely_set("Sunrise", 200, "Intercell")
    assert not dj.likely_set("How to set up a camera", 1800)
    assert not dj.likely_set("Sunrise", 1800, "Boiler Room Fans")
    assert not dj.likely_set("Face to face meeting", 3600)
    assert not dj.likely_set("F2F interview", 3600, "F2F DIGITAL TV")
    assert not dj.likely_set("A - Rooftop Live", 480)
    assert not dj.likely_set("A - Live (London)", 3600)


def test_marked_set_survives_restart_without_a_list(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))
    player = dj.Player()
    try:
        assert player.observe(VIDEO, "Sunset", 900, 42) is None
        player.toggle_tag(VIDEO)
        assert player.observe(VIDEO, "Sunset", 900, 42)
    finally:
        close_player(player)
    player = dj.Player()
    try:
        def observe():
            return player.observe(VIDEO, "Sunset", 900, 42)

        observe()
        wait_for(lambda: (observe(), player.searching is None)[1])
        assert observe().status.endswith("No tracklist")
        assert player.observe("abcdefghij0", "Sunset", 900, 42) is None
        player.toggle_tag(VIDEO)
        assert observe() is None
    finally:
        close_player(player)


def test_late_chapters_do_not_restart_live_card(monkeypatch, tmp_path):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dj, "fetch_for_candidates", lambda *_: None)
    monkeypatch.setattr(dj.youtube, "metadata_for", lambda _: ("", ""))
    player = dj.Player()
    hit = dj.Recognition("A", "First", 40, 10)
    try:
        slot = player.observe(VIDEO, "DJ set", 900, 45, recognition=hit)
        chapters = "0:00 A - First\n2:00 B - Second\n4:00 C - Third"
        assert player.observe(VIDEO, "DJ set", 900, 46, chapters, hit) is slot
    finally:
        close_player(player)


def test_public_video_description_requires_matching_id_and_duration():
    import json

    from lyrica import dj_catalog

    info = {"videoId": VIDEO, "lengthSeconds": "3182", "shortDescription": "1:00 A - First"}
    page = 'var player = {"videoDetails":' + json.dumps(info) + '};'
    assert dj_catalog._video_info(page, VIDEO, 3181)[0] == info["shortDescription"]
    assert not dj_catalog._video_info(page, "9876543210a", 3181)[0]
    assert not dj_catalog._video_info(page, VIDEO, 55)[0]
    assert not dj_catalog._video_info(page[:-10], VIDEO, 3181)[0]
