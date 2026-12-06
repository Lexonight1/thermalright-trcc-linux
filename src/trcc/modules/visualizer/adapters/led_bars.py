"""LED Bars: an equaliser of stacked cells, each band's peak cap hanging.

Each band is a column of cells lit from the bottom up to how loud the band
is; the cell its high mark reached stays lit, dimmer, as a cap that hangs and
then falls.  The motion is the EQ base's own (:mod:`._spectrum`): a beat
lights its cells the frame it lands, they go out steadily, the caps hang.

Transparent (:attr:`._painted.PaintedVisual.TRANSPARENT`): only the cells
are painted, so placed in a theme with Module Picture the bars light up over
whatever the theme draws there -- an LED frame painted in its background.
As the panel's background the rest is black.

Painted with Qt on the CPU (:class:`._painted.PaintedVisual`): every OS.

**Credit.**  The design -- stacked cells, a gap between bars, hanging peak
caps drawn dimmer, the equaliser placed in a theme's own framed area -- is
Sifrik's (https://github.com/Sifrik), from PR #328 and issue #327, made for
his Trofeo Vision.  Ported into the Audio Visualizer 2026-12-06.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import numpy as np

from trcc.core.logs import per_frame
from trcc.core.models import SOUND_RATE

from ..core.models import VisualAdjustment, VisualInfo
from ._painted import PaintedVisual
from ._spectrum import Spectrum

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)

#: How opaque a peak cap is against a lit cell -- Sifrik's 150 of 255.
_CAP_ALPHA = 150 / 255
#: Pixels between one cell and the one above it.
_ROW_GAP = 1


class LedBars(PaintedVisual, key="trcc-led-bars"):
    """An LED equaliser; see the module."""

    INFO = VisualInfo(
        kind="trcc-led-bars", title="LED Bars", category="TRCC",
        adjustments=(
            VisualAdjustment("bars", "Bars", 4.0, 64.0, 18.0),
            VisualAdjustment("cell", "Cell height", 2.0, 40.0, 6.0),
            VisualAdjustment("gap", "Spacing", 0.0, 16.0, 2.0),
            VisualAdjustment("unlit", "Unlit cells", 0.0, 0.5, 0.0),
            VisualAdjustment("tint", "Tint (white to colour)", 0.0, 1.0, 1.0),
            VisualAdjustment("colour", "Colour", 0.0, 359.0, 120.0),
        ))
    RANK = 6                      # after the Spike Circle, before Cavalier
    TRANSPARENT = True

    def __init__(self) -> None:
        log.debug("LedBars.__init__")
        super().__init__()
        self._spectrum: Spectrum | None = None
        self._bars = 0
        self._cell, self._gap, self._unlit = 6, 2, 0.0
        self._color: Any = None

    def adjust(self, settings: Mapping[str, float]) -> None:
        """The sliders; a new bar count starts a new analyzer."""
        from PySide6.QtGui import QColor
        values = {a.name: a.default for a in self.INFO.adjustments}
        values.update(settings)
        log.info("LedBars.adjust: %s", values)
        bars = max(1, round(values["bars"]))
        if bars != self._bars:
            self._bars = bars
            self._spectrum = Spectrum(bars, SOUND_RATE)
        self._cell = max(_ROW_GAP + 1, round(values["cell"]))
        self._gap = max(0, round(values["gap"]))
        self._unlit = min(max(values["unlit"], 0.0), 1.0)
        self._color = QColor.fromHsvF(values["colour"] % 360 / 360,
                                      min(max(values["tint"], 0.0), 1.0), 1.0)

    def feed(self, pcm: bytes) -> None:
        """Both channels, as one."""
        samples = np.frombuffer(pcm, dtype="<f4")
        frame_log.debug("LedBars.feed: %d sample(s)", samples.size)
        if self._spectrum is None or samples.size < 2:
            return
        stereo = samples[:samples.size // 2 * 2].reshape(-1, 2)
        self._spectrum.feed(stereo.mean(axis=1, dtype=np.float64))

    def _bass(self) -> float:
        bass = self._spectrum.bass if self._spectrum is not None else 0.0
        frame_log.debug("LedBars._bass: %.2f", bass)
        return bass

    def _paint(self, painter: Any) -> None:
        """Each band's cells, bottom up: unlit, lit, and its cap."""
        if self._spectrum is None:
            frame_log.debug("LedBars._paint: no analyzer")
            return
        from PySide6.QtGui import QColor
        bars, cell, gap = self._bars, self._cell, self._gap
        width = max(1, (self._w - gap * (bars - 1)) // bars)
        rows = max(1, self._h // cell)
        # The bars as wide as they come, centred: the remainder split.
        left = (self._w - (width * bars + gap * (bars - 1))) // 2
        lit = self._color
        cap = QColor(lit)
        cap.setAlphaF(_CAP_ALPHA)
        dark = QColor(lit)
        dark.setAlphaF(self._unlit)
        on = np.rint(self._spectrum.heights * rows).astype(int)
        top = np.minimum(rows - 1, np.rint(self._spectrum.peaks * rows).astype(int))
        for band in range(bars):
            x = left + band * (width + gap)
            for row in range(rows):
                if row < on[band]:
                    color = lit
                elif row == top[band] > on[band]:     # left behind: it hangs
                    color = cap
                elif self._unlit > 0:
                    color = dark
                else:
                    continue
                y = self._h - (row + 1) * cell
                painter.fillRect(x, y, width, cell - _ROW_GAP, color)
        frame_log.debug("LedBars._paint: %d bar(s) x %d row(s), %d lit",
                        bars, rows, int(on.sum()))

    def close(self) -> None:
        log.info("LedBars.close")
        super().close()
        self._spectrum = None
