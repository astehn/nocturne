import numpy as np
import pytest

from nocturne.stacking.integrate import average_integrate, sigma_clip_integrate


def _noisy(sigma, n, shape, rng, truth=5.0):
    return [(rng.normal(truth, sigma, shape).astype(np.float32), None, sigma)
            for _ in range(n)]


@pytest.mark.parametrize("which", ["average", "sigma_clip"])
def test_equal_sigma_matches_unweighted(which):
    rng = np.random.default_rng(1)
    bare = [rng.normal(5, 1, (6, 7)).astype(np.float32) for _ in range(12)]
    bare[4][2, 3] += 40.0          # an outlier for the clip to act on
    tagged = [(a, None, 2.5) for a in bare]
    if which == "average":
        (a, ca), (b, cb) = average_integrate(bare), average_integrate(tagged)
    else:
        (a, ca), (b, cb) = (sigma_clip_integrate(lambda f=f: iter(f), 3.0)
                            for f in (bare, tagged))
    assert np.allclose(a, b, atol=1e-6)
    assert np.array_equal(ca, cb)


def test_weighting_lowers_the_error_of_mixed_noise():
    rng = np.random.default_rng(2)
    shape = (40, 50)   # 2000 pixels
    frames = _noisy(1.0, 10, shape, rng) + _noisy(3.0, 10, shape, rng)
    weighted, _ = average_integrate(frames)
    plain, _ = average_integrate([a for a, _, _ in frames])
    assert np.var(weighted - 5.0) < np.var(plain - 5.0)


def test_clip_judges_each_sample_against_its_own_frames_noise():
    # 30 quiet frames (sigma 1) and 3 noisy ones (sigma 3), one pixel each.
    quiet = [(np.full((1, 1), 0.5 * (-1) ** i), None, 1.0) for i in range(30)]
    quiet[0] = (np.full((1, 1), 4.0), None, 1.0)         # 4 sigma_i off, own frame
    noisy = [(np.full((1, 1), v), None, 3.0) for v in (-0.5, 0.5, 4.5)]  # 1.5 sigma_i
    frames = quiet + noisy
    out, cov = sigma_clip_integrate(lambda: iter(frames), 3.0)
    keep = [f for f in frames if f[0][0, 0] != 4.0]
    expect, _ = average_integrate(keep)
    assert out[0, 0] == pytest.approx(float(expect[0, 0]), abs=1e-6)
    assert cov[0, 0] == 33
    # Precondition: the pooled rule, blind to per-frame noise, also clips the
    # noisy frame's ordinary 4.5 (1.5 sigma_i) -- the wrong verdict.
    bare = [f[0] for f in frames]
    pooled, _ = sigma_clip_integrate(lambda: iter(bare), 3.0)
    no_noisy_45 = [f[0] for f in frames if f[0][0, 0] not in (4.0, 4.5)]
    expect_pooled, _ = average_integrate(no_noisy_45)
    assert pooled[0, 0] == pytest.approx(float(expect_pooled[0, 0]), abs=1e-6)


def test_partial_validity_and_coverage():
    rng = np.random.default_rng(4)
    quiet = [(np.full((1, 3), 9.0), np.array([[True, True, False]]), 1.0)
             for _ in range(5)]
    noisy = [(np.full((1, 3), 2.0 + i), np.ones((1, 3), bool), 3.0) for i in range(3)]
    frames = quiet + noisy
    for out, cov in (average_integrate(frames),
                     sigma_clip_integrate(lambda: iter(frames), 10.0)):
        assert out[0, 2] == pytest.approx(3.0)       # mean of the noisy 2, 3, 4 only
        assert list(cov[0]) == [8, 8, 3]


def test_mixing_with_and_without_sigma_raises():
    a = np.zeros((2, 2), np.float32)
    for order in ([(a, None, 1.0), a], [a, (a, None, 1.0)], [(a, None, 1.0), (a, None)]):
        with pytest.raises(ValueError):
            average_integrate(order)
        with pytest.raises(ValueError):
            sigma_clip_integrate(lambda o=order: iter(o), 3.0)
