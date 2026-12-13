"""Stacking frames from two setups (sites / exposure lengths) at once.

Measured on his IC 410 frames (2026-12-13): a home 10 s frame carries 0.147 of a
Starfront 60 s frame's star flux and ~0.30 of its per-frame SNR. Sky-noise
normalisation alone leaves the home frames' stars ~2.5x too faint, so a mixed
master's brightness depends on which frames cover a pixel; equal weights make
the master worse than Starfront alone. Single-setup stacks must not change at all.
"""
import hashlib

import numpy as np
import pytest
from skimage.transform import SimilarityTransform, warp

from nocturne.stacking import stacker
from nocturne.stacking.stacker import StackOptions, run_stack
from tests.stacking.synthetic import make_star_field, write_color_fits


# --- single setup: byte-identical to the code before mixed-setup stacking ---

def _single_setup_subs(tmp_path):
    """Ten 10 s subs from one site, drifting and rotating so the canvas has
    partial-coverage edges, plus one satellite-like streak. Ten, not six: below
    ~8 frames nothing can exceed kappa=2.5 and sigma clip equals the average."""
    base = make_star_field(shape=(120, 120), n_stars=60, seed=21)
    paths = []
    for i in range(10):
        t = SimilarityTransform(rotation=np.deg2rad(i * 0.8),
                                translation=(i * 1.3, -i * 0.9))
        f = warp(base, t.inverse, order=1, preserve_range=True).astype(np.float32)
        f = f + np.random.default_rng(100 + i).normal(0, 0.004, f.shape).astype(np.float32)
        if i == 3:
            f[60, 10:110] += 0.5
        p = tmp_path / f"g{i}.fit"
        write_color_fits(p, f.astype(np.float32), exptime=10.0,
                         header={"SITELONG": 12.64})
        paths.append(str(p))
    return paths


def _sha(arr) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


# Generated from the code BEFORE run_stack learned about setups (da575d76),
# on this machine (macOS arm64, numpy/skimage/astroalign as pinned in .venv).
# Hashes the integrator's raw (master, coverage) as well as the written image.
_GOLDEN = {
    "average": ("221e804ffe20253e7c8d6371c451f215fd692eec0c2557b23d255b3d7b4dc416",
                "8622776bda829b6e2745cd8d2174da80d1d4db8ca3ab317a1c4a638a1314afe2",
                "2326c4e119996d6d6bc4201fc9286b08cccb9bec43512da7176283c2683744df"),
    "sigma_clip": ("7a61d94f93fa2091fa2f4f6df6ce05bd131c379c527f4ce6749d1ec95b213fe8",
                   "8622776bda829b6e2745cd8d2174da80d1d4db8ca3ab317a1c4a638a1314afe2",
                   "308ff15dd7cd57f572933a84115469ce2eb2c68360092e33f0df241211575161"),
}


@pytest.mark.parametrize("method", ["average", "sigma_clip"])
def test_single_setup_stack_is_byte_identical(tmp_path, monkeypatch, method):
    captured = {}
    for name in ("average_integrate", "sigma_clip_integrate"):
        real = getattr(stacker, name)

        def spy(*a, _real=real, **k):
            master, coverage = _real(*a, **k)
            captured["master"], captured["coverage"] = master, coverage
            return master, coverage
        monkeypatch.setattr(stacker, name, spy)

    paths = _single_setup_subs(tmp_path)
    r = run_stack(StackOptions(method, 2.5, paths, str(tmp_path / "m.fits"),
                               autocrop=False))
    got = (_sha(captured["master"]), _sha(captured["coverage"]), _sha(r.image.data))
    assert got == _GOLDEN[method]
