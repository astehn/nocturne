from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import sep

from ..core.fits_io import is_stacked_master
from ..core.tasks import current
from .capture_time import read_capture
from .frames import load_sub, luminance
from .nights import setup_of, split_nights


def _check_cancel() -> None:
    tok = current()
    if tok is not None:
        tok.check()      # raises Cancelled if the user cancelled


STRICTNESS_K = {"relaxed": 4.0, "normal": 3.0, "strict": 2.0}

# 1/Phi^-1(3/4): scales a MAD to the sigma of an equivalent Gaussian, so k keeps
# its usual "how many sigma" meaning without inheriting sigma's fragility.
_MAD_TO_SIGMA = 1.4826

# VERDICT_MAX_CHARS is the budget every cell string above must respect.
# Measured 2026-09-08 under cocoa (NOT offscreen -- that substitutes the font
# and every width comes out wrong): the Verdict column is 285px in the default
# 1100px dialog and the table's font runs 5.92px per character, so 48 characters
# is what fits. The longest string here is 44. Over budget, Qt elides from the
# right and the NUMBERS go first -- which are the part a user cannot get
# anywhere else. tests/stacking/test_grade.py guards this.
VERDICT_MAX_CHARS = 48

# Two forms of every verdict. The SHORT one goes in the table cell, the long one
# in its tooltip. Measured 2026-09-08 under cocoa: the Verdict column is 209px
# in the default dialog and the old single strings needed 437-584px, so EVERY
# verdict was truncated -- not just the longest. The numbers are what a user
# cannot get anywhere else, and eliding from the right took them first.
REASON_CLOUDS = "Few stars — clouds or trailing"
REASON_SOFT = "Soft stars"
REASON_TRAILED = "Stars trailed"
REASON_OBSTRUCTED = "Roof, tree or cloud"

DETAIL_CLOUDS = "Very few stars — likely clouds or trailing"
DETAIL_SOFT = "Stars softer than the rest of the session"
DETAIL_TRAILED = "Stars trailed — wind, a nudge, or a tracking slip"
DETAIL_OBSTRUCTED = "Something large in the frame — a roof, a tree, or cloud"
WARN_SKY = "Brighter sky (twilight, moon or light pollution) — kept"
REASON_MEASURE = "Couldn't measure this frame — excluded"
# The Verdict cell of a stacked master found among the subs (spec 2026-09-28
# §3). It used to read "Already stacked — not a raw sub".
REASON_NOT_RAW = "Stacked master, left out"
# The status line when a folder holds nothing BUT masters.
ONLY_MASTERS = "No raw subs here — only stacked masters, which are left out."


@dataclass
class FrameStats:
    path: str
    star_count: int
    fwhm: float
    background: float
    score: float
    included: bool
    # Median semi-major/semi-minor axis ratio; 1.0 is perfectly round. Kept
    # separate from fwhm because fwhm CANNOT see it: 2.3548*sqrt(a*b) is the
    # geometric mean of the axes, so a star stretched along one axis and
    # squeezed along the other scores an identical FWHM to a round one.
    elongation: float = 1.0
    # The same ratio over only the _BRIGHT_N brightest stars; 0.0 = not
    # measured. A jolt part-way through an exposure leaves each star a tail at a
    # few percent of its peak — plain on a bright star, below the detection
    # threshold on a faint one — and faint stars are ~90% of detections, so
    # `elongation` reads normal. His IC 410 frame of 2026-12-13 03:43: all stars
    # 1.18, the 50 brightest 3.63, tails visible in the preview.
    bright_elongation: float = 0.0
    # Background non-uniformity: (p99-p1) of sep's background map over the
    # frame's noise. Kept separate from `background` because that CANNOT see
    # it: globalback is one scalar for the whole frame, so a dark roof across a
    # third of it leaves the number unchanged. Same shape of blindness as fwhm
    # to elongation.
    bg_spread: float = 0.0
    exposure: float = 0.0
    target: str = ""
    reason_code: str = ""   # "clouds" | "soft_stars" | "trailed" | "measure_failed" | "not_raw" | ""
    # The unabbreviated verdict, for the cell's tooltip. Empty means there is
    # nothing more to say than `reason` already says.
    reason_detail: str = ""
    reason: str = ""        # human-readable, non-empty iff rejected
    warning: str = ""       # human-readable, kept-with-warning (bright sky)
    error: bool = False     # measurement failed; excluded from statistics
    # When the sub was taken (aware datetime), for the frame list's Time column
    # and its default sort. None when neither DATE-OBS nor the file name says.
    captured: datetime | None = None
    # SITELONG, degrees east, or None: the night is the SITE's when known
    # (stacking/nights.py) — a remote site's night split in this computer's zone.
    site_long: float | None = None
    # In <folder>/rejected/ now (stacking/reject_move.py): `path` points there,
    # and the frame can never be ticked in — nothing may stack from rejected/.
    moved: bool = False


def is_master(s) -> bool:
    """A stacked master sitting among the subs — grade_frame's not_raw. Listed,
    so he can see why it was left out, but in NO count: All, Kept, Rejected,
    the verdict, the status line and the Move count all go through here, so
    every number on screen agrees (spec 2026-09-28 §3: his IC 1805 folder read
    420, 425 and 109-against-104 for one set of frames)."""
    return bool(getattr(s, "error", False)) and getattr(s, "reason_code", "") == "not_raw"


def is_left_out(s) -> bool:
    """A stacked master, or a sub that could not be measured — both read, both
    in NO count (Ruling R1, 2026-09-28). An unmeasured frame's zeros are exactly
    as fake as a master's: the same one-set-of-frames-reads-three-totals bug
    reappears the moment either kind is left in a count while everything else
    excludes it. Everywhere `is_master` alone decided a count or a sort in the
    spec, this is the wider test that also catches measure_failed; `is_master`
    stays for the wording that is specific to a master."""
    return is_master(s) or (bool(getattr(s, "error", False))
                            and getattr(s, "reason_code", "") == "measure_failed")


def _measure(lum: np.ndarray) -> tuple[int, float, float, float, float, float]:
    lum = np.ascontiguousarray(lum, dtype=np.float32)
    bkg = sep.Background(lum)
    back = bkg.back()
    # How much the background VARIES across the frame, in units of the frame's
    # own noise. sep already fitted this surface in order to subtract it; we
    # were throwing it away and keeping only globalback, its LEVEL.
    #
    # That is why a roof was invisible. Andreas' scope tracked into his house at
    # the end of two nights, and those frames have globalback 1161-1192 against
    # a clean 1174 — a roof is dark, so it does not move the median at all —
    # while this reads 4.0-4.2 against a clean 0.19. Measured across his
    # 2,535-frame IC 1396A session: 196 frames, 7.7%, 33 minutes of the 340.
    #
    # p99-p1 rather than max-min: a satellite trail or a single hot column
    # should not read as an obstruction.
    # 0.0 means NOT MEASURED, and judge() skips those frames. sep fits the
    # background on a grid of 64px boxes, so a small frame yields a handful of
    # boxes heavily contaminated by star flux and the number is noise: the
    # 80x80 synthetic fixtures in the test suite read 4 to 29, where a real
    # 1080x1920 sub reads 0.19. Requiring 6 boxes per axis is the difference
    # between describing a surface and describing four stars.
    if min(lum.shape[:2]) < _SPREAD_MIN_EDGE:
        bg_spread = 0.0
    else:
        bg_spread = float((np.percentile(back, 99) - np.percentile(back, 1))
                          / max(float(bkg.globalrms), 1e-9))
    sub = lum - back
    objects = sep.extract(sub, 5.0, err=bkg.globalrms)
    star_count = int(len(objects))
    if star_count:
        fwhm = float(2.3548 * np.median(np.sqrt(objects["a"] * objects["b"])))
        # Every detection, flagged or not: dropping sep's flagged objects was
        # tried and measured on real frames to move the result by at most 0.11%,
        # because they are ~1% of detections and the median absorbs them.
        ratios = objects["a"] / np.maximum(objects["b"], 1e-6)
        elongation = float(np.median(ratios))
    else:
        fwhm = 0.0
        elongation = 1.0
    bright = 0.0
    # Twice N, so the brightest 50 are a real subset: of 55 stars they are
    # nearly all of them, and would read the faint stars' number instead.
    if star_count >= 2 * _BRIGHT_N:
        brightest = np.argsort(-objects["flux"])[:_BRIGHT_N]
        bright = float(np.median(ratios[brightest]))
    return star_count, fwhm, float(bkg.globalback), elongation, bg_spread, bright



def _score(star_count: int, fwhm: float, background: float, elongation: float) -> float:
    """How good a frame is, 0..1 after normalising, worst to best.

    Also decides the REFERENCE: the dialog passes frames best-first and
    run_stack registers everything against include[0]. Elongation belongs here
    for that reason and not only in the gate — a trailed frame can survive
    judging and still be a poor thing to align a whole session to.
    """
    return (star_count
            * (1.0 / (1.0 + fwhm))
            * (1.0 / (1.0 + background * 10.0))
            # bg_spread deliberately NOT here. It was, on the argument that a
            # roofed frame is a poor thing to align a session to — but
            # pick_reference already filters on `included`, so the obstruction
            # gate excludes it from reference candidacy anyway. Adding it only
            # made the score unstable on small frames, where the metric is not
            # meaningful (see _measure), and inverted a real regression test.
            * (1.0 / max(elongation, 1e-6)))


def grade_frame(path: str) -> FrameStats:
    captured, site_long = read_capture(path)
    try:
        if is_stacked_master(path):
            return FrameStats(path, 0, 0.0, 0.0, 0.0, False,
                              reason_code="not_raw", reason=REASON_NOT_RAW,
                              error=True, captured=captured, site_long=site_long)
        img = load_sub(path, normalize=False)
        star_count, fwhm, background, elongation, bg_spread, bright = \
            _measure(luminance(img.data))
        # The score and the reference keep the all-star reading: a frame whose
        # bright stars are trailed is rejected, and so never a candidate.
        score = _score(star_count, fwhm, background, elongation)
        return FrameStats(path, star_count, fwhm, background, float(score), True,
                          elongation=elongation, bg_spread=bg_spread,
                          bright_elongation=bright,
                          exposure=float(img.metadata.get("exposure", 0.0) or 0.0),
                          target=str(img.metadata.get("target") or ""),
                          captured=captured, site_long=site_long)
    except Exception:
        return FrameStats(path, 0, 0.0, 0.0, 0.0, False,
                          reason_code="measure_failed", reason=REASON_MEASURE,
                          error=True, captured=captured, site_long=site_long)


def upper_gate(values: list[float], k: float) -> float:
    """One-tailed gate: median + k * a ROBUST sigma, estimated from the MAD.

    The goal has not changed — one catastrophic frame must not widen the gate
    for everyone else — but the means has. This used to compute median + k*SD
    and then iterate, clipping values above the gate and recomputing until
    stable. Clipping shrinks the SD every pass, so on a skewed distribution the
    gate walks steadily downward, and it can end up BELOW the median: a gate
    beneath the median rejects most TYPICAL frames, which is never what an
    outlier test can mean.

    Measured on 60 real M31 frames at k=2.0 (strict): the elongation gate
    collapsed to 1.132 against a median of 1.158 and condemned 37 of 60 frames,
    and the background gate to 6684 against a median around 15000, flagging 41
    of 60. FWHM escaped only because its distribution is tighter — 6.8% relative
    spread against elongation's 12.8% — so the bug was invisible until roundness
    was added.

    The MAD is not inflated by the tail in the first place, so no iteration is
    needed and the gate cannot fall below the median. On the same frames it
    leaves FWHM almost unchanged (rejecting 1/4/7 at k=4/3/2 against the old
    1/5/9) while making elongation and background behave sensibly.
    """
    vals = np.asarray(values, dtype=float)
    median = float(np.median(vals))
    mad = float(np.median(np.abs(vals - median))) * _MAD_TO_SIGMA
    return median + k * mad


def order_best_first(stats: list["FrameStats"]) -> list:
    """Frame paths in the order a stacker wants them: registration reference
    first, then descending quality.

    Both stackers align everything to paths[0], so whatever leads this list is
    the reference — and that is a different question from overall quality, which
    is why pick_reference exists. Shared because it was not: Stack promoted the
    sharpest frame and Ha/OIII sorted by score alone, so the same subs with the
    same settings came out framed differently (measured 2026-08-29: (3680, 1976)
    against (3696, 1984), identical once they agreed on a reference). The rest
    stay in score order, which is what the user reviewed.
    """
    chosen = sorted(stats, key=lambda s: s.score, reverse=True)
    ref = pick_reference(chosen)
    if ref is not None:
        chosen = [ref] + [s for s in chosen if s is not ref]
    return [s.path for s in chosen]


# A rejection must be BOTH a statistical outlier AND meaningfully worse. The
# gates were purely relative — median + k*MAD — which finds the worst frames of
# any session however good they all are. Andreas, 2026-09-01: "I have really
# tried to verify that visually but i can't... i don't want us to reject frames
# just in order to have some rejections."
#
# He was right, and the numbers are stark. Measured on his own sessions:
#
#   M 45     FWHM MAD 0.0299 px; the mildest rejection was 5.5% softer than the
#            session median, and one frame exceeded the gate by 0.001 px
#   M 16     46 frames (12.6%) rejected as trailed, the mildest 7.1% more
#            elongated than median
#   NGC 6992 24 frames (10.8%) rejected for softness at 10% above median
#
# None of that is visible, and none of it can matter: a frame 10% softer in a
# 266-frame average shifts the result by about 1/266 of that difference, while
# rejecting it costs a whole frame of signal. The genuinely bad frames are not
# close calls — M 45's worst is 53% softer and every floor still rejects it.
#
# The floor MOVES WITH STRICTNESS, and must. A fixed 15% silently overrode the
# knob: an edge frame 13.7% softer than its session was kept even on Strict,
# which is exactly the setting for someone who wants to trade frames for
# resolution. Relaxed keeps almost everything, Strict can still be picky, and
# Normal is the value chosen with Andreas 2026-09-01 — a starting point, not a
# constant of nature. On his three sessions Normal takes softness rejections
# from 8.9/1.6/10.8% of light to 2.0/1.6/4.9%.
#
# TRAILING GETS A TIGHTER FLOOR THAN SOFTNESS, for two independent reasons that
# agree. Physically, soft frames average out benignly while trailed ones smear
# in a CONSISTENT direction — periodic error, drift — so they accumulate rather
# than cancel. And Andreas, 2026-09-01, from use: trailing rejection "works good
# as it is", and he can see the trailing in a finished stack, "sometimes you
# really have to zoom in".
#
# 5% is where that costs nothing he values. Frames over the roundness limit, by
# floor:
#
#                0% (old)    5%    10%   15%
#     M 45          28       28     12     8
#     M 16          52       52     32    21
#     NGC 6992      37       37     37    37
#     IC 1396A      35       28     15     7
#
# At 5% three of four sessions are IDENTICAL to the old purely-relative gate, so
# it removes only the plainly absurd case — M 45's mildest trailing rejection
# sat at exactly 5.0% more elongated than the session median — while leaving the
# behaviour he trusts intact. 15% would have cut M 16 from 52 to 21, a change
# nobody asked for.
STRICTNESS_FLOOR = {"relaxed": 0.25, "normal": 0.15, "strict": 0.05}

# The obstruction gate's floor: never reject below TWICE the session's own
# typical background variation. Much more generous than the floors above, and
# deliberately the same at every strictness, because this gate answers "is
# something in the frame" and not "how good is this frame" — it must not become
# a quality dial that eats clean data when someone picks Strict.
#
# Needed because this metric's normal population is unusually tight. On Andreas'
# IC 1396A session the clean core is 0.23-0.39 with a robust sigma of 0.082, so
# k=2 puts the k-sigma gate at 0.43 — INSIDE the core, rejecting 17% including
# frames that are clean noise. That is the same failure upper_gate's docstring
# describes, arriving by a different route: there the gate walked below the
# median, here the median is fine and the spread is too small for k to clear it.
FLOOR_SPREAD = 1.0

# sep's background box is 64px; below six boxes per axis the map describes stars
# rather than sky. Real subs are far above this — the Seestar's are 1080x1920.
_SPREAD_MIN_EDGE = 384
STRICTNESS_FLOOR_ROUND = {"relaxed": 0.10, "normal": 0.05, "strict": 0.02}

# How many of the brightest stars the second roundness reading uses. A median
# over 50 shrugs off a double or a galaxy among them. Measured on IC 410
# 2026-12-12 (287 frames, Relaxed): the top 50 and the top 200 reject the same
# 56; much wider and the faint stars start diluting it again (all stars: 46,
# missing 27 frames with visible tails).
_BRIGHT_N = 50

# The bright-star gate's floors are WIDER than the all-star ones above. Bright
# stars measure cleanly, so a night's spread is tight and k-sigma alone put the
# limit at 1.12 on M 45 (2026-11-29, median 1.06) — rejecting 17 frames whose
# crops show round stars. Crops across six Starfront nights put the visible
# line near 15% over the night's median: 1.12 and 1.22 (+6%, +13%) round, 1.28
# and 1.30 (+16%, +23%) a visible comma or oval. With these floors no new
# rejection on those nights is milder than 1.27, and Normal adds 1, 22, 4, 14,
# 28, 15 and 26 frames on M 45 ×2, NGC 6992, NGC 1499, IC 1805, IC 410 ×2 —
# and none on his home IC 410 night.
STRICTNESS_FLOOR_BRIGHT = {"relaxed": 0.25, "normal": 0.15, "strict": 0.10}
MIN_MEANINGFUL_EXCESS = STRICTNESS_FLOOR["normal"]

# The single source for two numbers that used to be copied by hand into
# verdict.py and both dialogs, and drifted apart when only some of the
# copies got updated: judge() itself, the verdict's own "too few to judge",
# and stack_dialog's "too few frames to grade reliably" all mean the same 5;
# both dialogs' "select at least N frames to stack" mean the same 3.
JUDGE_MIN = 5              # judge() keeps every frame below this many, untouched
STACK_MIN = 3              # a stack (or an extraction) needs at least this many


def reject_limit(values, k: float, floor: float = MIN_MEANINGFUL_EXCESS):
    """The k-sigma gate, but never tighter than `floor` above the median.

    Returns None for an empty input, matching upper_gate's callers.
    """
    if not len(values):
        return None
    return max(float(upper_gate(list(values), k)),
               float(np.median(values)) * (1.0 + floor))


def judge(stats: list[FrameStats], strictness: str = "normal") -> None:
    """Apply verdicts in place, each night against limits of its own (spec
    2026-09-27 §3, §9.3). Cheap — re-run freely when strictness changes.

    Two nights are two shoots. Judged together, his Sh2-108 folder lost
    every "Soft stars" frame from the 21st (FWHM 3.0-3.1 against the 26th's
    2.5-2.7), because one limit was computed across both. A folder that is
    one night is one group, so its verdicts are exactly what they were. So
    are frames with no capture time at all: they are a group of their own
    (nights.NO_DATE_LABEL). A night under JUDGE_MIN keeps every frame, as a
    folder that small always has.
    """
    for night in split_nights(stats):
        # One night can hold two setups (home 10 s + remote 60 s); one set of
        # limits rejected every frame of the smaller group. Order is preserved.
        groups: dict = {}
        for s in night.frames:
            groups.setdefault(setup_of(s), []).append(s)
        for group in groups.values():
            _judge_night(group, strictness)


def _judge_night(stats: list[FrameStats], strictness: str) -> None:
    """One night's verdicts, from limits computed within it."""
    k = STRICTNESS_K[strictness]
    floor = STRICTNESS_FLOOR[strictness]
    usable = [s for s in stats if not s.error]
    for s in usable:
        s.included, s.reason_code, s.reason, s.warning = True, "", "", ""
        s.reason_detail = ""
    if len(usable) < JUDGE_MIN:
        return  # too few frames to grade reliably — keep everything

    # Frames with NO stars are left out of the star floor and the sky limits.
    # On IC 1805, 6 Dec 2026, 133 of 272 frames were clouded out (0 stars,
    # evenness ~0.3), so the night's median frame was a cloud: the star floor
    # fell to 15 and kept frames of 76-913 stars against a clear 2,879, and the
    # obstruction limit fell to 1.33 against clear frames at 1.26-1.45, calling
    # 52 clean frames "Roof, tree or cloud". Without them: floor 1,440, limit
    # 2.66, 96 kept instead of 57.
    #
    # Only the zero-star frames, and only these limits. Leaving out every frame
    # under the floor was tried and measured across 12,292 of Andreas' frames:
    # it also dropped the badly trailed frames, which lose most of their stars,
    # from the roundness limit, tightening it on 17 nights and rejecting 85
    # borderline frames nobody had asked to lose. The FWHM and roundness limits
    # already skip zero-star frames and are exactly what they were.
    starry = [s for s in usable if s.star_count > 0]
    # Too few frames with stars to measure against — detection failing on a
    # defocused or odd night, not cloud — and the night is judged exactly as it
    # always was, where a zero median meant no floor and nothing called cloud.
    if len(starry) < JUDGE_MIN:
        starry = usable
    star_median = float(np.median([s.star_count for s in starry]))
    star_floor = 0.5 * star_median
    starred = [s.fwhm for s in usable if s.star_count > 0]
    fwhm_gate = reject_limit(starred, k, floor) if starred else None
    bg_gate = upper_gate([s.background for s in starry], k)
    # Same session-relative rule as the others: a uniformly trailed session has
    # no outlier and keeps everything, which is the right answer when the
    # alternative is handing the user nothing.
    shapes = [s.elongation for s in usable if s.star_count > 0]
    round_gate = (reject_limit(shapes, k, STRICTNESS_FLOOR_ROUND[strictness])
                  if shapes else None)
    # A gate of its own, NOT folded into the one above: the bright stars of a
    # clean frame read rounder than the faint ones (1.10 against 1.16 on
    # IC 410), so a merged "worse of the two" number shifted the session's
    # limits and dropped 9-15 rejections the old gate rightly made. Separate,
    # it can only add.
    brights = [s.bright_elongation for s in usable
               if s.star_count > 0 and s.bright_elongation > 0]
    bright_gate = (reject_limit(brights, k, STRICTNESS_FLOOR_BRIGHT[strictness])
                   if brights else None)
    # Session-relative, and it MUST stay that way. An absolute threshold was
    # measured across 14 of Andreas' sessions: deep-sky sits at 0.19-1.62 but
    # wide-field Milky Way frames sit at 22 and 176, because the galactic plane
    # across the frame IS real background structure. Any fixed number that
    # catches a roof deletes every Milky Way frame he owns. Relative, a
    # uniformly structured session has no outlier and keeps everything — the
    # same rule the gates above follow.
    spreads = [s.bg_spread for s in starry if s.bg_spread > 0]
    spread_gate = reject_limit(spreads, k, FLOOR_SPREAD) if spreads else None

    for s in usable:
        if s.star_count < star_floor:
            s.included = False
            s.reason_code = "clouds"
            s.reason = f"{REASON_CLOUDS} ({s.star_count} vs {star_median:.0f})"
            s.reason_detail = (f"{DETAIL_CLOUDS} — {s.star_count} stars against a "
                               f"session median of {star_median:.0f}.")
        elif fwhm_gate is not None and s.fwhm > fwhm_gate:
            s.included = False
            s.reason_code = "soft_stars"
            # Two decimals AND the percentage. At one decimal this read
            # "FWHM 2.6 vs limit 2.6", which is why two frames showing the same
            # number appeared to get opposite verdicts for no reason.
            s.reason = f"{REASON_SOFT} (FWHM {s.fwhm:.2f}, limit {fwhm_gate:.2f})"
            s.reason_detail = (f"{DETAIL_SOFT} — FWHM {s.fwhm:.2f} against a limit of "
                               f"{fwhm_gate:.2f}, {100 * (s.fwhm / fwhm_gate - 1):.0f}% over.")
        elif round_gate is not None and s.elongation > round_gate:
            s.included = False
            s.reason_code = "trailed"
            s.reason = f"{REASON_TRAILED} ({s.elongation:.2f}× long, limit {round_gate:.2f})"
            s.reason_detail = (f"{DETAIL_TRAILED} — stars are {s.elongation:.2f}× longer "
                               f"than they are wide; the limit is {round_gate:.2f}.")
        elif spread_gate is not None and s.bg_spread > spread_gate:
            s.included = False
            s.reason_code = "obstructed"
            s.reason = f"{REASON_OBSTRUCTED} ({s.bg_spread:.1f}× uneven, limit {spread_gate:.1f})"
            s.reason_detail = (f"{DETAIL_OBSTRUCTED} — the background varies "
                               f"{s.bg_spread:.1f}× the frame's noise across the picture; "
                               f"the limit is {spread_gate:.1f}.")
        # LAST of the rejections, so it can only claim frames nothing else did:
        # a roofed frame's bright stars can read long too, and it must stay
        # "obstructed" — the verdict's late-night cluster is built from that.
        elif bright_gate is not None and s.bright_elongation > bright_gate:
            s.included = False
            s.reason_code = "trailed"
            s.reason = (f"{REASON_TRAILED} (brightest {s.bright_elongation:.2f}× long, "
                        f"limit {bright_gate:.2f})")
            s.reason_detail = (f"{DETAIL_TRAILED} — the brightest stars are "
                               f"{s.bright_elongation:.2f}× longer than they are wide; "
                               f"the limit is {bright_gate:.2f}. The faint ones read "
                               f"{s.elongation:.2f}: their tails are too dim to detect.")
        elif s.background > bg_gate:
            s.warning = WARN_SKY


# Enough stars for astroalign to solve a transform against, with margin. The
# thinnest real frame measured across four sessions had 282; this is a floor
# against a genuinely empty frame, not a quality bar.
_REF_MIN_STARS = 50


def pick_reference(stats: list["FrameStats"]):
    """The frame every other frame is registered to, or None if there is none.

    NOT the same question as which frames are worth keeping, and deliberately
    not answered by `_score`. That score multiplies a RAW UNBOUNDED star count
    by bounded quality terms, so when transparency varies the count swamps
    sharpness. Measured across four of Andreas's real sessions, its correlation
    with FWHM degrades as star count spreads and inverts on the difficult one:

        star-count spread   1.27x   1.71x   2.62x   2.99x
        r(score, FWHM)     -0.969  -0.917  -0.863  +0.698

    At 2.99x it chose a reference of FWHM 2.95 when a 2.14 frame was available,
    and `run_stack` aligns the whole session to `paths[0]`.

    What a reference actually wants is the best GEOMETRY — sharp and round —
    plus merely enough stars to solve a transform. So star count is a threshold
    here and not a weight, and the ranking is fwhm x elongation: elongation is
    included for the same reason it is in `_score`, because FWHM is blind to
    trailing by construction (the geometric mean of the axes is unchanged when
    a star is stretched one way and squeezed the other).
    """
    included = [s for s in stats if s.included and not s.error and s.star_count > 0]
    if not included:
        return None
    pool = [s for s in included if s.star_count >= _REF_MIN_STARS] or included
    return min(pool, key=lambda s: s.fwhm * max(s.elongation, 1e-6))


def grade_frames(paths: list[str], on_progress=None,
                 strictness: str = "normal") -> list[FrameStats]:
    stats: list[FrameStats] = []
    n = len(paths)
    for i, path in enumerate(paths):
        _check_cancel()
        stats.append(grade_frame(path))
        if on_progress is not None:
            on_progress(i + 1, n, os.path.basename(path))

    best = max((s.score for s in stats), default=1.0) or 1.0
    for s in stats:
        s.score = s.score / best
    judge(stats, strictness)
    stats.sort(key=lambda s: s.score)  # worst -> best
    return stats
