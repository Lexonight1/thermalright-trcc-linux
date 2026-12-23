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

from .core import WeatherChanged

log = logging.getLogger(__name__)

FIND = ("https://geocoding-api.open-meteo.com/v1/search"
        "?name={place}&countryCode={country}&count=1")
NOW = ("https://api.open-meteo.com/v1/forecast"
       "?latitude={latitude}&longitude={longitude}&current=temperature_2m")
EVERY_S = 15 * 60


class WeatherModule(BaseModule, key="weather"):
    """Publishes the reading ``weather:outside`` every 15 minutes."""

    title, summary = "Weather", "The temperature outside, for any theme."

    def __init__(self) -> None:
        log.debug("weather: made")
        self._celsius: float | None = None
        self._refreshing = threading.Lock()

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
            self._refresh(stopped)
            stopped.wait(EVERY_S)

    def _refresh(self, stopped: threading.Event | None = None) -> None:
        """Fetch and publish, one at a time -- so a slow answer for the old
        place never lands after the new place's."""
        log.debug("weather: refreshing")
        with self._refreshing:
            value = self.temperature()
            if stopped is None or not stopped.is_set():
                self._publish(value)

    def _publish(self, celsius: float | None) -> None:
        """The panel's reading, and word to every window."""
        log.debug("weather: publishing %s °C", celsius)
        self._celsius = celsius
        self.host.metrics.publish("outside", self._in_unit(celsius),
                                  unit=f"°{self.unit()}")
        self.host.publish(WeatherChanged())

    def temperature(self) -> float | None:
        """The temperature now, in °C; None when there is none to show."""
        place = self.host.settings.app()
        if "name" not in place:
            log.warning("weather: no place yet -- set one with 'trcc weather'")
            return None
        try:
            value = float(self._fetch(NOW.format(**place))["current"]["temperature_2m"])
        except (HttpFetchError, ValueError, KeyError, TypeError) as e:
            log.warning("weather: no temperature: %s", e)
            return None
        log.info("weather: %.1f °C outside", value)
        return value

    def set_place(self, zip_code: str, country: str) -> str:
        """Find the place, keep it, and show its temperature at once.  Where
        the user lives stays out of the log: a report is posted in public."""
        log.info("weather: set_place in %r", country)
        place = self._find(zip_code, country)
        self.host.settings.save_app({**self.host.settings.app(), **place})
        self._refresh()
        return self.now()

    def set_unit(self, unit: str) -> str:
        """Show °C or °F from now on -- here only: TRCC's own unit, which the
        CPU and GPU follow, stays as it is."""
        log.info("weather: set_unit %r", unit)
        if unit not in ("C", "F"):
            raise ModuleUnavailable("Choose C or F")
        self.host.settings.save_app({**self.host.settings.app(), "unit": unit})
        self._publish(self._celsius)
        return self.now()

    def unit(self) -> str:
        """The user's choice; until there is one, what the place uses."""
        saved = self.host.settings.app()
        unit = saved.get("unit") or ("F" if saved.get("country") == "US" else "C")
        log.debug("weather: unit %s", unit)
        return unit

    def now(self) -> str:
        """The place and its temperature, in words."""
        name, value = self.host.settings.app().get("name"), self._in_unit(self._celsius)
        log.debug("weather: now %s, a place set: %s", value, bool(name))
        if not name:
            return ""
        if value is None:
            return f"{name}: no temperature right now"
        return f"{name}: {value:.1f} °{self.unit()}"

    def _in_unit(self, celsius: float | None) -> float | None:
        log.debug("weather: %s °C in the user's unit", celsius)
        if celsius is None or self.unit() == "C":
            return celsius
        return celsius_to_fahrenheit(celsius)

    def _find(self, zip_code: str, country: str) -> dict[str, Any]:
        """Where *zip_code* is.  It becomes part of a web address, so only
        plain letters, digits, spaces and hyphens may pass."""
        log.info("weather: finding a place in %r", country)
        plain = zip_code.replace(" ", "").replace("-", "")
        if not all(part.isascii() and part.isalnum() for part in (plain, country)):
            log.warning("weather: refused -- not plain letters and digits")
            raise ModuleUnavailable("Use plain letters and digits, like 90210")
        url = FIND.format(place=zip_code.replace(" ", "%20"), country=country.upper())
        try:
            found = self._fetch(url).get("results")
        except (HttpFetchError, ValueError) as e:
            log.warning("weather: could not look up the place: %s", e)
            raise ModuleUnavailable("Could not reach Open-Meteo -- try again later") from e
        if not found:
            log.warning("weather: no place found in %r", country.upper())
            raise ModuleUnavailable(f"No place found for {zip_code} in {country.upper()} "
                                    "-- try the town's name instead")
        return {"country": country.upper(),
                **{name: found[0][name] for name in ("name", "latitude", "longitude")}}

    def _fetch(self, url: str) -> dict[str, Any]:
        log.debug("weather: asking Open-Meteo")
        return json.loads(self.host.network.fetch(url))
