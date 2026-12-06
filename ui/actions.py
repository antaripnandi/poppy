"""A separate command panel and short, user-started voice turns."""

import time
import os
from threading import Event, Thread
from pywintypes import error as win_error

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextEdit, QWidget,
)

from poppy.core import dictation_windows as native
from poppy.core.actions import (
    Action, MAX_NOTE_LENGTH, browser_address, discord_greeting, needs_screen, open_app_name, parse_action,
    scheduled_open, text_to_type, wants_browser_tabs,
)
from poppy.core.desktop_actions import (
    active_window_title, browser_tabs, discord_field, foreground_window, launch_app, shell_app, type_in_field,
)
from poppy.core.dictation_api import DictationApi, SPEECH_LANGUAGES, read_keys
from poppy.core.dictation_live import GeminiLiveDictation
from poppy.core.pomodoro import PomoState
from poppy.core.live_desktop import detect_agent_cli, run_agent_task
from poppy.core.storage import data_path, tavily_key, write_json
from poppy.core.system_features import AppLauncherIndexer
from poppy.core.wake_word import WakeWordListener
from poppy.ui.components import IconButton
from poppy.ui.cursor_bubble import CursorBubble
from poppy.ui.icons import Icons
from poppy.ui.live_assistant import LiveAssistant, _normalize_agent_model
from poppy.ui.screen_assistant import LiveInk, ScreenAssistant


_RECORD_SECONDS = 12
_RELEASE_SECONDS = 0.15
_STOP_MS = 6000
_LIVE_STOP_MS = 1500
_PROVIDERS = {"gemini": "Gemini", "groq": "Groq"}


class ActionPanel(CursorBubble):
    def __init__(self, controller, parent):
        super().__init__(parent, "Poppy Actions", 320)
        self.voice_only = False
        layout = self.content

        header = QHBoxLayout()
        self.add_avatar(header)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        header.addWidget(self.status, 1)
        close = IconButton(Icons.CLOSE, "Close Poppy Actions", self, size=24, font_size=10, is_fluent=True)
        close.clicked.connect(self.reject)
        header.addWidget(close)
        layout.addLayout(header)

        row = QHBoxLayout()
        self.command_row = QWidget()
        self.command_row.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        self.command = QLineEdit()
        self.command.setAccessibleName("Command")
        self.command.setPlaceholderText("Open Music")
        self.command.setMaxLength(MAX_NOTE_LENGTH + 32)
        self.command.returnPressed.connect(lambda: controller.submit(self.command.text()))
        row.addWidget(self.command, 1)
        self.mic = QPushButton("Speak")
        self.mic.clicked.connect(controller.toggle_voice)
        row.addWidget(self.mic)
        self.assistant = QPushButton("Assistant")
        self.assistant.clicked.connect(lambda: controller.open_assistant())
        row.addWidget(self.assistant)
        layout.addWidget(self.command_row)
        self.draft = QTextEdit()
        self.draft.setAcceptRichText(False)
        self.draft.setAccessibleName("Note draft")
        self.draft.setFixedHeight(82)
        layout.addWidget(self.draft)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(controller.reset)
        self.confirm = QPushButton()
        self.confirm.clicked.connect(controller.confirm)
        for button in (self.mic, self.assistant, self.cancel, self.confirm):
            button.setAutoDefault(False)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)

class ActionController(QObject):
    tab_result = Signal(int, object)
    agent_result = Signal(int, object)

    def __init__(self, notch, open_tab):
        super().__init__(notch)
        self._notch = notch
        self._open_tab = open_tab
        self._panel = None
        self._assistant = None
        self._conversation = LiveAssistant(notch, open_tab)
        self._wake = WakeWordListener(self)
        self._wake.detected.connect(self._on_wake_word)
        self._conversation.active_changed.connect(self._on_conversation_active)
        self._config = None
        self._keys = {}
        self._provider = ""
        self._session_hwnd = None
        self._shortcut = False
        self._circle_shortcut = False
        self._mic = None
        self._live = None
        self._api = None
        self._audio = bytearray()
        self._turn = 0
        self._phase = ""
        self._pending = None
        self._spoken_approval = None
        self._speech = None
        self._voice_reply = False
        self._typing_target = None
        self._scheduled_app = self._schedule_proposal = None
        self._scheduled_timer = QTimer(self, singleShot=True)
        self._scheduled_timer.timeout.connect(self._run_scheduled_app)
        self._window_at_open = None
        self._tab_reading = False
        self.tab_result.connect(self._report_tabs)
        self._agent_cancel = None
        self._agent_has_turn = False
        self.agent_result.connect(self._on_agent_result)
        self._ink = self._ink_region = None
        self._poll = QTimer(self, interval=40)
        self._poll.timeout.connect(self._sample)
        self._timeout = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self._timeout.timeout.connect(self._expired)

    @property
    def recording(self):
        return self._mic is not None or self._conversation.active

    def _agent_config(self):
        cfg = getattr(self._notch, "config", None)
        agent = cfg.get("agent") if isinstance(cfg, dict) else None
        return agent if isinstance(agent, dict) else {}

    def _agent_primary_available(self):
        agent = self._agent_config()
        return agent.get("primary") is True and detect_agent_cli(agent.get("backend", "agy")) is not None

    def _live_available(self):
        return bool(self._keys.get("gemini") and self._config.get("live_assistant", True))

    def _sync_wake_word(self):
        enabled = bool(self._config and self._live_available() and self._agent_config().get("wake_word", True))
        self._wake.set_enabled(enabled)
        self._wake.set_paused(bool(self._conversation.active or self._mic is not None))

    def _on_conversation_active(self, active):
        self._wake.set_paused(bool(active or self._mic is not None))

    def _on_wake_word(self, _phrase=""):
        if (not self._live_available() or self._conversation.active or self._mic is not None
                or self._notch.dictation.recording):
            return
        self._wake.set_paused(True)
        self._toggle_conversation()

    def configure(self, config):
        if config == self._config:
            self._sync_wake_word()
            return
        self.suspend()
        self._config = dict(config)
        self._keys = read_keys(config) if config.get("protected_keys") and QApplication.platformName() == "windows" else {}
        self._provider = next((name for name in _PROVIDERS if self._keys.get(name)), "")
        if QApplication.platformName() == "windows" and self._session_hwnd is None:
            import win32ts
            from pywintypes import error

            hwnd = int(self._notch.winId())
            try:
                win32ts.WTSRegisterSessionNotification(hwnd, win32ts.NOTIFY_FOR_THIS_SESSION)
                self._session_hwnd = hwnd
            except error:
                pass
        enabled = bool(self._session_hwnd and config.get("actions_shortcut") and self._provider)
        for attr, hotkey in (("_shortcut", native.ACTION_HOTKEY), ("_circle_shortcut", native.ACTION_CIRCLE_HOTKEY)):
            active = getattr(self, attr)
            if active and not enabled:
                native.unregister_extra_shortcut(self._session_hwnd, hotkey)
                setattr(self, attr, False)
            elif not active and enabled:
                setattr(self, attr, native.register_extra_shortcut(self._session_hwnd, hotkey))
        self._sync_wake_word()
        self._render()

    def _hint(self):
        if not self._provider:
            return "Type a command for agy CLI. Add a Gemini or Groq key in Voice typing to speak." if self._agent_primary_available() else "Type a command. Add a Gemini or Groq key in Voice typing to speak."
        if not self._session_hwnd:
            return "Type a command. Windows session notifications are unavailable."
        if self._live_available():
            if self._agent_primary_available():
                backend = self._agent_config().get("backend", "agy")
                return (f"Press Ctrl+Alt+A once for hands-free voice ({backend} CLI)." if self._shortcut
                        else f"Choose Speak for hands-free voice ({backend} CLI).")
            return "Press Ctrl+Alt+A once to start or end a live conversation." if self._shortcut else (
                "Choose Speak to start a live Gemini conversation.")
        provider = _PROVIDERS[self._provider]
        if self._shortcut:
            if self._circle_shortcut:
                return "Ctrl+Alt+A to talk · Ctrl+Alt+Shift+A to circle"
            return (f"Hold Ctrl+Alt+A to speak · Audio goes to {provider}."
                    if self._provider != "gemini" else "Hold Ctrl+Alt+A · Voice and questions use Gemini.")
        if self._config.get("actions_shortcut"):
            return f"Ctrl+Alt+A unavailable · Speak sends audio to {provider}."
        return f"Speak sends audio to {provider}."

    def _show(self, *, activate):
        if self._panel is None:
            self._panel = ActionPanel(self, self._notch)
            self._panel.finished.connect(self.reset)
            self._render()
        self._panel.voice_only = not activate
        self._panel.editing = activate
        self._render()
        self._panel.present(activate=activate)
        if activate:
            self._panel.command.setFocus()

    def open(self):
        if QApplication.platformName() == "windows":
            self._window_at_open = foreground_window()
        self._show(activate=True)

    def open_assistant(self, question="", *, spoken=False, select_screen=False, region=None, scroll=None):
        if self._phase in {"listening", "live", "batch"}:
            return
        if self._panel is not None:
            self._panel.reject()
        if self._assistant is None:
            self._assistant = ScreenAssistant(self._notch, self._open_from_assistant, self._propose_action)
        else:
            self._assistant.interrupt_for_voice()
        keys = self._keys.get("gemini", [])
        self._assistant.open_for(keys[0] if keys else "", question, spoken=spoken)
        if region:
            self._assistant.select_ink(*region)
        elif scroll in {"up", "down"}:
            self._assistant.scroll_here(scroll)
        elif scroll == "pick":
            self._assistant.select_scroll()
        elif select_screen:
            self._assistant.select_screen()
        elif spoken and question:
            self._assistant.ask()

    def suspend(self):
        self._wake.stop()
        self._conversation.hang_up()
        self.reset()
        self._scheduled_timer.stop()
        self._scheduled_app = None
        if self._assistant is not None:
            self._assistant.reject()

    def _open_from_assistant(self, text):
        if not (open_app_name(text) or wants_browser_tabs(text) or discord_greeting(text) or text_to_type(text)):
            return False
        self._assistant.reject()
        self._show(activate=False)
        self.submit(text, spoken=True)
        return True

    def _propose_action(self, action):
        if action.kind == "tab":
            tab = next((name for name in self._notch._active_tab_names
                        if name.casefold() == action.value.casefold()), None)
            if tab is None:
                return False
            action = Action("tab", tab)
        self._assistant.reject()
        self._show(activate=False)
        self.reset()
        self._present_action(action, spoken=True)
        return True

    def _render(self, status="", confirmation=""):
        if self._panel is None:
            return
        panel = self._panel
        panel.command_row.setVisible(not panel.voice_only)
        busy = self._phase in {"listening", "live", "batch", "agent"}
        panel.avatar_state("listen" if self._mic is not None else "think" if busy else "idle")
        panel.command.setEnabled(not busy)
        panel.mic.setEnabled(bool(self._provider and self._session_hwnd) and (not busy or self._mic is not None))
        panel.mic.setText("Stop" if self._mic is not None else "Speak")
        panel.assistant.setEnabled(not busy)
        panel.status.setText(status or self._hint())
        panel.draft.setVisible(self._pending is not None and self._pending.kind in {"note", "discord_draft", "type_text"})
        panel.cancel.setVisible(not panel.voice_only and (busy or bool(confirmation)))
        panel.confirm.setVisible(bool(confirmation))
        panel.confirm.setText(confirmation)
        panel.pinned = bool(confirmation)
        panel.setFixedWidth(186 if panel.voice_only and not confirmation and len(panel.status.text()) <= 24 else 320)
        panel.fit()

    def handle_shortcut(self, shortcut):
        circle = shortcut == native.ACTION_CIRCLE_HOTKEY
        if circle and self._circle_shortcut:
            down = native.action_circle_down()
        elif shortcut == native.ACTION_HOTKEY and self._shortcut:
            if self._live_available():
                self._toggle_conversation()
                return True
            down = native.hold_shortcut_down(ord("A"))
        else:
            return False
        if down:
            if self._conversation.active:
                self._conversation.share_area()
                return True
            self._show(activate=False)
            self._start_voice(hold=True, circle=circle)
        return True

    def toggle_voice(self):
        if self._mic is not None:
            self._stop_voice()
        elif self._live_available():
            self._toggle_conversation()
        else:
            self._start_voice(hold=False)

    def _toggle_conversation(self):
        if self._conversation.active:
            self._conversation.hang_up()
        elif self._mic is None and not self._notch.dictation.recording and self._session_hwnd:
            if self._panel is not None:
                self._panel.reject()
            if self._assistant is not None:
                self._assistant.reject()
            self._conversation.start(self._keys["gemini"][0], self._config, tavily_key(self._config))

    def _start_voice(self, *, hold, circle=False):
        if self.recording or not self._provider or not self._session_hwnd:
            return
        if self._notch.dictation.recording:
            self._render("Finish voice typing before speaking a command.")
            return
        if QApplication.platformName() == "windows":
            self._window_at_open = foreground_window()
        pending = self._pending
        approval = (pending, self._confirm_until, self._panel.draft.toPlainText(),
                    self._typing_target, getattr(self, "_timer_snapshot", None)) if pending else None
        self.reset()
        self._spoken_approval = approval
        if self._assistant is not None:
            self._assistant.interrupt_for_voice(keep_area=not circle)
        try:
            self._mic = native.Microphone()
        except OSError:
            self._render("Microphone unavailable. Check Windows input settings or type a command.")
            return
        self._hold = hold
        self._circling = circle
        if circle:
            point = QCursor.pos()
            screen = QGuiApplication.screenAt(point)
            if screen is not None:
                self._ink = LiveInk(self._notch, screen, point)
        self._released_at = None
        self._started = time.monotonic()
        self._phase = "listening"
        provider = _PROVIDERS[self._provider]
        self._render("Circle an area…" if circle else "Listening…" if hold else f"Listening · {provider}")
        self._poll.start()
        if self._provider == "gemini" and self._config.get("streaming", True):
            turn = self._turn
            live = self._live = GeminiLiveDictation(self)
            live.failed.connect(lambda _: self._live_failed(turn, live))
            live.finalized.connect(lambda text, review: self._live_finished(turn, live, text, review))
            live.preview.connect(lambda text: self._caption(turn, text))
            mode = self._config.get("speech_languages", "auto")
            languages = SPEECH_LANGUAGES.get(mode, SPEECH_LANGUAGES["auto"])[1] if isinstance(mode, str) else ()
            live.start(self._keys["gemini"][0], [], language_codes=languages)

    def _caption(self, turn, text):
        if turn == self._turn and self.recording and self._panel.voice_only and text.strip():
            words = text.split()
            self._render(("… " if len(words) > 12 else "") + " ".join(words[-12:])[-160:])

    def _sample(self):
        if self._mic is None:
            return
        try:
            self._feed(self._mic.read())
        except OSError:
            self.reset()
            self._render("Microphone disconnected. Try again or type a command.")
            return
        now = time.monotonic()
        if self._ink is not None:
            self._ink.sample(QCursor.pos())
        if now - self._started >= _RECORD_SECONDS:
            self.reset()
            self._render("That command was too long. Try again with one short request.")
        elif self._hold:
            down = native.action_circle_down() if self._circling else native.hold_shortcut_down(ord("A"))
            if down:
                self._released_at = None
            elif self._released_at is None:
                self._released_at = now
            elif now - self._released_at >= _RELEASE_SECONDS:
                self._stop_voice()

    def _feed(self, pcm):
        if pcm:
            self._audio.extend(pcm)
            if self._live is not None:
                voiced = any(abs(sample) >= 80 for sample in memoryview(pcm).cast("h")[::4])
                self._live.feed(pcm, voiced=voiced)

    def _stop_voice(self):
        mic, self._mic = self._mic, None
        if mic is None:
            return
        self._poll.stop()
        self._end_ink(keep=True)
        self._stopped = time.monotonic()
        try:
            self._feed(mic.close(keep_audio=True))
        except OSError:
            self.reset()
            self._render("Microphone disconnected. Try again or type a command.")
            return
        if len(self._audio) < 3840 or not any(abs(sample) >= 80 for sample in memoryview(self._audio).cast("h")[::4]):
            region = self._ink_region
            self.reset()
            if region:
                self.open_assistant(region=region, spoken=True)
            else:
                self._render("No speech detected. Try again or type a command.")
            return
        self._render("Getting your command…")
        if self._live is not None and self._live.ready:
            self._phase = "live"
            self._timeout.start(_LIVE_STOP_MS)
            self._live.finish()
        else:
            self._batch()

    def _close_live(self):
        if self._live is not None:
            live, self._live = self._live, None
            live.cancel()
            live.deleteLater()

    def _live_failed(self, turn, live):
        if turn != self._turn or live is not self._live:
            return
        self._close_live()
        if self._phase == "live":
            self._batch()

    def _live_finished(self, turn, live, text, review):
        if turn != self._turn or live is not self._live or self._phase != "live":
            return
        if review or not text or time.monotonic() - self._stopped >= _STOP_MS / 1000:
            self._batch()
        else:
            self.submit(text, spoken=True)

    def _batch(self):
        self._close_live()
        remaining = _STOP_MS - int((time.monotonic() - self._stopped) * 1000)
        self._phase = "batch"
        if remaining <= 0:
            self._expired()
            return
        self._timeout.start(remaining)
        turn = self._turn
        api = self._api = DictationApi(self)
        api.set_keys({self._provider: self._keys[self._provider]})
        api.finished.connect(lambda text, problem: self._batch_finished(turn, api, text, problem))
        audio = native.wav_data(self._audio)
        self._audio.clear()
        api.transcribe_action(audio, self._provider, self._stopped)

    def _batch_finished(self, turn, api, text, problem):
        if turn != self._turn or api is not self._api or self._phase != "batch":
            return
        if time.monotonic() - self._stopped >= _STOP_MS / 1000:
            self._expired()
        elif text and not problem:
            self.submit(text, spoken=True)
        else:
            self.reset()
            self._render(f"{problem or 'Speech unavailable'}. Try again or type a command.")

    def _expired(self):
        if self._phase == "live":
            self._batch()
        elif self._phase == "batch":
            self.reset()
            self._render("Speech recognition timed out. Try again or type a command.")

    def reset(self):
        self._turn += 1
        self._pending = None
        self._spoken_approval = None
        if self._agent_cancel is not None:
            self._agent_cancel.set()
            self._agent_cancel = None
        if self._speech is not None:
            self._speech.stop()
        self._phase = ""
        self._poll.stop()
        self._timeout.stop()
        self._end_ink()
        self._ink_region = None
        self._close_live()
        if self._api is not None:
            api, self._api = self._api, None
            api.cancel()
            api.deleteLater()
        if self._mic is not None:
            mic, self._mic = self._mic, None
            mic.close()
        self._audio.clear()
        if self._panel is not None:
            self._panel.draft.clear()
            self._panel.command.clear()
        self._render()

    def _end_ink(self, *, keep=False):
        if self._ink is not None:
            ink, self._ink = self._ink, None
            if keep:
                self._ink_region = ink.selection()
            ink.hide()
            ink.deleteLater()

    def _try_oral_agent_switch(self, text: str) -> bool:
        phrase = " ".join((text or "").casefold().replace("-", " ").rstrip(".!?").split())
        prefixes = ("switch to ", "use ", "change to ", "set agent ", "set effort ", "switch agent ")
        if not phrase.startswith(prefixes):
            return False
        body = phrase.split(" ", 2)[-1] if phrase.startswith(
            ("switch to ", "change to ", "set agent ", "set effort ", "switch agent ")) else phrase.split(" ", 1)[-1]
        targets = ("live mode", "gemini live", "agy", "antigravity", "gemini cli", "claude",
                   "cli mode", "agent mode", "hydrogen", "carbon", "neon", "sonnet", "opus", "effort")
        if not any(tok in body for tok in targets):
            return False
        notch_cfg = getattr(self._notch, "config", None)
        if not isinstance(notch_cfg, dict):
            return False
        agent = {
            "backend": "agy",
            "model": "gemini-4-hydrogen-low",
            "effort": "low",
            "primary": True,
            **self._agent_config(),
        }
        if "live mode" in body or "gemini live" in body:
            agent["primary"] = False
            msg = "Switched to Gemini Live mode."
        else:
            agent["primary"] = True
            if any(k in body for k in ("agy", "antigravity", "cli mode", "agent mode")):
                agent["backend"] = "agy"
            elif "gemini cli" in body:
                agent["backend"] = "gemini"
            elif "claude" in body:
                agent["backend"] = "claude"
                if not any(k in body for k in ("hydrogen", "carbon", "neon")):
                    agent["model"] = _normalize_agent_model(body)
            for fam in ("hydrogen", "carbon", "neon", "sonnet", "opus"):
                if fam in body:
                    agent["model"] = _normalize_agent_model(body[body.index(fam):])
                    break
            for eff in ("low", "medium", "high"):
                if eff in body.split():
                    agent["effort"] = eff
                    break
            msg = f"Switched to {agent['backend']} ({agent['model']}, {agent['effort']} effort)."
        notch_cfg["agent"] = agent
        try:
            write_json(data_path("config.json"), notch_cfg)
        except OSError:
            pass
        self._respond(msg)
        return True

    def _run_agent_command(self, command: str, *, spoken: bool):
        agent = self._agent_config()
        backend = str(agent.get("backend") or "agy")
        model = str(agent.get("model") or "gemini-4-hydrogen-low")
        effort = str(agent.get("effort") or "low")
        turn = self._turn
        cancel = Event()
        self._agent_cancel = cancel
        self._phase = "agent"
        self._show(activate=False)
        self._render(f"Working ({model})…")
        fg_win = self._window_at_open if QApplication.platformName() == "windows" else None
        fg_title = active_window_title(fg_win) if fg_win else ""
        prompt = f"[Active window: {fg_title}] {command}" if fg_title else command
        cont = self._agent_has_turn

        def worker():
            res = run_agent_task(
                prompt, cancel, backend=backend, model=model, effort=effort,
                desktop_prompt=True, continue_session=cont,
            )
            try:
                self.agent_result.emit(turn, (spoken, res))
            except RuntimeError:
                pass

        Thread(target=worker, name="Poppy Agent CLI", daemon=True).start()

    def _on_agent_result(self, turn: int, payload):
        if turn != self._turn or self._phase != "agent":
            return
        spoken, res = payload
        self._phase = ""
        self._agent_cancel = None
        if res.get("verified"):
            self._agent_has_turn = True
            reply = " ".join((res.get("output") or "Done.").split())[:260]
            self._voice_reply = spoken
            self._respond(reply)
        else:
            err = res.get("output") or res.get("error") or "Agent CLI failed."
            self._voice_reply = spoken
            self._respond(f"Couldn’t finish: {str(err).splitlines()[0][:180]}")

    def submit(self, text, *, spoken=False):
        if not spoken and self._phase in {"listening", "live", "batch"}:
            return
        approval = self._spoken_approval if spoken else None
        region = self._ink_region if spoken else None
        self.reset()
        self._voice_reply = spoken
        phrase = text.casefold().strip().rstrip(".!?")
        if self._try_oral_agent_switch(text):
            return
        if approval and phrase in {"yes", "confirm", "go ahead", "do it"}:
            self._pending, self._confirm_until, draft, self._typing_target, self._timer_snapshot = approval
            self._panel.draft.setPlainText(draft)
            self.confirm()
            return
        if approval and phrase in {"no", "cancel", "never mind"}:
            self._respond("Canceled.")
            return
        if spoken and self._assistant is not None and self._assistant.voice_area_action(phrase):
            self._panel.reject()
            return
        if region:
            self.open_assistant(text.strip(), spoken=True, region=region)
            return
        action = parse_action(text, self._notch._active_tab_names)
        if action is None:
            command = text.strip()
            phrase = command.casefold().rstrip(".!?")
            if wants_browser_tabs(command):
                self._list_tabs()
                return
            greeting = discord_greeting(command)
            if greeting:
                message, recipient = greeting
                target = discord_field() if spoken and not recipient and QApplication.platformName() == "windows" else None
                if target:
                    self._typing_target = target
                    self._show_draft("type_text", message, "Type into the selected Discord field?", "Type")
                    self._speak("I can type the greeting into this Discord field. Say confirm or cancel.")
                    return
                instruction = f"Choose {recipient} in Discord, then paste." if recipient else "Choose a Discord chat, then paste."
                self._show_draft("discord_draft", message, instruction, "Copy draft")
                if spoken:
                    self._speak("I drafted a greeting. Say confirm to copy it, then choose the Discord chat.")
                return
            typing = text_to_type(command)
            if typing:
                focus = native.focused_target() if spoken and QApplication.platformName() == "windows" else None
                self._typing_target = focus[0] if focus else None
                self._show_draft("type_text", typing, "Review the text, then choose Type.", "Type")
                if spoken:
                    self._speak(f"Type {typing[:80]}? Say confirm or cancel." if self._typing_target else
                                "Select an editable field, then ask me to type again.")
                return
            if phrase == "open assistant":
                self.open_assistant(spoken=spoken)
                return
            if phrase in {"cancel scheduled launch", "cancel the scheduled launch"}:
                scheduled = self._scheduled_timer.isActive()
                self._scheduled_timer.stop()
                self._scheduled_app = None
                self._respond("Scheduled launch canceled." if scheduled else "There is no scheduled launch.")
                return
            schedule = scheduled_open(command)
            if schedule:
                self._offer_schedule(*schedule)
                return
            if command and self._agent_primary_available():
                self._run_agent_command(command, spoken=spoken)
                return
            address = browser_address(command)
            if address:
                try:
                    launch_app(address)
                except (OSError, win_error):
                    self._respond("Couldn’t open the website.")
                else:
                    self._respond("Opening the website…")
                return
            app = open_app_name(command)
            if app:
                self._launch_app(app)
                return
            if phrase == "scroll" or phrase.startswith("scroll "):
                direction = phrase.removeprefix("scroll ").strip()
                self.open_assistant(spoken=spoken, scroll=direction if direction in {"up", "down"} else "pick")
                return
            if phrase.startswith(("click ", "look for ", "move the mouse ", "move my mouse ", "move the pointer ")):
                self.open_assistant(command, spoken=spoken, select_screen=True)
                return
            question = command[4:].strip() if phrase.startswith("ask ") else command
            if spoken and self._assistant is not None and self._assistant.continue_area(question):
                self._panel.reject()
                return
            if phrase.startswith("ask ") or needs_screen(question):
                self.open_assistant(question, spoken=spoken, select_screen=needs_screen(question))
                return
            if command and self._keys.get("gemini"):
                self.open_assistant(command, spoken=spoken)
                if not spoken:
                    self._assistant.ask()
                return
            self._panel.command.setText(text)
            self._render("Try “Open Music,” “Pause the timer,” or start a question with “Ask.”")
            return
        self._present_action(action, spoken=spoken)

    def _present_action(self, action, *, spoken):
        if action.kind == "show_time":
            self._respond(self._timer_status())
            return
        if action.kind == "tab" and not spoken:
            self._panel.reject()
            self._open_tab(action.value)
            return
        self._pending = action
        self._confirm_until = time.monotonic() + 15
        if action.kind == "note":
            self._panel.draft.setReadOnly(False)
            self._panel.draft.setPlainText(action.value)
            self._render("Edit the draft before saving.", "Save note")
        elif action.kind == "tab":
            self._render(f"Open the {action.value} tab?", f"Open {action.value}")
        else:
            label = self._timer_action(action.kind)
            if label:
                timer = self._notch.pomodoro
                self._timer_snapshot = (timer.state, timer.is_running)
                self._render(self._timer_status(), label)
            else:
                self._pending = None
                self._render(self._timer_status())

    def _find_app(self, name):
        entry = next((app for app in AppLauncherIndexer.get_installed_apps()
                      if app["name"].casefold() == name and app["cmd"] != "lock"), None)
        if entry is None and name == "spotify":
            entry = {"name": "Spotify", "cmd": "spotify:"}
        if entry is None:
            entry = shell_app(name)
        return entry

    def _launch_app(self, name):
        entry = self._find_app(name)
        if entry is None:
            self._respond(f"I couldn’t find {name} in your installed apps.")
            return
        try:
            launch_app(entry["cmd"])
        except OSError:
            self._respond(f"Couldn’t open {entry['name']}.")
        else:
            self._respond(f"Opening {entry['name']}…")

    def _offer_schedule(self, name, seconds):
        if not 1 <= seconds <= 3600:
            self._respond("Choose a delay between one second and one hour.")
            return
        if self._scheduled_timer.isActive():
            self._respond("Cancel the existing scheduled launch first.")
            return
        entry = self._find_app(name)
        if entry is None:
            self._respond(f"I couldn’t find {name} in your installed apps.")
            return
        self._schedule_proposal = entry, seconds
        self._pending = Action("schedule_app")
        self._confirm_until = time.monotonic() + 30
        message = f"Open {entry['name']} in {seconds} second{'s' if seconds != 1 else ''}?"
        self._render(message, "Schedule")
        if self._voice_reply:
            self._speak(message + " Say confirm or cancel.")

    def _run_scheduled_app(self):
        entry, self._scheduled_app = self._scheduled_app, None
        if not entry:
            return
        try:
            launch_app(entry["cmd"])
            message = f"Opening {entry['name']}…"
        except (OSError, win_error):
            message = f"Couldn’t open {entry['name']}."
        if not self.recording:
            if self._panel is not None and self._panel.isVisible() and self._pending is None:
                self._render(message)
            self._speak(message)

    def _list_tabs(self):
        current = foreground_window() if QApplication.platformName() == "windows" else None
        window = current if current and current[1] != os.getpid() else self._window_at_open
        if window is None or window[1] == os.getpid():
            self._respond("Focus a browser window and ask again.")
            return
        if self._tab_reading:
            self._render("A tab check is already running.")
            return
        self._tab_reading = True
        turn = self._turn
        self._render("Reading browser tabs…")

        def read():
            try:
                result = browser_tabs(window)
                title = active_window_title(window) if result == [] else ""
            except (OSError, win_error):
                result, title = [], ""
            try:
                self.tab_result.emit(turn, (result, title))
            except RuntimeError:
                pass

        Thread(target=read, name="Poppy browser tabs", daemon=True).start()

    def _report_tabs(self, turn, result):
        self._tab_reading = False
        if turn != self._turn:
            return
        tabs, active_title = result
        if tabs is None:
            self._respond("Focus a supported browser window and ask again.")
        elif not tabs:
            self._respond(f"The active browser window is {active_title}. Windows didn’t expose the full tab list."
                          if active_title else "Windows didn’t expose the tab list for this browser window.")
        else:
            title = f"{len(tabs)} open tab{'s' if len(tabs) != 1 else ''}"
            self._panel.status.setText(title)
            self._panel.draft.setReadOnly(True)
            self._panel.draft.setPlainText("\n".join(tabs))
            self._panel.draft.show()
            self._panel.pinned = True
            self._panel.fit()
            if self._voice_reply:
                self._speak(f"{title}. " + ". ".join(tabs[:8]) + (". The rest are shown here." if len(tabs) > 8 else ""))

    def _respond(self, text):
        self._render(text)
        if self._voice_reply:
            self._speak(text)

    def _speak(self, text):
        if QApplication.platformName() != "windows":
            return
        from PySide6.QtTextToSpeech import QTextToSpeech

        if self._speech is None:
            self._speech = QTextToSpeech("sapi", self)
        self._speech.say(text)

    def _finish_typing(self, turn, text, target):
        if turn != self._turn:
            return
        try:
            written = type_in_field(text, target)
        except (OSError, win_error):
            written = False
        self._respond("Text typed." if written else "The text field was unavailable. Select it and try again.")
        self._panel.present()

    def _show_draft(self, kind, text, status, confirmation):
        self._pending = Action(kind, text)
        self._confirm_until = time.monotonic() + 30
        self._panel.draft.setReadOnly(False)
        self._panel.draft.setPlainText(text)
        self._render(status, confirmation)

    def _timer_status(self):
        timer = self._notch.pomodoro
        if timer.state == PomoState.STOPPED:
            return "Focus timer is stopped."
        minutes, seconds = divmod(timer.remaining_seconds, 60)
        status = "left in this session" if timer.is_running else "left · Paused"
        return f"{minutes}:{seconds:02d} {status}"

    def _timer_action(self, kind):
        timer = self._notch.pomodoro
        if kind == "pause":
            return "Pause timer" if timer.is_running else ""
        if timer.is_running or (kind == "resume" and timer.state == PomoState.STOPPED):
            return ""
        return "Start focus session" if timer.state == PomoState.STOPPED else "Resume timer"

    def confirm(self):
        action = self._pending
        if action is None:
            return
        if action.kind != "note" and time.monotonic() >= self._confirm_until:
            self.reset()
            self._render("That confirmation expired. Ask again to continue.")
            return
        if action.kind == "schedule_app":
            entry, seconds = self._schedule_proposal
            self.reset()
            self._scheduled_app = entry
            self._scheduled_timer.start(seconds * 1000)
            self._respond(f"Scheduled {entry['name']}.")
        elif action.kind in {"type_text", "discord_draft"}:
            draft = self._panel.draft.toPlainText().strip()
            if not draft or len(draft) > 500:
                self._render("Enter up to 500 characters.", "Type" if action.kind == "type_text" else "Copy draft")
                return
            if action.kind == "discord_draft":
                try:
                    copied = native.copy_text(int(self._notch.winId()), draft)
                except (OSError, win_error):
                    copied = False
                if copied:
                    self.reset()
                    self._respond("Draft copied. Choose the Discord chat and paste.")
                else:
                    self._render("Couldn’t copy the draft. Try again.", "Copy draft")
                return
            if not all(char.isprintable() for char in draft):
                self._render("Use a single line of text.", "Type")
                return
            target = self._typing_target
            if self._voice_reply and not target:
                self._respond("Focus the text field, then ask me to type again.")
                return
            self.reset()
            turn = self._turn
            self._render("Typing into the selected field…" if target else "Click the text field within 2 seconds.")
            if target:
                self._panel.hide()
            QTimer.singleShot(140 if target else 2000, self, lambda: self._finish_typing(turn, draft, target))
        elif action.kind == "note":
            text = self._panel.draft.toPlainText().strip()
            if not 0 < len(text) <= MAX_NOTE_LENGTH:
                self._render("Enter a note of up to 4,000 characters.", "Save note")
                return
            self._pending = None
            note = self._notch._tear_off_sticky_note(text)
            saved = note.save_note()
            self.reset()
            self._render("Note saved." if saved else "Could not save. Your note is still open.")
        elif action.kind == "tab":
            self.reset()
            if action.value in self._notch._active_tab_names:
                self._panel.reject()
                self._open_tab(action.value)
            else:
                self._render(f"{action.value} is disabled in Settings.")
        else:
            self.reset()
            timer = self._notch.pomodoro
            if self._timer_snapshot != (timer.state, timer.is_running):
                self._render("The timer changed. " + self._timer_status())
                return
            if action.kind == "pause":
                timer.pause()
            elif timer.state == PomoState.STOPPED:
                timer.start()
            else:
                timer.resume()
            self._render(self._timer_status())

    def close(self):
        self._conversation.close()
        self.suspend()
        if self._panel is not None:
            self._panel.reject()
        if self._shortcut:
            native.unregister_extra_shortcut(self._session_hwnd, native.ACTION_HOTKEY)
            self._shortcut = False
        if self._circle_shortcut:
            native.unregister_extra_shortcut(self._session_hwnd, native.ACTION_CIRCLE_HOTKEY)
            self._circle_shortcut = False
        if self._session_hwnd is not None:
            import win32ts
            from pywintypes import error

            try:
                win32ts.WTSUnRegisterSessionNotification(self._session_hwnd)
            except error:
                pass
            self._session_hwnd = None
