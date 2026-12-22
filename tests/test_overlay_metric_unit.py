"""A metric's unit is drawn or hidden per-element via ``show_unit``.

The Windows unit-switch (``button0`` → ``myModeSub``) decides, per element,
whether the unit glyph is appended to the number: ``myModeSub == 1`` draws
"42°C", otherwise the bare "42" (the unit is baked into the theme art, and
drawing it again double-prints — #150/#203).  89% of shipped masks show the
unit; the 001-series (baked glyph) hide it.  ``show_unit`` carries that choice
through every theme source (DC parse, cached trcc.json, user, cloud), and the
global temperature unit (C/F) swaps the °C glyph when the unit is shown.
"""
from __future__ import annotations

from typing import Any

import pytest
from test_overlay_clock import _DrawRecorder  # the draw_text-capturing renderer

from trcc.services.overlay import OverlayService, _strip_metric_unit, metric_text
from trcc.ui.presentation.overlay_serialization import (
    OverlayElementConfig,
    OverlayMode,
    tile_reading,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("42°C", "42"),
        ("42°F", "42"),
        ("42℃", "42"),
        ("42℉", "42"),
        ("801 MHz", "801"),
        ("801MHz", "801"),
        ("13%", "13"),
        ("1200 RPM", "1200"),
        ("42", "42"),          # already bare — unchanged
        ("", ""),
    ],
)
def test_strip_metric_unit(raw: str, expected: str) -> None:
    assert _strip_metric_unit(raw) == expected


def _config(elements: list[dict[str, Any]]) -> dict[str, Any]:
    return {"overlay_enabled": True, "elements": elements}


def _render(element: dict[str, Any], sensors: dict[str, float], **kw: Any) -> _DrawRecorder:
    rec = _DrawRecorder()
    service = OverlayService(rec)
    base = rec.create_surface(854, 480)
    service.render(base, _config([element]), sensors=sensors, clock={}, **kw)
    return rec


def test_show_unit_true_draws_the_unit() -> None:
    """A metric with ``show_unit`` draws number + unit (the 89% majority)."""
    rec = _render(
        {"type": "metric", "metric": "cpu:temp", "format": "{value:.0f}°C",
         "show_unit": True, "x": 130, "y": 370, "color": "#ffffff", "size": 36},
        {"cpu:temp": 42.0},
    )
    assert rec.drawn == [(130, 370, "42°C", "#ffffff", 36, False, False)]


def test_show_unit_false_draws_bare_number() -> None:
    """The 001-series masks bake the glyph into the art → bare number."""
    rec = _render(
        {"type": "metric", "metric": "cpu:temp", "format": "{value:.0f}°C",
         "show_unit": False, "x": 130, "y": 370, "color": "#ffffff", "size": 36},
        {"cpu:temp": 42.0},
    )
    assert rec.drawn == [(130, 370, "42", "#ffffff", 36, False, False)]


def test_show_unit_defaults_to_true_when_absent() -> None:
    """A metric dict with no ``show_unit`` shows the unit (majority default)."""
    rec = _render(
        {"type": "metric", "metric": "cpu:freq", "format": "{value:.0f} MHz",
         "x": 660, "y": 370, "color": "#ffffff", "size": 27},
        {"cpu:freq": 801.0},
    )
    assert rec.drawn[0][2] == "801 MHz"


def test_shown_temp_unit_swaps_glyph_for_fahrenheit() -> None:
    """With the global unit F and the unit shown, the °C glyph becomes °F."""
    rec = _render(
        {"type": "metric", "metric": "cpu:temp", "format": "{value:.0f}°C",
         "show_unit": True, "x": 130, "y": 370, "color": "#ffffff", "size": 36},
        {"cpu:temp": 107.0},   # already-Fahrenheit value from upstream
        temp_unit="F",
    )
    assert rec.drawn[0][2] == "107°F"


def test_hidden_unit_ignores_temp_unit() -> None:
    """A bare-number element stays bare regardless of the global unit."""
    rec = _render(
        {"type": "metric", "metric": "cpu:temp", "format": "{value:.0f}°C",
         "show_unit": False, "x": 130, "y": 370, "color": "#ffffff", "size": 36},
        {"cpu:temp": 107.0},
        temp_unit="F",
    )
    assert rec.drawn[0][2] == "107"


# ── A unit the module chose (``{unit}``) ───────────────────────────────


@pytest.mark.parametrize(("metric", "fmt", "show_unit", "text"), [
    ("weather:outside", "{value:.0f}{unit}", True, "-11°C"),    # its choice, not F
    ("weather:outside", "{value:.0f}{unit}", False, "-11"),
    ("weather:outside", "{value:.0f}°", True, "-11°"),          # as it always was
    ("cpu:temp", "{value:.0f}{unit}", True, "107°F"),           # TRCC's unit
    ("fan:cpu:percent", "{value:.0f}{unit}", True, "30%"),
])
def test_the_unit_in_the_text_is_the_readings_own(
        metric: str, fmt: str, show_unit: bool, text: str) -> None:
    """MUTATION CHECK: drop the ``:temp`` test from the glyph swap."""
    drawn = metric_text(
        {"metric": metric, "format": fmt, "show_unit": show_unit},
        {"weather:outside": -11.0, "cpu:temp": 107.0, "fan:cpu:percent": 30.0},
        "F", {"weather:outside": "°C"})
    assert drawn == text


def test_the_layout_tile_shows_the_modules_unit() -> None:
    """MUTATION CHECK: drop ``units`` from ``tile_reading``'s call."""
    tile = OverlayElementConfig(mode=OverlayMode.HARDWARE, metric="weather:outside")
    readings = {"weather:outside": -11.0}
    assert [tile_reading(tile, readings, "F", {"weather:outside": unit})
            for unit in ("°C", "°F")] == [("-11", "°C"), ("-11", "°F")]


# ── GPUFAN with a duty percent only (#145) ─────────────────────────────


def _fan_element(show_unit: bool) -> dict[str, Any]:
    return {"type": "metric", "metric": "fan:gpu", "format": "{value:.0f} RPM",
            "show_unit": show_unit, "x": 10, "y": 20, "color": "#ffffff", "size": 20}


@pytest.mark.parametrize(("sensors", "show_unit", "text"), [
    ({"fan:gpu": 999.0}, True, "999 RPM"),
    ({"fan:gpu:percent": 30.0}, True, "30%"),       # never "30 RPM"
    ({"fan:gpu:percent": 30.0}, False, "30"),
])
def test_gpu_fan_draws_the_unit_its_reading_has(
        sensors: dict[str, float], show_unit: bool, text: str) -> None:
    rec = _render(_fan_element(show_unit), sensors)
    assert rec.drawn == [(10, 20, text, "#ffffff", 20, False, False)]


def test_gpu_fan_with_no_reading_draws_nothing() -> None:
    assert _render(_fan_element(True), {"cpu:temp": 40.0}).drawn == []
