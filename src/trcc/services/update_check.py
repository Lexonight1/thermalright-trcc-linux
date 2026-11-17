"""Whether a newer TRCC exists -- asked for every window, by the App.

``UpdateWatch`` owns the cadence; this is what each tick does: check through
the one Command every UI's check goes through (the module index riding along,
at most once a day), then tell every window the answer.  It holds the App, as
the frame drivers do: the check is a Command, and the module installer is
built after it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from ..core.events import UpdateChecked

if TYPE_CHECKING:
    from ..app import App
    from ..core.results import UpdateCheckResult

log = logging.getLogger(__name__)


class UpdateCheck:
    """The update watch's check, and its report to every window."""

    def __init__(self, app: App) -> None:
        log.debug("UpdateCheck.__init__")
        self._app = app

    def check(self) -> UpdateCheckResult:
        """The watch's check: the one Command every UI's check goes through.
        The module index rides along -- read once a day at most, and only
        when a module is installed -- so a module taken back stops."""
        log.debug("UpdateCheck.check")
        self._app.module_installer.check_daily(datetime.now(timezone.utc))
        from ..core.commands import CheckForUpdate
        return self._app.dispatch(CheckForUpdate())

    def report(self, result: UpdateCheckResult) -> None:
        """Each answer, for every window."""
        log.info("UpdateCheck.report: ok=%s available=%s latest=%s",
                 result.ok, result.update_available, result.latest_version)
        self._app.events.publish(UpdateChecked(
            ok=result.ok, local_version=result.local_version,
            latest_version=result.latest_version,
            release_url=result.release_url,
            update_available=result.update_available,
            message=result.message))
