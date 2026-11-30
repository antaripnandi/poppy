"""Verified Windows operations exposed to a live conversation."""

import ctypes as ct
from dataclasses import dataclass
import os
from pathlib import Path
import re
import time

import psutil
import win32con
import win32gui
import win32process
from pywintypes import error as WindowsError

from poppy.core import dictation_windows as native
from poppy.core.desktop_actions import foreground_window, launch_app, shell_app
from poppy.core.system_features import AppLauncherIndexer, current_desktop_windows


def words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def mentioned(name, speech):
    name = words(name)
    return bool(name and f" {name} " in f" {words(speech)} ")


_APP_ALIASES = {"editor": "notepad", "note pad": "notepad", "di": "dia", "d i": "dia", "terminal": "windows terminal"}
_APP_EXES = {"windows terminal": {"windowsterminal", "wt"}, "notepad": {"notepad"},
             "file explorer": {"explorer"}, "task manager": {"taskmgr"}, "calculator": {"calculatorapp"},
             "dia": {"dia"}, "spotify": {"spotify"}}


def _app_window(label):
    names = _APP_EXES.get(words(label), {words(label).replace(" ", "")})
    candidates = []
    for hwnd, title in current_desktop_windows():
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            process_name = Path(psutil.Process(pid).name()).stem.casefold()
        except (WindowsError, psutil.Error):
            continue
        if process_name in names:
            candidates.append(((hwnd, pid), title))
    active = foreground_window()
    for window, title in candidates:
        if window == active:
            return window, title
    return candidates[0] if len(candidates) == 1 else None


def _activate(window):
    hwnd, pid = window
    if not win32gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    if foreground_window() != window:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except WindowsError:
            return False
    return foreground_window() == window


def open_registered_app(name, cancel):
    label = _APP_ALIASES.get(words(name), words(name))
    entry = shell_app(label) or (shell_app("terminal") if label == "windows terminal" else None)
    if entry is None:
        entry = next((item for item in AppLauncherIndexer.get_installed_apps()
                      if words(item["name"]) == label and item["cmd"] != "lock"), None)
    if entry is None:
        return {"error": "app_not_found", "app": name}, None
    existing = _app_window(label)
    if cancel.is_set():
        return {"error": "cancelled"}, None
    if existing:
        window, _ = existing
        if _activate(window):
            return {"verified": True, "focused": True, "app": entry["name"]}, window
        return {"error": "focus_not_verified", "app_open": True, "app": entry["name"]}, None
    launch_app(entry["cmd"])
    for _ in range(28):
        if cancel.wait(0.12):
            return {"error": "cancelled"}, None
        opened = _app_window(label)
        if opened:
            window, _ = opened
            focused = foreground_window() == window
            return {"verified": True, "focused": focused, "app": entry["name"]}, window if focused else None
    return {"error": "launch_requested_unverified", "app": entry["name"]}, None


def switch_window(title, cancel):
    key = words(title)
    windows = current_desktop_windows()
    matches = [(hwnd, label) for hwnd, label in windows if words(label) == key]
    if not matches:
        matches = [(hwnd, label) for hwnd, label in windows if mentioned(key, label)]
    if len(matches) != 1:
        return {"error": "ambiguous_window" if matches else "window_not_found"}, None
    hwnd, label = matches[0]
    window = hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]
    if cancel.is_set() or not _activate(window):
        return {"error": "focus_not_verified"}, None
    return {"verified": True, "title": label[:160]}, window


@dataclass(frozen=True)
class Editor:
    target: tuple
    window: tuple
    title: str
    text: str
    selection: tuple


@dataclass(frozen=True)
class Edit:
    document: Editor
    offset: int
    before: str
    after: str
    block_start: int
    block: str


def _message(hwnd, message, first=0, second=0):
    result = ct.c_size_t()
    if not native._user32().SendMessageTimeoutW(hwnd, message, first, second, 3, 150, ct.byref(result)):
        raise OSError("The editor did not respond.")
    return result.value


def _native_editor():
    target = native._focused_window()
    window = foreground_window()
    if not target or not window or window[0] != target[0] or window[1] == os.getpid():
        return None
    hwnd = target[1]
    if (not native._is_win32_edit(win32gui.GetClassName(hwnd))
            or win32gui.GetWindowLong(hwnd, -16) & 0x820):
        return None
    length = _message(hwnd, win32con.WM_GETTEXTLENGTH)
    if length > 32768:
        return None
    buffer = ct.create_unicode_buffer(length + 1)
    received = _message(hwnd, win32con.WM_GETTEXT, length + 1, ct.addressof(buffer))
    if received > length:
        return None
    start, end = ct.c_uint32(), ct.c_uint32()
    _message(hwnd, 0x00B0, ct.addressof(start), ct.addressof(end))  # EM_GETSEL
    title = win32gui.GetWindowText(window[0])
    if native._focused_window() != target or end.value > received:
        return None
    return Editor(target, window, title, buffer.value, (start.value, end.value))


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _slice_text(text, start, end):
    return text.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le")


def _edit_content(text, multiline):
    return all(char.isprintable() or multiline and char in "\r\n" for char in text)


def write_editor(kind, text, expected, focus_at_speech, authorized_window, last, cancel):
    editor = _native_editor()
    if editor is None:
        return {"error": "verified_editor_unavailable"}, None
    if (authorized_window != editor.window and focus_at_speech != editor.target
            and not (last and last.document.target == editor.target and kind != "insert_text")):
        return {"error": "editor_changed"}, None
    start, end = editor.selection
    block_start, block_left, block_right = start, "", ""
    if kind != "insert_text" and last:
        previous = last.document
        if (previous.target, previous.window, previous.title, previous.text) != (
                editor.target, editor.window, editor.title, editor.text):
            return {"error": "last_edit_changed"}, None
        if kind == "undo_edit":
            start, end = last.offset, last.offset + _units(last.after)
            text = last.before
        else:
            # Find a unique literal inside the last insertion only.
            if not expected or last.block.count(expected) != 1:
                return {"error": "requested_text_not_unique_in_last_edit"}, None
            block_start = last.block_start
            block_left, block_right = last.block.split(expected, 1)
            start = block_start + _units(block_left)
            end = start + _units(expected)
    elif kind != "insert_text" and (kind == "undo_edit" or start == end
                                     or expected != _slice_text(editor.text, start, end)):
        return {"error": "select_the_text_to_revise"}, None
    hwnd = editor.target[1]
    multiline = bool(win32gui.GetWindowLong(hwnd, -16) & win32con.ES_MULTILINE)
    if not _edit_content(text, multiline):
        return {"error": "unsupported_text_or_editor_format"}, None
    before = _slice_text(editor.text, start, end)
    left, right = _slice_text(editor.text, 0, start), _slice_text(editor.text, end, _units(editor.text))
    if cancel.is_set() or _native_editor() != editor:
        return {"error": "editor_changed"}, None
    if (start, end) != editor.selection:
        _message(hwnd, 0x00B1, start, end)  # EM_SETSEL
    verified_selection = Editor(editor.target, editor.window, editor.title, editor.text, (start, end))
    if cancel.is_set() or _native_editor() != verified_selection:
        return {"error": "selection_changed"}, None
    buffer = ct.create_unicode_buffer(text)
    try:
        _message(hwnd, 0x00C2, 1, ct.addressof(buffer))  # EM_REPLACESEL, retain native undo.
    except OSError:
        return {"error": "edit_unverified", "do_not_retry": True}, None
    after = _native_editor()
    if (not after or after.target != editor.target or after.window != editor.window
            or after.text.replace("\r\n", "\n").replace("\r", "\n") !=
            (left + text + right).replace("\r\n", "\n").replace("\r", "\n")):
        return {"error": "edit_unverified", "do_not_retry": True}, None
    # RichEdit can normalize line endings. Keep the exact post-write span for follow-ups.
    right_length = _units(right)
    actual = _slice_text(after.text, start, _units(after.text) - right_length)
    return ({"verified": True, "operation": kind, "characters": len(actual)},
            Edit(after, start, before, actual, block_start, block_left + actual + block_right))
