"""Finishing Rotate / Flip: turn a finished picture without redoing the edit.

The Crop stage's Rotate and Flip sit at the top of the pipeline, so using them
on a finished picture discarded every step after them (his find, 2026-11-15).
These five append instead, like Trim. They only move pixels, never change one,
so no earlier step would have come out differently had they run first.

A plate solution is turned with the picture (``orient_wcs``): a finished,
noise-reduced frame often will not solve again, so asking for a new solve after
a quarter turn would lose the annotations for nothing.
"""
from __future__ import annotations

import numpy as np

from .crop import CropParams, apply_crop_params
from .image import AstroImage

OPS = ("right", "left", "180", "flip_h", "flip_v")
LABELS = {"right": "90° right", "left": "90° left", "180": "180°",
          "flip_h": "flip horizontal", "flip_v": "flip vertical"}
_PARAMS = {"right": CropParams(rotate=90), "left": CropParams(rotate=270),
           "180": CropParams(rotate=180), "flip_h": CropParams(flip_h=True),
           "flip_v": CropParams(flip_v=True)}


def params_for(op: str) -> CropParams:
    if op not in _PARAMS:
        raise ValueError(f"Rotate / Flip: unknown turn {op!r}")
    return _PARAMS[op]


def orient_image(img: AstroImage, op: str) -> AstroImage:
    return apply_crop_params(img, params_for(op))


def _old_from_new(op: str, h: int, w: int):
    """(A, b) with old = A @ new + b, in 0-based (x, y) = (column, row) pixels
    of a picture h x w before the turn. Display rows ARE the solution's y
    (astap.FITS_Y_DOWN is False)."""
    return {
        "right": ([[0, 1], [-1, 0]], [0, h - 1]),       # new (x, y) = (h-1-y, x)
        "left": ([[0, -1], [1, 0]], [w - 1, 0]),        # new (x, y) = (y, w-1-x)
        "180": ([[-1, 0], [0, -1]], [w - 1, h - 1]),
        "flip_h": ([[-1, 0], [0, 1]], [w - 1, 0]),
        "flip_v": ([[1, 0], [0, -1]], [0, h - 1]),
    }[op]


def orient_wcs(wcs, op: str, shape: tuple[int, int]):
    """The solution of the turned picture, exactly; ``shape`` is (h, w) before
    the turn. None for a solution with distortion terms (SIP or lookup
    tables): their polynomials live in the old axes, and a wrong annotation is
    worse than asking for a new solve."""
    params_for(op)
    if wcs is None or wcs.sip is not None or wcs.has_distortion:
        return None
    h, w = shape
    A, b = (np.array(v, float) for v in _old_from_new(op, h, w))
    new = wcs.deepcopy()
    m = wcs.pixel_scale_matrix @ A
    if new.wcs.has_cd():
        new.wcs.cd = m
    else:
        new.wcs.pc = m
        new.wcs.cdelt = [1.0, 1.0]
    # world(old p) with old p = A p' + b: crpix moves by the inverse.
    crpix0 = np.asarray(wcs.wcs.crpix, float) - 1.0
    new.wcs.crpix = np.linalg.solve(A, crpix0 - b) + 1.0
    new.pixel_shape = (h, w) if op in ("right", "left") else (w, h)
    new.wcs.set()
    return new


def box_before(box, op: str, shape: tuple[int, int]):
    """A crop box (top, bottom, left, right; bottom/right exclusive) drawn on
    the turned picture, in the picture before the turn; ``shape`` is (h, w)
    before it. The Crop stage draws on the picture you see but crops the one
    before every late step (2026-11-15 review)."""
    t, b, l, r = box
    A, off = (np.array(v, float) for v in _old_from_new(op, *shape))
    corners = [A @ np.array([x, y], float) + off for x in (l, r - 1) for y in (t, b - 1)]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return (int(round(min(ys))), int(round(max(ys))) + 1,
            int(round(min(xs))), int(round(max(xs))) + 1)
