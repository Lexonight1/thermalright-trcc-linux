"""Every USB scan must go through the libusb-backend seam (#187/#188, #131).

The cutover reverted every call site to bare ``usb.core.find``, which on Windows
(no system libusb) raises ``usb.core.NoBackendError``.  ``_pyusb_find.find``
routes through ``libusb_package``'s bundled DLL there.  This guards that no
production module reintroduces a direct ``usb.core.find`` call, and that the seam
itself is importable + callable on this box.
"""
from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from trcc.adapters.device._pyusb_find import find
from trcc.app import App
from trcc.core.commands import (
    DeviceConnectionIssues,
    DiscoverDevices,
    RunDoctor,
    RunQuickstart,
)
from trcc.core.errors import TransportError, UsbBackendMissing
from trcc.core.events import ErrorOccurred
from trcc.core.results import ConnectionIssuesResult, ConnectResult
from trcc.ui._errors import format_scan_error

from .conftest import FakePlatform

_SRC = Path(__file__).resolve().parent.parent / "src" / "trcc"
_SEAM = _SRC / "adapters" / "device" / "_pyusb_find.py"


def test_no_direct_usb_core_find_outside_the_seam() -> None:
    """Only ``_pyusb_find`` may name the raw backend; everyone else uses it."""
    offenders: list[str] = []
    for py in _SRC.rglob("*.py"):
        if py == _SEAM:
            continue
        text = py.read_text(encoding="utf-8")
        if "usb.core.find(" in text:
            offenders.append(str(py.relative_to(_SRC)))
    assert not offenders, (
        "direct usb.core.find() calls bypass the libusb-backend seam — "
        f"route them through adapters.device._pyusb_find.find: {offenders}"
    )


def test_seam_is_callable_without_backend_error() -> None:
    """find() resolves a backend on this box (system libusb) — a bogus VID/PID
    yields no devices, but must NOT raise NoBackendError."""
    result = find(find_all=True, idVendor=0xFFFF, idProduct=0xFFFF)
    assert list(result or []) == []


# ── No libusb at all (2026-12-02) ─────────────────────────────────────────
#
# pyusb raises NoBackendError, a ValueError.  Every catch that expects a scan
# to fail as an OSError let it through: the App died at its first scan, and
# `trcc doctor`, `trcc report` and quickstart died with it -- measured on a
# Debian 13 container without libusb.  These drive the REAL seam.

_MISSING = "libusb-1.0 is not installed, so TRCC cannot see any USB device"


@pytest.fixture
def no_libusb(monkeypatch: pytest.MonkeyPatch) -> None:
    """pyusb finds no backend, exactly as it says so on such a machine."""
    from usb.core import NoBackendError

    from trcc.adapters.device import _pyusb_find

    def no_backend(*_args: object, **_kwargs: object) -> object:
        raise NoBackendError("No backend available")

    monkeypatch.setattr(_pyusb_find, "_find", no_backend)


@pytest.fixture
def app_without_libusb(no_libusb: None, fake_platform: FakePlatform,
                       monkeypatch: pytest.MonkeyPatch) -> App:
    """An App whose scan goes through the seam, as every real platform's does."""
    def scan_through_the_seam() -> list[object]:
        return list(find(find_all=True, idVendor=0x0402, idProduct=0x3922) or [])

    monkeypatch.setattr(fake_platform, "scan_devices", scan_through_the_seam)
    return App(fake_platform)


def test_no_libusb_is_an_oserror_every_scan_catch_handles(no_libusb: None) -> None:
    """MUTATION CHECK: drop the conversion and pyusb's ValueError escapes."""
    from usb.core import NoBackendError

    with pytest.raises(UsbBackendMissing, match=_MISSING) as caught:
        find(find_all=True, idVendor=0x0402, idProduct=0x3922)
    assert isinstance(caught.value, OSError)
    assert isinstance(caught.value, TransportError)
    assert isinstance(caught.value.__cause__, NoBackendError)


def test_a_scan_without_libusb_fails_as_a_result_not_a_crash(
        app_without_libusb: App) -> None:
    """The App's first scan.  MUTATION CHECK: take UsbBackendMissing out of
    App.dispatch's catch and this raises, as the App did at boot."""
    result = app_without_libusb.dispatch(DiscoverDevices())
    assert result.ok is False
    assert result.message.startswith(_MISSING)
    assert list(result.units()) == []


def test_the_doctor_reports_no_libusb_instead_of_dying(
        app_without_libusb: App) -> None:
    result = app_without_libusb.dispatch(RunDoctor())
    visible = next(c for c in result.checks if c.name == "devices-visible")
    assert visible.severity == "FAIL"
    assert visible.message.startswith(f"USB scan raised UsbBackendMissing: {_MISSING}")


def test_the_report_names_no_libusb_instead_of_dying(app_without_libusb: App) -> None:
    from trcc.adapters.diagnostics.debug_report import _collect_devices

    rows, error = _collect_devices(app_without_libusb.platform)
    assert rows == []
    assert error.startswith(f"UsbBackendMissing: {_MISSING}")


def test_quickstart_stops_at_the_doctor_naming_no_libusb(
        app_without_libusb: App) -> None:
    """Quickstart's doctor step fails first, so it never reaches its own scan."""
    result = app_without_libusb.dispatch(RunQuickstart())
    doctor = next(s for s in result.steps if s.name == "doctor")
    assert (doctor.status, doctor.message) == (
        "fail", "Health check failed: devices-visible — USB scan raised "
                f"UsbBackendMissing: {_MISSING} -- `trcc doctor` names the "
                "package to install")
    assert doctor.next_step_hint.startswith("Check libusb is installed")


# The whole message a scan without libusb fails with -- UsbBackendMissing's.
_SCAN_FAILED = (_MISSING + " -- `trcc doctor` names the package to install")


def test_a_failed_scan_is_kept_for_a_ui_that_opens_later(
        app_without_libusb: App) -> None:
    """The window said "0 devices" and nothing else (2026-12-02): the scan's
    failure was in the log only.  MUTATION CHECK: drop the note_scan call
    and scan_error is empty."""
    heard: list[ErrorOccurred] = []
    app_without_libusb.events.subscribe(ErrorOccurred, heard.append)
    app_without_libusb.connections.discover_and_connect()
    issues = app_without_libusb.dispatch(DeviceConnectionIssues())
    assert (issues.scan_error, issues.issues, issues.message) == (
        _SCAN_FAILED, [], f"the device scan failed: {_SCAN_FAILED}")
    assert [(e.kind, e.message) for e in heard] == [("scan", _SCAN_FAILED)]


def test_a_scan_that_works_again_clears_the_failure(
        app_without_libusb: App, fake_platform: FakePlatform,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Once libusb is there, the next scan must not keep saying it is not.
    MUTATION CHECK: record only failures and the old message stays."""
    app_without_libusb.connections.discover_and_connect()
    monkeypatch.setattr(fake_platform, "scan_devices", list)
    app_without_libusb.connections.discover_and_connect()
    assert app_without_libusb.dispatch(DeviceConnectionIssues()).scan_error == ""


def test_the_scan_failure_reads_the_same_in_every_ui() -> None:
    assert format_scan_error(_SCAN_FAILED) == (
        "TRCC could not look for devices: " + _SCAN_FAILED)


def test_the_gui_window_says_why_it_found_no_device(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The dialog the window opens with: the scan first, then any device."""
    from PySide6.QtWidgets import QMessageBox

    from trcc.ui.gui.trcc_app import TRCCApp
    shown: list[tuple[str, str]] = []

    def warning(_parent: object, title: str, body: str) -> None:
        shown.append((title, body))

    monkeypatch.setattr(QMessageBox, "warning", warning)
    failed = ConnectResult(ok=False, key="0402:3922", message="Permission denied",
                           hints=["run `trcc system setup`"])
    no_window = cast(TRCCApp, None)     # the dialog is all it needs, patched above
    TRCCApp.notify_device_failures(
        no_window, ConnectionIssuesResult(ok=True, scan_error=_SCAN_FAILED,
                                          issues=[failed]))
    assert shown == [("Device connection",
                      "TRCC could not look for devices: " + _SCAN_FAILED + "\n\n"
                      "Some devices were found but did not connect:\n\n"
                      "• 0402:3922: Permission denied\n\n"
                      "run `trcc system setup`")]


def test_trcc_device_issues_names_the_failed_scan(
        app_without_libusb: App, cli_runner, monkeypatch: pytest.MonkeyPatch) -> None:
    from trcc.ui.cli import device
    app_without_libusb.connections.discover_and_connect()
    monkeypatch.setattr(device, "get_app", lambda: app_without_libusb)
    result = cli_runner.invoke(device.app, ["issues"])
    assert result.exit_code == 1
    assert format_scan_error(_SCAN_FAILED) in result.output.splitlines()
