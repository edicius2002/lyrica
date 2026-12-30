"""Windows playback arbitration using per-process render levels."""

import ctypes
import logging
import sys
from pathlib import PureWindowsPath

from lyrica.library.contract import is_spotify_app
from lyrica.sessions.browsers import browser_family

logger = logging.getLogger(__name__)


def audio_identity(app: str) -> str:
    """Match a media-session app ID to its executable name or packaged app ID."""
    family = browser_family(app)
    if family:
        return "msedge.exe" if family == "edge" else family + ".exe"
    if is_spotify_app(app):
        return "spotify.exe"
    name = PureWindowsPath(app).name.casefold()
    if "!" in name:
        return name
    if name.startswith("msedge.userdata.") or name in {"msedge", "microsoft edge"}:
        return "msedge.exe"
    return name if "." in name else name + ".exe"


def _packaged_id(pid):
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    open_process = kernel.OpenProcess
    open_process.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(open_process(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(256)
        length = wintypes.UINT(len(buffer))
        if kernel.GetApplicationUserModelId(handle, ctypes.byref(length), buffer) == 0:
            return buffer.value.casefold()
    finally:
        kernel.CloseHandle(handle)
    return None


def _endpoint_sources(device):
    from comtypes import CLSCTX_ALL, COMError
    from psutil import Error, Process
    from pycaw.api.audiopolicy import (
        IAudioSessionControl2,
        IAudioSessionManager2,
        ISimpleAudioVolume,
    )
    from pycaw.api.endpointvolume import IAudioEndpointVolume, IAudioMeterInformation

    def activate(interface):
        return device.Activate(interface._iid_, CLSCTX_ALL, None).QueryInterface(interface)

    endpoint = activate(IAudioEndpointVolume)
    if endpoint.GetMute() or endpoint.GetMasterVolumeLevelScalar() <= 0:
        return set()

    sessions = activate(IAudioSessionManager2).GetSessionEnumerator()
    heard = set()
    for index in range(sessions.GetCount()):
        try:
            session = sessions.GetSession(index)
            if session.GetState() != 1:  # AudioSessionStateActive
                continue
            volume = session.QueryInterface(ISimpleAudioVolume)
            if volume.GetMute() or volume.GetMasterVolume() <= 0:
                continue
            if session.QueryInterface(IAudioMeterInformation).GetPeakValue() <= 0.0001:
                continue
            pid = session.QueryInterface(IAudioSessionControl2).GetProcessId()
            if pid:
                heard.add(Process(pid).name().casefold())
                app_id = _packaged_id(pid)
                if app_id:
                    heard.add(app_id)
        except (COMError, Error, OSError):
            continue  # A process can exit while the session enumerator is in use.
    return heard


def _render_sources():
    from comtypes import COMError
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.utils import AudioUtilities

    devices = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(
        EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)
    heard = set()
    for index in range(devices.GetCount()):
        try:
            heard.update(_endpoint_sources(devices.Item(index)))
        except (COMError, OSError):
            continue  # Other live outputs can still contribute after a headset disconnects.
    return heard


def audible_processes() -> set[str]:
    """Read peak levels on the worker thread. Return only ordinary strings across apartments."""
    if sys.platform != "win32":
        return set()
    try:
        from comtypes import CoInitialize, COMError, CoUninitialize
    except (ImportError, OSError):
        return set()
    try:
        CoInitialize()
        try:
            return _render_sources()
        finally:
            CoUninitialize()
    except (COMError, OSError, ImportError):
        logger.debug("Windows audio-session meters unavailable", exc_info=True)
        return set()
