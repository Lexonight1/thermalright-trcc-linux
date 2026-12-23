"""Weather's Commands and its event -- what every window and the CLI use."""
from __future__ import annotations

import logging
from abc import abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from trcc.core.commands._base import ModuleCommand, ModuleQuery
from trcc.core.errors import ModuleUnavailable
from trcc.core.events import Event
from trcc.core.results import Result

if TYPE_CHECKING:
    from ..app import WeatherModule

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WeatherChanged(Event):
    """A new temperature or place -- every window asks ``WeatherNow`` again."""


@dataclass(frozen=True, slots=True)
class WeatherResult(Result):
    """``message`` is the place and its temperature, or why there is none."""
    unit: str = "C"


class _WeatherCommand(ModuleCommand[WeatherResult, "WeatherModule"]):
    """Asks the module to change something; its refusal is the answer."""
    MODULE: ClassVar[str] = "weather"
    PRIVATE_ANSWER: ClassVar[bool] = True       # it names the user's town

    def run(self, module: WeatherModule) -> WeatherResult:
        log.info("%s", type(self).__name__)
        try:
            return WeatherResult(ok=True, message=self.change(module), unit=module.unit())
        except ModuleUnavailable as e:
            log.warning("%s refused", type(self).__name__)    # the reason can name the place
            return WeatherResult(ok=False, message=str(e), unit=module.unit())

    @abstractmethod
    def change(self, module: WeatherModule) -> str:
        """Do it, and say what the weather is now."""


@dataclass(frozen=True, slots=True)
class SetWeatherPlace(_WeatherCommand):
    """Show the temperature at *zip_code* in *country* (two letters)."""
    TAKES_S: ClassVar[float | None] = 65.0      # three fetches in a row, 20 s each at most
    zip_code: str = field(repr=False)           # where the user lives: never logged
    country: str = "US"

    def change(self, module: WeatherModule) -> str:
        log.debug("SetWeatherPlace.change")
        return module.set_place(self.zip_code, self.country)


@dataclass(frozen=True, slots=True)
class SetWeatherUnit(_WeatherCommand):
    """Show it in *unit*: "C" or "F"."""
    unit: str

    def change(self, module: WeatherModule) -> str:
        log.debug("SetWeatherUnit.change")
        return module.set_unit(self.unit)


@dataclass(frozen=True, slots=True)
class WeatherNow(ModuleQuery[WeatherResult, "WeatherModule"]):
    """The place and its temperature, in words -- "" before there is a place."""
    MODULE: ClassVar[str] = "weather"
    PRIVATE_ANSWER: ClassVar[bool] = True

    def run(self, module: WeatherModule) -> WeatherResult:
        log.debug("WeatherNow.run")
        return WeatherResult(ok=True, message=module.now(), unit=module.unit())
