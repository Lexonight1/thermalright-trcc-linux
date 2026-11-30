"""Per-firmware DeviceQuirks — the #228 Frozen Warframe SE (bcdDevice 4.07)
isolation mechanism.

Proves the five firmware divergences are honored for the exact fingerprint AND
that every other device is untouched (empty quirks = family default).  The
device itself is verified by the reporter (adamkoehler1990) on real hardware;
these lock the LOGIC — transport selection input, handshake acceptance, the
portrait-native transpose, keepalive, and the single-session no-reconnect gate.
"""
from __future__ import annotations

import pytest

from trcc.core.errors import HandshakeError
from trcc.core.models import (
    DeviceInfo,
    DeviceQuirks,
    quirks_for,
)
from trcc.core.protocol import get_profile, pm_to_fbl

from .conftest import FakeBulkTransport
from .test_hid_lcd_geometry import _make_type2

_WF_SE = (0x0416, 0x5302, 0x0407)   # Frozen Warframe SE firmware 4.07


# ── Registry: the fingerprint opts in, everything else stays default ──


def test_warframe_se_407_opts_into_every_quirk() -> None:
    q = quirks_for(*_WF_SE)
    assert q == DeviceQuirks(
        hid_reports=True, skip_init=True, short_handshake=True,
        portrait_native=True, single_session=True,
    )


@pytest.mark.parametrize("fingerprint", [
    (0x0416, 0x5302, 0x0100),   # same panel, different firmware revision
    (0x0416, 0x5302, 0x0000),   # unknown bcdDevice
    (0x0402, 0x3922, 0x0407),   # different device, same bcdDevice
    (0x0418, 0x5303, 0x0100),   # F5 too, but never the C#'s ALi worker
    (0x0418, 0x5304, 0x0100),
])
def test_other_devices_get_no_quirks(fingerprint: tuple[int, int, int]) -> None:
    assert quirks_for(*fingerprint) == DeviceQuirks()


@pytest.mark.parametrize("bcd", [0x0200, 0x0000, 0x0100])
def test_every_5406_firmware_takes_the_alis_exchange(bcd: int) -> None:
    """The C# keys its ALi worker on the product alone, so every firmware of
    0416:5406 gets it (#330).  MUTATION CHECK: drop the product-wide lookup."""
    assert quirks_for(0x0416, 0x5406, bcd) == DeviceQuirks(ali_exchange=True)


def test_an_exact_firmware_row_beats_the_products_row(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """MUTATION CHECK: look the product's row up first."""
    from trcc.core.models import DEVICE_QUIRKS

    own = DeviceQuirks(hid_reports=True)
    monkeypatch.setitem(DEVICE_QUIRKS, (0x0416, 0x5406, 0x0300), own)
    assert (quirks_for(0x0416, 0x5406, 0x0300), quirks_for(0x0416, 0x5406, 0x0200)) == (
        own, DeviceQuirks(ali_exchange=True))


def test_device_info_quirks_property() -> None:
    assert DeviceInfo(vid=0x0416, pid=0x5302, bcd_device=0x0407).quirks.hid_reports
    assert DeviceInfo(vid=0x0416, pid=0x5302, bcd_device=0x0101).quirks == DeviceQuirks()


# ── Seam 3: short handshake acceptance ────────────────────────────────


def _short_reply() -> bytes:
    # The firmware's real 8-byte reply: magic + SUB@[4]=0 + PM@[5]=0x3a(58)
    return bytes([0xDA, 0xDB, 0xDC, 0xDD, 0x00, 0x3A, 0x00, 0x00])


def test_short_handshake_rejected_without_quirk() -> None:
    dev = _make_type2(FakeBulkTransport())
    # Default quirks: the 8-byte reply fails the >=20-byte validator.
    assert dev._validate_response_type2(_short_reply()) is False


def test_short_handshake_accepted_with_quirk() -> None:
    dev = _make_type2(FakeBulkTransport())
    dev.set_quirks(quirks_for(*_WF_SE))
    assert dev._validate_response_type2(_short_reply()) is True
    # Garbage without the magic is still rejected even with the quirk.
    assert dev._validate_response_type2(b"\x00\x01\x02\x03\x04\x05") is False


# ── Seam 4: portrait-native transpose ─────────────────────────────────


def test_portrait_native_transposes_and_drops_rotate() -> None:
    dev = _make_type2(FakeBulkTransport())
    dev.set_quirks(quirks_for(*_WF_SE))
    base = get_profile(58, 58)                    # 320x240 rotate=True
    assert base.resolution == (320, 240) and base.rotate is True
    native = dev._portrait_native(base)
    assert native.resolution == (240, 320)        # portrait raster
    assert native.rotate is False                 # device self-orients


def test_portrait_native_is_noop_without_quirk() -> None:
    dev = _make_type2(FakeBulkTransport())        # default quirks
    base = get_profile(58, 58)
    assert dev._portrait_native(base) is base


# ── Seams 2+3+4 together: the streaming-firmware connect ──────────────


def test_streaming_connect_skips_init_and_pins_portrait(monkeypatch) -> None:
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", lambda *_: None)
    transport = FakeBulkTransport()
    transport.read_script = [_short_reply()]
    dev = _make_type2(transport)
    dev.set_quirks(quirks_for(*_WF_SE))

    result = dev.connect()

    # NO init packet was written (it reboots this firmware).
    assert transport.writes == []
    # Connected, portrait-native, PM/SUB parsed from the short reply.
    assert dev.is_connected
    assert result.resolution == (240, 320)
    assert result.pm_byte == 58 and result.sub_byte == 0
    assert dev.profile is not None and dev.profile.rotate is False


def test_streaming_connect_keeps_the_sub_byte(monkeypatch) -> None:
    """The streaming reply carries SUB at [4]; the profile must too.  It was
    resolved with ``get_profile(fbl, pm)``, so SUB defaulted to 0 -- the #290
    shape, moot only while no streaming panel has a SUB-dependent angle."""
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", lambda *_: None)
    transport = FakeBulkTransport()
    transport.read_script = [bytes([0xDA, 0xDB, 0xDC, 0xDD, 0x05, 0x3A, 0x00, 0x00])]
    dev = _make_type2(transport)
    dev.set_quirks(quirks_for(*_WF_SE))

    result = dev.connect()

    assert result.sub_byte == 5
    assert dev.profile is not None and dev.profile.sub == 5


def test_a_silent_quirked_panel_falls_through_to_the_standard_handshake(
    monkeypatch,
) -> None:
    """A reply identifies a panel; silence identifies nothing. (#244/#267/#268)

    ``bcdDevice`` 4.07 is NOT unique to the Frozen Warframe SE — Thermalright
    ships several different panels as ``0416:5302`` firmware 4.07, and the only
    thing separating them is the PM byte the streaming read exists to fetch.
    This test used to assert the opposite (silent → identify by fingerprint →
    pin the registry placeholder), and that assertion WAS the bug: a 1280×480
    Trofeo Vision got locked to 240×320 and never displayed anything, for four
    reporters on #244 plus #268, while #267 — the SE fingerprint the quirk was
    written for — stayed broken too.  Their own logs show the standard
    handshake answering ``PM=128 SUB=1 resolution=(1280, 480)`` moments later
    on the very same hardware.

    MUTATION CHECK — make ``_connect_streaming_firmware`` return a result
    instead of ``None`` when the reply is missing, and this fails with
    ``(240, 320)``.
    """
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", lambda *_: None)
    full = bytearray(512)
    full[0:4] = b"\xda\xdb\xdc\xdd"
    full[4], full[5], full[12] = 1, 128, 0x01     # SUB=1, PM=128 — Trofeo Vision
    transport = FakeBulkTransport()
    transport.read_script = [b"", bytes(full)]    # silent, then the real reply
    dev = _make_type2(transport)
    dev.set_quirks(quirks_for(*_WF_SE))

    result = dev.connect()

    assert dev.is_connected
    assert result.resolution == (1280, 480), (
        "the registry placeholder was pinned onto a panel that never identified "
        "itself — the #244 regression"
    )
    assert result.pm_byte == 128 and result.sub_byte == 1
    assert transport.writes, "the fall-through must send the standard init packet"


def _type2_reply(pm: int, sub: int) -> bytes:
    full = bytearray(512)
    full[0:4] = b"\xda\xdb\xdc\xdd"
    full[4], full[5], full[12] = sub, pm, 0x01
    return bytes(full)


@pytest.mark.parametrize(("quirked", "pm", "sub", "resolution", "angle"), [
    (True, 128, 1, (1280, 480), 0),     # #346: the 1280x480 Trofeo Vision on 4.07
    (False, 128, 1, (1280, 480), 0),    # the same panel, no firmware quirk
    (True, 128, 2, (1280, 480), 90),    # #290's SUB=2 arm, confirmed on glass
    (True, 58, 0, (320, 240), None),    # the 320x240 panel on 4.07: the table
])
def test_firmware_407_keeps_the_vendor_encode_angle(
    monkeypatch, quirked: bool, pm: int, sub: int,
    resolution: tuple[int, int], angle: int | None,
) -> None:
    """The firmware-4.07 quirks change how the panel is reached, never the
    angle its frame is encoded at -- that is the vendor table's, per SUB.

    9.12.3 turned this fingerprint's JPEG 90 for #343 (a blank panel), and so
    turned it for every 1280x480 Trofeo Vision on 4.07: #346 is that panel
    drawing correctly on 9.12.2 and rotated and stretched on 9.12.3.  No byte
    we read tells #343's panel apart from the rest, so the turn was reverted.  MUTATION CHECK: give the
    quirked SUB=1 profile ``encode_base=90`` -> the first case fails."""
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", lambda *_: None)
    transport = FakeBulkTransport()
    reply = _type2_reply(pm, sub)
    transport.read_script = [b"", reply] if quirked else [reply]
    dev = _make_type2(transport)
    if quirked:
        dev.set_quirks(quirks_for(*_WF_SE))
    table = get_profile(pm_to_fbl(pm, sub), pm, sub).encode_base

    result = dev.connect()

    assert result.resolution == resolution
    assert dev.profile is not None
    assert dev.profile.encode_base == (table if angle is None else angle)
    assert dev.profile.encode_base == table


def _trofeo_reply() -> bytes:
    """The full type-2 reply a 1280x480 Trofeo Vision gives (PM=128 SUB=1)."""
    full = bytearray(512)
    full[0:4] = b"\xda\xdb\xdc\xdd"
    full[4], full[5], full[12] = 1, 128, 0x01
    return bytes(full)


def _trofeo(tmp_path, script: list[bytes], settles: list[float], monkeypatch):
    """A 0x0407-fingerprint panel with a state dir; sleeps are recorded.
    conftest zeroes the boot settle for speed; this puts the real one back,
    since the recorded 3.0 is what these tests read."""
    monkeypatch.setattr("trcc.adapters.device.hid_lcd._QUIRK_BOOT_SETTLE_S", 3.0)
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", settles.append)
    transport = FakeBulkTransport()
    transport.read_script = list(script)
    dev = _make_type2(transport)
    dev.set_quirks(quirks_for(*_WF_SE))
    dev.set_state_dir(tmp_path)
    return dev


def test_a_unit_that_answered_the_ordinary_handshake_skips_the_probe_next_time(
    tmp_path, monkeypatch,
) -> None:
    """Silence costs a 3 s settle + a 5 s read on EVERY connect -- 8 s per CLI
    command in the #267 reporter's log.  Once this unit has proved it is not the
    quirk's firmware, later connects go straight to the ordinary handshake."""
    first: list[float] = []
    assert _trofeo(tmp_path, [b"", _trofeo_reply()], first, monkeypatch
                   ).connect().resolution == (1280, 480)
    assert 3.0 in first, "the first connect must still probe"

    later: list[float] = []
    result = _trofeo(tmp_path, [_trofeo_reply()], later, monkeypatch).connect()
    assert result.resolution == (1280, 480)
    assert 3.0 not in later, "a remembered unit must not pay the probe again"


def test_a_real_streaming_panel_is_never_remembered_silent(tmp_path, monkeypatch) -> None:
    """The quirk's own firmware answers the probe, so nothing is recorded and
    the next connect probes again."""
    settles: list[float] = []
    _trofeo(tmp_path, [_short_reply()], settles, monkeypatch).connect()
    again: list[float] = []
    assert _trofeo(tmp_path, [_short_reply()], again, monkeypatch
                   ).connect().resolution == (240, 320)
    assert 3.0 in again


def test_a_remembered_unit_that_stops_answering_is_forgotten(tmp_path, monkeypatch) -> None:
    """A memory is a hint: if the ordinary handshake fails (a real streaming
    panel swapped onto that port), the next connect probes again."""
    _trofeo(tmp_path, [b"", _trofeo_reply()], [], monkeypatch).connect()
    with pytest.raises(HandshakeError):
        _trofeo(tmp_path, [b""] * 8, [], monkeypatch).connect()
    settles: list[float] = []
    _trofeo(tmp_path, [b"", _trofeo_reply()], settles, monkeypatch).connect()
    assert 3.0 in settles


# ── Seam 5: keepalive ─────────────────────────────────────────────────


def test_a_hid_panel_is_kept_fed_with_or_without_the_407_quirks() -> None:
    """Keeping a panel fed is the base-class default, not a quirk."""
    dev = _make_type2(FakeBulkTransport())
    assert dev.needs_keepalive is True
    dev.set_quirks(quirks_for(*_WF_SE))
    assert dev.needs_keepalive is True


# ── Seam 6: single session is EARNED by the short reply (#283) ───────


class _StaleOnce(FakeBulkTransport):
    """A handle that goes stale once armed -- the first write raises EIO, as
    after a resume -- and counts how often it is reopened."""

    def __init__(self) -> None:
        super().__init__()
        self.stale = False
        self.opens = 0

    def open(self) -> bool:
        self.opens += 1
        return super().open()

    def write(self, endpoint: int, data, timeout_ms: int = 100) -> int:
        if self.stale:
            self.stale = False
            raise OSError(5, "Input/output error")
        return super().write(endpoint, data, timeout_ms)


def _quirked(tmp_path, monkeypatch, script: list[bytes]) -> tuple:
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep",
                        lambda *_: None)
    transport = _StaleOnce()
    transport.read_script = list(script)
    dev = _make_type2(transport)
    dev.set_quirks(quirks_for(*_WF_SE))
    dev.set_state_dir(tmp_path)
    dev.connect()
    return dev, transport


def _write_after_stale(dev, transport) -> tuple[bool, int]:
    transport.stale = True
    opens = transport.opens
    ok = dev._send_with_recovery(lambda: transport.write(1, b"frame") > 0)
    return ok, transport.opens - opens


def test_a_407_panel_that_answers_the_handshake_may_reconnect(
    tmp_path, monkeypatch,
) -> None:
    """A 0416:5302 firmware-4.07 panel that is NOT the Warframe SE -- silent to
    the probe, then a full PM 52 reply to the ordinary handshake -- reopens
    after a failed send.  Measured on real glass: kept single-session it went
    black after every wake, and a reopen brought it back (#228 run A/B,
    2026-10-23; #283's macOS hotplug reopens, Oct 19 and 21).  Resending
    stays: it blanks when frames stop.  MUTATION CHECK: drop the
    ``single_session`` narrowing in ``HidLcd._do_handshake`` -- 0 reopens."""
    full = bytearray(512)
    full[0:4] = b"\xda\xdb\xdc\xdd"
    full[4], full[5], full[12] = 0, 52, 0x01
    # probe: silent; handshake; then the reconnect's handshake
    dev, transport = _quirked(tmp_path, monkeypatch,
                              [b"", bytes(full), bytes(full)])

    assert (dev.quirks.single_session, dev.needs_keepalive) == (False, True)
    assert _write_after_stale(dev, transport) == (True, 1)


def test_the_warframe_se_still_never_reconnects(tmp_path, monkeypatch) -> None:
    """The panel that volunteered the short reply IS the single-session
    firmware: a reopen wedges it (#228), so a failed write soft-fails and
    the keepalive resends."""
    dev, transport = _quirked(tmp_path, monkeypatch, [_short_reply()])

    assert dev.quirks.single_session is True
    assert _write_after_stale(dev, transport) == (False, 0)


def test_the_warframe_se_is_disconnected_once_it_leaves_the_bus(
    tmp_path, monkeypatch,
) -> None:
    """#323: after a wake reset the panel, every write failed ENODEV for 84 s
    and the App never noted it lost -- single-session soft-failed every
    error.  No session survives the device leaving the bus, so it is
    disconnected: the transport closed, nothing reopened, the App told.
    MUTATION CHECK: drop the ``is_gone_error`` exit in
    ``_send_with_recovery`` -- it soft-fails and the transport stays open."""
    from trcc.core.errors import DeviceDisconnectedError, TransportError

    dev, transport = _quirked(tmp_path, monkeypatch, [_short_reply()])
    opens = transport.opens

    def gone() -> bool:
        raise TransportError("USB write failed") from OSError(19, "No such device")

    with pytest.raises(DeviceDisconnectedError):
        dev._send_with_recovery(gone)
    assert (transport.is_open, transport.opens - opens) == (False, 0)


# ── Isolation: a normal Type-2 device is completely unaffected ────────


def test_normal_type2_still_uses_full_handshake(monkeypatch) -> None:
    monkeypatch.setattr("trcc.adapters.device.hid_lcd.time.sleep", lambda *_: None)
    transport = FakeBulkTransport()
    full = bytearray(512)
    full[0:4] = b"\xda\xdb\xdc\xdd"
    full[4], full[5], full[12] = 0, 58, 0x01
    transport.read_script = [bytes(full)]
    dev = _make_type2(transport)                  # no quirks

    result = dev.connect()

    # The normal path DID write the init packet and used the >=20-byte reply.
    assert len(transport.writes) == 1
    assert result.resolution == (320, 240)        # landscape, rotate=True path


# ── A quirk must not depend on which OTHER command ran first (#267) ──


def _quirk_app(tmp_path, scanned: bool):
    """An App whose platform reports the SE fingerprint, optionally pre-scanned."""
    from trcc.app import App
    from trcc.core.models import DeviceInfo

    from .mock_platform import MockPlatform

    platform = MockPlatform(
        [{"type": "lcd", "name": "Frozen Warframe SE", "vid": "0416",
          "pid": "5302", "pm": 58, "sub": 0, "bcd": "0x0407",
          "reply": "da db dc dd 00 3a 00 00"}],
        tmp_path,
    )
    app = App(platform=platform)
    if scanned:                     # what DiscoverDevices would have cached
        app.connections.remember_scan([DeviceInfo(vid=0x0416, pid=0x5302, bcd_device=0x0407)])
    return app


def test_quirks_resolve_on_a_direct_connect_with_no_prior_discovery(
    tmp_path,
) -> None:
    """Connecting straight to a device must resolve its firmware quirks.

    Quirks are keyed on ``(vid, pid, bcdDevice)`` and only ``DiscoverDevices``
    populated the fingerprint cache — but no CLI wire command runs it.
    ``trcc display color`` / ``load-theme`` / ``led render`` and ``trcc device
    connect`` all go straight to ``ConnectDevice``, so a quirked panel got its
    quirks in the GUI and none at all from the CLI.  For the Frozen Warframe SE
    that meant being sent the very init packet its quirk exists to suppress:
    the firmware reboots on it, and the frame then goes to a device that is no
    longer listening — "153600 bytes sent", blank screen (#267).

    MUTATION CHECK: drop the enumerate-when-missing branch in
    ``Connections._quirks_for`` and this fails — every quirk flag comes back False.
    """
    app = _quirk_app(tmp_path, scanned=False)

    quirks = app.connections._quirks_for(0x0416, 0x5302)

    assert quirks.skip_init, "the SE's init packet reboots it — must be skipped"
    assert quirks.hid_reports and quirks.short_handshake
    assert quirks.portrait_native and quirks.single_session


def test_a_prior_discovery_is_still_honoured_and_costs_no_rescan(
    tmp_path,
) -> None:
    """The GUI path already cached the fingerprint at splash — resolving quirks
    must use it and not enumerate USB again on every connect."""
    app = _quirk_app(tmp_path, scanned=True)
    scans = 0
    real = app.platform.scan_devices

    def counting_scan():
        nonlocal scans
        scans += 1
        return real()

    app.platform.scan_devices = counting_scan

    quirks = app.connections._quirks_for(0x0416, 0x5302)

    assert quirks.skip_init
    assert scans == 0, "a cached fingerprint must not trigger an enumeration"


def test_an_unknown_fingerprint_still_yields_no_quirks(tmp_path) -> None:
    """Enumerating must not invent quirks for a device that has none —
    the empty default is still the answer for an unlisted fingerprint."""
    app = _quirk_app(tmp_path, scanned=False)

    quirks = app.connections._quirks_for(0x0402, 0x3922)     # a SCSI panel, no quirks

    assert not quirks.skip_init and not quirks.hid_reports


def test_a_missing_hidapi_does_not_break_a_connect_that_does_not_need_it(
    tmp_path, monkeypatch,
) -> None:
    """The transport override is opt-in, so hidapi only matters if it is used.

    ``hid_reports`` used to switch the transport on fingerprint alone, before
    any handshake — so every ``0416:5302`` firmware 4.07 panel was forced onto
    hidapi whether or not it needed it, and a missing or wrong ``hid`` module
    (#244, #253) failed the connect outright.  The ordinary transport now goes
    first, so a panel it can serve never touches hidapi at all.

    MUTATION CHECK: make ``attach`` build the quirk transport unconditionally
    again and this fails — the connect comes back not-ok with an ImportError
    message.
    """
    from trcc.core.commands import ConnectDevice

    monkeypatch.setattr(
        "trcc.adapters.device.transport.HIDAPI_AVAILABLE", False, raising=False)
    app = _quirk_app(tmp_path, scanned=False)

    result = app.dispatch(ConnectDevice(key="0416:5302"))

    assert result.ok, f"ordinary transport should have served this: {result.message}"


def test_the_quirk_transport_is_tried_only_after_the_ordinary_one_fails(
    tmp_path, monkeypatch,
) -> None:
    """The unproven path goes second, so it can only ever help.

    That fingerprint is shared by several different panels; at least one
    handshakes correctly on the ordinary transport at its true landscape size
    (#267), while the override has never been confirmed to drive real hardware
    by anyone.  Trying it first could take away a path that was working, so a
    failed handshake earns it exactly one retry.

    MUTATION CHECK: drop the retry from ``_handshake_with_quirk_retry`` and
    this fails — the connect reports the first failure instead of recovering.
    """
    from trcc.adapters.device.hid_lcd import HidLcd
    from trcc.core.commands import ConnectDevice
    from trcc.core.errors import HandshakeError

    # The override transport comes from MockPlatform, scripted like the
    # ordinary one, so no hidapi is needed for a test about the RETRY.
    app = _quirk_app(tmp_path, scanned=False)
    real_connect = HidLcd.connect
    attempts = []

    def failing_first(self):
        attempts.append(self)
        if len(attempts) == 1:
            raise HandshakeError("ordinary transport said nothing")
        return real_connect(self)

    monkeypatch.setattr(HidLcd, "connect", failing_first)

    result = app.dispatch(ConnectDevice(key="0416:5302"))

    assert len(attempts) == 2, "the override should have earned one retry"
    assert attempts[0] is not attempts[1], "the retry must rebuild the device"
    assert result.ok, f"the retry should have recovered: {result.message}"


def test_the_quirk_transport_is_opened_by_the_platform(tmp_path, monkeypatch) -> None:
    """The override transport comes from the Platform, so a stand-in scripts it.

    MUTATION CHECK: build ``HidApiTransport`` in ``Connections.attach`` again -> the
    sentinel below raises.
    """
    import trcc.adapters.device.transport as transport_mod

    def real_hidapi(*a, **k):
        raise AssertionError("a real hidapi transport was built")

    monkeypatch.setattr(transport_mod, "HidApiTransport", real_hidapi)
    app = _quirk_app(tmp_path, scanned=True)
    asked: list[dict] = []
    opener = app.platform.open_transport

    def spy(*a, **k):
        asked.append(k)
        return opener(*a, **k)

    monkeypatch.setattr(app.platform, "open_transport", spy)

    app.connections.attach(0x0416, 0x5302, quirk_transport=True)

    assert asked and asked[-1].get("hid_reports") is True


def test_the_quirk_retry_keeps_what_the_panel_shows(tmp_path, monkeypatch) -> None:
    """The retry rebuilds the DEVICE; the theme it was showing is not its to drop.

    MUTATION CHECK: ``app.detach`` before the retry again and a reconnect of a
    quirked panel comes back with no theme -- and no cast, slideshow or stream.
    """
    from pathlib import Path

    from trcc.adapters.device.hid_lcd import HidLcd
    from trcc.core.commands import ConnectDevice
    from trcc.core.errors import HandshakeError
    from trcc.core.models import Theme

    app = _quirk_app(tmp_path, scanned=False)
    real_connect = HidLcd.connect
    attempts: list[object] = []

    def failing_first(self):
        attempts.append(self)
        if len(attempts) == 1:
            raise HandshakeError("ordinary transport said nothing")
        return real_connect(self)

    monkeypatch.setattr(HidLcd, "connect", failing_first)
    theme = Theme(path=Path("/nonexistent/shown"), name="Shown",
                  resolution=(320, 240))
    app.active_themes["0416:5302"] = theme

    assert app.dispatch(ConnectDevice(key="0416:5302")).ok

    assert app.active_themes.get("0416:5302") is theme
