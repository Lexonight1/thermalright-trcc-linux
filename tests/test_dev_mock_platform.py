"""The dev mock fleet must survive a change to the transport-opener port.

``dev/_mock_bootstrap._build_dev_platform`` overrides ONLY the USB seam --
``scan_devices`` plus the scripted ``_open_scsi`` / ``_open_bulk`` -- and
inherits ``BaseOS.open_transport`` and its Wire->opener table from the real host
platform.  That inheritance is the whole value of the dev mock (it exercises the
production dispatch rather than a copy of it) and it is also the exposure:
``open_transport`` calls ``opener(vid, pid, serial, unit)``, so an opener whose
signature drifts from the port is a ``TypeError`` on **every** connect.

It drifted.  #287 step 4 (``10c383c1``) added ``unit`` to the openers, taught
``tests/mock_platform.py`` about it, and missed these two.  Every dev harness --
``mock_gui``, ``mock_cli``, ``mock_api``, ``mock`` -- died on ``ConnectDevice``
with ``_open_scsi() takes from 3 to 4 positional arguments but 5 were given``,
while the suite stayed green at 27,161, because **no test had ever built a
``DevMockPlatform``**.  The tests import helper FUNCTIONS from that module
(``variant_resolution``, ``NO_PANEL``, ``_specs_from_report``) and nothing else,
so the class the harnesses actually run on was unmeasured.

That matters more than a broken script: ``dev/mock_gui.py`` is the tool
``CLAUDE.md`` makes mandatory after every refactor ("run the real app and
``dev/mock_gui.py``"), and the multi-device mock is how #136 / #137 / widescreen
panels are verified without hardware.  A silently dead harness is a verification
step that reports success by not running.

These DRIVE the seam rather than inspect it -- ``open_transport`` is called the
way the app calls it, so any future parameter the port gains is caught by the
same TypeError, with no list here to keep in sync.

MUTATION CHECK -- drop ``unit`` from either scripted opener in
``dev/_mock_bootstrap.py`` and the matching test must fail with that TypeError.
Both were confirmed to fail before this file was committed.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from trcc.core.models import Wire
from trcc.core.ports import Transport

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
from _mock_bootstrap import _build_dev_platform

#: One SCSI panel and one bulk panel -- the two scripted openers.  Kept here
#: rather than read from ``dev/devices.json``, which is local and gitignored:
#: a gate that depends on an untracked file passes by skipping on CI.
_SCSI = {"type": "lcd", "name": "scsi panel", "vid": "0402", "pid": "3922",
         "pm": 32, "fbl": 100, "resolution": "320x320"}
_BULK = {"type": "lcd", "name": "bulk panel", "vid": "87ad", "pid": "70db",
         "pm": 11, "sub": 5, "resolution": "854x480"}


@pytest.mark.parametrize(
    ("spec", "wire"),
    [(_SCSI, Wire.SCSI), (_BULK, Wire.BULK)],
    ids=("scsi", "bulk"),
)
def test_the_dev_mock_opens_a_transport_the_way_the_app_does(
    spec: dict, wire: Wire,
) -> None:
    """``Connections.attach`` reaches the scripted opener through this exact call."""
    platform = _build_dev_platform([spec])
    vid, pid = int(spec["vid"], 16), int(spec["pid"], 16)

    transport = platform.open_transport(wire, vid, pid, None, "")

    assert isinstance(transport, Transport), (
        f"the dev mock's {wire.value} opener did not hand back a Transport — "
        f"every dev harness connects through this call"
    )


def test_the_dev_mock_opens_a_transport_with_the_ports_defaults() -> None:
    """The same call with the optional arguments omitted.

    ``Connections.attach`` passes all four today, but the port declares ``serial`` and
    ``unit`` optional, and a scripted opener that only works when they are
    supplied would be a mock that is stricter than the thing it stands in for.
    """
    platform = _build_dev_platform([_SCSI])

    transport = platform.open_transport(Wire.SCSI, 0x0402, 0x3922)

    assert isinstance(transport, Transport)


def test_the_dev_mock_scripts_the_hid_report_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The firmware-4.07 override transport is scripted like the other two.

    It was not a platform opener at all: ``Connections.attach`` built ``HidApiTransport``
    itself, so a dev mock whose ordinary handshake failed retried on a REAL
    hidapi handle -- to any real 0416:5302 on the developer's desk.  The USB
    opener serves it now, so scripting USB scripts the override.
    MUTATION CHECK: give the dev mock's ``_open_bulk`` a path to the real
    opener for ``hid_reports`` -> the sentinel raises.
    """
    import trcc.adapters.device.transport as transport_mod

    def real_hidapi(*a, **k):
        raise AssertionError("the dev mock built a real hidapi transport")

    monkeypatch.setattr(transport_mod, "HidApiTransport", real_hidapi)
    platform = _build_dev_platform([{
        "type": "lcd", "name": "warframe se", "vid": "0416", "pid": "5302",
        "pm": 58, "sub": 0, "bcd": "0x0407",
        "reply": "da db dc dd 00 3a 00 00"}])

    transport = platform.open_transport(Wire.HID, 0x0416, 0x5302, None, "",
                                        hid_reports=True)

    assert isinstance(transport, Transport)


@pytest.mark.parametrize("specs", [None, [{"vid": "0402", "pid": "3922",
                                            "fbl": 100}]],
                         ids=["--hardware", "fleet"])
def test_the_dev_platforms_are_stand_ins(
    monkeypatch: pytest.MonkeyPatch, specs: list[dict] | None,
) -> None:
    """Both dev platforms subclass the host's class without a key, so they are
    stand-ins whatever the shell says -- the mock harnesses used to be local
    only through ``tests.conftest`` setting TRCC_DAEMON=0, which ``--hardware``
    never imports."""
    import os

    from trcc._boot import _ENV_FLAG, _local_reason
    from trcc.adapters.system import host_platform_class

    monkeypatch.setenv(_ENV_FLAG, "1")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    platform = _build_dev_platform(specs)

    assert _local_reason(platform) == (
        f"{type(platform).__name__} is a stand-in, not this host's "
        f"{host_platform_class().__name__}")


# ── A dev or test run is offline unless asked ────────────────────────────────

_SPEC = {"vid": "87ad", "pid": "70db", "pm": 11, "sub": 5, "resolution": "854x480"}


@pytest.mark.parametrize("specs", [None, [_SPEC]], ids=["--hardware", "fleet"])
@pytest.mark.parametrize("online", [False, True])
def test_a_dev_platform_is_offline_unless_asked(
    specs: list[dict] | None, online: bool,
) -> None:
    """Every mock launch used to go online unasked: the gui's update check at
    startup and hourly, the data archives on each auto-connect, the dev
    console's prefetch of every resolution."""
    from trcc.adapters.repo.http import OfflineHttpFetcher, UrllibHttpFetcher

    fetcher = _build_dev_platform(specs, online=online).http_fetcher()

    assert type(fetcher) is (UrllibHttpFetcher if online else OfflineHttpFetcher)


@pytest.mark.parametrize("specs", [None, [_SPEC]], ids=["--hardware", "fleet"])
def test_a_dev_platform_refuses_the_real_setup(
    specs: list[dict] | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``dev/mock_cli.py system setup`` ran the host's real setup: sudo, /etc
    writes, module loads and a pip install into the dev interpreter.  Every
    one of those is stubbed to a recorder here, so even a regression is safe."""
    from types import SimpleNamespace

    from trcc.adapters.system import _elevate, linux

    touched: list[str] = []

    def recorder(name: str):
        return lambda *a, **kw: touched.append(name) or 0

    # Every name LinuxOS.setup reaches that changes the system.  setattr
    # RAISES on a name that moved, so a rename fails here instead of
    # leaving a real side effect unstubbed.
    for name in ("install_udev_rules", "install_matching_gpu_extras",
                 "install_selinux_policy"):
        monkeypatch.setattr(linux, name, recorder(name))
    monkeypatch.setattr(linux, "XdgDesktopEntry",
                        lambda: SimpleNamespace(install=recorder("desktop entry"),
                                                path="(stub)"))
    monkeypatch.setattr(_elevate, "reexec_as_root", recorder("reexec_as_root"))

    code = _build_dev_platform(specs).setup(dry_run=False)

    assert touched == [], f"the dev platform's setup reached {touched}"
    assert code != 0, "the dev platform's setup reported success"


def test_the_host_platform_stays_online() -> None:
    from trcc.adapters.repo.http import UrllibHttpFetcher
    from trcc.adapters.system import current_platform

    assert type(current_platform().http_fetcher()) is UrllibHttpFetcher


def test_an_app_on_a_mock_platform_asks_the_network_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The App built its own fetcher (``app.py``), so no platform could keep it
    offline.  Measured on a mock before the fix: 12 lookups for
    api.github.com, raw.githubusercontent.com and the czhorde mirrors.  DNS is
    recorded as well as connect -- the suite's own guard only stops connect,
    and a lookup with no network has no time limit."""
    import socket

    from tests.mock_platform import MockPlatform
    from trcc.app import App
    from trcc.core.commands import CheckForUpdate, DownloadCloudTheme

    asked: list[object] = []

    def refuse_lookup(host: object, *_a: object, **_k: object) -> object:
        asked.append(host)
        raise socket.gaierror("refused by the test")

    def refuse_connect(_sock: object, address: object) -> None:
        asked.append(address)
        raise ConnectionRefusedError("refused by the test")

    monkeypatch.setattr(socket, "getaddrinfo", refuse_lookup)
    monkeypatch.setattr(socket.socket, "connect", refuse_connect)
    app = App(MockPlatform([_SPEC], tmp_path))

    update = app.dispatch(CheckForUpdate())
    cloud = app.dispatch(DownloadCloudTheme(theme_id="a001", resolution=(854, 480)))

    assert (update.ok, cloud.ok) == (False, False)
    assert asked == []


def test_the_suite_refuses_a_dns_lookup() -> None:
    """The session guard (tests/conftest.py) stopped connect, not the lookup
    before it, so a test reaching urllib still sent a real DNS query."""
    import socket

    with pytest.raises(socket.gaierror) as refused:
        socket.getaddrinfo("example.invalid", 443)

    assert str(refused.value) == (
        "the trcc test suite is hermetic — blocked a DNS lookup of "
        "'example.invalid'.  Stub the port (HttpFetcher, DataInstallService, "
        "GithubReleases) instead of reaching the network.")



# Paths that do not exist: with the guard working they are refused by name;
# with it broken they fail to start.  A guard test must stay harmless when the
# guard is gone -- its first version named the real ``/usr/bin/dmidecode`` and
# ran it as root once per mutation run (2026-10-07).
@pytest.mark.parametrize("argv", [
    ["/nonexistent/pkexec", "/nonexistent/dmidecode", "-t", "memory"],
    ["/nonexistent/dmidecode", "-t", "memory"],
    ["/nonexistent/sudo", "/nonexistent/smartctl", "-A", "/dev/sda"],
    "/nonexistent/doas true",
])
def test_the_suite_refuses_a_privileged_command(
    argv: list[str] | str, _no_privileged_commands: list[tuple[str, str]],
) -> None:
    """One full run asked for ``pkexec dmidecode`` 263 times, as root, through
    the polkit rule we install (2026-10-07).  Refused, and recorded so the test
    that asks fails -- this one clears its own record to stay green."""
    import subprocess

    before = len(_no_privileged_commands)
    with pytest.raises(PermissionError):
        subprocess.run(argv, shell=isinstance(argv, str), check=False)

    recorded = _no_privileged_commands[before:]
    assert [command for _where, command in recorded] == [
        argv if isinstance(argv, str) else " ".join(argv)]
    del _no_privileged_commands[before:]


def test_the_suite_still_runs_ordinary_commands() -> None:
    """Whole words only: a path that merely contains "sudo" is not refused."""
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-c", "print('sudo_reexec')"],
                          capture_output=True, text=True, check=True)
    assert done.stdout == "sudo_reexec\n"


def test_mock_platform_reads_fake_sensors_unless_asked(tmp_path: Path) -> None:
    """The host's sensors are a dev tool's choice, never a test's default."""
    from .conftest import FakeCpu
    from .mock_platform import MockPlatform

    platform = MockPlatform([_SPEC], tmp_path)

    assert isinstance(platform.sensors().cpu(), FakeCpu)


@pytest.mark.parametrize("specs", [None, [_SPEC]], ids=["--hardware", "fleet"])
def test_a_dev_platforms_login_entry_is_not_the_users(
    specs: list[dict] | None,
) -> None:
    """The host's adapter wrote the user's REAL ~/.config/autostart entry,
    and the gui enables or refreshes it on launch -- so a dev run with a
    fresh dev/.trcc switched the user's autostart back on.

    MUTATION CHECK: drop the mixin from a dev class and its entry is the
    user's.
    """
    from _mock_bootstrap import DEV_TRCC

    platform = _build_dev_platform(specs)

    assert Path(platform.autostart().entry_location()).is_relative_to(DEV_TRCC)


def test_a_mock_fleet_lights_only_its_own_ram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The RAM follower writes to ``platform.smbuses``.  Inherited from the
    host, a mock run with "RAM follows" on would light the dev box's own
    memory, so the fleet scripts its sticks.  The host's opener is a tripwire
    here: a fleet that reached for the real bus fails without touching it.

    MUTATION CHECK -- delete ``DevMockPlatform.smbuses`` and this fails on the
    tripwire (Linux) or on the base port's refusal (any other host).
    """
    from trcc.adapters.system import linux
    from trcc.modules.rgb import adapters as rgb
    from trcc.modules.rgb.adapters.openrgb import OpenRgbMirror
    from trcc.modules.rgb.core.models import RgbFollowMode

    def tripwire(number: int) -> None:
        raise AssertionError(f"the mock opened the REAL /dev/i2c-{number}")

    monkeypatch.setattr(linux, "LinuxSmBus", tripwire)
    monkeypatch.setattr(linux, "find_smbus", lambda: (3,))
    platform: Any = _build_dev_platform([_SCSI])

    def no_board() -> Any:
        raise AssertionError("RAM following never asks for the board")

    mirror = rgb.make_mirror(RgbFollowMode.RAM, "", 0, smbuses=platform.smbuses,
                             board=no_board,
                             openrgb=platform.substitute(OpenRgbMirror))
    sticks = mirror.devices()
    for stick in sticks:
        mirror.show(stick, [(0, 255, 0)])
    assert [d.name for d in sticks] == [
        "Corsair Vengeance RGB DDR5 (i2c-3 0x19)",
        "Corsair Vengeance RGB DDR5 (i2c-3 0x1b)"]
    assert all(chip.blocks for chip in platform.ram.chips.values())


def test_a_mock_fleet_reaches_no_openrgb() -> None:
    """Inherited from the host, the fleet's Find would list a real OpenRGB
    running on this machine.  ``--hardware`` keeps the real client.

    MUTATION CHECK: return ``cls`` for every class in ``stand_in``."""
    from trcc.modules.rgb.adapters.openrgb import OpenRgbMirror

    fleet: Any = _build_dev_platform([_SPEC])
    with pytest.raises(OSError, match=r"^no OpenRGB client on a stand-in platform "
                                      r"\(127\.0\.0\.1:6742\)$"):
        fleet.substitute(OpenRgbMirror)("127.0.0.1", 6742)
    assert _build_dev_platform(None).substitute(OpenRgbMirror) is OpenRgbMirror


_WITHOUT_THE_VISUALIZER = """
import importlib.abc, sys

class Absent(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "trcc.modules.visualizer" or name.startswith("trcc.modules.visualizer."):
            raise ModuleNotFoundError(name)
        return None

sys.meta_path.insert(0, Absent())
import tests.mock_platform as mock
print(mock.scripted_milkdrop())
"""


def test_the_mock_loads_on_a_trcc_without_the_audio_visualizer() -> None:
    """Every build since 9.12.0 leaves the Audio Visualizer out, and the
    mock -- every dev harness and drive -- must load there too.  It used to
    import the add-on at load.  Its own process: an import cannot be undone.
    MUTATION CHECK: import MilkdropVisual at the top of tests/mock_platform.py."""
    import subprocess

    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-c", _WITHOUT_THE_VISUALIZER],
                            cwd=repo, capture_output=True, text=True, timeout=120,
                            env={**__import__("os").environ, "PYTHONPATH": f"{repo}/src:{repo}",
                                 "QT_QPA_PLATFORM": "offscreen"})
    assert (result.returncode, result.stdout.strip()) == (0, "None"), result.stderr[-2000:]


def test_milkdrop_is_scripted_once_the_add_on_is_there() -> None:
    """Present, the add-on's MilkDrop is replaced -- and the SAME stand-in
    every time, so the App sees one class.  MUTATION CHECK: drop the cache."""
    from tests.mock_platform import scripted, scripted_milkdrop
    from trcc.modules.visualizer.adapters.projectm import MilkdropVisual

    stand_in = scripted_milkdrop()
    assert stand_in is not None and stand_in.__base__ is MilkdropVisual
    assert (scripted(MilkdropVisual), scripted_milkdrop()) == (stand_in, stand_in)
