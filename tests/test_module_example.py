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
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QLabel

from trcc import modules as module_folders
from trcc.adapters.infra.logging import PublicFormatter
from trcc.adapters.modules import read_manifest
from trcc.app import App
from trcc.core._safe import shown_address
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
        #: Set: Beverly Hills' temperature is slow, until it is cleared.
        self.slow = threading.Event()
        self.go = threading.Event()

    def fetch(self, url: str, **_: Any) -> bytes:
        if "open-meteo" not in url or url.startswith(self.down):
            raise HttpFetchError(f"GET {shown_address(url)}: down")
        self.asked.append(url)
        if "geocoding-api" not in url:
            if "latitude=40.7" in url:
                return b'{"current": {"temperature_2m": 20.0}}'
            if self.slow.is_set():
                assert self.go.wait(5)
            return b'{"current": {"temperature_2m": 7.5}}'
        if "name=10001&countryCode=US" in url:
            return (b'{"results": [{"name": "New York", "latitude": 40.71427,'
                    b' "longitude": -74.00597}]}')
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
                                          format="{value:.0f}{unit}")).ok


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


def _settle() -> None:
    """Every question the page has asked is answered, and shown."""
    from trcc.ui import qt_background

    QCoreApplication.processEvents()
    while qt_background._the_relay()._waiting:         # an answer not shown yet
        assert qt_background.drain() == []
        QCoreApplication.processEvents()


def test_its_page_sets_the_place_and_follows_the_other_windows(
        app: App, qtbot: Any) -> None:
    """The page's button works, and a place or unit set elsewhere shows too.
    MUTATION CHECK: drop ``host.publish(WeatherChanged())``, or show a
    refusal on ``now`` -- a late answer wiped it (CI 3.14, 2026-12-22)."""
    from trcc.ui._module_faces import module_page
    from trcc.ui.bus_bridge import BusBridge
    from trcc.ui.gui.base import gui_module_look

    _switch(app, True)
    core: Any = module_folders.part("weather", "core")
    make: Any = module_page("weather")
    page = make(app=app, look=gui_module_look())
    qtbot.addWidget(page)
    bridge = BusBridge(app.events)                     # as each window does
    for event in page.EVENTS:
        bridge.forward(event, "settings_changed")
    bridge.settings_changed.connect(page.on_settings_changed)
    page.zip_code.setText("00000")
    page.button.click()
    assert not page.button.isEnabled()
    qtbot.waitUntil(page.button.isEnabled)
    refused = "No place found for 00000 in US -- try the town's name instead"
    page.on_settings_changed(core.WeatherChanged())    # the weather, asked again,
    page.on_settings_changed(core.WeatherChanged())    # never wipes the refusal
    _settle()
    assert refused in [label.text() for label in page.findChildren(QLabel)]
    # Another window: a Command to the App.  Never the CLI here -- in this
    # process it sets logging up again, closing the log under a page's worker.
    assert app.dispatch(core.SetWeatherPlace(zip_code="90210")).ok
    qtbot.waitUntil(lambda: page.now.text() == "Beverly Hills: 45.5 °F")
    page.units["C"].click()
    qtbot.waitUntil(lambda: page.now.text() == "Beverly Hills: 7.5 °C")
    qtbot.waitUntil(lambda: page.problem.text() == "")
    assert [u for u, b in page.units.items() if b.isChecked()] == ["C"]
    assert app.dispatch(core.SetWeatherUnit(unit="F")).ok
    qtbot.waitUntil(page.units["F"].isChecked)
    page.set_language("de")
    assert page.button.text() == "Wetter anzeigen"
    bridge.settings_changed.disconnect(page.on_settings_changed)
    _settle()                                          # no question outlives the App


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


def test_a_slow_answer_for_the_old_place_never_replaces_the_new(
        app: App, web: _OpenMeteo) -> None:
    """MUTATION CHECK: drop the lock in ``_refresh``, and 45.5 -- Beverly
    Hills' -- is what New York shows."""
    _switch(app, True)
    core: Any = module_folders.part("weather", "core")
    assert app.dispatch(core.SetWeatherPlace(zip_code="90210")).ok
    _switch(app, False)
    web.asked.clear()
    web.slow.set()
    _switch(app, True)                                 # its thread asks for 90210
    _until(lambda: len(web.asked) == 1)
    move = threading.Thread(target=app.dispatch,
                            args=(core.SetWeatherPlace(zip_code="10001"),))
    move.start()
    move.join(0.3)                                     # done already, without the lock
    web.go.set()
    move.join(5)
    time.sleep(0.1)                                    # the slow one has landed too
    assert _outside(app) == 68.0
    assert app.dispatch(core.WeatherNow()).message == "New York: 68.0 °F"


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


#: What a run of the walkthrough knows of where its user lives.
_PRIVATE = ("90210", "54321", "Beverly Hills", "34.07362", "118.40036")


def _saying_where(lines: list[str]) -> list[str]:
    return [line for line in lines if any(word in line for word in _PRIVATE)]


def test_where_the_user_lives_stays_out_of_the_log_and_the_report(
        app: App, web: _OpenMeteo, cli_runner: Any, tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    """A report is posted in a public issue: its log lines and its copy of
    the settings never say the ZIP code, the town or where it is -- found,
    shown again, refused, or with Open-Meteo down -- while trcc.json keeps
    them.  MUTATION CHECK: log ``zip_code`` in ``set_place``; drop
    ``private_settings`` from module.json; drop ``PRIVATE_ANSWER``."""
    from trcc.ui.cli import main

    caplog.set_level(5)
    caplog.set_level(5, logger="trcc.frame")
    _switch(app, True)
    assert _weather(cli_runner, "90210") == (0, "Beverly Hills: 45.5 °F")
    assert _weather(cli_runner) == (0, "Beverly Hills: 45.5 °F")
    assert _weather(cli_runner, "54321")[0] == 1
    web.down = "https://api."
    assert _weather(cli_runner, "90210") == (0, "Beverly Hills: no temperature right now")
    web.down = "https://"
    assert _weather(cli_runner, "90210")[0] == 1
    assert cli_runner.invoke(main.app, ["report", "-o", str(tmp_path / "r.txt")]).exit_code == 0
    report = (tmp_path / "r.txt").read_text(encoding="utf-8")
    said = [PublicFormatter("%(name)s: %(message)s").format(r) for r in caplog.records]
    assert any("weather: finding a place" in line for line in said)
    assert _saying_where(said) == []
    assert "weather" in report.split("## Settings", 1)[1]
    assert _saying_where(report.splitlines()) == []
    kept = app.settings.module_settings("weather")
    assert (kept["name"], kept["latitude"]) == ("Beverly Hills", 34.07362)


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
