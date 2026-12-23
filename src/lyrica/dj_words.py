"""Anchor a known recording to timed words in an authorized mix transcript."""

from collections import defaultdict
from statistics import median

from lyrica.lyrics import Lyrics
from lyrica.textmatch import fold


def align(lyrics: Lyrics, transcript: list[tuple[float, str]]) -> tuple:
    """Require unique phrases and a consistent tempo within each short window."""
    source = [(start, fold(word)) for row in lyrics.words for start, _, word in row]
    heard = [(start, fold(word)) for start, word in transcript]
    phrases = defaultdict(list)
    for i in range(len(source) - 2):
        key = tuple(w for _, w in source[i:i + 3])
        if all(key):
            phrases[key].append(source[i][0])
    votes = []
    for i in range(len(heard) - 2):
        key = tuple(w for _, w in heard[i:i + 3])
        times = phrases.get(key, ())
        if len(times) == 1:
            votes.append((heard[i][0], times[0]))
    anchors = []
    # Fit from unique word triples. Repeated hooks alone cannot locate a verse.
    for start in range(0, len(votes), 12):
        window = votes[start:start + 16]
        if len(window) < 6:
            break
        rates = [(v - y) / (u - x) for i, (x, y) in enumerate(window)
                 for u, v in window[i+1:] if u - x >= 2]
        if not rates or not .88 <= (rate := median(rates)) <= 1.12:
            continue
        offset = median(y - rate * x for x, y in window)
        good = [x for x, y in window if abs(offset + rate * x - y) <= .20]
        if len(good) < max(6, .7 * len(window)) or good[-1] - good[0] < 2:
            continue
        for x in (good[0], good[-1]):
            if not anchors or x > anchors[-1][0]:
                anchors.append((x, offset + rate * x))
    return tuple(anchors)
