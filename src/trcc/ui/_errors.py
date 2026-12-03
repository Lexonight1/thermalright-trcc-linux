"""Shared, toolkit-free formatting for device errors.

Both the gui and qtgui Views render the same bus data (a failed
``ConnectResult`` or an ``ErrorOccurred`` event) through this one function,
so the wording lives once (DRY).  No Qt here — the View decides *where* to
show the string (dialog, tray balloon, status line); this decides *what* it
says: the message, plus any per-OS hints the Platform supplied.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def format_device_error(obj: Any) -> str:
    """``message`` + per-OS ``hints`` → one human string.

    Duck-typed over anything carrying ``.message`` and ``.hints`` — both
    ``ConnectResult`` and ``ErrorOccurred`` qualify.
    """
    log.debug("format_device_error: obj=%s", obj)
    message = str(getattr(obj, "message", "") or "")
    hints = list(getattr(obj, "hints", []) or [])
    if hints:
        return message + "\n" + "\n".join(hints)
    return message


def format_scan_error(message: str) -> str:
    """A failed device scan, in the words every UI shows it with.

    Kept apart from a connect failure: no device was found to fail, so a
    list of failed devices would be empty and read as "all fine".
    """
    log.debug("format_scan_error: %s", message)
    return f"TRCC could not look for devices: {message}"
