# Overlay rendering

## Word timing

The overlay interpolates the playback position between session updates. Word-timed sources provide the start and end of each highlighted word. A feathered boundary separates completed and pending glyphs. The default transition width is 12 pixels. At a representative 18 pixels per letter and 29 ms per letter, narrower transitions can complete within one display frame.

The glow uses a narrow Gaussian core and a broader field. Its duration follows the word duration. The independent growth animation reaches a default peak of 14%. Adjacent words move apart temporarily to preserve spacing. The renderer reserves room for the largest glyph and its effects before each row transition.

Tk font sizes use whole units. The renderer uses resampled glyph images during growth, then restores the original text items. This limits the number of cached images and avoids abrupt size changes. The [visual baselines](visual-baselines/README.md) document regression coverage.

## Vocal parts

TTML can assign each line to an agent and identify a person or group. The first two individual voices in a duet occupy opposite lanes in order of appearance. Shared lines and additional voices remain centered. A single performer or a source without voice annotations uses the center lane.

At the default displacement of 160 design pixels on a 900-pixel panel, lane centers are near 32% and 68% of the width. Long lines use the available space while reserving a 36-pixel optical margin and room for growth. A backing part uses independent timing and appears opposite the lead. A centered lead uses the right side for backing vocals. The layout reserves a 50-pixel row gap.

The panel hides simple enclosing parentheses on the backing row. Word-timed
responses keep their own clock. A line with no word timing or backing part
can also show a final parenthetical echo of up to five words or a short
interjection of up to two words. The panel estimates the response near the
end of that line and animates it with the usual sweep, glow and fades. The
estimate follows playback position and is capped across long pauses. It
does not measure the beat or the vocal onset. Entire parenthetical lines,
inline asides and ambiguous suffixes stay in the lead. Cached text and
source timestamps remain intact.

## Border and compositing

[Beam rendering](../src/lyrica/beam.py) determines color around the perimeter. [Halo rendering](../src/lyrica/halo.py) determines the intensity at each pixel. The outer portion uses a [layered companion window](../src/lyrica/chrome/layered.py). Audio levels influence the motion while the artwork determines the palette.

The border uses output level measurements. The [tempo experiment](../research/viability/probe_envelope_tempo.py) and [catalog comparison](../research/viability/probe_bpm.py) document limitations of beat estimates. At larger scales, transferring the rendered bitmap to the compositor can exceed the frame budget. Use the [display settings](configuration.md#display) to adjust the effect.

The [historical rendering notes](https://github.com/edicius2002/lyrica/blob/7a80cf797ad1e671be32d7b8e63c35765b4cfff6/README.md) preserve the original measurements.
