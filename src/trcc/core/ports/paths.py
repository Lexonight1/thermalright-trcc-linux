"""Paths — where user data lives on this OS."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path

from .._safe import is_under
from ..logs import per_frame

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# Paths — where user data lives on this OS
# =========================================================================


class Paths(ABC):
    """Filesystem locations.  Each OS resolves these differently.

    Resolution-aware helpers (`theme_dir`, `cloud_theme_dir`,
    `cloud_mask_dir`, `user_mask_dir`) are concrete on the ABC because
    every OS uses the same subpath layout — only the root differs.

    Layout convention: ``data_dir()`` is the package + cloud-downloaded
    content root (``~/.trcc/data/``); ``user_data_dir()`` is the
    user-saved content root (``~/.trcc-user/data/``).  Both carry the
    identical per-resolution sub-tree — resolving a default vs a user
    asset differs only by which root you start from:

        <root>/theme{w}{h}/<name>/      (themes)
        <root>/web/{w}{h}/              (backgrounds)
        <root>/web/zt{w}{h}/<id>/       (masks + their config1.dc)

    ``user_content_dir()`` is the parent (``~/.trcc-user/``); user data
    lives under its ``data/`` child so the two trees mirror exactly.
    """

    @abstractmethod
    def config_dir(self) -> Path: ...

    @abstractmethod
    def data_dir(self) -> Path: ...

    @abstractmethod
    def user_content_dir(self) -> Path: ...

    @abstractmethod
    def log_file(self) -> Path: ...

    def user_data_dir(self) -> Path:
        """User-saved content root — mirrors :meth:`data_dir`'s ``/data``
        layout under :meth:`user_content_dir`.

        Concrete on the ABC: every OS roots user content at
        ``user_content_dir() / "data"``, so the user sub-tree is the
        byte-for-byte twin of the default one and resolution differs
        only by which root you start from.
        """
        frame_log.debug("user_data_dir: called")
        return self.user_content_dir() / "data"

    def user_modules_dir(self) -> Path:
        """Where the modules the user installed live, one folder each --
        beside their data, never inside the app's own files."""
        log.debug("user_modules_dir: called")
        return self.user_content_dir() / "modules"

    def module_workspace_dir(self) -> Path:
        """Where a module's author writes it, one folder each -- run from
        there, live, while developer mode is on.  Beside the installed ones,
        never mixed with them: nothing here was installed or reviewed."""
        log.debug("module_workspace_dir: called")
        return self.user_content_dir() / "workspace"

    #: The report's file name when the user names no file (``trcc report``).
    REPORT_FILE_NAME = "trcc-report.txt"

    def report_file(self) -> Path:
        """Where ``trcc report`` writes when the user names no file: one they
        can find and attach whole.  Beside the settings by default; an OS
        layer that knows the user's home puts it there."""
        path = self.config_dir() / self.REPORT_FILE_NAME
        log.debug("report_file: %s", path)
        return path

    def is_user_content(self, path: Path) -> bool:
        """True when *path* is an asset the USER authored, not a shipped one.

        **The one place this question is answered.**  It decides how a
        background is fitted: user content arrives at its NATIVE resolution
        and honours ``DeviceSettings.fit_mode``; program/cloud content is
        pre-authored at the device canvas and takes the C# native-or-black
        width test (``Renderer.bg_fit``).  ``PlayVideo`` asks the same
        question to pick a decode size, and the two answers have to agree or
        a natively-decoded upload meets the canvas-sized rule.

        They did not agree.  ``DisplayService`` used to ask it of the active
        THEME's directory, which says nothing about where the background
        came from -- a ``background_path`` override and a reference theme's
        asset both resolve outside the theme dir -- so the same file rendered
        or went black depending on which theme happened to be selected.

        **Defined by what it is NOT: program content, under** :meth:`data_dir`.
        That tree is the only one pre-scaled to the panel — stock themes, cloud
        backgrounds and masks, all downloaded by the app.  Everything else is
        the user's, including a file picked from ``~/Downloads`` that was never
        copied into :meth:`user_content_dir`.  It used to be the other way
        round ("user = under user_content_dir"), which filed such a file as
        program content: a picked video decoded at canvas size, stretched, with
        W/H doing nothing, and a picked photo wider than the panel went black
        (#291).  Measured before the flip: every program root the port hands
        out (``theme_dir``, ``cloud_theme_dir``, ``cloud_mask_dir`` and their
        per-SKU siblings) derives from :meth:`data_dir`.
        Concrete on the ABC: every OS roots program data the same way, only
        the root differs.
        """
        user = not is_under(path, self.data_dir())
        frame_log.debug("is_user_content: %s → %s", path, user)
        return user

    def theme_dir(self, width: int, height: int, variant: str = "") -> Path:
        """Themes shipped with the app or downloaded from GitHub releases.

        *variant* is the per-SKU artwork suffix from
        ``core.protocol.artwork_variant`` -- ``""`` for every panel except the
        1600x720 pair, which has separate libraries at SUB 2/3/4.  It defaults
        to the unsuffixed library, so a caller that does not know the device's
        SUB gets exactly what it got before.
        """
        log.debug("theme_dir: %dx%d variant=%r", width, height, variant)
        return self.data_dir() / f"theme{width}{height}{variant}"

    def user_theme_dir(self, width: int, height: int) -> Path:
        """Per-resolution user-saved theme dir.

        Same subpath as :meth:`theme_dir`, rooted at :meth:`user_data_dir`.
        """
        log.debug("user_theme_dir: %dx%d", width, height)
        return self.user_data_dir() / f"theme{width}{height}"

    def user_module_dir(self, module: str) -> Path:
        """What the user keeps for *module* -- its saved themes among it --
        kept when it is switched off or deleted."""
        log.debug("user_module_dir: %s", module)
        return self.user_data_dir() / "modules" / module

    def user_module_theme_dir(self, module: str, width: int, height: int) -> Path:
        """The user-saved themes whose background *module* draws, per
        resolution -- listed only while it is on."""
        log.debug("user_module_theme_dir: %s %dx%d", module, width, height)
        return self.user_module_dir(module) / f"theme{width}{height}"

    def cloud_theme_dir(self, width: int, height: int,
                        variant: str = "") -> Path:
        """Cloud-catalog themes (backgrounds) downloaded at runtime.

        Same *variant* suffix as :meth:`theme_dir`.
        """
        log.debug("cloud_theme_dir: %dx%d variant=%r", width, height, variant)
        return self.data_dir() / "web" / f"{width}{height}{variant}"

    def user_background_dir(self, width: int, height: int) -> Path:
        """Per-resolution user-saved backgrounds.

        Same subpath as :meth:`cloud_theme_dir`, rooted at
        :meth:`user_data_dir` — user backgrounds mirror cloud ones.
        """
        log.debug("user_background_dir: %dx%d", width, height)
        return self.user_data_dir() / "web" / f"{width}{height}"

    def cloud_mask_dir(self, width: int, height: int,
                       variant: str = "") -> Path:
        """Cloud-catalog masks downloaded at runtime.

        Takes ``core.protocol.mask_variant`` rather than ``artwork_variant``:
        masks have one arm the other libraries do not (480x480 at PM 3).
        """
        log.debug("cloud_mask_dir: %dx%d variant=%r", width, height, variant)
        return self.data_dir() / "web" / f"zt{width}{height}{variant}"

    def user_mask_dir(self, width: int, height: int) -> Path:
        """User-created masks — survives uninstall + redownload.

        Same subpath as :meth:`cloud_mask_dir`, rooted at
        :meth:`user_data_dir` — user masks mirror cloud ones.
        """
        log.debug("user_mask_dir: %dx%d", width, height)
        return self.user_data_dir() / "web" / f"zt{width}{height}"

    def user_screencast_dir(self) -> Path:
        """User screencast configs (captured region + params) that a saved
        theme references.  Not resolution-keyed — a screencast is a live
        region descriptor, not a per-resolution asset."""
        log.debug("user_screencast_dir")
        return self.user_data_dir() / "screencast"

    def user_media_player_dir(self) -> Path:
        """User media-player configs (source URI) that a saved theme
        references.  Not resolution-keyed — the source is a path/URL, scaled
        at play time."""
        log.debug("user_media_player_dir")
        return self.user_data_dir() / "media_player"
