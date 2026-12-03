"""The release's dependency check says "unverified", never a false STALE.

Release step 3 runs ``dev/tools/check_program_deps.py`` against the live
package indexes, and a STALE row blocks the release.  A network error read as
"package absent": one failed request to Fedora's mdapi on 2026-10-09 produced
a STALE row for a package Fedora 44 ships, and forcing mdapi to fail produced
four.  Deliberately optional deps (recorded with their reasons) also came back
as GAPs on every run, so the output always said "N claims need attention".
All offline: the network is faked.
"""
from __future__ import annotations

import io
import sys
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev" / "tools"))
import check_program_deps as deps


def _network_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(*a, **k):
        raise urllib.error.URLError("timed out")
    monkeypatch.setattr(deps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(deps.time, "sleep", lambda s: None)


def test_a_network_error_is_unreachable_not_absent(monkeypatch) -> None:
    """MUTATION CHECK: return None on a URLError again -> fails."""
    _network_down(monkeypatch)

    with pytest.raises(deps.Unreachable):
        deps.in_fedora("python3-python-multipart")


def test_a_404_is_still_absent(monkeypatch) -> None:
    def urlopen(url, *a, **k):
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b""))
    monkeypatch.setattr(deps.urllib.request, "urlopen", urlopen)

    assert deps.in_fedora("no-such-package") is None


def test_mdapi_says_absent_with_a_400(monkeypatch) -> None:
    """Measured: mdapi answers ``400 Bad Request`` for ANY package it does
    not have (python3-nvidia-ml-py, no-such-package-xyz), 200 for one it has."""
    def urlopen(url, *a, **k):
        raise urllib.error.HTTPError(url, 400, "Bad Request", Message(), io.BytesIO(b""))
    monkeypatch.setattr(deps.urllib.request, "urlopen", urlopen)

    assert deps.in_fedora("python3-nvidia-ml-py") is None


#: ``check()`` reads pyproject with ``tomllib``, which is 3.11+.  The tool
#: runs on 3.12 (the dev gate); importing it works on 3.10, these two do not.
#: e9eae2f2 fixed the import and left these, hidden by a cancelled CI run.
needs_tomllib = pytest.mark.skipif(sys.version_info < (3, 11),
                                   reason="tomllib is Python 3.11+")


@needs_tomllib
def test_an_unreachable_index_makes_no_stale_row(monkeypatch, capsys) -> None:
    _network_down(monkeypatch)

    findings = deps.check()

    assert [f for f in findings if f.severity == "STALE"] == []
    assert {f.severity for f in findings} == {"UNVERIFIED"}


@needs_tomllib
def test_a_deliberately_optional_dep_is_not_a_gap(monkeypatch, capsys) -> None:
    """Every index answers "present"; the optional deps stay quiet."""
    for probe in ("in_arch", "in_fedora", "in_ubuntu", "in_debian"):
        monkeypatch.setattr(deps, probe, lambda pkg: "present")
    monkeypatch.setattr(deps, "fedora_provides_module", lambda module: [])

    gaps = {f.dep for f in deps.check() if f.severity == "GAP"}

    assert gaps & set(deps.DELIBERATELY_OPTIONAL) == set()


@pytest.mark.parametrize(("hint", "packages"), [
    ("sudo apt install python3-dbus python3-gi", ["python3-dbus", "python3-gi"]),
    ("sudo pacman -S libusb", ["libusb"]),
    ("sudo xbps-install python3-hidapi", ["python3-hidapi"]),
    ("sudo apk add py3-dbus py3-gobject3", ["py3-dbus", "py3-gobject3"]),
    ("nix-env -iA nixpkgs.lm_sensors", ["lm_sensors"]),
    ("rpm-ostree install python3-gobject && systemctl reboot", ["python3-gobject"]),
    ("install libusb-1.0 with your package manager", []),
    ("reinstall TRCC -- the installer and the trcc-linux package both bring "
     "libusb (libusb-package)", []),
    ("libusb is part of FreeBSD's base system (libusb(3)) -- restore the base "
     "system's libraries", []),
    ("pip install nvidia-ml-py", []),
])
def test_a_hint_names_every_package_after_its_install_verb(
        hint: str, packages: list[str]) -> None:
    """A library hint can name two packages, and reading only the last word
    checked one of them (2026-12-03).  rpm-ostree's line ends in "systemctl
    reboot", which is no package."""
    assert deps.packages_from_hint(hint) == packages


def test_every_hint_the_app_prints_has_a_check() -> None:
    """A new ``software_install_hint("x")`` must land in one of the two
    tables, or nothing ever checks what that line tells a user to install.
    MUTATION CHECK: drop "libusb" from _HINT_PACKAGES and this names it."""
    covered = set(deps._HINT_BINARIES) | deps._HINT_PACKAGES
    assert sorted(deps.hint_keys_in_source() - covered) == []


def test_an_index_that_does_not_answer_makes_no_stale_hint(monkeypatch, capsys) -> None:
    """packages.debian.org answered "503 Backend fetch failed" on 2026-12-03 and
    five working Debian hints came back STALE -- a STALE row blocks a release.
    MUTATION CHECK: give _get back its old ``except ...: return None`` and the
    Debian rows read STALE again."""
    _network_down(monkeypatch)
    debian = [(name, os_obj) for name, os_obj in deps._os_instances()
              if name == "AptLinux"]
    monkeypatch.setattr(deps, "_os_instances", lambda: debian)
    findings = deps.check_package_hints()
    assert sorted((f.severity, f.dep) for f in findings) == [
        ("UNVERIFIED", "AptLinux/dbus-gi"),
        ("UNVERIFIED", "AptLinux/hidapi"),
        ("UNVERIFIED", "AptLinux/libusb"),
    ]
