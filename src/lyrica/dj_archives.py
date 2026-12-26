"""Read public, video-bound tracklists. Never open a media URL or follow a page link."""

import html
import json
import re

import requests

from lyrica import dj_mcp
from lyrica.textmatch import fold

TUBE = "https://tube.yt"
FULL = "https://fulldjset.com"
_STAMP = r"(?:\d{1,2}:[0-5]\d|\d{1,3}):[0-5]\d"


def _get(host, path):
    """An empty string is a miss. A transient failure must not cache a miss."""
    if not dj_mcp.reserve(host):
        return None
    try:
        with requests.get(host + path, headers={"User-Agent": "Lyrica DJ tracklists"},
                          timeout=(3, 5), stream=True, allow_redirects=False) as reply:
            if reply.status_code == 429:
                dj_mcp.backoff(host, reply.headers.get("Retry-After", ""))
            if reply.status_code == 404:
                return ""
            if (reply.status_code != 200
                    or not reply.headers.get("Content-Type", "").startswith("text/html")):
                return None
            page = bytearray()
            for block in reply.iter_content(32768):
                page.extend(block)
                if len(page) > 1_500_000:
                    return None
            return page.decode("utf-8")
    except (requests.RequestException, OSError, ValueError):
        return None


def _seconds(stamp):
    return sum(int(x) * 60**i for i, x in enumerate(reversed(stamp.split(":"))))


def _video_info(page, video, duration):
    for script in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>',
                             page, re.DOTALL):
        try:
            objects = json.loads(script)
        except (ValueError, RecursionError):
            continue
        for item in objects if isinstance(objects, list) else [objects]:
            if (not isinstance(item, dict) or item.get("@type") != "VideoObject"
                    or item.get("embedUrl") != f"https://www.youtube.com/embed/{video}"
                    or item.get("url") != f"{TUBE}/?v={video}"):
                continue
            length = re.fullmatch(r"PT(?:(\d{1,2})H)?(?:(\d{1,2})M)?(?:(\d{1,2})S)?",
                                  str(item.get("duration")))
            if length and abs(_seconds(":".join(length.groups("0"))) - duration) <= 2:
                return item
    return None


def _rows(items, duration):
    rows = []
    for stamp, raw in items:
        at = _seconds(stamp)
        if at >= duration or (rows and at <= rows[-1][0]) or len(rows) >= 300:
            return []
        label = " ".join(html.unescape(raw).split())
        label = re.sub(r"(?i)^premiere\d*:\s*", "", label)
        if (not label.isprintable() or len(label) > 405 or "www." in label.lower()
                or any(s in label for s in ("@", "://", "?", "<", ">"))
                or re.search(r"(?i)^(?:id|unknown)\s[-–—]|\s[-–—]\s(?:id|unknown)$", label)):
            label = "ID"
        rows.append((at, label))
    return rows


def tube_rows(page, video, duration):
    if not _video_info(page, video, duration):
        return []
    # The JSON clips omit unidentified tracks. Keep the visible ID boundaries.
    tracklist = re.search(r"<h2>Tracklist</h2>\s*<ol>(.*?)</ol>", page, re.DOTALL)
    if not tracklist:
        return []
    items = re.findall(rf"<li>({_STAMP})\s+([^<]*)</li>", tracklist[1])
    if len(items) != tracklist[1].count("<li>"):
        return []
    return _rows(items, duration)


def full_rows(page, video, duration):
    # An artist page contains many shows, each with its own thumbnail and clock.
    for section in page.split('<section class="od-tlset"')[1:]:
        block = section.partition("</section>")[0]
        ids = set(re.findall(r'https://i\.ytimg\.com/vi/([\w-]{11})/', block))
        length = re.search(rf'data-od="duration">({_STAMP})</span>', block)
        if ids != {video} or not length or abs(_seconds(length[1]) - duration) > 2:
            continue
        items = re.findall(rf'aria-label="Jump to this track, ({_STAMP}): ([^"]*)"', block)
        return _rows(items, duration)
    return []


def _artist(title):
    # Only the public video title can supply a slug. Never send a player snapshot.
    name = re.split(r"(?i)\s+(?:f2f|b2b|at|live|dj set|[-|@])\s+", title, maxsplit=1)[0]
    slug = re.sub("[^a-z0-9]+", "-", fold(name)).strip("-")
    return slug if 2 <= len(slug) <= 64 and slug not in {"dj-set", "live-set"} else ""


def lookup(video, duration, public_title):
    if not re.fullmatch("[a-zA-Z0-9_-]{11}", video) or duration < 1200:
        return []
    page = _get(TUBE, "/?v=" + video)
    rows = tube_rows(page or "", video, duration)
    if len({fold(name) for _, name in rows if re.search(r"\s[-–—]\s", name)}) >= 3:
        return rows
    slug = _artist(public_title)
    if slug:
        backup = _get(FULL, f"/artists/{slug}/tracklists")
        alternative = full_rows(backup or "", video, duration)
        if alternative:
            return alternative
        if backup is None:
            return None
    return None if page is None else rows
