"""Bounded, read-only MCP calls for public DJ tracklists. No model or account required."""

import json
import logging
import re
import threading
import time
from collections import deque

import requests

logger = logging.getLogger(__name__)
_WHATS = "https://whatstheid.com/mcp"
_DIGGER = "https://mcp.setdigger.com/mcp"
_VERSION = "2025-06-18"
_MAX_BYTES = 512_000
_lock = threading.Lock()
_calls = {_WHATS: deque(), _DIGGER: deque()}
_retry = {}


def reserve(url):
    with _lock:
        now = time.monotonic()
        calls = _calls.setdefault(url, deque())
        while calls and calls[0] <= now - 3600:
            calls.popleft()
        if (now < _retry.get(url, 0) or len(calls) >= 100
                or (len(calls) >= 10 and calls[-10] > now - 60)):
            return False
        calls.append(now)
        return True


def backoff(url, delay):
    seconds = int(delay) if re.fullmatch("[0-9]{1,7}", delay) else 3600
    with _lock:
        _retry[url] = max(_retry.get(url, 0), time.monotonic() + max(60, seconds))


def _result(response, seq):
    events = response.headers.get("Content-Type", "").startswith("text/event-stream")
    body = bytearray()
    total = 0
    for line in response.iter_lines(chunk_size=4096):
        total += len(line) + 1
        if total > _MAX_BYTES:
            raise ValueError("oversized MCP response")
        if not events:
            body.extend(line + b"\n")
        elif line.startswith(b"data:"):
            body.extend(line[5:] + b"\n")
        elif not line and body:
            if json.loads(body).get("id") == seq:
                break
            body.clear()
    message = json.loads(body)
    if message.get("id") != seq or not isinstance(message.get("result"), dict):
        raise ValueError("unexpected MCP response")
    return message["result"]


def _post(session, url, method, params, seq=None):
    payload = {"jsonrpc": "2.0", "method": method, "params": params}
    if seq:
        payload["id"] = seq
    with session.post(url, json=payload, timeout=(3, 5), stream=True,
                      allow_redirects=False) as response:
        if response.status_code == 429:
            backoff(url, response.headers.get("Retry-After", ""))
        if response.status_code != (200 if seq else 202):
            raise ValueError("MCP service unavailable")
        if method == "initialize" and "Mcp-Session-Id" in response.headers:
            session.headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
        return _result(response, seq) if seq else None


def _call(url, name, arguments):
    if not reserve(url):
        return None
    try:
        with requests.Session() as session:
            session.headers["Accept"] = "application/json, text/event-stream"
            info = _post(session, url, "initialize", {
                "protocolVersion": _VERSION, "capabilities": {},
                "clientInfo": {"name": "lyrica", "version": "0.2.7"}}, 1)
            if info.get("protocolVersion") != _VERSION:
                return None
            session.headers["MCP-Protocol-Version"] = _VERSION
            _post(session, url, "notifications/initialized", {})
            result = _post(session, url, "tools/call", {"name": name, "arguments": arguments}, 2)
            return None if result.get("isError") else result
    except (requests.RequestException, OSError, ValueError, AttributeError, RecursionError):
        logger.info("DJ lookup unavailable for %s", name)
        return None


def whats_rows(video, duration):
    """None means retry later. An empty list is an actual miss."""
    reply = _call(_WHATS, "get_set_tracklist", {"set": video})
    data = (reply or {}).get("structuredContent")
    if not isinstance(data, dict):
        return None
    if data.get("found") is False:
        return []
    info, tracks = data.get("set"), data.get("tracks")
    if (not isinstance(info, dict) or data.get("video_id") != video
            or info.get("video_id") != video or not isinstance(tracks, list)
            or len(tracks) > 150):
        return None
    length = str(info.get("duration"))
    if not re.fullmatch(r"(?:\d{1,2}:)?\d{1,3}:[0-5]\d", length):
        return None
    seconds = sum(int(v) * 60**i for i, v in enumerate(reversed(length.split(":"))))
    if abs(seconds - duration) > 2:
        return None
    rows = {}
    for track in tracks:
        if not isinstance(track, dict):
            continue
        at = track.get("start_seconds")
        if type(at) is not int or not 0 <= at < duration:
            continue
        artist, title = track.get("artist"), track.get("title")
        if (track.get("verified") is not True or track.get("status") != "identified"
                or track.get("approximate") is not False
                or not all(isinstance(v, str) and 0 < len(v) <= 200 and v.isprintable()
                           and "://" not in v for v in (artist, title))):
            rows.setdefault(at, "ID - ID")
            continue
        label = f"{artist} - {title}"
        rows[at] = label if rows.get(at, "ID - ID") in ("ID - ID", label) else None
    return sorted((at, label or "ID - ID") for at, label in rows.items())


def setdigger_slugs(public_title):
    """Free previews lack times. Only use slugs to locate a video-bound timed listing."""
    query = re.split(r"\s+(?:at|\||@|–|—)\s+", public_title, maxsplit=1,
                     flags=re.IGNORECASE)[0].strip()[:100]
    if len(query) < 2:
        return []
    reply = _call(_DIGGER, "search_setlists", {"query": query, "limit": 3})
    if not reply or not isinstance(reply.get("content"), list):
        return None
    slugs = []
    for block in reply["content"]:
        if isinstance(block, dict) and block.get("type") == "text":
            slugs.extend(re.findall(r"(?m)^[ \t]*https://www\.setdigger\.com/setlists/"
                                    r"([a-z0-9-]{1,200})(?=[?\s]|$)", str(block.get("text"))))
    return slugs[:3]
