"""hudgui (``ui/hudgui``) -- the gui redesigned as a HUD (his design, 2026-11-05).

His goal: "so gamers can have a thin bar above their gaming".  At rest the
window is only the chrome bar, always on top; a click drops a panel down,
clearing the last one lit; a second click on the same item pulls it up and the
window is the bar again.  Devices drops down the found devices as the gui's
symbols; a picked one opens its side panel: its own tab bar and the shared
live preview.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from tests.conftest import show_a_theme
from tests.mock_platform import MockPlatform
from trcc.adapters.render.qt import QtRenderer
from trcc.app import App
from trcc.core.commands import ConnectDevice

_KEY = "0402:3922"


@pytest.fixture
def window(tmp_path: Path, qtbot: Any) -> Iterator[Any]:
    from trcc.ui.hudgui.window import HudWindow

    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer())
    assert app.dispatch(ConnectDevice(key=_KEY)).ok
    show_a_theme(app, _KEY)
    win = HudWindow(app)
    qtbot.addWidget(win)
    win.show()
    yield win
    app.close()


def _lit(win: Any) -> list[str]:
    return [item for item, button in win.bar.buttons.items() if button.isChecked()]


def test_at_rest_it_is_only_the_bar_and_an_ordinary_window(window: Any) -> None:
    """Frameless, but not on top of everything and not a Tool window (no
    taskbar entry): his call, 2026-11-05.  MUTATION CHECK: put
    ``WindowStaysOnTopHint`` back in ``HudWindow``'s flags."""
    from trcc.ui.hudgui.chrome import CHROME_HEIGHT

    assert list(window.bar.buttons) == ["Devices", "Sensors", "Modules",
                                        "Control Center", "About"]
    flags = window.windowFlags()
    assert flags & Qt.WindowType.FramelessWindowHint
    assert not flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.Tool != Qt.WindowType.Tool
    assert window.height() == CHROME_HEIGHT and not window.drop.isVisible()


def test_devices_opens_on_a_device_and_shows_its_side_panel(
        window: Any, qtbot: Any) -> None:
    """Devices never opens on no device (his call 2026-11-10: "default to the
    first or last used device").  MUTATION CHECK: drop ``_keep_a_device()``
    from ``DevicesView.__init__`` and the panel stays hidden."""
    from trcc.ui.qt_preview import PreviewSurface

    window.bar.buttons["Devices"].click()
    devices = window.panel("Devices")
    button = devices.menu.buttons[_KEY]
    assert not button.icon().isNull() and button.text() == ""   # the symbol, as gui
    qtbot.waitUntil(devices.panel.isVisible)                    # no pick needed
    assert window._selection.key == _KEY and button.isChecked()
    button.click()                                              # a pick still works
    assert window._selection.key == _KEY and button.isChecked()
    # The module on by default adds its page's tab (``ModuleTabs``).
    assert list(devices.panel.tabs.tabs) == ["Local Theme", "Cloud Masks",
                                             "Cloud Backgrounds", "Settings",
                                             "visualizer"]
    assert devices.panel.tabs.current == "Local Theme"
    assert isinstance(devices.panel.preview, PreviewSurface)


def test_a_menu_item_drops_its_panel_and_a_second_click_pulls_it_up(
        window: Any, qtbot: Any) -> None:
    """MUTATION CHECK: drop the ``item == self.active`` branch in
    ``HudWindow._on_menu`` and the second click leaves the panel down."""
    from trcc.ui.hudgui.chrome import CHROME_HEIGHT

    window.bar.buttons["Modules"].click()
    assert (window.active, _lit(window), window.drop.title) == ("Modules", ["Modules"], "Modules")
    qtbot.waitUntil(window.drop.isVisible)
    assert window.height() > CHROME_HEIGHT
    window.bar.buttons["Sensors"].click()                  # clears the last one lit
    assert (window.active, _lit(window)) == ("Sensors", ["Sensors"])
    window.bar.buttons["Sensors"].click()                  # the same one again: up
    assert (window.active, _lit(window)) == (None, [])
    qtbot.waitUntil(lambda: not window.drop.isVisible(), timeout=2000)
    assert window.height() == CHROME_HEIGHT              # back to just the bar


def test_escape_pulls_the_open_panel_up(window: Any, qtbot: Any) -> None:
    window.bar.buttons["About"].click()
    qtbot.keyClick(window, Qt.Key.Key_Escape)
    assert (window.active, _lit(window)) == (None, [])


def test_the_bar_reads_out_the_cpu_and_gpu_temperature(window: Any) -> None:
    """In the user's unit, from the broadcast every UI hears."""
    from trcc.core.events import SensorsUpdated
    from trcc.core.models import HardwareMetrics

    window._on_sensors(SensorsUpdated(readings={}, temp_unit="F", reading_count=0,
                                      metrics=HardwareMetrics(cpu_temp=122.0,
                                                              gpu_temp=140.0)))
    assert window.bar.readout.text() == "CPU 122°F   GPU 140°F"


# ── Local Themes ─────────────────────────────────────────────────────────


def _themes(app: App, *names: str) -> list[Path]:
    """Installed 320x320 themes, each a picture of its own."""
    from PySide6.QtGui import QColor, QImage

    folder = app.platform.paths().theme_dir(320, 320)
    made = []
    for index, name in enumerate(names):
        theme = folder / name
        theme.mkdir(parents=True)
        (theme / "trcc.json").write_text(
            '{"name": "%s", "width": 320, "height": 320, "elements": []}' % name,
            encoding="utf-8")
        img = QImage(320, 320, QImage.Format.Format_RGB888)
        img.fill(QColor(40 * index, 80, 160))
        assert img.save(str(theme / "00.png"))
        made.append(theme)
    return made


def _tab(window: Any, qtbot: Any, name: str) -> Any:
    """The picked device's tab *name*, shown."""
    window.bar.buttons["Devices"].click()
    devices = window.panel("Devices")
    devices.menu.buttons[_KEY].click()
    qtbot.waitUntil(devices.panel.isVisible)
    devices.panel.tabs.tabs[name].click()
    return devices.panel.pages[name]


def _local_themes(window: Any, qtbot: Any) -> Any:
    return _tab(window, qtbot, "Local Theme")


def _lit_names(grid: Any) -> list[str]:
    return [Path(tile_id).name for tile_id, t in grid.tiles.items() if t.isChecked()]


def test_local_themes_lists_the_devices_themes_and_a_click_loads_one(
        window: Any, qtbot: Any) -> None:
    """The gui's way: one click loads it onto the panel, and it lights.
    MUTATION CHECK: return a query from ``LocalThemes._pick`` instead of
    ``LoadTheme`` and nothing loads."""
    one, two, three = _themes(window._app, "One", "Two", "Three")
    grid = _local_themes(window, qtbot)
    grid.refresh()
    assert {Path(p).name for p in grid.tiles} >= {"One", "Two", "Three"}
    grid.tiles[str(two.resolve())].click()
    qtbot.waitUntil(lambda: _lit_names(grid) == ["Two"], timeout=3000)


def test_the_light_follows_a_theme_loaded_from_another_ui(
        window: Any, qtbot: Any) -> None:
    """The light is the App's, never this window's last click.  MUTATION
    CHECK: drop the ``theme_loaded`` connection in ``ThemeGrid.__init__``."""
    from trcc.core.commands import LoadTheme

    one, two = _themes(window._app, "One", "Two")
    grid = _local_themes(window, qtbot)
    grid.refresh()
    assert window._app.dispatch(LoadTheme(key=_KEY, path=one)).ok   # e.g. the CLI
    qtbot.waitUntil(lambda: grid.tiles[str(one.resolve())].isChecked(), timeout=2000)


def test_cloud_masks_lays_one_over_the_theme_and_lights_it(
        window: Any, qtbot: Any) -> None:
    """The App names the mask's FILE; the tile is its folder -- it lights.
    MUTATION CHECK: compare ``mask_path`` itself in ``CloudMasks._current``."""
    from PySide6.QtGui import QColor, QImage

    folder = window._app.platform.paths().cloud_mask_dir(320, 320)
    for name in ("001a", "002a"):
        (folder / name).mkdir(parents=True)
        img = QImage(320, 320, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 200, 0, 120))
        assert img.save(str(folder / name / "01.png"))
    grid = _tab(window, qtbot, "Cloud Masks")
    grid.refresh()
    assert sorted(Path(t).name for t in grid.tiles) == ["001a", "002a"]
    grid.tiles[str((folder / "002a").resolve())].click()
    qtbot.waitUntil(lambda: _lit_names(grid) == ["002a"], timeout=3000)


def test_cloud_backgrounds_by_category_and_a_failed_download_says_why(
        window: Any, qtbot: Any) -> None:
    """The catalog's categories, All first; one shows its own only.  A click
    downloads -- offline here, so the tab SAYS it failed, never silently."""
    grid = _tab(window, qtbot, "Cloud Backgrounds")
    every = len(grid.tiles)
    assert list(grid._pills)[0] == "all" and len(grid._pills) > 1 and every
    other = list(grid._pills)[1]
    grid._pills[other].click()
    assert 0 < len(grid.tiles) < every
    assert all(tile_id.startswith(other) for tile_id in grid.tiles)
    next(iter(grid.tiles.values())).click()
    qtbot.waitUntil(lambda: grid.note.text() != "", timeout=5000)


def test_the_snapshot_says_which_background_file_the_user_chose(window: Any) -> None:
    """What lights a cloud background in every UI: the file the user chose
    (a cloud one is ``<id>.mp4``) -- None for the theme's own."""
    from trcc.core.commands import LcdSnapshot
    from trcc.core.models import VideoBackground

    app = window._app
    assert app.dispatch(LcdSnapshot(key=_KEY)).background_file is None
    app.settings.set_background(_KEY, VideoBackground("/data/web/320320/a017.mp4"))
    assert app.dispatch(LcdSnapshot(key=_KEY)).background_file == "/data/web/320320/a017.mp4"


# ── The device Settings tab, and the controls under the preview ──────────


def test_the_settings_switches_change_the_app_and_show_what_it_holds(
        window: Any, qtbot: Any) -> None:
    """The gui's Settings panel in hudgui's skin: each switch is a Command,
    each shows the App's state afterwards."""
    from trcc.core.commands import LcdSnapshot

    def snap() -> Any:
        return window._app.dispatch(LcdSnapshot(key=_KEY))
    panel = _tab(window, qtbot, "Settings").panel
    mask = panel.mask_panel.toggle_btn
    assert mask.isChecked() == snap().mask_visible
    mask.click()
    qtbot.waitUntil(lambda: snap().mask_visible is mask.isChecked() is False, timeout=2000)
    background = panel.background_panel.toggle_btn
    background.click()                                  # off
    qtbot.waitUntil(lambda: snap().background_mode == "transparent", timeout=2000)
    background.click()                                  # on again
    qtbot.waitUntil(lambda: snap().background_mode == "theme", timeout=2000)


def test_the_settings_switches_follow_a_cast_another_ui_starts(
        window: Any, qtbot: Any) -> None:
    """The Settings tab follows the Settings panel's events (``follow_settings``)
    -- a cast started or stopped in another UI shows.  MUTATION CHECK
    (measured 2026-11-10 on the old tab): follow only ``settings_changed`` +
    ``theme_loaded`` -- the switch never turns on."""
    from trcc.core.commands import StartScreencast, StopScreencast

    cast = _tab(window, qtbot, "Settings").panel.screencast_panel.toggle_btn
    assert not cast.isChecked()
    assert window._app.dispatch(StartScreencast(key=_KEY, x=0, y=0, w=200, h=100)).ok
    qtbot.waitUntil(cast.isChecked, timeout=2000)
    assert window._app.dispatch(StopScreencast(key=_KEY)).ok
    qtbot.waitUntil(lambda: not cast.isChecked(), timeout=2000)


def test_brightness_and_rotation_sit_under_the_preview(window: Any, qtbot: Any) -> None:
    from trcc.core.commands import LcdSnapshot

    _tab(window, qtbot, "Local Theme")
    controls = window.panel("Devices").panel.controls
    controls.brightness.setValue(40)
    controls.brightness.sliderReleased.emit()
    controls.rotate.click()
    snap = window._app.dispatch(LcdSnapshot(key=_KEY))
    assert (snap.brightness, snap.orientation) == (40, 90)


def test_show_background_on_ends_the_media_player_and_restores_the_mode(
        window: Any) -> None:
    """The one switch every UI sends.  MUTATION CHECK: drop the media
    player's stop in ``ShowBackground``."""
    from trcc.core.commands import LcdSnapshot, SetBackgroundMode, ShowBackground
    from trcc.core.models import MediaPlayerBackground

    app = window._app
    app.settings.set_background(_KEY, MediaPlayerBackground("https://example.test/a.m3u8"))
    app.dispatch(SetBackgroundMode(key=_KEY, mode="transparent"))
    assert app.dispatch(ShowBackground(key=_KEY, shown=True)).ok
    snap = app.dispatch(LcdSnapshot(key=_KEY))
    assert (snap.display_source, snap.background_mode) == ("background", "theme")


# ── The overlay editor (Settings tab) ────────────────────────────────────


def _layout(window: Any) -> list[tuple[str, str, int, int]]:
    from trcc.core.commands import ResolveOverlay

    return [(e.type, e.text or e.metric or e.source, e.x, e.y)
            for e in window._app.dispatch(ResolveOverlay(key=_KEY)).elements]


def _add(panel: Any, name: str) -> None:
    """Add a *name* element the way a user does: an empty cell, then its button."""
    from PySide6.QtWidgets import QPushButton

    panel.overlay_grid.add_requested.emit()
    button = next(b for b in panel.add_panel.findChildren(QPushButton) if b.text() == name)
    button.click()


def test_the_settings_panel_adds_edits_and_deletes_through_the_app(
        window: Any, qtbot: Any) -> None:
    """The shared panel, bound by ``SettingsBinding``: an add, an edit of ONE
    field, a delete -- each a Command; the App's layout afterwards."""
    panel = _tab(window, qtbot, "Settings").panel
    _add(panel, "Custom Text")
    qtbot.waitUntil(lambda: [e[0] for e in _layout(window)] == ["text"], timeout=2000)
    panel.data_table.text_input.setText("Hello HUD")
    panel.data_table.text_input.editingFinished.emit()
    panel.color_panel.x_spin.setValue(120)
    qtbot.waitUntil(lambda: _layout(window)[0][1:3] == ("Hello HUD", 120), timeout=2000)
    _add(panel, "Date")
    qtbot.waitUntil(lambda: [e[0] for e in _layout(window)] == ["text", "clock"], timeout=2000)
    panel.overlay_grid.delete_element(0)
    qtbot.waitUntil(lambda: [e[0] for e in _layout(window)] == ["clock"], timeout=2000)


def test_the_overlay_switch_is_the_apps(window: Any, qtbot: Any) -> None:
    from trcc.core.commands import ResolveOverlay

    switch = _tab(window, qtbot, "Settings").panel.overlay_grid._toggle_btn
    assert window._app.dispatch(ResolveOverlay(key=_KEY)).enabled is True
    switch.click()
    qtbot.waitUntil(lambda: window._app.dispatch(ResolveOverlay(key=_KEY)).enabled is False,
                    timeout=2000)
    assert switch.isChecked() is False


# ── Moving an element by hand on the preview (S3) ────────────────────────


def test_widget_to_lcd_scales_and_keeps_the_point_on_the_panel() -> None:
    from trcc.ui.presentation.preview_geometry import widget_to_lcd

    assert widget_to_lcd((100, 50), (200, 100), (320, 160)) == (160, 80)
    assert widget_to_lcd((999, -5), (200, 100), (320, 160)) == (320, 0)
    assert widget_to_lcd((10, 10), (0, 0), (320, 160)) == (0, 0)


def test_the_preview_reports_a_press_in_panel_pixels(window: Any, qtbot: Any) -> None:
    """Through the real mouse, on the real picture."""
    from PySide6.QtCore import QPoint

    _tab(window, qtbot, "Settings")
    preview = window.panel("Devices").panel.preview
    preview._lcd = (320, 320)
    label = preview._label
    with qtbot.waitSignal(preview.pressed) as pressed:
        qtbot.mousePress(label, Qt.MouseButton.LeftButton,
                         pos=QPoint(label.width() // 2, label.height() // 2))
    assert pressed.args == [160, 160]


def test_dragging_on_the_preview_moves_the_element_and_keeps_it_on(
        window: Any, qtbot: Any) -> None:
    """The gui's way, through the shared binding: it moves as far as the
    pointer, never off the canvas.  MUTATION CHECK: send the pointer's own
    position from ``SettingsBinding.drag_to``."""
    panel = _tab(window, qtbot, "Settings").panel
    _add(panel, "Custom Text")                             # selected
    qtbot.waitUntil(lambda: bool(_layout(window)), timeout=2000)
    _type, _what, x0, y0 = _layout(window)[0]
    preview = window.panel("Devices").panel.preview
    preview.pressed.emit(30, 30)
    preview.dragged.emit(80, 60)                           # +50, +30
    qtbot.waitUntil(lambda: _layout(window)[0][2:] == (x0 + 50, y0 + 30), timeout=2000)
    preview.dragged.emit(5000, 5000)                       # far off the panel
    preview.released.emit()
    _type, _what, x, y = _layout(window)[0]
    assert (x, y) == (panel.color_panel.x_spin.maximum(), panel.color_panel.y_spin.maximum())


def test_a_press_with_nothing_selected_picks_the_nearest(window: Any, qtbot: Any) -> None:
    panel = _tab(window, qtbot, "Settings").panel
    _add(panel, "Custom Text")
    _add(panel, "Time")
    qtbot.waitUntil(lambda: len(_layout(window)) == 2, timeout=2000)
    panel.color_panel.x_spin.setValue(250)                 # Time to (250, y)
    grid = panel.overlay_grid
    grid._model.clear_selection()
    window.panel("Devices").panel.preview.pressed.emit(245, grid.get_all_configs()[1].y)
    assert grid.get_selected_index() == 1


def test_a_drag_outside_the_settings_tab_moves_nothing(window: Any, qtbot: Any) -> None:
    panel = _tab(window, qtbot, "Settings").panel
    _add(panel, "Custom Text")
    qtbot.waitUntil(lambda: bool(_layout(window)), timeout=2000)
    before = _layout(window)
    devices = window.panel("Devices")
    devices.panel.tabs.tabs["Local Theme"].click()
    devices.panel.preview.pressed.emit(20, 20)
    devices.panel.preview.dragged.emit(120, 120)
    assert _layout(window) == before


def _cross(grid: Any, name: str) -> Any:
    """The ✕ on theme *name*'s tile, or None."""
    from PySide6.QtWidgets import QToolButton

    tile = next(t for tile_id, t in grid.tiles.items() if Path(tile_id).name == name)
    return tile.findChild(QToolButton)


def test_save_as_saves_what_the_panel_shows_and_asks_before_replacing(
        window: Any, qtbot: Any) -> None:
    """The gui's Save: a name, then the theme is listed as the user's own --
    with a ✕.  A name taken asks first; no means the old one stays.
    MUTATION CHECK: drop the ``overwrite=True`` re-send in ``_on_save``."""
    grid = _local_themes(window, qtbot)
    asked: list[str] = []
    grid.ask_name = lambda: "Mine"
    grid.confirm = lambda question: asked.append(question) or True
    grid._on_save()
    qtbot.waitUntil(lambda: any(Path(p).name == "Mine" for p in grid.tiles), timeout=3000)
    assert _cross(grid, "Mine") is not None
    assert grid.note.text() == ""
    grid._on_save()                         # the name is taken now
    assert asked == ["A theme named 'Mine' already exists.  Replace it?"]
    assert grid.note.text() == ""


def test_saying_no_to_replacing_keeps_the_old_one_and_says_why(
        window: Any, qtbot: Any) -> None:
    grid = _local_themes(window, qtbot)
    grid.ask_name = lambda: "Mine"
    grid.confirm = lambda question: False
    grid._on_save()
    qtbot.waitUntil(lambda: any(Path(p).name == "Mine" for p in grid.tiles), timeout=3000)
    grid._on_save()
    assert grid.note.text() != ""


def test_only_the_users_own_themes_carry_a_cross_and_it_asks_first(
        window: Any, qtbot: Any) -> None:
    """A shipped theme has no ✕; the user's own has one, and a no keeps it.
    MUTATION CHECK: make every tile ``removable`` in ``LocalThemes._tiles``."""
    _themes(window._app, "Shipped")
    grid = _local_themes(window, qtbot)
    grid.ask_name = lambda: "Mine"
    grid._on_save()
    qtbot.waitUntil(lambda: any(Path(p).name == "Mine" for p in grid.tiles), timeout=3000)
    assert _cross(grid, "Shipped") is None
    grid.confirm = lambda question: False
    _cross(grid, "Mine").click()
    assert any(Path(p).name == "Mine" for p in grid.tiles)
    grid.confirm = lambda question: True
    _cross(grid, "Mine").click()
    qtbot.waitUntil(lambda: not any(Path(p).name == "Mine" for p in grid.tiles),
                    timeout=3000)


def test_export_writes_what_the_panel_shows_and_import_brings_it_back(
        window: Any, qtbot: Any, tmp_path: Path) -> None:
    """Export what is shown to a ``.tr``; Import lists it as the user's own.
    MUTATION CHECK: dispatch nothing in ``_on_import``."""
    from trcc.core.commands import LoadTheme

    shown, = _themes(window._app, "Pictured")
    assert window._app.dispatch(LoadTheme(key=_KEY, path=shown)).ok
    grid = _local_themes(window, qtbot)
    archive = tmp_path / "out" / "Shown.tr"
    archive.parent.mkdir()
    grid.choose_archive = lambda saving: str(archive)
    grid._on_export()
    assert archive.is_file()
    grid._on_import()
    qtbot.waitUntil(lambda: any(Path(p).name == "Shown" for p in grid.tiles), timeout=3000)
    assert _cross(grid, "Shown") is not None


# ── Sensors ──────────────────────────────────────────────────────────────


def _sensors(window: Any, qtbot: Any) -> Any:
    window.bar.buttons["Sensors"].click()
    view = window.panel("Sensors")
    qtbot.waitUntil(view.isVisible)
    return view


def test_sensors_lists_every_reading_by_group_and_leaves_the_clock_out(
        window: Any, qtbot: Any) -> None:
    """A card per source, the known ones first; every reading of the App's
    on one -- the time and date on none.  MUTATION CHECK: drop the
    ``_NOT_SENSORS`` filter in ``grouped``."""
    from trcc.core.commands import ReadSensors

    view = _sensors(window, qtbot)
    assert list(view.cards)[:2] == ["CPU", "GPU"]
    ids = {r.sensor_id for r in window._app.dispatch(ReadSensors()).readings}
    assert set(view.values) == {i for i in ids if not i.startswith(("time:", "date:"))}


def test_sensors_follow_the_broadcast_in_the_users_unit(window: Any, qtbot: Any) -> None:
    """The values are the broadcast's, the temperature unit its unit.
    MUTATION CHECK: drop the ``sensors_updated`` connection."""
    from trcc.core.events import SensorsUpdated
    from trcc.core.models import HardwareMetrics

    view = _sensors(window, qtbot)
    window._bus.sensors_updated.emit(SensorsUpdated(
        readings={"cpu:temp": 150.0, "cpu:usage": 7.5}, temp_unit="F",
        units={"cpu:temp": "°F", "cpu:usage": "%"},
        reading_count=2, metrics=HardwareMetrics()))
    qtbot.waitUntil(lambda: view.values["cpu:temp"].text() == "150°F", timeout=2000)
    assert view.values["cpu:usage"].text() == "8%"


def test_a_reading_not_seen_before_lists_the_sensors_again(window: Any, qtbot: Any) -> None:
    from trcc.core.events import SensorsUpdated
    from trcc.core.models import HardwareMetrics

    view = _sensors(window, qtbot)
    before = view.cards["CPU"]
    view._on_sensors(SensorsUpdated(readings={"module:new": 1.0}, temp_unit="C",
                                    reading_count=1, metrics=HardwareMetrics()))
    assert view.cards["CPU"] is not before


def test_a_key_the_list_never_has_lists_the_sensors_once_not_every_tick(
        window: Any, qtbot: Any) -> None:
    """His log (2026-11-10): an NVIDIA box broadcasts gpu:0:* / gpu:nvidia:0:*
    aliases that ReadSensors never lists, so every broadcast was "new" and
    every card was rebuilt every 2 s -- 55 rebuilds in 2 minutes.  MUTATION
    CHECK: drop ``self._known |= event.readings.keys()``."""
    from trcc.core.events import SensorsUpdated
    from trcc.core.models import HardwareMetrics

    view = _sensors(window, qtbot)
    alias = SensorsUpdated(readings={"gpu:0:temp": 40.0}, temp_unit="C",
                           reading_count=1, metrics=HardwareMetrics())
    view._on_sensors(alias)
    after_first = view.cards["CPU"]
    view._on_sensors(alias)
    assert view.cards["CPU"] is after_first


def test_sensors_write_a_value_as_the_guis_picker_and_follow_the_unit_back(
        window: Any, qtbot: Any) -> None:
    """One format for both windows (``sensor_display.format_sensor_value``);
    a temperature read under °F reads °C again when the unit goes back.
    MUTATION CHECK: drop ``self._units.update`` from ``_on_sensors``."""
    from trcc.core.commands import SetTempUnit
    from trcc.core.events import SensorsUpdated
    from trcc.core.models import HardwareMetrics
    from trcc.ui.presentation.sensor_display import format_sensor_value

    assert window._app.dispatch(SetTempUnit(unit="F")).ok
    view = _sensors(window, qtbot)
    assert window._app.dispatch(SetTempUnit(unit="C")).ok
    view._on_sensors(SensorsUpdated(readings={"cpu:temp": 41.0, "memory:used": 8192.0},
                                    units={"cpu:temp": "°C", "memory:used": "MB"},
                                    temp_unit="C", reading_count=2,
                                    metrics=HardwareMetrics()))
    assert view.values["cpu:temp"].text() == "41°C"
    assert view.values["memory:used"].text() == format_sensor_value(8192.0, "MB")


# ── Modules ──────────────────────────────────────────────────────────────


def test_the_control_centers_boxes_are_dark(window: Any, qtbot: Any) -> None:
    """Its picks and its number box were the system's white on the dark
    panel.  MUTATION CHECK: drop ``hud_module_look`` from ``ControlCenter``."""
    from test_module_look import fill_of

    from trcc.ui.hudgui.window import DROP_HEIGHT

    window.bar.buttons["Control Center"].click()
    center = window.panel("Control Center")
    qtbot.waitUntil(lambda: window.drop.height() == DROP_HEIGHT)   # down: all drawn
    fills = {name: fill_of(getattr(center, name)).lightness()
             for name in ("unit_box", "refresh_box", "gpu_box", "language_box")}
    assert max(fills.values()) < 60, fills


def test_modules_is_the_shared_list_and_follows_a_switch_from_another_ui(
        window: Any, qtbot: Any) -> None:
    """The gui's and qtgui's list (``qt_modules.ModulesView``): every module
    the App has, each with its switch -- and a module switched in another UI
    turns here too.  MUTATION CHECK: drop the ``app_settings_changed``
    connection in ``hudgui.modules.modules_panel``."""
    from trcc.core.commands import ListModules, SetModuleEnabled
    from trcc.ui.qt_modules import ModulesView

    window.bar.buttons["Modules"].click()
    view = window.panel("Modules")
    assert isinstance(view, ModulesView)
    listed = window._app.dispatch(ListModules()).modules
    qtbot.waitUntil(lambda: set(view.switches) == {m.key for m in listed}, timeout=3000)
    module = next(m for m in listed if not m.problem)
    assert window._app.dispatch(SetModuleEnabled(key=module.key,
                                                 enabled=not module.enabled)).ok
    qtbot.waitUntil(lambda: view.switches[module.key].isChecked() is not module.enabled,
                    timeout=3000)


# ── Control Center ───────────────────────────────────────────────────────


def _control_center(window: Any) -> Any:
    window.bar.buttons["Control Center"].click()
    return window.panel("Control Center")


def test_control_center_changes_the_apps_settings(window: Any) -> None:
    """Each control sends its Command, and the App holds the change.
    MUTATION CHECK: send ``SetTempUnit(unit="C")`` from ``_on_unit``."""
    from trcc.core.commands import ControlCenterSnapshot, GetAutostartStatus

    view = _control_center(window)
    view.unit_box.setCurrentIndex(view.unit_box.findData("F"))
    view.hdd_box.setChecked(True)
    view.refresh_box.setValue(7)
    view.refresh_box.editingFinished.emit()
    view.autostart_box.setChecked(True)
    view.language_box.setCurrentIndex(view.language_box.findData("de"))
    held = window._app.dispatch(ControlCenterSnapshot())
    assert (held.temp_unit, held.hdd_enabled, held.refresh_interval_s, held.language) == (
        "F", True, 7.0, "de")
    assert window._app.dispatch(GetAutostartStatus()).enabled
    assert view.note.text() == ""


def test_control_center_follows_a_change_from_another_ui(window: Any, qtbot: Any) -> None:
    """MUTATION CHECK: drop the ``app_settings_changed`` connection."""
    from trcc.core.commands import SetHddEnabled, SetRefreshInterval, SetTempUnit

    view = _control_center(window)
    for command in (SetTempUnit(unit="F"), SetHddEnabled(enabled=True),
                    SetRefreshInterval(seconds=9.0)):
        assert window._app.dispatch(command).ok      # e.g. the CLI
    qtbot.waitUntil(lambda: (view.unit_box.currentData(), view.hdd_box.isChecked(),
                             view.refresh_box.value()) == ("F", True, 9), timeout=2000)


def test_showing_the_settings_sends_nothing(window: Any, monkeypatch: Any) -> None:
    """Putting the App's values on the controls must not echo them back.
    MUTATION CHECK: drop the signal blockers in ``show_state``."""
    from trcc.core.commands import SetHddEnabled, SetTempUnit

    view = _control_center(window)
    sent: list[Any] = []
    monkeypatch.setattr(view, "_send", sent.append)
    assert window._app.dispatch(SetTempUnit(unit="F")).ok
    assert window._app.dispatch(SetHddEnabled(enabled=True)).ok
    view.show_state()                       # new values on every control
    assert (view.unit_box.currentData(), view.hdd_box.isChecked()) == ("F", True)
    assert sent == []


# ── About ────────────────────────────────────────────────────────────────


def _about(window: Any) -> Any:
    window.bar.buttons["About"].click()
    return window.panel("About")


def test_about_shows_the_apps_word_on_updates_and_how_to_upgrade(
        window: Any, qtbot: Any) -> None:
    """The App's answer, as every window hears it; "How to upgrade" only
    when a newer TRCC is out, and it says the command, never runs one.
    MUTATION CHECK: drop the ``update_checked`` connection."""
    from trcc.core.events import UpdateChecked

    view = _about(window)
    assert view.upgrade_button.isHidden()
    window._bus.update_checked.emit(UpdateChecked(ok=True, latest_version="99.0.0",
                                                  update_available=True))
    qtbot.waitUntil(lambda: view.update_line.text() == "Version 99.0.0 is out",
                    timeout=2000)
    assert not view.upgrade_button.isHidden()
    told: list[tuple[str, str]] = []
    view.tell = lambda title, message: told.append((title, message))
    view.upgrade_button.click()
    assert told and told[0][0] == "Upgrade TRCC" and told[0][1]


def test_about_saves_the_diagnostic_report(window: Any, tmp_path: Path) -> None:
    """MUTATION CHECK: drop ``output_path`` from the GenerateDebugReport."""
    view = _about(window)
    target = tmp_path / "report.txt"
    view.choose_report_file = lambda: str(target)
    told: list[str] = []
    view.tell = lambda title, message: told.append(message)
    view._on_report()
    assert target.is_file() and told == [f"Saved to {target}"]


def test_about_lists_every_credit(window: Any) -> None:
    from PySide6.QtWidgets import QLabel

    from trcc.core.credits import GROUPS

    view = _about(window)
    text = " ".join(label.text() for label in view.findChildren(QLabel))
    assert all(credit.name in text for _, credits in GROUPS for credit in credits)


# ── The language ─────────────────────────────────────────────────────────


def test_a_language_set_in_any_ui_retranslates_the_window(window: Any, qtbot: Any) -> None:
    """The bar, a panel already made, the open panel's title, and a panel
    made later -- all in the App's language, set here by another UI.
    MUTATION CHECK: drop the ``LanguageChanged`` branch in ``_on_app_settings``."""
    from trcc.core.commands import SetLanguage

    window.bar.buttons["Control Center"].click()
    center = window.panel("Control Center")
    assert window._app.dispatch(SetLanguage(language="de")).ok     # e.g. the gui
    qtbot.waitUntil(lambda: window.bar.buttons["Devices"].text() == "Geräte", timeout=2000)
    assert window.drop.title == "Kontrollzentrum"
    labels = {label.text() for label in center.findChildren(QLabel)}
    assert "Grafikkarte" in labels
    window.bar.buttons["Sensors"].click()
    sensors = window.panel("Sensors")
    sensors.refresh()                                   # rebuilt: still German
    assert any(label.text() == "Lüfter" for label in sensors.findChildren(QLabel)
               if label.isVisibleTo(sensors))


def test_every_word_hudgui_says_is_in_every_language() -> None:
    """A label hudgui ``say``s, and every word it translates at the moment,
    is a key of the shared table -- so no language shows it in English."""
    from trcc.core.i18n import TRANSLATIONS
    from trcc.ui.hudgui.chrome import DEVICE_SETTINGS_TAB, DEVICE_TABS, MENU

    english = TRANSLATIONS["en"]
    words = {*MENU, *DEVICE_TABS, DEVICE_SETTINGS_TAB}
    assert words <= english.keys()


def test_tiles_flow_to_the_visible_width_not_the_tabs(window: Any, qtbot: Any) -> None:
    """His run (2026-11-05): the tiles were laid out while the side panel was
    hidden -- one to a row -- and the VIEWPORT took its real width after the
    tab's own resize, so nothing re-flowed: themes in a single column on a
    1920-wide bar (reproduced on Xvfb: viewport 1158 wide, 1 column, 8 fit).
    The offscreen platform resizes in an order that hides it, so the test
    resizes the viewport alone.  MUTATION CHECK: drop the viewport's event
    filter in ``FlowArea``."""
    _themes(window._app, "One", "Two", "Three", "Four", "Five", "Six")
    flow = _local_themes(window, qtbot)._flow
    viewport = flow.viewport()
    viewport.resize(130, viewport.height())
    assert flow.columns == 1
    viewport.resize(1000, viewport.height())
    assert flow.columns == flow.fit() == (1000 + 10) // 130


def test_sensor_cards_flow_into_rows_and_never_scroll_sideways(
        window: Any, qtbot: Any) -> None:
    """His ask (2026-11-10): the cards ran off the right in one row behind a
    bottom scrollbar.  Now as many to a row as fit, rows going down, every
    card one width, a row's cards one height.  MUTATION CHECK: put the
    horizontal scrollbar policy back to as-needed in ``FlowArea``."""
    from PySide6.QtCore import Qt

    from trcc.ui.hudgui.sensors import CARD_HEIGHT, CARD_WIDTH, SPACING

    view = _sensors(window, qtbot)
    flow = view.flow
    assert flow.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    viewport = flow.viewport()
    viewport.resize(3 * CARD_WIDTH + 2 * SPACING, viewport.height())
    assert flow.columns == 3
    assert {(card.width(), card.height()) for card in view.cards.values()} == {
        (CARD_WIDTH, CARD_HEIGHT)}


def test_a_card_with_more_lines_than_it_holds_scrolls_inside_itself(
        window: Any, qtbot: Any) -> None:
    """His ask (2026-11-10): "each sensor box should have its own scroll if it
    overflows" -- Board (25 lines) and Fans (15) on his box.  A long name is cut
    with "..." so its value stays in the card; the whole name is the tooltip.
    MUTATION CHECK: give ``_Name`` a Preferred horizontal policy -- the value
    is pushed out of the card."""
    from PySide6.QtWidgets import QLabel, QScrollArea

    from trcc.core.models import SensorInfo
    from trcc.ui.hudgui.sensors import CARD_HEIGHT, CARD_WIDTH

    view = _sensors(window, qtbot)
    long_name = "12th Gen Intel(R) Core(TM) i9-12900K Temperature (Package id 0)"
    readings = [SensorInfo(id=f"board:t{i}", name=long_name if i == 0 else f"Temp {i}",
                           category="temperature", unit="°C", source="hwmon")
                for i in range(30)]
    card = view._card("Board", readings, view.flow.body)
    card.show()
    lines = card.findChild(QScrollArea)
    qtbot.waitUntil(lines.verticalScrollBar().isVisible, timeout=2000)
    assert (card.width(), card.height()) == (CARD_WIDTH, CARD_HEIGHT)
    name = next(label for label in card.findChildren(QLabel)
                if label.toolTip() == long_name)
    value = view.values["board:t0"]
    qtbot.waitUntil(lambda: name.text().endswith("…"), timeout=2000)
    assert value.geometry().right() <= lines.viewport().width()


def test_every_panel_fits_the_minimum(window: Any, qtbot: Any) -> None:
    """``PANEL_MIN`` is the least room any panel needs -- measured, so a
    panel that grows past it fails here instead of being squeezed (the
    drop was 6 px shorter than the device panel when this was written).
    MUTATION CHECK: shrink ``PANEL_MIN``."""
    from trcc.ui.hudgui.chrome import MENU
    from trcc.ui.hudgui.window import DROP_WIDTH, PANEL_MIN

    window.bar.buttons["Devices"].click()
    devices = window.panel("Devices")
    devices.menu.buttons[_KEY].click()
    qtbot.waitUntil(devices.panel.isVisible)
    for tab in devices.panel.pages:
        devices.panel.tabs.tabs[tab].click()
        need = devices.minimumSizeHint()
        assert need.width() <= PANEL_MIN.width() and need.height() <= PANEL_MIN.height(), tab
    for item in MENU:
        panel = window.panel(item)
        need = panel.minimumSizeHint()
        assert need.width() <= PANEL_MIN.width() and need.height() <= PANEL_MIN.height(), item
        assert panel.minimumSize() == PANEL_MIN, item       # given, even while hidden
    assert window.width() >= DROP_WIDTH and window.drop.width() >= DROP_WIDTH


def test_the_picture_fills_the_bezels_screen_after_a_placeholder(
        window: Any, qtbot: Any) -> None:
    """His screenshot (2026-11-05): a 16 px black band inside the bezel and
    the theme's clock and readings cut on every side.  The placeholder's
    style (padding 16 px, a border) stayed on the label once a picture came,
    so a 320x320 picture was drawn in a ~286 px box, centred and cropped.
    MUTATION CHECK: drop the style reset in ``PreviewSurface.refresh``."""
    from PySide6.QtGui import QColor

    from trcc.core.commands import LoadTheme

    red, = _themes(window._app, "Red")
    window.bar.buttons["Devices"].click()
    devices = window.panel("Devices")
    preview = devices.panel.preview
    preview.set_placeholder("Pick a device on the left to see its output.")
    # Devices opens on the device (2026-11-10), so the red theme's frame is
    # what replaces the placeholder -- no click needed.
    assert window._app.dispatch(LoadTheme(key=_KEY, path=red)).ok

    def corner() -> str:
        pixmap = preview._label.pixmap()
        if pixmap is None or pixmap.isNull():
            return ""
        return QColor(preview._label.grab().toImage().pixelColor(3, 3)).name()

    qtbot.waitUntil(lambda: corner() == QColor(0, 80, 160).name(), timeout=3000)


# ── the device it opens on (his call 2026-11-10) ─────────────────────────

_OTHER = "87ad:70db"


@pytest.fixture
def two_panels(tmp_path: Path) -> Iterator[App]:
    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100},
                            {"type": "lcd", "vid": "87ad", "pid": "70db", "pm": 5,
                             "sub": 1, "resolution": "320x240"}], tmp_path),
              renderer=QtRenderer())
    app.connections.discover_and_connect()
    assert sorted(app.devices) == [_KEY, _OTHER]
    yield app
    app.close()


def _devices_on(app: App, qtbot: Any, last_used: str = "") -> Any:
    """A hudgui window over *app*, the gui's ui_state.json saying *last_used*,
    and its Devices panel open."""
    import json

    from trcc.core.commands import GetPlatformInfo
    from trcc.ui.hudgui.window import HudWindow

    if last_used:
        state = Path(app.dispatch(GetPlatformInfo()).config_dir) / "ui_state.json"
        state.write_text(json.dumps({"last_device_key": last_used}), encoding="utf-8")
    win = HudWindow(app)
    qtbot.addWidget(win)
    win.show()
    win.bar.buttons["Devices"].click()
    return win


def test_it_opens_on_the_device_last_used_in_any_window(two_panels: App,
                                                        qtbot: Any) -> None:
    """ui_state.json is the gui's too, so both open on the same device."""
    win = _devices_on(two_panels, qtbot, last_used=_OTHER)
    devices = win.panel("Devices")

    assert win._selection.key == _OTHER
    assert [k for k, b in devices.menu.buttons.items() if b.isChecked()] == [_OTHER]


def test_the_device_shown_is_the_one_remembered(two_panels: App,
                                                 qtbot: Any) -> None:
    """As the gui's ``_activate_device``: every device shown, the default too."""
    win = _devices_on(two_panels, qtbot)
    devices = win.panel("Devices")
    assert win._selection.key == _KEY
    assert win._ui_state.state.last_device_key == _KEY

    devices.menu.buttons[_OTHER].click()
    assert win._selection.key == _OTHER
    assert win._ui_state.state.last_device_key == _OTHER


def test_a_device_lost_from_the_screen_takes_it_back(two_panels: App,
                                                     qtbot: Any) -> None:
    """As the gui (``_view_lost_from``): a blink (a VM, a hub reset) must not
    leave the user looking at another panel.  The menu used to list only what
    was attached when it was built.  MUTATION CHECK: drop the
    device_connected/disconnected connections in ``DevicesView``."""
    from trcc.core.commands import DisconnectDevice

    win = _devices_on(two_panels, qtbot, last_used=_OTHER)
    devices = win.panel("Devices")

    assert two_panels.dispatch(DisconnectDevice(key=_OTHER)).ok
    qtbot.waitUntil(lambda: list(devices.menu.buttons) == [_KEY])
    assert win._selection.key == _KEY and devices.panel.isVisible()

    assert two_panels.dispatch(ConnectDevice(key=_OTHER)).ok
    qtbot.waitUntil(lambda: win._selection.key == _OTHER)
    assert sorted(devices.menu.buttons) == [_KEY, _OTHER]


def test_a_pick_meanwhile_keeps_the_screen(two_panels: App, qtbot: Any) -> None:
    """As the gui's ``_on_device_picked``: the user's choice wins over a return."""
    from trcc.core.commands import DisconnectDevice

    win = _devices_on(two_panels, qtbot, last_used=_OTHER)
    devices = win.panel("Devices")
    assert two_panels.dispatch(DisconnectDevice(key=_OTHER)).ok
    qtbot.waitUntil(lambda: list(devices.menu.buttons) == [_KEY])

    devices.menu.buttons[_KEY].click()
    assert two_panels.dispatch(ConnectDevice(key=_OTHER)).ok
    qtbot.waitUntil(lambda: sorted(devices.menu.buttons) == [_KEY, _OTHER])
    assert win._selection.key == _KEY


def test_the_settings_panel_says_its_own_words_in_the_apps_language(
        window: Any, qtbot: Any) -> None:
    """The panel's labels were laid over it by the gui window, so hudgui had
    none (2026-11-10); the panel makes and translates its own now.  MUTATION
    CHECK: drop ``self.panel.set_language(...)`` from ``SettingsPage``."""
    from trcc.core.i18n import tr

    panel = _tab(window, qtbot, "Settings").panel
    said = {label.text() for label, _key in panel._labels}
    assert {"Coordinate", "Font", "Colour", "Load Image", "Web Video"} <= said
    assert panel.mask_panel._title_lbl.text() == "Layer Mask"
    panel.set_language("de")
    said = {label.text() for label, _key in panel._labels}
    assert tr("Coordinate", "de") in said
    assert panel.video_panel._title_lbl.text() == tr("Media Player", "de")


def test_the_font_is_a_select_in_the_panel_not_a_dialog(window: Any, qtbot: Any) -> None:
    """His ask (2026-11-10): the font name IS the control -- a click opens a
    scrollable list, no window.  Picking a family edits the selected
    element's font through the App, its size kept.  MUTATION CHECK: drop the
    ``currentFontChanged`` connection in ``ColorPickerPanel``."""
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QFontComboBox

    from trcc.core.commands import ResolveOverlay

    panel = _tab(window, qtbot, "Settings").panel
    select = panel.color_panel.font_select
    assert isinstance(select, QFontComboBox) and select.count() > 1
    _add(panel, "Custom Text")
    qtbot.waitUntil(lambda: bool(_layout(window)), timeout=2000)
    size = window._app.dispatch(ResolveOverlay(key=_KEY)).elements[0].size
    family = next(select.itemText(i) for i in range(select.count())
                  if select.itemText(i) != select.currentFont().family())
    select.setCurrentFont(QFont(family))

    def element() -> Any:
        return window._app.dispatch(ResolveOverlay(key=_KEY)).elements[0]
    qtbot.waitUntil(lambda: element().font == family, timeout=2000)
    assert element().size == size


def test_every_box_says_what_it_is(window: Any, qtbot: Any) -> None:
    """His run (2026-11-10): the coordinate and screencast boxes did not say
    which was X, Y, width or height -- the gui's coordinate letters are painted
    into its picture, and its screencast boxes had none at all.  MUTATION
    CHECK: set ``coordinate_letters=False`` in hudgui's skin."""
    from PySide6.QtWidgets import QLabel

    panel = _tab(window, qtbot, "Settings").panel

    def letters(widget: Any) -> set[str]:
        return {label.text() for label in widget.findChildren(QLabel)
                if label.text() in {"X", "Y", "W", "H"}}
    assert letters(panel.color_panel) == {"X", "Y"}
    assert letters(panel.screencast_panel) == {"X", "Y", "W", "H"}


def test_a_modules_page_is_a_device_tab_while_it_is_on(window: Any, qtbot: Any) -> None:
    """The Audio Visualizer's page -- the one every GUI shows -- is a tab of the
    device's panel.  Switched on in any UI while a device is picked, its tab
    comes and a tile click plays it on that device; switched off, the tab
    hides and the panel leaves the page; on again, the same page.
    MUTATION CHECK: drop the hiding in ``ModuleTabs.sync`` and the tab stays;
    drop ``set_device_key`` in ``_add`` and the click plays on nothing."""
    from trcc.core.commands import SetModuleEnabled
    from trcc.core.models import ModuleBackground

    app = window._app
    app.dispatch(SetModuleEnabled(key="visualizer", enabled=False))
    _tab(window, qtbot, "Local Theme")
    panel = window.panel("Devices").panel
    assert "visualizer" not in panel.tabs.tabs       # built the first time it is on
    app.dispatch(SetModuleEnabled(key="visualizer", enabled=True))
    qtbot.waitUntil(lambda: "visualizer" in panel.tabs.tabs)
    panel.tabs.tabs["visualizer"].click()        # not _tab: a 2nd Devices click shuts it
    page = panel.pages["visualizer"]
    qtbot.waitUntil(lambda: bool(page.item_widgets) and not page._tiles._waiting,
                    timeout=60000)
    page._on_item_clicked(page.item_widgets[0].item_info)
    assert (panel.area.currentWidget() is page,
            app.settings.for_device(_KEY).background) == (
        True, ModuleBackground("visualizer"))
    app.dispatch(SetModuleEnabled(key="visualizer", enabled=False))
    qtbot.waitUntil(lambda: not panel.tabs.tabs["visualizer"].isVisible())
    assert (panel.tabs.current, panel.area.currentWidget() is page) == (
        "Local Theme", False)
    app.dispatch(SetModuleEnabled(key="visualizer", enabled=True))
    qtbot.waitUntil(lambda: panel.tabs.tabs["visualizer"].isVisible())
    assert panel.pages["visualizer"] is page


_WORKER_DECODE = """
import sys, threading
from pathlib import Path
from trcc.adapters.render.qt import QtRenderer

def plugins():
    return {line.split()[-1].rsplit("/", 1)[-1] for line in
            Path("/proc/self/maps").read_text().splitlines() if "/imageformats/" in line}

data = Path(sys.argv[1]).read_bytes()     # read, not made: saving a JPEG loads its plugin
renderer = QtRenderer()
before = plugins()
worker = threading.Thread(target=renderer.decode_image, args=(data,), name="trcc-VisualTile")
worker.start()
worker.join()
print(sorted(plugins() - before))
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/self/maps")
def test_a_worker_decode_loads_no_image_plugin() -> None:
    """The Visualizer page above hung CI's 3.11 job for 40 minutes (run
    47003290824): its tile worker sat in QImage.loadFromData while the main
    thread ran the event loop.  That worker's first decode was what loaded
    Qt's image-format plugins (libqjpeg, libqgif, libqico, libqicns), and the
    plugin loader takes process-wide locks.  Starting Qt now loads them on the
    thread that starts it.  A fresh process, since anything earlier in this
    one may have loaded them already.
    MUTATION CHECK: drop ``_load_image_plugins()`` from ``_ensure_qt_app`` and
    the worker's decode loads four plugins."""
    picture = (Path(__file__).resolve().parents[1] / "src" / "trcc" / "modules"
               / "visualizer" / "assets" / "previews" / "cavalier-bars.jpg")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    done = subprocess.run([sys.executable, "-c", _WORKER_DECODE, str(picture)],
                          capture_output=True, text=True, env=env, timeout=60, check=False)
    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stderr[-2000:]
