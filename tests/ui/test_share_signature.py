import numpy as np
import pytest
from PIL import Image

pytest.importorskip("PySide6")
from PySide6.QtGui import QImage  # noqa: E402

from nocturne.core.signature import SignatureSpec  # noqa: E402
from nocturne.core.plate import PlateText  # noqa: E402
from nocturne.settings import Settings  # noqa: E402
from nocturne.ui.share_dialog import ShareDialog  # noqa: E402
from nocturne.ui.share_render import compose_share  # noqa: E402


def _png(tmp_path):
    p = tmp_path / "sig.png"
    Image.new("RGBA", (40, 12), (255, 255, 255, 255)).save(p)
    return str(p)


def _arr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h = img.width(), img.height()
    buf = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())
    return buf[:, :3 * w].reshape(h, w, 3).copy()


def _frame(h=400, w=600):
    a = np.zeros((h, w, 3), np.uint8)
    a[..., 0] = np.linspace(20, 120, w, dtype=np.uint8)[None, :]
    a[..., 1] = 40
    a[..., 2] = np.linspace(10, 90, h, dtype=np.uint8)[:, None]
    return a


def _changed_box(a, b):
    ys, xs = np.nonzero((a != b).any(axis=2))
    return (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)


def _dlg(qtbot, tmp_path, **s):
    st = Settings(handle="me", signature_path=_png(tmp_path), **s)
    d = ShareDialog(_frame(), {"target": "NGC 7000"}, st)
    qtbot.addWidget(d)
    return d, st


CROP = (0, 400, 0, 600)


def test_compose_without_signature_unchanged(qapp):
    f = _frame()
    plain = compose_share(f, CROP, "", longest_edge=300)
    none = compose_share(f, CROP, "", longest_edge=300, signature=None)
    assert np.array_equal(_arr(plain), _arr(none))
    # and with a plate
    plate = PlateText("NGC 7000", "", "")
    assert np.array_equal(_arr(compose_share(f, CROP, plate, longest_edge=300)),
                          _arr(compose_share(f, CROP, plate, longest_edge=300, signature=None)))


def test_signature_touches_only_its_box(qapp, tmp_path):
    f = _frame()
    spec = SignatureSpec(path=_png(tmp_path), place="br", size=0.2, opacity=1.0)
    base = _arr(compose_share(f, CROP, "", longest_edge=None))
    signed = _arr(compose_share(f, CROP, "", longest_edge=None, signature=(spec, "")))
    x0, y0, x1, y1 = _changed_box(base, signed)
    assert x1 > 600 // 2 and y1 > 400 // 2          # bottom right
    assert signed[y0:y1, x0:x1].max() == 255


def test_preview_and_file_signature_same_relative_box(qapp, tmp_path):
    f = _frame(800, 1200)
    spec = SignatureSpec(path=_png(tmp_path), place="br", size=0.2, opacity=1.0)
    crop = (0, 800, 0, 1200)
    ratios = []
    for edge in (300, 1200):
        base = _arr(compose_share(f, crop, "", longest_edge=edge))
        signed = _arr(compose_share(f, crop, "", longest_edge=edge, signature=(spec, "")))
        x0, y0, x1, y1 = _changed_box(base, signed)
        w = base.shape[1]
        ratios.append((x0, x1, w))
    (a0, a1, aw), (b0, b1, bw) = ratios
    assert abs(a0 / aw * bw - b0) <= 1 and abs(a1 / aw * bw - b1) <= 1


def test_signature_under_plate_order(qapp, tmp_path):
    """The plate is drawn after: where plate text and signature overlap the
    plate's pixels win, so the result equals plate-over-signed-base."""
    f = _frame()
    spec = SignatureSpec(path=_png(tmp_path), place="br", size=0.25, opacity=1.0)
    plate = PlateText("NGC 7000", "North America", "me")
    both = _arr(compose_share(f, CROP, plate, longest_edge=None, signature=(spec, "")))
    # reference: sign first (no plate), then draw the plate on that image
    from nocturne.ui.plate_render import draw_plate
    from nocturne.ui.share_render import _sign, qimage_from_rgb8
    from nocturne.core.presets import preset_by_name
    ref = draw_plate(_sign(qimage_from_rgb8(f), spec, ""), plate, preset_by_name("Scrim"))
    assert np.array_equal(both, _arr(ref))
    # and it is NOT the reverse order
    rev = _sign(draw_plate(qimage_from_rgb8(f), plate, preset_by_name("Scrim")), spec, "")
    assert not np.array_equal(both, _arr(rev))


def test_share_switch_starts_off_settings_shared(qtbot, tmp_path):
    st = Settings(handle="me", signature_path=_png(tmp_path), signature_place="tl",
                  signature_size=0.2)
    d = ShareDialog(_frame(), {}, st)
    qtbot.addWidget(d)
    assert not d._signature.is_on()
    assert d._snapshot()[-1] is None
    d._signature.set_on(True)
    spec, _ = d._snapshot()[-1]
    assert (spec.path, spec.place, spec.size) == (st.signature_path, "tl", 0.2)


def test_dialog_snapshot_signs_the_composed_image(qtbot, tmp_path):
    d, _ = _dlg(qtbot, tmp_path)
    d._signature.set_on(True)
    plain = d._compose(d._snapshot())
    d._signature.set_on(False)
    unsigned = d._compose(d._snapshot())
    assert not np.array_equal(_arr(plain), _arr(unsigned))


def test_plate_corner_disables_place_and_moves(qtbot, tmp_path):
    d, st = _dlg(qtbot, tmp_path, signature_place="br")
    d._signature.set_on(True)
    d._set_caption(True)
    d._anchor_box.setCurrentIndex(d._anchor_box.findData("bottom-right"))
    d._refresh_preview()
    assert d._signature.spec().place != "br"        # moved off the plate's corner
    assert st.signature_place == "br"               # the saved choice untouched
    d._set_caption(False)                           # plate off: place free again
    assert d._signature.spec().place == "br"


@pytest.mark.parametrize("treatment", ["scrim", "band", "shadow"])
@pytest.mark.parametrize("credit", ["me", "A very long credit line that has to wrap across the picture twice " * 2])
def test_plate_and_signature_rects_disjoint(qtbot, tmp_path, treatment, credit):
    from nocturne.core.signature import signature_box
    from nocturne.ui.plate_render import ANCHORS, last_layout, plate_footprint
    d, _ = _dlg(qtbot, tmp_path, signature_place="br", signature_size=0.12)
    d._signature.set_on(True)
    d._credit_edit.setText(credit)
    d._treatment_box.setCurrentIndex(d._treatment_box.findData(treatment))
    for anchor, _l in ANCHORS:
        d._anchor_box.setCurrentIndex(d._anchor_box.findData(anchor))
        d._refresh_preview()
        snap = d._snapshot()
        img = d._compose(snap)
        spec, _t = snap[-1]
        sx, sy, sw, sh = signature_box(img.width(), img.height(), spec, 40 / 12, 0)
        # the rectangle the plate really covers, from the pixels it changed
        d._signature.set_on(False)
        with_plate = _arr(d._compose(d._snapshot()))
        d._set_caption(False)
        bare = _arr(d._compose(d._snapshot()))
        d._set_caption(True)
        d._signature.set_on(True)
        changed = (with_plate != bare).any(axis=2)
        if treatment == "scrim":                 # a soft gradient: only the block itself is a promise
            lay = last_layout()
            changed = np.zeros_like(changed)
            changed[int(lay["block_top"]):int(lay["block_top"] + lay["block_height"]),
                    int(lay["block_left"]):int(lay["block_left"] + lay["block_width"])] = True
        sig_hit = changed[sy:sy + sh, sx:sx + sw].any()
        assert not sig_hit, (treatment, anchor, spec.place, len(credit))
        foot = plate_footprint(d._plate(), d._style(), img.width(), img.height())
        assert foot is not None


def test_every_place_taken_snapshot_carries_no_signature(qtbot, tmp_path):
    from nocturne.core.signature import PLACES
    d, _ = _dlg(qtbot, tmp_path)
    d._signature.set_on(True)
    d._signature.disable_places(PLACES)
    assert d._snapshot()[-1] is None            # unsigned, never overlapping


def test_matte_extends_the_canvas_so_the_signature_stays_on_the_picture(qtbot, tmp_path):
    # Matte adds the plate BELOW the picture after the signature is blended, so
    # no place is taken: the signature stays on the picture by design.
    d, _ = _dlg(qtbot, tmp_path, signature_place="br")
    d._signature.set_on(True)
    d._treatment_box.setCurrentIndex(d._treatment_box.findData("matte"))
    d._anchor_box.setCurrentIndex(d._anchor_box.findData("bottom-right"))
    d._refresh_preview()
    assert d._signature.spec().place == "br"
