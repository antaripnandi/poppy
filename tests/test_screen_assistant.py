import base64
from types import SimpleNamespace

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
import pytest

from poppy.core.screen_assistant import parse_answer, question_payload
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
    assert requests == []
    assistant.ask()
    assert requests == [("example", message.removeprefix("Ask "), _frame().copy(QRect(10, 20, 80, 60)))]
