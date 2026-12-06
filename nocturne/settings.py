from __future__ import annotations

import json
import glob
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field


def resolve_settings_path(home: str | None = None) -> str:
    """Path to settings.json under ~/.nocturne, creating the directory. On first
    run, migrate a pre-rename ~/.seestar_processor/settings.json if present so the
    user keeps their configured tool paths."""
    home = home if home is not None else os.path.expanduser("~")
    config_dir = os.path.join(home, ".nocturne")
    os.makedirs(config_dir, exist_ok=True)
    new_settings = os.path.join(config_dir, "settings.json")
    legacy = os.path.join(home, ".seestar_processor", "settings.json")
    if not os.path.exists(new_settings) and os.path.exists(legacy):
        try:
            shutil.copyfile(legacy, new_settings)
        except OSError:
            pass  # best-effort; a failed migration just starts fresh
    return new_settings


# Plate-solve annotation overlay defaults, shared with nocturne.ui.solve_panel
# (which imports these rather than redefining them) so the panel's checkbox
# states and the persisted settings can never drift apart. "by_type" (Colour by
# type) was removed 2026-10-15 when the two tiers replaced it; an old file that
# still carries it loads, and the panel drops it on hydration.
DEFAULT_ANNOTATION_LAYERS = {
    "objects": True, "stars": True, "grid": False,
    "compass": True, "scale": True,
}
DEFAULT_ANNOTATION_DENSITY = "balanced"


@dataclass
class Settings:
    graxpert_path: str = ""
    rcastro_path: str = ""
    base_dir: str = ""
    denoise_engine: str = "rcastro"
    astap_path: str = ""
    # StarNet2: a FREE star/starless split, the same job StarXTerminator does.
    # Nine surfaces depend on a split, and without RC-Astro they all fall back to
    # core/starless.py, which calls itself "an availability fallback, not a
    # quality match". See docs/superpowers/specs/2026-09-18-starnet2-integration.md.
    starnet_path: str = ""
    # No longer read by the main window: the step help moved to its own window
    # (2026-10-05). Kept so settings files and Stack's own flag (below) are
    # untouched — Stack's tests pin that toggling it leaves this alone.
    help_expanded: bool = True
    # Stack's own "How this works", apart from the main window's step help
    # and folded by default (spec 2026-09-28 §6a): Andreas found the dialog
    # "way too busy" for a new user. help_expanded keeps its novice-first
    # default for the main window, where the step help is the lesson.
    stack_help_expanded: bool = False
    # Stack and Ha/OIII fold their option groups to one summary line; the
    # choice is remembered (spec 2026-09-27 §2.2). One setting for both: the
    # two bands are the same control, and folding one is a statement about
    # how much of the dialog you want to see, not about Ha/OIII. Folded for a
    # new user (spec 2026-09-28 §6b); a saved choice is kept.
    frame_options_folded: bool = True
    # The quality chart's "▾ Hide chart", shared by Stack and Ha/OIII for the
    # reason the band's fold is: it is one chart, in the same place in both.
    quality_chart_folded: bool = False
    window_geometry: str = ""       # Qt saveGeometry(), hex; "" = size from the screen
    # Nocturne asks GitHub for the latest release on every launch, which means
    # every start sends the user's IP to github.com tagged as a Nocturne user.
    # That was true and undisclosed until 2026-09-17; it is now on the privacy
    # page and it can be turned off here. Default on: a beta that cannot tell
    # people a fix exists is worse for them than the request is.
    check_updates: bool = True
    solve_window_geometry: str = ""  # Plate Solve tool window, Qt saveGeometry() hex (its SIZE)
    help_window_geometry: str = ""   # the help window, Qt saveGeometry() hex (size AND place)
    # Where it sits RELATIVE to the main window, [dx, dy]; [] = default corner.
    # Relative, so it opens on top of Nocturne on whichever screen Nocturne is
    # now (Andreas, 2026-10-01: several monitors; an absolute place left it on
    # another screen). The geometry above still supplies the size.
    solve_window_offset: list = field(default_factory=list)
    toolbar_style: str = "text"     # "text" (icons and text) or "icons" (icons only, for small screens)
    update_notified_version: str = ""  # the release already announced once — never repeated
    # Usage counting, opt-in and three-valued: "unset" is "not asked yet", which
    # must never be confused with "no". See core/telemetry.py for the whole
    # protocol and why the id rotates monthly.
    telemetry: str = "unset"
    telemetry_id: str = ""            # random, regenerated every calendar month
    telemetry_id_month: str = ""      # the month that id belongs to, e.g. "2026-09"
    telemetry_last_ping: str = ""     # ISO date of the last daily ping
    telemetry_first_run_sent: bool = False
    handle: str = ""                # user's @handle, burned onto shared images
    recent_projects: list[str] = field(default_factory=list)  # most-recent-first, capped
    last_project_dir: str = ""      # directory a "new project" file picker should open in
    annotation_layers: dict = field(default_factory=lambda: dict(DEFAULT_ANNOTATION_LAYERS))
    annotation_density: str = DEFAULT_ANNOTATION_DENSITY
    # Share caption styling. Persisted because these are a personal house style,
    # not a per-image decision — re-picking them on every share would be absurd.
    share_caption_size: float = 0.028
    share_caption_colour: str = "#ffffff"
    share_caption_placement: str = "on"
    share_caption_align: str = "left"
    share_band_opacity: float = 0.59
    # The plate replaces the caption line. The five share_caption_* fields above
    # STAY: they are what the migration in load_settings reads to decide that an
    # existing user belongs on the Data preset.
    plate_preset: str = "Scrim"
    plate_style: dict = field(default_factory=dict)          # user's edits to it
    plate_user_presets: list = field(default_factory=list)   # their own saved looks
    # The preset browser: "" = from the screen (list below COMPACT_BELOW_HEIGHT), "grid" or "list".
    preset_view: str = ""
    preset_sort: str = "created"        # one of user_presets.SORT_KEYS
    # The Share video's end-card wordmark. "" is a real choice (no wordmark),
    # so it is loaded with .get, never `or`, which would turn it back into the default.
    share_wordmark: str = "NOCTURNE"
    # Export/Share signature: a transparent PNG blended onto the picture. The
    # path points at Nocturne's own copy of the file. Ranges are enforced on
    # load (core.signature.SIZE_RANGE / OPACITY_RANGE), not by the dataclass.
    signature_path: str = ""
    signature_place: str = "br"
    signature_size: float = 0.12
    signature_opacity: float = 0.85
    signature_details: bool = False


def _clamp_float(value, default: float, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v)) if v == v else default


def load_settings(path: str) -> Settings:
    if not os.path.exists(path):
        return Settings()
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    # A settings file carrying the caption keys was written by a build that
    # shipped the caption band, so that user's shares already look like Data.
    # Landing them on the new default would silently change every export they
    # make, so they get Data — which reproduces what they had — and can move
    # when they choose to. Presence of the keys, not their values: someone who
    # was happy with the caption defaults is exactly as entitled to keep their
    # look as someone who tuned it. A file written before those keys existed is
    # not evidence of anything, and starts on Scrim.
    caption_era = any(k in data for k in (
        "share_caption_size", "share_caption_colour", "share_caption_placement",
        "share_caption_align", "share_band_opacity"))
    return Settings(
        graxpert_path=data.get("graxpert_path", ""),
        rcastro_path=data.get("rcastro_path", ""),
        base_dir=data.get("base_dir", ""),
        denoise_engine=data.get("denoise_engine", "rcastro"),
        astap_path=data.get("astap_path", ""),
        starnet_path=data.get("starnet_path", ""),
        help_expanded=data.get("help_expanded", True),
        stack_help_expanded=data.get("stack_help_expanded", False),
        frame_options_folded=data.get("frame_options_folded", True),
        quality_chart_folded=data.get("quality_chart_folded", False),
        window_geometry=data.get("window_geometry", ""),
        # Explicit, like every line here — which means A NEW FIELD MUST BE ADDED
        # TO THIS LIST or it is written by save_settings and never read back.
        # check_updates was added on 2026-09-17 and did exactly that: the
        # checkbox worked, the file held `false`, and the next launch asked
        # GitHub anyway. Caught by the test that asserts the REQUEST is not made.
        check_updates=data.get("check_updates", True),
        update_notified_version=data.get("update_notified_version", ""),
        toolbar_style=data.get("toolbar_style", "text"),
        solve_window_geometry=data.get("solve_window_geometry", ""),
        help_window_geometry=data.get("help_window_geometry", ""),
        solve_window_offset=list(data.get("solve_window_offset", []) or []),
        telemetry=data.get("telemetry", "unset"),
        telemetry_id=data.get("telemetry_id", ""),
        telemetry_id_month=data.get("telemetry_id_month", ""),
        telemetry_last_ping=data.get("telemetry_last_ping", ""),
        telemetry_first_run_sent=data.get("telemetry_first_run_sent", False),
        handle=data.get("handle", ""),
        recent_projects=data.get("recent_projects", []),
        last_project_dir=data.get("last_project_dir", ""),
        annotation_layers=data.get("annotation_layers", dict(DEFAULT_ANNOTATION_LAYERS)),
        annotation_density=data.get("annotation_density", DEFAULT_ANNOTATION_DENSITY),
        share_caption_size=float(data.get("share_caption_size", 0.028)),
        share_caption_colour=data.get("share_caption_colour", "#ffffff"),
        share_caption_placement=data.get("share_caption_placement", "on"),
        share_caption_align=data.get("share_caption_align", "left"),
        share_band_opacity=float(data.get("share_band_opacity", 0.59)),
        plate_preset=data.get("plate_preset", "Data" if caption_era else "Scrim"),
        plate_style=data.get("plate_style", {}) or {},
        plate_user_presets=data.get("plate_user_presets", []) or [],
        preset_view=data.get("preset_view", ""),
        preset_sort=data.get("preset_sort", "created"),
        share_wordmark=data.get("share_wordmark", "NOCTURNE"),
        signature_path=str(data.get("signature_path", "") or ""),
        signature_place=(data.get("signature_place") if data.get("signature_place")
                         in ("tl", "tr", "bl", "bc", "br") else "br"),
        signature_size=_clamp_float(data.get("signature_size"), 0.12, 0.04, 0.30),
        signature_opacity=_clamp_float(data.get("signature_opacity"), 0.85, 0.20, 1.0),
        signature_details=bool(data.get("signature_details", False)),
    )


def save_settings(s: Settings, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(asdict(s), f, indent=2)


MAX_RECENT_PROJECTS = 8


def add_recent_project(settings: Settings, path: str) -> None:
    """Record `path` as the most-recently-used project: dedup (moving an existing
    entry to the front rather than duplicating it), prepend, and cap the list at
    MAX_RECENT_PROJECTS. Mutates settings.recent_projects in place."""
    recent = [p for p in settings.recent_projects if p != path]
    recent.insert(0, path)
    settings.recent_projects = recent[:MAX_RECENT_PROJECTS]


def start_dir(base_dir: str) -> str:
    """The directory a file picker should open in: the configured base folder if
    it is a real existing directory, else '' (the OS default)."""
    base_dir = (base_dir or "").strip()
    return base_dir if base_dir and os.path.isdir(base_dir) else ""


def resolve_binary(path: str) -> str:
    """Resolve a macOS `.app` bundle to the executable inside it so it can be
    exec'd (picking the bundle directly causes errno 13). Other paths pass through."""
    if path.endswith(".app") and os.path.isdir(path):
        macos = os.path.join(path, "Contents", "MacOS")
        name = os.path.splitext(os.path.basename(path))[0]
        candidate = os.path.join(macos, name)
        if os.path.isfile(candidate):
            return candidate
        if os.path.isdir(macos):  # fall back to the first executable inside
            for entry in sorted(os.listdir(macos)):
                full = os.path.join(macos, entry)
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    return full
    return path


# Where each tool's own installer puts it on macOS. Auto-detection exists
# because the first user feedback this project ever received (2026-08-20) was
# that configuring these three is messy — and it was: the Browse buttons in
# Settings had been dead since 2026-08-15 (b4314fa), leaving a hand-typed
# absolute path as the only route. All three of Andreas' tools sit at these
# exact paths, so in the common case there is nothing to configure at all.
#
# A .app is listed as the BUNDLE, not the executable inside it. resolve_binary
# has always accepted a bundle, which is precisely the affordance nobody could
# reach, and it keeps this list readable.
_MAC_CANDIDATES: dict[str, list[str]] = {
    "graxpert_path": ["/Applications/GraXpert.app",
                      "~/Applications/GraXpert.app"],
    "rcastro_path": ["/Applications/RC-Astro/CLI/rc-astro",
                     "~/Applications/RC-Astro/CLI/rc-astro"],
    "astap_path": ["/Applications/ASTAP.app",
                   "~/Applications/ASTAP.app",
                   "/opt/homebrew/bin/astap"],
    # The macOS package is a DIRECTORY holding the binary next to its weights
    # (StarNet2_weights.mlpackage), which must stay together — so the candidate
    # names the binary inside it, not the folder. The version is in the folder
    # name, hence the glob.
    # The .pkg installer puts the binary in /usr/local/bin and its weights in
    # /usr/local/lib/starnet2. That path is NOT reachable through `which:` from
    # a bundled .app: launchd hands a Finder-launched process
    # PATH=/usr/bin:/bin:/usr/sbin:/sbin, so the same install that is found
    # from a terminal is invisible to the shipped app. Named explicitly.
    "starnet_path": ["/usr/local/bin/starnet2",
                     "~/Applications/starnet2*/starnet2",
                     "/Applications/starnet2*/starnet2",
                     "~/Applications/StarNet2/starnet2",
                     "which:starnet2"],
}

# Linux, added 2026-09-18 with the port. None of the macOS entries can match
# here and vice versa, so both lists could have been one — they are separate
# because a reader asking "where does Nocturne look on my system" should not
# have to filter someone else's paths out of the answer.
#
# The GraXpert entry is what its own zip produces: a PyInstaller directory
# bundle whose executable sits at the top. There is no installer, so wherever
# the user unpacked it IS the install — hence the several plausible homes and
# the AppImage globs. Andreas unpacked his to ~/Applications/GraXpert-linux.
_LINUX_CANDIDATES: dict[str, list[str]] = {
    "graxpert_path": ["~/Applications/GraXpert-linux/GraXpert",
                      "/opt/GraXpert-linux/GraXpert",
                      "/opt/GraXpert/GraXpert",
                      "~/GraXpert-linux/GraXpert",
                      "~/Applications/GraXpert*.AppImage",
                      "/opt/GraXpert*.AppImage",
                      "which:graxpert", "which:GraXpert"],
    "rcastro_path": ["~/Applications/RC-Astro/CLI/rc-astro",
                     "/opt/RC-Astro/CLI/rc-astro",
                     "/usr/local/RC-Astro/CLI/rc-astro",
                     "which:rc-astro"],
    "astap_path": ["/usr/bin/astap",              # the .deb lands here
                   "/usr/local/bin/astap",
                   "/opt/astap/astap",
                   "~/Applications/astap/astap",
                   "which:astap", "which:astap_cli"],
    # The .deb lands in /usr/bin; the portable CLI zip is unpacked wherever the
    # user put it, hence the globs. Same reasoning as the macOS list: name the
    # installer's path rather than trusting PATH.
    "starnet_path": ["/usr/bin/starnet2",
                     "/usr/local/bin/starnet2",
                     "~/Applications/starnet2*/starnet2",
                     "/opt/starnet2*/starnet2",
                     "~/StarNet2/starnet2",
                     "which:starnet2"],
}

# Windows, added 2026-10-12. Paths use %VARS% (expanded per machine) because
# the per-user installers write under the user's own AppData. GraXpert and
# StarNet2 are where Andreas' Windows installs put them; ASTAP is its
# installer's default. RC-Astro's Windows CLI location is NOT yet verified on a
# real install — PATH is the reliable route until it is.
_WINDOWS_CANDIDATES: dict[str, list[str]] = {
    "graxpert_path": [r"%LOCALAPPDATA%\Programs\GraXpert\GraXpert.exe",
                      r"%ProgramFiles%\GraXpert\GraXpert.exe",
                      "which:GraXpert"],
    "rcastro_path": [r"%ProgramFiles%\RC-Astro\CLI\rc-astro.exe",
                     r"%LOCALAPPDATA%\Programs\RC-Astro\CLI\rc-astro.exe",
                     "which:rc-astro"],
    "astap_path": [r"%ProgramFiles%\astap\astap.exe",
                   r"%ProgramFiles(x86)%\astap\astap.exe",
                   r"C:\astap\astap.exe",
                   "which:astap"],
    "starnet_path": [r"%ProgramFiles%\StarNet2\bin\starnet2.exe",
                     r"%ProgramFiles%\StarNet2\starnet2.exe",
                     r"%LOCALAPPDATA%\Programs\StarNet2\bin\starnet2.exe",
                     "which:starnet2"],
}

TOOL_CANDIDATES: dict[str, list[str]] = (
    _MAC_CANDIDATES if sys.platform == "darwin"
    else _WINDOWS_CANDIDATES if sys.platform == "win32" else _LINUX_CANDIDATES)


def detect_tool_paths(s: Settings, candidates: dict | None = None,
                      replace_invalid: bool = False) -> dict[str, str]:
    """Installed tools whose setting is currently EMPTY, as {field: path}.

    `replace_invalid` is for the Settings dialog's explicit rescan, and widens
    that to paths which no longer resolve to a real executable. Startup must not
    use it — but without it a fumbled path is sticky forever, because the empty
    check means nothing would ever correct it. A rescan fixes what is BROKEN and
    still never touches a working custom path.

    Never returns a field the user has already set. Someone whose tool lives
    somewhere unusual has already paid the cost of finding it, and quietly
    replacing their path with a default would be worse than not detecting at
    all — so the empty check is the whole safety model, and the test for it
    asserts the configured value is unchanged rather than merely not-default.
    """
    found: dict[str, str] = {}
    for field_name, paths in (candidates or TOOL_CANDIDATES).items():
        current = getattr(s, field_name, "")
        if current and not (replace_invalid and not is_tool(current)):
            continue                      # configured and working; leave it alone
        for raw in paths:
            # "which:<name>" is "wherever PATH says", which is how a distro
            # package or a ~/.local/bin symlink arrives. It lives IN the list
            # rather than as a hidden extra pass, so a caller passing explicit
            # candidates gets exactly those and nothing from this machine — the
            # first version consulted PATH unconditionally and broke
            # test_detects_nothing_when_nothing_is_installed, which was right to
            # complain. Listed LAST for each tool, so a real install wins over a
            # wrapper script of the same name.
            if raw.startswith("which:"):
                hit = shutil.which(raw[len("which:"):])
                if hit and is_tool(hit):
                    found[field_name] = hit
                    break
                continue
            path = os.path.expandvars(os.path.expanduser(raw))
            if "%" in path:
                continue                  # an unset %VAR% (on another OS): no such place
            if "*" in path:
                # AppImages carry their version in the filename, so the only way
                # to name one is a pattern. Newest-looking last, so sorted()[-1]
                # picks the highest version rather than the oldest.
                matches = sorted(m for m in glob.glob(path) if is_tool(m))
                if matches:
                    found[field_name] = matches[-1]
                    break
                continue
            if is_tool(path):
                found[field_name] = path
                break
    return found


def autoconfigure_tools(path: str, candidates: dict | None = None) -> list[str]:
    """Fill in any unconfigured tool found at its default location; save if so.

    Returns the field names filled, so a caller can report them. Runs at
    startup: doing it there rather than in load_settings keeps load_settings
    pure, and keeps the test suite from picking up whatever happens to be
    installed on the machine running it.
    """
    s = load_settings(path)
    found = detect_tool_paths(s, candidates)
    if not found:
        return []
    for field_name, value in found.items():
        setattr(s, field_name, value)
    save_settings(s, path)
    return sorted(found)


def starnet_valid(s: Settings) -> bool:
    return is_tool(resolve_binary(s.starnet_path))


def is_tool(path: str) -> bool:
    """Does `path` name something the app could actually RUN?

    Executable, not merely present. This asked `os.path.isfile` alone until
    2026-08-20, when Andreas pointed the GraXpert box at a markdown file: the
    toolbar cheerfully showed "GraXpert ✓" and Rescan reported "Everything
    already set up", because a .md file is indeed a file. The check named a
    property nobody cared about.

    Still not proof it is the RIGHT program — pointing GraXpert at /bin/ls would
    pass. That needs running it, which is what the Test button does via
    probe_binary; this has to stay cheap enough for a toolbar indicator on every
    settings change. Executable rejects every realistic fumble: a document, a
    folder, a download that never finished, a path typed from memory.
    """
    if not path:
        return False
    resolved = resolve_binary(path)
    if sys.platform == "win32":
        # Windows reports every existing file as executable (os.access X_OK),
        # so the markdown file the check above exists to refuse would pass.
        # What Windows can run is decided by the extension.
        exts = {e.lower() for e in os.environ.get("PATHEXT", ".EXE;.BAT;.CMD;.COM").split(";") if e}
        return os.path.isfile(resolved) and os.path.splitext(resolved)[1].lower() in exts
    return os.path.isfile(resolved) and os.access(resolved, os.X_OK)


def graxpert_valid(s: Settings) -> bool:
    return is_tool(s.graxpert_path)


def rcastro_valid(s: Settings) -> bool:
    return is_tool(s.rcastro_path)


def astap_valid(s: Settings) -> bool:
    return is_tool(s.astap_path)
