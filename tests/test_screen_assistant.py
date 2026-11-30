import base64

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget
import pytest

from poppy.core.screen_assistant import parse_answer, question_payload
from poppy.ui import screen_assistant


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
