"""Headless local CLI tool bridge exposing Poppy desktop automation to agent CLIs."""

import ctypes as ct
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import socketserver
import sys
import tempfile
from threading import Event, Thread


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
    if cmd == "play-spotify":
        if not rest:
            return {"error": "missing_query"}
        return desktop.play_spotify_track(" ".join(rest), cancel)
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
    if cmd == "copy-text":
        text = " ".join(rest)
        if not text:
            return {"error": "missing_text"}
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return {"verified": True, "copied": True}
    return {"error": f"unknown_command:{cmd}"}


_MAX_BRIDGE_BYTES = 65536


class _BridgeTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _BridgeHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(20.0)
        raw = self.rfile.readline(_MAX_BRIDGE_BYTES + 1)
        if not raw or len(raw) > _MAX_BRIDGE_BYTES:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._reply({"error": "invalid_request"})
            return
        if not isinstance(req, dict) or not hmac.compare_digest(str(req.get("token", "")), self.server.token):
            self._reply({"error": "unauthorized"})
            return
        argv = req.get("argv")
        if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
            self._reply({"error": "invalid_request"})
            return

        initialized = False
        pythoncom = None
        try:
            import pythoncom as _pythoncom

            pythoncom = _pythoncom
            cmd = argv[0].casefold() if argv else ""
            apartment = (
                pythoncom.COINIT_MULTITHREADED
                if cmd in {"read-controls", "click-control"}
                else pythoncom.COINIT_APARTMENTTHREADED
            )
            try:
                pythoncom.CoInitializeEx(apartment)
                initialized = True
            except pythoncom.com_error as exc:
                if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE
                    raise
        except ImportError:
            pythoncom = None

        try:
            payload = _dispatch_cli_tool(argv)
        except Exception as exc:
            payload = {"error": str(exc)}
        finally:
            if initialized and pythoncom is not None:
                pythoncom.CoUninitialize()
        self._reply(payload)

    def _reply(self, payload: dict) -> None:
        try:
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            self.wfile.flush()
        except OSError:
            pass


class AgentBridgeServer:
    """Host an authenticated localhost TCP bridge inside Poppy's live desktop process."""

    def __init__(self) -> None:
        self._token = secrets.token_hex(16)
        self._server = None
        self._thread = None
        self._info_path = None

    def __enter__(self) -> dict[str, str]:
        from poppy.core.storage import data_path, write_json

        server = _BridgeTCPServer(("127.0.0.1", 0), _BridgeHandler)
        server.token = self._token
        port = server.server_address[1]
        self._server = server
        self._thread = Thread(target=server.serve_forever, name="Poppy AgentBridge", daemon=True)
        self._thread.start()
        self._info_path = data_path("agent-bridge.json")
        try:
            write_json(self._info_path, {"port": port, "token": self._token, "pid": os.getpid()})
        except OSError:
            pass
        return {"POPPY_AGENT_BRIDGE_PORT": str(port), "POPPY_AGENT_BRIDGE_TOKEN": self._token}

    def __exit__(self, *_args) -> None:
        info_path = self._info_path
        if info_path is not None and info_path.is_file():
            try:
                saved = json.loads(info_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and saved.get("token") == self._token:
                    info_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
            self._thread = None


def _forward_to_bridge(argv: list[str], *, port=None, token=None):
    from poppy.core.storage import data_path

    if not port or not token:
        port = os.environ.get("POPPY_AGENT_BRIDGE_PORT", "").strip()
        token = os.environ.get("POPPY_AGENT_BRIDGE_TOKEN", "").strip()
    if not port or not token:
        try:
            info = json.loads(data_path("agent-bridge.json").read_text(encoding="utf-8"))
            if isinstance(info, dict):
                port = str(info.get("port", "")).strip()
                token = str(info.get("token", "")).strip()
        except (OSError, ValueError):
            return None
    if not port or not token:
        return None
    try:
        port_num = int(port)
    except ValueError:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port_num), timeout=20.0) as sock:
            sock.settimeout(20.0)
            req = json.dumps({"token": token, "argv": argv}, ensure_ascii=False).encode("utf-8") + b"\n"
            sock.sendall(req)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        data = b"".join(chunks).split(b"\n", 1)[0]
        payload = json.loads(data.decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def run_cli_tool(argv: list[str]) -> int:
    try:
        payload = _forward_to_bridge(argv)
        if payload is None:
            payload = _dispatch_cli_tool(argv)
    except Exception as exc:
        payload = {"error": str(exc)}
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if not payload.get("error") else 1
