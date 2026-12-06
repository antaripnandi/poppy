"""Verified Windows operations exposed to a live conversation."""

import ctypes as ct
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

import psutil
import win32con
import win32gui
import win32process
from pywintypes import error as WindowsError

from poppy.core import dictation_windows as native
from poppy.core import live_accessibility
from poppy.core.desktop_actions import _BROWSERS, browser_tabs, foreground_window, launch_app, shell_app, type_in_field
from poppy.core.system_features import AppLauncherIndexer, current_desktop_windows, window_exe_path


def words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def mentioned(name, speech):
    name = words(name)
    return bool(name and f" {name} " in f" {words(speech)} ")


_APP_ALIASES = {
    "editor": "notepad", "note pad": "notepad", "di": "dia", "d i": "dia", "terminal": "windows terminal",
    "google chrome": "chrome", "microsoft edge": "edge", "mozilla firefox": "firefox", "brave browser": "brave",
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "word": "microsoft word", "excel": "microsoft excel", "powerpoint": "microsoft powerpoint",
    "wa": "whatsapp", "tg": "telegram", "ms teams": "teams",
}
_APP_EXES = {
    "windows terminal": {"windowsterminal", "wt"}, "notepad": {"notepad"},
    "file explorer": {"explorer"}, "task manager": {"taskmgr"}, "calculator": {"calculatorapp"},
    "dia": {"dia"}, "spotify": {"spotify"}, "edge": {"msedge"},
    "whatsapp": {"whatsapp", "whatsapp.root"}, "discord": {"discord", "discordcanary", "discordptb"},
    "visual studio code": {"code"}, "chrome": {"chrome"}, "firefox": {"firefox"}, "brave": {"brave"},
    "telegram": {"telegram"}, "slack": {"slack"}, "microsoft word": {"winword"},
    "microsoft excel": {"excel"}, "microsoft powerpoint": {"powerpnt"},
    "outlook": {"olk", "outlook"}, "teams": {"ms-teams", "teams"},
    "settings": {"systemsettings"}, "obsidian": {"obsidian"}, "notion": {"notion"},
    "vlc": {"vlc"}, "steam": {"steam"},
}


def app_names(name):
    spoken = words(name)
    label = _APP_ALIASES.get(spoken, spoken)
    return tuple(dict.fromkeys((spoken, label, *(alias for alias, app in _APP_ALIASES.items() if app == label))))


def _app_window(candidates):
    active = foreground_window()
    for window, title in candidates:
        if window == active:
            return window, title
    return candidates[0] if len(candidates) == 1 else None


def _app_windows(label):
    label = _APP_ALIASES.get(words(label), words(label))
    names = _APP_EXES.get(label, {label.replace(" ", "")})
    candidates = []
    for hwnd, title in current_desktop_windows():
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            process_name = Path(psutil.Process(pid).name()).stem.casefold()
        except (WindowsError, psutil.Error):
            continue
        if process_name in names or (process_name == "applicationframehost" and mentioned(label, title)):
            candidates.append(((hwnd, pid), title))
    return candidates


def window_context(window):
    if not window or window[1] == os.getpid() or foreground_window() != window:
        return {"error": "focus_changed"}
    exe = window_exe_path(window[0])
    title = win32gui.GetWindowText(window[0])[:180]
    return ({"app": Path(exe).stem if exe else "", "title": title} if foreground_window() == window
            else {"error": "focus_changed"})


def list_windows(cancel):
    active = foreground_window()
    results = []
    for hwnd, title in current_desktop_windows()[:25]:
        if cancel.is_set():
            return {"error": "cancelled"}
        if not win32gui.IsWindow(hwnd):
            continue
        try:
            bounds = list(win32gui.GetWindowRect(hwnd))
            minimized = bool(win32gui.IsIconic(hwnd))
        except WindowsError:
            continue
        results.append({"title": title[:140], "app": Path(window_exe_path(hwnd)).stem,
                        "bounds": bounds, "active": bool(active and active[0] == hwnd), "minimized": minimized})
    return {"windows": results}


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
            pass
    if foreground_window() != window:
        fg = win32gui.GetForegroundWindow()
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        cur_tid = ct.windll.kernel32.GetCurrentThreadId()
        attached = bool(fg_tid and fg_tid != cur_tid
                        and ct.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except WindowsError:
            pass
        finally:
            if attached:
                ct.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
    return foreground_window() == window


def open_registered_app(name, cancel):
    label = _APP_ALIASES.get(words(name), words(name))
    if not label or cancel.is_set():
        return {"error": "cancelled" if cancel.is_set() else "app_not_found"}, None
    candidates = _app_windows(label)
    existing = _app_window(candidates)
    if existing:
        window, _ = existing
        if not cancel.is_set() and _activate(window):
            return {"verified": True, "focused": True, "app": name}, window
        return {"error": "focus_not_verified", "app_open": True, "app": name}, None
    if candidates:
        return {"error": "ambiguous_window", "windows": [title[:120] for _, title in candidates[:5]]}, None
    names = app_names(name)
    entry = None
    if label == "notepad":
        system_root = os.environ.get("SystemRoot")
        path = Path(system_root) / "System32" / "notepad.exe" if system_root else None
        if path is not None and path.is_file():
            entry = {"name": "Notepad", "cmd": str(path)}
    if entry is None:
        entry = shell_app(names)
    if entry is None:
        apps = AppLauncherIndexer.get_installed_apps()
        entry = next((item for item in apps if words(item["name"]) in names and item["cmd"] != "lock"), None)
        if entry is None:
            fuzzy = [item for item in apps if item["cmd"] != "lock" and mentioned(label, item["name"])]
            if len(fuzzy) == 1:
                entry = fuzzy[0]
    if entry is None:
        return {"error": "app_not_found", "app": name}, None
    if cancel.is_set():
        return {"error": "cancelled"}, None
    starting_window = foreground_window()
    launch_app(entry["cmd"])
    opened = None
    seen_windows = set()
    deadline = time.monotonic() + 7
    while not cancel.is_set() and time.monotonic() < deadline:
        opened = _app_window(_app_windows(label))
        if opened:
            window, _ = opened
            active = foreground_window()
            if active == window:
                return {"verified": True, "focused": True, "app": entry["name"]}, window
            if window not in seen_windows:
                seen_windows.add(window)
                if (active is None or active == starting_window) and not cancel.is_set() and _activate(window):
                    return {"verified": True, "focused": True, "app": entry["name"]}, window
                # Give Windows a short chance to finish activation. A visible
                # app that stayed in the background should not burn launch time.
                deadline = min(deadline, time.monotonic() + 0.45)
        cancel.wait(0.12)
    if cancel.is_set():
        return {"error": "cancelled"}, None
    if opened:
        return {"error": "focus_not_verified", "app_open": True, "app": entry["name"]}, None
    return {"error": "launch_requested_unverified", "app": entry["name"]}, None


def switch_window(title, cancel):
    key = _APP_ALIASES.get(words(title), words(title))
    windows = current_desktop_windows()
    matches = [(hwnd, label) for hwnd, label in windows if words(label) == key]
    if not matches:
        matches = [(hwnd, label) for hwnd, label in windows if mentioned(key, label)]
    if not matches and key:
        exes = {stem + ".exe" for stem in _APP_EXES.get(key, {key})}
        for hwnd, label in windows:
            try:
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                proc_name = psutil.Process(pid).name().casefold()
            except Exception:
                continue
            if proc_name != "applicationframehost.exe" and proc_name in exes:
                matches.append((hwnd, label))
    if len(matches) != 1:
        return ({"error": "ambiguous_window", "windows": [label[:120] for _, label in matches[:5]]}
                if matches else {"error": "window_not_found"}), None
    hwnd, label = matches[0]
    window = hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]
    if cancel.is_set() or not _activate(window):
        return {"error": "focus_not_verified"}, None
    return {"verified": True, "title": label[:160]}, window


def close_window(name, cancel, *, foreground=None):
    """Request a normal window close so the app can handle unsaved work."""
    active = words(name) == "active"
    if active:
        if foreground is None or foreground_window() != foreground:
            return {"error": "window_changed"}
        matches = [(foreground, win32gui.GetWindowText(foreground[0]))]
    else:
        matches = _app_windows(name)
    if not matches and not active:
        matches = [((hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]), title)
                   for hwnd, title in current_desktop_windows() if words(title) == words(name)]
    if len(matches) != 1:
        return {"error": "ambiguous_window", "windows": [title[:120] for _, title in matches[:5]]} if matches else {
            "error": "window_not_found"}
    (hwnd, pid), title = matches[0]
    if (cancel.is_set() or pid == os.getpid() or not win32gui.IsWindow(hwnd)
            or win32process.GetWindowThreadProcessId(hwnd)[1] != pid
            or win32gui.GetWindowText(hwnd) != title or (active and foreground_window() != foreground)):
        return {"error": "window_changed"}
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    for _ in range(25):
        if not win32gui.IsWindow(hwnd):
            return {"verified": True, "closed_window": title[:120]}
        if cancel.wait(0.1):
            return {"error": "close_requested_unverified", "do_not_retry": True}
    return {"error": "close_requested_unverified", "window": title[:120],
            "detail": "The app may be waiting for a save prompt.", "do_not_retry": True}


POINTER_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


def move_pointer(direction, cancel):
    import win32api
    from poppy.core.screen_assistant import send_pointer_action

    start_x, start_y = win32api.GetCursorPos()
    monitor = win32api.MonitorFromPoint((start_x, start_y), 2)
    left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Monitor"]
    offset = {"left": (-180, 0), "right": (180, 0), "up": (0, -180), "down": (0, 180)}
    if direction in POINTER_CORNERS:
        vertical, horizontal = direction.split("-")
        x, y = (left if horizontal == "left" else right - 1), (top if vertical == "top" else bottom - 1)
    elif direction == "center":
        x, y = (left + right) // 2, (top + bottom) // 2
    elif direction in offset:
        dx, dy = offset[direction]
        x = max(left, min(right - 1, start_x + dx))
        y = max(top, min(bottom - 1, start_y + dy))
    else:
        return {"error": "unknown_pointer_direction"}
    if cancel.is_set():
        return {"error": "pointer_unavailable"}
    if direction in POINTER_CORNERS:
        # A monitor corner may be outside any app. Move without synthesizing a click or dragging.
        if any(win32api.GetAsyncKeyState(button) < 0 for button in (1, 2, 4, 5, 6)):
            return {"error": "pointer_unavailable"}
        try:
            win32api.SetCursorPos((x, y))
        except WindowsError:
            return {"error": "pointer_unavailable"}
    elif not send_pointer_action("move", x, y):
        return {"error": "pointer_unavailable"}
    for _ in range(5):
        if cancel.is_set():
            break
        current_x, current_y = win32api.GetCursorPos()
        if abs(current_x - x) <= 1 and abs(current_y - y) <= 1:
            return {"verified": True, "pointer": direction}
        if cancel.wait(0.02):
            break
    return {"error": "pointer_move_unverified", "do_not_retry": True}


def click_visual_point(window, x_norm, y_norm, description, cancel, *, button="left", approved=None):
    """Click a visible target in the foreground window using normalized 0..1000 coordinates."""
    from poppy.core.screen_assistant import pointer_window, send_pointer_action

    action = {"left": "click", "double": "double_click", "right": "right_click"}.get(button)
    if action is None:
        return {"error": "unsupported_pointer_button"}, None
    if (not window or window[1] == os.getpid() or foreground_window() != window
            or cancel.is_set() or not win32gui.IsWindow(window[0])):
        return {"error": "focus_changed"}, None
    proof = ((window, description, "visual", x_norm, y_norm) if button == "left"
             else (window, description, "visual", x_norm, y_norm, button))
    if approved is not None and proof != approved:
        return {"error": "control_changed"}, None
    if approved is None and live_accessibility._RISKY_CLICK.search(words(description)):
        return {"confirmation_required": True, "label": description}, proof
    try:
        left, top, right, bottom = win32gui.GetWindowRect(window[0])
    except WindowsError:
        return {"error": "window_changed"}, None
    if right <= left or bottom <= top:
        return {"error": "window_changed"}, None
    px = left + max(0, min(right - left - 1, (right - left) * x_norm // 1000))
    py = top + max(0, min(bottom - top - 1, (bottom - top) * y_norm // 1000))
    target = pointer_window(px, py)
    if not target or (target[0], target[2]) != window or cancel.is_set() or foreground_window() != window:
        return {"error": "pointer_target_unverified"}, None
    if not send_pointer_action(action, px, py, expected_window=target):
        return {"error": "pointer_target_unverified"}, None
    return {"requested": True, "label": description}, None


_SAFE_SHORTCUTS = {
    "ctrl+k": ((win32con.VK_CONTROL,), ord("K")),
    "ctrl+l": ((win32con.VK_CONTROL,), ord("L")),
    "ctrl+f": ((win32con.VK_CONTROL,), ord("F")),
    "ctrl+a": ((win32con.VK_CONTROL,), ord("A")),
    "ctrl+c": ((win32con.VK_CONTROL,), ord("C")),
    "ctrl+v": ((win32con.VK_CONTROL,), ord("V")),
    "ctrl+z": ((win32con.VK_CONTROL,), ord("Z")),
    "ctrl+y": ((win32con.VK_CONTROL,), ord("Y")),
    "ctrl+t": ((win32con.VK_CONTROL,), ord("T")),
    "ctrl+w": ((win32con.VK_CONTROL,), ord("W")),
    "tab": ((), win32con.VK_TAB),
    "shift+tab": ((win32con.VK_SHIFT,), win32con.VK_TAB),
    "escape": ((), win32con.VK_ESCAPE),
    "esc": ((), win32con.VK_ESCAPE),
    "backspace": ((), win32con.VK_BACK),
    "space": ((), win32con.VK_SPACE),
    "up": ((), win32con.VK_UP),
    "down": ((), win32con.VK_DOWN),
    "left": ((), win32con.VK_LEFT),
    "right": ((), win32con.VK_RIGHT),
    "home": ((), win32con.VK_HOME),
    "end": ((), win32con.VK_END),
    "pageup": ((), win32con.VK_PRIOR),
    "pagedown": ((), win32con.VK_NEXT),
    "f5": ((), win32con.VK_F5),
    "shift+enter": ((win32con.VK_SHIFT,), win32con.VK_RETURN),
    "alt+left": ((win32con.VK_MENU,), win32con.VK_LEFT),
    "alt+right": ((win32con.VK_MENU,), win32con.VK_RIGHT),
}


def send_safe_shortcut(window, keys, cancel):
    """Send an allowlisted navigation/editing shortcut to the verified foreground window."""
    spec = _SAFE_SHORTCUTS.get((keys or "").casefold().strip())
    if spec is None:
        return {"error": "unsupported_shortcut"}
    if (not window or window[1] == os.getpid() or foreground_window() != window
            or cancel.is_set() or native.modifiers_down()):
        return {"error": "focus_changed" if foreground_window() != window else "input_blocked"}
    modifiers, vk = spec
    sequence = [*((mod, 0) for mod in modifiers), (vk, 0), (vk, 2), *((mod, 2) for mod in reversed(modifiers))]
    inputs = (native._Input * len(sequence))(*(
        native._Input(1, native._InputData(key=native._KeyInput(code, 0, flag, 0, 0)))
        for code, flag in sequence
    ))
    sent = native._user32().SendInput(len(inputs), inputs, ct.sizeof(native._Input))
    if 0 < sent < len(inputs):
        releases = [inp for idx, inp in enumerate(inputs) if idx >= sent and sequence[idx][1] == 2]
        if releases:
            arr = (native._Input * len(releases))(*releases)
            native._user32().SendInput(len(arr), arr, ct.sizeof(native._Input))
    return {"requested": True, "shortcut": keys} if sent == len(inputs) else {"error": "input_blocked"}


_DEFAULT_AGENT_BACKEND = "agy"
_DEFAULT_AGENT_MODEL = "gemini-4-hydrogen-low"
_DEFAULT_AGENT_EFFORT = "low"
_AGENT_CLIS = (
    ("agy", "Antigravity CLI", ("agy", "agy.exe", "agy.cmd")),
    ("gemini", "Gemini CLI", ("gemini.cmd", "gemini.exe", "gemini")),
    ("claude", "Claude Code", ("claude.cmd", "claude.exe", "claude")),
)


def _resolve_agent_cli(key, candidates):
    for name in candidates:
        path = shutil.which(name)
        if path:
            return path
        if key == "agy":
            fallback = Path.home() / ".gemini" / "bin" / name
            if fallback.is_file():
                return str(fallback)
    return None


def available_agent_clis():
    found = []
    for key, label, candidates in _AGENT_CLIS:
        path = _resolve_agent_cli(key, candidates)
        if path:
            found.append((key, label, path))
    return found


def detect_agent_cli(preferred="auto"):
    pref = (preferred or "auto").strip().casefold()
    ordered = sorted(_AGENT_CLIS, key=lambda item: 0 if item[0] == pref else 1) if pref in {"agy", "gemini", "claude"} else _AGENT_CLIS
    for key, label, candidates in ordered:
        path = _resolve_agent_cli(key, candidates)
        if path:
            return label, path
    return None


def play_spotify_track(query, cancel):
    """Focus Spotify, open Ctrl+K quick search, type query, wait briefly, and press Shift+Enter to play."""
    text = (query or "").strip()
    if not text:
        return {"error": "missing_query"}
    if cancel.is_set():
        return {"error": "cancelled"}
    open_res, window = open_registered_app("Spotify", cancel)
    if "error" in open_res:
        return open_res
    fg = window
    deadline = time.monotonic() + 2.0
    fallback_deadline = time.monotonic() + 0.3
    while not cancel.is_set():
        cur = foreground_window()
        if cur and cur[1] != os.getpid():
            exe = ""
            try:
                exe = Path(window_exe_path(cur[0])).stem.casefold()
            except Exception:
                exe = ""
            if "spotify" in exe or (window is not None and cur == window):
                fg = cur
                break
            if time.monotonic() >= fallback_deadline and open_res.get("verified"):
                fg = cur
                break
        if time.monotonic() >= deadline:
            break
        cancel.wait(0.1)
    if cancel.is_set():
        return {"error": "cancelled"}
    if not fg or fg[1] == os.getpid() or foreground_window() != fg:
        return {"error": "spotify_not_focused"}
    res = send_safe_shortcut(fg, "ctrl+k", cancel)
    if "error" in res:
        return res
    if cancel.wait(0.25):
        return {"error": "cancelled"}
    send_safe_shortcut(fg, "ctrl+a", cancel)
    send_safe_shortcut(fg, "backspace", cancel)
    if not _type_unicode_text(fg, text):
        return {"error": "type_failed"}
    if cancel.wait(1.0):
        return {"error": "cancelled"}
    play_res = send_safe_shortcut(fg, "shift+enter", cancel)
    if "error" in play_res:
        return play_res
    return {"verified": True, "app": "Spotify", "query": text}


def _desktop_agent_prompt(task: str) -> str:
    from poppy.core.agent_bridge import bridge_command

    bridge = bridge_command()
    return (
        "You are Poppy, a Windows desktop voice assistant executing a live user request autonomously. "
        "You have full shell access AND Poppy's desktop bridge commands:\n"
        f"- {bridge} list-windows\n"
        f"- {bridge} open-app <name>\n"
        f"- {bridge} switch-window <name>\n"
        f"- {bridge} read-controls\n"
        f"- {bridge} click-control <label> [click|focus|pointer_click]\n"
        f"- {bridge} click-point <x_0_to_1000> <y_0_to_1000> [left|double|right]\n"
        f"- {bridge} type-text <text> [--enter]\n"
        f"- {bridge} shortcut <keys>  (ctrl+k, ctrl+l, ctrl+f, enter, space, tab, escape, alt+left)\n"
        f"- {bridge} media <play|pause|toggle|next|previous>\n"
        f"- {bridge} play-spotify <query>\n"
        f"- {bridge} screenshot\n"
        f"- {bridge} copy-text <text>\n"
        "Complete every needed step in one pass before replying. "
        "Example to search & play in Spotify: run play-spotify \"<song>\" (or ctrl+k, type-text, wait 1s, "
        "shortcut shift+enter), or use screenshot + click-point if needed. "
        "Reply in 1-2 short, natural spoken sentences with what actually happened.\n\n"
        f"User request: {task}"
    )


def run_agent_task(task, cancel, *, cwd=None, backend=_DEFAULT_AGENT_BACKEND, model=_DEFAULT_AGENT_MODEL,
                   effort=_DEFAULT_AGENT_EFFORT, desktop_prompt=False, continue_session=False):
    """Run one user-confirmed or primary desktop/coding task via an installed local agent CLI."""
    cli = detect_agent_cli(backend)
    if cli is None:
        return {"error": "agent_cli_unavailable"}
    label, exe = cli
    active_model = (model or _DEFAULT_AGENT_MODEL).strip()
    active_effort = (effort or _DEFAULT_AGENT_EFFORT).strip().casefold()
    if cancel.is_set():
        return {"error": "cancelled"}
    from contextlib import ExitStack
    from poppy.core.agent_bridge import AgentBridgeServer

    prompt = _desktop_agent_prompt(task) if desktop_prompt else task
    bridge_env = {}

    def _build_cmd(use_continue: bool):
        if label == "Antigravity CLI":
            cmd = [
                exe, "-p", prompt, "--model", active_model, "--effort", active_effort,
                "--dangerously-skip-permissions", "--disable-slash-commands",
            ]
            if use_continue:
                cmd.append("--continue")
            return cmd
        if label == "Gemini CLI":
            return [exe, "-p", prompt] + (["-m", active_model] if active_model.startswith("gemini") else [])
        if label == "Claude Code":
            cmd = [exe, "-p", prompt] + (["--model", active_model] if active_model.startswith("claude") else [])
            if use_continue:
                cmd.append("-c")
            return cmd
        return [exe, "-p", prompt]

    def _invoke(use_continue: bool):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        extra = {"env": {**os.environ, **bridge_env}} if bridge_env else {}
        proc = None
        try:
            proc = subprocess.Popen(
                _build_cmd(use_continue), cwd=cwd or str(Path.home()),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=flags,
                **extra,
            )
            deadline = time.monotonic() + 90
            while proc.poll() is None:
                if cancel.is_set():
                    proc.terminate()
                    return None, "cancelled", ""
                if time.monotonic() >= deadline:
                    proc.terminate()
                    return None, "agent_task_timed_out", ""
                cancel.wait(0.25)
            stdout, stderr = proc.communicate(timeout=2)
            text = (stdout or stderr or "").strip()
            return proc.returncode, "", text
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()

    try:
        with ExitStack() as stack:
            if desktop_prompt:
                bridge_env = stack.enter_context(AgentBridgeServer())
            rc, err, text = _invoke(continue_session and label in {"Antigravity CLI", "Claude Code"})
            if err:
                return {"error": err}
            if rc != 0 and continue_session and label in {"Antigravity CLI", "Claude Code"}:
                rc, err, text = _invoke(False)
                if err:
                    return {"error": err}
        if rc != 0:
            return {"error": "agent_task_failed", "cli": label, "model": active_model, "output": text[:1500]}
        return {"verified": True, "cli": label, "model": active_model, "effort": active_effort,
                "output": text[:3500] or "Done."}
    except OSError:
        return {"error": "agent_cli_unavailable"}


def _type_unicode_text(window, text):
    """Type into a focused non-UIA chat/contenteditable surface without pressing Enter."""
    clean = re.sub(r"[\r\n]+", " ", text)
    if not clean or len(clean) > 4000 or not all(ch.isprintable() for ch in clean):
        return False
    if window[1] == os.getpid() or foreground_window() != window or native.modifiers_down():
        return False
    encoded = clean.encode("utf-16-le", errors="surrogatepass")
    units = [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]
    inputs = (native._Input * (2 * len(units)))(*(
        native._Input(1, native._InputData(key=native._KeyInput(0, unit, flag, 0, 0)))
        for unit in units for flag in (4, 6)
    ))
    user = native._user32()
    if foreground_window() != window:
        return False
    sent = user.SendInput(len(inputs), inputs, ct.sizeof(native._Input))
    return sent == len(inputs) and foreground_window() == window


_PERSONAL_FOLDERS = {
    "desktop": "Desktop", "downloads": "Downloads", "documents": "Documents",
    "pictures": "Pictures", "music": "Music", "videos": "Videos",
}


def personal_folder(name):
    from win32com.shell import shell, shellcon

    label = _PERSONAL_FOLDERS.get(name.casefold())
    return Path(shell.SHGetKnownFolderPath(getattr(shellcon, f"FOLDERID_{label}"), 0, None)) if label else None


@dataclass(frozen=True)
class RecycleTarget:
    path: Path
    identity: tuple


def _file_identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def prepare_recycle(name, folder):
    if (any(char in name for char in '/\\:*?<>|"') or name in {".", ".."}
            or name.endswith((".", " ")) or any(ord(char) < 32 for char in name)):
        return {"error": "use_exact_file_name"}, None
    root = personal_folder(folder)
    if root is None:
        return {"error": "choose_personal_folder", "folders": list(_PERSONAL_FOLDERS.values())}, None
    root = root.resolve()
    path = root / name
    try:
        identity = _file_identity(path)
    except FileNotFoundError:
        return {"error": "file_not_found", "folder": folder}, None
    if identity is None:
        return {"error": "choose_one_regular_file"}, None
    return {"confirmation_required": True, "file": path.name, "folder": _PERSONAL_FOLDERS[folder.casefold()],
            "say": "confirm recycle"}, RecycleTarget(path, identity)


def recycle_file(target, cancel):
    import pythoncom
    import win32file
    from win32com.shell import shell, shellcon

    path = target.path
    if win32file.GetDriveType(path.anchor) != win32con.DRIVE_FIXED:
        return {"error": "recycle_bin_unavailable"}
    try:
        current = _file_identity(path)
    except FileNotFoundError:
        current = None
    if current != target.identity or cancel.is_set():
        return {"error": "file_changed_or_cancelled"}
    initialized = False
    operation = item = None
    try:
        try:
            pythoncom.CoInitialize()
            initialized = True
        except pythoncom.com_error:
            pass
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER,
                                              shell.IID_IFileOperation)
        recycle_on_delete, warn_on_permanent_delete = 0x00080000, 0x4000
        operation.SetOperationFlags(recycle_on_delete | warn_on_permanent_delete | shellcon.FOF_ALLOWUNDO
                                    | shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | shellcon.FOFX_EARLYFAILURE)
        item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
        operation.DeleteItem(item, None)
        if cancel.is_set() or _file_identity(path) != target.identity:
            return {"error": "file_changed_or_cancelled"}
        operation.PerformOperations()
        if operation.GetAnyOperationsAborted() or path.exists():
            return {"error": "recycle_unverified", "do_not_retry": True}
        return {"verified": True, "recycled_file": path.name}
    finally:
        item = operation = None
        if initialized:
            pythoncom.CoUninitialize()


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


def _focused_editor():
    editor = _native_editor()
    if editor is not None:
        return editor
    window, focus = foreground_window(), native.focused_target()
    if not window or not focus or focus[0][0] != window[0] or not focus[0][2] or window[1] == os.getpid():
        return None
    contents = live_accessibility.read_editor(focus[0])
    if contents is None:
        return None
    return Editor(focus[0], window, win32gui.GetWindowText(window[0]), *contents)


def _same_document(actual, previous):
    return (actual.target, actual.window, actual.title, actual.text) == (
        previous.target, previous.window, previous.title, previous.text)


def _send_key(window, key, cancel, *, modifiers=(), focus=None):
    """Send one fixed shortcut while the intended window still owns keyboard focus."""
    user = native._user32()
    if any(user.GetAsyncKeyState(code) < 0 for code in (0x01, 0x02, 0x10, 0x11, 0x12, 0x5B, 0x5C, key)):
        return {"error": "release_keys_and_try_again"}
    pressed = (*modifiers, key)
    events = [*((code, 0) for code in pressed), *((code, 2) for code in reversed(pressed))]
    inputs = (native._Input * len(events))(*(
        native._Input(1, native._InputData(key=native._KeyInput(code, 0, flag, 0, 0))) for code, flag in events
    ))
    matches_window = foreground_window() == window
    current = native._focused_window()
    if (cancel.is_set() or not matches_window or not current or current[0] != window[0]
            or (focus is not None and current != focus)):
        return {"error": "focus_changed"}
    sent = user.SendInput(len(inputs), inputs, ct.sizeof(native._Input))
    if sent == len(inputs):
        return {"requested": True}
    if sent:
        # Release only keys whose down events Windows accepted. Never retry a partial command.
        releases = inputs[max(sent, len(inputs) - sent):]
        if releases:
            release = (native._Input * len(releases))(*releases)
            user.SendInput(len(release), release, ct.sizeof(native._Input))
        return {"error": "input_unverified", "do_not_retry": True}
    return {"error": "input_blocked"}


def enter_after_edit(edit, cancel, *, confirmed):
    """Use Enter only in the exact field with the last verified, nonempty edit."""
    if edit is None or not edit.after.strip() or cancel.is_set():
        return {"error": "no_recent_draft"}, None
    document = edit.document
    try:
        executable = psutil.Process(document.window[1]).name().casefold()
    except psutil.Error:
        return {"error": "draft_window_unavailable"}, None
    if executable in {"windowsterminal.exe", "wt.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe", "wsl.exe"}:
        return {"error": "enter_unavailable_in_terminal"}, None
    current = _focused_editor()
    if (current is None or current.target != document.target) and (
            foreground_window() == document.window and win32gui.GetWindowText(document.window[0]) == document.title
            and live_accessibility.discord_window(document.window) and not cancel.is_set()):
        if live_accessibility.focus_discord_composer(document.window, cancel):
            current = _focused_editor()
    if not current or not _same_document(current, document) or cancel.is_set():
        return {"error": "draft_or_focus_changed"}, None
    if not confirmed:
        return {"confirmation_required": True, "window": document.title[:140]}, edit
    return _send_key(document.window, win32con.VK_RETURN, cancel, focus=document.target[:2]), None


_TAB_KEYS = {
    "new": (ord("T"), (win32con.VK_CONTROL,)),
    "next": (win32con.VK_TAB, (win32con.VK_CONTROL,)),
    "previous": (win32con.VK_TAB, (win32con.VK_CONTROL, win32con.VK_SHIFT)),
    "reopen": (ord("T"), (win32con.VK_CONTROL, win32con.VK_SHIFT)),
    "close": (ord("W"), (win32con.VK_CONTROL,)),
}
_TAB_APPS = _BROWSERS | {"notepad.exe"}


def tab_action(window, operation, app, cancel):
    if window is None or window[1] == os.getpid() or foreground_window() != window or cancel.is_set():
        return {"error": "focus_a_browser_or_notepad"}
    try:
        process = psutil.Process(window[1]).name().casefold()
    except psutil.Error:
        return {"error": "window_changed"}
    label = words(app) if app else ""
    if label and label != "browser":
        label = _APP_ALIASES.get(label, label)
        targets = {stem + ".exe" for stem in _APP_EXES.get(label, {label})} & _TAB_APPS
        if process not in targets:
            if not targets or operation != "new":
                return {"error": "requested_app_not_focused", "app": app}
            result, window = open_registered_app(app, cancel)
            if window is None:
                return result
            try:
                process = psutil.Process(window[1]).name().casefold()
            except psutil.Error:
                return {"error": "window_changed"}
            if process not in targets:
                return {"error": "requested_app_not_focused", "app": app}
    if process not in _TAB_APPS:
        return {"error": "focus_a_browser_or_notepad"}
    is_notepad = process == "notepad.exe"
    if label == "browser" and is_notepad:
        return {"error": "focus_a_browser"}
    if operation == "reopen" and is_notepad:
        return {"error": "reopen_tab_available_in_browser"}
    before = browser_tabs(window, include_notepad=True)
    if is_notepad and not before:
        return {"error": "notepad_tabs_unavailable"}
    if operation == "close" and (before is None or len(before) < 2):
        return {"error": "cannot_verify_another_tab_is_open"}
    title = win32gui.GetWindowText(window[0])
    key, modifiers = _TAB_KEYS[operation]
    requested = _send_key(window, key, cancel, modifiers=modifiers)
    if not requested.get("requested"):
        return requested
    deadline = time.monotonic() + 1.1
    while not cancel.wait(0.10) and time.monotonic() < deadline and foreground_window() == window:
        if operation in {"next", "previous"}:
            if win32gui.GetWindowText(window[0]) != title:
                return {"verified": True, "operation": operation}
        elif before:
            after = browser_tabs(window, include_notepad=True)
            if after and (len(after) < len(before) if operation == "close" else len(after) > len(before)):
                return {"verified": True, "operation": operation, "tab_count": len(after)}
    return {"requested": True, "operation": operation, "do_not_retry": True}


def _sentence_at(text, offset):
    caret = len(_slice_text(text, 0, offset))
    for match in re.finditer(r"[^\s.!?।][^\r\n]*?(?:[.!?।]+[”’\"']?(?=\s|$)|(?=\r?\n|$))", text):
        if match.start() <= caret <= match.end():
            return _units(text[:match.start()]), _units(text[:match.end()])
    return None


def _change_span(editor, kind, text, expected, last):
    if kind == "revise_text" and expected == "@document":
        return 0, _units(editor.text), text, 0, "", ""
    if editor.selection is None:
        return {"error": "select_where_to_edit"}
    start, end = editor.selection
    stable_last = last is not None and _same_document(editor, last.document)
    if kind == "undo_edit":
        if not stable_last:
            return {"error": "last_edit_changed"}
        return last.offset, last.offset + _units(last.after), last.before, last.offset, "", ""
    if kind == "revise_text":
        selected = _slice_text(editor.text, start, end)
        if selected and expected in {selected, "@selection", "@sentence", "@here"}:
            pass
        elif expected == "@selection":
            return {"error": "select_the_text_to_revise"}
        elif expected in {"@sentence", "@here"}:
            sentence = _sentence_at(editor.text, start)
            if sentence is None:
                return {"error": "place_caret_inside_sentence"}
            start, end = sentence
        elif expected == "@last":
            if not stable_last or not last.block:
                return {"error": "last_edit_changed"}
            start, end = last.block_start, last.block_start + _units(last.block)
        elif stable_last and expected and last.block.count(expected) == 1:
            left, right = last.block.split(expected, 1)
            start = last.block_start + _units(left)
            return start, start + _units(expected), text, last.block_start, left, right
        elif expected and editor.text.count(expected) == 1:
            start = _units(editor.text.split(expected, 1)[0])
            end = start + _units(expected)
        elif expected and expected.strip() and expected not in editor.text:
            pattern = r"\s+".join(re.escape(word) for word in expected.split())
            matches = list(re.finditer(pattern, editor.text, re.IGNORECASE))
            if len(matches) != 1:
                return {"error": "text_not_unique" if matches else "text_not_found"}
            match = matches[0]
            start, end = (_units(editor.text[:offset]) for offset in match.span())
        else:
            return {"error": "select_the_text_to_revise"}
    return start, end, text, start, "", ""


def _replace_accessible(editor, start, end, text, before, cancel):
    if (start, end) != editor.selection and (
            not before or editor.text.count(before) != 1 or
            not live_accessibility.select_text(editor.target, before, cancel, whole=before == editor.text)):
        return False
    current = _focused_editor()
    if not current or not _same_document(current, editor) or current.selection != (start, end) or cancel.is_set():
        return False
    if text:
        return type_in_field(text, editor.target, limit=4000)
    if start == end or native.modifiers_down():
        return False
    keys = (native._Input * 2)(*(native._Input(
        1, native._InputData(key=native._KeyInput(win32con.VK_DELETE, 0, flag, 0, 0))) for flag in (0, 2)))
    if cancel.is_set() or native._focused_window() != editor.target[:2]:
        return False
    user = native._user32()
    sent = user.SendInput(2, keys, ct.sizeof(native._Input))
    if sent == 1:
        user.SendInput(1, ct.byref(keys[1]), ct.sizeof(native._Input))
    return sent == 2


def write_editor(kind, text, expected, focus_at_speech, authorized_window, last, cancel, *, required_editor=None):
    editor = _focused_editor()
    window = foreground_window()
    if required_editor is not None and (editor is None or editor.target != required_editor):
        return {"error": "editor_changed"}, None
    voice_window = focus_at_speech[0] if focus_at_speech else None
    discord = (kind == "insert_text" and window and (window == authorized_window or window[0] == voice_window)
               and live_accessibility.discord_window(window))
    if discord and (editor is None or not live_accessibility.is_discord_composer(editor.target)):
        if required_editor is not None:
            return {"error": "focus_discord_message_box"}, None
        if not live_accessibility.focus_discord_composer(window, cancel):
            return {"error": "focus_discord_message_box"}, None
        authorized_window = window
        editor = _focused_editor()
        if editor is None or not live_accessibility.is_discord_composer(editor.target):
            return {"error": "focus_discord_message_box"}, None
    if editor is None:
        if (kind == "insert_text" and not discord and required_editor is None
                and authorized_window is not None and authorized_window[1] != os.getpid()
                and foreground_window() == authorized_window and _edit_content(text, True)
                and _type_unicode_text(authorized_window, text)):
            return {"verified": False, "typed": True, "operation": kind, "characters": len(text)}, None
        return {"error": "focus_discord_message_box" if discord else "focus_an_editable_field"}, None
    if (authorized_window != editor.window and focus_at_speech != editor.target[:2]
            and not (last and _same_document(editor, last.document) and kind != "insert_text")):
        return {"error": "editor_changed"}, None
    change = _change_span(editor, kind, text, expected, last)
    if isinstance(change, dict):
        return change, None
    start, end, text, block_start, block_left, block_right = change
    hwnd = editor.target[1]
    accessible = len(editor.target) == 3
    multiline = True if accessible else bool(win32gui.GetWindowLong(hwnd, -16) & win32con.ES_MULTILINE)
    if not _edit_content(text, multiline):
        return {"error": "unsupported_text_or_editor_format"}, None
    before = _slice_text(editor.text, start, end)
    left, right = _slice_text(editor.text, 0, start), _slice_text(editor.text, end, _units(editor.text))
    if accessible and (_units(left + text + right) > live_accessibility.MAX_EDITOR_TEXT or len(text) > 4000):
        return {"error": "editor_text_too_long_to_verify"}, None
    if cancel.is_set() or _focused_editor() != editor:
        return {"error": "editor_changed"}, None
    if accessible:
        if not _replace_accessible(editor, start, end, text, before, cancel):
            return {"error": "edit_input_unverified", "do_not_retry": True}, None
        expected_text = (left + text + right).replace("\r\n", "\n").replace("\r", "\n")
        after = None
        for _ in range(12):
            after = _focused_editor()
            if after and after.text.replace("\r\n", "\n").replace("\r", "\n") == expected_text:
                break
            if cancel.wait(0.04):
                break
    else:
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
