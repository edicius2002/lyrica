"""Platform selection and the macOS payload mapping (offline, any platform).

These run on Windows, macOS and CI alike — nothing here touches a real media
session. The macOS mapping is covered against the documented output shape,
which is the only verification available without a Mac.
"""
import asyncio
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from lyrica import sessions
from lyrica.sessions import NullSessionReader, Snapshot, create_reader, windows
from lyrica.sessions.macos import parse_timestamp, snapshot_from_payload
from lyrica.sessions.windows import WindowsSessionReader

# Shape documented by `media-control get`. Only bundleIdentifier, playing and
# title are guaranteed; everything else is optional.
PAYLOAD = {
    "bundleIdentifier": "com.spotify.client",
    "playing": True,
    "title": "Some Song",
    "artist": "Some Artist",
    "album": "Some Album",
    "duration": 210.5,
    "elapsedTime": 42.25,
    "timestamp": "2026-08-06T21:00:00Z",
}


# --- selection --------------------------------------------------------------

def test_the_package_imports_on_every_platform():
    # The whole point of the split: importing lyrica must not require the
    # current platform's media libraries to exist.
    assert sessions.Snapshot is Snapshot


def test_a_reader_is_always_returned(monkeypatch):
    monkeypatch.setattr(sessions, "reader_classes", list)
    reader = create_reader()
    assert isinstance(reader, NullSessionReader)
    assert reader.reason


def test_an_available_reader_is_chosen(monkeypatch):
    class Available(sessions.SessionReader):
        @staticmethod
        def available():
            return True

        def _run(self):
            pass

    monkeypatch.setattr(sessions, "reader_classes", lambda: [Available])
    assert isinstance(create_reader(), Available)


def test_an_unavailable_reader_is_skipped(monkeypatch):
    class Unavailable(sessions.SessionReader):
        @staticmethod
        def available():
            return False

        def _run(self):
            pass

    monkeypatch.setattr(sessions, "reader_classes", lambda: [Unavailable])
    assert isinstance(create_reader(), NullSessionReader)


def test_a_reader_that_raises_while_checking_does_not_stop_startup(monkeypatch):
    class Exploding(sessions.SessionReader):
        @staticmethod
        def available():
            raise RuntimeError("broken")

        def _run(self):
            pass

    monkeypatch.setattr(sessions, "reader_classes", lambda: [Exploding])
    assert isinstance(create_reader(), NullSessionReader)


def eventually(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition did not become true"
        time.sleep(0.005)


class BrokerOperation:
    """A native operation can complete long after its caller's deadline."""

    def __init__(self, result):
        self.result = result
        self.completed = None
        self.cancelled = False

    def get_results(self):
        return self.result

    def cancel(self):
        self.cancelled = True

    def __await__(self):
        async def wait():
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            self.completed = lambda *_: loop.call_soon_threadsafe(future.set_result, self.result)
            return await future
        return wait().__await__()


def test_one_late_manager_request_recovers_after_the_display_deadline(monkeypatch):
    manager = FakeWindowsManager([FakeWindowsSession("Recovered")])
    pending = BrokerOperation(manager)
    calls = []

    def request():
        calls.append(None)
        return pending

    monkeypatch.setattr(windows, "_session_manager_class",
                        lambda: SimpleNamespace(request_async=request))
    monkeypatch.setattr(windows, "READ_TIMEOUT_S", 0.025)
    monkeypatch.setattr(windows, "RETRY_INITIAL_S", 0.01)
    reader = WindowsSessionReader(interval=0.01)
    reader.snapshot = Snapshot(title="Old", ok=True)
    reader.start()
    try:
        eventually(lambda: pending.completed is not None and not reader.snapshot.ok)
        time.sleep(0.1)
        assert len(calls) == 1
        pending.completed(pending, 1)
        eventually(lambda: reader.snapshot.title == "Recovered")
        assert reader.seek(1, reader.snapshot)
        assert len(calls) == 1
    finally:
        reader.stop()
        reader._thread.join(1)
    assert not reader._thread.is_alive()


def test_a_terminal_broker_failure_retries_with_backoff(monkeypatch):
    manager = FakeWindowsManager([FakeWindowsSession("Recovered")])
    times = []

    async def request():
        times.append(time.monotonic())
        if len(times) <= 2:
            raise OSError("RPC_E_CALL_CANCELED")
        return manager

    monkeypatch.setattr(windows, "_session_manager_class",
                        lambda: SimpleNamespace(request_async=request))
    monkeypatch.setattr(windows, "RETRY_INITIAL_S", 0.03)
    reader = WindowsSessionReader(interval=0.01)
    reader.start()
    try:
        eventually(lambda: reader.snapshot.ok)
        assert times[1] - times[0] >= 0.025
        assert times[2] - times[1] >= 0.055
    finally:
        reader.stop()
        reader._thread.join(1)


def test_stop_releases_a_pending_read_and_ignores_its_late_callback(monkeypatch):
    pending = BrokerOperation(FakeWindowsManager([]))
    monkeypatch.setattr(windows, "_session_manager_class",
                        lambda: SimpleNamespace(request_async=lambda: pending))
    reader = WindowsSessionReader()
    reader.start()
    try:
        eventually(lambda: pending.completed is not None)
    finally:
        reader.stop()
        reader._thread.join(1)
    assert not reader._thread.is_alive()
    assert pending.cancelled
    pending.completed(pending, 1)


def test_the_null_reader_reports_nothing_playing():
    assert NullSessionReader("because").snapshot.ok is False


def test_the_reason_names_the_fix_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "media-control" in sessions.unavailable_reason()


def test_an_unsupported_platform_says_so(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert sessions.reader_classes() == []
    assert "linux" in sessions.unavailable_reason()


# --- macOS payload mapping --------------------------------------------------

def test_a_full_payload_maps_across():
    snap = snapshot_from_payload(PAYLOAD)
    assert snap.ok
    assert (snap.artist, snap.title, snap.album) == ("Some Artist", "Some Song", "Some Album")
    assert snap.duration == 210.5
    assert snap.position == 42.25
    assert snap.playing


def test_only_the_guaranteed_fields_are_required():
    # duration, artist, album and timestamp are all documented as optional.
    snap = snapshot_from_payload({"bundleIdentifier": "x", "playing": False,
                                  "title": "Just A Title"})
    assert snap.ok
    assert snap.title == "Just A Title"
    assert snap.duration == 0.0


def test_nothing_playing_maps_to_an_empty_snapshot():
    assert snapshot_from_payload(None).ok is False
    assert snapshot_from_payload({}).ok is False
    assert snapshot_from_payload({"bundleIdentifier": "x", "playing": True}).ok is False


def test_a_browser_bundle_id_is_recognised_as_a_browser():
    # The candidate ranking depends on this, and macOS reports reverse-DNS ids.
    snap = snapshot_from_payload({**PAYLOAD, "bundleIdentifier": "com.google.Chrome"})
    assert snap.is_browser
    assert not snapshot_from_payload(PAYLOAD).is_browser


def test_safari_counts_as_a_browser():
    snap = snapshot_from_payload({**PAYLOAD, "bundleIdentifier": "com.apple.Safari"})
    assert snap.is_browser


# --- timestamps -------------------------------------------------------------

def test_an_iso_timestamp_is_read_as_stated():
    assert parse_timestamp("2026-08-06T21:00:00Z") == datetime(2026, 8, 6, 21, tzinfo=UTC)


def test_a_zoneless_timestamp_is_read_as_utc():
    # Reading it as local time would silently shift the position by hours.
    assert parse_timestamp("2026-08-06T21:00:00").tzinfo is UTC


def test_epoch_seconds_and_milliseconds_are_both_understood():
    seconds = parse_timestamp(1786065752)
    millis = parse_timestamp(1786065752000)
    assert abs((seconds - millis).total_seconds()) < 1


def test_a_missing_or_unusable_timestamp_falls_back_to_now():
    # Very nearly true: the value was read by a call that just returned.
    for value in (None, "not a date", object()):
        drift = (datetime.now(UTC) - parse_timestamp(value)).total_seconds()
        assert drift == pytest.approx(0, abs=5)


# --- the mapping feeds the rest of the app ----------------------------------

def test_macos_seek_checks_the_selected_song_before_sending(monkeypatch):
    from lyrica.sessions import macos

    reader = macos.MacSessionReader()
    song = snapshot_from_payload(PAYLOAD)
    commands = []
    monkeypatch.setattr(reader, "_read", lambda: song)
    monkeypatch.setattr(macos.subprocess, "run", lambda args, **kw:
                        commands.append(args) or SimpleNamespace(returncode=0))
    assert not reader.seek(12, replace(song, title="Other"))
    assert reader.seek(12, song)
    assert commands == [[macos.CLI, "seek", "12.000"]]


def test_a_macos_snapshot_still_produces_lookup_candidates():
    snap = snapshot_from_payload({
        "bundleIdentifier": "com.google.Chrome", "playing": True,
        "title": "Dua Lipa - Levitating (Official Music Video)", "artist": "Dua Lipa",
    })
    assert snap.lookup_candidates()[0] == ("Dua Lipa", "Levitating")


# --- Windows multi-session integration -------------------------------------

class FakeWindowsSession:
    def __init__(self, title, *, app="browser", artist="Artist", status="PLAYING"):
        self.source_app_user_model_id = app
        self.media = SimpleNamespace(
            artist=artist, title=title, album_title="Album", thumbnail=None)
        self.status = status
        self.seeks = []

    def get_playback_info(self):
        return SimpleNamespace(
            playback_status=SimpleNamespace(name=self.status),
            controls=SimpleNamespace(is_playback_position_enabled=True),
        )

    async def try_get_media_properties_async(self):
        return self.media

    def get_timeline_properties(self):
        return SimpleNamespace(
            end_time=timedelta(seconds=200),
            position=timedelta(seconds=20),
            last_updated_time=datetime(2026, 9, 7, tzinfo=UTC),
        )

    async def try_change_playback_position_async(self, ticks):
        self.seeks.append(ticks)
        return True


class FakeWindowsManager:
    def __init__(self, sessions):
        self.sessions = sessions

    def get_sessions(self):
        return list(self.sessions)

    def get_current_session(self):
        return self.sessions[-1] if self.sessions else None


def wire_windows_manager(monkeypatch, manager):
    class ManagerClass:
        @staticmethod
        async def request_async():
            return manager

    monkeypatch.setattr(windows, "_session_manager_class", lambda: ManagerClass)
    monkeypatch.setattr(windows, "audible_processes", set, raising=False)


@pytest.mark.parametrize("same_player", [False, True])
def test_stalled_metadata_leaves_other_players_available_without_duplicating_reads(
        monkeypatch, same_player):
    good = FakeWindowsSession("Healthy", app="browser")
    stalled = FakeWindowsSession("Delayed", app="browser" if same_player else "other")
    pending = BrokerOperation(stalled.media)
    calls = []
    stalled.try_get_media_properties_async = lambda: calls.append(1) or pending
    manager = FakeWindowsManager([good])
    wire_windows_manager(monkeypatch, manager)
    monkeypatch.setattr(windows, "FALLBACK_POLL_S", 0.04)
    monkeypatch.setattr(windows, "READ_TIMEOUT_S", 0.05)
    reader = WindowsSessionReader(interval=0.01)
    reader.start()
    try:
        eventually(lambda: reader.snapshot.ok)
        unique = reader.snapshot
        manager.sessions.insert(0, stalled)
        # An earlier poll can publish another healthy snapshot before the
        # stalled call starts. Wait for a publication after its callback is wired.
        eventually(lambda: pending.completed is not None)
        before = reader.snapshot
        eventually(lambda: reader.snapshot is not before)
        current = reader.snapshot
        assert current.title == "Healthy"
        assert current.session_ambiguous is same_player
        if same_player:
            assert not reader.seek(1, unique)
            assert not reader.seek(1, current)
            assert not good.seeks
        else:
            # A seek can be rejected while the healthy player itself is being
            # polled. It must succeed while the unrelated read is still pending.
            eventually(lambda: reader.seek(1, unique))
            assert good.seeks == [10_000_000]
        good.media.title = "New title"
        eventually(lambda: reader.snapshot.title == "New title")
        assert calls == [1] and not pending.cancelled
    finally:
        reader.stop()
        reader._thread.join(1)
    assert not reader._thread.is_alive() and not reader._metadata
    assert pending.cancelled
    pending.completed(pending, 1)


def test_delayed_metadata_can_recover_or_be_retired_with_its_projection(monkeypatch):
    player = FakeWindowsSession("Recovered")
    pending = BrokerOperation(player.media)
    player.try_get_media_properties_async = lambda: pending
    manager = FakeWindowsManager([player])
    wire_windows_manager(monkeypatch, manager)
    monkeypatch.setattr(windows, "MEDIA_WAIT_S", 0.01)

    async def run():
        reader = WindowsSessionReader()
        assert not (await reader._read()).ok
        pending.completed(pending, 1)
        await asyncio.sleep(0.01)
        assert (await reader._read()).title == "Recovered"
        stale = BrokerOperation(player.media)
        player.try_get_media_properties_async = lambda: stale
        assert not (await reader._read()).ok
        manager.sessions.clear()
        assert not (await reader._read()).ok
        await asyncio.sleep(0)
        assert stale.cancelled and not reader._metadata

    asyncio.run(run())


def test_broker_timeout_only_invalidates_the_affected_player(monkeypatch):
    good = FakeWindowsSession("Healthy")
    unavailable = FakeWindowsSession("Unreachable", app="other")

    async def timed_out():
        raise TimeoutError

    unavailable.try_get_media_properties_async = timed_out
    wire_windows_manager(monkeypatch, FakeWindowsManager([unavailable, good]))
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())
    assert snapshot.title == "Healthy" and not snapshot.session_ambiguous
    assert not reader._metadata


@pytest.mark.parametrize(("rate", "seconds"), [
    (0.75, 23), (1, 24), (1.5, 26), (None, 24), (float("nan"), 24), (0, 24),
])
def test_windows_clock_uses_playback_rate(monkeypatch, rate, seconds):
    session = FakeWindowsSession("Song")
    info = session.get_playback_info()
    info.playback_rate = rate
    monkeypatch.setattr(session, "get_playback_info", lambda: info)
    wire_windows_manager(monkeypatch, FakeWindowsManager([session]))
    sample = asyncio.run(WindowsSessionReader()._read())
    now = sample.updated_at + timedelta(seconds=4)
    monkeypatch.setattr("lyrica.sessions.base.datetime", SimpleNamespace(now=lambda _tz: now))
    assert sample.live_position() == seconds
    assert replace(sample, playing=False).live_position() == 20
    assert replace(sample, duration=22).live_position() == 22


def test_two_playing_windows_sessions_do_not_flip_when_enumeration_reorders(monkeypatch):
    a = FakeWindowsSession("A", app="shared-browser")
    b = FakeWindowsSession("B", app="shared-browser")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    manager.sessions.reverse()
    second = asyncio.run(reader._read())

    assert first.title == second.title
    assert first.session_id == second.session_id


def test_actual_audio_changes_source_while_both_players_still_report_playing(monkeypatch):
    chrome = FakeWindowsSession("Blessings", app="Chrome.UserData.Profile3")
    spotify = FakeWindowsSession("Me Voy Enamorando", app="Spotify.exe")
    manager = FakeWindowsManager([chrome, spotify])
    wire_windows_manager(monkeypatch, manager)
    sounding = {"spotify.exe"}
    monkeypatch.setattr(windows, "audible_processes", sounding.copy, raising=False)
    reader = WindowsSessionReader()
    assert asyncio.run(reader._read()).title == spotify.media.title
    sounding.clear()
    sounding.add("chrome.exe")
    # Give Spotify's meter time to distinguish a brief gap from stopped audio.
    now = time.monotonic()
    monkeypatch.setattr(windows, "time", SimpleNamespace(monotonic=lambda: now))
    now += 0.6
    assert asyncio.run(reader._read()).title == spotify.media.title
    now += 3
    assert asyncio.run(reader._read()).title == chrome.media.title
    sounding.add("spotify.exe")
    now += 3
    assert asyncio.run(reader._read()).title == chrome.media.title
    sounding.clear()
    now += 3
    assert asyncio.run(reader._read()).title == chrome.media.title
    sounding.add("spotify.exe")
    now += 3
    assert asyncio.run(reader._read()).title == spotify.media.title


@pytest.mark.skipif(sys.platform != "win32", reason="Windows mixer interfaces")
@pytest.mark.parametrize(("endpoint_muted", "volume", "muted", "peak", "heard"), [
    (False, 1.0, False, 0.2, True),
    (False, 1.0, False, 0.0, False),
    (False, 1.0, True, 0.2, False),
    (False, 0.0, False, 0.2, False),
    (True, 1.0, False, 0.2, False),
])
def test_mixer_checks_mute_volume_and_peak(endpoint_muted, volume, muted, peak, heard, monkeypatch):
    import os

    from pycaw.api.audiopolicy import (
        IAudioSessionControl2,
        IAudioSessionManager2,
        ISimpleAudioVolume,
    )
    from pycaw.api.endpointvolume import IAudioEndpointVolume, IAudioMeterInformation

    from lyrica.sessions import audio

    interfaces = {
        IAudioSessionControl2: SimpleNamespace(GetProcessId=os.getpid),
        ISimpleAudioVolume: SimpleNamespace(GetMute=lambda: muted, GetMasterVolume=lambda: volume),
        IAudioMeterInformation: SimpleNamespace(GetPeakValue=lambda: peak),
        IAudioEndpointVolume: SimpleNamespace(GetMute=lambda: endpoint_muted,
                                              GetMasterVolumeLevelScalar=lambda: 1.0),
    }
    session = SimpleNamespace(GetState=lambda: 1, QueryInterface=interfaces.__getitem__)
    sessions = SimpleNamespace(GetCount=lambda: 1, GetSession=lambda _: session)
    interfaces[IAudioSessionManager2] = SimpleNamespace(GetSessionEnumerator=lambda: sessions)
    device = SimpleNamespace(Activate=lambda *_: session)
    monkeypatch.setattr(audio, "_packaged_id", lambda _: "music!app")
    assert ("music!app" in audio._endpoint_sources(device)) == heard


@pytest.mark.parametrize("current_title", ["A", "B"])
def test_windows_current_breaks_playing_tie_then_selection_sticks(monkeypatch, current_title):
    manager = FakeWindowsManager([FakeWindowsSession("A"), FakeWindowsSession("B")])
    # The manager can return a different projection of the same browser session.
    current = FakeWindowsSession(current_title)
    monkeypatch.setattr(manager, "get_current_session", lambda: current)
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    assert asyncio.run(reader._read()).title == current_title
    current.media.title = "B" if current_title == "A" else "A"
    assert asyncio.run(reader._read()).title == current_title


def test_unusable_current_session_keeps_a_deterministic_playing_choice(monkeypatch):
    a, b = FakeWindowsSession("A"), FakeWindowsSession("B")
    paused = FakeWindowsSession("Paused", status="PAUSED")
    manager = FakeWindowsManager([a, b, paused])
    wire_windows_manager(monkeypatch, manager)
    monkeypatch.setattr(manager, "get_current_session", lambda: None)
    expected = asyncio.run(WindowsSessionReader()._read()).title
    assert expected in ("A", "B")
    manager.sessions.reverse()
    for current in (paused, FakeWindowsSession("Gone")):
        monkeypatch.setattr(manager, "get_current_session", lambda current=current: current)
        assert asyncio.run(WindowsSessionReader()._read()).title == expected

    def vanished():
        raise OSError("session disappeared")

    monkeypatch.setattr(manager, "get_current_session", vanished)
    assert asyncio.run(WindowsSessionReader()._read()).title == expected


def test_slow_current_hint_does_not_hold_up_two_ready_players(monkeypatch):
    manager = FakeWindowsManager([FakeWindowsSession("A"), FakeWindowsSession("B")])
    current = FakeWindowsSession("A")

    async def stalled_media():
        await asyncio.Event().wait()

    monkeypatch.setattr(current, "try_get_media_properties_async", stalled_media)
    monkeypatch.setattr(manager, "get_current_session", lambda: current)
    wire_windows_manager(monkeypatch, manager)

    async def read():
        return await asyncio.wait_for(WindowsSessionReader()._read(), timeout=1)

    assert asyncio.run(read()).playing


def test_duplicate_current_binding_cannot_override_the_fallback(monkeypatch):
    a, b = FakeWindowsSession("A"), FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    monkeypatch.setattr(manager, "get_current_session", lambda: None)
    fallback = asyncio.run(WindowsSessionReader()._read()).title
    other = a if fallback == "B" else b
    manager.sessions.append(FakeWindowsSession(other.media.title))
    monkeypatch.setattr(manager, "get_current_session", lambda: other)
    assert asyncio.run(WindowsSessionReader()._read()).title == fallback


def test_a_paused_selection_switches_to_another_playing_session(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    selected = a if first.title == "A" else b
    other = b if selected is a else a
    selected.status = "PAUSED"
    other.status = "PLAYING"

    second = asyncio.run(reader._read())

    assert second.title == other.media.title


def test_a_paused_selection_is_retained_when_nothing_else_plays(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    a.status = b.status = "PAUSED"
    manager.sessions.reverse()
    second = asyncio.run(reader._read())

    assert second.title == first.title
    assert second.session_id == first.session_id


def test_a_disappeared_selection_moves_to_the_remaining_session(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    manager.sessions = [b] if first.title == "A" else [a]
    second = asyncio.run(reader._read())

    assert second.title != first.title


def test_sessions_sharing_an_app_id_have_distinct_bindings(monkeypatch):
    manager = FakeWindowsManager([
        FakeWindowsSession("A", app="same-browser"),
        FakeWindowsSession("B", app="same-browser"),
    ])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    manager.sessions = [s for s in manager.sessions if s.media.title != first.title]
    second = asyncio.run(reader._read())

    assert first.app == second.app
    assert first.session_id != second.session_id


def test_a_restarted_projection_of_the_same_session_keeps_its_binding(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()

    first = asyncio.run(reader._read())
    replacement = FakeWindowsSession(first.title)
    other = b if first.title == "A" else a
    manager.sessions = [other, replacement]
    second = asyncio.run(reader._read())

    assert second.title == first.title
    assert second.session_id == first.session_id


def test_artwork_resolves_the_session_named_by_the_snapshot(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())

    async def artwork_for(session, expected, deadline):
        assert expected is snapshot
        return session.media.title.encode()

    monkeypatch.setattr(reader, "_read_session_artwork", artwork_for, raising=False)

    assert asyncio.run(reader._artwork(snapshot)) == snapshot.title.encode()


def test_stale_artwork_binding_does_not_fall_through_to_current(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())
    selected = a if snapshot.title == "A" else b
    selected.media.title = "Changed"
    called = []

    async def artwork_for(session, expected, deadline):
        called.append(session)
        return b"wrong"

    monkeypatch.setattr(reader, "_read_session_artwork", artwork_for, raising=False)

    assert asyncio.run(reader._artwork(snapshot)) is None
    assert called == []


def test_seek_controls_the_session_named_by_the_snapshot(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())

    assert asyncio.run(reader._seek(12.5, snapshot))
    selected = a if snapshot.title == "A" else b
    other = b if selected is a else a
    assert selected.seeks == [125_000_000]
    assert other.seeks == []


def test_stale_seek_binding_never_controls_a_new_track(monkeypatch):
    a = FakeWindowsSession("A")
    b = FakeWindowsSession("B")
    manager = FakeWindowsManager([a, b])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())
    selected = a if snapshot.title == "A" else b
    selected.media.title = "Changed"

    assert not asyncio.run(reader._seek(12.5, snapshot))
    assert a.seeks == [] and b.seeks == []


def test_seek_rechecks_identity_after_resolving_an_in_flight_session(monkeypatch):
    session = FakeWindowsSession("A")
    manager = FakeWindowsManager([session])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())
    old = session.media
    changed = SimpleNamespace(
        artist=old.artist, title="Changed", album_title=old.album_title,
        thumbnail=None)
    answers = iter((old, changed))

    async def changing_media():
        return next(answers)

    session.try_get_media_properties_async = changing_media

    assert not asyncio.run(reader._seek(12.5, snapshot))
    assert session.seeks == []


def test_artwork_rechecks_identity_after_resolving_an_in_flight_session(monkeypatch):
    session = FakeWindowsSession("A")
    manager = FakeWindowsManager([session])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    snapshot = asyncio.run(reader._read())
    old = session.media
    changed = SimpleNamespace(
        artist=old.artist, title="Changed", album_title=old.album_title,
        thumbnail=object())
    answers = iter((old, changed))

    async def changing_media():
        return next(answers)

    session.try_get_media_properties_async = changing_media

    assert asyncio.run(reader._artwork(snapshot)) is None


@pytest.mark.parametrize("switch_during_read", [False, True])
def test_artwork_uses_the_returned_buffer_only_while_its_owner_matches(
        monkeypatch, switch_during_read):
    streams = pytest.importorskip("winsdk.windows.storage.streams")
    payload = b"published thumbnail"

    class Stream:
        size = len(payload)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        async def read_async(self, _provided, _size, _options):
            if switch_during_read:
                session.media.title = "New song"
            with streams.DataWriter() as writer:
                writer.write_bytes(payload)
                return writer.detach_buffer()

    async def open_stream():
        return Stream()

    session = FakeWindowsSession("Song")
    session.media.thumbnail = SimpleNamespace(open_read_async=open_stream)
    wire_windows_manager(monkeypatch, FakeWindowsManager([session]))
    reader = WindowsSessionReader()
    snap = asyncio.run(reader._read())
    assert asyncio.run(reader._artwork(snap)) == (None if switch_during_read else payload)


def test_pending_artwork_read_follows_only_its_own_spotify_confirmation(monkeypatch):
    reader = WindowsSessionReader()
    pending = Snapshot(title="Song", observation_id="first", library_pending=True)
    confirmed = replace(pending, library_pending=False, session_id="confirmed")
    monkeypatch.setattr(reader, "_action", lambda _slot, _method, snap: snap)
    reader.snapshot = confirmed
    assert reader.read_artwork(pending) is confirmed
    reader.snapshot = replace(confirmed, observation_id="another")
    assert reader.read_artwork(pending) is pending


def test_slow_player_artwork_cannot_start_overlapping_requests(monkeypatch):
    session = FakeWindowsSession("Song")
    manager = FakeWindowsManager([session])
    wire_windows_manager(monkeypatch, manager)
    reader = WindowsSessionReader()
    monkeypatch.setattr(windows, "READ_TIMEOUT_S", 0.04)
    reads = []

    async def slow_artwork(session, expected, deadline):
        reads.append(expected)
        await asyncio.sleep(0.15)
        return b"late cover"

    monkeypatch.setattr(reader, "_read_session_artwork", slow_artwork)
    reader.start()
    try:
        eventually(lambda: reader.snapshot.ok)
        for _ in range(4):
            assert reader.read_artwork(reader.snapshot) is None
        assert reads == [reader.snapshot]
    finally:
        reader.stop()
        reader._thread.join(1)


def test_expired_seek_cannot_move_the_player_after_metadata_recovers(monkeypatch):
    session = FakeWindowsSession("Song")
    wire_windows_manager(monkeypatch, FakeWindowsManager([session]))
    reader = WindowsSessionReader()
    monkeypatch.setattr(windows, "READ_TIMEOUT_S", 0.04)
    finished = threading.Event()
    reader.start()
    try:
        eventually(lambda: reader.snapshot.ok)
        calls = []

        async def blocked_media():
            calls.append(None)
            await asyncio.sleep(0.15)
            finished.set()
            return session.media

        session.try_get_media_properties_async = blocked_media
        for _ in range(4):
            assert not reader.seek(1, reader.snapshot)
        assert len(calls) == 1
        assert finished.wait(1)
        time.sleep(0.02)
        assert not session.seeks
        assert len(calls) == 1
    finally:
        reader.stop()
        reader._thread.join(1)


def test_late_artwork_stream_is_closed_after_the_caller_times_out(monkeypatch):
    session = FakeWindowsSession("Song")
    closed = threading.Event()

    class EmptyStream:
        size = 0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            closed.set()

    async def slow_open():
        await asyncio.sleep(0.15)
        return EmptyStream()

    session.media.thumbnail = SimpleNamespace(open_read_async=slow_open)
    monkeypatch.setitem(sys.modules, "winsdk.windows.storage.streams",
                        SimpleNamespace(Buffer=None, DataReader=None, InputStreamOptions=None))
    wire_windows_manager(monkeypatch, FakeWindowsManager([session]))
    monkeypatch.setattr(windows, "READ_TIMEOUT_S", 0.04)
    reader = WindowsSessionReader()
    reader.start()
    try:
        eventually(lambda: reader.snapshot.ok)
        assert reader.read_artwork(reader.snapshot) is None
        assert closed.wait(1)
    finally:
        reader.stop()
        reader._thread.join(1)


def test_invalidated_manager_cannot_finish_an_old_seek(monkeypatch):
    old = FakeWindowsSession("Old")
    manager = FakeWindowsManager([old])
    replacement = FakeWindowsManager([FakeWindowsSession("New")])
    managers = iter([manager, replacement])

    async def request():
        return next(managers)

    monkeypatch.setattr(windows, "_session_manager_class",
                        lambda: SimpleNamespace(request_async=request))
    monkeypatch.setattr(windows, "FALLBACK_POLL_S", 0.03)
    monkeypatch.setattr(windows, "RETRY_INITIAL_S", 0.01)
    reader = WindowsSessionReader(interval=0.01)
    pending = BrokerOperation(old.media)
    reader.start()
    try:
        eventually(lambda: reader.snapshot.title == "Old")

        def broken_sessions():
            raise OSError("broker disconnected")

        async def resolving_media():
            manager.get_sessions = broken_sessions
            old.try_get_media_properties_async = lambda: pending
            return old.media

        old.try_get_media_properties_async = resolving_media
        result = []
        thread = threading.Thread(target=lambda: result.append(reader.seek(1, reader.snapshot)))
        thread.start()
        eventually(lambda: pending.completed is not None and reader.snapshot.title == "New")
        pending.completed(pending, 1)
        thread.join(1)
        assert result == [False]
        assert not old.seeks
    finally:
        reader.stop()
        reader._thread.join(1)
