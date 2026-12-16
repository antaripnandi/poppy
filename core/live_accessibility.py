"""Read and select text in a focused Windows accessibility editor."""

import ctypes as ct
from ctypes import wintypes as wt
import os
import re
import time
from uuid import UUID

import psutil

from poppy.core import dictation_windows as native
from poppy.core.desktop_actions import foreground_window
from poppy.core.system_controls import GUID
from poppy.core.system_features import _windows_com_interface


_TEXT_PATTERN = GUID.from_buffer_copy(UUID("32eba289-3583-42c9-9c59-3b6d9a1e9b6a").bytes_le)
_VALUE_PATTERN = GUID.from_buffer_copy(UUID("a94cd8b1-0844-4cd6-9d2d-640537ab39e9").bytes_le)
_INVOKE_PATTERN = GUID.from_buffer_copy(UUID("fb377fbe-8ea6-46d5-9c73-6499642d3059").bytes_le)
_SELECTION_ITEM_PATTERN = GUID.from_buffer_copy(UUID("a8efa66a-0fda-421a-9194-38021f3578ea").bytes_le)
MAX_EDITOR_TEXT = 8192
_CONTROL_ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combo box", 50004: "edit", 50005: "link",
    50007: "list item", 50008: "list", 50011: "menu item", 50013: "radio button", 50015: "slider",
    50018: "tab list", 50019: "tab", 50020: "text", 50024: "tree item", 50025: "custom",
    50029: "data item", 50030: "document", 50031: "split button", 50032: "window",
}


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


def _control_details(element):
    method = native._uia_method
    role_id = ct.c_int()
    secret, offscreen = wt.BOOL(), wt.BOOL()
    if (method(element, 21, ct.POINTER(ct.c_int))(element, ct.byref(role_id)) < 0
            or role_id.value not in _CONTROL_ROLES):
        return None, False
    if method(element, 35, ct.POINTER(wt.BOOL))(element, ct.byref(secret)) < 0 or secret.value:
        return None, True
    if method(element, 38, ct.POINTER(wt.BOOL))(element, ct.byref(offscreen)) < 0 or offscreen.value:
        return None, False
    bounds = wt.RECT()
    if method(element, 43, ct.POINTER(wt.RECT))(element, ct.byref(bounds)) < 0:
        return None, False
    if bounds.left >= bounds.right or bounds.top >= bounds.bottom:
        return None, False
    enabled = wt.BOOL()
    focused = wt.BOOL()
    method(element, 28, ct.POINTER(wt.BOOL))(element, ct.byref(enabled))
    method(element, 26, ct.POINTER(wt.BOOL))(element, ct.byref(focused))
    return {"role": _CONTROL_ROLES[role_id.value], "label": (_string(element, 23) or "")[:180],
            "bounds": [bounds.left, bounds.top, bounds.right, bounds.bottom],
            "enabled": bool(enabled.value), "focused": bool(focused.value)}, False


def _document_text(element, full, limit):
    with native._uia_object(element, 14, (ct.c_int, 10014), (ct.POINTER(GUID), ct.byref(_TEXT_PATTERN))) as pattern:
        if not pattern:
            return ""
        if full:
            with native._uia_object(pattern, 7) as document:
                return (native._range_text(document, limit) or "") if document else ""
        with native._uia_object(pattern, 6) as ranges:
            count = ct.c_int()
            if not ranges or native._uia_method(ranges, 3, ct.POINTER(ct.c_int))(ranges, ct.byref(count)) < 0:
                return ""
            parts = []
            for index in range(min(12, count.value)):
                if limit <= 0:
                    break
                with native._uia_object(ranges, 4, (ct.c_int, index)) as item:
                    text = (native._range_text(item, limit) or "").strip() if item else ""
                if text:
                    parts.append(text)
                    limit -= len(text) + 1
            return "\n".join(parts)


def _walk_window(window, cancel, collect):
    if not window or window[1] == os.getpid() or window != foreground_window() or cancel.is_set():
        return False, "focus_changed"
    method, access = native._uia_method, native._uia_object
    deadline = time.monotonic() + 2.0
    remaining = 600
    depth_limited = False

    def visit(walker, element, depth):
        nonlocal remaining, depth_limited
        if remaining <= 0 or cancel.is_set() or time.monotonic() >= deadline:
            return False
        remaining -= 1
        item, private = _control_details(element)
        if private:
            return True
        if item and not collect(element, item):
            return False
        if depth >= 17:
            with access(walker, 4, (ct.c_void_p, element)) as child:
                depth_limited |= bool(child)
            return True
        with access(walker, 4, (ct.c_void_p, element)) as first:
            child = ct.c_void_p(first.value) if first else None
            if child:
                method(child, 1)(child)
        try:
            while child:
                if not visit(walker, child, depth + 1):
                    return False
                following = ct.c_void_p()
                method(walker, 6, ct.c_void_p, ct.POINTER(ct.c_void_p))(walker, child, ct.byref(following))
                method(child, 2)(child)
                child = following
        finally:
            if child:
                method(child, 2)(child)
        return True

    with _windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (client, _):
        method(client, 61, wt.DWORD)(client, 200)
        method(client, 63, wt.DWORD)(client, 200)
        with access(client, 6, (wt.HWND, window[0])) as root, access(client, 14) as walker:
            if not root or not walker:
                return False, "window_accessibility_unavailable"
            complete = visit(walker, root, 0)
    if window != foreground_window() or cancel.is_set():
        return False, "focus_changed"
    return complete and not depth_limited, ""


def read_window(window, detail, cancel):
    """Return a bounded UI Automation view of the same foreground window."""
    controls, texts = [], []
    text_remaining = 4600

    def collect(element, item):
        nonlocal text_remaining
        if detail == "controls" and item["role"] == "text":
            return True
        if item["label"] or item["role"] in {"edit", "document"}:
            controls.append(item)
        if detail != "controls" and text_remaining > 0 and item["role"] in {"edit", "document"}:
            text = _document_text(element, detail == "document", text_remaining)
            if text and text not in texts:
                texts.append(text)
                text_remaining -= len(text) + 1
        return len(controls) < 85

    complete, error = _walk_window(window, cancel, collect)
    if error:
        return {"error": error}
    if not controls and not texts:
        return {"error": "window_accessibility_unavailable"}
    result = {"controls": controls, "limited": not complete or text_remaining <= 0}
    if texts:
        result["text"] = "\n".join(texts)
    return result


_SELECTION_ROLES = {"list item", "radio button", "tab"}
_CLICK_ROLES = {"button", "checkbox", "combo box", "link", "menu item", "split button", "tree item"} | _SELECTION_ROLES
_RISKY_CLICK = re.compile(
    r"\b(?:apply|allow|accept|approve|authorize|buy|cancel subscription|checkout|confirm|continue|delete|done|"
    r"download|erase|install|log out|ok|pay|post|publish|purchase|remove|reply|reset|run|save|send|"
    r"share|sign out|submit|transfer|uninstall|upload|yes)\b", re.I)


def _find_named_control(window, label, cancel, collect):
    """Ask UIA for the requested name without scanning every control over COM."""
    if not window or window[1] == os.getpid() or window != foreground_window() or cancel.is_set():
        return False, "focus_changed"
    method, access = native._uia_method, native._uia_object
    api = native._oleaut()
    api.SysAllocString.argtypes = (ct.c_wchar_p,)
    api.SysAllocString.restype = ct.c_void_p
    value = native._Variant()
    value.type = 8  # VT_BSTR
    value.data[0] = api.SysAllocString(label)
    if not value.data[0]:
        return False, "window_accessibility_unavailable"
    try:
        with _windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                    "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (client, _):
            method(client, 61, wt.DWORD)(client, 250)
            method(client, 63, wt.DWORD)(client, 350)
            # UIA_NamePropertyId = 30005, IgnoreCase = 1, TreeScope_Descendants = 4.
            with access(client, 6, (wt.HWND, window[0])) as root, access(
                    client, 24, (ct.c_int, 30005), (native._Variant, value), (ct.c_int, 1)) as condition:
                if not root or not condition:
                    return False, "window_accessibility_unavailable"
                with access(root, 6, (ct.c_int, 4), (ct.c_void_p, condition)) as elements:
                    count = ct.c_int()
                    if not elements or method(elements, 3, ct.POINTER(ct.c_int))(elements, ct.byref(count)) < 0:
                        return False, "control_lookup_limited"
                    if not 0 <= count.value <= 64:
                        return False, "control_lookup_limited"
                    for index in range(count.value):
                        if cancel.is_set():
                            return False, "cancelled"
                        with access(elements, 4, (ct.c_int, index)) as element:
                            if not element:
                                return False, "control_lookup_limited"
                            item, _ = _control_details(element)
                            if item and not collect(element, item):
                                return False, ""
    finally:
        api.VariantClear(ct.byref(value))
    return (True, "") if foreground_window() == window and not cancel.is_set() else (False, "focus_changed")


def _point_at_control(window, element, item, kind, cancel):
    """Use physical coordinates only when UI Automation can verify the hit target."""
    import win32api

    from poppy.core.screen_assistant import pointer_window, send_pointer_action

    left, top, right, bottom = item["bounds"]
    x, y = (left + right) // 2, (top + bottom) // 2
    target = pointer_window(x, y)
    identity = native._element_runtime_id(element)
    if not target or (target[0], target[2]) != window or not identity:
        return False
    method = native._uia_method
    with _windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (client, _):
        method(client, 61, wt.DWORD)(client, 200)
        method(client, 63, wt.DWORD)(client, 200)
        with native._uia_object(client, 7, (wt.POINT, wt.POINT(x, y))) as hit:
            matched = bool(hit) and native._element_runtime_id(hit) == identity
            if not matched and isinstance(hit, ct.c_void_p) and hit.value:
                with native._uia_object(client, 14) as walker:
                    if walker:
                        current = ct.c_void_p(hit.value)
                        method(current, 1)(current)
                        try:
                            for _ in range(4):
                                parent = ct.c_void_p()
                                if method(walker, 3, ct.c_void_p, ct.POINTER(ct.c_void_p))(
                                        walker, current, ct.byref(parent)) < 0 or not parent:
                                    break
                                method(current, 2)(current)
                                current = parent
                                if native._element_runtime_id(current) == identity:
                                    matched = True
                                    break
                        finally:
                            method(current, 2)(current)
            if not matched:
                return False
    if cancel.is_set() or foreground_window() != window or not send_pointer_action(kind, x, y, expected_window=target):
        return False
    if kind != "move":
        return True
    for _ in range(5):
        if cancel.is_set():
            break
        actual_x, actual_y = win32api.GetCursorPos()
        if abs(actual_x - x) <= 1 and abs(actual_y - y) <= 1:
            return foreground_window() == window and pointer_window(actual_x, actual_y) == target
        if cancel.wait(0.02):
            break
    return False


def click_control(window, label, cancel, *, approved=None, focus=False, pointer=None, expected=None):
    """Invoke a uniquely named control or focus a verified editable field."""
    matches = []
    normalize = lambda value: " ".join(re.findall(r"[^\W_]+", value.casefold()))
    key = normalize(label)
    if not key:
        return {"error": "control_name_required"}, None
    method = native._uia_method
    roles = {"edit", "document"} if focus else _CLICK_ROLES

    def collect(element, item, *, fuzzy=False):
        label_norm = normalize(item["label"])
        matched = (key in label_norm) if fuzzy else (label_norm == key)
        if item["role"] in roles and item["enabled"] and matched:
            element = ct.c_void_p(element.value)
            method(element, 1)(element)
            matches.append((element, item))
        return len(matches) < 2

    try:
        complete, error = _find_named_control(window, label, cancel, collect)
        if not matches and (not error or error == "control_lookup_limited"):
            # Names that differ from speech only in punctuation still resolve through the bounded walker.
            complete, error = _walk_window(window, cancel, collect)
        if not matches and not error and not focus:
            complete, error = _walk_window(window, cancel, lambda el, it: collect(el, it, fuzzy=True))
        if error:
            return {"error": error}, None
        if len(matches) > 1:
            return {"error": "control_name_ambiguous"}, None
        if not matches:
            return {"error": "control_lookup_limited" if not complete else "control_not_found"}, None
        element, item = matches[0]
        if expected is not None and item != expected:
            return {"error": "control_changed"}, None
        evidence = window, item["label"], item["role"], tuple(item["bounds"])
        if pointer == "click":
            evidence += (pointer,)
        if approved is not None and evidence != approved:
            return {"error": "control_changed"}, None
        if not focus and pointer != "move" and approved is None and _RISKY_CLICK.search(normalize(item["label"])):
            return {"confirmation_required": True, "label": item["label"]}, evidence
        current, _ = _control_details(element)
        if current != item or foreground_window() != window or cancel.is_set():
            return {"error": "control_changed"}, None
        if pointer is not None:
            if not _point_at_control(window, element, item, pointer, cancel):
                return {"error": "pointer_target_unverified"}, None
            return {"verified" if pointer == "move" else "requested": True, "label": item["label"]}, None
        if focus:
            identity = native._element_runtime_id(element)
            hwnd = wt.HWND()
            method(element, 36, ct.POINTER(wt.HWND))(element, ct.byref(hwnd))
            focused = wt.BOOL()
            if (not (identity or hwnd.value) or cancel.is_set() or foreground_window() != window
                    or method(element, 3)(element) < 0
                    or method(element, 26, ct.POINTER(wt.BOOL))(element, ct.byref(focused)) < 0
                    or not focused.value or foreground_window() != window or cancel.is_set()):
                return {"error": "control_focus_not_verified"}, None
            return {"verified": True, "focused": item["label"]}, (identity, hwnd.value)
        with native._uia_object(element, 14, (ct.c_int, 10000),
                                (ct.POINTER(GUID), ct.byref(_INVOKE_PATTERN))) as invoke:
            if foreground_window() != window or cancel.is_set():
                return {"error": "control_changed"}, None
            if invoke:
                if method(invoke, 3)(invoke) >= 0:
                    return {"requested": True, "label": item["label"]}, None
                return {"error": "control_invoke_unavailable"}, None
        if item["role"] in _SELECTION_ROLES:
            with native._uia_object(element, 14, (ct.c_int, 10010),
                                    (ct.POINTER(GUID), ct.byref(_SELECTION_ITEM_PATTERN))) as selection:
                if selection and foreground_window() == window and not cancel.is_set() and method(selection, 3)(selection) >= 0:
                    selected = wt.BOOL()
                    verified = (method(selection, 6, ct.POINTER(wt.BOOL))(selection, ct.byref(selected)) >= 0
                                and bool(selected.value))
                    return {"requested": True, "verified": verified, "label": item["label"]}, None
                if selection:
                    return {"error": "control_invoke_unavailable"}, None
        if _point_at_control(window, element, item, "click", cancel):
            return {"requested": True, "label": item["label"]}, None
        return {"error": "control_invoke_unavailable"}, None
    finally:
        for element, _ in matches:
            method(element, 2)(element)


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


def select_text(target, text, cancel, *, whole=False):
    def select(element):
        with native._uia_object(element, 14, (ct.c_int, 10014),
                                (ct.POINTER(GUID), ct.byref(_TEXT_PATTERN))) as pattern:
            if not pattern:
                return False
            with native._uia_object(pattern, 7) as document:
                if not document:
                    return False
                if whole:
                    return (native._range_text(document, MAX_EDITOR_TEXT + 1) == text
                            and native._focused_window() == target[:2] and not cancel.is_set()
                            and native._uia_method(document, 16)(document) >= 0)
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
