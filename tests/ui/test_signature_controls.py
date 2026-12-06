"""SignatureControls: the Export/Share signature block."""
import pytest

pytest.importorskip("PySide6")
from PIL import Image  # noqa: E402

from nocturne.settings import Settings  # noqa: E402
from nocturne.ui.signature_controls import (  # noqa: E402
    NOTE_MISSING, NOTE_NO_ALPHA, SignatureControls,
)


def _png(path, alpha=True):
    Image.new("RGBA" if alpha else "RGB", (40, 12), (255, 255, 255, 128) if alpha else (255, 255, 255)).save(path)
    return str(path)


def _make(qtbot, tmp_path, settings=None, pick=None, alpha=True):
    s = settings or Settings()
    saves = []
    picks = []
    src = pick if pick is not None else _png(tmp_path / "sig.png", alpha)

    def choose():
        picks.append(1)
        return src

    c = SignatureControls(s, lambda: saves.append(1), choose_file=choose)
    qtbot.addWidget(c)
    c.show()
    qtbot.waitExposed(c)
    return c, s, saves, picks


def test_off_hides_block(qtbot, tmp_path):
    c, *_ = _make(qtbot, tmp_path)
    assert not c.is_on()
    assert c._block.isHidden()
    assert c.spec() is None


def test_first_on_opens_picker_cancel_reverts(qtbot, tmp_path):
    c, s, saves, picks = _make(qtbot, tmp_path, pick="")
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c._switch.click()
    assert picks == [1]
    assert not c.is_on() and not c._switch.isChecked()
    assert c._block.isHidden()
    assert seen == [] and s.signature_path == "" and saves == []


def test_choose_stores_and_shows_thumbnail(qtbot, tmp_path):
    c, s, saves, picks = _make(qtbot, tmp_path)
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c._switch.click()
    assert c.is_on() and not c._block.isHidden()
    assert s.signature_path.endswith("signature.png") and s.signature_path != str(tmp_path / "sig.png")
    assert c._thumb.pixmap() is not None and not c._thumb.pixmap().isNull()
    assert c.spec().path == s.signature_path
    assert seen and saves
    assert c._note.isHidden()


def test_controls_write_settings_and_emit_changed(qtbot, tmp_path):
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    seen = []
    c.changed.connect(lambda: seen.append(1))
    n = len(saves)
    c._place.setCurrentText("tl")
    assert s.signature_place == "tl"
    c._size.setValue(20)
    assert s.signature_size == pytest.approx(0.20) and c._size_val.text() == "20 %"
    c._opacity.setValue(50)
    assert s.signature_opacity == pytest.approx(0.50) and c._opacity_val.text() == "50 %"
    c._details.click()
    assert s.signature_details is True
    assert len(seen) == 4 and len(saves) - n == 4
    spec = c.spec()
    assert (spec.place, spec.size, spec.opacity, spec.details) == ("tl", 0.20, 0.50, True)


def test_second_instance_reads_same_settings(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText("bc")
    c._size.setValue(25)
    c._opacity.setValue(40)
    c._details.click()
    c2, *_ = _make(qtbot, tmp_path, settings=s)
    assert c2._place.currentText() == "bc"
    assert c2._size.value() == 25 and c2._opacity.value() == 40
    assert c2._details.isChecked()
    assert not c2.is_on()
    c2.set_on(True)            # no picker, no signal
    assert c2.is_on() and not c2._block.isHidden()


def test_missing_png_turns_off_with_note(qtbot, tmp_path):
    s = Settings()
    s.signature_path = str(tmp_path / "gone.png")
    c, _, saves, picks = _make(qtbot, tmp_path, settings=s)
    c._switch.click()
    assert not c.is_on() and c._block.isHidden()
    assert not c._note.isHidden() and c._note.text() == NOTE_MISSING
    assert picks == []
    c.set_on(True)
    assert not c.is_on() and c.spec() is None


def test_no_alpha_note(qtbot, tmp_path):
    c, *_ = _make(qtbot, tmp_path, alpha=False)
    c._switch.click()
    assert c.is_on()
    assert not c._note.isHidden() and c._note.text() == NOTE_NO_ALPHA


def test_unreadable_file_shows_note_and_stays_off(qtbot, tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    c, s, *_ = _make(qtbot, tmp_path, pick=str(bad))
    c._switch.click()
    assert not c.is_on() and s.signature_path == ""
    assert not c._note.isHidden()


@pytest.mark.parametrize("selected,disabled,expected", [
    ("bl", "bl", "br"), ("br", "br", "bl"), ("bc", "bc", "br"), ("tl", "br", "tl")])
def test_disable_place_moves_selection_to_opposite_corner(qtbot, tmp_path, selected, disabled, expected):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText(selected)
    c.disable_place(disabled)
    assert c._place.currentText() == expected and s.signature_place == expected
    from nocturne.core.signature import PLACES
    btn = c._place.buttons()[PLACES.index(disabled)]
    assert not btn.isEnabled()
    c.disable_place(None)
    assert btn.isEnabled()
