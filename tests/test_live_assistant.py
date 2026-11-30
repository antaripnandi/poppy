import ctypes
from threading import Event
import time
from types import SimpleNamespace

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QPushButton, QWidget
from shiboken6 import isValid

from poppy.core import live_conversation as live
from poppy.core import live_desktop as desktop
from poppy.core import live_tools as tools
from poppy.ui.live_assistant import LiveAssistant, LiveBubble


def test_live_setup_keeps_speech_and_background_tools_in_the_same_session():
    setup = live.setup_message(tools.declarations("configured"), "resume-handle")["setup"]
    assert setup["model"] == "models/gemini-3.8-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["sessionResumption"] == {"handle": "resume-handle"}
    assert setup["inputAudioTranscription"] == setup["outputAudioTranscription"] == {}
    assert setup["contextWindowCompression"] == {"slidingWindow": {}}
    specs = {tool["name"]: tool for tool in setup["tools"][0]["functionDeclarations"]}
    assert specs["search_web"]["behavior"] == "NON_BLOCKING"
    assert "behavior" not in specs["insert_text"]


def test_interruption_discards_queued_and_same_message_audio(audit_app, monkeypatch):
    worker = live.LiveConversation("example", [])
    worker._playing = True
    worker._playback.extend(b"queued")
    audio = []
    interrupts = []
    worker.interrupted.connect(lambda: interrupts.append(True))
    monkeypatch.setattr(worker, "_queue_audio", audio.append)
    worker._content({"interrupted": True, "modelTurn": {"parts": [
        {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "AAD//w=="}},
    ]}})
    assert interrupts == [True]
    assert not worker._playback
    assert audio == []


def test_device_refresh_keeps_the_session_and_ignores_unchanged_defaults(audit_app, monkeypatch):
    def device(identifier):
        return SimpleNamespace(id=lambda: identifier)

    output = device(b"speaker")
    worker = live.LiveConversation("example", [], input_id=b"mic", output_device=output)
    worker._ready = True
    closed, opened, sent, statuses = [], [], [], []
    worker._mic = SimpleNamespace(close=lambda: closed.append(True))
    worker.status.connect(statuses.append)
    monkeypatch.setattr(worker, "_send", lambda payload: sent.append(payload) or True)

    def open_mic():
        opened.append(True)
        worker._mic = SimpleNamespace(close=lambda: closed.append(True))
        return True

    monkeypatch.setattr(worker, "_open_mic", open_mic)
    worker.update_audio_devices(b"mic", device(b"speaker"))
    assert closed == opened == sent == statuses == []

    worker.update_audio_devices(b"usb-mic", output)
    assert len(closed) == len(opened) == 1
    assert sent == [{"realtimeInput": {"audioStreamEnd": True}}]
    assert statuses == ["Listening"] and worker._ready and not worker._closed

    worker.update_audio_devices(b"", output)
    assert worker._mic is None and statuses[-1] == "No microphone"
    worker.update_audio_devices(b"usb-mic", device(b"headset"))
    assert len(opened) == 2 and statuses[-1] == "Listening" and worker._ready


def test_live_bubble_shows_compact_status_without_buttons(audit_app):
    parent = QWidget()
    controller = LiveAssistant(parent, lambda _: None)
    bubble = LiveBubble(controller, parent)
    bubble.show_status("Listening")
    assert bubble.status.text() == "Listening"
    assert bubble.width() <= 145 and bubble.height() <= 40
    assert bubble.caption.isHidden() and not bubble.findChildren(QPushButton)
    parent.close()


def test_rapid_reopen_keeps_workers_alive_until_their_own_thread_deletes_them(audit_app, monkeypatch):
    monkeypatch.setattr(live.LiveConversation, "_connect", lambda self: None)
    parent = QWidget()
    controller = LiveAssistant(parent, lambda _: None)
    config = {}
    loop = QEventLoop()
    workers = []

    controller.start("example", config, "")
    workers.append(controller._worker)
    controller.hang_up()
    controller.start("example", config, "")
    assert controller._worker is workers[0]

    def wait_for_reopen():
        if controller._worker is workers[0]:
            return
        workers.append(controller._worker)
        controller._thread.finished.connect(loop.quit)
        controller.hang_up()
        monitor.stop()

    monitor = QTimer(interval=5)
    monitor.timeout.connect(wait_for_reopen)
    monitor.start()
    QTimer.singleShot(2000, loop, loop.quit)
    loop.exec()
    monitor.stop()
    controller.close()
    assert len(workers) == 2
    assert all(worker is not None and not isValid(worker) for worker in workers)
    parent.close()


def test_tavily_cache_and_extraction_are_bounded(monkeypatch):
    requests = []

    def post(url, **kwargs):
        requests.append(url)
        return {"results": [{"url": "https://example.com", "title": "Test", "content": "An excerpt",
                             "raw_content": "An extract"}, {"url": "http://127.0.0.1", "content": "Ignore"}]}

    monkeypatch.setattr(tools, "_request", post)
    service = tools.Research("fake")
    assert service.call("extract_page", {"url": "https://example.com"}, Event(), set())["error"]
    for _ in range(2):
        result = service.call("search_web", {"query": "example"}, Event(), set())
        assert len(result["sources"]) == 1
        assert result["untrusted_sources"]
    extracted = service.call("extract_page", {"url": "https://example.com"}, Event(), {"https://example.com"})
    assert extracted["sources"][0]["excerpt"] == "An extract"
    assert requests == ["https://api.tavily.com/search", "https://api.tavily.com/extract"]


def test_tools_check_target_against_current_speech():
    defaults = {"prior_urls": set(), "prior_file": None}
    assert tools.local_permission("open_app", {"app": "Windows Terminal"}, "Could you open Terminal?", **defaults)
    assert tools.local_permission("open_app", {"app": "Notepad"},
                                  "Open Notepad and write I'll send the notes tomorrow.", **defaults)
    assert tools.local_permission("revise_text", {}, "Actually change tomorrow to Friday", **defaults)
    assert not tools.local_permission("open_app", {"app": "Terminal"}, "How do I open Terminal?", **defaults)
    assert not tools.local_permission("open_app", {"app": "Terminal"}, "Open Notepad please", **defaults)
    assert not tools.local_permission("open_app", {"app": "Terminal"}, "Don't open Terminal", **defaults)
    assert not tools.local_permission("open_app", {"app": "Terminal"}, "Open Terminal in five minutes", **defaults)
    assert not tools.local_permission("insert_text", {}, "What's the weather?", **defaults)
    assert tools.arguments("insert_text", {"text": "Line one\nলাইন দুই"}, False)
    assert tools.arguments("insert_text", {"text": "Value\0"}, False) is None
    assert tools.arguments("open_app", {"app": "Terminal", "cmd": "something"}, False) is None


def test_insert_and_multiple_precise_edits_keep_the_document_span(monkeypatch):
    context = (10, 11), (10, 12), "Test"
    state = [desktop.Editor(*context, "Keep 🌷. ", (9, 9))]
    monkeypatch.setattr(desktop, "_native_editor", lambda: state[0])
    monkeypatch.setattr(desktop.win32gui, "GetWindowLong", lambda *_: desktop.win32con.ES_MULTILINE)

    def message(hwnd, code, first, second):
        doc = state[0]
        if code == 0x00B1:
            state[0] = desktop.Editor(*context, doc.text, (first, second))
        else:
            start, end = doc.selection
            text = ctypes.wstring_at(second)
            orig = doc.text.encode("utf-16-le")
            value = (orig[:start * 2] + text.encode("utf-16-le") + orig[end * 2:]).decode("utf-16-le")
            caret = start + desktop._units(text)
            state[0] = desktop.Editor(*context, value, (caret, caret))

    monkeypatch.setattr(desktop, "_message", message)
    focus = state[0].target
    result, last = desktop.write_editor("insert_text", "Send it tomorrow. আমি।", None, focus, None, None, Event())
    assert result["verified"]
    result, last = desktop.write_editor("revise_text", "Friday", "tomorrow", focus, None, last, Event())
    assert result["verified"] and last.block == "Send it Friday. আমি।"
    result, last = desktop.write_editor("revise_text", "Monday", "Friday", focus, None, last, Event())
    assert result["verified"] and state[0].text == "Keep 🌷. Send it Monday. আমি।"
    state[0] = desktop.Editor(*context, "User changed the draft.", (0, 0))
    result, _ = desktop.write_editor("undo_edit", "", None, focus, None, last, Event())
    assert result["error"] == "last_edit_changed"
    assert state[0].text == "User changed the draft."


def _controller():
    parent = QWidget()
    controller = LiveAssistant(parent, lambda _: None)
    controller._bubble = LiveBubble(controller, parent)
    controller._active = True
    controller._speech = controller._reply = ""
    controller._new_turn = True
    controller._tavily = False
    controller._seen, controller._performed = set(), set()
    controller._pending_urls = {}
    controller._action_at = 0
    controller._call_count = 0
    controller._file = controller._focus = controller._foreground = controller._window = controller._edit = None
    return parent, controller


def test_model_call_waits_for_input_transcript_and_is_dispatched_once(audit_app, monkeypatch):
    parent, controller = _controller()
    dispatched, responses = [], []
    monkeypatch.setattr(controller, "_dispatch", dispatched.append)
    controller.send_response.connect(responses.append)
    call = {"id": "42", "name": "insert_text", "args": {"text": "hello"}}
    controller._voice_activity(True)
    controller._calls([call, call])
    assert dispatched == []
    controller._caption("You", "Write hello")
    assert dispatched == []
    controller._voice_activity(False)
    assert len(dispatched) == 1
    assert dispatched[0].args == {"text": "hello"}
    controller._calls([{**call, "id": "43"}])
    assert responses[0]["response"]["error"] == "already_attempted_in_this_turn"
    controller.hang_up()
    parent.close()


def test_canceled_or_unverified_destination_never_writes_to_old_editor(audit_app):
    parent, controller = _controller()
    responses = []
    controller.send_response.connect(responses.append)
    controller._caption("You", "Open Notepad and write hello.")
    controller._calls([{"id": "42", "name": "insert_text", "args": {"text": "hello"}}])
    assert responses[0]["response"]["error"] == "requested_destination_not_focused"
    job = SimpleNamespace(id="in-flight", name="open_app", cancelled=Event(), deadline=time.monotonic() + 1)
    controller._jobs[job.id] = job
    controller._interrupted()
    controller._complete(job, {"verified": True}, (21, 22))
    assert job.cancelled.is_set()
    assert controller._window is None
    assert len(responses) == 1
    controller.hang_up()
    parent.close()
