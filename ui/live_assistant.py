"""Live conversation controls and locally authorized tool dispatch."""

from collections import deque
from dataclasses import dataclass, field
import json
from datetime import date
import logging
import os
from threading import Event, Thread
import time
from uuid import uuid4
from pywintypes import error as WindowsError

from PySide6.QtCore import (
    QBuffer, QByteArray, QEasingCurve, QIODevice, QObject, QPoint, QPointF, QPropertyAnimation, QRectF, QSize,
    QThread, QTimer, Qt, QUrl, Signal, Slot,
)
from PySide6.QtGui import QCursor, QDesktopServices, QGuiApplication, QPainterPath, QRegion
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMenu, QVBoxLayout

from poppy.core import computer_use
from poppy.core import dictation_windows as native
from poppy.core import live_desktop as desktop
from poppy.core.app_mixer import apply_app_volume
from poppy.core.desktop_actions import active_window_title, browser_tabs, foreground_window
from poppy.core.live_conversation import LiveConversation
from poppy.core.live_history import LiveHistory
from poppy.core.live_plan import LivePlanReview, step_signature
from poppy.core.live_tools import (
    APP_CONTROL, TOOLS, Research, advice_or_denial, arguments, confirmation, declarations, explicit_draft_submit, find_file,
    local_permission, locally_proven_plan, needs_opened_editor, plan_steps, pointer_matches_destination, public_url,
    request_failure, spoken_pointer_corner, weather,
)
from poppy.core.screen_assistant import live_jpeg, pointer_window, screen_snapshot, send_pointer_action, visible_window_snapshot
from poppy.core.storage import data_path, write_json
from poppy.ui.cursor_bubble import CursorBubble, bubble_position
from poppy.ui.extended_views import clean_clipboard_link
from poppy.ui.screen_assistant import RegionPicker
from poppy.ui.theme import set_widget_style


_LOG = logging.getLogger(__name__)
_SAFE_LOG_KEYS = ("operation", "source", "app", "strategy", "reason", "returncode", "error", "verified", "matched")


def _safe_log_fields(args, result) -> str:
    picked = {}
    for mapping in (args, result):
        if isinstance(mapping, dict):
            for key in _SAFE_LOG_KEYS:
                if key in mapping and mapping[key] is not None and mapping[key] != "":
                    picked[key] = " ".join(str(mapping[key]).split())[:60]
    if not picked:
        return ""
    return ", " + ", ".join(f"{key}={picked[key]}" for key in _SAFE_LOG_KEYS if key in picked)
_PLAN_OBSERVATIONS = frozenset({"look_at_screen", "where_now", "list_windows", "read_window", "list_browser_tabs",
                               "find_file", "get_weather", "search_web", "extract_page", "current_track"})
_PLAN_OFFLINE_CHECKS = _PLAN_OBSERVATIONS | {
    "open_app", "switch_window", "tab_action", "switch_browser_tab", "open_page",
    "act_in_app", "click_visual", "press_shortcut", "insert_text", "scroll_window",
    "system_volume", "system_brightness", "media_playback", "focus_timer", "sticky_note", "pin_avatar",
    "save_recipe", "run_recipe", "switch_agent_model", "run_desktop_task",
}


def _normalize_agent_model(text: str) -> str:
    key = " ".join((text or "").strip().casefold().replace("-", " ").split())
    aliases = {
        "hydrogen": "gemini-4-hydrogen-low",
        "hydrogen low": "gemini-4-hydrogen-low",
        "hydrogen medium": "gemini-4-hydrogen-medium",
        "hydrogen high": "gemini-4-hydrogen-high",
        "carbon": "gemini-4-carbon-low",
        "carbon low": "gemini-4-carbon-low",
        "carbon medium": "gemini-4-carbon-medium",
        "carbon high": "gemini-4-carbon-high",
        "neon": "gemini-4-neon-low",
        "neon low": "gemini-4-neon-low",
        "neon medium": "gemini-4-neon-medium",
        "neon high": "gemini-4-neon-high",
        "claude": "claude-sonnet-5-5-low",
        "sonnet": "claude-sonnet-5-5-low",
        "sonnet low": "claude-sonnet-5-5-low",
        "opus": "claude-opus-5-5-low",
        "opus low": "claude-opus-5-5-low",
    }
    return aliases.get(key, (text or "").strip())
_MAX_DESKTOP_ROUNDS = 10
_MAX_PLAN_ACTIONS = 24
_RECENT_CALLS = 256
_GOOGLE_SEARCH_COOLDOWN = 300
_UI_AUTOMATION_TOOLS = frozenset({"run_desktop_task", "read_window", "act_in_app", "confirm_click", "press_enter", "tab_action",
                                  "list_browser_tabs", "switch_browser_tab", "insert_text", "revise_text", "undo_edit"})
_AVATAR_CORNERS = {"top-left": "Top left", "top-right": "Top right",
                   "bottom-left": "Bottom left", "bottom-right": "Bottom right"}
_ACTION_TIMEOUTS = {
    "open_app": "Opening the app timed out",
    "switch_window": "Switching windows timed out",
    "close_window": "Closing the window timed out",
    "tab_action": "Changing the tab timed out",
    "act_in_app": "Finding or using the control timed out",
    "click_visual": "Clicking the target timed out",
    "insert_text": "Writing into the app timed out",
    "revise_text": "Editing the text timed out",
    "read_window": "Reading the window timed out",
}
_TOOL_FEEDBACK = {
    "voice_request_not_heard": "No usable voice transcript",
    "voice_request_did_not_match_tool": "I couldn’t verify that action from what I heard",
    "focus_changed": "Window focus changed",
    "focus_not_verified": "Windows didn’t focus the app",
    "app_not_found": "App wasn’t found on this PC",
    "requested_destination_not_focused": "Requested app isn’t focused",
    "requested_app_not_focused": "Requested app isn’t focused",
    "focus_an_editable_field": "Focus an editable field",
    "focus_discord_message_box": "Focus the Discord message box",
    "focus_a_browser_or_notepad": "Focus a browser or Notepad",
    "notepad_tabs_unavailable": "Windows couldn’t read the Notepad tabs",
    "input_blocked": "Windows blocked keyboard input",
    "no_recent_draft": "No recent Poppy draft",
    "no_pending_enter": "No Enter request to confirm",
    "draft_or_focus_changed": "Draft or focus changed",
    "text_not_found": "That text isn’t in the current editor",
    "text_not_unique": "That text appears more than once. Select the one to edit.",
    "place_caret_inside_sentence": "Place the cursor in the sentence to edit",
    "select_the_text_to_revise": "Select the exact text you want to edit",
    "app_control_disabled": "Allow app control is off",
    "control_not_found": "Named control wasn’t found",
    "control_name_ambiguous": "More than one control matches",
    "control_lookup_limited": "Windows couldn’t finish reading controls",
    "control_invoke_unavailable": "Windows couldn’t activate that control",
    "control_focus_not_verified": "Windows didn’t focus that field",
    "tool_timed_out": "The Windows action timed out",
    "provider_request_timed_out": "The online service took too long",
    "previous_action_busy": "Windows is still finishing the previous action",
    "plan_does_not_match_request": "I couldn’t verify the intended action",
    "plan_review_unavailable": "Gemini couldn’t check the task",
    "plan_review_rate_limited": "Gemini’s task checker is rate limited",
    "plan_review_timed_out": "Checking the task timed out",
    "destination_not_verified": "The requested destination wasn’t verified",
    "file_unavailable": "That file result is no longer available",
    "continuation_window_changed": "The app changed while Poppy was working",
    "control_not_in_inspection": "That control wasn’t in the last window inspection",
    "pointer_target_unverified": "Windows couldn’t verify the mouse target",
    "agent_cli_unavailable": "No local AI CLI (agy, gemini, or claude) was found on PATH",
    "agent_task_timed_out": "The local AI CLI task timed out",
    "agent_task_failed": "The local AI CLI task failed",
    "no_pending_agent_task": "No agent task waiting for confirmation",
    "recipe_not_found": "Saved workflow wasn’t found",
    "no_recent_workflow": "No recent multi-step workflow to save",
    "invalid_or_excess_tool_call": "Couldn't run that action — try saying it again",
    "continuation_scope_changed": "Action stopped because the task switched scope",
    "one_plan_per_request": "I finished that turn — say your next step to continue",
}


@dataclass
class Call:
    id: str
    name: str
    args: dict
    cancelled: Event
    deadline: float


@dataclass
class SpokenPlan:
    call: Call
    speech: str
    steps: deque
    receipts: list = field(default_factory=list)
    current: Call | None = None
    editor_target: tuple | None = None
    image: bytes = b""
    review_retried: bool = False
    inspected_window: tuple | None = None
    locally_verified: bool = False
    executed_steps: list = field(default_factory=list)


class LiveBubble(CursorBubble):
    def __init__(self, controller, parent):
        super().__init__(parent, "Poppy Live", 52, framed=False)
        self._controller = controller
        self._pin_file = data_path("live-avatar.json")
        try:
            saved = json.loads(self._pin_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        corner = saved.get("corner")
        self._pin_corner = corner if isinstance(corner, str) and corner in _AVATAR_CORNERS else None
        self._pin_display = saved.get("display")
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(2)
        self._captions_enabled = False
        self._chip_open = False
        head = QHBoxLayout()
        head.addStretch(1)
        self.add_avatar(head)
        self._avatar.setFixedSize(52, 52)
        self._avatar._live = True
        head.addStretch(1)
        self.content.addLayout(head)
        self._chip = QFrame()
        self._chip.setObjectName("liveCaptionChip")
        set_widget_style(
            self._chip,
            "QFrame#liveCaptionChip { background: rgba(26, 23, 27, 0.92); "
            "border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 10px; }",
        )
        chip_layout = QVBoxLayout(self._chip)
        chip_layout.setContentsMargins(10, 5, 10, 5)
        chip_layout.setSpacing(3)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_widget_style(self.status, "color: #edf0f2;")
        chip_layout.addWidget(self.status)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_widget_style(self.caption, "color: #edf0f2;")
        chip_layout.addWidget(self.caption)
        self.caption.hide()
        self.content.addWidget(self._chip)
        self._chip.hide()
        self._opacity = QGraphicsOpacityEffect(self._chip, opacity=0)
        self._chip.setGraphicsEffect(self._opacity)
        self._fade = QPropertyAnimation(self._opacity, b"opacity", self, duration=145,
                                        easingCurve=QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._end_fade)
        self._caption_timeout = QTimer(self, interval=2200, singleShot=True)
        self._caption_timeout.timeout.connect(self.clear_caption)
        self.rejected.connect(controller.hang_up)

    def show_status(self, text):
        self.status.setText(text)
        self.setAccessibleDescription(text)
        self._sync_chip()

    def show_caption(self, speaker, text):
        self.caption.setText(f"{speaker} · {text[-148:]}")
        self._caption_timeout.start()
        self._sync_chip()

    def clear_caption(self):
        self._caption_timeout.stop()
        self._sync_chip()

    def _sync_chip(self):
        text = self.status.text()
        status = bool(text and text not in {"Listening", "Speaking"})
        caption = self._captions_enabled and self._caption_timeout.isActive() and bool(self.caption.text())
        shown = status or caption
        if shown:
            self.status.setVisible(status)
            self.caption.setVisible(caption)
            if not self._caption_timeout.isActive():
                self.caption.clear()
            width = 242 if caption else self.status.fontMetrics().horizontalAdvance(text) + 22
            self._resize_about_avatar(max(52, min(242, width)))
        if shown != self._chip_open:
            self._chip_open = shown
            self._fade.stop()
            if shown:
                self._chip.show()
            target = float(shown)
            if self.isVisible() and self._motion:
                self._fade.setStartValue(self._opacity.opacity())
                self._fade.setEndValue(target)
                self._fade.start()
            else:
                self._opacity.setOpacity(target)
                self._end_fade()
        self.fit()

    def _end_fade(self):
        if not self._chip_open:
            self._chip.hide()
            self.caption.hide()
            if not self._caption_timeout.isActive():
                self.caption.clear()
            self.status.hide()
            self._resize_about_avatar(52)
            self.fit()

    def _resize_about_avatar(self, width):
        if self.width() == width:
            return
        offset = (self.width() - width) / 2
        self.setFixedWidth(width)
        if self.isVisible():
            screen = self.screen() or QGuiApplication.primaryScreen()
            if screen is not None:
                bounds = screen.availableGeometry()
                x = min(max(self.x() + offset, bounds.left()), bounds.right() + 1 - width)
                self._position = QPointF(x, self.y())
                self.move(self._position.toPoint())

    def fit(self):
        self.content.invalidate()
        height = self.content.totalHeightForWidth(self.width())
        self.setFixedHeight(height if height >= 0 else self.content.sizeHint().height())
        self.layout().activate()
        self.content.activate()
        avatar = self._avatar.geometry().translated(self._avatar.parentWidget().mapTo(self, QPoint()))
        hit = QRegion(avatar, QRegion.RegionType.Ellipse)
        if not self._chip.isHidden():
            chip = QRectF(self._chip.geometry().translated(self._chip.parentWidget().mapTo(self, QPoint())))
            path = QPainterPath()
            path.addRoundedRect(chip, 10, 10)
            hit |= QRegion(path.toFillPolygon().toPolygon())
        if hit != self.mask():
            self.setMask(hit)

    def _pointer_target(self, cursor, bounds):
        if self._pin_corner in _AVATAR_CORNERS:
            x = bounds.left() if self._pin_corner.endswith("left") else max(bounds.left(), bounds.right() + 1 - self.width())
            y = bounds.top() if self._pin_corner.startswith("top") else max(bounds.top(), bounds.bottom() + 1 - self.height())
            return QPoint(x, y), self._side
        target, side = bubble_position(cursor, QSize(self._avatar.width(), self.height()), bounds, self._side)
        x = target.x() - (self.width() - self._avatar.width()) // 2
        target.setX(max(bounds.left(), min(x, bounds.right() + 1 - self.width())))
        return target, side

    def _screen_for_cursor(self, cursor):
        if self._pin_corner in _AVATAR_CORNERS:
            return next((screen for screen in QGuiApplication.screens() if screen.name() == self._pin_display),
                        QGuiApplication.primaryScreen())
        return super()._screen_for_cursor(cursor)

    def _set_avatar_corner(self, corner):
        display = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        display_name = display.name() if corner and display else None
        try:
            write_json(self._pin_file, {"corner": corner, "display": display_name})
        except OSError:
            self._controller._status("Couldn’t save the companion position")
            return False
        self._pin_corner, self._pin_display = corner, display_name
        self._cursor_screen = None
        return True

    def _toggle_caption(self, visible):
        self._captions_enabled = visible
        self._sync_chip()

    def contextMenuEvent(self, event):
        controller = self._controller
        if not controller.active:
            return
        menu = QMenu(self)
        menu.addAction("Unmute" if controller._muted else "Mute",
                       lambda: controller.toggle_mute(not controller._muted))
        captions = menu.addAction("Captions")
        captions.setCheckable(True)
        captions.setChecked(self._captions_enabled)
        captions.toggled.connect(self._toggle_caption)
        menu.addAction("Share screen area", controller.share_area)
        position = menu.addMenu("Companion position")
        for corner, title in [(None, "Follow pointer"), *_AVATAR_CORNERS.items()]:
            item = position.addAction(title, lambda checked=False, corner=corner: self._set_avatar_corner(corner))
            item.setCheckable(True)
            item.setChecked(corner == self._pin_corner)
        if controller._pending_urls:
            sources = menu.addMenu("Sources")
            for url, title in controller._pending_urls.items():
                sources.addAction(title.replace("&", "&&"), lambda link=url: QDesktopServices.openUrl(QUrl(link)))
        if controller._history is not None:
            menu.addAction("Clear saved conversation", controller.clear_history)
        menu.addSeparator()
        menu.addAction("Hang up", controller.hang_up)
        self.pinned = True
        try:
            menu.exec(event.globalPos())
        finally:
            self.pinned = False
            menu.deleteLater()
            if controller.active and controller._display_status == "Listening":
                controller._idle_bubble.start()


class LiveAssistant(QObject):
    active_changed = Signal(bool)
    stop_worker = Signal()
    mute_worker = Signal(bool)
    send_response = Signal(object)
    send_image = Signal(bytes)
    send_image_response = Signal(bytes, object)
    send_audio_devices = Signal(bytes, object)
    capture_requested = Signal(object)
    worked = Signal(object, object, object)

    def __init__(self, notch, open_tab):
        super().__init__(notch)
        self._notch = notch
        self._open_tab = open_tab
        self._thread = None
        self._devices = None
        self._start_pending = None
        self._bubble = None
        self._picker = None
        self._brightness_connected = False
        self._active = False
        self._history = None
        self._recorded_turn = False
        self._google_search_cooldown = None
        self._pending_recycle = None
        self._pending_click = None
        self._pending_enter = None
        self._pending_agent = None
        self._last_verified_steps = []
        self._enter_until = 0.0
        self._draft_utterance_at = None
        self._app_control = False
        self._agent_backend = "agy"
        self._agent_model = "gemini-4-hydrogen-low"
        self._agent_effort = "low"
        self._agent_primary = False
        self._agent_has_turn = False
        self._last_scroll = None
        self._muted = False
        self._voice_open = False
        self._provider_activity = False
        self._denied = set()
        self._plan = None
        self._reset_plan_turn()
        self._plan_key = ""
        self._api_key = ""
        self._plan_review = LivePlanReview(self)
        self._plan_review.finished.connect(self._reviewed_plan)
        self._file_until = 0.0
        self._confirmation_at = self._utterance_at = 0.0
        self._display_status = ""
        self._feedback = ""
        self._feedback_timer = QTimer(self, interval=3600, singleShot=True)
        self._feedback_timer.timeout.connect(self._clear_feedback)
        self._idle_bubble = QTimer(self, interval=6000, singleShot=True)
        self._idle_bubble.timeout.connect(self._park_idle_bubble)
        self._device_refresh = QTimer(self, interval=180, singleShot=True)
        self._device_refresh.timeout.connect(self._refresh_audio_devices)
        self._dismiss_status = QTimer(self, interval=6000, singleShot=True)
        self._dismiss_status.timeout.connect(self._hide_status)
        self._jobs = {}
        self._waiting = {}
        self._waiting_timer = QTimer(self, interval=80)
        self._waiting_timer.timeout.connect(self._advance)
        self.capture_requested.connect(self._capture_monitor_for_agent, Qt.ConnectionType.QueuedConnection)
        self.worked.connect(self._complete)

    @property
    def active(self):
        return self._active

    def _reset_plan_turn(self):
        self._plan_rounds = 0
        self._plan_review_retries = 0
        self._plan_recovery_used = 0
        self._turn_errors = 0
        self._plan_follow_up = False
        self._continuation_window = None
        self._inspected_controls = None
        self._turn_clicks = set()
        self._turn_steps = 0
        self._verified_target = None

    def start(self, key, config, tavily):
        if self._thread is not None:
            if not self._active:
                self._start_pending = key, config, tavily
            return
        self._active = True
        self.active_changed.emit(True)
        self._muted = False
        self._voice_open = False
        self._provider_activity = False
        self._feedback_timer.stop()
        self._idle_bubble.stop()
        self._feedback = ""
        self._action_at = 0.0
        self._call_count = 0
        self._capture_focus()
        self._speech = self._reply = ""
        self._new_turn = True
        self._plan_key = key
        self._api_key = key
        self._reset_plan_turn()
        self._file_until = 0.0
        self._confirmation_at = self._utterance_at = 0.0
        self._history = LiveHistory() if config.get("live_remember", False) else None
        self._recorded_turn = False
        self._pending_recycle = None
        self._pending_click = None
        self._pending_enter = None
        self._pending_agent = None
        self._last_verified_steps = []
        self._enter_until = 0.0
        self._draft_utterance_at = None
        self._app_control = bool(config.get("live_app_control", True))
        notch_cfg = getattr(self._notch, "config", None)
        agent_cfg = notch_cfg.get("agent", {}) if isinstance(notch_cfg, dict) else {}
        if isinstance(agent_cfg, dict):
            self._agent_backend = str(agent_cfg.get("backend") or "agy")
            self._agent_model = str(agent_cfg.get("model") or "gemini-4-hydrogen-low")
            self._agent_effort = str(agent_cfg.get("effort") or "low")
            self._agent_primary = self._app_control and bool(agent_cfg.get("primary", False))
        else:
            self._agent_primary = False
        self._agent_has_turn = False
        self._last_scroll = None
        self._window = self._edit = self._file = None
        self._named_destination = False
        self._pending_urls = {}
        self._seen = {}
        self._performed = set()
        self._denied.clear()
        self._research = Research(tavily) if tavily else None
        self._tavily = bool(tavily)
        cooldown = self._google_search_cooldown
        self._google_search_limited = bool(not tavily and cooldown and cooldown[0] == hash(key)
                                           and time.monotonic() < cooldown[1])
        headphones = bool(config.get("live_headphones", False))
        if self._bubble is None:
            self._bubble = LiveBubble(self, self._notch)
        bubble = self._bubble
        self._dismiss_status.stop()
        bubble.clear_caption()
        bubble.setToolTip("Gemini receives audio during this conversation")
        self._status("Connecting")
        bubble.present()

        from PySide6.QtMultimedia import QMediaDevices

        if self._devices is None:
            self._devices = QMediaDevices(self)
            self._devices.audioInputsChanged.connect(self._queue_device_refresh)
            self._devices.audioOutputsChanged.connect(self._queue_device_refresh)
        self._thread = thread = QThread(self)
        worker = self._worker = LiveConversation(
            key, declarations(tavily, app_control=self._app_control, planned_only=True,
                              agent_primary=self._agent_primary),
            headphones=headphones, google_search=not (tavily or self._google_search_limited),
            roman=config.get("output_script") == "roman",
            idle_minutes=config.get("live_idle_minutes") if config.get("live_idle_minutes") in (1, 3, 5) else 3,
            input_id=bytes(self._devices.defaultAudioInput().id()),
            output_device=self._devices.defaultAudioOutput(),
            history=self._history.exchanges if self._history is not None else (),
            agent_primary=self._agent_primary)
        worker.moveToThread(thread)
        self.send_audio_devices.connect(worker.update_audio_devices)
        thread.started.connect(worker.start, Qt.ConnectionType.QueuedConnection)
        self.stop_worker.connect(worker.stop)
        self.mute_worker.connect(worker.mute)
        self.send_response.connect(worker.respond)
        self.send_image.connect(worker.share_image)
        self.send_image_response.connect(worker.respond_with_image)
        worker.status.connect(self._status)
        worker.input_level.connect(bubble._avatar.mic_level)
        worker.output_level.connect(bubble._avatar.voice_level)
        worker.audio_mode.connect(self._audio_mode)
        worker.search_limited.connect(self._search_limited)
        worker.caption.connect(self._caption)
        worker.speech_started.connect(self._speech_started)
        worker.voice_activity.connect(self._voice_activity)
        worker.tool_calls.connect(self._calls)
        worker.tools_cancelled.connect(self._cancel_ids)
        worker.interrupted.connect(self._interrupted)
        worker.turn_complete.connect(self._turn_complete)
        worker.connection_reset.connect(self._reset_connection)
        worker.sources.connect(self._show_sources)
        worker.usage.connect(self._audio_usage)
        worker.finished.connect(self._worker_finished)
        worker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        # The worker owns native audio and timers. Its thread must delete it before
        # the GUI can drop the last Python reference.
        thread.finished.connect(worker.deleteLater, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._thread_finished)
        thread.start()

    @Slot()
    def clear_history(self):
        if self._history is None:
            return
        try:
            self._history.clear()
        except OSError:
            self._status("Couldn’t clear saved conversation")
            return
        self.hang_up()

    @Slot()
    def _queue_device_refresh(self):
        if self._active:
            self._device_refresh.start()

    @Slot()
    def _refresh_audio_devices(self):
        if self._active:
            self.send_audio_devices.emit(bytes(self._devices.defaultAudioInput().id()), self._devices.defaultAudioOutput())

    @Slot()
    def _hide_status(self):
        if not self._active and self._bubble is not None:
            self._bubble.hide()

    @Slot(str)
    def _audio_mode(self, mode):
        if self._active:
            suffix = "\nGoogle Search quota reached" if self._google_search_limited else ""
            self._bubble.setToolTip(mode + suffix)

    @Slot()
    def _search_limited(self):
        if not self._active:
            return
        self._google_search_cooldown = hash(self._plan_key), time.monotonic() + _GOOGLE_SEARCH_COOLDOWN
        self._google_search_limited = True
        self._bubble.setToolTip("Google Search quota reached. Add a Tavily key in Voice typing settings for web search.")

    @Slot(float, float)
    def _audio_usage(self, sent, received):
        _LOG.debug("Live session audio %.1f seconds sent, %.1f seconds received", sent, received)

    @Slot()
    def share_area(self):
        if not self._active or self._picker is not None:
            return
        screen = QGuiApplication.screenAt(QCursor.pos()) or self._notch.screen()
        self._bubble.hide()
        picker = self._picker = RegionPicker(self._notch, screen)
        picker.setWindowTitle("Share screen area with Gemini")
        picker.area_selected.connect(lambda area: self._area_chosen(picker, screen.name(), area))
        picker.rejected.connect(self._area_cancelled)
        picker.show()
        picker.activateWindow()

    def _area_chosen(self, picker, display, area):
        if picker is not self._picker:
            return
        self._picker = None
        picker.accept()
        session = self._thread
        QTimer.singleShot(60, self, lambda: self._share_crop(session, display, area))

    def _share_crop(self, session, display, area):
        if not self._active or self._thread is not session:
            return
        try:
            image, _ = screen_snapshot(display)
        except (OSError, WindowsError):
            image = None
        if image is None or image.isNull() or not image.rect().contains(area):
            self._status("Couldn’t capture the selected area")
        else:
            encoded = live_jpeg(image.copy(area))
            if encoded:
                self.send_image.emit(encoded)
                self._status("Area shared · Ask about it")
            else:
                self._status("Couldn’t prepare the selected area")
        self._bubble.present()

    def _look_at_screen(self, call):
        window = self._window or self._foreground
        if self._picker is not None or window is None:
            self._result(call, {"error": "focus_a_window_first"})
            return
        session = self._thread
        display = call.args["target"] == "display"
        call.deadline = time.monotonic() + 2
        self._jobs[call.id] = call
        self._bubble.hide()

        def capture():
            if self._jobs.get(call.id) is not call:
                return
            del self._jobs[call.id]
            if not self._active or self._thread is not session:
                return
            if call.cancelled.is_set():
                self._bubble.present()
                self._advance()
                return
            try:
                image = visible_window_snapshot(window, display=display, mask=self._notch.frameGeometry())
                encoded = live_jpeg(image)
            except (OSError, WindowsError):
                encoded = b""
            finally:
                self._bubble.present()
            if encoded:
                result = {"view": call.args["target"], "shared": True}
                if self._plan is not None and self._plan.current is call:
                    self._plan.image = encoded
                    self._result(call, result)
                else:
                    response = {"id": call.id, "name": call.name, "response": result}
                    self.send_image_response.emit(encoded, response)
            else:
                self._status("View unavailable")
                self._result(call, {"error": "window_changed_or_capture_unavailable"})
            self._advance()

        QTimer.singleShot(60, self, capture)

    @Slot()
    def _area_cancelled(self):
        self._picker = None
        if self._active:
            self._bubble.present()

    def _capture_focus(self):
        self._focus = native._focused_window()
        self._foreground = foreground_window()

    def _park_idle_bubble(self):
        working = any(not call.cancelled.is_set() for call in self._jobs.values())
        if self._active and self._bubble is not None and not (self._voice_open or working or self._waiting
                                                              or self._plan or self._bubble.pinned or self._picker):
            self._bubble.hide()

    @Slot(str)
    def _status(self, text):
        if self._bubble is None or not self._active:
            return
        self._display_status = text
        if text == "Listening":
            if not self._idle_bubble.isActive():
                self._idle_bubble.start()
        else:
            self._idle_bubble.stop()
            if not self._bubble.isVisible():
                self._bubble.present()
            if text.startswith("Confirm "):
                self._idle_bubble.start()
        self._bubble.show_status(self._feedback if self._feedback and text in {"Listening", "Speaking"} else text)
        self._bubble.avatar_state({"Listening": "listen", "Speaking": "talk", "Connecting": "think",
                                   "Reconnecting": "think", "Working": "think", "Searching": "think",
                                   "Checking request": "think"}.get(text, "idle"))

    @Slot()
    def _clear_feedback(self):
        if self._feedback:
            self._feedback = ""
            self._status(self._display_status)

    @Slot()
    def _speech_started(self):
        if self._active and not self._muted and not self._voice_open:
            self._idle_bubble.stop()
            if self._bubble is not None and not self._bubble.isVisible() and self._picker is None:
                self._bubble.present()
            self._capture_focus()

    @Slot(bool)
    def _voice_activity(self, speaking):
        if self._active and not self._muted:
            self._provider_activity = True
            if speaking and self._voice_open:
                return
            self._voice_open = speaking
            if speaking:
                self._idle_bubble.stop()
                if not self._bubble.isVisible() and self._picker is None:
                    self._bubble.present()
                self._feedback_timer.stop()
                self._clear_feedback()
                self._capture_focus()
                self._cancel_all(reply=False, keep_agent=True)
                self._speech = self._reply = ""
                self._new_turn = True
            else:
                self._advance()

    @Slot(str, str)
    def _caption(self, speaker, text):
        if not self._active:
            return
        if speaker == "You":
            if self._muted:
                return
            if self._new_turn:
                self._utterance_at = time.monotonic()
                self._speech = self._reply = ""
                self._performed.clear()
                self._denied.clear()
                self._window = None
                self._named_destination = False
                self._reset_plan_turn()
                if time.monotonic() >= self._file_until:
                    self._file = None
                self._call_count = 0
                self._recorded_turn = False
                self._new_turn = False
            self._speech = self._merge_caption(self._speech, text)
            self._action_at = time.monotonic()
            phrase = desktop.words(self._speech)
            if phrase in {"no", "no thanks", "cancel"} or phrase.startswith(("no ", "don t ", "do not ")):
                self._pending_recycle = self._pending_click = self._pending_enter = self._pending_agent = None
            if phrase in {"hang up", "stop listening", "end the session", "bye poppy"}:
                self.hang_up()
                return
            if phrase in {"stop", "stop working", "cancel that", "cancel task"}:
                self._pending_recycle = None
                self._pending_click = None
                self._pending_enter = None
                self._pending_agent = None
                self._cancel_all(reply=True)
                self._speech = ""
                self._status("Task canceled")
            shown = self._speech
        else:
            self._reply = self._merge_caption(self._reply, text)
            shown = self._reply
        self._bubble.show_caption(speaker, shown)
        self._advance()

    @staticmethod
    def _merge_caption(prior, fragment):
        fragment = fragment.strip()
        if not prior or fragment.startswith(prior):
            return fragment
        if prior.endswith(fragment):
            return prior
        return (prior + " " + fragment)[-2400:]

    @Slot()
    def _turn_complete(self):
        if (self._history is not None and not self._voice_open
                and self._history.record(self._speech, self._reply, replace=self._recorded_turn)):
            self._recorded_turn = True
        working = self._plan is not None or self._waiting or any(not job.cancelled.is_set() for job in self._jobs.values())
        if not self._provider_activity and not working:
            self._new_turn = True
        if working:
            self._status("Working")
        elif self._display_status == "Listening":
            if not self._idle_bubble.isActive():
                self._idle_bubble.start()

    @Slot()
    def _interrupted(self):
        self._cancel_all(reply=False, keep_agent=True)
        if not self._voice_open:
            self._new_turn = True
            self._speech = ""

    @Slot()
    def _reset_connection(self):
        self._voice_open = False
        self._provider_activity = False
        self._pending_recycle = None
        self._pending_click = None
        self._pending_enter = None
        self._pending_agent = None
        self._last_verified_steps = []
        self._enter_until = 0.0
        self._last_scroll = None
        self._file = None
        self._file_until = 0.0
        self._interrupted()
        self._focus = self._foreground = self._window = None

    @Slot(bool)
    def toggle_mute(self, muted):
        if self._active:
            self._muted = muted
            if muted:
                self._cancel_all(reply=True)
                self._pending_enter = None
                self._speech = ""
                self._voice_open = False
            self.mute_worker.emit(muted)

    @Slot(list)
    def _calls(self, calls):
        if not self._active:
            return
        for raw in calls[:16]:
            if not isinstance(raw, dict):
                continue
            identifier, name = raw.get("id"), raw.get("name")
            if (not isinstance(identifier, str) or not 0 < len(identifier) <= 256
                    or not isinstance(name, str) or identifier in self._seen or identifier in self._jobs
                    or identifier in self._waiting or self._plan is not None and identifier == self._plan.call.id):
                continue
            if len(self._seen) == _RECENT_CALLS:
                del self._seen[next(iter(self._seen))]
            self._seen[identifier] = None
            supplied = raw.get("args", {})
            args = (plan_steps(supplied, self._tavily, self._app_control) if name == "plan_actions"
                    else arguments(name, supplied, self._tavily))
            call = Call(identifier, name, args, Event(), time.monotonic() + (6 if name == "plan_actions" else 3))
            if args is None or len(self._waiting) + len(self._jobs) >= 6:
                if args is None:
                    if name == "plan_actions" and isinstance(supplied, dict) and isinstance(supplied.get("steps"), list):
                        schema = [
                            (step.get("tool"), sorted(step.get("args").keys()))
                            if isinstance(step, dict) and isinstance(step.get("args"), dict)
                            else type(step).__name__
                            for step in supplied["steps"][:8]
                        ]
                    else:
                        schema = sorted(supplied.keys()) if isinstance(supplied, dict) else type(supplied).__name__
                    _LOG.info("Rejected tool schema %s: %s", name, schema)
                self._result(call, {"error": "invalid_or_excess_tool_call", "do_not_retry": True})
            else:
                self._waiting[identifier] = call
        self._advance()

    def _advance(self):
        if not self._active:
            return
        now = time.monotonic()
        for job in tuple(self._jobs.values()):
            if (job.name == "run_desktop_task" and not job.cancelled.is_set()
                    and native._user32().GetAsyncKeyState(0x1B) < 0):
                job.cancelled.set()
                self._result(job, {"error": "cancelled", "do_not_retry": True})
            if now >= job.deadline and not job.cancelled.is_set():
                job.cancelled.set()
                online = job.name in {"search_web", "extract_page", "get_weather"}
                self._result(job, {"error": "provider_request_timed_out" if online else "tool_timed_out",
                                   "do_not_retry": not TOOLS[job.name].background})
        foreground_busy = any(not TOOLS[job.name].background for job in self._jobs.values())
        plan_waiting = any(call.name == "plan_actions" for call in self._waiting.values())
        for identifier, call in list(self._waiting.items()):
            if self._waiting.get(identifier) is not call:
                continue
            if call.name == "plan_actions":
                if not foreground_busy:
                    self._consider_plan(call, now)
                elif now >= call.deadline:
                    self._waiting.pop(identifier)
                    self._result(call, {"error": "previous_action_busy", "do_not_retry": True})
                continue
            is_confirmation = (call.name in {"confirm_click", "confirm_recycle"}
                               or call.name == "press_enter" and call.args["operation"] == "confirm")
            if (self._plan_rounds or plan_waiting) and call.name != "end_session" and not is_confirmation:
                self._waiting.pop(identifier)
                self._result(call, {
                    "error": "one_plan_per_request", "do_not_retry": True,
                    "instruction": "Stop calling tools for this turn and speak a brief reply to the user now.",
                })
                continue
            if len(self._jobs) >= 3 or foreground_busy and not TOOLS[call.name].background:
                if now >= call.deadline:
                    del self._waiting[identifier]
                    self._result(call, {"error": "previous_action_busy", "do_not_retry": True})
                continue
            request = step_signature(call.name, call.args)
            if request in self._denied:
                self._waiting.pop(identifier)
                self._result(call, {"error": "already_rejected_in_this_turn", "do_not_retry": True})
                continue
            allowed = not (self._muted or self._voice_open) and now - self._action_at < 35 and self._allows_call(call)
            if not allowed and now < call.deadline:
                continue
            self._waiting.pop(identifier)
            if not allowed:
                error = "voice_request_not_heard" if not self._speech or self._voice_open else "voice_request_did_not_match_tool"
                self._denied.add(request)
                self._result(call, {"error": error, "do_not_retry": True})
                continue
            if self._call_count >= 12:
                self._result(call, {"error": "turn_tool_limit", "do_not_retry": True})
                continue
            self._call_count += 1
            mutating = call.name in {"insert_text", "revise_text", "undo_edit", "open_app", "open_page",
                                     "switch_window", "open_file", "poppy_tab", "focus_timer", "switch_browser_tab",
                                     "scroll_window", "media_playback", "close_window", "move_pointer",
                                     "confirm_recycle", "look_at_screen", "system_volume", "system_brightness",
                                     "sticky_note", "clean_copied_link", "act_in_app", "confirm_click", "press_enter",
                                     "tab_action", "run_desktop_task"}
            effect = ("edit" if call.name in {"insert_text", "revise_text", "undo_edit"} else
                      call.name if call.name == "look_at_screen" else
                      (call.name, call.args["operation"]) if call.name == "tab_action" else request)
            if mutating and effect in self._performed:
                self._result(call, {"error": "already_attempted_in_this_turn", "do_not_retry": True})
                continue
            if mutating:
                self._performed.add(effect)
            self._dispatch(call)
            if not self._active:
                return
            foreground_busy |= not TOOLS[call.name].background and identifier in self._jobs
        if self._waiting or any(not job.cancelled.is_set() for job in self._jobs.values()):
            if not self._waiting_timer.isActive():
                self._waiting_timer.start()
        else:
            self._waiting_timer.stop()

    def _allows_call(self, call):
        is_enter = call.name == "press_enter" and call.args["operation"] == "confirm"
        if call.name == "press_enter" and self._explicit_enter(settle=False):
            return self._explicit_enter()
        pending = {
            "confirm_click": self._pending_click,
            "confirm_recycle": self._pending_recycle,
            "confirm_agent_task": self._pending_agent,
        }.get(call.name)
        if is_enter:
            pending = self._pending_enter
        if pending is not None:
            if self._utterance_at < self._confirmation_at:
                return False
            if time.monotonic() < pending[1] and confirmation(self._speech, call.name):
                return True
        return local_permission(call.name, call.args, self._speech, prior_urls=self._pending_urls, prior_file=self._file)

    def _explicit_enter(self, *, settle=True):
        now = time.monotonic()
        return (self._draft_utterance_at is not None and self._draft_utterance_at < self._utterance_at
                and self._edit is not None and now < self._enter_until and (not settle or now - self._action_at >= 0.22)
                and explicit_draft_submit(self._speech))

    def _consider_plan(self, call, now):
        may_plan = not self._plan_rounds or self._plan_follow_up
        if may_plan and (self._muted or self._voice_open or not self._speech
                         or not 0.22 <= now - self._action_at < 35) and now < call.deadline:
            return
        self._waiting.pop(call.id, None)
        if not may_plan or self._performed:
            self._result(call, {
                "error": "one_plan_per_request", "do_not_retry": True,
                "instruction": "Stop calling tools for this turn and speak a brief reply to the user now.",
            })
            return
        if self._muted or self._voice_open or not self._speech or now - self._action_at >= 35:
            self._result(call, {"error": "voice_request_not_heard", "do_not_retry": True})
            return
        steps = call.args["steps"]
        if len(steps) == 1 and steps[0]["tool"] == "move_pointer":
            corner = spoken_pointer_corner(self._speech, standalone=True)
            if corner:
                steps = [{"tool": "move_pointer", "args": {"direction": corner}}]
        if advice_or_denial(self._speech) and any(step["tool"] not in _PLAN_OBSERVATIONS for step in steps):
            self._result(call, {"error": "plan_does_not_match_request", "do_not_retry": True})
            return
        if self._turn_steps + len(steps) > _MAX_PLAN_ACTIONS:
            self._result(call, {"error": "turn_tool_limit", "do_not_retry": True})
            return
        if self._continuation_window is not None:
            if foreground_window() != self._continuation_window:
                self._plan_follow_up = False
                self._result(call, {"error": "continuation_window_changed", "do_not_retry": True})
                return
            allowed_continuation = {
                "act_in_app", "click_visual", "press_shortcut", "insert_text", "press_enter",
                "tab_action", "scroll_window", "media_playback", "open_app", "switch_window",
                "read_window", "save_recipe", "run_recipe", "prepare_agent_task",
            }
            for step in steps:
                name, args = step["tool"], step["args"]
                if not (name in allowed_continuation or name == "look_at_screen" and args["target"] == "window"):
                    self._plan_follow_up = False
                    self._result(call, {"error": "continuation_scope_changed", "do_not_retry": True})
                    return
        self._turn_steps += len(steps)
        self._plan_rounds += 1
        self._plan_follow_up = False
        self._pending_recycle = self._pending_click = self._pending_enter = self._pending_agent = None
        plan = self._plan = SpokenPlan(call, self._speech, deque(steps))
        if (locally_proven_plan(self._speech, steps)
                or len(steps) == 1 and steps[0]["tool"] == "press_enter" and self._explicit_enter()):
            plan.locally_verified = True
            QTimer.singleShot(0, self, lambda: self._advance_plan(plan))
            return
        self._status("Checking request")
        self._review_steps(plan, steps)

    def _review_steps(self, plan, steps):
        options = {"verified_target": self._verified_target} if self._verified_target else {}
        self._plan_review.start(self._plan_key, plan.speech, steps, **options)

    @Slot(object, str)
    def _reviewed_plan(self, approved, error):
        plan = self._plan
        if plan is None or plan.call.cancelled.is_set() or not self._active:
            return
        if plan.speech != self._speech:
            if plan.review_retried or not self._speech or self._voice_open:
                self._finish_plan("voice_request_changed")
            else:
                plan.review_retried = True
                plan.speech = self._speech
                self._review_steps(plan, list(plan.steps))
        elif approved is not True:
            if error and all(step["tool"] in _PLAN_OFFLINE_CHECKS
                             and local_permission(step["tool"], step["args"], plan.speech,
                                                  prior_urls=self._pending_urls, prior_file=self._file)
                             for step in plan.steps):
                self._advance_plan(plan)
            else:
                self._finish_plan(error or "plan_does_not_match_request")
        else:
            self._advance_plan(plan)

    def _advance_plan(self, plan):
        if plan is not self._plan or plan.current is not None or not self._active or plan.call.cancelled.is_set():
            return
        if not plan.steps:
            self._finish_plan()
            return
        step = plan.steps.popleft()
        name, args = step["tool"], step["args"].copy()
        if name == "move_pointer" and not pointer_matches_destination(plan.speech, args["direction"]):
            self._finish_plan("plan_does_not_match_request")
            return
        if self._continuation_window is not None and foreground_window() != self._continuation_window:
            self._finish_plan("continuation_window_changed")
            return
        if (self._continuation_window is not None and name == "insert_text"
                and plan.editor_target is None and self._window != self._continuation_window):
            self._finish_plan("focus_an_editable_field")
            return
        if name in {"open_app", "switch_window", "tab_action", "open_page", "open_file"}:
            plan.editor_target = None
            self._inspected_controls = None
        if name == "act_in_app" and (self._continuation_window is not None or self._inspected_controls is not None):
            label = desktop.words(args["label"])
            inspected = self._inspected_controls or ()
            if label not in inspected and not any(label in item for item in inspected):
                self._finish_plan("control_not_in_inspection")
                return
            if args.get("operation") not in {"focus", "point"}:
                signature = (self._window or self._foreground, label)
                if signature in self._turn_clicks:
                    self._finish_plan("already_attempted_in_this_turn")
                    return
                self._turn_clicks.add(signature)
                self._inspected_controls = set()
        if name == "run_recipe":
            saved = self._load_recipes().get(desktop.words(args["name"]))
            validated = plan_steps({"steps": saved["steps"]}, self._tavily, self._app_control) if saved else None
            if validated is None:
                self._finish_plan("recipe_not_found")
                return
            self._continuation_window = None
            plan.steps.extendleft(reversed(validated["steps"]))
            QTimer.singleShot(0, self, lambda: self._advance_plan(plan))
            return
        if name == "open_file":
            if self._file is None or time.monotonic() >= self._file_until:
                self._finish_plan("file_unavailable")
                return
            if args["file_id"] == "@last":
                args["file_id"] = self._file[0]
        plan.executed_steps.append({"tool": name, "args": args})
        call = Call(uuid4().hex, name, args, Event(), time.monotonic() + 12)
        plan.current = call
        self._dispatch(call)
        self._advance()

    @staticmethod
    def _recipes_path():
        return data_path("live-recipes.json")

    def _load_recipes(self):
        try:
            raw = json.loads(self._recipes_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_recipe_entry(self, name, steps):
        key = desktop.words(name)
        if not key:
            return None
        validated = plan_steps({"steps": steps}, self._tavily, self._app_control)
        if validated is None:
            return None
        recipes = self._load_recipes()
        recipes[key] = {"name": name[:60], "steps": validated["steps"]}
        if len(recipes) > 40:
            for oldest in list(recipes)[:len(recipes) - 40]:
                recipes.pop(oldest, None)
        try:
            write_json(self._recipes_path(), recipes)
        except OSError:
            return None
        return validated["steps"]

    def _finish_plan(self, error="", *, reply=True, fallback_window=None):
        plan, self._plan = self._plan, None
        if plan is None:
            return
        self._plan_review.cancel()
        if plan.current is not None:
            plan.current.cancelled.set()
        if reply:
            result = {"steps": plan.receipts, "steps_remaining": len(plan.steps)}
            if not error and fallback_window is None and plan.executed_steps:
                clean_steps = [
                    step for step in plan.executed_steps
                    if step["tool"] not in {
                        "save_recipe", "run_recipe", "prepare_agent_task", "prepare_recycle",
                        "confirm_click", "confirm_recycle", "confirm_agent_task",
                    } and not (step["tool"] == "press_enter" and step["args"].get("operation") == "confirm")
                ]
                if clean_steps:
                    self._last_verified_steps = clean_steps
            if error:
                if (
                    error in {"plan_review_unavailable", "plan_review_rate_limited", "plan_review_timed_out"}
                    and not plan.receipts
                    and self._plan_review_retries < 1
                ):
                    self._plan_review_retries += 1
                    self._plan_rounds = max(0, self._plan_rounds - 1)
                    self._turn_steps = max(0, self._turn_steps - len(plan.steps))
                elif (
                    error in {"window_not_found", "browser_tabs_unavailable", "control_lookup_limited",
                              "control_not_found", "ambiguous_window"}
                    and self._plan_recovery_used < 1
                    and not any(step.get("verified") or step.get("requested") or step.get("typed") for step in plan.receipts)
                ):
                    self._plan_recovery_used += 1
                    self._plan_rounds = max(0, self._plan_rounds - 1)
                    self._turn_steps = max(0, self._turn_steps - len(plan.steps))
                result.update(error=error, do_not_retry=True)
                if plan.receipts and plan.receipts[-1].get("error") == error:
                    result["failed_tool"] = plan.receipts[-1]["tool"]
            elif fallback_window is not None:
                self._continuation_window = fallback_window
                self._plan_follow_up = True
                result["may_continue"] = True
                result["hint"] = "Control not found via UIA; use click_visual on the attached window image or press_shortcut."
            elif not plan.steps and plan.receipts:
                last = plan.receipts[-1]
                target = None
                needs_inspection = last["tool"] == "act_in_app" and last.get("requested") and self._inspected_controls == set()
                if last["tool"] == "read_window":
                    target = plan.inspected_window
                elif needs_inspection:
                    target = plan.inspected_window or self._continuation_window
                elif last["tool"] in {"open_app", "switch_window"} and last.get("verified") and not plan.locally_verified:
                    target = self._window
                elif last["tool"] == "look_at_screen" and (self._window or self._continuation_window):
                    target = self._window or self._continuation_window
                elif last["tool"] in {"click_visual", "press_shortcut"} and last.get("requested"):
                    target = self._window or self._continuation_window or self._foreground
                if target and self._plan_rounds < _MAX_DESKTOP_ROUNDS and self._turn_steps < _MAX_PLAN_ACTIONS:
                    self._continuation_window = target
                    self._plan_follow_up = True
                    result["may_continue"] = True
                    if needs_inspection:
                        result["next_step_if_needed"] = {"tool": "read_window", "args": {"detail": "controls"}}
                elif self._plan_rounds == 1 and all(step["tool"] in _PLAN_OBSERVATIONS for step in plan.receipts):
                    self._plan_follow_up = True
                    result["may_continue"] = True
            if plan.image and not error:
                self.send_image_response.emit(plan.image, {"id": plan.call.id, "name": plan.call.name, "response": result})
            else:
                self._result(plan.call, result)

    def _dispatch(self, call):
        name, args = call.name, call.args
        if name == "end_session":
            self.hang_up()
            return
        if name == "look_at_screen":
            self._look_at_screen(call)
            return
        if name == "pin_avatar":
            corner = args["corner"]
            saved = self._bubble._set_avatar_corner(None if corner == "follow" else corner)
            self._result(call, {"verified": True, "position": corner} if saved else {"error": "avatar_position_not_saved"})
            return
        if name == "find_file":
            self._file = None
            self._file_until = 0.0
        if name == "sticky_note":
            note = self._notch._tear_off_sticky_note(args["text"])
            self._result(call, {"verified": True, "saved": True} if note.save_note() else {"error": "note_not_saved"})
            return
        if name == "screen_time":
            manager = self._notch.screentime
            if args.get("app"):
                app = args["app"]
                if desktop.words(app) in {"vscode", "vs code"}:
                    app = "Visual Studio Code"
                matches = [(label, seconds) for label, seconds, _ in manager.get_top_apps(100)
                           if desktop.mentioned(app, label)]
                self._result(call, {"apps": [{"app": label, "seconds_today": seconds} for label, seconds in matches[:5]]})
            else:
                self._result(call, {"seconds_today": manager.get_today_seconds()})
            return
        if name == "calendar_today":
            today = date.today().isoformat()
            events = self._notch.tab_calendar.events.get(today, [])
            self._result(call, {"date": today, "events": [item["title"][:180] for item in events[:20]
                                                          if isinstance(item, dict) and isinstance(item.get("title"), str)]})
            return
        if name == "clean_copied_link":
            clipboard = QGuiApplication.clipboard()
            data = clipboard.mimeData()
            original = data.text() if data and data.hasText() and not (data.hasImage() or data.hasUrls() or data.hasHtml()) else ""
            cleaned = clean_clipboard_link(original) if original and len(original) <= 8192 else None
            if cleaned and clipboard.text() == original:
                clipboard.setText(cleaned)
                self._result(call, {"verified": clipboard.text() == cleaned})
            else:
                self._result(call, {"error": "no_cleanable_text_link"})
            return
        if name == "current_track":
            self._result(call, self._notch.media_manager.current_track() or {"error": "no_active_media"})
            return
        if name == "system_brightness":
            self._set_brightness(call)
            return
        if name in APP_CONTROL and not self._app_control:
            self._result(call, {"error": "app_control_disabled"})
            return
        if name in {"insert_text", "revise_text", "undo_edit"}:
            self._enter_until = 0.0
        if name == "save_recipe":
            if not self._last_verified_steps:
                self._result(call, {"error": "no_recent_workflow"})
                return
            saved = self._save_recipe_entry(args["name"], self._last_verified_steps)
            self._result(call, {"verified": True, "saved_recipe": args["name"], "steps": len(saved)} if saved
                         else {"error": "no_recent_workflow"})
            return
        if name == "run_recipe":
            self._result(call, {"error": "recipe_not_found"})
            return
        if name == "switch_agent_model":
            requested_backend = args.get("backend")
            if requested_backend == "live":
                self._agent_primary = False
                backend = self._agent_backend
            else:
                backend = requested_backend or self._agent_backend
                if requested_backend in {"agy", "gemini", "claude", "auto"}:
                    self._agent_primary = True
            model = _normalize_agent_model(args["model"]) if args.get("model") else self._agent_model
            effort = args.get("effort") or self._agent_effort
            self._agent_backend, self._agent_model, self._agent_effort = backend, model, effort
            notch_cfg = getattr(self._notch, "config", None)
            if isinstance(notch_cfg, dict):
                agent_cfg = notch_cfg.setdefault("agent", {})
                if isinstance(agent_cfg, dict):
                    agent_cfg.update(backend=backend, model=model, effort=effort, primary=self._agent_primary)
                try:
                    write_json(data_path("config.json"), notch_cfg)
                except OSError:
                    pass
            if self._bubble is not None:
                self._feedback = (
                    "Switched to Gemini Live mode" if requested_backend == "live"
                    else f"Agent: {backend} · {model} ({effort})"
                )
                self._feedback_timer.start(3600)
                self._bubble.show_status(self._feedback)
            self._result(call, {"verified": True, "backend": backend, "model": model, "effort": effort,
                                "primary": self._agent_primary})
            return
        if name == "prepare_agent_task":
            self._pending_agent = self._pending_recycle = self._pending_click = self._pending_enter = None
            try:
                cli = desktop.detect_agent_cli(self._agent_backend)
            except TypeError:
                cli = desktop.detect_agent_cli()
            if cli is None:
                self._result(call, {"error": "agent_cli_unavailable"})
                return
            self._confirmation_at = time.monotonic()
            self._pending_agent = (
                (args["task"], self._agent_backend, self._agent_model, self._agent_effort),
                time.monotonic() + 35,
            )
            self._status(f"Confirm {cli[0]} task")
            self._result(call, {
                "confirmation_required": True, "cli": cli[0], "model": self._agent_model,
                "effort": self._agent_effort, "task": args["task"],
                "warning": "This runs an external AI CLI on your machine. Say confirm to proceed.",
            })
            return
        agent_task = None
        if name == "confirm_agent_task":
            pending, self._pending_agent = self._pending_agent, None
            if pending is None or time.monotonic() >= pending[1]:
                self._result(call, {"error": "no_pending_agent_task"})
                return
            agent_task = pending[0]
        if name in {"insert_text", "revise_text", "undo_edit", "open_app", "switch_window", "tab_action",
                    "act_in_app", "click_visual", "press_shortcut", "confirm_click", "prepare_recycle"}:
            self._pending_enter = None
            self._pending_agent = None
        if name == "press_enter":
            pending, self._pending_enter = self._pending_enter, None
            self._pending_click = None
            now = time.monotonic()
            if self._explicit_enter():
                call.args = {**args, "operation": "confirm"}
                self._enter_until = 0.0
            elif args["operation"] == "confirm":
                if pending is None or now >= pending[1] or pending[0] is not self._edit:
                    self._result(call, {"error": "no_pending_enter"})
                    return
                self._enter_until = 0.0
            elif self._edit is None or now >= self._enter_until:
                self._result(call, {"error": "no_recent_draft"})
                return
        click_target = None
        if name in {"act_in_app", "click_visual", "confirm_click"}:
            pending, self._pending_click = self._pending_click, None
            if name == "confirm_click":
                if pending is None or time.monotonic() >= pending[1] or self._foreground != pending[0][0]:
                    self._result(call, {"error": "no_pending_control"})
                    return
                click_target = pending[0]
        recycle_target = None
        if name == "prepare_recycle":
            self._pending_recycle = None
        if name == "confirm_recycle":
            pending, self._pending_recycle = self._pending_recycle, None
            if pending is None or time.monotonic() >= pending[1]:
                self._result(call, {"error": "no_pending_file_to_recycle"})
                return
            recycle_target = pending[0]
        if name == "poppy_tab":
            tab = next((tab for tab in self._notch._active_tab_names if tab.casefold() == args["tab"].casefold()), None)
            if tab:
                self._open_tab(tab)
            self._result(call, {"requested_tab": tab} if tab else {"error": "tab_disabled"})
            return
        if name == "focus_timer":
            timer = self._notch.pomodoro
            operation = args["operation"]
            if operation != "status":
                getattr(timer, operation)()
            self._result(call, {"verified": True, "seconds_left": timer.remaining_seconds,
                                "running": timer.is_running, "state": timer.state.name})
            return
        if name == "scroll_window":
            import win32api

            x, y = win32api.GetCursorPos()
            target = pointer_window(x, y)
            direction = args["direction"]
            if self._continuation_window is not None and (not target or (target[0], target[2]) != self._continuation_window):
                self._result(call, {"error": "continuation_window_changed"})
                return
            if direction == "same":
                previous = self._last_scroll
                if not previous or previous[0] != target or time.monotonic() - previous[2] > 30:
                    self._result(call, {"error": "ask_for_scroll_direction"})
                    return
                direction = previous[1]
            dispatched = bool(target and target[2] != os.getpid() and send_pointer_action(direction, x, y, target))
            self._last_scroll = (target, direction, time.monotonic()) if dispatched else None
            self._result(call, {"scroll_dispatched": dispatched, "verified": False})
            return
        self._status(
            "Working on screen (Esc to stop)" if (name == "run_desktop_task" and getattr(self, "_api_key", ""))
            else f"Working ({self._agent_model})" if name == "run_desktop_task"
            else "Searching" if name in {"search_web", "extract_page", "get_weather", "find_file"}
            else "Working"
        )
        call.deadline = time.monotonic() + (
            95 if name in {"confirm_agent_task", "run_desktop_task"}
            else 12 if TOOLS[name].background else 9 if name == "open_app" else 6
        )
        self._jobs[call.id] = call
        foreground, focus, window, edit, file = self._foreground, self._focus, self._window, self._edit, self._file
        if (name == "insert_text" and window is None and not self._named_destination
                and not needs_opened_editor(self._speech)
                and self._plan is not None and self._plan.receipts):
            window = foreground
        if name in {"open_app", "switch_window"}:
            self._named_destination = True
        if (name in {"insert_text", "revise_text", "undo_edit"} and window is None
                and (self._named_destination or self._plan is None and needs_opened_editor(self._speech))):
            self._jobs.pop(call.id)
            self._result(call, {"error": "requested_destination_not_focused"})
            return
        if name == "run_desktop_task" and self._api_key:
            # Ground delegated actions in the user's words, never a model-expanded instruction.
            spoken = self._plan.speech if self._plan else self._speech
            if spoken.strip():
                call.args = {"task": spoken.strip()[:600]}
        research = self._research
        urls = set(self._pending_urls)
        required_editor = self._plan.editor_target if self._plan is not None else None
        started = time.monotonic()

        def run():
            initialized = False
            try:
                import pythoncom

                apartment = (pythoncom.COINIT_MULTITHREADED if name in _UI_AUTOMATION_TOOLS
                             else pythoncom.COINIT_APARTMENTTHREADED)
                try:
                    pythoncom.CoInitializeEx(apartment)
                    initialized = True
                except pythoncom.com_error as error:
                    if error.hresult != -2147417850:  # RPC_E_CHANGED_MODE
                        raise
                result, local = self._run_tool(
                    call, foreground, focus, window, edit, file, research, urls, recycle_target,
                    click_target=click_target, agent_task=agent_task,
                    **({"required_editor": required_editor} if required_editor else {}))
            except Exception as error:
                result, local = {"error": request_failure(error)}, None
                detail = str(error).splitlines()[0][:160] if str(error) else ""
                _LOG.warning("Live tool %s failed (%s: %s)", name, type(error).__name__, detail)
            finally:
                if initialized:
                    pythoncom.CoUninitialize()
            elapsed = (time.monotonic() - started) * 1000
            _LOG.info(
                "Live tool %s done in %.0f ms (cancelled=%s%s)",
                name, elapsed, call.cancelled.is_set(), _safe_log_fields(call.args, result),
            )
            try:
                self.worked.emit(call, result, local)
            except RuntimeError:
                pass

        try:
            Thread(target=run, name=f"Poppy Live {name}", daemon=True).start()
        except RuntimeError:
            del self._jobs[call.id]
            self._result(call, {"error": "tool_unavailable"})

    def _set_brightness(self, call):
        manager = self._notch.bright_ctrl
        if not self._brightness_connected:
            manager.brightness_applied.connect(self._brightness_measured, Qt.ConnectionType.QueuedConnection)
            self._brightness_connected = True
        self._status("Adjusting brightness")
        call.deadline = time.monotonic() + 6
        self._jobs[call.id] = call
        manager.set_brightness(int(call.args["level"]), receipt=call)

    @Slot(object, object)
    def _brightness_measured(self, call, value):
        if value == int(call.args["level"]):
            result = {"verified": True, "percent": value}
        else:
            result = {"error": "brightness_unavailable" if value is None else "brightness_not_verified",
                      "actual_percent": value}
        self._complete(call, result, None)

    def _run_tool(self, call, foreground, focus, window, last_edit, file, research, urls, recycle_target, *,
                  click_target=None, required_editor=None, agent_task=None):
        name, args, cancel = call.name, call.args, call.cancelled
        if cancel.is_set():
            return {"error": "cancelled"}, None
        if name in {"search_web", "extract_page"}:
            return research.call(name, args, cancel, urls), None
        if name == "get_weather":
            return weather(args["city"], args.get("unit", "celsius"), cancel), None
        if name == "system_volume":
            operation = args["operation"]
            if args.get("app"):
                level = int(args["level"]) if operation in {"set", "adjust"} else None
                return apply_app_volume(args["app"], operation, level, cancel), None
            audio = self._notch.audio_ctrl
            if cancel.is_set():
                return {"error": "cancelled"}, None
            if operation == "adjust":
                current = audio.read_volume()
                if current is None or cancel.is_set():
                    return {"error": "volume_unavailable" if current is None else "cancelled"}, None
                args = {**args, "level": str(max(0, min(100, current[0] + int(args["level"]))))}
                operation = "set"
            if operation == "set":
                audio.set_volume(int(args["level"]))
            elif operation in {"mute", "unmute"}:
                audio.set_mute(operation == "mute")
            result = audio.read_volume()
            if result is None:
                return {"error": "volume_unavailable"}, None
            percent, muted = result
            verified = (percent == int(args["level"]) if operation == "set"
                        else muted == (operation == "mute") if operation in {"mute", "unmute"} else True)
            return {"verified": verified, "percent": percent, "muted": muted}, None
        if name == "where_now":
            return desktop.window_context(window or foreground), None
        if name == "list_windows":
            return desktop.list_windows(cancel), None
        if name == "read_window":
            return desktop.live_accessibility.read_window(window or foreground, args["detail"], cancel), None
        if name == "act_in_app":
            if args.get("operation") == "focus":
                target_window = window or foreground
                result, proof = desktop.live_accessibility.click_control(target_window, args["label"], cancel, focus=True)
                if not result.get("verified"):
                    return result, None
                editor = desktop._focused_editor()
                if editor is None or editor.window != target_window:
                    return {"error": "focus_an_editable_field"}, None
                identity, hwnd = proof
                same = editor.target[2] == identity if len(editor.target) == 3 else editor.target[1] == hwnd
                if not same:
                    return {"error": "control_focus_not_verified"}, None
                return result, editor.target
            operation = args.get("operation")
            if operation in {"point", "pointer_click"}:
                return desktop.live_accessibility.click_control(
                    window or foreground, args["label"], cancel, pointer="move" if operation == "point" else "click")
            return desktop.live_accessibility.click_control(window or foreground, args["label"], cancel)
        if name == "click_visual":
            return desktop.click_visual_point(
                window or foreground, int(args["x"]), int(args["y"]), args["description"], cancel,
                button=args.get("button", "left"))
        if name == "press_shortcut":
            return desktop.send_safe_shortcut(window or foreground, args["keys"], cancel), None
        if name == "confirm_click":
            if len(click_target) >= 5 and click_target[2] == "visual":
                return desktop.click_visual_point(
                    click_target[0], click_target[3], click_target[4], click_target[1], cancel,
                    button=click_target[5] if len(click_target) == 6 else "left", approved=click_target)
            return desktop.live_accessibility.click_control(
                click_target[0], click_target[1], cancel, approved=click_target,
                **({"pointer": "click"} if len(click_target) == 5 else {}))
        if name == "run_desktop_task":
            api_key = getattr(self, "_api_key", "")
            if api_key:
                res = computer_use.run_computer_task(
                    args["task"], api_key, cancel,
                    capture_fn=lambda: self._capture_screen_blocking(cancel),
                    media_manager=getattr(getattr(self, "_notch", None), "media_manager", None),
                )
                if res.get("error"):
                    res["do_not_retry"] = True
                return res, None
            res = desktop.run_agent_task(
                args["task"], cancel, backend=self._agent_backend, model=self._agent_model,
                effort=self._agent_effort, desktop_prompt=True, continue_session=self._agent_has_turn,
            )
            if res.get("verified"):
                self._agent_has_turn = True
            return res, None
        if name == "confirm_agent_task":
            if isinstance(agent_task, tuple):
                task, backend, model, effort = agent_task
                try:
                    return desktop.run_agent_task(task, cancel, backend=backend, model=model, effort=effort), None
                except TypeError:
                    return desktop.run_agent_task(task, cancel), None
            return desktop.run_agent_task(agent_task, cancel), None
        if name == "press_enter":
            return desktop.enter_after_edit(last_edit, cancel, confirmed=args["operation"] == "confirm")
        if name == "tab_action":
            return desktop.tab_action(window or foreground, args["operation"], args.get("app"), cancel), None
        if name == "media_playback":
            return self._notch.media_manager.control_playback(args["operation"], args.get("source"), cancel), None
        if name == "open_app":
            return desktop.open_registered_app(args["app"], cancel)
        if name == "switch_window":
            return desktop.switch_window(args["title"], cancel)
        if name == "close_window":
            return desktop.close_window(args["name"], cancel, foreground=foreground), None
        if name == "move_pointer":
            return desktop.move_pointer(args["direction"], cancel), None
        if name == "prepare_recycle":
            return desktop.prepare_recycle(args["name"], args["folder"])
        if name == "confirm_recycle":
            return desktop.recycle_file(recycle_target, cancel), None
        if name == "open_page":
            url = public_url(args["url"])
            if not url or cancel.is_set():
                return {"error": "invalid_page"}, None
            os.startfile(url)
            return {"requested_url": url, "verified": False}, None
        if name in {"list_browser_tabs", "switch_browser_tab"}:
            target = window or foreground
            if not target or target != foreground_window():
                return {"error": "focus_a_browser"}, None
            if name == "switch_browser_tab":
                selected = browser_tabs(target, activate=args["title"], cancelled=cancel)
                return ({"verified": True, "selected_tab": selected[0]} if selected else {
                    "error": "browser_tab_selection_unavailable"}), None
            tabs = browser_tabs(target)
            return ({"verified": True, "tabs": tabs[:30]} if tabs else {
                "error": "browser_tabs_unavailable", "active_window": active_window_title(target)}), None
        if name == "find_file":
            path = find_file(args["folder"], args["name"], cancel)
            if not path:
                return {"error": "file_not_found"}, None
            identifier = uuid4().hex
            return {"verified": True, "file_id": identifier, "name": path.name}, (identifier, path, path.stat())
        if name == "open_file":
            if not file or file[0] != args["file_id"] or not file[1].is_file() or file[1].is_symlink():
                return {"error": "file_unavailable"}, None
            if file[1].stat() != file[2] or cancel.is_set():
                return {"error": "file_changed"}, None
            os.startfile(file[1])
            return {"requested_file": file[1].name, "verified": False}, None
        if name in {"insert_text", "revise_text", "undo_edit"}:
            return desktop.write_editor(name, args.get("text", ""), args.get("expected"), focus, window, last_edit, cancel,
                                        **({"required_editor": required_editor} if required_editor else {}))
        return {"error": "unsupported_tool"}, None

    @Slot(object, object, object)
    def _complete(self, call, result, local):
        if self._jobs.get(call.id) is not call:
            return
        del self._jobs[call.id]
        if not self._active:
            return
        if call.cancelled.is_set():
            self._advance()
            return
        if local is not None:
            if call.name in {"open_app", "switch_window"}:
                self._window = local
                self._verified_target = call.args
            elif call.name in {"insert_text", "revise_text", "undo_edit"}:
                self._edit = local if call.name != "undo_edit" else None
                if self._edit is not None and self._edit.after.strip():
                    self._draft_utterance_at = self._utterance_at
                    self._enter_until = time.monotonic() + 90
            elif call.name == "find_file":
                self._file = local
                self._file_until = time.monotonic() + 90
            elif call.name == "prepare_recycle":
                self._pending_click = self._pending_enter = None
                self._confirmation_at = time.monotonic()
                self._pending_recycle = local, time.monotonic() + 35
                self._status("Confirm recycle")
            elif call.name == "act_in_app" and call.args.get("operation") == "focus":
                if self._plan is not None and self._plan.current is call:
                    self._plan.editor_target = local
                    self._focus = local[:2]
            elif call.name in {"act_in_app", "click_visual"}:
                self._pending_recycle = self._pending_enter = None
                self._confirmation_at = time.monotonic()
                self._pending_click = local, time.monotonic() + 20
                self._status(f"Confirm click · {local[1][:48]}")
            elif call.name == "press_enter":
                self._pending_recycle = self._pending_click = None
                self._confirmation_at = time.monotonic()
                self._pending_enter = local, time.monotonic() + 25
                self._status("Confirm message")
        if result.get("sources"):
            self._show_sources(result["sources"])
        self._result(call, result)
        self._advance()

    @Slot(list)
    def _show_sources(self, sources):
        if not self._active:
            return
        for source in sources:
            url = public_url(source.get("url") or source.get("uri") or "")
            if url and url not in self._pending_urls and len(self._pending_urls) < 24:
                self._pending_urls[url] = str(source.get("title") or url)[:160]

    def _result(self, call, result):
        if self._active:
            if error := result.get("error"):
                name = result.get("failed_tool", call.name)
                _LOG.info("Live result %s: %s", name if name in TOOLS or name == "plan_actions" else "unknown_tool", error)
            plan = self._plan
            if plan is not None and plan.current is call:
                plan.current = None
                plan.receipts.append({"tool": call.name, **result})
                if call.name == "read_window" and call.args.get("detail") == "controls" and result.get("controls"):
                    plan.inspected_window = self._window or self._foreground
                    self._inspected_controls = {desktop.words(item["label"]) for item in result["controls"]
                                                if item.get("label") and item.get("enabled", True)}
                if result.get("error"):
                    if (call.name == "act_in_app"
                            and result["error"] in {"control_not_found", "control_lookup_limited"}
                            and not plan.image and self._plan_rounds < _MAX_DESKTOP_ROUNDS):
                        target_win = self._window or self._continuation_window or self._foreground
                        snapshot = visible_window_snapshot(target_win) if target_win else None
                        if snapshot is not None and not snapshot.isNull():
                            jpeg = live_jpeg(snapshot)
                            if jpeg:
                                plan.image = jpeg
                                self._finish_plan(fallback_window=target_win)
                                return
                    self._finish_plan(result["error"])
                elif result.get("confirmation_required"):
                    self._finish_plan()
                elif plan.steps and call.name in {"open_app", "switch_window", "open_page", "open_file", "tab_action"} and not result.get("verified"):
                    self._finish_plan("destination_not_verified")
                else:
                    delay = 250 if call.name == "act_in_app" and plan.steps and plan.steps[0]["tool"] == "read_window" else 0
                    QTimer.singleShot(delay, self, lambda: self._advance_plan(plan))
                return
            error = result.get("error")
            feedback = _TOOL_FEEDBACK.get(error)
            if error == "tool_timed_out":
                feedback = _ACTION_TIMEOUTS.get(result.get("failed_tool", call.name), feedback)
            if error:
                self._turn_errors += 1
                if self._turn_errors >= 3:
                    feedback = "That kept failing — try rephrasing or saying it again"
            else:
                self._turn_errors = 0
            if feedback and self._bubble is not None:
                self._feedback = feedback
                self._feedback_timer.start(5500 if self._turn_errors >= 3 else 3600)
                if self._turn_errors >= 3 and not self._bubble.isVisible():
                    self._bubble.present()
                self._bubble.show_status(feedback)
            if (self._display_status in {"Working", "Checking request", "Searching", "Adjusting brightness"}
                    and not self._plan and not any(not job.cancelled.is_set() for job in self._jobs.values())):
                self._status("Listening")
            response = {"id": call.id, "name": call.name, "response": result}
            self.send_response.emit(response)

    @Slot(list)
    def _cancel_ids(self, ids):
        for identifier in ids:
            if self._plan is not None and self._plan.call.id == identifier:
                self._finish_plan(reply=False)
            call = self._waiting.pop(identifier, None) or self._jobs.get(identifier)
            if call is not None:
                call.cancelled.set()

    def _cancel_all(self, *, reply, keep_agent=False):
        plan_step = self._plan.current if self._plan is not None else None
        self._finish_plan("cancelled", reply=reply)
        for call in (*self._waiting.values(), *self._jobs.values()):
            if keep_agent and call.id in self._jobs and call.name in {"run_desktop_task", "confirm_agent_task"}:
                continue
            if call is not plan_step and not call.cancelled.is_set():
                call.cancelled.set()
                if reply:
                    self._result(call, {"error": "cancelled", "do_not_retry": True})
        self._waiting.clear()
        self._waiting_timer.stop()

    @Slot()
    def hang_up(self):
        self._start_pending = None
        self._pending_recycle = None
        self._pending_click = None
        self._pending_enter = None
        self._pending_agent = None
        self._last_verified_steps = []
        self._enter_until = 0.0
        self._device_refresh.stop()
        self._feedback_timer.stop()
        self._dismiss_status.stop()
        self._idle_bubble.stop()
        if not self._active:
            if self._bubble:
                self._bubble.hide()
            return
        self._active = False
        self.active_changed.emit(False)
        self._cancel_all(reply=False)
        self._plan_key = ""
        if self._picker is not None:
            self._picker.reject()
        self._bubble.hide()
        self._bubble.clear_caption()
        self.stop_worker.emit()

    @Slot(str)
    def _worker_finished(self, message):
        self._feedback_timer.stop()
        self._idle_bubble.stop()
        self._feedback = ""
        if self._active:
            self._device_refresh.stop()
            self._active = False
            self.active_changed.emit(False)
            self._cancel_all(reply=False)
            if self._picker is not None:
                self._picker.reject()
            self._bubble.clear_caption()
            self._bubble.show_status(message or "Call ended")
            self._bubble.avatar_state("idle")
            self._bubble.present()
            self._dismiss_status.start()
        self._speech = self._reply = ""
        self._plan_key = ""
        self._pending_recycle = None
        self._pending_click = None
        self._pending_enter = None
        self._pending_agent = None
        self._last_verified_steps = []
        self._enter_until = 0.0
        self._edit = self._file = self._window = self._research = None

    @Slot(object)
    def _capture_monitor_for_agent(self, box):
        try:
            screen = None
            fg = foreground_window()
            if fg and fg[0]:
                try:
                    import win32api

                    device = win32api.GetMonitorInfo(win32api.MonitorFromWindow(fg[0], 2))["Device"]
                    screen = next((s for s in QGuiApplication.screens() if s.name().casefold() == device.casefold()), None)
                except Exception:
                    screen = None
            if screen is None and not fg:
                screen = QGuiApplication.primaryScreen()
            if screen is None:
                box["result"] = (b"", None)
                return
            image, bounds = screen_snapshot(screen.name())
            if image.isNull():
                box["result"] = (b"", None)
                return
            if bounds is None or foreground_window() != fg:
                box["result"] = (b"", None)
                return
            if image.width() > 1920 or image.height() > 1920:
                image = image.scaled(1920, 1920, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            if not image.save(buf, "JPEG", 90):
                box["result"] = (b"", None)
                return
            box["result"] = (bytes(ba), bounds)
        except Exception:
            box["result"] = (b"", None)
        finally:
            box["event"].set()

    def _capture_screen_blocking(self, cancel):
        done = Event()
        box = {"event": done, "result": (b"", None)}
        self.capture_requested.emit(box)
        deadline = time.monotonic() + 3.0
        while not done.is_set() and not cancel.is_set() and time.monotonic() < deadline:
            cancel.wait(0.02)
        return box.get("result", (b"", None))

    @Slot()
    def _thread_finished(self):
        thread = self._thread
        thread.wait()
        self._thread = None
        self._worker = None
        thread.deleteLater()
        if self._start_pending is not None:
            args, self._start_pending = self._start_pending, None
            self.start(*args)

    def close(self):
        self.hang_up()
        if self._thread is not None:
            self._thread.wait()
