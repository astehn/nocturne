"""The signature: a transparent PNG (and optionally a capture line) blended
onto an exported picture. Pure numpy, no Qt — the layer itself is rendered in
the UI layer (it needs fonts) and handed in as a `SignatureLayer`.

Everything is a fraction of the picture, never a pixel count, so a signature
looks the same on 2 MP and 20 MP and on portrait and landscape."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .export import display_data
from .image import AstroImage, finite_or_zero
from .submit import submission_fields

PLACES = ("tl", "tr", "bl", "bc", "br")
SIZE_RANGE = (0.04, 0.30)
OPACITY_RANGE = (0.20, 1.00)
MARGIN_FRAC = 0.03          # of the SHORT side
_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)   # Rec. 709


@dataclass(frozen=True)
class SignatureSpec:
    path: str
    place: str = "br"
    size: float = 0.12
    opacity: float = 0.85
    details: bool = False


@dataclass(frozen=True)
class SignatureLayer:
    """Straight (non-premultiplied) RGBA float32 in [0, 1]; opacity is already
    in alpha. (x, y) is the top-left in output pixels."""
    x: int
    y: int
    rgba: np.ndarray


def spec_from_settings(s) -> SignatureSpec:
    return SignatureSpec(
        path=s.signature_path, place=s.signature_place, size=s.signature_size,
        opacity=s.signature_opacity, details=s.signature_details)


def signature_box(width: int, height: int, spec: SignatureSpec,
                  png_aspect: float, details_height_frac: float
                  ) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the signature including its capture line, inside the
    frame. A box that would not fit (extreme aspect) is scaled down, not cut."""
    bw = max(1, round(spec.size * width))
    bh = max(1, round(bw / max(png_aspect, 1e-6)))
    if spec.details:
        bh += round(details_height_frac * bw)
    margin = round(MARGIN_FRAC * min(width, height))
    fit = min(1.0, width / bw, height / bh)
    if fit < 1.0:
        bw, bh = max(1, int(bw * fit)), max(1, int(bh * fit))
    top = spec.place in ("tl", "tr")
    if spec.place in ("tl", "bl"):
        x = margin
    elif spec.place == "bc":
        x = (width - bw) // 2
    else:
        x = width - margin - bw
    y = margin if top else height - margin - bh
    x = min(max(0, x), width - bw)
    y = min(max(0, y), height - bh)
    return x, y, bw, bh


def capture_details(metadata: dict) -> str:
    """`target · frames × sub s · instrument · year`; missing parts dropped.
    Reads `submission_fields`, the gallery's source, so there is one formatter."""
    f = submission_fields(metadata, "")
    parts: list[str] = []
    if f.get("target"):
        parts.append(f["target"])
    frames, sub = f.get("frames"), f.get("sub_s")
    if frames and sub:
        s = float(sub)
        txt = f"{round(s):d}" if s >= 10 else f"{s:.2f}".rstrip("0").rstrip(".")
        parts.append(f"{frames} × {txt} s")
    if f.get("instrument"):
        parts.append(f["instrument"])
    if f.get("captured_on"):
        parts.append(f["captured_on"][:4])
    return " · ".join(parts)


def luminance(rgb: np.ndarray) -> np.ndarray:
    """Rec. 709 luminance of (..., 3) RGB. The ONE conversion a mono picture
    gets, shared by the export blend and the canvas overlay."""
    return rgb[..., :3].astype(np.float32, copy=False) @ _LUMA


def mono_layer(layer: SignatureLayer) -> SignatureLayer:
    """The layer as a mono picture will receive it: grey, alpha kept."""
    rgba = np.array(layer.rgba, dtype=np.float32, copy=True)
    rgba[..., :3] = luminance(rgba)[..., None]
    return SignatureLayer(layer.x, layer.y, rgba)


def blend_box(data: np.ndarray, x: int, y: int, rgba: np.ndarray) -> np.ndarray:
    """Straight-alpha 'over' of `rgba` onto a copy of `data` at (x, y), touching
    only the box. Mono data takes the layer's luminance and stays 2-D. The part
    of the layer outside the frame is ignored."""
    out = np.array(data, dtype=np.float32, copy=True)
    H, W = out.shape[:2]
    lh, lw = rgba.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + lw), min(H, y + lh)
    if x1 <= x0 or y1 <= y0:
        return out
    sub = rgba[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32, copy=False)
    a = sub[..., 3]
    if out.ndim == 2:
        src = luminance(sub)
        out[y0:y1, x0:x1] = src * a + out[y0:y1, x0:x1] * (1.0 - a)
    else:
        out[y0:y1, x0:x1] = (sub[..., :3] * a[..., None]
                             + out[y0:y1, x0:x1] * (1.0 - a[..., None]))
    np.clip(out[y0:y1, x0:x1], 0.0, 1.0, out=out[y0:y1, x0:x1])
    return out


def sign_for_export(img: AstroImage, layer: SignatureLayer, *,
                    linked: bool) -> AstroImage:
    """The picture with the signature on it, already display-stretched.

    A linear picture is stretched here with `display_data`, the very function
    the exporters apply at save time, so stretching early changes nothing
    outside the box; the result is marked non-linear so they do not stretch
    again."""
    base = finite_or_zero(display_data(img, linked=linked))
    data = blend_box(base, layer.x, layer.y, layer.rgba)
    return AstroImage(data, is_linear=False, metadata=img.metadata)
