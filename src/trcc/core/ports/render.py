"""Renderer — pixel operations (PySide6 on all OSes today)."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._frames import pad_rows
from ..logs import per_frame

if TYPE_CHECKING:
    from ..models import RawFrame, RenderContent
    from ..protocol import DeviceProfile

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# =========================================================================
# Renderer — pixel operations (PySide6 on all OSes today)
# =========================================================================


class Renderer(ABC):
    """Rendering backend.  Concrete: QtRenderer (adapters/render/qt.py)."""

    # ── Surfaces ──────────────────────────────────────────────────────
    @abstractmethod
    def create_surface(self, width: int, height: int,
                       color: tuple[int, ...] | None = None) -> Any: ...

    @abstractmethod
    def open_image(self, path: Path) -> Any: ...

    @abstractmethod
    def surface_size(self, surface: Any) -> tuple[int, int]: ...

    # ── Compositing ───────────────────────────────────────────────────
    @abstractmethod
    def composite(self, base: Any, overlay: Any,
                  position: tuple[int, int],
                  mask: Any | None = None) -> Any: ...

    @abstractmethod
    def resize(self, surface: Any, width: int, height: int) -> Any: ...

    @abstractmethod
    def rotate(self, surface: Any, degrees: int) -> Any: ...

    # ── Adjustments ───────────────────────────────────────────────────
    @abstractmethod
    def apply_brightness(self, surface: Any, percent: int) -> Any: ...

    # ── Text ──────────────────────────────────────────────────────────
    # NOTE: (x, y) is the text CENTER, not top-left.  Matches TRCC 2.1.6
    # (``UCScreenImage.cs:1137`` and ``:1544``), where every overlay element
    # is drawn into ``RectangleF(myX - w/2, myY - h/2, w, h)``.  Re-verified
    # against 2.1.6 on 2026-08-19; the previous citation pointed at the
    # wiped single-file 2.0.3 extraction and could not be checked.
    # DC files store element coordinates as centers; the renderer is
    # the only layer that knows font metrics, so the center-to-baseline
    # math lives here, not in OverlayService.
    @abstractmethod
    def draw_text(self, surface: Any, x: int, y: int, text: str,
                  color: str, size: int, bold: bool = False,
                  italic: bool = False, family: str = "") -> None: ...

    def fill_rect(self, surface: Any, x: int, y: int, width: int, height: int,
                  color: tuple[int, int, int, int]) -> Any:
        """Draw an RGBA rectangle onto *surface*; returns the result.

        **Concrete, and built only from primitives every Renderer already
        implements** — ``create_surface`` makes the patch, ``composite`` lays
        it over with alpha.  Adding this as an ABSTRACT method instead broke
        every implementation at once: nine test doubles subclass this port and
        none could be instantiated, 553 tests failed, and the cost of a new
        primitive landed on files that have nothing to do with drawing.

        It returns the surface because the default cannot mutate in place —
        ``composite`` yields a new one.  A backend with a real painter should
        OVERRIDE this, mutate, and return the same object: the default copies
        the whole frame per call, which is fine for a one-shot and wrong for a
        16-bar meter at 7 fps.  ``QtRenderer`` does exactly that.
        """
        frame_log.debug("fill_rect: (%d,%d) %dx%d rgba=%s (default: compose)",
                        x, y, width, height, color)
        patch = self.create_surface(width, height, color=color)
        return self.composite(surface, patch, position=(x, y))

    def draw_spectrum(self, surface: Any,
                      levels: Sequence[float]) -> Any:
        """Paint an audio spectrum analyser across the bottom of *surface*.

        Concrete on the port, deliberately: the layout and the colour ramp
        are the SAME picture on every backend, so only the rectangle fill is
        abstract.  A new Renderer inherits the visualiser by implementing
        :meth:`fill_rect` and nothing else.

        It lived in ``ui/gui``'s screencast tick as a ``QPainter`` block, so
        the bars existed for exactly one of the four faces — the CLI, the API
        and qtgui asked for ``audio=True``, the flag was persisted in
        ``screencast_region``, and nothing ever drew them.  Moving it here is
        what makes the flag mean the same thing everywhere.

        *levels* are per-band magnitudes in [0, 1] from
        ``AudioCapture.get_spectrum()``; an empty sequence draws nothing,
        which is what "no ``sounddevice`` installed" looks like.

        Geometry is the ported original: bars fill the bottom quarter,
        centred, 2 px apart, green through yellow to red with the level, at
        alpha 200 so the picture underneath still reads.
        """
        if not len(levels):
            frame_log.debug("draw_spectrum: no bands — nothing to draw")
            return surface
        width, height = self.surface_size(surface)
        bar_area = int(height * 0.25)
        gap = 2
        count = len(levels)
        bar_w = max(1, (width - gap * (count + 1)) // count)
        x0 = (width - (bar_w + gap) * count) // 2
        frame_log.debug("draw_spectrum: %d bands, bar=%dpx, area=%dpx",
                        count, bar_w, bar_area)
        for i, level in enumerate(levels):
            clamped = 0.0 if level < 0.0 else 1.0 if level > 1.0 else float(level)
            bar_h = max(1, int(clamped * bar_area))
            # Green (quiet) -> yellow (half) -> red (loud).
            # Alpha 200 (78%) so the picture underneath still reads through.
            rgba: tuple[int, int, int, int] = (
                (int(clamped * 2 * 255), 255, 0, 200) if clamped < 0.5
                else (255, int((1 - clamped) * 2 * 255), 0, 200)
            )
            surface = self.fill_rect(
                surface, x0 + i * (bar_w + gap), height - bar_h,
                bar_w, bar_h, rgba)
        return surface

    # ── Encoding ──────────────────────────────────────────────────────
    @abstractmethod
    def encode_rgb565(self, surface: Any, byte_order: str = ">") -> bytes: ...

    @abstractmethod
    def encode_jpeg(self, surface: Any, quality: int = 95,
                    max_size: int = 0) -> bytes: ...

    def encode_png(self, surface: Any) -> bytes:
        """Encode the surface as PNG bytes.

        Used by ``GET /devices/{key}/display/preview`` to return a
        dashboard-friendly frame snapshot.  Lossless so screenshots
        + overlay text stay legible, unlike ``encode_jpeg``.

        Non-abstract — concrete Renderers (only QtRenderer in next/
        today) override; the default raises so test fakes that don't
        exercise the preview path stay minimal.
        """
        log.debug("encode_png: surface=%s", surface)
        del surface
        raise NotImplementedError("encode_png not implemented on this Renderer")

    def raw_argb32(self, surface: Any) -> tuple[bytes, int, int, int]:
        """The surface's pixels as ARGB32 (``bytes, width, height, stride``).

        No encode: the frame a window on the same machine shows is these
        bytes, copied through shared memory (``trcc.frame_share``).
        Non-abstract, like :meth:`get_pixels_rgb` -- a renderer without it
        leaves windows on the JPEG path.
        """
        log.debug("raw_argb32: surface=%s", surface)
        del surface
        raise NotImplementedError("raw_argb32 not implemented on this Renderer")

    def get_pixels_rgb(
        self, surface: Any, cols: int, rows: int,
    ) -> list[list[tuple[int, int, int]]]:
        """Sample the surface into a ``rows × cols`` RGB grid.

        Used by ANSI terminal previews (``trcc display test-lcd``) and
        the future "screen LED" feature (sample LCD content → LED
        zone colors).  The grid is row-major: ``out[y][x]`` is the
        ``(r, g, b)`` for column *x* on row *y*.

        Non-abstract — test fakes that don't exercise CLI ANSI
        previews stay minimal.
        """
        log.debug("get_pixels_rgb: surface=%s cols=%s", surface, cols)
        del surface, cols, rows
        raise NotImplementedError(
            "get_pixels_rgb not implemented on this Renderer",
        )

    # ── Frame assembly (Template Method) ──────────────────────────────
    # Consolidation increment 2c: the single compose→encode skeleton, shared
    # by every wire.  Concrete here (reuses the abstract primitives above);
    # `DisplayService` resolves the `RenderContent`, owns caching / sensors /
    # brightness / split-mode / preview capture, and wraps this core.  Returns
    # the encoded PAYLOAD — the device adapter adds its own wire header.
    def build_frame(
        self,
        profile: DeviceProfile,
        content: RenderContent,
        orientation: int,
        content_is_portrait: bool,
    ) -> bytes:
        """Compose one oriented frame and encode its wire payload.

        Fixed skeleton (Template Method): pick the oriented compose canvas, fit
        the background (the C# native-or-black width test — increment 2b),
        composite the overlay, apply the single wire rotation, encode.  The
        geometry decision (:func:`plan_orientation`) and wire angle
        (:func:`wire_angle`) are the shared pure functions the live
        ``DisplayService.build_frame`` already keys on, so this is behaviour-
        preserving by construction.
        """
        frame_log.debug("build_frame: profile=%s content=%s", profile, content)
        from ..geometry import plan_orientation
        from ..protocol import wire_angle

        plan = plan_orientation(profile, orientation, content_is_portrait)
        canvas = self.create_surface(
            plan.canvas[0], plan.canvas[1], color=(0, 0, 0, 255),
        )
        canvas = self.bg_fit(canvas, content)
        if content.overlay is not None:
            canvas = self.composite(canvas, content.overlay, position=(0, 0))
        if plan.post_rotate:
            canvas = self.rotate(canvas, plan.post_rotate)
        else:
            angle = wire_angle(profile, orientation, plan.is_portrait_content)
            if angle % 360:
                canvas = self.rotate(canvas, angle)
        return self.encode_payload(canvas, profile)

    def bg_fit(self, canvas: Any, content: RenderContent) -> Any:
        """Draw the background onto ``canvas`` — the C# native-or-black rule.

        Program/cloud content (``UCScreenImage.cs:824-834``): native at (0,0)
        when it fits the canvas width, else the canvas stays solid black — never
        letterboxed.  User uploads arrive pre-fitted from ``DisplayService`` and
        are composited as-is.  ``None`` background → solid black.
        """
        if content.background is None:
            log.debug("bg_fit: no background source → solid black canvas")
            return canvas
        src_w, src_h = self.surface_size(content.background)
        dst_w, dst_h = self.surface_size(canvas)
        if content.background_is_user:
            frame_log.debug("bg_fit: user background %dx%d composited as-is",
                            src_w, src_h)
            return self.composite(canvas, content.background, position=(0, 0))
        if src_w <= dst_w + 2:
            frame_log.debug("bg_fit: program background %dx%d ≤ canvas %dx%d → "
                            "native at (0, 0)", src_w, src_h, dst_w, dst_h)
            return self.composite(canvas, content.background, position=(0, 0))
        log.warning("bg_fit: program background %dx%d exceeds canvas %dx%d → "
                    "solid black (C# width test, no letterbox); bg not shown "
                    "at this orientation", src_w, src_h, dst_w, dst_h)
        return canvas

    def encode_payload(self, surface: Any, profile: DeviceProfile) -> bytes:
        """Encode the composed surface to the wire payload.

        Mirrors ``DisplayService._encode_for_wire``: a fixed hardware-mount
        baseline (``encode_baseline`` — FW360 PM=6 → 180°) pre-rotates the wire
        frame, then JPEG or RGB565 per the profile — RGB565 rows centred in
        the panel's wider framebuffer row when it has one (``wire_row_px``).
        """
        if profile.encode_baseline:
            frame_log.debug("encode_payload: hardware-mount baseline %d° "
                            "pre-rotate", profile.encode_baseline)
            surface = self.rotate(surface, profile.encode_baseline)
        if profile.jpeg:
            frame_log.debug("encode_payload: JPEG, max_size=%s",
                            profile.max_frame_bytes)
            # max_frame_bytes drives encode_jpeg's shrink-quality loop, and is
            # the C#'s 450000 ceiling for EVERY JPEG panel — the test in
            # ImageToJpg carries no device condition.  It used to default to 0
            # (uncapped) with only LY setting it, which left every other JPEG
            # panel able to ship a frame the firmware silently discards (#251).
            return self.encode_jpeg(surface, max_size=profile.max_frame_bytes)
        frame_log.debug("encode_payload: RGB565, byte order %s, row %d px",
                        profile.byte_order, profile.wire_row_px)
        width, _ = self.surface_size(surface)
        return pad_rows(self.encode_rgb565(surface, profile.byte_order),
                        width * 2, profile.wire_row_px * 2)

    # ── Fonts ─────────────────────────────────────────────────────────
    def list_fonts(self) -> list[str]:
        """Enumerate the font families the renderer can draw with.

        The source the GUI font picker reads.  Non-abstract — the default
        returns ``[]`` ("none enumerable"), the headless-safe degradation,
        so minimal test fakes inherit it.  The concrete Qt renderer
        overrides with the real font database.  Lives behind the port so
        core never imports a GUI toolkit to ask "what fonts exist?".
        """
        log.debug("list_fonts")
        return []

    # ── Legacy boundary (video frames) ────────────────────────────────
    @abstractmethod
    def from_raw_rgb24(self, frame: RawFrame) -> Any: ...

    @abstractmethod
    def from_raw_rgba(self, frame: RawFrame) -> Any:
        """A surface for an RGBA *frame* (``RawFrame.has_alpha``) that keeps
        its alpha, so compositing it lets what is under it show through."""

    def from_raw(self, frame: RawFrame) -> Any:
        """A surface for *frame*, RGBA or RGB24 as its bytes say
        (``RawFrame.has_alpha``).  A module may hand either, so every
        consumer of a module's frame asks this one method: one that assumed
        RGB24 read an RGBA frame's rows a third too short."""
        rgba = frame.has_alpha
        frame_log.debug("from_raw: %dx%d %s", frame.width, frame.height,
                        "RGBA" if rgba else "RGB24")
        return self.from_raw_rgba(frame) if rgba else self.from_raw_rgb24(frame)

    @abstractmethod
    def surface_nbytes(self, surface: Any) -> int:
        """How many bytes of pixel data *surface* occupies.

        A surface is opaque to core, so a caller that wants to BOUND how
        many it retains cannot measure one — it can only count them, and a
        count is not a size when the same count costs 59 MB on a 320x320
        panel and 3,964 MB on a 1600x720 one (#264).  Asking the adapter,
        which knows its own pixel format, is the difference between a cache
        capped in bytes and a cache capped in wishes.
        """


    @abstractmethod
    def decode_image(self, data: bytes) -> Any:
        """Decode encoded image *bytes* (JPEG/PNG) to a surface.

        The counterpart to :meth:`encode_jpeg` / :meth:`encode_png`, and the
        reason a video playback can hold its frames compressed: one frame is
        decoded per tick instead of the whole animation being held as raw
        pixels.  Lives behind the port because ``services/`` must not import
        an imaging toolkit.
        """
