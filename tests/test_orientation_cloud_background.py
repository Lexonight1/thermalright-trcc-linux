"""Cloud backgrounds resolve per ORIENTED resolution — through the command bus.

A non-square panel mounted portrait must pull its cloud background from the
oriented catalog (``web/480854``), not the native landscape (``web/854480``)
fit-squished into the portrait canvas.  The C# keys every ``Web\\{res}\\``
directory on ``directionB`` (``GetWebBackgroundImageDirectory``: 854480 ↔
480854) and re-runs the background loader on every rotation
(``buttonSelectBackgroundImage`` → ``ucThemeWeb1.CheakDirectionB``).

These drive the *commands* (``SetOrientation`` / ``LoadCloudTheme``) every UI
dispatches — no GUI — so the fix is proven universal: CLI, API, daemon and GUI
all inherit it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import show_a_theme
from tests.mock_platform import MockPlatform
from trcc.adapters.render.qt import QtRenderer
from trcc.app import App
from trcc.core.commands import ConnectDevice, LoadCloudTheme, SetOrientation
from trcc.services.media import MediaService

from .test_cloud_themes import MP4, FakeHttp
from .test_video_playback import _encoded_frame

_KEY = "87ad:70db"
_VID, _PID = 0x87AD, 0x70DB
# Bulk panel scripted to 854×480 (pm=11) — non-square + rotatable.
_SPEC = {"type": "lcd", "vid": "87ad", "pid": "70db",
         "resolution": "854x480", "pm": 11, "sub": 5}


def _url(theme_id: str, w: int, h: int) -> str:
    """Where the catalog fetches *theme_id* for a ``w``x``h`` canvas -- the C#
    keys its ``Web\\{res}\\`` directories the same way."""
    return f"http://www.czhorde.com/tr/bj{w}{h}/{theme_id}.mp4"


@pytest.fixture
def connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[App, FakeHttp, list[tuple[int, int] | None]]:
    # The App's own cloud service, on a network that serves a003 at both
    # orientations: which URL it fetches says which resolution it asked for.
    http = FakeHttp()
    for w, h in ((854, 480), (480, 854)):
        http.responses[_url("a003", w, h)] = MP4
    platform = MockPlatform([_SPEC], tmp_path)
    platform.http = http
    app = App(platform, renderer=QtRenderer())
    app.connections.attach(_VID, _PID)
    assert app.dispatch(ConnectDevice(key=_KEY)).ok
    profile = app.devices[_KEY].profile
    assert profile is not None
    assert profile.resolution == (854, 480)
    show_a_theme(app, _KEY)

    # PlayVideo (fired by LoadCloudTheme) must not run ffmpeg on the stub mp4;
    # record the decode size it's asked for so tests can assert it's oriented.
    decode_sizes: list[tuple[int, int] | None] = []

    def _fake_load(self, device_key, path, size=None, **kwargs):
        from trcc.services.media import Playback
        decode_sizes.append(size)
        w, h = size if size is not None else (854, 480)
        pb = Playback(frames=[_encoded_frame(0xFF000000, w, h)], fps=15)
        self._playbacks[device_key] = pb
        return pb

    monkeypatch.setattr(MediaService, "load_video", _fake_load)
    return app, http, decode_sizes


def test_loadcloudtheme_materialises_oriented_resolution(connected) -> None:
    """LoadCloudTheme pulls from the catalog at the device's CURRENT
    orientation — portrait at 90/270, landscape at 0/180."""
    app, http, _ = connected

    app.dispatch(SetOrientation(key=_KEY, degrees=90))
    app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003"))
    assert http.calls[-1] == _url("a003", 480, 854), (
        "portrait must materialise from web/480854, not native landscape"
    )

    app.dispatch(SetOrientation(key=_KEY, degrees=0))
    app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003"))
    assert http.calls[-1] == _url("a003", 854, 480)


def test_rotation_reapplies_cloud_background_oriented(connected) -> None:
    """Applying a cloud background at landscape then rotating to portrait must
    re-apply it from the oriented catalog (the C# CheakDirectionB on rotation),
    not leave the landscape background squished into the portrait canvas."""
    app, http, _ = connected

    # Apply at landscape → the chosen video lands under web/854480.
    app.dispatch(SetOrientation(key=_KEY, degrees=0))
    app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003"))
    assert "854480" in app.settings.for_device(_KEY).chosen_file

    # Rotate to portrait → the OrientationChanged observer re-applies oriented.
    http.calls.clear()
    app.dispatch(SetOrientation(key=_KEY, degrees=90))

    assert _url("a003", 480, 854) in http.calls, (
        "rotation must re-materialise the cloud background at web/480854"
    )
    assert "480854" in app.settings.for_device(_KEY).chosen_file


def test_resolve_oriented_resolution_swaps_for_portrait(connected) -> None:
    """The resolver every cloud-asset command now shares (LoadCloudTheme,
    SaveTheme, ExportTheme/Overlay/Dc, ImportTheme, UploadCustomMask,
    _search_theme_by_name, persist_user_mask_dc) returns the ORIENTED size for
    the real connected non-square device — so CLI/API/daemon resolve the same
    portrait catalog the GUI browser shows.  Locks the sweep's shared contract."""
    from trcc.core.commands._helpers import _resolve_oriented_resolution
    app, _http, _ = connected

    app.dispatch(SetOrientation(key=_KEY, degrees=0))
    assert _resolve_oriented_resolution(app, _KEY) == (854, 480)
    app.dispatch(SetOrientation(key=_KEY, degrees=270))
    assert _resolve_oriented_resolution(app, _KEY) == (480, 854)


def test_cloud_background_decodes_at_oriented_canvas(connected) -> None:
    """The video decode size must be the ORIENTED canvas (480x854 at 90), not
    the native landscape — else the portrait video is squished into a landscape
    frame.  Guards the PlayVideo decode-size leg of the orientation fix."""
    app, _http, decode_sizes = connected

    app.dispatch(SetOrientation(key=_KEY, degrees=90))
    decode_sizes.clear()
    app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003"))
    assert decode_sizes[-1] == (480, 854), (
        f"portrait cloud video must decode at the portrait canvas, "
        f"got {decode_sizes[-1]}"
    )

    app.dispatch(SetOrientation(key=_KEY, degrees=0))
    decode_sizes.clear()
    app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003"))
    assert decode_sizes[-1] == (854, 480)


def test_a_cloud_video_that_fails_to_play_keeps_the_saved_background(
    connected, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``PlayVideo`` saves the path only once the video loads.  LoadCloudTheme
    used to write it first, so a failed play left the broken video saved: the
    next restart and the next ``theme save`` both picked it up.

    MUTATION CHECK -- MEASURED 2026-10-01: restore the pre-write and this fails.
    """
    from trcc.core.errors import ThemeError

    app, _http, _ = connected
    assert app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a003")).ok
    kept = app.settings.for_device(_KEY).chosen_file
    assert kept is not None and kept.endswith("a003.mp4")

    def _broken(self, device_key, path, size=None, **kwargs):
        raise ThemeError(f"cannot decode {path.name}")

    monkeypatch.setattr(MediaService, "load_video", _broken)
    result = app.dispatch(LoadCloudTheme(key=_KEY, theme_id="a004"))

    assert not result.ok
    assert app.settings.for_device(_KEY).chosen_file == kept
