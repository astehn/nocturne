"""An on/off switch: a pill with a knob, for settings that are a yes or a no.

Export's Signature and Burn annotations are single yes/no choices that open
(or do) something; a checkbox read as one more form field on a panel Andreas
found busy. A checkable button, so everything that reads a QCheckBox
(`isChecked`, `toggled`, Space) reads this.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QWidget

from . import theme

_W, _H = 30, 17


class Switch(QAbstractButton):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(_W, _H)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_W, _H)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(theme.DISABLED_OPACITY)
        on = self.isChecked()
        body = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        focus = self.hasFocus() and self.isEnabled()
        p.setPen(QPen(QColor(theme.ACCENT_HI) if focus else QColor(
            theme.ACCENT if on else theme.TEXT_FAINT), 1.5 if focus else 1))
        p.setBrush(QColor(theme.ACCENT) if on else QColor(theme.BG_3))
        p.drawRoundedRect(body, body.height() / 2, body.height() / 2)
        d = body.height() - 5
        x = body.right() - d - 2.5 if on else body.left() + 2.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff") if on else QColor(theme.TEXT_DIM))
        p.drawEllipse(QRectF(x, body.top() + 2.5, d, d))
        p.end()


class _ClickLabel(QLabel):
    """The old checkbox's text was a click target; keep that for its switch."""

    def __init__(self, text: str, switch: Switch) -> None:
        super().__init__(text)
        self._switch = switch

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._switch.isEnabled():
            self._switch.click()
            event.accept()
        else:
            super().mousePressEvent(event)


def switch_row(label: str, switch: Switch) -> QWidget:
    """Label on the left, the switch on the right. Clicking the label toggles."""
    row = QWidget()
    row.setObjectName("switchRow")     # theme: transparent inside a step card
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(_ClickLabel(label, switch), 1)
    lay.addWidget(switch, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    switch.setAccessibleName(label)
    return row
