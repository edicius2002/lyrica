"""Local read-through copy and durable offset outbox for the SSH library."""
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
from contextlib import closing, contextmanager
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


def _spotify_key(request):
    return spotify_metadata_key(request) if request["duration"] > 0 else None


def _nudged(offset, delta):
    limit = round(config.OFFSET_LIMIT_S * 1000)
    return max(-limit, min(limit, offset + delta))


@dataclass(frozen=True)
class Content:
    lyrics: Lyrics | None
    release: artwork.Release
    cover: bytes | None
    cuts: sponsorblock.Cuts

    @classmethod
    def parse(cls, data):
        lyric = data["lyrics"]
        return cls(_lyrics_from_payload(lyric) if lyric is not None else None,
                   artwork.Release(**data["release"]),
                   base64.b64decode(data["cover"], validate=True) if data["cover"]
                   and data.get("cover_match_version") == artwork.COVER_MATCH_VERSION else None,
                   sponsorblock.Cuts(tuple(tuple(span) for span in data.get("cuts", []))))


@dataclass(frozen=True)
class Update:
    generation: int
    offset_ms: int
    content: Content | None  # None means only the offset changed.
    pending: bool = False
    partial: str | None = None


def _lyrics_pending(reply):
    if reply is None or reply.get("identity_pending") or reply.get("identity_ambiguous"):
        return True
    # An expired negative entry may be replaced by lyrics during this lookup.
    retry = reply.get("retry_at", 0)
    return not reply["lyrics"] and bool(retry and retry <= time.time())


class ClientStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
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

    def cached(self, request):
        with self.db() as db:
            if _spotify_key(request):
                track, ambiguous = self._local_track(db, request)
                if track:
                    row = db.execute("SELECT payload FROM answers WHERE key=?",
                                     ("spotify/" + track,)).fetchone()
                    if row:
                        return json.loads(row[0])
                    # Original cache rows used the first observation's exact recording key.
                    anchor = db.execute("SELECT request FROM tracks WHERE id=?",
                                        (track,)).fetchone()
                    if anchor:
                        request = json.loads(anchor[0])
                elif ambiguous:
                    alias = self._alias(db, request)
                    if alias is None or alias[0] is not None:
                        return None
            row = db.execute("SELECT payload FROM answers WHERE key=?",
                             (self.cache_key(request),)).fetchone()
        return json.loads(row[0]) if row else None

    def offset(self, request):
        with self.db() as db:
            key, ambiguous = self._local_track(db, request)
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
                           (_nudged(target["desired"], row["delta"]), key))
                db.execute("DELETE FROM edits WHERE track=?", (pending,))
                return
            # Freeze the relative intent once, against the confirmed remote revision.
            db.execute("UPDATE edits SET desired=?,base=?,delta=NULL WHERE track=?",
                       (_nudged(offset, row["delta"]), revision, pending))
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
                    db.execute("INSERT OR REPLACE INTO answers VALUES (?,?)",
                               (cache_key, json.dumps(reply, separators=(",", ":"))))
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
                           (_nudged(existing["desired"], delta), delta, pending))
            else:
                cached = db.execute("""
                    SELECT coalesce(edits.desired, tracks.offset) FROM tracks
                    LEFT JOIN edits ON edits.track=tracks.id WHERE tracks.id=?
                """, (track,)).fetchone()
                projected = _nudged(cached[0] if cached else 0, delta)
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


class LibraryClient:
    @classmethod
    def configured(cls):
        url = os.getenv("LYRICA_LIBRARY_URL", "").strip()
        if not url:
            return None
        return cls(url, os.getenv("LYRICA_LIBRARY_TOKEN", ""), config.cache_root())

    def __init__(self, url, token, root):
        endpoint = urlsplit(url)
        if (endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
                or endpoint.username is not None or endpoint.password is not None
                or endpoint.query or endpoint.fragment or endpoint.path not in ("", "/")
                or endpoint.port == 0):
            raise ValueError("LYRICA_LIBRARY_URL must be the local SSH forwarding endpoint")
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("LYRICA_LIBRARY_TOKEN must be a nonempty ASCII token")
        host = "[::1]" if endpoint.hostname == "::1" else endpoint.hostname
        self.url = "http://" + host + (f":{endpoint.port}" if endpoint.port else "")
        self.token = token
        address = hashlib.sha256(self.url.encode()).hexdigest()[:16]
        self.store = ClientStore(root / "library" / f"{address}.sqlite")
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
        self._stop.set()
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
                    cached = self.store.cached(request)
                    content = (Content.parse(cached) if cached else
                               Content(None, artwork.Release(), None, sponsorblock.Cuts()))
                    self._updates.put(Update(identifier, self.store.offset(request), content,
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

    def _api(self, method, path, payload=None):
        with requests.Session() as http:
            http.trust_env = False
            response = http.request(method, self.url + path, json=payload, timeout=(2, 4),
                                    headers={"Authorization": f"Bearer {self.token}"},
                                    allow_redirects=False)
            if (response.status_code not in (200, 202, 404, 409)
                    and not (path == "/v1/player-cover" and response.status_code == 400)):
                raise OSError(f"library returned HTTP {response.status_code}")
            return response.status_code, response.json()

    def _resolve(self, request, cancelled, on_partial=None):
        if _spotify_key(request) and "track_number" not in request:
            # Persisted observations from older desktops predate metadata matching.
            request = dict(request, track_number=0)
        status, reply = self._api("POST", "/v1/resolve", request)
        while status == 202 and not self._stop.is_set():
            if on_partial and reply.get("partial") and not cancelled.is_set():
                self.store.remember(request, reply, partial=True)
                on_partial(reply["partial"])
                on_partial = None  # Only the first asset precedes the final response.
            if cancelled.wait(0.4):
                return None
            job = quote(reply["job_id"], safe="")
            query = "?progress=1" if on_partial and reply.get("progress") else ""
            status, reply = self._api("GET", "/v1/jobs/" + job + query)
        if status != 200:
            raise OSError("library lookup did not complete")
        content = Content.parse(reply)
        self.store.remember(request, reply, content=True)
        return reply, content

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
            self._updates.put(Update(gen, self.store.offset(request), Content.parse(data),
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
