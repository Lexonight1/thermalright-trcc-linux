"""Debug report bundle — text dump a reporter pastes into a GitHub issue.

Replaces legacy ``DebugReport`` (lines 1343+ of diagnostics.py) with a
focused, copy-paste-friendly format:

* platform identity (distro, Python, install method)
* path table (config / data / log / user content)
* detected USB devices (vid:pid + product names from registry)
* sensor enumeration snapshot (sensor_id + label + current value)
* persisted Settings (trcc.json contents)
* health check report
* action history (INFO and above, scanned from the WHOLE log)
* log tail (last 1000 lines, every level)

The log is carried two ways on purpose.  Every function here logs, so a
single rendered frame costs ~43 DEBUG lines — a recency-selected tail
remembers about twenty frames, and the reporter's actual actions have
usually scrolled out of it by the time they run the report.  The action
history selects by significance instead and reaches back through the file.

All sections degrade gracefully — if devices can't enumerate, that
section just says "scan failed: <reason>" rather than aborting the
whole report.  Reporters always get *something* useful to attach.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import platform as py_platform
import re
import sys
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...core._safe import shown_address
from ...core.errors import HandshakeError, TransportError
from ...core.logs import per_frame
from ...core.models import DeviceInfo, Kind, ModuleInfo, ProductInfo, format_device_key
from ...core.ports import Paths, Platform
from ...core.registry import find_product
from ...core.variants import get_variant_override
from ...services.settings import resolve_config_path
from ..device import DEVICES
from ..infra.logging import OwnLines, log_chain, log_problems, tail_log, tail_log_actions
from .health import HealthReport, run_health_checks
from .install import InstallInfo, collect_install_info

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)

# The lines that say HOW each device was reached, not only that it answered:
# which transport opened, what the App chose for a quirked panel, what the
# streaming probe heard, the endpoints, and the handshake itself.  Scraped from
# the FULL log, because a connect is the oldest thing in a session and the
# tail has long dropped it (#343: the report said "handshake OK" and nothing
# about the path, so a blank panel could not be told from a working one).
# Every phrase must still be in a log message under src/ -- gated by
# tests/test_diagnostics.py, so a reworded message cannot drop out silently.
_CONNECT_LOG_MARKERS = (
    "handshake OK",                          # every wire: what the panel said
    ".open_transport: wire=",                # which transport the OS opened
    "quirk_transport=",                      # the App's attach, per try
    "trying the ordinary transport first",
    "retrying on HID output reports",
    "ordinary transport failed",
    "streaming probe",                       # firmware-4.07 probe memory
    "streaming-firmware connect",
    "no streaming handshake reply",
    "volunteered nothing",
    "streaming connect OK",
    "Endpoints detected:",
)


@dataclass(frozen=True, slots=True)
class DebugReport:
    """Structured debug report — render via ``render_text`` for issue paste."""
    timestamp: str
    platform_info: dict[str, str]
    paths: dict[str, str]
    install: InstallInfo | None = None
    devices: list[dict[str, str]] = field(default_factory=list)
    devices_error: str = ""
    modules: list[ModuleInfo] = field(default_factory=list)
    modules_error: str = ""
    sensors: list[dict[str, str]] = field(default_factory=list)
    sensors_error: str = ""
    powercap: list[dict[str, str]] = field(default_factory=list)
    settings_json: str = ""
    settings_error: str = ""
    state_files: dict[str, str] = field(default_factory=dict)
    health: HealthReport = field(default_factory=HealthReport)
    log_tail: list[str] = field(default_factory=list)
    log_actions: list[str] = field(default_factory=list)
    log_problems: list[str] = field(default_factory=list)
    connect_log: list[str] = field(default_factory=list)

    def render_text(self) -> str:
        """Render the report as a single string for clipboard/file output."""
        log.info("render_text: called")
        sections: list[str] = []
        sections.append(_header(self.timestamp))
        # Install first: every other section is worthless if this is not the
        # trcc the reporter thinks they are running.
        sections.append(_render_install(self.install))
        sections.append(_render_kv("Platform", self.platform_info))
        sections.append(_render_kv("Paths", self.paths))
        sections.append(_render_devices(self.devices, self.devices_error))
        connect = _render_connect_log(self.connect_log)
        if connect:
            sections.append(connect)
        sections.append(_render_modules(self.modules, self.modules_error))
        sections.append(_render_sensors(self.sensors, self.sensors_error))
        sections.append(_render_powercap(self.powercap))
        sections.append(_render_settings(self.settings_json, self.settings_error))
        sections.append(_render_state_files(self.state_files))
        sections.append(_render_health(self.health))
        # What went wrong, with what led up to it, before everything else in
        # the log: it is what a report is read for.  Then the narrative --
        # what the reporter DID reaches back through the whole log -- and the
        # raw tail, only the last moments.
        sections.append(_render_log_problems(self.log_problems))
        sections.append(_render_log_actions(self.log_actions))
        sections.append(_render_log_tail(self.log_tail))
        return "\n\n".join(sections) + "\n"


# =========================================================================
# Builder
# =========================================================================


def build_debug_report(
    platform: Platform,
    *,
    settings_path: Path | None = None,
    log_tail_lines: int = 1000,
    log_action_lines: int = 500,
    held: Mapping[str, Mapping[str, str]] | None = None,
    probe: bool = True,
    modules: Sequence[ModuleInfo] = (),
    modules_error: str = "",
) -> DebugReport:
    """Collect every section into a DebugReport.

    *held* and *probe*: see :func:`_collect_devices`.  *modules* and
    *modules_error*: what the App that runs them said, gathered by the caller
    -- this collects nothing of them itself.
    """
    log.info("build_debug_report: gathering sections "
             "(log_tail=%d actions=%d)", log_tail_lines, log_action_lines)
    # From here on this process logs about reading the log; every log
    # section leaves those lines out (#330: 688 of 694).
    own = OwnLines.from_now()
    timestamp = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    # Best-effort like every other collector: a report from a broken install is
    # exactly when this matters, so it must degrade to "(unavailable)" rather
    # than abort the report that would have explained the breakage.
    try:
        install = collect_install_info()
    except Exception as e:
        log.exception("build_debug_report: install info failed: %s", e)
        install = None

    info = _collect_platform_info(platform)
    path_table = _collect_paths(platform)
    devices, devices_err = _collect_devices(platform, held=held, probe=probe)
    sensors, sensors_err = _collect_sensors(platform)
    powercap = _collect_powercap()
    live_settings = settings_path or resolve_config_path(platform.paths())
    settings_text, settings_err = _read_settings_file(live_settings)
    # The settings first: what they hide is then kept out of every line below.
    public = _PublicEyes(modules)
    if settings_text:
        settings_text = public.settings(settings_text)
    state_files = {name: public.shown(body) for name, body in
                   _collect_state_files(platform.paths(), live_settings).items()}
    health = run_health_checks(platform, modules=modules)
    log_path = platform.paths().log_file()
    log_lines = public.lines(tail_log(log_path, n_lines=log_tail_lines, skip=own))
    action_lines = public.lines(
        tail_log_actions(log_path, n_lines=log_action_lines, skip=own))
    problem_lines = public.lines(log_problems(log_path, skip=own))
    connect_log = public.lines(_scrape_connect_lines(log_path))

    return DebugReport(
        timestamp=timestamp,
        platform_info=info,
        paths=path_table,
        install=install,
        devices=devices,
        devices_error=devices_err,
        modules=list(modules),
        modules_error=modules_error,
        sensors=sensors,
        sensors_error=sensors_err,
        powercap=powercap,
        settings_json=settings_text,
        state_files=state_files,
        settings_error=settings_err,
        health=health,
        log_tail=log_lines,
        log_actions=action_lines,
        log_problems=problem_lines,
        connect_log=connect_log,
    )


def write_debug_report(report: DebugReport, output_path: Path) -> Path:
    """Render *report* to *output_path*.  Returns the path."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report.render_text(), encoding="utf-8")
    log.info("write_debug_report: wrote %s", output_path)
    return output_path


# =========================================================================
# Collectors — each one tolerates failure rather than aborting the report
# =========================================================================


def _collect_platform_info(platform: Platform) -> dict[str, str]:
    log.debug("_collect_platform_info: called")
    # Version / path / installer live in the Install section, which owns the
    # "which trcc is this?" question in one place — see _render_install.
    return {
        "distro": platform.distro_name(),
        "python_impl": py_platform.python_implementation(),
        "machine": py_platform.machine(),
        "system": py_platform.system(),
        "release": py_platform.release(),
    }


def _collect_paths(platform: Platform) -> dict[str, str]:
    log.debug("_collect_paths: called")
    paths = platform.paths()
    return {
        "config_dir": str(paths.config_dir()),
        "data_dir": str(paths.data_dir()),
        "user_content_dir": str(paths.user_content_dir()),
        "log_file": str(paths.log_file()),
    }


def _collect_devices(
    platform: Platform,
    held: Mapping[str, Mapping[str, str]] | None = None,
    probe: bool = True,
) -> tuple[list[dict[str, str]], str]:
    """Scan + enrich with product-registry metadata; return (rows, error).

    *held* maps a device key to the handshake the running App reported for
    it: that device is never probed, because a probe is a second handle on a
    panel the App is driving.  *probe* False probes nothing at all -- what
    the caller asks for when an App is running but did not answer, since it
    may still hold every panel.
    """
    held = held or {}
    log.debug("_collect_devices: held=%s probe=%s", sorted(held), probe)
    try:
        infos = platform.scan_devices()
    except (OSError, RuntimeError) as e:
        return [], f"{type(e).__name__}: {e}"
    rows: list[dict[str, str]] = []
    for info in infos:
        product = find_product(info.vid, info.pid)
        row = {
            "key": info.key,
            "vid": f"{info.vid:04x}",
            "pid": f"{info.pid:04x}",
            "product": product.product if product else "(unregistered)",
            "vendor": product.vendor if product else "(unregistered)",
            "wire": product.wire.value if product else "(unknown)",
            # FIRMWARE REVISION.  Quirks are keyed on (vid, pid, bcdDevice)
            # (#228), so this is load-bearing for which code path a panel
            # takes -- and it was visible only in the rotating log tail, which
            # a report can roll past.  #284 is why it moved here: two units
            # with the SAME vid:pid and a byte-identical handshake
            # (PM=11 SUB=5 fbl=224 854x480) behaved oppositely, one showing
            # images and one never leaving its factory logo.  The reporter
            # matched the working setup exactly -- same recipe, same version
            # -- and still got nothing, so the only remaining discriminator
            # is the firmware revision, and the report did not print it.
            "bcd": f"0x{info.bcd_device:04x}" if info.bcd_device else "(none)",
            "serial": info.serial or "(none)",
        }
        # USB runtime power. Without it, a SUSPENDED panel and a dead one look
        # identical in every log we have (#150) -- and remote_wakeup explains
        # why two panels of the same product behave differently: one that
        # cannot wake the host is never autosuspended at all.
        power = platform.usb_power_state(info.vid, info.pid, info.unit)
        if power is not None:
            row["power"] = (
                f"control={power.control} status={power.runtime_status} "
                f"remote_wakeup={'yes' if power.supports_remote_wakeup else 'no'}"
                + (f" suspended_for={power.suspended_time_ms}ms"
                   if power.suspended_time_ms else "")
            )
        # Capture the live handshake so the report always carries the exact
        # PM / SUB / fbl / resolution — the bytes that decide a panel's
        # geometry.  Without this the report only has them if the connect-time
        # log line survived in the tail, which on a long session it never does.
        if product is not None:
            handshake = _device_handshake(platform, product, info,
                                          held, probe)
            if handshake is not None:
                row.update({f"hs_{k}": v for k, v in handshake.items()})
                row["product"] = _identified_name(info, product, handshake)
        rows.append(row)
    return rows, ""


def _device_handshake(
    platform: Platform, product: ProductInfo, info: DeviceInfo,
    held: Mapping[str, Mapping[str, str]], probe: bool,
) -> dict[str, str] | None:
    """The App's answer for a panel it holds, else a live probe if allowed."""
    if (from_app := held.get(info.key)) is not None:
        log.info("_device_handshake: %s held by the running App — its "
                 "handshake, no second probe", info.key)
        return dict(from_app)
    if not probe:
        log.info("_device_handshake: %s not probed — a running App did not "
                 "answer and may hold it", info.key)
        return None
    return _probe_handshake(platform, product, info.unit)


def _identified_name(info: DeviceInfo, product: ProductInfo,
                     handshake: dict[str, str]) -> str:
    """The cooler the handshake names, with the catalog's guess beside it.

    One USB id covers many coolers, so the catalog name is often wrong -- the
    report printed "GrandVision 360 AIO" directly above its own probe line
    ``handshake: PM=4 SUB=5``, which identifies a Peerless Vision 360 (#272).
    Resolved exactly as ConnectDevice resolves it: the variant override.
    """
    override = get_variant_override(info.vid, info.pid,
                                    int(handshake["pm"]), int(handshake["sub"]))
    name = override.display_name if override is not None else ""
    log.info("_identified_name: %s pm=%s sub=%s -> %r", info.key,
             handshake["pm"], handshake["sub"], name or product.product)
    return f"{name} (catalog: {product.product})" if name else product.product


def _probe_handshake(
    platform: Platform, product: ProductInfo, unit: str = "",
) -> dict[str, str] | None:
    """Connect the device, capture its handshake bytes, then disconnect.

    The device's PM / SUB / fbl / resolution decide its whole geometry, yet the
    report otherwise loses them: the handshake fires once at connect (startup)
    and its log line scrolls out of the tail on any real session.  A fresh live
    probe captures the exact bytes every time — this is what lets us map a new
    panel (e.g. the shared ``87ad:70db`` controller) without asking the reporter
    for a byte their report can't produce.

    Returns None — the caller falls back to the log scrape — when the device
    can't be probed: an LED segment display (no frame handshake), the GUI /
    daemon already holds the device (busy), a permission error, or a handshake
    failure.  A diagnostic must never abort the report, so every failure is
    swallowed into the fallback.
    """
    key = format_device_key(product.vid, product.pid, unit)
    log.info("_probe_handshake: %s wire=%s", key, product.wire.value)
    if product.kind is not Kind.LCD:
        log.info("_probe_handshake: %s is %s, not LCD — no frame handshake",
                 key, product.kind.value)
        return None
    device = None
    try:
        cls = DEVICES[product.wire]
        # The unit's OWN port: unit-less, both of two identical coolers
        # probed the first one and the report showed one panel twice (#287).
        transport = platform.open_transport(product.wire, product.vid,
                                            product.pid, unit=unit)
        device = cls(product, transport)
        result = device.connect()
    except (OSError, HandshakeError, TransportError, RuntimeError) as e:
        log.info("_probe_handshake: %s probe failed (%s: %s) — scraping log",
                 key, type(e).__name__, e)
        return None
    finally:
        if device is not None:
            with contextlib.suppress(OSError, TransportError, RuntimeError):
                device.disconnect()
    handshake = {
        "pm": str(result.pm_byte),
        "sub": str(result.sub_byte),
        "fbl": str(result.fbl) if result.fbl is not None else "?",
        "resolution": f"{result.resolution[0]}x{result.resolution[1]}",
        # The first 64 bytes, as the report's label says: a Windows poll keeps
        # its whole 57,600-byte reply, which printed as 113 KB of hex.
        "raw": result.raw_response[:64].hex(),
    }
    log.info("_probe_handshake: %s → PM=%s SUB=%s fbl=%s resolution=%s",
             key, handshake["pm"], handshake["sub"], handshake["fbl"],
             handshake["resolution"])
    return handshake


def _scrape_connect_lines(log_path: Path, keep: int = 30) -> list[str]:
    """The most recent connect-path lines from the FULL log (not the tail).

    Each connect logs ~6-8 of them (``_CONNECT_LOG_MARKERS``): the transport,
    the App's choice for a quirked panel, the streaming probe, the endpoints
    and the handshake.  When a live probe can't run (the App holds the
    device) they are the only record of how the panel was reached -- and they
    are earlier than the tail window.  Scans the whole rotation set keeping
    only the last *keep* matches, so it stays memory-bounded even on a large
    log; 30 is the last few connects, retries included.

    "Full log" means the CHAIN, not the live segment.  Reaching further back
    than the tail is this function's entire purpose, and a rollover defeated it
    exactly as it defeated the tail — the handshake it exists to recover is the
    oldest line in a session, so it is the first one a rotation moves out of
    the file this used to read.
    """
    log.debug("_scrape_connect_lines: %s (keep=%d)", log_path, keep)
    recent: deque[str] = deque(maxlen=keep)
    for segment in log_chain(log_path):
        try:
            with segment.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if any(m in line for m in _CONNECT_LOG_MARKERS):
                        recent.append(line.rstrip("\n"))
        except OSError as e:
            log.debug("_scrape_connect_lines: read failed on %s: %s",
                      segment, e)
    log.debug("_scrape_connect_lines: found %d line(s)", len(recent))
    return list(recent)


def _collect_sensors(
    platform: Platform,
) -> tuple[list[dict[str, str]], str]:
    log.debug("_collect_sensors: called")
    try:
        enum = platform.sensors()
        descriptors = enum.discover()
        readings = enum.read_all()
        # STATIC — which keys no backend here can read at all.  This is the
        # whole reason a bare "—" was not enough: it read the same whether the
        # host has no such sensor, the read came back empty this tick, or the
        # read raised.  Only the first is a permanent property of the machine,
        # and it is the one a reporter needs us to stop investigating.
        unsupported = enum.unsupported()
    except (OSError, RuntimeError) as e:
        return [], f"{type(e).__name__}: {e}"
    rows: list[dict[str, str]] = []
    for desc in descriptors:
        value = readings.get(desc.sensor_id)
        if value is not None:
            shown = f"{value:.2f} {desc.unit}"
        elif desc.sensor_id in unsupported:
            shown = "— (no such sensor on this host)"
        else:
            shown = "—"
        rows.append({
            "sensor_id": desc.sensor_id,
            "label": desc.label,
            "category": desc.category,
            "value": shown,
        })
    log.debug("_collect_sensors: %d row(s), %d unsupported",
              len(rows), len(unsupported))
    return rows, ""


def _collect_powercap() -> list[dict[str, str]]:
    """Probe the powercap RAPL nodes that CPU package power comes from (#194).

    Answers the two questions a bare ``cpu:power = —`` can't: does the
    ``intel-rapl:*`` node exist at all (``intel_rapl_msr`` loaded?), and is
    its ``energy_uj`` counter readable by us (root-only since CVE-2020-8694?).
    Linux-only; other OSes get no rows (the section renders as N/A).
    """
    log.debug("_collect_powercap: called")
    if sys.platform != "linux":
        return []
    root = Path("/sys/class/powercap")
    rows: list[dict[str, str]] = []
    try:
        domains = sorted(root.glob("intel-rapl:*"))
    except OSError as e:
        log.debug("_collect_powercap: glob failed: %s", e)
        return []
    for domain in domains:
        # Top-level package domains only (intel-rapl:N), not subdomains.
        if ":" in domain.name.split("intel-rapl:")[1]:
            continue
        try:
            name = (domain / "name").read_text(encoding="utf-8").strip() \
                if (domain / "name").is_file() else "?"
            energy = domain / "energy_uj"
            if not energy.exists():
                readable = "no energy_uj"
            else:
                mode = energy.stat().st_mode & 0o777
                ok = os.access(energy, os.R_OK)
                readable = f"{'readable' if ok else 'ROOT-ONLY'} ({mode:#o})"
        except OSError as e:
            # A diagnostic must never abort the report — note the probe error.
            name, readable = "?", f"probe error: {type(e).__name__}"
        rows.append({"domain": domain.name, "name": name, "energy_uj": readable})
    return rows


#: Per-file cap for the state dump.  Generous — the largest of these today is
#: the sensor layout at ~3 KB — but a report must not become unpasteable
#: because one file grew unbounded.
_STATE_FILE_MAX_CHARS = 8192


def _collect_state_files(paths: Paths, settings_path: Path) -> dict[str, str]:
    """Every OTHER ``*.json`` the app keeps beside its settings.

    DISCOVERED, not enumerated.  The report used to carry exactly one of the
    four state files in ``config_dir`` and named it with a literal, so the
    other three were invisible to every diagnosis we have ever done — and the
    one it named was the wrong file.  A glob cannot be out of date, and a state
    file added next year shows up in reports without anyone remembering this
    function exists.

    Worth having, concretely: ``system_config.json`` IS the sensor-dashboard
    layout, so "my temps don't show" is answered by it; ``led_probe_cache.json``
    is what a second launch trusts INSTEAD of a handshake, because the LED
    firmware answers only once per power cycle, so a stale entry explains a
    device coming up as the wrong model.

    The settings file is excluded — it has its own section.
    """
    log.debug("_collect_state_files: scanning %s", paths.config_dir())
    out: dict[str, str] = {}
    try:
        found = sorted(paths.config_dir().glob("*.json"))
    except OSError as e:
        log.warning("_collect_state_files: cannot list %s: %s",
                    paths.config_dir(), e)
        return out
    for path in found:
        if path == settings_path:
            continue
        text, err = _read_settings_file(path)
        body = err if (err and not text) else text
        if len(body) > _STATE_FILE_MAX_CHARS:
            body = (body[:_STATE_FILE_MAX_CHARS]
                    + f"\n… truncated at {_STATE_FILE_MAX_CHARS} chars "
                      f"({len(text)} total)")
        out[path.name] = body
        log.debug("_collect_state_files: + %s (%d chars)", path.name, len(body))
    return out


def _read_settings_file(path: Path) -> tuple[str, str]:
    log.debug("_read_settings_file: path=%s", path)
    if not path.is_file():
        return "", f"No settings file at {path}"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return "", f"Cannot read {path}: {e}"
    # Re-pretty-print so the report is consistent regardless of how the
    # file was written.  Fall back to raw text if it's not JSON.
    try:
        parsed = json.loads(text)
        return json.dumps(parsed, indent=2, ensure_ascii=False), ""
    except json.JSONDecodeError:
        return text, "(file is not valid JSON)"


_HIDDEN = "<hidden>"
#: A hidden value shorter than this is not searched for in the lines: "US" or
#: "F" stands in a thousand of them that say nothing of the user.
_SHORTEST_SEARCHED = 4


class _PublicEyes:
    """What a report may show of the user's own: it is posted in a public issue.

    Settings: a module's ``private_settings`` read ``<hidden>`` -- every value
    of a module the App did not list, since nothing says which of them are
    private -- and an address reads as ``shown_address`` gives it (a camera's
    password is in one).  Log lines and state files: the same addresses, and
    none of the declared private values -- a line an older TRCC wrote, or a
    module's own, may still hold them.  An unlisted module's values are not
    searched for: they are mostly plain words ("load"), and a report from an
    App that does not answer needs its log readable.
    """

    def __init__(self, modules: Sequence[ModuleInfo]) -> None:
        self._private = {m.key: frozenset(m.private_settings) for m in modules}
        self._hidden: set[str] = set()
        log.debug("_PublicEyes: private settings %s",
                  {key: sorted(keys) for key, keys in self._private.items() if keys})

    def settings(self, text: str) -> str:
        """The settings file's *text* with what is private hidden."""
        try:
            parsed = json.loads(text)
        except ValueError as e:
            log.warning("_PublicEyes.settings: not JSON (%s) -- not shown", e)
            return (f"(not shown: {len(text)} characters that are not JSON ({e}), "
                    "so what is private in them cannot be told)")
        public = json.dumps(self._public(parsed), indent=2, ensure_ascii=False)
        log.debug("_PublicEyes.settings: %d value(s) hidden", len(self._hidden))
        return public

    def lines(self, lines: list[str]) -> list[str]:
        log.debug("_PublicEyes.lines: %d line(s)", len(lines))
        return [self.shown(line) for line in lines]

    def shown(self, text: str) -> str:
        """*text* with each address as it may be shown, and no hidden value."""
        frame_log.debug("_PublicEyes.shown: %d character(s)", len(text))
        text = shown_address(text)
        for value in sorted(self._hidden, key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", _HIDDEN, text)
        return text

    def _public(self, node: Any, key: str = "") -> Any:
        frame_log.debug("_PublicEyes._public: %s", key)
        if isinstance(node, dict) and key == "module_settings":
            return {module: self._section(module, section)
                    for module, section in node.items()}
        if isinstance(node, dict):
            return {k: self._public(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [self._public(v) for v in node]
        return self.shown(node) if isinstance(node, str) else node

    def _section(self, module: str, section: Any) -> Any:
        """One module's settings: its private keys' values hidden, or every
        value when the App did not list it."""
        if not isinstance(section, dict):
            log.debug("_PublicEyes._section: %s is not an object", module)
            return _HIDDEN
        if module not in self._private:
            log.debug("_PublicEyes._section: %s is not listed -- every value hidden",
                      module)
            return dict.fromkeys(section, _HIDDEN)
        private = self._private[module] & set(section)
        log.debug("_PublicEyes._section: %s hides %s", module, sorted(private))
        for name in private:
            self._remember(section[name])
        return {k: _HIDDEN if k in private else self._public(v, k)
                for k, v in section.items()}

    def _remember(self, value: Any) -> None:
        """Each word and number in a hidden *value*, to keep out of the lines."""
        frame_log.debug("_PublicEyes._remember: a %s", type(value).__name__)
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            for part in value:
                self._remember(part)
        elif not isinstance(value, bool) and len(text := str(value)) >= _SHORTEST_SEARCHED:
            self._hidden.add(shown_address(text))    # as the lines hold it by then


# =========================================================================
# Renderers
# =========================================================================


def _header(timestamp: str) -> str:
    log.debug("_header: timestamp=%s", timestamp)
    return (
        f"=========================================\n"
        f" TRCC debug report — {timestamp}\n"
        f"=========================================\n"
        f"\n"
        f"Paste this whole report into the GitHub issue.\n"
        f"Sections degrade gracefully — empty / errored sections are\n"
        f"normal when a feature isn't applicable on this OS / machine."
    )


def _render_kv(title: str, table: dict[str, str]) -> str:
    log.debug("_render_kv: title=%s table=%s", title, table)
    body = "\n".join(f"  {k:18}  {v}" for k, v in table.items())
    return f"## {title}\n{body}" if body else f"## {title}\n  (empty)"


def _render_install(info: InstallInfo | None) -> str:
    """Which trcc is running — and loud warnings when it isn't the expected one.

    The warnings are spelled out in full because the reporter reading them is
    the person who has to act, and neither of the two failures is guessable
    from the outside: a stale cache and a duplicate binary both present as
    "I upgraded and nothing changed".
    """
    log.debug("_render_install: info=%s", info)
    if info is None:
        return "## Install\n  (unavailable)"
    rows = {
        "version": info.version,
        "installed_by": info.installer,
        "module_path": str(info.module_path or "unknown"),
        "interpreter": info.interpreter,
        "python": info.python,
    }
    lines = [f"  {k:18}  {v}" for k, v in rows.items()]
    for exe in info.executables:
        lines.append(f"  {'on PATH':18}  {exe.path}  ->  {exe.interpreter}")
    if info.bytecode_stale:
        lines.append("")
        lines.append(f"  !! STALE BYTECODE — running {info.version} but the source "
                     f"says {info.source_version}.")
        lines.append("  !! Python is serving a cached .pyc that no longer matches "
                     "the code on disk.")
        lines.append("  !! Fix: delete __pycache__ dirs, or reinstall.")
    if info.duplicates:
        lines.append("")
        lines.append(f"  !! {len(info.executables)} trcc found on PATH — an upgrade "
                     "may land on one")
        lines.append("  !! while a different one keeps running. The first listed "
                     "above is what runs.")
    return "## Install\n" + "\n".join(lines)


def _render_devices(rows: list[dict[str, str]], error: str) -> str:
    log.debug("_render_devices: rows=%s error=%s", rows, error)
    if error:
        return f"## Devices\n  Scan failed: {error}"
    if not rows:
        return "## Devices\n  No supported devices detected on USB"
    lines: list[str] = []
    for r in rows:
        lines.append(f"  {r['key']:14}  {r['product']:30}  wire={r['wire']}")
        if "bcd" in r:
            lines.append(
                f"    firmware:  bcdDevice={r['bcd']} serial={r['serial']}")
        if "power" in r:
            lines.append(f"    usb power: {r['power']}")
        if "hs_resolution" in r:
            lines.append(
                f"    handshake: PM={r['hs_pm']} SUB={r['hs_sub']} "
                f"fbl={r['hs_fbl']} resolution={r['hs_resolution']}"
            )
            lines.append(f"    raw[0:64]:  {r['hs_raw']}")
        else:
            lines.append(
                "    handshake: (live probe unavailable — device busy or LED; "
                "see Handshake-from-log below)"
            )
    return f"## Devices ({len(rows)})\n" + "\n".join(lines)


def _render_modules(modules: list[ModuleInfo], error: str) -> str:
    """Which modules are on, as the App that runs them said -- and why one
    does not run.  ``trcc.json`` holds the switches; only the App knows a
    folder copied in by hand, or a module that cannot run on this machine."""
    log.debug("_render_modules: %s error=%s",
              {m.key: m.enabled for m in modules}, error)
    if error:
        return f"## Modules\n  Not listed: {error}"
    if not modules:
        return "## Modules\n  (none)"
    lines: list[str] = []
    for m in modules:
        by = f"  by {m.author}" if m.author else ""
        lines.append(f"  [{'on ' if m.enabled else 'off'}] {m.key:16}  "
                     f"version {m.version or '?'}  {m.origin}{by}")
        if m.problem:
            why = "cannot run here" if m.allowed else "not run"
            lines.append(f"        {why}: {m.problem}")
        if m.locked:
            lines.append(f"        locked: {m.locked}")
    on = sum(m.enabled for m in modules)
    return f"## Modules ({on} of {len(modules)} on)\n" + "\n".join(lines)


def _render_connect_log(lines: list[str]) -> str:
    """How each device was reached, scraped from the log (omitted when empty)."""
    log.debug("_render_connect_log: %d line(s)", len(lines))
    if not lines:
        return ""
    body = "\n".join(f"  {line}" for line in lines)
    return f"## Connect (from log)\n{body}"


def _render_sensors(rows: list[dict[str, str]], error: str) -> str:
    log.debug("_render_sensors: rows=%s error=%s", rows, error)
    if error:
        return f"## Sensors\n  Enumeration failed: {error}"
    if not rows:
        return "## Sensors\n  No sensors discovered"
    body = "\n".join(
        f"  {r['sensor_id']:28}  {r['value']:>14}  ({r['category']})"
        for r in rows
    )
    return f"## Sensors ({len(rows)})\n{body}"


def _render_powercap(rows: list[dict[str, str]]) -> str:
    log.debug("_render_powercap: rows=%s", rows)
    if not rows:
        return ("## CPU power (RAPL)\n  No intel-rapl powercap domains — "
                "intel_rapl_msr not loaded (or N/A on this OS).\n"
                "  Run `trcc setup` to load it + grant read access (#194).")
    body = "\n".join(
        f"  {r['domain']:16}  {r['name']:12}  energy_uj: {r['energy_uj']}"
        for r in rows
    )
    return f"## CPU power (RAPL, {len(rows)} package domain(s))\n{body}"


def _render_settings(text: str, error: str) -> str:
    log.debug("_render_settings: %d character(s) error=%s", len(text), error)
    if error and not text:
        return f"## Settings\n  {error}"
    indented = "\n".join(f"  {line}" for line in text.splitlines())
    note = f"  ({error})\n" if error else ""
    return f"## Settings\n{note}{indented}"


def _render_state_files(files: dict[str, str]) -> str:
    log.debug("_render_state_files: %d file(s): %s",
              len(files), ", ".join(files) or "—")
    if not files:
        return "## State files\n  (none beside the settings file)"
    blocks = []
    for name, body in files.items():
        indented = "\n".join(f"    {line}" for line in body.splitlines())
        blocks.append(f"  {name}\n{indented}")
    return f"## State files ({len(files)})\n" + "\n".join(blocks)


def _render_health(report: HealthReport) -> str:
    log.debug("_render_health: report=%s", report)
    if not report.checks:
        return "## Health\n  No checks ran"
    lines: list[str] = []
    for c in report.checks:
        lines.append(f"  [{c.severity:4}] {c.name:22}  {c.message}")
        if c.fix_hint and c.severity != "OK":
            lines.append(f"         hint: {c.fix_hint}")
    summary = (
        f"({report.fail_count} fail / {report.warn_count} warn / "
        f"{len(report.checks)} total)"
    )
    return f"## Health {summary}\n" + "\n".join(lines)


def _render_log_problems(lines: list[str]) -> str:
    """Every warning and error, with the lines before and after each."""
    log.debug("_render_log_problems: %d line(s)", len(lines))
    if not lines:
        return "## Errors\n  (no warnings or errors in the log)"
    body = "\n".join(f"  {line}" for line in lines)
    return (
        f"## Errors ({len(lines)} lines: every warning and error in the WHOLE "
        "log, with what led up to it and what followed)\n"
        f"{body}"
    )


def _render_log_actions(lines: list[str]) -> str:
    """The action history — significant lines from the whole log."""
    log.debug("_render_log_actions: %d line(s)", len(lines))
    if not lines:
        return "## Actions\n  (no log file yet)"
    body = "\n".join(f"  {line}" for line in lines)
    return (
        f"## Actions ({len(lines)} lines, INFO and above, from the WHOLE log)\n"
        f"  # What was done, reaching further back than the tail below.\n"
        f"{body}"
    )


def _render_log_tail(lines: list[str]) -> str:
    log.debug("_render_log_tail: %d line(s)", len(lines))
    if not lines:
        return "## Log tail\n  (no log file yet)"
    body = "\n".join(f"  {line}" for line in lines)
    return (
        f"## Log tail ({len(lines)} lines, every level, most recent only)\n"
        f"{body}"
    )
