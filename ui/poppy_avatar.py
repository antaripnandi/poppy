"""The native Poppy companion, drawn at the display's device pixel ratio."""

import math

from PySide6.QtCore import QPointF, Qt, Slot
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget


def _shape(start, curves):
    path = QPainterPath(QPointF(*start))
    for curve in curves:
        path.cubicTo(*curve)
    path.closeSubpath()
    return path


_PETALS = (
    (_shape((32, 31), ((15, 33, 6, 25, 9, 17), (11, 8, 20, 9, 23, 6),
                       (28, 2, 39, 13, 32, 31))), "#a5234b", "#fa675f"),
    (_shape((32, 31), ((29, 15, 36, 5, 43, 8), (47, 10, 58, 8, 59, 19),
                       (62, 28, 45, 36, 32, 31))), "#ab1d48", "#ff7b63"),
    (_shape((32, 30), ((14, 17, 2, 22, 5, 35), (6, 46, 21, 49, 31, 42),
                       (35, 38, 35, 34, 32, 30))), "#b52247", "#f35453"),
    (_shape((31, 32), ((38, 24, 52, 25, 57, 32), (63, 42, 49, 49, 38, 44),
                       (32, 42, 28, 36, 31, 32))), "#b42547", "#ef5456"),
)
_LEAF = _shape((33, 54), ((36, 45, 45, 52, 48, 46), (47, 54, 41, 60, 33, 54)))
_FACE = _shape((22, 29), ((22, 21, 40, 19, 44, 28), (49, 39, 41, 43, 33, 43),
                          (24, 43, 18, 37, 22, 29)))


class PoppyAvatarWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setAccessibleName("Poppy companion")
        self._state = "idle"
        self._mic = self._voice = self._texture = 0.0
        self._mouth = self._energy = 0.0
        self._gaze = QPointF()
        self._clock = 0.0
        self._next_blink = 3.4
        self._motion = True
        self._live = False

    def set_state(self, state):
        self._state = state
        self.update()

    @Slot(float)
    def mic_level(self, level):
        self._mic = level

    @Slot(float, float)
    def voice_level(self, level, texture):
        self._voice, self._texture = level, texture

    def tick(self, cursor, elapsed, motion):
        self._motion = motion
        self._clock += elapsed if motion else 0
        if self._clock - self._next_blink > 0.18:
            self._next_blink += 4.1 + math.sin(self._next_blink)
        speaking = self._state == "talk"
        listening = self._state == "listen"
        # Classic's Windows voice has no PCM callback; Live uses only its measured output.
        target = (self._voice if self._live else 0.24 + 0.14 * math.sin(self._clock * 19)) if speaking else 0.0
        energy = target if speaking else self._mic if listening else 0.0
        self._mouth += (target - self._mouth) * (0.59 if target > self._mouth else 0.29)
        self._energy += (energy - self._energy) * 0.26
        delta = cursor - self.mapToGlobal(self.rect().center())
        length = math.hypot(delta.x(), delta.y())
        gaze = QPointF(delta) * (1.2 / (50 + length)) if motion else QPointF()
        self._gaze += (gaze - self._gaze) * 0.18
        if motion or listening or speaking:
            self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(self.width() / 64, self.height() / 64)
            wave = math.sin(self._clock * (3.2 if self._state == "think" else 2.0))
            energy = self._energy
            aura = QRadialGradient(32, 29, 31)
            aura.setColorAt(0.28, QColor(245, 89, 100, 18 + round(energy * 30)))
            aura.setColorAt(0.72, QColor(240, 66, 96, 6 + round(energy * 15)))
            aura.setColorAt(1, QColor(240, 66, 96, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(aura)
            p.drawEllipse(QPointF(32, 29), 31, 29)
            p.translate(0, -0.8 * wave if self._motion else 0)

            p.setBrush(QColor("#809e64"))
            p.drawPath(_LEAF)
            p.setPen(QPen(QBrush(QColor("#5d8156")), 2.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            stalk = QPainterPath(QPointF(32, 38))
            stalk.quadTo(35, 48, 31, 57)
            p.drawPath(stalk)
            p.setPen(Qt.PenStyle.NoPen)
            for index, (petal, shade, highlight) in enumerate(_PETALS):
                p.save()
                p.translate(32, 31)
                p.rotate(((-1) ** index) * (wave + 3.3 * energy))
                p.translate(-32, -31)
                fill = QRadialGradient(13 + (index % 2) * 31, 12 + (index // 2) * 20, 33)
                fill.setColorAt(0, QColor(highlight))
                fill.setColorAt(1, QColor(shade))
                p.fillPath(petal, QBrush(fill))
                p.restore()

            p.fillPath(_FACE, QColor("#5b1f37"))
            eye = QColor("#ffeac9")
            phase = (self._clock - self._next_blink) / 0.18
            eye_height = 2.4 * (1 - 0.91 * math.sin(math.pi * phase)) if 0 < phase < 1 else 2.4
            p.setBrush(eye)
            for x in (28, 38):
                p.drawEllipse(QPointF(x, 30.5) + self._gaze, 1.65, eye_height)
            opening = 4.9 * self._mouth
            width = 2.6 - 0.9 * self._texture * self._mouth
            if opening < 0.5:
                smile = QPainterPath(QPointF(30.6, 35.8))
                smile.quadTo(32.8, 38.2, 35, 35.8)
                p.setPen(QPen(QBrush(eye), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(smile)
            else:
                p.drawEllipse(QPointF(32.8, 36.8), width, min(3.8, 0.55 + opening))
