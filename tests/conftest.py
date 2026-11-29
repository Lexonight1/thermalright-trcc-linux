"""Shared fixtures for tests/next.

Provides fakes at the transport boundary so tests exercise real
protocol logic (ScsiLcd.connect, DisplayService.render) without
touching USB / SG_IO / ioctl.
"""
from __future__ import annotations

import os

# The suite runs OFFSCREEN, and that is a GUARANTEE — not a default.
#
# Five places used to write ``os.environ.setdefault("QT_QPA_PLATFORM",
# "offscreen")``, which does NOTHING when a contributor's shell already
# exports the variable.  Five tests assert offscreen behaviour outright
# (``test_offscreen_qpa_is_set``, three in ``test_screencast_capture_chain``
# asserting Qt declines to grab, and the video-cut close test, which needs
# ``QWidget.close()`` to deliver ``closeEvent`` synchronously — an xcb window
# does not).  Under a real plugin all five fail, which is what a contributor
# reported on 2026-09-21 as an unexplained environment difference.
#
# Assignment, and here at import time: this module is imported before any test
# module, so it lands before the first PySide6 import in any worker.  The
# production ``adapters/render/qt.py`` keeps ``setdefault`` on purpose — a real
# user needs their real plugin.
os.environ["QT_QPA_PLATFORM"] = "offscreen"

# CLI output is PLAIN text, on every machine.  Typer decides at import whether
# to force colour, and forces it whenever ``GITHUB_ACTIONS`` is set -- so on CI,
# and only there, ``--yes`` in captured help arrived split by escape codes and a
# help test failed that passes everywhere else.  Typer's own switch, set here
# for the same reason as the line above: before the first import.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"

# Every test builds its App IN-PROCESS.  Production's default is the shared
# App (``_boot.trcc`` finds or STARTS a daemon), so a test that reaches the
# factory without this would spawn a real background process on the host's
# real USB.  Measured before the default flipped: 2 tests reach it that way
# (``test_docs_api_consistency``).  Assignment, not ``setdefault``, for the same
# reason as the offscreen pin: a shell exporting TRCC_DAEMON=1 must not leak
# in.  Tests of daemon mode set it themselves with ``monkeypatch``.
os.environ["TRCC_DAEMON"] = "0"


import functools
import gc
import inspect
import ipaddress
import logging
import socket
import sys
import threading
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NoReturn, Optional, Tuple

import numpy as np
import pytest

from trcc.core.models import (
    DEFAULT_AUTOSTART_TARGET,
    DisplayServer,
    DisplaySession,
    RawFrame,
    UsbPowerState,
    Wire,
)
from trcc.core.ports import (
    AutostartManager,
    BulkTransport,
    CpuSource,
    GpuSource,
    HotplugMonitor,
    HttpFetcher,
    MemorySource,
    PackageManager,
    Paths,
    Platform,
    Renderer,
    ScreenCapture,
    ScsiTransport,
    SensorEnumerator,
    Transport,
    WriteBuffer,
)
from trcc.services.audio import AudioCapture

# ── Transport fakes ──────────────────────────────────────────────────


class FakeBulkTransport(BulkTransport):
    """In-memory BulkTransport — records both halves, yields scripted reads.

    ``reads`` records the *request* side of a read — the endpoint and the
    length asked for — which ``read_script`` alone cannot show.  Half of what
    a handshake puts on the wire is the size it asks back (the C# gives LY 512
    and LY1 511, from the same 16-byte command), and until this list existed
    that number was unobservable, so nothing could gate it.  Recording only;
    the reply still comes from ``read_script`` unconditioned on the request.
    """

    def __init__(self) -> None:
        self._open = False
        self.writes: List[Tuple[int, bytes]] = []
        self.reads: List[Tuple[int, int]] = []
        self.read_script: List[bytes] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> bool:
        self._open = True
        return True

    def close(self) -> None:
        self._open = False

    def write(self, endpoint: int, data: WriteBuffer, timeout_ms: int = 100) -> int:
        payload = bytes(data)
        self.writes.append((endpoint, payload))
        return len(payload)

    def read(self, endpoint: int, length: int, timeout_ms: int = 100) -> bytes:
        self.reads.append((endpoint, length))
        if not self.read_script:
            return b""
        buf = self.read_script.pop(0)
        return buf[:length]


class FakeScsiTransport(ScsiTransport):
    """In-memory ScsiTransport — records both CDB paths, yields scripted data.

    ``sent`` holds ``send_cdb`` (data-out); ``reads`` holds ``read_cdb``
    (data-in).  They are separate lists because callers count ``sent`` to mean
    "frames written", and a poll folded into it would move every one of those
    numbers.  ``read_cdb`` recorded nothing at all until this existed, so
    ``ScsiLcd``'s POLL command — the first thing it puts on the wire — was
    invisible to every test; the one assertion that looked like it covered the
    poll is reading ``sent[0]``, which is the INIT.
    """

    def __init__(self) -> None:
        self._open = False
        self.sent: List[Tuple[bytes, bytes]] = []
        self.reads: List[Tuple[bytes, int]] = []
        self.read_script: List[bytes] = []
        self.send_should_succeed = True

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> bool:
        self._open = True
        return True

    def close(self) -> None:
        self._open = False

    def send_cdb(self, cdb: bytes, data: bytes, timeout_ms: int = 5000) -> bool:
        self.sent.append((bytes(cdb), bytes(data)))
        return self.send_should_succeed

    def read_cdb(self, cdb: bytes, length: int, timeout_ms: int = 5000) -> bytes:
        self.reads.append((bytes(cdb), length))
        if not self.read_script:
            return b""
        buf = self.read_script.pop(0)
        return buf[:length]


# ── Platform fake ────────────────────────────────────────────────────


class FakePaths(Paths):
    def __init__(self, root: Path) -> None:
        self._root = root

    def config_dir(self) -> Path:
        return self._root

    def data_dir(self) -> Path:
        return self._root / "data"

    def user_content_dir(self) -> Path:
        return self._root / "user"

    def log_file(self) -> Path:
        return self._root / "trcc.log"


class FakeAutostart(AutostartManager):
    """In-memory autostart entry that models the PORT's contract.

    ``command`` is what an entry written right now would launch;
    ``installed_command`` is what the installed entry actually says.  They
    diverge exactly when an install has moved — the #201 state ``refresh``
    exists to repair, and the only thing about a refresh a test can SEE.

    Without them ``refresh`` was ``pass``, which satisfied every assertion in
    the suite by accident: ``RefreshAutostart`` could stop calling the port
    altogether and 4266 tests stayed green, the 38 real-adapter ones included.
    """

    def __init__(self) -> None:
        self._enabled = False
        self._target: str | None = None
        #: What an entry written NOW would launch.  Move it to simulate the
        #: relocated install that makes an existing entry stale.
        self.command: str = "trcc"
        #: What the installed entry says — stale until the next refresh.
        self.installed_command: str | None = None

    def is_enabled(self) -> bool:
        return self._enabled

    def entry_location(self) -> str:
        return "/fake/autostart/trcc.desktop"

    def installed_target(self) -> str | None:
        return self._target if self._enabled else None

    def enable(self, target: str | None = None) -> None:
        self._enabled = True
        self._target = target or DEFAULT_AUTOSTART_TARGET
        self.installed_command = self.command

    def disable(self) -> None:
        self._enabled = False
        self._target = None
        self.installed_command = None

    def refresh(self) -> None:
        # The shape XDG, Windows and macOS all share: nothing installed -> do
        # nothing; otherwise re-render with the CURRENT command and the
        # INSTALLED target, so a repair never changes the user's choice.
        if not self._enabled:
            return
        self.enable(self.installed_target())


class FakeCpu(CpuSource):
    def __init__(self) -> None:
        # ``None`` is a reading the source does not have this tick.
        self.values: dict[str, float | None] = {
            "temp": 42.0, "usage": 15.0, "freq": 3200.0, "power": 65.0}

    @property
    def name(self) -> str:
        return "Fake CPU"

    def temp(self) -> Optional[float]:
        return self.values["temp"]

    def usage(self) -> Optional[float]:
        return self.values["usage"]

    def freq(self) -> Optional[float]:
        return self.values["freq"]

    def power(self) -> Optional[float]:
        return self.values["power"]


class FakeMemory(MemorySource):
    def used(self) -> Optional[float]:
        return 8192.0

    def available(self) -> Optional[float]:
        return 24576.0

    def total(self) -> Optional[float]:
        return 32768.0

    def percent(self) -> Optional[float]:
        return 25.0


class FakeGpu(GpuSource):
    def __init__(self, index: int, discrete: bool = True,
                 vendor: str = "test") -> None:
        self._index = index
        self._discrete = discrete
        self._vendor = vendor
        # ``None`` is a reading the source does not have this tick.
        self.values: dict[str, float | None] = {
            "temp": 55.0, "hotspot": 71.0, "mem_temp": 62.0,
            "usage": 30.0, "clock": 1800.0, "power": 180.0,
            "fan": 42.0, "fan_rpm": 1500.0,
            "vram_used": 1024.0, "vram_total": 8192.0,
        }

    @property
    def key(self) -> str:
        return f"{self._vendor}:{self._index}"

    @property
    def name(self) -> str:
        return f"Fake {self._vendor.upper()} GPU {self._index}"

    @property
    def is_discrete(self) -> bool:
        return self._discrete

    def temp(self) -> Optional[float]:
        return self.values["temp"]

    def usage(self) -> Optional[float]:
        return self.values["usage"]

    def clock(self) -> Optional[float]:
        return self.values["clock"]

    def power(self) -> Optional[float]:
        return self.values["power"]

    def hotspot(self) -> Optional[float]:
        return self.values["hotspot"]

    def mem_temp(self) -> Optional[float]:
        return self.values["mem_temp"]

    def fan(self) -> Optional[float]:
        return self.values["fan"]

    def fan_rpm(self) -> Optional[float]:
        return self.values["fan_rpm"]

    def vram_used(self) -> Optional[float]:
        return self.values["vram_used"]

    def vram_total(self) -> Optional[float]:
        return self.values["vram_total"]


class FakeScreenCapture(ScreenCapture):
    """Deterministic desktop grab — a solid frame of the requested size.

    Records every region asked for, so a test can assert WHICH rectangle a
    caller grabbed rather than only that it grabbed something.
    """

    def __init__(self, fill: int = 0x40) -> None:
        self.regions: List[tuple] = []
        self._fill = fill

    def grab_region(self, x: int, y: int, width: int, height: int) -> RawFrame:
        self.regions.append((x, y, width, height))
        return RawFrame(
            data=bytes([self._fill]) * (width * height * 3),
            width=width, height=height,
        )


class FakeMic(AudioCapture):
    """``App.audio`` without PortAudio — counts the lifecycle calls.

    **Not a convenience.**  The real :class:`~trcc.services.audio.AudioCapture`
    opens an ``sd.InputStream`` with a callback on a native thread, and a test
    that dispatches ``StartScreencast(audio=True)`` against a real ``App``
    leaves that stream open for the rest of the session.  Measured
    2026-09-23: one such test killed an xdist worker with ``Fatal Python
    error: Illegal instruction``, and the test that DIED was a different one
    each run — whichever happened to follow it.  Pass it as ``App(audio=...)``
    in any test that turns screencast audio on.

    The counts are the point: a fake that never stops still reads
    ``running=True``, so only ``starts``/``stops`` can prove that nothing
    released the microphone.
    """

    def __init__(self) -> None:
        super().__init__()
        self.starts = 0
        self.stops = 0

    def start(self, device: int | None = None, samplerate: int = 44100,
              blocksize: int = 1024) -> bool:
        self._running = True
        self.starts += 1
        return True

    def stop(self) -> None:
        self._running = False
        self.stops += 1

    def get_spectrum(self) -> np.ndarray:
        return np.array((0.0, 0.5, 1.0, 0.5), dtype=np.float32)


def register_shipped_modules() -> None:
    """Every shipped module's Commands, Results and events in the IPC tables,
    as the App's start puts them there.  A gate that reads ``ipc.COMMAND_TYPES``
    calls this first: left to chance, a module's Commands were in the table
    only if an earlier test had loaded that module, so the gate passed in the
    full suite and failed alone -- and measured them or not by test order."""
    from trcc import modules

    for key in modules.shipped():
        modules.load_core(key)


def rgb_module(app: Any) -> Any:
    """RGB Lighting's root in *app* -- its follower, finder and settings,
    where a test reaches them now RGB is a module."""
    return app.modules.root("rgb")


class NoOpenRgb:
    """A stand-in platform's OpenRGB client: it refuses, so no test or mock
    run lists -- or writes to -- an OpenRGB running on this computer."""

    def __init__(self, host: str, port: int) -> None:
        raise OSError(f"no OpenRGB client on a stand-in platform ({host}:{port})")


def stand_in(cls: Any) -> Any:
    """*cls* as every stand-in platform runs it: the OpenRGB client
    refused, anything else itself."""
    from trcc.modules.rgb.adapters.openrgb import OpenRgbMirror

    return NoOpenRgb if isinstance(cls, type) and issubclass(cls, OpenRgbMirror) else cls


class FakePlatform(Platform):
    """Minimal Platform fake — bulk/scsi transports replayable from tests."""

    def substitute(self, cls: Any) -> Any:
        """*cls* as a stand-in runs it -- an OpenRGB client refused."""
        return stand_in(cls)

    def http_fetcher(self) -> HttpFetcher:
        """Offline unless the test sets ``self.http`` before building its
        App: the one fetcher the App shares across the cloud catalog, the
        release check and the data installer."""
        logging.getLogger(__name__).debug("http_fetcher: %s", self.http)
        return self.http

    def __init__(self, tmp_home: Path) -> None:
        from trcc.adapters.repo.http import OfflineHttpFetcher
        #: What ``http_fetcher`` hands an App -- replace it before ``App(...)``.
        self.http: HttpFetcher = OfflineHttpFetcher()
        self.bulk = FakeBulkTransport()
        self.scsi = FakeScsiTransport()
        self._paths = FakePaths(tmp_home)
        self._autostart = FakeAutostart()
        self._sensors: Optional[SensorEnumerator] = None
        self.capture = FakeScreenCapture()

    def screen_capture(self) -> ScreenCapture:
        return self.capture

    def open_transport(self, wire, vid, pid, serial=None,
                       unit="", *, hid_reports=False,
                       report_id=0x00) -> Transport:
        # *unit* accepted and ignored: one fake transport per wire is the
        # point of this double.  Tests that care WHICH unit was asked for
        # spy on this method (see test_usb_unit_path).
        return self.scsi if wire is Wire.SCSI else self.bulk

    def scan_devices(self) -> List:
        return []

    def paths(self) -> Paths:
        return self._paths

    def sensors(self) -> SensorEnumerator:
        if self._sensors is None:
            from trcc.adapters.sensors.aggregator import BaselineSensors
            self._sensors = BaselineSensors(
                cpu=FakeCpu(), memory=FakeMemory(),
                gpus=[FakeGpu(0, discrete=True, vendor="nvidia")],
                fans=[],
            )
        return self._sensors

    def autostart(self) -> AutostartManager:
        return self._autostart

    def hotplug(self) -> HotplugMonitor:
        from trcc.adapters.system._hotplug import NoopHotplugMonitor
        if not hasattr(self, "_hotplug_monitor"):
            self._hotplug_monitor = NoopHotplugMonitor(reason="test fake")
        return self._hotplug_monitor

    def setup(self, dry_run: bool = False) -> int:
        return 0

    def check_permissions(self) -> List[str]:
        return []

    #: What ``display_session`` answers; a test sets these to simulate a
    #: Wayland or headless session without touching the environment.
    display_server: DisplayServer = DisplayServer.X11
    desktops: tuple[str, ...] = ("fake",)

    def display_session(self) -> DisplaySession:
        return DisplaySession(self.display_server, self.desktops)

    def distro_name(self) -> str:
        return "Fake Linux"

    def install_method(self) -> str:
        return "test"

    # ── The rest of the port ──────────────────────────────────────────
    #
    # This double stays on ``Platform`` rather than extending ``BaseOS``,
    # deliberately: ``BaseOS.scan_devices`` calls libusb, and the fake exists
    # to be an OS without being a real one.  The price is answering the whole
    # contract here — and that price is the point.  When the port grows a
    # question, this class stops instantiating with a ``TypeError`` naming it,
    # which is the same message a new OS's author gets, delivered to us first.

    def usb_power_state(self, vid: int, pid: int,
                        unit: str = "") -> Optional[UsbPowerState]:
        return None

    def packages(self) -> PackageManager:
        """Answers "cannot be asked" — a fake must not invent a package DB."""
        from trcc.adapters.system._packages import NoPackageManager
        return NoPackageManager()

    def package_manager(self) -> str:
        return ""

    def upgrade_hint(self) -> str:
        return ""

    def software_install_hint(self, tool: str) -> str:
        return f"fake platform: install {tool}"

    def no_devices_hint(self) -> str:
        return "fake platform: no devices attached"

    def permission_denied_hint(self) -> str:
        return "fake platform: no USB permission"

    def configure_stdout(self) -> None:
        """Nothing to rewrap — the test runner's streams are already UTF-8."""

    def hard_exit(self, code: int) -> NoReturn:
        """Never end the test run: raise what a real exit would leave."""
        raise SystemExit(code)

    def worker_thread_context(self) -> AbstractContextManager[None]:
        return nullcontext()

    def memory_info(self) -> List[Dict[str, str]]:
        """Scriptable via ``platform.memory_slots`` — default empty, the
        honest answer for a platform with no probe."""
        return getattr(self, "memory_slots", [])

    def disk_partitions(self) -> List[tuple]:
        """Two partitions on one drive — the shape that matters.

        Deliberately NOT one-per-drive: a physical disk supplies several
        partitions, which is exactly why ``ListDisks`` and ``disk_info``
        cannot index each other.
        """
        return [("/dev/fake0p1", "/"), ("/dev/fake0p2", "/home")]

    def disk_info(self) -> List[Dict[str, str]]:
        return []


# ── Fixtures ─────────────────────────────────────────────────────────


# ── The scope trap ───────────────────────────────────────────────────
#
# pytest sets HIGHER-scoped fixtures up FIRST.  A function-scoped autouse
# guard therefore does NOT protect anything a session-, package-, module- or
# class-scoped fixture does in its own setup — that work runs before the guard
# exists.  Measured 2026-09-11: a module-scoped fixture sees the real
# ``HOME=/home/<user>`` and the REAL ``DataInstallService.ensure_all``, while
# the test body it feeds sees the tmp_path and the stub.
#
# That is not hypothetical.  ``tests/test_integration_pipeline.py`` drives the
# full-pipeline smoke from a MODULE-scoped fixture, so ``_stub_data_install``
# below — whose docstring says "every test is offline-safe" — was never in
# effect for it, and every suite run downloaded 23.4 MB of theme archives from
# GitHub.  With no route the suite failed outright.
#
# So a guard that must hold EVERYWHERE is session-scoped, and the per-test
# guards below narrow it further.  Six module-scoped fixtures exist in tests/.


@pytest.fixture(scope="session", autouse=True)
def _the_suite_is_hermetic() -> Iterator[None]:
    """Nothing in the suite talks to the network.

    ``ConnectionRefusedError`` rather than something louder so production error
    handling behaves exactly as it does on a machine with no route:
    ``UrllibHttpFetcher`` turns ``OSError`` into ``HttpFetchError`` and every
    caller degrades the way it was written to.  A green suite then means the
    same thing online and offline, which is the property that was missing.

    Loopback stays open — blocking it would break any future in-process server
    — but nothing reaches off the machine.  Measured before landing this: the
    only outbound connections in the whole suite were to GitHub.
    """
    real_connect = socket.socket.connect

    def _is_local(family: int, address: object) -> bool:
        if family == getattr(socket, "AF_UNIX", None):
            return True
        if not (isinstance(address, tuple) and address):
            return False
        host = address[0]
        if not isinstance(host, str):
            return False
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return host == "localhost"

    def connect(self: socket.socket, address: Any) -> Any:
        if not _is_local(self.family, address):
            raise ConnectionRefusedError(
                f"the trcc test suite is hermetic — blocked an outbound "
                f"connection to {address!r}.  Stub the port (HttpFetcher, "
                f"DataInstallService, GithubReleases) instead of reaching "
                f"the network.",
            )
        return real_connect(self, address)

    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        # ``create_connection`` resolves BEFORE it connects, so a guard on
        # connect alone still sent the lookup -- and with no network a lookup
        # has no time limit (data_install.py says so).  Measured 2026-10-05:
        # the suite made 0 such lookups once stand-in platforms went offline;
        # this keeps it at 0.
        if host is None or host == "localhost" or _is_local(
                socket.AF_INET, (host, 0)):
            return real_getaddrinfo(host, *args, **kwargs)
        raise socket.gaierror(
            f"the trcc test suite is hermetic — blocked a DNS lookup of "
            f"{host!r}.  Stub the port (HttpFetcher, DataInstallService, "
            f"GithubReleases) instead of reaching the network.",
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "connect", connect)
        mp.setattr(socket, "getaddrinfo", getaddrinfo)
        yield


#: Programs no test may run: they act as root (``pkexec``/``sudo``/``doas``)
#: or read the host's firmware tables and disks (``dmidecode``/``smartctl``, and
#: our own pkexec helpers ``trcc-dmi``/``trcc-imc``).
_ELEVATORS = frozenset({"pkexec", "sudo", "doas"})
_PRIVILEGED_TOOLS = frozenset({"dmidecode", "smartctl", "trcc-dmi", "trcc-imc",
                               "trcc-ram-access", "trcc-ram-access-off",
                               # not root, but the developer's REAL user
                               # manager: `systemctl --user enable --now`
                               # would start a service on their machine.
                               "systemctl"})
#: Every refused attempt, as ``(PYTEST_CURRENT_TEST, command)``.
_PRIVILEGED_ATTEMPTS: list[tuple[str, str]] = []


def _privileged(argv: Any) -> str | None:
    """The command line if *argv* would run something privileged, else None.

    Whole words only, by basename, so ``sudo_reexec`` or a path that merely
    contains "sudo" is not mistaken for the program.
    """
    words = (argv.split() if isinstance(argv, str)
             else [os.fsdecode(w) for w in argv] if argv else [])
    names = [os.path.basename(w) for w in words]
    if names and (names[0] in _ELEVATORS
                  or any(n in _PRIVILEGED_TOOLS for n in names)):
        return " ".join(words)
    return None


@pytest.fixture(scope="session", autouse=True)
def _no_privileged_commands() -> Iterator[list[tuple[str, str]]]:
    """Nothing in the suite runs a command as root or reads the host's firmware.

    Measured 2026-10-07: one full run asked for ``pkexec /usr/bin/dmidecode -t
    memory`` 263 times, from 39 test files.  ``MockPlatform`` built the HOST's
    real sensors by default, the memory clock reads the configured speed through
    dmidecode, and the polkit rule this project installs (``allow_active=yes``)
    let every call run as root without a prompt -- the developer's journal held
    52,092 of them.

    ``PermissionError`` is what a host without the polkit rule gives, so the
    code under test degrades exactly as it does there.  Every attempt is
    recorded: one made by a test's body fails that test
    (``pytest_runtest_call`` below), and one made anywhere else -- a fixture's
    setup or teardown, or outside any test -- fails the session here.  Session
    scope for the reason "The scope trap" above gives.
    """
    import subprocess

    attempts = _PRIVILEGED_ATTEMPTS
    real_popen_init = subprocess.Popen.__init__

    def refuse(command: str) -> PermissionError:
        attempts.append((os.environ.get("PYTEST_CURRENT_TEST", "<outside a test>"),
                         command))
        return PermissionError(
            f"the trcc test suite runs nothing privileged -- refused "
            f"{command!r}.  Use MockPlatform's default fake sensors, or stub "
            f"the call.")

    def popen_init(self: Any, args: Any, *a: Any, **k: Any) -> None:
        if (command := _privileged(args)) is not None:
            raise refuse(command)
        real_popen_init(self, args, *a, **k)

    def guarded_exec(real: Any) -> Any:
        def exec_(path: Any, args: Any, *rest: Any) -> Any:
            if (command := _privileged([path, *list(args)[1:]])) is not None:
                raise refuse(command)
            return real(path, args, *rest)
        return exec_

    real_system = os.system

    def system(command: str) -> int:
        if (privileged := _privileged(command)) is not None:
            raise refuse(privileged)
        return real_system(command)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess.Popen, "__init__", popen_init)
        for name in ("execv", "execve", "execvp", "execvpe"):
            mp.setattr(os, name, guarded_exec(getattr(os, name)))
        mp.setattr(os, "system", system)
        yield attempts
    elsewhere = [(where, command) for where, command in attempts
                 if not where.endswith("(call)")]
    assert not elsewhere, (
        f"a fixture tried to run privileged commands, which the suite "
        f"refuses: {elsewhere}")


@pytest.fixture(scope="session", autouse=True)
def _no_real_ddp_port() -> Iterator[None]:
    """RGB Lighting opens a DDP port per cooler for OpenRGB; in the suite each
    takes a port the OS picks, never 4048 and up -- the developer's own
    OpenRGB or WLED tools may be on them, and parallel workers would fight."""
    import trcc.modules.rgb.app as rgb_app
    from trcc.modules.rgb.adapters.ddp import DdpPort

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(rgb_app, "DdpPort", lambda port: DdpPort(0))
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_user_manager() -> Iterator[None]:
    """The two places TRCC asks the systemd user manager answer "no systemd"
    in every test -- the guard above refuses ``systemctl`` outright; this is
    what code under test meets instead of a refusal."""
    from trcc.adapters.system import _autostart, linux

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(_autostart, "_systemctl_user", lambda *args: 127)
        mp.setattr(linux, "_user_manager_environment", lambda: "")
        yield


# Python's garbage is collected on the MAIN thread only, as the windows do it
# (``trcc.ui.qapp.collect_on_gui_thread``).  A collection on a background
# thread that frees a widget runs its C++ destructor there, while the main
# thread may be inside Qt: the CI hang, twice.  One full run counted 1,961 such
# collections, on the preview backfill, IPC, sender, video and API threads.
#
# Automatic gc is off for the whole session, from :func:`pytest_configure` --
# before any test module, and never at import: ``dev/_mock_bootstrap`` imports
# this file for ``FakePlatform``, and a mock gui must keep the gui's own
# collector.  :func:`_garbage_is_collected_on_the_main_thread` runs the due
# collections between tests and fails the test during which any thread other
# than the main one collected and freed something.
_OFF_MAIN_COLLECTIONS: list[tuple[str, int, int]] = []


def _note_off_main_collection(phase: str, info: dict[str, int]) -> None:
    """``gc.callbacks`` hook: record a collection off the main thread that freed."""
    if (phase == "stop" and info["collected"]
            and threading.current_thread() is not threading.main_thread()):
        _OFF_MAIN_COLLECTIONS.append((threading.current_thread().name,
                                      info["generation"], info["collected"]))


def pytest_configure(config: pytest.Config) -> None:
    """Hand the session's garbage to the main thread (see above)."""
    gc.disable()
    gc.callbacks.append(_note_off_main_collection)


@pytest.fixture(autouse=True)
def _garbage_is_collected_on_the_main_thread() -> Iterator[None]:
    """After each test: collect what is due, here; fail if a thread collected."""
    yield
    from trcc.ui.qapp import collect_due_garbage
    collect_due_garbage()
    if not gc.isenabled() and not _OFF_MAIN_COLLECTIONS:
        return
    hits = list(_OFF_MAIN_COLLECTIONS)
    _OFF_MAIN_COLLECTIONS.clear()
    enabled = gc.isenabled()
    gc.disable()
    pytest.fail(f"garbage was collected off the main thread "
                f"(thread, generation, freed): {hits}; automatic gc "
                f"{'was re-enabled' if enabled else 'is off'}", pytrace=False)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """Fail the test whose body asked for a privileged command (it was refused)."""
    before = len(_PRIVILEGED_ATTEMPTS)
    result = yield
    asked = [command for _where, command in _PRIVILEGED_ATTEMPTS[before:]]
    if asked:
        pytest.fail(f"this test asked to run privileged commands, which the "
                    f"suite refuses: {asked}", pytrace=False)
    return result


#: The real clock, taken at import: tests script ``time.monotonic``.
_MONOTONIC = __import__("time").monotonic
#: How long a test's background work may take to settle after it.
_SETTLE_S = 10.0


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    """After pytest-qt's last event pass: this test's background work is done.

    pytest-qt processes Qt events once more after every fixture has torn down
    (``pytestqt/plugin.py``, ``pytest_runtest_teardown``).  An answer delivered
    THERE can start new background work -- the Visualizer's tile chain did,
    forever, under a refusal -- and no fixture is left to wait for it: it ran
    during the NEXT test and logged into that test's capture (CI 3.14,
    2026-11-12; reproduced 3 runs in 3).  ``_no_background_thread_outlives_
    its_test`` cannot see it either: it is already running when the next test
    takes its snapshot.

    So, outermost: wait for the workers, deliver their answers, and again,
    until nothing runs.  Work that never settles fails THIS test, by name,
    instead of a random later one.  Only where Qt was loaded.
    """
    result = yield
    background = sys.modules.get("trcc.ui.qt_background")
    if background is None:
        return result
    from PySide6.QtCore import QCoreApplication

    deadline = _MONOTONIC() + _SETTLE_S
    running: list[str] = []
    while _MONOTONIC() < deadline:
        background.drain(max(0.0, deadline - _MONOTONIC()))
        if (qt := QCoreApplication.instance()) is not None:
            qt.processEvents()
        with background._workers_lock:
            running = sorted(w.name for w in background._workers)
        if not running:
            return result
    pytest.fail(f"this test left background work that never settled in "
                f"{_SETTLE_S:g} s: {running}", pytrace=False)


@pytest.fixture(scope="session", autouse=True)
def _home_is_never_the_real_one_at_any_scope(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Cover the window the per-test HOME guard cannot reach.

    See "The scope trap" above: the function-scoped guard below is set up
    AFTER every higher-scoped fixture, so a module-scoped one that resolves a
    log path or a data dir does it against the developer's real ``~``.  This
    closes that window for the whole session; the per-test guard still gives
    each test its own fresh directory.
    """
    root = tmp_path_factory.mktemp("session-home")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(root))
        mp.setenv("XDG_CONFIG_HOME", str(root / ".config"))
        yield


@pytest.fixture(autouse=True)
def _scsi_handshake_does_not_wait_for_a_usb_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ScsiLcd`` waits 1 s between poll and init on real hardware, for the
    USB reset the short poll provokes (``_POST_POLL_SETTLE_S``).  A fake has no
    reset to wait for, and dozens of tests handshake a SCSI panel -- a real
    second each.  ``test_scsi_lcd_geometry`` puts the real value back and pins
    the order, so this cannot hide a regression."""
    monkeypatch.setattr("trcc.adapters.device.scsi_lcd._POST_POLL_SETTLE_S", 0.0)


@pytest.fixture(autouse=True)
def _report_handshakes_do_not_pace_like_hardware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The HID LCD + LED handshake waits for real firmware: 50 ms before the
    init write, 200 ms after it, 500 ms between failed attempts, and 3 s for a
    streaming-firmware panel to boot.  A fake answers at once, so every mock
    connect paid 0.25 s and every refused handshake 1.75 s -- the round
    durations at the top of ``--durations``.  The tests that pin the real
    values put them back (``test_hid_lcd_geometry``, ``test_device_quirks``),
    as ``test_scsi_lcd_geometry`` does for the SCSI settle above."""
    monkeypatch.setattr("trcc.adapters.device._base._DELAY_PRE_INIT_S", 0.0)
    monkeypatch.setattr("trcc.adapters.device._base._DELAY_POST_INIT_S", 0.0)
    monkeypatch.setattr("trcc.adapters.device._base._HANDSHAKE_RETRY_DELAY_S", 0.0)
    monkeypatch.setattr("trcc.adapters.device.hid_lcd._QUIRK_BOOT_SETTLE_S", 0.0)


@pytest.fixture(autouse=True)
def _home_is_never_the_real_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No test may touch the developer's own ``~``.  Autouse, for cause.

    Function-scoped, so it does NOT reach module/session fixture setup — see
    "The scope trap" above; ``_home_is_never_the_real_one_at_any_scope``
    covers that window.

    ``tmp_home`` below has done this since forever, but only for the tests that
    ASKED for it, and the ones that write are not the ones that ask: anything
    reaching a real entry point resolves its log path through the REAL platform
    (``ensure_configured`` -> ``current_platform().paths().log_file()``), so it
    lands in ``~/.trcc/`` regardless of what fixtures the test declared.

    MEASURED 2026-09-10 with ``HOME`` pointed at an empty directory and a
    per-test tracer: a full run left ``trcc.log``, ``trcc.latest.log``, two
    lock files, a ``.run`` marker and a ``data/`` tree there, from tests spread
    across at least a dozen unrelated files — API routes, device catalog smoke,
    geometry, quirks, the Windows WMI seam.  It is diffuse, which is exactly
    why it has to be a blanket guard rather than a fixture each of them
    remembers to request.

    That matters beyond tidiness: ``~/.trcc/trcc.log`` is the file ``trcc
    report`` tails, so a developer who ran the suite and then produced a report
    was pasting test output into it.

    I first measured this over EIGHT files, found one culprit
    (``test_gui_entry_exit.py``) and concluded it was a one-file problem worth
    a one-file fix.  The full trace overturned that.  Recorded because the
    narrow measurement looked every bit as conclusive as the wide one.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    # Re-pinned PER TEST, not only at import: ``DaemonUI.compose`` pops
    # TRCC_DAEMON (it must, #162), and so does test_ui_bus.  Pinned once, the
    # first test to run a daemon compose in-process unpinned every later test
    # in that worker — each then tried to start a real daemon, waited out the
    # 10 s spawn timeout, and 5 CLI tests failed on the noise (measured when
    # the default flipped to the shared App).
    monkeypatch.setenv("TRCC_DAEMON", "0")


@pytest.fixture(autouse=True)
def _runtime_dir_is_never_the_real_one(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """No test sees the developer's ``$XDG_RUNTIME_DIR``.  Autouse, for cause.

    Every TRCC socket and the one-App lock live there, and the real one holds
    the developer's RUNNING App: a test that asked ``daemon_running()`` got
    True from it, and one that took the App lock would have refused to start
    while the real App ran -- or stopped it from starting.  Per test, and
    short: an AF_UNIX path stops at 107 bytes, which a ``tmp_path`` can pass.

    Windows reaches its App through a pipe named for the user, not a
    directory, so there the test gets a pipe name of its own instead.
    """
    import shutil
    import tempfile
    runtime = tempfile.mkdtemp(prefix="trcc-rt-")
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    if not hasattr(socket, "AF_UNIX"):
        _private_pipe(Path(runtime).name, monkeypatch)
    yield
    shutil.rmtree(runtime, ignore_errors=True)


def _private_pipe(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, ``ipc.transport`` becomes a pipe only this test uses."""
    from trcc import ipc
    try:
        from trcc.adapters.infra.named_pipe import NamedPipeChannel
    except ImportError:
        return                                    # not Windows: no pipe either
    pipe = NamedPipeChannel(name=rf"\\.\pipe\trcc-test-{tag}")
    monkeypatch.setattr(ipc, "channel", lambda: pipe)


@pytest.fixture
def tmp_home(tmp_path: Path) -> Path:
    """The per-test HOME as a value.

    The redirection itself is autouse above; this just names the directory for
    the tests that want to read or seed it.
    """
    return tmp_path


@pytest.fixture
def fake_platform(tmp_home: Path) -> FakePlatform:
    return FakePlatform(tmp_home)


@pytest.fixture
def module_root(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Path], Path]]:
    """``add(root)``: the modules in *root* become ``trcc.modules.<key>``,
    exactly as a built-in is -- found by ``specs()``, imported by key.  Every
    trace is undone afterwards: the imports, the ``MODULES`` registrations,
    the types IPC learnt, the words, the commands the CLI took."""
    import importlib
    import sys

    import trcc.modules as package
    from trcc import ipc
    from trcc.adapters.modules import MODULES
    from trcc.core import i18n

    # The CLI and the API add what the installed modules bring when they are
    # first IMPORTED: imported here, before *root* joins the path, so a test's
    # module never sticks in them -- a test asks for it by name instead
    # (measured: hello's route stuck in the API for the rest of a worker).
    importlib.import_module("trcc.ui.api.main")
    cli_main = importlib.import_module("trcc.ui.cli.main")
    monkeypatch.setattr(package, "__path__", list(package.__path__))
    words = {lang: dict(table) for lang, table in i18n._MODULE_WORDS.items()}
    roots: list[Path] = []

    def add(root: Path) -> Path:
        package.__path__.append(str(root))
        roots.append(root)
        return root

    yield add
    # Only the keys a root actually PROVIDED -- the folder that won, as an
    # import of the key does.  A test's folder named like TRCC's own (a
    # workspace ``rgb``) never loaded: purging by folder name alone popped
    # the real built-in from ``sys.modules``, and every rgb test after it in
    # the worker compared classes from two copies (CI 3.11, 2026-11-04).
    added = {str(root) for root in roots}
    keys = {key for key, folder in package.folders().items()
            if str(folder.parent) in added}

    def ours(dotted: str) -> bool:
        parts = dotted.split(".")
        return parts[:2] == ["trcc", "modules"] and len(parts) > 2 and parts[2] in keys

    for name in [n for n in sys.modules if ours(n)]:
        sys.modules.pop(name)
    for key in keys:
        MODULES._table.pop(key, None)
        if hasattr(package, key):
            delattr(package, key)
    for table in (ipc.COMMAND_TYPES, ipc.RESULT_TYPES, ipc.EVENT_TYPES):
        for name in [n for n, cls in table.items() if ours(cls.__module__)]:
            table.pop(name)
    i18n._MODULE_WORDS.clear()
    i18n._MODULE_WORDS.update(words)
    for group in cli_main._GROUPS.values():
        group.registered_commands[:] = [
            c for c in group.registered_commands
            if not ours(getattr(c.callback, "__module__", "") or "")]
    cli_main._ADDED.difference_update(keys)


@functools.cache
def _built_in_module_names() -> tuple[str, ...]:
    """``trcc.modules.<key>`` for every module TRCC ships -- read from the
    package's own directory, never from a search path a test widened."""
    import trcc.modules as package
    root = Path(package.__file__).parent
    return tuple(sorted(f"{package.__name__}.{p.parent.name}"
                        for p in root.glob(f"*/{package.MANIFEST}")))


@pytest.fixture(autouse=True)
def _built_in_modules_keep_their_identity() -> Iterator[None]:
    """Fail the test that swaps or drops a built-in module, not the ones after.

    A test that pops ``trcc.modules.rgb`` from ``sys.modules`` breaks nothing
    of its own: the NEXT rgb test in the same worker re-imports a second copy
    and compares its classes with the first -- ``RgbFollowMode.OFF is
    RgbFollowMode.OFF`` false.  Which test that is depends on how xdist deals
    the suite out, so it failed on CI's 4 workers and never on 24 here
    (2026-11-04, a workspace test whose folder was named ``rgb``).  Checked
    here, the polluter fails itself, every run, on any machine.

    Asserted AFTER every other fixture's teardown -- autouse fixtures are set
    up first -- so a fixture that purges (``module_root``) is caught too.
    """
    names = _built_in_module_names()
    prefixes = tuple(f"{n}." for n in names)

    def built_in(dotted: str) -> bool:
        return dotted in names or dotted.startswith(prefixes)

    before = {n: m for n, m in sys.modules.items() if built_in(n)}
    yield
    swapped = sorted(n for n, m in before.items() if sys.modules.get(n) is not m)
    assert not swapped, (
        f"this test swapped or dropped built-in module(s) {swapped[:5]}"
        f"{' …' if len(swapped) > 5 else ''} -- every later test in this worker "
        "would compare classes from two copies.  Undo only what the test "
        "itself added")


@pytest.fixture
def make_window() -> Iterator[Callable[[Any], Any]]:
    """Build qtgui ``MainWindow``s that are DESTROYED at teardown.

    Closing one only hides it to the tray, and a window a test never closes
    lives on: measured 2026-09-30, 8 were still alive after
    ``test_gui_panels.py``, each with its preview timer dispatching
    ``BuildPreview`` into later tests' closed Apps -- the WARNING that failed
    whichever test ran next.  ``deleteLater`` + flushing the deferred deletes
    ends them for good.
    """
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    from trcc.ui.qtgui.app import MainWindow

    built: list[Any] = []

    def make(app: Any) -> Any:
        window = MainWindow(app)
        built.append(window)
        return window

    yield make
    for window in built:
        window.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def fake_bulk() -> FakeBulkTransport:
    return FakeBulkTransport()


@pytest.fixture
def fake_scsi() -> FakeScsiTransport:
    return FakeScsiTransport()


def assert_stub_matches(real: Callable[..., Any], stub: Callable[..., Any]) -> None:
    """Fail loudly when a monkeypatched stub stops matching what it replaces.

    A stub restates a signature, so it drifts — and it drifts SILENTLY: the
    caller raises ``TypeError``, something upstream catches it, and the suite
    stays green while the stub stubs nothing.  ``_stub_data_install`` spent a
    release in exactly that state after ``ensure_all`` gained two parameters
    (0709ad5f), and the only symptom was an ERROR line nobody read.

    Compares everything after the receiver by name, kind and required-ness, so
    a renamed ``self`` is fine and a new parameter is not.  Call this from any
    fixture that patches a real method with a hand-written replacement.
    """
    def shape(fn: Callable[..., Any]) -> list[tuple[str, object, bool]]:
        params = list(inspect.signature(fn).parameters.values())[1:]
        return [(p.name, p.kind, p.default is p.empty) for p in params]

    if shape(real) != shape(stub):
        raise AssertionError(
            f"stub signature drifted from {real.__qualname__}:\n"
            f"  real: {inspect.signature(real)}\n"
            f"  stub: {inspect.signature(stub)}\n"
            "Update the stub — a mismatched one raises TypeError at the call "
            "site and is swallowed, leaving the suite green and unstubbed."
        )


def renderable_theme(root: Path, name: str) -> Path:
    """A minimal theme the real renderer draws: a solid 320x320 ``00.png``."""
    from PySide6.QtGui import QColor, QImage

    theme = root / name
    theme.mkdir(parents=True)
    (theme / "trcc.json").write_text(
        '{"name": "%s", "width": 320, "height": 320, "elements": []}' % name,
        encoding="utf-8")
    img = QImage(320, 320, QImage.Format.Format_RGB888)
    img.fill(QColor(0, 64, 128))
    assert img.save(str(theme / "00.png"))
    return theme


def show_a_theme(app: Any, key: str) -> None:
    """Give connected panel *key* an active theme -- what every real panel has.

    A background (``PlayVideo`` / ``SetBackground``) is the background OF a
    theme.  On a panel with none they used to answer "playing" and draw
    nothing; now they show the saved theme first, or refuse (P4c).  Tests
    about decode, cursors or events set the panel up the realistic way with
    this, instead of leaning on that old false success.  In-memory: nothing
    is read from its folder.
    """
    from trcc.core.models import Theme

    resolution = app.devices[key].profile.resolution
    app.active_themes[key] = Theme(path=Path("/nonexistent/test-theme"),
                                   name="Test", resolution=resolution)


def loopback_client(api: Any) -> Any:
    """A FastAPI ``TestClient`` that arrives the way ``trcc api`` is reached.

    ``TestClient`` sends ``Host: testserver``, and a token-less server refuses
    any Host that is not loopback (``ui/api/_shared.is_loopback_client``) — the
    refusal that stops a DNS-rebinding page.  So the suite reaches the API as
    a loopback client, like every real local caller.

    ``base_url`` covers HTTP only: Starlette's WebSocket handshake hardcodes
    ``Host: testserver`` whatever the base URL says (measured), so the
    handshake gets its Host set explicitly.
    """
    from fastapi.testclient import TestClient

    class _Loopback(TestClient):
        def websocket_connect(self, url: str, *args: Any, **kwargs: Any) -> Any:
            kwargs["headers"] = {"host": "127.0.0.1", **(kwargs.get("headers") or {})}
            return super().websocket_connect(url, *args, **kwargs)

    return _Loopback(api, base_url="http://127.0.0.1")


@pytest.fixture(autouse=True)
def _stub_data_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test downloads theme archives over the network.

    Both ``DiscoverDevices`` and (now) ``ConnectDevice`` call
    ``DataInstallService.ensure_all``, which would otherwise run the real
    ``UrllibHttpFetcher``.  Stub it at the class so every test is offline-safe;
    tests that assert on the call replace ``app.data_install`` locally.

    Function-scoped, so "every test" is literally true and no more: work done
    in a module- or session-scoped fixture's SETUP runs before this exists.
    See "The scope trap" above — that gap really did ship.  The hermetic
    guard is the session-scoped backstop.
    """
    from trcc.services.data_install import DataInstallService, EnsureDataResult

    def _noop(
        _self: object, resolution: tuple[int, int],
        variant: str = "", mask_variant: str = "",
    ) -> EnsureDataResult:
        # Signature MUST track ``DataInstallService.ensure_all``.  It gained
        # ``variant`` / ``mask_variant`` with the per-SKU artwork libraries
        # (0709ad5f) and this stub did not, so every call raised TypeError,
        # ``data_install_runner`` swallowed it, and the suite stayed green
        # while the stub stubbed nothing.
        del variant, mask_variant
        return EnsureDataResult(
            resolution=resolution, themes_ok=True, web_ok=True, masks_ok=True,
        )

    assert_stub_matches(DataInstallService.ensure_all, _noop)
    monkeypatch.setattr(DataInstallService, "ensure_all", _noop)

    # ...and keep the install SYNCHRONOUS under test.  Production runs it on a
    # daemon worker so the GUI's startup never waits on ~30 MB of archives
    # (#275); a background thread in the suite would make every assertion on
    # installed data a race.  Same shape as SyncSendScheduler.  App imports
    # ThreadDataInstallRunner lazily inside __init__, so patching the module
    # attribute here reaches every App built after this fixture runs.
    from trcc.adapters.infra import data_install_runner

    monkeypatch.setattr(
        data_install_runner, "ThreadDataInstallRunner",
        data_install_runner.SyncDataInstallRunner,
    )


@pytest.fixture(scope="session", autouse=True)
def _qapplication() -> Iterator[object]:
    """One full QApplication per session (per xdist worker), made BEFORE any test.

    ``QtRenderer._ensure_qt_app`` creates a bare ``QGuiApplication`` when no app
    exists — fine for offscreen QPainter rendering, but a ``QGuiApplication``
    cannot host ``QWidget``s and Qt forbids a second app instance.  So if a
    renderer-building test ran before a GUI-panel test in the same worker, the
    panel's QWidget construction ABORTED ("Cannot create a QWidget without
    QApplication") — an order-dependent flake under ``pytest -n`` (xdist).

    Creating the QApplication first (idempotent) removes the ordering
    dependency: every test shares one QApplication, which also satisfies
    offscreen rendering (QApplication is-a QGuiApplication).
    """
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
    # Session end: GUI tests build widgets/timers parented to this long-lived
    # QApplication; left in place they're destroyed during interpreter
    # finalization — where a still-running daemon thread (``MetricsLoop`` /
    # ``LedAnimationLoop`` / hotplug from an App a fixture didn't close) makes
    # the destroy land off the main thread, tripping Qt's
    # ``QObject::killTimer: Timers cannot be stopped from another thread``.
    # Destroying them HERE — on the main thread, before finalization — kills
    # their timers on the owning thread, silently and deterministically.
    for w in list(QApplication.topLevelWidgets()):
        w.deleteLater()
    QApplication.processEvents()
    import gc
    gc.collect()
    QApplication.processEvents()
    # No quit() — other Qt tests share this process; tearing down breaks them.


@pytest.fixture(autouse=True)
def _release_trcc_singleton() -> Iterator[None]:
    """Release the ``TRCCApp`` process-singleton after each test.

    ``TRCCApp.__new__`` enforces one instance per process; production releases
    it in ``closeEvent``, which tests don't trigger.  So a test that builds a
    ``TRCCApp`` leaves ``_instance`` set and the NEXT one in the same xdist
    worker hits 'TRCCApp is a singleton'.  Reset it here (and delete the window
    on the main thread) so every test starts clean.  Guarded on the module
    already being imported, so non-GUI tests pay nothing — no forced import.
    """
    yield
    import sys
    mod = sys.modules.get("trcc.ui.gui.trcc_app")
    if mod is None:
        return
    inst = mod.TRCCApp._instance
    if inst is None:
        return
    inst.deleteLater()
    mod.TRCCApp._instance = None
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()


# =========================================================================
# CLI fixtures — typer.testing.CliRunner + _ctx App override
# =========================================================================
#
# Moved here from test_cli_commands.py so future per-command test files
# (test_cli_display.py, test_cli_led.py, …) consume them directly.
# The fixture is the foundation; per-file tests are the example.


@pytest.fixture
def cli_runner():
    """typer.testing.CliRunner — captures stdout + exit codes."""
    from typer.testing import CliRunner

    return CliRunner()


class _CliRenderer(Renderer):
    """Stand-in for QtRenderer used by CLI command bodies.

    CLI rarely renders anything itself, but ``display color`` /
    ``display boot-anim`` / etc. exercise the DisplayService which
    needs *some* renderer.  This one short-circuits every method to
    a trivial result so tests stay headless.

    A real ``Renderer`` subclass (not a duck type) so it inherits the
    port's concrete defaults — ``list_fonts`` → ``[]`` etc. — and any
    future port method automatically, instead of breaking when one lands.
    """

    def create_surface(self, width, height, color=None):
        return _Surface(width, height)

    def open_image(self, path):
        return _Surface(100, 100)

    def surface_size(self, surface):
        return (surface.w, surface.h)

    def surface_nbytes(self, surface):
        return surface.w * surface.h * 4

    def composite(self, base, overlay, position, mask=None):
        return base

    def resize(self, surface, width, height):
        return _Surface(width, height)

    def rotate(self, surface, degrees):
        return surface

    def apply_brightness(self, surface, percent):
        return surface

    def draw_text(self, surface, x, y, text, color, size,
                  bold=False, italic=False, family=""):
        pass

    def encode_rgb565(self, surface, byte_order=">"):
        return b"\x00\x00" * (surface.w * surface.h)

    def encode_jpeg(self, surface, quality=95, max_size=0):
        return b""

    def from_raw_rgb24(self, frame):
        return _Surface(100, 100)

    from_raw_rgba = from_raw_rgb24

    def decode_image(self, data):
        return _Surface(100, 100)


class _Surface:
    def __init__(self, w: int = 100, h: int = 100) -> None:
        self.w, self.h = w, h


@pytest.fixture(autouse=False)
def cli_app(fake_platform):
    """Pre-wire the CLI's lru_cached App so every command body runs
    against FakePlatform + a smoke renderer.

    Not autouse — tests that don't touch the CLI shouldn't pay the
    fixture cost.  The CLI test files opt in.
    """
    from trcc.ui.cli import _ctx

    _ctx.set_platform(fake_platform)
    _ctx.set_renderer(_CliRenderer())
    yield _ctx.compose_app()
    _reset_cli_ctx()


def _reset_cli_ctx() -> None:
    """Forget the CLI's cached App and its overrides -- a fresh process."""
    import sys

    if "trcc.ui.cli._ctx" not in sys.modules:   # never imported: nothing cached
        return
    from trcc.ui.cli import _ctx

    _ctx.get_app.cache_clear()
    _ctx.compose_app.cache_clear()
    _ctx._platform_override = None
    _ctx._renderer_override = None


@pytest.fixture(autouse=True)
def _cli_app_never_outlives_its_test() -> Iterator[None]:
    """The CLI caches ONE App per process (``_ctx.compose_app``), and three
    fixtures filled it without clearing it.  The next test on that worker then
    got their App: ``test_status_and_kill_through_a_ui_never_start_an_app``
    failed whenever one ran before it, which a new test FILE decided by
    reshuffling the workers (2026-09-30).  Reset after every test, so no
    fixture has to remember to."""
    yield
    _reset_cli_ctx()


# =========================================================================
# A log record that cannot be written fails the test it happened in
# =========================================================================

@pytest.fixture(autouse=True)
def _fresh_once_only_log_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with nothing reported yet.

    ``recurring_warning`` / ``recurring_failure`` log a message once per
    PROCESS; a worker runs many tests, so without this a warning another test
    already triggered would be silent here -- an order-dependent pass or fail.
    """
    from trcc.core import logs
    monkeypatch.setattr(logs, "_REPORTED", set())


@pytest.fixture(autouse=True)
def _no_logging_error_in_a_test(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Fail the test during which a handler could not write a record.

    ``logging`` does not raise when a handler fails -- it prints
    ``--- Logging error ---`` to stderr and carries on.  One such report, for
    ``[%s] %s failed: %s``, appeared in one full run of about twelve on
    2026-09-29 and never in CI: a stray line that named no test, so nothing
    could be done with it.  This names it.

    Defined BEFORE ``_logging_state_is_not_global`` and the thread guard, so
    it is set up first and torn down LAST: its check covers their teardown too
    -- the thread guard's ``App.close`` and the logging restore -- which is
    where the suspect lives.  The original ``handleError`` still runs, so the
    stderr report is kept.

    A test that drives a handler into ``handleError`` ON PURPOSE is marked
    ``expects_logging_error`` -- and must then produce one, so a marker left
    behind after the behaviour changes fails instead of hiding nothing.
    """
    import sys
    import threading

    errors: list[str] = []
    real = logging.Handler.handleError

    def _record(self: logging.Handler, record: logging.LogRecord) -> None:
        exc = sys.exc_info()[1]
        try:
            text = record.getMessage()
        except Exception:                   # the failure may BE the formatting
            text = f"{record.msg!r} % {record.args!r}"
        errors.append(
            f"{type(self).__name__} could not write {text!r} (logged at "
            f"{record.pathname}:{record.lineno} on thread "
            f"{threading.current_thread().name!r}): "
            f"{type(exc).__name__}: {exc}")
        real(self, record)

    monkeypatch.setattr(logging.Handler, "handleError", _record)
    yield
    expected = request.node.get_closest_marker("expects_logging_error")
    if expected is not None and not errors:
        pytest.fail("marked expects_logging_error, but no log record failed "
                    "to write -- remove the marker", pytrace=False)
    if errors and expected is None:
        pytest.fail("a log record could not be written during this test:\n  "
                    + "\n  ".join(errors), pytrace=False)


# =========================================================================
# Global logging state — restored around every test
# =========================================================================

@pytest.fixture(autouse=True)
def _logging_state_is_not_global() -> Iterator[None]:
    """Undo what a test does to the ROOT logger, because it is shared.

    ``configure_logging`` sets the root level, sets the per-frame family's
    level, and attaches three handlers -- and nothing put it back.  Two things
    call it during the suite: ``test_diagnostics`` directly (16 times), and
    EVERY CLI test that invokes a real command, because the Typer root callback
    configures logging (measured: one ``CliRunner().invoke`` leaves root at
    DEBUG with 3 handlers).  That is 125 invocations across five files.

    Any test scheduled after one of those in the same xdist worker inherited
    DEBUG, which is not hypothetical: it made
    ``test_a_vanished_pin_warns_ONCE_across_many_polls`` and its neighbour fail
    roughly one run in two, because an INFO line they did not expect became
    visible to ``caplog``.  Those two were hardened in `cb524768`; this closes
    the vector so the next victim never appears.

    Handlers a test opened are CLOSED, not merely detached: ``configure_logging``
    drops its own tagged handlers without closing them, so a suite that
    reconfigures 141 times leaks that many file descriptors.
    """
    from trcc.adapters.infra.logging import _HANDLER_TAG
    from trcc.core.logs import PER_FRAME_ROOT

    root = logging.getLogger()
    frame = logging.getLogger(PER_FRAME_ROOT)
    before = (root.level, frame.level, list(root.handlers))
    try:
        yield
    finally:
        for handler in root.handlers:
            if handler not in before[2] and getattr(handler, _HANDLER_TAG, False):
                handler.close()
        root.handlers[:] = before[2]
        root.setLevel(before[0])
        frame.setLevel(before[1])


# =========================================================================
# Background threads — a test that starts one stops it
# =========================================================================

#: Thread names this project starts (``trcc-send-<key>``, ``trcc-video``,
#: ``trcc-metrics``, ``trcc-ipc-events``, ...) plus the sensor poller.  Threads
#: a library starts (``AnyIO worker thread`` under FastAPI's TestClient) are
#: not ours to stop and are not checked.
_OUR_THREADS = ("trcc-", "sensor-poll")


@pytest.fixture(autouse=True)
def _no_real_microphone_in_a_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse the real ``AudioCapture.start`` -- name the test instead of crashing.

    A real one opens a PortAudio stream whose callback runs on a native
    thread and outlives the App; the process later dies with ``Fatal Python
    error: Illegal instruction`` in whichever test happens to be running.
    That has now happened TWICE: 2026-09-23 (a screencast test), and
    2026-09-26, when auto-connect let ``SaveTheme``'s reload of a screencast
    theme reach ``_sync_audio`` in ``test_theme_persistence``.  The
    :class:`FakeMic` docstring asked every author to remember; this does not
    ask.  Pass ``App(audio=FakeMic())`` in a test that turns screencast
    audio on.
    """
    from trcc.services.audio import AudioCapture

    def _refuse(self: AudioCapture) -> bool:
        raise AssertionError(
            "a test started the REAL microphone (AudioCapture.start) -- its "
            "PortAudio callback outlives the test and kills the worker later. "
            "Pass App(audio=conftest.FakeMic()) in this test.")

    monkeypatch.setattr(AudioCapture, "start", _refuse)


#: What the App is BUILT with -- each one a constructor argument, or made from
#: the platform (``FakePlatform.http``) -- and so never swapped once it exists.
#: Its own collaborators hold what it was built with (``PreviewBackfill`` the
#: cloud service, ``QuickstartService`` the diagnostics, the default runner the
#: data install), so rebinding the field after construction split the App in
#: two.  27 test lines did that until 2026-11-29.
_APP_BUILT_WITH = frozenset({
    "cloud_themes", "data_install", "data_install_runner", "diagnostics",
    "github_releases", "video_export_runner", "audio",
})


def _fixed_once_built(monkeypatch: pytest.MonkeyPatch, cls: type,
                      names: frozenset[str], instead: str) -> None:
    """Refuse rebinding *names* on a *cls* whose ``__init__`` has returned.

    The writes ``__init__`` itself makes pass; so does every other attribute.
    ``monkeypatch.setattr(obj, name, ...)`` goes through ``__setattr__`` too.
    """
    import weakref

    finished: weakref.WeakSet[Any] = weakref.WeakSet()
    init: Callable[..., None] = cls.__init__
    plain_setattr: Callable[..., None] = cls.__setattr__

    def tracking_init(self: Any, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        finished.add(self)

    def guarded_setattr(self: Any, name: str, value: Any) -> None:
        if name in names and self in finished:
            raise AssertionError(
                f"a test rebound {cls.__name__}.{name} after construction; "
                f"{instead}")
        plain_setattr(self, name, value)

    monkeypatch.setattr(cls, "__init__", tracking_init)
    monkeypatch.setattr(cls, "__setattr__", guarded_setattr)


@pytest.fixture(autouse=True)
def _what_the_app_is_built_with_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test hands the App what it is built with; it never swaps it after.

    Gated, not remembered: the inventory reached zero on 2026-11-29, and this
    keeps it there.  The ``dispatch`` spies are not in the list -- they wrap a
    method, and nothing holds the App's ``dispatch`` by identity.
    """
    from trcc.app import App
    from trcc.module_catalog import ModuleCatalog

    _fixed_once_built(
        monkeypatch, App, _APP_BUILT_WITH,
        "pass it to App(...) -- audio=conftest.FakeMic(), data_install=, "
        "diagnostics=, video_tool= -- or give the platform what the App "
        "builds it from (fake_platform.http = FakeHttp(...)).")
    _fixed_once_built(
        monkeypatch, ModuleCatalog, frozenset({"modules"}),
        "pass the modules to App(modules={...}).")


@pytest.fixture(autouse=True)
def _no_background_thread_outlives_its_test(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Close every App a test built, then fail if its threads still run.

    Measured 2026-09-25: **203 tests** left threads running -- sender workers,
    IPC event readers, and three coldplug tests that each left a WHOLE session
    (video, metrics and LED loops plus the sensor poller) alive in the worker.
    Those loops publish and render from background threads while later tests
    drive Qt on the main thread, and CI's pytest workers died with a segfault
    inside Qt's event processing -- with exactly those three sessions in the
    crash dump.  CI never failed on it, because the test step's exit code was
    ``tee``'s.

    Every App built during the test is closed here, which is what the process
    exit a real UI performs would do.  A thread that survives THAT was started
    by something the test itself must stop (an IPC client, a server), and the
    test fails naming it.
    """
    import threading
    import time

    from trcc.app import App

    built: list[App] = []
    init = App.__init__

    def recording_init(self: App, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(App, "__init__", recording_init)
    before = {t.ident for t in threading.enumerate()}
    # The REAL clock, taken now: tests script ``time.monotonic`` and their
    # patch is still in place when this teardown runs.
    clock = time.monotonic
    yield
    for app in built:
        try:
            app.close()
        except Exception:
            logging.getLogger(__name__).exception("closing a test's App raised")

    def ours() -> list[threading.Thread]:
        return [t for t in threading.enumerate()
                if t.ident not in before and t.is_alive()
                and t.name.startswith(_OUR_THREADS)]

    deadline = clock() + 2.0
    while (leaked := ours()) and clock() < deadline:
        leaked[0].join(timeout=0.1)
    assert not leaked, (
        "this test left background threads running: "
        f"{sorted(t.name for t in leaked)} -- stop what the test started "
        "(close the client / server / App) before it returns")
