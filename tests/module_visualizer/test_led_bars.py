"""LED Bars (Sifrik's design, #328): stacked cells lit from the bottom, a
dimmer cap hanging where the band's high mark reached -- painted on a
transparent frame, so a theme shows through between the cells.

Drawn at 64x60 with 4 bars, 6 px cells and a 2 px gap: each bar is 14 px
wide, the first starts at x=1, and the 10 rows run up from y=54.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import numpy as np

from trcc.core.models import SOUND_RATE, RawFrame
from trcc.modules.visualizer.adapters._base import VISUALS
from trcc.modules.visualizer.adapters.led_bars import LedBars
from trcc.modules.visualizer.adapters.spikes import SpikeCircle
from trcc.modules.visualizer.core.models import VISUAL_FPS, VisualSpec

_W, _H, _ROWS = 64, 60, 10
_SMALL = {"bars": 4.0, "cell": 6.0, "gap": 2.0}
#: x inside bar 0 (lit by a low tone) and bar 3 (the highs, never reached).
_LOW_X, _HIGH_X = 8, 56
_FRAME = SOUND_RATE // VISUAL_FPS


def _pcm(mono: np.ndarray) -> bytes:
    """Mono samples as the visual hears them: stereo float32."""
    return np.repeat(mono, 2).astype("<f4").tobytes()


def _tone(hz: float, frames: int = 6) -> bytes:
    t = np.arange(_FRAME * frames) / SOUND_RATE
    return _pcm(0.8 * np.sin(2 * np.pi * hz * t))


def _bars(**settings: float) -> LedBars:
    bars = LedBars()
    bars.open(VisualSpec(kind="trcc-led-bars", width=_W, height=_H,
                         settings={**_SMALL, **settings}))
    return bars


def _rgba(frame: RawFrame) -> np.ndarray:
    assert frame.has_alpha, "LED Bars paints a transparent frame"
    return np.frombuffer(frame.data, np.uint8).reshape(frame.height, frame.width, 4)


def _row_y(row: int) -> int:
    """A y inside cell *row*, counted from the bottom."""
    return _H - (row + 1) * 6 + 2


def test_it_is_a_registered_visual_with_its_sliders() -> None:
    assert VISUALS["trcc-led-bars"] is LedBars
    assert [a.name for a in LedBars.INFO.adjustments] == [
        "bars", "cell", "gap", "unlit", "tint", "colour"]


def test_silence_paints_nothing_at_all() -> None:
    """Every pixel transparent: placed in a theme, the theme is all that shows."""
    bars = _bars()
    bars.feed(_pcm(np.zeros(_FRAME)))
    assert int(_rgba(bars.render())[..., 3].max()) == 0


def test_a_low_tone_lights_its_bar_in_the_colour() -> None:
    """MUTATION CHECK: drop the colour slider and the cell is not green."""
    bars = _bars()
    bars.feed(_tone(80))
    px = _rgba(bars.render())
    assert tuple(px[_row_y(0), _LOW_X]) == (0, 255, 0, 255)
    assert int(px[:, _HIGH_X, 3].max()) == 0          # the highs stay dark
    assert int(px[_H - 1, _LOW_X, 3]) == 0            # the 1 px between rows


def test_a_cap_hangs_dimmer_above_a_falling_bar() -> None:
    """Sound stops: the bar goes out steadily while its cap stays where it
    reached -- drawn at Sifrik's 150 of 255, with nothing between them.
    MUTATION CHECK: draw the cap at full alpha, or count the rows from the
    top (a full bar looks the same either way; a falling one does not)."""
    bars = _bars()
    bars.feed(_tone(80))
    bars.feed(_pcm(np.zeros(8192)))                   # 0.19 s: under HOLD
    spectrum = cast(Any, bars)._spectrum
    on = int(np.rint(spectrum.heights[0] * _ROWS))
    top = min(_ROWS - 1, int(np.rint(spectrum.peaks[0] * _ROWS)))
    assert top > on + 1, "the bar fell below its cap"
    px = _rgba(bars.render())
    assert tuple(px[_row_y(0), _LOW_X]) == (0, 255, 0, 255)   # lit from the bottom
    assert tuple(px[_row_y(top), _LOW_X]) == (0, 255, 0, 150)
    assert int(px[_row_y(top - 1), _LOW_X, 3]) == 0


def test_unlit_cells_show_only_when_asked() -> None:
    bars = _bars(unlit=0.4)
    bars.feed(_pcm(np.zeros(_FRAME)))
    alpha = _rgba(bars.render())[_row_y(5), _HIGH_X, 3]
    assert int(alpha) == round(0.4 * 255)


def test_the_other_painted_visuals_stay_opaque() -> None:
    """Transparency is LED Bars' choice, not the base's: a visual that never
    asked for it still sends RGB24."""
    spikes = SpikeCircle()
    spikes.open(VisualSpec(kind="trcc-spikes", width=_W, height=_H))
    frame = spikes.render()
    assert len(frame.data) == _W * _H * 3


def _png_of(frame: RawFrame) -> Any:
    """*frame* through the App's module-frame PNG encoder, decoded."""
    from PySide6.QtGui import QImage

    from trcc.adapters.render.qt import QtRenderer
    from trcc.services.module_resources import ModuleResources

    resources = ModuleResources(cast(Any, SimpleNamespace(renderer=QtRenderer())))
    return QImage.fromData(resources.encode_png(frame))


def test_the_module_frame_png_keeps_an_rgba_frames_pixels() -> None:
    """The App's PNG of a module's frame read every frame as RGB24: an RGBA
    one's rows came out a third too short and every pixel opaque.  One red
    corner on a clear frame tells the two readings apart.
    MUTATION CHECK: ``encode_png`` back to ``from_raw_rgb24``."""
    red, clear = bytes([255, 0, 0, 255]), bytes([0, 0, 0, 0])
    image = _png_of(RawFrame(data=red + clear * 14, width=5, height=3))
    assert (image.width(), image.height()) == (5, 3)
    assert image.pixelColor(0, 0).getRgb() == (255, 0, 0, 255)
    assert image.pixelColor(4, 2).alpha() == 0


def test_the_module_frame_png_still_reads_rgb24() -> None:
    image = _png_of(RawFrame(data=bytes([0, 0, 255]) * 15, width=5, height=3))
    assert image.pixelColor(4, 2).getRgb() == (0, 0, 255, 255)
