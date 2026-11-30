"""Compact assistant surfaces that follow the pointer without taking focus."""

import time

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QPixmap
from PySide6.QtWidgets import QDialog, QFrame, QLabel, QVBoxLayout

from poppy.core.storage import resource_path
from poppy.ui.theme import set_widget_style


_AVATAR_STATES = {"idle": (0, 1), "listen": (1, 288), "think": (289, 288), "talk": (577, 288)}


def bubble_position(cursor, size, bounds, side):
    gap = 20
    left = cursor.x() - gap - size.width()
    right = cursor.x() + gap
    limit = bounds.right() + 1 - size.width()
    if side > 0 and right > limit and left >= bounds.left():
        side = -1
    elif side < 0 and left < bounds.left() and right <= limit:
        side = 1
    x = right if side > 0 else left
    y = cursor.y() + 16
    if y + size.height() > bounds.bottom() + 1:
        y = cursor.y() - size.height() - 12
    return QPoint(max(bounds.left(), min(x, limit)),
                  max(bounds.top(), min(y, bounds.bottom() + 1 - size.height()))), side


class CursorBubble(QDialog):
    _sheet = None

    def __init__(self, parent, name, width):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle(name)
        self.setAccessibleName(name)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(width)
        self.editing = False
        self.pinned = False
        self._cursor_screen = None
        self._side = 1
        self._position = QPointF()
        self._last_cursor = None
        self._avatar_state = "idle"
        self._avatar_start = 0.0
        self._avatar_frame = -1
        self._following = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self._following.timeout.connect(self._follow)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        surface = QFrame()
        surface.setObjectName("cursorBubble")
        set_widget_style(surface, "QFrame#cursorBubble { background: #181b20; border-radius: 14px; }")
        outer.addWidget(surface)
        self.content = QVBoxLayout(surface)
        self.content.setContentsMargins(11, 8, 11, 8)
        self.content.setSpacing(6)

    def add_avatar(self, row):
        self._avatar = QLabel()
        self._avatar.setFixedSize(36, 36)
        self._avatar.setScaledContents(True)
        self._avatar.setAccessibleName("Jarvis cursor avatar")
        row.addWidget(self._avatar)
        self._draw_avatar()

    def avatar_state(self, state):
        if state != self._avatar_state:
            self._avatar_state = state
            self._avatar_start = time.monotonic()
            self._draw_avatar()

    def _draw_avatar(self):
        first, count = _AVATAR_STATES[self._avatar_state]
        frame = first + min(count - 1, int((time.monotonic() - self._avatar_start) * 24))
        if frame == self._avatar_frame:
            return
        if CursorBubble._sheet is None:
            CursorBubble._sheet = QPixmap(str(resource_path("assets/assistant/jarvis/cursor.png")))
        sprite = CursorBubble._sheet.copy(frame % 18 * 72, frame // 18 * 72, 72, 72)
        self._avatar.setPixmap(sprite)
        self._avatar_frame = frame

    def present(self, *, activate=False):
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        if not self.isVisible():
            self._cursor_screen = None
            self._side = 1
            self._last_cursor = None
            self.fit()
            self._follow()
            self.show()
        if activate:
            self.raise_()
            self.activateWindow()
        self._following.start()

    def fit(self):
        self.layout().activate()
        self.adjustSize()

    def _follow(self):
        if hasattr(self, "_avatar"):
            self._draw_avatar()
        cursor = QCursor.pos()
        pinned = self.pinned and self.isVisible()
        display = self.screen() if pinned else QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        if display is None:
            return
        bounds = display.availableGeometry().adjusted(8, 8, -8, -8)
        if pinned:
            parked = QPoint(max(bounds.left(), min(self.x(), bounds.right() + 1 - self.width())),
                            max(bounds.top(), min(self.y(), bounds.bottom() + 1 - self.height())))
            if self.pos() != parked:
                self.move(parked)
            self._position = QPointF(parked)
            return
        changed_screen = display != self._cursor_screen
        moving_gently = self._last_cursor is not None and (cursor - self._last_cursor).manhattanLength() <= 8
        self._last_cursor = cursor
        if not changed_screen and self.isVisible():
            frame = self.frameGeometry()
            if self.editing or frame.contains(cursor) or (moving_gently and frame.adjusted(-14, -9, 14, 9).contains(cursor)):
                return
        target, side = bubble_position(cursor, self.size(), bounds, self._side)
        if changed_screen or side != self._side:
            self._position = QPointF(target)
        else:
            self._position += (QPointF(target) - self._position) * 0.3
            if (QPointF(target) - self._position).manhattanLength() < 1:
                self._position = QPointF(target)
        self._side, self._cursor_screen = side, display
        if self.pos() != self._position.toPoint():
            self.move(self._position.toPoint())

    def hideEvent(self, event):
        self._following.stop()
        super().hideEvent(event)
