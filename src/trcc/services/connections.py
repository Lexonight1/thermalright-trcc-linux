"""The attached devices: how each is made, connected, waited for and let go.

One owner for ``devices`` -- the App reads it, and only this class changes it.
A device is built here (``attach``: its wire's class, its transport, its
firmware quirks), connected through one path (``connect_unit``, under one
lock), released when its USB node dies (hotplug, a wake), and waited for when
it does not come back (a ``ReconnectWatcher`` per panel).  Why a connect
failed is kept here too, for every UI to ask.

The panels' send workers are this class's: a worker's life IS a connection's
-- started by a connect, stopped by a release -- so ``senders`` is built here
and reports a started wire and a lost panel back through two callbacks.  It
never names this class, and this class never names the App: the Command bus,
the device classes by wire and a watcher factory are handed in.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from ..core.errors import DeviceNotFoundError, TransportError
from ..core.events import DeviceAttached, DeviceDetached, ErrorOccurred
from ..core.logs import per_frame
from ..core.models import (
    DeviceInfo,
    DeviceQuirks,
    format_device_key,
    parse_device_key,
    quirks_for,
)
from ..core.registry import find_product
from ..core.results import ConnectResult
from .send_workers import SendWorkers

if TYPE_CHECKING:
    from ..core.events import EventBus
    from ..core.models import Wire
    from ..core.ports import CommandBus, Device, Platform, SendScheduler
    from .reconnect_watcher import ReconnectWatcher
    from .settings import Settings

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


class ConnectIssues:
    """Why each device that did not come up did not -- for every UI to ask.

    A permanent failure (a denied open, a missing library, an unknown product)
    is also marked not worth retrying, until the next failure says otherwise.
    """

    def __init__(self) -> None:
        log.debug("ConnectIssues.__init__")
        # Devices that were discovered but failed to connect, keyed by VID:PID.
        # The model's queryable record of "what didn't come up, and why" — read
        # back via the DeviceConnectionIssues command (bus-pure, survives the
        # GUI not existing yet when the failure happened).
        self._connect_issues: dict[str, ConnectResult] = {}
        self._unretryable: set[str] = set()
        # Why the device scan itself failed -- no libusb, say -- or "".  No key:
        # a failed scan found nothing to name, which is why it is kept apart.
        self.scan_error = ""

    def note_scan(self, message: str) -> None:
        """Record why the device scan failed, or with ``""`` that it worked."""
        if message:
            log.warning("note_scan: the device scan failed: %s", message)
        elif self.scan_error:
            log.info("note_scan: the device scan works again (was: %s)",
                     self.scan_error)
        self.scan_error = message

    def retryable(self, key: str) -> bool:
        """Whether retrying *key* could help -- no permanent failure recorded."""
        retry = key not in self._unretryable
        frame_log.debug("retryable: %s -> %s", key, retry)
        return retry

    def reason(self, key: str) -> str:
        """Why *key*'s last connect failed, or ``""`` -- for error messages."""
        issue = self._connect_issues.get(key)
        frame_log.debug("reason: key=%s -> %s", key,
                        issue.message if issue is not None else "none")
        return issue.message if issue is not None else ""

    def note(self, result: ConnectResult, *,
             permanent: bool = False) -> None:
        """Record a failed connect so any UI can query why it didn't come up.

        *permanent* marks a failure retrying cannot fix (a denied open, a
        missing library, an unknown product): the reconnect watcher leaves it
        alone until the next failure says otherwise.
        """
        log.info("note: key=%s permanent=%s msg=%s",
                 result.key, permanent, result.message)
        self._connect_issues[result.key] = result
        if permanent:
            self._unretryable.add(result.key)
        else:
            self._unretryable.discard(result.key)

    def clear(self, key: str) -> None:
        """Drop a device's recorded failure (it connected, or it's gone)."""
        self._unretryable.discard(key)
        if self._connect_issues.pop(key, None) is not None:
            log.info("clear: key=%s", key)

    def current(self) -> list[ConnectResult]:
        """Current connect failures — the queryable model state."""
        log.debug("current: %d", len(self._connect_issues))
        return list(self._connect_issues.values())


class Connections:
    """The App's attached devices, their connections and their send workers."""

    def __init__(self, platform: Platform, settings: Settings, bus: CommandBus,
                 events: EventBus, scheduler: SendScheduler,
                 device_classes: Mapping[Wire, type[Device]],
                 new_watcher: Callable[[str], ReconnectWatcher]) -> None:
        log.debug("Connections.__init__: platform=%s", type(platform).__name__)
        self._platform = platform
        self._settings = settings
        self._bus = bus
        self._events = events
        self._device_classes = device_classes
        self.issues = ConnectIssues()
        self._new_watcher = new_watcher
        self.devices: dict[str, Device] = {}
        # Last scan's live DeviceInfo per key — carries the firmware fingerprint
        # (bcdDevice) that ``attach`` needs to resolve per-device quirks but the
        # static ProductInfo can't know.  Populated by DiscoverDevices.  (#228)
        self._scanned: dict[str, DeviceInfo] = {}
        # Panels worth waiting for: every one a scan found or that connected,
        # minus one the user let go (DisconnectDevice).  A permanent failure --
        # a denied open, a missing library -- is not retried (``issues.retryable``):
        # it stays that way until the user acts.  ``_was_connected`` only
        # picks the cadence: a panel that never answered is tried less often.
        self._wanted: set[str] = set()
        self._was_connected: set[str] = set()
        self._watchers: dict[str, ReconnectWatcher] = {}
        # Hotplug, resume and the reconnect watcher each run on their own
        # thread; two connects of one key at once would build two transports
        # and leak the first one's open handle.
        self._connect_lock = threading.RLock()
        # Hotplug listener — caller (daemon, GUI launcher, tests) decides
        # whether to ``start_hotplug``.  In-process CLI scripts that
        # only do one Command don't need it; the daemon and GUI do.
        self._hotplug_started = False
        # Whether the one-shot coldplug has run this process.  Tracks that it
        # RAN, not that it succeeded: ``start_session`` must not repeat a
        # discover the gui's splash worker already did, or a device that
        # failed to connect is retried and recorded twice.
        self._coldplug_done = False
        # A worker taking a panel's wire makes the panel worth waiting for; a
        # panel its sends lost is watched for.
        self.senders = SendWorkers(scheduler, self.devices, events,
                                   on_started=self._note_connected,
                                   on_lost=self.watch_for_return)

    @property
    def coldplug_done(self) -> bool:
        """Whether the one-shot coldplug has run in this process."""
        log.debug("coldplug_done: %s", self._coldplug_done)
        return self._coldplug_done

    def drop(self, key: str) -> None:
        """Stop *key*'s wire and close its device for good -- ``App.detach``'s
        device half, in its order.  Unlike :meth:`release_device` a failing
        disconnect raises: a deliberate let-go reports what went wrong."""
        log.debug("drop: %s", key)
        self.senders.stop(key)
        device = self.devices.pop(key, None)
        if device is not None:
            device.disconnect()

    def attach(self, vid: int, pid: int, *,
               quirk_transport: bool = False, unit: str = "") -> Device:
        """Build and cache a Device for (vid, pid).  Does not connect.

        Resolves the right transport for the device's wire via the
        Platform, then DI's it into the Device constructor.  Device
        classes never touch Platform — they only know their transport.

        *quirk_transport* opts in to a firmware's overriding transport (the
        HID output-report one, #228).  It is **off by default on purpose**:
        that override is keyed on ``(vid, pid, bcdDevice)``, and that
        fingerprint is NOT unique — Thermalright ships several panels as
        ``0416:5302`` firmware 4.07.  At least one of them (#267) handshakes
        correctly on the ordinary transport, at its true landscape size, while
        the override has never been confirmed to drive any real panel by
        anyone, including the reporter who supplied it.  So the proven path
        goes first and ``ConnectDevice`` retries with the override only if
        that fails — an unproven path can then only ever help.
        """
        log.info("attach: %04x:%04x quirk_transport=%s", vid, pid, quirk_transport)
        if (key := format_device_key(vid, pid, unit)) in self.devices:
            # Every caller releases first.  One that does not would open a
            # second transport -- refused, the first still holds the claim --
            # and overwrite the entry of the device that holds it, leaving the
            # panel unreachable until a restart (#334).
            log.warning("attach: %s is already attached -- refused, the "
                        "attached one keeps it", key)
            raise TransportError(f"{key} is already attached -- release it "
                                 "before attaching it again")
        info = find_product(vid, pid)
        if info is None:
            raise DeviceNotFoundError(
                f"Unknown product: {vid:04x}:{pid:04x}"
            )
        cls = self._device_classes[info.wire]
        quirks = self._quirks_for(vid, pid, unit)
        # WHICH transport a firmware needs is quirk knowledge, keyed on
        # (vid, pid, bcdDevice), so it is decided here.  OPENING it is the
        # Platform's job, so a stand-in platform scripts it like any other --
        # building HidApiTransport here let a mock reach a real panel.
        hid_reports = quirks.hid_reports and quirk_transport
        if hid_reports:
            log.info("attach: %04x:%04x retrying on HID output reports (quirk)",
                     vid, pid)
        elif quirks.hid_reports:
            log.debug("attach: %04x:%04x has a HID output-report quirk, "
                      "trying the ordinary transport first", vid, pid)
        transport = self._platform.open_transport(
            info.wire, vid, pid, unit=unit, hid_reports=hid_reports)
        device = cls(info, transport)
        # Hand down the OS-specific EACCES hint (resolved here, where Platform
        # is in scope) so the device's recovery tracker can surface it without
        # the device knowing which OS it's on.
        device.set_permission_hint(self._platform.permission_denied_hint())
        # Where this device may persist its own state — resolved through the
        # Paths port here, so no adapter has to reach for Path.home().
        device.set_state_dir(self._platform.paths().config_dir())
        # Inject firmware-specific overrides resolved from the live fingerprint.
        device.set_quirks(quirks)
        # WHICH of several identical units this is (#287).  Keyword with an
        # empty default, so the 31 existing call sites keep meaning exactly
        # what they meant: "the only one of this model".
        device.set_unit(unit)
        self.devices[device.key] = device
        log.debug("Connections.attach: %s → %s", device.key, cls.__name__)
        return device

    def remember_scan(self, infos: list[DeviceInfo]) -> None:
        """Cache the live DeviceInfo per key from a scan, so a later ``attach``
        can resolve firmware quirks from the fingerprint (bcdDevice).  (#228)"""
        log.debug("remember_scan: infos=%s", infos)
        for info in infos:
            self._scanned[info.key] = info

    def _quirks_for(self, vid: int, pid: int, unit: str = "") -> DeviceQuirks:
        """Resolve firmware quirks from the device's live fingerprint.

        Quirks are keyed on ``(vid, pid, bcdDevice)``, and bcdDevice comes off
        the USB descriptor — so it is knowable at connect time whether or not
        anything scanned first.  We look in the scan cache, and **enumerate to
        fill it when the key is missing** rather than assuming bcdDevice 0.

        That assumption was a real bug (#267).  ``DiscoverDevices`` is the only
        thing that populates the cache, and no CLI wire command runs it —
        ``trcc display color`` / ``load-theme`` / ``led render`` and
        ``trcc device connect`` all go straight to ``ConnectDevice``.  So a
        quirked panel got its quirks in the GUI (which discovers at splash) and
        none at all from the CLI: the Frozen Warframe SE was sent the very init
        packet its quirk exists to suppress, rebooted mid-connect, and the
        frame went to a device that was no longer listening — "153600 bytes
        sent", blank screen.  A Command must not behave differently because
        some *other* Command happened to run first.

        Best-effort: an enumeration failure logs and falls back to the empty
        default, because a quirk lookup must never be the thing that breaks a
        connect.
        """
        # The scan caches a twin under ``vid:pid@unit`` (#287), so the lookup
        # must build the SAME key or every twin misses and gets bcdDevice 0.
        key = format_device_key(vid, pid, unit)
        if key not in self._scanned:
            log.debug("_quirks_for: %s not scanned — enumerating for its "
                      "fingerprint", key)
            try:
                self.remember_scan(self._platform.scan_devices())
            except Exception as e:
                log.warning("_quirks_for: scan for %s failed (%s) — resolving "
                            "quirks without a fingerprint", key, e)
        info = self._scanned.get(key)
        bcd = info.bcd_device if info is not None else 0
        log.debug("_quirks_for: %s bcdDevice=0x%04x", key, bcd)
        return quirks_for(vid, pid, bcd)

    def get(self, key: str) -> Device:
        """Look up an attached device.  Raises if not attached."""
        # Per-frame: the render path looks the device up on every tick, so this
        # was 16 records/second and 37% of everything a default log still
        # wrote after the frame family was gated.  It was missed because
        # app.py was excluded wholesale to special-case ``dispatch`` below.
        frame_log.debug("get: key=%s", key)
        device = self.devices.get(key)
        if device is None:
            # Say WHY when a connect was tried: "permission denied on
            # /dev/sg1" is the whole diagnosis for hardware we do not own.
            reason = self.issues.reason(key)
            raise DeviceNotFoundError(
                f"Not attached: {key}" + (f" — {reason}" if reason else ""))
        return device

    def connecting(self) -> AbstractContextManager[bool]:
        """Held around every connect: one at a time per App (reentrant)."""
        log.debug("connecting: the App's connect lock")
        return self._connect_lock

    def connect_unit(self, key: str) -> ConnectResult:
        """Connect one unit unless it already is; release a dead one first.

        THE connect path, under ``_connect_lock``: hotplug, a wake, the
        reconnect watcher and ``EnsureConnected`` (every Command that connects
        first) all come here.  ``EnsureConnected`` used to dispatch
        ``ConnectDevice`` on its own, so a UI action during a loss could run
        a second connect beside the watcher's -- on SCSI the single-owner claim
        fails one, and that one's cleanup released the device by KEY.

        A panel that does not come up is waited for (:meth:`watch_for_return`):
        a usb add can land before its SCSI node exists, and a panel a VM holds
        has none until it is handed back -- with no event to say so.

        A unit the user released (``DeviceSettings.released``) is left alone:
        every automatic connect comes through here, and only ``ConnectDevice``
        takes it back (#317).
        """
        if self._settings.for_device(key).released:
            log.info("connect_unit: %s was released by the user -- left alone",
                     key)
            return ConnectResult(
                ok=False, key=key,
                message=f"{key} is released -- `trcc device connect {key}` "
                        "takes it back")
        with self._connect_lock:
            existing = self.devices.get(key)
            if existing is not None and existing.is_connected:
                log.debug("connect_unit: %s already connected", key)
                return ConnectResult(ok=True, key=key,
                                     message=f"{key} already connected")
            if existing is not None:
                # Present but DEAD: the detach event never arrived (coalesced
                # or dropped udev event, or a monitor that only reports adds).
                # The entry is a corpse holding a stale transport, so tear it
                # down rather than bail — bailing here was the #254 / #246 bug.
                log.info("connect_unit: %s present but not connected — "
                         "releasing stale transport before reconnect", key)
                self.release_device(key)
            log.info("connect_unit: connecting %s", key)
            from ..core.commands import ConnectDevice
            result = self._bus.dispatch(ConnectDevice(key=key))
        if not result.ok:
            self.watch_for_return(key)
        return result

    def try_reconnect(self, key: str) -> bool:
        """One reconnect attempt for the watcher; True once *key* is connected."""
        self.connect_unit(key)
        device = self.devices.get(key)
        connected = device is not None and device.is_connected
        log.debug("try_reconnect: %s -> %s", key, connected)
        return connected

    def release_device(self, key: str) -> None:
        """Stop the sender and close a dead transport, keeping the content.

        Public because ``ConnectDevice`` needs it too: a handshake that fails
        while a lost panel is being retried must drop only the half-made
        device -- ``detach`` there threw away the theme and stopped the cast,
        slideshow or stream the panel was coming back to.

        The teardown half of a replug.  Deliberately NOT :meth:`detach` —
        that also drops ``active_themes`` / ``led_runtime`` / media /
        slideshow, so the panel would come back BLANK.  Same choice
        :meth:`on_system_resumed` makes: release only what the vanished USB
        node invalidated, so the next render repaints the same content.

        Sender first, then close, matching :meth:`detach` — otherwise an
        in-flight write races the disconnect.
        """
        self.senders.stop(key)
        device = self.devices.pop(key, None)
        if device is None:
            return
        try:
            device.disconnect()
        except Exception:
            log.exception("release_device: disconnect %s raised", key)

    def _note_connected(self, key: str) -> None:
        """A send worker took *key*'s wire: the panel is worth waiting for,
        and has been connected -- what picks a reconnect's cadence."""
        log.debug("_note_connected: %s", key)
        self._wanted.add(key)
        self._was_connected.add(key)

    def watch_for_return(self, key: str) -> None:
        """Keep retrying *key* until it connects (see ``ReconnectWatcher``)."""
        if key not in self._wanted or not self.issues.retryable(key):
            log.debug("watch_for_return: %s not waited for (wanted=%s "
                      "retryable=%s)", key, key in self._wanted,
                      self.issues.retryable(key))
            return
        watcher = self._watchers.get(key)
        if watcher is None:
            watcher = self._watchers[key] = self._new_watcher(key)
            self.senders.add_task(watcher)
        watcher.arm(slow=key not in self._was_connected)

    def wants(self, key: str) -> bool:
        """Whether *key* is a panel this App waits for: one a scan found or
        that connected -- attached now or not (another program may hold it)."""
        wanted = key in self._wanted
        log.debug("wants: %s -> %s", key, wanted)
        return wanted

    def stop_watching(self, key: str, *, forget: bool = False) -> None:
        """Stop retrying *key*; *forget* also drops it from the panels it had."""
        log.info("stop_watching: %s forget=%s", key, forget)
        if (watcher := self._watchers.get(key)) is not None:
            watcher.disarm()
        if forget:
            self._wanted.discard(key)

    def on_device_detached(self, event: DeviceDetached) -> None:
        """Hotplug ``DeviceDetached`` → release the handle the unplug killed.

        Without this the device stayed in ``self.devices`` holding a dead
        transport, so (a) its ``DeviceSender`` spun forever logging a write
        failure every ~150 ms, and (b) the replug's ``DeviceAttached`` hit the
        "already connected" guard and never reconnected — the panel only
        recovered by restarting the process (#254, #246).

        The fast path is unchanged.  A monitor publishes the plain ``vid:pid``,
        which never names one of two identical coolers (#287) — so when units
        of the model are still attached afterwards, the scan decides which one
        left.  Only then: reconciling a lone cooler would rescan a device that
        may still be mid-unplug and reconnect it.
        """
        # Unplugged: its replug announces itself, so stop polling for it.
        self.stop_watching(event.key)
        if event.key in self.devices:
            log.info("_on_device_detached: %s unplugged — stopping sender + "
                     "releasing stale transport", event.key)
            self.release_device(event.key)
        if self._attached_units(event.vid, event.pid):
            self._reconcile(event.vid, event.pid, fallback="")
        else:
            log.debug("_on_device_detached: %s — nothing left attached",
                      event.key)

    def on_device_attached(self, event: DeviceAttached) -> None:
        """Hotplug ``DeviceAttached`` → connect every unit of that model.

        Runs on the hotplug poll thread (same off-main-thread pattern the
        splash ``BootstrapWorker`` already uses for ``ConnectDevice``).  A
        genuinely-connected device is a no-op, so coldplug replays and
        duplicate adds stay idempotent.  On success ``ConnectDevice`` emits
        ``DeviceConnected``, which UIs already observe.

        Reconciled through a scan rather than trusting ``event.key``: that is
        the plain ``vid:pid``, and when a SECOND identical cooler arrives the
        first must be re-keyed to its port and both connected (#287).
        """
        log.info("_on_device_attached: %s", event.key)
        self._reconcile(event.vid, event.pid, fallback=event.key)

    def _attached_units(self, vid: int, pid: int) -> list[str]:
        """Keys in ``self.devices`` that are units of this model."""
        keys = [k for k in self.devices if parse_device_key(k)[:2] == (vid, pid)]
        log.debug("_attached_units: %04x:%04x -> %s", vid, pid, keys)
        return keys

    def _reconcile(self, vid: int, pid: int, *, fallback: str) -> None:
        """Make ``self.devices`` match a fresh scan, for ONE model.

        Releases every attached unit the scan no longer shows — gone, or
        re-keyed because a twin arrived or left — then connects every scanned
        unit that is not connected.  With one cooler that is exactly the old
        attach path.  ``fallback`` is connected when the scan does not show the
        model yet (an arrival can outrun enumeration), so a lone cooler never
        loses hotplug to a slow scan; empty means "connect nothing".
        """
        scan = self._platform.scan_devices()
        self.remember_scan(scan)
        live = [i.key for i in scan if (i.vid, i.pid) == (vid, pid)]
        if not live and fallback:
            live = [fallback]
        log.info("_reconcile: %04x:%04x live=%s attached=%s",
                 vid, pid, live, self._attached_units(vid, pid))
        self._wanted.update(live)
        for key in self._attached_units(vid, pid):
            if key not in live:
                log.info("_reconcile: %s no longer scanned — releasing", key)
                self.release_device(key)
        # A unit key the scan does not show is gone for good: when a twin
        # leaves, the survivor is re-keyed to the plain vid:pid, so a watcher
        # on the old ``vid:pid@unit`` would retry a key nothing will answer.
        for key in [k for k in self._watchers
                    if parse_device_key(k)[:2] == (vid, pid) and k not in live]:
            self.stop_watching(key)
        for key in live:
            self.connect_unit(key)

    def on_system_resumed(self, _event: Any) -> None:
        """``SystemResumed`` → reconnect every attached device after wake.

        Runs on the power-listener thread — the same off-main-thread pattern
        ``on_device_attached`` uses to dispatch ``ConnectDevice``.  The device
        is already in ``self.devices`` with a STALE transport, so we rebuild it
        like a replug: stop the old send worker (it is bound to the dead device),
        release the stale transport, then ``ConnectDevice`` re-attaches a fresh
        device + transport, re-handshakes, starts a new sender and emits
        ``DeviceConnected``.  We deliberately do NOT ``detach`` — that would drop
        the active theme / LED runtime and the panel would come back blank;
        keeping them lets the metrics / LED-animation loops and render observers
        repaint the same content on the next tick.  So both the LED segment
        displays and the LCD panels recover without a manual restart (#189).

        A single-session panel (``DeviceQuirks.single_session``) is left alone:
        a reopen wedges that firmware until a replug (#228).  Only the Warframe
        SE keeps it -- a 4.07 panel that answers the ordinary handshake drops
        it, and is reopened here like any other (#228 run A/B, 2026-10-23).

        The reconnect is :meth:`connect_unit`, the replug's own path, so a
        panel whose node is late after the wake is retried by the reconnect
        watcher.  It used to be one ``ConnectDevice``: a node not back yet
        failed it, and the panel stayed dark until a restart.  The stale
        transport is closed first because it still LOOKS open, which
        ``connect_unit`` would take for connected.
        """
        keys = list(self.devices)
        log.info("_on_system_resumed: reconnecting %d device(s) after wake", len(keys))
        for key in keys:
            with self._connect_lock:
                old = self.devices.get(key)
                if old is not None and old.quirks.single_session:
                    # A reopen wedges it until a replug (#228).  If the wake
                    # reset it off the bus, its next write fails ENODEV and
                    # the send path disconnects it, so the App watches for its
                    # return (#323).  Whether a fresh open then works on this
                    # firmware is unmeasured.
                    log.info("_on_system_resumed: %s keeps its session -- a "
                             "reopen wedges this firmware", key)
                    continue
                log.info("_on_system_resumed: %s — stale transport after "
                         "suspend, stop sender + reopen", key)
                self.senders.stop(key)
                if old is not None:
                    try:
                        old.disconnect()
                    except Exception:
                        log.exception("_on_system_resumed: disconnect %s raised",
                                      key)
                self.connect_unit(key)

    def discover_and_connect(
        self, on_progress: Callable[[str], None] | None = None,
    ) -> None:
        """Coldplug: discover attached devices and connect each.

        Dispatches ``DiscoverDevices`` (enumerate the registry against live
        USB), then ``ConnectDevice(key=…)`` per product (attach transport +
        handshake).  Only the connect step populates ``self.devices``, which
        every UI's sidebar / device picker reads — without this loop a
        long-lived UI starts empty and every device-keyed dispatch errors with
        "Not attached: vid:pid".  Long-lived UIs (gui / qtgui) call this once
        on startup; ``start_hotplug`` handles live changes afterwards; one-shot
        CLI scripts skip it.  ``on_progress`` receives a human string per step
        (splash display); connect *failures* are logged + recorded on the App
        model (queried via ``DeviceConnectionIssues``), never raised.
        """
        from ..core.commands import DiscoverDevices

        def _say(message: str) -> None:
            log.debug("_say: message=%s", message)
            if on_progress is not None:
                on_progress(message)

        log.info("discover_and_connect: starting coldplug")
        self._coldplug_done = True
        _say("Discovering devices…")
        result = self._bus.dispatch(DiscoverDevices())
        # A scan that failed found nothing to connect, and nothing would say
        # why: the window read "0 devices" with no libusb (2026-12-02).  Kept
        # for a UI that opens later; published for the ones already open.
        self.issues.note_scan("" if result.ok else result.message)
        if not result.ok:
            self._events.publish(ErrorOccurred(message=result.message, kind="scan"))
        # Connect each scanned UNIT, not each catalog product: two identical
        # coolers are one product and two units, and only the scan's key
        # carries the port that tells them apart (#287).  Iterating products
        # attached the same model twice, unit-less, into one Device.
        for key, product in result.units():
            _say(f"Connecting {product.vendor} {product.product}…")
            # Through the replug's path: a panel that is not ready when TRCC
            # starts -- a VM holding it, a node still coming -- is waited for.
            self._wanted.add(key)
            self.connect_unit(key)
        log.info(
            "discover_and_connect: %d product(s) discovered, %d attached",
            len(result.products), len(self.devices),
        )

    def start_hotplug(self) -> None:
        """Start the OS hotplug listener (idempotent).

        Translates udev / kernel events into ``DeviceAttached`` /
        ``DeviceDetached`` events on ``self._events``.  Long-lived
        processes (daemon, GUI) should call this once on startup;
        one-shot CLI scripts can skip it.
        """
        log.info("start_hotplug: started=%s", self._hotplug_started)
        if self._hotplug_started:
            return
        self._platform.hotplug().start(self._events)
        self._hotplug_started = True

    def stop_hotplug(self) -> None:
        """Stop the hotplug listener (idempotent)."""
        log.info("stop_hotplug: started=%s", self._hotplug_started)
        if not self._hotplug_started:
            return
        self._platform.hotplug().stop()
        self._hotplug_started = False

