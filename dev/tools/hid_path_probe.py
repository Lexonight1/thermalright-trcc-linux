"""Which path makes a blank firmware-4.07 panel draw?  (#343, #267)

Some 0416:5302 panels on firmware 4.07 handshake, take every frame without an
error, and show nothing; another with the same ids, firmware, PM, SUB and model
string draws (#346).  Every byte TRCC sends them equals the vendor app's
(2.1.8: UCDevice.cs:1449 init, FormCZTV.cs:4104 header, 512-byte reports).
What differs is how they travel:

* the vendor app writes HID output reports (``UsbHid.dll``: ``WriteFile`` of
  513 bytes) and keeps one read pending on the panel the whole time;
* #228's working script wrote the same chunks through hidapi -- the kernel's
  HID driver stays bound and keeps reading the panel;
* TRCC detaches that driver, writes the chunks raw, and after the handshake
  never reads the panel again.

This tool connects with TRCC's real ``HidLcd`` -- the same handshake and frame
bytes TRCC sends -- and streams a two-colour picture for a while, down ONE path:

    --via bulk               what TRCC does today (the control run)
    --via bulk --poll-in     the same, plus a thread that keeps reading the panel
    --via hidapi             HID output reports through hidapi (needs a hid binding)

Then it prints what the panel sent back.  The person at the panel says what
the screen showed.  Stop TRCC first (``trcc kill``): the panel is one device.

    python3 hid_path_probe.py --via bulk
    python3 hid_path_probe.py --via bulk --poll-in
    python3 hid_path_probe.py --via hidapi

A pipx install runs it with that install's own Python:
``~/.local/share/pipx/venvs/trcc-linux/bin/python hid_path_probe.py ...``.
``--mock`` runs it against the scripted panel in ``tests/mock_platform`` (a
checkout only) -- how the tool itself is checked without hardware.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")      # encoding only
_CHECKOUT = Path(__file__).resolve().parents[2]
if (_CHECKOUT / "src" / "trcc").is_dir():                   # run from a checkout
    sys.path[:0] = [str(_CHECKOUT / "src"), str(_CHECKOUT)]

from trcc.core.errors import TransportError

log = logging.getLogger("hid_path_probe")

#: The panel's IN endpoint as TRCC names it; both transports resolve their own.
_EP_IN = 0x81
#: One report: what the vendor app reads and writes.
_REPORT = 512
#: How long one poll waits -- the vendor app's read never times out; 100 ms
#: keeps a read pending nearly all the time and lets the thread stop promptly.
_POLL_MS = 100
#: TRCC resends a still picture once a second (``start_sender ... interval=1.0``).
_FRAME_INTERVAL_S = 1.0


@dataclass
class InPoller:
    """Keep a read pending on the panel, as the vendor app's ``UsbHidDevice``
    does, and keep what arrives."""
    transport: Any
    messages: list[tuple[float, bytes]] = field(default_factory=list)
    errors: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def start(self) -> None:
        """Begin polling on a daemon thread."""
        log.info("InPoller.start: reading the panel every %d ms", _POLL_MS)
        # A timed-out read is the normal case here, and the pyusb transport
        # logs each one as a WARNING: ten a second would bury the run.
        logging.getLogger("trcc.adapters.device.transport").setLevel(logging.ERROR)
        self._thread = threading.Thread(target=self._run, name="in-poller",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop polling and wait for the thread."""
        log.info("InPoller.stop: %d message(s), %d error(s)",
                 len(self.messages), self.errors)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        """Read until stopped; a timeout is silence, anything else is counted."""
        log.debug("InPoller._run: started")
        started = time.monotonic()
        while not self._stop.is_set():
            try:
                data = self.transport.read(_EP_IN, _REPORT, _POLL_MS)
            except TransportError as e:
                text = str(e)
                if "timed out" not in text.lower() and "Errno 110" not in text:
                    self.errors += 1
                    log.warning("InPoller: read failed: %s", e)
                    if self.errors >= 5:
                        log.warning("InPoller: giving up after 5 errors")
                        return
                continue
            if data:
                at = time.monotonic() - started
                self.messages.append((at, data))
                log.info("InPoller: +%.2fs %d byte(s): %s", at, len(data),
                         data[:32].hex())


@dataclass
class Outcome:
    """What one run did -- printed for the person at the panel to send back."""
    via: str
    poll_in: bool
    firmware: str = "?"
    handshake: str = "not reached"
    frames_ok: int = 0
    frames_failed: int = 0
    error: str = ""
    poller: InPoller | None = None

    def render(self) -> str:
        """The block to paste into the issue."""
        log.debug("Outcome.render: via=%s poll_in=%s", self.via, self.poll_in)
        lines = [
            "---- hid_path_probe ----",
            f"path:      --via {self.via}{' --poll-in' if self.poll_in else ''}",
            f"firmware:  bcdDevice {self.firmware}",
            f"handshake: {self.handshake}",
            f"frames:    {self.frames_ok} sent, {self.frames_failed} failed",
        ]
        if self.error:
            lines.append(f"error:     {self.error}")
        if self.poller is not None:
            got = self.poller.messages
            lines.append(f"panel sent back: {len(got)} message(s), "
                         f"{self.poller.errors} read error(s)")
            lines += [f"  +{at:.2f}s {len(data)} B: {data[:32].hex()}"
                      for at, data in got[:12]]
        lines += ["", "What did the screen show?  (nothing / the red-and-blue "
                  "picture / something else)", "------------------------"]
        return "\n".join(lines)


def _picture(profile: Any) -> bytes:
    """Left half red, right half blue, encoded exactly as TRCC encodes a frame."""
    from trcc.adapters.render.qt import QtRenderer
    log.info("_picture: %dx%d jpeg=%s", profile.width, profile.height, profile.jpeg)
    renderer = QtRenderer()
    surface = renderer.create_surface(profile.width, profile.height,
                                       (0, 0, 255, 255))
    renderer.fill_rect(surface, 0, 0, profile.width // 2, profile.height,
                       (255, 0, 0, 255))
    return renderer.encode_payload(surface, profile)


def _platform(mock: bool, root: Path) -> Any:
    """The real OS platform, or the scripted 4.07 Trofeo for ``--mock``."""
    log.info("_platform: mock=%s", mock)
    if not mock:
        from trcc.adapters.system import current_platform
        return current_platform()
    from tests.mock_platform import MockPlatform
    return MockPlatform([{"type": "lcd", "vid": "0416", "pid": "5302",
                          "pm": 128, "sub": 1, "bcd": "0407"}], root,
                        host_sensors=False)


def _app_is_running() -> bool:
    """True when a TRCC App answers on its socket -- it holds the panel."""
    from trcc.daemon import running_status
    status = running_status()
    log.info("_app_is_running: %s", status is not None)
    return status is not None


def run(via: str, poll_in: bool, seconds: float, key: str, mock: bool) -> Outcome:
    """Connect with TRCC's HidLcd down one path and stream for *seconds*."""
    from trcc.adapters.device import DEVICES
    from trcc.core.models import quirks_for
    from trcc.core.registry import find_product

    log.info("run: via=%s poll_in=%s seconds=%.0f key=%s mock=%s",
             via, poll_in, seconds, key, mock)
    outcome = Outcome(via=via, poll_in=poll_in)
    vid, pid = (int(part, 16) for part in key.split(":"))
    root = Path(tempfile.mkdtemp(prefix="hid_path_probe_"))
    platform = _platform(mock, root)
    found = [d for d in platform.scan_devices() if (d.vid, d.pid) == (vid, pid)]
    info = find_product(vid, pid)
    if not found or info is None:
        outcome.error = f"{key} is not on the USB bus"
        return outcome
    outcome.firmware = f"0x{found[0].bcd_device:04x}"
    transport = platform.open_transport(info.wire, vid, pid,
                                        hid_reports=via == "hidapi")
    device = DEVICES[info.wire](info, transport)
    device.set_quirks(quirks_for(vid, pid, found[0].bcd_device))
    device.set_state_dir(root)            # never the user's own probe memory
    try:
        result = device.connect()
    except Exception as e:                 # the report is the point: say what
        outcome.error = f"connect failed: {type(e).__name__}: {e}"
        log.warning("run: %s", outcome.error)
        return outcome
    profile = device.profile
    if profile is None:
        outcome.error = "connected, but the device resolved no profile"
        device.disconnect()
        return outcome
    outcome.handshake = (f"PM={result.model_id} SUB={result.sub_byte} "
                         f"{profile.width}x{profile.height} "
                         f"{'JPEG' if profile.jpeg else 'RGB565'}")
    poller = InPoller(transport) if poll_in or via == "hidapi" else None
    outcome.poller = poller
    payload = _picture(profile)
    if poller is not None:
        poller.start()
    try:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if device.send(payload):
                outcome.frames_ok += 1
            else:
                outcome.frames_failed += 1
            time.sleep(_FRAME_INTERVAL_S)
    finally:
        if poller is not None:
            poller.stop()
        device.disconnect()
    log.info("run: %d frame(s) ok, %d failed", outcome.frames_ok,
             outcome.frames_failed)
    return outcome


def main() -> int:
    """Parse the path to try, refuse while TRCC holds the panel, run, print."""
    parser = argparse.ArgumentParser(
        description="Stream a picture to a firmware-4.07 panel down one path.")
    parser.add_argument("--via", choices=("bulk", "hidapi"), default="bulk")
    parser.add_argument("--poll-in", action="store_true",
                        help="keep a read pending on the panel, as Windows does")
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--key", default="0416:5302")
    parser.add_argument("--mock", action="store_true",
                        help="the scripted panel in tests/mock_platform (checkout only)")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler("hid_path_probe.log", encoding="utf-8")])
    log.info("main: %s", vars(args))
    if not args.mock and _app_is_running():
        print("TRCC is running and holds the panel.  Run `trcc kill`, then this again.")
        return 2
    print(f"Streaming for {args.seconds:.0f} s -- watch the panel.", flush=True)
    outcome = run(args.via, args.poll_in, args.seconds, args.key, args.mock)
    print(outcome.render())
    return 0 if not outcome.error else 1


if __name__ == "__main__":
    raise SystemExit(main())
