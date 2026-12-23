# DJ synchronization evaluation

This evaluation measures track selection and lyric timing separately. A continuous video represents one playback session. Each appearance of a track has its own position and correction. A tracklist can support advance retrieval, while audio evidence relates the set timeline to the underlying recording.

See also the [recorded-video evaluation](REAL.md) and [current DJ controls](../../docs/dj-sets.md).

## Controlled comparison

The [combined test](combined.py) synthesizes a 54-second A/B/A mix with two four-second transitions, mid-recording starts, and playback speeds of 1.04×, 0.96×, and 1×. The louder melody determines the reference track. Ties favor the incoming track. Lyrica's lyric cursor evaluates fictional lines spaced 2.7 seconds apart once per second. Recognition uses the previous eight seconds and projects position at normal speed.

The test repeats the same audio with transition marks at (16, 39), (18, 36), and (21, 34) seconds. The actual transitions occur at 18 and 36 seconds. Each row covers 162 observations of one recording.

| Method | Correct line | Correct track, incorrect line | Incorrect track | No lyrics |
| --- | ---: | ---: | ---: | ---: |
| Tracklist | 24 | 128 | 10 | 0 |
| Audio | 99 | 6 | 27 | 30 |
| Agreement between tracklist and audio | 96 | 5 | 6 | 55 |
| Agreement with lyrics hidden within four seconds of transitions | 78 | 2 | 0 | 82 |

Requiring agreement reduced incorrect-track observations by 21 at the cost of three correct lines relative to audio alone. Suppressing lyrics around every transition reduced coverage substantially. This comparison did not measure the separate two-window confirmation rule used for unlisted tracks.

## Component measurements

- **[Timestamp parsing](tracklists/probe.py).** A single-file CUE yielded 3/3 tracks, pasted text 4/6, and a description 4/4 with one false positive. Unrelated chapters produced two additional false positives. In a separate six-minute mix, shifts of −8 and +5 seconds yielded the correct track for 347/360 seconds and the correct line for 112/360 seconds. All eight seeks passed. Including the start position distinguishes each A/B/A occurrence.
- **[Local recognition](fingerprints/evaluate.py).** A dominant-note matcher identified 70/70 windows with one dominant melody and rejected 10/10 unknown windows. It selected a track in four of ten equal-volume mixtures. The experiment used ten generated melodies and a small catalog. Median computation time was approximately 217 ms per eight-second sample. Commercial recognition accuracy and Panako were outside the experiment.
- **[Word alignment](words/probe.py).** Two fictional songs, 24-word windows, and 30 seeds per case yielded 238/240 resolvable matches within 250 ms at ±80 ms of timestamp noise. At ±400 ms the result fell to 80/240. Both settings rejected all 120 ambiguous or unknown cases. Real vocal transcription requires independent validation.
- **External services.** A single [AudD public example](https://docs.audd.io/) request returned *Everybody Wants To Rule The World* by Tears For Fears at 00:57 in 0.528 seconds. The [AudD Enterprise example](https://docs.audd.io/enterprise/) showed three initial ties and one continuous candidate in the next interval. [ACRCloud metadata](https://docs.acrcloud.com/reference/identification-api/metadata/music) provides sample and recording intervals. These last two comparisons used published examples only. No user audio was submitted.

## Timing and discontinuities

The [timing simulation](timing.py) uses 30 seeds, three minutes per scenario, and ten evaluations per second. It assumes a known track and accurate position observations every 20 seconds from the initial instant, with uniform ±80 ms noise and no network or capture latency. Values indicate the percentage of observations with the correct active line.

| Scenario | Fixed offset | First two points | Last three points | Last three with reset |
| --- | ---: | ---: | ---: | ---: |
| Normal speed | 98.62% | 92.77% | 98.37% | 98.37% |
| +4% | 21.50% | 91.49% | 96.96% | 96.96% |
| −4% | 21.79% | 91.62% | 97.17% | 97.17% |
| Gradual change from −4% to +4% | 60.29% | 48.67% | 94.94% | 94.94% |
| 16-second backward seek | 50.94% | 49.79% | 77.07% | 94.52% |

The simulation resets when observed progress differs from 20 seconds by more than 2.4 seconds. A false observation can trigger the same reset as a seek. DJ alignment requires a separate clock because cross-provider lyric alignment deliberately rejects a 4% variation.

## Reproduction

Use Python 3.11 or later with the project dependencies, NumPy, and Node.js. Run the following offline checks from the repository root.

```powershell
$env:PYTHONPATH = "src"
python -B research/dj_eval/tracklists/probe.py
python -B research/dj_eval/fingerprints/evaluate.py
python -B research/dj_eval/words/probe.py
python -B research/dj_eval/words/probe.py --jitter-ms 400
python -B research/dj_eval/timing.py
python -B research/dj_eval/combined.py
node --test browser/chrome/tests/companion.test.mjs
```

Further evaluation should use authorized, manually annotated mixes with unknown tracks, long transitions, isolated vocals, and unrelated backing tracks. Report correct, mistimed, incorrect-track, and absent lyrics separately, along with latency and cost per hour.
