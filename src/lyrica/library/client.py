"""Local read-through copy and durable offset outbox for the SSH library."""
import base64
import hashlib
import json
import logging
import os
import queue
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
from lyrica.library.contract import recording_key, source_track_key
from lyrica.lyrics import Lyrics
from lyrica.providers.cache import _lyrics_from_payload

log = logging.getLogger(__name__)
_CHECK_REVISION_S = 120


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
                   base64.b64decode(data["cover"], validate=True) if data["cover"] else None,
                   sponsorblock.Cuts(tuple(tuple(span) for span in data.get("cuts", []))))


@dataclass(frozen=True)
class Update:
    generation: int
    offset_ms: int
    content: Content | None  # None means only the offset changed.
    pending: bool = False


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
            """)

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

    def cached(self, request):
        with self.db() as db:
            row = db.execute("SELECT payload FROM answers WHERE key=?",
                             (self.cache_key(request),)).fetchone()
        return json.loads(row[0]) if row else None

    def offset(self, request):
        with self.db() as db:
            row = db.execute("""
                SELECT coalesce(edits.desired,tracks.offset) FROM tracks
                LEFT JOIN edits ON edits.track=tracks.id WHERE tracks.id=?
            """, (source_track_key(request),)).fetchone()
        return row[0] if row else 0

    def _remember(self, db, request, revision, offset):
        key = source_track_key(request)
        if key:
            db.execute("""
                INSERT INTO tracks(id,request,revision,offset) VALUES (?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET offset=excluded.offset, revision=excluded.revision
                WHERE excluded.revision>=tracks.revision
            """, (key, json.dumps(request), revision, offset))

    def remember(self, request, reply, *, content=False):
        revision, offset = reply["revision"], reply["offset_ms"]
        if type(revision) is not int or revision < 0 or type(offset) is not int:
            raise ValueError("invalid library offset")
        with self.db(write=True) as db:
            self._remember(db, request, revision, offset)
            if content:
                if reply["track_id"] != source_track_key(request):
                    raise ValueError("library returned a different source track")
                db.execute("INSERT OR REPLACE INTO answers VALUES (?,?)",
                           (self.cache_key(request), json.dumps(reply, separators=(",", ":"))))

    def edit(self, request, session, value, *, bind=False):
        key = source_track_key(request)
        with self.db(write=True) as db:
            if not key:
                db.execute("INSERT OR REPLACE INTO unbound VALUES (?,?,?)",
                           (session, json.dumps(request), value))
                return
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
            self._remember(db, request, 0, 0)
            # A late attribution has never observed or edited a known remote revision.
            base = 0 if bind else db.execute(
                "SELECT revision FROM tracks WHERE id=?", (key,)).fetchone()[0]
            db.execute("""
                INSERT INTO edits(track,desired,base,operation) VALUES (?,?,?,?)
                ON CONFLICT(track) DO UPDATE SET desired=excluded.desired,
                  base=CASE WHEN conflict THEN excluded.base ELSE base END,
                  operation=CASE WHEN conflict THEN excluded.operation ELSE operation END,
                  sent=CASE WHEN conflict THEN NULL ELSE sent END, conflict=0
            """, (key, value, base, uuid.uuid4().hex))

    def claim(self):
        with self.db(write=True) as db:
            row = db.execute("""
                SELECT track,desired,base,operation,sent,request FROM edits
                JOIN tracks ON edits.track=tracks.id WHERE NOT conflict ORDER BY edits.rowid LIMIT 1
            """).fetchone()
            if not row:
                return None
            value = row["desired"] if row["sent"] is None else row["sent"]
            db.execute("UPDATE edits SET sent=? WHERE track=?", (value, row["track"]))
            return (json.loads(row["request"]), {"operation_id": row["operation"],
                    "expected_revision": row["base"], "offset_ms": value})

    def acknowledge(self, request, op, reply, conflict):
        key = source_track_key(request)
        with self.db(write=True) as db:
            self._remember(db, request, reply["revision"], reply["offset_ms"])
            row = db.execute("SELECT desired FROM edits WHERE track=? AND operation=?",
                             (key, op["operation_id"])).fetchone()
            if not row:
                return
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

    def edit(self, request, session, value):
        self._writes.put(("edit", request, session, value))

    def bind(self, request, session):
        self._writes.put(("bind", request, session, 0))

    def select(self, gen, request):
        # A blocked HTTP read for an outgoing song must never delay the incoming
        # song's cached lyrics. Selections and edits share the local FIFO.
        self._writes.put(("select", request, gen, 0))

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
                                             pending=cached is None))
                else:
                    self.store.edit(request, identifier, value, bind=action == "bind")
                    self._wake.set()
            except (sqlite3.Error, ValueError, KeyError, TypeError):
                log.exception("Could not process local library command")
            finally:
                self._writes.task_done()

    def _api(self, method, path, payload=None):
        with requests.Session() as http:
            http.trust_env = False
            response = http.request(method, self.url + path, json=payload, timeout=(2, 4),
                                    headers={"Authorization": f"Bearer {self.token}"},
                                    allow_redirects=False)
            if response.status_code not in (200, 202, 404, 409):
                raise OSError(f"library returned HTTP {response.status_code}")
            return response.status_code, response.json()

    def _resolve(self, request, cancelled):
        status, reply = self._api("POST", "/v1/resolve", request)
        while status == 202 and not self._stop.is_set():
            if cancelled.wait(0.4):
                return None
            job = quote(reply["job_id"], safe="")
            status, reply = self._api("GET", "/v1/jobs/" + job)
        if status != 200:
            raise OSError("library lookup did not complete")
        content = Content.parse(reply)
        self.store.remember(request, reply, content=True)
        return reply, content

    def _flush(self):
        delay = 1
        while not self._stop.is_set():
            self._wake.clear()
            try:
                job = self.store.claim()
                if job:
                    request, op = job
                    path = "/v1/source-tracks/" + source_track_key(request) + "/offset"
                    status, reply = self._api("PUT", path, op)
                    if status == 404:  # First heard and edited while disconnected.
                        if self._resolve(request, self._stop) is None:
                            return
                        status, reply = self._api("PUT", path, op)
                    if status not in (200, 409):
                        raise OSError("offset update failed")
                    self.store.acknowledge(request, op, reply, status == 409)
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
        offset = self.store.offset(request)
        key = self.store.cache_key(request)
        track = source_track_key(request)
        delay = 1
        while not cancelled.is_set() and not self._stop.is_set():
            try:
                retry = float(cached.get("retry_at", 0)) if cached else 0
                if not cached or (retry and time.time() >= retry):
                    resolved = self._resolve(request, cancelled)
                    if resolved is None:
                        return
                    cached, content = resolved
                    self._updates.put(Update(gen, self.store.offset(request), content))
                    self._checked[key] = time.monotonic()
                elif track and time.monotonic() - self._checked.get(key, -float("inf")) >= (
                        _CHECK_REVISION_S):
                    status, reply = self._api("GET", "/v1/source-tracks/" + track + "/offset")
                    if status == 404:
                        cached = None
                        continue
                    if status != 200:
                        raise OSError("offset read failed")
                    self.store.remember(request, reply)
                    current = self.store.offset(request)
                    if current != offset:
                        self._updates.put(Update(gen, current, None))
                    offset = current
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
