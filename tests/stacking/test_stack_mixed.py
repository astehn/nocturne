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


# --- mixed setups: matched on star signal, weighted by noise ---------------
#
# Setup A stands for Starfront (60 s, -99 deg): gain 1, noise 1. Setup B for
# home (10 s, +12 deg): gain 0.15, noise 0.5 — per-frame SNR 0.30 of A's, as
# measured on IC 410. Stars are rendered analytically at known positions, so the
# truth of every flux ratio is the gain.

_H, _W = 160, 240
_PSF = 1.5
_A = dict(gain=1.0, sky=100.0, noise=1.0, exptime=60.0, site=-99.4)
_B = dict(gain=0.15, sky=30.0, noise=0.5, exptime=10.0, site=12.6)


def _catalogue(seed=1, n=320):
    """Stars over a field wider than one frame, so a frame shifted in x still
    sees sky. Fluxes spread over 20x, like a real field: the photometry keeps
    the brightest unsaturated ones."""
    rng = np.random.default_rng(seed)
    xs = rng.uniform(6, _W + 80 - 6, n)
    ys = rng.uniform(6, _H - 6, n)
    amps = np.exp(rng.uniform(np.log(20), np.log(400), n))
    return xs, ys, amps


def _render(cat, ox, gain, sky, noise, seed, stars=True):
    xs, ys, amps = cat
    yy, xx = np.mgrid[0:_H, 0:_W]
    img = np.full((_H, _W), sky, np.float64)
    if stars:
        for x, y, a in zip(xs - ox, ys, amps):
            if -8 < x < _W + 8:
                img += gain * a * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * _PSF ** 2))
    if noise:
        img += np.random.default_rng(seed).normal(0, noise, img.shape)
    return img.astype(np.float32)


def _write(path, img, setup):
    write_color_fits(path, img, exptime=setup["exptime"],
                     header={"SITELONG": setup["site"],
                             "DATE-OBS": "2026-12-12T22:00:00"})
    return str(path)


def _frames(tmp_path, cat, setup, n, tag, ox=0.0, seed0=0, stars=True):
    return [_write(tmp_path / f"{tag}{i}.fit",
                   _render(cat, ox, setup["gain"], setup["sky"], setup["noise"],
                           seed0 + i, stars=stars), setup)
            for i in range(n)]


def _star_flux(master, cat, xs_keep):
    """Aperture flux of every catalogue star in the master, over its truth."""
    import sep
    m = np.ascontiguousarray(master.mean(axis=2), dtype=np.float32)
    sub = m - sep.Background(m).back()
    xs, ys, _ = cat
    sel = xs_keep(xs)
    truth = _render(cat, 0, 1.0, 0.0, 0.0, 0)
    got, _, _ = sep.sum_circle(sub, xs[sel], ys[sel], 6.0)
    want, _, _ = sep.sum_circle(truth, xs[sel], ys[sel], 6.0)
    return got / want


def _spy_integrators(monkeypatch):
    captured = {}
    for name in ("average_integrate", "sigma_clip_integrate"):
        real = getattr(stacker, name)

        def spy(*a, _real=real, **k):
            captured["master"], captured["coverage"] = _real(*a, **k)
            return captured["master"], captured["coverage"]
        monkeypatch.setattr(stacker, name, spy)
    return captured


@pytest.mark.parametrize("method", ["average", "sigma_clip"])
def test_mixed_stack_matches_signal(tmp_path, monkeypatch, method):
    """B frames are framed 60 px to the right, so x < 60 of the canvas is
    covered by A alone and the rest by both. Matched on noise only (the old
    path) B's stars arrive at 0.15 x 2 = 0.30 of A's and the shared area comes
    out ~28% fainter: a seam where coverage changes."""
    cat = _catalogue()
    paths = (_frames(tmp_path, cat, _A, 6, "a")
             + _frames(tmp_path, cat, _B, 4, "b", ox=60, seed0=50))
    captured = _spy_integrators(monkeypatch)
    r = run_stack(StackOptions(method, 3.0, paths, str(tmp_path / "m.fits"),
                               autocrop=False))

    assert r.rejected == []
    for p in paths:
        truth = 1.0 if "/a" in p.replace("\\", "/") else _B["gain"]
        assert r.flux_ratios[p] == pytest.approx(truth, rel=0.03), p

    only_a = np.median(_star_flux(r.image.data, cat, lambda x: (x > 8) & (x < 52)))
    both = np.median(_star_flux(r.image.data, cat, lambda x: (x > 68) & (x < _W - 8)))
    assert both / only_a == pytest.approx(1.0, abs=0.02)

    # Coverage stays a count of frames, weights or not.
    cov = captured["coverage"]
    assert np.all(cov[5:-5, 5:50] == 6)
    assert np.all(cov[5:-5, 70:_W - 5] == 10)


def _noise_over_signal(master, cat):
    """Background noise over a fixed set of star fluxes — the spec's measure."""
    import sep
    m = np.ascontiguousarray(master.mean(axis=2), dtype=np.float32)
    sub = m - sep.Background(m).back()
    xs, ys, _ = cat
    yy, xx = np.mgrid[0:_H, 0:_W]
    starfree = np.ones((_H, _W), bool)
    for x, y in zip(xs, ys):
        starfree &= (xx - x) ** 2 + (yy - y) ** 2 > 64
    starfree[:10] = starfree[-10:] = False
    starfree[:, :10] = starfree[:, -10:] = False
    bg = sub[starfree]
    noise = 1.4826 * np.median(np.abs(bg - np.median(bg)))
    sel = (xs > 10) & (xs < _W - 10)
    flux, _, _ = sep.sum_circle(sub, xs[sel], ys[sel], 6.0)
    return noise / np.median(flux)


@pytest.mark.parametrize("method", ["average", "sigma_clip"])
def test_mixed_stack_beats_equal_weights(tmp_path, method):
    """Each B frame is worth 0.30^2 = 0.09 of an A frame. Twenty of them add
    1.8 A-frames to six: ~12% less noise for the same signal, where equal
    weights would make the master worse than A alone (spec: 15.5 vs 16.9)."""
    cat = _catalogue(seed=3)
    a = _frames(tmp_path, cat, _A, 6, "a")
    b = _frames(tmp_path, cat, _B, 20, "b", seed0=100)
    alone = run_stack(StackOptions(method, 3.0, a, str(tmp_path / "a.fits"),
                                   autocrop=False))
    mixed = run_stack(StackOptions(method, 3.0, a + b, str(tmp_path / "m.fits"),
                                   autocrop=False))
    assert mixed.rejected == []
    assert _noise_over_signal(mixed.image.data, cat) < \
        0.95 * _noise_over_signal(alone.image.data, cat)


def test_unmeasurable_frame_is_rejected_plainly(tmp_path, monkeypatch):
    """A frame with no stars cannot register, so astroalign would reject it
    before photometry ever ran. To reach the photometry, registration is made
    to accept it (identity — B frames share A's framing here); the starless
    frame then meets the real measurement, which must reject it in words
    rather than hand the integrator a ratio of 0 or inf. Serial, so the patch
    reaches the registration (a spawned worker would not see it)."""
    from nocturne.stacking import parallel, register_pool
    from nocturne.stacking.register import RegistrationError

    real = register_pool.find_transform

    def lenient(src, ref):
        try:
            return real(src, ref)
        except RegistrationError:
            return np.eye(3)
    monkeypatch.setattr(register_pool, "find_transform", lenient)
    monkeypatch.setattr(stacker, "plan_workers", lambda: parallel.WorkerPlan(
        count=1, limiter="test", cores=1, ram_gb=64.0))

    cat = _catalogue(seed=5)
    paths = (_frames(tmp_path, cat, _A, 4, "a")
             + _frames(tmp_path, cat, _B, 3, "b", seed0=20))
    empty = _frames(tmp_path, cat, _B, 1, "empty", seed0=40, stars=False)[0]
    r = run_stack(StackOptions("sigma_clip", 3.0, paths + [empty],
                               str(tmp_path / "m.fits"), autocrop=False))
    assert r.rejected == [(empty, register_pool.TOO_FEW_STARS)]
    assert r.frame_count == 7 and empty not in r.flux_ratios
    assert register_pool.TOO_FEW_STARS == \
        "too few stars to compare brightness with the reference"


def test_mixed_drizzle_keeps_todays_unweighted_path(tmp_path, monkeypatch):
    """drizzle_clipped cannot take per-frame weights cleanly, and refusing a
    mixed set dropped mosaic panels. So drizzle runs exactly as before: no
    photometry, no weights."""
    seen = []
    monkeypatch.setattr(stacker, "register_frames",
                        lambda *a, **k: seen.append(k.get("photometry")) or [])
    cat = _catalogue()
    paths = _frames(tmp_path, cat, _A, 2, "a") + _frames(tmp_path, cat, _B, 2, "b")
    with pytest.raises(ValueError, match="not enough frames"):
        run_stack(StackOptions("drizzle", 3.0, paths, str(tmp_path / "m.fits")))
    assert seen == [False]


def test_a_frames_own_clipped_stars_are_left_out():
    """The reference's peak cap cannot see saturation in a longer frame."""
    from nocturne.stacking import register_pool
    lum = np.zeros((40, 40), dtype=np.float32)
    lum[9:12, 9:12] = 1.0      # clipped star: a plateau at the ceiling
    lum[30, 30] = 0.3          # ordinary star
    xs, ys = np.array([10.4, 30.0]), np.array([9.6, 30.0])
    assert register_pool._unclipped(lum, xs, ys).tolist() == [False, True]
    # No plateau, nothing clipped: the brightest star of a faint frame stays.
    lum[9:12, 9:12] = 0.0
    lum[10, 10] = 1.0
    assert register_pool._unclipped(lum, xs, ys).tolist() == [True, True]


def test_a_single_setup_stack_does_not_measure_photometry(tmp_path, monkeypatch):
    """Frames with no SITELONG and EXPTIME 0 are still one setup, (0.0, None):
    no photometry, no weights — today's path."""
    seen = []
    real = stacker.register_frames
    monkeypatch.setattr(stacker, "register_frames",
                        lambda *a, **k: seen.append(k.get("photometry")) or real(*a, **k))
    base = make_star_field(n_stars=40, seed=2)
    paths = []
    for i in range(4):
        p = tmp_path / f"z{i}.fit"
        write_color_fits(p, base, exptime=0.0)
        paths.append(str(p))
    r = run_stack(StackOptions("average", 2.5, paths, str(tmp_path / "m.fits")))
    assert seen == [False] and r.flux_ratios == {}


def test_setup_of_path_reads_the_header(tmp_path):
    from nocturne.stacking.stacker import _setup_of_path
    bare = tmp_path / "bare.fit"
    write_color_fits(bare, np.zeros((8, 8), np.float32), exptime=0.0)
    assert _setup_of_path(str(bare)) == (0.0, None)
    sited = tmp_path / "sited.fit"
    write_color_fits(sited, np.zeros((8, 8), np.float32), exptime=10.04,
                     header={"SITELONG": 12.64, "DATE-OBS": "2026-12-12T22:00:00"})
    assert _setup_of_path(str(sited)) == (10.0, 13)
    junk = tmp_path / "junk.fit"
    junk.write_bytes(b"not a fits file")
    # Unreadable: no vote, so one corrupt file cannot make a stack "mixed".
    assert _setup_of_path(str(junk)) is None
