"""Connection Commands -- discover, connect, disconnect, reset, and what a device is."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..errors import (
    DeviceNotFoundError,
    HandshakeError,
    PermissionError_,
    TransportError,
    UnrecognisedReply,
)
from ..events import (
    DeviceConnected,
    DeviceDisconnected,
    DeviceDiscovered,
    ErrorOccurred,
)
from ..models import Capability, HandshakeResult, Wire, parse_device_key
from ..protocol import artwork_variant, mask_variant, pm_to_fbl
from ..registry import find_product
from ..results import (
    ConnectionIssuesResult,
    ConnectResult,
    DeviceEntry,
    DevicesListResult,
    DeviceStateResult,
    DisconnectResult,
    DiscoverResult,
)
from ..variants import covers_several_coolers
from ._base import Command, Query
from .frames import SleepDevice

if TYPE_CHECKING:
    from ...app import App
    from ..ports import Device
    from ..protocol import DeviceProfile

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiscoverDevices(Command[DiscoverResult]):
    """List attached devices that match the product registry.

    Installs NO data.  Discovery never handshakes, so all it knows of a
    device is its registry row, and three rows still guess a size one USB id
    cannot know (0402:3922, 87ad:70db, 87cd:70db).  It used to install for
    that guess, without the variant library either: measured 2026-10-06, an
    854x480 87ad:70db fetched 38.5 MB of 480x480 data ahead of its real
    26 MB in the one-worker queue (#300 was the same shape).  ConnectDevice
    installs for the handshake's resolution and variants, ~0.1 s later.
    """

    def execute(self, app: App) -> DiscoverResult:
        log.info("DiscoverDevices: scanning")
        live = app.platform.scan_devices()
        # Cache the fingerprints so ConnectDevice→attach can resolve per-device
        # firmware quirks (bcdDevice isn't in the static registry).  (#228)
        app.connections.remember_scan(live)
        products, units = [], []
        for info in live:
            product = find_product(info.vid, info.pid)
            if product is not None:
                products.append(product)
                units.append(info)
                app.events.publish(DeviceDiscovered(
                    key=info.key, product_name=product.product,
                ))
        log.info("DiscoverDevices: %d live, %d recognised", len(live),
                 len(products))
        return DiscoverResult(
            ok=True,
            message=f"{len(products)} device(s) found",
            products=products,
            devices=units,
            several_coolers=[u.key for u in units
                             if covers_several_coolers(u.vid, u.pid)],
        )


def _connect_failure_hints(app: App, error: Exception, key: str, vid: int,
                           pid: int, unit: str) -> list[str]:
    """What to tell the user when a connect fails with *error*.

    The OS's standing checks, then its advice for a REFUSED open -- the
    transport says what was refused; why, and the fix, are per-OS (udev on
    Linux, WinUSB on Windows, #173) -- then the sleeping-panel note (#150).
    """
    hints = app.platform.check_permissions()
    if isinstance(error, PermissionError_):
        hints.append(app.platform.permission_denied_hint())
    if isinstance(error, UnrecognisedReply):
        hints.append(f"{key} answered, but not as a Thermalright panel does.  If "
                     f"it is another product, `trcc device disconnect {key}` "
                     "leaves it alone.")
    hints += _suspended_panel_hints(app, vid, pid, unit)
    log.info("_connect_failure_hints: %s -> %d hint(s)", type(error).__name__,
             len(hints))
    return hints


def _suspended_panel_hints(app: App, vid: int, pid: int,
                           unit: str) -> list[str]:
    """Explain a failed handshake when the panel is merely ASLEEP.

    A USB-suspended panel and a dead one produce the identical error --
    ``[Errno 110] Operation timed out`` -- so a reporter (and I) cannot tell
    "working as designed" from "broken".  #150 cost two months partly on that
    ambiguity: the kernel autosuspends the panel ~10s after the frame stream
    stops (by design, #143 -- it is how the firmware sleeps), and the next
    connect times out looking like a hardware fault.

    The app already knows.  It just never said.  Best-effort by design: a
    Platform that cannot read USB power returns None and we add nothing --
    a diagnostic must never become the thing that breaks the diagnosis.
    """
    try:
        power = app.platform.usb_power_state(vid, pid, unit)
    except Exception:
        log.exception("_suspended_panel_hints: usb_power_state raised")
        return []
    if power is None or not power.suspended:
        return []
    asleep = (f" (asleep for {power.suspended_time_ms}ms)"
              if power.suspended_time_ms else "")
    log.warning("connect failed while the panel was USB-SUSPENDED%s "
                "(control=%s) — this is #150, not a broken device",
                asleep, power.control)
    return [
        f"The panel is USB-suspended{asleep}, not broken — it sleeps when "
        f"nothing is drawing to it (power/control={power.control}).",
        "Keep a stream running to hold it awake: trcc display play <key>",
    ]


@dataclass(frozen=True, slots=True)
class ConnectDevice(Command[ConnectResult]):
    """Attach + handshake with a discovered device."""
    key: str

    def _handshake_with_quirk_retry(self, app: App, device: Device,
                                    vid: int, pid: int,
                                    unit: str) -> HandshakeResult:
        """Handshake, retrying once on a firmware's overriding transport.

        The override goes SECOND, never first.  It is keyed on
        ``(vid, pid, bcdDevice)`` and that fingerprint is not unique —
        Thermalright ships several different panels as ``0416:5302`` firmware
        4.07.  At least one of them handshakes correctly on the ordinary
        transport at its true landscape size (#267), while the override has
        never been confirmed to drive real hardware by anyone, including the
        reporter who supplied it.  Trying the proven path first means an
        unproven one can only ever help: it cannot take away a path that was
        already working.
        """
        try:
            return device.connect()
        except (HandshakeError, TransportError) as e:
            if not device.quirks.hid_reports:
                raise
            log.info("ConnectDevice %s: ordinary transport failed (%s) — "
                     "retrying on the firmware's HID output-report transport",
                     self.key, e)
            app.connections.release_device(self.key)    # the device, not what it shows
            retried = app.connections.attach(vid, pid, quirk_transport=True, unit=unit)
            result = retried.connect()
            log.info("ConnectDevice %s: the quirk transport handshook where "
                     "the ordinary one did not", self.key)
            return result

    def _release_attached(self, app: App) -> None:
        """Close the handle this connect replaces, before it re-handshakes.

        A connect re-handshakes (the dev console's inject-reply relies on it).
        Replacing an attached device left its transport to garbage collection
        and its worker registered, which logged an "unstable replug" warning
        for a deliberate command.
        """
        if self.key not in app.devices:
            log.debug("ConnectDevice %s: nothing attached to release", self.key)
            return
        log.info("ConnectDevice %s: already attached — releasing it before "
                 "a fresh handshake", self.key)
        app.connections.release_device(self.key)    # the device, not what it shows

    def _take_back(self, app: App) -> None:
        """An explicit connect ends a release: the user wants it again (#317)."""
        if app.settings.for_device(self.key).released:
            log.info("ConnectDevice %s: taking back a released unit", self.key)
            app.settings.set_released(self.key, False)

    def execute(self, app: App) -> ConnectResult:
        """One connect at a time per App -- a UI's beside the App's own.

        ``connect_unit`` (hotplug, wake, the watcher, the start-up coldplug)
        always held the App's connect lock, but a ConnectDevice dispatched by a
        UI did not: `trcc device connect` ran beside the App's coldplug, both
        opened the panel, and the single-owner claim refused one (Linux and
        Windows, 2026-10-18).  The lock is reentrant, so connect_unit ->
        ConnectDevice on one thread still nests.
        """
        log.debug("ConnectDevice %s: waiting for the App's connect lock", self.key)
        with app.connections.connecting():
            return self._connect(app)

    def _connect(self, app: App) -> ConnectResult:
        self._take_back(app)
        try:
            vid, pid, unit = parse_device_key(self.key)
        except ValueError:
            return ConnectResult(
                ok=False, key=self.key,
                message=(f"Invalid device key: {self.key!r} "
                         "(expected 'vvvv:pppp' or 'vvvv:pppp@unit')"),
            )

        self._release_attached(app)

        try:
            device = app.connections.attach(vid, pid, unit=unit)
        except DeviceNotFoundError as e:
            hints = app.platform.check_permissions()
            return self._failed(app, e, "not_found", hints, permanent=True)
        except (ImportError, OSError, TransportError) as e:
            # The user's environment, not a missing device: hidapi absent, or
            # the wrong one of the two PyPI packages that import as ``hid``
            # (#244, #253) -- or a SCSI node not there yet: a usb add arrives
            # ~1 s before usb-storage creates /dev/sgN, and a panel a VM holds
            # has none.  Reported like any failed connect, never raised, so a
            # UI can say what to install.  A missing library or a denied open
            # stays until the user acts; a node not there yet does not.
            hints = app.platform.check_permissions()
            log.warning("ConnectDevice %s: transport unavailable — %s",
                        self.key, e)
            return self._failed(
                app, e, "transport", hints,
                permanent=isinstance(e, (ImportError, PermissionError_)))

        try:
            handshake = self._handshake_with_quirk_retry(app, device, vid, pid,
                                                         unit)
            device = app.devices[self.key]      # the retry may have rebuilt it
        except (HandshakeError, TransportError, ImportError, OSError) as e:
            # The device only: a retry that fails here must not throw away what
            # the panel is coming back to (its theme, a cast, a slideshow).
            app.connections.release_device(self.key)
            hints = _connect_failure_hints(app, e, self.key, vid, pid, unit)
            return self._failed(app, e, "handshake", hints,
                                permanent=isinstance(e, PermissionError_))

        catalog_product = device.info.product
        self._identify(device, handshake, vid, pid)
        self._prepare_data(app, device, handshake)

        # Hand the wire to a per-device send worker — it owns every write
        # from here (serialization + Bulk/LY keepalive) until disconnect.
        app.senders.start(self.key)

        app.connections.issues.clear(self.key)   # it came up — drop any past failure
        app.events.publish(DeviceConnected(
            key=self.key, resolution=handshake.resolution,
        ))
        _warn_if_it_cannot_draw(app, self.key, device)
        w, h = handshake.resolution
        log.info("ConnectDevice %s: %s %dx%d (catalog: %s)", self.key,
                 device.info.product, w, h, catalog_product)
        return ConnectResult(
            ok=True, key=self.key,
            message=f"Connected: {device.info.product} {w}x{h}",
            handshake=handshake,
            product=device.info.product, catalog_product=catalog_product,
        )

    def _failed(self, app: App, error: Exception, kind: str, hints: list[str],
                *, permanent: bool) -> ConnectResult:
        """A connect that did not happen, said where every UI looks: an
        ``ErrorOccurred`` for the open ones, and a connect issue the App keeps
        for the rest -- *permanent* until the user acts, else retried."""
        log.debug("ConnectDevice %s: -> %s failure (permanent=%s)",
                  self.key, kind, permanent)
        app.events.publish(ErrorOccurred(message=str(error), kind=kind,
                                         key=self.key, hints=hints))
        result = ConnectResult(ok=False, key=self.key, message=str(error),
                               hints=hints)
        app.connections.issues.note(result, permanent=permanent)
        return result

    def _identify(self, device: Device, handshake: HandshakeResult,
                  vid: int, pid: int) -> None:
        """Name the cooler the handshake revealed, on ``device.info``.

        The PM/SUB fingerprint tells apart products that share one USB id: its
        variant override gives the sidebar the right picture (else every
        device shows the registry's A1CZTV default) and, when confirmed, the
        right name -- the registry's ``product`` is one string for an id
        covering dozens of coolers (#272).

        An LED's style is resolved here too: the registry leaves it None
        ("resolved at runtime").  The LED adapter's own resolution comes
        first -- it reads the header fingerprint, so a Magic Qube (PM=208,
        like CZ1) is not tagged CZ1 -- then the header/PM table from the raw
        handshake."""
        from dataclasses import replace as _dc_replace

        from ..variants import get_variant_override
        override = get_variant_override(
            vid, pid, handshake.pm_byte, handshake.sub_byte,
        )
        if override is not None:
            patch: dict[str, object] = {}
            if override.button_image:
                patch["button_image"] = override.button_image
            if override.display_name:
                patch["product"] = override.display_name
            if patch:
                device.info = _dc_replace(device.info, **patch)
                log.info(
                    "ConnectDevice %s: variant override PM=%d SUB=%d → %s",
                    self.key, handshake.pm_byte, handshake.sub_byte,
                    override.button_image or "(cutout-only)",
                )

        if device.info.wire is Wire.LED and device.info.led_style is None:
            led_hs = getattr(device, "led_handshake", None)
            led_style = getattr(led_hs, "style", None)
            if led_style is None:
                from ..led_protocol import resolve_handshake
                led_entry = resolve_handshake(
                    handshake.raw_response[:4],
                    handshake.pm_byte, handshake.sub_byte,
                )
                led_style = led_entry.style if led_entry is not None else None
            if led_style is not None:
                device.info = _dc_replace(device.info, led_style=led_style)
                log.info(
                    "ConnectDevice %s: LED style → %s",
                    self.key, led_style.value,
                )

    def _prepare_data(self, app: App, device: Device,
                      handshake: HandshakeResult) -> None:
        """Ready the panel's first boot and its artwork.

        A cooler that bolts its panel in sideways starts at 90 degrees, as the
        C# seeds themeDirection from the SUB byte (SetThemeInfo_ThemeML); a
        re-connect is a no-op, the device already has settings.

        The theme, cloud and mask data for the HANDSHAKE's resolution is
        installed from here and only here -- DiscoverDevices never handshakes.
        Which LIBRARY, not just which size: two coolers can share a panel and
        ship different chrome, chosen from the SUB and PM bytes
        (FormCZTV.cs:1290, :5746), and this is the one place both bytes and the
        size are known together.  SUBMITTED, not run: inline it downloaded six
        archives before connect returned, and the window waited (#136, #275).
        """
        profile = getattr(device, "profile", None)
        if profile is not None:
            app.settings.seed_mount_orientation(
                self.key, profile.portrait_mounted)
        w, h = handshake.resolution
        if not (w and h):
            log.debug("ConnectDevice %s: no resolution — no data to install",
                      self.key)
            return
        variant = artwork_variant((w, h), handshake.sub_byte)
        masks = mask_variant((w, h), handshake.sub_byte, handshake.pm_byte)
        log.info("ConnectDevice %s: data library %dx%d variant=%r mask=%r "
                 "(sub=%d pm=%d)", self.key, w, h, variant, masks,
                 handshake.sub_byte, handshake.pm_byte)
        app.data_install_runner.submit((w, h), variant, masks)


def _warn_if_it_cannot_draw(app: App, key: str, device: Any) -> None:
    """An LCD that connected to an App started with only LED coolers.

    That App loaded no renderer (#299), and Qt cannot be started now: off
    the main thread it crashes the process at exit.  Say so where the user
    is looking, rather than leave the panel dark.
    """
    if (Capability.FRAME_RENDER not in device.info.capabilities
            or app.has_renderer):
        return
    log.warning("_warn_if_it_cannot_draw: %s — no renderer, TRCC started "
                "with only LED coolers", key)
    app.events.publish(ErrorOccurred(
        message=(f"{device.info.product} appeared after TRCC started with "
                 "only LED coolers, so it has nothing to draw with. Restart "
                 "TRCC (trcc kill, then open it again) to drive this panel."),
        kind="render", key=key,
    ))


@dataclass(frozen=True, slots=True)
class EnsureConnected(Command[ConnectResult]):
    """Bring *key* up for a wire command only if it isn't already connected.

    The idempotent counterpart to :class:`ConnectDevice`.  A stateless CLI
    process holds no attached devices, so a wire command (``color``, ``play``,
    ``load-theme`` …) dispatched from a fresh process would fail with "not
    connected".  This attaches + handshakes once; when a daemon/GUI already
    holds the device it is a pure no-op — unlike ``ConnectDevice`` it never
    rebuilds the transport or re-handshakes a live device, so it is safe to
    call before every wire command and once before a render/play loop without
    disrupting an active stream.  (``ConnectDevice`` keeps its always-handshake
    contract for the reconnect / dev-console inject-reply paths.)
    """
    key: str

    def execute(self, app: App) -> ConnectResult:
        existing = app.devices.get(self.key)
        if existing is not None and existing.is_connected:
            log.debug("EnsureConnected %s: already connected — no-op", self.key)
            return ConnectResult(
                ok=True, key=self.key,
                message=f"{self.key} already connected",
            )
        log.info("EnsureConnected %s: not connected — attaching", self.key)
        # The App's one connect path, not a ConnectDevice of its own: the
        # reconnect watcher may be connecting this panel right now.
        return app.connections.connect_unit(self.key)


@dataclass(frozen=True, slots=True)
class DeviceConnectionIssues(Query[ConnectionIssuesResult]):
    """Query devices that were found but failed to connect (with per-OS hints).

    The bus-pure way for any UI to learn *current* connect failures — used on
    startup to catch failures that fired before the UI subscribed, and as the
    pull side alongside the ``ErrorOccurred`` push event.  Read-only.
    """

    def execute(self, app: App) -> ConnectionIssuesResult:
        log.debug("execute: app=%s", app)
        issues = app.connections.issues.current()
        scan_error = app.connections.issues.scan_error
        return ConnectionIssuesResult(
            ok=True, issues=issues, scan_error=scan_error,
            message=(f"the device scan failed: {scan_error}" if scan_error
                     else f"{len(issues)} device(s) failed to connect"),
        )


@dataclass(frozen=True, slots=True)
class DisconnectDevice(Command[DisconnectResult]):
    """Let a device go: close the transport, drop the device, and leave it
    released -- no start-up, hotplug, wake or Command connects it again until
    :class:`ConnectDevice` takes it back (#317).

    A unit this App waits for but could not attach -- another program holds
    it -- is released too: nothing is sent to it, the retries stop, and the
    release is kept.  Before, that needed the other program stopped, a
    connect and then this (#317, Loksly's three-unit setup)."""
    key: str

    def execute(self, app: App) -> DisconnectResult:
        log.info("DisconnectDevice: key=%s", self.key)
        if self.key not in app.devices:
            if not app.connections.wants(self.key):
                log.warning("DisconnectDevice %s: not attached", self.key)
                return DisconnectResult(
                    ok=False, key=self.key,
                    message=f"Not attached: {self.key}",
                )
            log.info("DisconnectDevice %s: not attached -- releasing it "
                     "without a write", self.key)
            app.connections.stop_watching(self.key, forget=True)
            # Let go on purpose is not a failure: off ``GET /devices/issues``.
            app.connections.issues.clear(self.key)
            app.settings.set_released(self.key, True)
            return DisconnectResult(
                ok=True, key=self.key,
                message=f"Released {self.key} (it was not attached, so "
                        "nothing was sent to it)",
            )
        # Blank while the handle is still open.  ``App.close`` has sent this
        # since #143 so a panel goes dark on shutdown instead of holding its
        # last frame lit until the firmware idle-sleeps; a user-initiated
        # disconnect leaves the device in exactly that state and was the one
        # release path that did not.  Best-effort by contract — SleepDevice
        # returns ok=False rather than raising — so the disconnect can never
        # fail because the blank did.
        #
        # NOT hoisted into ``App.detach``: that also runs on ConnectDevice's
        # quirk retry and on a failed handshake, where the panel must not be
        # written to at all.  Hotplug removal never reaches either — it goes
        # ``Connections.on_device_detached`` -> ``release_device`` -> the transport
        # — so an unplugged device is not asked to accept a farewell frame.
        blank = SleepDevice(key=self.key).execute(app)
        if not blank.ok:
            log.debug("DisconnectDevice %s: blank skipped — %s",
                      self.key, blank.message)
        app.detach(self.key)
        # The user let it go: never bring it back behind their back -- not
        # after a restart or a hotplug either (#317).
        app.connections.stop_watching(self.key, forget=True)
        app.settings.set_released(self.key, True)
        app.events.publish(DeviceDisconnected(key=self.key))
        return DisconnectResult(ok=True, key=self.key, message="Disconnected")


@dataclass(frozen=True, slots=True)
class ListDevices(Query[DevicesListResult]):
    """Every attached device — the answer to "what is here right now?".

    ``DeviceState`` answers about ONE device and needs its key, so nothing
    could produce the key list itself without reaching ``app.devices`` — which
    is an ``AttributeError`` under ``TRCC_DAEMON=1``.  That gap is why a device
    picker and a render ticker both reached past the bus for something as
    ordinary as "which devices are there".

    NOT a scan.  ``DiscoverDevices`` probes the USB bus and attaches what it
    finds; calling it to populate a combo box or drive a ticker would make a
    read do work.  This reports what is already attached.

    Always ``ok=True`` — an empty fleet is a normal answer, and ``ok=False``
    escalates to WARNING through ``App.dispatch``, which would warn on every
    poll of a machine with nothing plugged in.
    """

    def execute(self, app: App) -> DevicesListResult:
        log.debug("ListDevices: %d attached", len(app.devices))
        entries = [
            DeviceEntry(
                key=key,
                vendor=device.info.vendor,
                product=device.info.product,
                wire=device.info.wire.value,
                kind=device.info.kind.value,
                connected=device.is_connected,
                has_active_theme=key in app.active_themes,
            )
            for key, device in sorted(app.devices.items())
        ]
        return DevicesListResult(
            ok=True, devices=entries,
            message=f"{len(entries)} device(s) attached",
        )


@dataclass(frozen=True, slots=True)
class ResetDevice(Command[DisconnectResult]):
    """Power-cycle one device: disconnect, reconnect, put its display back.

    What a user means by "reset" when a panel is stuck — the connection is
    torn down and rebuilt, then the persisted theme + background override are
    restored, so the device ends up showing what it showed before rather than
    sitting dark waiting for a second command.

    **This is not legacy's ``reset()``.**  That sends a red test frame and
    leaves the device connected, and it is ported faithfully elsewhere as
    ``POST /devices/{key}/display/reset``.  This Command cited that lineage in
    its docstring for the whole of the rebuild while doing something else, and
    what it actually did was ``DisconnectDevice`` byte for byte — same guard,
    same ``app.detach``, same event, differing only in the message string.  It
    told the user "disconnect AND clear cached state" when ``disconnect``
    already cleared exactly the same state, and then left a stuck panel dark
    and disconnected, which is the opposite of what "reset" promises.

    Composing the three Commands is what makes the name true and retires the
    duplication without withdrawing a shipped CLI verb and REST route.
    """
    key: str

    def execute(self, app: App) -> DisconnectResult:
        log.info("ResetDevice: key=%s", self.key)
        if self.key not in app.devices:
            log.warning("ResetDevice %s: not attached", self.key)
            return DisconnectResult(
                ok=False, key=self.key,
                message=f"{self.key} is not attached — nothing to reset.",
            )
        # ``RestoreDeviceState`` lives in ``theme.py``, which imports this
        # module for ``PlayVideo`` — so it is imported here, not at module
        # level, the same way ``SleepDevice`` reaches ``SetLedColors``.
        from .theme import RestoreDeviceState

        DisconnectDevice(key=self.key).execute(app)
        connect = ConnectDevice(key=self.key).execute(app)
        if not connect.ok:
            # The device is DOWN and the user asked for it to come back.  Say
            # so plainly rather than reporting a successful "reset" that left
            # nothing attached.
            log.warning("ResetDevice %s: reconnect failed — %s",
                        self.key, connect.message)
            return DisconnectResult(
                ok=False, key=self.key,
                message=(f"Reset {self.key}: disconnected, but it did not come "
                         f"back — {connect.message}"),
            )
        # A device with nothing persisted has nothing to restore, and that is
        # a normal answer, not a failed reset — the cycle still happened.
        restore = RestoreDeviceState(key=self.key).execute(app)
        log.info("ResetDevice %s: reconnected; restore ok=%s (%s)",
                 self.key, restore.ok, restore.message)
        detail = ("display restored" if restore.ok
                  else f"nothing to restore — {restore.message}")
        return DisconnectResult(
            ok=True, key=self.key,
            message=f"Reset {self.key} — reconnected, {detail}.",
        )


@dataclass(frozen=True, slots=True)
class DeviceState(Query[DeviceStateResult]):
    """Report what a device is — identity, connection, handshake geometry.

    The query every UI was doing by hand: ``app.devices.get(key)`` followed by
    reads of ``.info`` / ``.profile`` / ``.is_connected``.  CLAUDE.md forbids a
    UI holding the Device, and ``app.devices`` is absent on the ``AppProxy`` a
    daemon-mode UI holds, so all 25 of those sites raised under
    ``TRCC_DAEMON=1`` (#249).

    **This answers about ATTACHED devices only.**  A key that is not attached
    is ``ok=False``, whether or not the product registry knows it — the
    identity fields come off the live ``Device``, so there is nothing to
    report without one.

    An ATTACHED device is ``ok=True``, and ``connected`` then says whether the
    link is live.  Its handshake fields are ``None`` until the device has
    answered: absence is a normal answer for a panel we have not talked to
    yet, and ``resolution=None`` is deliberately distinct from a 0x0 panel.

    This docstring previously promised that "a KNOWN but unconnected device is
    ``ok=True, connected=False``", read naturally as registry-known.  It never
    did that — ``app.devices`` holds attached devices, and the one branch here
    returns ``ok=False`` when the lookup misses.  Every caller already relies
    on the real behaviour (the CLI exits 1, the preview socket closes 1008,
    the resolution route falls back to 0x0), so the PROMISE was the defect.
    A registry fallback for an unattached key would be a genuinely different
    Query — ``screencast_panel`` wants one to pre-validate before connecting —
    and adding it here would silently make that socket accept a device it
    cannot stream.  Gated by ``tests/test_device_state_contract.py``.
    """
    key: str

    def execute(self, app: App) -> DeviceStateResult:
        device = app.devices.get(self.key)
        if device is None:
            log.debug("DeviceState: %s is not attached", self.key)
            return DeviceStateResult(
                ok=False, key=self.key,
                message=f"No device attached for {self.key}",
            )
        info = device.info
        profile = device.profile
        handshake = device.handshake
        log.debug("DeviceState: %s %s connected=%s profile=%s",
                  self.key, info.product, device.is_connected,
                  profile.resolution if profile else None)
        return DeviceStateResult(
            ok=True, key=self.key,
            vid=info.vid, pid=info.pid,
            vendor=info.vendor, product=info.product,
            wire=info.wire.value, kind=info.kind.value,
            model=info.model or "",
            button_image=info.button_image or "",
            catalog_product=(found.product
                             if (found := find_product(info.vid, info.pid))
                             else ""),
            catalog_resolution=info.native_resolution,
            connected=device.is_connected,
            is_led=device.is_led,
            needs_keepalive=device.needs_keepalive,
            # ``.value``, matching the declared ``str | None`` and the way
            # ``kind`` / ``wire`` are already flattened.  This stored the
            # raw ``LedStyle`` enum while claiming to be a str — harmless
            # in-process because LedStyle subclasses str, and a lie the
            # moment a consumer keys a dict by the real enum.
            led_style=(style.value if (style := info.led_style) else None),
            message=f"{info.product} ({info.wire.value})",
            **_profile_fields(profile),
            **_handshake_fields(handshake),
        )


def _profile_fields(profile: DeviceProfile | None) -> dict[str, Any]:
    """The panel geometry the handshake decided -- none before it, so the
    Result's own defaults (None, not 0 or False) say "not asked yet"."""
    log.debug("_profile_fields: %s", profile.resolution if profile else None)
    if profile is None:
        return {}
    return {
        "resolution": profile.resolution, "jpeg": profile.jpeg,
        "rotate": profile.rotate, "widescreen": profile.widescreen,
        "byte_order": profile.byte_order, "encode_base": profile.encode_base,
        "encode_invert": profile.encode_invert,
        "encode_baseline": profile.encode_baseline,
    }


def _handshake_fields(handshake: HandshakeResult | None) -> dict[str, Any]:
    """What the device's own answer said -- none before it answered.

    ``fbl`` is HANDSHAKE-derived, not the registry's.  Its ONE consumer
    (qtgui device_panel) prints it under a literal "Handshake" heading beside
    PM and SUB, so that is what it has always meant -- while this filled it
    from ``info.fbl``.  They diverge exactly where it matters: the registry
    declares {72, 100, 192} across all ten rows, and real handshakes yield 58
    (#228's Frozen Warframe SE) and 224.  ``pm_to_fbl`` is the same fallback
    the gui's own fingerprint line used before it moved onto this Query."""
    log.debug("_handshake_fields: %s", "answered" if handshake else None)
    if handshake is None:
        return {}
    return {
        "serial": getattr(handshake, "serial", "") or "",
        "pm_byte": handshake.pm_byte, "sub_byte": handshake.sub_byte,
        "fbl": (handshake.fbl if handshake.fbl is not None
                else pm_to_fbl(handshake.pm_byte, handshake.sub_byte)),
    }
