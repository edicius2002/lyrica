"""Selection reads and eviction run against temporary SQLite files only."""

from lyrica.library.client import ClientStore
from lyrica.library.contract import source_track_key


def song(title="A", *, duration=200, number=1):
    return dict(source="spotify", external_id="", app="Spotify.exe", artist="Singer",
                title=title, album="Album", duration=duration, track_number=number)


def ready(req, version=1):
    return dict(status="ready", track_id=source_track_key(req), revision=version,
                offset_ms=version * 100, lyrics=None, cover=None, retry_at=0,
                release=dict(artist="Singer", title=req["title"], album="Album"))


def test_selection_does_not_need_the_writer_lock(tmp_path):
    store = ClientStore(tmp_path / "cache.sqlite")
    req = song()
    store.remember(req, ready(req), content=True)
    with store.db(write=True) as db:
        db.execute("UPDATE tracks SET offset=300")
        assert store.playback(req) == (ready(req), 100)
    assert store.playback(req) == (ready(req), 300)


def test_selection_keeps_one_snapshot_then_observes_replacement(tmp_path, monkeypatch):
    store = ClientStore(tmp_path / "cache.sqlite")
    with store.db() as db:
        db.execute("PRAGMA journal_mode=WAL")
    other = ClientStore(store.path)
    req = song()
    store.remember(req, ready(req), content=True)
    original = store._cached

    def replace_between_reads(*args, **kwargs):
        cached = original(*args, **kwargs)
        other.remember(req, ready(req, 2), content=True)
        return cached

    with monkeypatch.context() as patch:
        patch.setattr(store, "_cached", replace_between_reads)
        assert store.playback(req) == (ready(req), 100)
    assert store.playback(req) == (ready(req, 2), 200)
    other.edit(req, "manual", -500)
    assert store.playback(req) == (ready(req, 2), -500)


def test_selection_rechecks_aliases_and_ambiguity(tmp_path):
    store = ClientStore(tmp_path / "cache.sqlite")
    anchor, replay = song(), song(duration=200.3, number=0)
    store.remember(anchor, ready(anchor), content=True)
    assert store.playback(replay) == (ready(anchor), 100)
    other = song(number=2, duration=200.6)
    store.remember(other, ready(other, 2), content=True)
    assert store.playback(replay) == (None, 0)
    assert store.playback(anchor) == (ready(anchor), 100)


def test_replays_beat_one_offs_in_pressure_but_are_still_evictable(tmp_path):
    store = ClientStore(tmp_path / "cache.sqlite")
    favorite, once, new, last = (song(t) for t in "ABCD")
    for req in (favorite, once):
        store.remember(req, ready(req), content=True)
    with store.db() as db:
        size = db.execute("SELECT bytes FROM usage LIMIT 1").fetchone()[0]
    for req in (favorite, favorite, once):
        assert store.playback(req)[0]
    # Background checks and other reads must not inflate play counts.
    for _ in range(3):
        assert store.cached(once)
    store.budget = int(size * 2.6)
    store.remember(new, ready(new), content=True)
    assert store.cached(once) is None
    assert store.cached(favorite)
    assert store.cached(new)
    store.budget = 1
    store.remember(last, ready(last), content=True)
    assert store.playback(favorite) == (None, 100)
    assert store.playback(last) == (ready(last), 100)


def test_active_legacy_answer_survives_pressure_under_a_different_observation(tmp_path):
    store = ClientStore(tmp_path / "cache.sqlite")
    first, replay = song(), song(duration=200.3)
    store.remember(first, ready(first), content=True)
    with store.db(write=True) as db:
        db.execute("UPDATE answers SET key=?", (store.cache_key(first),))
        db.execute("UPDATE usage SET key=?", (store.cache_key(first),))
    assert store.cache_key(first) != store.cache_key(replay)
    assert store.playback(replay)[0] == ready(first)
    store.active = replay
    store.budget = 1
    store.remember(song("B"), ready(song("B")), content=True)
    assert store.playback(replay) == (ready(first), 100)
