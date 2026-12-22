"""A module's page in each dark window: the boxes a user types in are dark."""
from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from trcc.ui.gui.base import gui_module_look
from trcc.ui.hudgui.settings_look import hud_module_look


def _editable_pick(parent: QWidget) -> QComboBox:
    pick = QComboBox(parent)
    pick.setEditable(True)
    return pick


def fill_of(box: QWidget) -> QColor:
    """The colour most of *box* is drawn in, over what is behind it."""
    image = box.window().grab(QRect(box.mapTo(box.window(), QPoint(0, 0)),
                                    box.size())).toImage()
    seen = Counter(image.pixel(x, y) for x in range(image.width())
                   for y in range(image.height()))
    return QColor(seen.most_common(1)[0][0])


@pytest.mark.parametrize("look", [gui_module_look, hud_module_look])
@pytest.mark.parametrize("make", [QLineEdit, QSpinBox, QDoubleSpinBox,
                                  QPlainTextEdit, QTextEdit, _editable_pick])
def test_a_box_you_type_in_is_dark_with_light_text(
        look: Any, make: Any, qtbot: Any) -> None:
    """Without a style of its own Qt draws it in the system's white, on a
    dark page.  Read off the pixels, over the dark a window puts behind it.
    MUTATION CHECK: drop ``typed_fields`` from either look."""
    page = QWidget()
    qtbot.addWidget(page)
    page.setObjectName("page")
    page.setStyleSheet("#page { background: #232227; }" + look().controls)
    box = make(page)
    QVBoxLayout(page).addWidget(box)
    page.resize(200, 80)
    page.show()
    box.ensurePolished()
    fill = fill_of(box)
    text = box.palette().color(box.foregroundRole())
    assert (fill.lightness() < 60, text.lightness() > 150) == (True, True), (
        f"{fill.name()} with {text.name()} text")


@pytest.mark.parametrize("look", [gui_module_look, hud_module_look])
def test_a_number_boxs_arrows_show(look: Any, qtbot: Any) -> None:
    """Both arrows are light on the dark box -- Qt's own turn black there --
    and a click on each still steps the number.
    MUTATION CHECK: give ``_NUMBER_BOXES`` the border too."""
    page = QWidget()
    qtbot.addWidget(page)
    page.setObjectName("page")
    page.setStyleSheet("#page { background: #232227; }" + look().controls)
    box = QSpinBox(page)
    box.setGeometry(10, 10, 120, 28)
    box.setValue(5)                         # at an end, its arrow is dimmed
    page.show()
    image = page.grab(box.geometry()).toImage()
    for half, value in ((range(3, 14), 6), (range(14, 25), 5)):
        lightest = max(image.pixelColor(x, y).lightness()
                       for x in range(104, 118) for y in half)
        assert lightest > 100               # thin lines, blended; broken: 27
        qtbot.mouseClick(box, Qt.MouseButton.LeftButton, pos=QPoint(110, half[5]))
        assert box.value() == value
