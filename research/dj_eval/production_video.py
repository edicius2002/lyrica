"""Replay the real WAV experiment against Lyrica's production indexer."""

import wave
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

import numpy as np

from lyrica import dj_index


def run(folder):
    catalog, queries = {}, []
    for video, count in (("tejo", 3), ("sala", 7)):
        with wave.open(str(folder / f"{video}.wav"), "rb") as stream:
            for i in range(count):
                raw, hz = dj_index.read_audio(stream, i * 30, 30)
                label = (video, str(i))
                catalog[label] = dj_index.features(raw[:18 * hz], hz)
                for case, rate in (("normal", 1), ("slower", .96),
                                   ("faster", 1.04), ("outside", 1)):
                    start = 20 if case == "outside" else 2.17 + .51 * (len(catalog) - 1)
                    times = start * hz + np.arange(8 * hz) * rate
                    pcm = np.interp(times, np.arange(len(raw)), raw)
                    queries.append((case, label, start, dj_index.features(pcm, hz)))
    stats = Counter()
    for case, label, start, query in queries:
        result = dj_index.match(catalog, query)
        if not result:
            verdict = "abstain"
        elif case == "outside" or result[:2] != label or abs(result[2] - start) > .25:
            verdict = "wrong"
        else:
            verdict = "hit"
        stats[case, verdict] += 1
    print(stats)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder)
