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
    assert len(seen) == 4, "changed stays immediate: the canvas follows the slider"
    assert len(saves) == n, "the SAVE waits for the debounce"
    c.flush_save()
    assert len(saves) - n == 1, "four ticks, one write"
    c.flush_save()
    assert len(saves) - n == 1, "nothing pending, nothing written"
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
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c._switch.click()
    assert not c.is_on() and c._block.isHidden()
    assert not c._note.isHidden() and c._note.text() == NOTE_MISSING
    assert picks == [] and seen == []
    assert s.signature_path == "" and saves


def test_missing_png_second_switch_on_reaches_picker(qtbot, tmp_path):
    s = Settings()
    s.signature_path = str(tmp_path / "gone.png")
    c, _, _, picks = _make(qtbot, tmp_path, settings=s)
    c._switch.click()
    assert picks == []
    c._switch.click()
    assert picks == [1] and c.is_on()
    assert s.signature_path.endswith("signature.png")


def test_set_on_with_missing_png_shows_note(qtbot, tmp_path):
    s = Settings()
    s.signature_path = str(tmp_path / "gone.png")
    c, *_ = _make(qtbot, tmp_path, settings=s)
    c.set_on(True)
    assert not c.is_on() and c.spec() is None
    assert c._note.text() == NOTE_MISSING and not c._note.isHidden()
    assert s.signature_path == ""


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
    from nocturne.core.signature import PLACES
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText(selected)
    n = len(saves)
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c.disable_places({disabled})
    assert c._place.currentText() == expected
    assert c.spec().place == expected
    assert s.signature_place == selected and len(saves) == n and seen == []
    btn = c._place.buttons()[PLACES.index(disabled)]
    assert not btn.isEnabled()
    c.disable_places(())
    assert btn.isEnabled()
    assert c._place.currentText() == selected and c.spec().place == selected
    assert s.signature_place == selected


@pytest.mark.parametrize("selected,disabled,expected", [
    ("br", {"br", "bl"}, "tr"), ("bl", {"bl", "br"}, "tl"), ("tl", {"tl", "tr", "bl"}, "bc"),
    ("br", {"br", "bl", "tr"}, "tl"), ("bc", {"bc", "br"}, "tl")])
def test_disable_places_fallback_order(qtbot, tmp_path, selected, disabled, expected):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText(selected)
    c.disable_places(disabled)
    assert c.spec().place == expected and s.signature_place == selected


def test_every_place_disabled_means_no_spec(qtbot, tmp_path):
    from nocturne.core.signature import PLACES
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c.disable_places(PLACES)
    assert c.spec() is None
    c.disable_places(())
    assert c.spec() is not None


def test_choosing_a_place_while_one_is_disabled_is_saved(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText("bl")
    c.disable_places({"bl"})
    c._place.setCurrentText("tr")
    assert s.signature_place == "tr"
    c.disable_places(())
    assert c.spec().place == "tr"


def test_save_debounced_then_written_by_timer(qtbot, tmp_path):
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    n = len(saves)
    for v in range(10, 30):
        c._size.setValue(v)
    assert len(saves) == n
    qtbot.waitUntil(lambda: len(saves) == n + 1, timeout=3000)
    qtbot.wait(600)
    assert len(saves) == n + 1


def test_pending_save_flushed_on_hide(qtbot, tmp_path):
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    n = len(saves)
    c._size.setValue(22)
    c.hide()
    assert len(saves) == n + 1


def test_pending_save_flushed_on_destroy(qtbot, tmp_path):
    import shiboken6
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    n = len(saves)
    c._size.setValue(22)
    # Deleted while still shown, as a panel rebuild does: no hide first.
    c.setParent(None)
    shiboken6.delete(c)
    assert len(saves) == n + 1


def test_reload_follows_a_sibling_that_changed_the_shared_settings(qtbot, tmp_path):
    first, s, _saves, _picks = _make(qtbot, tmp_path)
    first._switch.click()
    assert first.is_on()
    second = SignatureControls(s, lambda: None)
    qtbot.addWidget(second)
    second.set_on(True)
    second._size.setValue(25)
    second._opacity.setValue(40)
    second._place.setCurrentText("tl")
    assert first._size.value() != 25, "fixture: the first one still shows the old values"
    first.reload()
    assert (first._size.value(), first._opacity.value(), first._place.currentText()) \
        == (25, 40, "tl")
    assert first._size_val.text() == "25 %"
    assert first.spec() == second.spec()
    assert first.is_on() and not first._block.isHidden()


def test_reload_keeps_off_and_disabled_places(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c.disable_places(["br"])
    assert c.spec().place != "br"
    c.reload()
    assert c.spec().place != "br" and s.signature_place == "br"
    c._switch.click()                      # off
    c.reload()
    assert not c.is_on() and c._block.isHidden()


def test_a_corrupt_png_is_treated_as_missing(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    s.signature_path = str(bad)
    c.set_on(True)
    assert not c.is_on() and c._note.text() == NOTE_MISSING
    assert s.signature_path == ""


def test_a_store_goes_under_the_given_folder(qtbot, tmp_path):
    folder = tmp_path / "sandbox" / "signature"
    s = Settings()
    c = SignatureControls(s, lambda: None, choose_file=lambda: _png(tmp_path / "in.png"),
                          store_dir=str(folder))
    qtbot.addWidget(c)
    c._switch.click()
    assert s.signature_path == str(folder / "signature.png")
    assert (folder / "signature.png").is_file()
