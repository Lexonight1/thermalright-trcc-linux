"""Send scheduling, the background runners, and the UI's CommandBus."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from ..models import VideoExportRequest

if TYPE_CHECKING:
    from ..commands._base import Command
    from ..events import EventBus
    from ..models import DeviceInfo
    from ..results import Result

log = logging.getLogger(__name__)


# =========================================================================
# Callable type aliases (infrastructure DI)
# =========================================================================

DetectDevicesFn = Callable[[], list["DeviceInfo"]]


# =========================================================================
# Send scheduling — policy/execution split for the per-device send worker
# =========================================================================
#
# A device's USB wire has exactly one owner: a ``SendTask`` per device that
# serializes every write.  The *policy* (what to write, when to keepalive)
# lives in the task; the *execution* (thread / pool / manual tick) lives in a
# ``SendScheduler``.  Injecting the scheduler keeps the task pure of threading
# and lets tests drive it deterministically (``SyncSendScheduler``) with no
# sleeps.  See ``doc/SEND_FOUNDATION.md``.


class SendTask(ABC):
    """One unit of work a :class:`SendScheduler` drives on its own cadence.

    The scheduler loops ``wait(delay) → run_once(now)`` forever; producers
    (any thread) wake the task via the concrete object's own ``submit``.  A
    single scheduler thread per task makes the task the *sole* caller of the
    device write — serialization by construction, no wire lock needed.
    """

    @property
    @abstractmethod
    def key(self) -> str:
        """Stable identifier (the device key) — used by the scheduler registry."""

    @abstractmethod
    def wait(self, timeout: float) -> None:
        """Block until woken by a producer or *timeout* seconds elapse.

        Thread-efficiency only — a correct scheduler may also just call
        :meth:`run_once` on a fixed cadence and skip this.
        """

    @abstractmethod
    def wake(self) -> None:
        """Interrupt a pending :meth:`wait` — used by the scheduler at teardown
        so a long-idle task leaves ``wait`` promptly instead of blocking the
        join."""

    @abstractmethod
    def run_once(self, now: float) -> float:
        """Perform any pending + keepalive work for *now* (monotonic seconds).

        Returns the maximum seconds to wait before the next ``run_once``.
        """

    def runs_on_caller(self) -> None:
        """No scheduler thread drives this task: a producer that WAITS for its
        work must run it itself.  ``SyncSendScheduler`` says so on ``add``.

        Default: nothing here waits, so nothing changes.  Without it a waiting
        send under the synchronous test scheduler sat out its whole timeout --
        5 s per connected device on every ``App.close`` in the suite.
        """
        log.debug("%s.runs_on_caller: nothing waits", type(self).__name__)


class SendScheduler(ABC):
    """Drives :class:`SendTask` instances.  One impl per execution model.

    Concrete: ``ThreadSendScheduler`` (a daemon thread per task) for
    production, ``SyncSendScheduler`` (manual ``tick``) for deterministic
    tests.  Injected at the composition root so the task never names a thread.
    """

    @abstractmethod
    def add(self, task: SendTask) -> None:
        """Start driving *task*."""

    @abstractmethod
    def remove(self, key: str) -> None:
        """Stop driving the task with *key* and release its resources."""

    @abstractmethod
    def shutdown(self) -> None:
        """Stop driving every task (app teardown)."""


class DataInstallRunner(ABC):
    """Runs per-resolution data installs OFF the caller's thread.

    ``ensure_all`` fetches six archives (~30 MB for a non-square panel)
    straight from GitHub.  Calling it inline from ``ConnectDevice`` put that
    on the GUI's startup path: the splash blocks until the last byte lands,
    so a slow link delayed the main window by minutes and an unreachable one
    by far longer.  The install is best-effort -- an empty theme grid is a
    degraded app, a window that never opens is a broken one.  (#275)

    Concrete: ``ThreadDataInstallRunner`` (a daemon worker) for production,
    ``SyncDataInstallRunner`` (installs inline) for deterministic tests.
    Injected at the composition root so no Command names a thread.
    """

    @abstractmethod
    def submit(self, resolution: tuple[int, int],
               variant: str = "", mask_variant: str = "") -> None:
        """Queue *resolution* for install.  Returns immediately.

        *variant* / *mask_variant* are the per-SKU artwork suffixes from
        ``core.protocol.artwork_variant`` / ``mask_variant``; both default to
        the unsuffixed libraries.

        Idempotent per REQUEST -- resolution and suffixes together, not
        resolution alone.  The discover -> connect sequence sees the same panel
        twice and downloads once, while two coolers that share a panel but want
        different libraries each get theirs.
        """

    @abstractmethod
    def shutdown(self) -> None:
        """Stop the worker and drop anything still queued (app teardown)."""


class VideoExportRunner(ABC):
    """Encodes ``Theme.zt`` clips OFF the caller's thread.

    An export is ffmpeg over every frame of a clip up to five minutes
    long, and the exporter allows it 600 s.  The IPC dispatch timeout is
    **30 s**, so a Command that encoded inline could not survive daemon
    mode at all -- the socket would give up twenty times before ffmpeg
    did.  Submitting instead lets ``ExportVideoClip`` return a token
    immediately, and the work reports itself on the EventBus as
    ``VideoExportProgress`` / ``VideoExportFinished``.

    That is also what makes video export a capability of the app rather
    than of a window: both Qt skins used to own a private QThread each --
    two copies of the same encode, invisible to the CLI and the API and
    to any second client of one daemon.

    Serialized on purpose.  Two concurrent ffmpeg runs over the same
    machine finish no sooner together than in turn and make the UI's
    progress meaningless, so a second submission queues.

    Concrete: ``ThreadVideoExportRunner`` (a daemon worker) for
    production, ``SyncVideoExportRunner`` (encodes inline) for
    deterministic tests.  Injected at the composition root so no Command
    names a thread.  Mirrors :class:`DataInstallRunner`.
    """

    @abstractmethod
    def submit(self, token: str, request: VideoExportRequest) -> None:
        """Queue *request* for encoding under *token*.  Returns immediately.

        *token* identifies this one export for the lifetime of its
        events; the caller mints it and matches on it, because several
        clients of one daemon see every event and only the initiator
        should act.

        NOT deduplicated: exporting the same clip twice is a thing a user
        may legitimately ask for, unlike re-downloading an archive that
        is already on disk.
        """

    @abstractmethod
    def shutdown(self) -> None:
        """Stop the worker and drop anything still queued (app teardown)."""


_R = TypeVar("_R", bound="Result")


class CommandBus(ABC):
    """What every UI talks to: send a Command, observe the bus.

    ``App`` (in-process), ``AppProxy`` (a daemon's, over the socket) and every
    ``UserInterface`` (which names itself on the way through, so the log says
    which UI asked) are all one.  UI code holds a ``CommandBus``, never an
    ``App``: dispatching and observing is all a UI may do, and the type checker
    now says so instead of a convention.
    """

    @abstractmethod
    def dispatch(self, cmd: Command[_R]) -> _R:
        """Run *cmd* and return its typed Result."""

    @property
    @abstractmethod
    def events(self) -> EventBus:
        """The event bus to observe."""

    @property
    @abstractmethod
    def remote(self) -> bool:
        """True when a daemon runs the Commands, not this process."""

    def on_app_gone(self, stopped: Callable[[], None],
                    lost: Callable[[], None]) -> None:
        """Call *stopped* if the App stops on purpose, *lost* if it dies.

        At most one of them, once, on a background thread.  An App in this
        process lives and dies with it, so by default there is nothing to
        watch; ``AppProxy`` overrides this.
        """
        log.debug("on_app_gone: %s runs in this process — nothing to watch",
                  type(self).__name__)
