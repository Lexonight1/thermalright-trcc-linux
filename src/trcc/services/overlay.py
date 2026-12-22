"""OverlayService — text/metric overlays composited on a background.

Overlay rendering takes:
  * the base image (background.png from a Theme, already loaded)
  * a sensor reading dict
  * element layout from the theme's config.json

and returns a composite surface ready for orientation + encode.
Uses the Renderer port exclusively; knows nothing about Qt directly.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..core.errors import ThemeError
from ..core.logs import per_frame, recurring_warning
from ..core.models import (
    OVERLAY_DEFAULT_COLOR,
    OVERLAY_DEFAULT_SIZE,
    OverlayElement,
    ThemeDir,
    element_family,
    implied_unit,
    percent_only,
)
from ..core.ports import Renderer
from . import _dc as Dc
from ._clock import clock_text

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)



# Unit suffixes stripped off a metric value before drawing — the Windows app
# (TRCC.cs) removes ℃/℉/MHz/%/RPM from every sensor value and draws the bare
# integer, because the unit glyph is baked into the theme artwork, not the
# overlay.  Longest-first so " MHz" is removed before a bare "MHz" fragment.
_METRIC_UNITS = ("°C", "°F", "℃", "℉", " MHz", "MHz", " RPM", "RPM", "%")


def _strip_metric_unit(text: str) -> str:
    """Return ``text`` with any trailing metric unit removed (bare number)."""
    frame_log.debug("_strip_metric_unit: text=%s", text)
    for unit in _METRIC_UNITS:
        text = text.replace(unit, "")
    return text.strip()


def metric_text(element: Mapping[str, Any], sensors: Mapping[str, float],
                temp_unit: str = "C",
                units: Mapping[str, str] | None = None) -> str | None:
    """The text a metric element shows, or None when nothing reads it.

    The ONE rule for it, shared by the panel render and the gui's overlay
    grid tile (#301): the reading by sensor id, a duty-only GPU fan as "%"
    (never "RPM", #145), the °C glyph swapped when the user picked °F (the
    value is already converted upstream by ``personalize_readings`` -- for a
    ``:temp`` id alone, so only its glyph is swapped), and the unit stripped
    when the element hides it (the unit is in the theme art).  ``{unit}`` in
    the format is the one the reading has now: *units*' (a module's choice),
    else what its id implies.
    """
    metric_id = str(element.get("metric", ""))
    value: float | None = sensors.get(metric_id)
    fmt = str(element.get("format", "{value}"))
    if value is None and (value := percent_only(sensors, metric_id)) is not None:
        fmt = fmt.replace(" RPM", "%").replace("RPM", "%")
    if value is None:
        frame_log.debug("metric_text: %s has no reading", metric_id)
        return None
    show_unit = bool(element.get("show_unit", True))
    unit = (units or {}).get(metric_id) or implied_unit(metric_id)
    text = fmt.format(value=value, unit=unit if show_unit else "")
    # ``show_unit`` mirrors the Windows unit-switch (myModeSub == 1): when set
    # the unit glyph (°C / % / MHz / RPM) follows the number; otherwise the
    # bare number, because the unit is baked into the theme art (#150/#203).
    if not show_unit:
        text = _strip_metric_unit(text)
    elif temp_unit.upper() == "F" and metric_id.endswith(":temp"):
        text = text.replace("°C", "°F").replace("℃", "℉")
    frame_log.debug("metric_text: %s -> %r", metric_id, text)
    return text


def resolve_overlay_elements(
    theme_config: dict[str, Any],
    user_elements: list[OverlayElement] | None,
) -> list[dict[str, Any]]:
    """The device's overlay layout — its WORKING layer, or the theme's.

    The C# keeps ONE array (``UCXiTongXianShiSubArray``, 2.1.6 FormCZTV.cs):
    a theme load or a mask apply reads straight into it, the editor shows it,
    the renderer draws it, the save writes it back.  The cutover split that
    into three stored sources — user edits, an applied mask's layout, the
    theme's bundled elements — and STACKED them at render time, so every
    element drew twice.  That was corrected to a precedence, and the
    precedence is now gone too: ``LoadTheme`` / ``ApplyMask`` / ``SaveTheme``
    ADOPT their source into the working layer, so there is only ever one.

    * ``user_elements`` — the working layer — is the answer whenever it
      exists.  ``None`` means the device has none of its own; ``[]`` means it
      has one and the user emptied it, which draws nothing.  Collapsing those
      two is what made a deleted last element reappear (#276).
    * ``theme_config["elements"]`` is the fallback for a null layer.  It is
      the net under the config schema v1→v2 migration: an upgrading user's
      layer reads as ``None`` until the first reconnect seeds it.  Strictly it
      cannot fire — ``app.active_themes`` is written only by ``LoadTheme``,
      which seeds the layer a few lines later, so "a theme to fall back to"
      and "a null layer" cannot both be true — but a blank overlay is the
      wrong thing to be wrong about, and one branch is a cheap net.

    Returns flat dicts (``OverlayElement.to_dict`` shape, which the theme's
    own elements already use) so every consumer — render, the DC writer,
    theme save/export — shares one definition of "what is on screen".
    """
    # The name and the counts, not the whole theme config: that dict carries
    # every element verbatim, so this line was 2,641 bytes per render.  What a
    # reader needs is which layer won and how many elements it has, and
    # ``_build_overlay`` already reports the winner beside this.
    frame_log.debug("resolve_overlay_elements: theme=%r theme_elements=%d "
              "user_elements=%s", theme_config.get("name"),
              len(theme_config.get("elements") or []),
              "none" if user_elements is None else len(user_elements))
    if user_elements is not None:
        return [e.to_dict() for e in user_elements]
    return list(theme_config.get("elements") or [])


def overlay_source(user_elements: list[OverlayElement] | None) -> str:
    """Name the layer ``resolve_overlay_elements`` returns for these inputs.

    The same precedence, reported instead of applied, so a log line, a
    Result field and a save manifest all name the winning layer identically
    rather than each restating the ternary.
    """
    source = "user" if user_elements is not None else "theme"
    frame_log.debug("overlay_source: %s", source)
    return source


def effective_overlay_layout(
    theme_config: dict[str, Any],
    user_elements: list[OverlayElement] | None,
) -> list[dict[str, Any]]:
    """The effective layout with every element addressable by ``id``.

    :func:`resolve_overlay_elements` answers what DRAWS — the renderer needs
    no ids and runs this per frame.  This answers what can be ADDRESSED:
    flash, select, edit.  The two differ because a theme's own elements come
    from a ``config1.dc`` parse and carry no ``id`` at all — every shipped
    theme is in that state — so a UI offering to highlight "element 3" had
    nothing to name it by, and the Command that looked the name up never
    matched it.  User and mask layers are :class:`OverlayElement` objects and
    always carry a real id, which is why the bug only ever showed on an
    untouched theme.

    Minted ids are POSITIONAL (``el_{i}``), never random: a caller resolves
    the layout, hands an id back in a Command, and that Command re-resolves
    through here — the two answers have to agree.
    ``OverlayElement.from_dict`` mints a uuid, which would differ on the
    second call.  A name a real id already owns is skipped, so a mint can
    never shadow a genuine element.
    """
    elements = resolve_overlay_elements(theme_config, user_elements)
    taken = {str(e["id"]) for e in elements if e.get("id")}
    out: list[dict[str, Any]] = []
    minted = 0
    for i, element in enumerate(elements):
        entry = dict(element)
        if not entry.get("id"):
            candidate = f"el_{i}"
            n = i
            while candidate in taken:
                n += 1
                candidate = f"el_{n}"
            entry["id"] = candidate
            taken.add(candidate)
            minted += 1
        out.append(entry)
    log.debug(
        "effective_overlay_layout: %d element(s), %d id(s) minted",
        len(out), minted,
    )
    return out


def _text_style(element: Mapping[str, Any]) -> dict[str, Any]:
    """How an element's text looks -- colour, size, weight, slant, family.

    Every kind draws its text with the same five, so they are read once, with
    the element defaults from ``core.models``.  They were read three times
    here (text, metric, clock), each with its own literal defaults.
    """
    style = {
        "color": str(element.get("color", OVERLAY_DEFAULT_COLOR)),
        "size": int(element.get("size", OVERLAY_DEFAULT_SIZE)),
        "bold": bool(element.get("bold", False)),
        "italic": bool(element.get("italic", False)),
        "family": element_family(element),
    }
    frame_log.debug("_text_style: %s", style)
    return style


class OverlayService:
    """Compose text/metric overlays onto a base surface."""

    def __init__(self, renderer: Renderer,
                 unsupported: Callable[[], frozenset[str]] = frozenset,
                 units: Callable[[], Mapping[str, str]] = dict) -> None:
        log.debug("__init__: renderer=%s", renderer)
        self._r = renderer
        # Quantities NO backend on this host can read — ``SensorEnumerator.
        # unsupported()``, which is STATIC, so it is injected once rather than
        # threaded through six signatures alongside every tick's readings.
        # Without it a missing metric warns identically whether the host has
        # no such sensor at all or this tick's read came back empty, and those
        # are different diagnoses with different replies to a reporter.
        #
        # Injected as a CALLABLE, asked only when a metric comes back blank:
        # answering it builds the sensor stack, and taking the set at
        # construction built it for every App -- a ``trcc kill`` included,
        # which on a Windows install spawned LibreHardwareMonitor and waited
        # for it.
        self._unsupported = unsupported
        #: The unit each module reading has now (``SensorEnumerator.units``),
        #: injected the same way; the scene's cache key asks it too.
        self.units = units

    @classmethod
    def render_dc_standalone(
        cls,
        *,
        renderer: Renderer,
        dc_path: Path,
        width: int,
        height: int,
        sensors: dict[str, float] | None = None,
        clock: dict[str, str] | None = None,
        temp_unit: str = "C",
    ) -> tuple[Any, int, dict[str, Any]]:
        """Render a DC config standalone — solid-black background.

        For CLI/API ``overlay`` previews of a DC file without disturbing
        an active device.  Reads ``config1.dc`` (or the directory's
        sibling file), creates a fresh black ``width × height`` surface,
        composites every parsed element onto it.

        Returns ``(image, element_count, parsed_dc)`` — the parsed DC
        dict is handed back so callers can inspect rotation /
        background_display / mask_position without re-parsing.

        ``sensors`` defaults to empty (metric elements render their
        format string with ``0.0``); ``clock`` defaults to ``None``
        (clock elements skipped — same behaviour as ``render`` when
        clock is missing).
        """
        dc_file = ThemeDir(dc_path).dc if dc_path.is_dir() else dc_path
        parsed = Dc.File(dc_file).read()
        config: dict[str, Any] = {
            "overlay_enabled": True,
            "elements": parsed.get("elements", []),
        }
        base = renderer.create_surface(width, height, color=(0, 0, 0))
        image = cls(renderer).render(
            base, config,
            sensors=sensors or {},
            clock=clock,
            temp_unit=temp_unit,
        )
        log.info(
            "render_dc_standalone: %s -> %dx%d, %d element(s)",
            dc_file, width, height, len(config["elements"]),
        )
        return image, len(config["elements"]), parsed

    @staticmethod
    def calculate_mask_position(
        mask_dir: Path,
        mask_size: tuple[int, int],
        lcd_size: tuple[int, int],
    ) -> tuple[int, int]:
        """Top-left position for a mask on the LCD canvas.

        Direct port of legacy ``OverlayService.calculate_mask_position``:

          * Full-size mask (>= LCD in both dims) -> ``(0, 0)``
          * Sub-screen mask without a usable DC entry -> centered
          * Sub-screen mask with ``mask_position`` in its sibling
            ``config1.dc`` -> top-left from C# (XvalMB - W/2, YvalMB - H/2)
        """
        log.info("calculate_mask_position: mask_dir=%s mask_size=%s lcd_size=%s",
                 mask_dir, mask_size, lcd_size)
        mask_w, mask_h = mask_size
        lcd_w, lcd_h = lcd_size
        if mask_w >= lcd_w and mask_h >= lcd_h:
            return (0, 0)
        centered = ((lcd_w - mask_w) // 2, (lcd_h - mask_h) // 2)
        dc_path = ThemeDir(mask_dir).dc
        if not dc_path.is_file():
            return centered
        try:
            cfg = Dc.File(dc_path).read()
        except ThemeError as e:
            log.warning(
                "calculate_mask_position: %s unreadable (%s); centering",
                dc_path, e,
            )
            return centered
        if not cfg.get("mask_visible"):
            return centered
        pos = cfg.get("mask_position")
        if not isinstance(pos, (list, tuple)) or len(pos) != 2:
            return centered
        try:
            cx, cy = int(pos[0]), int(pos[1])
        except (TypeError, ValueError):
            return centered
        if (cx, cy) == (0, 0):
            # Never the vendor's: 0 of 1704 shipped DCs with a visible mask
            # store it (2026-09-30).  It is what our user-mask writer left until
            # then, unset; read it as the C#'s upload default, the mask's own
            # centre (FormCZTV.cs:5821), so masks uploaded before the fix land
            # at the top-left instead of a quarter of them on the panel.
            log.info("calculate_mask_position: %s stores centre (0, 0) — "
                     "the unset default, placing at the top-left", mask_dir)
            return (0, 0)
        # DC stores CENTER coords; render at top-left = center - size/2.
        return (cx - mask_w // 2, cy - mask_h // 2)

    def render(
        self,
        base: Any,
        config: dict[str, Any],
        sensors: dict[str, float],
        clock: dict[str, str] | None = None,
        *,
        temp_unit: str = "C",
    ) -> Any:
        """Render every overlay element from *config* onto *base*.

        config shape (TRCC theme config.json):
            {
              "overlay_enabled": bool,
              "elements": [
                { "type": "text", "x": int, "y": int, "text": str,
                  "color": "#ffffff", "size": int, "bold": bool, "italic": bool },
                { "type": "metric", "x": int, "y": int, "metric": "cpu_temp",
                  "format": "{value:.0f}°C", "color": "#ffffff", "size": int },
                { "type": "clock", "x": int, "y": int,
                  "source": "time" | "weekday" | "date",
                  "color": "#ffffff", "size": int },
                ...
              ]
            }

        ``config["elements"]`` is the ONE effective overlay layout the
        caller has already resolved (see ``resolve_overlay_elements``):
        exactly one source — the user's live edits, an applied mask, or the
        theme's bundled elements — REPLACES the others.  There is
        deliberately no separate user layer here; rendering theme + user as
        two stacked passes is what drew every edited element twice.

        ``clock`` is ``services._clock.compute_clock``'s ``{"now": <the
        frame's minute>, "weekday": ...}``; each time/date element draws that
        moment in its own pattern.  When ``None``, clock elements are skipped
        (e.g. test fixtures that don't care).

        ``temp_unit`` is "C" (default) or "F".  When "F",
        ``_draw_metric`` converts any temperature value
        (``metric_id.endswith(':temp')`` OR format-string contains
        ``°C``) from Celsius to Fahrenheit and swaps the unit symbol
        in the formatted output.  Sensor sources always deliver °C;
        the renderer is the single conversion site (SRP).
        """
        if not config.get("overlay_enabled", True):
            log.debug("render: overlay_enabled=False — returning base unchanged")
            return base

        # Start from a copy of the base surface
        width, height = self._r.surface_size(base)
        overlay = self._r.create_surface(width, height)

        elements: list[dict[str, Any]] = config.get("elements", [])
        clock_keys = list(clock.keys()) if clock else []
        frame_log.debug(
            "render: %dx%d, elements=%d, sensors=%d, clock_sources=%s, "
            "temp_unit=%s",
            width, height, len(elements),
            len(sensors), clock_keys, temp_unit,
        )
        for idx, element in enumerate(elements):
            self._draw_element(overlay, element, sensors, clock or {},
                               source=f"element[{idx}]", temp_unit=temp_unit)

        return self._r.composite(base, overlay, position=(0, 0))

    # ── per-element dispatch ──────────────────────────────────────────

    def _draw_element(
        self,
        surface: Any,
        element: dict[str, Any],
        sensors: dict[str, float],
        clock: dict[str, str],
        *,
        source: str = "?",
        temp_unit: str = "C",
    ) -> None:
        kind = element.get("type")
        if kind == "text":
            self._draw_text(surface, element, source=source)
        elif kind == "metric":
            self._draw_metric(
                surface, element, sensors,
                source=source, temp_unit=temp_unit,
            )
        elif kind == "clock":
            self._draw_clock(surface, element, clock, source=source)
        elif kind == "module":
            # A live picture: drawn every frame by DisplayService, never into
            # this cached layer, which would keep its first frame (#328).
            frame_log.debug("draw_element %s: module %s drawn live, not here",
                            source, element.get("ref"))
        else:
            log.warning("draw_element %s: unknown type %r — skipping (element=%r)",
                        source, kind, element)

    def _draw_text(
        self, surface: Any, element: dict[str, Any], *, source: str = "?",
    ) -> None:
        text = str(element.get("text", ""))
        if not text:
            log.debug("draw_text %s: empty text — skipping", source)
            return
        x = int(element.get("x", 0))
        y = int(element.get("y", 0))
        frame_log.debug("draw_text %s: %r at (%d, %d)", source, text, x, y)
        self._r.draw_text(
            surface,
            x=x, y=y, text=text,
            **_text_style(element),
        )

    def _draw_metric(
        self,
        surface: Any,
        element: dict[str, Any],
        sensors: dict[str, float],
        *,
        source: str = "?",
        temp_unit: str = "C",
    ) -> None:
        metric_id = str(element.get("metric", ""))
        text = metric_text(element, sensors, temp_unit, self.units())
        if text is None:
            # Both branches run on every frame for as long as the element is
            # blank, so each warns once per element and metric; the repeats go
            # per-frame.  As plain WARNINGs they were 41% of a steady Windows
            # log (2026-10-20) and rotated the startup lines out of the report.
            if metric_id in self._unsupported():
                # Not a fault and not a slow tick: nothing on this host reads
                # it, and it never will.  Saying so stops a reporter (and me)
                # hunting a transient that cannot happen.
                recurring_warning(
                    log,
                    "draw_metric %s: metric %r is UNSUPPORTED on this host — "
                    "no backend reads it, so this element will always be "
                    "blank (not a transient miss)",
                    source, metric_id,
                )
            else:
                # Not on the unsupported list means a backend here COULD
                # supply it -- not that one is: HWiNFO or LHM not running, or
                # a CPU with no TjMax, reads nothing and still leaves the key
                # off that static list.  The sample keys catch a typo'd id.
                recurring_warning(
                    log,
                    "draw_metric %s: metric %r has no reading — skipping (not "
                    "on the unsupported list, so a backend here may supply it "
                    "once it answers; readings this tick: %d, sample keys=%s)",
                    source, metric_id, len(sensors),
                    list(sensors.keys())[:5],
                    key=f"draw_metric {source} {metric_id} no reading",
                )
            return
        x = int(element.get("x", 0))
        y = int(element.get("y", 0))
        frame_log.debug("draw_metric %s: %s=%s at (%d, %d)",
                  source, metric_id, text, x, y)
        self._r.draw_text(
            surface,
            x=x, y=y, text=text,
            **_text_style(element),
        )

    def _draw_clock(
        self,
        surface: Any,
        element: dict[str, Any],
        clock: dict[str, str],
        *,
        source: str = "?",
    ) -> None:
        clock_source = str(element.get("source", ""))
        # The element's OWN pattern, as the C# draws each element's text from
        # its own myModeSub (UCScreenImage.cs:1130).  There is no global
        # format: a theme shows the format its elements were saved with.
        text = clock_text(clock_source, str(element.get("format", "")), clock)
        if not text:
            log.warning(
                "draw_clock %s: source %r unresolved — skipping "
                "(clock dict keys: %s)",
                source, clock_source, list(clock.keys()),
            )
            return
        x = int(element.get("x", 0))
        y = int(element.get("y", 0))
        frame_log.debug("draw_clock %s: %s=%r at (%d, %d)",
                  source, clock_source, text, x, y)
        self._r.draw_text(
            surface,
            x=x, y=y, text=text,
            **_text_style(element),
        )
