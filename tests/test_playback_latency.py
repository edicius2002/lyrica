"""Simulated player transitions. No native window, playback or network."""
import logging
from dataclasses import replace
from statistics import median, quantiles
from types import SimpleNamespace

import pytest

from lyrica import app
from lyrica.library.client import Content, Update
from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot


def _ignore(*args, **kwargs):
    pass


def _headless(clock, source):
    """Drive the real selection, promotion, fade and scheduling logic without Tk."""
    panel = app.Overlay.__new__(app.Overlay)
    snap = Snapshot(app="private-player", ok=True, playing=True, title="private-title",
                    artist="private-artist", position=1, session_id="private-session")
    request = {"source": source, "external_id": "private-id"}
    panel._loading = panel._shown = app.Track(snapshot=Snapshot(ok=True, title="old"))
    panel._library_observation = lambda _: request
    panel.reader = SimpleNamespace(snapshot=snap)
    panel._library = SimpleNamespace(select=_ignore, updates=lambda: ())
    panel._workers = SimpleNamespace(new_track=_ignore, drain=lambda: (), submit=_ignore)
    panel._dj_header = SimpleNamespace(slot=None, sync=_ignore)
    panel.canvas = SimpleNamespace(itemconfigure=_ignore)
    panel.root = SimpleNamespace(after=lambda ms, _: clock.append(clock[-1] + ms))
    panel._views = {}
    panel._clear_views = panel._views.clear
    panel._card_for = lambda shown, _: (shown.title, shown.artist)
    panel._advance_beam = lambda: True
    panel.fetch_gen = 0
    panel._fetching_key = ""
    panel.line_index = -1
    panel._closing = panel._hidden = panel._compact = panel._scale_gliding = False
    panel._static_mount_pending = panel._lyrics_reveal_pending = False
    panel._dj = panel._demo = panel._echo = panel._browser_source = None
    panel._outgoing_fade_at = panel._lyrics_fade_at = panel._cut_fade_at = None
    panel._thumb_image = panel._backdrop_item = panel._collapse = panel._card_text = None
    panel._thumb_item = panel._artist_item = panel._title_item = None
    panel._drain_actions = panel._forget_cover = panel._place_thumb = _ignore
    panel._retarget_size = panel._lay_out_card = panel._refit_views = _ignore
    panel._advance_collapse = panel._advance_glides = _ignore
    panel._fade_text_scene = panel._show_backing = _ignore

    def mount(index, *args, **kwargs):
        panel.line_index = index
        panel._views[index] = SimpleNamespace(_visible=True, words=[], show_lit=_ignore)

    panel._go_to_line = mount
    return panel


@pytest.mark.parametrize("source", ["spotify", "youtube"])
@pytest.mark.parametrize(("origin", "path", "arrivals", "expected"), [
    ("local", "local_cache", range(0, 100, 5), (304, 304)),
    ("library", "pi", range(220, 620, 20), (432, 608.8)),
    ("lookup", "search", range(800, 2800, 100), (1776, 2628.8)),
])
def test_transition_percentiles(monkeypatch, caplog, source, origin, path, arrivals, expected):
    """Inclusive p50/p95 of 20 controlled arrivals for each source/path."""
    caplog.set_level(logging.INFO, logger=app.__name__)
    clock = []
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: clock[-1] / 1000))
    elapsed = []
    for arrival in arrivals:
        caplog.clear()
        clock[:] = [0]
        panel = _headless(clock, source)
        content = Content.parse({"lyrics": None, "release": {}, "cover": None}, origin=origin)
        content = replace(content, lyrics=Lyrics(lines=[(0, "private-line")], synced=True))
        updates = [Update(1, 0, content, partial="lyrics")]
        panel._library.updates = lambda q=updates, at=arrival: (
            [q.pop()] if q and clock[-1] >= at else [])
        while clock[-1] <= arrival + 500:
            panel._tick()
        assert len(caplog.messages) == 2
        card, lyrics = caplog.messages
        assert "private" not in caplog.text
        assert "stage=card elapsed_ms=32" in card
        assert lyrics.startswith(f"playback latency source={source} path={path} stage=lyrics ")
        assert lyrics.endswith(" card_ms=32")
        elapsed.append(int(lyrics.split("elapsed_ms=")[1].split()[0]))
    assert (median(elapsed), quantiles(elapsed, n=100, method="inclusive")[94]) == expected


def test_generations_and_hidden_rows_do_not_report_lyrics(monkeypatch, caplog):
    clock = [0]
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: clock[-1] / 1000))
    caplog.set_level(logging.INFO, logger=app.__name__)
    panel = _headless(clock, "private-source")
    panel._tick()
    panel.reader.snapshot = replace(panel.reader.snapshot, title="next")
    panel._tick()
    old = Content.parse({"lyrics": None, "release": {}, "cover": None})
    panel._library.updates = lambda: [Update(1, 0, old)]
    for _ in range(12):
        panel._tick()
    assert caplog.messages == [
        "playback latency source=other path=library stage=card elapsed_ms=32"]
    panel._lyrics_state = app.LYRICS_PRESENT
    panel._views[panel.line_index] = SimpleNamespace(_visible=False)
    panel._record_playback_latency(1, 1)
    panel._views[panel.line_index]._visible = True
    panel._lyrics_reveal_pending = True
    panel._record_playback_latency(2, 2)
    assert len(caplog.messages) == 1


def test_confirmation_preserves_detection_and_skips_duplicate_card(monkeypatch, caplog):
    clock = [0]
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: clock[-1] / 1000))
    caplog.set_level(logging.INFO, logger=app.__name__)
    panel = _headless(clock, "spotify")
    snap = panel.reader.snapshot
    panel._start_fetch(snap, {"source": "spotify", "external_id": ""})
    clock.append(32)
    panel._promote()
    panel._card_text = (snap.title, "")
    panel._record_playback_latency(.032, .032)
    clock.append(150)
    panel._start_fetch(snap, {"source": "spotify", "external_id": "private-confirmed"})
    panel._promote()
    panel._record_playback_latency(.15, .15)
    assert panel._shown.timing.detected_at == 0
    assert panel._shown.timing.card_ms == 32
    assert len(caplog.messages) == 1


@pytest.mark.parametrize(("origin", "path"), [
    ("local_cache", "local_cache"), ("search", "search"), ("private-data", "local"),
])
def test_standalone_lyrics_keep_only_known_paths(origin, path):
    panel = _headless([0], "spotify")
    panel._library = None
    panel._loading.timing = app._PlaybackTiming(0, "spotify", "local")
    lyrics = Lyrics(lines=[(0, "x")], synced=True)
    lyrics._lookup_path = origin
    panel._workers.drain = lambda: [app.WorkerResult(0, "lyrics", lyrics)]
    panel._drain_worker_results()
    assert panel._loading.timing.path == path
