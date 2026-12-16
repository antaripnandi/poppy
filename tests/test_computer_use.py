"""Offline tests for Jarvis desktop decisions and input boundaries."""
from threading import Event

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage

from poppy.core import computer_use as engine
from poppy.core.live_tools import declarations


def image(color):
    pixels = QImage(160, 90, QImage.Format.Format_RGB32)
    pixels.fill(color)
    stream = QBuffer()
    stream.open(QIODevice.OpenModeFlag.WriteOnly)
    assert pixels.save(stream, "JPEG")
    return bytes(stream.data())


@pytest.fixture
def scene(monkeypatch):
    window = (1234, 5678)
    state = {"window": window, "editor": (window, 9), "controls": [], "clicks": [], "typed": [],
             "image": image("white"), "bounds": (-1920, 0, 0, 1080)}
    monkeypatch.setattr(engine, "foreground_window", lambda: state["window"])
    monkeypatch.setattr(engine, "focused_target", lambda: state["editor"])
    monkeypatch.setattr(engine.access, "read_window", lambda *_: {"controls": state["controls"]})
    monkeypatch.setattr(engine.desktop, "window_context", lambda _: {"title": "Fixture"})
    monkeypatch.setattr(engine.desktop, "list_windows", lambda _: {"windows": []})
    monkeypatch.setattr(engine, "pointer_window", lambda *_: (window[0], 42, window[1]))
    monkeypatch.setattr(engine, "send_pointer_action",
                        lambda *args, **kw: state["clicks"].append((args, kw)) or True)
    monkeypatch.setattr(engine.desktop, "_type_unicode_text", lambda *args: state["typed"].append(args) or True)
    return state


def run(scene, model, steps=1):
    return engine.run_computer_task("test", "offline", Event(), model_fn=model, max_steps=steps,
                                    capture_fn=lambda: (scene["image"], scene["bounds"]))


def test_disabled_desktop_control_not_advertised():
    assert all(item["name"] != "run_desktop_task" for item in declarations(False, app_control=False))


@pytest.mark.parametrize("x", [None, True, "5", -1, 1001, float("nan")])
def test_invalid_coordinates_never_click(scene, x):
    assert run(scene, lambda *_: {"action": "click", "x": x, "y": 100})["error"] == "invalid_coordinates"
    assert not scene["clicks"]


def test_changed_pixels_force_replan(scene):
    def model(*_):
        scene["image"] = image("blue")
        return {"action": "click", "x": 500, "y": 500}

    run(scene, model)
    assert not scene["clicks"]


def test_bounded_coordinates_repeat_and_owner(scene):
    result = run(scene, lambda *_: {"action": "click", "x": 1000, "y": 1000}, 3)
    assert result["error"] == "stuck"
    assert scene["clicks"] == [(("click", -1, 1079), {"expected_window": (1234, 42, 5678)})]


def test_other_window_under_pointer(scene, monkeypatch):
    monkeypatch.setattr(engine, "pointer_window", lambda *_: (111, 2, 3))
    assert run(scene, lambda *_: {"action": "click", "x": 300, "y": 300})["error"] == "pointer_target_changed"
    assert not scene["clicks"]


@pytest.mark.parametrize("key", ["window", "editor"])
def test_focus_change_before_typing(scene, key):
    def model(*_):
        scene[key] = (333, 999)
        return {"action": "type_text", "clear": True, "text": "private"}

    assert run(scene, model).get("error")
    assert not scene["typed"]


def test_confirm_after_new_frame_only(scene):
    def model(_, state, jpeg):
        if state.get("verify"):
            assert jpeg == scene["image"]
            return {"action": "unverified"}
        scene["image"] = image("black")
        return {"action": "done", "summary": "Worked"}

    assert run(scene, model)["error"] == "unverified"


def test_risky_click_and_enter_stop(scene):
    scene["controls"] = [{"role": "button", "label": "Send", "enabled": True, "bounds": [-1200, 400, -800, 600]}]
    assert run(scene, lambda *_: {"action": "click", "x": 500, "y": 500})["error"] == "confirmation_required"
    assert run(scene, lambda *_: {"action": "shortcut", "keys": "enter"})["error"] == "confirmation_required"
    assert not scene["clicks"]


def test_control_identity_is_bound_to_observation(scene, monkeypatch):
    item = {"role": "button", "label": "Find", "enabled": True, "bounds": [-1200, 400, -800, 600]}
    scene["controls"] = [item]
    calls = []
    monkeypatch.setattr(engine.access, "click_control",
                        lambda *a, **kw: calls.append(kw["expected"]) or ({"requested": True}, None))
    run(scene, lambda *_: {"action": "control", "id": 0, "label": "Find"})
    assert calls == [item]
    assert not scene["clicks"]


def test_user_switch_between_steps_stops_task(scene, monkeypatch):
    def switch_during_wait(_self, _seconds):
        scene["window"] = (777, 888)
        return False

    monkeypatch.setattr(Event, "wait", switch_during_wait)
    result = run(scene, lambda *_: {"action": "wait", "seconds": 0.2}, 2)
    assert result["error"] == "focus_changed"


def test_fresh_frame_reports_meaningful_change(scene):
    def model(_, state, jpeg):
        if state["step"] == 1:
            scene["image"] = image("black")
            return {"action": "wait", "seconds": 0.2}
        assert state["screen_changed"]
        return {"action": "fail", "reason": "observed"}

    assert run(scene, model, 2)["output"] == "observed"
