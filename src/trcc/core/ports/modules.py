"""Modules — features a user switches on or off; the App is their host."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn, TypeVar

from ..errors import UnsupportedOperationError
from ..models import (
    CoolerLights,
    ModuleManifest,
    ModuleMetric,
    PanelPicture,
    Preferences,
)

if TYPE_CHECKING:
    from ..events import Event
    from ..models import RawFrame
    from ..results import Result
    from .rgb import RamAccess, RgbHardware, SmBus
    from .transports import Transport

log = logging.getLogger(__name__)


# =========================================================================
# Modules — features a user switches on or off; the App is their host
# =========================================================================


_E = TypeVar("_E", bound="Event")


_C = TypeVar("_C", bound=type)


class FrameSource(ABC):
    """A panel's live picture -- its background, made by someone other than
    the App: a module's audio visual, a web stream.  The App takes the newest
    each tick, puts the theme's mask and metrics on top, and sends it.  A
    source keeps only its newest picture; ``latest`` raises
    ``CaptureNotReady`` for a passing gap and ``OSError`` once it has failed
    for good.  One per panel at a time (``MediaService.open_live``)."""

    #: What it shows, for the log.
    name: str = ""

    @abstractmethod
    def latest(self) -> RawFrame:
        """The newest picture; ``CaptureNotReady`` while starting, ``OSError``
        once it has failed for good."""

    @abstractmethod
    def close(self) -> None:
        """Stop drawing (idempotent)."""


class BackgroundKind(ABC):
    """A kind of panel background a module draws, as a theme names it: a
    background ref ``<prefix>/<id>`` whose folder holds its settings
    (``config.json``), not a picture.  The module registers one
    (``ModuleHost.add_background_kind``); themes load, save and restore it
    through here, never knowing what draws it."""

    #: The ref prefix -- also the folder its settings are kept in.
    prefix: str = ""

    @abstractmethod
    def play(self, key: str, payload: Mapping[str, Any]) -> Result:
        """A theme with this background was loaded on panel *key*: draw it
        with *payload*, the settings the theme saved."""

    @abstractmethod
    def resume(self, key: str) -> None:
        """Draw panel *key*'s own saved choice again -- on a reconnect, or
        when the module is switched back on."""

    @abstractmethod
    def snapshot(self, key: str) -> dict[str, Any] | None:
        """What a theme saved now from panel *key* keeps -- None when this
        kind is not what the panel shows."""

    def picture(self, payload: Mapping[str, Any],
                size: tuple[int, int]) -> bytes | None:
        """A still of this background drawn with *payload* at *size*, as PNG
        -- the theme's own picture (``00.png``), which an export carries and a
        TRCC without the module shows.  None: this kind draws no still."""
        log.debug("BackgroundKind.picture: %s has none (%s)", self.prefix, size)
        return None


class PanelsPort(ABC):
    """The ``panels`` capability: the LCD panels attached."""

    @abstractmethod
    def attached(self) -> tuple[str, ...]:
        """The LCD panels attached now."""

    @abstractmethod
    def size(self, key: str) -> tuple[int, int] | None:
        """Panel *key*'s size; None until it has reported one.
        ``DeviceNotFoundError`` when it is not attached."""


class BackgroundPort(ABC):
    """The ``background`` capability: drawing a panel's background."""

    @abstractmethod
    def show(self, key: str, source: FrameSource, fps: float) -> None:
        """Make *source* panel *key*'s background, *fps* pictures a second:
        whatever it showed stops, the choice is saved, every UI hears it."""

    @abstractmethod
    def end(self, key: str, keep_choice: bool = False) -> None:
        """Stop panel *key*'s source; the theme's own background returns.
        *keep_choice* keeps it saved as the panel's choice, to resume."""

    @abstractmethod
    def source(self, key: str) -> FrameSource | None:
        """The source drawing panel *key* now, if any."""

    @abstractmethod
    def draws(self, key: str) -> bool:
        """Whether panel *key*'s chosen background is this module's."""


class SettingsPort(ABC):
    """The ``settings`` capability: the module's own saved settings."""

    @abstractmethod
    def app(self) -> dict[str, Any]:
        """Its app-wide settings (a copy)."""

    @abstractmethod
    def save_app(self, data: Mapping[str, Any]) -> None:
        """Replace them; saved at once."""

    @abstractmethod
    def panel(self, key: str) -> dict[str, Any]:
        """Its settings for panel *key* (a copy)."""

    @abstractmethod
    def save_panel(self, key: str, data: Mapping[str, Any]) -> None:
        """Replace them; saved at once."""

    @abstractmethod
    def preferences(self) -> Preferences:
        """The user's temperature unit and language, now -- read, never
        written.  Hear ``TempUnitChanged`` / ``LanguageChanged`` to redraw."""


class ThemesPort(ABC):
    """The ``themes`` capability: backgrounds themes carry."""

    @abstractmethod
    def add_kind(self, kind: BackgroundKind) -> None:
        """Themes may now load, save and restore *kind*; taken back when the
        module is switched off."""


class SoundPort(ABC):
    """The ``sound`` capability: what the computer is playing."""

    @abstractmethod
    def input(self) -> SoundInput:
        """This computer's sound, as the OS hears it."""

    @abstractmethod
    def problem(self) -> str:
        """Why it cannot be heard -- "" when it can."""

    @abstractmethod
    def worker_thread(self) -> AbstractContextManager[None]:
        """What a thread of the module's enters before touching the OS
        (Windows' COM)."""


class GlSurface(ABC):
    """An OpenGL context with nowhere on screen to draw: current on the
    thread that made it, until :meth:`close`.  Each OS names its kind
    (``Platform.GL_SURFACE``: EGL, WGL, CGL); a module draws on it through
    ``host.gpu`` and never imports one.

    ``gl`` is OpenGL's calls on this context, bound the first time each is
    used: ``surface.gl.glClear(...)``.
    """

    gl: Any

    @classmethod
    @abstractmethod
    def open(cls) -> GlSurface:
        """A context of this kind, as the platform opens one for a visual;
        ``OSError`` saying why there is none."""

    @classmethod
    def with_buffer(cls, width: int, height: int) -> GlSurface:
        """A context with a *width* x *height* picture buffer of its own, on
        OpenGL 3.3 core -- what a library that draws into framebuffer 0
        needs (projectM).  Not every OS's kind has one."""
        log.debug("%s.with_buffer: %dx%d -- none", cls.__name__, width, height)
        raise UnsupportedOperationError(
            f"{cls.__name__} has no picture buffer of its own")

    @abstractmethod
    def describe(self) -> str:
        """Which OpenGL this is -- for the log and a refusal."""

    @abstractmethod
    def address(self, name: str) -> int:
        """Where OpenGL function *name* is; 0 when this OpenGL lacks it."""

    @abstractmethod
    def close(self) -> None:
        """Let go of the context (idempotent)."""


class GpuPort(ABC):
    """The ``gpu`` capability: the graphics card."""

    @abstractmethod
    def surface(self) -> type[GlSurface] | None:
        """The OS's kind of OpenGL context; None where none is named."""

    @abstractmethod
    def substitute(self, cls: _C) -> _C:
        """*cls* as this machine runs it: itself, or a stand-in platform's
        scripted twin -- so no test reaches a GPU it does not own."""


class FilesPort(ABC):
    """The ``files`` capability: TRCC's data folder, and pictures."""

    @abstractmethod
    def data_root(self) -> Path:
        """TRCC's data folder -- a module keeps its files in a folder there."""

    @abstractmethod
    def encode_png(self, frame: RawFrame) -> bytes:
        """*frame* as a PNG."""

    @abstractmethod
    def fit_png(self, png: bytes, size: tuple[int, int]) -> bytes:
        """The picture *png* covering *size*: scaled to fill it, centred,
        the overflow cut off -- never stretched, never letterboxed."""


class FramesPort(ABC):
    """The ``frames`` capability: the pictures the LCD panels are sent."""

    @abstractmethod
    def watch(self, handler: Callable[[PanelPicture], None]) -> None:
        """Hand *handler* each picture any LCD panel is sent, on the thread
        that sent it; ended when the module is switched off."""

    @abstractmethod
    def unwatch(self, handler: Callable[[PanelPicture], None]) -> None:
        """Stop handing *handler* pictures."""


class ReadingsPort(ABC):
    """The ``readings`` capability: the computer's sensor readings."""

    @abstractmethod
    def latest(self) -> Mapping[str, float] | None:
        """The last sweep's readings, in °C and %, by sensor key
        (``cpu:temp``, ``gpu:primary:usage``); None before the first."""


class MetricsPort(ABC):
    """The ``metrics`` capability: readings the module adds, each declared in
    its ``module.json`` (``ModuleMetric``).  A theme shows one like any
    sensor's, by its id: ``<module>:<name>``, or ``<module>:<name>:temp`` for
    a °C one -- which then shows in °F for a user who chose it."""

    @abstractmethod
    def publish(self, name: str, value: float | None, unit: str = "") -> None:
        """Metric *name* reads *value* now; None: it has no value now.  *unit*
        is what this value is in, when the module lets its user choose; ""
        for the one the manifest declares.  A name the manifest does not
        declare is refused (``ValueError``), and so is another unit for one
        declared "°C", which TRCC converts itself."""


class HardwarePort(ABC):
    """The ``hardware`` capability: lighting chips TRCC does not drive as a
    panel -- each reached through the OS, so a stand-in platform's scripted
    twin is all a test or a mock run touches."""

    @abstractmethod
    def smbuses(self) -> tuple[SmBus, ...]:
        """The memory's SMBus adapters this user may open."""

    @abstractmethod
    def ids(self) -> RgbHardware:
        """What the OS already knows: the motherboard, and its USB HID
        interfaces -- nothing is opened to answer."""

    @abstractmethod
    def open_hid(self, vid: int, pid: int, report_id: int) -> Transport:
        """An unopened HID transport to *vid*:*pid* writing report
        *report_id*.  Never one of TRCC's own panels (``ALL_DEVICES``): the
        App drives those, so asking for one raises ``ModuleUnavailable``."""

    @abstractmethod
    def substitute(self, cls: _C) -> _C:
        """*cls* as this machine runs it: itself, or a stand-in platform's
        scripted twin (an OpenRGB client)."""


class NetworkPort(ABC):
    """The ``network`` capability: fetching from the internet sites the
    module's manifest names (``network_hosts``) -- https, the default port,
    every redirect held to the same rule, at most
    ``MODULE_FETCH_MAX_BYTES``."""

    @abstractmethod
    def fetch(self, url: str) -> bytes:
        """*url*'s body.  A site the manifest does not name is refused
        (``ModuleUnavailable``) before anything is sent; a failed fetch, or a
        redirect off the named sites, raises ``HttpFetchError``."""


class LightsPort(ABC):
    """The ``lights`` capability: colours on a cooler's LEDs."""

    @abstractmethod
    def add_source(self, source: LedSource) -> None:
        """Show *source*'s live colours on each cooler it has them for, over
        the cooler's own mode; taken back when the module stops."""

    @abstractmethod
    def coolers(self) -> tuple[CoolerLights, ...]:
        """The coolers connected now, each with the LED count it renders."""


class PasswordPort(ABC):
    """The ``password`` capability: system access the user grants once."""

    @abstractmethod
    def memory_access(self) -> RamAccess:
        """Access to the memory's lighting chips: whether it is granted, and
        granting or taking it back -- each asking for the password."""


class ModuleHost(ABC):
    """What a module may do to the App -- and nothing more.

    A module gets this, never the App: it cannot reach devices, settings or
    anything private.  Beside the events, each capability is a small port --
    ``host.background.show(...)`` -- named in ``MODULE_CAPABILITIES``; a
    module may reach only those its manifest declares.  Every port defaults
    to "not offered", so a test passes a fake host that offers just what it
    needs.  The App's side is :class:`ModuleServices`, reached through a scope
    that knows which module asks (``services/modules.py``).
    """

    def _port(self, capability: str) -> Any:
        """The port for *capability* -- "not offered" here.  Every port
        property asks this one method, so a host that offers ports overrides
        it alone (``ModuleScope``) rather than each property."""
        log.debug("%s._port: %s", type(self).__name__, capability)
        self._not_offered(capability)

    def _not_offered(self, what: str) -> NoReturn:
        log.debug("%s: %s is not offered", type(self).__name__, what)
        raise UnsupportedOperationError(f"this host does not offer {what}")

    @abstractmethod
    def publish(self, event: Event) -> None:
        """Tell every UI something happened."""

    @abstractmethod
    def subscribe(self, event_type: type[_E], handler: Callable[[_E], None]) -> None:
        """Hear every *event_type* the App publishes -- the ``events``
        capability.  A module's subscriptions end when it is switched off."""

    @abstractmethod
    def unsubscribe(self, event_type: type[_E], handler: Callable[[_E], None]) -> None:
        """Stop hearing *event_type* with *handler*."""

    @property
    def panels(self) -> PanelsPort:
        log.debug("ModuleHost.panels")
        return self._port("panels")

    @property
    def background(self) -> BackgroundPort:
        log.debug("ModuleHost.background")
        return self._port("background")

    @property
    def settings(self) -> SettingsPort:
        log.debug("ModuleHost.settings")
        return self._port("settings")

    @property
    def themes(self) -> ThemesPort:
        log.debug("ModuleHost.themes")
        return self._port("themes")

    @property
    def sound(self) -> SoundPort:
        log.debug("ModuleHost.sound")
        return self._port("sound")

    @property
    def gpu(self) -> GpuPort:
        log.debug("ModuleHost.gpu")
        return self._port("gpu")

    @property
    def files(self) -> FilesPort:
        log.debug("ModuleHost.files")
        return self._port("files")

    @property
    def frames(self) -> FramesPort:
        log.debug("ModuleHost.frames")
        return self._port("frames")

    @property
    def readings(self) -> ReadingsPort:
        log.debug("ModuleHost.readings")
        return self._port("readings")

    @property
    def metrics(self) -> MetricsPort:
        log.debug("ModuleHost.metrics")
        return self._port("metrics")

    @property
    def hardware(self) -> HardwarePort:
        log.debug("ModuleHost.hardware")
        return self._port("hardware")

    @property
    def password(self) -> PasswordPort:
        log.debug("ModuleHost.password")
        return self._port("password")

    @property
    def lights(self) -> LightsPort:
        log.debug("ModuleHost.lights")
        return self._port("lights")

    @property
    def network(self) -> NetworkPort:
        log.debug("ModuleHost.network")
        return self._port("network")


class DrawingServices(ABC):
    """The App's side of what a module draws on a panel -- its background,
    the box over a theme, a theme's module element -- and of the background
    kinds themes play through it.  ``ModuleScope``'s panels and background
    ports, and its switch-off, call these."""

    @abstractmethod
    def panel_keys(self) -> tuple[str, ...]: ...

    # *module*, where a call takes it: the module asking.  Where panel *key*
    # has that module in a box over its theme (``DeviceSettings.inset``), the
    # answer is the box's -- its size, its source, ending it -- so a module
    # draws in a box exactly as it draws a background, knowing neither.

    @abstractmethod
    def panel_size(self, key: str, module: str | None = None) -> tuple[int, int] | None: ...

    @abstractmethod
    def show_source(self, module: str, key: str, source: FrameSource,
                    fps: float) -> None: ...

    @abstractmethod
    def end_source(self, key: str, keep_choice: bool = False,
                   module: str | None = None) -> None: ...

    @abstractmethod
    def source(self, key: str, module: str | None = None) -> FrameSource | None: ...

    @abstractmethod
    def panel_source(self, key: str) -> str | None:
        """The module panel *key*'s chosen background belongs to, if any."""

    @abstractmethod
    def draws(self, module: str, key: str) -> bool:
        """Whether *module* draws on panel *key* -- its background, or the
        box over its theme."""

    @abstractmethod
    def add_background_kind(self, module: str, kind: BackgroundKind) -> None: ...

    @abstractmethod
    def remove_background_kind(self, prefix: str) -> None: ...

    @abstractmethod
    def resume_backgrounds(self, module: str) -> None:
        """Module *module* has started: each attached panel whose background
        is its -- chosen before, or a theme's waiting for it -- draws again."""


class FeedServices(ABC):
    """The App's side of what flows between a module and the App while it
    runs: the events it hears and tells, the panels' pictures it watches, the
    readings it reads and adds, the colours it lights the coolers with."""

    @abstractmethod
    def publish(self, event: Event) -> None: ...

    @abstractmethod
    def subscribe(self, event_type: type[_E], handler: Callable[[_E], None]) -> None: ...

    @abstractmethod
    def unsubscribe(self, event_type: type[_E], handler: Callable[[_E], None]) -> None: ...

    @abstractmethod
    def add_led_source(self, module: str, source: LedSource) -> None: ...

    @abstractmethod
    def remove_led_source(self, module: str) -> None: ...

    @abstractmethod
    def led_coolers(self) -> tuple[CoolerLights, ...]: ...

    @abstractmethod
    def watch_frames(self, handler: Callable[[PanelPicture], None]) -> None: ...

    @abstractmethod
    def unwatch_frames(self, handler: Callable[[PanelPicture], None]) -> None: ...

    @abstractmethod
    def latest_readings(self) -> Mapping[str, float] | None: ...

    @abstractmethod
    def publish_metric(self, module: str, metric: ModuleMetric,
                       value: float | None, unit: str) -> None:
        """*module*'s *metric* reads *value*, in *unit*, now (None: no value
        now)."""

    @abstractmethod
    def withdraw_metrics(self, module: str) -> None:
        """Every reading *module* added is gone."""


class ResourceServices(ABC):
    """The App's side of what a module may borrow: its saved settings and the
    user's preferences, the sound input, the GPU, files and pictures, lighting
    hardware, the memory password, the network.  None of it changes what a
    panel shows."""

    @abstractmethod
    def module_settings(self, module: str) -> dict[str, Any]: ...

    @abstractmethod
    def save_module_settings(self, module: str, data: Mapping[str, Any]) -> None: ...

    @abstractmethod
    def panel_settings(self, module: str, key: str) -> dict[str, Any]: ...

    @abstractmethod
    def save_panel_settings(self, module: str, key: str,
                            data: Mapping[str, Any]) -> None: ...

    @abstractmethod
    def preferences(self) -> Preferences: ...

    @abstractmethod
    def sound_input(self) -> SoundInput: ...

    @abstractmethod
    def sound_problem(self) -> str: ...

    @abstractmethod
    def worker_thread(self) -> AbstractContextManager[None]: ...

    @abstractmethod
    def gl_surface(self) -> type[GlSurface] | None: ...

    @abstractmethod
    def substitute(self, cls: _C) -> _C: ...

    @abstractmethod
    def data_root(self) -> Path: ...

    @abstractmethod
    def encode_png(self, frame: RawFrame) -> bytes: ...

    @abstractmethod
    def fit_png(self, png: bytes, size: tuple[int, int]) -> bytes: ...

    @abstractmethod
    def smbuses(self) -> tuple[SmBus, ...]: ...

    @abstractmethod
    def hardware_ids(self) -> RgbHardware: ...

    @abstractmethod
    def open_hid(self, vid: int, pid: int, report_id: int) -> Transport: ...

    @abstractmethod
    def memory_access(self) -> RamAccess: ...

    @abstractmethod
    def fetch(self, url: str, allow: Callable[[str], bool]) -> bytes:
        """*url* through the App's fetcher, every hop asked of *allow*,
        capped at ``MODULE_FETCH_MAX_BYTES`` and ``MODULE_FETCH_TIMEOUT_S``."""


@dataclass(frozen=True, slots=True)
class ModuleServices:
    """The App's side of every :class:`ModuleHost`: the same calls, each told
    which module is asking where it matters.  ``ModuleScope`` binds the key,
    checks the capability, and takes back on switch-off what the module still
    holds.  The App builds it; a test passes fakes.

    Three narrow ports, not one wide one: each of ``ModuleScope``'s small
    ports needs exactly one of them.
    """

    drawing: DrawingServices
    feeds: FeedServices
    resources: ResourceServices


class Module(ABC):
    """One feature a user switches on or off on the Modules page -- in every
    UI, through ``SetModuleEnabled``.

    A Template Method, like a device's ``connect()`` around its
    ``_do_handshake()``: :meth:`enable` and :meth:`disable` are the fixed
    order, and a module fills in only what it needs.

    * ``pre_enable`` -- can it run here?  Raise ``ModuleUnavailable`` and
      nothing changes.
    * ``_enable`` / ``_disable`` -- the module's own work: register (or take
      out) its visuals, LED modes, feeds.
    * ``pre_disable`` -- end what it is running before it goes.
    * ``post_enable`` / ``post_disable`` -- after the change.

    A module names its key in its class line (``class X(BaseModule,
    key="x")``) and registers into ``MODULES`` (``adapters/modules``), the
    way a device or an OS does.
    """

    #: Its registry key; set by the registration.
    key: ClassVar[str] = ""
    #: The tile's name and one line on what it does.
    title: ClassVar[str] = ""
    summary: ClassVar[str] = ""
    #: On for a user who never chose.
    default_on: ClassVar[bool] = True
    #: What it may ask its host for -- a module found by its manifest takes
    #: these from ``module.json``; this is for one defined in code (a test's).
    capabilities: ClassVar[tuple[str, ...]] = ()
    #: Its own view of the App, set when it is first loaded -- what its
    #: Commands reach the App through (``ModuleCommand.run`` gets the module,
    #: never the App).
    host: ModuleHost

    def enable(self, host: ModuleHost) -> None:
        """Switch it on: the hooks around the module's own work."""
        log.info("Module %s: enabling", self.key)
        self.pre_enable(host)
        self._enable(host)
        self.post_enable(host)

    def disable(self, host: ModuleHost) -> None:
        """Switch it off: the hooks around the module's own work."""
        log.info("Module %s: disabling", self.key)
        self.pre_disable(host)
        self._disable(host)
        self.post_disable(host)

    @abstractmethod
    def _enable(self, host: ModuleHost) -> None:
        """Put its features into the App."""

    @abstractmethod
    def _disable(self, host: ModuleHost) -> None:
        """Take its features back out."""

    def pre_enable(self, host: ModuleHost) -> None:
        """Before switching on: raise ``ModuleUnavailable`` to refuse."""
        log.debug("Module %s: pre_enable", self.key)

    def post_enable(self, host: ModuleHost) -> None:
        """After switching on."""
        log.debug("Module %s: post_enable", self.key)

    def pre_disable(self, host: ModuleHost) -> None:
        """Before switching off: end what it is running."""
        log.debug("Module %s: pre_disable", self.key)

    def post_disable(self, host: ModuleHost) -> None:
        """After switching off."""
        log.debug("Module %s: post_disable", self.key)

    def turning_off(self, host: ModuleHost) -> str:
        """The user is switching it off -- not the App closing, which runs
        :meth:`disable` alone.  Undo here what only that choice should undo
        (a permission it was granted, say), while the module can still reach
        its host.  Returns a note for the user, "" when there is none."""
        log.debug("Module %s: turning_off -- nothing to undo", self.key)
        return ""

    def start(self, host: ModuleHost) -> None:
        """Begin the work that touches hardware or runs a thread -- when the
        App's session starts, or when the module is switched on inside one.

        ``enable`` only registers: it runs in EVERY App, a one-shot CLI
        command's too, so a loop or a hardware grab there would run where no
        session wants it (the 2026-10-21 ``trcc kill`` board grab)."""
        log.debug("Module %s: start", self.key)

    def stop(self, host: ModuleHost) -> None:
        """End what :meth:`start` began -- when the session ends, or before
        the module is switched off."""
        log.debug("Module %s: stop", self.key)

    def problem(self) -> str:
        """Why it cannot run on this machine -- shown on its tile.  ""
        when it can."""
        log.debug("Module %s: no problem", self.key)
        return ""


class LedSource(ABC):
    """Colours another program sends for a cooler's LEDs -- shown OVER the
    cooler's own mode while they arrive, and gone the moment they stop, the
    way WLED takes realtime colours (#160, #333).  A module registers one
    (``ModuleHost.lights``); the LED render asks it every tick."""

    @abstractmethod
    def live(self, key: str, count: int) -> list[tuple[int, int, int]] | None:
        """Cooler *key*'s newest colours, *count* of them -- None while none
        have arrived for it lately, and the cooler shows its own mode."""

    @abstractmethod
    def close(self) -> None:
        """Stop receiving (idempotent)."""


class SoundInput(ABC):
    """What an audio visual hears: the computer's sound, live.

    Concrete: ``MonitorSoundInput`` (``adapters/visual/sound.py``) -- what is
    playing, through ffmpeg.  Interleaved stereo float32 at ``SOUND_RATE``.
    ``read`` blocks until *frames* sample frames have arrived, so a reader
    asking for 1/30 s of sound per picture is paced by the sound itself.
    """

    @abstractmethod
    def open(self) -> None:
        """Start listening; ``OSError`` when there is nothing to listen to."""

    @abstractmethod
    def read(self, frames: int) -> bytes:
        """The next *frames* sample frames; ``b""`` once the sound has
        ended."""

    @abstractmethod
    def close(self) -> None:
        """Stop listening (idempotent); a blocked ``read`` returns."""

    @classmethod
    def problem(cls) -> str:
        """Why this computer's sound cannot be heard -- "" when it can.
        Asked before a visual starts, so the user hears why up front
        instead of a visual that never moves."""
        log.debug("SoundInput.problem: %s has none", cls.__name__)
        return ""

    @classmethod
    def listener(cls) -> str:
        """The program or Python package that hears the music here --
        ``ffmpeg``, ``pw-record``, ``soundcard``, ``catap`` -- or "" when none
        can.  Named so ``trcc doctor`` reports it and its version."""
        log.debug("SoundInput.listener: %s names none", cls.__name__)
        return ""


class CaptureNotReady(OSError):
    """The capture source is starting up and will answer later.

    Raised by a session-backed source -- the xdg-portal stream -- while the
    user is being asked for consent, or before its first frame lands.  Not a
    failure: every caller drops the frame and asks again next tick, and the
    capture Command reports it at DEBUG where a real failure is a WARNING.
    """


class CaptureFailed(Exception):
    """This tick's picture failed, and the source lives on to be asked again.

    The middle of a live picture's three answers: ``CaptureNotReady`` is not
    a failure at all; this one is COUNTED, and when it keeps happening every
    UI is told once; an ``OSError`` from ``latest`` means the source is gone,
    and it ends.  Deliberately not an ``OSError``, so the "gone" branch never
    catches it.  A screen grab that errors raises this: the desktop session
    can blink (a locked screen, a portal hiccup) and the cast carries on.
    """


class ScreenCapture(ABC):
    """Port for "grab a rectangle off the desktop right now".

    Adapters: ``QtNativeCapture`` (Qt's own grab), ``ToolCapture``
    (external screenshot programs) and ``PipeWireScreenCapture`` (the
    xdg-portal stream), composed per display session by
    ``build_screen_capture``.  Used by the screencast pipeline to feed live
    desktop pixels into the device.

    Returns a :class:`RawFrame` with RGB24 pixel data sized exactly to
    the requested rectangle — callers handle scale/fit/encode.
    """

    @abstractmethod
    def grab_region(self, x: int, y: int, width: int, height: int) -> RawFrame:
        """Capture *width* × *height* pixels starting at (*x*, *y*).

        Raise :class:`OSError` (or subclass) on capture failure — the
        caller decides whether to retry, stop the screencast, or surface
        the error to the user.  :class:`CaptureNotReady` is the one subclass
        that means "not yet" rather than "no": drop the frame, ask again.
        """
        ...

    def stop(self) -> None:
        """Release a held session, if this source holds one.

        Concrete and a no-op: Qt's grab and the external tools hold nothing
        between calls.  The portal backend overrides it to close its consented
        stream when the screencast stops, so nothing keeps streaming a screen
        nobody is showing.
        """
        log.debug("%s.stop: nothing held", type(self).__name__)


# =========================================================================
# ModuleStore — where installed modules live on disk
# =========================================================================


class ModuleStore(ABC):
    """The folder the user's installed modules live in, one folder each.

    Adapter: ``FolderModuleStore`` (``adapters/modules/_store.py``)."""

    @abstractmethod
    def root(self) -> Path:
        """The folder: ``Paths.user_modules_dir()``."""

    @abstractmethod
    def install(self, bundle: bytes,
                check: Callable[[ModuleManifest], None]) -> ModuleManifest:
        """Unpack *bundle* in place of any copy installed -- atomically: it is
        unpacked aside, *check* is asked about its manifest (raise to
        refuse), and only then does it replace the old one.  A refusal or a
        failure leaves the old copy as it was."""

    @abstractmethod
    def remove(self, key: str) -> None:
        """Delete module *key*'s folder; nothing when there is none."""

    @abstractmethod
    def pack(self, folder: Path) -> tuple[bytes, ModuleManifest]:
        """The module in *folder* as a bundle, packed as an author's release
        is, and its manifest, read as an install reads it -- developer mode's
        install from a folder.  A ``TrccError`` when it cannot be packed (a
        symbolic link, no readable ``module.json``)."""


# =========================================================================
# SignatureChecker — does this key sign this message?
# =========================================================================


class SignatureChecker(ABC):
    """Checks one signature, so the module index's trust rules
    (``services/module_trust.py``) stay free of a crypto library.

    Adapter: ``Ed25519Checker`` (``adapters/modules/_signing.py``)."""

    @abstractmethod
    def verify(self, key: bytes, message: bytes, signature: bytes) -> bool:
        """Whether *signature* is raw public *key* signing *message*.  A key
        or signature of the wrong shape is ``False``, never a raise."""
        ...
