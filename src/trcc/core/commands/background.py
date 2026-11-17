"""Background-slot Commands -- what fills it, its mode, and its switch."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from .. import toolchain
from ..errors import DeviceNotFoundError
from ..events import BackgroundChanged
from ..models import (
    MEDIA,
    STREAM_SCHEMES,
    STREAM_TICK_S,
    Capability,
    MediaKind,
    MediaPlayerBackground,
    PanelSource,
    PictureBackground,
)
from ..results import (
    BackgroundModeResult,
    BackgroundResult,
    MediaPlayerResult,
    OverlayBackgroundResult,
    Result,
)
from ._base import Command
from ._helpers import _invalidate_scene, _publish_background
from .cast import StopScreencast
from .video import PlayVideo, StopVideo, _theme_under_background

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SetMediaPlayer(Command[MediaPlayerResult]):
    """Set the device's media-player source — a URI (a resource on the computer)
    or a URL (a resource on the web / a stream).

    The media-player toggle's Command, sibling to :class:`SetBackground` /
    :class:`StartScreencast`, so every UI drives it the same way: dispatch,
    don't reach into settings.  Records the media player as the panel's
    choice (``MediaPlayerBackground``) so ``SaveTheme`` can bake it into a
    theme's ``media_player`` ref.  A LOCAL file starts playback through the same :class:`PlayVideo`
    pipeline; a web URL (http, https, rtsp) plays as a live stream on the
    screencast's chain (:meth:`_stream`).  Pass an empty ``uri`` to clear the
    source.

    The file plays through ``PlayVideo.play``, which chooses nothing: the media
    player is the choice, recorded once it plays.  Dispatching ``PlayVideo``
    recorded the FILE as a video choice, and every local media player read as
    a background video, to the save, the restore and every UI's switch.

    Clearing ends it the way the C#'s ``ClosePlayer`` does: the playback stops
    and a video theme's own video plays again -- the App decides, no UI
    reloads a theme.  Not a theme reload: a theme SAVED with a media player
    would resume it and turning it off would never stick.  Every change is
    announced (``BackgroundChanged``) so every UI follows.
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    uri: str

    def execute(self, app: App) -> MediaPlayerResult:
        log.info("SetMediaPlayer.execute: key=%s uri=%r", self.key, self.uri)
        uri = self.uri.strip()
        if not uri:
            return self._clear(app)
        try:
            app.connections.get(self.key)
        except DeviceNotFoundError as e:
            log.warning("SetMediaPlayer.execute: device %s not found: %s",
                        self.key, e)
            return MediaPlayerResult(ok=False, key=self.key, uri=uri,
                                     message=str(e))

        if "://" in uri:   # a web URL / stream
            return self._stream(app, uri)

        local = Path(uri)   # a resource on the computer
        if not local.is_file():
            log.warning("SetMediaPlayer.execute: source does not exist: %s", uri)
            return MediaPlayerResult(
                ok=False, key=self.key, uri=uri,
                message=f"media-player source does not exist: {uri}",
            )
        play = PlayVideo(key=self.key, path=local).play(app)
        if play.ok:
            app.settings.set_background(self.key, MediaPlayerBackground(uri))
            _publish_background(app, self.key)
        return MediaPlayerResult(
            ok=play.ok, key=self.key, uri=uri, playing=play.ok,
            message=(f"media-player playing {local.name}"
                     if play.ok else play.message),
        )

    def _stream(self, app: App, uri: str) -> MediaPlayerResult:
        """Play a web source live -- the screencast's chain, ffmpeg for eyes.

        Only ``STREAM_SCHEMES``: ``file:///…`` has a ``://`` too, and would
        read any local file past the API's path confinement.  Whatever played
        before is stopped FIRST -- the URL used to be recorded over it while
        it kept playing, and a restart then showed nothing.
        """
        from ...services.source_driver import SourceDriver

        scheme = uri.split("://", 1)[0].lower()
        problem = (
            f"only {', '.join(sorted(STREAM_SCHEMES))} sources can play, "
            f"not {scheme}://" if scheme not in STREAM_SCHEMES
            else "ffmpeg is not installed — it is what plays a web source"
            if not toolchain.present("ffmpeg")
            else "the panel has not reported its size yet"
            if (profile := app.devices[self.key].profile) is None
            else "")
        if problem:
            log.warning("SetMediaPlayer: %s refused %r: %s", self.key, uri,
                        problem)
            return MediaPlayerResult(ok=False, key=self.key, uri=uri,
                                     message=problem)
        assert profile is not None
        app.dispatch(StopVideo(key=self.key, keep_override=True))   # the stream is next
        app.settings.set_background(self.key, MediaPlayerBackground(uri))
        app.media.open_stream(self.key, uri, profile.resolution,
                              round(1 / STREAM_TICK_S))
        app.senders.add_task(SourceDriver(app, self.key, PanelSource.MEDIA, STREAM_TICK_S))
        _publish_background(app, self.key)
        log.info("SetMediaPlayer: %s streaming %s", self.key, uri)
        return MediaPlayerResult(ok=True, key=self.key, uri=uri, playing=True,
                                 message=f"media-player streaming {uri}")

    def _clear(self, app: App) -> MediaPlayerResult:
        """End the media player: stop it, and the theme's own video resumes."""
        if app.settings.for_device(self.key).chosen_media is None:
            log.info("SetMediaPlayer: %s has no media player — nothing to end",
                     self.key)
            return MediaPlayerResult(
                ok=True, key=self.key, uri="", playing=False,
                message=f"no media-player source on {self.key}",
            )
        log.info("SetMediaPlayer: ending %s's media player", self.key)
        app.dispatch(StopVideo(key=self.key))   # the choice ends; the theme's returns
        return MediaPlayerResult(
            ok=True, key=self.key, uri="", playing=False,
            message=f"media-player source cleared for {self.key}",
        )


@dataclass(frozen=True, slots=True)
class SetBackground(Command[BackgroundResult]):
    """Apply a file as the device's persistent background override.

    Sister Command to :class:`PlayVideo` — both record the panel's
    background choice (``DeviceSettings.background``), which
    ``DisplayService`` consults BEFORE the active theme's bundled background.  Use this
    one for STATIC IMAGES (``PlayVideo`` for animated bg) so each
    Command is single-purpose:

      * image  → store path, invalidate scene cache, publish
        ``BackgroundChanged`` so ``DeviceRenderObserver`` schedules
        one ``RenderAndSend`` to push the new bg onto the wire.
      * video  → forwarded to ``PlayVideo`` so the full playback
        pipeline (decode → ``VideoStarted`` → animation timer) is
        the same regardless of how the path entered the system.

    Stops any prior video first so the new image isn't immediately
    overwritten by the next animation tick.
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    path: Path

    def execute(self, app: App) -> BackgroundResult:
        log.info(
            "SetBackground.execute: key=%s path=%s", self.key, self.path,
        )
        if not self.path.exists():
            log.warning(
                "SetBackground.execute: path does not exist: %s", self.path,
            )
            return BackgroundResult(
                ok=False, key=self.key, path=str(self.path),
                message=f"background file does not exist: {self.path}",
            )
        if not self.path.is_file():
            log.warning(
                "SetBackground.execute: not a regular file: %s", self.path,
            )
            return BackgroundResult(
                ok=False, key=self.key, path=str(self.path),
                message=f"background path is not a regular file: {self.path}",
            )
        if why := _theme_under_background(app, self.key):
            return BackgroundResult(ok=False, key=self.key, path=str(self.path),
                                    message=why)

        ext = self.path.suffix.lower()
        kind = MEDIA.kind_of(self.path)
        if kind is MediaKind.ANIMATED:
            log.info(
                "SetBackground.execute: %s has video ext — delegating to "
                "PlayVideo", self.path.name,
            )
            play = app.dispatch(PlayVideo(key=self.key, path=self.path))   # records the choice
            return BackgroundResult(
                ok=play.ok, key=self.key, path=str(self.path), kind="video",
                message=play.message,
            )
        if kind is MediaKind.IMAGE:
            # Drop any prior video first -- its animation timer would tick
            # over the image.  Unload only (StopVideo publishes VideoStopped,
            # which stops the handler timer): the picture is chosen next.
            StopVideo(key=self.key, keep_override=True).execute(app)
            app.settings.set_background(self.key, PictureBackground(str(self.path)))
            _invalidate_scene(app, self.key)
            app.events.publish(
                BackgroundChanged(key=self.key, path=str(self.path)),
            )
            log.info(
                "SetBackground.execute: image bg %s applied (BackgroundChanged "
                "published)", self.path.name,
            )
            return BackgroundResult(
                ok=True, key=self.key, path=str(self.path), kind="image",
                message=f"background set to {self.path.name} for {self.key}",
            )
        log.warning(
            "SetBackground.execute: unsupported extension %r (image=%s, "
            "video=%s)",
            ext, sorted(MEDIA.exts(MediaKind.IMAGE)),
            sorted(MEDIA.exts(MediaKind.ANIMATED)),
        )
        return BackgroundResult(
            ok=False, key=self.key, path=str(self.path),
            message=(f"unsupported background extension {ext!r} — "
                     f"expected image {sorted(MEDIA.exts(MediaKind.IMAGE))} or "
                     f"video {sorted(MEDIA.exts(MediaKind.ANIMATED))}"),
        )


@dataclass(frozen=True, slots=True)
class SetBackgroundMode(Command[BackgroundModeResult]):
    """Pick what fills the LCD behind overlays.

    Modes: ``'theme'`` (theme background), ``'color'`` (solid fill),
    ``'transparent'`` (no background, used by screencast overlay).
    """
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    mode: str

    def execute(self, app: App) -> BackgroundModeResult:
        log.info("SetBackgroundMode: %s mode=%s", self.key, self.mode)
        try:
            app.settings.set_background_mode(self.key, self.mode)
        except ValueError as e:
            log.warning("SetBackgroundMode: %s refused mode %r — %s",
                        self.key, self.mode, e)
            return BackgroundModeResult(
                ok=False, key=self.key, mode=self.mode, message=str(e),
            )
        # Drop the scene cache so the next tick re-renders with the new bg,
        # and tell every UI -- this published nothing, so no other window
        # could show the change.
        _invalidate_scene(app, self.key)
        _publish_background(app, self.key)
        return BackgroundModeResult(
            ok=True, key=self.key, mode=self.mode,
            message=f"Background mode set to {self.mode}",
        )


@dataclass(frozen=True, slots=True)
class ShowBackground(Command[Result]):
    """The background switch, as the C#'s: on draws one, off draws none.

    One Command, so every UI's switch does the same: it was the gui's own
    code (``lcd_handler.on_background_toggle`` plus its window ending a
    cast), and hudgui would have been its second copy.  Off sets the mode to
    ``transparent``.  On ends a cast, closes the media player (the C#'s
    ``ClosePlayer``) and brings a switched-off background back.  A theme's or
    a user's background VIDEO is the background and keeps playing.
    """
    USES_DEVICE: ClassVar[bool] = True
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    shown: bool

    def execute(self, app: App) -> Result:
        s = app.settings.for_device(self.key)
        log.info("ShowBackground: %s shown=%s (source %s, mode %s, casting %s)",
                 self.key, self.shown, s.display_source.value, s.background_mode,
                 s.screencast_region is not None)
        if not self.shown:
            done = app.dispatch(SetBackgroundMode(key=self.key, mode="transparent"))
            return Result(ok=done.ok, message=done.message)
        if s.screencast_region is not None:
            app.dispatch(StopScreencast(key=self.key))
        if s.display_source is PanelSource.MEDIA:
            app.dispatch(SetMediaPlayer(key=self.key, uri=""))
        if s.background_mode == "transparent":
            app.dispatch(SetBackgroundMode(key=self.key, mode="theme"))
        return Result(ok=True, message=f"background on for {self.key}")


@dataclass(frozen=True, slots=True)
class SetOverlayBackground(Command[OverlayBackgroundResult]):
    """Set the solid color used when background_mode='color'."""
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    color: tuple[int, int, int]

    def execute(self, app: App) -> OverlayBackgroundResult:
        log.info("SetOverlayBackground: %s color=%s", self.key, self.color)
        try:
            app.settings.set_overlay_background(self.key, self.color)
        except ValueError as e:
            log.warning("SetOverlayBackground: %s refused color %s — %s",
                        self.key, self.color, e)
            return OverlayBackgroundResult(
                ok=False, key=self.key, color=self.color, message=str(e),
            )
        _invalidate_scene(app, self.key)
        _publish_background(app, self.key)
        r, g, b = self.color
        return OverlayBackgroundResult(
            ok=True, key=self.key, color=self.color,
            message=f"Overlay background set to #{r:02x}{g:02x}{b:02x}",
        )
