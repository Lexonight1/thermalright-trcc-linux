"""hudgui's glass: the desktop behind a dropped panel, blurred and tinted."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage, QPainter

from tests.mock_platform import MockPlatform
from trcc.adapters.render.qt import QtRenderer
from trcc.app import App
from trcc.ui.hudgui import glass
from trcc.ui.hudgui.settings_look import TEXT


@pytest.fixture
def window(tmp_path: Path, qtbot: Any) -> Iterator[Any]:
    from trcc.ui.hudgui.window import HudWindow

    app = App(MockPlatform([], tmp_path), renderer=QtRenderer())
    win = HudWindow(app)
    qtbot.addWidget(win)
    win.show()
    yield win
    app.close()


def _desktop(monkeypatch: pytest.MonkeyPatch, left: str, right: str) -> None:
    """Every screen copy is *left* | *right*."""

    def copy(screen: Any) -> QImage:
        size = screen.geometry().size()
        image = QImage(size, QImage.Format.Format_RGB32)
        image.fill(QColor(left))
        painter = QPainter(image)
        painter.fillRect(size.width() // 2, 0, size.width(), size.height(), QColor(right))
        painter.end()
        return image

    monkeypatch.setattr(glass, "copy_screen", copy)


def _open(window: Any, qtbot: Any, item: str) -> None:
    from trcc.ui.hudgui.window import DROP_HEIGHT

    window.bar.buttons[item].click()
    qtbot.waitUntil(lambda: window.drop.height() == DROP_HEIGHT)


def _behind(window: Any, x: int) -> QColor:
    """The glass at *x* of the window, low on the panel, clear of its words."""
    return window.grab().toImage().pixelColor(x, window.height() - 60)


def test_the_desktop_shows_through_and_follows_a_drag(
        window: Any, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """MUTATION CHECKS: drop ``moveEvent``; keep the picture's dark tint
    (``set_clear``)."""
    _desktop(monkeypatch, "#ff0000", "#0000ff")
    _open(window, qtbot, "About")
    edge = window.screen().geometry().width() // 2
    red, blue = _behind(window, edge - 120), _behind(window, edge + 120)
    assert red.red() > red.blue() + 40 and blue.blue() > blue.red() + 40
    window.move(window.pos() + QPoint(240, 0))
    qtbot.waitUntil(lambda: _behind(window, edge - 120).blue()
                    > _behind(window, edge - 120).red() + 40)


def test_the_screen_is_copied_before_it_is_covered_and_kept_only_while_down(
        window: Any, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """One copy per opening, taken while the window is just the bar: another
    item's panel keeps it, closing drops it.
    MUTATION CHECKS: look after ``resize``; drop ``forget`` in ``_to_bar``."""
    from trcc.ui.hudgui.chrome import CHROME_HEIGHT

    heights: list[int] = []
    _desktop(monkeypatch, "#ff0000", "#0000ff")
    copy = glass.copy_screen

    def noted(screen: Any) -> QImage:
        heights.append(window.height())
        return copy(screen)

    monkeypatch.setattr(glass, "copy_screen", noted)
    _open(window, qtbot, "About")
    window.bar.buttons["Modules"].click()
    assert (heights, window._glass.clear) == ([CHROME_HEIGHT], True)
    window.bar.buttons["Modules"].click()
    qtbot.waitUntil(lambda: window.height() == CHROME_HEIGHT)
    assert not window._glass.clear


@pytest.mark.parametrize(("colour", "clear"), [("#000000", False), ("#ffffff", True),
                                               ("#204080", True)])
def test_only_a_black_copy_is_a_refusal(
        window: Any, qtbot: Any, monkeypatch: pytest.MonkeyPatch,
        colour: str, clear: bool) -> None:
    """X under Wayland hands over black; a plain wallpaper is a desktop.
    MUTATION CHECK: refuse any one-colour copy."""
    _desktop(monkeypatch, colour, colour)
    _open(window, qtbot, "About")
    assert window._glass.clear is clear


def test_nothing_is_copied_where_the_screen_is_not_handed_over(window: Any) -> None:
    """Offscreen here; Wayland and macOS (which would ask for permission) too."""
    assert glass.copy_screen(window.screen()).isNull()


def _luminance(colour: QColor) -> float:
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
             for c in (colour.redF(), colour.greenF(), colour.blueF())]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def test_the_text_reads_over_a_white_desktop(
        window: Any, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """WCAG's 4.5:1 where the glass is lightest, outside its sheen's corner.
    MUTATION CHECK: halve ``_TINT``'s alpha."""
    _desktop(monkeypatch, "#ffffff", "#ffffff")
    _open(window, qtbot, "About")
    image = window.grab().toImage()
    glassy = max((image.pixelColor(x, window.height() - 60)
                  for x in range(40, image.width() - 40, 10)), key=_luminance)
    assert (_luminance(QColor(TEXT)) + 0.05) / (_luminance(glassy) + 0.05) >= 4.5
