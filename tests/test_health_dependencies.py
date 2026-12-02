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
from pathlib import Path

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
])
def test_dbus_gi_names_each_familys_confirmed_packages(manager: str, packages: str) -> None:
    """Names from Repology, 2026-12-02.  A family without a row gets the
    generic line, never another family's names (#207)."""
    family = next(f for f in _FAMILIES if f.manager == manager)
    assert packages in LinuxOS(family).software_install_hint("dbus-gi")


def test_an_unconfirmed_family_gets_no_guessed_package_name() -> None:
    suse = next(f for f in _FAMILIES if f.manager == "zypper")
    assert LinuxOS(suse).software_install_hint("dbus-gi") == (
        "install dbus-python and PyGObject with your package manager")


def _no_dbus() -> tuple[object, object, object]:
    raise ImportError("No module named 'dbus'")


@pytest.mark.parametrize(("prefix", "hides", "tail"), [
    ("/home/u/.local/share/pipx/venvs/trcc-linux", True,
     "pipx uninstall trcc-linux && pipx install --system-site-packages trcc-linux"),
    ("/home/u/trcc-env", True,
     "recreate /home/u/trcc-env with python3 -m venv --system-site-packages"),
    ("/usr", False, None),
])
def test_missing_dbus_tells_a_venv_user_how_to_see_the_system_packages(
        monkeypatch: pytest.MonkeyPatch, prefix: str, hides: bool, tail: str | None) -> None:
    """Installing python3-dbus does nothing for a pipx TRCC: pipx's venv cannot
    see it.  MUTATION CHECK: drop the venv branch and the pipx case fails."""
    from trcc.adapters.system import _hotplug

    platform = LinuxOS(next(f for f in _FAMILIES if f.manager == "apt"))
    monkeypatch.setattr(health.sys, "platform", "linux")
    monkeypatch.setattr(health.sys, "prefix", prefix)
    monkeypatch.setattr(_hotplug, "load_dbus_glib", _no_dbus)
    monkeypatch.setattr(health, "_venv_hides_system_packages", lambda: hides)

    result = health.check_power_events_linux(platform)
    install = "sudo apt install python3-dbus python3-gi"
    assert (result.name, result.severity) == ("power-events", "WARN")
    assert "not restored after sleep" in result.message
    assert result.fix_hint.startswith(install)
    if tail is None:
        assert result.fix_hint == install
    else:
        assert tail in result.fix_hint
    assert "\n" not in result.fix_hint      # hints render on one line


@pytest.mark.parametrize(("cfg", "hides"), [
    ("home = /usr/bin\ninclude-system-site-packages = false\n", True),
    ("home = /usr/bin\ninclude-system-site-packages = true\n", False),
])
def test_venv_hides_system_packages_reads_pyvenv_cfg(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cfg: str, hides: bool) -> None:
    (tmp_path / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
    monkeypatch.setattr(health.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(health.sys, "base_prefix", "/usr")
    assert health._venv_hides_system_packages() is hides


def test_not_a_venv_hides_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health.sys, "prefix", "/usr")
    monkeypatch.setattr(health.sys, "base_prefix", "/usr")
    assert health._venv_hides_system_packages() is False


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
