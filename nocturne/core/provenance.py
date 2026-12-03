"""Human-readable Markdown provenance report: capture header + the ordered edit
pipeline as a narrative (with headline choices) plus a full-parameter detail
section. Pure — pass `date`/`app_version` in. Reuses recipe serialization so it
never re-parses step options."""
from __future__ import annotations

import datetime
import re

from ..recipe import _NAME_TO_STAGE, serialize_option
from .crop import shape_label
from .fits_io import format_capture_span, format_integration, resolve_integration
from .instrument import DEFAULT_INSTRUMENT, identify

# dict-option steps whose headline choice is a single field of the serialized dict
_HEADLINE_FIELD = {
    "Background": "engine",
    "Narrowband": "palette",
}

# Steps whose recorded "aspect" is a stored shape name. The report says the
# word on the button ("Original", "2:3"), never the internal "Picture".
_SHAPE_STEPS = ("Crop", "Trim")

_FAILED = object()   # sentinel: this step's option could not be serialized


def _serialize(name: str, option):
    """Normalize a recorded option to a JSON-friendly value (scalar / dict /
    list), matching how the project store persists it. Native objects
    (CropParams/ColorSettings/…) go through serialize_option."""
    if option is None or isinstance(option, (int, float, str, bool, dict)):
        return option
    if isinstance(option, (list, tuple)):
        return list(option)
    return serialize_option(_NAME_TO_STAGE.get(name, name), option, project=True)


def _num(v) -> str:
    """A number as a person reads it: "1.64", not "1.6400000000000001"."""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(round(v, 4))
    return str(v)


# ---- Colour ----------------------------------------------------------------
# The panel's own words (step_panels: "Star balance" / "Photometric (SPCC)");
# "Sky balance" is still read for the projects that recorded it.
_COLOUR_METHOD = {"sky": "Sky balance", "star": "Star balance",
                  "photometric": "Photometric (SPCC)"}
# One wording for each built-in, shared with core.receipt's fallback name.
SKY_BALANCE_ENGINE = "Nocturne (built-in sky balance)"
STAR_BALANCE_ENGINE = "Nocturne (built-in star balance)"


def _colour_landed(ser: dict) -> str:
    """What a calibration that did not run was replaced by: "star balance" or
    "sky balance". A record from before `ran` existed could only have fallen to
    sky balance."""
    return "star balance" if ser.get("ran") == "star" else "sky balance"


def _colour_method(ser: dict) -> str:
    m = ser.get("method", "sky")
    return _COLOUR_METHOD.get(m, str(m))


_STAR_FALLBACK_TEXT = {"too_few_stars": "too few stars",
                       "implausible": "implausible star colours"}


def _star_fallback_why(ser: dict) -> str:
    """Old records kept no reason and could only have been too few stars."""
    return _STAR_FALLBACK_TEXT.get(ser.get("star_fallback"), "too few stars")


def _colour_headline(ser: dict) -> str:
    method = _colour_method(ser)
    if ser.get("stepped_aside"):
        return f"{method} → stepped aside on dual-band data; {_colour_landed(ser)}"
    if ser.get("fell_back"):
        return f"{method} → fell back to {_colour_landed(ser)}"
    if ser.get("method") == "star" and ser.get("ran") == "sky":
        return f"{method} → sky balance ({_star_fallback_why(ser)})"
    return method


def _colour_params(ser: dict) -> list[str]:
    lines = [f"- method: {_colour_method(ser)}"]
    landed = _colour_landed(ser)
    if ser.get("stepped_aside"):
        lines.append(f"- result: {landed} — photometric calibration is not meaningful "
                     "through a dual-band filter")
    elif ser.get("fell_back"):
        lines.append(f"- result: {landed} — photometric calibration could not run")
    elif ser.get("method") == "star" and ser.get("ran") == "sky":
        why = {"too_few_stars": "too few stars to balance on",
               "implausible": "the star colours gave an implausible correction"
               }.get(ser.get("star_fallback"), "too few stars to balance on")
        lines.append(f"- result: sky balance — {why}")
    if ser.get("method") == "star" and ser.get("version") and ser.get("ran") != "sky":
        lines.append(f"- star balance version: {ser['version']}")
    # Settings with no control on today's panel: named only when they differ
    # from what every Colour step does, so the block is not padded with them.
    if ser.get("neutralize_background") is False:
        lines.append("- background neutralisation: off")
    if ser.get("remove_green"):
        lines.append("- green removed as part of this step: yes")
    return lines


# ---- Noise Reduction -------------------------------------------------------
# The engine ids the option stores, in the names the Engine box shows.
_NR_NAMES = {"rcastro": "NoiseXTerminator", "graxpert": "GraXpert",
             "free": "Nocturne (built-in denoise)"}


def _nr_name(engine) -> str:
    """"NoiseXTerminator" for "rcastro", "Nocturne NR — Odin (v20.0)" for a
    model id. The model's name is looked up now; a removed one reads by id."""
    from . import nr_models
    if isinstance(engine, str) and engine.startswith(nr_models.PREFIX):
        return nr_models.engine_label(engine[len(nr_models.PREFIX):])
    return _NR_NAMES.get(engine, "") if isinstance(engine, str) else ""


def _nr_ran(ser) -> tuple[str, bool]:
    """(engine name, known): the engine that ran when the record says so. A
    model and the built-in are never substituted, so asking for one IS
    running it; a request for NoiseXTerminator or GraXpert falls back when
    that tool is missing, and before 2026-10-16 nothing recorded which ran."""
    from . import nr_models
    if not isinstance(ser, dict):
        return "", False
    if ran := _nr_name(ser.get("ran")):
        return ran, True
    engine = ser.get("engine")
    if engine == "free" or (isinstance(engine, str) and engine.startswith(nr_models.PREFIX)):
        return _nr_name(engine), True
    return _nr_name(engine), False


def _nr_headline(ser: dict) -> str:
    level = str(ser.get("level", "medium"))
    name, known = _nr_ran(ser)
    if not name:
        return level
    return f"{level}, {name}" if known else f"{level}, {name} requested"


def _nr_params(ser: dict) -> list[str]:
    lines = [f"- strength: {ser.get('level', 'medium')}"]
    name, known = _nr_ran(ser)
    asked = _nr_name(ser.get("engine"))
    if known:
        line = f"- engine: {name}"
        if asked and asked != name:
            line += f" ({asked} was chosen and is not what ran)"
        lines.append(line)
    elif name:
        lines.append(f"- engine: not recorded — {name} was requested, and Nocturne "
                     "uses another tool when the requested one is not set up")
    else:
        lines.append("- engine: not recorded")
    return lines


# ---- Crop / Trim -----------------------------------------------------------
def _region(ser: dict) -> tuple[int, int, int, int, tuple[int, int] | None] | None:
    """(width, height, left, top, source size) of the region kept, or None for
    a record made before Crop and Trim kept it (2026-10-17)."""
    b = ser.get("bounds")
    if not isinstance(b, (list, tuple)) or len(b) != 4:
        return None
    try:
        t, bottom, left, right = (int(v) for v in b)
        size = ser.get("source_size")
        src = (int(size[0]), int(size[1])) if size and len(size) == 2 else None
    except (TypeError, ValueError):
        return None
    return right - left, bottom - t, left, t, src


def _shape_headline(ser: dict) -> str:
    parts = [str(ser["aspect"])] if ser.get("aspect") else []
    if (r := _region(ser)) is not None:
        w, h, _l, _t, src = r
        parts.append(f"{w} × {h} px" + (f" from {src[0]} × {src[1]}" if src else ""))
    return ", ".join(parts)


def _shape_params(ser: dict) -> list[str]:
    lines = [f"- shape: {ser.get('aspect', '')}"] if ser.get("aspect") else []
    if (r := _region(ser)) is not None:
        w, h, left, top, src = r
        lines.append(f"- kept: {w} × {h} px" + (f" of {src[0]} × {src[1]}" if src else "")
                     + f", left {left}, top {top}")
    # Only what this entry did. A Crop records rotate 0 and both flips off on
    # every entry (one params object for all geometry); printing them under
    # every Crop read as though the crop had been asked to do them.
    if (rot := ser.get("rotate")) not in (None, 0):
        lines.append(f"- turned: {rot}° clockwise")
    if ser.get("flip_h"):
        lines.append("- flipped: left to right")
    if ser.get("flip_v"):
        lines.append("- flipped: top to bottom")
    return lines


# ---- Stretch / Curves ------------------------------------------------------
def _stretch_params(ser: dict) -> list[str]:
    lines = [f"- amount: {_num(ser.get('amount'))}",
             f"- colour channels: {'linked' if ser.get('linked', True) else 'unlinked'}"]
    if "version" in ser:
        lines.append(f"- stretch version: {ser['version']}")
    return lines


_CURVE_CHANNEL = {"rgb": "RGB", "r": "Red", "g": "Green", "b": "Blue", "s": "Saturation"}
# What raising / lowering a channel's curve does, in a reader's words.
# What raising / lowering a channel's curve does, in a reader's words.
_CURVE_VERBS = {"rgb": ("brightens", "darkens"), "r": ("adds red", "takes away red"),
                "g": ("adds green", "takes away green"),
                "b": ("adds blue", "takes away blue"),
                "s": ("raises saturation", "lowers saturation")}
# How far from the diagonal (in OUTPUT units, 0-1) a stretch of curve must go
# to be called a change: 0.01 is 2.5 levels of 8-bit output. The monotone
# cubic between two points the user set close to the diagonal wiggles by up
# to about that much on its own — a -0.0098 dip between such points is the
# interpolation, not a choice, and must not read as "darkens". The M 45 blue
# curve's -0.0165 below 0.11, where the sky sits, is a real move and is said.
_CURVE_MEANINGFUL = 0.01
_CURVE_ZERO = 1e-4          # on the diagonal: float noise, not a direction


def _curve_ranges(pts) -> list[tuple[int, float, float]]:
    """(+1 raised / -1 lowered, from, to) input ranges, from the curve the app
    applies (core.curves.build_lut). Each range runs between crossings of the
    diagonal; one that never strays _CURVE_MEANINGFUL from it is left out."""
    import numpy as np
    from .curves import build_lut
    lut = build_lut(pts).astype(np.float64)
    grid = np.linspace(0.0, 1.0, lut.size)
    diff = lut - grid
    sign = np.where(diff > _CURVE_ZERO, 1, np.where(diff < -_CURVE_ZERO, -1, 0))
    runs, i = [], 0
    while i < sign.size:
        j = i
        while j + 1 < sign.size and sign[j + 1] == sign[i]:
            j += 1
        if sign[i] and float(np.abs(diff[i:j + 1]).max()) >= _CURVE_MEANINGFUL:
            # Merge with the previous range of the same direction when only
            # an insignificant stretch separated them.
            if runs and runs[-1][0] == sign[i]:
                runs[-1] = (runs[-1][0], runs[-1][1], float(grid[j]))
            else:
                runs.append((int(sign[i]), float(grid[i]), float(grid[j])))
        i = j + 1
    return runs


def _range_words(lo: float, hi: float) -> str:
    if lo <= 0.002 and hi >= 0.998:
        return "across the whole range"
    if lo <= 0.002:
        return f"below {hi:.2f}"
    if hi >= 0.998:
        return f"above {lo:.2f}"
    return f"from {lo:.2f} to {hi:.2f}"


def _curve_words(channel: str, pts) -> str:
    """What one curve does, measured from the curve itself: each input range
    it raises or lowers ("takes away blue below 0.11, adds blue above 0.11"),
    then, on the tone and colour curves, a moved black or white end. A
    Saturation curve has no black or white point; its moved ends are in the
    point list beside this."""
    up, down = _CURVE_VERBS.get(channel, _CURVE_VERBS["rgb"])
    parts = [f"{up if d > 0 else down} {_range_words(lo, hi)}"
             for d, lo, hi in _curve_ranges(pts)]
    if channel != "s":
        (x0, y0), (x1, y1) = pts[0], pts[-1]
        # An inner point on 0 (or 1) clips as surely as a moved end does.
        zero = [x for x, y in pts if y < 0.001]
        one = [x for x, y in pts if y > 0.999]
        if zero and zero[0] == x0 and max(zero) > 0.001:
            parts.append(f"black point at {max(zero):.3f}")
        elif x0 > 0.001 and y0 > 0.001:
            parts.append(f"black end moved to in {x0:.3f} → out {y0:.3f}")
        elif y0 > 0.001:
            parts.append(f"black lifted to {y0:.3f}")
        if one and one[-1] == x1 and min(one) < 0.999:
            parts.append(f"white point at {min(one):.3f}")
        elif x1 < 0.999 and y1 < 0.999:
            parts.append(f"white end moved to in {x1:.3f} → out {y1:.3f}")
        elif y1 < 0.999:
            parts.append(f"white lowered to {y1:.3f}")
    return ", ".join(parts) or "no visible change"


def _curves_params(ser) -> list[str]:
    """Per curve: its channel and colour range as the dialog's selectors name
    them, how many points it has, what it does, and its points (all but an
    untouched corner) in the editor's readout words ("in 0.250 → out 0.300") — never the stored tuples.
    Three decimals, as Levels prints, not the readout's two: a saved curve
    holds four, and the report is what someone reproduces it from."""
    from .curves import CURVE_CHANNELS, normalize_curves
    lines = []
    curves = normalize_curves(ser)
    order = sorted(curves, key=lambda k: (CURVE_CHANNELS.index(k.split("/")[0])
                                          if k.split("/")[0] in CURVE_CHANNELS else 99, k))
    for key in order:
        pts = sorted(curves[key])
        channel, _, target = key.partition("/")
        label = f"{_CURVE_CHANNEL.get(channel, channel)} curve"
        if target and target != "all":
            label += f", {target.capitalize()} only"
        # Every point but an untouched corner: a moved end is part of what
        # rebuilds the curve, and on Saturation it has no other words.
        shown = [(x, y) for i, (x, y) in enumerate(pts)
                 if not ((i == 0 and (x, y) == (0.0, 0.0))
                         or (i == len(pts) - 1 and (x, y) == (1.0, 1.0)))]
        where = (" (" + ", ".join(f"in {x:.3f} → out {y:.3f}" for x, y in shown) + ")"
                 if shown else "")
        lines.append(f"- {label}: {len(pts)} points — {_curve_words(channel, pts)}{where}")
    return lines or ["- no curve set"]


# ---- Tools with dialogs ----------------------------------------------------
def _narrowband_params(ser: dict) -> list[str]:
    """The controls the chosen palette USES (core.narrowband.palette_controls,
    the dialog's own greying and hiding), by the labels beside them, in the
    units its value labels show (narrowband_dialog._update_value_labels).
    Fields with no control (black point, SCNR…) are fixed and not listed."""
    from .narrowband import GOLD_BLUE, TAME_SPAN, palette_controls
    palette = ser.get("palette", "")
    gold_blue = palette == GOLD_BLUE
    pct = lambda v: f"{round(float(v) * 100)}%"            # noqa: E731
    fmt = {
        # Gold and blue: where the gold/blue line sits; else a gain on OIII.
        "oxygen_strength": ("oxygen strength", pct if gold_blue
                            else lambda v: f"×{float(v):.2f}"),
        "blend_amount": ("green blend", lambda v: f"{float(v):.2f}"),
        "protect_background": ("protect background", pct),
        "saturation": ("saturation", lambda v: f"{float(v):.2f}"),
        "gold_strength": ("gold", pct),
        "blue_strength": ("blue", pct),
        "highlight_reduction": ("tame core", lambda v: (
            "off" if (t := round((float(v) - 1.0) / TAME_SPAN * 100)) <= 0 else f"{t}%")),
        "brightness": ("brightness", lambda v: f"×{float(v):.2f}"),
        "lightness_preserve": ("preserve lightness", lambda v: "on" if v else "off"),
    }
    lines = [f"- palette: {palette}"]
    for field in palette_controls(palette):
        if field in ser:
            label, show = fmt[field]
            lines.append(f"- {label}: {show(ser[field])}")
        elif field == "oxygen_strength" and "oiii_boost" in ser:
            # The control before 2026-09-09; it has no equivalent today.
            lines.append(f"- OIII boost (an earlier control): ×{float(ser['oiii_boost']):.2f}")
    return lines


# Colour Balance's three sliders, as the dialog labels them
# (color_balance_dialog._AXES), from −100 to +100; the option stores them / 100.
_CB_AXES = ("Cyan — Red", "Magenta — Green", "Yellow — Blue")


def _signed(v: float, fmt: str) -> str:
    """"+2", "−1": the sign a slider's value label shows, with a real minus."""
    return format(v, fmt).replace("-", "−")


def _colour_balance_params(ser: dict) -> list[str]:
    """In the dialog's words: each tonal range by its Tone name, each slider by
    both its ends, then the switches and the Limit-to rows."""
    from .color_balance import TONES
    lines = []
    for tone in TONES:
        v = ser.get(tone) or (0, 0, 0)
        moved = [f"{axis} {_signed(round(float(x) * 100), '+d')}"
                 for axis, x in zip(_CB_AXES, v) if round(float(x) * 100)]
        if moved:
            lines.append(f"- {tone.capitalize()}: {', '.join(moved)}")
    if not lines:
        lines.append("- no tonal range moved")
    lines.append(f"- Preserve luminosity: {'on' if ser.get('preserve_lum', True) else 'off'}")
    lines.append(f"- Strength: {round(float(ser.get('strength', 1.0)) * 100)}%")
    lo, hi = float(ser.get("lo", 0.0)), float(ser.get("hi", 1.0))
    if (lo, hi) != (0.0, 1.0):
        lines.append(f"- Range: brightness {lo:.2f} to {hi:.2f}, "
                     f"Feather {float(ser.get('feather', 0.08)):.2f}")
    if ser.get("invert"):
        lines.append("- Invert the range: on")
    return lines


def _tint_values(ser) -> tuple[float, float] | None:
    try:
        t, w = (float(v) for v in ser)
    except (TypeError, ValueError):
        return None
    return t, w


# The panel's two sliders (step_panels: "Green ←→ Magenta", "Cool ←→ Warm"),
# −1…+1, shown "+0.25" as the panel's value labels do.
_TINT_SLIDERS = (("tint", "Green ←→ Magenta", ("green", "magenta")),
                 ("temperature", "Cool ←→ Warm", ("cool", "warm")))


def _tint_headline(ser) -> str:
    if (v := _tint_values(ser)) is None:
        return ""
    return ", ".join(f"{name} {_signed(x, '+.2f') if round(x, 2) else '0.00'}"
                     for (name, _l, _e), x in zip(_TINT_SLIDERS, v))


def _tint_params(ser) -> list[str]:
    if (v := _tint_values(ser)) is None:
        return [f"- values: {', '.join(_num(x) for x in ser)}"]
    out = []
    for (name, label, (lo, hi)), x in zip(_TINT_SLIDERS, v):
        where = "centred" if round(x, 2) == 0 else f"towards {hi if x > 0 else lo}"
        out.append(f"- {name} ({label}): {_signed(x, '+.2f') if round(x, 2) else '0.00'}, {where}")
    return out


def _spikes_params(ser: dict) -> list[str]:
    """In the dialog's order and units (star_spikes_dialog._on_change)."""
    out = []
    if "length" in ser:
        out.append(f"- length: {float(ser['length']):.2f}")
    if "intensity" in ser:
        out.append(f"- intensity: {round(float(ser['intensity']) * 100)}%")
    if "count" in ser:
        out.append(f"- number of stars: {int(ser['count'])}")
    if "angle" in ser:
        out.append(f"- rotation: {float(ser['angle']):g}°")
    if "variation" in ser:
        out.append(f"- variation: {round(float(ser['variation']) * 100)}%")
    if "colour" in ser:
        out.append(f"- star colour: ×{float(ser['colour']):.2f}")
    return out


def _background_params(ser) -> list[str]:
    """Painted Background: the amount and how much was painted. The strokes
    themselves are the project's, not report prose."""
    out = [f"- amount: {ser.get('amount', '')}"]
    if ser.get("margin"):
        m = int(ser["margin"])
        out.append(f"- margin: {m} box{'es' if m > 1 else ''}")
    strokes = ser.get("strokes")
    if strokes is None:
        out.append("- painting: none (automatic selection only)")
    else:
        for kind, word in (("sky", "sky"), ("nebula", "nebula"), ("erase", "erase")):
            n = sum(1 for s in strokes if s.get("kind") == kind)
            if n:
                out.append(f"- {word} strokes: {n}")
        if not strokes:
            out.append("- painting: none")
    return out


_DICT_PARAMS = {
    "Background": _background_params,
    "Color": _colour_params,
    "Noise Reduction": _nr_params,
    # Retired 2026-10-05; an old project holds it with NR's option shape.
    "Linear Denoise": _nr_params,
    "AI Denoise": _nr_params,
    "Crop": _shape_params,
    "Trim": _shape_params,
    "Rotate / Flip": lambda ser: [],     # the headline says it all
    "Stretch": _stretch_params,
    "Curves": _curves_params,
    "Narrowband": _narrowband_params,
    "Colour Balance": _colour_balance_params,
    "Star Spikes": _spikes_params,
    # A tap has no settings; its record names only the splitter (Engines).
    "Star Colour": lambda ser: [],
    "Sharpen Nebulosity": lambda ser: [],
    "Dark Structure": lambda ser: [],
}


def _headline(name: str, ser) -> str:
    if ser is _FAILED or ser is None:
        return ""
    if isinstance(ser, bool):
        return str(ser)
    if isinstance(ser, (int, float, str)):
        return f"{ser}"
    if isinstance(ser, list) and name == "Colour Tint":
        return _tint_headline(ser)
    if isinstance(ser, dict):
        if name == "Levels":
            return _levels_headline(ser)
        if name == "Stretch" and "amount" in ser:
            # The linkage changes what a stretch does to colour: the headline
            # says it, as the log line does ("0.12 unlinked").
            linked = "linked" if ser.get("linked", True) else "unlinked"
            return f"{ser['amount']} {linked}"
        if name == "Background" and ser.get("method") == "painted":
            return f"{ser.get('amount', '')}, painted"
        if name == "Rotate / Flip":
            from .orient import LABELS
            return LABELS.get(ser.get("turn"), str(ser.get("turn", "")))
        if name == "Color":
            return _colour_headline(ser)
        if name == "Colour Balance":
            # Not a single field: which of the three tonal ranges were moved.
            from .color_balance import describe
            return describe(ser)
        if name in ("Noise Reduction", "Linear Denoise", "AI Denoise"):
            return _nr_headline(ser)
        if name in _SHAPE_STEPS:
            return _shape_headline(ser)
        field = _HEADLINE_FIELD.get(name)
        if field and ser.get(field) not in (None, ""):
            return f"{ser[field]}"
    return ""   # lists / unmapped dicts -> name only


# What the numbers in a POSITIONAL option mean. Without this the report prints
# "- values: 0.1, 0.9" and the reader has to guess; for Starless Levels those
# two numbers are the entire content of the tool. Names only — the order is the
# option's own, so a wrong name here is a wrong report, and each is pinned by a
# test against the code that produces the tuple.
# The names are the ones the PANEL puts beside each slider (step_panels.py:606,
# 612, 618, 710, 715), so the report and the control the user moved agree.
_POSITIONAL_FIELDS = {
    "Levels": ("black point", "midtones", "white point"),
    "Saturation": ("saturation", "nebula boost"),
    "Starless Levels": ("black point", "white point"),
}


def _levels_auto_words(version: int) -> str:
    from .inspect import CRUSHED_LIMIT
    if version >= 2:
        return (f"auto, stopped where needed so no colour is crushed past the "
                f"{CRUSHED_LIMIT * 100:g}% clipping warning")
    return "auto"


def _levels_headline(ser: dict) -> str:
    from .levels import describe_offsets, parse_levels_option
    p = parse_levels_option(ser)
    parts = ["auto (stops at the clipping limit)" if p.auto and p.version >= 2
             else "auto" if p.auto else ""]
    parts.append(describe_offsets(p.offsets))
    return ", ".join(x for x in parts if x)


def _levels_params(ser: dict) -> list[str]:
    """The dict option in the panel's words: what each slider was set to, and
    the colours moved (only when one was)."""
    from .levels import describe_offsets, parse_levels_option
    p = parse_levels_option(ser)
    if p.auto:
        lines = [f"- black point: {_levels_auto_words(p.version)}",
                 "- midtones: 1.000", "- white point: 1.000"]
    else:
        # Three decimals, the offsets' precision: Auto's continuous black
        # printed seventeen digits.
        lines = [f"- black point: {p.black:.3f}", f"- midtones: {p.gamma:.3f}",
                 f"- white point: {p.white:.3f}"]
    if colours := describe_offsets(p.offsets):
        lines.append(f"- one colour's black point: {colours}")
    return lines


def _plain_key(k) -> str:
    return str(k).replace("_", " ")


def _render_params(ser, name: str = "") -> list[str]:
    if isinstance(ser, dict) and name == "Levels":
        return _levels_params(ser)
    if isinstance(ser, dict) and name in _DICT_PARAMS:
        return _DICT_PARAMS[name](ser)
    if isinstance(ser, list) and name == "Curves":
        return _curves_params(ser)      # a bare list is the pre-matrix RGB curve
    if isinstance(ser, list) and name == "Colour Tint":
        return _tint_params(ser)
    if isinstance(ser, dict):
        # A step with no renderer yet: readable keys and values rather than
        # Python, so a new tool degrades to plain words (the every-step test
        # in tests/core/test_provenance_coverage.py names it either way).
        return [f"- {_plain_key(k)}: "
                + (", ".join(_num(x) for x in v) if isinstance(v, (list, tuple)) else _num(v))
                for k, v in ser.items()]
    if isinstance(ser, list):
        fields = _POSITIONAL_FIELDS.get(name)
        # Only when the count matches: a tool that gains a fourth number must
        # fall back to the unlabelled form rather than silently mislabel three
        # of them and drop the new one.
        if fields and len(fields) == len(ser):
            return [f"- {f}: {_num(v)}" for f, v in zip(fields, ser)]
        return [f"- values: {', '.join(_num(v) for v in ser)}"]
    return []


def _human_date(date: datetime.date) -> str:
    return f"{date.day} {date:%B %Y}"


_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>])")


def _md_escape(s) -> str:
    """Escape Markdown/inline specials in free-text metadata (e.g. a FITS OBJECT
    name typed by the user) so it can't corrupt the report's structure."""
    return _MD_SPECIAL.sub(r"\\\1", str(s).replace("\n", " ").replace("\r", " "))


def _capture_lines(metadata: dict, source_label: str | None = None) -> list[str]:
    out: list[str] = []
    target = metadata.get("target") or metadata.get("target_solved")
    if target:
        out.append(f"- Target: {_md_escape(target)}")
    integ = resolve_integration(metadata)
    if integ is not None and integ.total_s is not None:
        s = format_integration(integ.total_s)
        if integ.frames is not None and integ.per_sub_s is not None:
            s += f" ({integ.frames} × {integ.per_sub_s:g}s)"
        out.append(f"- Total integration: {s}")
    # This used to print the S30 Pro's sensor unconditionally, which made the
    # report state a falsehood on anyone else's data — in the one document
    # meant to be an authoritative record of how the image was made. Say what
    # the file says, and mark it when we are only assuming.
    if (cam := identify(metadata)) is not None:
        out.append(f"- Camera: {cam.sensor} ({cam.name})")
    else:
        out.append(f"- Camera: {DEFAULT_INSTRUMENT.sensor} (assumed — no camera in the file)")
    # What else the header held, said only when it is there (2026-10-17).
    if filt := str(metadata.get("filter") or "").strip():
        from .filter_type import detect_data_type
        dual = detect_data_type(metadata) == "dualband"
        out.append(f"- Filter: {_md_escape(filt)}" + (" (dual-band)" if dual else ""))
    if (gain := _number(metadata.get("gain"))) is not None:
        out.append(f"- Gain: {gain:g}")
    if (focal := _number(metadata.get("focal_length"))) is not None:
        out.append(f"- Focal length: {focal:g} mm")
    if metadata.get("date"):
        # The app's one way of saying when (format_capture_span): a run past
        # midnight, or over several nights, is the whole span, not its first date.
        span = format_capture_span(metadata.get("date"), metadata.get("date_end"))
        out.append(f"- Captured: {_md_escape(span or str(metadata['date']).split('T')[0])}")
    if source_label and (name := _file_name(source_label)):
        out.append(f"- Source file: {_md_escape(name)}")
    if isinstance(metadata.get("trimmed"), bool):
        # The stacker's TRIMMED card, in the stack dialog's own words.
        out.append(f"- Stacked with \u201cTrim the ragged edges\u201d: "
                   f"{'on' if metadata['trimmed'] else 'off'}")
    if metadata.get("target_solved"):
        out.append(f"- Plate solve: {_md_escape(metadata['target_solved'])} (solved)")
    return out


def _number(v) -> float | None:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


_IMAGE_FILE = re.compile(r"\.(fits?|fts|fz|tiff?|xisf|png|jpe?g)$", re.IGNORECASE)


def _file_name(label: str) -> str:
    """The file's NAME, when the label is one: never a folder (a report is
    shared, and a path names the person's disk). "stacked master" and the other
    labels for a picture made in memory are not files and are not called one."""
    name = re.split(r"[\\/]", str(label))[-1].strip()
    return name if _IMAGE_FILE.search(name) else ""


# ---- Where the picture came from -------------------------------------------
# Upscale Crop's "Open as copy" and Combine each open a NEW project: the steps
# list starts empty, and the report said "No processing steps applied" about a
# picture that had been enlarged, or assembled from two masters. What each
# recorded in the image's metadata is said instead — and nothing more.
COMBINED_SOURCE_LABEL = "combined narrowband"   # MainWindow._open_combined's label


def _origin_lines(metadata: dict, source_label: str | None) -> list[str]:
    up = metadata.get("upscale")
    if isinstance(up, dict):
        scale = up.get("scale", "?")
        engine = up.get("engine") or "an unrecorded engine"
        src = metadata.get("source_label")
        out = [f"An enlarged copy made with Upscale Crop"
               + (f" from {_md_escape(src)}" if src else "")
               + ". The processing that produced the picture it was made from is "
               "not part of this project and is not listed here.", ""]
        out.append(f"- Upscale: {scale}× ({_md_escape(engine)})")
        if (crop := up.get("crop")) and len(crop) == 4:
            t, b, l, r = (int(v) for v in crop)
            out.append(f"- Region of the source: {r - l} × {b - t} px, "
                       f"left {l}, top {t}")
        else:
            out.append("- Region of the source: the whole picture")
        if up.get("tighten") is not None:
            out.append(f"- Star tightening: {_num(float(up['tighten']))}")
        if "fabricates" in up:
            out.append("- Detail: contains synthesized detail — not for measurement"
                       if up["fabricates"] else
                       "- Detail: enlarged only, no synthesized detail")
        return out
    comb = metadata.get("combine")
    if isinstance(comb, dict):
        out = ["Combined from separate Ha and OIII masters with Combine: Ha in red, "
               "OIII in green and blue.", ""]
        if comb.get("ha"):
            out.append(f"- Ha master: {_md_escape(comb['ha'])}")
        if comb.get("oiii"):
            out.append(f"- OIII master: {_md_escape(comb['oiii'])}")
        if comb.get("balance") is not None:
            out.append(f"- OIII balance: {round(float(comb['balance']) * 100)}% "
                       "(0% as measured, 100% matched to Ha)")
        if "aligned" in comb:
            shift = comb.get("shift")
            if comb["aligned"] and shift and len(shift) == 2:
                dy, dx = float(shift[0]), float(shift[1])
                out.append(f"- OIII aligned to Ha: moved {_num(abs(dx))} px "
                           f"{'right' if dx >= 0 else 'left'} and {_num(abs(dy))} px "
                           f"{'down' if dy >= 0 else 'up'}")
            else:
                # Either declined, or never offered (the pair was already
                # within tolerance); the record does not say which.
                out.append("- OIII moved to align with Ha: no")
        return out
    if source_label == COMBINED_SOURCE_LABEL:
        # Opened before Combine recorded its inputs (2026-10-16).
        return ["Combined from separate Ha and OIII masters with Combine. Which files, "
                "and the settings used, were not recorded.", ""]
    return []


# ---- Engines ---------------------------------------------------------------
_DECONV_UNRECORDED = ("not recorded — BlurXTerminator when RC-Astro was set up, "
                      "otherwise Nocturne's built-in sharpen")
_SPLIT_UNRECORDED = ("not recorded — the stars were separated by StarXTerminator, "
                     "StarNet2 or Nocturne's own split, whichever was set up")
# Three star steps do NOT fall back to a split: without a star tool they work on
# the whole image, or inside a star mask (core.receipt._FALLBACKS; the log says
# the same, MainWindow._step_log_label).
_WHOLE_UNRECORDED = ("not recorded — the stars were separated by StarXTerminator or "
                     "StarNet2 if one was set up; otherwise it worked on the whole "
                     "image, with nothing separated")
_MASK_UNRECORDED = ("not recorded — the stars were separated by StarXTerminator or "
                    "StarNet2 if one was set up; otherwise it worked inside a star mask")
# Steps whose engine the history does not record, with what can honestly be
# said instead. The star steps are core.receipt's SPLIT_STAGES plus the two
# Enhancements taps that split (steps/enhance_step._LAYERED).
_UNRECORDED = {"Deconvolution": _DECONV_UNRECORDED,
               "Narrowband": _WHOLE_UNRECORDED, "Colour Balance": _WHOLE_UNRECORDED,
               "De-green Stars": _MASK_UNRECORDED,
               **{n: _SPLIT_UNRECORDED for n in (
                   "Saturation", "Star Reduction", "Starless Levels", "Star Colour",
                   "Sharpen Nebulosity")}}
_STAGE_OF = {"Saturation": "saturation", "Star Reduction": "star_reduction"}
# The two split taps record the splitter that ran since 2026-10-17
# (steps/enhance_step.tap_record), in splitter_name's words.
# Dark Structure since 2026-12-03; an older record of it is "" and split nothing.
_SPLIT_TAPS = ("Star Colour", "Sharpen Nebulosity", "Dark Structure")
_SPLITTER_NAMES = {"StarX": "StarXTerminator", "StarNet2": "StarNet2",
                   "free": "Nocturne (built-in star split)"}


def _engine_text(name: str, ser) -> str | None:
    """What ran for one entry, from its record alone, or None when the step has
    no engine choice (or, for a star step, split nothing)."""
    if name == "Background":
        # GraXpert, or the painted fit, which is Nocturne's own code.
        if isinstance(ser, dict) and ser.get("method") == "painted":
            return "**Nocturne**"
        return None if ser == "off" else "**GraXpert**"
    if name == "Color":
        if not isinstance(ser, dict):
            return "not recorded"
        landed = STAR_BALANCE_ENGINE if ser.get("ran") == "star" else SKY_BALANCE_ENGINE
        if ser.get("stepped_aside"):
            return (f"**{landed}** — photometric calibration was chosen and "
                    "stepped aside: it isn't meaningful through a dual-band filter")
        if ser.get("fell_back"):
            return (f"**{landed}** — photometric calibration was chosen "
                    "but could not run")
        if ser.get("method") == "photometric":
            if "fell_back" in ser:
                return "**ASTAP + Gaia** — photometric calibration (SPCC)"
            # Written explicitly since 2026-10-16; before that a successful
            # run and an unrecorded fallback (pre-0.44) looked the same.
            return ("ASTAP + Gaia was chosen (photometric calibration); whether it ran "
                    "or fell back to sky balance was not recorded for this step")
        if ser.get("method") == "star" and ser.get("ran") != "sky":
            return f"**{STAR_BALANCE_ENGINE}**"
        return f"**{SKY_BALANCE_ENGINE}**"
    if name == "Noise Reduction":
        ran, known = _nr_ran(ser)
        if known:
            return f"**{ran}**"
        if ran:
            return f"not recorded — {ran} was requested"
        return "not recorded"
    if name in _SPLIT_TAPS and isinstance(ser, dict) and ser.get("ran") in _SPLITTER_NAMES:
        return f"**{_SPLITTER_NAMES[ser['ran']]}**"
    if name in _UNRECORDED:
        from .receipt import splits_stars
        if name in _STAGE_OF and not splits_stars(_STAGE_OF[name], ser):
            return None
        return _UNRECORDED[name]
    return None


def _engine_lines(ser_entries, saved_version) -> list[str]:
    """One line per step that has an engine choice, from what its record says
    ran. A step applied more than once with different results is named once
    per result, by step number."""
    by_name: dict[str, list[tuple[int, str]]] = {}
    for i, (name, ser) in enumerate(ser_entries, 1):
        if ser is _FAILED:
            continue
        text = _engine_text(name, ser)
        if text is not None:
            by_name.setdefault(name, []).append((i, text))
    lines = []
    for name, found in by_name.items():
        texts = list(dict.fromkeys(t for _i, t in found))
        if texts == [_SPLIT_UNRECORDED]:
            continue        # said once, for all of them, below
        if len(texts) == 1:
            lines.append(f"- {name}: {texts[0]}")
        else:
            for i, t in found:
                lines.append(f"- {name} (step {i}): {t}")
    # Eight star steps with the same unknown would be eight identical lines.
    split = [n for n, found in by_name.items()
             if [t for _i, t in found] and set(t for _i, t in found) == {_SPLIT_UNRECORDED}]
    if split:
        lines.append(f"- {', '.join(split)}: {_SPLIT_UNRECORDED}")
    return lines


# ---- Who applied a step ----------------------------------------------------
# The two runs that apply several steps at once (MainWindow._record_auto_run).
AUTO_ENHANCE = "auto_enhance"
PRESET = "preset"


def run_origin(by: str, name: str) -> dict:
    """The record a run leaves beside each step it applied."""
    return {"by": by, "name": name}


def _origin_words(origin) -> str:
    if not isinstance(origin, dict):
        return ""
    name = _md_escape(origin.get("name") or "")
    if origin.get("by") == AUTO_ENHANCE:
        return "applied by Auto Enhance" + (f" ({name})" if name else "")
    if origin.get("by") == PRESET:
        return f"from preset \u2018{name}\u2019" if name else "from a preset"
    return ""


def _origin_notes(origins, n: int) -> dict[int, str]:
    """{index of a run's first step: its note}. A run's steps are consecutive
    and share one record; the note names its range, so the steps after it
    need no closing line."""
    origins = list(origins or [])[:n] + [None] * max(0, n - len(origins or []))
    notes, i = {}, 0
    while i < n:
        words = _origin_words(origins[i])
        if not words:
            i += 1
            continue
        j = i
        while j + 1 < n and origins[j + 1] == origins[i]:
            j += 1
        span = f"Step {i + 1}" if i == j else f"Steps {i + 1}\u2013{j + 1}"
        notes[i] = f"_{span} \u2014 {words}_"
        i = j + 1
    return notes


def build_report(entries, metadata, *, app_version: str, date: datetime.date,
                 settings=None, saved_version: str | None = None,
                 source_label: str | None = None, origins=None) -> str:
    """The Engines section comes from the RECORD — what each step stored about
    the engine that ran — never from today's tool setup, which said "ASTAP +
    Gaia" or "sky balance" according to what is installed now and contradicted
    the steps above it (2026-10-16). `settings` is accepted for older callers
    and no longer read."""
    ser_entries = []
    for name, option in entries:
        try:
            ser = _serialize(name, option)
            if name in _SHAPE_STEPS and isinstance(ser, dict) and "aspect" in ser:
                ser = {**ser, "aspect": shape_label(str(ser["aspect"]))}
            ser_entries.append((name, ser))
        except Exception:
            ser_entries.append((name, _FAILED))

    lines = ["# Nocturne processing report", ""]
    lines.append("## Capture")
    lines += _capture_lines(metadata or {}, source_label)
    lines.append("")

    origin = _origin_lines(metadata or {}, source_label)
    if origin:
        lines.append("## Made from")
        lines.append("")
        lines += origin
        lines.append("")

    lines.append("## Processing steps")
    lines.append("")
    if not ser_entries:
        lines.append("_No steps applied since it was made._" if origin
                     else "_No processing steps applied._")
    else:
        # `origins` (aligned with entries): which Auto Enhance run or preset
        # applied a step, said once above the steps it applied.
        notes = _origin_notes(origins, len(ser_entries))
        for i, (name, ser) in enumerate(ser_entries, 1):
            if i - 1 in notes:
                if i > 1:
                    lines.append("")
                lines += [notes[i - 1], ""]
            h = _headline(name, ser)
            lines.append(f"{i}. {name}" + (f" — {h}" if h else ""))
    lines.append("")

    blocks = []
    for i, (name, ser) in enumerate(ser_entries, 1):
        if ser is _FAILED:
            blocks.append((i, name, ["- (parameters unavailable)"]))
        elif isinstance(ser, (dict, list)):
            body = _render_params(ser, name)
            if body:
                blocks.append((i, name, body))
    if blocks:
        lines.append("## Parameters")
        lines.append("")
        for i, name, body in blocks:
            lines.append(f"### {i}. {name}")
            lines += body
            lines.append("")

    # Which implementation ran. Several steps have an external tool and a
    # built-in fallback whose results differ materially, and from the outside
    # the two are the same line in a history.
    engine_lines = _engine_lines(ser_entries, saved_version)
    if engine_lines:
        lines.append("## Engines")
        lines.append("")
        lines.append("_Which tool ran each step that has a choice, as the project "
                     "recorded it. Where it was not recorded, the line says so rather "
                     "than guessing from the tools set up today._")
        lines.append("")
        lines += engine_lines
        lines.append("")

    lines.append("---")
    # "Nocturne 0.33.0 · report generated 17 September 2026" READ as "made with
    # 0.33.0", which for a project processed months earlier and opened today is
    # simply false — in the one document whose purpose is to be an authoritative
    # record. The version is now attributed to the REPORT, and the version that
    # last touched the project is named separately when it is known and differs.
    footer = f"Report generated by Nocturne {app_version} on {_human_date(date)}"
    if saved_version and saved_version != app_version:
        footer += f" · project last saved by Nocturne {saved_version}"
    lines.append(footer)
    return "\n".join(lines).rstrip() + "\n"
