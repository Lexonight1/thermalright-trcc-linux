"""QtRenderer — concrete Renderer implementation backed by PySide6.

Offscreen QImage/QPainter — no QApplication needed for rendering.  Used
by services (DisplayService, OverlayService) that accept a Renderer via
DI.  Encapsulates every Qt call; everything else stays framework-blind.
"""
from __future__ import annotations

import array
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QImage,
    QImageReader,
    QPainter,
    QPen,
    QTransform,
)

from ...core.errors import TrccError
from ...core.logs import per_frame
from ...core.models import THEME_FONT, RawFrame
from ...core.ports import Renderer
from . import turbojpeg

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


_FONT_CACHE: dict[tuple[int, bool, bool, str], QFont] = {}

# Theme overlays are authored for Microsoft YaHei (the Windows app's default).
# Qt's font DB already carries the user's SYSTEM + downloaded fonts on any OS;
# we additionally register everything bundled under src/trcc/assets/fonts/ so a
# user who lacks YaHei still gets it.  The default font then resolves from the
# union — the user's installed copy if present, else the bundled one.
_FONT_SUFFIXES = (".ttf", ".ttc", ".otf")
#: Qt's switch for its GLib event dispatcher, read when an app is built.
_NO_GLIB = "QT_NO_GLIB"
_FONTS_REGISTERED = False


def _register_bundled_fonts() -> None:
    """Register the bundled app fonts with Qt's font DB (once).

    Drop a font into ``src/trcc/assets/fonts/`` → it just works.  The user's
    SYSTEM + downloaded fonts are already in the DB via Qt, so after this the DB
    is the union of both — the renderer then resolves the theme family
    (``THEME_FONT``) from the user's own copy when installed, else the
    bundled one.  Does NOT mutate the global app font (that would shift GUI
    widget metrics + leak across tests); the renderer picks its own font in
    ``_get_font`` instead.
    """
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    _FONTS_REGISTERED = True
    fonts_dir = Path(__file__).resolve().parents[2] / "assets" / "fonts"
    bundled = [p for p in sorted(fonts_dir.glob("*"))
               if p.suffix.lower() in _FONT_SUFFIXES]
    for path in bundled:
        if QFontDatabase.addApplicationFont(str(path)) == -1:
            log.warning("QtRenderer: failed to register bundled font %s", path.name)
    log.info("QtRenderer: registered %d bundled app font(s) from %s",
             len(bundled), fonts_dir)


def _ensure_qt_app() -> None:
    """Make sure a QGuiApplication exists.  Needed for QPainter text.

    Safe to call in CLI / API processes — creates a headless offscreen
    QGuiApplication on first call, reuses it thereafter.  No-op if a
    QApplication is already running (GUI mode).
    """
    if QGuiApplication.instance() is None:
        # Offscreen, and no desktop platform theme, on Qt's own command line
        # — which beats the environment for this one app and changes nothing
        # a child process inherits.  It used to ``setdefault`` the env var,
        # so an inherited ``QT_QPA_PLATFORM=wayland`` WON: a daemon or CLI
        # with no reachable compositor dumped core on its first render, and
        # one started from a Wayland gui bound itself to that session (#311).
        # An inherited platform theme loaded too: gtk3 alone is +19 MB, and
        # a KDE one pulls in the Quick and Wayland libraries #299 measured.
        # Measured on PySide6 6.11: both inherited, this gives offscreen,
        # 49 MB, Core/Gui/DBus only.
        argv = [sys.argv[0] if sys.argv else "trcc",
                "-platform", "offscreen", "-platformtheme", "none"]
        log.info("QtRenderer: bootstrapping offscreen QGuiApplication "
                 "(headless mode) argv=%s", argv[1:])
        # Without Qt's GLib event dispatcher (#323).  With it, creating the
        # app takes GLib's DEFAULT main context for this thread and keeps
        # it -- and in a headless process nothing ever runs Qt's loop, so
        # every GLib loop on another thread waits forever to acquire it: the
        # logind listener never heard PrepareForSleep, the PipeWire portal's
        # Response rides the same loop.  Measured: after the app, another
        # thread's ``acquire()`` is False; with QT_NO_GLIB it is True and both
        # signals arrive.  Set only while the app is built, and removed --
        # Qt reads it once, here, and a child process must not inherit it.
        # A window builds its own QApplication first and never reaches this.
        inherited = os.environ.get(_NO_GLIB)
        os.environ[_NO_GLIB] = "1"
        try:
            QGuiApplication(argv)
        finally:
            if inherited is None:
                del os.environ[_NO_GLIB]
            else:
                os.environ[_NO_GLIB] = inherited
    else:
        log.debug("QtRenderer: reusing existing QGuiApplication")
    _register_bundled_fonts()
    _load_image_plugins()


_image_plugins_loaded = False


def _load_image_plugins() -> None:
    """Load Qt's image-format plugins now, on the thread that starts Qt.

    Otherwise the first decode loads them, and that decode runs on a worker:
    the Visualizer's tile pictures decode on ``trcc-VisualTile`` (measured
    2026-12-03 -- its first JPEG mapped libqjpeg, libqgif, libqico and
    libqicns).  Qt's plugin loader takes process-wide locks, and CI's 3.11 job
    hung for 40 minutes with that worker inside ``loadFromData`` while the main
    thread sat in the event loop (run 47003290824, test_hudgui).  Asking for
    the supported formats loads every plugin once -- 4 MB, 2.5 ms -- so no
    later decode, on any thread, has one left to load.
    """
    global _image_plugins_loaded
    if _image_plugins_loaded:
        return
    _image_plugins_loaded = True
    formats = QImageReader.supportedImageFormats()
    log.info("_load_image_plugins: %d image formats ready on %s",
             len(formats), threading.current_thread().name)


def _rgb_tuple_to_qcolor(color: tuple[int, ...]) -> QColor:
    """(r, g, b) or (r, g, b, a) → QColor."""
    frame_log.debug("_rgb_tuple_to_qcolor: color=%s", color)
    if len(color) == 3:
        return QColor(color[0], color[1], color[2])
    if len(color) == 4:
        return QColor(color[0], color[1], color[2], color[3])
    raise TrccError(f"Invalid color tuple (need 3 or 4 ints): {color}")


class QtRenderer(Renderer):
    """Rendering backend using PySide6 QImage/QPainter.

    All operations are offscreen.  Surfaces are QImage instances; the
    ABC uses `Any` because core must not import PySide6.  The
    constructor ensures a QGuiApplication exists so headless callers
    (CLI, API) can use this renderer without manually bootstrapping Qt.
    """

    def __init__(self) -> None:
        log.debug("__init__")
        _ensure_qt_app()

    # ── Surfaces ──────────────────────────────────────────────────────

    def create_surface(self, width: int, height: int,
                       color: tuple[int, ...] | None = None) -> Any:
        frame_log.debug("create_surface: %dx%d color=%s", width, height, color)
        img = QImage(width, height, QImage.Format.Format_ARGB32)
        if color is None:
            img.fill(Qt.GlobalColor.transparent)
        else:
            img.fill(_rgb_tuple_to_qcolor(color))
        return img

    def open_image(self, path: Path) -> Any:
        frame_log.debug("QtRenderer.open_image: %s", path)
        img = QImage(str(path))
        if img.isNull():
            log.error("QtRenderer.open_image: QImage.isNull for %s", path)
            raise TrccError(f"Failed to load image: {path}")
        if img.format() != QImage.Format.Format_ARGB32:
            img = img.convertToFormat(QImage.Format.Format_ARGB32)
        return img

    def surface_size(self, surface: Any) -> tuple[int, int]:
        frame_log.debug("surface_size: called")
        return (surface.width(), surface.height())

    def surface_nbytes(self, surface: Any) -> int:
        """Qt reports its own buffer size — see Renderer.surface_nbytes."""
        nbytes = int(surface.sizeInBytes())
        frame_log.debug("surface_nbytes: %dx%d -> %d byte(s)",
                        surface.width(), surface.height(), nbytes)
        return nbytes

    # ── Compositing ───────────────────────────────────────────────────

    def composite(self, base: Any, overlay: Any,
                  position: tuple[int, int],
                  mask: Any | None = None) -> Any:
        frame_log.debug("composite: position=%s mask=%s", position, mask is not None)
        result = QImage(base)
        painter = QPainter(result)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if mask is not None:
            masked = QImage(overlay)
            mask_painter = QPainter(masked)
            mask_painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_DestinationIn,
            )
            mask_painter.drawImage(0, 0, mask)
            mask_painter.end()
            painter.drawImage(position[0], position[1], masked)
        else:
            painter.drawImage(position[0], position[1], overlay)
        painter.end()
        return result

    def resize(self, surface: Any, width: int, height: int) -> Any:
        frame_log.debug("resize: width=%d height=%d", width, height)
        return surface.scaled(
            width, height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    def rotate(self, surface: Any, degrees: int) -> Any:
        frame_log.debug("rotate: degrees=%d", degrees)
        if degrees % 360 == 0:
            return QImage(surface)
        xform = QTransform().rotate(degrees)
        return surface.transformed(xform, Qt.TransformationMode.SmoothTransformation)

    # ── Adjustments ───────────────────────────────────────────────────

    def apply_brightness(self, surface: Any, percent: int) -> Any:
        """Dim a surface by overlaying semi-transparent black.

        FIXME (post-Phase E cleanup): this matches legacy's QPainter-
        overlay implementation byte-for-byte, but the cleaner math is
        ``pixel * (percent / 100)`` — a literal multiply per channel.
        Both produce visually identical output; the QPainter approach
        is GPU-accelerated and matches what legacy already ships to
        users, so we adopt it for the Phase C parity gate.

        After Phase E (legacy deletion) we can revisit and switch to
        the pure-math implementation if there's a reason; the diff is
        sub-perceptible so there's no rush.

        Math: ``alpha = int(255 * (1 - percent/100))`` then source-over
        composite black at that alpha.  ``percent >= 100`` is a no-op
        (legacy doesn't implement brightness boost above 100% either).
        """
        frame_log.debug("apply_brightness: percent=%d", percent)
        if percent >= 100:
            return surface
        result = surface.copy()
        alpha = int(255 * (1.0 - percent / 100.0))
        painter = QPainter(result)
        painter.fillRect(
            QRect(0, 0, result.width(), result.height()),
            QColor(0, 0, 0, alpha),
        )
        painter.end()
        return result

    # ── Text ──────────────────────────────────────────────────────────

    def fill_rect(self, surface: Any, x: int, y: int, width: int, height: int,
                  color: tuple[int, int, int, int]) -> Any:
        """Alpha-blended rectangle fill, IN PLACE — returns the same surface.

        Overrides the port's default, which composes a patch and yields a new
        surface: correct, but it copies the whole frame per call, and the
        spectrum draws 16 of them per frame at capture rate.  One painter over
        the existing image instead.

        Antialiasing is on because the gui's ``_draw_spectrum`` drew it that
        way — this is a port of that picture, not a new one.
        """
        frame_log.debug("fill_rect: (%d,%d) %dx%d rgba=%s",
                        x, y, width, height, color)
        painter = QPainter(surface)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(QRectF(x, y, width, height), QColor(*color))
        painter.end()
        return surface

    def draw_text(self, surface: Any, x: int, y: int, text: str,
                  color: str, size: int, bold: bool = False,
                  italic: bool = False, family: str = "") -> None:
        """Draw *text* centered on ``(x, y)`` — matches C# DrawString
        with ``RectangleF(myX - w/2, myY - h/2, w, h)``.

        ``family`` is the element's own font.  Both theme parsers have always
        put it in the element dict (as ``name``) and it was dropped here, so
        every overlay drew in the theme default no matter what the DC said or
        the user picked.  Empty falls back to that default, which is what the
        elements that carry no font still want.
        """
        frame_log.debug("draw_text: %r at (%d, %d) size=%d color=%s family=%r",
                  text, x, y, size, color, family)
        font = self._get_font(size, bold, italic, family)
        painter = QPainter(surface)
        painter.setPen(QPen(QColor(color)))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_w = metrics.horizontalAdvance(text)
        text_h = metrics.height()
        rect = QRect(x - text_w // 2, y - text_h // 2, text_w, text_h)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()

    def _get_font(self, size: int, bold: bool,
                  italic: bool, family: str = "") -> QFont:
        # Default overlay text to the theme family (Microsoft YaHei, registered
        # from the bundled/system union) instead of the app default — so theme
        # text matches the Windows app without mutating the global app font.
        family = family or THEME_FONT
        cache_key = (size, bold, italic, family)
        cached = _FONT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        log.debug("QtRenderer: caching font (size=%d bold=%s italic=%s family=%r)",
                  size, bold, italic, family)
        font = QFont(family)
        font.setPointSize(size)
        font.setBold(bold)
        font.setItalic(italic)
        # Pinned: Qt picks hinting from the SCREEN, and turns it off on a
        # scaled one, so letter edges on the panel moved with the desktop's
        # scaling.  Vertical is what an unscaled desktop gets by default
        # (measured: identical pixels), so nothing changes at 1x (#220).
        font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
        _FONT_CACHE[cache_key] = font
        return font

    # ── Encoding ──────────────────────────────────────────────────────

    def encode_rgb565(self, surface: Any, byte_order: str = ">") -> bytes:
        """Encode QImage → RGB565 bytes (2 bytes per pixel).

        Ports the legacy implementation verbatim — three steps that the
        prior cutover encoder skipped, each of which caused visibly
        wrong colors on the LCD:

        1. Convert to ``Format_RGB32`` FIRST.  Qt's default painting
           format is ``Format_ARGB32_Premultiplied`` (channels multiplied
           by alpha for fast compositing).  Going straight to RGB16
           preserves the premultiplied values — anything that was painted
           with transparency comes out darkened/desaturated.
        2. Use Qt's native ``Format_RGB16`` conversion + grab the raw
           bytes — matches the device's expected RGB565 packing exactly
           (Qt rounds the same way the device's panel expects).
        3. Honour ``byte_order`` per the device's ``DeviceProfile.big_endian``
           flag.  ``Format_RGB16`` writes native-endian bytes; swap if
           the device wants the other order.
        """
        frame_log.debug("encode_rgb565: byte_order=%s", byte_order)
        # Strip premultiplied alpha before quantizing.
        if surface.format() != QImage.Format.Format_RGB32:
            surface = surface.convertToFormat(QImage.Format.Format_RGB32)
        rgb16 = surface.convertToFormat(QImage.Format.Format_RGB16)
        w, h = rgb16.width(), rgb16.height()
        bpl = rgb16.bytesPerLine()
        raw = bytes(rgb16.constBits())

        # Strip row padding if bytesPerLine > w*2.
        if bpl == w * 2:
            data = raw
        else:
            data = b"".join(raw[y * bpl:y * bpl + w * 2] for y in range(h))

        # Format_RGB16 is native-endian; swap if the device expects the other.
        #
        # ``array.byteswap()`` rather than the strided
        # ``arr[0::2], arr[1::2] = arr[1::2], arr[0::2]`` this replaces: that
        # walked a 204,800-byte frame FIVE times (bytearray copy, two strided
        # slice reads, the assignment, bytes copy).  One C-level pass instead —
        # measured 144.3us -> 85.7us per frame, byte-identical on random data.
        # Profiled against an MP4 background (the only regime that renders
        # continuously, ~16fps), this function was 17% of the render path and
        # the swap was essentially all of its self-time.
        native = ">" if sys.byteorder == "big" else "<"
        if byte_order != native:
            words = array.array("H")
            words.frombytes(data)          # raises on odd length; RGB565 is 2B/px
            words.byteswap()
            return words.tobytes()
        return data

    def raw_argb32(self, surface: Any) -> tuple[bytes, int, int, int]:
        """QImage → its ARGB32 bytes, converted only if it is not already."""
        frame_log.debug("raw_argb32: format=%s", surface.format())
        if surface.format() != QImage.Format.Format_ARGB32:
            surface = surface.convertToFormat(QImage.Format.Format_ARGB32)
        return (bytes(surface.constBits()), surface.width(), surface.height(),
                surface.bytesPerLine())

    def encode_jpeg(self, surface: Any, quality: int = 95,
                    max_size: int = 0) -> bytes:
        """Encode QImage → JPEG bytes.  Optionally retry lower quality until ≤ max_size.

        Through TurboJPEG at full colour (4:4:4) where this system has it
        (``turbojpeg.load``): Qt's own writer drops to 4:2:0 below quality 91,
        exactly where this loop goes, and a saturated edge fringed (#336).
        A frame that does not fit even at q=30 in 4:4:4 tries 4:2:0, so the
        panel is never sent one its firmware drops (#251).  No TurboJPEG:
        Qt's writer, as before.
        """
        frame_log.debug("encode_jpeg: quality=%d max_size=%d", quality, max_size)
        encoder = turbojpeg.load()
        attempts = [(q, turbojpeg.SAMP_444) for q in (quality, 85, 75, 60, 45, 30)]
        if encoder is not None:
            attempts += [(q, turbojpeg.SAMP_420) for q in (60, 45, 30)]
        data = b""
        for q, sampling in attempts:
            data = (encoder.encode(surface, q, sampling) if encoder is not None
                    else self._qt_jpeg(surface, q))
            frame_log.debug("QtRenderer.encode_jpeg: q=%d samp=%d size=%d (target ≤%d)",
                            q, sampling, len(data), max_size)
            if not max_size or len(data) <= max_size:
                return data
        log.warning("QtRenderer.encode_jpeg: %d bytes exceeds target %d "
                    "even at q=30", len(data), max_size)
        return data  # last attempt, may still exceed

    @staticmethod
    def _qt_jpeg(surface: Any, quality: int) -> bytes:
        """Qt's own JPEG writer -- the encoder where TurboJPEG is missing."""
        frame_log.debug("QtRenderer._qt_jpeg: q=%d", quality)
        from PySide6.QtCore import QBuffer, QIODevice
        qbuf = QBuffer()
        qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
        surface.save(qbuf, "JPEG", quality)
        qbuf.close()
        return bytes(qbuf.data().data())

    def encode_png(self, surface: Any) -> bytes:
        """Encode QImage → PNG bytes (lossless).

        Used by ``GET /devices/{key}/display/preview`` for dashboard
        snapshots — JPEG would chew up overlay text + small CJK glyphs.
        """
        frame_log.debug("encode_png: called")
        from PySide6.QtCore import QBuffer, QIODevice
        qbuf = QBuffer()
        qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
        surface.save(qbuf, "PNG")
        qbuf.close()
        return bytes(qbuf.data().data())

    def get_pixels_rgb(
        self, surface: Any, cols: int, rows: int,
    ) -> list[list[tuple[int, int, int]]]:
        """Sample QImage into a ``rows × cols`` RGB grid.

        Used by ANSI terminal previews + the future "screen LED"
        feature.  Performs a smooth scale to the target grid so each
        cell averages the underlying region (cheaper + visually
        better than per-pixel sampling).
        """
        log.debug("get_pixels_rgb: cols=%d rows=%d", cols, rows)
        scaled = surface.scaled(
            cols, rows,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled.format() != QImage.Format.Format_RGB32:
            scaled = scaled.convertToFormat(QImage.Format.Format_RGB32)
        out: list[list[tuple[int, int, int]]] = []
        for y in range(rows):
            row_out: list[tuple[int, int, int]] = []
            for x in range(cols):
                pixel = scaled.pixel(x, y)
                # QRgb is 0xAARRGGBB on all platforms.
                r = (pixel >> 16) & 0xFF
                g = (pixel >> 8) & 0xFF
                b = pixel & 0xFF
                row_out.append((r, g, b))
            out.append(row_out)
        return out

    def decode_image(self, data: bytes) -> Any:
        """Decode JPEG/PNG bytes to an ARGB32 surface (see Renderer.decode_image)."""
        frame_log.debug("decode_image: %d byte(s)", len(data))
        qimg = QImage()
        if not qimg.loadFromData(data):
            raise ValueError(f"could not decode a {len(data)}-byte image")
        return qimg.convertToFormat(QImage.Format.Format_ARGB32)

    # ── Legacy boundary (raw RGB24 video frame → QImage) ──────────────

    def from_raw_rgb24(self, frame: RawFrame) -> Any:
        # Per frame on a screen cast: the per-frame family, never the file.
        frame_log.debug("from_raw_rgb24: %dx%d", frame.width, frame.height)
        # No ``.copy()``: converting to another format already returns an
        # image with its own pixels, so the copy only duplicated the whole
        # grab -- 6.5 ms of a 1920x1080 frame's 6.5, measured 2026-10-07,
        # against 1.36 ms without it.
        return QImage(
            frame.data, frame.width, frame.height,
            frame.width * 3,
            QImage.Format.Format_RGB888,
        ).convertToFormat(QImage.Format.Format_ARGB32)

    def from_raw_rgba(self, frame: RawFrame) -> Any:
        """RGBA8888 bytes as ARGB32, alpha kept: ``composite`` blends it
        source-over.  From Alex Shutov's overlay mode (#335)."""
        frame_log.debug("from_raw_rgba: %dx%d", frame.width, frame.height)
        return QImage(
            frame.data, frame.width, frame.height,
            frame.width * 4,
            QImage.Format.Format_RGBA8888,
        ).convertToFormat(QImage.Format.Format_ARGB32)

    # ── Fonts ─────────────────────────────────────────────────────────

    def list_fonts(self) -> list[str]:
        """Enumerate installed font families via the Qt font database.

        ``__init__`` already brought up a ``QGuiApplication`` (so
        ``QFontDatabase.families()`` won't abort the process); call the
        idempotent guard again defensively, then read the families.
        """
        _ensure_qt_app()
        try:
            families = sorted(QFontDatabase.families())
        except RuntimeError as e:
            log.warning("QtRenderer.list_fonts: QFontDatabase error: %s", e)
            return []
        log.info("QtRenderer.list_fonts: %d families", len(families))
        return families

