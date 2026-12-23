"""Offline DJ clock experiment. Run from repo root with PYTHONPATH=src."""

from itertools import pairwise
from math import isclose
from random import Random
from statistics import median, quantiles

from lyrica.lyrics import Lyrics
from lyrica.providers import _hybrid_clock


def provider_examples():
    # Reduced timing data from the ACRCloud Music and AudD Enterprise examples.
    # No service is contacted. Labels stand for distinct recordings.
    acr = dict(sample_begin_time_offset_ms=0, sample_end_time_offset_ms=9280,
               db_begin_time_offset_ms=0, db_end_time_offset_ms=9280, play_offset_ms=9040)
    pairs = [(600 + acr[f"sample_{key}_time_offset_ms"] / 1000,
              acr[f"db_{key}_time_offset_ms"] / 1000) for key in ("begin", "end")]
    assert pairs == [(600, 0), (609.28, 9.28)]
    print("ACRCloud example: video/reference pairs", pairs)
    # AudD first two chunks. Do not pick an arbitrary track on a tied score.
    chunks = [(0, [("A", 100, 11), ("B", 100, 371), ("C", 100, 182)]),
              (48, [("A", 100, 59)])]
    matches = [(a, (t1 - t0) / (v1 - v0))
               for (v0, early), (v1, late) in pairwise(chunks)
               for a, _, t0 in early for b, _, t1 in late if a == b]
    assert matches == [("A", 1.0)]
    print("AudD example: 3 tied, consistent across two chunks", matches)


def fit(points):
    # Relative video seconds to recording seconds. A single match assumes 1x.
    slopes = [(y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points)
              for x2, y2 in points[i + 1:] if x2 - x1 >= 15]
    rate = median(slopes) if slopes else 1.0
    offset = median(y - x * rate for x, y in points)
    return offset, rate


def trial(name, original):
    # Same observations for all approaches. A track starts 37 s into the
    # recording. Each new estimate can only use observations already received.
    errors = {key: [] for key in ("fixed", "two", "rolling", "reset")}
    correct = dict.fromkeys(errors, 0)
    for seed in range(30):
        rng = Random(seed)
        lyrics = Lyrics(lines=[(3 * i + rng.uniform(-0.7, 0.7), str(i))
                               for i in range(100)], synced=True)
        points = []
        recent = []
        for i in range(1800):
            t = i / 10
            if i % 200 == 0:
                points.append((t, original(t) + rng.uniform(-0.08, 0.08)))
                # Only for independently verified anchors. An isolated bad
                # observation would look like a jump too.
                if recent and abs(points[-1][1] - recent[-1][1] - 20) > 2.4:
                    recent.clear()
                recent.append(points[-1])
                clocks = {"fixed": fit(points[:1]), "two": fit(points[:2]),
                          "rolling": fit(points[-3:]), "reset": fit(recent[-3:])}
            truth = original(t)
            for key, (offset, rate) in clocks.items():
                pos = offset + rate * t
                assert isclose((pos - offset) / rate, t, abs_tol=1e-8)
                errors[key].append(abs(pos - truth))
                correct[key] += lyrics.line_index_at(pos) == lyrics.line_index_at(truth)
    for key, values in errors.items():
        print(f"{name:10} {key:7} line={correct[key]/len(values):6.2%} "
              f"median={median(values):.3f}s p95={quantiles(values,n=100)[94]:.3f}s")


if __name__ == "__main__":
    provider_examples()
    raw = Lyrics(lines=[(i, "") for i in (0, 30, 60)])
    faster = Lyrics(lines=[(37 + i * 1.04, "") for i in (0, 30, 60)])
    assert _hybrid_clock(faster, raw, [(i, i) for i in range(3)]) is None
    print("Existing inter-provider clock rejects +4% as expected.")
    trial("normal", lambda t: 37 + t)
    trial("+4%", lambda t: 37 + 1.04 * t)
    trial("-4%", lambda t: 37 + 0.96 * t)
    trial("ramp", lambda t: 37 + 0.96 * t + 0.08 * t**2 / 360)
    trial("loop", lambda t: 37 + t - (16 if t >= 93 else 0))
