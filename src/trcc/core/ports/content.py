"""ContentStore — the filesystem port."""
from __future__ import annotations

import builtins
from abc import ABC, abstractmethod
from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..models import DiscoveredMask, Theme, WebPreviewInfo


# =========================================================================
# ContentStore — the filesystem port
# =========================================================================
#
# ``Paths`` answers *where* a thing belongs; nothing answered *put it there*,
# so the inner rings called ``shutil`` / ``zipfile`` / ``pathlib`` directly —
# 72 times.  Storage was the one outbound dependency of the 23 declared here
# with no port, and it drifted exactly where it was unmeasured.
#
# The surface below is EXTRACTED, not designed: every method is a call the
# real consumers already make (``core/commands/theme.py``, ``services/
# display.py``, ``core/commands/_helpers.py``).  ONE port, not a read/write/
# archive triple — three ABCs that one class implements is not ISP, and no
# partial implementor exists.  The day one does, split it then.
#
# The read side returns ``Path``, deliberately.  ``display.py`` hands
# ``background_path`` straight to the renderer and video goes to ffmpeg, an
# external process that needs a real file; a bytes-only port would force a
# rewrite of render + decode and still lose.  ``CloudCatalog.download_theme``
# already sets that precedent.


class SingleFileTheme(ABC):
    """A one-file theme directory being assembled — yielded by
    :meth:`ContentStore.single_file_theme`.

    ``LoadImage`` and ``LoadVideo`` each turn an arbitrary file the user
    picked into a minimal theme so the ordinary ``LoadTheme`` path renders
    it.  It is not listed in ``theme list``.  Both hand-rolled the same twenty lines;
    this is the seam those lines collapsed into.
    """

    __slots__ = ()

    path: Path
    name: str

    @abstractmethod
    def install(self, source: Path, filename: str) -> Path:
        """Copy *source* in as *filename*, skipping an unchanged re-run."""

    @abstractmethod
    def adopt(self, produced: Path, filename: str) -> Path:
        """Move an already-produced file (a transcoder output) in as
        *filename*, and clear the temp directory it came from."""


class ContentStore(ABC):
    """Where themes, masks, backgrounds and capture configs are kept.

    Concrete: ``FileContentStore`` (``adapters/theme/filesystem.py``) — a filesystem store
    under ``data_dir()`` / ``user_data_dir()``.
    """

    # ── Writers ───────────────────────────────────────────────────────

    @abstractmethod
    def stage(self, target: Path) -> AbstractContextManager[Path]:
        """Build a content unit in a sibling dir, then swap it over *target*.

        Yields the staging directory.  A clean exit swaps it into place; ANY
        exception discards it and leaves *target* exactly as it was, so the
        caller writes its files and does not think about rollback.

        Staging rather than writing into the target is load-bearing: the unit
        being saved is usually the target ITSELF (a prior save re-points the
        active theme at the saved dir), so clearing it first would destroy the
        source's own background and mask before they had been read.
        """

    @abstractmethod
    def single_file_theme(
        self, source: Path, kind: str,
    ) -> AbstractContextManager[SingleFileTheme]:
        """A theme directory wrapping ONE file — an image or a video.

        Yields the unit; the caller installs its one payload file.  The theme
        marker is written LAST, on a clean exit, so a payload that fails
        half-way leaves a markerless directory ``is_theme_dir`` refuses.
        """

    @abstractmethod
    def store_background(
        self, data: bytes, ext: str, width: int, height: int,
    ) -> str:
        """Store a background in the user library; return its manifest ref.

        Identical bytes dedup to one asset.  *ext* must name a shippable
        background container; anything else raises ``ThemeError``.
        """

    @abstractmethod
    def store_mask(
        self, image: bytes, width: int, height: int,
        *, dc: bytes | None = None, name: str | None = None,
    ) -> str:
        """Store a mask unit (``01.png`` + preview + optional DC); return its ref.

        Two keying modes, because two callers mean different things:

        * *name* given — the user NAMED this mask by uploading a file, and the
          name is what they will see in the browser.  It is not a promise about
          the bytes, so a re-store under the same name REPLACES.
        * *name* omitted — the mask was captured implicitly (saving a theme
          copies a loose mask into the library).  There is no user-facing
          identity, so it is content-addressed and identical bytes dedup.

        The id hashes the image **plus its DC**, so two themes sharing a mask
        image but carrying different metrics get distinct units each with its
        own layout — hashing the image alone would collapse them and the
        first DC would win.
        """

    @abstractmethod
    def store_screencast(
        self, region: tuple[int, int, int, int, bool],
    ) -> str:
        """Store a screencast region config; return its ref.

        Not resolution-keyed — a screencast is a live region descriptor, not
        a per-resolution asset.
        """

    @abstractmethod
    def store_media_player(self, uri: str) -> str:
        """Store a media-player source URI; return its ref.  The URI may be a
        local path or a URL/stream — it is stored verbatim."""

    @abstractmethod
    def store_background_config(self, prefix: str,
                                payload: Mapping[str, Any]) -> str:
        """Store a module background's settings as JSON; return the
        ``<prefix>/<id>`` ref a theme's ``background`` carries."""

    # ── Readers ───────────────────────────────────────────────────────

    @abstractmethod
    def load(self, path: Path) -> Theme:
        """Load a theme directory into a ``Theme``.

        Raises ``ThemeError`` if the directory is missing, unreadable, or its
        config is invalid.
        """

    @abstractmethod
    def list(self, directory: Path) -> builtins.list[Theme]:
        """Every theme directly under *directory*.

        An invalid theme is skipped with a warning, never raised — listing
        never fails on one bad theme.
        """

    @abstractmethod
    def list_web_previews(
        self, web_dir: Path,
    ) -> builtins.list[WebPreviewInfo]:
        """The downloaded cloud-theme previews under *web_dir*."""

    @abstractmethod
    def discover_masks(
        self,
        cloud_masks_dir: Path | None = None,
        user_masks_dir: Path | None = None,
    ) -> builtins.list[DiscoveredMask]:
        """Mask metadata from the cloud + user mask dirs.

        Cloud (shipped) first, then user — neither hides the other.  Deduped
        by resolved path, so a same-id user + cloud pair both list.
        """

    @abstractmethod
    def resolve_ref(self, ref: str) -> Path | None:
        """Resolve a manifest ref minted by a ``store_*`` method to a path.

        The store mints refs, so the store resolves them — a caller that has
        just stored something must not re-derive where it went by spelling the
        library layout a second time.
        """

    @abstractmethod
    def overlay_elements(self, path: Path) -> builtins.list[dict]:
        """The elements of an overlay file a user gave, ``{"elements": [...]}``.

        Entries that are not objects are skipped.  Raises ``ThemeError`` when
        the file cannot be read or is not that shape.
        """

    @abstractmethod
    def is_theme_dir(self, path: Path) -> bool:
        """True iff *path* is a directory carrying a theme config.

        The question ``_search_theme_by_name`` and the listing both ask.  It
        is a store question, not a caller one: which marker files count is
        this store's layout knowledge.
        """

    @abstractmethod
    def screencast_region(
        self, theme: Theme,
    ) -> tuple[int, int, int, int, bool] | None:
        """Resolve *theme*'s screencast ref → ``(x, y, w, h, audio)``."""

    @abstractmethod
    def media_player_uri(self, theme: Theme) -> str | None:
        """Resolve *theme*'s media-player ref → its source URI."""

    @abstractmethod
    def background_config(self, ref: str) -> dict[str, Any] | None:
        """The settings a module background *ref* names, or None when it
        names none (a picture's ref is a file)."""

    @abstractmethod
    def module_background(self, theme: Theme) -> tuple[str, str, dict[str, Any]] | None:
        """*theme*'s background as a module draws it -- ``(ref, prefix,
        settings)`` -- or None when its background is a picture or a video."""

    @abstractmethod
    def background_path(self, theme: Theme) -> Path | None:
        """*theme*'s background — a referenced library asset, or the in-dir
        static/video file.

        Never the panel thumbnail: returning it would ship the tile to the
        device.
        """

    @abstractmethod
    def video_path(self, theme: Theme) -> Path | None:
        """*theme*'s video, bundled or referenced.

        Separate from :meth:`background_path` so ``LoadTheme`` can choose
        between playing a video and rendering a static frame without
        inspecting a suffix.
        """

    @abstractmethod
    def mask_path(self, theme: Theme) -> Path | None:
        """*theme*'s mask overlay — referenced library unit or in-dir."""

    @abstractmethod
    def preview_path(self, theme: Theme) -> Path | None:
        """*theme*'s panel thumbnail — the browser tile, distinct from what
        the renderer ships to the LCD."""

    @abstractmethod
    def tile_path(self, theme_dir: Path) -> Path | None:
        """Best tile image for a theme DIRECTORY, or None.

        ``Theme.png`` → ``00.png`` → any ``*.png``.  Keyed on a directory
        rather than a :class:`Theme` because listings ask it of paths they have
        not loaded, and it falls back where :meth:`preview_path` does not — the
        store owns which files can stand in for a tile, exactly as it owns which
        files mark a theme dir.

        NOTE the overlap with :meth:`preview_path`, which answers the same
        question more narrowly and is NOT implemented in terms of this.  They
        genuinely disagree for a theme with no ``Theme.png``: one returns None,
        the other falls back.  Unifying them is a behaviour change to the GUI
        grid, not a refactor, so it is recorded here rather than done quietly.
        """

    # ── Whole units in and out ────────────────────────────────────────

    @abstractmethod
    def export(self, theme_path: Path, archive_path: Path, *,
               background: Path | None = None) -> None:
        """Archive a theme as a self-contained, shareable zip.

        DEREFERENCES: a saved theme references its assets in the user
        library, so the resolved bytes are bundled and the ref keys stripped
        — the recipient needs nothing from the sender's library.

        *background* replaces the theme's own background in the archive only
        — a video baked to a ``Theme.zt`` for a ``.tr``, which has no slot for
        an mp4.  The theme on disk is untouched.
        """

    @abstractmethod
    def export_unsaved(
        self, manifest: dict, archive_path: Path, *,
        background: Path | bytes | None,
        mask: Path | None,
        preview: bytes | None,
    ) -> None:
        """Archive a theme that exists only as a device's live state.

        The Windows app's export writes what is ON the panel, saved or not
        (``FormCZTV.buttonDaoChu_Click``), so there is no theme folder to hand
        :meth:`export`.  The caller decides the content -- the manifest, the
        background (PNG bytes, or a video file), the mask image, the grid
        tile -- and this assembles it as a self-contained theme somewhere the
        user never sees, archives it like :meth:`export`, and discards it.
        Nothing lands in the user library, so an export never adds a mask or
        a background to a grid.
        """

    @abstractmethod
    def import_(self, archive_path: Path, into_dir: Path) -> Theme:
        """Unpack a theme archive into *into_dir*.

        Rejects zip-slip; a failed extraction cleans up the partial
        destination rather than leaving a half-written theme.
        """

    @abstractmethod
    def export_dc(
        self, theme_dir: Path, output_path: Path,
        *, elements: list[dict] | None = None,
        flags: dict | None = None,
    ) -> Path:
        """Write *theme_dir*'s config out in the legacy binary layout — for
        sharing with Windows TRCC users.

        *elements* REPLACES the theme's own layout when given: the caller
        passes what the device is actually showing.  *flags* override the
        theme's DC fields the same way (the device's screencast region).
        """

    @abstractmethod
    def write_manifest(self, theme_dir: Path, manifest: dict) -> Path:
        """Persist *manifest* as *theme_dir*'s reference manifest; return its path.

        The caller owns the manifest as DOMAIN data — which background, which
        mask, which elements.  How that becomes bytes on disk (the filename,
        JSON, the encoding, the trailing newline) is the adapter's business and
        the reason this takes a dict rather than a string.
        """

    @abstractmethod
    def write_preview(self, theme_dir: Path, png: bytes) -> Path:
        """Give *theme_dir* the grid tile the chooser shows; return its path.

        ``Theme.png`` is the chooser's tile and is NEVER rendered to a device,
        so a full composite is safe here in a way it would not be for a frame.
        """

    @abstractmethod
    def write_background(self, theme_dir: Path, png: bytes) -> Path:
        """Give *theme_dir* its own background picture (``00.png``); return
        its path.  A theme whose background a module draws keeps a still of
        it here -- what an export carries and a TRCC without the module shows.
        """

    @abstractmethod
    def copy_preview(self, src_theme_dir: Path, dst_theme_dir: Path) -> bool:
        """Copy *src*'s grid tile to *dst*; False when *src* has none.

        A pair rather than read-then-write because "does the source have a tile"
        is the store's question, and answering it in the caller means a probe in
        the caller.  Returning a bool rather than raising keeps it usable as the
        best-effort fallback ``SaveTheme`` needs — a missing tile must never
        fail a save.
        """

    @abstractmethod
    def delete(self, directory: Path, name: str) -> Path:
        """Delete the theme ``directory / name``.

        Confined to *directory* — callers pass the trusted root and the
        target is verified to stay inside it.
        """

    @abstractmethod
    def user_theme_folders(self) -> builtins.list[Path]:
        """Every ordinary per-resolution folder of the user's saved themes
        (``theme{w}{h}`` in the user data folder) -- not a module's --
        resolved, as a saved path to a theme is."""

    @abstractmethod
    def move_theme(self, theme_dir: Path, into: Path) -> Path:
        """Move the theme *theme_dir* into the folder *into*, never over
        another: a taken name becomes "Name (2)", "Name (3)" ...  Returns
        where it is now, resolved; ``OSError`` and it stays where it was."""
