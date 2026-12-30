"""Timed set listings. Return only evidence for the exact video and its clock."""
import html
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests

from lyrica import config, dj_archives, dj_mcp
from lyrica.sessions import Snapshot

logger = logging.getLogger(__name__)

# Offline examples for the prototype. Times denote likely transitions, not audio matches.
# https://www.mixmachina.com/set/marlon-hoffstadt-b2b-malugi-boiler-room-london-club-heart-br-j6QqIbRPQ34/
# https://www.setdigger.com/setlists/boiler-room-london-club-heart-broken
# https://dancefloor.fm/en/set/JPZ9au04nnc
# https://whatstheid.com/mix/youtube/mzbqVEe-Hk8/mcr-t-at-hungry4-lisbon-2026
# https://www.mixmachina.com/set/six-sex-and-mcr-t-boiler-room-ibiza-live-from-earth-a4beS2iGv_E/
_SETS = {
    "a4beS2iGv_E": (
        "Boiler Room", "Six Sex & MCR-T | Boiler Room Ibiza: Live From Earth", 1689,
        """0:50 MCR-T & Six Sex - MOJADO Y MOJADA
3:50 ID - ID
4:00 MCR-T, Six Sex & Victoria - CLUBHOUSE
7:00 ID - ID
8:20 MCR-T & Six Sex - GIIRLSWORLD (feat. horsegiirL)
10:52 Flash Gea - Took The Night
12:50 GIO - Zentorno
15:20 HUMAN ERROR - Qué Pasa
18:20 ID - ID
20:35 DBBD - Aphrodisia
23:35 ID - ID
23:50 MCR-T & Mercury 200 - Up and Down
26:50 ID - ID"""),
    "j6QqIbRPQ34": (
        "Boiler Room", "Marlon Hoffstadt B2B Malugi | Boiler Room London: Club Heart Broken",
        5006, """0:00 Marlon Hoffstadt & BIIANCO - Touch My Body
3:50 Justin Jay & Mija - Summer Groove
7:00 Marlon Hoffstadt & Coach Harrison - Earthquake
10:00 Malugi & MCYL - Knees Break
14:30 Marlon Hoffstadt & Luciana - We Want More
17:28 Mylo - Drop the Pressure (Club Mix)
18:50 Mylo - Dr. Pressure (Mixed)
21:10 Fitzer - Happier (Radio Edit)
24:30 Malugi & Paul Sirrell - Be My Lover
28:20 Tommy Genesis, Marlon Hoffstadt & DJ Daddy Trance - Number One (Extended Mix)
31:20 DJ BEEM - Boom
32:20 Marlon Hoffstadt & DJ Daddy Trance - Hotshot (Extended Mix)
35:20 Charli XCX - Guess (DJ Daddy Trance Remix)
39:00 ID - ID
50:30 Marlon Hoffstadt & Blazey - My Mama Dropped LSD in the 90's
52:50 Rank 1 - Such is Life (Extended Version)
54:20 Malugi & WOLTERS - Want My Love
57:50 BL3SS & CamrinWatsin - Kisses (feat. bbyclose) [Malugi Remix]
1:01:20 Malugi - Move My Body (feat. Lucy Dye)
1:04:20 Yak - Reparations
1:09:10 Paul Sirrell - Here We Go
1:10:55 Marlon Hoffstadt - Move Your Feet
1:15:30 Malugi, Interplanetary Criminal & Coach Harrison - Be The Only
1:20:00 Morgan Seatree & Florence + The Machine - Say My Name (Remix)"""),
    "JPZ9au04nnc": (
        "Awakenings", "Malugi | Awakenings Festival 2026", 7097,
        """7:31 Silva Bumpa - On 2nite (Extended)
10:31 ID - ID
19:54 Malugi & TAET - Hold It Close
22:34 Sammy Virji, Chris Lake & RoRo - 925 (Malugi Remix)
25:21 Malugi & Sam Harper - Honestly
28:21 ID - ID
52:00 Philip Habel - Bring It Down (Like That)
55:00 ID - ID
1:05:34 Malugi & Paige Cavell - Right Thing
1:08:38 Malugi & Inéz - Chiggy Chiggy
1:11:38 ID - ID
1:16:20 Marlon Hoffstadt - Party People
1:19:55 Sacafii - Infinity
1:22:41 Lost Frequencies, CIEL. & Radio Cargo - Listen To Me
1:25:40 Malugi & Sam Harper - I Feel The Love
1:28:40 ID - ID
1:34:58 Malugi & WOLTERS - Want My Love
1:37:58 ID - ID
1:46:02 S3PPA - Inner Peace
1:49:02 ID - ID
1:53:24 Dave Owens - Endless Summer (Radio Edit)
1:56:24 ID - ID"""),
    "mzbqVEe-Hk8": (
        "Hungry4", "MCR-T at Hungry4 Lisbon 2026", 7326,
        """1:10:00 MCR-T & Partiboi69 - Don't You Know
1:11:00 ID - ID
1:21:10 Alice Deejay - Better Off Alone
1:22:10 ID - ID
1:23:25 Vengaboys - We Like To Party! (The Vengabus)
1:24:25 ID - ID
1:54:28 BK - Playing With Knives (Original Mix)
1:55:28 ID - ID"""),
}


def local_id(snap: Snapshot) -> str:
    """Allow display-only fallback for known uploads when the browser lacks an ID."""
    for video, (channel, title, seconds, _) in _SETS.items():
        if (snap.artist == channel and snap.title == title
                and abs(snap.duration - seconds) <= 1):
            return video
    return ""


def bundled(video: str, duration: float) -> str:
    entry = _SETS.get(video)
    return entry[3] if entry and abs(entry[2] - duration) <= 1 else ""


def _video_info(page, video, duration):
    match = re.search(r'"videoDetails"\s*:\s*({)', page)
    if not match:
        return "", ""
    try:
        info, _ = json.JSONDecoder().raw_decode(page, match.start(1))
        if info.get("videoId") != video or abs(int(info["lengthSeconds"]) - duration) > 2:
            return "", ""
        text = info.get("shortDescription")
        title = info.get("title")
        return (text[:24000] if isinstance(text, str) else "",
                title[:250] if isinstance(title, str) else "")
    except (ValueError, KeyError, TypeError, RecursionError):
        return "", ""


def _watch_info(video, duration):
    # Read only public page metadata, without cookies, redirects or media requests.
    with requests.get("https://www.youtube.com/watch", params={"v": video},
                      headers={"Accept-Language": "es"}, timeout=(3, 8),
                      allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            return "", ""
        page = bytearray()
        for block in response.iter_content(65536):
            page.extend(block)
            if len(page) > 4000000:
                break
            at = page.find(b'"videoDetails"')
            if at >= 0 and (len(page) - at >= 131072 or b'</script>' in page[at:]):
                break
        return _video_info(page.decode("utf-8", "replace"), video, duration)


def video_info(video, duration):
    if os.getenv("LYRICA_DJ_PUBLIC_LISTS") == "0" or not re.fullmatch(r"[\w-]{11}", video):
        return "", ""
    try:
        return _watch_info(video, round(duration))
    except (requests.RequestException, OSError):
        logger.info("DJ video description unavailable")
        return "", ""


def _parse_setdigger(page, video, duration):
    # Only the setlist payload owns the video. "related" includes other IDs.
    for prop in re.findall(r'\sprops="([^"]+)"', page):
        if "setlist" not in prop or "timestamp" not in prop:
            continue
        try:
            listing = json.loads(html.unescape(prop))["setlist"][1]
            if listing["videoId"] != [0, video]:
                continue
            tracks = listing["tracks"][1]
            if not isinstance(tracks, list) or not 3 <= len(tracks) <= 300:
                continue
            rows = {}
            for _, fields in tracks:
                at = fields["timestamp"][1]
                if type(at) is not int or not 0 <= at < duration:
                    return ""
                artist, title = fields["artist"][1], fields["title"][1]
                if not all(isinstance(v, str) and 0 < len(v) <= 200 and v.isprintable()
                           and "://" not in v for v in (artist, title)):
                    artist = title = "ID"
                label = f"{artist} - {title}"
                if artist.upper() == "ID" or title.upper() == "ID":
                    rows.setdefault(at, "ID - ID")
                elif rows.get(at, "ID - ID") in ("ID - ID", label):
                    rows[at] = label
                else:
                    rows[at] = None
            return _timed_rows(sorted((x, name or "ID - ID") for x, name in rows.items()),
                               duration)
        except (KeyError, TypeError, ValueError, IndexError, RecursionError):
            continue
    return ""


def _setdigger_page(video, duration, slug):
    try:
        with requests.get("https://www.setdigger.com/setlists/" + slug,
                          timeout=(3, 6), allow_redirects=False, stream=True,
                          headers={"User-Agent": "Lyrica DJ prototype"}) as reply:
            if reply.status_code == 404:
                return ""
            if reply.status_code != 200:
                return None
            page = bytearray()
            for block in reply.iter_content(32768):
                page.extend(block)
                if len(page) > 1_500_000:
                    return ""
            return _parse_setdigger(page.decode("utf-8"), video, duration)
    except (requests.RequestException, ValueError, OSError):
        logger.info("DJ SetDigger unavailable")
        return None


def _setdigger(video, duration, title):
    # Only public YouTube metadata may be sent to a third-party search.
    slug = re.sub("[^a-z0-9]+", "-", title.lower()).strip("-")
    rows = _setdigger_page(video, duration, slug) if slug else ""
    if rows != "" or os.getenv("LYRICA_DJ_MCP") == "0":
        return rows
    candidates = dj_mcp.setdigger_slugs(title)
    if candidates is None:
        return None
    for candidate in candidates:
        if candidate != slug:
            rows = _setdigger_page(video, duration, candidate)
            if rows != "":
                return rows
    return ""


class _Listing(HTMLParser):
    """Read verified, timestamped share labels only. Ignore untimed credits."""

    def __init__(self):
        super().__init__()
        self.at = None
        self.rows = set()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "li":
            self.at = None
            if (fields.get("data-verified") == "1" and fields.get("data-identified") == "1"
                    and "tl-row" in (fields.get("class") or "").split()):
                self.at = fields.get("data-start")
        stamp = fields.get("data-share-at")
        name = " ".join((fields.get("data-share-name") or "").split())
        if (stamp and stamp == self.at and re.fullmatch(r"[0-9]{1,5}", stamp)
                and 0 < len(name) <= 400 and " – " in name):
            self.rows.add((int(stamp), name))

    def handle_endtag(self, tag):
        if tag == "li":
            self.at = None


def _parse_page(page, duration):
    length = re.search(r'"duration"\s*:\s*"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?"', page)
    if not length:
        return ""
    h, m, s = map(int, length.groups("0"))
    if abs(h * 3600 + m * 60 + s - duration) > 2:
        return ""
    listing = _Listing()
    listing.feed(page)
    rows = sorted((t, label) for t, label in listing.rows if t < duration)
    return _timed_rows(rows, duration)


def _timed_rows(rows, duration):
    lines = []
    for i, (at, name) in enumerate(rows):
        lines.append(f"{at // 60}:{at % 60:02} {name}")
        # Community lists are often sparse. Never stretch a credit over a missing block.
        end = at + 180
        if end < duration and (i == len(rows) - 1 or rows[i + 1][0] > end):
            lines.append(f"{end // 60}:{end % 60:02} ID - ID")
    return "\n".join(lines)


def _public(video, duration):
    if os.getenv("LYRICA_DJ_MCP") != "0":
        rows = dj_mcp.whats_rows(video, duration)
        return _timed_rows(rows, duration) if rows is not None else None
    host = "whatstheid.com"
    path = f"/mix/youtube/{video}"
    url = "https://" + host + path
    try:
        for _ in range(2):
            with requests.get(url, timeout=(3, 5), allow_redirects=False, stream=True,
                              headers={"User-Agent": "Lyrica DJ prototype"}) as response:
                if response.is_redirect:
                    target = urlsplit(response.headers["Location"])
                    if (target.scheme != "https" or target.netloc != host
                            or not target.path.startswith(path + "/")):
                        return ""
                    url = response.headers["Location"]
                    continue
                if response.status_code == 404:
                    return ""
                if response.status_code != 200:
                    return None
                page = bytearray()
                for block in response.iter_content(32768):
                    page.extend(block)
                    if len(page) > 1_000_000:
                        return ""
                return _parse_page(page.decode("utf-8"), duration)
    except (requests.RequestException, ValueError, OSError):
        logger.info("DJ public listing unavailable")
    return None


def _additional(video, duration, title):
    path = config.cache_root() / "dj" / f"{video}.setdigger.json"
    try:
        if (path.stat().st_size <= 250000 and time.time() - path.stat().st_mtime < 7 * 86400):
            saved = json.loads(path.read_text(encoding="utf8"))
            if (isinstance(saved, dict) and saved.get("video") == video
                    and saved.get("duration") == duration and isinstance(saved.get("rows"), str)):
                return saved["rows"]
    except (OSError, ValueError, RecursionError):
        pass
    rows = _setdigger(video, duration, title) if title else ""
    if rows:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"video": video, "duration": duration, "rows": rows}),
                            encoding="utf8")
        except OSError:
            logger.debug("Cannot cache DJ listing")
    return rows


def public(video, duration, title="", *, preview=None):
    if os.getenv("LYRICA_DJ_PUBLIC_LISTS") == "0" or not re.fullmatch(r"[\w-]{11}", video):
        return "", "", ""
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="dj-list") as pool:
        primary = pool.submit(_public, video, round(duration))
        extra = pool.submit(_additional, video, round(duration), title)
        archive = None
        if os.getenv("LYRICA_DJ_ARCHIVES") != "0":
            archive = pool.submit(dj_archives.lookup, video, round(duration), title)
        sources = [primary, extra] + ([archive] if archive else [])
        results = {}
        for source in as_completed(sources):
            result = source.result()
            if source is archive and result is not None:
                result = _timed_rows(result, duration)
            results[source] = result
            if preview and result and len(results) < len(sources):
                preview(result, archive_title=title if source is archive else None)
        return results[primary], results[extra], results.get(archive, "")
