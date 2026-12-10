"""What a module draws on a panel -- the ``DrawingServices`` port.

A module draws in one of three places on a panel: its background, a box over
the theme (``DeviceSettings.inset``), or a theme's module element (#328).  This
class decides which, sends it, ends it, and brings it back when its module
starts again -- and keeps the background kinds themes play through, by their
ref prefix.  A Command that loads a theme, plays a video or changes a box asks
it too, through the App's ``drawing``.

It holds the App, as the frame drivers do: what it draws goes through the
App's media, its send workers, its settings and its Commands.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ..core.events import MaskApplied, OverlayChanged
from ..core.logs import per_frame
from ..core.models import (
    Capability,
    InsetChoice,
    ModuleBackground,
    PanelSource,
    is_module_ref,
)
from ..core.ports import BackgroundKind, DrawingServices, FrameSource

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)

#: A module element as it plays: its ref, x, y, width and height.
Drawn = tuple[str, int, int, int, int]


def _drawn(element: dict[str, Any]) -> Drawn:
    """What *element* plays: its ref and rectangle -- a module draws at the
    size it is started at, so a resize must start it again (#328)."""
    drawn = (str(element["ref"]), int(element.get("x", 0)), int(element.get("y", 0)),
             int(element.get("width", 0)), int(element.get("height", 0)))
    log.debug("_drawn: %s", drawn)
    return drawn


class PanelDrawing(DrawingServices):
    """The App's answer to every module's panels and background ports, and to
    the Commands that put a module's drawing back."""

    def __init__(self, app: App) -> None:
        log.debug("PanelDrawing.__init__")
        self._app = app
        #: Every background a module draws, by its theme ref prefix: the
        #: module, and how themes play, save and resume it.
        self._background_kinds: dict[str, tuple[str, BackgroundKind]] = {}
        #: What each panel's module element (#328) plays now -- its ref and
        #: rectangle -- so a layout that still places it the same does not
        #: restart it, and a resize does: the module draws at its size.
        self._element_drawn: dict[str, Drawn] = {}

    def panel_keys(self) -> tuple[str, ...]:
        """The attached devices a background can be drawn on."""
        from ..core.commands._helpers import _lacks
        keys = tuple(key for key in self._app.devices
                     if _lacks(self._app, key, Capability.BACKGROUND) is None)
        log.debug("panel_keys: %s", keys)
        return keys

    def panel_size(self, key: str, module: str | None = None) -> tuple[int, int] | None:
        """Panel *key*'s size, None until reported; raises when absent --
        the box's, upright, when *key* has *module* in a box."""
        profile = self._app.connections.get(key).profile
        if profile is not None and (placed := self._placed(key, module)) is not None:
            from ..core.geometry import element_rect, oriented_canvas
            rect = element_rect(oriented_canvas(
                profile, self._app.settings.for_device(key).orientation),
                int(placed.get("x", 0)), int(placed.get("y", 0)),
                int(placed.get("width", 0)), int(placed.get("height", 0)))
            log.debug("panel_size: %s %s's element -> %s", key, module, rect)
            if rect is not None:
                return rect.width, rect.height
        if profile is not None and (inset := self._box(key, module)) is not None:
            from ..core.geometry import inset_rect, oriented_canvas
            box = inset_rect(oriented_canvas(
                profile, self._app.settings.for_device(key).orientation), inset)
            log.debug("panel_size: %s %s's box -> %dx%d", key, module,
                      box.width, box.height)
            return box.width, box.height
        log.debug("panel_size: %s -> %s", key, profile and profile.resolution)
        return None if profile is None else profile.resolution

    def show_source(self, module: str, key: str, source: FrameSource,
                    fps: float) -> None:
        """*module*'s *source* becomes panel *key*'s background: the video
        stops, the choice is saved, a driver sends it, every UI hears.  Where
        *key* has *module* in a box, it goes in the box instead, and the
        theme -- its video too -- plays on under it."""
        from ..core.commands import StopVideo
        from ..core.commands._helpers import _publish_background
        from .source_driver import InsetDriver, SourceDriver
        if self._placed(key, module) is not None:
            log.info("show_source: %s's module element <- %s (%s, %g fps)", key,
                     source.name, module, fps)
            self._app.media.open_element(key, source)
            self._app.senders.add_task(InsetDriver(self._app, key, 1.0 / fps))
            return
        if self._box(key, module) is not None:
            log.info("show_source: %s's box <- %s (%s, %g fps)", key,
                     source.name, module, fps)
            self._app.media.open_inset(key, source)
            self._app.senders.add_task(InsetDriver(self._app, key, 1.0 / fps))
            return
        log.info("show_source: %s <- %s (%s, %g fps)", key, source.name,
                 module, fps)
        self._app.dispatch(StopVideo(key=key, keep_override=True))   # the module is next
        self._app.settings.set_background(key, ModuleBackground(module))
        self._app.media.open_live(key, PanelSource.MODULE, source)
        self._app.senders.add_task(SourceDriver(self._app, key, PanelSource.MODULE, 1.0 / fps))
        _publish_background(self._app, key)

    def end_source(self, key: str, keep_choice: bool = False,
                   module: str | None = None) -> None:
        """Stop panel *key*'s module source; the theme's own background --
        its video playing again -- returns.  *keep_choice* keeps the module
        as the panel's choice, to resume when it comes back.  Where *key*
        has *module* in a box, the box closes instead -- and without
        *keep_choice* it is no longer chosen."""
        from ..core.commands.video import _theme_background_returns
        from .source_driver import task_key
        if self._placed(key, module) is not None:
            log.info("end_source: %s's module element (%s)", key, module)
            self._app.media.close_element(key)
            self._element_drawn.pop(key, None)
            self._end_picture_driver(key)
            return
        if self._box(key, module) is not None:
            log.info("end_source: %s's box (%s) keep_choice=%s", key, module,
                     keep_choice)
            self._app.media.close_inset(key)
            self._end_picture_driver(key)
            if not keep_choice:
                self._app.settings.set_inset(key, None)
            return
        log.info("end_source: %s keep_choice=%s", key, keep_choice)
        self._app.media.close_live(key, PanelSource.MODULE)
        self._app.senders.remove_task(task_key(key, PanelSource.MODULE))
        if not keep_choice:
            self._app.settings.end_background(key, ModuleBackground)
        _theme_background_returns(self._app, key)

    def source(self, key: str, module: str | None = None) -> FrameSource | None:
        """The module source drawing panel *key* now, if any -- the box's,
        when *key* has *module* in a box."""
        frame_log.debug("PanelDrawing.source: %s %s", key, module)
        if self._placed(key, module) is not None:
            return self._app.media.element(key)
        if self._box(key, module) is not None:
            return self._app.media.inset(key)
        return self._app.media.live(key, PanelSource.MODULE)

    def draws(self, module: str, key: str) -> bool:
        """Whether *module* draws on panel *key*: its background, or its box."""
        found = (self._placed(key, module) is not None
                 or self._box(key, module) is not None
                 or self.panel_source(key) == module)
        log.debug("draws: %s on %s -> %s", module, key, found)
        return found

    def _placed(self, key: str, module: str | None) -> dict[str, Any] | None:
        """Panel *key*'s module element (#328), when *module* draws it -- the
        first in its layout whose ref a background kind of *module*'s owns.
        Ahead of the box and the background: the theme placed it."""
        if module is None:
            return None
        element = self._module_element(key)
        ref = str(element.get("ref")) if element is not None else ""
        owner = self._background_kinds.get(ref.split("/", 1)[0])
        found = element if owner is not None and owner[0] == module else None
        log.debug("_placed: %s %s -> %s", key, module, found is not None)
        return found

    def _module_element(self, key: str) -> dict[str, Any] | None:
        """The first module element in panel *key*'s layout whose ref has
        the one allowed shape -- a shared theme's trcc.json is outside data."""
        from ..core.commands._helpers import device_overlay_layout
        found = next((e for e in device_overlay_layout(self._app, key)
                      if e.get("type") == "module"
                      and is_module_ref(str(e.get("ref", "")))), None)
        log.debug("_module_element: %s -> %s", key, found and found.get("ref"))
        return found

    def _end_picture_driver(self, key: str) -> None:
        """Stop panel *key*'s box driver once neither the box nor the module
        element draws -- both are sent by the one ``InsetDriver``."""
        from .source_driver import inset_task_key
        if self._app.media.inset(key) is None and self._app.media.element(key) is None:
            log.debug("_end_picture_driver: %s", key)
            self._app.senders.remove_task(inset_task_key(key))

    def on_layout_changed(self, event: OverlayChanged | MaskApplied) -> None:
        log.debug("on_layout_changed: %s", event)
        self.sync_element(event.key)

    def sync_element(self, key: str, module: str | None = None) -> None:
        """Panel *key*'s module element as its layout says it (#328): played
        when the layout has one and its module is on, played again when the
        ref changed, ended when the layout has none.  The same module's box
        or background steps aside while it draws -- its choice kept -- and
        comes back when it goes.  *module* limits it to one module's."""
        element = self._module_element(key)
        ref = str(element["ref"]) if element is not None else None
        owner = self._background_kinds.get(ref.split("/", 1)[0]) if ref else None
        if module is not None and (owner is None or owner[0] != module):
            log.debug("sync_element: %s has no element of %s", key, module)
            return
        drawn = _drawn(element) if element is not None else None
        if drawn is not None and drawn == self._element_drawn.get(key) \
                and self._app.media.element(key) is not None:
            log.debug("sync_element: %s already draws %s", key, drawn)
            return
        if self._app.media.element(key) is not None or key in self._element_drawn:
            self._end_element(key, back=drawn is None)
        if drawn is None:
            log.debug("sync_element: %s has no module element", key)
            return
        self._play_element(key, drawn, owner)

    def _end_element(self, key: str, *, back: bool) -> None:
        """Close panel *key*'s module element -- and, *back*, let the box
        and the background it held aside draw again."""
        log.info("_end_element: %s ends %s (back=%s)", key,
                 self._element_drawn.get(key), back)
        self._app.media.close_element(key)
        self._element_drawn.pop(key, None)
        self._end_picture_driver(key)
        if back:
            self.resume_background(key)
            self.resume_box(key)

    def _play_element(self, key: str, drawn: Drawn,
                      owner: tuple[str, BackgroundKind] | None) -> None:
        """Play *drawn*'s ref in panel *key*'s module element through its
        module's kind -- the module's own box or background on this panel
        stepping aside first, the theme's own video playing around it -- or
        say why it waits."""
        from ..core.commands.video import _theme_video_plays
        from ..core.models import PanelSource
        from .source_driver import task_key
        ref = drawn[0]
        payload = self._app.themes.background_config(ref)
        if owner is None or payload is None:
            log.info("_play_element: %s's element %s waits (module %s, settings %s)",
                     key, ref, "on" if owner else "off or absent",
                     "found" if payload is not None else "missing")
            return
        drawer, kind = owner
        if self.panel_source(key) == drawer:
            self._app.media.close_live(key, PanelSource.MODULE)
            self._app.senders.remove_task(task_key(key, PanelSource.MODULE))
            if self._app.media.playback(key) is None:   # its StopVideo unloaded it
                _theme_video_plays(self._app, key)
            else:
                log.debug("_play_element: %s's theme video already plays", key)
        if (inset := self._app.settings.for_device(key).inset) is not None \
                and inset.module == drawer:
            self._app.media.close_inset(key)
        self._element_drawn[key] = drawn
        played = kind.play(key, payload)
        log.info("_play_element: %s plays %s (%s): ok=%s %s", key, ref, drawer,
                 played.ok, played.message)

    def _box(self, key: str, module: str | None) -> InsetChoice | None:
        """Panel *key*'s box, when it holds *module* (and *module* is named)."""
        inset = self._app.settings.for_device(key).inset
        found = inset if module is not None and inset is not None \
            and inset.module == module else None
        frame_log.debug("_box: %s %s -> %s", key, module, found)
        return found

    def panel_source(self, key: str) -> str | None:
        """The module panel *key*'s chosen background belongs to."""
        found = self._app.settings.for_device(key).chosen_module
        log.debug("panel_source: %s -> %s", key, found)
        return found

    def add_background_kind(self, module: str, kind: BackgroundKind) -> None:
        """Themes may play, save and resume *kind* -- *module*'s."""
        log.info("add_background_kind: %s draws %s", module, kind.prefix)
        self._background_kinds[kind.prefix] = (module, kind)

    def remove_background_kind(self, prefix: str) -> None:
        log.info("remove_background_kind: %s", prefix)
        self._background_kinds.pop(prefix, None)

    def background_kind(self, prefix: str) -> BackgroundKind | None:
        """The kind that draws theme refs ``<prefix>/<id>``, while its module
        is on."""
        entry = self._background_kinds.get(prefix)
        log.debug("background_kind: %s -> %s", prefix, entry and entry[0])
        return entry[1] if entry is not None else None

    def background_kind_of(self, module: str) -> BackgroundKind | None:
        """*module*'s background kind, while it is on."""
        found = next((kind for owner, kind in self._background_kinds.values()
                      if owner == module), None)
        log.debug("background_kind_of: %s -> %s", module, found is not None)
        return found

    def resume_backgrounds(self, module: str) -> None:
        """*module* has started: each attached panel whose background -- or
        box over its theme -- is its draws again."""
        log.info("resume_backgrounds: %s", module)
        for key in self.panel_keys():
            self.resume_background(key, module)
            self.resume_box(key, module)
            self.sync_element(key, module)

    def resume_background(self, key: str, module: str | None = None) -> None:
        """Panel *key*'s module background, again -- a theme's that waited
        for its module, else the panel's own choice -- unless it is already
        drawing, or that module is off.  *module* limits it to one module's."""
        s = self._app.settings.for_device(key)
        pending = s.pending_background
        prefix = pending.split("/", 1)[0] if pending else ""
        if pending and self._placed(key, self._app.catalog.background_owner(prefix)) is not None:
            log.info("resume_background: %s's theme background %s waits -- its "
                     "module draws the theme's element", key, pending)
            return
        if pending and (module is None or self._app.catalog.background_owner(prefix) == module):
            kind = self.background_kind(prefix)
            payload = self._app.themes.background_config(pending)
            if kind is not None and payload is not None:
                log.info("resume_background: %s plays the theme's %s", key, pending)
                self._app.settings.set_pending_background(key, None)
                kind.play(key, payload)
                return
        chosen = s.chosen_module
        if chosen is None or (module is not None and chosen != module):
            log.debug("resume_background: %s has no module background", key)
            return
        if self._app.media.live(key, PanelSource.MODULE) is not None:
            log.debug("resume_background: %s already draws", key)
            return
        if self._placed(key, chosen) is not None:
            log.info("resume_background: %s's %s background waits -- it draws "
                     "the theme's element", key, chosen)
            return
        kind = self.background_kind_of(chosen)
        if kind is None:
            # "off" and "not installed" are different problems with different
            # fixes, and saying the wrong one sent a reporter looking for a
            # switch that does not exist.  Not installed is also the louder
            # one: nothing else in a report would mention the module at all.
            if any(w.key == chosen for w in self._app.catalog.modules_wanted()):
                log.warning("resume_background: %s chose %s, which is NOT "
                            "INSTALLED -- its background waits; installing it "
                            "brings the panel back to it", key, chosen)
            else:
                log.info("resume_background: %s's %s is off -- kept for later",
                         key, chosen)
            return
        log.info("resume_background: %s resumes %s", key, chosen)
        kind.resume(key)

    def resume_box(self, key: str, module: str | None = None) -> None:
        """Panel *key*'s box over its theme, drawing again -- unless it has
        none, it already draws, or its module is off.  *module* limits it to
        one module's."""
        inset = self._app.settings.for_device(key).inset
        if inset is None or (module is not None and inset.module != module):
            log.debug("resume_box: %s has no box (for %s)", key, module)
            return
        if self._app.media.inset(key) is not None:
            log.debug("resume_box: %s's box already draws", key)
            return
        if self._placed(key, inset.module) is not None:
            log.info("resume_box: %s's box waits -- %s draws the theme's element",
                     key, inset.module)
            return
        if (live := self._app.media.live_kind(key)) is not None:
            log.info("resume_box: %s's box waits -- its %s covers the theme",
                     key, live.value)
            return
        kind = self.background_kind_of(inset.module)
        if kind is None:
            log.info("resume_box: %s's box waits for %s (off or not installed)",
                     key, inset.module)
            return
        log.info("resume_box: %s's box resumes %s", key, inset.module)
        kind.resume(key)
