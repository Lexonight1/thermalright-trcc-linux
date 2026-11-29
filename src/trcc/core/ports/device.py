"""Device — one per physical device, knows its wire protocol."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, NoReturn

from ..errors import DeviceDisconnectedError, UnsupportedOperationError
from ..logs import per_frame
from ..models import format_device_key
from .transports import T

if TYPE_CHECKING:
    from ..models import DeviceQuirks, HandshakeResult, LedHandshakeResult, ProductInfo
    from ..protocol import DeviceProfile

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# Device — one per physical device, knows its wire protocol
# =========================================================================


class Device(ABC, Generic[T]):
    """A physical USB device we control.

    Concrete subclasses (ScsiLcd, HidLcd, BulkLcd, LyLcd, Led) own their
    wire protocol and declare the transport they need via the type
    parameter: `class ScsiLcd(Device[ScsiTransport])`.  The transport
    is DI'd at construction — devices never build their own.

    All devices share the same outward contract: connect / send /
    disconnect.  They know nothing about the OS, Platform, or other
    devices.
    """

    def __init__(self, info: ProductInfo, transport: T) -> None:
        log.debug("__init__: info=%s transport=%s", info, transport)
        from ..models import DeviceQuirks
        self.info = info
        self._transport: T = transport
        self._handshake: HandshakeResult | None = None
        # Firmware-specific behavior overrides (empty = family default).
        # Injected by the composition root via ``set_quirks`` once the live
        # fingerprint (incl. bcdDevice) is known.  (#228)
        self._quirks: DeviceQuirks = DeviceQuirks()
        # Auto-recovery state — tracks consecutive disconnect-class
        # send failures + rate-limits the warning log.  Reset on every
        # successful send via ``_recovery.note_success``.
        from ..device_recovery import RecoveryTracker
        self._recovery = RecoveryTracker(self.info.key)
        # Where this device may persist its own state, injected by the
        # composition root via ``set_state_dir``.  ``None`` means nobody told
        # us, and a device that has not been told MUST NOT GUESS — see there.
        self._state_dir: Path | None = None

    def set_state_dir(self, path: Path) -> None:
        """Inject the directory this device may persist its own state in.

        A resolved ``Path``, never the ``Paths`` port — the same rule
        :meth:`set_permission_hint` states: the composition root resolves, the
        device receives a value and still knows nothing about the OS.

        Exists because the alternative is what the LED adapter did for as long
        as it existed: ``Path.home() / ".trcc" / ...`` as a module constant.
        That is only the config dir on Linux and BSD (Windows uses
        ``%APPDATA%``, macOS ``Application Support``), so on half our platforms
        the file landed where nothing else lives and no report collects it —
        and because the constant needed no injection, **the test suite wrote
        into the real user's home**.  MEASURED: five LED test files put a fake
        ``pm=208 MAGIC_QUBE`` entry in ``~/.trcc/led_probe_cache.json``, and
        that cache is what a second launch trusts INSTEAD of a handshake, so a
        test run could redefine a real device's identity.

        Left ``None`` a device persists nothing and says so.  That is the point:
        the un-injected case is now silent on disk by construction rather than
        by every test remembering to monkeypatch a module constant.
        """
        self._state_dir = path
        log.debug("Device %s: state_dir=%s", self.info.key, path)

    def set_permission_hint(self, hint: str) -> None:
        """Inject the OS-specific EACCES remediation hint (a pre-resolved
        string from ``Platform.permission_denied_hint``).

        The device receives a string, never a ``Platform`` — it still knows
        nothing about the OS; the composition root resolves the hint and hands
        it down for the recovery tracker's permission-denied warning.
        """
        log.debug("set_permission_hint: hint=%s", hint)
        self._recovery.set_permission_hint(hint)

    @property
    def quirks(self) -> DeviceQuirks:
        """The firmware overrides resolved for this exact device.

        Read by the composition root's connect path to decide whether a failed
        handshake is worth retrying on a firmware's overriding transport.
        """
        log.debug("Device %s: quirks read", self.info.key)
        return self._quirks

    def set_quirks(self, quirks: DeviceQuirks) -> None:
        """Inject firmware-specific behavior overrides for this exact device.

        Resolved from the live ``(vid, pid, bcdDevice)`` fingerprint at the
        composition root and handed down, so the device honors its firmware's
        divergences (transport, handshake, rotation, streaming) without any
        subclass knowing about USB enumeration.  (#228)
        """
        self._quirks = quirks
        log.debug("Device %s: quirks=%s", self.info.key, quirks)

    @abstractmethod
    def connect(self) -> HandshakeResult:
        """Open the transport and perform the wire-protocol handshake."""

    @abstractmethod
    def send(self, payload: Any) -> bool:
        """Send a payload in device-native format.  Protocol-specific shape."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close the transport and release state."""

    @property
    def is_connected(self) -> bool:
        """Handshaken AND still holding an open transport — "can I send now".

        Not the handshake alone.  Only :meth:`disconnect` clears it, while the
        device closes its OWN transport in two places that do not call it: the
        recovery threshold and a ``_reconnect`` whose re-open failed.  Read off
        the handshake, such a device stayed "connected" with nothing to write
        to, so every producer kept sending into it — two records and an
        ``ErrorOccurred`` per frame, for three hours on 2026-10-06 — and a
        replug's ``connect_unit`` saw "already connected" and left it there.
        """
        connected = self._handshake is not None and self._transport.is_open
        frame_log.debug("Device.is_connected: %s (%s)", connected, self.info.key)
        return connected

    @property
    def is_led(self) -> bool:
        """True for LED-control devices; False for LCD-frame devices."""
        frame_log.debug("Device.is_led: False (%s)", self.info.key)
        return False

    #: Which PHYSICAL unit this is, when more than one of the model is
    #: plugged in.  Empty is the normal case — see :meth:`set_unit`.
    _unit: str = ""

    def set_unit(self, unit: str) -> None:
        """Name WHICH of several identical units this object drives (#287).

        Two of the same cooler share a VID/PID and ship no serial, so the
        catalog's ``ProductInfo.key`` cannot tell them apart and both devices
        landed in ``App.devices`` under one key — the second overwrote the
        first.  ``Platform.scan_devices`` resolves the USB port and
        ``disambiguate`` hands it out; the composition root passes it here,
        the same way it passes quirks and the state dir.

        Empty for every single-device user, which keeps :attr:`key` at the
        plain ``vid:pid`` their config and commands already use.
        """
        self._unit = unit
        log.info("Device %s: unit=%r", self.info.key, unit)

    @property
    def key(self) -> str:
        """This DEVICE's identity — ``vid:pid``, or ``vid:pid@port`` (#287).

        Mirrors :attr:`DeviceInfo.key` exactly, because the two are compared:
        the scan produces the ``DeviceInfo`` and the composition root builds
        the ``Device`` from it, and a user's settings are looked up under
        whichever string reaches them.
        """
        key = format_device_key(self.info.vid, self.info.pid, self._unit)
        frame_log.debug("Device.key: %s", key)
        return key

    @property
    def needs_keepalive(self) -> bool:
        """Whether the send worker resends the last frame while nothing new comes.

        Yes by default: every family we drive gives up its picture without a
        stream -- SCSI to USB standby inside ~30 s (on glass, 2026-10-18), bulk
        and LY to the logo in ~2-3 s, LED in ~3-10 s (#15, #80), HID 4.07 to the
        logo (#228) -- and the C# re-sends every family every ~150 ms whether
        the picture changed or not (Form1.cs:502, FormCZTV.cs ``ImageCount``).
        A device whose firmware is shown to hold its frame overrides this.
        """
        log.debug("needs_keepalive: %s -> True", self.info.key)
        return True

    @property
    def keepalive_interval(self) -> float:
        """Seconds of silence before the send worker resends the last frame.

        1 s by default: under every timeout seen -- LED ~3-10 s (#15, #80),
        SCSI ~30 s, HID 4.07 kept alive at 1 fps (#228) -- at a seventh of the
        C#'s ~150 ms, which matters because one HID resend is ~300 USB writes
        (measured 2026-10-18).  A family that gives up its picture faster
        overrides it (``BulkLcd``, ``LyLcd``).
        """
        log.debug("keepalive_interval: %s -> 1.0 s", self.info.key)
        return 1.0

    @property
    def profile(self) -> DeviceProfile | None:
        """Handshake-derived geometry + encoding profile.

        Set by LCD subclasses when ``connect()`` parses the PM/FBL bytes.
        LED devices and pre-handshake state both return None — callers
        that build frames must fall back to ``info.native_resolution``.
        """
        log.debug("profile")
        return None

    @property
    def handshake(self) -> HandshakeResult | None:
        """Raw LCD handshake result — PM/SUB bytes, serial, reported resolution.

        Populated on ``connect()`` by every LCD wire (stored on the base as
        ``self._handshake``); None pre-handshake or for LED devices (which use
        ``led_handshake``).  Exposes the PM/SUB bytes for diagnostics — the
        developer device inspector and ``trcc report`` read them here rather
        than re-deriving from the profile (PM isn't recoverable from FBL alone).
        """
        log.debug("handshake")
        return self._handshake

    @property
    def led_handshake(self) -> LedHandshakeResult | None:
        """LED handshake result (PM byte → style + sub), or None.

        Set by the LED subclass after ``connect()`` resolves the PM
        byte.  LCD devices and pre-handshake state return None, so a
        single ``if device.led_handshake is None`` covers both "not an
        LED device" and "LED not yet handshaken" — callers gate on it
        instead of ``isinstance(device, Led)``.
        """
        log.debug("led_handshake")
        return None

    @property
    def can_boot_animate(self) -> bool:
        """True if this device accepts a flash boot animation (SCSI only).

        Lets a Command gate on capability *before* the connection check
        (boot anim is SCSI-only regardless of connection state), instead
        of ``isinstance(device, ScsiLcd)``.  SCSI LCDs override to True.
        """
        log.debug("can_boot_animate")
        return False

    def send_boot_animation(self, frames: list[bytes],
                            delays_ds: list[int]) -> int:
        """Upload a multi-frame boot animation to device flash.

        SCSI LCDs override this; every other device declines with
        ``UnsupportedOperationError`` (the boot-anim flash region only
        exists on the SCSI firmware).  Gated by ``can_boot_animate`` at
        the call site, so this base raise is defensive — no ``isinstance``
        needed.  Returns the number of frames uploaded.
        """
        log.debug("send_boot_animation: %d frame(s) delays_ds=%s",
                  len(frames), delays_ds)
        raise UnsupportedOperationError(
            f"{self.key} does not support boot animation (SCSI-only)"
        )

    # ── Send recovery (Template Method shared by every wire) ─────────────
    #
    # The reconnect + consecutive-failure policy is invariant across wires;
    # only the bytes written vary.  Subclasses build their payload and hand
    # the wire-specific write as a thunk to ``_send_with_recovery`` — the
    # base owns the retry/escalation so each ``send()`` carries one copy of
    # the policy, not five.

    def _reconnect(self) -> None:
        """Close, re-open, and re-handshake the transport (best-effort).

        The in-place recovery step every wire shares: a stale USB handle —
        e.g. after the kernel re-enumerates the device on resume from suspend
        (writes start returning ``EIO``) — is healed by reopening and re-running
        ``connect()``, the same effect a reboot has without the reboot.  Swallows
        and logs its own failure; the caller's retry surfaces a persistent
        problem to the recovery tracker.
        """
        log.info("%s: reconnecting transport (close → open → handshake)", self.key)
        try:
            self._transport.close()
            # ``connect()`` opens the transport itself.  Opening here as well
            # made every reconnect open TWICE: a second USB handle claiming the
            # interface while the first still held it.
            self.connect()
        except Exception as e:
            log.warning("%s: reconnect failed: %s", self.key, e)

    def _send_with_recovery(self, write: Callable[[], bool]) -> bool:
        """Run a wire write under the shared reconnect + recovery policy.

        Template Method: ``write`` is the subclass's wire-specific write thunk.
        Its outcome drives the policy every wire shares:

        * **returns ``True``** — a completed send.  Resets the recovery counter
          and returns ``True``.
        * **returns ``False``** — a soft, protocol-level failure (short write,
          empty ACK, ``send_cdb`` declined).  Returns ``False`` immediately so
          the caller retries on the next tick — no reconnect, counter untouched.
        * **raises** — a transport error.  One in-place reconnect-and-retry
          (covers transient hub/KVM NAKs AND the stale-handle-after-resume case,
          #189); a persistent failure escalates to the per-device recovery
          tracker, raising :class:`DeviceDisconnectedError` once it hits the
          consecutive-failure threshold so the device is marked disconnected.
        """
        for attempt in range(2):
            try:
                ok = write()
            except Exception as e:
                if attempt == 0 and not self._quirks.single_session:
                    log.warning(
                        "%s: send attempt 1 failed (%s) — reconnecting and retrying",
                        self.key, e,
                    )
                    self._reconnect()
                    if self._transport.is_open:
                        continue
                    # The reopen failed -- a pulled panel: a retry on the closed
                    # handle could only fail as "not open", and the tracker
                    # would count that instead of what really happened.  The
                    # original error goes to the tracker below.
                    log.info("%s: the reconnect left it closed — no retry", self.key)
                if self._quirks.single_session:
                    from ..device_recovery import is_gone_error
                    if is_gone_error(e):
                        # The device left the bus -- a wake that reset it
                        # (#323).  No session survives that to keep, and
                        # closing a handle to nothing wedges nothing: it is
                        # disconnected, like a replug, and the App watches
                        # for its return.
                        self._give_up("left the USB bus (no such device)", e)
                    # Single-session firmware: a close→reopen wedges the panel
                    # until a physical replug (#228), so NEVER reconnect — soft-
                    # fail and let the next keepalive tick resend the frame.
                    log.debug("%s: send failed (%s) — single-session, will resend",
                              self.key, e)
                    return False
                verdict = self._recovery.note_error(e)
                if verdict == "threshold":
                    self._give_up(
                        f"disconnected after {self._recovery.consecutive_failures} "
                        "consecutive failures", e)
                return False
            else:
                if ok:
                    recovered = self._recovery.note_success()
                    if recovered:
                        log.info("%s: send recovered after %d disconnect failure(s)",
                                 self.key, recovered)
                return ok
        return False  # pragma: no cover — loop always returns or raises

    def _give_up(self, reason: str, cause: BaseException) -> NoReturn:
        """Close the dead transport and raise that the device is gone -- the
        one exit for a recovery threshold and for a device that left the bus.
        A closed transport is what tells the App to mark it lost and watch
        for its return."""
        log.warning("%s: %s -- closing the transport", self.key, reason)
        try:
            self._transport.close()
        except OSError as close_err:
            log.debug("%s: close raised: %s", self.key, close_err)
        raise DeviceDisconnectedError(f"{self.key} {reason}") from cause
