import numpy as np

from nocturne.core.export import display_data
from nocturne.core.image import AstroImage
from nocturne.core.signature import (
    PLACES, SignatureLayer, SignatureSpec, blend_box, capture_details,
    sign_for_export, signature_box,
)


def _spec(**kw):
    return SignatureSpec(path="x.png", **kw)


def test_box_same_ratios_portrait_and_landscape():
    spec = _spec(place="br")
    for w, h in ((1080, 1920), (5000, 3000)):
        x, y, bw, bh = signature_box(w, h, spec, 3.0, 0.0)
        margin = round(0.03 * min(w, h))
        assert abs(bw / w - 0.12) < 1 / w + 1e-9
        assert (w - (x + bw)) == margin and (h - (y + bh)) == margin
    a = signature_box(1080, 1920, spec, 3.0, 0.0)
    b = signature_box(5000, 3000, spec, 3.0, 0.0)
    assert abs((1080 - a[0] - a[2]) / 1080 - 0.03) < 1 / 1080
    assert abs((3000 - b[1] - b[3]) / 3000 - 0.03) < 1 / 3000


def test_box_inside_frame_every_place_at_max_size_with_details():
    spec = _spec(size=0.30, details=True)
    for place in PLACES:
        for w, h in ((1080, 1920), (5000, 3000), (800, 800)):
            for aspect in (4.0, 1.0, 0.5):
                x, y, bw, bh = signature_box(w, h, SignatureSpec(
                    "x.png", place, 0.30, 0.85, True), aspect, 0.12)
                assert x >= 0 and y >= 0 and x + bw <= w and y + bh <= h, (
                    place, w, h, aspect, (x, y, bw, bh))


def test_bc_is_centred():
    x, y, bw, bh = signature_box(1000, 800, SignatureSpec("x.png", "bc"), 2.0, 0.0)
    assert x == (1000 - bw) // 2
    assert y + bh == 800 - round(0.03 * 800)


def test_details_height_is_added():
    plain = signature_box(2000, 1000, _spec(), 2.0, 0.1)
    with_d = signature_box(2000, 1000, _spec(details=True), 2.0, 0.1)
    assert with_d[3] == plain[3] + round(0.1 * plain[2])


def test_capture_details_full_and_partial():
    md = {"target": "IC 1848", "creator": "ZWO Seestar S30 Pro",
          "date": "2026-11-03T21:00:00", "frames": 246, "exposure": 60.0}
    assert capture_details(md) == (
        "IC 1848 · 246 × 60 s · ZWO Seestar S30 Pro · 2026")
    md2 = {"target": "IC 1848", "date": "2026-11-03", "frames": 246, "exposure": 59.89}
    out = capture_details(md2)
    assert "  " not in out and not out.endswith("·") and "· ·" not in out
    assert "ZWO" not in out
    assert capture_details({}) == ""


def test_capture_details_rounds_sub(monkeypatch):
    import nocturne.core.signature as sig
    monkeypatch.setattr(sig, "submission_fields", lambda m, h: {
        "target": "M 31", "frames": "10", "sub_s": "59.89"})
    assert capture_details({}) == "M 31 · 10 × 60 s"
    monkeypatch.setattr(sig, "submission_fields", lambda m, h: {
        "frames": "10", "sub_s": "5.50"})
    assert capture_details({}) == "10 × 5.5 s"
    monkeypatch.setattr(sig, "submission_fields", lambda m, h: {
        "instrument": "Cam", "captured_on": "2026-01-02"})
    assert capture_details({}) == "Cam · 2026"


def _layer(x, y, h, w, rgb, a):
    rgba = np.zeros((h, w, 4), np.float32)
    rgba[..., :3] = rgb
    rgba[..., 3] = a
    return rgba


def test_blend_outside_box_untouched():
    rng = np.random.default_rng(1)
    data = rng.random((40, 50, 3), dtype=np.float32)
    before = data.copy()
    out = blend_box(data, 10, 5, _layer(10, 5, 8, 12, 1.0, 0.7))
    assert np.array_equal(data, before)            # input not mutated
    mask = np.ones(data.shape[:2], bool)
    mask[5:13, 10:22] = False
    assert np.array_equal(out[mask], before[mask])
    assert not np.array_equal(out[5:13, 10:22], before[5:13, 10:22])


def test_blend_alpha_math():
    data = np.full((4, 4, 3), 0.2, np.float32)
    out = blend_box(data, 0, 0, _layer(0, 0, 4, 4, 1.0, 0.5))
    assert np.allclose(out, 0.6, atol=1e-6)


def test_blend_mono_stays_2d():
    data = np.full((4, 4), 0.2, np.float32)
    rgba = _layer(0, 0, 4, 4, 0.0, 1.0)
    rgba[..., 0] = 1.0                               # pure red
    out = blend_box(data, 0, 0, rgba)
    assert out.ndim == 2
    assert np.allclose(out, 0.2126, atol=1e-5)


def test_blend_clips_and_handles_box_past_edge():
    data = np.full((4, 4, 3), 0.9, np.float32)
    out = blend_box(data, 2, 2, _layer(2, 2, 6, 6, 5.0, 1.0))
    assert out.max() <= 1.0 and out.shape == data.shape


def test_sign_for_export_linear_matches_late_stretch():
    rng = np.random.default_rng(2)
    lin = AstroImage((rng.random((60, 80, 3)) ** 3 * 0.1).astype(np.float32),
                     is_linear=True, metadata={"target": "T"})
    layer = SignatureLayer(50, 40, _layer(50, 40, 15, 25, 1.0, 0.8))
    signed = sign_for_export(lin, layer, linked=True)
    assert signed.is_linear is False and signed.metadata == lin.metadata
    ref = display_data(lin, linked=True)
    mask = np.ones(ref.shape[:2], bool)
    mask[40:55, 50:75] = False
    assert np.array_equal(signed.data[mask], ref[mask])
    assert not np.array_equal(signed.data[~mask], ref[~mask])
    assert lin.is_linear                     # input untouched


def test_sign_for_export_nonlinear_is_just_clipped():
    d = np.full((10, 10, 3), 0.3, np.float32)
    img = AstroImage(d, is_linear=False)
    layer = SignatureLayer(0, 0, _layer(0, 0, 2, 2, 1.0, 1.0))
    out = sign_for_export(img, layer, linked=True)
    assert np.array_equal(out.data[5:, 5:], d[5:, 5:])
    assert np.allclose(out.data[:2, :2], 1.0)
