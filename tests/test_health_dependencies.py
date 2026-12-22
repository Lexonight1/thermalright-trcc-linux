"""``trcc doctor`` names each dependency and its version (2026-12-02).

A report that said "ffmpeg on PATH" could not tell a 4.x from a 9.x, and four
dependencies were never checked at all: pyusb + libusb, hidapi, dbus-python +
PyGObject (the panel's restore after sleep), and what the audio visuals hear
the music with.  Every check here is asked of the code that uses the
dependency, so the doctor and the feature cannot disagree.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from trcc.adapters.diagnostics import health
from trcc.adapters.system.linux import _FAMILIES, LinuxOS
from trcc.core.models import ModuleInfo
from trcc.core.ports import SoundInput

from .conftest import FakePlatform

# Real first lines, copied from the programs on 2026-12-02 (p7zip's from 16.02).
_BANNERS = [
    ("ffmpeg", "ffmpeg version 9.0.2 Copyright (c) 2000-2026 the FFmpeg developers", "9.0.2"),
    ("7z", "\n7-Zip (z) 26.06 (x64) : Copyright (c) 1999-2026 Igor Pavlov : 2026-11-06", "26.06"),
    ("7z", "\n7-Zip (a) 26.06 (x64) : Copyright (c) 1999-2026 Igor Pavlov", "26.06"),
    ("7z", "\n7-Zip [64] 16.02 : Copyright (c) 1999-2016 Igor Pavlov : 2016-05-21", "16.02"),
    ("pw-record", "pw-record\nCompiled with libpipewire 1.6.12\nLinked with libpipewire 1.6.12", "1.6.12"),
]


class _FakeRun:
    """subprocess.run that prints *output* and records what it was asked."""

    def __init__(self, output: str) -> None:
        self.output, self.calls = output, list[list[str]]()

    def __call__(self, argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=self.output, stderr="")


@pytest.mark.parametrize(("tool", "banner", "version"), _BANNERS)
def test_program_version_reads_the_real_banners(
        monkeypatch: pytest.MonkeyPatch, tool: str, banner: str, version: str) -> None:
    """MUTATION CHECK: drop the ``[^:\\n]*?`` from the 7-Zip pattern and p7zip's
    ``[64]`` breaks it; anchor ffmpeg on ``version: `` and it reads nothing."""
    monkeypatch.setattr(health.toolchain, "resolve", lambda name: name)
    run = _FakeRun(banner)
    monkeypatch.setattr(health.subprocess, "run", run)
    assert health.program_version(tool) == version
    assert run.calls[0][0] == tool          # runs the resolved name, no shell


def test_program_version_is_none_when_the_program_is_absent(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.toolchain, "resolve", lambda name: None)
    assert health.program_version("ffmpeg") is None


def test_program_version_survives_a_program_that_will_not_run(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.toolchain, "resolve", lambda name: name)

    def broken(*_: object, **__: object) -> None:
        raise OSError("exec format error")
    monkeypatch.setattr(health.subprocess, "run", broken)
    assert health.program_version("7z") is None


@pytest.mark.parametrize(("manager", "packages"), [
    ("apt", "python3-dbus python3-gi"),
    ("dnf", "python3-dbus python3-gobject"),
    ("pacman", "python-dbus python-gobject"),
    ("zypper", "python3-dbus-python python3-gobject"),
    ("xbps-install", "python3-dbus python3-gobject"),
    ("apk", "py3-dbus py3-gobject3"),
])
def test_dbus_gi_names_each_familys_confirmed_packages(manager: str, packages: str) -> None:
    """Names from Repology (2026-12-02) and each distro's own index (zypper,
    xbps, apk: 2026-12-03).  A family without a row gets the generic line,
    never another family's names (#207)."""
    family = next(f for f in _FAMILIES if f.manager == manager)
    assert packages in LinuxOS(family).software_install_hint("dbus-gi")


def test_an_unconfirmed_family_gets_no_guessed_package_name() -> None:
    nix = next(f for f in _FAMILIES if f.manager == "nix-env")
    assert LinuxOS(nix).software_install_hint("dbus-gi") == (
        "install dbus-python and PyGObject with your package manager")


def _no_dbus() -> tuple[object, object, object]:
    raise ImportError("No module named 'dbus'")


@pytest.mark.parametrize(("prefix", "tail"), [
    ("/home/u/.local/share/pipx/venvs/trcc-linux",
     " -- for the Python this venv was made from (/usr, "),
    ("/usr", None),
])
def test_missing_dbus_names_the_python_a_venv_borrows_from(
        monkeypatch: pytest.MonkeyPatch, prefix: str, tail: str | None) -> None:
    """A venv borrows the distro's bindings from the Python it was made from
    (``_borrow_base_site_packages``), so the hint names that Python -- and no
    longer tells anyone to reinstall with ``--system-site-packages``, which on
    Debian let pip skip PySide6 (2026-12-02).  MUTATION CHECK: drop the venv
    branch and the pipx case fails."""
    from trcc.adapters.system import _hotplug

    platform = LinuxOS(next(f for f in _FAMILIES if f.manager == "apt"))
    monkeypatch.setattr(health.sys, "platform", "linux")
    monkeypatch.setattr(health.sys, "prefix", prefix)
    monkeypatch.setattr(health.sys, "base_prefix", "/usr")
    monkeypatch.setattr(_hotplug, "load_dbus_glib", _no_dbus)

    result = health.check_power_events_linux(platform)
    install = "sudo apt install python3-dbus python3-gi"
    assert (result.name, result.severity) == ("power-events", "WARN")
    assert "not restored after sleep" in result.message
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    assert result.fix_hint == (install if tail is None else f"{install}{tail}{version})")
    assert "system-site-packages" not in result.fix_hint
    assert "\n" not in result.fix_hint      # hints render on one line


def test_no_libusb_is_a_warning_with_the_install_line(
        monkeypatch: pytest.MonkeyPatch) -> None:
    from trcc.adapters.device import _pyusb_find

    platform = LinuxOS(next(f for f in _FAMILIES if f.manager == "dnf"))
    monkeypatch.setattr(_pyusb_find, "backend", lambda: None)
    result = health.check_usb_backend(platform)
    assert result.severity == "WARN"
    assert "no libusb-1.0" in result.message
    assert result.fix_hint == "sudo dnf install libusb1"


def test_libusb_names_the_version_of_the_library_pyusb_loaded(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked of the CDLL inside pyusb's backend -- the one TRCC talks through."""
    import ctypes

    from trcc.adapters.device import _pyusb_find

    found = health._LibusbVersion(1, 0, 30, 11956, b"", b"")

    class _Lib:
        class libusb_get_version:
            restype = None

            def __new__(cls) -> object:
                return ctypes.pointer(found)

    class _Backend:
        lib = _Lib

    monkeypatch.setattr(_pyusb_find, "backend", lambda: _Backend())
    result = health.check_usb_backend(LinuxOS(_FAMILIES[0]))
    assert result.severity == "OK"
    assert result.message.endswith("libusb 1.0.30")


class _Silent(SoundInput):
    """A SoundInput with nothing to listen with."""

    def open(self) -> None: ...
    def read(self, frames: int) -> bytes: return b""
    def close(self) -> None: ...

    @classmethod
    def problem(cls) -> str:
        return "neither ffmpeg with PulseAudio nor pw-record is here"


class _Soundcard(_Silent):
    @classmethod
    def problem(cls) -> str:
        return ""

    @classmethod
    def listener(cls) -> str:
        return "soundcard"


@pytest.mark.parametrize(("enabled", "severity"), [(True, "WARN"), (False, "OK")])
def test_silent_audio_visuals_warn_only_while_the_module_is_on(
        monkeypatch: pytest.MonkeyPatch, fake_platform: FakePlatform,
        enabled: bool, severity: str) -> None:
    monkeypatch.setattr(type(fake_platform), "SOUND_INPUT", _Silent)
    modules = [ModuleInfo(key="visualizer", title="Audio Visualizer",
                          summary="", enabled=enabled)]
    result = health.check_audio_visuals(fake_platform, modules)
    assert (result.name, result.severity) == ("audio-visuals", severity)
    assert result.message == ("audio visuals would be silent: neither ffmpeg "
                              "with PulseAudio nor pw-record is here")


def test_audio_visuals_name_the_listener_and_its_version(
        monkeypatch: pytest.MonkeyPatch, fake_platform: FakePlatform) -> None:
    monkeypatch.setattr(type(fake_platform), "SOUND_INPUT", _Soundcard)
    monkeypatch.setattr(health, "_distribution_version", lambda name: "0.4.3")
    result = health.check_audio_visuals(fake_platform, [])
    assert result.message == "audio visuals hear the music through soundcard 0.4.3"


def test_the_linux_listener_is_the_tool_the_module_would_run(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """``listener()`` must be ``tool()``: the doctor reports what the module
    runs.  MUTATION CHECK: return "ffmpeg" unconditionally and this fails."""
    from trcc.adapters.visual import sound

    monkeypatch.setattr(sound, "pulse_listens", lambda: False)
    monkeypatch.setattr(sound.toolchain, "present", lambda tool: tool == "pw-record")
    assert sound.MonitorSoundInput.listener() == "pw-record"
    monkeypatch.setattr(sound.toolchain, "present", lambda tool: False)
    assert sound.MonitorSoundInput.listener() == ""


def test_the_new_checks_are_registered(fake_platform: FakePlatform) -> None:
    """Registration = inclusion: each one is in the doctor's suite."""
    names = {c.name for c in health.run_health_checks(fake_platform).checks}
    assert {"usb-backend", "hidapi", "power-events", "screencast-sound",
            "audio-visuals"} <= names


@pytest.mark.skipif(sys.platform != "linux", reason="the check is Linux's")
def test_power_events_is_ok_when_the_listener_can_import(
        monkeypatch: pytest.MonkeyPatch) -> None:
    from trcc.adapters.system import _hotplug

    class _Mod:
        __version__ = "1.3.2"

    monkeypatch.setattr(_hotplug, "load_dbus_glib", lambda: (_Mod, None, None))
    monkeypatch.setitem(sys.modules, "gi", _Mod)
    result = health.check_power_events_linux(LinuxOS(_FAMILIES[0]))
    assert result.severity == "OK"
    assert result.message == ("dbus-python 1.3.2, PyGObject 1.3.2 -- TRCC hears "
                              "suspend and resume")



def _fail_import(monkeypatch: pytest.MonkeyPatch, module: str, error: ImportError) -> None:
    """The doctor's import of *module* raises *error*; every other import is
    real.  Not ``sys.modules[module] = None``: the suite's teardown imports
    Qt before monkeypatch puts it back."""
    real = health.importlib.import_module

    def failing(name: str) -> object:
        if name == module:
            raise error
        return real(name)

    monkeypatch.setattr(health.importlib, "import_module", failing)

def test_a_split_pyside6_without_qtwidgets_is_a_warning_naming_it(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Debian's python3-pyside6.qtcore alone made ``import PySide6`` pass, and
    the doctor said OK while TRCC could open no window (2026-12-02).
    MUTATION CHECK: drop "QtWidgets" from ``_QT_MODULES`` and this passes OK."""
    import PySide6
    _fail_import(monkeypatch, "PySide6.QtWidgets",
                 ModuleNotFoundError("No module named 'PySide6.QtWidgets'"))
    result = health.check_qt_importable()
    assert (result.severity, result.message, result.fix_hint) == (
        "WARN",
        f"PySide6 {PySide6.__version__}, but PySide6.QtWidgets did not import: "
        "No module named 'PySide6.QtWidgets' (no GUI window)",
        "This PySide6 has no QtWidgets: a distro that splits PySide6 by Qt "
        "module installed only some of it. Install the distro's package for "
        "QtWidgets.")


def test_a_qtgui_missing_its_system_library_names_the_file_and_the_frames(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A wheel whose libGL is absent: QtGui raises a plain ImportError, and
    the renderer needs QtGui, so the panel goes dark too."""
    import PySide6
    _fail_import(monkeypatch, "PySide6.QtGui", ImportError(
        "libGL.so.1: cannot open shared object file: No such file or directory"))
    result = health.check_qt_importable()
    assert (result.severity, result.message, result.fix_hint) == (
        "WARN",
        f"PySide6 {PySide6.__version__}, but PySide6.QtGui did not import: "
        "libGL.so.1: cannot open shared object file: No such file or directory "
        "(no GUI and no LCD frames)",
        "A system library it needs is missing -- the error above names the file.")


def test_a_complete_pyside6_is_ok() -> None:
    import PySide6
    from PySide6 import QtCore
    result = health.check_qt_importable()
    assert (result.severity, result.message) == (
        "OK", f"PySide6 {PySide6.__version__} (Qt {QtCore.qVersion()}) importable")


@pytest.mark.parametrize(("table", "hint"), [
    ("trcc.adapters.system.macos:_MAC_INSTALL_HINTS", "brew install libusb"),
    ("trcc.adapters.system.bsd:_PKG_ADD_INSTALL_HINTS", "pkg_add libusb1"),
    ("trcc.adapters.system.bsd:_NETBSD_INSTALL_HINTS", "pkg_add libusb1"),
    ("trcc.adapters.system.bsd:_FREEBSD_INSTALL_HINTS",
     "libusb is part of FreeBSD's base system (libusb(3)) -- restore the base "
     "system's libraries"),
    ("trcc.adapters.system.windows:_WIN_INSTALL_HINTS",
     "reinstall TRCC -- the installer and the trcc-linux package both bring "
     "libusb (libusb-package)"),
])
def test_no_libusb_names_a_real_remedy_off_linux(table: str, hint: str) -> None:
    """"Install libusb and ensure it is on PATH" was the doctor's advice off
    Linux: a library is never on PATH.  Each line was checked against that
    system's own package index on 2026-12-03."""
    import importlib
    module, name = table.split(":")
    assert getattr(importlib.import_module(module), name)["libusb"] == hint


def _no_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """A frozen app: PyInstaller bundles modules, not their dist-info."""
    monkeypatch.setattr(health, "_distribution_version", lambda distribution: None)


def test_a_frozen_app_has_pyusb_though_it_carries_no_metadata(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Every frozen Windows and macOS trcc said "pyusb not installed" since
    9.12.5 -- pyusb ran every device there (CI's v9.12.6 smoke, 2026-12-03).
    MUTATION CHECK: decide presence by metadata again and this warns."""
    from trcc.adapters.device import _pyusb_find

    _no_metadata(monkeypatch)
    monkeypatch.setattr(_pyusb_find, "backend", lambda: None)
    result = health.check_usb_backend(LinuxOS(_FAMILIES[0]))
    assert result.message.startswith("pyusb, but no libusb-1.0 -- ")


def test_a_frozen_app_has_sounddevice_though_it_carries_no_metadata(
        monkeypatch: pytest.MonkeyPatch) -> None:
    _no_metadata(monkeypatch)
    assert not health.check_screencast_sound().message.startswith("no sounddevice")


def test_a_packaged_portaudio_path_is_asked_before_find_library(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """NixOS: find_library answers None, so the package names the library."""
    import ctypes
    import ctypes.util

    class _PortAudio:
        @staticmethod
        def Pa_GetVersionText() -> bytes:
            return b"PortAudio V19.7.0"

    loaded: list[str] = []

    def cdll(name: str) -> _PortAudio:
        loaded.append(name)
        return _PortAudio()

    def installed(distribution: str, module: str) -> str:
        return "0.5.6"

    monkeypatch.setattr(health.shared_libraries, "PACKAGED",
                        {"portaudio": "/nix/store/x/lib/libportaudio.so.2"})
    monkeypatch.setattr(ctypes.util, "find_library", {}.get)
    monkeypatch.setattr(ctypes, "CDLL", cdll)
    monkeypatch.setattr(health, "_installed", installed)

    message = health.check_screencast_sound().message

    assert loaded == ["/nix/store/x/lib/libportaudio.so.2"]
    assert message == ("sounddevice 0.5.6, PortAudio V19.7.0 -- the "
                       "screencast's sound bars work")


def test_a_module_that_is_really_absent_is_still_reported(
        monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    _no_metadata(monkeypatch)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    result = health.check_usb_backend(LinuxOS(_FAMILIES[0]))
    assert (result.severity, result.message) == (
        "WARN", "pyusb not installed -- HID, bulk, LY and LED devices cannot be opened")


# ── api-stack: the REST API's libraries (#348) ─────────────────────────────

# pydantic's own words, from pydantic/version.py, as #348's box raised them.
_PYDANTIC_348 = ("The installed pydantic-core version (2.50.2) is incompatible "
                 "with the current pydantic version, which requires 2.50.5.")


class _Install(FakePlatform):
    """A platform that says how TRCC was installed."""

    method = "pip"

    def install_method(self) -> str:
        return self.method


def test_api_stack_is_ok_where_the_api_can_start(
        fake_platform: FakePlatform) -> None:
    """The real child, the real libraries: the suite's own install has them."""
    result = health.check_api_stack(fake_platform)
    assert result.severity == "OK", result.message
    assert result.message.endswith(" importable")
    assert all(name in result.message for name in health._API_STACK)


def test_api_stack_names_what_a_real_child_could_not_import(
        fake_platform: FakePlatform, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real child Python, not a faked run.
    MUTATION CHECK: let the probe swallow the error, or read stdout instead of
    stderr, and the name is gone."""
    monkeypatch.setattr(health, "_API_STACK", ("json", "no_such_module_348"))
    result = health.check_api_stack(fake_platform)
    assert (result.severity, result.message) == (
        "WARN",
        "the REST API's libraries did not load (no_such_module_348: "
        "ModuleNotFoundError: No module named 'no_such_module_348') -- "
        "`trcc api` and `trcc serve` cannot start; the windows and every "
        "other command are unaffected")


def test_api_stack_reports_pydantics_system_error(
        fake_platform: FakePlatform, monkeypatch: pytest.MonkeyPatch) -> None:
    """#348: pydantic raises ``SystemError``, which no ``except ImportError``
    sees -- the doctor said 0 failures while the API could not start.
    MUTATION CHECK: narrow the probe to ``except ImportError`` and the child
    dies on a traceback whose last line is not this one."""
    monkeypatch.setattr(health, "_API_STACK", ("json", "raises_348"))
    probe = health._API_STACK_PROBE.replace(
        "importlib.import_module(name)",
        f"if name == 'raises_348': raise SystemError({_PYDANTIC_348!r})\n"
        "        importlib.import_module(name)")
    assert probe != health._API_STACK_PROBE     # the stand-in really went in
    monkeypatch.setattr(health, "_API_STACK_PROBE", probe)
    result = health.check_api_stack(fake_platform)
    assert result.severity == "WARN"
    assert f"(raises_348: SystemError: {_PYDANTIC_348})" in result.message


def test_api_stack_says_so_when_the_child_cannot_run(
        fake_platform: FakePlatform, monkeypatch: pytest.MonkeyPatch) -> None:
    """No quiet pass: a check that could not run is a WARN, never an OK."""
    def refuse(*_: object, **__: object) -> None:
        raise OSError("no such interpreter")

    monkeypatch.setattr(health.subprocess, "run", refuse)
    result = health.check_api_stack(fake_platform)
    assert result.severity == "WARN"
    assert "(could not be checked: no such interpreter)" in result.message


def test_a_frozen_app_is_asked_what_it_bundles_not_for_a_python(
        tmp_home, monkeypatch: pytest.MonkeyPatch) -> None:
    """A frozen app's ``sys.executable`` is TRCC itself: ``-c`` would start a
    second TRCC.  MUTATION CHECK: drop the frozen branch and ``run`` is called."""
    import importlib.util

    platform = _Install(tmp_home)
    platform.method = "pyinstaller"
    run = _FakeRun("")
    monkeypatch.setattr(health.subprocess, "run", run)
    assert health.check_api_stack(platform).message.endswith(" bundled")

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name: None if name == "fastapi" else real(name))
    result = health.check_api_stack(platform)
    assert result.severity == "WARN"
    assert "(fastapi not bundled with this app)" in result.message
    assert result.fix_hint == f"reinstall TRCC from {health.RELEASES_URL}"
    assert run.calls == []


@pytest.mark.parametrize(("method", "hint"), [
    ("package", "these are this system's packages: update all of them together, "
                "then remove any pip-installed copy that shadows them "
                f"(`{sys.executable} -m pip list --user` lists yours)"),
    ("pip", f"{sys.executable} -m pip install --upgrade pydantic fastapi uvicorn"),
    ("pipx", f"{sys.executable} -m pip install --upgrade pydantic fastapi uvicorn"),
])
def test_api_stack_hint_fits_how_trcc_was_installed(
        tmp_home, method: str, hint: str) -> None:
    """A package install cannot pip its way out: #348's reporter did, and the
    pip copy now shadows pacman's.  One line, as every hint."""
    platform = _Install(tmp_home)
    platform.method = method
    assert health._api_stack_hint(platform) == hint
    assert "\n" not in hint


def test_api_stack_is_registered(fake_platform: FakePlatform) -> None:
    names = [c.name for c in health.run_health_checks(fake_platform).checks]
    assert names.count("api-stack") == 1
