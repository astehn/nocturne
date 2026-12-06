import sys

import pytest

from tests.fake_tool import fake_tool
from nocturne.settings import (
    Settings, load_settings, save_settings, graxpert_valid,
)


def test_roundtrip(tmp_path):
    p = tmp_path / "s.json"
    save_settings(Settings(graxpert_path="/x/graxpert"), str(p))
    loaded = load_settings(str(p))
    assert loaded.graxpert_path == "/x/graxpert"


def test_preset_browser_fields_round_trip_and_default(tmp_path):
    p = tmp_path / "s.json"
    save_settings(Settings(preset_view="list", preset_sort="name"), str(p))
    loaded = load_settings(str(p))
    assert (loaded.preset_view, loaded.preset_sort) == ("list", "name")
    d = Settings()
    assert (d.preset_view, d.preset_sort) == ("", "created")


def test_missing_file_returns_defaults(tmp_path):
    s = load_settings(str(tmp_path / "nope.json"))
    assert s.graxpert_path == ""


def test_a_removed_field_left_over_in_an_old_file_is_ignored(tmp_path):
    """A settings file written by a build that still had `apply_look` (the
    Apply-button A/B trial, removed once Andreas picked look A) must still
    load — the per-field `.get` in load_settings only reads the keys it
    knows about, so an orphan key needs no migration."""
    import json
    p = tmp_path / "s.json"
    save_settings(Settings(graxpert_path="/x/graxpert"), str(p))
    data = json.loads(p.read_text(encoding="utf-8"))
    data["apply_look"] = "B"
    p.write_text(json.dumps(data), encoding="utf-8")
    loaded = load_settings(str(p))
    assert loaded.graxpert_path == "/x/graxpert"
    assert not hasattr(loaded, "apply_look")


def test_graxpert_valid(tmp_path):
    f = fake_tool(tmp_path / "graxpert")   # executable: this test passed WITHOUT it, which was the bug
    assert graxpert_valid(Settings(graxpert_path=str(f))) is True
    assert graxpert_valid(Settings(graxpert_path="/nope")) is False


def test_start_dir_returns_existing_dir(tmp_path):
    from nocturne.settings import start_dir
    assert start_dir(str(tmp_path)) == str(tmp_path)


def test_start_dir_empty_or_missing_returns_blank():
    from nocturne.settings import start_dir
    assert start_dir("") == ""
    assert start_dir("   ") == ""
    assert start_dir("/no/such/path/nocturne") == ""


def test_settings_round_trips_base_dir(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    p = str(tmp_path / "settings.json")
    save_settings(Settings(base_dir=str(tmp_path)), p)
    assert load_settings(p).base_dir == str(tmp_path)


def test_load_settings_defaults_base_dir_blank(tmp_path):
    import json
    from nocturne.settings import load_settings
    p = str(tmp_path / "s.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"graxpert_path": "", "rcastro_path": ""}, f)   # no base_dir key
    assert load_settings(p).base_dir == ""


def test_denoise_engine_persists(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    p = str(tmp_path / "s.json")
    save_settings(Settings(graxpert_path="g", rcastro_path="r", base_dir="d",
                           denoise_engine="graxpert"), p)
    assert load_settings(p).denoise_engine == "graxpert"


def test_denoise_engine_defaults_to_rcastro(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    p = str(tmp_path / "s.json")
    save_settings(Settings(), p)                 # no engine set
    assert load_settings(p).denoise_engine == "rcastro"


def test_astap_path_round_trips(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings, astap_valid
    p = str(tmp_path / "settings.json")
    save_settings(Settings(astap_path="/opt/astap/astap"), p)
    assert load_settings(p).astap_path == "/opt/astap/astap"   # survives save+load


def test_astap_valid_checks_it_is_runnable(tmp_path):
    # Was test_astap_valid_checks_file, and it wrote the single character "x"
    # and asserted that counted as ASTAP. The name was accurate: it checked for
    # a FILE, which is not the question anyone was asking.
    from nocturne.settings import Settings, astap_valid
    assert astap_valid(Settings(astap_path="")) is False
    real = fake_tool(tmp_path / "astap", "x")
    assert astap_valid(Settings(astap_path=str(real))) is True
    assert astap_valid(Settings(astap_path=str(tmp_path / "nope"))) is False


def test_help_expanded_defaults_true_and_round_trips(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    assert Settings().help_expanded is True                 # novice-first default
    p = tmp_path / "s.json"
    save_settings(Settings(help_expanded=False), str(p))
    assert load_settings(str(p)).help_expanded is False       # survives round-trip


def test_help_expanded_absent_in_old_file_defaults_true(tmp_path):
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"base_dir": "/x"}), encoding="utf-8")              # pre-feature settings.json
    assert load_settings(str(p)).help_expanded is True


def test_window_geometry_defaults_blank_and_round_trips(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    assert Settings().window_geometry == ""                    # no saved place yet
    p = tmp_path / "s.json"
    save_settings(Settings(window_geometry="deadbeef"), str(p))
    assert load_settings(str(p)).window_geometry == "deadbeef"  # survives round-trip


def test_window_geometry_absent_in_old_file_defaults_blank(tmp_path):
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"base_dir": "/x"}), encoding="utf-8")              # pre-feature settings.json
    assert load_settings(str(p)).window_geometry == ""


def test_handle_field_roundtrips(tmp_path):
    from nocturne.settings import Settings, load_settings, save_settings
    p = tmp_path / "s.json"
    s = Settings(handle="andreas")
    save_settings(s, str(p))
    assert load_settings(str(p)).handle == "andreas"


def test_handle_defaults_blank(tmp_path):
    from nocturne.settings import load_settings
    assert load_settings(str(tmp_path / "missing.json")).handle == ""


def test_recent_projects_and_last_project_dir_round_trip(tmp_path):
    from nocturne.settings import Settings, save_settings, load_settings
    p = tmp_path / "s.json"
    s = Settings(recent_projects=["/a/one", "/a/two"], last_project_dir="/a")
    save_settings(s, str(p))
    loaded = load_settings(str(p))
    assert loaded.recent_projects == ["/a/one", "/a/two"]
    assert loaded.last_project_dir == "/a"


def test_recent_projects_and_last_project_dir_default_blank():
    from nocturne.settings import Settings
    s = Settings()
    assert s.recent_projects == []
    assert s.last_project_dir == ""


def test_recent_projects_absent_in_old_file_defaults_blank(tmp_path):
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"base_dir": "/x"}), encoding="utf-8")  # pre-feature settings.json
    loaded = load_settings(str(p))
    assert loaded.recent_projects == []
    assert loaded.last_project_dir == ""


def test_add_recent_project_dedups_prepends_and_caps():
    from nocturne.settings import Settings, add_recent_project
    s = Settings()
    for i in range(10):
        add_recent_project(s, f"/proj/{i}")
    assert len(s.recent_projects) == 8
    # most-recent-first: last added is at front
    assert s.recent_projects == [
        "/proj/9", "/proj/8", "/proj/7", "/proj/6",
        "/proj/5", "/proj/4", "/proj/3", "/proj/2",
    ]

    # re-adding an existing path moves it to front without duplicating
    add_recent_project(s, "/proj/5")
    assert s.recent_projects[0] == "/proj/5"
    assert s.recent_projects.count("/proj/5") == 1
    assert len(s.recent_projects) == 8


def test_annotation_settings_default():
    from nocturne.settings import Settings
    s = Settings()
    assert s.annotation_layers == {
        "objects": True, "stars": True, "grid": False,
        "compass": True, "scale": True,
    }
    assert s.annotation_density == "balanced"


def test_annotation_settings_default_dict_is_not_a_shared_mutable():
    # field(default_factory=...) is required here -- a mutable dict default
    # would be shared across every Settings() instance.
    from nocturne.settings import Settings
    a, b = Settings(), Settings()
    a.annotation_layers["grid"] = True
    assert b.annotation_layers["grid"] is False


def test_annotation_settings_round_trip(tmp_path):
    # load_settings lists every field explicitly (no **data), so a field only
    # added to the dataclass would save via asdict but silently never load
    # back -- this test fails loudly if that trap is hit.
    from nocturne.settings import Settings, save_settings, load_settings
    p = tmp_path / "s.json"
    layers = {"objects": False, "stars": False, "grid": True,
              "compass": False, "scale": True, "by_type": True}
    save_settings(Settings(annotation_layers=layers, annotation_density="all"), str(p))
    loaded = load_settings(str(p))
    assert loaded.annotation_layers == layers
    assert loaded.annotation_density == "all"


def test_old_settings_with_colour_by_type_still_load(tmp_path):
    """Colour by type was removed 2026-10-15 (the two tiers replaced it). A
    settings.json written before then must still load, every real layer intact."""
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    layers = {"objects": False, "stars": True, "grid": True,
              "compass": True, "scale": False, "by_type": True}
    p.write_text(json.dumps({"annotation_layers": layers}), encoding="utf-8")
    loaded = load_settings(str(p))
    assert {k: v for k, v in loaded.annotation_layers.items() if k != "by_type"} == \
        {"objects": False, "stars": True, "grid": True, "compass": True, "scale": False}


def test_annotation_settings_absent_in_old_file_defaults(tmp_path):
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"base_dir": "/x"}), encoding="utf-8")  # pre-feature settings.json
    loaded = load_settings(str(p))
    assert loaded.annotation_layers == {
        "objects": True, "stars": True, "grid": False,
        "compass": True, "scale": True,
    }
    assert loaded.annotation_density == "balanced"


# --- tool auto-detection -------------------------------------------------
# Reached us as a real user's "setup is messy, especially configuring RC-Astro,
# GraXpert and ASTAP" (2026-08-20). The Browse buttons were also dead (b4314fa);
# this is the other half — the tools install to predictable places, so in the
# common case nobody should have to configure anything at all.

# The name detection reports GraXpert by: the .app BUNDLE on macOS/Linux-shaped
# layouts, the installer's .exe on Windows.
_GX_FOUND = "GraXpert.exe" if sys.platform == "win32" else "GraXpert.app"


def _fake_tools(tmp_path):
    """A macOS-shaped layout: two .app bundles and one bare CLI binary. On
    Windows, where a bundle cannot exist, the installers' .exe layout instead:
    detection itself is the same code on every OS."""
    if sys.platform == "win32":
        gx = fake_tool(tmp_path / "GraXpert" / "GraXpert.exe")
        astap = fake_tool(tmp_path / "astap" / "astap.exe")
        rc = fake_tool(tmp_path / "RC-Astro" / "CLI" / "rc-astro.exe")
        return {"graxpert_path": [str(gx)], "rcastro_path": [str(rc)],
                "astap_path": [str(astap)]}
    gx = tmp_path / "GraXpert.app" / "Contents" / "MacOS"
    gx.mkdir(parents=True, exist_ok=True)
    (gx / "GraXpert").write_text("#!/bin/sh\n", encoding="utf-8")
    (gx / "GraXpert").chmod(0o755)
    astap = tmp_path / "ASTAP.app" / "Contents" / "MacOS"
    astap.mkdir(parents=True, exist_ok=True)
    (astap / "ASTAP").write_text("#!/bin/sh\n", encoding="utf-8")
    (astap / "ASTAP").chmod(0o755)
    rc = tmp_path / "RC-Astro" / "CLI"
    rc.mkdir(parents=True, exist_ok=True)
    (rc / "rc-astro").write_text("#!/bin/sh\n", encoding="utf-8")
    (rc / "rc-astro").chmod(0o755)
    return {
        "graxpert_path": [str(tmp_path / "GraXpert.app")],
        "rcastro_path": [str(tmp_path / "RC-Astro" / "CLI" / "rc-astro")],
        "astap_path": [str(tmp_path / "ASTAP.app")],
    }


def test_detects_each_tool_at_its_default_location(tmp_path):
    from nocturne.settings import Settings, detect_tool_paths
    found = detect_tool_paths(Settings(), candidates=_fake_tools(tmp_path))
    assert set(found) == {"graxpert_path", "rcastro_path", "astap_path"}
    # a .app is offered as the BUNDLE; resolve_binary already handles the rest,
    # which is why no user ever needed Show Package Contents
    assert found["graxpert_path"].endswith(_GX_FOUND)


def test_detection_never_overwrites_a_configured_path(tmp_path):
    """The one thing auto-detection must not do is second-guess the user.

    Assert UNCHANGED: someone with a tool installed somewhere unusual has
    already paid the cost of finding it, and silently replacing their path with
    a default would be worse than never detecting anything.
    """
    from nocturne.settings import Settings, detect_tool_paths
    mine = "/somewhere/else/graxpert"
    found = detect_tool_paths(Settings(graxpert_path=mine),
                              candidates=_fake_tools(tmp_path))
    assert "graxpert_path" not in found
    assert Settings(graxpert_path=mine).graxpert_path == mine


def test_detects_nothing_when_nothing_is_installed(tmp_path):
    from nocturne.settings import Settings, detect_tool_paths
    absent = {k: [str(tmp_path / "nope")] for k in
              ("graxpert_path", "rcastro_path", "astap_path")}
    assert detect_tool_paths(Settings(), candidates=absent) == {}


def test_autoconfigure_writes_the_found_paths_to_disk(tmp_path):
    from nocturne.settings import Settings, autoconfigure_tools, load_settings, save_settings
    path = str(tmp_path / "settings.json")
    save_settings(Settings(), path)
    filled = autoconfigure_tools(path, candidates=_fake_tools(tmp_path))
    assert set(filled) == {"graxpert_path", "rcastro_path", "astap_path"}
    assert load_settings(path).graxpert_path.endswith(_GX_FOUND)


def test_autoconfigure_is_a_no_op_when_everything_is_already_set(tmp_path):
    from nocturne.settings import Settings, autoconfigure_tools, load_settings, save_settings
    path = str(tmp_path / "settings.json")
    save_settings(Settings(graxpert_path="/a", rcastro_path="/b", astap_path="/c"), path)
    assert autoconfigure_tools(path, candidates=_fake_tools(tmp_path)) == []
    assert load_settings(path).graxpert_path == "/a"


def test_startup_actually_calls_autoconfigure():
    """Pins the WIRING, not just the helper.

    The dead Browse buttons were a fully-written handler that nothing ever
    invoked, and the freeze_support bug was the same shape. A tested function
    nobody calls is exactly as useless. Reads the source rather than running
    main(), which would need a QApplication.
    """
    import ast, inspect
    from nocturne import __main__ as entry
    tree = ast.parse(inspect.getsource(entry))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "main")
    called = {n.func.id for n in ast.walk(fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "autoconfigure_tools" in called


def test_rescan_replaces_a_path_that_does_not_work(tmp_path):
    """The escape hatch for a user who has fumbled a path into the box.

    Startup detection only fills EMPTY settings, so a wrong path is sticky
    forever — nothing would ever correct it. An explicit rescan is allowed to
    replace a path that does not resolve to a real executable.
    """
    from nocturne.settings import Settings, detect_tool_paths
    broken = Settings(graxpert_path="/nope/not/here/graxpert")
    assert "graxpert_path" not in detect_tool_paths(broken, candidates=_fake_tools(tmp_path))
    found = detect_tool_paths(broken, candidates=_fake_tools(tmp_path), replace_invalid=True)
    assert found["graxpert_path"].endswith(_GX_FOUND)


def test_rescan_leaves_a_working_custom_path_alone(tmp_path):
    """Assert UNCHANGED. A rescan fixes what is broken; it does not tidy.

    Someone running a tool from a custom location has a WORKING path, and
    replacing it with the default install would break a deliberate setup while
    claiming to help.
    """
    from nocturne.settings import Settings, detect_tool_paths
    mine = fake_tool(tmp_path / "custom" / "graxpert")
    found = detect_tool_paths(Settings(graxpert_path=str(mine)),
                              candidates=_fake_tools(tmp_path), replace_invalid=True)
    assert "graxpert_path" not in found


# --- what counts as "installed" ------------------------------------------
# Andreas, 2026-08-20: he pointed the GraXpert box at a random markdown file.
# The toolbar showed "GraXpert ✓" and Rescan reported "Everything already set
# up". `*_valid` asked only os.path.isfile, and a .md file is a file.

def test_a_data_file_is_not_a_tool(tmp_path):
    """The exact fumble he made, on all three tools."""
    from nocturne.settings import Settings, astap_valid, graxpert_valid, rcastro_valid
    doc = tmp_path / "APPLICATION_AUDIT.md"
    doc.write_text("# not a program\n", encoding="utf-8")
    assert not graxpert_valid(Settings(graxpert_path=str(doc)))
    assert not rcastro_valid(Settings(rcastro_path=str(doc)))
    assert not astap_valid(Settings(astap_path=str(doc)))


def test_an_executable_is_a_tool(tmp_path):
    from nocturne.settings import Settings, graxpert_valid
    exe = fake_tool(tmp_path / "graxpert")
    assert graxpert_valid(Settings(graxpert_path=str(exe)))


def test_rescan_repairs_a_path_pointing_at_a_data_file(tmp_path):
    """Rescan could not fix his markdown path, because it believed it was fine."""
    from nocturne.settings import Settings, detect_tool_paths
    doc = tmp_path / "APPLICATION_AUDIT.md"
    doc.write_text("# not a program\n", encoding="utf-8")
    found = detect_tool_paths(Settings(graxpert_path=str(doc)),
                              candidates=_fake_tools(tmp_path), replace_invalid=True)
    assert found.get("graxpert_path", "").endswith(_GX_FOUND)


# --- the title plate ------------------------------------------------------

def test_a_user_who_had_tuned_the_old_caption_lands_on_data(tmp_path):
    """Their settings describe today's band. Dropping them onto the new default
    would silently change every export they make.

    The file is built by DELETING the plate_* keys rather than by round-tripping
    Settings: save_settings writes every field, so a saved new-build file names
    plate_preset outright and never reaches the migration at all. Only a file
    that predates these keys can exercise it."""
    import json
    from dataclasses import asdict
    from nocturne.settings import load_settings, Settings
    p = tmp_path / "settings.json"
    data = asdict(Settings(share_caption_colour="#ffcc00", share_band_opacity=0.8))
    for key in [k for k in data if k.startswith("plate_")]:
        del data[key]
    p.write_text(json.dumps(data), encoding="utf-8")
    s = load_settings(str(p))
    assert s.plate_preset == "Data"
    assert s.share_caption_colour == "#ffcc00"      # not thrown away


def test_a_fresh_install_gets_scrim(tmp_path):
    from nocturne.settings import load_settings
    assert load_settings(str(tmp_path / "none.json")).plate_preset == "Scrim"


def test_plate_settings_round_trip(tmp_path):
    """load_settings lists every field explicitly, so a field added to the
    dataclass alone would save via asdict and silently never load back. All
    three plate fields are named here for that reason — the nested list in
    particular, which nothing else exercises."""
    from nocturne.settings import load_settings, save_settings, Settings
    p = tmp_path / "s.json"
    mine = [{"name": "Mine", "family": "Jost"}]
    save_settings(Settings(plate_preset="Plate", plate_style={"family": "Jost"},
                           plate_user_presets=mine), str(p))
    s = load_settings(str(p))
    assert s.plate_preset == "Plate" and s.plate_style["family"] == "Jost"
    assert s.plate_user_presets == mine


def test_plate_defaults_are_not_shared_mutables():
    """field(default_factory=...) is required for both — a bare {} or [] default
    would be shared by every Settings() instance."""
    from nocturne.settings import Settings
    a, b = Settings(), Settings()
    a.plate_style["family"] = "Jost"
    a.plate_user_presets.append({"name": "Mine"})
    assert b.plate_style == {} and b.plate_user_presets == []


def test_a_settings_file_from_before_the_caption_existed_gets_scrim(tmp_path):
    """The other side of the migration, and the only one with teeth: all three
    tests above pass just as happily against `plate_preset = "Data"` written
    unconditionally. The caption keys arrived on 2026-08-01 (851fb1a); a file
    older than that records no opinion about a band, so it starts on the new
    default like a fresh install."""
    import json
    from nocturne.settings import load_settings
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"graxpert_path": "/x/graxpert", "help_expanded": False}), encoding="utf-8")
    assert load_settings(str(p)).plate_preset == "Scrim"


def test_a_chosen_preset_survives_the_migration(tmp_path):
    """Someone who moved off Data must not be dragged back to it every launch —
    their file still carries the caption keys forever."""
    from nocturne.settings import load_settings, save_settings, Settings
    p = tmp_path / "s.json"
    save_settings(Settings(plate_preset="Keyline"), str(p))
    assert load_settings(str(p)).plate_preset == "Keyline"


# --- tool discovery across platforms (added with the Linux port, 2026-09-18) ---

def test_the_candidate_list_is_the_one_for_this_platform():
    """A macOS .app cannot exist on Linux and vice versa, so shipping one list
    would mean every user reading their own settings past someone else's paths.
    """
    from nocturne.settings import (TOOL_CANDIDATES, _LINUX_CANDIDATES, _MAC_CANDIDATES,
                                   _WINDOWS_CANDIDATES)
    expected = {"darwin": _MAC_CANDIDATES, "win32": _WINDOWS_CANDIDATES}.get(
        sys.platform, _LINUX_CANDIDATES)
    assert TOOL_CANDIDATES is expected
    assert set(_MAC_CANDIDATES) == set(_LINUX_CANDIDATES) == set(_WINDOWS_CANDIDATES), \
        "every platform must cover the same tools"


def test_linux_finds_a_graxpert_unpacked_where_its_zip_puts_it(tmp_path, monkeypatch):
    """GraXpert for Linux ships as a PyInstaller directory bundle in a zip —
    there is no installer, so wherever it was unpacked IS the install. Andreas
    unpacked his to ~/Applications/GraXpert-linux, which the app now finds with
    nothing configured."""
    from nocturne.settings import Settings, detect_tool_paths
    binary = fake_tool(tmp_path / "Applications" / "GraXpert-linux" / "GraXpert")
    found = detect_tool_paths(Settings(), {"graxpert_path": [str(binary)]})
    assert found == {"graxpert_path": str(binary)}


@pytest.mark.skipif(sys.platform == "win32",
                    reason="AppImage is a Linux format; on Windows only PATHEXT extensions are tools")
def test_an_appimage_is_matched_by_pattern_newest_last(tmp_path):
    """AppImages carry their version in the filename, so a pattern is the only
    way to name one — and with two installed, the higher version must win."""
    from nocturne.settings import Settings, detect_tool_paths
    for name in ("GraXpert-3.0.2.AppImage", "GraXpert-3.1.0.AppImage"):
        f = tmp_path / name
        f.write_text("#!/bin/sh\n", encoding="utf-8")
        f.chmod(0o755)
    found = detect_tool_paths(Settings(), {"graxpert_path": [str(tmp_path / "GraXpert*.AppImage")]})
    assert found["graxpert_path"].endswith("GraXpert-3.1.0.AppImage")


def test_a_tool_merely_on_PATH_is_found_but_only_as_a_last_resort(tmp_path, monkeypatch):
    """How a distro package or a ~/.local/bin symlink arrives. Checked AFTER the
    explicit locations, so a real install still beats a wrapper of the same name.
    """
    import nocturne.settings as st
    real = fake_tool(tmp_path / "opt" / "astap" / "astap")
    on_path = fake_tool(tmp_path / "bin" / "astap")
    monkeypatch.setattr(st.shutil, "which", lambda name: str(on_path) if name == "astap" else None)

    # explicit location present -> it wins, because "which:" is listed after it
    found = st.detect_tool_paths(st.Settings(),
                                 {"astap_path": [str(real), "which:astap"]})
    assert found["astap_path"] == str(real)

    # explicit location absent -> PATH answers
    found = st.detect_tool_paths(st.Settings(),
                                 {"astap_path": [str(tmp_path / "nope"), "which:astap"]})
    assert found["astap_path"] == str(on_path)


def test_path_lookup_never_overrides_a_configured_tool(tmp_path, monkeypatch):
    """The whole safety model of detect_tool_paths: someone whose tool lives
    somewhere unusual has already paid the cost of finding it."""
    import nocturne.settings as st
    stray = fake_tool(tmp_path / "astap")
    monkeypatch.setattr(st.shutil, "which", lambda name: str(stray))
    configured = st.Settings(astap_path="/somewhere/of/my/own/astap")
    assert st.detect_tool_paths(configured, {"astap_path": ["which:astap"]}) == {}


def test_starnet_installer_locations_are_named_not_left_to_PATH():
    """StarNet2's own installers — the macOS .pkg and the Linux .deb — put the
    binary somewhere `which:` cannot reach from the shipped app.

    launchd hands a Finder-launched .app PATH=/usr/bin:/bin:/usr/sbin:/sbin, so
    /usr/local/bin is not on it. The .pkg is the install route the README calls
    "easiest", and it was the one Nocturne would have failed to detect — found
    from a terminal, invisible in the app, which is the worst shape of bug
    because it cannot be reproduced the obvious way.
    """
    from nocturne.settings import _LINUX_CANDIDATES, _MAC_CANDIDATES
    assert "/usr/local/bin/starnet2" in _MAC_CANDIDATES["starnet_path"]
    assert "/usr/bin/starnet2" in _LINUX_CANDIDATES["starnet_path"]
    for candidates in (_MAC_CANDIDATES, _LINUX_CANDIDATES):
        explicit = [c for c in candidates["starnet_path"] if not c.startswith("which:")]
        assert explicit, "PATH alone is not a discovery strategy for a GUI app"


def test_update_notified_version_round_trips(tmp_path):
    """Forgetting it would announce the same release again on every launch."""
    p = str(tmp_path / "s.json")
    save_settings(Settings(update_notified_version="v0.41.0"), p)
    assert load_settings(p).update_notified_version == "v0.41.0"


def test_frame_options_folded_defaults_folded_and_round_trips(tmp_path):
    """Folded for a new user (spec 2026-09-28 §6b). load_settings lists every
    field by hand; a field missing from that list is written and never read
    back (check_updates, 2026-09-17)."""
    assert Settings().frame_options_folded is True
    p = tmp_path / "s.json"
    save_settings(Settings(frame_options_folded=False), str(p))
    assert load_settings(str(p)).frame_options_folded is False


def test_frame_options_folded_absent_in_old_file_is_folded(tmp_path):
    import json
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"graxpert_path": "/x"}), encoding="utf-8")
    assert load_settings(str(p)).frame_options_folded is True


def test_the_calmer_stack_fields_round_trip_and_default_off(tmp_path):
    """stack_help_expanded and quality_chart_folded (spec 2026-09-28 §6a,
    §2.4): off for a new user and for a file written before they existed,
    and read back once saved — which fails if load_settings misses one."""
    import json
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"graxpert_path": "/x"}), encoding="utf-8")
    for field in ("stack_help_expanded", "quality_chart_folded"):
        assert getattr(Settings(), field) is False, field
        assert getattr(load_settings(str(old)), field) is False, field
        p = tmp_path / f"{field}.json"
        save_settings(Settings(**{field: True}), str(p))
        assert getattr(load_settings(str(p)), field) is True, field


def test_share_wordmark_round_trips_keeps_empty_and_defaults(tmp_path):
    import json
    p = tmp_path / "s.json"
    assert Settings().share_wordmark == "NOCTURNE"
    save_settings(Settings(share_wordmark="M. Smith Obs."), str(p))
    assert load_settings(str(p)).share_wordmark == "M. Smith Obs."
    # An explicit "" means "no wordmark" — it must not come back as the default.
    save_settings(Settings(share_wordmark=""), str(p))
    assert load_settings(str(p)).share_wordmark == ""
    p.write_text(json.dumps({"handle": "x"}), encoding="utf-8")
    assert load_settings(str(p)).share_wordmark == "NOCTURNE"


def test_settings_round_trip_signature_fields(tmp_path):
    p = tmp_path / "s.json"
    save_settings(Settings(signature_path="/x/sig.png", signature_place="tl",
                           signature_size=0.2, signature_opacity=0.5,
                           signature_details=True), str(p))
    s = load_settings(str(p))
    assert (s.signature_path, s.signature_place, s.signature_size,
            s.signature_opacity, s.signature_details) == (
        "/x/sig.png", "tl", 0.2, 0.5, True)
    d = Settings()
    assert (d.signature_path, d.signature_place, d.signature_size,
            d.signature_opacity, d.signature_details) == ("", "br", 0.12, 0.85, False)


def test_signature_settings_are_clamped_on_load(tmp_path):
    import json
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"signature_size": 5.0, "signature_opacity": 0.0,
                             "signature_place": "nowhere"}))
    s = load_settings(str(p))
    assert s.signature_size == 0.30
    assert s.signature_opacity == 0.20
    assert s.signature_place == "br"
    p.write_text(json.dumps({"signature_size": 0.0, "signature_opacity": 9}))
    s = load_settings(str(p))
    assert (s.signature_size, s.signature_opacity) == (0.04, 1.0)
