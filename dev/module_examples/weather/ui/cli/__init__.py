"""``trcc weather 90210`` -- what Weather adds to the CLI."""
from __future__ import annotations

import logging

import typer

from trcc.ui.cli._ctx import get_app

from ...core import SetWeatherPlace

log = logging.getLogger(__name__)

GROUP = ""
COMMANDS = typer.Typer()


@COMMANDS.command("weather")
def weather(
    zip_code: str = typer.Argument(help="Your ZIP or postal code, or your town."),
    country: str = typer.Option("US", help="Its country, as two letters."),
) -> None:
    """Show the temperature outside, where you are."""
    log.info("cli weather: %r %r", zip_code, country)
    result = get_app().dispatch(SetWeatherPlace(zip_code=zip_code, country=country))
    typer.echo(result.message)
    if not result.ok:
        raise typer.Exit(code=1)
