"""A screen preview that keeps Gemini answers separate from input approval."""

import time
from pywintypes import error as win_error

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen, QRegion
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextEdit, QVBoxLayout, QWidget,
)

from poppy.core.screen_assistant import AssistantRequest, screen_snapshot, send_pointer_action
from poppy.ui.components import IconButton
from poppy.ui.icons import Icons
from poppy.ui.theme import set_widget_style


class ScreenPreview(QWidget):
    area_selected = Signal(QRect)
    point_selected = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.image = QImage()
        self.selecting = False
        self.origin = self.end = None
        self.box = ()
        self.point = None
        self.setMinimumHeight(200)
        self.setAccessibleName("Screen preview. Drag to choose an area, then click to mark a point.")

    def show_image(self, image, *, selecting=False):
        self.image = image
        self.selecting = selecting
        self.origin = self.end = self.point = None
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
        if self.selecting:
            area = (QRect(self.origin, self.end).normalized().intersected(rect)
                    if self.origin is not None and self.end is not None else QRect())
            painter.save()
            painter.setClipRegion(QRegion(rect).subtracted(QRegion(area)))
            painter.fillRect(rect, QColor(13, 16, 22, 140))
            painter.restore()
            if not area.isEmpty():
                painter.setPen(QPen(QColor("#ffffff"), 2))
                painter.drawRect(area)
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
            if self.selecting:
                self.origin = self.end = point
            else:
                self.point = self.image_point(point)
                self.point_selected.emit()
            self.update()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.origin is not None and event.button() == Qt.MouseButton.LeftButton:
            region = QRect(self.image_point(self.origin), self.image_point(event.position().toPoint())).normalized()
            self.origin = self.end = None
            if region.width() >= 10 and region.height() >= 10:
                self.area_selected.emit(region)
            self.update()


class RegionPicker(QDialog):
    def __init__(self, parent, screen, image):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Select screen area · Esc to cancel")
        self.setAccessibleName("Drag on screen to select an area. Escape cancels.")
        self.setCursor(Qt.CursorShape.CrossCursor)
        preview = ScreenPreview(self)
        preview.show_image(image, selecting=True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(preview)
        self.area_selected = preview.area_selected
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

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


class ScreenAssistant(QDialog):
    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Poppy Assistant")
        self.setAccessibleName("Poppy Assistant")
        self._request = AssistantRequest(self)
        self._request.finished.connect(self._answered)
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
        self._busy = False
        self._next = None
        self._region = None
        self._bounds = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(9)
        header = QHBoxLayout()
        title = QLabel("Poppy Assistant")
        set_widget_style(title, "font-size: 15px; font-weight: 600;")
        header.addWidget(title)
        header.addStretch()
        close = IconButton(Icons.CLOSE, "Close Poppy Assistant", self, size=24, font_size=10, is_fluent=True)
        close.clicked.connect(self.reject)
        header.addWidget(close)
        layout.addLayout(header)

        capture = QHBoxLayout()
        self.displays = QComboBox()
        self.displays.setAccessibleName("Display to capture")
        set_widget_style(self.displays, """
            QComboBox { background: #252a33; color: #e2e8f0; border: 1px solid #353b45;
                        border-radius: 6px; padding: 5px 10px; }
            QComboBox::drop-down { border: none; width: 22px; }
            QComboBox QAbstractItemView { background: #252a33; color: #e2e8f0;
                                         selection-background-color: #414958; }
        """)
        capture.addWidget(self.displays, 1)
        self.capture = self._button("Select screen area", self.select_screen, capture)
        self.clear = self._button("Clear screen", self._clear, capture)
        layout.addLayout(capture)

        self.preview = ScreenPreview(self)
        self.preview.point_selected.connect(self._refresh)
        layout.addWidget(self.preview, 1)
        pointer = QHBoxLayout()
        self.use_highlight = self._button("Mark highlight", self._mark_highlight, pointer)
        self.point_live = self._button("Point on screen", lambda: self._approve("point"), pointer)
        self.click = self._button("Click marked spot", lambda: self._approve("click"), pointer)
        self.up = self._button("Scroll up", lambda: self._approve("up"), pointer)
        self.down = self._button("Scroll down", lambda: self._approve("down"), pointer)
        pointer.addStretch()
        layout.addLayout(pointer)

        input_row = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setMaxLength(2000)
        self.question.setAccessibleName("Question for Poppy")
        self.question.setPlaceholderText("Ask Poppy a question")
        self.question.returnPressed.connect(self.ask)
        input_row.addWidget(self.question, 1)
        self.send = self._button("Ask Gemini", self.ask, input_row)
        layout.addLayout(input_row)

        self.answer = QTextEdit()
        self.answer.setAccessibleName("Poppy’s answer")
        self.answer.setReadOnly(True)
        self.answer.setMaximumHeight(124)
        self.answer.setMinimumHeight(78)
        layout.addWidget(self.answer)
        footer = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.listen = self._button("Read aloud", self._read_aloud, footer)
        self.cancel_reply = self._button("Cancel", self._cancel_request, footer)
        layout.addLayout(footer)
        layout.addStretch()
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
        self.displays.clear()
        current = (QGuiApplication.screenAt(QCursor.pos()) if spoken else None) or self.parent().screen()
        for index, screen in enumerate(QGuiApplication.screens()):
            self.displays.addItem(f"Display {index + 1}", screen.name())
            if screen is current:
                self.displays.setCurrentIndex(index)
        if question:
            self.question.setText(question)
        self._refresh()
        if not self.isVisible() and current:
            bounds = current.availableGeometry()
            self.resize(min(690, bounds.width() - 28), min(225, bounds.height() - 52))
            self.move(bounds.center() - self.rect().center())
        self.show()
        self.raise_()
        self.activateWindow()
        self.question.setFocus()

    def _refresh(self, message=""):
        region_ready = self._region is not None
        self.clear.setVisible(not self.preview.image.isNull())
        self.capture.setEnabled(not self._busy and self.displays.count() > 0)
        self.clear.setEnabled(not self._busy)
        self.displays.setEnabled(not self._busy)
        self.send.setEnabled(bool(self._key) and not self._busy and not self.preview.selecting)
        self.send.setText("Send area to Gemini" if region_ready else "Ask Gemini")
        self.question.setEnabled(not self._busy)
        self.cancel_reply.setVisible(self._busy)
        self.answer.setVisible(bool(self.answer.toPlainText()))
        self.listen.setVisible(self.answer.isVisibleTo(self) and not self._busy)
        self.use_highlight.setVisible(region_ready and bool(self.preview.box))
        for button in (self.point_live, self.click, self.up, self.down):
            button.setVisible(region_ready and self._bounds is not None)
            button.setEnabled(self.preview.point is not None and not self._busy)
        self.use_highlight.setEnabled(not self._busy)
        self.status.setText(message or (
            "Drag around the area you want to share or control." if self.preview.selecting else
            "Click the preview to mark a spot. Sending shares only this area." if region_ready else
            "Ask a question or choose a screen area." if self._key else
            "Add a Gemini key in Voice typing to ask questions. Pointer controls work locally."
        ))

    def select_screen(self):
        self._reset(keep_question=True)
        self._display = self.displays.currentData()
        self._next = "capture"
        self.hide()
        self._pending.start()

    def _after_hide(self):
        operation, self._next = self._next, None
        if operation is None:
            return
        try:
            image, bounds = screen_snapshot(self._display)
            screen = next((screen for screen in QGuiApplication.screens() if screen.name() == self._display), None)
            if operation == "capture":
                if screen is not None and not image.isNull():
                    self._show_picker(screen, image, bounds)
                    return
            else:
                target = self._matched_point(image, bounds)
                if target is not None:
                    if operation == "point" and screen is not None:
                        self._point_on_screen(screen, image, bounds, target)
                        return
                    if send_pointer_action(operation, *target):
                        self.reject()
                        return
            message = ("Could not capture that display." if operation == "capture" else
                       "The target changed or Windows blocked input. Capture the area again.")
        except (OSError, win_error):
            message = "Windows could not access that display."
        self._reset(keep_question=True)
        self._reshow(message)

    def _reshow(self, message=""):
        self._refresh(message)
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_picker(self, screen, image, bounds):
        self._captured_at = time.monotonic()
        picker = self._picker = RegionPicker(self, screen, image)
        picker.area_selected.connect(lambda region: self._selected(picker, region, image, bounds))
        picker.rejected.connect(lambda: self._selection_cancelled(picker))
        picker.show()
        picker.raise_()
        picker.activateWindow()

    def _selected(self, picker, region, image, bounds):
        if picker is not self._picker or not image.rect().contains(region):
            return
        self._picker = None
        picker.accept()
        self._region = region
        self._bounds = bounds
        self.preview.show_image(image.copy(region))
        self.resize(self.width(), min(575, self.screen().availableGeometry().height() - 52))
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
            self._refresh("Review the marked spot, then choose one pointer action.")

    def _approve(self, kind):
        if self._busy or self._region is None or self.preview.point is None or self._bounds is None:
            return
        self._stop_speech()
        self._next = kind
        self.hide()
        self._pending.start()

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
        if self._busy or not self._key or not question or self.preview.selecting:
            return
        self._stop_speech()
        self._speak_reply = self._voice_session
        self._busy = True
        self.answer.clear()
        self.preview.box = ()
        self.preview.point = None
        self.preview.update()
        self._refresh("Waiting for Gemini…")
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

    def _read_aloud(self):
        from PySide6.QtTextToSpeech import QTextToSpeech

        if self._speech is None:
            self._speech = QTextToSpeech("sapi", self)
            self._speech.stateChanged.connect(lambda state: self.listen.setText(
                "Stop reading" if state == QTextToSpeech.State.Speaking else "Read aloud"))
        if self._speech.state() == QTextToSpeech.State.Error:
            self._refresh("Windows speech playback is unavailable.")
        elif self._speech.state() == QTextToSpeech.State.Speaking:
            self._stop_speech()
        else:
            self._speech.say(self.answer.toPlainText())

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

    def _reset(self, *, keep_question=False):
        self._pending.stop()
        self._marker_timer.stop()
        self._next = None
        self._request.cancel()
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
        self.preview.show_image(QImage())
        self.answer.clear()
        if not keep_question:
            self.question.clear()
