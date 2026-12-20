"""Signature on the Export step: TIFF/PNG files and the canvas.

The rule: preview equals export, and with the signature OFF no export changes.
The OFF guard is a set of SHA-256s captured from the code as it stood BEFORE
the signature existed (Task 6 step 1); see BASELINE below.
"""
import hashlib

import numpy as np
import pytest

pytest.importorskip("PySide6")
from PIL import Image  # noqa: E402

from nocturne.core.image import AstroImage  # noqa: E402
from nocturne.history.project import Project  # noqa: E402
from nocturne.ui import file_dialogs  # noqa: E402
from nocturne.ui.main_window import MainWindow  # noqa: E402


def _linear_rgb() -> np.ndarray:
    rng = np.random.default_rng(7)
    yy, xx = np.mgrid[:60, :80]
    lin = np.full((60, 80, 3), 0.02) + rng.normal(0, 0.003, (60, 80, 3))
    lin[..., 0] += 0.01 * xx / 80
    for cy, cx in ((15, 20), (40, 60)):
        lin += (0.6 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / 4.0))[..., None] * [1.0, 0.8, 0.6]
    return np.clip(lin, 0, 1).astype(np.float32)


def _stretched_rgb() -> np.ndarray:
    return (np.random.default_rng(3).random((60, 80, 3)) * 0.8 + 0.1).astype(np.float32)


def _mono() -> np.ndarray:
    return (np.random.default_rng(5).random((60, 80)) * 0.8 + 0.1).astype(np.float32)


def _window(qtbot, tmp_path, img, *, linked=True):
    win = MainWindow(settings_path=str(tmp_path / "s.json"), check_updates=False, telemetry=False)
    win._async_enabled = False
    qtbot.addWidget(win)
    win._source_label = "x.fits"
    win.project = Project(img, str(tmp_path / "cache"))
    win._view_linked = linked
    return win


def _save_to(monkeypatch, path):
    monkeypatch.setattr(file_dialogs, "save_file", lambda *a, **k: (str(path), ""))


def export(win, monkeypatch, path, fmt, space="sRGB"):
    _save_to(monkeypatch, path)
    win.export_final(fmt, space)
    return str(path)


def _solved(win):
    """A solved picture whose annotation primitives are one fixed marker, so a
    burned PNG is deterministic and does not depend on a catalogue."""
    from nocturne.core.annotation_layout import Marker
    class _Res:                      # FITS export reads res.wcs.to_header()
        class wcs:
            to_header = staticmethod(lambda: {})

    win._go_to_id("export")
    win._solve = (win._solve_sig(), _Res, [])
    win._annotation_primitives = lambda *a, **k: [Marker(10.0, 10.0, "star", "#5cff5c")]
    win._rebuild_panel()
    win._panel.set_burn_available(True)


def export_all(win, monkeypatch, folder, *, burn=False):
    """Every format once; {label: bytes}."""
    out = {}
    folder.mkdir(exist_ok=True)
    out["tiff"] = open(export(win, monkeypatch, folder / "a.tiff", "TIFF (16-bit)"), "rb").read()
    out["png"] = open(export(win, monkeypatch, folder / "a.png", "PNG"), "rb").read()
    out["fits"] = open(export(win, monkeypatch, folder / "a.fits", "FITS"), "rb").read()
    if burn:
        win._panel.burn_annotations.setChecked(True)
        out["png_burn"] = open(export(win, monkeypatch, folder / "b.png", "PNG"), "rb").read()
        win._panel.burn_annotations.setChecked(False)
    win._split_tagged = lambda src: (AstroImage(src.data * 0.7, is_linear=False, metadata={}),
                                     AstroImage(src.data * 0.3, is_linear=False, metadata={}), "test")
    split = folder / "split"
    split.mkdir(exist_ok=True)
    monkeypatch.setattr(file_dialogs, "choose_folder", lambda *a, **k: str(split))
    win.export_final("Starless + Stars (two TIFFs)", "sRGB")
    out["layers_starless"] = open(split / "starless.tif", "rb").read()
    out["layers_stars"] = open(split / "stars.tif", "rb").read()
    return out


# SHA-256 of every export with the signature OFF, captured with the code as it
# stood BEFORE Task 6 touched anything (fixtures above, `_solved` window, burn
# on). The bytes are deterministic (two runs, two processes), so whole-file
# hashes are pinned; if a library bump ever changes an encoder, this fails and
# the next step is to compare decoded pixels + ICC + tags, not to re-pin blind.
BASELINE = {
    "linear": {
        "tiff": "47c18a08594126372704939f0fa39f02ea267abc1ee1aa421fff51d1f68fca38",
        "png": "dea8dcf0cf33bf5893334ef781379ef6e0e94a4fa943168ef3d8df810746ec87",
        "fits": "455442c54e6e8cb4257b8ad2c01325da79c0b92ae0d3783afd8d30a957f03885",
        "png_burn": "9bc694c1cd5ffdf142fd732daaac30247894ba8d0342519e8a3d4c0ba24a7ce2",
        "layers_starless": "80e54fec639d338b5bf65b4f6c4e661cef87d53cae32a28e32b663b3ce2a2fff",
        "layers_stars": "b4686d9f234dff2f00c9206f154cb48ba45c7cefbcff2c449f0489b44813f66a",
    },
    "stretched": {
        "tiff": "226de934c6f4407ce17507a6eb3529cbcef25a93661e1e0f8515318d290a499b",
        "png": "f1cfc5bcacb4efe42f3681c9885438b87f30e82358bb22b21994b2f910240217",
        "fits": "8e6338f6605f7f3f959e999d8283b31b96e9e2248baad7e31ed30a9f865e672f",
        "png_burn": "5db568ffbe5e6404d901ee46560f5f50b94ddab8824c8e7c64df4ef2659644f9",
        "layers_starless": "4ff198e3746ca897d9430916b2b5163379040de1252332bd1a0e857a5ae8965d",
        "layers_stars": "120198427ad0c68d1cc4534bfea6c2554449103fde6b3961b101675ba417123e",
    },
}


def _sha(d):
    return {k: hashlib.sha256(v).hexdigest() for k, v in d.items()}


def _fixture(name):
    return AstroImage(_linear_rgb() if name == "linear" else _stretched_rgb(),
                      is_linear=(name == "linear"), metadata={})


def _sig_png(tmp_path, size=(40, 12), rgb=(255, 255, 255), a=255):
    p = tmp_path / "mark.png"
    Image.new("RGBA", size, (*rgb, a)).save(p)
    return str(p)


def _sign(win, png, *, place="tl", size=0.4, opacity=0.85, details=False):
    """Signature ON for the open picture, set up the way the user would: the
    settings hold the PNG, the switch is the per-picture state."""
    s = win.settings
    s.signature_path, s.signature_place = png, place
    s.signature_size, s.signature_opacity, s.signature_details = size, opacity, details
    win._go_to_id("export")
    win._signature_on = True
    win._rebuild_panel()
    assert win._panel.signature_controls.is_on(), "fixture: the switch is on"


def _layer(win):
    img = win.project.current()
    return win._signature_layer(img.data.shape, img.metadata)


def _box(layer):
    h, w = layer.rgba.shape[:2]
    return slice(layer.y, layer.y + h), slice(layer.x, layer.x + w)


@pytest.mark.parametrize("name", ["linear", "stretched"])
def test_signature_off_bytes_identical_all_formats(qtbot, tmp_path, monkeypatch, name):
    win = _window(qtbot, tmp_path, _fixture(name))
    _solved(win)
    got = _sha(export_all(win, monkeypatch, tmp_path / "o", burn=True))
    assert got == BASELINE[name]


@pytest.mark.parametrize("name", ["linear", "stretched"])
def test_signature_on_changes_only_tiff_and_png(qtbot, tmp_path, monkeypatch, name):
    """FITS and both Layers files are byte-identical to the baseline with the
    signature ON; TIFF and PNG (plain and burned) are not."""
    win = _window(qtbot, tmp_path, _fixture(name))
    _solved(win)
    _sign(win, _sig_png(tmp_path))
    got = _sha(export_all(win, monkeypatch, tmp_path / "o", burn=True))
    for k in ("fits", "layers_starless", "layers_stars"):
        assert got[k] == BASELINE[name][k], f"{k} must never be signed"
    for k in ("tiff", "png", "png_burn"):
        assert got[k] != BASELINE[name][k], f"{k} should carry the signature"


@pytest.mark.parametrize("name", ["linear", "stretched"])
def test_signed_tiff_and_png_outside_box_unchanged(qtbot, tmp_path, monkeypatch, name):
    import tifffile
    win = _window(qtbot, tmp_path, _fixture(name))
    plain_t = tifffile.imread(export(win, monkeypatch, tmp_path / "p.tiff", "TIFF (16-bit)"))
    plain_p = np.array(Image.open(export(win, monkeypatch, tmp_path / "p.png", "PNG")))
    _sign(win, _sig_png(tmp_path))
    box = _box(_layer(win))
    for plain, path, fmt in ((plain_t, tmp_path / "s.tiff", "TIFF (16-bit)"),
                             (plain_p, tmp_path / "s.png", "PNG")):
        signed = export(win, monkeypatch, path, fmt)
        signed = tifffile.imread(signed) if fmt.startswith("TIFF") else np.array(Image.open(signed))
        assert signed.shape == plain.shape and signed.dtype == plain.dtype
        mask = np.ones(plain.shape[:2], bool)
        mask[box] = False
        assert np.array_equal(signed[mask], plain[mask]), f"{fmt}: pixels outside the box moved"
        assert not np.array_equal(signed[box], plain[box]), f"{fmt}: the box was not signed"


@pytest.mark.parametrize("name", ["linear", "stretched"])
def test_signed_box_matches_layer_blend(qtbot, tmp_path, monkeypatch, name):
    """The expectation is written out by hand (a*src + (1-a)*base), from the
    canvas's own display_data, not by calling blend_box."""
    import tifffile
    from nocturne.core.export import display_data
    win = _window(qtbot, tmp_path, _fixture(name))
    _sign(win, _sig_png(tmp_path, rgb=(200, 120, 40), a=200), opacity=0.7)
    layer = _layer(win)
    box = _box(layer)
    base = display_data(win.project.current(), linked=True)[box]
    a = layer.rgba[..., 3:4]
    want = layer.rgba[..., :3] * a + base * (1 - a)
    assert float(a.max()) == pytest.approx(200 / 255 * 0.7, abs=0.01), "fixture: alpha reaches the layer"
    t = tifffile.imread(export(win, monkeypatch, tmp_path / "s.tiff", "TIFF (16-bit)"))[box] / 65535
    assert np.abs(t - want).max() <= 1.5 / 65535
    p = np.array(Image.open(export(win, monkeypatch, tmp_path / "s.png", "PNG")))[box] / 255
    assert np.abs(p - want).max() <= 0.51 / 255 + 1e-6


@pytest.mark.parametrize("name", ["linear", "stretched"])
def test_prophoto_tiff_box_matches_srgb_preview(qtbot, tmp_path, monkeypatch, name):
    import tifffile
    from nocturne.core.colour import convert
    win = _window(qtbot, tmp_path, _fixture(name))
    _sign(win, _sig_png(tmp_path, rgb=(220, 90, 30)), opacity=0.9)
    box = _box(_layer(win))
    srgb = tifffile.imread(export(win, monkeypatch, tmp_path / "s.tiff", "TIFF (16-bit)", "sRGB")) / 65535
    pro = tifffile.imread(export(win, monkeypatch, tmp_path / "p.tiff", "TIFF (16-bit)", "ProPhoto RGB")) / 65535
    back = convert(pro.astype(np.float32), "sRGB", frm="ProPhoto RGB")
    assert np.abs(back[box] - srgb[box]).max() <= 1 / 255
    assert np.abs(pro[box] - srgb[box]).max() > 0.02, "fixture: the two spaces really encode differently"


def test_canvas_overlay_equals_export_at_100(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    plain = np.array(Image.open(export(win, monkeypatch, tmp_path / "p0.png", "PNG")))
    _sign(win, _sig_png(tmp_path, rgb=(220, 90, 30), a=230), opacity=0.8)
    win._refresh()                       # the canvas paints the picture
    view = win.image_view
    assert view._signature_item is not None, "the overlay is on the canvas"
    h, w = win.project.current().data.shape[:2]
    canvas = QImage(w, h, QImage.Format.Format_RGB888)
    canvas.fill(0)
    p = QPainter(canvas)
    view.scene().render(p, QRectF(0, 0, w, h), QRectF(0, 0, w, h))   # 100 %: one scene px per pixel
    p.end()
    stride = canvas.bytesPerLine()
    shown = np.frombuffer(canvas.constBits(), np.uint8, count=stride * h).reshape(h, stride)[:, :w * 3].reshape(h, w, 3)
    layer = _layer(win)
    box = _box(layer)
    out = np.array(Image.open(export(win, monkeypatch, tmp_path / "s.png", "PNG")))
    diff = np.abs(shown[box].astype(int) - out[box].astype(int)).max()
    assert diff <= 2, f"canvas box is {diff}/255 off the exported PNG box"
    assert np.abs(out[box].astype(int) - plain[box].astype(int)).max() > 20, "fixture: the box differs visibly"


def test_overlay_follows_the_step_the_format_and_the_switch(qtbot, tmp_path):
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    assert win.image_view._signature_item is None
    _sign(win, _sig_png(tmp_path))
    view = win.image_view
    assert view._signature_item is not None
    old = view._signature_item
    win._panel.signature_controls._place.setCurrentText("br")   # a place click: the canvas follows at once
    assert view._signature_item is not None and view._signature_item is not old
    win._panel.format_box.setCurrentText("FITS")
    assert view._signature_item is None, "FITS is never signed, so nothing is previewed"
    ctl = win._panel.signature_controls
    assert not ctl.isHidden() and not ctl._switch.isEnabled(), "greyed, not gone"
    assert not win._panel.options_card.isHidden()
    assert "FITS" in ctl._note.text()
    assert not ctl._switch.isChecked() and ctl.is_on()
    win._rebuild_panel()                       # e.g. Settings OK while on FITS
    assert win._panel.format_box.currentText() == "FITS", "the format survives the rebuild"
    ctl = win._panel.signature_controls
    assert win._signature_on and ctl.is_on() and not ctl._switch.isChecked(), \
        "the choice survives a rebuild on FITS, still shown off"
    win._panel.format_box.setCurrentText("PNG")
    assert ctl._switch.isChecked() and view._signature_item is not None
    win._panel.format_box.setCurrentText("PNG")
    assert view._signature_item is not None
    win._panel.format_box.setCurrentText("Starless + Stars (two TIFFs)")
    assert view._signature_item is None
    win._panel.format_box.setCurrentText("TIFF (16-bit)")
    win._go_to_id("levels")
    assert view._signature_item is None, "leaving Export clears it"
    win._go_to_id("export")
    assert view._signature_item is not None and win._panel.signature_controls.is_on()
    win._panel.signature_controls._switch.click()            # off
    assert view._signature_item is None and win._signature_on is False


def test_no_signature_on_fits_or_layers(qtbot, tmp_path, monkeypatch):
    import tifffile
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path))
    off_fits = open(export(win, monkeypatch, tmp_path / "a.fits", "FITS"), "rb").read()
    win._signature_on = False
    win._rebuild_panel()
    again = open(export(win, monkeypatch, tmp_path / "b.fits", "FITS"), "rb").read()
    assert off_fits == again
    win._signature_on = True
    win._rebuild_panel()
    win._split_tagged = lambda src: (AstroImage(src.data * 0.7, is_linear=False, metadata={}),
                                     AstroImage(src.data * 0.3, is_linear=False, metadata={}), "test")
    out = tmp_path / "L"
    out.mkdir()
    monkeypatch.setattr(file_dialogs, "choose_folder", lambda *a, **k: str(out))
    win.export_final("Starless + Stars (two TIFFs)", "sRGB")
    sl = tifffile.imread(out / "starless.tif")
    from nocturne.core.export import _to_uint
    assert np.array_equal(sl, _to_uint(win.project.current().data * 0.7, 16)), "Layers carry no signature"


def test_annotations_paint_over_signature(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _solved(win)
    _sign(win, _sig_png(tmp_path, a=255), opacity=0.85)
    box = _box(_layer(win))
    signed = np.array(Image.open(export(win, monkeypatch, tmp_path / "s.png", "PNG"))).astype(int)
    win._panel.burn_annotations.setChecked(True)
    burned = np.array(Image.open(export(win, monkeypatch, tmp_path / "b.png", "PNG"))).astype(int)
    assert burned.shape == signed.shape
    changed = np.any(burned != signed, axis=2)
    ys, xs = np.nonzero(changed)
    assert ys.size, "fixture: the marker was painted"
    assert ((ys >= box[0].start) & (ys < box[0].stop) & (xs >= box[1].start) & (xs < box[1].stop)).any(), \
        "fixture: the marker sits over the signature"
    # On TOP means: the burned file is the annotation painted onto the SIGNED
    # picture. Painted the other way round (signature over the marker) the
    # marker would be veiled by the mark and the pixels would differ.
    from PySide6.QtGui import QImage
    from nocturne.ui.annotation_render import paint_annotations
    h, w = signed.shape[:2]
    qi = QImage(np.ascontiguousarray(signed.astype(np.uint8)).data, w, h, w * 3,
                QImage.Format.Format_RGB888).copy()
    paint_annotations(qi, win._annotation_primitives(), (h, w))
    stride = qi.bytesPerLine()
    want = np.frombuffer(qi.constBits(), np.uint8, count=stride * h).reshape(h, stride)[:, :w * 3].reshape(h, w, 3)
    assert np.abs(burned - want.astype(int)).max() <= 1
    # ... and the signature is still there beside the marker: the burned file
    # differs from the signed one only where the marker was painted.
    assert (burned[~changed] == signed[~changed]).all()


def test_missing_png_exports_unsigned_with_note(qtbot, tmp_path, monkeypatch):
    import os
    from nocturne.ui.signature_controls import NOTE_MISSING
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _solved(win)
    mark = _sig_png(tmp_path)
    _sign(win, mark)
    os.remove(mark)
    got = export(win, monkeypatch, tmp_path / "m.tiff", "TIFF (16-bit)")
    assert "Export failed" not in win._warning.text()
    assert hashlib.sha256(open(got, "rb").read()).hexdigest() == BASELINE["stretched"]["tiff"]
    ctl = win._panel.signature_controls
    assert ctl._note.text() == NOTE_MISSING and not ctl._note.isHidden()
    assert not ctl.is_on() and win._signature_on is False
    assert win.image_view._signature_item is None
    assert win._last_export is not None, "the export itself succeeded"


def test_mono_tiff_stays_single_channel(qtbot, tmp_path, monkeypatch):
    import tifffile
    img = AstroImage(_mono(), is_linear=False, metadata={})
    win = _window(qtbot, tmp_path, img)
    plain = tifffile.imread(export(win, monkeypatch, tmp_path / "p.tiff", "TIFF (16-bit)"))
    _sign(win, _sig_png(tmp_path, rgb=(255, 255, 255)), opacity=1.0)
    signed = tifffile.imread(export(win, monkeypatch, tmp_path / "s.tiff", "TIFF (16-bit)"))
    assert signed.ndim == 2 and signed.shape == plain.shape
    box = _box(_layer(win))
    assert signed[box].mean() > plain[box].mean() + 1000, "white mark lifted the box"
    mask = np.ones(plain.shape, bool)
    mask[box] = False
    assert np.array_equal(signed[mask], plain[mask])


def test_switch_off_for_new_picture_kept_across_rebuild(qtbot, tmp_path):
    from tests.ui.test_main_window import _make_fits
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path))
    win._rebuild_panel()
    assert win._panel.signature_controls.is_on() and win._signature_on
    win._go_to_id("levels")
    win._go_to_id("export")
    assert win._panel.signature_controls.is_on(), "kept across leaving and returning"
    # A new picture starts OFF; the PNG and the other settings stay.
    path = _make_fits(tmp_path)
    win.open_fits(path)
    assert win._signature_on is False
    assert win.image_view._signature_item is None
    win._go_to_id("export")
    assert not win._panel.signature_controls.is_on()
    assert win.settings.signature_path.endswith("mark.png"), "the PNG itself is remembered"


def test_signature_kept_across_a_new_history_version(qtbot, tmp_path, monkeypatch):
    from tests.ui.test_main_window import _make_fits
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    win.open_fits(_make_fits(tmp_path))
    win._go_to_id("stretch")
    _sign(win, _sig_png(tmp_path))
    win.apply_current(0.6)                       # a new version of the same picture
    win._go_to_id("export")
    assert win._signature_on and win._panel.signature_controls.is_on()


def test_share_edits_reach_the_export_panel_and_canvas(qtbot, tmp_path, monkeypatch):
    """Settings changed from Share (its Settings link) reach the live panel and
    canvas after Share closes: they must show what Export... would write."""
    from PySide6.QtCore import QObject
    from nocturne.ui import main_window as mw
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path), size=0.2)
    before = win._panel.signature_controls.spec()
    old = win.image_view._signature_item
    old_pos = (old.pos().x(), old.pos().y())

    class _Dlg(QObject):
        def __init__(self, *a, **k):
            super().__init__()
        def exec(self):
            win.settings.signature_size = 0.3
            win.settings.signature_place = "bl"
        def deleteLater(self):
            pass

    monkeypatch.setattr(mw, "ShareDialog", _Dlg)
    win._open_share(np.zeros((60, 80, 3), np.uint8), {}, None, None, True)
    ctl = win._panel.signature_controls
    assert ctl.spec() != before and ctl.spec().size == 0.3 and ctl.spec().place == "bl"
    assert ctl._place.currentText() == "bl", "the controls show the new default"
    shown = win.image_view._signature_item
    assert shown is not None and shown is not old
    assert (shown.pos().x(), shown.pos().y()) != old_pos, "the canvas moved with it"
    layer = _layer(win)
    assert (shown.pos().x(), shown.pos().y()) == (layer.x, layer.y)
    assert shown.pixmap().width() == layer.rgba.shape[1]
    assert shown.pixmap().height() == layer.rgba.shape[0]


def test_leaving_export_clears_the_overlay_by_the_stage_guard(qtbot, tmp_path):
    """The stage test alone, without the panel rebuild: the controls are put
    back by hand after leaving, and the overlay must still not come back."""
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path))
    ctl = win._panel.signature_controls
    panel = win._panel
    assert win.image_view._signature_item is not None
    win._go_to_id("levels")
    win._panel = panel                       # the Export panel still "current"
    win._sync_signature_overlay()
    assert win.image_view._signature_item is None, "not on the Export step: no overlay"
    assert ctl.is_on()


def test_mono_canvas_box_is_grey_like_the_file(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    img = AstroImage(_mono(), is_linear=False, metadata={})
    win = _window(qtbot, tmp_path, img)
    _sign(win, _sig_png(tmp_path, rgb=(220, 90, 30), a=255), opacity=1.0)
    win._refresh()
    view = win.image_view
    assert view._signature_item is not None
    h, w = win.project.current().data.shape[:2]
    canvas = QImage(w, h, QImage.Format.Format_RGB888)
    canvas.fill(0)
    p = QPainter(canvas)
    view.scene().render(p, QRectF(0, 0, w, h), QRectF(0, 0, w, h))
    p.end()
    stride = canvas.bytesPerLine()
    shown = np.frombuffer(canvas.constBits(), np.uint8, count=stride * h).reshape(h, stride)[:, :w * 3].reshape(h, w, 3)
    box = _box(_layer(win))
    out = np.array(Image.open(export(win, monkeypatch, tmp_path / "m.png", "PNG")))
    if out.ndim == 3:
        assert np.array_equal(out[..., 0][box], out[..., 1][box]), "the file box is grey"
        out = out[..., 0]
    sh = shown[box].astype(int)
    assert np.abs(sh[..., 0] - sh[..., 1]).max() <= 1, "the canvas box is grey too"
    assert np.abs(sh[..., 0] - out[box].astype(int)).max() <= 2


def test_corrupt_png_turns_the_switch_off_on_canvas_and_export(qtbot, tmp_path, monkeypatch):
    from nocturne.ui.signature_controls import NOTE_MISSING
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    mark = _sig_png(tmp_path)
    _sign(win, mark)
    open(mark, "wb").write(b"not a png")
    got = export(win, monkeypatch, tmp_path / "c.tiff", "TIFF (16-bit)")
    assert "Export failed" not in win._warning.text()
    assert hashlib.sha256(open(got, "rb").read()).hexdigest() == BASELINE["stretched"]["tiff"]
    ctl = win._panel.signature_controls
    assert ctl._note.text() == NOTE_MISSING and not ctl.is_on()
    assert win._signature_on is False and win.image_view._signature_item is None


def test_corrupt_png_is_noted_on_the_preview_too(qtbot, tmp_path):
    from nocturne.ui.signature_controls import NOTE_MISSING
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    mark = _sig_png(tmp_path)
    _sign(win, mark)
    open(mark, "wb").write(b"not a png")
    win._sync_signature_overlay()
    ctl = win._panel.signature_controls
    assert not ctl.is_on() and ctl._note.text() == NOTE_MISSING
    assert win._signature_on is False and win.image_view._signature_item is None


def test_the_window_stores_its_signature_beside_its_settings(qtbot, tmp_path):
    import os
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    assert win._signature_dir == os.path.join(str(tmp_path), "signature")
    assert win._signature_dir.startswith(str(tmp_path))


def test_switching_on_scrolls_the_signature_block_into_view(qtbot, tmp_path):
    """At 1280×800 the block opened below the fold: the switch moved and nothing
    else visibly did (real-picture run, 2026-12-06)."""
    from tests.ui.test_main_window import _make_fits
    win = MainWindow(settings_path=str(tmp_path / "s.json"), check_updates=False, telemetry=False)
    win._async_enabled = False
    qtbot.addWidget(win)
    win.open_fits(_make_fits(tmp_path))
    win.settings.signature_path = _sig_png(tmp_path)
    win.resize(1280, 800)
    win.show()
    win._go_to_id("export")
    scroll = win._side.scroll
    bar = scroll.verticalScrollBar()
    ctl = win._panel.signature_controls
    qtbot.waitUntil(ctl.isVisible)

    def bottom():
        return ctl.mapTo(scroll.widget(), ctl.rect().bottomLeft()).y()

    bar.setValue(0)
    ctl._switch.setChecked(True)
    assert ctl.is_on(), "fixture: a stored PNG, so no picker"
    qtbot.waitUntil(lambda: bottom() > scroll.viewport().height())   # precondition: it IS below the fold
    qtbot.waitUntil(lambda: bottom() <= bar.value() + scroll.viewport().height(), timeout=2000)


def test_place_override_is_per_picture(qtbot, tmp_path):
    from tests.ui.test_main_window import _make_fits
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path), place="br")
    win._panel.signature_controls._place.setCurrentText("tl")
    assert win._signature_place == "tl" and _layer(win).x < 10
    assert win.settings.signature_place == "br", "the default is untouched"
    win._go_to_id("levels")
    win._go_to_id("export")
    assert win._panel.signature_controls.spec().place == "tl", "kept across a rebuild"
    win.open_fits(_make_fits(tmp_path))
    assert win._signature_place is None, "a new picture starts on the default"


def test_settings_ok_updates_in_place_and_the_canvas_follows(qtbot, tmp_path, monkeypatch):
    from nocturne.ui import main_window as mw
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path), place="tl", size=0.2)
    held = win.settings
    old = win.image_view._signature_item
    seen = {}

    class _Dlg:
        def __init__(self, settings, parent=None, **k):
            seen.update(k, parent=parent)
            self._s = settings
        def exec(self):
            return True
        def result_settings(self):
            import dataclasses
            return dataclasses.replace(self._s, signature_size=0.3)

    monkeypatch.setattr(mw, "SettingsDialog", _Dlg)
    win._open_settings(tab="Signature")
    assert seen["tab"] == "Signature" and seen["signature_dir"] == win._signature_dir
    assert win.settings is held and held.signature_size == 0.3, "amended in place"
    assert win._panel.signature_controls.is_on(), "the switch survives the rebuild"
    shown = win.image_view._signature_item
    assert shown is not None and shown.pixmap().width() != old.pixmap().width()
    layer = _layer(win)
    assert shown.pixmap().width() == layer.rgba.shape[1], "the canvas is the 0.3 layer"
    assert win._panel.signature_controls.spec().size == 0.3


def test_export_choices_survive_a_rebuild_in_place(qtbot, tmp_path):
    """The Settings link rebuilds the panel on OK: PNG, or TIFF in Adobe RGB,
    must not quietly become TIFF + sRGB (review of ae89d11d)."""
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path))
    win._panel.space_box.setCurrentText("Adobe RGB")
    assert win._panel.space_box.currentText() == "Adobe RGB", "fixture: offered for TIFF"
    win._rebuild_panel()
    assert win._panel.format_box.currentText() == "TIFF (16-bit)"
    assert win._panel.space_box.currentText() == "Adobe RGB"
    win._panel.format_box.setCurrentText("PNG")
    win._rebuild_panel()
    assert win._panel.format_box.currentText() == "PNG"
    win._go_to_id("levels")
    win._go_to_id("export")
    assert win._panel.format_box.currentText() == "TIFF (16-bit)", \
        "arriving at Export afresh still starts on the default"


def test_export_settings_link_opens_signature_tab(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, _fixture("stretched"))
    _sign(win, _sig_png(tmp_path))
    calls = []
    monkeypatch.setattr(win, "_open_settings", lambda **k: calls.append(k))
    win._panel.signature_controls._hint.linkActivated.emit("settings")
    assert calls == [], "deferred: the panel is rebuilt on OK"
    qtbot.waitUntil(lambda: calls == [{"tab": "Signature"}], timeout=2000)

