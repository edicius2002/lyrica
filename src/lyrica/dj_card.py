"""Presentation of a song within a continuous video in the existing Tk panel."""
import math
from tkinter import font as tkfont

from lyrica import glass


def clock(at: float) -> str:
    minutes, seconds = divmod(max(0, int(at)), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"


def set_title(title: str) -> str:
    return title.partition(" | ")[0].strip()


def badge(slot):
    if not slot.song.title:
        return slot.status or "Sin identificar", "#f0c990"
    if slot.confirmed:
        return "✓  Confirmada por audio", "#94e9bf"
    return "Según la lista", "#f0c990"


class Header:
    """The set clock and provenance stay distinct from the song's own clock."""

    def __init__(self, canvas):
        self.canvas = canvas
        self.context = canvas.create_text(0, 0, anchor="w", state="hidden", tags="dj")
        self.status = canvas.create_text(0, 0, anchor="e", state="hidden", tags="dj")
        self.bars = [canvas.create_line(0, 0, 0, 0, capstyle="round", state="hidden", tags="dj")
                     for _ in range(5)]
        self.slot = self.scale = self.last = self.started = None
        self.delay = canvas.create_text(0, 0, state="hidden", tags=("dj", "dj-delay"))
        self.buttons = []
        for sign in ("\u2212", "+"):
            box = canvas.create_oval(0, 0, 0, 0, fill="#252735", outline="#555866",
                                     state="hidden", tags=("dj", "dj-delay"))
            label = canvas.create_text(0, 0, text=sign, fill="#f7f6fc",
                                       state="hidden", tags=("dj", "dj-delay"))
            self.buttons.append((box, label))
        self.level = 0.0
        self._credit = None
        self.cover = None

    def text(self, panel, snap):
        song = panel._shown.mix.song
        key = song.title, song.artist, snap.title, panel.chrome.scale
        if key != self._credit:
            self._credit = key
            title = song.title or set_title(snap.title)
            limit = panel.chrome.px(315)
            self._strings = (panel._fit(title, panel._title_font, limit),
                             panel._fit(song.artist or "YouTube DJ", panel._artist_font, limit))
        return self._strings

    def sync(self, panel, snap, now):
        slot = panel._shown.mix
        if slot is None:
            if self.slot is not None:
                self.canvas.itemconfigure("dj", state="hidden")
                self.slot = self.last = self.cover = None
                self.canvas.itemconfigure(panel._title_item, fill=panel.palette.title)
                self.canvas.itemconfigure(panel._artist_item, fill=panel.palette.artist)
            return
        if slot is not self.slot or self.scale != panel.chrome.scale:
            self.started = now
            self.slot = slot
            self.scale = panel.chrome.scale
            self.last = None
            self.font = tkfont.Font(root=panel.root, family="Segoe UI", size=-panel.chrome.px(13))
            label, tint = badge(slot)
            self.canvas.itemconfigure("dj", state="normal")
            self.canvas.itemconfigure(self.status, text=label, font=self.font, fill=tint)
            self.canvas.itemconfigure(self.context, font=self.font)
            self.canvas.itemconfigure("dj-delay", state="normal" if slot.song.title else "hidden")
            self.canvas.itemconfigure(self.delay, font=("Segoe UI Semibold", -panel.chrome.px(14)))
            for _, label in self.buttons:
                self.canvas.itemconfigure(label, font=("Segoe UI Semibold", -panel.chrome.px(18)))
            for bar in self.bars:
                self.canvas.itemconfigure(bar, width=panel.chrome.px(3), fill=tint)
            self.canvas.tag_raise("dj")
        second = int(snap.live_position())
        key = (second, panel.width, panel.palette.artist, panel._compact, panel.offset)
        if key != self.last:
            self.last = key
            value = f"{panel.offset:+.2f} s" if panel.offset else "0.00 s"
            self.canvas.itemconfigure(self.delay, text=value,
                                      fill="#ffdb96" if panel.offset else panel.palette.title)
            demo = "Demo  ·  " if slot.key.startswith("demo/") else ""
            name = set_title(snap.title) if slot.song.title else snap.artist or "YouTube"
            suffix = "  ·  " + clock(second)
            room = panel.width - panel.chrome.px(310) - self.font.measure(suffix)
            text = panel._fit(demo + name, self.font, max(0, room)) + suffix
            self.canvas.itemconfigure(self.context, text=text, fill=panel.palette.artist)

    def layout(self, panel):
        px, c = panel.chrome.px, self.canvas
        left, top = px(18), panel._card_y
        size = panel._thumb_size
        c.coords(panel._thumb_item, left + size // 2, top + size // 2)
        if panel._thumb_image is not None:
            c.coords(panel._thumb_image, left, top)
        self.x = left + size + px(14)
        self.mid = top + size // 2
        self.right = panel.width - px(20)
        c.coords(self.context, self.x, top + size - px(7))
        status_y = self.mid - px(16) if panel._shown.mix.song.title else self.mid
        c.coords(self.status, self.right - px(40), status_y)
        self.cy = self.mid + px(14)
        self.radius = px(13)
        cx = self.right - px(111)
        c.coords(self.delay, cx, self.cy)
        self.centres = (cx - px(54), cx + px(54))
        for x, (box, label) in zip(self.centres, self.buttons, strict=True):
            r = self.radius
            c.coords(box, x - r, self.cy - r, x + r, self.cy + r)
            c.coords(label, x, self.cy - px(1))
        self._place_text(panel, 0)

    def hit(self, x, y):
        if self.slot and self.slot.song.title and abs(y - self.cy) <= self.radius:
            for cx, step in zip(self.centres, (-.25, .25), strict=True):
                if abs(cx - x) <= self.radius:
                    return self.slot, step
        return None

    def _place_text(self, panel, dy):
        px = panel.chrome.px
        self.canvas.coords(panel._title_item, self.x, self.mid - px(19) + dy)
        self.canvas.coords(panel._artist_item, self.x, self.mid + px(4) + dy)

    def reveal_cover(self, image, photo, now):
        from PIL import Image, ImageDraw

        sleeve = image.convert("RGBA")
        mask = Image.new("L", sleeve.size)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, image.width - 1, image.height - 1), radius=image.width // 7, fill=255)
        sleeve.putalpha(mask)
        self.cover = sleeve, photo, now

    def advance(self, panel, now, playing):
        px = panel.chrome.px
        if self.cover:
            sleeve, photo, start = self.cover
            progress = min(1, max(0, (now - start) / .22))
            if progress == 1:
                photo.paste(sleeve)
                self.cover = None
            else:
                frame = sleeve.copy()
                frame.putalpha(sleeve.getchannel("A").point(lambda a: a * progress))
                photo.paste(frame)
        if self.started is not None:
            t = min(1.0, max(0.0, (now - self.started) / .28))
            ease = (1 - t) ** 3
            self._place_text(panel, round(px(7) * ease))
            for item, colour in ((panel._title_item, panel.palette.title),
                                 (panel._artist_item, panel.palette.artist)):
                rgb = glass.rgb_of(colour)
                fill = glass.hex_of(tuple(v * (1 - .8 * ease) for v in rgb))
                self.canvas.itemconfigure(item, fill=fill)
            if t == 1:
                self.started = None
        for i, bar in enumerate(self.bars):
            x = self.right - px(6) * i
            amplitude = self.level if playing else 0
            height = px(2 + amplitude * (6 + 4 * math.sin(now * 9 + i * 1.6)))
            self.canvas.coords(bar, x, self.mid - height, x, self.mid + height)
        return self.started is not None or self.cover is not None
