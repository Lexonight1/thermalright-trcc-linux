"""dev/tools/macho_minos.py reads the macOS each binary needs from its bytes.

``macos.yml`` fails the build when any binary in the app asks for a newer macOS
than the floor (2026-12-03): the 9.12.4 DMGs carried 31 binaries built for
macOS 26, found only by reading them.  These build Mach-O files byte by byte,
so they run anywhere.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev" / "tools"))

import macho_minos


def _thin(major: int, minor: int = 0, *, old_command: bool = False) -> bytes:
    """A 64-bit little-endian Mach-O with one version load command."""
    encoded = (major << 16) | (minor << 8)
    if old_command:                                   # LC_VERSION_MIN_MACOSX
        command = struct.pack("<IIII", 0x24, 16, encoded, encoded)
    else:                                             # LC_BUILD_VERSION
        command = struct.pack("<IIIIII", 0x32, 24, 1, encoded, 26 << 16, 0)
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 1,
                         len(command), 0, 0)
    return header + command


def _fat(*slices: bytes) -> bytes:
    """A universal file holding *slices*, each 16-byte aligned after the table."""
    table = struct.pack(">II", 0xCAFEBABE, len(slices))
    offset = 8 + 20 * len(slices)
    body = b""
    for data in slices:
        table += struct.pack(">iiIII", 0, 0, offset + len(body), len(data), 4)
        body += data
    return table + body


@pytest.mark.parametrize(("data", "needs"), [
    (_thin(15), (15, 0)),
    (_thin(14, 4), (14, 4)),
    (_thin(11, old_command=True), (11, 0)),
    (_fat(_thin(13), _thin(26)), (26, 0)),           # the newest slice decides
    (b"#!/bin/sh\necho not a binary\n", None),
])
def test_a_binary_says_which_macos_it_needs(data: bytes, needs: tuple[int, int] | None) -> None:
    assert macho_minos.minos(data) == needs


def test_the_gate_fails_a_binary_newer_than_the_floor(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """MUTATION CHECK: compare with >= instead of > and the 15.0 binary fails too."""
    app = tmp_path / "TRCC.app" / "Contents"
    (app / "Frameworks").mkdir(parents=True)
    (app / "Frameworks" / "QtCore").write_bytes(_thin(15))
    (app / "Frameworks" / "libshiboken6.dylib").write_bytes(_thin(26))
    monkeypatch.setattr(sys, "argv", ["macho_minos", str(tmp_path / "TRCC.app"), "--max", "15.0"])
    assert macho_minos.main() == 1
    assert "TOO NEW  macOS 26.0  Contents/Frameworks/libshiboken6.dylib" in capsys.readouterr().out
    (app / "Frameworks" / "libshiboken6.dylib").write_bytes(_thin(15))
    assert macho_minos.main() == 0
