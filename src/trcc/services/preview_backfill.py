"""Cloud tiles get their GIFs after a data install.

A video downloaded while ffmpeg was missing, or whose GIF failed, kept a static
tile for good.  Each install that lands gives its resolution's videos -- both
orientations -- their GIFs, on a thread of its own, one backfill at a time.
The App subscribes :meth:`on_data_installed` to ``DataInstalled``.
"""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..core.events import DataInstalled
    from .cloud_theme import CloudThemeService

log = logging.getLogger(__name__)

#: The thread that gives downloaded cloud videos their tile GIFs -- it starts on
#: its own after a data install, so a log watcher can tell its lines apart.
PREVIEW_BACKFILL_THREAD = "trcc-cloud-previews"


class PreviewBackfill:
    """Gives a landed install's cloud videos their tile GIFs."""

    def __init__(self, cloud_themes: CloudThemeService) -> None:
        log.debug("PreviewBackfill.__init__")
        self._cloud_themes = cloud_themes
        # One backfill at a time: two installs can land together.
        self._lock = threading.Lock()

    def on_data_installed(self, event: DataInstalled) -> None:
        """``DataInstalled`` -> backfill that resolution's cloud tile GIFs."""
        log.debug("on_data_installed: %s ok=%s", event.resolution, event.ok)
        if not event.ok:
            return
        threading.Thread(target=self._backfill_previews,
                         args=(event.resolution,), daemon=True,
                         name=PREVIEW_BACKFILL_THREAD).start()

    def _backfill_previews(self, resolution: tuple[int, int]) -> None:
        """Both orientations' cloud videos; one backfill at a time."""
        w, h = resolution
        with self._lock:
            for size in dict.fromkeys(((w, h), (h, w))):
                try:
                    self._cloud_themes.backfill_previews(size)
                except Exception:
                    log.exception("_backfill_previews: %dx%d failed", *size)
