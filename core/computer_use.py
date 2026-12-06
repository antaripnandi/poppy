"""General-purpose visual desktop automation loop using fast multimodal Gemini Flash."""

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request

from poppy.core import live_desktop as desktop
from poppy.core.agent_bridge import _MEDIA_VKS, _send_vk
from poppy.core.desktop_actions import foreground_window
from poppy.core.screen_assistant import pointer_window, send_pointer_action

_LOG = logging.getLogger(__name__)
_VISION_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

_SYSTEM_PROMPT = """You control the user's live Windows desktop visually across ANY application (existing or brand new).
Look carefully at the fresh screenshot on every turn: read UI text, search boxes, focused cursors, highlighted list rows,
playback icons (Play vs Pause), shortcut hints (e.g. Shift+Enter Play vs Enter Open), and open dialogs before acting.

Return ONE JSON object matching one of these actions:
- {"thought": "...", "action": "open_app", "app": "AppName"}
- {"thought": "...", "action": "switch_window", "title": "WindowTitle"}
- {"thought": "...", "action": "close_window", "name": "AppOrWindowName or active"}
- {"thought": "...", "action": "media", "operation": "play|pause|next|previous", "source": "optional app name"}
- {"thought": "...", "action": "click", "x": 0..1000, "y": 0..1000, "button": "left|double|right"}
- {"thought": "...", "action": "type_text", "text": "...", "clear": true|false, "enter": true|false}
- {"thought": "...", "action": "shortcut", "keys": "ctrl+k|ctrl+l|ctrl+f|ctrl+a|ctrl+c|ctrl+v|ctrl+z|ctrl+t|ctrl+w|enter|shift+enter|tab|shift+tab|escape|backspace|space|up|down|left|right|alt+left"}
- {"thought": "...", "action": "scroll", "direction": "up|down", "x": 500, "y": 500}
- {"thought": "...", "action": "wait", "seconds": 0.8}
- {"thought": "...", "action": "done", "summary": "1 concise spoken sentence confirming what happened"}
- {"thought": "...", "action": "fail", "reason": "brief explanation of why it could not be completed"}

Rules:
- Coordinates x and y are normalized 0..1000 on the shown monitor screenshot.
- Always check `now_playing` in the state JSON before claiming music/media started or paused (opening a playlist/album does NOT mean it is playing if `now_playing` is still paused or showing a previous track).
- Use `close_window` to close an app cleanly instead of clicking small X icons.
- Use `media` to pause/play/skip reliably instead of clicking toggle buttons repeatedly.
- Never repeat the exact same action if it had no effect — try a different element, shortcut, or action.
- If a search box is already open or you clicked it, use type_text cleanly (with clear=true if old text exists).
- If results take a moment to load or need a specific key/click shown on screen (e.g. clicking a result or pressing Shift+Enter vs Enter), act based on what you actually see.
- NEVER call "done" until the CURRENT screenshot (and `now_playing` when relevant) visibly confirms the goal succeeded.
"""


def _norm_to_px(x_norm, y_norm, bounds):
    left, top, right, bottom = bounds
    width = max(1, right - left)
    height = max(1, bottom - top)
    x = max(0, min(1000, int(round(float(x_norm)))))
    y = max(0, min(1000, int(round(float(y_norm)))))
    return left + (x * width) // 1000, top + (y * height) // 1000


def _parse_json_object(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict) or not data.get("action"):
        raise ValueError("Missing action in vision response")
    return data


def _call_vision_model(api_key: str, state: dict, jpeg_bytes: bytes, *, timeout: int = 20) -> dict:
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
        "contents": [{
            "parts": [
                {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg_bytes).decode("ascii")}},
                {"text": json.dumps(state, ensure_ascii=False)},
            ],
        }],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    req = urllib.request.Request(
        _VISION_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    parts = payload["candidates"][0]["content"]["parts"]
    text = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    return _parse_json_object(text)


def _send_enter(fg, cancel):
    if not fg or foreground_window() != fg or cancel.is_set():
        return {"error": "focus_changed"}
    return {"requested": True, "shortcut": "enter"} if _send_vk(0x0D) else {"error": "input_blocked"}


def _execute_decision(decision: dict, bounds, cancel, *, media_manager=None):
    action = str(decision.get("action", "")).strip().casefold()
    if action == "open_app":
        res, _ = desktop.open_registered_app(str(decision.get("app", "")), cancel)
        cancel.wait(0.35)
        return res
    if action == "switch_window":
        res, _ = desktop.switch_window(str(decision.get("title", "")), cancel)
        cancel.wait(0.25)
        return res
    if action == "close_window":
        res = desktop.close_window(str(decision.get("name") or "active"), cancel, foreground=foreground_window())
        cancel.wait(0.35)
        return res
    if action == "media":
        op = str(decision.get("operation", "")).strip().casefold()
        if op not in {"play", "pause", "next", "previous"}:
            return {"error": f"unsupported_media_op:{op}"}
        source = decision.get("source")
        if media_manager is not None:
            res = media_manager.control_playback(op, str(source).strip() if source else None, cancel)
        else:
            vk = _MEDIA_VKS.get(op)
            res = {"verified": True, "operation": op} if (vk and _send_vk(vk)) else {"error": "input_blocked"}
        cancel.wait(0.35)
        return res
    if action == "click":
        if bounds is None:
            return {"error": "screen_bounds_unavailable"}
        btn = {"left": "click", "double": "double_click", "right": "right_click"}.get(
            str(decision.get("button", "left")).casefold(), "click"
        )
        px, py = _norm_to_px(decision.get("x", 500), decision.get("y", 500), bounds)
        ok = send_pointer_action(btn, px, py)
        cancel.wait(0.35)
        return {"verified": True, "px": [px, py]} if ok else {"error": "pointer_click_failed", "px": [px, py]}
    if action == "type_text":
        fg = foreground_window()
        if not fg:
            return {"error": "no_foreground_window"}
        if decision.get("clear"):
            desktop.send_safe_shortcut(fg, "ctrl+a", cancel)
            desktop.send_safe_shortcut(fg, "backspace", cancel)
        text = str(decision.get("text", ""))
        if not text:
            return {"error": "missing_text"}
        ok = desktop._type_unicode_text(fg, text)
        if not ok:
            return {"error": "type_failed"}
        entered = False
        if decision.get("enter"):
            entered = bool(_send_enter(fg, cancel).get("requested"))
        cancel.wait(0.6)
        return {"verified": True, "typed": True, "enter": entered}
    if action == "shortcut":
        fg = foreground_window()
        keys = str(decision.get("keys", "")).strip()
        res = _send_enter(fg, cancel) if keys.casefold() == "enter" else desktop.send_safe_shortcut(fg, keys, cancel)
        cancel.wait(0.45)
        return res
    if action == "scroll":
        if bounds is None:
            return {"error": "screen_bounds_unavailable"}
        direction = "up" if str(decision.get("direction", "down")).casefold() == "up" else "down"
        px, py = _norm_to_px(decision.get("x", 500), decision.get("y", 500), bounds)
        target = pointer_window(px, py)
        ok = bool(target and send_pointer_action(direction, px, py, expected_window=target))
        cancel.wait(0.3)
        return {"verified": True, "direction": direction} if ok else {"error": "scroll_failed"}
    if action == "wait":
        secs = max(0.2, min(2.0, float(decision.get("seconds", 0.8))))
        cancel.wait(secs)
        return {"verified": True, "waited": secs}
    return {"error": f"unknown_action:{action}"}


def _decision_signature(decision: dict) -> tuple:
    action = str(decision.get("action", "")).strip().casefold()
    return (
        action,
        decision.get("x"),
        decision.get("y"),
        decision.get("keys"),
        decision.get("app"),
        decision.get("name"),
        decision.get("operation"),
    )


def run_computer_task(task: str, api_key: str, cancel, *, capture_fn, media_manager=None,
                      max_steps: int = 10, model_fn=_call_vision_model) -> dict:
    """Execute a general desktop task via screenshot -> vision decision -> real input loop."""
    goal = (task or "").strip()
    if not goal:
        return {"error": "missing_task"}
    if not api_key:
        return {"error": "missing_api_key"}

    history = []
    signatures = []
    for step in range(1, max_steps + 1):
        if cancel.is_set():
            return {"error": "cancelled"}
        jpeg_bytes, bounds = capture_fn()
        if cancel.is_set():
            return {"error": "cancelled"}
        if not jpeg_bytes:
            return {"error": "screen_capture_unavailable"}

        active = desktop.window_context(foreground_window())
        wins = desktop.list_windows(cancel)
        now_playing = None
        if media_manager is not None:
            try:
                now_playing = media_manager.current_track()
            except Exception:
                now_playing = None
        state = {
            "task": goal,
            "step": step,
            "max_steps": max_steps,
            "active_window": active,
            "now_playing": now_playing,
            "open_windows": [w.get("title", "") for w in wins.get("windows", [])[:12] if w.get("title")],
            "history": history[-8:],
        }
        if len(signatures) >= 2 and signatures[-1] == signatures[-2]:
            state["warning"] = "You already tried that exact action — try a different element, shortcut, or action."
        try:
            decision = model_fn(api_key, state, jpeg_bytes)
        except urllib.error.HTTPError as exc:
            _LOG.warning("Computer-use HTTP error %s", exc.code)
            return {"error": "vision_api_http_error", "status": exc.code}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError) as exc:
            _LOG.warning("Computer-use step failed: %s", exc)
            return {"error": "vision_api_failed", "output": str(exc)[:200]}

        if cancel.is_set():
            return {"error": "cancelled"}

        action = str(decision.get("action", "")).strip().casefold()
        thought = str(decision.get("thought", ""))[:240]
        if action == "done":
            return {
                "verified": True,
                "steps": step,
                "output": str(decision.get("summary") or "Done.").strip(),
            }
        if action == "fail":
            return {
                "error": "task_failed",
                "steps": step,
                "output": str(decision.get("reason") or "Could not complete the task.").strip(),
            }

        signatures.append(_decision_signature(decision))
        result = _execute_decision(decision, bounds, cancel, media_manager=media_manager)
        history.append({"step": step, "action": action, "thought": thought, "result": result})

    return {
        "error": "max_steps_reached",
        "steps": max_steps,
        "output": "Reached the step limit before confirming the task completed.",
    }
