"""Time real Tk transitions on a private Windows desktop, without playback.

    py -3.12 research/benchmark_display.py --samples 20 --delay-ms 0 600

Zero uses the on-disk cache. Other values inject a synthetic provider delay.
The clock starts when Overlay detects the synthetic track and stops on Tk's
first idle callback with the expected visible row. This does not measure the
player poll, network, monitor scanout or physical compositor latency.
"""

import argparse
import ctypes
import os
import sys
import time
import uuid
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from types import SimpleNamespace


def isolated(samples, delays):
    """Bind this CLI's main thread before importing Tk or Lyrica."""
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = user.CloseDesktop.argtypes = [wintypes.HANDLE]
    name = "LyricaBenchmark-" + uuid.uuid4().hex
    # Read/write objects, create windows and menus, enumerate. No switch access.
    desktop = user.CreateDesktopW(name, None, None, 0, 0xC7, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())

    if not user.SetThreadDesktop(desktop):
        error = ctypes.get_last_error()
        user.CloseDesktop(desktop)
        raise ctypes.WinError(error)
    # Keep Tcl finalization on this same thread and desktop. Windows releases
    # the attached handle when this dedicated benchmark process exits.
    return transitions(samples, delays)


def transitions(samples, delays):
    from lyrica import app, providers
    from lyrica.lyrics import Lyrics, Precision
    from lyrica.sessions import Snapshot

    cases = [0, *(delay for _ in range(samples) for delay in delays)]
    tracks = [Snapshot(app="Benchmark", artist="Fixture", title=f"Sample {i}",
                       duration=180, ok=True, playing=True) for i in range(len(cases))]
    waits = {snap.title: delay for snap, delay in zip(tracks, cases, strict=True)}

    def fetch(artist, title, duration, album):
        time.sleep(waits[title] / 1000)
        return Lyrics(lines=[(0, "Row " + title), (60, "Next row")],
                      synced=True, source="fixture")

    providers.PROVIDERS = [SimpleNamespace(name="fixture", max_precision=Precision.LINE,
                                           fetch=fetch)]
    for snap in tracks:
        if not waits[snap.title]:
            providers.fetch_lyrics(snap.artist, snap.title, snap.duration)

    reader = SimpleNamespace(snapshot=tracks[0])
    app.create_reader = lambda **kwargs: reader
    app.artwork.available = lambda: False
    app.meter_mod.create_meter = app.meter_mod.NullMeter
    app.hotkeys.create_listener = app.hotkeys.NullListener
    app.tray.create_tray = lambda **kwargs: app.tray.NullTray()

    panel = app.Overlay()
    root = panel.root
    results = {d: [] for d in delays}
    failures = []
    record = panel._record_playback_latency
    index = 0
    card_ms = None

    def fail(_, exc, tb):
        failures.append(exc.with_traceback(tb))
        root.quit()

    def check_card(start):
        nonlocal card_ms
        if panel.canvas.itemcget(panel._title_item, "text") != tracks[index].title:
            raise RuntimeError("Unexpected card")
        card_ms = (time.monotonic() - start) * 1000

    def check_row(start, path):
        nonlocal index, card_ms
        view = panel._views[panel.line_index]
        if (not root.winfo_ismapped() or not view._visible
                or view.text != "Row " + tracks[index].title):
            raise RuntimeError("Missing or stale row")
        item = view._items[0][2]
        fill = panel.canvas.itemcget(item, "fill")
        if (panel.canvas.itemcget(item, "state") == "hidden"
                or app.glass.rgb_of(fill) == panel.palette.backdrop):
            raise RuntimeError("First glyph still hidden")
        elapsed = (time.monotonic() - start) * 1000
        delay = cases[index]
        if path != ("search" if delay else "local_cache") or card_ms is None:
            raise RuntimeError(f"Unexpected path or missing card for {delay} ms: {path}")
        if index:  # Discard the startup frame.
            results[delay].append((card_ms, elapsed))
        index += 1
        card_ms = None
        if index == len(tracks):
            root.quit()
        else:
            reader.snapshot = tracks[index]

    def observe(frame_started, now):
        track = panel._shown
        timing = track.timing
        first = timing.card_ms is None
        record(frame_started, now)
        if first and timing.card_ms is not None:
            root.after_idle(check_card, timing.detected_at)
        if track.timing is None:
            root.after_idle(check_row, timing.detected_at, timing.path)

    panel._record_playback_latency = observe
    root.report_callback_exception = fail
    root.after(10000 + sum(cases) + len(cases) * 2500, root.quit)
    print(f"Tk {root.tk.call('info', 'patchlevel')} {panel.width}x{panel.height} "
          f"beam={panel.beam is not None}", flush=True)
    app.chrome_mod.hold_timer_resolution(True)
    try:
        panel._tick()
        root.mainloop()
        if failures:
            raise failures[0]
        if index != len(tracks):
            raise TimeoutError(f"Completed {index} of {len(tracks)} transitions")
        return results
    finally:
        panel._workers.close()
        panel._drop_beam()
        panel.meter.close()
        app.chrome_mod.hold_timer_resolution(False)
        root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--delay-ms", nargs="+", type=int, default=[0, 600])
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Requires Windows")
    if args.samples < 2 or any(d < 0 for d in args.delay_ms):
        parser.error("Use at least two samples and non-negative delays")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    with TemporaryDirectory(prefix="lyrica-bench-") as folder:
        for key in list(os.environ):
            if key.startswith("LYRICA_"):
                del os.environ[key]
        os.environ.update(LYRICA_CACHE_DIR=folder, LYRICA_DJ_SETS="0", HOME=folder)
        results = isolated(args.samples, list(dict.fromkeys(args.delay_ms)))
    print("delay_ms stage count p50_ms p95_ms")
    for delay, rows in results.items():
        for i, stage in enumerate(("card", "lyrics")):
            values = [row[i] for row in rows]
            p95 = quantiles(values, n=100, method="inclusive")[94]
            print(delay, stage, len(values), f"{median(values):.1f}", f"{p95:.1f}")


if __name__ == "__main__":
    main()
