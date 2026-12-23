"""A web media source plays live, on the screencast's chain.

``SetMediaPlayer`` with a URL used to record it and play nothing -- worse, it
recorded it OVER a playing background video, which kept playing while the App
said "media", and a restart then showed nothing (driven 2026-09-30).  A URL
now plays: ``StreamReader`` runs ffmpeg on it, ``SourceDriver`` ticks
``CaptureSourceFrame``, and ``SendScreencastFrame`` composites each frame under
the theme -- the chain a screencast already runs.
"""
from __future__ import annotations

import functools
import http.server
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FakeMic, show_a_theme
from tests.mock_platform import MockPlatform
from trcc.adapters.infra.logging import PublicFormatter
from trcc.adapters.media.ffmpeg import FfmpegTool
from trcc.adapters.media.stream import StreamReader, explain_failure
from trcc.adapters.render.qt import QtRenderer
from trcc.app import App
from trcc.core._safe import shown_address
from trcc.core.commands import (
    CaptureSourceFrame,
    ConnectDevice,
    GenerateDebugReport,
    LcdSnapshot,
    LoadTheme,
    PlayVideo,
    RestoreDeviceState,
    SaveTheme,
    SetMediaPlayer,
)
from trcc.core.events import ErrorOccurred
from trcc.core.models import PanelSource, RawFrame, ThemeBackground
from trcc.core.ports import CaptureNotReady, FrameSource
from trcc.services.media import MediaService
from trcc.services.send_workers import SendWorkers
from trcc.services.source_driver import cadence_owner, task_key

_KEY = "0402:3922"
_SPEC = {"vid": "0402", "pid": "3922", "fbl": 100}
_URL = "https://example.test/live.m3u8"


# ── The App, with a fake reader: no ffmpeg, no network ───────────────


class _FakeReader(FrameSource):
    """What ``StreamReader`` promises, scripted -- a real ``FrameSource``,
    so it is held in the panel's live slot exactly as the real one is."""

    def __init__(self, url: str, size: tuple[int, int], fps: int) -> None:
        self.url = self.name = url
        self.size, self.closed = size, False
        self.fail: str = ""
        self.ready = True

    def latest(self) -> RawFrame:
        if self.fail:
            raise OSError(self.fail)
        if not self.ready:
            raise CaptureNotReady("buffering")
        w, h = self.size
        return RawFrame(data=b"\x40" * (w * h * 3), width=w, height=h)

    def close(self) -> None:
        self.closed = True


class _FakeStreams(FfmpegTool):
    """The ffmpeg tool, its web streams the scripted :class:`_FakeReader`."""

    def stream(self, url: str, size: tuple[int, int], fps: int) -> FrameSource:
        return _FakeReader(url, size, fps)


def fake_web_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every ``FfmpegTool`` streams the scripted reader -- for a test whose
    App a shared fixture built, so it cannot be handed ``_FakeStreams``."""
    monkeypatch.setattr(FfmpegTool, "stream", _FakeStreams.stream)


@pytest.fixture
def tasks() -> list[str]:
    """The key of every task ``app`` was handed, in order."""
    return []


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        tasks: list[str]) -> Iterator[App]:
    import trcc.core.toolchain as toolchain

    monkeypatch.setattr(toolchain, "present", lambda tool: True)
    # The real threaded scheduler, so a queued send reaches the wire on the
    # sender's thread (``_wire_grows`` waits for it); the stream DRIVER is recorded instead of run, so each test
    # dispatches its own ticks and nothing races it.
    monkeypatch.setattr(SendWorkers, "add_task", lambda self, task: tasks.append(task.key))
    app = App(MockPlatform([_SPEC], tmp_path), renderer=QtRenderer(),
              video_tool=_FakeStreams(), audio=FakeMic())
    assert app.dispatch(ConnectDevice(key=_KEY)).ok
    show_a_theme(app, _KEY)
    yield app
    app.close()


def _reader(app: App) -> Any:
    return app.media.live(_KEY, PanelSource.MEDIA)


def _wire(app: App) -> list[Any]:
    """What this panel's own (scripted) transport was sent."""
    return app.devices[_KEY]._transport.sent


def _wire_grows(app: App, past: int, timeout: float = 5.0) -> bool:
    """Whether the panel's wire passes *past* writes within *timeout* -- the
    per-frame send is fire-and-forget, so the frame lands on the sender's thread."""
    import time
    deadline = time.monotonic() + timeout
    while len(_wire(app)) <= past:
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def _source(app: App) -> str:
    return app.dispatch(LcdSnapshot(key=_KEY)).display_source


def test_a_url_plays_as_a_live_stream(app: App, tasks: list[str]) -> None:
    result = app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))

    assert (result.ok, result.playing) == (True, True)
    assert _reader(app).url == _URL
    profile = app.devices[_KEY].profile
    assert profile is not None
    assert _reader(app).size == profile.resolution
    assert _source(app) == "media"
    assert tasks == [task_key(_KEY, PanelSource.MEDIA)], "no driver ticks the stream"


def test_a_tick_puts_the_stream_s_frame_on_the_panel(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    sent = len(_wire(app))

    result = app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA))

    assert result.ok, result.message
    assert _wire_grows(app, sent), "no frame reached the wire"


def _decode_without_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every video loads as one black frame -- no ffmpeg needed."""
    from tests.test_video_playback import _encoded_frame
    from trcc.services.media import Playback

    def fake_load(self: Any, device_key: str, path: Path, size: Any, **_k: Any) -> Any:
        self._playbacks[device_key] = Playback(frames=[_encoded_frame(0xFF000000, 320, 320)])
        return self._playbacks[device_key]
    monkeypatch.setattr(MediaService, "load_video", fake_load)


def test_the_url_stops_what_played_before(
    app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trap: the URL was recorded over a playing video, which played on."""
    _decode_without_ffmpeg(monkeypatch)
    clip = tmp_path / "bg.mp4"
    clip.write_bytes(b"\x00")
    app.dispatch(PlayVideo(key=_KEY, path=clip))

    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))

    assert app.media.playback(_KEY) is None, "the old video kept playing"
    assert app.settings.for_device(_KEY).chosen_file is None


@pytest.mark.parametrize("uri", ["file:///etc/passwd", "data://x", "ftp://h/v.mp4"])
def test_only_web_schemes_are_opened(app: App, uri: str) -> None:
    """``file:///`` has a ``://`` too: it must not reach ffmpeg."""
    result = app.dispatch(SetMediaPlayer(key=_KEY, uri=uri))

    assert not result.ok
    assert _reader(app) is None
    assert app.settings.for_device(_KEY).chosen_media is None


def test_another_source_ends_the_stream_within_a_tick(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    reader = _reader(app)
    app.settings.set_background(_KEY, ThemeBackground())   # what any other choice does

    app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA))

    assert reader.closed and _reader(app) is None


def test_clearing_ends_the_stream(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    reader = _reader(app)

    app.dispatch(SetMediaPlayer(key=_KEY, uri=""))

    assert reader.closed and _reader(app) is None
    assert _source(app) == "background"


def test_a_failed_stream_ends_and_says_why(app: App) -> None:
    heard: list[str] = []
    app.events.subscribe(ErrorOccurred, lambda e: heard.append(e.message))
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    _reader(app).fail = "404 Not Found"

    result = app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA))

    assert not result.ok
    assert heard == ["404 Not Found"]
    assert _reader(app) is None and _source(app) == "background"


#: A camera, as its owner types it: the password before the site, a key after.
_CAMERA = "rtsp://admin:hunter2@cam.example/live?token=s3cret"
_SECRETS = ("hunter2", "s3cret")


def _telling(lines: list[str]) -> list[str]:
    return [line for line in lines if any(word in line for word in _SECRETS)]


def test_a_cameras_password_stays_out_of_the_log_and_the_report(
        app: App, caplog: pytest.LogCaptureFixture) -> None:
    """A report is posted in a public issue.  Played, ticked, saved in a
    theme, loaded again, restored, failed and cleared: no line and no part of
    the report holds the password or the key, while ffmpeg is still handed
    the whole address.  A line an older TRCC wrote is cleaned in the report.
    MUTATION CHECK: drop the first of ``ADDRESS_HIDES``, or the second; drop
    ``public.lines`` from the report's log tail."""
    caplog.set_level(5)
    caplog.set_level(5, logger="trcc.frame")
    log_file = app.platform.paths().log_file()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(
        f"2026-12-01 10:00:00 [1] INFO trcc.core.commands.background:x:71: "
        f"SetMediaPlayer.execute: key={_KEY} uri='{_CAMERA}'\n", encoding="utf-8")

    assert app.dispatch(SetMediaPlayer(key=_KEY, uri=_CAMERA)).ok
    assert _reader(app).url == _CAMERA
    assert app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA)).ok
    saved = app.dispatch(SaveTheme(key=_KEY, name="Front door"))
    assert saved.ok, saved.message
    app.media.close_live(_KEY, PanelSource.MEDIA)
    assert app.dispatch(RestoreDeviceState(key=_KEY)).ok
    assert app.dispatch(LoadTheme(key=_KEY, path=Path(saved.theme_path))).ok
    assert _reader(app).url == _CAMERA
    _reader(app).fail = f"No picture from {shown_address(_CAMERA)}."
    assert not app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA)).ok
    assert app.dispatch(SetMediaPlayer(key=_KEY, uri=_CAMERA)).ok
    report = app.dispatch(GenerateDebugReport()).rendered_text
    app.dispatch(SetMediaPlayer(key=_KEY, uri=""))

    said = [PublicFormatter("%(name)s: %(message)s").format(r) for r in caplog.records]
    assert any("rtsp://admin:***@cam.example/live?…" in line for line in said)
    assert _telling(said) == []
    assert "uri='rtsp://admin:***@cam.example/live?…'" in report
    assert "rtsp://admin:***@cam.example/live?…" in report.split("## Settings", 1)[1]
    assert _telling(report.splitlines()) == []


def test_buffering_is_not_a_failure(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    _reader(app).ready = False

    assert app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA)).ok
    assert _reader(app) is not None


def test_a_pushed_image_holds_the_stream_off_the_panel(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    app.held.add(_KEY)
    sent = len(_wire(app))

    app.dispatch(CaptureSourceFrame(key=_KEY, kind=PanelSource.MEDIA))

    assert len(_wire(app)) == sent


def test_a_stream_owns_the_panel_s_cadence(app: App) -> None:
    """So the metrics tick does not render the theme over it."""
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    assert cadence_owner(app, _KEY) == "media"


def test_restore_resumes_the_stream(app: App) -> None:
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    app.media.close_live(_KEY, PanelSource.MEDIA)                     # what a restart leaves

    assert app.dispatch(RestoreDeviceState(key=_KEY)).ok
    assert _reader(app) is not None and _reader(app).url == _URL


def test_disconnect_ends_the_stream(app: App) -> None:
    """Letting the panel go (a disconnect, quitting) ends what plays on it."""
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    reader = _reader(app)

    app.detach(_KEY)

    assert reader.closed and _reader(app) is None
    assert task_key(_KEY, PanelSource.MEDIA) == "live:media:" + _KEY


def test_a_blink_keeps_the_stream(app: App) -> None:
    """A panel that blinks -- a wake, a replug -- loses its wire, not its source.

    MUTATION CHECK: close the stream in ``SendWorkers.stop`` again and every wake
    ends the stream for good, as it did until 2026-10-06.
    """
    app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL))
    reader = _reader(app)

    app.senders.stop(_KEY)

    assert _reader(app) is reader and not reader.closed


# ── The reader itself, with real ffmpeg on loopback ──────────────────

_needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None,
                                   reason="ffmpeg is not installed")


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    """A 2 s test clip served over HTTP on loopback."""
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=duration=2:size=160x120:rate=16",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _wait_for(check: Any, timeout: float = 10.0) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            return check()
        except CaptureNotReady:
            time.sleep(0.05)
    raise AssertionError("timed out")


@_needs_ffmpeg
def test_the_reader_yields_frames_at_the_panel_s_size(served: str) -> None:
    reader = StreamReader(f"{served}/clip.mp4", (64, 48), 16)
    try:
        frame = _wait_for(reader.latest)
        assert (frame.width, frame.height, len(frame.data)) == (64, 48, 64 * 48 * 3)
    finally:
        reader.close()
    assert reader._proc is not None and reader._proc.poll() is not None, (
        "close() left ffmpeg running")


def _failure_of(url: str) -> str:
    """What a reader on *url* tells the user, with real ffmpeg."""
    reader = StreamReader(url, (64, 48), 16)
    try:
        with pytest.raises(OSError) as caught:
            _wait_for(reader.latest, timeout=30.0)
    finally:
        reader.close()
    return str(caught.value)


@_needs_ffmpeg
def test_a_missing_source_says_why(served: str) -> None:
    assert _failure_of(f"{served}/missing.mp4") == (
        '127.0.0.1 answered "404 Not Found": the link is wrong, expired or private.')


@_needs_ffmpeg
def test_a_web_page_is_called_one(served: str, tmp_path: Path) -> None:
    """A YouTube link is a web page, and ffmpeg's "Invalid data found" was
    all the user got (2026-11-03)."""
    (tmp_path / "watch.html").write_text("<html><body>a page</body></html>",
                                         encoding="utf-8")
    url = f"{served}/watch.html"
    assert _failure_of(url) == (
        f"There's no video at {url}. A YouTube or other web page isn't a video: "
        "use a direct link to the file (.mp4, .m3u8) or a stream (rtsp://).")


@_needs_ffmpeg
def test_a_refused_connection_says_so() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert _failure_of(f"http://127.0.0.1:{port}/x.mp4") == (
        "127.0.0.1 refused the connection: nothing is serving video at that address.")


@_needs_ffmpeg
def test_a_host_that_does_not_exist_is_named() -> None:
    """ffmpeg names the host four lines from the end; a three-line tail lost
    it, and the user was told a missing host was a web page."""
    assert _failure_of("http://no-such-host.invalid/x.mp4") == (
        "Can't find no-such-host.invalid: check the address and your internet connection.")


#: ffmpeg's last lines, as ``_one_run`` joins them, for each kind of link.
#: Captured verbatim from ffmpeg 7.1 on 2026-11-03 (only the addresses after
#: ``@`` normalised) -- all but ``unmeasured``, which is made up on purpose: it
#: stands for any error not measured here, which must be quoted, not guessed.
_FFMPEG_SAID = {
    "youtube-embed": (
        "https://www.youtube.com/embed/lxyKIWGqP00",
        "[in#0 @ 0x55d0c0de0000] Error opening input: Input/output error Error opening input "
        "file https://www.youtube.com/embed/lxyKIWGqP00. Error opening input files: "
        "Input/output error",
        "There's no video at https://www.youtube.com/embed/lxyKIWGqP00. A YouTube or other "
        "web page isn't a video: use a direct link to the file (.mp4, .m3u8) or a stream "
        "(rtsp://)."),
    "youtube-watch": (
        "https://www.youtube.com/watch?v=lxyKIWGqP00",
        "[in#0 @ 0x55d0c0de0000] Error opening input: Invalid data found when processing "
        "input Error opening input file https://www.youtube.com/watch?v=lxyKIWGqP00. Error "
        "opening input files: Invalid data found when processing input",
        "There's no video at https://www.youtube.com/watch?v=lxyKIWGqP00. A YouTube or other "
        "web page isn't a video: use a direct link to the file (.mp4, .m3u8) or a stream "
        "(rtsp://)."),
    "404": (
        "https://download.blender.org/peach/nope.mp4",
        "[in#0 @ 0x55d0c0de0000] Error opening input: Server returned 404 Not Found Error "
        "opening input file https://download.blender.org/peach/nope.mp4. Error opening input "
        "files: Server returned 404 Not Found",
        'download.blender.org answered "404 Not Found": the link is wrong, expired or '
        "private."),
    "403": (
        "https://commondatastorage.googleapis.com/x/BigBuckBunny.mp4",
        "[in#0 @ 0x55d0c0de0000] Error opening input: Server returned 403 Forbidden (access "
        "denied) Error opening input file https://commondatastorage.googleapis.com/x/"
        "BigBuckBunny.mp4. Error opening input files: Server returned 403 Forbidden (access "
        "denied)",
        'commondatastorage.googleapis.com answered "403 Forbidden": the link is wrong, '
        "expired or private."),
    "no-host": (
        "https://no-such-host-trcc.invalid/x.mp4",
        "[tcp @ 0x55d0c0de0000] Failed to resolve hostname no-such-host-trcc.invalid: Name or "
        "service not known [in#0 @ 0x55d0c0de0000] Error opening input: Input/output error "
        "Error opening input file https://no-such-host-trcc.invalid/x.mp4. Error opening "
        "input files: Input/output error",
        "Can't find no-such-host-trcc.invalid: check the address and your internet "
        "connection."),
    "refused": (
        "https://127.0.0.1:9/x.mp4",
        "[tcp @ 0x55d0c0de0000] Connection to tcp://127.0.0.1:9 failed: Connection refused "
        "[in#0 @ 0x55d0c0de0000] Error opening input: Connection refused Error opening input "
        "file https://127.0.0.1:9/x.mp4. Error opening input files: Connection refused",
        "127.0.0.1 refused the connection: nothing is serving video at that address."),
    "timed-out": (
        "http://10.255.255.1/x.mp4",
        "[tcp @ 0x55d0c0de0000] Connection to tcp://10.255.255.1:80 failed: Connection timed "
        "out [in#0 @ 0x55d0c0de0000] Error opening input: Connection timed out Error opening "
        "input file http://10.255.255.1/x.mp4. Error opening input files: Connection timed "
        "out",
        "10.255.255.1 didn't answer: check the address and your connection."),
    "unmeasured": (
        "https://example.test/clip.mkv",
        "[vist#0:0 @ 0x55d0c0de0000] Decoding error: Function not implemented",
        "No picture from https://example.test/clip.mkv: ffmpeg said [vist#0:0 @ "
        "0x55d0c0de0000] Decoding error: Function not implemented"),
}


@pytest.mark.parametrize("case", _FFMPEG_SAID)
def test_each_failure_is_told_in_plain_words(case: str) -> None:
    url, stderr, told = _FFMPEG_SAID[case]
    assert explain_failure(url, stderr) == told


def test_ffmpeg_may_not_open_local_files_for_a_stream() -> None:
    """The scheme allow-list stops a ``file://`` URL; this stops a remote
    playlist that points ffmpeg at a local file."""
    reader = StreamReader.__new__(StreamReader)
    reader.url, reader._size, reader._fps = _URL, (8, 8), 16
    cmd = reader._command()

    allowed = cmd[cmd.index("-protocol_whitelist") + 1].split(",")
    assert {"file", "concat", "subfile", "pipe", "data"}.isdisjoint(allowed)
    assert cmd.index("-protocol_whitelist") < cmd.index("-i")


# ── Every UI can start it, and every UI shows it (item 1c) ───────────
#
# The App streamed, and only the CLI and API could start it; qtgui had no
# media player at all, the gui opened files only, and neither qtgui nor the
# CLI's text said what the panel was showing.


@pytest.fixture
def qtgui_panel(app: App, qtbot: Any) -> Any:
    from trcc.ui.bus_bridge import BusBridge
    from trcc.ui.qtgui.panels.display_panel import DisplayPanel

    panel = DisplayPanel(app, BusBridge(app.events))
    qtbot.addWidget(panel)
    qtbot.waitUntil(lambda: panel._picker.current_key() == _KEY)
    panel._show_state()
    return panel


def test_qtgui_plays_a_url_and_says_so(app: App, qtgui_panel: Any, qtbot: Any) -> None:
    assert qtgui_panel._showing.text() == "the theme's background"
    assert not qtgui_panel._media._close.isEnabled()

    qtgui_panel._media._source.setText(_URL)
    qtgui_panel._media._on_play()
    qtbot.wait(50)

    assert _reader(app).url == _URL
    assert qtgui_panel._showing.text() == f"the media player: {_URL}"
    assert qtgui_panel._media._close.isEnabled()

    qtgui_panel._media._on_close()
    qtbot.wait(50)
    assert _reader(app) is None
    assert qtgui_panel._showing.text() == "the theme's background"


def test_qtgui_shows_a_cast_another_ui_started(
    app: App, qtgui_panel: Any, qtbot: Any,
) -> None:
    from trcc.core.commands import StartScreencast

    assert app.dispatch(StartScreencast(key=_KEY, x=0, y=0, w=32, h=32)).ok
    qtbot.wait(50)

    assert qtgui_panel._showing.text() == "a screen cast"


def test_qtgui_browse_fills_the_field(
    qtgui_panel: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *a, **k: ("/videos/clip.mp4", ""))

    qtgui_panel._media._on_browse()

    assert qtgui_panel._media._source.text() == "/videos/clip.mp4"


def test_the_gui_web_video_action_streams_it(
    app: App, qtbot: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QInputDialog

    from trcc.ui.gui.lcd_handler import LCDHandler
    from trcc.ui.gui.trcc_app import TRCCApp

    win = TRCCApp(app=app)
    qtbot.addWidget(win)
    win.replay_initial_devices()
    handler = win._handlers[_KEY]
    assert isinstance(handler, LCDHandler)
    qtbot.waitUntil(lambda: handler._pm.ui_active)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (f" {_URL} ", True))

    win.uc_theme_setting.video_panel.action_requested.emit("VideoUrl")
    qtbot.wait(50)

    assert _reader(app).url == _URL
    assert win.uc_theme_setting.video_panel.toggle_btn.isChecked()
    assert "Web Video" in [key for _label, key in win.uc_theme_setting._labels]
    win.close()


def test_the_cli_text_says_what_is_showing(
    tmp_path: Path, cli_runner: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import trcc.core.toolchain as toolchain
    from trcc.ui.cli import _ctx
    from trcc.ui.cli.main import app as cli

    from .conftest import _CliRenderer

    fake_web_streams(monkeypatch)
    monkeypatch.setattr(toolchain, "present", lambda tool: True)
    monkeypatch.setattr(SendWorkers, "add_task", lambda self, task: None)
    _ctx.set_platform(MockPlatform([_SPEC], tmp_path))
    _ctx.set_renderer(_CliRenderer())
    try:
        assert cli_runner.invoke(cli, ["display", "media-player", _KEY, _URL]).exit_code == 0
        out = cli_runner.invoke(cli, ["display", "snapshot", _KEY]).output
        status = cli_runner.invoke(cli, ["status"]).output
    finally:
        _ctx.get_app.cache_clear()
        _ctx._platform_override = None
        _ctx._renderer_override = None

    assert f"  showing          the media player: {_URL}" in out.splitlines()
    assert f"  showing:          the media player: {_URL}" in status.splitlines()


# ── one live picture per panel ────────────────────────────────────────────


def test_a_panel_has_one_live_picture_and_a_new_one_ends_the_last() -> None:
    """The slot is the exclusivity: a module's picture replacing a stream
    closes the stream, whoever asked."""
    from trcc.services.media import MediaService

    media = MediaService(video_tool=FfmpegTool())
    stream, visual = _FakeReader("rtsp://cam/live", (8, 8), 16), _FakeReader("v", (8, 8), 16)
    media.open_live(_KEY, PanelSource.MEDIA, stream)
    media.open_live(_KEY, PanelSource.MODULE, visual)
    assert (stream.closed, media.live(_KEY), media.live_kind(_KEY)) == (
        True, visual, PanelSource.MODULE)


def test_one_kind_never_reaches_or_ends_another_kinds_picture() -> None:
    """A module asking after its own source gets nothing when a stream holds
    the panel, and a stale stream tick closing "its" stream cannot end the
    module's picture.

    MUTATION CHECK: drop the kind test in ``close_live`` and the module's
    picture is closed by the stream's tick."""
    from trcc.services.media import MediaService

    media = MediaService(video_tool=FfmpegTool())
    visual = _FakeReader("visual", (8, 8), 16)
    media.open_live(_KEY, PanelSource.MODULE, visual)
    assert media.live(_KEY, PanelSource.MEDIA) is None
    media.close_live(_KEY, PanelSource.MEDIA)
    assert (visual.closed, media.live(_KEY, PanelSource.MODULE)) == (False, visual)


def test_a_stream_is_not_played_under_the_themes_video(
    app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stream unloads and chooses next.  A user's Stop there would end the
    chosen video and bring the theme's own back -- a second sender on the
    panel, under the stream."""
    from tests.conftest import renderable_theme
    from trcc.core.commands import LoadTheme

    _decode_without_ffmpeg(monkeypatch)
    theme = renderable_theme(tmp_path / "themes", "Vid")
    (theme / "Theme.mp4").write_bytes(b"\x00")
    assert app.dispatch(LoadTheme(key=_KEY, path=theme)).ok
    clip = tmp_path / "bg.mp4"
    clip.write_bytes(b"\x00")
    assert app.dispatch(PlayVideo(key=_KEY, path=clip)).ok          # a choice to end

    assert app.dispatch(SetMediaPlayer(key=_KEY, uri=_URL)).ok
    assert app.media.playback(_KEY) is None, "the theme's video plays under the stream"


def test_the_stream_never_flashes_a_console_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every program the tool runs carries ``SUBPROCESS_NO_WINDOW``; the
    stream did not before it moved to the adapter.

    MUTATION CHECK: drop the creationflags from the Popen -- None != the flag."""
    import io
    from types import SimpleNamespace

    from trcc.core.models import SUBPROCESS_NO_WINDOW

    options: list[dict[str, Any]] = []

    def ffmpeg(cmd: list[str], **opts: Any) -> Any:
        options.append(opts)
        return SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO(b"no such host\n"),
                               poll=_exited, wait=_exited_after)

    monkeypatch.setattr("trcc.adapters.media.stream.subprocess.Popen", ffmpeg)
    reader = FfmpegTool().stream(_URL, (8, 8), 16)
    reader.close()
    assert [o.get("creationflags") for o in options] == [SUBPROCESS_NO_WINDOW]


def _exited() -> int:
    return 1


def _exited_after(timeout: float | None = None) -> int:
    return 1



def test_a_stream_this_ffmpeg_cannot_decode_says_how_to_get_one_that_can() -> None:
    """A web stream in HEVC on a stripped ffmpeg: the tool's words, asked
    before this file's own guesses about the link.

    MUTATION CHECK: hand the reader no ``explain`` -- the raw ffmpeg line is
    quoted instead."""
    from tests.test_install_hint_is_the_platforms import _NO_HEVC, _RPM_FUSION, _rpm_fusion

    class _Said(StreamReader):
        def _one_run(self) -> tuple[int, int, str]:
            return 0, 234, _NO_HEVC.decode()

    reader = _Said(_URL, (8, 8), 16,
                   explain=FfmpegTool(full_ffmpeg_hint=_rpm_fusion)._explain)
    reader._thread.join(5)
    with pytest.raises(OSError) as caught:
        reader.latest()
    assert str(caught.value) == (
        f"this ffmpeg cannot play HEVC video -- to get one that can: {_RPM_FUSION}")


def test_the_tool_hands_its_stream_the_codec_explanation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through ``FfmpegTool.stream``, as the App opens one.

    MUTATION CHECK: build the reader without ``explain`` -- the raw line."""
    from tests.test_install_hint_is_the_platforms import _NO_HEVC, _RPM_FUSION, _rpm_fusion

    def said(self: StreamReader) -> tuple[int, int, str]:
        return 0, 234, _NO_HEVC.decode()

    monkeypatch.setattr(StreamReader, "_one_run", said)
    reader = FfmpegTool(full_ffmpeg_hint=_rpm_fusion).stream(_URL, (8, 8), 16)
    assert isinstance(reader, StreamReader)
    reader._thread.join(5)
    with pytest.raises(OSError, match=f"to get one that can: {_RPM_FUSION}"):
        reader.latest()
