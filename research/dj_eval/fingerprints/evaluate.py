"""Local melody matching baseline on generated PCM, not Panako or an audio capture.

Run with Python 3.11+ and NumPy. Each 8 s probe is synthesized independently at
its requested tempo and key. The matcher receives only samples. It votes for the
reference offset with the most agreeing dominant notes, allowing transposition
and tempo drift. This small-catalog baseline is intentionally exhaustive.
"""
from time import perf_counter

import numpy as np

RATE, STEP, WINDOW = 4096, 0.05, 0.125
N, LENGTH, PROBE = 10, 26, 8


def render(track, length, start=0, speed=1, shift=0):
    rng = np.random.default_rng(track)
    t = np.arange(length * RATE) / RATE
    position = start + speed * t
    beat = rng.uniform(0.37, 0.56)
    # Shared scale, original melodies, overlapping higher harmonics and a bass.
    score = rng.choice([55, 57, 59, 60, 62, 64, 65, 67, 69, 71, 72], 200)
    notes = score[(position / (beat * 0.75)).astype(int)]
    freq = 440 * 2 ** ((notes + shift - 69) / 12)
    phase = np.cumsum(freq) * (2 * np.pi / RATE)
    lead = np.sin(phase) + 0.3 * np.sin(2 * phase)
    bass = 0.35 * np.sin(2 * np.pi * (98 + track % 6) * t)
    kick = 0.7 * np.sin(2 * np.pi * 70 * t) * np.exp(-20 * (position % beat))
    return lead + bass + kick


def pitches(audio):
    width = round(WINDOW * RATE)
    starts = np.rint(np.arange(0, len(audio) / RATE - WINDOW, STEP) * RATE).astype(int)
    frames = np.lib.stride_tricks.sliding_window_view(audio, width)[starts]
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(width), n=RATE, axis=1))
    peaks = spectrum[:, 150:900].argmax(axis=1) + 150
    return np.rint(69 + 12 * np.log2(peaks / 440)).astype(int)


def match(catalog, audio):
    query = pitches(audio)
    delta = catalog[:, :, None] - query
    track, ref, sample = np.nonzero(np.abs(delta) <= 3)
    key = delta[track, ref, sample] + 3
    size = catalog.shape[1]
    base = (track * 7 + key) * size
    best = np.zeros(N)
    offset = np.zeros(N)
    for speed in np.arange(0.94, 1.061, 0.01):
        start = ref - np.rint(sample * speed).astype(int)
        valid = (start >= 0) & (start + (len(query) - 1) * speed < size)
        counts = np.bincount((base + start)[valid], minlength=N * 7 * size)
        votes = counts.reshape(N, -1)
        score = votes.max(axis=1) / len(query)
        better = score > best
        offset[better] = (votes.argmax(axis=1)[better] % size) * STEP
        best = np.maximum(best, score)
    runner, winner = np.argsort(best)[-2:]
    if best[winner] < 0.35 or best[winner] - best[runner] < 0.08:
        return None, None
    return winner, offset[winner]


def run():
    catalog = np.stack([pitches(render(i, LENGTH)) for i in range(N)])
    cases = [
        ("clean", 1, 0, 0), ("tempo +4%", 1.04, 0, 0),
        ("tempo -4%", 0.96, 0, 0), ("key +2", 1, 2, 0),
        ("tempo +3.7%, key -2", 1.037, -2, 0),
        ("speed +4%", 1.04, 12 * np.log2(1.04), 0),
        ("second track -6dB", 1.04, 0, 0.5),
        ("equal mix", 1, 0, 1), ("unknown", 1, 0, 0),
    ]
    rng = np.random.default_rng(27)
    timings = []
    print("case | correct ID | wrong ID | abstain | median / p95 start error (ms)")
    for label, speed, shift, mix in cases:
        errors, wrong, abstain = [], 0, 0
        for i in range(N):
            start = rng.uniform(1, LENGTH - PROBE - 2)
            target = i + N if label == "unknown" else i
            probe = render(target, PROBE, start, speed, shift)
            if mix:
                probe += mix * render((i + 1) % N, PROBE, 4.87)
            probe += rng.normal(0, 0.04, len(probe))
            before = perf_counter()
            result, pos = match(catalog, probe)
            timings.append(perf_counter() - before)
            if result is None:
                abstain += 1
            elif result != target or label == "equal mix":
                # Any confident single answer in a tie is unsafe for the overlay.
                wrong += 1
            else:
                errors.append(abs(start - pos) * 1000)
        stats = np.rint(np.percentile(errors, [50, 95])).astype(int) if errors else "-"
        print(label, len(errors), wrong, abstain, stats, sep=" | ")
    print(f"Median compute time per {PROBE}s probe: {np.median(timings)*1000:.1f} ms")


if __name__ == "__main__":
    run()
