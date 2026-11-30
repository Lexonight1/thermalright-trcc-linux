"""A/B the bytes one TRCC tree writes to a panel -- e.g. a release that drew
against one that does not (#343).

    python3.12 dev/tools/wire_ab.py TREE OUT.json [--vid 0416 --pid 5302
        --pm 128 --sub 1 --bcd 0407]
    python3.12 dev/tools/wire_ab.py --diff A.json B.json
    ... [--image] [--orientation 90]     # what the GUI sends, at an angle

TREE is a checkout (a ``git worktree`` of a tag, or this repo).  The run
imports THAT tree's ``src`` and ``tests/mock_platform``, builds its real App on
a scripted panel, and records every USB write: the connect, then one red
``SendColor`` -- or, with ``--image``, one ``SendImage`` of a picture -- the
render, the encode, the device's framing and the transport's chunks, all of it
the tree's own code.  ``--orientation`` sets the panel's angle first.

A colour is not what the GUI sends.  In v9.9.7/v9.9.8 ``SendColor`` and
``SendImage`` turned a 1280x480 frame 90 at orientation 0 while the GUI's
theme path did not, so a colour-only A/B "proved" the old release sent a
turned picture -- the premise of a fix that turned every such panel (#343,
reverted for #346).  Compare ``--image`` too, and read the JPEG's width x
height, which ``--diff`` prints.  The scan reports the given
``bcdDevice`` on every tree alike (the mock gained a ``"bcd"`` field only after
v9.9.8), so each applies its firmware quirks as on real hardware.

Run it with this repo's venv; each tree is put first on ``sys.path``, so the
venv's editable install never answers for it.

Kept rather than a scratch probe: a "this release worked, that one does not"
report is answered by this diff, not by reading two histories.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any


def _jpeg_size(blob: bytes) -> str:
    """``WxH`` from a frame write's baseline JPEG header, or '' when none."""
    sof = blob.find(b"\xff\xc0")
    if sof < 0:
        return ""
    height, width = int.from_bytes(blob[sof + 5:sof + 7], "big"), \
        int.from_bytes(blob[sof + 7:sof + 9], "big")
    return f"{width}x{height}"


def _test_picture(root: Path) -> Path:
    """A 1280x480 picture with a left and a right half, for ``SendImage``."""
    from PySide6.QtGui import QColor, QImage, QPainter
    image = QImage(1280, 480, QImage.Format.Format_RGB888)
    image.fill(QColor(0, 0, 255))
    painter = QPainter(image)
    painter.fillRect(0, 0, 640, 480, QColor(255, 0, 0))
    painter.end()
    path = root / "wire_ab.png"
    image.save(str(path))
    return path


def _record(tree: Path, out: Path, vid: str, pid: str, pm: int, sub: int,
            bcd: str, silent_until_init: bool, image: bool,
            orientation: int | None) -> None:
    """Drive TREE's App on a scripted panel; write every USB write to OUT."""
    sys.path[:0] = [str(tree / "src"), str(tree)]
    import trcc
    from tests.mock_platform import MockPlatform
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.commands import ConnectDevice, SendColor, SendImage, SetOrientation

    key = f"{vid}:{pid}"
    root = Path(tempfile.mkdtemp(prefix="wire_ab_"))
    platform = MockPlatform([{"vid": vid, "pid": pid, "pm": pm, "sub": sub}], root)
    scan = platform.scan_devices

    def scanned_with_firmware() -> list[Any]:
        return [replace(info, bcd_device=int(bcd, 16)) for info in scan()]

    platform.scan_devices = scanned_with_firmware
    transports: list[Any] = []
    #: Every read and write, in order, on every transport: (op, endpoint, length).
    events: list[tuple[str, int, int]] = []
    opener = platform.open_transport

    def recording_opener(*args: Any, **kwargs: Any) -> Any:
        transport: Any = opener(*args, **kwargs)     # bulk on every tree here
        transports.append(transport)
        read, write = transport.read, transport.write
        written: list[int] = []

        def recorded_read(endpoint: int, length: int, *rest: Any, **kw: Any) -> Any:
            # A real firmware-4.07 panel says nothing until the init packet
            # (HEAD's mock calls it _SilentUntilInit; v9.9.8's mock has none).
            if silent_until_init and not written:
                events.append(("read", endpoint, 0))
                return b""
            data = read(endpoint, length, *rest, **kw)
            events.append(("read", endpoint, len(data or b"")))
            return data

        def recorded_write(endpoint: int, data: Any, *rest: Any, **kw: Any) -> Any:
            events.append(("write", endpoint, len(bytes(data))))
            written.append(endpoint)
            return write(endpoint, data, *rest, **kw)

        transport.read, transport.write = recorded_read, recorded_write
        return transport

    platform.open_transport = recording_opener
    app = App(platform, renderer=QtRenderer())
    connect = app.dispatch(ConnectDevice(key=key))
    if orientation is not None:
        turned = app.dispatch(SetOrientation(key=key, degrees=orientation))
        print(f"orientation {orientation}: ok={turned.ok}")
    # "connect" is everything BEFORE the send: with --orientation that
    # includes whatever SetOrientation itself wrote.
    marks = [len(t.writes) for t in transports]
    connect_events = len(events)
    color = (app.dispatch(SendImage(key=key, path=_test_picture(root))) if image
             else app.dispatch(SendColor(key=key, r=255, g=0, b=0)))
    phases: dict[str, list[dict[str, Any]]] = {"connect": [], "frame": []}
    for transport, mark in zip(transports, marks, strict=False):
        for i, (endpoint, payload) in enumerate(transport.writes):
            phases["connect" if i < mark else "frame"].append({
                "ep": endpoint, "len": len(payload),
                "sha": hashlib.sha256(payload).hexdigest()[:16],
                "head": payload[:64].hex()})
    for transport in transports[len(marks):]:              # opened by the send
        phases["frame"] += [{"ep": e, "len": len(p),
                             "sha": hashlib.sha256(p).hexdigest()[:16],
                             "head": p[:64].hex()} for e, p in transport.writes]
    first = next((payload for t, m in zip(transports, marks, strict=False)
                  for _endpoint, payload in t.writes[m:m + 1]), b"")
    out.write_text(json.dumps({
        "tree": str(tree), "version": trcc.__version__,
        "sent": "image" if image else "color", "orientation": orientation,
        "jpeg_size": _jpeg_size(first),
        "connect": {"ok": connect.ok, "message": connect.message},
        "send": {"ok": color.ok, "message": color.message},
        "transports": len(transports), **phases,
        # The whole first frame write: the device header and the JPEG's own
        # (density, quant tables, sampling factors) -- where encoders differ.
        "first_frame_write": first.hex(),
        "events": {"connect": events[:connect_events], "frame": events[connect_events:]},
    }, indent=1), encoding="utf-8")
    app.close()
    print(f"{trcc.__version__}: connect ok={connect.ok}, send ok={color.ok}, "
          f"jpeg {_jpeg_size(first) or 'none'}, "
          f"{len(phases['connect'])} connect write(s), "
          f"{len(phases['frame'])} frame write(s) -> {out}")


def _diff(a: Path, b: Path) -> None:
    """Print where two recordings first disagree, phase by phase."""
    left, right = (json.loads(p.read_text(encoding="utf-8")) for p in (a, b))
    print(f"A {left['version']}  vs  B {right['version']}")
    for name, side in (("A", left), ("B", right)):
        print(f"  {name}: sent {side.get('sent', 'color')} at orientation "
              f"{side.get('orientation')}, jpeg {side.get('jpeg_size') or 'not recorded'}")
    for key in ("connect", "send"):
        print(f"  {key}: A {left[key]}  B {right[key]}")
    for phase in ("connect", "frame"):
        la, lb = left[phase], right[phase]
        print(f"== {phase}: A {len(la)} write(s), {sum(w['len'] for w in la)} bytes"
              f" | B {len(lb)} write(s), {sum(w['len'] for w in lb)} bytes")
        for i, (wa, wb) in enumerate(zip(la, lb, strict=False)):
            if wa != wb:
                print(f"  first difference at write {i}:")
                print(f"    A ep=0x{wa['ep']:02x} len={wa['len']} {wa['head']}")
                print(f"    B ep=0x{wb['ep']:02x} len={wb['len']} {wb['head']}")
                break
        else:
            if len(la) != len(lb):
                print(f"  same up to write {min(len(la), len(lb))}, then counts differ")
            else:
                print("  identical")
    for phase in ("connect", "frame"):
        ea = [tuple(e) for e in left.get("events", {}).get(phase, [])]
        eb = [tuple(e) for e in right.get("events", {}).get(phase, [])]
        reads = (sum(e[0] == "read" for e in ea), sum(e[0] == "read" for e in eb))
        same = "same order" if ea == eb else "DIFFERENT order"
        print(f"== {phase} reads+writes: A {len(ea)} ({reads[0]} reads) | "
              f"B {len(eb)} ({reads[1]} reads) -- {same}")
        if ea != eb:
            first = next(i for i in range(min(len(ea), len(eb)) + 1)
                         if i >= len(ea) or i >= len(eb) or ea[i] != eb[i])
            print(f"  first divergence at event {first}: A {ea[first:first + 3]}"
                  f"  B {eb[first:first + 3]}")
    a0, b0 = (bytes.fromhex(x.get("first_frame_write", "")) for x in (left, right))
    spots = [i for i, (x, y) in enumerate(zip(a0, b0, strict=False)) if x != y]
    print(f"== first frame write, byte by byte: {len(spots)} differ"
          f"{' at ' + str(spots[:24]) if spots else ''}")
    for name, blob in (("A", a0), ("B", b0)):
        sof = blob.find(b"\xff\xc0")
        if sof >= 0:
            comps = blob[sof + 9]
            factors = [f"{blob[sof + 10 + 3 * c + 1]:02x}" for c in range(comps)]
            print(f"  {name} SOF0 at {sof}: {_jpeg_size(blob)}, {comps} components, "
                  f"sampling {factors}")


def main() -> int:
    parser = argparse.ArgumentParser(description="A/B the bytes one TRCC tree writes to a panel.")
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--diff", action="store_true")
    parser.add_argument("--vid", default="0416")
    parser.add_argument("--pid", default="5302")
    parser.add_argument("--pm", type=int, default=128)
    parser.add_argument("--sub", type=int, default=1)
    parser.add_argument("--bcd", default="0407")
    parser.add_argument("--image", action="store_true",
                        help="send a picture (SendImage) instead of a red fill")
    parser.add_argument("--orientation", type=int, choices=(0, 90, 180, 270),
                        help="set the panel's orientation before the send")
    parser.add_argument("--silent-until-init", action="store_true",
                        help="reads answer nothing until the first write, as a "
                             "real firmware-4.07 panel does")
    args = parser.parse_args()
    if args.diff:
        _diff(*args.paths)
    else:
        tree, out = args.paths
        _record(tree.resolve(), out, args.vid, args.pid, args.pm, args.sub, args.bcd,
                args.silent_until_init, args.image, args.orientation)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
