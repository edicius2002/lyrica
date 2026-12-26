"""Windows session reader, backed by the global media transport controls.

Every player that responds to the media keys publishes here, so Spotify and
four browser sites cost one implementation rather than five.

`winsdk` is imported inside the reader rather than at module scope: importing it
on any other platform fails outright, and the package has to remain importable
everywhere for the platform selection to run at all.
"""
import asyncio
import hashlib
import logging
import math
import sys
import threading
import time
from collections import Counter
from concurrent.futures import CancelledError
from contextlib import suppress
from dataclasses import replace
from datetime import UTC

from lyrica.library.contract import is_spotify_app
from lyrica.sessions.audio import audible_processes, audio_identity
from lyrica.sessions.base import SessionReader, Snapshot
from lyrica.sessions.notifications import WindowsSessionNotifications
from lyrica.sessions.selection import SessionCandidate, StableSessionSelector
from lyrica.sessions.spotify import SpotifyObservation

logger = logging.getLogger(__name__)

# A missed display deadline clears stale lyrics. The broker still owns the
# pending operation until it delivers a terminal result.
READ_TIMEOUT_S = 5.0
MEDIA_WAIT_S = 0.1  # Shared budget for newly discovered metadata, across all players.
CURRENT_HINT_TIMEOUT_S = 0.25  # The playing records are already ready to display.
FALLBACK_POLL_S = 5.0
AUDIO_SAMPLE_S = 0.5
AUDIO_HOLD_S = 1.5  # A short break between notes should not hand the widget to another player.
RETRY_INITIAL_S = 1.0
RETRY_MAX_S = 30.0


async def _winrt_call(method, *args, check=None):
    """Keep the native operation alive until completion or reader shutdown."""
    if check is not None:
        check()
    operation = method(*args)
    if not hasattr(operation, "get_results"):
        return await operation

    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def completed(_sender, _status):
        # A completion after shutdown can race with the event loop closing.
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(done.set)

    operation.completed = completed
    try:
        await done.wait()
    except asyncio.CancelledError:
        with suppress(OSError, RuntimeError):
            operation.cancel()
        raise
    return operation.get_results()


def _session_manager_class():
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager,
    )
    return GlobalSystemMediaTransportControlsSessionManager


class WindowsSessionReader(SessionReader):
    """Owns the manager, subscriptions and native requests on one asyncio loop."""

    def __init__(self, interval: float = 0.5):
        super().__init__(interval)
        self._owner_loop = None
        self._main_task = None
        self._manager = None
        self._generation = 0
        self._notifications = None
        self._artwork_slot = threading.Lock()
        self._seek_slot = threading.Lock()
        self._selector = StableSessionSelector()
        self._competing_audio = False
        self._next_audio_sample = 0.0
        self._last_audible: dict[str, float] = {}
        self._previous_sessions: list[Snapshot] = []
        self._spotify: SpotifyObservation | None = None
        self._spotify_session = None
        self._metadata = {}
        self._obsolete = set()
        self._action_reads = set()

    @staticmethod
    def available() -> bool:
        if sys.platform != "win32":
            return False
        try:
            _session_manager_class()
        except ImportError:
            return False
        return True

    def seek(self, seconds: float, snapshot: Snapshot | None = None) -> bool:
        return bool(self._action(
            self._seek_slot, self._seek, max(0.0, seconds), snapshot or self.snapshot))

    async def _seek(self, seconds: float, snapshot: Snapshot | None = None,
                    check=None) -> bool:
        expected = snapshot or self.snapshot
        if expected.library_pending:
            return False
        session = await self._resolve_session(expected, check)
        if session is None:
            return False
        if await self._matching_media(session, expected, check) is None:
            return False
        controls = session.get_playback_info().controls
        if not getattr(controls, "is_playback_position_enabled", False):
            logger.info("this player does not accept position changes")
            return False
        # The API counts in 100-nanosecond ticks, not seconds.
        return bool(await _winrt_call(session.try_change_playback_position_async,
                                      int(seconds * 10_000_000), check=check))

    def read_artwork(self, snapshot: Snapshot | None = None) -> bytes | None:
        """The current track's artwork, if the player published any.

        Read on demand rather than with every poll: it is tens of kilobytes and
        changes once per track, where the position changes constantly.
        """
        expected = snapshot or self.snapshot
        if expected.library_pending and expected.observation_id:
            # Spotify can confirm the same occurrence while the catalogue or
            # the first thumbnail read is still pending.
            current = self.snapshot
            if current.playback_key() == expected.playback_key():
                expected = current
        return self._action(self._artwork_slot, self._artwork, expected)

    def _action(self, slot, method, *args):
        """Keep one slot until native completion, even if the caller has left."""
        loop = self._owner_loop
        if loop is None or self._stop.is_set() or not slot.acquire(blocking=False):
            return None
        deadline = time.monotonic() + READ_TIMEOUT_S
        generation = self._generation

        def check():
            if (time.monotonic() >= deadline or self._stop.is_set()
                    or self._generation != generation):
                raise TimeoutError

        coroutine = method(*args, check=check)
        try:
            result = asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError:
            coroutine.close()
            slot.release()
            return None
        result.add_done_callback(lambda _: slot.release())
        try:
            value = result.result(timeout=max(0.0, deadline - time.monotonic()))
            check()
            return value
        except (TimeoutError, CancelledError):
            return None
        except Exception:
            logger.debug("media session action failed", exc_info=True)
            return None

    async def _artwork(self, snapshot: Snapshot | None = None, check=None) -> bytes | None:
        expected = snapshot or self.snapshot
        session = await self._resolve_session(expected, check)
        if session is None:
            return None
        data = await self._read_session_artwork(session, expected, check)
        if data and await self._matching_media(session, expected, check) is not None:
            return data
        return None

    async def _read_session_artwork(
            self, session, expected: Snapshot, check=None) -> bytes | None:
        media = await self._matching_media(session, expected, check)
        if media is None:
            return None
        reference = media.thumbnail
        if reference is None:
            return None

        from winsdk.windows.storage.streams import (
            Buffer,
            DataReader,
            InputStreamOptions,
        )
        with await _winrt_call(reference.open_read_async, check=check) as stream:
            if check is not None:
                check()
            size = stream.size
            if not size:
                return None
            buffer = await _winrt_call(stream.read_async, Buffer(size), size,
                                       InputStreamOptions.READ_AHEAD, check=check)
            if check is not None:
                check()
            with DataReader.from_buffer(buffer) as reader:
                out = bytearray(buffer.length)
                reader.read_bytes(out)
                return bytes(out)

    def stop(self):
        super().stop()
        loop, task = self._owner_loop, self._main_task
        if loop is not None and task is not None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(task.cancel)

    def _run(self):
        try:
            asyncio.run(self._loop())
        except asyncio.CancelledError:
            pass

    def _release_manager(self):
        for key in list(self._metadata):
            self._discard_metadata(key)
        if self._notifications is not None:
            self._notifications.close()
        self._notifications = None
        self._manager = None
        self._spotify_session = None
        self._generation += 1

    async def _loop(self):
        self._main_task = asyncio.current_task()
        self._owner_loop = asyncio.get_running_loop()
        delay = RETRY_INITIAL_S
        try:
            while not self._stop.is_set():
                read = asyncio.create_task(self._read())
                try:
                    done, _ = await asyncio.wait({read}, timeout=READ_TIMEOUT_S)
                    if not done:
                        self.snapshot = Snapshot()
                        logger.warning("media session read pending after %.1fs", READ_TIMEOUT_S)
                    self.snapshot = await read
                except Exception:
                    self.snapshot = Snapshot()
                    self._release_manager()
                    logger.warning("media session read failed; retrying in %.1fs", delay,
                                   exc_info=True)
                    await asyncio.sleep(delay)
                    delay = min(RETRY_MAX_S, delay * 2)
                    continue
                finally:
                    if not read.done():
                        read.cancel()
                        with suppress(asyncio.CancelledError):
                            await read

                delay = RETRY_INITIAL_S
                reread = self.snapshot.library_pending or self._metadata or self._action_reads
                retry = self.interval if reread else None
                if self._competing_audio:
                    retry = min(retry or AUDIO_SAMPLE_S, AUDIO_SAMPLE_S)
                await self._notifications.wait(
                    max(FALLBACK_POLL_S, self.interval), retry_in=retry)
        finally:
            self._owner_loop = None
            self._main_task = None
            self._release_manager()

    async def _audible_candidates(self, records):
        playing = {audio_identity(s.app) for _, s, _ in records if s.playing}
        self._competing_audio = len(playing) > 1
        if not self._competing_audio:
            self._last_audible.clear()
            self._next_audio_sample = 0.0
            return records
        now = time.monotonic()
        if now >= self._next_audio_sample:
            heard = await asyncio.to_thread(audible_processes)
            self._next_audio_sample = now + AUDIO_SAMPLE_S
            recent = {app: stamp for app, stamp in self._last_audible.items()
                      if app in playing and now - stamp < AUDIO_HOLD_S}
            recent.update(dict.fromkeys(heard & playing, now))
            if len(recent) == 1 and recent.keys() != self._last_audible.keys():
                logger.info("Playback mixer identifies %s among competing players",
                            next(iter(recent)))
            self._last_audible = recent
        audible = [row for row in records
                   if row[1].playing and audio_identity(row[1].app) in self._last_audible]
        return audible or records

    async def _read(self) -> Snapshot:
        if self._manager is None:
            self._manager = await _winrt_call(_session_manager_class().request_async)
        if self._owner_loop is not None:
            if self._notifications is None:
                self._notifications = WindowsSessionNotifications(self._manager)
            sessions = self._notifications.sessions()
            cache = self._notifications.media_cache
        else:
            sessions = self._manager.get_sessions()
            cache = None
        records = await self._records(sessions, cache, display=True)
        self._retain_continuation([snapshot for _, snapshot, _ in records])
        records = await self._audible_candidates(records)
        if not records:
            self._selector.choose([])
            self._spotify_session = None
            return Snapshot()
        playing = {s.session_id for _, s, _ in records if s.playing}
        preferred = None
        if len(playing) > 1 and self._selector.selected not in playing:
            preferred = await self._current_playing_id(records)
        selected = self._selector.choose([
            SessionCandidate(snapshot.session_id, snapshot.playing, status == "PAUSED")
            for _session, snapshot, status in records
        ], preferred)
        # Duplicate metadata is not a physical session identity. For display,
        # prefer the playing reading; never let a paused duplicate mask it.
        session, sample, _ = max(
            (row for row in records if row[1].session_id == selected),
            key=lambda row: (row[1].playing, row[1].position))
        if not is_spotify_app(sample.app):
            self._spotify_session = None
            return sample
        watcher = self._notifications
        replaced = (self._spotify_session is not session
                    and (watcher is None or watcher.membership_event
                         or sum(row[1].app == sample.app for row in records) > 1))
        ambiguity_changed = (self._spotify is not None
                             and self._spotify.last.session_ambiguous != sample.session_ambiguous)
        restarted = self._spotify_session is None or replaced or ambiguity_changed
        self._spotify_session = session
        self._spotify = SpotifyObservation.observe(
            sample, self._spotify, bool(watcher and id(session) in watcher.changed_media),
            not (watcher and watcher.changed_during_read(session)), restarted=restarted)
        observed = self._spotify.snapshot()
        return replace(observed, library_pending=True) if sample.session_ambiguous else observed

    async def _current_playing_id(self, records) -> str | None:
        """Use the system's preference only if it identifies a unique playing record."""
        eligible = {s.session_id for _, s, _ in records if s.playing and not s.session_ambiguous}
        if not eligible:
            return None
        try:
            current = self._manager.get_current_session()
            if current is None:
                return None
            for session, snapshot, _ in records:
                if session is current:
                    return snapshot.session_id if snapshot.session_id in eligible else None
            # WinRT can give us a fresh projection of the current session.
            # An app id alone cannot distinguish two tabs in that browser.
            async with asyncio.timeout(CURRENT_HINT_TIMEOUT_S):
                readings = await self._records([current])
        except (OSError, RuntimeError):
            return None
        if readings and readings[0][1].playing:
            identity = readings[0][1].session_id
            return identity if identity in eligible else None
        return None

    def _retain_continuation(self, current: list[Snapshot]) -> None:
        """Follow one unambiguous metadata change without retaining COM objects.

        Match unchanged bindings first. Only one removed and one added record
        in the selected app can establish a continuation. Multiple simultaneous
        changes and duplicate metadata are not proof of tab identity.
        This affects display selection only; actions still require exact media.
        """
        previous, self._previous_sessions = self._previous_sessions, current
        selected = self._selector.selected
        old_ids = Counter(s.session_id for s in previous)
        new_ids = Counter(s.session_id for s in current)
        if not selected or new_ids[selected] or old_ids[selected] != 1:
            return
        old = next(s for s in previous if s.session_id == selected)
        removed = [s for s in previous if s.app == old.app and not new_ids[s.session_id]]
        added = [s for s in current if s.app == old.app and not old_ids[s.session_id]]
        if len(removed) == len(added) == 1 and not old.session_ambiguous:
            self._selector.selected = added[0].session_id

    @staticmethod
    def _session_id(app: str, artist: str, title: str,
                    album: str, duration: float, track_number: int = 0) -> str:
        evidence = "\x1f".join((app, artist, title, album, f"{duration:.3f}"))
        if track_number and is_spotify_app(app):
            evidence += f"\x1f{track_number}"
        return hashlib.sha1(
            evidence.encode("utf-8"), usedforsecurity=False).hexdigest()

    def _discard_metadata(self, key):
        _, task = self._metadata.pop(key)
        self._obsolete.discard(key)
        if task.done():
            if not task.cancelled():
                task.exception()  # Observe failures from a projection that disappeared.
        else:
            task.cancel()

    async def _start_metadata(self, sessions, cache):
        active = {id(session) for session in sessions}
        for key in self._metadata.keys() - active:
            self._discard_metadata(key)
        if self._notifications:
            self._obsolete.update(self._metadata.keys() & self._notifications.changed_media)
        fresh = []
        for session in sessions:
            key = id(session)
            if key in self._obsolete and self._metadata[key][1].done():
                self._discard_metadata(key)
            if key in self._metadata or key in self._action_reads:
                continue
            try:
                app = session.source_app_user_model_id or ""
            except (OSError, RuntimeError):
                continue
            if cache is not None and key in cache and not is_spotify_app(app):
                continue
            task = asyncio.create_task(_winrt_call(session.try_get_media_properties_async))
            self._metadata[key] = (app, task)
            fresh.append(task)
        if fresh:
            # Only new calls get a wait budget. Slow calls retain one slot until
            # completion, so timeline events for other players stay responsive.
            await asyncio.wait(fresh, timeout=min(MEDIA_WAIT_S, READ_TIMEOUT_S / 2))

    async def _fresh_media(self, session, check):
        key = id(session)
        app = session.source_app_user_model_id or ""
        if key in self._action_reads or any(a == app for a, _ in self._metadata.values()):
            return None
        self._action_reads.add(key)
        try:
            return await _winrt_call(session.try_get_media_properties_async, check=check)
        finally:
            self._action_reads.discard(key)

    async def _records(self, sessions, cache=None, check=None, *, display=False,
                       target_app=None) -> list[tuple[object, Snapshot, str]]:
        if display:
            sessions = list(sessions)
            await self._start_metadata(sessions, cache)
        unresolved = set()
        records = []
        for session in sessions:
            app = None
            try:
                if check is not None:
                    check()
                app = session.source_app_user_model_id or ""
                if target_app is not None and app != target_app:
                    continue
                playback = session.get_playback_info()
                rate = getattr(playback, "playback_rate", None)
                if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0:
                    rate = 1.0
                status = (playback.playback_status.name
                          if playback and playback.playback_status else "")
                # A timeline event can precede the next metadata event. Bypass
                # the local cache so every native Spotify pair comes from fresh
                # getters on this one projection, in either publication order.
                fields = (cache.get(id(session)) if cache is not None
                          and not is_spotify_app(app) else None)
                if fields is None:
                    if display:
                        key = id(session)
                        pending = self._metadata.get(key)
                        if not pending or not pending[1].done() or key in self._obsolete:
                            unresolved.add(app)
                            continue
                        _, task = self._metadata.pop(key)
                        if task.cancelled():
                            unresolved.add(app)
                            continue
                        media = task.result()
                    else:
                        media = await self._fresh_media(session, check)
                        if media is None:
                            unresolved.add(app)
                            continue
                    fields = ((media.artist or "").strip(), (media.title or "").strip(),
                              (media.album_title or "").strip(), getattr(media, "track_number", 0))
                    if cache is not None:
                        cache[id(session)] = fields
                timeline = session.get_timeline_properties()
            except (OSError, RuntimeError) as exc:
                if isinstance(exc, TimeoutError) and not display:
                    raise
                unresolved.add(app)
                logger.debug("media session disappeared while being read", exc_info=True)
                continue
            artist, title, album, track_number = fields
            duration = timeline.end_time.total_seconds()
            updated = timeline.last_updated_time
            if updated is not None and updated.tzinfo is None:
                updated = updated.replace(tzinfo=UTC)
            snapshot = Snapshot(
                app=app,
                artist=artist,
                title=title,
                album=album,
                track_number=track_number,
                duration=duration,
                position=timeline.position.total_seconds(),
                updated_at=updated,
                playing=(status == "PLAYING"),
                playback_rate=rate,
                ok=bool(title),
                session_id=self._session_id(app, artist, title, album, duration, track_number),
            )
            if snapshot.ok:
                records.append((session, snapshot, status))
            else:
                unresolved.add(app)
        counts = Counter(snapshot.session_id for _, snapshot, _ in records)
        return [(session, replace(snapshot, session_ambiguous=(
                    counts[snapshot.session_id] > 1 or snapshot.app in unresolved
                    or None in unresolved)),
                 status) for session, snapshot, status in records]

    async def _resolve_session(self, snapshot: Snapshot, check=None):
        if not snapshot.ok or not snapshot.session_id or snapshot.session_ambiguous:
            return None
        if not self._current_observation(snapshot):
            return None
        if self._manager is None:
            return None
        if check is not None:
            check()
        records = await self._records(self._manager.get_sessions(), check=check,
                                      target_app=snapshot.app)
        matches = [session for session, candidate, _ in records
                   if candidate.session_id == snapshot.session_id
                   and not candidate.session_ambiguous]
        return matches[0] if len(matches) == 1 else None

    def _current_observation(self, snapshot: Snapshot) -> bool:
        if not snapshot.observation_id:
            return True
        return (self._spotify_session is not None
                and self._spotify is not None
                and not self._spotify.awaiting_media
                and self._spotify.observation_id == snapshot.observation_id)

    async def _matching_media(self, session, snapshot: Snapshot, check=None):
        """Recheck track identity immediately before acting on a session."""
        try:
            media = await self._fresh_media(session, check)
            if media is None:
                return None
            timeline = session.get_timeline_properties()
        except TimeoutError:
            raise
        except (OSError, RuntimeError):
            return None
        identity = self._session_id(
            session.source_app_user_model_id or "",
            (media.artist or "").strip(),
            (media.title or "").strip(),
            (media.album_title or "").strip(),
            timeline.end_time.total_seconds(),
            getattr(media, "track_number", 0),
        )
        if identity == snapshot.session_id and self._current_observation(snapshot):
            return media
        return None
