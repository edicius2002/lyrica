"""Match fresh companion observations to the browser selected by the OS."""

import json
import logging
import math
import re
import socket
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer, ThreadingMixIn
from time import monotonic
from uuid import UUID

from lyrica.sessions.base import Snapshot, split_browser_title
from lyrica.sessions.browsers import COMPANION_BROWSERS, browser_family

_HOST = "127.0.0.1"
_PORT = 43829
_ORIGIN = "chrome-extension://phhhhehmkpmlioankefdhckklhllikim"
_SOURCES = {"Instagram": "instagram", "YouTube": "youtube", "YouTube Music": "youtube_music",
            "Spotify Web": "spotify", "SoundCloud": "soundcloud"}
_LABELS = {source: site for site, source in _SOURCES.items()}
_ID_PATTERNS = {
    "instagram": r"[A-Za-z0-9_-]{5,32}", "youtube": r"[A-Za-z0-9_-]{11}",
    "youtube_music": r"[A-Za-z0-9_-]{11}", "spotify": r"[A-Za-z0-9]{22}",
    "soundcloud": r"[1-9][0-9]{0,19}",
}
_TTL = 8.0
_MAX_BODY = 65536
_MAX_CLIENTS = 8
logger = logging.getLogger(__name__)


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())


def _credits(title: str, artist: str) -> tuple[tuple[str, str], ...]:
    title, artist = _normal(title), _normal(artist)
    credit, track = split_browser_title(title)
    if credit and track:
        return ((title, artist), (track, credit))
    return ((title, artist),)


def _seconds(value: object) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value <= 2**53 - 1:
        raise ValueError("invalid media time")
    return float(value)


@dataclass(frozen=True)
class Recognition:
    artist: str
    title: str
    at: float
    offset: float
    candidate: bool = False
    first: tuple[float, float] | None = None


def _recognition(value, source, video, position):
    if value is None:
        return None
    if source != "youtube" or not video or position is None:
        raise ValueError("missing YouTube timeline")
    if value in ("listening", "miss", "error"):
        return value
    fields = {"artist", "title", "at", "offset"}
    if not isinstance(value, dict) or value.keys() not in (
            fields, fields | {"first"}, fields | {"candidate"}):
        raise ValueError("invalid recognition")
    for field in (value["artist"], value["title"]):
        if (not isinstance(field, str) or not field.strip() or len(field) > 200
                or "://" in field or not field.isprintable()):
            raise ValueError("invalid recording")
    at, offset = _seconds(value["at"]), _seconds(value["offset"])
    if at is None or offset is None or offset > 86400 or not 0 <= position - at < 38:
        raise ValueError("invalid recording time")
    first = None
    if "candidate" in value and (value["candidate"] is not True or position - at >= 30):
        raise ValueError("invalid candidate")
    if "first" in value:
        pair = value["first"]
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("invalid first window")
        x, y = map(_seconds, pair)
        if (x is None or y is None or y > 86400 or not 9 <= at - x <= 32
                or abs(offset - y - (at - x)) > .65 + .12 * (at - x)):
            raise ValueError("inconsistent recording clocks")
        first = x, y
    return Recognition(value["artist"], value["title"], at, offset, "candidate" in value, first)


@dataclass(frozen=True)
class BrowserIdentity:
    source: str
    external_id: str = ""
    chapters: str = ""
    recognition: Recognition | str | None = None
    dj_set: bool = False

    @property
    def label(self) -> str:
        return _LABELS[self.source]


@dataclass(frozen=True)
class _Tab:
    identity: BrowserIdentity
    credits: tuple[tuple[str, str], ...]
    duration: float | None
    position: float | None

    @classmethod
    def parse(cls, item: dict, version: int):
        required = {"site", "title", "artist", "duration", "position"}
        optional = {"external_id", "chapters", "recognition", "dj_set"} if version >= 2 else set()
        if (not isinstance(item, dict) or not required <= item.keys()
                or (item.keys() - required) - optional):
            raise ValueError("invalid tab")
        site = item["site"]
        if not isinstance(site, str) or site not in _SOURCES:
            raise ValueError("invalid site")
        source = _SOURCES[site]
        external_id = item.get("external_id", "")
        if (not isinstance(external_id, str)
                or (external_id and not re.fullmatch(_ID_PATTERNS[source], external_id))):
            raise ValueError("invalid source ID")
        for field in (item["title"], item["artist"]):
            if not isinstance(field, str) or len(field) > 256 or "://" in field:
                raise ValueError("invalid metadata")
        chapters = item.get("chapters", "")
        if (not isinstance(chapters, str) or len(chapters) > 12000
                or (chapters and (source != "youtube" or not external_id
                                  or "://" in chapters or "\x00" in chapters))):
            raise ValueError("invalid chapter metadata")
        position = _seconds(item["position"])
        tagged = item.get("dj_set", False)
        if not isinstance(tagged, bool) or (tagged and (source != "youtube" or not external_id)):
            raise ValueError("invalid DJ set tag")
        result = _recognition(item.get("recognition"), source, external_id, position)
        return cls(BrowserIdentity(source, external_id, chapters, result, tagged),
                   _credits(item["title"], item["artist"]), _seconds(item["duration"]) or None,
                   position)


@dataclass(frozen=True)
class _Report:
    sequence: int
    at: float
    uncertain: bool
    tabs: tuple[_Tab, ...]
    browser: str


def _report(body: bytes, at: float) -> tuple[str, _Report]:
    obj = json.loads(body.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("invalid observation")
    version = obj.get("version", 1)
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("unknown report version")
    fields = {"client", "sequence", "uncertain", "tabs"}
    if version >= 2:
        fields.add("version")
    if version == 3:
        fields.add("browser")
    if obj.keys() != fields:
        raise ValueError("invalid observation fields")
    # Legacy extension reports were issued for Chrome only.
    browser = obj.get("browser", "chrome")
    if not isinstance(browser, str) or browser not in COMPANION_BROWSERS:
        raise ValueError("unknown browser")
    client, seq, uncertain, tabs = (obj[k] for k in ("client", "sequence", "uncertain", "tabs"))
    if not isinstance(client, str) or str(UUID(client)) != client:
        raise ValueError("invalid client")
    if type(seq) is not int or not 0 <= seq < 2**53 or not isinstance(uncertain, bool):
        raise ValueError("invalid sequence or uncertainty")
    if not isinstance(tabs, list) or len(tabs) > 16:
        raise ValueError("invalid tab count")
    return client, _Report(seq, at, uncertain, tuple(_Tab.parse(t, version) for t in tabs), browser)


def _smtc_position(snap: Snapshot) -> float | None:
    stamp = snap.updated_at
    if (stamp is None or stamp.tzinfo is None or stamp.year <= 1970
            or not math.isfinite(snap.position) or snap.position < 0):
        # Chrome can publish the Windows FILETIME epoch (1601) before the timeline exists.
        return None
    age = (datetime.now(UTC) - stamp).total_seconds()
    if age < -1:
        return None
    return snap.position + max(0, age)


def _match(tab, elapsed, credits, duration, position) -> bool | None:
    """False excludes a candidate. None leaves a possible competitor unresolved."""
    have_duration = bool(tab.duration and duration > 0)
    have_position = tab.position is not None and position is not None
    if have_duration and abs(tab.duration - duration) > 1:
        return False
    if have_position and abs(tab.position + elapsed - position) > 2.5:
        return False
    if not credits[0][0] or not tab.credits[0][0]:
        return None
    title, artist = credits[0]
    observed_title, observed_artist = tab.credits[0]
    if title == observed_title and artist and observed_artist and artist != observed_artist:
        return False
    weak = False
    for title, artist in credits:
        for observed_title, observed_artist in tab.credits:
            if title != observed_title:
                continue
            if artist and observed_artist:
                if artist == observed_artist and title != tab.identity.label.casefold():
                    return True
                if artist == observed_artist:
                    weak = True
            else:
                weak = True
    if weak:
        return True if have_duration and have_position else None
    return False


class _Observations:
    def __init__(self):
        self.latest: dict[str, _Report] = {}
        self.overflow_until = 0.0
        self.lock = threading.Lock()

    def publish(self, client: str, report: _Report) -> None:
        now = monotonic()
        with self.lock:
            latest = self.latest.copy()
            if client in latest and report.sequence <= latest[client].sequence:
                return
            if client not in latest and len(latest) >= _MAX_CLIENTS:
                oldest = min(latest, key=lambda k: latest[k].at)
                if now - latest[oldest].at < _TTL:
                    self.overflow_until = now + _TTL
                    return
                del latest[oldest]
            latest[client] = report
            self.latest = latest

    def expire(self) -> None:
        cutoff = monotonic() - _TTL
        with self.lock:
            # Keep only the sequence number and receipt time so a late duplicate
            # cannot revive a closed tab. Inactive clients yield their slot on demand.
            expired = {c: replace(r, tabs=(), uncertain=False) for c, r in self.latest.items()
                       if r.at <= cutoff and (r.tabs or r.uncertain)}
            if expired:
                self.latest = self.latest | expired

    def identity_for(self, snap: Snapshot) -> BrowserIdentity | None:
        browser = browser_family(snap.app)
        if (not snap.ok or not snap.playing or snap.session_ambiguous
                or browser not in COMPANION_BROWSERS or snap.playback_rate != 1):
            return None
        now = monotonic()
        if now < self.overflow_until:
            return None
        credits = _credits(snap.title, snap.artist)
        position = _smtc_position(snap)
        found = None
        for report in self.latest.values():
            age = now - report.at
            if report.browser != browser or age >= _TTL:
                continue
            if report.uncertain:
                return None
            for tab in report.tabs:
                match = _match(tab, age, credits, snap.duration, position)
                if match is None or (match and found is not None):
                    return None
                if match:
                    found = tab.identity
                    # Credits alone can identify a site, but two videos of one
                    # song may have the same credits. Wait for the current
                    # Windows timeline before binding a persistent offset.
                    if (found.external_id and (position is None or tab.position is None
                                               or not tab.duration or not snap.duration)):
                        found = BrowserIdentity(found.source)
        return found

    def label_for(self, snap: Snapshot) -> str:
        identity = self.identity_for(snap)
        return identity.label if identity else ""


class _Handler(BaseHTTPRequestHandler):
    timeout = 1

    def log_message(self, *_args):
        pass

    def _reply(self, code: int, cors=False):
        self.send_response(code)
        if cors:
            self.send_header("Access-Control-Allow-Origin", _ORIGIN)
            if self.command == "OPTIONS":
                self.send_header("Access-Control-Allow-Methods", "POST")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _allowed(self):
        host, port = self.server.server_address
        if (self.headers.get_all("Host") != [f"{host}:{port}"]
                or self.headers.get_all("Origin") != [_ORIGIN]):
            self._reply(403)
            return False
        if self.path != "/v1/tabs":
            self._reply(404)
            return False
        return True

    def do_OPTIONS(self):
        if self._allowed():
            self._reply(204, cors=True)

    def do_POST(self):
        if not self._allowed():
            return
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            self._reply(415)
            return
        sizes = self.headers.get_all("Content-Length", [])
        if (len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdecimal()
                or "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers):
            self._reply(400)
            return
        if len(sizes[0]) > 5 or not 0 < int(sizes[0]) <= _MAX_BODY:
            self._reply(413)
            return
        at = monotonic()
        body = self.rfile.read(int(sizes[0]))
        try:
            if len(body) != int(sizes[0]):
                raise ValueError("incomplete body")
            client, report = _report(body, at)
        except (ValueError, RecursionError):
            self._reply(400)
            return
        self.server.observations.publish(client, report)
        self._reply(204, cors=True)


class _Server(ThreadingMixIn, TCPServer):
    daemon_threads = True
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self):
        self.slots = threading.BoundedSemaphore(4)
        self.observations = _Observations()
        super().__init__((_HOST, _PORT), _Handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        if self.slots.acquire(blocking=False):
            super().process_request(request, client_address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        logger.debug("Browser companion connection interrupted")

    def service_actions(self):
        self.observations.expire()


class BrowserSource:
    """An optional label for a snapshot. Constructing it opens no socket."""

    def __init__(self):
        self._server: _Server | None = None

    def start(self) -> bool:
        if self._server is not None:
            return True
        try:
            server = _Server()
        except OSError:
            logger.warning("Browser companion could not listen on the loopback port")
            return False
        try:
            threading.Thread(target=server.serve_forever, args=(0.2,), daemon=True,
                             name="browser-source").start()
        except RuntimeError:
            server.server_close()
            logger.warning("Browser companion could not start its receiver thread")
            return False
        self._server = server
        return True

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    def label_for(self, snap: Snapshot) -> str:
        server = self._server
        return server.observations.label_for(snap) if server is not None else ""

    def identity_for(self, snap: Snapshot) -> BrowserIdentity | None:
        """A current, unambiguous playback origin. Older companions provide only the site."""
        server = self._server
        return server.observations.identity_for(snap) if server is not None else None
