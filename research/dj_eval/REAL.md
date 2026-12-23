# Evaluation with recorded DJ sets

The local matcher recovered known positions in the reference material. Identification of unfamiliar tracks requires an independent catalog or recognition service. Track edition and lyric timing require separate validation.

## Audio sources

Two videos originally published on YouTube were available through Wikimedia Commons under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). The evaluation decoded 240p WebM files to 16 kHz mono PCM with VLC, resampled the signals to 4096 Hz, and varied pitch and speed together. The repository excludes the media files.

- Agencia LUSA, [DJ Set do padre Guilherme Peixoto, Parque Tejo](https://commons.wikimedia.org/wiki/File:Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_(1080p).webm), 89.58 seconds of audio. [WebM source for tejo.webm](https://upload.wikimedia.org/wikipedia/commons/transcoded/2/27/Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_%281080p%29.webm/Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_%281080p%29.webm.240p.vp9.webm).
- deepbeeptv, [Sala deepbeep #1](https://commons.wikimedia.org/wiki/File:Sala_deepbeep_1_(2013).webm), 215.70 seconds of audio. [WebM source for sala.webm](https://upload.wikimedia.org/wikipedia/commons/transcoded/3/3a/Sala_deepbeep_1_%282013%29.webm/Sala_deepbeep_1_%282013%29.webm.240p.vp9.webm).

The [local experiment](real_video.py) divided the audio into ten 30-second blocks, three from the first video and seven from the second. The reference index contained the first 18 seconds of each block. Each test used an eight-second excerpt at three speeds and an unindexed excerpt from seconds 20–28. A correct match required the correct block and an initial error of at most 250 ms. The 30 positive queries represent ten distinct excerpts.

| Condition | Original matcher | Independent checks on both halves |
| --- | ---: | ---: |
| Original speed | 10/10 correct | 10/10 correct |
| +4% speed | 10/10 correct | 10/10 correct |
| −4% speed | 10/10 correct | 10/10 correct |
| No reference | 4/10 false matches | 2/10 false matches |

Median initial error was 10 ms in each positive group. Independent checks on both halves reduced false positions on this sample. Repeated passages can still generate incorrect positions. The reference audio came from the same videos, so a separate evaluation with original commercial recordings remains necessary.

## External identification and lyrics

The [standard AudD demonstration](https://docs.audd.io/) received both public URLs. For Parque Tejo it returned *Padre Guilherme — Aleluia* at 02:19. The [event listing](https://www.mixesdb.com/w/2023-08-06_-_Padre_Guilherme_%40_World_Youth_Day%2C_Parque_Tejo%2C_Lisbon) opens with a remix of *Hallelujah*. This supports the identification but does not verify the exact second. Sala deepbeep exceeded the endpoint size limit. The original description credits Jaloo's version of *Cobrastyle*.

[LRCLIB](https://lrclib.net/) returned no exact artist and title matches for either recording. Synchronized editions of *Cobrastyle* by Teddybears and Robyn had different durations. End-to-end vocal synchronization remained unverified.

## Additional tracklists

The [tracklist parser](tracklists/probe.py) processed the following published lists without analyzing their audio. Intervals run between consecutive starts and exclude the final track.

| Published list | Parsed timestamps | Median interval | Intervals of 8 seconds or less |
| --- | ---: | ---: | ---: |
| [Armada Music Trance Mix, May 2022](https://www.mixesdb.com/w/2022-05-06_-_Unknown_Artist_-_Armada_Music_Trance_Mix_May_2022) | 17/17 | 273.5 s | 0/16 |
| [DJs From Mars, A State of Dance Music 2020](https://www.mixesdb.com/w/2021-01-13_-_DJs_From_Mars_-_1001Tracklists_A_State_Of_Dance_Music_2020_Megamashup) | 50/50 | 13 s | 13/49 |

In the faster mix, 13 of 49 measurable intervals left at most eight seconds for recognition. Waiting eight seconds after each transition would leave no time to display lyrics for those entries.

The initial parser retained label names on 64 titles. Four control searches with labels and a fixed primary artist returned no LRCLIB results. Removing the labels produced synchronized results for *To The Light*, *Paradise*, and *On My Mind*, and instrumental records for *Sunstroke (Disco Citizens Evolution Mix)*. The parser must preserve remix information. These direct searches bypassed application retries.

## Reproduction and integrated results

Save the sources as `tejo.webm` and `sala.webm` in a common directory. The first script uses NumPy and PyAV for WebM input. To reproduce the original decoding path, provide 16-bit mono PCM files at 16 kHz named `tejo.wav` and `sala.wav`. The first script prefers WAV files. The integrated test requires both WAV files.

```powershell
$env:PYTHONPATH = "src"
python -B research/dj_eval/real_video.py .\samples
python -B research/dj_eval/production_video.py .\samples
```

The integrated index recovered all 30 known positions. It rejected eight unindexed passages and assigned incorrect positions to two. These figures describe individual windows before the consecutive-match requirement. The integrated parser retained all 67 credits and removed 64 trailing labels. Automated tests use simulated responses for paid audio queries.
