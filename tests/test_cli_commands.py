"""CLI command coverage — every Typer subcommand reachable.

The CLI was the original UI; the GUI shipped on top of it (invoking
CLI commands under the hood for years).  Next/'s unified Command
bus collapses both into one dispatch path, but the principle holds:
**every CLI command must be solid**, because the CLI is what every
other UI is also ultimately driving.

Fixtures (``cli_runner``, ``cli_app``) live in ``conftest.py`` so
per-feature CLI test files (future ``test_cli_display.py`` for deeper
display assertions, etc.) build on the same scaffolding.

Long-running commands (``gui``, ``api``, ``daemon``, ``shell``,
``led play``, ``display play``, ``display slideshow``) are exercised
through their ``--help`` surface — actually launching them would
block.  Future tests that need to drive these end-to-end live in
their own files with thread or timeout wrappers.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner


def _json_from_output(output: str) -> dict:
    """Parse the JSON object from CLI output.

    Real ``--json`` runs emit clean JSON on stdout (logs go to stderr), but
    CliRunner mixes the INFO log lines in — the JSON object is the trailing
    ``{...}`` block, so slice from the first brace.
    """
    return json.loads(output[output.index("{"):])


def _app():
    """Import the top-level Typer app inside each test so the
    ``cli_app`` fixture's platform override is in place first."""
    from trcc.ui.cli.main import app
    return app


# =========================================================================
# Top-level — main.py commands
# =========================================================================


def test_help_lists_every_sub_app(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["--help"])
    assert result.exit_code == 0
    for sub in ("device", "display", "led", "system", "config", "theme"):
        assert sub in result.stdout


class _Watched:
    """The CLI's bus, recording what it dispatches; *remote* says whose App."""

    def __init__(self, app, remote: bool) -> None:
        self._app, self.remote, self.sent = app, remote, []

    def dispatch(self, cmd):
        self.sent.append(type(cmd).__name__)
        return self._app.dispatch(cmd)


@pytest.mark.parametrize(("remote", "asks"), [
    (True, "ListDevices"), (False, "DiscoverDevices"),
], ids=["shared_app", "in_process"])
def test_status_reads_the_shared_app_and_scans_only_in_process(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
    remote: bool, asks: str,
) -> None:
    """Under the shared App, ``status`` discovered: a USB scan (a control
    transfer to every panel the App was streaming to) and a DeviceDiscovered
    to every open window, to print what the App already had attached.

    MUTATION CHECK: always discover and the shared-App case scans.
    """
    from trcc.ui.cli import main as cli_main
    bus = _Watched(cli_app, remote)
    monkeypatch.setattr(cli_main, "get_app", lambda: bus)

    result = cli_runner.invoke(_app(), ["status"])

    assert result.exit_code == 0, result.output
    other = "DiscoverDevices" if asks == "ListDevices" else "ListDevices"
    assert asks in bus.sent
    assert other not in bus.sent


@pytest.mark.parametrize("remote", [True, False], ids=["shared_app", "in_process"])
def test_status_names_each_device(
    cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    remote: bool,
) -> None:
    """The API's status named each device; the CLI's named none.  The shared
    App knows the cooler its handshake identified; in-process nothing has
    handshaken, so the catalog's guess is shown and labelled as one."""
    from trcc.app import App
    from trcc.core.commands import ConnectDevice
    from trcc.ui.cli import main as cli_main

    from .mock_platform import MockPlatform

    app = App(MockPlatform([{"vid": "87ad", "pid": "70db", "pm": 5, "sub": 1}],
                           tmp_path))
    if remote:
        assert app.dispatch(ConnectDevice(key="87ad:70db")).ok
    monkeypatch.setattr(cli_main, "get_app", lambda: _Watched(app, remote))

    out = cli_runner.invoke(_app(), ["status"]).output

    name = "Mjolnir Vision" if remote else "GrandVision 360 AIO (catalog)"
    assert f"  device:           {name}" in out.splitlines(), out


def test_gui_help(cli_runner: CliRunner, cli_app) -> None:
    """``gui --help`` reaches the typer router without actually
    launching Qt — proves the import path resolves."""
    del cli_app
    result = cli_runner.invoke(_app(), ["gui", "--help"])
    assert result.exit_code == 0


def test_gui_resume_starts_hidden(cli_runner: CliRunner, cli_app, monkeypatch) -> None:
    """``gui --resume`` launches the GUI hidden in the tray (#201/#195).

    Patches ``launch`` so no Qt window is built — we only assert the flag
    threads through to ``start_hidden``.
    """
    del cli_app
    captured: dict[str, object] = {}

    def _fake_launch(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    import trcc.ui.gui as gui_pkg
    monkeypatch.setattr(gui_pkg, "launch", _fake_launch)

    result = cli_runner.invoke(_app(), ["gui", "--resume"])
    assert result.exit_code == 0
    assert captured["start_hidden"] is True


def test_gui_default_shows_window(cli_runner: CliRunner, cli_app, monkeypatch) -> None:
    """Bare ``gui`` shows the window (``start_hidden`` False) (#201)."""
    del cli_app
    captured: dict[str, object] = {}

    def _fake_launch(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    import trcc.ui.gui as gui_pkg
    monkeypatch.setattr(gui_pkg, "launch", _fake_launch)

    result = cli_runner.invoke(_app(), ["gui"])
    assert result.exit_code == 0
    assert captured["start_hidden"] is False


def test_api_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["api", "--help"])
    assert result.exit_code == 0


def test_daemon_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["daemon", "--help"])
    assert result.exit_code == 0


def test_kill_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["kill", "--help"])
    assert result.exit_code == 0


def test_shell_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["shell", "--help"])
    assert result.exit_code == 0


def test_main_app_registers_six_sub_apps() -> None:
    """The top-level Typer wires six sub-apps; a regression that drops
    one (mass rename gone wrong) surfaces here."""
    sub_names = {group.name for group in _app().registered_groups}
    assert sub_names >= {
        "device", "display", "led", "system", "config", "theme",
    }


# =========================================================================
# device sub-app — list / connect / disconnect
# =========================================================================


def test_device_list_smoke(cli_runner: CliRunner, cli_app) -> None:
    """Exits 0 when devices found, 1 when empty.  FakePlatform reports
    empty, so the typical exit is 1 + "No supported devices" message."""
    del cli_app
    result = cli_runner.invoke(_app(), ["device", "list"])
    assert result.exit_code in (0, 1)
    assert "device(s)" in result.stdout or "No supported devices" in result.stdout


def test_device_list_never_passes_a_catalog_guess_off_as_a_measurement(
    cli_runner: CliRunner, cli_app, monkeypatch,
) -> None:
    """``detect`` must not print a catalog default as if it were measured.

    ``DiscoverDevices`` never handshakes, so every resolution it reports comes
    from the static registry.  One USB id covers panels from 240x320 to
    1280x480, and #268's reporter compared this line against
    ``trcc system hid-debug`` -- which DOES handshake -- and reasonably
    concluded detection was broken.  It was the label, not the detection.

    Both branches in one invocation: ``0402:3922`` declares (320,320), and the
    LED controller ``0416:8001`` declares (0,0), which is how the registry
    already spells "not declared".  Faked at the USB boundary only -- the real
    CLI, the real Command and the real registry all run.
    """
    from trcc.core.models import DeviceInfo

    monkeypatch.setattr(
        cli_app.platform, "scan_devices",
        lambda: [DeviceInfo(vid=0x0402, pid=0x3922),
                 DeviceInfo(vid=0x0416, pid=0x8001)],
    )

    result = cli_runner.invoke(_app(), ["device", "list"])

    assert result.exit_code == 0
    assert "2 device(s) found" in result.stdout
    # The declared one is LABELLED, never bare digits.
    assert "320×320 (catalog)" in result.stdout
    assert "resolution=320×320)" not in result.stdout, (
        "a catalog default is printed as if the panel had been asked"
    )
    # The undeclared one says so instead of inventing a size.
    assert "unknown" in result.stdout
    assert "0×0" not in result.stdout
    # And the reader is told where the real number comes from.
    assert "trcc device connect" in result.stdout


def test_device_connect_unknown_key(cli_runner: CliRunner, cli_app) -> None:
    """Unknown VID:PID → CLI surfaces the error message + non-zero exit."""
    del cli_app
    result = cli_runner.invoke(_app(), ["device", "connect", "dead:beef"])
    assert result.exit_code != 0


def test_device_disconnect_unknown_key(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["device", "disconnect", "dead:beef"])
    assert result.exit_code != 0


# =========================================================================
# display sub-app — 15 commands total
# =========================================================================


def test_display_set_orientation_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "set-orientation", "0402:3922", "90"],
    )
    assert result.exit_code == 0


def test_display_set_brightness_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "set-brightness", "0402:3922", "75"],
    )
    assert result.exit_code == 0


def test_display_media_player_clear(cli_runner: CliRunner, cli_app) -> None:
    """`display media-player <key> ''` clears the source — the media-player
    toggle unified into the CLI (empty URI needs no connected device)."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "media-player", "0402:3922", ""],
    )
    assert result.exit_code == 0


def test_display_color_auto_connects_then_sends(cli_runner: CliRunner, cli_app) -> None:
    """``display color`` self-connects before sending (#150).

    Each non-daemon CLI invocation is a fresh App with no attached devices,
    so the command dispatches ConnectDevice first — a known, present device
    therefore sends successfully without a separate ``device connect`` step.
    """
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "color", "0402:3922", "ff0000"],
    )
    assert result.exit_code == 0


def test_display_load_image_auto_connects_then_sends(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """``display load-image`` self-connects before rendering (#150).

    LoadImage → LoadTheme renders on the wire; a fresh CLI process holds no
    attached device, so without the ensure_connected the command failed
    "not connected".  A known device now loads the image successfully.
    """
    del cli_app
    image = tmp_path / "pic.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")  # header only — _CliRenderer ignores content
    result = cli_runner.invoke(
        _app(), ["display", "load-image", "0402:3922", str(image)],
    )
    assert result.exit_code == 0


def test_theme_cloud_load_attaches_before_load(
    cli_runner: CliRunner, cli_app, monkeypatch,
) -> None:
    """The device is attached by the time ``LoadCloudTheme`` runs (#150).

    The reporter's "Not attached: 0402:3922" was cloud-load skipping the
    attach that display commands did.  Connecting is now the dispatcher's job
    for every UI (``USES_DEVICE``), so this asserts the OUTCOME at the
    Command's boundary rather than which UI helper ran; the network download
    is short-circuited there.
    """
    from trcc.core.commands import LoadCloudTheme
    from trcc.core.commands.theme import CloudThemeLoadResult

    attached_when_run: list[bool] = []

    def fake_execute(self, app):
        attached_when_run.append(self.key in app.devices)
        return CloudThemeLoadResult(ok=True, key=self.key,
                                    theme_id=self.theme_id, theme_path="",
                                    message="ok")

    monkeypatch.setattr(LoadCloudTheme, "execute", fake_execute)
    cli_runner.invoke(_app(), ["theme", "cloud-load", "0402:3922", "a001"])
    assert attached_when_run == [True]


def test_display_color_unknown_device_fails(cli_runner: CliRunner, cli_app) -> None:
    """An unknown VID:PID can't connect, so ``display color`` exits non-zero
    with the connect failure surfaced (not a silent send)."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "color", "dead:beef", "ff0000"],
    )
    assert result.exit_code != 0


def test_display_set_fit_mode_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "set-fit-mode", "0402:3922", "width"],
    )
    assert result.exit_code == 0


def test_display_overlay_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "overlay", "0402:3922", "true"],
    )
    assert result.exit_code == 0


def test_display_mask_position_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "mask-position", "0402:3922", "10", "20"],
    )
    assert result.exit_code == 0


def test_display_mask_visible_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "mask-visible", "0402:3922", "false"],
    )
    assert result.exit_code == 0


def test_display_split_mode_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "split-mode", "0402:3922", "1"],
    )
    assert result.exit_code == 0


@pytest.mark.parametrize("args,expected", [
    (["on", "--threshold", "60"], (True, 60)),
    (["--threshold", "40"], (False, 40)),
    (["on"], (True, 75)),
])
def test_display_game_sets_either_half(
    cli_runner: CliRunner, cli_app, args: list[str],
    expected: tuple[bool, int],
) -> None:
    """The switch and the threshold are separate controls in the C#; the
    CLI can send either alone, and the snapshot prints what was saved."""
    result = cli_runner.invoke(_app(), ["display", "game", "0402:3922", *args])
    assert result.exit_code == 0, result.output
    s = cli_app.settings.for_device("0402:3922")
    assert (s.game_enabled, s.game_threshold) == expected

    shown = cli_runner.invoke(_app(), ["display", "snapshot", "0402:3922"])
    on, threshold = expected
    phrase = f"on (CPU > {threshold}%)" if on else "off"
    assert f"  game_mode        {phrase}" in shown.output.splitlines()


@pytest.mark.parametrize("key, ok", [("0402:3922", True), ("0416:5302", False)])
def test_cloud_downloaded_sizes_a_device_from_the_one_ladder(
    tmp_path: Path, cli_runner: CliRunner, key: str, ok: bool,
) -> None:
    """Asked of a panel not connected yet, it said "connect it first" even
    where the catalog knows the size; it asks DeviceCanvas now.  0416:5302
    covers several panels, so only a handshake can say -- and it says so."""
    from trcc.ui.cli import _ctx

    from .conftest import _CliRenderer, _reset_cli_ctx
    from .mock_platform import MockPlatform

    _ctx.set_platform(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}],
                                   tmp_path))
    _ctx.set_renderer(_CliRenderer())
    try:
        result = cli_runner.invoke(_app(), ["theme", "cloud-downloaded", key])
    finally:
        _reset_cli_ctx()

    assert (result.exit_code == 0) is ok, result.output
    if not ok:
        assert "handshake" in result.output and "--resolution" in result.output


def test_status_says_whether_game_mode_is_on(
    tmp_path: Path, cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``trcc status`` lists each panel's game mode: a panel that blacks out
    under load is otherwise a mystery in a pasted status."""
    from trcc.services.send_workers import SendWorkers
    from trcc.ui.cli import _ctx

    from .conftest import _CliRenderer, _reset_cli_ctx
    from .mock_platform import MockPlatform

    monkeypatch.setattr(SendWorkers, "add_task", lambda self, task: None)
    _ctx.set_platform(MockPlatform(
        [{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path))
    _ctx.set_renderer(_CliRenderer())
    try:
        assert cli_runner.invoke(_app(), [
            "display", "game", "0402:3922", "on", "--threshold", "60",
        ]).exit_code == 0
        status = cli_runner.invoke(_app(), ["status"]).output
    finally:
        _reset_cli_ctx()

    assert "  game mode:        on (CPU > 60%)" in status.splitlines()


@pytest.mark.parametrize("args,code", [
    ([], 1),                         # the Command: nothing to set
    (["maybe"], 2),                  # usage: not on/off
    (["--threshold", "100"], 2),     # usage: the C#'s box holds two digits
])
def test_display_game_refuses_what_it_cannot_send(
    cli_runner: CliRunner, cli_app, args: list[str], code: int,
) -> None:
    """Refused, nothing saved -- a malformed line as a usage error, before
    anything is dispatched."""
    result = cli_runner.invoke(_app(), ["display", "game", "0402:3922", *args])
    assert result.exit_code == code, result.output
    s = cli_app.settings.for_device("0402:3922")
    assert (s.game_enabled, s.game_threshold) == (False, 75)


def test_display_stop_video_idempotent(cli_runner: CliRunner, cli_app) -> None:
    """``stop-video`` is idempotent — succeeds even with nothing playing."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "stop-video", "0402:3922"],
    )
    assert result.exit_code == 0


def test_display_play_help(cli_runner: CliRunner, cli_app) -> None:
    """``display play`` is a blocking ticker — only --help is safe."""
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "play", "--help"])
    assert result.exit_code == 0


def test_display_slideshow_help(cli_runner: CliRunner, cli_app) -> None:
    """Same — slideshow loops until Ctrl-C."""
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "slideshow", "--help"])
    assert result.exit_code == 0


def test_display_boot_anim_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "boot-anim", "--help"])
    assert result.exit_code == 0


def test_display_load_theme_help(cli_runner: CliRunner, cli_app) -> None:
    """``load-theme`` needs a theme dir fixture — smoke via --help."""
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "load-theme", "--help"])
    assert result.exit_code == 0


def test_display_apply_mask_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "apply-mask", "--help"])
    assert result.exit_code == 0


def test_display_play_video_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "play-video", "--help"])
    assert result.exit_code == 0


# =========================================================================
# led sub-app — 9 commands + the ticker
# =========================================================================


def test_led_set_colors_help(cli_runner: CliRunner, cli_app) -> None:
    """``led set-colors`` needs hex args + a connected device — smoke via --help."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "set-colors", "--help"])
    assert result.exit_code == 0


def test_led_render_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "render", "--help"])
    assert result.exit_code == 0


def test_led_mode_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "mode", "0416:8001", "rainbow"],
    )
    assert result.exit_code == 0


def test_led_color_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "color", "0416:8001", "ff0080"],
    )
    assert result.exit_code == 0


def test_led_color_on_an_lcd_key_fails_loudly(
    cli_runner: CliRunner, cli_app,
) -> None:
    """The reporter's own command (#252), end to end through the real edge.

    ``trcc led color <lcd-key> <hex>`` used to print "LED color set to
    #ffffff" and exit 0 on a device with no LED hardware.  The gate lives in
    the Command, so this asserts the whole chain: Command refuses ->
    ``dispatch_echo`` sees ok=False -> non-zero exit for scripts.
    """
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "color", "0402:3922", "ffffff"],
    )
    assert result.exit_code == 1
    assert "is not an LED device" in result.stdout
    assert "LED color set" not in result.stdout


def test_led_brightness_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "brightness", "0416:8001", "55"],
    )
    assert result.exit_code == 0


def test_led_test_mode_toggle(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "test-mode", "0416:8001", "true"],
    )
    assert result.exit_code == 0


def test_led_temp_source_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "temp-source", "0416:8001", "gpu"],
    )
    assert result.exit_code == 0


def test_led_load_source_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "load-source", "0416:8001", "cpu"],
    )
    assert result.exit_code == 0


def test_led_play_help(cli_runner: CliRunner, cli_app) -> None:
    """``led play`` is a blocking ticker — --help only."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "play", "--help"])
    assert result.exit_code == 0


def test_led_toggle_global_off(cli_runner: CliRunner, cli_app) -> None:
    """``led toggle <key> off`` flips global_on."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "toggle", "0416:8001", "off"])
    assert result.exit_code == 0
    assert "off" in result.output


def test_led_toggle_invalid_state_rejected(
    cli_runner: CliRunner, cli_app,
) -> None:
    """``led toggle`` rejects anything other than 'on' or 'off'."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "toggle", "0416:8001", "maybe"])
    assert result.exit_code != 0


def test_led_zone_sync_enable(cli_runner: CliRunner, cli_app) -> None:
    """``led zone-sync <key> on`` enables zone-sync."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "zone-sync", "0416:8001", "on"])
    assert result.exit_code == 0
    assert "enabled" in result.output


def test_led_zone_sync_with_interval(cli_runner: CliRunner, cli_app) -> None:
    """``--interval`` sets both flag + tick count."""
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["led", "zone-sync", "0416:8001", "on", "--interval", "20"],
    )
    assert result.exit_code == 0
    assert "20 tick" in result.output


def test_led_select_zone(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "select-zone", "0416:8001", "2"],
    )
    assert result.exit_code == 0
    assert "Selected zone 2" in result.output


def test_led_list_styles(cli_runner: CliRunner, cli_app) -> None:
    """``led list-styles`` emits the PM registry."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "list-styles"])
    assert result.exit_code == 0
    # PM 1 = AX120 entry in the registry
    assert "ax120" in result.output.lower()
    # Capability columns restored (segments + zones per style).
    assert "segments=" in result.output
    assert "zones=4" in result.output   # PA120 is the 4-zone style


def test_led_list_modes(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "list-modes"])
    assert result.exit_code == 0
    assert "STATIC" in result.output
    assert "RAINBOW" in result.output


def test_led_snapshot(cli_runner: CliRunner, cli_app) -> None:
    """``led snapshot <key>`` prints persisted LED state."""
    del cli_app
    result = cli_runner.invoke(_app(), ["led", "snapshot", "0416:8001"])
    assert result.exit_code == 0
    assert "mode" in result.output
    assert "brightness" in result.output


def test_display_snapshot(cli_runner: CliRunner, cli_app) -> None:
    """``display snapshot <key>`` prints persisted LCD state."""
    del cli_app
    result = cli_runner.invoke(_app(), ["display", "snapshot", "0402:3922"])
    assert result.exit_code == 0
    assert "orientation" in result.output


def test_display_restore_theme_no_persisted(
    cli_runner: CliRunner, cli_app,
) -> None:
    """``display restore-theme`` with nothing persisted AND nothing installed
    exits non-zero — the Theme1 fallback has nothing to fall back to."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "restore-theme", "0402:3922"],
    )
    assert result.exit_code == 1
    # Not the last line: a SCSI panel gets the "goes blank" note after it.
    assert ("No theme available for this device — install themes or load a "
            "theme first") in result.output.splitlines()


def test_system_snapshot(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "snapshot"])
    assert result.exit_code == 0
    assert "language" in result.output
    assert "refresh_interval" in result.output


def test_led_snapshot_json(cli_runner: CliRunner, cli_app) -> None:
    """``led snapshot <key> --json`` emits parseable JSON for scripts."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "snapshot", "0416:8001", "--json"],
    )
    assert result.exit_code == 0
    data = _json_from_output(result.output)
    assert data["ok"] is True
    assert data["key"] == "0416:8001"
    assert "mode" in data
    assert "brightness" in data


def test_display_snapshot_json(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "snapshot", "0402:3922", "--json"],
    )
    assert result.exit_code == 0
    data = _json_from_output(result.output)
    assert data["ok"] is True
    assert "orientation" in data
    assert "brightness" in data


def test_system_snapshot_json(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "snapshot", "--json"])
    assert result.exit_code == 0
    data = _json_from_output(result.output)
    assert data["ok"] is True
    assert "language" in data
    assert "refresh_interval_s" in data


def test_system_list_gpus(cli_runner: CliRunner, cli_app) -> None:
    """``system list-gpus`` runs (output depends on platform fake)."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "list-gpus"])
    assert result.exit_code == 0


def test_system_list_fans(cli_runner: CliRunner, cli_app) -> None:
    """``system list-fans`` runs (output depends on platform fake)."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "list-fans"])
    assert result.exit_code == 0


# --- Tier 2 Commands ---------------------------------------------------------


def test_led_clock_format_24h(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "clock-format", "0416:8001", "24h"],
    )
    assert result.exit_code == 0
    assert "24h" in result.output


def test_led_clock_format_rejects_garbage(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "clock-format", "0416:8001", "nope"],
    )
    assert result.exit_code != 0


def test_led_week_start_sunday(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "week-start", "0416:8001", "sunday"],
    )
    assert result.exit_code == 0
    assert "Sunday" in result.output


def test_led_memory_ratio_ddr(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "memory-ratio", "0416:8001", "4"],
    )
    assert result.exit_code == 0
    assert "×4" in result.output


def test_led_memory_ratio_rejects_invalid(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["led", "memory-ratio", "0416:8001", "3"],
    )
    assert result.exit_code != 0


def test_led_disk_index_is_retired(cli_runner: CliRunner, cli_app) -> None:
    """``led disk-index`` is gone; ``config disk`` is the working replacement.

    It wrote a per-LED-device INDEX that nothing behavioural ever read — the
    index addressed a psutil partition list while ``disk_temp`` came from the
    thermal list.  Asserted rather than merely deleted so the command cannot
    quietly return.
    """
    del cli_app
    assert cli_runner.invoke(
        _app(), ["led", "disk-index", "0416:8001", "2"],
    ).exit_code != 0
    assert cli_runner.invoke(
        _app(), ["config", "disk", "--help"],
    ).exit_code == 0


def test_system_hdd_enabled_on(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "hdd-enabled", "on"])
    assert result.exit_code == 0
    assert "enabled" in result.output


def test_display_background_mode_color(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "background-mode", "0402:3922", "color"],
    )
    assert result.exit_code == 0
    assert "color" in result.output


def test_display_background_mode_rejects_garbage(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "background-mode", "0402:3922", "bogus"],
    )
    assert result.exit_code != 0


def test_display_overlay_background(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "overlay-background", "0402:3922", "112233"],
    )
    assert result.exit_code == 0
    assert "112233" in result.output.lower()


# --- Tier 3 -----------------------------------------------------------------


def test_display_pause_no_playback(cli_runner: CliRunner, cli_app) -> None:
    """``pause-video`` with no active playback exits non-zero (clean error)."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "pause-video", "0402:3922", "on"],
    )
    assert result.exit_code != 0
    assert "No active video" in result.output


def test_display_seek_negative_rejected(
    cli_runner: CliRunner, cli_app,
) -> None:
    """Negative frame fails — even before playback exists the Command
    surfaces a structured error rather than crashing."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "seek-video", "0402:3922", "-1"],
    )
    assert result.exit_code != 0


def test_display_list_masks_empty(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """``list-masks --dir`` with an empty dir exits 0 + empty count."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "list-masks", "--dir", str(tmp_path)],
    )
    assert result.exit_code == 0
    assert "0 mask" in result.output


def test_display_upload_mask(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """``upload-mask`` stages the source under
    ``user_mask_dir(w,h)/custom_<stem>/01.png`` + applies it.  Matches
    legacy's cloud-mask shape so legacy + next/ user masks coexist."""
    del cli_app
    src = tmp_path / "myhole.png"
    # Write a tiny PNG header so the file is non-empty + has the right ext.
    src.write_bytes(b"\x89PNG\r\n\x1a\n")
    result = cli_runner.invoke(
        _app(), ["display", "upload-mask", "0402:3922", str(src)],
    )
    assert result.exit_code == 0
    assert "custom_myhole" in result.output


def test_theme_delete_unknown(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """Deleting a non-existent theme exits non-zero."""
    del cli_app
    bogus = tmp_path / "definitely-not-a-theme-x9z"
    result = cli_runner.invoke(
        _app(), ["theme", "delete", str(bogus)],
    )
    assert result.exit_code != 0


def test_theme_delete_round_trip(
    cli_runner: CliRunner, cli_app, tmp_path, monkeypatch,
) -> None:
    """Create a theme via fs (at the per-resolution path the writers
    would have used), delete via CLI."""
    del cli_app
    from trcc.ui.cli import _ctx
    paths = _ctx.compose_app().platform.paths()
    # Mirror what SaveTheme writes: per-resolution sub-tree under
    # user_content_dir.  CLI ``theme delete`` takes an absolute path
    # to match legacy's ``delete_theme(lcd, path)`` shape.
    user_theme = paths.user_theme_dir(320, 320)
    user_theme.mkdir(parents=True, exist_ok=True)
    target = user_theme / "Disposable"
    target.mkdir(exist_ok=True)
    (target / "trcc.json").write_text(
        '{"width": 320, "height": 320, "elements": []}',
    )
    result = cli_runner.invoke(_app(), ["theme", "delete", str(target)])
    assert result.exit_code == 0
    assert not target.exists()


def test_system_list_fonts(cli_runner: CliRunner, cli_app) -> None:
    """``system list-fonts`` exits 0 — output depends on Qt availability."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "list-fonts"])
    assert result.exit_code == 0


def test_system_list_disks(cli_runner: CliRunner, cli_app) -> None:
    """``system list-disks`` exits 0."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "list-disks"])
    assert result.exit_code == 0


# --- Tier 4 — overlay element CRUD ------------------------------------------


def test_overlay_add_text_element(cli_runner: CliRunner, cli_app) -> None:
    """``overlay-add`` round-trips a text element."""
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-add", "0402:3922", "text",
         "--x", "10", "--y", "20", "--text", "hello"],
    )
    assert result.exit_code == 0
    assert "Added overlay element" in result.output
    assert "id: el_" in result.output


def test_overlay_add_hide_unit_sets_show_unit_false(
    cli_runner: CliRunner, cli_app,
) -> None:
    """``overlay-add --hide-unit`` creates the element with show_unit=False."""
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-add", "0402:3922", "metric",
         "--metric", "cpu:temp", "--hide-unit"],
    )
    assert result.exit_code == 0
    elements = cli_app.settings.for_device("0402:3922").user_overlay_elements
    assert len(elements) == 1
    assert elements[0].show_unit is False


def test_overlay_add_rejects_bad_type(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-add", "0402:3922", "bogus"],
    )
    assert result.exit_code != 0


def test_overlay_update_unknown_id(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-update", "0402:3922", "el_nope",
         "--x", "5"],
    )
    assert result.exit_code != 0
    assert "not found" in result.output


def test_overlay_delete_unknown_id(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-delete", "0402:3922", "el_nope"],
    )
    assert result.exit_code != 0


def test_overlay_round_trip_add_update_delete(
    cli_runner: CliRunner, cli_app,
) -> None:
    """Full add → update → delete cycle on one element."""
    del cli_app
    add = cli_runner.invoke(
        _app(),
        ["display", "overlay-add", "0402:3922", "text",
         "--x", "0", "--y", "0", "--text", "first", "--id", "el_test"],
    )
    assert add.exit_code == 0, add.output
    upd = cli_runner.invoke(
        _app(),
        ["display", "overlay-update", "0402:3922", "el_test",
         "--text", "second"],
    )
    assert upd.exit_code == 0, upd.output
    delete = cli_runner.invoke(
        _app(),
        ["display", "overlay-delete", "0402:3922", "el_test"],
    )
    assert delete.exit_code == 0, delete.output


def test_overlay_flash_unknown_id(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(),
        ["display", "overlay-flash", "0402:3922", "el_nope"],
    )
    assert result.exit_code != 0


# --- Tier 5 — cloud themes (no network — list is static; load mocked elsewhere) ---


def test_theme_cloud_list_all(cli_runner: CliRunner, cli_app) -> None:
    """``theme cloud-list`` emits every category and theme id (offline)."""
    del cli_app
    result = cli_runner.invoke(_app(), ["theme", "cloud-list"])
    assert result.exit_code == 0
    # First category prefix from the static table
    assert "Gallery" in result.output
    assert "a001" in result.output


def test_theme_cloud_list_filter_category(
    cli_runner: CliRunner, cli_app,
) -> None:
    """Filtering by category shows only that prefix."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["theme", "cloud-list", "--category", "y"],
    )
    assert result.exit_code == 0
    assert "y001" in result.output


def test_theme_cloud_list_rejects_unknown_category(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["theme", "cloud-list", "--category", "zzz"],
    )
    assert result.exit_code != 0


# --- Diagnostics ------------------------------------------------------------


def test_system_doctor_runs(cli_runner: CliRunner, cli_app) -> None:
    """``system doctor`` exits 0 or 1 (FakePlatform → no FAIL expected)."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "doctor"])
    assert result.exit_code in (0, 1)
    assert "checks total" in result.output


def test_system_health_lists_checks(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "health"])
    assert result.exit_code == 0
    assert "python-version" in result.output


def test_system_debug_report_to_stdout(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "debug-report", "-o", "-"])
    assert result.exit_code == 0
    assert "## Platform" in result.output


@pytest.mark.parametrize("command", [["report"], ["system", "debug-report"]])
def test_the_report_goes_to_the_report_file_by_default(
    cli_runner: CliRunner, cli_app, command: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#330's report was pasted from the terminal and arrived with every
    section above the log tail cut off.  Without ``-o`` it is a file to
    attach, where the OS says (``Paths.report_file``), and the command says
    where -- both spellings, one body.  MUTATION CHECK: drop
    ``to_report_file`` from the CLI."""
    from trcc.ui.cli import system
    monkeypatch.setattr(system, "_to_a_terminal", lambda: True)
    result = cli_runner.invoke(_app(), command)
    report = cli_app.platform.paths().report_file()
    assert result.exit_code == 0
    assert "## Platform" in report.read_text(encoding="utf-8")
    assert "## Platform" not in result.output
    assert result.output.splitlines()[-1] == "Attach that file to your GitHub issue."
    assert str(report) in result.output


def test_a_redirected_report_says_it_is_not_the_report(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#333: ``trcc report > file`` held the two-line message, and that file
    was attached as the report.  Redirected, the output says it is not the
    report and names the file to attach -- in the output, and on stderr,
    which the redirect leaves on the terminal.

    MUTATION CHECK: drop the not-a-terminal branch and both lines are gone.

    The trcc launchers on PATH are this machine's, not the test's: a box with
    two (~/.local/bin and /usr/bin) logged "2 trcc on PATH" onto the stderr
    this compares, and failed here while CI passed (2026-12-02)."""
    from trcc.adapters.diagnostics import install
    from trcc.ui.cli import system
    monkeypatch.setattr(system, "_to_a_terminal", lambda: False)
    monkeypatch.setattr(install, "_find_executables", lambda name="trcc": ())

    result = cli_runner.invoke(_app(), ["report"])

    report = cli_app.platform.paths().report_file()
    notice = f"This output is not the report: attach {report}."
    assert result.exit_code == 0
    assert notice in result.stdout.splitlines()
    assert result.stderr.splitlines() == [f"trcc report: {notice}"]


def test_system_debug_report_to_file(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    del cli_app
    out = tmp_path / "bundle.txt"
    result = cli_runner.invoke(
        _app(),
        ["system", "debug-report", "--output", str(out), "--log-lines", "5"],
    )
    assert result.exit_code == 0
    assert out.is_file()


# --- Final backend batch ----------------------------------------------------


def test_system_upgrade_prints_the_command(
    cli_runner: CliRunner, cli_app,
) -> None:
    """Nothing runs, so nothing needs --yes: it prints the command."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "upgrade"])
    assert result.exit_code == 0
    assert "To upgrade TRCC" in result.output


def test_system_upgrade_dry_run_emits_command(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "upgrade", "--dry-run"])
    # Dry-run never sudos — exits 0 on systems with a detected pm,
    # non-zero only if no pm detected.  Just check it runs.
    assert result.exit_code in (0, 1)


def test_display_slideshow_off(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["display", "slideshow", "0402:3922", "off"],
    )
    assert result.exit_code == 0
    assert "Slideshow off" in result.output


def test_display_configure_slideshow(
    cli_runner: CliRunner, cli_app,
) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), [
        "display", "configure-slideshow", "0402:3922",
        "alpha", "beta", "--interval", "20",
    ])
    assert result.exit_code == 0
    assert "alpha" in result.output
    assert "beta" in result.output


def test_display_keepalive_no_cached_frame(
    cli_runner: CliRunner, cli_app,
) -> None:
    """With nothing cached and no theme installed, keepalive says so and exits
    non-zero -- and the CLI sends ONE Command for it, like ``POST /keepalive``.

    It used to send ``RestoreDeviceState`` first, which in daemon mode threw a
    pushed image away (#267).  MUTATION CHECK: put that restore back → fails.
    """
    sent: list[str] = []
    real = cli_app.dispatch
    cli_app.dispatch = lambda cmd: (sent.append(type(cmd).__name__), real(cmd))[1]
    result = cli_runner.invoke(_app(), [
        "display", "keepalive", "0402:3922", "--count", "1",
    ])
    assert result.exit_code == 1
    assert sent[0] == "KeepAliveLoop"


# =========================================================================
# system sub-app — setup / sensors / info
# =========================================================================


def test_system_sensors_runs(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "sensors"])
    assert result.exit_code == 0


def test_system_info_runs(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "info"])
    assert result.exit_code == 0


def test_system_setup_help(cli_runner: CliRunner, cli_app) -> None:
    """``system setup`` invokes platform-specific install steps — smoke
    via --help so we don't trigger udev / launchctl side effects."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "setup", "--help"])
    assert result.exit_code == 0


def test_top_level_setup_alias_delegates_to_system_setup(
    cli_runner: CliRunner, cli_app,
) -> None:
    """``trcc setup`` is a top-level alias for ``trcc system setup`` (#194) —
    it reaches the same RunSetup path (FakePlatform.setup is a 0 no-op)."""
    del cli_app
    result = cli_runner.invoke(_app(), ["setup"])
    assert result.exit_code == 0


def test_top_level_setup_alias_registered() -> None:
    """The alias is wired on the top-level app, not just the system sub-app."""
    names = {cmd.name for cmd in _app().registered_commands}
    assert "setup" in names


# =========================================================================
# config sub-app — 4 commands
# =========================================================================


def test_config_temp_unit_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["config", "temp-unit", "F"])
    assert result.exit_code == 0


def test_config_language_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["config", "language", "de"])
    assert result.exit_code == 0


def test_config_gpu_help(cli_runner: CliRunner, cli_app) -> None:
    """``config gpu`` needs a GPU key argument — smoke via --help."""
    del cli_app
    result = cli_runner.invoke(_app(), ["config", "gpu", "--help"])
    assert result.exit_code == 0


def test_config_refresh_interval_persists(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(
        _app(), ["config", "refresh-interval", "3.0"],
    )
    assert result.exit_code == 0


# =========================================================================
# theme sub-app — save / export / import
# =========================================================================


def test_theme_save_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["theme", "save", "--help"])
    assert result.exit_code == 0


def test_theme_export_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["theme", "export", "--help"])
    assert result.exit_code == 0


def test_theme_export_current_writes_the_panels_theme(
    cli_runner: CliRunner, tmp_path: Path,
) -> None:
    """``trcc theme export-current`` -- the Windows app's export: what the
    panel shows goes to a .tr, without saving it first."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.core.commands import ConnectDevice, LoadTheme
    from trcc.ui.cli import _ctx

    from .conftest import renderable_theme
    from .mock_platform import MockPlatform

    _ctx.set_platform(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}],
                                   tmp_path / "root"))
    _ctx.set_renderer(QtRenderer())
    app = _ctx.compose_app()
    assert app.dispatch(ConnectDevice(key="0402:3922")).ok
    theme = renderable_theme(app.platform.paths().theme_dir(320, 320), "Theme1")
    assert app.dispatch(LoadTheme(key="0402:3922", path=theme)).ok
    archive = tmp_path / "Party.tr"

    result = cli_runner.invoke(
        _app(), ["theme", "export-current", "0402:3922", str(archive)])

    assert result.exit_code == 0, result.output
    assert archive.read_bytes()[:4] == b"\xdd\xdc\xdd\xdc"


def test_theme_import_help(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["theme", "import", "--help"])
    assert result.exit_code == 0


def test_theme_list_against_empty_dir(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """``theme list --dir <empty>`` exits 0 with the empty-list message."""
    del cli_app
    result = cli_runner.invoke(
        _app(), ["theme", "list", "--dir", str(tmp_path)],
    )
    assert result.exit_code == 0
    assert "0 theme(s)" in result.output


def test_theme_list_finds_a_theme(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    """``theme list`` lists themes whose dir contains config.json."""
    del cli_app
    theme_dir = tmp_path / "Sample"
    theme_dir.mkdir()
    (theme_dir / "trcc.json").write_text(
        '{"width": 320, "height": 320, "elements": []}',
    )
    result = cli_runner.invoke(
        _app(), ["theme", "list", "--dir", str(tmp_path)],
    )
    assert result.exit_code == 0
    assert "Sample" in result.output
    assert "320x320" in result.output


# =========================================================================
# Coverage sanity — sub-app registration drift detection
# =========================================================================


def test_every_sub_app_has_commands_registered() -> None:
    """Each sub-app actually wires its commands.

    A regression where a Typer module gets reorganized but the
    ``@app.command`` decorator isn't reapplied surfaces as an empty
    sub-app — caught here before the CLI ships missing functions.
    """
    from trcc.ui.cli import (
        config,
        device,
        display,
        led,
        system,
        theme,
    )

    assert len(config.app.registered_commands) >= 4
    assert len(device.app.registered_commands) >= 3
    assert len(display.app.registered_commands) >= 32
    assert len(led.app.registered_commands) >= 21
    assert len(system.app.registered_commands) >= 13
    assert len(theme.app.registered_commands) >= 8


# ── `display play` on a VIDEO theme (#150) ────────────────────────────

def _render_dispatch_stub(*, theme_name: str, playback=None):
    """Dispatch stub for the `display play` loop.

    `play` dispatches more than one Command: RestoreDeviceState once before the
    loop, TickDisplay per tick, and ControlCenterSnapshot to read the refresh
    interval (it used to read app.settings directly, which crashed under
    TRCC_DAEMON=1 — #249).  A stub that returns RenderResult for EVERYTHING
    makes the interval read blow up with AttributeError, so answer each Command
    with its own Result type.

    ``playback`` opts into TickDisplay's contract — advance the cursor, then
    report it on the Result.  The loop reads its counters and its pacing from
    that Result now rather than from ``app.media`` (an AppProxy attribute error
    under a daemon — #249), so the stub is what proves the loop no longer needs
    a MediaService handle at all.
    """
    from trcc.core.commands import ControlCenterSnapshot, TickDisplay
    from trcc.core.results import ControlCenterSnapshotResult, RenderResult

    def _dispatch(cmd):
        if isinstance(cmd, ControlCenterSnapshot):
            return ControlCenterSnapshotResult(ok=True, refresh_interval_s=2.0)
        video: dict = {}
        if isinstance(cmd, TickDisplay) and playback is not None:
            playback.advance()
            video = {
                "cursor": playback.cursor,
                "frame_count": playback.frame_count,
                "interval_ms": max(1, int(1000 / playback.fps)),
            }
        return RenderResult(ok=True, key="0416:5302", message="ok",
                            bytes_sent=153600, theme_name=theme_name, **video)

    return _dispatch


def test_display_play_advances_an_active_video(
    cli_runner: CliRunner, cli_app, monkeypatch,
) -> None:
    """`play` now ANIMATES a video override headlessly (#239).

    #150 shipped a nag ("`play` redraws a video as a still every tick — use
    play-video") because outside the GUI nothing advanced the playback cursor,
    so `display play` sent frame 0 forever.  The real fix is to advance it —
    which ``TickDisplay`` now does App-side, so the loop dispatches ONE Command
    and reads the cursor + pacing off its Result instead of reaching for
    ``app.media`` (an AttributeError under TRCC_DAEMON=1 — #249).  This asserts
    the cursor advances and the frame is surfaced, and that the nag is gone.

    Drives the real command body: `play` loops forever, so time.sleep is the
    seam -- raise KeyboardInterrupt there and the handler exits after one tick.
    """
    from trcc.ui.cli import display as cli_display

    class _FakePlayback:
        frames = [b"x"] * 30
        paused = False
        frame_count = 30
        fps = 15

        def __init__(self) -> None:
            self.advanced = 0
            self.cursor = 2

        def advance(self) -> None:
            self.advanced += 1
            self.cursor += 1

    fake = _FakePlayback()

    def _one_tick(_s):
        raise KeyboardInterrupt

    import time as _time
    monkeypatch.setattr(_time, "sleep", _one_tick)   # `play` does `import time` inside
    monkeypatch.setattr(
        cli_app, "dispatch",
        _render_dispatch_stub(theme_name="Misfiled", playback=fake),
    )
    # The loop must NOT touch MediaService any more: blow up if it does, which
    # is exactly what an AppProxy does under a daemon.
    def _no_media(self):
        raise AssertionError(
            "`display play` reached app.media — that crashes under TRCC_DAEMON=1"
        )
    monkeypatch.setattr(type(cli_app), "media", property(_no_media), raising=False)

    result = cli_runner.invoke(cli_display.app, ["play", "0416:5302"])

    out = result.stdout + (result.stderr or "")
    assert fake.advanced >= 1, "play must advance the video cursor each tick"
    assert "video frame 3/30" in out, (
        f"exit={result.exit_code} exc={result.exception!r} out={out!r}"
    )
    assert "is a video" not in out, "the obsolete frozen-nag must be gone"


def test_display_play_stays_quiet_for_a_normal_theme(
    cli_runner: CliRunner, cli_app, monkeypatch,
) -> None:
    """No nag on a still theme — the note must mean something when it appears."""
    from trcc.ui.cli import display as cli_display

    def _one_tick(_s):
        raise KeyboardInterrupt

    import time as _time
    monkeypatch.setattr(_time, "sleep", _one_tick)
    monkeypatch.setattr(
        cli_app, "dispatch",
        _render_dispatch_stub(theme_name="Theme1"),
    )

    result = cli_runner.invoke(cli_display.app, ["play", "0416:5302"])

    out = result.stdout + (result.stderr or "")
    assert "is a video" not in out
    assert "play-video" not in out


# =========================================================================
# system paths --key — a diagnostic must not answer generically by accident
# =========================================================================


def test_system_paths_key_errors_when_the_device_is_not_connected(
    cli_runner: CliRunner, cli_app,
) -> None:
    """``--key`` on an unconnected device fails loudly instead of answering.

    A one-shot CLI does not coldplug (``Connections.discover_and_connect``: "one-shot
    CLI scripts skip it"), so without this guard the command would print the
    GENERIC libraries under a flag that says "this device's" -- indistinguish-
    able from a correct answer, and the user pastes it into an issue.

    The check goes through ``DeviceState``, not ``app.devices``, because that
    attribute does not exist on the AppProxy a daemon-mode client holds (#249).

    MUTATION CHECK -- delete the ``if key:`` guard in ``ui/cli/system.py`` and
    this passes with exit 0 and generic paths on stdout.
    """
    result = cli_runner.invoke(_app(), ["system", "paths", "--key", "dead:beef"])

    assert result.exit_code == 1, result.output
    assert "not connected" in result.output


def test_system_paths_without_key_still_reports_generic_dirs(
    cli_runner: CliRunner, cli_app,
) -> None:
    """No ``--key`` → the resolution-only output every existing caller uses."""
    result = cli_runner.invoke(
        _app(), ["system", "paths", "--resolution", "1600x720"],
    )

    assert result.exit_code == 0, result.output
    assert "theme1600720" in result.output
    assert "config_dir" in result.output


# =========================================================================
# system autostart — WHICH ui starts with the computer
# =========================================================================
#
# All four verbs had ZERO CLI coverage.  Measured by matching full command
# paths from the live Typer app against the argv every test passes to
# ``invoke``: 144 paths, 45 invoked, 99 never — and all four of these among
# them.  The Command beneath was tested; the wrapper was not, so `--target`
# could have been added to a verb nothing would notice breaking.


def test_autostart_enable_accepts_a_target(cli_runner, cli_app) -> None:
    result = cli_runner.invoke(
        _app(), ["system", "autostart", "enable", "--target", "daemon"],
    )
    assert result.exit_code == 0, result.output
    assert "daemon" in result.output


def test_autostart_enable_defaults_to_gui(cli_runner, cli_app) -> None:
    result = cli_runner.invoke(_app(), ["system", "autostart", "enable"])
    assert result.exit_code == 0, result.output
    assert "gui" in result.output


def test_autostart_enable_rejects_an_unknown_target(cli_runner, cli_app) -> None:
    """The refusal must name the valid set — pydantic and typer both accept
    any string here, so the Command's validation is the only guard."""
    result = cli_runner.invoke(
        _app(), ["system", "autostart", "enable", "--target", "nonesuch"],
    )
    assert result.exit_code != 0
    assert "nonesuch" in result.output
    assert "daemon" in result.output, "the valid set was not named"


def test_autostart_status_reports_the_installed_target(
    cli_runner, cli_app,
) -> None:
    cli_runner.invoke(_app(), ["system", "autostart", "enable",
                               "--target", "qtgui"])
    result = cli_runner.invoke(_app(), ["system", "autostart", "status"])
    assert result.exit_code == 0, result.output
    assert "qtgui" in result.output


def test_autostart_refresh_repairs_a_stale_entry(
    cli_runner, cli_app, fake_platform,
) -> None:
    """`autostart refresh` had NO test at all, while the API route had one.

    The verb is the user-facing half of the #201 repair, so "the api can prove
    it and the cli cannot" is the asymmetry, not a missing nicety.
    ``cli_app`` is built on this same ``fake_platform``, so the entry the CLI
    writes is the one asserted on here.
    """
    mgr = fake_platform.autostart()
    cli_runner.invoke(_app(), ["system", "autostart", "enable"])
    mgr.command = "/moved/bin/trcc"

    result = cli_runner.invoke(_app(), ["system", "autostart", "refresh"])

    assert result.exit_code == 0, result.output
    assert mgr.installed_command == "/moved/bin/trcc"


def test_autostart_refresh_reports_when_there_is_nothing_to_refresh(
    cli_runner, cli_app, fake_platform,
) -> None:
    """With no entry installed it says so and installs nothing."""
    result = cli_runner.invoke(_app(), ["system", "autostart", "refresh"])

    assert result.exit_code == 0, result.output
    assert not fake_platform.autostart().is_enabled()


# ── `--metric` spec parsing (#286) ──────────────────────────────────────────


@pytest.mark.parametrize("spec,metric,x,y,color,size", [
    # The example printed in the command's own --help.  It FAILED.
    ("cpu:temp:160,90:#ff8800:24", "cpu:temp", 160, 90, "#ff8800", 24),
    # Both optional fields omitted — the case the reporter's rsplit(":", 3)
    # could not handle, which is why the boundary is found by shape instead.
    ("cpu:temp:160,90", "cpu:temp", 160, 90, "#ffffff", 16),
    ("gpu:0:temp:10,20:#fff", "gpu:0:temp", 10, 20, "#fff", 16),
    ("gpu:amd:0:temp:1,2:#abc:32", "gpu:amd:0:temp", 1, 2, "#abc", 32),
    # A key with no colon at all must keep working.
    ("cpu_temp:5,5", "cpu_temp", 5, 5, "#ffffff", 16),
])
def test_metric_spec_keeps_colons_in_the_metric_key(
    spec: str, metric: str, x: int, y: int, color: str, size: int,
) -> None:
    """A metric key is colon-namespaced, so the key/coords boundary cannot be
    found by counting colons from either end (#286).

    `split(":")` took parts[0] as the key, so `cpu:temp:160,90` parsed the key
    as `cpu` and the coords as `temp` — making --metric unusable with every
    real sensor, the documented example included.
    """
    from trcc.core.commands.theme import metric_element

    assert metric_element(spec) == {
        "type": "metric", "metric": metric, "x": x, "y": y, "color": color,
        "size": size,
    }


@pytest.mark.parametrize("spec", ["bogus", "cpu:temp", "cpu:temp:notcoords", ""])
def test_metric_spec_still_rejects_garbage(spec: str) -> None:
    """Locating coords by shape must not make the parser accept anything."""
    from trcc.core.commands.theme import metric_element

    with pytest.raises(ValueError, match="Invalid metric spec"):
        metric_element(spec)


# ── #228 / #267: a one-shot command on a panel that blanks when frames stop ──


def _cli_on(tmp_path, cli_runner, spec: dict, args: list[str]) -> str:
    """Run the real CLI on one mock device; return stdout + stderr."""
    from trcc.ui.cli import _ctx
    from trcc.ui.cli.main import app as cli

    from .conftest import _CliRenderer
    from .mock_platform import MockPlatform

    _ctx.set_platform(MockPlatform([spec], tmp_path))
    _ctx.set_renderer(_CliRenderer())
    try:
        result = cli_runner.invoke(cli, args)
        return result.output + (result.stderr if result.stderr_bytes else "")
    finally:
        _ctx.get_app.cache_clear()
        _ctx._platform_override = None
        _ctx._renderer_override = None


_WARFRAME_SE = {"type": "lcd", "name": "Warframe SE", "vid": "0416",
                "pid": "5302", "pm": 58, "bcd": "0407",
                "reply": "da db dc dd 00 3a 00 00"}


def test_a_one_shot_on_a_blanking_panel_says_how_to_keep_it_lit(
    tmp_path, cli_runner,
) -> None:
    out = _cli_on(tmp_path, cli_runner, _WARFRAME_SE,
                  ["display", "color", "0416:5302", "ff0000"])
    assert "0416:5302 goes blank when frames stop" in out, out
    # The background App, not `display keepalive`: a new keepalive process
    # holds the saved theme, not the frame this command sent (#267).  The suite
    # runs with TRCC_DAEMON=0, so the advice is to unset it.
    assert "run `unset TRCC_DAEMON`" in out, out
    assert "display keepalive" not in out, out


@pytest.mark.parametrize("reason, advice", [
    ("TRCC_DAEMON=0",
     "TRCC_DAEMON=0 keeps trcc commands off the background App that keeps "
     "panels showing: run `unset TRCC_DAEMON` and they hand the panel to it. "
     "Or use the GUI."),
    ("elevated by SUDO_UID — the shared App is the invoking user's",
     "Run it without sudo: an elevated trcc command does not use the "
     "background App that keeps panels showing. Or use the GUI."),
    ("no AF_UNIX on this platform",
     "This system cannot run the background App that keeps panels showing, "
     "so use the GUI to keep it on screen."),
    (None,
     "The background App that keeps panels showing did not start; "
     "`trcc report` has the reason. Or use the GUI."),
])
def test_the_blanking_note_names_what_actually_keeps_the_panel_lit(
    reason: str | None, advice: str,
) -> None:
    """It said "export TRCC_DAEMON=1" for every reason: a no-op under sudo and
    on Windows, and 1 is the default anyway."""
    from trcc.ui.cli._ctx import keep_it_lit

    assert keep_it_lit(reason) == advice


def test_a_panel_that_holds_its_image_gets_no_note(
        tmp_path, cli_runner, monkeypatch) -> None:
    """No device we drive holds its frame today, so a class that says it
    does stands in: the note follows ``needs_keepalive``, nothing else."""
    from trcc.adapters.device.hid_lcd import HidLcd
    monkeypatch.setattr(HidLcd, "needs_keepalive", property(lambda _: False))
    spec = {"type": "lcd", "name": "LCD", "vid": "0416", "pid": "5302",
            "pm": 58}
    out = _cli_on(tmp_path, cli_runner, spec,
                  ["display", "color", "0416:5302", "ff0000"])
    assert "goes blank when frames stop" not in out, out


def test_a_one_shot_on_a_scsi_panel_says_it_goes_blank(tmp_path, cli_runner) -> None:
    """SCSI drops to USB standby when frames stop (measured 2026-10-18)."""
    spec = {"type": "lcd", "name": "LCD", "vid": "0402", "pid": "3922",
            "pm": 32, "fbl": 100}
    out = _cli_on(tmp_path, cli_runner, spec,
                  ["display", "color", "0402:3922", "ff0000"])
    assert "0402:3922 goes blank when frames stop" in out, out


@pytest.mark.parametrize("remote", [False, True])
def test_the_cli_sees_a_daemon_through_its_ui(
        tmp_path, monkeypatch, remote: bool) -> None:
    """``get_app()`` hands the command bodies the CLI's UserInterface, which is
    never an ``AppProxy`` — even when its App is.  ``isinstance(app, AppProxy)``
    answered False there, and ``play`` would have ticked a daemon's panel a
    second time (#249).  The UI forwards its App's ``remote`` instead.
    MUTATION CHECK: restore the ``isinstance`` check → the True case fails.
    """
    from tests.conftest import FakePlatform
    from trcc.app import App
    from trcc.proxy import AppProxy
    from trcc.ui._uis import CliUI
    from trcc.ui.cli._ctx import daemon_owns_the_panels

    bus = AppProxy() if remote else App(platform=FakePlatform(tmp_path))
    monkeypatch.setattr(CliUI, "compose", lambda self, platform: bus)

    assert daemon_owns_the_panels(CliUI()) is remote


def test_stop_screencast_is_one_command(cli_runner: CliRunner, cli_app) -> None:
    """The same one Command as ``POST /screencast/stop``.  It used to leave the
    daemon's capture driver ticking -- a WARNING at 16 Hz, forever."""
    sent: list[str] = []
    real = cli_app.dispatch
    cli_app.dispatch = lambda cmd: (sent.append(type(cmd).__name__), real(cmd))[1]

    result = cli_runner.invoke(_app(), ["display", "stop-screencast", "0402:3922"])

    assert result.exit_code == 0, result.output
    # ListDevices / DeviceState are the exit hook's blanking-panel check.
    assert [c for c in sent if c not in {"ListDevices", "DeviceState"}] == [
        "StopScreencast"]


@pytest.mark.parametrize(("flag", "hide"), [
    ([], None), (["--hide-border"], True), (["--show-border"], False)])
def test_screencast_region_is_one_command(cli_runner: CliRunner, cli_app,
                                          flag: list[str], hide: bool | None) -> None:
    """No flag leaves the border as it is -- the C# button is a toggle."""
    from trcc.core.commands import SetScreencastRegion

    sent: list[object] = []
    real = cli_app.dispatch
    cli_app.dispatch = lambda cmd: (sent.append(cmd), real(cmd))[1]

    cli_runner.invoke(_app(), ["display", "screencast-region", "0402:3922",
                               "1", "2", "300", "400", *flag])

    assert [c for c in sent if isinstance(c, SetScreencastRegion)] == [
        SetScreencastRegion(key="0402:3922", x=1, y=2, w=300, h=400, hide_border=hide)]


def test_screencast_without_a_region_asks_for_the_stored_one(
        cli_runner: CliRunner, cli_app) -> None:
    """``screencast KEY`` sends 0x0, which the App reads as the stored region.
    The refusal keeps the test from entering the Ctrl-C wait."""
    from trcc.core.commands import StartScreencast
    from trcc.core.results import ScreencastResult

    sent: list[object] = []
    real = cli_app.dispatch

    def _dispatch(cmd: object) -> object:
        sent.append(cmd)
        if isinstance(cmd, StartScreencast):
            return ScreencastResult(ok=False, key=cmd.key, message="refused")
        return real(cmd)

    cli_app.dispatch = _dispatch
    result = cli_runner.invoke(_app(), ["display", "screencast", "0402:3922"])

    assert result.exit_code == 1, result.output
    assert [c for c in sent if isinstance(c, StartScreencast)] == [
        StartScreencast(key="0402:3922")]


def test_a_screencast_stopped_elsewhere_ends_the_cli(
        cli_runner: CliRunner, cli_app) -> None:
    """Another UI stopping the cast ends ``trcc display screencast``: it used
    to sit in its Ctrl-C wait with nothing left to stop (win11 VM, 2026-10-20).

    The start is answered ok without starting anything, so the test needs no
    panel; ``ScreencastStopped`` is what any UI's StopScreencast publishes.

    MUTATION CHECK: drop the subscription -- the 5 s alarm fails this."""
    import signal
    import threading

    from trcc.core.commands import StartScreencast, StopScreencast
    from trcc.core.events import ScreencastStopped
    from trcc.core.results import ScreencastResult

    if not hasattr(signal, "SIGALRM"):
        pytest.skip("needs SIGALRM to fail rather than hang")
    sent: list[object] = []
    real = cli_app.dispatch

    def _dispatch(cmd: object) -> object:
        sent.append(cmd)
        if isinstance(cmd, StartScreencast):
            stop = threading.Timer(0.3, cli_app.events.publish,
                                   (ScreencastStopped(key=cmd.key),))
            stop.start()
            return ScreencastResult(ok=True, key=cmd.key, message="started")
        return real(cmd)

    def _too_long(_signum: int, _frame: object) -> None:
        raise TimeoutError("the CLI ignored ScreencastStopped")

    cli_app.dispatch = _dispatch
    previous = signal.signal(signal.SIGALRM, _too_long)
    signal.alarm(5)
    try:
        result = cli_runner.invoke(_app(), ["display", "screencast", "0402:3922"])
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)

    assert result.exit_code == 0, result.output
    assert "stopped elsewhere" in result.output
    assert not [c for c in sent if isinstance(c, StopScreencast)]


def test_the_note_never_builds_an_app_a_command_did_not(capsys) -> None:
    """``trcc --version`` must not open USB just to decide it has nothing to say."""
    from trcc.ui.cli import _ctx

    _ctx.get_app.cache_clear()
    _ctx.compose_app.cache_clear()
    _ctx.warn_blanking_panels()
    assert _ctx.compose_app.cache_info().currsize == 0   # no App — no USB
    assert _ctx.get_app.cache_info().currsize == 0
    assert capsys.readouterr().err == ""


def test_the_note_is_silent_in_daemon_mode(monkeypatch, capsys) -> None:
    """The daemon owns the panel and keeps streaming after the CLI exits."""
    from functools import lru_cache
    from unittest.mock import MagicMock

    from trcc.proxy import AppProxy
    from trcc.ui.cli import _ctx

    proxy = MagicMock(spec=AppProxy)

    @lru_cache(maxsize=1)
    def fake_get_app():
        return proxy

    fake_get_app()                                  # "a command built it"
    monkeypatch.setattr(_ctx, "get_app", fake_get_app)
    _ctx.warn_blanking_panels()
    proxy.dispatch.assert_not_called()
    assert capsys.readouterr().err == ""


def test_display_play_leaves_the_video_to_the_daemon(monkeypatch, cli_runner) -> None:
    """Under TRCC_DAEMON=1 the daemon's VideoLoop ticks; ticking here too would
    advance every frame twice (#249)."""
    from functools import lru_cache
    from unittest.mock import MagicMock

    from trcc.proxy import AppProxy
    from trcc.ui.cli import _ctx
    from trcc.ui.cli.main import app as cli

    proxy = MagicMock(spec=AppProxy)
    sent: list[str] = []

    def dispatch(cmd):
        sent.append(type(cmd).__name__)
        return MagicMock(ok=True, message="ok")

    proxy.dispatch.side_effect = dispatch

    @lru_cache(maxsize=1)
    def fake_get_app():
        return proxy

    monkeypatch.setattr(_ctx, "get_app", fake_get_app)
    import trcc.ui.cli.display as display_mod
    monkeypatch.setattr(display_mod, "get_app", fake_get_app)

    result = cli_runner.invoke(cli, ["display", "play", "0402:3922"])

    assert result.exit_code == 0, result.output
    assert "daemon is playing 0402:3922" in result.output
    assert "TickDisplay" not in sent


# ── #270: a play loop that loses its panel reconnects instead of exiting ────


class _ScriptedApp:
    """Answers each Command by name from a script; records what it was sent."""

    #: An in-process bus (the ``CommandBus`` port): no daemon drives the panel.
    remote = False

    def __init__(self, script: dict) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.sent: list[str] = []

    def dispatch(self, cmd):
        from unittest.mock import MagicMock
        name = type(cmd).__name__
        self.sent.append(name)
        answers = self.script.get(name)
        answer = answers.pop(0) if answers and len(answers) > 1 else (
            answers[0] if answers else MagicMock(ok=True, message="ok"))
        if isinstance(answer, Exception):
            raise answer
        return answer


def _run_led_play(monkeypatch, cli_runner, app, ticks_before_stop: int = 1):
    """Run `trcc led play` on *app*; stop after N successful tick sleeps."""
    import time as time_mod
    from functools import lru_cache

    from trcc.ui.cli import _ctx
    from trcc.ui.cli import led as led_mod
    from trcc.ui.cli.main import app as cli

    @lru_cache(maxsize=1)
    def fake_get_app():
        return app

    monkeypatch.setattr(_ctx, "get_app", fake_get_app)
    monkeypatch.setattr(led_mod, "get_app", fake_get_app)
    sleeps: list[float] = []

    def sleep(s):
        sleeps.append(s)
        if s == 0.5 and sleeps.count(0.5) >= ticks_before_stop:
            raise KeyboardInterrupt
    monkeypatch.setattr(time_mod, "sleep", sleep)
    result = cli_runner.invoke(cli, ["led", "play", "0416:8001", "-i", "0.5"])
    return result, sleeps


def test_led_play_reconnects_a_lost_panel_and_keeps_going(monkeypatch, cli_runner) -> None:
    from unittest.mock import MagicMock

    from trcc.core.errors import DeviceNotConnectedError

    app = _ScriptedApp({
        "RenderLed": [DeviceNotConnectedError("0416:8001 not connected"),
                      MagicMock(ok=True, message="ok")],
        "DeviceState": [MagicMock(ok=True, connected=False)],
        "ResetDevice": [MagicMock(ok=True, message="reset")],
    })
    result, _ = _run_led_play(monkeypatch, cli_runner, app)
    assert result.exit_code == 0, result.output
    assert "reconnected" in result.output
    assert app.sent.count("RenderLed") == 2 and "ResetDevice" in app.sent


def test_led_play_still_exits_on_a_real_error(monkeypatch, cli_runner) -> None:
    """A failure while the panel is still connected is not a lost panel."""
    from unittest.mock import MagicMock

    app = _ScriptedApp({
        # A second tick ends the loop, so a build that wrongly reconnects
        # FAILS here (exit 0) instead of spinning forever.
        "RenderLed": [MagicMock(ok=False, message="not an LED device"),
                      KeyboardInterrupt()],
        "DeviceState": [MagicMock(ok=True, connected=True)],
    })
    result, _ = _run_led_play(monkeypatch, cli_runner, app)
    assert result.exit_code == 1
    assert "ResetDevice" not in app.sent


def test_led_play_exits_with_the_reason_when_the_first_frame_fails(
        monkeypatch, cli_runner) -> None:
    """The one-shot ``InitializeLed`` connects the device and carries the
    connect reason; the loop never starts against an LED that is not there."""
    from unittest.mock import MagicMock

    app = _ScriptedApp({"InitializeLed": [MagicMock(
        ok=False, message="Not attached: 0416:8001 — permission denied")]})
    result, _ = _run_led_play(monkeypatch, cli_runner, app)
    assert result.exit_code == 1
    assert result.output.splitlines()[-1] == (
        "Not attached: 0416:8001 — permission denied")
    # ListDevices is the exit hook's blanking-panel check, not the loop.
    assert app.sent[0] == "InitializeLed" and "RenderLed" not in app.sent


def test_reconnect_backs_off_and_caps(monkeypatch) -> None:
    import time as time_mod
    from unittest.mock import MagicMock

    from trcc.ui.cli import _ctx

    down = MagicMock(ok=False, message="no device")
    app = _ScriptedApp({"ResetDevice": [down] * 7 + [MagicMock(ok=True)],
                        "ConnectDevice": [down]})
    sleeps: list[float] = []
    monkeypatch.setattr(time_mod, "sleep", sleeps.append)
    _ctx.reconnect_until_back(app, "0416:8001")
    assert sleeps == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]


def test_led_play_leaves_the_leds_to_the_daemon(monkeypatch, cli_runner) -> None:
    """The daemon's LedAnimationLoop animates them; a second ticker doubles
    every effect's speed (the #249 shape, for LEDs)."""
    from functools import lru_cache
    from unittest.mock import MagicMock

    from trcc.proxy import AppProxy
    from trcc.ui.cli import _ctx
    from trcc.ui.cli import led as led_mod
    from trcc.ui.cli.main import app as cli

    proxy = MagicMock(spec=AppProxy)
    proxy.dispatch.return_value = MagicMock(ok=True, message="ok")

    @lru_cache(maxsize=1)
    def fake_get_app():
        return proxy

    monkeypatch.setattr(_ctx, "get_app", fake_get_app)
    monkeypatch.setattr(led_mod, "get_app", fake_get_app)
    result = cli_runner.invoke(cli, ["led", "play", "0416:8001"])
    assert result.exit_code == 0 and "daemon is animating 0416:8001" in result.output
    assert "RenderLed" not in {type(c.args[0]).__name__ for c in proxy.dispatch.call_args_list}


def test_display_play_reconnects_a_lost_panel_too(monkeypatch, cli_runner) -> None:
    import time as time_mod
    from functools import lru_cache
    from unittest.mock import MagicMock

    from trcc.ui.cli import _ctx
    from trcc.ui.cli import display as display_mod
    from trcc.ui.cli.main import app as cli

    app = _ScriptedApp({
        "TickDisplay": [MagicMock(ok=False, message="device gone"),
                        MagicMock(ok=True, frame_count=None, bytes_sent=1,
                                  theme_name="t", message="ok")],
        "DeviceState": [MagicMock(ok=True, connected=False)],
        "ResetDevice": [MagicMock(ok=True, message="reset")],
    })

    @lru_cache(maxsize=1)
    def fake_get_app():
        return app

    monkeypatch.setattr(_ctx, "get_app", fake_get_app)
    monkeypatch.setattr(display_mod, "get_app", fake_get_app)
    ticks: list[float] = []

    def sleep(sec):
        ticks.append(sec)
        if sec == 0.5:
            raise KeyboardInterrupt
    monkeypatch.setattr(time_mod, "sleep", sleep)

    result = cli_runner.invoke(cli, ["display", "play", "0402:3922", "-i", "0.5"])
    assert result.exit_code == 0, result.output
    assert "reconnected" in result.output and app.sent.count("TickDisplay") == 2


# =========================================================================
# trcc api --tls
# =========================================================================


def test_api_tls_serves_the_self_signed_pair_and_prints_its_fingerprint(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trcc.ui.api import main as api_main

    del cli_app
    served: dict = {}
    monkeypatch.setattr(api_main, "serve", lambda **kw: served.update(kw))

    result = cli_runner.invoke(_app(), ["api", "--tls", "--port", "9443"])

    assert result.exit_code == 0, result.output
    files = served["tls"]
    assert files is not None
    assert Path(files.cert).is_file() and Path(files.key).is_file()
    assert f"TLS certificate SHA-256: {files.fingerprint}" in result.output
    assert "Serving on https://127.0.0.1:9443" in result.output


def test_api_without_tls_is_plain_http(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trcc.ui.api import main as api_main

    del cli_app
    served: dict = {}
    monkeypatch.setattr(api_main, "serve", lambda **kw: served.update(kw))

    result = cli_runner.invoke(_app(), ["api", "--port", "9080"])

    assert result.exit_code == 0, result.output
    assert served["tls"] is None
    assert "Serving on http://127.0.0.1:9080" in result.output


def test_api_says_in_one_line_why_its_libraries_did_not_load(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#348: pydantic refused its pydantic-core with ``SystemError`` and
    ``trcc serve`` died on a traceback, after its session had started.
    MUTATION CHECK: catch only ``ImportError`` and the SystemError escapes."""
    import importlib

    from trcc.ui.api import main as api_main

    del cli_app
    served: dict = {}
    monkeypatch.setattr(api_main, "serve", lambda **kw: served.update(kw))
    real = importlib.import_module

    def broken(name: str, package: str | None = None):
        if name == "uvicorn":
            raise SystemError("The installed pydantic-core version (2.50.2) "
                              "is incompatible")
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", broken)

    result = cli_runner.invoke(_app(), ["serve"])

    assert result.exit_code == 1
    assert ("The REST API cannot start: SystemError: The installed "
            "pydantic-core version (2.50.2) is incompatible\n"
            "Run `trcc doctor` -- its api-stack line says how to fix it."
            ) in result.output
    assert "Traceback" not in result.output
    assert served == {}                      # nothing was started


def test_api_refuses_a_certificate_without_its_key(
    cli_runner: CliRunner, cli_app, tmp_path,
) -> None:
    del cli_app
    result = cli_runner.invoke(_app(), ["api", "--tls-cert", str(tmp_path / "c.pem")])

    assert result.exit_code == 2
    assert "--tls-cert and --tls-key go together" in result.output


def test_the_api_face_hands_its_tls_files_to_uvicorn(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    import uvicorn

    from trcc.core.results import ApiTlsResult
    from trcc.ui._uis import ApiUI
    from trcc.ui.api import main as api_main

    ran: dict = {}

    def serve(self: uvicorn.Server, sockets: object = None) -> None:
        ran.update(ssl_certfile=self.config.ssl_certfile,
                   ssl_keyfile=self.config.ssl_keyfile)
        self.started = True

    monkeypatch.setattr(uvicorn.Server, "run", serve)
    monkeypatch.setattr(api_main, "build_app", lambda trcc: object())

    assert ApiUI(port=9443, tls=ApiTlsResult(
        ok=True, cert=str(tmp_path / "c.pem"), key=str(tmp_path / "k.pem"),
        fingerprint="AA")).run() == 0

    assert (ran["ssl_certfile"], ran["ssl_keyfile"]) == (
        str(tmp_path / "c.pem"), str(tmp_path / "k.pem"))


def test_system_follow_status_and_off(cli_runner: CliRunner, cli_app) -> None:
    """#160: `trcc system follow` -- status by default, and off."""
    del cli_app
    status = cli_runner.invoke(_app(), ["system", "follow"])
    assert status.exit_code == 0, status.output
    assert status.output == (
        "Nothing follows -- TRCC sends no colours to other lights\n"
        "  following: off (OpenRGB at 127.0.0.1:6742)\n"
        "  source   : the first LED cooler\n"
        "  lights   : all\n")
    off = cli_runner.invoke(_app(), ["system", "follow", "off",
                                     "--port", "6800"])
    assert off.exit_code == 0, off.output
    assert off.output == (
        "Nothing follows -- TRCC sends no colours to other lights\n"
        "  following: off (OpenRGB at 127.0.0.1:6800)\n"
        "  source   : the first LED cooler\n"
        "  lights   : all\n")
    bad = cli_runner.invoke(_app(), ["system", "follow", "maybe"])
    assert bad.exit_code != 0


def test_system_follow_an_lcd_on_chosen_lights(cli_runner: CliRunner, cli_app) -> None:
    """An LCD's picture as the source, on the lights the user picked -- kept
    until changed; '--target all' gives every light back."""
    del cli_app
    picked = cli_runner.invoke(_app(), [
        "system", "follow", "off", "--source", "0402:3922",
        "--mapping", "single", "--target", "i2c-3/0x19",
        "--target", "ASUS Aura Motherboard"])
    assert picked.exit_code == 0, picked.output
    assert picked.output.endswith(
        "  source   : 0402:3922 (single, vivid)\n"
        "  lights   : i2c-3/0x19, ASUS Aura Motherboard\n")
    kept = cli_runner.invoke(_app(), ["system", "follow"])
    assert kept.output.endswith("  lights   : i2c-3/0x19, ASUS Aura Motherboard\n")
    every = cli_runner.invoke(_app(), ["system", "follow", "off", "--target", "all"])
    assert every.output.endswith("  lights   : all\n")
    bad = cli_runner.invoke(_app(), ["system", "follow", "off", "--source", "not-a-key"])
    assert bad.exit_code == 1


def test_listing_the_api_routes_starts_no_app(
    cli_runner: CliRunner, cli_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``list-endpoints`` built the API app with no App, which in the default
    mode found or STARTED the shared App -- USB and all -- to print a list of
    routes.  MUTATION CHECK: call build_app() bare again -> the sentinel raises."""
    from trcc import daemon

    del cli_app

    def no_app(**kw):
        raise AssertionError("listing routes started the shared App")

    monkeypatch.setenv("TRCC_DAEMON", "1")
    monkeypatch.setattr(daemon, "ensure_daemon", no_app)

    result = cli_runner.invoke(_app(), ["system", "list-endpoints"])

    assert result.exit_code == 0, result.output
    assert "endpoint(s)." in result.output
    assert int(result.output.rsplit("\n", 2)[-2].split()[0]) > 100


def test_system_ram_lighting_on_an_os_without_it(cli_runner: CliRunner, cli_app) -> None:
    """The opt-in RAM grant: status by default; enable fails plainly where the
    OS has none (the test platform), never pretending it worked."""
    del cli_app
    status = cli_runner.invoke(_app(), ["system", "ram-lighting"])
    assert status.exit_code == 0, status.output
    assert status.output == ("RAM lighting is not available on this system yet\n"
                             "  state: unsupported\n")
    enable = cli_runner.invoke(_app(), ["system", "ram-lighting", "enable"])
    assert enable.exit_code == 1, enable.output
    bad = cli_runner.invoke(_app(), ["system", "ram-lighting", "maybe"])
    assert bad.exit_code != 0


def test_system_rgb_and_ram_effect_on_an_os_without_the_bus(cli_runner: CliRunner, cli_app) -> None:
    """The test platform has no SMBus: the scan says so and fails; listing
    without a scan touches nothing; a bad colour is refused by the CLI."""
    del cli_app
    listed = cli_runner.invoke(_app(), ["system", "rgb"])
    assert listed.exit_code == 0, listed.output
    assert "(not searched yet -- `trcc system rgb --scan`)" in listed.output
    scanned = cli_runner.invoke(_app(), ["system", "rgb", "--scan"])
    assert scanned.exit_code == 1
    assert "\nRAM: no SMBus access on FakePlatform" in scanned.output
    lone = cli_runner.invoke(_app(), ["system", "rgb", "--host", "10.0.0.2"])
    assert lone.exit_code != 0        # an address only means something to a scan
    moved = cli_runner.invoke(_app(), ["system", "rgb", "--scan", "--host",
                                       "10.0.0.2", "--port", "6800"])
    assert "; OpenRGB: not reachable" in moved.output
    follow = cli_runner.invoke(_app(), ["system", "follow", "status"])
    assert "(OpenRGB at 10.0.0.2:6800)" in follow.output
    effect = cli_runner.invoke(_app(), ["system", "ram-effect", "rainbow"])
    assert effect.exit_code == 1
    bad = cli_runner.invoke(_app(), ["system", "ram-effect", "static",
                                     "--color", "300,0"])
    assert bad.exit_code != 0


def test_system_aura_effect_dispatches_and_refuses(cli_runner: CliRunner, cli_app) -> None:
    """No Find yet: SetAuraEffect says so; a bad colour never leaves the CLI."""
    del cli_app
    refused = cli_runner.invoke(_app(), ["system", "aura-effect", "static",
                                         "--light", "aura/argb1",
                                         "--color", "255,0,0"])
    assert refused.exit_code == 1
    assert "no motherboard lights listed -- press Find lights first" in refused.output
    bad = cli_runner.invoke(_app(), ["system", "aura-effect", "static",
                                     "--color", "300,0"])
    assert bad.exit_code != 0


def test_system_linked_color_dispatches_and_refuses(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    refused = cli_runner.invoke(_app(), ["system", "linked-color", "temp",
                                         "--light", "aura/argb1", "--sensor", "gpu"])
    assert refused.exit_code == 1
    assert "no light aura/argb1 -- press Find lights" in refused.output
    assert cli_runner.invoke(_app(), ["system", "linked-color", "temp"]).exit_code != 0
    assert cli_runner.invoke(_app(), ["system", "linked-color", "fan",
                                      "--light", "x"]).exit_code != 0


def test_system_rgb_lists_the_last_find_and_says_so(cli_runner: CliRunner, cli_app) -> None:
    """After a restart the sticks come from the settings -- listed, marked,
    and no bus touched."""
    from trcc.modules.rgb.core.models import LightKind, RgbMirrorDevice

    from .conftest import rgb_module

    rgb_module(cli_app).settings.set_found_lights(LightKind.RAM, (
        RgbMirrorDevice(0, "Vengeance (i2c-3 0x19)", 10, "i2c-3/0x19"),))
    listed = cli_runner.invoke(_app(), ["system", "rgb"])
    assert listed.exit_code == 0, listed.output
    assert ("  (found at the last search -- `trcc system rgb --scan` to check "
            "again)\n  ram     i2c-3/0x19               Vengeance (i2c-3 0x19) "
            "(10 LEDs)\n") in listed.output
    assert "not searched yet" not in listed.output


def test_system_aura_leds_refuses_a_header_no_find_listed(cli_runner: CliRunner, cli_app) -> None:
    """The CLI dispatches SetAuraLeds; FakePlatform has no board to list."""
    del cli_app
    refused = cli_runner.invoke(_app(), ["system", "aura-leds", "1", "8"])
    assert refused.exit_code == 1
    # An error is its message alone (his rule, 2026-10-22): nothing after it.
    assert refused.output.endswith(
        "\nno ARGB header 1 -- press Find lights to list the board's headers\n")
    zero = cli_runner.invoke(_app(), ["system", "aura-leds", "0", "8"])
    assert zero.exit_code != 0                 # headers count from 1


def test_rgb_off_is_an_error_and_says_nothing_else(cli_runner: CliRunner,
                                                    cli_app) -> None:
    """A refusal is an error: its message, exit 1, and none of the Result's
    other fields -- they are defaults ("not searched yet", "RAM access:
    unsupported"), not facts.  MUTATION CHECK: drop the early return in
    ``_echo_lights`` or move ``ram-lighting``'s exit below its fields."""
    from trcc.core.commands import SetModuleEnabled

    cli_app.dispatch(SetModuleEnabled(key="rgb", enabled=False))
    for argv in (["system", "rgb"], ["system", "ram-lighting"],
                 ["system", "ram-effect", "rainbow"]):
        result = cli_runner.invoke(_app(), argv)
        assert (result.exit_code, result.output.splitlines()[-1:]) == (
            1, ["RGB Lighting is off -- turn it on in Modules"]), argv
        assert "RAM access" not in result.output and "state:" not in result.output


def test_system_aura_blink_says_why_with_no_board(cli_runner: CliRunner, cli_app) -> None:
    """The CLI dispatches BlinkAuraHeader; FakePlatform has no board."""
    del cli_app
    refused = cli_runner.invoke(_app(), ["system", "aura-blink", "1"])
    assert refused.exit_code == 1
    assert ("\ncannot blink: no motherboard RGB that TRCC drives was found\n"
            ) in refused.output
    assert cli_runner.invoke(_app(), ["system", "aura-blink", "0"]).exit_code != 0


def test_system_openrgb_ports_says_what_to_type(cli_runner: CliRunner, cli_app) -> None:
    """``trcc system openrgb-ports``: the page's lines, in the terminal --
    no cooler's port is open before a session starts."""
    del cli_app
    result = cli_runner.invoke(_app(), ["system", "openrgb-ports"])
    assert result.exit_code == 0, result.output
    assert result.output == "No cooler is connected -- OpenRGB has none to light.\n"


def test_dispatch_runs_any_command_by_name(cli_runner: CliRunner, cli_app) -> None:
    """``trcc dispatch``: a module's Query by name, its fields printed by
    value, no command of its own needed."""
    del cli_app
    result = cli_runner.invoke(_app(), ["dispatch", "RamLighting"])
    assert result.exit_code == 0, result.output
    assert result.output == ("RAM lighting is not available on this system yet\n"
                             "  state: unsupported\n")


def test_dispatch_lists_and_refuses_cleanly(cli_runner: CliRunner, cli_app) -> None:
    del cli_app
    listing = cli_runner.invoke(_app(), ["dispatch", "--list"])
    assert "LedSnapshot key=<str>" in listing.output.splitlines()
    unknown = cli_runner.invoke(_app(), ["dispatch", "NoSuch"])
    assert unknown.exit_code == 2
    assert "Unknown command: 'NoSuch'" in " ".join(unknown.output.split())
