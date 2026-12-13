"""Register frames against the reference, across processes.

Phase A is GIL-bound: `astroalign` does its triangle matching in Python, so
threads gave 1.22x on 8 workers where the integration phase gave 6.80x. It also
returns almost nothing — a 3x3 matrix and two short arrays, about 450 bytes —
so processes cost essentially no IPC here. That is the exact opposite of the
integration phase, where 95 MB per frame makes threads the only sane choice.

The reference luminance is loaded ONCE PER PROCESS by the initializer rather
than pickled with every task: it is several megabytes and sending it 265 times
would cost more than the work it enables.

This module must stay importable on its own and must NOT import Qt — a spawned
worker re-imports it, and dragging a GUI toolkit into a child process is both
slow and a good way to hang.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np
import sep

from .cfa import extract_cfa_planes, load_cfa
from .frames import load_sub, luminance
from .normalize import frame_stats
from .register import RegistrationError, find_transform


@dataclass(frozen=True)
class RegisterResult:
    """One frame's outcome. `reason` is None when it registered."""
    path: str
    matrix: np.ndarray | None = None
    exposure: float = 0.0
    stats: tuple | None = None
    reason: str | None = None
    # Star flux relative to the reference; measured only for a mixed-setup stack.
    flux_ratio: float | None = None


# Matching a mixed-setup stack on SIGNAL. A home 10 s frame carries 0.139-0.151
# of a Starfront 60 s frame's star flux on his IC 410 data (2026-12-13), where
# the exposure ratio predicts 0.167 — so it is measured, not assumed. Bright,
# unsaturated reference stars only: a faint star's flux is mostly noise, a
# saturated one's is clipped. The median over ~1,000 matched stars there.
PHOTOMETRY_THRESH = 8.0          # x globalrms
PHOTOMETRY_BRIGHTEST = 0.30      # fraction of unsaturated stars kept
PHOTOMETRY_PEAK_CAP = 0.6        # x the frame's maximum: keeps clear of saturation
PHOTOMETRY_MIN_STARS = 20
PHOTOMETRY_RADIUS = 6.0          # px; holds a Seestar star (FWHM 2.2-2.6 px) whole
# A star counts only where the frame really shows it. "Positive flux" alone
# passes half of pure noise, so a starless frame would still yield a ratio.
PHOTOMETRY_MIN_SNR = 3.0
# A frame clipped where CLIP_PLATEAU_PIXELS sit within CLIP_PLATEAU_TOL of its
# maximum; a star peaking above CLIP_MARGIN of that ceiling is then left out,
# its core being clipped or in the sensor's non-linear top.
CLIP_PLATEAU_PIXELS = 4
CLIP_PLATEAU_TOL = 0.001
CLIP_MARGIN = 0.9
TOO_FEW_STARS = "too few stars to compare brightness with the reference"


# Below this many frames a pool is not worth starting. Spawning costs about a
# second, and macOS spawn re-imports the module in every worker; on a handful of
# frames that is most of the work. Real stacks are hundreds of frames, so this
# only ever selects the serial path for tiny ones — which also keeps the test
# suite from paying pool startup on every small fixture (it took the stacking
# tests from 6 s to 37 s before this existed).
_MIN_FOR_POOL = 8

# Per-process reference, populated by _init. A module global rather than a
# closure because a spawned worker cannot receive closures.
_REF: dict = {}


def _sky_subtracted(lum: np.ndarray) -> tuple[np.ndarray, float]:
    lum = np.ascontiguousarray(lum, dtype=np.float32)
    bkg = sep.Background(lum)
    return lum - bkg.back(), float(bkg.globalrms)


def _aperture_flux(sub: np.ndarray, rms: float, x: np.ndarray, y: np.ndarray):
    """Flux in a circle, and whether it is usable: wholly inside the frame and
    PHOTOMETRY_MIN_SNR above the aperture's noise (so positive too)."""
    flux, _, flag = sep.sum_circle(sub, x, y, PHOTOMETRY_RADIUS)
    floor = PHOTOMETRY_MIN_SNR * rms * np.sqrt(np.pi) * PHOTOMETRY_RADIUS
    return flux, (flux > 0) & (flux > floor) & ((flag & sep.APER_TRUNC) == 0)


def _reference_stars(lum: np.ndarray):
    """(x, y, flux) of the reference's photometry stars; empty when none."""
    empty = (np.empty(0), np.empty(0), np.empty(0))
    try:
        sub, rms = _sky_subtracted(lum)
        objs = sep.extract(sub, PHOTOMETRY_THRESH, err=rms)
    except Exception:                             # noqa: BLE001 - sep overflow etc.
        # No stars to compare against: every frame is then rejected with the
        # plain reason, rather than the whole stack failing in the initializer.
        return empty
    if len(objs) == 0:
        return empty
    objs = objs[objs["peak"] < PHOTOMETRY_PEAK_CAP * float(sub.max())]
    keep = int(round(len(objs) * PHOTOMETRY_BRIGHTEST))
    objs = objs[np.argsort(objs["flux"])[::-1][:keep]]
    x = objs["x"].astype(np.float64)
    y = objs["y"].astype(np.float64)
    flux, ok = _aperture_flux(sub, rms, x, y)
    return x[ok], y[ok], flux[ok]


def _flux_ratio(lum: np.ndarray, matrix: np.ndarray) -> float | None:
    """Median of frame/reference flux over the reference's stars, or None when
    fewer than PHOTOMETRY_MIN_STARS can be measured in this frame."""
    x, y, ref_flux = _REF["phot"]
    if len(x) < PHOTOMETRY_MIN_STARS:
        return None
    # `matrix` maps the frame onto the reference, so its inverse finds the
    # reference's stars in the frame.
    pts = np.linalg.inv(matrix) @ np.vstack([x, y, np.ones_like(x)])
    sub, rms = _sky_subtracted(lum)
    flux, ok = _aperture_flux(sub, rms, np.ascontiguousarray(pts[0]),
                              np.ascontiguousarray(pts[1]))
    # The reference's peak cap says nothing about THIS frame: a short reference
    # leaves a long frame's bright stars clipped, which read 15% low in review.
    ok &= _unclipped(np.asarray(lum, dtype=np.float32), pts[0], pts[1])
    if int(ok.sum()) < PHOTOMETRY_MIN_STARS:
        return None
    return float(np.median(flux[ok] / ref_flux[ok]))


def _unclipped(lum: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """True where the frame's own peak near a star is clear of clipping.

    Clipping shows as a plateau of pixels at the frame's ceiling. A frame with
    none clipped nothing — relative to its maximum alone, a faint frame's
    brightest stars would be thrown out for being its brightest."""
    h, w = lum.shape
    ceiling = float(lum.max())
    if int(np.count_nonzero(lum >= ceiling * (1 - CLIP_PLATEAU_TOL))) < CLIP_PLATEAU_PIXELS:
        return np.ones(len(x), dtype=bool)
    cap = CLIP_MARGIN * ceiling
    xi = np.clip(np.rint(x).astype(int), 0, w - 1)
    yi = np.clip(np.rint(y).astype(int), 0, h - 1)
    peak = np.zeros(len(xi), dtype=np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            peak = np.maximum(peak, lum[np.clip(yi + dy, 0, h - 1),
                                        np.clip(xi + dx, 0, w - 1)])
    return peak < cap


def _init(ref_path: str, gas: bool = False, photometry: bool = False) -> None:
    """Load the reference once per process.

    `gas` selects the Ha/OIII path: register on the Ha plane pulled straight out
    of the Bayer grid rather than on the luminance of a debayered frame. The
    extractor did this in a plain serial loop, so its Phase A never got the
    parallel rebuild the normal stacker had — 1116 frames took what it took.
    """
    _REF["gas"] = gas
    _REF["phot"] = None
    if gas:
        cfa, pattern, _ = load_cfa(ref_path)
        _REF["lum"] = extract_cfa_planes(cfa, pattern)[0]
        _REF["shape"] = cfa.shape
        return
    img = load_sub(ref_path, normalize=False)
    _REF["lum"] = luminance(img.data)
    _REF["shape"] = img.data.shape[:2]
    if photometry:
        # Once per process, like the luminance: every frame measures against
        # the same stars.
        _REF["phot"] = _reference_stars(_REF["lum"])


def _register_one(path: str) -> RegisterResult:
    """The whole of the old Phase A loop body, for ONE frame.

    Every failure becomes a RegisterResult carrying the same wording the serial
    loop used — those strings reach the user in the stacking report — rather
    than an exception, so one bad frame cannot take the pool down with it.
    """
    if _REF.get("gas"):
        return _register_one_gas(path)
    try:
        sub = load_sub(path, normalize=False)
    except Exception as exc:                      # noqa: BLE001 - any read failure
        return RegisterResult(path, reason=f"unreadable: {exc}")
    if sub.data.shape[:2] != _REF["shape"]:
        return RegisterResult(path, reason="dimension mismatch")
    lum = luminance(sub.data)
    try:
        matrix = find_transform(lum, _REF["lum"])
    except RegistrationError as exc:
        return RegisterResult(path, reason=f"registration failed: {exc}")
    flux_ratio = None
    if _REF.get("phot") is not None:
        flux_ratio = _flux_ratio(lum, matrix)
        if flux_ratio is None:
            return RegisterResult(path, reason=TOO_FEW_STARS)
    return RegisterResult(
        path,
        matrix=matrix,
        exposure=float(sub.metadata.get("exposure", 0.0) or 0.0),
        stats=frame_stats(sub.data),
        flux_ratio=flux_ratio,
    )


def _register_one_gas(path: str) -> RegisterResult:
    """One frame's Phase A for the Ha/OIII extractor.

    The rejection wording is the extractor's own, verbatim — those strings reach
    the user in its report, and the serial loop this replaces produced exactly
    these.
    """
    try:
        cfa, pattern, exposure = load_cfa(path)
    except Exception as exc:                      # noqa: BLE001 - any read failure
        return RegisterResult(path, reason=f"unreadable or not raw CFA: {exc}")
    if cfa.shape != _REF["shape"]:
        return RegisterResult(path, reason="dimension mismatch")
    try:
        ha, oiii = extract_cfa_planes(cfa, pattern)
        matrix = find_transform(ha, _REF["lum"])
    except RegistrationError as exc:
        return RegisterResult(path, reason=f"registration failed: {exc}")
    # Stats over BOTH gases together, matching what the integration phase
    # normalises: a 2-channel stack, not a colour image.
    return RegisterResult(path, matrix=matrix, exposure=float(exposure),
                          stats=frame_stats(np.stack([ha, oiii], axis=2)))


def _make_pool(workers: int, ref_path: str, gas: bool = False,
               photometry: bool = False):
    """Separated so a test can make pool creation fail.

    The failure that matters cannot be reproduced in a test at all: macOS
    spawns rather than forks, so inside a PyInstaller bundle each worker
    re-imports the app. That fails only in the shipped .app. Hence the caller's
    fallback is unconditional.
    """
    from concurrent.futures import ProcessPoolExecutor
    return ProcessPoolExecutor(max_workers=workers, initializer=_pool_init,
                               initargs=(ref_path, gas, photometry))


def _pool_init(ref_path: str, gas: bool = False, photometry: bool = False) -> None:
    """A worker process's initializer. The GUI process collects cycles from a
    timer with automatic gc off (ui/gc_guard.py); a FORKED worker (Linux, the
    3.13 default) inherits the off and has no such timer, so it turns
    collection back on. Not in _init: the serial fallback runs _init inside the
    GUI process."""
    import gc
    gc.enable()
    _init(ref_path, gas, photometry)


def _serial(paths, ref_path, on_progress, check_cancel, gas=False,
            photometry=False) -> list:
    _init(ref_path, gas, photometry)
    out = []
    for i, p in enumerate(paths, start=1):
        if check_cancel is not None:
            check_cancel()
        out.append(_register_one(p))
        if on_progress is not None:
            on_progress(i)
    return out


def register_frames(paths, ref_path: str, workers: int, *,
                    on_progress=None, check_cancel=None, gas: bool = False,
                    photometry: bool = False) -> list:
    """Register `paths` against `ref_path`, returning results IN PATH ORDER.

    Order is preserved so the caller's `used` list — and therefore the order the
    integration phase walks — is identical to the serial implementation's.

    Cancellation is checked between results, on the calling thread. It cannot
    reach into a child process: the ambient token lives in a `threading.local`
    and does not cross a process boundary at all.

    `photometry` (a mixed-setup stack only) also measures each frame's star
    flux against the reference, as RegisterResult.flux_ratio.
    """
    paths = list(paths)
    if workers <= 1 or len(paths) < _MIN_FOR_POOL:
        return _serial(paths, ref_path, on_progress, check_cancel, gas, photometry)

    try:
        pool = _make_pool(workers, ref_path, gas, photometry)
    except Exception:                             # noqa: BLE001 - see _make_pool
        return _serial(paths, ref_path, on_progress, check_cancel, gas, photometry)

    out = []
    try:
        with pool:
            # map keeps submission order, which is what makes `used` stable.
            for i, res in enumerate(pool.map(_register_one, paths), start=1):
                if check_cancel is not None:
                    check_cancel()
                out.append(res)
                if on_progress is not None:
                    on_progress(i)
    except Exception as exc:                      # noqa: BLE001
        from ..core.tasks import Cancelled
        if isinstance(exc, Cancelled):
            raise
        # A pool that dies mid-run (the bundle case) must not lose the stack.
        return _serial(paths, ref_path, on_progress, check_cancel, gas, photometry)
    return out
