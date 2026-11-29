"""Panel-setting Commands -- orientation, brightness, fit, split, game mode, boot animation, recent colours."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from ..errors import DeviceNotConnectedError, DeviceNotFoundError, TransportError
from ..events import (
    BrightnessChanged,
    ErrorOccurred,
    FitModeChanged,
    FrameSent,
    GameModeEngaged,
    OrientationChanged,
    SplitModeChanged,
)
from ..logs import per_frame
from ..models import Capability, FitMode, parse_device_key
from ..protocol import DEFAULT_PROFILE
from ..registry import find_product
from ..results import (
    BootAnimationResult,
    BrightnessResult,
    FitModeResult,
    GameModeResult,
    GameModeTickResult,
    OrientationResult,
    RecentColorsResult,
    SplitModeResult,
    ThemeDirectoriesResult,
)
from ._base import Command, Query
from ._helpers import (
    _drive_game_mode,
    _game_row,
    _invalidate_scene,
    _live_sensors,
    _publish_game_mode,
    _require_connected_device,
    _theme_directories,
)
from .frames import RenderAndSend

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


@dataclass(frozen=True, slots=True)
class UploadBootAnimation(Command[BootAnimationResult]):
    """Upload a multi-frame compressed boot animation to a SCSI LCD's flash.

    The animation persists across power cycles — it plays from device
    flash on every boot until overwritten.  **SCSI-only**; HID / Bulk /
    LY / LED devices return ok=False with a clear message.

    Each frame is loaded via the renderer (any standard image format),
    resized to the device resolution if needed, and encoded to RGB565
    before zlib compression on the device side.  Supported geometries:
    240×240, 240×320, 320×240, 320×320.  Frame count 1–248.

    ``delays_ds[i]`` is the dwell time before frame ``i+1`` plays, in
    deciseconds (10ths of a second); firmware caps at 25 ds (2.5 s).
    Defaults to 10 ds (1 s) for any frame without an explicit delay.
    """
    USES_DEVICE: ClassVar[bool] = True
    key: str
    frame_paths: list[Path]
    delays_ds: list[int]

    def execute(self, app: App) -> BootAnimationResult:
        try:
            device = app.connections.get(self.key)
        except DeviceNotFoundError as e:
            return BootAnimationResult(
                ok=False, key=self.key, message=str(e),
                frames_total=len(self.frame_paths),
            )
        # Capability gate BEFORE the connection check: boot anim is
        # SCSI-only regardless of connection state, so a HID/LED device
        # gets the clear "not a SCSI LCD" message even when unconnected.
        if not device.can_boot_animate:
            return BootAnimationResult(
                ok=False, key=self.key, frames_total=len(self.frame_paths),
                message=f"{self.key} is not a SCSI LCD (boot animation is SCSI-only)",
            )
        if not device.is_connected:
            log.warning("UploadBootAnimation %s: device not connected — "
                        "dispatched before ConnectDevice", self.key)
            raise DeviceNotConnectedError(
                f"{self.key} not connected — dispatch ConnectDevice first"
            )
        if not self.frame_paths:
            return BootAnimationResult(
                ok=False, key=self.key, message="No frames provided",
            )

        # Resolution must come from the handshake-derived profile — boot
        # anim is gated on a fixed set of geometries the firmware accepts,
        # and a device's registry native_resolution can lie if firmware
        # reports a different FBL byte than the product entry expects.
        profile = device.profile
        resolution = (profile.resolution if profile
                      else device.info.native_resolution)
        byte_order = (profile or DEFAULT_PROFILE).byte_order

        encoded: list[bytes] = []
        for path in self.frame_paths:
            try:
                encoded.append(app.display.encode_boot_anim_frame(
                    path, resolution, byte_order))
            except (OSError, ValueError) as e:
                return BootAnimationResult(
                    ok=False, key=self.key,
                    frames_total=len(self.frame_paths),
                    message=f"Failed to load {path.name}: {e}",
                )

        try:
            # Hold the wire exclusively — a multi-frame boot-anim upload must
            # not interleave with the send worker's frame/keepalive writes.
            with app.senders.exclusive_wire(self.key):
                uploaded = device.send_boot_animation(
                    encoded, list(self.delays_ds),
                )
        except TransportError as e:
            app.events.publish(ErrorOccurred(
                message=str(e), kind="transport", key=self.key,
            ))
            return BootAnimationResult(
                ok=False, key=self.key, frames_total=len(encoded),
                message=str(e),
            )

        ok = uploaded == len(encoded)
        return BootAnimationResult(
            ok=ok, key=self.key,
            frames_uploaded=uploaded, frames_total=len(encoded),
            message=(f"Uploaded {uploaded} frames to {self.key} flash"
                     if ok else f"Partial upload: {uploaded}/{len(encoded)} frames"),
        )


@dataclass(frozen=True, slots=True)
class SetOrientation(Command[OrientationResult]):
    """Set per-device rotation (0 / 90 / 180 / 270).

    Validates against the product registry — device need not be
    connected yet (users often configure before plugging in).
    """
    REQUIRES: ClassVar[Capability | None] = Capability.ORIENTATION
    key: str
    degrees: int

    def execute(self, app: App) -> OrientationResult:
        log.debug("execute: app=%s", app)
        try:
            vid, pid, _ = parse_device_key(self.key)
        except ValueError:
            return OrientationResult(
                ok=False, key=self.key, degrees=self.degrees,
                message=f"Invalid device key: {self.key!r}",
            )
        info = find_product(vid, pid)
        if info is None:
            return OrientationResult(
                ok=False, key=self.key, degrees=self.degrees,
                message=f"Unknown device: {self.key}",
            )
        if self.degrees not in info.orientations:
            return OrientationResult(
                ok=False, key=self.key, degrees=self.degrees,
                message=f"Unsupported orientation for {self.key}: {self.degrees}",
            )
        app.settings.set_orientation(self.key, self.degrees)
        app.events.publish(OrientationChanged(key=self.key, degrees=self.degrees))
        return OrientationResult(
            ok=True, key=self.key, degrees=self.degrees,
            message=f"Orientation set to {self.degrees}°",
        )


@dataclass(frozen=True, slots=True)
class SetBrightness(Command[BrightnessResult]):
    """Set per-device display brightness (0–100).

    Brightness is a software dimmer applied by the Renderer during
    composite; the device protocol has no separate brightness command.
    Persisting alone is therefore not enough — for the user to see a
    brighter / dimmer screen we must invalidate the cached scene and
    push a re-rendered frame.  Legacy ``LCDDevice.set_brightness``
    does this in one step (``display_svc.set_brightness`` →
    ``_publish_frame``); we mirror that here by invalidating + dispatching
    ``RenderAndSend`` on the connected-with-active-theme path.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.BRIGHTNESS
    key: str
    percent: int

    def execute(self, app: App) -> BrightnessResult:
        log.debug("execute: app=%s", app)
        if not 0 <= self.percent <= 100:
            return BrightnessResult(
                ok=False, key=self.key, percent=self.percent,
                message=f"Brightness out of range (0–100): {self.percent}",
            )
        app.settings.set_brightness(self.key, self.percent)
        _invalidate_scene(app, self.key)
        app.events.publish(BrightnessChanged(key=self.key, percent=self.percent))
        # Re-render happens via the visual-event observer wired in
        # App.__init__ — every visual-affecting mutation publishes its
        # event and the observer dispatches one RenderAndSend.
        return BrightnessResult(
            ok=True, key=self.key, percent=self.percent,
            message=f"Brightness set to {self.percent}%",
        )


@dataclass(frozen=True, slots=True)
class SetFitMode(Command[FitModeResult]):
    """Set how the background image/video fits the device canvas.

    Accepts the FitMode value strings — ``"width"`` (letterbox top/
    bottom), ``"height"`` (pillarbox left/right), ``"stretch"`` (fill,
    distort).
    """
    REQUIRES: ClassVar[Capability | None] = Capability.BACKGROUND
    key: str
    mode: str

    def execute(self, app: App) -> FitModeResult:
        log.debug("execute: app=%s", app)
        try:
            parsed = FitMode(self.mode)
        except ValueError:
            valid = ", ".join(m.value for m in FitMode)
            return FitModeResult(
                ok=False, key=self.key, mode=self.mode,
                message=f"mode must be one of: {valid} — got {self.mode!r}",
            )
        app.settings.set_fit_mode(self.key, parsed)
        _invalidate_scene(app, self.key)
        app.events.publish(FitModeChanged(key=self.key, mode=parsed.value))
        return FitModeResult(
            ok=True, key=self.key, mode=parsed.value,
            message=f"fit mode set to {parsed.value}",
        )


@dataclass(frozen=True, slots=True)
class SetSplitMode(Command[SplitModeResult]):
    """Set the Dynamic Island style for widescreen panels.

    Value range: 0 (off), 1 (style A), 2 (style B, default), 3 (style C).
    Stored per-device regardless of whether the device is widescreen;
    rendering consults the device profile + resolution to decide whether
    to composite the overlay.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.FRAME_RENDER
    key: str
    mode: int

    def execute(self, app: App) -> SplitModeResult:
        log.debug("execute: app=%s", app)
        if self.mode not in (0, 1, 2, 3):
            return SplitModeResult(
                ok=False, key=self.key, mode=self.mode,
                message=(f"split mode must be 0 (off), 1, 2, or 3 — "
                         f"got {self.mode}"),
            )
        app.settings.set_split_mode(self.key, self.mode)
        _invalidate_scene(app, self.key)
        app.events.publish(SplitModeChanged(key=self.key, mode=self.mode))
        return SplitModeResult(
            ok=True, key=self.key, mode=self.mode,
            message=(f"split mode set to {self.mode} for {self.key}"
                     if self.mode else f"split mode disabled for {self.key}"),
        )


@dataclass(frozen=True, slots=True)
class SetGameMode(Command[GameModeResult]):
    """Switch game mode and/or set its CPU threshold -- the C#'s
    ``buttonGame`` / ``textBoxCPU`` (UCThemeLocal.cs:620-727).

    While on, CPU usage above the threshold for 11 seconds running hands the
    panel to a black, overlay-only frame until it falls back.  Kept per theme
    folder, as the C#'s ``Theme.dc`` keeps it.  ``None`` leaves that half as
    it is; the threshold is 0-99, the C#'s two-digit box.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.FRAME_RENDER
    key: str
    enabled: bool | None = None
    threshold: int | None = None

    def execute(self, app: App) -> GameModeResult:
        log.info("SetGameMode: key=%s enabled=%s threshold=%s",
                 self.key, self.enabled, self.threshold)
        refusal = (
            "give enabled, threshold or both"
            if self.enabled is None and self.threshold is None
            else f"threshold must be 0-99 -- got {self.threshold}"
            if self.threshold is not None and not 0 <= self.threshold <= 99
            else None)
        if refusal is not None:
            log.warning("SetGameMode %s: refused -- %s", self.key, refusal)
            s = app.settings.for_device(self.key)
            return GameModeResult(
                ok=False, key=self.key, enabled=s.game_enabled,
                threshold=s.game_threshold, message=refusal)
        app.settings.set_game_mode(
            self.key, enabled=self.enabled, threshold=self.threshold)
        _publish_game_mode(app, self.key)
        _drive_game_mode(app, self.key)
        s = app.settings.for_device(self.key)
        return GameModeResult(
            ok=True, key=self.key, enabled=s.game_enabled,
            threshold=s.game_threshold,
            message=(f"game mode {'on' if s.game_enabled else 'off'} for "
                     f"{self.key} (CPU > {s.game_threshold}%)"),
        )


@dataclass(frozen=True, slots=True)
class TickGameMode(Command[GameModeTickResult]):
    """One game-mode reading: read the row, step the hysteresis, act.

    The C#'s once-a-second check (FormCZTV.cs:2853-2913), turned by
    ``GameModeTask``.  The row's text is what the C# parses: it strips "%" and
    reads an integer, so a percentage or a bare number counts -- truncated, as
    the C# formats load values (UCSystemInfo.cs:871-873) -- and a temperature,
    clock, fan or power row reads 0 and never engages.

    Engaging and releasing draw nothing, as in the C#.  While engaged, every
    reading sends the game frame.  On release the panel's own picture is
    rendered back: a static theme has no producer that would redraw it.

    LOG_LEVEL is DEBUG: this fires every second.
    """
    LOG_LEVEL: ClassVar[int] = logging.DEBUG
    REQUIRES: ClassVar[Capability | None] = Capability.FRAME_RENDER
    key: str

    def execute(self, app: App) -> GameModeTickResult:
        from ...services.game_mode import GameModeGate, GameVerdict

        s = app.settings.for_device(self.key)
        gate = app.game_gates.setdefault(self.key, GameModeGate())
        reading = self._reading(app) if s.game_enabled else 0
        verdict = gate.step(s.game_enabled, reading, s.game_threshold)
        frame_log.debug("TickGameMode: %s read %d (> %d?) -> %s", self.key,
                        reading, s.game_threshold, verdict.value)
        ok, message = True, verdict.value
        match verdict:
            case GameVerdict.ENGAGE:
                app.events.publish(GameModeEngaged(key=self.key, engaged=True))
            case GameVerdict.RELEASE:
                app.events.publish(GameModeEngaged(key=self.key, engaged=False))
                # The game frame took the scene's preview; with the same
                # theme, readings and minute, a render back would be a full
                # cache hit that resends the theme and leaves the preview
                # black.  Drop the scene so it is composed again.
                _invalidate_scene(app, self.key)
                render = app.dispatch(RenderAndSend(key=self.key))
                log.info("TickGameMode: %s released -- panel rendered back "
                         "(ok=%s)", self.key, render.ok)
            case GameVerdict.HOLD:
                ok, message = self._send_game_frame(app)
        return GameModeTickResult(
            ok=ok, key=self.key, reading=reading, verdict=verdict.value,
            engaged=gate.engaged, message=message)

    def _reading(self, app: App) -> int:
        """The row as the C# parses its text: an integer, else 0."""
        row = _game_row(app)
        if row is None or not row.sensor_id:
            frame_log.debug("TickGameMode: %s has no bound row -- reads 0",
                            self.key)
            return 0
        if row.unit not in ("%", ""):
            frame_log.debug("TickGameMode: %s row %r is in %r, which the C# "
                            "cannot parse -- reads 0", self.key,
                            row.sensor_id, row.unit)
            return 0
        raw = app.metrics_loop.raw_readings
        value = (raw.get(row.sensor_id) if raw is not None
                 else app.platform.sensors().read_one(row.sensor_id))
        frame_log.debug("TickGameMode: %s %s = %s", self.key, row.sensor_id,
                        value)
        return 0 if value is None else int(value)

    def _send_game_frame(self, app: App) -> tuple[bool, str]:
        """Build the overlay-on-black frame and put it on the wire."""
        try:
            device = _require_connected_device(app, self.key, level=self.LOG_LEVEL)
        except (DeviceNotFoundError, DeviceNotConnectedError) as e:
            frame_log.debug("TickGameMode: %s -- %s", self.key, e)
            return False, str(e)
        try:
            sensors = _live_sensors(app)
        except Exception as e:
            log.warning("TickGameMode: sensor read failed for %s (%s) -- "
                        "the game frame goes out without metrics", self.key, e)
            sensors = {}
        data = app.display.build_game_frame(
            info=device.info, theme=app.active_themes.get(self.key),
            sensors=sensors, profile=device.profile)
        app.senders.send(self.key, data)
        app.events.publish(FrameSent(
            key=self.key, bytes_sent=len(data),
            surface=app.display.rendered_surface(self.key)))
        frame_log.debug("TickGameMode: %s game frame %d bytes",
                        self.key, len(data))
        return True, f"game frame {len(data)} bytes"


@dataclass(frozen=True, slots=True)
class RememberColor(Command[RecentColorsResult]):
    """Push a colour onto *key*'s recent-colour row and return the row.

    The C#'s ``UCXiTongXianShiBackupColorSave``: when the user moves to
    another element (or closes the editor) having changed the colour, that
    colour goes to the front and the oldest drops off.  ONE entry per edit,
    not per drag step -- which is why the UI says when an edit ended, and
    the App keeps the row so every UI sees the same one.
    """
    REQUIRES: ClassVar[Capability | None] = Capability.OVERLAY
    key: str
    color: tuple[int, int, int]

    def execute(self, app: App) -> RecentColorsResult:
        log.info("RememberColor: %s color=%s", self.key, self.color)
        try:
            app.settings.remember_color(self.key, self.color)
        except ValueError as e:
            log.warning("RememberColor: %s refused %s — %s", self.key,
                        self.color, e)
            return RecentColorsResult(ok=False, key=self.key, message=str(e))
        colors = tuple(app.settings.recent_colors(self.key))
        return RecentColorsResult(ok=True, key=self.key, colors=colors,
                                  message=f"Remembered {self.color}")


@dataclass(frozen=True, slots=True)
class RecentColors(Query[RecentColorsResult]):
    """*key*'s recent-colour row, newest first, padded with Silver."""
    key: str

    def execute(self, app: App) -> RecentColorsResult:
        colors = tuple(app.settings.recent_colors(self.key))
        log.debug("RecentColors: %s -> %s", self.key, colors[:2])
        return RecentColorsResult(ok=True, key=self.key, colors=colors,
                                  message=f"{len(colors)} recent colours")


@dataclass(frozen=True, slots=True)
class ResolveThemeDirectories(Query[ThemeDirectoriesResult]):
    """Which browser directories this device's theme/mask panels point at.

    Takes only a key and derives the geometry, rather than being handed it.
    The three inputs are all knowable here — the canvas is the device's profile
    resolution, and ``is_rotated`` / the post-rotation size follow from the
    persisted orientation via ``oriented_resolution``, the one place that swap
    lives.  The gui had been caching all three on its Presentation Model and
    passing them in, which is a copy of server state that can go stale; asking
    removes the copy.

    ``ok=False`` when the device is not attached or has not handshaken — the
    canvas is unknown then, and guessing one would point the browsers at a
    directory for a resolution this panel does not have.
    """
    key: str

    def execute(self, app: App) -> ThemeDirectoriesResult:
        log.debug("ResolveThemeDirectories: key=%s", self.key)
        dirs = _theme_directories(app, self.key)
        if dirs is None:
            log.warning(
                "ResolveThemeDirectories: %s has no profile — cannot resolve "
                "directories without a canvas size", self.key,
            )
            return ThemeDirectoriesResult(
                ok=False, key=self.key,
                message=f"no canvas for {self.key} — connect and handshake first",
            )

        return ThemeDirectoriesResult(
            ok=True, key=self.key,
            catalog_size=dirs.catalog_size,
            theme_dir=str(dirs.theme_dir),
            user_theme_dir=str(dirs.user_theme_dir),
            web_dir=str(dirs.web_dir),
            masks_dir=str(dirs.masks_dir),
            portrait_fallback=dirs.portrait_fallback,
            message=f"theme directories for {self.key}",
        )
