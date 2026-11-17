"""RGB hardware — the SMBus, RAM lighting access, and mirrors of the cooler."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from ..models import BoardIdentity, HidInterface, RamAccessState, RamAccessStatus

log = logging.getLogger(__name__)


# =========================================================================
# SmBus — the chipset bus RGB memory's lighting controller answers on
# =========================================================================

#: The longest SMBus block: 32 bytes after its length byte.
SMBUS_BLOCK_MAX = 32


class SmBus(ABC):
    """One SMBus: byte reads and writes, and block writes, to one address.

    Concrete: ``LinuxSmBus`` (``adapters/system/_smbus.py``, ``/dev/i2c-N``),
    opened by ``Platform.smbuses``.  Every failure is an ``OSError``.
    """

    def __init__(self, number: int) -> None:
        log.debug("SmBus.__init__: i2c-%d", number)
        #: The OS's number for this bus -- ``i2c-3`` is 3.
        self.number = number

    @abstractmethod
    def read_byte_data(self, address: int, register: int) -> int:
        """One byte from *register* of the chip at *address*."""

    @abstractmethod
    def write_byte_data(self, address: int, register: int, value: int) -> None:
        """One byte to *register* of the chip at *address*."""

    @abstractmethod
    def write_block_data(self, address: int, register: int,
                         data: bytes) -> None:
        """Up to ``SMBUS_BLOCK_MAX`` bytes to *register*, as one block write."""

    @abstractmethod
    def close(self) -> None:
        """Release the bus."""


# =========================================================================
# RgbMirror — another RGB system that shows what the cooler shows (#160)
# =========================================================================


class RamAccess(ABC):
    """The opt-in grant that lets this user reach RGB memory's bus.

    Concrete: ``LinuxRamAccess`` (``adapters/system/_ram_access.py``).  The
    bus also carries the memory's own settings chips, so access is never
    given by default: ``enable`` asks for a password.  ``status`` reads files
    only -- it never touches the bus.
    """

    @abstractmethod
    def status(self) -> RamAccessStatus:
        """Where this user stands, from the filesystem alone."""

    @abstractmethod
    def enable(self) -> RamAccessStatus:
        """Install the grant -- a password prompt -- and say what changed."""

    @abstractmethod
    def disable(self) -> RamAccessStatus:
        """Remove the grant and take the access back."""


class _NoRamAccess(RamAccess):
    """An OS TRCC cannot open the memory's bus on yet: every answer says so."""

    def __init__(self, os_name: str) -> None:
        log.debug("_NoRamAccess: %s", os_name)
        # *os_name* is a class name (WindowsPlatform): the log's, never the user's.
        self._status = RamAccessStatus(
            RamAccessState.UNSUPPORTED,
            "RAM lighting is not available on this system yet")

    def status(self) -> RamAccessStatus:
        log.debug("_NoRamAccess.status")
        return self._status

    def enable(self) -> RamAccessStatus:
        log.info("_NoRamAccess.enable: %s", self._status.message)
        return self._status

    def disable(self) -> RamAccessStatus:
        log.info("_NoRamAccess.disable: %s", self._status.message)
        return self._status


class ModuleDevices(ABC):
    """Letting this user reach an installed module's USB devices -- what its
    ``devices`` ask needs of the OS once the user accepted them.

    Concrete: ``LinuxModuleDevices`` (``adapters/system/_module_devices.py``);
    an OS where any program may open a USB device needs nothing
    (``OpenModuleDevices``).  An OS names its own in ``Platform.MODULE_DEVICES``.
    """

    @abstractmethod
    def grant(self, key: str, devices: tuple[str, ...]) -> str:
        """Let this user reach module *key*'s *devices*, in place of what it
        had before (none: take it back) -- it may ask for a password.  "" when
        they are reachable; otherwise what stands in the way, for the user."""

    @abstractmethod
    def revoke(self, key: str) -> None:
        """Take back what module *key* was granted; nothing, when nothing was."""

    @abstractmethod
    def locked(self, key: str, devices: tuple[str, ...]) -> str:
        """Why this user cannot reach module *key*'s *devices* yet -- "" when
        it can.  Only reads: never asks for a password."""


class OpenModuleDevices(ModuleDevices):
    """An OS where any program the user runs may open a USB device: nothing
    to grant, nothing to take back."""

    def grant(self, key: str, devices: tuple[str, ...]) -> str:
        log.info("OpenModuleDevices.grant: %s %s -- open to every program here",
                 key, devices)
        return ""

    def revoke(self, key: str) -> None:
        log.debug("OpenModuleDevices.revoke: %s -- nothing was granted", key)

    def locked(self, key: str, devices: tuple[str, ...]) -> str:
        log.debug("OpenModuleDevices.locked: %s -- open to every program", key)
        return ""


class _NoModuleDevices(ModuleDevices):
    """An OS where TRCC cannot let a module reach its devices yet."""

    def __init__(self, os_name: str) -> None:
        # *os_name* is a class name (BsdOS): the log's, never the user's.
        log.debug("_NoModuleDevices: %s", os_name)

    def grant(self, key: str, devices: tuple[str, ...]) -> str:
        if devices:
            log.warning("_NoModuleDevices.grant: %s %s -- not on this system yet",
                        key, devices)
        else:
            log.debug("_NoModuleDevices.grant: %s names no devices", key)
        return self.locked(key, devices)

    def locked(self, key: str, devices: tuple[str, ...]) -> str:
        log.debug("_NoModuleDevices.locked: %s %s", key, devices)
        return ("" if not devices else
                "TRCC cannot unlock a module's USB devices on this system yet")

    def revoke(self, key: str) -> None:
        log.debug("_NoModuleDevices.revoke: %s -- nothing was granted", key)


class AppService(ABC):
    """The App as this user's OS service -- when one is installed, the one
    owner of the App: a UI that finds no App starts it, rather than spawning
    one of its own in whatever terminal or editor launched the UI.

    A UI-spawned App beside an installed service ran outside it, so it died
    with that terminal instead of outliving a logout (#311), and the service's
    own daemon, refused, was restarted every 5 s (2026-11-04).

    Concrete: ``SystemdUserService`` (``adapters/system/_autostart.py``).  An
    OS names its own in ``Platform.APP_SERVICE``.
    """

    @abstractmethod
    def runs_this_install(self) -> bool:
        """Installed, switched on, and starting THIS install's App -- a
        service of another install would start other code."""

    @abstractmethod
    def start(self) -> bool:
        """Ask the OS to start it; True when it took the request."""

    @abstractmethod
    def stop(self) -> bool:
        """Ask the OS to stop it; True when it took the request."""


class RgbHardware(ABC):
    """What Find reads to spot RGB controllers.

    Concrete: ``SysfsRgbHardware`` (``adapters/system/_rgb_hardware.py``).
    Nothing here opens a device: both answers come from what the OS already
    publishes, so a Find that lists every HID interface disturbs none.
    """

    @abstractmethod
    def board(self) -> BoardIdentity | None:
        """The motherboard's DMI names; None where the OS gives none."""

    @abstractmethod
    def hid_interfaces(self) -> tuple[HidInterface, ...]:
        """Every USB HID interface, read without opening any."""


class _NoRgbHardware(RgbHardware):
    """An OS TRCC has no way to look on yet: nothing is there to find."""

    def __init__(self, os_name: str) -> None:
        log.debug("_NoRgbHardware: %s", os_name)

    def board(self) -> BoardIdentity | None:
        log.debug("_NoRgbHardware.board")
        return None

    def hid_interfaces(self) -> tuple[HidInterface, ...]:
        log.debug("_NoRgbHardware.hid_interfaces")
        return ()
