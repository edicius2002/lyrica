"""Rendering and timing of Japanese and Korean lyrics."""
import sys
from tkinter import font as tkfont

import pytest

from lyrica import bloom
from lyrica.lineview import LineView
from lyrica.palette import DEFAULT

FONT = ("Segoe UI", -30, "bold")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows font linking")
@pytest.mark.parametrize("pair", ["星の", "별빛"])
def test_linked_glyphs_keep_their_own_shapes_during_growth_and_glow(tk_root, pair):
    from PIL import ImageTk

    font = tkfont.Font(font=FONT)
    if any(tk_root.tk.call("font", "actual", font.name, "-family", "--", ch)
           == font.actual("family") for ch in pair):
        pytest.skip("no linked font for this script")
    ink, light = [], []
    for ch in pair:
        grown = bloom.grown(ch, FONT, bloom.SCALES, (255, 255, 255))
        assert grown is not None
        image, dx, dy = grown
        ink.append(ImageTk.getimage(image).getchannel("A").tobytes())
        light.append(ImageTk.getimage(bloom.glyph(ch, FONT, bloom.LEVELS))
                     .getchannel("A").tobytes())
        assert dx + image.width() / 2 == pytest.approx(font.measure(ch) / 2, abs=0.5)
        assert dy + image.height() / 2 == pytest.approx(font.metrics("linespace") / 2)
    assert ink[0] != ink[1]
    assert light[0] != light[1]


def _line(canvas, text, tokens, columns):
    width = tkfont.Font(font=FONT).measure(text[0]) * columns
    return LineView(canvas, 300, 40, text,
                    [(i, i + 1, token) for i, token in enumerate(tokens)],
                    font=FONT, wrap=width, palette=DEFAULT)


def _letters(view):
    return [item for item in view.item_ids() if view.canvas.type(item) == "text"]


def test_korean_breaks_only_oversized_words_at_syllables(canvas):
    text = "별빛 아래에서빛나!"
    view = _line(canvas, text, [text], 4)
    rows = {}
    for item in _letters(view):
        _, y = canvas.coords(item)
        rows.setdefault(y, []).append(canvas.itemcget(item, "text"))
    lines = ["".join(row) for row in rows.values()]
    assert len(lines) >= 3
    assert "".join(lines) == text.replace(" ", "")
    assert all(len(line) <= 4 and not line.startswith("!") for line in lines)
    short = _line(canvas, "별빛 아래에서", ["별빛", "아래에서"], 5)
    assert len({canvas.coords(item)[1] for item in _letters(short)[2:]}) == 1


@pytest.mark.parametrize("text", ["星空の下で光る", "별빛아래에서빛"])
def test_one_timed_phrase_sweeps_across_rows_and_can_rewind(canvas, text):
    view = _line(canvas, text, [text], 3)
    letters = _letters(view)

    def sung(fraction):
        view.show_sweep(0, fraction)
        return [canvas.itemcget(item, "fill") == DEFAULT.sung for item in letters]

    assert sung(1.0) == [True] * len(text)
    assert sung(0.0) == [False] * len(text)
    halfway = sung(0.65)
    assert all(halfway[:4]) and not halfway[-1]
    view.recentre(200)
    assert sung(0.65) == halfway


@pytest.mark.skipif(sys.platform != "win32", reason="Windows font linking")
@pytest.mark.parametrize(("text", "growing"), [("별빛", "별"), ("キャット", "キャッ")])
def test_grow_one_hangul_block_or_kana_group_at_a_time(canvas, text, growing):
    import time

    view = _line(canvas, text, [text], 10)
    if not all(bloom.can_animate(ch, FONT) for ch in text):
        pytest.skip("no linked font for this script")
    view.set_active(True)
    view.show_sweep(0, 0.18)
    view.advance_bloom(time.monotonic() + 0.105)
    hidden = "".join(canvas.itemcget(item, "text") for item in _letters(view)
                     if canvas.itemcget(item, "state") == "hidden")
    assert hidden == growing


def test_wrapped_word_stops_before_following_timed_word(canvas):
    view = _line(canvas, "星空の下で光る", ["星空の下", "で光る"], 3)
    view.show_sweep(0, 1.0)
    colors = [canvas.itemcget(item, "fill") for item in _letters(view)]
    assert colors == [DEFAULT.sung] * 4 + [DEFAULT.unsung] * 3


def test_composed_and_decomposed_syllables_share_timing(canvas):
    from unicodedata import normalize

    view = _line(canvas, normalize("NFD", "별빛 が"), ["별", "빛", "が"], 10)
    view.show_sweep(1, 1.0)
    assert [canvas.itemcget(item, "text") for item in _letters(view)] == ["별", "빛", "が"]
    assert [canvas.itemcget(item, "fill") for item in _letters(view)] == [
        DEFAULT.sung, DEFAULT.sung, DEFAULT.unsung]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows font linking")
def test_unsupported_supplementary_ideograph_keeps_native_text(canvas):
    import time

    view = _line(canvas, "A𠮷", ["A", "𠮷"], 10)
    view.set_active(True)
    view.show_sweep(1, 1.0)
    view.advance_bloom(time.monotonic() + 0.105)
    latin, ideograph = _letters(view)
    assert canvas.itemcget(latin, "state") == "hidden"
    assert canvas.itemcget(ideograph, "state") != "hidden"
    assert canvas.itemcget(ideograph, "fill") == DEFAULT.sung
