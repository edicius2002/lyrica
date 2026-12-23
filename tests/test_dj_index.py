"""End-to-end indexing of authorized excerpts. No network requests."""
import json
import wave

import numpy as np

from lyrica import dj, dj_index

VIDEO = "abcdefghijk"


def write(path, samples):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(np.asarray(samples * 12000, dtype="<i2").tobytes())


def tune(seed):
    notes = np.random.default_rng(seed).integers(54, 80, size=120)
    freq = 440 * 2 ** ((notes - 69) / 12)
    return np.sin(np.cumsum(np.repeat(freq, 1600)) * (2 * np.pi / 8000))


def test_cli_builds_timed_chapters_from_pcm_and_rejects_unknown_audio(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    refs = tmp_path / "references"
    refs.mkdir()
    a, b = tune(2), tune(7)
    write(refs / "Mar - Luz.wav", a)
    write(refs / "Rio - Viento.wav", b)
    mix = tmp_path / "mix.wav"
    write(mix, np.concatenate([a[32000:160000], np.zeros(128000), b[48000:176000]]))
    dj_index.main([VIDEO, str(mix), "--references", str(refs)])
    songs = dj.load(VIDEO, "DJ mix", 48)
    assert [song.title for song in songs] == ["Luz", "", "Viento"]
    assert abs(songs[0].position(8) - 12) < .20
    assert abs(songs[2].position(40) - 14) < .20
    assert json.loads((dj.directory() / f"{VIDEO}.sync.json").read_text())["anchors"]


def test_an_unconfirmed_id_does_not_generate_a_chapter():
    assert dj_index.chapters([(0, ("Mar", "Luz", 0)), (4, None)], VIDEO, 12) is None


def test_cloud_mode_enforces_the_explicit_clip_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    calls = []

    def post(url, **kw):
        assert url == "https://api.audd.io/" and not kw["allow_redirects"]
        assert kw["files"]["file"][1][:4] == b"RIFF"
        calls.append(url)
        result = dict(artist="Artist", title="Song", timecode=f"00:{len(calls)*4+14}")
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: dict(status="success", result=result))

    monkeypatch.setenv("LYRICA_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("LYRICA_AUDD_TOKEN", "fake")
    monkeypatch.setattr(dj_index.requests, "post", post)
    mix = tmp_path / "mix.wav"
    write(mix, tune(5))
    dj_index.main([VIDEO, str(mix), "--audd-limit", "2"])
    assert len(calls) == 2
    songs = dj.load(VIDEO, "DJ mix", 24)
    assert songs[0].position(1) == 11
    assert not songs[1].title
