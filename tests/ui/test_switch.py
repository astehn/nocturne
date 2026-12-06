"""The Switch: a checkable pill; click and Space toggle it."""
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402

from nocturne.ui.switch import Switch, switch_row  # noqa: E402


def test_switch_toggles_on_click_and_space(qtbot):
    s = Switch()
    qtbot.addWidget(s)
    s.show(); qtbot.waitExposed(s)
    s.setFocus()
    seen = []
    s.toggled.connect(seen.append)
    assert not s.isChecked()
    qtbot.mouseClick(s, Qt.MouseButton.LeftButton)
    assert s.isChecked()
    qtbot.keyClick(s, Qt.Key.Key_Space)
    assert not s.isChecked()
    assert seen == [True, False]


def test_switch_row_puts_label_left_and_switch_right(qtbot):
    s = Switch()
    row = switch_row("Burn annotations", s)
    qtbot.addWidget(row)
    row.resize(240, 24); row.show(); qtbot.waitExposed(row)
    from PySide6.QtWidgets import QLabel
    lbl = row.findChild(QLabel)
    assert lbl.text() == "Burn annotations"
    assert lbl.x() < s.x() and s.geometry().right() >= row.width() - 2
    assert (s.width(), s.height()) == (30, 17)
