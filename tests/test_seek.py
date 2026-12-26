"""Click-to-seek: telling a click from a drag, and asking rather than assuming."""
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from conftest import queue_result

from lyrica import app, dj, sponsorblock
from lyrica.app import Overlay, Track
from lyrica.lyrics import Lyrics
from lyrica.sessions import NullSessionReader
from lyrica.sessions.base import SessionReader, Snapshot


class Recorder(SessionReader):
    """A reader that accepts or refuses a jump, and remembers being asked."""

    def __init__(self, accepts: bool = True):
        super().__init__()
        self.accepts = accepts
        self.asked: list[float] = []

    def _run(self):
        pass

    def seek(self, seconds: float) -> bool:
        self.asked.append(seconds)
        return self.accepts


def moved(press: tuple, now: tuple, slack: int = 4) -> bool:
    """The rule the overlay applies to tell a drag from a click."""
    return abs(now[0] - press[0]) > slack or abs(now[1] - press[1]) > slack


# --- click versus drag ------------------------------------------------------

def test_a_still_hand_is_a_click():
    assert not moved((100, 100), (100, 100))


def test_a_slightly_shaky_hand_is_still_a_click():
    # A hand never holds perfectly still. Without the slack, seeking would
    # almost never fire.
    assert not moved((100, 100), (103, 98))


def test_real_travel_is_a_drag():
    assert moved((100, 100), (140, 100))
    assert moved((100, 100), (100, 140))


def test_the_slack_is_symmetric():
    assert moved((100, 100), (94, 100))
    assert moved((100, 100), (100, 94))


# --- asking rather than assuming -------------------------------------------

def test_a_reader_reports_whether_the_jump_was_taken():
    accepting, refusing = Recorder(accepts=True), Recorder(accepts=False)
    assert accepting.seek(30.0) is True
    assert refusing.seek(30.0) is False


def test_a_reader_that_cannot_seek_says_so_rather_than_pretending():
    # Watching and controlling are separate permissions: an overlay outside the
    # player can only ask.
    assert SessionReader.seek(NullSessionReader(), 30.0) is False


def test_the_base_reader_refuses_by_default():
    # A new platform reader that forgets to implement this must fail closed,
    # not silently claim success.
    assert NullSessionReader("no player").seek(10.0) is False


@pytest.fixture
def panel():
    snapshot = Snapshot(
        app="browser", artist="Artist", title="Song", ok=True,
        session_id="bound-session")
    panel = Overlay.__new__(Overlay)
    panel.lyrics = Lyrics(lines=[(30.0, "line")], synced=True)
    panel._shown = panel._loading = Track(gen=7, snapshot=snapshot)
    panel._workers = app.TrackWorkers()
    panel.reader = SimpleNamespace(snapshot=snapshot)
    panel._views = {0: SimpleNamespace(y=10, height=20)}
    panel.offset = 0.0
    panel._cuts = sponsorblock.Cuts()
    panel._awaiting_seek = None
    panel._static_mount_pending = False
    yield panel
    panel._workers.close()


def test_overlay_seek_uses_visible_snapshot_without_blocking_ui(panel):
    started, release = Event(), Event()
    received = []

    def seek(seconds, snap):
        received.append((seconds, snap, get_ident()))
        started.set()
        return release.wait(2)

    panel.reader.seek = seek
    try:
        panel._seek_to_line_at(15)
        assert started.wait(2)
        assert received[0][:2] == (30.0, panel._shown.snapshot)
        assert received[0][2] != get_ident()
        assert panel._awaiting_seek is None
    finally:
        release.set()


def _request(panel, monkeypatch, accepted=True):
    jobs = {}
    monkeypatch.setattr(panel._workers, "submit", jobs.__setitem__)
    panel.reader.seek = lambda *_: accepted
    panel._seek_to_line_at(15)
    return jobs["seek"](Event())


@pytest.mark.parametrize("offset", [-4, 0, 4])
@pytest.mark.parametrize("mix", [False, True])
def test_seek_uses_recording_time_until_player_catches_up(panel, monkeypatch, offset, mix):
    now = 10.0
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now))
    snap = SimpleNamespace(ok=True, playing=True, playback_rate=1.5,
                           playback_key=panel._shown.snapshot.playback_key,
                           live_position=lambda: 0)
    panel.offset = offset
    if mix:
        song = dj.Segment(600, 900, "Artist", "Song", ((600, 0), (700, 110)))
        panel._shown.mix = dj.Slot("set", song)
        panel._mix_is_current = lambda: True
        start, rate = 600, 1.1
    else:
        panel._cuts = sponsorblock.Cuts(((0, 5),))
        start, rate = 5, 1.0
    queue_result(panel, _request(panel, monkeypatch))
    panel._drain_worker_results()
    panel._advance_seek(snap)
    assert panel._song_position(snap) + offset == pytest.approx(30)

    now += .4
    snap.playing = False
    panel._advance_seek(snap)
    assert panel._song_position(snap) + offset == pytest.approx(30 + .6 * rate)
    now += .8
    snap.playing = True
    panel._advance_seek(snap)
    assert panel._song_position(snap) + offset == pytest.approx(30 + .6 * rate)
    now += .2
    snap.live_position = lambda: start + (30 - offset) / rate + .9
    panel._advance_seek(snap)
    assert panel._awaiting_seek is None
    assert panel._song_position(snap) + offset == pytest.approx(30 + .9 * rate)


@pytest.mark.parametrize("mix", [False, True])
def test_accepted_seek_expires_even_while_paused(panel, monkeypatch, mix):
    now = 100.0
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now))
    if mix:
        panel._shown.mix = dj.Slot("set", dj.Segment(0, 180, "Singer", "Song"))
        panel._mix_is_current = lambda: True
    snap = panel.reader.snapshot
    queue_result(panel, _request(panel, monkeypatch))
    panel._drain_worker_results()
    panel._advance_seek(snap)
    assert panel._static_mount_pending
    panel._static_mount_pending = False
    now += 1
    panel._advance_seek(snap)
    assert panel._song_position(snap) == 30
    now += 1
    panel._advance_seek(snap)
    assert panel._awaiting_seek is None
    assert panel._static_mount_pending
    assert panel._song_position(snap) == 0


def test_rejected_and_outgoing_seeks_never_drive_the_clock(panel, monkeypatch):
    assert _request(panel, monkeypatch, accepted=False) is None
    assert panel._awaiting_seek is None

    queue_result(panel, _request(panel, monkeypatch))
    panel._loading = Track(gen=8)
    panel._drain_worker_results()
    assert panel._awaiting_seek is None
    assert not panel._static_mount_pending

    def unexpected(*_):
        pytest.fail("a fading track must not issue a new seek")

    monkeypatch.setattr(panel._workers, "submit", unexpected)
    panel._seek_to_line_at(15)
