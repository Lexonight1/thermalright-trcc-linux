"""Where a shared library is, for code that loads one with ``ctypes``.

``ctypes.util.find_library`` asks ldconfig, gcc or ld.  NixOS has none of the
three, so it answers None there for a library that is installed and loads
fine by its full path -- measured in nixos/nix containers, ``LD_LIBRARY_PATH``
set or not (#336, 2026-12-21).  A package that knows where its libraries are
says so here, once, and every loader asks :func:`find`.

There were two such answers before this module, one line in the TurboJPEG
adapter and one in the doctor, each rewritten by its own step in ``flake.nix``.
The Audio Visualizer -- an add-on no package carries, so no build step can
reach its files -- needed a third, and can only be told through TRCC's core.
"""
from __future__ import annotations

import ctypes.util
import logging

log = logging.getLogger(__name__)

#: ``find_library`` name -> the library's full path, for a package that knows
#: it.  ``flake.nix`` rewrites this line to its store paths at build time
#: (``--replace-fail``: renaming it breaks that build, and
#: ``tests/test_packaging_entrypoints.py`` says so first).
PACKAGED: dict[str, str] = {}


def packaged(name: str) -> str | None:
    """The path this package wrote in for *name*, or None."""
    path = PACKAGED.get(name)
    log.debug("packaged: %s -> %s", name, path)
    return path


def find(name: str) -> str | None:
    """Where library *name* is: the packaged path, else what ``find_library``
    answers, else None."""
    path = packaged(name) or ctypes.util.find_library(name)
    log.info("find: %s -> %s", name, path)
    return path
