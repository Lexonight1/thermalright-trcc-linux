"""Overlay Commands -- the switch, masks, elements and the layout."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, TypeGuard, get_args

from ..errors import TrccError
from ..events import (
    MaskApplied,
    MaskPositionChanged,
    MaskVisibilityChanged,
    OverlayChanged,
)
from ..models import (
    OVERLAY_DEFAULT_CLOCK_SOURCE,
    OVERLAY_DEFAULT_COLOR,
    OVERLAY_DEFAULT_FORMAT,
    OVERLAY_DEFAULT_SIZE,
    Capability,
    ClockSource,
    OverlayElement,
    OverlayElementType,
    ThemeDir,
    element_fields,
    is_module_ref,
    new_overlay_id,
)
from ..results import (
    MaskApplyResult,
    MaskPositionResult,
    MaskVisibilityResult,
    OverlayConfigResult,
    OverlayElementDeleteResult,
    OverlayElementResult,
    OverlayLayoutResult,
    OverlayResult,
)
from ._base import Command, Query
from ._helpers import (
    _element_to_entry,
    _invalidate_scene,
    _module_title,
    _resolve_mask_path,
    decoded_size,
    resolve_overlay_layout,
    seed_screencast_rect,
)

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger(__name__)


def _is_clock_source(source: str) -> TypeGuard[ClockSource]:
    """Whether *source* is a clock source ``clock_text`` can draw.

    Anything else renders as an empty string forever -- a blank element, with
    only a per-frame DEBUG line to say why -- so the edit Commands refuse it.
    """
    valid = source in get_args(ClockSource)
    log.debug("_is_clock_source: %r -> %s", source, valid)
    return valid


def _is_element_type(kind: str) -> TypeGuard[OverlayElementType]:
    """Whether *kind* is an overlay element type the renderer draws."""
    valid = kind in get_args(OverlayElementType)
    log.debug("_is_element_type: %r -> %s", kind, valid)
    return valid


@dataclass(frozen=True, slots=True)
class EnableOverlay(Command[OverlayResult]):
    """Toggle the metric overlay layer for a device.

    When disabled, RenderAndSend skips the text/metric layer entirely —
    just the bg+mask renders. Useful for users who want a clean wallpaper
    without sensor readouts.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    enabled: bool

    def execute(self, app: App) -> OverlayResult:
        log.debug("execute: app=%s", app)
        app.settings.set_overlay_enabled(self.key, self.enabled)
        _invalidate_scene(app, self.key)
        app.events.publish(OverlayChanged(key=self.key, enabled=self.enabled))
        return OverlayResult(
            ok=True, key=self.key, enabled=self.enabled,
            message=(f"overlay {'enabled' if self.enabled else 'disabled'} "
                     f"for {self.key}"),
        )


@dataclass(frozen=True, slots=True)
class ApplyMask(Command[MaskApplyResult]):
    """Set a user-supplied mask image that overrides the active theme's mask.

    Accepts either a direct image file (``.png``/``.jpg``/etc.) or a
    legacy mask directory containing ``01.png`` (the layout used by
    Thermalright's cloud mask catalog and by ``UploadCustomMask``).
    Stores the **resolved absolute file path** so subsequent renders
    aren't affected by ``os.chdir`` between calls.
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.MASK
    key: str
    path: Path

    def execute(self, app: App) -> MaskApplyResult:
        log.info("ApplyMask: key=%s path=%s", self.key, self.path)
        candidate = self.path
        if not candidate.exists():
            log.warning("ApplyMask: mask path does not exist: %s", candidate)
            return MaskApplyResult(
                ok=False, key=self.key, path=str(candidate),
                message=f"mask file does not exist: {candidate}",
            )
        resolved_file = _resolve_mask_path(candidate)
        if resolved_file is None:
            log.warning(
                "ApplyMask: %s is neither a supported image nor a legacy "
                "mask dir with %s — rejecting",
                candidate, ThemeDir.MASK,
            )
            return MaskApplyResult(
                ok=False, key=self.key, path=str(candidate),
                message=(f"mask path is neither a supported image file "
                         f"nor a legacy mask directory with "
                         f"{ThemeDir.MASK}: {candidate}"),
            )
        resolved = str(resolved_file.resolve())
        log.info("ApplyMask: resolved %s → %s", candidate, resolved)
        # Decoded BEFORE anything is saved: a mask saved undecodable made every
        # render after it raise, and stayed saved across restarts (2026-11-13).
        try:
            mw, mh = decoded_size(app, resolved_file)
        except TrccError as e:
            log.warning("ApplyMask: %s does not decode (%s) — rejecting",
                        resolved_file, e)
            return MaskApplyResult(
                ok=False, key=self.key, path=str(candidate),
                message=f"mask image cannot be read: {candidate} ({e})",
            )
        app.settings.set_mask_path(self.key, resolved)
        # Applying a mask makes it visible.  Legacy kept theme_mask_visible
        # True (Windows isDrawMbImage) and drew the mask whenever one was
        # set; without this the png stays hidden when mask_visible was left
        # False by a prior load — a DC-origin theme parses mask_visible=False
        # (_dc.py), so a saved/cloud mask applies its DC layout but the image
        # never composites ("dc shows, png doesn't").
        app.settings.set_mask_visible(self.key, True)
        log.info("ApplyMask: mask_visible=True for %s", self.key)
        # A mask is a new overlay-layout source — drop any live user edits
        # so the mask's own layout (set below) shows instead of being
        # shadowed by edits made against the previous layout.  Mirrors
        # legacy ``apply_mask``, which cleared the theme's overlay before
        # loading the mask's config1.dc, and the C#'s own order — the mask
        # read REPLACES the single array rather than merging into it
        # (``UCXiTongXianShiSet_UCXiTongXianShiSubArray`` clears then re-adds,
        # 2.1.6 UCXiTongXianShi.cs:100-126).  The repopulate is below, once
        # the mask's own elements are parsed; a mask with no readable DC
        # leaves the layer empty and the render falls back exactly as before.
        # Safe on every caller: LoadTheme's internal ApplyMask runs after
        # LoadTheme has already established the layer, and RestoreDeviceState
        # never calls ApplyMask.
        # NO pre-clear.  The repopulate below REPLACES the layer wholesale
        # when the mask carries a layout, so clearing first buys nothing — and
        # since an empty layer now means "draw nothing" rather than "fall back
        # to the theme", a mask with no readable config1.dc would have blanked
        # the overlay.  The warning branch below already promises the opposite
        # ("keeping theme's overlay layout"); without the pre-clear that
        # promise is true.
        # Auto-position the mask using its own config1.dc — legacy
        # ``OverlayService.calculate_mask_position`` behaviour: full-size
        # masks at (0,0); sub-screen masks read center coords from the
        # sibling DC trailer and convert to top-left; missing/unreadable
        # DC = center on the canvas.  Without this, sub-screen masks
        # (most of the cloud catalog) draw at (0,0) and look invisible.
        from ...services import _dc as Dc
        from ...services.overlay import OverlayService
        device = app.devices.get(self.key)
        canvas: tuple[int, int] = (0, 0)
        if device is not None and device.profile is not None:
            canvas = device.profile.resolution
        mask_dir = (
            self.path if self.path.is_dir() else resolved_file.parent
        )
        if mw > 0 and mh > 0 and canvas != (0, 0):
            px, py = OverlayService.calculate_mask_position(
                mask_dir, (mw, mh), canvas,
            )
            app.settings.set_mask_position(self.key, (px, py))
            log.info(
                "ApplyMask: %s sized %dx%d on %dx%d canvas → position (%d, %d)",
                resolved_file.name, mw, mh, canvas[0], canvas[1], px, py,
            )
        # Mask's own config1.dc takes over the metric overlay — legacy
        # ``ThemeLoader.apply_mask`` clears the theme's overlay then
        # ``load_from_dc(mask_dir/config1.dc)``.  Each mask carries its
        # own element list with coordinates aligned to its cutouts; the
        # theme's elements get replaced (not stacked) on apply.
        mask_dc = ThemeDir(mask_dir).dc
        theme = app.active_themes.get(self.key)
        if theme is not None and mask_dc.is_file():
            try:
                dc = Dc.File(mask_dc).read()
            except Exception as e:
                log.warning("ApplyMask: %s DC unreadable (%s) — keeping "
                            "theme's overlay layout", mask_dc, e)
            else:
                # The C# reads Jp* from every DC it loads, a mask's included
                # (FormCZTV.cs:6805, outside the readMyMode gate).
                seed_screencast_rect(app, self.key, dc,
                                     f"mask {mask_dir.name}")
                mask_elements = dc.get("elements") or []
                if mask_elements:
                    # Store on DeviceSettings — not theme.config — so the
                    # mask layout survives a theme swap.  Legacy
                    # ``OverlayService`` held overlay state independently
                    # of the theme dict, so picking a new background
                    # after a mask didn't drop the mask's metric layout.
                    # Mirror that here: settings is the persistent home
                    # for "what the user is currently rendering on top".
                    # A mask is a source change: its layout BECOMES the
                    # device's working layer, exactly as the C# reads the
                    # mask's config1.dc into the same single array a theme
                    # load fills (2.1.6 FormCZTV.cs:5935,
                    # ``ReadSystemConfiguration(mask, readMyMode: false)``).
                    from ..models import OverlayElement
                    app.settings.set_user_overlay_elements(
                        self.key,
                        [OverlayElement.from_dict(el) for el in mask_elements],
                    )
                    log.info(
                        "ApplyMask: %s contributes %d overlay element(s) — "
                        "adopted as the working layer for %s",
                        resolved_file.name, len(mask_elements), self.key,
                    )
        _invalidate_scene(app, self.key)
        app.events.publish(MaskApplied(key=self.key, path=resolved))
        # DeviceRenderObserver wired in App.__init__ subscribes to
        # MaskApplied and dispatches RenderAndSend — no per-Command
        # re-render here.
        return MaskApplyResult(
            ok=True, key=self.key, path=resolved,
            message=f"mask set to {resolved}",
        )


@dataclass(frozen=True, slots=True)
class SetMaskPosition(Command[MaskPositionResult]):
    """Set the mask offset within the canvas, or pass None to reset to (0, 0)."""
    REQUIRES: ClassVar[Capability | None] = Capability.MASK
    key: str
    x: int | None
    y: int | None

    def execute(self, app: App) -> MaskPositionResult:
        log.debug("execute: app=%s", app)
        if (self.x is None) != (self.y is None):
            return MaskPositionResult(
                ok=False, key=self.key,
                message="x and y must both be set or both omitted (None)",
            )
        if self.x is not None and self.y is not None:
            if self.x < 0 or self.y < 0:
                return MaskPositionResult(
                    ok=False, key=self.key,
                    message=(f"mask position must be non-negative; "
                             f"got x={self.x}, y={self.y}"),
                )
            position: tuple[int, int] | None = (self.x, self.y)
        else:
            position = None
        app.settings.set_mask_position(self.key, position)
        _invalidate_scene(app, self.key)
        app.events.publish(MaskPositionChanged(key=self.key, position=position))
        return MaskPositionResult(
            ok=True, key=self.key, position=position,
            message=(f"mask position set to {position}" if position
                     else "mask position cleared (default to 0,0)"),
        )


@dataclass(frozen=True, slots=True)
class SetMaskVisible(Command[MaskVisibilityResult]):
    """Toggle the mask overlay visibility for a device."""
    REQUIRES: ClassVar[Capability | None] = Capability.MASK
    key: str
    visible: bool

    def execute(self, app: App) -> MaskVisibilityResult:
        log.debug("execute: app=%s", app)
        app.settings.set_mask_visible(self.key, self.visible)
        _invalidate_scene(app, self.key)
        app.events.publish(
            MaskVisibilityChanged(key=self.key, visible=self.visible),
        )
        return MaskVisibilityResult(
            ok=True, key=self.key, visible=self.visible,
            message=(f"mask {'shown' if self.visible else 'hidden'} "
                     f"for {self.key}"),
        )


def _refused_module_fields(key: str, kind: str | None, ref: str | None,
                           width: int | None, height: int | None,
                           ) -> OverlayElementResult | None:
    """Why a module element's fields cannot be taken -- a ref of any other
    shape than ``<folder>/<id>`` (``is_module_ref``), a negative size, or a
    module element added with nothing to draw -- else None."""
    if ref and not is_module_ref(ref):
        why = f"a module element's ref is <folder>/<id>, not {ref!r}"
    elif (width is not None and width < 0) or (height is not None and height < 0):
        why = f"a module element cannot be {width}x{height}"
    elif kind == "module" and not (ref and width and height):
        why = "a module element needs a ref, a width and a height"
    else:
        log.debug("_refused_module_fields: %s ok", key)
        return None
    log.warning("overlay element: %s refused -- %s", key, why)
    return OverlayElementResult(ok=False, key=key, element=None, message=why)


@dataclass(frozen=True, slots=True)
class AddOverlayElement(Command[OverlayElementResult]):
    """Add a user-edited element to a device's overlay layer.

    ``element_id`` is auto-generated (UUID4) when omitted so callers don't
    have to think about it.  Returned in the result so subsequent
    Update/Delete Commands can reference it.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    type: str = "text"
    x: int = 0
    y: int = 0
    color: str = OVERLAY_DEFAULT_COLOR
    size: int = OVERLAY_DEFAULT_SIZE
    #: Font family; "" keeps the theme default (OverlayElement.font).
    font: str = ""
    bold: bool = False
    italic: bool = False
    text: str = ""
    metric: str = ""
    format: str = OVERLAY_DEFAULT_FORMAT
    show_unit: bool = True
    source: str = OVERLAY_DEFAULT_CLOCK_SOURCE
    #: type == "module" (#328): what the module draws, and its rectangle.
    ref: str = ""
    width: int = 0
    height: int = 0
    element_id: str = ""

    def execute(self, app: App) -> OverlayElementResult:
        log.debug("execute: app=%s", app)
        if (refused := _refused_module_fields(self.key, self.type, self.ref,
                                              self.width, self.height)) is not None:
            return refused
        if not _is_element_type(self.type):
            return OverlayElementResult(
                ok=False, key=self.key, element=None,
                message=f"Invalid element type {self.type!r} (expected one of "
                        f"{', '.join(get_args(OverlayElementType))})",
            )
        # ``source`` is what a CLOCK draws; text and metric elements ignore it.
        source: ClockSource = OVERLAY_DEFAULT_CLOCK_SOURCE
        if _is_clock_source(self.source):
            source = self.source
        elif self.type == "clock":
            log.warning("AddOverlayElement: %s refused clock source %r",
                        self.key, self.source)
            return OverlayElementResult(
                ok=False, key=self.key, element=None,
                message=f"Invalid clock source {self.source!r} (expected one of "
                        f"{', '.join(get_args(ClockSource))})",
            )
        eid = self.element_id or new_overlay_id()
        existing = {
            e.id for e in
            (app.settings.for_device(self.key).user_overlay_elements or ())
        }
        if eid in existing:
            return OverlayElementResult(
                ok=False, key=self.key, element=None,
                message=f"Overlay element id {eid!r} already exists",
            )
        element = OverlayElement(**{**element_fields(self),
                                    "id": eid, "source": source})
        app.settings.add_user_overlay_element(self.key, element)
        _invalidate_scene(app, self.key)
        app.events.publish(OverlayChanged(key=self.key, enabled=True))
        return OverlayElementResult(
            ok=True, key=self.key, element=_element_to_entry(element),
            message=f"Added overlay element {eid}",
        )


@dataclass(frozen=True, slots=True)
class PlaceModule(Command[OverlayElementResult]):
    """Put *module*'s picture in panel *key*'s layout (#328): a module
    element at *x*, *y*, *width* x *height* -- the rest of the panel from
    *x*, *y* when the size is left 0, so it shows where it can be seen and
    shrunk; a third was a sliver on a 462x1920 Trofeo (#328).  What it draws is what the module draws on this panel
    now (its kind's ``snapshot``), saved so the theme carries it: a ref no
    one has to type.  The element then draws it, live, and a theme saved
    from here keeps it.

    One per layout: a second is refused -- move or resize the one there.
    *module* "" is the one drawing on the panel now, its background or its
    box: the App's to answer, so no UI has to guess it.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    module: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    def execute(self, app: App) -> OverlayElementResult:
        from ..geometry import oriented_canvas
        from ._helpers import device_overlay_layout
        s = app.settings.for_device(self.key)
        module = self.module or s.chosen_module or (s.inset.module if s.inset else "")
        log.info("PlaceModule: %s <- %s (asked %r) at %d,%d %dx%d", self.key, module,
                 self.module, self.x, self.y, self.width, self.height)
        title = _module_title(app, module)
        device = app.devices.get(self.key)
        kind = app.drawing.background_kind_of(module) if module else None
        payload = kind.snapshot(self.key) if kind is not None else None
        placed = next((e for e in device_overlay_layout(app, self.key)
                       if e.get("type") == "module"), None)
        if device is None or device.profile is None:
            why = f"{self.key} is not connected"
        elif not module:
            why = (f"no module draws on {self.key} -- show one there first "
                   "(Background or Box), then place it")
        elif kind is None:
            why = f"{title or module} is off or not installed -- turn it on in Modules"
        elif payload is None:
            why = (f"{title} draws nothing on {self.key} -- show it there first "
                   "(Background or Box), then place it")
        elif placed is not None:
            why = (f"this layout already has a module picture ({placed.get('id')}) "
                   "-- move or resize that one")
        else:
            canvas = oriented_canvas(device.profile, s.orientation)
            ref = app.themes.store_background_config(kind.prefix, payload)
            log.info("PlaceModule: %s draws %s as %s", self.key, payload, ref)
            return app.dispatch(AddOverlayElement(
                key=self.key, type="module", x=self.x, y=self.y, ref=ref,
                width=self.width or max(1, canvas[0] - self.x),
                height=self.height or max(1, canvas[1] - self.y)))
        log.warning("PlaceModule: %s refused -- %s", self.key, why)
        return OverlayElementResult(ok=False, key=self.key, element=None, message=why)


@dataclass(frozen=True, slots=True)
class UpdateOverlayElement(Command[OverlayElementResult]):
    """Mutate fields on an existing user-edited overlay element."""
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    element_id: str
    x: int | None = None
    y: int | None = None
    color: str | None = None
    size: int | None = None
    font: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    text: str | None = None
    metric: str | None = None
    format: str | None = None
    show_unit: bool | None = None
    source: str | None = None
    ref: str | None = None
    width: int | None = None
    height: int | None = None

    def execute(self, app: App) -> OverlayElementResult:
        log.debug("execute: app=%s", app)
        if (refused := _refused_module_fields(self.key, None, self.ref, self.width,
                                              self.height)) is not None:
            return refused
        if self.source is not None and not _is_clock_source(self.source):
            log.warning("UpdateOverlayElement: %s refused clock source %r",
                        self.key, self.source)
            return OverlayElementResult(
                ok=False, key=self.key, element=None,
                message=f"Invalid clock source {self.source!r} (expected one "
                        f"of {', '.join(get_args(ClockSource))})",
            )
        try:
            element = app.settings.update_user_overlay_element(
                self.key, self.element_id, **element_fields(self),
            )
        except KeyError as e:
            return OverlayElementResult(
                ok=False, key=self.key, element=None, message=str(e),
            )
        _invalidate_scene(app, self.key)
        app.events.publish(OverlayChanged(key=self.key, enabled=True))
        return OverlayElementResult(
            ok=True, key=self.key, element=_element_to_entry(element),
            message=f"Updated overlay element {self.element_id}",
        )


@dataclass(frozen=True, slots=True)
class DeleteOverlayElement(Command[OverlayElementDeleteResult]):
    """Remove a user-edited overlay element by id."""
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    element_id: str

    def execute(self, app: App) -> OverlayElementDeleteResult:
        log.debug("execute: app=%s", app)
        try:
            app.settings.delete_user_overlay_element(self.key, self.element_id)
        except KeyError as e:
            return OverlayElementDeleteResult(
                ok=False, key=self.key, element_id=self.element_id,
                message=str(e),
            )
        _invalidate_scene(app, self.key)
        app.events.publish(OverlayChanged(key=self.key, enabled=True))
        return OverlayElementDeleteResult(
            ok=True, key=self.key, element_id=self.element_id,
            message=f"Deleted overlay element {self.element_id}",
        )


@dataclass(frozen=True, slots=True)
class ResolveOverlay(Query[OverlayLayoutResult]):
    """Ask what is on the device's screen — the read side of overlay.

    The other seven overlay Commands all mutate.  Nothing could ASK, so both
    Qt skins reached past the bus for the answer (one through an App method,
    one by importing the service outright) and cli/api simply had no way to
    find out what a device is displaying.

    Every element comes back with an id, minted positionally where a theme
    supplied none — see ``services.overlay.effective_overlay_layout``.  The
    working layer's ids are what :class:`UpdateOverlayElement` and
    :class:`DeleteOverlayElement` take.

    Always ``ok=True``.  An empty layout is a normal answer, not a failure —
    a device with no theme loaded genuinely has nothing on screen, and
    ``ok=False`` escalates to WARNING through ``App.dispatch``, which would
    warn on every poll of a device sitting at its pre-load state.  Callers
    distinguish the empty answers with :attr:`~OverlayLayoutResult.source`
    and :attr:`~OverlayLayoutResult.enabled`.
    """
    key: str

    def execute(self, app: App) -> OverlayLayoutResult:
        # The whole answer is built in one place so Flash resolves the same
        # ids this hands out.  DEBUG because dispatch already logs entry and
        # outcome at INFO — this line only marks which caller asked.
        log.debug("ResolveOverlay: key=%s", self.key)
        return resolve_overlay_layout(app, self.key)


@dataclass(frozen=True, slots=True)
class SetOverlayConfig(Command[OverlayConfigResult]):
    """Replace the user-overlay layer wholesale.

    Useful when the GUI ships a full edit (drag-out from a panel).
    Each ``elements`` entry is a flat dict matching ``OverlayElement.to_dict``.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    elements: tuple[dict, ...] = ()

    def execute(self, app: App) -> OverlayConfigResult:
        log.debug("execute: app=%s", app)
        parsed: list[OverlayElement] = []
        for raw in self.elements:
            element = OverlayElement.from_dict(dict(raw))
            if not element.id:
                return OverlayConfigResult(
                    ok=False, key=self.key, elements=[],
                    message="Every element must carry an id",
                )
            if not _is_element_type(element.type):
                return OverlayConfigResult(
                    ok=False, key=self.key, elements=[],
                    message=f"Invalid element type {element.type!r}",
                )
            if (refused := _refused_module_fields(
                    self.key, element.type, element.ref, element.width,
                    element.height)) is not None:
                return OverlayConfigResult(ok=False, key=self.key, elements=[],
                                           message=refused.message)
            parsed.append(element)
        app.settings.set_user_overlay_elements(self.key, parsed)
        _invalidate_scene(app, self.key)
        # Report the device's actual toggle, not a hardcoded True.  This
        # Command sets the LAYOUT; whether the overlay is switched on is
        # ``DeviceSettings.overlay_enabled``'s to say (the single authority —
        # see the ``build_overlay`` comment in services/display.py).
        app.events.publish(OverlayChanged(
            key=self.key,
            enabled=app.settings.for_device(self.key).overlay_enabled,
        ))
        return OverlayConfigResult(
            ok=True, key=self.key,
            elements=[_element_to_entry(e) for e in parsed],
            message=f"Overlay set to {len(parsed)} element(s)",
        )
