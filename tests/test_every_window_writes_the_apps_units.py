"""The App says what each reading is in; every window's list writes that."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.mock_platform import MockPlatform
from trcc.adapters.render.qt import QtRenderer
from trcc.app import App
from trcc.core.commands import ReadSensors, SetTempUnit
from trcc.core.events import SensorsUpdated
from trcc.core.models import (
    ModuleMetric,
    OverlayElementConfig,
    PanelConfig,
    SensorBinding,
    implied_unit,
)

_MODULE = "weather:outside"


@pytest.fixture
def app(tmp_path: Path) -> Iterator[App]:
    made = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
               renderer=QtRenderer())
    yield made
    made.close()


def _publish(app: App, unit: str) -> None:
    """A module's reading, 70 in the unit its user chose."""
    app.feeds.publish_metric("weather", ModuleMetric("outside", "Outside", "°", ""),
                             70.0, unit)


def _broadcast(app: App) -> SensorsUpdated:
    """The next thing every window hears."""
    heard: list[SensorsUpdated] = []
    app.events.subscribe(SensorsUpdated, heard.append)
    app.metrics_loop._publish_once(app.events)
    return heard[-1]


def test_an_id_implies_the_unit_the_sensors_list_it_in(app: App) -> None:
    """The broadcast names units from ids, never re-reading a sensor, so the
    two must agree.  MUTATION CHECK: drop ``(":used", "MB")``."""
    listed = {d.sensor_id: d.unit for d in app.platform.sensors().discover()}
    assert {sid: implied_unit(sid) for sid in listed} == listed


@pytest.mark.parametrize("trcc_unit", ["C", "F"])
def test_the_broadcast_and_a_read_name_the_same_units(app: App, trcc_unit: Any) -> None:
    _publish(app, "°F")
    assert app.dispatch(SetTempUnit(unit=trcc_unit)).ok
    units = _broadcast(app).units
    read = {r.sensor_id: r.unit for r in app.dispatch(ReadSensors()).readings if r.unit}
    assert {sid: units.get(sid) for sid in read} == read
    assert (units["cpu:temp"], units[_MODULE]) == (f"°{trcc_unit}", "°F")


@pytest.mark.parametrize("trcc_unit", ["C", "F"])
@pytest.mark.parametrize("weather_unit", ["°C", "°F"])
def test_every_list_writes_them(app: App, qtbot: Any, trcc_unit: Any,
                                weather_unit: str) -> None:
    """Each list was read while both were in the OTHER unit, then hears one
    broadcast.  The HUD wrote 70 °F as "70°C"; the gui's sidebar wrote °C for
    a user on °F.  MUTATION CHECKS: ignore ``units`` in any one of them."""
    from trcc.ui.bus_bridge import BusBridge
    from trcc.ui.gui.uc_activity_sidebar import SensorItem
    from trcc.ui.gui.uc_sensor_picker import SensorPickerDialog
    from trcc.ui.gui.uc_system_info import SystemInfoPanel
    from trcc.ui.hudgui.sensors import SensorsView
    from trcc.ui.presentation.sensor_display import apply_live_values

    other = {"C": "F", "F": "C", "°C": "°F", "°F": "°C"}
    _publish(app, other[weather_unit])
    assert app.dispatch(SetTempUnit(unit=other[trcc_unit])).ok
    old = {r.sensor_id: r for r in app.dispatch(ReadSensors()).readings}
    hud = SensorsView(app, BusBridge(app.events))
    qtbot.addWidget(hud)
    hud.show()
    hud._on_sensors(_broadcast(app))         # nothing new in the next one: no re-read
    ids = ("cpu:temp", _MODULE)
    items = [SensorItem(sid, sid, old[sid].unit, OverlayElementConfig(), "#fff")
             for sid in ids]
    board = SystemInfoPanel(PanelConfig(
        category_id=0, name="x",
        sensors=[SensorBinding(sid, sid, old[sid].unit) for sid in ids]))
    picker = SensorPickerDialog(app)
    for widget in (*items, board, picker):
        qtbot.addWidget(widget)

    _publish(app, weather_unit)
    assert app.dispatch(SetTempUnit(unit=trcc_unit)).ok
    event = _broadcast(app)
    hud._on_sensors(event)
    for item in items:
        item.update_value(event.metrics, event.units)
    board.update_values(event.readings, event.units)
    picker._update_values()
    rows = {row.sensor.id: row._value.text() for row in picker._rows}
    live = {r.sensor_id: r.unit for r in
            apply_live_values(list(old.values()), event.readings, event.units)}

    cpu = f"{event.readings['cpu:temp']:.0f}°{trcc_unit}"
    want = [cpu, f"70{weather_unit}"]
    assert {
        "hudgui": [hud.values[sid].text() for sid in ids],
        "gui sidebar": [item.value_label.text() for item in items],
        "gui dashboard": [label.text() for label in board._value_labels[:2]],
        "gui picker": [rows[sid] for sid in ids],
    } == dict.fromkeys(("hudgui", "gui sidebar", "gui dashboard", "gui picker"), want)
    assert [live[sid] for sid in ids] == [f"°{trcc_unit}", weather_unit]      # qtgui's
