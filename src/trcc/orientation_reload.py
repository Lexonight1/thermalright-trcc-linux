"""A panel turned: its theme, background and mask come from the new folder.

Non-square panels keep a catalogue per oriented resolution (``theme1280480``
and ``theme4801280``, ``web/zt1280480`` and ``web/zt4801280``).  When a panel's
orientation changes, this reloads what it shows from the folder of the new one
-- the port of the C# ``UpDateUCComboBox1``.  The App subscribes it to
``OrientationChanged``, so the CLI, the API, every window and the daemon all
get it.

It holds the App, as the frame drivers do: the reload goes through the App's
Commands and the helpers that take it.  It lives beside ``app.py``, not in
``services/``: it asks the filesystem whether the rotated mask folder exists,
which only the composition root does without a port.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from .core.models import oriented_resolution

if TYPE_CHECKING:
    from .app import App
    from .core.events import OrientationChanged

log = logging.getLogger(__name__)


class OrientationReload:
    """Reloads a turned panel's theme, background and mask."""

    def __init__(self, app: App) -> None:
        log.debug("OrientationReload.__init__")
        self._app = app

    def on_orientation_changed(self, event: OrientationChanged) -> None:
        """``OrientationChanged`` → the folder of the new orientation, with its
        own theme, brightness, split mode and slideshow -- the port of the C#
        ``UpDateUCComboBox1``, which reads that folder's ``Theme.dc``.

        Non-square panels store theme / web-mask catalogs per oriented
        resolution (``theme1280480`` vs ``theme4801280``, ``web/zt1280480`` vs
        ``web/zt4801280``).  The folder's remembered theme loads; never
        visited, the same-named theme there, else Theme1 -- never the theme of
        the folder just left, which drew black on a widescreen panel's
        portrait canvas.  Then the background and the user mask (so an
        explicitly-applied mask wins over the theme's bundled one).
        """
        key = event.key
        device = self._app.devices.get(key)
        if device is None or device.profile is None:
            log.debug("on_orientation_changed: %s not connected — skip", key)
            return
        bw, bh = oriented_resolution(device.profile.resolution, event.degrees)
        paths = self._app.platform.paths()
        s = self._app.settings.for_device(key)
        log.info("on_orientation_changed: %s degrees=%d catalog=%dx%d",
                 key, event.degrees, bw, bh)

        from .core.commands import ApplyMask, LoadCloudTheme
        from .core.commands.theme import show_orientation_theme

        web_root = paths.data_dir() / "web"

        # The folder's own theme and values (``show_orientation_theme``).  The
        # overlay layout does not survive into another folder: LoadTheme takes
        # the folder's own (``_layer_laid_out_elsewhere``), as 2.1.8's
        # ``Theme_Click_Event`` re-copies the working dir on every rotation
        # (FormCZTV.cs:7046-7054).  A restart at the same orientation stays in
        # the same folder, so edits survive it.
        show_orientation_theme(self._app, key, event.degrees)

        # Active cloud background → re-apply from the rotated-resolution web dir.
        # Stored as ``web/{res}/<id>``; ``LoadCloudTheme`` now materialises per
        # ORIENTED resolution, so re-dispatching it re-fetches ``web/{bw}{bh}/<id>``
        # and re-applies — the port of the C# ``buttonSelectBackgroundImage`` →
        # ``ucThemeWeb1.CheakDirectionB`` on every rotation.  After the theme
        # reload (which may reset the override) and before the mask (so the mask
        # still composites on top).  User-uploaded backgrounds (under
        # ``user_content_dir``) are native-res and stay.
        bgp = s.chosen_file
        if bgp:
            bg_path = Path(bgp)
            if (bg_path.parent.parent == web_root
                    and bg_path.parent.name.isdigit()
                    and bg_path.parent.name != f"{bw}{bh}"):
                log.info("on_orientation_changed: reload cloud background "
                         "%s → web/%dx%d", bg_path.name, bw, bh)
                self._app.dispatch(LoadCloudTheme(key=key, theme_id=bg_path.stem))

        # Active user mask → re-resolve to the rotated zt dir (after the theme,
        # so it overrides the theme's bundled mask).  Only cloud zt masks have
        # per-orientation variants; user-uploaded masks are native-res and stay.
        mp = s.mask_path
        if mp and s.mask_visible:
            mask_path = Path(mp)
            zt_parent = mask_path.parent.parent  # .../web/zt{w}{h}
            if (zt_parent.parent == web_root
                    and zt_parent.name.startswith("zt")):
                # Same SKU library on the way out as on the way in: a
                # 480x480 panel at PM 3 lives in zt480480y, and rotating it
                # into plain zt480480 would silently swap its mask set.
                cand = (self._app.libraries(key).cloud_mask_dir(bw, bh)
                        / mask_path.parent.name)
                if cand.exists() and cand != mask_path.parent:
                    log.info("on_orientation_changed: reload mask %s → %s",
                             mask_path.parent.name, cand)
                    self._app.dispatch(ApplyMask(key=key, path=cand))
