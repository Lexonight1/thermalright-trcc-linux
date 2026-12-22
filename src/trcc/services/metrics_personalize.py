"""Apply user preferences to raw sensor readings — the single conversion site.

Sensor sources deliver canonical readings (always °C for temperatures,
all available keys present).  User-facing transformations — Celsius →
Fahrenheit conversion when the user picks °F, and disk-key filtering
when the user disables HDD — belong at the metrics broadcast boundary,
not scattered across every renderer.  This module is that boundary.

Callers:

  * :func:`trcc.services.metrics_loop.MetricsLoop._publish_once` —
    the periodic poll that publishes ``SensorsUpdated`` to the event
    bus.  Subscribers (LCD overlay, system-sensors panel, LED engine,
    GUI activity sidebar) read the personalized dict directly from
    the event payload.
  * :func:`trcc.core.commands.ReadSensors.execute` — the one-shot
    dispatch used by CLI / API / tests and by the GUI's
    view-switch immediate-populate path.  Returns the same shape the
    broadcast carries so periodic + one-shot agree.
  * :func:`trcc.ui.presentation.sensor_display.apply_live_values` —
    the GUIs merge broadcast VALUES onto the sensor catalog they hold,
    so a list that shows a unit renders the one the values are in.

Pure functions — no I/O, no state, no settings dependency.  The caller
supplies the prefs; this module just applies them.  Matches legacy's
``PollingMetricsLoop._poll_metrics`` lines 116-145 which did exactly
this work at the same architectural location.
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from ..core.logs import per_frame
from ..core.models import TempUnit, celsius_to_fahrenheit, implied_unit

if TYPE_CHECKING:
    from ..core.models import HardwareMetrics

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


def personalize_readings(
    raw: dict[str, float],
    *,
    temp_unit: TempUnit = "C",
    hdd_enabled: bool = True,
) -> dict[str, float]:
    """Return a new dict with user prefs applied to ``raw``.

    Transformations applied (in this order):

      1. **HDD filter.** When ``hdd_enabled is False``, every key
         starting with ``disk:`` is DROPPED from the output (not
         zeroed).  Matches legacy's ``_populated.discard`` semantics
         — consumers that check "is this sensor present?" see it as
         missing and render ``--`` instead of ``0``.

      2. **Temperature conversion.** When ``temp_unit == "F"``, every
         key ending in ``:temp`` has its value converted via
         :func:`celsius_to_fahrenheit`.  Keys are unchanged (the
         sensor id ``cpu:temp`` is unit-agnostic; only the value
         changes meaning).  Non-temperature keys pass through.

    Returns a NEW dict; ``raw`` is not mutated.  Key insertion order
    is preserved for keys that survive filtering.

    >>> personalize_readings({"cpu:temp": 50.0, "cpu:usage": 25.0},
    ...                      temp_unit="F")
    {'cpu:temp': 122.0, 'cpu:usage': 25.0}

    >>> personalize_readings({"cpu:temp": 50.0, "disk:read": 1.5},
    ...                      hdd_enabled=False)
    {'cpu:temp': 50.0}

    >>> personalize_readings({"cpu:temp": 0.0}, temp_unit="F")
    {'cpu:temp': 32.0}
    """
    frame_log.debug("personalize_readings: raw=%d temp_unit=%s hdd_enabled=%s",
              len(raw), temp_unit, hdd_enabled)
    out: dict[str, float] = {}
    for key, value in raw.items():
        if not hdd_enabled and key.startswith("disk:"):
            continue
        if temp_unit == "F" and key.endswith(":temp"):
            value = celsius_to_fahrenheit(value)
        out[key] = value
    return out


def personalize_unit(
    sensor_id: str,
    unit: str,
    *,
    temp_unit: TempUnit = "C",
) -> str:
    """The unit SYMBOL a personalized reading declares.

    The value half of this decision is :func:`personalize_readings`, which
    converts every ``:temp`` key when the user picks °F.  The symbol beside it
    is the same fact stated for a reader, and it lived inline in
    ``ReadSensors.execute`` with nothing asserting it — so a second consumer
    (the GUIs, which cache a sensor CATALOG and refresh only its values from
    the broadcast) had to either re-spell the rule or render "122.0 °C".

    Keyed on the SAME ``:temp`` predicate the value conversion uses, never on
    the unit alone: a reading that reads "°C" without a ``:temp`` id is not
    converted, and relabelling it would make the pair lie.

    Symmetric on purpose.  A catalog built under °F has to come back to °C
    when the user does, and a one-directional rule is one nobody re-reads.

    >>> personalize_unit("cpu:temp", "°C", temp_unit="F")
    '°F'
    >>> personalize_unit("cpu:temp", "°F", temp_unit="C")
    '°C'
    >>> personalize_unit("cpu:usage", "%", temp_unit="F")
    '%'
    """
    frame_log.debug("personalize_unit: %s unit=%s temp_unit=%s",
                    sensor_id, unit, temp_unit)
    if not sensor_id.endswith(":temp") or unit not in ("°C", "°F"):
        return unit
    return "°F" if temp_unit == "F" else "°C"


def reading_units(
    readings: Iterable[str],
    given: Mapping[str, str],
    *,
    temp_unit: TempUnit = "C",
) -> dict[str, str]:
    """The unit each of *readings* is in now, by id: the one a module gave it
    (*given*), else the one its id implies, a temperature's as the user reads
    it.  A reading that says none is left out.

    >>> reading_units(["cpu:temp", "weather:outside"], {"weather:outside": "°F"})
    {'cpu:temp': '°C', 'weather:outside': '°F'}
    """
    units = {sid: personalize_unit(sid, given.get(sid) or implied_unit(sid),
                                   temp_unit=temp_unit) for sid in readings}
    frame_log.debug("reading_units: %d reading(s), %d given, temp_unit=%s",
                    len(units), len(given), temp_unit)
    return {sid: unit for sid, unit in units.items() if unit}


def personalize_metrics(
    metrics: HardwareMetrics,
    *,
    temp_unit: TempUnit = "C",
    hdd_enabled: bool = True,
) -> HardwareMetrics:
    """Apply user prefs to a typed :class:`HardwareMetrics` snapshot.

    The typed sibling of :func:`personalize_readings`, for the object
    :meth:`SensorEnumerator.snapshot` produces:

      1. **Temperature conversion.** When ``temp_unit == "F"``, every
         temperature field (scalar ``*_temp`` + per-unit ``cpus``/``gpus``
         temps) is converted °C→°F.  A field of ``0.0`` means "no
         reading" (``snapshot`` coalesces absent sensors to 0.0) and is
         LEFT as 0.0 — the LED/segment formatters render that as ``NC``,
         so converting it to ``32`` would fabricate a reading.

      2. **HDD filter.** When ``hdd_enabled is False``, the ``disk_*``
         scalar fields are zeroed and ``disk:*`` keys dropped from the
         embedded ``readings`` dict (via :func:`personalize_readings`).

    Returns a NEW object; ``metrics`` is not mutated.
    """
    frame_log.debug("personalize_metrics: temp_unit=%s hdd_enabled=%s cpus=%d gpus=%d",
              temp_unit, hdd_enabled, len(metrics.cpus), len(metrics.gpus))
    to_f = temp_unit == "F"

    def conv(celsius: float) -> float:
        # 0.0 == "no reading" — never fabricate 32°F from an absent sensor.
        frame_log.debug("conv: celsius=%s", celsius)
        return celsius_to_fahrenheit(celsius) if (to_f and celsius) else celsius

    cpus = [dataclasses.replace(c, temp=conv(c.temp)) for c in metrics.cpus]
    gpus = [dataclasses.replace(g, temp=conv(g.temp)) for g in metrics.gpus]
    readings = personalize_readings(
        metrics.readings, temp_unit=temp_unit, hdd_enabled=hdd_enabled)
    return dataclasses.replace(
        metrics,
        cpu_temp=conv(metrics.cpu_temp),
        gpu_temp=conv(metrics.gpu_temp),
        mem_temp=conv(metrics.mem_temp),
        disk_temp=conv(metrics.disk_temp) if hdd_enabled else 0.0,
        disk_activity=metrics.disk_activity if hdd_enabled else 0.0,
        disk_read=metrics.disk_read if hdd_enabled else 0.0,
        disk_write=metrics.disk_write if hdd_enabled else 0.0,
        cpus=cpus,
        gpus=gpus,
        readings=readings,
    )
