"""Synthetic provider and journal samples. No network or playback required."""

from io import StringIO
from types import SimpleNamespace

import pytest

from lyrica import providers
from lyrica.lyrics import Lyrics, Precision
from lyrica.providers.base import ProviderOutcome
from research import latency


@pytest.mark.parametrize(("seconds", "band"), [
    (0, "unknown"), (59.9, "lt60"), (60, "60-600"), (600, "60-600"), (600.1, "gt600"),
])
def test_provider_latency_records_one_sanitized_attempt(monkeypatch, caplog, seconds, band):
    clock = iter([12.0, 12.125])
    monkeypatch.setattr(providers, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    answer = ProviderOutcome.no_match(reason="private reason")
    source = SimpleNamespace(name="lrclib", lookup=lambda _: answer)
    with caplog.at_level("INFO", logger=providers.__name__):
        _, result = providers._ask_one(source, "private artist", "private title", seconds,
                                       "private album", "private raw title")
    assert result is answer
    assert caplog.messages == [
        f"provider lookup provider=lrclib elapsed_ms=125 result=no_match duration_band={band}"]
    assert "private" not in caplog.text


def test_exception_and_coordinator_timeout_do_not_log_metadata(monkeypatch, caplog):
    def fail(_):
        raise RuntimeError("private request URL")

    source = SimpleNamespace(name="private name", lookup=fail)
    with caplog.at_level("INFO", logger=providers.__name__):
        _, result = providers._ask_one(source, "private artist", "private title", 42, "")
        assert result.reason == "exception"
        # Simulate a worker still running at the deadline without leaving a thread.
        monkeypatch.setattr(providers, "threading", SimpleNamespace(
            Thread=lambda **_: SimpleNamespace(start=lambda: None)))
        _, states = providers._ask_providers("private artist", "private title", 42, "",
                                             provider_list=[source], deadline=0)
    assert states[source.name].reason == "overall_timeout"
    assert "private" not in caplog.text
    assert len(caplog.messages) == 2
    assert caplog.messages[1] == "provider wait result=deadline pending=1 duration_band=lt60"
    assert list(latency.report(caplog.messages))[1][:3] == ("other", "lt60", 1)


def test_replay_has_no_provider_event_or_persisted_path(monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(providers, "CACHE_DIR", tmp_path)
    fake = SimpleNamespace(
        name="lrclib", max_precision=Precision.LINE,
        lookup=lambda _: ProviderOutcome.hit(Lyrics(lines=[(0, "x")], synced=True)))
    monkeypatch.setattr(providers, "PROVIDERS", [fake])
    with caplog.at_level("INFO", logger=providers.__name__):
        assert providers.fetch_lyrics("A", "B", 190)._lookup_path == "search"
        assert providers.fetch_lyrics("A", "B", 190)._lookup_path == "local_cache"
    assert "_lookup_path" not in providers._cache_path("A", "B", 190).read_text(encoding="utf8")
    assert len(caplog.messages) == 1
    assert "result=hit" in caplog.messages[0]


def test_latency_cli_groups_real_log_format_and_ignores_unrelated_text(
        monkeypatch, capsys, tmp_path):
    lines = [
        "Dec 26 10:00:00 host python[123]: INFO:lyrica.providers:provider lookup "
        f"provider=lrclib elapsed_ms={n} result={kind} duration_band=60-600"
        for n, kind in zip([100, 200, 300, 400, 500],
                           ["hit", "hit", "retryable", "no_match", "unavailable"], strict=True)
    ]
    lines += [
        '{"MESSAGE":"provider lookup provider=lrclib elapsed_ms=93 result=hit duration_band=lt60"}',
        "INFO:playback latency source=spotify path=local_cache stage=lyrics elapsed_ms=6 card_ms=2",
        "provider lookup provider=private elapsed_ms=99 result=hit duration_band=lt60",
        "provider wait result=deadline pending=2 duration_band=lt60",
        "private legacy log",
    ]
    capture = "\n".join(lines)
    log = tmp_path / "journal.txt"
    log.write_text(capture, encoding="utf8")
    latency.main([str(log)])
    output = capsys.readouterr().out
    assert "lrclib\t60-600\t5\t300.0\t480.0\t2\t1\t1\t1" in output
    assert "lrclib\tlt60\t1\t93.0\t93.0\t1\t0\t0\t0" in output
    assert "spotify\tlocal_cache\tlyrics\t1\t6.0\t6.0" in output
    assert "spotify\tlocal_cache\tcard_to_lyrics\t1\t4.0\t4.0" in output
    assert "private" not in output
    monkeypatch.setattr("sys.stdin", StringIO(capture))
    latency.main([])
    assert capsys.readouterr().out == output
    assert list(latency.report([])) == [("No Lyrica latency samples found.",)]
