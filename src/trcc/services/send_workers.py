"""Every attached panel's send worker, and the one scheduler that drives them.

A device's USB wire has exactly one owner: its :class:`DeviceSender`, which
serializes every write and resends a volatile panel's frame (see
``doc/SEND_FOUNDATION.md``).  This class holds those workers by device key --
read it like the ``dict`` it used to be on the App -- and the
:class:`SendScheduler` that drives them, which also drives any other periodic
task (a screencast, a slideshow) under a namespaced key.

It knows nothing about reconnecting.  What a panel's connection means to the
rest of the App is told through two callbacks: *on_started* when a worker
takes a panel's wire, *on_lost* when that panel has just become unusable.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from ..core.errors import TransportError
from ..core.events import DeviceDisconnected, ErrorOccurred
from ..core.logs import per_frame
from .device_sender import DeviceSender

if TYPE_CHECKING:
    from ..core.events import EventBus
    from ..core.ports import Device, SendScheduler, SendTask

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


class SendWorkers(Mapping[str, DeviceSender]):
    """The send worker of each attached panel, by key, and their scheduler."""

    def __init__(self, scheduler: SendScheduler, devices: Mapping[str, Device],
                 events: EventBus, on_started: Callable[[str], None],
                 on_lost: Callable[[str], None]) -> None:
        log.debug("SendWorkers.__init__: scheduler=%s", type(scheduler).__name__)
        self._scheduler = scheduler
        self._devices = devices
        self._events = events
        self._on_started = on_started
        self._on_lost = on_lost
        self._senders: dict[str, DeviceSender] = {}
        # Panels a send found unusable since their last connect -- so the loss
        # is announced ONCE, however many frames were still in flight.
        self._lost: set[str] = set()

    def __getitem__(self, key: str) -> DeviceSender:
        frame_log.debug("SendWorkers[%s]", key)
        return self._senders[key]

    def __iter__(self) -> Iterator[str]:
        frame_log.debug("SendWorkers.__iter__: %d", len(self._senders))
        return iter(self._senders)

    def __len__(self) -> int:
        return len(self._senders)

    def start(self, key: str) -> None:
        """Create + start the per-device send worker (idempotent).

        Called after a successful ``ConnectDevice`` handshake.  The worker
        owns the device's wire from here until ``stop``.
        """
        device = self._devices.get(key)
        if device is None:
            log.warning("start: %s not attached", key)
            return
        existing = self._senders.get(key)
        if existing is not None:
            if existing.device is device:
                return
            # A sender for a device we no longer hold.  An unstable replug
            # produces several `add` events in a row, and this method runs on
            # the hotplug thread: one pass can register a sender just after
            # another has released the device it was built for.  Treating
            # "a sender exists" as "the right sender exists" then wedged the
            # panel permanently — the stale worker logged `send() called
            # before connect()` thousands of times while the freshly
            # reconnected device never got a worker at all, because this
            # returned early.  Only killing the process recovered it (#254).
            log.warning(
                "start: %s has a sender bound to a released device — "
                "replacing it (unstable replug)", key,
            )
            self.stop(key)
        sender = DeviceSender(
            device, volatile=device.needs_keepalive,
            keepalive_interval=device.keepalive_interval,
            on_failure=self._on_failure,
        )
        self._lost.discard(key)
        self._on_started(key)
        self._senders[key] = sender
        self._scheduler.add(sender)
        log.info("start: %s volatile=%s interval=%.3fs", key,
                 device.needs_keepalive, device.keepalive_interval)

    def _on_failure(self, key: str, exc: BaseException | None) -> None:
        """A worker's fire-and-forget write failed — publish the same events a
        Command's ``except TransportError`` would (the producer that submitted
        it isn't waiting, so the sender routes the failure here)."""
        if exc is None:
            log.debug("_on_failure: %s write returned False", key)
        elif key in self._lost:
            # Every window was told when it was lost; an error per frame
            # after that is the same news on repeat.
            frame_log.debug("_on_failure: %s still lost: %s", key, exc)
        else:
            self._events.publish(ErrorOccurred(
                message=str(exc), kind="transport", key=key,
            ))
        # Both: the frame that finds a re-open impossible RETURNS False, and
        # since producers stop at the next one, it is the only one that will.
        self.note_lost(key)

    def note_lost(self, key: str) -> None:
        """A send just failed on *key* -- if its panel is now unusable, say so ONCE.

        The device decides, not the exception: a panel closes its own transport
        both at the recovery threshold (``DeviceDisconnectedError``) and when a
        ``_reconnect`` cannot re-open (a plain ``TransportError``, every frame
        after).  Keying on the exception type missed the second for good, so
        on 2026-10-06 no window was ever told the panel had gone.
        """
        device = self._devices.get(key)
        if device is None or device.is_connected or key in self._lost:
            log.debug("note_lost: %s — nothing new (attached=%s lost=%s)",
                      key, device is not None, key in self._lost)
            return
        self._lost.add(key)
        log.warning("note_lost: %s lost its connection", key)
        self._events.publish(DeviceDisconnected(key=key))
        self._on_lost(key)

    def forget_lost(self, key: str) -> None:
        """*key* was let go on purpose: a later loss is news again."""
        log.debug("forget_lost: %s (was lost=%s)", key, key in self._lost)
        self._lost.discard(key)

    def add_task(self, task: SendTask) -> None:
        """Drive *task* on the shared scheduler.

        The scheduler is not device-senders-only: its contract is
        ``key``/``wait``/``wake``/``run_once``, which is a periodic task and
        says nothing about writing. This is the seam for anything else that
        needs a cadence without owning a thread — the screencast driver is the
        first. Such a task MUST use a namespaced key: the scheduler evicts by
        key, so a bare device key would stop that device's own sender.
        """
        log.info("add_task: %s", task.key)
        self._scheduler.add(task)

    def remove_task(self, key: str) -> None:
        """Stop driving the task registered under *key* (idempotent)."""
        log.info("remove_task: %s", key)
        self._scheduler.remove(key)

    def drop_tasks(self, keys: Iterable[str]) -> None:
        """Stop driving every task in *keys*, in order (idempotent) -- the
        drivers of a panel being let go.  One line here: the scheduler already
        records each removal, and a per-key line on top doubled it on every
        disconnect."""
        keys = list(keys)
        log.debug("drop_tasks: %s", keys)
        for key in keys:
            self._scheduler.remove(key)

    def stop(self, key: str) -> None:
        """Stop + drop the send worker for *key* (idempotent) -- the WIRE only.

        What plays on the panel is ``App.stop_sources``.  A panel that blinks
        -- a wake, a replug, a VM taking it -- loses its wire and keeps its
        source, the way a monitor does: this used to drop the screencast,
        slideshow and stream drivers too, and since a reconnect restores
        nothing a panel still has a theme for, every wake ended a running
        cast, slideshow or stream for good (measured 2026-10-06).
        """
        sender = self._senders.pop(key, None)
        if sender is None:
            log.debug("stop: %s has no sender", key)
            return
        log.info("stop: %s", key)
        self._scheduler.remove(key)

    def send(self, key: str, payload: Any, *, wait: bool = True) -> bool:
        """Submit a frame to a device's send worker.

        The single funnel for every wire write.  ``wait=True`` (default)
        blocks for the device's success bool — one-shot CLI/API sends;
        ``wait=False`` is fire-and-forget for the per-frame hot path.
        """
        sender = self._senders.get(key)
        if sender is None:
            log.warning("send: no sender for %s (not connected?)", key)
            return False
        if not wait:
            return sender.submit(payload, wait=False)   # failures: on_failure
        try:
            ok = sender.submit(payload, wait=True)
        except TransportError:
            self.note_lost(key)
            raise
        if not ok:
            self.note_lost(key)
        return ok

    def exclusive_wire(self, key: str) -> AbstractContextManager[None]:
        """Context manager holding a device's wire exclusively for a
        multi-frame upload (boot animation), so the worker's frame/keepalive
        writes can't interleave.  ``nullcontext`` when there's no sender."""
        sender = self._senders.get(key)
        if sender is None:
            log.debug("exclusive_wire: no sender for %s — nullcontext", key)
            return nullcontext()
        return sender.exclusive()

    def shutdown(self) -> None:
        """Stop the scheduler and every task it drives (app teardown)."""
        log.info("shutdown: %d sender(s)", len(self._senders))
        self._scheduler.shutdown()
