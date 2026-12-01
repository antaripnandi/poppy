"""Read and select text in a focused Windows accessibility editor."""

import ctypes as ct
from ctypes import wintypes as wt
import time
from uuid import UUID

import psutil

from poppy.core import dictation_windows as native
from poppy.core.desktop_actions import foreground_window
from poppy.core.system_controls import GUID
from poppy.core.system_features import _windows_com_interface


_TEXT_PATTERN = GUID.from_buffer_copy(UUID("32eba289-3583-42c9-9c59-3b6d9a1e9b6a").bytes_le)
_VALUE_PATTERN = GUID.from_buffer_copy(UUID("a94cd8b1-0844-4cd6-9d2d-640537ab39e9").bytes_le)
MAX_EDITOR_TEXT = 8192


def _string(obj, slot):
    value = ct.c_void_p()
    api = native._oleaut()
    try:
        if native._uia_method(obj, slot, ct.POINTER(ct.c_void_p))(obj, ct.byref(value)) < 0:
            return None
        return ct.wstring_at(value, min(MAX_EDITOR_TEXT + 1, api.SysStringLen(value))) if value else ""
    finally:
        if value:
            api.SysFreeString(value)


def _read_selection(element):
    with native._uia_object(element, 14, (ct.c_int, 10014),
                            (ct.POINTER(GUID), ct.byref(_TEXT_PATTERN))) as pattern:
        if pattern:
            with native._uia_object(pattern, 7) as document, native._uia_object(pattern, 5) as ranges:
                if document and ranges:
                    whole = native._range_text(document, MAX_EDITOR_TEXT + 1)
                    count = ct.c_int()
                    if whole is None or len(whole) > MAX_EDITOR_TEXT or native._uia_method(
                            ranges, 3, ct.POINTER(ct.c_int))(ranges, ct.byref(count)) < 0 or count.value != 1:
                        return None
                    with native._uia_object(ranges, 4, (ct.c_int, 0)) as selection:
                        if not selection:
                            return None
                        selected = native._range_text(selection, MAX_EDITOR_TEXT + 1)
                        move_end = native._uia_method(document, 15, ct.c_int, ct.c_void_p, ct.c_int)
                        if selected is None or move_end(document, 1, selection, 0) < 0:
                            return None
                        prefix = native._range_text(document, MAX_EDITOR_TEXT + 1)
                        if prefix is not None and whole.startswith(prefix + selected):
                            length = lambda text: len(text.encode("utf-16-le")) // 2
                            return whole, (length(prefix), length(prefix + selected))
                        return None
    return None


def _read(element):
    selection = _read_selection(element)
    if selection is not None:
        return selection
    with native._uia_object(element, 14, (ct.c_int, 10002),
                            (ct.POINTER(GUID), ct.byref(_VALUE_PATTERN))) as value:
        text = _string(value, 4) if value else None
        # An empty value establishes the only possible insertion point.
        return (text, None if text else (0, 0)) if text is not None and len(text) <= MAX_EDITOR_TEXT else None


def read_editor(target):
    if native._focused_window() != target[:2]:
        return None
    result = native._automation_edit_id(_read)
    if result and result[0] == target[2] and native._focused_window() == target[:2]:
        return result[1]
    return None


def select_text(target, text, cancel):
    def select(element):
        with native._uia_object(element, 14, (ct.c_int, 10014),
                                (ct.POINTER(GUID), ct.byref(_TEXT_PATTERN))) as pattern:
            if not pattern:
                return False
            with native._uia_object(pattern, 7) as document:
                if not document:
                    return False
                api = native._oleaut()
                api.SysAllocString.argtypes = (ct.c_wchar_p,)
                api.SysAllocString.restype = ct.c_void_p
                value = api.SysAllocString(text)
                try:
                    with native._uia_object(document, 8, (ct.c_void_p, value), (wt.BOOL, 0), (wt.BOOL, 0)) as match:
                        return bool(match and native._focused_window() == target[:2] and not cancel.is_set()
                                    and native._uia_method(match, 16)(match) >= 0)
                finally:
                    api.SysFreeString(value)

    # Recheck the full provider identity before selecting any text.
    focused = native.focused_target()
    if not focused or focused[0] != target or cancel.is_set():
        return False
    result = native._automation_edit_id(select)
    return bool(result and result[0] == target[2] and result[1])


def discord_window(window):
    try:
        return bool(window and psutil.Process(window[1]).name().casefold() in
                    {"discord.exe", "discordcanary.exe", "discordptb.exe"})
    except psutil.Error:
        return False


def _composer_name(label):
    name = (label or "").casefold()
    return name == "message" or name.startswith(("message #", "message @", "message to "))


def is_discord_composer(target):
    if len(target) != 3 or native._focused_window() != target[:2]:
        return False
    result = native._automation_edit_id(lambda element: _composer_name(_string(element, 23)))
    return bool(result and result == (target[2], True))


def focus_discord_composer(window, cancel):
    """Find an unambiguous message textbox in the active Discord window."""
    if foreground_window() != window or not discord_window(window):
        return False
    method, obj = native._uia_method, native._uia_object
    with _windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (client, _):
        method(client, 61, wt.DWORD)(client, 250)
        method(client, 63, wt.DWORD)(client, 250)
        matches, count, deadline = [], 500, time.monotonic() + 1.8

        def visit(walker, parent, depth):
            nonlocal count
            with obj(walker, 4, (ct.c_void_p, parent)) as first:
                item = ct.c_void_p(first.value) if first else None
                if item:
                    method(item, 1)(item)
                try:
                    while item and count and len(matches) < 2 and time.monotonic() < deadline and not cancel.is_set():
                        count -= 1
                        control = ct.c_int()
                        if method(item, 21, ct.POINTER(ct.c_int))(item, ct.byref(control)) >= 0 and control.value == 50004:
                            if _composer_name(_string(item, 23)):
                                match = ct.c_void_p(item.value)
                                method(match, 1)(match)
                                matches.append(match)
                        elif depth < 19:
                            visit(walker, item, depth + 1)
                        next_item = ct.c_void_p()
                        method(walker, 6, ct.c_void_p, ct.POINTER(ct.c_void_p))(walker, item, ct.byref(next_item))
                        method(item, 2)(item)
                        item = next_item
                finally:
                    if item:
                        method(item, 2)(item)

        try:
            with obj(client, 6, (wt.HWND, window[0])) as root, obj(client, 14) as walker:
                if root and walker:
                    visit(walker, root, 0)
            return bool(len(matches) == 1 and count and time.monotonic() < deadline and not cancel.is_set()
                        and foreground_window() == window and method(matches[0], 3)(matches[0]) >= 0)
        finally:
            for match in matches:
                method(match, 2)(match)
