"""Modules are found by their manifest, and their code loads only when on.

A module that is off must cost nothing -- not even an import -- so the
Modules page lists it from ``module.json`` alone.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from trcc.adapters.modules import ManifestError, read_manifest, specs
from trcc.app import App
from trcc.core.commands import ListModules, SetModuleEnabled

from .conftest import FakePlatform

#: Where the lazy module's code lands once imported.
_PACKAGE = "trcc.modules.lazy.app"

_CODE = '''
from trcc.adapters.modules import BaseModule

IMPORTED = True


class LazyModule(BaseModule, key="lazy"):
    title, summary = "Lazy", "Proves an off module is never imported."

    def _enable(self, host):
        pass

    def _disable(self, host):
        pass
'''


def _manifest(folder: Path, **fields: Any) -> Path:
    """A module.json in *folder* -- the lazy module's, changed by *fields*."""
    folder.mkdir(parents=True, exist_ok=True)
    data = {"key": folder.name, "title": "Lazy",
            "summary": "Proves an off module is never imported.",
            "default_on": False, "icon": "icon.svg",
            "guide": "https://example.invalid/GUIDE_MODULES.md#lazy",
            "capabilities": ["events"], **fields}
    path = folder / "module.json"
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def lazy(tmp_path: Path, module_root: Callable[[Path], Path]) -> Path:
    """A modules folder holding the lazy module, importable as a built-in is
    but not imported; every trace undone afterwards (``module_root``)."""
    root = tmp_path / "modules"
    _manifest(root / "lazy")
    (root / "lazy" / "app.py").write_text(_CODE)
    return module_root(root)


def test_a_manifest_is_read_with_its_icon_beside_it(tmp_path: Path) -> None:
    path = _manifest(tmp_path / "lazy")
    manifest = read_manifest(path)
    assert (manifest.key, manifest.title, manifest.default_on,
            manifest.icon, manifest.capabilities) == (
        "lazy", "Lazy", False, str(tmp_path / "lazy" / "icon.svg"), ("events",))


def test_the_settings_a_report_hides_are_a_list_of_keys(tmp_path: Path) -> None:
    """A wrong one is refused, never read as "nothing is private".  MUTATION
    CHECK: read ``private_settings`` with ``data.get`` alone."""
    path = _manifest(tmp_path / "lazy", private_settings=["name", "latitude"])
    assert read_manifest(path).private_settings == ("name", "latitude")
    for wrong in ("name", [""], [1]):
        _manifest(tmp_path / "lazy", private_settings=wrong)
        with pytest.raises(ManifestError) as e:
            read_manifest(path)
        assert str(e.value) == (f"{path}: private_settings must be a list of the "
                                "keys of its settings a report must hide")


def test_a_key_must_be_a_package_name(tmp_path: Path) -> None:
    """The key names the folder and the package ``trcc.modules.<key>``."""
    path = _manifest(tmp_path / "rgb-lights")
    with pytest.raises(ManifestError) as e:
        read_manifest(path)
    assert str(e.value) == (f"{path}: key 'rgb-lights' is not 2-31 lowercase "
                            "letters, digits or _ -- it is also a package name")


@pytest.mark.parametrize(("change", "reason"), [
    ({"title": ""}, "missing title"),
    ({"summary": None}, "missing summary"),
    ({"key": "other"}, "key 'other' is not its folder's name"),
    ({"capabilities": "events"}, "capabilities must be a list of names"),
    ({"capabilities": ["events", "root"]}, "no such capability: root"),
    *[({"capabilities": ["hardware"], "devices": [bad]}, "devices must be a list of USB "
       "ids, lowercase vvvv:pppp as lsusb prints them")
      for bad in ("0B05:19AF", "0b05-19af", "0b0519af", "b05:19af", "0b05:19af:01")],
    ({"devices": ["0b05:19af"]},
     "devices needs the hardware capability -- it is how a module reaches them"),
    *[({"min_trcc": bad}, "min_trcc must be the oldest TRCC it runs on, as X.Y.Z (9.12.0)")
      for bad in ("9.12", "v9.12.0", "9.12.0-rc1", 9)],
    ({"metrics": [{"name": "outside", "label": "Outside"}]},
     "the metrics capability and metrics go together -- declare the readings it adds"),
    ({"capabilities": ["metrics"]},
     "the metrics capability and metrics go together -- declare the readings it adds"),
    *[({"capabilities": ["metrics"], "metrics": bad}, "metrics must be a list of "
       "objects, each with a name (lowercase letters, digits or _), a label, and "
       "optionally a unit and an explanation")
      for bad in ({"name": "x"}, ["outside"], [{"name": "Outside", "label": "O"}],
                  [{"name": "outside"}], [{"name": "outside", "label": ""}],
                  [{"name": "outside", "label": "O", "unit": 1}],
                  [{"name": "9lives", "label": "O"}])],
    ({"capabilities": ["metrics"], "metrics": [{"name": "a", "label": "A"},
                                               {"name": "a", "label": "B"}]},
     "metrics names must differ"),
])
def test_a_bad_manifest_says_what_is_wrong(
        tmp_path: Path, change: dict[str, Any], reason: str) -> None:
    path = _manifest(tmp_path / "lazy", **change)
    with pytest.raises(ManifestError) as e:
        read_manifest(path)
    assert str(e.value) == f"{path}: {reason}"


def test_a_module_names_the_oldest_trcc_it_runs_on(tmp_path: Path) -> None:
    """Its author's word; one shipped with TRCC says nothing ("")."""
    said = read_manifest(_manifest(tmp_path / "lazy", min_trcc="9.12.0"))
    silent = read_manifest(_manifest(tmp_path / "quiet"))
    assert (said.min_trcc, silent.min_trcc) == ("9.12.0", "")


def test_a_module_names_the_usb_devices_it_needs(tmp_path: Path) -> None:
    manifest = read_manifest(_manifest(tmp_path / "lazy", capabilities=["hardware"],
                                       devices=["0b05:19af", "0b05:1aa6"]))
    assert manifest.asks.devices == ("0b05:19af", "0b05:1aa6")


def test_a_module_declares_the_readings_it_adds(tmp_path: Path) -> None:
    from trcc.core.models import ModuleMetric

    manifest = read_manifest(_manifest(
        tmp_path / "lazy", capabilities=["metrics"],
        metrics=[{"name": "outside", "label": "Outside", "unit": "°C",
                  "explanation": "The air outside"},
                 {"name": "wind", "label": "Wind"}]))
    assert manifest.metrics == (
        ModuleMetric("outside", "Outside", "°C", "The air outside"),
        ModuleMetric("wind", "Wind"))


def test_a_broken_manifest_never_hides_the_others(lazy: Path) -> None:
    (lazy / "broken").mkdir()
    (lazy / "broken" / "module.json").write_text("{not json")
    assert sorted(specs(lazy)) == ["lazy"]


def test_an_off_module_is_listed_but_never_imported(
        lazy: Path, tmp_home: Path) -> None:
    """MUTATION CHECK: load every spec in ``ModuleRunner.__init__`` -- the
    package is imported while the App is built."""
    app = App(platform=FakePlatform(tmp_home), modules=specs(lazy))
    [tile] = app.dispatch(ListModules()).modules
    assert (tile.key, tile.title, tile.enabled, tile.icon, tile.guide) == (
        "lazy", "Lazy", False, True,
        "https://example.invalid/GUIDE_MODULES.md#lazy")
    assert _PACKAGE not in sys.modules
    assert app.modules.loaded == frozenset()

    assert app.dispatch(SetModuleEnabled(key="lazy", enabled=True)).ok
    assert _PACKAGE in sys.modules                      # switched on: loaded
    assert app.modules.loaded == frozenset({"lazy"})


def test_a_module_whose_code_does_not_load_says_so(
        lazy: Path, tmp_home: Path) -> None:
    (lazy / "lazy" / "app.py").write_text("raise ImportError('broken on purpose')\n")
    app = App(platform=FakePlatform(tmp_home), modules=specs(lazy))
    result = app.dispatch(SetModuleEnabled(key="lazy", enabled=True))
    assert (result.ok, result.message.split(":")[0]) == (
        False, "Lazy could not be loaded")
    assert app.modules.on == frozenset()
