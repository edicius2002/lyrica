"""Loopback service for a Raspberry Pi behind Tailscale Serve or SSH."""

import argparse
import base64
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lyrica import artwork, dj_cache, providers, sponsorblock
from lyrica.library.contract import MAX_PLAYER_COVER_BYTES, can_bind_player_cover, normalize_request
from lyrica.library.store import LEASE_SECONDS, MAX_LOOKUPS, BusyError, ProviderCache, Store
from lyrica.providers.base import OutcomeKind
from lyrica.providers.cache import (
    CONFIRMED_MISS_TTL_S,
    RETRY_BACKOFF_INITIAL_S,
    RETRY_BACKOFF_MAX_S,
    _lyrics_payload,
)
from lyrica.sessions.base import Snapshot

logger = logging.getLogger(__name__)
MAX_BODY = 32 * 1024
_CUT_WORKERS = 2
_CUT_WAIT_S = 0.1
_CUT_POLL_S = 2
MAX_COVER_BODY = MAX_BODY + 4 * ((MAX_PLAYER_COVER_BYTES + 2) // 3)
OFFSET_PATH = re.compile(r"/v1/source-tracks/([a-zA-Z0-9_-]{1,160})/offset")
COVER_PATH = re.compile(r"/v1/covers/([0-9a-f]{64})")
JOB_PATH = re.compile(r"/v1/jobs/([0-9a-f]{64})")


def _next_lyrics_retry(entries, now):
    """Earliest time any provider can usefully improve a visited candidate."""
    deadlines = []
    for entry in entries:
        for provider in providers.PROVIDERS:
            if (providers._nothing_left_to_beat(entry.lyrics, [provider])
                    and not providers._may_add_backing(entry.lyrics, [provider])):
                continue
            state = entry.states.get(provider.name)
            if state is None:
                deadlines.append(now + RETRY_BACKOFF_INITIAL_S)
            elif state.kind is OutcomeKind.NO_MATCH:
                deadlines.append(state.checked_at + CONFIRMED_MISS_TTL_S)
            elif state.kind is not OutcomeKind.HIT:
                deadlines.append(state.retry_at)
    # An immediately retryable timeout is retried on a later play, not every poll.
    return max(now + 1, min(deadlines)) if deadlines else 0


def _lookup_lyrics(candidates, snap, cache):
    try:
        lyrics = providers.fetch_for_candidates(candidates, snap.duration, snap.album, cache=cache)
        return _lyrics_payload(lyrics) if lyrics else None, _next_lyrics_retry(
            cache.entries.values(), time.time())
    except Exception:
        logger.exception("library lyrics lookup failed")
        return None, time.time() + RETRY_BACKOFF_INITIAL_S


def _lookup_cuts(video):
    cuts = sponsorblock.cuts_for(video)
    if cuts is None and not sponsorblock.cached_miss(video):
        return None, RETRY_BACKOFF_INITIAL_S
    return cuts, sponsorblock.TTL_S


def _lookup_artwork(candidates, album, saved):
    trusted = saved.get("cover_match_version") == artwork.COVER_MATCH_VERSION
    retry_at = saved.get("cover_retry_at", 0) if trusted else 0
    backoff = saved.get("cover_backoff", 0) if trusted else 0
    release = asdict(artwork.Release())
    if retry_at > time.time():
        return release, None, retry_at, backoff
    try:
        with artwork.catalogue_lookup():
            release = asdict(artwork.identify(candidates, album))
            cover = artwork.best_cover_for_candidates(candidates, album, raise_on_unreachable=True)
        return release, cover, 0 if cover else time.time() + artwork.MISS_TTL_S, 0
    except artwork.Unreachable:
        pass
    except Exception:
        logger.exception("library artwork lookup failed")
    backoff = min(RETRY_BACKOFF_MAX_S, max(RETRY_BACKOFF_INITIAL_S, backoff * 2))
    return release, None, time.time() + backoff, backoff


def lookup(request, cache, saved, publish):
    snap = Snapshot(**{k: request[k] for k in ("app", "artist", "title", "duration", "album")})
    candidates = snap.search_candidates()
    if (snap.title.casefold() == "instagram" and not snap.artist and not snap.album
            and (request["source"] == "instagram" or snap.is_browser)):
        candidates = []
    if not candidates:
        return None, asdict(artwork.Release()), None, 0
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="asset") as pool:
        words = pool.submit(_lookup_lyrics, candidates, snap, cache)
        art = pool.submit(_lookup_artwork, candidates, snap.album, saved)
        done, pending = wait((words, art), return_when=FIRST_COMPLETED)
        if pending and words in done:
            lyrics, _ = words.result()
            if lyrics:
                publish({"lyrics": lyrics})
        elif pending:
            release, cover, _, _ = art.result()
            if cover:
                if not release.get("artist"):
                    release = saved.get("release", release)
                publish({"cover": base64.b64encode(cover).decode("ascii"), "release": release,
                         "cover_match_version": artwork.COVER_MATCH_VERSION})
        lyrics, lyrics_retry = words.result()
        release, cover, cover_retry, backoff = art.result()
    retry_at = min((d for d in (lyrics_retry, cover_retry) if d), default=0)
    return lyrics, release, cover, retry_at, cover_retry, backoff


class Library:
    def __init__(self, store, *, fetch=None, video_cuts=False):
        self.store = store
        self.fetch = fetch
        self.video_cuts = video_cuts
        self._previews = {}
        self._preview_lock = threading.Condition()
        self._running = set()
        self.pool = ThreadPoolExecutor(max_workers=MAX_LOOKUPS, thread_name_prefix="library")
        self._cut_lock = threading.Lock()
        self._cut_jobs = {}
        self._cut_pool = (ThreadPoolExecutor(max_workers=_CUT_WORKERS, thread_name_prefix="cuts")
                          if video_cuts else None)

    def close(self):
        with self._cut_lock:
            pool, self._cut_pool = self._cut_pool, None
            self._cut_jobs.clear()
        if pool:
            pool.shutdown(wait=False, cancel_futures=True)
        self.pool.shutdown(wait=True)

    def save_player_cover(self, body):
        from io import BytesIO

        from PIL import Image

        request = normalize_request(body.get("request"))
        if not can_bind_player_cover(request):
            return 409, {"saved": False}
        encoded = body.get("cover")
        if not isinstance(encoded, str):
            raise ValueError("missing player image")
        data = base64.b64decode(encoded, validate=True)
        if not 0 < len(data) <= MAX_PLAYER_COVER_BYTES:
            raise ValueError("invalid player image size")
        try:
            with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
                if image.width * image.height > 4096**2:
                    raise ValueError("oversized player image")
                image.load()
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("invalid player image") from exc
        saved = self.store.save_player_cover(request, data)
        return (200 if saved else 409), {"saved": saved}

    def resolve(self, request, *, prefer_wait=False, separate_cover=False):
        request = normalize_request(request)
        pending = "track_number" in request and request["duration"] <= 0
        ticket = None if pending else self.store.register(request)
        if ticket is None:
            return 200, dict(status="ready", track_id=None, identity_ambiguous=not pending,
                             identity_pending=pending, revision=0,
                             offset_ms=0, lyrics=None, release=asdict(artwork.Release()),
                             cover=None, cuts=[], retry_at=0)
        return self.poll(ticket, refresh=True, progress=prefer_wait, prefer_wait=prefer_wait,
                         separate_cover=separate_cover)

    def poll(self, ticket, *, refresh=False, progress=False, prefer_wait=False,
             separate_cover=False):
        response, job = self.store.poll(ticket, refresh=refresh, progress=progress or prefer_wait,
                                        separate_cover=separate_cover)
        if job:
            logger.info("lookup started for recording %s", job[0])
            with self._preview_lock:
                self._running.add(job[1])
            self.pool.submit(self._run, *job)
        elif refresh:
            logger.info("library %s for ticket %s",
                        "cache hit" if response["status"] == "ready" else "coalesced lookup",
                        ticket)
        if response["status"] == "pending":
            owner = response.pop("_owner", None)
            if prefer_wait:
                # Wait outside SQLite. An owner identifies this particular lease,
                # even if another client starts a new lookup on the same ticket.
                owner = job[1] if job else owner
                with self._preview_lock:
                    self._preview_lock.wait_for(
                        lambda: (owner not in self._running
                                 or (progress and owner in self._previews)),
                        timeout=1.0)
                # Re-read the current lease, offset and content, without starting
                # a second refresh or waiting again if the budget expired.
                status, answer = self.poll(ticket, progress=progress,
                                           separate_cover=separate_cover)
                if refresh and status == 200:
                    answer["lookup_started"] = True
                return status, answer
            response["progress"] = True
            with self._preview_lock:
                partial = self._previews.get(owner)
            if partial:
                fields = partial.copy()
                if "lyrics" in fields:
                    self._add_cuts(ticket, fields)
                response["partial"] = fields
            return 202, response
        self._add_cuts(ticket, response)
        visible = {k: response.get(k) for k in
                   ("track_id", "lyrics", "release", "cover", "cover_match_version", "cuts")}
        if "cover_hash" in response:
            visible["cover_hash"] = response["cover_hash"]
        response["content_version"] = hashlib.sha256(
            json.dumps(visible, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return 200, response

    def _video_cuts(self, video):
        # Optional video timing must not occupy the recording workers. Keep late
        # results for the next poll, evicting completed jobs before queuing more.
        with self._cut_lock:
            if self._cut_pool is None:
                return None, _CUT_POLL_S
            job = self._cut_jobs.get(video)
            if job is None:
                if len(self._cut_jobs) >= _CUT_WORKERS:
                    finished = next((v for v, f in self._cut_jobs.items() if f.done()), None)
                    if finished is None:
                        return None, _CUT_POLL_S
                    del self._cut_jobs[finished]
                job = self._cut_pool.submit(_lookup_cuts, video)
                self._cut_jobs[video] = job
        if not wait([job], timeout=_CUT_WAIT_S).done:
            return None, _CUT_POLL_S
        with self._cut_lock:
            if self._cut_jobs.get(video) is job:
                del self._cut_jobs[video]
        try:
            return job.result()
        except Exception:
            logger.exception("library video cut lookup failed")
            return None, RETRY_BACKOFF_INITIAL_S

    def _add_cuts(self, ticket, response):
        response["cuts"] = []
        if self.video_cuts:
            video = self.store.video_for_ticket(ticket)
            if video:
                cuts, delay = self._video_cuts(video)
                response["cuts"] = list(cuts.spans) if cuts else []
                if "retry_at" in response:
                    expiry = time.time() + delay
                    response["retry_at"] = min(response["retry_at"] or expiry, expiry)

    def _run(self, recording, owner, request, saved):
        done = threading.Event()
        started = time.monotonic()

        def publish(partial):
            with self._preview_lock:
                self._previews[owner] = partial
                self._preview_lock.notify_all()
            logger.info("library preview asset=%s elapsed_ms=%.0f",
                        "lyrics" if "lyrics" in partial else "cover",
                        (time.monotonic() - started) * 1000)

        def heartbeat():
            while not done.wait(LEASE_SECONDS / 3):
                try:
                    renewed = self.store.renew(recording, owner)
                except BusyError:
                    continue
                if not renewed:
                    return

        worker = threading.Thread(target=heartbeat, daemon=True)
        worker.start()
        try:
            cache = ProviderCache(self.store, recording, owner)
            if self.fetch is None:
                answer = lookup(request, cache, saved, publish)
            else:
                answer = self.fetch(request, cache)
        except Exception:
            logger.exception("lookup failed for recording %s", recording)
            answer = None, asdict(artwork.Release()), None, time.time() + RETRY_BACKOFF_INITIAL_S
        try:
            deadline = time.monotonic() + LEASE_SECONDS
            while True:
                try:
                    self.store.finish(recording, owner, *answer)
                    logger.info("library lookup finished elapsed_ms=%.0f lyrics=%s cover=%s",
                                (time.monotonic() - started) * 1000,
                                bool(answer[0]), bool(answer[2]))
                    break
                except BusyError:
                    if time.monotonic() >= deadline:
                        logger.warning("database busy saving recording %s; lease will expire",
                                       recording)
                        break
                    time.sleep(0.25)
        finally:
            with self._preview_lock:
                self._previews.pop(owner, None)
                self._running.discard(owner)
                self._preview_lock.notify_all()
            done.set()
            worker.join()


def make_server(library, token, port=43830):
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("a nonempty ASCII library token without whitespace is required")

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def respond(self, status, value):
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            encodings = self.headers.get("Accept-Encoding", "").lower().split(",")
            if len(payload) >= 1024 and any(e.strip() == "gzip" for e in encodings):
                payload = gzip.compress(payload, compresslevel=1)
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Lyrica-Library", library.store.library_id)
            if status == 503:
                self.send_header("Retry-After", "2")
            self.end_headers()
            self.wfile.write(payload)

        def body(self, limit=MAX_BODY):
            sizes = self.headers.get_all("Content-Length", [])
            if len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdecimal():
                raise ValueError("expected content length")
            if len(sizes[0]) > len(str(limit)) or not 0 < int(sizes[0]) <= limit:
                raise ValueError("invalid body length")
            if (self.headers.get_content_type() != "application/json"
                    or "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers):
                raise ValueError("expected an unencoded JSON request")
            value = json.loads(self.rfile.read(int(sizes[0])).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("expected a JSON object")
            return value

        def route(self):
            auth = self.headers.get("Authorization", "")
            if not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + token):
                return 401, {"error": "authentication required"}
            expected = self.headers.get("X-Lyrica-Library")
            if expected is not None and expected != library.store.library_id:
                return 412, {"error": "different library"}
            if self.command == "GET" and self.path == "/v1/info":
                return 200, {"library_id": library.store.library_id, "protocol": 1,
                             "capabilities": ["refresh", "separate-cover"]}
            cover = COVER_PATH.fullmatch(self.path)
            if self.command == "GET" and cover:
                data = library.store.cover(cover[1])
                return 200, {"cover": base64.b64encode(data).decode("ascii")}
            options = {"prefer_wait": self.headers.get("Prefer") == "wait=1",
                       "separate_cover": self.headers.get("X-Lyrica-Cover") == "separate"}
            if self.command == "POST" and self.path == "/v1/refresh":
                body = self.body()
                status, answer = library.resolve(body.get("request"), **options)
                if (status == 200 and answer.get("content_version")
                        and answer["content_version"] == body.get("content_version")):
                    return 200, dict(status="unchanged", **{
                        k: answer[k] for k in ("track_id", "revision", "offset_ms", "retry_at")
                    })
                return status, answer
            if self.command == "POST" and self.path == "/v1/resolve":
                return library.resolve(self.body(), **options)
            if self.path == "/v1/dj-listings" and self.command in ("POST", "PUT"):
                write = self.command == "PUT"
                body = self.body(dj_cache.MAX_BODY if write else MAX_BODY)
                with library.store.transaction(write=write) as db:
                    return dj_cache.exchange(db, body, write=write)
            if self.command == "PUT" and self.path == "/v1/player-cover":
                return library.save_player_cover(self.body(MAX_COVER_BODY))
            path, _, query = self.path.partition("?")
            job = JOB_PATH.fullmatch(path)
            if self.command == "GET" and job and query in ("", "progress=1"):
                return library.poll(job[1], progress=query == "progress=1", **options)
            track = OFFSET_PATH.fullmatch(self.path)
            if track:
                if self.command == "PUT":
                    return library.store.set_offset(track[1], self.body())
                if self.command == "GET":
                    return 200, library.store.get_offset(track[1])
            return 404, {"error": "unknown route"}

        def dispatch(self):
            try:
                code, answer = self.route()
            except (ValueError, TypeError, RecursionError):
                code, answer = 400, {"error": "invalid request"}
            except KeyError:
                code, answer = 404, {"error": "not found"}
            except BusyError:
                code, answer = 503, {"error": "library busy"}
            except Exception:
                logger.exception("library request failed")
                code, answer = 500, {"error": "library error"}
            self.respond(code, answer)

        do_GET = do_POST = do_PUT = dispatch

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def _video_cuts_enabled():
    setting = os.environ.get("LYRICA_LIBRARY_VIDEO_CUTS", "").strip()
    return setting == "1" if setting else bool(os.getenv("LYRICA_YOUTUBE_KEY"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--port", type=int, default=43830)
    args = parser.parse_args()
    token = os.environ.get("LYRICA_LIBRARY_TOKEN", "")
    if not token:
        parser.error("set LYRICA_LIBRARY_TOKEN")
    logging.basicConfig(level=logging.INFO)
    library = Library(Store(args.db), video_cuts=_video_cuts_enabled())
    try:
        with make_server(library, token, args.port) as server:
            logger.info("library listening on 127.0.0.1:%s", server.server_port)
            server.serve_forever()
    finally:
        library.close()


if __name__ == "__main__":
    main()
