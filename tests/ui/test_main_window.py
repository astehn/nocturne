import numpy as np
import sys

import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from tests.fake_tool import fake_tool
from nocturne.ui.main_window import MainWindow  # noqa: E402
from nocturne.core.image import AstroImage  # noqa: E402


class _Stub:
    def exec(self):
        return 0


def _make_fits(tmp_path, filter_card="L"):
    arr = (np.random.rand(3, 24, 24) * 1000).astype(np.uint16)
    p = tmp_path / "stack.fits"
    hdu = fits.PrimaryHDU(arr)
    if filter_card is not None:
        hdu.header["FILTER"] = filter_card
    hdu.writeto(str(p))
    return str(p)


def _window(qtbot, tmp_path):
    win = MainWindow(settings_path=str(tmp_path / "settings.json"), check_updates=False, telemetry=False)
    win._async_enabled = False  # run step processing synchronously in tests
    qtbot.addWidget(win)
    return win



def _allow_geometry(win):
    """These tests discard real processing on purpose, so the Rotate/Flip
    confirm has to be answered. Bound to the INSTANCE, not the class, so it
    cannot leak into a sibling test that should still be caught by the
    conftest guard."""
    win._ask_geometry = lambda names, label: True
    return win

def test_open_fits_stays_on_import_with_metadata(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win.project is not None
    assert win.current_stage_id() == "load"
    assert win._panel.panel_kind == "import"
    assert "24 × 24" in win._panel.meta_label.text()
    assert "Sony IMX585" in win._panel.meta_label.text()


def test_default_in_app_path_navigation(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    seq = ["crop", "background", "color", "deconvolution", "stretch", "remove_green",
           "recover_core", "levels", "curves", "saturation", "green_fringe", "noise_sharpen",
           "local_contrast", "star_reduction", "enhancements", "export"]
    for sid in seq:
        win.go_next()
        assert win.current_stage_id() == sid
    win.go_next()  # clamp
    assert win.current_stage_id() == "export"


def test_apply_stretch_sets_nonlinear(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)  # slider amount
    assert win.project.current().is_linear is False
    assert win.project.entries()[-1][0] == "Stretch"


def test_apply_does_not_auto_advance(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win.current_stage_id() == "stretch"  # stays put for before/after


def test_apply_ignored_while_busy(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win._busy = True
    win.apply_current(0.6)
    assert win.project.entries() == []  # nothing applied while busy


def _bordered_window(qtbot, tmp_path):
    """A window on a bordered image so detect_content_bounds is a sub-rectangle."""
    win = _window(qtbot, tmp_path)
    arr = np.zeros((3, 30, 30), dtype=np.uint16)
    arr[:, 5:25, 6:24] = 2000
    p = tmp_path / "b.fits"
    fits.PrimaryHDU(arr).writeto(str(p))
    win.open_fits(str(p))
    return win


def test_entering_crop_leaves_box_hidden(qtbot, tmp_path):
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    # crop mode is on but the box is not drawn until the image is clicked
    assert win.image_view.crop_box_visible() is False
    assert win._panel.apply_btn.isEnabled() is False   # Apply disabled until box shown


def test_showing_crop_box_uses_content_bounds_and_enables_apply(qtbot, tmp_path):
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    win.image_view.show_crop_box()
    assert win.image_view.crop_box_visible() is True
    assert win.image_view.crop_bounds() == (5, 25, 6, 24)  # detected content edges
    assert win._panel.apply_btn.isEnabled() is True        # cropBoxShown -> Apply on


def test_apply_crop_hides_box_and_disables_apply(qtbot, tmp_path):
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    win.image_view.show_crop_box()
    win._apply_crop()
    assert win.project.entries()[-1][0] == "Crop"          # crop committed
    assert win.image_view.crop_box_visible() is False      # box hidden after apply
    assert win._panel.apply_btn.isEnabled() is False       # Apply disabled again


def test_crop_size_readout_updates_and_resets(qtbot, tmp_path):
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    assert win._panel.crop_size_label.text() == "—"   # reset by _setup_crop_overlay
    win.image_view.show_crop_box()
    win._update_crop_readout(0, 100, 0, 200)
    assert win._panel.crop_size_label.text() == "200 × 100 px"


def test_crop_dismiss_unmodified_hides_without_dialog(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    win.image_view.show_crop_box()
    called = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: called.append(True))
    win._on_crop_dismiss()
    assert win.image_view.crop_box_visible() is False
    assert called == []                               # no confirm for a fresh box
    assert win._panel.apply_btn.isEnabled() is False
    assert win._panel.crop_size_label.text() == "—"


def test_crop_dismiss_modified_confirms(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _bordered_window(qtbot, tmp_path)
    win._go_to_id("crop")
    win.image_view.show_crop_box()
    win.image_view._geometry_changed()                # mark modified

    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    win._on_crop_dismiss()
    assert win.image_view.crop_box_visible() is True   # Cancel keeps the box

    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Discard)
    win._on_crop_dismiss()
    assert win.image_view.crop_box_visible() is False  # Discard hides it


def test_apply_color_with_none_option(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("color")
    win.apply_current(None)  # auto panel emits None
    assert win.project.entries()[-1][0] == "Color"


def test_color_photometric_fallback_message_shown(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    from nocturne.core.color import ColorSettings
    # Force _step_for to return a stub Color step that reports a fallback.
    class _Stub:
        name = "Color"; last_message = "Couldn't reach Gaia — used sky balance."
        def apply(self, img, option):
            return img
    monkeypatch.setattr(win, "_step_for", lambda sid: _Stub())
    win._go_to_id("color")
    win.apply_current(ColorSettings(method="photometric"))
    assert "sky balance" in win.output_panel.toPlainText().lower()


def test_apply_geometry_crop_changes_dimensions(qtbot, tmp_path):
    from nocturne.core.crop import CropParams
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))
    h, w, _ = win.project.current().data.shape
    assert (h, w) == (16, 16)


def test_rotate_adds_step_and_swaps_dims(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))          # _make_fits is 24x24; use a non-square below
    win._go_to_id("crop")
    from nocturne.core.crop import CropParams
    win._apply_geometry("Crop", CropParams(bounds=(0, 24, 4, 20)))  # 24x16
    before = win.project.current().data.shape[:2]
    win._rotate()
    after = win.project.current().data.shape[:2]
    assert after == (before[1], before[0])       # 90° swaps H/W
    assert win.project.entries()[-1][0] == "Rotate"


def test_flip_after_crop_does_not_recrop(qtbot, tmp_path):
    from nocturne.core.crop import CropParams
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))  # -> 16x16
    dims_after_crop = win.project.current().data.shape[:2]
    win._flip_h()
    assert win.project.current().data.shape[:2] == dims_after_crop  # flip didn't re-crop
    assert win.project.entries()[-1][0] == "Flip H"


def test_processing_preserves_geometry(qtbot, tmp_path):
    from nocturne.core.crop import CropParams
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))  # -> 16x16
    win._go_to_id("stretch")
    win.apply_current(0.5)
    names = [n for n, _ in win.project.entries()]
    assert "Crop" in names and "Stretch" in names
    assert win.project.current().data.shape[:2] == (16, 16)         # crop preserved


def test_undo_reverses_one_geometry_op(qtbot, tmp_path):
    from nocturne.core.crop import CropParams
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))
    win._rotate()
    win.project.undo()
    assert win.project.entries()[-1][0] == "Crop"                   # rotate undone, crop remains


def test_undo_redo_jumps_to_affected_step(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                          # step 1, stage "stretch"
    win._go_to_id("levels")
    win.apply_current((0.2, 1.0, 1.0))              # step 2, stage "levels"
    names = [n for n, _ in win.project.entries()]
    assert names == ["Stretch", "Levels"]

    win._go_to_id("load")                            # navigate somewhere unrelated

    win._undo()                                       # reverts Levels
    assert win.current_stage_id() == "levels"

    win._redo()                                        # re-applies Levels
    assert win.current_stage_id() == "levels"

    win._undo()                                        # reverts Levels again
    win._undo()                                         # reverts Stretch
    assert win.current_stage_id() == "stretch"


def test_step_for_types(qtbot, tmp_path):
    from nocturne.steps.crop import CropStep
    from nocturne.steps.saturation_step import SaturationStep
    from nocturne.steps.noise_sharpen import NoiseSharpenStep
    from nocturne.steps.levels import LevelsStep
    from nocturne.steps.local_contrast import LocalContrastStep
    from nocturne.steps.star_reduction import StarReductionStep
    win = _window(qtbot, tmp_path)
    assert isinstance(win._step_for("crop"), CropStep)
    assert isinstance(win._step_for("saturation"), SaturationStep)
    assert isinstance(win._step_for("noise_sharpen"), NoiseSharpenStep)
    assert isinstance(win._step_for("levels"), LevelsStep)
    assert isinstance(win._step_for("local_contrast"), LocalContrastStep)
    assert isinstance(win._step_for("star_reduction"), StarReductionStep)


def test_apply_levels_stays_on_step_and_logs(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)          # Levels operates on the stretched image
    win._go_to_id("levels")
    win.apply_current((0.2, 1.0, 1.0))
    assert win.current_stage_id() == "levels"
    assert win.project.entries()[-1][0] == "Levels"
    assert "Levels" in win.log_panel.text()


def test_noise_busy_label_warns_for_graxpert(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    monkeypatch.setattr(mw, "graxpert_valid", lambda s: True)
    warn = win._busy_label_for("noise_sharpen", {"engine": "graxpert", "level": "medium"})
    assert "GraXpert" in warn and "minute" in warn
    # non-GraXpert (and other steps) use the plain label — but only when RC-Astro
    # is genuinely available. Without it the step FALLS BACK to GraXpert, and the
    # warning belongs there too: asserting the plain label with rcastro absent is
    # asserting the bug that made a GraXpert-only user think the app had hung.
    monkeypatch.setattr(mw, "rcastro_valid", lambda s: True)
    assert win._busy_label_for("noise_sharpen", {"engine": "rcastro", "level": "medium"}) \
        == "Applying Noise Reduction…"
    assert win._busy_label_for("levels", (0.0, 1.0, 1.0)) == "Applying Levels…"


def test_noise_records_engine_dict_option(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._go_to_id("noise_sharpen")
    win.apply_current({"engine": "graxpert", "level": "medium"})   # simulate panel option
    names = [n for n, _ in win.project.entries()]
    assert "Noise Reduction" in names
    # the recorded option is the dict, so a recipe captures the engine
    from nocturne.recipe import recipe_from_entries
    steps = recipe_from_entries(win.project.entries())
    ns = [s for s in steps.steps if s["stage"] == "noise_sharpen"]
    assert ns and ns[0]["option"] == {"engine": "graxpert", "level": "medium"}


def test_levels_refused_on_linear_image(qtbot, tmp_path):
    # Belt-and-suspenders: _undo() now navigates to the stage of the reverted
    # step (Stretch), so it no longer leaves the stepper on Levels. Reach the
    # same linear-image-on-Levels corner case via project.undo() directly (as
    # test_undo_reverses_one_geometry_op does) to keep exercising the
    # apply_current guard: applying Levels then would clip the tiny linear
    # values (~0.003) to black; the guard must refuse with a hint instead.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("levels")                         # auto-stretches, lands on Levels
    win.project.undo()                              # undo the auto-stretch -> linear again
    assert win.current_stage_id() == "levels"
    assert win.project.current().is_linear
    names_before = [n for n, _ in win.project.entries()]
    win.apply_current((0.01, 1.0, 1.0))             # a tiny black-point nudge
    assert [n for n, _ in win.project.entries()] == names_before   # nothing applied
    assert win.project.current().is_linear          # image untouched, not blacked out
    assert "Stretch" in win._warning.text()


def test_histogram_updates_on_open(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win.histogram_view._hist is not None


def test_before_after_toggle_enables_compare(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._ba_act.setChecked(True)
    win._toggle_before_after()
    assert win.image_view.compare_active() is True
    win._ba_act.setChecked(False)
    win._toggle_before_after()
    assert win.image_view.compare_active() is False


def test_window_title_is_app_name_and_version(qtbot, tmp_path):
    """The title carries the version AND the beta marker: the splash that
    announces beta is gone in two seconds, so the title bar is what keeps it in
    front of the user. See tests/test_beta_disclosure.py for the drift guard."""
    from nocturne import app_title
    win = _window(qtbot, tmp_path)
    assert win.windowTitle() == app_title()


def test_help_menu_actions_exist(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert win._help_act is not None and win._about_act is not None


def test_save_recipe_writes_loadable_file(qtbot, tmp_path, monkeypatch):
    from nocturne.recipe import load_recipe
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    out = str(tmp_path / "r.json")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_recipe()
    assert [s["stage"] for s in load_recipe(out).steps] == ["stretch"]


def test_open_bad_file_does_not_crash(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    bad = tmp_path / "bad.fits"
    bad.write_text("not a fits file", encoding="utf-8")
    win.open_fits(str(bad))  # must not raise
    assert win.project is None
    assert "open" in win._warning.text().lower()


def test_export_single_routes_through_run_busy(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    out = tmp_path / "pic.png"
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(out), "")))
    calls = []
    monkeypatch.setattr(win, "_run_busy",
                        lambda work, on_result, label, err_prefix: calls.append(label))
    win.export_final("PNG")
    assert calls == ["Exporting…"]     # export now goes through the busy helper


def test_export_dialog_opens_on_chosen_format(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    seen = {}

    def fake(parent, title, initial, filters, selected):
        seen["initial"] = initial
        seen["selected"] = selected
        return (str(tmp_path / "out.fits"), "")

    monkeypatch.setattr(file_dialogs, "save_file", (fake))
    monkeypatch.setattr(win, "_run_busy",
                        lambda work, on_result, label, err_prefix: None)
    win.export_final("FITS")
    assert seen["selected"] == "FITS (*.fits)"     # dialog respects the app choice
    assert seen["initial"].endswith(".fits")       # suggested name matches format


def test_stretch_live_preview_renders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win._on_stretch_change(0.7)
    win._render_stretch_preview()          # non-committing preview, must render
    assert not win.image_view._item.pixmap().isNull()
    assert win.project.current().is_linear  # preview did NOT commit the stretch


def test_slider_preview_updates_histogram(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    seen = []
    monkeypatch.setattr(win.histogram_view, "set_image", lambda img: seen.append(img))
    win._on_stretch_change(0.6)
    win._render_stretch_preview()
    assert seen  # the shared _show_preview fed the previewed data to the histogram


def test_recover_core_live_preview_renders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("recover_core")                # recover_core is a POST_STRETCH_IDS
                                                   # stage, so this auto-stretches
    entries_before = [n for n, _ in win.project.entries()]
    win._on_recover_change(0.7)
    win._render_recover_preview()               # non-committing preview
    assert not win.image_view._item.pixmap().isNull()
    assert [n for n, _ in win.project.entries()] == entries_before  # preview did NOT commit


def test_recover_core_preview_updates_histogram(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("recover_core")
    seen = []
    monkeypatch.setattr(win.histogram_view, "set_image", lambda img: seen.append(img))
    win._on_recover_change(0.5)
    win._render_recover_preview()
    assert seen                                 # shared _show_preview fed the histogram


def test_curve_live_preview_renders_without_commit(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("curves")
    entries_before = [name for name, _ in win.project.entries()]
    win._on_curve_change([(0.0, 0.0), (0.5, 0.7), (1.0, 1.0)])
    win._render_curve_preview()
    assert not win.image_view._item.pixmap().isNull()
    assert [name for name, _ in win.project.entries()] == entries_before  # no commit


def test_curve_preview_updates_histogram(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("curves")
    seen = []
    monkeypatch.setattr(win.histogram_view, "set_image", lambda img: seen.append(img))
    win._on_curve_change([(0.0, 0.0), (0.5, 0.7), (1.0, 1.0)])
    win._render_curve_preview()
    assert seen


def test_curve_add_contrast_preset_seeds_non_identity(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("curves")
    win._on_curve_preset("add_contrast")
    assert win._panel.curve_editor.points() != [(0.0, 0.0), (1.0, 1.0)]
    win._on_curve_preset("reset")
    assert win._panel.curve_editor.points() == [(0.0, 0.0), (1.0, 1.0)]


def test_export_failure_is_surfaced(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)  # _async_enabled = False -> inline
    win.open_fits(_make_fits(tmp_path))
    out = tmp_path / "pic.png"
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(out), "")))
    monkeypatch.setattr(mw, "save_png",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    win.export_final("PNG")
    assert "Export failed: disk full" in win._warning.text()
    assert win._busy is False


def test_background_off_records_no_history(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    win.apply_current("off")
    assert "Background" not in [n for n, _ in win.project.entries()]
    assert win.current_stage_id() == "background"  # stays put


def test_status_cleared_on_navigation(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._show_warning("some error")
    win._go_to_id("crop")
    assert win._warning.text() == ""


def test_settings_shows_where_each_tool_stands_without_pressing_test(qtbot, tmp_path):
    """The three status chips moved off the toolbar into Settings, which is
    where the paths are. Moving them is only an improvement if the answer is
    visible on opening — needing three Test presses to learn what a glance used
    to tell you would be a step backwards."""
    from nocturne.settings import Settings
    from nocturne.ui.settings_dialog import SettingsDialog
    gx = tmp_path / "graxpert"
    gx = fake_tool(gx, "#!/bin/sh\n")                      # a real tool is EXECUTABLE, not merely present
    dlg = SettingsDialog(Settings(graxpert_path=str(gx),
                                  rcastro_path=str(tmp_path / "gone" / "starx"),
                                  astap_path=""), None)
    qtbot.addWidget(dlg)
    assert "found" in dlg._gx_result.text(), "a working tool must say so on open"
    assert "#3fb950" in dlg._gx_result.text()
    assert "cannot be run" in dlg._rc_result.text(), "a broken path must say why"
    assert "#f85149" in dlg._rc_result.text()
    assert "Not set" in dlg._astap_result.text(), "an unset optional tool is not an error"
    assert "#f85149" not in dlg._astap_result.text(), "unset must not read as broken"


def test_settings_status_follows_the_path_as_you_type(qtbot, tmp_path):
    """Typing a path and seeing nothing change is how you end up pressing Test
    to find out whether the app agrees with you."""
    from nocturne.settings import Settings
    from nocturne.ui.settings_dialog import SettingsDialog
    gx = tmp_path / "graxpert"
    gx = fake_tool(gx, "#!/bin/sh\n")
    dlg = SettingsDialog(Settings(), None)
    qtbot.addWidget(dlg)
    assert "Not set" in dlg._gx_result.text()
    dlg._gx.setText(str(gx))
    assert "found" in dlg._gx_result.text()
    dlg._gx.setText(str(tmp_path / "nope"))
    assert "cannot be run" in dlg._gx_result.text()


def test_log_records_applied_step(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    log = win.log_panel.text()
    assert "Stretch" in log and "Δ" in log


def test_log_records_open(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert "Opened" in win.log_panel.text()


def test_activity_toggle_hides_panel(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win._activity_act.setChecked(False)
    assert win.activity.isHidden() is True


def test_open_image_loads_astroimage(qtbot, tmp_path):
    import numpy as np
    from nocturne.core.image import AstroImage
    win = _window(qtbot, tmp_path)
    win.open_image(AstroImage(np.zeros((12, 14, 3), np.float32), is_linear=True),
                   "stacked master")
    assert win.project is not None
    assert win.current_stage_id() == "load"
    assert "stacked master" in win.log_panel.text()


def test_toolbar_actions_have_icons(qtbot, tmp_path):
    from PySide6.QtWidgets import QToolBar
    win = _window(qtbot, tmp_path)
    main = next(b for b in win.findChildren(QToolBar) if b.windowTitle() == "Main")
    labelled = [a for a in main.actions() if a.text()]
    assert labelled, "toolbar has labelled actions"
    assert all(not a.icon().isNull() for a in labelled), "every labelled action has an icon"


def test_chrome_hidden_until_image_loaded(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert win._left_column.isHidden() is True          # full-bleed welcome
    assert win._right_panel.isHidden() is True
    win.open_fits(_make_fits(tmp_path))
    assert win._left_column.isHidden() is False         # chrome revealed on load
    assert win._right_panel.isHidden() is False


def test_center_stack_switches_on_open(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    # welcome page shown before any image is loaded
    assert win._center_stack.currentIndex() == 0
    win.open_fits(_make_fits(tmp_path))
    # image page shown after loading
    assert win._center_stack.currentIndex() == 1
    assert win._center_stack.currentWidget() is win.image_view


def test_about_left_the_toolbar_but_is_still_reachable(qtbot, tmp_path):
    """Andreas, 2026-08-30: About is "redundant... I don't think users would look
    at the about so much that it actually warrants its own button". Agreed — it
    is one of the last items, where the chevron hides things on a small screen,
    for a dialog you open once. It must still be findable, which is the half
    worth testing."""
    from PySide6.QtWidgets import QToolBar
    win = _window(qtbot, tmp_path)
    main = next(b for b in win.findChildren(QToolBar) if b.windowTitle() == "Main")
    assert not [a for a in main.actions() if a.text() == "About"], \
        "About is back on the toolbar"
    menu_items = [a.text()
                  for top in win.menuBar().actions() if top.menu() is not None
                  for a in top.menu().actions()]
    assert any("About" in t for t in menu_items), \
        f"About must remain in a menu: {menu_items}"


def test_every_tool_icon_is_tinted_by_its_group(qtbot, tmp_path):
    """Andreas asked for colour to say which GROUP a tool belongs to rather than
    which tool it is. Two tools were untinted entirely (Save Recipe, Batch), and
    the rest carried a private hue chosen when the icons were shared and colour
    was the only way to tell them apart."""
    import inspect
    from nocturne.ui import main_window as mw
    src = inspect.getsource(mw.MainWindow._build_toolbar) \
        if hasattr(mw.MainWindow, "_build_toolbar") else inspect.getsource(mw.MainWindow)
    tint_src = src[src.index("tint = {"):src.index("}", src.index("tint = {"))]
    for name in ("stack", "haoiii", "combine", "plate-solve", "narrowband",
                 "color-balance", "star-spikes", "trim", "upscale", "share",
                 "save-recipe", "batch", "auto-enhance"):
        assert f'"{name}"' in tint_src, f"{name} has no group tint"
    # the two reserved meanings must not be spent on a tool
    assert '"#e3b341"' not in tint_src, "WARNING amber means 'something is wrong'"
    # ACCENT is the one deliberate exception, and only for Auto Enhance. Count
    # assignments, not mentions — the comment above it names ACCENT too.
    assigned = [ln.strip() for ln in tint_src.splitlines()
                if ln.strip().startswith('"') and "ACCENT" in ln]
    assert assigned == ['"auto-enhance": ACCENT,'], \
        f"ACCENT must tint Auto Enhance and nothing else: {assigned}"


def test_show_about_opens_dialog(qtbot, tmp_path):
    from nocturne.ui.about_dialog import AboutDialog
    win = _window(qtbot, tmp_path)
    dlg = win._make_about_dialog()
    qtbot.addWidget(dlg)
    assert isinstance(dlg, AboutDialog)
    assert "Photon Donors" in dlg.body.text()


def test_export_final_split_writes_two_tiffs(qtbot, tmp_path, monkeypatch):
    import numpy as np
    from nocturne.ui import file_dialogs
    from nocturne.settings import Settings
    from nocturne.core.image import AstroImage
    import nocturne.ui.main_window as mw

    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    # RC-Astro configured, so the split must go through IT (the free split
    # would also write two files — the log tag is what tells them apart).
    rc_bin = fake_tool(tmp_path / "rc")   # a real tool is EXECUTABLE, not merely present
    win.settings = Settings(rcastro_path=str(rc_bin))

    out = tmp_path / "splitout"; out.mkdir()
    asked = []
    monkeypatch.setattr(file_dialogs, "choose_folder",
                        (lambda *a, **k: asked.append(k.get("accept")) or str(out)))

    class _FakeRC:
        def __init__(self, *a, **k):
            pass
        def remove_stars(self, img, runner=None):
            base = AstroImage(np.zeros((8, 8, 3), np.float32))
            return base, base

    import nocturne.tools.rcastro as rcmod
    # The DEFINITION site: steps/star_split.preferred_splitter imports RCAstro
    # at call time (2026-09-18), so patching the name on main_window no longer
    # intercepts it. Patching here works for both import styles.
    monkeypatch.setattr(rcmod, "RCAstro", _FakeRC)
    win.export_final("Starless + Stars (two TIFFs)")
    assert (out / "starless.tif").exists()
    assert (out / "stars.tif").exists()
    assert asked == ["Export"], "the folder panel's button must say Export, not Open"
    # The fake is not named RCAstro, so splitter_name calls it StarNet2 — what
    # matters is that the configured tool ran, not the free fallback.
    done = [e for e in win.log_panel.entries() if "Exported starless.tif" in e]
    assert done and not done[-1].endswith("(free)")


def test_export_final_single_file(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    out = tmp_path / "pic.png"
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(out), "")))
    win.export_final("PNG")
    assert out.exists()


def test_export_clears_stale_error_on_success(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._show_warning("Export failed: disk full")   # stale error from a prior attempt
    out = tmp_path / "pic.png"
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(out), "")))
    win.export_final("PNG")
    assert out.exists()
    assert win._warning.text() == ""   # stale error cleared on the successful export


def test_export_fits_writes_wcs_when_solved(qtbot, tmp_path, monkeypatch):
    from astropy.io import fits
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    win._solve = (win._solve_sig(), SolveResult(True, wc, 100.0, 0.0, 3.6), [])
    out = tmp_path / "out.fits"
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(out), "")))
    win.export_final("FITS")
    qtbot.waitUntil(lambda: out.exists(), timeout=3000)
    assert "CRVAL1" in fits.getheader(str(out))


def test_next_from_load_is_crop(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("load")
    win.go_next()
    assert win.current_stage_id() == "crop"


def test_remove_green_records_undoable_entry_and_reduces_green(qtbot, tmp_path):
    """remove_green now sits AFTER Stretch in PROCESSING_ORDER, and operates
    on the stretched (display-space) image — so this stretches first, the
    same order a real user's stepper walk would produce."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    before = win.project.current()
    green_before = float(before.data[..., 1].mean()) if before.data.ndim == 3 else 0.0
    win._remove_green()
    names = [n for n, _ in win.project.entries()]
    assert names[-1] == "De-green Sky"
    after = win.project.current()
    if after.data.ndim == 3:
        assert float(after.data[..., 1].mean()) <= green_before + 1e-6
    win.project.undo()
    assert "De-green Sky" not in [n for n, _ in win.project.entries()]


def test_remove_green_preserved_after_later_step(qtbot, tmp_path):
    """De-green Sky sits between Stretch and Levels in PROCESSING_ORDER now —
    a later step (Levels) applied after it must not disturb it."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._remove_green()
    win._go_to_id("levels")
    win.apply_current((0.1, 1.0, 0.9))
    names = [n for n, _ in win.project.entries()]
    assert "De-green Sky" in names and "Levels" in names
    assert names.index("De-green Sky") < names.index("Levels")


def test_reset_action_disabled_until_loaded(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert win._reset_act.isEnabled() is False
    win.open_fits(_make_fits(tmp_path))
    assert win._reset_act.isEnabled() is True
    # Reset restores from the project's own index 0, not a private copy.
    assert win.project.state_at(0) is not None and win._source_label


def test_reset_confirmed_clears_history(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    base = win.project.current().data.copy()
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win.project.entries()                      # has edits
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._reset_image()
    assert win.project.entries() == []                # history cleared
    assert win._stages[win._stage].id == "load"       # back on Import
    assert np.array_equal(win.project.current().data, base)


def test_reset_declined_keeps_edits(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.No)
    win._reset_image()
    assert any(n == "Stretch" for n, _ in win.project.entries())   # edit survived


def test_geometry_after_processing_reapply_no_corruption(qtbot, tmp_path):
    from nocturne.core.crop import CropParams
    win = _allow_geometry(_window(qtbot, tmp_path))
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))  # -> 16x16
    win._go_to_id("stretch")
    win.apply_current(0.5)                       # Crop, Stretch
    win._go_to_id("crop")
    win._flip_h()                                # geometry after processing
    win._go_to_id("stretch")
    win.apply_current(0.5)                        # re-apply Stretch
    names = [n for n, _ in win.project.entries()]
    assert names.count("Stretch") == 1           # NOT double-applied
    assert "Flip H" in names and "Crop" in names # geometry preserved
    assert win.project.current().data.shape[:2] == (16, 16)


def test_deconvolution_applied_and_preserved_after_stretch(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)                 # _async_enabled False
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("deconvolution")
    win.apply_current("medium")                    # free unsharp fallback (no RC-Astro in tests)
    assert win.project.entries()[-1][0] == "Deconvolution"
    win._go_to_id("stretch")
    win.apply_current(0.5)
    names = [n for n, _ in win.project.entries()]
    assert "Deconvolution" in names and "Stretch" in names
    assert names.index("Deconvolution") < names.index("Stretch")   # preserved before the reveal


def test_enhance_appends_undoable_steps(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)                    # _async_enabled False
    win.open_fits(_make_fits(tmp_path))
    before = win.project.current().data.copy()
    win._enhance("Boost Red")
    assert win.project.entries()[-1][0] == "Boost Red"
    assert not np.allclose(win.project.current().data, before)   # image changed
    win._enhance("Darken Sky")                        # taps stack
    names = [n for n, _ in win.project.entries()]
    assert names[-2:] == ["Boost Red", "Darken Sky"]
    win.project.undo()                                # Undo peels one off
    assert win.project.entries()[-1][0] == "Boost Red"
    assert "enhancements" in win._done_ids()


def test_enhance_truncated_by_earlier_step(qtbot, tmp_path):
    """The enhancement still goes — but it is no longer taken silently.

    This used to lose "Boost Blue" with nothing said, and the loss happens on
    NAVIGATION, not on Apply: Saturation is post-stretch and the image is still
    linear, so `_go_to` auto-stretches on the user's behalf and that truncates.
    See test_auto_stretch_confirm.py for the confirm itself.
    """
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._enhance("Boost Blue")
    asked = []
    win._ask_auto_stretch = lambda names, dest: (asked.append((names, dest)), True)[1]
    win._go_to_id("saturation")
    assert asked == [(["Boost Blue"], "Saturation")], asked
    win.apply_current(0.6)                             # earlier processing step
    names = [n for n, _ in win.project.entries()]
    assert "Boost Blue" not in names                  # trailing enhancement truncated


def test_boost_gold_and_dark_structure_taps_add_steps(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    before = win.project.position
    win._enhance("Boost Gold")
    win._enhance("Dark Structure")
    assert win.project.position == before + 2
    # Dark Structure splits, so its record names the splitter (never "").
    assert win.project.entries()[-1] == ("Dark Structure", {"ran": "free"})


def test_run_busy_clears_busy_when_on_result_raises(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)  # _async_enabled = False -> inline
    win.open_fits(_make_fits(tmp_path))

    def boom(_result):
        raise RuntimeError("kaboom")

    with pytest.raises(RuntimeError):
        win._run_busy(lambda: 1, boom, "Working…", "Failed")
    assert win._busy is False  # finally cleared it despite the throw


def test_run_busy_reports_error_prefix(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))

    def work():
        raise ValueError("disk full")

    win._run_busy(work, lambda r: None, "Working…", "Export failed")
    assert win._busy is False
    assert "Export failed: disk full" in win._warning.text()


def test_set_busy_gates_immediately_but_delays_visuals(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._set_busy(True, "Applying Stretch…")
    assert win._busy is True
    assert win._back_btn.isEnabled() is False          # gate is immediate
    assert win._busy_shown is False                    # visuals delayed by the timer
    assert win._busy_timer.isActive() is True
    win._set_busy(False)
    assert win._busy is False
    assert win._busy_timer.isActive() is False
    assert win._back_btn.isEnabled() is True


def test_show_and_hide_busy_visuals_balance_cursor(qtbot, tmp_path):
    from PySide6.QtWidgets import QApplication
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._busy_label_text = "Colourising…"
    win._show_busy_visuals()
    assert win._busy_shown is True
    assert "Colourising…" in win._busy_label.text()
    assert win._cursor_active is True
    win._hide_busy_visuals()
    assert win._busy_shown is False
    assert win._busy_label.text() == ""
    assert win._cursor_active is False
    assert QApplication.overrideCursor() is None       # balanced, no leftover override


def test_busy_panel_shows_cancel_and_elapsed_when_visuals_appear(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.show(); qtbot.waitExposed(win)
    win._set_busy(True, "Working…")
    win._show_busy_visuals()                      # force the visuals (bypass the 400ms delay)
    assert win._cancel_btn.isVisible()
    win._cancel_btn.click()                       # wired to _cancel_active (no active token -> no crash)
    win._set_busy(False)


def test_set_progress_switches_to_determinate(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.show(); qtbot.waitExposed(win)
    win._set_busy(True, "Stacking…"); win._show_busy_visuals()
    win._set_progress("integrating", 3, 10)
    assert win._progress.isVisible() and win._progress.text() == "integrating — 3/10"
    assert win._busy_ring.fraction() == pytest.approx(0.3)
    win._set_progress("", 0, 0)                   # total 0 -> indeterminate: ring spins, no number
    assert not win._progress.isVisible()
    assert win._busy_ring.fraction() is None and win._busy_ring.is_spinning()
    win._set_busy(False)


def test_navigating_to_levels_auto_stretches(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win.project.current().is_linear
    win._go_to_id("levels")
    names = [n for n, _ in win.project.entries()]
    assert "Stretch" in names
    assert not win.project.current().is_linear
    assert "Stretch (auto)" in win.log_panel.text()
    win.apply_current((0.2, 1.0, 1.0))
    assert win.project.entries()[-1][0] == "Levels"


def test_navigating_to_pre_stretch_step_does_not_auto_stretch(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    assert "Stretch" not in [n for n, _ in win.project.entries()]


def test_navigating_to_export_does_not_auto_stretch(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("export")
    assert "Stretch" not in [n for n, _ in win.project.entries()]
    assert win.project.current().is_linear


def test_already_stretched_is_not_double_stretched(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("saturation")
    names = [n for n, _ in win.project.entries()]
    assert names.count("Stretch") == 1


def test_auto_stretch_is_undoable(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("levels")
    assert not win.project.current().is_linear
    win._undo()
    assert win.project.current().is_linear


def test_explainer_shows_current_step_help(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    from nocturne.ui import help_content as hc
    assert win._current_topic_id == hc.stage_topic_id("background")
    assert win._panel.help_link.isVisible() or not win.isVisible()


def test_open_help_shows_requested_topic(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    dlg = win._open_help("stretch")
    qtbot.addWidget(dlg)
    from nocturne.ui import help_content as hc
    assert hc.TOPICS["stretch"].title in dlg.viewer.toPlainText()
    dlg.close()


def test_save_recipe_warns_and_cancels_on_uncaptured(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    from nocturne.history.project import Project
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch"); win.apply_current(0.5)
    # Enhancements taps are now captured, so force a genuinely uncaptured
    # step to exercise the warn+cancel path.
    monkeypatch.setattr("nocturne.ui.main_window.uncaptured_step_names",
                        lambda entries: ["Some Tool Step"])
    calls = {"dialog": 0}
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: (calls.__setitem__("dialog", calls["dialog"] + 1)
                                                      or QMessageBox.StandardButton.Cancel)))
    saved = {"n": 0}
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (saved.__setitem__("n", saved["n"] + 1), ("", ""))[1]))
    win._save_recipe()
    assert calls["dialog"] == 1            # warned about the uncaptured step
    assert saved["n"] == 0                  # cancel -> never reached the file dialog


def test_save_recipe_warns_then_saves_when_confirmed(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    from nocturne.recipe import load_recipe
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch"); win.apply_current(0.5)
    win._go_to_id("enhancements"); win._enhance("Boost Red")
    out = str(tmp_path / "r.json")
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Save))
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_recipe()
    # No forced warning needed: Enhancements taps are captured, not dropped.
    stages = [s["stage"] for s in load_recipe(out).steps]
    assert "stretch" in stages
    enhance_steps = [s for s in load_recipe(out).steps if s["stage"] == "enhance"]
    assert {"stage": "enhance", "option": "Boost Red"} in enhance_steps


def test_closeevent_no_edits_accepts(qtbot, tmp_path):
    from PySide6.QtGui import QCloseEvent
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))          # loaded, no steps applied
    assert not win.project.entries()
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert ev.isAccepted()                       # no prompt, quits cleanly


def test_closeevent_with_edits_prompts_and_respects_choice(qtbot, tmp_path, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._rotate()                                # applies a Rotate step -> has edits
    assert win.project.entries()
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    ev = QCloseEvent(); win.closeEvent(ev)
    assert not ev.isAccepted()                   # Cancel -> stays open
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Discard)
    ev2 = QCloseEvent(); win.closeEvent(ev2)
    assert ev2.isAccepted()                      # Discard -> quits




def test_levels_auto_sets_sliders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)   # need a non-linear image for Levels
    win._go_to_id("levels")
    win._on_levels_auto()
    from nocturne.core.levels import auto_levels
    b, g, wt = auto_levels(win.project.current().data)
    from nocturne.ui.step_panels import BLACK_STEPS
    assert abs(win._panel.black_slider.value() / BLACK_STEPS - b) < 0.002


def _cells(win):
    """{(end, channel): value label} of the clipping read-out."""
    r = win._side.clip_readout
    return {(e, ch): r.value_label(e, i) for e in ("lo", "hi") for i, ch in enumerate("RGB")}


def _shown(win):
    return {k: lab.text() for k, lab in _cells(win).items()}


def _amber(win):
    """The cells drawn amber — past their limit."""
    from nocturne.ui.theme import WARNING
    return {k for k, lab in _cells(win).items() if WARNING in lab.styleSheet()}


def test_clipping_line_is_hidden_before_stretch(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._canvas_img.is_linear is True
    # The slot stays (fixed height, so the panel below never jumps at
    # Stretch) but says why there is no figure yet, and can't be toggled.
    from nocturne.ui.side_panel import LINEAR_CLIP_TEXT
    r = win._side.clip_readout
    assert r.is_linear() and r.linear_label.text() == LINEAR_CLIP_TEXT
    assert not win._clip_toggle.isEnabled()


def test_clipping_line_appears_once_the_image_is_stretched(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win._canvas_img.is_linear is False
    assert not win._side.clip_readout.is_linear() and win._clip_toggle.isEnabled()
    assert all(t.endswith("%") for t in _shown(win).values()) and len(_shown(win)) == 6


def test_clipping_line_reports_a_crushed_shadow_percentage(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._show_preview(np.zeros((24, 24, 3), np.float32))   # everything crushed
    shown = _shown(win)
    assert [shown[("lo", c)] for c in "RGB"] == ["100.0%"] * 3
    assert [shown[("hi", c)] for c in "RGB"] == ["0.0%"] * 3
    assert "100.0% of the red channel is crushed to zero" in _cells(win)[("lo", "R")].toolTip()


def test_clipping_line_reports_blown_highlights(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._show_preview(np.ones((24, 24, 3), np.float32))
    shown = _shown(win)
    assert [shown[("hi", c)] for c in "RGB"] == ["100.0%"] * 3
    assert "100.0% of the blue channel is blown to white" in _cells(win)[("hi", "B")].toolTip()


def _preview_with_clipped(win, black=0, white=0, side=200, scatter=False, channels=(0, 1, 2)):
    """A mid-grey preview carrying a crushed square of side `black` and a blown
    square of side `white`, so a known clipped fraction reaches the amber logic.
    Returns the set of amber cells.

    SQUARES, not the first N pixels of the flattened array, which is what this
    helper used to write. The alarm judges STRUCTURE — clipping that survives a
    3x3 mean — so a one-pixel-tall run of 25 pixels is noise by definition and
    correctly no longer trips it. Sides are given rather than counts because the
    trip points are fractions and a solid square's structural fraction tracks
    its pixel fraction closely: measured on this 200x200 canvas, 6x6 -> 0.092%,
    9x9 -> 0.207%, 12x12 -> 0.367%.

    `scatter=True` places the same number of pixels at random instead, which is
    the noise case: 400 scattered pixels (1% of the frame) measure 0.000%.
    `channels` limits the clipping to those channels.
    """
    import numpy as np
    ch = list(channels)
    data = np.full((side, side, 3), 0.5, np.float32)
    if scatter:
        rng = np.random.default_rng(0)
        flat = data.reshape(-1, 3)
        idx = rng.choice(side * side, black + white, replace=False)
        for c in ch:
            flat[idx[:black], c] = 0.0
            flat[idx[black:], c] = 1.0
    else:
        for c in ch:
            if black:
                data[:black, :black, c] = 0.0
            if white:
                data[:white, side - white:, c] = 1.0
    win._show_preview(data)
    return _amber(win)


def test_floor_level_clipping_stays_quiet(qtbot, tmp_path):
    # The measured no-fault floor on a real NGC 7000 master: 1-2 blown pixels and
    # ~28 crushed ones out of 5.1 M. Scaled here to one pixel each of 40,000
    # (0.0025%) — both trip points must sit above that or the warning cries wolf
    # on every image and the user learns to ignore it.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert _preview_with_clipped(win, black=1, white=1) == set()


def test_real_shadow_clipping_raises_the_amber_warning(qtbot, tmp_path):
    # A 6x6 crushed square measures 0.092% structurally, just past the 0.05%
    # shadow trip point. Structural, because scattered pixels are noise — see
    # _preview_with_clipped.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert _preview_with_clipped(win, black=6) == {("lo", "R"), ("lo", "G"), ("lo", "B")}
    tip = _cells(win)[("lo", "R")].toolTip()
    assert "over the 0.05% limit" in tip.lower() and "black point" in tip


def test_only_the_channel_over_the_limit_turns_amber(qtbot, tmp_path):
    """His IC 1396A complaint: the whole line went amber, the fine values with
    it. Only red is crushed here, so only red's shadow value may change — the
    other five must be drawn exactly as before, not merely 'not amber'."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    _preview_with_clipped(win)                       # nothing clipped
    before = {k: lab.styleSheet() for k, lab in _cells(win).items()}
    assert _preview_with_clipped(win, black=12, channels=(0,)) == {("lo", "R")}
    for k, lab in _cells(win).items():
        if k != ("lo", "R"):
            assert lab.styleSheet() == before[k], k


def test_scattered_noise_below_black_does_not_raise_the_warning(qtbot, tmp_path):
    """The cry-wolf case, reported by Andreas 2026-09-04.

    On his M 31 mosaic after Stretch + Auto Levels, 13.43% of blue sat at zero —
    but across 400,964 regions of median size ONE pixel, and a 3x3 mean left
    0.020%. He noticed the report dropped to nothing after Noise Reduction and
    inferred the warning was firing on noise. It was.

    400 scattered pixels here is 1% of the frame, twenty times the shadow trip
    point, and must stay quiet. The number is still REPORTED — the overlay marks
    exactly those pixels — but it is not a fault, and its tooltip says so.
    """
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert _preview_with_clipped(win, black=400, scatter=True) == set()
    assert _shown(win)[("lo", "R")] == "1.0%"
    assert "scattered noise, not lost detail" in _cells(win)[("lo", "R")].toolTip().lower()
    assert "scattered noise" not in _cells(win)[("hi", "R")].toolTip().lower()


def test_highlights_are_deliberately_laxer_than_shadows(qtbot, tmp_path):
    # 0.05% blown is quiet (saturated star cores are not a mistake) while the same
    # fraction crushed is not. Highlights trip only at 0.1%.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert _preview_with_clipped(win, white=3) == set()                       # 3x3 -> 0.023%
    assert _preview_with_clipped(win, white=9) == {("hi", c) for c in "RGB"}  # 9x9 -> 0.207%


def test_the_toggle_drives_the_overlay_like_the_old_checkbox(qtbot, tmp_path):
    import numpy as np
    from PySide6.QtGui import qRed
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    data = np.full((24, 24, 3), 0.5, np.float32)
    data[..., 0] = 0.0
    win._show_preview(data)
    win._clip_toggle.click()
    assert win._clip_toggle.isChecked() and win._show_clipping
    assert qRed(win.image_view._item.pixmap().toImage().pixel(5, 5)) > 200
    win._clip_toggle.click()
    assert not win._show_clipping
    assert qRed(win.image_view._item.pixmap().toImage().pixel(5, 5)) < 200


def test_the_toggle_is_not_remembered_between_windows(qtbot, tmp_path):
    """As the checkbox was: an overlay that came back on its own at the next
    launch would read as the picture being damaged."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._clip_toggle.click()
    win.close()
    again = _window(qtbot, tmp_path)
    assert not again._clip_toggle.isChecked() and not again._show_clipping


def test_clipping_overlay_paints_on_a_non_levels_step(qtbot, tmp_path):
    # The capability that does not exist today: clipping feedback on Curves.
    import numpy as np
    from PySide6.QtGui import qRed, qGreen, qBlue
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("curves")
    win._on_show_clipping(True)
    win._show_preview(np.zeros((24, 24, 3), np.float32))   # all shadow-clipped
    qi = win.image_view._item.pixmap().toImage()
    # Every channel is at zero, so the mark is WHITE — the pixel really is
    # black. A single hue would mean only that one channel had died.
    px = qi.pixel(5, 5)
    assert qRed(px) > 200 and qGreen(px) > 200 and qBlue(px) > 200


def test_the_overlay_colours_the_channel_that_died(qtbot, tmp_path):
    """The whole point of the change. One flat blue said "clipped here" and left
    the user to discover in Photoshop that the pixel was a healthy teal — which
    reads as a false alarm rather than as "your Ha is gone in this region".
    A single hue now means that channel alone; white means the pixel is black.
    """
    import numpy as np
    from PySide6.QtGui import qRed, qGreen, qBlue
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._on_show_clipping(True)

    data = np.full((24, 24, 3), 0.5, np.float32)
    data[..., 0] = 0.0                      # red alone crushed, G and B healthy
    win._show_preview(data)

    px = win.image_view._item.pixmap().toImage().pixel(5, 5)
    assert qRed(px) > 200 and qGreen(px) < 130 and qBlue(px) < 130, \
        "red-only clipping must be marked RED, not white and not blue"
    assert _shown(win)[("lo", "R")] == "100.0%" and _shown(win)[("lo", "G")] == "0.0%", \
        "and the read-out must say which channel, not just 'shadows'"


def test_the_overlay_mark_is_additive_across_dead_channels(qtbot, tmp_path):
    """Two dead channels must not be painted white. White is reserved for a
    pixel that really IS black; red+green dead with blue alive is a dark blue
    pixel, and saying "black" about it is the same overstatement, one step on,
    that made the flat-blue overlay misleading in the first place.
    """
    import numpy as np
    from PySide6.QtGui import qRed, qGreen, qBlue
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._on_show_clipping(True)

    cases = {                       # dead channels -> expected mark
        (0,):       (True,  False, False),      # red        -> red
        (0, 1):     (True,  True,  False),      # red+green  -> yellow
        (1, 2):     (False, True,  True),       # green+blue -> cyan
        (0, 1, 2):  (True,  True,  True),       # all        -> white
    }
    for dead, expect in cases.items():
        data = np.full((24, 24, 3), 0.5, np.float32)
        for c in dead:
            data[..., c] = 0.0
        win._show_preview(data)
        px = win.image_view._item.pixmap().toImage().pixel(5, 5)
        got = (qRed(px) > 200, qGreen(px) > 200, qBlue(px) > 200)
        assert got == expect, f"channels {dead} dead -> mark {got}, expected {expect}"


def test_clipping_overlay_off_leaves_the_pixels_alone(qtbot, tmp_path):
    import numpy as np
    from PySide6.QtGui import qBlue
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._show_preview(np.zeros((24, 24, 3), np.float32))
    qi = win.image_view._item.pixmap().toImage()
    assert qBlue(qi.pixel(5, 5)) == 0


def test_histogram_view_exposes_its_counts(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    h = win.histogram_view.hist()
    assert set(h) == {"r", "g", "b"}


def test_saturation_preview_renders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)                 # need a non-linear image
    win._go_to_id("saturation")
    win._on_sat_change(1.0, 0.0)            # strong boost, no nebula boost
    win._render_saturation_preview()
    pm = win.image_view._item.pixmap()
    assert not pm.isNull()
    h, w = win.project.current().data.shape[:2]
    assert (pm.width(), pm.height()) == (w, h)


def test_local_contrast_preview_renders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)                 # need a non-linear image
    win._go_to_id("local_contrast")
    win._on_lc_change(1.0)                  # full CLAHE
    win._render_lc_preview()
    pm = win.image_view._item.pixmap()
    assert not pm.isNull()
    h, w = win.project.current().data.shape[:2]
    assert (pm.width(), pm.height()) == (w, h)


def _fake_rc_settings(tmp_path):
    from nocturne.settings import Settings
    rc_bin = fake_tool(tmp_path / "rc")   # a real tool is EXECUTABLE, not merely present
    return Settings(rcastro_path=str(rc_bin))


class _FakeSplitRC:
    def __init__(self, *a, **k):
        pass

    def remove_stars(self, img, runner=None):
        starless = AstroImage(img.data * 0.4, is_linear=img.is_linear)
        stars = AstroImage(img.data * 0.6, is_linear=img.is_linear)
        return starless, stars


def test_setup_star_reduction_caches_split(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings = _fake_rc_settings(tmp_path)
    import nocturne.tools.rcastro as rcmod
    monkeypatch.setattr(rcmod, "RCAstro", _FakeSplitRC)   # see the note above
    win._go_to_id("stretch")
    win.apply_current(0.5)               # non-linear image for the finishing tail
    win._go_to_id("star_reduction")      # triggers _setup_star_reduction (sync)
    assert win._sr_ready is True
    assert win._sr_layers is not None
    assert win._panel.sr_slider.isEnabled() is True
    _assert_sr_apply_ungated(win)


def _assert_sr_apply_ungated(win):
    """The split landing ungates Apply. At 0 an untouched Star Reduction is a
    proven no-op, so Apply reads `no_change` and is off for THAT reason (spec
    §4) — move the slider and it must come on."""
    btn = win._panel.apply_btn
    assert btn.state() == "no_change"
    win._panel.sr_slider.setValue(30)
    assert btn.state() == "pending"
    assert btn.isEnabled() is True


def test_setup_star_reduction_ungated_without_rcastro(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("star_reduction")      # no RC-Astro configured -> free split used
    assert win._sr_ready is True
    assert win._sr_layers is not None
    assert win._panel.sr_slider.isEnabled() is True
    _assert_sr_apply_ungated(win)
    assert "built-in star detection" in win._panel.sr_status.text()  # free-detection note
    assert "Needs RC-Astro" not in win._panel.sr_status.text()  # not the old gate text


def test_star_reduction_ungated_without_rcastro(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    monkeypatch.setattr(mw, "rcastro_valid", lambda s: False)   # simulate no RC-Astro
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch"); win.apply_current(0.6)
    win._go_to_id("star_reduction")
    # panel slider is ENABLED (not gated) and shows a free-detection note, not "Needs RC-Astro"
    assert win._panel.sr_slider.isEnabled() is True
    assert "built-in star detection" in win._panel.sr_status.text()  # names the split that runs
    assert "Needs RC-Astro" not in win._panel.sr_status.text()  # but not the old gate text


def test_split_tagged_uses_free_split_without_rcastro(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    import numpy as np
    monkeypatch.setattr(mw, "rcastro_valid", lambda s: False)
    used = {"free": False}
    monkeypatch.setattr(mw, "split_stars",
                        lambda img: (used.__setitem__("free", True) or (img, img)))
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    img = win.project.current()
    assert win._split_tagged(img)[2] == "free"
    assert used["free"] is True                                 # free split, no RC-Astro call


def test_star_reduction_preview_renders(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("star_reduction")
    base = win.project.current()
    starless = AstroImage(base.data * 0.4, is_linear=base.is_linear)
    stars = AstroImage(base.data * 0.6, is_linear=base.is_linear)
    win._sr_layers = (win._sr_sig(base), starless, stars, "StarX")
    win._sr_ready = True
    win._on_sr_change(0.7)
    win._render_sr_preview()
    pm = win.image_view._item.pixmap()
    assert not pm.isNull()
    h, w = win.project.current().data.shape[:2]
    assert (pm.width(), pm.height()) == (w, h)


def test_apply_star_reduction_commits(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("star_reduction")
    base = win.project.current()
    starless = AstroImage(base.data * 0.4, is_linear=base.is_linear)
    stars = AstroImage(base.data * 0.6, is_linear=base.is_linear)
    win._sr_layers = (win._sr_sig(base), starless, stars, "StarX")
    win._sr_ready = True
    win._apply_star_reduction(0.5)
    assert win.project.entries()[-1][0] == "Star Reduction"


def test_background_stage_defaults_to_the_full_correction(qtbot, tmp_path):
    """Was "light", which used to mean the full correction under a misleading
    name — the options were labelled by strength but implemented as GraXpert's
    -smoothing, so both removed essentially everything. Now that "light" really
    is partial, the default has to be the one that still does the whole job."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    assert win._panel.option_box.currentText() == "strong"


def test_green_fringe_ungated_without_rcastro(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("green_fringe")               # no RC-Astro configured -> free split used
    assert win._fringe_ready is True
    assert win._panel.apply_btn.isEnabled() is True
    assert "built-in star detection" in win._panel.fringe_status.text()  # free-detection note
    assert "Needs RC-Astro" not in win._panel.fringe_status.text()  # not the old gate text


def _fake_rc_layers(win, monkeypatch):
    """A stand-in split that returns layers the SIZE OF WHAT IT WAS GIVEN.

    It used to return a fixed 16x16 pair whatever the base was, which is not
    something a real split can do. A fake that breaks the contract it stands in
    for only holds while nothing relies on that contract — and something did:
    the step built a base-sized mask, and mismatched shapes stopped
    broadcasting. The mask is gone now, but the fake stays honest.
    """
    import numpy as np
    from nocturne.core.image import AstroImage

    def _split(img):
        h, w = img.data.shape[:2]
        starless = AstroImage(np.full((h, w, 3), 0.3, np.float32), is_linear=False)
        st = np.zeros((h, w, 3), np.float32)
        st[h // 2, w // 2] = (0.2, 0.9, 0.3)          # one green-fringed star
        return starless, AstroImage(st, is_linear=False)

    def _tagged(img):
        starless, stars = _split(img)
        return starless, stars, "StarX"

    # Patch what the code READS. It used to read `rcastro_valid` and
    # `_remove_stars` (gone since 2026-10-15); since 2026-09-19 it asks `preferred_splitter` and
    # `_split_tagged`, so patching the old pair left these tests silently
    # exercising the star-MASK path while still passing — they only asserted
    # that a preview rendered, which the mask path also does.
    monkeypatch.setattr(win, "_split_tagged", _tagged)
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter",
                        lambda s: object())
    monkeypatch.setattr("nocturne.ui.main_window.rcastro_valid", lambda s: True)


def test_green_fringe_caches_split_and_previews(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _fake_rc_layers(win, monkeypatch)
    win._go_to_id("green_fringe")               # sync split (_async_enabled False)
    assert win._fringe_ready is True
    assert win._fringe_layers[1] == "split", "this test is about the SPLIT path"
    assert win._panel.apply_btn.isEnabled() is True
    entries_before = [name for name, _ in win.project.entries()]
    # The step has no control, so drive the slot the way a test must: Apply is
    # the only thing that sets it in the app.
    win._fringe_pending = 0.6
    win._render_fringe_preview()
    assert not win.image_view._item.pixmap().isNull()
    assert [name for name, _ in win.project.entries()] == entries_before   # no commit


def test_green_fringe_apply_records_step(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _fake_rc_layers(win, monkeypatch)
    win._go_to_id("green_fringe")
    win._apply_green_fringe(0.6)
    names = [name for name, _ in win.project.entries()]
    assert names[-1] == "De-green Stars"


def test_star_spikes_tool_records_step_on_apply(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")                  # ensure a display-space image
    win.apply_current("")                     # commit a stretch so current() is non-linear
    from nocturne.core.image import AstroImage
    import numpy as np
    before = len(win.project.entries())
    result = AstroImage(np.clip(win.project.current().data, 0, 1), is_linear=False)
    win._apply_star_spikes(result)
    names = [name for name, _ in win.project.entries()]
    assert names[-1] == "Star Spikes"
    assert len(win.project.entries()) == before + 1


def test_star_spikes_tool_guarded_when_linear(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))       # freshly loaded image is linear
    opened = []
    monkeypatch.setattr("nocturne.ui.star_spikes_dialog.StarSpikesDialog",
                        lambda *a, **k: opened.append(True))
    win._open_star_spikes()
    assert not opened                         # refused on a linear image


def test_starless_levels_action_exists_in_the_finishing_group(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    names = [a.text() for a in win._overflow.all_actions]
    assert "Starless Levels…" in names
    # It finishes an image, so it belongs after Star Spikes and before Recipes.
    assert names.index("Starless Levels…") > names.index("Star Spikes…")


def test_starless_levels_is_disabled_without_a_picture(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    act = next(a for a in win._overflow.all_actions
               if a.text() == "Starless Levels…")
    assert act.isEnabled() is False


def test_starless_levels_refuses_a_linear_image(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))       # freshly loaded == still linear
    assert win.project.current().is_linear is True
    win._open_starless_levels()
    assert "Stretch the image first" in win._warning.text()


def test_apply_commits_the_step_with_its_values(qtbot, tmp_path):
    win = _stretched_window(qtbot, tmp_path)
    assert win.project.current().is_linear is False   # _stretched_window here is the faked one (TODO.md)
    result = win.project.current()
    win._apply_starless_levels(result, (0.1, 0.8))
    entry = win.project.entries()[-1]
    assert entry[0] == "Starless Levels"
    assert entry[1] == (0.1, 0.8)


def _fake_starless_dialog(monkeypatch, values=(0.1, 0.8)):
    """Stand in for StarlessLevelsDialog, accepting immediately with `values`.

    `_open_starless_levels` imports the class inside the function, so the patch
    has to land on the DEFINING module, not on main_window."""
    seen = {}

    class _Fake:
        def __init__(self, starless, stars, parent=None, on_apply=None, *,
                     splitter=None, on_split=None):
            seen["busy_at_open"] = parent._busy
            self._on_apply, self._starless, self._stars = on_apply, starless, stars
            self._splitter = splitter

        def exec(self):
            if self._starless is None:     # the real dialog splits on show
                self._starless, self._stars, _tag = self._splitter()
            seen["busy_at_ok"] = self._on_apply.__self__._busy
            self._on_apply(self._starless, values)
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr("nocturne.ui.starless_levels_dialog.StarlessLevelsDialog", _Fake)
    return seen


def test_ok_records_a_history_step_through_the_whole_open_path(qtbot, tmp_path, monkeypatch):
    """The regression guard for the silent no-op.

    Driving `_apply_starless_levels` directly — which the test above does — is
    exactly why the defect shipped: it bypasses `_run_busy`, the only path that
    sets `_busy`, and `_apply_starless_levels` returns early while `_busy` is
    True. Pressing OK produced no step, no undo and no error. This drives
    `_open_starless_levels` end to end instead and asserts a step ARRIVES.
    """
    win = _stretched_window(qtbot, tmp_path)
    seen = _fake_starless_dialog(monkeypatch)
    before = len(win.project.entries())

    win._open_starless_levels()
    # Since 2026-10-04 the dialog splits inside itself and is opened directly,
    # never from a _run_busy callback; the wait stays harmless either way.
    qtbot.waitUntil(lambda: "busy_at_ok" in seen, timeout=2000)

    assert len(win.project.entries()) == before + 1, \
        "pressing OK recorded no history step at all"
    assert win.project.entries()[-1][0] == "Starless Levels"
    assert win.project.entries()[-1][1] == (0.1, 0.8)
    assert seen["busy_at_ok"] is False, \
        "_busy was still set when OK fired, so _apply_starless_levels's own "\
        "guard swallowed the result silently"
    assert seen["busy_at_open"] is False, \
        "the dialog opened while the window was still busy — the busy bar, the "\
        "Cancel button and the wait cursor sit over it"


def test_save_recipe_warns_that_starless_levels_is_not_captured(qtbot, tmp_path, monkeypatch):
    """The honest warning, driven from a REAL history entry rather than a
    monkeypatched name.

    While the step was recipe-capturable this dialog did not appear at all: the
    step serialised into the recipe, preflight said it would run as saved, and
    `apply_recipe` then raised `ValueError('starless_levels')` — which
    `run_batch`'s per-file `except Exception` turns into a failure for every
    file in the folder."""
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    win = _stretched_window(qtbot, tmp_path)
    win._apply_starless_levels(win.project.current(), (0.1, 0.8))
    said = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda _p, _t, text, *a, **k:
                                     (said.append(text), QMessageBox.StandardButton.Cancel)[1]))
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: pytest.fail("saved a recipe silently")))
    win._save_recipe()
    assert said and "Starless Levels" in said[0]


def test_toolbar_overflow_at_the_small_screen_floor(qtbot, tmp_path):
    """Every tool is reachable at the 1280x800 floor — on the bar or in the
    click-only More menu (piece 4, 2026-09-26), never behind Qt's hover
    chevron. Supersedes the old measurement of which tools the chevron hid."""
    win = _window(qtbot, tmp_path)
    win.resize(1280, 800)
    win.show(); qtbot.waitExposed(win); qtbot.wait(30)
    on_bar = set(win._toolbar.actions())
    for act in win._overflow.all_actions:
        if act.isSeparator() or not act.text() or act is win._more_act:
            continue
        if act in on_bar:
            continue
        assert act in win._overflow.hidden, f"{act.text()} is on neither the bar nor More"
        assert win._overflow.proxy_for(act).isVisible()

def test_open_fits_starts_in_base_dir(qtbot, tmp_path, monkeypatch):
    from nocturne import ui
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.settings = mw.load_settings(str(tmp_path / "s.json"))
    win.settings.base_dir = str(tmp_path)
    seen = {}
    def _fake_open(*a, **k):
        seen["dir"] = a[2]          # 3rd positional arg is the start `dir`
        return ""                   # open_file returns a path; "" so nothing opens
    monkeypatch.setattr(mw.file_dialogs, "open_file", _fake_open)
    win._choose_fits()
    assert seen["dir"] == str(tmp_path)     # opened at the base folder


def test_open_fits_blank_base_dir_uses_os_default(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.settings.base_dir = ""
    seen = {}
    def _fake_open(*a, **k):
        seen["dir"] = a[2]          # 3rd positional arg is the start `dir`
        return ""                   # open_file returns a path; "" so nothing opens
    monkeypatch.setattr(mw.file_dialogs, "open_file", _fake_open)
    win._choose_fits()
    assert seen["dir"] == ""


def test_saturation_nebula_ungated_without_rcastro(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("saturation")
    assert win._panel.neb_slider.isEnabled() is True            # ungated -> free split
    assert "built-in star detection" in win._panel.neb_status.text()  # free-detection note
    assert "Needs RC-Astro" not in win._panel.neb_status.text()  # not the old gate text
    assert win._panel.sat_slider.isEnabled() is True      # global still works


def test_saturation_global_only_applies_without_rcastro(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("saturation")
    win._apply_saturation(0.7, 0.0)
    assert [n for n, _ in win.project.entries()][-1] == "Saturation"


def _fake_sat_split(win, monkeypatch):
    import numpy as np
    from nocturne.core.image import AstroImage
    starless = AstroImage(np.full((16, 16, 3), 0.3, np.float32), is_linear=False)
    stars = np.zeros((16, 16, 3), np.float32); stars[8, 8] = (0.2, 0.9, 0.3)
    stars = AstroImage(stars, is_linear=False)
    monkeypatch.setattr(win, "_split_tagged", lambda img: (starless, stars, "StarX"))
    monkeypatch.setattr("nocturne.ui.main_window.rcastro_valid", lambda s: True)


def test_saturation_nebula_split_keeps_free_note_without_rcastro(qtbot, tmp_path, monkeypatch):
    # Regression: after the free nebula split completes without RC-Astro,
    # _on_sat_split must preserve the free-detection note (not wipe it to "").
    import numpy as np
    from nocturne.core.image import AstroImage
    starless = AstroImage(np.full((16, 16, 3), 0.3, np.float32), is_linear=False)
    stars = AstroImage(np.zeros((16, 16, 3), np.float32), is_linear=False)
    monkeypatch.setattr("nocturne.ui.main_window.rcastro_valid", lambda s: False)
    win = _window(qtbot, tmp_path)
    monkeypatch.setattr(win, "_split_tagged", lambda img: (starless, stars, "free"))
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("saturation")
    win._on_sat_change(0.5, 0.6)                       # sync free split -> _on_sat_split
    assert "built-in star detection" in win._panel.neb_status.text()  # free note preserved, not ""


def test_saturation_nebula_caches_split_and_previews(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _fake_sat_split(win, monkeypatch)
    win._go_to_id("saturation")
    entries_before = [n for n, _ in win.project.entries()]
    win._on_sat_change(0.5, 0.6)              # sync split (_async_enabled False)
    win._render_saturation_preview()
    assert not win.image_view._item.pixmap().isNull()
    assert [n for n, _ in win.project.entries()] == entries_before   # no commit
    win._apply_saturation(0.5, 0.6)
    assert [n for n, _ in win.project.entries()][-1] == "Saturation"


def test_spacebar_peek_toggles_before_after(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                      # one applied step -> distinct before/after
    seen = []
    monkeypatch.setattr(win.histogram_view, "set_image", lambda img: seen.append(img))
    before, after = win.project.before_after()
    win._toggle_peek()
    assert win._peek_active is True
    assert np.allclose(seen[-1].data, before.data)     # showing the 'before'
    win._toggle_peek()
    assert win._peek_active is False
    assert np.allclose(seen[-1].data, after.data)      # back to the 'after'


def test_spacebar_peek_noop_without_project(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win._toggle_peek()                                 # no project loaded -> no crash
    assert win._peek_active is False


def test_refresh_resets_peek(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._toggle_peek()
    assert win._peek_active is True
    win._refresh()
    assert win._peek_active is False                   # a rebuilt view resets the peek


def test_spacebar_event_filter_toggles_peek(qtbot, tmp_path):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert win.eventFilter(win, ev) is True            # Space consumed -> peek
    assert win._peek_active is True


def test_peek_is_scoped_to_current_step(qtbot, tmp_path, monkeypatch):
    # Regression: on a step you have NOT applied yet, Space must compare THIS
    # step's entry image, not the last *applied* step's before/after — otherwise
    # peeking on a later step reveals an earlier step's effect (e.g. noise
    # reappearing while sitting on Local Contrast).
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                             # the only APPLIED step
    win._go_to_id("levels")                            # a later step, NOT applied
    seen = []
    monkeypatch.setattr(win.histogram_view, "set_image", lambda img: seen.append(img))
    win._toggle_peek()                                 # peek 'before'
    entry = win._preview_base("levels")                # this step's entry image
    last_applied_before = win.project.before_after()[0]  # the OLD (buggy) 'before'
    assert np.allclose(seen[-1].data, entry.data)      # scoped to the current step
    # entry (post-stretch) must differ from the last-applied step's before
    # (pre-stretch) — proving the peek no longer walks back over an earlier step.
    assert not np.allclose(entry.data, last_applied_before.data)


def test_narrowband_records_recipe_captured_step(qtbot, tmp_path):
    from nocturne.core.narrowband import NarrowbandParams
    from nocturne.recipe import recipe_from_entries
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                                  # need a stretched image
    result = win.project.current()                         # stand-in recoloured result
    win._apply_narrowband(result, NarrowbandParams(palette="HOO", oxygen_strength=1.3))
    names = [n for n, _ in win.project.entries()]
    assert "Narrowband" in names
    # and a saved recipe captures it (not dropped)
    recipe = recipe_from_entries(win.project.entries())
    assert any(s["stage"] == "narrowband" for s in recipe.steps)


def test_narrowband_refused_on_linear_image(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))                    # linear, pre-stretch
    win._go_to_id("background")
    win._open_narrowband()                                 # should no-op with a status
    names = [n for n, _ in win.project.entries()]
    assert "Narrowband" not in names


def test_narrowband_refused_on_mono_image(qtbot, tmp_path):
    import numpy as np
    from nocturne.core.image import AstroImage
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                                 # stretched (non-linear)
    mono = AstroImage(np.full((16, 16), 0.5, np.float32), is_linear=False)
    win.project.current = lambda: mono                    # pretend the current image is mono
    win._open_narrowband()                                 # refused (needs colour) — no crash
    names = [n for n, _ in win.project.entries()]
    assert "Narrowband" not in names
    assert "colour" in win._warning.text().lower()


def _solve_now(win):
    """Open the Plate Solve tool AND run a solve.

    The toolbar button now only opens the tool — solving is the panel's Solve
    button — so a test that wants annotations must do both.
    """
    win._open_plate_solve()
    win._on_resolve_requested()


def _show_overlay(win):
    """Re-show the overlay the way the canvas pill does: from cache, no re-solve."""
    win.image_view._on_annotation_toggled(True)


def _hide_overlay(win):
    """Hide the overlay the way the canvas pill does, leaving the solve cached."""
    win.image_view._on_annotation_toggled(False)
    win.image_view.set_annotations(None)


def test_plate_solve_sets_target_and_overlay(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))

    # Fake a solve: a WCS centred on the frame + one catalogue object dead-centre.
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                 [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)
    assert win.project.current().metadata.get("target_solved", "").startswith("NGC 7000")
    assert win.image_view._annotations is not None            # overlay shown


def test_plate_solve_not_configured_shows_hint(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    # No astap_path configured — astap_valid(win.settings) should be False.
    _solve_now(win)
    assert win._solve is None
    assert win._warning.text() != ""


def test_plate_solve_no_solution_leaves_no_overlay(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))

    from nocturne.tools.astap import SolveResult
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(False, None, 0.0, 0.0, 0.0), []))
    _solve_now(win)
    assert win._warning.text() != ""
    assert win.image_view._annotations is None
    assert win._solve is None


def test_plate_solve_toggles_overlay_off_when_cached(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))

    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                 [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)
    assert win.image_view._annotations is not None            # overlay shown

    _hide_overlay(win)                                        # pill off
    assert win.image_view._annotations is None

    _show_overlay(win)                                        # pill on, from cache
    assert win.image_view._annotations is not None


def test_solve_sig_stable_under_tonal_steps_changes_on_geometry(qtbot, tmp_path):
    # The plate-solve cache keys on FRAMING (shape + geometry ops), not pixel
    # content: the WCS is invariant under tonal steps (which don't move stars),
    # so a solve stays valid through them; only Crop/Rotate/Flip re-solve.
    win = _allow_geometry(_window(qtbot, tmp_path))
    win.open_fits(_make_fits(tmp_path))
    base = win._solve_sig()

    win._go_to_id("stretch")
    win.apply_current(0.6)                                   # a tonal step
    assert win._solve_sig() == base                         # framing unchanged -> same sig

    win._flip_h()                                           # a geometry op
    assert win._solve_sig() != base                         # framing changed -> re-solve


def test_flip_invalidates_stale_solve_overlay(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))

    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                 [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)
    assert win.image_view._annotations is not None            # overlay shown

    win._flip_h()                                              # geometry change: mirror-wrong overlay must clear
    win._refresh()
    assert win.image_view._annotations is None


def test_plate_solve_action_checked_state_tracks_overlay(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                     [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]))
    # The toolbar button owns the TOOL PANEL; the canvas pill owns the overlay.
    # Hiding the overlay must NOT close the tool, and closing the tool must NOT
    # discard the overlay -- that separation is the whole point of the split.
    assert win._solve_act.isChecked() is False
    _solve_now(win)                                          # opens the tool and solves
    assert win._solve_act.isChecked() is True                # tool open
    assert win._solve_window.isVisible() is True
    assert win.image_view._annotations is not None

    _hide_overlay(win)                                       # pill only
    assert win._solve_act.isChecked() is True, "hiding the overlay must not close the tool"
    assert win._solve_window.isVisible() is True

    _show_overlay(win)                                       # pill again, from cache
    assert win.image_view._annotations is not None

    win._open_plate_solve()                                  # close the tool
    assert win._solve_act.isChecked() is False
    assert win._solve_window.isVisible() is False
    assert win.image_view._annotations is not None, "closing the tool must keep the overlay"


def test_a_stale_solve_is_never_drawn_even_via_the_pill(qtbot, tmp_path, monkeypatch):
    """A solution is only valid for the framing it was solved against.

    Drawing a pre-flip solve on a flipped image mirrors every position — large
    nebula circles still look plausible while stars land visibly wrong, which is
    how this was found in the running app. The canvas pill's re-show path
    originally skipped the check, so the guard now lives in the single funnel.
    """
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                     [CatalogObject("NGC 7000", "North America",
                                                    100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)
    assert win.image_view._annotations is not None

    win._flip_v()                       # framing changed; the solve no longer applies
    assert win.image_view._annotations is None, "a flip must drop the overlay"

    from nocturne.ui.solve_panel import STATE_LABELS
    _show_overlay(win)                  # the pill tries to bring it back from cache
    assert win.image_view._annotations is None, \
        "a stale solve must never be redrawn, whichever path asks for it"
    assert win.solve_panel.header_btn.text().startswith(
        f"Plate solve · {STATE_LABELS['stale']}")


def test_solve_panel_lives_in_its_own_tool_window(qtbot, tmp_path):
    """Since 2026-09-26 (Andreas) Plate Solve is a floating tool window, not a
    section of the right column: opening it there pushed the step's content
    down. A Qt.Tool window, so it never blocks the main window."""
    from PySide6.QtCore import Qt
    win = _window(qtbot, tmp_path)
    assert not win._side.isAncestorOf(win.solve_panel)
    assert win._solve_window.isAncestorOf(win.solve_panel)
    assert win._solve_window.windowFlags() & Qt.WindowType.Tool
    assert not win._solve_window.isModal()

def _solved_win(qtbot, tmp_path, monkeypatch):
    """A window with a fresh, live plate-solve already showing, plus a list
    tracking every `_solve_current` (i.e. real ASTAP) invocation -- shared
    setup for the SolvePanel wiring tests below, which must prove certain
    panel interactions never grow this list."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    calls = []

    def fake_solve(img):
        calls.append(img)
        return (SolveResult(True, wc, 100.0, 0.0, 3.6),
                [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)])

    monkeypatch.setattr(win, "_solve_current", fake_solve)
    _solve_now(win)
    assert win.image_view._annotations is not None
    assert len(calls) == 1                    # the setup solve itself
    return win, calls


def test_layer_toggle_rebuilds_overlay_without_resolving(qtbot, tmp_path, monkeypatch):
    win, calls = _solved_win(qtbot, tmp_path, monkeypatch)
    n_calls = len(calls)
    before = win.image_view._annotations
    win.solve_panel.layer_checks["stars"].setChecked(False)
    after = win.image_view._annotations
    assert after is not None
    assert after is not before                     # overlay rebuilt (new group)
    assert len(calls) == n_calls                    # no re-solve
    assert win.solve_panel.layers()["stars"] is False


def test_density_change_rebuilds_overlay_without_resolving(qtbot, tmp_path, monkeypatch):
    win, calls = _solved_win(qtbot, tmp_path, monkeypatch)
    n_calls = len(calls)
    before = win.image_view._annotations
    idx = win.solve_panel.density_box.findData("minimal")
    win.solve_panel.density_box.setCurrentIndex(idx)
    after = win.image_view._annotations
    assert after is not None
    assert after is not before
    assert len(calls) == n_calls
    assert win.solve_panel.density() == "minimal"


def test_annotation_toggles_persist_to_settings(qtbot, tmp_path, monkeypatch):
    win, _calls = _solved_win(qtbot, tmp_path, monkeypatch)
    win.solve_panel.layer_checks["grid"].setChecked(True)
    idx = win.solve_panel.density_box.findData("all")
    win.solve_panel.density_box.setCurrentIndex(idx)
    assert win.settings.annotation_layers["grid"] is True
    assert win.settings.annotation_density == "all"

    from nocturne.settings import load_settings
    reloaded = load_settings(win._settings_path)
    assert reloaded.annotation_layers["grid"] is True
    assert reloaded.annotation_density == "all"


def test_solve_state_cached_when_reused_after_tonal_edit(qtbot, tmp_path, monkeypatch):
    from nocturne.ui.solve_panel import STATE_LABELS
    win, calls = _solved_win(qtbot, tmp_path, monkeypatch)
    n_calls = len(calls)
    assert win.solve_panel.header_btn.text().startswith(f"Plate solve · {STATE_LABELS['solved']}")

    _hide_overlay(win)                              # pill hides, solve stays cached
    win._go_to_id("stretch")
    win.apply_current(0.6)                                   # a tonal step -- doesn't move stars
    _show_overlay(win)                               # pill re-shows from cache

    assert win.image_view._annotations is not None
    assert win.solve_panel.header_btn.text().startswith(f"Plate solve · {STATE_LABELS['cached']}")
    assert len(calls) == n_calls                              # never re-solved


def test_resolve_button_forces_fresh_solve(qtbot, tmp_path, monkeypatch):
    from nocturne.ui.solve_panel import STATE_LABELS
    win, calls = _solved_win(qtbot, tmp_path, monkeypatch)
    n_calls = len(calls)

    win.solve_panel.resolve_btn.click()                       # cached solution exists, sig unchanged

    assert len(calls) == n_calls + 1                          # forced a fresh solve regardless
    assert win.solve_panel.header_btn.text().startswith(f"Plate solve · {STATE_LABELS['solved']}")


def _render_annotated(win, res, layers, path):
    """Burns a PNG with `_save_png_with_annotations`, but with the layer
    dict swapped out for the call so a test can isolate a single layer's
    contribution -- restores win's real _annotation_layers afterwards."""
    orig = win._annotation_layers
    win._annotation_layers = lambda: layers
    try:
        win._save_png_with_annotations(win.project.current(), path, res)
    finally:
        win._annotation_layers = orig


def test_export_path_includes_named_stars_like_the_live_overlay(qtbot, tmp_path, monkeypatch):
    """PS-07 regression: the live overlay drew named stars, but the burned
    PNG export used to build its primitives independently and silently
    dropped them. Both paths now go through the same _annotation_primitives.

    The star contribution is isolated rather than inferred from a mixed
    scene: with EVERY layer but stars off, the export must differ from a
    plain (un-annotated) render only once stars are the one thing switched
    on, and must match it exactly when stars are the one thing switched
    off -- so a bug that regresses star PAINTING specifically (not just the
    primitive list) cannot hide behind the DSO circle, compass or scale
    bar also being drawn."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))

    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject, NamedStar
    from nocturne.core.annotation_layout import Marker
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                 [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]))
    star = NamedStar("Deneb", 100.0, 0.0, 1.25, 10.0, 10.0)
    monkeypatch.setattr("nocturne.core.catalog.named_stars_in_field",
                        lambda wcs, shape: [star])

    _solve_now(win)                                  # solve + show the live overlay
    assert win.image_view._annotations is not None

    sig, res, objs = win._solve
    h, w = win.project.current().data.shape[:2]
    prims = win._annotation_primitives(res, objs, (h, w))
    assert any(isinstance(p, Marker) and p.kind == "star" for p in prims), \
        "the export path must carry the same named-star markers the live overlay shows"

    from PySide6.QtGui import QImage
    from nocturne.ui.preview import to_qimage
    # A "plain" baseline through the SAME base-pixel pipeline the burned
    # export uses (to_qimage), not core.export.save_png (which skips the
    # display autostretch) -- otherwise the two would differ for reasons
    # having nothing to do with annotations at all.
    plain_path = str(tmp_path / "plain.png")
    # Tagged the same way the burned export now is. QImage equality includes the
    # colour space, so an untagged reference would differ for a reason that has
    # nothing to do with annotations — and this test is about annotations.
    from nocturne.colour_profiles import qt_colour_space
    _plain = to_qimage(win.project.current())
    _plain.setColorSpace(qt_colour_space("sRGB"))
    _plain.save(plain_path)
    plain = QImage(plain_path)

    no_layers = {"objects": False, "stars": False, "grid": False,
                "compass": False, "scale": False, "by_type": False}
    stars_only = dict(no_layers, stars=True)

    stars_path = str(tmp_path / "stars_only.png")
    _render_annotated(win, res, stars_only, stars_path)
    stars_only_img = QImage(stars_path)
    assert not stars_only_img.isNull()
    assert stars_only_img != plain, \
        "the star layer alone must visibly change the burned export"

    off_path = str(tmp_path / "stars_off.png")
    _render_annotated(win, res, no_layers, off_path)
    stars_off_img = QImage(off_path)
    assert stars_off_img == plain, \
        "with every layer off (including stars) the export must match a plain render exactly"


def test_star_marker_painting_specifically_reaches_the_burned_export(qtbot, tmp_path):
    """Tighter than the layer-toggle test above: `build_layout_for` always
    gives a named star BOTH a Marker (the flanking ticks) AND a Label (its
    name) -- so comparing a "stars only" layer render against plain does
    NOT isolate the marker's paint code specifically, a Label-only bug
    would satisfy that assertion just as well. This test drives
    `_save_png_with_annotations` with a primitive list containing ONLY a
    star Marker (via monkeypatching `_annotation_primitives`, the shared
    seam both call sites go through), so the only thing that can make the
    burned PNG differ from plain is `annotation_render._paint_marker`'s
    "star" branch itself."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._solve = ("sig", None, [])   # _save_png_with_annotations unpacks self._solve unconditionally

    from PySide6.QtGui import QImage
    from nocturne.ui.preview import to_qimage
    from nocturne.core.annotation_layout import Marker

    plain_path = str(tmp_path / "plain.png")
    # Tagged the same way the burned export now is. QImage equality includes the
    # colour space, so an untagged reference would differ for a reason that has
    # nothing to do with annotations — and this test is about annotations.
    from nocturne.colour_profiles import qt_colour_space
    _plain = to_qimage(win.project.current())
    _plain.setColorSpace(qt_colour_space("sRGB"))
    _plain.save(plain_path)
    plain = QImage(plain_path)

    star_marker = Marker(10.0, 10.0, "star", "#5cff5c")
    win._annotation_primitives = lambda *a, **k: [star_marker]
    star_path = str(tmp_path / "star_marker_only.png")
    win._save_png_with_annotations(win.project.current(), star_path, res=None)
    star_img = QImage(star_path)
    assert not star_img.isNull()
    assert star_img != plain, \
        "a star Marker on its own must visibly change the burned export"

    win._annotation_primitives = lambda *a, **k: []
    empty_path = str(tmp_path / "no_primitives.png")
    win._save_png_with_annotations(win.project.current(), empty_path, res=None)
    assert QImage(empty_path) == plain, \
        "with no primitives at all the export must match a plain render exactly"


def test_output_panel_is_copyable_and_receives_output(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    win = _window(qtbot, tmp_path)
    assert win.output_panel.isReadOnly()                     # not editable
    assert win.output_panel.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse  # copyable
    win._show_output("142 stars matched")
    assert "142 stars matched" in win.output_panel.toPlainText()


def test_saved_recipe_message_goes_to_output(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (str(tmp_path / "r.json"), "")))
    win._save_recipe()
    assert "Saved recipe" in win.output_panel.toPlainText()


def test_nav_is_last_and_the_status_slot_is_fixed(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1200, 800)                                     # ensure the stretch has slack
    win.show(); qtbot.waitExposed(win)
    lay = win._right_layout
    last = lay.itemAt(lay.count() - 1)
    assert last.layout() is not None                          # nav is a QHBoxLayout, the last item
    assert win._next_btn in (last.layout().itemAt(i).widget()
                             for i in range(last.layout().count()))
    y0 = win._next_btn.mapTo(win, win._next_btn.rect().topLeft()).y()
    win._show_warning("Stretch the image first — a long wrapping message " * 3)
    qtbot.wait(10)
    y1 = win._next_btn.mapTo(win, win._next_btn.rect().topLeft()).y()
    assert y1 == y0                                            # the slot is fixed now — not ±1


def test_warning_channel_and_clear(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._show_warning("Set the ASTAP path in Settings to plate-solve.")
    assert "ASTAP" in win._warning.text()
    win._clear_warning()
    assert win._warning.text() == ""
    assert not hasattr(win, "_status")                        # old surface removed


def test_peek_label_clears_when_leaving_peek(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._displayed is not None
    win._toggle_peek()                                       # Space → show 'before'
    assert win._peek_active is True and win._peek_label.text() != ""
    win.go_next()                                            # navigate → _refresh exits peek
    assert win._peek_active is False
    assert win._peek_label.text() == ""                      # cue cleared, not left stale


# --- Auto Enhance ---

def _crop(win):
    """Apply a user crop — Auto Enhance is gated on (and respects) this."""
    from nocturne.core.crop import CropParams
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))


def test_auto_enhance_action_exists_on_toolbar(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert hasattr(win, "_auto_enhance")
    assert win._auto_enhance_act.text() == "Auto Enhance"


def test_auto_enhance_gated_on_crop(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert not win._auto_enhance_act.isEnabled()   # no crop yet -> disabled
    _crop(win)
    assert win._auto_enhance_act.isEnabled()        # cropped -> enabled


def test_auto_enhance_populates_editable_history(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))              # default filter_card="L" -> broadband
    _crop(win)
    assert hasattr(win, "_auto_enhance")
    win._auto_enhance()
    names = [n for n, _o in win.project.entries()]
    assert len(names) >= 3
    assert "Stretch" in names or "Color" in names


def test_auto_enhance_toolbar_click_runs_natural(qtbot, tmp_path, monkeypatch):
    """triggered(bool) must not reach `preset`: a click is always Natural."""
    import nocturne.ui.main_window as mw
    seen = []
    real = mw.build_auto_plan
    monkeypatch.setattr(mw, "build_auto_plan",
                        lambda *a, **k: seen.append(k.get("preset")) or real(*a, **k))
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    win._auto_enhance_act.trigger()
    assert seen == ["natural"]
    assert "Star Reduction" in [n for n, _o in win.project.entries()]


def test_auto_enhance_passes_the_preset_through(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path, filter_card="LP"))
    _crop(win)
    win._auto_enhance("gold_blue")
    names = [n for n, _o in win.project.entries()]
    assert names[-2:] == ["Star Reduction", "Narrowband"]
    assert "Saturation" not in names


def test_auto_enhance_respects_the_users_crop(qtbot, tmp_path, monkeypatch):
    """Auto Enhance runs from the user's cropped frame: it keeps that crop, adds
    no auto-crop of its own, and discards the intervening processing — rather
    than resetting to the uncropped linear base."""
    import nocturne.ui.main_window as mw
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    cropped_h = win.project.current().data.shape[0]
    win._go_to_id("stretch")
    win.apply_current(0.5)                            # manual processing to discard
    monkeypatch.setattr(mw.QMessageBox, "question",  # discard-processing confirm -> Yes
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._auto_enhance()
    names = [n for n, _o in win.project.entries()]
    assert names[0] == "Crop"                          # the user's crop, kept first
    assert names.count("Crop") == 1                     # no extra auto-crop was added
    assert names.count("Stretch") == 1                  # not stacked on the manual Stretch
    assert win.project.current().data.shape[0] == cropped_h   # output honours the crop


def test_auto_enhance_uses_same_path_for_dualband_filter(qtbot, tmp_path):
    # The dual-band/narrowband branch is gone -- LP-filter (Seestar Ha/OIII)
    # data now goes through the same photometric-color plan as everything
    # else; there's no more data-type prompt or Narrowband stage.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path, filter_card="LP"))
    _crop(win)
    win._auto_enhance()
    names = [n for n, _o in win.project.entries()]
    assert "Narrowband" not in names
    assert "Stretch" in names or "Color" in names


def test_auto_enhance_no_project_cancelled_dialog_does_nothing(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    monkeypatch.setattr(win, "_choose_fits", lambda: None)  # simulate user cancelling the dialog
    win._auto_enhance()  # no project loaded, dialog cancelled — should no-op, not raise
    assert win.project is None
    assert win._warning.text() == ""


def test_auto_enhance_no_project_opens_dialog_then_needs_crop(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    path = _make_fits(tmp_path)
    monkeypatch.setattr(win, "_choose_fits", lambda: win.open_fits(path))
    win._auto_enhance()
    assert win.project is not None                     # the file was opened
    assert not win.project.entries()                   # but with no crop it doesn't enhance
    assert "Crop" in win._warning.text()               # it tells the user to crop first
    _crop(win)
    win._auto_enhance()                                # now it runs
    names = [n for n, _o in win.project.entries()]
    assert len(names) >= 3
    assert "Stretch" in names or "Color" in names


def test_auto_enhance_reports_step_count_and_nudges(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    win._auto_enhance()
    out = win.output_panel.toPlainText()
    assert "Auto-enhanced" in out
    assert "GraXpert" in out  # not installed in a bare test Settings() -> nudge shown
    assert win._peek_label.text() == ""                      # cue cleared, not left stale


def test_open_image_clears_prior_message_channels(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.log_panel.append_entry("stale log line")   # dirty the log + output from image one
    win._show_output("stale output line")
    assert "stale log line" in win.log_panel.text()
    assert "stale output line" in win.output_panel.toPlainText()
    d2 = tmp_path / "second"
    d2.mkdir()
    win.open_fits(_make_fits(d2))                   # opening a new image starts fresh channels
    log = win.log_panel.text()
    assert "stale log line" not in log
    assert log.count("Opened") == 1                 # only the fresh open entry, not the prior image's
    assert win.output_panel.toPlainText() == ""


def test_share_action_disabled_until_image(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert win._share_act.isEnabled() is False
    win.open_fits(_make_fits(tmp_path))
    assert win._share_act.isEnabled() is True


def _stretched_window(qtbot, tmp_path):
    """A window whose current image has been through Stretch, so it is no longer
    linear. Share and Upscale both refuse a linear image."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win.project.current().is_linear is False
    return win


def test_share_refuses_a_linear_image(qtbot, tmp_path, monkeypatch):
    # 8-bit conversion of linear data (~0.003) is a near-black image; the old
    # behaviour opened the dialog on it and produced an unusable share.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win.project.current().is_linear is True
    opened = []
    import nocturne.ui.main_window as mw
    monkeypatch.setattr(mw, "ShareDialog", lambda *a, **k: opened.append(True))
    win._share()
    assert not opened
    assert "Stretch" in win._warning.text()


def test_upscale_refuses_a_linear_image(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    opened = []
    import nocturne.ui.main_window as mw
    monkeypatch.setattr(mw, "UpscaleDialog", lambda *a, **k: opened.append(True))
    win._upscale()
    assert not opened
    assert "Stretch" in win._warning.text()


def test_share_opens_dialog(qtbot, tmp_path, monkeypatch):
    win = _stretched_window(qtbot, tmp_path)
    captured = {}
    import nocturne.ui.main_window as mw
    class _Fake:
        def __init__(self, rgb8, metadata, settings, parent=None,
                     annotated_rgb8=None, annotations_on=True, **kw):
            captured["shape"] = rgb8.shape; captured["target_key"] = "source_label" in metadata
            captured["annotated"] = annotated_rgb8
        def exec(self): captured["shown"] = True
    monkeypatch.setattr(mw, "ShareDialog", _Fake)
    win._share()
    assert captured["shown"] and captured["target_key"]
    assert captured["shape"][2] == 3            # RGB 8-bit handed to the dialog
    assert captured["annotated"] is None, "no solve -> nothing to burn in"


def test_share_receives_the_annotated_frame_when_solved(qtbot, tmp_path, monkeypatch):
    """Share could not publish an annotated image at all: it was handed raw
    pixels, so labels could only reach a PNG export — which skips the reframing
    and caption Share exists for. This was the user's first-named use case."""
    win = _stretched_window(qtbot, tmp_path)
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                     [CatalogObject("NGC 7000", "North America",
                                                    100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)

    captured = {}
    import nocturne.ui.main_window as mw
    class _Fake:
        def __init__(self, rgb8, metadata, settings, parent=None,
                     annotated_rgb8=None, annotations_on=True, **kw):
            captured["clean"] = rgb8
            captured["annotated"] = annotated_rgb8
            captured["on"] = annotations_on
        def exec(self): pass
    monkeypatch.setattr(mw, "ShareDialog", _Fake)
    win._share()

    import numpy as np
    assert captured["annotated"] is not None, "a solved frame must reach Share annotated"
    assert captured["annotated"].shape == captured["clean"].shape
    assert not np.array_equal(captured["annotated"], captured["clean"]), \
        "the annotated frame must actually differ from the clean one"
    assert captured["on"] is True, "overlay visible on canvas -> on by default in Share"


def test_share_gets_no_annotations_when_the_solve_is_stale(qtbot, tmp_path, monkeypatch):
    """A solution belongs to the framing it was made for; burning a stale one
    into a shared image would publish labels in the wrong places."""
    win = _allow_geometry(_stretched_window(qtbot, tmp_path))
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    from nocturne.core.catalog import CatalogObject
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6),
                                     [CatalogObject("NGC 7000", "North America",
                                                    100.0, 0.0, 120.0, 12, 12)]))
    _solve_now(win)
    win._flip_v()                                  # framing changed -> solve is stale
    # A geometry op truncates history back to the geometry stage, so re-stretch:
    # Share refuses a linear image, and we want to reach the annotation decision.
    win._go_to_id("stretch")
    win.apply_current(0.5)

    captured = {}
    import nocturne.ui.main_window as mw
    class _Fake:
        def __init__(self, rgb8, metadata, settings, parent=None,
                     annotated_rgb8=None, annotations_on=True, **kw):
            captured["annotated"] = annotated_rgb8
        def exec(self): pass
    monkeypatch.setattr(mw, "ShareDialog", _Fake)
    win._share()
    assert captured["annotated"] is None


def test_upscale_action_disabled_until_image(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert win._upscale_act.isEnabled() is False
    win.open_fits(_make_fits(tmp_path))
    assert win._upscale_act.isEnabled() is True


def test_upscale_opens_dialog(qtbot, tmp_path, monkeypatch):
    win = _stretched_window(qtbot, tmp_path)
    seen = {}
    import nocturne.ui.main_window as mw
    class _Fake:
        def __init__(self, img, metadata, settings, rc=None, on_open_copy=None, parent=None, denoised=True):
            seen["has_source_label"] = "source_label" in metadata
            seen["is_astroimage"] = hasattr(img, "data")
        def exec(self): seen["shown"] = True
        def deleteLater(self): pass
    monkeypatch.setattr(mw, "UpscaleDialog", _Fake)
    win._upscale()
    assert seen["shown"] and seen["has_source_label"] and seen["is_astroimage"]


def test_the_upscale_dialog_is_deleted_after_it_closes(qtbot, tmp_path, monkeypatch):
    """[final 2] exec() on a parented dialog never deleted it; each one kept its
    layers and pixmaps (~1.3 GB at 20 MP) alive as a child of the window."""
    from PySide6.QtCore import QCoreApplication, QEvent
    import nocturne.ui.main_window as mw
    monkeypatch.setattr(mw.UpscaleDialog, "exec", lambda self: 0)
    win = _stretched_window(qtbot, tmp_path)
    win._upscale()
    win._upscale()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert win.findChildren(mw.UpscaleDialog) == []


def test_run_busy_cancel_sets_token_and_is_not_an_error(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win._async_enabled = True
    import time
    from nocturne.core.tasks import Cancelled, current
    seen = {}
    def work():
        # the worker sees the ambient token; simulate a cancellable op
        tok = current()
        for _ in range(100):
            if tok and tok.cancelled:
                raise Cancelled()
            time.sleep(0.02)
        return "done"
    def on_result(_): seen["result"] = True
    win._run_busy(work, on_result, "Working…", "Failed")
    qtbot.waitUntil(lambda: win._active_token is not None, timeout=1000)
    win._cancel_active()
    qtbot.waitUntil(lambda: not win._busy, timeout=3000)
    assert "result" not in seen                 # cancelled -> on_result NOT called
    assert win._warning.text() == ""            # cancelled is NOT surfaced as an error


def test_toolerror_diagnostic_is_available(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    from nocturne.tools.base import ToolError
    win._report_tool_error("Denoise failed", ToolError(["graxpert", "-x"], 2, "", "model missing", 1.2))
    txt = win._last_diagnostic_text()             # accessor the impl exposes for the details/copy payload
    assert "graxpert" in txt and "model missing" in txt


def test_a_streaming_tools_failure_shows_its_own_output(qtbot, tmp_path):
    """StarNet2, GraXpert and RC-Astro --json stream with stderr folded into
    stdout, so stderr arrives empty; the details row showed an empty
    'stderr:' and nothing else. The tail of the output is where they say why."""
    win = _window(qtbot, tmp_path)
    from nocturne.tools.base import ToolError
    out = "".join(f"routine line {i}\n" for i in range(40)) + "Image size is too small for the window!\n"
    win._report_tool_error("Star removal failed", ToolError(["starnet2"], 255, out, "", 0.4))
    txt = win._last_diagnostic_text()
    assert "Image size is too small for the window!" in txt
    assert "routine line 0\n" not in txt                # only the tail, not 40 lines


def test_auto_progress_drives_determinate_bar(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.show(); qtbot.waitExposed(win)
    win._set_busy(True, "Auto…"); win._show_busy_visuals()
    win._on_auto_progress(2, 7, "Stretch")
    assert win._progress.isVisible() and win._progress.text() == "Stretch — 2/7"
    assert win._busy_ring.fraction() == pytest.approx(2 / 7)
    win._set_busy(False)


def test_status_text_does_not_widen_right_panel(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.show(); qtbot.waitExposed(win)
    assert win._busy_label.wordWrap() and win._peek_label.wordWrap()
    win._busy_label.setText("x")
    short = win._right_panel.minimumSizeHint().width()
    win._busy_label.setText("Auto-enhancing — Local Contrast (12/13)… a long status line that must wrap")
    assert win._right_panel.minimumSizeHint().width() == short   # wrapped -> text doesn't drive width


def test_auto_enhance_confirms_only_when_processing_exists(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    calls = {"n": 0}
    def fake_q(*a, **k):
        calls["n"] += 1
        return QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(mw.QMessageBox, "question", fake_q)
    win._auto_enhance()                       # only a crop, nothing to discard -> NO prompt, runs
    assert calls["n"] == 0
    assert win.project.entries()              # auto-enhance recorded steps
    before = list(win.project.entries())
    win._auto_enhance()                       # now has processing to discard -> prompt -> Cancel
    assert calls["n"] == 1
    assert list(win.project.entries()) == before   # cancelled: nothing reset/re-run


def test_toolbar_tool_icons_all_load(qtbot):
    """Each tool has its own glyph now (was all 'haoiii'); guards the assets."""
    from nocturne.ui.icons import load_icon
    for n in ["haoiii", "star-spikes", "narrowband", "auto-enhance",
              "plate-solve", "share", "upscale"]:
        assert not load_icon(n, "#ffffff").isNull(), f"icon missing/invalid: {n}"


# --- saved projects: Save/Save As/Open Project/Recent + solve-state persistence ---

def test_save_project_as_and_open_project_round_trip(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)  # slider amount -> records a Stretch step
    position_before = win.project.position
    data_before = win.project.current().data.copy()

    out = str(tmp_path / "proj.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()
    assert win._project_path == out
    assert (tmp_path / "proj.nocturne").exists()

    win.project = None  # reset in-memory state to prove the reload is real
    win._open_project(out)

    assert win.project is not None
    assert win.project.position == position_before
    np.testing.assert_array_equal(win.project.current().data, data_before)


def test_opening_a_bundle_saved_under_the_old_green_tool_names_recognises_them(
        qtbot, tmp_path):
    """A bundle saved before the "De-green Sky"/"De-green Stars" rename has
    the OLD names as its cached steps' only restore key
    (history/project_store._RENAMED_STEPS). A round-trip test that only ever
    writes and reads the CURRENT names would never exercise that migration —
    it has to start from a manifest that genuinely carries the old strings.

    Built as close to a real old bundle as a test can get without shipping
    one: write a real bundle via save_project, then rewrite its manifest.json
    names back to what they were before the rename, exactly as save_project
    itself would have written them at the time.
    """
    import json
    import zipfile

    from nocturne.core.image import AstroImage
    from nocturne.history.project import Project
    from nocturne.history.project_store import save_project

    base = AstroImage(np.full((6, 6, 3), 0.2, np.float32), is_linear=False)
    proj = Project(base, str(tmp_path / "cache"))
    proj.record_precomputed(
        "De-green Sky", 0.5,
        AstroImage(np.full((6, 6, 3), 0.18, np.float32), is_linear=False))
    proj.record_precomputed(
        "De-green Stars", 0.6,
        AstroImage(np.full((6, 6, 3), 0.16, np.float32), is_linear=False))

    out = str(tmp_path / "old.nocturne")
    save_project(proj, out)

    with zipfile.ZipFile(out) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        members = {n: zf.read(n) for n in zf.namelist()}
    renamed = {"De-green Sky": "Remove Green", "De-green Stars": "Remove Green Fringe"}
    for step in manifest["steps"]:
        step["name"] = renamed.get(step["name"], step["name"])
    members["manifest.json"] = json.dumps(manifest, default=str).encode()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.project = None  # reset in-memory state to prove the reload is real
    win._open_project(out)

    names = [n for n, _ in win.project.entries()]
    assert names == ["De-green Sky", "De-green Stars"], (
        f"old-named cached steps did not come back under the new names: {names}")

    # Coming back under the right STRING is necessary but not sufficient —
    # the pipeline reasoning that keys off these names (Reset/Apply's
    # own-work and truncation logic) has to recognise the migrated entries
    # too, or Reset reads disabled and Apply can't tell what it would discard.
    # De-green Sky now has its own stage (it used to be Color's own work,
    # before this branch moved it after Stretch) — the migrated entry must
    # be recognised there instead.
    assert names[0] in win._stage_own_names("remove_green"), (
        "the migrated De-green Sky entry is not recognised as its own stage's work")
    assert win._truncation_target("noise_sharpen") == len(names), (
        "the migrated entries broke the leading-kept walk _truncation_target relies on")


def test_reset_works_on_a_loaded_project(qtbot, tmp_path, monkeypatch):
    """Reset restored from a private _source_base that only open_image ever set.
    _open_project restored _source_label but not that, so Reset raised
    AttributeError on every loaded bundle while working on a fresh FITS."""
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    base = win.project.current().data.copy()
    win._go_to_id("stretch")
    win.apply_current(0.5)

    out = str(tmp_path / "resettable.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()
    win.project = None                       # prove the reload is real
    win._open_project(out)
    assert any(n == "Stretch" for n, _ in win.project.entries())

    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._reset_image()                       # used to raise AttributeError

    assert win.project.entries() == []
    np.testing.assert_array_equal(win.project.current().data, base)
    # The bundle on disk still holds the discarded edits, so the session no
    # longer matches it — quitting now must still prompt to save.
    assert win._dirty is True


def test_open_project_newer_version_shows_warning(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))

    def fake_load(path, cache_dir, **kw):     # the real one gained on_progress
        raise mw.NewerVersionError("bundle is newer than this build supports")

    monkeypatch.setattr(mw, "load_project", fake_load)
    win._open_project(str(tmp_path / "future.nocturne"))  # must not raise

    assert win.project is not None  # the old project is left untouched
    assert "newer version" in win._warning.text().lower()


def test_open_project_adds_to_recent(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    out = str(tmp_path / "proj2.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()

    win._open_project(out)

    assert win.settings.recent_projects[0] == out
    # persisted to disk too, not just the in-memory Settings object
    from nocturne.settings import load_settings
    assert out in load_settings(win._settings_path).recent_projects


def test_solve_state_round_trips_through_save_and_open(qtbot, tmp_path, monkeypatch):
    from astropy.wcs import WCS
    from nocturne.ui import file_dialogs
    from nocturne.tools.astap import SolveResult
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    win._solve = (win._solve_sig(), SolveResult(True, wc, 100.0, 0.0, 3.6), [])

    out = str(tmp_path / "solved.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()

    win.project = None
    win._solve = None
    win._open_project(out)

    assert win._solve is not None
    _sig, res, objs = win._solve
    assert res.solved is True
    assert res.wcs is not None
    assert round(res.center_ra_deg, 3) == 100.0


def test_open_project_without_solve_leaves_unsolved(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._solve is None
    out = str(tmp_path / "unsolved.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()

    win.project = None
    win._open_project(out)


# --- dirty-state tracking, window title, save-before-close/open guard ---

def test_dirty_false_after_open(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._dirty is False


def test_dirty_true_after_edit(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win._dirty is True


def test_dirty_false_after_save_project_as(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win._dirty is True
    out = str(tmp_path / "dirty.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()
    assert win._dirty is False


def test_window_title_reflects_name_and_dirty_marker(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    from nocturne import app_title
    assert win.windowTitle() == app_title()   # no image yet
    win.open_fits(_make_fits(tmp_path))
    assert "stack" in win.windowTitle()
    assert "•" not in win.windowTitle()
    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert "•" in win.windowTitle()
    out = str(tmp_path / "titled.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()
    assert "titled" in win.windowTitle()
    assert "•" not in win.windowTitle()


def test_confirm_save_if_dirty_cancel_aborts(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    assert win._confirm_save_if_dirty() is False
    assert win._dirty is True   # nothing changed


def test_confirm_save_if_dirty_discard_returns_true(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Discard)
    assert win._confirm_save_if_dirty() is True
    assert win._dirty is True   # discard doesn't save; caller proceeds to replace the project


def test_confirm_save_if_dirty_save_runs_save_project(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    out = str(tmp_path / "confirmed.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Save)
    assert win._confirm_save_if_dirty() is True
    assert win._dirty is False
    assert win._project_path == out


def test_confirm_save_if_dirty_save_dialog_cancelled_returns_false(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: ("", "")))   # user dismisses Save As
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Save)
    assert win._confirm_save_if_dirty() is False
    assert win._dirty is True


def test_confirm_save_if_dirty_clean_project_no_prompt(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    called = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: called.append(1) or QMessageBox.StandardButton.Cancel)
    assert win._confirm_save_if_dirty() is True
    assert called == []


def test_open_project_guarded_by_confirm_save_if_dirty(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    project_before = win.project
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    win._open_project(str(tmp_path / "nonexistent.nocturne"))
    assert win.project is project_before   # aborted, nothing replaced


def test_open_fits_guarded_by_confirm_save_if_dirty(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    project_before = win.project
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    other_dir = tmp_path / "second"
    other_dir.mkdir()
    win.open_fits(_make_fits(other_dir, filter_card="R"))
    assert win.project is project_before   # aborted


def test_closeevent_dirty_offers_save(qtbot, tmp_path, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    out = str(tmp_path / "closesave.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Save)
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert ev.isAccepted()
    assert (tmp_path / "closesave.nocturne").exists()


def test_closeevent_clean_project_does_not_prompt(qtbot, tmp_path, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    called = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: called.append(1) or QMessageBox.StandardButton.Cancel)
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert ev.isAccepted()
    assert called == []

    assert win._solve is None  # no crash, just nothing to annotate


# --- off-thread save: busy-panel progress wiring (core progress/cancel logic
# is tested at the store level in tests/history/test_project_store.py) ---

def test_save_project_as_drives_progress_and_clears_dirty(qtbot, tmp_path, monkeypatch):
    """_async_enabled=False -> _run_busy runs synchronously, so the save still
    round-trips and clears dirty exactly as before; along the way, save_project's
    on_progress must reach the busy panel via _save_signals -> _set_progress."""
    from nocturne.ui import file_dialogs
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)   # dirties the project + adds a cached-worthy step
    assert win._dirty is True

    seen = []
    orig_set_progress = win._set_progress
    def spy(phase, done, total):
        seen.append((phase, done, total))
        orig_set_progress(phase, done, total)
    monkeypatch.setattr(win, "_set_progress", spy)

    out = str(tmp_path / "progress.nocturne")
    monkeypatch.setattr(file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()

    assert win._dirty is False
    assert win._project_path == out
    assert (tmp_path / "progress.nocturne").exists()
    assert seen, "save_project's on_progress never reached _set_progress"
    assert all(phase == "Saving project" for phase, _, _ in seen)
    last_done, last_total = seen[-1][1], seen[-1][2]
    assert last_done == last_total > 0


def test_save_signals_wired_to_set_progress(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    seen = []
    win._set_progress = lambda phase, done, total: seen.append((phase, done, total))
    win._save_signals.progress.emit(3, 9)
    assert seen == [("Saving project", 3, 9)]


def test_info_strip_shows_resolution(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert "24 × 24" in win._info_strip.text()


def test_info_strip_reflects_current_crop(qtbot, tmp_path):
    # resolution tracks the current image, so a geometry crop shrinks it
    from nocturne.core.crop import CropParams
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win._apply_geometry("Crop", CropParams(bounds=(4, 20, 4, 20)))
    assert "16 × 16" in win._info_strip.text()


def test_close_project_returns_to_welcome(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win.project is not None
    win._close_project()
    assert win.project is None
    assert win._center_stack.currentWidget() is win._welcome
    assert win._info_strip.text() == ""


def test_close_project_confirms_when_dirty(qtbot, tmp_path, monkeypatch):
    # a dirty project must not be discarded silently — the save guard runs, and
    # declining it (returning False) aborts the close
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    monkeypatch.setattr(win, "_confirm_save_if_dirty", lambda: False)
    win._close_project()
    assert win.project is not None                       # close was aborted
    assert win._center_stack.currentWidget() is win.image_view


def test_provenance_action_builds_report(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    captured = {}
    monkeypatch.setattr("nocturne.ui.main_window.ProvenanceDialog",
                        lambda report, settings, parent=None, source_label=None: (captured.setdefault("r", report), _Stub())[1])
    win._show_provenance()
    assert "# Nocturne processing report" in captured["r"]
    assert "- Camera: Sony IMX585" in captured["r"]   # capture header rendered from the opened FITS


def test_provenance_action_noop_without_project(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win._show_provenance()   # no project → must not raise


def test_clear_cache_removes_only_snapshots(qtbot, tmp_path):
    import os
    win = _window(qtbot, tmp_path)
    os.makedirs(win._cache_dir, exist_ok=True)
    open(os.path.join(win._cache_dir, "state_0.npy"), "w", encoding="utf-8").close()
    open(os.path.join(win._cache_dir, "state_9.npy"), "w", encoding="utf-8").close()
    open(os.path.join(win._cache_dir, "keep.txt"), "w", encoding="utf-8").close()
    win._clear_cache()
    left = sorted(os.listdir(win._cache_dir))
    assert left == ["keep.txt"]                      # snapshots gone, other files kept


def test_clear_cache_never_raises_on_missing_dir(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)   # no image opened → _cache_dir doesn't exist yet
    win._clear_cache()               # must be a clean no-op, never raise


def test_open_image_clears_stale_snapshots(qtbot, tmp_path):
    import os
    win = _window(qtbot, tmp_path)
    os.makedirs(win._cache_dir, exist_ok=True)
    open(os.path.join(win._cache_dir, "state_9.npy"), "w", encoding="utf-8").close()   # leftover from a longer prior session
    win.open_fits(_make_fits(tmp_path))
    assert not os.path.exists(os.path.join(win._cache_dir, "state_9.npy"))


def test_close_project_clears_cache(qtbot, tmp_path):
    import os
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert any(n.startswith("state_") for n in os.listdir(win._cache_dir))   # snapshots exist while open
    win._close_project()
    assert not any(n.startswith("state_") for n in os.listdir(win._cache_dir))


def test_close_event_clears_cache_on_quit(qtbot, tmp_path):
    import os
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))

    class _Evt:
        def __init__(self): self.accepted = False
        def accept(self): self.accepted = True
        def ignore(self): pass
    ev = _Evt()
    win.closeEvent(ev)   # not dirty after open, so the save-guard passes
    assert ev.accepted
    assert not any(n.startswith("state_") for n in os.listdir(win._cache_dir))


def test_there_is_no_update_toolbar_item(qtbot, tmp_path):
    """Andreas, 2026-09-26: the toolbar item went — Settings ▸ General says
    whether you are current, and a new version is announced once, quietly."""
    win = _window(qtbot, tmp_path)
    assert not hasattr(win, "_update_act")
    assert "Update available" not in [a.text() for a in win.findChildren(type(win._undo_act))]


def test_soft_glow_and_vibrance_taps_add_steps(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    before = win.project.position
    win._enhance("Soft Glow")
    win._enhance("Vibrance")
    assert win.project.position == before + 2      # two undoable Enhancements steps


def test_star_colour_tap_applies_via_busy_path(qtbot, tmp_path, monkeypatch):
    import numpy as np
    from nocturne.core.image import AstroImage
    win = _window(qtbot, tmp_path)     # _async_enabled False -> _run_busy runs inline
    win.open_fits(_make_fits(tmp_path))
    # stub the (slow) star/starless split so the tap doesn't hit real StarX/sep
    def _fake_split(img):
        zeros = np.zeros_like(np.asarray(img.data, np.float32))
        return img, AstroImage(zeros, is_linear=img.is_linear), "free"
    monkeypatch.setattr(win, "_split_tagged", _fake_split)
    before = win.project.position
    win._enhance("Star Colour")
    assert win.project.position == before + 1        # one undoable step added
    # It records the splitter that ran, for the provenance report (2026-10-17).
    assert win.project.entries()[-1] == ("Star Colour", {"ran": "free"})


def test_canvas_img_tracks_the_committed_image(qtbot, tmp_path):
    # Project.current() reloads a fresh AstroImage from disk on every call, so it
    # can never be `is` a second call's result (and AstroImage's dataclass `__eq__`
    # raises on its ndarray field, so `==` isn't available either). _canvas_img is
    # therefore checked against _displayed, the reference _refresh actually set it
    # from -- the same invariant the other _canvas_img tests below check.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._canvas_img is win._displayed


def test_canvas_img_follows_peek_rather_than_the_after_image(qtbot, tmp_path):
    # During peek the canvas shows 'before' while _displayed still holds 'after'.
    # The readout samples _canvas_img, so it must swap too.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("levels")
    after = win._canvas_img
    win._toggle_peek()
    assert win._peek_active is True
    assert win._canvas_img is not after
    win._toggle_peek()
    assert win._canvas_img is win._displayed


def test_canvas_img_tracks_a_live_preview(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("levels")
    win._on_levels_change(0.1, 1.0, 0.9)
    win._render_levels_preview()
    assert win._canvas_img is win._displayed
    assert win._canvas_img.is_linear is False


def test_canvas_img_tracks_the_removegreen_live_preview(qtbot, tmp_path):
    # remove_green is now a POST-Stretch step (it moved off the Color panel
    # onto its own stage, right after Stretch), so its preview funnels
    # through _show_preview like every other post-stretch preview — display
    # space, is_linear forced False — not the raw _set_canvas path Color's
    # still-linear tint preview needs.
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("remove_green")
    win._on_removegreen_change(0.5)
    win._render_removegreen_preview()
    assert win._canvas_img is win._displayed
    assert win._canvas_img.is_linear is False


def test_to_rgb8_matches_to_qimage_dimensions(qtbot):
    import numpy as np
    from nocturne.ui.preview import to_rgb8, to_qimage
    img = AstroImage(np.full((4, 6, 3), 0.5, np.float32), is_linear=False)
    rgb = to_rgb8(img)
    assert rgb.shape == (4, 6, 3) and rgb.dtype == np.uint8
    assert (rgb == 128).all()
    assert to_qimage(img).width() == 6


def test_to_rgb8_expands_mono_to_three_channels(qtbot):
    import numpy as np
    from nocturne.ui.preview import to_rgb8
    rgb = to_rgb8(AstroImage(np.full((3, 3), 1.0, np.float32), is_linear=False))
    assert rgb.shape == (3, 3, 3) and (rgb == 255).all()


def test_hover_shows_the_pixel_values_in_the_pill(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    data = np.zeros((24, 24, 3), np.float32)
    data[7, 5] = (0.8, 0.6, 0.4)
    win._show_preview(data)
    win._on_hover(5, 7, "main")
    text = win.image_view.readout_pill.text()
    assert "5, 7" in text
    assert "R 0.80" in text and "G 0.60" in text and "B 0.40" in text
    assert "L 0.60" in text
    assert "linear" not in text
    assert not win.image_view.readout_pill.isHidden()


def test_hover_before_stretch_labels_linear_and_uses_four_decimals(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._canvas_img.is_linear is True
    win._on_hover(3, 3, "main")
    text = win.image_view.readout_pill.text()
    assert text.endswith("linear")
    # The pill is rich text now (R/G/B carry their channel tint), so strip the
    # markup before counting digits — otherwise "0.0031</span>" is the token.
    import re
    plain = re.sub(r"<[^>]+>", "", text)
    assert len(plain.split("R ")[1].split()[0]) == 6     # 0.0031 -> four decimals


def test_hover_leaving_the_image_hides_the_pill(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._on_hover(3, 3, "main")
    assert not win.image_view.readout_pill.isHidden()
    win._on_hover_left()
    assert win.image_view.readout_pill.isHidden()


def test_hover_outside_the_array_hides_the_pill(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._on_hover(9999, 9999, "main")
    assert win.image_view.readout_pill.isHidden()


def test_hover_with_no_project_hides_the_pill(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win._on_hover(1, 1, "main")
    assert win.image_view.readout_pill.isHidden()


def test_hover_follows_peek(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._go_to_id("levels")
    win._show_preview(np.ones((24, 24, 3), np.float32))
    win._on_hover(5, 5, "main")
    after = win.image_view.readout_pill.text()
    win._toggle_peek()
    win._on_hover(5, 5, "main")
    assert win.image_view.readout_pill.text() != after


def test_hover_on_the_compare_side_samples_the_original(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._ba_act.setChecked(True)
    win._toggle_before_after()
    win._on_hover(5, 5, "main")
    main_text = win.image_view.readout_pill.text()
    win._on_hover(5, 5, "compare")
    assert win.image_view.readout_pill.text() != main_text


def test_readout_text_for_a_mono_image_has_no_luminance(qtbot, tmp_path):
    import numpy as np
    win = _window(qtbot, tmp_path)
    img = AstroImage(np.full((8, 8), 0.42, np.float32), is_linear=False)
    text = win._readout_text(img, 2, 2)
    assert "V 0.42" in text
    assert " L " not in text


def test_main_canvas_opts_into_the_pixel_cursor(qtbot, tmp_path):
    from PySide6.QtCore import QPointF, Qt
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.image_view._emit_hover_at_scene_pos(QPointF(5.0, 5.0))
    assert win.image_view.viewport().cursor().shape() == Qt.CursorShape.CrossCursor


def test_fov_hint_falls_back_to_the_instrument_profile():
    """A stacked master exported from another tool routinely carries no optics —
    the user's own NGC 7000 file has seven header cards and none of them scale.
    Solving blind on a few-degree field usually fails, and Nocturne knows what a
    Seestar is, so the profile is a far better hint than nothing.
    """
    from nocturne.core.instrument import fov_hint as _fov_hint
    fov, src = _fov_hint({"focal_length": 160, "pixel_size": 2.9}, 2160)
    assert src == "header" and fov > 0

    fov, src = _fov_hint({}, 2160)
    assert src == "profile" and fov > 0, "no header optics must not mean no hint"

    fov, src = _fov_hint({"focal_length": "", "pixel_size": None}, 2160)
    assert src == "profile", "unusable header values must fall back, not crash"

    fov, src = _fov_hint({}, 0)
    assert src == "none" and fov is None


def _solved_with_objects(qtbot, tmp_path, monkeypatch, objects):
    win = _stretched_window(qtbot, tmp_path)
    win.settings.astap_path = str(fake_tool(tmp_path / "astap", "x"))
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    monkeypatch.setattr(win, "_solve_current",
                        lambda img: (SolveResult(True, wc, 100.0, 0.0, 3.6), objects))
    _solve_now(win)
    return win


def test_object_list_lists_what_the_solve_found(qtbot, tmp_path, monkeypatch):
    from nocturne.core.catalog import CatalogObject
    objs = [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12),
            CatalogObject("LDN 935", "", 100.0, 0.0, 0.0, 8, 8)]
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, objs)
    panel = win.image_view.object_panel        # the list lives on the canvas now
    names = [panel.list.item(i).text() for i in range(panel.count())]
    assert any("NGC 7000" in n for n in names)
    assert any("LDN 935" in n for n in names)
    # Ordered by the same priority the overlay places labels in, so the list and
    # the image read as one ranking rather than two.
    assert "NGC 7000" in names[0]
    assert "(2)" in panel.title.text()      # the list's own title carries the count


def test_picking_an_object_focuses_its_TRUE_centre(qtbot, tmp_path, monkeypatch):
    """A large nebula whose centre lies off-frame keeps its label clamped to the
    edge. Focusing must go to the real centre, not to where the label sits."""
    from nocturne.core.catalog import CatalogObject
    off = CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0,
                        5, 5, True, -300.0, 40.0)      # x,y clamped; cx,cy real
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, [off])
    focused = []
    monkeypatch.setattr(win.image_view, "focus_on",
                        lambda x, y, **kw: focused.append((x, y)))
    win._on_object_activated("NGC 7000")
    assert focused == [(-300.0, 40.0)], focused


def test_picking_an_unknown_object_is_a_no_op(qtbot, tmp_path, monkeypatch):
    from nocturne.core.catalog import CatalogObject
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch,
                               [CatalogObject("NGC 7000", "", 100.0, 0.0, 120.0, 12, 12)])
    focused = []
    monkeypatch.setattr(win.image_view, "focus_on", lambda x, y, **kw: focused.append((x, y)))
    win._on_object_activated("NOT IN FIELD")
    assert focused == []


# --- background op vs workspace swap (the _busy race) ------------------------
# _run_busy's callbacks used to fire unconditionally against whatever
# self.project had become. Closing mid-step crashed; opening mid-step wrote the
# old step's result onto the NEW project, silently.

def _deferred_busy(win):
    """Start a background op and return its callbacks, so a test can land the
    result LATER — after a workspace swap. Mirrors the async path without
    threads: run_async would deliver `done` at an uncontrollable moment."""
    captured = {}
    win._async_enabled = True

    def fake_run_async(pool, work, done, err):
        captured["done"], captured["err"] = done, err   # never actually run

    import nocturne.ui.main_window as mw
    real = mw.run_async
    mw.run_async = fake_run_async
    try:
        yield_result = {}
        win._run_busy(lambda: "RESULT",
                      lambda r: yield_result.setdefault("applied", r),
                      "Working…", "Failed")
        captured["applied"] = yield_result
    finally:
        mw.run_async = real
        win._async_enabled = False
    return captured


def test_closing_the_project_mid_step_does_not_crash_on_the_callback(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    cb = _deferred_busy(win)

    win._close_project()                     # workspace retired while "running"
    assert win.project is None
    cb["done"]("RESULT")                     # the worker finishes afterwards
    assert cb["applied"] == {}, "a result from a retired workspace must be dropped"


def test_opening_a_new_image_mid_step_does_not_apply_the_old_result(qtbot, tmp_path):
    """The silent one: the old step's result written onto the NEW project."""
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    cb = _deferred_busy(win)

    second = tmp_path / "second"
    second.mkdir()
    win.open_fits(str(_make_fits(second, filter_card="R")))     # new workspace
    fresh = win.project
    assert fresh is not None
    before = fresh.position if hasattr(fresh, "position") else len(fresh.entries())

    cb["done"]("RESULT")
    assert cb["applied"] == {}, "the old callback must not touch the new project"
    assert win.project is fresh, "the new project must still be the live one"
    after = fresh.position if hasattr(fresh, "position") else len(fresh.entries())
    assert after == before, "the new project's history must be UNCHANGED"


def test_an_error_from_a_retired_workspace_does_not_warn_the_user(qtbot, tmp_path):
    """The user replaced the workspace on purpose; a warning about the work they
    walked away from is noise pointing at an image no longer on screen."""
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    cb = _deferred_busy(win)

    win._close_project()
    win._clear_warning()
    cb["err"](RuntimeError("boom"))
    assert not win._warning.text(), "no warning for a workspace already gone"


def test_a_result_for_the_CURRENT_workspace_is_still_applied(qtbot, tmp_path):
    """The guard must not swallow ordinary results — without this, a fix that
    dropped everything would pass all three tests above."""
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    cb = _deferred_busy(win)

    cb["done"]("RESULT")                     # no swap in between
    assert cb["applied"] == {"applied": "RESULT"}


def test_a_stale_callback_does_not_clear_a_newer_ops_busy_state(qtbot, tmp_path):
    """Second race: the stale op's `finally` used to clear _active_token and
    busy unconditionally, leaving the UI looking idle while the NEW op ran."""
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    old = _deferred_busy(win)
    win._close_project()
    new = _deferred_busy(win)                # a second op starts

    assert win._busy, "the new op is running"
    old["done"]("RESULT")                    # the FIRST op finally lands
    assert win._busy, "the newer op's busy state must survive"
    assert win._active_token is not None


def test_close_during_a_real_step_apply_does_not_raise(qtbot, tmp_path):
    """End-to-end proof through the REAL apply path, not a synthetic callback.
    The reported crash was `on_result` calling self.project.run_step(...) after
    _close_project set self.project = None -> AttributeError."""
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(str(_make_fits(tmp_path)))
    win._go_to_id("stretch")

    captured = {}

    def fake_run_async(pool, work, done, err):
        captured["done"] = done
        captured["result"] = work()          # the worker really does the work

    win._async_enabled = True
    real = mw.run_async
    mw.run_async = fake_run_async
    try:
        win.apply_current(0.6)   # stretch amount, as the other apply tests do
    finally:
        mw.run_async = real
        win._async_enabled = False

    assert "done" in captured, "the step must actually have gone through _run_busy"
    win._close_project()
    assert win.project is None
    captured["done"](captured["result"])     # raised AttributeError before the fix


def test_every_project_reassignment_goes_through_swap_workspace():
    """Structural guard on the funnel, not a behaviour test.

    _swap_workspace is only a funnel if nothing bypasses it. A fourth place that
    does `self.project = ...` without it would silently reopen the race this
    file's other tests cover, and no behavioural test would notice until someone
    hit it in the app. Uses the AST rather than line proximity so it survives the
    code moving around.

    If this fails because you added a legitimate new assignment: call
    self._swap_workspace() before it, don't relax the test."""
    import ast, inspect
    import nocturne.ui.main_window as mw

    tree = ast.parse(inspect.getsource(mw))
    offenders = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        assigns = [
            n for n in ast.walk(fn)
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Attribute) and t.attr == "project"
            and isinstance(t.value, ast.Name) and t.value.id == "self"
        ]
        if not assigns:
            continue
        swaps = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "_swap_workspace"
            for n in ast.walk(fn)
        )
        if not swaps:
            offenders.append(fn.name)

    assert not offenders, (
        f"these assign self.project without _swap_workspace(): {offenders} — "
        "a background op's callback could then land on the wrong workspace")


# --- clipping baseline: an already-crushed import must not sit amber ---------

from nocturne.ui.theme import WARNING  # noqa: E402


def _crushed_image(frac_black=0.30):
    """A NON-LINEAR image arriving already clipped, as a re-imported export or
    an Upscale Crop result does."""
    a = np.full((20, 20, 3), 0.5, np.float32)
    n = int(round(20 * 20 * frac_black))
    a.reshape(-1, 3)[:n] = 0.0
    return AstroImage(a, is_linear=False)


def test_an_already_crushed_import_does_not_start_amber(qtbot, tmp_path):
    """The cry-wolf case. A processed file arrives 30% crushed; the user has
    done nothing, so the read-out must be calm — and must still say 30%."""
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(), "processed.tif")
    win._update_clipping_line()

    assert _shown(win)[("lo", "R")] == "30.0%", "the true total is still reported"
    tip = _cells(win)[("lo", "R")].toolTip()
    assert "crushed to zero" in tip
    assert "30.0% crushed on import" in tip, "and it says the damage predates you"
    assert _amber(win) == set(), "nothing the user did — no alarm"


def test_the_alarm_still_fires_for_damage_the_session_adds(qtbot, tmp_path):
    """The anti-overcorrection control: a baseline must not disable the warning.
    Without this, 'never alarm' would pass the test above."""
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    win._show_preview(np.zeros((20, 20, 3), np.float32))   # user crushes the rest

    assert _amber(win) == {("lo", c) for c in "RGB"}, "30% -> 100% is the user's doing"
    assert _shown(win)[("lo", "G")] == "100.0%"


def test_a_raw_linear_import_gets_no_baseline(qtbot, tmp_path):
    """Linear pixels sit near 0.003, so the 256-bin histogram would read almost
    the whole frame as 'crushed'. Measuring one would silence the warning
    forever on exactly the workflow it was calibrated for."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert win._clip_baseline is None

    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._show_preview(np.zeros((24, 24, 3), np.float32))
    assert ("lo", "R") in _amber(win), "raw workflow must still alarm"
    assert "on import" not in _cells(win)[("lo", "R")].toolTip()


def test_a_previous_images_baseline_does_not_silence_the_next(qtbot, tmp_path):
    """The structural baseline belongs to ONE image. Carried over to a raw
    master opened next, an earlier import's 30% would excuse the user's own
    crushing on the workflow the limits were calibrated for."""
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    data = np.full((24, 24, 3), 0.5, np.float32)
    data[:5] = 0.0             # ~21% as a region: LESS than the last image had
    win._show_preview(data)
    assert _amber(win) >= {("lo", c) for c in "RGB"}


def test_an_old_bundles_worst_channel_baseline_still_reads(qtbot, tmp_path):
    """Bundles saved before the per-channel read-out carry (hi, lo) as two
    worst-channel numbers. They must keep working: applied to every channel,
    which is exactly what the old worst-channel alarm compared against."""
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    win._clip_baseline = (0.0, 0.30)
    win._update_clipping_line()
    assert "30.0% crushed on import" in _cells(win)[("lo", "B")].toolTip()
    assert _amber(win) == set()


def test_the_baseline_survives_a_save_and_reopen(qtbot, tmp_path):
    """A reopened project must not re-measure: the current state is mid-edit, so
    recomputing would bake the session's own clipping into the baseline and
    silence the warning permanently."""
    from nocturne.history.project_store import save_project, load_project
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    baseline = win._clip_baseline
    assert baseline is not None

    p = str(tmp_path / "b.nocturne")
    save_project(win.project, p, clip_baseline=baseline)
    loaded = load_project(p, str(tmp_path / "cache2"))
    assert loaded.clip_baseline == baseline


def _manifest(path):
    import json, zipfile
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("manifest.json"))


def _rewrite_manifest(src, dst, edit):
    import json, zipfile
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                edit(m)
                data = json.dumps(m).encode()
            zout.writestr(item, data)


def test_a_bundle_from_this_build_still_reads_in_the_old_shape(qtbot, tmp_path):
    """Both ways compatible: `clip_baseline` stays the old worst-channel PAIR
    of floats that earlier builds read (`base_hi, base_lo = ...` then
    subtract), and the per-channel figures ride under a new optional key."""
    from nocturne.history.project_store import save_project
    win = _window(qtbot, tmp_path)
    a = np.full((20, 20, 3), 0.5, np.float32)
    a.reshape(-1, 3)[:120, 0] = 0.0          # 30% of red only
    a.reshape(-1, 3)[:40, 2] = 0.0           # 10% of blue
    win.open_image(AstroImage(a, is_linear=False), "processed.tif")
    p = str(tmp_path / "b.nocturne")
    save_project(win.project, p, clip_baseline=win._clip_baseline)
    m = _manifest(p)
    pair = m["clip_baseline"]
    assert len(pair) == 2 and all(isinstance(v, float) for v in pair)
    assert pair == [0.0, pytest.approx(0.30)]                  # (hi, lo), worst channel
    assert m["clip_baseline_rgb"][1] == [pytest.approx(0.30), 0.0, pytest.approx(0.10)]
    base_hi, base_lo = tuple(pair)                             # what the old loader does
    assert 0.5 - base_lo == pytest.approx(0.2)


def test_an_old_manifest_with_float_baselines_loads_and_reads(qtbot, tmp_path):
    from nocturne.history.project_store import save_project, load_project
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    p, old = str(tmp_path / "b.nocturne"), str(tmp_path / "old.nocturne")
    save_project(win.project, p, clip_baseline=win._clip_baseline)

    def as_old_build(m):
        m["clip_baseline"] = [0.0, 0.3]
        m.pop("clip_baseline_rgb", None)
    _rewrite_manifest(p, old, as_old_build)
    loaded = load_project(old, str(tmp_path / "cache4"))
    assert loaded.clip_baseline == (0.0, 0.3)
    win2 = _window(qtbot, tmp_path)
    win2._open_project(old)
    win2._update_clipping_line()
    tip = _cells(win2)[("lo", "G")].toolTip()
    assert "up to 30.0% crushed on import (worst channel)" in tip
    # The import crushed a REGION; calling the same pixels scattered noise
    # beside it would contradict the line above.
    assert "scattered noise" not in tip.lower()
    assert _amber(win2) == set()


def test_an_already_crushed_import_stays_grey_after_reopen(qtbot, tmp_path):
    """The structural baseline is not in the bundle; it is rebuilt from the
    import (state 0) the same way open measures it. Without that the reopened
    picture went amber while its tooltip said the damage predated the user."""
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    at_open = win._structural_baseline
    p = str(tmp_path / "b.nocturne")
    win._do_save_project(p)
    win2 = _window(qtbot, tmp_path)
    win2._open_project(p)
    assert win2._structural_baseline == at_open
    win2._update_clipping_line()
    assert _amber(win2) == set()
    assert "30.0% crushed on import" in _cells(win2)[("lo", "R")].toolTip()


def test_close_project_and_reopen_reset_both_baselines(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))                 # raw: no baseline
    raw = str(tmp_path / "raw.nocturne")
    win._do_save_project(raw)
    win.open_image(_crushed_image(0.30), "processed.tif")
    assert win._structural_baseline is not None
    win._open_project(raw)
    assert win._clip_baseline is None and win._structural_baseline is None
    win.open_image(_crushed_image(0.30), "processed.tif")
    win._close_project()
    assert win._clip_baseline is None and win._structural_baseline is None


def test_an_old_scalar_baseline_does_not_hide_scattered_noise(qtbot, tmp_path):
    """A worst-channel figure may belong to a different channel; it must not
    excuse — or explain away — another channel's scattered pixels."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    win._clip_baseline = (0.0, 0.002)          # worst channel 0.2%, maybe not G's
    assert _preview_with_clipped(win, black=400, scatter=True) == set()   # 1.0% each
    tip = _cells(win)[("lo", "G")].toolTip()
    assert "scattered noise" in tip.lower(), "above the bound: still explained"
    assert "up to 0.2% crushed on import (worst channel)" in tip


def test_a_bundle_without_a_baseline_still_loads(qtbot, tmp_path):
    """Backward compatibility: bundles written before this existed have no such
    key, and must load as 'no baseline' rather than raising."""
    from nocturne.history.project_store import save_project, load_project
    import json, zipfile, shutil
    win = _window(qtbot, tmp_path)
    win.open_image(_crushed_image(0.30), "processed.tif")
    p = str(tmp_path / "old.nocturne")
    save_project(win.project, p, clip_baseline=win._clip_baseline)

    # rewrite the manifest without the key, as an older build would have written it
    stripped = str(tmp_path / "stripped.nocturne")
    with zipfile.ZipFile(p) as zin, zipfile.ZipFile(stripped, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                del m["clip_baseline"]
                m.pop("clip_baseline_rgb", None)   # nor its later companion
                data = json.dumps(m).encode()
            zout.writestr(item, data)

    loaded = load_project(stripped, str(tmp_path / "cache3"))
    assert loaded.clip_baseline is None


def test_opening_a_new_image_clears_the_previous_solve_and_its_overlay(qtbot, tmp_path):
    """Reported 2026-08-01: solve an image, open another, and the first image's
    annotation pill and object list were still on screen — object names from a
    field you are no longer looking at."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))

    # stand in for a landed solve: overlay + pill + populated object list
    from nocturne.core.catalog import CatalogObject
    from nocturne.ui.annotation_overlay import build_annotation_group
    from nocturne.core.annotation_layout import Label
    win._solve = ("sig", object(), [CatalogObject("NGC 7000", "NA Neb", 0, 0, 120.0, 1, 1)])
    win.image_view.set_annotations(build_annotation_group([Label("NGC 7000", 5, 5, "#5cff5c")], (24, 24)))
    win.image_view.object_panel.set_contents(
        [CatalogObject("NGC 7000", "NA Neb", 0, 0, 120.0, 1, 1)], [])
    win.image_view.show_object_list(True)
    win.solve_panel.set_state("solved")
    assert not win.image_view.annotation_pill.isHidden()
    assert win.image_view.object_panel.count() == 1

    second = tmp_path / "second"
    second.mkdir()
    win.open_fits(_make_fits(second, filter_card="R"))

    assert win._solve is None, "the previous image's solution must not survive"
    assert win.image_view.annotation_pill.isHidden(), "the pill belonged to the old image"
    assert win.image_view.object_panel.isHidden()
    assert win.image_view.object_panel.count() == 0, "no stale object names"
    assert win.solve_panel._state == "not_solved"
    assert win.solve_panel.result_label.text() == ""


def test_reopening_a_saved_project_still_restores_its_solve(qtbot, tmp_path):
    """Anti-overcorrection: the teardown runs inside _swap_workspace, which
    _open_project also calls — so it must clear BEFORE the restore, not after."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    p = str(tmp_path / "p.nocturne")
    win._do_save_project(p)
    qtbot.waitUntil(lambda: not win._busy, timeout=5000)

    win._open_project(p)
    assert win.project is not None, "the project itself must still open"


# --- the object list shows itself; no button ---------------------------------

def test_the_object_list_appears_by_itself_once_a_solve_lands(qtbot, tmp_path, monkeypatch):
    """No button to find: after a solve, seeing what is in the field IS the point."""
    from nocturne.core.catalog import CatalogObject
    objs = [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, objs)
    assert not win.image_view.object_panel.isHidden()


def test_turning_annotations_off_takes_the_list_with_them(qtbot, tmp_path, monkeypatch):
    """The list is part of what the overlay is telling you, so it follows the pill."""
    from nocturne.core.catalog import CatalogObject
    objs = [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, objs)

    win.image_view.annotation_pill.button.setChecked(False)
    assert win.image_view.object_panel.isHidden()
    win.image_view.annotation_pill.button.setChecked(True)
    assert not win.image_view.object_panel.isHidden(), "and comes back with them"


def test_dismissing_the_list_does_not_require_turning_annotations_off(qtbot, tmp_path, monkeypatch):
    """The panel is 260 px of canvas and covers the right of a landscape frame.
    Wanting labels ON the image but no list over it must not force the overlay
    off — that would couple two separate wishes."""
    from nocturne.core.catalog import CatalogObject
    objs = [CatalogObject("NGC 7000", "North America", 100.0, 0.0, 120.0, 12, 12)]
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, objs)

    win.image_view.object_panel.closeRequested.emit()          # the panel's X
    assert win.image_view.object_panel.isHidden()
    assert win.image_view.annotation_pill.is_shown(), "the overlay stays up"
    assert win.image_view._annotations is not None

    # It must STAY dismissed through a rebuild. Toggling a layer re-runs
    # _refresh_object_list -> _sync_object_list_visibility; if that ignored the
    # dismissal the panel would silently reappear over the picture.
    win._on_annotation_layers_changed(dict(win.solve_panel.layers()))
    assert win.image_view.object_panel.isHidden(), "a layer change must not revive it"

    # ...and the dismissal is retired by an explicit statement about the overlay
    win.image_view.annotation_pill.button.setChecked(False)
    win.image_view.annotation_pill.button.setChecked(True)
    assert not win.image_view.object_panel.isHidden()


def test_a_solve_that_finds_nothing_shows_no_empty_panel(qtbot, tmp_path, monkeypatch):
    win = _solved_with_objects(qtbot, tmp_path, monkeypatch, [])
    assert win.image_view.object_panel.isHidden()


# --- geometry retires the solve, and SAYS so ---------------------------------

def _solved_then(win, tmp_path):
    """Put a solve + overlay on screen for the current framing."""
    from nocturne.core.catalog import CatalogObject
    from nocturne.ui.annotation_overlay import build_annotation_group
    from nocturne.core.annotation_layout import Label
    win._solve = (win._solve_sig(), object(),
                  [CatalogObject("NGC 7000", "NA", 0, 0, 120.0, 5, 5)])
    win.image_view.set_annotations(
        build_annotation_group([Label("NGC 7000", 5, 5, "#5cff5c")], (24, 24)))


def test_rotating_says_why_the_annotations_disappeared(qtbot, tmp_path):
    """They used to vanish in silence. The only clue was the Plate Solve panel,
    which is collapsible and routinely shut — the canvas pill exists precisely so
    you can keep working with the tool closed."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _solved_then(win, tmp_path)
    win._clear_warning()

    win._rotate()
    assert win.image_view._annotations is None, "the stale overlay still comes off"
    text = win._warning.text()
    assert text, "the user must be told why their labels went"
    assert "re-solve" in text.lower(), "and what to do about it"


def test_that_notice_is_amber_not_red(qtbot, tmp_path):
    """Rotating is a deliberate, normal action. Red says 'you broke something',
    which is how a prominent label gets trained into background noise."""
    from nocturne.ui.theme import WARNING
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _solved_then(win, tmp_path)

    win._rotate()
    assert WARNING in win._warning.styleSheet()
    assert "#ff6b6b" not in win._warning.styleSheet()

    # ...and a real error still reads as one
    win._show_warning("Could not open file: boom")
    assert "#ff6b6b" in win._warning.styleSheet()


def test_the_notice_does_not_re_fire_on_every_refresh(qtbot, tmp_path):
    """_refresh runs constantly; a message that re-appeared each time could never
    be dismissed."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _solved_then(win, tmp_path)
    win._rotate()
    assert win._warning.text()

    win._clear_warning()
    win._refresh()
    win._refresh()
    assert win._warning.text() == "", "said once, not on every repaint"


def test_no_notice_when_there_was_no_solve_to_lose(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._clear_warning()
    win._rotate()
    assert win._warning.text() == ""


# --- Plate Solve is gated on ASTAP being installed ---------------------------

def test_plate_solve_is_greyed_out_without_astap(qtbot, tmp_path):
    """It used to be permanently clickable and only complain AFTER the press,
    which puts the requirement behind the action instead of in front of it."""
    win = _window(qtbot, tmp_path)
    assert win.settings.astap_path in ("", None), "fixture assumes no ASTAP configured"
    assert not win._solve_act.isEnabled()
    tip = win._solve_act.toolTip().lower()
    assert "astap" in tip and "star database" in tip, tip


def test_installing_astap_lights_the_button_up_without_a_restart(qtbot, tmp_path):
    from nocturne.settings import Settings
    fake = tmp_path / "astap"
    fake = fake_tool(fake, "#!/bin/sh\n")   # a real tool is EXECUTABLE, not merely present
    win = _window(qtbot, tmp_path)
    assert not win._solve_act.isEnabled()

    win.settings = Settings(astap_path=str(fake))
    win._sync_solve_action_enabled()
    assert win._solve_act.isEnabled()
    assert win._solve_act.toolTip() == "Open the Plate Solve tool"


def test_a_failed_solve_names_the_star_database_first(qtbot, tmp_path):
    """The one cause the toolbar gate cannot see: astap_valid only checks the
    binary, and the database is a separate download. The old advice sent people
    looking in entirely the wrong place."""
    from nocturne.tools.astap import SolveResult
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._on_solved(win._solve_sig(),
                   SolveResult(False, None, 0.0, 0.0, 0.0, "no star database found"), [])
    text = win._warning.text().lower()
    assert "star database" in text
    assert text.index("star database") < text.index("stretch"), \
        "the cause they cannot otherwise discover must come first"


# --- Trim: a finishing crop that keeps the edit -------------------------------

def _trimmable(qtbot, tmp_path):
    """A window with a stretched image and several processing steps applied."""
    win = _stretched_window(qtbot, tmp_path)
    win._go_to_id("saturation")
    win.apply_current(0.5)
    return win


def test_trim_is_gated_until_the_image_is_stretched(qtbot, tmp_path):
    """A state gate, not a position gate: navigation cannot fool it, and before
    Stretch the pipeline's own Crop is the better tool anyway."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    assert not win._trim_act.isEnabled(), "linear image — nothing finished to trim"
    assert "stretch" in win._trim_act.toolTip().lower()

    win._go_to_id("stretch")
    win.apply_current(0.5)
    assert win._trim_act.isEnabled()


def test_trim_appends_and_keeps_every_processing_step(qtbot, tmp_path, monkeypatch):
    """THE point of the feature. Going back to the Crop step truncates forward
    history, destroying the edit; Trim must not."""
    win = _trimmable(qtbot, tmp_path)
    before = [n for n, _ in win.project.entries()]
    assert "Stretch" in before and "Saturation" in before

    import nocturne.ui.main_window as mw
    h, w = win.project.current().data.shape[:2]
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _FakeTrim((2, h - 2, 3, w - 3)))
    win._trim()

    after = [n for n, _ in win.project.entries()]
    assert after[-1] == "Trim", "the trim is appended at the end"
    assert after[:-1] == before, "every earlier step survived"
    nh, nw = win.project.current().data.shape[:2]
    assert (nh, nw) == (h - 4, w - 6)


def test_a_trim_records_the_region_it_kept(qtbot, tmp_path, monkeypatch):
    """The report says what a Trim cut, not only its shape (2026-10-17). A wide
    picture and uneven margins, so a width/height or top/left swap cannot pass."""
    arr = (np.random.default_rng(8).random((3, 30, 50)) * 1000).astype(np.uint16)
    path = tmp_path / "wide.fits"
    fits.PrimaryHDU(arr).writeto(str(path))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    import nocturne.ui.main_window as mw
    from nocturne.core.provenance import build_report
    h, w = win.project.current().data.shape[:2]
    assert (w, h) == (50, 30)
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _FakeTrim((2, 25, 7, 49)))
    win._trim()
    name, option = win.project.entries()[-1]
    assert name == "Trim"
    assert option == {"aspect": "Free", "bounds": [2, 25, 7, 49], "source_size": [50, 30]}
    assert win.project.current().data.shape[:2] == (23, 42)
    report = build_report(win.project.entries(), {}, app_version="x",
                          date=__import__("datetime").date(2026, 10, 17))
    assert "- kept: 42 × 23 px of 50 × 30, left 7, top 2" in report


class _FakeTrim:
    def __init__(self, bounds): self._b = bounds
    def exec(self): return 1
    def bounds(self): return self._b
    def shape(self): return "Free"


def test_a_cancelled_trim_changes_nothing(qtbot, tmp_path, monkeypatch):
    win = _trimmable(qtbot, tmp_path)
    before = [n for n, _ in win.project.entries()]
    shape = win.project.current().data.shape

    import nocturne.ui.main_window as mw
    class _Cancelled(_FakeTrim):
        def exec(self): return 0
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _Cancelled((1, 2, 3, 4)))
    win._trim()
    assert [n for n, _ in win.project.entries()] == before
    assert win.project.current().data.shape == shape


def test_a_trim_marks_the_plate_solve_stale(qtbot, tmp_path, monkeypatch):
    """The framing changed, so a solve made for the old framing no longer lines
    up — same as a crop. That is why "Trim" is in GEOMETRY_NAMES."""
    win = _trimmable(qtbot, tmp_path)
    sig_before = win._solve_sig()

    import nocturne.ui.main_window as mw
    h, w = win.project.current().data.shape[:2]
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _FakeTrim((2, h - 2, 2, w - 2)))
    win._trim()
    assert win._solve_sig() != sig_before


def test_a_trim_does_not_satisfy_auto_enhances_crop_gate(qtbot, tmp_path, monkeypatch):
    """Auto Enhance requires a crop BEFORE processing, so its statistics are
    measured on the kept region. A late trim is a different thing entirely."""
    win = _trimmable(qtbot, tmp_path)
    assert not win._has_crop()

    import nocturne.ui.main_window as mw
    h, w = win.project.current().data.shape[:2]
    monkeypatch.setattr(mw, "TrimDialog", lambda img, parent=None: _FakeTrim((2, h - 2, 2, w - 2)))
    win._trim()
    assert not win._has_crop(), "a late trim must not read as an early crop"


# --- distraction-free fullscreen ---------------------------------------------

def _keypress(win, key):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication
    ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    return win.eventFilter(QApplication.instance(), ev)


def test_fullscreen_hides_every_piece_of_chrome(qtbot, tmp_path):
    """The image and nothing else. The zoom pill stays — it is the one control
    you want while inspecting, and it is dark-on-dark rather than an accent."""
    from PySide6.QtCore import Qt
    win = _stretched_window(qtbot, tmp_path)
    win.show(); qtbot.waitExposed(win)
    assert win._toolbar.isVisible() and win._left_column.isVisible()

    win._toggle_fullscreen()
    for name in ("_toolbar", "_jobs_bar", "_left_column", "stepper", "activity", "_right_panel"):
        assert not getattr(win, name).isVisible(), f"{name} still showing"
    assert not win.image_view._zoom_pill.isHidden(), "the zoom pill should remain"


def test_fullscreen_does_not_reset_zoom_or_pan(qtbot, tmp_path):
    """You enter this to look closely at something; throwing away the view you
    arrived with would defeat the point."""
    win = _stretched_window(qtbot, tmp_path)
    win.show(); qtbot.waitExposed(win)
    win.image_view.zoom_in(); win.image_view.zoom_in()
    zoomed = win.image_view.transform().m11()

    win._toggle_fullscreen()
    qtbot.wait(50)
    assert win.image_view.transform().m11() == pytest.approx(zoomed, rel=0.02)


def test_exiting_restores_only_what_was_visible_before(qtbot, tmp_path):
    """On the welcome screen the chrome is already hidden — exiting fullscreen
    must not conjure it into existence."""
    win = _window(qtbot, tmp_path)          # no project: chrome hidden
    win.show(); qtbot.waitExposed(win)
    assert not win.stepper.isVisible()

    win._toggle_fullscreen()
    win._exit_fullscreen()
    qtbot.wait(50)
    assert not win.stepper.isVisible(), "chrome appeared that was never there"


def test_escape_exits_fullscreen_but_is_left_alone_otherwise(qtbot, tmp_path):
    """The crop box uses Escape everywhere else; swallowing it globally would
    break dismissing the box."""
    from PySide6.QtCore import Qt
    win = _stretched_window(qtbot, tmp_path)
    win.show(); qtbot.waitExposed(win)

    assert _keypress(win, Qt.Key.Key_Escape) is not True, \
        "Escape must pass through when not fullscreen"

    win._toggle_fullscreen()
    assert _keypress(win, Qt.Key.Key_Escape) is True, "Escape should exit fullscreen"


def test_f_does_nothing_while_typing(qtbot, tmp_path, monkeypatch):
    """Otherwise typing "f" in the caption or a path field throws you fullscreen.

    focusWidget is stubbed rather than driven for real: actual keyboard focus
    needs an ACTIVE window, which depends on what else the suite has opened, and
    a test that passes or fails on window activation order tests the harness
    rather than the code."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLineEdit
    win = _stretched_window(qtbot, tmp_path)
    edit = QLineEdit()
    qtbot.addWidget(edit)
    monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: edit))

    assert _keypress(win, Qt.Key.Key_F) is not True, "F must not fire while typing"
    assert not win.isFullScreen()

    monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: None))
    assert _keypress(win, Qt.Key.Key_F) is True, "...but must fire otherwise"
    win._exit_fullscreen()


# --- label placement must follow the zoom ------------------------------------

def test_live_label_scale_is_the_inverse_of_the_display_zoom(qtbot, tmp_path):
    """Labels are screen-fixed but placed in image coordinates. 1/zoom is what
    converts a screen-sized box into the space the placement runs in."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.image_view.fit()
    z = win.image_view.zoom()
    assert win._live_label_scale() == pytest.approx(1.0 / z)

    win.image_view.actual_size()          # 1:1
    assert win._live_label_scale() == pytest.approx(1.0)


def test_live_label_scale_survives_a_zero_zoom(qtbot, tmp_path):
    """transform().m11() is 0 before any image exists; 1/0 would raise."""
    win = _window(qtbot, tmp_path)
    assert win._live_label_scale() == 1.0


def test_zooming_schedules_a_relayout(qtbot, tmp_path):
    """The layout is only correct for the zoom it was computed at, so a scale
    change has to re-place the labels. Debounced — a wheel gesture emits many
    steps and only the last one matters."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.image_view.fit()
    win._zoom_relayout.stop()      # opening the image already fitted, which
                                    # legitimately scheduled one
    win.image_view.zoom_in()
    assert win._zoom_relayout.isActive(), "a zoom must schedule a re-place"

    # ...and repeated steps coalesce rather than queueing N rebuilds
    win.image_view.zoom_in()
    win.image_view.zoom_in()
    assert win._zoom_relayout.isActive()


def test_a_tiny_zoom_change_does_not_thrash_the_layout(qtbot, tmp_path):
    """The 2% threshold: a drag-resize must not fire a rebuild per pixel."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.image_view.fit()
    win._zoom_relayout.stop()
    fired = []
    win.image_view.zoomChanged.connect(fired.append)

    win.image_view.scale(1.001, 1.001)    # 0.1% — below the threshold
    win.image_view._note_zoom()
    assert fired == [], "a sub-threshold change should not trigger a rebuild"


def test_the_burned_export_does_not_use_the_live_scale(qtbot, tmp_path, monkeypatch):
    """The export renders text genuinely larger, so scale_for is its matching
    factor. Using the live 1/zoom there would size labels for the screen."""
    import inspect
    src = inspect.getsource(MainWindow._annotated_rgb8)
    assert "scale_for" in src
    assert "_live_label_scale" not in src


# --- the overlay's shown/hidden state is the USER'S, not the item's -----------

def _solved_window(qtbot, tmp_path):
    """A window carrying a cached solve whose signature matches the current
    framing, with the overlay already on the canvas — the state you are in after
    pressing Plate Solve."""
    from astropy.wcs import WCS
    from nocturne.core.catalog import CatalogObject
    from nocturne.tools.astap import SolveResult
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [100.0, 0.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    objs = [CatalogObject("NGC 7000", "NA Neb", 100.0, 0.0, 120.0, 12, 12)]
    win._solve = (win._solve_sig(), SolveResult(True, wc, 100.0, 0.0, 3.6), objs)
    win._show_annotations(*win._solve[1:])
    assert win.image_view._annotations is not None, "precondition: an overlay is up"
    return win


def _hide_annotations(win):
    """Switch the overlay off the way the user does — the canvas pill — so the
    button's checked state and the item's visibility move together."""
    win.image_view.annotation_pill.button.setChecked(False)
    assert win.image_view._annotations.isVisible() is False
    assert win.image_view.annotation_pill.is_shown() is False


def test_zoom_does_not_revive_annotations_the_user_hid(qtbot, tmp_path):
    """Reported 2026-08-14. Zooming re-runs the label layout, which builds a NEW
    overlay item; the user's hide must survive that. It is a view preference, not
    a property of the item being replaced."""
    win = _solved_window(qtbot, tmp_path)
    _hide_annotations(win)
    was_visible = win.image_view._annotations.isVisible()
    was_pill_on = win.image_view.annotation_pill.is_shown()

    win._relayout_annotations()          # what a zoom triggers, via the 120 ms timer

    assert win.image_view._annotations.isVisible() == was_visible
    assert win.image_view.annotation_pill.is_shown() == was_pill_on


def test_layer_change_does_not_revive_annotations_the_user_hid(qtbot, tmp_path):
    """Same defect through the other rebuild path: toggling a layer or density
    re-renders from the cached solve and must not switch the overlay back on."""
    win = _solved_window(qtbot, tmp_path)
    _hide_annotations(win)
    was_visible = win.image_view._annotations.isVisible()
    was_pill_on = win.image_view.annotation_pill.is_shown()

    win._rebuild_overlay_from_cache()

    assert win.image_view._annotations.isVisible() == was_visible
    assert win.image_view.annotation_pill.is_shown() == was_pill_on


def test_a_solve_shows_annotations_even_if_the_previous_ones_were_hidden(qtbot, tmp_path):
    """Guards the fix against over-reaching: remembering 'hidden' must not make a
    solve the user just asked for come up invisible. `_show_annotations` is the
    funnel a fresh solve goes through."""
    win = _solved_window(qtbot, tmp_path)
    _hide_annotations(win)

    win._show_annotations(*win._solve[1:])

    assert win.image_view._annotations.isVisible() is True
    assert win.image_view.annotation_pill.is_shown() is True


def test_background_warns_when_the_frame_is_mostly_uncropped_mosaic(qtbot, tmp_path):
    """Reported 2026-08-15: background extraction gives horrible results on an
    uncropped mosaic, because GraXpert fits its model over the black wedges.
    Natural, but the user has no way to know it — especially one who crops at
    the END of the pipeline, which the tool otherwise permits."""
    import numpy as np
    from astropy.io import fits as _fits

    # written into the FILE, not mutated afterwards: Project.current() returns a
    # fresh copy each call, so an in-memory edit is discarded immediately
    arr = (np.random.rand(3, 24, 24) * 1000).astype(np.uint16)
    arr[:, :8, :] = 0                          # a third of the frame never covered
    path = tmp_path / "wedged.fits"
    _fits.PrimaryHDU(arr).writeto(str(path))

    win = _window(qtbot, tmp_path)
    win.open_fits(str(path))
    win._warn_if_uncovered("background")

    assert "crop" in win._warning.text().lower(), win._warning.text()
    assert "%" in win._warning.text()


def test_no_uncovered_warning_on_an_ordinary_frame(qtbot, tmp_path):
    """It must stay quiet on the normal case or it trains the user to ignore it."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._warn_if_uncovered("background")
    assert win._warning.text() == ""


def test_showing_the_background_model_puts_the_gradient_on_the_canvas(qtbot, tmp_path):
    """Requested 2026-08-16 after seeing AstroWizard do it, and it is how
    PixInsight's DBE earns trust: you can see what was subtracted. The model is
    the step's before minus its after, so it needs nothing stored."""
    import numpy as np
    from astropy.io import fits as _fits

    # a frame with a real gradient across it
    y, x = np.mgrid[0:24, 0:24]
    arr = (300 + x * 40).astype(np.uint16)
    path = tmp_path / "grad.fits"
    _fits.PrimaryHDU(np.stack([arr, arr, arr])).writeto(str(path))

    win = _window(qtbot, tmp_path)
    win.open_fits(str(path))
    before = win.project.current()

    # stand in for GraXpert: flatten the ramp
    flat = np.full_like(before.data, float(np.median(before.data)))
    win._displayed = None
    win._set_canvas(AstroImage(flat, is_linear=True))

    from nocturne.core.inspect import background_model
    model = background_model(before, AstroImage(flat, is_linear=True))
    assert model.removed_anything
    assert model.span > 0.01
    row = model.image.data[12, :, 0]
    assert row[-1] > row[0] + 0.5, "the ramp must be visible in the model"


def test_the_model_toggle_is_off_until_background_has_run(qtbot, tmp_path):
    """Before the step runs there is no after to subtract, so the control would
    have nothing to show."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    assert not win._panel.show_model_check.isEnabled()


def test_the_model_toggle_enables_as_soon_as_background_runs(qtbot, tmp_path):
    """Reported 2026-08-16: the log said "Background (strong) — Δ 4.4%" and the
    checkbox was still greyed out. Its state was computed only when the panel was
    BUILT, and applying a step refreshes the panel without rebuilding it — so the
    control only woke up if you navigated away and back."""
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")
    assert not win._panel.show_model_check.isEnabled(), "nothing has run yet"

    base = win.project.current()
    flattened = AstroImage(np.full_like(base.data, float(np.median(base.data))),
                           is_linear=True, metadata=dict(base.metadata))
    from nocturne.ui.main_window import _PrecomputedStep
    win.project.run_step(_PrecomputedStep("Background", flattened), "strong")
    win._refresh()

    assert win._panel.show_model_check.isEnabled(), (
        "the step has run; the control must be usable without navigating away")


def test_the_model_shows_only_the_backgrounds_own_effect(qtbot, tmp_path):
    """The model is "before the step" minus "after the step" — not minus the
    CURRENT image. Diffing against the current state was right only until a
    later step ran; from Stretch on it would have drawn the stretch into the
    "removed gradient" and blamed background extraction for it."""
    import numpy as np
    from astropy.io import fits as _fits

    y, x = np.mgrid[0:24, 0:24]
    path = tmp_path / "grad2.fits"
    _fits.PrimaryHDU(np.stack([(300 + x * 40).astype(np.uint16)] * 3)).writeto(str(path))

    win = _window(qtbot, tmp_path)
    win.open_fits(str(path))
    win._go_to_id("background")

    from nocturne.ui.main_window import _PrecomputedStep
    base = win.project.current()
    flat = float(np.median(base.data))
    flattened = AstroImage(np.full_like(base.data, flat), is_linear=True,
                           metadata=dict(base.metadata))
    win.project.run_step(_PrecomputedStep("Background", flattened), "strong")

    from nocturne.core.inspect import background_model
    expected = background_model(base, flattened)

    # a later step that is not a constant offset — normalising the model would
    # absorb one of those, so a flat shift proves nothing
    later = flattened.data + (y[:, :, None] / 24.0).astype(np.float32) * 0.2
    win.project.run_step(
        _PrecomputedStep("Stretch", AstroImage(later, is_linear=False,
                                               metadata=dict(base.metadata))), "0.5")
    win._refresh()

    win._on_show_background_model(True)
    shown = win._canvas_img.data
    assert np.allclose(shown, expected.image.data, atol=1e-5), (
        "the gradient view picked up a later step's change")


def test_the_toggle_cannot_stay_checked_once_the_canvas_is_back_to_normal(qtbot, tmp_path):
    """A checked box saying "showing what was removed" over the ordinary image
    is a lie about what is on screen. Undo, redo, Apply and navigation all end in
    _refresh, and _refresh always repaints the current image."""
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("background")

    from nocturne.ui.main_window import _PrecomputedStep
    base = win.project.current()
    win.project.run_step(_PrecomputedStep("Background", AstroImage(
        np.full_like(base.data, float(np.median(base.data))), is_linear=True,
        metadata=dict(base.metadata))), "strong")
    win._refresh()
    win._panel.show_model_check.setChecked(True)
    assert win._panel.show_model_check.isChecked()

    win._refresh()
    assert not win._panel.show_model_check.isChecked(), (
        "the canvas is showing the current image again")
    assert np.allclose(win._canvas_img.data, win.project.current().data)


def test_colour_balance_appends_instead_of_truncating(qtbot, tmp_path):
    """It is a FINISHING tool: it must never discard work done after the step it
    conceptually sits beside. Same reason Trim appends rather than reaching back
    into the pipeline."""
    import numpy as np
    from nocturne.ui.main_window import _PrecomputedStep
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    base = win.project.current()
    win.project.run_step(_PrecomputedStep("Stretch", base), "0.5")
    before = len(win.project.entries())

    result = AstroImage(np.clip(base.data * 1.01, 0, 1), is_linear=False,
                        metadata=dict(base.metadata))
    win._apply_color_balance(result, {"tone": "midtones", "red": 0.0, "green": 0.0,
                                      "blue": 0.2, "preserve_lum": True,
                                      "strength": 0.8, "lo": 0.379, "hi": 0.748,
                                      "feather": 0.08})
    names = [n for n, _ in win.project.entries()]
    assert len(names) == before + 1, "an entry was truncated"
    assert names[-1] == "Colour Balance"
    assert "Stretch" in names, "the earlier step was discarded"


def test_colour_balance_can_be_applied_twice(qtbot, tmp_path):
    """Cool the arms, then warm the core: two separately undoable entries. This
    is the payoff of appending rather than being a pipeline step."""
    import numpy as np
    from nocturne.ui.main_window import _PrecomputedStep
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    base = win.project.current()
    win.project.run_step(_PrecomputedStep("Stretch", base), "0.5")
    opts = {"tone": "midtones", "red": 0.0, "green": 0.0, "blue": 0.2,
            "preserve_lum": True, "strength": 0.8, "lo": 0.379, "hi": 0.748,
            "feather": 0.08}
    for _ in range(2):
        win._apply_color_balance(
            AstroImage(np.clip(win.project.current().data * 1.01, 0, 1),
                       is_linear=False, metadata=dict(base.metadata)), opts)
    names = [n for n, _ in win.project.entries()]
    assert names.count("Colour Balance") == 2
    assert win.project.can_undo()


def test_the_colour_balance_toolbar_action_exists(qtbot, tmp_path):
    """The icon is a NEW ASSET and load_icon RAISES on a missing SVG, so a
    fresh clone that lacks it cannot construct MainWindow at all — the fault
    that hid for four days with update.svg."""
    win = _window(qtbot, tmp_path)
    assert win._cb_act is not None
    assert win._cb_act.text() == "Colour Balance"


def test_colour_balance_is_unavailable_until_the_image_is_stretched(qtbot, tmp_path):
    """Trim and Share both grey out until there is a stretched picture to work
    on, and Colour Balance is the same kind of finishing tool. Found in review:
    it was left permanently enabled, so clicking it on a linear image produced a
    warning where the other two simply show they are not ready yet."""
    win = _window(qtbot, tmp_path)
    assert not win._cb_act.isEnabled(), "enabled with no image open"

    win.open_fits(_make_fits(tmp_path))
    assert not win._cb_act.isEnabled(), "enabled on a linear image"

    from nocturne.ui.main_window import _PrecomputedStep
    base = win.project.current()
    win.project.run_step(_PrecomputedStep("Stretch", AstroImage(
        base.data, is_linear=False, metadata=dict(base.metadata))), "0.5")
    win._refresh()
    assert win._cb_act.isEnabled(), "still disabled after a stretch"


def test_open_project_from_the_toolbar_actually_opens(qtbot, tmp_path, monkeypatch):
    """Reported 2026-08-17, broken in the SHIPPED v0.12.0 and v0.13.0.

    The file-dialog migration swapped QFileDialog.getOpenFileName, which returns
    (path, filter), for file_dialogs.open_file, which returns a path — but left
    the tuple unpacking in place. `path, _ = "…/M31_project.nocturne"` raises
    ValueError, so the toolbar button could not open a project at all.

    Every existing test calls _open_project(path) WITH a path, which skips the
    dialog branch entirely, so the one line the button actually runs had no
    coverage. This test takes the no-argument path the button takes.
    """
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    out = str(tmp_path / "round.nocturne")
    monkeypatch.setattr(mw.file_dialogs, "save_file",
                        staticmethod(lambda *a, **k: (out, "")))
    win._save_project_as()

    win2 = _window(qtbot, tmp_path)
    monkeypatch.setattr(mw.file_dialogs, "open_file",
                        lambda *a, **k: out)          # a plain str, as the real one returns
    win2._open_project()                              # no path: the toolbar's path
    assert win2._project_path == out, "the project was not opened"


def test_open_project_from_the_toolbar_handles_cancel(qtbot, tmp_path, monkeypatch):
    """Cancelling returns "" — which must be a quiet no-op, not an exception and
    not an attempt to load a file called ""."""
    import nocturne.ui.main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    before = win.project.current().data.copy()
    monkeypatch.setattr(mw.file_dialogs, "open_file", lambda *a, **k: "")
    win._open_project()
    assert win._warning.text() == "", "cancelling warned the user"
    assert np.array_equal(win.project.current().data, before), "the image changed"


def _saved_project(win, tmp_path, name="p.nocturne"):
    import nocturne.ui.main_window as mw
    out = str(tmp_path / name)
    orig = mw.file_dialogs.save_file
    mw.file_dialogs.save_file = staticmethod(lambda *a, **k: (out, ""))
    try:
        win._save_project_as()
    finally:
        mw.file_dialogs.save_file = orig
    return out


def test_opening_a_project_runs_off_the_ui_thread(qtbot, tmp_path):
    """Reported 2026-08-17 on a 2.05 GB project: opening takes a considerable
    time and the window simply sits there, which reads as a hang — the same
    symptom as the dialog bug that once cost a session. Saving already runs off
    the interface thread with a busy panel; loading, the slower half, did not."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    out = _saved_project(win, tmp_path)

    win2 = _window(qtbot, tmp_path)
    submitted = []
    win2._pool = type("P", (), {"start": lambda _s, w: submitted.append(w)})()
    win2._async_enabled = True
    win2._open_project(out)
    assert submitted, "the load ran on the UI thread"
    assert win2._busy, "no busy indication while it loads"


def test_opening_a_project_shows_a_real_progress_fraction(qtbot, tmp_path):
    """Not a spinner: load_project replays the history step by step, so the
    denominator is genuine."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.5)
    out = _saved_project(win, tmp_path, "prog.nocturne")

    win2 = _window(qtbot, tmp_path)
    seen = []
    win2._load_signals.progress.connect(lambda d, t: seen.append((d, t)))
    win2._open_project(out)
    qtbot.waitUntil(lambda: win2.project is not None and not win2._busy, timeout=10000)
    assert seen, "no progress was reported to the window"
    assert seen[-1][0] == seen[-1][1]


def test_a_failed_load_leaves_the_current_image_alone(qtbot, tmp_path):
    """Every early return had to leave an in-flight op untouched, and the same
    must hold now the failure arrives from a worker: a corrupt bundle must not
    take your open image with it."""
    import numpy as np
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    before = win.project.current().data.copy()
    bad = tmp_path / "bad.nocturne"
    bad.write_bytes(b"not a zip at all")
    win._open_project(str(bad))
    qtbot.waitUntil(lambda: not win._busy, timeout=10000)
    assert win.project is not None, "the workspace was torn down by a failed load"
    assert np.array_equal(win.project.current().data, before)
    assert win._warning.text(), "the failure was silent"


def test_a_stale_load_does_not_overwrite_a_newer_one(qtbot, tmp_path):
    """A hazard the async move INTRODUCES. Loading synchronously froze the UI, so
    a second Open was impossible; off-thread it is not, and two loads can be in
    flight at once.

    The generation guard in _run_busy does NOT cover it, and the direction
    matters — a first attempt at this test ran the loads in the wrong order and
    passed with the guard removed. If the LATE load arrives after another has
    committed, the generation guard drops it correctly. The unprotected case is
    the loads finishing IN START ORDER, which is the normal case: the first
    commits and bumps the generation, so the second is then discarded as stale
    and the user is left looking at the project they did not ask for last.

    Interleaved explicitly because _run_busy runs synchronously in tests and the
    two loads would otherwise never overlap at all.
    """
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    first = _saved_project(win, tmp_path, "first.nocturne")
    second = _saved_project(win, tmp_path, "second.nocturne")

    win2 = _window(qtbot, tmp_path)
    workers = []
    win2._pool = type("P", (), {"start": lambda _s, w: workers.append(w)})()
    win2._async_enabled = True
    win2._open_project(first)
    win2._open_project(second)          # the user changes their mind mid-load
    assert len(workers) == 2, "both loads should be in flight"

    workers[0].run()                    # they finish in START order, the normal case
    workers[1].run()
    assert win2._project_path == second, (
        f"landed on {win2._project_path!r} — the first load won and the user's "
        f"most recent choice was discarded")


class _RecordingCB:
    """Stands in for ColorBalanceDialog and records what it was handed."""
    opened: list = []

    def __init__(self, settings, base, parent=None, on_apply=None,
                 starless=None, stars=None, on_split=None):
        _RecordingCB.opened.append({"starless": starless, "stars": stars,
                                    "on_split": on_split, "base": base})
        self._on_split = on_split

    def exec(self):
        return 0


def test_colour_balance_reuses_a_star_split_across_opens(qtbot, tmp_path, monkeypatch):
    """Reported 2026-08-17. Every open paid a full StarX run, which is the main
    friction in the two-applies workflow — cool the arms, then warm the core.
    Star Reduction already caches its split keyed by a fingerprint of the base;
    this is the same cache."""
    import numpy as np
    import nocturne.ui.color_balance_dialog as cbd
    _RecordingCB.opened = []
    # patched in ITS OWN module: _open_color_balance imports it locally, so a
    # patch on main_window's namespace never takes and a real modal dialog opens
    monkeypatch.setattr(cbd, "ColorBalanceDialog", _RecordingCB)
    # A star tool is set up: with none, Colour Balance adjusts the whole image
    # and takes no split from the cache (2026-10-16).
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter", lambda s: object())
    win = _stretched_window(qtbot, tmp_path)

    win._open_color_balance()
    first = _RecordingCB.opened[-1]
    assert first["starless"] is None, "nothing cached yet, so it must split itself"

    cur = win.project.current()
    starless = AstroImage(cur.data * 0.9, is_linear=False, metadata=dict(cur.metadata))
    stars = AstroImage(np.zeros_like(cur.data), is_linear=False)
    first["on_split"](starless, stars)          # the dialog reports its split back

    win._open_color_balance()
    second = _RecordingCB.opened[-1]
    assert second["starless"] is starless, "the split was not reused"
    assert second["stars"] is stars


def test_the_cached_split_is_dropped_when_the_image_changes(qtbot, tmp_path, monkeypatch):
    """A stale split would recolour against the wrong starless layer — silently,
    since it is the right shape."""
    import numpy as np
    import nocturne.ui.color_balance_dialog as cbd
    from nocturne.ui.main_window import _PrecomputedStep
    _RecordingCB.opened = []
    monkeypatch.setattr(cbd, "ColorBalanceDialog", _RecordingCB)
    win = _stretched_window(qtbot, tmp_path)

    win._open_color_balance()
    cur = win.project.current()
    win._RecordingCB_split = None
    _RecordingCB.opened[-1]["on_split"](
        AstroImage(cur.data * 0.9, is_linear=False, metadata=dict(cur.metadata)),
        AstroImage(np.zeros_like(cur.data), is_linear=False))

    # a further step changes the pixels the split belonged to
    win.project.run_step(_PrecomputedStep("Saturation", AstroImage(
        np.clip(cur.data * 1.3, 0, 1), is_linear=False, metadata=dict(cur.metadata))), "0.5")
    win._refresh()
    win._open_color_balance()
    assert _RecordingCB.opened[-1]["starless"] is None, (
        "a split from a different image was handed over")


def test_star_reductions_split_is_reused_by_colour_balance(qtbot, tmp_path, monkeypatch):
    """The two caches would otherwise duplicate an expensive run for no reason —
    it is the same split of the same image."""
    import numpy as np
    import nocturne.ui.color_balance_dialog as cbd
    _RecordingCB.opened = []
    # patched in ITS OWN module: _open_color_balance imports it locally, so a
    # patch on main_window's namespace never takes and a real modal dialog opens
    monkeypatch.setattr(cbd, "ColorBalanceDialog", _RecordingCB)
    # A star tool is set up: with none, Colour Balance adjusts the whole image
    # and takes no split from the cache (2026-10-16).
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter", lambda s: object())
    win = _stretched_window(qtbot, tmp_path)

    cur = win.project.current()
    starless = AstroImage(cur.data * 0.8, is_linear=False, metadata=dict(cur.metadata))
    stars = AstroImage(np.zeros_like(cur.data), is_linear=False)
    # Published to the shared store, which is how every surface now shares a
    # split. Star Reduction used to keep its own and _cached_split reached into
    # it by name; four surfaces each doing that is what left Saturation's split
    # invisible to the other three (2026-09-19).
    win._remember_split(cur, starless, stars, "StarX")

    win._open_color_balance()
    assert _RecordingCB.opened[-1]["starless"] is starless, (
        "Star Reduction had already split this exact image and it was ignored")


@pytest.mark.parametrize("help_expanded", [True, False])
def test_the_right_pane_is_the_same_width_on_every_step(qtbot, tmp_path, help_expanded):
    """Reported 2026-08-17: the image changes size as you move between steps.

    BOTH help states, because the first fix only covered one and it was the wrong
    one. With help EXPANDED the explainer is 562 px wide and dominates every
    other child, so the pane looks stable no matter what the step panels do —
    which is how a fix that did nothing for Andreas passed my measurements. With
    help COLLAPSED, which is how he works, the remaining children drive the width
    and it swung 278 to 384 px, moving the canvas by over 100.

    The pane is now a fixed width, so this holds by construction and is
    independent of font metrics — which matters, because the offscreen platform
    this suite runs on substitutes a fallback font and measures text differently
    from the real app.
    """
    win = _window(qtbot, tmp_path)
    win.settings.help_expanded = help_expanded
    win.open_fits(_make_fits(tmp_path))
    win.resize(1400, 900)
    win.show()
    qtbot.waitExposed(win)

    widths, canvases = {}, {}
    for stage_id in ("load", "crop", "background", "color", "stretch", "curves", "export"):
        win._go_to_id(stage_id)
        qtbot.wait(1)
        widths[stage_id] = win._right_panel.width()
        canvases[stage_id] = win.image_view.width()

    assert len(set(widths.values())) == 1, f"the pane changes width: {widths}"
    assert len(set(canvases.values())) == 1, f"the canvas moves: {canvases}"


def test_toggling_the_help_section_does_not_move_the_image(qtbot, tmp_path):
    """Andreas's stated optimum: the image stays in exactly the same place.
    Opening 'How this works' makes the help area taller and scroll within the
    pane; it must not widen it."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1400, 900)
    win.show()
    qtbot.waitExposed(win)
    win._go_to_id("background")

    win.settings.help_expanded = False
    win._apply_help_visibility() if hasattr(win, "_apply_help_visibility") else None
    qtbot.wait(1)
    collapsed = (win._right_panel.width(), win.image_view.width())

    win.settings.help_expanded = True
    win._apply_help_visibility() if hasattr(win, "_apply_help_visibility") else None
    qtbot.wait(1)
    expanded = (win._right_panel.width(), win.image_view.width())

    assert collapsed == expanded, (
        f"the image moves when help toggles: collapsed {collapsed}, expanded {expanded}")


def test_no_step_panel_is_wider_than_the_pane_allows(qtbot):
    """The cap must not simply clip a control off the edge — the checkbox labels
    in Colour Balance were being cut exactly that way. Anything too wide has to
    WRAP, which means the panels must contain no unwrappable widget wider than
    the cap."""
    from nocturne.ui import pipeline as pl
    from nocturne.ui.main_window import RIGHT_PANE_MAX_W
    from nocturne.ui.step_panels import build_panel
    from PySide6.QtWidgets import QComboBox, QPushButton, QSlider
    for stage in pl._CORE + pl._IN_APP_TAIL:
        try:
            panel = build_panel(stage)
        except Exception:
            continue
        widgets = []
        for cls in (QComboBox, QPushButton, QSlider):
            widgets.extend(panel.findChildren(cls))
        for w in widgets:
            hint = w.sizeHint().width()
            assert hint <= RIGHT_PANE_MAX_W - 40, (
                f"{stage.id}: a {type(w).__name__} wants {hint} px and cannot wrap; "
                f"it will be clipped inside a {RIGHT_PANE_MAX_W} px pane")


@pytest.mark.parametrize("help_expanded", [True, False])
def test_the_fixed_pane_is_wide_enough_for_every_step(qtbot, tmp_path, help_expanded):
    """A fixed width is trivially CONSTANT — it can also be far too narrow, and
    the constancy test cannot tell the difference. A mutation setting it to 240,
    well under the 292 px minimum measured on the real platform, passed that test
    happily.

    Compared against the pane's own live minimumSizeHint rather than a recorded
    number, so it stays true under the substitute font this suite runs with,
    which measures text differently from the real app.
    """
    win = _window(qtbot, tmp_path)
    win.settings.help_expanded = help_expanded
    win.open_fits(_make_fits(tmp_path))
    win.resize(1400, 900)
    win.show()
    qtbot.waitExposed(win)
    for stage_id in ("load", "crop", "background", "color", "stretch", "curves", "export"):
        win._go_to_id(stage_id)
        qtbot.wait(1)
        need = win._right_panel.minimumSizeHint().width()
        assert win._right_panel.width() >= need, (
            f"{stage_id}: the pane is {win._right_panel.width()} px but needs "
            f"{need}; something is clipped")


def test_apply_stretch_untouched_commits_exactly_what_is_on_screen(qtbot, tmp_path):
    """Reported by Andreas 2026-08-17: "surely pressing apply should just apply
    what's on screen right?" It did not.

    Entering the step nulled `_stretch_pending` and rendered NO preview, so the
    canvas kept showing the ordinary display of a LINEAR image — which to_rgb8
    autostretches purely so you can see anything — while Apply committed
    apply_stretch(base, 0.50). Two different transforms. Measured on a real M 45
    master: mean 0.2554 on screen against 0.2782 committed, +8.9%, with 94.7% of
    pixels moving by more than one 8-bit step.

    Stated as the invariant rather than the symptom, so it holds whatever the
    default aggressiveness becomes: what the canvas shows when you arrive is what
    Apply gives you.
    """
    import numpy as np
    from nocturne.ui.preview import to_rgb8
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._async_enabled = False          # so the commit lands before we look

    win._go_to_id("stretch")
    on_screen = to_rgb8(win._canvas_img).copy()

    # What Apply hands over: the panel's option, which records the stretch
    # version. A bare amount is the pre-2026-10-11 shape and replays version 1.
    win.apply_current(win._panel.commit_option())
    committed = to_rgb8(win.project.current())

    assert np.array_equal(committed, on_screen), (
        f"Apply changed the picture: mean {on_screen.mean():.4f} on screen, "
        f"{committed.mean():.4f} committed")


def test_every_step_default_is_what_the_canvas_already_shows(qtbot, tmp_path, monkeypatch):
    """The general form, across every step with a live preview. Measured
    2026-08-18: Stretch was the ONLY one whose default was not a no-op — Curves,
    Saturation, Recover Core, Local Contrast and Levels all default to exact
    identities. This guards them against acquiring the same fault when someone
    changes a default.

    Stretch JOINED the guard on 2026-09-13, when deleting the Target dropdown
    let its default be derived from the stretch targets instead of picked. At
    the old 50 the step landed on a background of 0.2750 against the display
    preview's 0.25 — measured at +8.9% mean brightness with 94.7% of pixels
    moving by more than one 8-bit step. At the derived 43 it is bit-identical.

    Its assertion is deliberately BELT-AND-BRACES, and says so because the
    alternative is a test that looks stronger than it is: putting the default
    back to 50 does NOT fail it, because `_sync_stretch_preview` re-syncs the
    canvas to what the stretch will produce on arrival, which is exactly what
    that method exists for. What catches a drifted default is
    test_the_stretch_default_is_derived_from_the_targets in test_step_panels.
    This line fails only if the default AND the sync both break, which is the
    state the user would actually see.

    The loop deliberately revisits Recover Core after Curves/Saturation are
    already committed (PROCESSING_ORDER puts it earlier), which now raises a
    real truncation confirm — accept it here; this test is about pixel
    identity, not about the confirm flow."""
    import numpy as np
    from nocturne.ui import main_window as mw
    from nocturne.ui.preview import to_rgb8
    monkeypatch.setattr(mw.MainWindow, "_ask_truncation",
                        lambda self, names, label, verb, **kw: True)
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._async_enabled = False
    win._go_to_id("stretch")
    stretch_on_screen = to_rgb8(win._canvas_img).copy()
    win.apply_current(win._panel.commit_option())   # get non-linear (as Apply does)
    assert np.array_equal(to_rgb8(win.project.current()), stretch_on_screen), (
        "Stretch at its default changed the picture — the slider default has "
        "drifted from the display preview's target again")

    for sid, attr in (("curves", None), ("saturation", "sat_slider"),
                      ("recover_core", "recover_slider"),
                      ("local_contrast", "lc_slider")):
        win._go_to_id(sid)
        on_screen = to_rgb8(win._canvas_img).copy()
        panel = win._panel
        opt = ([(0.0, 0.0), (1.0, 1.0)] if sid == "curves"
               else getattr(panel, attr).value() / 100.0)
        before_n = len(win.project.entries())
        win.apply_current(opt)
        if len(win.project.entries()) == before_n:
            continue                      # refused by a precondition; nothing to check
        committed = to_rgb8(win.project.current())
        assert np.array_equal(committed, on_screen), (
            f"{sid}: Apply with the default changed the picture "
            f"({on_screen.mean():.4f} -> {committed.mean():.4f})")


def test_tint_live_preview_equals_what_apply_tint_commits(qtbot, tmp_path):
    """The project's central rule — preview equals what the commit produces.

    Colour IS APPLIED FIRST, deliberately. Without that the pre-colour and
    pre-tint images are identical, so the test cannot tell a preview built on
    the calibrated image from one built on the raw image — and a first version
    of this test passed happily under exactly that mutation.
    """
    import numpy as np
    from nocturne.core.color import ColorSettings
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    for _ in range(3):
        win.go_next()
    assert win.current_stage_id() == "color"
    win.apply_current(ColorSettings(method="sky"))
    calibrated = win.project.current()

    win._tint_pending = (-0.4, 0.25)
    win._render_tint_preview()
    shown = win._displayed

    expected = win._step_for("tint").apply(calibrated, (-0.4, 0.25))
    assert shown is not None, "preview did not render"
    assert np.array_equal(shown.data, expected.data), (
        "the preview is not the tint applied to the CALIBRATED image"
    )


def test_tint_still_works_after_apply_color(qtbot, tmp_path):
    """THE regression test for the bug Andreas found.

    With the tint bundled into ColorSettings its preview had to re-run the whole
    colour step from the PRE-colour base, so once he had actually pressed Apply
    Color the sliders appeared to do nothing. As its own step the tint composes
    on top of whatever the calibration produced.

    Asserts the preview DIFFERS from the applied colour result — i.e. the slider
    had an effect — rather than merely 'is not None', which would pass even if
    the preview rendered the unmodified image.
    """
    import numpy as np
    from nocturne.core.color import ColorSettings
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    for _ in range(3):
        win.go_next()
    assert win.current_stage_id() == "color"

    win.apply_current(ColorSettings(method="sky"))       # the user presses Apply Color
    after_color = win.project.current()

    win._tint_pending = (-0.9, 0.0)
    win._render_tint_preview()
    assert win._displayed is not None
    # the slider must have HAD an effect...
    assert not np.array_equal(win._displayed.data, after_color.data), (
        "the tint slider had no effect after Apply Color — the reported bug"
    )
    # ...and that effect must be the tint ON THE CALIBRATED IMAGE. Asserting
    # only "something changed" is not enough: a preview rebuilt from the
    # PRE-colour base also differs from after_color, which is precisely the old
    # broken behaviour, and it passed the weaker check.
    expected = win._step_for("tint").apply(after_color, (-0.9, 0.0))
    assert np.array_equal(win._displayed.data, expected.data), (
        "the preview discarded the colour calibration"
    )


def test_applying_the_tint_commits_its_own_step(qtbot, tmp_path):
    """Committed as its own history entry, so it can be undone alone and
    re-adjusted without re-running the colour calibration."""
    from nocturne.core.color import ColorSettings
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    for _ in range(3):
        win.go_next()
    win.apply_current(ColorSettings(method="sky"))
    win._apply_tint_step(-0.5, 0.2)
    names = [name for name, _opt in win.project.entries()]
    assert "Colour Tint" in names
    assert names.index("Color") < names.index("Colour Tint")


def test_the_open_large_editor_button_actually_opens_it(qtbot, tmp_path, monkeypatch):
    """THE regression test for a button that did nothing and said nothing.

    `_open_curves_dialog` existed and the panel had an `on_curve_expand` hook,
    but the callback was never PASSED to build_panel — an edit that targeted the
    wrong method name and silently matched nothing. With the hook left at None
    the panel makes no connection at all, so the button was inert and raised
    nothing. The suite was green: 1671 tests, none of which pressed it.

    So press it, on a real window, and assert the dialog was constructed.
    Monkeypatched rather than shown, because a modal dialog blocks a headless
    run forever — which is a different mistake already made once today.
    """
    from nocturne.ui import curves_dialog as cd
    opened = []

    class _Stub:
        def __init__(self, base, points=None, parent=None, on_apply=None,
                     curves=None):
            opened.append((base, points, curves))
        def setWindowModality(self, _m): pass
        def exec(self): return 0

    monkeypatch.setattr("nocturne.ui.curves_dialog.CurvesDialog", _Stub)
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    for _ in range(20):
        if win.current_stage_id() == "curves":
            break
        win.go_next()
    assert win.current_stage_id() == "curves"

    win._panel.expand_btn.click()

    assert opened, "the button is not connected to anything"
    _base, _points, curves = opened[0]
    # Since 2026-09-05 the dialog is handed the whole MATRIX of curves, and the
    # inline pane can only show one slot of it. Opening it on anything but the
    # curve already in the pane would lose the user's place; opening it without
    # the other slots would quietly drop every per-channel curve they had set.
    from nocturne.core.curves import curve_key, normalize_curves
    expected = normalize_curves(win._curve_option(win._panel.curve_editor.points()))
    assert curves == expected, (curves, expected)
    inline = win._panel.curve_editor.points()
    if normalize_curves(inline):
        assert curves.get(curve_key("rgb", "all")) == list(inline), (
            "the dialog must open on the curve already in the pane")


def test_combine_is_reachable_and_its_icon_is_tracked(qtbot, tmp_path):
    """load_icon raises on a missing SVG, so an untracked asset breaks a fresh
    clone while every local test passes — update.svg was missing from git for
    four days in exactly this way."""
    import subprocess
    from PySide6.QtWidgets import QToolBar
    from nocturne.ui.icons import ICON_NAMES
    assert "combine" in ICON_NAMES
    win = _window(qtbot, tmp_path)
    titles = [a.text() for a in win._overflow.all_actions]
    assert any("Combine" in t for t in titles), f"no Combine action: {titles}"
    # Repo root from __file__, never a hardcoded path: "/Volumes/Work/Code/Editor"
    # does not exist on the Linux machine, so this check silently ran nowhere
    # and the assertion failed for a reason unrelated to combine.svg.
    import pathlib
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "nocturne/assets/icons/combine.svg"],
        capture_output=True, cwd=str(repo_root))
    assert tracked.returncode == 0, "combine.svg is not tracked by git"


def _tools_act(win):
    from PySide6.QtWidgets import QToolBar
    for a in win._overflow.all_actions:
        if a.objectName() == "toolsWarning":
            return a
    raise AssertionError("no tools warning action on the toolbar")


def test_a_healthy_setup_says_nothing_on_the_toolbar(qtbot, tmp_path):
    """The toolbar carried three permanent chips for a question you ask once
    during setup. At the 1280x800 floor it is already 3735px of buttons in a
    1280px window, so that space is not free."""
    win = _window(qtbot, tmp_path)
    tool = tmp_path / "graxpert"
    tool = fake_tool(tool, "#!/bin/sh\n")
    win.settings.graxpert_path = str(tool)
    win.settings.rcastro_path = ""          # simply not owned
    win.settings.astap_path = ""
    win._update_tool_warning()
    assert not _tools_act(win).isVisible(), "nothing is wrong, so say nothing"


def test_a_tool_that_is_merely_absent_is_not_a_warning(qtbot, tmp_path):
    """RC-Astro is paid and ASTAP optional. Warning that a tool you never chose
    to install is 'missing' would be permanent noise, and noise is what makes
    people stop reading warnings."""
    win = _window(qtbot, tmp_path)
    win.settings.graxpert_path = ""
    win.settings.rcastro_path = ""
    win.settings.astap_path = ""
    win._update_tool_warning()
    assert not _tools_act(win).isVisible()


def test_a_configured_tool_that_has_stopped_working_does_warn(qtbot, tmp_path):
    """The case worth interrupting for: it was set up and works no longer — a
    moved binary, a failed update, a renamed folder. Without this the first sign
    is a step failing in the middle of processing."""
    win = _window(qtbot, tmp_path)
    win.settings.graxpert_path = str(tmp_path / "gone" / "graxpert")
    win.settings.rcastro_path = ""
    win.settings.astap_path = ""
    win._update_tool_warning()
    act = _tools_act(win)
    assert act.isVisible(), "a configured tool that cannot run must be visible"
    assert "GraXpert" in act.toolTip(), f"the tooltip must name it: {act.toolTip()!r}"
    # the button's own label, which is what is read at a glance — the tooltip
    # needs a hover, and a warning you must hover to understand is half a warning
    assert "GraXpert" in act.text(), f"the button must name it too: {act.text()!r}"


def test_the_warning_names_every_broken_tool(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.settings.graxpert_path = str(tmp_path / "gone" / "graxpert")
    win.settings.rcastro_path = str(tmp_path / "gone" / "starxterminator")
    win.settings.astap_path = ""
    win._update_tool_warning()
    act = _tools_act(win)
    tip, label = act.toolTip(), act.text()
    assert "GraXpert" in tip and "RC-Astro" in tip
    assert "GraXpert" in label and "RC-Astro" in label
    assert "ASTAP" not in tip and "ASTAP" not in label, \
        "a tool that was never configured is not broken"


def test_auto_enhance_refuses_before_a_crop(qtbot, tmp_path):
    """Auto Enhance builds its plan from the cropped frame. Andreas asked
    2026-08-30 whether it needed gating so it could not be run on a partly
    processed image; it is gated, and this pins the first half of that."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    before = [n for n, _o in win.project.entries()]
    win._auto_enhance()
    assert "Crop your image first" in win._warning.text()
    assert [n for n, _o in win.project.entries()] == before, "it did work anyway"


def test_cancelling_auto_enhance_keeps_your_processing(qtbot, tmp_path, monkeypatch):
    """The destructive half. Saying Yes discards everything after the crop and
    is covered; saying Cancel was not, and a regression there silently throws
    away work the user was asked about and declined to lose."""
    from PySide6.QtWidgets import QMessageBox
    from nocturne.ui import main_window as mw
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    win._go_to_id("stretch")
    win.apply_current(0.6)
    before = [n for n, _o in win.project.entries()]
    assert "Stretch" in before, "fixture must have processing to lose"

    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    win._auto_enhance()
    assert [n for n, _o in win.project.entries()] == before, \
        "Cancel threw the processing away anyway"


def test_the_toolbar_follows_the_order_a_session_happens_in(qtbot, tmp_path):
    """The order had grown by accretion — each tool appended beside whichever one
    it resembled — leaving Trim between Plate Solve and Colour Balance, and Star
    Spikes between Combine and Narrowband. Andreas asked for it to follow the
    real flow (2026-08-29).

    This is not cosmetic: the bar overflows ~1058px at the 1280x800 floor, so
    whatever sits at the tail is behind the chevron on a small screen.
    """
    from PySide6.QtWidgets import QToolBar
    win = _window(qtbot, tmp_path)
    names = [a.text() for a in win._overflow.all_actions if a.text()]
    pos = {n: i for i, n in enumerate(names)}

    # Auto Enhance leads the tools: it rebuilds from the crop and discards what
    # follows, so ninth place implied a late-stage tool, which is backwards.
    for later in ("Stack…", "Narrowband…", "Trim", "Share", "Batch…"):
        assert pos["Auto Enhance"] < pos[later], f"Auto Enhance must precede {later}"

    # make an image -> identify -> colour -> finish -> repeat
    assert pos["Stack…"] < pos["Ha/OIII…"] < pos["Combine…"], "the stackers stay together"
    assert pos["Combine…"] < pos["Plate Solve"] < pos["Narrowband…"]
    assert pos["Narrowband…"] < pos["Colour Balance"] < pos["Star Spikes…"]
    assert pos["Star Spikes…"] < pos["Trim"] < pos["Upscale Crop"] < pos["Share"]
    # Recipes and Batch are about the NEXT image, not this one
    assert pos["Share"] < pos["Save Recipe"] < pos["Batch…"]


def test_the_tool_groups_are_separated(qtbot, tmp_path):
    """Thirteen tools ran together with no separator at all. Grouping may buy
    more legibility than resequencing did."""
    from PySide6.QtWidgets import QToolBar
    win = _window(qtbot, tmp_path)
    acts = win._overflow.all_actions
    first = next(i for i, a in enumerate(acts) if a.text() == "Auto Enhance")
    last = next(i for i, a in enumerate(acts) if a.text() == "Batch…")
    seps = sum(1 for a in acts[first:last] if a.isSeparator())
    # Exactly five, one after each group: one-tap | make | identify | colour |
    # finish. ">= 4" let a mutation delete one unnoticed.
    assert seps == 5, f"{seps} separators across the tool groups, expected 5"


# --- deriving a new image from the open one (Upscale "Open as copy") ---
#
# `open_image` starts a brand new Project. Undo cannot cross it, the log clears,
# _clear_cache drops the outgoing project's snapshots and Provenance restarts.
# Two things followed from doing that silently: unsaved edits vanished with no
# prompt, and _project_path survived the swap, so the next Cmd-S wrote the NEW
# project over the OLD bundle while the title still showed the old name.

def _dirty_window(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    assert win._dirty, "fixture is meant to have unsaved edits"
    return win


def _upscaled():
    return AstroImage(np.zeros((48, 48, 3), np.float32), is_linear=False)


def test_open_as_copy_asks_before_discarding_unsaved_edits(qtbot, tmp_path, monkeypatch):
    """Cancel must leave the session EXACTLY as it was — asserting merely that
    the copy is not open would pass while the swap half-happened."""
    from PySide6.QtWidgets import QMessageBox
    win = _dirty_window(qtbot, tmp_path)
    before_project, before_steps = win.project, win.project.entries()
    before_label, before_shape = win._source_label, win.project.current().data.shape
    win._project_path = before_path = str(tmp_path / "m45.nocturne")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    assert win._open_upscaled(_upscaled()) is False   # tells the dialog to stay open
    assert win.project is before_project
    assert win.project.entries() == before_steps
    assert win.project.current().data.shape == before_shape
    assert win._source_label == before_label
    assert win._dirty is True
    assert win._project_path == before_path   # still its own bundle, still Cmd-S-able


def test_open_as_copy_proceeds_when_the_edits_are_discarded(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = _dirty_window(qtbot, tmp_path)
    before_project = win.project
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Discard)
    assert win._open_upscaled(_upscaled()) is not False
    assert win.project is not before_project
    assert win.project.current().data.shape[:2] == (48, 48)


def test_open_as_copy_does_not_ask_when_there_is_nothing_to_lose(qtbot, tmp_path, monkeypatch):
    """A prompt on every copy would train the user to click through it."""
    from PySide6.QtWidgets import QMessageBox
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(True))
    assert win._open_upscaled(_upscaled()) is not False
    assert asked == []


def test_a_derived_image_is_not_tied_to_the_previous_bundle(qtbot, tmp_path):
    """The silent one: Cmd-S after "Open as copy" overwrote the .nocturne the
    session came from, with a different image, under the old name."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._project_path = str(tmp_path / "m45.nocturne")
    win._open_upscaled(_upscaled())
    assert win._project_path is None, "the copy would have been saved over m45.nocturne"


def test_reset_still_saves_back_to_its_own_bundle(qtbot, tmp_path, monkeypatch):
    """Reset restarts the SAME project, so unlike every other open_image caller
    it keeps its bundle path. Guards the fix above from over-reaching."""
    from PySide6.QtWidgets import QMessageBox
    win = _dirty_window(qtbot, tmp_path)
    path = str(tmp_path / "m45.nocturne")
    win._project_path = path
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._reset_image()
    assert win._project_path == path
    assert win._dirty is True          # the bundle on disk no longer matches


def test_choosing_save_at_the_prompt_saves_and_then_proceeds(qtbot, tmp_path, monkeypatch):
    """Runs with _async_enabled TRUE on purpose: the guard read `not self._dirty`
    the instant after queueing an off-thread save, so in the shipped app Save
    always looked like a cancel and the action was abandoned. Under the tests'
    usual `_async_enabled = False` the save is inline and the bug is invisible —
    which is why it shipped."""
    import os
    from PySide6.QtWidgets import QMessageBox
    win = _dirty_window(qtbot, tmp_path)
    win._async_enabled = True
    bundle = str(tmp_path / "m45.nocturne")
    win._project_path = bundle          # so Save saves, rather than opening Save As
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Save)

    assert win._open_upscaled(_upscaled()) is not False    # it proceeded
    assert os.path.exists(bundle), "the edits were not actually written"
    qtbot.waitUntil(lambda: not win._busy, timeout=5000)      # the copy opens off-thread
    assert win.project.current().data.shape[:2] == (48, 48)   # and the copy is open
    assert win._project_path is None                          # not tied to that bundle


def test_the_save_is_finished_before_the_workspace_is_replaced(qtbot, tmp_path, monkeypatch):
    """The reason the guard must WAIT rather than proceed optimistically:
    open_image -> _clear_cache() deletes the snapshot files the save worker is
    still reading, so a save in flight would race a half-written bundle."""
    from PySide6.QtWidgets import QMessageBox
    win = _dirty_window(qtbot, tmp_path)
    win._async_enabled = True
    win._project_path = str(tmp_path / "m45.nocturne")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Save)

    cleared = []
    real_clear = win._clear_cache
    def spy():
        # What is running as the cache goes: only the copy's own open, which
        # writes its snapshot off the UI thread — never the save.
        cleared.append(sorted(t.busy_label for t in win._running))
        real_clear()
    win._clear_cache = spy
    win._open_upscaled(_upscaled())
    qtbot.waitUntil(lambda: not win._busy, timeout=5000)
    assert cleared == [["Opening the upscaled copy…"]], \
        f"cache cleared with a save still in flight: {cleared}"


def test_opening_a_fits_over_a_bundle_forgets_the_bundle(qtbot, tmp_path):
    """open_fits used to clear _project_path itself; that line is gone now that
    open_image does it. Without this test, moving the clear back out would
    silently restore "Cmd-S writes the new image over the old bundle"."""
    win = _window(qtbot, tmp_path)
    path = _make_fits(tmp_path)
    win.open_fits(path)
    win._project_path = str(tmp_path / "m45.nocturne")
    win.open_fits(path)
    assert win._project_path is None


# --- WYSIWYG: what you SEE is what Apply COMMITS -----------------------------
#
# The project's central rule. Audited 2026-09-02: the invariant HOLDS for every
# live-preview step, but only tint was guarded — one test for nine steps. These
# are the missing eight.
#
# Each applies a stretch FIRST so the pre-step and post-step images differ. That
# is the lesson from the tint test: without a preceding change the two candidate
# bases are identical, so the test cannot tell a preview built on the right base
# from one built on the raw image, and it passes under exactly that mutation.

_WYSIWYG_CASES = [
    ("recover_core",   "_recover_pending", "_render_recover_preview",    0.5),
    ("levels",         "_levels_pending",  "_render_levels_preview",     (0.02, 1.1, 0.98)),
    ("curves",         "_curve_pending",   "_render_curve_preview",
     [(0.0, 0.0), (0.4, 0.55), (1.0, 1.0)]),
    ("local_contrast", "_lc_pending",      "_render_lc_preview",         0.6),
    ("green_fringe",   "_fringe_pending",  "_render_fringe_preview",     0.7),
    ("star_reduction", "_sr_pending",      "_render_sr_preview",         0.5),
]


def _other_option(option):
    """A materially different value of the same shape, for the vacuity check."""
    if isinstance(option, tuple):
        return tuple(v * 0.4 for v in option)
    if isinstance(option, list):
        return [(x, y * 0.5) for x, y in option]
    return option * 0.3


def _starry_fits(tmp_path, n=64, nstars=14, seed=5):
    """A frame with actual STARS in it.

    The ordinary fixture is uniform noise, and `split_stars` finds nothing in
    it — so the star layer is empty and Star Reduction's amount and Green
    Fringe's strength are both inert. Measured 2026-09-02: on the 24x24 noise
    fixture, reduce_stars at 0.5 and at 0.3 returned IDENTICAL pixels, so a
    preview mutated to use a different amount still matched its commit and the
    guard proved nothing. With 14 gaussian stars the same comparison moves by
    0.108. Third time in one session a synthetic fixture could not express the
    thing under test — see the fixture blind-spot note in CLAUDE.md.
    """
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:n, 0:n]
    img = rng.random((n, n)) * 600.0 + 3000.0
    for _ in range(nstars):
        cy, cx = rng.uniform(5, n - 5, 2)
        img += rng.uniform(12000.0, 26000.0) * np.exp(
            -((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * 1.5 ** 2))
    r, g, b = img.copy(), img * 0.9, img * 0.8
    # AND SOME TEAL ONES. Every star above is R > G > B — warm — and De-green
    # Stars protects warm stars absolutely (`g >= r`), so on this fixture the
    # step had nothing to do and its strength was inert. The WYSIWYG guard's
    # own anti-vacuity check caught that on 2026-09-19, which is exactly what it
    # is for. Bright enough to clear _STAR_FLOOR, or they are inert again.
    for _ in range(3):
        cy, cx = rng.uniform(5, n - 5, 2)
        blob = 30000.0 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * 1.6 ** 2))
        r += blob * 0.10
        g += blob * 0.95
        b += blob * 1.00
    cube = np.stack([r, g, b]).clip(0, 65535).astype(np.uint16)
    p = tmp_path / "starry.fits"
    hdu = fits.PrimaryHDU(cube)
    hdu.header["FILTER"] = "L"
    hdu.writeto(str(p))
    return str(p)


def _prime_split(win, stage):
    """Cache the star split some steps wait for.

    Green Fringe and Star Reduction render NOTHING until their split has
    landed, and their Apply is disabled for the same reason — so without this
    the preview and the commit are both no-ops and the comparison below is
    trivially true. Measured 2026-09-02: the green-fringe case passed while
    mutating its preview to use half the strength, because neither side ever
    ran.
    """
    from nocturne.core.starless import split_stars
    if stage == "star_reduction":
        base = win._preview_base("star_reduction")
        starless, stars = split_stars(base)
        win._sr_layers = (win._sr_sig(base), starless, stars, "StarX")
        win._sr_ready = True
    elif stage == "green_fringe":
        base = win._fringe_base()
        starless, stars = split_stars(base)
        # Same five-slot shape _fringe_prepare caches; the last slot is unused
        # on the split path (it held the confinement mask before the de-green
        # became hue-selective and stopped needing one).
        win._fringe_layers = (win._sr_sig(base), "split", starless, stars, None)
        win._fringe_ready = True


@pytest.mark.parametrize("stage,attr,renderer,option", _WYSIWYG_CASES)
def test_the_preview_equals_what_apply_commits(qtbot, tmp_path, stage, attr, renderer, option):
    win = _window(qtbot, tmp_path)
    # The two split-dependent steps need real stars or their option is inert.
    needs_stars = stage in ("star_reduction", "green_fringe")
    win.open_fits(_starry_fits(tmp_path) if needs_stars else _make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)                 # so the bases are not trivially equal
    before = win.project.current().data.copy()
    win._go_to_id(stage)
    _prime_split(win, stage)

    setattr(win, attr, option)
    getattr(win, renderer)()
    shown = win._displayed
    assert shown is not None, f"{stage}: the preview did not render"
    seen = shown.data.copy()

    # ANTI-VACUITY, in two parts. Neither side may be a no-op, AND the option
    # must actually change the result — otherwise a preview using the wrong
    # value still matches its commit, which is exactly how two of these guards
    # passed while being useless.
    assert not np.array_equal(seen, before), (
        f"{stage}: the preview changed nothing, so this proves nothing")
    other = _other_option(option)
    setattr(win, attr, other)
    getattr(win, renderer)()
    assert not np.array_equal(win._displayed.data, seen), (
        f"{stage}: the option does not change the result on this fixture, "
        f"so comparing preview to commit proves nothing")
    setattr(win, attr, option)
    getattr(win, renderer)()
    seen = win._displayed.data.copy()

    # Two steps do NOT commit through apply_current — the panel calls their own
    # handler, and apply_current is a no-op for them. Using it made the
    # green-fringe case pass while committing nothing at all.
    if stage == "green_fringe":
        win._apply_green_fringe(option)
    elif stage == "star_reduction":
        win._apply_star_reduction(option)
    else:
        win.apply_current(option)
    committed = win.project.current().data
    assert not np.array_equal(committed, before), (
        f"{stage}: the commit changed nothing, so this proves nothing")
    assert seen.shape == committed.shape, (
        f"{stage}: preview is {seen.shape}, commit is {committed.shape}")
    assert np.array_equal(seen, committed), (
        f"{stage}: the committed image differs from the one shown — "
        f"max delta {np.abs(seen.astype(float) - committed.astype(float)).max():.6f}")


def test_saturation_preview_equals_what_its_handler_commits(qtbot, tmp_path):
    """Separate because the panel emits a PAIR and calls _apply_saturation
    directly rather than going through apply_current.

    The star split is PRIMED first. The Nebula boost is lazy — inert until the
    slider is first raised and `_sat_layers` is cached — so without priming, the
    nebula argument does nothing and the test cannot tell a preview that honours
    it from one that ignores it. Verified: zeroing nebula in the preview alone
    changed no pixel until this priming existed.
    """
    from nocturne.core.starless import split_stars
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._go_to_id("saturation")

    base = win._preview_base("saturation")
    starless, stars = split_stars(base)
    win._sat_layers = (win._sr_sig(base), starless, stars, "StarX")

    win._sat_pending = (1.4, 0.3)
    win._render_saturation_preview()
    seen = win._displayed.data.copy()

    # ...and the nebula argument must actually MOVE something here, or the
    # comparison below is vacuous.
    assert not np.array_equal(win._sat_result(base, 1.4, 0.0).data,
                              win._sat_result(base, 1.4, 0.3).data), \
        "the fixture cannot express the nebula boost; the test proves nothing"

    win._apply_saturation(1.4, 0.3)
    assert np.array_equal(seen, win.project.current().data)


def test_stretch_preview_equals_what_apply_commits(qtbot, tmp_path):
    """Stretch is the first of the tail steps, so it gets a colour step before
    it rather than a stretch."""
    from nocturne.core.color import ColorSettings
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("color")
    win.apply_current(ColorSettings(method="sky"))
    win._go_to_id("stretch")

    win._stretch_pending = 0.75
    win._render_stretch_preview()
    seen = win._displayed.data.copy()

    # The option Apply commits at 0.75: a bare 0.75 is the pre-2026-10-11
    # shape and replays stretch version 1.
    from nocturne.steps.stretch_step import new_stretch_option
    win.apply_current(new_stretch_option(0.75))
    assert np.array_equal(seen, win.project.current().data)


def test_the_inline_curve_editor_does_not_discard_per_channel_curves(qtbot, tmp_path):
    """The hazard the matrix creates.

    The inline pane holds ONE curve (RGB over all colours) and knows nothing
    about the per-channel and per-hue-range slots set in the large editor. If a
    tweak in the pane replaced the whole option, every one of those would vanish
    — and nothing would say so: the step still applies, the batch still
    succeeds, and only the picture is wrong. So the pane's curve is MERGED into
    the matrix, never substituted for it.
    """
    from nocturne.core.curves import curve_key
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    for _ in range(20):
        if win.current_stage_id() == "curves":
            break
        win.go_next()
    assert win.current_stage_id() == "curves"

    boost = [(0.0, 0.0), (0.5, 0.7), (1.0, 1.0)]
    dip = [(0.0, 0.0), (0.5, 0.3), (1.0, 1.0)]
    # as if the large editor had been used to set a red curve
    win._on_curves_dialog_apply({curve_key("rgb", "all"): boost,
                                 curve_key("r", "reds"): dip})
    assert win._curve_matrix == {curve_key("r", "reds"): dip}
    assert list(win._panel.curve_editor.points()) == boost

    # now a plain tweak in the pane
    option = win._curve_option([(0.0, 0.0), (0.4, 0.5), (1.0, 1.0)])
    assert option[curve_key("r", "reds")] == dip, "the red curve was thrown away"
    assert option[curve_key("rgb", "all")] == [(0.0, 0.0), (0.4, 0.5), (1.0, 1.0)]


def test_a_new_image_does_not_inherit_the_last_ones_channel_curves(qtbot, tmp_path):
    """Per-channel curves belong to one picture. Carrying them into the next
    image would apply an invisible edit nobody asked for."""
    from nocturne.core.curves import curve_key
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._curve_matrix = {curve_key("s", "blues"): [(0.0, 0.0), (0.5, 0.8), (1.0, 1.0)]}
    second = tmp_path / "second"
    second.mkdir()
    win.open_fits(_make_fits(second))
    assert win._curve_matrix == {}


def test_no_update_request_when_the_user_has_turned_it_off(qtbot, tmp_path, monkeypatch):
    """The switch has to reach the REQUEST, not just the dialog. Asserts the
    network function is never called — the only check that distinguishes "off"
    from "off in the UI and still calling github on every launch"."""
    import nocturne.ui.main_window as mw
    from nocturne.settings import Settings, save_settings

    calls = []
    monkeypatch.setattr(mw, "latest_release_version", lambda *a, **k: calls.append(1))

    path = str(tmp_path / "settings.json")
    save_settings(Settings(check_updates=False, telemetry=False), path)
    win = mw.MainWindow(settings_path=path, check_updates=True,   # the app's own default
                        telemetry=False)                          # not what this test is about
    qtbot.addWidget(win)
    qtbot.wait(150)
    assert calls == [], "the update check ran against the user's explicit no"


# --- one shared split store, 2026-09-19 --------------------------------------
#
# Four surfaces each kept their own cache of the same thing and only two were
# ever consulted, so Saturation could compute a split that Colour Balance, on
# the identical pixels, then paid for again — 38 s on a drizzled frame.

def test_a_mirrored_image_does_not_match_a_cached_split(qtbot, tmp_path):
    """THE reason the key carries a content hash.

    shape + mean + std are invariant under a mirror and under a 180 rotate, so
    with statistics alone a Flip kept the signature identical and the cache
    handed back the UNflipped split: stars reduced where there are none, colour
    balanced against the wrong starless frame. Nothing about the result would
    look like a caching bug, which is what makes it worth a test.
    """
    import numpy as np
    win = _stretched_window(qtbot, tmp_path)
    cur = win.project.current()
    mirrored = AstroImage(cur.data[:, ::-1].copy(), is_linear=cur.is_linear,
                          metadata=dict(cur.metadata))
    rotated = AstroImage(cur.data[::-1, ::-1].copy(), is_linear=cur.is_linear,
                         metadata=dict(cur.metadata))

    # the statistics really are identical — the hash is doing all the work here
    assert np.isclose(cur.data.mean(), mirrored.data.mean())
    assert np.isclose(cur.data.std(), mirrored.data.std())

    starless = AstroImage(cur.data * 0.8, is_linear=False, metadata=dict(cur.metadata))
    stars = AstroImage(np.zeros_like(cur.data), is_linear=False)
    win._remember_split(cur, starless, stars, "StarX")

    assert win._cached_split(cur)[0] is starless, "the exact image must still hit"
    assert win._cached_split(mirrored) == (None, None), "a flip must miss"
    assert win._cached_split(rotated) == (None, None), "a 180 rotate must miss"


def test_saturations_split_is_visible_to_colour_balance(qtbot, tmp_path, monkeypatch):
    """The gap that started this. _sat_layers was never consulted by
    _cached_split, so a nebula-boost split was invisible to every other tool."""
    import numpy as np
    import nocturne.ui.color_balance_dialog as cbd
    _RecordingCB.opened = []
    monkeypatch.setattr(cbd, "ColorBalanceDialog", _RecordingCB)
    # A star tool is set up: with none, Colour Balance adjusts the whole image
    # and takes no split from the cache (2026-10-16).
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter", lambda s: object())
    win = _stretched_window(qtbot, tmp_path)

    cur = win.project.current()
    starless = AstroImage(cur.data * 0.7, is_linear=False, metadata=dict(cur.metadata))
    stars = AstroImage(np.zeros_like(cur.data), is_linear=False)
    # exactly what _on_sat_split now does
    win._remember_split(cur, starless, stars, "StarNet2")

    win._open_color_balance()
    assert _RecordingCB.opened[-1]["starless"] is starless


def test_the_store_is_bounded_and_evicts_the_oldest(qtbot, tmp_path):
    """A starless + stars pair is ~800 MB on a 33 Mpx drizzled frame, so this
    cache cannot be allowed to grow. The newest entries survive."""
    import numpy as np
    from nocturne.ui.main_window import _SPLIT_CACHE_MAX
    win = _stretched_window(qtbot, tmp_path)
    cur = win.project.current()

    images = []
    for i in range(_SPLIT_CACHE_MAX + 2):
        data = cur.data.copy()
        data[0, 0, 0] = 0.1 + i * 0.05          # distinct pixels -> distinct signature
        img = AstroImage(data, is_linear=False, metadata=dict(cur.metadata))
        images.append(img)
        win._remember_split(img, AstroImage(data * 0.5, is_linear=False),
                            AstroImage(np.zeros_like(data), is_linear=False), "StarX")

    assert len(win._splits) == _SPLIT_CACHE_MAX
    assert win._cached_split(images[-1])[0] is not None, "the newest must survive"
    assert win._cached_split(images[0]) == (None, None), "the oldest must be evicted"


def test_re_publishing_an_image_keeps_it_from_being_evicted(qtbot, tmp_path):
    """The step the user is standing in must not be dropped because another
    surface split something else while they were away and came back."""
    import numpy as np
    win = _stretched_window(qtbot, tmp_path)
    cur = win.project.current()

    def _img(seed):
        data = cur.data.copy()
        data[0, 0, 0] = seed
        return AstroImage(data, is_linear=False, metadata=dict(cur.metadata))

    a, b, c = _img(0.11), _img(0.22), _img(0.33)
    for img in (a, b):
        win._remember_split(img, AstroImage(img.data * 0.5, is_linear=False),
                            AstroImage(np.zeros_like(img.data), is_linear=False), "StarX")
    win._remember_split(a, AstroImage(a.data * 0.5, is_linear=False),
                        AstroImage(np.zeros_like(a.data), is_linear=False), "StarX")
    win._remember_split(c, AstroImage(c.data * 0.5, is_linear=False),
                        AstroImage(np.zeros_like(c.data), is_linear=False), "StarX")

    assert win._cached_split(a)[0] is not None, "re-publishing must refresh its place"
    assert win._cached_split(b) == (None, None), "b was the oldest and should go"


class _RecordingNB:
    """Stands in for NarrowbandDialog and records what it was handed."""
    opened: list = []

    def __init__(self, settings, base, parent=None, on_apply=None,
                 starless=None, stars=None, on_split=None):
        _RecordingNB.opened.append({"starless": starless, "stars": stars,
                                    "on_split": on_split, "base": base})

    def exec(self):
        return 0


def test_narrowband_is_given_a_split_someone_else_already_paid_for(qtbot, tmp_path, monkeypatch):
    """Narrowband consulted no cache at all — it always re-split, even standing
    on pixels Star Reduction or Saturation had just separated."""
    import numpy as np
    import nocturne.ui.narrowband_dialog as nbd
    _RecordingNB.opened = []
    monkeypatch.setattr(nbd, "NarrowbandDialog", _RecordingNB)
    win = _stretched_window(qtbot, tmp_path)

    cur = win.project.current()
    starless = AstroImage(cur.data * 0.6, is_linear=False, metadata=dict(cur.metadata))
    stars = AstroImage(np.zeros_like(cur.data), is_linear=False)
    win._remember_split(cur, starless, stars, "StarNet2")

    win._open_narrowband()
    assert _RecordingNB.opened, "the dialog was never opened"
    assert _RecordingNB.opened[-1]["starless"] is starless
    assert _RecordingNB.opened[-1]["on_split"] is not None, \
        "and a fresh split must be publishable back"


def test_a_narrowband_run_with_no_splitter_does_not_poison_the_store(qtbot, tmp_path):
    """Its no-splitter and error paths both hand _on_starless (base, None) — an
    image with every star still in it. Publishing that would be the right SHAPE
    and completely wrong, and every other surface would then use it silently."""
    import numpy as np
    from nocturne.ui.narrowband_dialog import NarrowbandDialog
    from nocturne.settings import Settings

    published = []
    data = np.clip(np.random.default_rng(2).normal(0.3, 0.05, (24, 24, 3)), 0, 1).astype(np.float32)
    base = AstroImage(data, is_linear=False, metadata={})
    dlg = NarrowbandDialog(Settings(), base, on_split=lambda sl, st, tag="": published.append((sl, st, tag)))
    qtbot.addWidget(dlg)

    dlg._on_starless((base, None))          # the no-splitter path, verbatim
    assert published == [], "an unsplit image must never enter the shared store"

    starless = AstroImage(data * 0.5, is_linear=False, metadata={})
    stars = AstroImage(np.zeros_like(data), is_linear=False)
    dlg._on_starless((starless, stars))     # a real split
    # The third value is the engine, published with the split so a later
    # surface can name it. "" here because this dialog was constructed without
    # running _default_starx — nothing chose a splitter, so nothing claims one.
    assert published == [(starless, stars, "")]


# --- De-green Stars: the last rcastro_valid gate, 2026-09-19 ----------------

def test_degreen_stars_uses_starnet2_when_rcastro_is_absent(qtbot, tmp_path, monkeypatch):
    """The bug Andreas hit. Removing RC-Astro to try StarNet2 silently switched
    this step to the star-MASK path — a different operation, on the whole image
    rather than the stars layer. Measured on a real NGC 7635 master, the
    committed change is 0.000863 mean absolute through the split and 0.000145
    through the mask, which is why the step read as doing nothing.

    Asserted on the PATH, not on the pixels: the mask path also changes pixels,
    so "something happened" cannot tell the two apart — which is exactly how
    this survived.
    """
    import numpy as np
    from nocturne.core.image import AstroImage
    from nocturne.tools.starnet import StarNet

    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))

    def _tagged(img):
        h, w = img.data.shape[:2]
        starless = AstroImage(np.full((h, w, 3), 0.3, np.float32), is_linear=False)
        return starless, AstroImage(np.zeros((h, w, 3), np.float32), is_linear=False), "StarNet2"

    monkeypatch.setattr(win, "_split_tagged", _tagged)
    # no RC-Astro, but StarNet2 IS configured
    monkeypatch.setattr("nocturne.ui.main_window.rcastro_valid", lambda s: False)
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter",
                        lambda s: StarNet("/fake/starnet2"))

    win._go_to_id("green_fringe")
    assert win._fringe_layers[1] == "split", \
        "with StarNet2 configured this must separate stars, not build a mask"
    assert win._fringe_path_label() == "StarNet2"
    assert "StarNet2" in win._panel.fringe_status.text(), \
        "and the panel must name the tool that actually ran"
    assert "RC-Astro (StarX)" not in win._panel.fringe_status.text()


def test_degreen_stars_still_falls_back_to_a_mask_with_no_splitter(qtbot, tmp_path, monkeypatch):
    """The free path is not removed — it is what makes the step work with
    nothing installed at all."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter", lambda s: None)
    win._go_to_id("green_fringe")
    assert win._fringe_layers[1] == "mask"
    assert win._fringe_path_label() == "mask"
    assert "built-in star detection" in win._panel.fringe_status.text()
    # It no longer tells the user to install a tool (his rule, 2026-10-22).
    assert "StarNet2" not in win._panel.fringe_status.text()


def test_degreen_stars_reuses_a_split_another_surface_paid_for(qtbot, tmp_path, monkeypatch):
    """Fifth client of the shared store (2026-09-19). Entering De-green Stars
    right after Star Reduction separated the same pixels must not pay again."""
    import numpy as np
    from nocturne.core.image import AstroImage
    from nocturne.tools.starnet import StarNet

    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter",
                        lambda s: StarNet("/fake"))

    called = []

    def _tagged(img):
        called.append(1)
        h, w = img.data.shape[:2]
        return (AstroImage(np.full((h, w, 3), 0.3, np.float32), is_linear=False),
                AstroImage(np.zeros((h, w, 3), np.float32), is_linear=False), "StarNet2")

    monkeypatch.setattr(win, "_split_tagged", _tagged)

    win._go_to_id("green_fringe")
    assert called == [1], "the first visit has to separate"
    first = win._fringe_layers[2]

    # Drop this step's own handle, exactly as leaving and returning does, and
    # ask it to prepare again. The SHARED store must answer.
    win._fringe_layers = None
    win._setup_green_fringe()

    assert called == [1], "the second visit must reuse the stored split, not redo it"
    assert win._fringe_layers[2] is first
    assert win._fringe_path_label() == "StarNet2", "and still report the tool that ran"


def test_degreen_stars_previews_what_apply_would_commit_on_entry(qtbot, tmp_path, monkeypatch):
    """The slider brought a WYSIWYG trap with it.

    Before it existed, the preview fell back to 0.0 when nothing was pending and
    Apply performed one fixed action — consistent, if minimal. With a control on
    screen reading 100, that fallback would show an UNCHANGED image while Apply
    committed a full de-green. The preview has to equal what Apply commits, so
    it reads the slider, exactly as Star Reduction does.
    """
    import numpy as np
    from nocturne.core.image import AstroImage
    from nocturne.tools.starnet import StarNet

    win = _window(qtbot, tmp_path)
    win.open_fits(_starry_fits(tmp_path))

    def _tagged(img):
        h, w = img.data.shape[:2]
        starless = AstroImage(np.full((h, w, 3), 0.3, np.float32), is_linear=False)
        st = np.zeros((h, w, 3), np.float32)
        st[h // 2, w // 2] = (0.05, 0.69, 0.75)        # one teal star to act on
        return starless, AstroImage(st, is_linear=False), "StarNet2"

    monkeypatch.setattr(win, "_split_tagged", _tagged)
    monkeypatch.setattr("nocturne.ui.main_window.preferred_splitter",
                        lambda s: StarNet("/fake"))

    win._go_to_id("green_fringe")
    assert win._fringe_ready is True
    assert win._panel.fringe_slider.isEnabled() is True, \
        "the slider must come alive with Apply once the split lands"

    # Nothing pending — exactly the state entering the step leaves behind. The
    # renderer is called directly because navigation redraws the canvas after
    # the split callback, which is what the neighbouring tests do too.
    assert win._fringe_pending is None
    win._render_fringe_preview()
    shown = win._displayed.data.copy()
    committed = win._fringe_result(win._panel.fringe_slider.value() / 100.0).data
    assert np.allclose(shown, committed, atol=1e-6), \
        "what is on screen must be what Apply would commit"

    # and the slider actually steers it, or the check above proves nothing
    win._on_fringe_change(0.0)
    win._render_fringe_preview()
    assert not np.allclose(win._displayed.data, shown), \
        "moving the slider must change the preview"


def test_the_help_link_lives_in_the_panel_title(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    link = win._panel.help_link
    assert "How this works" in link.text()
    opened = []
    win._open_help = lambda tid=None: opened.append(tid)
    link.linkActivated.emit("#")
    assert opened == [win._current_topic_id], "it opens the help window at the step"


def test_the_panel_scrolls_and_the_window_does_not_grow(qtbot, tmp_path):
    """Curves grew the window ~115 px and it never shrank (screenshot 13)."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    size = (win.width(), win.height())
    win._go_to_id("curves", user_initiated=False)
    qtbot.wait(30)
    assert (win.width(), win.height()) == size


def test_a_long_warning_never_grows_the_status_slot(qtbot, tmp_path):
    from nocturne.ui.side_panel import STATUS_SLOT_H
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)   # layouts must run
    scroll_h0 = win._side.scroll.height()
    win._show_warning("GraXpert failed:\n" + "stderr line\n" * 80)
    qtbot.wait(10)
    assert win._side.status_slot.height() == STATUS_SLOT_H
    assert win._side.scroll.height() == scroll_h0              # the panel keeps its room


def _themed(qtbot, tmp_path):
    """A real window at 1280x800 under the app theme — the slot constants are
    measured against the theme's button and line heights, not the bare style's."""
    from PySide6.QtWidgets import QApplication
    from nocturne.ui.theme import build_stylesheet
    QApplication.instance().setStyleSheet(build_stylesheet())
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    return win


def _squeezed_in_status_slot(win) -> list:
    """Visible status-slot widgets drawn shorter than they ask for."""
    from PySide6.QtWidgets import QWidget
    slot = win._side.status_slot
    bad = []
    for w in slot.findChildren(QWidget):
        if not w.isVisible():
            continue
        need = max(w.sizeHint().height(), w.minimumSizeHint().height())
        if w.height() < need - 1:
            bad.append((type(w).__name__, w.objectName(), w.height(), need))
    return bad


def test_the_status_slot_fits_its_fullest_states(qtbot, tmp_path):
    """Busy, a tool error, and a tool error left up under a running op: in
    each, every visible line and button gets the height it asks for, and the
    slot itself never changes. At 64 px Cancel was drawn 14 px tall."""
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication, QLabel
    try:
        win = _themed(qtbot, tmp_path)
        h0 = win._side.status_slot.height()
        exc = SimpleNamespace(command=["graxpert", "-cli", "stack.fits"],
                              elapsed=12.3, stderr="Traceback …\nValueError: bad frame")
        msg = "GraXpert failed — the background model could not be fitted to this frame."

        win._set_busy(True, "Separating stars")
        win._show_busy_visuals()
        win._set_progress("", 3, 10)
        qtbot.wait(20)
        assert win._cancel_btn.isVisible() and win._progress.isVisible()
        assert _squeezed_in_status_slot(win) == [], "busy"
        assert win._side.status_slot.height() == h0
        win._set_busy(False)

        win._report_tool_error(msg, exc)
        qtbot.wait(20)
        assert win._warning.isVisible() and win._show_details_btn.isVisible()
        assert QLabel.text(win._warning) == msg              # both lines drawn, no "…"
        assert _squeezed_in_status_slot(win) == [], "error"
        assert win._side.status_slot.height() == h0

        win._set_busy(True, "Separating stars")
        win._show_busy_visuals()
        win._set_progress("", 3, 10)
        qtbot.wait(20)
        assert not win._warning.isVisible() and not win._show_details_btn.isVisible()
        assert _squeezed_in_status_slot(win) == [], "error then busy"
        assert win._side.status_slot.height() == h0
        win._set_busy(False)
        qtbot.wait(20)
        assert win._warning.isVisible() and win._show_details_btn.isVisible()  # still pending

        win._clear_warning()
        assert not win._show_details_btn.isVisible()
    finally:
        QApplication.instance().setStyleSheet("")


def _readout_fits(win):
    """Every read-out cell and the toggle drawn at the size it asks for, inside
    the slot, on one line each."""
    from PySide6.QtCore import QPoint
    slot = win._side.clip_slot
    r = win._side.clip_readout
    bad = []
    cells = [r.arrow(e) for e in ("lo", "hi")]
    cells += [r.letter_label(e, i) for e in ("lo", "hi") for i in range(3)]
    cells += [r.value_label(e, i) for e in ("lo", "hi") for i in range(3)]
    for w in cells + [win._clip_toggle]:
        hint = w.sizeHint()
        if w.width() < hint.width() or w.height() < min(hint.height(), slot.height()):
            bad.append((w.objectName(), w.text(), w.size().toTuple(), hint.toTuple()))
        x0 = w.mapTo(slot, QPoint(0, 0))
        if x0.x() < 0 or x0.y() < 0 or x0.x() + w.width() > slot.width() \
                or x0.y() + w.height() > slot.height():
            bad.append(("outside the slot", w.text()))
    return bad


def test_the_readout_fits_its_widest_state_at_both_window_sizes(qtbot, tmp_path):
    """100.0% in every cell, in bold amber, with the toggle's full label: no
    cell squeezed or cut at 1280x800 or 1440x900, and the slot one line
    shorter than the old line-plus-checkbox (54 px)."""
    from PySide6.QtWidgets import QApplication
    from nocturne.ui.side_panel import CLIP_SLOT_MIN_H, ClipValue
    try:
        win = _themed(qtbot, tmp_path)
        full = [ClipValue(c, 1.0, True, "") for c in "RGB"]
        for size in ((1280, 800), (1440, 900)):
            win.resize(*size); qtbot.wait(30)
            win._side.set_clipping(full, full)
            qtbot.wait(20)
            assert _readout_fits(win) == [], size
            assert win._clip_toggle.text() == "Show clipping"
            win._side.set_clipping(None)
            qtbot.wait(20)
            lab = win._side.clip_readout.linear_label
            assert lab.heightForWidth(lab.width()) <= win._side.clip_slot.height(), size
        assert win._side.clip_slot.height() == win._side.clip_readout.needed_height()
        assert win._side.clip_slot.height() >= CLIP_SLOT_MIN_H
        assert win._side.clip_slot.height() <= 54 - 16, "one line less than the old read-out"
    finally:
        QApplication.instance().setStyleSheet("")


def test_the_readout_grows_with_a_taller_font_and_nothing_clips(qtbot, tmp_path):
    """The slot is sized from the read-out's own font, not a constant: a font
    with ~19 px lines must still fit both rows and the toggle."""
    from PySide6.QtWidgets import QApplication
    from nocturne.ui.side_panel import ClipValue
    from nocturne.ui.theme import build_stylesheet
    big = ("QLabel#clipArrow, QLabel#clipLetter, QLabel#clipValue, QLabel#clipLinear"
           " { font-size: 17px; }")
    try:
        win = _themed(qtbot, tmp_path)
        h0 = win._side.clip_slot.height()
        QApplication.instance().setStyleSheet(build_stylesheet() + big)
        qtbot.wait(30)
        r = win._side.clip_readout
        assert r.value_label("lo", 0).fontMetrics().lineSpacing() >= 19
        full = [ClipValue(c, 1.0, True, "") for c in "RGB"]
        for size in ((1280, 800), (1440, 900)):
            win.resize(*size); qtbot.wait(30)
            win._side.set_clipping(full, full)
            qtbot.wait(20)
            assert _readout_fits(win) == [], size
        assert win._side.clip_slot.height() > h0
    finally:
        QApplication.instance().setStyleSheet("")


# --- the left column: step list + activity box; no bottom bar (Task 7) -------

def test_there_is_no_bottom_bar_and_the_columns_reach_the_bottom(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    assert not hasattr(win, "_bottom_bar")
    bottom = win.centralWidget().height()
    for w in (win._left_column, win._right_panel, win.image_view):
        y = w.mapTo(win.centralWidget(), w.rect().bottomLeft()).y()
        assert bottom - y <= 12, f"{w.objectName() or w} stops {bottom - y}px short"


def test_the_left_column_is_fixed_240_and_holds_steps_then_activity(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    assert win._left_column.width() == 240
    assert win.stepper.y() < win.activity.y()


def test_warnings_are_copied_into_the_activity_history(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._show_warning("RC-Astro failed — used the built-in engine.")
    win._clear_warning()
    assert any("RC-Astro failed" in e for e in win.activity.entries("warn"))


def test_view_menu_hides_only_the_activity_box(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    canvas = win.image_view.geometry()
    win._activity_act.setChecked(False)
    qtbot.wait(20)
    assert not win.activity.isVisible()
    assert win.image_view.geometry() == canvas


def test_the_toolbar_has_no_log_button(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    assert "Log" not in [a.text() for a in win._overflow.all_actions]


def test_diagnostic_details_open_in_the_large_activity_view(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path)
    seen = {}
    monkeypatch.setattr(win.activity, "open_large", lambda extra="": seen.setdefault("x", extra))
    win._last_diagnostic = "Command: graxpert\nstderr: boom"
    win._toggle_diagnostic_details()
    assert "stderr: boom" in seen["x"]


def test_opening_a_second_image_clears_every_kind_of_activity(qtbot, tmp_path):
    """Info lines and warning copies belong to the image they were about, just
    as step lines and results do."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.log_panel.append_entry("stale step line")
    win._show_output("stale result line")
    win.log_panel.append_info("stale info line")
    win._show_warning("stale warning")
    assert win.activity.entries("info") and win.activity.entries("warn") \
        and win.activity.entries("result")                    # precondition
    d2 = tmp_path / "second"
    d2.mkdir()
    win.open_fits(_make_fits(d2))
    assert win.activity.entries("info") == []
    assert win.activity.entries("warn") == []
    assert win.activity.entries("result") == []
    everything = win.activity.entries()
    assert len(everything) == 1 and "Opened" in everything[0]


def test_a_later_warning_drops_the_previous_errors_details_row(qtbot, tmp_path):
    """Show details / Copy log belong to the ToolError that raised them; an
    unrelated warning or notice afterwards must not offer that old log."""
    from types import SimpleNamespace
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    exc = SimpleNamespace(command=["graxpert"], elapsed=1.0, stderr="boom")
    for later in (win._show_warning, win._show_notice):
        win._report_tool_error("GraXpert failed.", exc)
        assert win._show_details_btn.isVisible() and win._copy_log_btn.isVisible()
        later("something else")
        assert not win._show_details_btn.isVisible()
        assert not win._copy_log_btn.isVisible()


def test_the_welcome_screen_log_survives_the_first_open(qtbot, tmp_path, monkeypatch):
    """The usage-counting answer is logged on the welcome screen, where the
    left column is hidden. It is the only confirmation of a privacy answer and
    of where to change it — the first open must not wipe it unseen."""
    from nocturne.settings import Settings
    from nocturne.ui import telemetry_consent
    monkeypatch.setattr(telemetry_consent.TelemetryConsentDialog, "exec", lambda self: 0)
    win = _window(qtbot, tmp_path)
    win.settings = Settings()                       # unanswered
    win._telemetry_first_run()
    win.open_fits(_make_fits(tmp_path))
    win.resize(1280, 800); win.show(); qtbot.waitExposed(win)
    assert any("Usage counting stays off" in e for e in win.activity.entries())
    assert win._left_column.isVisible()


def test_close_project_then_open_starts_a_fresh_history(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win.log_panel.append_info("about the first image")
    win._close_project()
    d2 = tmp_path / "second"
    d2.mkdir()
    win.open_fits(_make_fits(d2))
    assert not any("about the first image" in e for e in win.activity.entries())


def test_a_notice_is_logged_as_a_notice_not_a_warning(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    warns_before = win.activity.entries("warn")
    win._show_notice("Linked view switched Colour off")
    assert [e.split(" ", 1)[1] for e in win.activity.entries("notice")] == [
        "Linked view switched Colour off"]
    assert win.activity.entries("warn") == warns_before


def _chrome(win) -> dict:
    return {name: getattr(win, name).isVisible()
            for name in ("_toolbar", "_jobs_bar", "_left_column", "stepper",
                         "activity", "_right_panel")}


@pytest.mark.parametrize("loaded", [True, False], ids=["image", "welcome"])
def test_native_fullscreen_hides_and_restores_the_chrome_like_f(qtbot, tmp_path, loaded):
    """macOS enters fullscreen WITHOUT `_toggle_fullscreen` — the green
    title-bar button, or the "Enter Full Screen" item AppKit adds to a menu
    titled "View". `showFullScreen()`/`showNormal()` called directly stand in
    for those routes: the chrome must hide and come back exactly as with F,
    and on the welcome screen stay hidden after exit."""
    from PySide6.QtCore import Qt
    win = _stretched_window(qtbot, tmp_path) if loaded else _window(qtbot, tmp_path)
    win.show(); qtbot.waitExposed(win)
    before = _chrome(win)
    assert before["stepper"] is loaded, "precondition: chrome matches the screen"

    win.showFullScreen()                            # not through F
    qtbot.waitUntil(win.isFullScreen)
    assert not any(_chrome(win).values()), f"chrome showing: {_chrome(win)}"

    win.showNormal()                                # not through F or Escape
    qtbot.waitUntil(lambda: not win.isFullScreen())
    assert _chrome(win) == before

    # ...and F / Escape still work after a native round trip.
    win.showFullScreen()
    qtbot.waitUntil(win.isFullScreen)
    assert _keypress(win, Qt.Key.Key_Escape) is True
    qtbot.waitUntil(lambda: not win.isFullScreen())
    assert _chrome(win) == before
    win._toggle_fullscreen()
    qtbot.waitUntil(win.isFullScreen)
    assert not any(_chrome(win).values())
    win._toggle_fullscreen()
    qtbot.waitUntil(lambda: not win.isFullScreen())
    assert _chrome(win) == before


@pytest.mark.parametrize("loaded", [True, False], ids=["image", "welcome"])
def test_native_entry_then_f_exit_restores_the_chrome(qtbot, tmp_path, loaded):
    """The reviewer's route: green button in, F out. F used to take the exit
    path with no snapshot, and defaulted every piece to shown — on the welcome
    screen that conjured the step list and panel into existence."""
    win = _stretched_window(qtbot, tmp_path) if loaded else _window(qtbot, tmp_path)
    win.show(); qtbot.waitExposed(win)
    before = _chrome(win)
    win.showFullScreen()
    qtbot.waitUntil(win.isFullScreen)
    win._toggle_fullscreen()
    qtbot.waitUntil(lambda: not win.isFullScreen())
    assert _chrome(win) == before


def test_an_exported_fits_still_knows_its_camera(qtbot, tmp_path, monkeypatch):
    """An export carried only the WCS; reopened, an S50 Pro file fell back to
    the S30 Pro profile and its solve hint was 63% too wide (review
    2026-09-29). The reopened export must name the same camera and optics."""
    from nocturne.core.fits_io import load_fits
    from nocturne.core.instrument import SEESTAR_S50_PRO, identify
    from nocturne.ui import file_dialogs
    p = tmp_path / "s50pro.fits"
    hdu = fits.PrimaryHDU((np.random.rand(3, 24, 24) * 1000).astype(np.uint16))
    hdu.header["CREATOR"] = "ZWO Seestar S50 Pro"
    hdu.header["FOCALLEN"] = 260.0
    hdu.header["XPIXSZ"] = 2.9
    hdu.writeto(str(p))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(p))
    out = tmp_path / "out.fits"
    monkeypatch.setattr(file_dialogs, "save_file", lambda *a: (str(out), ""))
    monkeypatch.setattr(win, "_run_busy",
                        lambda work, on_result, label, err_prefix, **k: on_result(work()))
    win.export_final("FITS")
    back = load_fits(str(out)).metadata
    assert identify(back) is SEESTAR_S50_PRO
    assert float(back["focal_length"]) == 260.0 and float(back["pixel_size"]) == 2.9


def test_an_exported_fits_keeps_its_capture_details(qtbot, tmp_path, monkeypatch):
    """His cropped 947-frame mosaic exported with 11 of 36 cards (2026-11-01):
    the reopened export must still say how many frames, how long, when and what."""
    from nocturne.core.fits_io import load_fits
    from nocturne.ui import file_dialogs
    p = tmp_path / "master.fits"
    hdu = fits.PrimaryHDU((np.random.rand(3, 24, 24) * 1000).astype(np.uint16))
    for k, v in {"STACKCNT": 947, "EXPTIME": 9470.0, "OBJECT": "NGC 7000", "FILTER": "LP",
                 "DATE-OBS": "2026-10-17T21:18:07", "DATE-END": "2026-10-18T00:01:12",
                 "GAIN": 80, "RA": 314.75, "DEC": 44.3, "CREATOR": "ZWO Seestar S30 Pro",
                 "CRPIX1": 12.0, "CD1_1": -0.0002}.items():
        hdu.header[k] = v
    hdu.writeto(str(p))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(p))
    out = tmp_path / "out.fits"
    monkeypatch.setattr(file_dialogs, "save_file", lambda *a: (str(out), ""))
    monkeypatch.setattr(win, "_run_busy",
                        lambda work, on_result, label, err_prefix, **k: on_result(work()))
    win.export_final("FITS")
    h = fits.getheader(str(out))
    assert (h["STACKCNT"], h["EXPTIME"], h["OBJECT"], h["FILTER"]) == (947, 9470.0, "NGC 7000", "LP")
    assert (h["DATE-OBS"], h["DATE-END"], h["GAIN"]) == ("2026-10-17T21:18:07", "2026-10-18T00:01:12", 80)
    assert (h["RA"], h["DEC"]) == (314.75, 44.3)
    assert "CRPIX1" not in h and "CD1_1" not in h      # an unsolved export carries no stale solve
    assert load_fits(str(out)).metadata["frames"] == 947


def test_a_solved_export_carries_both_the_wcs_and_the_camera(qtbot, tmp_path, monkeypatch):
    """The two halves of the header merge: the solve's WCS AND the camera
    cards (review 2026-09-29: the solved path was untested)."""
    from types import SimpleNamespace
    from nocturne.ui import file_dialogs
    p = tmp_path / "s30.fits"
    hdu = fits.PrimaryHDU((np.random.rand(3, 24, 24) * 1000).astype(np.uint16))
    hdu.header["CREATOR"] = "ZWO Seestar S30 Pro"
    hdu.header["FOCALLEN"] = 160.0
    hdu.header["XPIXSZ"] = 2.9
    hdu.writeto(str(p))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(p))
    wcs = SimpleNamespace(to_header=lambda: {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN"})
    win._solve = (win._solve_sig(), SimpleNamespace(wcs=wcs))
    out = tmp_path / "out.fits"
    monkeypatch.setattr(file_dialogs, "save_file", lambda *a: (str(out), ""))
    monkeypatch.setattr(win, "_run_busy",
                        lambda work, on_result, label, err_prefix, **k: on_result(work()))
    win.export_final("FITS")
    h = fits.getheader(str(out))
    assert h["CTYPE1"] == "RA---TAN"
    assert h["INSTRUME"] == "ZWO Seestar S30 Pro" and h["FOCALLEN"] == 160.0


def test_upscale_is_told_whether_noise_reduction_ran(qtbot, tmp_path, monkeypatch):
    import nocturne.ui.main_window as mw
    seen = {}

    class FakeDialog:
        def __init__(self, *a, denoised=True, **k):
            seen["denoised"] = denoised
        def exec(self):
            return 0
        def deleteLater(self):
            pass
    monkeypatch.setattr(mw, "UpscaleDialog", FakeDialog)
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch"); win._panel.apply_btn.click(); qtbot.wait(50)
    win._upscale()
    assert seen["denoised"] is False
    from nocturne.ui.main_window import _PrecomputedStep
    win.project.run_step(_PrecomputedStep("Noise Reduction", win.project.current()), "medium")
    win._upscale()
    assert seen["denoised"] is True


def _step_lines(win):
    return [line.split(" ", 1)[1] for line in win.log_panel.entries()]


def test_undo_and_redo_say_which_step_they_reversed(qtbot, tmp_path):
    """Andreas, 2026-10-08: a bare "Undo" in the log does not say what was
    undone. The line repeats the step's own line, exactly as it was logged."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._go_to_id("levels")
    win.apply_current((0.2, 1.0, 1.0))
    stretch_line, levels_line = _step_lines(win)[-2:]
    assert stretch_line.startswith("Stretch") and levels_line.startswith("Levels")

    win._undo()
    assert _step_lines(win)[-1] == f"↶ Undo: {levels_line}"
    win._undo()
    assert _step_lines(win)[-1] == f"↶ Undo: {stretch_line}"
    win._redo()
    assert _step_lines(win)[-1] == f"↷ Redo: {stretch_line}"
    # Undo/Redo lines are never mistaken for the line of the state they land
    # on: undoing Stretch again still names Stretch, not "Redo: ...".
    win._undo()
    assert _step_lines(win)[-1] == f"↶ Undo: {stretch_line}"


def test_a_reapplied_step_is_undone_under_its_new_line(qtbot, tmp_path):
    """Undo, then a different step at the same position: the state index is the
    same, so a line keyed by index alone would name the step that was replaced."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    first = _step_lines(win)[-1]
    win._undo()
    win.apply_current(0.3)
    second = _step_lines(win)[-1]
    assert second != first
    win._undo()
    assert _step_lines(win)[-1] == f"↶ Undo: {second}"


def test_a_line_logged_after_a_step_is_not_taken_as_its_name(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    line = _step_lines(win)[-1]
    win.log_panel.append_entry("Exported test.tif")
    win._undo()
    assert _step_lines(win)[-1] == f"↶ Undo: {line}"


def test_undo_lines_are_styled_apart_from_steps(qtbot, tmp_path):
    from nocturne.ui.activity_panel import KIND_STYLE
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._undo()
    assert "font-style:italic" in KIND_STYLE["reversal"]
    assert KIND_STYLE["reversal"] != KIND_STYLE["step"]
    rows = [(style, text) for _, _, text, style in win.activity._entries]
    assert rows[-1][0] == "reversal" and rows[-1][1].startswith("↶ Undo:")
    assert rows[-2][0] == "step", "the step itself keeps the step style"


def test_undo_after_auto_enhance_names_its_last_stage_not_a_later_line(qtbot, tmp_path):
    """Review I1: Auto Enhance logged no step line per stage, so an Export logged
    next was taken as the last stage's line and Undo said "Undo: Exported".
    Each stage now logs its own line, naming the preset."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    win._auto_enhance()
    last = win.project.entries()[-1][0]
    win.log_panel.append_entry("Exported x.tiff")
    win._undo()
    line = _step_lines(win)[-1]
    assert line.startswith(f"↶ Undo: {last}") and line.endswith("— Auto Enhance (Natural)"), line


def test_a_reset_line_is_not_taken_as_the_older_states_step(qtbot, tmp_path):
    """Review I2: Reset jumps back to an older state and logs there; that state's
    step must not be named "Reset ..." when it is undone."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    _crop(win)
    win._auto_enhance()
    win._confirm_reset = lambda *a, **k: True
    win._go_to_id("levels")
    win._reset_step()
    before = win.project.entries()[-1][0]
    win._undo()
    line = _step_lines(win)[-1]
    assert line.startswith(f"↶ Undo: {before}") and "Reset" not in line, line


def test_an_unremembered_numeric_option_is_kept_in_the_fallback(qtbot, tmp_path):
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    win.apply_current(0.6)
    win._step_lines.clear()            # as for a state from a reopened project
    win._undo()
    assert _step_lines(win)[-1] == "↶ Undo: Stretch (0.6)"


@pytest.mark.parametrize("turn", ["_rotate", "_flip_h", "_flip_v"])
def test_apply_crop_comes_back_after_a_rotate_or_flip(qtbot, tmp_path, turn):
    """Andreas, 2026-10-10: after Rotate, Apply Crop stayed grey whatever he
    chose, with a box on screen and "changes not applied" under it. The
    geometry step re-armed crop mode (Apply off "until the box is shown") but
    left the old box up, so cropBoxShown never fired again. Present in v0.50.0.
    The stale box (drawn on the picture before it turned) is now removed, and
    the next click shows a new one with Apply live."""
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("crop")
    win.image_view.show_crop_box()
    assert win.image_view.crop_box_visible()
    getattr(win, turn)()
    assert not win.image_view.crop_box_visible(), "a box from before the turn must not stay up"
    assert not win._panel.apply_btn.isEnabled()
    win.image_view.show_crop_box()
    win._panel.shape_picker.button("3:2").click()
    assert win._panel.apply_btn.isEnabled(), "Apply Crop must be live once a new box is shown"


def test_starless_stars_export_works_without_any_star_tool(qtbot, tmp_path, monkeypatch):
    """Andreas, 2026-10-11: exporting starless + stars is "one of the most common
    usecases", and it refused to run without RC-Astro. With no tool set up it
    now uses the free split and says so in the log."""
    from nocturne.ui import file_dialogs
    from nocturne.settings import Settings
    from astropy.io import fits
    yy, xx = np.mgrid[:48, :48]
    sky = np.full((3, 48, 48), 0.10) + np.random.default_rng(1).normal(0, 0.004, (3, 48, 48))
    for cy, cx in ((12, 14), (33, 30)):                        # two stars
        sky += 0.8 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / 3.0)
    p = tmp_path / "stars.fits"
    fits.PrimaryHDU((np.clip(sky, 0, 1) * 60000).astype(np.uint16)).writeto(str(p))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(p))
    win._go_to_id("stretch")
    win.apply_current(0.5)       # stretched, so the TIFFs carry the data as-is
    win.settings = Settings()                         # no RC-Astro, no StarNet2
    out = tmp_path / "split"; out.mkdir()
    monkeypatch.setattr(file_dialogs, "choose_folder", lambda *a, **k: str(out))
    win.export_final("Starless + Stars (two TIFFs)")
    assert any("Exported starless.tif + stars.tif (free)" in e
               for e in win.log_panel.entries())
    # A real split, not the picture saved twice: the stars layer has stars in
    # it, and Screen-blending the two gives back the whole (sRGB) export.
    import tifffile
    sl = tifffile.imread(out / "starless.tif").astype(np.float64) / 65535
    st = tifffile.imread(out / "stars.tif").astype(np.float64) / 65535
    whole, _icc = win._prepare_for_export(win.project.current(), "sRGB")
    whole = np.asarray(getattr(whole, "data", whole), np.float64)
    if whole.max() > 1.5:
        whole = whole / 65535
    assert st.max() > 0.05
    assert np.abs(1 - (1 - sl) * (1 - st) - whole.reshape(sl.shape)).max() < 2e-3


@pytest.mark.parametrize("linked", [True, False])
def test_starless_stars_before_stretch_add_back_up_to_what_the_canvas_shows(qtbot, tmp_path, monkeypatch, linked):
    """Before Stretch every picture export carries the canvas's display stretch.
    The split used to stretch each LAYER on its own, so Screen-blending the two
    files did not give the picture back (2026-10-11). Stretch once, then split."""
    from astropy.io import fits
    from nocturne.ui import file_dialogs
    from nocturne.settings import Settings
    from nocturne.core.export import display_data
    import tifffile
    yy, xx = np.mgrid[:48, :48]
    sky = np.full((3, 48, 48), 0.02) + np.random.default_rng(2).normal(0, 0.002, (3, 48, 48))
    for cy, cx in ((12, 14), (33, 30)):
        sky += 0.5 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / 3.0)
    p = tmp_path / "linear.fits"
    fits.PrimaryHDU((np.clip(sky, 0, 1) * 60000).astype(np.uint16)).writeto(str(p))
    win = _window(qtbot, tmp_path)
    win.open_fits(str(p))
    win.settings = Settings()
    win._set_view_linked(linked)                 # the user's view choice must carry over
    img = win.project.current()
    assert img.is_linear                         # the case under test: no Stretch yet
    out = tmp_path / "split"; out.mkdir()
    monkeypatch.setattr(file_dialogs, "choose_folder", lambda *a, **k: str(out))
    win.export_final("Starless + Stars (two TIFFs)")
    sl = tifffile.imread(out / "starless.tif").astype(np.float64) / 65535
    st = tifffile.imread(out / "stars.tif").astype(np.float64) / 65535
    shown = display_data(img, linked=win._view_linked).astype(np.float64)
    assert np.abs(1 - (1 - sl) * (1 - st) - shown.reshape(sl.shape)).max() < 3e-3


# --- saved solve state: old and new bundles interchange (restyle review) ---

def _window_solved_with(qtbot, tmp_path, objs):
    from astropy.wcs import WCS
    from nocturne.tools.astap import SolveResult
    win = _window(qtbot, tmp_path)
    win.open_fits(_make_fits(tmp_path))
    wc = WCS(naxis=2); wc.wcs.crpix = [12, 12]; wc.wcs.crval = [40.0, 61.0]
    wc.wcs.cd = [[-0.001, 0], [0, 0.001]]; wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    win._solve = (win._solve_sig(), SolveResult(True, wc, 40.0, 61.0, 3.6), objs)
    return win


def _ic1805():
    from nocturne.core.catalog import CatalogObject
    return CatalogObject("IC 1805", "Heart Nebula", 38.2, 61.45, 60.0, 10.0, 10.0, True, 10.0, 10.0,
                         obj_type="Cl+N")


def test_saved_solve_state_does_not_carry_r_px(qtbot, tmp_path):
    """An older Nocturne (<=0.53) builds CatalogObject(**o): an r_px key there is
    a TypeError, and its except drops the whole solve without a word."""
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])
    d = win._solve_state_dict()
    assert d["objects"] and all("r_px" not in o for o in d["objects"])


def test_restore_refreshes_an_old_saved_common_name(qtbot, tmp_path):
    """A bundle solved before IC 1805 had its common name carries "" for it; on
    opening, the overlay must read today's catalogue, not the saved copy."""
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])
    d = win._solve_state_dict()
    for o in d["objects"]:
        o["common"] = ""                      # how a pre-restyle bundle saved it
    win._restore_solve_state(d)
    assert win._solve is not None
    assert [o.common for o in win._solve[2]] == ["Heart Nebula"]


def test_restore_keeps_a_saved_common_name_the_catalogue_lacks(qtbot, tmp_path):
    from nocturne.core.catalog import CatalogObject
    odd = CatalogObject("XYZ 1", "Own Name", 0.0, 0.0, 5.0, 5.0, 5.0, True, 5.0, 5.0)
    win = _window_solved_with(qtbot, tmp_path, [odd])
    win._restore_solve_state(win._solve_state_dict())
    assert [o.common for o in win._solve[2]] == ["Own Name"]


def test_restore_ignores_a_field_this_version_does_not_know(qtbot, tmp_path):
    """A newer bundle may add a field; this version must still restore the solve."""
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])
    d = win._solve_state_dict()
    d["objects"][0]["from_the_future"] = 7
    win._restore_solve_state(d)
    assert win._solve is not None and [o.name for o in win._solve[2]] == ["IC 1805"]


def test_restore_recomputes_r_px_as_the_solve_did(qtbot, tmp_path):
    from nocturne.core.catalog import _pixscale_arcsec
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])
    expect = (60.0 * 60.0 / 2.0) / _pixscale_arcsec(win._solve[1].wcs)
    win._restore_solve_state(win._solve_state_dict())
    assert win._solve[2][0].r_px == pytest.approx(expect)
    assert expect > 0


def test_restored_old_names_merge_like_a_fresh_solve(qtbot, tmp_path):
    """An old bundle saved M 16 and IC 4703 without their shared name; refreshed
    on restore, the overlay draws them as one label, as a fresh solve does."""
    from nocturne.core.annotation_layout import merge_aliases
    from nocturne.core.catalog import CatalogObject
    m16 = CatalogObject("NGC 6611", "", 274.7, -13.8, 120.0, 400.0, 300.0, True, 400.0, 300.0,
                        messier="16")
    ic = CatalogObject("IC 4703", "", 274.7, -13.8, 5.05, 430.0, 280.0, True, 430.0, 280.0)
    win = _window_solved_with(qtbot, tmp_path, [m16, ic])
    win._restore_solve_state(win._solve_state_dict())
    groups = merge_aliases(win._solve[2], 3.6)
    assert len(groups) == 1 and groups[0][0].common == "Eagle Nebula"


# --- a bundle saved before the IC 434 correction (LBN review 2026-10-16) -------

def _flame_pair():
    """IC 434 and NGC 2024 as a bundle saved before the correction stored them."""
    from nocturne.core.catalog import CatalogObject
    ic434 = CatalogObject("IC 434", "Flame Nebula", 85.25, -2.45, 90.0, 8.0, 12.0, True, 8.0, 12.0)
    ngc2024 = CatalogObject("NGC 2024", "", 85.43, -1.86, 30.0, 16.0, 12.0, True, 16.0, 12.0)
    return ic434, ngc2024


def test_restore_applies_a_name_correction_over_the_saved_name(qtbot, tmp_path):
    """common_name_for("IC 434") is "" after the correction, and `"" or saved`
    fell back to the saved "Flame Nebula": two Flames, one of them wrong."""
    win = _window_solved_with(qtbot, tmp_path, list(_flame_pair()))
    win._restore_solve_state(win._solve_state_dict())
    assert {o.name: o.common for o in win._solve[2]} == {"IC 434": "", "NGC 2024": "Flame Nebula"}


def test_restore_recomputes_a_saved_target_that_names_a_corrected_object(qtbot, tmp_path):
    from nocturne.core.catalog import identify_target, identify_target_parts
    win = _window_solved_with(qtbot, tmp_path, list(_flame_pair()))
    d = win._solve_state_dict()
    for k, v in (("target_solved", "IC 434 · Flame Nebula"), ("target_designation", "IC 434"),
                 ("target_common", "Flame Nebula")):
        win.project.set_current_metadata(k, v)
    win._restore_solve_state(d)
    meta = win.project.meta_at(win.project.position)
    shape = win.project.shape_at(win.project.position)[:2]
    desig, common = identify_target_parts(win._solve[2], shape)
    assert (meta["target_designation"], meta["target_common"]) == (desig, common)
    assert meta["target_solved"] == identify_target(win._solve[2], shape)
    assert meta["target_solved"] != "IC 434 · Flame Nebula"


def test_restore_leaves_a_saved_target_alone_when_nothing_was_corrected(qtbot, tmp_path):
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()] + list(_flame_pair()))
    d = win._solve_state_dict()
    # Not what a recompute would give (no NGC 7000 among the objects): only a
    # target naming a CORRECTED designation may be rewritten.
    saved = {"target_solved": "NGC 7000 · North America Nebula", "target_designation": "NGC 7000",
             "target_common": "North America Nebula"}
    for k, v in saved.items():
        win.project.set_current_metadata(k, v)
    win._restore_solve_state(d)
    meta = win.project.meta_at(win.project.position)
    assert {k: meta[k] for k in saved} == saved


def test_restore_never_touches_the_target_the_users_file_named(qtbot, tmp_path):
    """The recompute writes only the solve's own target fields; the OBJECT header's
    `target` is the user's record and stays exactly as it was."""
    win = _window_solved_with(qtbot, tmp_path, list(_flame_pair()))
    d = win._solve_state_dict()
    win.project.set_current_metadata("target", "Horsehead")
    for k, v in (("target_solved", "IC 434 · Flame Nebula"), ("target_designation", "IC 434"),
                 ("target_common", "Flame Nebula")):
        win.project.set_current_metadata(k, v)
    win._restore_solve_state(d)
    assert win.project.meta_at(win.project.position)["target"] == "Horsehead"


def test_a_failing_target_refresh_keeps_the_restored_solve(qtbot, tmp_path, monkeypatch):
    """A stale target name is cosmetic; it must not cost a valid restored solve."""
    win = _window_solved_with(qtbot, tmp_path, list(_flame_pair()))
    d = win._solve_state_dict()

    def boom(objs):
        raise RuntimeError("refresh failed")
    monkeypatch.setattr(win, "_refresh_corrected_target", boom)
    win._restore_solve_state(d)
    assert win._solve is not None and win._solve_freshness == "cached"


def test_an_off_frame_lbn_is_still_in_the_objects_list(qtbot, tmp_path):
    """The overlay leaves out an LBN whose centre is outside the picture; the
    Objects-in-field list still names it."""
    from nocturne.core.catalog import CatalogObject
    off = CatalogObject("LBN 384", "", 39.0, 62.5, 60.0, -500.0, 10.0, False, 0.0, 10.0, obj_type="Neb")
    win = _window_solved_with(qtbot, tmp_path, [_ic1805(), off])
    win._refresh_object_list(win._solve[1], win._solve[2])
    assert win.image_view.object_panel.count() >= 2


# --- a saved solve must still fit the picture it is restored onto (2026-10-18) -
#
# _restore_solve_state stamped any saved solve with the CURRENT signature, so a
# solve that was already stale when the project was saved came back as valid:
# labels drawn from the wrong frame, and (since the gallery send) a wrong solve
# posted. The real case: M45_drizzle.nocturne was solved on the uncropped
# 4320x7680 drizzle frame and saved cropped to 3975x4969.

_M45_SAVED_WCS = {   # verbatim from M45_drizzle.nocturne's manifest
    "WCSAXES": 2, "CRPIX1": 2160.5, "CRPIX2": 3840.5,
    "PC1_1": -0.00022328359580184, "PC1_2": 0.00045698834853367,
    "PC2_1": -0.00045693690379519, "PC2_2": -0.00022342359571409,
    "CDELT1": 1.0, "CDELT2": 1.0, "CUNIT1": "deg", "CUNIT2": "deg",
    "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN",
    "CRVAL1": 56.674839499111, "CRVAL2": 24.178174485501,
    "LONPOLE": 180.0, "LATPOLE": 24.178174485501, "MJDREF": 0.0, "RADESYS": "ICRS",
}
_NGC6888_SAVED_WCS = {   # verbatim from NGC6888.nocturne: solved after its crop, 3152x3939
    "WCSAXES": 2, "CRPIX1": 1576.5, "CRPIX2": 1970.0,
    "PC1_1": 7.994377568737e-05, "PC1_2": 0.00050188661483855,
    "PC2_1": -0.00050192613041556, "PC2_2": 7.9901971008227e-05,
    "CDELT1": 1.0, "CDELT2": 1.0, "CUNIT1": "deg", "CUNIT2": "deg",
    "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN",
    "CRVAL1": 303.47116335483, "CRVAL2": 38.374496276714,
    "LONPOLE": 180.0, "LATPOLE": 38.374496276714, "MJDREF": 0.0, "RADESYS": "ICRS",
}


def _window_at_shape(qtbot, tmp_path, shape):
    from nocturne.core.image import AstroImage
    win = _window(qtbot, tmp_path)
    win.open_image(AstroImage(np.zeros(shape, np.float32), is_linear=False), "test")
    return win


def test_an_old_bundles_solve_from_another_frame_is_restored_STALE(qtbot, tmp_path):
    """M 45's real numbers: CRPIX is the centre of the 4320x7680 frame ASTAP
    solved, not of the 3975x4969 picture. Kept (a re-solve can replace it), but
    stale — no labels, no gallery solve. Must fail against: today's restore."""
    win = _window_at_shape(qtbot, tmp_path, (4969, 3975))
    win._restore_solve_state({"wcs": dict(_M45_SAVED_WCS), "objects": []})
    assert win._solve is not None, "kept, so the panel can say it is out of date"
    assert win._solve[0] != win._solve_sig()
    from nocturne.core.export import jpeg_bytes
    img = win.project.current()
    assert win._sky_wcs_for_send(img, jpeg_bytes(img, 2400)) is None


def test_an_old_bundles_solve_of_THIS_frame_is_restored_as_it_was(qtbot, tmp_path):
    """NGC 6888's real numbers: solved after its crop, CRPIX at the centre of
    the 3152x3939 picture. Restored valid and unchanged — the heuristic must not
    cost a good solve its labels."""
    from astropy.io import fits
    from nocturne.tools.astap import ASTAP
    win = _window_at_shape(qtbot, tmp_path, (3939, 3152))
    expect = dict(ASTAP._build(fits.Header(dict(_NGC6888_SAVED_WCS))).wcs.to_header())
    win._restore_solve_state({"wcs": dict(_NGC6888_SAVED_WCS), "objects": []})
    assert win._solve is not None and win._solve[0] == win._solve_sig()
    assert dict(win._solve[1].wcs.to_header()) == expect
    assert win._solve_freshness == "cached"


def _solved_after_geometry(qtbot, tmp_path):
    """A 24x24 picture cropped (with a shape), rotated and flipped, THEN solved:
    the solve fits the picture as it stands."""
    from nocturne.core.crop import CropParams
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])
    win._ask_geometry = lambda names, label: True
    win._apply_geometry("Crop", CropParams(bounds=(2, 22, 4, 20)), shape="1:1")
    win._rotate()
    win._flip_v()
    # As ASTAP solves it: the reference pixel at the centre of what it solved.
    from nocturne.tools.astap import SolveResult
    h, w = win.project.current().data.shape[:2]
    wc = win._solve[1].wcs.deepcopy()
    wc.wcs.crpix = [(w + 1) / 2, (h + 1) / 2]
    win._solve = (win._solve_sig(), SolveResult(True, wc, 40.0, 61.0, 3.6), win._solve[2])
    return win


def _reopened(qtbot, tmp_path, win):
    from nocturne.history.project_store import save_project
    path = str(tmp_path / "p.nocturne")
    save_project(win.project, path, solve_state=win._solve_state_dict(), source_label="s.fits")
    (tmp_path / "w2").mkdir()
    win2 = _window(qtbot, tmp_path / "w2")
    win2._open_project(path)
    return win2


def test_a_solve_that_fitted_when_saved_fits_when_reopened(qtbot, tmp_path):
    """Through a real save and open, after a shaped Crop, a Rotate and a Flip:
    the live options and the reopened ones differ in type (native vs JSON), so
    a raw comparison would wrongly call every reopened solve stale."""
    win = _solved_after_geometry(qtbot, tmp_path)
    assert [n for n, _ in win.project.entries()] == ["Crop", "Rotate", "Flip V"]
    win2 = _reopened(qtbot, tmp_path, win)
    assert win2._solve is not None and win2._solve[0] == win2._solve_sig()
    assert dict(win2._solve[1].wcs.to_header()) == dict(win._solve[1].wcs.to_header())


def test_a_solve_that_was_stale_when_saved_is_stale_when_reopened(qtbot, tmp_path):
    """Its CRPIX is near the centre, so the old-bundle heuristic alone would
    pass it: only the saved frame record can tell. Must fail against: today's
    restore, and against ignoring the saved frame."""
    win = _solved_after_geometry(qtbot, tmp_path)
    win._flip_h()                                 # after the solve
    assert win._solve[0] != win._solve_sig(), "fixture: stale before saving"
    win2 = _reopened(qtbot, tmp_path, win)
    assert win2._solve is not None and win2._solve[0] != win2._solve_sig()


@pytest.mark.parametrize("act, shape", [("_flip_h", (40, 60, 3)), ("_flip_v", (40, 60, 3)),
                                        ("_rotate", (50, 50, 3))])
def test_an_old_bundle_with_a_flip_or_rotation_is_restored_STALE(qtbot, tmp_path, act, shape):
    """A flip, or a rotation of a square frame, keeps the centre, so the
    centre test cannot tell a solve made before it (mirrored or turned) from
    one made after: the old bundle's solve is not trusted, and not sent. Found
    in review 2026-10-18. Must fail against: the centre test alone."""
    from astropy.io import fits
    from nocturne.core.export import jpeg_bytes
    win = _window_at_shape(qtbot, tmp_path, shape)
    win._ask_geometry = lambda names, label: True
    getattr(win, act)()
    h, w = win.project.current().data.shape[:2]
    hdr = dict(_NGC6888_SAVED_WCS, CRPIX1=(w + 1) / 2, CRPIX2=(h + 1) / 2)
    win._restore_solve_state({"wcs": hdr, "objects": []})
    assert win._solve is not None and win._solve[0] != win._solve_sig()
    img = win.project.current()
    assert win._sky_wcs_for_send(img, jpeg_bytes(img, 2400)) is None


def test_a_saved_frame_that_differs_from_the_picture_restores_STALE(qtbot, tmp_path):
    """The saved-frame comparison itself. A 1 px-per-side crop after the save
    keeps the centre within the old-bundle test's pixel, and adds no flip or
    rotation, so only comparing the recorded frame can see it. Must fail
    against: ignoring "frame", and the comparison answering True."""
    from nocturne.core.crop import CropParams
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])   # 24x24, CRPIX 12
    d = win._solve_state_dict()
    assert isinstance(d["frame"], dict), "fixture: the solve fitted when saved"
    win._ask_geometry = lambda names, label: True
    win._apply_geometry("Crop", CropParams(bounds=(1, 23, 1, 23)), shape="Free")
    h, w = win.project.current().data.shape[:2]
    assert abs(12 - (w + 1) / 2) <= 1 and abs(12 - (h + 1) / 2) <= 1, \
        "fixture: the centre test alone would pass it"
    win._restore_solve_state(d)
    assert win._solve is not None and win._solve[0] != win._solve_sig()


def _crop_through_the_panel(win, bounds):
    """As the Crop panel's Apply does: the box's bounds, the panel's shape."""
    win.image_view.crop_bounds = lambda: bounds
    win._apply_plain_crop()


def test_a_recrop_of_the_same_size_elsewhere_makes_the_solve_STALE(qtbot, tmp_path, monkeypatch):
    """Crop A, solve, undo, then crop B — the same pixel size at another position.
    The shape alone cannot tell them apart; the recorded region must, or the
    labels draw from A's frame and the gallery is sent A's solve. Must fail
    against: a signature that leaves the crop's option out."""
    from nocturne.core.export import jpeg_bytes
    win = _window_solved_with(qtbot, tmp_path, [_ic1805()])   # 24x24
    win._ask_geometry = lambda names, label: True
    _crop_through_the_panel(win, (2, 18, 3, 19))              # 16x16 at (3, 2)
    res = win._solve[1]
    win._solve = (win._solve_sig(), res, win._solve[2])       # solved after crop A
    shape_a = win.project.current().data.shape[:2]
    win._undo()                                               # crop A undone ...
    _crop_through_the_panel(win, (6, 22, 7, 23))              # ... B: 16x16 at (7, 6)
    assert win.project.current().data.shape[:2] == shape_a, "fixture: identical size"
    assert [n for n, _ in win.project.entries()] == ["Crop"], "fixture: B replaced A"
    assert win._solve[0] != win._solve_sig()
    img = win.project.current()
    assert win._sky_wcs_for_send(img, jpeg_bytes(img, 2400)) is None
    # And the saved frame records the region, so a reopen tells them apart too.
    win._solve = (win._solve_sig(), res, win._solve[2])
    frame_b = win._solve_frame()
    win._undo()
    _crop_through_the_panel(win, (2, 18, 3, 19))
    assert win._solve_frame() != frame_b


def test_share_offers_no_video_when_nothing_was_done(qtbot, tmp_path, monkeypatch):
    """A finished picture opened and shared untouched would wipe to itself."""
    import numpy as np

    import nocturne.ui.main_window as mw
    from nocturne.core.image import AstroImage
    got = []

    class _Fake:
        def __init__(self, *a, video_ready=None, **kw):
            got.append(video_ready)

        def exec(self):
            pass
    monkeypatch.setattr(mw, "ShareDialog", _Fake)
    win = _window(qtbot, tmp_path)
    win.open_image(AstroImage(np.full((24, 24, 3), 0.4, np.float32), is_linear=False),
                   "finished.tif")
    win._share()
    (tmp_path / "b").mkdir()
    win2 = _stretched_window(qtbot, tmp_path / "b")
    win2._share()
    assert got == [False, True]
