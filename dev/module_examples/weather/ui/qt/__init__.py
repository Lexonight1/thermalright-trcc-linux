"""Weather's page -- one page, which every TRCC window shows."""
from __future__ import annotations

import logging
from functools import partial
from pathlib import Path

from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from trcc.core.i18n import tr
from trcc.core.ports import CommandBus
from trcc.ui.module_page import ModuleLook, ModulePage
from trcc.ui.qt_background import dispatch_in_background
from trcc.ui.qt_words import retranslate, say

from ...core import (
    SetWeatherPlace,
    SetWeatherUnit,
    WeatherChanged,
    WeatherNow,
    WeatherResult,
)

log = logging.getLogger(__name__)

_ICON = str(Path(__file__).resolve().parents[2] / "icon.svg")


def _no_answer(message: str) -> WeatherResult:
    """What the page shows when TRCC itself is gone."""
    log.debug("_no_answer: %s", message)
    return WeatherResult(ok=False, message=message)


class WeatherPage(QWidget, ModulePage):
    """The temperature now, and where to read it."""

    TAB_IMAGE = TAB_IMAGE_ACTIVE = _ICON
    TOOLTIP = TITLE = "Weather"
    EVENTS = (WeatherChanged,)

    def __init__(self, parent: QWidget | None = None, *, app: CommandBus,
                 look: ModuleLook) -> None:
        log.info("WeatherPage.__init__")
        super().__init__(parent)
        self._app = app
        self.setStyleSheet(look.controls)            # the window's look, not its own
        self._asking = self._ask_again = False
        self.now = QLabel(self)
        self.problem = QLabel(self)                  # why the last try did not work
        self.problem.setStyleSheet(look.status)
        self.zip_code = QLineEdit(self)
        self.country = QLineEdit("US", self)
        self.button = say(QPushButton(self), "Show the weather")
        self.button.clicked.connect(self._on_show)
        self.zip_code.returnPressed.connect(self.button.click)
        self.units: dict[str, QPushButton] = {}
        units = QHBoxLayout()
        for unit in ("C", "F"):
            button = self.units[unit] = QPushButton(f"°{unit}", self)
            button.setCheckable(True)                # lit: the one in use
            button.clicked.connect(partial(self._on_unit, unit))
            units.addWidget(button)
        layout = QGridLayout(self)
        layout.setContentsMargins(40, 60, 40, 20)
        layout.addWidget(say(QLabel(self), "ZIP code or town"), 0, 0)
        layout.addWidget(self.zip_code, 0, 1)
        layout.addWidget(say(QLabel(self), "Country"), 1, 0)
        layout.addWidget(self.country, 1, 1)
        layout.addWidget(self.button, 2, 1)
        layout.addWidget(say(QLabel(self), "Temperature unit"), 3, 0)
        layout.addLayout(units, 3, 1)
        layout.addWidget(self.now, 4, 0, 1, 3)
        layout.addWidget(self.problem, 5, 0, 1, 3)
        layout.setRowStretch(6, 1)                   # spare room below and beside,
        layout.setColumnStretch(2, 1)                # so the boxes stay small
        self._ask()

    def set_language(self, lang: str) -> None:
        log.info("WeatherPage.set_language: %s", lang)
        retranslate(self, partial(tr, lang=lang, module="weather"))

    def on_settings_changed(self, event: object) -> None:
        """Something changed, here or in another window: ask again."""
        log.debug("WeatherPage.on_settings_changed: %s", type(event).__name__)
        if isinstance(event, self.EVENTS):
            self._ask()

    def _ask(self) -> None:
        """What the weather is now -- one question at a time, so an old
        answer never lands on top of a newer one."""
        log.debug("WeatherPage._ask: already asking=%s", self._asking)
        self._ask_again = self._asking
        if not self._asking:
            self._asking = True
            dispatch_in_background(self._app, WeatherNow(), self._show,
                                   failed=_no_answer)

    def _show(self, result: WeatherResult) -> None:
        log.debug("WeatherPage._show: ok=%s unit=%s", result.ok, result.unit)
        self._asking = False
        if self._ask_again:
            self._ask()
        elif result.ok:
            self.now.setText(result.message)
            for unit, button in self.units.items():
                button.setChecked(unit == result.unit)
        else:
            self.problem.setText(result.message)

    def _on_show(self) -> None:
        """The internet can be slow, so the window never waits for it."""
        log.info("WeatherPage._on_show: country=%r", self.country.text())
        self.button.setEnabled(False)
        self._send(SetWeatherPlace(zip_code=self.zip_code.text().strip(),
                                   country=self.country.text().strip()))

    def _on_unit(self, unit: str, _checked: bool = False) -> None:
        log.info("WeatherPage._on_unit: %s", unit)
        self._send(SetWeatherUnit(unit=unit))

    def _send(self, command: SetWeatherPlace | SetWeatherUnit) -> None:
        log.debug("WeatherPage._send: %s", type(command).__name__)
        dispatch_in_background(self._app, command, self._answered, failed=_no_answer)

    def _answered(self, result: WeatherResult) -> None:
        """A refusal has a line of its own; the weather is asked for."""
        log.info("WeatherPage._answered: ok=%s", result.ok)
        self.button.setEnabled(True)
        self.problem.setText("" if result.ok else result.message)
        self._ask()


PAGE = WeatherPage
