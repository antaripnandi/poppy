import base64
from contextlib import contextmanager
import ctypes
import struct
from threading import Event
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEventLoop, QPoint, QRect, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QPushButton, QWidget
from shiboken6 import isValid

from poppy.core import live_conversation as live
from poppy.core import live_accessibility as uia
from poppy.core import live_desktop as desktop
from poppy.core import live_tools as tools
from poppy.core.app_mixer import AppVolume
from poppy.core import app_mixer
from poppy.core.live_history import LiveHistory
from poppy.ui import live_assistant
from poppy.ui.live_assistant import Call, LiveAssistant, LiveBubble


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
    assert specs["look_at_screen"]["parameters"]["properties"]["target"]["enum"] == ["window", "display"]


def test_history_is_encrypted_and_seeded_before_mic_on_a_new_session(audit_app, monkeypatch):
    history = LiveHistory()
    history.clear()
    assert history.record("My project name is Copper Tangerine.", "I will remember that name.")
    assert b"Copper Tangerine" not in history.path.read_bytes()
    restored = LiveHistory()
    assert restored.exchanges == history.exchanges

    setup = live.setup_message([], seed_history=True)["setup"]
    assert setup["historyConfig"] == {"initialHistoryInClientContent": True}
    assert "historyConfig" not in live.setup_message([], "resume", seed_history=True)["setup"]
    worker = live.LiveConversation("example", [], history=restored.exchanges)
    worker._started = time.monotonic()
    sequence = []
    monkeypatch.setattr(worker, "_send", lambda payload: sequence.append(payload) or True)
    monkeypatch.setattr(worker, "_open_mic", lambda: sequence.append("mic"))
    worker._event({"setupComplete": {}})
    content = sequence[0]["clientContent"]
    assert content["turnComplete"]
    assert [turn["role"] for turn in content["turns"]] == ["user", "model"]
    assert sequence[1:] == ["mic"]
    restored.clear()
    assert LiveHistory().exchanges == []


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


def test_live_send_queue_keeps_the_connection_and_recovers_from_a_stall(audit_app, monkeypatch):
    worker = live.LiveConversation("example", [])
    clock = [100.0]
    pending = [live._MICROPHONE_QUEUE_LIMIT]
    sent, resumed = [], []
    worker._started = worker._last_activity = clock[0]
    worker._ready = True
    worker._mic = SimpleNamespace(read=lambda: b"\0\0", close=lambda: None)
    worker._socket = SimpleNamespace(bytesToWrite=lambda: pending[0], sendTextMessage=lambda message: sent.append(message) or 1,
                                     closeCode=lambda: SimpleNamespace(value=1000), closeReason=lambda: "",
                                     abort=lambda: None, deleteLater=lambda: None)
    worker.connection_reset.connect(lambda: resumed.append(True))
    monkeypatch.setattr(live.time, "monotonic", lambda: clock[0])

    assert worker.respond({"id": "screen", "response": {"view": "shared"}})
    worker._sample()
    assert len(sent) == 1 and worker._ready
    pending[0] = 0
    worker._sample()
    assert len(sent) == 2 and worker._send_blocked_at is None

    pending[0] = live._MICROPHONE_QUEUE_LIMIT
    worker._sample()
    clock[0] += live._SEND_STALL_SECONDS
    worker._sample()
    assert resumed == [True] and worker._retry_timer.isActive() and not worker._closed
    worker.stop()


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


def test_live_bubble_only_shows_its_chip_for_status_or_captions(audit_app):
    parent = QWidget()
    controller = LiveAssistant(parent, lambda _: None)
    bubble = LiveBubble(controller, parent)
    bubble.show_status("Listening")
    assert bubble.status.text() == "Listening"
    assert bubble.size() == bubble._avatar.size()
    assert bubble._chip.isHidden() and not bubble.mask().contains(QPoint(0, 0))
    assert bubble.caption.isHidden() and not bubble.findChildren(QPushButton)
    bubble.show_status("Working")
    assert not bubble._chip.isHidden() and bubble.height() > bubble._avatar.height()
    bubble.show_status("Speaking")
    bubble._toggle_caption(True)
    bubble.show_caption("Poppy", "Today’s weather is clear.")
    assert not bubble.caption.isHidden() and "clear" in bubble.caption.text()
    bubble.clear_caption()
    assert bubble._chip.isHidden() and bubble.size() == bubble._avatar.size()
    parent.close()


def test_companion_stays_by_a_stationary_pointer(audit_app, monkeypatch):
    parent = QWidget()
    bubble = LiveBubble(LiveAssistant(parent, lambda _: None), parent)
    bounds = QRect(-1000, 0, 1000, 600)
    point = QPoint(-730, 240)
    display = SimpleNamespace(availableGeometry=lambda: bounds)
    monkeypatch.setattr("poppy.ui.cursor_bubble.QGuiApplication.screenAt", lambda _: display)
    monkeypatch.setattr("poppy.ui.cursor_bubble.QCursor.pos", lambda: point)
    expected, _ = bubble._pointer_target(point, bounds.adjusted(8, 8, -8, -8))
    bubble._follow()
    bubble._follow()
    assert bubble.pos() == expected
    parent.close()


def test_voice_expression_follows_the_sink_and_clears_when_interrupted(audit_app):
    assert live.pcm_expression(b"\0") == (0, 0)
    voice = struct.pack("<480h", *([9600, -9600] * 240))
    tone = struct.pack("<480h", *([9600] * 480))
    assert live.pcm_expression(voice) == (1, 1)
    assert live.pcm_expression(tone) == (1, 0)
    worker = live.LiveConversation("example", [])
    position = [0]
    worker._output = SimpleNamespace(write=len)
    worker._speaker = SimpleNamespace(bytesFree=lambda: 4800, processedUSecs=lambda: position[0], reset=lambda: None)
    levels = []
    worker.output_level.connect(lambda level, roughness: levels.append((level, roughness)))
    worker._playback.extend(b"\0" * 960 + voice)
    worker._drain_playback()
    assert levels == []
    position[0] = 21000
    worker._drain_playback()
    assert levels == [(1, 1)]
    worker._flush_playback()
    assert levels[-1] == (0, 0)


def test_window_tools_limit_shared_text_and_require_explicit_clicks():
    context = {"prior_urls": set(), "prior_file": None}
    assert "act_in_app" not in {entry["name"] for entry in tools.declarations("")}
    assert "act_in_app" in {entry["name"] for entry in tools.declarations("", app_control=True)}
    assert tools.local_permission("where_now", {}, "What app am I using?", **context)
    assert tools.local_permission("read_window", {"detail": "text"}, "Read the text in this window", **context)
    assert not tools.local_permission("read_window", {"detail": "document"}, "Read the text in this window", **context)
    assert tools.local_permission("read_window", {"detail": "document"}, "Read the whole document in this window", **context)
    assert tools.local_permission("act_in_app", {"label": "Send"}, "Click the Send button", **context)
    assert not tools.local_permission("act_in_app", {"label": "Send"}, "What does the Send button do?", **context)
    assert not tools.local_permission("confirm_click", {}, "Yep", **context)


def test_risky_windows_click_rechecks_the_control_and_only_invokes_once(monkeypatch):
    window = 12, 345
    item = {"role": "button", "label": "Send", "bounds": [5, 5, 60, 20], "enabled": True, "focused": False}
    matches = [item]
    invocations = []

    def walk(target, cancel, collect):
        assert target == window
        complete = all(collect(ctypes.c_void_p(index + 1), node) for index, node in enumerate(matches))
        return complete, ""

    def method(element, slot, *types):
        return (lambda obj: invocations.append(obj.value) or 0) if slot == 3 else lambda _: 0

    @contextmanager
    def invoke(element, *_):
        yield element

    monkeypatch.setattr(uia, "_walk_window", walk)
    monkeypatch.setattr(uia, "_find_named_control", lambda target, label, cancel, collect: walk(target, cancel, collect))
    monkeypatch.setattr(uia, "foreground_window", lambda: window)
    monkeypatch.setattr(uia, "_control_details", lambda _: (matches[0], False))
    monkeypatch.setattr(uia.native, "_uia_method", method)
    monkeypatch.setattr(uia.native, "_uia_object", invoke)
    result, proof = uia.click_control(window, "Send", Event())
    assert result == {"confirmation_required": True, "label": "Send"} and not invocations
    matches[0] = {**item, "bounds": [10, 10, 60, 20]}
    assert uia.click_control(window, "Send", Event(), approved=proof)[0] == {"error": "control_changed"}
    assert not invocations
    matches[0] = item
    result, _ = uia.click_control(window, "Send", Event(), approved=proof)
    assert result == {"requested": True, "label": "Send"} and invocations == [1]
    matches.append(item)
    assert uia.click_control(window, "Send", Event())[0] == {"error": "control_name_ambiguous"}
    assert invocations == [1]


def test_real_pointer_requires_the_inspected_element_at_the_hit_point(monkeypatch):
    import win32api

    from poppy.core import screen_assistant

    window = (10, 20)
    hit_identity = [(42,)]
    sent = []

    @contextmanager
    def automation(*_):
        yield "client", None

    @contextmanager
    def element_at_point(client, slot, point):
        assert client == "client" and slot == 7 and (point[1].x, point[1].y) == (40, 30)
        yield "hit"

    monkeypatch.setattr(uia, "_windows_com_interface", automation)
    monkeypatch.setattr(uia, "foreground_window", lambda: window)
    monkeypatch.setattr(uia.native, "_uia_object", element_at_point)
    monkeypatch.setattr(uia.native, "_uia_method", lambda *args: lambda *_: 0)
    monkeypatch.setattr(uia.native, "_element_runtime_id", lambda element: (42,) if element == "control" else hit_identity[0])
    monkeypatch.setattr(screen_assistant, "pointer_window", lambda *_: (10, 99, 20))
    monkeypatch.setattr(screen_assistant, "send_pointer_action",
                        lambda *args, **kwargs: sent.append((args, kwargs)) or True)
    item = {"bounds": [20, 10, 60, 50]}
    assert uia._point_at_control(window, "control", item, "click", Event())
    assert sent == [(("click", 40, 30), {"expected_window": (10, 99, 20)})]
    monkeypatch.setattr(win32api, "GetCursorPos", lambda: (40, 30))
    assert uia._point_at_control(window, "control", item, "move", Event())
    assert sent[-1] == (("move", 40, 30), {"expected_window": (10, 99, 20)})
    hit_identity[0] = (43,)
    assert not uia._point_at_control(window, "control", item, "click", Event())
    assert len(sent) == 2


@pytest.mark.parametrize(("direction", "destination"), [
    ("top-left", (-1920, -200)), ("top-right", (-1, -200)),
    ("bottom-left", (-1920, 879)), ("bottom-right", (-1, 879)),
])
def test_pointer_corner_moves_to_the_full_monitor_edge(monkeypatch, direction, destination):
    import win32api

    cursor = [(-960, 340)]
    monkeypatch.setattr(win32api, "GetCursorPos", lambda: cursor[-1])
    monkeypatch.setattr(win32api, "MonitorFromPoint", lambda *_: 1)
    monkeypatch.setattr(win32api, "GetMonitorInfo", lambda _: {"Monitor": (-1920, -200, 0, 880)})
    monkeypatch.setattr(win32api, "GetAsyncKeyState", lambda _: 0)
    monkeypatch.setattr(win32api, "SetCursorPos", cursor.append)
    assert desktop.move_pointer(direction, Event())["verified"]
    assert cursor == [(-960, 340), destination]
    monkeypatch.setattr(win32api, "GetAsyncKeyState", lambda button: -32768 if button == 1 else 0)
    assert desktop.move_pointer(direction, Event())["error"] == "pointer_unavailable"
    assert len(cursor) == 2


def test_rapid_reopen_keeps_workers_alive_until_their_own_thread_deletes_them(audit_app, monkeypatch):
    monkeypatch.setattr(live.LiveConversation, "_connect", lambda self: None)
    parent = QWidget()
    controller = LiveAssistant(parent, lambda _: None)
    config = {}
    loop = QEventLoop()
    workers = []

    controller.start("example", config, "")
    workers.append(controller._worker)
    assert controller._worker._google_search
    controller._search_limited()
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
    assert not workers[1]._google_search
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


def test_named_tools_require_matching_live_requests_and_confirm_recycling():
    options = {"prior_urls": set(), "prior_file": None}
    for name, args, speech in [
        ("close_window", {"name": "Notepad"}, "Close the Notepad"),
        ("move_pointer", {"direction": "center"}, "Move the cursor to the centre"),
        ("open_app", {"app": "Discord"}, "Open Discord and write hi"),
        ("insert_text", {"text": "Hi"}, "Open Discord and write hi"),
        ("insert_text", {"text": "Hi"}, "Write hi"),
        ("revise_text", {"expected": "@sentence", "text": ""}, "Delete this sentence"),
        ("prepare_recycle", {"name": "dummy.txt", "folder": "downloads"}, "Delete dummy dot txt from Downloads"),
        ("confirm_recycle", {}, "Confirm recycle"),
    ]:
        assert tools.arguments(name, args, False) == args
        assert tools.local_permission(name, args, speech, **options)
        assert not tools.local_permission(name, args, "What is the weather?", **options)
    assert not tools.local_permission("confirm_recycle", {}, "Yes, close Notepad", **options)
    assert not tools.local_permission("revise_text", {"expected": "@sentence", "text": ""},
                                      "Delete the file from Downloads", **options)


def test_screen_and_audio_scope_match_the_spoken_request():
    options = {"prior_urls": set(), "prior_file": None}

    def allowed(tool, speech, **args):
        return tools.local_permission(tool, args, speech, **options)

    assert allowed("look_at_screen", "Can you see my screen?", target="window")
    assert allowed("look_at_screen", "Look at my entire display", target="display")
    assert not allowed("look_at_screen", "Look at my screen", target="display")
    assert not allowed("look_at_screen", "Look at my entire active window", target="display")
    assert not allowed("look_at_screen", "What size is my screen?", target="window")
    assert not allowed("look_at_screen", "Type 'look at my screen'", target="window")
    assert not allowed("look_at_screen", "Look at my screen time", target="window")
    assert allowed("system_volume", "Set the master volume to thirty-five percent.", operation="set", level="35")
    assert allowed("system_volume", "Mute Chrome.", operation="mute", app="Chrome")
    assert allowed("system_volume", "Set Spotify volume to 27 percent.", operation="set", level="27", app="Spotify")
    assert not allowed("system_volume", "Mute Chrome.", operation="mute")
    assert not allowed("system_volume", "Set Spotify volume to 27 percent.", operation="set", level="27")
    assert not allowed("system_volume", "Lower the volume by 10%.", operation="set", level="10")
    assert not allowed("system_volume", "Set the volume to 1.5%.", operation="set", level="1")
    assert not allowed("system_volume", "Set the volume to 25%.", operation="set", level="100")
    assert allowed("system_brightness", "Lower screen brightness to fifty percent.", level="50")
    assert allowed("media_playback", "Next track on Spotify", operation="next", source="Spotify")
    assert not allowed("media_playback", "What is the next track?", operation="next")
    assert allowed("scroll_window", "Scroll a bit more", direction="same")
    assert not allowed("scroll_window", "Scroll up again", direction="same")


def test_application_audio_binds_existing_sessions_to_a_single_output(monkeypatch):
    music = AppVolume("Spotify", "", ("music-a", "music-b"), 100, False, False)
    browser = AppVolume("Chrome", "", ("browser",), 50, False, False)
    after = AppVolume("Spotify", "", music.sessions, 30, False, False)
    snapshots = iter([("speakers", [music, browser]), ("speakers", [after, browser])])
    monkeypatch.setattr(app_mixer, "read_app_volumes", lambda: next(snapshots))
    output = []
    monkeypatch.setattr(app_mixer, "set_app_volume", lambda endpoint, sessions, **kwargs:
                        output.append((endpoint, sessions, kwargs)))
    result = app_mixer.apply_app_volume("Spotify", "set", 30, Event())
    assert output == [("speakers", music.sessions, {"level": 30, "muted": None})]
    assert result["verified"] and result["percent"] == 30
    monkeypatch.setattr(app_mixer, "read_app_volumes", lambda: ("speakers", [music, music]))
    assert app_mixer.apply_app_volume("Spotify", "mute", None, Event()) == {"error": "ambiguous_app_audio"}


def test_unfocused_duplicate_app_returns_window_choices(monkeypatch):
    monkeypatch.setattr(desktop, "shell_app", lambda _: {"name": "Notepad", "cmd": "notepad"})
    monkeypatch.setattr(desktop, "foreground_window", lambda: (7, 9))
    monkeypatch.setattr(desktop, "_app_windows", lambda _: [((1, 2), "Draft 1"), ((3, 4), "Draft 2")])
    monkeypatch.setattr(desktop, "launch_app", lambda _: pytest.fail("must not launch a duplicate"))
    result, window = desktop.open_registered_app("Notepad", Event())
    assert result == {"error": "ambiguous_window", "windows": ["Draft 1", "Draft 2"]} and window is None
    assert desktop.close_window("active", Event(), foreground=(1, 2)) == {"error": "window_changed"}


def test_recycle_preparation_binds_an_exact_regular_file(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "personal_folder", lambda _: tmp_path)
    path = tmp_path / "dummy.txt"
    path.write_text("safe fixture", encoding="utf-8")
    result, target = desktop.prepare_recycle("dummy.txt", "Downloads")
    assert result["confirmation_required"] and target.path == path and path.exists()
    assert desktop.prepare_recycle("*.txt", "Downloads")[1] is None
    assert desktop.prepare_recycle("../dummy.txt", "Downloads")[1] is None
    path.write_text("updated fixture", encoding="utf-8")
    assert desktop.recycle_file(target, Event())["error"] == "file_changed_or_cancelled"
    assert path.exists()


def test_sentence_span_uses_selection_or_caret_and_keeps_adjacent_sentences():
    text = "Keep the first. Remove the middle. Keep the last."
    target = (1, 2)
    editor = desktop.Editor(target, (1, 3), "Test", text, (23, 23))
    begin, end, replacement, *_ = desktop._change_span(editor, "revise_text", "", "@sentence", None)
    assert desktop._slice_text(text, begin, end) == "Remove the middle."
    assert replacement == ""
    assert desktop._change_span(editor, "revise_text", "", "@selection", None)["error"] == "select_the_text_to_revise"

def test_discord_write_targets_the_composer_and_verifies_the_draft(monkeypatch):
    window = (10, 20)
    composer = (10, 30, (7, 4))
    state = [desktop.Editor((10, 30, (7, 3)), window, "Discord", "", (0, 0))]
    typed = []
    monkeypatch.setattr(desktop, "foreground_window", lambda: window)
    monkeypatch.setattr(desktop, "_focused_editor", lambda: state[0])
    monkeypatch.setattr(desktop.live_accessibility, "discord_window", lambda _: True)
    monkeypatch.setattr(desktop.live_accessibility, "is_discord_composer", lambda target: target == composer)

    def focus(window, cancel):
        state[0] = desktop.Editor(composer, window, "Discord", "", (0, 0))
        return True

    def write(text, expected, *, limit):
        assert expected == composer
        assert len(text) <= limit
        typed.append(text)
        state[0] = desktop.Editor(composer, window, "Discord", text, (len(text), len(text)))
        return True

    monkeypatch.setattr(desktop.live_accessibility, "focus_discord_composer", focus)
    monkeypatch.setattr(desktop, "type_in_field", write)
    result, last = desktop.write_editor("insert_text", "hi", None, composer[:2], None, None, Event())
    assert typed == ["hi"] and result["verified"] and last.document.target == composer
    draft = "Longer draft. " * 50
    state[0] = desktop.Editor(composer, window, "Discord", "", (0, 0))
    result, _ = desktop.write_editor("insert_text", draft, None, composer[:2], None, None, Event())
    assert result["verified"] and typed[-1] == draft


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
    controller._seen, controller._performed = {}, set()
    controller._pending_urls = {}
    controller._research = None
    controller._action_at = 0
    controller._call_count = 0
    controller._file = controller._focus = controller._foreground = controller._window = controller._edit = None
    return parent, controller


def test_live_plan_runs_in_order_and_stops_at_unverified_target(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    proposals, actions, responses = [], [], []
    monkeypatch.setattr(controller._plan_review, "start", lambda _, speech, steps: proposals.append((speech, steps)))
    monkeypatch.setattr(live_assistant, "Thread", lambda target, **_: SimpleNamespace(start=target))
    controller.send_response.connect(responses.append)
    outcomes = [
        ({"verified": True}, (11, 21)),
        ({"verified": True}, None),
        ({"verified": True}, None),
        ({"requested": True, "verified": False}, None),
    ]

    def run(call, foreground, focus, window, *_args, **_kwargs):
        actions.append((call.name, window))
        return outcomes.pop(0)

    monkeypatch.setattr(controller, "_run_tool", run)
    speech = "Open Notepad, write hello, then make another new tab."
    steps = [
        {"tool": "open_app", "args": {"app": "Notepad"}},
        {"tool": "insert_text", "args": {"text": "hello"}},
        {"tool": "tab_action", "args": {"operation": "new", "app": "Notepad"}},
    ]
    for identifier in ("first", "second"):
        controller._caption("You", speech)
        controller._calls([{"id": identifier, "name": "plan_actions", "args": {"steps": steps}}])
        assert not controller._plan
        clock[0] += .25
        controller._advance()
        assert proposals[-1] == (speech, steps)
        controller._plan_review.finished.emit(True, "")
        event_loop = QEventLoop()
        QTimer.singleShot(15, event_loop, event_loop.quit)
        event_loop.exec()
        controller._new_turn = True
    assert actions == [
        ("open_app", None), ("insert_text", (11, 21)), ("tab_action", (11, 21)), ("open_app", None),
    ]
    assert [step["tool"] for step in responses[0]["response"]["steps"]] == [step["tool"] for step in steps]
    assert responses[1]["response"]["error"] == "destination_not_verified"
    assert responses[1]["response"]["steps_remaining"] == 2
    controller.hang_up()
    parent.close()


def test_live_plan_cancels_review_and_does_not_use_a_stale_approval(audit_app, monkeypatch):
    parent, controller = _controller()
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: None)
    dispatched = []
    monkeypatch.setattr(controller, "_dispatch", dispatched.append)
    controller._caption("You", "Open YouTube.")
    controller._calls([{"id": "plan", "name": "plan_actions", "args": {
        "steps": [{"tool": "open_page", "args": {"url": "https://youtube.com/"}}],
    }}])
    clock[0] += .25
    controller._advance()
    assert controller._plan and not dispatched
    controller._voice_activity(True)
    controller._plan_review.finished.emit(True, "")
    assert controller._plan is None and not dispatched
    controller.hang_up()
    parent.close()


def test_live_plan_can_discover_a_control_then_act_without_a_new_voice_turn(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: None)
    responses, actions = [], []
    controller.send_response.connect(responses.append)

    def dispatch(call):
        actions.append(call.name)
        controller._result(call, {"controls": [{"label": "Preferences"}]} if call.name == "read_window"
                           else {"requested": True})

    monkeypatch.setattr(controller, "_dispatch", dispatch)
    controller._caption("You", "Find the button that opens settings and click it.")
    clock[0] += .25

    def submit(identifier, tool, **args):
        controller._calls([{"id": identifier, "name": "plan_actions", "args": {
            "steps": [{"tool": tool, "args": args}],
        }}])
        controller._plan_review.finished.emit(True, "")
        event_loop = QEventLoop()
        QTimer.singleShot(15, event_loop, event_loop.quit)
        event_loop.exec()

    submit("inspect", "read_window", detail="controls")
    assert responses[-1]["response"]["may_continue"]
    submit("act", "act_in_app", label="Preferences")
    assert actions == ["read_window", "act_in_app"]
    assert not responses[-1]["response"].get("may_continue")
    submit("repeat", "act_in_app", label="Preferences")
    assert actions == ["read_window", "act_in_app"]
    assert responses[-1]["response"]["error"] == "one_plan_per_request"
    controller.hang_up()
    parent.close()


def test_live_plan_corrects_a_corner_nudge_but_never_substitutes_it_for_the_close_button(audit_app, monkeypatch):
    parent, controller = _controller()
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: None)
    responses, movements = [], []
    controller.send_response.connect(responses.append)

    def dispatch(call):
        movements.append(call.args["direction"])
        controller._result(call, {"verified": True})

    monkeypatch.setattr(controller, "_dispatch", dispatch)
    steps = [{"tool": "move_pointer", "args": {"direction": "right"}}]
    for identifier, speech in (
        ("corner", "Move this cursor to the top right corner of the screen."),
        ("control", "Move this cursor to the top right corner of the screen, like at the cross icon in other Codex app."),
    ):
        controller._caption("You", speech)
        clock[0] += .25
        controller._calls([{"id": identifier, "name": "plan_actions", "args": {"steps": steps}}])
        controller._plan_review.finished.emit(True, "")
        event_loop = QEventLoop()
        QTimer.singleShot(15, event_loop, event_loop.quit)
        event_loop.exec()
        controller._new_turn = True

    assert movements == ["top-right"]
    assert responses[0]["response"]["steps"] == [{"tool": "move_pointer", "verified": True}]
    assert responses[1]["response"]["error"] == "plan_does_not_match_request"
    controller.hang_up()
    parent.close()


def test_plan_validates_scopes_and_never_includes_a_final_confirmation():
    def plan(tool, **args):
        return {"steps": [{"tool": tool, "args": args}]}

    assert tools.plan_steps(plan("act_in_app", label="Search", operation="focus"), False, True)
    assert not tools.plan_steps(plan("act_in_app", label="Search", operation="focus"), False, False)
    assert not tools.plan_steps(plan("press_enter", operation="confirm"), False, True)
    assert not tools.plan_steps(plan("confirm_recycle"), False, True)
    assert tools.plan_steps(plan("act_in_app", label="Settings", operation="pointer_click"), False, True)
    assert not tools.plan_steps(plan("act_in_app", label="Settings", operation="pointer_click", x="7"), False, True)
    assert not tools.plan_steps(plan("focus_timer", operation="deleteLater"), False, True)
    assert not tools.plan_steps(plan("open_page", url="file:///C:/"), False, True)
    assert not tools.plan_steps(plan("system_volume", operation="adjust", level="-21"), False, True)
    assert tools.plan_steps(plan("system_volume", operation="set", level=40), False, True)["steps"][0]["args"]["level"] == "40"
    assert tools.confirmation("Yeah, send it.", "press_enter")
    assert not tools.confirmation("Yeah, send it.", "confirm_recycle")
    assert not tools.confirmation("No, don't send it.", "press_enter")


def test_live_continues_after_navigation_and_stops_if_focus_changes(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    window = (10, 20)
    controller._foreground = window
    focused = [window]
    monkeypatch.setattr(live_assistant, "foreground_window", lambda: focused[0])
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    reviewed, answers, actions = [], [], []
    monkeypatch.setattr(controller._plan_review, "start", lambda *a, **kw: reviewed.append(kw))
    controller.send_response.connect(answers.append)
    screens = iter(("Settings", "Voice & Video"))

    def dispatch(call):
        actions.append(call.name)
        if call.name == "open_app":
            controller._window = window
            controller._verified_target = call.args
        current = ({"controls": [{"label": next(screens), "enabled": True}]} if call.name == "read_window"
                   else {"requested": True} if call.name == "act_in_app" else {"verified": True})
        controller._result(call, current)

    monkeypatch.setattr(controller, "_dispatch", dispatch)
    controller._caption("You", "Open Discord settings and go to Voice & Video.")
    clock[0] += .25
    observe = {"tool": "read_window", "args": {"detail": "controls"}}

    def submit(identifier, steps, *, approve=True):
        controller._calls([{"id": identifier, "name": "plan_actions", "args": {"steps": steps}}])
        if approve:
            controller._plan_review.finished.emit(True, "")
            event_loop = QEventLoop()
            QTimer.singleShot(320, event_loop, event_loop.quit)
            event_loop.exec()

    submit("open", [{"tool": "open_app", "args": {"app": "Discord"}}])
    assert answers[-1]["response"]["may_continue"]
    submit("inspect", [observe])
    assert answers[-1]["response"]["may_continue"]
    submit("settings", [{"tool": "act_in_app", "args": {"label": "Settings"}}])
    assert reviewed[-1]["verified_target"] == {"app": "Discord"}
    assert answers[-1]["response"]["may_continue"] and len(actions) == 3
    assert answers[-1]["response"]["next_step_if_needed"] == observe
    submit("updated-controls", [observe])
    assert answers[-1]["response"]["may_continue"] and len(actions) == 4
    focused[0] = (30, 40)
    submit("voice-video", [{"tool": "act_in_app", "args": {"label": "Voice & Video"}}], approve=False)
    assert answers[-1]["response"]["error"] == "continuation_window_changed"
    assert len(actions) == 4
    controller.hang_up()
    parent.close()


def test_screen_tool_captures_once_and_attaches_image_to_its_response(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._foreground = (10, 20)
    controller._caption("You", "Look at my screen")
    image = QImage(640, 320, QImage.Format.Format_RGB32)
    image.fill(0xFF102040)
    captured = []
    monkeypatch.setattr(live_assistant, "visible_window_snapshot",
                        lambda window, **kwargs: captured.append((window, kwargs["display"])) or image)
    worker = live.LiveConversation("test", [])
    worker._ready = True
    sent = []
    monkeypatch.setattr(worker, "_send", sent.append)
    controller.send_image_response.connect(worker.respond_with_image)
    call = {"id": "photo", "name": "look_at_screen", "args": {"target": "window"}}
    controller._calls([call, {**call, "id": "duplicate"}])
    event_loop = QEventLoop()
    QTimer.singleShot(150, event_loop, event_loop.quit)
    event_loop.exec()
    assert captured == [((10, 20), False)]
    [message] = sent
    [response] = message["toolResponse"]["functionResponses"]
    payload = response["parts"][0]["inlineData"]
    assert response["id"] == "photo" and response["response"]["image"] == {"$ref": payload["displayName"]}
    assert QImage.fromData(base64.b64decode(payload["data"])).size() == image.size()

    controller._new_turn = True
    controller._caption("You", "Look at my screen")
    controller._calls([{**call, "id": "cancelled"}])
    controller._cancel_ids(["cancelled"])
    QTimer.singleShot(150, event_loop, event_loop.quit)
    event_loop.exec()
    assert len(captured) == len(sent) == 1
    controller.hang_up()
    parent.close()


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


def test_provider_turn_complete_does_not_erase_late_command_words(audit_app, monkeypatch):
    parent, controller = _controller()
    dispatched = []
    monkeypatch.setattr(controller, "_dispatch", dispatched.append)
    controller._voice_activity(True)
    controller._caption("You", "Hey Poppy, can you open up Notepad")
    controller._voice_activity(False)
    controller._calls([{"id": "open", "name": "open_app", "args": {"app": "Notepad"}}])
    controller._turn_complete()
    controller._caption("You", "and then make a new tab for me?")
    controller._calls([{"id": "tab", "name": "tab_action", "args": {"app": "Notepad", "operation": "new"}}])
    assert [call.name for call in dispatched] == ["open_app", "tab_action"]
    controller._voice_activity(True)
    controller._caption("You", "What's the weather?")
    assert "notepad" not in controller._speech.casefold()
    controller.hang_up()
    parent.close()


def test_permission_failure_is_visible_and_repeated_call_fails_immediately(audit_app, monkeypatch):
    parent, controller = _controller()
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    responses = []
    controller.send_response.connect(responses.append)
    controller._caption("You", "How do I open Notepad?")
    request = {"id": "blocked", "name": "open_app", "args": {"app": "Notepad"}}
    controller._calls([request])
    assert not responses
    clock[0] += 3.1
    controller._advance()
    assert responses[-1]["response"] == {"error": "voice_request_did_not_match_tool", "do_not_retry": True}
    controller._status("Speaking")
    assert controller._bubble.status.text() == "I couldn’t verify that action from what I heard"
    controller._calls([{**request, "id": "retry"}])
    assert responses[-1]["response"] == {"error": "already_rejected_in_this_turn", "do_not_retry": True}
    controller._voice_activity(True)
    assert not controller._feedback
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


def test_timeout_releases_waiting_request_without_reusing_the_busy_worker(audit_app, monkeypatch):
    parent, controller = _controller()
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    replies = []
    controller.send_response.connect(replies.append)
    busy = Call("running", "read_window", {}, Event(), 101)
    waiting = Call("waiting", "move_pointer", {"direction": "right"}, Event(), 102)
    controller._jobs[busy.id] = busy
    controller._waiting[waiting.id] = waiting
    clock[0] = 103
    controller._advance()
    assert [reply["response"]["error"] for reply in replies] == ["tool_timed_out", "previous_action_busy"]
    assert not controller._waiting and busy.cancelled.is_set()
    stale = Call(busy.id, busy.name, {}, Event(), 102)
    controller._complete(stale, {"verified": True}, None)
    assert controller._jobs[busy.id] is busy
    controller._complete(busy, {"verified": True}, None)
    assert not controller._jobs and len(replies) == 2
    controller.hang_up()
    parent.close()


def test_live_continues_after_the_recent_call_cache_fills(audit_app, monkeypatch):
    parent, controller = _controller()
    monkeypatch.setattr(live_assistant, "_RECENT_CALLS", 2)
    seen = []
    monkeypatch.setattr(controller, "_result", lambda call, result: seen.append(call.id))
    controller._calls([{"id": call_id, "name": "unknown"} for call_id in ("one", "two", "three", "three")])
    assert controller.active and seen == ["one", "two", "three"]
    assert list(controller._seen) == ["two", "three"]
    controller.hang_up()
    parent.close()


def test_recycle_confirmation_is_consumed_once(audit_app, monkeypatch):
    from poppy.ui import live_assistant as ui

    parent, controller = _controller()
    responses, executed = [], []
    controller.send_response.connect(responses.append)
    controller._pending_recycle = "exact fixture", time.monotonic() + 30
    controller._caption("You", "Confirm recycle")
    monkeypatch.setattr(ui, "Thread", lambda target, **_: SimpleNamespace(start=target))

    def run(*args, **kwargs):
        executed.append(args[-1])
        return {"verified": True}, None

    monkeypatch.setattr(controller, "_run_tool", run)
    controller._calls([{"id": "1", "name": "confirm_recycle", "args": {}}])
    controller._dispatch(Call("2", "confirm_recycle", {}, Event(), time.monotonic() + 1))
    assert executed == ["exact fixture"]
    assert responses[-1]["response"]["error"] == "no_pending_file_to_recycle"
    controller.hang_up()
    parent.close()


def test_click_confirmation_is_consumed_once(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    controller._foreground = (10, 20)
    proof = (controller._foreground, "Send", "button", (2, 4, 10, 20))
    controller._pending_click = proof, time.monotonic() + 10
    responses, clicked = [], []
    controller.send_response.connect(responses.append)
    controller._caption("You", "Confirm click")
    monkeypatch.setattr(live_assistant, "Thread", lambda target, **_: SimpleNamespace(start=target))

    def click(window, label, cancel, *, approved):
        clicked.append((window, label, approved))
        return {"requested": True, "label": label}, None

    monkeypatch.setattr(uia, "click_control", click)
    controller._calls([{"id": "confirm", "name": "confirm_click", "args": {}}])
    controller._dispatch(Call("replay", "confirm_click", {}, Event(), time.monotonic() + 1))
    assert clicked == [(controller._foreground, "Send", proof)]
    assert responses[-1]["response"] == {"error": "no_pending_control"}
    controller.hang_up()
    parent.close()


def test_enter_requires_an_explicit_preparation_and_a_separate_confirmation():
    options = {"prior_urls": set(), "prior_file": None}
    assert "press_enter" not in {item["name"] for item in tools.declarations(False)}
    assert "press_enter" in {item["name"] for item in tools.declarations(False, app_control=True)}
    assert tools.local_permission("press_enter", {"operation": "prepare"}, "Write hello and hit Enter.", **options)
    assert tools.local_permission("press_enter", {"operation": "prepare"}, "Send the message.", **options)
    assert tools.local_permission("press_enter", {"operation": "confirm"}, "Confirm Enter.", **options)
    for speech in ("Write hello", "Write hello and press Enter", "Write confirm enter", "Yes"):
        assert not tools.local_permission("press_enter", {"operation": "confirm"}, speech, **options)
    assert not tools.local_permission("press_enter", {"operation": "prepare"}, "How do I press Enter?", **options)


def test_enter_confirmation_targets_the_exact_verified_draft(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    draft = desktop.Editor((10, 11), (10, 20), "Messenger", "hello", (5, 5))
    edit = desktop.Edit(draft, 0, "", "hello", 0, "hello")
    responses, sent = [], []
    controller.send_response.connect(responses.append)
    controller._edit = edit
    controller._enter_until = time.monotonic() + 30
    monkeypatch.setattr(live_assistant, "Thread", lambda target, **_: SimpleNamespace(start=target))
    monkeypatch.setattr(desktop.psutil, "Process", lambda _: SimpleNamespace(name=lambda: "Messenger.exe"))
    monkeypatch.setattr(desktop, "_focused_editor", lambda: draft)
    monkeypatch.setattr(desktop, "_send_key", lambda *args, **kwargs:
                        sent.append((args[0], args[1], kwargs["focus"])) or {"requested": True})

    def request(identifier, phrase, operation):
        controller._new_turn = True
        controller._caption("You", phrase)
        controller._calls([{"id": identifier, "name": "press_enter", "args": {"operation": operation}}])

    request("prepare", "Press Enter", "prepare")
    assert responses[-1]["response"]["confirmation_required"] and not sent
    request("confirm", "Yes, send it.", "confirm")
    assert sent == [(draft.window, desktop.win32con.VK_RETURN, draft.target)]
    request("repeat", "Confirm Enter", "confirm")
    assert len(sent) == 1 and responses[-1]["response"]["error"] == "no_pending_enter"

    moved = desktop.Editor(draft.target, draft.window, draft.title, draft.text, (4, 4))
    monkeypatch.setattr(desktop, "_focused_editor", lambda: moved)
    assert desktop.enter_after_edit(edit, Event(), confirmed=True)[0] == {"requested": True}
    changed = desktop.Editor(draft.target, draft.window, draft.title, "another message", (4, 4))
    monkeypatch.setattr(desktop, "_focused_editor", lambda: changed)
    assert desktop.enter_after_edit(edit, Event(), confirmed=True)[0] == {"error": "draft_or_focus_changed"}
    assert len(sent) == 2
    controller.hang_up()
    parent.close()


def test_enter_follow_up_executes_once_without_reviewing_an_existing_draft(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    draft = desktop.Editor((10, 11), (10, 20), "Discord", "hello", (5, 5))
    controller._edit = desktop.Edit(draft, 0, "", "hello", 0, "hello")
    controller._draft_utterance_at = 99.0
    controller._enter_until = 125.0
    responses, sent = [], []
    controller.send_response.connect(responses.append)
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: pytest.fail("The explicit follow-up needs no review"))
    monkeypatch.setattr(live_assistant, "Thread", lambda target, **_: SimpleNamespace(start=target))

    def enter(edit, cancel, *, confirmed):
        assert confirmed and edit.document == draft
        sent.append(edit)
        return {"requested": True}, None

    monkeypatch.setattr(desktop, "enter_after_edit", enter)
    step = {"tool": "press_enter", "args": {"operation": "prepare"}}
    controller._caption("You", "Could you press Enter for me?")
    controller._calls([{"id": "enter", "name": "plan_actions", "args": {"steps": [step]}}])
    assert not sent
    clock[0] += .25
    controller._advance()
    event_loop = QEventLoop()
    QTimer.singleShot(25, event_loop, event_loop.quit)
    event_loop.exec()
    assert len(sent) == 1 and controller._enter_until == 0.0
    assert responses[-1]["response"]["steps"] == [{"tool": "press_enter", "requested": True}]
    assert not tools.explicit_draft_submit("Write hello and press Enter")
    assert not tools.explicit_draft_submit("Don't press Enter")
    controller.hang_up()
    parent.close()


def test_existing_text_can_be_targeted_without_a_prior_poppy_edit():
    text = "Keep this. OLD   NOTE. Leave the rest."
    doc = desktop.Editor((10, 11), (10, 20), "Notepad", text, (14, 14))
    assert desktop._change_span(doc, "revise_text", "", "@here", None)[:2] == (11, 22)
    assert desktop._change_span(doc, "revise_text", "", "old note", None)[:2] == (11, 21)
    assert desktop._change_span(doc, "revise_text", "", "@document", None)[:2] == (0, len(text))
    selected = desktop.Editor(doc.target, doc.window, doc.title, doc.text, (0, 9))
    assert desktop._change_span(selected, "revise_text", "", "@here", None)[:2] == (0, 9)
    assert desktop._change_span(doc, "revise_text", "", "unrelated words", None) == {"error": "text_not_found"}


def test_instruction_question_cannot_authorize_deleting_text(audit_app, monkeypatch):
    parent, controller = _controller()
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: pytest.fail("Advice requests must not be dispatched"))
    responses = []
    controller.send_response.connect(responses.append)
    controller._caption("You", "Poppy, how do I delete this sentence?")
    controller._calls([{"id": "advice", "name": "plan_actions", "args": {
        "steps": [{"tool": "revise_text", "args": {"expected": "@here", "text": ""}}],
    }}])
    clock[0] += .25
    controller._advance()
    assert responses[-1]["response"]["error"] == "plan_does_not_match_request"
    assert controller._plan is None
    controller.hang_up()
    parent.close()


def test_idle_live_bubble_hides_without_hanging_up(audit_app):
    parent, controller = _controller()
    controller._bubble.present()
    controller._status("Listening")
    assert controller._idle_bubble.isActive()
    assert controller._idle_bubble.interval() == 6000
    controller._park_idle_bubble()
    assert controller.active and not controller._bubble.isVisible()
    assert not controller._bubble._following.isActive()
    controller._speech_started()
    assert controller._bubble.isVisible()
    controller.hang_up()
    parent.close()


def test_live_companion_restores_a_saved_corner(audit_app):
    parent, controller = _controller()
    assert controller._bubble._set_avatar_corner("bottom-right")
    restored = LiveBubble(controller, parent)
    bounds = QRect(-1000, 0, 1000, 600)
    first, _ = restored._pointer_target(QPoint(-930, 60), bounds)
    second, _ = restored._pointer_target(QPoint(-510, 300), bounds)
    assert first == second == QPoint(bounds.right() + 1 - restored.width(), bounds.bottom() + 1 - restored.height())
    assert restored._set_avatar_corner(None)
    assert LiveBubble(controller, parent)._pin_corner is None
    controller.hang_up()
    parent.close()


def test_shortcut_releases_only_keys_windows_accepted(monkeypatch):
    window = (10, 20)
    sent = []

    def send(count, events, _):
        sent.append([(event.data.key.key, event.data.key.flags) for event in events])
        return 1 if len(sent) == 1 else count

    monkeypatch.setattr(desktop, "foreground_window", lambda: window)
    monkeypatch.setattr(desktop.native, "_focused_window", lambda: (10, 11))
    monkeypatch.setattr(desktop.native, "_user32", lambda: SimpleNamespace(GetAsyncKeyState=lambda _: 0, SendInput=send))
    assert desktop._send_key(window, ord("T"), Event(), modifiers=(0x11, 0x10))["do_not_retry"]
    assert sent[1] == [(0x11, 2)]
    cancel = Event()
    cancel.set()
    assert desktop._send_key(window, 0x0D, cancel) == {"error": "focus_changed"}
    assert len(sent) == 2


def test_new_tabs_bind_the_requested_application_and_check_tab_count(monkeypatch):
    options = {"prior_urls": set(), "prior_file": None}
    assert tools.local_permission("tab_action", {"operation": "new", "app": "Notepad"},
                                  "Open Notepad and then open a new tab", **options)
    assert tools.local_permission("tab_action", {"operation": "new", "app": "Chrome"},
                                  "Open a new tab in Google Chrome", **options)
    assert not tools.local_permission("tab_action", {"operation": "new"}, "Open a new tab in Notepad", **options)
    assert not tools.local_permission("tab_action", {"operation": "new"}, "How do I open a new tab?", **options)
    window = (10, 20)
    sent = []
    monkeypatch.setattr(desktop, "foreground_window", lambda: window)
    monkeypatch.setattr(desktop.psutil, "Process", lambda _: SimpleNamespace(name=lambda: "notepad.exe"))
    monkeypatch.setattr(desktop.win32gui, "GetWindowText", lambda _: "Notepad")
    monkeypatch.setattr(desktop, "browser_tabs", lambda *_, **__: ["Untitled"] if not sent else ["Untitled", "Untitled"])
    monkeypatch.setattr(desktop, "_send_key", lambda *args, **kwargs:
                        sent.append((args[0], args[1], kwargs["modifiers"])) or {"requested": True})
    assert desktop.tab_action(window, "close", "Chrome", Event())["error"] == "requested_app_not_focused"
    assert desktop.tab_action(window, "close", None, Event())["error"] == "cannot_verify_another_tab_is_open"
    assert desktop.tab_action(window, "new", "Notepad", Event())["verified"]
    assert sent == [(window, ord("T"), (desktop.win32con.VK_CONTROL,))]


def test_new_tab_can_focus_an_explicitly_named_browser(monkeypatch):
    original, browser = (10, 20), (30, 40)
    focus = [original]
    sent = []
    monkeypatch.setattr(desktop, "foreground_window", lambda: focus[0])
    monkeypatch.setattr(desktop.psutil, "Process", lambda pid: SimpleNamespace(
        name=lambda: "chrome.exe" if pid == browser[1] else "notepad.exe"))
    monkeypatch.setattr(desktop.win32gui, "GetWindowText", lambda _: "Chrome")
    monkeypatch.setattr(desktop, "browser_tabs", lambda *_, **__: ["Home"] if not sent else ["Home", "New tab"])

    def activate(name, cancel):
        assert name == "Google Chrome"
        focus[0] = browser
        return {"verified": True}, browser

    monkeypatch.setattr(desktop, "open_registered_app", activate)
    monkeypatch.setattr(desktop, "_send_key", lambda window, *_, **__: sent.append(window) or {"requested": True})
    assert desktop.tab_action(original, "new", "Google Chrome", Event())["verified"]
    assert sent == [browser]


def test_notepad_launch_uses_windows_binary_without_scanning_apps_folder(tmp_path, monkeypatch):
    system32 = tmp_path / "System32"
    system32.mkdir()
    executable = system32 / "notepad.exe"
    executable.touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(desktop, "shell_app", lambda _: pytest.fail("Notepad should use the Windows binary"))
    monkeypatch.setattr(desktop.AppLauncherIndexer, "get_installed_apps", lambda: [])
    candidates = iter([[], [((10, 20), "Notepad")], [((10, 20), "Notepad")]])
    focus = iter([(10, 99), (10, 99), (10, 99), (10, 20), (10, 20)])
    monkeypatch.setattr(desktop, "_app_windows", lambda _: next(candidates))
    monkeypatch.setattr(desktop, "foreground_window", lambda: next(focus))
    launched = []
    monkeypatch.setattr(desktop, "launch_app", launched.append)
    result, window = desktop.open_registered_app("Notepad", Event())
    assert launched == [str(executable)] and result["focused"] and window == (10, 20)


def test_only_unambiguous_opening_plans_can_skip_network_review():
    launch = {"tool": "open_app", "args": {"app": "Notepad"}}
    tab = {"tool": "tab_action", "args": {"operation": "new", "app": "Notepad"}}
    assert tools.locally_proven_plan("Could you open Notepad for me?", [launch])
    assert tools.locally_proven_plan("Open a new tab in Notepad", [tab])
    assert not tools.locally_proven_plan("Open Notepad then write hello", [launch])
    assert not tools.locally_proven_plan("How do I open Notepad?", [launch])
    assert not tools.locally_proven_plan("Open Notepad tomorrow", [launch])
    assert not tools.locally_proven_plan("Open Discord", [launch])
    assert not tools.locally_proven_plan("Open Notepad and then open a new tab", [launch, tab])
    edit = {"tool": "revise_text", "args": {"expected": "@sentence", "text": ""}}
    assert tools.locally_proven_plan("Could you delete this sentence?", [edit])
    assert not tools.locally_proven_plan("How do I delete this sentence?", [edit])
    assert not tools.locally_proven_plan("Delete it", [edit])


def test_reconnect_resets_retries_and_flushes_pending_tool_responses(audit_app, monkeypatch):
    worker = live.LiveConversation("example", [])
    worker._started = time.monotonic()
    worker._retries = 2
    worker._handle = "resume-handle"
    sent = []
    monkeypatch.setattr(worker, "_send", lambda payload: sent.append(payload) or True)
    monkeypatch.setattr(worker, "_open_mic", lambda: True)
    assert worker.respond({"id": "call-1", "name": "where_now", "response": {"title": "Docs"}})
    assert len(worker._pending_responses) == 1
    worker._event({"setupComplete": {}})
    assert worker._retries == 0
    assert worker._pending_responses == []
    assert sent == [{"toolResponse": {"functionResponses": [{"id": "call-1", "name": "where_now", "response": {"title": "Docs"}}]}}]
    worker.update_audio_devices(b"", None)


def test_local_permission_supports_adjust_pin_act_operations_and_quoted_negations():
    options = {"prior_urls": set(), "prior_file": None}
    specs = {entry["name"]: entry for entry in tools.declarations("", app_control=True)}
    assert specs["act_in_app"]["parameters"]["properties"]["operation"]["enum"] == [
        "click", "focus", "point", "pointer_click",
    ]
    assert tools.local_permission("system_volume", {"operation": "adjust", "level": "+5"},
                                  "Turn up the volume a little", **options)
    assert tools.local_permission("system_volume", {"operation": "adjust", "level": "-10"},
                                  "Lower Spotify volume by 10%", **options)
    assert not tools.local_permission("system_volume", {"operation": "set", "level": "10"},
                                      "Lower the volume by 10%", **options)
    assert tools.local_permission("pin_avatar", {"corner": "top-right"},
                                  "Pin Poppy avatar to top right corner", **options)
    assert tools.local_permission("act_in_app", {"label": "Search", "operation": "focus"},
                                  "Focus the Search box", **options)
    assert tools.local_permission("act_in_app", {"label": "Close", "operation": "point"},
                                  "Point at the Close button", **options)
    assert tools.local_permission("insert_text", {"text": "don't forget the charger"},
                                  "Write don't forget the charger", **options)
    assert not tools.local_permission("insert_text", {"text": "hello"}, "Don't write hello", **options)


def test_find_file_past_2000_entries_and_uia_editor_multiline(tmp_path, monkeypatch):
    from win32com.shell import shell

    (tmp_path / "0000_report.pdf").write_bytes(b"%PDF")
    for idx in range(2005):
        (tmp_path / f"filler_{idx:04d}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(shell, "SHGetKnownFolderPath", lambda *_: str(tmp_path))
    found = tools.find_file("downloads", "report", Event())
    assert found is not None and found.name == "0000_report.pdf"

    target = ("uia", 42, ("id",))
    state = {"text": ""}
    editor = desktop.Editor(target, (42, 99), "Notes", "", (0, 0))
    monkeypatch.setattr(desktop, "foreground_window", lambda: (42, 99))
    monkeypatch.setattr(desktop, "_focused_editor",
                        lambda: desktop.Editor(target, (42, 99), "Notes", state["text"],
                                               (len(state["text"]), len(state["text"]))))
    monkeypatch.setattr(desktop, "_replace_accessible",
                        lambda _ed, start, end, text, _before, _cancel:
                        state.__setitem__("text", state["text"][:start] + text + state["text"][end:]) or True)
    result, _ = desktop.write_editor("insert_text", "line 1\nline 2", None, target[:2], None, None, Event())
    assert result["verified"] and state["text"] == "line 1\nline 2"


def test_live_bubble_missing_screen_and_brightness_status_reset(audit_app, monkeypatch):
    parent, controller = _controller()
    bubble = controller._bubble
    bubble.present()
    monkeypatch.setattr(bubble, "screen", lambda: None)
    monkeypatch.setattr(live_assistant.QGuiApplication, "primaryScreen", lambda: None)
    bubble._resize_about_avatar(160)
    controller._display_status = "Adjusting brightness"
    call = live_assistant.Call("b1", "system_brightness", {"level": "50"}, Event(), time.monotonic() + 5)
    controller._result(call, {"verified": True, "percent": 50})
    assert controller._display_status == "Listening"
    controller.hang_up()
    parent.close()


def test_open_app_matches_uwp_window_and_fuzzy_uia_click(monkeypatch):
    monkeypatch.setattr(desktop, "current_desktop_windows", lambda: [(501, "WhatsApp"), (502, "Notepad")])
    monkeypatch.setattr(desktop.win32process, "GetWindowThreadProcessId",
                        lambda hwnd: (1, 9001 if hwnd == 501 else 9002))
    monkeypatch.setattr(desktop.psutil, "Process",
                        lambda pid: SimpleNamespace(name=lambda: "ApplicationFrameHost.exe" if pid == 9001 else "notepad.exe"))
    monkeypatch.setattr(desktop, "_activate", lambda window: window == (501, 9001))
    result, window = desktop.open_registered_app("WhatsApp", Event())
    assert result == {"verified": True, "focused": True, "app": "WhatsApp"} and window == (501, 9001)

    target = (12, 345)
    item = {"role": "button", "label": "Send message", "bounds": [5, 5, 60, 20], "enabled": True, "focused": False}
    invocations = []

    def walk(win, cancel, collect):
        complete = collect(ctypes.c_void_p(7), item)
        return complete, ""

    monkeypatch.setattr(uia, "_find_named_control", lambda *args: (True, ""))
    monkeypatch.setattr(uia, "_walk_window", walk)
    monkeypatch.setattr(uia, "foreground_window", lambda: target)
    monkeypatch.setattr(uia, "_control_details", lambda _: (item, False))
    monkeypatch.setattr(uia.native, "_uia_method",
                        lambda el, slot, *types: (lambda obj: invocations.append(obj.value) or 0) if slot == 3 else lambda _: 0)

    @contextmanager
    def invoke(element, *_):
        yield element

    monkeypatch.setattr(uia.native, "_uia_object", invoke)
    res, proof = uia.click_control(target, "Send", Event())
    assert res == {"confirmation_required": True, "label": "Send message"} and proof is not None
    res, _ = uia.click_control(target, "Send", Event(), approved=proof)
    assert res == {"requested": True, "label": "Send message"} and invocations == [7]


def test_click_visual_and_chat_unicode_typing_fallback(monkeypatch):
    from poppy.core import screen_assistant

    assert tools.arguments("click_visual", {"x": "500", "y": "250", "description": "John chat"}, False)
    assert tools.arguments("click_visual", {"x": "1200", "y": "250", "description": "John chat"}, False) is None
    assert tools.local_permission("click_visual", {"x": "500", "y": "250", "description": "John chat"},
                                  "Click John's chat", prior_urls=set(), prior_file=None)

    window = (30, 40)
    clicks = []
    monkeypatch.setattr(desktop, "foreground_window", lambda: window)
    monkeypatch.setattr(desktop.win32gui, "IsWindow", lambda hwnd: hwnd == 30)
    monkeypatch.setattr(desktop.win32gui, "GetWindowRect", lambda hwnd: (100, 200, 1100, 1200))
    monkeypatch.setattr(screen_assistant, "pointer_window", lambda px, py: (30, 99, 40))
    monkeypatch.setattr(screen_assistant, "send_pointer_action",
                        lambda kind, px, py, expected_window=None: clicks.append((kind, px, py)) or True)

    safe_res, safe_proof = desktop.click_visual_point(window, 500, 250, "John chat", Event())
    assert safe_res == {"requested": True, "label": "John chat"} and safe_proof is None
    assert clicks == [("click", 600, 450)]

    risky_res, risky_proof = desktop.click_visual_point(window, 900, 950, "Send button", Event())
    assert risky_res == {"confirmation_required": True, "label": "Send button"} and len(clicks) == 1
    confirmed_res, _ = desktop.click_visual_point(window, 900, 950, "Send button", Event(), approved=risky_proof)
    assert confirmed_res == {"requested": True, "label": "Send button"} and clicks[-1] == ("click", 1000, 1150)

    typed = []
    monkeypatch.setattr(desktop, "_focused_editor", lambda: None)
    monkeypatch.setattr(desktop, "_type_unicode_text", lambda win, text: typed.append((win, text)) or True)
    res, _ = desktop.write_editor("insert_text", "hey there", None, None, window, None, Event())
    assert res == {"verified": False, "typed": True, "operation": "insert_text", "characters": 9}
    assert typed == [(window, "hey there")]


def test_safe_shortcuts_double_right_clicks_and_agent_cli_confirmation(audit_app, monkeypatch):
    from poppy.core import screen_assistant

    assert tools.arguments("press_shortcut", {"keys": "Ctrl+K"}, False) == {"keys": "ctrl+k"}
    assert tools.arguments("press_shortcut", {"keys": "escape"}, False) == {"keys": "escape"}
    assert tools.arguments("press_shortcut", {"keys": "alt+f4"}, False) is None
    assert tools.arguments("press_shortcut", {"keys": "enter"}, False) is None
    assert tools.arguments("press_shortcut", {"keys": "win+r"}, False) is None

    window = (50, 60)
    clicks = []
    monkeypatch.setattr(desktop, "foreground_window", lambda: window)
    monkeypatch.setattr(desktop.win32gui, "IsWindow", lambda hwnd: hwnd == 50)
    monkeypatch.setattr(desktop.win32gui, "GetWindowRect", lambda hwnd: (0, 0, 1000, 1000))
    monkeypatch.setattr(screen_assistant, "pointer_window", lambda px, py: (50, 99, 60))
    monkeypatch.setattr(screen_assistant, "send_pointer_action",
                        lambda kind, px, py, expected_window=None: clicks.append(kind) or True)
    assert desktop.click_visual_point(window, 100, 200, "Item", Event(), button="double")[0]["requested"]
    assert desktop.click_visual_point(window, 100, 200, "Item", Event(), button="right")[0]["requested"]
    assert clicks == ["double_click", "right_click"]

    parent, controller = _controller()
    responses = []
    controller.send_response.connect(responses.append)
    monkeypatch.setattr(desktop, "detect_agent_cli", lambda: ("Gemini CLI", "C:/bin/gemini.cmd"))
    monkeypatch.setattr(desktop, "run_agent_task", lambda task, cancel: {"verified": True, "cli": "Gemini CLI", "output": f"Ran: {task}"})
    controller._caption("You", "Convert the images in Downloads to webp")
    controller._calls([{"id": "p1", "name": "prepare_agent_task", "args": {"task": "Convert PNGs in Downloads to WebP"}}])
    assert responses[-1]["response"]["confirmation_required"] is True
    assert controller._pending_agent is not None
    controller._new_turn = True
    controller._caption("You", "Yes run it")
    controller._calls([{"id": "c1", "name": "confirm_agent_task", "args": {}}])
    event_loop = QEventLoop()
    QTimer.singleShot(80, event_loop, event_loop.quit)
    event_loop.exec()
    assert responses[-1]["response"] == {"verified": True, "cli": "Gemini CLI", "output": "Ran: Convert PNGs in Downloads to WebP"}
    controller.hang_up()
    parent.close()


def test_self_healing_uia_fallback_and_recipe_memory(audit_app, monkeypatch):
    parent, controller = _controller()
    controller._app_control = True
    controller._foreground = (77, 88)
    clock = [100.0]
    monkeypatch.setattr(live_assistant.time, "monotonic", lambda: clock[0])
    image = QImage(320, 240, QImage.Format.Format_RGB32)
    image.fill(0xFF203040)
    monkeypatch.setattr(live_assistant, "visible_window_snapshot", lambda win, **kw: image)
    sent_images = []
    controller.send_image_response.connect(lambda jpeg, resp: sent_images.append((jpeg, resp)))
    monkeypatch.setattr(controller._plan_review, "start", lambda *_: None)

    controller._caption("You", "Click the Settings button")
    clock[0] += 0.25
    controller._calls([{"id": "plan-1", "name": "plan_actions", "args": {
        "steps": [{"tool": "act_in_app", "args": {"label": "Settings"}}],
    }}])
    controller._advance()
    plan = controller._plan
    call = live_assistant.Call("c1", "act_in_app", {"label": "Settings"}, Event(), clock[0] + 5)
    plan.current = call
    controller._result(call, {"error": "control_not_found"})
    assert len(sent_images) == 1
    assert sent_images[0][1]["response"]["may_continue"] is True
    assert "click_visual" in sent_images[0][1]["response"]["hint"]

    # Recipe save and replay
    controller._last_verified_steps = [{"tool": "where_now", "args": {}}]
    saved = controller._save_recipe_entry("work check", controller._last_verified_steps)
    assert saved == [{"tool": "where_now", "args": {}}]
    assert controller._load_recipes()["work check"]["steps"] == [{"tool": "where_now", "args": {}}]
    controller.hang_up()
    parent.close()
