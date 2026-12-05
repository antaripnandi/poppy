"""Local app lookup and scoped browser tab inspection."""

import ctypes as ct
from ctypes import wintypes
import os
import time

import psutil

from poppy.core.dictation_windows import (
    _Input, _InputData, _KeyInput, _focused_window, _oleaut, _uia_method, _uia_object, _user32, focused_target,
)
from poppy.core.system_features import _windows_com_interface


_BROWSERS = frozenset({"dia.exe", "chrome.exe", "brave.exe", "msedge.exe", "firefox.exe",
                       "vivaldi.exe", "opera.exe", "arc.exe", "zen.exe"})


def shell_app(name):
    """Resolve one of the supplied display names in a single AppsFolder scan."""
    import pythoncom
    from pywintypes import com_error
    from win32com.client import Dispatch

    names = (name,) if isinstance(name, str) else name
    matches = {alias: [] for alias in names}
    initialized = False
    folder = None
    try:
        try:
            pythoncom.CoInitialize()
            initialized = True
        except pythoncom.com_error:
            pass
        folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
        if folder is None:
            return None
        for item in folder.Items():
            label = item.Name
            matching = matches.get(label.casefold())
            if matching is not None:
                matching.append((label, item.Path))
    except com_error:
        return None
    finally:
        folder = None
        if initialized:
            pythoncom.CoUninitialize()
    for matching in matches.values():
        if len(matching) == 1 and matching[0][1]:
            label, app_id = matching[0]
            return {"name": label, "cmd": f"shell:AppsFolder\\{app_id}"}
    return None


def launch_app(command):
    prefix = "shell:AppsFolder\\"
    if not command.startswith(prefix):
        os.startfile(command)
        return
    import pythoncom
    from pywintypes import com_error
    from win32com.client import Dispatch

    initialized = False
    folder = item = None
    try:
        try:
            pythoncom.CoInitialize()
            initialized = True
        except pythoncom.com_error:
            pass
        folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
        item = folder.ParseName(command.removeprefix(prefix)) if folder is not None else None
        if item is None:
            raise OSError("The packaged app is no longer registered.")
        item.InvokeVerb("open")
    except com_error as error:
        raise OSError("Windows did not launch the packaged app.") from error
    finally:
        item = folder = None
        if initialized:
            pythoncom.CoUninitialize()


def foreground_window():
    import win32gui
    import win32process

    hwnd = win32gui.GetForegroundWindow()
    return (hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]) if hwnd else None


def discord_field():
    window = foreground_window()
    try:
        if window and psutil.Process(window[1]).name().casefold() in {
            "discord.exe", "discordcanary.exe", "discordptb.exe",
        }:
            focused = focused_target()
            if focused and focused[0][0] == window[0]:
                return focused[0]
    except psutil.Error:
        pass
    return None


def active_window_title(window):
    import win32gui
    import win32process

    hwnd, pid = window
    if not win32gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return ""
    return win32gui.GetWindowText(hwnd).strip()[:180]


def type_in_field(text, expected=None, *, limit=500):
    """Type printable Unicode into the selected editable field, without a submit key."""
    if not text or len(text) > limit or not all(char.isprintable() for char in text):
        return False
    focused = focused_target()
    if focused is None or (expected is not None and focused[0] != expected):
        return False
    import win32process

    if win32process.GetWindowThreadProcessId(focused[0][0])[1] == os.getpid():
        return False
    user = _user32()
    if any(user.GetAsyncKeyState(key) < 0 for key in (0x10, 0x11, 0x12, 0x5b, 0x5c, 0x01)):
        return False
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    units = [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]
    inputs = (_Input * (2 * len(units)))(*(
        _Input(1, _InputData(key=_KeyInput(0, unit, flag, 0, 0)))
        for unit in units for flag in (4, 6)
    ))
    if _focused_window() != focused[0][:2]:
        return False
    count = user.SendInput(len(inputs), inputs, ct.sizeof(_Input))
    if count < len(inputs) and count % 2:
        user.SendInput(1, ct.byref(inputs[count]), ct.sizeof(_Input))
    return count == len(inputs)


def browser_tabs(window, *, activate=None, cancelled=None, include_notepad=False):
    """Read tab titles from browser chrome or tabbed Notepad on a worker thread."""
    import win32gui
    import win32process

    hwnd, pid = window
    if not win32gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return None
    try:
        name = psutil.Process(pid).name().casefold()
        if name not in _BROWSERS and not (include_notepad and name == "notepad.exe"):
            return None
        with _windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                    "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (client, _):
            _uia_method(client, 61, wintypes.DWORD)(client, 250)
            _uia_method(client, 63, wintypes.DWORD)(client, 250)
            with _uia_object(client, 6, (wintypes.HWND, hwnd)) as root:
                with _uia_object(client, 14) as walker:
                    if not root or not walker:
                        return []
                    if activate is None:
                        return _tab_names(walker, root)
                    return _select_tab(walker, root, window, activate, cancelled)
    except (OSError, psutil.Error, win32gui.error):
        return []


def _tab_names(walker, root, inspect=None):
    tabs = []
    budget = 350
    deadline = time.monotonic() + 1.0
    first = _uia_method(walker, 4, ct.c_void_p, ct.POINTER(ct.c_void_p))
    sibling = _uia_method(walker, 6, ct.c_void_p, ct.POINTER(ct.c_void_p))

    def visit(parent, depth):
        nonlocal budget
        item = ct.c_void_p()
        try:
            if first(walker, parent, ct.byref(item)) < 0:
                return
            while item and budget and len(tabs) < 60 and time.monotonic() < deadline:
                budget -= 1
                control = ct.c_int()
                if _uia_method(item, 21, ct.POINTER(ct.c_int))(item, ct.byref(control)) >= 0:
                    if control.value == 50019:  # TabItem
                        name = ct.c_void_p()
                        try:
                            if _uia_method(item, 23, ct.POINTER(ct.c_void_p))(item, ct.byref(name)) >= 0 and name:
                                title = ct.wstring_at(name, min(180, _oleaut().SysStringLen(name))).strip()
                                if title:
                                    tabs.append(title)
                                    if inspect:
                                        inspect(title, item)
                        finally:
                            if name:
                                _oleaut().SysFreeString(name)
                    elif control.value != 50030 and depth < 10:  # Never walk a web document.
                        visit(item, depth + 1)
                following = ct.c_void_p()
                status = sibling(walker, item, ct.byref(following))
                _uia_method(item, 2)(item)
                item = following
                if status < 0:
                    break
        finally:
            if item:
                _uia_method(item, 2)(item)

    visit(root, 0)
    return tabs


def _select_tab(walker, root, window, title, cancelled):
    from uuid import UUID
    from poppy.core.system_controls import GUID

    selection = GUID.from_buffer_copy(UUID("a8efa66a-0fda-421a-9194-38021f3578ea").bytes_le)
    matches = []

    def collect(label, element):
        if title.casefold() in label.casefold():
            with _uia_object(element, 14, (ct.c_int, 10010),
                             (ct.POINTER(GUID), ct.byref(selection))) as pattern:
                if pattern:
                    _uia_method(pattern, 1)(pattern)
                    matches.append((label, pattern))

    try:
        _tab_names(walker, root, collect)
        exact = [match for match in matches if match[0].casefold() == title.casefold()]
        candidates = exact or matches
        if len(candidates) != 1 or foreground_window() != window or cancelled.is_set():
            return []
        label, pattern = candidates[0]
        selected = wintypes.BOOL()
        if (_uia_method(pattern, 3)(pattern) >= 0
                and _uia_method(pattern, 6, ct.POINTER(wintypes.BOOL))(pattern, ct.byref(selected)) >= 0
                and selected.value and foreground_window() == window):
            return [label]
        return []
    finally:
        for _, pattern in matches:
            _uia_method(pattern, 2)(pattern)
