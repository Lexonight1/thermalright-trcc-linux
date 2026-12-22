"""Weather's one Command: where you are."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from trcc.core.commands._base import ModuleCommand
from trcc.core.errors import ModuleUnavailable
from trcc.core.results import Result

if TYPE_CHECKING:
    from ..app import WeatherModule

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SetWeatherPlace(ModuleCommand[Result, "WeatherModule"]):
    """Show the temperature at *zip_code* in *country* (two letters)."""
    MODULE: ClassVar[str] = "weather"
    zip_code: str
    country: str = "US"

    def run(self, module: WeatherModule) -> Result:
        log.info("SetWeatherPlace.run: %r %r", self.zip_code, self.country)
        try:
            return Result(ok=True, message=module.set_place(self.zip_code, self.country))
        except ModuleUnavailable as e:
            log.warning("SetWeatherPlace.run: %s", e)
            return Result(ok=False, message=str(e))
