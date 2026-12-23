"""Settings — user preferences, persisted to ``trcc.json``.

Two layers:
  * AppSettings — global (language, data refresh interval, active device).
  * DeviceSettings (in core.models) — per-device (orientation, brightness,
    current theme, time/date format, temp unit, overlay enabled).

Settings is constructed with a Paths port; it owns config file location
and atomic save.  Adapters / UIs read and write through the singleton
exposed on the App hub.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from threading import RLock
from typing import Any, Literal, TypeGuard, TypeVar, cast, get_args

from ..core._colors import rgb_refusal, rgb_rows
from ..core._safe import load_json_or_default
from ..core.errors import ConfigError, NotADeviceKey
from ..core.led_models import (
    RETIRED_OPENRGB_MODE,
    LedDeviceSettings,
    LEDMode,
    LedZoneSettings,
    one_hot,
)
from ..core.logs import per_frame
from ..core.models import (
    DATE_FORMATS,
    DEFAULT_REFRESH_INTERVAL_S,
    MAX_REFRESH_INTERVAL_S,
    MIN_REFRESH_INTERVAL_S,
    RECENT_COLOR_DEFAULT,
    RECENT_COLOR_SLOTS,
    TIME_FORMATS,
    BackgroundChoice,
    BackgroundMode,
    DeviceSettings,
    FitMode,
    InsetChoice,
    InsetCorner,
    InsetSize,
    ModuleAsks,
    ModuleInstall,
    OrientationState,
    OverlayElement,
    TempUnit,
    ThemeBackground,
    background_choice_from_fields,
    canonical_device_key,
    is_device_key,
)
from ..core.ports import Paths
from ..core.registry import names_a_product

#: What a panel keeps per theme folder (``OrientationState``), by field name --
#: derived, so a field added there is swapped without being listed again.
_PER_FOLDER = tuple(f.name for f in fields(OrientationState))

#: What entering a folder found: already there, its saved state, or none yet.
FolderVisit = Literal["same", "restored", "first"]

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# AppSettings — global (non-device-specific) preferences
# =========================================================================


@dataclass
class AppSettings:
    """Global user preferences."""
    language: str = "en"
    refresh_interval_s: float = DEFAULT_REFRESH_INTERVAL_S
    autostart_configured: bool = False
    ui_theme: Literal["dark", "light", "system"] = "system"
    # Include HDD metrics (disk temp / activity / read / write) in sensor
    # broadcasts + the System-Info HDD panel.  On by default — NVMe/SSD report
    # temperature without spinning anything up, and an empty HDD panel reads as
    # broken.  Users on spinning disks who want them parked can toggle it off.
    hdd_enabled: bool = True
    # Global default temp_unit — propagates to every DeviceSettings.temp_unit
    # via Settings.set_global_temp_unit so overlay renderers see a consistent
    # unit across all devices. Per-device override still possible via the
    # per-device set_temp_unit() (used by tests / non-GUI consumers).
    temp_unit: TempUnit = "C"
    # User-selected primary GPU (e.g. 'nvidia:0', 'amd:0', or 'intel:igpu').
    # None = let SensorEnumerator.primary_gpu() pick automatically.
    active_gpu: str | None = None

    # User-selected drive for the ``disk_temp`` metric (a DiskSource key, e.g.
    # 'hwmon:nvme:<serial>:temp1').  None = fall back to the hottest drive.
    #
    # APP-WIDE, like active_gpu, and the metrics model forces it:
    # ``HardwareMetrics`` carries ONE disk_temp slot filled from one shared
    # snapshot, so a per-device choice is unrepresentable.  TRCC 2.1.6 stores
    # this per LED form; we cannot without changing the model, and say so
    # rather than pretend the divergence is not there.
    active_disk: str | None = None

    # Modules the user switched, key -> on.  One never switched is absent and
    # takes its own ``default_on``.
    modules: dict[str, bool] = field(default_factory=dict)
    # Each module's own app-wide settings, by module key -- written only
    # through its host (``ModuleHost.save_settings``).
    module_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The one-time move of themes a module draws into its folder has run
    # (``ModuleThemeMove``) -- so no later start scans the user's themes.
    module_themes_moved: bool = False
    # Each module the user installed (``ModuleInstall`` as a dict), by key --
    # what the next update must match.
    module_installs: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The newest root.json and index.json versions accepted: an older one is
    # refused as a rollback.
    module_root_seen: int = 0
    module_index_seen: int = 0
    # When the App last read the index by itself (epoch seconds), and the
    # installed modules it took back, key -> why.
    module_index_checked: float = 0.0
    module_revoked: dict[str, str] = field(default_factory=dict)
    # Developer mode: a module may be installed from a folder, unsigned.
    # Off by default; switching it off leaves installed ones as they are.
    developer_mode: bool = False


# =========================================================================
# Settings — the service
# =========================================================================


#: The settings file's name.  PUBLIC because things outside this module have
#: to name it — ``trcc report``, the CLI reference, the man pages' FILES
#: section — and while it was private every one of them spelled a literal
#: instead.  All three spelled the LEGACY one (``config.json``).
CONFIG_FILE = "trcc.json"
# Pre-cutover next/ persisted to ``trcc-next.json``; ``_load`` reads
# it as a fallback so users who started before the rename keep their
# state.  Next ``_save`` writes the new filename.
_PRE_CUTOVER_CONFIG_FILE = "trcc-next.json"

# Persisted-config schema version.  Bump ONLY when the MEANING of an existing
# field changes — a new field needs no bump (it just defaults), and neither
# does a removed one (``_device_settings_from_dict`` drops unknown keys).
#
#   1 (implicit, no key)  ``user_overlay_elements: []`` meant "this device has
#                         no overlay layout of its own" and the render fell
#                         back to the theme's.
#   2                     it means "the layout is EMPTY — draw nothing".  The
#                         no-layout state is now ``None``.
#   3                     a multi-zone LED (PA120/LF10) is driven by its zones
#                         alone; up to 2 the global brightness and on/off were
#                         applied on top.  ``_migrate_led`` folds them in.
#   4                     an LED's selected zone/page is the first in its mask
#                         (``zone_sync_zones``); ``selected_zone`` was a second,
#                         stored field.  ``_migrate_led`` writes it into the mask.
#   5                     a clock's time/date format is its element's own, as
#                         the C#'s myModeSub; up to 4 a device ``time_format``
#                         / ``date_format`` drew over it.  ``_migrate_device``
#                         writes a deliberate choice into the elements.
#   6                     the audio visual is a module: a panel's ``visual``,
#                         ``visual_preset`` and ``visual_settings`` and the
#                         app's ``visual_center*`` move into the visualizer's
#                         own sections, and ``visual`` becomes
#                         ``module_source``.  ``_fold_visual`` /
#                         ``_migrate_app`` move them.
#   7                     RGB Lighting is a module: the app's ``rgb_follow*``,
#                         ``openrgb_*``, ``ram_effects``, ``rgb_lights`` and
#                         ``aura_argb_leds`` move, under the same names, into
#                         its own section.  ``_migrate_app`` moves them.
#   8                     a panel's background is ONE choice, ``background``
#                         (``BackgroundChoice``), not four nullable fields;
#                         ``_fold_background`` derives it from them and drops
#                         them.
#
# Every config written before the bump carries ``[]`` for the majority of
# users who never edited an overlay, so reading one at face value under v2
# would blank their overlay.  ``_migrate`` reinterprets those as ``None``,
# which is the state ``LoadTheme``'s restore branch then seeds from the theme.
_SCHEMA_VERSION = 8

#: The module the pre-6 visual fields belong to -- data, not an import.
_VISUALIZER = "visualizer"
#: The module the pre-7 RGB fields belong to, and the fields -- data too.
_RGB = "rgb"
_RGB_KEYS = ("rgb_follow", "openrgb_host", "openrgb_port", "rgb_follow_source",
             "rgb_follow_mapping", "rgb_follow_colors", "rgb_follow_targets",
             "ram_effects", "rgb_lights", "aura_argb_leds")

_S = TypeVar("_S")


def _inherited(store: dict[str, _S], key: str) -> _S | None:
    """A copy of the plain-key settings a twin's ``@port`` *key* starts from.

    A second identical cooler makes BOTH units' keys grow a port suffix
    (``87ad:70db`` -> ``87ad:70db@1-13``, #287), and everything the user had
    configured lives under the plain key.  ``None`` when *key* is already
    plain or nothing was stored under its plain form.

    A DEEP copy, not an alias and not ``dataclasses.replace``: both settings
    dataclasses carry lists (overlay elements, slideshow themes, LED zones),
    and ``replace`` is shallow, so the twins would share them — editing one
    unit would silently edit the other.  ``deepcopy`` also cannot drift when
    another list field is added.
    """
    base = key.split("@", 1)[0]
    if base == key or (ancestor := store.get(base)) is None:
        log.debug("_inherited: %s has no plain-key ancestor", key)
        return None
    log.info("_inherited: %s inherits the settings of %s", key, base)
    return deepcopy(ancestor)


def _is_background_mode(mode: str) -> TypeGuard[BackgroundMode]:
    """Whether *mode* is one ``DeviceSettings.background_mode`` can hold."""
    valid = mode in get_args(BackgroundMode)
    log.debug("_is_background_mode: %r -> %s", mode, valid)
    return valid


def _module_install_to(record: ModuleInstall) -> dict[str, Any]:
    """An install record as ``trcc.json`` keeps it: flat, its asks beside the
    other fields -- the shape every record had before ``ModuleAsks``."""
    flat = {f.name: getattr(record, f.name) for f in fields(record) if f.name != "asks"}
    flat |= asdict(record.asks)
    log.debug("_module_install_to: %s", record.key)
    return flat


def _module_install_from(raw: dict[str, Any]) -> ModuleInstall:
    """An install record read back: its asks gathered from the flat fields,
    and an ask a record predates read as none."""
    names = {f.name for f in fields(ModuleAsks)}
    asks = ModuleAsks(**{name: tuple(raw.get(name, ())) for name in names})
    log.debug("_module_install_from: %s", raw.get("key"))
    return ModuleInstall(**{k: v for k, v in raw.items() if k not in names}, asks=asks)


#: True while a slideshow's own load runs.  A context variable: the load's
#: child dispatches on its thread see it, and another UI's thread never does --
#: so a change made from anywhere else during the load is counted
#: (:meth:`Settings.display_changes`), and the slideshow can tell its own
#: changes of the panel from a user's.
_SLIDESHOW_LOADING: ContextVar[bool] = ContextVar("trcc_slideshow_loading",
                                                 default=False)


class Settings:
    """Per-app and per-device settings with JSON persistence.

    Thread-safe via RLock.  Atomic save (write to tmp, fsync, rename).
    Missing / corrupt config file falls back to defaults.
    """

    def __init__(self, paths: Paths) -> None:
        log.debug("__init__: paths=%s", paths)
        self._paths = paths
        self._lock = RLock()
        self._app = AppSettings()
        self._devices: dict[str, DeviceSettings] = {}
        self._led_devices: dict[str, LedDeviceSettings] = {}
        # Per panel: how often what it shows changed, a slideshow's own
        # loads not counted.  Runtime only, never saved.
        self._display_changes: dict[str, int] = {}
        self._load()

    # ── AppSettings surface ───────────────────────────────────────────

    @property
    def app(self) -> AppSettings:
        frame_log.debug("Settings.app: lang=%s unit=%s gpu=%s",
                        self._app.language, self._app.temp_unit,
                        self._app.active_gpu)
        return self._app

    def set_language(self, lang: str) -> None:
        log.info("set_language: lang=%s", lang)
        with self._lock:
            self._app.language = lang
            self._save()

    def set_refresh_interval(self, seconds: float) -> None:
        log.info("set_refresh_interval: seconds=%s", seconds)
        with self._lock:
            # Clamp to the GUI's data-refresh-rate range (1–100 s) so the
            # metric poll can never run faster than the minimum.
            self._app.refresh_interval_s = max(
                MIN_REFRESH_INTERVAL_S, min(MAX_REFRESH_INTERVAL_S, seconds),
            )
            self._save()

    def device_keys(self) -> tuple[str, ...]:
        """Return the tuple of device keys with persisted settings.

        Snapshot — safe to iterate even if a concurrent call mutates
        the underlying dict.  Used by cross-cutting Commands that need
        to publish one per-device event after a global setter has
        already fanned the value out.
        """
        log.debug("device_keys: called")
        with self._lock:
            return tuple(self._devices)

    def set_global_temp_unit(self, unit: TempUnit) -> tuple[str, ...]:
        """Set the global default temp_unit and propagate to every device.

        Cross-cutting setter: keeps AppSettings.temp_unit and every
        DeviceSettings.temp_unit in lockstep so overlay renderers can
        read either layer and see the same answer.  Returns the tuple
        of device keys that were touched so callers can publish a
        per-device event without poking private state.
        """
        log.info("set_global_temp_unit: unit=%s", unit)
        with self._lock:
            self._app.temp_unit = unit
            for device_settings in self._devices.values():
                device_settings.temp_unit = unit
            self._save()
            return tuple(self._devices)

    def set_active_gpu(self, gpu_key: str | None) -> None:
        """Set the user-selected primary GPU. None = auto-pick."""
        log.info("set_active_gpu: gpu_key=%s", gpu_key)
        with self._lock:
            self._app.active_gpu = gpu_key
            self._save()

    def set_active_disk(self, disk_key: str | None) -> None:
        """Set the user-selected drive for disk_temp. None = hottest."""
        log.info("set_active_disk: disk_key=%s", disk_key)
        with self._lock:
            self._app.active_disk = disk_key
            self._save()

    def mark_autostart_configured(self) -> None:
        """Record that autostart has been chosen, on or off.  One-way.

        The gui enables autostart on first launch only while this is False.
        Nothing set it after the cutover, so a user who turned autostart off
        had it turned back on at every gui launch.
        """
        log.info("mark_autostart_configured: was=%s",
                 self._app.autostart_configured)
        with self._lock:
            if not self._app.autostart_configured:
                self._app.autostart_configured = True
                self._save()

    # ── DeviceSettings surface ────────────────────────────────────────

    def for_device(self, key: str) -> DeviceSettings:
        """Return the DeviceSettings for *key*, creating defaults if absent.

        A freshly-minted ``DeviceSettings`` inherits the global temperature
        unit (``app.temp_unit``) so a newly-attached LCD shows the user's
        unit.  Existing devices keep whatever was persisted — only
        first-touch is seeded.
        """
        frame_log.debug("for_device: key=%s", key)
        with self._lock:
            if key not in self._devices:
                _require_device_key(key)
                self._devices[key] = self._seed_for(key)
            return self._devices[key]

    def _seed_for(self, key: str) -> DeviceSettings:
        """First-touch defaults for *key*, inheriting a plain-key ancestor.

        Without the plain-key ancestor (``_inherited``) both units of a new
        pair would come up factory-fresh the moment the second one was
        plugged in — the upgrade path, and the reason the suffix is safe to
        introduce at all.

        It runs in the other direction too: unplug one of a pair and the
        survivor returns to the plain key, so what it wrote while
        disambiguated stops matching.  That degrades to "inherits the shared
        settings" rather than "loses them", which is the honest trade for
        keeping the plain key stable for everyone who has one device.
        """
        if (inherited := _inherited(self._devices, key)) is not None:
            return inherited
        log.info("_seed_for: %s is new — seeding the global temperature unit",
                 key)
        return DeviceSettings(temp_unit=self._app.temp_unit)

    def seed_mount_orientation(self, key: str, portrait_mounted: bool) -> int:
        """First-boot only: start a portrait-MOUNTED panel at 90 degrees.

        Some coolers bolt a landscape panel in sideways, and the SUB byte says
        so — a SUB at or above that panel's threshold, on the nine
        resolutions ``is_portrait_mounted`` covers.  The C# spends that byte immediately: ``SetThemeInfo_ThemeML``
        seeds ``themeDirection = 90`` and the portrait catalog for such a
        device, so the owner's picture is upright the first time they plug it
        in.  We resolved the same fact at handshake and spent it on a log line,
        which is why two reporters with the same panel (PM=11 SUB=5, #203 and
        #262) both described having to rotate the dial by hand to read their
        screen.

        FIRST BOOT ONLY, and that is the whole safety argument.  The C# gates
        this on ``themeDirection == -1``, its "no saved angle" sentinel; ours
        is "this key has no persisted DeviceSettings".  A device the user has
        already used has an entry loaded from ``trcc.json``, so it is never
        re-seeded and nobody's working-around-it 270 gets overwritten.

        Returns the orientation in force for *key* afterwards, so the caller
        can log what the owner will actually see.
        """
        log.info("seed_mount_orientation: key=%s portrait_mounted=%s",
                 key, portrait_mounted)
        with self._lock:
            if key in self._devices:
                current = self._devices[key].orientation
                log.info("seed_mount_orientation: %s already configured "
                         "(orientation=%d) — not re-seeding", key, current)
                return current
            _require_device_key(key)
            degrees = 90 if portrait_mounted else 0
            self._devices[key] = DeviceSettings(
                orientation=degrees,
                temp_unit=self._app.temp_unit,
            )
            if degrees:
                log.info("seed_mount_orientation: %s is portrait-mounted — "
                         "starting at %d° so it reads upright without the "
                         "owner rotating it by hand (#203/#262)", key, degrees)
            self._save()
            return degrees

    def set_orientation(self, key: str, degrees: int) -> None:
        log.info("set_orientation: key=%s degrees=%d", key, degrees)
        with self._lock:
            self.for_device(key).orientation = degrees
            self._save()

    def enter_catalog(self, key: str, catalog: str) -> FolderVisit:
        """Make *catalog* the folder *key*'s per-folder values belong to.

        The C# keeps theme, brightness, split mode, slideshow and game mode in
        each folder's ``Theme.dc`` and reads the new folder's on a rotation
        (``UpDateUCComboBox1`` -> ``ReadFileThemeSub``).  Here the live fields
        are the active folder's; the one being left is stashed, and the one
        entered is restored -- ``"restored"`` -- or, never visited, keeps the
        values it arrived with, as the C#'s read of an empty file does --
        ``"first"``.  With no folder recorded yet (a new panel, or a config
        from before this existed) the live values belong to the one entered.
        """
        with self._lock:
            s = self.for_device(key)
            fresh = s.active_catalog is None and s.current_theme is None
            current = s.active_catalog or catalog
            log.info("enter_catalog: key=%s %s -> %s", key, current, catalog)
            if current == catalog:
                visit: FolderVisit = "first" if fresh else "same"
            else:
                live = _snapshot(s)
                if s.entered_with is None or live != s.entered_with:
                    s.orientation_slots[current] = live
                else:                   # untouched: an unwritten Theme.dc
                    s.orientation_slots.pop(current, None)
                saved = s.orientation_slots.pop(catalog, None)
                visit = "first" if saved is None else "restored"
                if saved is not None:
                    for name in _PER_FOLDER:
                        setattr(s, name, _copied(getattr(saved, name)))
            if visit == "restored":
                s.entered_with = None
            elif visit == "first":
                s.entered_with = _snapshot(s)
            s.active_catalog = catalog
            self._save()
        log.info("enter_catalog: %s %s (%d other folder(s) kept)",
                 key, visit, len(s.orientation_slots))
        return visit

    def mark_entered(self, key: str) -> None:
        """Record what a folder entered with nothing saved shows, once its
        theme is on -- the baseline ``enter_catalog`` compares on leaving."""
        log.info("mark_entered: key=%s", key)
        with self._lock:
            s = self.for_device(key)
            s.entered_with = _snapshot(s)
            self._save()

    def set_brightness(self, key: str, percent: int) -> None:
        log.info("set_brightness: key=%s percent=%d", key, percent)
        with self._lock:
            self.for_device(key).brightness = max(0, min(100, percent))
            self._save()

    def set_current_theme(self, key: str, theme_name: str | None) -> None:
        log.info("set_current_theme: key=%s theme=%s", key, theme_name)
        with self._display_write(key) as dev:
            dev.current_theme = theme_name
            self._save()

    @contextmanager
    def _display_write(self, key: str) -> Iterator[DeviceSettings]:
        """Change what *key*'s panel shows -- its theme or a display source --
        under the lock, and count the change unless a slideshow's own load
        made it.  A write that leaves the panel as it was is not a change: a
        restore writes the same theme back."""
        with self._lock:
            dev = self.for_device(key)
            before = dev.on_panel
            yield dev
            if dev.on_panel != before and not _SLIDESHOW_LOADING.get():
                count = self._display_changes.get(key, 0) + 1
                self._display_changes[key] = count
                log.debug("_display_write: %s changed (%d)", key, count)

    def display_changes(self, key: str) -> int:
        """How often what *key*'s panel shows has changed this run, the
        changes a slideshow's own loads made not counted."""
        with self._lock:
            count = self._display_changes.get(key, 0)
        frame_log.debug("display_changes: %s -> %d", key, count)
        return count

    @contextmanager
    def slideshow_loading(self) -> Iterator[None]:
        """Run a slideshow's load: the changes it makes, on this thread and
        its child dispatches, are the slideshow's own and not counted."""
        log.debug("slideshow_loading: on")
        token = _SLIDESHOW_LOADING.set(True)
        try:
            yield
        finally:
            _SLIDESHOW_LOADING.reset(token)

    def set_temp_unit(self, key: str, unit: TempUnit) -> None:
        log.info("set_temp_unit: key=%s unit=%s", key, unit)
        with self._lock:
            self.for_device(key).temp_unit = unit
            self._save()

    def set_clock_format(
        self, key: str | None, source: str, pattern: str,
    ) -> dict[str, int]:
        """Give every *source* clock element *pattern* — on *key*, or on every
        device when *key* is None.  Returns the elements changed, per device.

        The format belongs to each element, as the C#'s myModeSub does; this
        is the one "all of this device's time elements" edit the CLI and API
        offer.  A device with no layout of its own yet is skipped: its theme's
        layout is adopted on the next load and carries the theme's formats.
        """
        with self._lock:
            touched: dict[str, int] = {}
            for k in ([key] if key else list(self._devices)):
                clocks = [e for e in self.for_device(k).user_overlay_elements or ()
                          if e.type == "clock" and e.source == source]
                for element in clocks:
                    element.format = pattern
                touched[k] = len(clocks)
            self._save()
        log.info("set_clock_format: key=%s %s -> %r on %s",
                 key, source, pattern, touched)
        return touched

    def set_overlay_enabled(self, key: str, enabled: bool) -> None:
        log.info("set_overlay_enabled: key=%s enabled=%s", key, enabled)
        with self._lock:
            self.for_device(key).overlay_enabled = enabled
            self._save()

    def set_mask_position(self, key: str,
                          position: tuple[int, int] | None) -> None:
        log.info("set_mask_position: key=%s position=%s", key, position)
        with self._lock:
            self.for_device(key).mask_position = position
            self._save()

    def set_mask_path(self, key: str, path: str | None) -> None:
        """Set the user-supplied mask path (overrides the theme's mask).

        Passing ``None`` also clears any mask-supplied overlay elements
        — picking "no mask" reverts the metric layout to the active
        theme's own elements.  Mask + its DC layout are coupled.
        """
        log.info("set_mask_path: key=%s path=%s", key, path)
        with self._lock:
            dev = self.for_device(key)
            dev.mask_path = path
            self._save()

    def set_released(self, key: str, released: bool) -> None:
        """Mark *key* let go by the user, or taken back (#317)."""
        log.info("set_released: key=%s released=%s", key, released)
        with self._lock:
            self.for_device(key).released = released
            self._save()

    def set_inset(self, key: str, choice: InsetChoice | None) -> None:
        """Put a module's picture in a box over *key*'s theme, or take the
        box away (``None``) -- the one writer of ``DeviceSettings.inset``."""
        log.info("set_inset: key=%s %s -> %s", key, self.for_device(key).inset,
                 choice)
        with self._lock:
            self.for_device(key).inset = choice
            self._save()

    def set_mask_visible(self, key: str, visible: bool) -> None:
        """Toggle mask visibility for the device."""
        log.info("set_mask_visible: key=%s visible=%s", key, visible)
        with self._lock:
            self.for_device(key).mask_visible = visible
            self._save()

    def set_screencast_region(
        self, key: str, region: tuple[int, int, int, int, bool] | None,
    ) -> None:
        """Set (or clear with ``None``) the device's active screencast region.

        The screencast toggle's persisted state — SaveTheme bakes it into a
        theme's ``screencast`` ref and a reload resumes it.  A cast goes ON
        TOP of the chosen background, as the C#'s does: it is not erased, so
        turning the cast off restores it (``display_source`` reads the cast
        first while it runs).  It erased it until 2026-11-04, and the off
        showed the theme's background instead of the one the user picked.
        """
        log.info("set_screencast_region: key=%s region=%s", key, region)
        with self._display_write(key) as dev:
            dev.screencast_region = region
            if region is not None:
                # A theme's module background still waiting would put itself
                # over the cast when its module came on.
                dev.pending_background = None
            self._save()

    def set_screencast_rect(self, key: str, rect: tuple[int, int, int, int],
                            hide_border: bool) -> None:
        """Store the device's screencast region (DC axes) and hide-border flag.

        A stored PREFERENCE, not a display source: unlike
        ``set_screencast_region`` it clears nothing, so seeding it from a theme
        or editing it leaves the background and the media player alone.
        """
        log.info("set_screencast_rect: key=%s rect=%s hide_border=%s",
                 key, rect, hide_border)
        with self._lock:
            dev = self.for_device(key)
            dev.screencast_rect = rect
            dev.screencast_hide_border = hide_border
            self._save()

    def module_themes_moved(self) -> bool:
        """Whether the one-time move of module themes has run."""
        done = self._app.module_themes_moved is True
        log.debug("module_themes_moved: %s", done)
        return done

    def set_module_themes_moved(self) -> None:
        """The one-time move of module themes has run."""
        log.info("set_module_themes_moved")
        with self._lock:
            self._app.module_themes_moved = True
            self._save()

    def rename_theme_path(self, old: str, new: str) -> int:
        """A theme moved from *old* to *new*: every saved reference to it --
        each device's current theme, and the ones its orientation slots keep
        -- follows, or the next start loads Theme1 in its place.  How many
        references changed."""
        changed = 0
        with self._lock:
            for dev in self._devices.values():
                states = [dev, *dev.orientation_slots.values(),
                          *([dev.entered_with] if dev.entered_with else [])]
                for state in states:
                    if state.current_theme == old:
                        state.current_theme = new
                        changed += 1
            if changed:
                self._save()
        log.info("rename_theme_path: %s -> %s (%d reference(s))", old, new, changed)
        return changed

    def set_background(self, key: str, choice: BackgroundChoice) -> None:
        """The user chose *choice* for *key*'s background -- the one writer.
        Whatever was chosen before is replaced.

        Choosing a picture, a video, the media player or a module also ends a
        running cast and a theme background still waiting for its module, as
        picking any source always has (the old ``_only_source``): left, the
        cast captured over the pick, and the module coming on put the waiting
        background over it.  The theme's own (a picked theme) leaves both to
        ``LoadTheme``, which decides them for the theme it loads."""
        with self._display_write(key) as dev:
            log.info("set_background: key=%s %s -> %s (cast %s, waiting %s)",
                     key, dev.background, choice, dev.screencast_region,
                     dev.pending_background)
            dev.background = choice
            if not isinstance(choice, ThemeBackground):
                dev.screencast_region = None
                dev.pending_background = None
            self._save()

    def end_background(self, key: str,
                       *kinds: type[BackgroundChoice]) -> bool:
        """A choice of one of *kinds* ended: *key*'s background is the
        theme's own again.  Any other choice stands.  Whether one ended."""
        with self._display_write(key) as dev:
            if not isinstance(dev.background, kinds):
                log.debug("end_background: %s keeps %s (ends only %s)", key,
                          dev.background, [k.kind for k in kinds])
                return False
            log.info("end_background: %s %s -> the theme's", key,
                     dev.background)
            dev.background = ThemeBackground()
            self._save()
            return True

    def set_pending_background(self, key: str, ref: str | None) -> None:
        """A theme's module background *ref* waiting for its module to come
        on (``None``: none waiting)."""
        log.info("set_pending_background: key=%s ref=%s", key, ref)
        with self._lock:
            self.for_device(key).pending_background = ref
            self._save()

    def module_settings(self, module: str) -> dict[str, Any]:
        """Module *module*'s own app-wide settings (a copy).  The log names
        its keys, never their values: a module keeps what it likes there --
        where the user lives -- and a report is read in public."""
        sections = _sections(self._app.module_settings)
        found = dict(sections.get(module, {})) if sections is not _DROP else {}
        log.debug("module_settings: %s -> keys %s", module, sorted(found))
        return found

    def set_module_settings(self, module: str, data: Mapping[str, Any]) -> None:
        """Replace module *module*'s app-wide settings."""
        log.info("set_module_settings: %s keys %s", module, sorted(data))
        with self._lock:
            if not isinstance(self._app.module_settings, dict):
                self._app.module_settings = {}
            self._app.module_settings[module] = dict(data)
            self._save()

    def panel_module_settings(self, key: str, module: str) -> dict[str, Any]:
        """Module *module*'s own settings for device *key* (a copy)."""
        found = dict(self.for_device(key).module_settings.get(module, {}))
        log.debug("panel_module_settings: %s %s -> keys %s", key, module, sorted(found))
        return found

    def set_panel_module_settings(self, key: str, module: str,
                                  data: Mapping[str, Any]) -> None:
        """Replace module *module*'s settings for device *key*."""
        log.info("set_panel_module_settings: %s %s keys %s", key, module, sorted(data))
        with self._lock:
            self.for_device(key).module_settings[module] = dict(data)
            self._save()

    def module_enabled(self, key: str, default: bool) -> bool:
        """Whether the user has module *key* on; *default* if never chosen."""
        chosen = self._app.modules.get(key) if isinstance(
            self._app.modules, dict) else None
        enabled = chosen if isinstance(chosen, bool) else default
        log.debug("module_enabled: %s -> %s", key, enabled)
        return enabled

    def set_module_enabled(self, key: str, enabled: bool) -> None:
        """Remember the user switched module *key* on or off."""
        log.info("set_module_enabled: %s -> %s", key, enabled)
        with self._lock:
            if not isinstance(self._app.modules, dict):
                self._app.modules = {}
            self._app.modules[key] = enabled
            self._save()

    def module_install(self, key: str) -> ModuleInstall | None:
        """Module *key* as the user installed it, or None -- built in, never
        installed, or a record that no longer reads."""
        raw = self._app.module_installs.get(key) if isinstance(
            self._app.module_installs, dict) else None
        try:
            record = _module_install_from(raw) if isinstance(raw, dict) else None
        except (TypeError, KeyError):
            log.warning("module_install: %s's record does not read -- %r", key, raw)
            record = None
        log.debug("module_install: %s -> %s", key, record)
        return record

    def installed_modules(self) -> tuple[str, ...]:
        """Every module the user installed, by key."""
        keys = tuple(sorted(self._app.module_installs)) if isinstance(
            self._app.module_installs, dict) else ()
        log.debug("installed_modules: %s", keys)
        return keys

    def set_module_install(self, key: str, record: ModuleInstall | None) -> None:
        """Remember module *key* as installed now -- or forget it (None)."""
        log.info("set_module_install: %s -> %s", key,
                 record.version if record is not None else "removed")
        with self._lock:
            if not isinstance(self._app.module_installs, dict):
                self._app.module_installs = {}
            if record is None:
                self._app.module_installs.pop(key, None)
            else:
                self._app.module_installs[key] = _module_install_to(record)
            self._save()

    def module_index_seen(self) -> tuple[int, int]:
        """The newest root and index versions accepted."""
        seen = (int(self._app.module_root_seen), int(self._app.module_index_seen))
        log.debug("module_index_seen: %s", seen)
        return seen

    def set_module_index_seen(self, root: int, index: int, checked: float) -> None:
        """An index was accepted: its root's and its own versions, and when."""
        log.info("set_module_index_seen: root %d, index %d", root, index)
        with self._lock:
            self._app.module_root_seen = max(int(self._app.module_root_seen), root)
            self._app.module_index_seen = max(int(self._app.module_index_seen), index)
            self._app.module_index_checked = checked
            self._save()

    def module_index_checked(self) -> float:
        """When the index was last accepted (epoch seconds; 0 for never)."""
        checked = float(self._app.module_index_checked or 0.0)
        log.debug("module_index_checked: %s", checked)
        return checked

    def module_revoked(self, key: str) -> str:
        """Why module *key* was taken back; "" when it was not."""
        reason = self._app.module_revoked.get(key, "") if isinstance(
            self._app.module_revoked, dict) else ""
        log.debug("module_revoked: %s -> %r", key, reason)
        return reason if isinstance(reason, str) else ""

    def set_developer_mode(self, on: bool) -> None:
        """Developer mode on or off: whether a module may be installed from a
        folder, unsigned."""
        log.info("set_developer_mode: %s -> %s", self._app.developer_mode, on)
        with self._lock:
            self._app.developer_mode = on
            self._save()

    def set_module_revoked(self, key: str, reason: str) -> None:
        """Module *key* was taken back for *reason* -- or is no longer ("")."""
        log.info("set_module_revoked: %s -> %r", key, reason)
        with self._lock:
            if not isinstance(self._app.module_revoked, dict):
                self._app.module_revoked = {}
            if reason:
                self._app.module_revoked[key] = reason
            else:
                self._app.module_revoked.pop(key, None)
            self._save()

    def set_fit_mode(self, key: str, mode: FitMode) -> None:
        log.info("set_fit_mode: key=%s mode=%s", key, mode)
        with self._lock:
            self.for_device(key).fit_mode = mode
            self._save()

    def set_split_mode(self, key: str, mode: int) -> None:
        """Set per-device Dynamic Island style (0=off, 1/2/3=A/B/C)."""
        log.info("set_split_mode: key=%s mode=%d", key, mode)
        with self._lock:
            self.for_device(key).split_mode = mode
            self._save()

    def set_game_mode(
        self, key: str, *, enabled: bool | None = None,
        threshold: int | None = None,
    ) -> None:
        """Switch game mode and/or set its CPU threshold (0-99, the C#'s
        two-digit box); ``None`` leaves that half as it is."""
        log.info("set_game_mode: key=%s enabled=%s threshold=%s",
                 key, enabled, threshold)
        with self._lock:
            s = self.for_device(key)
            if enabled is not None:
                s.game_enabled = enabled
            if threshold is not None:
                s.game_threshold = max(0, min(99, threshold))
            self._save()

    # ── LED-device settings ───────────────────────────────────────────

    def for_led(self, key: str) -> LedDeviceSettings:
        """Return the LedDeviceSettings for *key*, defaulting on first touch.

        A twin cooler's ``@port`` key inherits the plain key, exactly as an
        LCD's does in ``_seed_for`` — plugging in the second of a pair must
        not reset both to factory colours.
        """
        frame_log.debug("for_led: key=%s", key)
        with self._lock:
            if key not in self._led_devices:
                _require_device_key(key)
                self._led_devices[key] = (_inherited(self._led_devices, key)
                                          or LedDeviceSettings())
            return self._led_devices[key]

    def set_led_mode(self, key: str, mode: LEDMode) -> None:
        log.info("set_led_mode: key=%s mode=%s", key, mode)
        with self._lock:
            self.for_led(key).mode = mode
            self._save()

    def set_led_color(self, key: str, color: tuple[int, int, int]) -> None:
        log.info("set_led_color: key=%s color=%s", key, color)
        with self._lock:
            self.for_led(key).color = color
            self._save()

    def set_led_brightness(self, key: str, percent: int) -> None:
        log.info("set_led_brightness: key=%s percent=%d", key, percent)
        with self._lock:
            self.for_led(key).brightness = max(0, min(100, percent))
            self._save()

    def set_led_global_on(self, key: str, on: bool) -> None:
        log.info("set_led_global_on: key=%s on=%s", key, on)
        with self._lock:
            self.for_led(key).global_on = on
            self._save()

    def set_led_test_mode(self, key: str, enabled: bool) -> None:
        log.info("set_led_test_mode: key=%s enabled=%s", key, enabled)
        with self._lock:
            self.for_led(key).test_mode = enabled
            self._save()

    def set_led_temp_source(self, key: str, source: str) -> None:
        log.info("set_led_temp_source: key=%s source=%s", key, source)
        if source not in ("cpu", "gpu"):
            raise ValueError(f"Invalid temp source: {source!r}; expected 'cpu' or 'gpu'")
        with self._lock:
            self.for_led(key).temp_source = cast(Literal["cpu", "gpu"], source)
            self._save()

    def set_led_load_source(self, key: str, source: str) -> None:
        log.info("set_led_load_source: key=%s source=%s", key, source)
        if source not in ("cpu", "gpu"):
            raise ValueError(f"Invalid load source: {source!r}; expected 'cpu' or 'gpu'")
        with self._lock:
            self.for_led(key).load_source = cast(Literal["cpu", "gpu"], source)
            self._save()

    def set_led_zone_count(self, key: str, count: int) -> None:
        """Resize the per-zone list to ``count`` — idempotent.

        Sized lazily by RenderLed / SetLedColor for multi-zone styles
        (PA120/LF10) the first time one is rendered/coloured.  No-op (no log,
        no save) when already the right size, so per-tick / per-drag callers
        don't spam.
        """
        with self._lock:
            settings = self.for_led(key)
            current = len(settings.zones)
            if count == current:
                return
            log.info("set_led_zone_count: key=%s count=%d (was %d)",
                     key, count, current)
            if count > current:
                # New zones take the device's mode, as FormLED's first run
                # copies ``myLedMode`` into every zone (:1966 → :2578).
                settings.zones.extend(
                    LedZoneSettings(mode=settings.mode)
                    for _ in range(count - current)
                )
            if current == 0:
                # A device's first zones start with select-all on, as FormLED's
                # first run does (FormLED.cs:1966), so an edit reaches every zone
                # rather than the first alone.
                settings.zone_sync = True
            else:
                settings.zones = settings.zones[:count]
            self._save()

    def set_led_zone(
        self, key: str, zone: int,
        *,
        mode: LEDMode | None = None,
        color: tuple[int, int, int] | None = None,
        brightness: int | None = None,
        on: bool | None = None,
    ) -> None:
        """Update one zone's persistent state — only the given fields change."""
        log.info("set_led_zone: key=%s zone=%d fields=%s",
                 key, zone,
                 {k: v for k, v in {
                     "mode": mode, "color": color,
                     "brightness": brightness, "on": on,
                 }.items() if v is not None})
        with self._lock:
            settings = self.for_led(key)
            if not 0 <= zone < len(settings.zones):
                raise IndexError(
                    f"Zone {zone} out of range for {key} "
                    f"(have {len(settings.zones)})"
                )
            z = settings.zones[zone]
            if mode is not None:
                z.mode = mode
            if color is not None:
                z.color = color
            if brightness is not None:
                z.brightness = max(0, min(100, brightness))
            if on is not None:
                z.on = on
            self._save()

    def set_led_zone_sync(self, key: str, enabled: bool) -> None:
        log.info("set_led_zone_sync: key=%s enabled=%s", key, enabled)
        with self._lock:
            self.for_led(key).zone_sync = enabled
            self._save()

    def set_led_zone_sync_interval(self, key: str, ticks: int) -> None:
        log.info("set_led_zone_sync_interval: key=%s ticks=%d", key, ticks)
        with self._lock:
            self.for_led(key).zone_sync_interval_ticks = max(1, ticks)
            self._save()

    def set_led_zone_sync_zones(self, key: str, zones: list[bool]) -> None:
        """Persist which pages/zones participate in the carousel rotation.

        The carousel (``zone_sync``) iterates only the enabled entries of this
        mask (see ``LedEffects.next_sync_zone``).  Page-style devices never
        populate ``zones`` (their selector picks a metric page, not a colour
        zone), so this mask — not ``zones`` — is the carousel's source of truth.
        """
        log.info("set_led_zone_sync_zones: key=%s zones=%s", key, zones)
        with self._lock:
            self.for_led(key).zone_sync_zones = list(zones)
            self._save()

    def set_led_clock_24h(self, key: str, is_24h: bool) -> None:
        """Set the 12h/24h clock display format for LC2-style devices."""
        log.info("set_led_clock_24h: key=%s is_24h=%s", key, is_24h)
        with self._lock:
            self.for_led(key).clock_24h = is_24h
            self._save()

    def set_led_week_start(self, key: str, sunday_first: bool) -> None:
        """Pick week-start: ``True`` = Sunday-first, ``False`` = Monday-first."""
        log.info("set_led_week_start: key=%s sunday_first=%s",
                 key, sunday_first)
        with self._lock:
            self.for_led(key).week_sunday = sunday_first
            self._save()

    def set_led_memory_ratio(self, key: str, ratio: int) -> None:
        """DDR memory multiplier — 1, 2, or 4 (invalid values clamp to 2)."""
        clamped = ratio if ratio in (1, 2, 4) else 2
        log.info("set_led_memory_ratio: key=%s ratio=%s (clamped=%s)",
                 key, ratio, clamped)
        with self._lock:
            self.for_led(key).memory_ratio = clamped
            self._save()


    def set_hdd_enabled(self, enabled: bool) -> None:
        """Toggle HDD inclusion in sensor metrics broadcasts."""
        log.info("set_hdd_enabled: enabled=%s", enabled)
        with self._lock:
            self._app.hdd_enabled = enabled
            self._save()

    def set_background_mode(self, key: str, mode: str) -> None:
        """Pick what fills the LCD behind overlays.  ``mode`` comes from a
        UI as text, so this is where it is checked."""
        log.info("set_background_mode: key=%s mode=%s", key, mode)
        if not _is_background_mode(mode):
            raise ValueError(
                "background_mode must be "
                f"{' / '.join(repr(m) for m in get_args(BackgroundMode))}, "
                f"got {mode!r}",
            )
        with self._lock:
            self.for_device(key).background_mode = mode
            self._save()

    def set_overlay_background(
        self, key: str, color: tuple[int, int, int],
    ) -> None:
        """Set the solid-color background used when background_mode='color'."""
        log.info("set_overlay_background: key=%s color=%s", key, color)
        if (why := rgb_refusal(color)) is not None:
            raise ValueError(why)
        with self._lock:
            self.for_device(key).overlay_background = color
            self._save()

    def recent_colors(self, key: str) -> list[tuple[int, int, int]]:
        """The colour editor's recent row for *key*: newest first, padded to
        RECENT_COLOR_SLOTS with the C#'s Silver."""
        with self._lock:
            kept = list(self.for_device(key).recent_colors)
        frame_log.debug("recent_colors: key=%s kept=%d", key, len(kept))
        padding = [RECENT_COLOR_DEFAULT] * RECENT_COLOR_SLOTS
        return (kept + padding)[:RECENT_COLOR_SLOTS]

    def remember_color(self, key: str, color: tuple[int, int, int]) -> None:
        """Push *color* onto the front of *key*'s recent row, dropping the
        oldest -- ``UCXiTongXianShiBackupColorSave``'s shift register.  A
        repeat is kept, as the C# keeps it."""
        log.info("remember_color: key=%s color=%s", key, color)
        if (why := rgb_refusal(color)) is not None:
            raise ValueError(why)
        with self._lock:
            device = self.for_device(key)
            device.recent_colors = [tuple(color), *device.recent_colors][
                :RECENT_COLOR_SLOTS]
            self._save()

    # ── User overlay elements ─────────────────────────────────────────

    def add_user_overlay_element(
        self, key: str, element: OverlayElement,
    ) -> None:
        """Append a user-edited overlay element.

        Caller is responsible for ensuring ``element.id`` is unique within
        this device's list (the AddOverlayElement Command does the UUID
        generation + uniqueness check).
        """
        log.info("add_user_overlay_element: key=%s id=%s type=%s",
                 key, element.id, element.type)
        with self._lock:
            dev = self.for_device(key)
            # Adding is itself an establishment: a device with no layout of
            # its own (``None``) gains one holding this element.
            if dev.user_overlay_elements is None:
                dev.user_overlay_elements = []
            dev.user_overlay_elements.append(element)
            self._save()

    def update_user_overlay_element(
        self,
        key: str,
        element_id: str,
        **fields: object,
    ) -> OverlayElement:
        """Apply ``fields`` to the element with the given id.  Returns
        the updated element.  Raises ``KeyError`` if id is unknown."""
        log.info("update_user_overlay_element: key=%s id=%s fields=%s",
                 key, element_id, sorted(fields))
        with self._lock:
            elements = self.for_device(key).user_overlay_elements or []
            for idx, e in enumerate(elements):
                if e.id == element_id:
                    for name, value in fields.items():
                        if value is not None and hasattr(e, name):
                            setattr(e, name, value)
                    self._save()
                    return elements[idx]
            raise KeyError(f"Overlay element {element_id!r} not found")

    def delete_user_overlay_element(
        self, key: str, element_id: str,
    ) -> OverlayElement:
        """Remove the element by id and return it.

        Raises ``KeyError`` if id is unknown.
        """
        log.info("delete_user_overlay_element: key=%s id=%s", key, element_id)
        with self._lock:
            elements = self.for_device(key).user_overlay_elements or []
            for idx, e in enumerate(elements):
                if e.id == element_id:
                    removed = elements.pop(idx)
                    self._save()
                    return removed
            raise KeyError(f"Overlay element {element_id!r} not found")

    def set_user_overlay_elements(
        self, key: str, elements: list[OverlayElement],
        catalog: str | None = None,
    ) -> None:
        """Replace the user-overlay list wholesale.

        *catalog* is the theme folder the layout belongs to, given when a
        source's layout is adopted; an edit leaves the recorded one as it is.
        """
        log.info("set_user_overlay_elements: key=%s count=%d catalog=%s",
                 key, len(elements), catalog)
        with self._lock:
            dev = self.for_device(key)
            dev.user_overlay_elements = list(elements)
            if catalog is not None:
                dev.user_overlay_catalog = catalog
            self._save()

    def set_user_overlay_catalog(self, key: str, catalog: str) -> None:
        """Record which theme folder the working layer belongs to."""
        log.info("set_user_overlay_catalog: key=%s catalog=%s", key, catalog)
        with self._lock:
            self.for_device(key).user_overlay_catalog = catalog
            self._save()

    # ── Slideshow ─────────────────────────────────────────────────────

    def set_slideshow_enabled(self, key: str, enabled: bool) -> None:
        log.info("set_slideshow_enabled: key=%s enabled=%s", key, enabled)
        with self._lock:
            self.for_device(key).slideshow_enabled = enabled
            self._save()

    def configure_slideshow(
        self,
        key: str,
        *,
        themes: list[str] | None = None,
        interval_s: float | None = None,
    ) -> None:
        """Set the slideshow theme list + interval atomically."""
        log.info("configure_slideshow: key=%s themes=%s interval_s=%s",
                 key,
                 None if themes is None else len(themes), interval_s)
        with self._lock:
            s = self.for_device(key)
            if themes is not None:
                s.slideshow_themes = list(themes)
            if interval_s is not None:
                s.slideshow_interval_s = max(1.0, float(interval_s))
            self._save()

    # ── Persistence ───────────────────────────────────────────────────

    def _config_path(self) -> Path:
        log.debug("_config_path")
        return config_path(self._paths)

    def _load(self) -> None:
        """Load config from disk.  Missing/corrupt → defaults, warn only.

        The file is chosen by :func:`resolve_config_path`, which also answers
        the same question for anything OUTSIDE this class — ``trcc report``
        most of all.  It used to be decided here, inline, and the report
        answered it with a literal of its own.
        """
        path = resolve_config_path(self._paths)
        # No exists() check: the resolver has already stat-ed both candidates
        # and said which it found, and ``load_json_or_default`` returns the
        # default for a missing file.  A third stat here would re-ask a
        # question already answered twice — which is what the filesystem-I/O
        # ratchet in test_architecture_boundaries caught when this landed.
        raw = load_json_or_default(path, None)
        if not isinstance(raw, dict):
            return

        schema = raw.get("schema", 1)
        if not isinstance(schema, int):
            log.warning("_load: %s has a non-integer schema %r — treating it "
                        "as 1 (the pre-versioned shape)", path, schema)
            schema = 1
        app_data = _migrate_app(raw.get("app", {}), schema)
        with self._lock:
            for field_name, value in app_data.items():
                if hasattr(self._app, field_name):
                    setattr(self._app, field_name, value)
            for key, data in _by_canonical_key(raw.get("devices", {})).items():
                self._devices[key] = _device_settings_from_dict(
                    _migrate_device(data, schema, key),
                )
            for key, data in _by_canonical_key(
                    raw.get("led_devices", {})).items():
                self._led_devices[key] = _led_settings_from_dict(
                    _migrate_led(data, schema, key),
                )

    def _save(self) -> None:
        """Atomic write: tmp file → fsync → rename."""
        log.debug("_save")
        path = self._config_path()
        path.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "schema": _SCHEMA_VERSION,
            "app": asdict(self._app),
            "devices": {k: _device_json(v) for k, v in self._devices.items()},
            "led_devices": {k: asdict(v) for k, v in self._led_devices.items()},
        }
        tmp = path.with_suffix(".json.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, default=_json_default)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(path)
        except OSError as e:
            raise ConfigError(f"Failed to persist config to {path}: {e}") from e


# =========================================================================
# Where the state lives — the one answer, for readers outside this class too
# =========================================================================


def config_path(paths: Paths) -> Path:
    """Where Settings WRITES its state.  Always ``trcc.json``.

    Distinct from :func:`resolve_config_path` on purpose: a migration means
    the file we READ may not be the file we WRITE, and folding the two
    together would make ``_save`` write back to the superseded filename,
    stranding the user on it forever.
    """
    path = paths.config_dir() / CONFIG_FILE
    log.debug("config_path: %s", path)
    return path


def resolve_config_path(paths: Paths) -> Path:
    """The file Settings actually READS — ``trcc.json``, or the pre-cutover
    ``trcc-next.json`` when only that exists.

    Public, and that is the point.  ``trcc report`` has to name the file the
    app really loaded, and when it had to work that out for itself it got it
    wrong: it read ``config.json``, which is **legacy's** settings filename
    (``legacy/conf.py:46``).  On a clean install that printed "No settings
    file" and looked harmless; on an upgraded one the legacy file is still
    there, so every report from an upgraded user showed their PRE-CUTOVER
    settings under "## Settings" as though they were current.  Nothing caught
    it: the test that lists the sections a reporter scans for names seven of
    the eleven ``render_text`` emits, and Settings is not among them.

    Returns the primary path when neither file exists — the caller wants
    somewhere to name in "no settings at X", and defaults are what load.
    """
    path = config_path(paths)
    if path.exists():
        log.debug("resolve_config_path: %s", path)
        return path
    legacy = paths.config_dir() / _PRE_CUTOVER_CONFIG_FILE
    if legacy.exists():
        log.info("resolve_config_path: reading pre-cutover config %s; "
                 "the next save writes %s", legacy, path)
        return legacy
    log.debug("resolve_config_path: neither %s nor %s exists", path, legacy)
    return path


# =========================================================================
# JSON helpers (tuples ↔ lists, misc coercions)
# =========================================================================


def _device_json(dev: DeviceSettings) -> dict[str, Any]:
    """One device's saved form.  ``asdict`` flattens the background choice
    to its bare fields and loses which kind it is, so it is saved as its own
    ``to_json``."""
    saved = asdict(dev)
    saved["background"] = dev.background.to_json()
    log.debug("_device_json: background %s", saved["background"])
    return saved


def _json_default(obj: Any) -> Any:
    """Coerce tuples → lists (JSON has no tuple type)."""
    log.debug("_json_default: obj=%s", obj)
    if isinstance(obj, tuple):
        return list(obj)
    raise TypeError(f"{type(obj).__name__} is not JSON-serialisable")


def _require_device_key(key: str) -> None:
    """Refuse to make a settings entry under *key* unless it names a device.

    About forty Commands reach their device's settings before anything else
    looks at the key, so one sent with no device -- a window whose selection
    is still empty, ``trcc display brightness "" 50`` -- filed a default entry
    under ``''`` that every later save wrote out again.  Every entry is made
    through here, so it is refused once, for all of them.

    A well-formed key is not enough: ``dead:beef`` is shaped like a device
    and names none, and was accepted until 2026-11-13.  A known product that
    is merely unplugged still gets its entry -- it can be set up ahead.
    """
    if (why := _why_not_a_device(key)) is None:
        return
    log.warning("_require_device_key: no settings for %r -- %s", key, why)
    raise NotADeviceKey(why)


def _why_not_a_device(key: str) -> str | None:
    """Why *key* names no device TRCC drives, or None when it names one."""
    if names_a_product(key):
        why = None
    elif not is_device_key(key):
        why = f"{key!r} is not a device -- expected 'vvvv:pppp'"
    else:
        why = (f"no TRCC device has the id {key!r} -- 'trcc device list' "
               "shows the ones plugged in")
    log.debug("_why_not_a_device: %r -> %s", key, why)
    return why


def _by_canonical_key(entries: dict[str, Any]) -> dict[str, Any]:
    """Each device's saved entry under its one key spelling (#334).

    Before Commands held keys canonical, ``87AD:70DB`` typed into the API got
    an entry of its own beside ``87ad:70db`` -- settings nothing reads, so a
    brightness set through it never reached the panel.  When both exist the
    canonical one is what the panel has been using, so it wins; a lone
    non-canonical entry is kept under the canonical key.  An entry under a key
    that names no device at all (``''`` or ``dead:beef``, see
    :func:`_require_device_key`) is dropped.
    """
    merged: dict[str, Any] = {}
    for key, data in entries.items():
        if (why := _why_not_a_device(key)) is not None:
            log.warning("_by_canonical_key: dropped the settings saved under "
                        "%r -- %s", key, why)
            continue
        canonical = canonical_device_key(key)
        if canonical == key:
            merged[key] = data
        elif canonical in entries:
            log.warning("_by_canonical_key: dropped the settings saved under "
                        "%r -- %r holds this device's", key, canonical)
        elif canonical in merged:
            log.warning("_by_canonical_key: dropped the settings saved under "
                        "%r -- another spelling of %r came first", key,
                        canonical)
        else:
            log.info("_by_canonical_key: settings saved under %r now live "
                     "under %r", key, canonical)
            merged[canonical] = data
    return merged


def _migrate_device(
    data: dict[str, Any], schema: int, key: str,
) -> dict[str, Any]:
    """Bring one persisted device dict up to :data:`_SCHEMA_VERSION`.

    **v1 → v2 — the overlay working layer.**  Under v1 an empty
    ``user_overlay_elements`` meant "this device has no layout of its own" and
    the renderer fell back to the theme's; under v2 it means "the layout is
    empty, draw nothing", and no-layout is ``None``.  ``Settings._save`` writes
    every field via ``asdict``, so essentially every config on disk carries an
    empty list for a user who never touched an overlay — read at face value
    under v2 that would blank their overlay on upgrade.

    Reinterpreting it as ``None`` restores the v1 meaning exactly:
    ``LoadTheme``'s restore branch seeds a null layer from the theme, so the
    first reconnect after upgrading puts the theme's own layout in and the
    next save records it under v2.  A NON-empty list is already an established
    layout and is carried through untouched.

    Returns the dict unchanged when it is already current, so a current
    config costs one integer comparison.

    Each step is gated on the version that introduced it, NOT on "older than
    current".  The v1 step was gated on ``schema < _SCHEMA_VERSION``, so the
    LED bumps to 3 and 4 made it rewrite every released (v2) config too: an
    overlay the user had emptied read as "no layout" and the theme's elements
    came back on upgrade -- #276 again.
    """
    if schema >= _SCHEMA_VERSION:
        return data
    out = dict(data)
    if schema < 2 and out.get("user_overlay_elements") == []:
        out["user_overlay_elements"] = None
        log.info(
            "_migrate_device: %s schema %d→%d — empty overlay layer read as "
            "'no layout of its own' (v1 meaning); it will be seeded from the "
            "theme on the next restore", key, schema, _SCHEMA_VERSION,
        )
    if schema < 5:
        _fold_clock_formats(out, key)
    if schema < 6:
        _fold_visual(out, key)
    if schema < 8:
        _fold_background(out, key)
    return out


def _fold_background(data: dict[str, Any], key: str) -> None:
    """v7 -> v8: the panel's ONE background choice, from the fields that
    held it -- what the panel showed before the upgrade, it shows after."""
    def text(name: str) -> str | None:
        value = data.get(name)
        found = value if isinstance(value, str) and value else None
        log.debug("_fold_background: %s %s = %r", key, name, found)
        return found

    choice = background_choice_from_fields(
        text("background_path"), text("media_player_uri"),
        text("module_source"), text("current_theme"))
    for old in ("background_path", "media_player_uri", "module_source"):
        data.pop(old, None)
    data["background"] = choice.to_json()
    log.info("_fold_background: %s -> %s", key, choice)


def _fold_visual(data: dict[str, Any], key: str) -> None:
    """v5 -> v6: a panel's audio visual moves into the visualizer's section,
    and the panel's background source becomes that module.  A panel that
    played one keeps playing it."""
    visual = data.pop("visual", None)
    preset = data.pop("visual_preset", "")
    sliders = data.pop("visual_settings", {})
    if not isinstance(visual, str) or not visual:
        log.debug("_fold_visual: %s had no audio visual", key)
        return
    data["module_source"] = _VISUALIZER
    data.setdefault("module_settings", {})[_VISUALIZER] = {
        "visual": visual, "preset": preset if isinstance(preset, str) else "",
        "settings": dict(sliders) if isinstance(sliders, dict) else {}}
    log.info("_fold_visual: %s plays %s %r -- now the %s module's", key,
             visual, preset, _VISUALIZER)


def _migrate_app(data: Any, schema: int) -> dict[str, Any]:
    """The app-wide settings, brought up to :data:`_SCHEMA_VERSION`.  v5 ->
    v6: the audio visuals' centre picture moves into the visualizer's
    section; v6 -> v7: RGB Lighting's settings move into its own -- each
    under the same names."""
    if not isinstance(data, dict):
        return {}
    out = dict(data)
    if schema < 6:
        picture = {name: out.pop(f"visual_{name}") for name in
                   ("center", "center_shown", "center_fire")
                   if f"visual_{name}" in out}
        if picture:
            out.setdefault("module_settings", {})[_VISUALIZER] = picture
            log.info("_migrate_app: the centre picture moves to the %s module: %s",
                     _VISUALIZER, picture)
    if schema < 7:
        rgb = {name: out.pop(name) for name in _RGB_KEYS if name in out}
        if rgb:
            out.setdefault("module_settings", {}).setdefault(_RGB, {}).update(rgb)
            log.info("_migrate_app: RGB Lighting's settings move to its module: %s",
                     sorted(rgb))
    return out


def _fold_clock_formats(data: dict[str, Any], key: str) -> None:
    """v4 -> v5: a device's time/date format moves onto its clock elements.

    Up to v4 the render drew EVERY time element in the device's
    ``time_format`` and every date element with no pattern of its own, or
    the default one, in its ``date_format``.  Only a DELIBERATE choice is
    written in, so the panel looks the same after the upgrade: a device
    left at the defaults keeps each element's own format, which is what the
    C# draws.  A ``%I:%M`` a gui click saved before 12h meant ``hh:mm tt``
    gets its AM/PM.
    """
    from ._clock import _translate_date_pattern

    time_fmt = data.pop("time_format", "24h")
    date_pattern = _translate_date_pattern(data.pop("date_format", "yyyy/MM/dd"))
    elements = data.get("user_overlay_elements")
    if not isinstance(elements, list):
        return
    changed = 0
    for e in elements:
        if not isinstance(e, dict) or e.get("type") != "clock":
            continue
        fmt = str(e.get("format", ""))
        new = fmt
        if e.get("source") == "time" and (time_fmt == "12h" or fmt == "%I:%M"):
            new = TIME_FORMATS[1]
        elif (e.get("source") == "date" and date_pattern != DATE_FORMATS[0]
                and ("%" not in fmt or fmt == DATE_FORMATS[0])):
            new = date_pattern
        changed += new != fmt
        e["format"] = new
    log.info("_fold_clock_formats: %s time=%s date=%r -> %d clock element(s) "
             "rewritten", key, time_fmt, date_pattern, changed)


def _migrate_led(data: dict[str, Any], schema: int, key: str) -> dict[str, Any]:
    """Bring one persisted LED device dict up to :data:`_SCHEMA_VERSION`.

    **v3 → v4 — the selection is the mask alone.**  A page-style cooler with
    the carousel off showed its stored ``selected_zone``; the mask becomes that
    page, so it shows the same page.  With the carousel on the mask is already
    what rotates, and a multi-zone cooler never read ``selected_zone``.

    **v2 → v3 — a multi-zone device is driven by its zones alone.**  Up to v2
    the render multiplied a PA120/LF10's zones by the global brightness and
    switched them all off with the global switch; from v3 it uses the zones
    only, as FormLED does.  Folding the global values into each zone keeps the
    device showing what it showed: brightness is a whole percent, so a colour
    can move by up to 2 of 255 (measured over every pair; truncating instead
    of rounding reached 3).  A device without zones is not multi-zone, and
    unchanged.
    """
    zones: list[Any] = data["zones"] if isinstance(data.get("zones"), list) else []
    zoned = bool(zones)
    out = dict(data)
    if schema < 3 and zoned:
        brightness = data.get("brightness", 65)
        on = data.get("global_on", True)
        out["zones"] = [
            {**z, "brightness": round(z.get("brightness", 65) * brightness / 100),
             "on": bool(z.get("on", True) and on)}
            for z in zones if isinstance(z, dict)
        ]
        log.info("_migrate_led: %s schema %d→3 — folded global brightness %s%% "
                 "and switch %s into %d zone(s)", key, schema, brightness,
                 "on" if on else "off", len(out["zones"]))
    if schema < 4 and not zoned and not data.get("zone_sync"):
        page = data.get("selected_zone", 0)
        mask = data.get("zone_sync_zones") or []
        out["zone_sync_zones"] = one_hot(page, max(len(mask), page + 1))
        log.info("_migrate_led: %s schema %d→4 — page %d is now the mask %s",
                 key, schema, page, out["zone_sync_zones"])
    return out


def _snapshot(s: DeviceSettings) -> OrientationState:
    """The active folder's values, as a slot keeps them."""
    log.debug("_snapshot: theme=%s brightness=%s", s.current_theme, s.brightness)
    return OrientationState(
        **{name: _copied(getattr(s, name)) for name in _PER_FOLDER})


def _copied(value: Any) -> Any:
    """A list is copied, so a folder's slot never aliases the live field."""
    log.debug("_copied: %s", type(value).__name__)
    return list(value) if isinstance(value, list) else value


def _orientation_state_from_dict(data: dict[str, Any]) -> OrientationState:
    """One saved folder's values, tolerant of extras (a later release's)."""
    log.debug("_orientation_state_from_dict: data=%s", data)
    known = {k: v for k, v in data.items() if k in _PER_FOLDER}
    return replace(OrientationState(), **known)


# ── Fields JSON cannot round-trip, converted back by name ──────────────────

#: A converter's answer for a value that cannot stand: drop it, so the field
#: takes its default.
_DROP = object()


def _tuple_of(size: int,
              item: Callable[[Any], Any] | None = None) -> Callable[[Any], Any]:
    """JSON gives a list where the field holds a tuple of *size*."""
    def convert(value: Any) -> Any:
        log.debug("_tuple_of(%d): %r", size, value)
        if isinstance(value, list) and len(value) == size:
            return tuple(item(v) for v in value) if item else tuple(value)
        return value
    return convert


def _led_mode(value: int) -> LEDMode | None:
    """A saved LED mode -- the retired OpenRGB one (6) as STATIC: OpenRGB is
    automatic now, so the cooler loses nothing (#160, #333); an unknown one
    None, and the field's default stands."""
    if value == RETIRED_OPENRGB_MODE:
        log.info("_led_mode: the retired OpenRGB mode -> STATIC (OpenRGB is "
                 "automatic now)")
        return LEDMode.STATIC
    try:
        return LEDMode(value)
    except ValueError:
        log.warning("_led_mode: unknown saved mode %r -- the default stands", value)
        return None


def _rgb_list(value: Any) -> Any:
    """``[[r, g, b], ...]`` -> a list of tuples; a malformed row is dropped."""
    log.debug("_rgb_list: %r", value)
    return rgb_rows(value) if isinstance(value, list) else _DROP


def _fit_mode(value: Any) -> Any:
    """The enum from its string; an unknown one falls back to the default."""
    log.debug("_fit_mode: %r", value)
    if not isinstance(value, str):
        return value
    try:
        return FitMode(value)
    except ValueError:
        return _DROP


def _screencast_region(value: Any) -> Any:
    """``[x, y, w, h, audio]`` -> ``(x, y, w, h, bool(audio))``."""
    log.debug("_screencast_region: %r", value)
    if isinstance(value, list) and len(value) == 5:
        return (*value[:4], bool(value[4]))
    return value


def _inset(value: Any) -> Any:
    """``{"module", "corner", "size", "over_metrics"}`` -> ``InsetChoice``;
    a box saved before ``over_metrics`` existed sits under the metrics, as it
    did.  Anything unreadable is no box, never a failed load."""
    log.debug("_inset: %r", value)
    if value is None:
        return None
    try:
        return InsetChoice(module=str(value["module"]),
                           corner=InsetCorner(value["corner"]),
                           size=InsetSize(value["size"]),
                           over_metrics=bool(value.get("over_metrics", False)))
    except (KeyError, TypeError, ValueError) as e:
        log.warning("_inset: %r unreadable (%s) -- no box", value, e)
        return _DROP


def _overlay_elements(value: Any) -> Any:
    log.debug("_overlay_elements: %d", len(value) if isinstance(value, list) else -1)
    if not isinstance(value, list):
        return value
    return [OverlayElement.from_dict(d) if isinstance(d, dict) else d
            for d in value]


def _orientation_state(value: Any) -> Any:
    log.debug("_orientation_state: %s", type(value).__name__)
    return _orientation_state_from_dict(value) if isinstance(value, dict) else value


def _orientation_slots(value: Any) -> Any:
    log.debug("_orientation_slots: %s", type(value).__name__)
    if not isinstance(value, dict):
        return value
    return {str(folder): _orientation_state_from_dict(state)
            for folder, state in value.items() if isinstance(state, dict)}


#: How each such field comes back -- by name, one row each, so a new tuple,
#: enum or dataclass field is a row here.  A tuple field with no row stays a
#: list and compares unequal to the tuple a Command writes.
def _sections(value: Any) -> Any:
    """Each module's settings section, by key -- a section that is not an
    object is dropped, and so is the whole field when it is not one."""
    if not isinstance(value, dict):
        log.debug("_sections: not an object (%s) -- dropped", type(value).__name__)
        return _DROP
    log.debug("_sections: %s", sorted(map(str, value)))
    return {k: dict(v) for k, v in value.items()
            if isinstance(k, str) and isinstance(v, dict)}


_FROM_JSON: dict[str, Callable[[Any], Any]] = {
    "mask_position": _tuple_of(2),
    "fit_mode": _fit_mode,
    "overlay_background": _tuple_of(3),
    "recent_colors": _rgb_list,
    "screencast_region": _screencast_region,
    "inset": _inset,
    "screencast_rect": _tuple_of(4, int),
    "user_overlay_elements": _overlay_elements,
    "entered_with": _orientation_state,
    "orientation_slots": _orientation_slots,
    "module_settings": _sections,
    "background": BackgroundChoice.from_json,
}


def _device_settings_from_dict(data: dict[str, Any]) -> DeviceSettings:
    """Build DeviceSettings from a parsed JSON dict, tolerant of extras."""
    log.debug("_device_settings_from_dict: data=%s", data)
    kwargs: dict[str, Any] = {}
    for name, value in data.items():
        if name not in DeviceSettings.__dataclass_fields__:
            continue
        convert = _FROM_JSON.get(name)
        if (value := convert(value) if convert else value) is not _DROP:
            kwargs[name] = value
    return DeviceSettings(**kwargs)


def _led_zone_from_dict(data: dict[str, Any]) -> LedZoneSettings:
    """Build one LedZoneSettings from a parsed JSON dict."""
    log.debug("_led_zone_from_dict: data=%s", data)
    kwargs: dict[str, Any] = {}
    valid = set(LedZoneSettings.__dataclass_fields__)
    for k, v in data.items():
        if k in valid:
            kwargs[k] = v
    if "mode" in kwargs and isinstance(kwargs["mode"], int):
        kwargs["mode"] = _led_mode(kwargs["mode"])
        if kwargs["mode"] is None:
            kwargs.pop("mode")
    if isinstance(kwargs.get("color"), list) and len(kwargs["color"]) == 3:
        kwargs["color"] = tuple(kwargs["color"])
    return LedZoneSettings(**kwargs)


def _led_settings_from_dict(data: dict[str, Any]) -> LedDeviceSettings:
    """Build LedDeviceSettings from a parsed JSON dict, tolerant of extras."""
    log.debug("_led_settings_from_dict: data=%s", data)
    kwargs: dict[str, Any] = {}
    valid = set(LedDeviceSettings.__dataclass_fields__)
    for k, v in data.items():
        if k in valid:
            kwargs[k] = v
    # ``test_mode`` is a momentary diagnostic (cycles reference colours on the
    # LEDs), never a saved preference.  A True flag left on disk by a past CLI /
    # smoke run (``EnableLedTestMode``) would otherwise be restored on every
    # summon and paint the PAGE-style panels near-black on load — the ZONE styles
    # escape only because ``tick_multi_zone`` ignores the flag.  Always start a
    # session with test mode off; a live in-session toggle still works.
    kwargs.pop("test_mode", None)
    # Mode enum from its int value
    if "mode" in kwargs and isinstance(kwargs["mode"], int):
        kwargs["mode"] = _led_mode(kwargs["mode"])
        if kwargs["mode"] is None:
            kwargs.pop("mode")
    # Color tuple restoration
    if isinstance(kwargs.get("color"), list) and len(kwargs["color"]) == 3:
        kwargs["color"] = tuple(kwargs["color"])
    # memory_ratio is the DDR multiplier (1/2/4).  Pre-cutover configs may
    # have saved a bool (the old percent/GB toggle) — bool or any out-of-set
    # value coerces to the default 2.  ``isinstance(.., bool)`` first because
    # ``True in (1, 2, 4)`` is True in Python.
    if "memory_ratio" in kwargs:
        mr = kwargs["memory_ratio"]
        if isinstance(mr, bool) or mr not in (1, 2, 4):
            kwargs["memory_ratio"] = 2
    # Zones (each is its own dataclass)
    if isinstance(kwargs.get("zones"), list):
        kwargs["zones"] = [_led_zone_from_dict(z) for z in kwargs["zones"]
                           if isinstance(z, dict)]
    return LedDeviceSettings(**kwargs)


# Silence ruff "field imported but not used" when this module grows
_ = field
