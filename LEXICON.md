# TRCC Linux — Lexicon

Shared terminology so everyone uses the same names.

## Devices & Protocols
| Term | Meaning |
|------|---------|
| **SCSI** | USB mass-storage protocol used to send LCD frames (RGB565) |
| **HID** | USB Human Interface Device protocol — handshake, resolution detection |
| **LED** | RGB LED control protocol via HID (effects, colors, zones) |
| **Bulk** | Raw USB vendor-specific bulk transfer protocol (GrandVision/Mjolnir Vision) |
| **LY** | USB bulk protocol for LY-type LCDs (0416:5408/5409), chunked 512-byte frames |
| **PM** | Product Model byte from HID handshake — identifies device variant |
| **SUB** | The handshake byte beside PM (the C#'s `receive[5]`, `UCDevice.cs:1114`) — with PM it picks the model and how the panel is mounted |
| **FBL** | Firmware Byte Layout — maps PM to screen resolution |
| **PID** | USB Product ID (e.g., `0x5302`, `0x8001`) |
| **VID** | USB Vendor ID — TRCC's coolers use `0x0416` (Winbond), `0x0418`, `0x0402`, `0x87AD` and `0x87CD` |

## Theme System
| Term | Meaning |
|------|---------|
| **Local theme** | User-saved theme on disk (tab 1) — directory with `00.png`, `config1.dc` |
| **Cloud theme** | Downloadable MP4 video from Thermalright's czhorde.com / czhorde.cc servers (tab 2) |
| **Mask** | Overlay layout template downloaded from cloud (tab 3) — `zt{resolution}/` |
| **config1.dc** | Binary overlay config file — text positions, fonts, sensor bindings |
| **Reference theme** | A theme whose manifest names its background/mask by a path relative to a data root (`web/{w}{h}/<id>`) instead of bundling the bytes — resolved user library first, then the default/cloud library (`adapters/theme/filesystem.py`) |
| **.tr file** | Theme export/import archive format |
| **Layer** | One thing drawn on a panel's upright canvas, over what is below it — the background, the mask, the text/metric/clock elements, the split overlay, the cast's audio bars. Every one is a child of `Layer` (`services/layers.py`): `key()` says what it shows, `draw()` puts it on the canvas. Rotation, brightness and the wire encode are NOT layers — they turn the finished picture into what the panel receives |

## GUI Components
| Term | Meaning |
|------|---------|
| **UCPreview** | Main preview panel (500x500) showing current LCD frame |
| **UCThemeLocal** | Local themes browser (tab 1) |
| **UCThemeWeb** | Cloud themes browser (tab 2) |
| **UCThemeMask** | Cloud masks browser (tab 3) |
| **UCThemeSetting** | Overlay editor / display mode panels (thin orchestrator + re-exports) |
| **OverlayElementWidget** | Single 60x60 overlay grid cell (`overlay_element.py`) |
| **OverlayGridPanel** | 7x6 grid managing overlay elements (`overlay_grid.py`) |
| **ColorPickerPanel** | RGB color picker, XY position, font selector (`color_and_add_panels.py`) |
| **AddElementPanel** | Create new overlay elements by type (`color_and_add_panels.py`) |
| **DataTablePanel** | Context-sensitive format controls (`display_mode_panels.py`) |
| **DisplayModePanel** | Toggle + action buttons for display modes (`display_mode_panels.py`) |
| **ScreenCastPanel** | Screen capture with coordinate inputs (`display_mode_panels.py`) |
| **UCDevice** | Device sidebar with detection and selection |
| **UCLedControl** | LED RGB control panel (every style in `LED_STYLES`, `core/led_models.py`) |
| **UCScreenLED** | LED segment visualization (colored circles) |
| **Slideshow** | An LCD's auto-rotating themes (`SlideshowService`, `SlideshowDriver`, `SetSlideshow`) |
| **Carousel** | The LED segment display's page/zone rotation (an LCD's rotating themes are the **Slideshow**) |
| **Screencast** | Live screen capture sent to LCD |

## Data Flow
| Term | Meaning |
|------|---------|
| **On-demand download** | Archives fetched from GitHub raw at runtime when not found locally |
| **Theme archive** | `theme{W}{H}.7z` (plus an optional variant suffix, e.g. `theme1600720l.7z`) — bundled theme images per resolution |
| **Web archive** | `{W}{H}.7z` — cloud theme preview PNGs |
| **Mask archive** | `zt{W}{H}.7z` — cloud mask overlay templates |
| **RGB565** | 16-bit pixel format (5R/6G/5B) sent to LCD via SCSI |
| **User content** | An asset the USER authored, under `user_content_dir()` (`~/.trcc-user/`) — arrives at NATIVE resolution, so the compositor scales it by `DeviceSettings.fit_mode`. `Paths.is_user_content(path)` is the ONE place this is decided |
| **Program content** | Shipped or cloud-downloaded, under `data_dir()` (`~/.trcc/data/`) — pre-authored AT the device canvas, so it takes the C# native-or-black width test (`Renderer.bg_fit`), never a letterbox |
| **Origin** | Which of the two a given surface is. It travels WITH the surface (`RenderContent.background_is_user`, `Playback.is_user_content`), decided by whoever resolved it — never re-derived downstream |

## Settings Tab
| Term | Meaning |
|------|---------|
| **`_update_selected(**fields)`** | Single handler for all overlay config changes — updates selected element and propagates |
| **`require_mode`** | Optional guard in `_update_selected` — only applies update if element's `mode` matches |
| **`mode_sub`** | Sub-format selector within a mode (e.g., 0=24H, 1=12H for time) |

## Directories
| Term | Meaning |
|------|---------|
| **`Paths`** | ABC in `core/ports/paths.py` — every location below is one of its methods. Each `Platform` returns its concrete `Paths`; the examples are Linux's |
| **`config_dir()`** | Application config (`~/.trcc/`) — `trcc.json` (settings, `CONFIG_FILE` in `services/settings.py`), `trcc.log`, TLS certs, LED probe cache |
| **`data_dir()`** | `config_dir()/data` (`~/.trcc/data/`) — program/cloud content downloaded at runtime |
| **`user_content_dir()`** | `~/.trcc-user/` — what the user authored |
| **`user_data_dir()`** | `user_content_dir()/data` (`~/.trcc-user/data/`) — the user tree, laid out like `data_dir()` |
| **`src/trcc/data/`** | The `.7z` archives in the repo — the source `adapters/repo/data_install.py` downloads from (GitHub raw); not shipped in the wheel |

## Versioning
| Term | Meaning |
|------|---------|
| **Major** | First digit (`X.0.0`) — breaking changes, major architectural shifts |
| **Minor** | Second digit (`0.X.0`) — new features, device support, significant enhancements |
| **Patch** | Third digit (`0.0.X`) — bug fixes, small corrections, no new features |

## The App's jobs (since v9.12.3)
The `App` owns them and keeps its bus; each job is one class. The meanings are the classes' own docstrings.

| Term | Meaning |
|------|---------|
| **Connections** | The App's attached devices, their connections and their send workers -- attach, connect, the coldplug, hotplug, reconnect, a released unit (`services/connections.py`) |
| **SendWorkers** | The send worker of each attached panel, by key, and their scheduler -- one thread owns each panel's wire (`services/send_workers.py`) |
| **PanelPrime** | Shows each attached panel's saved display when it is blank, in a session only (`services/panel_prime.py`) |
| **PanelDrawing** | What a module draws on a panel: its background, the Box over a theme, a theme's module element (`services/panel_drawing.py`) |
| **ModuleFeeds** | What flows between a running module and the App: events, panel pictures, readings, metrics, cooler colours (`services/module_feeds.py`) |
| **ModuleResources** | What a module may borrow: settings, sound, GPU, files, lighting hardware, memory password, network (`services/module_resources.py`) |
| **ModuleCatalog** | Every module, the runner that switches them, and the installer (`module_catalog.py`) |
| **OrientationReload** | Reloads a turned panel's theme, background and mask (`orientation_reload.py`) |
| **PreviewBackfill** | Gives a landed install's cloud videos their tile GIFs (`services/preview_backfill.py`) |
| **UpdateCheck** | The update watch's check, and its report to every window (`services/update_check.py`) |
| **DrawingServices · FeedServices · ResourceServices** | The three narrow ports a module's host calls -- what it draws, what flows, what it borrows -- bundled as **ModuleServices** (`core/ports/modules.py`) |
| **wire_ab** | `dev/tools/wire_ab.py`: runs two TRCC trees' real App on a mock panel and diffs every USB read and write -- how "release X drew, Y does not" is answered (#343) |
| **hid_path_probe** | `dev/tools/hid_path_probe.py`: connects a real panel with TRCC's `HidLcd` and streams a picture down ONE path (`--via bulk`, `--via bulk --poll-in`, `--via hidapi`) so the person at the panel can say which path draws -- for blank firmware-4.07 panels (#343, #267) |

## The bus, the drivers and modules
Every UI speaks to the App through one bus. The meanings are the classes' own docstrings.

| Term | Meaning |
|------|---------|
| **Command** | A user action: one `execute`, one `Result` (`core/commands/_base.py`) |
| **Query** | A question -- a Command that answers and changes nothing (`core/commands/_base.py`) |
| **Result** | What every Command returns, or a subclass of it (`core/results.py`) |
| **UsbBackendMissing** | No libusb-1.0 under pyusb, so no USB device can be listed or opened; `App.dispatch` answers it as the Command's own failed Result, so the App stays up (`core/errors.py`) |
| **CommandBus** | What every UI talks to: send a Command, observe the bus. `App`, `AppProxy` and every `UserInterface` are one (`core/ports/sending.py`) |
| **AppProxy** | A UI's handle on the shared App: forwards every `dispatch` to it over the socket or pipe (`proxy.py`) |
| **DeviceSender** | Serializes writes to one device and keeps volatile wires alive (`services/device_sender.py`) |
| **BaseSendTask** | A send task driven on a fixed cadence for one device; the base of the drivers below (`services/_send_task.py`) |
| **SourceDriver** | Sends one panel's live picture -- screencast, stream or audio visual -- every tick (`services/source_driver.py`) |
| **InsetDriver** | Sends a panel's theme with a module's Box over it, at the Box's rate, while the Box drives the panel (`services/source_driver.py`) |
| **Module** | One feature a user switches on or off on the Modules page, in every UI (`core/ports/modules.py`) |
| **ModuleHost** | What a module may do to the App, and nothing more -- one small port per capability (`core/ports/modules.py`) |
| **BaseModule** | What a module extends; registers itself under the `key=` it names (`adapters/modules/_base.py`) |

## Adapters (Hexagonal Architecture)
| Term | Meaning |
|------|---------|
| **ui/hudgui/** | hudgui (`trcc hud`) — the gui redesigned as a HUD: a menu bar, the live panel preview, one panel at a time dropping down over it |
| **ui/settings_panel/** | The settings panel gui and hudgui share (theme settings, overlay grid, colour picker) |
| **adapters/device/** | One `Device` subclass per wire (SCSI, HID, Bulk, LY, LED) + their transports |
| **adapters/system/** | Per-OS `Platform` subclasses (linux, windows, macos, bsd) + OS integration (udev, autostart, polkit, SELinux) |
| **adapters/sensors/** | Sensor sources (hwmon, LHM, SMC, NVML, psutil, …), composed into one view by `aggregator.py` |
| **adapters/diagnostics/** | `trcc report`, doctor, health checks |
| **adapters/theme/** | Themes on disk (`filesystem.py`) + the cloud catalog (`cloud.py`) |
| **adapters/repo/** | Data-archive download from GitHub (`data_install.py`, `github_releases.py`, `http.py`) |
| **adapters/infra/** | Infrastructure I/O — logging, IPC sockets/pipes, TLS, background runners (data install, video export), send scheduler |
| **services/** | Core hexagon — pure Python business logic, no framework deps. Strict DI — adapters are required constructor arguments. |
| **Composition root** | `_boot.trcc()` returns the App every UI dispatches on — an `AppProxy` to the shared App, or an in-process `App` when `_boot._local_reason` names a reason. `App` (`app.py`) builds the services with their adapters and owns the one Command bus |
| **Strict DI** | Services take their adapters as required constructor arguments (no defaults, no lazy fallback imports); core/ and services/ import no adapter (`tests/test_architecture_boundaries.py`). |
| **Platform** | ABC in `core/ports/platform.py`; per-OS subclass in `adapters/system/`, picked by `current_platform()`. Its `paths()` returns the OS's `Paths` (see Directories) |
