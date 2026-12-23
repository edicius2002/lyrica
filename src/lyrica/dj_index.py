"""Prepare a YouTube mix map offline from an authorized PCM WAV and local tracks."""

import argparse
import io
import json
import os
import wave
from pathlib import Path

import numpy as np
import requests

from lyrica import config, dj

WINDOW = 8
STEP = 4
RATE = 4096
FPS = 20


def read_audio(stream, start, seconds):
    """Bound memory even for sets spanning hours."""
    hz = stream.getframerate()
    if stream.getsampwidth() != 2 or stream.getnchannels() not in (1, 2):
        raise ValueError("Use 16-bit PCM WAV, mono or stereo.")
    stream.setpos(round(start * hz))
    raw = np.frombuffer(stream.readframes(round(seconds * hz)), dtype="<i2")
    mono = raw.reshape(-1, stream.getnchannels()).mean(axis=1)
    return mono, hz


def features(samples, hz):
    """Dominant notes in short frames. Ignore silence rather than voting for a DC peak."""
    frames = int(len(samples) * FPS / hz)
    pcm = np.interp(np.arange(frames * RATE // FPS) * hz / RATE,
                    np.arange(len(samples)), samples)
    starts = np.arange(max(0, frames - 2)) * RATE // FPS
    if not starts.size:
        return np.array([], dtype=int)
    windows = np.lib.stride_tricks.sliding_window_view(pcm, 512)
    result = []
    for i in range(0, len(starts), 256):
        window = windows[starts[i:i+256]] * np.hanning(512)
        spectrum = np.abs(np.fft.rfft(window, n=RATE, axis=1))[:, 150:900]
        peak = spectrum.argmax(axis=1) + 150
        notes = np.rint(69 + 12 * np.log2(peak / 440)).astype(int)
        notes[spectrum.max(axis=1) < 2000] = 0
        result.append(notes)
    return np.concatenate(result)


def catalog(folder):
    tracks = {}
    for path in sorted(folder.glob("*.wav")):
        credit = dj._credit(path.stem)
        if not credit[0]:
            continue
        with wave.open(str(path), "rb") as source:
            tracks[credit] = features(*read_audio(source, 0, 900))
    if not tracks:
        raise ValueError("No 'Artist - Title.wav' reference files found.")
    return tracks


def _vote(tracks, query):
    """Vote on an offset, transposition and rate, then verify both halves."""
    if len(query) < 30 or np.count_nonzero(query) < len(query) * .7:
        return None
    scores = []
    for credit, ref in tracks.items():
        if len(ref) < len(query):
            continue
        delta = ref[:, None] - query
        x, t = np.nonzero((abs(delta) <= 3) & (query > 0))
        base = (delta[x, t] + 3) * len(ref)
        best = (0, 0, 1., 0)
        for pct in range(94, 107):
            rate = pct / 100
            start = x - np.rint(t * rate).astype(int)
            valid = (start >= 0) & (start + round((len(query) - 1) * rate) < len(ref))
            counts = np.bincount((base + start)[valid], minlength=7 * len(ref))
            top = counts.argmax()
            if counts[top] > best[0]:
                best = counts[top], top % len(ref), rate, top // len(ref) - 3
        scores.append((*best, credit))
    if not scores:
        return None
    scores.sort(reverse=True)
    score, offset, rate, shift, credit = scores[0]
    if score < .35 * len(query) or (len(scores) > 1 and score - scores[1][0] < .08 * len(query)):
        return None
    positions = offset + np.rint(np.arange(len(query)) * rate).astype(int)
    same = (query > 0) & ((tracks[credit][positions] - query) == shift)
    if min(np.mean(half) for half in np.array_split(same, 2)) < .3:
        return None
    return (*credit, float(offset) / FPS)


def match(tracks, query):
    """Require two independent halves to agree with the full recording window."""
    result = _vote(tracks, query)
    if result:
        for i, piece in enumerate(np.array_split(query, 2)):
            half = _vote(tracks, piece)
            if (not half or half[:2] != result[:2]
                    or abs(half[2] - result[2] - i * WINDOW / 2) > .25):
                return None
    return result


def audd(samples, hz, token):
    """Optional, explicitly budgeted cloud lookup. No automatic network retries."""
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setparams((1, 2, hz, 0, "NONE", ""))
        clip.writeframes(samples.astype("<i2").tobytes())
    response = requests.post("https://api.audd.io/", data={"api_token": token},
                             files={"file": ("clip.wav", output.getvalue(), "audio/wav")},
                             timeout=15, allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise ValueError("AudD rejected a sample. Check credentials and quota.")
    result = data.get("result")
    if not result:
        return None
    artist, title = result.get("artist"), result.get("title")
    if not artist or not title or any(c in artist + title for c in "\r\n"):
        return None
    pos = 0
    for part in result["timecode"].split(":"):
        pos = pos * 60 + int(part)
    # The provider's position is approximate and quantized to whole seconds.
    return artist, title, max(0, pos - WINDOW)


def chapters(observations, video_id, duration):
    """Only publish runs of compatible hits. Gaps explicitly stop the lyrics."""
    runs = []
    current = []
    for t, result in observations:
        if current:
            prev, (artist, title, pos) = current[-1]
            if (not result or result[:2] != (artist, title)
                    or abs((result[2] - pos) - (t - prev)) > 1):
                if len(current) >= 2:
                    runs.append(current)
                current = []
        if result:
            current.append((t, result))
    if len(current) >= 2:
        runs.append(current)
    if not runs:
        return None
    rows, anchors = {}, {}
    for run in runs:
        start, (artist, title, _) = run[0]
        end = run[-1][0] + WINDOW
        rows[start] = f"{artist} - {title}"
        if end < duration:
            rows[end] = "ID - ID"
        key = dj.Segment(start, end, *dj._credit(rows[start])).key(video_id)
        anchors[key] = [(x, y) for x, (_, _, y) in run]
    text = "\n".join(f"{t // 60}:{t % 60:02d} {rows[t]}" for t in sorted(rows))
    return {"tracklist": text, "anchors": anchors}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_id")
    parser.add_argument("wav", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--references", type=Path, help="Local directory of Artist - Title.wav")
    mode.add_argument("--audd-limit", type=int, help="Send up to N clips to AudD (billable)")
    mode.add_argument("--model", type=Path, help="Local faster-whisper model for timed lyrics")
    args = parser.parse_args(argv)
    if not dj._VIDEO.fullmatch(args.video_id):
        parser.error("Expected an 11-character YouTube video ID.")
    config.load()
    base = dj.directory() / args.video_id
    if args.model:
        if not args.model.is_dir():
            parser.error("Expected a local faster-whisper model directory.")
        from faster_whisper import WhisperModel
        asr = WhisperModel(str(args.model), device="cpu", compute_type="int8",
                           local_files_only=True)
        parts, _ = asr.transcribe(str(args.wav), word_timestamps=True)
        data = [[w.start, w.word.strip()] for part in parts for w in part.words or []
                if w.probability >= .5]
        target = base.with_suffix(".words.json")
    else:
        token = os.environ.get("LYRICA_AUDD_TOKEN", "")
        if args.audd_limit is not None and (not token or args.audd_limit < 2):
            parser.error("Set LYRICA_AUDD_TOKEN and allow at least two requests.")
        tracks = catalog(args.references) if args.references else None
        observations = []
        with wave.open(str(args.wav), "rb") as stream:
            duration = stream.getnframes() / stream.getframerate()
            for start in range(0, int(duration) - WINDOW + 1, STEP):
                if args.audd_limit and len(observations) >= args.audd_limit:
                    break
                audio = read_audio(stream, start, WINDOW)
                result = match(tracks, features(*audio)) if tracks else audd(*audio, token)
                observations.append((start, result))
        data = chapters(observations, args.video_id, duration)
        target = base.with_suffix(".sync.json")
    if not data:
        parser.error("No reliable matches. The previous index is unchanged.")
    payload = json.dumps(data, ensure_ascii=False).encode()
    if len(payload) > 2_000_000:
        parser.error("Index too large.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)
    print(f"Saved {target}")


if __name__ == "__main__":
    main()
