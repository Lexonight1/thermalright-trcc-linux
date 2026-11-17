"""Ports — ABCs that adapters implement.

Pure contract definitions.  Adapter implementations live in
`trcc.adapters.*`.  Services and App depend on these ABCs, never on
concrete implementations.

One module per port family; this package re-exports every public name so
callers keep importing ``from trcc.core.ports import X``.
"""
from __future__ import annotations

from .content import ContentStore, SingleFileTheme
from .data import CloudCatalog, DataInstaller
from .device import Device
from .diagnostics import Diagnostics, TlsIdentity
from .modules import (
    BackgroundKind,
    BackgroundPort,
    CaptureFailed,
    CaptureNotReady,
    FilesPort,
    FrameSource,
    FramesPort,
    GlSurface,
    GpuPort,
    HardwarePort,
    LedSource,
    LightsPort,
    MetricsPort,
    Module,
    ModuleHost,
    ModuleServices,
    ModuleStore,
    NetworkPort,
    PanelsPort,
    PasswordPort,
    ReadingsPort,
    ScreenCapture,
    SettingsPort,
    SignatureChecker,
    SoundInput,
    SoundPort,
    ThemesPort,
)
from .paths import Paths
from .platform import (
    AutostartManager,
    HotplugMonitor,
    HttpFetcher,
    IpcChannel,
    PackageManager,
    Platform,
)
from .render import Renderer
from .rgb import (
    SMBUS_BLOCK_MAX,
    AppService,
    ModuleDevices,
    OpenModuleDevices,
    RamAccess,
    RgbHardware,
    SmBus,
)
from .sending import (
    CommandBus,
    DataInstallRunner,
    DetectDevicesFn,
    SendScheduler,
    SendTask,
    VideoExportRunner,
)
from .sensors import (
    BoardTempSource,
    CpuSource,
    DiskSource,
    DramSource,
    FanSource,
    GpuSource,
    IdentifiedSource,
    MemorySource,
    QuantitySource,
    SensorEnumerator,
    VoltageSource,
)
from .transports import BulkTransport, ScsiTransport, T, Transport, WriteBuffer
from .video import PreviewRun, VideoDecode, VideoTool

__all__ = [
    "SMBUS_BLOCK_MAX",
    "AppService",
    "AutostartManager",
    "BackgroundKind",
    "BackgroundPort",
    "BoardTempSource",
    "BulkTransport",
    "CaptureFailed",
    "CaptureNotReady",
    "CloudCatalog",
    "CommandBus",
    "ContentStore",
    "CpuSource",
    "DataInstallRunner",
    "DataInstaller",
    "DetectDevicesFn",
    "Device",
    "Diagnostics",
    "DiskSource",
    "DramSource",
    "FanSource",
    "FilesPort",
    "FrameSource",
    "FramesPort",
    "GlSurface",
    "GpuPort",
    "GpuSource",
    "HardwarePort",
    "HotplugMonitor",
    "HttpFetcher",
    "IdentifiedSource",
    "IpcChannel",
    "LedSource",
    "LightsPort",
    "MemorySource",
    "MetricsPort",
    "Module",
    "ModuleDevices",
    "ModuleHost",
    "ModuleServices",
    "ModuleStore",
    "NetworkPort",
    "OpenModuleDevices",
    "PackageManager",
    "PanelsPort",
    "PasswordPort",
    "Paths",
    "Platform",
    "PreviewRun",
    "QuantitySource",
    "RamAccess",
    "ReadingsPort",
    "Renderer",
    "RgbHardware",
    "ScreenCapture",
    "ScsiTransport",
    "SendScheduler",
    "SendTask",
    "SensorEnumerator",
    "SettingsPort",
    "SignatureChecker",
    "SingleFileTheme",
    "SmBus",
    "SoundInput",
    "SoundPort",
    "T",
    "ThemesPort",
    "TlsIdentity",
    "Transport",
    "VideoDecode",
    "VideoExportRunner",
    "VideoTool",
    "VoltageSource",
    "WriteBuffer",
]
