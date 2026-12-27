"""Summarize Lyrica logs locally with Python 3.11 or newer.

    journalctl --user -u lyrica-library -o cat | python research/latency.py
    python research/latency.py lyrica.log

Provider samples cover completed attempts, including late replies. A deadline
event measures the coordinator's wait and never counts as a second attempt.
Duration bands use track seconds, with both 60 and 600 in the middle band.
Playback samples measure the card and lyrics independently. The path reflects
what the desktop knew when it displayed that stage. A lyrics event with a
card timestamp also measures the delay from card to lyrics.
"""

import argparse
import re
import sys
from collections import Counter, defaultdict
from contextlib import nullcontext
from pathlib import Path
from statistics import median, quantiles

_PROVIDER = re.compile(
    r"\bprovider lookup provider=(community-ttml|lrclib|musixmatch|netease|other) "
    r"elapsed_ms=(\d{1,10}) result=(hit|no_match|retryable|unavailable) "
    r'duration_band=(unknown|lt60|60-600|gt600)(?=\s|"|$)')
_PLAYBACK = re.compile(
    r"\bplayback latency source="
    r"(spotify|youtube|youtube_music|soundcloud|instagram|browser|other|dj) "
    r"path=(local_cache|pi|search|local|dj|library) stage=(card|lyrics) "
    r'elapsed_ms=(\d{1,10})(?: card_ms=(\d{1,10}))?(?=\s|"|$)')


def _stats(samples):
    # Linear interpolation within the observed range. One sample has no spread.
    p95 = quantiles(samples, n=100, method="inclusive")[94] if len(samples) > 1 else samples[0]
    return len(samples), f"{median(samples):.1f}", f"{p95:.1f}"


def report(lines):
    """Yield tab-separated rows without echoing arbitrary journal fields."""
    attempts = defaultdict(list)
    outcomes = defaultdict(Counter)
    playback = defaultdict(list)
    for line in lines:
        if match := _PROVIDER.search(line):
            provider, elapsed, result, band = match.groups()
            attempts[provider, band].append(int(elapsed))
            outcomes[provider, band][result] += 1
        elif match := _PLAYBACK.search(line):
            source, path, stage, elapsed, card = match.groups()
            playback[source, path, stage].append(int(elapsed))
            if stage == "lyrics" and card and int(card) <= int(elapsed):
                playback[source, path, "card_to_lyrics"].append(int(elapsed) - int(card))

    if attempts:
        kinds = ("hit", "no_match", "retryable", "unavailable")
        yield ("provider", "duration_band", "samples", "p50_ms", "p95_ms", *kinds)
        for key, samples in sorted(attempts.items()):
            yield (*key, *_stats(samples), *(outcomes[key][k] for k in kinds))
    if playback:
        yield ("source", "path", "stage", "samples", "p50_ms", "p95_ms")
        for key, samples in sorted(playback.items()):
            yield (*key, *_stats(samples))
    if not attempts and not playback:
        yield ("No Lyrica latency samples found.",)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("log", type=Path, nargs="?", help="UTF-8 log, defaults to stdin")
    args = parser.parse_args(argv)
    source = (args.log.open(encoding="utf-8", errors="replace") if args.log
              else nullcontext(sys.stdin))
    with source as lines:
        for row in report(lines):
            print(*row, sep="\t")


if __name__ == "__main__":
    main()
