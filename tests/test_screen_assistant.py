import base64
from types import SimpleNamespace

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
import pytest
import win32api

from poppy.core import desktop_actions, screen_assistant as capture
from poppy.core.screen_assistant import parse_answer, parse_proposal, question_payload
from poppy.ui import cursor_bubble, screen_assistant
from poppy.ui.cursor_bubble import bubble_position


def _frame():
    image = QImage(200, 120, QImage.Format.Format_RGB32)
    image.fill(QColor("#ddeeff"))
    return image


def test_response_accepts_a_box_without_turning_it_into_input():
    assert parse_answer('{"answer":"Settings is on the right.","box":[12,22,85,100]}') == (
        "Settings is on the right.", (12, 22, 85, 100))
    assert parse_answer('{"answer":"Look on the right.","box":[12,true,200,1200]}') == (
        "Look on the right.", ())
    assert parse_answer('["click"]') == ("", ())


def test_question_payload_contains_only_question_and_chosen_pixels():
    question = "Where is Settings?"
    assert question_payload(question)["contents"] == [{"parts": [{"text": question}]}]
    region = _frame().copy(QRect(10, 30, 80, 60))
    payload = question_payload(question, region)
    parts = payload["contents"][0]["parts"]
    assert parts[0] == {"text": question}
    assert len(parts) == 2
    assert "tools" not in payload
    assert QImage.fromData(base64.b64decode(parts[1]["inlineData"]["data"])) == region


def test_live_window_capture_checks_focus_and_masks_display_at_pixel_scale(monkeypatch):
    target = (123, 456)
    frame = _frame()
    active = [target]
    grabbed = []

    def grab(hwnd):
        grabbed.append(hwnd)
        return SimpleNamespace(toImage=frame.copy)

    screen = SimpleNamespace(name=lambda: "DISPLAY2", geometry=lambda: QRect(-100, 0, 100, 60), grabWindow=grab)
    monkeypatch.setattr(desktop_actions, "foreground_window", lambda: active[0])
    monkeypatch.setattr(capture.QGuiApplication, "screens", lambda: [screen])
    monkeypatch.setattr(win32api, "MonitorFromWindow", lambda hwnd, _: hwnd)
    monkeypatch.setattr(win32api, "GetMonitorInfo", lambda _: {"Device": "display2"})
    # Use the same mock device name as the Qt display lookup.
    monkeypatch.setattr(capture, "screen_snapshot", lambda name: (screen.grabWindow(0).toImage(), None))

    assert capture.visible_window_snapshot(target) == frame
    masked = capture.visible_window_snapshot(target, display=True, mask=QRect(-90, 5, 20, 15))
    assert masked.pixelColor(19, 10) == frame.pixelColor(19, 10)
    assert masked.pixelColor(20, 10) == QColor("black")
    assert masked.pixelColor(59, 39) == QColor("black")
    assert masked.pixelColor(60, 40) == frame.pixelColor(60, 40)
    active[0] = (321, 654)
    assert capture.visible_window_snapshot(target).isNull()
    assert grabbed == [123, 0]


@pytest.fixture
def preview(monkeypatch):
    parent = QWidget()
    assistant = screen_assistant.ScreenAssistant(parent)
    assistant.open_for("test-key")
    frame = _frame()
    bounds = (-200, -120, 0, 0)
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: (frame, bounds))
    clicks = []
    monkeypatch.setattr(screen_assistant, "send_pointer_action", lambda *args: clicks.append(args) or True)
    assistant.select_screen()
    assistant._after_hide()
    assistant._picker.area_selected.emit(QRect(10, 20, 80, 60))
    assistant._after_hide()
    yield assistant, frame, clicks
    assistant.reject()
    parent.close()


def test_model_highlight_stays_passive_until_one_explicit_click(preview):
    assistant, frame, clicks = preview
    assistant._answered("The settings button is highlighted.", (200, 300, 600, 500), "")
    assert assistant.preview.point is None
    assert not assistant.click.isEnabled()
    assistant._mark_highlight()
    assert assistant.preview.point == QPoint(32, 24)
    assert assistant.click.isEnabled()
    assert clicks == []

    assistant.click.click()
    assistant._after_hide()
    assistant._after_hide()
    assert clicks == [("click", -158, -76)]


def test_changed_pixels_and_cancelled_approvals_never_dispatch(preview):
    assistant, frame, clicks = preview
    assistant.preview.point = QPoint(22, 20)
    assistant._approve("click")
    frame.setPixelColor(32, 40, QColor("#112233"))
    assistant._after_hide()
    assert clicks == []
    assert assistant.preview.image.isNull()
    assert "target changed" in assistant.status.text()

    assistant.select_screen()
    assistant._after_hide()
    assistant._picker.area_selected.emit(QRect(10, 20, 80, 60))
    assistant._after_hide()
    assistant.preview.point = QPoint(22, 20)
    assistant._approve("down")
    assistant.reject()  # The assistant is hidden while it waits to verify the target.
    assistant._after_hide()
    assert clicks == []
    assert assistant.preview.image.isNull()


def test_push_to_talk_uses_text_only_and_interrupts_spoken_replies(monkeypatch):
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = ["Music"]
    controller = ActionController(parent, lambda _: pytest.fail("A question must not open an app"))
    controller.configure({})
    controller._keys = {"gemini": ["example"]}
    controller.open()
    requests = []
    spoken = []
    monkeypatch.setattr(screen_assistant.AssistantRequest, "ask", lambda _, *args: requests.append(args))
    monkeypatch.setattr(screen_assistant.ScreenAssistant, "_read_aloud", lambda self: spoken.append(self.answer.toPlainText()))
    controller.submit("What is a focus sprint?", spoken=True)
    assert requests == [("example", "What is a focus sprint?", None)]
    assistant = controller._assistant
    assistant._answered("A short block of focused work.", (), "")
    assert spoken == ["A short block of focused work."]

    controller.suspend()
    assert not assistant.isVisible()
    assert assistant.answer.toPlainText() == ""


def test_discard_selection_does_not_share_anything(monkeypatch):
    parent = QWidget()
    assistant = screen_assistant.ScreenAssistant(parent)
    assistant.open_for("test-key")
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: (_frame(), (0, 0, 200, 120)))
    monkeypatch.setattr(screen_assistant.AssistantRequest, "ask", lambda *_: pytest.fail("Capture must be local"))
    assistant.select_screen()
    assistant._after_hide()
    assistant.reject()
    assert assistant._picker is None
    assert not assistant.isVisible()


def test_pointing_is_visible_without_moving_the_mouse(preview):
    assistant, _, clicks = preview
    assistant.preview.point = QPoint(22, 20)
    assistant._approve("point")
    assistant._after_hide()
    assert assistant._marker.isVisible()
    assert clicks == []
    assistant._finish_pointing()
    assert assistant._marker is None
    assert assistant.isVisible()


def test_cursor_bubble_switches_sides_inside_a_negative_coordinate_monitor():
    bounds = QRect(-1600, -40, 1600, 900)
    size = QSize(334, 96)
    position, side = bubble_position(QPoint(-12, 850), size, bounds, 1)
    assert side == -1 and position.x() < -12 and position.y() < 850
    assert bounds.contains(QRect(position, size))
    position, side = bubble_position(QPoint(-1590, 0), size, bounds, side)
    assert side == 1 and position.x() > -1590
    assert bounds.contains(QRect(position, size))


def test_open_spotify_from_assistant_launches_locally_without_a_prompt(monkeypatch):
    from poppy.ui import actions

    parent = QWidget()
    parent._active_tab_names = []
    controller = actions.ActionController(parent, lambda _: pytest.fail("Spotify is an app"))
    controller.configure({})
    controller.open()
    monkeypatch.setattr(actions.AppLauncherIndexer, "get_installed_apps", lambda: [])
    monkeypatch.setattr(screen_assistant.AssistantRequest, "ask",
                        lambda *_: pytest.fail("Opening an app must stay local"))
    launched = []
    monkeypatch.setattr(actions.os, "startfile", launched.append)
    controller.open_assistant()
    controller._assistant.question.setText("Open Spotify.")
    controller._assistant.ask()
    assert launched == ["spotify:"]
    assert not controller._panel.confirm.isVisible()
    assert controller._panel.status.text() == "Opening Spotify…"


def test_pending_timer_button_stays_put_and_can_be_clicked(monkeypatch):
    from poppy.core.pomodoro import PomodoroManager
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = []
    parent.pomodoro = PomodoroManager(parent=parent)
    controller = ActionController(parent, lambda _: None)
    controller.configure({})
    cursor = QPoint(170, 130)
    monkeypatch.setattr(cursor_bubble, "QCursor", SimpleNamespace(pos=lambda: cursor))
    controller._show(activate=False)
    controller.submit("Start the timer", spoken=True)
    panel = controller._panel
    panel._follow()
    parked = panel.pos()
    cursor = panel.confirm.mapToGlobal(panel.confirm.rect().center())
    panel._follow()
    assert panel.pos() == parked
    assert not parent.pomodoro.is_running
    QTest.mouseClick(panel.confirm, Qt.MouseButton.LeftButton)
    assert parent.pomodoro.is_running


@pytest.mark.parametrize(("message", "through_voice"), [
    ("What’s on my screen?", True),
    ("Can you describe what's on my screen?", True),
    ("Ask what do you see?", True),
    ("Look at my screen.", False),
])
def test_screen_question_waits_for_an_approved_crop(monkeypatch, message, through_voice):
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = []
    controller = ActionController(parent, lambda _: None)
    controller.configure({})
    controller._keys = {"gemini": ["example"]}
    controller.open()
    requests = []
    monkeypatch.setattr(screen_assistant.AssistantRequest, "ask", lambda _, *args: requests.append(args))
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: (_frame(), (0, 0, 200, 120)))
    if through_voice:
        controller.submit(message, spoken=True)
    else:
        controller.open_assistant()
        controller._assistant.question.setText(message)
        controller._assistant.ask()

    assistant = controller._assistant
    assistant._after_hide()
    assert assistant._picker is not None
    assert requests == []
    assistant._picker.area_selected.emit(QRect(10, 20, 80, 60))
    assistant._after_hide()
    assert requests == []
    assistant.ask()
    assert requests == [("example", message.removeprefix("Ask "), _frame().copy(QRect(10, 20, 80, 60)))]


def test_live_scroll_uses_same_window_without_a_screenshot(monkeypatch):
    parent = QWidget()
    assistant = screen_assistant.ScreenAssistant(parent)
    assistant.open_for("")
    monkeypatch.setattr(screen_assistant, "monitor_bounds", lambda _: (-200, 0, 0, 120))
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: pytest.fail("Scroll must not capture"))
    target = [(12, 5, 9)]
    monkeypatch.setattr(screen_assistant, "pointer_window", lambda *args: target[0])
    sent = []
    monkeypatch.setattr(screen_assistant, "send_pointer_action", lambda *args: sent.append(args) or True)

    assistant.select_scroll()
    assistant._after_hide()
    assistant._picker.area_selected.emit(QRect(20, 30, 1, 1))
    assistant._after_hide()
    assert sent == []
    assert assistant.up.isEnabled()
    for button in (assistant.down, assistant.up):
        button.click()
        assistant._after_hide()
        assert assistant.isVisible()
    assert sent == [("down", -180, 30, (12, 5, 9)), ("up", -180, 30, (12, 5, 9))]
    target[0] = (13, 5, 9)
    assistant.down.click()
    assistant._after_hide()
    assert len(sent) == 2
    assert "target changed" in assistant.status.text()


def test_ink_requires_a_closed_area(audit_app):
    parent = QWidget()
    screen = audit_app.primaryScreen()
    start = QPoint(30, 30)
    ink = screen_assistant.LiveInk(parent, screen, start)
    for point in [(60, 30), (90, 30), (90, 60), (90, 90), (60, 90), (30, 90), (30, 60)]:
        ink.sample(QPoint(*point))
    assert ink.selection() is not None
    ink.sample(QPoint(100, 160))
    assert ink.selection() is None


def test_capture_waits_for_mouse_release(monkeypatch):
    parent = QWidget()
    assistant = screen_assistant.ScreenAssistant(parent)
    assistant.open_for("")
    captured = []
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda display: (
        captured.append(display) or _frame(), (0, 0, 200, 120)))
    assistant.select_screen()
    assistant._after_hide()
    assert captured == []
    assistant._picker.area_selected.emit(QRect(10, 20, 80, 60))
    assert captured == []
    assistant._after_hide()
    assert len(captured) == 1


def test_spoken_question_uses_the_circled_area_without_uploading(monkeypatch, audit_app):
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = []
    controller = ActionController(parent, lambda _: None)
    controller.configure({})
    controller._keys = {"gemini": ["example"]}
    controller._ink_region = audit_app.primaryScreen().name(), QRect(20, 20, 80, 60)
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: (_frame(), (0, 0, 200, 120)))
    monkeypatch.setattr(screen_assistant.AssistantRequest, "ask", lambda *_: pytest.fail("Sending requires approval"))
    controller.submit("What is this button?", spoken=True)
    assistant = controller._assistant
    assistant._after_hide()
    assert assistant._picker is None
    assert assistant.preview.image == _frame().copy(QRect(20, 20, 80, 60))
    assert assistant.question.text() == "What is this button?"
    assert assistant.share_area.isVisible()
    assert not assistant.preview.isVisible()
    assert not assistant.input_row.isVisible()
    assistant.area_details.click()
    assert assistant.preview.isVisible()


def test_silent_circle_can_use_the_next_spoken_question(monkeypatch, audit_app):
    parent = QWidget()
    assistant = screen_assistant.ScreenAssistant(parent)
    assistant.open_for("example", spoken=True)
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: (_frame(), (0, 0, 200, 120)))
    assistant.select_ink(audit_app.primaryScreen().name(), QRect(20, 20, 80, 60))
    assistant._after_hide()
    assert assistant.status.text().startswith("What should I look for?")
    assistant.interrupt_for_voice(keep_area=True)
    assert assistant.continue_area("Why is that button disabled?")
    assert assistant.question.text() == "Why is that button disabled?"
    assert assistant.share_area.isVisible()


def test_model_can_only_propose_known_actions_and_needs_confirmation():
    from poppy.core.pomodoro import PomodoroManager
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = ["Home"]
    parent.pomodoro = PomodoroManager(parent=parent)
    controller = ActionController(parent, lambda _: pytest.fail("Tab must be enabled"))
    controller.configure({})
    controller.open()
    controller.open_assistant()
    assert parse_proposal('{"action":"run_command","value":"anything"}') is None
    controller._assistant._proposed(parse_proposal('{"action":"tab","value":"Music"}'))
    assert controller._assistant.status.text() == "That action is unavailable."
    controller._assistant._proposed(parse_proposal('{"action":"start","value":""}'))
    assert not parent.pomodoro.is_running
    assert controller._panel.confirm.isVisible()
    controller.confirm()
    assert parent.pomodoro.is_running


def test_talk_and_circle_use_separate_hotkeys(monkeypatch):
    from poppy.ui import actions

    parent = QWidget()
    controller = actions.ActionController(parent, lambda _: None)
    controller.configure({})
    controller._shortcut = controller._circle_shortcut = True
    started = []
    monkeypatch.setattr(actions.native, "hold_shortcut_down", lambda _: True)
    monkeypatch.setattr(actions.native, "action_circle_down", lambda: True)
    monkeypatch.setattr(controller, "_start_voice", lambda **options: started.append(options))
    assert controller.handle_shortcut(actions.native.ACTION_HOTKEY)
    assert controller.handle_shortcut(actions.native.ACTION_CIRCLE_HOTKEY)
    assert started == [{"hold": True, "circle": False}, {"hold": True, "circle": True}]


def test_directional_voice_scroll_does_not_open_a_picker(monkeypatch, audit_app):
    from poppy.ui.actions import ActionController

    parent = QWidget()
    parent._active_tab_names = []
    controller = ActionController(parent, lambda _: None)
    controller.configure({})
    controller.open()
    point = audit_app.primaryScreen().geometry().center()
    monkeypatch.setattr(screen_assistant, "QCursor", SimpleNamespace(pos=lambda: point))
    monkeypatch.setattr(screen_assistant, "monitor_bounds", lambda _: (0, 0, 800, 800))
    monkeypatch.setattr(screen_assistant, "screen_snapshot", lambda _: pytest.fail("Scrolling needs no screenshot"))
    monkeypatch.setattr(screen_assistant, "pointer_window", lambda *_: (11, 22, 33))
    sent = []
    monkeypatch.setattr(screen_assistant, "send_pointer_action", lambda *args: sent.append(args) or True)
    controller.submit("Scroll down.", spoken=True)
    assistant = controller._assistant
    assistant._after_hide()
    assert sent == [("down", point.x(), point.y(), (11, 22, 33))]
    assert not assistant.isVisible()
    assert assistant._picker is None


def test_follow_up_sends_previous_text_turn_with_roles():
    payload = question_payload("And Bengali?", history=[("Translate hello to Hindi", "Namaste.")])
    assert payload["contents"] == [
        {"role": "user", "parts": [{"text": "Translate hello to Hindi"}]},
        {"role": "model", "parts": [{"text": "Namaste."}]},
        {"role": "user", "parts": [{"text": "And Bengali?"}]},
    ]


def test_large_screenshot_falls_back_to_jpeg_when_png_exceeds_limit():
    image = QImage(900, 900, QImage.Format.Format_RGB32)
    bits = image.bits()
    # Pseudo-random bytes so PNG exceeds 512 KB while JPEG compresses compactly.
    raw = bytearray(len(bits))
    state = 123456789
    for idx in range(0, len(raw), 4):
        state = (1103515245 * state + 12345) & 0x7fffffff
        raw[idx] = state & 0xff
        raw[idx + 1] = (state >> 8) & 0xff
        raw[idx + 2] = (state >> 16) & 0xff
        raw[idx + 3] = 255
    bits[:] = raw
    payload = question_payload("What is this?", image)
    inline = payload["contents"][0]["parts"][1]["inlineData"]
    assert inline["mimeType"] == "image/jpeg"
    decoded = QImage.fromData(base64.b64decode(inline["data"]))
    assert decoded.size() == image.size()
