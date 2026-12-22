"""The modules this TRCC has: which exist, which are on, and getting more.

Every module the App can run -- built in, installed from the signed index, or
run from the developer's workspace -- with the runner that switches them, the
installer that adds and removes them, and the answers only the whole catalog
can give (which module draws a theme's ``<prefix>/<id>`` background; which
module a panel chose that this TRCC does not have).

It reads module folders through the adapters, so it is part of the
composition root and lives beside ``app.py``, not in ``services/``.  It is
built in two steps: the catalog first, then -- once the App holds its views --
:meth:`enable_saved`, which switches on what the user had on.  A module's
switch-on may dispatch a Command, which asks the App's ``modules``.
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from . import modules as module_folders
from .__version__ import __version__
from .adapters import modules as module_adapters
from .core.errors import ModuleUnavailable
from .core.events import ModuleChanged
from .core.models import WantedModule
from .services.migration import ModuleThemeMove
from .services.module_install import ModuleInstaller
from .services.module_trust import ModuleTrust
from .services.modules import ModuleRunner, ModuleSpec

if TYPE_CHECKING:
    from .core.events import EventBus
    from .core.ports import ContentStore, HttpFetcher, Module, ModuleServices, Platform
    from .services.settings import Settings

log = logging.getLogger(__name__)

#: Module origins whose code nobody reviewed -- named at every start while on.
_UNREVIEWED = frozenset({"unsigned", "workspace"})


class ModuleCatalog:
    """Every module, the runner that switches them, and the installer."""

    def __init__(self, platform: Platform, settings: Settings, events: EventBus,
                 http: HttpFetcher, themes: ContentStore, host: ModuleServices,
                 modules: Mapping[str, type[Module] | ModuleSpec] | None = None,
                 ) -> None:
        log.debug("ModuleCatalog.__init__: %s", "injected" if modules else "found")
        self._platform = platform
        self._settings = settings
        self._events = events
        self._themes = themes
        #: Letting this user reach each module's USB devices -- one for the
        #: App: its tiles read it, installing and switching on ask it.
        self.devices = platform.module_devices()
        self.modules = ModuleRunner(
            {key: self._as_installed(spec) for key, spec in module_adapters.specs(
                user_root=platform.paths().user_modules_dir(),
                refuse=self._not_installed,
                workspace_root=platform.paths().module_workspace_dir(),
                developer=self._settings.app.developer_mode).items()}
            if modules is None else {
                key: m if isinstance(m, ModuleSpec) else ModuleSpec.of(m)
                for key, m in modules.items()},
            host=host, settings=self._settings,
            devices=self.devices)
        #: Getting more modules: the signed index, and the user's own folder.
        self.installer = ModuleInstaller(
            trust=ModuleTrust(module_adapters.Ed25519Checker()), http=http,
            store=module_adapters.FolderModuleStore(platform.paths().user_modules_dir()),
            settings=self._settings, runner=self.modules, load_spec=self._installed_spec,
            forget=self._forget_module, built_in=self._built_in_module,
            publish=self._events.publish, devices=self.devices,
            trcc_version=__version__)

    def enable_saved(self) -> None:
        """Switch on what the user had on, name any unreviewed code that is
        now running, and -- once per user -- move the themes a module draws
        into its folder.  Called by the App once it holds its views."""
        log.debug("ModuleCatalog.enable_saved")
        self.modules.enable_saved()
        self._warn_unsigned_on()
        # Once per user: themes a module draws move into its folder.  After
        # the modules, whose manifests say which module draws what.
        ModuleThemeMove(self._themes, self._platform.paths(), self._settings,
                        self.background_owner).run()

    def _installed_spec(self, key: str) -> ModuleSpec:
        """Installed module *key*, read from the user's folder -- which every
        import of it then searches."""
        root = self._platform.paths().user_modules_dir()
        log.info("_installed_spec: %s in %s", key, root)
        return self._as_installed(module_adapters.spec(
            root / key / module_folders.MANIFEST, origin="installed", user_root=root))

    def _as_installed(self, spec: ModuleSpec) -> ModuleSpec:
        """*spec* as the App installed it: one installed from a folder in
        developer mode says ``unsigned`` wherever its origin shows."""
        record = (self._settings.module_install(spec.manifest.key)
                  if spec.origin == "installed" else None)
        if record is None or not record.unsigned:
            return spec
        log.info("_as_installed: %s is unsigned", spec.manifest.key)
        return dataclasses.replace(spec, origin="unsigned")

    def _warn_unsigned_on(self) -> None:
        """Say, every start, which unsigned modules are on -- so a report
        shows code that nobody reviewed is running."""
        unsigned = sorted(info.key for info in self.modules.infos()
                          if info.origin in _UNREVIEWED and info.enabled)
        if unsigned:
            log.warning("unsigned modules ON (installed from a folder in developer "
                        "mode, or run from the module workspace -- never reviewed): "
                        "%s", ", ".join(unsigned))
        else:
            log.debug("_warn_unsigned_on: none on")

    def rescan_workspace(self) -> tuple[str, ...]:
        """Developer mode switched: the workspace's modules again, live while
        it is on, refused while off -- each switched back on if the user had
        it on.  Every UI hears each one (``ModuleChanged``).  One whose code
        fails on the way off is off all the same, and never stops the rest:
        what it said is that event's note, and among those returned."""
        root = self._platform.paths().module_workspace_dir()
        developer = self._settings.app.developer_mode
        infos = self.modules.infos()
        taken = [i.key for i in infos if i.origin != "workspace"]
        # Out and forgotten BEFORE the scan: the scan imports each module's
        # ``core/`` and registers its Commands and words, which forgetting
        # after it took away again (``trcc weather``: Unknown command).
        notes = {i.key: self._take_out(i.key) for i in infos if i.origin == "workspace"}
        found = module_adapters.workspace_specs(root, developer, taken)
        keys = tuple(sorted(set(notes) | set(found)))
        log.info("rescan_workspace: %s developer=%s -> %s", root, developer, keys)
        for key in keys:
            on = False
            if (spec := found.get(key)) is not None:
                self.modules.add(spec)
                if self._settings.module_enabled(key, spec.manifest.default_on):
                    try:
                        self.modules.switch(key, True)
                        on = True
                    except ModuleUnavailable as e:
                        log.info("rescan_workspace: %s stays off: %s", key, e)
            self._events.publish(ModuleChanged(key=key, enabled=on,
                                               note=notes.get(key, "")))
        self._warn_unsigned_on()
        return tuple(note for note in notes.values() if note)

    def _take_out(self, key: str) -> str:
        """Workspace module *key* off, out and forgotten; what its code said
        if it failed switching off, else ""."""
        log.info("_take_out: %s", key)
        note = ""
        try:
            self.modules.remove(key)
        except ModuleUnavailable as e:
            # Its author's code failed switching off -- off even so
            # (``_disable`` always lets go), so this time its record goes.
            log.warning("_take_out: %s -- taken out anyway", e)
            note = str(e)
            self.modules.remove(key)
        self._forget_module(key)
        return note

    def _not_installed(self, key: str) -> str:
        """Why module *key*, in the user's modules folder, does not run -- ""
        when TRCC installed it there.  A folder copied in by hand is never
        imported: only an install checks what a module is."""
        if self._settings.module_install(key) is not None:
            log.debug("_not_installed: %s was installed", key)
            return ""
        log.warning("_not_installed: %s has no install record", key)
        return (f"{key} was copied into TRCC's modules folder by hand, not "
                "installed through TRCC -- TRCC does not run it")

    @staticmethod
    def _forget_module(key: str) -> None:
        """Module *key*'s code and class gone from this process -- so a newer
        copy is imported, and registered, as if for the first time."""
        from . import ipc

        log.info("_forget_module: %s", key)
        module_folders.forget(key)
        module_adapters.MODULES.unregister(key)
        ipc.forget_types(f"{module_folders.__name__}.{key}")

    @staticmethod
    def _built_in_module(key: str) -> bool:
        """Whether *key* ships with TRCC -- never installed over, nor removed."""
        built_in = (Path(module_folders.__file__).parent / key
                    / module_folders.MANIFEST).is_file()
        log.debug("_built_in_module: %s -> %s", key, built_in)
        return built_in

    def background_owner(self, prefix: str) -> str | None:
        """The installed module that draws ``<prefix>/<id>`` refs -- known
        from its manifest, on or off."""
        found = next((m.key for m in (self.modules.manifest(k) for k in self.modules)
                      if prefix in m.backgrounds), None)
        log.debug("background_owner: %s -> %s", prefix, found)
        return found

    def modules_wanted(self) -> tuple[WantedModule, ...]:
        """Every module a panel chose that this TRCC does not have, with the
        panels that chose it -- the App's join of the saved choices and the
        modules it has.

        A key outlasts its module: an upgrade from a version that shipped one
        as a core feature, or a fresh install, leaves the choice without the
        code.  Only the App can answer it, because an absent module appears in
        no other answer -- which is why every UI used to say nothing at all.
        """
        have = {info.key for info in self.modules.infos()}
        panels: dict[str, list[str]] = {}
        for key in self._settings.device_keys():
            chosen = self._settings.for_device(key).chosen_module
            if chosen is not None and chosen not in have:
                panels.setdefault(chosen, []).append(key)
        wanted = tuple(WantedModule(key=module, panels=tuple(keys))
                       for module, keys in sorted(panels.items()))
        log.info("modules_wanted: %s", {w.key: w.panels for w in wanted} or "none")
        return wanted
