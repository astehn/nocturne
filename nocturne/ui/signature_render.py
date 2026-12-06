"""Render the signature to a box-sized RGBA layer (PNG on top, optional capture
line under it). GUI thread: it needs QPainter and the bundled fonts."""
from __future__ import annotations

import dataclasses

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

from ..core.signature import SignatureLayer, SignatureSpec, signature_box
from ..signature_store import load_signature
from .fonts import available_families

# Details line height as a share of the box width: tall enough to read at the
# default 12 % size on a 4K frame, small enough not to dominate the mark.
DETAILS_HEIGHT_FRAC = 0.06


def _details_font(px: float) -> QFont:
    fams = available_families()
    font = QFont(fams[0][1]) if fams else QFont()
    font.setPixelSize(max(1, int(px)))
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 112)
    return font


_MIN_FONT_FRAC = 0.55   # of the nominal size: smaller than this is not a caption any more


def _fit_line(text: str, px: float, width: float) -> tuple[QFont, str]:
    """The line inside `width`: shrink the font first (a caption that is a
    little long should still read whole), and only past the floor elide the
    END, so the first characters (the target) always survive."""
    font = _details_font(px)
    floor = max(1.0, px * _MIN_FONT_FRAC)
    cur = px
    while QFontMetricsF(font).horizontalAdvance(text) > width and cur > floor:
        cur = max(floor, cur - max(0.5, cur * 0.05))
        font = _details_font(cur)
    fm = QFontMetricsF(font)
    if fm.horizontalAdvance(text) > width:
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, width)
    return font, text


def render_signature_layer(width: int, height: int, spec: SignatureSpec,
                           details_text: str) -> SignatureLayer | None:
    png = load_signature(spec.path)
    if png is None:
        return None
    if spec.details and not details_text:
        # Nothing to say: no band at all, not a blank gap under the mark.
        spec = dataclasses.replace(spec, details=False)
    pw, ph = png.size
    x, y, bw, bh = signature_box(width, height, spec, pw / max(ph, 1),
                                 DETAILS_HEIGHT_FRAC)
    text = details_text.upper() if (spec.details and details_text) else ""
    line_h = round(DETAILS_HEIGHT_FRAC * bw) if text else 0
    # Round-trip through the box height so the PNG and the line never overlap.
    img_h = max(1, bh - line_h)

    src = QImage(png.tobytes(), pw, ph, pw * 4, QImage.Format.Format_RGBA8888).copy()
    canvas = QImage(bw, bh, QImage.Format.Format_RGBA8888)
    canvas.fill(Qt.GlobalColor.transparent)
    p = QPainter(canvas)
    p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform
                     | QPainter.RenderHint.TextAntialiasing
                     | QPainter.RenderHint.Antialiasing)
    # Fit the PNG into the top part, aligned to the box side.
    scale = min(bw / pw, img_h / ph)
    dw, dh = max(1, round(pw * scale)), max(1, round(ph * scale))
    if spec.place in ("tl", "bl"):
        dx = 0
    elif spec.place == "bc":
        dx = (bw - dw) // 2
    else:
        dx = bw - dw
    p.drawImage(QRectF(dx, 0, dw, dh), src)
    if text and line_h > 0:
        font, text = _fit_line(text, line_h * 0.78, bw)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255))
        align = (Qt.AlignmentFlag.AlignLeft if spec.place in ("tl", "bl")
                 else Qt.AlignmentFlag.AlignHCenter if spec.place == "bc"
                 else Qt.AlignmentFlag.AlignRight)
        p.drawText(QRectF(0, bh - line_h, bw, line_h),
                   int(align | Qt.AlignmentFlag.AlignVCenter), text)
    p.end()

    stride = canvas.bytesPerLine()
    raw = np.frombuffer(canvas.constBits(), dtype=np.uint8, count=stride * bh)
    arr = raw.reshape(bh, stride)[:, :bw * 4].reshape(bh, bw, 4)
    # QImage RGBA8888 is premultiplied only for the _Premultiplied formats; this
    # one is straight, which is what SignatureLayer wants.
    rgba = arr.astype(np.float32) / 255.0
    rgba[..., 3] *= float(spec.opacity)
    return SignatureLayer(x, y, np.ascontiguousarray(rgba))
