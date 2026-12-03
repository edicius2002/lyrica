"""Drive the Windows reader with separately published Spotify media and timeline data."""
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from test_session_notifications import EventSource, Manager
from test_sessions import FakeWindowsManager, FakeWindowsSession

from lyrica.sessions.windows import WindowsSessionReader


class Player(FakeWindowsSession):
    def __init__(self):
        super().__init__("A", app="Spotify.exe")
        self.media.track_number = 2
        self.publish(298.053, 283, 0)

    def publish(self, duration, position, at):
        self.timeline = SimpleNamespace(
            end_time=timedelta(seconds=duration), position=timedelta(seconds=position),
            last_updated_time=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(seconds=at))

    def get_timeline_properties(self):
        return self.timeline


def capture():
    player = Player()
    reader = WindowsSessionReader()
    reader._manager = FakeWindowsManager([player])

    def read():
        return asyncio.run(reader._read())

    first = read()
    assert first.library_pending
    confirmed = read()
    assert not confirmed.library_pending
    assert first.observation_id == confirmed.observation_id != ""
    assert confirmed.track_number == 2
    return player, reader, read, confirmed


def test_metadata_first_rejects_cached_and_advancing_old_timeline_then_confirms_paused():
    p, _, read, a = capture()
    p.media.title = "B"
    p.media.track_number = 12
    b = read()
    assert b.library_pending and b.observation_id != a.observation_id
    assert read().library_pending
    p.publish(298.053, 284, 1)
    assert read().library_pending
    p.status = "PAUSED"
    p.publish(328.507, 0, 2)
    read()
    final = read()
    assert not final.library_pending and not final.playing
    assert (final.title, final.duration, final.track_number) == ("B", 328.507, 12)
    assert final.observation_id == b.observation_id


def test_timeline_first_keeps_old_title_pending_until_metadata_catches_up():
    p, _, read, a = capture()
    p.publish(328.507, 0, 2)
    mixed = read()
    assert mixed.title == "A" and mixed.library_pending
    assert mixed.observation_id != a.observation_id
    p.publish(328.507, 2, 4)
    assert read().library_pending and read().library_pending
    p.media.title = "B"
    b = read()
    assert b.library_pending and b.observation_id != mixed.observation_id
    final = read()
    assert not final.library_pending and final.observation_id == b.observation_id
    assert (final.title, final.duration) == ("B", 328.507)


def test_fast_b_c_b_skips_do_not_reuse_pending_occurrences_or_outgoing_timeline():
    p, _, read, a = capture()
    ids = {a.observation_id}
    for title in ("B", "C", "B"):
        p.media.title = title
        b = read()
        assert b.library_pending and b.observation_id not in ids
        ids.add(b.observation_id)
        assert read().library_pending
    p.publish(328.507, 0, 2)
    read()
    final = read()
    assert not final.library_pending and final.observation_id == b.observation_id


def test_new_title_cannot_claim_an_intermediate_timeline_delivered_on_the_same_read():
    p, _, read, _ = capture()
    p.media.title = "B"
    assert read().library_pending
    # B's timeline and C's title reach the broker before the next read.
    p.publish(328.507, 0, 2)
    p.media.title = "C"
    c = read()
    assert c.library_pending and read().library_pending
    p.publish(188, 0, 3)
    read()
    final = read()
    assert not final.library_pending and final.observation_id == c.observation_id
    assert final.duration == 188


def test_jitter_pause_resume_and_seek_keep_confirmed_observation_and_lookup_duration():
    p, _, read, a = capture()
    for status, duration, pos, at in [
            ("PAUSED", 298.054, 283, 1), ("PLAYING", 298.049, 283, 4),
            ("PLAYING", 298.057, 0, 5)]:
        p.status = status
        p.publish(duration, pos, at)
        s = read()
        assert not s.library_pending
        assert (s.playback_key(), s.duration) == (a.playback_key(), a.duration)
        assert s.position == pos


def test_track_number_alone_changes_the_observation_and_prevents_old_actions():
    p, reader, read, a = capture()
    p.media.track_number += 1
    b = read()
    assert b.library_pending and b.observation_id != a.observation_id
    assert not asyncio.run(reader._seek(1, a))
    p.publish(a.duration, 0, 5)
    read()
    assert not read().library_pending


def test_source_switch_ends_the_spotify_observation():
    p, reader, read, a = capture()
    reader._manager.sessions = [FakeWindowsSession("Video", app="Chrome")]
    assert not read().observation_id
    reader._manager.sessions = [p]
    returned = read()
    assert returned.library_pending and returned.observation_id != a.observation_id


def test_a_source_gap_and_replaced_projection_cannot_make_a_known_stale_timeline_fresh():
    p, reader, read, _ = capture()
    p.media.title = "B"
    b = read()
    assert b.library_pending
    reader._manager.sessions = [FakeWindowsSession("Video", app="Chrome")]
    read()
    replacement = Player()
    replacement.media.title = "B"
    reader._manager.sessions = [replacement]
    returned = read()
    assert returned.library_pending and returned.observation_id != b.observation_id
    assert read().library_pending
    replacement.publish(328.507, 0, 2)
    read()
    assert not read().library_pending


def test_earlier_occurrence_cannot_seek_when_exact_same_track_returns():
    p, reader, read, a = capture()
    assert asyncio.run(reader._seek(2, a))
    p.media.title = "B"
    p.publish(328.507, 0, 3)
    assert read().library_pending
    assert not read().library_pending
    p.media.title = "A"
    p.publish(a.duration, 0, 7)
    assert read().library_pending
    returned = read()
    assert not returned.library_pending and returned.observation_id != a.observation_id
    assert returned.session_id == a.session_id
    assert not asyncio.run(reader._seek(3, a))
    assert asyncio.run(reader._seek(3, returned))


class NotifyingPlayer(Player, EventSource):
    def __init__(self):
        Player.__init__(self)
        EventSource.__init__(self)


def test_media_change_during_native_getter_requires_another_read_before_binding():
    async def run():
        p = NotifyingPlayer()
        reader = WindowsSessionReader()
        reader._owner_loop = asyncio.get_running_loop()
        reader._manager = Manager(p)
        try:
            assert (await reader._read()).library_pending
            assert not (await reader._read()).library_pending
            p.media.title = "B"
            p.publish(328.507, 0, 3)
            p.emit("media_properties_changed")
            assert (await reader._read()).library_pending

            async def in_flight():
                old = p.media
                p.media = SimpleNamespace(**{**vars(old), "title": "C"})
                p.emit("media_properties_changed")
                return old

            p.try_get_media_properties_async = in_flight
            assert (await reader._read()).library_pending
            del p.try_get_media_properties_async
            c = await reader._read()
            assert c.title == "C" and c.library_pending
            assert (await reader._read()).library_pending
            p.publish(211, 0, 4)
            await reader._read()
            assert not (await reader._read()).library_pending
        finally:
            reader._release_manager()

    asyncio.run(run())


def test_timeline_only_cannot_bind_an_edition_but_a_media_publication_can():
    async def run():
        p = NotifyingPlayer()
        reader = WindowsSessionReader()
        reader._owner_loop = asyncio.get_running_loop()
        reader._manager = Manager(p)
        try:
            await reader._read()
            a = await reader._read()
            p.publish(312, 0, 8)
            p.emit("timeline_properties_changed")
            pending = await reader._read()
            assert pending.library_pending and pending.observation_id != a.observation_id
            p.emit("playback_info_changed")
            assert (await reader._read()).library_pending
            p.emit("media_properties_changed")
            final = await reader._read()
            assert not final.library_pending and final.observation_id == pending.observation_id
            assert final.duration == 312
        finally:
            reader._release_manager()

    asyncio.run(run())


def test_media_notice_with_outgoing_title_cannot_claim_the_incoming_clock():
    async def run():
        p = NotifyingPlayer()
        reader = WindowsSessionReader()
        reader._owner_loop = asyncio.get_running_loop()
        reader._manager = Manager(p)
        try:
            await reader._read()
            outgoing = await reader._read()
            p.publish(181.545, 0, 2)
            p.emit("timeline_properties_changed")
            p.emit("media_properties_changed")  # Getter still returns A.
            assert (await reader._read()).library_pending
            mixed = await reader._read()
            assert mixed.library_pending
            assert await reader._resolve_session(mixed) is None

            p.media.title = "B"
            p.emit("media_properties_changed")
            assert (await reader._read()).library_pending
            current = await reader._read()
            assert not current.library_pending and current.duration == 181.545
            assert await reader._resolve_session(current) is p
            assert await reader._resolve_session(outgoing) is None
        finally:
            reader._release_manager()

    asyncio.run(run())


def test_pending_title_can_read_its_own_picture_without_authorizing_a_seek(monkeypatch):
    p, reader, read, outgoing = capture()
    p.media.title = "Me Porto Bonito"
    pending = read()
    assert pending.library_pending

    async def picture(session, expected, check):
        assert session is p and expected.title == p.media.title
        return b"Un Verano Sin Ti"

    monkeypatch.setattr(reader, "_read_session_artwork", picture)
    assert asyncio.run(reader._artwork(pending)) == b"Un Verano Sin Ti"
    assert not asyncio.run(reader._seek(1, pending))
    assert asyncio.run(reader._artwork(outgoing)) is None
    p.media.title = "Next"
    read()
    assert asyncio.run(reader._artwork(pending)) is None
