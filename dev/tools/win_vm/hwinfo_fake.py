"""ADMIN, Windows: publish the shared memory HWiNFO would -- a stand-in for it.

    python hwinfo_fake.py [SECONDS]          # default 900

TRCC reads HWiNFO through one named block, ``Global\\HWiNFO_SENS_SM2``.  A VM
has no memory modules and no real GPU, so real HWiNFO there publishes none of
the rows #344 is about.  This publishes them: the reporter's rows (Ryzen 7
9800X3D, RTX 5070 Ti, two DDR5 modules) with his readings, encoded by TRCC's
own ``encode_mmf`` -- the inverse of the parser, so the layout is written once.
TRCC then reads it through the real Windows calls (``OpenFileMappingW``).

What it proves: opening, parsing, discovery, the sensor list and the picker
on real Windows.  What it cannot: that real HWiNFO spells its rows the way
the reporter quoted them -- only his machine shows that.

Admin, because creating a ``Global\\`` object needs SeCreateGlobalPrivilege.
The block grants Everyone read, as HWiNFO's does: HWiNFO runs elevated and a
normal TRCC reads it (his report), which a default descriptor from an
elevated process would refuse -- and then this would test the wrong thing.

Run from a tree holding ``src`` (PYTHONPATH), as hwinfo_fake.ps1 does.
"""
from __future__ import annotations

import ctypes
import sys
import time

if sys.platform != "win32":
    sys.exit("hwinfo_fake: Windows only -- run it in the VM (hwinfo_fake.ps1)")

from ctypes import wintypes

from trcc.adapters.sensors._hwinfo import _MMF_NAME, TYPE_TEMP, encode_mmf

#: The reporter's machine (#344).  Rows: CPU, GPU, then his two modules.
ROWS = ["CPU [#0]: AMD Ryzen 7 9800X3D",
        "GPU [#0]: NVIDIA GeForce RTX 5070 Ti",
        "DDR5 DIMM [#1]", "DDR5 DIMM [#3]"]
ENTRIES = [
    (TYPE_TEMP, 0, "CPU (Tctl/Tdie)", 63.6),
    (TYPE_TEMP, 1, "GPU Temperature", 34.0),
    (TYPE_TEMP, 1, "GPU Memory Junction Temperature", 46.0),
    (TYPE_TEMP, 1, "GPU Hot Spot Temperature", 44.0),
    (TYPE_TEMP, 2, "SPD Hub Temperature", 42.8),
    (TYPE_TEMP, 3, "SPD Hub Temperature", 41.2),
]

#: SYSTEM and Administrators full access, Everyone read -- HWiNFO's effect.
_SDDL = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GR;;;WD)"
_PAGE_READWRITE = 0x04
_FILE_MAP_ALL_ACCESS = 0xF001F
_SDDL_REVISION_1 = 1


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


def publish(block: bytes, seconds: int) -> None:
    """Create the named block, write *block* into it, hold it *seconds*."""
    assert sys.platform == "win32"      # narrows ctypes' Windows names for pyright
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    descriptor = wintypes.LPVOID()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            _SDDL, _SDDL_REVISION_1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    attrs = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
    kernel32.CreateFileMappingW.restype = wintypes.HANDLE
    kernel32.CreateFileMappingW.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.LPCWSTR]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    handle = kernel32.CreateFileMappingW(
        wintypes.HANDLE(-1), ctypes.byref(attrs), _PAGE_READWRITE, 0, len(block),
        _MMF_NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    view = kernel32.MapViewOfFile(handle, _FILE_MAP_ALL_ACCESS, 0, 0, len(block))
    if not view:
        raise ctypes.WinError(ctypes.get_last_error())
    ctypes.memmove(view, block, len(block))
    print(f"published {_MMF_NAME}: {len(ROWS)} rows, {len(ENTRIES)} entries, "
          f"{len(block)} bytes -- holding {seconds} s", flush=True)
    time.sleep(seconds)
    kernel32.UnmapViewOfFile(ctypes.c_void_p(view))
    kernel32.CloseHandle(handle)
    print("released", flush=True)


def main() -> int:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 900
    publish(encode_mmf(ROWS, ENTRIES), seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
