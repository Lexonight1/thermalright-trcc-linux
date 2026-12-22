"""Guard: the distro packaging file-lists must match ``[project.scripts]``.

The Linux release hardcodes the console-script binary names in two places — the
RPM ``%files`` list and the DEB ``postinst``/``prerm`` wrapper loops.  When the
entry points changed at the next→root cutover (``trcc-detect`` / ``trcc-test`` /
``trcc-next`` removed), ``release.yml`` was NOT updated, so the RPM build failed
with ``File not found: /usr/bin/trcc-detect`` — and it went unnoticed for two
releases (v9.7.0, v9.7.1) because the packaging job only runs on a TAG push,
never on regular CI.

This test runs in the normal suite (every push / PR), so the drift is caught the
moment someone touches ``[project.scripts]`` — not silently at the next release.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

# ``tomllib`` is 3.11+; this reads pyproject, which does not change with the
# Python running it, so 3.11 and 3.12 carry the gate and 3.10 skips cleanly
# instead of erroring at collection.
tomllib = pytest.importorskip("tomllib")

_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT = _ROOT / "pyproject.toml"
_RELEASE_YML = _ROOT / ".github" / "workflows" / "release.yml"

# Binaries the packaging installs directly from ``src/trcc/assets/`` (NOT wheel
# console scripts), so they legitimately appear in the file-lists without a
# matching ``[project.scripts]`` entry.  ``trcc-imc`` (MCHBAR timings) and
# ``trcc-dmi`` (DRAM slots) are the standalone privileged helpers (pkexec targets).
_ASSET_HELPERS = frozenset({"trcc-imc", "trcc-dmi", "trcc-ram-access",
                            "trcc-ram-access-off", "trcc-module-devices",
                            "trcc-module-devices-off"})


def _declared_scripts() -> set[str]:
    """Console-script names the wheel actually produces."""
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    project = data.get("project", {})
    return set(project.get("scripts", {})) | set(project.get("gui-scripts", {}))


def _packaged_binaries() -> set[str]:
    """``trcc*`` binary names hardcoded in the packaging specs:
    release.yml's RPM ``%files`` (``/usr/bin/<name>``) + DEB wrapper loops
    (``for cmd in <names>; do``).  The Arch build installs the wheel directly
    (globs ``trcc*``), so it has no hardcoded list to drift."""
    text = _RELEASE_YML.read_text(encoding="utf-8")
    names = set(re.findall(r"/usr/bin/(trcc[A-Za-z0-9_-]*)", text))
    for group in re.findall(r"for cmd in ([A-Za-z0-9 _-]+?);\s*do", text):
        names |= {tok for tok in group.split() if tok.startswith("trcc")}
    return names


def test_release_packaging_matches_entry_points() -> None:
    scripts = _declared_scripts()
    packaged = _packaged_binaries()
    assert scripts, "no [project.scripts] found in pyproject.toml"
    assert packaged, "no /usr/bin/trcc* binaries found in release.yml"

    stale = packaged - scripts - _ASSET_HELPERS
    assert not stale, (
        "release.yml packages binaries with no matching [project.scripts] "
        f"entry — the RPM/DEB build will fail with 'File not found': {sorted(stale)}"
    )
    missing = scripts - packaged
    assert not missing, (
        f"[project.scripts] entries not packaged in release.yml: {sorted(missing)}"
    )


def test_release_docker_comments_have_no_quote_breakers() -> None:
    """Shell comments inside the single-quoted ``docker ... bash -c '...'`` blocks
    must not contain apostrophes or backticks.

    An apostrophe (e.g. ``isn't``) prematurely CLOSES the single-quoted block, so
    the host shell then runs the next word as a command — the second latent bug
    the entry-point fix uncovered (``line 28: on: command not found``, DEB build
    exit 127).  A backtick becomes command substitution once the quote is broken.
    These blocks are apostrophe-free by construction, so any in a deeply-indented
    shell comment is a release-time break — caught here on every push.
    """
    text = _RELEASE_YML.read_text(encoding="utf-8")
    offenders = [
        (i, line.strip())
        for i, line in enumerate(text.splitlines(), 1)
        if re.match(r"\s{8,}#", line) and ("'" in line or "`" in line)
    ]
    assert not offenders, (
        "apostrophe/backtick in a shell comment inside a single-quoted docker "
        f"block — breaks quoting at release time: {offenders}"
    )


# ── Arch runtime dependencies ─────────────────────────────────────────

# The name mapping and the "Arch has no package for these" list live in
# dev/tools/check_program_deps.py, which is the tool that VERIFIES them against
# live distro repos.  Imported rather than copied: a second copy would drift
# from the one being checked, and then neither is trustworthy.
#
# ARCH_UNAVAILABLE is only sounddevice now, which the Arch package bundles.
# uvicorn left it on 2026-10-09: Arch ships it as ``uvicorn`` (the
# python-uvicorn name it was checked under does not exist), and the bundled
# --no-deps copy came without h11, so `trcc api` could not start.
_DEV_TOOLS_DIR = _ROOT / "dev" / "tools"
if str(_DEV_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_DEV_TOOLS_DIR))

def _fam(manager: str):
    """The LinuxFamily row for *manager* — families are records, not classes."""
    from trcc.adapters.system.linux import _FAMILIES

    return next(f for f in _FAMILIES if f.manager == manager)


from check_program_deps import (  # noqa: E402
    _PKG_NAMES,
    DELIBERATELY_OPTIONAL,
)
from check_program_deps import (  # noqa: E402
    ARCH_UNAVAILABLE as _ARCH_UNAVAILABLE,
)
from check_program_deps import (  # noqa: E402
    arch_declared_depends as _arch_depends,
)
from check_program_deps import (  # noqa: E402
    pyproject_runtime_deps as _pyproject_linux_runtime_deps,
)

_ARCH_PKG = {name: pkgs[0] for name, pkgs in _PKG_NAMES.items()}


def test_arch_package_declares_every_hard_runtime_dep() -> None:
    """pacman does not read pyproject.toml.

    `nvidia-ml-py` was made a hard dependency to fix "no NVIDIA GPU sensors"
    (#207, #161), but the Arch spec listed it as an `optdepend` — so on
    Arch/CachyOS it was simply never installed, the reader stayed missing, and
    the fix never reached the reporter who asked for it.  Every hard runtime
    dep must be declared for the distro too, or it does not ship.
    """
    declared = _arch_depends()
    missing: list[str] = []
    for name in _pyproject_linux_runtime_deps():
        arch = _ARCH_PKG.get(name)
        assert arch is not None, (
            f"{name!r} is a hard dependency but has no Arch package mapping — "
            f"add it to _ARCH_PKG (and to the release.yml depends) or record "
            f"why Arch cannot have it"
        )
        if arch in _ARCH_UNAVAILABLE or name in DELIBERATELY_OPTIONAL:
            continue   # no package, or optional ON PURPOSE with a recorded reason
        if arch not in declared:
            missing.append(f"{name} -> {arch}")
    assert not missing, (
        "Arch package under-declares hard runtime dependencies "
        f"(pacman will not install them): {missing}"
    )


def test_arch_unavailable_list_has_no_stale_entries() -> None:
    """The exception list must not outlive its reason.

    If a package lands in Arch's repos and gets a `depend =` line, its excuse
    here is stale and should be deleted — otherwise the list quietly grows into
    a place where real gaps hide.
    """
    declared = _arch_depends()
    stale = _ARCH_UNAVAILABLE & declared
    assert not stale, (
        f"{stale} are declared as Arch depends but still listed as unavailable "
        f"— remove them from _ARCH_UNAVAILABLE"
    )


# ── the NVIDIA reader: TWO constraints, both true ─────────────────────

def test_neither_hid_binding_is_ever_a_hard_arch_dep() -> None:
    """Naming one FORCES THE OTHER OFF, and a Steam Deck needs the other.

    ``python-hidapi`` and ``python-hid`` ship the same ``hid`` module from two
    different projects, so pacman treats them as conflicting.  Declaring either
    as a depend therefore means "remove the one you have".  SteamOS ships
    ``python-hid`` because ``jupiter-hw-support`` requires it, so
    ``pacman -U trcc-linux`` could not resolve at all and the reporter could
    not install by any route (#293).

    We genuinely do not care which one is present: ``_HidBinding.detect()``
    iterates ``(_CythonHidBinding, _ApmortonHidBinding)`` and uses whichever
    imports, and ``open_errors()`` resolves apmorton's ``HIDException`` by name
    because it is not an ``OSError``.  Our own .deb has shipped the apmorton
    binding for releases, so the alternative is not theoretical.

    This is the nvidia trap in a second costume — an optdepend with no recorded
    reason reads as an oversight and gets "fixed" into a hard depend.  The
    reason is in ``DELIBERATELY_OPTIONAL``; this keeps it from being undone.
    """
    import sys as _sys
    _dev_tools = _ROOT / "dev" / "tools"
    if str(_dev_tools) not in _sys.path:
        _sys.path.insert(0, str(_dev_tools))
    from check_program_deps import arch_declared_depends

    declared = arch_declared_depends()
    for pkg in ("python-hidapi", "python-hid"):
        assert pkg not in declared, (
            f"Arch hard-depends on {pkg} — it conflicts with the other `hid` "
            f"provider, so this uninstalls a package the user's system may "
            f"require (#293, a Steam Deck). Keep BOTH as optdepends; "
            f"_HidBinding.detect() already probes for whichever is installed."
        )


def test_nvidia_reader_is_never_a_hard_dep() -> None:
    """It must stay OPTIONAL — a hard dep inflicts NVIDIA drivers on AMD boxes.

    #216 (em73es): the Arch package hard-depended on python-nvidia-ml-py, which
    depends on `nvidia-utils` — ~938 MB of driver + EGL stack on an AMD-only
    system. It was made an optdepend on 2026-07-09 to fix exactly that.

    On 2026-07-15 I reverted it to a hard depend "to fix #207" without asking
    why it was optional, shipped it in v9.9.0, and a user reported the 938 MB
    within hours. I then wrote a test asserting the HARD dep — encoding my own
    regression as a guard, so the next person fixing #216 would hit my test
    telling them they were wrong.

    Debian is the same trap: python3-pynvml pulls libnvidia-ml1 and lives in
    *contrib*, so a hard Depends also breaks installs where contrib is off.

    The reader is optional. Making it available is the USER's choice; making
    that choice OBVIOUS is ours — see the paired test below. Neither half can
    be "fixed" by breaking the other.
    """
    import sys as _sys
    _dev_tools = _ROOT / "dev" / "tools"
    if str(_dev_tools) not in _sys.path:
        _sys.path.insert(0, str(_dev_tools))
    from check_program_deps import arch_declared_depends, deb_declared_depends

    assert "python-nvidia-ml-py" not in arch_declared_depends(), (
        "Arch hard-depends on python-nvidia-ml-py — that drags nvidia-utils "
        "(~938 MB) onto every AMD/Intel system (#216). Keep it an optdepend "
        "and tell the user instead (software_install_hint)."
    )
    assert "python3-pynvml" not in deb_declared_depends(), (
        "the deb hard-depends on python3-pynvml — it pulls libnvidia-ml1 and "
        "is in contrib, so this inflicts NVIDIA libs on AMD users and breaks "
        "installs without contrib enabled. Keep it a Recommends."
    )


def test_nvidia_reader_advice_names_a_package_that_exists() -> None:
    """#207: an NVIDIA user must be told the RIGHT command for their distro.

    The reader being optional is only acceptable if the app says how to get
    it. One name for all of Linux is a lie — Arch's package is
    python-nvidia-ml-py, Debian/Ubuntu's is python3-pynvml. Advising the wrong
    one sends the user to a command that fails, which is #207 with extra steps.
    """
    from trcc.adapters.system.linux import (
        LinuxOS,
    )

    # Asserted through the shipping path, not a table: the per-manager names
    # moved onto the family classes on 2026-08-19.
    assert "python-nvidia-ml-py" in LinuxOS(_fam("pacman")).software_install_hint("pynvml"), (
        "Arch's package is python-nvidia-ml-py; python3-pynvml does not exist "
        "there and pacman will fail"
    )
    assert "python3-pynvml" in LinuxOS(_fam("apt")).software_install_hint("pynvml")
    assert "python3-pynvml" in LinuxOS(_fam("dnf")).software_install_hint("pynvml")
    # A family with no CONFIRMED name must not borrow Debian's — that is #207
    # in the other direction.  Alpine gets the pip fallback instead.
    assert "python3-pynvml" not in LinuxOS(_fam("apk")).software_install_hint("pynvml")


def test_python_multipart_floor_is_at_or_above_the_import_rename() -> None:
    """FastAPI probes the POST-rename import name first, so the floor must clear it.

    ``python-multipart`` renamed its module ``multipart`` -> ``python_multipart``
    in 0.0.13.  FastAPI >= 0.113 tries ``import python_multipart`` and only then
    falls back to ``multipart.multipart`` — an import name an unrelated PyPI
    project also claims.  Our floor was ``>=0.0.6``, which let a resolver
    produce a tree where that fallback is the only path, and FastAPI then
    refuses EVERY form route at import: the whole API surface, at startup, with
    a message about installing a package that is already installed.

    Reported from the field on 2026-09-21 by a contributor whose distro package
    shipped the pre-rename module; their entire API test suite could not be
    collected and they could only describe it as an environment difference.

    The gate is the RENAME (0.0.13), not the pin.  We pin 0.0.18 to match
    FastAPI's own ``standard`` extra, and that may move; what must never move
    back is the guarantee that the name FastAPI looks for exists.
    """
    rename = (0, 0, 13)

    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    spec = next(
        (d for d in data["project"]["dependencies"]
         if d.split("[")[0].split(">")[0].split("=")[0].strip()
         == "python-multipart"),
        None,
    )
    assert spec is not None, "python-multipart is no longer a declared dependency"

    match = re.search(r">=\s*(\d+)\.(\d+)\.(\d+)", spec)
    assert match is not None, (
        f"python-multipart must declare a >= floor, got {spec!r}"
    )
    floor = tuple(int(g) for g in match.groups())
    assert floor >= rename, (
        f"python-multipart floor {'.'.join(map(str, floor))} predates the "
        f"{'.'.join(map(str, rename))} import rename, so pip may install a "
        f"version whose module is named 'multipart' — FastAPI then refuses "
        f"every form route at import"
    )


# ── Every hard dependency, declared by every hand-written package ───────


def test_every_hard_dependency_is_declared_by_every_package() -> None:
    """No package may install without a dependency the app needs.

    ``python-multipart`` sat at NO for the rpm and the deb in the checker's
    matrix, and the Arch package named ``python-multipart`` -- which on Arch
    is defnull's ``multipart``, a different library FastAPI rejects.  Reproduced
    2026-09-29 in clean Fedora 43 and Arch containers: ``trcc api`` could not
    start.  The matrix is fully OFFLINE, yet the whole tool was exempted from
    the suite as "online", so nothing failed.

    A cell may be ``yes``, ``vendor`` or ``optional`` (each on record, with its
    reason, in ``dev/tools/check_program_deps.py``); ``NO`` fails.
    MUTATION CHECK: drop the rpm's ``python3-python-multipart``, or give Arch
    back ``python-multipart`` → this fails.
    """
    from check_program_deps import matrix_rows

    rows = matrix_rows()
    assert {"python-multipart", "fastapi"} <= {r[0] for r in rows}  # sees them

    missing = [(dep, target) for dep, *cells in rows
               for target, cell in zip(("arch", "deb", "rpm"), cells, strict=True)
               if cell == "NO"]

    assert missing == []


def test_the_nix_flake_carries_every_linux_dependency() -> None:
    """flake.nix lists its Python dependencies by hand -- the version is
    derived from pyproject.toml (PR #209), the dependency list is not, and
    nothing checked it.  A dependency added to pyproject without the flake
    leaves NixOS installs failing at import."""
    linux = {name.lower().replace("_", "-") for name in _pyproject_linux_runtime_deps()}
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    block = flake.split("dependencies = with python.pkgs; [", 1)[1].split("];", 1)[0]
    listed = {line.split("#", 1)[0].strip() for line in block.splitlines()} - {""}

    assert linux - listed == set(), f"missing from flake.nix: {sorted(linux - listed)}"


def test_the_nix_flake_hands_trcc_its_library_paths() -> None:
    """find_library answers None on NixOS (no ldconfig, gcc or ld -- measured
    in nixos/nix containers, LD_LIBRARY_PATH or not), so the flake rewrites
    ``core.shared_libraries.PACKAGED`` to store paths: turbojpeg (#336), portaudio
    (the doctor said "no PortAudio library" on a build whose sounddevice
    played, 2026-12-21) and projectM-4 for the Audio Visualizer add-on, whose
    files no build step can reach.  The line it replaces must exist word for
    word, or NixOS builds fail -- caught here, not there.  Each key is the
    name the loader asks for, so a renamed key fails here too."""
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    source = (_ROOT / "src/trcc/core/shared_libraries.py").read_text(encoding="utf-8")
    step = flake.split("substituteInPlace src/trcc/core/shared_libraries.py", 1)[1]
    replaced, written = (part.split("'", 1)[0] for part in step.split("'", 4)[1:4:2])

    assert replaced == "PACKAGED: dict[str, str] = {}"
    assert f"\n{replaced}\n" in source
    assert written == (
        'PACKAGED: dict[str, str] = {'
        '"turbojpeg": "${pkgs.lib.getLib pkgs.libjpeg_turbo}/lib/libturbojpeg.so.0", '
        '"portaudio": "${pkgs.lib.getLib pkgs.portaudio}/lib/libportaudio.so.2", '
        '"projectM-4": "${pkgs.lib.getLib pkgs.libprojectm}/lib/libprojectM-4.so.4"}')
    asked = {
        "turbojpeg": "src/trcc/adapters/render/turbojpeg.py",
        "portaudio": "src/trcc/adapters/diagnostics/health.py",
        "projectM-4": "src/trcc/modules/visualizer/adapters/projectm.py",
    }
    for name, path in asked.items():
        assert f'"{name}"' in (_ROOT / path).read_text(encoding="utf-8"), (name, path)


def test_the_nix_flake_carries_what_hears_suspend_and_resume() -> None:
    """dbus-python and PyGObject are not pyproject dependencies -- other
    installs borrow the system's copies -- so the dependency test above cannot
    see them.  A Nix closure holds only what is listed: without them the
    doctor's power-events line warned and panels were not restored after
    sleep (measured 2026-12-21)."""
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    block = flake.split("dependencies = with python.pkgs; [", 1)[1].split("];", 1)[0]
    listed = {line.split("#", 1)[0].strip() for line in block.splitlines()} - {""}

    assert {"dbus-python", "pygobject3"} - listed == set()


def test_the_nix_wrapper_gives_child_pythons_its_libraries() -> None:
    """A Nix-wrapped script's libraries come from a line patched into the
    script, so ``sys.executable -m trcc daemon`` answered "No module named
    trcc" and the doctor's REST API check "No module named 'pydantic'"
    (measured 2026-12-21).  The wrapper exports them as PYTHONPATH -- TRCC's
    own site-packages and every dependency's."""
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    args = flake.split("makeWrapperArgs = [", 1)[1].split("];", 1)[0]

    assert ('"--prefix" "PYTHONPATH" ":"\n            '
            '"${placeholder "out"}/${python.sitePackages}:'
            '${python.pkgs.makePythonPath dependencies}"') in args
    assert "buildPythonApplication rec {" in flake      # `dependencies` above


def test_the_nix_flake_names_the_launcher_for_login_entries() -> None:
    """A login entry or a systemd unit starts TRCC with no wrapper around it,
    where ``<python> -m trcc`` cannot import trcc on Nix; the flake rewrites
    ``_autostart.LAUNCHER`` to the package's own ``bin/trcc``.  The line must
    exist word for word, or NixOS builds fail."""
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    source = (_ROOT / "src/trcc/adapters/system/_autostart.py").read_text(encoding="utf-8")
    step = flake.split("substituteInPlace src/trcc/adapters/system/_autostart.py", 1)[1]
    replaced = step.split("--replace-fail '", 1)[1].split("'", 1)[0]

    assert replaced == "LAUNCHER: str | None = None"
    assert f"\n{replaced}\n" in source
    assert 'LAUNCHER: str | None = "${placeholder "out"}/bin/trcc"' in step.split("\n\n", 1)[0]


def test_the_nixos_module_declares_the_unit_trcc_setup_writes() -> None:
    """NixOS cannot run ``trcc setup``, so the flake's module declares the
    App's user service.  It is a second copy of ``_SERVICE_TEMPLATE``: every
    line the app's unit has, the module must set to the same value, or the
    two drift.  ``ExecStart`` is each install's own launcher.  Measured
    2026-12-21: the module's evaluated ``trccd.service`` matched line for line.
    MUTATION CHECK: change RestartSec in either -> fails."""
    from trcc.adapters.system._autostart import SystemdUserService

    unit = dict(line.split("=", 1) for line in
                SystemdUserService().render().splitlines() if "=" in line)
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    block = flake.split("systemd.user.services.trccd = {", 1)[1].split("\n          })", 1)[0]
    declared = {key.strip(): value.strip().strip('[]"; ').strip('"')
                for key, value in (line.split("=", 1) for line in block.splitlines()
                                   if "=" in line and not line.rstrip().endswith("{"))}

    assert unit.pop("ExecStart").endswith(" daemon")
    assert declared.pop("ExecStart") == "/run/current-system/sw/bin/trcc daemon"
    assert unit == {
        "Description": declared["description"],
        "Documentation": declared["documentation"],
        "Type": declared["Type"],
        "Restart": declared["Restart"],
        "RestartSec": declared["RestartSec"],
        "RestartPreventExitStatus": declared["RestartPreventExitStatus"],
        "Environment": "QT_QPA_PLATFORM=" + declared["environment.QT_QPA_PLATFORM"],
        "WantedBy": declared["wantedBy"],
    }


def test_the_nix_wrapper_carries_wayland_screen_capture() -> None:
    """PipeWire capture imports Gst, GstApp and GstVideo through PyGObject and
    needs the ``pipewiresrc`` plugin: bindings (gst-python), typelib folders
    and plugin folders, all three named or the import fails on Nix.
    Measured 2026-12-21 in a nixos/nix container: PIPEWIRE_AVAILABLE True and
    every pipeline element found."""
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    block = flake.split("dependencies = with python.pkgs; [", 1)[1].split("];", 1)[0]
    listed = {line.split("#", 1)[0].strip() for line in block.splitlines()}
    libraries = flake.split("captureLibraries = [", 1)[1].split("];", 1)[0].split()
    args = flake.split("makeWrapperArgs = [", 1)[1].split("];", 1)[0]

    assert "gst-python" in listed
    assert libraries == ["pkgs.gst_all_1.gstreamer", "pkgs.gst_all_1.gst-plugins-base",
                         "pkgs.pipewire"]
    assert ('"--prefix" "GI_TYPELIB_PATH" ":"\n            "${pkgs.lib.makeSearchPathOutput '
            '"out" "lib/girepository-1.0" captureLibraries}"') in args
    assert ('"--prefix" "GST_PLUGIN_SYSTEM_PATH_1_0" ":"\n            "${pkgs.lib.'
            'makeSearchPathOutput "out" "lib/gstreamer-1.0" captureLibraries}"') in args


# ── Packages that install, measured in containers (2026-10-09, v9.10.8) ──

def _step(name: str) -> str:
    """The body of one release.yml package-build step."""
    text = _RELEASE_YML.read_text(encoding="utf-8")
    start = text.index(f"- name: {name}")
    end = text.index("\n      - name:", start + 1)
    return text[start:end]


def test_the_arch_package_brings_what_trcc_api_imports() -> None:
    """Bundling uvicorn with ``--no-deps`` shipped it without h11 or
    websockets: in a clean archlinux container ``trcc api`` died with
    ``No module named 'h11'``, and the WebSocket routes 404'd.  Arch ships
    uvicorn itself (``uvicorn``, depends python-h11); a bundled copy also
    collided with it.
    MUTATION CHECK: bundle uvicorn again, or drop either depend -> fails."""
    arch = _step("Build Arch package")
    bundled = re.search(r"pip install [^\n]*--no-deps ([^\n]+)", arch)

    assert bundled is not None and "uvicorn" not in bundled.group(1)
    assert {"uvicorn", "python-websockets"} <= _arch_depends()


def test_the_rpm_installs_where_fedora_has_no_sounddevice() -> None:
    """Fedora 43 has no python3-sounddevice; the RPM required it twice --
    by hand and through rpm's generated ``python3.14dist(sounddevice)`` --
    so ``dnf install`` failed.  It only drives the audio visualizer.
    MUTATION CHECK: require it again, or drop the generated-dep filter."""
    rpm = _step("Build RPM (Fedora)")

    assert not re.search(r"Requires:\s+python3-sounddevice", rpm)
    assert re.search(r"Recommends:\s+python3-sounddevice", rpm)
    assert re.search(r"__requires_exclude\s+\^python3[^\n]*dist[^\n]*sounddevice", rpm)


def test_the_deb_does_not_bundle_what_ubuntu_ships() -> None:
    """The deb copied sounddevice into dist-packages; on Ubuntu 26.04 with
    python3-sounddevice installed, dpkg refused: "trying to overwrite
    '/usr/lib/python3/dist-packages/_sounddevice.py'" (rc 100).
    MUTATION CHECK: bundle it again -> fails."""
    deb = _step("Build DEB (Ubuntu/Debian)")

    assert not re.search(r"pip install [^\n]*sounddevice", deb)
    assert re.search(r"Recommends:[^\n]*python3-sounddevice", deb)


def test_the_deb_brings_what_the_websocket_routes_import() -> None:
    """uvicorn's WebSocket support is the ``websockets`` library, which
    ``python3-uvicorn`` does not pull in: in clean Debian 13 and Ubuntu 26.04
    containers ``import websockets`` failed, so /events and the live preview
    stream were dead on every deb install (measured 2026-10-09).
    MUTATION CHECK: drop python3-websockets from Depends -> fails."""
    deb = _step("Build DEB (Ubuntu/Debian)")
    depends = re.search(r"^\s*Depends: (python3[^\n]+)", deb, re.M)

    assert depends is not None
    assert "python3-websockets" in depends.group(1)


def test_the_legacy_deb_brings_the_library_its_qt_wheel_links() -> None:
    """The legacy deb pip-installs PySide6 into a venv, and that wheel links
    libEGL.so.1, which no Depends brought: on a minimal Ubuntu 24.04 ``import
    PySide6.QtWidgets`` failed, so the renderer -- and with it the App --
    could not start (measured 2026-10-09 by the release's install test).
    MUTATION CHECK: drop libegl1 -> fails."""
    legacy = _step("Build DEB legacy")
    depends = re.search(r"^\s*Depends: (python3[^\n]+)", legacy, re.M)

    assert depends is not None
    assert "libegl1" in depends.group(1)


#: Files under ``src/trcc/assets/`` that are deliberately NOT in the wheel --
#: each a build input nothing reads at runtime.  The Windows build takes the
#: icon from the source tree (windows.yml), never from an installed package.
_NOT_IN_THE_WHEEL = {
    "icons/app.ico": "the Windows exe's icon, used by PyInstaller at build time",
}


def _wheel_pattern_variants(pattern: str) -> set[str]:
    """*pattern* as ``fnmatch`` patterns: each ``**/`` either matches no
    folders or some -- gitignore's rule, which hatch's ``artifacts`` follow."""
    variants = {pattern}
    while any("**/" in v for v in variants):
        variants = {w for v in variants
                    for w in ((v.replace("**/", "", 1), v.replace("**/", "*/", 1))
                              if "**/" in v else (v,))}
    return variants


def test_every_runtime_asset_is_in_the_wheel() -> None:
    """The wheel takes assets by an explicit list of patterns, so a new kind of
    file -- the visuals' ``.glsl`` shaders were the first -- is left out
    silently, and the deb, rpm and pip installs start without it.  Every file
    under ``src/trcc/assets/`` must match a pattern or be named above.

    MUTATION CHECK: drop the ``*.glsl`` pattern and the shaders are named.
    """
    import fnmatch

    wheel = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    patterns = {v for p in wheel["tool"]["hatch"]["build"]["targets"]["wheel"]["artifacts"]
                for v in _wheel_pattern_variants(p)}
    assets = _ROOT / "src" / "trcc" / "assets"
    left_out = sorted(
        rel for f in assets.rglob("*")
        if f.is_file() and "__pycache__" not in f.parts
        and (rel := f.relative_to(assets).as_posix()) not in _NOT_IN_THE_WHEEL
        and not any(fnmatch.fnmatchcase(f.relative_to(_ROOT).as_posix(), v)
                    for v in patterns))
    assert left_out == []



def test_every_package_installs_ffmpeg() -> None:
    """Every video theme, cloud video and the trimmer run ffmpeg, and it was
    only ever suggested: a deb/rpm ``Recommends`` (skipped by
    ``--no-install-recommends``) and an Arch ``optdepend`` (never installed
    unless asked).  The rpm's was a package stock Fedora does not have, so
    dnf skipped it there every time -- by PATH, ``/usr/bin/ffmpeg`` is
    Fedora's own ffmpeg-free (2026-11-05).  Windows, macOS and Nix ship it.

    MUTATION CHECK: put any one back as a suggestion -> fails naming it."""
    deb_depends = {
        name: re.search(r"^\s*Depends:([^\n]*)", _step(name), re.M)
        for name in ("Build DEB (Ubuntu/Debian)",
                     "Build DEB legacy (Ubuntu 22.04 / 24.04, Debian 12)")}
    rpm = _step("Build RPM (Fedora)")

    assert {name: bool(m and re.search(r"(^|[ ,])ffmpeg(,|$)", m.group(1).strip()))
            for name, m in deb_depends.items()} == dict.fromkeys(deb_depends, True)
    assert re.search(r"^\s*Requires:\s+/usr/bin/ffmpeg\s*$", rpm, re.M)
    assert "ffmpeg" in _arch_depends()


def test_the_arch_package_takes_over_from_the_aur_renames() -> None:
    """The AUR's ``thermalright-trcc`` / ``-git`` are our PKGBUILD under
    another name, owning the same /usr/bin/trcc: without these lines a
    ``pacman -U`` of ours stops on conflicting files (#337).  With them pacman
    offers to remove theirs -- measured with real pacman in an archlinux
    container, 2026-11-10 -- and a dependency on their name stays satisfied.
    MUTATION CHECK: drop a ``conflict =`` line and this fails."""
    text = _RELEASE_YML.read_text()
    start = text.index('cat > "$PKG/.PKGINFO" << INFO')
    block = text[start:text.index("          INFO", start)]
    assert set(re.findall(r"^\s*conflict = (\S+)", block, re.M)) == {
        "thermalright-trcc", "thermalright-trcc-git"}
    assert re.findall(r"^\s*provides = (\S+)", block, re.M) == [
        "thermalright-trcc=${VER}"]


def test_every_linux_package_brings_libturbojpeg() -> None:
    """JPEG panel frames keep full colour (4:4:4) only through libturbojpeg
    (adapters/render/turbojpeg.py, #336); without it they fall back to Qt's
    writer, 4:2:0 below quality 91.  Names measured 2026-11-11: Ubuntu 22.04 and
    24.04 have only libturbojpeg; Ubuntu 26.04 (CI's ubuntu-latest) and Debian 13
    only libturbojpeg0; Fedora turbojpeg;
    Arch ships it inside libjpeg-turbo.  MUTATION CHECK: drop it from one
    package and this fails."""
    text = _RELEASE_YML.read_text()
    debs = re.findall(r"^\s*Depends: python3 \(>= 3\.9\).*$", text, re.M)
    assert len(debs) == 2 and all(
        line.rstrip().endswith("libturbojpeg0 | libturbojpeg") for line in debs), debs
    assert re.search(r"^\s*Requires:\s+turbojpeg$", text, re.M)
    assert "libjpeg-turbo" in _arch_depends()


@pytest.mark.parametrize("workflow", ["windows.yml", "macos.yml"])
def test_the_installers_ship_libturbojpeg_and_prove_it_loads(workflow: str) -> None:
    """The Windows and macOS installers carry libturbojpeg in PyInstaller's
    bundle folder, where turbojpeg._library() looks, with its licence --
    and each build fails unless the FROZEN app's doctor says 4:4:4, so a
    copy that is shipped but never loaded cannot pass.  Both downloads are
    pinned by SHA-256 (macOS since it stopped taking Homebrew's copy, which
    passes the path in as $TURBOJPEG_DYLIB -- hence the case-blind match).
    MUTATION CHECK: drop the --add-binary, the smoke or the hash and this
    fails."""
    text = (_ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")

    assert re.search(r'--add-binary "[^"]*turbojpeg[^"]*[:;]\."', text, re.I), \
        "no --add-binary for libturbojpeg into the bundle folder"
    assert "LICENSE.md" in text and "licenses/libjpeg-turbo" in text
    assert "system doctor" in text
    assert "keep full colour \\(4:4:4\\)" in text
    if workflow == "windows.yml":
        assert "1F05BC3ED1585E6B12A8B0C24C8C5F07B1F6D90D01B4B709B331BEDC9D6E5838" in text
        assert "libjpeg-turbo 3.2.1 hash mismatch" in text
    else:
        assert re.search(r"libjpeg-turbo-3\.2\.1\.dmg ljt\.dmg \\\n\s+"
                         r"10cf9233f771089166da8f0d6cd014294ebae93e1212ef033fbc548dc622ce74",
                         text), "the macOS libjpeg-turbo download is not pinned"
