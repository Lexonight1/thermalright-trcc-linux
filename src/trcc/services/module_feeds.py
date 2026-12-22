"""What flows between a module and the App while it runs -- ``FeedServices``.

The events a module hears and tells; the panels' pictures it watches, which the
App reads only while one does; the sensor readings it reads and the metrics it
adds; the live colours it shows on the coolers (OpenRGB's, through the RGB
module, #160) -- which the LED engine asks every tick, so they are kept here.

It holds the App, as the frame drivers and loops do: a picture is read through
the renderer and display attached after the App is built (``set_renderer``),
and the readings are the metrics loop's latest sample.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from ..core.events import Event, FrameSent
from ..core.logs import per_frame, sink_for
from ..core.models import CoolerLights, ModuleMetric, PanelPicture, SensorReading
from ..core.ports import FeedServices

if TYPE_CHECKING:
    from ..app import App
    from ..core.ports import LedSource

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


class ModuleFeeds(FeedServices):
    """The App's answer to every module's events, frames, readings, metrics
    and lights ports -- and the coolers' live colours they feed."""

    def __init__(self, app: App) -> None:
        log.debug("ModuleFeeds.__init__")
        self._app = app
        # Live colours modules receive for a cooler (``LedSource``): shown over
        # its own mode while they arrive -- OpenRGB's, through the RGB module
        # (#160).
        self._led_sources: dict[str, LedSource] = {}
        # What modules watch the panels' pictures (``watch_frames``): the App
        # hears frames for them only while one does.
        self._picture_watchers: list[Callable[[PanelPicture], None]] = []
        self._watchers_lock = threading.Lock()
        self._metrics_published = False

    def publish(self, event: Any) -> None:
        """A module tells every UI something happened."""
        level = type(event).LOG_LEVEL
        sink = sink_for(level, log, frame_log)
        sink.log(level, "publish (module): %s", type(event).__name__)
        self._app.events.publish(event)

    def subscribe(self, event_type: Any, handler: Any) -> None:
        """A module hears an event the App publishes."""
        log.info("subscribe (module): %s", event_type.__name__)
        self._app.events.subscribe(event_type, handler)

    def unsubscribe(self, event_type: Any, handler: Any) -> None:
        """A module stops hearing an event."""
        log.info("unsubscribe (module): %s", event_type.__name__)
        self._app.events.unsubscribe(event_type, handler)

    def add_led_source(self, module: str, source: LedSource) -> None:
        """*module*'s live colours show on the coolers it has them for."""
        log.info("add_led_source: %s (%s)", module, type(source).__name__)
        self._led_sources[module] = source

    def remove_led_source(self, module: str) -> None:
        """*module* stopped: its source closes and its coolers show their
        own mode again."""
        source = self._led_sources.pop(module, None)
        log.info("remove_led_source: %s (%s)", module,
                 "closed" if source is not None else "none held")
        if source is not None:
            source.close()

    def led_coolers(self) -> tuple[CoolerLights, ...]:
        """The coolers connected now, each with the LED count it renders."""
        from .led_segment import rendered_led_count
        coolers = tuple(
            CoolerLights(key=key, name=handshake.model_name or key,
                         led_count=rendered_led_count(handshake.style))
            for key, device in list(self._app.devices.items())
            if device.is_connected
            and (handshake := device.led_handshake) is not None
            and handshake.style is not None)
        log.debug("led_coolers: %s", [(c.key, c.led_count) for c in coolers])
        return coolers

    def live_led_colors(self, key: str,
                        count: int) -> list[tuple[int, int, int]] | None:
        """Cooler *key*'s live colours from the first module that has them,
        or None -- and the cooler shows its own mode."""
        for module, source in list(self._led_sources.items()):
            if (colors := source.live(key, count)) is not None:
                frame_log.debug("live_led_colors: %s from %s", key, module)
                return colors
        frame_log.debug("live_led_colors: %s none", key)
        return None

    def watch_frames(self, handler: Callable[[PanelPicture], None]) -> None:
        """*handler* gets each panel's picture -- the App hears frames only
        while someone watches, so with none it does no work per frame."""
        with self._watchers_lock:
            first = not self._picture_watchers
            self._picture_watchers.append(handler)
        log.info("watch_frames: %d watcher(s)", len(self._picture_watchers))
        if first:
            self._app.events.subscribe(FrameSent, self._picture_sent)

    def unwatch_frames(self, handler: Callable[[PanelPicture], None]) -> None:
        with self._watchers_lock:
            if handler in self._picture_watchers:
                self._picture_watchers.remove(handler)
            last = not self._picture_watchers
        log.info("unwatch_frames: %d watcher(s) left", len(self._picture_watchers))
        if last:
            self._app.events.unsubscribe(FrameSent, self._picture_sent)

    def _picture_sent(self, event: Event) -> None:
        """A sent frame to every watcher, as the picture under the theme's
        text -- or, for a frame drawn on no theme (an image, a cast), as
        sent.  Pixels are read only by a watcher that asks."""
        renderer = self._app.renderer if self._app.has_renderer else None
        if not isinstance(event, FrameSent) or renderer is None:
            frame_log.debug("ModuleFeeds._picture_sent: nothing to read")
            return
        surface = self._app.display.background_surface(event.key)
        if surface is None:
            surface = event.surface
        if surface is None:
            frame_log.debug("ModuleFeeds._picture_sent: %s has no picture", event.key)
            return
        picture = PanelPicture(event.key, partial(renderer.raw_argb32, surface))
        with self._watchers_lock:
            watchers = tuple(self._picture_watchers)
        frame_log.debug("ModuleFeeds._picture_sent: %s to %d", event.key, len(watchers))
        for watcher in watchers:
            watcher(picture)

    def latest_readings(self) -> Mapping[str, float] | None:
        """The metrics loop's last raw sample (°C, %), read-only."""
        raw = self._app.metrics_loop.raw_readings
        frame_log.debug("ModuleFeeds.latest_readings: %s", raw is not None)
        return None if raw is None else MappingProxyType(raw)

    def publish_metric(self, module: str, metric: ModuleMetric,
                       value: float | None, unit: str) -> None:
        """*module*'s *metric* reads *value* now -- in the one enumerator
        every reader asks, so the render, the pickers and the report see it."""
        frame_log.debug("publish_metric: %s %s = %s %s", module, metric.name, value, unit)
        reading = SensorReading(sensor_id=metric.sensor_id(module),
                                category=f"module:{module}", value=value or 0.0,
                                unit=unit, label=metric.label,
                                explanation=metric.explanation)
        self._app.platform.sensors().add_reading(module, reading, value)
        self._metrics_published = True

    def reading_units(self) -> dict[str, str]:
        """The unit each module reading has now -- a panel text's ``{unit}``.
        Every frame asks: until a module publishes, the sensors are not, so a
        frame drawn without them never builds them."""
        units = self._app.platform.sensors().units() if self._metrics_published else {}
        frame_log.debug("reading_units: %s", units)
        return units

    def withdraw_metrics(self, module: str) -> None:
        """Every reading *module* added is gone -- it was switched off."""
        log.info("withdraw_metrics: %s", module)
        self._app.platform.sensors().withdraw_readings(module)
