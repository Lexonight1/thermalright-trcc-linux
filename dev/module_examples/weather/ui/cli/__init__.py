"""``trcc weather 90210`` -- what Weather adds to the CLI."""
from __future__ import annotations

import logging

import typer

from trcc.ui.cli._ctx import get_app

from ...core import SetWeatherPlace, SetWeatherUnit, WeatherNow

log = logging.getLogger(__name__)

GROUP = ""
COMMANDS = typer.Typer()


@COMMANDS.command("weather")
def weather(
    zip_code: str = typer.Argument("", help="Your ZIP or postal code, or your town."),
    country: str = typer.Option("US", help="Its country, as two letters."),
    unit: str = typer.Option("", help="C or F, for the weather only."),
) -> None:
    """Show the temperature outside; with a ZIP code, change where."""
    log.info("cli weather: %s, country %r, unit %r",
             "a place given" if zip_code else "no place given", country, unit)
    app = get_app()
    result = app.dispatch(SetWeatherUnit(unit=unit.upper()) if unit else WeatherNow())
    if result.ok and zip_code:
        result = app.dispatch(SetWeatherPlace(zip_code=zip_code, country=country))
    typer.echo(result.message or "No place yet -- try: trcc weather 90210")
    if not result.ok:
        raise typer.Exit(code=1)
