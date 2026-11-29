"""Frame Commands -- one-shot pushes, render ticks, previews and snapshots."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from ..errors import (
    DeviceNotConnectedError,
    DeviceNotFoundError,
    ThemeError,
    TransportError,
    TrccError,
)
from ..events import ErrorOccurred, FrameSent, VideoAdvanced
from ..logs import per_frame
from ..models import MEDIA, Capability, MediaKind, oriented_resolution
from ..results import (
    DeviceCanvasResult,
    LcdSnapshotResult,
    PreviewResult,
    PreviewSizeResult,
    RenderDcResult,
    RenderResult,
    SendResult,
)
from ._base import Command, Query
from ._helpers import (
    _lacks,
    _live_sensors,
    _module_title,
    _publish_if_disconnect,
    _rendered_surface,
    _require_connected_device,
    native_canvas,
    screencast_box,
)
from .video import StopVideo

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


def _take_over_panel(app: App, key: str) -> None:
    """Hand *key*'s panel to a one-shot push until the next theme load.

    A frame sent once lasted one sensor tick: the active theme re-rendered
    over it (#306), and so did video, a slideshow rotation and a ``/tick``
    poll.  So the theme is dropped and any video stopped — both IN MEMORY; the
    saved theme and background stay — and the key goes into ``App.held``,
    which every implicit producer checks.  ``LoadTheme`` and detach release it.

    Before the frame is BUILT: ``StopVideo`` wipes the scene cache the build
    parks its preview in.  Theme before video: ``StopVideo`` publishes
    ``VideoStopped``, which the render observer turns into a theme render — a
    wasted frame flashed ahead of the push.  Already held is a no-op, so a
    script streaming frames pays for the takeover once, not per frame.
    """
    if key in app.held:
        log.debug("_take_over_panel: %s already held", key)
        return
    paused = app.active_themes.pop(key, None)
    app.dispatch(StopVideo(key=key, keep_override=True))
    app.held.add(key)
    log.info("_take_over_panel: %s held (theme paused: %s)", key,
             paused.name if paused is not None else "none active")


@dataclass(frozen=True, slots=True)
class SendFrame(Command[SendResult]):
    """Push already-built frame bytes to the device.

    Bypasses the theme/render pipeline (Phase 5+) — useful for scripts
    and end-to-end smoke tests.

    Per-tick payload — logged at DEBUG so a default INFO run isn't
    drowned in frame chatter.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG
    key: str
    #: Out of the repr — ``App.dispatch`` logs ``dispatch %r`` and this
    #: is a whole wire frame.
    data: bytes = field(repr=False)

    def execute(self, app: App) -> SendResult:
        log.debug("execute: app=%s", app)
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return SendResult(ok=False, key=self.key, message=why)
        try:
            _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            return SendResult(ok=False, key=self.key, connected=False,
                              message=str(e))
        _take_over_panel(app, self.key)
        try:
            ok = app.senders.send(self.key, self.data)
        except TransportError as e:
            app.events.publish(ErrorOccurred(message=str(e), kind="transport",
                                             key=self.key))
            _publish_if_disconnect(app, self.key, e)
            return SendResult(ok=False, key=self.key, connected=True,
                              message=str(e))
        bytes_sent = len(self.data) if ok else 0
        if ok:
            app.events.publish(FrameSent(key=self.key, bytes_sent=bytes_sent))
        return SendResult(
            ok=ok, key=self.key, connected=True,
            message=f"Sent {bytes_sent} bytes" if ok else "Send returned False",
            bytes_sent=bytes_sent,
        )


@dataclass(frozen=True, slots=True)
class SendColor(Command[SendResult]):
    """Push a solid-color frame to a connected LCD device.

    Bypasses the theme/render pipeline — useful as a primary diagnostic
    (``trcc display color 0402:3922 ff0000`` turns the screen red)
    and as the smallest path that exercises every link in the wire chain:
    handshake-derived profile → DisplayService.build_solid_color_frame →
    Device.send.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    r: int
    g: int
    b: int

    def execute(self, app: App) -> SendResult:
        log.debug("execute: app=%s", app)
        for label, value in (("r", self.r), ("g", self.g), ("b", self.b)):
            if not 0 <= value <= 255:
                return SendResult(
                    ok=False, key=self.key, bytes_sent=0,
                    message=f"{label} out of range (0-255): {value}",
                )
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              message=why)

        try:
            device = _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=False, message=str(e))

        _take_over_panel(app, self.key)
        try:
            frame = app.display.build_solid_color_frame(
                info=device.info,
                color=(self.r, self.g, self.b),
                profile=device.profile,
            )
            ok = app.senders.send(self.key, frame)
        except TransportError as e:
            app.events.publish(ErrorOccurred(
                message=str(e), kind="transport", key=self.key,
            ))
            _publish_if_disconnect(app, self.key, e)
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=True, message=str(e))

        bytes_sent = len(frame) if ok else 0
        if ok:
            app.events.publish(FrameSent(
                key=self.key, bytes_sent=bytes_sent,
                surface=app.display.rendered_surface(self.key),
            ))
        return SendResult(
            ok=ok, key=self.key, bytes_sent=bytes_sent, connected=True,
            message=(f"Sent {bytes_sent} bytes "
                     f"(#{self.r:02x}{self.g:02x}{self.b:02x})"
                     if ok else "Send returned False"),
        )


@dataclass(frozen=True, slots=True)
class SleepDevice(Command[SendResult]):
    """Blank a connected panel so it goes dark on shutdown / quit (#143).

    The unified "turn the screen off" action every surface dispatches — the
    GUI/daemon shutdown hook (``App.close``), ``trcc display sleep`` (CLI),
    and the ``/sleep`` API route all send this one Command.  Mirrors the C#
    exit path (stop streaming + close the device) but adds an explicit dark
    frame first, so the panel visibly clears instead of holding its last
    image until the firmware idle-sleeps.

    Composes the existing wire paths rather than duplicating them: LCD →
    :class:`SendColor` (a solid-black frame via
    ``DisplayService.build_solid_color_frame``); LED → :class:`SetLedColors`
    with ``global_on=False`` (an all-off payload).  Best-effort by design —
    a device mid-unplug returns ``ok=False`` instead of raising, so it can
    never abort ``App.close`` mid-shutdown.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str

    def execute(self, app: App) -> SendResult:
        log.info("SleepDevice: key=%s", self.key)
        device = app.devices.get(self.key)
        if device is None or not device.is_connected:
            log.info("SleepDevice %s: not connected — nothing to blank",
                     self.key)
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=False,
                              message=f"{self.key} not connected")
        try:
            if device.is_led:
                from .led import SetLedColors
                result = app.dispatch(SetLedColors(
                    key=self.key, colors=[(0, 0, 0)], global_on=False,
                ))
                return SendResult(ok=result.ok, key=self.key, bytes_sent=0,
                                  message=result.message)
            return app.dispatch(SendColor(key=self.key, r=0, g=0, b=0))
        except RuntimeError as e:
            # An App with no Renderer: ``App.display`` raises rather than
            # returning, and blanking needs a rendered frame.  Legitimate
            # construction — the send-worker and IPC paths build an App for
            # work that never renders — so it is an ANSWER, not a failure.
            #
            # This class of raise is why ``App.close`` wraps its own dispatch
            # in ``except Exception``: the docstring above has promised
            # best-effort since #143 and the code did not keep it, so the one
            # caller that existed defended itself instead.  Keeping the promise
            # here is what lets ``DisconnectDevice`` blank without growing a
            # second copy of that guard.
            log.info("SleepDevice %s: cannot blank — %s", self.key, e)
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=True,
                              message=f"cannot blank {self.key}: {e}")


@dataclass(frozen=True, slots=True)
class SendImage(Command[SendResult]):
    """Push an image file to the LCD without staging it as a theme.

    Distinct from :class:`LoadImage` — that materialises a single-image
    theme directory under ``user_content_dir/single-image/`` and
    updates ``DeviceSettings.current_theme``.  ``SendImage`` is the
    no-persist variant: nothing written to disk, no settings mutation.
    Dispatched by CLI ``display send-image`` and API ``/send-image``.

    **The push takes the panel over until the next theme load**
    (:func:`_take_over_panel`, shared with ``SendColor`` / ``SendFrame``) —
    sending once lasted one sensor tick (#306).  A theme load, a restart or a
    reconnect gives the panel back; ``RestoreDeviceState`` does not.  Keepalive
    resends the pushed frame and :class:`BuildPreview` shows it.  A
    screencast is refused rather than stopped: stopping one clears its saved
    region.  (Only here: ``SleepDevice`` goes through ``SendColor``, and
    ``App.close`` must still blank a panel whose screencast region is saved.)

    Acceptable extensions: PNG / JPG / JPEG / BMP / WEBP.  Honors
    per-device brightness + orientation + device-side rotation via
    ``DisplayService.build_image_frame``.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    path: Path

    def execute(self, app: App) -> SendResult:
        log.info("SendImage: key=%s path=%s", self.key, self.path)
        if not self.path.is_file():
            return SendResult(
                ok=False, key=self.key, bytes_sent=0,
                message=f"Image file not found: {self.path}",
            )
        if MEDIA.kind_of(self.path) is not MediaKind.IMAGE:
            return SendResult(
                ok=False, key=self.key, bytes_sent=0,
                message=(
                    f"Unsupported image extension {self.path.suffix!r}; "
                    f"supported: {', '.join(sorted(MEDIA.exts(MediaKind.IMAGE)))}"
                ),
            )
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              message=why)
        try:
            device = _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=False, message=str(e))
        if app.settings.for_device(self.key).screencast_region is not None:
            log.warning("SendImage: %s is screencasting — push refused",
                        self.key)
            return SendResult(
                ok=False, key=self.key, bytes_sent=0, connected=True,
                message=f"A screencast owns {self.key} — stop it first",
            )

        _take_over_panel(app, self.key)

        try:
            frame = app.display.build_image_frame(
                info=device.info, path=self.path, profile=device.profile,
            )
            ok = app.senders.send(self.key, frame)
        except TransportError as e:
            app.events.publish(ErrorOccurred(
                message=str(e), kind="transport", key=self.key,
            ))
            _publish_if_disconnect(app, self.key, e)
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=True, message=str(e))
        except TrccError as e:
            return SendResult(ok=False, key=self.key, bytes_sent=0,
                              connected=True, message=str(e))

        bytes_sent = len(frame) if ok else 0
        if ok:
            app.events.publish(FrameSent(
                key=self.key, bytes_sent=bytes_sent,
                surface=app.display.rendered_surface(self.key),
            ))
        return SendResult(
            ok=ok, key=self.key, bytes_sent=bytes_sent, connected=True,
            message=(f"Sent {bytes_sent} bytes from {self.path.name}"
                     if ok else "Send returned False"),
        )


@dataclass(frozen=True, slots=True)
class RenderAndSend(Command[RenderResult]):
    """Render the device's active theme with live sensors, push to the wire.

    Called by tickers — GUI QTimer, CLI `display play` loop, API tick
    endpoint — every ~AppSettings.refresh_interval_s.  Uses the
    DisplayService scene cache so only the changed layer rebuilds per
    tick (sensors moved → redraw overlay; video cursor advanced →
    rebuild bg; otherwise pure cache hit + composite).

    Per-tick: logged at DEBUG so a default INFO run isn't drowned.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG
    key: str

    def execute(self, app: App) -> RenderResult:
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return RenderResult(ok=False, key=self.key, message=why)
        try:
            device = _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            return RenderResult(ok=False, key=self.key, connected=False,
                                message=str(e))

        theme = app.active_themes.get(self.key)
        if theme is None:
            # Held is not a failure: every render timer asks each tick, and
            # ok=False logged a WARNING per tick while a push held the panel.
            held = self.key in app.held
            return RenderResult(
                ok=held, key=self.key, connected=True,
                message=("held by a pushed frame" if held
                         else "No active theme — dispatch LoadTheme first"),
            )

        # Personalize raw readings here so the renderer receives the
        # same already-converted, already-filtered dict that periodic
        # SensorsUpdated subscribers see.  Single conversion site for
        # the entire metrics path — matches legacy's
        # ``PollingMetricsLoop._poll_metrics`` shape.
        sensors = _live_sensors(app)

        try:
            frame = app.display.build_frame(
                info=device.info, theme=theme, sensors=sensors,
                profile=device.profile,
            )
            frame_log.debug("RenderAndSend: %s theme=%r %d sensor(s) -> "
                            "%d byte frame", self.key, theme.name,
                            len(sensors), len(frame))
            # Per-tick hot path (metrics observer, video tick): fire-and-forget
            # so producers never block on USB.  A worker write failure surfaces
            # via the sender's on_failure → DeviceDisconnected (increment 9).
            ok = app.senders.send(self.key, frame, wait=False)
        except TransportError as e:
            app.events.publish(ErrorOccurred(
                message=str(e), kind="transport", key=self.key,
            ))
            _publish_if_disconnect(app, self.key, e)
            return RenderResult(
                ok=False, key=self.key, theme_name=theme.name,
                connected=True, message=str(e),
            )

        if ok:
            # Carry the just-rendered surface so the GUI preview shows THIS
            # frame instead of re-rendering the whole pipeline (legacy's
            # publish-the-frame, observe-it shape).
            app.events.publish(FrameSent(
                key=self.key, bytes_sent=len(frame),
                surface=app.display.rendered_surface(self.key),
            ))
        return RenderResult(
            ok=ok, key=self.key, connected=True,
            bytes_sent=len(frame), theme_name=theme.name,
            message=(f"Rendered + sent {len(frame)} bytes"
                     if ok else "Render built frame but send returned False"),
        )


@dataclass(frozen=True, slots=True)
class CurrentFrame(Query[PreviewResult]):
    """The frame the device is showing RIGHT NOW — without rendering one.

    :class:`BuildPreview` renders to answer: it reads the sensors, composites
    the theme and hands back a fresh frame.  This returns the surface the
    render pipeline last produced and cached — no sensor read, no composite.

    Two questions, so two Queries, for the reason :class:`VideoStatus` is not
    :class:`TickDisplay`: a UI that only wants to MIRROR the panel should not
    have to drive a render to do it.  Folding this into ``BuildPreview`` as a
    ``cached=`` flag was considered and rejected — ``TickDisplay``'s own
    docstring records why a flag that changes WHAT WORK HAPPENS is a second
    Command, while ``encode=`` (which only picks the carrier for one render)
    is not.

    ``ok=True`` with ``surface=None`` is a normal answer, not a failure:
    nothing has been rendered yet (pre-load), or the scene was invalidated.

    Polled by preview panels, so logged at DEBUG.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG
    key: str

    def execute(self, app: App) -> PreviewResult:
        surface = app.display.rendered_surface(self.key)
        if surface is None:
            frame_log.debug("CurrentFrame: %s has no cached frame", self.key)
            return PreviewResult(
                ok=True, key=self.key,
                message="No frame rendered yet",
            )
        width, height = app.renderer.surface_size(surface)
        frame_log.debug("CurrentFrame: %s → cached %dx%d surface",
                  self.key, width, height)
        return PreviewResult(
            ok=True, key=self.key, surface=surface,
            width=width, height=height,
            message=f"Cached frame {width}x{height}",
        )


@dataclass(frozen=True, slots=True)
class TickDisplay(Command[RenderResult]):
    """Advance a video playback one frame, then render + send (one tick).

    The *animation* tick, as distinct from :class:`RenderAndSend`, which is the
    *re-render* tick.  Keeping them as two Commands rather than one with an
    ``advance`` flag is deliberate: ``RenderAndSend`` has six call sites in two
    roles, and a flag makes passing the wrong value easy and its failure silent
    (``DeviceRenderObserver`` fires on every ``SensorsUpdated`` — were it to
    advance, a playing video would speed up whenever sensors moved).

    Exists because the advance used to live in the UIs: the GUI timer, the CLI
    ``display play`` loop and the REST tick route each reached
    ``app.media.playback(key)`` and advanced it by hand.  Three transcriptions
    of one behaviour, none of them daemon-safe — ``AppProxy`` exposes
    ``dispatch`` and nothing else, so ``app.media`` raises under
    ``TRCC_DAEMON=1`` (#249).  qtgui, having no such copy, never advanced at all
    and showed frame 0 forever.

    Deliberately does NOT dispatch ``RestoreDeviceState``: the REST route needs
    that per tick because a stateless poller may arrive with no theme loaded,
    but the GUI would then pay a restore 15-30 times a second.  Self-priming is
    the caller's concern; advancing is this Command's.

    Per-tick: logged at DEBUG so a default INFO run isn't drowned.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG
    key: str

    def execute(self, app: App) -> RenderResult:
        playback = app.media.playback(self.key)
        if playback is None or not playback.frames:
            # No video on this device — a plain re-render.  Video fields stay
            # None so a UI can tell "not a video" from "frame 0 of a video".
            frame_log.debug("TickDisplay %s: no playback — plain render", self.key)
            return app.dispatch(RenderAndSend(key=self.key))

        # ``Playback.advance`` self-guards on ``paused`` (returns the current
        # frame without moving the cursor), so pause needs no check here — and
        # the callers that used to hand-roll one lose it rather than move it.
        playback.advance()
        # Resolved values, not intent: the frame actually reached is what
        # reproduces "the video is stuck" / "it plays at the wrong speed"
        # from a reporter's log alone.  Per-tick, so DEBUG.
        frame_log.debug(
            "TickDisplay %s: advanced to frame %d/%d (interval=%dms, paused=%s)",
            self.key, playback.cursor, playback.frame_count,
            playback.interval_ms, playback.paused,
        )
        result = app.dispatch(RenderAndSend(key=self.key))
        app.events.publish(VideoAdvanced(
            key=self.key, cursor=playback.cursor,
            frame_count=playback.frame_count, fps=playback.fps,
        ))
        return replace(
            result,
            cursor=playback.cursor,
            frame_count=playback.frame_count,
            interval_ms=playback.interval_ms,
        )


@dataclass(frozen=True, slots=True)
class BuildPreview(Query[PreviewResult]):
    """Render the device's active theme and stop before the wire.

    The third member of the render family — :class:`RenderAndSend` renders and
    pushes, :class:`TickDisplay` advances then renders and pushes, this one
    renders and hands the frame back.

    Exists because all four UIs had transcribed the same four-step block:
    look up the device, look up its active theme, read the sensors, call
    ``display.build_preview_surface``.  Four copies, none daemon-safe
    (``AppProxy`` exposes ``dispatch`` and nothing else, #249) — and they had
    already drifted apart: three fed the renderer RAW readings while the wire
    path fed PERSONALIZED ones, so a user on °F saw the Celsius number under a
    °F glyph, and a user with HDD disabled saw disk metrics the panel omitted.
    Personalizing here is what makes the preview agree with the glass.

    ``encode`` selects what the caller gets back, because that is the only
    thing the four differed by:

      * ``""``    — surface only.  No encode cost; the Qt skins render it.
      * ``"png"`` — lossless bytes; overlay text + CJK glyphs stay legible.
      * ``"jpeg"``— lossy bytes for streaming, where a PNG per frame would
        burn the bandwidth.

    ``sample_cols`` additionally returns a row-major RGB grid, sized from the
    surface's own aspect ratio, for terminal previews.  The surface always
    comes back too when it exists — it is the thing that was built.

    Polled by preview panels, so logged at DEBUG.
    """
    key: str
    encode: Literal["", "png", "jpeg"] = ""
    sample_cols: int = 0

    def execute(self, app: App) -> PreviewResult:
        try:
            device = app.connections.get(self.key)
        except DeviceNotFoundError as e:
            return PreviewResult(ok=False, key=self.key, message=str(e))
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return PreviewResult(ok=False, key=self.key, message=why)

        theme = app.active_themes.get(self.key)
        theme_name = theme.name if theme is not None else ""
        # The frame the panel last got IS the preview, whatever made it: the
        # theme, a screen cast, a stream, a pushed image (#306).  Re-rendering
        # the theme instead showed the theme while a cast owned the glass.
        # Every change that alters the picture drops this frame
        # (``_invalidate_scene``), and then the theme is rendered below.
        if _rendered_surface(app, self.key) is not None:
            frame_log.debug("BuildPreview: %s previews the frame it was sent",
                            self.key)
            return self._finish(app, partial(_rendered_surface, app, self.key),
                                theme_name)
        if theme is None:
            frame_log.debug("BuildPreview: %s has no active theme", self.key)
            return PreviewResult(
                ok=True, key=self.key,
                message="No active theme — nothing to preview",
            )

        # Same personalization the wire path applies (RenderAndSend, and
        # SaveTheme when it snapshots the thumbnail): sources deliver °C and
        # every disk key, the user's prefs are applied once, here.
        sensors = _live_sensors(app)
        return self._finish(app, partial(
            app.display.build_preview_surface,
            info=device.info, theme=theme, sensors=sensors,
            profile=device.profile,
        ), theme.name)

    def _finish(self, app: App, build: Callable[[], Any],
                theme_name: str) -> PreviewResult:
        """Build the surface, then encode + sample it into the Result.

        One tail for both sources — the frame the panel was sent and the
        active theme's render — so they cannot answer in different shapes.
        An empty *theme_name* is a frame with no theme under it (a pushed
        image).
        """
        label = theme_name or "the pushed image"
        frame_log.debug("BuildPreview %s: finishing a preview of %s", self.key, label)
        try:
            surface = build()
            width, height = app.renderer.surface_size(surface)
            image, media_type = self._encode(app, surface)
            pixels = self._sample(app, surface, width, height)
        except Exception as e:
            # A preview that raises must not take the panel down with it —
            # every UI wrapped this call for that reason.  Covers the encode
            # and the sample too: a Renderer that implements neither (a bare
            # test double) is a failed Result, not a crashed panel.  Surfaced
            # through App.dispatch's WARNING, never swallowed.
            log.warning("BuildPreview %s: render raised — %s: %s",
                        self.key, type(e).__name__, e)
            return PreviewResult(
                ok=False, key=self.key, theme_name=theme_name,
                message=f"Preview render failed — {type(e).__name__}: {e}",
            )

        frame_log.debug(
            "BuildPreview %s: theme=%s %dx%d encode=%s bytes=%d grid=%s",
            self.key, label, width, height,
            self.encode or "none", len(image),
            f"{self.sample_cols}x{len(pixels)}" if pixels else "none",
        )
        return PreviewResult(
            ok=True, key=self.key, surface=surface,
            image=image, media_type=media_type,
            width=width, height=height, theme_name=theme_name,
            pixels=pixels,
            message=f"Preview {width}x{height} of {label}",
        )

    def _encode(self, app: App, surface: Any) -> tuple[bytes, str]:
        """Encode *surface* to the requested container, or nothing at all."""
        frame_log.debug("BuildPreview %s: encode=%s", self.key, self.encode or "none")
        if self.encode == "png":
            return app.display.encode_png(surface), "image/png"
        if self.encode == "jpeg":
            return app.display.encode_jpeg(surface), "image/jpeg"
        return b"", ""

    def _sample(
        self, app: App, surface: Any, width: int, height: int,
    ) -> list[list[tuple[int, int, int]]]:
        """Sample *surface* into a ``sample_cols``-wide row-major RGB grid.

        Rows follow the surface's real aspect ratio so a 1920x462 panel does
        not come back as a square, and are kept even because the half-block
        renderer at the other end packs two rows per terminal cell.
        """
        if self.sample_cols <= 0:
            return []
        rows = max(2, round(self.sample_cols * height / width) if width else 2)
        if rows % 2:
            rows += 1
        frame_log.debug("BuildPreview %s: sampling %dx%d grid from %dx%d surface",
                  self.key, self.sample_cols, rows, width, height)
        return app.renderer.get_pixels_rgb(surface, self.sample_cols, rows)


@dataclass(frozen=True, slots=True)
class RenderDcStandalone(Command[RenderDcResult]):
    """Render a DC config standalone — no active device, no theme load.

    Used by theme-developer previews (``trcc display overlay``) and
    API ``POST /display/render-dc`` to see what a ``config1.dc`` would
    look like against a solid-black background at an explicit
    resolution.  Writes the result as PNG to ``output_path`` so it's
    inspectable in any image viewer.  ``output_path`` is required —
    callers that want bytes-in-result subscribe to the future API
    streaming variant instead.

    Sensors come from the platform's enumerator so metric elements
    show live values; clock elements use the current wall clock.
    """
    dc_path: Path
    output_path: Path
    width: int = 320
    height: int = 320

    def execute(self, app: App) -> RenderDcResult:
        from ...services.overlay import OverlayService

        log.info(
            "RenderDcStandalone: dc=%s out=%s size=%dx%d",
            self.dc_path, self.output_path, self.width, self.height,
        )
        if self.width <= 0 or self.height <= 0:
            return RenderDcResult(
                ok=False, output_path=str(self.output_path),
                width=self.width, height=self.height,
                message=(f"invalid render size {self.width}x{self.height} "
                         "(both dimensions must be > 0)"),
            )
        try:
            # ``read_all()``, like every other render site — ``RenderAndSend``,
            # ``SendFrame``, ``LoadTheme``, ``MetricsLoop`` and the LED effects
            # all source frames from it, and this was the one that did not.
            # ``discover()`` coalesces a missing reading to ``0.0`` to fill
            # ``SensorReading.value``, so a metric with no value was DRAWN as 0
            # here while the live path omitted the key and ``_draw_metric``
            # skipped it with a warning.  Same theme, same host, two answers.
            readings = app.platform.sensors().read_all()
        except Exception:
            log.debug("RenderDcStandalone: sensor read failed", exc_info=True)
            readings = {}
        try:
            image, count, _parsed = OverlayService.render_dc_standalone(
                renderer=app.renderer,
                dc_path=self.dc_path,
                width=self.width, height=self.height,
                sensors=readings,
            )
        except ThemeError as e:
            return RenderDcResult(
                ok=False, output_path=str(self.output_path),
                width=self.width, height=self.height,
                message=f"DC parse failed: {e}",
            )
        png = app.renderer.encode_png(image)
        try:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            self.output_path.write_bytes(png)
        except OSError as e:
            return RenderDcResult(
                ok=False, output_path=str(self.output_path),
                width=self.width, height=self.height,
                element_count=count,
                message=f"Render OK but write failed: {e}",
            )
        return RenderDcResult(
            ok=True, output_path=str(self.output_path),
            width=self.width, height=self.height,
            element_count=count,
            message=(f"Rendered {count} element(s) to "
                     f"{self.output_path} ({self.width}x{self.height})"),
        )


@dataclass(frozen=True, slots=True)
class DeviceCanvas(Query[DeviceCanvasResult]):
    """The panel's NATIVE pixels — the size to AUTHOR an asset for.

    The sibling of :class:`PreviewSize`, and the distinction is the whole
    point: ``PreviewSize`` folds the user orientation and the composed theme
    canvas because it answers "how big do I DRAW the preview".  This answers
    "what size do I AUTHOR for", which the firmware mounts itself.  A trimmer
    that sized its preview from the drawing answer would letterbox differently
    from the ``.zt`` it ships — #291 through another door.

    The ladder — handshake profile, then scanned ``native_resolution``, then
    the product registry — was written twice before this Query existed, once
    in the Command layer for ``LoadVideo`` / ``ExportVideoClip`` and once
    inside a qtgui widget, and the two gated differently (attached vs
    connected).  ``native_canvas`` is now the one implementation and this is
    how a UI reaches it without importing core internals.
    """
    key: str

    def execute(self, app: App) -> DeviceCanvasResult:
        w, h, source = native_canvas(app, self.key)
        log.debug("DeviceCanvas: key=%s -> %dx%d via %s",
                  self.key, w, h, source)
        if not (w and h):
            # A registry row of 0x0 answered ok=True, and the qtgui browsers
            # authored themes and crops for a 0x0 panel.  Say WHY there is
            # no size: an unknown key, a device that draws no frames, or one
            # whose size only its handshake knows (0416:5302 covers several).
            why = (f"no canvas known for {self.key} — attach the device, or "
                   "use a key in the product registry"
                   if source == "unknown" else
                   _lacks(app, self.key, Capability.FRAME_RENDER)
                   or f"{self.key}'s size is known only after it answers a "
                   "handshake — connect it first")
            log.info("DeviceCanvas: %s has no canvas (%s) — %s",
                     self.key, source, why)
            return DeviceCanvasResult(ok=False, key=self.key, source=source,
                                      message=why)
        return DeviceCanvasResult(
            ok=True, key=self.key, width=w, height=h, source=source,
            message=f"{w}x{h} native for {self.key} (from {source})",
        )


@dataclass(frozen=True, slots=True)
class PreviewSize(Query[PreviewSizeResult]):
    """How big a UI should draw this device's preview (#136).

    Two rules, and which one applies is the whole question.  With a device AND
    a theme, defer to the composed canvas — it folds portrait composition and
    the user orientation exactly as the wire frame does, so the preview asset
    and label match the panel.  Otherwise swap the device's own canvas for the
    orientation.

    The gui computed this itself, handing a Presentation Model the
    ``DisplayService``, a ``ProductInfo``, a ``Theme`` and a ``DeviceProfile``
    — four reaches past the bus in one expression, and a UI holding domain
    objects that CLAUDE.md forbids outright.

    ``ok=False`` when there is no profile to size from.  The caller keeps its
    current preview; a 0x0 answer would collapse the bezel, which is worse
    than not answering.
    """
    key: str

    def execute(self, app: App) -> PreviewSizeResult:
        log.debug("PreviewSize: key=%s", self.key)
        device = app.devices.get(self.key)
        profile = device.profile if device is not None else None
        if device is None or profile is None:
            log.debug("PreviewSize: %s has no profile — size unknown", self.key)
            return PreviewSizeResult(
                ok=False, key=self.key,
                message=f"no canvas for {self.key} — keep the current preview",
            )

        orientation = app.settings.for_device(self.key).orientation
        theme = app.active_themes.get(self.key)
        if theme is not None:
            w, h = app.display.composed_canvas_size(
                device.info, theme, profile, orientation,
            )
            composed = True
        else:
            w, h = oriented_resolution(profile.resolution, orientation)
            composed = False
        log.debug("PreviewSize: %s orient=%d composed=%s → %dx%d",
                  self.key, orientation, composed, w, h)
        return PreviewSizeResult(
            ok=True, key=self.key, width=w, height=h, composed=composed,
            message=f"preview {w}x{h} for {self.key}",
        )


@dataclass(frozen=True, slots=True)
class LcdSnapshot(Query[LcdSnapshotResult]):
    """Per-device LCD state snapshot — what settings.for_device holds.

    Polled by UIs to refresh state — logged at DEBUG.
    """
    key: str

    def execute(self, app: App) -> LcdSnapshotResult:
        from ...services._clock import icu_date_pattern
        from ..geometry import oriented_canvas
        from ._helpers import device_overlay_layout

        log.debug("execute: app=%s", app)
        s = app.settings.for_device(self.key)
        device = app.devices.get(self.key)
        profile = device.profile if device is not None else None
        # The format is each clock element's own; report the first of each
        # kind, which is what a one-clock theme shows.
        clocks: dict[str, str] = {}
        for e in device_overlay_layout(app, self.key):
            if e.get("type") == "clock":
                clocks.setdefault(str(e.get("source")), str(e.get("format", "")))
        return LcdSnapshotResult(
            ok=True, key=self.key,
            orientation=s.orientation,
            brightness=s.brightness,
            current_theme=s.current_theme,
            overlay_enabled=s.overlay_enabled,
            mask_path=s.mask_path,
            mask_visible=s.mask_visible,
            mask_position=s.mask_position,
            fit_mode=s.fit_mode.value,
            split_mode=s.split_mode,
            time_format="12h" if "%I" in clocks.get("time", "") else "24h",
            date_format=icu_date_pattern(clocks.get("date", "")),
            screencast_region=s.screencast_region,
            display_source=s.display_source.value,
            module_title=_module_title(app, s.chosen_module),
            inset_module=s.inset.module if s.inset else "",
            inset_title=_module_title(app, s.inset.module if s.inset else None),
            inset_corner=s.inset.corner.value if s.inset else "",
            inset_size=s.inset.size.value if s.inset else "",
            inset_over_metrics=s.inset.over_metrics if s.inset else False,
            background_file=s.chosen_file,
            media_player_uri=s.chosen_media,
            screencast_rect=screencast_box(app, self.key),
            screencast_hide_border=s.screencast_hide_border,
            screencast_canvas=(None if profile is None
                               else oriented_canvas(profile, s.orientation)),
            temp_unit=s.temp_unit,
            slideshow_enabled=s.slideshow_enabled,
            slideshow_interval_s=s.slideshow_interval_s,
            slideshow_themes=tuple(s.slideshow_themes),
            background_mode=s.background_mode,
            overlay_background=s.overlay_background,
            game_enabled=s.game_enabled,
            game_threshold=s.game_threshold,
            message=f"LCD snapshot for {self.key}",
        )
