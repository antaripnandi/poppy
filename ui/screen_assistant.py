"""A screen preview that keeps Gemini answers separate from input approval."""

import time
from pywintypes import error as win_error

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen, QPolygon
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextEdit, QWidget,
)

from poppy.core.actions import needs_screen
from poppy.core.screen_assistant import (
    AssistantRequest, monitor_bounds, pointer_window, screen_snapshot, send_pointer_action,
)
from poppy.ui.components import IconButton
from poppy.ui.cursor_bubble import CursorBubble
from poppy.ui.icons import Icons
from poppy.ui.theme import set_widget_style


class ScreenPreview(QWidget):
    point_selected = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.image = QImage()
        self.box = ()
        self.point = None
        self.setFixedHeight(100)
        self.setAccessibleName("Screen preview. Drag to choose an area, then click to mark a point.")

    def show_image(self, image):
        self.image = image
        self.point = None
        self.box = ()
        self.setVisible(not image.isNull())
        self.update()

    def image_rect(self):
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect(QPoint((self.width() - size.width()) // 2, (self.height() - size.height()) // 2), size)

    def image_point(self, point):
        rect = self.image_rect()
        x = min(max(0, point.x() - rect.x()), rect.width() - 1)
        y = min(max(0, point.y() - rect.y()), rect.height() - 1)
        return QPoint(x * self.image.width() // rect.width(), y * self.image.height() // rect.height())

    def paintEvent(self, event):
        if self.image.isNull():
            return
        rect = self.image_rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(rect, self.image)
        if self.box:
            top, left, bottom, right = self.box
            painter.setPen(QPen(QColor("#54bbff"), 2))
            painter.drawRect(rect.x() + round(left * rect.width() / 1000),
                             rect.y() + round(top * rect.height() / 1000),
                             round((right - left) * rect.width() / 1000),
                             round((bottom - top) * rect.height() / 1000))
        if self.point is not None:
            center = QPoint(rect.x() + round(self.point.x() * rect.width() / self.image.width()),
                            rect.y() + round(self.point.y() * rect.height() / self.image.height()))
            painter.setPen(QPen(QColor("#ffac56"), 2))
            painter.setBrush(QColor("#17202d"))
            painter.drawEllipse(center, 6, 6)

    def mousePressEvent(self, event):
        point = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and not self.image.isNull() and self.image_rect().contains(point):
            self.point = self.image_point(point)
            self.point_selected.emit()
            self.update()


class RegionPicker(QDialog):
    area_selected = Signal(QRect)

    def __init__(self, parent, screen, *, point=False):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Select screen area · Esc to cancel")
        self.setAccessibleName("Click a scroll target." if point else "Drag on screen to select an area.")
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._point = point
        self._origin = self._end = None
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor(15, 22, 25, 24))
            if self._origin is not None and self._end is not None:
                painter.setPen(QPen(QColor("#78ffe2"), 2))
                painter.drawRect(QRect(self._origin, self._end).normalized())
            text = ("Click where to scroll · Esc cancels" if self._point else
                    "Drag over an area · Esc cancels")
            metrics = painter.fontMetrics()
            pill_w = metrics.horizontalAdvance(text) + 28
            pill_h = metrics.height() + 14
            pill = QRect((self.width() - pill_w) // 2, 14, pill_w, pill_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 22, 25, 215))
            painter.drawRoundedRect(pill, pill_h / 2, pill_h / 2)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = self._end = event.position().toPoint()
            self.update()

    def mouseMoveEvent(self, event):
        if self._origin is not None:
            self._end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if self._origin is None or event.button() != Qt.MouseButton.LeftButton:
            return
        scale = self.devicePixelRatioF()
        end = event.position().toPoint()
        pixel_bounds = QRect(0, 0, max(1, round(self.width() * scale)), max(1, round(self.height() * scale)))
        region = QRect(self._origin * scale, end * scale).normalized().intersected(pixel_bounds)
        self._origin = self._end = None
        self.update()
        if self._point:
            pt = QPoint(min(max(0, round(end.x() * scale)), pixel_bounds.right()),
                        min(max(0, round(end.y() * scale)), pixel_bounds.bottom()))
            self.area_selected.emit(QRect(pt, pt))
        elif region.width() >= 10 and region.height() >= 10:
            self.area_selected.emit(region)

    def contextMenuEvent(self, event):
        self.reject()


class ScreenMarker(QWidget):
    def __init__(self, parent, screen, center):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setScreen(screen)
        self.setGeometry(QRect(center - QPoint(20, 20), center + QPoint(20, 20)))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#17202d"), 6))
            painter.drawEllipse(self.rect().adjusted(6, 6, -6, -6))
            painter.setPen(QPen(QColor("#ffac56"), 3))
            painter.drawEllipse(self.rect().adjusted(6, 6, -6, -6))


class LiveInk(QWidget):
    """Track one selection gesture while the Actions shortcut is held."""

    def __init__(self, parent, screen, start):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._screen = screen
        self._points = [start]
        self._last_move = time.monotonic()

    def sample(self, point):
        if not self._screen.geometry().contains(point):
            self._points.clear()
            self.hide()
        if not self._points or (point - self._points[-1]).manhattanLength() < 8:
            return
        now = time.monotonic()
        if now - self._last_move > 0.4 and self.selection() is None:
            self._points = [point]
            self._last_move = now
            self.hide()
            return
        self._last_move = now
        self._points.append(point)
        if len(self._points) > 2:
            rect = QPolygon(self._points).boundingRect()
            self.setGeometry(rect.adjusted(-4, -4, 4, 4))
            self.show()
            self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#78ffe2"), 2))
            painter.drawPolyline(QPolygon([point - self.pos() for point in self._points]))

    def selection(self):
        points = self._points
        for index in range(len(points) - 8, -1, -1):
            gap = (points[index] - points[-1]).manhattanLength()
            if gap > 48:
                continue
            loop = points[index:]
            rect = QPolygon(loop).boundingRect()
            extent = min(rect.width(), rect.height())
            if extent < 40 or gap > extent * 0.65:
                continue
            area = abs(sum(a.x() * b.y() - b.x() * a.y() for a, b in zip(loop, loop[1:] + loop[:1]))) / 2
            if area >= rect.width() * rect.height() / 4:
                relative = rect.translated(-self._screen.geometry().topLeft())
                scale = self._screen.devicePixelRatio()
                pixel_bounds = QRect(0, 0, max(1, round(self._screen.geometry().width() * scale)),
                                     max(1, round(self._screen.geometry().height() * scale)))
                return self._screen.name(), QRect(
                    relative.topLeft() * scale, relative.bottomRight() * scale).intersected(pixel_bounds)
        return None


class ScreenAssistant(CursorBubble):
    def __init__(self, parent, open_command=None, propose_action=None):
        super().__init__(parent, "Poppy Assistant", 334)
        self._request = AssistantRequest(self)
        self._request.finished.connect(self._answered)
        self._request.proposed.connect(self._proposed)
        self._propose_action = propose_action
        self._pending = QTimer(self, interval=150, singleShot=True,
                               timerType=Qt.TimerType.PreciseTimer)
        self._pending.timeout.connect(self._after_hide)
        self._marker_timer = QTimer(self, interval=2000, singleShot=True)
        self._marker_timer.timeout.connect(self._finish_pointing)
        self._speech = None
        self._speak_reply = False
        self._voice_session = False
        self._picker = None
        self._marker = None
        self._key = ""
        self._open_command = open_command
        self._busy = False
        self._next = None
        self._region = None
        self._show_area = False
        self._waiting_area_question = False
        self._bounds = None
        self._scroll_point = self._scroll_window = None
        self._scroll_once = False

        layout = self.content
        header = QHBoxLayout()
        self.add_avatar(header)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        header.addWidget(self.status, 1)
        close = IconButton(Icons.CLOSE, "Close Poppy Assistant", self, size=24, font_size=10, is_fluent=True)
        close.clicked.connect(self.reject)
        header.addWidget(close)
        layout.addLayout(header)

        self.preview = ScreenPreview(self)
        self.preview.point_selected.connect(self._point_changed)
        layout.addWidget(self.preview)
        self.input_row = QWidget()
        input_row = QHBoxLayout()
        self.input_row.setLayout(input_row)
        input_row.setContentsMargins(0, 0, 0, 0)
        self.question = QLineEdit()
        self.question.setMaxLength(2000)
        self.question.setAccessibleName("Question for Poppy")
        self.question.setPlaceholderText("Ask Poppy a question")
        self.question.returnPressed.connect(self.ask)
        input_row.addWidget(self.question, 1)
        self.send = self._button("Ask", self.ask, input_row)
        layout.addWidget(self.input_row)

        self.answer = QTextEdit()
        self.answer.setAccessibleName("Poppy’s answer")
        self.answer.setReadOnly(True)
        self.answer.setFrameStyle(0)
        set_widget_style(self.answer, "QTextEdit { background: transparent; border: none; padding: 0; }")
        layout.addWidget(self.answer)

        self.pointer_row = QWidget()
        pointer = QHBoxLayout(self.pointer_row)
        pointer.setContentsMargins(0, 0, 0, 0)
        self.use_highlight = self._button("Mark", self._mark_highlight, pointer)
        self.point_live = self._button("Point", lambda: self._approve("point"), pointer)
        self.move_live = self._button("Move", lambda: self._approve("move"), pointer)
        self.click = self._button("Click", lambda: self._approve("click"), pointer)
        self.up = self._button("↑", lambda: self._approve("up"), pointer)
        self.up.setAccessibleName("Scroll up")
        self.down = self._button("↓", lambda: self._approve("down"), pointer)
        self.down.setAccessibleName("Scroll down")
        layout.addWidget(self.pointer_row)

        footer = QHBoxLayout()
        self.capture = self._button("Look", self.select_screen, footer)
        self.share_area = self._button("Send area", self.ask, footer)
        self.area_details = self._button("View crop", self._toggle_area_details, footer)
        self.scroll = self._button("Scroll", self.select_scroll, footer)
        self.clear = self._button("Clear area", self._clear, footer)
        footer.addStretch()
        self.listen = self._button("Read aloud", self._read_aloud, footer)
        self.cancel_reply = self._button("Cancel", self._cancel_request, footer)
        layout.addLayout(footer)
        self.rejected.connect(self._reset)
        self._refresh()

    def _button(self, text, callback, layout):
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def open_for(self, key, question="", *, spoken=False):
        self._key = key
        self._voice_session = spoken
        self.editing = not spoken
        if question:
            self.question.setText(question)
        self._refresh()
        self.present(activate=self.editing)
        if self.editing:
            self.question.setFocus()

    def _refresh(self, message=""):
        region_ready = self._region is not None
        show_area = region_ready and (self._show_area or not self._voice_session)
        scroll_ready = self._scroll_point is not None
        self.pinned = region_ready or scroll_ready
        has_answer = bool(self.answer.toPlainText())
        self.avatar_state("think" if self._busy else "idle")
        self.setFixedWidth(186 if self._busy and self._voice_session and not region_ready else 334)
        self.preview.setVisible(show_area)
        self.share_area.setVisible(region_ready and not show_area and not self._busy and not has_answer)
        self.share_area.setEnabled(bool(self._key))
        self.area_details.setVisible(region_ready and self._voice_session and not self._busy)
        self.area_details.setText("Hide crop" if show_area else "View crop")
        self.clear.setVisible(show_area or scroll_ready)
        self.capture.setVisible(not self._busy and not region_ready)
        self.scroll.setVisible(not self._busy and not scroll_ready and not region_ready)
        self.clear.setEnabled(not self._busy)
        self.input_row.setVisible(not self._busy and (not self._voice_session or show_area))
        self.send.setEnabled(not self._busy and (bool(self._key) or not region_ready))
        self.send.setText("Send area" if region_ready else "Ask")
        self.question.setEnabled(not self._busy)
        self.cancel_reply.setVisible(self._busy and not self._voice_session)
        self.answer.setVisible(has_answer)
        if has_answer:
            doc = self.answer.document()
            doc.setTextWidth(self.width() - 30)
            self.answer.setFixedHeight(min(140, round(doc.size().height()) + 4))
        self.listen.setVisible(has_answer and not self._busy)
        self.pointer_row.setVisible((show_area and self._bounds is not None or scroll_ready) and not self._busy)
        self.use_highlight.setVisible(region_ready and bool(self.preview.box))
        for button in (self.point_live, self.move_live, self.click):
            button.setVisible(region_ready and self._bounds is not None)
            button.setEnabled(self.preview.point is not None and not self._busy)
        for button in (self.up, self.down):
            button.setEnabled((self.preview.point is not None or scroll_ready) and not self._busy)
        self.use_highlight.setEnabled(not self._busy)
        self.status.setText(message or (
            "What should I look for? Hold Ctrl+Alt+A to ask." if self._waiting_area_question else
            "Send this area to Gemini, or mark a point." if region_ready else
            "Scroll the marked window." if scroll_ready else
            "Poppy" if self._key else "Add a Gemini key in Voice typing to ask questions."
        ))
        self.fit()

    def _toggle_area_details(self):
        self._show_area = not self._show_area
        self._refresh()

    def select_screen(self):
        self._select("capture")

    def select_scroll(self):
        self._select("scroll")

    def scroll_here(self, direction):
        self._reset()
        point = QCursor.pos()
        screen = QGuiApplication.screenAt(point)
        if screen is None:
            self._refresh("Move the pointer over the window to scroll.")
            return
        bounds = monitor_bounds(screen.name())
        if bounds is None:
            self._refresh("Could not locate that scroll target.")
            return
        pixel = (point - screen.geometry().topLeft()) * screen.devicePixelRatio()
        self._scroll_point = bounds[0] + pixel.x(), bounds[1] + pixel.y()
        self._scroll_once = True
        self._display = screen.name()
        self._next = direction
        self.hide()
        self._pending.start()

    def select_ink(self, display, region):
        self._reset(keep_question=True)
        self._display, self._region = display, region
        self._next = "crop"
        self.hide()
        self._pending.start()

    def _select(self, operation):
        self._reset(keep_question=True)
        screen = QGuiApplication.screenAt(QCursor.pos()) or self.parent().screen()
        self._display = screen.name()
        self._next = operation
        self.hide()
        self._pending.start()

    def _after_hide(self):
        self._pending.stop()
        operation, self._next = self._next, None
        if operation is None:
            return
        try:
            screen = next((screen for screen in QGuiApplication.screens() if screen.name() == self._display), None)
            if operation in {"capture", "scroll"}:
                if screen is not None:
                    self._show_picker(screen, point=operation == "scroll")
                    return
            elif operation == "crop":
                image, self._bounds = screen_snapshot(self._display)
                if not image.isNull() and image.rect().contains(self._region):
                    self._show_crop(image)
                    return
            elif operation in {"up", "down", "bind_scroll"}:
                if self._scroll_live(operation):
                    if self._scroll_once:
                        self.reject()
                        return
                    self._reshow("Scroll the marked window.")
                    if operation != "bind_scroll":
                        self.move(self._parked)
                    return
            else:
                image, bounds = screen_snapshot(self._display)
                target = self._matched_point(image, bounds)
                if target is not None:
                    if operation == "point" and screen is not None:
                        self._point_on_screen(screen, image, bounds, target)
                        return
                    if send_pointer_action(operation, *target):
                        self.reject()
                        return
            message = ("Could not capture that display." if operation in {"capture", "crop"} else
                       "The target changed or Windows blocked input. Choose it again.")
        except (OSError, win_error):
            message = "Windows could not access that display."
        self._reset(keep_question=True)
        self._reshow(message)

    def _reshow(self, message=""):
        self._refresh(message)
        self.present(activate=self.editing)

    def _show_picker(self, screen, *, point=False):
        picker = self._picker = RegionPicker(self, screen, point=point)
        picker.area_selected.connect(lambda region: self._selected(picker, region, point))
        picker.rejected.connect(lambda: self._selection_cancelled(picker))
        picker.show()
        picker.raise_()
        picker.activateWindow()

    def _selected(self, picker, region, point):
        if picker is not self._picker:
            return
        self._picker = None
        picker.accept()
        if point:
            bounds = monitor_bounds(self._display)
            if bounds is None or not QRect(0, 0, bounds[2] - bounds[0], bounds[3] - bounds[1]).contains(region):
                self._reshow("Could not locate that scroll target.")
                return
            self._scroll_point = bounds[0] + region.x(), bounds[1] + region.y()
            self._next = "bind_scroll"
        else:
            self._region = region
            self._next = "crop"
        self._pending.start()

    def _show_crop(self, image):
        self._captured_at = time.monotonic()
        self.preview.show_image(image.copy(self._region))
        self._waiting_area_question = self._voice_session and not self.question.text().strip()
        if self.question.text().strip().casefold().rstrip(".!?") in {"", "look here"}:
            self.question.setText("What’s in this area?")
        self._reshow()

    def _selection_cancelled(self, picker):
        if picker is self._picker:
            self._picker = None
            self._reshow("Selection canceled.")

    def _mark_highlight(self):
        if self.preview.box:
            top, left, bottom, right = self.preview.box
            self.preview.point = QPoint(
                min(self.preview.image.width() - 1, (left + right) * self.preview.image.width() // 2000),
                min(self.preview.image.height() - 1, (top + bottom) * self.preview.image.height() // 2000))
            self.preview.update()
            self._point_changed()
            self._refresh("Review the marked spot, then choose one pointer action.")

    def _point_changed(self):
        self._scroll_point = self._scroll_window = None
        self._scroll_once = False
        self._refresh()

    def _approve(self, kind):
        selected = self._region is not None and self.preview.point is not None and self._bounds is not None
        live_scroll = kind in {"up", "down"} and self._scroll_point is not None
        if self._busy or not (selected or live_scroll):
            return
        if kind in {"up", "down"} and not live_scroll:
            self._scroll_point = (self._bounds[0] + self._region.x() + self.preview.point.x(),
                                  self._bounds[1] + self._region.y() + self.preview.point.y())
        self._stop_speech()
        self._parked = self.pos()
        self._next = kind
        self.hide()
        self._pending.start()

    def _scroll_live(self, operation):
        if self._scroll_point is None:
            return False
        window = pointer_window(*self._scroll_point)
        if window is None or (self._scroll_window is not None and self._scroll_window != window):
            return False
        self._scroll_window = window
        return operation == "bind_scroll" or send_pointer_action(operation, *self._scroll_point, window)

    def _matched_point(self, image, bounds):
        point = self.preview.point
        if (self._bounds is None or self._bounds != bounds or self._region is None or point is None
                or time.monotonic() - self._captured_at > 90 or not image.rect().contains(self._region)
                or not self.preview.image.rect().contains(point)
                or self.preview.image != image.copy(self._region)):
            return None
        return (bounds[0] + self._region.x() + point.x(), bounds[1] + self._region.y() + point.y())

    def _point_on_screen(self, screen, image, bounds, point):
        geometry = screen.geometry()
        center = QPoint(geometry.x() + (point[0] - bounds[0]) * geometry.width() // image.width(),
                        geometry.y() + (point[1] - bounds[1]) * geometry.height() // image.height())
        self._marker = ScreenMarker(self, screen, center)
        self._marker.show()
        self._marker_timer.start()

    def _finish_pointing(self):
        if self._marker is not None:
            marker, self._marker = self._marker, None
            marker.close()
        self._reshow()

    def ask(self):
        question = self.question.text().strip()
        if self._busy or not question or self._picker is not None:
            return
        if self._region is None and self._open_command and self._open_command(question):
            return
        if not self._key:
            self._refresh("Add a Gemini key in Voice typing to ask questions.")
            return
        if self._region is None and needs_screen(question):
            self.select_screen()
            return
        self._waiting_area_question = False
        self.editing = False
        self._stop_speech()
        self._speak_reply = self._voice_session
        self._busy = True
        self.answer.clear()
        self.preview.box = ()
        self.preview.point = None
        self.preview.update()
        self._refresh("Thinking…")
        try:
            self._request.ask(self._key, question, self.preview.image if self._region is not None else None)
        except ValueError as error:
            self._answered("", (), str(error))

    def _answered(self, answer, box, problem):
        self._busy = False
        self.answer.setPlainText(answer)
        self.preview.box = box if self._region is not None else ()
        self.preview.update()
        self._refresh(problem or ("Blue outline shows the suggested control." if self.preview.box else ""))
        speak, self._speak_reply = self._speak_reply, False
        if speak and answer:
            self._read_aloud()

    def _proposed(self, proposal):
        self._busy = False
        self._speak_reply = False
        if self._propose_action and self._propose_action(proposal):
            return
        self._refresh("That action is unavailable.")

    def _read_aloud(self):
        from PySide6.QtTextToSpeech import QTextToSpeech

        if self._speech is None:
            self._speech = QTextToSpeech("sapi", self)
            self._speech.stateChanged.connect(self._speech_changed)
        if self._speech.state() == QTextToSpeech.State.Error:
            self._refresh("Windows speech playback is unavailable.")
        elif self._speech.state() == QTextToSpeech.State.Speaking:
            self._stop_speech()
        else:
            self._speech.say(self.answer.toPlainText())

    def _speech_changed(self, state):
        from PySide6.QtTextToSpeech import QTextToSpeech

        reading = state == QTextToSpeech.State.Speaking
        self.listen.setText("Stop reading" if reading else "Read aloud")
        self.avatar_state("talk" if reading else "idle")

    def _stop_speech(self):
        if self._speech is not None:
            self._speech.stop()

    def _cancel_request(self):
        self._request.cancel()
        self._busy = False
        self._speak_reply = False
        self._refresh()

    def _clear(self):
        self._reset(keep_question=True)
        self._refresh()

    def interrupt_for_voice(self, *, keep_area=False):
        if keep_area and self._region is not None and not self._pending.isActive() and self._marker is None:
            self._request.cancel()
            self._stop_speech()
            self._busy = self._speak_reply = False
        else:
            self._reset(keep_history=True)
        self.hide()

    def continue_area(self, question):
        question = question.strip()
        if self._region is None or not question:
            return False
        if not self._waiting_area_question and not (needs_screen(question) or question.casefold().startswith("what about ")):
            return False
        self.question.setText(question)
        self._waiting_area_question = False
        self.answer.clear()
        self._reshow("Send the selected area with your question?")
        return True

    def voice_area_action(self, phrase):
        if self._region is None or self.preview.image.isNull() or self._busy:
            return False
        if phrase in {"send area", "share area", "send this area", "share this area"}:
            self._reshow()
            self.ask()
            return True
        if phrase in {"move there", "move the mouse there", "move my mouse there", "move the pointer there"}:
            if self.preview.box and self._bounds is not None:
                self._mark_highlight()
                self._approve("move")
                return True
        return False

    def _reset(self, *, keep_question=False, keep_history=False):
        self._pending.stop()
        self._marker_timer.stop()
        self._next = None
        self._request.cancel()
        if not keep_history:
            self._request.clear_history()
        else:
            self._request.clear_visual_history()
        self._stop_speech()
        if self._picker is not None:
            picker, self._picker = self._picker, None
            picker.reject()
        if self._marker is not None:
            marker, self._marker = self._marker, None
            marker.close()
        self._speak_reply = False
        self._busy = False
        self._region = self._bounds = None
        self._show_area = self._waiting_area_question = False
        self._scroll_point = self._scroll_window = None
        self.preview.show_image(QImage())
        self.answer.clear()
        if not keep_question:
            self.question.clear()
