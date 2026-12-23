"""Offline localization with two CC BY 3.0 videos. See REAL.md for credits.

Run with Python, NumPy and PyAV. Provide a directory containing tejo.webm
and sala.webm or mono 16-bit WAV exports of those files. No network or output files.
"""

from argparse import ArgumentParser
from pathlib import Path
from statistics import median

import numpy as np
from fingerprints.evaluate import PROBE, RATE, N, match, pitches


def consistent(catalog, probe, found, pos):
    """Cross-check both halves against the full query, allowing 4% drift."""
    if found is None:
        return False
    for start in (0, PROBE // 2):
        part = probe[start * RATE:(start + PROBE // 2) * RATE]
        ref, anchor = match(catalog, part)
        if ref != found or abs(anchor - pos - start) > .25:
            return False
    return True


def decode(path):
    if path.with_suffix(".wav").is_file():
        import wave

        with wave.open(str(path.with_suffix(".wav")), "rb") as source:
            assert source.getnchannels() == 1 and source.getsampwidth() == 2
            freq = source.getframerate()
            pcm = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
            print(path.stem, freq, round(len(pcm) / freq, 3), "s")
            return np.interp(np.arange(0, len(pcm), freq / RATE), np.arange(len(pcm)), pcm)
    import av

    with av.open(str(path)) as source:
        stream = source.streams.audio[0]
        conv = av.AudioResampler(format="fltp", layout="mono", rate=RATE)
        chunks = [piece.to_ndarray().ravel() for frame in source.decode(stream)
                  for piece in conv.resample(frame)]
        chunks.extend(piece.to_ndarray().ravel() for piece in conv.resample(None))
        pcm = np.concatenate(chunks)
        print(path.name, source.streams.video[0].codec_context.name,
              stream.codec_context.name, round(len(pcm) / RATE, 3), "s")
        return pcm


def run(folder):
    # 30 s blocks. First 18 seconds indexed. Seconds 20-28 never indexed.
    # Each label is a video/block pair, NOT a commercial song ID.
    blocks = []
    for key, count in (("tejo", 3), ("sala", 7)):
        data = decode(folder / (key + ".webm"))
        for i in range(count):
            pcm = data[30 * i * RATE:30 * (i + 1) * RATE]
            assert len(pcm) >= 28 * RATE
            blocks.append((key, 30 * i, pcm))
    assert len(blocks) == N
    catalog = np.stack([pitches(pcm[:18 * RATE]) for _, _, pcm in blocks])
    for label, rate in (("same", 1), ("faster", 1.04), ("slower", .96), ("unindexed", 1)):
        stats, checked = [], []
        for i, (key, base, pcm) in enumerate(blocks):
            offset = 20 if label == "unindexed" else 2.17 + .51 * i
            t = offset * RATE + np.arange(PROBE * RATE) * rate
            # Resampling changes pitch and speed together.
            probe = np.interp(t, np.arange(len(pcm)), pcm)
            found, pos = match(catalog, probe)
            error = abs(pos - offset) if found == i and label != "unindexed" else None
            verdict = ("abstain" if found is None else "wrong" if error is None else
                       "late/early" if error > .25 else "hit")
            stats.append((verdict, error))
            if consistent(catalog, probe, found, pos):
                checked.append(verdict)
            print(label, key, round(base + offset, 2), verdict,
                  round(error, 3) if error is not None else "-")
        errors = [e for _, e in stats if e is not None]
        print(label, {k: sum(v == k for v, _ in stats)
                      for k in ("hit", "late/early", "wrong", "abstain")},
              "median seconds on correct ID", round(median(errors), 3) if errors else "-")
        print("after checking both halves:", len(checked), "accepted,",
              checked.count("hit"), "correct")


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder)
