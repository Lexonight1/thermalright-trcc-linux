"""Weather's root: finds a ZIP code, and publishes the temperature there."""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

from trcc.adapters.modules import BaseModule
from trcc.core.errors import HttpFetchError, ModuleUnavailable
from trcc.core.models import celsius_to_fahrenheit
from trcc.core.ports import ModuleHost

log = logging.getLogger(__name__)

FIND = ("https://geocoding-api.open-meteo.com/v1/search"
        "?name={place}&countryCode={country}&count=1")
NOW = ("https://api.open-meteo.com/v1/forecast"
       "?latitude={latitude}&longitude={longitude}&current=temperature_2m")
EVERY_S = 15 * 60


class WeatherModule(BaseModule, key="weather"):
    """Publishes the reading ``weather:outside:temp`` every 15 minutes."""

    title, summary = "Weather", "The temperature outside, for any theme."

    def _enable(self, host: ModuleHost) -> None:
        """Nothing to register: the reading is declared in module.json."""
        log.info("weather: enable")

    def _disable(self, host: ModuleHost) -> None:
        """Nothing to take back: the host removes the reading."""
        log.info("weather: disable")

    def start(self, host: ModuleHost) -> None:
        """A fetch can take seconds, so it gets a thread of its own."""
        log.info("weather: start")
        self._stopped = threading.Event()
        threading.Thread(target=self._run, args=(self._stopped,),
                         name="weather", daemon=True).start()

    def stop(self, host: ModuleHost) -> None:
        """Wakes the thread, which ends."""
        log.info("weather: stop")
        self._stopped.set()

    def _run(self, stopped: threading.Event) -> None:
        log.info("weather: reading every %d s", EVERY_S)
        while not stopped.is_set():
            value = self.temperature()
            if not stopped.is_set():
                self.host.metrics.publish("outside", value)
            stopped.wait(EVERY_S)

    def temperature(self) -> float | None:
        """The temperature now, in °C; None when there is none to show."""
        place = self.host.settings.app()
        if not place:
            log.warning("weather: no place yet -- set one with 'trcc weather'")
            return None
        try:
            value = float(self._fetch(NOW.format(**place))["current"]["temperature_2m"])
        except (HttpFetchError, ValueError, KeyError, TypeError) as e:
            log.warning("weather: no temperature for %s: %s", place.get("name"), e)
            return None
        log.info("weather: %.1f °C in %s", value, place["name"])
        return value

    def set_place(self, zip_code: str, country: str) -> str:
        """Find the place, keep it, and show its temperature at once."""
        log.info("weather: set_place %r %r", zip_code, country)
        place = self._find(zip_code, country)
        self.host.settings.save_app(place)
        value = self.temperature()
        self.host.metrics.publish("outside", value)
        if value is None:
            return f"{place['name']} saved -- its temperature is not in yet"
        if self.host.settings.preferences().temp_unit == "F":
            return f"{place['name']}: {celsius_to_fahrenheit(value):.1f} °F"
        return f"{place['name']}: {value:.1f} °C"

    def _find(self, zip_code: str, country: str) -> dict[str, Any]:
        """Where *zip_code* is.  It becomes part of a web address, so only
        plain letters, digits, spaces and hyphens may pass."""
        log.info("weather: finding %r in %r", zip_code, country)
        plain = zip_code.replace(" ", "").replace("-", "")
        if not all(part.isascii() and part.isalnum() for part in (plain, country)):
            raise ModuleUnavailable("Use plain letters and digits, like 90210")
        url = FIND.format(place=zip_code.replace(" ", "%20"), country=country.upper())
        try:
            found = self._fetch(url).get("results")
        except (HttpFetchError, ValueError) as e:
            log.warning("weather: could not look up %r: %s", zip_code, e)
            raise ModuleUnavailable("Could not reach Open-Meteo -- try again later") from e
        if not found:
            raise ModuleUnavailable(f"No place found for {zip_code} in {country.upper()} "
                                    "-- try the town's name instead")
        return {name: found[0][name] for name in ("name", "latitude", "longitude")}

    def _fetch(self, url: str) -> dict[str, Any]:
        log.debug("weather: fetching %s", url)
        return json.loads(self.host.network.fetch(url))
