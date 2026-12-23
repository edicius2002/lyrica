"""Compare chapter marks, trailing PCM, and consensus on the same synthetic set."""

from collections import Counter

import numpy as np
from fingerprints.evaluate import LENGTH, PROBE, RATE, N, match, pitches, render
from tracklists.probe import parse, select

from lyrica.lyrics import Lyrics


def run():
    # A/B/A. Each new recording starts mid-song. Equal gain at the transition.
    sections = [(0, 2, 3, 1.04), (18, 7, 5, .96), (36, 2, 2, 1)]
    duration = 54
    variants = {
        (a, b): parse(f"0:00 Aral - Bruma\n0:{a} Sol - Luz\n0:{b} Aral - Bruma")
        for a, b in ((16, 39), (18, 36), (21, 34))
    }
    ids = {("Aral", "Bruma"): 2, ("Sol", "Luz"): 7}
    t = np.arange(duration * RATE) / RATE
    audio = np.random.default_rng(99).normal(0, .04, len(t))
    for start, track, entry, rate in sections:
        lo, hi = max(0, start - 2), min(duration, start + 20)
        region = slice(lo * RATE, hi * RATE)
        x = t[region] - start
        gain = np.ones_like(x)
        if start:
            gain *= np.clip((x + 2) / 4, 0, 1)
        if hi < duration:
            gain *= np.clip((20 - x) / 4, 0, 1)
        audio[region] += gain * render(track, hi - lo, entry + rate * (lo - start), rate)

    catalog = np.stack([pitches(render(i, LENGTH)) for i in range(N)])
    lyrics = Lyrics(lines=[(i * 2.7, str(i)) for i in range(12)], synced=True)
    counts = {case: {k: Counter() for k in ("marks", "audio", "consensus", "guarded")}
              for case in variants}
    for now in range(duration):
        start, track, entry, rate = sections[now // 18]
        expected = lyrics.line_index_at(entry + rate * (now - start))
        found = None
        if now >= PROBE:
            name, offset = match(catalog, audio[(now - PROBE) * RATE:now * RATE])
            if name is not None:
                # The matcher estimates the start. Project forward at 1x here.
                found = (name, offset + PROBE)
        for case, marks in variants.items():
            mark, song = select(marks, now)
            chapter = (ids[song], now - mark)
            agreed = found if found and found[0] == chapter[0] else None
            guarded = agreed if select(marks, now, guard=PROBE/2) else None
            for tally, result in zip(
                    counts[case].values(), (chapter, found, agreed, guarded), strict=True):
                if result is None:
                    tally["hidden"] += 1
                elif result[0] != track:
                    tally["wrong_track"] += 1
                elif lyrics.line_index_at(result[1]) != expected:
                    tally["wrong_line"] += 1
                else:
                    tally["correct_line"] += 1
    for case, results in counts.items():
        for key, tally in results.items():
            assert sum(tally.values()) == duration
            print(case, key, dict(tally))


if __name__ == "__main__":
    run()
