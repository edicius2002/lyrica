"""How a backing vocal comes, is sung, and goes."""
from itertools import pairwise
from types import SimpleNamespace

import pytest

from lyrica.lyrics import Lyrics


@pytest.fixture
def panel(overlay):
    from lyrica import app as A
    overlay.lyrics = Lyrics(
        lines=[(0.0, "I need you all night"), (3.0, "Stay with me")],
        words=[[(0.0, 0.4, "I"), (0.4, 0.9, "need"), (0.9, 1.6, "you"),
                (1.6, 2.0, "all"), (2.0, 2.6, "night")],
               [(3.0, 3.4, "Stay"), (3.4, 3.8, "with"),
                (3.8, 4.2, "me")]],
        synced=True, backing=["(You)", "(Yeah)"],
        backing_words=[[(1.0, 1.7, "(You)")], [(3.1, 3.7, "(Yeah)")]],
        voices=["v1", "v2"], singers={"v1": "person", "v2": "person"})
    overlay._lyrics_state = A.LYRICS_PRESENT
    overlay._go_to_line(0, overlay.lyrics)
    overlay.root.update()
    return overlay


def _shown(panel):
    return None if panel._echo is None else {
        panel.canvas.itemcget(e[2], "fill") for e in panel._echo._items}


@pytest.mark.parametrize(("line", "lead", "echo"), [
    ("Stay by the blue door (the blue door)", "Stay by the blue door", "the blue door"),
    ("Vuelve al parque de la plaza (al parque de la plaza)",
     "Vuelve al parque de la plaza", "al parque de la plaza"),
    ("Vuelve (eh, eh)", "Vuelve", "eh, eh"),
    ("Corre (yeah) (oh)", "Corre", "yeah oh"),
])
def test_line_only_response_sweeps_near_the_end_of_its_row(overlay, line, lead, echo):
    lyr = overlay.lyrics = Lyrics(lines=[(1.0, line), (4.0, "Next")], synced=True)
    overlay._go_to_line(0, lyr, animate=False)
    assert overlay._views[0].text == lead
    assert overlay._backing_space(0) > 0
    overlay._show_backing(lyr, 0.5)
    assert overlay._echo is None
    overlay._show_backing(lyr, 1.05)
    assert overlay._echo is None
    overlay._show_backing(lyr, 3.55)
    assert overlay._echo.text == echo
    words = overlay._echo.words
    assert [token for _, _, token in words] == echo.split()
    assert 1.0 < words[0][0] < 3.55 < words[-1][1] < 4.0
    assert all(start < end for start, end, _ in words)
    assert all(left[1] == right[0] for left, right in pairwise(words))
    assert overlay._echo._active
    first = overlay._echo._state
    overlay._show_backing(lyr, 3.7)
    assert overlay._echo._state != first
    overlay._show_backing(lyr, 3.55, effects=False)
    assert overlay._echo._state == first
    assert lyr.lines[0] == (1.0, line)
    assert lyr.backing_at(0) == ("", [])
    overlay._go_to_line(1, lyr, animate=False)
    overlay._show_backing(lyr, 4.0)
    assert overlay._echo is None


@pytest.mark.parametrize("following", [[], [(40.0, "After a break")]])
def test_estimated_backing_fades_away_before_an_instrumental_or_outro(overlay, following):
    lyr = overlay.lyrics = Lyrics(lines=[(0.0, "Take me home (home)"), *following], synced=True)
    overlay._go_to_line(0, lyr, animate=False)
    frames = []
    for tick in range(80):
        overlay._show_backing(lyr, tick / 20)
        if overlay._echo is not None:
            frames.append((overlay._echo._active, overlay._echo._state))
    assert not frames[0][0] and not frames[-1][0]
    assert len({state for active, state in frames if active}) >= 5
    overlay._show_backing(lyr, 12.0)
    assert overlay._echo is None


@pytest.mark.parametrize("line", [
    "(A whole line)", "(Oh) come back", "A (yeah) B", "A (maybe later)",
    "A (yeah", "A(yeah)", "A (x2)", "A (instrumental)", "A (oh) B (yeah)",
    "A (one two three four five)", "A (la)", "A (no)", "Hello (lo)",
])
def test_ambiguous_parentheses_remain_in_the_main_row(overlay, line):
    lyr = overlay.lyrics = Lyrics(lines=[(0.0, line)], synced=True)
    overlay._go_to_line(0, lyr, animate=False)
    overlay._show_backing(lyr, 0.5)
    assert overlay._views[0].text == line
    assert overlay._echo is None


def test_only_visible_backing_tokens_are_swept(overlay):
    tokens = [(1.0, 1.1, "("), (1.1, 1.5, "Yeah)"), (1.5, 2.0, "(oh)")]
    lyr = overlay.lyrics = Lyrics(lines=[(0.0, "Lead (oh)")], synced=True,
                                  backing=["(Yeah) (oh)"], backing_words=[tokens])
    overlay._go_to_line(0, lyr, animate=False)
    overlay._show_backing(lyr, 1.2)
    assert overlay._views[0].text == "Lead (oh)"
    assert overlay._echo.text == "Yeah oh"
    assert overlay._echo.words == [(1.1, 1.5, "Yeah"), (1.5, 2.0, "oh")]
    assert lyr.backing_words[0][0] == (1.0, 1.1, "(")


def test_line_only_response_does_not_steal_a_timed_suffix(overlay):
    lyr = overlay.lyrics = Lyrics(
        lines=[(0.0, "Lead (yeah)")], synced=True,
        words=[[(0.0, 1.0, "Lead"), (1.0, 1.5, "(yeah)")]])
    overlay._go_to_line(0, lyr, animate=False)
    overlay._show_backing(lyr, 1.2)
    assert overlay._views[0].text == "Lead (yeah)"
    assert overlay._echo is None


def test_it_is_absent_outside_its_own_window(panel):
    # The line it answers runs for seconds either side of it. Leaving the words
    # sitting there for all of that would make them furniture, not a voice.
    panel._show_backing(panel.lyrics, 0.1)
    assert _shown(panel) is None
    panel._show_backing(panel.lyrics, 2.5)
    assert _shown(panel) is None


def test_a_sequential_parenthetical_suffix_is_visible_on_its_own_timing(panel):
    # The parser may identify this as a backing vocal even though it starts
    # after the lead has ended. Its clock, not overlap with the lead, is what
    # has to bring it on screen.
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (2.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(2.0, 2.5, "Next")]],
        synced=True, backing=["(yeah)", ""],
        backing_words=[[(0.8, 1.3, "(yeah)")], []])
    panel._go_to_line(0, panel.lyrics)

    panel._show_backing(panel.lyrics, 1.0)

    assert panel._echo is not None
    assert panel._echo.text == "yeah"
    assert panel._echo.words == [(0.8, 1.3, "yeah")]
    assert panel.lyrics.backing_at(0) == ("(yeah)", [(0.8, 1.3, "(yeah)")])


def test_an_inferred_short_richsync_adlib_does_not_preview_early_or_flash(panel):
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (2.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(2.0, 2.5, "Next")]],
        synced=True, backing=["(yeah)", ""],
        backing_words=[[(1.0, 1.03, "(yeah)")], []],
        backing_timing=["inferred", ""])
    panel._go_to_line(0, panel.lyrics)

    panel._show_backing(panel.lyrics, 0.85)
    assert panel._echo is None, "inferred timing has no 300 ms TTML preview"

    panel._show_backing(panel.lyrics, 1.02)
    assert panel._echo is not None
    panel._show_backing(panel.lyrics, 1.40)
    assert panel._echo is not None, "the visual dwell is readable despite a 30 ms source window"


def test_an_inferred_multiword_adlib_protects_its_short_final_token(panel):
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (3.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(3.0, 3.5, "Next")]],
        synced=True, backing=["(long echo)", ""],
        backing_words=[[(1.0, 1.8, "(long"), (1.8, 1.82, "echo)")], []],
        backing_timing=["inferred", ""], backing_modes=["sequential", ""])
    panel._go_to_line(0, panel.lyrics)

    panel._show_backing(panel.lyrics, 2.2)

    assert panel._echo is not None, "the long prefix must not hide a 20 ms final token"


def test_a_sequential_row_uses_the_same_protected_end_as_the_renderer():
    from lyrica.app import _display_line_index

    lyrics = Lyrics(
        lines=[(0.0, "Lead"), (1.9, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(1.9, 2.5, "Next")]], synced=True,
        backing=["(long echo)", ""],
        backing_words=[[(1.0, 1.8, "(long"), (1.8, 1.82, "echo)")], []],
        backing_timing=["inferred", ""], backing_modes=["sequential", ""])

    assert _display_line_index(lyrics, 2.1) == 0
    assert _display_line_index(lyrics, 2.25) == 1


def test_backing_lead_is_smaller_and_removed_for_uncertain_clocks():
    from lyrica import app as A
    from lyrica.lyrics import (
        BACKING_CROSS_SOURCE_ALIGNED,
        BACKING_INFERRED,
        BACKING_SOURCE_EXACT,
    )

    def lead(timing):
        lyrics = Lyrics(backing=["(x)"], backing_words=[[(1.0, 1.5, "(x)")]],
                        backing_timing=[timing])
        return A._backing_lead_s(lyrics, 0)

    assert lead(BACKING_SOURCE_EXACT) == 0.05
    assert lead(BACKING_CROSS_SOURCE_ALIGNED) == 0.0
    assert lead(BACKING_INFERRED) == 0.0


def test_cross_source_timing_uses_a_shorter_presentation_window():
    from lyrica import app as A
    from lyrica.lyrics import BACKING_CROSS_SOURCE_ALIGNED, BACKING_SOURCE_EXACT

    def window(timing):
        lyrics = Lyrics(backing=["(x)"], backing_words=[[(1.0, 1.5, "(x)")]],
                        backing_timing=[timing])
        return A._backing_window(lyrics, 0)

    assert window(BACKING_SOURCE_EXACT) == (0.7, 1.5, 0.3)
    assert window(BACKING_CROSS_SOURCE_ALIGNED) == (0.85, 1.5, 0.15)


def test_a_normal_length_richsync_adlib_keeps_the_original_animation(panel):
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (2.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(2.0, 2.5, "Next")]],
        synced=True, backing=["(yeah)", ""],
        backing_words=[[(1.0, 1.25, "(yeah)")], []],
        backing_timing=["inferred", ""])
    panel._go_to_line(0, panel.lyrics)

    panel._show_backing(panel.lyrics, 0.75)
    assert panel._echo is None, "a 250 ms N95-like suffix may not preview before its offset"
    panel._show_backing(panel.lyrics, 1.0)
    assert panel._echo is not None


def test_a_sequential_richsync_adlib_owns_the_display_until_its_tail_ends():
    from lyrica.app import _display_line_index

    lyrics = Lyrics(
        lines=[(0.0, "Lead"), (1.2, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(1.2, 1.8, "Next")]],
        synced=True, backing=["(echo)", ""],
        backing_words=[[(1.0, 1.45, "(echo)")], []],
        backing_modes=["sequential", ""])

    assert _display_line_index(lyrics, 0.9) == 0
    assert _display_line_index(lyrics, 1.0) == 0
    assert _display_line_index(lyrics, 1.3) == 0
    assert _display_line_index(lyrics, 1.45) == 1




def test_a_long_adlib_stays_on_one_row_inside_the_panel(panel):
    tokens = ["(this"] + ["long" for _ in range(42)] + ["echo)"]
    text = " ".join(tokens)
    words = [(1.0 + i * 0.04, 1.04 + i * 0.04, token)
             for i, token in enumerate(tokens)]
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (4.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(4.0, 4.5, "Next")]],
        synced=True, backing=[text, text], backing_words=[words, words],
        voices=["v1", "v2"], singers={"v1": "person", "v2": "person"})

    panel._go_to_line(0, panel.lyrics)
    panel._show_backing(panel.lyrics, 1.4)
    right = panel._echo
    assert len(right._row_spans) == 1
    right_box = panel.canvas.bbox(right._tag)
    assert 0 <= right_box[0] <= right_box[2] <= panel.width
    assert sum(right._row_spans[0]) / 2 >= panel.width / 2

    panel._clear_backing()
    panel._go_to_line(1, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 1.4)
    left = panel._echo
    assert len(left._row_spans) == 1
    left_box = panel.canvas.bbox(left._tag)
    assert 0 <= left_box[0] <= left_box[2] <= panel.width
    assert sum(left._row_spans[0]) / 2 <= panel.width / 2


def test_a_long_adlib_constructs_only_its_final_view(panel, monkeypatch):
    from lyrica import app as A

    tokens = ["(this"] + ["long" for _ in range(42)] + ["echo)"]
    text = " ".join(tokens)
    words = [(1.0 + i * 0.04, 1.04 + i * 0.04, token)
             for i, token in enumerate(tokens)]
    panel.lyrics = Lyrics(
        lines=[(0.0, "Lead"), (4.0, "Next")],
        words=[[(0.0, 0.8, "Lead")], [(4.0, 4.5, "Next")]],
        synced=True, backing=[text, ""], backing_words=[words, []])
    panel._go_to_line(0, panel.lyrics)

    original = A.LineView
    constructions = []

    def counted(*args, **kwargs):
        constructions.append(kwargs["font"])
        return original(*args, **kwargs)

    monkeypatch.setattr(A, "LineView", counted)
    panel._show_backing(panel.lyrics, 1.4)

    assert panel._echo is not None
    assert len(constructions) == 1


def test_it_arrives_out_of_the_wash_and_leaves_into_it(panel):
    from lyrica.app import ECHO_FADE_S
    from lyrica.glass import rgb_of

    def light(colours):
        return max(sum(c * w for c, w in zip(rgb_of(x), (0.2126, 0.7152, 0.0722),
                                             strict=True)) for x in colours)

    panel._show_backing(panel.lyrics, 1.0 - ECHO_FADE_S * 0.8)
    early = light(_shown(panel))
    panel._show_backing(panel.lyrics, 1.0 - ECHO_FADE_S * 0.2)
    late = light(_shown(panel))
    assert 0 < early < late, "it has to come up rather than appear lit"

    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S * 0.2)
    going = light(_shown(panel))
    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S * 0.8)
    gone = light(_shown(panel))
    assert gone < going, "and go down rather than vanish"


def test_it_sweeps_on_its_own_timings_while_it_is_sung(panel):
    # It answers the line while the line is still being sung: the two overlap
    # rather than following one another, so it cannot share the line's clock.
    panel._show_backing(panel.lyrics, 1.3)
    assert len(_shown(panel)) > 1, "a single colour means it is not sweeping"


def test_it_hangs_from_the_lines_lower_right_corner(panel):
    from lyrica.app import ECHO_CORNER_INSET

    panel._show_backing(panel.lyrics, 1.3)
    line, echo = panel._views[0], panel._echo
    assert line.y + line.height < echo.y
    left = min(s for s, _e in echo._row_spans)
    corner = max(e for _s, e in line._row_spans)
    assert left == pytest.approx(
        corner - panel.chrome.px(ECHO_CORNER_INSET), abs=1.5)


def test_it_answers_from_the_lane_opposite_the_lead(panel):
    panel._go_to_line(1, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 3.3)
    active = panel._views[1]
    echo = panel._echo
    active_centre = sum(active._row_spans[0]) / 2
    echo_centre = sum(echo._row_spans[0]) / 2
    assert active_centre > panel.width / 2
    assert echo_centre < active_centre


def test_left_and_right_adlibs_stay_on_safe_outer_corners(panel):
    from lyrica.app import ECHO_CORNER_INSET, ECHO_SAFE_MARGIN

    inset = panel.chrome.px(ECHO_CORNER_INSET)
    margin = panel.chrome.px(ECHO_SAFE_MARGIN)

    panel._show_backing(panel.lyrics, 1.3)
    right = panel._echo
    active = panel._views[0]
    assert min(a for a, _b in right._row_spans) == pytest.approx(
        max(b for _a, b in active._row_spans) - inset, abs=1.5)
    assert max(b for _a, b in right._row_spans) <= panel.width - margin

    panel._clear_backing()
    panel._go_to_line(1, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 3.3)
    left = panel._echo
    active = panel._views[1]
    assert max(b for _a, b in left._row_spans) == pytest.approx(
        min(a for a, _b in active._row_spans) + inset, abs=1.5)
    assert min(a for a, _b in left._row_spans) >= margin


def test_an_adlib_eases_into_and_out_of_its_lane(panel):
    from lyrica.app import ECHO_EXIT_LANE, ECHO_FADE_S

    active = panel._views[0]
    origin = sum(active._row_spans[-1]) / 2
    opens = 1.0 - ECHO_FADE_S
    panel._show_backing(panel.lyrics, opens)
    opening = abs(sum(panel._echo._row_spans[0]) / 2 - origin)

    panel._show_backing(panel.lyrics, 1.0)
    settled = abs(sum(panel._echo._row_spans[0]) / 2 - origin)
    assert 0 < opening < settled, "it still jumped directly to the full lane"

    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S)
    leaving = abs(sum(panel._echo._row_spans[0]) / 2 - origin)
    assert settled * (ECHO_EXIT_LANE - 0.05) <= leaving < settled


def test_the_row_gap_contains_the_complete_adlib_and_next_line(panel):
    panel._show_backing(panel.lyrics, 1.3)
    lead_bottom = panel._views[0].y + panel._views[0].height
    echo_top = panel._echo.y
    echo_bottom = panel._echo.y + panel._echo.height
    next_top = panel._views[1].y
    assert lead_bottom < echo_top, "the ad-lib still overlaps the line it answers"
    assert echo_bottom <= next_top, (
        "the ad-lib still shares pixels with the line below")


# Long enough to wrap at the nominal wrap width, so the row below is where
# `_safe_view_y` leaves it rather than where `_row_targets` asked for it.
WRAPS = ("I need you all night long and every single morning after when the "
         "city is still asleep and nothing else")
FITS = "Stay with me"


def _timed(text, start, span=2.0):
    parts = text.split()
    step = span / max(1, len(parts))
    return [(start + i * step, start + (i + 1) * step, word)
            for i, word in enumerate(parts)]


@pytest.fixture
def scaled_panel(panel, scale):
    old_dpi, old_size = panel._dpi_scale, panel._size
    panel._dpi_scale, panel._size = scale, 1.0
    panel._apply_scale()
    try:
        yield panel
    finally:
        panel._dpi_scale, panel._size = old_dpi, old_size
        panel._apply_scale()


@pytest.mark.parametrize("lead", [FITS, WRAPS], ids=["lead-1row", "lead-2rows"])
@pytest.mark.parametrize("below", [FITS, WRAPS], ids=["next-1row", "next-2rows"])
@pytest.mark.parametrize("scale", [0.6, 0.75, 1.0, 1.25, 1.5, 2.0])
def test_no_row_count_lets_an_adlib_share_ink_with_a_lyric(
        scaled_panel, lead, below):
    """Real font metrics must produce visible, bounded ink at every row count."""
    from lyrica import app as A

    panel = scaled_panel
    panel.lyrics = Lyrics(
        lines=[(0.0, lead), (3.0, below)],
        words=[_timed(lead, 0.0), _timed(below, 3.0)],
        synced=True, backing=["(You)", ""],
        backing_words=[[(1.0, 1.7, "(You)")], []])
    panel._lyrics_state = A.LYRICS_PRESENT
    panel._go_to_line(0, panel.lyrics)
    for glide in panel._glides.values():
        glide.started -= glide.duration + 1.0
    panel._advance_glides()
    panel._restyle()
    panel._present_incoming_preview()
    panel._show_backing(panel.lyrics, 1.3, effects=False)
    panel.root.update()

    assert panel._echo is not None, (
        panel.height, panel._content_top, panel._targets, panel._backing_space(0),
        [(i, v.y, v.height, v.glyph_padding, v.effect_padding)
         for i, v in panel._views.items()])
    lead_view, next_view = panel._views[0], panel._views[1]
    assert lead_view.height / lead_view.line_height == (2 if lead == WRAPS else 1)
    assert next_view.height / next_view.line_height == (2 if below == WRAPS else 1)
    for view in (lead_view, panel._echo, next_view):
        top, bottom = view.visual_vertical_span()
        assert panel._content_top <= top <= bottom <= panel.height
    assert (panel._echo.glyph_vertical_span()[0]
            >= lead_view.glyph_vertical_span()[1]), (
        "the ad-lib is drawn through the line it answers")
    assert (panel._echo.glyph_vertical_span()[1]
            <= next_view.glyph_vertical_span()[0]), (
        "the ad-lib is drawn through the upcoming line")


def _assert_backing_lane(panel, lead_index):
    from lyrica.app import ECHO_VERTICAL_GAP
    from lyrica.glass import hex_of

    echo = panel._echo
    assert echo is not None, "a feasible ad-lib must be visible, including during glides"
    assert echo._visible
    assert any(panel.canvas.itemcget(e[2], "state") != "hidden"
               and panel.canvas.itemcget(e[2], "fill") != hex_of(echo.palette.backdrop)
               for e in echo._items), "a constructed but invisible echo is not presence"
    gap = panel.chrome.px(ECHO_VERTICAL_GAP)
    lead = panel._views[lead_index]
    below = panel._views.get(lead_index + 1)
    assert echo.glyph_vertical_span()[0] >= lead.glyph_vertical_span()[1] + gap
    if below is not None and below is panel._views.get(panel.line_index + 1):
        colours = {panel.canvas.itemcget(e[2], "fill") for e in below._items}
        states = {panel.canvas.itemcget(e[2], "state") for e in below._items}
        if states == {"hidden"} or (panel.palette.washed
                                  and colours == {hex_of(panel.palette.backdrop)}):
            below = None
    if below is not None:
        assert echo.glyph_vertical_span()[1] + gap <= below.glyph_vertical_span()[0]
    top, bottom = echo.visual_vertical_span()
    assert panel._content_top <= top <= bottom <= panel.height
    for index in (panel.line_index, panel.line_index + 1):
        view = panel._views.get(index)
        if view is not None:
            top, bottom = view.visual_vertical_span()
            assert panel._content_top <= top <= bottom <= panel.height


@pytest.mark.parametrize("scale", [0.6, 0.75, 1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("lead,below", [(FITS, FITS), (FITS, WRAPS),
                                        (WRAPS, FITS), (WRAPS, WRAPS)],
                         ids=["1-to-1", "1-to-2", "2-to-1", "2-to-2"])
def test_backing_is_present_at_every_frame_of_a_wrap_transition(
        scaled_panel, lead, below, monkeypatch):
    from lyrica import app as A

    panel = scaled_panel
    now = [100.0]
    monkeypatch.setattr(A.time, "monotonic", lambda: now[0])
    panel.lyrics = Lyrics(
        lines=[(0.0, FITS), (3.0, lead), (6.0, below)],
        words=[_timed(FITS, 0.0), _timed(lead, 3.0), _timed(below, 6.0)],
        synced=True, backing=["", "(You)", ""],
        backing_words=[[], [(3.0, 5.0, "(You)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    start = panel._views[1].y
    panel._go_to_line(1, panel.lyrics)
    for frame in range(61):
        now[0] = 100.0 + frame / 60
        panel._advance_glides()
        panel._restyle()
        panel._show_backing(panel.lyrics, 3.1 + frame / 60, effects=False)
        panel._present_incoming_preview()
        _assert_backing_lane(panel, 1)
        if frame == 0:
            assert panel._views[1].y == pytest.approx(start, abs=1), (
                "promotion must preserve the glide, not snap to the reserved slot")
    assert panel._views[1].y < start
    assert {panel.canvas.itemcget(e[2], "fill") for e in panel._views[2]._items} != {
        A.glass.hex_of(panel.palette.backdrop)}


@pytest.mark.parametrize("scale", [0.75, 1.0, 1.5])
def test_lingering_echo_keeps_its_lane_through_the_next_line(scaled_panel, monkeypatch):
    from lyrica import app as A

    panel = scaled_panel
    now = [100.0]
    monkeypatch.setattr(A.time, "monotonic", lambda: now[0])
    panel.lyrics = Lyrics(
        lines=[(0.0, FITS), (3.0, FITS), (6.0, WRAPS)],
        words=[_timed(FITS, 0.0), _timed(FITS, 3.0), _timed(WRAPS, 6.0)],
        synced=True, backing=["(You)", "", ""],
        backing_words=[[(2.5, 3.8, "(You)")], [], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 2.9, effects=False)
    original = panel._echo
    assert original is not None
    panel._go_to_line(1, panel.lyrics)
    for frame in range(61):
        now[0] = 100.0 + frame / 60
        panel._advance_glides()
        panel._restyle()
        panel._show_backing(panel.lyrics, 3.0 + frame / 60, effects=False)
        panel._present_incoming_preview()
        assert panel._echo is original, "a role change must not restart or drop a tail"
        _assert_backing_lane(panel, 0)


@pytest.mark.parametrize("scale", [0.6, 1.0, 2.0])
def test_reservation_uses_the_final_long_echo_font_without_remeasuring(
        scaled_panel, monkeypatch):
    from lyrica import app as A

    panel = scaled_panel
    text = "(" + "a long responding voice " * 12 + ")"
    panel.lyrics = Lyrics(
        lines=[(0.0, WRAPS), (3.0, WRAPS)],
        words=[_timed(WRAPS, 0.0), _timed(WRAPS, 3.0)], synced=True,
        backing=[text, ""], backing_words=[_timed(text, 0.8, 1.2), []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    before = {i: v.y for i, v in panel._views.items()}

    def unexpected_measurement(*args, **kwargs):
        pytest.fail("a frame remeasured a backing font already reserved by the layout")

    monkeypatch.setattr(A, "_font_for_single_row", unexpected_measurement)
    for pos in (0.1, 1.0, 1.8, 2.5, 1.2):
        panel._show_backing(panel.lyrics, pos, effects=False)
        panel._present_incoming_preview()
        assert {i: v.y for i, v in panel._views.items()} == before
        if 0.8 <= pos <= 2.0:
            _assert_backing_lane(panel, 0)
            assert panel._echo.height == panel._echo.line_height
            assert abs(panel._echo._font[1]) < abs(panel.f_echo[1])


def test_an_impossible_short_viewport_suppresses_without_drawing_through_rows(panel):
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._resize_window(panel.width, 100)
    active, below = panel._views[0], panel._views[1]
    required = (active.height + below.height + panel._backing_space(0)
                + active.glyph_padding + below.glyph_padding)
    assert required > panel.height - panel._content_top
    panel._show_backing(panel.lyrics, 1.3, effects=False)
    assert panel._echo is None
    assert panel._echo_blocked is not None


@pytest.mark.parametrize("scale", [0.6, 1.0, 1.25, 2.0])
def test_no_backing_keeps_the_ordinary_anchor_and_gap(scaled_panel):
    from lyrica.app import HEIGHT

    panel = scaled_panel
    panel.lyrics = Lyrics(lines=[(0.0, FITS), (3.0, FITS)], synced=True)
    panel._go_to_line(0, panel.lyrics, animate=False)
    before = {i: v.y for i, v in panel._views.items()}
    assert panel.height == panel.chrome.px(HEIGHT)
    assert before[0] == panel.anchor_y
    assert before[1] == before[0] + panel._views[0].height + panel.row_gap
    panel._show_backing(panel.lyrics, 1.3, effects=False)
    panel._present_incoming_preview()
    assert panel._echo is None
    assert {i: v.y for i, v in panel._views.items()} == before


def test_a_rapid_skip_keeps_an_orphaned_tail_clear_of_the_new_active_row(panel):
    panel._clear_views()
    panel.lyrics = Lyrics(
        lines=[(0.0, FITS), (1.0, WRAPS), (2.0, WRAPS), (3.0, FITS)],
        words=[_timed(FITS, 0.0), _timed(WRAPS, 1.0),
               _timed(WRAPS, 2.0), _timed(FITS, 3.0)], synced=True,
        backing=["(You)", "", "", ""],
        backing_words=[[(0.5, 3.0, "(You)")], [], [], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 0.8, effects=False)
    original = panel._echo
    panel._go_to_line(2, panel.lyrics, animate=False)
    panel._advance_glides()
    panel._restyle()
    panel._show_backing(panel.lyrics, 2.1, effects=False)
    panel._present_incoming_preview()
    assert panel._echo is original
    assert original.glyph_vertical_span()[1] < panel._views[2].glyph_vertical_span()[0]
    assert original.visual_vertical_span()[0] >= panel._content_top


@pytest.mark.parametrize("scale", [0.6, 0.75, 1.0, 1.25, 1.5, 2.0])
def test_frame_boundary_repositions_the_echo_after_late_ink_growth(scaled_panel):
    panel = scaled_panel
    panel.lyrics = Lyrics(
        lines=[(0.0, WRAPS), (3.0, WRAPS)], synced=True,
        backing=["(You)", ""], backing_words=[[(1.0, 2.0, "(You)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 1.3, effects=False)
    assert panel._echo is not None
    panel._views[0].growth += 0.08
    panel._views[1].growth += 0.08
    panel._present_incoming_preview()
    _assert_backing_lane(panel, 0)
    assert panel._views[1]._visible, "a settled preview must not wait forever after restyling"


def test_a_keyed_preview_waits_without_painting_an_outline_over_the_echo(panel, monkeypatch):
    from lyrica import app as A
    from lyrica.palette import KEYED

    monkeypatch.setattr(panel, "palette", KEYED)
    now = [100.0]
    monkeypatch.setattr(A.time, "monotonic", lambda: now[0])
    panel._clear_views()
    panel.lyrics = Lyrics(
        lines=[(0.0, FITS), (3.0, WRAPS), (6.0, WRAPS)], synced=True,
        backing=["", "(You)", ""], backing_words=[[], [(3.0, 5.0, "(You)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._go_to_line(1, panel.lyrics)
    for frame in range(61):
        now[0] = 100.0 + frame / 60
        panel._advance_glides()
        panel._restyle()
        panel._show_backing(panel.lyrics, 3.1 + frame / 60, effects=False)
        panel._present_incoming_preview()
        _assert_backing_lane(panel, 1)
        if frame == 0:
            preview = panel._views[2]
            assert all(panel.canvas.itemcget(item, "state") == "hidden"
                       for item in panel.canvas.find_withtag(preview._tag))
    assert panel._views[2]._visible


@pytest.mark.parametrize("scale", [0.6, 0.75, 1.0, 1.5, 2.0])
def test_paused_mount_and_resize_rebuild_the_reserved_lane(scaled_panel):
    from datetime import UTC, datetime

    from lyrica.sessions import Snapshot

    panel = scaled_panel
    panel.lyrics = Lyrics(
        lines=[(0.0, WRAPS), (3.0, WRAPS)], synced=True,
        backing=["(You)", ""], backing_words=[[(1.0, 2.0, "(You)")], []])
    snap = Snapshot(ok=True, position=1.3, playing=False, updated_at=datetime.now(UTC))
    panel._mount_static_lyrics(snap)
    panel._present_incoming_preview()
    _assert_backing_lane(panel, 0)
    assert not panel._glides
    panel._dpi_scale = 1.0 if panel._dpi_scale != 1.0 else 1.5
    panel._apply_scale()
    assert panel._echo is None
    panel._mount_static_lyrics(snap)
    panel._present_incoming_preview()
    _assert_backing_lane(panel, 0)
    assert not panel._glides


def test_overlapping_responses_keep_the_original_voice_until_its_tail_finishes(panel):
    panel._clear_views()
    panel.lyrics = Lyrics(
        lines=[(0.0, FITS), (3.0, FITS), (6.0, WRAPS)], synced=True,
        backing=["(First)", "(Second)", ""],
        backing_words=[[(2.5, 3.8, "(First)")], [(3.4, 4.8, "(Second)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    panel._show_backing(panel.lyrics, 2.9, effects=False)
    original = panel._echo
    panel._go_to_line(1, panel.lyrics, animate=False)
    panel._advance_glides()
    panel._show_backing(panel.lyrics, 3.6, effects=False)
    panel._present_incoming_preview()
    assert panel._echo is original
    _assert_backing_lane(panel, 0)
    before = {i: v.y for i, v in panel._views.items()}
    panel._show_backing(panel.lyrics, 4.2, effects=False)
    panel._present_incoming_preview()
    assert panel._echo.text == "Second"
    _assert_backing_lane(panel, 1)
    assert {i: v.y for i, v in panel._views.items()} == before


@pytest.mark.parametrize("scale", [1.5])
def test_impossible_echo_space_does_not_hide_a_feasible_main_preview(scaled_panel):
    panel = scaled_panel
    lead = WRAPS + " " + WRAPS[:50]
    panel.lyrics = Lyrics(
        lines=[(0.0, lead), (3.0, WRAPS)], synced=True,
        backing=["(You)", ""], backing_words=[[(1.0, 2.0, "(You)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    active, incoming = panel._views[0], panel._views[1]
    assert active.height == 3 * active.line_height
    panel._show_backing(panel.lyrics, 1.3, effects=False)
    panel._incoming_fades.clear()
    panel._present_incoming_preview()
    assert panel._echo is None
    assert incoming._visible, "an impossible echo must yield to readable main lyrics"
    assert active.glyph_vertical_span()[1] <= incoming.glyph_vertical_span()[0]
    assert {panel.canvas.itemcget(e[2], "fill") for e in incoming._items} == {
        panel._incoming_preview_colour(1, incoming)}


def test_rapid_promotions_preserve_a_visible_tail_and_safe_glyphs(panel, monkeypatch):
    from lyrica import app as A

    now = [100.0]
    monkeypatch.setattr(A.time, "monotonic", lambda: now[0])
    panel._clear_views()
    panel.lyrics = Lyrics(
        lines=[(i / 10, WRAPS) for i in range(4)], synced=True,
        backing=["(First)", "(Second)", "(Third)", ""],
        backing_words=[[(0.0, 0.5, "(First)")], [(0.1, 1.0, "(Second)")],
                       [(0.2, 2.0, "(Third)")], []])
    panel._go_to_line(0, panel.lyrics, animate=False)
    for frame in range(61):
        elapsed = frame / 60
        now[0] = 100.0 + elapsed
        if frame in (6, 12):
            panel._go_to_line(frame // 6, panel.lyrics)
        panel._advance_glides()
        panel._restyle()
        panel._show_backing(panel.lyrics, elapsed, effects=False)
        panel._present_incoming_preview()
        echo = panel._echo
        assert echo is not None, (frame, panel.line_index)
        top, bottom = echo.visual_vertical_span()
        assert panel._content_top <= top <= bottom <= panel.height
        echo_top, echo_bottom = echo.glyph_vertical_span()
        for view in panel._views.values():
            if view._visible:
                top, bottom = view.glyph_vertical_span()
                assert bottom <= echo_top or top >= echo_bottom, (frame, view.text)


def test_an_ordinary_adlib_keeps_the_designed_echo_size(panel):
    panel._show_backing(panel.lyrics, 1.3)

    assert panel._echo._font == panel.f_echo


def test_the_adlib_sits_at_the_safe_edge_below_the_lead(panel):
    # The visible gap is on top of the ink either side, not instead of it: at
    # `ECHO_VERTICAL_GAP` alone the two grown glyph boxes overlapped in every
    # frame the ad-lib was ever drawn in.
    from lyrica.app import ECHO_VERTICAL_GAP

    panel._show_backing(panel.lyrics, 1.3)
    lead = panel._views[0]

    assert panel._echo.y == pytest.approx(
        lead.y + lead.height + panel.chrome.px(ECHO_VERTICAL_GAP)
        + lead.glyph_padding + panel._echo.glyph_padding, abs=0.5)


def test_canvas_clipping_never_pushes_an_adlib_back_over_its_lead():
    from lyrica.app import Overlay

    class Echo:
        y = 0.0
        height = 10
        effect_padding = 2
        glyph_padding = 1

        def visual_vertical_span(self):
            return self.y - self.effect_padding, self.y + self.height + self.effect_padding

        def move_to(self, y):
            self.y = y

    panel = Overlay.__new__(Overlay)
    panel.height = 100
    panel.row_gap = 50
    panel.chrome = SimpleNamespace(px=lambda value: value)
    panel._echo = Echo()
    panel._echo_line = 0
    panel._views = {}
    anchor = SimpleNamespace(y=85, height=20, effect_padding=2, glyph_padding=1)

    assert not panel._place_backing_y(anchor)
    assert panel._echo.y == 0.0, "the edge clamp moved it through the lead"


def test_the_row_below_is_a_floor_the_adlib_will_not_cross():
    """The band is what the next row leaves, not what `row_gap` promises."""
    from lyrica.app import Overlay

    class Row:
        def __init__(self, y, height):
            self.y, self.height = y, height
            self.effect_padding, self.glyph_padding = 2, 1

        def visual_vertical_span(self):
            return (self.y - self.effect_padding,
                    self.y + self.height + self.effect_padding)

        def glyph_vertical_span(self):
            return (self.y - self.glyph_padding,
                    self.y + self.height + self.glyph_padding)

        def move_to(self, y):
            self.y = y

    def panel_with(next_y):
        panel = Overlay.__new__(Overlay)
        panel.height = 300
        panel.row_gap = 50
        panel.chrome = SimpleNamespace(px=lambda value: value)
        panel._echo = Row(0.0, 20)
        panel._echo_line = 0
        panel._views = {1: Row(next_y, 20)} if next_y is not None else {}
        return panel

    anchor = Row(100, 20)
    # Nominally there is a whole `row_gap` under the lead. The upcoming row is
    # sitting in it, which is what `_safe_view_y` does to a row that wrapped.
    lifted = panel_with(140)
    assert not lifted._place_backing_y(anchor)
    assert lifted._echo.y == 0.0, "it was placed over the row below anyway"

    # The same lead, with the row below where the nominal layout puts it.
    clear = panel_with(170)
    assert clear._place_backing_y(anchor)
    assert (clear._echo.glyph_vertical_span()[1]
            < clear._views[1].glyph_vertical_span()[0])


def test_an_adlib_retries_after_its_incoming_line_gains_room(panel):
    panel._go_to_line(1, panel.lyrics)
    panel._show_backing(panel.lyrics, 3.3)

    if panel._echo is None:
        assert panel._echo_blocked is None
    for glide in panel._glides.values():
        glide.started -= glide.duration + 1.0
    panel._advance_glides()
    panel._show_backing(panel.lyrics, 3.3)

    assert panel._echo is not None


def test_every_transition_endpoint_keeps_complete_glyphs_on_canvas(panel):
    panel._go_to_line(1, panel.lyrics)
    for index, view in panel._views.items():
        places = (view.y, panel._targets[index])
        original = view.y
        try:
            for y in places:
                view.move_to(y)
                top, bottom = view.visual_vertical_span()
                assert 0 <= top <= bottom <= panel.height
        finally:
            view.move_to(original)


def test_its_own_window_is_what_takes_it_down(panel):
    # Not the line. A line with nothing behind it used to kill it on the spot,
    # which is what cut its fade short; what has to end it is running out of
    # window, and that still has to happen with nothing else changing.
    panel._show_backing(panel.lyrics, 1.3)
    assert panel._echo is not None
    panel.lyrics = Lyrics(lines=[(0.0, "solo")], words=[[(0.0, 1.0, "solo")]],
                          synced=True)
    panel._show_backing(panel.lyrics, 1.3)
    assert panel._echo is not None, "it was still being sung"
    panel._show_backing(panel.lyrics, 9.0)
    assert panel._echo is None, "and it does have to end"


def test_a_resize_takes_it_down_with_the_rest(panel):
    # It is built at one font and scale like every other line, and was the one
    # thing `_apply_scale` did not drop.
    panel._show_backing(panel.lyrics, 1.3)
    assert panel._echo is not None
    panel._apply_scale()
    assert panel._echo is None


def test_it_finishes_leaving_after_the_line_has_moved_on(panel):
    # An ad-lib usually answers the end of a phrase, so the line advances
    # exactly while it is fading. Tying it to the line made it vanish mid-fade.
    from lyrica.app import ECHO_FADE_S
    from lyrica.glass import rgb_of

    panel._show_backing(panel.lyrics, 1.3)
    assert panel._echo is not None
    still = panel._echo

    # The column moves to a line that has nothing behind it.
    panel.lyrics = Lyrics(
        lines=[(0.0, "I need you all night"), (2.6, "on and on")],
        words=[[(0.0, 2.6, "x")], [(2.6, 3.4, "y")]], synced=True,
        backing=["(You)", ""], backing_words=[[(1.0, 1.7, "(You)")], []])
    panel.line_index = 1

    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S * 0.4)
    assert panel._echo is still, "it was killed by a line it does not belong to"
    fading = max(sum(c * w for c, w in zip(rgb_of(x), (0.2126, 0.7152, 0.0722),
                                           strict=True))
                 for x in {panel.canvas.itemcget(e[2], "fill")
                           for e in panel._echo._items})
    assert fading > 0

    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S * 1.5)
    assert panel._echo is None, "and it does have to end"


def test_it_holds_where_it_was_once_its_line_is_gone(panel):
    from lyrica.app import ECHO_FADE_S

    panel._show_backing(panel.lyrics, 1.3)
    where = panel._echo.y
    panel._views.clear()          # the line it answered has scrolled away
    panel._show_backing(panel.lyrics, 1.7 + ECHO_FADE_S * 0.4)
    assert panel._echo is not None and panel._echo.y == where
