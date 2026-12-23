"""Synthetic transcript alignment only. Run from the repo with PYTHONPATH=src.

Each case has 30 variants of two invented songs. Hits require the right song
within 250 ms, drift means a larger time error. A miss abstains despite enough
context, a reject abstains on ambiguous input. The cursor compares Lyrica line
and word indices, including drift cases. No audio or ASR is involved.
"""

from argparse import ArgumentParser
from collections import defaultdict
from itertools import combinations
from math import ceil
from random import Random
from statistics import mean, median

from lyrica.lyrics import Lyrics


def recording(first, second, hook):
    # Two different verses, with two identical occurrences of the hook.
    lines, rows = [], []
    for i, text in enumerate((first + " / " + hook + " / " + second + " / " + hook).split(" / ")):
        t = 3.0 * i
        lines.append((t, text))
        rows.append([(t + j / 2, t + j / 2 + .42, w) for j, w in enumerate(text.split())])
        assert len(rows[-1]) == 6
    return Lyrics(lines=lines, words=rows, synced=True)


CATALOG = {
    "mar": recording(
        "un puerto de cristal sin barcos / las olas guardan nombres bajo tierra / "
        "tu voz dibuja islas de tinta / sobre los mapas de mi casa",
        "las piedras cuentan gotas de lluvia / la espuma salta sobre las rocas / "
        "mi faro duerme junto al muelle / mis ojos buscan luces de cobre",
        "abre la puerta de mi casa / que traigo luna sobre los hombros / "
        "abre la puerta de mi casa / que viene viento desde el mar"),
    "tren": recording(
        "corre sin miedo junto al tren / las piedras tiemblan bajo tus botas / "
        "la tarde pinta rayos de cobre / y el reloj pierde otro domingo",
        "una maleta de papel sin cartas / duerme a la sombra del puente / "
        "el sol dibuja sellos de tinta / mi viaje sigue por las nubes",
        "abre la puerta de mi casa / que traigo nieve sobre los hombros / "
        "cruza la calle por la sombra / que ya despierta la ciudad entera"),
}


def align(transcript):
    """Fit song seconds = rate * video seconds + offset using token pairs."""
    fits = []
    for name, song in CATALOG.items():
        starts = defaultdict(list)
        for row in song.words:
            for t, _, token in row:
                starts[token].append(t)
        pairs = [(x, y) for x, token in transcript for y in starts[token]]
        for (x, y), (u, v) in combinations(pairs, 2):
            if u - x < 4:
                continue
            rate = (v - y) / (u - x)
            if not .88 <= rate <= 1.12:
                continue
            # A match consumes each reference word and observation only once.
            votes = {}
            for a, b in pairs:
                if abs(b - y - rate * (a - x)) < .18:
                    votes[b] = a
            if len(votes) < max(7, .52 * len(transcript)):
                continue
            if max(votes.values()) < transcript[-1][0] - 1.6:
                continue
            mx, my = mean(votes.values()), mean(votes)
            slope = sum((a - mx) * (b - my) for b, a in votes.items()) / sum(
                (a - mx) ** 2 for a in votes.values())
            fits.append((len(votes), name, slope, my - mx * slope))
    if not fits:
        return None
    n, name, rate, offset = max(fits)
    end = transcript[-1][0]
    for k, other, r, c in fits:
        if n - k <= 2 and (name != other or abs((rate - r) * end + offset - c) > 1):
            return None  # Unknown singer or repeated hook with no unique anchor.
    return name, rate, offset


def sample(name, start, rate, rng, noise, count=24, video=600):
    words = [w for row in CATALOG[name].words for w in row]
    return [(video + (t - start) / rate + rng.uniform(-noise, noise), token)
            for t, _, token in words[2 * start:2 * start + count]]


def trial(case, seed, noise):
    rng = Random(seed)
    name = "mar" if seed % 2 else "tren"
    other = "tren" if name == "mar" else "mar"
    start = {"hook": 12, "context": 9, "seek": 24}.get(case, 0)
    rate = {"slow": .96, "fast": 1.04, "errors": 1.04}.get(case, 1.)
    heard = sample(name, start, rate, rng, noise)
    expected = name
    if case in ("errors", "heavy"):
        # Drop and substitute disjoint tokens, then add two spurious words.
        n = 4 if case == "errors" else 7
        idx = rng.sample(range(len(heard)), 2 * n)
        heard = [(t, "ruido" if i in idx[n:] else w)
                 for i, (t, w) in enumerate(heard) if i not in idx[:n]]
        heard.extend([(601.23, "oye"), (607.73, "ven")])
    elif case in ("mashup", "duel"):
        bleed = sample(other, 0, rate, rng, noise, video=600.21)
        heard += bleed[::3] if case == "mashup" else bleed
        if case == "duel":
            expected = None
    elif case == "hook":
        expected = None
    elif case == "jump":
        heard = heard[:12] + sample(other, 24, rate, rng, noise, count=12, video=606)
        expected = None
    elif case == "unknown":
        heard = heard[:5] + [(603 + i / 2, w) for i, w in enumerate(
            "la forma de la lluvia sigue tu sombra por el parque hasta la noche".split())]
        expected = None
    prediction = align(sorted(heard))
    if prediction is None:
        return "reject" if expected is None else "miss", None, None
    found, m, b = prediction
    if found != expected:
        return "wrong", None, None
    # Evaluate two seconds beyond the end of the observed phrase.
    t = 600 + 12 / rate + 2 + rng.random() * .4
    actual, estimate = start + rate * (t - 600), m * t + b
    song = CATALOG[name]

    def cursor(pos):
        line = song.line_index_at(pos)
        return line, song.word_index_at(line, pos)

    error = abs(actual - estimate)
    return "hit" if error <= .25 else "drift", error, cursor(actual) == cursor(estimate)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--jitter-ms", type=float, default=80, help="Uniform timing error +/- ms")
    noise = parser.parse_args().jitter_ms / 1000
    print("case         hit drift miss wrong reject  median_ms p95_ms cursor_exact")
    for case in "normal slow fast errors heavy hook context mashup duel unknown jump seek".split():
        outcomes, errors, cursors = zip(
            *(trial(case, seed, noise) for seed in range(30)), strict=True)
        counts = [outcomes.count(k) for k in ("hit", "drift", "miss", "wrong", "reject")]
        ms = sorted(e * 1000 for e in errors if e is not None)
        print(f"{case:12}", *[f"{n:4}" for n in counts], end="  ")
        if ms:
            print(f"{median(ms):8.1f} {ms[ceil(.95 * len(ms)) - 1]:7.1f} "
                  f"{cursors.count(True)}/{len(ms)}")
        else:
            print("-")
