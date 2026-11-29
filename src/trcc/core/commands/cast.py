"""Live-source Commands -- screencast, a module's source, the inset -- and how each ends."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, ClassVar

from ..errors import DeviceNotConnectedError, DeviceNotFoundError
from ..events import ErrorOccurred, FrameSent, ScreencastStarted, ScreencastStopped
from ..logs import per_frame
from ..models import (
    SCREENCAST_TICK_S,
    Capability,
    InsetChoice,
    InsetCorner,
    InsetSize,
    MediaPlayerBackground,
    PanelSource,
    RawFrame,
)
from ..ports import CaptureFailed, CaptureNotReady, FrameSource
from ..results import Result, ScreencastResult
from ._base import Command
from ._helpers import (
    _lacks,
    _live_sensors,
    _module_title,
    _publish_background,
    _require_connected_device,
    screencast_box,
    store_screencast_box,
)
from .video import StopVideo

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


@dataclass(frozen=True, slots=True)
class StartScreencast(Command[ScreencastResult]):
    """Begin a screen-capture session for a device, and drive it.

    Persists the region as the device's display source, stops any video
    playback so one source owns the wire, publishes :class:`ScreencastStarted`
    and registers the capture driver.  The driver is part of the Command, not
    a second one beside it: ``LoadTheme`` of a saved screencast theme and the
    session's restore dispatch only this, and while the driver was separate
    they answered "screencast started" and captured nothing -- in qtgui, the
    CLI, the API and the daemon.  The gui ran its own timer and was the one
    face that worked.

    Re-issuing replaces the driver (same scheduler key), which is how the
    audio flag changes mid-cast.  The cadence is the C#'s and is not a field:
    its cast form is driven at one fixed rate (``SCREENCAST_TICK_S``), and a
    rate only one UI could set was a per-UI asymmetry, removed 2026-10-01.

    Validates region geometry — refuses negative or one-sided sizes so a typo
    in CLI args is caught at dispatch time.  No region (0x0, the default)
    casts the device's stored one (``screencast_box``: the theme's, or the
    C#'s default); a given region is stored too, as the C# has one Jp*.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    audio: bool = False

    def execute(self, app: App) -> ScreencastResult:
        log.info(
            "StartScreencast.execute: key=%s region=(%d,%d %dx%d) audio=%s",
            self.key, self.x, self.y, self.w, self.h, self.audio,
        )
        try:
            device = app.connections.get(self.key)
        except DeviceNotFoundError as e:
            log.warning(
                "StartScreencast.execute: device %s not found: %s",
                self.key, e,
            )
            return ScreencastResult(ok=False, key=self.key, message=str(e))

        # A device that draws no frames has no panel to cast to.  Refused
        # HERE, before anything is written, because this Command PERSISTS the
        # region: it used to answer ok=True and leave ``screencast_region`` set
        # on an LED device, which is a wrong-state write rather than a wasted
        # call — and the capture driver reads exactly that field to decide
        # what to grab for.
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            log.warning("StartScreencast.execute: refused — %s", why)
            return ScreencastResult(ok=False, key=self.key, message=why)

        given = (self.x, self.y, self.w, self.h)
        box = given if (self.w, self.h) != (0, 0) else screencast_box(app, self.key)
        if box is None or box[2] <= 0 or box[3] <= 0:
            log.warning("StartScreencast.execute: invalid region %s for %s",
                        box, self.key)
            return ScreencastResult(
                ok=False, key=self.key,
                message=(f"invalid screencast region {box} "
                         "(both dimensions must be > 0)"),
            )
        x, y, w, h = box

        # A live video playback overlay would race the screencast tick on
        # the same wire — stop it first so the handler owns the surface
        # cleanly.  StopVideo is idempotent so it's safe even if no
        # playback was loaded.  ``keep_override``: the picked background
        # stays chosen under the cast, for the off to restore.
        app.dispatch(StopVideo(key=self.key, keep_override=True))

        # Persist the region as the active display source, so SaveTheme can
        # bake it into a theme's ``screencast`` ref and a reload can resume
        # it.  The cast goes ON TOP: the background choice stays under it
        # (the off restores it, his decision 2026-11-04); the region drops
        # only a theme background still waiting for its module.  This said
        # the cast cleared the override, as the old one-source rule did.
        app.settings.set_screencast_region(self.key, (x, y, w, h, self.audio))
        if box == given and device.profile is not None:
            # The C# has ONE Jp*: what was cast is what a save keeps.
            store_screencast_box(
                app, self.key, box,
                app.settings.for_device(self.key).screencast_hide_border)
        # The spectrum is drawn into the wire frame by every face now, so the
        # microphone belongs to the Command, not to whichever UI happened to
        # subscribe.  Written AFTER the region, because the rule reads the
        # persisted flags and this device's is one of them.
        _sync_audio(app)
        open_cast_source(app, self.key)

        app.events.publish(ScreencastStarted(
            key=self.key, x=x, y=y, w=w, h=h, audio=self.audio,
        ))
        from ...services.source_driver import SourceDriver

        app.senders.add_task(SourceDriver(app, self.key, PanelSource.SCREENCAST,
                                  SCREENCAST_TICK_S))
        return ScreencastResult(
            ok=True, key=self.key, active=True,
            x=x, y=y, w=w, h=h, audio=self.audio,
            message=f"screencast started on {self.key} ({w}x{h} @ {x},{y})",
        )


@dataclass(frozen=True, slots=True)
class SetScreencastRegion(Command[ScreencastResult]):
    """Set the device's screencast region -- and its hide-border flag.

    The C#'s X/Y/W/H fields (UCTouPingXianShi -> FormCZTV cases 65-68) and its
    border button (case 69): stored per device, written into a saved theme,
    and followed by a running cast without a restart.  ``x, y, w, h`` is the
    box on SCREEN; ``hide_border`` None leaves the flag as it is.  Values are
    0..9999 as the C#'s fields clamp them; a 0 size is stored, as there, and
    only refused when a cast starts.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    x: int
    y: int
    w: int
    h: int
    hide_border: bool | None = None

    def execute(self, app: App) -> ScreencastResult:
        log.info("SetScreencastRegion: key=%s (%d,%d %dx%d) hide_border=%s",
                 self.key, self.x, self.y, self.w, self.h, self.hide_border)
        box = (self.x, self.y, self.w, self.h)
        device = app.devices.get(self.key)
        problem = (
            f"region values must be 0..9999, got {box}"
            if not all(0 <= v <= 9999 for v in box)
            else f"no device {self.key}" if device is None
            else _lacks(app, self.key, Capability.FRAME_RENDER)
            or (f"{self.key} has not reported its panel size yet"
                if device.profile is None else ""))
        if problem:
            log.warning("SetScreencastRegion: %s", problem)
            return ScreencastResult(ok=False, key=self.key, message=problem)
        s = app.settings.for_device(self.key)
        hide = s.screencast_hide_border if self.hide_border is None else self.hide_border
        store_screencast_box(app, self.key, box, hide)
        return ScreencastResult(
            ok=True, key=self.key,
            active=app.settings.for_device(self.key).screencast_region is not None,
            x=self.x, y=self.y, w=self.w, h=self.h,
            message=(f"screencast region of {self.key} is "
                     f"{self.w}x{self.h} @ {self.x},{self.y}"),
        )


@dataclass(frozen=True, slots=True)
class SendScreencastFrame(Command[ScreencastResult]):
    """Encode one already-captured frame for the device and put it on the wire.

    The half of a live picture's tick that is not taking it.
    ``CaptureSourceFrame`` takes it and then delegates here, so encode-and-send exists once; a caller that
    produced its frame some OTHER way dispatches this directly.

    The gui is that caller.  Its capture tick paints an audio spectrum over the
    frame before sending, so it cannot use the grabbing sibling — and to encode
    it was reaching ``app.devices`` for the ``ProductInfo`` and ``app.display``
    for the service, both AttributeErrors under ``TRCC_DAEMON=1``.

    Takes a ``RawFrame`` — a plain dataclass of bytes and dimensions — rather
    than a renderer surface, because a surface is a toolkit object that cannot
    cross the daemon socket.  Converting to one is the caller's job and stays
    local to whichever toolkit it drew with.

    LOG_LEVEL is DEBUG: this fires at capture rate.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG

    key: str
    frame: RawFrame

    def execute(self, app: App) -> ScreencastResult:
        frame_log.debug("SendScreencastFrame.execute: key=%s %dx%d",
                        self.key, self.frame.width, self.frame.height)
        try:
            # Connected, not merely attached: a panel whose transport closed is
            # still attached, and every captured frame was built and sent into
            # it.  The failed Result is reported once by ``App.dispatch``.
            device = _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            frame_log.debug("SendScreencastFrame: %s — %s", self.key, e)
            return ScreencastResult(ok=False, key=self.key, message=str(e))
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return ScreencastResult(ok=False, key=self.key, message=why)

        # The capture is the BACKGROUND; the active theme's mask and metric
        # elements compose on top of it, which is what the C# does for every
        # background source it has (FormCZTV.cs:3550 -> bitmapBGK ->
        # GenerateImage).  Sensors are personalised here for the same reason
        # ``RenderAndSend`` personalises them: the renderer must receive the
        # already-converted, already-filtered dict that every other metrics
        # consumer sees, or a screencast would show °C while the theme shows °F.
        theme = app.active_themes.get(self.key)
        try:
            sensors = _live_sensors(app)
        except Exception as e:
            # A sensor fault costs the METRICS on one frame, never the frame.
            log.warning("SendScreencastFrame: sensor read failed for %s (%s) "
                        "— compositing this frame without metrics", self.key, e)
            sensors = {}
        try:
            # The spectrum is resolved HERE, the same way sensors are three
            # lines up: one live input per frame, handed to a compositor that
            # stays ignorant of where either came from.  ``get_spectrum`` is
            # lock-guarded and returns zeros when nothing is captured.
            spectrum = (
                tuple(app.audio.get_spectrum()) if app.audio.running else ()
            )
            data = app.display.build_screencast_frame(
                info=device.info, frame=self.frame,
                theme=theme, sensors=sensors, spectrum=spectrum,
                # The LIVE handshake profile, like every other ``build_*``
                # call site.  Omitting it sends ``_resolve_profile`` to the
                # registry-FBL fallback, which disagrees with the panel on
                # two of the nine devices the mock fleet can produce: an
                # 87ad:70db Phantom Spirit answers ``jpeg=True`` and the
                # fallback says False, so every frame went out as 460,800
                # bytes of RGB565 instead of 6,927 of JPEG (#271, reported
                # by @alan7383 as "460KB/frame"); an 0416:5302 answers
                # 320x240 rot=90 against the fallback's 240x320 rot=0, same
                # size and the wrong shape.
                profile=device.profile,
            )
        except Exception as e:
            # A screencast outlives device churn and desktop-session churn; a
            # failed frame costs one frame, never the session.
            log.warning("SendScreencastFrame: encode failed for %s: %s: %s",
                        self.key, type(e).__name__, e)
            return ScreencastResult(
                ok=False, key=self.key,
                message=f"screencast encode failed: {type(e).__name__}: {e}",
            )

        # Fire-and-forget, as RenderAndSend: the per-frame path must not block
        # on USB.  It waited -- four pipe round trips to TRCCService and four
        # SCSI writes inside every cast turn on Windows (2026-10-20) -- and a
        # failed write already surfaces through the sender's on_failure.
        if not app.senders.send(self.key, data, wait=False):
            frame_log.debug("SendScreencastFrame: %s -- no sender took the frame",
                            self.key)
            return ScreencastResult(ok=False, key=self.key,
                                    message=f"no sender for {self.key}")
        frame_log.debug("SendScreencastFrame: %s queued %d bytes",
                        self.key, len(data))
        # Same publish ``RenderAndSend`` makes, for the same reason: the UI
        # must show the frame that was SENT, not one it composed for itself.
        # The gui used to paint its preview from the raw grab, so the panel
        # showed the mask and the metrics and the preview showed neither.
        app.events.publish(FrameSent(
            key=self.key, bytes_sent=len(data),
            surface=app.display.rendered_surface(self.key),
        ))
        return ScreencastResult(
            ok=True, key=self.key,
            message=f"sent {self.frame.width}x{self.frame.height} to {self.key}",
        )


@dataclass(frozen=True, slots=True)
class CaptureSourceFrame(Command[ScreencastResult]):
    """One tick of a panel's live picture -- its screencast, its web stream
    or a module's visual -- onto the panel.  Dispatched by ``SourceDriver``,
    one per (panel, kind).

    Every kind takes the same steps, in this order:

    1. is the panel's saved choice still this kind?  If not, another source
       took the panel, and this one ENDS (:data:`_LIVE_KINDS` says how, so
       the UIs hear what they always have);
    2. is the panel held by a pushed picture?  Then nothing is sent;
    3. the newest picture: ``CaptureNotReady`` is nothing this tick,
       ``CaptureFailed`` a failed tick the source survives (counted by the
       driver), an ``OSError`` the source gone for good -- it ends, and every
       UI is told;
    4. ``SendScreencastFrame``.

    There were three of these, identical in shape, one per kind; their
    copies had already drifted (the cast alone had no ``held`` check).

    LOG_LEVEL is DEBUG: this fires ~16x a second.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG

    key: str
    kind: PanelSource

    def execute(self, app: App) -> ScreencastResult:
        from ...services.source_driver import NOTICES

        frame_log.debug("CaptureSourceFrame.execute: %s %s", self.key,
                        self.kind.value)
        try:
            # Checked here, not just in the driver: capturing for a panel that
            # is gone is wasted work every tick.
            app.connections.get(self.key)
        except DeviceNotFoundError as e:
            log.warning("CaptureSourceFrame: device %s not found: %s", self.key, e)
            return ScreencastResult(ok=False, key=self.key, message=str(e))
        live = _LIVE_KINDS[self.kind]
        source = app.media.live(self.key, self.kind)
        if not live.chosen(app, self.key, source):
            log.info("CaptureSourceFrame: %s's %s is no longer its source -- "
                     "ending it", self.key, self.kind.value)
            live.superseded(app, self.key)
            return ScreencastResult(ok=True, key=self.key,
                                    message=f"{self.kind.value} on {self.key} ended")
        if self.key in app.held:
            # A pushed picture holds the panel until the next theme load
            # (``_take_over_panel``); every implicit producer honours it.
            frame_log.debug("CaptureSourceFrame: %s held by a pushed image",
                            self.key)
            return ScreencastResult(ok=True, key=self.key, message="held")
        if source is None:
            # Only a cast is still chosen with nothing in the slot (the others
            # need their source to be chosen): a slot emptied under a running
            # cast.  Open it again rather than stall with nothing said.
            log.info("CaptureSourceFrame: %s has no live picture -- opening "
                     "its cast again", self.key)
            source = open_cast_source(app, self.key)
        try:
            frame = source.latest()
        except CaptureNotReady as e:
            # Consent being asked, a first frame not landed, a stream
            # buffering: the tick completed and there was nothing to send.
            # ``ok=True`` on purpose -- ``App.dispatch`` escalates every
            # ``ok=False`` to WARNING, and this fires every tick of a consent
            # window.
            frame_log.debug("CaptureSourceFrame: %s not ready: %s", self.key, e)
            return ScreencastResult(ok=True, key=self.key,
                                    message=f"no frame yet: {e}")
        except CaptureFailed as e:
            # This tick failed and the source lives on: reported, not raised,
            # and counted by the driver -- sustained, every UI hears it once.
            frame_log.debug("CaptureSourceFrame: %s: %s", self.key, e)
            return ScreencastResult(ok=False, key=self.key, message=str(e))
        except OSError as e:
            log.warning("CaptureSourceFrame: %s's %s is gone -- %s -- ending it",
                        self.key, self.kind.value, e)
            live.failed(app, self.key)
            app.events.publish(ErrorOccurred(message=str(e),
                                             kind=NOTICES[self.kind][1],
                                             key=self.key))
            return ScreencastResult(ok=False, key=self.key, message=str(e))
        return app.dispatch(SendScreencastFrame(key=self.key, frame=frame))


@dataclass(frozen=True, slots=True)
class _LiveKind:
    """What differs between the kinds of live picture -- everything else is
    one Command.  *chosen*: does the panel's saved choice still name it.
    *superseded*: end it, another source took the panel.  *failed*: end it,
    the source is gone for good."""
    chosen: Callable[[App, str, FrameSource | None], bool]
    superseded: Callable[[App, str], None]
    failed: Callable[[App, str], None]


def _cast_chosen(app: App, key: str, source: FrameSource | None) -> bool:
    """A cast is chosen while its region is saved -- its picture is reopened
    if the slot lost it."""
    region = app.settings.for_device(key).screencast_region
    frame_log.debug("_cast_chosen: %s -> %s", key, region is not None)
    return region is not None


def _stream_chosen(app: App, key: str, source: FrameSource | None) -> bool:
    """A stream is chosen while the saved media player names ITS url."""
    uri = app.settings.for_device(key).chosen_media
    chosen = source is not None and uri == source.name
    frame_log.debug("_stream_chosen: %s -> %s", key, chosen)
    return chosen


def _module_chosen(app: App, key: str, source: FrameSource | None) -> bool:
    """A module's picture is chosen while a module is saved as the source."""
    chosen = (source is not None
              and app.settings.for_device(key).chosen_module is not None)
    frame_log.debug("_module_chosen: %s -> %s", key, chosen)
    return chosen


def _stop_cast(app: App, key: str) -> bool:
    """The whole cast teardown -- driver, picture, mic, capture, the saved
    region -- and the ``ScreencastStopped`` the viewfinder and the cast
    buttons follow.  What the panel shows next is the caller's: the user's
    off gives it back to the theme; a source that took the panel is already
    there.  True when a cast was running."""
    from ...services.source_driver import task_key

    casting = (app.settings.for_device(key).screencast_region is not None
               or app.media.live(key, PanelSource.SCREENCAST) is not None)
    log.info("_stop_cast: %s casting=%s", key, casting)
    app.senders.remove_task(task_key(key, PanelSource.SCREENCAST))
    app.media.close_live(key, PanelSource.SCREENCAST)
    app.settings.set_screencast_region(key, None)
    release_unused_cast(app)
    app.events.publish(ScreencastStopped(key=key))
    return casting


def _end_cast(app: App, key: str) -> None:
    """Another source took the panel: the cast ends, nothing returns."""
    log.info("_end_cast: %s", key)
    _stop_cast(app, key)


def _cast_failed(app: App, key: str) -> None:
    """The capture is gone for good: the cast ends, the theme returns."""
    log.info("_cast_failed: %s", key)
    app.dispatch(StopScreencast(key=key))


def _end_quietly(kind: PanelSource, app: App, key: str) -> None:
    """Close the panel's *kind* of picture and its driver -- what took the
    panel has already told the UIs."""
    from ...services.source_driver import task_key

    log.info("_end_quietly: %s %s", key, kind.value)
    app.media.close_live(key, kind)
    app.senders.remove_task(task_key(key, kind))


def _stream_failed(app: App, key: str) -> None:
    """The stream died: it ends, and the media player is no longer chosen."""
    log.info("_stream_failed: %s", key)
    _end_quietly(PanelSource.MEDIA, app, key)
    app.settings.end_background(key, MediaPlayerBackground)
    _publish_background(app, key)


def _module_failed(app: App, key: str) -> None:
    """A module's picture died: the theme's own background returns."""
    log.info("_module_failed: %s", key)
    app.drawing.end_source(key)


_LIVE_KINDS: dict[PanelSource, _LiveKind] = {
    PanelSource.SCREENCAST: _LiveKind(_cast_chosen, _end_cast, _cast_failed),
    PanelSource.MEDIA: _LiveKind(_stream_chosen,
                                 partial(_end_quietly, PanelSource.MEDIA),
                                 _stream_failed),
    PanelSource.MODULE: _LiveKind(_module_chosen,
                                  partial(_end_quietly, PanelSource.MODULE),
                                  _module_failed),
}


@dataclass(frozen=True, slots=True)
class ClearModuleSource(Command[Result]):
    """Panel *key*'s background is no longer *module*'s: its source stops,
    the theme's own background returns, and the choice is forgotten -- so
    switching the module back on does not bring it back.  A theme background
    waiting for *module* stops waiting too.

    The App's, not the module's: it works while the module is off (the
    user's decision, 2026-10-21 -- turning something off never needs it on).
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    module: str

    def execute(self, app: App) -> Result:
        s = app.settings.for_device(self.key)
        pending = s.pending_background
        waiting = bool(pending) and app.catalog.background_owner(
            (pending or "").split("/", 1)[0]) == self.module
        chosen = s.chosen_module
        log.info("ClearModuleSource: %s %s (draws %s, waiting %s)", self.key,
                 self.module, chosen, waiting)
        title = _module_title(app, self.module)
        if chosen != self.module and not waiting:
            return Result(ok=True, message=f"{title} draws nothing on {self.key}")
        if waiting:
            app.settings.set_pending_background(self.key, None)
        if chosen == self.module:
            app.drawing.end_source(self.key)
        return Result(ok=True, message=f"{title} ended on {self.key}")


@dataclass(frozen=True, slots=True)
class SetInset(Command[Result]):
    """Put *module*'s picture in a box over panel *key*'s theme (#328): the
    theme stays -- its background, mask and metrics -- and the box sits in
    *corner* at *size* (``InsetCorner`` / ``InsetSize`` values), under the
    metrics, or over them with *over_metrics* (#335).  At ``full`` the box
    is the whole panel; an RGBA module frame lets the theme show through.

    The module draws what it would draw as the background, unchanged: the
    App answers its host calls for the box.  Already the panel's background,
    it MOVES into the box rather than running twice; a box already open is
    closed first, so the module draws again at the new size.  Works while
    the module is off: the box waits for it, as a background choice does.
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    module: str
    corner: str = InsetCorner.BOTTOM_RIGHT.value
    size: str = InsetSize.MEDIUM.value
    over_metrics: bool = False

    def execute(self, app: App) -> Result:
        log.info("SetInset: %s <- %s %s %s over_metrics=%s", self.key, self.module,
                 self.corner, self.size, self.over_metrics)
        try:
            choice = InsetChoice(self.module, InsetCorner(self.corner),
                                 InsetSize(self.size), self.over_metrics)
        except ValueError:
            return Result(ok=False, message=(
                f"a box goes in a corner ({', '.join(c.value for c in InsetCorner)}) "
                f"at a size ({', '.join(z.value for z in InsetSize)})"))
        if self.module not in app.modules:
            log.warning("SetInset: %s is not installed", self.module)
            return Result(ok=False, message=f"no module {self.module} is installed")
        if "background" not in app.modules.manifest(self.module).capabilities:
            log.warning("SetInset: %s draws no pictures", self.module)
            return Result(ok=False, message=(
                f"{_module_title(app, self.module)} draws no picture to put in a box"))
        s = app.settings.for_device(self.key)
        if s.chosen_module == self.module:
            log.info("SetInset: %s moves from %s's background into the box",
                     self.module, self.key)
            app.drawing.end_source(self.key)
        if s.inset is not None:
            app.drawing.end_source(self.key, keep_choice=True, module=s.inset.module)
        app.settings.set_inset(self.key, choice)
        app.drawing.resume_box(self.key)
        _publish_background(app, self.key)
        title = _module_title(app, self.module)
        if app.media.inset(self.key) is not None:
            where = ("over the whole panel" if choice.size is InsetSize.FULL
                     else f"in a {choice.size.value} box, {choice.corner.value}")
            layer = "over" if choice.over_metrics else "under"
            message = f"{title} {where}, {layer} the metrics"
        elif app.drawing.background_kind_of(self.module) is None:
            message = f"{title} is off -- it draws in the box when switched on"
        else:
            message = (f"{title} has nothing chosen to draw on {self.key} yet -- "
                       "choose it in its page, and it goes in the box")
        log.info("SetInset: %s", message)
        return Result(ok=True, message=message)


@dataclass(frozen=True, slots=True)
class ClearInset(Command[Result]):
    """Panel *key* has no box any more: the module's picture stops, and the
    choice is forgotten.  The theme under it was never touched."""
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str

    def execute(self, app: App) -> Result:
        inset = app.settings.for_device(self.key).inset
        log.info("ClearInset: %s (%s)", self.key, inset)
        if inset is None:
            return Result(ok=True, message=f"{self.key} has no box")
        if app.media.inset(self.key) is not None:
            app.drawing.end_source(self.key, module=inset.module)   # clears the choice
        else:
            app.settings.set_inset(self.key, None)
        _publish_background(app, self.key)
        return Result(ok=True, message=f"the box is gone from {self.key}")


def _casting_keys(app: App) -> list[str]:
    """Every device that still has a screencast session."""
    keys = [key for key in app.devices
            if app.settings.for_device(key).screencast_region is not None]
    log.debug("_casting_keys: %s", keys)
    return keys


def _any_audio_session(app: App) -> bool:
    """True while any device still has a screencast session wanting audio.

    ``screencast_region`` carries the audio flag as its fifth element, so the
    answer is already persisted per device — there is no second piece of state
    to keep in step with it.
    """
    for key in app.devices:
        region = app.settings.for_device(key).screencast_region
        if region is not None and region[4]:
            log.debug("_any_audio_session: %s still wants audio", key)
            return True
    log.debug("_any_audio_session: no device wants audio")
    return False


def open_cast_source(app: App, key: str) -> FrameSource:
    """Panel *key*'s cast as its live picture: its region of the ONE shared
    capture, read live so moving the region moves the cast
    (``SetScreencastRegion``) -- in the slot a stream or a module's picture
    would hold, which ends whichever was there."""
    from ...services.region_source import RegionSource

    log.info("open_cast_source: %s", key)
    source = RegionSource(app.platform.screen_capture(),
                          partial(_saved_region, app, key))
    app.media.open_live(key, PanelSource.SCREENCAST, source)
    return source


def _saved_region(app: App, key: str) -> tuple[int, int, int, int, bool] | None:
    """Panel *key*'s saved cast region, as it is now -- what its
    ``RegionSource`` grabs, every frame."""
    region = app.settings.for_device(key).screencast_region
    frame_log.debug("_saved_region: %s -> %s", key, region)
    return region


def release_unused_cast(app: App) -> None:
    """Release what no attached panel's cast still wants: the microphone, and
    -- once none is casting -- the ONE capture source every casting panel
    shares (stopping it for one ended the others' too; on Wayland, their portal
    session).  For ``StopScreencast``, and for ``App.detach`` once the panel
    has gone, whose saved cast stays for its return."""
    _sync_audio(app)
    if (still := _casting_keys(app)):
        log.info("release_unused_cast: capture kept — still casting on %s",
                 ", ".join(still))
    else:
        log.info("release_unused_cast: no panel casting — stopping the capture")
        app.platform.screen_capture().stop()


def _sync_audio(app: App) -> None:
    """Hold the microphone exactly while some session still wants it.

    Both screencast lifecycle Commands used to carry their own half of this
    and neither was the whole rule.  ``StartScreencast`` only ever STARTED
    (``if self.audio and not app.audio.running``), so re-issuing a live
    session with ``audio=False`` — which is how every face turns the bars off
    mid-cast (``trcc_app._on_screencast_audio_toggled``, qtgui's checkbox) —
    persisted the new flag and left the microphone open.  The spectrum gate is
    ``app.audio.running``, not that flag, so **the bars kept drawing after the
    user turned them off**.  DRIVEN against a real ``App``: ``start x1,
    stop x0`` across ``audio=True`` then ``audio=False``.

    Demand is the persisted truth, so this is asked AFTER the region is
    written and answers for every device at once — one microphone, many
    panels.  ``start()`` answers False when ``sounddevice`` is absent and that
    is not an error: the cast runs without bars.
    """
    wanted = _any_audio_session(app)
    running = app.audio.running
    log.info("_sync_audio: wanted=%s running=%s", wanted, running)
    if wanted and not running:
        log.info("_sync_audio: a session wants audio — starting capture")
        app.audio.start()
    elif running and not wanted:
        log.info("_sync_audio: no session wants audio — stopping capture")
        app.audio.stop()


@dataclass(frozen=True, slots=True)
class StopScreencast(Command[ScreencastResult]):
    """End the screen-capture session for a device.

    Idempotent — calling on a device that has no active session returns
    ``ok=True`` so scripts can use it as a defensive cleanup.  Publishes
    :class:`ScreencastStopped` for the UIs' buttons.

    Ends everything :class:`StartScreencast` began: the driver, the persisted
    region, the microphone, and the capture source's session -- a portal
    stream stays open, streaming a screen nobody is showing, until ``stop``.
    Only the gui used to release it, from its own capture timer.
    """
    key: str

    def execute(self, app: App) -> ScreencastResult:
        log.info("StopScreencast.execute: key=%s — ending the session, its "
                 "driver and its capture", self.key)
        if _stop_cast(app, self.key):
            # The user's off: the panel shows what it showed before the cast,
            # restored as a start restores it -- the saved theme, and the
            # background picked over it.  It was left blank (2026-11-04).
            from .theme import RestoreDeviceState
            app.dispatch(RestoreDeviceState(key=self.key))
        return ScreencastResult(
            ok=True, key=self.key, active=False,
            message=f"screencast stopped on {self.key}",
        )
