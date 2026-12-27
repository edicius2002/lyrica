import sys

from lyrica.app import main


def check_package() -> bool:
    """Exercise bundled resources and playback logic without starting the overlay."""
    import tkinter
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from lyrica import APP_ICON
    from lyrica.dj import Segment
    from lyrica.library.client import ClientStore, endpoint_url
    from lyrica.library.contract import playback_request
    from lyrica.sessions import Snapshot
    from lyrica.sessions.windows import WindowsSessionReader

    if sys.platform == "win32" and not WindowsSessionReader.available():
        return False
    if not APP_ICON.is_file() or not tkinter.Tcl().eval("info patchlevel"):
        return False
    url = "https://pi.example.ts.net:43831"
    song = Snapshot(app="Spotify.exe", title="Track", artist="Artist", duration=180,
                    playing=True, ok=True, position=5, playback_rate=1.5,
                    updated_at=datetime.now(UTC) - timedelta(seconds=4))
    at = song.live_position()
    request = playback_request(song, None)
    mix = Segment(60, 180, "Artist", "Track")
    with TemporaryDirectory() as folder:
        store = ClientStore(Path(folder) / "check.sqlite")
        return (endpoint_url(url) == url and request["source"] == "spotify"
                and store.cached(request) is None and 10.9 <= at < 12
                and mix.position(75) == 15 and mix.seek(15, 75) == 75)

if __name__ == "__main__":
    if sys.argv[1:] == ["--check-package"]:
        sys.exit(0 if check_package() else 1)
    main()
