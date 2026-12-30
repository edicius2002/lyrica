"""SQLite ownership of recordings, source-specific edits, and the provider cache."""

import base64
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path

from lyrica.artwork import COVER_MATCH_VERSION
from lyrica.library.contract import (
    match_spotify_observation,
    recording_key,
    source_track_key,
    spotify_metadata_key,
)
from lyrica.providers.cache import CacheEntry, _entry_payload, entry_from_payload

LEASE_SECONDS = 45
MAX_LOOKUPS = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_identity(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_cache(
    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS legacy_offsets(
    track_key TEXT PRIMARY KEY, source TEXT NOT NULL, offset_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS legacy_offset_bindings(
    track_key TEXT PRIMARY KEY, track_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS covers(hash TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS recordings(
    id TEXT PRIMARY KEY, observation TEXT NOT NULL, result TEXT,
    cover_hash TEXT REFERENCES covers(hash), retry_at REAL NOT NULL DEFAULT 0,
    owner TEXT, lease_until REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_tracks(
    id TEXT PRIMARY KEY, source TEXT NOT NULL, external_id TEXT NOT NULL,
    recording TEXT NOT NULL REFERENCES recordings(id), observation TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0, offset_ms INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS source_external ON source_tracks(source, external_id)
    WHERE external_id != '';
CREATE TABLE IF NOT EXISTS tickets(
    id TEXT PRIMARY KEY, recording TEXT NOT NULL REFERENCES recordings(id),
    track_id TEXT REFERENCES source_tracks(id)
);
CREATE TABLE IF NOT EXISTS player_covers(
    ticket TEXT PRIMARY KEY REFERENCES tickets(id), cover_hash TEXT NOT NULL REFERENCES covers(hash)
);
CREATE TABLE IF NOT EXISTS offset_operations(
    id TEXT PRIMARY KEY, track_id TEXT NOT NULL REFERENCES source_tracks(id),
    expected_revision INTEGER NOT NULL, offset_ms INTEGER NOT NULL, revision INTEGER NOT NULL
);
"""


class BusyError(Exception):
    """The database or lookup pool is busy. The caller may retry."""


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 2:
                raise ValueError("unsupported library schema")
            db.execute("INSERT OR IGNORE INTO library_identity VALUES(1,?)", (uuid.uuid4().hex,))
            self.library_id = db.execute("SELECT id FROM library_identity").fetchone()[0]
            if version < 2:
                db.execute("ALTER TABLE source_tracks ADD COLUMN spotify_key TEXT")
                rows = db.execute("""SELECT id, observation FROM source_tracks
                                     WHERE source='spotify' AND external_id=''""")
                db.executemany("UPDATE source_tracks SET spotify_key=? WHERE id=?", (
                    (spotify_metadata_key(json.loads(observed)), track) for track, observed in rows
                ))
                db.execute("""CREATE INDEX spotify_editions ON source_tracks(spotify_key)
                              WHERE spotify_key IS NOT NULL""")
                db.execute("PRAGMA user_version=2")

    @contextmanager
    def transaction(self, *, write=True):
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_BUSY,
                                                              sqlite3.SQLITE_LOCKED):
                raise BusyError from exc
            raise

    @staticmethod
    def _track_and_recording(db, request, group):
        track = source_track_key(request)
        recording = recording_key(request)
        observed = json.dumps(request, ensure_ascii=False)
        if not group or not track:
            return track, recording, observed

        rows = db.execute("""SELECT id, recording, observation FROM source_tracks
                             WHERE spotify_key=?""", (group,))
        candidates = {row["id"]: row for row in rows}
        if "track_number" in request:
            match, ambiguous = match_spotify_observation(request, (
                (key, json.loads(row["observation"])) for key, row in candidates.items()
            ))
            if ambiguous:
                return None
        else:
            # Older desktop clients validate the exact provisional ID locally.
            match = track if track in candidates else None
        if match:
            row = candidates[match]
            observed = row["observation"]
            prior = json.loads(observed)
            if request.get("track_number") and not prior.get("track_number"):
                # Keep the original duration anchor, even after repeated jitter.
                prior["track_number"] = request["track_number"]
                observed = json.dumps(prior, ensure_ascii=False)
            return match, row["recording"], observed
        if "track_number" in request and any(
                row["recording"] == recording for row in candidates.values()):
            # Known editions with distinct numbers can share a whole-second key.
            recording = hashlib.sha256(f"spotify-edition:{track}".encode()).hexdigest()
        return track, recording, observed

    def register(self, request, *, for_cover=False):
        group = spotify_metadata_key(request)
        # Resolve and register in the same snapshot. Repeat selection under the write lock
        # on a miss so simultaneous first plays cannot create duplicate editions.
        for write in (False, True):
            with self.transaction(write=write) as db:
                identities = self._track_and_recording(db, request, group)
                if identities is None:
                    return None
                track, recording, observed = identities
                ticket = hashlib.sha256(json.dumps([recording, track]).encode()).hexdigest()
                if for_cover:
                    # Offline images may arrive after this source item changed metadata.
                    # Attach to its original ticket without rebinding the live source track.
                    if db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket,)).fetchone():
                        return ticket
                    if db.execute("SELECT 1 FROM source_tracks WHERE id=? AND recording!=?",
                                  (track, recording)).fetchone():
                        return None
                if not write:
                    exists = db.execute("""
                        SELECT 1 FROM tickets t LEFT JOIN source_tracks s ON s.id=t.track_id
                        WHERE t.id=? AND (t.track_id IS NULL OR (s.recording=? AND s.observation=?))
                    """, (ticket, recording, observed)).fetchone()
                    if exists:
                        return ticket
                    continue
                db.execute("INSERT OR IGNORE INTO recordings(id, observation) VALUES (?, ?)",
                           (recording, observed))
                if track is not None:
                    self._register_track(db, request, track, recording, observed, group)
                db.execute("INSERT OR IGNORE INTO tickets VALUES(?,?,?)",
                           (ticket, recording, track))
                return ticket

    @staticmethod
    def _register_track(db, request, track, recording, observation, group):
        initial = 0
        if request["source"] == "spotify" and not request["external_id"]:
            legacy_key = "|".join(request[k] for k in ("app", "artist", "title"))
            row = db.execute(
                """SELECT offset_ms FROM legacy_offsets WHERE track_key=?
                   AND source='spotify' AND track_key NOT IN
                       (SELECT track_key FROM legacy_offset_bindings)
                   AND NOT EXISTS (SELECT 1 FROM source_tracks WHERE id=?)""",
                (legacy_key, track)).fetchone()
            initial = row[0] if row else 0
            if row:
                db.execute("INSERT INTO legacy_offset_bindings VALUES(?,?)", (legacy_key, track))
        db.execute("""
            INSERT INTO source_tracks(id, source, external_id, recording, observation,
                                      offset_ms, revision, spotify_key)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET recording=excluded.recording,
                                        observation=excluded.observation,
                                        spotify_key=excluded.spotify_key
        """, (track, request["source"], request["external_id"], recording,
              observation, initial, int(initial != 0), group))

    def poll(self, ticket, *, refresh=False, progress=False, separate_cover=False):
        """Return (public response, optional newly claimed job); commit before network I/O."""
        cover = None
        pending = {"status": "pending", "job_id": ticket}
        # Most polls only need a WAL snapshot. Recheck under the write lock before
        # claiming a lease, since another poll may have claimed or completed it.
        for claim in (False, True):
            with self.transaction(write=claim) as db:
                now = time.time()
                row = db.execute("""
                    SELECT r.*, t.track_id, s.offset_ms, s.revision FROM tickets t
                    JOIN recordings r ON t.recording=r.id
                    LEFT JOIN source_tracks s ON t.track_id=s.id WHERE t.id=?
                """, (ticket,)).fetchone()
                if row is None:
                    raise KeyError("unknown job")
                expired = row["retry_at"] and row["retry_at"] <= now
                saved = json.loads(row["result"]) if row["result"] is not None else {}
                trusted_cover = saved.get("cover_match_version") == COVER_MATCH_VERSION
                expired = expired or not trusted_cover
                if row["result"] is not None and not (expired and (refresh or row["owner"])):
                    digest = row["cover_hash"] if trusted_cover else None
                    if not digest:
                        fallback = db.execute("SELECT cover_hash FROM player_covers WHERE ticket=?",
                                              (ticket,)).fetchone()
                        digest = fallback[0] if fallback else None
                    if digest and not separate_cover:
                        cover = db.execute("SELECT data FROM covers WHERE hash=?",
                                           (digest,)).fetchone()[0]
                    break
                if row["lease_until"] > now:
                    if progress:
                        pending.update(_owner=row["owner"], track_id=row["track_id"],
                                       offset_ms=row["offset_ms"] or 0,
                                       revision=row["revision"] or 0)
                    return pending, None
                if not claim:
                    continue
                count = db.execute("SELECT COUNT(*) FROM recordings WHERE lease_until>?",
                                   (now,)).fetchone()[0]
                if count >= MAX_LOOKUPS:
                    raise BusyError
                owner = uuid.uuid4().hex
                db.execute("UPDATE recordings SET lease_until=?, owner=? WHERE id=?",
                           (now + LEASE_SECONDS, owner, row["id"]))
            return pending, (row["id"], owner, json.loads(row["observation"]), saved)
        response = saved
        response.pop("cover_retry_at", None)
        response.pop("cover_backoff", None)
        if digest:
            response["cover_match_version"] = COVER_MATCH_VERSION
            if separate_cover:
                response["cover_hash"] = digest
        response.update(status="ready", track_id=row["track_id"], revision=row["revision"] or 0,
                        offset_ms=row["offset_ms"] or 0, retry_at=row["retry_at"],
                        cover=base64.b64encode(cover).decode("ascii") if cover else None)
        return response, None

    def cover(self, digest):
        with self.transaction(write=False) as db:
            row = db.execute("SELECT data FROM covers WHERE hash=?", (digest,)).fetchone()
        if row is None:
            raise KeyError("unknown cover")
        return row[0]

    def save_player_cover(self, request, data):
        """Bind a player image to one source item and recording, outside shared catalogue art."""
        ticket = self.register(request, for_cover=True)
        if ticket is None:  # Compatible metadata matched multiple native Spotify editions.
            return False
        digest = hashlib.sha256(data).hexdigest()
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM player_covers WHERE ticket=?", (ticket,)).fetchone():
                db.execute("INSERT OR IGNORE INTO covers VALUES(?,?)", (digest, data))
                db.execute("INSERT INTO player_covers VALUES(?,?)", (ticket, digest))
        return True

    def renew(self, recording, owner):
        with self.transaction() as db:
            return db.execute("UPDATE recordings SET lease_until=? WHERE id=? AND owner=?",
                              (time.time() + LEASE_SECONDS, recording, owner)).rowcount == 1

    def finish(self, recording, owner, lyrics, release, cover, retry_at,
               cover_retry_at=0, cover_backoff=0):
        with self.transaction(write=False) as db:
            row = db.execute("SELECT result, cover_hash FROM recordings WHERE id=? AND owner=?",
                             (recording, owner)).fetchone()
        if row is None:
            return
        old = json.loads(row["result"]) if row["result"] else {}
        result = {"cover_match_version": COVER_MATCH_VERSION,
                  "cover_retry_at": cover_retry_at, "cover_backoff": cover_backoff,
                  "lyrics": lyrics or old.get("lyrics"),
                  "release": release if release.get("artist") else old.get("release", release)}
        payload = json.dumps(result, ensure_ascii=False)
        cover_hash = (row["cover_hash"] if old.get("cover_match_version") == COVER_MATCH_VERSION
                      else None)
        if cover:
            cover_hash = hashlib.sha256(cover).hexdigest()
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM recordings WHERE id=? AND owner=?",
                              (recording, owner)).fetchone():
                return
            if cover:
                db.execute("INSERT OR IGNORE INTO covers VALUES(?,?)", (cover_hash, cover))
            db.execute("""UPDATE recordings SET result=?, cover_hash=?, retry_at=?,
                               owner=NULL, lease_until=0 WHERE id=? AND owner=?""",
                       (payload, cover_hash, retry_at, recording, owner))

    def set_offset(self, track, edit):
        expected, value, op = (edit.get(k) for k in ("expected_revision", "offset_ms",
                                                      "operation_id"))
        if (type(expected) is not int or not 0 <= expected < 2**53 or type(value) is not int
                or not -(2**63) <= value < 2**63
                or not isinstance(op, str) or not 1 <= len(op) <= 128):
            raise ValueError("invalid offset edit")
        with self.transaction() as db:
            row = db.execute("SELECT revision, offset_ms FROM source_tracks WHERE id=?",
                             (track,)).fetchone()
            if row is None:
                raise KeyError("unknown source track")
            prior = db.execute("SELECT * FROM offset_operations WHERE id=?", (op,)).fetchone()
            if prior is not None:
                if (prior["track_id"], prior["expected_revision"], prior["offset_ms"]) != (
                        track, expected, value):
                    raise ValueError("operation id already used for another edit")
                return 200, {"revision": prior["revision"], "offset_ms": value}
            if row["revision"] != expected:
                return 409, dict(row)
            revision = expected + 1
            db.execute("UPDATE source_tracks SET revision=?, offset_ms=? WHERE id=?",
                       (revision, value, track))
            db.execute("INSERT INTO offset_operations VALUES(?,?,?,?,?)",
                       (op, track, expected, value, revision))
            return 200, {"revision": revision, "offset_ms": value}

    def get_offset(self, track):
        with self.transaction(write=False) as db:
            row = db.execute("SELECT revision, offset_ms FROM source_tracks WHERE id=?",
                             (track,)).fetchone()
            if row is None:
                raise KeyError("unknown source track")
            return dict(row)

    def video_for_ticket(self, ticket):
        with self.transaction(write=False) as db:
            row = db.execute("""
                SELECT s.external_id FROM tickets t JOIN source_tracks s ON t.track_id=s.id
                WHERE t.id=? AND s.source IN ('youtube','youtube_music')
            """, (ticket,)).fetchone()
            return row[0] if row else ""


class ProviderCache:
    """A single lookup's reads and writes, fenced by its recording lease."""

    def __init__(self, store, recording, owner):
        self.store, self.recording, self.owner = store, recording, owner
        self.entries = {}

    def read_entry(self, path, identity):
        with self.store.transaction(write=False) as db:
            row = db.execute("SELECT payload FROM provider_cache WHERE cache_key=?",
                             (path.name,)).fetchone()
        entry = entry_from_payload(json.loads(row[0]), identity) if row else None
        # An expired lookup budget may leave this candidate unqueried. Keep it
        # eligible for retry without persisting a negative result.
        self.entries[path.name] = entry or CacheEntry()
        return entry

    def write_entry(self, path, entry, identity):
        payload = json.dumps(_entry_payload(entry, identity), ensure_ascii=False)
        with self.store.transaction() as db:
            if not db.execute("SELECT 1 FROM recordings WHERE id=? AND owner=?",
                              (self.recording, self.owner)).fetchone():
                return
            if entry.lyrics is None:
                existing = db.execute("SELECT payload FROM provider_cache WHERE cache_key=?",
                                      (path.name,)).fetchone()
                old = entry_from_payload(json.loads(existing[0]), identity) if existing else None
                if old and old.lyrics is not None:
                    entry = replace(entry, lyrics=old.lyrics)
                    payload = json.dumps(_entry_payload(entry, identity), ensure_ascii=False)
            db.execute("""INSERT INTO provider_cache VALUES(?,?) ON CONFLICT(cache_key)
                          DO UPDATE SET payload=excluded.payload""", (path.name, payload))
        self.entries[path.name] = entry
