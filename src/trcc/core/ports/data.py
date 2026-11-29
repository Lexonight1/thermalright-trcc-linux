"""Data archives and the hosted theme catalog."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..models import CloudCategory, CloudThemeEntry


# =========================================================================
# DataInstaller — fetch + extract per-resolution data archives
# =========================================================================


class DataInstaller(ABC):
    """Port for installing on-demand data archives (themes / web / masks).

    Concrete: ``HttpDataInstaller`` (``adapters/repo/data_install.py``), which
    downloads from GitHub releases and extracts.  ``DataInstallService`` depends
    on this port so the service layer never names the HTTP/extraction adapter.
    """

    @abstractmethod
    def install(
        self, archive_name: str, target_dir: Path, *, subpath: str = "",
    ) -> bool:
        """Fetch *archive_name* and extract into *target_dir*; True if populated."""
        ...


# =========================================================================
# CloudCatalog — read side of the hosted theme catalog
# =========================================================================


class CloudCatalog(ABC):
    """Port for the hosted cloud theme catalog.

    Concrete: ``CzhordeCatalog`` (``adapters/theme/cloud.py``).  ``CloudTheme
    Service`` depends on this port (+ the ``CloudCategory`` / ``CloudThemeEntry``
    DTOs in ``core.models``) so the service never names the catalog adapter.
    """

    @abstractmethod
    def categories(self) -> tuple[CloudCategory, ...]:
        """The catalog's category table."""
        ...

    @abstractmethod
    def list_themes(self, category: str = "all") -> list[CloudThemeEntry]:
        """Enumerate theme entries in *category* (or all categories)."""
        ...

    @abstractmethod
    def download_theme(self, theme_id: str, resolution: str | None = None) -> Path:
        """Fetch ``<theme_id>.mp4`` (cached); return its local path."""
        ...

    @abstractmethod
    def downloaded(self, resolution: str) -> tuple[str, ...]:
        """Ids of the videos already cached for *resolution* (``"WxH"``)."""
        ...
