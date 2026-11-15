"""Finishing Rotate / Flip: the five turns, and the plate solution turned with them."""
import numpy as np
import pytest
from astropy.wcs import WCS

from nocturne.core.image import AstroImage
from nocturne.core.orient import LABELS, OPS, orient_image, orient_wcs, params_for


def _img(h=4, w=6):
    # Every pixel unique and the frame not square, so a wrong turn cannot pass.
    a = np.arange(h * w, dtype=np.float32).reshape(h, w)
    return AstroImage(np.stack([a, a + 100, a + 200], axis=2), is_linear=False,
                      metadata={"OBJECT": "test"})


def test_each_op_moves_the_pixels_as_named():
    a = _img().data[..., 0]
    want = {"right": np.rot90(a, -1), "left": np.rot90(a, 1), "180": a[::-1, ::-1],
            "flip_h": a[:, ::-1], "flip_v": a[::-1, :]}
    assert set(OPS) == set(want) == set(LABELS)
    for op in OPS:
        out = orient_image(_img(), op)
        assert np.array_equal(out.data[..., 0], want[op]), op
        assert out.metadata == {"OBJECT": "test"} and out.is_linear is False


def test_right_turns_clockwise():
    """The top-left corner of the picture ends up top-right."""
    out = orient_image(_img(), "right").data[..., 0]
    assert out[0, -1] == 0


def test_unknown_op_is_refused():
    with pytest.raises(ValueError, match="sideways"):
        params_for("sideways")


def _wcs(h, w):
    """A TAN solution with rotation and unequal axes, like a real Seestar solve."""
    wc = WCS(naxis=2)
    wc.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wc.wcs.crval = [83.82, -5.39]
    wc.wcs.crpix = [w / 2 + 3.5, h / 2 - 7.25]
    s = 1.0 / 3600
    th = np.radians(17.0)
    wc.wcs.cd = np.array([[-s * np.cos(th), s * 1.02 * np.sin(th)],
                          [s * np.sin(th), s * 1.02 * np.cos(th)]])
    wc.pixel_shape = (w, h)
    return wc


@pytest.mark.parametrize("op", OPS)
def test_the_solution_follows_the_pixels(op):
    """A star at an old pixel must sit, in the turned picture, where the turned
    solution says it is: checked through the image itself, not a formula."""
    h, w = 400, 600
    old = _wcs(h, w)
    marker = np.zeros((h, w), np.float32)
    rng = np.random.default_rng(3)
    ys, xs = rng.integers(0, h, 20), rng.integers(0, w, 20)
    marker[ys, xs] = np.arange(1, 21)
    turned = orient_image(AstroImage(np.repeat(marker[..., None], 3, 2)), op).data[..., 0]
    new = orient_wcs(old, op, (h, w))
    assert new is not None
    world = old.pixel_to_world(xs, ys)
    nx, ny = new.world_to_pixel(world)
    ry, rx = np.rint(ny).astype(int), np.rint(nx).astype(int)
    assert np.allclose(nx, rx, atol=1e-6) and np.allclose(ny, ry, atol=1e-6)
    assert np.array_equal(turned[ry, rx], np.arange(1, 21))
    nh, nw = turned.shape
    assert new.pixel_shape == (nw, nh)


def test_a_solution_with_distortion_terms_is_not_guessed():
    h, w = 40, 60
    hdr = _wcs(h, w).to_header()
    hdr["CTYPE1"], hdr["CTYPE2"] = "RA---TAN-SIP", "DEC--TAN-SIP"
    hdr["A_ORDER"], hdr["B_ORDER"] = 2, 2
    hdr["A_2_0"], hdr["B_0_2"] = 1e-6, 1e-6
    sip = WCS(hdr)
    assert sip.sip is not None
    assert orient_wcs(sip, "right", (h, w)) is None


def test_the_old_solution_is_left_alone():
    old = _wcs(40, 60)
    before = old.to_header_string()
    orient_wcs(old, "left", (40, 60))
    assert old.to_header_string() == before


@pytest.mark.parametrize("op", OPS)
def test_a_box_on_the_turned_picture_maps_back_to_the_same_pixels(op):
    from nocturne.core.orient import box_before
    h, w = 40, 60
    rng = np.random.default_rng(5)
    a = rng.random((h, w)).astype(np.float32)
    img = AstroImage(np.repeat(a[..., None], 3, 2))
    turned = orient_image(img, op).data[..., 0]
    t, b, l, r = 3, 17, 5, 29                       # a box drawn on the turned picture
    t0, b0, l0, r0 = box_before((t, b, l, r), op, (h, w))
    region = AstroImage(np.repeat(a[t0:b0, l0:r0, None], 3, 2))
    assert np.array_equal(orient_image(region, op).data[..., 0], turned[t:b, l:r])
