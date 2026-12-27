"""Tk should wait only for the part of a frame that drawing has not used."""
from types import SimpleNamespace

import pytest

from lyrica.sessions import Snapshot


@pytest.mark.parametrize(("playing", "work_ms", "card_pending", "delay_ms"), [
    (True, 0, False, 16),
    (True, 8, False, 8),
    (True, 28, False, 1),
    (False, 8, False, 92),
    (True, 4, True, 8),
    (True, 13, True, 1),
], ids=["idle-frame", "half-frame", "overrun", "paused", "card-due", "card-overdue"])
def test_tick_accounts_for_frame_cost_once(overlay, monkeypatch, playing, work_ms,
                                         card_pending, delay_ms):
    from lyrica import app

    now = app.OUTGOING_FADE_S - 0.0115
    scheduled = []
    snap = Snapshot(app="Player.exe", artist="A", title="B", ok=True, playing=playing)
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(overlay, "reader", SimpleNamespace(snapshot=snap))
    monkeypatch.setattr(overlay, "_library", None)
    monkeypatch.setattr(overlay, "_dj", None)
    monkeypatch.setattr(overlay, "_advance_beam", lambda: True)
    monkeypatch.setattr(overlay.root, "after", lambda ms, fn: scheduled.append((ms, fn)))
    overlay._fetching_key = snap.playback_key()
    overlay._shown.snapshot = snap
    if card_pending:
        overlay._loading = app.Track(snapshot=snap, deadline=0, lyrics_at=1)

    def draw(*args):
        nonlocal now
        now += work_ms / 1000

    monkeypatch.setattr(overlay, "_dj_header", SimpleNamespace(slot=None, sync=draw))
    overlay._tick()
    assert scheduled == [(delay_ms, overlay._tick)]
