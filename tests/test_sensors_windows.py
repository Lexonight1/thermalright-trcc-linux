"""Windows sensor sources — MSAcpi / LHM / HWiNFO via DI seams.

Each source ships with a factory parameter (``handle_factory`` for the
WMI sources, ``snapshot_factory`` for HWiNFO) so the protocol logic
is testable from a Linux dev box without ``wmi`` or Windows itself.
"""
from __future__ import annotations

import logging
import struct
import threading
from typing import Any

import pytest

from trcc.adapters.sensors._hwinfo import (
    _ENTRY_VALUE_OFFSET,
    _HEADER_FMT,
    _HEADER_SIZE,
    _HWINFO_MAGIC,
    _NAME_LEN,
    _UNIT_LEN,
    TYPE_CLOCK,
    TYPE_POWER,
    TYPE_TEMP,
    TYPE_USAGE,
    HwinfoCpu,
    _parse_header,
    _snapshot_from_bytes,
    encode_mmf,
)
from trcc.adapters.sensors._lhm import LhmCpu, discover_lhm_disks, discover_lhm_gpus
from trcc.adapters.sensors._msacpi import WmiAcpiCpu
from trcc.adapters.sensors.aggregator import BaselineSensors

from .conftest import FakeCpu, FakeMemory

# =========================================================================
# MSAcpi — thermal zones via root\wmi
# =========================================================================


class _FakeZone:
    def __init__(self, *, instance: str, deci_kelvin: float) -> None:
        self.InstanceName = instance
        # Untyped COM data on a real row; a test plants a bad reading.
        self.CurrentTemperature: float | str = deci_kelvin


class _FakeMSAcpi:
    """Stand-in for the ``wmi.WMI(namespace='root\\wmi')`` handle."""

    def __init__(self, zones: list[_FakeZone]) -> None:
        self._zones = zones

    def MSAcpi_ThermalZoneTemperature(self) -> list[_FakeZone]:
        return self._zones


def _msacpi_factory(zones: list[_FakeZone]):
    return lambda: _FakeMSAcpi(zones)


def test_msacpi_returns_hottest_zone_in_celsius() -> None:
    # 3132 deci-K = 313.2 K = 40.05 °C ; 3197 deci-K = 46.55 °C
    cpu = WmiAcpiCpu(handle_factory=_msacpi_factory([
        _FakeZone(instance="ACPI\\ThermalZone\\TZ00_0", deci_kelvin=3132),
        _FakeZone(instance="ACPI\\ThermalZone\\TZ01_0", deci_kelvin=3197),
    ]))
    temp = cpu.temp()
    assert temp is not None
    assert round(temp, 2) == 46.55     # the hotter zone wins


def test_msacpi_returns_none_when_no_zones() -> None:
    cpu = WmiAcpiCpu(handle_factory=_msacpi_factory([]))
    assert cpu.temp() is None


def test_msacpi_returns_none_when_handle_factory_none() -> None:
    cpu = WmiAcpiCpu(handle_factory=lambda: None)
    assert cpu.temp() is None


def test_msacpi_exposes_only_temperature() -> None:
    """ACPI doesn't publish usage/freq/power — those must be None."""
    cpu = WmiAcpiCpu(handle_factory=_msacpi_factory([
        _FakeZone(instance="TZ", deci_kelvin=3000),
    ]))
    assert cpu.usage() is None
    assert cpu.freq() is None
    assert cpu.power() is None


def test_msacpi_survives_bad_reading() -> None:
    """A row whose CurrentTemperature isn't numeric should be skipped, not crash."""
    bad_zone = _FakeZone(instance="TZ", deci_kelvin=0)
    bad_zone.CurrentTemperature = "not a number"
    cpu = WmiAcpiCpu(handle_factory=_msacpi_factory([bad_zone]))
    assert cpu.temp() is None


# =========================================================================
# LHM — Hardware / Sensor rows under root\LibreHardwareMonitor
# =========================================================================


class _FakeLhmSensor:
    def __init__(self, *, name: str, sensor_type: str, value: float | None) -> None:
        self.Name = name
        self.SensorType = sensor_type
        self.Value = value


class _FakeLhmHardware:
    def __init__(
        self, *,
        identifier: str, name: str, hw_type: str,
        sensors: list[_FakeLhmSensor],
    ) -> None:
        self.Identifier = identifier
        self.Name = name
        self.HardwareType = hw_type
        self._sensors = sensors


class _FakeLhmNamespace:
    """Stand-in for the ``wmi.WMI(namespace='root\\LibreHardwareMonitor')`` handle."""

    def __init__(self, hardware: list[_FakeLhmHardware]) -> None:
        self._hw = hardware

    def Hardware(self, Identifier: str | None = None) -> list[_FakeLhmHardware]:
        if Identifier is None:
            return self._hw
        return [h for h in self._hw if h.Identifier == Identifier]

    def Sensor(self, Parent: str) -> list[_FakeLhmSensor]:
        for h in self._hw:
            if h.Identifier == Parent:
                return h._sensors
        return []


def _lhm_cpu_namespace() -> _FakeLhmNamespace:
    """One CPU row with the canonical four sensor types LhmCpu queries."""
    return _FakeLhmNamespace([
        _FakeLhmHardware(
            identifier="/intelcpu/0", name="Intel Core i9-13900K", hw_type="Cpu",
            sensors=[
                _FakeLhmSensor(name="CPU Core #1", sensor_type="Temperature", value=55.0),
                _FakeLhmSensor(name="CPU Core #2", sensor_type="Temperature", value=78.0),
                _FakeLhmSensor(name="CPU Package", sensor_type="Temperature", value=70.0),
                _FakeLhmSensor(name="CPU Total",  sensor_type="Load", value=42.5),
                _FakeLhmSensor(name="CPU Core #1", sensor_type="Load", value=100.0),
                _FakeLhmSensor(name="CPU Core #1", sensor_type="Clock", value=4900.0),
                _FakeLhmSensor(name="CPU Core #2", sensor_type="Clock", value=5200.0),
                _FakeLhmSensor(name="CPU Package", sensor_type="Power", value=145.0),
                _FakeLhmSensor(name="CPU Cores",   sensor_type="Power", value=120.0),
            ],
        ),
    ])


def test_lhm_cpu_temp_returns_max_core_temp() -> None:
    cpu = LhmCpu(handle_factory=lambda: _lhm_cpu_namespace())
    assert cpu.temp() == 78.0       # core 2 is hottest


def test_lhm_cpu_usage_prefers_cpu_total() -> None:
    cpu = LhmCpu(handle_factory=lambda: _lhm_cpu_namespace())
    assert cpu.usage() == 42.5      # "CPU Total" sensor wins


def test_lhm_cpu_freq_is_max_core_clock() -> None:
    cpu = LhmCpu(handle_factory=lambda: _lhm_cpu_namespace())
    assert cpu.freq() == 5200.0


def test_lhm_cpu_power_prefers_package() -> None:
    cpu = LhmCpu(handle_factory=lambda: _lhm_cpu_namespace())
    assert cpu.power() == 145.0


def test_lhm_cpu_returns_none_when_namespace_unavailable() -> None:
    cpu = LhmCpu(handle_factory=lambda: None)
    assert cpu.temp() is None
    assert cpu.usage() is None
    assert cpu.freq() is None
    assert cpu.power() is None


def test_lhm_cpu_skips_when_no_cpu_hardware_row() -> None:
    """LHM running but no CPU sensor row (just GPU?) → temp() None."""
    ns = _FakeLhmNamespace([
        _FakeLhmHardware(identifier="/gpu-nvidia/0", name="RTX 4090",
                         hw_type="GpuNvidia", sensors=[]),
    ])
    cpu = LhmCpu(handle_factory=lambda: ns)
    assert cpu.temp() is None


def test_lhm_cpu_name_reflects_hardware() -> None:
    cpu = LhmCpu(handle_factory=lambda: _lhm_cpu_namespace())
    assert "Intel Core i9-13900K" in cpu.name


def test_lhm_discover_gpus_normalizes_vendor_keys() -> None:
    ns = _FakeLhmNamespace([
        _FakeLhmHardware(identifier="/gpu-nvidia/0", name="GeForce RTX 4090",
                         hw_type="GpuNvidia", sensors=[]),
        _FakeLhmHardware(identifier="/gpu-amd/0", name="Radeon RX 7900 XTX",
                         hw_type="GpuAmd", sensors=[]),
        _FakeLhmHardware(identifier="/gpu-intel/0", name="Intel UHD 770",
                         hw_type="GpuIntel", sensors=[]),
    ])
    gpus = discover_lhm_gpus(handle_factory=lambda: ns)
    keys = [g.key for g in gpus]
    assert keys == ["nvidia:0", "amd:0", "intel:0"]
    # Intel UHD is integrated, not discrete
    intel_gpu = next(g for g in gpus if g.key == "intel:0")
    assert intel_gpu.is_discrete is False
    nvidia_gpu = next(g for g in gpus if g.key == "nvidia:0")
    assert nvidia_gpu.is_discrete is True


def test_lhm_gpu_fan_is_control_percent_and_fan_rpm() -> None:
    """LHM's ``Fan`` type is RPM and ``Control`` the duty %; ``fan()`` used to
    return the RPM under a 0-100 contract (#145)."""
    ns = _FakeLhmNamespace([
        _FakeLhmHardware(identifier="/gpu-nvidia/0", name="GeForce RTX 4090",
                         hw_type="GpuNvidia", sensors=[
                             _FakeLhmSensor(name="GPU Fan", sensor_type="Fan", value=1450.0),
                             _FakeLhmSensor(name="GPU Fan", sensor_type="Control", value=38.0),
                         ]),
    ])
    (gpu,) = discover_lhm_gpus(handle_factory=lambda: ns)
    assert gpu.fan_rpm() == 1450.0
    assert gpu.fan() == 38.0


def test_lhm_discover_gpus_handles_missing_namespace() -> None:
    assert discover_lhm_gpus(handle_factory=lambda: None) == []


# =========================================================================
# LhmDisk — storage temperature
# =========================================================================


def _lhm_storage_namespace() -> _FakeLhmNamespace:
    """Two storage rows (NVMe + SATA) each with a Temperature sensor, plus a
    non-storage row that must be ignored."""
    return _FakeLhmNamespace([
        _FakeLhmHardware(
            identifier="/nvme/0", name="Samsung 990 Pro", hw_type="Storage",
            sensors=[
                _FakeLhmSensor(name="Temperature", sensor_type="Temperature", value=44.0),
                _FakeLhmSensor(name="Used Space", sensor_type="Load", value=61.0),
            ],
        ),
        _FakeLhmHardware(
            identifier="/hdd/1", name="Crucial MX500", hw_type="Storage",
            sensors=[
                _FakeLhmSensor(name="Temperature", sensor_type="Temperature", value=39.0),
            ],
        ),
        _FakeLhmHardware(
            identifier="/intelcpu/0", name="i9", hw_type="Cpu",
            sensors=[_FakeLhmSensor(name="CPU Package", sensor_type="Temperature",
                                    value=80.0)],
        ),
    ])


def test_lhm_discover_disks_one_source_per_storage_row() -> None:
    ns = _lhm_storage_namespace()
    disks = discover_lhm_disks(handle_factory=lambda: ns)

    # Only the two Storage rows — the CPU row is not a disk.
    assert [d.key for d in disks] == ["lhm:nvme:0", "lhm:hdd:1"]
    by_key = {d.key: d for d in disks}
    assert by_key["lhm:nvme:0"].temp() == 44.0
    assert by_key["lhm:nvme:0"].name == "Samsung 990 Pro"
    assert by_key["lhm:hdd:1"].temp() == 39.0


def test_lhm_disk_temp_is_max_across_sensors() -> None:
    """A drive exposing multiple Temperature sensors reports the hottest."""
    ns = _FakeLhmNamespace([
        _FakeLhmHardware(
            identifier="/nvme/0", name="WD SN850X", hw_type="Storage",
            sensors=[
                _FakeLhmSensor(name="Temperature 1", sensor_type="Temperature", value=42.0),
                _FakeLhmSensor(name="Temperature 2", sensor_type="Temperature", value=57.0),
            ],
        ),
    ])
    disks = discover_lhm_disks(handle_factory=lambda: ns)

    assert disks[0].temp() == 57.0


def test_lhm_discover_disks_handles_missing_namespace() -> None:
    assert discover_lhm_disks(handle_factory=lambda: None) == []


def test_lhm_disk_temp_none_when_namespace_unavailable() -> None:
    """A constructed source whose namespace later goes away reads None, not raise."""
    from trcc.adapters.sensors._lhm import LhmDisk

    disk = LhmDisk("/nvme/0", "Samsung 990 Pro", handle_factory=lambda: None)
    assert disk.temp() is None
    assert disk.key == "lhm:nvme:0"


# =========================================================================
# HWiNFO — shared-memory layout
# =========================================================================


def _build_hwinfo_mmf(
    entries: list[tuple[int, int, str, float]],
    sensors: list[str] | None = None,
) -> bytes:
    """A minimal HWiNFO block -- the one encoder, ``_hwinfo.encode_mmf``.

    *entries* is a list of (entry_type, sensor_index, entry_name, value).
    *sensors* is a list of sensor section row names.
    """
    return encode_mmf(sensors or [], entries)


def test_hwinfo_parse_header_decodes_magic() -> None:
    buf = _build_hwinfo_mmf(entries=[], sensors=[])
    header = _parse_header(buf)
    assert header.magic == _HWINFO_MAGIC


def test_hwinfo_parse_header_accepts_real_hwinfo_signature() -> None:
    """The first header bytes HWiNFO 8.x actually writes are b"HWiS".

    Captured from a live ``Global\\HWiNFO_SENS_SM2`` (HWiNFO64 8.54):
    ``48 57 69 53 02 00 00 00 01 00 00 00``.  Built from raw bytes rather
    than from ``_HWINFO_MAGIC`` so a byte-swapped constant can't pass.
    """
    rest = struct.pack(
        _HEADER_FMT[0] + _HEADER_FMT[2:],
        2, 1, 0, _HEADER_SIZE, 0, 0, _HEADER_SIZE, 0, 0,
    )
    header = _parse_header(b"HWiS" + rest)
    assert header.version == 2


def test_hwinfo_parse_header_rejects_short_buffer() -> None:
    import pytest

    with pytest.raises(ValueError, match="too short"):
        _parse_header(b"\x00" * (_HEADER_SIZE - 1))


def test_hwinfo_parse_header_rejects_bad_magic() -> None:
    import pytest

    bad = struct.pack(_HEADER_FMT, 0xDEADBEEF, 0, 0, 0, _HEADER_SIZE, 0, 0, _HEADER_SIZE, 0, 0)
    with pytest.raises(ValueError, match="magic mismatch"):
        _parse_header(bad)


def test_hwinfo_snapshot_indexes_entries_and_values() -> None:
    """A snapshot built from the canned MMF buffer should surface live values."""
    buf = _build_hwinfo_mmf(
        sensors=["CPU [#0]: AMD Ryzen 9 7950X"],
        entries=[
            (TYPE_TEMP,  0, "CPU Package",  78.5),
            (TYPE_USAGE, 0, "Total CPU Usage", 42.0),
            (TYPE_CLOCK, 0, "CPU Core 1 Clock",  4900.0),
            (TYPE_POWER, 0, "CPU Package Power", 165.0),
        ],
    )
    snap = _snapshot_from_bytes(buf)
    assert snap.find(TYPE_TEMP, entry_name_contains="cpu package") == 78.5
    assert snap.find(TYPE_USAGE, entry_name_contains="total cpu usage") == 42.0
    assert snap.find(TYPE_CLOCK, entry_name_contains="cpu core") == 4900.0
    assert snap.find(TYPE_POWER, entry_name_contains="package power") == 165.0


def test_hwinfo_cpu_pulls_through_snapshot_factory() -> None:
    """HwinfoCpu reads from whatever snapshot the factory returns."""
    buf = _build_hwinfo_mmf(
        sensors=["CPU [#0]: AMD Ryzen 9 7950X"],
        entries=[
            (TYPE_TEMP,  0, "CPU Package",      72.0),
            (TYPE_TEMP,  0, "CPU Core 1",       65.0),
            (TYPE_USAGE, 0, "Total CPU Usage",  88.0),
            (TYPE_CLOCK, 0, "CPU Core 1 Clock", 5050.0),
            (TYPE_CLOCK, 0, "CPU Core 2 Clock", 5200.0),
            (TYPE_POWER, 0, "CPU Package Power", 142.0),
        ],
    )
    snap = _snapshot_from_bytes(buf)
    cpu = HwinfoCpu(snapshot_factory=lambda: snap)
    assert cpu.temp() == 72.0
    assert cpu.usage() == 88.0
    assert cpu.freq() == 5200.0     # max core clock
    assert cpu.power() == 142.0


def _hwinfo_cpu(*temps: tuple[str, float]) -> HwinfoCpu:
    snap = _snapshot_from_bytes(_build_hwinfo_mmf(
        sensors=["CPU [#0]"], entries=[(TYPE_TEMP, 0, name, v) for name, v in temps]))
    return HwinfoCpu(snapshot_factory=lambda: snap)


@pytest.mark.parametrize(("temps", "reading", "label"), [
    # Intel: the package row, named "Package" as PawnIO names it.
    ((("CPU Package", 72.0), ("CPU Core 1", 80.0)), 72.0, "Package"),
    # Ryzen, no offset: one "CPU (Tctl/Tdie)" row -- not the hotter CCD.
    ((("CPU (Tctl/Tdie)", 61.0), ("CPU CCD1 (Tdie)", 68.0)), 61.0, "Tctl"),
    # Ryzen with an offset: Tctl and Tdie separate; Tctl, as PawnIO and k10temp.
    ((("CPU (Tctl)", 70.0), ("CPU (Tdie)", 60.0)), 70.0, "Tctl"),
    # Nothing named: the hottest CPU row, and no label claimed for it.
    ((("CPU Core 1", 55.0), ("CPU Core 2", 58.0)), 58.0, ""),
])
def test_hwinfo_names_the_cpu_temperature_it_reads(
    temps: tuple[tuple[str, float], ...], reading: float, label: str,
) -> None:
    """On Ryzen HWiNFO has no "CPU Package": it took the hottest CPU row --
    a CCD or a core -- so the CPU temperature changed meaning with HWiNFO
    running, and was never labelled.

    MUTATION CHECK: drop the Tctl row -- the Ryzen cases read the CCD / Tctl
    unlabelled."""
    cpu = _hwinfo_cpu(*temps)
    assert (cpu.temp(), cpu.temp_label()) == (reading, label)


def test_hwinfo_reports_its_cpu_temperature_rows_once(caplog: pytest.LogCaptureFixture) -> None:
    """The Ryzen row names come from HWiNFO's forum, not a captured system, and
    a user may rename a row in HWiNFO: the first AMD `trcc report` shows the
    real names and which one TRCC reads.

    MUTATION CHECK: drop the report -- no line."""
    with caplog.at_level(logging.INFO, logger="trcc.adapters.sensors._hwinfo"):
        _hwinfo_cpu(("CPU (Tctl/Tdie)", 61.0), ("CPU CCD1 (Tdie)", 68.0))
        _hwinfo_cpu(("CPU Core 1", 55.0))
        HwinfoCpu(snapshot_factory=lambda: None)              # no HWiNFO: no line
    assert [r.getMessage() for r in caplog.records if "temperature rows" in r.getMessage()] == [
        "HwinfoCpu: HWiNFO's CPU temperature rows ['CPU (Tctl/Tdie)', 'CPU CCD1 (Tdie)'] "
        "-- TRCC reads the row named 'Tctl'",
        "HwinfoCpu: HWiNFO's CPU temperature rows ['CPU Core 1'] "
        "-- TRCC reads the hottest of them, unlabelled",
    ]


def test_hwinfo_cpu_returns_none_when_snapshot_factory_none() -> None:
    cpu = HwinfoCpu(snapshot_factory=lambda: None)
    assert cpu.temp() is None
    assert cpu.usage() is None
    assert cpu.freq() is None
    assert cpu.power() is None


def test_hwinfo_value_offset_constant_matches_layout() -> None:
    """Sanity: the value offset constant has to match the entry record layout."""
    assert _ENTRY_VALUE_OFFSET == 12 + _NAME_LEN * 2 + _UNIT_LEN


# =========================================================================
# Windows factory composes the chain correctly
# =========================================================================


# -- #344: the sensors only HWiNFO has on Windows ----------------------------
#
# The rows and the two DIMM readings are the reporter's (Misakivn, Ryzen 7
# 9800X3D, RTX 5070 Ti, 2x DDR5): "DDR5 DIMM [#1]/[#3] -> SPD Hub Temperature,
# 42.8 / 41.2 degC", "GPU Memory Junction Temperature".  The rows' full names
# carry more after the "[#n]" in HWiNFO; the reader keys on "DIMM" and "[#n]".
_HIS_ROWS = ["CPU [#0]: AMD Ryzen 7 9800X3D",
             "GPU [#0]: NVIDIA GeForce RTX 5070 Ti",
             "DDR5 DIMM [#1]", "DDR5 DIMM [#3]"]
_HIS_ENTRIES = [
    (TYPE_TEMP, 0, "CPU (Tctl/Tdie)", 63.6),
    (TYPE_TEMP, 1, "GPU Temperature", 34.0),
    (TYPE_TEMP, 1, "GPU Memory Junction Temperature", 46.0),
    (TYPE_TEMP, 1, "GPU Hot Spot Temperature", 44.0),
    (TYPE_TEMP, 2, "SPD Hub Temperature", 42.8),
    (TYPE_TEMP, 3, "SPD Hub Temperature", 41.2),
]


def _his_snapshot():
    return _snapshot_from_bytes(_build_hwinfo_mmf(_HIS_ENTRIES, _HIS_ROWS))


def test_hwinfo_lists_each_memory_module_it_publishes() -> None:
    """Windows had no DIMM temperature at all: only Linux's spd5118 driver fed
    the "DIMM n" sensors.  MUTATION CHECK: skip the "dimm" rows -> []."""
    from trcc.adapters.sensors._hwinfo import discover_hwinfo_dram

    snap = _his_snapshot()
    dram = discover_hwinfo_dram(snapshot_factory=lambda: snap)

    assert [(d.name, d.key, d.temp()) for d in dram] == [
        ("DIMM 1", "dimm:hwinfo1", 42.8), ("DIMM 3", "dimm:hwinfo3", 41.2)]


def test_a_module_reads_its_spd_hub_before_any_other_temperature() -> None:
    """A DDR5 row's SPD hub is the module's temperature; a row with no hub
    (DDR4) falls back to the temperature it does carry."""
    from trcc.adapters.sensors._hwinfo import discover_hwinfo_dram

    snap = _snapshot_from_bytes(_build_hwinfo_mmf(
        [(TYPE_TEMP, 0, "PMIC Temperature", 55.0),
         (TYPE_TEMP, 0, "SPD Hub Temperature", 42.0),
         (TYPE_TEMP, 1, "Temperature", 39.0)],
        ["DDR5 DIMM [#1]", "DDR4 DIMM [#2]"]))

    assert [d.temp() for d in discover_hwinfo_dram(snapshot_factory=lambda: snap)] == [
        42.0, 39.0]


def test_a_dimm_row_without_a_temperature_is_not_a_module() -> None:
    from trcc.adapters.sensors._hwinfo import TYPE_VOLTAGE, discover_hwinfo_dram

    snap = _snapshot_from_bytes(_build_hwinfo_mmf(
        [(TYPE_VOLTAGE, 0, "VDD", 1.1)], ["DDR5 DIMM [#1]"]))

    assert discover_hwinfo_dram(snapshot_factory=lambda: snap) == []
    assert discover_hwinfo_dram(snapshot_factory=lambda: None) == []


def test_hwinfo_gpu_reads_its_hot_spot_and_memory_junction() -> None:
    """NVML has neither on a GeForce; HWiNFO names both (#344)."""
    from trcc.adapters.sensors._hwinfo import HwinfoGpu

    snap = _his_snapshot()
    gpu = HwinfoGpu(_HIS_ROWS[1], discrete=True, snapshot_factory=lambda: snap)

    assert (gpu.temp(), gpu.hotspot(), gpu.mem_temp()) == (34.0, 44.0, 46.0)


def test_a_gpu_with_a_plain_memory_temperature_still_reads_it() -> None:
    from trcc.adapters.sensors._hwinfo import HwinfoGpu

    row = "GPU [#0]: AMD Radeon RX 7800 XT"
    snap = _snapshot_from_bytes(_build_hwinfo_mmf(
        [(TYPE_TEMP, 0, "GPU Memory Temperature", 70.0)], [row]))
    gpu = HwinfoGpu(row, discrete=True, snapshot_factory=lambda: snap)

    assert (gpu.hotspot(), gpu.mem_temp()) == (None, 70.0)


def test_windows_offers_his_modules_and_gpu_temperatures(monkeypatch) -> None:
    """His machine end to end: HWiNFO's block in, the sensor list out --
    what the picker lists and the overlay reads.  MUTATION CHECK: drop
    ``dram=`` in build_windows_sensors -> no DIMM ids."""
    from trcc.adapters.sensors import _hwinfo as hwmod
    from trcc.adapters.sensors import windows as win_factory

    monkeypatch.setattr(hwmod, "_shared_snapshot", _his_snapshot())
    for other in ("discover_nvidia_gpus", "discover_adl_gpus", "discover_igcl_gpus",
                  "discover_lhm_gpus", "discover_d3dkmt_gpus"):
        monkeypatch.setattr(win_factory, other, lambda: [])

    sensors = win_factory.build_windows_sensors()
    readings = sensors.read_all()
    names = {r.sensor_id: r.label for r in sensors.discover()}

    assert {k: readings[k] for k in (
        "memory:dimm:hwinfo1:temp", "memory:dimm:hwinfo3:temp", "memory:temp",
        "gpu:primary:hotspot:temp", "gpu:primary:mem:temp")} == {
        "memory:dimm:hwinfo1:temp": 42.8, "memory:dimm:hwinfo3:temp": 41.2,
        "memory:temp": 42.8,
        "gpu:primary:hotspot:temp": 44.0, "gpu:primary:mem:temp": 46.0}
    assert "DIMM 1" in names["memory:dimm:hwinfo1:temp"]


def test_build_windows_sensors_constructs_chain(monkeypatch) -> None:
    """build_windows_sensors composes the five-strategy chain, in order.

    We can't actually exercise HWiNFO/LHM/MSAcpi on Linux, but we can
    verify the factory wires them up without crashing — each strategy
    falls back to None on the dev box, the chain hands off to psutil.
    """
    from trcc.adapters.sensors import windows as win_factory

    # Force each Windows-specific factory to return None so no real WMI/MMF call happens
    monkeypatch.setattr(
        "trcc.adapters.sensors._msacpi._default_handle_factory",
        lambda: None,
    )
    monkeypatch.setattr(
        "trcc.adapters.sensors._lhm._default_handle_factory",
        lambda: None,
    )
    monkeypatch.setattr(
        "trcc.adapters.sensors._hwinfo._default_mapping_factory",
        lambda: None,
    )
    # Reset module-level HWiNFO snapshot cache so a previous test doesn't bleed in.
    from trcc.adapters.sensors import _hwinfo as hwmod
    hwmod._shared_snapshot = None

    sensors = win_factory.build_windows_sensors()
    cpu = sensors.cpu()
    # PawnIO second: a running HWiNFO still wins, a user's old LHM still reads
    # (MUTATION CHECK: drop PawnioCpu from the chain).  PDH before psutil: its
    # Windows clock is the base one (#339; MUTATION CHECK: swap the two).
    from trcc.adapters.sensors.chain import CpuSourceChain
    assert isinstance(cpu, CpuSourceChain)
    assert [type(s).__name__ for s in cpu._sources] == [
        "HwinfoCpu", "PawnioCpu", "LhmCpu", "WmiAcpiCpu", "PdhCpu", "PsutilCpu"]
    # The chain falls through to PsutilCpu, which always answers usage on linux/win
    assert cpu.usage() is not None      # psutil baseline
    # Temp may be None on a VM/dev box; just verify no exception
    cpu.temp()


# =========================================================================
# #131 regression — WMI handle must be born on the READING thread
# =========================================================================


def test_lhm_handle_created_lazily_on_reading_thread() -> None:
    """The WMI handle a source reads through is created on the thread that
    READS (the poll thread), not the construction thread.  COM objects are
    apartment-bound; reusing a main-thread handle on the poll thread is
    issue #131.  The deferred handle_factory proves it structurally without
    needing real COM.
    """
    creating_threads: list[int] = []

    def factory() -> _FakeLhmNamespace:
        creating_threads.append(threading.get_ident())
        return _lhm_cpu_namespace()

    cpu = LhmCpu(handle_factory=factory)
    # Construction must NOT create a handle — no eager main-thread handle.
    assert creating_threads == [], "handle created eagerly at construction"

    main_id = threading.get_ident()
    read: dict[str, Any] = {}

    def do_read() -> None:
        read["temp"] = cpu.temp()
        read["thread"] = threading.get_ident()

    worker = threading.Thread(target=do_read)
    worker.start()
    worker.join(timeout=5)

    assert read["temp"] == 78.0                      # the read actually ran
    assert read["thread"] != main_id                 # on a different thread
    # Every handle the source used was created on the reading thread.
    assert creating_threads, "no handle created during the read"
    assert all(t == read["thread"] for t in creating_threads)


def test_aggregator_enters_thread_context_on_poll_thread() -> None:
    """BaselineSensors wraps its poll loop in the injected thread context,
    entered ON the poll thread — this is where Windows opens its COM
    apartment so WMI reads work off the main thread.
    """
    entered = threading.Event()
    record: dict[str, int] = {}

    class _RecordingCtx:
        def __enter__(self) -> None:
            record["thread"] = threading.get_ident()
            entered.set()

        def __exit__(self, *exc: object) -> None:
            return None

    sensors = BaselineSensors(
        cpu=FakeCpu(), memory=FakeMemory(), gpus=[], fans=[],
        thread_context=_RecordingCtx,
    )
    main_id = threading.get_ident()
    sensors.start_polling(0.5)
    try:
        assert entered.wait(timeout=5), "thread context never entered"
    finally:
        sensors.stop_polling()

    assert record["thread"] != main_id    # entered on the poll thread, not main


# ── housekeeping ─────────────────────────────────────────────────────


_ = Any  # quiet ruff if Any falls out of use


def test_msacpi_does_not_ask_again_after_finding_nothing() -> None:
    """No handle, or no thermal zones: None for good -- not a fresh WMI
    connect on every sensor read.

    MUTATION CHECK: drop the short-circuit in ``temp`` and the factory is
    asked on every read.
    """
    asked: list[int] = []

    def no_handle() -> None:
        asked.append(1)
        return None

    cpu = WmiAcpiCpu(handle_factory=no_handle)

    assert [cpu.temp() for _ in range(3)] == [None, None, None]
    assert asked == [1]


def test_a_failed_wmi_handle_is_remembered_on_its_thread(monkeypatch) -> None:
    """The default factory cached ``None`` for a failure, and ``None`` also
    meant "not tried", so it reconnected on every call.

    MUTATION CHECK: cache ``None`` again and ``wmi.WMI`` runs every call.
    """
    import sys
    import types

    from trcc.adapters.sensors import _msacpi

    tries: list[int] = []

    def refuse(**_kw: Any) -> None:
        tries.append(1)
        raise RuntimeError("namespace refused")

    monkeypatch.setitem(sys.modules, "wmi", types.SimpleNamespace(WMI=refuse))
    seen: list[Any] = []

    def on_fresh_thread() -> None:      # a thread of its own: the cache is per thread
        seen.extend(_msacpi._default_handle_factory() for _ in range(3))

    t = threading.Thread(target=on_fresh_thread)
    t.start()
    t.join()

    assert seen == [None, None, None]
    assert tries == [1]


# ── The HWiNFO mapping keeps a 64-bit view address ──────────────────────
#
# ctypes' default return type is a C int, so without restype=c_void_p a
# 64-bit Windows process got MapViewOfFile's address truncated and read()
# copied from wherever that pointed -- a crash, not an exception.  Legacy set
# the prototypes; the rebuild dropped them.  Off Windows this cannot run the
# real call, so it pins the prototypes and the address read() is handed.

_HIGH_VIEW = 0x7FF6_1234_5000          # above 4 GiB: a C int cannot hold it


class _FakeFn:
    def __init__(self, result: int) -> None:
        self.result = result
        self.restype: Any = None
        self.argtypes: Any = None
        self.calls: list[tuple] = []

    def __call__(self, *args: Any) -> int:
        self.calls.append(args)
        return self.result


class _FakeKernel32:
    def __init__(self) -> None:
        self.OpenFileMappingW = _FakeFn(0x1F4)
        self.MapViewOfFile = _FakeFn(_HIGH_VIEW)
        self.UnmapViewOfFile = _FakeFn(1)
        self.CloseHandle = _FakeFn(1)


def _windows_mapping(monkeypatch) -> tuple[Any, _FakeKernel32, list]:
    import ctypes
    import sys as _sys

    from trcc.adapters.sensors._hwinfo import _HWiNFOMapping

    k32 = _FakeKernel32()
    opened: list = []

    def fake_windll(name: str, use_last_error: bool = False) -> _FakeKernel32:
        opened.append((name, use_last_error))
        return k32

    copies: list = []
    monkeypatch.setattr(_sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", fake_windll, raising=False)
    monkeypatch.setattr(ctypes, "memmove",
                        lambda dst, src, n: copies.append((src, n)))
    mapping = _HWiNFOMapping()
    return mapping, k32, [opened, copies]


def test_the_hwinfo_view_address_is_never_truncated(monkeypatch) -> None:
    import ctypes

    mapping, k32, (opened, copies) = _windows_mapping(monkeypatch)
    assert opened == [("kernel32", True)]
    assert k32.OpenFileMappingW.restype is ctypes.c_void_p
    assert k32.MapViewOfFile.restype is ctypes.c_void_p
    assert k32.UnmapViewOfFile.argtypes == [ctypes.c_void_p]
    assert k32.CloseHandle.argtypes == [ctypes.c_void_p]

    mapping.read(16, 4)
    assert copies == [(_HIGH_VIEW + 16, 4)]

    mapping.close()
    assert k32.UnmapViewOfFile.calls == [(_HIGH_VIEW,)]
    assert k32.CloseHandle.calls == [(0x1F4,)]
