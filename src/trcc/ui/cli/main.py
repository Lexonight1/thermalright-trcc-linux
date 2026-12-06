"""TRCC CLI — top-level typer app.

Every CLI verb builds a Command and hands it to App.dispatch.  The
rendering of results (stdout / exit codes) is the only logic that lives
here; all business rules live in Commands.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from typer.core import TyperGroup

from ...core.commands import DaemonStatus, StopDaemon
from . import config, device, display, led, module, system, theme
from ._ctx import dumps_json, get_app, warn_blanking_panels

if TYPE_CHECKING:
    from ...core.results import ApiTlsResult

from ..presentation.display_source import describe_game_mode, describe_source

log = logging.getLogger(__name__)

class _AsksTheApp(TyperGroup):
    """A ``trcc`` group a module may add commands to.  Meeting a name it does
    not have, it asks the App which modules it runs and adds their commands
    -- an installed module is the App's to know, not this process's.  Only
    then: a built-in command never waits on the App, so ``trcc daemon``,
    ``kill`` and ``report`` never start or reach one."""

    # Unannotated on purpose: the types come from TyperGroup.get_command, so
    # they are Typer's own Click since 0.26 and the ``click`` package before --
    # no annotation names both (2026-10-26: one naming ``click`` failed CI).
    def get_command(self, ctx, cmd_name):
        found = super().get_command(ctx, cmd_name)
        if found is not None or ctx.resilient_parsing or cmd_name.startswith("-"):
            return found
        log.info("trcc %s: no %r here -- asking the App for its modules",
                 ctx.info_name, cmd_name)
        if not add_app_module_commands():
            return None
        # This group was built before they were added: find its twin in a
        # tree built now, by the names that led here.
        names: list[str] = []
        at = ctx
        while at.parent is not None:
            names.append(str(at.info_name))
            at = at.parent
        group = typer.main.get_command(app)
        # TyperGroup, not click.Group: a newer Typer (0.26, 0.27 measured)
        # builds groups on a Click of its own, not the ``click`` package's.
        for name in reversed(names):
            group = group.commands.get(name) if isinstance(group, TyperGroup) else None
        found = group.commands.get(cmd_name) if isinstance(group, TyperGroup) else None
        log.debug("trcc %s: %r after asking -> %s", ctx.info_name, cmd_name,
                  found is not None)
        return found


app = typer.Typer(
    help="TRCC — Thermalright LCD/LED cooler control.",
    no_args_is_help=True,
    add_completion=False,
    cls=_AsksTheApp,
)

app.add_typer(device.app, name="device", cls=_AsksTheApp)
app.add_typer(display.app, name="display", cls=_AsksTheApp)
app.add_typer(led.app, name="led", cls=_AsksTheApp)
app.add_typer(system.app, name="system", cls=_AsksTheApp)
app.add_typer(config.app, name="config", cls=_AsksTheApp)
app.add_typer(theme.app, name="theme", cls=_AsksTheApp)


@app.command("quickstart")
def quickstart(
    yes: bool = typer.Option(
        False, "--yes", "-y",
        help=(
            "If a device is found, also connect + push a green test frame.  "
            "Default: stop after scan so you can inspect what's there."
        ),
    ),
) -> None:
    """Guided first-session flow for new users.

    Runs the doctor, scans for devices, and walks you through what to
    do next.  Pass ``--yes`` to also test-connect to the first device
    found.  Safe to re-run any time.
    """
    log.info("cli quickstart: yes=%s", yes)
    from ...core.commands import (
        ConnectDevice,
        MarkFirstRunDone,
        RunQuickstart,
        SendColor,
    )

    app_obj = get_app()
    result = app_obj.dispatch(RunQuickstart())

    for step in result.steps:
        marker = {"ok": "[ ok ]", "warn": "[warn]", "fail": "[fail]"}.get(
            step.status, "[ -- ]",
        )
        typer.echo(f"{marker}  {step.name:8}  {step.message}")
        if step.next_step_hint:
            typer.echo(f"          → {step.next_step_hint}")

    if not result.completed_ok:
        # If we stopped at a FAIL, exit non-zero so scripts can branch.
        if any(s.status == "fail" for s in result.steps):
            raise typer.Exit(code=1)
        return

    # Quickstart got through scan.  If --yes was passed and a device
    # exists, do the smallest possible end-to-end test: connect + green.
    if yes:
        scan_step = next(
            (s for s in result.steps if s.name == "scan"), None,
        )
        if scan_step is None or "First:" not in scan_step.message:
            return
        # Pull the key out of the scan step's message (we put it there
        # in the Service so any UI can re-parse).
        try:
            key = scan_step.message.split("First:")[1].strip().rstrip(".")
        except IndexError:
            return
        typer.echo("")
        typer.echo(f"Attempting handshake with {key} …")
        connect = app_obj.dispatch(ConnectDevice(key=key))
        typer.echo(f"  {connect.message}")
        if not connect.ok:
            raise typer.Exit(code=1)
        typer.echo("Pushing test frame (solid green) — your screen should "
                   "turn green for a moment…")
        color = app_obj.dispatch(SendColor(key=key, r=0, g=255, b=0))
        typer.echo(f"  {color.message}")
        if color.ok:
            typer.echo(
                "\nQuickstart succeeded on real hardware.  "
                "trcc is ready to use.",
            )
            app_obj.dispatch(MarkFirstRunDone())
        else:
            raise typer.Exit(code=1)


@app.command("setup")
def setup(
    yes: bool = typer.Option(False, "--yes", "-y",
                             help="Apply the changes (the default)"),
    dry_run: bool = typer.Option(False, "--dry-run",
                                 help="Show what would be done, change nothing"),
) -> None:
    """Alias for ``trcc system setup`` — OS-specific setup (udev rules on
    Linux, WinUSB guide on Windows).  New users reach for the short form. (#194)

    Takes the same flags as the command it aliases: an alias that accepts a
    smaller set is a second, quietly different command.
    """
    log.info("cli setup (alias → system setup): yes=%s dry_run=%s", yes, dry_run)
    system.setup(yes=yes, dry_run=dry_run)


def _ensure_logging() -> None:
    """Configure logging if this process has not already — see gui()."""
    from ...adapters.infra.logging import ensure_configured
    if ensure_configured():
        log.info("_ensure_logging: configured for a direct entry point")


@app.command("qtgui")
def qtgui(
    resume: bool = typer.Option(
        False, "--resume", "--tray", "--minimized",
        help=(
            "Start hidden in the system tray instead of showing the window "
            "— used by autostart on login."
        ),
    ),
) -> None:
    """Launch the Qt-native GUI (layout-driven).

    See ``gui`` for the Windows-style one.

    ``--resume`` starts hidden in the tray, the same as ``gui``.  Without it
    qtgui could not be autostarted sanely: it would pop a window on every
    login where the gui skin comes up quietly.
    """
    # Same sentinel trap as gui() below: this is also a direct entry point,
    # so `resume` can arrive as typer's OptionInfo (truthy!) rather than a
    # bool.  `is True` means "the parsed flag", nothing else.
    start_hidden = resume is True
    _ensure_logging()   # same reason as gui() — see below
    log.info("cli qtgui: start_hidden=%s", start_hidden)
    from ..qtgui import launch
    # SystemExit (not typer.Exit): gui/qtgui are ALSO direct entry points
    # (trcc-gui/trcc-lcd scripts + the Windows trcc-gui.exe frozen __main__),
    # invoked OUTSIDE typer's runner.  typer.Exit only means something inside
    # that runner — raised here it escapes unhandled and the PyInstaller build
    # dies with "Failed to execute script" (#187).  SystemExit exits cleanly in
    # every context (frozen exe, console script, AND `python -m trcc qtgui`).
    raise SystemExit(launch(start_hidden=start_hidden))


@app.command("hud")
def hud() -> None:
    """Launch hudgui -- the gui redesigned as a HUD: a chrome menu bar, the
    live panel preview, and panels that drop down over it."""
    _ensure_logging()   # same reason as gui() -- a direct entry point too
    log.info("cli hud")
    from .._uis import HudUI
    raise SystemExit(HudUI.launch())


@app.command("gui")
def gui(
    resume: bool = typer.Option(
        False, "--resume", "--tray", "--minimized",
        help=(
            "Start hidden in the system tray instead of showing the window "
            "— used by XDG autostart on login.  The last-used theme is "
            "restored automatically."
        ),
    ),
    decorated: bool = typer.Option(
        False, "--decorated",
        help=(
            "Draw the window with your desktop's normal title bar and "
            "borders instead of the frameless Windows-style shell.  Use it "
            "if the window will not move or your window manager does not "
            "decorate frameless windows."
        ),
    ),
) -> None:
    """Launch the Windows-style GUI.

    ``--resume`` starts hidden in the tray (XDG autostart-on-login);
    bare ``trcc gui`` shows the window.

    ``--decorated`` asks the window manager for a normal frame.  The
    default shell is frameless and drags by its top strip, which some
    window managers will not move at all — leaving the window pinned
    where it opened with no way to shift it (#231).  The capability
    already existed and two guides already documented the flag; only
    the flag itself was missing (#247).
    """
    # gui() is ALSO a direct entry point — the `trcc-gui` console script and
    # the frozen ``trcc-gui.exe`` (__main__.py) call it OUTSIDE typer with no
    # args, so `resume` arrives as typer's OptionInfo sentinel (truthy!), not
    # a bool.  `is True` is the parsed-flag only; direct calls show the window.
    start_hidden = resume is True
    want_frame = decorated is True
    # ``trcc-gui`` / ``trcc-lcd`` are console scripts bound straight to this
    # function, so typer's root callback never runs and NOTHING has configured
    # logging.  Measured: 0 handlers, level WARNING, no file — an entire launch
    # path with no diagnostics.  No-op under `trcc gui`, where _root already did.
    _ensure_logging()
    log.info("cli gui: start_hidden=%s decorated=%s", start_hidden, want_frame)
    from ..gui import launch
    # SystemExit (not typer.Exit) — see qtgui above: this is a direct entry
    # point too (the trcc-gui / trcc-lcd console scripts call gui() outside
    # typer), so typer.Exit would escape unhandled (#187).
    raise SystemExit(launch(start_hidden=start_hidden, decorated=want_frame))


@app.command("api")
def api(
    host: str = typer.Option("127.0.0.1", "--host", "-H", help="Bind address"),
    port: int = typer.Option(8080, "--port", "-p", help="Bind port"),
    token: str | None = typer.Option(
        None, "--token", "-t",
        help=(
            "Persistent API token.  When set, every request must carry "
            "`X-API-Token: <token>`.  When omitted with --host 127.0.0.1, "
            "the API is unauth'd (loopback dev mode).  Omitting it with "
            "any other --host is REJECTED — refusing to bind a public "
            "interface without auth.  Use --token random:<n> to generate."
        ),
    ),
    pair: bool = typer.Option(
        False, "--pair",
        help=(
            "Show a one-time 6-char pairing code in the terminal.  "
            "Remote devices POST it to /pair to exchange for the API "
            "token.  Requires --token."
        ),
    ),
    tls: bool = typer.Option(
        False, "--tls",
        help=(
            "Serve HTTPS with a self-signed certificate, made once and kept "
            "in the config directory.  Its SHA-256 fingerprint is printed so "
            "a client can pin it."
        ),
    ),
    tls_cert: Path | None = typer.Option(
        None, "--tls-cert", help="Your own certificate (PEM).  Needs --tls-key; implies --tls."),
    tls_key: Path | None = typer.Option(
        None, "--tls-key", help="Your own private key (PEM).  Needs --tls-cert; implies --tls."),
) -> None:
    """Launch the REST API (FastAPI + uvicorn).

    Three operating modes:

      * ``trcc api`` — loopback only (127.0.0.1), no auth.  Dev default.
      * ``trcc api --host 0.0.0.0 --token <secret>`` — public bind,
        token required on every request.  Use a long random secret.
      * ``trcc api --host 0.0.0.0 --token <secret> --pair`` — same as
        above plus the pairing endpoint; a 6-char code is shown so a
        remote app can fetch the token without out-of-band copy/paste.

    Refusal: ``--host`` other than ``127.0.0.1`` / ``localhost`` without
    ``--token`` exits 2 — would otherwise expose every endpoint to LAN.
    """
    log.info(
        "cli api: host=%s port=%s token_set=%s pair=%s",
        host, port, token is not None, pair,
    )
    import importlib
    import secrets

    try:
        from ..api.main import configure_auth, serve, set_pairing_code

        # The server itself, which ``ApiUI.run`` imports only once a session
        # is up: a broken one must stop here, before any panel is touched.
        importlib.import_module("uvicorn")
    except Exception as e:
        # ``Exception``, not ``ImportError``: pydantic refuses a pydantic-core
        # of another version with ``SystemError`` (#348).  The traceback goes
        # to the log file, where ``trcc report`` finds it; the terminal gets
        # the cause and where the fix is.  INFO, because the terminal prints
        # WARNING and up: ``log.exception`` put the traceback straight back
        # on it (caught by the test, 2026-12-06).
        log.info("cli api: the REST API's libraries did not load",
                 exc_info=True)
        typer.secho(
            f"The REST API cannot start: {type(e).__name__}: {e}\n"
            "Run `trcc doctor` -- its api-stack line says how to fix it.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=1) from e

    is_loopback = host in {"127.0.0.1", "localhost", "::1"}
    resolved_token: str | None = token
    if resolved_token and resolved_token.startswith("random:"):
        try:
            n = int(resolved_token.split(":", 1)[1])
        except (ValueError, IndexError):
            n = 32
        resolved_token = secrets.token_urlsafe(max(16, n))
        typer.echo(f"Generated random token: {resolved_token}")

    if not is_loopback and not resolved_token:
        typer.echo(
            f"ERROR: refusing to bind {host} without --token — every "
            "endpoint would be reachable from the LAN.  Re-run with "
            "--token <secret> (or --token random:32 to generate one).",
            err=True,
        )
        raise typer.Exit(code=2)

    configure_auth(resolved_token)
    if pair:
        if not resolved_token:
            typer.echo(
                "ERROR: --pair requires --token (the pairing endpoint "
                "returns the token, so the token must be set).",
                err=True,
            )
            raise typer.Exit(code=2)
        code = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789")
                       for _ in range(6))
        set_pairing_code(code)
        typer.echo("")
        typer.echo(f"Pairing code: {code}  (POST /pair?code={code})")
        typer.echo("")

    tls_files = _api_tls(host, tls, tls_cert, tls_key)
    scheme = "https" if tls_files else "http"
    if host in ("0.0.0.0", "::"):
        from ...adapters.infra.network import get_lan_ip
        lan_ip = get_lan_ip()
        typer.echo(f"API reachable at: {scheme}://{lan_ip}:{port}")
    if tls_files:
        typer.echo(f"TLS certificate SHA-256: {tls_files.fingerprint}")
    # uvicorn's own "running on" line now goes to the log like every other
    # record, which the terminal shows only at -v — so say it here.
    typer.echo(f"Serving on {scheme}://{host}:{port} (Ctrl-C to stop)")
    serve(host=host, port=port, tls=tls_files)


def _api_tls(host: str, tls: bool, cert: Path | None,
             key: Path | None) -> ApiTlsResult | None:
    """The TLS files ``trcc api`` serves: the user's, a self-signed pair, or none.

    ``--tls-cert`` and ``--tls-key`` come together or not at all; either one
    means TLS.  The files come from ``ProvideApiTls`` — this UI never touches
    the certificate or the network itself.
    """
    log.info("_api_tls: host=%s tls=%s cert=%s key=%s", host, tls, cert, key)
    if (cert is None) != (key is None):
        typer.echo("ERROR: --tls-cert and --tls-key go together.", err=True)
        raise typer.Exit(code=2)
    if not (tls or cert):
        return None
    from ...core.commands import ProvideApiTls
    return get_app().dispatch(ProvideApiTls(bind_host=host, cert=cert, key=key))

@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", "--host", "-H", help="Bind address"),
    port: int = typer.Option(8080, "--port", "-p", help="Bind port"),
    token: str | None = typer.Option(
        None, "--token", "-t",
        help="Same semantics as `trcc api --token` — see `trcc api --help`.",
    ),
    pair: bool = typer.Option(
        False, "--pair",
        help="Same semantics as `trcc api --pair` — see `trcc api --help`.",
    ),
    tls: bool = typer.Option(
        False, "--tls",
        help=(
            "Serve HTTPS with a self-signed certificate, made once and kept "
            "in the config directory.  Its SHA-256 fingerprint is printed so "
            "a client can pin it."
        ),
    ),
    tls_cert: Path | None = typer.Option(
        None, "--tls-cert", help="Your own certificate (PEM).  Needs --tls-key; implies --tls."),
    tls_key: Path | None = typer.Option(
        None, "--tls-key", help="Your own private key (PEM).  Needs --tls-cert; implies --tls."),
) -> None:
    """Alias for ``trcc api`` — launches the REST API + uvicorn.

    The ``serve`` name matches legacy CLI ergonomics; ``api`` still
    works for backwards-compat with existing scripts.
    """
    log.info(
        "cli serve: host=%s port=%s token_set=%s pair=%s",
        host, port, token is not None, pair,
    )
    api(host=host, port=port, token=token, pair=pair, tls=tls,
        tls_cert=tls_cert, tls_key=tls_key)


@app.command("daemon")
def daemon() -> None:
    """Run the background daemon that owns USB + serves CLI/API clients.

    One process per user.  Binds a Unix socket at
    ``$XDG_RUNTIME_DIR/trcc.sock`` (``~/.cache/trcc.sock`` where that is
    unset, e.g. macOS) and serves Commands until
    SIGTERM / SIGINT or a remote ``trcc kill``.  This is the shared App:
    every other trcc command and window finds it and uses it, and the first
    one to need it starts it when none is running.
    """
    log.info("cli daemon")
    from ...daemon import run_daemon
    raise typer.Exit(code=run_daemon())


@app.command("service", hidden=True)
def service(
    foreground: bool = typer.Option(
        False, "--foreground",
        help="Serve in this terminal (elevated) instead of under Windows.",
    ),
) -> None:
    """Windows only: TRCC's SYSTEM service, which drives SCSI panels and
    reads PawnIO for an App that is not running as administrator.

    The installer registers ``trcc-gui.exe service``; Windows starts it.
    """
    log.info("cli service: foreground=%s", foreground)
    from ...adapters.system.win_service import NOT_STARTED_BY_WINDOWS, run_service
    code = run_service(foreground=foreground)
    if code == NOT_STARTED_BY_WINDOWS:
        typer.echo("This is the TRCC Windows service.  To test it in this "
                   "terminal: trcc service --foreground", err=True)
    elif code:
        typer.echo("The TRCC service exists on Windows only.", err=True)
    raise typer.Exit(code=code)


@app.command("kill")
def kill() -> None:
    """Ask the running daemon to shut down, return when its socket is gone."""
    log.info("cli kill")
    result = get_app().dispatch(StopDaemon())
    typer.echo(result.message)
    if not result.ok:
        raise typer.Exit(code=1)


@app.command("status")
def status(
    json_output: bool = typer.Option(
        False, "--json", help="Emit JSON instead of human text.",
    ),
) -> None:
    """Show unified app + LCD + LED state.

    Composes :class:`ControlCenterSnapshot` (app prefs) with per-device
    :class:`LcdSnapshot` / :class:`LedSnapshot` — one round-trip for "what
    state is everything in right now?".  Pass ``--json`` for scripts.
    Use :command:`trcc daemon-status` for daemon reachability checks.
    """
    log.info("cli status: json_output=%s", json_output)
    import dataclasses

    from ...core.commands import (
        ControlCenterSnapshot,
        DiscoverDevices,
        LcdSnapshot,
        LedSnapshot,
        ListDevices,
    )
    from ...core.models import Kind
    from ._ctx import daemon_owns_the_panels

    app_obj = get_app()
    app_snap = app_obj.dispatch(ControlCenterSnapshot())
    if daemon_owns_the_panels(app_obj):
        # The shared App has attached everything already.  Discovering here
        # scanned USB -- a control transfer to every panel it was streaming
        # to -- and announced each device to every open window.
        attached = app_obj.dispatch(ListDevices()).devices
        units = [(e.key, e.kind == Kind.LED.value, e.product) for e in attached]
    else:
        # In-process, nothing is attached until a scan, and no other process
        # is driving the panels.  No handshake either, so the name is the
        # catalog's guess for the USB id -- and says so (#176).
        units = [(k, p.kind == Kind.LED, f"{p.product} (catalog)")
                 for k, p in app_obj.dispatch(DiscoverDevices()).units()]
    log.info("cli status: %d device(s)", len(units))

    names = {k: name for k, _, name in units}
    lcd_keys = [k for k, is_led, _ in units if not is_led]
    led_keys = [k for k, is_led, _ in units if is_led]
    lcd_snaps = [app_obj.dispatch(LcdSnapshot(key=k)) for k in lcd_keys]
    led_snaps = [app_obj.dispatch(LedSnapshot(key=k)) for k in led_keys]

    if json_output:
        payload = {
            "app": dataclasses.asdict(app_snap),
            "names": names,
            "lcd_devices": [dataclasses.asdict(s) for s in lcd_snaps],
            "led_devices": [dataclasses.asdict(s) for s in led_snaps],
        }
        typer.echo(dumps_json(payload))
        return

    typer.echo("─ App ─────────────────────────────────────────")
    typer.echo(f"  language:         {app_snap.language}")
    typer.echo(f"  temp unit:        {app_snap.temp_unit}")
    typer.echo(f"  active gpu:       {app_snap.active_gpu}")
    typer.echo(f"  refresh interval: {app_snap.refresh_interval_s}s")

    if not lcd_snaps and not led_snaps:
        typer.echo("")
        typer.echo("No devices connected.")
        return

    for i, s in enumerate(lcd_snaps):
        typer.echo("")
        typer.echo(f"─ LCD {i} [{lcd_keys[i]}] ─────────────────────────")
        typer.echo(f"  device:           {names[lcd_keys[i]]}")
        typer.echo(f"  orientation:      {s.orientation}")
        typer.echo(f"  brightness:       {s.brightness}%")
        typer.echo(f"  current theme:    {s.current_theme}")
        typer.echo(f"  overlay enabled:  {s.overlay_enabled}")
        typer.echo(f"  fit mode:         {s.fit_mode}")
        typer.echo(f"  game mode:        {describe_game_mode(s.game_enabled, s.game_threshold)}")
        typer.echo(f"  showing:          {describe_source(s.display_source, s.background_mode, s.media_player_uri, s.module_title)}")

    for i, s in enumerate(led_snaps):
        typer.echo("")
        typer.echo(f"─ LED {i} [{led_keys[i]}] ─────────────────────────")
        typer.echo(f"  device:      {names[led_keys[i]]}")
        typer.echo(f"  mode:        {s.mode}")
        typer.echo(
            f"  color:       #{s.color[0]:02x}{s.color[1]:02x}{s.color[2]:02x}",
        )
        typer.echo(f"  brightness:  {s.brightness}%")
        typer.echo(f"  global on:   {s.global_on}")
        typer.echo(f"  zones:       {s.zone_count}")
        typer.echo(f"  test mode:   {s.test_mode}")


@app.command("daemon-status")
def daemon_status() -> None:
    """Report whether the background daemon socket is reachable.

    Replaces the previous top-level ``status`` command, which conflated
    daemon reachability with app state.  Use :command:`trcc status` for
    the unified app + device snapshot.
    """
    log.info("cli daemon-status")
    result = get_app().dispatch(DaemonStatus())
    typer.echo(f"{result.message} ({result.socket_path}).")
    if not result.running:
        raise typer.Exit(code=1)


@app.command("shell")
def shell() -> None:
    """Open an interactive prompt sharing one App across commands.

    Each line is parsed as if it were a fresh ``trcc`` invocation,
    but the App is built once and reused — no per-command handshake.
    In daemon mode the App is an AppProxy that round-trips each line
    to the running daemon.  Ctrl-D or ``exit`` quits.
    """
    log.info("cli shell")
    try:
        from .shell import run_shell
    except ImportError as e:
        # prompt_toolkit is a declared dependency but can be absent when
        # running from a source checkout that wasn't `pip install`'d.
        # Fail with a clear one-liner, not a CRITICAL startup traceback.
        log.warning("shell: interactive REPL unavailable — %s", e)
        typer.secho(
            "The interactive shell needs the 'prompt_toolkit' package "
            "(it ships with trcc-linux).\n"
            "Install it with:  pip install prompt_toolkit",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=1) from e
    raise typer.Exit(code=run_shell(app))


# =========================================================================
# Top-level aliases for the most-used legacy diagnostic commands.  Users
# don't have to remember which sub-typer holds them — `trcc report`,
# `trcc detect`, `trcc doctor`, `trcc sensors` all still work.
# =========================================================================


@app.command("dispatch", rich_help_panel="Diagnostics")
def _dispatch(
    command: str = typer.Argument("", help="The Command's name, e.g. RamLighting"),
    fields: list[str] = typer.Argument(
        None, help="field=value -- a value is JSON when it parses (5, true, "
                   "[1, 2]), text otherwise"),
    as_json: bool = typer.Option(False, "--json", help="The whole Result, as JSON."),
    listing: bool = typer.Option(False, "--list", help="List every Command."),
) -> None:
    """Run any Command by name -- TRCC's or any module's -- as the App's
    socket does.  ``--list`` shows them all, with their fields."""
    import json

    from ...ipc import encode_result
    from .. import _dispatch_door as door

    log.info("cli dispatch: %s %s list=%s", command, fields, listing)
    if listing or not command:
        for cls in door.known().values():
            entry = door.describe(cls)
            args = " ".join(f"{k}=<{v}>" for k, v in entry["fields"].items())
            typer.echo(f"{entry['command']} {args}".rstrip())
        return
    kwargs: dict[str, object] = {}
    for item in fields or []:
        name, sep, raw = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"{item!r} is not field=value")
        kwargs[name] = door.parse_value(raw)
    try:
        cmd = door.build(command, kwargs)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    result = get_app().dispatch(cmd)
    if as_json:
        typer.echo(json.dumps(encode_result(result), indent=2, default=str))
    else:
        typer.echo(getattr(result, "message", "") or type(result).__name__)
        for key, value in encode_result(result).items():
            if key not in ("type", "ok", "message") and value not in (None, "", [], {}):
                typer.echo(f"  {key}: {getattr(value, 'value', value)}")
    if not getattr(result, "ok", True):
        raise typer.Exit(code=1)


@app.command("report", rich_help_panel="Diagnostics")
def _alias_report(
    output: Path | None = typer.Option(
        None, "--output", "-o",
        help="Where to write the report (default trcc-report.txt in your home "
             "folder) -- attach that file to a GitHub issue.  '-' prints it instead.",
    ),
    log_lines: int = typer.Option(
        1000, "--log-lines",
        help="How many trailing log lines to include.",
    ),
) -> None:
    """Alias for `trcc system debug-report` — the report file for an issue."""
    log.info("cli report: output=%s log_lines=%s", output, log_lines)
    from .system import debug_report
    debug_report(output=output, log_lines=log_lines)


@app.command("detect", rich_help_panel="Diagnostics")
def _alias_detect() -> None:
    """Alias for `trcc device list` — list attached devices."""
    log.info("cli detect")
    from .device import list_devices
    list_devices()


@app.command("doctor", rich_help_panel="Diagnostics")
def _alias_doctor() -> None:
    """Alias for `trcc system doctor` — health checks."""
    log.info("cli doctor")
    from .system import doctor
    doctor()


@app.command("sensors", rich_help_panel="Diagnostics")
def _alias_sensors() -> None:
    """Alias for `trcc system sensors` — print sensor readings."""
    log.info("cli sensors")
    from .system import sensors
    sensors()


@app.command("version", rich_help_panel="Diagnostics")
def _version() -> None:
    """Print the installed TRCC version."""
    log.info("cli version")
    from ...__version__ import __version__
    typer.echo(f"trcc {__version__}")


@app.command("thanks")
def _thanks() -> None:
    """Thank the open-source work TRCC is built on."""
    log.info("cli thanks")
    from ...core.credits import GROUPS, INSPIRATIONS, WE_LOVE, WHAT_TRCC_DOES
    typer.echo()
    typer.secho("  Inspired by", fg="yellow", bold=True)
    for person in INSPIRATIONS:
        typer.echo("    " + typer.style(person.name, bold=True) + f" -- {person.did}")
    typer.echo()
    typer.echo(f"  {WHAT_TRCC_DOES}")
    typer.echo()
    typer.secho(f"  {WE_LOVE}", bold=True)
    for title, credits in GROUPS:
        typer.echo()
        typer.secho(f"  {title}", fg="yellow", bold=True)
        for credit in credits:
            who = ", ".join(part for part in (credit.author, credit.licence) if part)
            typer.echo("    " + typer.style(credit.name, fg="cyan", bold=True)
                       + (typer.style(f"  {who}", dim=True) if who else ""))
            if credit.used_for:
                typer.echo(f"        {credit.used_for}")
            if credit.licence_url:
                typer.secho(f"        {credit.licence_url}", dim=True)
    typer.echo()


def _version_callback(value: bool) -> None:
    """Eager ``--version`` handler — prints and exits before any subcommand.

    RESTORED, not new: legacy had this exact callback
    (``legacy/ui/cli/__init__.py:128``) and the cutover dropped it, so 9.9.3
    answered ``--version`` with "No such option" and had no ``version``
    subcommand either — the only way to learn the installed version was to
    read it out of ``trcc report`` / ``trcc doctor``.  Same output format as
    legacy so returning users and scripts see what they expect.

    That is a triage problem as much as a UX one: a reporter who cannot state
    their version cheaply guesses, and "I'm on latest" has repeatedly turned
    out to be several releases stale.  (#247)
    """
    log.debug("_version_callback: value=%s", value)
    if not value:
        return
    from ...__version__ import __version__
    typer.echo(f"trcc {__version__}")
    raise typer.Exit


@app.callback()
def _root(
    ctx: typer.Context,
    verbose: int = typer.Option(
        0, "--verbose", "-v", count=True,
        help="Terminal log verbosity: -v INFO (major milestones), "
             "-vv DEBUG (granular state and variable values), "
             "-vvv TRACE (deep internals: raw payloads and per-frame detail). "
             "Without it the terminal stays quiet — warnings and errors only. "
             "The log file always keeps DEBUG regardless, so `trcc report` "
             "carries the evidence even when nobody passed a flag.",
    ),
    version: bool = typer.Option(
        False, "--version", "-V",
        callback=_version_callback, is_eager=True,
        help="Print the installed TRCC version and exit.",
    ),
) -> None:
    """Root callback — sets up logging for every subcommand.

    Writes to the rotating file at ``paths.log_file()`` (legacy parity:
    ``~/.trcc/trcc.log``) and mirrors a level to stderr that rises with
    each ``-v``:

    | flag   | terminal (stderr) | file       | per-frame |
    |--------|-------------------|------------|-----------|
    | (none) | WARNING+          | **DEBUG+** | no        |
    | ``-v`` | INFO+             | DEBUG+     | **yes**   |
    | ``-vv``| DEBUG+            | DEBUG+     | yes       |

    So per-action INFO lines (theme load, overlay edit, …) land in the file by
    default but only reach the terminal with ``-v`` — and the file still keeps
    DEBUG at every verbosity, because ``trcc report`` pastes that file and a
    reporter should not have to have known to pass a flag.

    The one thing ``-v`` adds to the FILE is the per-frame render path (see
    ``core.logs``): 92%% of all records, ~90%% of the CPU cost, and nothing a
    report is normally read for.  Everything that fires once — device
    detection, transport selection, distro probing, skipped downloads — is
    written either way.
    """
    log.debug("_root: verbose=%s version=%s", verbose, version)
    # One exit hook for every subcommand: the only face that stops sending
    # after one frame is this one, so it is the one that must say so (#228).
    ctx.call_on_close(warn_blanking_panels)
    from ...adapters.infra.logging import ensure_configured
    from ...core.logs import levels_for

    # ``force``: the root callback OWNS verbosity, so it always configures.
    # Every other entry point calls ``ensure_configured()`` bare and the guard
    # keeps a bare call from downgrading this one.
    # The log lives with the platform the CLI builds its App on: the host's
    # in production, the mock's under ``dev/mock_cli.py``.
    from ._ctx import platform_override
    ensure_configured(verbose, force=True, platform=platform_override())
    levels = levels_for(verbose)
    # Logged AFTER configuration, so it lands in every report: a reader can see
    # which rung produced the file they are holding without asking.
    logging.getLogger(__name__).info(
        "verbosity: -v x%d -> terminal=%s file=%s per_frame=%s",
        verbose, logging.getLevelName(levels.terminal),
        logging.getLevelName(levels.file), levels.per_frame,
    )


#: The groups a module's commands may join, by name -- ``""`` is the top level.
_GROUPS: dict[str, typer.Typer] = {
    "": app, "device": device.app, "display": display.app, "led": led.app,
    "system": system.app, "config": config.app, "theme": theme.app,
    # ``trcc system modules``: where a module about modules adds its own.
    "system modules": module.app,
}
#: The modules whose commands are in already.
_ADDED: set[str] = set()


def add_module_commands(keys: list[str] | None = None) -> list[str]:
    """The commands of each module in *keys* -- by default those that ship
    with TRCC -- into the group each names (``ui/cli/``'s ``GROUP`` and
    ``COMMANDS``), on or off: an off module's command still runs, and the App
    says it is off.  Each module once; a name already taken in its group is
    refused and logged.  The modules added now, by key."""
    from .._module_faces import contribution, installed

    added: list[str] = []
    for key in installed() if keys is None else keys:
        if key in _ADDED:
            continue
        commands = contribution(key, "cli", "COMMANDS")
        if commands is None:
            continue
        name = contribution(key, "cli", "GROUP")
        group = _GROUPS.get(name) if isinstance(name, str) else None
        if group is None:
            log.error("module %s: no trcc group %r for its commands", key, name)
            continue
        taken = {c.name for c in group.registered_commands}
        for command in commands.registered_commands:
            if command.name in taken:
                log.error("module %s: trcc command %r is taken -- not added",
                          key, command.name)
                continue
            group.registered_commands.append(command)
        _ADDED.add(key)
        added.append(key)
    log.info("add_module_commands: %s", added)
    return added


def add_app_module_commands() -> list[str]:
    """The commands of every module the App runs, on or off -- asked of the
    App, with the user's modules folder searched so they import.  The
    modules added now, by key."""
    from .._module_faces import listed, search_user_folder
    from . import _ctx

    search_user_folder(_ctx._platform_override)
    added = add_module_commands(listed(get_app()))
    log.info("add_app_module_commands: %s", added)
    return added


add_module_commands()


def main() -> None:
    """Entry point for console_scripts and python -m trcc.ui.cli."""
    log.debug("main")
    # Again, now every import has finished: one done while a module's own
    # ``ui/cli`` was half-loaded skipped it (that module is not marked added).
    add_module_commands()
    app()


if __name__ == "__main__":
    main()
