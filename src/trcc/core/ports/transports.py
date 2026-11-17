"""Transports — byte movers, one ABC per wire family."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import TypeVar

log = logging.getLogger(__name__)


# Any buffer a bulk write accepts.  Kept 3.10-safe (``collections.abc.Buffer``
# is 3.12+, but the install gate is >=3.10) so callers can hand a zero-copy
# ``memoryview`` slice of a large frame without a per-chunk copy.
WriteBuffer = bytes | bytearray | memoryview


# =========================================================================
# Transports — byte movers, one ABC per wire family
# =========================================================================
#
# Two transport families cover every protocol:
#
#   BulkTransport  — raw USB bulk/interrupt read/write (HID, BULK, LY, LED)
#   ScsiTransport  — SCSI CDB + data phase, kernel-native where possible
#                    (Linux SG_IO, Windows DeviceIoControl, macOS/BSD BOT)
#
# Protocols hold one of these; they don't care which OS subclass is
# injected.  Platform.open(vid, pid, wire) returns the right transport
# for (OS, wire).


class BulkTransport(ABC):
    """Abstract USB bulk/interrupt transport.  One per open device handle.

    **Deliberately not a context manager**, though ``open``/``close`` looks like
    one.  The handle's life is owned by the DEVICE lifecycle: ``_open_transport``
    runs on connect and ``disconnect`` closes it, with the handshake, hundreds of
    frames and the keepalive loop in between — different methods, different user
    actions, minutes or hours apart.  That does not fit inside a ``with`` block,
    and a scoped protocol here invites ``with transport:`` inside ``send()``,
    which closes the wire mid-stream.

    Both concrete transports carried ``__enter__``/``__exit__`` with ZERO callers
    anywhere in ``src``, ``tests`` or ``dev`` (removed 2026-09-15).  They were
    also unreachable through this port, so a caller holding the abstraction could
    never have used them.
    """

    @abstractmethod
    def open(self) -> bool:
        """Open the device and claim interface.  True on success."""

    @abstractmethod
    def close(self) -> None:
        """Release interface and close the handle."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        """Whether the transport currently holds an open handle."""

    @abstractmethod
    def write(self, endpoint: int, data: WriteBuffer,
              timeout_ms: int = 100) -> int:
        """Bulk-write a buffer to an OUT endpoint.  Returns bytes transferred.

        Accepts any buffer (``bytes``/``bytearray``/``memoryview``) so callers
        can hand a zero-copy ``memoryview`` slice of a large frame — the HID
        frame path chunks a 154 KB packet ~300×/frame and must not re-copy it.
        """

    @abstractmethod
    def read(self, endpoint: int, length: int,
             timeout_ms: int = 100) -> bytes:
        """Bulk-read up to *length* bytes from an IN endpoint."""

    def reconfigure(self) -> None:
        """Set the device's configuration again, as if just opened -- the C#'s
        ALi worker does before every handshake.  Nothing, by default."""
        log.debug("%s.reconfigure: nothing to do", type(self).__name__)

    def exchange(self, out_endpoint: int, data: WriteBuffer, in_endpoint: int,
                 length: int, timeout_ms: int = 100) -> bytes:
        """Write *data*, then read up to *length* bytes -- one request and its
        reply.  A transport that can post the read before the write does
        (the C#'s ALi worker); by default, one after the other."""
        log.debug("%s.exchange: write %d byte(s), then read %d",
                  type(self).__name__, len(data), length)
        self.write(out_endpoint, data, timeout_ms)
        return self.read(in_endpoint, length, timeout_ms)


class ScsiTransport(ABC):
    """Abstract SCSI transport.  One per open device handle.

    Uses CDB-level primitives so the kernel (Linux SG_IO, Windows
    DeviceIoControl) can bundle CDB + data + status in a single syscall
    where the OS supports it.  macOS/BSD fall back to userspace BOT.
    """

    @abstractmethod
    def open(self) -> bool:
        """Open the device.  True on success."""

    @abstractmethod
    def close(self) -> None:
        """Release resources."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        """Whether the transport currently holds an open handle."""

    @abstractmethod
    def send_cdb(self, cdb: bytes, data: bytes,
                 timeout_ms: int = 5000) -> bool:
        """Send a 16-byte CDB with a data-out payload.  True on CSW status 0.

        A failed command returns False (soft: the next frame retries).  A
        device that is GONE raises a disconnect-class error instead, so the
        recovery threshold can mark it lost."""

    @abstractmethod
    def read_cdb(self, cdb: bytes, length: int,
                 timeout_ms: int = 5000) -> bytes:
        """Send a 16-byte CDB and read *length* bytes of data-in."""


# Transport type variable — constrained to the two transport ABCs.
# Each Device subclass binds T to the transport it needs, so
# `self._transport.write(...)` narrows correctly per device.
T = TypeVar("T", BulkTransport, ScsiTransport)

# Any transport a Platform can hand back.  The two ABCs describe genuinely
# different protocols and deliberately share no base — this union is what
# `Platform.open_transport` returns, so the port stays wire-agnostic while
# the caller still gets a precisely-typed object.
Transport = BulkTransport | ScsiTransport
