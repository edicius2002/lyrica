"""Local, deterministic walkthrough. No browser, remote lookups or player actions."""
import io
import math
from datetime import UTC, datetime

from lyrica.dj import Segment, Slot
from lyrica.lyrics import Lyrics
from lyrica.sessions import Snapshot


def cover(key):
    from PIL import Image, ImageDraw

    if key == "demo/voice":
        image = Image.new("RGB", (256, 256), "#251447")
        pen = ImageDraw.Draw(image)
        for y in range(160):
            pen.line((0, y, 255, y), fill=(54 + y, 22 + y // 3, 106 + y // 4))
        pen.ellipse((57, 47, 199, 189), fill="#ffb55c")
        for y in range(153, 256):
            pen.line((0, y, 255, y), fill=(97 - (y - 153) // 2, 48, 121))
            if y % 5 == 0:
                r = int(55 + 17 * math.sin(y) - (y - 153) * .4)
                pen.line((128 - r, y, 128 + r, y), fill="#ff9653", width=2)
    else:
        image = Image.new("RGB", (256, 256), "#0b233e" if key == "demo/list" else "#47171e")
        pen = ImageDraw.Draw(image)
        for i in range(26):
            a = i * math.tau / 26
            x, y = 128 + 115 * math.cos(a), 128 + 115 * math.sin(a)
            pen.arc((x - 115, y - 115, x + 115, y + 115),
                    180 + math.degrees(a), 268 + math.degrees(a), fill="#ffdb95", width=3)
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class Demo:
    duration = 22

    def __init__(self, now):
        self.start = now
        self.search = Slot("demo/search", Segment(0, 3860, "", ""), ready=True,
                           status="Buscando canción…")
        self.track = Slot("demo/list", Segment(3860, 4150, "Yak", "Reparations"), ready=True)
        self.voice = Slot("demo/voice", Segment(0, 30, "Vera Sur", "Luz de madrugada"),
                          confirmed=True)
        lines = ["La noche cambia de color", "Y el cielo vuelve a respirar",
                 "Las luces flotan sobre el mar", "Ya va a amanecer"]
        self.lyrics = Lyrics(synced=True, lines=[(i * 3, line) for i, line in enumerate(lines)])
        for t, line in self.lyrics.lines:
            step = 3 / len(line.split())
            self.lyrics.words.append([(t + i * step, t + (i + 1) * step, word)
                                      for i, word in enumerate(line.split())])

    def frame(self, now):
        elapsed = now - self.start
        if elapsed >= self.duration:
            return None
        if elapsed < 9:
            slot = self.search if elapsed < 3 else self.track
            title, pos = "Marlon Hoffstadt B2B Malugi | Boiler Room London", 3857 + elapsed
        else:
            slot = self.voice
            if elapsed >= 11:
                slot.lyrics, slot.ready = self.lyrics, True
            title, pos = "Sesión nocturna", elapsed - 9
        return Snapshot(app="Lyrica Demo", ok=True, playing=True, title=title,
                        artist="Boiler Room", duration=5006, position=pos,
                        updated_at=datetime.now(UTC)), slot
