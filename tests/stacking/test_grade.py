from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from nocturne.stacking import grade as g
from nocturne.stacking.grade import (
    REASON_CLOUDS, REASON_MEASURE, REASON_SOFT, WARN_SKY,
    FrameStats, grade_frame, grade_frames, judge, upper_gate,
)
from tests.stacking.synthetic import make_star_field, write_cfa_fits, write_color_fits


def test_grade_frame_counts_stars(tmp_path):
    p = tmp_path / "s.fit"
    write_cfa_fits(p, make_star_field(n_stars=25, seed=3))
    stats = grade_frame(str(p))
    assert stats.star_count >= 10
    # write_cfa_fits stores raw ADU-scale counts (base * 1000, uint16), not
    # normalized 0..1 floats, so the background sits well under the ~1000-scale
    # star peaks rather than under 0.2.
    assert stats.background < 20.0


def test_grade_frames_flags_cloudy_outlier(tmp_path):
    paths = []
    for i in range(5):
        p = tmp_path / f"good{i}.fit"
        write_cfa_fits(p, make_star_field(n_stars=30, seed=i, bg=0.02))
        paths.append(str(p))
    cloudy = tmp_path / "cloudy.fit"
    # high background, few stars -> should be flagged not-included
    write_cfa_fits(cloudy, make_star_field(n_stars=3, seed=99, bg=0.6))
    paths.append(str(cloudy))

    graded = grade_frames(paths)
    by_path = {s.path: s for s in graded}
    assert by_path[str(cloudy)].included is False
    # sorted worst -> best: the cloudy frame is first
    assert graded[0].path == str(cloudy)


def _fs(path="f.fit", stars=800, fwhm=2.5, bg=1200.0, included=True, elongation=1.05):
    return FrameStats(path, stars, fwhm, bg, 0.5, included, elongation=elongation)


def test_upper_gate_is_median_plus_k_robust_sigma():
    import numpy as np
    vals = [2.0, 2.5, 3.0]
    med = 2.5
    mad = float(np.median(np.abs(np.asarray(vals) - med))) * 1.4826
    assert upper_gate(vals, 3.0) == pytest.approx(med + 3.0 * mad)


def test_upper_gate_is_not_poisoned_by_one_catastrophic_value():
    """The original purpose, preserved: a single wild frame must not widen the
    gate so far that everything passes. The MAD ignores it outright, where the
    old code needed an iterative clip to remove it."""
    vals = [2.0] * 20 + [2.1] * 20 + [50.0]
    gate = upper_gate(vals, 3.0)
    assert gate < 10.0          # the outlier does not set the scale
    assert gate > 2.1           # normal frames stay under it


def test_upper_gate_never_falls_below_the_median():
    """The bug the MAD replaced. Iteratively clipping the tail shrank the SD
    each pass and walked the gate downward, until on real data it sat BELOW the
    median — condemning most typical frames. Measured on 60 M31 subs at k=2.0:
    the elongation gate reached 1.132 against a median of 1.158 (37/60 rejected)
    and the background gate 6684 against a median near 15000 (41/60).

    A gate under the median cannot be an outlier test, whatever the inputs."""
    import numpy as np
    rng = np.random.default_rng(3)
    for skew in (1.0, 3.0, 10.0):
        # tight core, long upper tail — the shape that broke the old gate
        vals = list(rng.normal(1.15, 0.02, 50)) + list(1.15 + rng.exponential(0.1 * skew, 10))
        med = float(np.median(vals))
        for k in (2.0, 3.0, 4.0):
            assert upper_gate(vals, k) >= med, \
                f"gate fell below the median at k={k}, skew={skew}"


def test_upper_gate_is_monotonic_in_strictness():
    """Stricter must never keep MORE. The iterative version could invert,
    because a lower k clipped harder and shrank the SD faster."""
    import numpy as np
    rng = np.random.default_rng(7)
    vals = list(rng.normal(1.15, 0.03, 60)) + [1.5, 1.7, 1.8]
    assert upper_gate(vals, 2.0) <= upper_gate(vals, 3.0) <= upper_gate(vals, 4.0)


def test_judge_tight_distribution_rejects_nothing():
    # The property the old 3xMAD code failed: uniformly good, tightly
    # clustered sessions must keep every frame.
    stats = [_fs(path=f"f{i}.fit", stars=800 + i, fwhm=2.4 + 0.01 * i,
                 bg=1200.0 + i) for i in range(50)]
    judge(stats)
    assert all(s.included for s in stats)
    assert all(s.reason == "" for s in stats)


def test_judge_rejects_star_collapse_as_clouds():
    stats = [_fs(path=f"f{i}.fit") for i in range(20)]
    stats.append(_fs(path="cloudy.fit", stars=300))   # < 50% of median 800
    judge(stats)
    bad = stats[-1]
    assert bad.included is False
    assert bad.reason_code == "clouds"
    assert bad.reason.startswith(REASON_CLOUDS)


def test_judge_rejects_soft_fwhm_with_detail():
    stats = [_fs(path=f"f{i}.fit", fwhm=2.4 + 0.001 * i) for i in range(30)]
    stats.append(_fs(path="soft.fit", fwhm=6.0))
    judge(stats)
    bad = stats[-1]
    assert bad.included is False
    assert bad.reason_code == "soft_stars"
    assert bad.reason.startswith(REASON_SOFT)
    assert "6.0" in bad.reason        # measured value visible to the user


def test_judge_bright_sky_warns_but_keeps():
    stats = [_fs(path=f"f{i}.fit", bg=1200.0 + i) for i in range(30)]
    stats.append(_fs(path="twilight.fit", bg=2400.0))
    judge(stats)
    bright = stats[-1]
    assert bright.included is True
    assert bright.warning == WARN_SKY
    assert bright.reason == ""


def test_judge_strictness_relaxed_keeps_more_than_strict():
    stats = [_fs(path=f"f{i}.fit", fwhm=2.4) for i in range(30)]
    stats.append(_fs(path="edge.fit", fwhm=2.9))
    judge(stats, strictness="strict")
    strict_included = stats[-1].included
    judge(stats, strictness="relaxed")
    relaxed_included = stats[-1].included
    assert (not strict_included) or relaxed_included  # relaxed never harsher


def test_judge_zero_star_frames_dont_poison_fwhm_gate():
    # Zero-star frames carry a sentinel fwhm=0.0 (not a measurement). Mixed into
    # the FWHM gate's median/SD, they widen the gate enough to let a genuinely
    # soft (tracking-error) frame slip through. The FWHM gate must be computed
    # only from frames that actually have stars.
    stats = [_fs(path=f"f{i}.fit", stars=800, fwhm=2.4 + 0.1 * i / 29)
             for i in range(30)]
    stats += [_fs(path=f"cloud{i}.fit", stars=0, fwhm=0.0) for i in range(3)]
    stats.append(_fs(path="soft.fit", stars=800, fwhm=3.5))
    judge(stats, strictness="normal")
    by_path = {s.path: s for s in stats}

    soft = by_path["soft.fit"]
    assert soft.included is False
    assert soft.reason_code == "soft_stars"

    for i in range(3):
        cloud = by_path[f"cloud{i}.fit"]
        assert cloud.included is False
        assert cloud.reason_code == "clouds"


def test_judge_under_five_frames_keeps_all():
    stats = [_fs(path=f"f{i}.fit", stars=100 * (i + 1)) for i in range(4)]
    judge(stats)
    assert all(s.included for s in stats)


def test_judge_skips_error_frames_and_leaves_them_excluded():
    stats = [_fs(path=f"f{i}.fit") for i in range(10)]
    broken = FrameStats("bad.fit", 0, 0.0, 0.0, 0.0, False,
                        reason_code="measure_failed", reason=REASON_MEASURE,
                        error=True)
    stats.append(broken)
    judge(stats)
    assert broken.included is False
    assert broken.reason == REASON_MEASURE
    # its zero FWHM/bg must not have polluted the gates:
    assert all(s.included for s in stats[:-1])


def test_grade_frame_captures_exposure_and_target(tmp_path):
    p = tmp_path / "s.fit"
    write_cfa_fits(p, make_star_field(n_stars=25, seed=3))  # exptime=10.0
    stats = grade_frame(str(p))
    assert stats.exposure == pytest.approx(10.0)
    assert stats.error is False


def test_grade_frame_excludes_already_stacked_master(tmp_path):
    # A previously written master is a 3-plane RGB cube, the same shape
    # save_fits writes (H, W, 3) -> (3, H, W) on disk. It must never be
    # graded/measured like a raw sub, or it gets silently stacked into the
    # new run and its EXPTIME (the whole prior session) pollutes stats.
    p = tmp_path / "master.fit"
    write_color_fits(p, make_star_field(n_stars=25, seed=3))
    stats = grade_frame(str(p))
    assert stats.error is True
    assert stats.included is False
    assert stats.reason_code == "not_raw"
    assert stats.reason == "Stacked master, left out"      # spec 2026-09-28 §3


def test_grade_frame_unreadable_returns_error_verdict(tmp_path):
    p = tmp_path / "garbage.fit"
    p.write_bytes(b"this is not a FITS file")
    stats = grade_frame(str(p))
    assert stats.error is True
    assert stats.included is False
    assert stats.reason == REASON_MEASURE
    assert stats.reason_code == "measure_failed"


def test_grade_frames_strictness_kwarg(tmp_path):
    paths = []
    for i in range(6):
        p = tmp_path / f"g{i}.fit"
        write_cfa_fits(p, make_star_field(n_stars=30, seed=i, bg=0.02))
        paths.append(str(p))
    graded = grade_frames(paths, strictness="relaxed")
    assert all(s.included for s in graded)


def test_grade_frames_cancels_via_ambient_token(tmp_path):
    from nocturne.core.tasks import CancelToken, Cancelled, set_ambient, clear_ambient
    paths = []
    for i in range(3):
        p = tmp_path / f"g{i}.fit"
        write_cfa_fits(p, make_star_field(n_stars=25, seed=i))
        paths.append(str(p))
    tok = CancelToken()
    tok.cancel()
    set_ambient(tok)
    try:
        with pytest.raises(Cancelled):
            grade_frames(paths)
    finally:
        clear_ambient()


def test_grade_frame_bad_exptime_header_degrades_not_crashes(tmp_path):
    from astropy.io import fits as pyfits
    p = tmp_path / "badexp.fit"
    write_cfa_fits(p, make_star_field(n_stars=25, seed=3))
    with pyfits.open(str(p), mode="update") as hdul:
        hdul[0].header["EXPTIME"] = "bogus"
    stats = grade_frame(str(p))
    assert stats.error is True
    assert stats.included is False
    assert stats.reason_code == "measure_failed"


# --- roundness -----------------------------------------------------------------
# Trailing was invisible to grading BY CONSTRUCTION. FWHM is measured as
# 2.3548 * sqrt(a*b), the geometric mean of the two axes, which is unchanged when
# a star is stretched along one axis and squeezed along the other — and even for
# a pure stretch it moves far less than the elongation does. Measured on real
# M31 subs 2026-08-03: frame #15 had stars 70% longer than wide (a/b = 1.70) and
# sailed through every existing gate as a good frame.

def test_frame_stats_carries_elongation():
    from nocturne.stacking.grade import FrameStats
    s = FrameStats("f.fit", 800, 2.5, 1200.0, 0.5, True)
    assert s.elongation == pytest.approx(1.0), "round is the sane default"


def test_judge_rejects_a_trailed_frame():
    from nocturne.stacking.grade import REASON_TRAILED
    stats = [_fs(path=f"f{i}.fit", elongation=1.10 + 0.001 * i) for i in range(30)]
    stats.append(_fs(path="trailed.fit", elongation=1.70))
    judge(stats)
    bad = stats[-1]
    assert bad.included is False
    assert bad.reason_code == "trailed"
    assert bad.reason.startswith(REASON_TRAILED)
    assert "1.7" in bad.reason          # the measured value, visible to the user


def test_a_trailed_frame_is_not_caught_by_the_fwhm_gate():
    """The whole reason this metric exists. Stretching a star along one axis
    while squeezing the other leaves sqrt(a*b) — and therefore FWHM — untouched,
    so no FWHM threshold can ever see it."""
    stats = [_fs(path=f"f{i}.fit", fwhm=2.50, elongation=1.10) for i in range(30)]
    stats.append(_fs(path="trailed.fit", fwhm=2.50, elongation=1.90))
    judge(stats)
    assert stats[-1].included is False
    assert stats[-1].reason_code == "trailed", \
        "an identical FWHM means only the roundness test can reject this"


def test_round_frames_are_never_rejected_for_roundness():
    stats = [_fs(path=f"f{i}.fit", elongation=1.02 + 0.002 * i) for i in range(40)]
    judge(stats)
    assert all(s.included for s in stats)


def test_roundness_gate_follows_strictness():
    def run(strictness):
        stats = [_fs(path=f"f{i}.fit", elongation=1.10 + 0.01 * i) for i in range(20)]
        stats.append(_fs(path="edge.fit", elongation=1.45))
        judge(stats, strictness)
        return sum(1 for s in stats if s.included)
    assert run("strict") <= run("normal") <= run("relaxed")


def test_a_uniformly_trailed_session_is_not_all_rejected():
    """Same relative-to-the-session rule as the other gates: if every frame is
    equally elongated there is no outlier, and throwing the whole session away
    would leave the user with nothing. Documented behaviour, not an oversight."""
    stats = [_fs(path=f"f{i}.fit", elongation=1.60 + 0.001 * i) for i in range(30)]
    judge(stats)
    assert all(s.included for s in stats)


def test_measure_reports_elongation_from_the_pixels(tmp_path):
    """Exercises _measure itself. The judging tests above build FrameStats by
    hand, so they never proved the number is computed — or computed the right
    way up. Inverting it to b/a passed every one of them."""
    for stretch, expect in ((1.0, 1.0), (2.0, 2.0), (3.0, 3.0)):
        p = tmp_path / f"e{stretch}.fit"
        write_cfa_fits(p, make_star_field(shape=(160, 160), n_stars=60, seed=2,
                                          stretch=stretch))
        s = grade_frame(str(p))
        assert s.elongation == pytest.approx(expect, rel=0.35), \
            f"stretch {stretch} measured as elongation {s.elongation:.2f}"
        assert s.elongation >= 0.99, "elongation is a/b and must never be < 1"


def test_a_trailed_frame_measures_the_same_fwhm_as_a_round_one(tmp_path):
    """The justification for the whole metric, proved on pixels rather than
    asserted in a docstring: stretching one axis while squeezing the other
    leaves the geometric mean — and therefore FWHM — essentially unchanged."""
    p_round = tmp_path / "round.fit"
    p_trail = tmp_path / "trail.fit"
    write_cfa_fits(p_round, make_star_field(shape=(160, 160), n_stars=60, seed=4,
                                            stretch=1.0))
    write_cfa_fits(p_trail, make_star_field(shape=(160, 160), n_stars=60, seed=4,
                                            stretch=2.5))
    a, b = grade_frame(str(p_round)), grade_frame(str(p_trail))
    assert b.fwhm == pytest.approx(a.fwhm, rel=0.25), \
        "if FWHM could see trailing, roundness would be redundant"
    assert b.elongation > a.elongation * 1.8, "roundness must see what FWHM cannot"


def test_a_trailed_frame_scores_worse_so_it_is_not_chosen_as_reference(tmp_path):
    """include[0] is the frame every other frame is registered against. A
    trailed reference degrades the whole stack, so elongation belongs in the
    score and not only in the gate."""
    p_round = tmp_path / "r.fit"
    p_trail = tmp_path / "t.fit"
    write_cfa_fits(p_round, make_star_field(shape=(160, 160), n_stars=60, seed=6,
                                            stretch=1.0))
    write_cfa_fits(p_trail, make_star_field(shape=(160, 160), n_stars=60, seed=6,
                                            stretch=2.5))
    assert grade_frame(str(p_trail)).score < grade_frame(str(p_round)).score


def test_score_prefers_the_rounder_of_two_otherwise_identical_frames():
    """The score picks the reference every other frame is registered against, so
    elongation has to count here as well as at the gate. Tested directly because
    two real frames never differ in only one measurement — comparing measured
    frames let the elongation term be deleted with every test still passing."""
    from nocturne.stacking.grade import _score
    round_frame = _score(star_count=800, fwhm=2.4, background=0.02, elongation=1.05)
    trailed = _score(star_count=800, fwhm=2.4, background=0.02, elongation=1.80)
    assert trailed < round_frame, "elongation is not affecting the score"
    assert trailed == pytest.approx(round_frame * (1.05 / 1.80), rel=1e-6)


# --- choosing the registration reference (2026-08-18) ------------------------

def _stat(path, stars, fwhm, elong=1.1, included=True):
    return FrameStats(path, stars, fwhm, 0.001, 0.0, included, elongation=elong)


def test_the_reference_is_the_sharpest_frame_not_the_highest_scoring_one():
    """Found 2026-08-18 on Andreas's one difficult session (MilkyWay_sub).

    `_score` multiplies a RAW UNBOUNDED star count by bounded quality terms, so
    when transparency varies the count swamps everything. Measured across four
    real sessions, the score's correlation with FWHM degrades as star count
    varies and INVERTS on the difficult one: -0.969 at 1.27x star spread,
    -0.917 at 1.71x, -0.863 at 2.62x, and +0.698 at 2.99x. There it chose a
    reference of FWHM 2.95 when a 2.14 frame was available — 38% softer — and
    `run_stack` registers the entire session against `paths[0]`.

    Star count belongs in reference selection as a THRESHOLD (enough stars to
    solve a transform) and not as a weight. Sharpness and roundness decide.
    """
    from nocturne.stacking.grade import pick_reference
    # the real pattern: clear frames are soft, thinner frames are sharp
    stats = ([_stat(f"soft{i}.fit", stars=850, fwhm=2.95) for i in range(6)]
             + [_stat(f"sharp{i}.fit", stars=300, fwhm=2.15) for i in range(6)])
    ref = pick_reference(stats)
    assert ref is not None and ref.path.startswith("sharp"), (
        f"picked {ref.path if ref else None} — the score's raw star count won again")


def test_a_trailed_frame_is_not_chosen_however_sharp_it_measures():
    """FWHM is blind to trailing by construction: 2.3548*sqrt(a*b) is the
    geometric mean of the axes, so a stretched star scores the same as a round
    one. Aligning a whole session to a trailed reference is the fault elongation
    was added to `_score` to prevent, and it must survive here too."""
    from nocturne.stacking.grade import pick_reference
    stats = [_stat("trailed.fit", stars=900, fwhm=2.10, elong=1.80),
             _stat("round.fit", stars=880, fwhm=2.25, elong=1.05)]
    assert pick_reference(stats).path == "round.fit"


def test_a_frame_with_too_few_stars_to_register_is_not_chosen():
    """The threshold half. Registration solves a transform from star patterns;
    the sharpest frame in the session is useless as a reference if almost
    nothing was detected in it."""
    from nocturne.stacking.grade import pick_reference
    stats = [_stat("empty.fit", stars=4, fwhm=1.50),
             _stat("normal.fit", stars=600, fwhm=2.30)]
    assert pick_reference(stats).path == "normal.fit"


def test_rejected_frames_are_never_chosen_as_the_reference():
    from nocturne.stacking.grade import pick_reference
    stats = [_stat("rejected.fit", stars=900, fwhm=1.90, included=False),
             _stat("kept.fit", stars=600, fwhm=2.40, included=True)]
    assert pick_reference(stats).path == "kept.fit"


def test_pick_reference_copes_when_nothing_qualifies():
    """A session where every frame is below the star threshold must still stack:
    fall back to the best of what there is rather than returning nothing."""
    from nocturne.stacking.grade import pick_reference
    stats = [_stat("a.fit", stars=6, fwhm=3.0), _stat("b.fit", stars=8, fwhm=2.2)]
    ref = pick_reference(stats)
    assert ref is not None and ref.path == "b.fit"
    assert pick_reference([]) is None


# --- a rejection must be meaningful, not merely relative (2026-09-01) --------

def _frames(fwhms, elong=None):
    from nocturne.stacking.grade import FrameStats
    elong = elong or [1.10] * len(fwhms)
    return [FrameStats(f"/x/{i}.fit", 900, f, 0.02, 1.0, True, elongation=e)
            for i, (f, e) in enumerate(zip(fwhms, elong))]


def test_a_uniformly_good_session_loses_nothing():
    """THE bug. The gate was median + k*MAD with no floor, so a session where
    every frame is excellent still lost its worst few — 'rejecting frames in
    order to have some rejections'.

    Measured on Andreas' M 45: MAD of 0.0299 px, and one frame rejected for
    exceeding the gate by 0.001 px. These FWHMs span 0.1 px, which is what a
    good night actually looks like.
    """
    import numpy as np
    from nocturne.stacking.grade import judge
    rng = np.random.default_rng(0)
    # Shaped so the RELATIVE gate WOULD reject: a tight core plus a handful a
    # few percent softer, which is what M 45 looks like. A plain normal draw
    # does not reliably produce one, and the first version of this test passed
    # with the floor removed — proving nothing.
    fwhms = list(np.round(rng.normal(2.45, 0.02, 194), 3)) + [2.58] * 6
    stats = _frames(fwhms)
    judge(stats, "normal")
    soft = [s for s in stats if s.reason_code == "soft_stars"]
    assert not soft, (
        f"{len(soft)} frames rejected from a session spanning "
        f"{max(s.fwhm for s in stats) - min(s.fwhm for s in stats):.2f} px")


def test_a_genuinely_soft_frame_is_still_rejected():
    """The floor must not turn the gate off. M 45's worst frame is 3.74 px
    against a 2.45 median — 53% softer — and that one should go."""
    from nocturne.stacking.grade import judge
    stats = _frames([2.45] * 199 + [3.74])
    judge(stats, "normal")
    assert stats[-1].reason_code == "soft_stars", stats[-1].reason
    assert sum(1 for s in stats if not s.included) == 1


def test_a_uniformly_round_session_is_not_called_trailed():
    """Same flaw in the roundness gate: on M 16 it rejected 46 frames (12.6%),
    the mildest only 7.1% more elongated than the session median."""
    import numpy as np
    from nocturne.stacking.grade import judge
    rng = np.random.default_rng(1)
    e = list(np.round(rng.normal(1.16, 0.02, 200), 3))
    stats = _frames([2.45] * 200, e)
    judge(stats, "normal")
    trailed = [s for s in stats if s.reason_code == "trailed"]
    assert not trailed, f"{len(trailed)} frames called trailed on a round session"


def test_a_genuinely_trailed_frame_is_still_rejected():
    from nocturne.stacking.grade import judge
    stats = _frames([2.45] * 199 + [2.45], [1.16] * 199 + [1.70])
    judge(stats, "normal")
    assert stats[-1].reason_code == "trailed", stats[-1].reason


def test_the_verdict_says_enough_to_check_it():
    """It printed one decimal on a decision made in hundredths, so two frames
    both showing 'FWHM 2.6' got opposite verdicts and the explanation read
    'FWHM 2.6 vs limit 2.6'."""
    from nocturne.stacking.grade import judge
    stats = _frames([2.45] * 199 + [3.74])
    judge(stats, "normal")
    # The cell carries the two numbers a user checks the decision against; the
    # percentage moved to the tooltip when the column turned out to hold 36
    # characters and the single string needed 77. Both are still guarded.
    reason = stats[-1].reason
    assert "3.74" in reason, reason
    assert "2." in reason, f"no limit to compare against: {reason}"
    detail = stats[-1].reason_detail
    assert "%" in detail, f"no sense of how far over: {detail}"


def test_strictness_still_means_something_with_a_floor():
    """A FIXED floor silently overrode the knob: an edge frame 13.7% softer than
    its session was kept even on Strict, which is the setting for someone who
    wants to trade frames for resolution. The floor scales with strictness."""
    from nocturne.stacking.grade import judge
    base = [2.4 + 0.3 * i / 29 for i in range(30)]
    kept = {}
    for level in ("relaxed", "normal", "strict"):
        stats = _frames(base + [2.9])
        judge(stats, level)
        kept[level] = stats[-1].included
    assert kept["relaxed"] is True, "relaxed should keep an edge frame"
    assert kept["strict"] is False, "strict should still be able to reject one"


def test_relaxed_keeps_more_than_strict_on_real_shaped_data():
    """The knob must move monotonically, not just differ at one value."""
    import numpy as np
    from nocturne.stacking.grade import judge
    rng = np.random.default_rng(3)
    fwhms = list(np.round(rng.normal(2.45, 0.02, 180), 3)) + \
            [2.62] * 10 + [2.85] * 6 + [3.6] * 4
    counts = {}
    for level in ("relaxed", "normal", "strict"):
        stats = _frames(fwhms)
        judge(stats, level)
        counts[level] = sum(1 for s in stats if not s.included)
    assert counts["relaxed"] <= counts["normal"] <= counts["strict"], counts
    assert counts["strict"] > counts["relaxed"], f"the knob does nothing: {counts}"


def test_trailing_is_judged_more_tightly_than_softness():
    """Two independent reasons agreeing. Physically, soft frames average out
    while trailed ones smear in a consistent direction and accumulate. And from
    use — Andreas, 2026-09-01 — trailing rejection "works good as it is", and
    the trailing IS visible in a finished stack.

    Measured: at a 5% roundness floor three of his four sessions reject exactly
    what the old purely-relative gate did; at 15% M 16 would drop from 52 to 21.
    """
    from nocturne.stacking.grade import (STRICTNESS_FLOOR, STRICTNESS_FLOOR_ROUND)
    for level in ("relaxed", "normal", "strict"):
        assert STRICTNESS_FLOOR_ROUND[level] < STRICTNESS_FLOOR[level], level


def test_a_mildly_elongated_frame_is_still_rejected():
    """The roundness floor must stay tight enough to keep catching what it
    caught. 8% more elongated than the session median is over the 5% floor."""
    from nocturne.stacking.grade import judge
    stats = _frames([2.45] * 60, [1.16] * 59 + [1.16 * 1.08])
    judge(stats, "normal")
    assert stats[-1].reason_code == "trailed", stats[-1].reason


def test_a_frame_barely_rounder_than_its_neighbours_is_kept():
    """But 3% is still noise, and that was M 45's complaint."""
    from nocturne.stacking.grade import judge
    stats = _frames([2.45] * 60, [1.16] * 59 + [1.16 * 1.03])
    judge(stats, "normal")
    assert stats[-1].included, stats[-1].reason


# --- obstruction: something large in the frame -----------------------------
#
# Andreas' scope tracked into his house at the end of two nights (2026-09-07).
# 196 of 2,535 frames — 33 minutes of a 340-minute session — are photographs of
# a roof, and grading called them OK. Nothing measured could see it: a roof is
# DARK, so globalback read 1161-1192 against a clean frame's 1174, and the stars
# that remain are perfectly round and sharp.

def _stats(spreads, **kw):
    return [g.FrameStats(f"/x/{i}.fit", kw.get("stars", 500), 3.0, 0.02, 1.0, True,
                         elongation=1.1, bg_spread=float(s))
            for i, s in enumerate(spreads)]


def test_an_obstructed_frame_is_rejected_and_says_why():
    stats = _stats([0.25] * 40 + [4.2])
    g.judge(stats, "normal")
    bad = stats[-1]
    assert not bad.included
    assert bad.reason_code == "obstructed"
    # Plain words are what makes this verdict usable by someone who has never
    # heard of a background model; they live in the tooltip now because the
    # column cannot hold them, but they must still exist.
    assert "roof" in bad.reason_detail   # names what it might be, in plain words
    assert "4.2" in bad.reason           # and the measurement that decided it
    assert all(s.included for s in stats[:-1]), "clean frames were caught too"


def test_a_uniformly_structured_session_keeps_everything():
    """The rule the other gates already follow, and the reason this gate can
    never be an absolute threshold.

    Measured across 14 of Andreas' sessions: deep-sky background spread sits at
    0.19-1.62, but wide-field Milky Way frames sit at 22 and 176 — the galactic
    plane across the frame IS real background structure. Any fixed number that
    catches a roof would delete every Milky Way frame he owns. Verified against
    the real 316-frame session: 0 rejected.
    """
    stats = _stats([170.0, 175.0, 176.0, 178.0, 180.0, 191.0] * 8)
    g.judge(stats, "normal")
    assert all(s.included for s in stats)


def test_strict_does_not_cut_into_a_tight_clean_core():
    """This metric's normal population is unusually tight, which breaks a
    k-sigma gate at low k.

    The fixture matches the shape MEASURED on the real 2,535-frame session — a
    dense core around 0.27 plus an obstructed tail — because the shape is the
    whole point. A first version used five tidy values and no tail; its MAD was
    small enough that the k=2 gate cleared every one of them, so it passed
    whichever floor was in force and could not tell the two apart.

    With the real shape, k=2 puts the gate at ~0.43, INSIDE the clean core: 432
    frames (17%) went, including ones that are visibly clean noise. FLOOR_SPREAD
    holds it at twice the session median instead.
    """
    rng = np.random.default_rng(0)
    core = list(np.clip(rng.normal(0.27, 0.06, 200), 0.15, None))
    tail = [1.3, 2.4, 4.0, 4.2, 5.5, 8.5]          # the roof
    clean_but_high = 0.45                           # rendered and checked: clean
    stats = _stats(core + tail + [clean_but_high])
    g.judge(stats, "strict")
    victim = stats[-1]
    assert victim.included, (
        f"Strict rejected a clean frame at {clean_but_high} in a session whose "
        "median is 0.27 — the gate has fallen into the normal population")
    assert sum(1 for s in stats if s.reason_code == "obstructed") == len(tail), \
        "the obstructed tail should still go"


def test_the_obstruction_gate_is_not_a_quality_dial():
    """Relaxed, normal and strict must agree closely. This gate answers
    'is something in the frame', not 'how good is this frame'; if it varied
    sharply with strictness, choosing Strict would start eating clean data."""
    spreads = [0.25] * 60 + [4.0, 4.2, 5.1]
    counts = []
    for strictness in ("relaxed", "normal", "strict"):
        stats = _stats(spreads)
        g.judge(stats, strictness)
        counts.append(sum(1 for s in stats if s.reason_code == "obstructed"))
    assert counts[0] == counts[1] == counts[2] == 3, counts


def test_an_obstructed_frame_is_not_chosen_as_the_reference():
    """Everything registers against one frame, and it must not be a roof.

    The guarantee comes from the GATE, not from scoring: pick_reference filters
    on `included`, so excluding a frame removes it from candidacy. bg_spread was
    briefly added to _score as well, on the assumption that it was needed; it
    was not, and checking that assumption is what removed it.
    """
    stats = _stats([0.25] * 20)
    # The roofed frame is otherwise the BEST candidate: sharpest and roundest,
    # so it would win pick_reference outright if the gate did not exclude it.
    roofed = g.FrameStats("/x/roof.fit", 900, 1.5, 0.02, 99.0, True,
                          elongation=1.0, bg_spread=4.2)
    stats.append(roofed)
    g.judge(stats, "normal")
    assert not roofed.included
    assert g.pick_reference(stats) is not roofed


def test_spread_is_measured_and_carried():
    """A flat frame reads low; a frame with a big soft gradient reads high."""
    rng = np.random.default_rng(0)
    n = g._SPREAD_MIN_EDGE * 2
    flat = rng.normal(100.0, 5.0, (n, n)).astype(np.float32)
    ramp = flat + np.linspace(0, 120, n, dtype=np.float32)[None, :]
    assert g._measure(flat)[4] < g._measure(ramp)[4] / 5


def test_a_frame_too_small_to_measure_reports_nothing_rather_than_noise():
    """sep fits the background on 64px boxes, so a small frame gives a handful
    contaminated by star flux: the suite's own 80x80 fixtures read 4 to 29 where
    a real sub reads 0.19. Reporting that as an obstruction would reject
    synthetic and small-sensor frames wholesale, so it reports 0 — not measured —
    and judge() skips it."""
    rng = np.random.default_rng(1)
    small = rng.normal(100.0, 5.0, (80, 80)).astype(np.float32)
    assert g._measure(small)[4] == 0.0

    stats = _stats([0.0] * 30)          # a whole session of unmeasured frames
    g.judge(stats, "strict")
    assert all(s.included for s in stats), "unmeasured frames were rejected"


def test_every_verdict_fits_the_column_it_is_shown_in():
    """The Verdict cell elides from the RIGHT, and the numbers are on the right.

    Measured 2026-09-08 under cocoa: the column is 285px in the default dialog
    and the font runs 5.92px/char, so 48 characters fit. Before this, every
    verdict overflowed — the shortest needed 437px against 209px of column —
    and what a user lost was always the measurement that justified the verdict.

    Driven from judge() rather than from the constants, so a longer *number*
    (a four-digit star count, a two-decimal gate) fails here too, not just a
    longer phrase.
    """
    from nocturne.stacking.grade import VERDICT_MAX_CHARS, judge

    # One session containing every rejection the grader can produce at once.
    stats = _frames([2.4] * 60)
    for s in stats:
        s.star_count, s.elongation, s.bg_spread = 4000, 1.00, 0.30
    stats[0].star_count = 12                        # clouds
    stats[1].fwhm = 9.87                            # soft
    stats[2].elongation = 3.99                      # trailed
    stats[3].bg_spread = 99.9                       # obstructed
    judge(stats, "normal")

    seen = {s.reason_code for s in stats if s.reason_code}
    assert seen >= {"clouds", "soft_stars", "trailed", "obstructed"}, seen

    for s in stats:
        for text in (s.reason, s.warning):
            if text:
                assert len(text) <= VERDICT_MAX_CHARS, (
                    f"{len(text)} chars, budget {VERDICT_MAX_CHARS}: {text}")


def test_the_long_form_survives_where_the_short_one_cannot():
    """Shortening the cell must not delete the explanation, only relocate it."""
    from nocturne.stacking.grade import judge

    stats = _frames([2.4] * 60)
    for s in stats:
        s.star_count, s.bg_spread = 500, 0.30
    stats[0].bg_spread = 99.9
    judge(stats, "normal")

    bad = stats[0]
    assert bad.reason_code == "obstructed"
    assert len(bad.reason_detail) > len(bad.reason)
    assert "roof" in bad.reason_detail
    assert "noise" in bad.reason_detail


def test_grading_records_when_each_frame_was_taken(tmp_path):
    """The frame list sorts by capture time; grade_frame is where it is read —
    on the success path and on a failure path, because a rejected frame still
    has to find its place in time."""
    from nocturne.stacking.capture_time import from_date_obs, from_filename
    good = tmp_path / "Light_X_10.0s_LP_20260921-221941.fit"
    write_color_fits(good, make_star_field(n_stars=25, seed=3),
                     header={"DATE-OBS": "2026-09-21T20:19:21"})
    broken = tmp_path / "Light_X_10.0s_LP_20260921-223009.fit"
    broken.write_bytes(b"not a fits file")
    assert grade_frame(str(good)).captured == from_date_obs("2026-09-21T20:19:21")
    failed = grade_frame(str(broken))
    assert failed.error and failed.captured == from_filename(str(broken))


# --- each night against its own limits (spec 2026-09-27 §3; §9.3) -----------

_EVE_21 = datetime(2026, 9, 21, 20, 0, tzinfo=timezone.utc)
_EVE_26 = datetime(2026, 9, 26, 20, 0, tzinfo=timezone.utc)


def _timed(fwhms, start, name, elong=1.05):
    out = []
    for i, f in enumerate(fwhms):
        s = _fs(f"{name}{i:02d}.fit", fwhm=f, elongation=elong)
        s.captured = start + timedelta(minutes=2 * i)
        out.append(s)
    return out


def _sh2_108_shaped():
    """The 21st: a windy night, stars 3.0-3.1 px, one frame at 4.0. The 26th:
    calm, 2.5-2.7 px, most at 2.6. The shape of his real folder (spec §1)."""
    soft = [3.0, 3.05, 3.1] * 6 + [4.0]
    sharp = [2.5, 2.6, 2.6, 2.6, 2.7] * 8
    return _timed(soft, _EVE_21, "a"), _timed(sharp, _EVE_26, "b")


def test_a_softer_night_keeps_its_best_frames():
    soft, sharp = _sh2_108_shaped()
    judge(soft + sharp, "normal")
    assert [s.fwhm for s in soft if not s.included] == [4.0], \
        "the 21st was judged against the 26th's stars"
    assert all(s.included for s in sharp)


def test_judged_together_the_same_frames_lose_the_soft_night():
    """What per-night judging changes: the same frames with no capture time
    are one group, as every folder was before, and most of the 21st goes."""
    soft, sharp = _sh2_108_shaped()
    for s in soft + sharp:
        s.captured = None
    judge(soft + sharp, "normal")
    assert sum(1 for s in soft if s.included) <= len(soft) // 3
    assert all(s.included for s in sharp)


def _verdicts(stats):
    return [(s.included, s.reason_code, s.reason, s.reason_detail, s.warning)
            for s in stats]


@pytest.mark.parametrize("strictness", ["relaxed", "normal", "strict"])
def test_a_one_night_folder_is_judged_exactly_as_before(strictness):
    """One night is one group: the verdicts equal those of the same frames
    judged as a single set, which is what judge() did before nights."""
    fwhms = [2.5, 2.6, 2.4, 2.55, 3.3, 2.5, 2.45, 2.6, 2.9, 2.5, 2.52, 2.48]
    elongs = [1.05, 1.06, 1.04, 1.3, 1.05, 1.05, 1.07, 1.05, 1.06, 1.05, 1.04, 1.05]
    # 20:00 UTC to 00:24 UTC the next day: across midnight, still one night.
    timed = [_fs(f"t{i}.fit", fwhm=f, elongation=e, stars=800 if i != 7 else 200)
             for i, (f, e) in enumerate(zip(fwhms, elongs))]
    for i, s in enumerate(timed):
        s.captured = _EVE_21 + timedelta(minutes=24 * i)
    plain = [_fs(f"t{i}.fit", fwhm=f, elongation=e, stars=800 if i != 7 else 200)
             for i, (f, e) in enumerate(zip(fwhms, elongs))]
    judge(timed, strictness)
    judge(plain, strictness)
    assert _verdicts(timed) == _verdicts(plain)
    assert any(not s.included for s in timed), "the fixture must reject something"


def test_a_night_too_small_to_judge_keeps_every_frame():
    """Four frames are too few to set a limit from, as in a folder of four:
    kept whole — while the night beside it is judged as usual."""
    tiny = _timed([2.5, 2.5, 2.5, 6.0], _EVE_21, "t")
    night = _timed([2.5, 2.6, 2.4] * 4 + [4.0], _EVE_26, "n")
    judge(tiny + night, "normal")
    assert all(s.included and not s.reason for s in tiny)
    assert [s.fwhm for s in night if not s.included] == [4.0]


def test_frames_without_a_capture_time_are_judged_as_a_group_of_their_own():
    dated = _timed([2.5, 2.6, 2.7] * 4, _EVE_26, "d")
    undated = [_fs(f"u{i}.fit", fwhm=f) for i, f in enumerate([3.0, 3.05, 3.1, 3.0, 3.05])]
    judge(dated + undated, "normal")
    assert all(s.included for s in undated), "judged against the dated night's limit"
    assert all(s.included for s in dated)


def test_error_frames_stay_out_whichever_night_they_fall_in():
    soft, sharp = _sh2_108_shaped()
    broken = _fs("broken.fit")
    broken.error, broken.included = True, False
    broken.reason_code, broken.reason = "measure_failed", REASON_MEASURE
    broken.captured = _EVE_21
    judge([broken] + soft + sharp, "normal")
    assert broken.included is False and broken.reason == REASON_MEASURE


def test_grading_keeps_the_site_so_the_night_is_the_sites(tmp_path):
    from tests.stacking.synthetic import make_star_field, write_color_fits
    p = tmp_path / "Light_X_10.0s_LP_20261013-010000.fit"
    write_color_fits(p, make_star_field(shape=(64, 64)),
                     header={"DATE-OBS": "2026-10-13T06:00:00", "SITELONG": -104.0})
    s = grade_frame(str(p))
    assert s.site_long == -104.0
    from datetime import date
    from nocturne.stacking.nights import night_key
    assert night_key(s) == date(2026, 10, 12)      # 23:04 solar at the site, the 12th's


def test_a_frame_without_a_site_grades_with_none(tmp_path):
    from tests.stacking.synthetic import make_star_field, write_color_fits
    p = tmp_path / "a.fit"
    write_color_fits(p, make_star_field(shape=(64, 64)))
    assert grade_frame(str(p)).site_long is None


# --- trailing that only the bright stars show (2026-12-15) -------------------
#
# A jolt part-way through an exposure leaves every star a tail at a few percent
# of its peak. On a bright star that tail is far above the noise; on a faint one
# it is below the detection threshold, and faint stars are ~90% of what sep
# finds — so the all-star median read 1.18 on his IC 410 frame whose 50
# brightest stars were 3.63x long.

def _tailed_field(seed=0, tail=0.06, shape=(700, 700)):
    rng = np.random.default_rng(seed)
    img = rng.normal(0.0, 1.0, shape).astype(np.float32) + 100.0
    yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
    def star(y, x, peak):
        core = peak * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.4 ** 2))
        # the tail: the star's position held for a moment 1..14 px to the left
        t = np.zeros(shape, np.float32)
        for d in range(1, 15):
            t += np.exp(-((xx - (x - d)) ** 2 + (yy - y) ** 2) / (2 * 1.4 ** 2))
        return core + tail * peak * t
    for _ in range(400):                                # faint: tail invisible
        img += star(rng.uniform(20, shape[0] - 20), rng.uniform(30, shape[1] - 20),
                    rng.uniform(12, 25))
    for _ in range(60):                                 # bright: tail obvious
        img += star(rng.uniform(20, shape[0] - 20), rng.uniform(30, shape[1] - 20),
                    rng.uniform(600, 900))
    return img


def test_measure_sees_a_tail_that_only_the_bright_stars_show():
    star_count, _f, _b, elong, _s, bright = g._measure(_tailed_field(tail=0.06))
    assert star_count > 200
    assert elong < 1.3, "precondition: the all-star median must miss this tail"
    assert bright > 2.0, f"the bright stars' tail went unseen ({bright:.2f})"
    _c, _f, _b, elong0, _s, bright0 = g._measure(_tailed_field(tail=0.0))
    assert bright0 < 1.3, "round bright stars must read round"


def test_measure_leaves_bright_elongation_unmeasured_with_too_few_stars():
    img = np.random.default_rng(1).normal(100.0, 1.0, (400, 400)).astype(np.float32)
    assert g._measure(img)[5] == 0.0


def _bright_session(n=40):
    stats = [_fs(path=f"f{i}.fit", elongation=1.15 + 0.002 * (i % 10))
             for i in range(n)]
    for i, s in enumerate(stats):
        s.bright_elongation = 1.08 + 0.002 * (i % 10)
    return stats


@pytest.mark.parametrize("strictness", ["relaxed", "normal", "strict"])
def test_a_frame_with_trailed_bright_stars_is_rejected(strictness):
    stats = _bright_session()
    jolted = _fs(path="jolted.fit", elongation=1.16)    # all-star median: normal
    jolted.bright_elongation = 3.63
    stats.append(jolted)
    judge(stats, strictness)
    assert not jolted.included and jolted.reason_code == "trailed"
    assert "3.63" in jolted.reason and "brightest" in jolted.reason_detail
    assert all(s.included for s in stats if s is not jolted)


def test_the_bright_gate_never_changes_a_verdict_the_old_gates_made():
    """His rule from 2026-09-01: trailing rejection "works good as it is". The
    new gate may only ADD rejections. Every frame an old gate rejects here ALSO
    has trailed bright stars, so a bright gate placed ahead of any of them
    relabels it — a roofed frame turning "trailed" splits the verdict's
    late-night "something in the way" cluster."""
    def session():
        stats = [_fs(path=f"f{i}.fit", fwhm=2.4 + 0.01 * (i % 7),
                     elongation=1.12 + 0.01 * (i % 9)) for i in range(50)]
        for i, s in enumerate(stats):
            s.bg_spread = 0.30 + 0.01 * (i % 5)
        stats[3].elongation = 1.8                       # all-star trailed
        stats[9].fwhm = 3.6                             # soft
        stats[14].bg_spread = 4.0                       # roof
        stats[20].star_count = 100                      # clouds
        stats[27].background = 9000.0                   # bright sky (kept)
        return stats
    old, new = session(), session()
    for i, s in enumerate(new):
        s.bright_elongation = 1.05 + 0.003 * (i % 11)
    for i in (3, 9, 14, 20):
        new[i].bright_elongation = 2.5
    # 27 keeps round bright stars: a bright-sky frame is only WARNED, so a
    # trailed one is rightly a new rejection — not what this test is about.
    new[33].bright_elongation = 2.5                     # the only NEW rejection
    judge(old)
    judge(new)
    for i, (o, n) in enumerate(zip(old, new)):
        if i == 33:
            assert o.included and not n.included and n.reason_code == "trailed"
            continue
        assert (n.included, n.reason_code, n.reason, n.warning) == \
               (o.included, o.reason_code, o.reason, o.warning), i
    assert old[14].reason_code == "obstructed" and old[27].warning


def test_unmeasured_bright_elongation_is_left_out_of_the_bright_gate():
    stats = _bright_session()
    for s in stats[:30]:
        s.bright_elongation = 0.0            # e.g. frames with under 50 stars
    judge(stats)
    assert all(s.included for s in stats)


def test_a_frame_with_trailed_bright_stars_is_never_the_reference():
    """The gate keeps it out of the pool; the ranking itself is left alone, so
    the reference (and with it the master's framing) changes for no other frame."""
    stats = _bright_session()
    for s in stats:
        s.fwhm = 2.40
    jolted = stats[0]
    jolted.fwhm, jolted.bright_elongation = 2.10, 3.0  # the sharpest, by FWHM
    judge(stats)
    ref = g.pick_reference(stats)
    assert ref is not None and ref is not jolted


# IC 1805, 6 Dec 2026: 133 of 272 frames clouded out completely (0 stars,
# background evenness ~0.3). Judged with them, the night's "typical" frame was
# a cloud frame: the star floor fell to 15 and kept frames of 76-913 stars, and
# the obstruction limit fell to 1.33 against clear frames reading 1.26-1.45,
# rejecting 52 clean frames as "Roof, tree or cloud".
# More overcast than clear, as on the real night (133 against 139): at an even
# split the median falls between the groups and nothing fails.
def _overcast_night(clear=50, overcast=70, thin=()):
    rng = np.random.default_rng(6)
    stats = [g.FrameStats(f"/n/clear{i}.fit", int(3000 + rng.integers(-300, 300)),
                          float(2.55 + rng.normal(0, 0.08)), 1170.0, 1.0, True,
                          elongation=float(1.17 + rng.normal(0, 0.03)),
                          bright_elongation=float(1.12 + rng.normal(0, 0.04)),
                          bg_spread=float(1.36 + rng.normal(0, 0.04)))
             for i in range(clear)]
    stats += [g.FrameStats(f"/n/overcast{i}.fit", 0, 0.0, 1155.0, 0.0, True,
                           elongation=1.0, bg_spread=float(0.3 + rng.normal(0, 0.04)))
              for i in range(overcast)]
    stats += [g.FrameStats(f"/n/thin{i}.fit", n, 2.5, 1165.0, 0.2, True,
                           elongation=1.25, bg_spread=0.3)
              for i, n in enumerate(thin)]
    return stats


def test_an_overcast_half_night_does_not_make_clear_frames_look_obstructed():
    stats = _overcast_night()
    g.judge(stats, "normal")
    clear = [s for s in stats if "clear" in s.path]
    assert [s.reason_code for s in clear if not s.included] == []


def test_an_overcast_half_night_does_not_lower_the_star_floor():
    stats = _overcast_night(thin=(76, 161, 458, 913))
    g.judge(stats, "normal")
    thin = [s for s in stats if "thin" in s.path]
    assert [s.reason_code for s in thin] == ["clouds"] * 4
    # and the verdict quotes the clear frames' typical count, not a cloud's
    quoted = int(thin[0].reason.rsplit("vs ", 1)[1].rstrip(")"))
    assert 2700 <= quoted <= 3300


def test_a_fully_overcast_night_still_keeps_everything_it_cannot_judge():
    # Nothing has stars: there is no clear frame to measure against, and the
    # rule stays what it was — no star floor, so nothing is called cloud.
    stats = _overcast_night(clear=0, overcast=20)
    g.judge(stats, "normal")
    assert [s for s in stats if s.reason_code == "clouds"] == []


def test_badly_trailed_frames_still_count_toward_the_roundness_limit():
    # Leaving every frame under the star floor out of ALL limits was tried: the
    # badly trailed frames, which lose most of their stars, left the roundness
    # limit too, tightening it on 17 of Andreas' nights and rejecting 85
    # borderline frames that had always been kept. Only zero-star frames leave.
    rng = np.random.default_rng(7)
    shapes = [float(1.17 + rng.normal(0, 0.03)) for _ in range(40)]
    stats = [g.FrameStats(f"/t/ok{i}.fit", 3000, 2.5, 1170.0, 1.0, True,
                          elongation=e, bg_spread=1.3) for i, e in enumerate(shapes)]
    smeared = [1.9, 2.1, 2.3, 2.0, 2.2, 1.95]
    stats += [g.FrameStats(f"/t/smear{i}.fit", 600, 3.4, 1170.0, 0.1, True,
                           elongation=e, bg_spread=1.3) for i, e in enumerate(smeared)]
    with_smeared = g.reject_limit(shapes + smeared, 3.0, g.STRICTNESS_FLOOR_ROUND["normal"])
    without = g.reject_limit(shapes, 3.0, g.STRICTNESS_FLOOR_ROUND["normal"])
    assert with_smeared > without + 0.01      # the fixture reaches the difference
    edge = (with_smeared + without) / 2
    stats.append(g.FrameStats("/t/edge.fit", 3000, 2.5, 1170.0, 1.0, True,
                              elongation=edge, bg_spread=1.3))
    g.judge(stats, "normal")
    assert [s.reason_code for s in stats if "smear" in s.path] == ["clouds"] * 6
    assert stats[-1].included, stats[-1].reason


def test_a_night_where_few_frames_show_stars_is_judged_as_before():
    # 97 frames with no detections and 3 with stars: too few to be a reference.
    # It was never judged on them, and every frame stayed; it still does.
    stats = _overcast_night(clear=3, overcast=97)
    g.judge(stats, "normal")
    assert [s for s in stats if s.reason_code == "clouds"] == []
