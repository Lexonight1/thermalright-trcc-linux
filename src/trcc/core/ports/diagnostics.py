"""Diagnostics and the LAN API's TLS identity."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..models import TlsFiles

if TYPE_CHECKING:
    from ..diagnostics import DoctorResult, GpuReaderState, HealthReport
    from ..models import ModuleInfo


# =========================================================================
# Diagnostics — health / doctor / debug-report / package-mgr / gpu-reader
# =========================================================================


class Diagnostics(ABC):
    """Port for system diagnostics.  Concrete: ``DiagnosticsAdapter``
    (``adapters/diagnostics/adapter.py``).

    The diagnostics adapters consume the ``Platform`` port to probe the
    machine; this port lets core Commands (``RunHealthCheck``, ``RunDoctor``,
    ``GenerateDebugReport``, ``RunUpgrade``) and the ``QuickstartService`` reach
    that work through an injected interface instead of importing the adapter —
    so core stays pure.  Debug reports cross as rendered text, not a struct, so
    the ``DebugReport`` bundle stays an adapter implementation detail.
    """

    @abstractmethod
    def health(self, modules: Sequence[ModuleInfo] = ()) -> HealthReport:
        """Run the full health-check suite -- *modules* as the App lists
        them, for the checks only the App can answer."""
        ...

    @abstractmethod
    def doctor(self, modules: Sequence[ModuleInfo] = ()) -> DoctorResult:
        """Run health checks + the exit-code verdict."""
        ...

    @abstractmethod
    def render_doctor(self, report: HealthReport) -> str:
        """Render a health report as the CLI-friendly doctor summary."""
        ...

    @abstractmethod
    def debug_report(self, log_tail_lines: int, *,
                     held: Mapping[str, Mapping[str, str]] | None = None,
                     probe: bool = True,
                     modules: Sequence[ModuleInfo] = (),
                     modules_error: str = "") -> str:
        """Build the debug bundle and return its rendered, paste-ready text.

        *held*: device key -> the handshake the running App reported; those
        devices are not probed (a probe is a second handle on a driven panel).
        *probe* False: probe nothing, for an App that is running but silent.
        *modules*: every module, on or off, as the App that runs them said --
        or *modules_error*, why it could not say.
        """
        ...

    @abstractmethod
    def write_debug_report(self, rendered: str, path: Path) -> Path:
        """Write already-rendered debug text to *path*; return the path."""
        ...

    @abstractmethod
    def package_manager(self) -> str | None:
        """Detect the system package manager (``apt``/``dnf``/…), or ``None``."""
        ...

    @abstractmethod
    def gpu_reader_state(self) -> GpuReaderState:
        """NVIDIA NVML reader presence / init state for the install prompt."""
        ...




class TlsIdentity(ABC):
    """Port for the LAN API's TLS files.  Concrete: ``CryptographyTls``
    (``adapters/infra/tls.py``).

    A self-signed certificate cannot be verified by name, so clients PIN its
    fingerprint — which is why ``self_signed`` makes it ONCE and reuses it until
    it expires.  Behind a port so the CLI dispatches ``ProvideApiTls`` instead
    of importing the adapter, and never does network I/O of its own.
    """

    @abstractmethod
    def self_signed(self, directory: Path, bind_host: str) -> TlsFiles:
        """The pair in *directory*, made for every address this host answers on."""

    @abstractmethod
    def supplied(self, cert: Path, key: Path) -> TlsFiles:
        """The user's own certificate and key, with the certificate's fingerprint."""
