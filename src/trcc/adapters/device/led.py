"""Led — Device implementation for RGB LED controllers (FormLED equivalent).

HID 64-byte report transport.  Shares the Type 2 DA/DB/DC/DD magic with
HID LCD devices, but LED packets use cmd=2 with per-LED RGB payload.

Payload shape passed to send():
    LedPayload(colors=[(r,g,b), ...], is_on=None, global_on=True)

Colours arrive already brightness-baked by the service layer
(``led_effects.apply_brightness``).  The wire is pure transport — it
applies only the FormLED hardware perceptual scale, never brightness:
    scaled = channel * 0.4          # FormLED.cs SendHidVal, sans brightness
"""
from __future__ import annotations

import logging
import struct
import threading
import time
from pathlib import Path

from ...core.errors import (
    HandshakeError,
    UnrecognisedReply,
    UnsupportedOperationError,
)
from ...core.led_models import LedPayload
from ...core.led_protocol import (
    is_fingerprint_header,
    remap_led_colors,
    resolve_handshake,
    resolve_model_name,
    resolve_pm,
)
from ...core.logs import Blob, per_frame
from ...core.models import HandshakeResult, LedHandshakeResult, ProductInfo, Wire
from ...core.ports import BulkTransport
from ._base import BaseBulkDevice, read_state, write_state

log = logging.getLogger(__name__)
frame_log = per_frame(__name__)


# ── Wire constants ─────────────────────────────────────────────────────

_MAGIC = bytes([0xDA, 0xDB, 0xDC, 0xDD])
_HID_REPORT_SIZE = 64
_HEADER_SIZE = 20
_CMD_INIT = 1
_CMD_DATA = 2
_COLOR_SCALE = 0.4

_DEFAULT_TIMEOUT_MS = 100

#: Quiet gap between two frames: the firmware garbles a frame that arrives
#: while it is still drawing the one before it.
_MIN_FRAME_GAP_S = 0.030


# =========================================================================
# LED probe cache — survives app restart on the same power cycle
# =========================================================================
# The LED firmware only responds to the HID handshake ONCE per power
# cycle.  After that, re-running the handshake returns garbage (or
# times out) — the device has already published its identity and won't
# repeat itself until the next power-on.
#
# Without a cache, the second app launch after a successful first run
# would get garbage and either crash or fall back to defaults.  A
# disk-backed cache keyed by (VID, PID, usb_path) lets the second
# launch skip the handshake and use the cached PM/SUB.
#
# Cache file: ``<state_dir>/led_probe_cache.json`` — the filename matches
# legacy byte-for-byte so a migrated install keeps its entries.  The DIRECTORY
# is injected (``Device.set_state_dir``), not guessed: this was
# ``Path.home() / ".trcc"``, which is the config dir on Linux and BSD only,
# and needed no injection — so the test suite wrote fake devices into the real
# user's cache.  A ``Led`` nobody handed a state dir now caches nothing.

_PROBE_CACHE_FILE = "led_probe_cache.json"


def _probe_cache_key(vid: int, pid: int, usb_path: str = "") -> str:
    """Cache key: ``<vid>_<pid>_<usb_path>`` (path optional).

    The usb_path component disambiguates multiple identical-VID/PID
    devices on different bus positions.  Caller looks up the
    specific path first, falls back to the VID/PID-only key.
    """
    log.debug("_probe_cache_key: vid=%s pid=%s usb_path=%s", vid, pid, usb_path)
    if usb_path:
        return f"{vid:04x}_{pid:04x}_{usb_path}"
    return f"{vid:04x}_{pid:04x}"


def _probe_cache_save(
    path: Path,
    vid: int, pid: int,
    pm: int, sub: int, model_name: str,
    *, usb_path: str = "",
) -> None:
    """Persist a successful handshake result to the on-disk cache.

    Best-effort — log on failure, never raise.  Caller (LED Device
    connect) calls this after a successful handshake so the next
    same-power-cycle restart skips the now-broken handshake step.
    """
    cache = read_state(path)
    cache[_probe_cache_key(vid, pid, usb_path)] = {
        "pm": pm, "sub": sub, "model_name": model_name,
    }
    write_state(path, cache)
    log.info("probe cache: saved %s pm=%d sub=%d → %s",
             _probe_cache_key(vid, pid, usb_path), pm, sub, path)


def _probe_cache_load(
    path: Path, vid: int, pid: int, *, usb_path: str = "",
) -> tuple[int, int, str] | None:
    """Return cached ``(pm, sub, model_name)`` for this device or None.

    Looks up the usb_path-specific key first; falls back to the
    VID/PID-only key so a device that was originally cached without
    a bus path still resolves.  That fallback is a guess for a twin: the
    plain entry belongs to whichever cooler was cached before the two were
    told apart, so it is said out loud.
    """
    cache = read_state(path)
    entry = cache.get(_probe_cache_key(vid, pid, usb_path))
    if entry is None and usb_path:
        entry = cache.get(_probe_cache_key(vid, pid))
        if entry is not None:
            log.warning("probe cache: %04x:%04x unit %s has no entry of its "
                        "own — using the shared one, which may be the other "
                        "cooler's", vid, pid, usb_path)
    if entry is None:
        return None
    try:
        return (
            int(entry["pm"]),
            int(entry["sub"]),
            str(entry["model_name"]),
        )
    except (KeyError, ValueError, TypeError):
        log.debug("probe cache: entry malformed for %04x:%04x", vid, pid)
        return None


# ── Led Device ────────────────────────────────────────────────────────


class Led(BaseBulkDevice, wire=Wire.LED):
    """RGB LED controller over HID 64-byte reports."""

    _EP_WRITE = 0x02

    def __init__(self, info: ProductInfo, transport: BulkTransport) -> None:
        log.debug("__init__: info=%s transport=%s", info, transport)
        super().__init__(info, transport)
        self._send_lock = threading.Lock()
        self._last_frame_at: float | None = None
        self._pm: int = 0
        self._sub: int = 0
        self._led_handshake: LedHandshakeResult | None = None

    @property
    def is_led(self) -> bool:
        frame_log.debug("Led.is_led: True (%s)", self.info.key)
        return True

    @property
    def led_handshake(self) -> LedHandshakeResult | None:
        """LED-specific handshake info (pm, sub_type, style)."""
        frame_log.debug("Led.led_handshake: %s (%s)", self._led_handshake is not None, self.info.key)
        return self._led_handshake

    def _reset_state(self) -> None:
        """An LED has no canvas — its handshake product is the style, not a
        profile, so that is what a disconnect drops."""
        log.debug("_reset_state")
        self._led_handshake = None

    def _probe_cache_file(self) -> Path | None:
        """This device's probe-cache file, or ``None`` if nobody injected a
        state directory.

        ``None`` is not a degraded mode to paper over — it means the caller
        built this ``Led`` outside the composition root (a unit test, a bare
        script), and such a device has no business writing to a real user's
        cache.  Warned rather than defaulted, because the consequence is worth
        naming: without the cache a second launch in the same power cycle gets
        the firmware's garbage answer instead of the remembered one.
        """
        if self._state_dir is None:
            log.warning(
                "Led %s: no state dir injected — the probe cache is disabled, "
                "so a second connect this power cycle cannot fall back to the "
                "remembered PM/SUB.  (Connections.attach injects it; a directly "
                "constructed Led does not get one.)", self.info.key)
            return None
        return self._state_dir / _PROBE_CACHE_FILE

    def _handshake_detail(self, result: HandshakeResult) -> str:
        """The resolved style + model — an LED's whole identity."""
        log.debug("_handshake_detail: result=%s raw=%s",
                  result, Blob(result.raw_response))
        if self._led_handshake is None:
            return ""
        style = self._led_handshake.style
        return (f" style={style.value if style else '—'}"
                f" model={self._led_handshake.model_name or '—'}")

    # ── Device ABC ────────────────────────────────────────────────────

    def _do_handshake(self) -> HandshakeResult:
        """Live handshake, falling back to the disk cache when it won't answer.

        The LED firmware publishes its identity ONCE per power cycle, so a
        second app launch gets garbage from every retry — that's not a broken
        device, it's a device that already spoke.  Hence the cache path below
        rather than a hard failure.
        """
        log.debug("_do_handshake")
        try:
            return self._handshake_retry(
                self._build_init_packet(), _HID_REPORT_SIZE, self._parse_reply,
            )
        except HandshakeError as e:
            return self._handshake_from_cache(e)

    def _parse_reply(self, resp: bytes) -> HandshakeResult:
        """Resolve style + model from the reply, or reject it as retryable."""
        self._trace_reply(resp)
        if len(resp) < 7:
            raise (UnrecognisedReply if resp else HandshakeError)(
                f"Response too short ({len(resp)} bytes)")

        # Windows DeviceDataReceived1 doesn't validate magic/cmd — we
        # accept regardless.  A recognised fingerprint header (e.g. the
        # Magic Qube's DC DD AA 01) is expected, so only warn on a truly
        # unknown magic / cmd byte.
        header = bytes(resp[0:4])
        recognised = is_fingerprint_header(header)
        if header != _MAGIC and not recognised:
            log.warning("Led handshake: unexpected magic %s", header.hex())
        if len(resp) > 12 and resp[12] != 1 and not recognised:
            log.warning("Led handshake: unexpected cmd byte %d", resp[12])

        # PM and SUB extraction — matches Windows UCDevice.cs offsets:
        # raw resp[5] = PM, raw resp[4] = SUB
        self._pm = resp[5]
        self._sub = resp[4]

        # Handshake → device style + readable model name.  The header
        # fingerprint wins first (some SKUs reuse a PM byte but ship a
        # distinct handshake header — e.g. the Magic Qube shares PM=208
        # with CZ1 but answers with DC DD AA 01), then the PM registry.
        # Falls back to the registry's ``led_style`` / ``product`` when
        # the firmware reports a PM not in PmRegistry (e.g. a new SKU).
        entry = resolve_handshake(header, self._pm, self._sub)
        if entry is not None:
            style = entry.style
            model_name = entry.model_name
            style_sub = entry.style_sub
        else:
            log.warning("Led handshake: unknown PM=%d (sub=%d); "
                        "falling back to registry defaults",
                        self._pm, self._sub)
            style = self.info.led_style
            model_name = self.info.product
            style_sub = 0

        self._led_handshake = LedHandshakeResult(
            pm=self._pm, sub_type=self._sub,
            style=style,
            model_name=model_name,
            style_sub=style_sub,
            raw_response=bytes(resp),
        )
        # Cache the result so a second app launch on the same
        # power cycle can skip the now-broken handshake.  The
        # LED firmware only answers the HID handshake once per
        # power-on; subsequent handshakes return garbage.
        if (cache_file := self._probe_cache_file()) is not None:
            _probe_cache_save(
                cache_file, self.info.vid, self.info.pid,
                self._pm, self._sub, model_name, usb_path=self._unit,
            )
        return HandshakeResult(
            resolution=(0, 0),        # LEDs have no screen resolution
            model_id=self._pm,
            pm_byte=self._pm,
            sub_byte=self._sub,
            raw_response=bytes(resp),
        )

    def _handshake_from_cache(self, failure: HandshakeError) -> HandshakeResult:
        """Reconstruct the handshake from disk, or re-raise *failure*.

        Reached when every live attempt was exhausted — the firmware most
        likely already published its identity earlier in this power cycle, so
        the cached fingerprint is the truth and the device stays usable.
        """
        cache_file = self._probe_cache_file()
        cached = (None if cache_file is None
                  else _probe_cache_load(cache_file, self.info.vid,
                                         self.info.pid, usb_path=self._unit))
        if cached is None:
            raise failure

        cpm, csub, cname = cached
        # A fingerprint device (e.g. Magic Qube) shares its PM byte with
        # another product, so recover it by cached model name first — the
        # cache doesn't persist the handshake header — then by PM byte.
        entry = resolve_model_name(cname) or resolve_pm(cpm, csub)
        log.warning(
            "Led handshake: live failed — using disk cache "
            "(PM=%d SUB=%d model=%s, last_err=%s)",
            cpm, csub, cname, failure.__cause__ or failure,
        )
        self._pm = cpm
        self._sub = csub
        self._led_handshake = LedHandshakeResult(
            pm=cpm, sub_type=csub,
            style=entry.style if entry else self.info.led_style,
            model_name=cname,
            style_sub=entry.style_sub if entry else 0,
            raw_response=b"",
        )
        return HandshakeResult(
            resolution=(0, 0),
            model_id=cpm,
            pm_byte=cpm,
            sub_byte=csub,
            raw_response=b"",
        )

    def send(self, payload: LedPayload) -> bool:
        """Send one LED color update.  Payload must be a LedPayload.

        Wraps the shared send Template Method in the single-flight lock: the
        LED firmware can't take a second packet while one is in flight, so a
        colliding tick is dropped rather than queued.

        Consecutive sends are throttled by :data:`_MIN_FRAME_GAP_S`: two frames
        a few milliseconds apart garble the panel even when they do not overlap.
        """
        if not isinstance(payload, LedPayload):
            log.error("Led %s: send() got %s, expected LedPayload",
                      self.info.key, type(payload).__name__)
            raise UnsupportedOperationError(
                "Led.send() requires a LedPayload; "
                f"got {type(payload).__name__}"
            )
        if not self._send_lock.acquire(blocking=False):
            log.debug("Led %s: already sending — skipped", self.info.key)
            return False
        try:
            # Don't hand the panel a second frame until it has drawn the first.
            now = time.monotonic()
            if self._last_frame_at is not None:
                wait = _MIN_FRAME_GAP_S - (now - self._last_frame_at)
                # Sub-millisecond remainders are float noise, not a pause.
                if wait > 0.0005:
                    frame_log.debug("Led %s: waiting %.1f ms for the panel to "
                                    "draw the last frame", self.info.key,
                                    wait * 1000)
                    time.sleep(wait)
            # Shared policy on the base: connected-guard → _prepare_frame →
            # _write_frame under the reconnect + recovery escalation.
            return super().send(payload)
        finally:
            self._last_frame_at = time.monotonic()
            self._send_lock.release()

    def _prepare_frame(self, payload: LedPayload) -> bytes:
        """Remap colours to physical-wire order, then build the HID packet.

        Colors arrive in logical (UI / segment-display) order; the
        per-style wire-remap table reorders them to physical-wire order
        before the packet is built. Styles without a remap table (and
        the pre-handshake / unknown-PM cases) pass through unchanged.
        """
        # Apply wire-order remap using the handshake-resolved style.
        # Both colors AND the optional is_on mask arrive in logical
        # (UI / segment-display) order — the per-style table reorders
        # both to physical-wire order before the packet is built. Skip
        # the work when style is unknown or no table applies (identity
        # passthrough).
        if self._led_handshake is not None and payload.colors:
            style = self._led_handshake.style
            style_sub = self._led_handshake.style_sub
            remapped_colors = remap_led_colors(payload.colors, style, style_sub)
            remapped_is_on: list[bool] | None = payload.is_on
            if remapped_colors is not payload.colors and payload.is_on is not None:
                # Reuse the remap function by lifting booleans into a
                # color-shaped sequence so the same table applies.
                colored_mask = [(1, 0, 0) if v else (0, 0, 0) for v in payload.is_on]
                physical_mask = remap_led_colors(colored_mask, style, style_sub)
                remapped_is_on = [c[0] == 1 for c in physical_mask]
            if remapped_colors is not payload.colors:
                payload = LedPayload(
                    colors=remapped_colors,
                    is_on=remapped_is_on,
                    global_on=payload.global_on,
                )

        packet = self._build_packet(payload)
        frame_log.debug("Led %s: sending %d-byte packet (%d colors)",
                  self.info.key, len(packet), len(payload.colors))
        return packet

    def _write_frame(self, frame: bytes) -> bool:
        """Stream the packet as 64-byte HID reports, zero-padding the last."""
        frame_log.debug("_write_frame: frame=%s", Blob(frame))
        remaining = len(frame)
        offset = 0
        while remaining > 0:
            chunk_size = min(remaining, _HID_REPORT_SIZE)
            chunk = frame[offset:offset + chunk_size]
            if len(chunk) < _HID_REPORT_SIZE:
                chunk = chunk + b"\x00" * (_HID_REPORT_SIZE - len(chunk))
            self._transport.write(self._EP_WRITE, chunk, _DEFAULT_TIMEOUT_MS)
            remaining -= chunk_size
            offset += chunk_size
        return True

    # ── Packet builders ───────────────────────────────────────────────

    @staticmethod
    def _build_init_packet() -> bytes:
        log.debug("_build_init_packet")
        header = bytearray(_HID_REPORT_SIZE)
        header[0:4] = _MAGIC
        header[12] = _CMD_INIT
        return bytes(header)

    @staticmethod
    def _build_header(payload_length: int) -> bytes:
        frame_log.debug("_build_header: payload_length=%s", payload_length)
        header = bytearray(_HEADER_SIZE)
        header[0:4] = _MAGIC
        header[12] = _CMD_DATA
        struct.pack_into("<H", header, 16, payload_length)
        return bytes(header)

    @classmethod
    def _build_packet(cls, payload: LedPayload) -> bytes:
        frame_log.debug("_build_packet: payload=%s", payload)
        count = len(payload.colors)
        payload_len = count * 3
        header = cls._build_header(payload_len)

        # Pure transport: the colours arrive already brightness-baked by the
        # service (apply_brightness); the wire applies only the FormLED
        # hardware perceptual scale + the on/off mask, never brightness.
        body = bytearray(payload_len)
        for i, (r, g, b) in enumerate(payload.shown):   # an off LED is (0, 0, 0)
            body[i * 3] = min(255, max(0, int(r * _COLOR_SCALE)))
            body[i * 3 + 1] = min(255, max(0, int(g * _COLOR_SCALE)))
            body[i * 3 + 2] = min(255, max(0, int(b * _COLOR_SCALE)))
        return header + bytes(body)
