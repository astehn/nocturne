"""Painting the Share title plate.

Replaces `share_render._burn_caption`, which drew ONE line with a bare QFont()
inside a full-width 59%-black bar. Three things are different: type is chosen
and bundled, the text is a composition rather than a `·`-joined strip, and the
default background is a gradient that fades out with no visible edge instead of
a rectangle that reads as UI chrome.

Text WRAPS. The old renderer elided, and the real caption for a 2037-frame
IC 1396A export lost its date and the photographer's handle to a '…' that
nothing warned about.

Every size here is a fraction of the composited height, and `margin` a fraction
of the SHORT edge, so a portrait and a landscape crop get the same visual inset.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                           QPainter, QPen)

from .fonts import load_bundled_fonts

ANCHORS: list[tuple[str, str]] = [
    ("Top left", "top-left"), ("Top centre", "top-centre"), ("Top right", "top-right"),
    ("Middle left", "middle-left"), ("Centre", "middle-centre"), ("Middle right", "middle-right"),
    ("Bottom left", "bottom-left"), ("Bottom centre", "bottom-centre"), ("Bottom right", "bottom-right"),
]

TREATMENTS: list[tuple[str, str]] = [
    ("Gradient", "scrim"), ("Shadow only", "shadow"),
    ("Solid band", "band"), ("None", "none"), ("Matte", "matte"),
]

# Fractions of the composited height unless noted.
_GAP_GROUP = 0.016      # between the three slots
_PAD = 0.028            # breathing room the band and the matte add around the block
_RULE_THICK = 0.0014    # hairline between designation and common name
_RULE_MIN_W = 0.10      # fraction of the WIDTH, so a short designation still rules

# The scrim reaches 2.2x the block height so it always covers the block and a
# little more, and eases in steeply rather than ramping linearly — a linear ramp
# has a visible start line, which is the one thing a scrim exists to avoid.
#
# The strength is bounded by measurement, not taste. On the 0x101010 test frame
# the glyphs put back 0.95 mean units while a 0.72-alpha linear scrim over the
# same 800x1000 took away 1.13 — the scrim outweighed its own text. The budget
# is sum(alpha x area) < 59,000 px, and the ease spends it where it buys the
# most contrast: at the edge, under the credit line. See the report on this
# branch — this is a light scrim, and it wants judging on a real capture.
# The scrim has to be strongest ACROSS THE TEXT, not at the frame edge. The
# first tuning here put 62% of its alpha into the last 15% of the span, which
# is the margin BELOW the block: measured on a 180-grey frame it removed 109
# levels at the bottom edge and 4 where the text sits. Legibility is decided at
# the block, so the ramp reaches most of its strength by the time it gets there
# and then holds. Re-measured after the change: 46 levels at the block's top
# edge, 78 by its baseline.
_SCRIM_SPAN = 2.6       # of the block height — room to fade in above the text
_SCRIM_MIN = 0.26       # with all three slots empty there is still a gradient
_SCRIM_ALPHA = 0.78
_SCRIM_MIDDLE_SCALE = 0.6   # see _scrim: a two-sided ramp peaks where the text is
_SCRIM_STOPS = ((0.0, 0.0), (0.25, 0.14), (0.45, 0.42), (0.62, 0.72),
                (0.8, 0.92), (1.0, 1.0))

_BAND_ALPHA = 0.59      # DEFAULT_BAND_OPACITY — what today's caption band uses
# The solid band is the LEGACY treatment: it is here so the Data preset gives an
# existing user the strip they already had. Its height is share_render's
# formula, not the plate's. Deliberately not a PlateStyle field — a style field
# would imply the band fraction is something people tune, and it is not; it is a
# compatibility constant with exactly one job.
BAND_FRAC = 0.07        # share_render.BAND_FRAC

# A blurred black copy under the glyphs, composited four times. A blur conserves
# its own mass, and the crisp glyphs drawn on top reclaim whatever sits directly
# beneath them, so a single pass barely nets anything: measured on the 0xB0B0B0
# test frame, one 210-alpha pass at radius 0.16em moved the mean by -0.13 where
# four at 0.28em move it by -0.22. Compositing repeatedly is what lifts the thin
# outer halo — the part that is actually doing the separating — off the floor.
_SHADOW_BLUR = 0.28     # fraction of the largest type size
_SHADOW_PASSES = 4
_SHADOW_ALPHA = 235

_MATTE_BG = QColor(11, 11, 13)   # a dark mount; the plate colours are off-white
# The mount needs more air than a band does. At the shared _PAD the caption sat
# ~30 px under a 1100 px frame and read as crowded against the picture rather
# than mounted below it — the whole point of the treatment is the space.
_MATTE_PAD = 0.075

# Floor on the shrink above: past this the plate is unreadable anyway, and a
# frame that narrow has no good answer. Better to overflow visibly than to
# render type nobody can see.
_MIN_FIT_SCALE = 0.25

# The keyline sits at this fraction of the text margin, i.e. further out than the
# text, so the caption is framed BY it rather than crossing it.
_KEYLINE_INSET = 0.5

_LAST: dict = {}


def plate_overflows(text, style, width: int, height: int) -> bool:
    """Would this plate wrap, at this canvas size — without painting anything.

    `_measure` needs the text, the style and the canvas dimensions; it never
    touches a pixel. Exposing it lets the Share dialog compose its PREVIEW small
    while still describing the FILE: the wrap verdict is not scale-invariant (9
    of 35 cases across five families and seven lengths disagreed between a
    full-size compose and a capped one), so reading it off the preview's compose
    would make the warning describe the wrong image.
    """
    load_bundled_fonts()      # a family merely REQUESTED substitutes in silence
    if not (text.designation or text.common or text.credit):
        return False
    return bool(_measure(text, style, int(width), int(height))["overflow"])


def last_layout() -> dict:
    """Geometry from the most recent draw_plate — for tests and for the dialog's
    'this will not fit' warning. Not part of the rendering contract."""
    return dict(_LAST)


# --------------------------------------------------------------------------- blur

def _box(a: np.ndarray, r: int, axis: int) -> np.ndarray:
    """One box pass of half-width r, edge-padded, via a running sum."""
    pad = [(0, 0)] * a.ndim
    pad[axis] = (r + 1, r)
    c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis)
    n = a.shape[axis]
    hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
    lo = np.take(c, np.arange(0, n), axis=axis)
    return (hi - lo) / (2 * r + 1)


def blur(img: QImage, radius: int) -> QImage:
    """Approximate gaussian blur. Qt has no image blur at all, so: three
    separable box passes over a numpy view of the ARGB buffer.

    The numpy view dies with the QImage it borrows, hence the .copy().
    """
    r = int(max(0, radius))
    if r == 0:
        return QImage(img)
    src = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = src.width(), src.height()
    buf = np.frombuffer(src.constBits(), np.uint8).reshape(h, src.bytesPerLine())
    a = buf[:, :w * 4].reshape(h, w, 4).astype(np.float32)
    for _ in range(3):
        a = _box(a, r, 1)
        a = _box(a, r, 0)
    out8 = np.ascontiguousarray(np.clip(a + 0.5, 0, 255).astype(np.uint8))
    return QImage(out8.data, w, h, 4 * w, QImage.Format.Format_ARGB32).copy()


# ------------------------------------------------------------------------- layout

def _font(family: str, px: int, weight, tracking) -> QFont:
    f = QFont(family)
    f.setPixelSize(max(1, int(px)))
    # Qt 6 wants the enum, and there is no QFont.Weight.Regular — it is Normal.
    f.setWeight(QFont.Weight(int(weight)))
    if tracking:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 100.0 + float(tracking))
    return f


def _wrap(text: str, fm: QFontMetricsF, width: float) -> tuple[list[str], bool]:
    """Break on spaces. A word wider than the line stays on its own line rather
    than being elided or chopped — losing characters in silence is the bug this
    module exists to fix. Each word is placed exactly once, so this cannot spin.
    """
    words = (text or "").split()
    if not words:
        return [], False
    lines, cur = [], words[0]
    for word in words[1:]:
        trial = f"{cur} {word}"
        if fm.horizontalAdvance(trial) <= width:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    over = len(lines) > 1 or fm.horizontalAdvance(lines[0]) > width
    return lines, over


def _fit_scale(text, style, avail: float, h: int) -> float:
    """How much to shrink the type so the widest unbreakable word fits `avail`.

    1.0 for any frame with room, so ordinary output is untouched. Measured on
    the longest WORD rather than the longest line, because a line can wrap and a
    word cannot — clamping on the line would shrink text that would have been
    fine after wrapping.
    """
    worst = 0.0
    for value, frac, weight, track in (
        (text.designation, style.size_title, style.weight_title, style.tracking_title),
        (text.common, style.size_sub, style.weight_sub, style.tracking_sub),
        (text.credit, style.size_credit, style.weight_sub, style.tracking_sub),
    ):
        if not value:
            continue
        fm = QFontMetricsF(_font(style.family, max(6, round(h * float(frac))), weight, track))
        for word in str(value).split():
            worst = max(worst, fm.horizontalAdvance(word))
    if worst <= avail or worst <= 0:
        return 1.0
    return max(_MIN_FIT_SCALE, avail / worst)


def _measure(text, style, w: int, h: int) -> dict:
    """Stack the slots that have content, and give every drawable its own row.

    An empty slot contributes nothing at all — not the line, not the gap after
    it — so the composition closes up rather than leaving a hole where the
    catalogue had nothing to say.
    """
    short = min(w, h)
    mx = max(0, round(short * style.margin))
    avail = max(1.0, float(w - 2 * mx))

    # Type is sized off the HEIGHT while the line wraps to the WIDTH, so an
    # extremely tall frame asks for type far too large to fit across it: on
    # 200x3000 the title came out 69 px and the block measured 560 px wide
    # inside 180 px of room, putting 18 of 27 anchor/size combinations partly
    # off-canvas — and the right- and centre-anchored ones ran off the LEFT
    # edge, where "shorten it" is not the fix.
    #
    # None of the aspects the tool offers reaches this (9:16 is clean, and so
    # is a 4320x7680 drizzle master), but "Original" passes through whatever a
    # mosaic produced. Scale the whole plate down so its longest unbreakable
    # word fits; normal frames never trigger it and keep their exact sizes.
    scale = _fit_scale(text, style, avail, h)

    fonts, metrics = {}, {}
    for key, frac, weight, track in (
        ("title", style.size_title, style.weight_title, style.tracking_title),
        ("sub", style.size_sub, style.weight_sub, style.tracking_sub),
        # No weight_credit in the style: the credit follows the common name, so
        # a preset stays one decision rather than four.
        ("credit", style.size_credit, style.weight_sub, style.tracking_sub),
    ):
        fonts[key] = _font(style.family, max(6, round(h * float(frac) * scale)), weight, track)
        metrics[key] = QFontMetricsF(fonts[key])

    lines, over = {}, False
    for key, value in (("title", text.designation), ("sub", text.common),
                       ("credit", text.credit)):
        lines[key], wrapped = _wrap(value, metrics[key], avail)
        over = over or wrapped

    gap = h * _GAP_GROUP
    thick = max(1.0, h * _RULE_THICK)
    items: list[dict] = []
    y = 0.0
    previous = None
    for key in ("title", "sub", "credit"):
        if not lines[key]:
            continue
        if previous is not None:
            y += gap
            if previous == "title" and key == "sub" and style.rule:
                width = min(avail, max(w * _RULE_MIN_W,
                                       max(metrics["title"].horizontalAdvance(ln)
                                           for ln in lines["title"])))
                items.append({"kind": "rule", "y": y, "w": width, "h": thick})
                y += thick + gap
        fm = metrics[key]
        for line in lines[key]:
            items.append({"kind": "text", "y": y, "text": line, "font": fonts[key],
                          "ascent": fm.ascent(), "h": fm.height(),
                          "w": fm.horizontalAdvance(line)})
            y += fm.height()
        previous = key

    block_h = y
    block_w = max((it["w"] for it in items), default=0.0)
    return {"items": items, "block_w": block_w, "block_h": block_h,
            "margin": mx, "avail": avail, "overflow": over,
            "sub_lines": lines["sub"], "px_max": max(f.pixelSize() for f in fonts.values())}


def _place(anchor: str, block_w: float, block_h: float, mx: int,
           w: int, top: float, height: float) -> tuple[float, float]:
    """Nine anchors, resolved independently in each axis so the grid cannot
    collapse to three."""
    vertical, _, horizontal = str(anchor or "bottom-centre").partition("-")
    if horizontal == "left":
        left = float(mx)
    elif horizontal == "right":
        left = w - mx - block_w
    else:
        left = (w - block_w) / 2.0
    if vertical == "top":
        y = top + mx
    elif vertical == "middle":
        y = top + (height - block_h) / 2.0
    else:
        y = top + height - mx - block_h
    return left, y


# ------------------------------------------------------------------------ painting

def _draw_items(p: QPainter, lay: dict, left: float, top: float,
                anchor: str, colour: QColor) -> None:
    """Every row shares the block's box, so ragged lines align with each other
    rather than each finding its own edge."""
    _, _, horizontal = str(anchor or "bottom-centre").partition("-")
    for it in lay["items"]:
        if horizontal == "left":
            x = left
        elif horizontal == "right":
            x = left + lay["block_w"] - it["w"]
        else:
            x = left + (lay["block_w"] - it["w"]) / 2.0
        if it["kind"] == "rule":
            p.fillRect(QRectF(x, top + it["y"], it["w"], it["h"]), colour)
        else:
            p.setPen(QPen(colour))
            p.setFont(it["font"])
            p.drawText(QPointF(x, top + it["y"] + it["ascent"]), it["text"])


def _scrim_span(w: int, h: int, block_h: float, anchor: str,
                block_top: float | None) -> tuple[float, float]:
    """(y0, y1) the scrim gradient is painted over, full width. Shared by the
    painter and `plate_footprint`: the gradient darkens everything in it."""
    span = min(1.0, max(_SCRIM_MIN, _SCRIM_SPAN * block_h / max(1, h)))
    vertical = str(anchor or "bottom-centre").partition("-")[0]
    if vertical == "middle":
        # Centred on the block, not on the frame: an anchor's margin can shift
        # the block off centre and the gradient has to follow it.
        mid = (block_top + block_h / 2.0) if block_top is not None else h / 2.0
        half = max(block_h * 0.5 + h * span * 0.5, block_h)
        return max(0.0, mid - half), min(float(h), mid + half)
    if vertical == "top":
        return 0.0, h * span
    return h * (1.0 - span), float(h)


def _scrim(p: QPainter, w: int, h: int, block_h: float, anchor: str,
           block_top: float | None = None) -> None:
    """Darken the sky under the text, wherever the text happens to be.

    This used to branch only on `anchor.startswith("top")` — so all three MIDDLE
    anchors got a gradient at the bottom of the frame while the text sat in the
    vertical centre. Measured on an 0xB4B4B4 frame: 84 levels of darkening
    through the block at top-centre, 83 at bottom-centre, and **0.0 at
    middle-centre**. Scrim is the default preset, so choosing the middle
    placement over bright nebulosity gave off-white text no help at all.

    A middle block gets a symmetric fade centred on it, which is the only shape
    that reads as sky rather than as a bar with two edges.
    """
    vertical = str(anchor or "bottom-centre").partition("-")[0]
    y0, y1 = _scrim_span(w, h, block_h, anchor, block_top)

    if vertical == "middle":
        # Both ramps meet at full alpha in the centre, which lands far darker
        # than a top/bottom scrim does under its own text (140 levels against
        # 83 on the same frame) and reads as a bar rather than as sky. Scaled to
        # match what the edge anchors actually deliver at the block.
        peak = _SCRIM_ALPHA * _SCRIM_MIDDLE_SCALE
        grad = QLinearGradient(0.0, y0, 0.0, y1)
        for stop, weight in _SCRIM_STOPS:            # fade IN to the middle...
            grad.setColorAt(stop * 0.5, QColor(0, 0, 0, round(255 * peak * weight)))
        for stop, weight in _SCRIM_STOPS:            # ...and back OUT again
            grad.setColorAt(1.0 - stop * 0.5, QColor(0, 0, 0, round(255 * peak * weight)))
        p.fillRect(0, round(y0), w, round(y1 - y0), grad)
        return

    from_top = vertical == "top"
    grad = QLinearGradient(0.0, y1 if from_top else y0, 0.0, y0 if from_top else y1)
    for stop, weight in _SCRIM_STOPS:
        grad.setColorAt(stop, QColor(0, 0, 0, round(255 * _SCRIM_ALPHA * weight)))
    p.fillRect(0, round(min(y0, y1)), w, round(abs(y1 - y0)), grad)


def _shadow(p: QPainter, w: int, h: int, lay: dict, left: float, top: float,
            anchor: str, opacity: float = 1.0) -> None:
    """Fades with the text: a half-transparent word over a full-strength
    shadow reads as a dark smudge with faint letters in it."""
    layer = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(0)
    lp = QPainter(layer)
    lp.setRenderHint(QPainter.RenderHint.Antialiasing)
    lp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    _draw_items(lp, lay, left, top, anchor, QColor(0, 0, 0, round(_SHADOW_ALPHA * opacity)))
    lp.end()
    soft = blur(layer, max(1, round(lay["px_max"] * _SHADOW_BLUR)))
    for _ in range(_SHADOW_PASSES):
        p.drawImage(0, 0, soft)


def _band_span(lay: dict, style, h: int, top: float) -> tuple[float, float]:
    """(y0, height) of the Solid band. The one place it is worked out, for the
    painter and for `plate_footprint`."""
    block_h = lay["block_h"]
    band_h = float(max(lay["px_max"] * 2, round(h * BAND_FRAC),
                       round(block_h + h * _PAD)))
    vertical = str(style.anchor or "bottom-centre").partition("-")[0]
    if vertical == "top":
        y0 = 0.0
    elif vertical == "bottom":
        y0 = h - band_h
    else:
        y0 = top + block_h / 2.0 - band_h / 2.0
    return y0, band_h


def plate_footprint(text, style, w: int, h: int) -> tuple[float, float, float, float] | None:
    """(x0, y0, x1, y1) the plate covers ON the picture at this size, without
    painting: the full-width strip for a Solid band, otherwise the text block
    padded by the breathing room. None when nothing is drawn, or for
    Matte, which extends the canvas instead of covering the picture."""
    load_bundled_fonts()
    if not (text.designation or text.common or text.credit):
        return None
    treatment = str(getattr(style, "treatment", "scrim") or "scrim")
    if treatment == "matte":
        return None
    lay = _measure(text, style, int(w), int(h))
    left, top = _place(style.anchor, lay["block_w"], lay["block_h"], lay["margin"],
                       w, 0.0, float(h))
    if treatment == "band":
        y0, band_h = _band_span(lay, style, h, top)
        return (0.0, y0, float(w), y0 + band_h)
    # Scrim: the padded text block only. Its gradient is drawn BEFORE the
    # signature (compose_share's phases), so it is not a collision.
    pad = h * _PAD
    return (left - pad, top - pad, left + lay["block_w"] + pad, top + lay["block_h"] + pad)


def draw_plate(image: QImage, text, style, *, phase: str = "all") -> QImage:
    """Paint the plate onto a COPY of `image` and return it.

    `phase` splits the Scrim in two so a signature can sit between them: the
    gradient ("background"), then the text ("text"). "all" is both, and the
    only phase the other treatments use (a solid band must hide the mark).

    `style` is duck-typed rather than imported: the renderer and core/presets.py
    were built in either order, and core must not learn about Qt to be painted.
    """
    load_bundled_fonts()      # a family merely REQUESTED substitutes in silence
    src = image.convertToFormat(QImage.Format.Format_RGB888).copy()
    w, h = src.width(), src.height()
    lay = _measure(text, style, w, h)
    treatment = str(getattr(style, "treatment", "scrim") or "scrim")
    colour = QColor(str(getattr(style, "colour", "#F0E9E2")))
    opacity = min(1.0, max(0.0, float(getattr(style, "text_opacity", 1.0))))
    if opacity < 1.0:
        colour.setAlphaF(opacity)
    mx, block_w, block_h = lay["margin"], lay["block_w"], lay["block_h"]
    pad = h * _PAD

    if treatment == "matte":
        # Extends the canvas instead of covering the picture — the one treatment
        # that can sit under burned-in annotations without cutting a label in half.
        extra = max(1, round(block_h + 2 * h * _MATTE_PAD))
        out = QImage(w, h + extra, QImage.Format.Format_RGB888)
        out.fill(_MATTE_BG)
        p = QPainter(out)
        p.drawImage(0, 0, src)
        left, top = _place(style.anchor, block_w, block_h, mx, w, float(h), float(extra))
    else:
        out = src
        p = QPainter(out)
        left, top = _place(style.anchor, block_w, block_h, mx, w, 0.0, float(h))

    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    band_top = top - pad
    if treatment == "scrim":
        if phase != "text":
            _scrim(p, w, h, block_h, style.anchor, top)
        if phase == "background":
            p.end()
            return out
    elif treatment == "band":
        # Measured share_render's way and then the block centred in it, because
        # the promise Data makes is that the band does not MOVE. Growing only
        # when the block is taller than the legacy strip keeps a one-line
        # caption pixel-aligned with what the old renderer drew, while a
        # three-slot plate still gets a band big enough to sit in.
        y0, band_h = _band_span(lay, style, h, top)
        top = y0 + (band_h - block_h) / 2.0      # AlignVCenter, as _burn_caption was
        band_top = y0
        p.fillRect(0, round(y0), w, max(1, round(band_h)),
                   QColor(0, 0, 0, round(255 * _BAND_ALPHA)))
    elif treatment == "shadow":
        _shadow(p, out.width(), out.height(), lay, left, top, style.anchor, opacity)

    _draw_items(p, lay, left, top, style.anchor, colour)

    if getattr(style, "keyline", False):
        # A border, not a background: independent of the treatment, because the
        # Keyline preset wants it together with the shadow.
        # Drawn OUTSIDE the text's own margin, not on it. Both used `mx`, so the
        # border ran through the caption — on a real IC 1396A render the rule and
        # the first letter of the credit line touched it.
        inset = max(1, round(mx * _KEYLINE_INSET))
        pen = QPen(colour)
        pen.setWidth(max(1, round(h * 0.0015)))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(inset, inset, out.width() - 2 * inset - 1, out.height() - 2 * inset - 1)
    p.end()

    fits = block_h <= (h - 2 * mx) and block_w <= lay["avail"]
    _LAST.clear()
    _LAST.update({"sub_lines": list(lay["sub_lines"]), "block_height": block_h,
                  "block_width": block_w, "block_left": left, "block_top": top,
                  "band_top": round(band_top), "overflow": bool(lay["overflow"] or not fits),
                  "canvas": (out.width(), out.height())})
    return out
