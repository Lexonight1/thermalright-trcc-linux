"""What a module may borrow from the App -- the ``ResourceServices`` port.

A module's saved settings and the user's preferences, the sound input, the GPU,
files and pictures, lighting hardware, the memory password and the network:
each a short call through to the platform, the settings, the renderer or the
fetcher.  None of it changes what a panel shows -- that is ``DrawingServices``.

It holds the App, as the frame drivers and loops do, because the renderer is
attached after the App is built (``App.set_renderer``) and is read at each
call, never kept.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from ..core.logs import per_frame
from ..core.models import (
    MODULE_FETCH_MAX_BYTES,
    MODULE_FETCH_TIMEOUT_S,
    Preferences,
    RawFrame,
    Wire,
)
from ..core.ports import ResourceServices

if TYPE_CHECKING:
    from ..app import App
    from ..core.ports import GlSurface, RamAccess, RgbHardware, SmBus, SoundInput, Transport

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)

_C = TypeVar("_C", bound=type)


class ModuleResources(ResourceServices):
    """The App's answer to every module's settings, sound, gpu, files,
    hardware, password and network ports."""

    def __init__(self, app: App) -> None:
        log.debug("ModuleResources.__init__")
        self._app = app

    def module_settings(self, module: str) -> dict[str, Any]:
        log.debug("module_settings: %s", module)
        return self._app.settings.module_settings(module)

    def save_module_settings(self, module: str, data: Mapping[str, Any]) -> None:
        log.debug("save_module_settings: %s", module)
        self._app.settings.set_module_settings(module, data)

    def panel_settings(self, module: str, key: str) -> dict[str, Any]:
        log.debug("panel_settings: %s %s", module, key)
        return self._app.settings.panel_module_settings(key, module)

    def save_panel_settings(self, module: str, key: str,
                            data: Mapping[str, Any]) -> None:
        log.debug("save_panel_settings: %s %s", module, key)
        self._app.settings.set_panel_module_settings(key, module, data)

    def preferences(self) -> Preferences:
        prefs = Preferences(temp_unit=self._app.settings.app.temp_unit,
                            language=self._app.settings.app.language)
        log.debug("preferences: %s", prefs)
        return prefs

    def sound_input(self) -> SoundInput:
        frame_log.debug("ModuleResources.sound_input")
        return self._app.platform.sound_input()

    def sound_problem(self) -> str:
        """Why this computer's sound cannot be heard -- "" when it can."""
        made = type(self._app.platform).SOUND_INPUT
        problem = (f"TRCC cannot hear this computer's sound on "
                   f"{self._app.platform.distro_name()} yet" if made is None
                   else made.problem())
        log.debug("sound_problem: %r", problem)
        return problem

    def worker_thread(self) -> AbstractContextManager[None]:
        log.debug("worker_thread")
        return self._app.platform.worker_thread_context()

    def gl_surface(self) -> type[GlSurface] | None:
        surface = type(self._app.platform).GL_SURFACE
        log.debug("gl_surface: %s", getattr(surface, "__name__", None))
        return surface

    def substitute(self, cls: _C) -> _C:
        frame_log.debug("ModuleResources.substitute")
        return self._app.platform.substitute(cls)

    def data_root(self) -> Path:
        frame_log.debug("ModuleResources.data_root")
        return self._app.platform.paths().data_dir()

    def encode_png(self, frame: RawFrame) -> bytes:
        log.debug("encode_png: %dx%d alpha=%s", frame.width, frame.height,
                  frame.has_alpha)
        return self._app.renderer.encode_png(self._app.renderer.from_raw(frame))

    def fit_png(self, png: bytes, size: tuple[int, int]) -> bytes:
        """*png* covering *size*: scaled to fill, centred, the overflow off."""
        r = self._app.renderer
        picture = r.decode_image(png)
        (pw, ph), (w, h) = r.surface_size(picture), size
        scale = max(w / pw, h / ph)
        cw, ch = max(1, round(pw * scale)), max(1, round(ph * scale))
        log.debug("fit_png: %dx%d -> cover %dx%d, %dx%d shown", pw, ph, cw, ch, w, h)
        covered = r.resize(picture, cw, ch) if (cw, ch) != (pw, ph) else picture
        return r.encode_png(r.composite(r.create_surface(w, h, (0, 0, 0)), covered,
                                        ((w - cw) // 2, (h - ch) // 2)))

    def smbuses(self) -> tuple[SmBus, ...]:
        log.debug("smbuses")
        return self._app.platform.smbuses()

    def hardware_ids(self) -> RgbHardware:
        log.debug("hardware_ids")
        return self._app.platform.rgb_hardware()

    def open_hid(self, vid: int, pid: int, report_id: int) -> Transport:
        log.info("open_hid: %04x:%04x report %#x", vid, pid, report_id)
        return self._app.platform.open_transport(Wire.HID, vid, pid, hid_reports=True,
                                                 report_id=report_id)

    def memory_access(self) -> RamAccess:
        log.debug("memory_access")
        return self._app.platform.ram_access()

    def fetch(self, url: str, allow: Callable[[str], bool]) -> bytes:
        """A module's ``host.network.fetch``: the App's fetcher, every hop
        asked of *allow*, at most ``MODULE_FETCH_MAX_BYTES``, and only to a
        public internet address -- never this computer or the local network."""
        log.info("ModuleResources.fetch: %s", url)
        return self._app.http.fetch(url, timeout_s=MODULE_FETCH_TIMEOUT_S,
                                    max_bytes=MODULE_FETCH_MAX_BYTES, allow=allow,
                                    public_only=True)
