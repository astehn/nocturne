"""The Signature controls: a switch for Export and Share, the setup in Settings.

The PNG, size, opacity, capture details and the default place are set once, in
Settings ▸ Signature (Andreas, 2026-12-20: he could not find them in Export).
Export and Share show only the switch and a per-picture place override: a
bright star in the usual corner is a per-image call, not a setting. On/off and
the override belong to the picture, so the owner restores them.
"""
from __future__ import annotations

import dataclasses
import os
from typing import Callable, Iterable

from PySide6.QtCore import Qt, Signal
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

SETTINGS_HINT = "PNG, size and opacity are set in Settings ▸ Signature."
SETTINGS_LINK = ('PNG, size and opacity: <a href="settings" style="color:{accent}; '
                 'text-decoration:none">Settings ▸ Signature…</a>')

PICKER_TITLE = "Choose your signature, a transparent PNG"
PICKER_FILTER = "Images (*.png *.tif *.tiff *.webp)"
NOTE_MISSING = "Signature PNG not found — choose it again"
NOTE_NO_ALPHA = "This PNG has no transparency, so it will show as a box"
NOTE_UNREADABLE = "Could not read that file — choose another"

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
    """The switch, for Export and Share. Writes settings only when the first
    switch-on has to ask for a PNG (or forgets one that has gone)."""
    changed = Signal()

    def __init__(self, settings, save_settings: Callable[[], None], parent=None,
                 choose_file: Callable[[], str] | None = None,
                 store_dir: str | None = None,
                 open_settings: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self._store_dir = store_dir
        self._s = settings
        self._save = save_settings
        self._choose = choose_file or self._default_choose
        self._open_settings = open_settings
        self._loading = False
        self._disabled: frozenset[str] = frozenset()
        self._override: str | None = None      # this picture's place, when not the default
        self._available = True
        self._unavailable_reason = ""
        self._held_on = False        # the choice, while the switch is greyed out
        self._covered_note = ""      # e.g. "no transparency", under a format's reason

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

        self._place = SegmentRow(_PLACE_LABELS, values=PLACES)
        self._place.setToolTip("Where it goes on this picture. "
                               "The default is set in Settings ▸ Signature.")
        place_row = QHBoxLayout()
        place_row.addWidget(QLabel("Place"))
        place_row.addWidget(self._place, 1)
        b.addLayout(place_row)

        self._hint = QLabel(SETTINGS_LINK.format(accent=theme.ACCENT) if open_settings
                            else SETTINGS_HINT)
        self._hint.setObjectName("stepDesc")
        self._hint.setWordWrap(True)
        if open_settings:
            self._hint.setTextFormat(Qt.TextFormat.RichText)
            self._hint.linkActivated.connect(lambda _h: self._open_settings())
        # Inside the block: outside it, the always-shown line pushed Export's
        # options card past the 1280x800 fold (test_export_panel's fit check).
        b.addWidget(self._hint)
        root.addWidget(self._block)

        self._block.setVisible(False)
        self._show_place()
        self._switch.toggled.connect(self._on_switch)
        self._place.currentTextChanged.connect(self._on_place)
        # A click on the place already shown (a fallback the title plate moved
        # it to) emits no change, but is still the user picking it.
        for p, btn in zip(PLACES, self._place.buttons()):
            btn.clicked.connect(lambda _c=False, p=p: self._on_place_clicked(p))

    # -- public API ------------------------------------------------------------
    def is_on(self) -> bool:
        """The picture's choice. While greyed out the switch SHOWS off, but the
        choice is kept for when the format can carry a signature again."""
        return self._held_on if not self._available else self._switch.isChecked()

    def set_on(self, on: bool) -> None:
        """Restore state without the picker or a `changed`. Stays off when no
        usable PNG is stored."""
        if on and self._s.signature_path and not self._has_png():
            self._forget_missing()      # gone, or a file that will not decode
        on = bool(on) and self._has_png()
        self._held_on = on
        self._switch.blockSignals(True)
        self._switch.setChecked(on and self._available)
        self._switch.blockSignals(False)
        self._block.setVisible(on and self._available)

    def place_override(self) -> str | None:
        return self._override

    def set_place_override(self, place: str | None) -> None:
        """Restore this picture's place without a `changed`. None = the default."""
        self._override = place if place in PLACES else None
        self._show_place()

    def set_available(self, ok: bool, reason: str = "") -> None:
        """Greyed out with the reason, for a format that cannot carry a signature.
        The switch keeps its state, so going back to TIFF/PNG restores it."""
        on = self.is_on()
        self._available = bool(ok)
        self._held_on = on
        self._switch.blockSignals(True)
        self._switch.setChecked(on and self._available)   # greyed reads as off
        self._switch.blockSignals(False)
        self._switch.setEnabled(self._available)
        self._block.setVisible(self._available and on)
        if not self._available:
            if not self._unavailable_reason:      # keep the note it covers up
                self._covered_note = self._note.text()
            self._show_note(reason)
        elif self._unavailable_reason and self._note.text() == self._unavailable_reason:
            self._show_note(self._covered_note)
            self._covered_note = ""
        self._unavailable_reason = "" if self._available else reason

    def reload(self) -> None:
        """Re-read the shared settings, after Settings (or a first-time pick in
        the other surface) changed them. Keeps on/off, the override and the
        disabled places."""
        on = self.is_on()
        if on and not self._has_png():
            on = False
        self._held_on = on
        self._switch.blockSignals(True)
        self._switch.setChecked(on and self._available)
        self._switch.blockSignals(False)
        self._block.setVisible(on and self._available)
        self._show_place()

    def spec(self) -> SignatureSpec | None:
        if not self.is_on() or not self._available or not self._has_png():
            return None
        place = self._effective_place()
        if place is None:         # every place is taken: unsigned beats overlapping
            return None
        return dataclasses.replace(spec_from_settings(self._s), place=place)

    def show_note(self, text: str) -> None:
        """The owner's way to say why an export went out unsigned."""
        self._show_note(text)

    def disable_places(self, places: Iterable[str]) -> None:
        """Take places out of play (Share's title plate covers them). A
        selection on one moves; an empty set restores everything."""
        self._disabled = frozenset(places)
        for p, btn in zip(PLACES, self._place.buttons()):
            btn.setEnabled(p not in self._disabled)
        self._show_place()

    # -- internals -------------------------------------------------------------
    def _chosen(self) -> str:
        if self._override in PLACES:
            return self._override
        return self._s.signature_place if self._s.signature_place in PLACES else "br"

    def _effective_place(self) -> str | None:
        """The chosen place, or when it is taken: the opposite corner on the
        same edge, then the same side on the other edge, then PLACES order."""
        chosen = self._chosen()
        if chosen not in self._disabled:
            return chosen
        for cand in (_OPPOSITE.get(chosen), _OTHER_EDGE.get(chosen), *PLACES):
            if cand is not None and cand not in self._disabled:
                return cand
        return None

    def _show_place(self) -> None:
        eff = self._effective_place()
        if eff is not None:
            self._loading = True
            self._place.setCurrentText(eff)
            self._loading = False

    def _forget_missing(self) -> None:
        """A stored PNG that is gone is forgotten, so the next switch-on opens
        the picker instead of repeating the note for ever."""
        self._s.signature_path = ""
        self._save()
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
        """First switch-on with no PNG yet: ask here rather than send the user
        to Settings for it. True when a new PNG is now in place."""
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
        return True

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

    def _on_place_clicked(self, place: str) -> None:
        if place != self._chosen() and place == self._place.currentText():
            self._on_place(place)

    def _on_place(self, place: str) -> None:
        if self._loading:
            return
        # The default is Settings' business; a click here is this picture's.
        self._override = None if place == (
            self._s.signature_place if self._s.signature_place in PLACES else "br") else place
        self.changed.emit()


class SignatureSettings(QWidget):
    """Settings ▸ Signature. Holds its edits until the dialog's OK: Cancel must
    leave both the settings and the stored PNG as they were, so a chosen file
    is only copied in by `commit_png` (the dialog calls it on OK)."""

    def __init__(self, settings, parent=None,
                 choose_file: Callable[[], str] | None = None,
                 store_dir: str | None = None) -> None:
        super().__init__(parent)
        self._s = settings
        self._store_dir = store_dir
        self._choose = choose_file or self._default_choose
        self._pending_src = ""       # chosen, not yet stored

        root = QVBoxLayout(self)
        intro = QLabel("Your mark for TIFF and PNG exports and for Share. Switch it on "
                       "per picture in Export or Share; these are the settings it uses.")
        intro.setObjectName("stepDesc")
        intro.setWordWrap(True)
        root.addWidget(intro)

        top = QHBoxLayout()
        self._thumb = QLabel()
        self._thumb.setFixedSize(*_THUMB)
        self._thumb.setStyleSheet("border: none;")
        top.addWidget(self._thumb, 0)
        top.addStretch(1)
        self._change = QPushButton("Choose…")
        self._change.clicked.connect(self._on_change)
        top.addWidget(self._change, 0)
        root.addLayout(top)
        self._note = QLabel()
        self._note.setObjectName("stepDesc")
        self._note.setWordWrap(True)
        self._note.hide()
        root.addWidget(self._note)

        self._place = SegmentRow(_PLACE_LABELS, values=PLACES)
        place_row = QHBoxLayout()
        place_row.addWidget(QLabel("Default place"))
        place_row.addWidget(self._place, 1)
        root.addLayout(place_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        self._size, self._size_val = _slider(grid, 0, "Size", SIZE_RANGE, 12)
        self._opacity, self._opacity_val = _slider(grid, 1, "Opacity", OPACITY_RANGE, 85)
        grid.setColumnStretch(1, 1)
        root.addLayout(grid)

        self._details = Switch()
        root.addWidget(switch_row("Capture details", self._details))
        root.addStretch(1)

        s = settings
        self._place.setCurrentText(s.signature_place if s.signature_place in PLACES else "br")
        # Only a slider the user MOVED is written back: 0.125 from an old file
        # must not become 0.13 because someone opened Settings to read a path.
        self._size0, self._opacity0 = _pct(s.signature_size), _pct(s.signature_opacity)
        self._size.setValue(self._size0)
        self._opacity.setValue(self._opacity0)
        self._size_val.setText(f"{self._size0} %")
        self._opacity_val.setText(f"{self._opacity0} %")
        self._details.setChecked(bool(s.signature_details))
        self._size.valueChanged.connect(lambda v: self._size_val.setText(f"{v} %"))
        self._opacity.valueChanged.connect(lambda v: self._opacity_val.setText(f"{v} %"))
        if s.signature_path and load_signature(s.signature_path) is None:
            self._show_note(NOTE_MISSING)
        self._refresh_thumb()

    def fields(self) -> dict:
        """The signature fields for `dataclasses.replace`, path excluded (it
        exists only after `commit_png`)."""
        s = self._s
        out = {"signature_place": self._place.currentText(),
               "signature_details": self._details.isChecked()}
        out["signature_size"] = (s.signature_size if self._size.value() == self._size0
                                 else self._size.value() / 100.0)
        out["signature_opacity"] = (s.signature_opacity if self._opacity.value() == self._opacity0
                                    else self._opacity.value() / 100.0)
        return out

    def commit_png(self) -> str | None:
        """Copy a chosen file in. Returns the stored path, or None when nothing
        was chosen. Raises when it cannot be read (the dialog stays open)."""
        if not self._pending_src:
            return None
        dest = store_signature(self._pending_src, folder=self._store_dir)
        self._pending_src = ""
        return dest

    def _shown_path(self) -> str:
        return self._pending_src or self._s.signature_path

    def _default_choose(self) -> str:
        return open_file(self.window(), PICKER_TITLE, "", PICKER_FILTER)

    def _show_note(self, text: str) -> None:
        self._note.setText(text)
        self._note.setVisible(bool(text))

    def _on_change(self) -> None:
        src = self._choose()
        if not src:
            return
        if load_signature(src) is None:
            self._show_note(NOTE_UNREADABLE)
            return
        self._pending_src = src
        self._show_note("" if has_alpha(src) else NOTE_NO_ALPHA)
        self._refresh_thumb()

    def _refresh_thumb(self) -> None:
        path = self._shown_path()
        pm = _thumbnail(path) if path and load_signature(path) is not None else None
        if pm is None:
            self._thumb.clear()
            self._change.setText("Choose…")
        else:
            self._thumb.setPixmap(pm)
            self._change.setText("Change…")


def _slider(grid, row, label, rng, default):
    lo, hi = _pct(rng[0]), _pct(rng[1])
    sl = ResetSlider(default, minimum=lo, maximum=hi)
    val = QLabel(f"{default} %")
    val.setMinimumWidth(40)
    val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    grid.addWidget(QLabel(label), row, 0)
    grid.addWidget(sl, row, 1)
    grid.addWidget(val, row, 2)
    return sl, val
