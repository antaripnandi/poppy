"""Headless local CLI tool bridge exposing Poppy desktop automation to agent CLIs."""

import ctypes as ct
import json
from pathlib import Path
import sys
import tempfile
from threading import Event


_MEDIA_VKS = {
    "play": 0xB3,
    "pause": 0xB3,
    "toggle": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
}


def bridge_command() -> str:
    """Return the shell command prefix to invoke `--agent-tool`."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --agent-tool'
    main_py = Path(__file__).resolve().parents[1] / "main.py"
    return f'"{sys.executable}" "{main_py}" --agent-tool'


def _send_vk(vk: int) -> bool:
    from poppy.core import dictation_windows as native

    if native.modifiers_down():
        return False
    inputs = (native._Input * 2)(
        native._Input(1, native._InputData(key=native._KeyInput(vk, 0, 0, 0, 0))),
        native._Input(1, native._InputData(key=native._KeyInput(vk, 0, 2, 0, 0))),
    )
    return native._user32().SendInput(len(inputs), inputs, ct.sizeof(native._Input)) == 2


def _dispatch_cli_tool(argv: list[str]) -> dict:
    from poppy.core import live_desktop as desktop
    from poppy.core.desktop_actions import foreground_window
    from poppy.core.system_features import current_desktop_windows

    if not argv:
        return {"error": "missing_command"}
    cmd, rest = argv[0].casefold(), argv[1:]
    cancel = Event()

    if cmd == "list-windows":
        return {"windows": [{"hwnd": hwnd, "title": title} for hwnd, title in current_desktop_windows()]}
    if cmd == "open-app":
        if not rest:
            return {"error": "missing_app_name"}
        res, _ = desktop.open_registered_app(" ".join(rest), cancel)
        return res
    if cmd == "switch-window":
        if not rest:
            return {"error": "missing_window_title"}
        res, _ = desktop.switch_window(" ".join(rest), cancel)
        return res
    if cmd == "read-controls":
        return desktop.live_accessibility.read_window(foreground_window(), "controls", cancel)
    if cmd == "click-control":
        if not rest:
            return {"error": "missing_control_label"}
        op = "click"
        if len(rest) > 1 and rest[-1] in {"click", "focus", "point", "pointer_click"}:
            op = rest[-1]
            label = " ".join(rest[:-1])
        else:
            label = " ".join(rest)
        fg = foreground_window()
        if op == "focus":
            res, _ = desktop.live_accessibility.click_control(fg, label, cancel, focus=True)
        elif op in {"point", "pointer_click"}:
            ptr = "move" if op == "point" else "click"
            res, _ = desktop.live_accessibility.click_control(fg, label, cancel, pointer=ptr)
        else:
            res, _ = desktop.live_accessibility.click_control(fg, label, cancel)
        return res
    if cmd == "click-point":
        if len(rest) < 2:
            return {"error": "missing_coordinates"}
        x_val, y_val = int(rest[0]), int(rest[1])
        button = rest[2] if len(rest) > 2 else "left"
        fg = foreground_window()
        proof = (fg, "target", "visual", x_val, y_val) if button == "left" else (fg, "target", "visual", x_val, y_val, button)
        res, _ = desktop.click_visual_point(fg, x_val, y_val, "target", cancel, button=button, approved=proof)
        return res
    if cmd == "type-text":
        press_enter = "--enter" in rest
        text = " ".join(tok for tok in rest if tok != "--enter")
        if not text:
            return {"error": "missing_text"}
        fg = foreground_window()
        ok = desktop._type_unicode_text(fg, text)
        if not ok:
            return {"error": "type_failed"}
        if press_enter and not _send_vk(0x0D):
            return {"typed": True, "enter": False}
        return {"verified": True, "typed": True, "enter": press_enter}
    if cmd == "shortcut":
        if not rest:
            return {"error": "missing_shortcut"}
        key = rest[0].casefold().strip()
        if key == "enter":
            return {"verified": True, "shortcut": "enter"} if _send_vk(0x0D) else {"error": "input_blocked"}
        return desktop.send_safe_shortcut(foreground_window(), key, cancel)
    if cmd == "media":
        op = rest[0].casefold() if rest else "toggle"
        vk = _MEDIA_VKS.get(op)
        if vk is None:
            return {"error": "unsupported_media_op"}
        return {"verified": True, "operation": op} if _send_vk(vk) else {"error": "input_blocked"}
    if cmd == "screenshot":
        from PySide6.QtGui import QGuiApplication
        from poppy.core.screen_assistant import visible_window_snapshot

        if QGuiApplication.instance() is None:
            QGuiApplication([])
        img = visible_window_snapshot(foreground_window())
        if img.isNull():
            return {"error": "screenshot_unavailable"}
        out_path = Path(tempfile.gettempdir()) / "poppy-agent-shot.png"
        if not img.save(str(out_path), "PNG"):
            return {"error": "screenshot_save_failed"}
        return {"verified": True, "path": str(out_path)}
    return {"error": f"unknown_command:{cmd}"}


def run_cli_tool(argv: list[str]) -> int:
    try:
        payload = _dispatch_cli_tool(argv)
    except Exception as exc:
        payload = {"error": str(exc)}
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if not payload.get("error") else 1
