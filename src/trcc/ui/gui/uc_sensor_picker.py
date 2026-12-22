"""
PyQt6 SensorPickerDialog - Sensor selection popup.

Matches Windows TRCC FormSystemInfo (490x800).
Shows a scrollable list of all discovered hardware sensors with radio-button
selection. Each row shows: [checkbox] name value.

Used by the System Info dashboard to let users assign any sensor to any
panel row.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...core.commands import ReadSensors
from ...core.models import SensorInfo
from ...core.ports import CommandBus
from ..presentation.sensor_display import format_sensor_value, group_sensors
from .assets import Assets
from .base import set_background_pixmap
from .constants import Styles

log = logging.getLogger(__name__)

# Dialog dimensions (matches Windows FormSystemInfo)
DIALOG_W = 490
DIALOG_H = 800

# Sensor list area
LIST_X = 20
LIST_Y = 50
LIST_W = 450
LIST_H = 742

# Row dimensions
ROW_H = 22
CHECKBOX_X = 8
CHECKBOX_Y = 3
CHECKBOX_SIZE = 14
NAME_X = 30
NAME_W = 300
VALUE_X = 335
VALUE_W = 100


class SensorRow(QWidget):
    """Single sensor row in the picker list (22px tall)."""

    clicked = Signal(str)  # sensor_id

    def __init__(self, sensor: SensorInfo, parent=None):
        super().__init__(parent)
        self.sensor = sensor
        self._selected = False
        self.setFixedHeight(ROW_H)

        # Load checkbox images
        self._cb_off = Assets.load_pixmap(Assets.CHECKBOX_OFF, CHECKBOX_SIZE, CHECKBOX_SIZE)
        self._cb_on = Assets.load_pixmap(Assets.CHECKBOX_ON, CHECKBOX_SIZE, CHECKBOX_SIZE)

        # Checkbox button
        self._cb = QPushButton(self)
        self._cb.setGeometry(CHECKBOX_X, CHECKBOX_Y, CHECKBOX_SIZE, CHECKBOX_SIZE)
        self._cb.setFlat(True)
        self._cb.setStyleSheet(Styles.FLAT_BUTTON)
        self._cb.setCursor(Qt.CursorShape.PointingHandCursor)
        if not self._cb_off.isNull():
            self._cb.setIcon(QIcon(self._cb_off))
            self._cb.setIconSize(QSize(CHECKBOX_SIZE, CHECKBOX_SIZE))
        self._cb.clicked.connect(self._on_checkbox_clicked)

        # What it measures, when its source says (a module's reading does).
        self.setToolTip(sensor.explanation)

        # Name label
        self._name = QLabel(sensor.name, self)
        self._name.setGeometry(NAME_X, 0, NAME_W, ROW_H)
        self._name.setStyleSheet(
            "color: #D0D0D0; font-size: 10px; background: transparent;"
        )
        self._name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # Value label
        self._value = QLabel('--', self)
        self._value.setGeometry(VALUE_X, 0, VALUE_W, ROW_H)
        self._value.setStyleSheet(
            "color: #A0A0A0; font-size: 10px; background: transparent;"
        )
        self._value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def set_selected(self, selected: bool):
        """Update checkbox image."""
        if selected != self._selected:       # on change: called for every row
            log.debug("SensorRow.set_selected: %s -> %s (sensor=%s)",
                      self._selected, selected, self.sensor.id)
        self._selected = selected
        px = self._cb_on if selected else self._cb_off
        if not px.isNull():
            self._cb.setIcon(QIcon(px))

    def _on_checkbox_clicked(self) -> None:
        """Checkbox slot — re-emit clicked with this row's sensor id."""
        log.info("SensorRow._on_checkbox_clicked: sensor=%s", self.sensor.id)
        self.clicked.emit(self.sensor.id)

    def update_value(self, value: float | None, unit: str):
        """Update the displayed value, in the *unit* it was read in."""
        # Per-tick refresh — no log (this fires every 1s for every row).
        log.debug("update_value: value=%s", value)
        if value is None:
            self._value.setText('--')
        else:
            self._value.setText(format_sensor_value(value, unit))

    def mousePressEvent(self, event):
        log.info("SensorRow.mousePressEvent: sensor=%s", self.sensor.id)
        self.clicked.emit(self.sensor.id)


class SensorPickerDialog(QDialog):
    """Sensor selection dialog matching Windows FormSystemInfo (490x800)."""

    def __init__(self, app: CommandBus, parent=None):
        super().__init__(parent)
        self._app = app
        # One ``ReadSensors`` per tick feeds BOTH the row list and the live
        # values — the shape qtgui's SensorPickerWidget already uses.  The
        # dialog held a ``SensorEnumerator`` and called discover() + read_all()
        # on it, which no daemon-mode client can do.  Readings are personalised
        # (°F when the user picked °F, no disk:* when HDD is off), so the
        # picker now shows exactly the numbers the dashboard will render.
        self._readings: list = []
        self._selected_id: str | None = None
        self._rows: list[SensorRow] = []
        self._result_sensor: SensorInfo | None = None
        log.info("SensorPickerDialog.__init__: opening picker dialog")

        self.setFixedSize(DIALOG_W, DIALOG_H)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)

        # Background image (no tiling — matches Windows ImageLayout.None)
        bg_name = 'app_sysinfo_bg.png'
        self._bg_ref = set_background_pixmap(
            self, bg_name, width=DIALOG_W, height=DIALOG_H,
            fallback_style="background-color: #1A1A2E;"
        )

        # OK button
        self._ok_btn = QPushButton("OK", self)
        self._ok_btn.setGeometry(411, 12, 30, 30)
        self._ok_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #B4964F; border: none; "
            "font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { color: white; }"
        )
        self._ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ok_btn.clicked.connect(self._on_ok)

        # Close button
        self._close_btn = QPushButton("✕", self)
        self._close_btn.setGeometry(451, 12, 30, 30)
        self._close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #B4964F; border: none; "
            "font-size: 14px; font-weight: bold; }"
            "QPushButton:hover { color: white; }"
        )
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.clicked.connect(self.reject)

        # Scrollable sensor list
        self._scroll = QScrollArea(self)
        self._scroll.setGeometry(LIST_X, LIST_Y, LIST_W, LIST_H)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: #1A1A2E; width: 12px; }"
            "QScrollBar::handle:vertical { background: #444; border-radius: 4px; min-height: 30px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
        )

        self._list_widget = QWidget()
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(0)
        self._scroll.setWidget(self._list_widget)

        # Populate — the first read supplies the rows themselves.
        self._refresh()
        self._populate_sensors()

        # Live value update timer
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._update_values)
        self._timer.start(1000)
        self._update_values()  # Initial values

    def _populate_sensors(self):
        """Create rows for every readable sensor, grouped by source.

        Adaptation + grouping + ordering live in the Qt-free
        :func:`group_sensors`, which takes the ``SensorReading`` list
        ``ReadSensors`` already returns; this just renders headers + rows.
        """
        log.info("SensorPickerDialog._populate_sensors: %d reading(s)",
                 len(self._readings))

        for header_label, group in group_sensors(self._readings):
            header = QLabel(header_label)
            header.setFixedHeight(24)
            header.setStyleSheet(
                "color: #B4964F; font-size: 11px; font-weight: bold; "
                "background: transparent; padding-left: 4px;"
            )
            self._list_layout.addWidget(header)

            for sensor in group:
                row = SensorRow(sensor)
                row.clicked.connect(self._on_row_clicked)
                self._list_layout.addWidget(row)
                self._rows.append(row)

        self._list_layout.addStretch()

    def set_current_sensor(self, sensor_id: str):
        """Pre-select the currently bound sensor."""
        log.info("SensorPickerDialog.set_current_sensor: %s", sensor_id)
        self._selected_id = sensor_id
        for row in self._rows:
            row.set_selected(row.sensor.id == sensor_id)

    def get_selected_sensor(self) -> SensorInfo | None:
        """Return the sensor the user selected, or None if cancelled."""
        return self._result_sensor

    def _on_row_clicked(self, sensor_id: str):
        """Handle radio-button selection (only one sensor selected)."""
        log.info("SensorPickerDialog._on_row_clicked: sensor_id=%s", sensor_id)
        self._selected_id = sensor_id
        for row in self._rows:
            row.set_selected(row.sensor.id == sensor_id)

    def _on_ok(self):
        """Confirm selection."""
        log.info("SensorPickerDialog._on_ok: selected_id=%s",
                 self._selected_id)
        if self._selected_id:
            for row in self._rows:
                if row.sensor.id == self._selected_id:
                    self._result_sensor = row.sensor
                    break
        self.accept()

    def _refresh(self) -> list:
        """Dispatch one ``ReadSensors`` and cache the readings.

        Called before the rows are built and on every tick after — one bus
        round-trip serves the identities AND the values, so the list and the
        numbers beside it can never disagree about what exists.
        """
        result = self._app.dispatch(ReadSensors())
        # Per-tick (1s); DEBUG.  A picker with nothing in it is a real fault
        # (no enumerator plugin loaded) and worth a louder line.
        if not result.readings:
            log.warning("SensorPickerDialog._refresh: no readings — %s",
                        result.message)
        else:
            log.debug("SensorPickerDialog._refresh: %d reading(s)",
                      len(result.readings))
        self._readings = result.readings
        return self._readings

    def _update_values(self):
        """Update all sensor values in the list."""
        # Per-tick (1s); DEBUG.
        values = {r.sensor_id: r for r in self._refresh()}
        log.debug(
            "SensorPickerDialog._update_values: readings=%d rows=%d",
            len(values), len(self._rows),
        )
        for row in self._rows:
            reading = values.get(row.sensor.id)
            row.update_value(reading and reading.value, reading.unit if reading else "")

    def closeEvent(self, event):
        log.info("SensorPickerDialog.closeEvent: closing")
        self._timer.stop()
        super().closeEvent(event)
