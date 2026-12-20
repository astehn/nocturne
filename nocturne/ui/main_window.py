from __future__ import annotations

import contextlib
import dataclasses
import datetime
import hashlib
import json
import os
import shutil
import threading

import numpy as np
import shiboken6
from PySide6.QtCore import (QByteArray, QEvent, QEventLoop, QObject, QPoint, QRect, Qt,
                            QThreadPool, QTimer,
                            QUrl, Signal)
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__, app_title
from ..core.auto_enhance import DUALBAND_ONLY, PRESET_NAMES, build_auto_plan, run_auto_plan, stages_left_out
from ..core import telemetry as telemetry_mod
from ..core.provenance import (AUTO_ENHANCE, COMBINED_SOURCE_LABEL, PRESET, build_report,
                               run_origin)
from ..core import nr_models
from ..core.crop import (
    FREE, CropParams, detect_content_bounds, shape_label, shape_ratio,
)
from ..core.enhance import ENHANCE_OPS, LAYERED_OPS
from ..core.share import to_rgb8 as share_to_rgb8
from ..core.export import camera_cards, capture_cards, decimate_for_preview, jpeg_bytes, save_fits, save_png, save_tiff, _to_uint
# The start page thumbnail saved inside a project: twice the card it is
# drawn in (welcome.py), so it stays sharp on a Retina screen.
PREVIEW_EDGE = 480


def _preview_source(img):
    """The project thumbnail's source pixels; a preset's preview uses the same."""
    return decimate_for_preview(img, PREVIEW_EDGE)
from ..core.fits_io import format_integration, import_summary, resolve_integration
from ..core.image_io import load_tiff
from ..history.before_image import before_rgb8, has_processing
from ..history.project import Project
from ..history.project_store import NewerVersionError, load_project, save_project
from ..history.step import Step
from ..settings import (
    add_recent_project, astap_valid, graxpert_valid, is_tool, load_settings,
    rcastro_valid, starnet_valid,
    resolve_binary, save_settings, start_dir,
)
from ..recipe import recipe_from_entries, save_recipe, uncaptured_step_names
from ..user_presets import PresetError, PresetLibrary, presets_dir
from ..steps.background import is_painted
from ..steps.star_split import preferred_splitter
from ..steps.factory import make_step
from ..steps.load import load_fits
from ..steps.noise_sharpen import strip_ran
from ..steps.enhance_step import tap_record
from ..tools.base import run_cli, ToolError
from ..core.metrics import rms_delta
from ..core.update_check import DOWNLOAD_URL, SUPPORT_URL, is_newer, latest_release_version
from .busy_gate import BusyGate, keep_live
from .histogram_view import HistogramView
from .preview_runner import PreviewRunner
from .progress_ring import ProgressRing
from . import help_content
from .about_dialog import AboutDialog
from .help_dialog import HelpDialog
from .provenance_dialog import ProvenanceDialog
from .theme import ACCENT, CHANNEL_TINT, WARNING
from .batch_dialog import BatchDialog
from .image_view import ImageView
from .job_queue import JobQueue, StackJob
from .jobs_indicator import JobsBar, JobsIndicator
from .activity_panel import ActivityChannel, ActivityPanel
from .log_panel import format_log_entry
from .pipeline import ENHANCE_NAMES, GEOMETRY_NAMES, ORIENT_NAME, POST_STRETCH_IDS, PROCESSING_ORDER, STEP_NAME, names_before, next_enabled, path_stages, prev_enabled
from ..core.levels import (AUTO_VERSION, ResolvedLevels, apply_levels, auto_black,
                           describe_offsets, new_levels_option, parse_levels_option,
                           resolve_levels)
from ..core.saturation import nebula_mask, nebula_saturate, saturate
from ..core.local_contrast import apply_prepared as lc_apply, prepare as lc_prepare
from ..core.hdr import apply_prepared as recover_apply, prepare as recover_prepare
from ..core.color import ColorSettings, remove_green, remove_green_fringe, remove_green_fringe_masked
from ..core.color_balance import describe as cb_describe
from ..core.curves import apply_curves, curve_key, gentle_s_points, normalize_curves
from ..core.star_reduction import reduce_stars
from ..core.starless import split_stars, star_mask
from ..steps.green_fringe import FRINGE_MASK_SCALE
from ..core.stretch import apply_stretch
from ..core import sessionlog
from ..core.image import AstroImage
from ..core.tasks import CancelToken, Cancelled, set_ambient, clear_ambient
from ..core.tasks import current as current_token
import time as _time
from .preview import rgb_to_qimage, to_qimage, to_rgb8
from ..core.histogram import histogram
from ..core.inspect import (ChannelClipping, channel_clipping_from_histogram,
                            paint_clipping, sample, structural_channel_clipping,
                            CRUSHED_LIMIT)
from .settings_dialog import SettingsDialog
from .share_dialog import ShareDialog
from .trim_dialog import TrimDialog
from .apply_button import ApplyButton
from .side_panel import ClipValue, SidePanel
from .solve_panel import SolvePanel, SolveWindow

# The inline curve editor: its size on main, and the least it may shrink to
# before the step offers only the large editor (Andreas, 2026-09-26).
_CURVE_FULL = 320
_CURVE_MIN = 240
from .upscale_dialog import UpscaleDialog
from .step_panels import (BLACK_STEPS, DEFAULT_BUILTIN, DEFAULT_ENGINE, build_panel)
from .icons import load_icon
from .stepper import Stepper
from .welcome import WelcomeScreen
from .toolbar_overflow import ToolbarOverflow
from .worker import run_async
from . import file_dialogs, file_drop

BUSY_DELAY_MS = 400   # ms before busy visuals appear; sub-threshold ops show nothing

# Amber trip points, calibrated 2026-07-30 on the NGC 7000 master (161x20s, 5.1 MP).
# Straight out of Stretch, with no deliberate clipping, that frame sits at 0.00002%
# highlights (1-2 pixels) and 0.00055% shadows (28 pixels in R) — the star cores do
# NOT saturate, so the floor is far lower than assumed. Highlights trip at 0.1%
# (~5,000 px here, reached around a 0.88 white point); that is ~60x the worst floor
# measured across three frames, leaving room for a star-dense field's saturated cores
# without going quiet on a real mistake. Shadows trip at 0.05% (~2,500 px, around a
# 0.065 black point) — 91x its floor, and tighter than highlights on purpose, since
# crushed background destroys faint nebulosity that cannot be recovered.
_CHANNEL_WORD = {"R": "red", "G": "green", "B": "blue", "L": "luminance"}


_CLIP_AMBER_HI = 0.001     # 0.1% of highlights blown
_CLIP_AMBER_LO = CRUSHED_LIMIT   # 0.05% of shadows crushed — defined in core.inspect, where Auto Levels stops at it too
# No "severe" (red) level: nothing measured so far says where clipping turns from
# a mistake into a wreck, and a second trip point without a measurement behind
# it would be a guess. One limit per end, applied to each channel on its own.

_CLIP_END = {
    "lo": ("crushed to zero", "crushed", _CLIP_AMBER_LO,
           "Move the black point back down (Levels) or ease the step that crushed it."),
    "hi": ("blown to white", "blown", _CLIP_AMBER_HI,
           "Move the white point back up (Levels) or ease the step that blew it."),
}


def _per_channel(pair, n: int):
    """A (hi, lo) baseline as per-channel tuples, plus whether they are EXACT.
    Bundles saved before the per-channel read-out hold one worst-channel number
    per end: an upper bound for every channel, not that channel's figure — so
    it is reported as "up to", and never used to explain a channel away."""
    if not pair:
        return (0.0,) * n, (0.0,) * n, True
    hi, lo = pair
    exact = True

    def fit(v):
        nonlocal exact
        if isinstance(v, (int, float)):
            exact = False
            return (float(v),) * n
        v = tuple(float(x) for x in v)
        if len(v) == n:
            return v
        exact = False
        return (max(v, default=0.0),) * n
    return fit(hi), fit(lo), exact


def _structural_baseline_of(base) -> ChannelClipping:
    """The alarm's baseline: structural, per channel, from the import. One
    function for open and reopen, so the two cannot measure differently."""
    return structural_channel_clipping(to_rgb8(base))


def _clip_values(raw: ChannelClipping, raw_base, structural: ChannelClipping | None,
                 structural_base: ChannelClipping | None):
    """(lo, hi) rows of ClipValue for the side panel.

    REPORT THE RAW FIGURE, ALARM ON STRUCTURE, JUDGE WHAT THE SESSION ADDED —
    the three rules of the old one-line warning, now per channel. The raw
    fraction is what "Show clipping" marks, so it is the number shown; the
    colour comes from clipping that survives a 3x3 mean (scattered noise below
    the black point is not lost detail — Andreas' M 31, 2026-09-04), minus
    what the image already had when it arrived (an already-processed import
    would otherwise sit amber with nothing the user could do)."""
    n = len(raw.names)
    base_hi, base_lo, exact = _per_channel(raw_base, n)
    rows = {}
    for end, fracs, base in (("lo", raw.lo, base_lo), ("hi", raw.hi, base_hi)):
        verb, short, limit, advice = _CLIP_END[end]
        row = []
        for i, (ch, frac) in enumerate(zip(raw.names, fracs)):
            j = min(i, 2)    # a mono picture reaches the canvas as grey RGB
            s_now = getattr(structural, end)[j] if structural and structural.names else 0.0
            s_was = (getattr(structural_base, end)[j]
                     if structural_base and structural_base.names else 0.0)
            over = max(0.0, s_now - s_was) >= limit
            word = _CHANNEL_WORD.get(ch, ch.lower())
            tip = f"{frac * 100:.1f}% of the {word} channel is {verb}."
            if base[i] > 0:
                was = (f"{base[i] * 100:.1f}% {short} on import" if exact else
                       f"up to {base[i] * 100:.1f}% {short} on import (worst channel)")
                tip += (f"\nOn arrival: {was} — only what your editing adds past "
                        f"that counts toward the warning.")
            if over:
                tip += f"\nOver the {limit * 100:g}% limit. {advice}"
            # An old worst-channel bound neither explains a channel's figure
            # away nor gets contradicted: at or under it, the import may have
            # crushed a REGION here, so "scattered noise" would be a guess.
            elif frac - (base[i] if exact else 0.0) >= limit \
                    and (exact or base[i] <= 0 or frac > base[i]):
                tip += ("\nScattered noise, not lost detail: single pixels, not a "
                        "region — Noise Reduction smooths them away.")
            row.append(ClipValue(ch, frac, over, tip))
        rows[end] = row
    return rows["lo"], rows["hi"]

_PRESET_TIP_ON = "Save this edit (everything after the crop) as a preset for similar pictures."
_PRESET_TIP_OFF = ("Save as Preset — process a picture through to Enhancements first: "
                   "a preset is made at the end of an edit.")
_PRESET_TIP_LINEAR = "Stretch the picture first — a preset starts from a finished look."
_PRESET_TIP_EMPTY = ("Save as Preset — nothing to save yet: this picture has no steps "
                     "a preset can carry. Apply a step after the crop first.")

# What the confirm calls each geometry action, in the user's words rather than
# the history's. The history stores "Flip H" because the provenance report and
# the recipe need a stable key; a dialog asking "Flip H?" reads like a column
# heading. Same split as GEOMETRY_NAMES vs the toolbar labels.
_GEOMETRY_LABEL = {
    "Rotate": "Rotate 90°",
    "Flip H": "Flip horizontally",
    "Flip V": "Flip vertically",
}


def _same_option(a, b) -> bool:
    """Exact-enough equality for a recorded step option against a live preview
    value. Numbers compare with a tolerance a slider tick cannot fall inside
    (the sliders quantise to 1/100 or 1/1000), sequences compare element-wise,
    and anything else falls back to ==. Never raises: an option shape this does
    not understand answers False, which keeps the step pending.
    """
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    # `(list, tuple)` and NOT an abstract Sequence: a str is a Sequence, and
    # widening this would compare "auto" character by character against a
    # three-element Levels tuple. Strings fall through to the `==` below, which
    # is what they want. (An explicit str branch here was dead code — mutation
    # testing removed it with no test noticing, because `==` already answers.)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same_option(x, y) for x, y in zip(a, b))
    # Stretch ({"amount","linked"}), Noise Reduction ({"engine","level"}) and
    # Curves (a matrix of point lists) commit dicts: same keys, and each value
    # by the rules above, so a float inside a dict gets the same tolerance.
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_option(a[k], b[k]) for k in a)
    try:
        return bool(a == b)
    except Exception:                       # pragma: no cover - defensive
        return False


def _same_levels(a, b) -> bool:
    """Two Levels options that make the same picture. Levels has had four
    shapes (a (b, g, w) tuple, "auto", and the two dicts), so a legacy tuple
    commit and the dict the panel sends today are the same edit; "auto"
    (version 1) and a version-2 Auto are NOT — they derive different blacks."""
    return _same_option(tuple(parse_levels_option(a)), tuple(parse_levels_option(b)))


_AUTO_NO_ROOM = ("Auto left the black point at 0: there is nothing to take without "
                 "crushing a colour.")


def _floor_black(black: float) -> int:
    """Auto's black on the slider grid, rounded DOWN: Auto's own value is
    continuous and sits just under the clipping limit, so a shown number
    rounded up is one the user could drag to and cross it."""
    import math
    return math.floor(round(black * BLACK_STEPS, 6))


# Channel tints for the hover readout. Andreas, 2026-09-13, on the pixel
# values: "these numbers mostly read as numbers that the user might not pay
# attention to, but they are kind of important" — so the letter AND the number
# carry the tint, which is what makes the segment scannable.
#
# TINTS, not the pure hues. #f00/#0f0/#00f on this dark pill are hard to read at
# 13px and blue is the worst of the three; these sit at roughly the same
# lightness as each other and as the surrounding text.
_CHANNEL_TINT = CHANNEL_TINT


def _tinted(label: str, text: str) -> str:
    """Wrap a readout segment in its channel colour. Mono ("V") and luminance
    ("L") are not channels and stay the default text colour."""
    colour = _CHANNEL_TINT.get(label)
    return f'<span style="color:{colour}">{text}</span>' if colour else text


def _listed(names: list[str]) -> str:
    """"A, B and C" — the human form. Shared by the two destructive confirms so
    they cannot drift into listing the same casualties differently."""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + f" and {names[-1]}"


# Says which split ran, never that another tool would do it better: in the app
# that reads as "your setup is inferior" and as advertising (Andreas,
# 2026-10-22). Help and the website may describe the tools; the log names them.
_FREE_STAR_NOTE = "Using Nocturne's built-in star detection."

# The step panel is capped so the RIGHT PANE cannot change width from step to
# step. It had only a minimum, so it grew to whatever its widest child wanted:
# measured 2026-08-17, Background's panel wanted 575 px against 161-301 px for
# every other step, which moved the pane 92 px and re-fitted the image smaller
# on that one step alone. Long description text is a moving target — any future
# copy edit would relayout the whole window — so the cap makes the text wrap
# instead. 360 clears the widest non-description panel (saturation, 301 px) with
# room, and no unwrappable control comes near it (guarded by a test).
RIGHT_PANE_MAX_W = 360

_UNSET = object()     # "argument not given", where None is a real value

# Stages whose UNTOUCHED panel commits nothing: Apply there reads "no changes"
# and is disabled, so no Δ0.0% step is ever recorded (spec §4). Each one is
# proven by test_no_change_really_is_a_no_op, which commits the untouched panel
# through the real path and demands bit-identical pixels (2026-09-25).
# Saturation (0.50, nebula 0), Local Contrast (0) and Star Reduction (0) were
# 6.0e-8 / exact-on-the-fixture / 2.98e-8 off until their core functions got an
# exact identity at those values (ruling R8) — Star Reduction's returns before
# any separator runs. Never here: stretch, green_fringe (100), colour and the
# compute steps, whose defaults do real work.
NOOP_AT_DEFAULT = frozenset({
    "recover_core", "local_contrast", "curves", "remove_green", "levels",
    "saturation", "star_reduction",
})

# The right pane is a FIXED width, so the canvas never changes size — Andreas's
# stated optimum is that the image stays in exactly the same place. Capping only
# the step panel was not enough: with the help section COLLAPSED, which is how he
# works, the other children drive the width and it swung 278-384 px, moving the
# canvas by over 100. With help expanded the explainer is 562 px and masks all of
# that, which is why the earlier fix measured as working and was not.
#
# 400 chosen from measurement on the real platform with real fonts: the pane's
# minimum across every step is 292 (below that something clips), and the widest
# it reached with help collapsed was 384. 400 clears both, and reclaims ~186 px
# of canvas in the help-expanded case, where the pane used to take 586.
#
# Help now opens DOWNWARD inside this width — taller and scrolling — instead of
# sideways. Revisit when the small-screen work lands: at the 1280 floor a fixed
# 400 is a large share of the window, and that spec already plans a drawer.
RIGHT_PANE_W = 400
# Room for the progress text on the elapsed/Cancel row: the row is 382 px and
# Cancel (~80) plus "· 9999s" (~60) and spacing must still fit beside it.
_PROGRESS_TEXT_W = 220

# The left column: the step list above the activity box (spec §4.1). 240 fits
# the longest step name at STEP_ROW_H and a format_log_entry line on one row;
# fixed, so the canvas never changes width when either one's content does.
LEFT_COLUMN_W = 240


class _PrecomputedStep(Step):
    """Records an already-computed image (from async processing) into history."""

    def __init__(self, name: str, image) -> None:
        self.name = name
        self._image = image

    def options(self) -> list[str]:
        return []

    def default_option(self) -> str:
        return ""

    def apply(self, img, option):
        return self._image


def _sat_compute(base, amount, nebula, layers):
    """Saturation's effect from what `_sat_inputs` read: pure, so it can run on
    the pool and is the same function Apply runs."""
    img = base
    if layers is not None:
        starless, stars, mask = layers
        img = nebula_saturate(starless, stars, nebula, mask=mask)
    return saturate(img, amount)


def _fringe_compute(layers, strength):
    """De-green Stars from its prepared layers (split or mask): pure, see above."""
    _, kind, a, b, _c = layers
    if kind == "split":
        return remove_green_fringe(a, b, float(strength))
    return remove_green_fringe_masked(a, b, float(strength))


class _PrepSlot:
    """(sig, array) a live preview prepared for one step. Read by that step's
    preview job on the pool, written only on the UI thread — and only between
    jobs, since the runner runs one at a time — and used only when `sig` is the
    job's own base's, so a write landing mid-job can never pair a base with
    another base's array."""
    __slots__ = ("held", "token")

    def __init__(self) -> None:
        self.held = None
        self.token = None       # the base_token it was kept for: Apply checks both


def _display(data):
    """What `_show_preview` paints, made on the pool: clipping 33 MP is not free."""
    return np.clip(data, 0.0, 1.0).astype(np.float32)


def _share_rgb8(data):
    """The 8-bit RGB frame Share works from; pure, so the pool can make it."""
    return share_to_rgb8(data)


# What a restored solve that no longer fits the picture is stamped with: equal
# to no `_solve_sig()`, so every user of the solve treats it as stale.
_STALE_SOLVE_SIG = ("stale",)


def _restored_object(saved: dict, wcs):
    """A CatalogObject from a saved bundle, read the way today's catalogue reads.

    Only known fields are taken, so a bundle from a newer build (one more field)
    still restores. The common name is looked up afresh: a bundle solved before
    IC 1805 was named saved "" and would show the old label for ever. r_px is
    not saved (see _solve_state_dict) and is recomputed as objects_in_field does."""
    from dataclasses import fields
    from ..core.catalog import CatalogObject, _pixscale_arcsec, common_name_for, name_correction
    known = {f.name for f in fields(CatalogObject)}
    o = CatalogObject(**{k: v for k, v in saved.items() if k in known and k != "r_px"})
    # A correction wins, a blank one too: "" or the saved name would restore
    # IC 434 as the "Flame Nebula" that the correction exists to remove.
    fix = name_correction(o.name)
    o.common = fix if fix is not None else (common_name_for(o.name) or o.common)
    pixscale = _pixscale_arcsec(wcs) if wcs is not None else 0.0
    o.r_px = (o.major_arcmin * 60.0 / 2.0) / pixscale if pixscale > 0 else 0.0
    return o


def _slot_property(name):
    return property(lambda self: self._prep_slots[name].held,
                    lambda self, value: setattr(self._prep_slots[name], "held", value))


class _ToolProgressSignals(QObject):
    """Marshals a long tool's progress from the worker thread onto the GUI one.

    GraXpert prints a percentage every couple of seconds through a denoise that
    can run for minutes; `core.tasks.report_progress` calls the sink from the
    worker, and touching a widget from there is a crash waiting to happen.
    Same Signal-based plumbing the other progress paths use."""

    progress = Signal(int, int)


class _AutoEnhanceSignals(QObject):
    """Marshals run_auto_plan's on_progress callbacks (fired from the worker
    thread when async is enabled) back onto the GUI thread via a queued
    connection — mirrors batch_dialog/haoiii_dialog/stack_dialog's Signal-based
    progress plumbing."""
    progress = Signal(int, int, str)


_NEWER_VERSION = object()   # sentinel: the bundle needs a newer build


class _LoadSignals(QObject):
    """Marshals load_project's on_progress callback back onto the GUI thread —
    mirrors _SaveSignals. Loading is the SLOWER half of the pair and reported
    nothing, so a large project looked like a hang."""
    progress = Signal(int, int)


class _SaveSignals(QObject):
    """Marshals save_project's on_progress callback (fired from the worker
    thread when async is enabled) back onto the GUI thread via a queued
    connection — mirrors _AutoEnhanceSignals."""
    progress = Signal(int, int)




# Two star splits at most. Each is a starless + stars pair — about 800 MB for a
# 33 Mpx drizzled frame — so this is a real memory decision, not a free win. Two
# is still fewer copies than the three per-surface caches it replaced.
_SPLIT_CACHE_MAX = 2


def write_environment(settings, window_size: str) -> None:
    """What this install IS, written once when the app starts.

    Cheap on purpose: version, platform, geometry and the tool PATHS. NO
    subprocesses — versions are probed when a report is actually being written,
    because ASTAP's probe took 60 seconds on the machine this was measured on
    (2026-09-22) and a launch must not pay for that.

    Written at startup rather than collected when the report is composed,
    because a hard crash leaves nothing to collect from: the Share segfault of
    2026-09-21 took the whole process with it, and this file survives that.
    """
    import platform

    from .. import __version__
    sessionlog.write(f"--- Nocturne {__version__} · "
                     f"{platform.system()} {platform.release()} "
                     f"({platform.machine()}) · window {window_size}")
    for field, name in (("graxpert_path", "GraXpert"), ("rcastro_path", "RC-Astro"),
                        ("starnet_path", "StarNet2"), ("astap_path", "ASTAP")):
        path = getattr(settings, field, "") or ""
        sessionlog.write(f"    {name:9} {path or '(not set)'}")


def render_engine(tag: str) -> str:
    """How an engine tag is WRITTEN for a person.

    "free" is the internal tag — `_split_tagged` has used it since 2026-09-18
    and every surface stores it — but it names a price rather than a method,
    and the path it means is Nocturne's own code. One renderer rather than a
    mapping repeated at each call site, because the first version of this
    shipped `(built-in)` on the new lines while three older ones still said
    `(free)`, which is the exact fault `splitter_name`'s docstring says it
    exists to prevent.
    """
    if tag == "free":
        return "built-in"
    if tag.startswith(nr_models.LOG_PREFIX):
        return nr_models.engine_label(tag[len(nr_models.LOG_PREFIX):], bare=True)
    # RC Astro is the SUITE; what ran is one of its products, and that is the
    # name people know and search for (Andreas, 2026-10-05). The short tags stay
    # what history and projects store; only the writing changes.
    return RC_PRODUCT_NAMES.get(tag, tag)


def nr_engine_choices(models) -> dict[str, str]:
    """Noise Reduction's dropdown entry for each Nocturne NR model -> the engine
    it commits. "Nocturne NR — Odin"; two models sharing a name carry their ids,
    or the two entries would be indistinguishable and one unreachable."""
    names = [m.name for m in models]
    out: dict[str, str] = {}
    for m in models:
        label = (f"Nocturne NR — {m.name}" if names.count(m.name) == 1
                 else f"Nocturne NR — {m.name} ({m.id})")
        # A model's name is its author's text. Unbounded, one long name sets the
        # panel's minimum width; the full name is the entry's tooltip.
        if len(label) > _NR_LABEL_MAX:
            label = label[:_NR_LABEL_MAX - 1].rstrip() + "…"
        while label in out:                 # elision made two entries identical
            label = f"{label[:_NR_LABEL_MAX - len(m.id) - 3]}… {m.id}"
        out[label] = nr_models.PREFIX + m.id
    return out


# Longest dropdown label for a Nocturne NR model, in characters: the side panel's
# width cap fits about this much beside the "Engine" label at the UI font.
_NR_LABEL_MAX = 34


# The RC Astro products by the internal tags steps record in last_engine.
RC_PRODUCT_NAMES = {"NoiseX": "NoiseXTerminator", "BlurX": "BlurXTerminator",
                    "StarX": "StarXTerminator"}
# Noise Reduction's engine choice: the product, not the suite (it said "RC-Astro").
NOISEX_CHOICE = RC_PRODUCT_NAMES["NoiseX"]


# The layout's own minimum, rounded up — below it Qt squeezes widgets past
# their minimum hints. Measured 2026-09-25, window.minimumSizeHint() with an
# image loaded, identical on every step and with busy + a long warning:
# offscreen 1067 x 641, macOS fonts 1116 x 622. The previous 960 x 600 sat
# under both. Must stay within 1280 x 690 so a 1280x720 screen, less its menu
# bar, still fits the window (test_window_geometry guards both bounds).
# Re-measured 2026-09-25 after the pinned header/action row and the yielding
# histogram (floor 80 px) — identical on every step, with or without Linear
# Denoise: offscreen 1067 x 518 bare style, 1134 x 576 under the app
# stylesheet. The height keeps its margin; the styled WIDTH (1134) was
# already over 1120 before this change and is left for the small-screen work.
MIN_WINDOW = (1120, 650)


def _remove_quietly(path: str) -> None:
    """A staged file or folder nobody will use; already gone is fine."""
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
    except OSError:
        pass


def _and_join(words: list[str]) -> str:
    """"A", "A and B", "A, B and C"."""
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _plain_step_line(name: str, option) -> str:
    """A step's line rebuilt from its history record, where the line it logged
    is not known: text and numbers as they are, anything structured left out."""
    if isinstance(option, bool) or not isinstance(option, (str, int, float)):
        option = ""
    elif isinstance(option, float):
        option = f"{option:g}"
    return format_log_entry(name, option, None)


# How much of a failed tool's own output the details row and the log keep.
_OUTPUT_TAIL = 20


class MainWindow(QMainWindow):
    _JOB_LOG_EVERY = 10      # percent between log lines; the panel shows every tick
    _recover_prep = _slot_property("_recover_prep")
    _lc_prep = _slot_property("_lc_prep")

    def __init__(self, settings_path: str, check_updates: bool = True,
                 telemetry: bool = True) -> None:
        super().__init__()
        self.setWindowTitle(app_title())
        self._settings_path = settings_path
        self.settings = load_settings(settings_path)
        self.project: Project | None = None
        self._project_path: str | None = None   # current .nocturne bundle path, if saved/opened
        self._dirty = False   # True once the project has un-saved edits
        self._solve = None  # (sig, SolveResult, objects) once a plate-solve lands
        # The one solve as it was before and after each Rotate / Flip, by framing
        # signature, so Undo/Redo across a turn gets its annotations back.
        self._turned_solves: dict = {}
        # The last gallery send: None, or {"key", "state": "sending"|"sent"|
        # "failed", "message"}. The rule: it applies to the exact VERSION that
        # was sent — `key` is _gallery_key(), the workspace generation plus the
        # history state at the Export position. A panel rebuilt over the same
        # version (a plate solve landing, any _rebuild_panel) starts from it,
        # so Send stays off mid-send and once sent; an edited picture is a new
        # version and may be sent again (review 2026-10-14). On the WINDOW,
        # not the panel, because the panel is rebuilt mid-send.
        self._gallery_send = None
        # _gallery_key() of the last version that EXPORTED successfully. Share
        # to the gallery waits for it (C2, Andreas 2026-10-14): the gallery
        # shows what you exported, and a picture edited since is a new version
        # that needs a new export. A failed or cancelled export never sets it.
        self._exported_key = None
        # (shown name, path to reveal) of the last export from THIS image, for
        # the Export step's "Saved … · Show in Finder" line. Cleared with the
        # workspace, so an old file is never announced over new work.
        self._last_export: tuple[str, str] | None = None
        # Export's signature switch: per picture, NOT a setting. Held here (the
        # panel is rebuilt often and takes the controls with it) and handed back
        # to each new panel's controls. The same for its place override.
        self._signature_on = False
        self._signature_place = None
        self._hint_source = "header"  # where the solver's scale hint came from
        self._solve_freshness = None  # "solved" | "cached" | None -- drives SolvePanel's
                                       # badge alongside "not_solved"/"stale", which are
                                       # recomputed generically (see _sync_solve_panel)
        self._solve_elapsed = 0.0     # seconds the last FRESH solve took; carried through
                                       # cache reuse so the result card can still say how
                                       # long the underlying solve originally took
        self._cache_dir = os.path.join(os.path.dirname(settings_path), "cache")
        self._signature_dir = os.path.join(os.path.dirname(settings_path), "signature")
        # Beside settings.json, as the cache is: tests get a sandboxed library.
        self._presets = PresetLibrary(presets_dir(settings_path))
        # The preset Crop's Apply will run after the crop. A choice, not an
        # edit: nothing is applied until Apply is pressed.
        self._chosen_preset = None
        self._chip_thumb = (None, None)     # (preset id, QPixmap): read once, not per drag
        self._prune_staged()    # what a crash or kill mid-open left behind
        # How LINEAR data is DRAWN. A view preference, never image state: it is
        # a property of how you are looking, not of what you captured, so it
        # lives here rather than on AstroImage.metadata. Measurements keep the
        # default deliberately — see core.autostretch.autostretch. Set BEFORE
        # the stage list, which asks it which stages to omit.
        self._opened_as_tiff = False
        self._view_linked = True
        self._view_linked_at_stretch = None   # Import's choice when Stretch last committed
        # Furthest stage index reached with THIS image. It separates a step you
        # walked past and left alone from one you have never been to — the
        # current index alone cannot, because jumping back makes it go down.
        # Reset on a new image and on Close Project, or the previous image's
        # walk would mark steps as skipped in a session that never touched them.
        self._high_water = 0
        self._stages = path_stages(disable=self._disabled_stages())
        self._stage = 0
        self._bg_runner = run_cli
        self._rc_runner = run_cli
        self._busy = False
        self._async_enabled = True  # tests set False for deterministic apply
        self._share_pending = False  # Share's 8-bit copy is being made (_share)
        # (nav counter at defer time, target stage index) to land once the
        # in-flight apply's worker actually completes ("Apply and continue"
        # on an async step) — see _go_to and _land_deferred_nav. Navigating
        # the instant the button is pressed would run _rebuild_panel/
        # _ensure_stretched against a project the worker hasn't finished
        # mutating yet.
        self._deferred_nav = None
        self._apply_run = None      # the rest of an Apply plan, parked on an async press
        # Bumped by _go_to on every navigation that actually completes.
        # _deferred_nav captures this at defer time; _land_deferred_nav bails
        # if it has moved on. A bare stage-index comparison looked equivalent
        # but isn't: leave the origin stage and come back to it (GraXpert
        # applies are documented elsewhere in this file as taking minutes —
        # ample time to check another step) and the index matches again by
        # coincidence even though real navigation happened in between. A
        # monotonic counter cannot recur, so it catches that round trip and
        # any other intervening navigation, not just "currently elsewhere".
        self._nav_seq = 0
        self._active_token = None       # the NEWEST running op's CancelToken, for progress/cancel display
        # Every running op's token. Busy means this is non-empty — not "the
        # newest op is running": when a second job ended first, that reading
        # released busy for the first, and a step applied in the idle-looking
        # window was erased from the pixels when the first landed (audit
        # 2026-10-05, finding 2).
        self._running: set = set()
        self._run_seq = 0
        self._busy_start = 0.0          # time.monotonic() when the current op started
        # Bumped every time the workspace is replaced (new image, opened bundle,
        # Close Project). A background op captures it at launch and its callbacks
        # refuse to touch a workspace that is no longer the one they started on.
        # See _swap_workspace.
        self._project_gen = 0
        # (hi_frac, lo_frac) already clipped when this image was imported, or
        # None for a raw linear import. See _capture_clip_baseline.
        self._clip_baseline = None
        # Which build last saved the bundle we are looking at, for the provenance
        # footer. None for a project that was never loaded from disk — then the
        # steps ran in THIS build and the footer's own version is the truth.
        self._saved_app_version = None
        # Clipping that is a dark REGION rather than single-pixel noise. This is
        # what the warning ALARMS on; the raw histogram figure is what it
        # REPORTS, because the overlay marks exactly those pixels.
        self._structural_clip = None
        self._structural_baseline = None
        # Set by the object list's X; cleared whenever annotations are toggled
        # or a fresh solve lands. See _sync_object_list_visibility.
        self._object_list_dismissed = False
        self._pool = QThreadPool.globalInstance()
        # Live previews off the UI thread, newest slider position wins (F1).
        # Not _run_busy: a preview locks and dims nothing (F2).
        self._previews = PreviewRunner(self, pool=self._pool,
                                       is_async=lambda: self._async_enabled)
        self._job_queue = JobQueue(self)
        self._job_queue.progress.connect(self._on_job_progress)
        self._job_queue.finished.connect(self._on_job_finished)
        self._job_queue.failed.connect(self._on_job_failed)
        # Last percentage LOGGED per job, so the log gets a line every 10% rather
        # than one every couple of seconds. The log is append-only and permanent;
        # an hour of ticks would bury everything else that happened.
        self._job_logged_at: dict[int, int] = {}
        self._tool_progress = _ToolProgressSignals()
        # No phase name: the busy LABEL above the bar already says what is
        # running — "Separating stars…", "Denoising with GraXpert…" — and every
        # tool reports through this one sink, so naming the operation here named
        # it wrongly. A star split showed "Denoising — 14%" under a label that
        # said it was separating stars. The bar says how far; the label says what.
        self._tool_progress.progress.connect(
            lambda done, total: self._set_progress("", done, total))
        self._auto_signals = _AutoEnhanceSignals()
        self._auto_signals.progress.connect(self._on_auto_progress)
        self._auto_preset_name = PRESET_NAMES["natural"]   # for the progress label
        self._auto_progress_label = None     # a user preset's own; None = Auto Enhance's
        self._save_signals = _SaveSignals()
        self._save_signals.progress.connect(
            lambda d, t: self._set_progress("Saving project", d, t))
        self._load_signals = _LoadSignals()
        self._load_signals.progress.connect(
            lambda d, t: self._set_progress("Opening project", d, t))
        self._load_project_fn = None    # override to inject; None = the real one,
                                        # resolved at CALL time so monkeypatching
                                        # the module still works
        self._open_seq = 0                     # see _open_project's supersede guard
        self._saves_done = 0                   # see _save_and_wait
        self._after_open = None    # what to do once a picked image has opened (Auto Enhance)
        self._hold_paint = False   # open_image draws its picture once, at the end
        # Spacebar before/after peek: toggles the main image between the current
        # state and the previous one (the last applied step). App-wide event
        # filter so Space works regardless of focus (except in text inputs).
        self._peek_active = False
        self._displayed = None   # the AstroImage currently on the canvas (peek 'after')
        self._canvas_img = None  # the AstroImage actually on the canvas (peek-aware)
        self._compare_img = None  # the AstroImage shown left of the before/after divider
        self._show_clipping = False
        QApplication.instance().installEventFilter(self)
        self._busy_shown = False        # whether the delayed visuals are currently up
        # The step panel's inputs while busy — see _gate_panel
        self._panel_gate = BusyGate()
        self._cursor_active = False     # whether an override cursor is currently set
        self._busy_label_text = ""      # base label text (ellipsis animation appends)
        self._ellipsis_n = 0
        self._busy_timer = QTimer(self)
        self._busy_timer.setSingleShot(True)
        self._busy_timer.timeout.connect(self._show_busy_visuals)
        self._ellipsis_timer = QTimer(self)
        self._ellipsis_timer.setInterval(BUSY_DELAY_MS)
        self._ellipsis_timer.timeout.connect(self._tick_ellipsis)
        self._progress_state = ("", 0, 0)   # last (phase, done, total) from _set_progress
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)   # 1s tick while busy visuals are shown
        self._elapsed_timer.timeout.connect(self._tick_elapsed)
        # Levels live-preview: a debounced (90 ms) non-committing render.
        self._levels_pending = None
        # Whether the Levels values on screen came from Auto rather than a
        # hand-set slider. A recipe stores the DECISION when they did, so it
        # re-derives per image instead of replaying one frame's noise floor.
        self._levels_auto = False
        # (base token, AutoBlack): what the current Auto decided for the Levels
        # input it was pressed on. Auto's search costs ~0.8 s on a 33 MP frame,
        # and the preview, the colour sliders and the commit all need it.
        self._levels_auto_cache = None
        self._levels_timer = QTimer(self)
        self._levels_timer.setSingleShot(True)
        self._levels_timer.timeout.connect(self._render_levels_preview)
        # Stretch live-preview: a debounced (90 ms) non-committing render.
        self._stretch_pending = None
        self._stretch_timer = QTimer(self)
        self._stretch_timer.setSingleShot(True)
        self._stretch_timer.timeout.connect(self._render_stretch_preview)
        # Saturation live-preview: a debounced (90 ms) non-committing render.
        self._sat_pending = None
        self._sat_timer = QTimer(self)
        self._sat_timer.setSingleShot(True)
        self._sat_timer.timeout.connect(self._render_saturation_preview)
        self._sat_layers = None   # the ACTIVE step's handle into _splits (see _remember_split)
        self._sat_mask = None     # (sig, mask): Saturation's nebula mask, built once per split
        # (sig, array): what the Recover Core / Local Contrast slider does not
        # change, computed once per base by the live preview (_request_prepared)
        # and reused by Apply. In slots, so a preview job reads the slot, not self.
        self._prep_slots = {"_recover_prep": _PrepSlot(), "_lc_prep": _PrepSlot()}
        self._base_cache = None   # (base token, image): see _preview_base
        self._sat_failed = None   # sig of a prepare that has not landed (failed/cancelled/running)
        # Local-contrast live-preview: a debounced (90 ms) non-committing render.
        self._lc_pending = None
        self._lc_timer = QTimer(self)
        self._lc_timer.setSingleShot(True)
        self._lc_timer.timeout.connect(self._render_lc_preview)
        # Recover-core live-preview: a debounced (90 ms) non-committing render.
        self._recover_pending = None
        self._recover_timer = QTimer(self)
        self._recover_timer.setSingleShot(True)
        self._recover_timer.timeout.connect(self._render_recover_preview)
        # Curves live-preview: a debounced (90 ms) non-committing render.
        self._curve_pending = None
        # Curve slots OTHER than RGB/all — the per-channel and per-hue-range
        # curves set in the large editor. The inline editor holds RGB/all and
        # knows nothing about these, so they live here and are merged in at the
        # one place the option is committed. Without that, a tweak in the inline
        # editor after setting a red curve in the dialog would silently discard
        # it: the step would still apply and only the picture would be wrong.
        self._curve_matrix: dict = {}
        self._curve_timer = QTimer(self)
        self._curve_timer.setSingleShot(True)
        self._curve_timer.timeout.connect(self._render_curve_preview)
        # Green-fringe live-preview: the (slow) StarX split runs once on entering
        # the step (async, cached in _fringe_layers); the toggle then previews the
        # instant de-green + recombine via a debounced (90 ms) render.
        self._fringe_layers = None    # (sig, starless, stars) once the split lands
        self._fringe_pending = None
        self._fringe_ready = False
        # Colour-cast (tint/temperature) live preview: multiplicative gains, so
        # cheap. Debounced 90 ms like the others. SKY method only — see
        # _render_tint_preview for why photometric cannot be previewed live.
        self._tint_pending = None
        self._tint_timer = QTimer(self)
        self._tint_timer.setSingleShot(True)
        self._tint_timer.timeout.connect(self._render_tint_preview)
        # Remove-Green (SCNR) live preview: a pure per-pixel op, debounced 90 ms.
        self._rg_pending = None
        self._rg_timer = QTimer(self)
        self._rg_timer.setSingleShot(True)
        self._rg_timer.timeout.connect(self._render_removegreen_preview)
        # Star-reduction live-preview: the (slow) StarX split runs once on entering
        # the step (async, cached in _sr_layers); the slider then previews the fast
        # wing-curve reduce_stars instantly via a debounced (90 ms) render.
        self._sr_layers = None    # the ACTIVE step's handle into _splits
        # THE store. sig -> (starless, stars, tag), shared by Star Reduction,
        # Saturation, Colour Balance and Narrowband. Insertion-ordered, so the
        # oldest entry is the one evicted. See _remember_split.
        self._splits: dict = {}
        self._sr_pending = None
        self._sr_ready = False
        self._sr_timer = QTimer(self)
        self._sr_timer.setSingleShot(True)
        self._sr_timer.timeout.connect(self._render_sr_preview)
        # De-green Stars gained an Amount slider on 2026-09-19 and needs the
        # same debounce: the preview is cheap (the split is already cached) but
        # a full-frame recombine per slider tick is not free on a drizzled
        # frame.
        self._fringe_timer = QTimer(self)
        self._fringe_timer.setSingleShot(True)
        self._fringe_timer.timeout.connect(self._render_fringe_preview)

        central = QWidget()
        outer = QVBoxLayout(central)
        root = QHBoxLayout()
        outer.addLayout(root, 1)

        self.stepper = Stepper()
        self.stepper.set_stages(self._stages)
        self.stepper.stageSelected.connect(self._go_to)
        self._left_column = QWidget()
        self._left_column.setFixedWidth(LEFT_COLUMN_W)
        left = QVBoxLayout(self._left_column)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.stepper)
        self.activity = ActivityPanel()
        left.addWidget(self.activity, 1)
        root.addWidget(self._left_column)
        self._size_stepper()

        self.image_view = ImageView()
        self.image_view.cropBoxShown.connect(self._on_crop_box_shown)
        self.image_view.cropBoxChanged.connect(self._update_crop_readout)
        self.image_view.cropDismissRequested.connect(self._on_crop_dismiss)
        self.image_view.annotationsToggled.connect(self._on_annotations_toggled)
        # Label placement is only correct for the zoom it was computed at, so the
        # overlay is rebuilt when the scale changes. Debounced: a wheel gesture
        # emits many steps and only the final one matters.
        self._zoom_relayout = QTimer(self)
        self._zoom_relayout.setSingleShot(True)
        self._zoom_relayout.setInterval(120)
        self._zoom_relayout.timeout.connect(self._relayout_annotations)
        self.image_view.zoomChanged.connect(lambda _z: self._zoom_relayout.start())
        self.image_view.hovered.connect(self._on_hover)
        self.image_view.hoverLeft.connect(self._on_hover_left)
        self.image_view.set_pixel_cursor(True)   # crosshair where the readout reads
        self._center_stack = QStackedWidget()
        self._welcome = WelcomeScreen(
            self._choose_fits, self._open_stack,
            on_open_project=lambda: self._open_project(),
            on_haoiii=self._open_haoiii,
            on_recent=lambda p: self._open_project(p),
            recent=lambda: list(self.settings.recent_projects),
            locked=lambda: self._busy,
            on_cancel=lambda: self._cancel_active())
        self._center_stack.addWidget(self._welcome)   # page 0
        self._center_stack.addWidget(self.image_view)  # page 1
        # Drag a project or an image onto the window to open it (2026-10-06).
        # A QGraphicsView accepts drops by default and would swallow a file
        # dragged over the picture before the window saw it; nothing in the
        # view uses drops, so it hands them on.
        self.setAcceptDrops(True)
        self.image_view.setAcceptDrops(False)       # its viewport too
        self._drop_overlay = QLabel(self._center_stack)
        self._drop_overlay.setObjectName("dropOverlay")
        self._drop_overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._drop_overlay.hide()
        root.addWidget(self._center_stack, 1)

        # The right column is fixed zones around one scrolling middle (spec
        # §4.2): no step's panel can push the window taller or move Next.
        self._side = SidePanel(width=RIGHT_PANE_W)
        right = self._side
        self._right_panel = right
        self._right_layout = right.layout_
        self.histogram_view = HistogramView()
        right.set_histogram(self.histogram_view)   # yields first on short windows
        # The preview's sign of life: small, no text, no Cancel — a preview is
        # not the step working, and the next tick replaces it anyway. On the
        # histogram's corner, because the histogram is what it is about to move.
        self._preview_ring = ProgressRing(self.histogram_view, size="small")
        self._preview_ring.hide()
        self._previews.busyChanged.connect(self._sync_preview_ring)
        self._info_strip = QLabel("")               # resolution · integration · object, under the histogram
        self._info_strip.setObjectName("importMeta")   # readable style
        self._info_strip.setWordWrap(True)
        right.histogram_zone.addWidget(self._info_strip)
        self._clip_toggle = right.clip_toggle
        self._clip_toggle.toggled.connect(self._on_show_clipping)
        self.solve_panel = SolvePanel()
        self.solve_panel.set_layers(dict(self.settings.annotation_layers))
        self.solve_panel.set_density(self.settings.annotation_density)
        self.solve_panel.layersChanged.connect(self._on_annotation_layers_changed)
        self.solve_panel.densityChanged.connect(self._on_annotation_density_changed)
        self.solve_panel.resolveRequested.connect(self._on_resolve_requested)
        self.image_view.object_panel.closeRequested.connect(self._on_object_list_dismissed)
        self.image_view.object_panel.objectActivated.connect(self._on_object_activated)
        # In its own floating tool window (Andreas, 2026-09-26), not the right
        # column: opening it there pushed the step's content down.
        self._solve_window = SolveWindow(self.solve_panel, self)
        self._solve_window.closed.connect(self._on_solve_window_closed)
        self._panel = right.panel
        # "How this works" is on each panel's title line (its help_link) and
        # opens the help WINDOW at the step's topic. The step's long help no
        # longer lives in the right column (Andreas, 2026-10-05): inline it was
        # a wall of text nobody reads, and scrolling it moved Apply and Reset —
        # the column is for controls. This placeholder only stands in until the
        # first panel is built.
        self._help_header = QLabel("")
        self._help_header.hide()
        self._current_topic_id = None
        self._help_dlg = None         # ONE help window, reused (see _open_help)
        self._help_following = None   # the step topic it last showed for us
        self._peek_label = right.peek_label
        self._busy_label = right.busy_label
        self._progress = right.progress
        self._busy_ring = right.busy_ring
        self._elapsed_label = right.elapsed_label
        self._cancel_btn = keep_live(right.cancel_btn)
        self._cancel_btn.clicked.connect(self._cancel_active)
        self._warning = right.warning
        self._show_details_btn = right.details_btn
        self._show_details_btn.clicked.connect(self._toggle_diagnostic_details)
        self._copy_log_btn = right.copy_log_btn
        self._copy_log_btn.clicked.connect(self._copy_diagnostic_to_clipboard)
        self._last_diagnostic = ""
        self._diag_pending = False                  # a tool error's details are on offer
        self._back_btn = right.back_btn
        self._next_btn = right.next_btn
        self._back_btn.clicked.connect(self.go_back)
        self._next_btn.clicked.connect(self.go_next)
        self._sync_status_slot()
        root.addWidget(right)

        # The old step-log and output-box APIs, over the one activity stream.
        self.log_panel = ActivityChannel(self.activity, "step")
        self.log_panel.on_entry = self._remember_step_line
        self._step_lines: dict[tuple, str] = {}
        self._step_lines_from = -1
        self.output_panel = ActivityChannel(self.activity, "result")
        self._chrome_visible = False

        self.setCentralWidget(central)
        self.setMinimumSize(*MIN_WINDOW)
        self._build_toolbar()
        self._apply_toolbar_style()
        self._build_menu()
        # A group, not a loop of setEnabled: a disabled group holds each
        # action's OWN value (what _refresh decides mid-run) and hands it back
        # when re-enabled, so the lock never fights the code that gates a tool.
        self._busy_lock = QActionGroup(self)
        self._busy_lock.setExclusionPolicy(QActionGroup.ExclusionPolicy.None_)
        for act in self._busy_locked_actions():
            if isinstance(act, QAction):
                self._busy_lock.addAction(act)
        self._busy_locked_widgets: list = []
        self._show_chrome(False)  # full-bleed welcome until an image is loaded

        # BOTH gates. The argument is how the test suite keeps itself off the
        # network; the setting is the user's answer, and until 2026-09-17 there
        # was no way for them to give one — the request went out on every launch
        # with nothing anywhere saying it would.
        # What the startup check found, for Settings ▸ General: (outcome, when).
        self._update_result = ("off", None)
        if check_updates and self.settings.check_updates:
            self._update_result = ("pending", None)
            run_async(self._pool, latest_release_version, self._on_update_check)

        # Same shape, same reason: the argument keeps the suite off the network,
        # the setting is the user's answer. Asking happens on a timer rather
        # than here so the window is UP and visible behind the question — a
        # modal over a half-built window looks like something went wrong, and a
        # question about data asked from a blank screen is the worst first
        # impression this app could make.
        # An OWNED timer, not QTimer.singleShot: a static singleShot keeps the
        # callback alive independently of this window, so the question could be
        # asked after it had gone. Found in the test suite, where a leaked timer
        # popped the modal in the middle of an unrelated test and blocked it —
        # the same thing would happen to a user who quit within the delay.
        # Parented to self, so it dies with the window.
        self._telemetry_enabled = telemetry
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setSingleShot(True)
        self._telemetry_timer.timeout.connect(self._telemetry_first_run)
        if telemetry:
            self._telemetry_timer.start(400)

    def _toggle_fullscreen(self) -> None:
        """Distraction-free inspection: the image, and nothing else.

        Everything except the canvas goes — toolbar, the left column (steps and
        activity) and the right panel. The zoom pill stays: it is the one
        control you want while inspecting, and it is already dark-on-dark
        rather than an accent colour.

        Zoom and pan are deliberately NOT reset. You enter this to look closely
        at something, so throwing away the view you came in with would defeat it.
        A view that was FITTED does re-fit to the larger viewport, which is right
        and falls out of ImageView's resize behaviour for free.

        The menu bar is left alone: on macOS it lives in the system bar, not the
        window, so hiding it here would do nothing useful.
        """
        if self.isFullScreen():
            self._exit_fullscreen()
            return
        self.showFullScreen()        # changeEvent hides the chrome

    def _exit_fullscreen(self) -> None:
        if not self.isFullScreen():
            return
        self.showNormal()            # changeEvent restores the chrome

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        """EVERY way into or out of fullscreen lands here, not only F: on
        macOS the green title-bar button, and the "Enter Full Screen" item
        AppKit adds to a menu titled "View", both change the window state
        without calling `_toggle_fullscreen`. Handling the transition here
        means each route hides and restores the chrome the same way, and F
        or Escape afterwards always finds a snapshot to restore from."""
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange or not hasattr(self, "_jobs_bar"):
            return
        was_full = bool(event.oldState() & Qt.WindowState.WindowFullScreen)
        now_full = self.isFullScreen()
        if now_full and not was_full:
            self._hide_chrome_for_fullscreen()
        elif was_full and not now_full:
            self._restore_chrome_after_fullscreen()

    def _hide_chrome_for_fullscreen(self) -> None:
        if getattr(self, "_pre_fullscreen", None) is not None:
            return                   # already entered — never overwrite the snapshot
        # Remember what was actually visible — on the welcome screen the chrome
        # is already hidden, and exiting must not conjure it into existence.
        self._pre_fullscreen = {
            "toolbar": self._toolbar.isVisible(),
            "jobs_bar": self._jobs_bar.isVisible(),
            "left": self._left_column.isVisible(),
            "right": self._right_panel.isVisible(),
            # A tool window floats above the main one; fullscreen is "the
            # image and nothing else", so it goes too and comes back after.
            "solve": self._solve_window.isVisible(),
        }
        for w in (self._toolbar, self._jobs_bar, self._left_column, self._right_panel,
                  self._solve_window):
            w.setVisible(False)

    def _restore_chrome_after_fullscreen(self) -> None:
        # No snapshot should be impossible now; if it happens, fall back to
        # what the chrome state says rather than showing everything.
        prev = getattr(self, "_pre_fullscreen", None) or {
            "toolbar": True, "jobs_bar": True,
            "left": self._chrome_visible, "right": self._chrome_visible}
        self._pre_fullscreen = None
        self._toolbar.setVisible(prev["toolbar"])
        self._jobs_bar.setVisible(prev["jobs_bar"])
        self._left_column.setVisible(prev["left"])
        self._right_panel.setVisible(prev["right"])
        if prev.get("solve"):
            self._solve_window.show()
        self._sync_left_column()    # restates from chrome state, not the captured snapshot

    def _show_chrome(self, visible: bool) -> None:
        """Show/hide the left column + right panel so the welcome screen is a clean
        full-bleed empty state (no redundant Import panel/stepper before load)."""
        self._chrome_visible = visible
        self._sync_left_column()
        self._right_panel.setVisible(visible)
        if not visible and self._solve_window.isVisible():
            # Back to the welcome screen (Close Project): with no image the
            # tool has nothing to solve. In the column it went with the chrome.
            self._solve_window.hide()
            self._on_solve_window_closed()
        self._rebuild_panel()
        self._refresh()

    def _sync_left_column(self) -> None:
        """The step list shows with the chrome; the welcome screen stays
        full-bleed. Background jobs live in the toolbar's JobsIndicator now
        (spec §6), not in this column, so a job starting or finishing has no
        say here. Fullscreen hides the column regardless of chrome state."""
        self.stepper.setVisible(self._chrome_visible)
        if not self.isFullScreen():
            self._left_column.setVisible(self._chrome_visible)

    def _size_stepper(self) -> None:
        """The step list fixes its own height to its content (Stepper) and
        never scrolls; the activity box below takes the rest and scrolls."""
        self.stepper._fit_height()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        """Offer to save before discarding an edited (un-saved) project on
        quit, then stop any background stacks — in that order: a user who
        cancels the unsaved-project prompt has not quit, so nothing running
        in the background should have been touched by then.
        """
        if any(not getattr(t, "user_cancellable", True) for t in self._running):
            # A result that exists nowhere else is seconds from opening; quitting
            # under it would drop it, and asking about saving now would ask
            # about a picture it is about to replace.
            self._show_warning("Finishing opening a result — quit again in a moment.")
            event.ignore()
            return
        if not self._confirm_save_if_dirty():
            event.ignore()
            return
        if not self._cancel_jobs_for_quit():
            event.ignore()
            return
        if self._solve_window.isVisible():
            self._on_solve_window_closed()   # keep its place for the next launch
        dlg = self._help_dlg
        if dlg is not None and shiboken6.isValid(dlg) and dlg.isVisible():
            # Quitting hides it without finished(): save its place here too.
            self._remember_help_geometry()
        for t in self.findChildren(QTimer):
            t.stop()   # cancel any pending debounced preview before deleting its snapshots
        self._previews.cancel()     # and one computing: nothing lands on a closed window
        # An open still reading must not land on a closed window either: the
        # generation bump drops its result, and the cancel makes its worker
        # remove what it staged once it next checks (after the prune below).
        self._swap_workspace()   # cancels, and bumps the generation
        self._clear_cache()   # leave nothing behind on quit
        self._prune_staged()
        # Its files are gone now: a cancelled op ending after this re-synced
        # the controls from project.current() and raised FileNotFoundError.
        self.project = None
        if not self.isFullScreen():
            self.settings.window_geometry = bytes(self.saveGeometry().toHex()).decode()
            save_settings(self.settings, self._settings_path)
        event.accept()

    def restore_geometry_from_settings(self) -> bool:
        """Where the window was last time — unless that place no longer exists.
        A geometry saved on an external monitor that is now unplugged would
        otherwise open the window somewhere nobody can see it."""
        raw = self.settings.window_geometry
        if not raw:
            return False
        try:
            ok = self.restoreGeometry(QByteArray.fromHex(raw.encode()))
        except Exception:        # noqa: BLE001 — a settings value is never a reason not to open
            return False
        if not ok:
            return False
        frame = self.frameGeometry()
        visible = any(s.availableGeometry().intersected(frame).width() >= 200
                      and s.availableGeometry().intersected(frame).height() >= 200
                      for s in QApplication.screens())
        return visible

    def place_on_primary_screen(self, size) -> None:
        """The fallback when there is no usable saved place. Moves as well as
        resizes: by the time `restore_geometry_from_settings` says no,
        `restoreGeometry` may already have put the window on a monitor that is
        gone, and a resize alone leaves it there. Centred on the primary
        screen's available area; a window larger than that area is pinned to
        its top-left so the title bar stays reachable."""
        self.resize(*size)
        area = QApplication.primaryScreen().availableGeometry()
        frame = self.frameGeometry()
        x = max(area.left(), area.center().x() - frame.width() // 2)
        y = max(area.top(), area.center().y() - frame.height() // 2)
        self.move(x, y)

    def _confirm_quit_with_jobs(self, count: int) -> bool:
        """True to quit and cancel. Separate so a test can answer it."""
        plural = "job" if count == 1 else "jobs"
        return QMessageBox.question(
            self, "Background stacking",
            f"{count} stacking {plural} still running. Quit anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _cancel_jobs_for_quit(self) -> bool:
        """Ask (if anything is still queued/running), then cancel, then wait
        for real. False means the user chose to keep working.

        The wait must run whenever `running()` names a job — NOT only when
        something is still "queued"/"running". `JobQueue.cancel` marks a job
        "cancelled" and sends SIGTERM immediately, but its reader thread stays
        alive until the child's stdout actually closes; `JobsIndicator` shows
        exactly this window as "stopping…", and `running()` keeps naming the
        job throughout it. Gating the wait on the queued/running predicate
        skipped it on the single likeliest route to the hazard it exists for:
        Cancel from the indicator, then Quit — nothing left queued or running,
        but the reader thread is still alive and about to emit.

        The wait itself is not cosmetic: `JobQueue.wait_for_shutdown` joins
        the live reader thread(s) before this method returns, so `closeEvent`
        cannot go on to destroy the JobQueue while one of them might still
        deliver its exit signal to it — that lands on a torn-down C++ object
        and segfaults, not a Python exception, so nothing downstream could
        catch it.
        """
        outstanding = [j for j in self._job_queue.jobs()
                       if j.state in ("queued", "running")]
        if outstanding:
            if not self._confirm_quit_with_jobs(len(outstanding)):
                return False
            self._job_queue.cancel_all()
        if self._job_queue.running() is not None:
            self._job_queue.wait_for_shutdown()
        return True

    # --- dirty-state tracking + window title ---
    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_title()

    def _update_title(self) -> None:
        name = (os.path.splitext(os.path.basename(self._project_path))[0]
                if self._project_path else (self._source_label or None))
        # app_title() carries the version and the beta marker. The splash is
        # gone in two seconds; this is what keeps "beta" in front of the user
        # for the rest of the session.
        if name is None:
            self.setWindowTitle(app_title())
        else:
            self.setWindowTitle(f"{app_title()} — {name}{' •' if self._dirty else ''}")

    def _confirm_save_if_dirty(self) -> bool:
        """Guard for actions that discard the current project (open/close). Returns
        True when it's safe to proceed. If dirty, offers Save / Discard / Cancel.

        A pending PREVIEW is asked about first, and separately, because `_dirty`
        cannot see one: it tracks commits, and a preview has not been committed.
        That was the last silent-loss hole left by the step-commit branch —
        navigation guarded a pending change, but opening another image or
        quitting took it without a word. It is the same question in both cases,
        so it is deliberately the same dialog, `_ask_pending`.

        Order matters: pending first. Saving would write a bundle that does not
        contain the preview, so asking "save?" before "what about the change you
        have not applied?" invites someone to save and still lose it.
        """
        # A prompt is a nested event loop: an open already in flight can land
        # inside it, and the answer then belongs to a picture that is gone —
        # "Save" wrote the NEW one and quit went ahead (review 2026-10-08).
        gen = self._project_gen
        if self.project is not None and self._has_pending():
            answer = self._ask_pending(self._stages[self._stage].label)
            if self._replaced_while_asking(gen):
                return False
            if answer == "cancel":
                return False
            if answer == "apply":
                self._apply_current_step()
                if self._busy:
                    # A compute stage dispatched its commit off the UI thread.
                    # Navigation defers and lands later (`_deferred_nav`); there
                    # is no equivalent for replacing the workspace, and pushing
                    # on would delete the snapshot files the worker is still
                    # reading — the race `_save_and_wait` documents. Stop, say
                    # so, and let them repeat the action when it lands.
                    self._show_output(
                        "Applying — try again once it finishes.")
                    return False
        # Apply above can raise a question of its own (the truncation confirm):
        # an open landing inside it is caught here, not waved through.
        if self._replaced_while_asking(gen):
            return False
        if not self._dirty or self.project is None:
            return True
        resp = QMessageBox.question(
            self, f"{APP_NAME} — Unsaved Changes",
            "This project has unsaved edits. Save before continuing?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if self._replaced_while_asking(gen):
            return False
        if resp == QMessageBox.StandardButton.Save:
            # Not re-checked after: a replacement during the save itself is
            # _save_and_wait's to report (it counts only a save that finished).
            return self._save_and_wait()
        return resp == QMessageBox.StandardButton.Discard

    def _replaced_while_asking(self, gen: int) -> bool:
        """True, and said, when the workspace changed under a question about it."""
        if self._project_gen == gen:
            return False
        self._show_warning("Not saved, and nothing was closed: another picture opened "
                           "while you were deciding.")
        return True

    def _save_and_wait(self) -> bool:
        """Save, and do not return until the write has actually finished.

        Every caller of the guard above goes on to REPLACE the workspace, and
        `open_image` -> `_clear_cache()` deletes the snapshot files the save
        worker is still reading — so returning while the save is in flight
        races a half-written bundle.

        The old code read `not self._dirty` immediately after `_save_project()`.
        That is only true when saves run inline, i.e. under the tests'
        `_async_enabled = False`. In the shipped app `_run_busy` queues the work
        and `_dirty` clears later in `on_result`, so the guard read True-dirty
        and reported "cancelled" every time: choosing **Save** at the prompt
        quietly abandoned the Open / Close / quit you were doing. Found by
        review 2026-09-01; it had shipped that way.

        Waiting in a nested event loop rather than blocking, because the busy
        panel this puts on screen needs an event loop to paint or it is frozen,
        not visible.

        Answers whether THIS save finished, not `not self._dirty`: an open
        landing inside the loop replaces the workspace, drops the save and
        clears `_dirty` — and quit then went ahead with no bundle written
        (review 2026-10-08).
        """
        done_before = self._saves_done
        others = set(self._running)
        self._save_project()          # may go to Save As, which the user can cancel
        # Wait for the SAVE, not for every job: a star split still running
        # would otherwise hold quit -> Save for the length of the split.
        mine = self._running - others
        if self._async_enabled and mine:
            loop = QEventLoop()
            poll = QTimer(self)
            poll.setInterval(50)
            poll.timeout.connect(
                lambda: loop.quit() if not (mine & self._running) else None)
            poll.start()
            loop.exec()
            poll.stop()
        return self._saves_done > done_before   # False if cancelled, failed or dropped

    def _build_menu(self) -> None:
        project_menu = self.menuBar().addMenu("Project")
        self._open_project_menu_act = project_menu.addAction(
            "Open Project…", lambda: self._open_project())
        self._save_project_menu_act = project_menu.addAction(
            "Save Project", self._save_project)
        self._save_project_as_act = project_menu.addAction(
            "Save Project As…", self._save_project_as)
        self._recent_menu = project_menu.addMenu("Recent Projects")
        self._recent_menu.aboutToShow.connect(self._populate_recent_menu)
        project_menu.addSeparator()
        self._close_project_act = project_menu.addAction(
            "Close Project", self._close_project)   # back to the welcome screen
        self._provenance_act = project_menu.addAction(
            "Provenance report…", self._show_provenance)   # readable record of the edit pipeline
        # Not on the toolbar (owner, 2026-10-13: it is full). Here so it is
        # reachable from Export too; the Enhancements panel has a button.
        self._save_preset_act = project_menu.addAction("Save as Preset…", self._save_preset)
        self._save_preset_act.setEnabled(False)   # gated in _sync_preset_action
        self._save_preset_act.setToolTip(_PRESET_TIP_OFF)

        view_menu = self.menuBar().addMenu("View")
        self._activity_act = view_menu.addAction("Activity")
        self._activity_act.setCheckable(True)
        self._activity_act.setChecked(True)
        self._activity_act.toggled.connect(self.activity.setVisible)

        help_menu = self.menuBar().addMenu("Help")
        self._help_act = help_menu.addAction("Help…", self._show_help)
        self._about_act = help_menu.addAction(f"About {APP_NAME}…", self._show_about)
        help_menu.addSeparator()
        self._report_act = help_menu.addAction("Report a problem…", self._report_problem)

    def _populate_recent_menu(self) -> None:
        self._recent_menu.clear()
        recent = self.settings.recent_projects
        if not recent:
            act = self._recent_menu.addAction("(no recent projects)")
            act.setEnabled(False)
            return
        for path in recent:
            self._recent_menu.addAction(os.path.basename(path), lambda p=path: self._open_project(p))

    def _show_help(self) -> None:
        self._open_help("getting-started")

    def _open_help(self, topic_id: str | None = None) -> HelpDialog:
        """ONE help window, reused: raised if it is already open, opened at
        `topic_id`, and it keeps the size and place it was last left at. While
        it is open it follows the step (_update_explainer)."""
        dlg = self._help_dlg
        if dlg is None or not shiboken6.isValid(dlg):
            dlg = HelpDialog(self)
            dlg.setModal(False)
            # A TOOL window, like Plate Solve: it stays above Nocturne (only
            # Nocturne, never other apps), so touching a slider while reading
            # no longer sends it behind the main window (Andreas, 2026-10-05).
            dlg.setWindowFlag(Qt.WindowType.Tool, True)
            if self.settings.help_window_geometry:
                dlg.restoreGeometry(QByteArray.fromHex(
                    self.settings.help_window_geometry.encode()))
            dlg.finished.connect(lambda _r: self._remember_help_geometry())
            self._help_dlg = dlg
        if topic_id:
            dlg.show_topic(topic_id)
        self._help_following = topic_id       # see _update_explainer
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def _toggle_help_window(self) -> None:
        """"How this works" opens the help and, pressed again, closes it — the
        window stays until the user chooses to close it (his ask, 2026-10-05)."""
        dlg = self._help_dlg
        if dlg is not None and shiboken6.isValid(dlg) and dlg.isVisible():
            dlg.reject()                  # finished() saves its size and place
        else:
            self._open_help(self._current_topic_id)

    def _remember_help_geometry(self) -> None:
        dlg = self._help_dlg
        if dlg is None or not shiboken6.isValid(dlg):
            return
        self.remember_help_geometry(dlg)

    def help_geometry(self) -> str:
        """Where the help window is, or was last left — shared with the tool
        windows' own help windows (help_link.HelpLink), so every one opens
        there. An open one is frozen behind a tool window's modality, so the
        tool's help lands exactly over it rather than beside it."""
        dlg = self._help_dlg
        if dlg is not None and shiboken6.isValid(dlg) and dlg.isVisible():
            return bytes(dlg.saveGeometry().toHex()).decode()
        return self.settings.help_window_geometry

    def remember_help_geometry(self, dlg) -> None:
        self.settings.help_window_geometry = bytes(dlg.saveGeometry().toHex()).decode()
        save_settings(self.settings, self._settings_path)

    def _update_explainer(self) -> None:
        """Track the step's help topic: the title-line link, and the help window
        if it is open — it follows the step, so it can sit beside the main window
        (or on a second screen) and always show what you are looking at."""
        tid = help_content.stage_topic_id(self.current_stage_id()) if self.project else None
        self._current_topic_id = tid
        self._sync_help_link()
        # Follow only while it still shows the step we put there: someone who
        # browsed to another topic (or opened Help from the menu) is reading
        # that, and Next must not pull them away from it (review 2026-10-05).
        dlg = self._help_dlg
        if (tid and dlg is not None and shiboken6.isValid(dlg) and dlg.isVisible()
                and dlg.current_topic() == self._help_following):
            dlg.show_topic(tid)
            self._help_following = tid

    def _sync_help_link(self) -> None:
        # The app's interactive ACCENT, no underline — a raw rich-text link
        # draws in the palette's default blue, underlined, which is what this
        # showed until 2026-09-25. ↗ says it opens a window.
        style = f'style="color:{ACCENT}; text-decoration:none"'
        self._help_header.setText(f'<a href="#" {style}>How this works ↗</a>')
        self._help_header.setToolTip("Open or close the help for this step, in its own window")
        self._help_header.setVisible(self._current_topic_id is not None)

    def _show_output(self, text: str) -> None:
        """Routine results & progress → the copyable Output box."""
        self.output_panel.show_line(text)

    def _warn_if_uncovered(self, stage_id: str) -> None:
        """Say so before background extraction runs over black wedges.

        Reported on a real uncropped mosaic: the result is unusable, and
        nothing told the user why. GraXpert fits its gradient model over the
        WHOLE frame and cannot know a black corner is not sky. The pipeline
        deliberately allows cropping late — Trim exists for exactly that — so a
        user can reach this step with an uncropped frame quite reasonably.
        """
        if stage_id != "background" or self.project is None:
            return
        from ..core.crop import uncovered_fraction
        share = uncovered_fraction(self.project.current())
        if share <= 0.02:
            return
        self._show_warning(
            f"{share:.0%} of this frame is empty — the ragged edges of a mosaic "
            f"or a rotated stack. Background extraction fits its model over the "
            f"whole picture, including those, so it will give a poor result. "
            f"Crop first, then come back to this step.")

    def _show_warning(self, text: str) -> None:
        """Blocking guidance / errors → prominent right-pane label near the buttons.
        Also copied into the activity history, so it survives the status slot
        clearing (Andreas, 2026-09-25). Drops any earlier tool error's details
        row: that log belongs to the error, not to this message."""
        self._warning.setStyleSheet("color: #ff6b6b;")
        self._warning.setText(text)
        self.activity.add("warn", text)
        if self._center_stack.currentWidget() is self._welcome:
            self._welcome.show_warning(text)    # the right column is hidden there
        self._diag_pending = False
        self._sync_status_slot()

    def _show_notice(self, text: str) -> None:
        """Same prominent slot as a warning, amber rather than red: something the
        user must NOTICE but which is not an error.

        The two need separating because the only prominent channel was red, and
        red on a consequence of the user's own deliberate action reads as "you
        broke something". That is the cry-wolf failure again — the label people
        learn to ignore is the one that cries at normal behaviour. The other two
        channels do not fit either: the log is a record you scroll back through,
        and the output area is easy to miss at the moment the thing happens."""
        self._warning.setStyleSheet(f"color: {WARNING};")
        self._warning.setText(text)
        self.activity.add("notice", text)
        self._diag_pending = False
        self._sync_status_slot()

    def _clear_warning(self) -> None:
        self._warning.setText("")
        self._welcome.clear_warning()
        self._diag_pending = False
        self._sync_status_slot()

    def _sync_status_slot(self) -> None:
        """One occupant at a time in the fixed status slot, busy > warning >
        peek (spec §4.2), and an empty line takes no row. STATUS_SLOT_H is
        measured for the fullest of these; letting two share the slot (the
        details row left up under a running op) overflowed it — Cancel was
        drawn 14 px tall against a 32 px hint."""
        busy = getattr(self, "_busy_shown", False)
        warn = not busy and bool(self._warning.text())
        self._busy_label.setVisible(busy)
        self._busy_ring.setVisible(busy)
        self._warning.setVisible(warn)
        self._show_details_btn.setVisible(not busy and self._diag_pending)
        self._copy_log_btn.setVisible(not busy and self._diag_pending)
        self._peek_label.setVisible(not busy and not warn and bool(self._peek_label.text()))

    def _report_tool_error(self, prefix: str, exc) -> None:
        """Surface a `ToolError` as a concise warning plus an expandable
        diagnostic (command + output + elapsed) with a Copy-log affordance.
        A streaming tool's stderr is folded into stdout and arrives empty, so
        the tail of stdout is what says why it failed."""
        command = " ".join(str(part) for part in exc.command)
        tail = "\n".join((getattr(exc, "stdout", "") or "").strip().splitlines()[-_OUTPUT_TAIL:])
        self._last_diagnostic = (
            f"Command: {command}\n"
            f"Elapsed: {exc.elapsed:.1f}s\n"
            f"stderr:\n{exc.stderr}"
            + (f"\noutput (last lines):\n{tail}" if tail else "")
        )
        sessionlog.write(f"ERROR {prefix}\n{self._last_diagnostic}")
        self._show_warning(prefix)          # clears any older error's pending row
        self._diag_pending = True
        self._show_details_btn.setText("Show details")
        self._sync_status_slot()            # now with this error's details row

    def _last_diagnostic_text(self) -> str:
        return self._last_diagnostic

    def _toggle_diagnostic_details(self) -> None:
        """Details open in the activity box's large view: expanding them in the
        right column would take back the space the fixed zones exist to keep."""
        self.activity.open_large(extra=self._last_diagnostic)

    def _copy_diagnostic_to_clipboard(self) -> None:
        QApplication.clipboard().setText(self._last_diagnostic)

    def _report_context(self) -> dict:
        """What a problem report needs that the reporter should not have to know.

        SCREEN IS THE REASON THIS EXISTS. Users reported GUI sizing problems on
        Reddit in September 2026 saying only "a MacBook Pro", which is four
        panel sizes across several scaling settings. The physical panel is
        irrelevant; the LOGICAL size is what decides whether a toolbar fits, and
        nobody knows theirs. Measured in TODO.md: at 1280x800 the toolbar wanted
        2566px and had 1280.

        The window size is separate from the screen on purpose — a maximised
        window on a large display and a small window on the same display are
        different reports, and only one of them is our problem.
        """
        import platform
        scr = self.screen() or QApplication.primaryScreen()
        screen = ""
        if scr is not None:
            g = scr.geometry()
            ratio = scr.devicePixelRatio()
            screen = f"{g.width()} x {g.height()} at {ratio:g}x"
            n = len(QApplication.screens())
            if n > 1:
                screen += f" ({n} displays)"
        return {
            "app_version": __version__,
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "screen": screen,
            "window_size": f"{self.width()} x {self.height()}",
            # Capped. _last_diagnostic is a command plus its stderr, and a
            # StarNet or ASTAP traceback runs past Apache's 8190-byte request
            # line — the reporter would get a 414 instead of a form. The tail
            # is kept rather than the head: the error is at the end.
            "log": (self._last_diagnostic or "")[-2000:],
        }

    def _report_problem(self) -> None:
        """Report a problem, in a dialog, with the diagnostics already filled in.

        NOTHING IS SENT UNTIL SEND IS PRESSED. That property is the same one
        the browser handoff had, and it is stronger here: the person sees every
        value in a form they can edit, INCLUDING the whole diagnostic log in a
        scrollable pane, which a URL-capped textarea could never show them.
        They can untick it. An app that quietly posted a diagnostic bundle
        would be a different product from the one the privacy page describes,
        and this is not that.

        The handoff moved to _report_problem_in_a_browser and is now the
        fallback for a send that cannot get out. It was replaced because a URL
        is a hard ceiling and Andreas needs the log: *"i dont want to have to
        mail a user back and ask for information ... there is simply not enough
        time for that"* (2026-09-22).

        site/support.html is untouched and still serves web-initiated reports,
        which carry no log — a visitor cannot be asked to find a file on their
        own disk.
        """
        from .report_dialog import ReportDialog
        dlg = ReportDialog(self.settings, self._report_context(), parent=self)
        # Parented dialogs live as long as the window unless told otherwise,
        # and this one holds the whole log — up to both sessions' worth of text
        # in a QPlainTextEdit. Two open/close cycles left two of them alive.
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.exec()

    def _report_problem_in_a_browser(self) -> None:
        """The old handoff, kept as the FALLBACK when a send cannot get out.

        No longer the default: it carries the diagnostics in a URL, and a URL
        is a hard ceiling — the whole point of the in-app dialog is to send a
        log that does not fit in one. But a machine that cannot reach the
        server can still reach a browser later, and losing what somebody typed
        is worse than either.
        """
        from urllib.parse import urlencode

        from PySide6.QtGui import QDesktopServices
        ctx = {k: v for k, v in self._report_context().items() if v}
        # A FRAGMENT, not a query string. This is the difference between the
        # claim above being true and being a lie: a browser never transmits
        # what follows '#', while '?log=...' is written into the server's
        # access log — with the requester's IP — the moment the page opens,
        # BEFORE the reporter has read a word of it, let alone deleted the
        # parts carrying their file paths and user name. Only /ping.php is
        # excluded from logging (see the telemetry notes), so support.html
        # would have been recorded in full.
        url = f"{SUPPORT_URL}#{urlencode(ctx)}" if ctx else SUPPORT_URL
        QDesktopServices.openUrl(QUrl(url))

    def _make_about_dialog(self) -> AboutDialog:
        return AboutDialog(self)

    def _show_about(self) -> None:
        self._make_about_dialog().exec()

    # --- usage counting (opt-in; see core/telemetry.py) ---
    def _telemetry_first_run(self) -> None:
        """Ask once, then act on the answer. Nothing is sent before an answer."""
        if self.settings.telemetry == telemetry_mod.UNSET:
            from .telemetry_consent import TelemetryConsentDialog
            import json
            sample = json.dumps(telemetry_mod.build_payload(
                "daily", __version__, "7f3a2c91e04b4d8fa1c65e77b0d9a3f2"[:8] + "…"))
            dlg = TelemetryConsentDialog(sample, parent=self)
            answered = dlg.exec()
            self.settings.telemetry = telemetry_mod.ON if answered else telemetry_mod.OFF
            save_settings(self.settings, self._settings_path)
            self.log_panel.append_info(
                "Usage counting is on — thank you. Turn it off any time in Settings."
                if answered else
                "Usage counting stays off. Nothing is sent.")
        self._telemetry_ping()

    def _telemetry_ping(self) -> None:
        """One first-run event ever, one daily event per calendar day.

        Off the UI thread, fire-and-forget: nothing here may block a launch, and
        a failure is never surfaced — see telemetry.send.
        """
        if self.settings.telemetry != telemetry_mod.ON:
            return
        today = datetime.date.today()
        payloads = []
        if not self.settings.telemetry_first_run_sent:
            payloads.append(telemetry_mod.build_payload("first-run", __version__))
            self.settings.telemetry_first_run_sent = True
        if telemetry_mod.should_send_daily(self.settings.telemetry_last_ping, today):
            new_id, month = telemetry_mod.rotate_id(
                self.settings.telemetry_id, self.settings.telemetry_id_month, today)
            self.settings.telemetry_id = new_id
            self.settings.telemetry_id_month = month
            self.settings.telemetry_last_ping = today.isoformat()
            payloads.append(telemetry_mod.build_payload("daily", __version__, new_id))
        if not payloads:
            return
        # Recorded as sent BEFORE the attempt, on purpose: a day that failed to
        # reach the server must not be retried on the next launch, or a week
        # offline becomes a burst of pings that maps out when someone was away.
        save_settings(self.settings, self._settings_path)
        for payload in payloads:
            run_async(self._pool, lambda p=payload: telemetry_mod.send(p), lambda _ok: None)

    def _on_update_check(self, latest, when: str = "startup") -> None:
        """Worker result (UI thread): remember it for Settings ▸ General, and
        announce a newer release once (`_announce_release`). Never raises —
        `latest` is None on any check failure."""
        if when == "startup" and self._update_result[1] == "now":
            return      # a slower startup answer must not overwrite a fresher Check now
        self._update_result = (latest or "failed", when)
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None and shiboken6.isValid(dlg):
            dlg.set_update_result(self._update_result)
        if latest and is_newer(latest, __version__):
            self._announce_release(latest)

    def _announce_release(self, latest: str) -> None:
        """Once per release, quietly (Andreas, 2026-09-26): an amber activity
        line, and a line on the welcome screen if that is where they are. No
        pop-up — the check lands seconds after launch, mid-click, and a dialog
        repeated every launch teaches people to dismiss it unread. Settings ▸
        General keeps saying it until they update; this only ever says it once."""
        # Compared WITHOUT the v: GitHub's tag_name is echoed verbatim, and
        # "v0.41.0" then "0.41.0" is one release, not two announcements.
        if latest.lstrip("vV") == self.settings.update_notified_version.lstrip("vV"):
            return
        v = latest.lstrip("vV")
        self.activity.add("notice", f"Nocturne {v} is available — "
                                    f"Settings ▸ General has the download link.")
        self._welcome.set_update_note(
            f'Nocturne {v} is available — <a href="{DOWNLOAD_URL}" '
            f'style="color:{ACCENT}; text-decoration:none">Download&nbsp;↗</a>')
        self.settings.update_notified_version = latest
        save_settings(self.settings, self._settings_path)

    # --- recipes / batch ---
    def _save_recipe(self) -> None:
        if self.project is None:
            return
        uncaptured = uncaptured_step_names(self.project.entries())
        if uncaptured:
            resp = QMessageBox.warning(
                self, f"{APP_NAME} — Save Recipe",
                "This recipe can't include: " + ", ".join(uncaptured) + ".\n"
                "Those steps will be left out. Save the rest anyway?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if resp != QMessageBox.StandardButton.Save:
                return
        path, _ = file_dialogs.save_file(self, "Save Recipe", start_dir(self.settings.base_dir), "Recipe (*.json)")
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        save_recipe(recipe_from_entries(self.project.entries()), path)
        self._show_output(f"Saved recipe: {os.path.basename(path)}")

    def _sync_preset_action(self) -> None:
        """From Enhancements on AND stretched: a preset is "my look", which a
        linear picture does not have, and navigation alone is not state (Trim).
        Busy is the `_busy_lock` group's, so a refresh mid-job cannot strand it."""
        ok = (self.project is not None
              and self.current_stage_id() in ("enhancements", "export")
              and not self.project.is_linear_at(self.project.position))
        # A stretched TIFF or an Upscale result can be at Enhancements with no
        # step of its own: the dialog could only say "Nothing to save yet".
        # A walk over a handful of (name, option) pairs; no need to cache it.
        empty = ok and not recipe_from_entries(self.project.entries(), scope="preset").steps
        # The REAL reason when off: at the right step an unstretched picture
        # is told to stretch, not sent back to Enhancements (review 2026-10-14).
        linear = (not ok and self.project is not None
                  and self.current_stage_id() in ("enhancements", "export"))
        tip = (_PRESET_TIP_EMPTY if empty else _PRESET_TIP_ON if ok
               else _PRESET_TIP_LINEAR if linear else _PRESET_TIP_OFF)
        # The menu item and the Export button: one gate, one tooltip.
        for target in (self._save_preset_act, getattr(self._panel, "save_preset_btn", None)):
            if target is not None:
                target.setEnabled(ok and not empty)
                target.setToolTip(tip)

    def _save_preset(self) -> None:
        if self.project is None or self._busy or not self._save_preset_act.isEnabled():
            return
        from ..core.filter_type import detect_data_type
        from ..recipe import step_display_name
        from ..user_presets import preview_jpeg, steps_for_preset
        from .save_preset_dialog import SavePresetDialog
        steps, left_out = steps_for_preset(self.project.entries())
        meta = self.project.meta_at(self.project.position)
        target = str(meta.get("target") or meta.get("target_solved") or "").strip()
        preview = preview_jpeg(self.project.current(), linked=self._view_linked)
        dlg = SavePresetDialog(
            preview, target, [step_display_name(s["stage"], s["option"]) for s in steps],
            left_out, existing=lambda n: self._presets.find(n) is not None, parent=self)
        # A failed save brings the same dialog back, name and all.
        while dlg.exec():
            try:
                p = self._presets.save(dlg.chosen_name(), steps, preview, target=target,
                                       data_type=detect_data_type(meta), left_out=left_out)
            except (OSError, PresetError, ValueError) as exc:
                msg = f"Couldn't save the preset: {exc}"
                self._show_warning(msg)
                dlg.show_error(msg)
                continue
            self._show_output(f"Saved preset {p.name} — {p.step_count} steps.")
            self._resolve_held_preset()      # it may have replaced the held one
            return

    def _open_batch(self) -> None:
        BatchDialog(self.settings, self).exec()

    def _open_stack(self) -> None:
        # No try/except ImportError here any more: `job_queue` (imported at
        # module level, above) already pulls in astroalign/sep to build this
        # module at all, so that guard could never be reached — an
        # environment missing either hard dep now fails at app launch, not
        # here. Both are hard deps in pyproject.toml.
        from .stack_dialog import StackDialog
        dlg = StackDialog(self.settings, self,
                          on_settings_changed=self._save_settings,
                          on_background=self._start_background_stack,
                          queue_busy=self._job_queue.busy,
                          # dlg, not a captured path: _rename_to_true_count
                          # can rewrite the name AFTER the user's own
                          # choice, right before on_master fires, and reading
                          # it here (closure, called only once dlg exists)
                          # always sees that final value.
                          on_master=lambda img: self._on_foreground_master(
                              img, "stacked master", dlg.output_path()))
        dlg.exec()

    def _open_combine(self) -> None:
        # Deliberately NOT routed through _on_foreground_master: Combine
        # writes no file anywhere — combine_dialog.py hands over an
        # in-memory AstroImage and that is the ONLY delivery. Logging
        # "not opened" instead of opening it would destroy the result with
        # no way to recover it. The open-work rule is for background/
        # foreground STACKS, which always write a master to disk first; it
        # was scope creep to extend it to a dialog with nothing to point at.
        from .combine_dialog import CombineDialog
        CombineDialog(self.settings, self, on_master=self._open_combined).exec()

    def _open_combined(self, img) -> bool:
        """False when the user kept their unsaved picture: the dialog then stays
        open and says so, and one press of Combine makes the result again —
        it held nowhere else, so closing on a "Cancel" would destroy it."""
        if not self._confirm_save_if_dirty():
            return False
        self._open_in_background(img, COMBINED_SOURCE_LABEL,
                                 busy_label="Opening the combined image…",
                                 fail_label="Could not open the combined image",
                                 cancellable=False)
        return True

    def _open_haoiii(self) -> None:
        from .haoiii_dialog import HaOIIIDialog
        dlg = HaOIIIDialog(self.settings, self,
                           on_master=lambda img: self._on_foreground_master(
                               img, "Ha/OIII master", dlg.output_edit.text().strip()),
                           on_settings_changed=self._save_settings)
        dlg.exec()

    def _start_background_stack(self, options, label: str) -> None:
        self._job_queue.enqueue(StackJob(label, options))
        self.log_panel.append_info(f"Stacking {label} — sent to the background")

    # --- background jobs: progress into the log, never onto the canvas ---
    def _on_job_progress(self, job, pct: int, phase: str) -> None:
        """Keyed on (job, phase), not just job: `job.py`'s `done` is percent
        WITHIN the current phase and restarts at 0 on every phase change
        (`stacker.step_label` — combining starts a fresh "Step 2 of 2" after
        aligning reaches 100). Keying on the job alone left `last` stuck at
        100 forever after the first phase, so every later tick failed
        `pct < last + _JOB_LOG_EVERY` and the whole rest of an hour-long
        stack logged nothing until the finish line."""
        key = (id(job), phase)
        last = self._job_logged_at.get(key)
        if last is not None and pct < last + self._JOB_LOG_EVERY:
            return
        self._job_logged_at[key] = pct - (pct % self._JOB_LOG_EVERY)
        self.log_panel.append_info(f"Stacking {job.label} — {phase} ({pct}%)"
                                   if phase else f"Stacking {job.label} — {pct}%")

    def _on_job_finished(self, job, event: dict) -> None:
        """Logged, never opened. A background stack landing on the canvas would
        replace whatever the user had started editing while it ran."""
        mins = int(float(event.get("seconds", 0)) // 60)
        # `seconds` is integration_seconds — total EXPOSURE across the kept
        # frames, not how long the background job itself took to run.
        # stack_dialog's own foreground report calls the same field "minutes
        # of light" (_stack_report) — matching that wording here stops the
        # same number reading as two different things depending on which
        # mode produced it.
        self.log_panel.append_result(
            f"Stacked {job.label} — {event.get('frames', 0)} frames, "
            f"{mins} min of light → {event.get('output', '')}")

    def _on_job_failed(self, job, message: str) -> None:
        self.activity.add("warn", f"Stacking {job.label} failed — {message}")

    def _open_finished_master(self, path: str) -> None:
        """Only ever from a click on the indicator — a finished stack never
        opens itself. `path` came from a child process: check it exists."""
        if not path or not os.path.isfile(path):
            self._show_warning(f"That stack is no longer at {path or 'its saved location'}.")
            return
        if self._busy:
            # The one open door the busy lock does not cover: refused like a
            # Finder open, not started alongside the work already running.
            self._show_warning(f"Finish or cancel what Nocturne is doing, then open "
                               f"{os.path.basename(path)} again.")
            return
        self.open_any(path)          # runs _confirm_save_if_dirty

    def _on_foreground_master(self, img, label: str, path: str) -> None:
        """A finished stack never replaces work you have open — but this is
        ONLY safe because Stack and Ha/OIII always write their master to
        `path` FIRST; "not opened" here still means "on disk, findable".

        `path` is required, not optional: this function must never be the
        one place a result that exists NOWHERE ELSE gets discarded. Combine
        holds its result only in memory (no output_edit, no save_fits
        anywhere in combine_dialog.py) and is deliberately NOT routed
        through here — see _open_combine — because logging "not opened"
        for a Combine result would destroy it with nothing to recover.
        A caller with no real path to give must call open_image directly,
        not invent one; that is the loud failure this raises for.

        Nothing open → it opens, as it always has. Something open → it is
        logged (with the path, so the file is still findable) like a
        background job, so the two modes differ in exactly one thing:
        whether the window blocked you while it ran.
        """
        if not path:
            raise ValueError(
                "_on_foreground_master requires a real file path: it is only "
                "safe for a result that ALSO exists on disk. A result that "
                "exists only in memory must not be routed through here — "
                "call open_image directly instead (see _open_combine).")
        if self.project is None:
            # The path in the failure: the master is safe on disk, and a
            # message without it would leave the user hunting for it.
            self._open_in_background(img, label, busy_label=f"Opening the {label}…",
                                     fail_label=f"Could not open the {label} (saved at "
                                                f"{path})",
                                     cancellable=False)
            return
        self.log_panel.append_info(
            f"Stacked {label} — not opened, you have an image open → {path}")

    def _open_star_spikes(self) -> None:
        if self.project is None:
            return
        if self.project.current().is_linear:
            self._show_warning("Stretch the image first — Star Spikes works on the "
                                 "stretched image.")
            return
        from .star_spikes_dialog import StarSpikesDialog
        dlg = StarSpikesDialog(self.project.current(), parent=self,
                               on_apply=self._apply_star_spikes,
                               is_async=lambda: self._async_enabled)
        dlg.exec()
        dlg.deleteLater()      # parented, it outlived exec() holding the frame and its render

    def _apply_star_spikes(self, result, params=None) -> None:
        if self.project is None or self._busy:
            return
        # `params or ""` keeps the old single-argument call working (a test
        # drives this directly), while a real apply records all six sliders.
        self.project.run_step(_PrecomputedStep("Star Spikes", result), params or "")
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "Star Spikes", self._step_log_label("star_spikes", params, None), None))
        self._clear_warning()
        self._refresh()

    def _open_starless_levels(self) -> None:
        """Open the dialog at once and let it split inside itself, with the ring.

        The split is the reason this is a tool rather than a one-tap enhancement,
        and the reason it is slower to open than any other: on the full frame the
        star cores clip first and always, which would pin the white point and
        defeat the whole operation.

        It used to split in the right column first and open the dialog only
        afterwards, re-splitting on every open (2.9–38 s each time). Now it
        reads the ONE shared split store first — a split Star Reduction,
        Saturation, Narrowband or Colour Balance already made of these pixels is
        used as it is — and publishes the split it makes for them in turn.

        Never through `_run_busy`. Opened from a `_run_busy` callback, `.exec()`
        blocked while `_busy` was still True (it is cleared in a finally only
        AFTER the callback returns), so `_apply_starless_levels`'s own guard
        swallowed OK: no step, no undo, no error. The old flow survived that by
        deferring the open with `QTimer.singleShot(0, …)`; this one keeps
        `_busy` False for the dialog's whole life because the split is the
        dialog's own `run_async`. Nothing modal may ever be opened from inside a
        `_run_busy` callback.
        """
        if self.project is None or self._busy:
            return
        if self.project.current().is_linear:
            self._show_warning("Stretch the image first — Starless Levels works "
                                "on the stretched image.")
            return
        from .starless_levels_dialog import StarlessLevelsDialog
        base = self.project.current()
        hit = self._cached_layers(base)
        starless, stars, tag = hit if hit else (None, None, "")
        # Stashed rather than passed in: the dialog has no business knowing
        # about engines, but the log line this tool writes is the only place a
        # user can learn which separation they got. A cached split carries the
        # tag of the tool that made it, so that is still the honest answer —
        # and an untagged one names no engine rather than guessing one.
        self._starless_levels_path = tag

        def on_split(sl, st, tag=""):
            self._remember_split(base, sl, st, tag)
            self._starless_levels_path = tag

        dlg = StarlessLevelsDialog(starless, stars, parent=self,
                                   on_apply=self._apply_starless_levels,
                                   splitter=lambda: self._split_tagged(base),
                                   on_split=on_split)
        # Apply follows this window's switch. Set, not passed: read only when
        # OK is pressed, and a stand-in dialog need not know it.
        dlg._is_async = lambda: self._async_enabled
        dlg.exec()
        dlg.deleteLater()      # a parented dialog outlives exec(); each held two full layers

    def _apply_starless_levels(self, result, values) -> None:
        if self.project is None or self._busy:
            return
        self.project.run_step(_PrecomputedStep("Starless Levels", result), values)
        self._mark_dirty()
        # No engine known, no engine named — the `_split_tag_for` rule.
        path = getattr(self, "_starless_levels_path", "")
        self.log_panel.append_entry(format_log_entry(
            "Starless Levels",
            self._step_log_label("starless_levels", values, path or None), None))
        self._clear_warning()
        self._refresh()

    def _open_narrowband(self) -> None:
        if self.project is None:
            return
        if self.project.current().is_linear:
            self._show_warning("Stretch the image first — Narrowband works on the "
                                 "stretched image.")
            return
        if not self.project.current().is_color:
            self._show_warning("Narrowband needs a colour image.")
            return
        from .narrowband_dialog import NarrowbandDialog
        # Shares the one split store, like Colour Balance: opening Narrowband on
        # an image Star Reduction or Saturation already separated should not pay
        # for the same pixels twice.
        base = self.project.current()
        starless, stars = self._cached_split(base)
        NarrowbandDialog(self.settings, base, parent=self,
                         on_apply=self._apply_narrowband,
                         starless=starless, stars=stars,
                         on_split=lambda sl, st, tag="": self._remember_split(base, sl, st, tag)).exec()

    def _apply_narrowband(self, result, params) -> None:
        if self.project is None or self._busy:
            return
        tag = self._split_tag_for(self.project.current())
        self.project.run_step(_PrecomputedStep("Narrowband", result), params)
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "Narrowband", self._step_log_label("narrowband", params, tag or None), None))
        self._clear_warning()
        self._refresh()

    def _open_color_balance(self) -> None:
        if self.project is None:
            return
        if self.project.current().is_linear:
            self._show_warning("Stretch the image first — Colour Balance works on "
                               "the stretched image.")
            return
        if not self.project.current().is_color:
            self._show_warning("Colour Balance needs a colour image.")
            return
        from . import color_balance_dialog as _cbd
        base = self.project.current()
        # Only a split the configured TOOL would make. With no tool the step
        # (presets, recipes, batch) adjusts the whole image, so the dialog must
        # too — a free split Saturation left in the cache would otherwise make
        # the hand-applied result differ from a replay of the same options.
        hit = self._cached_layers(base) if preferred_splitter(self.settings) is not None else None
        starless, stars = (hit[0], hit[1]) if hit and hit[2] != "free" else (None, None)
        _cbd.ColorBalanceDialog(self.settings, base, parent=self,
                                on_apply=self._apply_color_balance,
                                starless=starless, stars=stars,
                                on_split=lambda sl, st, tag="": self._remember_split(base, sl, st, tag)).exec()

    def _cached_layers(self, img):
        """(starless, stars, tag) already computed for these exact pixels, or None.

        ONE store, shared by every surface that needs a split of the whole
        image: Star Reduction, Saturation's nebula boost, Colour Balance and
        Narrowband. Each of those used to keep its own, and only two of the
        three were ever consulted — so Saturation could compute a split that
        Colour Balance, looking at the identical pixels, would then pay for
        again. On a drizzled frame that is 38 seconds for pixels already in
        memory.

        Upscale Crop is deliberately NOT a client: it splits a CROP of the
        image, so its pixels differ by construction and a full-frame entry
        would be wrong for it rather than merely useless.

        Keyed on _sr_sig, so any upstream change misses — a stale split is the
        same shape as a good one and would work against the wrong layers with
        nothing to show for it.
        """
        return self._splits.get(self._sr_sig(img))

    def _cached_split(self, img):
        """Just the two layers, for callers that do not care which tool ran."""
        hit = self._cached_layers(img)
        return (hit[0], hit[1]) if hit else (None, None)

    def _split_tag_for(self, img) -> str:
        """"StarNet2" (or "StarX", "free") for the history line, or "" when
        nothing split.

        The two dialog-driven tools do not run a Step, so they have no
        `last_engine` to read. They publish their tag into the shared split
        cache instead (see _remember_split) and it is read back here — still
        the value recorded where the choice was made, not a fresh lookup.

        "" is a real answer and must stay one: a dialog handed a CACHED split
        ran no separation of its own, and a tool must not report work it did
        not do. Same rule as Saturation at neb 0.00.
        """
        hit = self._cached_layers(img)
        return hit[2] if hit and len(hit) > 2 else ""

    def _remember_split(self, img, starless, stars, tag: str = "", *, sig=None) -> None:
        """Publish a split so every other surface can use it. UI thread only:
        `_splits` is shared, unlocked state.

        Bounded, because these are big: starless + stars for a 33 Mpx frame is
        about 800 MB. Two entries is still LESS than the three independent
        caches this replaces, and one entry would evict the step the user is
        standing in as soon as another surface split something else.

        `sig` instead of `img` for a callback that already holds the signature
        of the image it split, so it files the layers under THAT image, not
        whatever the base reads by the time it lands.
        """
        if sig is None:
            sig = self._sr_sig(img)
        # "" means "I do not know which tool made this", and not-knowing must
        # never overwrite knowing. Colour Balance and Narrowband republish a
        # split they were HANDED, with no tag of their own — which erased what
        # the tool that actually split had recorded, and every surface
        # downstream then read "" for a split it could name a minute earlier.
        # A real second opinion still wins; only the empty one is refused.
        previous = self._splits.get(sig)
        if not tag and previous and previous[2]:
            tag = previous[2]
        self._splits.pop(sig, None)          # re-insert so it counts as newest
        self._splits[sig] = (starless, stars, tag)
        while len(self._splits) > _SPLIT_CACHE_MAX:
            self._splits.pop(next(iter(self._splits)))

    def _apply_color_balance(self, result, opts) -> None:
        """Appends, like Trim. A finishing tool must never truncate the history
        of work done after the step it conceptually sits beside."""
        if self.project is None or self._busy:
            return
        tag = self._split_tag_for(self.project.current())
        self.project.run_step(_PrecomputedStep("Colour Balance", result), opts)
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "Colour Balance", self._step_log_label("color_balance", opts, tag or None), None))
        self._clear_warning()
        self._refresh()

    def _on_auto_progress(self, i: int, n: int, name: str) -> None:
        # Auto Enhance and a user preset share the runner and this signal.
        lead = self._auto_progress_label or f"Auto-enhancing ({self._auto_preset_name})"
        self._busy_label_text = f"{lead} — {name} ({i}/{n})…"
        if self._busy_shown:
            self._busy_label.setText(self._busy_label_text)
        self._set_progress(name, i, n)

    def _is_dualband(self) -> bool:
        if self.project is None:
            return False
        from ..core.filter_type import detect_data_type
        # Metadata only: this runs on every menu opening, and current() loads
        # the whole frame from disk on the UI thread.
        return detect_data_type(self.project.meta_at(self.project.position)) == "dualband"

    def _sync_auto_menu(self) -> None:
        """On every opening, not once: the image may have changed since."""
        ok = self._is_dualband()
        for act in self._auto_menu.actions():
            if act.data() in DUALBAND_ONLY:
                act.setEnabled(ok)
                act.setToolTip("" if ok else "For dual-band (LP filter) data")

    def _has_crop(self) -> bool:
        """True when a Crop sits in the leading geometry run — i.e. the user has
        cropped and that crop survives a jump_back to the leading geometry. Auto
        Enhance is gated on this so it always runs from (and respects) the user's
        cropped frame."""
        if self.project is None:
            return False
        for name, _ in self.project.entries():
            if name == "Crop":
                return True
            if name not in GEOMETRY_NAMES:
                break   # a non-geometry step precedes the crop -> it wouldn't be preserved
        return False

    def _auto_enhance(self, preset: str = "natural") -> None:
        if self.project is None:
            # The image opens in the background, so carry on from its arrival:
            # a fresh image has no crop, and that is what Auto Enhance says next.
            self._after_open = lambda: self._auto_enhance(preset)
            try:
                self._choose_fits()
            finally:
                self._after_open = None     # cancelled dialog: nothing to carry on from
            return
        # Crop before busy: the carry-on above arrives while the open is still
        # busy, and a freshly opened image's answer is always "crop first".
        if not self._has_crop():
            self._show_warning("Crop your image first — Auto Enhance works from your cropped frame.")
            return
        if self._busy:
            return
        if preset in DUALBAND_ONLY and not self._is_dualband():
            # Before the discard below: the menu greys this out, so reaching it
            # means the image changed under an open menu.
            self._show_warning(f"{PRESET_NAMES[preset]} is for dual-band (LP filter) data.")
            return
        entries = self.project.entries()
        kept = self._leading_kept(entries, set(GEOMETRY_NAMES))   # keep the crop (+ any rotate/flip)
        if len(entries) > kept:   # there is processing beyond geometry to discard
            resp = QMessageBox.question(
                self, "Auto Enhance",
                "This discards your current processing and re-runs Auto Enhance "
                "from your cropped image. Your crop is kept."
                + self._late_geometry_note(entries, kept) + " Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if resp != QMessageBox.StandardButton.Yes:
                return
        self.project.jump_back(kept)   # keep the user's crop/geometry, drop the processing
        base = self.project.current()
        plan = build_auto_plan(base, self.settings, include_crop=False,   # respect the user's crop
                               preset=preset)
        # Now, with the plan: settings can change during a minutes-long run,
        # and the summary must describe what was built, not what is set up later.
        left_out = stages_left_out(self.settings)
        shown = self._auto_preset_name = PRESET_NAMES[preset]
        self._auto_progress_label = None
        self._clear_warning()

        def work():
            return run_auto_plan(
                base, plan, self.settings,
                bg_runner=self._bg_runner, rc_runner=self._rc_runner,
                on_progress=lambda i, n, name: self._auto_signals.progress.emit(i, n, name),
            )

        def on_result(run) -> None:
            results = run.results
            self._record_auto_run(run, f"Auto Enhance ({shown})",
                                  origin=run_origin(AUTO_ENHANCE, shown))
            self._rebuild_panel()
            self._refresh()
            msg = f"Auto-enhanced ({shown}) \u2014 {len(results)} steps."
            left = [STEP_NAME[s] for s in left_out]
            if left:
                tools = {"Background": "GraXpert", "Deconvolution": "RC-Astro"}
                were = "was" if len(left) == 1 else "were"
                isnt = "isn't" if len(left) == 1 else "aren't"
                msg += (f" {_and_join(left)} {were} left out: "
                        f"{_and_join([tools[n] for n in left])} {isnt} set up.")
            # Color's own message (a sky-balance fallback, or its dual-band
            # step-aside) never reaches this summary otherwise.
            for note in dict.fromkeys(run.notes):
                msg += " " + note
            self._show_output(msg)
            self._warn_auto_failures(f"Auto Enhance ({shown})", run)

        self._run_busy(work, on_result, f"Auto-enhancing ({shown})\u2026", "Auto Enhance failed")

    def _record_auto_run(self, run, suffix: str, origin: dict | None = None) -> None:
        """Fold a run_auto_plan result into history, one ordinary undoable step
        each, with a log line and a session-log line per step. Shared by Auto
        Enhance and a user preset; `suffix` names which ("Auto Enhance
        (Natural)", "Preset (M 8)") in the log, and `origin` (provenance.
        run_origin) records it beside each step for the provenance report."""
        stage_of = {v: k for k, v in STEP_NAME.items()}
        resolved = run.resolved or (None,) * len(run.results)
        stages = run.stages or tuple(stage_of.get(n, "") for n, _o, _i in run.results)
        levels_at = None
        for (name, option, img), engine, res, stage in zip(run.results, run.engines,
                                                           resolved, stages):
            self.project.record_precomputed(name, option, img, origin=origin)
            label = str(self._step_log_label(stage, option, engine) or "")
            # The manual Apply's words for the same Levels: where Auto stopped,
            # a chosen black, any colour offsets (one helper, see _log_step).
            detail = self._levels_log_detail(option, res) if stage == "levels" else ""
            # Its own line per stage, naming the run: the next line (an
            # Export, a Reset) would otherwise be taken as this stage's.
            self.log_panel.append_entry(format_log_entry(name, label, None, detail=detail)
                                        + f" \u2014 {suffix}")
            # And to the file, as _log_step does for a manual apply.
            sessionlog.write(f"step  {name}" + (f" ({label})" if label else "") + detail
                             + f" \u2014 {suffix}")
            if stage == "levels":
                levels_at = (len(self.project.entries()) - 1, option, res)
        if levels_at is not None:
            # Auto's decision on the very input now recorded before the Levels
            # entry: returning to Levels reuses it instead of searching again.
            at, option, res = levels_at
            if self._leading_kept(self.project.entries(), names_before("levels")) == at:
                self._keep_levels_auto(option, res, self._base_token("levels"))
        for (name, _reason), detail in zip(run.failures, run.failure_details):
            sessionlog.write(f"ERROR {suffix}: {name} failed\n{detail}")
        if run.results:
            self._mark_dirty()

    def _warn_auto_failures(self, prefix: str, run) -> None:
        if run.failures:
            planned = len(run.results) + len(run.failures)
            failed = _and_join([n for n, _r in run.failures])
            reasons = "; ".join(r for _n, r in run.failures)
            self._show_warning(f"{prefix}: {len(run.results)} of {planned} "
                               f"steps \u2014 {failed} failed: {reasons}")

    # --- user presets: chosen in Crop, run by its Apply ---
    def _choose_preset(self, p) -> None:
        self._chosen_preset = p
        self._sync_step_controls()

    def _clear_preset(self) -> None:
        self._chosen_preset = None
        self._sync_step_controls()

    def _open_presets(self) -> None:
        if self.project is None or self._busy:
            return
        from ..core.filter_type import detect_data_type
        from .preset_browser import PresetBrowser
        held = self._chosen_preset
        dlg = PresetBrowser(
            self._presets,
            picture_type=detect_data_type(self.project.meta_at(self.project.position)),
            settings=self.settings, on_settings_changed=self._save_settings,
            current_id=held.id if held is not None else None,
            base_linear=self._preset_base_linear(), parent=self)
        dlg.exec()
        if dlg.chosen() is not None:
            self._choose_preset(dlg.chosen())
        elif dlg.deleted_current or dlg.cleared:
            self._clear_preset()
        elif held is not None:
            # Renamed, replaced or deleted in the browser: read it back.
            self._resolve_held_preset()
            self._sync_step_controls()
        dlg.deleteLater()

    def _resolve_held_preset(self) -> None:
        """The held choice, read back from the library: by id (a rename keeps
        it), else by name (Save as Preset replaced it, which makes a new id),
        else gone (deleted). Not on every sync: that runs per crop-box drag."""
        held = self._chosen_preset
        if held is None:
            return
        from ..user_presets import same_name
        every = self._presets.list()
        self._chosen_preset = (next((q for q in every if q.id == held.id), None)
                               or next((q for q in every if same_name(q.name, held.name)),
                                       None))

    def _preset_base_linear(self) -> bool:
        """Is the picture a preset would run on linear? That is the CROPPED
        base: Apply discards everything after the leading geometry first."""
        kept = self._leading_kept(self.project.entries(), set(GEOMETRY_NAMES))
        return bool(self.project.is_linear_at(kept))

    def _sync_crop_preset(self) -> None:
        """Crop's chip, Presets… and Apply's label and enabling, from the
        chosen preset. Run on every Crop re-sync (box shown, dragged, busy)."""
        panel = self._panel
        chip = getattr(panel, "preset_chip", None)
        btn = getattr(panel, "apply_btn", None)
        if chip is None or not isinstance(btn, ApplyButton):
            return
        from PySide6.QtGui import QFontMetrics, QPixmap
        from ..user_presets import saved_label
        p = self._chosen_preset
        loaded = self.project is not None
        panel.presets_btn.setEnabled(loaded and not self._busy)
        chip.setVisible(p is not None)
        box = self.image_view.crop_box_visible()
        if p is None:
            btn.set_label("Apply Crop")
            btn.setEnabled(loaded and not self._busy and box)
            return
        if self._chip_thumb[0] != p.id:
            pix = QPixmap(p.preview_path) if p.has_preview else QPixmap()
            if not pix.isNull():
                pix = pix.scaled(48, 32, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            self._chip_thumb = (p.id, pix)
        panel.preset_chip_thumb.setPixmap(self._chip_thumb[1])
        panel.preset_chip_name.setText(saved_label(p))
        panel.preset_chip_name.setToolTip(p.name)
        # Says exactly what the press will do: no real crop pending means the
        # preset alone, on the picture's current geometry.
        prefix = "Apply Crop + " if box and not self._crop_box_is_full_frame() else "Apply "
        fm = QFontMetrics(btn._fonts()[0])
        room = max(220 - fm.horizontalAdvance(prefix), fm.horizontalAdvance("M…"))
        btn.set_label(prefix + fm.elidedText(p.name, Qt.TextElideMode.ElideRight, room),
                      full=prefix + p.name)
        btn.setEnabled(loaded and not self._busy)

    def _apply_crop_and_preset(self) -> None:
        from ..core.filter_type import detect_data_type
        from ..user_presets import STRETCHED_NOTE, UNSTRETCHED_NOTE, can_apply, preset_plan
        shown = self._chosen_preset.name
        self._resolve_held_preset()          # replaced or deleted since it was chosen
        p = self._chosen_preset
        if p is None:
            self._sync_step_controls()
            self._show_warning(f"The preset {shown} no longer exists.")
            return
        # Every refusal comes before anything is touched. The browser greys
        # these out by the same rule, so reaching one means the picture changed
        # under a held choice.
        ok, note = can_apply(p, detect_data_type(self.project.meta_at(self.project.position)),
                             self._preset_base_linear())
        if not ok:
            refusals = {
                STRETCHED_NOTE: "This preset was made on an already-stretched picture, so "
                                "it can only be used on pictures that open already stretched.",
                UNSTRETCHED_NOTE: "This preset was made on an unstretched picture, so it "
                                  "can only be used on pictures that aren't stretched yet.",
            }
            self._show_warning(refusals.get(
                note, f"\u201c{p.name}\u201d is for dual-band (LP filter) data."))
            return
        plan = preset_plan(p, self.settings)
        if not plan.plan:
            reasons = "; ".join(dict.fromkeys(r.rstrip(".") for _n, r in plan.left_out))
            self._show_warning(f"Preset {p.name}: none of its steps can run here"
                               + (f" \u2014 {reasons}." if reasons else "."))
            return
        if self.image_view.crop_box_visible() and not self._crop_box_is_full_frame():
            top, bottom, left, right = self.image_view.crop_bounds()
            # Its own confirm asks before discarding processing; declined, nothing runs.
            if not self._apply_geometry("Crop", CropParams(bounds=(top, bottom, left, right)),
                                        shape=self._crop_shape()):
                return
            self.image_view.hide_crop_box()
            if hasattr(self._panel, "crop_size_label"):
                self._panel.crop_size_label.setText("\u2014")
        entries = self.project.entries()
        kept = self._leading_kept(entries, set(GEOMETRY_NAMES))
        if len(entries) > kept:
            resp = QMessageBox.question(
                self, "Apply Preset",
                f"This discards your current processing and applies the preset "
                f"\u201c{p.name}\u201d to your cropped picture. Your crop is kept."
                + self._late_geometry_note(entries, kept) + " Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if resp != QMessageBox.StandardButton.Yes:
                self._sync_step_controls()
                return
        if len(entries) > kept:
            # A confirmed discard is an unsaved change whatever the run does
            # next: it stands even if every step then fails or is cancelled.
            self.project.jump_back(kept)
            self._mark_dirty()
        self._run_preset(p, plan, note)

    def _run_preset(self, p, plan=None, note: str = "") -> None:
        """Auto Enhance's runner on the preset's saved steps: one history entry
        per step, each an ordinary undoable step. Cancel is all-or-nothing for
        the preset's steps (a crop already applied stays), and keeps the choice
        so pressing again retries."""
        from ..user_presets import preset_plan
        if plan is None:
            plan = preset_plan(p, self.settings)
        base = self.project.current()
        shown = p.name
        lib, pid = self._presets, p.id
        self._auto_progress_label = f"Applying preset \u201c{shown}\u201d"
        self._clear_warning()

        def work():
            return run_auto_plan(base, plan.plan, self.settings,
                                 bg_runner=self._bg_runner, rc_runner=self._rc_runner,
                                 on_progress=lambda i, n, name:
                                     self._auto_signals.progress.emit(i, n, name),
                                 levels_auto=False)

        def on_result(run) -> None:
            self._record_auto_run(run, f"Preset ({shown})", origin=run_origin(PRESET, shown))
            if not run.results:
                # Nothing landed: not a success. The choice stays for a retry,
                # last_used is not stamped, and the picture stays where it was.
                # Rebuilt: a discard before the run changed what Crop's derived
                # controls (Reset step, Apply's state) should say.
                self._rebuild_panel()
                self._refresh()
                self._warn_auto_failures(f"Preset {shown}", run)
                return
            n = len(run.results)
            msg = f"Applied preset {shown} \u2014 {n} step{'' if n == 1 else 's'}."
            if note:
                msg += f" {note}."
            if plan.left_out:
                names = [n for n, _r in plan.left_out]
                were = "was" if len(names) == 1 else "were"
                reasons = "; ".join(dict.fromkeys(r.rstrip(".") for _n, r in plan.left_out))
                msg += f" {_and_join(names)} {were} left out: {reasons}."
            used: dict = {}
            for name, engine, reason in plan.substitutes:
                used.setdefault((engine, reason.rstrip(".")), []).append(name)
            for (engine, reason), names in used.items():
                msg += f" {_and_join(names)} used {engine}" + (f": {reason}." if reason else ".")
            for n in dict.fromkeys(run.notes):
                msg += " " + n
            with contextlib.suppress(Exception):     # a stamp, never worth a failed apply
                found = next((q for q in lib.list() if q.id == pid), None)
                if found is not None:
                    lib.touch(found)
            self._chosen_preset = None
            if not self.project.current().is_linear:
                # Enhancements: the preset's own endpoint, and where Save as
                # Preset lives. Crop would show a crop tool over a finished
                # picture. A run that stayed linear (its Stretch failed) has
                # no business on a post-stretch step.
                self._go_to_id("enhancements", user_initiated=False)
            else:
                self._rebuild_panel()
            self._refresh()
            self._show_output(msg)
            self._warn_auto_failures(f"Preset {shown}", run)

        def on_error(_exc) -> None:
            # Failed or cancelled as a whole: same reason as the zero-success
            # branch, a discard may already have happened.
            self._rebuild_panel()
            self._refresh()

        self._run_busy(work, on_result, f"Applying preset \u201c{shown}\u201d\u2026",
                       "Preset failed", on_error=on_error)

    def _solve_current(self, img):
        """Blocking solve of a snapshotted display image; returns (SolveResult, objects)."""
        from ..tools.astap import ASTAP, solve_with_scale_fallback
        from ..core.catalog import objects_in_field
        meta = img.metadata
        h, w = img.data.shape[:2]
        astap = ASTAP(resolve_binary(self.settings.astap_path))
        res, self._hint_source = solve_with_scale_fallback(astap, img, meta, h)
        objs = objects_in_field(res.wcs, (h, w)) if res.solved else []
        return res, objs

    def _sync_solve_action_enabled(self) -> None:
        """Plate Solve is greyed out until ASTAP is installed, and says why.

        It used to be permanently clickable and only complained AFTER the press,
        which puts the requirement behind an action instead of in front of it —
        the toolbar looked like the feature was available and the failure looked
        like the feature was broken. Auto Enhance already gates this way on a
        crop existing; this matches it.

        Re-run whenever Settings change, since installing ASTAP must light the
        button up without a restart.

        NOTE this only knows whether the BINARY exists. ASTAP's star database is
        a separate download and nothing here can see it, so a user with the
        binary and no database still gets an enabled button and a failing solve
        — see the widened failure message in _on_solved.
        """
        ok = astap_valid(self.settings)
        self._solve_act.setEnabled(ok)
        self._solve_act.setToolTip(
            "Open the Plate Solve tool" if ok else
            "Plate Solve — install ASTAP and its star database, then set the "
            "path in Settings")

    def _open_plate_solve(self):
        """Open or close the Plate Solve TOOL. It does not solve, and it does
        not hide the overlay.

        Solving and viewing are separate concerns: you solve once, then keep
        working through the pipeline with the annotations up. So the toolbar
        button owns the tool panel, the canvas pill owns overlay visibility,
        and closing the tool leaves both the solution and the overlay alone.
        Nothing runs until the panel's Solve button is pressed — a solve takes
        seconds and spawns ASTAP, so it should never start by surprise."""
        if self._solve_window.isVisible():                   # open -> close the tool
            self._solve_window.hide()
            self._on_solve_window_closed()
            return
        if self.project is None or not astap_valid(self.settings):
            self._solve_act.setChecked(False)
            if self.project is not None:
                self._show_warning("Set the ASTAP path in Settings to plate-solve.")
            return
        self._show_solve_window()
        self._solve_act.setChecked(True)
        sig = self._solve_sig()
        if self._solve and self._solve[0] == sig:            # cached: show what we have
            self._solve_freshness = "cached"
            self.solve_panel.set_state("cached")
            self._show_annotations(*self._solve[1:])
            self._update_solve_result_card(*self._solve[1:], cached=True)
        else:
            self.solve_panel.set_state("not_solved")

    def _show_solve_window(self) -> None:
        """On top of Nocturne, wherever Nocturne now is: at the place it was
        last left RELATIVE to the main window, if that is inside the main
        window; otherwise over the top-right of the picture — not over the
        right column, whose controls stay in reach. Absolute positions left
        this small window on another monitor (Andreas, 2026-10-01)."""
        w = self._solve_window
        if not getattr(self, "_solve_window_placed", False):
            if self.settings.solve_window_geometry:   # its size; the place is set below
                w.restoreGeometry(QByteArray.fromHex(self.settings.solve_window_geometry.encode()))
            else:
                w.adjustSize()
        self._solve_window_placed = True
        off = self.settings.solve_window_offset
        target = self.pos() + QPoint(int(off[0]), int(off[1])) if len(off) == 2 else None
        if target is None or not self.frameGeometry().contains(
                QRect(target, w.frameGeometry().size())):
            corner = self.image_view.mapToGlobal(self.image_view.rect().topRight())
            target = QPoint(corner.x() - w.width() - 16, corner.y() + 16)
        w.move(target)
        w.show()
        w.raise_()

    def _on_solve_window_closed(self) -> None:
        """Closed by its own close box, or hidden by the toolbar: remember
        where it was, and the toolbar button follows."""
        self.settings.solve_window_geometry = bytes(
            self._solve_window.saveGeometry().toHex()).decode()
        if not self.isFullScreen():
            # From a fullscreen window the offset means nothing once windowed.
            rel = self._solve_window.pos() - self.pos()
            self.settings.solve_window_offset = [rel.x(), rel.y()]
        save_settings(self.settings, self._settings_path)
        self._solve_act.setChecked(False)

    def _on_annotations_toggled(self, shown: bool) -> None:
        """The canvas pill only changes VISIBILITY. The solution stays cached, so
        toggling back is instant and never re-runs ASTAP — and the panel must say
        so, otherwise it keeps reporting 'Solved' for a solve it is reusing."""
        if shown and self.image_view._annotations is None and self._solve:
            self._solve_freshness = "cached"
            self.solve_panel.set_state("cached")
            self._show_annotations(*self._solve[1:])
            self._update_solve_result_card(*self._solve[1:], cached=True)
        # Toggling the pill is an explicit statement about the overlay, so it
        # also retires an earlier dismissal of the list.
        self._object_list_dismissed = False
        self._sync_object_list_visibility()

    def _start_solve(self, sig) -> None:
        """Kicks off a blocking (off-thread) solve and drives the panel into
        the `solving` state while it runs. Shared by `_open_plate_solve`
        (solve-if-uncached) and `_on_resolve_requested` (always forces one,
        bypassing any cached solution)."""
        self.solve_panel.set_state("solving")
        self._show_output("Plate-solving…")
        # Capture the image HERE, on the UI thread. `lambda: ...self.project...`
        # read it on the worker instead, so a swap mid-solve either handed ASTAP
        # the new image or raised AttributeError on None inside the worker.
        current = self.project.current()
        self._run_busy(lambda: self._solve_current(current),
                       lambda r: self._on_solved(sig, *r),
                       "Plate-solving…", "Plate-solve failed")

    def _on_object_activated(self, name: str) -> None:
        """Picking a row takes you to that object on the image.

        Uses the object's TRUE centre, not its clamped label anchor — a large
        nebula whose centre lies off-frame should still send the view toward it
        rather than to the frame edge where its label happens to sit."""
        if not self._solve:
            return
        for o in self._solve[2]:
            if o.name == name:
                self.image_view.focus_on(o.cx, o.cy)
                return
        # Named stars are listed too, and are point sources: x/y IS the centre.
        from ..core.catalog import named_stars_in_field
        res = self._solve[1]
        if self.project is None or getattr(res, "wcs", None) is None:
            return
        h, w = self.project.current().data.shape[:2]
        for s in named_stars_in_field(res.wcs, (h, w)):
            if s.name == name:
                self.image_view.focus_on(s.x, s.y)
                return

    def _on_resolve_requested(self) -> None:
        """SolvePanel's Re-solve button: always forces a FRESH solve, even if
        a cached solution for this exact framing exists — the user explicitly
        asked for it (e.g. they suspect the cached solve is wrong)."""
        if self.project is None or self._busy:
            return
        if not astap_valid(self.settings):
            self._show_warning("Set the ASTAP path in Settings to plate-solve.")
            return
        self._clear_warning()
        self._start_solve(self._solve_sig())

    def _on_solved(self, sig, res, objs):
        # A failed or discarded solve leaves the TOOL open: the user is standing in
        # front of it and the next thing they want is to try again. Unchecking the
        # toolbar action here used to hide the overlay; since the tool and the
        # overlay were separated it would close the panel out from under them.
        if not res.solved:
            # The star database is named FIRST because it is the one cause the
            # toolbar gate cannot detect: astap_valid only sees the binary, and
            # the database is a separate download from ASTAP's site. Someone who
            # installed the binary alone gets an enabled button, a Settings test
            # that says "Found ASTAP", and a solve that fails every time — and
            # the old advice ("try after Stretch", "field isn't mostly empty")
            # sent them looking in entirely the wrong place.
            hint = f" (ASTAP: {res.message.splitlines()[-1]})" if res.message else ""
            self._show_warning("Couldn't plate-solve this image. Check ASTAP's star "
                                 "database is installed (it downloads separately from "
                                 "ASTAP itself), then try after Stretch, or check the "
                                 "field isn't mostly empty." + hint)
            self.solve_panel.set_state("not_solved")
            return
        if self._solve_sig() != sig:
            self.solve_panel.set_state("stale")
            return   # framing changed (crop/rotate/flip) while solving — discard
        self._solve = (sig, res, objs)
        self._turned_solves = {}   # a new solve: no turned copies of the old one
        self._solve_elapsed = self.elapsed_seconds()
        self._solve_freshness = "solved"
        from ..core.catalog import identify_target
        h, w = self.project.current().data.shape[:2]
        name = identify_target(objs, (h, w))
        if name:
            # Project.current() returns a fresh copy each call (loaded from the
            # on-disk cache), so a mutation on it is lost immediately; write
            # through to the project's cached metadata for the current position.
            self.project.set_current_metadata("target_solved", name)
            # ...and the two halves separately, for the Share title plate. The
            # solve already has them apart; joining them here only to have the
            # plate split the string again works, but it makes the separator
            # load-bearing for no reason.
            from ..core.catalog import identify_target_parts
            desig, common = identify_target_parts(objs, (h, w))
            self.project.set_current_metadata("target_designation", desig)
            self.project.set_current_metadata("target_common", common)
        self._clear_warning()
        self._show_annotations(res, objs)
        self.solve_panel.set_state("solved")
        self._update_solve_result_card(res, objs, cached=False)
        # The button follows the WINDOW: closed mid-solve, it stays closed.
        self._solve_act.setChecked(self._solve_window.isVisible())
        self._rebuild_panel()                               # refresh Target line

    def _update_solve_result_card(self, res, objs, cached: bool) -> None:
        """Fills SolvePanel's result card with the real solve values."""
        if self.project is None:
            return
        from ..core.catalog import identify_target
        h, w = self.project.current().data.shape[:2]
        target = identify_target(objs, (h, w)) or ""
        self.solve_panel.set_result(res, target, (h, w), res.pixscale_arcsec,
                                    self._solve_elapsed, cached,
                                    scale_source=getattr(self, "_hint_source", "header"))
        self._refresh_object_list(res, objs)

    def _refresh_object_list(self, res, objs) -> None:
        """Fills the canvas object list from a solve, honouring the layer
        toggles. Called both when a solve lands and when a layer is toggled —
        unchecking "Named stars" must empty them from the list as well as the
        image, or the two disagree about what is being shown."""
        from ..core.catalog import named_stars_in_field
        layers = self._annotation_layers()
        h, w = self.project.current().data.shape[:2]
        objects = objs if layers.get("objects", True) else []
        stars = (named_stars_in_field(res.wcs, (h, w))
                 if layers.get("stars", True) else [])
        self.image_view.object_panel.set_contents(objects, stars)
        self._sync_object_list_visibility()

    def _sync_object_list_visibility(self) -> None:
        """The list shows itself once there is something to show. No button:
        after a solve, seeing what is in the field IS the point, and making the
        user find a switch in the right-hand column to reveal it put the control
        a long way from the thing it controlled.

        Three things can hide it, in order: nothing found, annotations off (the
        list is part of what the overlay is telling you), or the user dismissing
        it with the panel's own X. That dismissal matters -- the panel is 260 px
        of canvas and on a landscape frame it covers the right of the picture,
        so someone who wants labels ON the image but not a list over it must be
        able to say so without switching annotations off. It lasts until
        annotations are toggled again or a new solve lands."""
        has_objects = self.image_view.object_panel.count() > 0
        annotations_on = self.image_view.annotation_pill.is_shown()
        self.image_view.show_object_list(
            has_objects and annotations_on and not self._object_list_dismissed)

    def _on_object_list_dismissed(self) -> None:
        self._object_list_dismissed = True
        self.image_view.show_object_list(False)

    def _sync_solve_panel(self) -> None:
        """Keeps SolvePanel's status badge honest outside the explicit
        solving/solved/cached transitions driven by _start_solve/_on_solved/
        _open_plate_solve: `not_solved` once there is no solve at all, and
        `stale` once the framing signature (crop/rotate/flip) no longer
        matches it. Never invents `solved`/`cached` here — those are only
        ever set at the exact point a solution was produced or reused, so a
        `stale` cache that later matches again (e.g. an undo) is correctly
        reported as `cached`, not silently upgraded to `solved`."""
        if self._busy:
            return   # an op (possibly a solve itself) is in flight
        if self.project is None or self._solve is None:
            self.solve_panel.set_state("not_solved")
            return
        sig = self._solve_sig()
        if self._solve[0] != sig and sig in self._turned_solves:
            # Undo/Redo across a Rotate / Flip: the same solve, in this framing.
            self._solve = self._turned_solves[sig]
            if self.image_view._annotations is not None:
                self._show_annotations(*self._solve[1:], keep_visibility=True)
            self._refresh_object_list(*self._solve[1:])
        if self._solve[0] != sig:
            self.solve_panel.set_state("stale")
            return
        self.solve_panel.set_state(self._solve_freshness or "cached")

    def _annotation_layers(self) -> dict:
        """Layer visibility toggles for plate-solve annotations, live from
        the SolvePanel (kept in sync with self.settings.annotation_layers by
        _on_annotation_layers_changed)."""
        return self.solve_panel.layers()

    def _annotation_density(self) -> str:
        """Catalogue/star density for plate-solve annotations, live from the
        SolvePanel (kept in sync with self.settings.annotation_density)."""
        return self.solve_panel.density()

    def _on_annotation_layers_changed(self, layers: dict) -> None:
        """SolvePanel layer toggle: a global preference (persisted), and a
        pure re-draw of the cached solve — never triggers a re-solve."""
        self.settings.annotation_layers = dict(layers)
        save_settings(self.settings, self._settings_path)
        self._rebuild_overlay_from_cache()
        if self._solve and self.project is not None:
            self._refresh_object_list(self._solve[1], self._solve[2])

    def _on_annotation_density_changed(self, density: str) -> None:
        """SolvePanel density change: same contract as layers — persisted,
        overlay-only rebuild, no re-solve."""
        self.settings.annotation_density = density
        save_settings(self.settings, self._settings_path)
        self._rebuild_overlay_from_cache()

    def _relayout_annotations(self) -> None:
        """Re-place the labels for the current zoom. Cheap: no re-solve, no
        catalogue query — just the layout pass over the cached solution."""
        if self._solve and self.image_view._annotations is not None:
            self._show_annotations(*self._solve[1:], keep_visibility=True)

    def _rebuild_overlay_from_cache(self) -> None:
        """Layer/density changes only affect WHAT the overlay draws, not the
        WCS it's drawn from — rebuild from the cached solve without
        re-solving. No-op if there's no solve, the overlay isn't currently
        shown, or the cached solve no longer matches the current framing."""
        if self.project is None or self._solve is None:
            return
        if self.image_view._annotations is None:
            return
        if self._solve[0] != self._solve_sig():
            return
        _sig, res, objs = self._solve
        self._show_annotations(res, objs, keep_visibility=True)

    def _annotation_primitives(self, res, objs, shape, ui_scale: float = 1.0) -> list:
        """The ONE call both the live overlay and the burned PNG export make
        to build their primitives (closes PS-07: they used to build these
        independently, and the export silently dropped named stars the live
        overlay showed). Neither call site may call build_layout_for itself.

        `ui_scale` must match what the CONSUMING adapter will actually
        render text/glyphs at: the live overlay renders at the adapter's
        constant on-screen sizes (`ui_scale=1.0`, the default), while the
        export renders proportionally to the image (see
        `annotation_render.scale_for`). Passing the right scale here is what
        makes the layout's collision avoidance valid for whichever
        adapter actually draws the result — the export gets its own layout
        PASS at its own scale, not just a repaint of the live layout.

        `measure` is a REAL QFontMetricsF-based text measurement (see
        `annotation_overlay.make_measure`), built at the same `ui_scale`, so
        label collision avoidance reserves the box the consuming adapter is
        actually going to paint into rather than the Qt-free character-count
        approximation `build_layout_for` falls back to headlessly."""
        from ..core.annotation_layout import build_layout_for
        from ..core.catalog import named_stars_in_field
        from .annotation_overlay import make_measure
        stars = named_stars_in_field(res.wcs, shape)
        return build_layout_for(objs, stars, res.wcs, shape, res.pixscale_arcsec,
                                 self._annotation_layers(), self._annotation_density(),
                                 measure=make_measure(ui_scale), ui_scale=ui_scale)

    def _live_label_scale(self) -> float:
        """The factor that makes a reserved label box match what is actually
        drawn, for the LIVE canvas.

        Labels are screen-fixed (ItemIgnoresTransformations) so they stay
        readable at any zoom, but the layout does collision detection in IMAGE
        coordinates. At display scale Z a label 95 px wide on screen occupies
        95/Z image pixels, while the box reserved for it was 95 — so at fit zoom
        on a large frame every label is several times wider than its reservation
        and they overlap despite the "no room: drop, never overlap" rule. Seen on
        a real IC 1396A frame (39 objects, zoom ~0.31): labels printed straight
        through each other, "LDN 1109" and "LDN 1110" rendering as "LDND1N1110".

        1/Z converts screen sizes into the image space the placement runs in.
        The same factor is right for the gap and the compass/scale-bar offsets,
        which are also meant to be constant on screen.

        The burned export does NOT use this: there the text really is rendered
        larger, and annotation_render.scale_for is the matching factor.
        """
        z = self.image_view.zoom()
        return 1.0 / z if z > 0 else 1.0

    def _show_annotations(self, res, objs, *, keep_visibility: bool = False):
        """The ONE path that puts annotations on the canvas — and the one place
        staleness is enforced.

        A solution is only valid for the framing it was solved against. Drawing a
        pre-flip solve on a flipped image mirrors every position: large nebula
        circles still look roughly plausible, while stars land visibly wrong,
        which is exactly how this was found. Individual call sites kept
        forgetting the check (the canvas pill's re-show did), so the funnel
        refuses instead of trusting each caller to remember."""
        if self._solve and self._solve[0] != self._solve_sig():
            self.image_view.set_annotations(None)
            self.solve_panel.set_state("stale")
            return
        from .annotation_overlay import build_annotation_group
        h, w = self.project.current().data.shape[:2]
        prims = self._annotation_primitives(res, objs, (h, w),
                                            ui_scale=self._live_label_scale())
        self.image_view.set_annotations(build_annotation_group(prims, (h, w)),
                                        keep_visibility=keep_visibility)

    def _split_tagged(self, img):
        """`(starless, stars, path)` — the split, plus WHICH engine produced it.

        The path travels back with the result instead of being read off the
        settings afterwards. The split runs on a worker thread and the settings
        can change while it is in flight, so "which one ran" is only honest if
        it is recorded where the choice is actually made. Same reason
        `_fringe_layers` carries its own kind.
        """
        splitter = preferred_splitter(self.settings)
        if splitter is not None:
            kind = "StarX" if type(splitter).__name__ == "RCAstro" else "StarNet2"
            return (*splitter.remove_stars(img, runner=self._rc_runner), kind)
        return (*split_stars(img), "free")

    def _sat_log_option(self, amount: float, nebula: float) -> str:
        """Saturation's log line, naming the split path only when there WAS one.

        The nebula boost is the only part that splits, and it is lazy — at
        `neb 0.00` no separation has run, so naming an engine there would be
        reporting work the step did not do.
        """
        tag = self._sat_layers[3] if nebula > 0.0 and self._sat_layers else None
        return self._step_log_label("saturation", (amount, nebula), tag)

    @staticmethod
    def _split_note(path: str) -> str:
        """What the panel says once a split has landed.

        Names BOTH paths. Saying nothing on the StarX branch was the bug: the
        free branch already showed a note, so silence read as "no note applies
        here" rather than "you got the good one" — and the two separations are
        different enough that which one ran is part of reading the result.
        """
        if path == "StarX":
            return f"Separated with {RC_PRODUCT_NAMES['StarX']}."
        if path == "StarNet2":
            return "Separated with StarNet2."
        return _FREE_STAR_NOTE

    def _build_toolbar(self) -> None:
        tb = self.addToolBar("Main")
        self._toolbar = tb   # kept so fullscreen can hide it
        # Locked: the tools are muscle memory, and a dragged toolbar could be
        # dropped past or below the jobs bar that must stay at the row's end.
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        # File
        self._open_image_act = tb.addAction(load_icon("open"), "Open Image", self._choose_fits)
        # Projects (a saved bundle: image + full edit history + solve state) — a
        # distinct concept from Open Image (a source) and Save Recipe (steps only),
        # tinted with the accent so the two project actions read as a pair.
        self._open_project_act = tb.addAction(
            load_icon("open", ACCENT), "Open Project", lambda: self._open_project())
        self._open_project_act.setToolTip("Open a saved .nocturne project")
        self._save_project_act = tb.addAction(
            load_icon("save-recipe", ACCENT), "Save Project", self._save_project)
        self._save_project_act.setToolTip("Save the current project (image + full edit history)")
        self._save_project_act.setEnabled(False)  # enabled by _refresh once an image is loaded
        self._settings_act = tb.addAction(load_icon("settings"), "Settings", self._open_settings)
        tb.addSeparator()
        # Tools (primary features tinted with the accent)
        # Ordered by when a session reaches them, not by when they were written.
        # It had grown by accretion — each tool appended beside whichever one it
        # resembled — which left Trim between Plate Solve and Colour Balance, and
        # Star Spikes between Combine and Narrowband. The groups now read:
        #   one-tap | make an image | identify it | colour it | finish it | repeat it
        #
        # Auto Enhance leads. Its old ninth place implied a late-stage tool, when
        # it is the opposite: it rebuilds from the crop and discards what follows.
        # Being first says "start here", and someone who taps it too early is told
        # "Crop your image first" — which teaches the order rather than hiding it.
        #
        # Order is not only cosmetic here: the bar overflows ~1058px at the
        # 1280x800 floor, so whatever sits at the tail is behind the chevron on a
        # small screen. Recipes and Batch are last because they are about the NEXT
        # image, not this one.
        # Distinct glyph + a muted per-tool tint so these tools are easy to tell
        # apart (the shared icon caused mis-clicks). Colours are a gentle secondary
        # cue — the glyphs do the work — and easy to tweak later.
        tint = {
            # One hue per toolbar group, shades within it, so colour says which
            # group a tool belongs to rather than which tool it is. The old
            # per-tool tints existed because a SHARED icon caused mis-clicks;
            # every tool has its own glyph now, so colour is free to do this job
            # instead. The glyphs still do the identifying.
            #
            # Two colours are reserved and must not appear here: ACCENT #4a90e2
            # means "interactive" (sliders, focus, Next) and WARNING #e3b341
            # means "something is wrong" (update available, tool problem).
            # Auto Enhance is the deliberate exception — it takes ACCENT because
            # it IS the primary action, not a tool among tools.
            "auto-enhance": ACCENT,
            # make an image — greens
            "stack": "#4fbf7b",
            "haoiii": "#46bf95",
            "combine": "#4dc2a4",
            # identify it — cyan
            "plate-solve": "#4cb8dd",
            # colour it — violets
            "narrowband": "#ab7ee0",
            "color-balance": "#c078d8",
            # finish it — roses, walked toward violet so the group reads as a run
            "star-spikes": "#e089a0",
            "starless-levels": "#dd88a8",
            "trim": "#dd87b1",
            "rotate-flip": "#db87bb",
            "upscale": "#d987c4",
            "share": "#d489d6",
            # repeat it on other data — warm amber. This was slate #7f8794 /
            # #8b93a0, which is TEXT_DIM #8a9099 almost exactly: two fully
            # ENABLED tools painted in the colour the app uses for de-emphasised
            # text, sitting next to genuinely disabled icons at TEXT_FAINT
            # #5e636b. They read as greyed out. Warm and clearly distinct from
            # WARNING's brighter yellow #e3b341.
            "save-recipe": "#d1975b",
            "batch": "#dba86b",
        }
        # --- one tap ---
        self._auto_enhance_act = tb.addAction(load_icon("auto-enhance", tint["auto-enhance"]),
                                              "Auto Enhance", self._auto_enhance)
        self._auto_enhance_act.setEnabled(False)   # gated on a crop existing (see _refresh)
        # The click stays Natural; the arrow picks a preset. Nothing is
        # remembered: a remembered pick would make the same click do
        # different things on different days.
        self._auto_menu = QMenu(self)
        self._auto_menu.setToolTipsVisible(True)    # Gold and blue says why it is grey
        for key, shown in PRESET_NAMES.items():
            act = self._auto_menu.addAction(shown, lambda _c=False, k=key: self._auto_enhance(k))
            act.setData(key)
        self._auto_menu.aboutToShow.connect(self._sync_auto_menu)
        self._auto_enhance_act.setMenu(self._auto_menu)
        tb.widgetForAction(self._auto_enhance_act).setPopupMode(
            QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        tb.addSeparator()
        # --- make an image ---
        self._stack_act = stack_act = tb.addAction(
            load_icon("stack", tint["stack"]), "Stack…", self._open_stack)
        self._haoiii_act = haoiii_act = tb.addAction(
            load_icon("haoiii", tint["haoiii"]), "Ha/OIII…", self._open_haoiii)
        self._combine_act = combine_act = tb.addAction(
            load_icon("combine", tint["combine"]), "Combine…", self._open_combine)
        tb.addSeparator()
        # --- identify it ---
        self._solve_act = tb.addAction(load_icon("plate-solve", tint["plate-solve"]), "Plate Solve",
                                       self._open_plate_solve)
        self._solve_act.setCheckable(True)   # checked = the TOOL PANEL is open (the
                                              # canvas pill owns overlay visibility)
        self._sync_solve_action_enabled()    # gated on ASTAP being installed
        tb.addSeparator()
        # --- colour it ---
        self._narrowband_act = narrowband_act = tb.addAction(
            load_icon("narrowband", tint["narrowband"]), "Narrowband…", self._open_narrowband)
        self._cb_act = tb.addAction(load_icon("color-balance", tint["color-balance"]),
                                    "Colour Balance", self._open_color_balance)
        self._cb_act.setEnabled(False)     # a finishing tool needs a picture
        tb.addSeparator()
        # --- finish it ---
        self._spikes_act = spikes_act = tb.addAction(
            load_icon("star-spikes", tint["star-spikes"]), "Star Spikes…", self._open_star_spikes)
        self._starless_levels_act = tb.addAction(
            load_icon("starless-levels", tint["starless-levels"]),
            "Starless Levels…", self._open_starless_levels)
        self._starless_levels_act.setEnabled(False)   # needs a stretched picture
        self._trim_act = tb.addAction(load_icon("trim", tint["trim"]), "Trim", self._trim)
        self._trim_act.setEnabled(False)   # gated on a stretched image (see _refresh)
        # Rotate / Flip: a menu of five turns, appended like Trim (core/orient.py).
        self._orient_act = tb.addAction(load_icon("rotate-flip", tint["rotate-flip"]),
                                        "Rotate / Flip")
        self._orient_act.setToolTip("Turn or flip the picture, keeping every step")
        self._orient_menu = QMenu(self)
        from ..core.orient import LABELS, OPS
        for op in OPS:
            text = LABELS[op]
            text = text[0].upper() + text[1:] if op.startswith("flip") else f"Rotate {text}"
            self._orient_menu.addAction(text, lambda _c=False, o=op: self._orient(o))
        self._orient_act.setMenu(self._orient_menu)
        tb.widgetForAction(self._orient_act).setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        self._orient_act.setEnabled(False)   # needs a picture (see _refresh)
        self._upscale_act = tb.addAction(load_icon("upscale", tint["upscale"]), "Upscale Crop", self._upscale)
        self._upscale_act.setEnabled(False)
        self._share_act = tb.addAction(load_icon("share", tint["share"]), "Share", self._share)
        self._share_act.setEnabled(False)
        tb.addSeparator()
        # --- repeat it on other data ---
        self._save_recipe_act = tb.addAction(load_icon("save-recipe", tint["save-recipe"]),
                                     "Save Recipe", self._save_recipe)
        self._batch_act = batch_act = tb.addAction(
            load_icon("batch", tint["batch"]), "Batch…", self._open_batch)
        tb.addSeparator()
        # Edit / compare
        self._undo_act = tb.addAction(load_icon("undo"), "Undo", self._undo)
        self._redo_act = tb.addAction(load_icon("redo"), "Redo", self._redo)
        self._reset_act = tb.addAction(load_icon("reset"), "Reset", self._reset_image)
        self._reset_act.setEnabled(False)  # enabled by _refresh once an image is loaded
        self._ba_act = tb.addAction(load_icon("before-after"), "Before/After", self._toggle_before_after)
        self._ba_act.setCheckable(True)
        tb.addSeparator()
        # View
        tb.addAction(load_icon("fit"), "Fit", self.image_view.fit)
        tb.addAction(load_icon("actual-size"), "100%", self.image_view.actual_size)
        # More ▾ (piece 4): Qt's own overflow chevron collapses the moment the
        # pointer leaves it. This opens on click and the bar is always made to
        # fit. Order of leaving, and the never-leave set, are his (2026-09-26).
        self._more_btn = QToolButton()
        self._more_btn.setIcon(load_icon("more"))
        self._more_btn.setText("More")
        self._more_btn.setToolTip("More tools")
        self._more_btn.setToolButtonStyle(tb.toolButtonStyle())
        self._more_act = tb.addWidget(self._more_btn)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        self._tools_act = tb.addAction(load_icon("update", WARNING),
                                       "External tool problem", self._open_settings)
        self._tools_act.setObjectName("toolsWarning")
        self._tools_act.setVisible(False)   # only when something is actually wrong
        self._update_tool_warning()

        # Background jobs: at the FAR RIGHT of the toolbar row (Andreas,
        # 2026-09-25), in a toolbar of its own after the main one — see
        # JobsBar for why it is not in the main toolbar.
        self.jobs_indicator = JobsIndicator(self._job_queue, on_open=self._open_finished_master)
        self._jobs_bar = JobsBar(self.jobs_indicator)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._jobs_bar)
        # Built parentless, the bar took a 32 px icon size where the main
        # toolbar has 24; the indicator is meant to look like one of its tools.
        self._jobs_bar.setIconSize(tb.iconSize())
        self._overflow = ToolbarOverflow(
            tb, [batch_act, self._save_recipe_act, self._share_act, self._upscale_act,
                 self._orient_act, self._trim_act, self._starless_levels_act, spikes_act,
                 self._cb_act,
                 narrowband_act, self._solve_act, combine_act, haoiii_act, stack_act],
            self._more_btn, self._more_act,
            budget=lambda: self.width() - self._jobs_bar.minimumSizeHint().width(),
            watch=self)

    def _apply_toolbar_style(self) -> None:
        """Settings ▸ General ▸ Toolbar. Icons only is for screens without room
        for the names; the tighter padding (theme.py, iconsOnly) is what makes
        the whole bar fit at 1280. Background tasks keeps its label either way."""
        icons = self.settings.toolbar_style == "icons"
        tb = self._toolbar
        tb.setProperty("iconsOnly", "true" if icons else "false")
        tb.style().unpolish(tb); tb.style().polish(tb)
        for w in tb.findChildren(QToolButton):
            w.style().unpolish(w); w.style().polish(w)
        # The overflow owns the actual style: text is shown only while the
        # never-leave tools fit with it (Andreas, 2026-09-26).
        self._overflow.set_prefer_text(not icons)

    def _broken_tools(self) -> list:
        """Tools that are configured but cannot be run.

        NOT the same as "not installed". GraXpert and StarNet2 are free, RC-Astro
        is paid and ASTAP optional, so most people legitimately have blanks here — warning
        about those would be permanent, and a permanent warning is one nobody
        reads. A path that is SET and does not work is different: it worked when
        it was set, so something moved, failed to update or was renamed, and the
        next sign of it would otherwise be a step failing mid-process.
        """
        return [name for name, path in (("GraXpert", self.settings.graxpert_path),
                                        ("RC-Astro", self.settings.rcastro_path),
                                        ("StarNet2", self.settings.starnet_path),
                                        ("ASTAP", self.settings.astap_path))
                if str(path).strip() and not is_tool(str(path))]

    def _update_tool_warning(self) -> None:
        broken = self._broken_tools()
        self._tools_act.setVisible(bool(broken))
        if not broken:
            return
        names = ", ".join(broken)
        self._tools_act.setText(f"{names} not working")
        self._tools_act.setToolTip(
            f"{names} is set in Settings but cannot be run — the program may have "
            "moved or been renamed. Click to check the path."
            if len(broken) == 1 else
            f"{names} are set in Settings but cannot be run — they may have moved "
            "or been renamed. Click to check the paths."
        )

    # --- navigation ---
    def current_stage_id(self) -> str:
        return self._stages[self._stage].id

    def go_next(self) -> None:
        self._go_to(next_enabled(self._stages, self._stage))

    def go_back(self) -> None:
        self._go_to(prev_enabled(self._stages, self._stage))

    def _ask_auto_stretch(self, names: list[str], dest_label: str) -> bool:
        """The auto-stretch confirm. True means go ahead.

        A third message rather than a flag on the other two, because the user
        did not ask for this action at all: they clicked a step, and the app is
        about to stretch on their behalf and lose work doing it. "Apply Levels
        again?" would name the wrong action, and "Rotate 90°?" the wrong reason.
        """
        return self._confirm_destructive(
            f"{dest_label} needs a stretched image.",
            f"Stretching now discards {_listed(names)}.",
            "Stretch")

    def _ensure_stretched(self, dest_label: str = "This step") -> bool:
        """Commit a default Stretch (amount 0.5) at the stretch position so the
        post-stretch finishing steps have real stretched data. The caller invokes
        this only when the current image is still linear.

        False means the user cancelled and NOTHING was changed — the caller must
        abandon the navigation that triggered it.

        This was the seventh unguarded truncation, and the only one reached by
        merely NAVIGATING. It is gated on `is_linear`, so no pipeline STEP can
        be lost: everything before Stretch is in the keep set. A toolbar commit
        made while still linear is not — run Narrowband on a linear image, click
        Levels, and the combine was discarded with nothing said.
        """
        if self._busy:
            # The stepper stays usable during a run, and this commits a Stretch
            # synchronously: clicking Levels while Colour calibrated recorded
            # ['Stretch', 'Color'] over pixels that were never stretched.
            self._show_warning(f"Wait for the current step to finish before "
                               f"moving on to {dest_label}.")
            return False
        preceding = names_before("stretch")
        target = self._leading_kept(self.project.entries(), preceding)
        casualties: list[str] = []
        for name, _ in self.project.entries()[target:]:
            if name not in casualties:
                casualties.append(name)
        if casualties and not self._ask_auto_stretch(casualties, dest_label):
            return False
        self.project.jump_back(target)
        base = self.project.current()
        # The amount is RECORDED, not left as "". It is the step's own default
        # (parse_stretch_option("") resolves to it), but a history entry of ""
        # renders in the provenance report as a bare "Stretch" with no number —
        # indistinguishable from a step whose amount nobody knows. Ask the step
        # what "" means rather than writing the number here: that is the
        # duplication which drifted DEFAULT_TARGET_BG apart in the first place.
        from ..steps.stretch_step import new_stretch_option, parse_stretch_option
        amount = parse_stretch_option("")      # 0.30, the derived default
        # As a versioned dict, not the bare amount: a bare number reads as
        # stretch version 1 when the project is reopened and Stretch replays.
        option = new_stretch_option(amount)
        result = self._step_for("stretch").apply(base, option)
        self.project.run_step(_PrecomputedStep("Stretch", result), option)
        self._mark_dirty()
        self.log_panel.append_entry(
            format_log_entry("Stretch", "auto", rms_delta(base, result)))
        return True

    def _go_to(self, index: int, *, user_initiated: bool = True) -> None:
        """`user_initiated` defaults to True so a navigation route added later is
        guarded unless it opts out — the two that opt out are loading an image
        and undo/redo/restore (via _navigate_to_step), neither of which is
        abandoning work the user just did."""
        if not (0 <= index < len(self._stages)) or not self._stages[index].enabled:
            return
        if user_initiated and self._busy:
            # The stepper is greyed while busy; this catches a keyboard or
            # programmatic emit. Navigating mid-run started a second job.
            return
        if user_initiated and self._has_pending():
            answer = self._ask_pending(self._stages[self._stage].label)
            if answer == "cancel":
                return
            if answer == "apply":
                self._apply_current_step()
                if self._busy:
                    # apply_current dispatches the actual work off the UI
                    # thread (_run_busy) in the shipped app and returns
                    # immediately — _busy is already True here. Finishing the
                    # navigation now would run _ensure_stretched/
                    # _rebuild_panel against a project the worker hasn't
                    # finished mutating yet (it can still be jump_back'd to
                    # the pre-apply position). Land the move once the worker
                    # actually completes instead — see _land_deferred_nav,
                    # called from _set_busy(False).
                    #
                    # Paired with self._nav_seq, not self._stage: the
                    # stepper was not busy-gated when this was written (it is
                    # since 2026-10-05; kept as defence in depth), so the
                    # user could click a different row while this apply is
                    # still in flight, answer that SECOND prompt, and even
                    # navigate BACK to this exact stage before the worker
                    # lands — a bare index comparison would then match by
                    # coincidence and land the stale target anyway.
                    # _land_deferred_nav bails if any navigation has
                    # completed since, landing back here or not.
                    self._deferred_nav = (self._nav_seq, index)
                    return
                if self._has_pending():
                    # An Apply can now decline mid-flight (Task 5's truncation
                    # confirm), which leaves `_busy` False exactly the way an
                    # ordinary synchronous commit does — before that, an Apply
                    # could never fail to commit, so "not busy" alone safely
                    # meant "already finished" and this check did not exist.
                    # `_land_deferred_nav` below already trusts this same
                    # signal for the async path; reuse it here rather than
                    # reach for `_busy` a second way.
                    return
        if (self.project is not None
                and self._stages[index].id in POST_STRETCH_IDS
                and self.project.current().is_linear):
            if not self._ensure_stretched(self._stages[index].label):
                return          # cancelled: stay where we are, change nothing
        if index != self._stage:
            self._leave_step(self._stages[self._stage].id)
        self._stage = index
        self._high_water = max(self._high_water, index)
        self.stepper.set_high_water(self._high_water)
        self._nav_seq += 1   # a completed navigation — see _deferred_nav
        self._clear_warning()  # clear any stale error when changing steps
        if self.image_view.compare_active():  # before/after is per-image; reset on nav
            self._ba_act.setChecked(False)
            self._compare_img = None
            self.image_view.set_compare(None)
        self._rebuild_panel()
        self._refresh()

    def _leave_step(self, stage_id: str) -> None:
        """What a step held only for its own previews goes when it is left: the
        shared base, and Recover Core's or Local Contrast's prepared array
        (~266 MB at 33 MP, review 2026-10-06). Coming back recomputes."""
        self._base_cache = None
        attr = self._PREPARED.get(stage_id)
        if attr is not None:
            slot = self._prep_slots[attr]
            slot.held = None
            slot.token = None

    def _land_deferred_nav(self, run: str | None = None) -> None:
        """Finish a navigation "Apply and continue" deferred while its apply
        was in flight (see _go_to). Called from _set_busy once busy clears,
        with what `_resume_apply_run` made of the landing: "running" means the
        plan has pressed its next button and is async again, so the deferral
        waits for that one.

        Otherwise the move lands only if nothing is left pending. A refused,
        failed or cancelled apply (Levels on a still-linear image, a cancelled
        tool, an exception) leaves its source unapplied, and landing anyway
        would sweep the user forward as if it had worked while the warning they
        need to see sits under the stage they just left. So does a source that
        appeared mid-flight: it was never authorised, so it is neither pressed
        nor dropped by a move.

        Also checked against _nav_seq, not self._stage: the stepper was not
        busy-gated until 2026-10-05 (kept as defence in depth), so the user
        could click a different row while this apply
        is still running, answer a second prompt, and even navigate BACK to
        the stage this deferral started from before the worker lands —
        GraXpert applies are documented elsewhere in this file as taking
        minutes, ample time for a round trip. A stage-index comparison would
        then match by coincidence and land the stale target anyway; the
        counter can't recur, so any completed navigation since — a round
        trip or not — correctly drops this deferral instead of yanking the
        user somewhere they didn't ask to go on this visit.
        """
        pending, self._deferred_nav = self._deferred_nav, None
        if pending is None or self.project is None:
            return
        seq, target = pending[0], pending[1]
        if self._nav_seq != seq:
            return
        if run == "running":
            self._deferred_nav = pending        # the plan's next press is in flight
            return
        if self._has_pending():
            return
        self._go_to(target, user_initiated=False)

    def _park_on_import(self) -> None:
        """Stand on Import BEFORE the first panel for a new picture is built.
        `_show_chrome` rebuilds the panel for the step the window is on, and
        on Saturation, De-green Stars or Star Reduction that started a star
        separation of the NEW picture — shown on Import (Andreas, 2026-10-05)."""
        for i, s in enumerate(self._stages):
            if s.id == "load":
                self._stage = i
                return

    def _go_to_id(self, stage_id: str, *, user_initiated: bool = True) -> None:
        for i, s in enumerate(self._stages):
            if s.id == stage_id:
                self._go_to(i, user_initiated=user_initiated)
                return

    def _pending_apply_targets(self) -> list:
        """Buttons `_apply_current_step` would press right now, and the same
        list `_ask_pending` checks to decide whether "Apply and continue" is
        even offered — one list so the prompt's options and what pressing
        Apply actually does cannot drift apart.

        Every stage that can commit sets `w.apply_btn` in build_panel, already
        connected to the handler `_has_pending` tracks — except Color, which
        commits two independent things through two HIDDEN buttons: the
        calibration method (`apply_method_btn`) and the live tint
        (`apply_tint_btn`). Its one visible Apply runs this sequence
        (`_apply_colour_step`), so it is never a target itself. Pressing the
        method alone would commit a method nobody changed and STILL discard
        the tint the user set, so Color's targets are whichever of its hidden
        buttons match what is actually pending.

        Empty whenever `self._busy`. Color's hidden `apply_tint_btn` once
        stayed clickable during an unrelated busy op (a plate solve, Auto
        Enhance, Save Project) — the busy gate then disabled only the one
        Apply — and, offered as the prompt's DEFAULT button, pressing it
        clicked a handler (`_apply_tint_step`) that early-returns on
        `self._busy`: no commit, no navigation, no warning. The gate now
        sweeps the whole card and the action slot, but the answer is still
        checked here rather than in every panel's own button state, so the
        prompt's offer can't be honest in one place and wrong in another.
        """
        if self._busy:
            return []
        if self.current_stage_id() == "color":
            targets = []
            if self._tint_pending is not None:
                btn = getattr(self._panel, "apply_tint_btn", None)
                if btn is not None and btn.isEnabled():
                    targets.append(btn)
            if not targets and self._color_method_pending():
                # The method is the ONLY pending thing, so Apply Color is now
                # the honest target: it commits the method and discards nothing.
                # The refusal above exists to protect a waiting tint; with none
                # waiting, refusing left the prompt claiming "this step can't be
                # applied right now" about a step one button press would apply.
                btn = getattr(self._panel, "apply_method_btn", None)
                if btn is not None and btn.isEnabled():
                    targets.append(btn)
            return targets
        btn = getattr(self._panel, "apply_btn", None)
        return [btn] if btn is not None and btn.isEnabled() else []

    def _button_step_pending(self, btn) -> bool:
        """Whether the thing THIS button commits is still unapplied, right
        after clicking it.

        `_pending_apply_targets` only ever offers a button when this was
        already True, so False afterwards means the click actually committed
        rather than being declined at a truncation confirm.

        Per button rather than `_has_pending()` for the whole step, because
        Colour has two independent sources: reading the step would call a
        perfectly successful Apply Color "declined" whenever a tint was still
        waiting behind it, and stop the sequence one button short.
        """
        if btn is getattr(self._panel, "apply_tint_btn", None):
            return self._tint_pending is not None
        if self.current_stage_id() == "color":
            # A never-run calibration counts as the method's own pending thing
            # (see _apply_sequence): a declined confirm leaves it never-run, so
            # the sequence stops instead of pressing the tint into the same
            # question.
            return self._color_method_pending() or self._colour_never_run()
        return self._has_pending()

    def _apply_sequence(self) -> list:
        """`_pending_apply_targets`, in the order the buttons must be PRESSED.

        Colour's method commits as "Color", which sits BEFORE "Colour Tint" in
        PROCESSING_ORDER — so applying it truncates a committed tint away.
        Tint first and method second therefore commits the user's tint and then
        immediately asks to discard it; method first commits both and discards
        nothing. `_pending_apply_targets` keeps answering the single-press
        question (whether "Apply and continue" is honest), where the method
        alone must still not be offered while a tint waits.

        On a Colour that has never been committed at all, the method is part of
        the sequence even when the dropdown has not moved (ruling R11): a
        calibration that has never run is a real change, and the one Apply —
        like Next's "Apply and continue" — commits everything on the step.
        """
        targets = self._pending_apply_targets()
        if self.current_stage_id() != "color" or self._busy:
            return targets
        if not (self._color_method_pending() or self._colour_never_run()):
            return targets
        # The HIDDEN method button, never the visible Apply: on Colour that one
        # runs this very sequence, and pressing it here would re-enter.
        btn = getattr(self._panel, "apply_method_btn", None)
        if btn is not None and btn.isEnabled() and btn not in targets:
            targets.insert(0, btn)
        return targets

    def _colour_never_run(self) -> bool:
        """Nothing of Colour's own — neither the calibration nor a tint — is in
        history. A tint-only commit counts as run: re-committing the method
        under it would truncate that tint and ask to discard it."""
        return not self._step_has_commit("color")

    def _apply_colour_step(self) -> None:
        """Colour's one visible Apply.

        With something pending it is exactly Next's "Apply and continue":
        `_apply_current_step`, method before tint. With nothing pending the
        button is live on a never-applied Colour (`not_run`, green) or on an
        applied one whose controls cannot be proven to match the commit (R13),
        and that press must still commit — the method, at
        what the dropdown shows — or the green would be a promise the button
        does not keep (`_apply_current_step` presses only what is pending).
        """
        if self.project is None or self._busy:
            return
        if self._has_pending():
            self._apply_current_step()
            return
        btn = getattr(self._panel, "apply_method_btn", None)
        if btn is not None and btn.isEnabled():
            btn.click()

    def _apply_current_step(self) -> None:
        """Press this step's own Apply button(s) — see `_apply_sequence` for
        which ones, in which order, and why Color is special.

        The sequence is taken ONCE, up front, as a plan, and pressed in order.
        Colour is the one stage that can need two presses (method, then tint),
        and a single press used to leave `_go_to` looking at a step still
        pending. The plan is fixed so that a source which appears mid-flight (a
        tint dragged while the calibration runs) is never committed on the
        user's behalf — they authorised what was pending when they pressed.

        Stops after a press whose truncation confirm was declined, instead of
        pressing the rest — continuing would re-ask the same destructive
        question seconds after the user said no. A press that goes async parks
        the rest of the plan in `_apply_run`; `_resume_apply_run` carries on
        from the worker's landing (ruling R12).
        """
        self._apply_run = None
        plan = list(self._apply_sequence()) if self._has_pending() else []
        self._press_apply_plan(plan)

    def _press_apply_plan(self, plan: list) -> str:
        """Press `plan`'s buttons in order: "done", "stopped" (a press was
        declined or refused), or "running" (one went async; the rest wait in
        `_apply_run`)."""
        while plan:
            btn = plan.pop(0)
            if not self._button_step_pending(btn):
                continue            # already committed by an earlier press
            before = self._last_entry()
            if (self.current_stage_id() == "crop"
                    and btn is getattr(self._panel, "apply_btn", None)):
                self._apply_plain_crop()
            else:
                btn.click()
            if self._busy:
                self._apply_run = (self.project, self._panel,
                                   self._expected_entry(btn), before, plan)
                return "running"
            if self._button_step_pending(btn):
                return "stopped"
        return "done"

    def _resume_apply_run(self) -> str | None:
        """An async press just landed (called from `_set_busy(False)`): if it
        actually committed, press the rest of its plan. None when no plan was
        waiting.

        Progress is "the expected history entry landed" — a new last entry
        with the right name — not a shrinking `_pending_sources`. A calibration
        that never ran is not a pending source, so after it lands the set does
        not shrink; that read as a failed apply and dropped the rest (R12).
        A failure or cancel lands nothing: the plan is abandoned, nothing more
        is pressed, and the caller re-reads the state and does not navigate.
        """
        run, self._apply_run = self._apply_run, None
        if run is None:
            return None
        project, panel, name, before, plan = run
        if project is not self.project or panel is not self._panel:
            return "stopped"        # another image, or the user moved on
        last = self._last_entry()
        if last is None or last is before or (name is not None and last[0] != name):
            return "stopped"
        return self._press_apply_plan(plan)

    def _last_entry(self):
        """The newest history record, compared by IDENTITY: a re-commit of the
        same step with the same option is a new tuple, so it still counts."""
        if self.project is None:
            return None
        entries = self.project.entries()
        return entries[-1] if entries else None

    def _expected_entry(self, btn) -> str | None:
        """The history name a press of `btn` commits under (None: any)."""
        if btn is getattr(self._panel, "apply_tint_btn", None):
            return STEP_NAME["tint"]
        if btn is getattr(self._panel, "apply_method_btn", None):
            return STEP_NAME["color"]
        return STEP_NAME.get(self.current_stage_id())

    def _ask_pending(self, step_label: str) -> str:
        """'apply', 'discard' or 'cancel'. Split out so tests can answer it
        without a real modal ever appearing.

        "Apply and continue" is omitted when nothing would actually happen if
        pressed (Apply disabled — e.g. Background with GraXpert unconfigured):
        offering an action that silently does nothing is the original bug
        wearing a reassuring button. Cancel becomes the default in that case,
        not Discard — the safe default is still "change nothing" when the
        safer of the two real options (apply it) isn't on the table.
        """
        can_apply = bool(self._pending_apply_targets())
        box = QMessageBox(self)
        box.setWindowTitle(f"{APP_NAME} — {step_label}")
        box.setText(f"{step_label} has unapplied changes.")
        apply_btn = None
        if can_apply:
            apply_btn = box.addButton("Apply and continue",
                                      QMessageBox.ButtonRole.AcceptRole)
        else:
            box.setInformativeText(
                "This step can't be applied right now, so continuing will "
                "discard the change.")
        skip_btn = box.addButton("Continue without applying",
                                 QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(apply_btn if apply_btn is not None else cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        return ("apply" if clicked is apply_btn
                else "discard" if clicked is skip_btn else "cancel")

    # --- file / project ---
    def _choose_fits(self) -> None:
        path = file_dialogs.open_file(
            self, "Open Image", start_dir(self.settings.base_dir),
            # .fts belongs here: the loader reads it, batch's glob accepts it
            # (batch.py:26) and the FAQ has always promised it — only this
            # picker hid it, so a browsing user could not see their own file.
            # Found 2026-09-17 while checking whether the FAQ was still true.
            "Images (*.fit *.fits *.fts *.tif *.tiff)")
        if path:
            self.open_any(path)

    # --- drag and drop: a project or an image opens as from the menus ---
    def _drop_target(self, event):
        """What this drag would open, or None. Refused while work runs, like
        the Open buttons it stands in for, and while a tool window is open —
        a picture must not open underneath it."""
        if self._busy or QApplication.activeModalWidget() is not None:
            return None
        return file_drop.dropped_file(event.mimeData())

    def dragEnterEvent(self, event) -> None:
        # Decided once per drag: a move event arrives for every pixel, and the
        # file check is a stat — on a stalled network volume, a frozen window.
        target = self._drop_target(event)
        self._drag_target = target
        if target is None:
            event.ignore()
            return
        kind, path = target
        what = "project" if kind == "project" else "image"
        self._drop_overlay.setText(f"Drop to open this {what}\n{os.path.basename(path)}")
        self._drop_overlay.setGeometry(self._center_stack.rect())
        self._drop_overlay.raise_()
        self._drop_overlay.show()
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if getattr(self, "_drag_target", None) is None or self._busy:
            event.ignore()
            return
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._drag_target = None
        self._drop_overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._drop_overlay.hide()
        target = self._drop_target(event)
        if target is None:
            event.ignore()
            return
        event.acceptProposedAction()
        kind, path = target
        # The same doors as the menus: the unsaved-changes question and the
        # error message for an unreadable file come with them. After the drop
        # has finished, not inside it: a question asked mid-drop keeps the
        # Finder's drag animation hanging until it is answered.
        QTimer.singleShot(0, self, lambda: self._open_by_kind(kind, path))

    def _open_by_kind(self, kind: str, path: str) -> None:
        if kind == "project":
            self._open_project(path)
        else:
            self.open_any(path)

    def open_requested(self, path: str) -> None:
        """A file the system asked us to open: a Finder double-click, "Open
        With", the Dock icon, or the command line (open_requests.py). The same
        doors as the menus and a drop."""
        kind = file_drop.file_kind(path)
        if kind is None:
            self._show_warning(f"Nocturne cannot open {os.path.basename(path)}.")
            return
        if self.isMinimized():
            self.showNormal()        # a Dock drop must not open out of sight
        self.raise_()
        self.activateWindow()
        if self._busy or QApplication.activeModalWidget() is not None:
            # Not queued: by the time the work ends the user may have moved on,
            # and a picture replacing theirs unasked is worse than asking again.
            self._show_warning(f"Finish or cancel what Nocturne is doing, then open "
                               f"{os.path.basename(path)} again.")
            return
        self._open_by_kind(kind, path)

    def open_fits(self, path: str) -> None:
        """Kept as a name: many callers and tests say open_fits, and a FITS is
        still the common case. Dispatches like everything else."""
        self.open_any(path)

    def open_any(self, path: str) -> None:
        """A FITS or a TIFF, told apart by the extension.

        A TIFF needs no new entry point into the pipeline. A linear one arrives
        `is_linear=True` and starts at the top exactly as a FITS does; a
        stretched one arrives False, and `_ensure_stretched` already gates the
        finishing steps on that, so the whole post-stretch tail is reachable
        with nothing committed on the way in.

        The read and the first snapshot's write run OFF the UI thread, as
        opening a project does: the M 8 drizzle froze the window for 4.1 s
        (2026-10-06), 2.1 s of it that write. Nothing about the current picture
        changes until both have succeeded, so a failed or cancelled open leaves
        it exactly as it was.
        """
        if not self._confirm_save_if_dirty():
            return
        # Taken now, before the read: a later open must not inherit it.
        then, self._after_open = self._after_open, None
        # Lowered: macOS hands back whatever the file is actually called, and a
        # case-sensitive test would send a .TIF down the FITS reader.
        tiff = path.lower().endswith((".tif", ".tiff"))
        read = load_tiff if tiff else load_fits
        name = os.path.basename(path)
        self._open_in_background(
            lambda: read(path), name,
            busy_label=f"Opening {name}…", fail_label="Could not open file",
            # Whether the SOURCE was a TIFF, not whether the pixels are linear:
            # the Import panel offers its verdict switch only for a file that
            # could plausibly be either, and a FITS never is.
            before=lambda: setattr(self, "_opened_as_tiff", tiff),
            after=then)

    def _open_in_background(self, image, label: str, *, busy_label: str, fail_label: str,
                            before=None, after=None, on_fail=None,
                            cancellable: bool = True) -> None:
        """Replace the workspace with `image`, its first undo snapshot written
        OFF the UI thread. On the M 8 drizzle that write is 2.1 s for the array
        as read from the FITS (a strided view) and 0.14 s for a contiguous one
        (2026-10-08) — either way the window's, and every route that hands over
        a new picture paid it. Nothing about the current picture changes until
        the write has succeeded, so a failed or cancelled open leaves it
        exactly as it was.

        `image` is the AstroImage or a callable the worker makes it with (a file
        read, a state read back from the cache): run at an unknown moment on
        another thread, it must not touch the window. `before`/`after` run on
        the UI thread either side of open_image, once, and only if it lands.
        `on_fail()` runs instead when it does not land in this workspace — failed,
        cancelled, or superseded by a later open — for a caller whose controls
        already show the change it asked for.

        `cancellable=False` for a result that exists nowhere else, or only on
        disk where nobody asked to put it away (Combine, a stack master, an
        upscaled copy): Cancel stops EVERY running op, and pressed for one
        running alongside it must not throw the result away. The write it
        then refuses to stop is a few seconds at most; Cancel says "Finishing…"
        meanwhile. Replacing the workspace (another open, quit) still stops
        it, and its staged file goes with it.

        Never refused for being busy: `_run_busy` runs it alongside whatever is
        running, and when it lands open_image retires that work exactly as the
        synchronous open did the moment the result arrived. Refusing, or
        queueing behind the busy op, would drop or delay a finished master the
        user is waiting to see.
        """
        # Shared with _open_project: whichever open was asked for LAST wins,
        # image or project. The generation guard alone cannot tell two
        # in-flight opens apart (it bumps only when one commits).
        self._open_seq += 1
        seq = self._open_seq
        make = image if callable(image) else (lambda: image)   # an AstroImage is not

        staging = self._staging_dir()
        staged = os.path.join(staging, f"{seq}.npy")

        def work():
            # Only plain values: nothing here may touch the window.
            # Polled even when not cancellable: _swap_workspace still cancels
            # it, and a write finishing after quit must remove its own file.
            token = current_token()
            base = make()
            if token is not None:
                token.check()     # Cancel pressed during the read: keep the old picture
            # The first undo snapshot, written here rather than by Project on
            # the UI thread; open_image moves it into place. Not as state_0:
            # that file is the CURRENT picture's until the swap. In a folder of
            # its own, where _clear_cache (run by that swap) does not look.
            os.makedirs(staging, exist_ok=True)
            try:
                np.save(staged, base.data)
                if token is not None:
                    token.check()
            except BaseException:
                _remove_quietly(staged)
                raise
            return base

        def on_result(base) -> None:
            if seq != self._open_seq:
                _remove_quietly(staged)
                if on_fail is not None:
                    on_fail()
                return
            if before is not None:
                before()
            # Gone from under us (a prune, the user's disk tidy-up): write it
            # again here rather than fail half-way through the swap.
            self.open_image(base, label, staged=staged if os.path.isfile(staged) else None)
            if after is not None:
                after()

        self._run_busy(work, on_result, busy_label, fail_label,
                       on_error=(lambda _exc: on_fail()) if on_fail is not None else None,
                       # Dropped after the write finished: nothing else would
                       # remove it before the next launch (~400 MB at 33 MP).
                       on_dropped=lambda: _remove_quietly(staged),
                       cancellable=cancellable)

    def open_image(self, base, label: str, *, staged: str | None = None) -> None:
        """`staged`: an .npy already holding `base.data` (see open_any)."""
        # Retire the outgoing workspace FIRST: _clear_cache below deletes the
        # snapshots an in-flight step may be about to write into, and the new
        # Project must not receive a callback belonging to the old one.
        had_image = self.project is not None     # read before it is replaced
        self._swap_workspace()
        self._source_label = label
        self._saved_app_version = None      # not the loaded bundle's any more
        self._curve_matrix = {}      # per-channel curves belong to one picture
        self._capture_clip_baseline(base)
        self._clear_cache()   # drop a prior session's stale snapshots before the new project writes its own
        os.makedirs(self._cache_dir, exist_ok=True)
        self.project = Project(base, self._cache_dir, written=staged)
        self._reset_step_lines()
        self._prune_staged()      # what a superseded open left; ours has just moved
        self._project_path = None   # a new Project is not the bundle we came from:
                                    # leaving the old path here meant the next
                                    # Cmd-S wrote this image over that bundle,
                                    # under its name. Reset is the one caller
                                    # that restarts the SAME project; it puts
                                    # its path back.
        self._center_stack.setCurrentWidget(self.image_view)
        # _show_chrome and the navigation each refresh, and each refresh drew
        # the same picture: three canvas paints, 1.3 s of the M 8 drizzle's
        # open (2026-10-06). The last refresh below draws it once.
        self._hold_paint = True
        try:
            self._park_on_import()
            self._show_chrome(True)  # reveal stepper + panel now there's an image
            self._clear_warning()
            if had_image:
                # Switching images: every kind starts fresh. The FIRST open keeps
                # what the welcome screen logged, where the column was hidden —
                # the usage-counting answer was otherwise never seen at all.
                self.activity.clear()
            h, w = base.data.shape[:2]
            self.log_panel.append_entry(
                format_log_entry(f"Opened {label}", "", None, dims=(w, h))
            )
            # Before the navigation, or max() would carry the previous image's mark
            # over and show steps as skipped in a session that never touched them.
            self._reset_high_water()
            self._go_to_id("load", user_initiated=False)  # stay on Import & assess so the user sees metadata
            self._rebuild_panel()
            self._dirty = False
            self._update_title()
        finally:
            self._hold_paint = False
        self._refresh()

    # --- saved projects (.nocturne bundles: image + full edit history + solve state) ---
    def _save_project(self) -> None:
        if self.project is None:
            return
        if self._project_path is None:
            self._save_project_as()
            return
        self._do_save_project(self._project_path)

    def _save_project_as(self) -> None:
        if self.project is None:
            return
        start = start_dir(self.settings.last_project_dir) or start_dir(self.settings.base_dir)
        gen = self._project_gen
        path, _ = file_dialogs.save_file(
            self, "Save project", start, "Nocturne project (*.nocturne)")
        if not path:
            return
        if gen != self._project_gen:
            # The dialog is a nested event loop; the picture it was opened for
            # was replaced inside it. Saving now would write the new one under
            # a name chosen for the old.
            self._show_warning("Not saved: another picture opened while you chose "
                               "where to save.")
            return
        if not path.lower().endswith(".nocturne"):
            path += ".nocturne"
        self.settings.last_project_dir = os.path.dirname(path)
        self._do_save_project(path)

    def _do_save_project(self, path: str) -> None:
        """Write the project to `path` off the UI thread (busy panel + cancel),
        atomically (temp file + rename — a slow/cancelled save can't corrupt an
        existing bundle at `path`). The project, its solve state and the source
        label are ALL captured here, on the UI thread, before the worker starts —
        anything the worker reads from `self` is read at an unknown later moment,
        by which time the workspace may have been replaced."""
        solve_state = self._solve_state_dict()
        source_label = self._source_label
        project = self.project      # capture too: `self.project` inside work()
                                    # was read on the WORKER, so opening another
                                    # image mid-save serialised the NEW project
                                    # to the OLD path

        clip_baseline = self._clip_baseline
        linked = self._view_linked
        # Set once save_project has RETURNED. Its last _tick() polls the token
        # after every state has been read, and _swap_workspace cancels before
        # _clear_cache deletes them, so a save that returns read them all
        # intact and has run its os.replace — a drop after that loses nothing.
        written = threading.Event()

        def work():
            # The start page's thumbnail, drawn as the canvas draws it. Never
            # worth failing a save over.
            try:
                preview = jpeg_bytes(_preview_source(project.current()), PREVIEW_EDGE,
                                     linked=linked, quality=85)
            except Exception:
                preview = None
            save_project(project, path, solve_state=solve_state, source_label=source_label,
                         clip_baseline=clip_baseline, preview_jpeg=preview,
                         on_progress=lambda d, t: self._save_signals.progress.emit(d, t))
            written.set()

        def on_result(_result) -> None:
            self._saves_done += 1
            self._project_path = path
            self._dirty = False
            self._update_title()
            add_recent_project(self.settings, path)
            save_settings(self.settings, self._settings_path)
            self._show_output(f"Saved project: {os.path.basename(path)}")

        def dropped() -> None:
            if written.is_set():
                self._saves_done += 1   # finished; only its landing was superseded
                return
            # Silent otherwise: _run_busy says nothing for a replaced workspace,
            # and whoever asked for this save is waiting on it.
            self._show_warning(f"{os.path.basename(path)} was not saved: another picture "
                               f"replaced this one while it was being written.")

        self._run_busy(work, on_result, "Saving project…", "Save failed",
                       on_dropped=dropped)

    def _open_project(self, path: str | None = None) -> None:
        # No `if self._busy: return` here any more. It was a SILENT no-op — the
        # Open Project menu item simply did nothing while a step ran, with no
        # message — and it made the two open paths behave differently, since
        # open_fits was never guarded at all. Both now swap the workspace at
        # their point of commitment and let the generation guard in _run_busy
        # discard the outgoing op's callback.
        if not self._confirm_save_if_dirty():
            return
        if path is None:
            start = start_dir(self.settings.last_project_dir) or start_dir(self.settings.base_dir)
            # open_file returns a PATH, not (path, filter) — unlike the static
            # Qt helper it replaced. Unpacking it as a pair shipped broken in
            # v0.12.0 and v0.13.0.
            path = file_dialogs.open_file(
                self, "Open Project", start, "Nocturne project (*.nocturne)")
            if not path:
                return
        # Load OFF the UI thread. A 2 GB project takes long enough that a frozen
        # window is indistinguishable from a crash — the same symptom as the
        # dialog bug that once cost a session. Saving already worked this way;
        # loading, the slower half, did not.
        load = self._load_project_fn or load_project   # captured HERE, on the UI
        self._open_seq += 1                  # thread: the worker reads at an unknown
        seq = self._open_seq                 # moment, by which time self may have moved
        # Loaded into a folder of its own, NOT the live cache: the live cache
        # holds the current picture's states until the swap, and loading into
        # it overwrote them — a failed or slow load left peek, undo and Cmd-S
        # reading the OTHER bundle's pixels (review 2026-10-06).
        staging = os.path.join(self._staging_dir(), f"p{seq}")
        progress = self._load_signals.progress

        def work():
            token = current_token()
            try:
                loaded = load(path, staging, on_progress=lambda d, t: progress.emit(d, t))
                if token is not None:
                    token.check()
            except NewerVersionError:
                _remove_quietly(staging)
                return _NEWER_VERSION    # not an error path: it has its own message
            except BaseException:
                _remove_quietly(staging)
                raise
            return loaded

        def on_result(loaded) -> None:
            if seq != self._open_seq:
                # A later Open Project superseded this one. The generation guard
                # cannot catch this: it only bumps when a load COMMITS, so two
                # in-flight loads both look current and the first to finish would
                # win — the opposite of what the user last asked for.
                _remove_quietly(staging)
                return
            if loaded is _NEWER_VERSION:
                self._show_warning("This project was made by a newer version of "
                                   "Nocturne — update the app to open it.")
                return
            if not loaded.project.files_present():
                _remove_quietly(staging)
                self._show_warning("Could not open project: its working files "
                                   "disappeared while it loaded. Try again.")
                return
            self._apply_loaded_project(path, loaded, staging)

        self._run_busy(work, on_result, "Opening project…", "Could not open project")

    def _apply_loaded_project(self, path: str, loaded, staging: str | None = None) -> None:
        """Commit a loaded bundle. Reached only on success, so every failure —
        cancelled dialog, newer version, unreadable file — still leaves the
        current workspace and any in-flight op untouched."""
        had_image = self.project is not None     # read before it is replaced
        self._swap_workspace()
        # Only now is the live cache free: the old picture's states go (all of
        # them — a shorter history would leave its higher indices behind) and
        # the loaded ones move in from staging.
        try:
            self._clear_cache()
            loaded.project.relocate(self._cache_dir)
        except OSError as exc:
            # Mid-move, the old picture is gone and the new one half here: no
            # workspace can be built on that. Land where Close Project does.
            if staging is not None:
                _remove_quietly(staging)
            self.project = None
            self._land_on_start_page()
            self._clear_cache()
            self._prune_staged()
            self._show_warning(f"Could not open project: {exc}")
            return
        if staging is not None:
            _remove_quietly(staging)    # what is left: states past a jump_back
        self.project = loaded.project
        self._reset_step_lines()
        self._source_label = loaded.source_label
        # Restored, not recomputed: the current state is mid-edit, so measuring
        # it now would bake this session's own clipping into the baseline and
        # permanently silence the warning.
        self._clip_baseline = loaded.clip_baseline
        # Not in the bundle, so rebuilt from the IMPORT (state 0) exactly as
        # open measured it — never from the current, mid-edit state, and never
        # the previous image's. Without it a reopened already-crushed import
        # went amber while its tooltip said the damage predated the user.
        self._structural_baseline = None
        if loaded.clip_baseline is not None and not self.project.is_linear_at(0):
            self._structural_baseline = _structural_baseline_of(self.project.state_at(0))
        self._saved_app_version = loaded.saved_app_version
        self._project_path = path
        self._dirty = False
        self._update_title()
        self._restore_solve_state(loaded.solve_state)
        self._center_stack.setCurrentWidget(self.image_view)
        self._hold_paint = True     # one paint, at the end — see open_image
        try:
            self._park_on_import()
            self._show_chrome(True)  # reveal stepper + panel now there's an image
            self._clear_warning()
            if had_image:           # as in open_image: the first open keeps the welcome log
                self.activity.clear()
            h, w = self.project.current().data.shape[:2]
            self.log_panel.append_entry(
                format_log_entry(f"Opened project {os.path.basename(path)}", "", None, dims=(w, h))
            )
            entries = self.project.entries()
            self._navigate_to_step(entries[-1][0] if entries else None)   # land on the restored step
            self._rebuild_panel()
        finally:
            self._hold_paint = False
        self._refresh()
        self.settings.last_project_dir = os.path.dirname(path)
        add_recent_project(self.settings, path)
        save_settings(self.settings, self._settings_path)
        self._prune_staged()      # what a superseded open left; ours has just moved

    def _solve_state_dict(self) -> dict | None:
        """Serialize the current plate-solve (if any) to JSON-safe data: the WCS
        header as a plain dict, plus the catalogue objects found in-frame. None
        if unsolved — nothing to persist."""
        if not self._solve:
            return None
        _sig, res, objs = self._solve
        from dataclasses import asdict
        # r_px is derived (recomputed on restore), and Nocturne <= 0.53 builds
        # CatalogObject(**o): an unknown key there is a TypeError that silently
        # drops the whole solve. So the saved shape stays the old one.
        return {
            "wcs": dict(res.wcs.to_header()) if res.wcs is not None else None,
            "objects": [{k: v for k, v in asdict(o).items() if k != "r_px"} for o in objs],
            # The framing the solve fits, or None when it no longer fitted at
            # save time. Without it a stale solve came back valid on reopen.
            # An unknown key to older builds, which read only the two above.
            "frame": self._solve_frame() if _sig == self._solve_sig() else None,
        }

    def _solve_frame(self) -> dict:
        """The current framing in a form that survives a save and reopen.

        Not `_solve_sig()` itself: its geometry options are reprs of whatever
        the history holds — a live CropParams before saving, the manifest's
        JSON after reopening — so the same framing would never compare equal.
        Each option goes through the serialisation the bundle itself uses."""
        from ..history.project_store import _ensure_serialized, _stage_for
        h, w = self.project.current().data.shape[:2]
        geo = [[n, _ensure_serialized(_stage_for(n), o)]
               for n, o in self.project.entries() if n in GEOMETRY_NAMES]
        return {"shape": [int(h), int(w)], "geometry": geo}

    def _saved_solve_fits(self, d: dict, wcs) -> bool:
        """Whether a saved solve fits the picture it is being restored onto.

        A bundle that recorded its frame is compared with the current one.
        One saved before that (no "frame" key) is judged by its reference
        pixel: ASTAP always puts CRPIX at the centre of the frame it solved —
        measured on every saved solve in his projects, 2026-10-18 — so a CRPIX
        more than a pixel off this frame's centre was solved on another frame.
        That alone catches M45_drizzle.nocturne (solved uncropped, saved
        cropped). It cannot see a flip, or a rotation of a square frame — both
        keep the centre — so such a bundle is not trusted at all: its solve
        may be the mirrored one."""
        if "frame" in d:
            saved = d["frame"]
            if not isinstance(saved, dict):
                return False

            def canon(x):
                return json.dumps(x, sort_keys=True, default=str)
            return canon(saved) == canon(self._solve_frame())
        if any(n in ("Rotate", "Flip H", "Flip V") for n, _ in self.project.entries()):
            return False
        h, w = self.project.current().data.shape[:2]
        cx, cy = (float(v) for v in wcs.wcs.crpix)
        return abs(cx - (w + 1) / 2) <= 1.0 and abs(cy - (h + 1) / 2) <= 1.0

    def _restore_solve_state(self, d: dict | None) -> None:
        """Best-effort rebuild of self._solve from a saved solve-state dict. Kept
        deliberately contained: any failure here just leaves the project without
        a live solve (re-solve to re-annotate) — it must never break opening the
        project's image itself."""
        self._solve = None
        self._turned_solves = {}   # a new solve: no turned copies of the old one
        self._solve_freshness = None
        self._solve_elapsed = 0.0
        if not d or not d.get("wcs"):
            return
        try:
            from astropy.io import fits
            from ..core.catalog import CatalogObject
            from ..tools.astap import ASTAP
            header = fits.Header(d["wcs"])
            res = ASTAP._build(header)   # rebuilds WCS + solved fields from the header
            if res is None:
                return
            objs = [_restored_object(o, res.wcs) for o in (d.get("objects") or [])]
            # Kept even when it no longer fits, as a solve made before a crop
            # is kept: the panel then says it is out of date.
            sig = self._solve_sig() if self._saved_solve_fits(d, res.wcs) else _STALE_SOLVE_SIG
            self._solve = (sig, res, objs)
            self._turned_solves = {}   # a new solve: no turned copies of the old one
            self._solve_freshness = "cached"   # a restored solution, not a fresh solve
        except Exception:
            self._solve = None   # degrade to "re-solve to re-annotate" — never raise
            self._solve_freshness = None
            return
        try:
            self._refresh_corrected_target(objs)
        except Exception:
            pass   # a stale target name is cosmetic; it must not cost a valid restored solve

    def _refresh_corrected_target(self, objs) -> None:
        """A saved target naming an object whose catalogue name was since
        corrected ("IC 434 · Flame Nebula") is recomputed from the restored
        objects, or the Share plate keeps the wrong name. Any other saved
        target is the user's record of that solve and stays as it was."""
        from ..core.catalog import identify_target, identify_target_parts, name_correction
        pos = self.project.position
        meta = self.project.meta_at(pos)
        desig = str(meta.get("target_designation") or "").strip()
        if not desig:
            desig = str(meta.get("target_solved") or "").split(" · ")[0].strip()
        if not desig or name_correction(desig) is None:
            return
        shape = self.project.shape_at(pos)[:2]
        name = identify_target(objs, shape)
        d, c = identify_target_parts(objs, shape)
        self.project.set_current_metadata("target_solved", name)
        self.project.set_current_metadata("target_designation", d)
        self.project.set_current_metadata("target_common", c)

    # --- apply a processing stage ---
    def _step_for(self, stage_id: str):
        return make_step(stage_id, self.settings,
                         bg_runner=self._bg_runner, rc_runner=self._rc_runner)

    @staticmethod
    def _leading_kept(entries, keep_names) -> int:
        """Length of the leading contiguous run of entries whose name is in
        keep_names. Prefix-safe: jump_back keeps a prefix, so we must count a
        prefix, not a total (geometry ops can append after processing ops)."""
        n = 0
        for name, _ in entries:
            if name in keep_names:
                n += 1
            else:
                break
        return n

    @staticmethod
    def _trailing_kept(entries, drop_names) -> int:
        """Length once a trailing contiguous run of drop_names is removed.

        Mirrors _leading_kept (drop a suffix here instead of keeping a prefix):
        Enhancements appends one entry per tap, so "reset this step" means
        peeling taps off the end, not truncating to a fixed index."""
        n = len(entries)
        for name, _ in reversed(entries):
            if name in drop_names:
                n -= 1
            else:
                break
        return n

    # Step id -> the attribute holding its uncommitted preview values. These
    # slots already exist, one per live-preview step; this maps them rather
    # than replacing them, so the ten steps stay independently revertable.
    _PENDING_SLOTS = {
        "tint": "_tint_pending",
        "remove_green": "_rg_pending",
        "levels": "_levels_pending",
        "stretch": "_stretch_pending",
        "saturation": "_sat_pending",
        "recover_core": "_recover_pending",
        "curves": "_curve_pending",
        "green_fringe": "_fringe_pending",
        "local_contrast": "_lc_pending",
        "star_reduction": "_sr_pending",
    }
    # Which of those previews live on each STAGE's panel. Stage ids and step ids
    # are different vocabularies: "tint" is a step with no stage of its own —
    # it is a control on the Color panel — so keying the slots by stage id
    # alone left Color with no coverage for it at all. Every other stage
    # (including "remove_green", now its own stage) shares its step's id, so
    # this mapping only needs the one exception.
    _STAGE_PREVIEWS = {"color": ("tint",)}

    def _clear_pending(self, step_id: str, applied_option: str | None = None,
                       *, panel=None, preview=_UNSET, engine=_UNSET) -> None:
        """Forget what a step's controls were holding, because it just became the
        commit: the preview slot, and the level buttons' baseline when one applies.

        One helper rather than a copy per commit path. There are six of them —
        apply_current plus the five steps that commit their own cached result —
        and the clear lived in only apply_current, so Saturation said "Not
        applied yet" from the instant it was applied.

        `panel` defaults to whatever is current, but apply_current's async
        path passes the panel it captured when Apply was pressed: its
        on_result can land after the user has navigated on (this task's own
        "Apply and continue" defers the move until it does, and a Cancel or a
        workspace swap can change the panel too), and the
        baseline belongs to the panel that showed the option, not whichever
        one happens to be on screen when the worker returns.

        The committed preview value also becomes the panel's `neutral_option`:
        "where you found it" is now what was just applied (see
        `_slot_is_the_commit`). `preview` is that value as it was when Apply was
        PRESSED, for the async path; by default the slot as it stands now.
        """
        slot = self._PENDING_SLOTS.get(step_id)
        target = panel if panel is not None else self._panel
        if target is not None and not shiboken6.isValid(target):
            # The user left the step while its run was on the worker, so the
            # captured panel is already deleted — touching its dropdown raised
            # "QComboBox already deleted" and skipped the refresh. Its baselines
            # die with it (a revisit builds a fresh panel); the slot still clears.
            target = None
        if slot is not None:
            current = getattr(self, slot, None)
            if preview is _UNSET:
                preview = current
            # What was pressed is now the commit, so it is "where you found
            # it" whatever the slider did meanwhile — left at the build value,
            # a slider dragged back there mid-run would read as not pending.
            if preview is not None and target is not None and hasattr(target, "neutral_option"):
                target.neutral_option = preview
            # The slot clears only if it still holds what was pressed. A
            # slider moved while the run was on the worker is new work:
            # clearing it showed the step as applied with the slider at a
            # value never committed (audit 2026-10-05, finding 4).
            if _same_option(current, preview):
                setattr(self, slot, None)
        if applied_option is not None and getattr(target, "option_box", None) is not None:
            target.option_baseline = applied_option
        if getattr(target, "engine_box", None) is not None:
            # As PRESSED, like `applied_option`: the box stays live during a
            # minutes-long GraXpert run, and a switch made meanwhile is new
            # work, not what was committed (review 2026-09-29).
            target.engine_baseline = (target.engine_box.currentText()
                                      if engine is _UNSET else engine)
        if step_id == "stretch":
            # Which Import choice this stretch was made under — see
            # _stretch_linked_for_panel.
            self._view_linked_at_stretch = self._view_linked
        if step_id == "color" and getattr(target, "method_box", None) is not None:
            # Color's method choice has no PENDING_SLOTS entry of its own — the
            # dropdown IS its own baseline, exactly like a compute stage's
            # option_box (see _has_pending) — so a successful Apply Color has
            # to re-baseline it here or the method would read pending forever
            # after committing exactly what it said.
            target.method_baseline = target.method_box.currentText()

    def _process_option_default(self, stage_id: str) -> str:
        """What a process stage's level buttons should READ on arrival.

        The committed option when there is one, so a revisited step reports the
        image it is actually looking at. It used to be `default_option()`
        unconditionally: apply Deconvolution at "strong", navigate away, come
        back, and the box read "medium" over an image with "strong" baked into
        it. The panel misreported its own subject.

        `option_baseline` is taken straight off the box in `build_panel`, so
        seeding this correctly also stops a revisited stage reading as pending
        on arrival — which is how the step-commit review found it, as a false
        prompt for a step nobody had touched.

        **Background's "off" is not recoverable here, deliberately.** (No
        button offers it since 2026-11-14; old projects still carry it.) It records no history entry (see `apply_current`), so
        `_committed_option` cannot tell "off" from "never applied", and both
        land on the step's default of "strong". Reading the history the other
        way — no entry therefore "off" — is worse: it is right for the user who
        chose "off" and wrong for every freshly-opened image, and it would also
        make a never-applied Background read `applied` instead of the green
        `not_run` that says "this step needs pressing". One stage after one
        choice keeps a stale reading; the other process stages, after every
        commit, no longer do.

        Noise Reduction commits `{"engine", "level"}`; the
        box shows the level (the engine box is seeded by
        `_denoise_engine_label`). Reading only a bare string left a revisited
        "strong" showing "medium" (final review I1).
        """
        step = self._step_for(stage_id)
        committed = self._committed_option(stage_id)
        if is_painted(committed):
            # A painted Background records {"method", "amount", ...}: the
            # amount IS the light/strong the buttons show.
            committed = committed.get("amount")
        elif isinstance(committed, dict):
            committed = committed.get("level")
        if isinstance(committed, str) and committed in step.options():
            return committed
        return step.default_option()

    def _missing_nr_choice(self, installed: dict) -> tuple[str, str] | None:
        """(label, engine) for a committed Nocturne NR model that is no longer
        offered, else None."""
        committed = self._committed_option("noise_sharpen")
        engine = committed.get("engine") if isinstance(committed, dict) else None
        if (isinstance(engine, str) and engine.startswith(nr_models.PREFIX)
                and engine not in installed.values()):
            mid = engine[len(nr_models.PREFIX):]
            state = "could not start" if nr_models.start_failure(mid) else "not installed"
            return (f"Nocturne NR — {mid} ({state})", engine)
        return None

    def _denoise_engine_label(self, stage_id: str, choices, nr_engines=None) -> str | None:
        """The engine box entry that re-commits this step's committed engine,
        so a revisited Noise Reduction shows what it ran with.
        None when there is no such entry (the box then keeps its first entry,
        and Apply stays live because the two no longer match)."""
        committed = self._committed_option(stage_id)
        if not choices or not isinstance(committed, dict):
            return None
        engine = committed.get("engine")
        for label, nr_engine in (nr_engines or {}).items():
            if engine == nr_engine:
                return label
        # "free" (recorded by Auto Enhance) is the built-in denoise; only the
        # no-external-tool box names that as an entry.
        if engine == "free":
            return DEFAULT_BUILTIN if DEFAULT_BUILTIN in choices else None
        if engine == self.settings.denoise_engine:
            for default in (DEFAULT_ENGINE, DEFAULT_BUILTIN):
                if default in choices:
                    return default
        label = {"graxpert": "GraXpert", "rcastro": NOISEX_CHOICE}.get(engine)
        return label if label in choices else None

    def _committed_option(self, stage_id: str) -> object | None:
        """The option recorded by this stage's last commit, or None if it has
        never been applied to this image."""
        name = STEP_NAME.get(stage_id)
        if name is None or self.project is None:
            return None
        for entry_name, option in reversed(self.project.entries()):
            if entry_name == name:
                # Noise Reduction records what RAN beside what was chosen;
                # every reader here compares with the panel, which only chooses.
                # Colour's "ran" is kept: _colour_calibration_name asks for it, and the
                # one comparison (_colour_matches_commit) drops it itself.
                return option if stage_id == "color" else strip_ran(option)
        return None

    def _has_pending(self) -> bool:
        """Do the current step's controls describe something the committed image
        does not reflect?

        Two shapes, one meaning. A live-preview step is pending when it holds
        preview values that were never committed. A compute step has no preview,
        so nothing is at risk — but a changed dropdown is an intent the app has
        not honoured, and Next would drop it silently.

        The dropdown is measured against the panel's own baseline, not against
        the committed history: the history cannot answer "has this moved since
        the last commit". Noise Reduction commits a dict, Background "off"
        commits nothing at all, and a rebuilt panel starts at the step default —
        each of which read permanently pending against their own commit.
        """
        return bool(self._pending_sources())

    def _pending_sources(self) -> frozenset:
        """Which independent unapplied things this step is holding, by name.

        `_has_pending` asks "any?"; this answers "which?" (Colour holds two:
        the method and the tint). No longer the progress measure for a
        deferred "Apply and continue" — a never-run calibration is not a
        source here, so the set cannot show it landing; `_resume_apply_run`
        checks the history instead (R12).
        """
        if self.project is None:
            return frozenset()
        sid = self.current_stage_id()
        previews = [p for p in self._STAGE_PREVIEWS.get(sid, (sid,))
                    if p in self._PENDING_SLOTS]
        out = {p for p in previews
               if getattr(self, self._PENDING_SLOTS[p], None) is not None
               and not self._slot_is_the_commit(p, getattr(self, self._PENDING_SLOTS[p]))}
        if sid == "crop":
            # A drawn crop box is uncommitted intent like any slider value, but
            # it lives on the CANVAS rather than in a panel slot, so neither the
            # preview-slot nor the option_box shape below reaches it — and Next
            # discarded it in silence. Found by Andreas testing, 2026-09-12.
            #
            # The rule is not new: `_on_crop_dismiss` already draws exactly this
            # line for the click-away gesture — "a fresh, untouched box has no
            # work to lose, so it dismisses silently". Same question, same
            # answer; this wires it to navigation too.
            if (self.image_view.crop_box_visible()
                    and self.image_view.crop_box_modified()):
                out.add("crop_box")
        elif sid == "color":
            if self._color_method_pending():
                out.add("method")
        elif not previews and self._option_box_pending(sid):
            # A live-preview stage is answered by its slot alone: its panel has
            # no option_box to compare, and consulting one would read a
            # neighbour's baseline.
            out.add("option")
        # Half of what Apply commits on these steps, with no slot or option
        # box of its own: switched after an apply, Apply lit and Next dropped
        # the switch without asking (TODO, piece 2 follow-ups).
        panel = self._panel
        engine = getattr(panel, "engine_box", None)
        if (engine is not None and isinstance(getattr(panel, "engine_baseline", None), str)
                and engine.currentText() != panel.engine_baseline):
            out.add("engine")
        if hasattr(panel, "linked_baseline"):
            # Against what Stretch COMMITTED when it has: the choice is made
            # on Import, so the panel is often built already holding the new
            # linkage and "as found" would miss exactly that case.
            committed = self._committed_option(sid)
            reference = (committed.get("linked") if isinstance(committed, dict)
                         else panel.linked_baseline)
            if (isinstance(reference, bool)
                    and bool(getattr(panel, "stretch_linked", True)) != reference):
                out.add("linkage")
        return frozenset(out)

    def _slot_is_the_commit(self, step_id: str, value) -> bool:
        """Does this preview value describe no change the user has to decide about?

        Two ways to be nothing. It matches what this step already committed, or
        it matches what the controls read when the panel was BUILT — put a
        slider back where you found it and there is nothing to apply.

        The second half is the one that matters in practice, and the first
        version of this shipped without it. Andreas found it on nine steps at
        once: "the user might want to move the slider but then decides that they
        dont want what it does so they move the slider back to its default
        position and then the apply button stays green." Worse, Next then asked
        him to choose between Cancel and Discard over a change that did not
        exist. A test here had actually PINNED that behaviour, on the reasoning
        that staying pending is the safe direction — which is true of a value
        that might be work, and false of one that is provably the starting
        point.

        Still conservative where it cannot tell: Levels records the string
        "auto" for values it derived, Curves a list of points, Colour's tint a
        pair. Anything `_same_option` cannot call equal stays pending, because
        a needless prompt is a nuisance and a missed one is lost work.

        "Where you found it" is the panel as BUILT or as last COMMITTED in this
        visit: `_clear_pending` moves `neutral_option` to the committed value.
        So Recover Core applied at 0.30 and dragged back to 0.00 is an edit
        (spec §4 — pressing Apply would undo the 0.30), while a revisited step,
        rebuilt at its defaults, nudged and put back, is still nothing.
        """
        if step_id == "curves":
            # The slot holds only the RGB points, but Apply commits the whole
            # matrix: a G curve set in the large editor left the slot equal to
            # its neutral and read as nothing, so leaving the step lost it
            # unasked (review 2026-10-05). Compare what Apply would commit with
            # what is committed — the panel is always built showing that.
            return _same_option(self._curve_option(value),
                                normalize_curves(self._committed_option("curves")))
        if step_id == "stretch" and self._stretch_is_older_version():
            # An old project's stretch replays in the version it recorded, but
            # the live preview renders the CURRENT version: same amount, a
            # different picture (37 levels on the review's fixture). Once the
            # preview has been rendered it is not the commit, so it is pending
            # and Apply upgrades it; arriving without touching renders nothing
            # and still shows the committed image (review 2026-10-11, I-1).
            return False
        if step_id == "levels":
            # By meaning, as in _controls_match_commit. A version-1 "auto"
            # commit (an older project) never equals a rendered version-2
            # preview, so pressing Auto there is pending and Apply upgrades it
            # — Stretch's older-version rule, which falls out of the version
            # being part of the option. Arriving renders nothing and leaves
            # the committed picture on screen.
            neutral = getattr(self._panel, "neutral_option", None)
            if neutral is not None and _same_levels(neutral, value):
                return True
            committed = self._committed_option(step_id)
            return committed is not None and _same_levels(committed, value)
        neutral = getattr(self._panel, "neutral_option", None)
        if neutral is not None and _same_option(neutral, value):
            return True
        committed = self._committed_option(step_id)
        if committed is None:
            return False        # never applied here: nothing to match
        if step_id == "stretch" and isinstance(value, (int, float)):
            # The slot holds the slider's amount; Apply commits the whole option
            # ({"amount", "linked", "version"}). Compare what Apply WOULD commit,
            # as Curves does above — a bare amount never equals a dict, so a
            # slider put back on the applied value stayed pending.
            from ..steps.stretch_step import new_stretch_option
            value = new_stretch_option(
                float(value), bool(getattr(self._panel, "stretch_linked", True)))
        return _same_option(committed, value)

    def _stretch_is_older_version(self) -> bool:
        """Was the committed Stretch made with an older stretch version than the
        one a new Apply would use (autostretch.STRETCH_VERSION)?"""
        from ..core import autostretch
        from ..steps.stretch_step import parse_stretch_version
        committed = self._committed_option("stretch")
        if committed is None:
            return False
        return parse_stretch_version(committed) != autostretch.STRETCH_VERSION

    def _color_method_pending(self) -> bool:
        """Whether Color's method dropdown differs from what was committed.

        Its own predicate because two places need the same answer: `_has_pending`
        above, and `_pending_apply_targets`, which must offer "Apply Color" when
        the method is the ONLY pending thing and refuse it when a tint is also
        waiting. Two readings of one fact would drift.

        The choice lives on `method_box`, not `option_box`, and has no preview
        slot of its own because nothing renders live for it — so it never
        reached the option_box fallback, and method changes went completely
        uncovered on one of sixteen stages.
        """
        method_box = getattr(self._panel, "method_box", None)
        baseline = getattr(self._panel, "method_baseline", None)
        if method_box is None or not isinstance(baseline, str):
            return False
        return method_box.currentText() != baseline

    def _option_box_pending(self, sid: str) -> bool:
        """The level-vs-baseline comparison the compute stages use."""
        box = getattr(self._panel, "option_box", None)
        baseline = getattr(self._panel, "option_baseline", None)
        if box is None or not isinstance(baseline, str):
            # A permanent net, not the mechanism: when no comparison is possible
            # the answer is "not pending". The costs are asymmetric — a lost
            # prompt is a rare missed safeguard, a false one nags on every
            # single navigation.
            return False
        return box.currentText() != baseline

    def _step_state(self, sid: str) -> str:
        """The ONE decision of what Apply says on step `sid` (spec §4) — one of
        apply_button.STATES. Panels only render it.

        Green means "pressing this will change your image": `pending` (the
        controls differ from what this step has applied) and `not_run` (never
        applied, and pressing would do something). `no_change` is a step whose
        untouched panel is a proven no-op (NOOP_AT_DEFAULT) with nothing
        committed — disabled, so no Δ0.0% step is ever recorded. A step with a
        commit is never `no_change`: dragged back to the no-op value it is
        `pending` (see `_slot_is_the_commit`), otherwise it is `applied`.

        `applied` says what the image holds, not that pressing is pointless:
        the button is off only when `_controls_match_commit` also verifies the
        controls ARE that commit (`_sync_step_controls`; ruling R13). The
        pending check behind the colour cannot see every control (the engine
        box, a revisited panel at its defaults), and letting it disable Apply
        blocked real edits (final review C1).

        `pending` is asked of the current step only: its controls are the only
        ones that exist.
        """
        if self._busy:
            return "busy"
        if sid == self.current_stage_id() and self._has_pending():
            return "pending"
        if (sid == "crop" and sid == self.current_stage_id()
                and self.image_view.crop_box_visible()
                and not self._crop_box_is_full_frame()
                and self._step_has_commit(sid)):
            # A shown box that is not the whole frame proposes a crop the
            # image does not hold: every crop-stage commit (Crop, Rotate,
            # Flip) leaves the CURRENT image's frame as what was committed.
            # Not a Next prompt — an untouched fresh box still has no work to
            # lose (`_pending_sources`) — but Apply is live and green.
            return "pending"
        if (sid == "crop" and sid == self.current_stage_id()
                and self._chosen_preset is not None and self.project is not None):
            # A chosen preset is work Apply will do, box or no box.
            return "not_run"
        # load/export have no Apply and no place in the truncation order.
        if sid not in ("load", "export") and self._step_has_commit(sid):
            return "applied"
        if sid in NOOP_AT_DEFAULT or (sid == "crop" and self._crop_box_is_full_frame()):
            return "no_change"
        return "not_run"

    def _controls_match_commit(self, sid: str) -> bool:
        """Do step `sid`'s controls VERIFIABLY describe exactly what it last
        committed? The one reason an `applied` Apply may be switched off
        (Andreas, 2026-09-25 23:27: no silent identical re-run).

        True only on a positive, complete match (ruling R13): the value
        compared is what a press would commit — `panel.commit_option`, the
        very callable the Apply sends, so it covers every control that feeds
        the commit (engine, linked/unlinked, both Saturation sliders…) — plus
        the two inputs MainWindow adds at commit time (Levels' Auto flag, the
        Curves matrix). Anything it cannot read or compare answers False, and
        the button stays live: failing open costs at most an identical re-run,
        failing closed blocks an edit.
        """
        if self.project is None or sid != self.current_stage_id():
            return False
        panel = self._panel
        if sid == "crop":
            # Crop records no bounds, but none are needed: in the CURRENT
            # image's coordinates every crop-stage commit is the whole frame.
            # With no box shown there is no proposal at all, and a full-frame
            # box makes `_apply_crop` return without committing.
            return (not self.image_view.crop_box_visible()
                    or self._crop_box_is_full_frame())
        if sid == "color":
            return self._colour_matches_commit()
        read = getattr(panel, "commit_option", None)
        committed = self._committed_option(sid)
        if read is None or committed is None:
            return False
        try:
            current = read()
            if sid == "levels":
                # What apply_current commits; compared by meaning, so a legacy
                # (b, g, w) commit matches today's dict and a version-1 "auto"
                # does not match a version-2 one (it derives another black).
                p = parse_levels_option(committed)
                if p.auto and p.version != AUTO_VERSION and not self._levels_auto:
                    # An older Auto is shown as the numbers it produced (see
                    # _seed_levels); untouched, those ARE the commit.
                    seeded = getattr(panel, "levels_v1_seed", None)
                    return seeded is not None and _same_levels(current, seeded)
                return _same_levels(self._levels_commit_option(current), committed)
            elif sid == "curves":
                current = self._curve_option(current)
        except Exception:                       # pragma: no cover - defensive
            return False
        return _same_option(current, committed)

    def _colour_matches_commit(self) -> bool:
        """Colour commits two entries: the calibration ("Color") and, after
        it, an optional "Colour Tint". Verified only when the method box
        equals the last calibration AND the tint sliders equal the tint
        committed after it — or read zero, the untinted image, when none was.
        A tint with no calibration under it is not a match: the one Apply
        would run the calibration."""
        panel = self._panel
        read = getattr(panel, "commit_option", None)
        if read is None or not hasattr(panel, "tint_slider"):
            return False
        tail = self.project.entries()[self._truncation_target("color"):]
        calibrations = [i for i, (n, _) in enumerate(tail) if n == STEP_NAME["color"]]
        if not calibrations:
            return False
        at = calibrations[-1]
        committed = tail[at][1]
        if isinstance(committed, dict):
            # A reopened project (and Auto Enhance) records the serialized
            # dict, which never equals the panel's ColorSettings.
            from ..recipe import deserialize_option
            committed = deserialize_option("color", committed)
        if isinstance(committed, ColorSettings):
            # The outcome (fell back, what ran, at which version) is not a
            # control: a fallen-back calibration still matches the dropdown
            # that asked for it, or Apply would read "changes not applied" for
            # ever after one.
            import dataclasses
            committed = dataclasses.replace(committed, fell_back=False,
                                            stepped_aside=False, ran="", version=0,
                                            star_fallback="")
        if not _same_option(read(), committed):
            return False
        tints = [opt for n, opt in tail[at + 1:] if n == STEP_NAME["tint"]]
        committed_tint = tints[-1] if tints else (0.0, 0.0)
        current_tint = (panel.tint_slider.value() / 100.0,
                        panel.temp_slider.value() / 100.0)
        return _same_option(current_tint, committed_tint)

    def _crop_box_is_full_frame(self) -> bool:
        """A shown, untouched crop box covering the whole frame: Apply Crop
        returns without committing (`_apply_crop`), so there is nothing to do.
        The fresh box is the detected content bounds, which on a clean frame
        IS the full frame.

        Measured against the canvas's own size, not `project.current()`: that
        reads the whole frame back from disk (~100 MB at 3840×2160), and this
        runs on every state sync while a box is shown or dragged."""
        if (self.project is None or self.current_stage_id() != "crop"
                or not self.image_view.crop_box_visible()):
            return False
        w, h = self.image_view.image_size()
        return self.image_view.crop_bounds() == (0, h, 0, w)

    def _sync_step_controls(self) -> None:
        """One place that makes the step's own controls agree with its state:
        Apply renders `_step_state`, Reset step is live when there is something
        of this step's to take back."""
        pending = self._has_pending()
        sid = self.current_stage_id()
        # The visual stretch picker is only meaningful on data that has not been
        # stretched yet — it renders six stretches of the current image, and
        # offering that on an already-stretched frame would silently stretch it
        # twice. Gated HERE rather than in the panel because `apply_enabled`,
        # which build_panel does get, is about tool availability and stays True
        # after a commit; the panel has no way to know the image is linear.
        visual = getattr(self._panel, "visual_btn", None)
        if visual is not None:
            visual.setEnabled(  # is_linear_at: one boolean without the pixels
                self.project is not None
                and self.project.is_linear_at(self.project.position))
        if getattr(self._panel, "export_btn", None) is not None:
            self._show_export_done()
        linkage_note = getattr(self._panel, "linkage_note", None)
        if linkage_note is not None:
            from .step_panels import stretch_description
            linkage_note.setText(stretch_description(
                bool(getattr(self._panel, "stretch_linked", True))))
        spcc_note = getattr(self._panel, "spcc_note", None)
        if spcc_note is not None:
            # Only while Unlinked is still a choice: once committed, the
            # calibration is already gone and the log says so instead.
            committed = self._committed_option("stretch")
            # Visual stretch is off once the image is stretched — reached by
            # switching Import after a Linked commit — so name the switch
            # that still works (review 2026-09-30).
            fix = ("choose Linked in Visual stretch" if visual is not None
                   and visual.isEnabled() else "switch Import back to Linked")
            what = ("star balance" if self._colour_calibration_name() == "star balance"
                    else "photometric colour calibration (SPCC)")
            spcc_note.setText(f"Unlinked will discard your {what}. To keep it, {fix}.")
            spcc_note.setVisible(
                not getattr(self._panel, "stretch_linked", True)
                and self._spcc_was_applied()
                and not (isinstance(committed, dict)
                         and committed.get("linked") is False))
        self._sync_split_readiness(sid)
        gallery_sync = getattr(self._panel, "gallery_sync", None)
        if gallery_sync is not None:
            gallery_sync(self._gallery_ready())   # swept below if busy
        wall_sync = getattr(self._panel, "wall_sync", None)
        if wall_sync is not None:
            wall_sync()          # re-derived, then swept below if busy
        if sid == "crop":
            self._sync_crop_preset()     # before set_state, which narrows its enabling
        apply_btn = getattr(self._panel, "apply_btn", None)
        if isinstance(apply_btn, ApplyButton):
            state = self._step_state(sid)
            apply_btn.set_state(state, unchanged=(
                state == "applied" and self._controls_match_commit(sid)))
        reset_btn = getattr(self._panel, "reset_step_btn", None)
        if reset_btn is not None:
            # NOT `_committed_option(sid) is not None`: that reads STEP_NAME,
            # which has no entry for "crop" or "enhancements" (they are
            # stepper stages, not PROCESSING_ORDER steps), so it would read
            # permanently None and leave the button dead on both of them even
            # after a real crop or a real tap.
            #
            # NOT `_truncation_target(sid) < len(entries)` either — that
            # answers "would truncating change anything", which is true
            # whenever LATER steps hold real work, not just when THIS step
            # does. On [Stretch, Curves], sitting on Levels (never applied),
            # that reading truncation target is < len(entries) because Curves
            # is there to discard — so Reset would sit enabled on a step that
            # holds nothing of its own, and pressing it would silently eat
            # Curves. The tail past the truncation point has to actually
            # contain one of THIS step's own names.
            reset_btn.setEnabled(pending or self._step_has_commit(sid))
        self._sync_preset_action()
        self._sync_next_light()
        if self._busy:
            # Anything above may have switched a control on, and a panel built
            # while busy ends here: sweep again. close() only adds.
            self._panel_gate.close(self._panel, self._side.action_slot)

    def _sync_split_readiness(self, sid: str) -> None:
        """The star steps' slider and Apply are live only when their split is
        ready AND nothing is running. Split callbacks used to switch them on
        themselves, and the FIRST of two splits landing lit them while the
        second still ran — an Apply that then silently did nothing (audit C/E).
        Before Apply's set_state, which narrows whatever this allows."""
        idle = not self._busy and self.project is not None
        panel = self._panel
        if sid == "green_fringe" and hasattr(panel, "fringe_status"):
            on = idle and self._fringe_ready and bool(self._fringe_layers)
            panel.apply_btn.setEnabled(on)
            if hasattr(panel, "fringe_slider"):
                panel.fringe_slider.setEnabled(on)
        elif sid == "star_reduction" and hasattr(panel, "sr_slider"):
            on = idle and self._sr_ready
            panel.sr_slider.setEnabled(on)
            panel.apply_btn.setEnabled(on)
        elif sid == "saturation" and hasattr(panel, "neb_slider"):
            # Lazy: no split is needed to move it, only to preview it.
            panel.neb_slider.setEnabled(idle)

    def _next_is_lit(self) -> bool:
        """Is Next the one lit button — the next thing to press? (Andreas,
        2026-09-26, D2.) Yes when the step is done: its Apply says `applied`
        (verified-unchanged or not — ruling R13's live Apply still has a commit
        and nothing pending) or `no_change`, or the step has no Apply at all
        (Import, Enhancements), or its Apply cannot be pressed (GraXpert not set
        up, Crop before a box is placed) — otherwise nothing would be both lit
        and pressable. No while Apply is green and live (`pending`, `not_run`),
        and never while Next is off: busy, or the last step (Export)."""
        if self._busy or not self._has_next():
            return False
        btn = getattr(self._panel, "apply_btn", None)
        if not isinstance(btn, ApplyButton) or not btn.isEnabled():
            return True
        return self._step_state(self.current_stage_id()) in ("applied", "no_change")

    def _sync_next_light(self) -> None:
        """Colour only — never enablement, never geometry: Next is not gated
        by the step's state (the pending prompt is its guard)."""
        lit = "true" if self._next_is_lit() else "false"
        if self._next_btn.property("lit") != lit:
            self._next_btn.setProperty("lit", lit)
            self._next_btn.style().unpolish(self._next_btn)
            self._next_btn.style().polish(self._next_btn)

    def _stretch_preceding(self) -> set:
        """Names of the steps that precede the reveal (stretch) position — the
        predecessors an Apply-Stretch preserves."""
        return names_before("stretch")

    def _step_has_commit(self, step_id: str) -> bool:
        """Is one of this STAGE's own entries actually in history?

        One reading for two callers — the Reset button's enablement and Reset
        itself — so the button cannot offer to remove a commit the action then
        treats as absent, or the other way round. `_reset_step` used to skip the
        question entirely and truncate regardless, which on a never-applied step
        discarded the LATER work and put nothing in its place.
        """
        if self.project is None:
            return False
        tail = self.project.entries()[self._truncation_target(step_id):]
        return any(n in self._stage_own_names(step_id) for n, _ in tail)

    def _truncation_target(self, step_id: str) -> int:
        """The history length this step's commit truncates back to.

        Extracted verbatim from the Apply path so both callers cannot drift —
        the same number decides what Apply discards and what Reset discards.

        `crop` and `enhancements` are stepper stages, not PROCESSING_ORDER
        steps — PROCESSING_ORDER.index would raise ValueError for them (also
        true of `load` and `export`, but those two never call this: neither
        gets a Reset step button). Each needs its own rule rather than the
        preceding-names one below: Crop, Rotate and Flip all append under the
        Crop stage, and it is first in the pipeline, so resetting it means
        discarding the whole history, not truncating to a prefix. Enhancements
        appends one entry per tap with nothing ever able to follow it except
        Trim — Trim is by design a LATE finishing crop appended after the
        tail (see GEOMETRY_NAMES), so a history ending in taps-then-Trim is
        the ordinary path, not an edge case. Walking back over Trim too, not
        just ENHANCE_NAMES, is what keeps the button alive there instead of
        going permanently dead the moment anyone trims. _stage_own_names does
        NOT add Trim to enhancements' own names, so it still shows up as a
        named casualty in the confirm — honest, since resetting the taps
        really does cost you the trim.
        """
        if step_id == "crop":
            return 0
        if step_id == "enhancements":
            # Trim is TRANSPARENT to this walk, not one of the taps. It is a
            # late finishing crop appended after the tail, so taps-then-Trim is
            # the ordinary shape; stopping at it left the button permanently
            # dead the moment anyone trimmed. _stage_own_names deliberately does
            # NOT claim Trim for this stage, so it still appears as a named
            # casualty in the confirm — honest, because resetting the taps does
            # cost you the trim. A finishing Rotate / Flip is the same shape.
            return self._trailing_kept(
                self.project.entries(), set(ENHANCE_NAMES) | {"Trim", ORIENT_NAME})
        preceding = names_before(step_id)
        return self._leading_kept(self.project.entries(), preceding)

    def _stage_own_names(self, step_id: str) -> set:
        """Answers "what can this STAGE's Reset take back?" — every name any
        button on the stage commits under.

        Reset is a stage-wide action: one button on the panel, undoing whatever
        that panel applied. So Crop's stage owns Crop/Rotate/Flip, Enhancements
        owns every tap, and Color owns both "Color" and "Colour Tint" — the
        stage id matches only the first, and without the second Reset reads
        disabled over a real tint-only commit.

        Deliberately NOT the same question as `_commit_own_names`, which asks
        what the PRESSED BUTTON re-commits. Answering that one with this set is
        how Apply Color came to discard a committed tint in silence: the tint is
        this stage's own work, but it is not what Apply Color commits. Keep them
        apart.

        Trim is excluded from crop: it is a distinct, later action, not this
        stage's own edit. Toolbar tools (Narrowband, Colour Balance, Star
        Spikes, Starless Levels) are absent too — no stepper stage owns them, so
        they are always someone else's work.
        """
        if step_id == "crop":
            return {"Crop", "Rotate", "Flip H", "Flip V"}
        if step_id == "enhancements":
            return set(ENHANCE_NAMES)
        if step_id == "color":
            return {"Color", "Colour Tint"}
        name = STEP_NAME.get(step_id)
        return {name} if name else set()

    def _commit_own_names(self, step_id: str) -> set:
        """Answers "what is the pressed Apply button about to re-commit?" — the
        entry name this one commit produces.

        `_confirm_truncation` uses it for the frontier-silence rule: replacing
        your own commit with a new one under the same name costs nothing, so it
        stays silent, while any OTHER name in the discarded tail is work the
        user has to be told about. Every caller of `_truncate_for` passes the
        id of the COMMIT (`color`, `tint`, `remove_green`, `saturation`, …), not
        of the stage, so one name is always the honest answer — see
        `_stage_own_names` for the stage-wide question and why merging the two
        is a silent data loss rather than a tidy-up.

        An id with no STEP_NAME (a stepper stage such as `crop`, were one ever
        routed through here) yields the empty set, so everything in the tail is
        named and the user is asked. Over-asking is the safe direction.
        """
        name = STEP_NAME.get(step_id)
        return {name} if name else set()

    def _display_step_label(self, step_id: str) -> str:
        """Human label for a step id, for dialogs — not `STEP_NAME.get(step_id,
        step_id)`, which falls back to the raw id itself.

        STEP_NAME only covers PROCESSING_ORDER steps. `crop` and `enhancements`
        are stepper stages with a Reset button but no STEP_NAME entry, so that
        raw fallback rendered "Reset crop?" / "Reset enhancements?" — lowercase,
        against the stage labels "Crop" and "Enhancements" — while the log line
        for the same action already used `self._stages[self._stage].label` and
        so read correctly. Look up the stage's own label before giving up.
        """
        name = STEP_NAME.get(step_id)
        if name is not None:
            return name
        stage = next((s for s in self._stages if s.id == step_id), None)
        return stage.label if stage is not None else step_id

    def _ask_truncation(self, names: list[str], step_label: str, verb: str,
                        *, repeat: bool = False, own_work: bool = False) -> bool:
        """Split out so tests can answer it. True means go ahead.

        `repeat` is "this step already has a commit the new one replaces" — the
        only thing that makes "again" true. Without it every first-ever Apply on
        a revisited step asked "Apply Levels again?" about a step never applied.
        `own_work` is "the names ARE this step's own commit", which only Reset at
        the frontier passes: the standard "applied after it" tail rendered as
        "Reset Levels? / This discards Levels, applied after it.", where "it" is
        Levels itself.

        Names the step in the headline. macOS drops a QMessageBox window title
        entirely, so without it the only text on screen is "This discards X,
        applied after it" — and "it" has no antecedent anywhere the user can
        see. The Apply and Reset dialogs were otherwise word for word identical.

        The default is Cancel, held by reference. `buttons()` returns LAYOUT
        order, not insertion order, so `buttons()[-1]` handed the default to the
        DESTRUCTIVE button — Return, or the reflex of hitting the highlighted
        one, irreversibly discarded the named steps (jump_back deletes the
        paths; there is no redo). Same reasoning as _ask_pending above and
        _reset_image below: the safe default is still "change nothing".
        """
        return self._confirm_destructive(
            f"{verb} {step_label} again?" if repeat else f"{verb} {step_label}?",
            f"This discards {_listed(names)}, "
            + ("applied at this step." if own_work else "applied after it."),
            verb)

    def _confirm_destructive(self, headline: str, detail: str, verb: str) -> bool:
        """The one destructive-confirm dialog. True means go ahead.

        The default is Cancel, held BY REFERENCE. `buttons()` returns LAYOUT
        order, not insertion order, so `buttons()[-1]` handed the default to the
        DESTRUCTIVE button — Return, or the reflex of hitting the highlighted
        one, irreversibly discarded the named steps (jump_back deletes the
        paths; there is no redo). That defect reached review because no test
        ever executed the body. It lives in ONE place now so a second caller
        cannot reintroduce it by copying an older shape.
        """
        box = QMessageBox(self)
        box.setWindowTitle(f"{APP_NAME} — {verb}")
        box.setText(headline)
        box.setInformativeText(detail)
        go = box.addButton(verb, QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is go

    def _ask_geometry(self, names: list[str], label: str) -> bool:
        """Rotate / Flip discard ALL processing, and say so in their own words.

        Its own message rather than a flag on `_ask_truncation`: that one's
        "applied after it" is about work that happened later than the step being
        re-applied, and here there is no "after" — re-framing the picture
        invalidates every processing step there is, whenever it was applied.
        Mixing the two readings into one sentence muddled both, which is why
        the step-commit branch deliberately left this path alone.
        """
        return self._confirm_destructive(
            f"{label}?",
            f"This discards {_listed(names)}. Rotating or flipping re-frames "
            "the picture, so the processing has to be done again.",
            label)

    def _confirm_geometry(self, label: str, target: int) -> bool:
        casualties: list[str] = []
        for name, _ in self.project.entries()[target:]:
            if name not in casualties:
                casualties.append(name)
        if not casualties:
            return True
        return self._ask_geometry(casualties, label)

    def _confirm_truncation(self, step_id: str, target: int, verb: str) -> bool:
        """False means the user cancelled and NOTHING may be discarded.

        Silent when the only entry at risk is this step's own — that is
        replacing your own work at the frontier, which is most Applies.

        Names the steps rather than counting them: "3 steps" does not tell you
        whether you are about to lose ten minutes of GraXpert.
        """
        own = self._commit_own_names(step_id)
        # Deduplicated, first appearance wins. Trim is deliberately append-only
        # (see _trim), so it can legitimately appear twice in one history —
        # "This discards Trim, Curves and Trim" reads like a bug in the dialog.
        casualties: list[str] = []
        repeat = False
        for name, _ in self.project.entries()[target:]:
            if name in own:
                repeat = True      # there IS an earlier commit to say "again" about
            elif name not in casualties:
                casualties.append(name)
        if not casualties:
            return True
        return self._ask_truncation(
            casualties, self._display_step_label(step_id), verb, repeat=repeat)

    def _confirm_reset(self, step_id: str, target: int) -> bool:
        """Reset's own version of _confirm_truncation's silence rule.

        `_confirm_truncation`'s own-work exemption is reasoned for Apply: your
        own commit is immediately replaced by your own new one, so there is
        nothing to warn about. Reset replaces it with nothing — jump_back has
        no redo, and Undo then walks past the removed entry rather than
        restoring it — so this asks even when the only thing at risk is the
        step's own commit, naming that commit since there is nothing else to
        say. When later work is ALSO at risk, this still asks exactly the way
        `_confirm_truncation` always has: name the surprising later work, not
        the step's own edit that pressing "Reset" obviously discards.
        """
        own = self._stage_own_names(step_id)
        own_here: list[str] = []
        later: list[str] = []
        for name, _ in self.project.entries()[target:]:
            if name in own:
                if name not in own_here:
                    own_here.append(name)
            elif name not in later:
                later.append(name)
        if later:
            return self._ask_truncation(later, self._display_step_label(step_id), "Reset")
        if own_here:
            return self._ask_truncation(own_here, self._display_step_label(step_id),
                                        "Reset", own_work=True)
        return True

    def _truncate_for(self, step_id: str, verb: str) -> bool:
        """Confirm, then truncate. False means the user cancelled and the
        caller must return without applying anything.

        Six Apply paths reach this (plus Reset, via _truncation_target
        directly). They used to each compute the same preceding-names
        formula inline and call jump_back straight away — which is how five
        of them came to discard later work with no prompt at all, while only
        apply_current's copy was ever noticed.
        """
        target = self._truncation_target(step_id)
        if not self._confirm_truncation(step_id, target, verb):
            return False
        self.project.jump_back(target)
        return True

    def _reset_step(self) -> None:
        """Put this step back to unapplied: controls to defaults, commit removed.

        Removing the commit means truncating, because jump_back cannot take an
        entry out of the middle — see the spec's §4, which removes the commit IF
        there is one. With none there is nothing to truncate, and truncating
        anyway ate the later work in its place: apply Stretch, apply Curves,
        walk back to a never-applied Levels, nudge a slider, press Reset, and
        Curves was gone. The controls half still runs, with no confirm in the
        way — the confirm's Cancel leaves the sliders untouched, so with one
        the button could never do its stated job once later work existed.

        Uses `_confirm_reset`, NOT `_confirm_truncation`: Apply's frontier
        silence is safe because your own commit is immediately replaced by your
        own new one, but Reset replaces it with nothing, and jump_back has no
        redo — Undo then walks past the removed entry instead of restoring it.
        So Reset confirms even when the only thing at risk is its own commit.

        Guarded on `_busy` like every other commit path: a running worker
        (GraXpert, RC-Astro, …) holds `base = self.project.current()` captured
        before this call and commits it in `on_result` once it lands — onto
        whatever history is current THEN, not now. Truncating out from under
        it does not cancel it; it just makes the eventual commit land on the
        wrong base, or silently undo the reset.
        """
        if self.project is None or self._busy:
            return
        sid = self.current_stage_id()
        if self._step_has_commit(sid):
            target = self._truncation_target(sid)
            if not self._confirm_reset(sid, target):
                return
            self.project.jump_back(target)
            self._mark_dirty()
        self._clear_warning()      # every other commit path clears a stale warning too
        self._rebuild_panel()      # controls back to their defaults
        self._refresh()
        self.log_panel.append_entry(format_log_entry(
            f"Reset {STEP_NAME.get(sid, self._stages[self._stage].label)}", "", None))

    def apply_current(self, option, *, confirmed: bool = False, result=None) -> None:
        """`confirmed`: the truncation was already agreed to (Paint mask… asks
        before its editor opens, not after the painting) — truncate, don't ask.

        `result`: the painted Background's editor already ran this option on
        this very base (it fits before it closes, so a failed fit never gets
        here). It is committed as is: the preview is the commit, and the
        second ~2.4 s fit is saved."""
        if self.project is None or self._busy:
            return
        stage_id = self._stages[self._stage].id
        if stage_id not in PROCESSING_ORDER:
            return
        # Before the truncation below removes it: a recommit of an unlinked
        # stretch must not log the SPCC discard a second time.
        prior_stretch = self._committed_option("stretch") if stage_id == "stretch" else None
        if stage_id == "levels":
            # With Auto selected, record the DECISION (current Auto version +
            # the colour offsets), not this image's measurement. Applying it
            # re-derives from the very image on screen — or reuses the cached
            # derivation of it — so the commit equals the preview.
            option = self._levels_commit_option(option)
        if stage_id == "levels" and self.project.current().is_linear:
            # Levels remaps [black, white] in display space; on a still-linear
            # image (values ~0.003) any black point clips the whole frame to
            # black. Require a stretch first instead of producing a black image.
            self._show_warning(
                "Apply Stretch first — Levels works on the stretched image.")
            return
        # Truncate history to this stage's applied predecessors (synchronous).
        # ASK FIRST: this discards every step applied after this one, and did
        # so silently for the whole life of the app. Before jump_back, and
        # before any expensive work starts — asking permission to discard
        # work already discarded is not asking.
        if confirmed:
            self.project.jump_back(self._truncation_target(stage_id))
        elif not self._truncate_for(stage_id, "Apply"):
            return
        if not is_painted(option):
            # The painted fit leaves black borders out of the sky itself.
            self._warn_if_uncovered(stage_id)
        if stage_id == "background" and option == "off":
            # "off" = no background extraction: drop any prior result, record
            # nothing. No button sends it since the painted route (2026-11-14);
            # kept so nothing that still says "off" can reach GraXpert. The box
            # has no "off" to re-baseline to, so it is left where it stands —
            # an unapplied Background, which is what the history now says.
            self._clear_warning()
            self.log_panel.append_entry(format_log_entry("Background", "off", None) + " — skipped")
            self._clear_pending(stage_id)
            self._refresh()
            return
        if stage_id == "curves":
            option = self._curve_option(option)
        step = self._step_for(stage_id)
        base = self.project.current()
        self._clear_warning()
        # Read now, not in on_result: what gets committed is what the dropdown
        # said when Apply was pressed, and a long run (GraXpert takes minutes)
        # leaves plenty of room to move it meanwhile.
        box = getattr(self._panel, "option_box", None)
        applied_text = box.currentText() if box is not None else None
        # Same reasoning, for the PANEL itself: on_result can land after the
        # panel has been rebuilt meanwhile, and the baseline belongs on the
        # panel that showed this option,
        # not whichever one happens to be current when the worker returns.
        applied_panel = self._panel
        slot = self._PENDING_SLOTS.get(stage_id)
        applied_preview = getattr(self, slot, None) if slot is not None else None
        engine_box = getattr(self._panel, "engine_box", None)
        applied_engine = engine_box.currentText() if engine_box is not None else _UNSET
        levels_token = self._base_token("levels") if stage_id == "levels" else None

        def on_result(result):
            # What RAN, not only what was chosen (ColorStep: a photometric
            # calibration that fell back to sky balance says so).
            recorded = getattr(step, "recorded_option", lambda o: o)(option)
            self.project.run_step(_PrecomputedStep(STEP_NAME[stage_id], result), recorded)
            self._mark_dirty()
            self._log_step(stage_id, option, base, result, step)
            if stage_id == "levels":
                self._keep_levels_auto(option, getattr(step, "last_resolved", None),
                                       levels_token)
            if (stage_id == "stretch" and isinstance(option, dict)
                    and option.get("linked") is False and self._spcc_was_applied()
                    and not (isinstance(prior_stretch, dict)
                             and prior_stretch.get("linked") is False)):
                spcc_lost = ("Unlinked stretch: the colour calibration "
                             f"({self._colour_calibration_name()}) was discarded.")
            else:
                spcc_lost = None
            # The commit now reflects what the slider/dropdown showed. Only
            # _rebuild_panel cleared these before (on navigating away), which
            # left a step falsely "pending" right after its own Apply.
            self._clear_pending(stage_id, applied_text, panel=applied_panel,
                                preview=applied_preview, engine=applied_engine)
            self._refresh()  # stay on this step; user clicks Next to advance
            msg = getattr(step, "last_message", "")
            if msg:
                self._show_output(msg)
            if spcc_lost:
                # Amber, not a plain log line (his call 2026-09-30): it is the
                # consequence of a choice, not an error, and must be noticed.
                self._show_notice(spcc_lost)

        # Apply commits the controls, so a preview still computing — or about to
        # start from a debounce timer, a second 6 s prepare beside the commit —
        # is nobody's picture any more (F2).
        self._quiet_previews()
        if result is not None:
            step.adopt_painted(option)      # the log line apply() would have set
            work = (lambda: result)
        else:
            work = self._commit_work(stage_id, step, base, option)
        self._run_busy(work, on_result,
                       self._busy_label_for(stage_id, option, base), "Failed")

    # Steps whose live preview prepares what the slider does not change, and
    # the function that finishes the effect from it.
    _PREPARED = {"recover_core": "_recover_prep", "local_contrast": "_lc_prep"}

    def _commit_work(self, stage_id: str, step, base, option):
        """What Apply runs. Recover Core and Local Contrast reuse the array the
        preview prepared — when it was prepared from these exact pixels — rather
        than spend another 6.2 s on the same blur; `apply_prepared` is bit-
        identical to the plain function (tests/core/test_hdr.py). The recorded
        option is unchanged, and replay and export still call the plain step."""
        if stage_id == "levels":
            # Auto's search was already run on this very input when Auto was
            # pressed: reuse it (same numbers, no second ~0.8 s). The resolved
            # numbers ride on the step for the log line (Auto's stop).
            cached = self._levels_cached_auto(option)
            if cached is None:
                return lambda: step.apply(base, option)

            def work():
                step.last_resolved = r = self._resolve_with(base, option, cached)
                return step.apply_resolved(base, r)
            return work
        attr = self._PREPARED.get(stage_id)
        if attr is not None:
            slot = self._prep_slots[attr]
            held = slot.held
            if (held is not None and slot.token == self._base_token(stage_id)
                    and held[0] == self._sr_sig(base)):
                finish = recover_apply if stage_id == "recover_core" else lc_apply
                prep, amount = held[1], step.amount(option)
                return lambda: finish(base, prep, amount)
        return lambda: step.apply(base, option)

    def _save_settings(self) -> None:
        """Persist settings through the path this window was GIVEN.

        The one place that writes them, so a dialog never has to resolve a path
        of its own — doing that wrote the whole object to the real
        ~/.nocturne/settings.json whatever file the app was using.
        """
        save_settings(self.settings, self._settings_path)

    def _busy_label_for(self, stage_id: str, option, base=None) -> str:
        """Busy message for an apply. GraXpert AI denoise takes minutes (inherent
        to the model, confirmed vs Siril), so warn when it's the engine running."""
        if stage_id == "noise_sharpen" and isinstance(option, dict):
            # Ask which engine will ACTUALLY run, not which one the option names.
            # The option is a preference: with GraXpert installed and RC-Astro
            # absent it says "rcastro" and GraXpert runs anyway — so this warning
            # was missing for precisely the users who cannot avoid the wait, and
            # one of them restarted the app several times thinking it had hung.
            from ..steps.noise_sharpen import NoiseSharpenStep
            if NoiseSharpenStep.engine_that_will_run(
                    option, has_rcastro=rcastro_valid(self.settings),
                    has_graxpert=graxpert_valid(self.settings)) == "graxpert":
                return "Denoising with GraXpert — this can take a few minutes…"
        if stage_id == "color" and getattr(option, "method", "sky") == "photometric":
            from ..steps.color import steps_aside
            if base is not None and steps_aside(base, option):
                return "Balancing colour on the stars…"   # dual-band: nothing to calibrate
            return "Calibrating colour…"
        if stage_id == "color":
            return "Balancing colour…"
        return f"Applying {STEP_NAME[stage_id]}…"

    def _log_step(self, stage_id: str, option, base, result, step=None) -> None:
        """The history line for one apply, including WHICH ENGINE ran.

        The engine is read off the step, which set it during apply — never
        re-derived here. Settings can change while a step is in flight (a
        GraXpert denoise takes minutes), so asking `rcastro_valid` at this
        point can report a choice that was never made. Same reasoning as
        `_split_tagged`, which has returned its own tag since 2026-09-18.

        Why it is here at all: elapsed time used to be the only signal about
        which path ran, and it is a misleading one. Andreas read an instant
        Deconvolution as proof that the STAR SEPARATION had fallen back — two
        unrelated steps — and had to be talked out of it with a measurement.
        A step that is suspiciously fast is also what a silently downgraded
        pipeline looks like.
        """
        name = STEP_NAME[stage_id]
        label = self._step_log_label(stage_id, option, getattr(step, "last_engine", None))
        detail = (self._levels_log_detail(option, getattr(step, "last_resolved", None))
                  if stage_id == "levels" else "")
        if stage_id == "color":
            detail = self._colour_log_detail(step)
        self.log_panel.append_entry(
            format_log_entry(name, label, rms_delta(base, result), detail=detail))
        # And to the file. The panel is wiped when a project closes and gone
        # when the app exits — which is exactly when somebody sits down to
        # write a support ticket.
        sessionlog.write(f"step  {name}" + (f" ({label})" if label else "") + detail)

    @staticmethod
    def _colour_log_detail(step) -> str:
        """" · R 0.71 · G 1.00 · B 1.16 · 3948 stars" when star balance ran: the
        gains it applied are the only evidence it did something to the colour."""
        gains = getattr(step, "last_gains", None)
        if not gains:
            return ""
        r, g, b = gains
        return (f" \u00b7 R {r:.2f} \u00b7 G {g:.2f} \u00b7 B {b:.2f}"
                f" \u00b7 {getattr(step, 'last_n_stars', 0)} stars")

    @staticmethod
    def _step_log_label(stage_id: str, option, engine_tag) -> str:
        """The bracketed part of a step's log line, for EVERY stage.

        The one formatter: a manual Apply, Auto Enhance and a preset all call
        it with the same option and engine, so their lines cannot drift. They
        did — the tool steps formatted their own lines inline, and a preset's
        Narrowband said "(StarNet2)" where the hand-applied one said
        "(HOO (StarNet2))" (2026-10-14). Takes the live option or the recorded
        (serialized) one: a run records what was serialized."""
        if stage_id in ("narrowband", "color_balance") and engine_tag == "free":
            # Without a splitter Narrowband and Colour Balance work on the
            # whole image: nothing was separated, so no engine is named.
            engine_tag = None
        elif stage_id == "green_fringe" and engine_tag in ("free", "mask"):
            # Without a splitter De-green Stars always works inside a star
            # mask. The step tags that "free" and the panel "mask"; one name.
            engine_tag = "star mask"
        if (stage_id == "background" and isinstance(option, dict)
                and option.get("method") == "painted"):
            # "painted" already says whose code ran; naming Nocturne again
            # would read "strong, painted (Nocturne)".
            label = f"{option.get('amount', '')}, painted"
            if option.get("margin"):
                label += f", margin {option['margin']}"
            engine_tag = None
        elif stage_id == "levels" and parse_levels_option(option).auto:
            # The one Levels option that IS user-facing: it says the black point
            # will be re-derived per image, which a bare "Levels" cannot.
            label = "auto"
        elif stage_id in ("color", "levels", "curves"):
            label = ""  # option is a settings object/tuple, not user-facing text
        elif stage_id == "saturation" and isinstance(option, (tuple, list)):
            label = f"{float(option[0]):.2f} / neb {float(option[1]):.2f}"
        elif stage_id == "tint" and isinstance(option, (tuple, list)):
            label = f"tint {float(option[0]):+.2f} · temp {float(option[1]):+.2f}"
        elif stage_id == "green_fringe":
            # A switch, so on/off rather than "1.00", which read like a
            # strength that could have been something else.
            label = "on" if float(option or 0.0) > 0.0 else "off"
        elif stage_id == "narrowband":
            from ..steps.narrowband_step import parse_narrowband_option
            label = parse_narrowband_option(option).palette
        elif stage_id == "starless_levels" and isinstance(option, (tuple, list)):
            label = f"black {float(option[0]):.2f} / white {float(option[1]):.2f}"
        elif stage_id == "color_balance" and isinstance(option, dict):
            label = cb_describe(option)
        elif stage_id in ("star_spikes", "enhance"):
            # Star Spikes' six sliders never made the line; a tap is named by
            # its line's NAME ("Vibrance"), and records no option at all.
            label = ""
        elif stage_id == "noise_sharpen" and isinstance(option, dict):
            # The LEVEL only. This used to print the option's engine too, which
            # is a PREFERENCE: with GraXpert installed and RC-Astro absent it
            # said "rcastro" while GraXpert ran. The engine appended below is
            # what the step recorded actually running.
            label = str(option.get("level", "medium"))
        elif stage_id == "stretch" and isinstance(option, dict):
            # The visual picker hands over {"amount": .., "linked": ..}, and
            # with no branch here the dict's REPR went into the history —
            # "Stretch ({'amount': 0.12, 'linked': False})" — in every shipped
            # build. Whether the channels were linked is the interesting half:
            # an unlinked stretch is the one that can move colour.
            amount = float(option.get("amount", 0.0))
            label = f"{amount:.2f} {'linked' if option.get('linked', True) else 'unlinked'}"
        elif isinstance(option, float):
            label = f"{option:.2f}"
        elif isinstance(option, (dict, list, tuple)):
            # A repr is never a log line. Reaching here means a step grew a
            # structured option without a branch above; say so instead of
            # printing Python at the user. Pinned by
            # test_no_option_shape_in_the_pipeline_falls_through_to_a_repr.
            label = ""
        else:
            label = option
        engine = render_engine(engine_tag or "")
        # Not appended when the label already carries it: Saturation's
        # _sat_log_option prints the tag itself, and only when the nebula boost
        # actually split — at neb 0.00 nothing separated and naming an engine
        # would report work the step did not do.
        if engine and f"({engine})" not in label:
            # Bare when alone: format_log_entry brackets the label itself, and
            # "Narrowband ((built-in))" was the result.
            label = f"{label} ({engine})" if label else engine
        return label

    def _run_busy(self, work, on_result, label: str, err_prefix: str, *,
                  on_error=None, on_dropped=None, cancellable: bool = True) -> None:
        """Run `work` off the UI thread with busy indication; `on_result(result)`
        on success, `f"{err_prefix}: {exc}"` in the status label on failure.
        Busy is always cleared in a finally (even if `on_result` raises).

        The right column (label, progress, elapsed, Cancel) reports, and the busy
        CURSOR tells you the click you just made is being ignored.

        Publishes a `CancelToken` (`self._active_token`) so `_cancel_active()` can
        request a clean stop; the token is set as the AMBIENT token on the worker
        thread itself (inside `wrapped`, not here on the UI thread) so `run_cli`
        and friends can see it via `nocturne.core.tasks.current()`. A `Cancelled`
        raised by `work` is treated as a clean stop, not an error.

        `on_error(exc)` runs after the message, for a failure or Cancel that
        still belongs to this workspace; `on_dropped()` when the result, or
        failure, is thrown away because the workspace was replaced. With
        `cancellable=False` the Cancel button leaves this op alone (it still
        stops when the workspace is replaced)."""
        token = CancelToken()
        token.user_cancellable = cancellable
        # Where a long tool reports how far it has got. Riding on the token means
        # no step or tool signature has to grow a callback — and the token is
        # already published to the worker thread just below.
        token.on_progress = self._tool_progress.progress.emit
        self._run_seq += 1
        token.busy_seq, token.busy_label = self._run_seq, label
        token.busy_start = self._busy_start = _time.monotonic()
        self._running.add(token)
        self._active_token = token
        self._set_busy(True, label)
        self._sync_cancel()
        gen = self._project_gen        # the workspace this result will belong to

        def wrapped():
            set_ambient(token)
            try:
                return work()
            finally:
                clear_ambient()

        def _release():
            # Removes only THIS op. Idle only when no op is left: any other
            # reading lets one job's end release another's busy.
            self._running.discard(token)
            if self._running:
                if self._active_token is token:
                    self._show_running(max(self._running, key=lambda t: t.busy_seq))
                self._sync_cancel()
                return
            self._active_token = None
            self._set_busy(False)

        def _superseded() -> bool:
            return self._project_gen != gen

        def done(result):
            try:
                if _superseded():
                    if on_dropped is not None:
                        on_dropped()
                    return      # the workspace this belonged to is gone; drop it
                on_result(result)
            finally:
                _release()

        def err(exc):
            try:
                if _superseded():
                    if on_dropped is not None:
                        on_dropped()
                    return      # no warning either: the user replaced the workspace
                if isinstance(exc, Cancelled):
                    self._show_output("Cancelled.")     # neutral channel, not a warning
                elif isinstance(exc, ToolError):
                    self._report_tool_error(err_prefix, exc)
                else:
                    self._show_warning(f"{err_prefix}: {exc}")
                if on_error is not None:
                    on_error(exc)
            finally:
                _release()

        if self._async_enabled:
            run_async(self._pool, wrapped, done, err)
        else:
            try:
                result = wrapped()
            except (Exception, Cancelled) as exc:  # mirror the async error path (worker.py)
                err(exc)
            else:
                done(result)          # an on_result throw propagates after the finally

    def _show_running(self, token) -> None:
        """Report `token` as the op on screen: the one left once a newer one
        ended."""
        self._active_token = token
        self._busy_start = token.busy_start
        self._busy_label_text = token.busy_label
        if self._busy_shown:
            self._busy_label.setText(token.busy_label)

    def _cancel_active(self) -> None:
        """Request a clean stop of every running busy op. Cancel says "stop",
        not "stop the newest and leave the rest holding the app busy" — except
        an op that carries a result existing nowhere else (`cancellable=False`
        in _run_busy): a Cancel meant for the step beside it must not take it."""
        for tok in list(self._running):
            if getattr(tok, "user_cancellable", True):
                tok.cancel()

    def _sync_cancel(self) -> None:
        """Cancel is offered only while something would listen. With nothing
        but a non-cancellable op running it said "Cancel" and did nothing."""
        can = any(getattr(t, "user_cancellable", True) for t in self._running)
        for btn in (self._cancel_btn, self._welcome.busy_cancel):
            btn.setEnabled(can)
            btn.setText("Cancel" if can else "Finishing…")

    def _swap_workspace(self) -> None:
        """Call BEFORE replacing self.project — from open_image, _open_project
        and _close_project. The ONE place that retires the outgoing workspace.

        Cancelling is not enough on its own and must not be mistaken for the
        fix. Only ops that poll the token can honour it (ASTAP does; a plain
        NumPy step.apply never looks), so a step launched a moment ago will run
        to completion and call back regardless. What makes that harmless is the
        generation bump: _run_busy captures the generation at launch and its
        callbacks refuse to act on a stale one.

        Before this, the callback ran unconditionally against whatever
        self.project happened to be by then:
          - Close during a step -> on_result does self.project.run_step(...) on
            None -> AttributeError.
          - Open during a step  -> the OLD step's result is written onto the NEW
            project and _log_step records it against the wrong lineage. No
            exception, so it is the worse of the two.

        The cancel is still worth doing: it stops an external tool burning
        minutes of CPU on a result nobody will read.

        It also retires the plate solve and everything drawn from it. That was
        missing: _close_project cleared the solve, open_image never did, so
        opening a second image left the FIRST image's annotation pill, overlay
        and object list on screen — object names from a field you are no longer
        looking at. A solution belongs to the framing it was made for, and
        nothing survives that framing being replaced. _open_project re-
        establishes its own via _restore_solve_state after this runs.
        """
        # Every op, the non-cancellable ones too: their workspace is going.
        for tok in list(self._running):
            tok.cancel()
        # The debounce timers too, not only the runner: one armed on the old
        # picture would otherwise ask for a preview of the new one.
        self._quiet_previews()
        self._base_cache = None
        self._project_gen += 1
        # A deferred "Apply and continue" nav (see _go_to) points at a stage
        # index in THIS workspace's stepper state; the in-flight apply it was
        # waiting on is superseded by the generation bump above and will
        # never call back into it meaningfully. Landing it against the new
        # workspace would navigate somewhere the user never asked to go.
        self._deferred_nav = None
        self._apply_run = None      # the rest of an Apply plan, parked on an async press
        # Saturation's prepared split + mask belong to this picture: kept, they
        # pinned full-size layers and let a mono picture's log name the old
        # picture's star tool (review 2026-10-05).
        self._sat_layers = self._sat_mask = None
        self._sat_failed = None
        # A preset chosen for one picture is not a choice for the next.
        self._chosen_preset = None
        self._recover_prep = self._lc_prep = None
        self._last_export = None
        self._signature_on = False     # he signs some pictures, not all
        self._signature_place = None   # a place chosen for one picture is not for the next
        self.image_view.set_signature_overlay(None)
        # A gallery send and an export record belong to the picture they were made from.
        self._gallery_send = None
        self._exported_key = None
        self._solve = None
        self._turned_solves = {}   # a new solve: no turned copies of the old one
        self._solve_freshness = None
        self._solve_elapsed = 0.0
        self.image_view.set_annotations(None)     # also hides the pill
        self.image_view.show_object_list(False)
        self.image_view.object_panel.set_contents([], [])
        self._object_list_dismissed = False
        self.solve_panel.set_state("not_solved")
        self.solve_panel.result_label.setText("")

    def elapsed_seconds(self) -> float:
        """Seconds since the current busy op started; 0.0 when idle."""
        return _time.monotonic() - self._busy_start if self._busy else 0.0

    def _has_next(self) -> bool:
        """Is there a step after this one? One reading for _refresh and
        _set_busy, so Next cannot be off in one and on in the other."""
        return next_enabled(self._stages, self._stage) != self._stage

    def _set_busy(self, busy: bool, label: str = "Working…") -> None:
        self._busy = busy
        if busy:
            self._busy_label_text = label
            self._busy_timer.start(BUSY_DELAY_MS)   # visuals only if op outlasts it
            self._welcome.clear_warning()           # a new action: the old failure is history
        else:
            self._busy_timer.stop()
            self._hide_busy_visuals()               # no-op if visuals never showed
            self._sync_solve_panel()   # catches an aborted/failed solve stuck at "solving"
        self._back_btn.setDisabled(busy)            # gating stays immediate
        # Locked, not merely refused: the owner's call (2026-10-05). A stepper
        # click started a second job, and a tool's OK was dropped silently.
        self.stepper.setEnabled(not busy)
        self._lock_tools(busy)
        # Not setDisabled(busy): ending an operation must not switch Next on
        # at the last step (Export runs busy), where it stays in place, off.
        self._next_btn.setEnabled(not busy and self._has_next())
        self._sync_next_light()     # off while busy; restored by the sync below
        self._gate_panel(busy)
        self._sync_history_actions()
        # Solve lives in its own window now, outside the panel sweep. Pressing
        # it while a step ran did nothing, silently; say so by greying it.
        if busy:
            self.solve_panel.resolve_btn.setEnabled(False)
        else:
            self.solve_panel._update_resolve_button()
        if not busy:
            self._sync_step_controls()   # restore real enablement, not just "on"
            self._land_deferred_nav(self._resume_apply_run())

    def _busy_locked_actions(self) -> list:
        """What can START work or replace the workspace: locked while busy.

        Not the view (Before/After, Fit, 100%), help, About, Activity or Report
        a problem — looking and asking stay possible. Plate Solve only opens its
        window, whose own Solve button is gated (`_set_busy`)."""
        return [
            self._open_image_act, self._open_project_act, self._save_project_act,
            self._settings_act, self._tools_act,       # the latter also opens Settings
            self._auto_enhance_act, self._stack_act, self._haoiii_act,
            self._combine_act, self._narrowband_act, self._cb_act, self._spikes_act,
            self._starless_levels_act, self._trim_act, self._orient_act, self._upscale_act,
            self._share_act, self._save_recipe_act, self._save_preset_act,
            self._batch_act,
            self._open_project_menu_act, self._save_project_menu_act,
            self._save_project_as_act, self._recent_menu.menuAction(),
            self._close_project_act,
            self._welcome.open_btn, self._welcome.stack_btn,
            self._welcome.open_project_btn, self._welcome.haoiii_btn,
            *self._welcome.recent_buttons,
        ]

    def _lock_tools(self, busy: bool) -> None:
        """Actions go through the `_busy_lock` group, which keeps each action's
        own enablement underneath. Widgets have no such layer, so only those
        that were ENABLED are turned off and back on, like the panel's BusyGate;
        the record is added to, never replaced, so a nested run cannot lose it."""
        self._busy_lock.setEnabled(not busy)
        if busy:
            for w in self._busy_locked_actions():
                if not isinstance(w, QAction) and w.isEnabled():
                    w.setEnabled(False)
                    self._busy_locked_widgets.append(w)
            return
        widgets, self._busy_locked_widgets = self._busy_locked_widgets, []
        for w in widgets:
            try:
                w.setEnabled(True)
            except RuntimeError:
                pass            # deleted under us; nothing to restore
        # The start page's recent list is rebuilt whenever it is shown; a list
        # built during the run started locked and is not in the record above.
        # Only while it is on screen: hidden behind an image, every finished
        # step rebuilt six cards for nothing (its showEvent refreshes anyway).
        if self._welcome.isVisible():
            self._welcome.refresh_recent()

    def _sync_history_actions(self) -> None:
        """Undo, Redo and Reset rewrite the history, so they are off while a
        step runs — its result lands on the history it started from."""
        idle = not self._busy
        self._undo_act.setEnabled(idle and bool(self.project and self.project.can_undo()))
        self._redo_act.setEnabled(idle and bool(self.project and self.project.can_redo()))
        self._reset_act.setEnabled(idle and self.project is not None)

    def _gate_panel(self, busy: bool) -> None:
        """Every input of the step — panel and its pinned action slot — is off
        for the whole time the app is busy (spec B2; the crop box too). A panel
        built while busy is swept again by `_sync_step_controls`, which every
        build ends with. Opening only gives back what was taken; `_set_busy`
        then re-derives real enablement through `_sync_step_controls`."""
        self.image_view.set_crop_locked(busy)
        if busy:
            self._panel_gate.close(self._panel, self._side.action_slot)
        else:
            self._panel_gate.open()

    def _show_busy_visuals(self) -> None:
        self._ellipsis_n = 0
        self._busy_label.setText(self._busy_label_text)
        self._ellipsis_timer.start()
        if not self._cursor_active:
            QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
            self._cursor_active = True
        self._busy_shown = True
        self._sync_status_slot()        # busy > warning > peek
        self._cancel_btn.show()
        self._elapsed_label.show()
        self._tick_elapsed()            # paint "0s" immediately, don't wait for the first tick
        self._elapsed_timer.start()
        self._apply_progress_state()    # reflect any progress reported before visuals appeared
        # The start page hides the right column, and with it the row above:
        # an open begun there gets the page's own ring, label and Cancel.
        if self._welcome.isVisible():
            self._welcome.show_busy(self._busy_label_text)

    def _hide_busy_visuals(self) -> None:
        self._welcome.hide_busy()
        self._ellipsis_timer.stop()
        self._elapsed_timer.stop()
        if self._busy_shown:
            self._busy_label.setText("")
        if self._cursor_active:
            QApplication.restoreOverrideCursor()
            self._cursor_active = False
        self._busy_shown = False
        self._sync_status_slot()
        self._cancel_btn.hide()
        self._elapsed_label.hide()
        self._elapsed_label.setText("")
        self._progress_state = ("", 0, 0)
        self._progress.setText("")
        self._progress.hide()
        self._busy_ring.set_indeterminate()

    def _tick_ellipsis(self) -> None:
        self._ellipsis_n = (self._ellipsis_n + 1) % 4
        self._busy_label.setText(self._busy_label_text + "." * self._ellipsis_n)
        if self._welcome.busy_label.isVisible():
            self._welcome.set_busy_text(self._busy_label.text())

    def _tick_elapsed(self) -> None:
        # "42% · 12s" when a number exists: the two share one row since the
        # bar went (2026-10-04), and run together they read as one figure.
        lead = "· " if self._progress.isVisible() else ""
        self._elapsed_label.setText(f"{lead}{self.elapsed_seconds():.0f}s")

    def _set_progress(self, phase: str, done: int, total: int) -> None:
        """Fill the ring and show the number; `total == 0` means no honest
        percentage exists, so the ring spins and no number is shown."""
        self._progress_state = (phase, done, total)
        if self._busy_shown:
            self._apply_progress_state()

    def _apply_progress_state(self) -> None:
        phase, done, total = self._progress_state
        if total > 0:
            self._busy_ring.set_progress(done, total)
            # A COUNT ("frame 5 of 187") reads as 5/187; a percentage must not
            # — it rendered GraXpert's 2% as "Denoising — 2/100". A total of
            # exactly 100 is a percentage by construction: `report_progress`
            # is the only source of one, and it always reports out of 100.
            body = f"{round(100 * done / total)}%" if total == 100 else f"{done}/{total}"
            text = f"{phase} — {body}" if phase else body
            # It shares a row with the seconds and Cancel: a long phase is
            # elided from the LEFT so the number itself always shows (review
            # 2026-10-04: clipped mid-word otherwise). Full text on hover.
            fm = self._progress.fontMetrics()
            self._progress.setText(fm.elidedText(text, Qt.TextElideMode.ElideLeft, _PROGRESS_TEXT_W))
            self._progress.setToolTip(text if self._progress.text() != text else "")
            self._progress.show()
        else:
            self._busy_ring.set_indeterminate()
            self._progress.hide()
        if self._busy_shown:
            self._tick_elapsed()        # the "· " lead follows the number, both ways

    # --- crop overlay ---
    def _setup_crop_overlay(self) -> None:
        if self.project is not None and self.current_stage_id() == "crop":
            bounds = detect_content_bounds(self.project.current())
            picker = getattr(self._panel, "shape_picker", None)
            if picker is not None:
                picker.set_picture_ratio(self._picture_ratio())
            # Crop mode on, box hidden until the first image click shows it.
            # HIDDEN, not just assumed hidden: after a Rotate/Flip the old box
            # stayed up (drawn on the picture before it turned) while Apply was
            # switched off "until the box is shown" — and a box already showing
            # never announces itself again, so Apply stayed grey for good
            # (Andreas, 2026-10-10; present in v0.50.0).
            self.image_view.hide_crop_box()
            self.image_view.set_crop_overlay(
                True, content_bounds=bounds, aspect_ratio=self._crop_ratio(self._crop_shape())
            )
            if getattr(self._panel, "apply_btn", None) is not None:
                self._panel.apply_btn.setEnabled(False)
            if hasattr(self._panel, "crop_size_label"):
                self._panel.crop_size_label.setText("—")
            if self._chosen_preset is not None:
                # Apply stays live with no box when a preset is chosen (a
                # Rotate lands here last).
                self._sync_step_controls()
        else:
            self.image_view.set_crop_overlay(False)

    def _on_crop_box_shown(self) -> None:
        """Crop box became visible (first click) — enable Apply Crop."""
        if self.current_stage_id() == "crop" and getattr(self._panel, "apply_btn", None) is not None:
            self._panel.apply_btn.setEnabled(True)
        if self.current_stage_id() == "crop":
            # A shape picked before the first click was only stored: the box
            # appeared at the content edges in whatever shape they made, and
            # took the chosen one on the first drag. Upscale had the same gap.
            ratio = self._crop_ratio(self._crop_shape())
            if ratio is not None:
                self.image_view.apply_aspect(ratio, untouched=True)
        if self.current_stage_id() == "crop" and hasattr(self._panel, "crop_size_label"):
            self._update_crop_readout(*self.image_view.crop_bounds())
        self._sync_step_controls()

    def _update_crop_readout(self, t: int, b: int, l: int, r: int) -> None:
        if (self.current_stage_id() == "crop" and self.image_view.crop_box_visible()
                and hasattr(self._panel, "crop_size_label")):
            self._panel.crop_size_label.setText(f"{r - l} × {b - t} px")
        if self.current_stage_id() == "crop":
            # A drag is what makes the box pending (or full-frame again), and
            # nothing else re-reads Apply's state while it happens.
            self._sync_step_controls()

    def _on_crop_dismiss(self) -> None:
        """Clicking the dimmed area (or Esc) hides the box without applying. Only
        confirm if the user actually adjusted it — a fresh, untouched box has no
        work to lose, so it dismisses silently."""
        if not self.image_view.crop_box_visible():
            return
        if self.image_view.crop_box_modified():
            resp = QMessageBox.question(
                self, "Discard crop?",
                "Discard your crop selection?",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Discard,
                QMessageBox.StandardButton.Cancel,
            )
            if resp != QMessageBox.StandardButton.Discard:
                return
        self.image_view.hide_crop_box()
        if getattr(self._panel, "apply_btn", None) is not None:
            self._panel.apply_btn.setEnabled(False)
        if hasattr(self._panel, "crop_size_label"):
            self._panel.crop_size_label.setText("—")
        self._sync_step_controls()

    def _on_crop_change(self, shape: str) -> None:
        # Snap the visible box to the chosen ratio (and lock future resizes).
        self.image_view.apply_aspect(self._crop_ratio(shape))

    def _crop_shape(self) -> str:
        """The STORED name of the Crop panel's shape ("Free", "Picture", "2:3")."""
        picker = getattr(self._panel, "shape_picker", None)
        return picker.shape() if picker is not None else FREE

    def _picture_ratio(self) -> float | None:
        if self.project is None:
            return None
        # From the stored shape: current() reads every pixel, twice per Crop
        # panel build, on the UI thread, for two numbers (2026-10-16).
        h, w = self.project.shape_at(self.project.position)[:2]
        return w / h

    def _crop_ratio(self, shape: str) -> float | None:
        return shape_ratio(shape, self._picture_ratio())

    def _on_guides_change(self, kind: str) -> None:
        self.image_view.set_guides(kind)

    def _enhance(self, op: str) -> None:
        if self.project is None or self._busy:
            return
        if op in LAYERED_OPS:
            self._enhance_with_star_split(op)
            return
        result = ENHANCE_OPS[op](self.project.current())
        self.project.run_step(_PrecomputedStep(op, result), "")
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            op, self._step_log_label("enhance", "", None), None))
        self._clear_warning()
        self._refresh()

    def _enhance_with_star_split(self, op: str) -> None:
        """The taps that need a REAL star/starless split rather than a
        threshold mask, so they share one path.

        Star Colour lifts saturation on the STARS layer; Sharpen Nebulosity
        and Dark Structure work on the STARLESS one. Each screens the untouched other layer
        back, so it affects exactly one and never the other — which is the entire reason
        sharpening is safe here. Sharpening a stretched frame globally rings the
        stars, and taking them out first removes that failure mode rather than
        warning about it.

        The split is slow, so it runs off the UI thread with a busy panel, and is
        recomputed per tap.
        """
        base = self.project.current()

        def work():
            # The tag rides back with the result: the line names the tool that
            # split, as a preset's run of the same tap does.
            starless, stars, tag = self._split_tagged(base)
            return LAYERED_OPS[op](starless, stars), tag

        def on_result(out) -> None:
            result, tag = out
            self.project.run_step(_PrecomputedStep(op, result), tap_record(op, tag))
            self._mark_dirty()
            self.log_panel.append_entry(format_log_entry(
                op, self._step_log_label("enhance", "", tag), None))
            self._clear_warning()
            self._refresh()

        self._run_busy(work, on_result, f"{op}…", f"{op} failed")

    def _apply_geometry(self, name: str, params, shape: str | None = None) -> bool:
        """`shape` is the Crop panel's stored shape name. It is RECORDED, not
        applied: the box already has that shape, and centre-cutting its
        whole-pixel bounds to the exact ratio again could shave a row the
        preview showed. True when it committed: Apply Crop + preset must not
        run the preset after a declined confirm."""
        if self.project is None or self._busy:
            return False
        target = self._leading_kept(self.project.entries(), set(GEOMETRY_NAMES))
        if params.bounds is not None:
            params, shape = self._box_on_kept(params, shape, target)
        if not self._confirm_geometry(_GEOMETRY_LABEL.get(name, name), target):
            return False
        self.project.jump_back(target)
        # The size the box was drawn on, for the report's "… px from W × H".
        src_h, src_w = self.project.shape_at(self.project.position)[:2]
        result = self._step_for("crop").apply(self.project.current(), params)
        option = "" if shape is None else dataclasses.replace(
            params, aspect=shape, source_size=(src_w, src_h))
        self.project.run_step(_PrecomputedStep(name, result), option)
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            name, "" if shape is None else shape_label(shape), None))
        self._clear_warning()
        self._refresh()
        self._setup_crop_overlay()
        return True

    @staticmethod
    def _late_geometry_note(entries, kept) -> str:
        """" A Trim made after processing goes too." when the discard takes a
        finishing Trim or Rotate / Flip with it: "Your crop is kept" alone read
        as if all framing survived (review 2026-11-15)."""
        late = [n for n, _ in entries[kept:] if n in ("Trim", ORIENT_NAME)]
        if not late:
            return ""
        names = list(dict.fromkeys(late))
        verb = "goes" if len(names) == 1 else "go"
        return f" Your {' and '.join(names)} made after processing {verb} too."

    def _box_on_kept(self, params, shape, target):
        """The Crop box is drawn on the picture you see, but the crop lands on
        state `target`, before any late Trim or Rotate / Flip: walk the box
        back through those, newest first (review 2026-11-15; Trim alone
        already put a re-crop off by its offset). A Trim recorded before it
        kept its bounds (2026-10-17) cannot be walked back; the box then goes
        on as drawn, as it always did."""
        from ..core.orient import box_before
        from ..history.before_image import _bounds
        box, quarter = params.bounds, 0
        entries = self.project.entries()
        for i in range(len(entries) - 1, target - 1, -1):
            name, option = entries[i]
            if name == "Trim":
                b = _bounds(option)
                if b is None:
                    return params, shape
                box = (box[0] + b[0], box[1] + b[0], box[2] + b[2], box[3] + b[2])
            elif name == ORIENT_NAME and isinstance(option, dict):
                turn = option.get("turn")
                box = box_before(box, turn, self.project.shape_at(i)[:2])
                quarter += turn in ("right", "left")
        if quarter % 2 and shape and ":" in shape:
            from ..core.crop import turned
            shape = turned(shape)          # a 4:5 box on the turned picture is 5:4 here
        return dataclasses.replace(params, bounds=box), shape

    def _rotate(self) -> None:
        self._apply_geometry("Rotate", CropParams(rotate=90))

    def _flip_h(self) -> None:
        self._apply_geometry("Flip H", CropParams(flip_h=True))

    def _flip_v(self) -> None:
        self._apply_geometry("Flip V", CropParams(flip_v=True))

    def _remove_green(self, strength: float = 1.0) -> None:
        if self.project is None or self._busy:
            return
        strength = float(strength)
        if not self._truncate_for("remove_green", "Apply"):
            return
        base = self.project.current()
        result = self._step_for("remove_green").apply(base, strength)
        self.project.run_step(_PrecomputedStep("De-green Sky", result), strength)
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "De-green Sky", self._step_log_label("remove_green", strength, None),
            rms_delta(base, result)))
        self._clear_warning()
        self._clear_pending("remove_green")
        self._refresh()

    def _apply_tint_step(self, tint: float, temperature: float) -> None:
        """Commit the colour tint as its own step, on top of the colour result."""
        if self.project is None or self._busy:
            return
        if not self._truncate_for("tint", "Apply"):
            return
        base = self.project.current()
        option = (float(tint), float(temperature))
        result = self._step_for("tint").apply(base, option)
        self.project.run_step(_PrecomputedStep("Colour Tint", result), option)
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "Colour Tint", self._step_log_label("tint", option, None),
            rms_delta(base, result)))
        self._clear_warning()
        self._clear_pending("tint")
        self._refresh()

    def _on_tint_change(self, tint: float, temperature: float) -> None:
        self._tint_pending = (float(tint), float(temperature))
        self._tint_timer.start(90)
        self._sync_step_controls()

    def _render_tint_preview(self) -> None:
        """Live-preview the tint on the PRE-TINT image — which is whatever the
        colour calibration produced, applied or not.

        This is why the tint is its own step rather than a field on
        ColorSettings. Bundled in, the preview had to re-run the whole colour
        step from the pre-colour base, so once the user had actually applied
        Color the sliders appeared to do nothing (reported 2026-08-18). As its
        own step it composes on top, and the order of operations matches how the
        tool is used: calibrate, look, then nudge.

        No photometric special case is needed any more: the calibration has
        already happened by this point, whichever method produced it.
        """
        if self.project is None or self.current_stage_id() != "color":
            return
        if self._tint_pending is None:
            return
        tint, temperature = self._tint_pending
        step, base = self._step_for("tint"), self._preview_base("tint")
        self._request_preview("tint", (tint, temperature),
                              lambda: step.apply(base, (tint, temperature)),
                              show=self._show_tint_preview)

    def _show_tint_preview(self, result) -> None:
        """The raw path: the base may still be linear, which _show_preview's
        display-space clip would get wrong."""
        self._set_peek(False)
        self._displayed = result
        self._set_canvas(result)
        self.histogram_view.set_image(result)
        self._update_clipping_line()

    def _on_removegreen_change(self, strength: float) -> None:
        """Live-preview SCNR at the slider strength on the pre-remove-green base
        (== what the commit operates on, so preview == apply)."""
        self._rg_pending = float(strength)
        self._rg_timer.start(90)
        self._sync_step_controls()

    def _render_removegreen_preview(self) -> None:
        if (self.project is None or self.current_stage_id() != "remove_green"
                or self._rg_pending is None):
            return
        # remove_green is a POST-stretch step now (it sits right after Stretch
        # in PROCESSING_ORDER, see pipeline.py), so the base is already
        # display-space — same shape as every other post-stretch preview
        # (levels, saturation, fringe, …): _show_preview, not the raw
        # _set_canvas path Color's tint preview needs for its still-linear base.
        base, strength = self._preview_base("remove_green"), self._rg_pending
        self._request_preview("remove_green", strength,
                              lambda: _display(remove_green(base, strength).data))

    def _apply_crop(self) -> None:
        if self.project is None or self._busy:
            return
        if self._chosen_preset is not None:
            self._apply_crop_and_preset()
            return
        self._apply_plain_crop()

    def _apply_plain_crop(self) -> None:
        """The box alone. Next's "Apply and continue" lands here even with a
        preset chosen: the preset only runs from the button that names it."""
        if self.project is None or self._busy:
            return
        top, bottom, left, right = self.image_view.crop_bounds()
        h, w = self.project.current().data.shape[:2]
        if (top, bottom, left, right) == (0, h, 0, w):
            return  # box is the full frame -> no real crop
        self._apply_geometry("Crop", CropParams(bounds=(top, bottom, left, right)),
                             shape=self._crop_shape())
        # Committed: hide the box; the next click re-shows it at the new edges.
        self.image_view.hide_crop_box()
        if hasattr(self._panel, "crop_size_label"):
            self._panel.crop_size_label.setText("—")
        # _apply_geometry's refresh ran while the adjusted box was still up and
        # read "not applied"; the box is gone now, so decide again.
        self._sync_step_controls()

    # --- levels live preview ---
    def _on_levels_change(self, option, gamma=None, white=None) -> None:
        """Black point, Midtones or White point moved: stash what Apply would
        commit and (re)start the debounce. `option` is the panel's manual
        option; three numbers (black, gamma, white) are accepted too.

        Moving one of these makes the value a CHOICE, so the recipe stores the
        numbers rather than "re-derive this". `_on_levels_auto` sets the sliders
        itself and so lands here three times — it re-asserts the flag afterwards.
        """
        if not isinstance(option, dict):
            option = new_levels_option(option, gamma, white)
        self._levels_pending = option
        self._set_levels_auto(False)
        self._levels_timer.start(90)
        self._sync_step_controls()

    def _on_levels_colour_change(self, option) -> None:
        """A colour's black point moved. Auto stays selected (spec B): it
        re-derives the shared black, and the offsets apply on top of it."""
        self._levels_pending = self._levels_commit_option(option)
        self._levels_timer.start(90)
        self._sync_step_controls()

    def _levels_commit_option(self, option):
        """What Apply records for the panel's `option`: with Auto selected, the
        current Auto version carrying the panel's colour offsets; otherwise
        `option` as sent."""
        if not self._levels_auto:
            return option
        return new_levels_option(offsets=parse_levels_option(option).offsets, auto=True)

    def _set_levels_auto(self, on: bool) -> None:
        """Flag plus its visible signs.

        The nudge rule is otherwise invisible — a 0.001 nudge changes what the
        recipe stores — so the Auto button reading as active while the values are
        still the derived ones is what makes it legible before a recipe is saved.
        The "Auto stopped at …" note belongs to that state too: it explains the
        derived black, so it goes the moment the black is the user's.
        """
        self._levels_auto = bool(on)
        btn = getattr(self._panel, "auto_btn", None)
        if btn is not None:
            btn.setChecked(bool(on))
        note = getattr(self._panel, "auto_note", None)
        if note is not None:
            cached = self._levels_cached_auto(new_levels_option(auto=True)) if on else None
            stopped = cached is not None and cached.stopped
            if stopped and _floor_black(cached.black) == 0:
                # A committed Auto that took less than one step (Auto Enhance,
                # a preset, a project from before the no-room rule): "stopped
                # at 0.000" read as a contradiction.
                note.setText(_AUTO_NO_ROOM)
            elif stopped:
                note.setText(
                    f"Auto stopped at {_floor_black(cached.black) / BLACK_STEPS:.3f} so no "
                    "colour is crushed past the warning limit. Drag Black point "
                    "right to go darker on purpose.")
            if not stopped and not note.isHidden():
                # Once shown, the note keeps its space when it goes: the user is
                # usually mid-gesture on a slider below it (drag, wheel, double-click),
                # and the sliders jumping up slid the handle out from under the
                # pointer (his find, 2026-10-16). The gap goes with the next panel.
                policy = note.sizePolicy()
                policy.setRetainSizeWhenHidden(True)
                note.setSizePolicy(policy)
            note.setVisible(stopped)

    def _levels_auto_black(self):
        """The current Auto's decision for the Levels input, computed once per
        input (it is ~0.8 s on a 33 MP frame) and kept for the preview, the
        colour sliders and the commit."""
        token = self._base_token("levels")
        cached = self._levels_auto_cache
        if cached is not None and cached[0] == token:
            return cached[1]
        decided = auto_black(self._preview_base("levels"))
        self._levels_auto_cache = (token, decided)
        return decided

    def _levels_cached_auto(self, option):
        """The cached Auto decision when `option` is the current Auto and the
        cache was made on today's Levels input; None otherwise (resolve it)."""
        p = parse_levels_option(option)
        cached = self._levels_auto_cache
        if (not p.auto or p.version != AUTO_VERSION or cached is None
                or self.project is None or cached[0] != self._base_token("levels")):
            return None
        return cached[1]

    def _keep_levels_auto(self, option, resolved, token) -> None:
        """Keep the Auto decision a commit just made (panel Apply, Auto
        Enhance, a preset) for its input, so arriving at Levels next does not
        run the ~0.8 s search again. Only for the current Auto, and only while
        `token` is still the Levels input."""
        decided = getattr(resolved, "auto", None)
        p = parse_levels_option(option)
        if (decided is None or not p.auto or p.version != AUTO_VERSION
                or token is None or token != self._base_token("levels")):
            return
        self._levels_auto_cache = (token, decided)

    @staticmethod
    def _resolve_with(img, option, cached) -> ResolvedLevels:
        """resolve_levels(img, option), reusing Auto's cached decision for this
        very input when there is one — the same numbers, without the search."""
        if cached is None:
            return resolve_levels(img, option)
        p = parse_levels_option(option)
        return ResolvedLevels(cached.black, 1.0, 1.0, p.offsets, cached)

    @staticmethod
    def _levels_log_detail(option, resolved) -> str:
        """The part of a Levels log line after its name (spec A, mockup): where
        Auto stopped and why, or a hand-set black, then any colour offsets."""
        p = parse_levels_option(option)
        parts = []
        if p.auto:
            a = resolved.auto if resolved is not None else None
            if a is not None and a.stopped:
                # Both rounded DOWN, as the panel shows them, so the two
                # numbers cannot disagree in the last digit.
                parts.append(f"black {_floor_black(a.black) / BLACK_STEPS:.3f} \u2014 stopped at "
                             "the clipping limit (unlimited Auto: "
                             f"{_floor_black(a.candidate) / BLACK_STEPS:.3f})")
        else:
            # Rounded DOWN, as the panel's Black point label shows it.
            parts.append(f"black {_floor_black(p.black) / BLACK_STEPS:.3f}")
            if abs(p.gamma - 1.0) > 1e-9:
                parts.append(f"midtones {p.gamma:.2f}")
            if abs(p.white - 1.0) > 1e-9:
                parts.append(f"white {p.white:.2f}")
        offsets = describe_offsets(p.offsets)
        if offsets:
            parts.append(offsets)
        return "".join(f" \u00b7 {x}" for x in parts)

    def _seed_levels(self, panel) -> None:
        """Show the COMMITTED Levels on a rebuilt panel, so returning to the
        step and touching one control edits what is there instead of starting
        from the defaults (review 2026-10-14: a colour nudge on a revisited
        Auto committed black 0 and the sky jumped).

        Current Auto: Auto selected, its cached decision, the note if it
        stopped. Manual: its numbers, the black exact. A version-1 "auto"
        (an older project): NOT selected — pressing Auto would give version 2,
        a different picture — and the black is the exact one version 1
        produced, so a move elsewhere keeps the look. Nothing is pending and
        nothing renders on arrival: the panel equals the commit."""
        committed = self._committed_option("levels")
        if committed is None:
            return
        p = parse_levels_option(committed)
        if p.auto and p.version == AUTO_VERSION:
            decided = self._levels_auto_black()
            panel.set_levels_values(decided.black, 1.0, 1.0, p.offsets)
            panel.neutral_option = committed
            self._set_levels_auto(True)
        elif p.auto:
            r = resolve_levels(self._preview_base("levels"), committed)
            panel.set_levels_values(r.black, r.gamma, r.white, r.offsets)
            panel.neutral_option = panel.levels_v1_seed = panel.commit_option()
        else:
            panel.set_levels_values(p.black, p.gamma, p.white, p.offsets)
            panel.neutral_option = panel.commit_option()

    def _on_levels_auto(self) -> None:
        if self.project is None or self.current_stage_id() != "levels":
            # Qt has already toggled the button — it is checkable now — so put it
            # back rather than leaving it reading "these values are derived" over
            # values Auto never got as far as computing.
            self._set_levels_auto(False)
            return
        # Measured on the PRE-Levels image — the same base the preview renders
        # from and the commit re-applies to. `project.current()` is only the
        # same thing until a Levels step has been applied; after one, Auto
        # measured the ALREADY levelled image while the commit measured the
        # original (0.227 mean apart on a synthetic frame).
        decided = self._levels_auto_black()
        # Set without emitting (each emit would clear the flag Auto is about to
        # set). The black is SHOWN rounded down — Auto's own value is continuous
        # and dragging to a number rounded up could cross the limit — and kept
        # exact underneath, so the preview, the commit and a later midtones
        # nudge all use Auto's value, not the slider's.
        panel = self._panel
        if _floor_black(decided.black) == 0:
            # No room: Auto's black shows as 0.000 on the slider, so selecting
            # it would "change" a picture it leaves alone (his IC 63: note said
            # 0.000, crushed still rose 2.2 -> 2.3 %, Apply lit up). Stopped at
            # the warning limit or nothing to take at all (candidate 0), the
            # same: identity, not selected, and say why.
            committed = parse_levels_option(self._committed_option("levels"))
            if committed.auto and committed.version == AUTO_VERSION:
                # Already committed as Auto (Auto Enhance, a preset, an older
                # project): pressing it again must not turn its sub-step black
                # into a pending "change". Keep the Auto it has.
                panel.set_levels_values(decided.black, 1.0, 1.0, panel.levels_offsets())
                self._set_levels_auto(True)
                self._levels_pending = self._levels_commit_option(panel.commit_option())
                self._render_levels_preview()
                self._sync_step_controls()
                return
            panel.set_levels_values(0.0, 1.0, 1.0, panel.levels_offsets())
            self._set_levels_auto(False)
            note = getattr(panel, "auto_note", None)
            if note is not None:
                note.setText(_AUTO_NO_ROOM)
                note.setVisible(True)
            self._levels_pending = self._levels_commit_option(panel.commit_option())
            self._render_levels_preview()
            self._sync_step_controls()
            return
        panel.set_levels_values(decided.black, 1.0, 1.0, panel.levels_offsets())
        self._set_levels_auto(True)
        self._levels_pending = self._levels_commit_option(self._panel.commit_option())
        self._render_levels_preview()
        # The flag changes what Apply commits (Auto, not the numbers); the
        # sliders' own syncs above all ran with it still False.
        self._sync_step_controls()

    def _preview_base(self, stage_id: str):
        """The pre-<stage> image the commit also operates on, so a live preview
        equals what Apply will produce (WYSIWYG).

        One per base, shared: every debounced tick re-read it, so a request
        waiting behind a running job held a second full-size copy (review
        2026-10-06). Read-only, because the running job and the waiting one
        now hold the same array."""
        token = self._base_token(stage_id)
        cached = self._base_cache
        if cached is not None and cached[0] == token:
            return cached[1]
        self._base_cache = None         # the old one goes before the new is read
        img = self.project.state_at(
            self._leading_kept(self.project.entries(), names_before(stage_id)))
        img.data.flags.writeable = False
        self._base_cache = (token, img)
        return img

    def _stretch_linked_for_panel(self) -> bool:
        """What a rebuilt Stretch panel holds. The committed linkage, unless
        Import has been changed since that stretch was made: the visual
        picker can commit Unlinked under a Linked Import, and a revisit (or a
        reopened project) then read as unapplied work whose default answer
        re-applied it Linked (review 2026-09-29)."""
        committed = self._committed_option("stretch")
        if isinstance(committed, dict) and (
                self._view_linked_at_stretch is None
                or self._view_linked_at_stretch == self._view_linked):
            return bool(committed.get("linked", True))
        return self._view_linked

    def _set_view_linked(self, linked: bool) -> None:
        """Change how linear data is drawn. Touches no pixel and no history.

        The clipping BASELINE is deliberately not recomputed: it is a
        measurement, and a number that moves because of how the user is looking
        at the image is the failure this project has hit three times.
        """
        linked = bool(linked)
        if linked == self._view_linked:
            return
        self._view_linked = linked
        # Said in the log, because it decides more than the view: Stretch
        # uses it, and Colour steps aside under it (his ask, 2026-09-27).
        self.log_panel.append_info(
            "Linked — the view and Stretch use one curve for all colours, "
            "keeping the colours of stars and nebula."
            if linked else
            "Unlinked — the view and Stretch even the channels out; Colour is "
            "skipped, as its corrections do nothing under an unlinked stretch.")
        self._rebuild_stages()
        if self._canvas_img is not None:
            self._set_canvas(self._canvas_img)

    def _set_opened_as_linear(self, linear: bool) -> None:
        """Correct the reading of a TIFF. Changes no pixel.

        `looks_linear` is nearly always right, but it has two blind spots the
        person looking at the picture can see instantly: a stretched STARLESS
        file has no bright tail for it to key on (and Nocturne exports starless
        files itself), and a very bright subject can push a linear frame's
        p99.9 up. Neither is recoverable by measurement, so it is one click.

        Rebuilt through `open_image` rather than mutated in place: `is_linear`
        is baked into every cached history state, so flipping the current one
        would leave the snapshots disagreeing with it.
        """
        linear = bool(linear)
        if self.project is None or self.project.is_linear_at(self.project.position) == linear:
            return
        project = self.project      # the worker reads it: never `self` there

        def reread():
            base = project.current()
            return AstroImage(base.data, is_linear=linear, metadata=dict(base.metadata))

        def after() -> None:
            self._opened_as_tiff = True          # open_image cannot know; it is a re-read
            self._rebuild_panel()

        # The radio already shows the new reading: an open that does not land
        # must put it back, or it disagrees with the picture and re-clicking
        # it does nothing.
        self._open_in_background(reread, self._source_label or "",
                                 busy_label="Changing how the picture is read…",
                                 fail_label="Could not change how the picture is read",
                                 after=after, on_fail=self._rebuild_panel)

    def _reset_high_water(self) -> None:
        """Forget how far this session walked. A new image (or Close Project)
        starts a fresh pass, and carrying the mark over would mark steps as
        skipped that the user has never been to."""
        self._high_water = 0
        self.stepper.set_high_water(0)

    def _disabled_stages(self) -> dict[str, str]:
        """Colour does NOTHING under an unlinked stretch, so it is not offered —
        but it stays LISTED, disabled, so the rows below it never move.

        Both of its jobs are per-channel and multiplicative — a background
        balance and photometric gains — and a per-channel normalisation is
        exactly what removes those. Measured on IC 1396A at 0.000 and 0.0004 of
        an 8-bit level. De-green is not in this step; it moved to its own
        post-stretch stage on 2026-09-13, so nothing is lost by hiding it.
        """
        return {} if self._view_linked else {
            "color": "Needs a linked stretch — Colour's corrections are per-channel, "
                     "and an unlinked stretch removes them."}

    def _rebuild_stages(self) -> None:
        """Re-derive the visible pipeline, keeping the user where they are.

        Tracked by stage ID, not by index: should the list ever change length,
        a preserved index would silently teleport the user to a different step.
        """
        here = self._stages[self._stage].id if self._stages else None
        self._stages = path_stages(disable=self._disabled_stages())
        ids = [s.id for s in self._stages]
        self._stage = ids.index(here) if here in ids else 0
        if self._stages and not self._stages[self._stage].enabled:
            nxt = next_enabled(self._stages, self._stage)
            if nxt == self._stage:
                nxt = prev_enabled(self._stages, self._stage)
            self._stage = nxt
        self.stepper.set_stages(self._stages)
        self._size_stepper()
        self.stepper.set_current(self._stage)
        self._refresh()

    def _canvas_rgb8(self):
        """What the canvas is currently showing, for tests."""
        return to_rgb8(self._canvas_img, linked=self._view_linked)

    def _set_canvas(self, img) -> None:
        """The ONE path to the canvas. Paints the clipping overlay when it is on
        and records what is on screen, so the hover readout can never disagree
        with the pixels the user is looking at.

        The painting itself lives in core.inspect.paint_clipping, shared with
        the Starless Levels clipping view. Two implementations meant two
        legends, and they said opposite things: white was "all three crushed"
        here and "all three blown" there."""
        # Whatever is painted now replaces what a preview showed, so the runner
        # may no longer skip a request as "already on screen" (Space, review
        # 2026-10-06). A preview's own paint is marked on screen after this.
        self._previews.forget()
        rgb = to_rgb8(img, linked=self._view_linked)
        # Free ride on the array the canvas needed anyway. Not computed for a
        # linear image: the read-out shows no figures there.
        self._structural_clip = None if img.is_linear else structural_channel_clipping(rgb)
        if self._show_clipping and not img.is_linear:
            paint_clipping(rgb)      # in place, over the picture
        self._canvas_img = img
        self.image_view.set_image(rgb_to_qimage(np.ascontiguousarray(rgb)))

    def _show_preview(self, out, *, clipped: bool = False) -> None:
        """Push a previewed float array to BOTH the canvas and the histogram, so
        the histogram tracks the slider live. `clipped`: already `_display`ed on
        the pool."""
        if not clipped:
            out = _display(out)
        self._set_peek(False)   # a fresh preview repaint always shows the 'after'
        self._displayed = AstroImage(out, is_linear=False)
        self._set_canvas(self._displayed)
        self.histogram_view.set_image(self._displayed)
        self._update_clipping_line()

    def _base_token(self, step_id: str) -> tuple:
        """Which picture `step_id`'s preview and commit start from, without
        reading it: the workspace and the exact snapshot write."""
        n = self._leading_kept(self.project.entries(), names_before(step_id))
        return (self._project_gen, self.project.state_token(n))

    def _request_preview(self, step_id: str, value, compute, *, show=None, keep=None) -> None:
        """Hand a live preview's effect to the pool (F1). `compute` takes nothing
        from `self`: the base, the value and any layers were read here, on the
        UI thread. The result paints only if it is still the newest request for
        this step, this picture and this base — and, belt and braces, only if
        the user is still on the step it was asked for."""
        stage, gen = self.current_stage_id(), self._project_gen
        key = (step_id, self._base_token(step_id), value)
        paint = show if show is not None else (
            lambda out: self._show_preview(out, clipped=True))

        def land(result):
            if (self.project is not None and self._project_gen == gen
                    and self.current_stage_id() == stage):
                paint(result)
        self._previews.request(key, compute, land, keep)

    def _request_prepared(self, step_id: str, attr: str, prepare, apply, img, amount) -> None:
        """Recover Core / Local Contrast: `prepare(img)` (the 6.2 s blur, the
        CLAHE) is made once per base and kept in `attr`, on the pool with the
        first tick — so the first touch on a new base no longer freezes the
        window either. A drag during that first prepare reuses it: the slot is
        read when the job STARTS, after the one before it has been kept.

        Kept only for the workspace and base it was made for (a Trim or an
        earlier step re-applied mid-prepare gives a stale array nobody asked to
        hold). Recomputing it every tick was 6.2 s of Recover Core's 6.7 s and
        0.78 s of Local Contrast's 0.90 s on a 33 MP master (2026-10-06)."""
        if amount <= 0:
            self._request_preview(step_id, amount,
                                  lambda: _display(apply(img, None, amount).data))
            return
        slot = self._prep_slots[attr]
        sig = self._sr_sig(img)
        token = self._base_token(step_id)
        if slot.held is not None and (slot.held[0] != sig or slot.token != token):
            slot.held = None            # never hold two full-size arrays
            slot.token = None

        def compute():
            # (sig, token), Apply's own rule: the preview never uses a
            # prepare Apply would refuse. Written only between jobs (_PrepSlot).
            held = slot.held
            fits = held is not None and held[0] == sig and slot.token == token
            prep = held[1] if fits else prepare(img)
            return prep, _display(apply(img, prep, amount).data)

        def keep(result):
            if (self.project is None or self._base_token(step_id) != token
                    or self.current_stage_id() != step_id):
                return              # left meanwhile: _leave_step dropped the slot
            if slot.held is None or slot.held[0] != sig or slot.token != token:
                slot.held = (sig, result[0])
                slot.token = token
        self._request_preview(step_id, amount, compute, keep=keep,
                              show=lambda result: self._show_preview(result[1], clipped=True))

    def _quiet_previews(self) -> None:
        """Stop every live preview: the one computing, the one waiting, and any
        debounce timer that would ask for another."""
        for t in (self._levels_timer, self._stretch_timer, self._sat_timer,
                  self._lc_timer, self._recover_timer, self._curve_timer,
                  self._tint_timer, self._rg_timer, self._sr_timer, self._fringe_timer):
            t.stop()
        self._previews.cancel()

    def _place_preview_ring(self) -> None:
        ring = self._preview_ring
        ring.move(self.histogram_view.width() - ring.width() - 4, 4)

    def _sync_preview_ring(self, busy: bool) -> None:
        ring = self._preview_ring
        if busy:
            self._place_preview_ring()
            ring.raise_()
            ring.set_indeterminate()
        ring.setVisible(busy)

    def _render_levels_preview(self) -> None:
        """Non-committing live preview of the current Levels settings, resolved
        exactly as the commit resolves them (Auto's continuous black, not the
        slider's rounded one), so the preview is the commit."""
        if self.project is None or self.current_stage_id() != "levels":
            return
        option = self._levels_pending
        if option is None:
            option = self._levels_commit_option(self._panel.commit_option())
        img = self._preview_base("levels")
        r = self._resolve_with(img, option, self._levels_cached_auto(option))
        key = (r.black, r.gamma, r.white, tuple(r.offsets))
        self._request_preview(
            "levels", key,
            lambda: _display(apply_levels(img, r.black, r.gamma, r.white, r.offsets).data))

    # --- stretch live preview ---
    def _on_stretch_change(self, amount: float) -> None:
        """The Stretch aggressiveness slider moved: stash + (re)start the debounce."""
        self._stretch_pending = amount
        self._stretch_timer.start(90)
        self._sync_step_controls()

    def _open_stretch_picker(self) -> None:
        """Choose a stretch by looking at six previews of THIS image.

        Modal, and it reports inside itself — the rule settled 2026-09-13 for a
        tool the user's whole attention is already inside.
        """
        if self.project is None or self._busy:
            return
        from .stretch_picker import StretchPickerDialog
        # The same image the step's own preview and commit act on, so what the
        # panels show is what Apply produces.
        dlg = StretchPickerDialog(self._preview_base("stretch"), parent=self,
                                  picks=self._stretch_picks())
        dlg.exec()
        self._apply_picked_stretch(dlg.result_option())

    def _stretch_picks(self):
        """Colour first, then brightness — one variable per question.

        The colour pick is omitted for mono, which has no colour to choose:
        `unlinked_stretch` already falls back to linked for 2-D input, so it
        would be a question with one answer.
        """
        from .stretch_picker import brightness_pick, colour_pick
        base = self._preview_base("stretch")
        colour = colour_pick(base, spcc_applied=self._spcc_was_applied(),
                             view_linked=self._view_linked,
                             calibration=("star" if self._colour_calibration_name()
                                          == "star balance" else "SPCC"))
        return ([colour] if colour is not None else []) + [brightness_pick(base)]

    def _colour_calibration_name(self) -> str | None:
        """"SPCC" or "star balance" when the committed Colour step ran one of
        the two calibrations an unlinked stretch discards, else None.

        An unlinked stretch annihilates SPCC (measured 0.0004 of a level), but
        saying so unconditionally would warn people whose Colour was the sky
        balance fallback, which has no calibration to lose.
        """
        opt = self._committed_option("color")
        # A dict when Auto Enhance recorded it (serialized), a ColorSettings
        # when Apply did. Either way: what RAN, not what was asked.
        get = opt.get if isinstance(opt, dict) else (lambda k, d=None: getattr(opt, k, d))
        ran = get("ran", "")
        if ran == "star":
            return "star balance"
        if ran == "photometric" or (not ran and get("method") == "photometric"
                                    and not get("fell_back", False)):
            return "SPCC"
        return None

    def _spcc_was_applied(self) -> bool:
        """Did the committed Colour step run a calibration an unlinked stretch
        would discard (photometric, or star balance)?"""
        return self._colour_calibration_name() is not None

    def _apply_picked_stretch(self, option) -> None:
        """Put the pick on the slider. It does NOT commit.

        Apply is still the only thing that does, and the slider's own signal
        makes the step read "not applied yet" exactly as dragging would — so the
        choice is visible as unapplied work rather than quietly lost on Next.

        Split from `_open_stretch_picker` so a test can drive the result without
        a real modal, which headless blocks on forever.
        """
        if not option:
            return                      # cancelled: change nothing at all
        panel = self._panel
        if not hasattr(panel, "stretch_slider"):
            return
        from ..steps.stretch_step import parse_stretch_linked, parse_stretch_option
        linked = parse_stretch_linked(option)
        panel.stretch_linked = linked
        # Option A, decided 2026-09-14: Import set a DEFAULT, not a lock. Someone
        # who skipped Colour and then chose Linked must not silently commit a
        # linked stretch having never been offered the calibration that only a
        # linked stretch preserves. Re-enable it and say so; do not move them.
        if linked and not self._view_linked:
            self._view_linked = True
            here = self.current_stage_id()
            self._rebuild_stages()
            self._go_to_id(here, user_initiated=False)
            self.log_panel.append_info(
                "Colour is available again — go back to it if you want "
                "photometric calibration, which only a linked stretch keeps.")
            # The rebuild replaced the panel: the pick goes on the NEW one, or
            # the preview showed the pick while Apply committed the old slider
            # (review 2026-09-29; the preview must be what Apply commits).
            panel = self._panel
            panel.stretch_linked = linked
        panel.stretch_slider.setValue(round(parse_stretch_option(option) * 100))
        # The linkage is half of what Apply commits, and an unchanged amount
        # fires no slider signal: re-read Apply's state here.
        self._sync_step_controls()

    def _sync_stretch_preview(self) -> None:
        """On the Stretch step, show what Apply will actually commit.

        Arriving at the step used to leave the canvas showing the ordinary
        display of a LINEAR image — which to_rgb8 autostretches purely so you can
        see anything — while Apply committed apply_stretch(base, slider). Two
        different transforms, so pressing Apply without touching the slider
        changed the picture: measured on a real M 45 master, +8.9% mean
        brightness with 94.7% of pixels moving by more than one 8-bit step.

        Called from _refresh, where navigation, undo, redo and apply all
        converge. Skipped once the step HAS been applied: project.current() is
        already the result, so re-rendering would repeat a 0.3 s stretch for no
        visible change — and, less obviously, _show_preview resets the
        before/after peek, so rendering unconditionally breaks Space on an
        applied step. That second reason was found by mutation, not by design.
        """
        if (self.project is None or self.current_stage_id() != "stretch"
                or not hasattr(self._panel, "stretch_slider")):
            return
        if any(n == STEP_NAME["stretch"] for n, _ in self.project.entries()):
            return
        self._render_stretch_preview()

    def _render_stretch_preview(self) -> None:
        """Non-committing live preview of the Stretch aggressiveness."""
        if self.project is None or self.current_stage_id() != "stretch":
            return
        img = self._preview_base("stretch")
        amount = (self._stretch_pending if self._stretch_pending is not None
                  else self._panel.stretch_slider.value() / 100.0)
        # linked from the panel, so the live preview equals what Apply commits.
        # "Probably the same" is a bug (CLAUDE.md).
        linked = bool(getattr(self._panel, "stretch_linked", True))
        self._request_preview("stretch", (amount, linked), lambda: _display(
            apply_stretch(img, amount, linked=linked).data))

    # --- saturation live preview (global + lazy cached-split nebula boost) ---
    def _setup_saturation(self) -> None:
        """On entering Saturation, prepare what the Nebula slider needs — the star
        split and its nebula mask — as De-green Stars and Star Reduction do.
        It used to wait for the first raise of the slider, so the first touch
        started a separation that locked the step (Andreas, 2026-10-05: the step
        felt "sluggish and difficult"). The mask is built once here too: rebuilt
        on every tick it was 0.9 s of a 1.2 s tick at 8.3 MP, 7.4 of 8.3 s at
        33 MP, on the UI thread."""
        self._sat_pending = None
        if self.project is None or not hasattr(self._panel, "neb_slider"):
            return
        # Before the split has run there is no path to name yet, so this is the
        # only place that still previews the choice from the settings.
        self._panel.neb_status.setText(
            "" if preferred_splitter(self.settings) is not None else _FREE_STAR_NOTE)
        self._prepare_saturation(self._preview_base("saturation"))

    def _sat_ready(self, base) -> bool:
        """Are the split and its mask in hand for THIS base? A base that changed
        under the step (Trim appends before Saturation) is not ready."""
        sig = self._sr_sig(base)
        return bool(self._sat_layers and self._sat_layers[0] == sig
                    and self._sat_mask and self._sat_mask[0] == sig)

    def _prepare_saturation(self, base, *, retry_failed: bool = False) -> bool:
        """Start the split + mask job for `base` unless it is ready, pointless
        (mono) or something is already running — a project reopened at this step
        rebuilds the panel several times, and each rebuild used to start its own
        split. Callers retry from the Nebula slider and Apply, so a failed,
        cancelled or skipped run, or a base that changed, is never final.
        Returns True when the layers are ready now."""
        if not base.is_color:
            return True                 # nebula_saturate leaves mono unchanged
        if self._sat_ready(base):
            return True
        if self._busy:
            return False
        sig = self._sr_sig(base)
        # A split that failed or was cancelled for this base is retried by a
        # deliberate act (the Nebula slider moving, Apply), not by every touch
        # of the step — a broken StarX would fail again on each gesture.
        if self._sat_failed == sig and not retry_failed:
            return False
        self._sat_failed = sig            # cleared when the result lands
        hit = self._cached_layers(base)           # on the UI thread (A4)
        label = "Preparing nebula mask…" if hit else "Separating stars…"

        def prepare():
            starless, stars, tag = hit if hit else self._split_tagged(base)
            return starless, stars, tag, nebula_mask(starless)

        self._run_busy(prepare, lambda payload: self._on_sat_split(sig, payload),
                       label, "Star separation failed")
        return False

    def _on_sat_change(self, amount: float, nebula: float) -> None:
        """A Saturation slider moved: stash both values; lazily split for the
        nebula boost; (re)start the debounce."""
        prev_neb = self._sat_pending[1] if self._sat_pending is not None else 0.0
        self._sat_pending = (amount, nebula)
        if nebula > 0.0:
            # Only the Nebula slider's own move retries a failed split.
            self._prepare_saturation(self._preview_base("saturation"),
                                     retry_failed=nebula != prev_neb)
        self._sat_timer.start(90)
        self._sync_step_controls()

    def _on_sat_split(self, sig, layers) -> None:
        # Before the stage check: a finished split is never thrown away.
        self._remember_split(None, layers[0], layers[1], layers[2], sig=sig)
        if self._sat_failed == sig:
            self._sat_failed = None
        if self.current_stage_id() != "saturation":
            return
        self._sat_layers = (sig, layers[0], layers[1], layers[2])
        self._sat_mask = (sig, layers[3]) if len(layers) > 3 else None
        if hasattr(self._panel, "neb_status"):
            self._panel.neb_status.setText(self._split_note(layers[2]))
        self._render_saturation_preview()

    def _sat_result(self, base, amount, nebula):
        """The Saturation output for the given base: nebula boost (from the cached
        split, when available) then the global saturate. Falls back to global-only
        when the split isn't ready."""
        return _sat_compute(base, amount, nebula, self._sat_inputs(base, nebula))

    def _sat_inputs(self, base, nebula):
        """(starless, stars, mask) for the nebula boost on `base`, or None. Read
        on the UI thread, which owns the split cache."""
        if nebula > 0.0 and self._sat_layers and self._sat_layers[0] == self._sr_sig(base):
            _, starless, stars, _path = self._sat_layers
            mask = (self._sat_mask[1] if self._sat_mask
                    and self._sat_mask[0] == self._sat_layers[0] else None)
            return starless, stars, mask
        return None

    def _render_saturation_preview(self) -> None:
        """Non-committing live preview of Saturation + Nebula boost."""
        if self.project is None or self.current_stage_id() != "saturation":
            return
        if self._sat_pending is not None:
            amount, nebula = self._sat_pending
        else:
            amount = self._panel.sat_slider.value() / 100.0
            nebula = self._panel.neb_slider.value() / 100.0
        base = self._preview_base("saturation")
        layers = self._sat_inputs(base, nebula)
        self._request_preview(
            "saturation", (amount, nebula, layers is not None,
                           layers is not None and layers[2] is not None),
            lambda: _display(_sat_compute(base, amount, nebula, layers).data))

    def _apply_saturation(self, amount: float, nebula: float) -> None:
        """Commit Saturation (+ Nebula boost) using the cached split — instant."""
        if self.project is None or self._busy:
            return
        # Readiness BEFORE truncating: a refused Apply must leave the history
        # as it found it. The preview base is the image Apply would start from.
        if nebula > 0.0 and not self._prepare_saturation(
                self._preview_base("saturation"), retry_failed=True):
            # Committing without the boost would record one that is not in the
            # picture — and not what export or a recipe replay produce.
            self._show_output("Preparing the nebula boost — press Apply again when it is ready.")
            return
        if not self._truncate_for("saturation", "Apply"):
            return
        base = self.project.current()
        result = self._sat_result(base, amount, nebula)
        self.project.run_step(_PrecomputedStep("Saturation", result), (amount, nebula))
        self._mark_dirty()
        self.log_panel.append_entry(
            format_log_entry("Saturation", self._sat_log_option(amount, nebula), None))
        self._clear_warning()
        self._clear_pending("saturation")
        self._refresh()

    # --- local contrast live preview ---
    def _on_lc_change(self, amount: float) -> None:
        """The Local Contrast slider moved: stash the value and (re)start debounce."""
        self._lc_pending = amount
        self._lc_timer.start(90)
        self._sync_step_controls()

    def _render_lc_preview(self) -> None:
        """Non-committing live preview of the current Local Contrast setting."""
        if self.project is None or self.current_stage_id() != "local_contrast":
            return
        img = self._preview_base("local_contrast")
        amount = (self._lc_pending if self._lc_pending is not None
                  else self._panel.lc_slider.value() / 100.0)
        self._request_prepared("local_contrast", "_lc_prep", lc_prepare, lc_apply, img, amount)

    # --- recover core live preview ---
    def _on_recover_change(self, amount: float) -> None:
        """The Recover Core slider moved: stash the value and (re)start debounce."""
        self._recover_pending = amount
        self._recover_timer.start(90)
        self._sync_step_controls()

    def _render_recover_preview(self) -> None:
        """Non-committing live preview of the current Recover Core setting."""
        if self.project is None or self.current_stage_id() != "recover_core":
            return
        img = self._preview_base("recover_core")
        amount = (self._recover_pending if self._recover_pending is not None
                  else self._panel.recover_slider.value() / 100.0)
        self._request_prepared("recover_core", "_recover_prep", recover_prepare,
                               recover_apply, img, amount)

    # --- curves live preview ---
    def _curve_option(self, points):
        """The whole matrix: the inline editor's RGB curve plus every other slot
        set in the large editor. ONE place, used by the preview and by the
        commit, so what is on screen is what Apply produces."""
        option = dict(self._curve_matrix)
        option[curve_key("rgb", "all")] = list(points)
        return normalize_curves(option)

    def _fit_curves_panel(self) -> None:
        """Curves on small screens (Andreas, 2026-09-26): where the step area
        cannot hold the inline editor, hide it and offer only the large one.
        The inline editor stays in the panel, hidden — it is the state the
        large editor seeds from and writes back to, and what Apply commits.
        The need is measured once with the editor showing and kept, so hiding
        it (which shrinks the panel) cannot flip the answer back."""
        p = self._panel
        editor = getattr(p, "curve_editor", None)
        if editor is None or not shiboken6.isValid(editor):
            return
        if getattr(p, "inline_need", None) is None:
            if not editor.isVisibleTo(p):
                return
            p.inline_need = p.minimumSizeHint().height()
        room = self._side.scroll.viewport().height()
        inline = room >= p.inline_need
        if editor.isVisibleTo(p) != inline:
            editor.setVisible(inline)
        if inline:
            # 320 px where there is room — its size on main, which is what he
            # sees at his own window size — and smaller only in the band
            # between, down to 240. The editor has no size hint of its own, so
            # a minimum IS its size (review 2026-09-26: 240 everywhere was 25%
            # smaller at 2364x1100).
            spare = room - p.inline_need
            editor.setMinimumHeight(min(_CURVE_FULL, _CURVE_MIN + spare))
        p.expand_btn.setText("Open large editor…" if inline else "Open curve editor…")

    def _seed_curves(self, panel) -> None:
        """Build Curves showing what it last applied to THIS picture: the RGB
        curve in the editor, every other slot in the matrix. Built at identity,
        a revisit showed a straight line and a nudge replaced the applied curve;
        a reopened project lost every slot on the next Apply; and opening a
        project kept the previous picture's R/G/B slots, applied unseen
        (2026-10-05). Unapplied edits go with the panel, as on every step."""
        committed = normalize_curves(self._committed_option("curves"))
        rgb = committed.pop(curve_key("rgb", "all"), None)
        self._curve_matrix = committed
        if rgb:
            editor = panel.curve_editor
            editor.blockSignals(True)        # seeding is not an edit
            editor.set_points(rgb)
            editor.blockSignals(False)

    def _on_curves_dialog_apply(self, curves) -> None:
        """The large editor returns the whole matrix. Split it: RGB/all goes
        back to the inline editor (which is the only slot it can show), the rest
        is held here."""
        curves = normalize_curves(curves)
        rgb = curves.pop(curve_key("rgb", "all"), [(0.0, 0.0), (1.0, 1.0)])
        self._curve_matrix = curves
        self._panel.curve_editor.set_points(rgb)   # emits -> preview
        # The matrix is part of what Apply commits. set_points' emit already
        # re-syncs; this makes the dependency explicit rather than incidental.
        self._sync_step_controls()

    def _on_curve_change(self, points) -> None:
        """The curve was edited: stash the points and (re)start debounce."""
        self._curve_pending = list(points)
        self._curve_timer.start(90)
        self._sync_step_controls()

    def _render_curve_preview(self) -> None:
        """Non-committing live preview of the current curve."""
        if self.project is None or self.current_stage_id() != "curves":
            return
        img = self._preview_base("curves")
        points = (self._curve_pending if self._curve_pending is not None
                  else self._panel.curve_editor.points())
        option = self._curve_option(points)
        self._request_preview("curves", option,
                              lambda: _display(apply_curves(img, option).data))

    def _on_curve_preset(self, kind: str) -> None:
        """Reset or Add-contrast preset button: seed the editor's points."""
        if self.project is None or self.current_stage_id() != "curves":
            return
        if kind == "add_contrast":
            pts = gentle_s_points(self._preview_base("curves").data)
        else:
            pts = [(0.0, 0.0), (1.0, 1.0)]
        self._panel.curve_editor.set_points(pts)   # emits curveChanged -> preview

    def _open_background_paint(self) -> None:
        """Background's painted route: the editor, then a commit like any step.

        Asks about later work BEFORE the editor opens — after ten minutes of
        painting is the wrong moment to learn Apply discards Curves — but
        truncates only on Apply, so Cancel leaves the history as it was. The
        editor sees the image the commit will run on, which on a revisit is
        not `current()`: that already holds the old Background."""
        if self.project is None or self._busy or self.current_stage_id() != "background":
            return
        target = self._truncation_target("background")
        if not self._confirm_truncation("background", target, "Apply"):
            return
        from .background_paint_dialog import BackgroundPaintDialog
        committed = self._committed_option("background")
        dlg = BackgroundPaintDialog(
            self.project.state_at(target),
            option=committed if is_painted(committed) else None,
            parent=self,
            on_apply=lambda opt, result=None: self.apply_current(
                opt, confirmed=True, result=result))
        # ApplicationModal for the reason given in _open_curves_dialog.
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.exec()
        dlg.deleteLater()      # parented, it outlived exec() holding the base and its result

    def _open_curves_dialog(self) -> None:
        """The big curve editor. Seeded with whatever is in the inline one, and
        it hands its points straight back to it — so the two surfaces are one
        state, and Apply Curves still commits from the same place."""
        if self.project is None or self._busy:
            return
        from .curves_dialog import CurvesDialog
        base = self._preview_base("curves")
        dlg = CurvesDialog(base,
                           curves=self._curve_option(
                               self._panel.curve_editor.points()),
                           parent=self,
                           on_apply=self._on_curves_dialog_apply)
        # ApplicationModal, NOT WindowModal. A window-modal dialog with a parent
        # is drawn by macOS as a SHEET, glued to the parent's title bar and
        # immovable — which is right for a file picker and wrong for an editor
        # you work in: Andreas could resize this window but not put it anywhere
        # (2026-09-05, on a 14004 px mosaic). Application-modal keeps the same
        # "finish here before going back" behaviour in an ordinary movable
        # window. The file-dialog rule in ui/file_dialogs.py is unaffected.
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.exec()

    # --- green fringe live preview (cached StarX split) ---
    def _fringe_preceding(self) -> set:
        """Names of the steps that precede De-green Stars — the predecessors
        a commit preserves (and whose state the split runs on)."""
        return names_before("green_fringe")

    def _fringe_base(self):
        """The pre-Remove-Green-Fringe image the split + commit both operate on."""
        return self.project.state_at(
            self._leading_kept(self.project.entries(), self._fringe_preceding()))

    def _setup_green_fringe(self) -> None:
        """On entering De-green Stars: run the split (StarX, or the free
        fallback without RC-Astro) once, off-thread, and cache it. The toggle
        then previews the instant de-green recombine. A cached split for the
        same base is reused; without RC-Astro a note is shown but the
        toggle/Apply stay enabled."""
        self._fringe_pending = None
        if self.project is None:
            return
        panel = self._panel
        has_split = preferred_splitter(self.settings) is not None
        if not has_split and hasattr(panel, "fringe_status"):
            panel.fringe_status.setText(_FREE_STAR_NOTE)
        # (fall through — _fringe_prepare runs a real split when ANY splitter is
        # configured, or just builds a star mask without one; the busy label
        # below has to match whichever one is actually about to happen.)
        base = self._fringe_base()
        sig = self._sr_sig(base)
        busy_label = "Separating stars…" if has_split else "Building star mask…"
        if self._fringe_layers and self._fringe_layers[0] == sig:
            self._fringe_ready = True
            if hasattr(panel, "fringe_status"):
                panel.fringe_status.setText(self._fringe_status_text())
            self._render_fringe_preview()
            self._sync_step_controls()      # enables slider + Apply (readiness)
            return
        if has_split:
            # The shared store, 5th client — looked up HERE, on the UI thread
            # that writes it, not inside the worker.
            hit = self._cached_layers(base)
            if hit:
                self._on_fringe_split(sig, ("split", hit[0], hit[1], hit[2]))
                return
        self._fringe_ready = False
        # (status left as is: see the Saturation note on C5)
        self._sync_step_controls()
        self._run_busy(lambda: self._fringe_prepare(base),
                       lambda payload: self._on_fringe_split(sig, payload),
                       busy_label,
                       "Star separation failed" if has_split else "Star mask failed")

    def _fringe_prepare(self, base):
        """Off-thread: build what the fringe preview de-greens. StarX gives a
        clean (starless, stars) split we can de-green cleanly; without RC-Astro
        the split can't isolate a broad chromatic halo, so we cache a widened
        star-neighbourhood mask and de-green the image in place inside it."""
        # preferred_splitter, NOT rcastro_valid — this was the last surface still
        # asking for RC-Astro by name (2026-09-19). The consequence was not a
        # subtle quality difference: removing RC-Astro to try StarNet2 silently
        # switched this step to the star-MASK path, which is a different
        # operation on the whole image. Measured on a real NGC 7635 master, the
        # committed change is 0.000863 mean absolute through the split and
        # 0.000145 through the mask — which is why the step read as "does not
        # really do anything".
        if preferred_splitter(self.settings) is not None:
            # No cache lookup or write here: this is the worker thread and
            # `_splits` is UI-thread state. _setup_green_fringe looked it up
            # before dispatch; _on_fringe_split remembers the result.
            starless, stars, tag = self._split_tagged(base)
            return ("split", starless, stars, tag)
        # The mask is built HERE, off-thread and once, not in _fringe_result:
        # star_mask on a 4331x3464 frame is not a per-toggle cost.
        return ("mask", base, star_mask(base, FRINGE_MASK_SCALE), "")

    def _fringe_status_text(self) -> str:
        """What the panel says once the layers are ready.

        Names the path rather than staying blank on the StarX branch: the two
        implementations behave differently enough that "which one ran" is part
        of reading the result, not a detail.
        """
        label = self._fringe_path_label()
        if label and label != "mask":
            # Says "nothing to remove" out loud because that is the common
            # case: only pixels that read green move, and a clean stack often
            # has none. Without this the honest result is indistinguishable
            # from a broken step — which is exactly how it read.
            tool = {"StarX": RC_PRODUCT_NAMES["StarX"], "StarNet2": "StarNet2"}.get(label)
            lead = f"Using {tool}: only" if tool else "Only"
            return (f"{lead} the stars layer is touched, "
                    "and only where it is actually green. No visible change "
                    "means there was no green to remove.")
        # NOT _FREE_STAR_NOTE, which is shared with Star Reduction and
        # Saturation and only says which split ran.
        # Here it is a different operation: the whole image is de-greened
        # inside a star mask, so the sky moves too.
        return ("Using Nocturne's built-in star detection — de-greens the whole "
                "image inside a star mask, so background colour shifts too.")

    def _fringe_path_label(self) -> str:
        """Which of the two quite different implementations actually ran.

        StarX de-greens a stars layer and screen-recombines, touching almost
        nothing off the stars. Without it the free path de-greens the WHOLE
        image inside a dilated star mask, which on a dense field moves the sky
        more than the stars. Same button, same toggle, same step name — and
        nothing anywhere said which one you got, which is why telling them
        apart took a measurement rather than a glance.
        """
        if not self._fringe_layers:
            return ""
        if self._fringe_layers[1] != "split":
            return "mask"
        # The tool that actually ran — "StarX", "StarNet2" or "free". This said
        # `or "StarX"`, which turned "I do not know" into a specific PAID tool:
        # users with no RC-Astro were told RC-Astro had run. "split" is the
        # honest answer — a real separation happened and the tool is unknown —
        # and _fringe_status_text names a tool only when there is one to name.
        return self._fringe_layers[4] or "split"

    def _fringe_result(self, strength) -> AstroImage:
        return _fringe_compute(self._fringe_layers, strength)

    def _on_fringe_split(self, sig, payload) -> None:
        if payload[0] == "split":
            # Here, on the UI thread, and before the stage check.
            self._remember_split(None, payload[1], payload[2], payload[3], sig=sig)
        if self.current_stage_id() != "green_fringe":
            return
        self._fringe_layers = (sig,) + tuple(payload)
        self._fringe_ready = True
        if hasattr(self._panel, "fringe_status"):
            # _fringe_status_text(), same as the cached-split branch in
            # _setup_green_fringe. This used to set "" (StarX) or the generic
            # free-star note, so the text that actually names which of the two
            # implementations ran only ever appeared on a SECOND visit.
            self._panel.fringe_status.setText(self._fringe_status_text())
        self._render_fringe_preview()
        # Readiness, not setEnabled: on only if nothing else is still running.
        self._sync_step_controls()

    def _render_fringe_preview(self) -> None:
        if (self.project is None or self.current_stage_id() != "green_fringe"
                or not self._fringe_ready or not self._fringe_layers):
            return
        # Read the Amount slider when nothing is pending, exactly as Star
        # Reduction does. Before the slider existed this fell back to 0.0, which
        # was right when Apply had one fixed action — but with a control on
        # screen it would show an UNCHANGED image while the slider read 100 and
        # Apply committed 100. The preview has to equal what Apply commits.
        strength = (self._fringe_pending if self._fringe_pending is not None
                    else (self._panel.fringe_slider.value() / 100.0
                          if hasattr(self._panel, "fringe_slider") else 0.0))
        layers = self._fringe_layers
        self._request_preview("green_fringe", (strength, layers[0], layers[1]),
                              lambda: _display(_fringe_compute(layers, strength).data))

    def _apply_green_fringe(self, strength) -> None:
        if self.project is None or not self._fringe_ready or self._busy or not self._fringe_layers:
            return
        if not self._truncate_for("green_fringe", "Apply"):
            return
        base = self.project.current()
        result = self._fringe_result(strength)
        self.project.run_step(_PrecomputedStep("De-green Stars", result), float(strength))
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "De-green Stars",
            self._step_log_label("green_fringe", float(strength),
                                 self._fringe_path_label() or None),
            rms_delta(base, result)))
        self._clear_warning()
        self._clear_pending("green_fringe")
        self._refresh()

    # --- star reduction live preview (cached StarX split) ---
    def _sr_preceding(self) -> set:
        """Names of the steps that precede Star Reduction — the predecessors an
        Apply-Star-Reduction preserves (and whose state the split runs on)."""
        return names_before("star_reduction")

    def _sr_base(self):
        """The pre-Star-Reduction image the split + commit both operate on."""
        return self.project.state_at(
            self._leading_kept(self.project.entries(), self._sr_preceding()))

    @staticmethod
    def _sr_sig(img):
        """A cheap fingerprint of the base image so a cached split can be reused
        when the user re-enters the step without changing the upstream pipeline.

        The hash is not decoration. shape + mean + std alone are INVARIANT under
        a mirror and under a 180 rotate — measured 2026-09-19, an image and its
        flip produce byte-identical signatures — so after a Flip the cache would
        hand back the unflipped split and every consumer would work against
        mirrored layers: stars reduced where there are none, colour balanced
        against the wrong starless frame. Nothing about the result would look
        like a caching bug.

        Every 8th pixel in each axis: ~2 MB of a 33 Mpx frame, about a
        millisecond, and it cannot survive a reordering of the image.
        """
        data = img.data
        sample = np.ascontiguousarray(data[::8, ::8])
        return (data.shape,
                round(float(data.mean()), 6),
                round(float(data.std()), 6),
                hashlib.blake2b(sample, digest_size=16).hexdigest())

    def _solve_sig(self):
        """Framing fingerprint for the plate-solve cache: image shape + the
        geometry ops (Crop/Rotate/Flip) in history. The WCS is invariant under
        every TONAL step — background, colour, deconvolution, stretch, denoise,
        star reduction, … don't move stars, they only change pixel values — so a
        solve stays valid until the FRAMING changes. Keying on geometry (not
        pixel content) means we solve ONCE while the stars are still crisp and
        reuse that solution through the star-degrading steps, instead of
        re-solving a heavily-processed image that ASTAP may no longer solve. Only
        Crop/Rotate/Flip change this signature and force a re-solve."""
        if self.project is None:
            return None
        h, w = self.project.current().data.shape[:2]
        geo = tuple((n, repr(o)) for n, o in self.project.entries() if n in GEOMETRY_NAMES)
        return (h, w, geo)

    def _setup_star_reduction(self) -> None:
        """On entering Star Reduction: run the split (StarX, or the free
        fallback without RC-Astro) once, off-thread, and cache it. The slider
        then previews the fast wing-curve instantly. A cached split for the
        same base is reused; without RC-Astro a note is shown but the
        slider/Apply stay enabled."""
        self._sr_pending = None
        if self.project is None:
            return
        panel = self._panel
        if preferred_splitter(self.settings) is None and hasattr(panel, "sr_status"):
            panel.sr_status.setText(_FREE_STAR_NOTE)
        base = self._sr_base()
        sig = self._sr_sig(base)
        hit = self._cached_layers(base)
        if hit:
            # Already split for these exact pixels — by this step on a previous
            # visit, or by Saturation, Colour Balance or Narrowband. No rerun.
            self._sr_layers = (sig, hit[0], hit[1], hit[2])
            self._sr_ready = True
            if hasattr(panel, "sr_slider"):
                panel.sr_status.setText(self._split_note(self._sr_layers[3]))
            self._render_sr_preview()
            self._sync_step_controls()      # enables slider + Apply (readiness)
            return
        self._sr_ready = False
        # (status left as is: see the Saturation note on C5)
        self._sync_step_controls()
        self._run_busy(lambda: self._split_tagged(base),
                       lambda layers: self._on_sr_split(sig, layers),
                       "Separating stars…", "Star separation failed")

    def _on_sr_split(self, sig, layers) -> None:
        """The split finished: cache it, and mark the step ready unless the
        user has already left Star Reduction."""
        # Before the stage check: a finished split is never thrown away.
        self._remember_split(None, layers[0], layers[1], layers[2], sig=sig)
        if self.current_stage_id() != "star_reduction":
            return
        self._sr_layers = (sig, layers[0], layers[1], layers[2])
        self._sr_ready = True
        if hasattr(self._panel, "sr_slider"):
            self._panel.sr_status.setText(self._split_note(layers[2]))
        self._render_sr_preview()
        # Readiness, not setEnabled: on only if nothing else is still running.
        self._sync_step_controls()

    def _on_fringe_change(self, amount: float) -> None:
        """The De-green Stars Amount slider moved: stash it and restart debounce."""
        self._fringe_pending = amount
        if self._fringe_ready:
            self._fringe_timer.start(90)
        self._sync_step_controls()

    def _on_sr_change(self, amount: float) -> None:
        """The Star Reduction slider moved: stash the value and (re)start debounce."""
        self._sr_pending = amount
        if self._sr_ready:
            self._sr_timer.start(90)
        self._sync_step_controls()

    def _render_sr_preview(self) -> None:
        """Non-committing live preview of the current reduction against the cached
        split — the fast wing-curve, so it tracks the slider instantly."""
        if (self.project is None or self.current_stage_id() != "star_reduction"
                or not self._sr_ready or not self._sr_layers):
            return
        amount = (self._sr_pending if self._sr_pending is not None
                  else self._panel.sr_slider.value() / 100.0)
        if amount == 0.0:
            # What Apply commits at 0 (_apply_star_reduction): the image itself,
            # not the recombined split. Through the runner all the same, so an
            # older value still computing cannot land on top of it.
            base = self._sr_base()
            self._request_preview("star_reduction", amount, lambda: _display(base.data))
            return
        sig, starless, stars, _path = self._sr_layers
        self._request_preview("star_reduction", (amount, sig), lambda: _display(
            reduce_stars(starless, stars, amount).data))

    def _apply_star_reduction(self, amount) -> None:
        """Commit the reduction at the current amount using the cached split — no
        StarX rerun, so Apply is instant.

        At 0 it commits the image unchanged and never needs the split — the
        same identity StarReductionStep returns before any separator runs, so a
        recipe replay and this commit agree."""
        if self.project is None or self._busy:
            return
        zero = float(amount) == 0.0
        if not zero and (not self._sr_ready or not self._sr_layers):
            return
        if not self._truncate_for("star_reduction", "Apply"):
            return
        if zero:
            result, tag = self.project.current().copy(), None
        else:
            _, starless, stars, tag = self._sr_layers
            result = reduce_stars(starless, stars, float(amount))
        self.project.run_step(_PrecomputedStep("Star Reduction", result), float(amount))
        self._mark_dirty()
        self.log_panel.append_entry(format_log_entry(
            "Star Reduction", self._step_log_label("star_reduction", float(amount), tag),
            None))
        self._clear_warning()
        self._clear_pending("star_reduction")
        self._refresh()

    # --- history ---
    def _reset_image(self) -> None:
        if self.project is None or self._busy:
            return
        resp = QMessageBox.question(
            self, f"{APP_NAME} — Reset",
            "Discard all edits and start over from the loaded image?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        # Ask the project for its own base rather than keeping a private copy.
        # A _source_base attribute set only in open_image is a second copy of a
        # fact the project already holds at index 0, and _open_project restored
        # _source_label without it — so Reset raised AttributeError on every
        # loaded bundle while working fine on a freshly-opened FITS.
        bundle = self._project_path
        project = self.project      # the worker reads state 0: never `self` there

        def after() -> None:
            if bundle:
                self._project_path = bundle   # same project, still its own file
                # The bundle on disk still holds the edits we just discarded, so the
                # session no longer matches it. open_image clears _dirty for the
                # freshly-opened case, which is not this one.
                self._dirty = True
                self._update_title()

        # Cancellable: the edits are only discarded once the reset lands.
        self._open_in_background(lambda: project.state_at(0), self._source_label,
                                 busy_label="Resetting…", fail_label="Could not reset",
                                 after=after)

    def _stage_for_step_name(self, name):
        """Map a history step name to the stepper stage that produced it, for
        undo/redo navigation. Geometry -> Crop, Enhancements taps ->
        Enhancements, Colour Tint (a Color-step button, no own stage) -> Color.
        Toolbar-tool steps (Narrowband, Star Spikes) have no stepper stage ->
        None (stay put). De-green Sky has its own stage now, so its STEP_NAME
        id ("remove_green") already matches a real stage id and needs no
        special case — it falls straight through to the `return sid` below."""
        if not name:
            return None
        if name == ORIENT_NAME:
            # A toolbar tool like Narrowband: Undo of a finishing turn stays
            # put instead of dropping you on the Crop stage (review 2026-11-15).
            return None
        if name in GEOMETRY_NAMES:
            return "crop"
        if name in ENHANCE_NAMES:
            return "enhancements"
        sid = {sname: s for s, sname in STEP_NAME.items()}.get(name)
        if sid == "tint":   # applied on the Color step
            return "color"
        return sid

    def _navigate_to_step(self, name) -> None:
        """Jump the stepper to the stage that owns `name`, if it is a reachable
        (enabled) stage; otherwise just refresh in place (toolbar tools, unknown)."""
        sid = self._stage_for_step_name(name)
        target = next((i for i, s in enumerate(self._stages)
                       if s.id == sid and s.enabled), None) if sid else None
        if target is not None:
            self._go_to(target, user_initiated=False)
        else:
            self._refresh()

    def _reset_step_lines(self) -> None:
        """Only states written after this point get a remembered line: a
        reopened project's states were written by the open, and an Export or a
        note logged on one of them is not the line of the step that made it."""
        self._step_lines = {}
        p = self.project
        self._step_lines_from = p.writes_so_far if p is not None else -1

    def _remember_step_line(self, text: str) -> None:
        """The first step-log line after a state is written is that step's own
        line (e.g. "De-green Stars (on (StarX)) · Δ1.0%"), kept so Undo and Redo
        can say what they reversed instead of a bare "Undo" (Andreas,
        2026-10-08). Keyed by the state's token, so a re-apply at the same
        position gets its own line."""
        p = self.project
        if p is None or p.position == 0:
            return
        token = p.state_token(p.position)
        # Only the state written last: a Reset jumps back to an older state
        # and logs there, and that line is not the line of the step that
        # made the older state.
        if token[2] > self._step_lines_from and token[2] == p.writes_so_far:
            self._step_lines.setdefault(token, text)

    def _step_line(self, index: int) -> str:
        """What state `index`'s step logged; for a state from before this
        session (a reopened project) its name and plain option."""
        line = self._step_lines.get(self.project.state_token(index))
        if line is not None:
            return line
        name, option = self.project.entries_through(index)[-1]
        return _plain_step_line(name, option)

    def _undo(self) -> None:
        # Never under a running step: undoing a Crop while Colour calibrated left
        # the history reading ['Color'] with the crop still in the pixels.
        if self._busy or not (self.project and self.project.can_undo()):
            return
        entries = self.project.entries()
        affected = entries[-1][0] if entries else None   # step being reverted
        line = self._step_line(self.project.position)
        self.project.undo()
        self._mark_dirty()
        self.log_panel.append_reversal(f"\u21b6 Undo: {line}")
        self._navigate_to_step(affected)

    def _redo(self) -> None:
        if self._busy or not (self.project and self.project.can_redo()):
            return
        self.project.redo()
        self._mark_dirty()
        entries = self.project.entries()
        affected = entries[-1][0] if entries else None   # step just re-applied
        self.log_panel.append_reversal(f"\u21b7 Redo: {self._step_line(self.project.position)}")
        self._navigate_to_step(affected)

    def _trim(self) -> None:
        """Cut the edges off the finished image, keeping the whole edit.

        APPENDS rather than reaching back. _apply_geometry would jump_back to the
        leading geometry run and discard every processing step after it — which is
        precisely the problem Trim exists to avoid. run_step at the current
        position simply adds one more step, so undo, provenance and the saved
        bundle all keep working.

        Late geometry is not a hack here: _leading_kept's own docstring notes that
        "geometry ops can append after processing ops" — the history model was
        written to allow it.
        """
        if self.project is None or self._busy:
            return
        if self.project.current().is_linear:
            self._show_warning("Stretch the image first — Trim works on the "
                                "finished picture.")
            return
        self._clear_warning()
        dlg = TrimDialog(self.project.current(), parent=self)
        if not dlg.exec():
            return
        bounds = dlg.bounds()
        if not bounds:
            return
        result = self._step_for("crop").apply(self.project.current(),
                                               CropParams(bounds=bounds))
        # The shape and the region, as a dict: Trim cannot be replayed (a recipe
        # skips it), but the log and the provenance report should still say what
        # it was. The region in Crop's own convention (top, bottom, left, right)
        # and the size it was drawn on; a Trim before 2026-10-17 has the shape only.
        shape = dlg.shape()
        src_h, src_w = self.project.shape_at(self.project.position)[:2]
        self.project.run_step(_PrecomputedStep("Trim", result),
                              {"aspect": shape, "bounds": [int(v) for v in bounds],
                               "source_size": [src_w, src_h]})
        self._mark_dirty()
        h, w = result.data.shape[:2]
        self.log_panel.append_entry(format_log_entry("Trim", shape_label(shape), None,
                                                     dims=(w, h)))
        self._refresh()

    def _orient(self, op: str) -> None:
        """Turn or flip the picture as it stands, keeping the whole edit.

        APPENDS, like Trim: the Crop stage's Rotate / Flip go through
        _apply_geometry, which jumps back to the front and discards every
        processing step (his find, 2026-11-15, with a finished picture). A
        fresh plate solve is turned with the picture instead of going stale: a
        finished, noise-reduced frame often will not solve again."""
        if self.project is None or self._busy:
            return
        from ..core.orient import LABELS, orient_image
        self._clear_warning()
        before = self.project.current()
        shape = before.data.shape[:2]
        fresh = self._solve is not None and self._solve[0] == self._solve_sig()
        result = orient_image(before, op)
        self.project.run_step(_PrecomputedStep(ORIENT_NAME, result), {"turn": op})
        self._mark_dirty()
        h, w = result.data.shape[:2]
        self.log_panel.append_entry(format_log_entry(ORIENT_NAME, LABELS[op], None,
                                                     dims=(w, h)))
        if fresh:
            self._turn_solve(op, shape)
        self._refresh()

    def _turn_solve(self, op: str, shape) -> None:
        """Carry the solve over to the turned framing; left stale (today's
        "solve again") when the solution cannot be turned exactly."""
        import dataclasses
        from ..core.catalog import objects_in_field
        from ..core.orient import orient_wcs
        _sig, res, _objs = self._solve
        wcs = orient_wcs(res.wcs, op, shape)
        if wcs is None:
            return
        h, w = self.project.current().data.shape[:2]
        self._turned_solves[_sig] = self._solve
        res = dataclasses.replace(res, wcs=wcs)
        objs = objects_in_field(wcs, (h, w))
        self._solve = (self._solve_sig(), res, objs)
        self._turned_solves[self._solve[0]] = self._solve
        if self.image_view._annotations is not None:
            self._show_annotations(res, objs, keep_visibility=True)
        self._refresh_object_list(res, objs)

    def _share(self) -> None:
        if self.project is None or self._busy:
            return
        if self.project.current().is_linear:
            # Linear data sits around 0.003, so a straight 8-bit conversion is a
            # near-black image. Refuse rather than export something unusable.
            self._show_warning("Stretch the image first — Share exports what you "
                               "see, and a linear image would come out black.")
            return
        if self._share_pending:
            return
        self._clear_warning()
        snap = self.project.current()
        # Read beside the snapshot, not after the pool round trip: the before
        # must come from the same state as the after.
        position = self.project.position
        video_ready = has_processing(self.project, position)
        data = snap.data
        meta = dict(snap.metadata)
        meta["source_label"] = self._source_label
        if not self._async_enabled:
            self._open_share(_share_rgb8(data), meta, None, position, video_ready)
            return
        # The 8-bit copy is made on the pool: 0.11 s of the 0.33 s the window
        # froze opening Share on the 33 MP M 8 drizzle (2026-10-06).
        gen = self._project_gen
        self._share_pending = True

        def landed(rgb8) -> None:
            # A window closed meanwhile: singleShot with a deleted context
            # object raises out of the slot.
            if not shiboken6.isValid(self):
                return
            self._share_pending = False
            # Deferred, never exec()'d inside a worker's slot: the job's
            # cleanup would wait the dialog's whole life behind it.
            QTimer.singleShot(0, self, lambda: self._open_share(rgb8, meta, gen, position,
                                                                video_ready))

        def failed(exc) -> None:
            self._share_pending = False
            self._show_warning(f"Share could not prepare the image: {exc}")

        run_async(self._pool, lambda: _share_rgb8(data), landed, failed)

    def _open_share(self, rgb8, meta, gen=None, position=None, video_ready=True) -> None:
        """Opens on the picture as it was when Share was pressed. Only a
        replaced workspace drops it: a step started meanwhile lands behind the
        modal dialog harmlessly, and a Share press that silently does nothing
        is the thing ruled out (2026-10-05)."""
        if gen is not None and (gen != self._project_gen or self.project is None):
            return
        dlg = ShareDialog(rgb8, meta, self.settings, parent=self,
                          annotated_rgb8=self._annotated_rgb8(rgb8),
                          annotations_on=self.image_view._annotations is not None,
                          settings_saver=lambda s: save_settings(s, self._settings_path),
                          is_async=lambda: self._async_enabled,
                          before_provider=lambda box, token, p=self.project, at=position:
                              before_rgb8(p, at, box, token),
                          video_ready=video_ready,
                          signature_dir=self._signature_dir,
                          open_settings=lambda parent: self._open_settings(
                              tab="Signature", parent=parent))
        dlg.exec()
        # Share's controls wrote the same settings: bring Export's panel and
        # canvas in line, or Export… would write what neither shows.
        ctl = getattr(getattr(self, "_panel", None), "signature_controls", None)
        if ctl is not None and shiboken6.isValid(ctl):
            ctl.reload()
            self._signature_on = ctl.is_on()
            self._sync_signature_overlay()
        if isinstance(dlg, QObject):    # a test's stand-in is not one
            dlg.deleteLater()           # parented, it outlived exec() with two full frames

    def _annotated_rgb8(self, rgb8):
        """`rgb8` with the plate-solve overlay burned in, or None when there is no
        solution valid for this framing.

        Share previously received raw pixels, so the only way to publish an
        annotated image was a PNG export — which skips the reframing and caption
        that Share exists for. Uses the same primitives and painter as the burned
        export, so a shared image carries exactly the layers the canvas shows."""
        if not self._solve or self._solve[0] != self._solve_sig():
            return None
        from .annotation_render import paint_annotations, scale_for
        from .preview import qimage_to_rgb8, rgb_to_qimage
        import numpy as np
        h, w = rgb8.shape[:2]
        _sig, res, objs = self._solve
        qi = rgb_to_qimage(np.ascontiguousarray(rgb8))
        paint_annotations(qi, self._annotation_primitives(res, objs, (h, w),
                                                          ui_scale=scale_for((h, w))), (h, w))
        # qimage_to_rgb8, not an inline reshape: Qt pads scanlines to a 4-byte
        # boundary, and dividing bytesPerLine() by 3 only works when the width
        # happens to make the padding a whole pixel. Share crashed on any other
        # width — it never showed on a 1080-wide Seestar frame, and a cropped
        # drizzle broke it.
        return qimage_to_rgb8(qi)

    def _upscale(self) -> None:
        if self.project is None or self._busy:
            return
        if self.project.current().is_linear:
            # The upscale splits stars from starless and writes 8-bit intermediates
            # for the external engine; on linear data both come out black.
            self._show_warning("Stretch the image first — Upscale works on the "
                               "stretched image.")
            return
        self._clear_warning()
        snap = self.project.current()
        meta = dict(snap.metadata)
        meta["source_label"] = self._source_label
        img = AstroImage(snap.data.copy(), is_linear=snap.is_linear, metadata=meta)
        # Whichever splitter is configured, not RC-Astro unconditionally: this
        # built an RCAstro from an empty path when none was set, which the
        # upscale then handed to resolve_star_split as though it were real.
        rc = preferred_splitter(self.settings)
        names = {n for n, _o in self.project.entries()}
        denoised = STEP_NAME["noise_sharpen"] in names
        dlg = UpscaleDialog(img, meta, self.settings, rc=rc,
                            on_open_copy=self._open_upscaled, parent=self,
                            denoised=denoised)
        # Export and Open as copy follow this window's switch. Set, not passed:
        # read only when one is pressed, and a stand-in dialog need not know it.
        dlg._is_async = lambda: self._async_enabled
        dlg.exec()
        dlg.deleteLater()      # a parented dialog outlives exec(); each held its pictures

    def _open_upscaled(self, result) -> bool:
        """Open the upscaled copy as a new project. Returns False if the user
        cancelled, so the dialog knows to stay open rather than close on a swap
        that never happened.

        The copy is a NEW project: undo cannot cross it, the log clears and
        Provenance restarts. That is fine to do to an image with nothing at
        stake, and not fine to do silently to unsaved edits.
        """
        if not self._confirm_save_if_dirty():
            return False
        self._open_in_background(result,
                                 f"{os.path.splitext(self._source_label or 'image')[0]}_2x",
                                 busy_label="Opening the upscaled copy…",
                                 fail_label="Could not open the upscaled copy",
                                 cancellable=False)
        return True

    def eventFilter(self, obj, event) -> bool:
        """Space anywhere (except in a text field or while a modal dialog is up)
        toggles the before/after peek."""
        if (event.type() == QEvent.Type.Resize and hasattr(self, "_side")
                and obj is self._side.scroll.viewport()):
            self._fit_curves_panel()        # Curves on small screens
            return False
        if (event.type() == QEvent.Type.Resize and hasattr(self, "_preview_ring")
                and obj is self.histogram_view):
            self._place_preview_ring()      # the ring keeps the histogram's corner
            return False
        if (event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Space
                and not event.isAutoRepeat()
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and QApplication.activeModalWidget() is None):
            from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
            if not isinstance(QApplication.focusWidget(),
                              (QLineEdit, QPlainTextEdit, QTextEdit)):
                self._toggle_peek()
                return True
        if (event.type() == QEvent.Type.KeyPress
                and not event.isAutoRepeat()
                and QApplication.activeModalWidget() is None):
            from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
            typing = isinstance(QApplication.focusWidget(),
                                (QLineEdit, QPlainTextEdit, QTextEdit))
            if (event.key() == Qt.Key.Key_F and not typing
                    and event.modifiers() == Qt.KeyboardModifier.NoModifier):
                self._toggle_fullscreen()
                return True
            # Escape ONLY when fullscreen: the crop box uses it everywhere else,
            # and swallowing it here would break dismissing the box.
            if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
                self._exit_fullscreen()
                return True
        return super().eventFilter(obj, event)

    def _set_peek(self, active: bool) -> None:
        """Single source of truth for peek state + its cue label, so every path that
        exits peek (nav, apply, preview repaint) clears the 'Before' cue too."""
        self._peek_active = active
        self._peek_label.setText("Before — press Space to compare" if active else "")
        self._sync_status_slot()

    def _toggle_peek(self) -> None:
        """Flip the main image between the *current step's* entry state (its before)
        and whatever is on the canvas now (its after — a live preview or the
        committed result), swapping the histogram too. Scoped to the current step,
        so peeking never reveals an earlier step's effect. The only thing Space does."""
        if self.project is None or self._displayed is None:
            return
        self._set_peek(not self._peek_active)
        img = self._peek_before() if self._peek_active else self._displayed
        self._set_canvas(img)
        self.histogram_view.set_image(img)
        self._update_clipping_line()

    def _peek_before(self):
        """The image entering the current step — the same pre-step base a commit
        operates on (WYSIWYG), so Space compares only THIS step's effect. For
        non-processing stages (import/crop/export/enhancements) fall back to the
        previous history state."""
        stage_id = self.current_stage_id()
        if stage_id in PROCESSING_ORDER:
            return self._preview_base(stage_id)
        before, _ = self.project.before_after()
        return before

    def _toggle_before_after(self) -> None:
        if self.project is None:
            self._ba_act.setChecked(False)
            return
        if self._ba_act.isChecked():
            before, _ = self.project.before_after()
            self._compare_img = before
            # linked, or pressing Space on an unlinked view would flip the
            # COLOUR as well as the before/after — two changes for one gesture,
            # and no way to tell which one you are looking at.
            self.image_view.set_compare(
                to_qimage(before, linked=self._view_linked))
        else:
            self._compare_img = None
            self.image_view.set_compare(None)

    # --- exports ---
    def _export_space(self) -> str:
        """The colour space chosen in the panel, or sRGB.

        Falls back rather than raising: the annotated-PNG path reaches this from
        a lambda built before the panel is guaranteed to exist, and an export
        that tags sRGB is far better than one that fails.
        """
        box = getattr(getattr(self, "_panel", None), "space_box", None)
        return box.currentText() if box is not None else "sRGB"

    def _prepare_for_export(self, img, space: str):
        """Convert into `space` and return (image, profile bytes): the one
        convert-then-tag, shared with Batch (colour_profiles.prepare_for_export)."""
        from ..colour_profiles import prepare_for_export
        return prepare_for_export(img, space, linked=self._view_linked)

    # --- the wall ------------------------------------------------------
    #
    # Moved here from the Share dialog on 2026-09-22 (spec 2.4). Share reframes
    # FOR A DESTINATION and composed without the plate, so what it sent differed
    # from what it showed. At Export the finished picture is the picture.

    def _wall_fields(self, stage) -> dict | None:
        """The facts a submission would carry, or None to hide the offer.

        None rather than an empty dict on any other stage: the panel shows the
        block only when it gets something, so the offer cannot appear halfway
        through the pipeline where there is nothing finished to send.
        """
        if getattr(stage, "kind", "") != "export" or self.project is None:
            return None
        from ..core.submit import submission_fields
        handle = (getattr(self.settings, "handle", "") or "").strip()
        # METADATA LIVES ON THE IMAGE, not the window — the same place
        # _share() reads it from. There is no MainWindow.metadata, and guessing
        # there was broke the panel for every stage.
        meta = dict(self.project.current().metadata or {})
        meta["source_label"] = self._source_label
        return submission_fields(meta, handle)

    def _gallery_key(self):
        """Which version of which picture a gallery send is about."""
        if self.project is None:
            return None
        return (self._project_gen, self.project.state_token(self.project.position))

    def _gallery_ready(self) -> bool:
        """Has the version now showing been exported?"""
        return self._exported_key is not None and self._exported_key == self._gallery_key()

    def _gallery_state(self):
        """The last send, if it was of the version now showing."""
        st = self._gallery_send
        return st if st is not None and st.get("key") == self._gallery_key() else None

    def _submit_to_wall(self, target: str) -> None:
        """Compose the finished picture and post it, off the interface thread.

        The image is the EXPORT's own image at SUBMIT_EDGE — not a second
        compose. Nothing is reframed and there is no plate to strip, which is
        the whole reason this lives here now.
        """
        if self.project is None:
            return
        from ..core.submit import SUBMIT_EDGE, submit as _submit

        panel = self._panel
        meta = dict(self.project.current().metadata or {})
        # The typed object is a FALLBACK, never an override: a header is the
        # capture's own record, and the field is only shown when there is none.
        if target and not (meta.get("target") or meta.get("target_solved")):
            meta["target"] = target
        handle = (getattr(self.settings, "handle", "") or "").strip()

        img = self.project.current()
        data = jpeg_bytes(img, SUBMIT_EDGE, linked=self._view_linked)
        sky_wcs = self._sky_wcs_for_send(img, data)

        # run_async, NOT a hand-rolled QRunnable.
        #
        # The first version built its own QRunnable with its own signals object
        # and segfaulted on the first press: QRunnable auto-deletes itself in
        # C++ the moment run() returns, so the queued signal arrived on the main
        # thread pointing at a destroyed QObject —
        # PySide::getWrapperForQObject on freed memory. worker.py exists for
        # exactly this and says so: "otherwise PySide may garbage-collect the
        # QRunnable (and its signals) before QThreadPool runs it." Every other
        # background call in this window already goes through it.
        gen = self._project_gen
        key = self._gallery_key()
        self._gallery_send = {"key": key, "state": "sending", "message": "Sending…"}

        def _land(ok: bool, message: str) -> None:
            # To whatever panel is CURRENT: the one that sent may have been
            # rebuilt (and deleted) while the send was in flight. Only for the
            # picture that sent it — a new image retires the state — and the
            # panel hears it only while it shows the version that was sent.
            if gen != self._project_gen:
                return
            self._gallery_send = {"key": key, "state": "sent" if ok else "failed",
                                  "message": message}
            panel = self._panel
            if hasattr(panel, "wall_finished") and self._gallery_key() == key:
                panel.wall_finished(ok, message)
                self._sync_step_controls()   # re-gates it if another job runs

        def _done(result) -> None:
            ok, message = result
            _land(bool(ok), str(message))

        def _failed(exc) -> None:
            # submit() is documented never to raise, so this is belt and braces
            # — but a panel left saying "Sending…" for ever is the one outcome
            # worse than a refusal.
            _land(False, f"Could not send: {exc}")

        run_async(self._pool, lambda: _submit(data, meta, handle, sky_wcs=sky_wcs),
                  _done, _failed)

    def _sky_wcs_for_send(self, img, data: bytes) -> str | None:
        """The solve, in the uploaded JPEG's pixels, while it still fits the
        picture — else None, and the send goes without it, silently (the
        server falls back to ASTAP). A stale solve sent here would place the
        photo wrongly if the server's star check ever let it through.

        The JPEG's size is READ BACK from its bytes, not computed: thumbnail()
        rounds each axis on its own, and a pixel of difference in the factor
        is a pixel of error at the far edge."""
        if not self._solve or self._solve[0] != self._solve_sig():
            return None
        res = self._solve[1]
        if res is None or res.wcs is None:
            return None
        try:
            import io
            from PIL import Image
            from ..core.submit import sky_wcs_field
            sent_wh = Image.open(io.BytesIO(data)).size
            return sky_wcs_field(dict(res.wcs.to_header()), img.data.shape[:2], sent_wh)
        except Exception:                         # noqa: BLE001 — the picture goes regardless
            return None

    def export_final(self, fmt: str, space: str = "sRGB") -> None:
        if self.project is None or self._busy:
            return
        img = self.project.current()
        self._clear_warning()   # clear any stale error before exporting (parity with apply_current)
        if fmt == "Starless + Stars (two TIFFs)":
            # The same split as every other tool (_split_tagged: StarX, else
            # StarNet2, else the free built-in one). It was RC-Astro-only, the
            # one export most people want and the one a free setup could not make
            # (Andreas, 2026-10-11: "one of the most common usecases").
            folder = file_dialogs.choose_folder(self, "Export starless + stars to…", start_dir(self.settings.base_dir),
                                                accept="Export")
            if not folder:
                return

            used = {}

            def _split():
                src = img
                if src.is_linear:
                    # Before Stretch a picture export carries the canvas's
                    # display stretch (export.display_data). Applied to each
                    # layer on its own, the two files no longer Screen back to
                    # the picture; stretched once, first, they do.
                    from ..core.export import display_data
                    from ..core.image import finite_or_zero
                    src = AstroImage(finite_or_zero(display_data(src, linked=self._view_linked)),
                                     is_linear=False, metadata=dict(src.metadata))
                starless, stars, used["kind"] = self._split_tagged(src)
                sl, icc = self._prepare_for_export(starless, space)
                st, _ = self._prepare_for_export(stars, space)
                save_tiff(sl, os.path.join(folder, "starless.tif"), icc=icc,
                          linked=self._view_linked)
                save_tiff(st, os.path.join(folder, "stars.tif"), icc=icc,
                          linked=self._view_linked)

            def _split_done(_):
                self.log_panel.append_entry(
                    f"Exported starless.tif + stars.tif ({used.get('kind', 'free')})")
                # One of the pair, so Finder opens the folder with it selected.
                self._export_done("starless.tif + stars.tif",
                                  os.path.join(folder, "starless.tif"))

            self._run_busy(_split, _split_done, "Exporting…", "Export failed")
            return
        # Open the dialog on the format the user picked in the app (respect their
        # choice) and suggest a filename from the opened file's stem.
        filters = "TIFF (*.tiff);;PNG (*.png);;FITS (*.fits)"
        selected = {"PNG": "PNG (*.png)", "FITS": "FITS (*.fits)"}.get(
            fmt, "TIFF (*.tiff)")
        ext = {"PNG": ".png", "FITS": ".fits"}.get(fmt, ".tiff")
        stem = os.path.splitext(self._source_label or "export")[0]
        path, _ = file_dialogs.save_file(
            self, "Export", os.path.join(start_dir(self.settings.base_dir), stem + ext),
            filters, selected
        )
        if not path:
            return
        sig = self._solve_sig()
        solved = self._solve is not None and self._solve[0] == sig
        # TIFF and PNG only; FITS and Layers are never signed. None when off.
        layer = self._signature_layer_for_export(img) if fmt not in ("FITS",) else None
        if fmt == "PNG":
            if not path.lower().endswith(".png"):
                path += ".png"
            name = os.path.basename(path)
            panel = self._panel
            burn = solved and hasattr(panel, "burn_annotations") and panel.burn_annotations.isChecked()
            if burn:
                save = lambda img, path: self._save_png_with_annotations(img, path, self._solve[1])
            else:
                def save(i, path):
                    out, icc = self._prepare_for_export(i, space)
                    save_png(out, path, icc=icc, linked=self._view_linked)
        elif fmt == "FITS":
            if not path.lower().endswith((".fits", ".fit")):
                path += ".fits"
            name = os.path.basename(path)
            header = capture_cards(img.metadata)
            header.update(camera_cards(img.metadata))
            if solved:
                header.update(self._solve[1].wcs.to_header())
            save = lambda img, path: save_fits(img, path, header=header or None)
        else:
            if not path.lower().endswith((".tiff", ".tif")):
                path += ".tiff"
            def save(i, path):
                out, icc = self._prepare_for_export(i, space)
                save_tiff(out, path, icc=icc, linked=self._view_linked)
            name = os.path.basename(path)
        if layer is not None:
            # The layer was rendered above, on this thread; the worker only
            # blends. Signature OFF never reaches here: its lambdas run as they
            # always did, so its bytes cannot change.
            from ..core.signature import sign_for_export
            plain = save

            def save(i, path):
                plain(sign_for_export(i, layer, linked=self._view_linked), path)

        def _done(_):
            self.log_panel.append_entry(f"Exported {name}")
            self._export_done(name, path)

        self._run_busy(lambda: save(img, path), _done, "Exporting…", "Export failed")

    # --- signature (Export step) ---------------------------------------------
    def _fill_signature_slot(self, panel) -> None:
        from .signature_controls import SignatureControls
        # Deferred: OK rebuilds this panel, and the link's own label must not be
        # deleted under the click that is still being delivered.
        ctl = SignatureControls(
            self.settings, lambda: save_settings(self.settings, self._settings_path),
            store_dir=self._signature_dir,
            open_settings=lambda: QTimer.singleShot(
                0, self, lambda: self._open_settings(tab="Signature")))
        ctl.set_place_override(self._signature_place)
        ctl.set_on(self._signature_on)
        self._signature_on = ctl.is_on()      # a PNG gone missing turns it off
        ctl.changed.connect(self._on_signature_changed)
        panel.signature_slot.addWidget(ctl)
        panel.signature_controls = ctl
        panel.refresh_options()
        # The canvas shows it only for the formats that carry it.
        panel.format_box.currentTextChanged.connect(
            lambda _f: self._sync_signature_overlay())

    def _on_signature_changed(self) -> None:
        ctl = getattr(self._panel, "signature_controls", None)
        if ctl is not None:
            self._signature_place = ctl.place_override()
            was_on, self._signature_on = self._signature_on, ctl.is_on()
            if self._signature_on and not was_on:
                # At 1280×800 the block opens below the fold: the switch moved
                # and nothing else visibly did (real-picture run, 2026-12-06).
                # Deferred one turn so the block's new height is laid out first.
                QTimer.singleShot(0, self, lambda c=ctl: shiboken6.isValid(c)
                                  and self._side.scroll.ensureWidgetVisible(c, 0, 8))
        self._sync_signature_overlay()

    def _signature_layer(self, shape, metadata):
        """The ONE place a layer is rendered: preview and export both call it,
        so the canvas cannot differ from the file."""
        ctl = getattr(getattr(self, "_panel", None), "signature_controls", None)
        spec = ctl.spec() if ctl is not None else None
        if spec is None:
            return None
        from ..core.signature import capture_details
        from .signature_render import render_signature_layer
        h, w = shape[:2]
        return render_signature_layer(w, h, spec, capture_details(metadata or {}))

    def _sync_signature_overlay(self) -> None:
        """The canvas shows the signature on Export, for TIFF/PNG, while it is on."""
        panel = getattr(self, "_panel", None)
        ctl = getattr(panel, "signature_controls", None)
        layer = None
        if (ctl is not None and self.project is not None and shiboken6.isValid(ctl)
                and self._stage < len(self._stages)
                and self._stages[self._stage].id == "export"
                and panel.format_box.currentText() in ("TIFF (16-bit)", "PNG")):
            if ctl.is_on() and ctl.spec() is None:
                ctl.set_on(True)         # a PNG gone or corrupt: switch off + the note
                self._signature_on = ctl.is_on()
            pos = self.project.position
            shape = self.project.shape_at(pos)
            layer = self._signature_layer(shape, self.project.meta_at(pos))
            if layer is not None and len(shape) == 2:
                from ..core.signature import mono_layer
                layer = mono_layer(layer)    # the file is grey; so is the canvas
        self.image_view.set_signature_overlay(layer)

    def _signature_layer_for_export(self, img):
        """The layer to blend into this export, or None (off, or not possible).

        A PNG that has gone missing is NOT an export failure: the picture goes
        out unsigned, with the note beside the switch."""
        panel = getattr(self, "_panel", None)
        ctl = getattr(panel, "signature_controls", None)
        if ctl is None or not shiboken6.isValid(ctl) or not self._signature_on:
            return None
        if ctl.spec() is None:
            ctl.set_on(True)                  # forgets the missing PNG, shows the note
            self._signature_on = ctl.is_on()
            self._sync_signature_overlay()
            self.log_panel.append_entry("Signature PNG not found: exported without it")
            return None
        layer = self._signature_layer(img.data.shape, img.metadata)
        if layer is None:
            from .signature_controls import NOTE_UNREADABLE
            ctl.show_note(NOTE_UNREADABLE)
            self.log_panel.append_entry("Signature PNG unreadable: exported without it")
        return layer

    def _export_done(self, name: str, path: str) -> None:
        self._last_export = (name, path)
        # Only a successful export reaches here: Share may now offer this version.
        self._exported_key = self._gallery_key()
        self._show_export_done()
        self._sync_step_controls()       # Share wakes; a busy sweep re-gates it

    def _show_export_done(self) -> None:
        """Put "Saved <name> · Show in Finder" on the Export step, if it is up."""
        panel = self._panel
        if getattr(panel, "export_btn", None) is None:
            return
        import html
        from .step_panels import REVEAL_LABEL, export_description
        d = panel.desc_box
        # The group holding the gallery button exists only for an exported picture.
        panel.show_last_export(self._last_export is not None)
        if self._last_export is None:
            d.setText(export_description(None))
            d.setToolTip("")
            return
        name, path = self._last_export
        # One line, whatever the name: the box is two lines tall and the first
        # is the description. Middle-elided, so the extension stays readable.
        # The name is set in BOLD, which is wider: measured with the regular
        # metrics, a long name wrapped to a third line (caught by the test).
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QFont, QFontMetrics
        # After a panel rebuild this runs on a box not yet laid out: 640 px
        # wide and in the unstyled font, so the name went unelided and pushed
        # the link out of the box (review 2026-10-04). Polish for the real
        # font; until the box is shown, measure the pane's width and look
        # again once it is laid out.
        d.ensurePolished()
        if d.isVisible():
            width = d.contentsRect().width()
        else:
            width = RIGHT_PANE_W - 40
            # ONCE per box, and only if it is still the box on screen: a window
            # that is never shown (tests, a hidden pane) would otherwise
            # reschedule forever, and a rebuild may have deleted it meanwhile.
            if not getattr(d, "_export_remeasure", False):
                d._export_remeasure = True

                def _again(box=d):
                    if (shiboken6.isValid(box) and box.isVisible()
                            and getattr(self._panel, "desc_box", None) is box):
                        self._show_export_done()
                QTimer.singleShot(0, _again)
        bold = QFont(d.font()); bold.setBold(True)
        room = width - d.fontMetrics().horizontalAdvance(f"Saved  · {REVEAL_LABEL}") - 12
        shown = QFontMetrics(bold).elidedText(name, Qt.TextElideMode.ElideMiddle, max(room, 60))
        d.setText(export_description(html.escape(shown)))
        d.setToolTip(path)
        d.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                  | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        if not getattr(d, "_reveal_wired", False):
            d.linkActivated.connect(lambda _href: self._reveal_last_export())
            d._reveal_wired = True

    def _reveal_last_export(self) -> None:
        if self._last_export is not None:
            self._reveal_in_file_manager(self._last_export[1])

    def _reveal_in_file_manager(self, path: str) -> None:
        """Finder with the file selected on macOS; elsewhere, its folder.
        A method of its own so tests can see the call without a Finder."""
        import subprocess
        import sys
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
            return
        if sys.platform == "win32" and os.path.isfile(path):
            # Explorer with the file selected, as Finder does above. One argument,
            # "/select,<path>": Explorer parses its own command line.
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _save_png_with_annotations(self, img, path, res) -> None:
        from .annotation_render import paint_annotations, scale_for
        h, w = img.data.shape[:2]
        _sig, _res, objs = self._solve
        prims = self._annotation_primitives(res, objs, (h, w), ui_scale=scale_for((h, w)))
        out = to_qimage(img, linked=self._view_linked)
        paint_annotations(out, prims, (h, w))
        # The annotated PNG goes through QImage.save, NOT core/export, so it
        # needs tagging here or it ships untagged while the plain PNG next to it
        # is fine — same Export button, two code paths.
        from ..colour_profiles import qt_colour_space
        out.setColorSpace(qt_colour_space(self._export_space()))
        out.save(path)

    # --- settings ---
    def _check_for_update_now(self, done, fetch=latest_release_version) -> None:
        """Settings ▸ Check now: the user asked, so it runs even with the
        automatic check off. Updates the toolbar item too, so both agree."""
        def landed(latest) -> None:
            self._on_update_check(latest, "now")
            done(self._update_result)
        run_async(self._pool, fetch, landed)

    def _open_settings(self, tab: str | None = None, parent=None) -> None:
        dlg = SettingsDialog(self.settings, parent or self, update_result=self._update_result,
                             on_check_now=self._check_for_update_now,
                             signature_dir=self._signature_dir, tab=tab)
        self._settings_dlg = dlg     # so a startup check landing now reaches it
        try:
            accepted = dlg.exec()
        finally:
            self._settings_dlg = None
        if accepted:
            # Amended IN PLACE: an open Share dialog holds this same object and
            # must see the new signature settings when Settings closes over it.
            new = dlg.result_settings()
            for f in dataclasses.fields(new):
                setattr(self.settings, f.name, getattr(new, f.name))
            save_settings(self.settings, self._settings_path)
            self._sync_solve_action_enabled()   # installing ASTAP lights it up now
            self._apply_toolbar_style()
            self._update_tool_warning()
            self._rebuild_panel()
            self._refresh()

    # --- rendering ---
    def _rebuild_panel(self) -> None:
        stage = self._stages[self._stage]
        loaded = self.project is not None
        # Export rebuilt in place (Settings OK, e.g. from the signature link):
        # keep the format, colour space and burn the user had chosen. A fresh
        # panel starts on TIFF/sRGB, and the next export went out sRGB silently.
        old = getattr(self, "_panel", None)
        keep_export = None
        if (stage.id == "export" and old is not None and shiboken6.isValid(old)
                and hasattr(old, "signature_slot")):
            keep_export = (old.format_box.currentText(), old.space_box.currentText(),
                           old.burn_annotations.isChecked())
        if stage.id == "stretch":
            self._stretch_pending = None
        if stage.id == "levels":
            self._levels_pending = None
            # The rebuilt panel is a NEW widget: its Auto button starts unchecked
            # and its sliders start at the defaults. Leaving the flag set makes
            # the app disagree with everything on screen — navigate away from
            # Levels and back, press Apply without touching anything, and instead
            # of the no-op the panel promises it applies a full auto black point
            # and records "auto". Same after opening a different image.
            self._levels_auto = False
        if stage.id == "saturation":
            self._sat_pending = None
        if stage.id == "local_contrast":
            self._lc_pending = None
        if stage.id == "recover_core":
            self._recover_pending = None
        if stage.id == "curves":
            self._curve_pending = None
        if stage.id == "green_fringe":
            self._fringe_pending = None
        if stage.id == "star_reduction":
            self._sr_pending = None
        if stage.id == "remove_green":
            self._rg_pending = None
        if stage.id == "color":
            # _tint_pending was missing here (Task 1): a rebuilt Color panel's
            # slider reads 0 but the slot stayed set from a prior visit, so an
            # untouched Color read as pending. Worse than a false prompt, the
            # guard's default button then commits that stale (0.0, 0.0) tint —
            # which is a real apply, and _apply_tint_step's jump_back deletes
            # every step applied since. Clear it here.
            self._tint_pending = None
        apply_enabled = loaded
        if stage.id == "background":
            apply_enabled = loaded and graxpert_valid(self.settings)
        # A real star tool (StarX/StarNet2) is set up. The split export works
        # without one too (free split); this only decides the panel's note.
        split_enabled = preferred_splitter(self.settings) is not None
        both_denoise = graxpert_valid(self.settings) and rcastro_valid(self.settings)
        denoise_choices = ["Default", NOISEX_CHOICE, "GraXpert"] if both_denoise else None
        nr_engines = None
        denoise_disabled: list[str] = []
        if stage.id == "noise_sharpen":
            # Nocturne NR models make a choice of their own: the dropdown exists
            # whenever there is one, not only when both external tools do.
            nr_engines = nr_engine_choices(nr_models.available()) or {}
            # A committed model that has since been removed stays in the box,
            # greyed and selected: revisiting must not show "Default" while the
            # history says nr:<id>, and Apply must not quietly run another engine.
            gone = self._missing_nr_choice(nr_engines)
            if gone is not None:
                nr_engines = {**nr_engines, gone[0]: gone[1]}
                denoise_disabled.append(gone[0])
            nr_engines = nr_engines or None
            if nr_engines:
                # With no external tool "Default" IS the built-in denoise; say so.
                base = ([DEFAULT_ENGINE] if (graxpert_valid(self.settings)
                                             or rcastro_valid(self.settings))
                        else [DEFAULT_BUILTIN])
                denoise_choices = (denoise_choices or base) + list(nr_engines)
        new_panel = build_panel(
            stage,
            on_open=self._choose_fits,
            on_apply=self.apply_current,
            on_crop_apply=self._apply_crop,
            on_crop_change=self._on_crop_change,
            on_presets=self._open_presets,
            on_clear_preset=self._clear_preset,
            on_guides_change=self._on_guides_change,
            on_rotate=self._rotate,
            on_flip_h=self._flip_h,
            on_flip_v=self._flip_v,
            on_export=self.export_final,
            wall_fields=self._wall_fields(stage),
            wall_handle=(getattr(self.settings, "handle", "") or "").strip(),
            on_wall_submit=self._submit_to_wall,
            wall_state=self._gallery_state(),
            gallery_ready=self._gallery_ready(),
            on_remove_green=self._remove_green,
            on_removegreen_change=self._on_removegreen_change,
            on_tint_change=self._on_tint_change,
            on_apply_tint=self._apply_tint_step,
            on_enhance=self._enhance,
            on_save_preset=self._save_preset,
            on_stretch_change=self._on_stretch_change,
            on_visual_stretch=self._open_stretch_picker,
            on_view_linked=self._set_view_linked,
            view_linked=self._view_linked,
            stretch_linked=self._stretch_linked_for_panel(),
            on_opened_as_linear=self._set_opened_as_linear,
            opened_as_linear=(self.project.is_linear_at(self.project.position)
                              if (self._opened_as_tiff and self.project is not None)
                              else None),
            on_levels_change=self._on_levels_change,
            on_levels_auto=self._on_levels_auto,
            on_levels_colour_change=self._on_levels_colour_change,
            on_sat_change=self._on_sat_change,
            on_sat_apply=self._apply_saturation,
            on_lc_change=self._on_lc_change,
            on_fringe_apply=self._apply_green_fringe,
            on_show_model=self._on_show_background_model,
            on_paint=self._open_background_paint,
            paint_enabled=loaded,
            on_option_change=self._sync_step_controls,
            on_curve_change=self._on_curve_change,
            on_curve_preset=self._on_curve_preset,
            on_curve_expand=self._open_curves_dialog,
            on_recover_change=self._on_recover_change,
            on_fringe_change=self._on_fringe_change,
            on_sr_change=self._on_sr_change,
            on_sr_apply=self._apply_star_reduction,
            on_reset_step=self._reset_step,
            apply_enabled=apply_enabled,
            split_enabled=split_enabled,
            # Only Export asks, and from the shape kept in memory: current() is a
            # full np.load (~0.3 s on a 33 MP drizzle) on every step change.
            mono=(loaded and stage.kind == "export"
                  and len(self.project.shape_at(self.project.position)) == 2),
            option_default=(self._process_option_default(stage.id)
                            if stage.kind == "process" else None),
            denoise_engine_choices=denoise_choices,
            denoise_default_engine=self.settings.denoise_engine,
            denoise_engine_current=self._denoise_engine_label(stage.id, denoise_choices,
                                                              nr_engines),
            denoise_nr_engines=nr_engines,
            denoise_disabled_choices=denoise_disabled,
        )
        if stage.kind == "import" and loaded and hasattr(new_panel, "meta_label"):
            new_panel.meta_label.setText(
                import_summary(self.project.meta_at(self.project.position),
                               filename=self._source_label,
                               # A TIFF names no camera, and the default would
                               # print the S30 Pro's sensor, pixel size, focal
                               # length and image scale as though they had been
                               # READ from the file. Image scale in particular
                               # feeds plate solving.
                               assume_instrument=not self._opened_as_tiff)
                # Say WHY it is sparse. An Import panel with one row reads as
                # broken; the reason is that the format carries no headers, and
                # that is worth one sentence.
                + ("<p style='color:#8a9099'>A TIFF carries no capture details, "
                   "so this is what could be read from the file and its name.</p>"
                   if self._opened_as_tiff else ""))
        if stage.id == "curves":
            self._seed_curves(new_panel)
        if stage.id == "levels" and loaded:
            # A mono picture has one black point; the colour ones would do
            # nothing (core ignores them), so they are not offered. Read off
            # the Levels INPUT, which is what the offsets would act on.
            # From the history's record, not the pixels: reading the input
            # here loaded a full frame on every arrival.
            shape = self.project.shape_at(
                self._leading_kept(self.project.entries(), names_before("levels")))
            new_panel.levels_colour_box.setVisible(len(shape) == 3 and shape[2] == 3)
        if stage.id == "curves" and loaded:
            new_panel.curve_editor.set_histogram(self._preview_base("curves").data)
        if stage.id == "export" and hasattr(new_panel, "burn_annotations"):
            sig = self._solve_sig() if loaded else None
            solved = loaded and self._solve is not None and self._solve[0] == sig
            # Shown only with a solve (2026-10-14): greyed-out it was one more
            # line on a panel Andreas found busy, and without a solve there
            # is nothing to burn.
            new_panel.set_burn_available(solved)
        if stage.id == "export" and hasattr(new_panel, "signature_slot"):
            if keep_export is not None:
                fmt, space, burn = keep_export
                new_panel.format_box.setCurrentText(fmt)
                new_panel.space_box.setCurrentText(space)
                new_panel.burn_annotations.setChecked(burn)
            self._fill_signature_slot(new_panel)
        new_panel.setMaximumWidth(RIGHT_PANE_MAX_W)   # keeps the pane, and so the
                                                     # canvas, a constant width
        self._side.set_panel(new_panel)
        # The step's title + description (fixed above the scroll) and its main
        # action + Reset step (pinned below it), handed to the side panel's
        # slots. Straight after set_panel, with nothing that can return in
        # between: set_panel deletes the old card, and no slot may be left
        # holding the old step's widgets.
        self._side.set_header(new_panel.header)
        pa = new_panel.primary_action
        if stage.id == "color" and pa is not None:
            # One Apply for the whole step (spec §2.4): it commits whatever is
            # pending in _apply_sequence's order, method before tint, which
            # discards nothing — the same path Next's "Apply and continue" takes.
            # build_panel leaves it unconnected for exactly this.
            pa.clicked.connect(self._apply_colour_step)
        self._side.set_actions(pa, new_panel.reset_step_btn)
        QTimer.singleShot(0, self, self._fit_curves_panel)   # once the step area has its size
        self._side.set_action_height(self._action_area_height())
        self._panel = new_panel
        self._help_header = new_panel.help_link
        self._help_header.linkActivated.connect(lambda _: self._toggle_help_window())
        self._help_header.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self._help_header.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._sync_help_link()   # gives the new link its text
        self._setup_crop_overlay()  # enable on crop stage, disable elsewhere
        if stage.id == "star_reduction":
            self._setup_star_reduction()  # kick off the cached StarX split on entry
        if stage.id == "green_fringe":
            self._setup_green_fringe()
        if stage.id == "saturation":
            self._setup_saturation()
        self._update_explainer()
        if stage.id == "levels" and loaded:
            self._seed_levels(new_panel)
        if stage.id == "crop":
            self._resolve_held_preset()      # a Save as Preset or delete since
        # The new Apply starts at the component's own default state; decide
        # its real one now rather than wait for a caller's _refresh (a
        # star-split setup above may also have switched it on directly).
        self._sync_step_controls()
        self._sync_signature_overlay()   # shown on Export only; leaving clears it

    def _action_area_height(self) -> int:
        """The pinned action row's height: the SAME on every step, so the row
        (and everything below it) never moves — a step with no main action
        (Import, Enhancements) or a plain one (Export…) gets the room an Apply
        would take.

        Measured from real widgets under whatever stylesheet is live, never a
        constant: the taller of Apply and a Reset step, plus the row's own
        margins. 49 + 6 = 55 px under the app stylesheet, 47 + 6 = 53 unstyled
        (2026-09-26, once its status line took the description's 12 px; 53/51
        before). It is the same on every step.
        """
        lay = self._side.action_slot.layout()
        apply_probe = ApplyButton("Apply")
        apply_probe.ensurePolished()
        reset_probe = QPushButton("Reset step")
        reset_probe.setObjectName("resetStep")
        reset_probe.ensurePolished()
        m = lay.contentsMargins()
        h = (m.top() + m.bottom()
             + max(apply_probe.minimumHeight(), reset_probe.sizeHint().height()))
        for probe in (apply_probe, reset_probe):
            probe.deleteLater()
        return h

    def _sync_background_model_toggle(self) -> None:
        """Make the "Show what was removed" control agree with the canvas.

        Called from _refresh, which is where apply, undo, redo and navigation all
        converge and which always repaints the CURRENT image. Two things follow:
        the control is usable exactly when the step has run — computing that at
        panel-build time left it greyed out after an apply until you navigated
        away and back — and it cannot stay checked, because the gradient is no
        longer what is on screen.
        """
        check = getattr(self._panel, "show_model_check", None)
        if check is None:
            return
        ran = self._background_states() is not None
        check.setEnabled(ran)
        check.setToolTip("Show the gradient that was subtracted, on its own" if ran
                         else "Available once background extraction has run")
        if check.isChecked():
            was = check.blockSignals(True)   # the canvas is already repainted
            check.setChecked(False)
            check.blockSignals(was)
        # Unticked without the signal, so the size note goes here too — it
        # could otherwise sit under an unticked box, describing an old fit.
        note = getattr(self._panel, "show_model_note", None)
        if note is not None and not check.isChecked():
            note.setVisible(False)

    def _background_states(self):
        """The image entering the Background step and the image leaving it.

        Bracket the entry itself rather than diffing against `current()`: from
        Stretch onwards the current image carries later steps too, and the
        difference would draw them into the "removed gradient" — blaming
        background extraction for a change it did not make.
        """
        if self.project is None:
            return None
        for i, (name, _opt) in enumerate(self.project.entries()):
            if name == STEP_NAME["background"]:
                return self.project.state_at(i), self.project.state_at(i + 1)
        return None

    def _on_show_background_model(self, checked: bool) -> None:
        """Put the removed gradient on the canvas, or take it off again.

        Nothing is stored for this: the model is the step's before minus its
        after, and both are already in the project's history, so it is exact by
        construction and survives undo without any extra bookkeeping.
        """
        if self.project is None:
            return
        note = getattr(self._panel, "show_model_note", None)
        if not checked:
            if note is not None:
                note.setVisible(False)
            self._refresh()
            return
        from ..core.inspect import background_model
        pair = self._background_states()
        if pair is None:
            return
        model = background_model(*pair)
        if not model.removed_anything:
            self._show_output("Background extraction removed nothing measurable.")
            if hasattr(self._panel, "show_model_check"):
                self._panel.show_model_check.setChecked(False)
            return
        self._set_canvas(model.image)
        # On the step, not in the log (his call 2026-10-01): a view changes
        # nothing, and the panel's note already says how to read it.
        if note is not None:
            note.setText(f"The removed gradient spans {model.span * 100:.2f}% "
                         f"of the image's range.")
            note.setVisible(True)

    def _on_show_clipping(self, checked: bool) -> None:
        """Toggle the clipped-pixel overlay. Global, not per-step: clipping is
        caused on every step from Stretch on, most often mid-slider-drag."""
        self._show_clipping = bool(checked)
        if self._canvas_img is not None:
            self._set_canvas(self._canvas_img)

    def _readout_text(self, img, x: int, y: int) -> str:
        """One line describing the pixel at (x, y). Pre-stretch the canvas shows
        an autostretched *display* image while the data sits near 0.003, so those
        values get four decimals and a 'linear' label — the number and the
        brightness on screen are genuinely different things there."""
        s = sample(img.data, x, y)
        if s is None:
            return ""
        places = 4 if img.is_linear else 2
        labels = ("R", "G", "B") if len(s.channels) == 3 else ("V",)
        vals = "  ".join(
            _tinted(lab, f"{lab} {v:.{places}f}")
            for lab, v in zip(labels, s.channels))
        parts = [f"{x}, {y}", vals]
        if s.luminance is not None:
            parts.append(f"L {s.luminance:.{places}f}")
        if img.is_linear:
            parts.append("linear")
        return "  ·  ".join(parts)

    def _on_hover(self, x: int, y: int, side: str) -> None:
        """Report the pixel under the cursor, sampling whichever image is actually
        on screen at that point — the compare original left of the divider, the
        peeked 'before' while Space is held, the live preview otherwise."""
        img = self._compare_img if side == "compare" else self._canvas_img
        if img is None:
            self.image_view.readout_pill.hide()
            return
        text = self._readout_text(img, x, y)
        if not text:
            self.image_view.readout_pill.hide()
            return
        self.image_view.readout_pill.show_text(text)
        self.image_view._position_readout_pill()

    def _on_hover_left(self) -> None:
        self.image_view.readout_pill.hide()

    def _capture_clip_baseline(self, base) -> None:
        """How much of this image was ALREADY clipped when it arrived.

        The amber thresholds are calibrated for a raw stacked master, where a
        normal Stretch crushes ~0.0005% of shadows. Images that arrive already
        processed blow straight past that with nothing the user did: a
        re-imported export measured 0.92% shadows and an already-stretched
        narrowband starless 2.81% — 18x and 56x over. Amber from the first
        Stretch, un-clearable, which is exactly the cry-wolf failure the feature
        was designed to avoid. Recording the arrival state lets the line colour
        by what THIS session added while still reporting the true total.

        Only for a non-linear import. On linear data the measurement is
        meaningless rather than merely inconvenient: the 256-bin histogram
        quantises value*255, and linear astro pixels sit around 0.003, so
        essentially the whole frame lands in bin 0 and would read as ~100%
        'crushed'. That is also why the line itself is hidden until Stretch. A
        raw master therefore gets no baseline, which is correct — from Stretch
        onward everything clipped really was caused by the session, and the
        thresholds already assume exactly that.
        """
        if base is None or base.is_linear:
            # Both, always together: a structural baseline left over from the
            # previous image excused the user's own crushing on the next one.
            self._clip_baseline = None
            self._structural_baseline = None
            return
        c = channel_clipping_from_histogram(histogram(base))
        self._clip_baseline = (c.hi, c.lo)      # per channel, (hi, lo) as before
        # The alarm judges structure, so its baseline has to be structural too —
        # comparing a structural figure against a raw one would report every
        # already-processed import as damage the session caused.
        self._structural_baseline = _structural_baseline_of(base)

    def _update_clipping_line(self) -> None:
        """The clipping read-out under the info strip. No figures while the
        image is linear — the slot stays, saying clipping is shown once the
        image is stretched: before Stretch, 'clipped' can only mean
        sensor-saturated at capture, which no edit caused and none can fix,
        and reporting it there would train the user to ignore the warning that
        matters."""
        img = self._canvas_img
        if img is None or img.is_linear:
            self._side.set_clipping(None)
            return
        raw = channel_clipping_from_histogram(self.histogram_view.hist())
        if not raw.names:
            raw = ChannelClipping(("R", "G", "B"), (0.0,) * 3, (0.0,) * 3)
        lo, hi = _clip_values(raw, self._clip_baseline, self._structural_clip,
                              self._structural_baseline)
        self._side.set_clipping(lo, hi)

    def _update_info_strip(self) -> None:
        """One-line capture readout under the histogram: resolution · total
        integration · target. Resolution reflects the *current* image (so a
        crop updates it); integration/target come from stable capture
        metadata. Cleared when no project is open."""
        if self.project is None:
            self._info_strip.setText("")
            return
        # From memory, not current(): this runs on every repaint, and each
        # current() read the whole state back from disk.
        meta = self.project.meta_at(self.project.position)
        parts: list[str] = []
        h, w = self.project.shape_at(self.project.position)[:2]
        parts.append(f"{w} × {h}")
        integ = resolve_integration(meta)
        if integ is not None and integ.total_s is not None:
            parts.append(format_integration(integ.total_s))
        target = meta.get("target") or meta.get("target_solved")
        if target:
            parts.append(str(target))
        self._info_strip.setText("  ·  ".join(parts))

    def _close_project(self) -> None:
        """Return to the welcome screen, discarding the current workspace (after
        the standard save-if-dirty guard). Gives the user a clean 'start over'
        that matches the first-launch state — nothing lingering from the old
        image."""
        if not self._confirm_save_if_dirty():
            return
        self._swap_workspace()
        self.project = None
        self._land_on_start_page()
        self._clear_cache()   # the undo history is gone — reclaim the disk

    def _land_on_start_page(self) -> None:
        """The first-launch state, after `_swap_workspace` has retired the
        workspace and dropped the project: Close Project, and a project
        adoption that failed mid-move."""
        self._reset_high_water()
        self.activity.clear()      # the old image's history goes with it; the
                                   # next open then keeps the welcome log
        self._clip_baseline = None
        self._structural_baseline = None
        self._canvas_img = None
        self._compare_img = None
        self._project_path = None
        self._source_label = None
        self._dirty = False        # solve state is retired by _swap_workspace above
        self._center_stack.setCurrentWidget(self._welcome)
        self._show_chrome(False)
        self._update_title()
        self._update_info_strip()

    def _clear_cache(self) -> None:
        """Delete this session's transient undo snapshots (state_*.npy) from the
        shared cache dir. Best-effort — a locked or missing file never blocks the
        app. Saved .nocturne bundles are self-contained, so saved work is untouched."""
        d = self._cache_dir
        try:
            names = os.listdir(d)      # raises if the dir is missing/unreadable — caught: never blocks the app
        except OSError:
            return
        for name in names:
            if name.startswith("state_") and name.endswith(".npy"):
                try:
                    os.remove(os.path.join(d, name))
                except OSError:
                    pass

    def _staging_dir(self) -> str:
        return os.path.join(self._cache_dir, "incoming")

    def _prune_staged(self) -> None:
        """Remove what image and project opens staged and never landed: a
        superseded open drops its result without a word. Best-effort, like
        _clear_cache."""
        d = self._staging_dir()
        try:
            names = os.listdir(d)
        except OSError:
            return
        for name in names:
            _remove_quietly(os.path.join(d, name))

    def _show_provenance(self) -> None:
        if self.project is None:
            return
        report = build_report(self.project.entries(),
                              self.project.meta_at(self.project.position),
                              app_version=__version__, date=datetime.date.today(),
                              saved_version=self._saved_app_version,
                              source_label=self._source_label,
                              origins=self.project.origins())
        ProvenanceDialog(report, self.settings, source_label=self._source_label, parent=self).exec()

    def _refresh(self) -> None:
        # Where Apply, navigation, Undo/Redo and a Trim all converge, and it
        # repaints the commit: a preview still computing for the picture as it
        # was must not land on top of it (F2). A step whose preview should
        # follow asks again below (_sync_stretch_preview).
        self._previews.cancel()
        self._base_cache = None
        self._set_peek(False)   # a rebuilt view always shows the current image
        self.stepper.set_current(self._stage)
        self.stepper.mark_done(self._done_ids())
        if self.project is not None and not self._hold_paint:
            img = self.project.current()
            self._set_canvas(img)
            self.histogram_view.set_image(img)
            self._displayed = img
        self._update_info_strip()
        self._update_clipping_line()
        self._sync_background_model_toggle()
        self._sync_stretch_preview()
        self._sync_step_controls()
        self._back_btn.setEnabled(prev_enabled(self._stages, self._stage) != self._stage
                                  and not self._busy)
        # In place and disabled on the last step (spec §1.8). It used to be
        # hidden there, which let Back stretch across the whole row — the one
        # step where the navigation moved. Busy gating is _set_busy's, which
        # this must not undo mid-operation.
        self._next_btn.setVisible(True)
        self._next_btn.setEnabled(self._has_next() and not self._busy)
        self._sync_history_actions()
        self._share_act.setEnabled(self.project is not None)
        self._upscale_act.setEnabled(self.project is not None)
        # Any time, linear too: a turn moves pixels and changes no statistic an
        # earlier step measured, so unlike Trim there is nothing to wait for.
        self._orient_act.setEnabled(self.project is not None)   # busy: _busy_lock
        self._save_project_act.setEnabled(self.project is not None)
        # Trim is gated on the image being NON-LINEAR, not on reaching a stage.
        # Navigation is not state: you can click to a late stage on a linear image
        # having done nothing. Before Stretch there is no finished picture to trim,
        # and the pipeline's own Crop is the better tool anyway. Share uses the
        # same rule, so it is one users meet once.
        stretched = (self.project is not None
                     and not self.project.is_linear_at(self.project.position))
        self._trim_act.setEnabled(stretched)
        self._trim_act.setToolTip(
            "Trim the edges of the finished image" if stretched else
            "Trim — available once you've stretched the image")
        self._cb_act.setEnabled(stretched)
        self._cb_act.setToolTip(
            "Shift the colour of one tonal range" if stretched else
            "Colour Balance — available once you've stretched the image")
        self._starless_levels_act.setEnabled(stretched)
        self._starless_levels_act.setToolTip(
            "Set black/white points on the starless layer" if stretched else
            "Starless Levels — available once you've stretched the image")
        has_crop = self._has_crop()
        self._auto_enhance_act.setEnabled(has_crop)   # gated: works from the user's cropped frame
        self._auto_enhance_act.setToolTip(
            "Auto Enhance" if has_crop else "Auto Enhance — crop your image first")
        if self.image_view._annotations is not None:
            sig = self._solve_sig() if self.project is not None else None
            if not self._solve or self._solve[0] != sig:
                self.image_view.set_annotations(None)   # the tool stays open; only the overlay goes
                # Say so. The overlay used to vanish in silence: crop/rotate/flip
                # and the labels were simply gone, with the only clue in the
                # Plate Solve panel — which is collapsible and routinely shut,
                # since the whole point of the canvas pill is that you can keep
                # working with the tool closed. This fires exactly once, because
                # the branch it sits in is false immediately afterwards.
                if self._solve:
                    self._show_notice(
                        "Cropping, rotating or flipping changes the framing, so the "
                        "plate solve no longer lines up — its annotations have been "
                        "hidden. Re-solve to get them back.")
        self._sync_solve_panel()   # catches framing changes (crop/rotate/flip) -> "stale"
        self._sync_signature_overlay()   # the picture's size may have changed

    def _done_ids(self) -> set:
        done = set()
        if self.project is None:
            return done
        done.add("load")
        applied = {n for n, _ in self.project.entries()}
        for sid, name in STEP_NAME.items():
            if name in applied:
                done.add(sid)
        if any(g in applied for g in GEOMETRY_NAMES if g != ORIENT_NAME):
            done.add("crop")
        if any(e in applied for e in ENHANCE_NAMES):
            done.add("enhancements")
        return done
