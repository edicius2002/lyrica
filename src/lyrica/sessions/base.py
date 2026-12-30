"""What is playing, and how to make sense of what the platform says about it.

Everything here is platform-agnostic: the snapshot the rest of the app reads,
and the rules for turning a player's idea of "artist" and "title" into something
a lyrics provider can be asked about. Only the reading itself is per-platform,
in the sibling modules.
"""
import logging
import re
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime

from lyrica.artist_names import ArtistReading, artist_cache_mode, artist_readings, clean_artist
from lyrica.metadata import LookupCandidate
from lyrica.sessions.browsers import browser_family

# Browser apps may leave `artist` empty and encode "Artist - Title" in the title
BROWSER_HINTS = ("chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "safari")

# Chromium's kYoutubeAppId and kYoutubeMusicAppId in a Windows web-app AUMID.
# An optional profile follows the application component.
YOUTUBE_WEB_APPS = {
    "_crx_agimnkijcaahngcdmfeangaknmldooml",
    "_crx_cinhimbnkkaeohfgghhklpknlkffjgod",
}

NOISE = re.compile(
    r"[\(\[][^\)\]]*(official|oficial|video|audio|lyric|letra|visualizer|remaster|hd|4k|mv|m/v)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)

# Bare words re-uploaders append to a title. Only stripped from the end, so a
# song actually called "Audio" or "Complete" survives anywhere else in the name.
JUNK_TAIL = re.compile(
    r"(?:\s|^)(full|complete|completa|hq|hd|4k|audio|lyrics?|letra|sub\s*español)\s*$",
    re.IGNORECASE,
)

SEPARATORS = (" - ", " – ", " — ", " | ")
_VIDEO_SEPARATOR = re.compile(r"\s+[-–—|:]\s+")
_OFFICIAL_TAG = re.compile(
    r"\s*[\[(](?:official (?:music )?(?:video|audio)|v[ií]deo oficial)[\])]\s*$", re.IGNORECASE)

# What can join one artist to the next in a credit: "A, B - Title", "A & B",
# "A feat. B". Used to tell a longer credit apart from a song whose name simply
# begins with the artist's word.
ARTIST_LIST = re.compile(
    r"^\s*(?:[,&×+/]|(?:feat|ft|featuring|with|and|y|x|vs|con)\.?\s)",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)


def clean_title(title: str) -> str:
    """Strip video-title noise like "(Official Video)" and stray separators."""
    t = NOISE.sub("", title)
    t = re.sub(r"\s{2,}", " ", t)
    t = t.strip(" -–|·")
    while True:
        stripped = JUNK_TAIL.sub("", t).strip(" -–|·")
        if stripped == t or not stripped:
            return t
        t = stripped


def split_browser_title(title: str) -> tuple[str, str]:
    """'Artist - Title' -> (artist, title). Empty artist if no separator."""
    for sep in SEPARATORS:
        if sep in title:
            artist, track = title.split(sep, 1)
            return artist.strip(), track.strip()
    return "", title.strip()


def _credit_key(name: str) -> str:
    # The channel and its written credit can space the same periods differently.
    return re.sub(r"\s*\.\s*", ".", name.casefold().replace("…", "..."))


def _browser_credit(channel: str, title: str) -> tuple[str, str]:
    """Return the explicit credit and track when a video title corroborates the channel."""
    separators = list(_VIDEO_SEPARATOR.finditer(title))
    if not channel or not separators:
        return "", title
    names = {_credit_key(r.name) for r in artist_readings(channel, channel_hint=True)}
    # In an official upload the video may credit the performer's stage name
    # while the channel uses their full name ("Joost" / "joost klein").
    words = channel.casefold().split()
    if (len(words) == 2 and len(words[0]) >= 4 and _OFFICIAL_TAG.search(title)
            and words[0] not in {"official", "music", "canal", "channel", "radio"}):
        names.add(words[0])
    first, last = separators[0], separators[-1]
    edges = ((title[:first.start()], title[first.end():]),
             (_OFFICIAL_TAG.sub("", title[last.end():]), title[:last.start()]))
    for credit, track in edges:
        if track.strip() and any(_credit_key(r.name) in names
                                 for r in artist_readings(credit, channel_hint=True)):
            return credit.strip(), track.strip()
    return "", title


def strip_artist_prefix(artist: str, title: str) -> str:
    """Drop a leading repetition of the artist: YouTube states it in both fields.

    Returns the title unchanged when it does not start with the artist, so a
    track whose name genuinely opens with the artist's word survives.
    """
    if not artist:
        return title
    low_t, low_a = title.lower(), artist.lower()
    if not low_t.startswith(low_a):
        return title
    rest = title[len(artist):]
    for sep in SEPARATORS:
        if rest.startswith(sep):
            return rest[len(sep):].strip()
    if rest.startswith(("-", "–", "—", "|", ":")):
        return rest[1:].strip()
    # "Tiago PZK, Myke Towers - Traductor" under an artist field of "Tiago PZK":
    # the stated artist is only the first name in a longer credit, so the whole
    # credit is the prefix and none of it is the song. Accepted only when what
    # follows the artist reads as a credit — punctuation or a joining word — so
    # a track called "Airbag" by an artist called "Air" is left alone.
    if ARTIST_LIST.match(rest):
        for sep in SEPARATORS:
            if sep in rest:
                return rest.split(sep, 1)[1].strip()
    return title


@dataclass(frozen=True)
class Snapshot:
    app: str = ""
    artist: str = ""
    title: str = ""
    album: str = ""
    duration: float = 0.0          # seconds; 0 if unknown
    position: float = 0.0          # seconds at the moment `updated_at`
    updated_at: datetime | None = None  # when that position was reported (UTC)
    playing: bool = False
    ok: bool = False               # a valid session exists
    session_id: str = ""           # immutable platform binding for this reading
    session_ambiguous: bool = False  # duplicate bindings cannot authorize actions
    library_pending: bool = False
    observation_id: str = ""       # one continuous occurrence, including its pending reads
    track_number: int = 0          # 0 if the player did not publish it
    playback_rate: float = 1.0     # media seconds per second of wall time

    @property
    def is_browser(self) -> bool:
        return bool(browser_family(self.app)) or any(h in self.app.lower() for h in BROWSER_HINTS)

    @property
    def is_youtube(self) -> bool:
        parts = self.app.casefold().split(".", 2)
        return (len(parts) >= 2 and parts[0] in {"chrome", "chromium", "msedge"}
                and parts[1] in YOUTUBE_WEB_APPS)

    def norm_artist_title(self) -> tuple[str, str]:
        """Best single guess at artist and title. Used for display and as the
        first lookup candidate."""
        artist, title = self.artist.strip(), self.title
        if not artist and self.is_browser:
            artist, title = split_browser_title(title)
        title = self._track_title(artist, title)
        artist = clean_artist(artist)
        return artist, clean_title(title)

    def _track_title(self, artist: str, title: str) -> str:
        stripped = strip_artist_prefix(clean_artist(artist), strip_artist_prefix(artist, title))
        if stripped != title or not self.is_browser:
            return stripped
        return _browser_credit(artist, title)[1]

    def lookup_candidates(self) -> list[tuple[str, str]]:
        """Artist/title pairs to try, best first.

        Players disagree about what these fields mean, and each interpretation
        is right somewhere:

        - Music apps and YouTube Music state both fields correctly.
        - YouTube states the artist correctly *and* repeats it in the title.
        - SoundCloud puts the uploader's handle in the artist field, so it may
          be a stranger's username while the real artist sits in the title.

        Nothing in the payload says which case applies, so the alternatives are
        ranked rather than guessed between, and the caller stops at the first
        that resolves.
        """
        return [(artist, title) for artist, title, _raw in self.lyrics_candidates()]

    def lyrics_candidates(self) -> list[tuple[str, str, str]]:
        """Legacy projection; production consumers use the complete readings."""
        return [(c.artist.name, c.title, c.raw_title) for c in self.search_candidates()]

    def search_candidates(self) -> list[LookupCandidate]:
        """At most three structural interpretations and three channel aliases."""
        out: list[LookupCandidate] = []
        seen: set[tuple[str, str, str]] = set()

        def add(reading: ArtistReading, title: str) -> None:
            cleaned = clean_title(title)
            key = (reading.name, cleaned, artist_cache_mode(reading))
            if cleaned and key not in seen:
                seen.add(key)
                out.append(LookupCandidate(reading, cleaned, title.strip()))

        artist, title = self.artist, self.title
        if not artist.strip() and self.is_browser:
            artist, title = split_browser_title(title)
        readings = artist_readings(artist, channel_hint=self.is_browser)
        main = readings[0]
        main_title = self._track_title(artist.strip(), title)
        add(main, main_title)
        if self.is_browser:
            split_artist, split_title = _browser_credit(self.artist, self.title)
            if not split_artist:
                split_artist, split_title = split_browser_title(self.title)
            if split_artist:
                add(artist_readings(split_artist, channel_hint=False)[0], split_title)
        # Only the reported channel gets speculative suffix interpretations.
        # The explicit artist in a title is independent evidence.
        for reading in readings[1:]:
            if reading.rule == 'vevo':
                add(reading, strip_artist_prefix(reading.name, main_title))
        add(artist_readings(self.artist, channel_hint=False)[0], self.title)
        for reading in readings[1:]:
            if reading.rule == 'decorated':
                add(reading, strip_artist_prefix(reading.name, main_title))
        return out[:6]

    def track_key(self) -> str:
        return f"{self.app}|{self.artist}|{self.title}"

    def playback_key(self) -> str:
        """Track key plus session binding, without changing saved offset keys."""
        key = self.track_key()
        if self.observation_id:
            return f"{key}|{self.observation_id}"
        return f"{key}|{self.session_id}" if self.session_id else key

    def live_position(self) -> float:
        """Playback position interpolated to now.

        Advance from the last media timestamp at the player's reported speed.
        """
        if not self.ok or self.updated_at is None:
            return 0.0
        pos = self.position
        if self.playing:
            pos += (datetime.now(UTC) - self.updated_at).total_seconds() * self.playback_rate
        if self.duration > 0:
            pos = min(pos, self.duration)
        return max(pos, 0.0)


class SessionReader(ABC):
    """Polls the platform for what is playing and publishes snapshots.

    The reader owns a thread and rebinds `snapshot` whole. Publishing an
    immutable value by one assignment is what lets the render loop read without
    a lock and never see a half-written state.
    """

    def __init__(self, interval: float = 0.5):
        self.interval = interval
        self.snapshot = Snapshot()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="session-reader")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @abstractmethod
    def _run(self) -> None:
        """Poll until `self._stop` is set, assigning to `self.snapshot`."""

    @staticmethod
    def available() -> bool:
        """Whether this reader can work on the machine it is running on."""
        return False

    def read_artwork(self, snapshot: Snapshot | None = None) -> bytes | None:
        """The current track's artwork, if the platform publishes any."""
        return None

    def seek(self, seconds: float, snapshot: Snapshot | None = None) -> bool:
        """Ask the player to jump to a position. False if it will not.

        Watching and controlling are separate permissions here: an overlay
        outside the player can only ask, and whether the request is honoured is
        up to the app. So this reports whether it worked rather than assuming,
        and the caller is expected to carry on unbothered when it did not.
        """
        return False
