"""The notification-area icon and starting with Windows (offline).

Nothing here creates a real icon or writes to a real registry: both would leave
something behind on the machine running the tests.
"""
import sys

import pytest

from lyrica import autostart, tray

# --- the menu ---------------------------------------------------------------

def test_every_menu_entry_names_an_action_the_overlay_handles():
    from lyrica.app import Overlay
    for entry in tray.MENU:
        if entry is not None:
            assert entry[2] in Overlay.ACTIONS, entry[1]


def test_the_menu_can_show_hide_resize_and_quit():
    actions = {e[2] for e in tray.MENU if e is not None}
    assert {"toggle", "quit", "bigger", "smaller", "reset"} <= actions


def test_menu_identifiers_are_unique_and_never_zero():
    # TrackPopupMenu returns 0 for "nothing was chosen", so an entry with that
    # identifier would fire every time the menu was dismissed.
    idents = [e[0] for e in tray.MENU if e is not None]
    assert 0 not in idents
    assert len(idents) == len(set(idents))


def test_the_shell_icon_contains_tray_and_window_sizes():
    from PIL import Image

    from lyrica import APP_ICON

    with Image.open(APP_ICON) as icon:
        assert {(16, 16), (32, 32), (48, 48)} <= icon.ico.sizes()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell icons")
def test_window_keeps_its_shell_icons_when_restored_from_the_tray(overlay):
    import ctypes
    from ctypes import wintypes

    from lyrica.chrome import window_handle

    def icons():
        hwnd = wintypes.HWND(window_handle(overlay.root))
        # WM_GETICON, first ICON_SMALL (caption), then ICON_BIG (switcher).
        return tuple(ctypes.windll.user32.SendMessageW(hwnd, 0x007F, size, 0)
                     for size in (0, 1))

    original = icons()
    assert all(original)
    for visible in (False, True):
        overlay.tray._on_message(0, tray.WM_TRAY, 0, tray.WM_LBUTTONUP)
        overlay._drain_actions()
        assert bool(overlay.root.winfo_ismapped()) == visible
    assert icons() == original


@pytest.mark.skipif(sys.platform != "win32", reason="Windows taskbar activation")
def test_pinned_relaunch_restores_one_taskbar_window_and_repeated_click_keeps_it_open(overlay):
    import ctypes
    from ctypes import wintypes

    from lyrica.chrome import window_handle

    hwnd = wintypes.HWND(window_handle(overlay.root))
    overlay._toggle_visible()
    assert not overlay.root.winfo_ismapped()
    for _ in range(2):
        overlay.tray._on_message(0, tray.WM_SHOW_OVERLAY, 0, 0)
        overlay._drain_actions()
        assert overlay.root.winfo_ismapped()
        assert window_handle(overlay.root) == hwnd.value
        style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
        assert style & 0x40000  # WS_EX_APPWINDOW
        assert not style & 0x80  # WS_EX_TOOLWINDOW


# --- the listener contract --------------------------------------------------

def test_a_platform_without_a_notification_area_says_so():
    null = tray.NullTray()
    assert not null.available
    null.start()
    assert null.poll() == []
    null.set_autostart(True)
    null.stop()             # safe having never started


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tray")
def test_choices_are_drained_oldest_first():
    icon = tray.WindowsTray()
    for action in ("toggle", "bigger", "quit"):
        icon._events.put(action)
    assert icon.poll() == ["toggle", "bigger", "quit"]
    assert icon.poll() == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tray")
def test_stopping_one_that_never_started_is_not_an_error():
    tray.WindowsTray().stop()


def test_the_platform_picks_the_tray_it_can_use():
    icon = tray.create_tray()
    if sys.platform == "win32":
        assert isinstance(icon, tray.WindowsTray)
    else:
        assert isinstance(icon, tray.NullTray)


# --- starting with Windows --------------------------------------------------

def test_a_source_checkout_cannot_offer_to_start_with_windows(monkeypatch):
    # The command would have to name an interpreter, a working directory and a
    # module, all of which move the moment the checkout does.
    monkeypatch.setattr(autostart, "frozen", lambda: False)
    assert autostart.command() is None
    assert not autostart.available()
    assert not autostart.enabled()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only registry")
def test_a_packaged_build_names_its_own_executable(monkeypatch):
    monkeypatch.setattr(autostart, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", r"C:\somewhere\Lyrica.exe")
    assert autostart.command() == r'"C:\somewhere\Lyrica.exe"'
    assert autostart.available()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only registry")
def test_an_entry_pointing_somewhere_else_does_not_count_as_enabled(monkeypatch):
    # A stale entry left by an executable since moved or deleted would
    # otherwise show a tick beside something that does nothing.
    import winreg
    monkeypatch.setattr(autostart, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", r"C:\here\Lyrica.exe")

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(winreg, "OpenKey", lambda *a, **k: FakeKey())
    monkeypatch.setattr(winreg, "QueryValueEx",
                        lambda *a: (r'"C:\elsewhere\Lyrica.exe"', 1))
    assert not autostart.enabled()

    monkeypatch.setattr(winreg, "QueryValueEx",
                        lambda *a: (r'"C:\HERE\lyrica.exe"', 1))
    assert autostart.enabled(), "the comparison should ignore case"


def test_changing_it_from_a_source_checkout_is_a_no_op(monkeypatch):
    monkeypatch.setattr(autostart, "frozen", lambda: False)
    assert autostart.set_enabled(True) is False


def test_every_module_imports_on_any_platform():
    """The whole package, imported, wherever this runs.

    Windows-only type machinery — `ctypes.wintypes`, `ctypes.WINFUNCTYPE` —
    does not exist elsewhere, so declaring a struct at module level breaks the
    import on every other platform. That is how this file first failed CI: a
    collection error, from a module the rest of the app imports unconditionally.
    """
    import importlib
    import pkgutil

    import lyrica

    for module in pkgutil.walk_packages(lyrica.__path__, "lyrica."):
        importlib.import_module(module.name)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tray")
def test_the_icon_is_removed_even_when_the_loop_ends_badly(monkeypatch):
    """A dead icon is left in the notification area until something asks it.

    Windows does not poll the icons it is showing: it drops one when a message
    to the owning window goes unanswered, which is what opening the notification
    area makes it do. So an instance that ends without `NIM_DELETE` leaves an
    icon that looks live until it is looked at, and several such endings look
    like several copies of the app.
    """
    icon = tray.WindowsTray()
    removed = []
    monkeypatch.setattr(icon, "_create", lambda user32: None)
    monkeypatch.setattr(icon, "_remove", lambda user32: removed.append(True))

    class Exploding:
        def __getattr__(self, name):
            def fail(*args):
                raise OSError("the message loop fell over")
            return fail

    # GetMessageW is reached through the local `user32`, so failing the whole
    # object covers however the loop is spelled.
    import lyrica.tray as tray_mod
    real = tray_mod.ctypes.windll.user32
    try:
        tray_mod.ctypes.windll.user32 = Exploding()
        with pytest.raises(OSError):
            icon._run()
    finally:
        tray_mod.ctypes.windll.user32 = real
    assert removed, "the icon was left behind"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tray")
def test_stopping_waits_for_the_icon_to_actually_go(monkeypatch):
    """`stop` posted a quit and returned, and the thread is a daemon.

    So a clean quit raced the interpreter shutdown: the thread that owns the
    icon was killed before it reached `NIM_DELETE` often enough to leave one
    behind on an ordinary `Esc`.
    """
    import threading
    icon = tray.WindowsTray()
    joined = []

    class Thread:
        def join(self, timeout=None):
            joined.append(timeout)

    icon._thread = Thread()
    icon._thread_id = threading.get_ident()
    icon.stop()
    assert joined, "stop returned without waiting for the icon to be removed"


@pytest.mark.skipif(sys.platform != "win32", reason="the overlay is Windows-first")
def test_the_overlay_puts_its_icon_away_even_when_the_loop_throws(overlay,
                                                                 monkeypatch):
    """`run` cleaned up on the far side of `mainloop` and nowhere else.

    So anything that came out of the loop other than a quit — an unhandled
    TclError from an `after` callback, most likely — skipped every `stop` below
    it, and the notification-area icon was one of them.
    """
    stopped = []
    monkeypatch.setattr(overlay.reader, "start", lambda: None)
    monkeypatch.setattr(overlay.hotkeys, "start", lambda: None)
    monkeypatch.setattr(overlay.tray, "start", lambda: None)
    monkeypatch.setattr(overlay, "_tick", lambda: None)
    monkeypatch.setattr(overlay.root, "mainloop",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(overlay.tray, "stop", lambda: stopped.append("tray"))
    monkeypatch.setattr(overlay.hotkeys, "stop", lambda: stopped.append("keys"))
    monkeypatch.setattr(overlay.reader, "stop", lambda: stopped.append("reader"))
    monkeypatch.setattr(overlay.meter, "close", lambda: stopped.append("meter"))
    with pytest.raises(RuntimeError):
        overlay.run()
    assert stopped == ["tray", "keys", "reader", "meter"]
