import numpy as np
from PIL import Image

from nocturne.core.signature import SignatureSpec, signature_box
from nocturne.ui.signature_render import DETAILS_HEIGHT_FRAC, render_signature_layer


def _png(tmp_path, size=(200, 100)):
    p = tmp_path / "sig.png"
    im = Image.new("RGBA", size, (255, 255, 255, 255))
    im.paste((0, 0, 0, 0), (0, size[1] // 2, size[0], size[1]))  # transparent lower half, so stray text shows
    im.save(p)
    return str(p)


def test_layer_box_matches_geometry(qapp, tmp_path):
    for details in (False, True):
        spec = SignatureSpec(_png(tmp_path), place="bl", size=0.2, details=details)
        layer = render_signature_layer(1000, 600, spec, "M 31 · 10 × 30 s")
        x, y, w, h = signature_box(1000, 600, spec, 2.0, DETAILS_HEIGHT_FRAC)
        assert (layer.x, layer.y) == (x, y)
        assert layer.rgba.shape == (h, w, 4)
        assert layer.rgba.dtype == np.float32


def test_layer_opacity_applied(qapp, tmp_path):
    spec = SignatureSpec(_png(tmp_path), opacity=0.85)
    layer = render_signature_layer(1000, 600, spec, "")
    assert abs(float(layer.rgba[..., 3].max()) - 0.85) < 0.01


def test_details_line_only_when_on(qapp, tmp_path):
    p = _png(tmp_path)
    off = render_signature_layer(1000, 600, SignatureSpec(p, details=False), "M 31")
    on = render_signature_layer(1000, 600, SignatureSpec(p, details=True), "M 31")
    h_line = round(DETAILS_HEIGHT_FRAC * on.rgba.shape[1])
    # Off ignores the text entirely: same pixels as with no text at all.
    plain = render_signature_layer(1000, 600, SignatureSpec(p, details=False), "")
    assert np.array_equal(off.rgba, plain.rgba)
    # Off: box is just the PNG, bottom rows are PNG pixels (opaque).
    assert off.rgba.shape[0] < on.rgba.shape[0]
    # On: some pixels in the bottom line band are lit text; the band is
    # otherwise transparent (the PNG is above it).
    band = on.rgba[-h_line:, :, 3]
    assert band.max() > 0.3
    assert (band == 0).any()
    # Details on but nothing to say: no band at all, not a blank gap.
    empty = render_signature_layer(1000, 600, SignatureSpec(p, details=True), "")
    assert empty.rgba.shape == off.rgba.shape
    assert np.array_equal(empty.rgba, off.rgba)


def test_layer_none_when_png_missing(qapp, tmp_path):
    spec = SignatureSpec(str(tmp_path / "gone.png"))
    assert render_signature_layer(1000, 600, spec, "x") is None


def test_long_details_line_stays_inside_and_keeps_its_first_characters(qapp, tmp_path, monkeypatch):
    """What reaches drawText is measured, not guessed from pixels: a clipped
    line still looks 'drawn'."""
    from PySide6.QtGui import QFontMetricsF, QPainter
    from nocturne.ui import signature_render as sr
    drawn = []

    class Spy(QPainter):
        def setFont(self, f):
            self._f = f
            super().setFont(f)

        def drawText(self, rect, flags, text=None):
            if text is not None:
                drawn.append((QFontMetricsF(self._f).horizontalAdvance(text), rect.width(), text))
            return super().drawText(rect, flags, text)

    monkeypatch.setattr(sr, "QPainter", Spy)
    p = _png(tmp_path)
    long = "Zeta Nebula " + "ABCDEFGHIJ " * 12
    for place in ("bl", "br", "bc"):
        drawn.clear()
        spec = SignatureSpec(p, place=place, size=0.15, details=True)
        layer = render_signature_layer(1000, 600, spec, long)
        x, y, w, h = signature_box(1000, 600, spec, 2.0, DETAILS_HEIGHT_FRAC)
        assert layer.rgba.shape == (h, w, 4)            # the box is the box
        (adv, box_w, text), = drawn
        assert adv <= box_w + 0.5, f"{place}: the line ({adv:.0f}px) is wider than the box ({box_w:.0f}px)"
        assert text.startswith("ZETA NEBULA"), "the first characters are what survives"


def test_long_details_line_is_shrunk_before_it_is_cut(qapp, tmp_path):
    from nocturne.ui.signature_render import _fit_line, _details_font
    from PySide6.QtGui import QFontMetricsF
    text = "M 31 · 120 × 10 S · SEESTAR S30 PRO · 2026"
    nominal = 20.0
    wide = QFontMetricsF(_details_font(nominal)).horizontalAdvance(text)
    font, shown = _fit_line(text, nominal, wide * 0.8)
    assert shown == text, "a little too long: shrunk, not elided"
    assert font.pixelSize() < nominal
    font, shown = _fit_line(text, nominal, wide * 0.2)
    assert shown != text and shown.startswith("M 31") and shown.endswith("…")
    assert QFontMetricsF(font).horizontalAdvance(shown) <= wide * 0.2 + 1
