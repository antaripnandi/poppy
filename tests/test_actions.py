from types import SimpleNamespace
import time
import wave
from io import BytesIO

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget
import pytest

from poppy.core import dictation_windows as native
from poppy.core.actions import Action, parse_action
from poppy.core.pomodoro import PomodoroManager
from poppy.ui import actions


@pytest.mark.parametrize(("command", "expected"), [
    ("মিউজিক খোলো।", Action("tab", "Music")),
    ("म्यूज़िक खोलो।", Action("tab", "Music")),
    ("Music ta kholo please.", Action("tab", "Music")),
    ("Timer ta pause koro.", Action("pause")),
    ("Note this, amar class kal noytay", Action("note", "amar class kal noytay")),
    ("Don't pause the timer", None),
    ("Open Music and pause the timer", None),
    ("Open Settings", None),
])
def test_action_parser(command, expected):
    assert parse_action(command, ["Home", "Music"]) == expected


@pytest.fixture
def command_panel(monkeypatch):
    window = QWidget()
    window._active_tab_names = ["Home", "Music"]
    window.dictation = SimpleNamespace(recording=False, last_text="previous dictation")
    window.pomodoro = PomodoroManager(parent=window)
    opened = []
    controller = actions.ActionController(window, opened.append)
    controller.configure({})
    controller.open()
    for name in ("focused_target", "copy_text", "paste_text"):
        monkeypatch.setattr(native, name, lambda *a, **k: pytest.fail("Actions reached the dictation delivery path"))
    yield controller, window, opened
    controller._session_hwnd = None
    controller._shortcut = False
    controller.close()
    window.close()


def test_typed_commands_and_single_use_confirmation(command_panel):
    controller, window, opened = command_panel
    assert not controller._panel.mic.isEnabled()
    controller._panel.command.setText("Open Music")
    controller._panel.command.returnPressed.emit()
    assert opened == ["Music"]

    controller.open()
    controller.submit("How much time is left?")
    assert "stopped" in controller._panel.status.text()
    controller.submit("Start the timer")
    assert not window.pomodoro.is_running
    controller.confirm()
    assert window.pomodoro.is_running
    controller.submit("Pause the timer")
    controller.confirm()
    controller.confirm()
    assert not window.pomodoro.is_running
    controller.submit("Resume the timer")
    assert controller._panel.confirm.text() == "Resume timer"


def test_draft_uses_edited_text_and_saves_once(command_panel):
    controller, window, _ = command_panel
    saved = []
    window._tear_off_sticky_note = lambda text: SimpleNamespace(save_note=lambda: saved.append(text) or True)
    controller.submit("Note this, amar class kal noytay", spoken=True)
    assert saved == []
    controller._panel.draft.setPlainText("Amar class kal 9-tay.")
    controller.confirm()
    controller.confirm()
    assert saved == ["Amar class kal 9-tay."]
    assert window.dictation.last_text == "previous dictation"


def test_voice_recovery_uses_full_audio_and_discard_rejects_stale_result(command_panel, monkeypatch):
    controller, window, opened = command_panel
    head, tail = b"\x00\x10" * 2500, b"\x00\x20" * 500
    held = [True]
    requests = []

    class Live(QObject):
        failed = Signal(int)
        finalized = Signal(str, str)
        preview = Signal(str)
        ready = True

        def start(self, *args, **kwargs):
            pass

        def feed(self, *args, **kwargs):
            pass

        def finish(self):
            pass

        def cancel(self):
            self.failed.emit(0)  # A disconnect can fire during cancellation.

    class Batch(QObject):
        finished = Signal(str, str)

        def set_keys(self, keys):
            assert keys == {"gemini": ["example"]}

        def transcribe_action(self, audio, provider, stopped_at):
            assert provider == "gemini"
            with wave.open(BytesIO(audio)) as wav:
                requests.append(wav.readframes(wav.getnframes()))

        def cancel(self):
            pass

    monkeypatch.setattr(actions, "GeminiLiveDictation", Live)
    monkeypatch.setattr(actions, "DictationApi", Batch)
    monkeypatch.setattr(native, "Microphone", lambda: SimpleNamespace(
        read=lambda: head, close=lambda **kw: tail if kw else b""))
    monkeypatch.setattr(native, "hold_shortcut_down", lambda key: held[0])
    controller._provider = "gemini"
    controller._keys = {"gemini": ["example"], "groq": ["backup"]}
    controller._config["live_assistant"] = False
    controller._session_hwnd = 1
    controller._shortcut = True

    window.dictation.recording = True
    assert controller.handle_shortcut(native.ACTION_HOTKEY)
    assert not controller.recording
    window.dictation.recording = False
    controller.handle_shortcut(native.ACTION_HOTKEY)
    live = controller._live
    held[0] = False
    controller._sample()
    assert controller.recording
    controller._released_at = time.monotonic() - 0.2
    controller._sample()
    assert not controller.recording
    live.finalized.emit("Open Music", "Open Music and")
    live.failed.emit(0)
    assert requests == [head + head + tail]

    api = controller._api
    controller.reset()
    api.finished.emit("Open Music", "")
    assert controller._pending is None
    assert opened == []
    assert window.dictation.last_text == "previous dictation"

    held[0] = True
    controller.handle_shortcut(native.ACTION_HOTKEY)
    held[0] = False
    controller._released_at = time.monotonic() - 0.2
    controller._sample()
    controller._live.finalized.emit("মিউজিক খোলো", "")
    assert requests == [head + head + tail]
    assert opened == []
    controller.confirm()
    controller.confirm()
    assert opened == ["Music"]


def test_voice_can_open_dia_from_registered_apps(command_panel, monkeypatch):
    controller, _, _ = command_panel
    monkeypatch.setattr(actions.AppLauncherIndexer, "get_installed_apps", lambda: [])
    monkeypatch.setattr(actions, "shell_app", lambda name: {
        "name": "Dia", "cmd": "shell:AppsFolder\\Example.Dia!App",
    } if name == "dia" else None)
    calls, spoken = [], []
    monkeypatch.setattr(actions, "launch_app", calls.append)
    monkeypatch.setattr(controller, "_speak", spoken.append)
    controller.submit("Open DI.", spoken=True)
    assert calls == ["shell:AppsFolder\\Example.Dia!App"]
    assert spoken == ["Opening Dia…"]


def test_voice_can_open_an_explicit_website(command_panel, monkeypatch):
    controller, _, _ = command_panel
    opened = []
    monkeypatch.setattr(actions, "launch_app", opened.append)
    controller.submit("Open example dot com.", spoken=True)
    assert opened == ["https://example.com"]


def test_browser_tabs_are_reported_locally_and_spoken(command_panel, monkeypatch):
    controller, _, _ = command_panel
    controller._window_at_open = (12, 345)
    monkeypatch.setattr(actions, "browser_tabs", lambda target: ["First page", "Second page"])
    monkeypatch.setattr(actions, "Thread", lambda target, **_: SimpleNamespace(start=target))
    spoken = []
    monkeypatch.setattr(controller, "_speak", spoken.append)
    controller.submit("What tabs am I opening right now?", spoken=True)
    assert controller._panel.draft.toPlainText() == "First page\nSecond page"
    assert controller._panel.draft.isReadOnly()
    assert spoken == ["2 open tabs. First page. Second page"]


def test_discord_greeting_prepares_draft_without_sending(command_panel, monkeypatch):
    controller, _, _ = command_panel
    copies = []
    monkeypatch.setattr(native, "copy_text", lambda hwnd, text: copies.append(text) or True)
    controller.submit("Say hi to Jamie in Discord.", spoken=True)
    assert controller._panel.draft.toPlainText() == "Hi!"
    assert "Jamie" in controller._panel.status.text()
    assert copies == []
    controller.confirm()
    assert copies == ["Hi!"]


def test_voice_confirmation_survives_starting_next_capture(command_panel, monkeypatch):
    controller, _, _ = command_panel
    controller._provider = "groq"
    controller._session_hwnd = 1
    monkeypatch.setattr(native, "Microphone", lambda: SimpleNamespace(close=lambda: b""))
    written = []
    monkeypatch.setattr(actions, "type_in_field", lambda text, target: written.append((text, target)) or True)
    target = (10, 11, (8, 7))
    controller._typing_target = target
    controller._show_draft("type_text", "Hello", "Confirm typing", "Type")
    assert written == []
    controller._start_voice(hold=True)
    controller.submit("Confirm.", spoken=True)
    assert written == []
    controller._finish_typing(controller._turn, "Hello", target)
    assert written == [("Hello", target)]


def test_approved_scheduled_app_runs_without_recording(command_panel, monkeypatch):
    controller, _, _ = command_panel
    monkeypatch.setattr(controller, "_find_app", lambda _: {"name": "Dia", "cmd": "Dia"})
    calls = []
    monkeypatch.setattr(actions, "launch_app", calls.append)
    controller.submit("Open Dia in 5 minutes", spoken=True)
    assert not controller._scheduled_timer.isActive()
    controller.confirm()
    assert controller._scheduled_timer.isActive()
    assert not controller.recording
    controller._scheduled_timer.stop()
    controller._run_scheduled_app()
    assert calls == ["Dia"]
