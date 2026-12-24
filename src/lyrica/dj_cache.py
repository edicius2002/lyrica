"""A private library may share public timed credits, never recognition or user edits."""

import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing

from lyrica import config

logger = logging.getLogger(__name__)
HIT_TTL = 7 * 86400
MISS_TTL = 6 * 3600
MAX_BODY = 384 * 1024
_TABLE = """CREATE TABLE IF NOT EXISTS dj_listings(
    video TEXT, seconds INTEGER, profile TEXT, expires INTEGER, rows TEXT,
    PRIMARY KEY(video, seconds, profile))"""
_METADATA = """CREATE TABLE IF NOT EXISTS dj_metadata(
    video TEXT, seconds INTEGER, provider TEXT, expires INTEGER, title TEXT, timed TEXT,
    PRIMARY KEY(video, seconds, provider))"""


def _database():
    folder = config.cache_root() / "dj"
    folder.mkdir(parents=True, exist_ok=True)
    return closing(sqlite3.connect(folder / "listings.sqlite", timeout=.5))


def metadata(video, duration, provider, fetch):
    """Keep only a public title and timestamp lines locally, even on a listing miss."""
    key = video, round(duration), provider
    now = int(time.time())
    try:
        with _database() as db, db:
            db.execute(_METADATA)
            row = db.execute("""SELECT timed, title FROM dj_metadata WHERE
                video=? AND seconds=? AND provider=? AND expires>?""", (*key, now)).fetchone()
            if row:
                return row
    except (OSError, sqlite3.Error):
        return fetch()
    result = fetch()
    if not result or not any(result):
        return result
    description, title = result
    timed = "\n".join(line for line in description.splitlines()
                      if re.search(r"\d:[0-5]\d", line) and "://" not in line and "@" not in line)
    try:
        with _database() as db, db:
            db.execute("DELETE FROM dj_metadata WHERE expires<=?", (now,))
            db.execute("INSERT OR REPLACE INTO dj_metadata VALUES(?,?,?,?,?,?)",
                       (*key, now + HIT_TTL, title, timed))
    except (OSError, sqlite3.Error):
        logger.debug("DJ metadata cache unavailable")
    return timed, title


def _key(body):
    video, seconds, profile = body.get("video"), body.get("seconds"), body.get("profile")
    if (not isinstance(video, str) or not re.fullmatch("[A-Za-z0-9_-]{11}", video)
            or type(seconds) is not int or not 300 <= seconds <= 86400
            or profile not in ("public", "api", "comments")):
        raise ValueError("invalid set identity")
    return video, seconds, profile


def _validate(rows, seconds):
    if not isinstance(rows, list) or len(rows) > 600:
        raise ValueError("invalid tracklist")
    last = 0
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("invalid credit")
        start, end, artist, title = row
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not last <= start < end <= seconds + .5
                or not all(isinstance(s, str) and len(s) <= 200 and "://" not in s
                           and "@" not in s and (not s or s.isprintable())
                           for s in (artist, title)) or bool(artist) != bool(title)):
            raise ValueError("invalid timing or credit")
        last = end
    if rows and not any(row[3] for row in rows):
        raise ValueError("empty tracklist")


def exchange(db, body, *, write):
    """Shared contract for the local database and authenticated library route."""
    fields = {"video", "seconds", "profile"}
    if body.keys() != (fields | {"rows", "expires"} if write else fields):
        raise ValueError("unexpected listing fields")
    key = _key(body)
    now = int(time.time())
    db.execute(_TABLE)
    if write:
        rows, expires = body["rows"], body["expires"]
        _validate(rows, key[1])
        if type(expires) is not int or not now < expires <= now + (HIT_TTL if rows else MISS_TTL):
            raise ValueError("invalid expiry")
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode()) > MAX_BODY - 1024:
            raise ValueError("oversized listing")
        db.execute("DELETE FROM dj_listings WHERE expires<=?", (now,))
        # A concurrent failed lookup must not erase a complete list.
        db.execute("""INSERT INTO dj_listings VALUES (?,?,?,?,?)
            ON CONFLICT(video,seconds,profile) DO UPDATE SET
            expires=excluded.expires, rows=excluded.rows
            WHERE dj_listings.rows='[]' OR
                (excluded.rows!='[]' AND excluded.expires>dj_listings.expires)""",
                   (*key, expires, encoded))
        return 200, {"saved": True}
    found = db.execute("""SELECT expires, rows FROM dj_listings
        WHERE video=? AND seconds=? AND profile=? AND expires>?""", (*key, now)).fetchone()
    if not found:
        return 404, {"error": "not cached"}
    rows = json.loads(found[1])
    _validate(rows, key[1])
    return 200, dict(body, expires=found[0], rows=rows)


def _local(body, *, write):
    try:
        with _database() as db, db:
            status, result = exchange(db, body, write=write)
            return result if status == 200 else None
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        logger.debug("DJ local cache unavailable")
        return None


def _shared(library, body, *, write):
    if library is None or os.getenv("LYRICA_DJ_SHARED_CACHE") == "0":
        return None
    try:
        status, reply = library.dj_listing(body, write=write)
        if status == 200 and isinstance(reply, dict):
            return reply
    except (OSError, ValueError, RecursionError):
        logger.debug("DJ shared cache unavailable")
    return None


def read(key, library):
    cached = _local(key, write=False)
    if cached:
        return cached["rows"]
    reply = _shared(library, key, write=False)
    if reply and all(reply.get(k) == v for k, v in key.items()):
        # Validate the server's clock and payload before reusing it, keeping
        # the original expiry rather than extending it on every device.
        if _local(reply, write=True):
            return reply["rows"]
    return None


def save(key, songs, library):
    rows = [[s.start, s.end, s.artist, s.title] for s in songs]
    expiry = int(time.time()) + (HIT_TTL if rows else MISS_TTL)
    body = dict(key, expires=expiry, rows=rows)
    if _local(body, write=True):
        _shared(library, body, write=True)
