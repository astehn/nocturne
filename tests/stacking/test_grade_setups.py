from datetime import datetime, timedelta, timezone

import numpy as np

from nocturne.stacking.grade import FrameStats, _judge_night, judge
from nocturne.stacking.nights import setup_of, split_nights


def _frame(i, exposure, site_long, spread, stars, fwhm, base, rng):
    s = FrameStats(f"{exposure:g}_{i}.fit", int(stars * rng.uniform(0.97, 1.03)),
                   fwhm * rng.uniform(0.98, 1.02), 1200.0 * rng.uniform(0.99, 1.01),
                   0.5, True, elongation=1.05 * rng.uniform(0.99, 1.01),
                   bg_spread=spread * rng.uniform(0.95, 1.05), exposure=exposure)
    s.captured = base + timedelta(minutes=i)
    s.site_long = site_long
    return s


def _two_setups():
    rng = np.random.default_rng(3)
    # 22:00 UTC is evening at 12.6E and ~15:30 solar at -99.4: same night key.
    home = [_frame(i, 10, 12.6, 0.47, 1800, 2.3, datetime(2026, 12, 12, 22, tzinfo=timezone.utc), rng)
            for i in range(20)]
    texas = [_frame(i, 60, -99.4, 1.5, 5000, 2.45, datetime(2026, 12, 13, 2, tzinfo=timezone.utc), rng)
             for i in range(14)]
    return home, texas


def test_two_setups_in_one_night_are_judged_apart():
    home, texas = _two_setups()
    stats = home + texas
    assert len(split_nights(stats)) == 1   # precondition: they really share a night
    judge(stats)
    assert all(s.included for s in stats), [s.reason for s in stats if not s.included]


def test_one_setup_verdicts_are_unchanged():
    rng = np.random.default_rng(5)
    base = datetime(2026, 12, 12, 22, tzinfo=timezone.utc)
    mk = lambda: [_frame(i, 10, 12.6, 0.47, 1800, 2.3, base, rng) for i in range(30)]
    stats = mk()
    stats[3].star_count = 300          # clouds
    stats[7].fwhm = 4.0                # soft
    stats[11].bg_spread = 9.0          # roof
    stats[15].elongation = 1.6         # trailed
    twin = [FrameStats(**{f: getattr(s, f) for f in s.__dataclass_fields__}) for s in stats]
    judge(stats)
    _judge_night(twin, "normal")
    assert any(not s.included for s in stats)   # the outliers really were judged
    for a, b in zip(stats, twin):
        assert (a.included, a.reason_code, a.reason, a.warning) == \
               (b.included, b.reason_code, b.reason, b.warning)


def test_setup_of_handles_missing_values():
    class F:
        def __init__(self, exposure, site_long):
            self.exposure, self.site_long = exposure, site_long
    assert setup_of(F(0, None)) == (0.0, None)
    assert setup_of(F(10.04, 12.6)) == setup_of(F(9.96, 13.3))
    assert setup_of(F(10, 12.6)) != setup_of(F(60, 12.6))
    assert setup_of(F(10, 12.6)) != setup_of(F(10, -99.4))
