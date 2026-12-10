"""Everything drawn on a panel is a ``Layer`` (``services/layers.py``).

Pixels are gated whole by ``dev/tools/frame_snapshot.py`` (156 frames, every
builder, three panels, four angles: byte-identical across the Layer
increments).  These pin what a snapshot cannot see: the rules for a layer
with nothing to draw, a layer whose draw fails, and the overlay cache key.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, cast

import pytest

from trcc.core.models import OverlayElement
from trcc.core.ports import Module, ModuleHost, Renderer
from trcc.services.layers import Mask, Split


class _Refuses:
    """The two renderer calls a layer makes; composite fails, as Qt's can
    on a bad surface."""

    def composite(self, *_: Any, **__: Any) -> Any:
        raise RuntimeError("composite refused")

    def surface_size(self, _: Any) -> tuple[int, int]:
        return (1, 1)


def test_a_mask_with_nothing_to_draw_returns_the_canvas() -> None:
    """Hidden, or none resolved: the C# skips the draw, it draws no blank."""
    canvas, refuses = object(), cast(Renderer, _Refuses())
    assert Mask(None).draw(canvas, refuses) is canvas
    assert Mask(Path("01.png"), surface=None).draw(canvas, refuses) is canvas


def test_a_split_overlay_that_fails_leaves_the_frame_as_it_was() -> None:
    """A failed island must not take the frame with it -- #149 froze the
    screen on every split-mode frame.  MUTATION CHECK: drop the try in
    ``Split.draw``."""
    canvas, refuses = object(), cast(Renderer, _Refuses())
    assert Split("island.png", object()).draw(canvas, refuses) is canvas
    assert Split(None).draw(canvas, refuses) is canvas


@pytest.mark.parametrize(
    "field_name",
    [f.name for f in dataclasses.fields(OverlayElement) if f.name != "id"])
def test_every_element_field_moves_the_overlay_key(tmp_path: Path,
                                                    field_name: str) -> None:
    """The overlay surface is cached on a key; a field left out of it is a
    change the panel shows only if something else also invalidates.  It
    left out ``font`` and ``show_unit``.  MUTATION CHECK: build the key from
    a hand-picked field list again."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.models import Theme

    from .mock_platform import MockPlatform

    key = "0402:3922"
    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer())
    app.connections.discover_and_connect()
    element = OverlayElement(id="e1", type="metric", metric="cpu:temp")
    app.settings.for_device(key).user_overlay_elements = [element]
    theme = Theme(path=tmp_path, name="t", resolution=(320, 320))
    before = app.display._overlay_key(app.devices[key].info, theme, (320, 320), {}, {})
    value = getattr(element, field_name)
    changed = {bool: lambda v: not v, int: lambda v: v + 1}.get(
        type(value), lambda v: f"{v}x")(value)
    setattr(element, field_name, changed)
    after = app.display._overlay_key(app.devices[key].info, theme, (320, 320), {}, {})
    assert after != before, f"changing {field_name} left the overlay key as it was"


def test_a_picture_with_nothing_resolved_leaves_the_canvas_black() -> None:
    """A theme with no background: the canvas it makes is black."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.core.models import FitMode
    from trcc.services.layers import Picture

    r = QtRenderer()
    canvas = Picture(("theme",), None, False, FitMode.WIDTH).canvas((4, 3), r)
    assert r.surface_size(canvas) == (4, 3)
    assert canvas.pixelColor(3, 2).getRgb() == (0, 0, 0, 255)


def test_a_background_drawn_over_a_canvas_covers_it() -> None:
    """The bottom of the stack makes the canvas; drawn over another, it
    takes that one's size and covers it."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.services.layers import SolidColor

    r = QtRenderer()
    drawn = SolidColor((10, 20, 30)).draw(r.create_surface(5, 2, color=(255, 255, 255, 255)), r)
    assert r.surface_size(drawn) == (5, 2)
    assert drawn.pixelColor(4, 1).getRgb() == (10, 20, 30, 255)


@pytest.mark.parametrize(("mode", "layer"), [
    ("color", "SolidColor"), ("theme", "Picture"), ("transparent", None),
])
def test_background_mode_is_read_in_one_place(tmp_path: Path, mode: str,
                                              layer: str | None) -> None:
    """``background_mode`` becomes the background layer in
    ``_background_layer`` and nowhere else: colour, the picture, or none.
    MUTATION CHECK: map 'transparent' to a black SolidColor -- same pixels,
    so the frame snapshot cannot see it; this does."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.models import Theme

    from .mock_platform import MockPlatform

    key = "0402:3922"
    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer())
    app.connections.discover_and_connect()
    app.settings.set_background_mode(key, mode)
    s = app.settings.for_device(key)
    theme = Theme(path=tmp_path, name="t", resolution=(320, 320))
    found = app.display._background_layer(app.devices[key].info, theme, s, (320, 320))
    assert (type(found).__name__ if found is not None else None) == layer


def test_a_live_frame_is_never_the_same_picture_twice() -> None:
    """A cast or stream frame is new every tick: two layers of the very same
    frame object still have different keys, so no cache keyed on a layer can
    hand an old frame back.  MUTATION CHECK: key on ``self.frame`` -- two
    layers of one frame then share a key."""
    from trcc.core.models import RawFrame
    from trcc.services.layers import LivePicture

    frame = RawFrame(data=b"\x00" * 3, width=1, height=1)
    one, two = LivePicture(frame), LivePicture(frame)
    assert one.key() != two.key()
    assert one.key() == one.key()


def test_a_live_frame_is_stretched_to_the_canvas() -> None:
    """The C# stretches the grab into its ``GIFSize`` canvas; a frame the
    panel's size is drawn as it is."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.core.models import RawFrame
    from trcc.services.layers import LivePicture

    r = QtRenderer()
    small = RawFrame(data=bytes([255, 0, 0]) * (4 * 2), width=4, height=2)
    drawn = LivePicture(small).canvas((8, 6), r)
    assert r.surface_size(drawn) == (8, 6)
    assert drawn.pixelColor(7, 5).getRgb()[:3] == (255, 0, 0)


def test_a_transparent_live_frame_as_the_background_is_black_there() -> None:
    """The panel shows a background's transparent pixels black (the wire
    drops the alpha), so the canvas -- and the preview made from it -- is
    black there too; it was transparent, a picture the panel never showed
    (LED Bars, 2026-12-06).  MUTATION CHECK: return the stretched frame
    without the black under it and the corner pixel's alpha is 0."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.core.models import RawFrame
    from trcc.services.layers import LivePicture

    r = QtRenderer()
    clear, green = bytes([0, 0, 0, 0]), bytes([0, 255, 0, 255])
    frame = RawFrame(data=green + clear * 3, width=2, height=2)
    drawn = LivePicture(frame).canvas((2, 2), r)
    assert drawn.pixelColor(1, 1).getRgb() == (0, 0, 0, 255)
    assert drawn.pixelColor(0, 0).getRgb() == (0, 255, 0, 255)


def test_building_frames_never_draws_into_the_cached_background(tmp_path: Path) -> None:
    """The bg+mask surface is cached and reused frame after frame; a layer
    may paint in place (the spectrum does), so drawing over the cached one
    would burn the overlay into every later frame.  ``composite`` copies its
    base, which is what keeps it clean.  MUTATION CHECK: make
    ``Overlay.draw`` paint a pixel onto the canvas it is given."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App

    from .conftest import renderable_theme
    from .mock_platform import MockPlatform

    key = "0402:3922"
    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer())
    app.connections.discover_and_connect()
    device = app.devices[key]
    theme = app.themes.load(renderable_theme(tmp_path / "themes", "T"))
    app.display.build_frame(info=device.info, theme=theme,
                            sensors={"cpu:temp": 40.0}, profile=device.profile)
    cached = app.display.background_surface(key)
    assert cached is not None
    for temp in (41.0, 42.0, 43.0):                  # each rebuilds the overlay
        app.display.build_frame(info=device.info, theme=theme,
                                sensors={"cpu:temp": temp}, profile=device.profile)
    assert app.display.background_surface(key) is cached, "the cache was rebuilt"
    # Against one built fresh, outside the cache -- the first frame drew over
    # the cached surface too, so a "before" taken after it proves nothing.
    clean = app.display._build_bg_mask(device.info, theme, (320, 320))
    assert app.renderer.encode_png(cached) == app.renderer.encode_png(clean)


# ── A module's picture in a box over the theme (item 23, #328) ─────────────


class _Alternates:
    """A module's source: red, then blue, then red ... one frame each ask --
    or, *gone*, a source that has failed for good."""
    name = "alternates"

    def __init__(self, gone: bool = False) -> None:
        self.asked, self.closed, self._gone = 0, 0, gone

    def latest(self) -> Any:
        from trcc.core.models import RawFrame

        self.asked += 1
        if self._gone:
            raise OSError("module stopped")
        rgb = (255, 0, 0) if self.asked % 2 else (0, 0, 255)
        return RawFrame(bytes(rgb) * (8 * 6), 8, 6)

    def close(self) -> None:
        self.closed += 1


def _boxed(tmp_path: Path, source: _Alternates,
           modules: dict[str, Any] | None = None) -> tuple[Any, Any, Any]:
    """A 320x320 panel with *source* in a medium box, bottom right -- and,
    given *modules*, those installed instead of the built-in ones."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.models import InsetChoice

    from .conftest import renderable_theme
    from .mock_platform import MockPlatform

    key = "0402:3922"
    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer(), modules=modules)
    app.connections.discover_and_connect()
    app.settings.for_device(key).inset = InsetChoice("viz")
    app.media.open_inset(key, cast(Any, source))
    theme = app.themes.load(renderable_theme(tmp_path / "themes", "T"))
    return app, app.devices[key], theme


def test_a_boxed_picture_reaches_the_panel_every_frame(tmp_path: Path) -> None:
    """Each frame carries the box's newest picture, in its corner, with the
    theme around it.  The whole frame is cached on a key; a box left out of
    it sends the first picture forever.  MUTATION CHECK: drop the inset
    keys from ``frame_key`` in ``build_frame``."""
    from trcc.core.geometry import inset_rect

    source = _Alternates()
    app, device, theme = _boxed(tmp_path, source)
    sent, inside, outside = [], [], []
    for _ in range(2):
        sent.append(app.display.build_frame(info=device.info, theme=theme,
                                            sensors={}, profile=device.profile))
        img = app.display.rendered_surface(device.info.key)
        box = inset_rect((320, 320), app.settings.for_device(device.info.key).inset)
        inside.append(img.pixelColor(box.x + box.width // 2,
                                     box.y + box.height // 2).getRgb()[:3])
        outside.append(img.pixelColor(box.x - 5, box.y - 5).getRgb()[:3])
    assert sent[0] != sent[1], "the second frame was the first one again"
    assert inside == [(255, 0, 0), (0, 0, 255)]
    assert outside[0] == outside[1] and outside[0] not in inside


def test_a_boxed_picture_that_is_gone_is_closed_once(tmp_path: Path) -> None:
    """A source failed for good is closed -- one WARNING, not one a frame --
    and the next frames are the theme alone.  MUTATION CHECK: drop the
    ``close_inset`` in ``DisplayService._inset``."""
    source = _Alternates(gone=True)
    app, device, theme = _boxed(tmp_path, source)
    for _ in range(3):
        app.display.build_frame(info=device.info, theme=theme, sensors={},
                                profile=device.profile)
    assert (source.asked, source.closed) == (1, 1)
    assert app.media.inset(device.info.key) is None


def test_a_box_choice_survives_being_saved() -> None:
    """Through trcc.json's own writer and reader."""
    import json

    from trcc.core.models import DeviceSettings, InsetChoice, InsetCorner, InsetSize
    from trcc.services.settings import _device_json, _device_settings_from_dict

    choice = InsetChoice("viz", InsetCorner.TOP_LEFT, InsetSize.LARGE)
    saved = json.loads(json.dumps(_device_json(DeviceSettings(inset=choice))))
    assert _device_settings_from_dict(saved).inset == choice
    assert _device_settings_from_dict(json.loads(json.dumps(
        _device_json(DeviceSettings())))).inset is None


@pytest.mark.parametrize("saved", [
    {"module": "viz", "corner": "middle", "size": "small"},   # a newer TRCC's corner
    {"module": "viz"},                                        # fields missing
    "junk",
])
def test_an_unreadable_box_is_no_box(saved: Any) -> None:
    from trcc.services.settings import _device_settings_from_dict

    assert _device_settings_from_dict({"inset": saved}).inset is None


def test_a_module_draws_in_its_box_through_its_own_host_calls(tmp_path: Path) -> None:
    """A module knows nothing of boxes: where a panel has it in one, the
    calls it already makes -- size, show, draws, source, end -- are the
    box's, and the theme under it is left alone.  Switched off, the box
    closes and stays chosen; ended by the module, it is no longer chosen.
    MUTATION CHECK: drop the box branch from ``PanelDrawing.show_source``."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.models import InsetChoice, ModuleManifest, ThemeBackground
    from trcc.services.modules import ModuleScope

    from .mock_platform import MockPlatform

    key = "87ad:70db"
    app = App(MockPlatform([{"type": "lcd", "vid": "87ad", "pid": "70db", "pm": 11,
                             "sub": 5}], tmp_path), renderer=QtRenderer())
    app.connections.discover_and_connect()
    host = ModuleScope(app.module_services, ModuleManifest(key="viz", title="Viz", summary="s",
                                           capabilities=("panels", "background")))
    s = app.settings.for_device(key)
    assert host.panels.size(key) == (854, 480)            # no box: the panel
    app.settings.set_inset(key, InsetChoice("viz"))
    assert host.panels.size(key) == (285, 160)            # a third, its shape
    first = _Alternates()
    host.background.show(key, cast(Any, first), 30)
    assert app.media.inset(key) is first and app.media.live(key) is None
    assert s.background == ThemeBackground()
    assert host.background.draws(key) and host.background.source(key) is first
    assert not app.drawing.draws("other", key)
    host.release()
    assert (first.closed, app.media.inset(key), s.inset) == (1, None, InsetChoice("viz"))
    second = _Alternates()
    host.background.show(key, cast(Any, second), 30)
    host.background.end(key)
    assert (second.closed, s.inset, host.background.draws(key)) == (1, None, False)


def test_the_box_sends_only_when_nothing_else_drives_the_panel(tmp_path: Path) -> None:
    """A box on a still theme sends at its module's rate; under anything
    that already sends this panel's frames it sends nothing -- two producers
    on one panel is the "blinking metrics mask" (2026-09-14).  MUTATION
    CHECK: drop the owner test from ``InsetDriver._run``."""
    from trcc.core.events import FrameSent
    from trcc.core.models import PanelSource
    from trcc.services.source_driver import BOX_OWNER, InsetDriver, cadence_owner

    app, device, theme = _boxed(tmp_path, _Alternates())
    key = device.info.key
    app.active_themes[key] = theme
    sent: list[FrameSent] = []
    app.events.subscribe(FrameSent, sent.append)
    driver = InsetDriver(app, key, 1 / 30)
    assert cadence_owner(app, key) == BOX_OWNER
    driver._run(0.0)
    assert len(sent) == 1
    app.media.open_live(key, PanelSource.MODULE, cast(Any, _Alternates()))
    assert cadence_owner(app, key) == "module"
    driver._run(0.0)
    assert len(sent) == 1, "the box sent over a live picture"


def test_letting_the_panel_go_stops_its_box(tmp_path: Path) -> None:
    """A disconnect stops the box's driver and closes its source -- and
    keeps the choice, as every source's.  MUTATION CHECK: drop the box key
    from ``live_task_keys``."""
    from trcc.core.models import InsetChoice, ModuleManifest
    from trcc.services.modules import ModuleScope
    from trcc.services.source_driver import inset_task_key, live_task_keys

    source = _Alternates()
    app, device, _ = _boxed(tmp_path, _Alternates())
    key = device.info.key
    host = ModuleScope(app.module_services, ModuleManifest(key="viz", title="Viz", summary="s",
                                           capabilities=("panels", "background")))
    host.background.show(key, cast(Any, source), 30)
    assert inset_task_key(key) in live_task_keys(key)
    app.stop_sources(key)
    assert (source.closed, app.media.inset(key)) == (1, None)
    assert app.settings.for_device(key).inset == InsetChoice("viz")


def test_set_inset_moves_a_background_module_into_the_box(tmp_path: Path) -> None:
    """The module that IS the panel's background moves into the box -- it
    never runs twice -- and the theme's background returns under it.  The
    snapshot every UI reads says so; ClearInset forgets it."""
    from trcc.core.commands import ClearInset, LcdSnapshot, SetInset
    from trcc.core.models import ModuleBackground, ThemeBackground

    app, device, _ = _boxed(tmp_path, _Alternates(), _MODULES)
    key = device.info.key
    app.settings.for_device(key).inset = None
    app.media.close_inset(key)
    app.settings.set_background(key, ModuleBackground("viz"))
    result = app.dispatch(SetInset(key=key, module="viz", corner="top-left",
                                   size="large"))
    assert result.ok, result.message
    s = app.settings.for_device(key)
    assert s.background == ThemeBackground()
    snap = app.dispatch(LcdSnapshot(key=key))
    assert (snap.inset_module, snap.inset_corner, snap.inset_size) == (
        "viz", "top-left", "large")
    assert app.dispatch(ClearInset(key=key)).ok
    assert app.dispatch(LcdSnapshot(key=key)).inset_module == ""


@pytest.mark.parametrize(("module", "corner", "size", "says"), [
    ("nope", "top-left", "small", "no module nope is installed"),
    ("lights", "top-left", "small", "Lights draws no picture to put in a box"),
    ("viz", "middle", "small", "a box goes in a corner"),
])
def test_set_inset_refuses_what_cannot_be_a_box(tmp_path: Path, module: str,
                                                corner: str, size: str,
                                                says: str) -> None:
    from trcc.core.commands import SetInset

    app, device, _ = _boxed(tmp_path, _Alternates(), _MODULES)
    result = app.dispatch(SetInset(key=device.info.key, module=module,
                                   corner=corner, size=size))
    assert not result.ok and result.message.startswith(says), result.message


class _Installed(Module):
    """An installed module that is never switched on: SetInset reads only
    what its manifest declares."""
    default_on = False

    def _enable(self, host: ModuleHost) -> None:
        """Never reached: the module stays off."""

    def _disable(self, host: ModuleHost) -> None:
        """Never reached: the module stays off."""


class _Viz(_Installed):
    """Draws pictures -- what a box can hold."""
    key, title, capabilities = "viz", "Viz", ("background",)


class _Lights(_Installed):
    """Drives lights and draws nothing."""
    key, title, capabilities = "lights", "Lights", ("lights",)


#: Two installed modules: ``viz`` draws pictures, ``lights`` does not.
_MODULES: dict[str, Any] = {"viz": _Viz, "lights": _Lights}


# ── Full panel, over the metrics, transparency (#335, Alex Shutov) ─────────


class _SeeThrough:
    """A module's RGBA source: left half opaque green, right half fully
    transparent -- what a dashboard drawn over a playing theme hands over."""
    name = "see-through"

    def latest(self) -> Any:
        from trcc.core.models import RawFrame

        w, h = 8, 6
        row = bytes((0, 255, 0, 255)) * (w // 2) + bytes((0, 0, 0, 0)) * (w // 2)
        return RawFrame(row * h, w, h)

    def close(self) -> None:
        pass


def test_a_full_panel_rgba_box_lets_the_theme_show_through(tmp_path: Path) -> None:
    """Full size covers the panel; where the module's frame is transparent
    the theme under it is what the panel shows, where it is opaque the
    module.  MUTATION CHECK: read every frame as RGB24 in ``LivePicture``
    (the right half turns black), or drop FULL from ``INSET_SHARES``."""
    from trcc.core.models import InsetChoice, InsetSize

    app, device, theme = _boxed(tmp_path, cast(Any, _SeeThrough()))
    key = device.info.key
    app.settings.for_device(key).inset = InsetChoice("viz", size=InsetSize.FULL,
                                                     over_metrics=True)
    app.display.build_frame(info=device.info, theme=theme, sensors={},
                            profile=device.profile)
    img = app.display.rendered_surface(key)
    assert img.pixelColor(40, 160).getRgb()[:3] == (0, 255, 0)       # the module
    assert img.pixelColor(280, 160).getRgb()[:3] == (0, 64, 128)     # the theme


@pytest.mark.parametrize(("over", "order"), [
    (False, ["Inset", "Overlay"]),
    (True, ["Overlay", "Inset"]),
])
def test_the_box_goes_over_the_metrics_only_when_chosen(
        tmp_path: Path, over: bool, order: list[str]) -> None:
    """Under the metrics by default, as the box always was; over them when
    the panel chose it -- and the Dynamic Island stays on top either way.
    MUTATION CHECK: ignore ``over_metrics`` in ``_layers_over_background``."""
    from trcc.core.models import InsetChoice
    from trcc.services.layers import Inset

    app, device, _ = _boxed(tmp_path, _Alternates())
    s = app.settings.for_device(device.info.key)
    s.inset = InsetChoice("viz", over_metrics=over)
    box = Inset(_Alternates().latest(), cast(Any, None))
    layers = app.display._layers_over_background(
        device.info, s, None, object(), (320, 320), device.profile, [box])
    assert [type(layer).__name__ for layer in layers] == order


def test_full_is_the_whole_panel_at_any_corner() -> None:
    from trcc.core.geometry import inset_rect
    from trcc.core.models import InsetChoice, InsetCorner, InsetSize

    for corner in InsetCorner:
        rect = inset_rect((854, 480), InsetChoice("viz", corner, InsetSize.FULL))
        assert (rect.x, rect.y, rect.width, rect.height) == (0, 0, 854, 480)


def test_a_box_saved_before_over_metrics_sits_under_them() -> None:
    """A trcc.json from before #335 has no ``over_metrics``: the box loads
    where it was.  A box over them survives the round-trip."""
    import json

    from trcc.core.models import DeviceSettings, InsetChoice, InsetSize
    from trcc.services.settings import _device_json, _device_settings_from_dict

    old = _device_settings_from_dict(
        {"inset": {"module": "viz", "corner": "top-left", "size": "small"}}).inset
    assert old is not None and old.over_metrics is False
    choice = InsetChoice("viz", size=InsetSize.FULL, over_metrics=True)
    saved = json.loads(json.dumps(_device_json(DeviceSettings(inset=choice))))
    assert _device_settings_from_dict(saved).inset == choice


def test_set_inset_over_the_metrics_reaches_every_ui(tmp_path: Path) -> None:
    """The Command saves it, the snapshot every UI reads reports it, and the
    answer says where the module went."""
    from trcc.core.commands import LcdSnapshot, SetInset

    app, device, _ = _boxed(tmp_path, _Alternates(), _MODULES)
    key = device.info.key
    result = app.dispatch(SetInset(key=key, module="viz", size="full",
                                   over_metrics=True))
    assert result.ok, result.message
    snap = app.dispatch(LcdSnapshot(key=key))
    assert (snap.inset_size, snap.inset_over_metrics) == ("full", True)


def test_the_cli_and_the_api_send_over_metrics(monkeypatch: pytest.MonkeyPatch,
                                               cli_runner: Any,
                                               fake_platform: Any) -> None:
    """``--over-metrics`` and the API's ``over_metrics`` both reach the one
    Command.  MUTATION CHECK: drop either pass-through."""
    import functools

    from trcc.app import App
    from trcc.core.commands import SetInset
    from trcc.core.results import Result
    from trcc.ui.api.main import build_app
    from trcc.ui.cli import _ctx
    from trcc.ui.cli.main import app as cli

    from .conftest import loopback_client
    from .test_api_routes import _SmokeRenderer

    sent: list[SetInset] = []
    bus = App(platform=fake_platform, renderer=_SmokeRenderer())
    real = bus.dispatch

    def record(command: Any) -> Any:
        """A box is recorded and answered; everything else is the App's."""
        if not isinstance(command, SetInset):
            return real(command)
        sent.append(command)
        return Result(ok=True, message="ok")

    monkeypatch.setattr(bus, "dispatch", record)
    monkeypatch.setattr(_ctx, "get_app", functools.lru_cache(maxsize=1)(lambda: bus))
    run = cli_runner.invoke(cli, ["display", "set-inset", "0402:3922", "viz",
                                  "--size", "full", "--over-metrics"])
    assert run.exit_code == 0, run.output
    with loopback_client(build_app(trcc=bus)) as client:
        resp = client.post("/devices/0402:3922/display/inset",
                           json={"module": "viz", "size": "full", "over_metrics": True})
    assert resp.status_code == 200, resp.text
    assert [(c.size, c.over_metrics) for c in sent] == [("full", True)] * 2


# ── A module's picture in the rectangle a THEME places (#328) ──────────────


class _Solid:
    """A module's source: one colour, every frame."""

    def __init__(self, rgb: tuple[int, int, int]) -> None:
        self.name, self.rgb, self.closed = f"solid{rgb}", rgb, 0

    def latest(self) -> Any:
        from trcc.core.models import RawFrame

        return RawFrame(bytes(self.rgb) * (8 * 6), 8, 6)

    def close(self) -> None:
        self.closed += 1


def _placing_module(tmp_path: Path) -> tuple[Any, Any, Any, str]:
    """A 320x320 panel, a ``viz`` module whose background kind plays a solid
    colour from its payload through the host -- as the Visualizer plays a
    visual -- and a saved ref for green."""
    from trcc.adapters.render.qt import QtRenderer
    from trcc.app import App
    from trcc.core.models import ModuleManifest
    from trcc.core.ports import BackgroundKind
    from trcc.core.results import Result
    from trcc.services.modules import ModuleScope

    from .mock_platform import MockPlatform

    app = App(MockPlatform([{"vid": "0402", "pid": "3922", "fbl": 100}], tmp_path),
              renderer=QtRenderer())
    app.connections.discover_and_connect()
    host = ModuleScope(app.module_services, ModuleManifest(key="viz", title="Viz", summary="s",
                                           capabilities=("panels", "background")))

    class Kind(BackgroundKind):
        prefix = "viz"

        def __init__(self) -> None:
            self.played: list[Any] = []
            self.resumed: list[str] = []

        def play(self, key: str, payload: Any) -> Result:
            self.played.append((key, dict(payload), host.panels.size(key)))
            host.background.show(key, cast(Any, _Solid(tuple(payload["rgb"]))), 30)
            return Result(ok=True, message="playing")

        def resume(self, key: str) -> None:
            self.resumed.append(key)
            host.background.show(key, cast(Any, _Solid((255, 0, 0))), 30)

        def snapshot(self, key: str) -> Any:
            return {"rgb": [0, 0, 255]} if host.background.draws(key) else None

    kind = Kind()
    app.drawing.add_background_kind("viz", kind)
    ref = app.themes.store_background_config("viz", {"rgb": [0, 255, 0]})
    return app, host, kind, ref


def _theme_with(root: Path, name: str, elements: list[dict[str, Any]]) -> Path:
    """A renderable theme whose layout is *elements*."""
    import json

    from .conftest import renderable_theme

    theme = renderable_theme(root, name)
    (theme / "trcc.json").write_text(json.dumps(
        {"name": name, "width": 320, "height": 320, "elements": elements}),
        encoding="utf-8")
    return theme


def _module_element(ref: str) -> dict[str, Any]:
    return {"id": "m1", "type": "module", "x": 40, "y": 40, "width": 100,
            "height": 80, "ref": ref}


def test_a_theme_places_a_module_picture_in_its_own_rectangle(tmp_path: Path) -> None:
    """Loading a theme with a module element plays the element's ref through
    the module's own kind, at the element's size; each frame draws the
    module's picture in that rectangle with the theme around it.  A theme
    without one ends it.  MUTATION CHECK: drop the element branch from
    ``PanelDrawing.show_source``, or the ``sync_element`` call in ``LoadTheme``."""
    from trcc.core.commands import LoadTheme

    app, _, kind, ref = _placing_module(tmp_path)
    key = "0402:3922"
    placed = _theme_with(tmp_path / "themes", "Placed", [_module_element(ref)])
    plain = _theme_with(tmp_path / "themes", "Plain", [])
    assert app.dispatch(LoadTheme(key=key, path=placed)).ok
    assert kind.played == [(key, {"rgb": [0, 255, 0]}, (100, 80))]
    assert app.media.element(key) is not None
    device = app.devices[key]
    app.display.build_frame(info=device.info, theme=app.active_themes[key],
                            sensors={}, profile=device.profile)
    img = app.display.rendered_surface(key)
    assert img.pixelColor(90, 80).getRgb()[:3] == (0, 255, 0)        # inside
    assert img.pixelColor(20, 20).getRgb()[:3] == (0, 64, 128)       # the theme
    assert img.pixelColor(200, 200).getRgb()[:3] == (0, 64, 128)
    assert app.dispatch(LoadTheme(key=key, path=plain)).ok
    assert app.media.element(key) is None and len(kind.played) == 1


def test_the_same_modules_box_steps_aside_and_comes_back(tmp_path: Path) -> None:
    """One module draws in one place per panel: the theme's element wins
    while that theme is shown, the box choice stays saved, and the next
    theme without an element brings the box back.  MUTATION CHECK: drop the
    box step-aside from ``sync_element``, or its ``resume_box``."""
    from trcc.core.commands import LoadTheme
    from trcc.core.models import InsetChoice

    app, host, kind, ref = _placing_module(tmp_path)
    key = "0402:3922"
    app.settings.set_inset(key, InsetChoice("viz"))
    host.background.show(key, cast(Any, _Solid((255, 0, 0))), 30)
    box = app.media.inset(key)
    assert box is not None
    assert app.dispatch(LoadTheme(key=key, path=_theme_with(
        tmp_path / "themes", "Placed", [_module_element(ref)]))).ok
    assert (app.media.inset(key), box.closed) == (None, 1)
    assert app.settings.for_device(key).inset == InsetChoice("viz")
    assert app.media.element(key) is not None
    assert app.dispatch(LoadTheme(key=key, path=_theme_with(
        tmp_path / "themes", "Plain", []))).ok
    assert app.media.element(key) is None
    assert kind.resumed == [key] and app.media.inset(key) is not None


@pytest.mark.parametrize(("ref", "width", "says"), [
    ("/etc/passwd", 100, "a module element's ref is <folder>/<id>"),
    ("viz/../../etc", 100, "a module element's ref is <folder>/<id>"),
    ("viz/abc", 0, "a module element needs a ref, a width and a height"),
])
def test_a_module_element_with_a_bad_ref_or_no_size_is_refused(
        tmp_path: Path, ref: str, width: int, says: str) -> None:
    """The store reads an ABSOLUTE ref as it is, so a ref from outside is
    held to ``<folder>/<id>`` before anything reads it.  MUTATION CHECK:
    drop ``_refused_module_fields`` from ``AddOverlayElement``."""
    from trcc.core.commands import AddOverlayElement

    app, _, _, _ = _placing_module(tmp_path)
    result = app.dispatch(AddOverlayElement(key="0402:3922", type="module",
                                            ref=ref, width=width, height=80))
    assert not result.ok and result.message.startswith(says), result.message


@pytest.mark.parametrize("nested", [False, True])
def test_a_shared_themes_ref_of_another_shape_is_never_read(
        tmp_path: Path, nested: bool) -> None:
    """A theme's trcc.json is outside data: a module element whose ref is not
    ``<folder>/<id>`` plays nothing -- an absolute path (the store reads one
    as it is), or a deeper path inside the data folder, which the module's
    prefix and the store's own traversal check would both let through.
    MUTATION CHECK: drop ``is_module_ref`` from ``PanelDrawing._module_element`` and
    the nested ref plays."""
    from trcc.core.commands import LoadTheme

    app, _, kind, _ = _placing_module(tmp_path)
    folder = (app.platform.paths().user_data_dir() / "viz" / "a" / "b" if nested
              else tmp_path / "elsewhere")
    folder.mkdir(parents=True)
    (folder / "config.json").write_text('{"rgb": [1, 2, 3]}', encoding="utf-8")
    ref = "viz/a/b" if nested else str(folder)
    assert app.dispatch(LoadTheme(key="0402:3922", path=_theme_with(
        tmp_path / "themes", "Bad", [_module_element(ref)]))).ok
    assert kind.played == [] and app.media.element("0402:3922") is None


def test_place_module_puts_what_the_module_draws_now_in_the_layout(
        tmp_path: Path) -> None:
    """``PlaceModule`` with no module named takes the one drawing on the
    panel, saves what it draws as the element's ref -- nobody types one --
    over the rest of the 320x320 panel from its x, y by default (#328: a
    third was a sliver on a 462x1920 Trofeo), and the element plays it while the
    module's box steps aside.  Nothing drawing, or a second element, is
    refused.  MUTATION CHECK: drop the ``chosen_module``/``inset`` fallback,
    the one-per-layout refusal, or the ``- x`` / ``- y`` of the default size."""
    from trcc.core.commands import LoadTheme, PlaceModule, ResolveOverlay
    from trcc.core.models import InsetChoice

    app, host, kind, _ = _placing_module(tmp_path)
    key = "0402:3922"
    assert app.dispatch(LoadTheme(key=key, path=_theme_with(
        tmp_path / "themes", "Plain", []))).ok
    nothing = app.dispatch(PlaceModule(key=key))
    assert not nothing.ok and nothing.message.startswith("no module draws"), nothing.message
    app.settings.set_inset(key, InsetChoice("viz"))
    host.background.show(key, cast(Any, _Solid((255, 0, 0))), 30)
    placed = app.dispatch(PlaceModule(key=key, x=10, y=20))
    assert placed.ok, placed.message
    element = placed.element
    assert element is not None and element.type == "module"
    assert (element.x, element.y, element.width, element.height) == (10, 20, 320 - 10, 320 - 20)
    assert app.themes.background_config(element.ref) == {"rgb": [0, 0, 255]}
    assert kind.played[-1] == (key, {"rgb": [0, 0, 255]}, (310, 300))
    assert app.media.element(key) is not None and app.media.inset(key) is None
    second = app.dispatch(PlaceModule(key=key, module="viz"))
    assert not second.ok and "already has a module picture" in second.message
    assert [e.type for e in app.dispatch(ResolveOverlay(key=key)).elements] == ["module"]


def test_resizing_the_module_element_draws_the_module_at_its_new_size(
        tmp_path: Path) -> None:
    """A module draws at the size it is started at, so a resized element
    starts it again at the new one -- before, the layout still named the
    same ref and the old picture was stretched (#328: a 154x640 LED Bars
    blown up to 462x1920).  An edit of another element leaves it playing.
    MUTATION CHECK: compare only the ref in ``sync_element``."""
    from trcc.core.commands import AddOverlayElement, LoadTheme, UpdateOverlayElement

    app, _, kind, ref = _placing_module(tmp_path)
    key = "0402:3922"
    assert app.dispatch(LoadTheme(key=key, path=_theme_with(
        tmp_path / "themes", "Placed", [_module_element(ref)]))).ok
    assert kind.played[-1] == (key, {"rgb": [0, 255, 0]}, (100, 80))
    assert app.dispatch(UpdateOverlayElement(key=key, element_id="m1", x=0, y=0,
                                             width=300, height=200)).ok
    assert kind.played[-1] == (key, {"rgb": [0, 255, 0]}, (300, 200))
    plays = len(kind.played)
    assert app.dispatch(AddOverlayElement(key=key, type="text", text="hi")).ok
    assert len(kind.played) == plays


def test_a_module_picture_over_a_video_theme_shows_the_video_around_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The module's background stepping aside for its picture brings the
    theme's own video back around it, its choice kept -- before, its
    ``StopVideo`` had unloaded the video and nothing played it again, so the
    panel was black outside the box (#328).  A theme TRCC shows by itself
    already plays its video: it is not decoded twice.  MUTATION CHECK: drop
    ``_theme_video_plays`` from ``_play_element``, or its ``playback`` guard."""
    from trcc.core.commands import LoadTheme, PlaceModule
    from trcc.services.media import MediaService, Playback

    from .test_video_playback import _encoded_frame

    decoded: list[str] = []

    def load_video(self: MediaService, device_key: str, path: Path,
                   size: Any = None, **_: Any) -> Playback:
        decoded.append(Path(path).name)
        playback = Playback(frames=[_encoded_frame(0xFFFF00FF, 320, 320)] * 2, fps=15)
        self._playbacks[device_key] = playback
        return playback

    monkeypatch.setattr(MediaService, "load_video", load_video)
    app, host, _, ref = _placing_module(tmp_path)
    key = "0402:3922"

    def pixels() -> tuple[tuple[int, ...], tuple[int, ...]]:
        device = app.devices[key]
        app.display.build_frame(info=device.info, theme=app.active_themes[key],
                                sensors={}, profile=device.profile)
        img = app.display.rendered_surface(key)
        return img.pixelColor(250, 250).getRgb()[:3], img.pixelColor(50, 50).getRgb()[:3]

    themes = tmp_path / "themes"
    plain = _theme_with(themes, "VideoPlain", [])
    (plain / "Theme.mp4").write_bytes(b"decoded by the faked load_video")
    assert app.dispatch(LoadTheme(key=key, path=plain)).ok
    host.background.show(key, cast(Any, _Solid((255, 0, 0))), 30)
    assert app.media.playback(key) is None                  # the module took the panel
    decoded.clear()
    assert app.dispatch(PlaceModule(key=key, x=10, y=10, width=100, height=80)).ok
    assert decoded == ["Theme.mp4"] and app.media.live_kind(key) is None
    assert pixels() == ((255, 0, 254), (0, 0, 255))          # the video, the module
    assert app.drawing.panel_source(key) == "viz"

    placed = _theme_with(themes, "VideoPlaced", [_module_element(ref)])
    (placed / "Theme.mp4").write_bytes(b"decoded by the faked load_video")
    assert app.dispatch(LoadTheme(key=key, path=plain)).ok
    host.background.show(key, cast(Any, _Solid((255, 0, 0))), 30)
    decoded.clear()
    assert app.dispatch(LoadTheme(key=key, path=placed, picked=False)).ok
    assert decoded == ["Theme.mp4"] and app.media.element(key) is not None
    assert pixels()[0] == (255, 0, 254)


def test_editing_another_element_keeps_the_module_element(tmp_path: Path) -> None:
    """Sifrik's point 4 (#328): an edit must never drop it.  Every UI edits
    one element by id; the gui's cell round-trip and the whole-layout PUT
    carry its fields whole.  MUTATION CHECK: drop the MODULE arm from
    ``config_fields`` or ``entries_to_configs``."""
    from trcc.core.commands import (
        AddOverlayElement,
        LoadTheme,
        ResolveOverlay,
        SetOverlayConfig,
        UpdateOverlayElement,
    )
    from trcc.ui.presentation.overlay_serialization import (
        config_fields,
        entries_to_configs,
    )

    app, _, _, ref = _placing_module(tmp_path)
    key = "0402:3922"
    assert app.dispatch(LoadTheme(key=key, path=_theme_with(
        tmp_path / "themes", "Placed", [_module_element(ref)]))).ok
    text = app.dispatch(AddOverlayElement(key=key, type="text", text="hi", element_id="t1"))
    assert text.ok, text.message
    assert app.dispatch(UpdateOverlayElement(key=key, element_id="t1", x=99)).ok
    entries = app.dispatch(ResolveOverlay(key=key)).elements
    module = next(e for e in entries if e.type == "module")
    assert (module.ref, module.x, module.y, module.width, module.height) == (
        ref, 40, 40, 100, 80)
    cell = next(c for c in entries_to_configs(entries) if c.id == "m1")
    assert config_fields(cell) == {"x": 40, "y": 40, "type": "module", "ref": ref,
                                   "width": 100, "height": 80}
    whole = [{**dataclasses.asdict(e)} for e in entries]
    assert app.dispatch(SetOverlayConfig(key=key, elements=tuple(whole))).ok
    again = app.dispatch(ResolveOverlay(key=key)).elements
    assert [(e.type, e.ref, e.width) for e in again] == [
        (e.type, e.ref, e.width) for e in entries]


def test_the_windows_export_leaves_a_module_element_out() -> None:
    """The C# has nothing to draw one with; written as a mode-4 text it left
    an empty one in its place.  MUTATION CHECK: drop the filter in
    ``DcCodec.serialize``."""
    from trcc.services._dc import Writer

    text = {"type": "text", "text": "hi", "x": 1, "y": 2}
    module = {"type": "module", "ref": "viz/abc", "x": 0, "y": 0, "width": 9,
              "height": 9}
    # Byte for byte: the reader drops an empty text, so reading back hides it.
    assert (Writer().serialize({"elements": [text, module]})
            == Writer().serialize({"elements": [text]}))
