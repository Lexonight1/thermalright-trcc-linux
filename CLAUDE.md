# TRCC Linux — Claude Code Project Instructions

Rules that stay true. Handoff state lives in memory, not here. The full
pre-consolidation text (every dated story behind these rules) is archived at
`memory/sessions/2026-12-22-claudemd-before-consolidation.md`.

## Session start

Memory base:
`/home/ignorant/.claude/projects/-home-ignorant-Desktop-projects-thermalright-trcc-linux/memory/`

1. **Read `memory/SESSION.md`** — the one live handoff: tree state, what the
   last session pushed, where to resume.
2. **Read `memory/MEMORY.md`** — the index of topic files; open the ones the
   task touches. The index is truncated when loaded; the linked files hold the
   detail.
3. **History on demand** — past handoffs are in `memory/sessions/` (dated,
   immutable).

**Re-investigate the resume item before executing it.** A session plan is
hand-written and ungated prose, and this project keeps finding such prose
wrong (2026-09-03: five false claims in one session, including in this file).
Re-measure the claims it rests on — run the tool, open the body, dispatch the
Command — and say out loud what the re-investigation changed. Generated and
gated docs (`doc/REFERENCE_*.md`) stay correct; hand-written ones drift.

**Wrap-up:** before overwriting `SESSION.md`, copy it to
`memory/sessions/YYYY-MM-DD-<slug>.md` and index it in that folder's README.
Durable facts go to topic files + `MEMORY.md`, never into `SESSION.md`.

## Honesty — no progress theater

The user's time is the constraint. Sessions on the rebuild once ended with
"Phase X complete" summaries while an audit showed ~45% Command coverage —
lying by omission.

- **Status comes from artifacts, not summaries.** A feature is done when its
  audit row flips MISSING → WIRED *and* it does what legacy did on real
  hardware.
- End every session with: **Ported this session** · **Verified working** ·
  **Still missing in this area**. If "verified" is shorter than "ported", say so.
- **Banned phrases:** "feature parity" (unless every audit row is WIRED), "the
  architecture is in place", "we're done with X", "pattern works end-to-end",
  "Phase X complete". No phase or milestone names.
- If the user catches drift, own it plainly the first time.
- **"Reporter-gated" needs proof.** First check whether a mock or harness can
  verify it (`tests/mock_platform.py`, `dev/mock_gui.py`, `dev/devices.json`).
- **Legacy audits are inventories, not greps.** Read the legacy module end to
  end and list its capabilities: "legacy had A,B,C,D; we kept A,B; C,D dropped —
  evidence: lines".
- **Grep locates code; it never concludes about it.** To claim "wired", trace
  the data through every hop (signal → handler → Command → service → render)
  and confirm each passes the right shape. To claim "dead", read every
  consumer's body. See `memory/feedback_grep_is_not_understanding.md`.

## Source tree

- **`src/trcc/`** is the shipping codebase and the only tree on `main`
  (hexagonal, one Command bus, ABCs at each port). `python -m trcc gui` runs it.
- **The legacy tree lives on the `legacy` branch** only. Consult it with
  `git show legacy:<path>`; nothing on `main` imports `trcc.legacy`.
- `tests/` exercises the shipping tree. `dev/smoke_full_pipeline.py` is the
  broad smoke; `dev/tools/diagnose_metrics.py` checks metrics → render → preview.
- **Never invent file names.** Theme dirs use the legacy convention: `00.png`
  (background), `01.png` (mask), `Theme.png` (thumbnail, never rendered),
  `config1.dc` (binary layout), `Theme.{mp4,mov,webm,zt}` (video). Diverging
  from legacy filenames, DC layout, handshake parsing or variant lookup is a
  bug until proven otherwise — fix by reading legacy / the decompile.

### Paths on disk

- `~/.trcc/data/` — program/cloud data, downloaded at runtime, **pre-scaled to
  the device canvas**, read-only to the user.
- `~/.trcc-user/data/` — user-authored themes, backgrounds, masks at **native
  resolution**; the render scales them via `fit_mode`.

`PlayVideo` decodes native for `path.is_relative_to(paths.user_content_dir())`,
canvas-size otherwise. The same axis applies wherever "authored for this
device vs authored by the user" matters.

**"Online themes" are masks.** The GUI's online-themes tab shows masks from
`~/.trcc/data/web/zt{w}{h}/<mask_id>/` (`01.png` + a DC). A click dispatches
`ApplyMask`, which can chain `LoadTheme → ApplyMask + PlayVideo`. Never call
them "cloud themes".

## The C# oracle

We port **one** release, and the code names it: `ORACLE_VERSION` in
`dev/decompiler/core/csharp.py` (the full four-part `AssemblyVersion`).
`ORACLE_RELEASE` and `DECOMPILE_ROOT` (`~/Downloads/TRCC_{release}_decompiled`,
override `TRCC_DECOMPILE`) derive from it; `assembly_version()` reads the
tree's own version. `tests/test_oracle_version.py` fails on a wrong tree.
**Never spell the release or path anywhere else** — import the constant. A
version label written twice drifts; reading the wrong release once told a
reporter his cooler was broken on Windows when it was not.

A reading from any other release is not evidence and must not reach a commit,
doc or reporter.

**Authority is asymmetric — check the date before citing it.** We built from
2.1.4 (Dec 2025 – Jan 2026; our first commit is 2026-02-05). Later managed
assemblies post-date our public release, so where the vendor may have copied
us, agreeing with them proves nothing; disagreeing is still informative.
Native binaries are datable (`USBLCD.exe` 2024-03-25, so
`dev/decompiler/AUDIT_SCSI.md` is independent). .NET timestamps are content
hashes — never cite them as dates. Real glass is the only unconditional
oracle. See `memory/project_the_oracle_authority_is_asymmetric.md`.

**Porting from C#:** take *what* the protocol does (bytes, handshakes, quirks)
and write it in this architecture — no switch-statement god classes, no
mutable static state, no stringly-typed APIs.

## The vision: one App, thin UIs

The maintainer's target (2026-09-29); it outranks convenience in any one UI.

One App process owns every panel, every loop that sends to one (render, video,
screencast, slideshow, keepalive) and all state. gui, hudgui, qtgui, CLI and API
are remote controls: any can run at once, any can change a device, each follows
what the others did, and the last Command wins. Starting any UI finds the App
or starts it; the App outlives every UI. In-process (tests, an OS without
local sockets) is the same App behind the same `CommandBus` port.

What the user experiences — requirements:
- **No daemon to know about.** No env flag, no second command.
- **Opening a UI changes nothing on the panel.** It attaches and shows what is
  playing; it never reloads, restarts or blanks it.
- **Closing a window is not quitting.** Window close or tray Exit closes that
  UI; panels keep playing. `trcc kill` is the one way to quit: it stops the App,
  panels sleep, every UI closes. If the App crashes, each UI restarts it.
- **Every UI shows the same truth**, read from the App.
- **A failure shows where the user is looking**, never only in a log.
- **An upgrade does not strand the user:** a UI finding an older App restarts
  it, keeping what the panels show.
- **One report:** `trcc report` covers the App and every UI.

A UI owns widgets, layout, view state, input → Commands, and drawing what
Queries and events report. It never owns a loop or timer that feeds a device,
a copy of App state treated as truth, or a decision about what a device shows.

**Three questions for any change:**
1. Would it work if this UI were another process? Only `dispatch`, `events`,
   `remote` cross — no `app.settings`, no `app.platform`, no shared objects.
2. If another UI changed the same thing, would this one notice?
3. If this UI closed now, would the device keep doing what the user asked?

A change failing one moves away from the vision even if it fixes the bug; the
fix goes in the App. Existing violations are debt, not precedent — move them
into the App, never copy them. Status: `memory/project_one_app_many_uis.md`.

## Architecture

The full picture is `doc/GUIDE_ARCHITECTURE.md` (layers, composition root,
shared App vs in-process, lifecycle, IPC wire, Command bus, events,
registries, display pipeline, presentation layer). Every port — what to
implement, what you inherit, who implements it — is the generated
`doc/REFERENCE_PORTS.md`; every Command is `doc/REFERENCE_COMMANDS.md`. Never
draw an ABC tree or port table by hand here: two hand-drawn ones named 17
classes that did not exist.

Essentials:
- **Composition root:** every UI calls `trcc._boot.trcc()` and gets an
  `AppProxy` to the shared App, or an in-process `App` for a reason
  `_boot._local_reason` names (`TRCC_DAEMON` ≠ `1`, no IPC channel, root raised
  from a user via sudo/pkexec/doas, a stand-in platform) or when the App fails
  to start (WARNING). The one surface is `app.dispatch(SomeCommand(...))`.
- **`AppProxy` exposes only the `CommandBus` port** (`dispatch`, `events`,
  `remote`, `on_app_gone`) plus `close`. Everything else raises — reach App
  state through a Command or Query.
- **Two registries, one idiom** (`core/factory.py` `Registry`): `PLATFORMS`
  (`adapters/system/_base.py`, keyed by `sys.platform`, falls back to linux +
  warns) and `DEVICES` (`adapters/device/_base.py`, keyed by `Wire`, raises).
  A subclass names its key in its class line —
  `class ScsiLcd(BaseDevice[ScsiTransport], wire=Wire.SCSI)` — and
  `__init_subclass__` registers it. No key = intermediate base. New OS or wire =
  one subclass in one new file; a new kernel interface = one row in
  `BaseOS._transport_openers`. Verify with `dev/smoke_factories.py`.
- **Adding a cooler is a row in `core/registry.py`.**
- **Settings** (`services/settings.py`): one `Settings` per App, persisted to
  `trcc.json` (atomic, schema-versioned). Widgets never keep copies.

### Data ownership

Every piece of data has one owner; a second owner is a bug.

| Data | Owner |
|---|---|
| Domain enums, dataclasses, constants (`HARDWARE_METRICS`, `TIME_FORMATS`) | `core/models.py` |
| Panel / protocol constants (`FBL_PROFILES`, `ENCODE_ROTATIONS`) | `core/protocol.py` |
| Locale + asset-suffix maps (`LOCALE_TO_LANG`, `ISO_TO_LEGACY`) | `core/i18n.py` |
| LED style catalog (`LED_STYLES`) | `core/led_models.py` |
| Device registry (`ALL_DEVICES`) | `core/registry.py` |
| Mutable app state | `Settings` (`services/settings.py`) |
| GUI asset resolution | `Assets` (`ui/gui/assets.py`) — no manual `f"{name}.png"` |
| Business logic | `services/` — pure Python, no Qt |
| View state | each widget |

### Adding things

- **Domain data:** search `core/` first; add it beside its kind (see table).
- **App state:** a field on `AppSettings` (`services/settings.py`),
  `DeviceSettings` (`core/models.py`) or `LedDeviceSettings`
  (`core/led_models.py`), plus a public `set_X()` that takes `self._lock`,
  mutates, and calls `self._save()`. A daemon-mode UI reads it through a Query.
- **Assets:** GUI skin images in `src/trcc/ui/gui/assets/` (what `Assets`
  loads); packaging/system assets (fonts, icons, `.desktop`, polkit, systemd,
  LHM config) in `src/trcc/assets/`. Reference by base name; localized variants
  are `{base}{lang}.png` via `Assets.get_localized()`.

### Rules

- **Dependencies point inward only:** adapters → services → core. Core and
  services never import adapters; no lazy fallback imports (`RuntimeError` if
  not injected). Composition roots wire concrete classes.
- **ABCs at architectural boundaries**, even with one implementation. ABC =
  contract + shared behaviour, no `IFoo` + `AbstractFoo` split. No
  `typing.Protocol` unless third-party plugins need it. `QFrame` + `ABC`
  conflicts — use `__init_subclass__` (see `BasePanel`).
- **SOLID:** SRP (services logic, views rendering, models data); OCP (new device
  = registry row); LSP (no fake implementations); DIP (inject at runtime).
- **No workarounds:** find the root cause. No silent degradation, no
  environment sniffing, no dual code paths.

## Logging

**Every function gets a log line — new code and old code you touch.**
`trcc report` pastes the log, and for hardware we do not own that paste is the
whole diagnosis.

Gated by `tests/test_logging_coverage.py`, a ratchet: a new silent function
fails it, and so does logging a silent one without lowering `MAX_SILENT`. It
only goes down. List them with
`PYTHONPATH=src python3 dev/tools/logging_coverage.py --list` (or `--area ui`).
Exempt: abstract methods/stubs, and dunders the logger calls while formatting
(`__repr__`, `__str__`, `__len__`, `__eq__`, …). `__init__`, `__enter__`,
`__getitem__`, `__init_subclass__` are counted.

| flag | terminal | belongs there |
|---|---|---|
| *(none)* | WARNING | nothing unless something fails or needs attention |
| `-v` | INFO | milestones — "connected", "theme applied in 2.4s" |
| `-vv` | DEBUG | resolved values, branch decisions, loop steps |
| `-vvv` | TRACE (5) | raw payloads, wire bytes, per-frame detail |

- **The ladder governs the terminal; the file keeps DEBUG at every rung** (only
  `-vvv` lowers it to TRACE). A report from a user who never passed a flag must
  still carry the evidence. Never re-derive the mapping — call
  `core.logs.levels_for(verbosity)`; `tests/test_diagnostics.py` gates it.
- **Per-frame lines log through `per_frame(__name__)`** (`core/logs.py`, the
  `trcc.frame` family) so they cost nothing by default. They were 92% of
  records and most of a measured CPU regression. Never silence DEBUG wholesale
  instead — that discards the one-shot lines reports are read for.
- **Timer handlers log at DEBUG, never INFO.** Generate the list, never keep
  one: `grep -rnE "timeout\.connect\(self\._|make_timer\(self\._" --include=*.py src/`.
  Leave handlers with first-tick-INFO + DEBUG logic alone.
- **`configure_logging` is called exactly once** (`ui.cli.main:_root`). A second
  call silently drops the user's `-v`; launch entry points must not call it.
  Gated in `tests/test_architecture_boundaries.py`.
- **What a line says:** one on entry with resolved args; one at every branch
  that changes the outcome (skip, fallback, early return); resolved values, not
  intent; a WARNING on every silent skip, naming what *did* resolve. Per-tick
  Commands set `LOG_LEVEL: ClassVar[int] = logging.DEBUG`.
- **Covers every layer:** services, Commands, adapters, GUI panels (`_on_*`
  slots log the widget state that fired; `set_*` logs old → new; per-tick
  `update_*` at DEBUG), CLI bodies, API endpoints (path-sanitized), daemon,
  IPC. An under-logged layer is cleared in one pass, not file by file.
- **Verify in the log** after every behavioural change: grep for the line that
  proves it.

**Never measure CPU with CPU%** — this box's frequency scaling makes time on CPU
meaningless. Use `perf stat -e instructions:u`, normalised per unit of work
counted independently. Detail: `memory/project_cpu_regression_is_logging.md`.

## Code Style

- OOP with clear SRP; `dataclass` for data, `Enum` for categories; type hints
  on all public APIs; import from the canonical location.
- Pure Python to its fullest: dunders for registries, `@property`,
  `match`/`case`, generators, context managers; data that describes itself.
- DRY: three duplicates = centralize; two = smell; one-off = inline.
- `log = logging.getLogger(__name__)`, never `print()` (gated).
- `pathlib.Path` everywhere; `os.path` only for the zip-slip normalisation in
  `adapters/repo/data_install.py` (gated).
- Qt signals for background → GUI; never `QTimer.singleShot` from non-main
  threads.
- No lambdas in `src/` (gated). Never `setStyleSheet()` on ancestor widgets —
  it blocks `QPalette` image backgrounds.

## Security

Zero tolerance; fix within the architecture, never suppress (no `# nosec`, no
`# noqa`, no `# type: ignore` for security). CodeQL stays at zero alerts.
- **Subprocess:** `subprocess.run([...], shell=False)`, never interpolate user
  input; `pkexec` gets an exact command list (gated).
- **API:** validate path params (reject `..` and absolute paths); no stack
  traces in responses; Pydantic error shapes.
- **Files:** zip-slip checks before extracting; theme/mask paths `.resolve()`d
  and verified under the expected dir; config `json.load()` guarded.
- **USB:** bounds-check handshake bytes, time out everything; garbage = log +
  disconnect, never crash.
- **Downloads:** pinned to `https://github.com/Lexonight1/thermalright-trcc-linux/`;
  validate after extraction.
- **Tests:** full exact values, no partial substring checks.

## Testing and verification

- `PYTHONPATH=src pytest tests/ -n 8 -x -q` — **never `-n auto`** on this
  machine (the ini's default; 24 threads froze the box). Before any push:
  `PYTEST_ADDOPTS="-n 8" dev/ci_local.sh 3.12`. Containers:
  `podman run --timeout=N --memory=2g --cpus=2`, one at a time, from the
  scratchpad.
- `ruff check .` + `pyright` clean before any commit.
- **Tests prove code, not the app.** After a refactor run the real app
  (`PYTHONPATH=src python -m trcc gui`) and `dev/mock_gui.py`, and check
  `~/.trcc/trcc.log` / `dev/.trcc/trcc.log`.
- **Pure `pytest` by default** for presentation models, services and core — no
  `QApplication`. `pytest-qt` (`qtbot`) only at the View ↔ PM seam. Keep it
  declared in `pyproject.toml`.
- Parametrize over the single sources (`FBL_PROFILES`, `LED_STYLES`,
  `ALL_DEVICES`); never hardcode domain values. Moved mock targets go through
  `conftest.py` helpers.
- **Fakes:** `FakePlatform` (`tests/conftest.py`) is a real `Platform` subclass;
  `MockPlatform` (`tests/mock_platform.py`) scripts per-device handshakes for
  all five wires; `dev/mock_gui.py` + `dev/_mock_bootstrap.py` run the real GUI
  against any fleet (`dev/devices.json`), real hardware only with `--hardware`.
  Never duck-type a platform.
- **Python 3.12 is the dev gate** (`requires-python >=3.10`). Run with
  `python3.12`; a 3.14-only crash is not a project bug until reproduced on 3.12.

## How we work

- **Order:** research (cited) → facts (code read at file:line, logs) → plan
  (only from those; gaps named "not read yet") → run. A failure goes back to
  facts, never to a rerun.
- **Plan before coding.** Non-trivial: full plan with every claim checked in
  the code, wait for confirmation, implement in one pass. Trivial: just do it.
- **Separate the fix from the redesign.** Land and verify the minimum fix; a
  redesign is its own approved project.
- **Large changes in verifiable increments**, each leaving the app working;
  data-touching phases last.
- **Plumbing is not a feature** — say which one you delivered.
- **Look at the log before the code:**
  `grep -iE "error|traceback|warning" ~/.trcc/trcc.log` first.
- **Check existing fallback paths** (`if self._app is not None` …) before
  rewriting a call site.
- **Shape-compat before writing a file another tool reads:** read its reader
  first; a different shape gets a different filename; no `-new`/`-v2` names.
- **Before bulk moves** remove `__pycache__` (`find . -name __pycache__ -type d -exec rm -rf {} +`).
- **Longer timeouts or retries:** audit every UI state that gates on "busy".
- **Scope:** only touch files the request names; a needed extra file → ask. No
  cleanup on the side. New files only with instruction. Before touching a
  file: which layer, which port, does any import break the layer law? Unclear
  boundary → stop and ask.
- **Listen and implement** what the user says, don't reinterpret.
- **Never push, tag or post to GitHub without explicit word.** Show the draft
  first.
- **Never claim a fix** unless that change addresses that problem; refactors
  don't fix user bugs.

### Cross-platform fixes (Windows / macOS / BSD)

The slowest, most disciplined work in the repo — the dev box runs none of them.
1. **A log or a deterministic repro first.** No code before that.
2. Trace OS → memory → transport → device; fix the **first** broken link.
3. **Research before inventing:** the C# oracle first, then official docs and
   how shipping projects solve it (Rainmeter, OpenRGB, LibreHardwareMonitor,
   Glances, …).
4. **One canonical fix, not a chain.** Writing fix N+1 over fix N → stop,
   revert, read the API contract.
5. Platform behaviour is a subclass in `adapters/system/`, never
   `if sys.platform` in core or services; core never imports `winreg`, `wmi`,
   `pywin32`, `pyobjc`, `IOKit` or `dbus`.
6. **Done = confirmed on real hardware or reproduced + verified in the Windows
   VM.** Green CI is not a fix.

Windows has a VM here; macOS and BSD are reporter-only — draft, ship to one
reporter (`awaiting-reporter`), wait for confirmation before generalising.
Metrics: Windows uses LibreHardwareMonitor's WMI namespace and peers; macOS is
fragmented — research IOKit SMC (Intel ≠ Apple Silicon), `powermetrics`,
`macmon` before coding; BSD uses `sysctl` and the names differ per BSD.

## GUI standards

- **Overlay enabled:** a user load (theme click, mask apply) turns the overlay
  on when the layout has elements, off when it has none
  (`LCDHandler._adopt_loaded_overlay`); a reconnect only shows the saved switch.
- **Clock formats are per element** (as the C#'s `myModeSub`); there is no
  global time/date format. `SetTimeFormat` / `SetDateFormat` edit every clock
  element on a device. The temperature unit **is** global (`SetTempUnit`).
- **Overlay edit chain:** format button → `UCThemeSetting._on_format_changed()`
  → `_update_selected()` → `_send_edit(UpdateOverlayElement, element_id=…,
  <changed fields>)` → `invoke_delegate(CMD_OVERLAY_CHANGED, …)` →
  `TRCCApp._on_settings_delegate` → `LCDHandler.on_overlay_edit()`. One element
  by id; the grid refills from `ResolveOverlay` on `OverlayChanged`.
- **Delegate pattern:** settings tab → `invoke_delegate(CMD_*, data)` → main
  window. `_update_selected(**fields)` is the single entry for element changes.
- **First install:** connecting a device submits its archives to
  `DataInstallRunner`; `DataInstalled` fans out to every handler's
  `notify_data_ready()`. `EnsureDataDownload` is the synchronous CLI/API
  pre-fetch. No device config → overlay off until a theme click.
- **Multi-LCD shared widgets:** only the active handler writes the shared
  preview/progress widgets, gated by `self._pm.ui_active` on the presentation
  model. `apply_device_config` / `reactivate` set it; `set_inactive` clears it.
  Video keeps playing on a non-selected LCD because the App's VideoLoop drives
  it.

## Known issues

- `pyusb 1.3.1` deprecates `_pack_` on Python 3.14 — suppressed in pytest config.
- `pip install .` may reuse a cached wheel — `pip install --force-reinstall --no-deps .`
- CI runs as root — mock `subprocess.run` in non-root tests.
- A `# pyright: ignore[reportMissingImports]` is allowed only on a module in
  `OPTIONAL_IMPORTS` (`tests/test_architecture_boundaries.py`). `hidapi` and
  `nvidia-ml-py` are base dependencies and carry no ignore.
- C# asset suffixes are legacy — `Assets.get_localized()` maps ISO 639-1 via
  `ISO_TO_LEGACY`.
- **Shared App:** verified end to end on SCSI only; HID, Bulk, LY and LED are
  owed on real hardware. Windows exes still need administrator until the
  SYSTEM service lands (`memory/project_windows_c_split_plan.md`).
- **`pyudev` is required on Linux** — hotplug and boot coldplug are built on
  it; the `None` fallback only logs a WARNING.
- **Non-square panels:** preview rotation is fixed and mock-verified; whether
  the **wire** rotation matches the C# on real glass is still owed (hardware).
  The 2.1.8 JPEG-wire horizontal mirror is deliberately not implemented. See
  `memory/project_geometry_subsystem_and_mock.md`,
  `memory/project_mysubmode_is_the_per_sku_mount.md`,
  `memory/project_2_1_8_mirrors_the_jpeg_wire.md`.

## GitHub issues

- Never "Fixes #N" in a commit message (auto-closes on push). Close an issue
  only after the reporter confirms.
- Every reply ends with the funding footer:
  `\n\n---\nIf this project helps you, consider [buying me a beer](https://buymeacoffee.com/Lexonight1) 🍺 or [Ko-fi](https://ko-fi.com/lexonight1) ☕`
- Thank donors (README thanks section) by name.
- Upgrade commands are copy-paste ready and match how the reporter installed —
  the list is in `doc/RELEASING.md`. The AUR's `thermalright-trcc(-git)` is not
  ours.

## Releasing

Default branch `main`; PyPI package `trcc-linux`; a tag push triggers the
release. **Bare `patch`, `minor` or `major` → run `doc/RELEASING.md`, every
step.** The checklist lives there only.

## Reference docs

- `METHOD.md` — the C#-oracle port loop; read before porting any device/feature.
- `doc/GUIDE_ARCHITECTURE.md`, `doc/REFERENCE_PORTS.md`,
  `doc/REFERENCE_COMMANDS.md`, `doc/REFERENCE_CLI.md`.
- `doc/HISTORY_ARCHITECTURE.md`, `doc/HISTORY_PROJECT.md`, `doc/CHANGELOG.md`.
