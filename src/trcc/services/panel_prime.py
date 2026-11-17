"""The session prime: a panel that comes up blank shows its saved display.

Inside a long-lived session (daemon, gui, qtgui, api) a panel that connects, or
whose themes finish installing, shows what it showed last -- decided here,
once, for every UI (#148 was one UI missing its copy).  A one-shot CLI never
starts a session, so ``trcc color`` does not load a theme first.

It never overrides: a panel with an active theme, or held by a pushed frame,
is left alone.  The App subscribes :meth:`prime_all` to ``DeviceConnected``
and ``DataInstalled`` in its constructor, ahead of every UI, so the panel is
primed before any window hears it connected.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..core.logs import per_frame
from ..core.models import Capability

if TYPE_CHECKING:
    from ..core.models import Theme
    from ..core.ports import CommandBus, Device

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


class PanelPrime:
    """Shows each attached panel's saved display when it is blank -- in a
    session only."""

    def __init__(self, bus: CommandBus, devices: Mapping[str, Device],
                 active_themes: Mapping[str, Theme], held: set[str]) -> None:
        log.debug("PanelPrime.__init__")
        self._bus = bus
        self._devices = devices
        self._active_themes = active_themes
        self._held = held
        # Off until a session starts: a one-shot App primes nothing.
        self._session = False
        # The blank check and the restore are one step: ``DataInstalled``
        # arrives on the install worker while the coldplug primes here.
        self._lock = threading.Lock()

    def start(self) -> None:
        """A long-lived session has begun: from now on a panel that connects,
        or whose themes land, is primed."""
        log.info("PanelPrime.start: priming from now on")
        self._session = True

    def prime_all(self, _event: Any = None) -> None:
        """Session-only: prime every attached panel (see :meth:`prime`)."""
        if not self._session:
            frame_log.debug("prime_all: no session — one-shot app, not priming")
            return
        log.info("prime_all: %d device(s)", len(self._devices))
        for key in list(self._devices):
            self.prime(key)

    def prime(self, key: str) -> None:
        """Show *key*'s saved display if the panel shows nothing.

        The automatic restore, so it never overrides: a panel with an active
        theme, or held by a pushed frame, is left alone.  The lock makes the
        blank check and the restore one step — ``DataInstalled`` arrives on the
        install worker while the coldplug primes on the caller's thread.
        """
        from ..core.commands import RestoreDeviceState
        with self._lock:
            device = self._devices.get(key)
            # What is restored is a rendered display, so only a device that
            # draws frames has one — not "anything that is not an LED".
            draws = (device is not None
                     and Capability.FRAME_RENDER in device.info.capabilities)
            if (device is None or not device.is_connected or not draws
                    or key in self._active_themes or key in self._held):
                log.debug("prime: %s skipped (connected=%s frames=%s "
                          "active=%s held=%s)", key, device is not None
                          and device.is_connected, draws,
                          key in self._active_themes, key in self._held)
                return
            log.info("prime: %s is blank — restoring its saved display", key)
            self._bus.dispatch(RestoreDeviceState(key=key))
