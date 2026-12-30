"""Local read-through copy and durable offset outbox for a private library."""
import base64
import hashlib
import io
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter, deque
from concurrent.futures import Future
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

from lyrica import artwork, config, sponsorblock
from lyrica.library.contract import (
    MAX_PLAYER_COVER_BYTES,
    can_bind_player_cover,
    match_spotify_observation,
    recording_key,
    source_track_key,
    spotify_metadata_key,
)
from lyrica.lyrics import Lyrics
from lyrica.providers.cache import _lyrics_from_payload

log = logging.getLogger(__name__)
_CHECK_REVISION_S = 120
_IDLE_SESSIONS = 3  # Playback, pending writes and DJ listings can run concurrently.
_FIRST_POLL_S = 0.15
_MAX_POLL_S = 0.9
_PREFER_WAIT_S = 1
_OFFLINE_GRACE_S = 3.0


def _spotify_key(request):
    return spotify_metadata_key(request) if request["duration"] > 0 else None


@dataclass(frozen=True)
class Content:
    lyrics: Lyrics | None
    release: artwork.Release
    cover: bytes | None
    cuts: sponsorblock.Cuts
    origin: str = ""

    @classmethod
    def parse(cls, data, *, origin=""):
        lyric = data["lyrics"]
        return cls(_lyrics_from_payload(lyric) if lyric is not None else None,
                   artwork.Release(**data["release"]),
                   base64.b64decode(data["cover"], validate=True) if data["cover"]
                   and data.get("cover_match_version") == artwork.COVER_MATCH_VERSION else None,
                   sponsorblock.Cuts(tuple(tuple(span) for span in data.get("cuts", []))),
                   origin)


@dataclass(frozen=True)
class Update:
    generation: int
    offset_ms: int
    content: Content | None  # None means only the offset changed.
    pending: bool = False
    partial: str | None = None

    @property
    def origin(self):
        return self.content.origin if self.content else ""


def _lyrics_pending(reply):
    if reply is None or reply.get("identity_pending") or reply.get("identity_ambiguous"):
        return True
    # An expired negative entry may be replaced by lyrics during this lookup.
    retry = reply.get("retry_at", 0)
    return not reply["lyrics"] and bool(retry and retry <= time.time())


class ClientStore:
    def __init__(self, path: Path, *, budget=512 * 1024**2, library_id=None):
        self.budget = budget
        self.active = None
        self._plays = deque(maxlen=128)
        self._plays_lock = threading.Lock()
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS binding (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS usage (
                    key TEXT PRIMARY KEY, bytes INTEGER NOT NULL, touched INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS answers (
                    key TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tracks (
                    id TEXT PRIMARY KEY, request TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0, offset INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS edits (
                    track TEXT PRIMARY KEY, desired INTEGER NOT NULL, base INTEGER NOT NULL,
                    operation TEXT NOT NULL, sent INTEGER, conflict INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS unbound (
                    session TEXT PRIMARY KEY, request TEXT NOT NULL, desired INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS spotify_aliases (
                    observation TEXT PRIMARY KEY, track TEXT);
                CREATE TABLE IF NOT EXISTS pending_covers (
                    key TEXT PRIMARY KEY, request TEXT NOT NULL, data BLOB NOT NULL);
            """)
        with self.db(write=True) as db:
            if library_id:
                db.execute("INSERT OR IGNORE INTO binding VALUES(1,?)", (library_id,))
            pin = db.execute("SELECT id FROM binding").fetchone()
            if pin and library_id and pin[0] != library_id:
                raise ValueError("cache already belongs to another library")
            self.library_id = pin[0] if pin else None
            db.execute("""INSERT INTO usage SELECT key,length(CAST(payload AS BLOB)),0
                          FROM answers WHERE key NOT IN (SELECT key FROM usage)""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tracks)")}
            if "spotify_key" not in columns:
                db.execute("ALTER TABLE tracks ADD COLUMN spotify_key TEXT")
                db.execute("ALTER TABLE edits ADD COLUMN request TEXT")
                db.execute("ALTER TABLE edits ADD COLUMN basis TEXT")
                db.execute("ALTER TABLE edits ADD COLUMN session TEXT")
                db.execute("CREATE INDEX tracks_spotify ON tracks(spotify_key)")
                # Pre-alias clients used the predicted ID directly, including for replay.
                for row in db.execute("SELECT id,request,revision FROM tracks").fetchall():
                    request = json.loads(row["request"])
                    metadata = _spotify_key(request)
                    if metadata:
                        db.execute("UPDATE tracks SET spotify_key=? WHERE id=?",
                                   (metadata, row["id"]))
                        db.execute("""
                            UPDATE edits SET track=?,request=?,
                              basis=CASE WHEN sent IS NOT NULL OR ? > 0 THEN track END WHERE track=?
                        """, (self._pending(request), row["request"], row["revision"], row["id"]))
            if "delta" not in {row["name"] for row in db.execute("PRAGMA table_info(edits)")}:
                db.execute("ALTER TABLE edits ADD COLUMN delta INTEGER")

    @contextmanager
    def db(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def cache_key(request):
        # Cuts belong to one video. Even when two services reference the
        # same recording their cached ready responses are distinct.
        return (source_track_key(request) or "?") + "/" + recording_key(request)

    @staticmethod
    def _pending(request):
        return "pending/" + source_track_key(request)

    @staticmethod
    def _alias(db, request):
        return db.execute("SELECT track FROM spotify_aliases WHERE observation=?",
                          (source_track_key(request),)).fetchone()

    def _local_track(self, db, request):
        metadata = _spotify_key(request)
        if not metadata:
            return source_track_key(request), False
        alias = self._alias(db, request)
        if alias is not None and alias[0] is None:
            return None, True
        rows = db.execute("SELECT id,request FROM tracks WHERE spotify_key=?", (metadata,))
        matched, ambiguous = match_spotify_observation(
            request, ((r[0], json.loads(r[1])) for r in rows))
        if alias is not None:
            # Newly learned editions can make a formerly unique observation ambiguous.
            if ambiguous or (matched is not None and matched != alias[0]):
                return None, True
            return alias[0], False
        return matched, ambiguous

    def remote_track(self, request):
        if not _spotify_key(request):
            return source_track_key(request)
        with self.db() as db:
            alias = self._alias(db, request)
            return self._local_track(db, request)[0] if alias else None

    def pending_nudge(self, request):
        if not _spotify_key(request):
            return False
        with self.db() as db:
            return db.execute("SELECT 1 FROM edits WHERE track=? AND delta IS NOT NULL",
                              (self._pending(request),)).fetchone() is not None

    def queue_cover(self, request, data):
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            if (image.format not in ("JPEG", "PNG", "WEBP") or len(data) > MAX_PLAYER_COVER_BYTES
                    or image.width * image.height > 4096**2):
                image.thumbnail((600, 600))
                buf = io.BytesIO()
                image.convert("RGB").save(buf, format="JPEG", quality=90)
                data = buf.getvalue()
        with self.db(write=True) as db:
            db.execute("INSERT OR IGNORE INTO pending_covers VALUES(?,?,?)",
                       (self.cache_key(request), json.dumps(request), data))

    def _read(self, db, key, *, playback):
        row = db.execute("SELECT payload FROM answers WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        if playback:
            # watch() persists recency later. Keep the visible read off the writer
            # lock and count only actual selections, never background refreshes.
            with self._plays_lock:
                self._plays.append((key, time.time_ns()))
        else:
            db.execute("UPDATE usage SET touched=? WHERE key=?", (time.time_ns(), key))
        return json.loads(row[0])

    def _trim(self, db, newest):
        total = db.execute("SELECT coalesce(sum(bytes),0) FROM usage").fetchone()[0]
        if total <= self.budget:
            return
        # Keep both observation and canonical keys for outstanding writes.
        protected = {newest}

        def protect(request):
            protected.add(self.cache_key(request))
            if not _spotify_key(request):
                return
            track, _ = self._local_track(db, request)
            if track:
                protected.add("spotify/" + track)
                # A legacy answer can still live under the original observation.
                anchor = db.execute("SELECT request FROM tracks WHERE id=?", (track,)).fetchone()
                if anchor:
                    protected.add(self.cache_key(json.loads(anchor[0])))

        if self.active:
            protect(self.active)
        for row in db.execute("""SELECT request FROM pending_covers UNION ALL
                                 SELECT request FROM unbound UNION ALL
                                 SELECT coalesce(e.request,t.request) FROM edits e
                                 LEFT JOIN tracks t ON e.track=t.id"""):
            if row[0]:
                protect(json.loads(row[0]))
        # A replay in the recent window wins over a single listen. Replayed
        # answers remain evictable when other entries cannot meet the budget.
        with self._plays_lock:
            recent = dict(self._plays)
            counts = Counter(key for key, _ in self._plays)

        def priority(row):
            key, _, touched = row
            return counts[key] > 1, max(touched, recent.get(key, 0)), key

        rows = db.execute("SELECT key,bytes,touched FROM usage")
        for key, size, _ in sorted(rows, key=priority):
            if total <= self.budget * 0.8:
                break
            if key not in protected:
                db.execute("DELETE FROM answers WHERE key=?", (key,))
                db.execute("DELETE FROM usage WHERE key=?", (key,))
                total -= size

    def playback(self, request):
        """Read the answer, identity and local offset from one SQLite snapshot."""
        with self.db() as db:
            db.execute("BEGIN")
            track, ambiguous = self._local_track(db, request)
            cached = self._cached(db, request, track, ambiguous, playback=True)
            return cached, self._offset(db, request, track, ambiguous)

    def cached(self, request):
        with self.db(write=True) as db:
            return self._cached(db, request, *self._local_track(db, request), playback=False)

    def _cached(self, db, request, track, ambiguous, *, playback):
        if _spotify_key(request):
            if track:
                answer = self._read(db, "spotify/" + track, playback=playback)
                if answer:
                    return answer
                # Original cache rows used the first observation's exact recording key.
                anchor = db.execute("SELECT request FROM tracks WHERE id=?", (track,)).fetchone()
                if anchor:
                    request = json.loads(anchor[0])
            elif ambiguous:
                alias = self._alias(db, request)
                if alias is None or alias[0] is not None:
                    return None
        return self._read(db, self.cache_key(request), playback=playback)

    def offset(self, request):
        with self.db() as db:
            return self._offset(db, request, *self._local_track(db, request))

    def _offset(self, db, request, key, ambiguous):
        if _spotify_key(request):
            pending = db.execute("SELECT desired FROM edits WHERE track=?",
                                 (self._pending(request),)).fetchone()
            if pending:
                return pending[0]
            if ambiguous:
                return 0
            # An offline nudge may still be queued under its exact observation.
            pending = db.execute("""
                SELECT track,request,desired FROM edits
                WHERE track LIKE 'pending/%' AND NOT conflict AND (basis IS NULL OR basis=?)
            """, (key,)).fetchall()
            matched, _ = match_spotify_observation(
                request, ((r["track"], json.loads(r["request"])) for r in pending))
            if matched:
                return next(r["desired"] for r in pending if r["track"] == matched)
        row = db.execute("""
            SELECT coalesce(edits.desired,tracks.offset) FROM tracks
            LEFT JOIN edits ON edits.track=tracks.id WHERE tracks.id=?
        """, (key,)).fetchone()
        return row[0] if row else 0

    def _remember(self, db, key, request, revision, offset):
        if key:
            db.execute("""
                INSERT INTO tracks(id,request,revision,offset,spotify_key) VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET offset=excluded.offset, revision=excluded.revision
                WHERE excluded.revision>=tracks.revision
            """, (key, json.dumps(request), revision, offset, _spotify_key(request)))

    def _bind_spotify(self, db, request, key, revision, offset):
        predicted = source_track_key(request)
        pending = self._pending(request)
        db.execute("INSERT OR REPLACE INTO spotify_aliases VALUES (?,?)", (predicted, key))
        if key:
            anchor = db.execute("SELECT request FROM tracks WHERE id=?", (key,)).fetchone()
            if anchor:
                saved = json.loads(anchor[0])
                if (_spotify_key(saved) != _spotify_key(request)
                        or (request.get("track_number") and saved.get("track_number")
                            and saved["track_number"] != request["track_number"])):
                    raise ValueError("Spotify source track belongs to another edition")
                if request.get("track_number") and not saved.get("track_number"):
                    saved["track_number"] = request["track_number"]
                    db.execute("UPDATE tracks SET request=? WHERE id=?", (json.dumps(saved), key))
        if key and key != predicted:
            # A legacy cached track may be an exact-duration guess superseded by this
            # binding. Preserve its row and outbox history, but retire it as a candidate.
            db.execute("""UPDATE tracks SET spotify_key=NULL WHERE id=?
                          AND NOT EXISTS (SELECT 1 FROM answers WHERE key=?)""",
                       (predicted, "spotify/" + predicted))
        row = db.execute("SELECT * FROM edits WHERE track=?", (pending,)).fetchone()
        if row is None:
            return
        if key is None and row["session"] is not None and row["sent"] is None:
            if row["delta"] is None:
                unbound_request, value = row["request"], row["desired"]
            else:
                unbound_request = json.dumps(dict(request, duration=0))
                value = row["delta"]
            inserted = db.execute("INSERT OR IGNORE INTO unbound VALUES (?,?,?)",
                                  (row["session"], unbound_request, value))
            if inserted.rowcount:
                db.execute("DELETE FROM edits WHERE track=?", (pending,))
                return
        target = db.execute("SELECT desired,conflict FROM edits WHERE track=?", (key,)).fetchone()
        if (key is None or (row["basis"] is not None and row["basis"] != key)
                or (target and (target["conflict"] or row["delta"] is None))):
            # Preserve an ambiguous edit, an operation already sent to another ID,
            # or both sides of a collision with a second queued local edit.
            db.execute("UPDATE edits SET conflict=1 WHERE track=?", (pending,))
            return
        if row["delta"] is not None:
            if target:
                # This observation now has the same confirmed destination. Preserve
                # the immutable in-flight operation and add to the latest local intent.
                db.execute("UPDATE edits SET desired=? WHERE track=?",
                           (target["desired"] + row["delta"], key))
                db.execute("DELETE FROM edits WHERE track=?", (pending,))
                return
            # Freeze the relative intent once, against the confirmed remote revision.
            db.execute("UPDATE edits SET desired=?,base=?,delta=NULL WHERE track=?",
                       (offset + row["delta"], revision, pending))
        db.execute("UPDATE edits SET track=?,basis=NULL WHERE track=?", (key, pending))

    def remember(self, request, reply, *, content=False, partial=False, checked_track=None):
        revision, offset = reply["revision"], reply["offset_ms"]
        if type(revision) is not int or revision < 0 or type(offset) is not int:
            raise ValueError("invalid library offset")
        with self.db(write=True) as db:
            key = source_track_key(request)
            metadata = _spotify_key(request)
            cache_key = self.cache_key(request)
            if content or partial:
                if metadata:
                    key = reply["track_id"]
                    if key is None and reply.get("identity_ambiguous") is not True:
                        raise ValueError("missing Spotify source track")
                    if key is not None and (not isinstance(key, str)
                                            or not re.fullmatch("[0-9a-f]{64}", key)):
                        raise ValueError("invalid Spotify source track")
                    self._bind_spotify(db, request, key, revision, offset)
                    if key:
                        cache_key = "spotify/" + key
                elif reply["track_id"] != key:
                    raise ValueError("library returned a different source track")
                if content:
                    payload = json.dumps(reply, separators=(",", ":"))
                    db.execute("INSERT OR REPLACE INTO answers VALUES (?,?)", (cache_key, payload))
                    db.execute("INSERT OR REPLACE INTO usage VALUES (?,?,?)",
                               (cache_key, len(payload), time.time_ns()))
                    self._trim(db, cache_key)
            elif metadata:
                alias = self._alias(db, request)
                key = alias[0] if alias else None
                if checked_track is not None and checked_track != key:
                    return
            self._remember(db, key, request, revision, offset)

    def edit(self, request, session, value, *, bind=False):
        with self.db(write=True) as db:
            key, ambiguous = self._local_track(db, request)
            native = _spotify_key(request) is not None
            if ambiguous or (not key and not native):
                if bind:
                    return
                db.execute("INSERT OR REPLACE INTO unbound VALUES (?,?,?)",
                           (session, json.dumps(request), value))
                return
            basis = key
            provisional = native and (
                self._alias(db, request) is None or db.execute(
                    "SELECT 1 FROM edits WHERE track=? AND NOT conflict",
                    (self._pending(request),)).fetchone() is not None)
            if provisional:
                key = self._pending(request)
            elif native and not bind:
                # A fresh explicit edit supersedes a conflict retained for this observation.
                db.execute("DELETE FROM edits WHERE track=? AND conflict",
                           (self._pending(request),))
            if bind:
                row = db.execute("SELECT desired FROM unbound WHERE session=?",
                                 (session,)).fetchone()
                if not row:
                    return
                value = row[0]
                # Retain the unbound edit if this destination has another local edit.
                if db.execute("SELECT 1 FROM edits WHERE track=?", (key,)).fetchone():
                    return
                db.execute("DELETE FROM unbound WHERE session=?", (session,))
            if not provisional:
                db.execute("INSERT OR IGNORE INTO tracks(id,request,spotify_key) VALUES (?,?,?)",
                           (key, json.dumps(request), _spotify_key(request)))
            # A late attribution has never observed or edited a known remote revision.
            remote = db.execute("SELECT revision FROM tracks WHERE id=?", (basis,)).fetchone()
            base = remote[0] if remote and not bind else 0
            db.execute("""
                INSERT INTO edits(track,desired,base,operation,request,basis,session)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(track) DO UPDATE SET desired=excluded.desired,
                  base=CASE WHEN conflict OR delta IS NOT NULL THEN excluded.base ELSE base END,
                  operation=CASE WHEN conflict THEN excluded.operation ELSE operation END,
                  sent=CASE WHEN conflict THEN NULL ELSE sent END, conflict=0,delta=NULL
            """, (key, value, base, uuid.uuid4().hex,
                  json.dumps(request) if native else None, basis if provisional else None, session))

    def bind_nudge(self, request, session):
        """Bind native Spotify keypresses made before the saved offset was available."""
        if not _spotify_key(request):
            return
        with self.db(write=True) as db:
            row = db.execute("SELECT request,desired FROM unbound WHERE session=?",
                             (session,)).fetchone()
            if row is None:
                return
            original = json.loads(row["request"])
            if (original["duration"] != 0
                    or spotify_metadata_key(original) != _spotify_key(request)
                    or (original.get("track_number") and request.get("track_number")
                        and original["track_number"] != request["track_number"])):
                return
            track, ambiguous = self._local_track(db, request)
            if ambiguous:
                return
            delta = row["desired"]
            pending = self._pending(request)
            existing = db.execute("SELECT desired,conflict FROM edits WHERE track=?",
                                  (pending,)).fetchone()
            if existing:
                if existing["conflict"]:
                    return
                db.execute("UPDATE edits SET desired=?,delta=delta+? WHERE track=?",
                           (existing["desired"] + delta, delta, pending))
            else:
                cached = db.execute("""
                    SELECT coalesce(edits.desired, tracks.offset) FROM tracks
                    LEFT JOIN edits ON edits.track=tracks.id WHERE tracks.id=?
                """, (track,)).fetchone()
                projected = (cached[0] if cached else 0) + delta
                db.execute("""
                    INSERT INTO edits(track,desired,base,operation,request,basis,session,delta)
                    VALUES (?,?,0,?,?,?,?,?)
                """, (pending, projected, uuid.uuid4().hex, json.dumps(request),
                      track, session, delta))
            db.execute("DELETE FROM unbound WHERE session=?", (session,))

    def claim(self, *, with_target=False):
        with self.db(write=True) as db:
            row = db.execute("""
                SELECT track,desired,base,operation,sent,
                       coalesce(edits.request,tracks.request) AS request
                FROM edits LEFT JOIN tracks ON edits.track=tracks.id
                WHERE NOT conflict ORDER BY edits.rowid LIMIT 1
            """).fetchone()
            if not row:
                return None
            value = row["desired"] if row["sent"] is None else row["sent"]
            target = None if row["track"].startswith("pending/") else row["track"]
            if target:
                db.execute("UPDATE edits SET sent=? WHERE track=?", (value, row["track"]))
            job = (json.loads(row["request"]), {"operation_id": row["operation"],
                   "expected_revision": row["base"], "offset_ms": value})
            return (*job, target) if with_target else job

    def hold(self, operation):
        with self.db(write=True) as db:
            db.execute("UPDATE edits SET conflict=1 WHERE operation=?", (operation,))

    def acknowledge(self, request, op, reply, conflict):
        with self.db(write=True) as db:
            row = db.execute("SELECT desired,track FROM edits WHERE operation=?",
                             (op["operation_id"],)).fetchone()
            if not row:
                return
            key = row["track"]
            self._remember(db, key, request, reply["revision"], reply["offset_ms"])
            if conflict:
                db.execute("UPDATE edits SET conflict=1 WHERE track=?", (key,))
                log.warning("Offset conflict for %s; local edit and remote revision retained", key)
            elif row[0] == op["offset_ms"]:
                db.execute("DELETE FROM edits WHERE track=?", (key,))
            else:
                # A newer nudge arrived while the immutable operation was in flight.
                db.execute("UPDATE edits SET sent=NULL,base=?,operation=? WHERE track=?",
                           (reply["revision"], uuid.uuid4().hex, key))


def endpoint_url(url):
    endpoint = urlsplit(url)
    local = endpoint.scheme == "http" and endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
    tail = (endpoint.scheme == "https" and endpoint.port in (None, 443, 43831)
            and re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", endpoint.hostname or ""))
    if (not (local or tail) or endpoint.username is not None or endpoint.password is not None
            or endpoint.query or endpoint.fragment or endpoint.path not in ("", "/")
            or endpoint.port == 0 or any(c.isspace() for c in url)):
        raise ValueError("Use loopback HTTP or the exact Tailscale HTTPS origin")
    host = "[::1]" if endpoint.hostname == "::1" else endpoint.hostname
    return endpoint.scheme + "://" + host + (f":{endpoint.port}" if endpoint.port else "")


def cache_path(root, address):
    digest = hashlib.sha256(address.encode()).hexdigest()[:16]
    return root / "library" / f"{digest}.sqlite"


def request_json(url, token, method, path, payload=None, library_id=None, *, session=None):
    headers = {"Authorization": f"Bearer {token}"}
    if library_id:
        headers["X-Lyrica-Library"] = library_id
    # Older servers ignore this preference and return a normal 202. Keep the
    # requested wait comfortably below the read timeout, including over a relay.
    if ((method == "GET" and path.startswith("/v1/jobs/"))
            or (method == "POST" and path in ("/v1/resolve", "/v1/refresh"))):
        headers["Prefer"] = f"wait={_PREFER_WAIT_S}"
        headers["X-Lyrica-Cover"] = "separate"
    with (nullcontext(session) if session is not None else requests.Session()) as http:
        http.trust_env = False
        # Requests to this API are stateless. Only the connection should survive.
        http.cookies.clear()
        response = http.request(method, url + path, json=payload, timeout=(2, 4),
                                headers=headers, allow_redirects=False)
        if library_id and response.headers.get("X-Lyrica-Library") != library_id:
            raise OSError("Library identity mismatch")
        edit = method == "PUT" and path.endswith("/offset")
        if (response.status_code not in (200, 202, 404, 409)
                and not (response.status_code == 400 and (edit or path == "/v1/player-cover"))):
            raise OSError(f"library returned HTTP {response.status_code}")
        body = response.json()
        if not isinstance(body, dict):
            raise OSError("Invalid library response")
        return response.status_code, body


def verify_library(url, token, expected=None, *, session=None):
    status, info = request_json(endpoint_url(url), token, "GET", "/v1/info",
                                library_id=expected, session=session)
    identity = info.get("library_id")
    if (status != 200 or info.get("protocol") != 1
            or not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity)
            or (expected and identity != expected)):
        raise OSError("Cannot verify library identity")
    return identity


def link_library(root, tunnel, remote, token):
    """Run once with the desktop closed. Keep the old cache and outbox in place."""
    tunnel, remote = endpoint_url(tunnel), endpoint_url(remote)
    if not tunnel.startswith("http://") or not remote.startswith("https://"):
        raise ValueError("Expected a trusted SSH tunnel and a Tailscale HTTPS origin")
    identity = verify_library(tunnel, token)
    verify_library(remote, token, identity)
    path = cache_path(root, tunnel)
    if (not path.exists() or cache_path(root, identity).exists()
            or cache_path(root, remote).exists()):
        raise ValueError("Missing or ambiguous local cache")
    ClientStore(path, library_id=identity)
    return identity


class LibraryClient:
    @classmethod
    def configured(cls):
        url = os.getenv("LYRICA_LIBRARY_URL", "").strip()
        if not url:
            return None
        client = cls(url, os.getenv("LYRICA_LIBRARY_TOKEN", ""), config.cache_root(),
                     library_id=os.getenv("LYRICA_LIBRARY_ID") or None,
                     legacy_url=os.getenv("LYRICA_LIBRARY_CACHE_ORIGIN") or None,
                     cache_mb=int(os.getenv("LYRICA_LIBRARY_CACHE_MB", "512")))
        if client.url.startswith("https://"):
            client._warm_connection()
        return client

    def __init__(self, url, token, root, *, library_id=None, legacy_url=None, cache_mb=512):
        self.url = endpoint_url(url)
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("LYRICA_LIBRARY_TOKEN must be a nonempty ASCII token")
        if cache_mb <= 0:
            raise ValueError("LYRICA_LIBRARY_CACHE_MB must be positive")
        if library_id or self.url.startswith("https://") or legacy_url:
            if not re.fullmatch("[0-9a-f]{32}", library_id or ""):
                raise ValueError("Set LYRICA_LIBRARY_ID to the verified Pi library ID")
        self.token = token
        path = cache_path(root, library_id or self.url)
        if legacy_url:
            path = cache_path(root, endpoint_url(legacy_url))
            if not path.exists():
                raise ValueError("Missing original library cache")
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if not db.execute("SELECT 1 FROM binding WHERE id=?", (library_id,)).fetchone():
                    raise ValueError("Link the original cache before changing the endpoint")
        self.store = ClientStore(path, library_id=library_id, budget=cache_mb * 1024**2)
        self._http_lock = threading.Lock()
        self.offline = threading.Event()
        self._failed_since = None
        self._last_reply = -float("inf")
        self._idle = []
        self._verification = None
        self._warming = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._writes = queue.Queue()
        self._updates = queue.SimpleQueue()
        self._checked = {}
        self._writer = threading.Thread(target=self._persist, daemon=True, name="library-local")
        self._sync = threading.Thread(target=self._flush, daemon=True, name="library-sync")
        self._writer.start()
        self._sync.start()

    def close(self):
        with self._http_lock:
            if self._stop.is_set():
                return
            self._stop.set()
            idle, self._idle = self._idle, []
        for session in idle:
            session.close()
        self._wake.set()
        self._writes.put(None)
        self._writer.join(timeout=4)
        self._sync.join(timeout=1)

    def dj_listing(self, body, *, write=False):
        """Called only by the DJ listing worker, never on the UI thread."""
        return self._api("PUT" if write else "POST", "/v1/dj-listings", body)

    def edit(self, request, session, value):
        self._writes.put(("edit", request, session, value))

    def bind(self, request, session):
        self._writes.put(("bind", request, session, 0))

    def bind_nudge(self, request, session):
        self._writes.put(("bind_nudge", request, session, 0))

    def select(self, gen, request):
        # A blocked HTTP read for an outgoing song must never delay the incoming
        # song's cached lyrics. Selections and edits share the local FIFO.
        self.store.active = request
        self._writes.put(("select", request, gen, 0))

    def save_player_cover(self, request, data):
        if can_bind_player_cover(request):
            self._writes.put(("cover", request, None, data))

    def _persist(self):
        while True:
            item = self._writes.get()
            try:
                if item is None:
                    return
                action, request, identifier, value = item
                if action == "select":
                    cached, offset = self.store.playback(request)
                    content = (Content.parse(cached, origin="local") if cached else
                               Content(None, artwork.Release(), None, sponsorblock.Cuts()))
                    self._updates.put(Update(identifier, offset, content,
                                             pending=_lyrics_pending(cached)))
                elif action == "cover":
                    self.store.queue_cover(request, value)
                    self._wake.set()
                elif action == "bind_nudge":
                    self.store.bind_nudge(request, identifier)
                    self._checked.pop(self.store.cache_key(request), None)
                    self._wake.set()
                else:
                    self.store.edit(request, identifier, value, bind=action == "bind")
                    self._wake.set()
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                log.exception("Could not process local library command")
            finally:
                self._writes.task_done()

    @contextmanager
    def _session(self):
        # Track workers are short lived. Lease a session exclusively for one call
        # so a new worker can reuse its connection without racing an active call.
        with self._http_lock:
            if self._stop.is_set():
                raise OSError("Library client closed")
            session = self._idle.pop() if self._idle else requests.Session()
        try:
            yield session
        finally:
            with self._http_lock:
                keep = not self._stop.is_set() and len(self._idle) < _IDLE_SESSIONS
                if keep:
                    self._idle.append(session)
            if not keep:
                session.close()

    def _verify(self, session, identity):
        # Share the result of the initial probe, including an outage. A later
        # call may try again, but waiting workers don't each repeat a timeout.
        with self._http_lock:
            first = self._verification is None
            if first:
                self._verification = Future()
            probe = self._verification
        if first:
            try:
                verify_library(self.url, self.token, identity, session=session)
            except Exception as exc:
                probe.set_exception(exc)
                with self._http_lock:
                    self._verification = None
                raise
            probe.set_result(None)
        else:
            probe.result()

    def _warm_connection(self):
        """Start TLS and identity verification while the desktop initializes."""
        ready = Future()
        self._warming = ready

        def connect():
            try:
                with self._session() as session:
                    self._verify(session, self.store.library_id)
            except Exception as exc:
                # Release subsequent callers to retry before waking the waiters.
                self._warming = None
                ready.set_exception(exc)
                if not isinstance(exc, (OSError, ValueError)):
                    raise
            else:
                self._warming = None
                ready.set_result(None)

        threading.Thread(target=connect, name="library-connect", daemon=True).start()

    def _api(self, method, path, payload=None):
        # Only network workers wait. Lease the already verified connection
        # after the warmup returns it to the pool, even during a fast startup.
        warming = self._warming
        if warming is not None:
            warming.result()
        identity = self.store.library_id
        with self._session() as session:
            started = time.monotonic()
            try:
                if identity:
                    self._verify(session, identity)
                if self._stop.is_set():
                    raise OSError("Library client closed")
                result = request_json(self.url, self.token, method, path, payload, identity,
                                      session=session)
            except (requests.ConnectionError, requests.Timeout):
                # Concurrent watches can share a failing probe. Require another
                # failure after a grace period, ignoring pre-recovery requests.
                with self._http_lock:
                    if started >= self._last_reply:
                        now = time.monotonic()
                        if self._failed_since is None:
                            self._failed_since = now
                        elif now - self._failed_since >= _OFFLINE_GRACE_S:
                            self.offline.set()
                raise
            with self._http_lock:
                self._last_reply = time.monotonic()
                self._failed_since = None
                self.offline.clear()
            return result

    def _resolve(self, request, cancelled, on_partial=None, *, cached=None):
        if cancelled.is_set() or self._stop.is_set():
            return None
        if _spotify_key(request) and "track_number" not in request:
            # Persisted observations from older desktops predate metadata matching.
            request = dict(request, track_number=0)
        started = time.monotonic()
        if cached:
            status, reply = self._api("POST", "/v1/refresh", {
                "request": request, "content_version": cached.get("content_version")})
            if status == 200 and reply.get("status") == "unchanged":
                if reply["track_id"] != cached["track_id"]:
                    raise ValueError("different track")
                self.store.remember(request, reply, partial=True)
                return cached | reply | {"status": "ready"}, None
        else:
            status, reply = self._api("POST", "/v1/resolve", request)
        # Keep timing attribution out of the persisted payload. The next
        # replay of this response will be a local hit regardless of its origin.
        origin = "lookup" if status == 202 or reply.get("lookup_started") is True else "library"
        if "lookup_started" in reply:
            reply = {key: value for key, value in reply.items() if key != "lookup_started"}
        poll = _FIRST_POLL_S
        delivered = False
        preview_cover = None
        while status == 202 and not self._stop.is_set():
            if reply.get("partial"):
                preview_cover = reply["partial"].get("cover") or preview_cover
            if on_partial and not cached and reply.get("partial") and not cancelled.is_set():
                self.store.remember(request, reply, partial=True)
                on_partial(reply["partial"])
                on_partial = None  # Only the first asset precedes the final response.
                delivered = True
            # Count the first round trip and slow polls towards the delay.
            # If an older server returns quickly on subsequent polls, preserve
            # its backoff. A zero wait still checks cancellation.
            delay = poll
            elapsed = time.monotonic() - started
            if not delivered and (poll == _FIRST_POLL_S or elapsed >= _PREFER_WAIT_S):
                delay = max(0.0, poll - elapsed)
            if cancelled.wait(delay) or self._stop.is_set():
                return None
            # Short lookup jobs benefit from a quick first check. Keep one
            # request in flight and ease off during longer provider searches.
            poll = min(_MAX_POLL_S, poll * 1.5)
            job = quote(reply["job_id"], safe="")
            query = "?progress=1" if on_partial and reply.get("progress") else ""
            started = time.monotonic()
            status, reply = self._api("GET", "/v1/jobs/" + job + query)
        if status != 200:
            raise OSError("library lookup did not complete")
        if "cover_hash" in reply:
            if cancelled.is_set() or self._stop.is_set():
                return None
            known = cached or self.store.cached(request)
            cover = self._cover_for(request, reply, known, preview_cover, cancelled,
                                    on_partial, origin)
            if cover is None:
                return None
            reply["cover"] = cover
        content = Content.parse(reply, origin=origin)
        self.store.remember(request, reply, content=True)
        return reply, content

    def _cover_for(self, request, reply, known, preview_cover, cancelled, on_partial, origin):
        digest = reply["cover_hash"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid cover hash")

        def matches(encoded):
            if not isinstance(encoded, str) or not encoded:
                return False
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError:
                return False
            return hashlib.sha256(data).hexdigest() == digest

        # A provider preview or a previous response can already contain this exact image.
        for candidate in (preview_cover, (known or {}).get("cover")):
            if matches(candidate):
                return candidate

        if on_partial and reply.get("lyrics"):
            self.store.remember(request, reply, partial=True)
            on_partial(reply | {"_origin": origin})

        if cancelled.is_set() or self._stop.is_set():
            return None
        try:
            status, result = self._api("GET", "/v1/covers/" + digest)
            if status != 200 or not matches(result.get("cover")):
                raise OSError("missing or mismatched library cover")
            return result["cover"]
        except (OSError, ValueError, TypeError):
            # Do not replace a complete offline copy. Without one, keep the
            # lyrics and force a fresh response rather than an unchanged 200.
            if not known and reply.get("lyrics") and not self.store.cached(request):
                retry = time.time() + 30
                fallback = reply | {"content_version": None,
                                    "retry_at": min(reply.get("retry_at") or retry, retry)}
                self.store.remember(request, fallback, content=True)
            raise

    def _flush(self):
        delay = 1
        resolved_operation = None
        while not self._stop.is_set():
            self._wake.clear()
            try:
                job = self.store.claim(with_target=True)
                if job:
                    request, op, target = job
                    if target is None:
                        # Only a successful resolve can authorize the first native PUT.
                        if self._resolve(request, self._stop) is None:
                            return
                        resolved_operation = op["operation_id"]
                        continue
                    if _spotify_key(request) and resolved_operation != op["operation_id"]:
                        resolved = self._resolve(request, self._stop)
                        if resolved is None:
                            return
                        if resolved[0]["track_id"] != target:
                            self.store.hold(op["operation_id"])
                            continue
                        resolved_operation = op["operation_id"]
                    path = "/v1/source-tracks/" + target + "/offset"
                    status, reply = self._api("PUT", path, op)
                    if status == 404:  # First heard and edited while disconnected.
                        resolved = self._resolve(request, self._stop)
                        if resolved is None:
                            return
                        if resolved[0]["track_id"] != target:
                            self.store.hold(op["operation_id"])
                            continue
                        status, reply = self._api("PUT", path, op)
                    if status == 400:
                        # Older libraries reject long offsets. Keep the local value and
                        # let other tracks sync. A new edit will retry this track.
                        self.store.hold(op["operation_id"])
                        log.warning("Library rejected an offset. Keeping the edit locally.")
                        continue
                    if status not in (200, 409):
                        raise OSError("offset update failed")
                    self.store.acknowledge(request, op, reply, status == 409)
                    delay = 1
                    continue
                with self.store.db() as db:
                    cover = db.execute(
                        "SELECT * FROM pending_covers ORDER BY rowid LIMIT 1").fetchone()
                if cover:
                    request = json.loads(cover["request"])
                    status, _ = self._api("PUT", "/v1/player-cover", {
                        "request": request,
                        "cover": base64.b64encode(cover["data"]).decode("ascii"),
                    })
                    if status == 200:
                        # Cache the Pi's choice, including any preferred catalogue art.
                        if self._resolve(request, self._stop) is None:
                            return
                    elif status not in (400, 409):
                        raise OSError("library did not accept player cover")
                    with self.store.db(write=True) as db:
                        db.execute("DELETE FROM pending_covers WHERE key=?", (cover["key"],))
                    delay = 1
                    continue
                self._wake.wait(30)
            except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
                log.debug("Library sync deferred: %s", type(exc).__name__)
                self._stop.wait(delay)
                delay = min(delay * 2, 30)

    def watch(self, gen, request, cancelled):
        """Refresh after select() has presented the local copy."""
        self._writes.join()  # Local edits (including a late binding) precede the new selection.
        cached = self.store.cached(request)
        key = self.store.cache_key(request)
        delay = 1

        def preview(fields):
            kind = "lyrics" if "lyrics" in fields else "artwork"
            data = {"lyrics": None, "release": {}, "cover": None} | fields
            self._updates.put(Update(gen, self.store.offset(request),
                                     Content.parse(data, origin=fields.get("_origin", "lookup")),
                                     pending=kind == "artwork", partial=kind))

        while not cancelled.is_set() and not self._stop.is_set():
            try:
                track = self.store.remote_track(request)
                retry = float(cached.get("retry_at", 0)) if cached else 0
                needs_binding = (_spotify_key(request) and not track
                                 and not (cached or {}).get("identity_ambiguous"))
                old_cover = (cached and not cached.get("identity_ambiguous")
                             and not cached.get("identity_pending")
                             and cached.get("cover_match_version") != artwork.COVER_MATCH_VERSION
                             and time.monotonic() - self._checked.get(key, -float("inf"))
                             >= _CHECK_REVISION_S)
                if (not cached or needs_binding or old_cover or self.store.pending_nudge(request)
                        or (retry and time.time() >= retry)):
                    resolved = self._resolve(request, cancelled, preview)
                    if resolved is None:
                        return
                    cached, content = resolved
                    self._updates.put(Update(gen, self.store.offset(request), content,
                                             pending=_lyrics_pending(cached)))
                    self._checked[key] = time.monotonic()
                elif (self.store.library_id and time.monotonic()
                      - self._checked.get(key, -float("inf")) >= _CHECK_REVISION_S):
                    resolved = self._resolve(request, cancelled, preview, cached=cached)
                    if resolved is None:
                        return
                    cached, content = resolved
                    self._updates.put(Update(gen, self.store.offset(request), content,
                                             pending=_lyrics_pending(cached)))
                    self._checked[key] = time.monotonic()
                elif track and time.monotonic() - self._checked.get(key, -float("inf")) >= (
                        _CHECK_REVISION_S):
                    status, reply = self._api("GET", "/v1/source-tracks/" + track + "/offset")
                    if status == 404:
                        cached = None
                        continue
                    if status != 200:
                        raise OSError("offset read failed")
                    self.store.remember(request, reply, checked_track=track)
                    # Sync may have materialized a pending nudge after select()
                    # displayed its offline estimate but before this watch began.
                    self._updates.put(Update(gen, self.store.offset(request), None))
                    self._checked[key] = time.monotonic()
                delay = 1
                # Wake only for this item's expiry, a revision check or cancellation.
                wait = _CHECK_REVISION_S
                if cached and cached.get("retry_at"):
                    wait = min(wait, max(1, cached["retry_at"] - time.time()))
                cancelled.wait(wait)
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
                log.debug("Library lookup deferred: %s", type(exc).__name__)
                if cancelled.wait(delay):
                    return
                delay = min(delay * 2, 30)

    def updates(self):
        while True:
            try:
                yield self._updates.get_nowait()
            except queue.Empty:
                return
