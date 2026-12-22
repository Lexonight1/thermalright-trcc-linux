"""Sensor sources — one ABC per hardware role, and the aggregate enumerator."""
from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, TypeVar

from ..logs import per_frame
from ..models import (
    DEFAULT_REFRESH_INTERVAL_S,
    FAN_SLOT_KEYWORDS,
    MIN_REFRESH_INTERVAL_S,
)

if TYPE_CHECKING:
    from ..models import HardwareMetrics, SensorReading

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# Sensor sources — one ABC per hardware role
# =========================================================================
#
# Every reading is Optional[float].  None means "this hardware doesn't
# expose it" — a headless VM has no CPU temp, an APU has no discrete
# GPU, a server has no fans.  Overlays skip None silently so barebones
# and $5k rigs use the same themes, show what they have.
#
# Units are normalized at the source:
#     temp → °C     clock → MHz     power → W
#     memory → MB   percent → 0-100
#
# Overlay keys use normalized, vendor-neutral names:
#     cpu:temp  cpu:usage  cpu:freq  cpu:power
#     gpu:primary:temp  gpu:0:temp  gpu:nvidia:0:temp
#     memory:used  memory:percent
#     fan:<key>:rpm  fan:<key>:percent
#     fan:cpu  fan:gpu  fan:ssd  fan:sys2    (the four slots a theme shows)


# A quantity method below that carries a BODY instead of ``@abstractmethod`` is
# optional: its default answers ``None``, and a backend that cannot read it
# simply does not override it.  Each one is optional because a real backend
# demonstrated it cannot answer — ``WmiVideoControllerGpu`` reads 1 of GpuSource's
# 8, ``SmcCpu`` 1 of CpuSource's 4 — and before this the contract demanded all of
# them, so 43 method bodies across 28 backends existed only to write
# ``return None`` and say "I cannot".  That is not an implementation; it is the
# contract being wrong, and it cost more than noise: a backend could satisfy the
# ABC by stubbing a sensor it had simply never wired up, and nothing could tell
# that apart from hardware that genuinely lacks it.
#
# The defaults are docstring-only on purpose.  They return ``None`` implicitly,
# which is the whole behaviour, and nothing happens in them to log.
#
# ``key`` / ``name`` / ``is_discrete`` / ``rpm`` / ``DiskSource.temp`` /
# ``DramSource.temp`` and every ``MemorySource`` reading stay ABSTRACT: no
# backend has ever stubbed one, so there is no evidence they are optional, and
# a source that cannot say what it IS should not be constructible.

class QuantitySource:
    """A sensor source whose individual quantity readings are OPTIONAL.

    **Deliberately NOT an ``ABC``** — it is shared behaviour, not a contract.
    It declares nothing a subclass must write, so ``ABC`` would buy none of the
    three things ABCs are here for: it would not enforce anything, it would
    make the class instantiable-looking while claiming otherwise, and
    ``doc/REFERENCE_PORTS.md`` skips it either way (the generator selects on
    ``inspect.isabstract``, which is false without abstract members).  Ruff's
    B024 says the same thing, and it is right; the answer is to be honest about
    what this is, not to silence it.  The ports that mix it in keep their own
    ``ABC``.

    The three ports below declare quantities a backend may simply not have —
    :class:`CpuSource` 4, :class:`GpuSource` 10, :class:`FanSource` 1 — and
    answer ``None`` by default so a backend that cannot read one does not have
    to say so in code.  That default is what makes this ABC possible: "the
    subclass never overrode it" IS "this backend has no such sensor", and
    :meth:`provides` reads it back.

    **It spans THREE ports, not five, and that is measured.**
    ``MemorySource``, ``DiskSource`` and ``DramSource`` declare every reading
    ``@abstractmethod`` — they have no optional quantity at all — so they are
    not here and would gain nothing by it.

    **This is NOT the forbidden ``SensorSource``.**
    ``feedback_one_shared_sensorsource_abc`` prohibits a supertype over all
    FIVE role ports because their intersection is EMPTY.  That reasoning is
    untouched and still stands.  This is a different, non-empty intersection —
    *"has optional quantity readings"* — carrying a real method with a real
    body, so it is not a marker interface.  Like :class:`IdentifiedSource`, it
    is deliberately named for what it contracts rather than for the family.

    **Why it exists at all**: the ``None`` a consumer sees has three causes and
    they need different answers — this backend has no such sensor (``-1``), the
    read found nothing this tick (``0``), or the read raised.  Only the first is
    static, and only the first is safe to act on: the other two change between
    ticks.  Everything that omits, unbinds or explains a missing sensor keys off
    :meth:`provides` for exactly that reason.
    """

    def provides(self, quantity: str) -> bool:
        """True when this source actually reads *quantity*.

        Derived, never listed: the port declares the default, a backend that
        can read the quantity overrides it, so the answer is simply whether the
        class that DEFINES *quantity* is the one that DECLARED it.  There is no
        table to drift out of date, and an abstract quantity answers ``True``
        because it could not have been left unimplemented.

        **A delegating source MUST override this.**  The default asks about the
        class in hand, and a chain overrides every quantity in order to forward
        it — so an un-overridden chain of backends that read nothing would
        answer "reads everything".  See ``CpuSourceChain.provides``.

        One-shot by contract, so it logs on the ordinary logger: the whole
        point is that a reporter's file keeps the line saying which quantities
        this host can never read.  Callers that need it per tick cache it —
        ``SensorEnumerator.unsupported()`` does.
        """
        owners = [k for k in type(self).__mro__ if quantity in vars(k)]
        if not owners:
            log.warning(
                "provides: %s declares no quantity %r — a typo here reads as "
                "'unsupported' and would silently drop a real sensor",
                type(self).__name__, quantity,
            )
            return False
        answer = owners[0] is not owners[-1]
        log.debug("provides: %s.%s declared by %s -> %s",
                  type(self).__name__, quantity, owners[0].__name__, answer)
        return answer


class CpuSource(QuantitySource, ABC):
    """Primary CPU.  usage/freq nearly always present; temp/power may be None."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    def temp_label(self) -> str:
        """What the CPU temperature reads, as the chip names it ("Package id
        0" on Intel, "Tctl" on AMD) -- so a picker can say it is the package
        reading (#301).  "" when the backend cannot say."""
        frame_log.debug("%s.temp_label: unnamed", type(self).__name__)
        return ""

    def temp(self) -> float | None:
        """CPU package temperature in °C.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def usage(self) -> float | None:
        """CPU utilization 0-100.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def freq(self) -> float | None:
        """Current CPU frequency in MHz.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def power(self) -> float | None:
        """Package power draw in W.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """


class MemorySource(ABC):
    """System RAM."""

    @abstractmethod
    def used(self) -> float | None:
        """Used RAM in MB, or None."""

    @abstractmethod
    def available(self) -> float | None:
        """Available RAM in MB, or None."""

    @abstractmethod
    def total(self) -> float | None:
        """Total RAM in MB, or None."""

    @abstractmethod
    def percent(self) -> float | None:
        """Used fraction 0-100, or None."""


class IdentifiedSource(ABC):
    """A sensor the OS can enumerate SEVERAL of, each one identifiable.

    ``key`` + ``name`` were declared identically on :class:`GpuSource`,
    :class:`FanSource`, :class:`DiskSource` and :class:`DramSource` — one
    contract written four times.  They are also not an arbitrary pair: they mark
    exactly the sources that come in PLURALS.  :class:`CpuSource` and
    :class:`MemorySource` are singular and declare neither.

    That line matters because plural is precisely what a user can CHOOSE
    between.  So this ABC is the contract "an enumerable, identifiable sensor",
    which is the same set a preference can be pinned to — and it is what gives
    :func:`_resolve_preferred` a type bound instead of a per-family copy.

    Each OS fills it the way it already fills the role ports; no adapter
    changes, because every implementation already provides both members.

    **This overrides secondary finding #1 of
    ``feedback_one_shared_sensorsource_abc`` — NOT its prohibition.**  That memo
    forbids a ``SensorSource`` ABC over all FIVE role ports, because their
    intersection is EMPTY: :class:`MemorySource` declares neither member, so the
    supertype would be a marker interface.  That reasoning is untouched and
    still stands.  This ABC spans the FOUR ports whose intersection is
    ``{key, name}`` — which is the memo's own ``IdentifiedSource`` proposal, and
    it carries the memo's own name so the two can never be mistaken for each
    other.

    Finding #1 weighed it as "saves ~8 trivial properties, adds a layer" and
    judged it not worth it.  Two things it did not weigh: CLAUDE.md's own DRY
    threshold — *"3+ duplicates = centralize"* — which is met at FOUR; and
    :func:`_resolve_preferred`, which did not exist then, so nothing needed a
    type bound.  Without a base the alternative is
    ``TypeVar("_P", GpuSource, DiskSource)``, which must be EDITED to admit each
    new family where a bound need not be.
    """

    @property
    @abstractmethod
    def key(self) -> str:
        """Stable, UNIQUE ID for this source.

        Stable matters as much as unique: a persisted user choice is looked up
        by this string on the next boot.  ``HwmonDisk`` learned that twice over
        — it collided across two NVMe drives until 2026-08-31, and the obvious
        fix (the hwmon directory name) is unique but renumbers between boots.
        """

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable label."""


class GpuSource(IdentifiedSource, QuantitySource):
    """One GPU — NVIDIA/AMD/Intel/Apple, discrete or integrated."""

    @property
    @abstractmethod
    def is_discrete(self) -> bool:
        """True for dedicated cards, False for iGPUs sharing CPU memory."""

    def temp(self) -> float | None:
        """Core temperature in °C.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def usage(self) -> float | None:
        """Utilization 0-100.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def clock(self) -> float | None:
        """Core clock in MHz.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def power(self) -> float | None:
        """Board power draw in W.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def hotspot(self) -> float | None:
        """Hottest point on the die in °C -- amdgpu's ``junction``, LHM's
        "GPU Hot Spot".  Not :meth:`temp`, which is the edge sensor (#301).

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def mem_temp(self) -> float | None:
        """VRAM temperature in °C -- amdgpu's ``mem``, xe's ``vram``.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def fan(self) -> float | None:
        """Fan duty 0-100 %.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def fan_rpm(self) -> float | None:
        """Fan speed in RPM -- what the Windows app shows as GPUFAN (#145).

        A separate quantity from :meth:`fan`, not a unit flag on it: a driver
        may expose either or both (NVML has RPM only from recent drivers,
        amdgpu a PWM duty only on some boards), and a percent drawn beside
        "RPM" is the bug this split exists to prevent.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def vram_used(self) -> float | None:
        """VRAM used in MB.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    def vram_total(self) -> float | None:
        """VRAM total in MB.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """


class FanSource(IdentifiedSource, QuantitySource):
    """One fan — may be role-mapped (cpu/gpu/sys1) or anonymous."""

    @abstractmethod
    def rpm(self) -> int | None:
        """Current RPM, or None."""

    def percent(self) -> float | None:
        """Duty cycle 0-100.

        ``None`` is the default and means this backend has no such
        sensor.  A backend that can read it overrides this.
        """

    @property
    def on_gpu(self) -> bool:
        """True for a graphics card's own fan, which a GpuSource already reads.

        Declared, not guessed from the key: the pool used to skip keys
        containing "gpu", which caught ``hwmon:amdgpu:fan1`` and missed
        ``hwmon:nouveau:fan1`` and ``hwmon:xe:fan1`` -- so those cards' fans
        filled the CPUFAN slot.  False unless a backend knows better.
        """
        frame_log.debug("FanSource.on_gpu: %s -> False", self.key)
        return False


class DiskSource(IdentifiedSource):
    """One storage device's thermal sensor (NVMe / SATA SSD / HDD).

    Every OS reads drive temperature differently — Linux from hwmon
    ``nvme`` / ``drivetemp`` nodes, Windows from LibreHardwareMonitor /
    HWiNFO or SMART attribute 0xC2, macOS from SMC / ``smartctl``, BSD
    from ``sysctl dev.nvme.*.temp`` — so each ``Platform`` discovers its
    own ``DiskSource`` list and the OS-neutral aggregator just folds the
    hottest into ``disk:temp``.  Mirrors :class:`FanSource`.
    """

    @abstractmethod
    def temp(self) -> float | None:
        """Current temperature in °C, or None."""


class BoardTempSource(IdentifiedSource):
    """One motherboard / super-I/O temperature input.

    The sensors every other port deliberately does NOT claim.  CPU, GPU, disk
    and DRAM temperatures are ROLE-typed -- we know what they mean -- so each
    has its own port and its own discovery.  A board sensor has no role: it is
    whatever the builder wired to that header, which is why the user has to be
    the one who picks it.

    That gap was invisible because the chip was already half-read.  A Nuvoton
    ``nct6xxx`` is enumerated for its FANS (``hwmon.py`` says so in its own
    module docstring) while its dozen ``tempN_input`` channels were passed
    over -- so on a typical desktop we walked past ``SYSTIN``, ``CPUTIN`` and
    five ``AUXTIN`` inputs on a chip we already had open.  ``T_SENSOR1``, the
    external probe header ASUS boards expose, is one of those AUXTINs (#259),
    and a Fujitsu ``sch5636`` went entirely unseen (#282).

    Plural and identifiable, hence :class:`IdentifiedSource`: this is exactly
    the set a preference can be pinned to, which is the whole reason a user
    asks for it.
    """

    @abstractmethod
    def temp(self) -> float | None:
        """Current temperature in Celsius, or ``None``."""


class VoltageSource(IdentifiedSource):
    """One motherboard / super-I/O voltage input (#259).

    Nothing read ``inN_input`` before.  The kernel reports millivolts,
    generally UNSCALED: board-specific resistor dividers are applied in
    userspace (``sensors.d``), so on an unlabelled chip "+12V" can read about
    1 V.  The reading is the chip's; naming and scaling a row is the user's,
    on the dashboard.
    """

    @abstractmethod
    def volts(self) -> float | None:
        """Current input voltage in V, as the chip reports it, or ``None``."""


class DramSource(IdentifiedSource):
    """One memory module's SPD-hub thermal sensor.

    DDR5 DIMMs carry an integrated SPD-hub temperature sensor (Linux
    ``spd5118`` hwmon); DDR4 modules expose an optional JEDEC JC-42.4
    thermal sensor (``jc42``).  Each ``Platform`` discovers its own
    ``DramSource`` list and the OS-neutral aggregator folds the hottest
    into ``memory:temp``.  Mirrors :class:`DiskSource`.
    """

    @abstractmethod
    def temp(self) -> float | None:
        """Current temperature in °C, or None."""


# =========================================================================
# SensorEnumerator — the aggregate: composes one CPU + one memory + N GPUs + N fans
# =========================================================================


def _or_zero(value: float | None) -> float:
    """None-coalesce a possibly-absent sensor reading to 0.0."""
    log.debug("_or_zero: value=%s", value)
    return 0.0 if value is None else float(value)


_Preferred = TypeVar("_Preferred", bound=IdentifiedSource)


def _resolve_preferred(
    sources: Sequence[_Preferred],
    preferred_key: str | None,
    warned_key: str | None,
    kind: str,
) -> tuple[_Preferred | None, str | None]:
    """Resolve a pinned choice among interchangeable sensors.  PURE.

    Returns ``(match, new_warn_state)``.  ``match is None`` means "no pin, or
    the pinned source is gone — use the family default", which the CALLER
    supplies, because the default genuinely differs: a GPU auto-picks
    discrete-first (a property of the sources), a disk falls back to the hottest
    (a property of the readings).

    Pure on purpose.  Returning the new warn-state instead of mutating a named
    attribute keeps the state where it belongs — on the instance, assigned at
    the call site — and avoids passing an attribute NAME as a string, which is
    the design this project rejects.

    The warn-once dedupe is the part actually worth sharing: ``primary_gpu`` is
    called every tick, so a stale preference would otherwise log an identical
    line per poll.  Warn once per DISTINCT missing key; a key that comes back
    re-arms the warning.
    """
    if preferred_key is None:
        return None, warned_key
    for source in sources:
        if source.key == preferred_key:
            return source, None          # present again — re-arm the warning
    if warned_key != preferred_key:
        log.warning("preferred %s %s not among %s — using the default",
                    kind, preferred_key, [s.key for s in sources])
        return None, preferred_key
    return None, warned_key


class SensorEnumerator(ABC):
    """OS-level sensor root.  Each OS has one implementation.

    Exposes structured access (cpu, memory, gpus, fans) AND a flat
    dict view for overlays keyed by normalized names.
    """

    # User's GPU choice (sensor key, e.g. 'nvidia:0'); ``None`` = auto-pick.
    # Set by ``SetGpuDevice`` and seeded at boot by the App composition root
    # from ``settings.active_gpu`` — the universal path every UI shares, so the
    # selected GPU drives the metric regardless of which UI made the choice.
    _preferred_gpu_key: str | None = None

    # Dedupe key for the "preferred GPU absent" warning: ``primary_gpu`` runs
    # every tick, so we warn ONCE per distinct missing key (reset when the
    # preferred GPU reappears or the preference changes) instead of per poll —
    # otherwise one stale preference floods the log with identical lines.
    _warned_missing_gpu_key: str | None = None

    # The user's disk choice — same contract as the GPU pair above, seeded at
    # boot by the composition root from ``settings.active_disk``.
    _preferred_disk_key: str | None = None
    _warned_missing_disk_key: str | None = None
    _fan_slot_pins: dict[str, str] | None = None

    # ``snapshot`` runs on every poll.  The first one's resolved values go to
    # the file a report sends; the rest are per-frame -- at one line per poll
    # they were 13% of a steady Windows log (2026-10-20).
    _snapshot_logged: bool = False
    _warned_missing_fan_pins: frozenset[str] = frozenset()

    # Poll cadence, in seconds.  Lives here rather than on the concrete
    # enumerator for the same reason the preference keys do: it is pure state
    # with no OS-specific variation, so every implementation would write the
    # identical setter.  ``AppSettings.refresh_interval_s`` is the source of
    # truth; ``MetricsLoop`` pushes it down each iteration.
    _interval_s: float = DEFAULT_REFRESH_INTERVAL_S

    # ── Structured access ───────────────────────────────────────────
    @abstractmethod
    def cpu(self) -> CpuSource: ...

    @abstractmethod
    def memory(self) -> MemorySource: ...

    @abstractmethod
    def gpus(self) -> list[GpuSource]:
        """All detected GPUs, sorted discrete-first.  Empty if no GPU."""

    @abstractmethod
    def fans(self) -> list[FanSource]:
        """All detected fans.  Empty if none."""

    @abstractmethod
    def disks(self) -> list[DiskSource]:
        """All detected drive thermal sensors.  Empty if none.

        Added 2026-08-31, and its absence was the whole reason a user's disk
        choice could never be honoured: disks existed only as a private field
        on the concrete aggregator, so no Query could enumerate them and the
        picker had to be sourced from a DIFFERENT list (psutil partitions, then
        physical drives) than the one the metric comes from.
        """

    def set_preferred_gpu(self, gpu_key: str | None) -> None:
        """Pin which GPU ``primary_gpu()`` returns (``''``/``None`` = auto)."""
        normalized = gpu_key or None
        log.info("set_preferred_gpu: %s -> %s",
                 self._preferred_gpu_key, normalized)
        self._preferred_gpu_key = normalized
        # A fresh choice re-arms the missing-GPU warning.
        self._warned_missing_gpu_key = None

    def set_interval(self, seconds: float) -> None:
        """Change the poll cadence, in flight.

        The ONE writer of :attr:`_interval_s` — ``start_polling`` delegates
        here so a second path cannot skip the floor clamp.

        Waking the sleeper is the load-bearing half: a poll loop that is
        mid-``wait`` on the OLD interval would otherwise honour the new one
        only after sleeping out the old, so lowering 100 s to 1 s would leave
        the sweep 100 s behind the broadcast it feeds.
        """
        clamped = max(MIN_REFRESH_INTERVAL_S, seconds)
        if clamped == self._interval_s:
            frame_log.debug("set_interval: already %.2fs — no change", clamped)
            return
        log.info("set_interval: %.2fs -> %.2fs", self._interval_s, clamped)
        self._interval_s = clamped
        self._interval_changed()

    def _interval_changed(self) -> None:
        """Hook: cut a running poll loop's sleep short.  No-op by default.

        An enumerator that does not poll on a thread has nothing to wake, so
        the base does nothing and only a polling implementation overrides.
        """
        log.debug("_interval_changed: nothing to wake")

    def primary_gpu(self) -> GpuSource | None:
        """The user-preferred GPU if set and still present, else the first
        discrete GPU, else first integrated, else None.

        The preference half is shared with :meth:`preferred_disk`; the DEFAULT
        stays here because it is a property of the sources (discrete-first) and
        needs no readings.
        """
        frame_log.debug("primary_gpu")
        gpus = self.gpus()
        match, self._warned_missing_gpu_key = _resolve_preferred(
            gpus, self._preferred_gpu_key, self._warned_missing_gpu_key, "gpu",
        )
        if match is not None:
            return match
        for gpu in gpus:
            if gpu.is_discrete:
                return gpu
        return gpus[0] if gpus else None

    def set_preferred_disk(self, disk_key: str | None) -> None:
        """Pin which drive supplies ``disk_temp`` (``''``/``None`` = hottest)."""
        normalized = disk_key or None
        log.info("set_preferred_disk: %s -> %s",
                 self._preferred_disk_key, normalized)
        self._preferred_disk_key = normalized
        self._warned_missing_disk_key = None

    def preferred_disk(self) -> DiskSource | None:
        """The pinned drive if still present, else ``None``.

        **No family default here, unlike :meth:`primary_gpu` — and the asymmetry
        is the data, not an oversight.**  A disk's default is "the hottest",
        which is a property of the READINGS; the aggregator has just taken them
        (and must keep taking all of them, because ``_read`` does per-source
        failure bookkeeping every tick).  Answering "hottest" here would mean
        reading every drive a second time.  So this answers only "did the user
        pin one, and is it still here", and the aggregator applies its own
        default.
        """
        match, self._warned_missing_disk_key = _resolve_preferred(
            self.disks(), self._preferred_disk_key,
            self._warned_missing_disk_key, "disk",
        )
        # Per-TICK: the aggregator calls this on every snapshot, so it belongs
        # to the frame family (INFO by default, DEBUG under -vvv) rather than
        # the ordinary logger — an ordinary .debug() here would write a record
        # per frame, the defect the frame gate exists to catch.
        frame_log.debug("preferred_disk: %s -> %s",
                        self._preferred_disk_key or "(hottest)",
                        match.key if match else None)
        return match

    def snapshot(self) -> HardwareMetrics:
        """Typed metrics snapshot — one fresh object per tick, raw °C.

        Concrete template method: a TYPED view of the one sample
        ``read_all()`` returns, so the DTO a cooler displays and the flat
        readings an overlay renders can never disagree — they are the same
        numbers.  Every OS inherits this unchanged.

        Returns RAW canonical units (°C); callers apply user prefs via
        :func:`trcc.services.metrics_personalize.personalize_metrics`.
        ``cpus``/``gpus`` carry every detected unit (single-element on
        consumer hardware); the scalar fields collapse them — ``cpu_temp``
        is the hottest socket, ``cpu_percent`` the average — so the one
        number a cooler shows stays correct when sources widen to plural.
        """
        from ..models import CpuMetrics, GpuMetrics, HardwareMetrics

        # ONE sample, two views.  Every scalar below comes from ``readings``,
        # which ``read_all`` has just made current -- this method used to
        # re-read each source from hardware instead, so a metrics tick read the
        # sensors TWICE.  Measured on a 320x320 SCSI panel at a 2 s interval:
        # **25.01 ms per tick, 43% of the whole tick** (the sweep is 47 ms; the
        # bus fan-out, for scale, is 0.87 ms), and 15 redundant reads -- the GPU
        # alone was read nine times, once for the plural list and again for the
        # primary.
        #
        # The second read was also the WRONG one, and it is the one the GUI
        # showed.  ``cpu:usage`` and ``cpu:power`` are DELTAS -- a percentage
        # since the previous call, and RAPL energy over elapsed time -- so
        # re-reading microseconds after the poll measures a window of nothing.
        # Over 8 steady ticks the LCD overlay (fed from these readings) showed
        # 11.7% +/- 0.53 while the panel (fed from this DTO) showed
        # 12.5% +/- 3.34, and CPU power spiked to 27.8 W against a true 13.0 W.
        # ``RenderLed`` fixed this one layer up -- its docstring records the
        # same "resampled instantaneous readings ... flicker" -- and reads
        # ``app.metrics_loop.raw_snapshot`` now.  The resampling simply moved in here.
        #
        # ``.get(key, 0.0)`` preserves the old degrade-to-zero contract:
        # ``_store`` omits a source that returned None, exactly where the
        # removed ``_safe`` returned 0.0.
        readings = self.read_all()
        value = readings.get          # bound lookup, not a new frame per field
        cpu = self.cpu()
        cpus = [CpuMetrics(
            name=cpu.name,
            temp=value("cpu:temp", 0.0), usage=value("cpu:usage", 0.0),
            freq=value("cpu:freq", 0.0), power=value("cpu:power", 0.0),
        )]
        gpus = [GpuMetrics(
            name=g.name,
            temp=value(f"gpu:{i}:temp", 0.0), usage=value(f"gpu:{i}:usage", 0.0),
            clock=value(f"gpu:{i}:clock", 0.0), power=value(f"gpu:{i}:power", 0.0),
        ) for i, g in enumerate(self.gpus())]
        # The four fan slots come from ``read_all`` like everything else --
        # ``fan_slots`` computes them once, for the overlay AND this DTO.  A GPU
        # fan with only a duty percent lands under ``fan:gpu:percent``, so here
        # it is 0 RPM rather than a percent passed off as RPM (#145).
        fan_cpu = value("fan:cpu", 0.0)
        fan_gpu = value("fan:gpu", 0.0)
        fan_ssd = value("fan:ssd", 0.0)
        fan_sys2 = value("fan:sys2", 0.0)
        metrics = HardwareMetrics(
            cpu_temp=max((c.temp for c in cpus), default=0.0),
            cpu_percent=(sum(c.usage for c in cpus) / len(cpus)) if cpus else 0.0,
            cpu_freq=max((c.freq for c in cpus), default=0.0),
            cpu_power=sum(c.power for c in cpus),
            gpu_temp=value("gpu:primary:temp", 0.0),
            gpu_usage=value("gpu:primary:usage", 0.0),
            gpu_clock=value("gpu:primary:clock", 0.0),
            gpu_power=value("gpu:primary:power", 0.0),
            mem_percent=value("memory:percent", 0.0),
            mem_available=value("memory:available", 0.0),
            mem_used=readings.get("memory:used", 0.0),
            mem_temp=readings.get("memory:temp", 0.0),
            mem_clock=readings.get("memory:clock", 0.0),
            disk_temp=readings.get("disk:temp", 0.0),
            disk_activity=readings.get("disk:activity", 0.0),
            disk_read=readings.get("disk:read", 0.0),
            disk_write=readings.get("disk:write", 0.0),
            net_up=readings.get("net:up", 0.0),
            net_down=readings.get("net:down", 0.0),
            net_total_up=readings.get("net:total_up", 0.0),
            net_total_down=readings.get("net:total_down", 0.0),
            fan_cpu=fan_cpu, fan_gpu=fan_gpu,
            fan_ssd=fan_ssd, fan_sys2=fan_sys2,
            readings=readings,
            cpus=cpus,
            gpus=gpus,
        )
        sink = frame_log if self._snapshot_logged else log
        sink.debug(
            "snapshot: cpus=%d gpus=%d cpu_temp=%.1f cpu_pct=%.1f "
            "gpu_temp=%.1f fans(rpm)=%s", len(cpus), len(gpus),
            metrics.cpu_temp, metrics.cpu_percent, metrics.gpu_temp,
            (fan_cpu, fan_gpu, fan_ssd, fan_sys2),
        )
        self._snapshot_logged = True
        return metrics

    def fan_slots(self, readings: dict[str, float]) -> dict[str, float]:
        """The four fan slots a theme shows -- CPUFAN, GPUFAN, SSDFAN, FAN2.

        ONE computation for both views.  It used to live inside
        :meth:`snapshot` alone, so the GUI sidebar had values while every fan
        element on the LCD asked ``read_all`` for ``fan:gpu`` and found no such
        key: blank on every host, every tick (#145).

        GPUFAN follows the GPU picker and, like the Windows app, is RPM.  A
        driver that exposes only a duty cycle (old NVIDIA, some amdgpu boards)
        fills ``fan:gpu:percent`` instead, which a renderer draws with "%" --
        never a percent under an "RPM" label.  Linux has no ``fanN_label`` for
        motherboard headers, so CPU/SSD/SYS2 fill from the still-spinning fans
        in discovery order; a 0-RPM header is an empty header, and the GPU's
        own hwmon fan is excluded so it is not counted twice.
        """
        slots: dict[str, float] = {}
        pins = self._fan_slot_pins or {}
        for slot, key in pins.items():
            if (value := readings.get(key)) is not None:
                slots[slot] = value
            elif slot not in self._warned_missing_fan_pins:
                log.warning("fan_slots: %s is pinned to %s, which has no "
                            "reading -- the default fills it", slot, key)
                self._warned_missing_fan_pins |= {slot}
        if "fan:gpu" not in slots:
            if (rpm := readings.get("gpu:primary:fan_rpm")) is not None:
                slots["fan:gpu"] = rpm
            elif (duty := readings.get("gpu:primary:fan")) is not None:
                slots["fan:gpu:percent"] = duty
        # Spinning motherboard fans no pin has taken: a name keyword claims a
        # slot first, then the rest fill in order.
        pool = [(f.name.lower(), rpm) for f in self.fans()
                if not f.on_gpu and f"fan:{f.key}:rpm" not in pins.values()
                and (rpm := readings.get(f"fan:{f.key}:rpm"))]
        open_slots = [s for s in FAN_SLOT_KEYWORDS if s not in slots]
        for slot in list(open_slots):
            hit = next((i for i, (name, _) in enumerate(pool)
                        if any(kw in name for kw in FAN_SLOT_KEYWORDS[slot])), None)
            if hit is not None:
                slots[slot] = pool.pop(hit)[1]
                open_slots.remove(slot)
        for slot in open_slots:
            slots[slot] = pool.pop(0)[1] if pool else 0.0
        frame_log.debug("fan_slots: %s", slots)
        return slots

    def set_fan_slot_pins(self, pins: Mapping[str, str]) -> None:
        """Pin which reading fills each fan slot (``fan:cpu`` ->
        ``fan:hwmon:nct6798:fan6:rpm``).  The App seeds this from the
        dashboard's FAN rows, the one place a user picks (#145)."""
        log.info("set_fan_slot_pins: %s -> %s", self._fan_slot_pins, dict(pins))
        self._fan_slot_pins = dict(pins)
        self._warned_missing_fan_pins = frozenset()

    # ── Flat dict view (for overlay lookups) ────────────────────────
    #
    # Template Method: the three public reads are the OS's own readings
    # (``_discover`` / ``_read_all`` / ``_read_one``) with every module's
    # added ones over them (the ``metrics`` capability), so every consumer
    # -- the render, the metrics loop, the pickers, the CLI and API, the
    # report -- sees a module's readings without knowing they are one's.

    #: Module readings by sensor id: (the module, its reading, its latest
    #: value -- None until it publishes one).  Made on first use, per
    #: instance; guarded by ``_added_lock``, since a module publishes from
    #: its own thread while the metrics loop reads.
    _added: dict[str, tuple[str, SensorReading, float | None]] | None = None
    _added_lock: threading.Lock | None = None

    def _added_readings(self) -> tuple[threading.Lock,
                                       dict[str, tuple[str, SensorReading, float | None]]]:
        """The module readings and their lock, made on first use."""
        if self._added is None or self._added_lock is None:
            log.debug("%s._added_readings: first use", type(self).__name__)
            self._added, self._added_lock = {}, threading.Lock()
        return self._added_lock, self._added

    def add_reading(self, module: str, reading: SensorReading,
                    value: float | None) -> None:
        """*module*'s *reading* now reads *value* -- None: no value now, and it
        is left out of every read until one comes."""
        frame_log.debug("%s.add_reading: %s %s = %s", type(self).__name__, module,
                        reading.sensor_id, value)
        lock, added = self._added_readings()
        with lock:
            added[reading.sensor_id] = (module, reading, value)

    def withdraw_readings(self, module: str) -> None:
        """Every reading *module* added is gone (it was switched off)."""
        lock, added = self._added_readings()
        with lock:
            gone = [sid for sid, (owner, _, _) in added.items() if owner == module]
            for sid in gone:
                del added[sid]
        log.info("%s.withdraw_readings: %s -> %s", type(self).__name__, module,
                 gone or "none")

    def discover(self) -> list[SensorReading]:
        """One SensorReading per normalized key -- the OS's, then each module
        reading that has a value.  Snapshot at call time."""
        lock, added = self._added_readings()
        with lock:
            extra = [replace(reading, value=value)
                     for _, reading, value in added.values() if value is not None]
        log.debug("%s.discover: +%d module reading(s)", type(self).__name__, len(extra))
        return [*self._discover(), *extra]

    def read_all(self) -> dict[str, float]:
        """Current readings keyed by normalized name, module readings over
        the OS's.  Omits None values."""
        lock, added = self._added_readings()
        with lock:
            extra = {sid: value for sid, (_, _, value) in added.items()
                     if value is not None}
        frame_log.debug("%s.read_all: +%d module reading(s)", type(self).__name__,
                        len(extra))
        return {**self._read_all(), **extra}

    def units(self) -> dict[str, str]:
        """The unit each module reading has now, by id -- a module may change
        it as it publishes.  The OS's never do: their ids say theirs
        (``implied_unit``)."""
        lock, added = self._added_readings()
        with lock:
            found = {sid: reading.unit for sid, (_, reading, value) in added.items()
                     if value is not None}
        frame_log.debug("%s.units: %s", type(self).__name__, found)
        return found

    def read_one(self, sensor_id: str) -> float | None:
        """Read a single normalized key -- a module's, or the OS's."""
        lock, added = self._added_readings()
        with lock:
            entry = added.get(sensor_id)
        if entry is not None:
            log.debug("%s.read_one: %s is %s's -> %s", type(self).__name__,
                      sensor_id, entry[0], entry[2])
            return entry[2]
        return self._read_one(sensor_id)

    @abstractmethod
    def _discover(self) -> list[SensorReading]:
        """The OS's readings: one SensorReading per normalized key."""

    @abstractmethod
    def _read_all(self) -> dict[str, float]:
        """The OS's current readings by normalized name.  Omits None values."""

    @abstractmethod
    def _read_one(self, sensor_id: str) -> float | None:
        """The OS's reading of a single normalized key."""

    @abstractmethod
    def unsupported(self) -> frozenset[str]:
        """Normalized keys NO backend on this host can read.  STATIC.

        The third state, made answerable: a key here is absent from
        :meth:`read_all` because the backend has no such sensor
        (:meth:`QuantitySource.provides` is ``False``), not because this
        tick's read came back empty.

        **Static is the whole contract, and the reason this is a separate
        method rather than a diff against ``read_all()``.**  That diff is
        derived from ONE tick and is transient — rate-derived keys
        (``disk:read``, ``net:up``, ``cpu:power`` where power comes from an
        energy counter) need two samples and are legitimately missing from the
        first poll.  Anything that OMITS, UNBINDS or explains away a sensor
        must key off this set instead, or a cold start would persist a
        decision made before the sensor had a chance to report.

        Abstract rather than derived here on purpose: the normalized key
        vocabulary is spelled by the enumerator that builds it, and core
        cannot import an adapter to reach it.
        """

    @abstractmethod
    def start_polling(
        self, interval_s: float = DEFAULT_REFRESH_INTERVAL_S,
        on_sweep: Callable[[], None] | None = None,
    ) -> None:
        """Begin refreshing the cache in the background every *interval_s*.

        ``on_sweep`` is called once after each completed sweep, ON THE POLL
        THREAD, so it must be trivial and must not raise — the only intended
        argument is an ``Event.set``.  It exists so a consumer can publish
        when the data actually changed instead of on a clock of its own:
        two independent timers on one period drift against each other, and
        measured on 2026-09-19 that cost ``MetricsLoop`` a full interval of
        staleness on the fakes and a mean of half an interval on real
        hardware, plus an intermittent first broadcast of an UNSWEPT cache.
        """

    @abstractmethod
    def stop_polling(self) -> None: ...
