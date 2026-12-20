"""SignatureControls: the Export/Share signature block."""
import pytest

pytest.importorskip("PySide6")
from PIL import Image  # noqa: E402

from nocturne.settings import Settings  # noqa: E402
from nocturne.ui.signature_controls import (  # noqa: E402
    NOTE_MISSING, NOTE_NO_ALPHA, NOTE_UNREADABLE, SignatureControls, SignatureSettings,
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
    assert c.spec().path == s.signature_path
    assert seen and saves
    assert c._note.isHidden()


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


def test_every_place_disabled_means_no_spec(qtbot, tmp_path):
    from nocturne.core.signature import PLACES
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c.disable_places(PLACES)
    assert c.spec() is None
    c.disable_places(())
    assert c.spec() is not None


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


# -- the switch: place override ------------------------------------------------

def test_the_switch_has_no_size_opacity_or_png_controls(qtbot, tmp_path):
    """Set once, so they live in Settings ▸ Signature (Andreas, 2026-12-20)."""
    c, *_ = _make(qtbot, tmp_path)
    for attr in ("_size", "_opacity", "_details", "_thumb", "_change"):
        assert not hasattr(c, attr), attr


def test_place_override_is_this_pictures_and_never_saved(qtbot, tmp_path):
    c, s, saves, _ = _make(qtbot, tmp_path)
    c._switch.click()
    n = len(saves)
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c._place.setCurrentText("tl")
    assert c.spec().place == "tl" and c.place_override() == "tl"
    assert s.signature_place == "br" and len(saves) == n, "the default is untouched"
    assert seen == [1], "the canvas follows at once"
    c._place.setCurrentText("br")                # back to the default
    assert c.place_override() is None and c.spec().place == "br"


def test_override_restored_without_a_signal(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c.set_place_override("bc")
    assert c._place.currentText() == "bc" and c.spec().place == "bc" and seen == []
    c.set_place_override(None)
    assert c._place.currentText() == "br" and c.spec().place == "br"
    c.set_place_override("nonsense")
    assert c.place_override() is None


def test_no_override_follows_a_new_default(qtbot, tmp_path):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    s.signature_place = "tr"                     # Settings changed it
    c.reload()
    assert c._place.currentText() == "tr" and c.spec().place == "tr"
    c._place.setCurrentText("bl")
    s.signature_place = "tl"
    c.reload()
    assert c.spec().place == "bl", "an override outlives a new default"


def test_spec_uses_settings_size_opacity_details(qtbot, tmp_path):
    s = Settings()
    s.signature_size, s.signature_opacity, s.signature_details = 0.2, 0.5, True
    c, *_ = _make(qtbot, tmp_path, settings=s)
    c._switch.click()
    spec = c.spec()
    assert (spec.place, spec.size, spec.opacity, spec.details) == ("br", 0.2, 0.5, True)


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
    assert len(saves) == n and seen == []
    btn = c._place.buttons()[PLACES.index(disabled)]
    assert not btn.isEnabled()
    c.disable_places(())
    assert btn.isEnabled()
    assert c._place.currentText() == selected and c.spec().place == selected
    assert s.signature_place == "br"


@pytest.mark.parametrize("selected,disabled,expected", [
    ("br", {"br", "bl"}, "tr"), ("bl", {"bl", "br"}, "tl"), ("tl", {"tl", "tr", "bl"}, "bc"),
    ("br", {"br", "bl", "tr"}, "tl"), ("bc", {"bc", "br"}, "tl")])
def test_disable_places_fallback_order(qtbot, tmp_path, selected, disabled, expected):
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c._place.setCurrentText(selected)
    c.disable_places(disabled)
    assert c.spec().place == expected


# -- the switch: greyed for formats that cannot carry it -----------------------

def test_unavailable_greys_the_switch_and_keeps_its_state(qtbot, tmp_path):
    c, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    assert c.is_on() and c.spec() is not None
    c.set_available(False, "FITS carries no signature")
    assert not c._switch.isEnabled() and c._block.isHidden()
    assert not c._switch.isChecked(), "greyed reads as off, so it never looks signed"
    assert c.is_on(), "but the picture's choice is kept"
    c.reload()
    c.set_on(True)
    assert c.is_on() and not c._switch.isChecked() and c._block.isHidden()
    assert c.spec() is None, "never signed while unavailable"
    assert c._note.text() == "FITS carries no signature" and not c._note.isHidden()
    c.set_available(True)
    assert c._switch.isEnabled() and c._switch.isChecked()
    assert not c._block.isHidden() and c.spec() is not None
    assert c._note.isHidden(), "the reason goes with the format"


def test_off_stays_off_through_unavailable(qtbot, tmp_path):
    c, *_ = _make(qtbot, tmp_path)
    c.set_available(False, "x")
    c.set_available(True)
    assert not c.is_on() and not c._switch.isChecked()


def test_available_again_keeps_an_unrelated_note(qtbot, tmp_path):
    c, *_ = _make(qtbot, tmp_path, alpha=False)
    c._switch.click()
    assert c._note.text() == NOTE_NO_ALPHA
    c.set_available(True)
    assert c._note.text() == NOTE_NO_ALPHA
    c.set_available(False, "FITS carries no signature")
    c.set_available(False, "Layers carries no signature")
    assert c._note.text() == "Layers carries no signature"
    c.set_available(True)
    assert c._note.text() == NOTE_NO_ALPHA and not c._note.isHidden(), \
        "the warning the format's reason covered comes back"


def test_clicking_the_fallback_place_keeps_it(qtbot, tmp_path):
    from nocturne.core.signature import PLACES
    c, s, *_ = _make(qtbot, tmp_path)
    c._switch.click()
    c.disable_places({"br"})                     # Share's plate covers the default
    assert c.spec().place == "bl"
    seen = []
    c.changed.connect(lambda: seen.append(1))
    c._place.buttons()[PLACES.index("bl")].click()
    assert c.place_override() == "bl" and seen == [1]
    c.disable_places(())
    assert c.spec().place == "bl", "it stays where the user put it"


def test_settings_link_is_there_while_off(qtbot, tmp_path):
    s = Settings()
    c = SignatureControls(s, lambda: None, open_settings=lambda: None)
    qtbot.addWidget(c)
    c.show()
    assert not c.is_on() and not c._hint.isHidden()


def test_settings_link_calls_the_owner(qtbot, tmp_path):
    calls = []
    s = Settings()
    c = SignatureControls(s, lambda: None, open_settings=lambda: calls.append(1))
    qtbot.addWidget(c)
    c._hint.linkActivated.emit("settings")
    assert calls == [1]
    plain = SignatureControls(s, lambda: None)
    qtbot.addWidget(plain)
    assert "<a" not in plain._hint.text(), "no owner, no dead link"


# -- Settings ▸ Signature --------------------------------------------------------

def _panel(qtbot, tmp_path, settings=None, pick=None):
    s = settings or Settings()
    src = pick if pick is not None else _png(tmp_path / "chosen.png")
    p = SignatureSettings(s, choose_file=lambda: src, store_dir=str(tmp_path / "store"))
    qtbot.addWidget(p)
    return p, s


def test_settings_panel_shows_the_settings(qtbot, tmp_path):
    s = Settings()
    s.signature_place, s.signature_size, s.signature_opacity, s.signature_details = "tl", 0.2, 0.4, True
    s.signature_path = _png(tmp_path / "have.png")
    p, _ = _panel(qtbot, tmp_path, s)
    assert p._place.currentText() == "tl"
    assert (p._size.value(), p._opacity.value()) == (20, 40)
    assert p._size_val.text() == "20 %" and p._details.isChecked()
    assert p._thumb.pixmap() is not None and not p._thumb.pixmap().isNull()
    assert p._change.text() == "Change…"


def test_settings_panel_untouched_gives_back_the_exact_values(qtbot, tmp_path):
    s = Settings()
    s.signature_size, s.signature_opacity = 0.125, 0.855
    p, _ = _panel(qtbot, tmp_path, s)
    f = p.fields()
    assert f["signature_size"] == 0.125 and f["signature_opacity"] == 0.855
    assert p.commit_png() is None


def test_settings_panel_edits_reach_fields_not_settings(qtbot, tmp_path):
    p, s = _panel(qtbot, tmp_path)
    before = (s.signature_place, s.signature_size, s.signature_opacity, s.signature_details)
    p._place.setCurrentText("bc")
    p._size.setValue(25)
    p._opacity.setValue(50)
    p._details.click()
    assert (s.signature_place, s.signature_size, s.signature_opacity,
            s.signature_details) == before, "nothing is written before OK"
    assert p.fields() == {"signature_place": "bc", "signature_size": 0.25,
                          "signature_opacity": 0.5, "signature_details": True}
    assert p._size_val.text() == "25 %" and p._opacity_val.text() == "50 %"


def test_settings_panel_choose_stores_only_on_commit(qtbot, tmp_path):
    p, s = _panel(qtbot, tmp_path)
    assert p._change.text() == "Choose…"
    p._change.click()
    assert not (tmp_path / "store").exists(), "Cancel must leave the stored PNG alone"
    assert p._thumb.pixmap() is not None and p._change.text() == "Change…"
    assert s.signature_path == ""
    dest = p.commit_png()
    assert dest == str(tmp_path / "store" / "signature.png") and (tmp_path / "store" / "signature.png").is_file()


def test_settings_panel_unreadable_choice_is_refused(qtbot, tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"nope")
    p, s = _panel(qtbot, tmp_path, pick=str(bad))
    p._change.click()
    assert p._note.text() == NOTE_UNREADABLE and p.commit_png() is None


def test_settings_panel_notes_a_missing_png(qtbot, tmp_path):
    s = Settings()
    s.signature_path = str(tmp_path / "gone.png")
    p, _ = _panel(qtbot, tmp_path, s)
    assert p._note.text() == NOTE_MISSING and p._change.text() == "Choose…"

