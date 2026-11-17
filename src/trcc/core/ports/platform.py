"""Platform — the OS root, and the OS services it hands out."""
from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn

from ..logs import per_frame
from .rgb import _NoModuleDevices, _NoRamAccess, _NoRgbHardware

if TYPE_CHECKING:
    from ..events import EventBus
    from ..models import DeviceInfo, DisplaySession, UsbPowerState, Wire
    from .modules import _C, GlSurface, ScreenCapture, SoundInput
    from .paths import Paths
    from .rgb import AppService, ModuleDevices, RamAccess, RgbHardware, SmBus
    from .sensors import SensorEnumerator
    from .transports import Transport

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# HttpFetcher — minimal HTTP GET, abstracted so tests can intercept
# =========================================================================


class HttpFetcher(ABC):
    """Tiny port for "fetch bytes from URL" used by cloud-theme adapters.

    Separate from full ``requests``/``httpx`` use because next/'s needs
    are minimal — GET a small/medium body with a timeout, multi-server
    fallback handled by the caller.  Tests inject a fake that returns
    canned bytes; production uses ``UrllibHttpFetcher``.
    """

    @abstractmethod
    def fetch(
        self, url: str, timeout_s: float = 30.0, max_bytes: int | None = None,
        allow: Callable[[str], bool] | None = None, public_only: bool = False,
    ) -> bytes:
        """Fetch a URL's body.  Raise on non-200 status or transport error.

        ``max_bytes`` refuses a body longer than that WITHOUT reading the rest
        of it: a capped caller must never hold more than the cap in memory.

        ``allow``, when given, is asked about every URL before it is
        requested -- *url* and each redirect -- and one it refuses raises
        ``HttpFetchError``: a redirect is where an allowed site sends a
        caller somewhere it was not allowed to go.

        ``public_only`` refuses, with ``HttpFetchError``, a connection to an
        address off the public internet -- this computer, the local network,
        link-local -- judged by the address the name RESOLVED to, so a public
        name pointed at a LAN address is refused too.  Through a proxy the
        proxy resolves the name, and the proxy is the user's choice.
        """
        ...


# =========================================================================
# IpcChannel — how this OS carries the shared App's socket
# =========================================================================


class IpcChannel(ABC):
    """The channel every UI uses to reach the one App (``ipc.py``).

    Adapters: ``UnixSocketChannel`` (``ipc.py``) and ``NamedPipeChannel``
    (``adapters/infra/named_pipe.py``) -- CPython has no ``AF_UNIX`` on
    Windows at any version, so Windows speaks the same JSON lines over a
    named pipe only this user may open.

    Both hand back socket-shaped streams: ``sendall``, ``recv``,
    ``settimeout``, ``makefile("rb")``, ``shutdown`` (wakes a blocked reader
    with EOF), ``close`` and ``with``.  A listener has ``accept()`` returning
    ``(stream, address)`` and ``close()``, which wakes a blocked ``accept``.
    """

    def __init__(self, path: Path) -> None:
        """*path*: this user's socket file (``ipc.socket_path``).  A channel
        that uses no file ignores it.  ``ImportError`` where the channel
        cannot work at all -- the caller then runs its own App."""
        frame_log.debug("%s: path=%s", type(self).__name__, path)

    @property
    @abstractmethod
    def address(self) -> str:
        """Where the App is reached, for logs and ``trcc daemon-status``."""

    @abstractmethod
    def connect(self, timeout: float | None) -> Any:
        """A stream to the running App; ``OSError`` when none answers."""

    @abstractmethod
    def listen(self) -> Any:
        """Start serving: a listener, or ``OSError`` when another App serves."""

    def reachable(self) -> bool:
        """True when an App is there to answer -- even one too busy to now.

        Busy is not absent: a connect that times out found a listener whose
        every connection was taken.  Reading it as "no App" made ``trcc kill``
        report "TRCC App stopped" without sending the kill -- its first probe
        got "every pipe instance is busy" from an App rendering a theme, and
        the App ran on (win11 VM, 2026-10-19).
        """
        try:
            with self.connect(0.5):
                pass
        except TimeoutError as e:
            log.debug("%s.reachable: yes, busy -- %s", type(self).__name__, e)
            return True
        except OSError as e:
            log.debug("%s.reachable: no -- %s", type(self).__name__, e)
            return False
        log.debug("%s.reachable: yes", type(self).__name__)
        return True


# =========================================================================
# AutostartManager — OS-specific boot-time launch configuration
# =========================================================================


class PackageManager(ABC):
    """What the OS's package manager can tell us about a missing tool.

    Exists because a static table of package names rots, and the rot ships.
    Four commands the app printed were verified broken on 2026-08-21 -- one
    named a package deleted from FreeBSD as vulnerable, one named a package
    that installs a differently-named binary, two named packages that do not
    exist.  Every one had been in a release.

    Two questions, deliberately separate because they cost differently:

    ``owns`` reads the LOCAL installed-package database -- ``rpm -q
    --whatprovides`` is 23 ms -- and never touches the network.  It answers
    "you already have this", which is the difference between useful advice and
    telling someone to install what is sitting on their disk.

    ``provides`` asks what WOULD supply a file, which needs repository
    metadata.  Implementations must use their manager's cache-only mode
    (``dnf -C``, ``--no-refresh``): the doctor runs on a broken machine, often
    offline, and must never trigger a refresh under the user.

    **None means "cannot determine", never "absent".**  That distinction
    decides whether a user is told to install something, and conflating the
    two is the defect this port exists to remove.  A manager that cannot
    answer says so, and the caller falls back to the static hint.
    """

    @abstractmethod
    def owns(self, path: str) -> str | None:
        """Installed package owning *path*, or None if none does / unknown."""

    @abstractmethod
    def provides(self, path: str) -> str | None:
        """Package that would supply *path*, from cache only.

        None when the manager cannot say — no cache, no such tool, a timeout.
        Never a guess.
        """

    @abstractmethod
    def installed(self, package: str) -> bool:
        """Whether *package* is installed, by NAME.

        Distinct from :meth:`owns`, which asks by file path.  Some advice
        depends on a package being present rather than on a binary: EPEL is
        the case that forced this — on RHEL/Rocky/Alma the packages our hints
        name are EPEL-only, so the correct command depends on whether
        ``epel-release`` is already there.  Local query, never the network.
        """

    @abstractmethod
    def install_argv(self, package: str) -> tuple[str, ...]:
        """Argv that installs *package*.  Empty when this OS has no manager."""

    @abstractmethod
    def remove_line(self, package: str) -> str:
        """The line that removes *package* -- shown, never run; "" where this
        manager has none to give."""

    @abstractmethod
    def page(self, package: str) -> str:
        """Where a third-party *package* and its maintainer are (the AUR's
        page) -- its packaging problems go there, not to TRCC; "" where
        there is no such place."""

    @abstractmethod
    def run(self, steps: tuple[tuple[str, ...], ...]) -> int:
        """Run *steps* -- argument lists, no shell -- in the user's terminal,
        so sudo and the manager can ask; stop at the first failure and return
        its exit, 0 when all ran.  Only on a person's explicit yes
        (``Platform.install_full_ffmpeg``)."""


class AutostartManager(ABC):
    """Start-with-the-computer, per OS.

    ``target`` names WHICH ui starts — see ``core.models.AUTOSTART_TARGETS``.
    All four ship, so pinning autostart to one of them would make the others
    unreachable at login.
    """

    @abstractmethod
    def is_enabled(self) -> bool: ...

    @abstractmethod
    def entry_location(self) -> str:
        """Where this OS records the entry — a path, a registry value, a label.

        For diagnostics: it is what a reporter checks and what ``trcc report``
        carries.  Declared rather than duck-typed — ``_autostart_path`` reached
        for a ``.path`` attribute only ONE implementation had and silently
        returned "" for the other two, which are exactly the platforms we
        cannot reproduce on and therefore depend on the reporter for.
        """

    @abstractmethod
    def installed_target(self) -> str | None:
        """The target the installed entry launches, or None when absent.

        The entry is the record — there is no second copy to drift from it.
        ``refresh`` needs it (it re-renders by re-enabling, and would otherwise
        reset the user's choice) and so does a status report.
        """

    @abstractmethod
    def enable(self, target: str | None = None) -> None:
        """Install the entry.  ``None`` keeps whatever this manager defaults to."""

    @abstractmethod
    def disable(self) -> None: ...

    @abstractmethod
    def refresh(self) -> None:
        """Re-render an EXISTING entry; never install one.

        The repair for a moved install (#201): an entry keeps whatever launch
        command it was written with forever, so a change to that command — a
        relocated install, a new flag like ``--resume``, a different target —
        reaches new installs and never reaches existing ones.

        Two branches, and every implementation has both:

          1. no entry installed → do nothing.  A refresh that could enable
             would silently opt the user into autostart on every launch, which
             is the whole line between this and :meth:`enable`.
          2. otherwise → re-render with the CURRENT command and the
             **installed** target, so a repair never changes which ui the user
             chose.

        Written here because it was the one method on this port with no
        contract at all, and a test double duly implemented it as ``pass`` —
        against which ``RefreshAutostart`` could stop calling ``refresh()``
        entirely with the whole suite still green.
        """


# =========================================================================
# HotplugMonitor — OS-specific add/remove + sleep/wake listener
# =========================================================================


class HotplugMonitor(ABC):
    """Background listener that pushes hardware events onto the EventBus.

    Implementations spawn one daemon thread that translates OS-native
    udev / IOKit / WM_DEVICECHANGE notifications into
    :class:`DeviceAttached` / :class:`DeviceDetached` (for registry-known
    vid:pid combos) and, where the OS exposes it,
    :class:`SystemSuspending` / :class:`SystemResumed`.

    UIs / Commands never call into the monitor directly — they subscribe
    to the EventBus.
    """

    @abstractmethod
    def start(self, bus: EventBus) -> None:
        """Begin listening.  Idempotent — calling twice is a no-op."""

    @abstractmethod
    def stop(self) -> None:
        """Stop listening + clean up the listener thread."""

    @property
    @abstractmethod
    def is_running(self) -> bool: ...


# =========================================================================
# Platform — OS root, one instance per app
# =========================================================================


class Platform(ABC):
    """OS abstraction.  DI'd into App at startup.

    Responsibilities:
        - Enumerate attached devices (scan_devices).
        - Open USB handles (open_usb).
        - Expose sensors, paths, autostart.
        - Run OS-specific setup (udev, WinUSB guide, etc.).
    """

    # ── Transport factory — ONE method, wire-agnostic ─────────────────
    @abstractmethod
    def open_transport(self, wire: Wire, vid: int, pid: int,
                       serial: str | None = None,
                       unit: str = "", *,
                       hid_reports: bool = False,
                       report_id: int = 0x00) -> Transport:
        """Return an unopened transport for *wire*.

        *unit* names WHICH physical device to open when several of the same
        model are plugged in — the USB port, as ``Platform.scan_devices``
        resolved it (#287).  Empty means "the only one of this model", which
        is what every caller meant before the keyword existed.

        *hid_reports* asks for a firmware's override instead of the wire's
        ordinary transport: HID output reports through hidapi (#228).  Which
        firmware needs it is the App's quirk knowledge; opening it is still the
        Platform's job, so a stand-in platform scripts this transport like
        every other and a mock run can never reach a real device through it.
        *report_id* is the HID report that transport writes: 0x00, the
        default report, for the coolers; a lighting controller such as ASUS
        Aura (0xEC) numbers its reports.

        **The port must not name a wire.**  It used to: separate
        ``open_bulk`` / ``open_scsi`` abstract methods meant every OS
        implemented a wire-named method, and both callers branched on
        ``wire is Wire.SCSI`` to choose between them — so a seventh wire
        needing a new kernel interface cost a new abstract method here plus
        an implementation in all four OS adapters.  Wire × OS, the one place
        in this design where two axes multiplied.

        Which kernel interface a wire needs is a per-``(OS, wire)`` fact, and
        it belongs in a *table inside the OS adapter* — exactly how
        ``adapters/system/_udev.py`` already keys subsystem names by ``Wire``.
        ``BaseOS`` provides that table plus the shared bulk path; an OS only
        supplies the bodies that genuinely differ.

        Bulk (libusb) serves HID / BULK / LY / LED identically on
        every OS.  SCSI is the one wire needing a native path per OS:
            Linux   → SG_IO ioctl on /dev/sgN
            Windows → DeviceIoControl on the raw volume
            macOS   → USB BOT (no SG equivalent)
            BSD     → USB BOT
        """

    @abstractmethod
    def scan_devices(self) -> list[DeviceInfo]:
        """Enumerate currently-attached supported devices."""

    # ── Filesystem ────────────────────────────────────────────────────
    @abstractmethod
    def paths(self) -> Paths: ...

    # ── Sensors ───────────────────────────────────────────────────────
    @abstractmethod
    def sensors(self) -> SensorEnumerator: ...

    # ── Autostart ─────────────────────────────────────────────────────
    @abstractmethod
    def autostart(self) -> AutostartManager: ...

    # ── Screen capture ────────────────────────────────────────────────
    @abstractmethod
    def display_session(self) -> DisplaySession:
        """Which display server draws the desktop this PROCESS can see, and
        which desktop family runs it.

        An OS fact, so it is asked here and answered by the OS adapter: on
        Linux and the BSDs from the session variables, on Windows and macOS
        always native.  The screen belongs to the session of the process
        asking, which is why this is a method on the Platform an object
        holds and not a value on the bus: under ``TRCC_DAEMON=1`` the
        window's Platform answers for the window's session and the daemon's
        for the daemon's, and those can differ.

        This is the input :func:`~trcc.adapters.screencast.build_screen_capture`
        chooses its links from.  Until 2026-09-18 nothing in the tree could
        answer it -- one env probe sat in a UI module and nothing read it --
        so the capture chain ran every desktop's tool on every desktop:
        X11 grabbers under Wayland, which see only Xwayland and one of which
        rings the X bell on each call; a wlroots tool under KWin, which
        fails every tick; a Plasma tool under GNOME.
        """

    @abstractmethod
    def screen_capture(self) -> ScreenCapture:
        """Grab a desktop rectangle — the source the screencast feed reads.

        Declared on the port because WHICH path captures a screen is an
        OS fact: the portal stream and one desktop's own tool on Wayland,
        Qt's grab then the X11 grabbers on X11, Qt's grab alone on Windows
        and macOS.  ``BaseOS`` composes that chain from
        :meth:`display_session`, so an OS only overrides this when it has
        something better.

        Here rather than injected like ``Renderer`` because a Command needs
        to reach it: the screencast driver runs core-side, and
        ``app.platform`` is what a Command has.
        """

    # ── Network ───────────────────────────────────────────────────────
    @abstractmethod
    def http_fetcher(self) -> HttpFetcher:
        """Where the App's downloads go: the cloud theme catalog, the update
        check and the data archives.

        On the platform rather than built inside ``App`` because a platform
        is the one seam every harness owns: the App used to make its own
        fetcher, so a mock platform could not stop a mock run from going
        online -- an update check at startup and hourly, and every data
        archive on each auto-connect.  ``BaseOS`` answers with the real one;
        stand-ins answer offline.
        """

    # ── Package manager (diagnostics; read-only) ──────────────────────
    @abstractmethod
    def packages(self) -> PackageManager:
        """This OS's package-manager query surface.

        Declared here rather than only on ``BaseOS`` for the reason every
        other member is: the port asks, so a new OS is told the question
        exists.  ``BaseOS`` answers it with "cannot be asked", which is the
        truthful default and keeps callers on the static install hint.
        """

    # ── Hotplug ───────────────────────────────────────────────────────
    @abstractmethod
    def hotplug(self) -> HotplugMonitor:
        """Return the OS hotplug listener.

        Caller manages lifecycle — typically the daemon starts it once
        on boot and stops it on shutdown.  Sub-Platforms that can't
        observe USB hotplug yield a no-op monitor.
        """

    # ── One-time setup (udev rules / WinUSB guide / etc.) ─────────────
    @abstractmethod
    def setup(self, dry_run: bool = False) -> int:
        """Run OS-specific setup.  Returns a shell-style exit code.

        ``dry_run=True`` prints what would be done and changes nothing.

        The parameter was called ``interactive`` (inverted) until 2026-09-10,
        and the name was the bug: ``interactive=False`` reads as "don't ask
        me" and meant "don't act".  So ``trcc system setup --yes`` mapped a
        confirmation flag onto an apply flag and previewed instead of writing
        the udev rules (#285), and the API's setup route passed
        ``interactive=False`` and could never apply anything at all.  Two
        axes -- apply-or-preview, and confirm-or-not -- collapsed into one
        boolean.  Only the first belongs to a Platform; confirming is the
        UI's business.
        """

    @abstractmethod
    def check_permissions(self) -> list[str]:
        """Return a list of user-facing permission warnings, empty if OK."""

    # ── OS identity (for UIs, diagnostics, install hints) ─────────────
    @abstractmethod
    def distro_name(self) -> str: ...

    @abstractmethod
    def install_method(self) -> str:
        """How this app was installed: pip, rpm, deb, pacman, app-bundle..."""

    # ── Every remaining question, asked of every OS ───────────────────
    #
    # These carried concrete bodies here until 2026-08-21, which read as
    # generosity and worked as a trap: an OS that never implemented one still
    # returned a plausible value, so "this OS cannot tell" and "nobody wrote it
    # yet" produced identical output.  ``disk_info`` / ``memory_info`` were
    # advertised on the generated port page as free inheritance — and
    # inheriting them means reporting no disks and no memory.
    #
    # MEASURED: deleting ``LinuxOS.memory_info`` left the whole suite green
    # (3840 passed) and the GUI's DRAM panel silently blank, because the port
    # answered ``[]`` on its behalf.  All four OSes already implement all four
    # of the no-default group, which is the proof they were never optional.
    #
    # So the port asks; it does not answer.  Where a real shared default
    # exists it lives on ``BaseOS`` (``adapters/system/_base.py``), one MRO
    # step below, so a new OS still inherits it — but a new OS that skips one
    # of these fails at instantiation with a ``TypeError`` naming it, which is
    # the to-do list this contract exists to hand over.  There is no C# oracle
    # for the OS layer (TRCC has one OS and never abstracted it) and no VM for
    # macOS/BSD, so the interface is the entire substitute.

    @abstractmethod
    def usb_power_state(self, vid: int, pid: int,
                        unit: str = "") -> UsbPowerState | None:
        """The device's USB runtime-power state, or ``None`` if unknowable.

        ``unit`` names WHICH of two identical coolers (#287) — empty means the
        only one of this model.  Unit-less, a twin read its sibling's state.

        Read-only.  TRCC never sets power policy — that is the udev rules'
        job (``adapters/system/_udev.py``); this only reports what the kernel
        currently thinks, so a failed handshake can be told apart from a
        SUSPENDED panel (#150).

        An OS with no such notion returns ``None`` — but it says so itself,
        because "this OS does not expose it" is an answer and silence is not.
        """

    # ── Per-OS diagnostic hints (DI'd into the doctor / health checks) ──
    #
    # Shared consumers (``adapters/diagnostics/health.py``) reach these through
    # the injected Platform — they NEVER hardcode a distro command, so the
    # advice is correct on Windows / macOS / BSD, not just the Linux dev box.

    @abstractmethod
    def package_manager(self) -> str:
        """The system package manager, or "" when this OS has none of ours."""

    @abstractmethod
    def upgrade_hint(self) -> str:
        """The command that upgrades this install, for the user to run.

        Never run by TRCC: no distro repo carries trcc-linux, so a package
        manager "upgrade" upgraded everything else and reported success.
        """


    @classmethod
    def resolve(cls) -> type[Platform]:
        """The concrete class for this host — usually ``cls`` itself.

        ``sys.platform`` names most OSes precisely enough, but says only
        "linux" for every distro, so an OS whose variants differ overrides this
        to pick one.  One seam, so the factory never grows an ``if`` per OS.

        The one concrete member of this port: returning ``cls`` is a genuine
        shared default, and making six classes write ``return cls`` would be
        boilerplate holding no decision.
        """
        log.debug("%s.resolve: no refinement needed", cls.__name__)
        return cls

    @abstractmethod
    def software_install_hint(self, tool: str) -> str:
        """OS-correct one-line hint for installing a missing CLI tool.

        ``tool`` is a logical name — ``"ffmpeg"``, ``"7z"``, ``"python"``,
        ``"pynvml"``.  Linux → package manager, Windows → winget, macOS →
        brew, BSD → pkg / pkg_add.
        """

    #: The commands :meth:`full_ffmpeg_hint` shows and :meth:`install_full_ffmpeg`
    #: runs -- data, set by a platform whose usual ffmpeg leaves formats out
    #: (``LinuxOS`` takes its family's).  Argument lists, never a shell line.
    _full_ffmpeg_steps: tuple[tuple[str, ...], ...] = ()

    def full_ffmpeg_hint(self) -> str:
        """One line that swaps this OS's ffmpeg for a build that decodes every
        format, or "" where the usual one already does.

        "" by default: Windows and macOS ship a full build in the installer;
        Debian, Ubuntu, Arch, Alpine and Void package one (measured 2026-11-05).
        Three Linux families' stock ffmpeg leaves out HEVC -- an iPhone's
        video -- and each names its own way to a full one: Fedora and EL
        RPM Fusion's, openSUSE ``opi codecs``.
        """
        line = " && ".join(" ".join(step) for step in self._full_ffmpeg_steps)
        log.debug("%s.full_ffmpeg_hint: %r", type(self).__name__, line)
        return line

    def install_full_ffmpeg(self) -> int:
        """Run :meth:`full_ffmpeg_hint`'s steps -- the user said yes -- through
        this OS's package manager (:meth:`packages`), and return the first
        non-zero exit, 0 when all ran; 1 when there is nothing to run here."""
        if not self._full_ffmpeg_steps:
            log.info("%s.install_full_ffmpeg: no steps on this platform", type(self).__name__)
            return 1
        log.info("%s.install_full_ffmpeg: %d step(s)", type(self).__name__,
                 len(self._full_ffmpeg_steps))
        return self.packages().run(self._full_ffmpeg_steps)

    @abstractmethod
    def no_devices_hint(self) -> str:
        """OS-correct guidance shown when no device is detected.

        Linux → udev rules, Windows → WinUSB driver, macOS → replug/Privacy.
        Lands in ``trcc report``, so a generic sentence naming no command is
        a round-trip we cannot afford.
        """

    @abstractmethod
    def permission_denied_hint(self) -> str:
        """OS-correct guidance for an ``EACCES`` USB error.

        Surfaces inline in the recovery tracker's WARNING log so users see the
        actionable next step (Linux → udev rules, Windows → WinUSB, macOS →
        sudo/Privacy).
        """

    # ── GUI / hardware-probe convenience ──────────────────────────────

    @abstractmethod
    def configure_stdout(self) -> None:
        """Adjust the interpreter's stdout/stderr at startup if the OS
        needs it (Windows ↔ cp1252 console).

        Called from every UI entry point BEFORE ``configure_logging`` so the
        StreamHandler attaches to an already-UTF-8-safe stream.  Consoles that
        already speak UTF-8 need nothing.
        """

    def hard_exit(self, code: int) -> NoReturn:
        """End this process NOW, after its cleanup ran, running no more code.

        A GUI's last act: Qt and native threads can outlive ``exec()``, and
        letting the interpreter -- or anything else -- tear them down was what
        crashed or stalled the exit.  The App is closed by then, so nothing
        is lost by not running anything further.

        The default is ``os._exit``: on a POSIX system the ``_exit`` call, which
        runs no code at all.  Windows overrides -- there it runs every DLL's
        teardown.  It lives on the port, not ``BaseOS``, because it is not
        per-OS and ``BaseOS`` sits at the god-class limit (2026-10-19).
        """
        log.info("%s.hard_exit: os._exit(%d)", type(self).__name__, code)
        os._exit(code)

    def replace_process(self, argv: Sequence[str]) -> None:
        """Run *argv* in place of this process -- how a face restarts itself.

        The default is ``os.execv``: on a POSIX system the process image is
        replaced and this never returns.  Windows overrides it -- there is no
        exec there, and CPython's stand-in passes arguments unquoted.  Raises
        ``OSError`` when the program cannot be started.
        """
        log.info("%s.replace_process: execv %s", type(self).__name__, list(argv))
        os.execv(argv[0], list(argv))

    @abstractmethod
    def worker_thread_context(self) -> AbstractContextManager[None]:
        """Per-thread OS setup a background worker needs before OS API calls.

        Any non-main thread that touches OS APIs wraps its body in this::

            with platform.worker_thread_context():
                <loop>

        Windows opens a COM apartment (``CoInitialize``) so WMI sensor reads
        work off the main thread; an OS needing nothing returns a null context.
        """

    @abstractmethod
    def memory_info(self) -> list[dict[str, str]]:
        """Return DRAM slot descriptors for LC1-style memory displays.

        Each dict carries keys like ``size`` / ``type`` / ``speed`` /
        ``manufacturer`` / ``tcas`` / ``trcd`` / … as discovered.  An OS with
        no probe returns an empty list — deliberately, in its own body, so the
        caller's ``NC`` means "measured nothing" and not "never asked".
        """

    @abstractmethod
    def disk_info(self) -> list[dict[str, str]]:
        """Return attached-disk descriptors for LF11-style disk displays.

        Each dict carries ``name`` / ``model`` / ``size`` / ``type`` /
        optional ``health``.  Same rule as :meth:`memory_info`: an OS with no
        probe returns an empty list from its own body.
        """

    @abstractmethod
    def disk_partitions(self) -> list[tuple[str, str]]:
        """Mounted partitions as ``(device, mountpoint)`` pairs.

        A DIFFERENT question from :meth:`disk_info`, which reports PHYSICAL
        drives: one drive supplies many partitions, so the two lists have
        different lengths and no shared key.  ``ListDisks`` answers "what is
        mounted where"; ``disk_info`` answers "what drives are attached, with
        model and health".  Neither is the THERMAL list ``disk_temp`` comes
        from — that is ``SensorEnumerator.disks()``, and confusing the three
        is what kept a disk picker from ever working.

        Cross-platform via psutil, so :class:`BaseOS` carries the shared body
        and no OS overrides it today — but it is declared here, with no body,
        because a Query must reach the filesystem through this port rather
        than importing a probe into ``core``.
        """

    def smbuses(self) -> tuple[SmBus, ...]:
        """The chipset SMBus controllers, opened -- where RGB memory sits.

        Its own Platform method for the reason ``open_transport`` is: a
        stand-in platform scripts the bus, so no test or mock run can ever
        write to the memory of the machine it runs on.  An OS with no SMBus
        access refuses here, in the base, with an ``OSError`` the RGB
        follower already reports and retries.
        """
        log.info("smbuses: %s has no SMBus access", type(self).__name__)
        raise OSError(f"no SMBus access on {type(self).__name__}")

    def ram_access(self) -> RamAccess:
        """The opt-in grant to reach RGB memory -- on an OS that has one."""
        log.debug("ram_access: %s has none", type(self).__name__)
        return _NoRamAccess(type(self).__name__)

    #: How this OS lets a user reach an installed module's USB devices -- a
    #: table entry, as ``RGB_HARDWARE`` is: ``OpenModuleDevices`` where any
    #: program may open one (Windows, macOS).  None: no way here yet.
    MODULE_DEVICES: ClassVar[staticmethod[[], ModuleDevices] | None] = None

    #: The App as this user's OS service -- a table entry, so a UI asks the
    #: class, before any platform is built.  None: this OS has none (yet).
    APP_SERVICE: ClassVar[type[AppService] | None] = None

    @classmethod
    def app_service(cls) -> AppService | None:
        """This user's App service on this OS, or None."""
        log.debug("app_service: %s -> %s", cls.__name__, cls.APP_SERVICE)
        return cls.APP_SERVICE() if cls.APP_SERVICE is not None else None

    def module_devices(self) -> ModuleDevices:
        """Letting this user reach an installed module's USB devices."""
        build = self.MODULE_DEVICES
        log.debug("module_devices: %s -> %s", type(self).__name__, build)
        return build() if build is not None else _NoModuleDevices(type(self).__name__)

    #: The OS adapter's ``RgbHardware`` class -- a table entry, as
    #: ``BaseOS._transport_openers`` is, so an OS names it without a method
    #: of its own.  None: TRCC has no way to look on this OS yet.
    RGB_HARDWARE: ClassVar[type[RgbHardware] | None] = None

    #: The OS adapter's ``SoundInput`` class -- a table entry like
    #: ``RGB_HARDWARE``.  None: no sound for audio visuals on this OS yet.
    SOUND_INPUT: ClassVar[type[SoundInput] | None] = None

    #: How every UI reaches the shared App on this OS -- a table entry like
    #: ``SOUND_INPUT``, built with the per-user socket path (a channel that
    #: uses no file ignores it).  None: each UI runs its own App.
    IPC_CHANNEL: ClassVar[type[IpcChannel] | None] = None

    @staticmethod
    def adopt_session() -> object:
        """Learn the desktop before the screen capture is built -- for a
        process that started before it, as an App the systemd user service
        runs at boot.  An OS replaces it by assignment, as it names
        ``SOUND_INPUT``.  By default this OS's processes always have it."""
        log.debug("Platform.adopt_session: nothing to adopt")
        return None

    def sound_input(self) -> SoundInput:
        """What an audio visual hears.  ``OSError`` on an OS without one; a
        stand-in platform scripts it, so no test hears the host."""
        made = type(self).SOUND_INPUT
        log.debug("sound_input: %s -> %s", type(self).__name__,
                  getattr(made, "__name__", None))
        if made is None:
            raise OSError(f"audio visuals are not available on "
                          f"{type(self).__name__} yet")
        return made()

    #: The OS's kind of OpenGL context (``EglSurface``, ``WglSurface``,
    #: ``CglSurface``) -- a table entry like ``RGB_HARDWARE``, handed to a
    #: module that draws with the graphics card.  None: none named here.
    GL_SURFACE: ClassVar[type[GlSurface] | None] = None

    def substitute(self, cls: _C) -> _C:
        """*cls* as this machine runs it -- itself here.  A stand-in platform
        returns a scripted twin for anything that would reach hardware or a
        service it does not own (a GPU, a library, an OpenRGB server), as it
        scripts the transports."""
        log.debug("substitute: %s -> itself", cls.__name__)
        return cls

    def rgb_hardware(self) -> RgbHardware:
        """What Find reads to spot RGB controllers -- it opens nothing.  A
        stand-in platform scripts it, as it scripts the transports."""
        made = type(self).RGB_HARDWARE
        log.debug("rgb_hardware: %s -> %s", type(self).__name__,
                  getattr(made, "__name__", None))
        return made() if made is not None else _NoRgbHardware(
            type(self).__name__)
