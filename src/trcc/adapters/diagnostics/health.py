"""Health checks — quick probes that surface common reporter issues.

Each check returns a ``HealthCheckResult`` so callers (Doctor command,
GUI about panel, GitHub-issue debug bundle) can render them uniformly.
Checks are intentionally cheap (no subprocess that takes >1s); deeper
diagnostics live in legacy's interactive ``device_debug`` flows which
next/ doesn't port — those are GUI features, not CLI-on-headless ones.

Severity ladder:
  * ``OK`` — everything in scope works.
  * ``WARN`` — works on this machine but reporter should know.
  * ``FAIL`` — feature won't work until this is fixed.

Adding a check: define a function returning ``HealthCheckResult`` and add
it to the list in ``run_health_checks``.  The doctor + report bundlers both
go through that function, so registration = inclusion.
"""
from __future__ import annotations

import ctypes
import importlib
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ...core import shared_libraries, toolchain
from ...core.diagnostics import HealthCheckResult, HealthReport, Severity
from ...core.models import OUR_PACKAGE, SUBPROCESS_NO_WINDOW, ModuleInfo
from ...core.ports import Paths, Platform
from ..sensors._pawnio_cpu import PawnioCpu
from ..sensors.nvml import NVML_RELOAD_HINT, GpuStateFn, nvml_init_state
from ..system._base import RELEASES_URL, package_owner
from .install import collect_install_info

log = logging.getLogger(__name__)

# DTOs moved to ``core.diagnostics`` (pure data the Diagnostics port speaks);
# re-exported here so existing ``from ...health import HealthReport`` keeps working.
__all__ = [
    "HealthCheckResult",
    "HealthReport",
    "Severity",
    "nvidia_gpu_present",
    "quick_subprocess",
    "run_health_checks",
]


# =========================================================================
# Individual checks
# =========================================================================


def check_install_integrity() -> HealthCheckResult:
    """Is the running trcc the one the user thinks they installed?

    Two failures both present to the user as "I upgraded and nothing
    changed", and neither is visible from the outside:

    * stale bytecode — Python serves a cached .pyc whose recorded mtime+size
      still match a since-edited source (FAIL: every other diagnostic, and
      the version itself, is then untrustworthy);
    * duplicate binaries on PATH — the upgrade landed on one, the other keeps
      running (WARN: legitimate for venv/pipx users, so not fatal).
    """
    log.info("check_install_integrity: called")
    try:
        info = collect_install_info()
    except Exception as e:
        log.exception("check_install_integrity: collection failed: %s", e)
        return HealthCheckResult(
            name="install-integrity", severity="WARN",
            message=f"Could not inspect the install: {e}",
        )
    if info.bytecode_stale:
        return HealthCheckResult(
            name="install-integrity", severity="FAIL",
            message=(
                f"Stale bytecode — running {info.version} but "
                f"{info.module_path} says {info.source_version}"
            ),
            fix_hint=(
                "Python is serving a cached .pyc that no longer matches the "
                "source. Delete the __pycache__ directories under "
                f"{info.module_path}, or reinstall trcc-linux."
            ),
        )
    if info.duplicates:
        found = ", ".join(str(e.path) for e in info.executables)
        return HealthCheckResult(
            name="install-integrity", severity="WARN",
            message=f"{len(info.executables)} trcc on PATH: {found}",
            fix_hint=(
                f"'{info.executables[0].path}' is the one that runs. An "
                "upgrade applied to the other will appear to do nothing. "
                "Remove whichever you don't want."
            ),
        )
    return HealthCheckResult(
        name="install-integrity", severity="OK",
        message=f"{info.version} via {info.installer} ({info.interpreter})",
    )


#: The oldest Python TRCC supports -- ``requires-python`` in ``pyproject.toml``,
#: which ``tests/test_diagnostics.py`` holds equal to this.  The doctor said 3.11
#: while the package promised 3.10, so every Ubuntu 22.04 user was told their
#: supported Python FAILED and ``trcc quickstart`` stopped at the doctor.
MIN_PYTHON = (3, 10)


def check_python_version(platform: Platform) -> HealthCheckResult:
    """The running Python meets :data:`MIN_PYTHON`."""
    log.info("check_python_version: called")
    major, minor = sys.version_info[:2]
    if (major, minor) >= MIN_PYTHON:
        return HealthCheckResult(
            name="python-version", severity="OK",
            message=f"Python {major}.{minor}",
        )
    return HealthCheckResult(
        name="python-version", severity="FAIL",
        message=(f"Python {major}.{minor} is below the "
                 f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} minimum"),
        fix_hint=platform.software_install_hint("python"),
    )


def check_log_writable(paths: Paths) -> HealthCheckResult:
    """The log file's parent dir must be writable for diagnostics to land."""
    log.info("check_log_writable: called")
    log_path = paths.log_file()
    parent = log_path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        probe = parent / ".trcc_health_probe"
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        return HealthCheckResult(
            name="log-writable", severity="FAIL",
            message=f"Cannot write to {parent}: {e}",
            fix_hint=f"chmod the directory or pick a different log path: {parent}",
        )
    return HealthCheckResult(
        name="log-writable", severity="OK",
        message=f"Log directory writable: {parent}",
    )


def check_config_writable(paths: Paths) -> HealthCheckResult:
    log.info("check_config_writable: called")
    config_dir = paths.config_dir()
    try:
        config_dir.mkdir(parents=True, exist_ok=True)
        probe = config_dir / ".trcc_health_probe"
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        return HealthCheckResult(
            name="config-writable", severity="FAIL",
            message=f"Cannot write to {config_dir}: {e}",
            fix_hint=f"chmod the directory or pick a different config path: {config_dir}",
        )
    return HealthCheckResult(
        name="config-writable", severity="OK",
        message=f"Config directory writable: {config_dir}",
    )


def check_devices_visible(platform: Platform) -> HealthCheckResult:
    """A device-less scan is WARN not FAIL — the user might not have plugged in yet."""
    log.info("check_devices_visible: called")
    try:
        devices = platform.scan_devices()
    except (OSError, RuntimeError) as e:
        return HealthCheckResult(
            name="devices-visible", severity="FAIL",
            message=f"USB scan raised {type(e).__name__}: {e}",
            fix_hint="Check libusb is installed and the user has USB permissions",
        )
    if not devices:
        return HealthCheckResult(
            name="devices-visible", severity="WARN",
            message="No Thermalright devices detected on USB",
            fix_hint=platform.no_devices_hint(),
        )
    return HealthCheckResult(
        name="devices-visible", severity="OK",
        message=f"{len(devices)} device(s) detected",
    )


def check_sensors_enumerable(platform: Platform) -> HealthCheckResult:
    """At least one sensor (CPU temp / RAM) should be readable."""
    log.info("check_sensors_enumerable: called")
    try:
        descriptors = platform.sensors().discover()
    except (OSError, RuntimeError) as e:
        return HealthCheckResult(
            name="sensors-enumerable", severity="FAIL",
            message=f"Sensor enumeration raised {type(e).__name__}: {e}",
            fix_hint="Check psutil / hwmon dependencies are installed",
        )
    if not descriptors:
        return HealthCheckResult(
            name="sensors-enumerable", severity="WARN",
            message="No sensors discovered (overlay metrics will be empty)",
            fix_hint="Install psutil; on Linux also enable hwmon/lm-sensors",
        )
    return HealthCheckResult(
        name="sensors-enumerable", severity="OK",
        message=f"{len(descriptors)} sensor descriptor(s) available",
    )


def nvidia_gpu_present() -> bool:
    """Cheap probe: is a discrete NVIDIA (PCI vendor ``0x10de``) GPU present?

    Reads ``/sys/bus/pci/devices/*/vendor`` — no subprocess, and works even
    when the driver / pynvml are absent.  That's the point: detect the card
    independently of the reader so we can advise *installing* the reader.
    Non-Linux falls back to the driver proc node.
    """
    from ..sensors.gpu_detect import nvidia_gpu_present as pci_probe

    present = pci_probe()
    log.debug("nvidia_gpu_present: PCI says %s", present)
    if present is None:
        return Path("/proc/driver/nvidia/version").exists()
    return present


def check_gpu_sensors(
    platform: Platform, gpu_state: GpuStateFn = nvml_init_state,
) -> HealthCheckResult:
    """NVIDIA GPU present but no metrics → guide the user to the fix.

    The foolproof-install check: a discrete NVIDIA card with empty GPU
    readings is almost always (a) the pynvml reader not installed, or (b) an
    NVML version mismatch after a driver update without reboot.  Both are
    actionable, so this WARNs (not FAILs) with a distro-specific hint.  No
    NVIDIA card → OK (AMD reads via hwmon, no extra package needed).

    ``gpu_state`` is injected so this check can be asked about a driver state
    the running machine isn't in.  Reading the module function directly meant
    every test of this check — and of every report that contains it — probed
    the real NVIDIA driver, which is how a developer box with a genuine
    version mismatch made unrelated tests fail.
    """
    log.info("check_gpu_sensors: called")
    reader_available, initialized, last_error = gpu_state()
    if initialized:
        return HealthCheckResult(
            name="gpu-sensors", severity="OK",
            message=f"NVIDIA GPU sensors available (NVML initialized, "
                    f"{_named('nvidia-ml-py', _distribution_version('nvidia-ml-py'))})",
        )
    if not nvidia_gpu_present():
        return HealthCheckResult(
            name="gpu-sensors", severity="OK",
            message="No discrete NVIDIA GPU detected (NVML check not applicable)",
        )
    if not reader_available:
        # Distinguish absent from present-but-broken.  A reporter who installed
        # nvidia-ml-py into a different interpreter, or whose install is
        # missing libnvidia-ml.so.1, gets told to install it again otherwise --
        # which is #207 and #216 arriving back on the same message.
        version = toolchain.installed_elsewhere("nvidia-ml-py")
        if version is not None:
            return HealthCheckResult(
                name="gpu-sensors", severity="WARN",
                message=f"nvidia-ml-py {version} is installed but did not "
                        f"import — GPU metrics will be empty",
                fix_hint="It is installed, so installing it again will not "
                         "help. Check you are running trcc under the same "
                         "interpreter, and that libnvidia-ml.so.1 (the driver, "
                         "not the binding) is present.",
            )
        return HealthCheckResult(
            name="gpu-sensors", severity="WARN",
            message="NVIDIA GPU detected but the pynvml reader is not installed "
                    "— GPU metrics will be empty",
            fix_hint=platform.software_install_hint("pynvml")
                     + " (the trcc-linux package should pull this in)",
        )
    return HealthCheckResult(
        name="gpu-sensors", severity="WARN",
        message=f"NVIDIA GPU detected but NVML init failed: {last_error}",
        fix_hint=NVML_RELOAD_HINT,
    )


def _install_advice(platform: Platform, tool: str, binary: str) -> str:
    """The install line, derived from the system where it can be.

    Asks the package manager what would supply *binary* and builds the command
    from the answer; falls back to the static per-OS hint when it cannot say.
    The table stays as the floor -- a manager that is absent, uncached or slow
    must leave the user no worse off than before.

    Four static entries were verified broken on 2026-08-21 and every one had
    shipped, which is why the derived answer is preferred when available: it
    cannot be stale, because it is read at the moment it is printed.
    """
    hint = platform.software_install_hint(tool)
    try:
        packages = platform.packages()
        candidate = packages.provides(binary)
        if candidate is None:
            log.debug("_install_advice: %s not derivable — static hint", tool)
            return hint
        argv = packages.install_argv(candidate)
        if not argv:
            return hint
    except Exception as e:                     # a diagnostic must not raise
        log.warning("_install_advice: %s query failed (%s) — static hint",
                    tool, e)
        return hint
    derived = " ".join(argv)
    log.info("_install_advice: %s derived %r (static was %r)",
             tool, derived, hint)
    return derived


def check_ffmpeg_present(platform: Platform) -> HealthCheckResult:
    """ffmpeg is required for video themes; absence is WARN (still usable
    for image-only themes)."""
    log.info("check_ffmpeg_present: called")
    found, off_path = toolchain.locate("ffmpeg")
    if found:
        return HealthCheckResult(
            name="ffmpeg", severity="OK",
            message=f"{_named(found, program_version('ffmpeg'))} on PATH "
                    f"(video themes will decode)",
        )
    if off_path is not None:
        # Installed but unreachable.  Telling this user to install it sends
        # them round the loop again -- they already did.
        return HealthCheckResult(
            name="ffmpeg", severity="WARN",
            message=f"ffmpeg is installed at {off_path} but not on PATH",
            fix_hint=f"Add {off_path.parent} to PATH — it is installed, so "
                     f"installing it again will not help",
        )
    return HealthCheckResult(
        name="ffmpeg", severity="WARN",
        message=f"ffmpeg not found (tried: {toolchain.tried('ffmpeg')})",
        fix_hint=_install_advice(platform, "ffmpeg", "/usr/bin/ffmpeg")
                 + " — image themes still work without it",
    )


def check_package_owner(platform: Platform) -> HealthCheckResult:
    """Which package installed TRCC -- ours, or a third party's.

    The AUR's ``thermalright-trcc`` / ``-git`` are packaged by someone else,
    built from our source but not by us; their updates have stopped on
    conflicting files twice (#333's /usr/bin helpers, #337's bundled
    uvicorn), and a report said only "installed_by package", hiding why.
    WARN, not FAIL: it runs -- the user should know whose package it is and
    how to get past the conflict, or onto ours.
    """
    owner = package_owner(platform)
    log.info("check_package_owner: %s", owner)
    if owner is None:
        return HealthCheckResult(name="package", severity="OK",
                                 message="not a package this system can name")
    if owner == OUR_PACKAGE:
        return HealthCheckResult(name="package", severity="OK",
                                 message=f"{owner} -- TRCC's own release package")
    manager = platform.packages()
    page, remove = manager.page(owner), manager.remove_line(owner)
    return HealthCheckResult(
        name="package", severity="WARN",
        message=(f"installed by {owner} -- a third-party package (the AUR's: "
                 f"TRCC's own {OUR_PACKAGE} under another name), not built, "
                 f"tested or supported by TRCC"),
        fix_hint=((f"Its packaging problems go to its maintainer: {page}.  "
                   if page else "")
                  + f"If an update stops on 'conflicting files', remove {owner} "
                    f"and install it again.  Or switch to TRCC's own "
                    f"{OUR_PACKAGE}: "
                  + (f"{remove}, then " if remove else "")
                  + f"install it from {RELEASES_URL}"),
    )


def check_jpeg_encoder() -> HealthCheckResult:
    """Which encoder JPEG panels get: TurboJPEG at full colour (4:4:4), or
    Qt's writer, which drops to 4:2:0 below quality 91 -- a saturated edge
    can fringe on a busy frame (#336).  OK either way: the frame is sent; a
    report says which, so a fringing complaint answers itself."""
    from ..render import turbojpeg

    found = turbojpeg.load() is not None
    log.info("check_jpeg_encoder: turbojpeg=%s", found)
    return HealthCheckResult(
        name="jpeg-encoder", severity="OK",
        message=("libturbojpeg -- JPEG panel frames keep full colour (4:4:4)"
                 if found else
                 "no libturbojpeg -- JPEG panel frames use Qt's encoder "
                 "(4:2:0 below quality 91)"))


#: Every Qt module the tree imports (measured 2026-12-02: QtCore, QtGui and
#: QtWidgets, nothing else).  The renderer needs only the first two, so a
#: missing QtWidgets costs the windows, not the panel.
_QT_MODULES = ("QtCore", "QtGui", "QtWidgets")


def check_qt_importable() -> HealthCheckResult:
    """PySide6 is required for the GUI; absence is WARN if headless.

    ``import PySide6`` alone proves nothing: Debian, Ubuntu and Void split
    PySide6 by Qt module, and their QtCore package alone ships the whole
    package's metadata, so a TRCC with no QtWidgets passed this check (found
    2026-12-02).  Each module the tree uses is imported, and the first that
    fails is named."""
    log.info("check_qt_importable: called")
    try:
        import PySide6
    except ImportError:
        version = toolchain.installed_elsewhere("PySide6")
        if version is not None:
            return HealthCheckResult(
                name="pyside6", severity="WARN",
                message=f"PySide6 {version} is installed but did not import "
                        f"(GUI mode unavailable)",
                fix_hint="It is installed, so reinstalling will not help. "
                         "Usually a missing system library — check the "
                         "traceback in the log for which .so failed.",
            )
        return HealthCheckResult(
            name="pyside6", severity="WARN",
            message="PySide6 not installed (GUI mode unavailable)",
            fix_hint="pip install PySide6 — only needed for `trcc gui`",
        )
    for module in _QT_MODULES:
        try:
            importlib.import_module(f"PySide6.{module}")
        except ImportError as e:
            log.warning("check_qt_importable: PySide6 %s, but PySide6.%s failed: %s",
                        PySide6.__version__, module, e)
            return HealthCheckResult(
                name="pyside6", severity="WARN",
                message=f"PySide6 {PySide6.__version__}, but PySide6.{module} "
                        f"did not import: {e} ("
                        + ("no GUI window" if module == "QtWidgets"
                           else "no GUI and no LCD frames") + ")",
                fix_hint=(f"This PySide6 has no {module}: a distro that splits "
                          f"PySide6 by Qt module installed only some of it. "
                          f"Install the distro's package for {module}."
                          if isinstance(e, ModuleNotFoundError) else
                          "A system library it needs is missing -- the error "
                          "above names the file."),
            )
    from PySide6 import QtCore

    return HealthCheckResult(
        name="pyside6", severity="OK",
        message=f"PySide6 {PySide6.__version__} (Qt {QtCore.qVersion()}) importable",
    )


def check_module_devices(modules: Sequence[ModuleInfo]) -> HealthCheckResult:
    """Every module that is on reaches the USB devices it names -- each one
    that cannot says why, and the one way to fix it (``ModuleInfo.locked``)."""
    locked = [m for m in modules if m.locked]
    log.info("check_module_devices: %d module(s), locked=%s", len(modules),
             [m.key for m in locked])
    if not locked:
        return HealthCheckResult(
            name="module-devices", severity="OK",
            message="every module that is on reaches its USB devices")
    return HealthCheckResult(
        name="module-devices", severity="WARN",
        message="; ".join(f"{m.title}: {m.locked}" for m in locked),
        fix_hint=" or ".join(f"trcc system modules unlock {m.key}" for m in locked)
                 + " -- or press Unlock on its tile in Modules",
    )


#: A udev MODE that lets every user write: the "others" digit has the write bit.
_OTHERS_WRITE = re.compile(r'MODE\s*=\s*"0?[0-7][0-7][2367]"')
#: What scopes a rule to one device; without one it matches every node of its kind.
_ONE_DEVICE = re.compile(r'(ATTRS?|ENV)\{(idVendor|ID_VENDOR_ID)\}|KERNELS?\s*==')


def check_world_open_scsi_linux(dirs: Sequence[Path] | None = None) -> HealthCheckResult:
    """No udev rule lets every user send raw SCSI commands to every disk.

    A ``SUBSYSTEM=="scsi_generic"`` rule with a world-writable MODE and no
    device in it opens ``/dev/sg*`` -- every disk on the machine -- to every
    program of every user.  Found on the maintainer's box 2026-11-04 (a
    39-byte ``99-trcc.rules`` from before this project), which nothing here
    could see: the checks above look only for TRCC's own files.  TRCC needs
    none of it -- ``70-trcc-lcd.rules`` gives the coolers to the seat and the
    ``trcc`` group.
    """
    log.info("check_world_open_scsi_linux: called")
    if sys.platform != "linux":
        return HealthCheckResult(name="udev-raw-scsi", severity="OK",
                                 message="Not applicable on this OS")
    from ..system._udev import RULES_DIRS

    found: list[str] = []
    for directory in dirs if dirs is not None else RULES_DIRS:
        for path in sorted(directory.glob("*.rules")):
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            found += [f"{path}:{n}" for n, line in enumerate(lines, 1)
                      if not line.lstrip().startswith("#")
                      and 'SUBSYSTEM=="scsi_generic"' in line
                      and _OTHERS_WRITE.search(line) and not _ONE_DEVICE.search(line)]
    log.info("check_world_open_scsi_linux: %s", found or "none")
    if not found:
        return HealthCheckResult(name="udev-raw-scsi", severity="OK",
                                 message="no udev rule opens every disk to every user")
    return HealthCheckResult(
        name="udev-raw-scsi", severity="WARN",
        message=("a udev rule lets every user on this computer send raw SCSI "
                 f"commands to every disk: {', '.join(found)}"),
        fix_hint=("remove that line (or the file, if nothing else in it is "
                  "yours), then: sudo udevadm control --reload -- TRCC does not "
                  "need it"),
    )


def check_udev_rules_linux() -> HealthCheckResult:
    """Linux-only: look for the installed rule in every directory udev reads."""
    log.info("check_udev_rules_linux: called")
    if sys.platform != "linux":
        return HealthCheckResult(
            name="udev-rules", severity="OK",
            message="Not applicable on this OS",
        )
    # Derived from the writer, never restated.  This list used to name
    # "99-trcc.rules" — a file nothing has ever installed — so a correctly
    # set-up machine was told its rules were missing, in the very report we
    # ask people to send us when their device is not detected (#258).  It
    # then named three of the directories udev reads, so a /usr/local install
    # was told the same thing (#273).  The bare "99-trcc.rules" names are
    # kept only so a box carrying one from an older install still reads as
    # configured.
    from ..system._udev import RULES_DIRS, RULES_PATH

    if legacy := _legacy_lcd_rules():
        # It still works -- every user reaches the coolers through it -- and
        # read after the new rule, its mode wins over it (2026-10-22).
        return HealthCheckResult(
            name="udev-rules", severity="WARN",
            message=f"udev rules in {legacy} are from an older TRCC and let "
                    "every user on this computer reach the coolers",
            fix_hint="Run `trcc system setup` -- it replaces them with rules "
                     "for you and the trcc group only",
        )
    candidate_paths = [
        *(directory / RULES_PATH.name for directory in RULES_DIRS),
        Path("/etc/udev/rules.d/99-trcc.rules"),
        Path("/etc/udev/rules.d/90-trcc.rules"),
        Path("/lib/udev/rules.d/99-trcc.rules"),
    ]
    found = [p for p in candidate_paths if p.is_file()]
    if not found:
        return HealthCheckResult(
            name="udev-rules", severity="WARN",
            message="No TRCC udev rules found in any directory udev reads",
            fix_hint=f"Run `trcc system setup` (or install via the distro "
                     f"package) to lay down {RULES_PATH}",
        )
    from ..system._udev import rules_state
    state = rules_state()
    if state.path is not None and state.current is False:
        # udev reads only the highest-priority copy, so a stale one in /etc
        # hides every rule fix a package ships (#201).
        current_below = [p for p in state.shadowed if p.read_text(
            encoding="utf-8", errors="replace") == _current_rules()]
        return HealthCheckResult(
            name="udev-rules", severity="WARN",
            message=f"udev rules in {state.path} are from an older TRCC"
                    + (f" and hide the current {current_below[0]}"
                       if current_below else ""),
            fix_hint=(f"sudo rm {state.path} && sudo udevadm control "
                      "--reload-rules && sudo udevadm trigger"
                      if current_below else "Run `trcc system setup`"),
        )
    return HealthCheckResult(
        name="udev-rules", severity="OK",
        message=f"udev rules installed: {state.path or found[0]}",
    )


#: hwmon driver names of the motherboard fan chips -- the Super I/O, or
#: ASUS's WMI view of it -- where the CPU, pump and case fan headers sit.
_FAN_CHIP = re.compile(r"^(nct\d|it8|f71|f81|w83|sch5|asus_wmi_sensors)")
#: DMI chassis types of portables, whose fans belong to the embedded
#: controller and never to a Super I/O.
_PORTABLE_CHASSIS = frozenset({8, 9, 10, 11, 14, 30, 31, 32})
_HWMON = Path("/sys/class/hwmon")
_CHASSIS = Path("/sys/class/dmi/id/chassis_type")


#: What to do about each reason PawnIO gives no CPU reading, by its start.
_PAWNIO_FIXES = (
    ("PawnIO is not installed", "Reinstall TRCC -- its installer lays down "
     "PawnIO -- or install PawnIO from https://pawnio.eu"),
    ("PawnIO admits only administrators", "Start TRCC as administrator; it "
     "asks when it launches"),
    ("TRCC's Windows service", "Reinstall TRCC: its installer sets up the "
     "TRCC service, which reads the CPU for it"),
    ("IntelMSR.bin not loaded", "Reinstall TRCC: the pawnio folder beside "
     "trcc.exe is missing"),
)


def _platform_pawnio() -> PawnioCpu:
    """PawnIO as the App reaches it on this machine (``windows.make_pawnio_cpu``)."""
    from ..system.windows import make_pawnio_cpu
    log.debug("_platform_pawnio")
    return make_pawnio_cpu()


def check_cpu_sensors_windows(
        make_cpu: Callable[[], PawnioCpu] = _platform_pawnio) -> HealthCheckResult:
    """Windows-only: does PawnIO give TRCC the CPU's own temperature?

    The one source on Windows that needs nothing running: when it answers
    nothing, the panel shows no CPU temperature or power unless HWiNFO is
    open, so the reason -- and what fixes it -- belongs in the report."""
    log.info("check_cpu_sensors_windows: platform=%s", sys.platform)
    if sys.platform != "win32":
        return HealthCheckResult(name="cpu-sensors", severity="OK",
                                 message="Not applicable on this OS")
    cpu = make_cpu()
    temp = cpu.temp()
    if temp is not None:
        return HealthCheckResult(
            name="cpu-sensors", severity="OK",
            message=f"CPU temperature through PawnIO: {temp:.0f} °C "
                    f"({cpu.temp_label()})")
    # No reason means PawnIO loaded and read the CPU, but the reading itself
    # was not valid -- say that, rather than a colon with nothing after it.
    reason = cpu.reason or ("PawnIO reads the CPU, but its package "
                            "temperature is not valid yet")
    fix = next((hint for start, hint in _PAWNIO_FIXES
                if reason.startswith(start)), "")
    log.warning("check_cpu_sensors_windows: %s", reason)
    return HealthCheckResult(
        name="cpu-sensors", severity="WARN",
        message=f"No CPU temperature or power from PawnIO: {reason}",
        fix_hint=fix)


def check_fan_chip_linux(platform: Platform, hwmon: Path = _HWMON,
                         chassis: Path = _CHASSIS) -> HealthCheckResult:
    """Linux desktops: is the motherboard's fan chip readable?

    Linux does not load its driver by itself -- ``sensors-detect`` finds which
    one a board needs.  Without it the CPU, pump and case fans are invisible,
    and what is left reads zero (a GPU fan stopped at idle, an empty optional
    header), which looked like a TRCC bug (#301).
    """
    log.info("check_fan_chip_linux: called")
    if sys.platform != "linux":
        return HealthCheckResult(name="fan-chip", severity="OK",
                                 message="Not applicable on this OS")
    try:
        kind = int(chassis.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        kind = 0
    if kind in _PORTABLE_CHASSIS:
        log.info("check_fan_chip_linux: chassis %d is portable -- skipped", kind)
        return HealthCheckResult(name="fan-chip", severity="OK",
                                 message="A laptop: its fans are the embedded controller's")
    chips = sorted(name for d in hwmon.glob("hwmon*")
                   if (name := _read_name(d / "name")))
    found = [c for c in chips if _FAN_CHIP.match(c)]
    log.info("check_fan_chip_linux: chassis=%d chips=%s fan chips=%s",
             kind, chips, found)
    if found:
        return HealthCheckResult(name="fan-chip", severity="OK",
                                 message=f"motherboard fan chip: {', '.join(found)}")
    detect = shutil.which("sensors-detect")
    return HealthCheckResult(
        name="fan-chip", severity="WARN",
        message="The motherboard's fan chip has no driver, so its CPU, pump "
                "and case fans cannot be read",
        fix_hint=("sudo sensors-detect, then load the module it names" if detect
                  else _install_advice(platform, "sensors-detect",
                                       "/usr/bin/sensors-detect")
                  + ", then: sudo sensors-detect"),
    )


def _read_name(path: Path) -> str:
    """A hwmon chip's driver name, or "" when it cannot be read."""
    try:
        name = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        name = ""
    log.debug("_read_name: %s -> %r", path, name)
    return name


def check_device_group_linux() -> HealthCheckResult:
    """When TRCC runs as this user's service, is the user in the ``trcc`` group?

    The rules give the coolers to the user at the seat and to that group.  The
    service keeps the panels running after a logout -- with nobody at the seat,
    only the group reaches them.  Setup adds the user it runs for; someone who
    set the service up before 2026-10-22, or by hand, may not be in it.
    """
    log.info("check_device_group_linux: called")
    if sys.platform != "linux" or os.geteuid() == 0:
        return HealthCheckResult(name="device-group", severity="OK",
                                 message="Not applicable here")
    import grp
    import pwd

    from ..system._autostart import SystemdUserService
    from ..system._udev import DEVICE_GROUP

    if SystemdUserService().unit_text() is None:
        log.info("check_device_group_linux: no user service -- nothing to keep")
        return HealthCheckResult(
            name="device-group", severity="OK",
            message="TRCC is not set up as your user service")
    user = pwd.getpwuid(os.getuid())
    try:
        group = grp.getgrnam(DEVICE_GROUP)
    except KeyError:
        group = None
    member = group is not None and (user.pw_name in group.gr_mem
                                    or user.pw_gid == group.gr_gid)
    log.info("check_device_group_linux: %s member of %s: %s", user.pw_name,
             DEVICE_GROUP, member)
    if member:
        return HealthCheckResult(
            name="device-group", severity="OK",
            message=f"{user.pw_name} is in the {DEVICE_GROUP} group: TRCC keeps "
                    "the panels after you log out")
    return HealthCheckResult(
        name="device-group", severity="WARN",
        message=f"TRCC runs as your user service, which keeps the panels after "
                f"you log out, but {user.pw_name} is not in the {DEVICE_GROUP} "
                "group -- after a logout it cannot reach them",
        fix_hint=f"sudo usermod -aG {DEVICE_GROUP} {user.pw_name}, then log out "
                 "and back in (or run `trcc system setup`)",
    )


def _legacy_lcd_rules() -> Path | None:
    """TRCC's every-user rule file from before 2026-10-22, if one is in any
    directory udev reads -- an admin's own file of that name is not ours."""
    from ..system._udev import LEGACY_RULES_NAME, RULES_DIRS, _written_by_trcc

    for directory in RULES_DIRS:
        path = directory / LEGACY_RULES_NAME
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if _written_by_trcc(text):
            log.info("_legacy_lcd_rules: %s", path)
            return path
    log.debug("_legacy_lcd_rules: none")
    return None


def _current_rules() -> str:
    """The rule file this version generates."""
    from ..system._udev import build_udev_rules
    log.debug("_current_rules: called")
    return build_udev_rules()


def check_seven_zip_present(platform: Platform) -> HealthCheckResult:
    """``7z`` is required for theme-pack extraction.  Absence is WARN —
    user can still install themes via tarballs or the cloud catalog."""
    log.info("check_seven_zip_present: called")
    found, off_path = toolchain.locate("7z")
    if found:
        return HealthCheckResult(
            name="7z", severity="OK",
            message=f"{_named(found, program_version('7z'))} on PATH "
                    f"(theme-pack extraction available)",
        )
    if off_path is not None:
        return HealthCheckResult(
            name="7z", severity="WARN",
            message=f"7z is installed at {off_path} but not on PATH",
            fix_hint=f"Add {off_path.parent} to PATH — it is installed, so "
                     f"installing it again will not help",
        )
    return HealthCheckResult(
        name="7z", severity="WARN",
        message=f"7z not found (tried: {toolchain.tried('7z')})",
        fix_hint=_install_advice(platform, "7z", "/usr/bin/7z"),
    )


# =========================================================================
# Dependency versions -- what a report needs to say beside "found"
# =========================================================================

#: How each program says its version: its arguments, and where the number
#: sits in what it prints.  Read off real banners on 2026-12-02: ffmpeg 9.0.2,
#: 7-Zip 26.06 as 7z, 7zz and 7za ("7-Zip (z) 26.06 (x64) : ..."), pw-record
#: 1.6.12.  p7zip prints "7-Zip [64] 16.02", which the same pattern reads.
_VERSION_PROBES: dict[str, tuple[tuple[str, ...], re.Pattern[str]]] = {
    "ffmpeg": (("-version",), re.compile(r"ffmpeg version (\S+)")),
    "7z": ((), re.compile(r"7-Zip[^:\n]*?(\d+\.\d+)")),
    "pw-record": (("--version",), re.compile(r"Linked with libpipewire (\S+)")),
}


def program_version(tool: str) -> str | None:
    """The version *tool* reports about itself, or None when it is not here,
    has no probe, or does not say."""
    probe, found = _VERSION_PROBES.get(tool), toolchain.resolve(tool)
    if probe is None or found is None:
        log.info("program_version: %s -- no probe or not found", tool)
        return None
    args, pattern = probe
    try:
        ran = subprocess.run([found, *args], capture_output=True, text=True,
                             timeout=5, stdin=subprocess.DEVNULL,
                             creationflags=SUBPROCESS_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("program_version: %s did not run: %s", found, e)
        return None
    match = pattern.search(ran.stdout + ran.stderr)
    version = match.group(1) if match else None
    log.info("program_version: %s -> %s", found, version)
    return version


def _distribution_version(distribution: str) -> str | None:
    """The installed version of a Python distribution, or None."""
    import importlib.metadata as md

    try:
        version = md.version(distribution)
    except md.PackageNotFoundError:
        version = None
    log.info("_distribution_version: %s -> %s", distribution, version)
    return version


def _installed(distribution: str, module: str) -> str | None:
    """*distribution*'s version if it is installed, "" when *module* is there
    but its package metadata is not, None when *module* is not there at all.

    Metadata alone is not presence: PyInstaller bundles a module but not its
    dist-info, so every frozen Windows and macOS trcc reported "pyusb not
    installed" since 9.12.5 -- while pyusb ran every device on macOS (the CI
    smoke of v9.12.6's frozen apps, 2026-12-03).  ``find_spec`` works inside
    a frozen app and imports nothing."""
    import importlib.util

    version = _distribution_version(distribution)
    if version is not None:
        return version
    present = importlib.util.find_spec(module) is not None
    log.info("_installed: %s has no metadata; module %s %s", distribution,
             module, "found" if present else "absent")
    return "" if present else None


def _named(name: str, version: str | None) -> str:
    """``name version``, or the name alone when the version is unknown."""
    log.debug("_named: %s %s", name, version)
    return f"{name} {version}" if version else name


class _LibusbVersion(ctypes.Structure):
    """libusb's ``struct libusb_version`` (libusb.h)."""
    _fields_ = [("major", ctypes.c_uint16), ("minor", ctypes.c_uint16),
                ("micro", ctypes.c_uint16), ("nano", ctypes.c_uint16),
                ("rc", ctypes.c_char_p), ("describe", ctypes.c_char_p)]


def _libusb_version(backend: Any) -> str | None:
    """The version of the libusb pyusb loaded -- asked of that very library,
    so the report names the one TRCC talks through.  pyusb never calls
    ``libusb_get_version`` itself, so typing it here changes nothing of its."""
    try:
        get = backend.lib.libusb_get_version
        get.restype = ctypes.POINTER(_LibusbVersion)
        found = get().contents
        version = f"{found.major}.{found.minor}.{found.micro}"
    except (AttributeError, OSError, ValueError) as e:
        log.info("_libusb_version: unknown (%s)", e)
        return None
    log.info("_libusb_version: %s", version)
    return version


def check_usb_backend(platform: Platform) -> HealthCheckResult:
    """pyusb and the libusb under it list every device and open every HID,
    bulk, LY and LED one.
    Asked through the same seam ``find()`` uses (``_pyusb_find.backend``)."""
    log.info("check_usb_backend: called")
    pyusb = _installed("pyusb", "usb")
    if pyusb is None:
        return HealthCheckResult(
            name="usb-backend", severity="WARN",
            message="pyusb not installed -- HID, bulk, LY and LED devices "
                    "cannot be opened",
            fix_hint="pyusb is part of trcc-linux: reinstall trcc-linux")
    from ..device._pyusb_find import backend

    try:
        found = backend()
    except Exception as e:                     # a broken libusb raises its own
        log.warning("check_usb_backend: backend failed: %s", e)
        found = None
    if found is None:
        return HealthCheckResult(
            name="usb-backend", severity="WARN",
            message=f"{_named('pyusb', pyusb or None)}, but no libusb-1.0 -- TRCC cannot find "
                    f"or open any device, SCSI panels included (the scan "
                    f"lists every device through it)",
            fix_hint=platform.software_install_hint("libusb"))
    return HealthCheckResult(
        name="usb-backend", severity="OK",
        message=f"{_named('pyusb', pyusb or None)}, "
                f"{_named('libusb', _libusb_version(found))}")


def check_hidapi_linux(platform: Platform) -> HealthCheckResult:
    """hidapi sends HID output reports -- the only frames some HID firmware
    accepts (the Frozen Warframe SE 4.07 is blank without it, #228)."""
    log.info("check_hidapi_linux: called")
    if sys.platform != "linux":
        return HealthCheckResult(name="hidapi", severity="OK",
                                 message="Not applicable here")
    try:
        import hid  # noqa: F401
    except ImportError as e:
        log.warning("check_hidapi_linux: %s", e)
        return HealthCheckResult(
            name="hidapi", severity="WARN",
            message="hidapi not importable -- HID panels whose firmware takes "
                    "frames only as HID reports stay blank",
            fix_hint=platform.software_install_hint("hidapi"))
    return HealthCheckResult(
        name="hidapi", severity="OK",
        message=f"{_named('hidapi', _distribution_version('hidapi'))} importable")


def check_power_events_linux(platform: Platform) -> HealthCheckResult:
    """dbus-python + PyGObject: how TRCC hears logind say the computer is
    going to sleep and has woken -- without them a panel is not restored
    after sleep -- and what Wayland screen capture is built on.  Asked through
    the listener's own import (``_hotplug.load_dbus_glib``)."""
    log.info("check_power_events_linux: called")
    if sys.platform != "linux":
        return HealthCheckResult(name="power-events", severity="OK",
                                 message="Not applicable here")
    from ..system._hotplug import load_dbus_glib

    try:
        dbus, _glib, _loop = load_dbus_glib()
        import gi  # pyright: ignore[reportMissingImports]
    except ImportError as e:
        hint = platform.software_install_hint("dbus-gi")
        if sys.prefix != sys.base_prefix:
            # A venv finds them only beside the Python it was made from
            # (``_hotplug._borrow_base_site_packages``): one installed for
            # another Python is the same as none.
            hint = (f"{hint} -- for the Python this venv was made from "
                    f"({sys.base_prefix}, {sys.version_info.major}."
                    f"{sys.version_info.minor})")
        log.info("check_power_events_linux: %s; hint %r", e, hint)
        return HealthCheckResult(
            name="power-events", severity="WARN",
            message=f"dbus-python or PyGObject not importable ({e}) -- panels "
                    f"are not restored after sleep, and Wayland screen capture "
                    f"is off",
            fix_hint=hint)
    return HealthCheckResult(
        name="power-events", severity="OK",
        message=f"dbus-python {dbus.__version__}, PyGObject {gi.__version__} "
                f"-- TRCC hears suspend and resume")


#: What ``trcc api`` / ``trcc serve`` import that nothing else in TRCC does:
#: FastAPI, built on pydantic and served by uvicorn.
_API_STACK = ("pydantic", "fastapi", "uvicorn")

#: Run by a child Python: imports each name it is given and exits naming the
#: first that raises.  ``Exception``, not ``ImportError``: pydantic refuses a
#: pydantic-core of another version with ``SystemError`` (#348).
_API_STACK_PROBE = """\
import importlib, sys
for name in sys.argv[1:]:
    try:
        importlib.import_module(name)
    except Exception as e:
        sys.exit(f"{name}: {type(e).__name__}: {e}")
"""


def _api_stack_import_error() -> str | None:
    """What importing the REST API's libraries raises, or None when they import.

    Asked of a child Python -- this one's, so the same libraries -- and never
    imported here: the doctor runs inside the App, where the import would stay
    for the App's life.  Measured 2026-12-06: 299 modules and +37 MB on a
    process of 88 MB, for a server most users never start; the child takes
    0.2 s and leaves nothing."""
    try:
        ran = subprocess.run(
            [sys.executable, "-c", _API_STACK_PROBE, *_API_STACK],
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL, creationflags=SUBPROCESS_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("_api_stack_import_error: %s did not run: %s",
                    sys.executable, e)
        return f"could not be checked: {e}"
    if ran.returncode == 0:
        log.info("_api_stack_import_error: %s import", ", ".join(_API_STACK))
        return None
    lines = ran.stderr.strip().splitlines()
    error = lines[-1] if lines else f"the check exited {ran.returncode}"
    log.warning("_api_stack_import_error: %s", error)
    return error


def _api_stack_missing() -> str | None:
    """The REST API's libraries a frozen app was built without, or None.

    A frozen app has no Python to ask and one fixed set of libraries, so the
    question there is whether each was bundled; ``find_spec`` imports nothing."""
    import importlib.util

    missing = [name for name in _API_STACK
               if importlib.util.find_spec(name) is None]
    log.info("_api_stack_missing: %s", missing or "none")
    return f"{', '.join(missing)} not bundled with this app" if missing else None


def _api_stack_hint(platform: Platform) -> str:
    """How this install gets a working set again -- one line."""
    method = platform.install_method()
    if method == "pyinstaller":
        hint = f"reinstall TRCC from {RELEASES_URL}"
    elif method == "package":
        hint = ("these are this system's packages: update all of them "
                "together, then remove any pip-installed copy that shadows "
                f"them (`{sys.executable} -m pip list --user` lists yours)")
    else:
        hint = (f"{sys.executable} -m pip install --upgrade "
                f"{' '.join(_API_STACK)}")
    log.info("_api_stack_hint: %s install -> %s", method, hint)
    return hint


def check_api_stack(platform: Platform) -> HealthCheckResult:
    """The REST API's own libraries -- pydantic, FastAPI, uvicorn.

    Nothing else in TRCC imports them, so a broken set shows only when
    ``trcc api`` / ``trcc serve`` is started.  #348: Arch updated pydantic
    without the pydantic-core it needs, the API died on a traceback, and the
    doctor reported 0 failures."""
    log.info("check_api_stack: called")
    frozen = platform.install_method() == "pyinstaller"
    error = _api_stack_missing() if frozen else _api_stack_import_error()
    if error is not None:
        return HealthCheckResult(
            name="api-stack", severity="WARN",
            message=f"the REST API's libraries did not load ({error}) -- "
                    f"`trcc api` and `trcc serve` cannot start; the windows "
                    f"and every other command are unaffected",
            fix_hint=_api_stack_hint(platform))
    found = ", ".join(_named(name, _distribution_version(name))
                      for name in _API_STACK)
    return HealthCheckResult(
        name="api-stack", severity="OK",
        message=f"{found} {'bundled' if frozen else 'importable'}")


def check_screencast_sound() -> HealthCheckResult:
    """sounddevice + PortAudio draw the screencast's sound bars -- nothing
    else uses them.  PortAudio's version is asked without starting it
    (``Pa_GetVersionText`` needs no ``Pa_Initialize``), so the check opens no
    sound device."""
    log.info("check_screencast_sound: called")
    sounddevice = _installed("sounddevice", "sounddevice")
    # Through core.shared_libraries: find_library alone answers None on NixOS, and
    # the doctor said "no PortAudio library" on a build whose sounddevice
    # reported PortAudio V19.7.0 (2026-12-21).
    name = shared_libraries.find("portaudio")
    portaudio = None
    if name is not None:
        try:
            text = ctypes.CDLL(name).Pa_GetVersionText
            text.restype = ctypes.c_char_p
            portaudio = text().decode(errors="replace")
        except (OSError, AttributeError) as e:
            log.warning("check_screencast_sound: %s not usable: %s", name, e)
    log.info("check_screencast_sound: sounddevice=%s portaudio=%s",
             sounddevice, portaudio)
    if sounddevice is None:
        message = "no sounddevice -- a screencast draws no sound bars"
    elif portaudio is None and sys.platform == "linux":
        message = (f"{_named('sounddevice', sounddevice or None)}, but no "
                   f"PortAudio library -- a screencast draws no sound bars")
    else:
        message = (f"{_named('sounddevice', sounddevice or None)}, "
                   f"{portaudio or 'PortAudio bundled with it'} -- the "
                   f"screencast's sound bars work")
    return HealthCheckResult(name="screencast-sound", severity="OK",
                             message=message)


def check_audio_visuals(platform: Platform,
                        modules: Sequence[ModuleInfo]) -> HealthCheckResult:
    """What the Audio Visualizer module would hear the music with, and its
    version -- asked of this OS's own ``SoundInput``, so the doctor and the
    module cannot disagree.  WARN only while the module is on."""
    log.info("check_audio_visuals: called")
    sound = type(platform).SOUND_INPUT
    if sound is None:
        return HealthCheckResult(name="audio-visuals", severity="OK",
                                 message="Audio visuals are not available on this OS")
    if listener := sound.listener():
        version = (program_version(listener) if listener in _VERSION_PROBES
                   else _distribution_version(listener))
        return HealthCheckResult(
            name="audio-visuals", severity="OK",
            message=f"audio visuals hear the music through "
                    f"{_named(listener, version)}")
    on = any(m.key == "visualizer" and m.enabled for m in modules)
    return HealthCheckResult(
        name="audio-visuals", severity="WARN" if on else "OK",
        message=f"audio visuals would be silent: {sound.problem()}")


# =========================================================================
# Aggregator
# =========================================================================


def run_health_checks(
    platform: Platform, gpu_state: GpuStateFn = nvml_init_state, *,
    modules: Sequence[ModuleInfo] = (),
) -> HealthReport:
    """Run every registered check; collect results into a HealthReport.

    ``gpu_state`` is threaded through to :func:`check_gpu_sensors` — see there
    for why it is injectable rather than read off the module.
    """
    log.info("run_health_checks: starting")
    paths = platform.paths()
    checks: list[HealthCheckResult] = [
        # First: if this isn't the trcc they think it is, nothing below means
        # anything.
        check_install_integrity(),
        check_python_version(platform),
        check_log_writable(paths),
        check_config_writable(paths),
        check_devices_visible(platform),
        check_sensors_enumerable(platform),
        check_gpu_sensors(platform, gpu_state),
        check_ffmpeg_present(platform),
        check_package_owner(platform),
        check_jpeg_encoder(),
        check_qt_importable(),
        check_usb_backend(platform),
        check_hidapi_linux(platform),
        check_power_events_linux(platform),
        check_api_stack(platform),
        check_screencast_sound(),
        check_audio_visuals(platform, modules),
        check_udev_rules_linux(),
        check_world_open_scsi_linux(),
        check_module_devices(modules),
        check_device_group_linux(),
        check_fan_chip_linux(platform),
        check_cpu_sensors_windows(),
        check_seven_zip_present(platform),
    ]
    for c in checks:
        log.info("  %s [%s]: %s", c.name, c.severity, c.message)
    report = HealthReport(checks=checks)
    log.info(
        "run_health_checks: done — worst=%s fail=%d warn=%d",
        report.worst_severity, report.fail_count, report.warn_count,
    )
    return report


def quick_subprocess(cmd: list[str], timeout_s: float = 2.0) -> str:
    """Best-effort run a probe command and return its stdout.

    Returns empty string on any failure — health checks treat that as
    "not available" rather than propagating.  Used by checks that want
    to ask the system "tell me your version" without crashing the doctor.
    """
    log.debug("quick_subprocess: cmd=%s timeout=%s", cmd, timeout_s)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return ""
    return proc.stdout.strip()
