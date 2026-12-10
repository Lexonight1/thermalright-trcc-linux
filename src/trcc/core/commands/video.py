"""Video Commands -- play, stop, pause, toggle, seek and status."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from ..errors import DeviceNotFoundError, ThemeError
from ..events import (
    BackgroundChanged,
    ErrorOccurred,
    VideoAdvanced,
    VideoPauseChanged,
    VideoStarted,
    VideoStopped,
)
from ..models import (
    MEDIA,
    Capability,
    MediaKind,
    MediaPlayerBackground,
    ModuleBackground,
    PictureBackground,
    ThemeBackground,
    VideoBackground,
    oriented_resolution,
)
from ..results import PauseVideoResult, SeekVideoResult, VideoResult, VideoStatusResult
from ._base import Command, Query
from ._helpers import _invalidate_scene, _lacks, _publish_background

if TYPE_CHECKING:
    from ...app import App
    from ...services.media import Playback
    from ..ports import Device

log = logging.getLogger(__name__)


def _theme_under_background(app: App, key: str) -> str:
    """A background is the background OF a theme: give *key* one if it has none.

    ``PlayVideo`` and ``SetBackground`` fill the one background slot the
    active theme composes (the media player and cloud videos arrive through
    ``PlayVideo``).  With no theme -- after a push (``display color`` drops it),
    or on a panel whose session never loaded one -- they reported success and
    the render refused every frame: "No active theme", 0 frames sent, and
    after a push not even a warning.  The C# has no theme-less state ("there
    is always a folder"), and a restart shows the saved theme under the saved
    background, so that is what the panel gets now too.  Loading the theme
    also ends a push's hold.

    Returns ``""`` once a theme is active, else why none could be shown.
    """
    if key in app.active_themes:
        log.debug("_theme_under_background: %s has a theme", key)
        return ""
    from .theme import _show_saved_theme  # theme.py imports this module
    log.info("_theme_under_background: %s has no theme — showing its saved "
             "one under the background", key)
    _show_saved_theme(app, key)
    if key in app.active_themes:
        return ""
    log.warning("_theme_under_background: %s — no theme is installed to show "
                "a background on", key)
    return (f"{key} has no theme to show a background on, and none is "
            "installed — install themes, or use load-video / load-image to "
            "show a file on its own")


def _report_decode_failure(app: App, key: str, message: str) -> None:
    """A video that stopped decoding partway, told where the user is looking --
    what it decoded keeps playing (#264).  Called on the decode's thread."""
    log.warning("PlayVideo: %s -- %s", key, message)
    app.events.publish(ErrorOccurred(message=message, kind="video", key=key))


@dataclass(frozen=True, slots=True)
class PlayVideo(Command[VideoResult]):
    """Decode a video into a per-device playback override.

    While a playback is loaded, ``DisplayService._resolve_background``
    pulls frames from it on every tick instead of the active theme's
    background — so a user can play an arbitrary video without first
    constructing a video-backed theme. Call ``StopVideo`` (or
    ``DisconnectDevice``, which clears the playback) to revert.

    The device must already be attached + connected; the playback's
    frame size is taken from ``device.profile.resolution`` (or
    ``info.native_resolution`` pre-handshake) so frames are pre-scaled
    for the wire.

    Dispatched, the video is the panel's background CHOICE
    (``VideoBackground``).  A theme playing its OWN video calls :meth:`play`,
    which chooses nothing: that video was stored as the user's pick, and a
    restart then replaced the module, media player or picture they had
    chosen (tests/test_background_choice.py).
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    path: Path
    fps: int = 15

    def execute(self, app: App) -> VideoResult:
        log.info("PlayVideo.execute: key=%s path=%s -- the user's choice",
                 self.key, self.path)
        played = self.play(app)
        if played.ok:
            app.settings.set_background(self.key, VideoBackground(str(self.path)))
        return played

    def play(self, app: App) -> VideoResult:
        """Show the video on the panel, choosing nothing."""
        log.info("PlayVideo.play: key=%s path=%s fps=%d",
                 self.key, self.path, self.fps)
        if why := self._unplayable():
            return self._failed(why)
        try:
            device = app.connections.get(self.key)
        except DeviceNotFoundError as e:
            log.warning("PlayVideo.execute: device %s not found: %s",
                        self.key, e)
            return self._failed(str(e))
        if why := _lacks(app, self.key, Capability.FRAME_RENDER):
            return self._failed(why)
        if why := _theme_under_background(app, self.key):
            return self._failed(why)

        canvas_size, decode_size = self._decode_size(app, device)
        try:
            playback = app.media.load_video(
                device_key=self.key, path=self.path, size=decode_size,
                fps=self.fps,
                # A user's video: no larger than the largest fit-mode draw on
                # this canvas -- a 4K clip for a 1600x720 panel froze the gui (#264).
                fit_within=canvas_size if decode_size is None else None,
                # It returns on the first frames; a decode that fails after
                # them keeps playing what it got and is reported here, once.
                on_error=partial(_report_decode_failure, app, self.key),
            )
        except ThemeError as e:
            log.warning(
                "PlayVideo.execute: load_video raised ThemeError: %s", e,
            )
            app.events.publish(ErrorOccurred(
                message=str(e), kind="video", key=self.key,
            ))
            return self._failed(str(e))

        # The choice is recorded by ``execute`` once this LOADS -- the
        # Command's, not its callers' (each UI once wrote it itself, and over
        # the daemon that crashed, #249).  A theme's own video records none.
        # Bust the scene cache so the next render picks up the override.
        _invalidate_scene(app, self.key)
        return self._announce(app, playback)

    def _failed(self, message: str) -> VideoResult:
        """The one shape of a video that does not play."""
        log.debug("PlayVideo %s: -> not played %r", self.key, message)
        return VideoResult(ok=False, key=self.key, path=str(self.path),
                           message=message)

    def _unplayable(self) -> str | None:
        """Why the file itself cannot play -- not a video, not there, not a
        regular file -- or None."""
        if MEDIA.kind_of(self.path) is not MediaKind.ANIMATED:
            allowed = sorted(MEDIA.exts(MediaKind.ANIMATED))
            log.warning(
                "PlayVideo.execute: unsupported extension %r (allowed=%s)",
                self.path.suffix, allowed,
            )
            return (f"unsupported video extension {self.path.suffix!r} "
                    f"(expected one of {allowed})")
        if not self.path.exists():
            log.warning("PlayVideo.execute: path does not exist: %s",
                        self.path)
            return f"video does not exist: {self.path}"
        if not self.path.is_file():
            log.warning("PlayVideo.execute: path is not a regular file: %s",
                        self.path)
            return f"video path is not a regular file: {self.path}"
        return None

    def _decode_size(
        self, app: App, device: Device,
    ) -> tuple[tuple[int, int], tuple[int, int] | None]:
        """The panel's canvas, and the size to decode at -- None for native.

        The canvas is ORIENTED: at 90/270 the render composes a portrait
        canvas (``DisplayService._compose_geometry``), so a portrait cloud
        video (web/480854) decodes to 480x854, not squished into the native
        landscape.

        The user's videos decode at NATIVE, so the fit mode (width / height /
        stretch) has something to scale; a file picked from anywhere outside
        the program's data is the user's too -- it played stretched (#291).
        Program and cloud assets are authored at the canvas and keep the
        canvas decode.  ``Paths.is_user_content`` is the ONE place that is
        answered -- the render asks it too, and the two must agree.  ``.zt``
        is excluded here only: it is canvas-sized by format and rejects a
        native decode."""
        if device.profile is not None:
            canvas_size = device.profile.resolution
        else:
            canvas_size = device.info.native_resolution
        orientation = app.settings.for_device(self.key).orientation
        canvas_size = oriented_resolution(canvas_size, orientation)
        is_user_asset = False
        if self.path.suffix.lower() != ".zt":
            try:
                is_user_asset = app.platform.paths().is_user_content(self.path)
            except (OSError, AttributeError):
                # Broken platform paths or a missing dir: decode at the
                # canvas rather than block playback over a probe failure.
                is_user_asset = False
        decode_size: tuple[int, int] | None = (
            None if is_user_asset else canvas_size
        )
        log.info(
            "PlayVideo.execute: target_size=%s (profile=%s, user_asset=%s)",
            "native" if decode_size is None else f"{decode_size[0]}x{decode_size[1]}",
            device.profile is not None, is_user_asset,
        )
        return canvas_size, decode_size

    def _announce(self, app: App, playback: Playback) -> VideoResult:
        """Tell the UIs what loaded.  One decoded frame is a still, not a
        video: it renders ONCE through ``BackgroundChanged`` and publishes no
        ``VideoStarted``, so no UI starts an animation timer for it -- the
        legacy frame-count check, on ffmpeg's own count.  Otherwise
        ``VideoStarted`` carries the cadence (``Playback.interval_ms`` owns
        the 1000/fps clamp, so TickDisplay reports the same one)."""
        if playback.frame_count <= 1:
            log.info(
                "PlayVideo.execute: %s is a STATIC single-frame background "
                "— rendering once, no animation timer", self.path.name,
            )
            app.events.publish(
                BackgroundChanged(key=self.key, path=str(self.path)),
            )
            return VideoResult(
                ok=True, key=self.key, path=str(self.path),
                frame_count=1,
                message=f"static background (1 frame): {self.path.name}",
            )
        fps = getattr(playback, "fps", 0) or 30
        interval_ms = playback.interval_ms
        log.info(
            "PlayVideo.execute: playback loaded — %d frames @ %d fps "
            "(interval=%dms, VideoStarted published)",
            playback.frame_count, fps, interval_ms,
        )
        app.events.publish(VideoStarted(
            key=self.key, path=str(self.path),
            frame_count=playback.frame_count,
            interval_ms=interval_ms,
        ))
        return VideoResult(
            ok=True, key=self.key, path=str(self.path),
            frame_count=playback.frame_count,
            message=(f"playing {self.path.name} on {self.key} "
                     f"({playback.frame_count} frame(s) @ {playback.fps} fps)"),
        )


@dataclass(frozen=True, slots=True)
class StopVideo(Command[VideoResult]):
    """The user's Stop: the background they chose ends -- a picture, a
    video, the media player or a module -- and the theme's own returns, its
    video playing again (``_theme_background_returns``), as the C#'s
    ``ClosePlayer`` does for its player.  Every UI's Stop is this one
    Command, so none has to send a second to bring the theme back.

    It only unloaded, and nothing came back: a Stop over a picked video on a
    video theme left the background BLACK, and a Stop over a module left it
    chosen with nothing drawing, so the snapshot said "module" (bugs #4 and
    #5, tests/test_background_choice.py).

    With nothing chosen -- the theme's own video playing -- Stop rewinds it to
    its first frame and holds it there, as the app's Stop always did (legacy
    ``MediaService.stop``: STOPPED, frame 0); Play resumes it.  It unloaded
    instead, and the background went black.

    ``keep_override=True`` only unloads and chooses nothing: a teardown (GUI
    close, disconnect -- clearing there wiped the user's choice on every
    exit, #271), a cast going on top, and a Command about to put something
    else on the panel (a module, a stream, a picture, a theme).

    Idempotent -- a Stop with nothing playing and nothing chosen is ok.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    keep_override: bool = False

    def execute(self, app: App) -> VideoResult:
        had_playback = app.media.playback(self.key) is not None
        s = app.settings.for_device(self.key)
        log.info("StopVideo: %s keep_override=%s choice=%s playback=%s",
                 self.key, self.keep_override, s.background, had_playback)
        if (not self.keep_override and isinstance(s.background, ThemeBackground)
                and had_playback):
            return self._hold_first_frame(app)
        app.media.unload(self.key)
        ended = False
        if not self.keep_override:
            ended = app.settings.end_background(
                self.key, PictureBackground, VideoBackground,
                MediaPlayerBackground, ModuleBackground)
        _invalidate_scene(app, self.key)
        if had_playback:
            app.events.publish(VideoStopped(key=self.key))
        if ended:
            log.info("StopVideo: %s -- the theme's own background returns",
                     self.key)
            _theme_background_returns(app, self.key)
        return VideoResult(
            ok=True, key=self.key,
            message=(f"video stopped for {self.key}"
                     if had_playback else f"no video playing for {self.key}"),
        )

    def _hold_first_frame(self, app: App) -> VideoResult:
        """The theme's own video stops: back to its first frame, held."""
        log.info("StopVideo: %s -- the theme's video holds its first frame",
                 self.key)
        playback = app.media.playback(self.key)
        assert playback is not None          # the caller saw one
        playback.seek(0)
        playback.pause(True)
        _invalidate_scene(app, self.key)
        app.events.publish(VideoPauseChanged(key=self.key, paused=True))
        _publish_background(app, self.key)
        return VideoResult(ok=True, key=self.key,
                           message=f"video stopped at its first frame for {self.key}")


def _theme_background_returns(app: App, key: str) -> None:
    """The media player or a module's picture ended: the theme's own
    background shows again -- its video plays, or its picture is drawn.  (A
    cast goes ON TOP of the chosen background, so its off is the startup
    restore, ``RestoreDeviceState``, instead.)"""
    log.info("_theme_background_returns: %s", key)
    _theme_video_plays(app, key)
    app.drawing.resume_box(key)                            # the box over it, if one waited
    app.drawing.sync_element(key)                          # and the theme's module element
    _publish_background(app, key)


def _theme_video_plays(app: App, key: str) -> None:
    """Panel *key*'s theme plays its own video again, choosing nothing -- a
    still theme has none to play.  Also where a module's background steps
    aside for its picture in the theme (#328): the theme shows around it."""
    theme = app.active_themes.get(key)
    video = app.themes.video_path(theme) if theme is not None else None
    log.info("_theme_video_plays: %s theme=%s video=%s", key,
             theme.name if theme is not None else None,
             video.name if video is not None else None)
    if video is not None:
        PlayVideo(key=key, path=video).play(app)   # the theme's own: no choice


@dataclass(frozen=True, slots=True)
class PauseVideo(Command[PauseVideoResult]):
    """Toggle the per-device video playback pause flag."""
    key: str
    paused: bool

    def execute(self, app: App) -> PauseVideoResult:
        log.debug("execute: app=%s", app)
        playback = app.media.playback(self.key)
        if playback is None:
            return PauseVideoResult(
                ok=False, key=self.key, paused=self.paused,
                message=f"No active video playback for {self.key}",
            )
        playback.pause(self.paused)
        state = "paused" if self.paused else "playing"
        log.info("PauseVideo: %s %s", self.key, state)
        app.events.publish(VideoPauseChanged(key=self.key, paused=self.paused))
        return PauseVideoResult(
            ok=True, key=self.key, paused=self.paused,
            message=f"Video {state}",
        )


@dataclass(frozen=True, slots=True)
class VideoStatus(Query[VideoStatusResult]):
    """Ask what a device's video playback is doing.  Read-only.

    The query half of the video surface: :class:`PlayVideo` /
    :class:`StopVideo` / :class:`PauseVideo` / :class:`SeekVideo` change
    it, this one reports it, and
    :class:`TickDisplay` advances it.  Without this, a UI wanting only to
    *know* had to reach for ``app.media.playback(key)`` — which raises under
    ``TRCC_DAEMON=1``, where the UI holds an ``AppProxy``.

    A device with no playback is ``ok=True, playing=False`` with the optional
    fields ``None`` — absence is a normal answer here, not a failure.
    """
    key: str

    def execute(self, app: App) -> VideoStatusResult:
        playback = app.media.playback(self.key)
        if playback is None:
            log.debug("VideoStatus: %s has no playback", self.key)
            return VideoStatusResult(
                ok=True, key=self.key, playing=False,
                message="no playback loaded",
            )
        log.debug("VideoStatus: %s frame %s/%s @ %s fps paused=%s",
                  self.key, playback.cursor, playback.frame_count,
                  playback.fps, playback.paused)
        return VideoStatusResult(
            ok=True, key=self.key,
            playing=True,
            paused=playback.paused,
            cursor=playback.cursor,
            frame_count=playback.frame_count,
            fps=playback.fps,
            message=(f"playing frame {playback.cursor}/{playback.frame_count} "
                     f"@ {playback.fps} fps"
                     f"{' (paused)' if playback.paused else ''}"),
        )


@dataclass(frozen=True, slots=True)
class ToggleVideo(Command[PauseVideoResult]):
    """Flip video playback between paused / playing — single-verb helper.

    Reads the current pause state and dispatches the inverse via
    :class:`PauseVideo`.  Useful for spacebar-style keybinds in the
    GUI / single-button CLI scripts where the caller doesn't know
    (or care) whether the video is currently paused.
    """
    key: str

    def execute(self, app: App) -> PauseVideoResult:
        log.debug("execute: app=%s", app)
        playback = app.media.playback(self.key)
        if playback is None:
            return PauseVideoResult(
                ok=False, key=self.key, paused=False,
                message=f"No active video playback for {self.key}",
            )
        new_state = not playback.paused
        return app.dispatch(PauseVideo(key=self.key, paused=new_state))


@dataclass(frozen=True, slots=True)
class SeekVideo(Command[SeekVideoResult]):
    """Jump the playback cursor to a specific frame."""
    key: str
    frame: int

    def execute(self, app: App) -> SeekVideoResult:
        log.info("SeekVideo: key=%s frame=%d", self.key, self.frame)
        playback = app.media.playback(self.key)
        if playback is None:
            return SeekVideoResult(
                ok=False, key=self.key, cursor=0, frame_count=0,
                message=f"No active video playback for {self.key}",
            )
        if self.frame < 0:
            return SeekVideoResult(
                ok=False, key=self.key,
                cursor=playback.cursor, frame_count=playback.frame_count,
                message=f"frame must be >= 0, got {self.frame}",
            )
        playback.seek(self.frame)
        _invalidate_scene(app, self.key)
        # Every UI's progress bar follows the jump -- while paused no tick
        # announces the new position, so the seek has to.
        app.events.publish(VideoAdvanced(
            key=self.key, cursor=playback.cursor,
            frame_count=playback.frame_count, fps=playback.fps,
        ))
        return SeekVideoResult(
            ok=True, key=self.key,
            cursor=playback.cursor, frame_count=playback.frame_count,
            message=f"Seeked to frame {playback.cursor}",
        )
