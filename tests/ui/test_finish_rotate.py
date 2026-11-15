"""Finishing Rotate / Flip (his find 2026-11-15): turning a finished picture
must keep the whole edit, like Trim, instead of the Crop stage's discard."""
import numpy as np
import pytest

pytest.importorskip("PySide6")
from tests.ui.test_main_window import _make_fits, _trimmable, _window  # noqa: E402

from nocturne.core.orient import LABELS, OPS, orient_image  # noqa: E402
from nocturne.ui.pipeline import GEOMETRY_NAMES, ORIENT_NAME  # noqa: E402


def test_the_button_sits_after_trim_with_all_five_turns(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    acts = win._overflow.all_actions      # the full bar, whatever overflows
    assert acts.index(win._orient_act) == acts.index(win._trim_act) + 1
    menu = win._orient_act.menu()
    assert [a.text() for a in menu.actions()] == [
        "Rotate 90° right", "Rotate 90° left", "Rotate 180°",
        "Flip horizontal", "Flip vertical"]
    assert not win._orient_act.isEnabled()          # nothing open
    win.open_fits(_make_fits(tmp_path))
    assert win._orient_act.isEnabled()              # linear too: no stats change


@pytest.mark.parametrize("op", OPS)
def test_a_turn_appends_and_keeps_every_processing_step(qtbot, tmp_path, op):
    win = _trimmable(qtbot, tmp_path)
    before = [n for n, _ in win.project.entries()]
    assert "Stretch" in before and "Saturation" in before
    img = win.project.current()
    win._orient(op)
    names = [n for n, _ in win.project.entries()]
    assert names == before + [ORIENT_NAME]
    assert win.project.entries()[-1][1] == {"turn": op}
    assert np.array_equal(win.project.current().data, orient_image(img, op).data)
    assert f"Rotate / Flip ({LABELS[op]})" in win.log_panel.text()


def test_the_menu_entries_run_the_turns(qtbot, tmp_path):
    win = _trimmable(qtbot, tmp_path)
    h, w = win.project.current().data.shape[:2]
    win._orient_act.menu().actions()[0].trigger()
    assert win.project.current().data.shape[:2] == (w, h)
    assert win.project.entries()[-1][1] == {"turn": "right"}


def test_undo_takes_a_turn_back(qtbot, tmp_path):
    win = _trimmable(qtbot, tmp_path)
    img = win.project.current()
    win._orient("left")
    win._undo()
    assert np.array_equal(win.project.current().data, img.data)


def test_it_is_a_geometry_step_that_recipes_leave_out(qtbot, tmp_path):
    from nocturne.recipe import PRESET_EXCLUDED_NAMES
    assert ORIENT_NAME in GEOMETRY_NAMES and ORIENT_NAME in PRESET_EXCLUDED_NAMES


def _solved(win):
    from astropy.wcs import WCS
    from nocturne.core.catalog import objects_in_field
    from nocturne.tools.astap import SolveResult
    h, w = win.project.current().data.shape[:2]
    wc = WCS(naxis=2)
    wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wc.wcs.crval = [40.0, 61.0]
    wc.wcs.crpix = [w / 2 + 1.5, h / 2 - 2.0]
    wc.wcs.cd = [[-0.001, 0.0002], [0.0003, 0.0012]]
    wc.pixel_shape = (w, h)
    res = SolveResult(True, wc, 40.0, 61.0, 3.6)
    win._solve = (win._solve_sig(), res, objects_in_field(wc, (h, w)))
    return wc


def test_a_fresh_solve_is_turned_with_the_picture(qtbot, tmp_path):
    """A finished, noise-reduced picture often will not solve again; a quarter
    turn must not cost the annotations."""
    win = _trimmable(qtbot, tmp_path)
    old = _solved(win)
    h, w = win.project.current().data.shape[:2]
    corner = old.pixel_to_world(0, 0)               # the picture's top-left
    win._orient("right")
    sig, res, _objs = win._solve
    assert sig == win._solve_sig()                  # still fresh
    x, y = res.wcs.world_to_pixel(corner)
    assert (round(float(x)), round(float(y))) == (h - 1, 0)   # now top-right
    assert res.center_ra_deg == 40.0 and res.pixscale_arcsec == 3.6


def test_a_stale_solve_stays_stale(qtbot, tmp_path):
    win = _trimmable(qtbot, tmp_path)
    _solved(win)
    sig, res, objs = win._solve
    win._solve = (("stale",), res, objs)
    win._orient("flip_h")
    assert win._solve[0] != win._solve_sig()
    assert win._solve[1] is res                     # not "fixed" from an old framing


def test_the_share_video_before_frame_is_turned_too(qtbot, tmp_path):
    from nocturne.history.before_image import before_image
    win = _trimmable(qtbot, tmp_path)
    win._orient("left")
    before = before_image(win.project)
    assert before.data.shape == win.project.current().data.shape
    first = win.project.state_at(0)
    assert np.array_equal(before.data, orient_image(first, "left").data)


def test_provenance_names_the_turn(qtbot, tmp_path):
    import datetime
    from nocturne.core import provenance
    rep = provenance.build_report([(ORIENT_NAME, {"turn": "180"})], {}, app_version="1",
                                  date=datetime.date(2026, 11, 15))
    assert "1. Rotate / Flip — 180°" in rep


def test_undo_and_redo_across_a_turn_keep_the_solve(qtbot, tmp_path):
    """Review 2026-11-15: the turn replaced the only solve, so Cmd+Z put the
    picture back and lost the annotations the turn had just protected."""
    win = _trimmable(qtbot, tmp_path)
    _solved(win)
    original = win._solve
    win._orient("right")
    turned = win._solve
    win._undo()
    assert win._solve is original and win._solve[0] == win._solve_sig()
    win._redo()
    assert win._solve is turned and win._solve[0] == win._solve_sig()


def test_a_new_picture_cannot_inherit_a_turned_solve(qtbot, tmp_path):
    win = _trimmable(qtbot, tmp_path)
    _solved(win)
    win._orient("left")
    assert win._turned_solves
    other = tmp_path / "other"
    other.mkdir()
    win.open_fits(_make_fits(other))
    assert win._turned_solves == {}


def test_enhancements_reset_still_walks_back_over_a_turn(qtbot, tmp_path):
    from tests.ui.test_step_commit_model import _win
    win = _win(qtbot, tmp_path)
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("enhancements")
    win._enhance("Boost Red")
    win._orient("180")
    win._go_to_id("enhancements")
    win._sync_step_controls()
    assert [n for n, _ in win.project.entries()][-2:] == ["Boost Red", ORIENT_NAME]
    assert win._panel.reset_step_btn.isEnabled()


def _crop_on_current(win, box):
    """Apply Crop with the box drawn on the picture as it is shown now."""
    from nocturne.core.crop import CropParams
    win._ask_geometry = lambda names, label: True
    win._apply_geometry("Crop", CropParams(bounds=box), shape="Free")


@pytest.mark.parametrize("op", OPS)
def test_a_crop_after_a_turn_cuts_what_the_box_showed(qtbot, tmp_path, op):
    """Review 2026-11-15: the box is drawn on the turned picture, but the crop
    lands before the turn; on a non-square frame it cut the wrong region."""
    from nocturne.history.before_image import before_image
    win = _trimmable(qtbot, tmp_path)
    win._orient(op)
    shown = before_image(win.project).data          # the turned picture, unprocessed
    h, w = shown.shape[:2]
    box = (2, h // 2, 3, w - 4)
    _crop_on_current(win, box)
    t, b, l, r = win.project.entries()[-1][1].bounds
    cut = win.project.current().data
    kept = orient_image(type(win.project.current())(cut, is_linear=True), op).data
    assert np.array_equal(kept, shown[box[0]:box[1], box[2]:box[3]])


def test_a_crop_after_a_trim_cuts_what_the_box_showed(qtbot, tmp_path, monkeypatch):
    from tests.ui.test_main_window import _FakeTrim
    from nocturne.history.before_image import before_image
    import nocturne.ui.main_window as mw
    win = _trimmable(qtbot, tmp_path)
    h, w = win.project.current().data.shape[:2]
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _FakeTrim((2, h - 2, 3, w - 3)))
    win._trim()
    shown = before_image(win.project).data
    box = (1, 9, 2, 12)
    _crop_on_current(win, box)
    assert np.array_equal(win.project.current().data, shown[1:9, 2:12])


def test_undoing_a_turn_stays_on_the_current_stage(qtbot, tmp_path):
    win = _trimmable(qtbot, tmp_path)
    stage = win.current_stage_id()
    win._orient("right")
    win._undo()
    assert win.current_stage_id() == stage
    assert "crop" not in win._done_ids() or "Crop" in [n for n, _ in win.project.entries()]


def test_the_discard_confirm_names_a_late_turn():
    from nocturne.ui.main_window import MainWindow
    note = MainWindow._late_geometry_note
    e = [("Crop", ""), ("Stretch", 0.3), ("Rotate / Flip", {"turn": "right"})]
    assert note(e, 1) == " Your Rotate / Flip made after processing goes too."
    assert note(e + [("Trim", {})], 1) == \
        " Your Rotate / Flip and Trim made after processing go too."
    assert note(e[:2], 1) == ""
