"""Compact assistant surfaces that follow the pointer without taking focus."""

import time

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QDialog, QFrame, QVBoxLayout

from poppy.core.system_controls import system_animations_enabled
from poppy.core.system_features import ScreenCaptureShield
from poppy.ui.poppy_avatar import PoppyAvatarWidget
from poppy.ui.theme import set_widget_style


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
    def __init__(self, parent, name, width, *, framed=True):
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
        self._tick_at = 0.0
        self._motion = True
        self._shielded_window = None
        self._following = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self._following.timeout.connect(self._follow)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        surface = QFrame()
        if framed:
            surface.setObjectName("cursorBubble")
            set_widget_style(surface, "QFrame#cursorBubble { background: #181b20; border-radius: 14px; }")
        outer.addWidget(surface)
        self.content = QVBoxLayout(surface)
        self.content.setContentsMargins(11, 8, 11, 8)
        self.content.setSpacing(6)

    def add_avatar(self, row):
        self._avatar = PoppyAvatarWidget(self)
        row.addWidget(self._avatar)

    def avatar_state(self, state):
        self._avatar.set_state(state)

    def present(self, *, activate=False):
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        if not self.isVisible():
            self._cursor_screen = None
            self._side = 1
            self._last_cursor = None
            self._motion = system_animations_enabled()
            self._tick_at = time.monotonic()
            self.fit()
            self._follow()
            self.show()
            if QGuiApplication.platformName() == "windows":
                hwnd = int(self.winId())
                if hwnd != self._shielded_window and ScreenCaptureShield.set_shield(hwnd, True):
                    self._shielded_window = hwnd
        if activate:
            self.raise_()
            self.activateWindow()
        self._following.start()

    def fit(self):
        self.layout().activate()
        self.adjustSize()

    def _perch(self, cursor, bounds, now, moving):
        return None

    def _pointer_target(self, cursor, bounds):
        return bubble_position(cursor, self.size(), bounds, self._side)

    def _follow(self):
        now = time.monotonic()
        cursor = QCursor.pos()
        if hasattr(self, "_avatar"):
            self._avatar.tick(cursor, min(0.05, now - self._tick_at), self._motion)
        self._tick_at = now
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
        movement = (cursor - self._last_cursor).manhattanLength() if self._last_cursor is not None else 100
        self._last_cursor = cursor
        perch = self._perch(cursor, bounds, now, movement > 0)
        if perch is None and not changed_screen and self.isVisible():
            frame = self.frameGeometry()
            if self.editing or frame.contains(cursor) or (movement <= 8 and frame.adjusted(-14, -9, 14, 9).contains(cursor)):
                return
        target, side = self._pointer_target(cursor, bounds)
        if perch is not None:
            target = perch
        if changed_screen or side != self._side or not self._motion:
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
