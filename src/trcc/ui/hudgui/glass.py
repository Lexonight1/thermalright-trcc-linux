"""The glass behind a dropped-down panel: the desktop, blurred and tinted.

His ask (2026-12-22): "hud background should be like glass".  Real
transparency needs a compositor, and his XFCE runs without one, so the glass
is a copy of the screen, taken just before the panel covers it.  It is a
still: what moves behind the panel shows again the next time one drops.  The
copy is kept blurred, in memory, and only while a panel is down.

Where the screen cannot be copied -- Wayland refuses, macOS first asks the
user for screen recording -- the glass is the picture it always was
(``assets/glass.png``, ``dev/tools/gen_hud_glass.py``).
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPixmap,
    QScreen,
)

log = logging.getLogger(__name__)

#: The glass where the screen cannot be copied.
PICTURE = Path(__file__).parent / "assets" / "glass.png"
#: The windowing systems that hand over a copy of the screen without asking.
_COPIES = frozenset({"xcb", "windows"})
#: How much smaller the copy is made, in steps down and back up: the blur.
_BLUR_DOWN, _BLUR_UP = 24, (12, 6, 3)
#: Over the blur: dark enough to read hudgui's light text on a white window.
_TINT = QColor(12, 18, 26, 165)


def copy_screen(screen: QScreen) -> QImage:
    """*screen* as it looks now, or a null image where it cannot be copied."""
    platform = QGuiApplication.platformName()
    if platform not in _COPIES:
        log.info("copy_screen: not on %r -- the picture stands in", platform)
        return QImage()
    copy = screen.grabWindow(0).toImage()
    log.debug("copy_screen: %s %dx%d", screen.name(), copy.width(), copy.height())
    return copy


def _all_black(image: QImage) -> bool:
    """Whether *image* is only black -- what X under Wayland hands over
    instead of refusing.  (A plain wallpaper of another colour is a desktop.)"""
    small = image.scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    black = not any(small.pixel(x, y) & 0xFFFFFF for x in range(16) for y in range(16))
    log.debug("_all_black: %s", black)
    return black


def _blurred(image: QImage) -> QImage:
    """*image* small and soft; drawn at full size it is frosted."""
    size = image.size()
    log.debug("_blurred: %dx%d", size.width(), size.height())
    for part in (_BLUR_DOWN, *_BLUR_UP):
        image = image.scaled(QSize(max(1, size.width() // part), max(1, size.height() // part)),
                             Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return image


class Glass:
    """What the window paints under a panel."""

    def __init__(self) -> None:
        log.debug("Glass: built")
        self._picture = QPixmap(str(PICTURE))
        self._behind = QImage()
        #: Where on the desktop the copy is from.
        self._area = QRect()

    @property
    def clear(self) -> bool:
        """Whether the desktop shows through (else: the picture)."""
        log.debug("Glass.clear: %s", not self._behind.isNull())
        return not self._behind.isNull()

    def look(self, screen: QScreen) -> None:
        """Copy *screen* -- called before the panel covers it."""
        self.forget()
        copy = copy_screen(screen)
        if copy.isNull() or _all_black(copy):
            log.info("Glass.look: no copy of the screen -- the picture")
            return
        self._behind, self._area = _blurred(copy), screen.geometry()
        log.info("Glass.look: %s behind the panel", self._area)

    def forget(self) -> None:
        """The panel is up: drop the copy."""
        log.debug("Glass.forget: had one=%s", not self._behind.isNull())
        self._behind = QImage()

    def pane(self, size: QSize, at: QPoint) -> QPixmap:
        """The glass for a window *size* big with its corner *at* a point of
        the desktop."""
        log.debug("Glass.pane: %s at %s", size.toTuple(), at.toTuple())
        pane = self._picture.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        if not self.clear:
            return pane
        painter = QPainter(pane)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(self._area.translated(-at)), self._behind)
        whole = pane.rect()
        painter.fillRect(whole, _TINT)
        sheen = QLinearGradient(0, 0, whole.width() * 0.55, whole.height() * 0.75)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 46))
        sheen.setColorAt(0.45, QColor(255, 255, 255, 14))
        sheen.setColorAt(0.46, QColor(255, 255, 255, 0))
        painter.fillRect(whole, sheen)
        painter.end()
        return pane
