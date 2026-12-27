"""Provider cascade: ranking, early exit and cache supersession (offline).

Fake providers stand in for real sources so the ordering rules can be tested
without a network. Placeholder text only — nothing here is a real lyric.
"""
import queue
import time
from types import SimpleNamespace

import pytest

from lyrica import providers
from lyrica.lyrics import Lyrics, Precision
from lyrica.providers.base import OutcomeKind, ProviderOutcome
from lyrica.providers.identity import SongQuery
from lyrica.providers.musixmatch import MusixmatchProvider


def synced(source: str = "fake") -> Lyrics:
    return Lyrics(lines=[(0.0, "first"), (1.0, "second")], synced=True, source=source)


def plain(source: str = "fake") -> Lyrics:
    return Lyrics(plain="first\nsecond", synced=False, source=source)


def instrumental(source: str = "fake", *, exact: bool = True) -> Lyrics:
    return Lyrics(instrumental=True, source=source, exact=exact)


class Fake:
    """A provider that answers with whatever it was handed, and counts calls."""

    def __init__(self, name: str, result: Lyrics | None,
                 ceiling: Precision = Precision.LINE, delay: float = 0.0):
        self.name = name
        self.result = result
        self.max_precision = ceiling
        self.delay = delay
        self.calls = 0

    def fetch(self, artist, title, duration=0.0, album=""):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return self.result


class Exploding:
    name = "exploding"
    max_precision = Precision.LINE

    def __init__(self):
        self.calls = 0

    def fetch(self, artist, title, duration=0.0, album=""):
        self.calls += 1
        raise RuntimeError("provider is broken")


class Recovers:
    """Fails transiently, then returns the configured usable result."""

    def __init__(self, name: str, result: Lyrics,
                 ceiling: Precision = Precision.LINE):
        self.name = name
        self.result = result
        self.max_precision = ceiling
        self.calls = 0

    def fetch(self, artist, title, duration=0.0, album=""):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("temporary failure")
        return self.result


class Outcomes:
    """A provider whose explicit outcomes change between attempts."""

    def __init__(self, name: str, *outcomes: ProviderOutcome,
                 ceiling: Precision = Precision.LINE):
        self.name = name
        self.outcomes = list(outcomes)
        self.max_precision = ceiling
        self.calls = 0

    def lookup(self, query):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        return outcome


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(providers, "CACHE_DIR", tmp_path)


def use(monkeypatch, *provider_list):
    monkeypatch.setattr(providers, "PROVIDERS", list(provider_list))
    return provider_list


# --- precision model --------------------------------------------------------

def test_precision_is_ordered():
    assert Precision.NONE < Precision.PLAIN < Precision.LINE < Precision.WORD


def test_precision_reflects_content():
    assert synced().precision is Precision.LINE
    assert plain().precision is Precision.PLAIN
    assert Lyrics().precision is Precision.NONE


def test_synced_flag_without_lines_is_not_line_precision():
    # A source can claim sync and return nothing parseable.
    assert Lyrics(synced=True, lines=[]).precision is Precision.NONE


def test_only_synced_and_exact_instrumentals_are_definitive():
    assert synced().is_definitive
    assert instrumental().is_definitive
    assert not plain().is_definitive
    assert not Lyrics().is_definitive


def test_a_fuzzy_instrumental_is_not_definitive():
    # A loose search reaches for the nearest thing it can find, and karaoke
    # uploads sit next to the songs they came from. Ending the search on one
    # would report a song as instrumental while another source had its lyrics.
    assert not instrumental(exact=False).is_definitive


# --- ranking ----------------------------------------------------------------

def test_a_later_synced_answer_beats_an_earlier_plain_one(monkeypatch):
    first, second = use(monkeypatch, Fake("plainy", plain()), Fake("syncy", synced()))
    result = providers.fetch_lyrics("A", "B")
    assert result.precision is Precision.LINE
    assert result.source == "fake"
    assert first.calls == 1 and second.calls == 1


def test_a_definitive_answer_ends_the_wait(monkeypatch):
    # Sources are asked together, so the early exit stops the search *waiting*
    # rather than stops it asking — the requests are already out. What it
    # guarantees is that a track with a word-level answer does not sit behind
    # a slower source that could not have improved on it.
    first, _slow = use(monkeypatch, Fake("syncy", synced()),
                       Fake("slow", synced(), delay=2.0))
    started = time.perf_counter()
    result = providers.fetch_lyrics("A", "B")
    elapsed = time.perf_counter() - started
    assert result.precision is Precision.LINE
    assert first.calls == 1
    assert elapsed < 1.0, f"waited {elapsed:.1f}s for a source it did not need"


def test_an_exact_instrumental_ends_the_wait(monkeypatch):
    # The track having no lyrics is a complete answer; waiting on would only
    # invite a weaker source to supply some.
    use(monkeypatch, Fake("inst", instrumental()),
        Fake("slow", synced(), delay=2.0))
    started = time.perf_counter()
    result = providers.fetch_lyrics("A", "B")
    assert result.instrumental
    assert time.perf_counter() - started < 1.0


def test_sources_are_asked_at_the_same_time(monkeypatch):
    # The whole point: two slow sources cost one wait, not two. Asked in turn
    # these measured 1508 ms and then 3208 ms more for one real track.
    use(monkeypatch, Fake("slow-a", None, delay=0.6),
        Fake("slow-b", synced(), delay=0.6))
    started = time.perf_counter()
    providers.fetch_lyrics("A", "B")
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"{elapsed:.2f}s looks sequential"


def test_a_fuzzy_instrumental_does_not_stop_the_search(monkeypatch):
    # Found live: LRCLIB's fuzzy search returned an instrumental record for a
    # song that plainly has lyrics, which silently ended the cascade.
    _, second = use(monkeypatch,
                    Fake("guessy", instrumental(exact=False)),
                    Fake("better", synced()))
    result = providers.fetch_lyrics("A", "B")
    assert second.calls == 1, "a guessed instrumental must not end the search"
    assert result.precision is Precision.LINE


def test_plain_is_kept_when_nothing_better_exists(monkeypatch):
    use(monkeypatch, Fake("plainy", plain()), Fake("empty", None))
    result = providers.fetch_lyrics("A", "B")
    assert result.precision is Precision.PLAIN


def test_all_misses_return_none(monkeypatch):
    use(monkeypatch, Fake("a", None), Fake("b", None))
    assert providers.fetch_lyrics("A", "B") is None


def test_a_broken_provider_does_not_deny_the_track(monkeypatch):
    boom = Exploding()
    use(monkeypatch, boom, Fake("good", synced()))
    result = providers.fetch_lyrics("A", "B")
    assert boom.calls == 1
    assert result.precision is Precision.LINE


# --- caching ----------------------------------------------------------------

def test_a_definitive_result_is_served_from_cache(monkeypatch):
    (only,) = use(monkeypatch, Fake("syncy", synced()))
    providers.fetch_lyrics("A", "B")
    providers.fetch_lyrics("A", "B")
    assert only.calls == 1


def test_a_miss_is_cached_too(monkeypatch):
    (only,) = use(monkeypatch, Fake("none", None))
    assert providers.fetch_lyrics("A", "B") is None
    assert providers.fetch_lyrics("A", "B") is None
    assert only.calls == 1, "a known-empty answer must not be re-fetched"


def test_a_new_provider_supersedes_a_cached_plain_hit(monkeypatch):
    (weak,) = use(monkeypatch, Fake("plainy", plain()))
    assert providers.fetch_lyrics("A", "B").precision is Precision.PLAIN

    # A better source appears; the weak cached answer must not shadow it.
    use(monkeypatch, weak, Fake("syncy", synced()))
    assert providers.fetch_lyrics("A", "B").precision is Precision.LINE


def test_a_new_provider_supersedes_a_cached_miss(monkeypatch):
    (empty,) = use(monkeypatch, Fake("none", None))
    assert providers.fetch_lyrics("A", "B") is None

    use(monkeypatch, empty, Fake("syncy", synced()))
    assert providers.fetch_lyrics("A", "B") is not None


def test_an_unchanged_provider_set_does_not_re_query_a_plain_hit(monkeypatch):
    (weak,) = use(monkeypatch, Fake("plainy", plain()))
    providers.fetch_lyrics("A", "B")
    providers.fetch_lyrics("A", "B")
    assert weak.calls == 1, "nothing new could beat it, so nothing should be spent"


def test_a_corrupt_cache_entry_is_replaced(monkeypatch):
    (only,) = use(monkeypatch, Fake("syncy", synced()))
    providers.fetch_lyrics("A", "B")
    path = providers._cache_path("A", "B", 0.0)
    path.write_text("{not json", encoding="utf-8")
    assert providers.fetch_lyrics("A", "B").precision is Precision.LINE
    assert only.calls == 2


def test_a_provider_exception_is_not_cached_as_a_permanent_miss(monkeypatch):
    recovering = Recovers("recovering", synced())
    use(monkeypatch, recovering)

    assert providers.fetch_lyrics("A", "B") is None
    assert providers.fetch_lyrics("A", "B") is not None
    assert recovering.calls == 2


def test_a_failed_upgrade_cannot_replace_a_usable_cached_hit(monkeypatch):
    (old,) = use(monkeypatch, Fake("old", plain("old"), Precision.PLAIN))
    first = providers.fetch_lyrics("A", "B")

    old.result = None
    use(monkeypatch, old, Exploding())
    second = providers.fetch_lyrics("A", "B")

    assert second.plain == first.plain
    assert second.source == "old"


def test_an_unavailable_provider_obeys_its_retry_time(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(providers, "_wall_time", lambda: now[0], raising=False)
    source = Outcomes(
        "limited",
        ProviderOutcome.unavailable(reason="rate_limit", retry_after=60.0),
        ProviderOutcome.hit(synced()),
    )
    use(monkeypatch, source)

    assert providers.fetch_lyrics("A", "B") is None
    now[0] += 59.0
    assert providers.fetch_lyrics("A", "B") is None
    assert source.calls == 1
    now[0] += 2.0
    assert providers.fetch_lyrics("A", "B") is not None
    assert source.calls == 2


def test_a_confirmed_miss_expires(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(providers, "_wall_time", lambda: now[0], raising=False)
    source = Outcomes(
        "empty",
        ProviderOutcome.no_match(reason="empty_search"),
        ProviderOutcome.hit(synced()),
    )
    use(monkeypatch, source)

    assert providers.fetch_lyrics("A", "B") is None
    now[0] += providers.CONFIRMED_MISS_TTL_S - 1
    assert providers.fetch_lyrics("A", "B") is None
    assert source.calls == 1
    now[0] += 2
    assert providers.fetch_lyrics("A", "B") is not None


def test_repeated_transient_failures_back_off_but_remain_recoverable(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(providers, "_wall_time", lambda: now[0], raising=False)
    source = Outcomes(
        "flaky",
        ProviderOutcome.retryable(reason="timeout"),
        ProviderOutcome.retryable(reason="timeout"),
        ProviderOutcome.hit(synced()),
    )
    use(monkeypatch, source)

    assert providers.fetch_lyrics("A", "B") is None
    assert providers.fetch_lyrics("A", "B") is None  # one immediate recovery chance
    now[0] += providers.RETRY_BACKOFF_INITIAL_S - 1
    assert providers.fetch_lyrics("A", "B") is None
    assert source.calls == 2
    now[0] += 2
    assert providers.fetch_lyrics("A", "B") is not None
    assert source.calls == 3


def test_a_word_provider_failure_does_not_exhaust_quality_recovery(monkeypatch):
    word_source = Outcomes(
        "worder",
        ProviderOutcome.retryable(reason="timeout"),
        ProviderOutcome.hit(Lyrics(
            lines=[(0.0, "word")],
            words=[[(0.0, 0.5, "word")]],
            synced=True,
            source="worder",
        )),
        ceiling=Precision.WORD,
    )
    line_source = Outcomes(
        "liner", ProviderOutcome.hit(synced("liner")), ceiling=Precision.LINE)
    use(monkeypatch, word_source, line_source)

    assert providers.fetch_lyrics("A", "B").precision is Precision.LINE
    assert providers.fetch_lyrics("A", "B").precision is Precision.WORD
    assert word_source.calls == 2


def test_a_legacy_miss_revisits_only_one_provider_per_play(tmp_path, monkeypatch):
    import json

    first = Outcomes("first", ProviderOutcome.no_match())
    second = Outcomes("second", ProviderOutcome.no_match())
    use(monkeypatch, first, second)
    path = providers._cache_path("A", "B", 0.0)
    path.write_text(json.dumps({
        "v": 11,
        "miss": True,
        "asked": ["first", "second"],
    }), encoding="utf-8")

    assert providers.fetch_lyrics("A", "B") is None
    assert first.calls + second.calls == 1
    assert providers.fetch_lyrics("A", "B") is None
    assert first.calls + second.calls == 2


def test_incompatible_versions_do_not_share_one_cache_entry(monkeypatch):
    class Versioned:
        name = "versioned"
        max_precision = Precision.LINE

        def __init__(self):
            self.calls = 0

        def lookup(self, query):
            self.calls += 1
            return ProviderOutcome.hit(synced(query.raw_title))

    source = Versioned()
    use(monkeypatch, source)

    live = providers.fetch_lyrics(
        "Artist", "Song", 200.0, raw_title="Song (Live)")
    remix = providers.fetch_lyrics(
        "Artist", "Song", 200.0, raw_title="Song (Club Remix)")

    assert live.source == "Song (Live)"
    assert remix.source == "Song (Club Remix)"
    assert source.calls == 2


def test_cache_identity_is_case_insensitive_like_its_stable_path(monkeypatch):
    source = Outcomes("source", ProviderOutcome.hit(synced()))
    use(monkeypatch, source)

    assert providers.fetch_lyrics("Artist", "Song", 200.0) is not None
    assert providers.fetch_lyrics("artist", "song", 200.0) is not None

    assert source.calls == 1


# --- candidates -------------------------------------------------------------

def test_candidates_share_one_deadline_and_still_read_later_cache_hits(monkeypatch):
    use(monkeypatch, Fake("x", synced()))
    providers.fetch_lyrics("A", "cached")
    source, = use(monkeypatch, Fake("x", None))
    now, waits = 100.0, []

    class TimedQueue(queue.Queue):
        def get(self, *, timeout):
            nonlocal now
            # Wait for the offline fake to finish, then simulate delivery
            # in 11.98 s or a stall that spends the last 20 ms.
            answer = super().get(timeout=3)
            waits.append(timeout)
            if len(waits) == 1:
                now += 11.98
                return answer
            now += timeout
            raise queue.Empty

    monkeypatch.setattr(providers, "time", SimpleNamespace(
        monotonic=lambda: now, perf_counter=time.perf_counter))
    monkeypatch.setattr(providers, "queue", SimpleNamespace(Queue=TimedQueue, Empty=queue.Empty))
    result = providers.fetch_for_candidates([
        ("A", "miss"), ("A", "stalled"), ("A", "skipped"), ("A", "cached"),
    ])
    assert waits == pytest.approx([12.0, 0.02])
    assert source.calls == 2
    assert result.queried == ("A", "cached")
    assert not providers._cache_path("A", "skipped", 0).exists()
    state = providers.read_entry(providers._cache_path("A", "stalled", 0)).states["x"]
    assert state.kind is OutcomeKind.RETRYABLE
    assert state.reason == "overall_timeout"


@pytest.mark.parametrize("status, reason", [(404, "no_track"), (200, "missing_track_data")])
def test_musixmatch_distinguishes_explicit_miss_from_empty_matcher(monkeypatch, status, reason):
    provider = MusixmatchProvider()
    monkeypatch.setattr(provider, "_token_outcome", lambda: ("token", None))
    monkeypatch.setattr(provider, "_call", lambda *args: {
        "message": {"header": {"status_code": status}, "body": {}}})
    result = provider.lookup(SongQuery("A", "B", 200.0))
    assert result.kind is OutcomeKind.NO_MATCH
    assert result.reason == reason


def test_candidates_prefer_the_best_reading_not_the_first(monkeypatch):
    # The first reading of the metadata finds only plain text; a later reading
    # finds synced lyrics, and that is the one worth showing.
    answers = {("A", "weak"): plain(), ("A", "strong"): synced()}
    use(monkeypatch, Fake("x", None))
    monkeypatch.setattr(providers, "fetch_lyrics",
                        lambda a, t, d=0.0, al="", *, deadline=None: answers.get((a, t)))
    result = providers.fetch_for_candidates([("A", "weak"), ("A", "strong")])
    assert result.precision is Precision.LINE


def test_candidates_stop_at_a_definitive_answer(monkeypatch):
    seen = []
    # Word level, because the real provider list contains a word-capable source
    # and a line-level answer therefore leaves something worth looking for.
    word_level = Lyrics(lines=[(0.0, "a")], words=[[(0.0, 0.5, "a")]],
                        synced=True, voices=["v1", "v2"])

    def fake_fetch(artist, title, duration=0.0, album="", *, deadline=None):
        seen.append(title)
        return word_level if title == "strong" else None

    monkeypatch.setattr(providers, "fetch_lyrics", fake_fetch)
    providers.fetch_for_candidates([("A", "strong"), ("A", "never")])
    assert seen == ["strong"]


def test_candidates_keep_looking_for_the_staged_performance(monkeypatch):
    seen = []
    flat = Lyrics(lines=[(0.0, "a")], words=[[(0.0, 0.5, "a")]], synced=True)
    staged = Lyrics(lines=[(0.0, "a")], words=[[(0.0, 0.5, "a")]],
                    synced=True, backing=["(oh)"],
                    backing_words=[[(0.1, 0.4, "oh")]])

    def fake_fetch(artist, title, duration=0.0, album="", *, deadline=None):
        seen.append(title)
        return flat if title == "channel title" else staged

    monkeypatch.setattr(providers, "fetch_lyrics", fake_fetch)
    result = providers.fetch_for_candidates(
        [("A", "channel title"), ("A", "catalogue title")])
    assert result is staged
    assert seen == ["channel title", "catalogue title"]


def test_no_candidates_returns_none(monkeypatch):
    use(monkeypatch, Fake("x", synced()))
    assert providers.fetch_for_candidates([]) is None


def test_candidate_raw_title_reaches_provider_identity_validation(monkeypatch):
    received = []

    def fetch(artist, title, duration=0.0, album="", *, raw_title="", deadline=None):
        received.append((artist, title, raw_title))
        return synced()

    monkeypatch.setattr(providers, "fetch_lyrics", fetch)
    providers.fetch_for_candidates([
        ("Artist", "Song", "Song (2011 Remaster)"),
    ])
    assert received == [("Artist", "Song", "Song (2011 Remaster)")]


# --- what the cache is allowed to lose --------------------------------------

def test_backing_vocals_survive_the_cache(tmp_path, monkeypatch):
    # They did not. Backing was parsed, written to disk by a payload that
    # enumerates its fields by hand, and every replay came back with none of
    # them — which is every play after the first.
    from lyrica import providers
    from lyrica.lyrics import Lyrics

    monkeypatch.setattr(providers, "CACHE_DIR", tmp_path)
    fresh = Lyrics(lines=[(0.0, "I need you all night")],
                   words=[[(0.0, 1.0, "I")]], synced=True, source="stub",
                   backing=["(You)"], backing_words=[[(0.5, 0.9, "(You)")]],
                   backing_timing=["cross_source_aligned"],
                   backing_alignment=[{
                       "source": "community-ttml/word", "offset": 0.2,
                       "rate": 1.0, "local_residual": 0.04, "anchors": 3,
                   }])
    monkeypatch.setattr(providers, "_ask_providers",
                        lambda *a, **k: (fresh, providers._provider_names()))
    providers.fetch_lyrics("Dua Lipa", "Levitating")

    monkeypatch.setattr(providers, "_ask_providers",
                        lambda *a, **k: pytest.fail("the cache should have answered"))
    again = providers.fetch_lyrics("Dua Lipa", "Levitating")
    assert again.backing_at(0) == ("(You)", [(0.5, 0.9, "(You)")])
    assert again.backing_timing_at(0) == "cross_source_aligned"
    assert again.backing_alignment_at(0)["local_residual"] == 0.04


def test_an_entry_of_an_older_shape_is_fetched_again(tmp_path, monkeypatch):
    # Nothing else would refresh it: the rule that revisits an entry asks
    # whether a provider was never asked, and these had all been asked.
    import json

    from lyrica import providers
    from lyrica.lyrics import Lyrics

    monkeypatch.setattr(providers, "CACHE_DIR", tmp_path)
    stale = providers._cache_path("A", "B", 0.0)
    stale.write_text(json.dumps({
        "lines": [[0.0, "old"]], "words": [[]], "synced": True, "source": "old",
        "asked": providers._provider_names(),
    }), encoding="utf-8")

    asked = []
    monkeypatch.setattr(providers, "_ask_providers",
                        lambda *a, **k: asked.append(1) or (
                            Lyrics(lines=[(0.0, "new")], words=[[]], synced=True),
                            providers._provider_names()))
    got = providers.fetch_lyrics("A", "B")
    assert asked, "an entry without a version has to be fetched again"
    assert got.lines[0][1] == "new"


def test_only_unsafe_adlib_timings_are_refetched_from_cache_v10(tmp_path, monkeypatch):
    import json

    from lyrica import providers

    monkeypatch.setattr(providers, "CACHE_DIR", tmp_path)

    def write(title, source, backing=None, timing=None):
        providers._cache_path("A", title, 0.0).write_text(json.dumps({
            "v": 10, "lines": [[0.0, "line"]], "words": [[]],
            "synced": True, "source": source,
            "backing": backing or [""], "backing_words": [[]],
            "backing_timing": timing or [""],
            "asked": providers._provider_names(),
        }), encoding="utf-8")

    write("direct", "community-ttml/word")
    write("plain-richsync", "musixmatch/richsync")
    write("inferred", "musixmatch/richsync", ["(echo)"], ["inferred"])
    write("hybrid", "musixmatch/richsync+community-ttml-adlibs")
    calls = []
    monkeypatch.setattr(
        providers, "_ask_providers",
        lambda *_args, **_kwargs: calls.append(1) or (
            synced("fresh"), providers._provider_names()))

    assert providers.fetch_lyrics("A", "direct").source == "community-ttml/word"
    assert providers.fetch_lyrics("A", "plain-richsync").source == "musixmatch/richsync"
    assert providers.fetch_lyrics("A", "inferred").source == "fresh"
    assert providers.fetch_lyrics("A", "hybrid").source == "fresh"
    assert calls == [1, 1]
