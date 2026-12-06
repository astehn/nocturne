"""The Signature controls, shared by the Export step and the Share dialog.

One widget so both surfaces look and behave alike. The PNG and every setting
live in the shared Settings (a second instance shows what the first set); only
on/off is per picture, so the owner restores it with `set_on`.
"""
from __future__ import annotations

import dataclasses
import os
from typing import Callable, Iterable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ..core.signature import (
    OPACITY_RANGE, PLACES, SIZE_RANGE, SignatureSpec, spec_from_settings,
)
from ..signature_store import has_alpha, load_signature, store_signature
from . import theme
from .file_dialogs import open_file
from .reset_slider import ResetSlider
from .shape_picker import SegmentRow
from .switch import Switch, switch_row

PICKER_TITLE = "Choose your signature, a transparent PNG"
PICKER_FILTER = "Images (*.png *.tif *.tiff *.webp)"
NOTE_MISSING = "Signature PNG not found — choose it again"
NOTE_NO_ALPHA = "This PNG has no transparency, so it will show as a box"
NOTE_UNREADABLE = "Could not read that file — choose another"

SAVE_DEBOUNCE_MS = 400    # a slider drag is dozens of ticks; one write at the end

_PLACE_LABELS = ("↖", "↗", "↙", "Centre", "↘")
_THUMB = (110, 36)
# Where a selection goes when its place is taken (Share's caption plate).
_OPPOSITE = {"tl": "tr", "tr": "tl", "bl": "br", "br": "bl", "bc": "br"}
_OTHER_EDGE = {"tl": "bl", "tr": "br", "bl": "tl", "br": "tr"}


def _pct(x: float) -> int:
    return int(round(x * 100))


def _thumbnail(path: str) -> QPixmap | None:
    im = load_signature(path)
    if im is None:
        return None
    im.thumbnail((_THUMB[0] * 2, _THUMB[1] * 2))
    qi = QImage(im.tobytes(), im.width, im.height, 4 * im.width,
                QImage.Format.Format_RGBA8888).copy()
    pm = QPixmap(*_THUMB)
    p = QPainter(pm)
    cell = 10
    dark, light = QColor("#3a3a3a"), QColor("#2c2c2c")
    for y in range(0, _THUMB[1], cell):
        for x in range(0, _THUMB[0], cell):
            p.fillRect(x, y, cell, cell, QBrush(dark if (x // cell + y // cell) % 2 == 0 else light))
    scaled = QPixmap.fromImage(qi).scaled(
        _THUMB[0] - 8, _THUMB[1] - 6, Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap((_THUMB[0] - scaled.width()) // 2, (_THUMB[1] - scaled.height()) // 2, scaled)
    p.end()
    return pm


class SignatureControls(QWidget):
    changed = Signal()

    def __init__(self, settings, save_settings: Callable[[], None], parent=None,
                 choose_file: Callable[[], str] | None = None,
                 store_dir: str | None = None) -> None:
        super().__init__(parent)
        self._store_dir = store_dir
        self._s = settings
        self._save = save_settings
        self._choose = choose_file or self._default_choose
        self._loading = False
        self._disabled: frozenset[str] = frozenset()
        # A slider drag changes the setting on every tick; writing settings.json
        # each time made the drag stutter. `changed` stays immediate (the canvas
        # follows the slider), only the SAVE waits. A one-item list, so the
        # destroyed hook can read it after the widget is gone.
        self._pending = [False]
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self.flush_save)
        self.destroyed.connect(
            lambda *_a, pending=self._pending, save=save_settings: pending[0] and save())

        self.setObjectName("panelHost")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self._switch = Switch()
        root.addWidget(switch_row("Signature", self._switch))
        self._note = QLabel()
        self._note.setObjectName("stepDesc")
        self._note.setWordWrap(True)
        self._note.hide()
        root.addWidget(self._note)

        self._block = QFrame()
        self._block.setObjectName("signatureBlock")
        self._block.setStyleSheet(
            f"QFrame#signatureBlock {{ border-left: 2px solid {theme.ACCENT}; }}")
        b = QVBoxLayout(self._block)
        b.setContentsMargins(10, 2, 0, 2)
        b.setSpacing(8)

        top = QHBoxLayout()
        self._thumb = QLabel()
        self._thumb.setFixedSize(*_THUMB)
        self._thumb.setStyleSheet("border: none;")
        top.addWidget(self._thumb, 0)
        top.addStretch(1)
        self._change = QPushButton("Change…")
        self._change.clicked.connect(self._on_change)
        top.addWidget(self._change, 0)
        b.addLayout(top)

        self._place = SegmentRow(_PLACE_LABELS, values=PLACES)
        place_row = QHBoxLayout()
        place_row.addWidget(QLabel("Place"))
        place_row.addWidget(self._place, 1)
        b.addLayout(place_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        self._size, self._size_val = self._slider(grid, 0, "Size", SIZE_RANGE, 12)
        self._opacity, self._opacity_val = self._slider(grid, 1, "Opacity", OPACITY_RANGE, 85)
        grid.setColumnStretch(1, 1)
        b.addLayout(grid)

        self._details = Switch()
        b.addWidget(switch_row("Capture details", self._details))
        root.addWidget(self._block)

        self._load_from_settings()
        self._switch.toggled.connect(self._on_switch)
        self._place.currentTextChanged.connect(self._on_place)
        self._size.valueChanged.connect(self._on_size)
        self._opacity.valueChanged.connect(self._on_opacity)
        self._details.toggled.connect(self._on_details)

    # -- construction helpers ------------------------------------------------
    def _slider(self, grid, row, label, rng, default):
        lo, hi = _pct(rng[0]), _pct(rng[1])
        sl = ResetSlider(default, minimum=lo, maximum=hi)
        val = QLabel(f"{default} %")
        val.setMinimumWidth(40)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(QLabel(label), row, 0)
        grid.addWidget(sl, row, 1)
        grid.addWidget(val, row, 2)
        return sl, val

    def _load_from_settings(self) -> None:
        self._loading = True
        s = self._s
        self._place.setCurrentText(s.signature_place if s.signature_place in PLACES else "br")
        self._size.setValue(_pct(s.signature_size))
        self._opacity.setValue(_pct(s.signature_opacity))
        self._size_val.setText(f"{self._size.value()} %")
        self._opacity_val.setText(f"{self._opacity.value()} %")
        self._details.setChecked(bool(s.signature_details))
        self._refresh_thumb()
        self._block.setVisible(False)
        self._loading = False

    # -- public API ------------------------------------------------------------
    def is_on(self) -> bool:
        return self._switch.isChecked()

    def set_on(self, on: bool) -> None:
        """Restore state without the picker or a `changed`. Stays off when no
        usable PNG is stored."""
        if on and self._s.signature_path and not self._has_png():
            self._forget_missing()      # gone, or a file that will not decode
        on = bool(on) and self._has_png()
        self._switch.blockSignals(True)
        self._switch.setChecked(on)
        self._switch.blockSignals(False)
        self._block.setVisible(on)
        if on:
            self._refresh_thumb()

    def reload(self) -> None:
        """Re-read the shared settings and the thumbnail, after another surface
        (Share) changed them. Keeps this instance's on/off and disabled places."""
        on = self.is_on()
        self._load_from_settings()
        if on and not self._has_png():
            on = False
        self._block.setVisible(on)
        self._switch.blockSignals(True)
        self._switch.setChecked(on)
        self._switch.blockSignals(False)
        eff = self._effective_place()
        if eff is not None:
            self._loading = True
            self._place.setCurrentText(eff)
            self._loading = False

    def spec(self) -> SignatureSpec | None:
        if not self.is_on() or not self._has_png():
            return None
        place = self._effective_place()
        if place is None:         # every place is taken: unsigned beats overlapping
            return None
        return dataclasses.replace(spec_from_settings(self._s), place=place)

    def show_note(self, text: str) -> None:
        """The owner's way to say why an export went out unsigned."""
        self._show_note(text)

    def flush_save(self) -> None:
        """Write any setting change still waiting for the debounce."""
        self._save_timer.stop()
        if self._pending[0]:
            self._pending[0] = False
            self._save()

    def hideEvent(self, e) -> None:    # leaving the step must not lose the last tick
        self.flush_save()
        super().hideEvent(e)

    def disable_places(self, places: Iterable[str]) -> None:
        """Take places out of play (Share's title plate covers them). A
        selection on one moves; an empty set restores everything."""
        self._disabled = frozenset(places)
        for p, btn in zip(PLACES, self._place.buttons()):
            btn.setEnabled(p not in self._disabled)
        # Display and export the swap, but leave the saved choice alone: Share's
        # plate is a per-dialog collision, not the user's setting for Export.
        eff = self._effective_place()
        if eff is not None:
            self._loading = True
            self._place.setCurrentText(eff)
            self._loading = False

    # -- internals -------------------------------------------------------------
    def _effective_place(self) -> str | None:
        """The chosen place, or when it is taken: the opposite corner on the
        same edge, then the same side on the other edge, then PLACES order."""
        chosen = self._s.signature_place if self._s.signature_place in PLACES else "br"
        if chosen not in self._disabled:
            return chosen
        for cand in (_OPPOSITE.get(chosen), _OTHER_EDGE.get(chosen), *PLACES):
            if cand is not None and cand not in self._disabled:
                return cand
        return None

    def _forget_missing(self) -> None:
        """A stored PNG that is gone is forgotten, so the next switch-on opens
        the picker instead of repeating the note for ever."""
        self._s.signature_path = ""
        self._save()
        self._refresh_thumb()
        self._show_note(NOTE_MISSING)

    def _has_png(self) -> bool:
        """A PNG that exists AND decodes (cached by load_signature, so cheap):
        a corrupt file is as good as a missing one, and takes the same path."""
        return (bool(self._s.signature_path)
                and load_signature(self._s.signature_path) is not None)

    def _default_choose(self) -> str:
        return open_file(self.window(), PICKER_TITLE, "", PICKER_FILTER)

    def _show_note(self, text: str) -> None:
        self._note.setText(text)
        self._note.setVisible(bool(text))

    def _revert_off(self) -> None:
        self._switch.blockSignals(True)
        self._switch.setChecked(False)
        self._switch.blockSignals(False)
        self._block.setVisible(False)

    def _pick(self) -> bool:
        """Ask for a file and store it. True when a new PNG is now in place."""
        src = self._choose()
        if not src:
            return False
        try:
            dest = store_signature(src, folder=self._store_dir)
            alpha = has_alpha(src)   # the stored copy is always RGBA, so ask the original
        except Exception:   # unreadable / corrupt / huge: a note, never an exception into Qt
            self._show_note(NOTE_UNREADABLE)
            return False
        self._s.signature_path = dest
        self._save()
        self._show_note("" if alpha else NOTE_NO_ALPHA)
        self._refresh_thumb()
        return True

    def _refresh_thumb(self) -> None:
        pm = _thumbnail(self._s.signature_path) if self._has_png() else None
        if pm is None:
            self._thumb.clear()
        else:
            self._thumb.setPixmap(pm)

    def _on_switch(self, on: bool) -> None:
        if not on:
            self._block.setVisible(False)
            self._show_note("")
            self.changed.emit()
            return
        if self._s.signature_path and not self._has_png():
            self._revert_off()
            self._forget_missing()
            return
        if not self._s.signature_path:
            if not self._pick():
                self._revert_off()
                return
        self._block.setVisible(True)
        self.changed.emit()

    def _on_change(self) -> None:
        if self._pick():
            self.changed.emit()

    def _write(self, **kw) -> None:
        if self._loading:
            return
        for k, v in kw.items():
            setattr(self._s, k, v)
        self._pending[0] = True
        self._save_timer.start()
        self.changed.emit()

    def _on_place(self, place: str) -> None:
        self._write(signature_place=place)

    def _on_size(self, v: int) -> None:
        self._size_val.setText(f"{v} %")
        self._write(signature_size=v / 100.0)

    def _on_opacity(self, v: int) -> None:
        self._opacity_val.setText(f"{v} %")
        self._write(signature_opacity=v / 100.0)

    def _on_details(self, on: bool) -> None:
        self._write(signature_details=bool(on))
