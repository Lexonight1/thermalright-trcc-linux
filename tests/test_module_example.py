"""The guide's worked example, ``dev/module_examples/weather``, driven as its
reader drives it: from the workspace, in developer mode, through the CLI --
with canned answers in place of Open-Meteo.  And the guide's code IS the
example's, so the two cannot drift.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from trcc import modules as module_folders
from trcc.adapters.modules import read_manifest
from trcc.app import App
from trcc.core.commands import (
    AddOverlayElement,
    ReadSensors,
    SetDeveloperMode,
    SetModuleEnabled,
    SetTempUnit,
)
from trcc.core.errors import HttpFetchError
from trcc.core.ports import HttpFetcher

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev" / "tools"))
import i18n_gaps
import layers
import logging_coverage
import review_module

_REPO = Path(__file__).resolve().parents[1]
_EXAMPLE = _REPO / "dev" / "module_examples" / "weather"
_SENSOR = "weather:outside"


class _OpenMeteo(HttpFetcher):
    """Open-Meteo's answers, in the shape it gives them (read 2026-12-22)."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        #: Addresses starting with this get no answer.
        self.down = "offline"

    def fetch(self, url: str, **_: Any) -> bytes:
        if "open-meteo" not in url or url.startswith(self.down):
            raise HttpFetchError(f"GET {url}: down")
        self.asked.append(url)
        if "geocoding-api" not in url:
            return b'{"current": {"temperature_2m": 7.5}}'
        if "name=90210&countryCode=US" not in url:
            return b'{"generationtime_ms": 0.5}'
        return json.dumps({"results": [{"name": "Beverly Hills", "latitude": 34.07362,
                                        "longitude": -118.40036}]}).encode()


@pytest.fixture
def web(fake_platform: Any) -> _OpenMeteo:
    fake_platform.http = _OpenMeteo()
    return fake_platform.http


@pytest.fixture
def app(web: _OpenMeteo, fake_platform: Any, module_root: Callable[[Path], Path],
        monkeypatch: pytest.MonkeyPatch, cli_app: App) -> App:
    """The example in the user's workspace, developer mode on, a session
    running -- and its command in the CLI."""
    from trcc.ui.cli import main

    monkeypatch.setattr(module_folders, "_USERS", set(module_folders._USERS))
    workspace = fake_platform.paths().module_workspace_dir()
    shutil.copytree(_EXAMPLE, workspace / "weather",
                    ignore=shutil.ignore_patterns("__pycache__"))
    module_root(workspace)
    cli_app.start_session()
    assert cli_app.dispatch(SetDeveloperMode(on=True)).ok
    main.add_module_commands()
    return cli_app


def _switch(app: App, on: bool) -> None:
    result = app.dispatch(SetModuleEnabled(key="weather", enabled=on))
    assert result.ok, result.message


def _outside(app: App) -> float | None:
    return next((r.value for r in app.dispatch(ReadSensors()).readings
                 if r.sensor_id == _SENSOR), None)


def _weather(cli_runner: Any, *args: str) -> tuple[int, str]:
    from trcc.ui.cli import main

    result = cli_runner.invoke(main.app, ["weather", *args])
    return result.exit_code, result.output.strip().splitlines()[-1]


def test_a_zip_code_becomes_a_reading_a_panel_can_show(
        app: App, web: _OpenMeteo, cli_runner: Any) -> None:
    """The whole walkthrough.  MUTATION CHECK: drop the ``publish`` in
    ``set_place``."""
    _switch(app, True)
    assert _outside(app) is None                       # no place yet
    assert _weather(cli_runner, "90210") == (0, "Beverly Hills: 45.5 °F")
    assert _outside(app) == 45.5
    assert web.asked == [
        "https://geocoding-api.open-meteo.com/v1/search?name=90210&countryCode=US&count=1",
        "https://api.open-meteo.com/v1/forecast?latitude=34.07362&longitude=-118.40036"
        "&current=temperature_2m"]
    assert app.dispatch(AddOverlayElement(key="0402:3922", type="metric", metric=_SENSOR,
                                          format="{value:.0f}°")).ok


def test_the_weather_has_its_own_unit(app: App, web: _OpenMeteo, cli_runner: Any) -> None:
    """°F for a US place until the user chooses; the choice outlives a new
    place, and TRCC's own unit never moves it -- nor it TRCC's.  MUTATION
    CHECK: declare the reading "°C", or drop ``**...app()`` in ``set_place``."""
    _switch(app, True)
    assert _weather(cli_runner) == (0, "No place yet -- try: trcc weather 90210")
    assert _weather(cli_runner, "90210") == (0, "Beverly Hills: 45.5 °F")
    assert app.dispatch(SetTempUnit(unit="F")).ok
    assert _outside(app) == 45.5                       # not converted twice
    assert app.dispatch(SetTempUnit(unit="C")).ok
    assert _weather(cli_runner, "--unit", "c") == (0, "Beverly Hills: 7.5 °C")
    assert _weather(cli_runner, "90210") == (0, "Beverly Hills: 7.5 °C")
    assert (_outside(app), app.settings.app.temp_unit) == (7.5, "C")
    assert _weather(cli_runner, "--unit", "k") == (1, "Choose C or F")


def test_its_page_sets_the_place_and_follows_the_other_windows(
        app: App, cli_runner: Any, qtbot: Any) -> None:
    """The page's button works, and a place or unit set elsewhere shows too.
    MUTATION CHECK: drop ``host.publish(WeatherChanged())``."""
    from trcc.ui._module_faces import module_page
    from trcc.ui.gui.base import gui_module_look

    _switch(app, True)
    make: Any = module_page("weather")
    page = make(app=app, look=gui_module_look())
    qtbot.addWidget(page)
    for event in page.EVENTS:                          # as each window does
        app.events.subscribe(event, page.on_settings_changed)
    page.zip_code.setText("00000")
    page.button.click()
    assert not page.button.isEnabled()
    qtbot.waitUntil(page.button.isEnabled)
    assert page.now.text() == ("No place found for 00000 in US "
                               "-- try the town's name instead")
    assert _weather(cli_runner, "90210")[0] == 0
    qtbot.waitUntil(lambda: page.now.text() == "Beverly Hills: 45.5 °F")
    page.units["C"].click()
    qtbot.waitUntil(lambda: page.now.text() == "Beverly Hills: 7.5 °C")
    assert [u for u, b in page.units.items() if b.isChecked()] == ["C"]
    assert _weather(cli_runner, "--unit", "F")[0] == 0
    qtbot.waitUntil(page.units["F"].isChecked)
    page.set_language("de")
    assert page.button.text() == "Wetter anzeigen"


def test_the_place_is_kept_and_read_again_when_switched_on(
        app: App, web: _OpenMeteo, cli_runner: Any) -> None:
    """Off: the reading and the thread are gone.  On again: the thread reads
    the saved place.  MUTATION CHECK: drop ``self._stopped.set()``, or
    ``save_app``."""
    _switch(app, True)
    _weather(cli_runner, "90210")
    _switch(app, False)
    _until(lambda: "weather" not in {t.name for t in threading.enumerate()})
    assert _outside(app) is None
    _switch(app, True)
    _until(lambda: _outside(app) == 45.5)


def _until(true: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not true():
        assert time.monotonic() < deadline, "not within 5 s"
        time.sleep(0.01)


@pytest.mark.parametrize(("args", "said"), [
    (("00000",), "No place found for 00000 in US -- try the town's name instead"),
    (("90210", "--country", "de"),
     "No place found for 90210 in DE -- try the town's name instead"),
    (("90210&count=9",), "Use plain letters and digits, like 90210"),
    ((" ",), "Use plain letters and digits, like 90210"),
])
def test_a_place_it_cannot_find_is_said_and_nothing_is_kept(
        app: App, cli_runner: Any, args: tuple[str, ...], said: str) -> None:
    _switch(app, True)
    assert _weather(cli_runner, *args) == (1, said)
    assert app.settings.module_settings("weather") == {}


def test_with_open_meteo_down_it_says_so_and_shows_no_old_value(
        app: App, web: _OpenMeteo) -> None:
    """MUTATION CHECK: publish only when there is a value, and 45.5 stays."""
    _switch(app, True)
    core: Any = module_folders.part("weather", "core")
    place = core.SetWeatherPlace(zip_code="90210")
    assert app.dispatch(place).ok
    assert _outside(app) == 45.5
    web.down = "https://api."                          # the weather, not the search
    kept = app.dispatch(place)
    assert (kept.ok, kept.message) == (
        True, "Beverly Hills: no temperature right now")
    assert _outside(app) is None
    web.down = "https://"
    lost = app.dispatch(place)
    assert (lost.ok, lost.message) == (
        False, "Could not reach Open-Meteo -- try again later")


def test_the_example_passes_the_reviews_own_checks() -> None:
    """What a listing would refuse, the example must not teach."""
    manifest = read_manifest(_EXAMPLE / "module.json")
    assert (manifest.key, manifest.default_on) == ("weather", False)
    assert review_module.code(_EXAMPLE).findings == []
    assert logging_coverage.silent_functions(_EXAMPLE) == []
    assert layers.module_boundary_breaches(_EXAMPLE.parent) == []
    table = i18n_gaps.tables(_EXAMPLE.parent)["weather"]
    assert not any(i18n_gaps.gaps(table, i18n_gaps.main_table()).values())


def _guide_blocks() -> list[str]:
    """The python and json blocks of the guide's "Your first module"."""
    guide = (_REPO / "doc" / "GUIDE_MODULES.md").read_text(encoding="utf-8")
    section = guide.split("### Your first module\n", 1)[1].split("\n### ", 1)[0]
    return re.findall(r"^```(?:python|json)\n(.+?)^```$", section, re.M | re.S)


def test_the_guides_code_is_the_examples() -> None:
    """Every block is found, as it stands, in the example.  MUTATION CHECK:
    change a line of either."""
    files = [p.read_text(encoding="utf-8") for p in sorted(_EXAMPLE.rglob("*"))
             if p.suffix in (".py", ".json")]
    blocks = _guide_blocks()
    assert blocks
    assert [b for b in blocks if not any(b in text for text in files)] == []


@pytest.mark.parametrize("name", ["app.py", "core/__init__.py", "ui/cli/__init__.py"])
def test_the_guide_shows_the_whole_of_each_file_it_has_you_write(name: str) -> None:
    """Its blocks, in the order shown, ARE the file -- so typing them in gives
    a module that runs.  MUTATION CHECK: drop one of app.py's four blocks."""
    text = (_EXAMPLE / name).read_text(encoding="utf-8")
    shown = "".join(b for b in _guide_blocks() if b in text)
    assert shown.replace("\n", "") == text.replace("\n", "")
