"""The oldest macOS every binary in an app (or folder) declares it needs.

Usage:
    python dev/tools/macho_minos.py dist/TRCC.app --max 15.0

Reads each Mach-O's LC_BUILD_VERSION (or the older LC_VERSION_MIN_MACOSX) --
``minos``, the macOS the binary was built for -- from every slice of a fat
file.  With ``--max`` it exits 1 when any binary asks for a newer macOS, so
``macos.yml`` fails the build instead of shipping an app a user's Mac may
refuse.

Why it exists (2026-12-02/03): the docs claimed "macOS 11+" with nothing
behind it, and the 9.12.4 DMGs, read this way, carried 31 binaries built for
macOS 26 -- PyPI's PySide6 6.12 (its wheel TAG says 14.0; the binaries say
26.0) and Homebrew's libraries from a macOS 26 build machine.  A label is
prose; this reads the bytes.  Pure Python, no macOS needed: it runs on the
release box too, against a downloaded DMG's contents.
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

_FAT = {0xCAFEBABE: (">I", 20), 0xCAFEBABF: (">Q", 32)}      # magic -> offset field, arch size
_THIN = {0xFEEDFACF: (">", 32), 0xCFFAEDFE: ("<", 32),       # 64-bit: big / little endian
         0xFEEDFACE: (">", 28), 0xCEFAEDFE: ("<", 28)}       # 32-bit
_LC_BUILD_VERSION = 0x32
_LC_VERSION_MIN_MACOSX = 0x24


def version(encoded: int) -> tuple[int, int]:
    """A Mach-O version word (xxxx.yy.zz in nibbles) as (major, minor)."""
    return encoded >> 16, (encoded >> 8) & 0xFF


def _slice_minos(data: bytes, offset: int) -> tuple[int, int] | None:
    """The minos one thin Mach-O at *offset* records, or None if it records none."""
    magic = struct.unpack_from(">I", data, offset)[0]
    if magic not in _THIN:
        return None
    endian, header = _THIN[magic]
    ncmds = struct.unpack_from(endian + "I", data, offset + 16)[0]
    at = offset + header
    for _ in range(ncmds):
        cmd, size = struct.unpack_from(endian + "II", data, at)
        if cmd == _LC_BUILD_VERSION:          # platform, minos, sdk
            return version(struct.unpack_from(endian + "I", data, at + 12)[0])
        if cmd == _LC_VERSION_MIN_MACOSX:     # version, sdk
            return version(struct.unpack_from(endian + "I", data, at + 8)[0])
        at += size
    return None


def minos(data: bytes) -> tuple[int, int] | None:
    """The newest minos any slice of this file needs; None if not a Mach-O."""
    if len(data) < 8:
        return None
    magic = struct.unpack_from(">I", data, 0)[0]
    if magic in _FAT:
        field, size = _FAT[magic]
        count = struct.unpack_from(">I", data, 4)[0]
        found = [_slice_minos(data, struct.unpack_from(field, data, 8 + i * size + 8)[0])
                 for i in range(count)]
        known = [v for v in found if v is not None]
        return max(known) if known else None
    return _slice_minos(data, 0)


def scan(root: Path) -> dict[Path, tuple[int, int]]:
    """Every Mach-O under *root* (links not followed) and the macOS it needs."""
    out: dict[Path, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            found = minos(path.read_bytes())
        except (OSError, struct.error):
            continue                          # unreadable or truncated: not a binary we ship
        if found is not None:
            out[path] = found
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("root", type=Path, help="an .app bundle or any folder")
    parser.add_argument("--max", help="fail if any binary needs a newer macOS, e.g. 15.0")
    args = parser.parse_args()
    found = scan(args.root)
    if not found:
        print(f"no Mach-O binaries under {args.root}")
        return 1
    newest = max(found.values())
    by_version: dict[tuple[int, int], int] = {}
    for need in found.values():
        by_version[need] = by_version.get(need, 0) + 1
    for need, count in sorted(by_version.items()):
        print(f"  macOS {need[0]}.{need[1]:<3} {count:4} binaries")
    print(f"{len(found)} binaries; the newest macOS any needs: {newest[0]}.{newest[1]}")
    if args.max is None:
        return 0
    limit = tuple(int(part) for part in args.max.split(".")[:2])
    too_new = sorted((p, v) for p, v in found.items() if v > limit)
    for path, need in too_new:
        print(f"  TOO NEW  macOS {need[0]}.{need[1]}  {path.relative_to(args.root)}")
    if too_new:
        print(f"FAIL: {len(too_new)} binaries need a macOS newer than {args.max}")
        return 1
    print(f"OK: every binary runs on macOS {args.max} or newer, by what it declares")
    return 0


if __name__ == "__main__":
    sys.exit(main())
