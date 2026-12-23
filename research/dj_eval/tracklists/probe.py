"""Offline tracklist feasibility probe. Run with PYTHONPATH=src, python -B this_file."""

import re
from bisect import bisect_right
from collections import Counter

from lyrica.browser_source import BrowserIdentity
from lyrica.library.contract import playback_request, source_track_key
from lyrica.lyrics import Lyrics
from lyrica.sessions.base import Snapshot

STAMP = r"(?:\d+:[0-5]\d:[0-5]\d|\d+:[0-5]\d)"
SKIP = {"id", "unknown", "intro", "outro", "ad", "sponsor", "?"}


def credit(label):
    artist, title = Snapshot(app="chrome.exe", title=label).norm_artist_title()
    if artist and title and not {artist.lower(), title.lower()} & SKIP:
        return artist, title


def parse(text, *, cue=False):
    """Single-file CUE subset, or one timestamped title per line. Keep unknown boundaries."""
    rows = {}
    artist = title = ""
    for line in text.splitlines():
        line = line.strip()
        if cue:
            if line.startswith("TRACK "):
                artist = title = ""
            elif line.startswith("PERFORMER "):
                artist = line[10:].strip('"')
            elif line.startswith("TITLE "):
                title = line[6:].strip('"')
            m = re.fullmatch(r"INDEX 01 (\d+):([0-5]\d):(\d\d)", line)
            if not m or int(m[3]) >= 75:
                continue
            at = int(m[1]) * 60 + int(m[2]) + int(m[3]) / 75
            song = credit(f"{artist} - {title}") if artist and title else None
        else:
            line = re.sub(r"^\d+[.)]\s+", "", line)
            m = re.fullmatch(rf"\[?({STAMP})\]?\s+(.+)", line)
            if m:
                clock, label = m.groups()
            elif m := re.fullmatch(rf"(.+?)\s+\[({STAMP})\]", line):
                label, clock = m.groups()
            else:
                continue
            at = 0
            for field in clock.split(":"):
                at = at * 60 + int(field)
            song = credit(label)
        rows[at] = song if rows.get(at, song) == song else None
    return sorted(rows.items())


def select(rows, t, guard=0):
    i = bisect_right(rows, t, key=lambda row: row[0]) - 1
    if i < 0 or (i > 0 and t - rows[i][0] < guard):
        return None
    if i + 1 < len(rows) and rows[i + 1][0] - t <= guard:
        return None
    return rows[i]


A = ("Aral", "Bruma (Club Mix)")
B = ("Nina feat. Or", "Voces")
C = ("Sol", "Ámbar")
CASES = {
    "description": ("""Tracklist
00:00 Aral - Bruma (Club Mix)
[02:10] Nina feat. Or – Voces (Official Video)
05:00 ID - ID
07:00 Sol — Ámbar
09:00 Aral - Bruma (Club Mix)
11:00 Sponsor - Brand
12:00 Interview - Guest
15:60 Invalid - Seconds
20:00 Outro""", {(0, A), (130, B), (420, C), (540, A)}),
    "paste": ("""01. 00:00 Sol | Ámbar
02) Aral - Bruma (Club Mix) [03:30]
07:00 Nina feat. Or - Voces
10:00 Sur / Brisa
13:00 Luna-Giro
15:00 ???
01:01:20 Sol - Ámbar
No stamp - No clock""",
              {(0, C), (210, A), (420, B), (600, ("Sur", "Brisa")),
               (780, ("Luna", "Giro")), (3680, C)}),
    "cue": ("""FILE "demo.wav" WAVE
 TRACK 01 AUDIO
 PERFORMER "Sol"
 TITLE "Ámbar"
 INDEX 01 00:00:00
 TRACK 02 AUDIO
 PERFORMER "Aral"
 TITLE "Bruma (Club Mix)"
 INDEX 00 02:15:00
 INDEX 01 02:16:30
 TRACK 03 AUDIO
 TITLE "Unknown"
 INDEX 01 06:00:00
 TRACK 04 AUDIO
 PERFORMER "Sol"
 TITLE "Ámbar"
 INDEX 01 70:30:00""", {(0, C), (136.4, A), (4230, C)}),
    "nonmusic": ("""00:00 Intro
00:30 Camera - Setup
03:00 Solar - Workshop
06:30 Interviews
08:00 Outro""", set()),
}


def run():
    for name, (text, expected) in CASES.items():
        rows = parse(text, cue=name == "cue")
        found = {r for r in rows if r[1]}
        print(name, "TP", len(found & expected), "FP", len(found - expected),
              "FN", len(expected - found))

    rows = parse(CASES["description"][0])
    queries = [(-1, None), (0, (0, A)), (420, (420, C)), (129.9, (0, A)),
               (130, (130, B)), (540, (540, A)), (300, (300, None)), (5, (0, A))]
    assert all(select(rows, t) == want for t, want in queries)
    print("seeks passed", len(queries))
    assert parse("0:00 Sol - Luz\n0:00 Mar - Azul") == [(0, None)]
    identity = BrowserIdentity("youtube", "demoVideo01")
    keys = [source_track_key(playback_request(
        Snapshot(app="chrome.exe", artist=a, title=b), identity)) for a, b in (A, B, A)]
    appearances = set(zip(keys, (0, 120, 240), strict=True))
    print("A/B/A source keys", len(set(keys)), "with start", len(appearances))

    # Three 120 s sections, inaccurate chapter marks, 20 s overlaps around each switch.
    # Ground truth follows the stronger vocal, with the crossover at 120 s and 240 s.
    mix = parse("0:00 Aral - Bruma (Club Mix)\n1:52 Sol - Ámbar\n4:05 Aral - Bruma (Club Mix)")
    lyrics = Lyrics(lines=[(t, str(t)) for t in range(0, 240, 3)], synced=True)
    corrected = [(0, A), (120, C), (240, A)]
    for label, marks, guard in (("raw", mix, 0), ("guarded", mix, 10),
                                ("manual", corrected, 0)):
        counts = Counter()
        for t in range(360):
            picked = select(marks, t, guard)
            if not picked:
                counts["hidden"] += 1
            elif picked[1] != (A, C, A)[t // 120]:
                counts["wrong"] += 1
            else:
                counts["correct"] += 1
                if lyrics.line_index_at(t - picked[0]) == lyrics.line_index_at(t % 120):
                    counts["line_correct"] += 1
        assert sum(counts[k] for k in ("correct", "wrong", "hidden")) == 360
        print(label, "seconds", dict(counts))


if __name__ == "__main__":
    run()
