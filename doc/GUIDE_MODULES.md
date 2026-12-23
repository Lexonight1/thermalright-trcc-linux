# Modules

A **module** is a feature you can switch on or off on the **Modules** page, in every TRCC window. A module that is off costs nothing: TRCC does not load its `app.py`, services or window pages (its commands still answer, saying it is off).

> **Where this stands.** **RGB Lighting** is built into TRCC. The **Audio Visualizer** is an add-on: no TRCC package carries it, and you install it from TRCC's signed module list, as you would a module someone else wrote — see [Getting more modules](#getting-more-modules).

---

## Using the Modules page

Open it from the Control Center's title bar (gui), the HUD's Modules panel (hudgui) or the sidebar (qtgui). Each module is one row:

- **Its symbol** on the left, its **name**, and one sentence on **what it does**.
- **Guide ›** opens that module's section of this guide.
- **On / Off** switches it, at once and in every open window — no restart.
- When a module cannot run on your computer, a switch was refused, or switching it off could not undo something, the row says **why, and what to do**, in plain words.

From the command line: `trcc system modules list`, `trcc system modules on <key>`, `trcc system modules off <key>`. From the API: `GET /system/modules`, `POST /system/modules/{key}`.

When a module is off, its tab or sidebar entry is hidden in every window and comes back the moment you switch it on. Anything you still ask of it — from the command line, the API or another window — is refused, with a line saying it is off and where to turn it on. Your choices stay saved: switching a module back on picks up where it left off.

A module's **themes are kept with it**: a theme whose background is an audio visual is saved with the Audio Visualizer and listed only while it is on.

### Getting more modules

**Get modules**, above the list, shows every module in TRCC's module list — the same list as the [modules website](https://lexonight1.github.io/thermalright-trcc-linux/modules/). Each one was read by the maintainer at the exact source it was built from, and signed; TRCC checks both signatures, the author's and the maintainer's, before it installs a byte. *Reviewed is not a guarantee of safety:* a module runs inside TRCC, with your permissions.

- **Install** first says what the module may do — each capability, every website it fetches from, every USB device it unlocks — and installs it only if you accept. It arrives switched on.
- **Update** appears when a newer version is listed. An update that asks for more than you accepted asks again; one from a different author is refused, and a failed update keeps the old version working. A window still running the old code says so — reopen it to finish.
- **Remove** deletes it. Themes made with it stay.
- **Taken back**: when the maintainer withdraws a module, TRCC switches it off on its daily check and its row says why.
- The list carries an expiry date and is renewed by the maintainer. If yours has expired, TRCC installs and updates nothing until it is renewed; installed modules keep running.

From the command line: `trcc system modules available`, `trcc system modules install <key>`, `trcc system modules remove <key>`. From the API: `GET /system/modules/available`, `POST /system/modules/{key}/install`, `DELETE /system/modules/{key}`.

### Developer mode

For trying a module before it is listed — your own, or one you have the source of. **Off by default.** Switch it on with **Developer mode** beside *Get modules*, or `trcc system modules developer on`; **Install from folder…** appears (`trcc system modules install-folder <folder>`).

- It copies the folder in, **unsigned**: nobody reviewed it, and its permission screen says so. It arrives switched **off** — switch it on yourself. After you change the code, install the folder again.
- Its row says *Unsigned — never reviewed* in every window, and while one is switched on TRCC logs a warning naming it at every start — so a `trcc report` shows it too.
- It is never updated or taken back by the list, never unlocks USB devices (write your own udev rule while you develop it), and is refused where a built-in or a signed module of the same key is installed.
- **Remove** deletes it as any other. Switching developer mode off installs nothing more; what you installed this way stays, still marked unsigned.

**Your module workspace.** A module you are writing can run straight from its folder, with nothing to install: put it in the workspace, `~/.trcc-user/workspace/<key>/` (TRCC's user folder on Windows and macOS, `workspace` inside it). While developer mode is on, TRCC runs each module there **live, from that folder**; its row says *Your workspace — unsigned, never reviewed*, and TRCC logs a warning naming it at every start while it is on. While developer mode is off, it is listed but does not run, and says how to run it. To pick up your edits, switch developer mode off and on again, or restart TRCC. TRCC never deletes anything there — it is your folder — and a workspace module named like one TRCC ships, or one you installed, is passed over.

---

## Audio Visualizer

Draws what your computer is playing as a panel's background — TRCC Pipes, the Spike Circle, LED Bars, Cavalier's eleven modes, KarmaViz and MilkDrop — with the theme's mask and readings on top.

**Installing it:** open **Modules → Get modules** and choose **Install** beside Audio Visualizer; it arrives switched on. From the command line, `trcc system modules install visualizer`; from the API, `POST /system/modules/visualizer/install`. It needs TRCC 9.12.0 or newer. If a panel was playing a visual before you upgraded, TRCC kept that choice: the Modules page says which panel wants the Audio Visualizer, and the panel plays its visual again the moment it is installed.

It is one page, the same in every window:

- **gui:** the audio-bars tab beside Cloud backgrounds.
- **hudgui:** **Devices** → your LCD → the **Audio visuals** tab.
- **qtgui:** *Audio visuals* in the sidebar, under the device picker.

Click a tile and it plays on the selected panel; its sliders and the centre picture are below the tiles. If the panel refuses a visual, the page says why.

**Off, Background or Box.** The row above the sliders says where the visual plays, and its lit button always shows what the panel is doing, even when another window or the command line changed it:

- **Off** — the visual plays nowhere: its box closes or its background ends, and the theme shows as it was.
- **Background** — the visual fills the panel. Out of a box it moves to the whole panel; from Off it plays the panel's last visual.
- **Box** — the visual sits in a corner over the theme, which keeps playing underneath with its mask and readings. Pick the corner and the size beside it — **Full panel** covers the whole screen — and light **Over the metrics** to draw it above the readings instead of under them.
- **In a theme** — the overlay editor's **Module Picture** puts what the visual plays on the panel *now* in a rectangle of the theme's layout. It plays live there, under the readings. It starts out filling the panel from where you place it; move it like any element and set its width and height in the boxes beside it, and it redraws at the new size. A theme saved from here keeps it, and loading that theme plays it again. While a theme shows its module picture, the same visual's Background or Box steps aside and comes back with the next theme. The Windows app has no module pictures, so exporting to its format leaves this one out. Command line: `trcc display place-module <key>` (with `--x`, `--y`, `--width`, `--height`); API: `POST /devices/{key}/display/place-module`.
- **Command line:** `trcc display visuals` lists them; `trcc display visual <key> <name>` plays one, and `trcc display visual <key>` stops it. `visual-set`, `visual-picture`, `visual-center` and `visual-tile` do the rest. The box: `trcc display set-inset <key> visualizer` (with `--corner`, `--size` and `--over-metrics`) and `trcc display clear-inset <key>`.
- **API:** `POST /devices/{key}/display/visual`, `GET /display/visuals`, and the other `/display/visual-*` routes; the box is `POST` / `DELETE /devices/{key}/display/inset`.

**What it needs to hear the music:** on Linux, ffmpeg with PulseAudio (or PipeWire's PulseAudio layer), or PipeWire's `pw-record`; on Windows, the `soundcard` package; on a Mac, macOS 14.2 or later and the `catap` package. A visual that cannot hear or draw on your computer says why on its tile. MilkDrop presets go in `~/.trcc/data/visuals/`.

**Switching it off:** every panel playing a visual goes back to its theme, mask and readings still on top, and keeps its choice. Switch it on again and each panel plays its visual again. A theme whose background is a visual, loaded while the Visualizer is off, shows its mask and readings and says it needs the Audio Visualizer; its visual plays the moment you switch it on. To stop a panel's visual for good, pick any other background, or run `trcc display visual <key>`. That works whether the Visualizer is on or off.

---

## RGB Lighting

Lights your RGB memory, your motherboard's RGB (ASUS Aura headers and onboard LEDs) and the devices OpenRGB runs — with built-in effects, a colour that follows a temperature or a load, or the colours of a cooler or an LCD — and lets OpenRGB light your coolers in turn: each gets its own DDP port that OpenRGB sends to, shown over the cooler's own mode while it does ([how](GUIDE_USER.md#openrgb-lights-your-coolers)). **On by default.**

- **gui:** the **RGB** button in the sidebar opens its page — [how to use it](GUIDE_USER.md#rgb-lighting).
- **qtgui:** *RGB Lighting* in the sidebar.
- **Command line:** `trcc system rgb` lists the lights (`--scan` looks again); `ram-effect`, `aura-effect`, `aura-leds`, `aura-blink`, `linked-color` and `follow` set them; `ram-lighting` shows or switches the memory's permission; `openrgb-ports` lists each cooler's DDP port for OpenRGB.
- **API:** `GET /system/rgb`, `POST /system/rgb/scan`, `/system/ram-effect`, `/system/aura-effect`, `/system/aura-leds`, `/system/aura-blink`, `/system/linked-color`, `/system/rgb-follow`, `/system/ram-lighting` and `GET /system/openrgb-ports`.

**What it needs:** memory lighting is off until you allow it on the page, which asks for your password (Linux only, for now). OpenRGB's devices need OpenRGB running with its SDK server on (`127.0.0.1:6742` unless you change it). OpenRGB lighting your coolers needs OpenRGB 1.0 or newer (DDP is not in 0.9).

**Switching it off:** following stops, and the coolers' DDP ports close — a cooler OpenRGB was lighting shows its own mode again. The motherboard's lights go back to the board's own effect, OpenRGB's devices keep what OpenRGB shows, and memory keeps the last colours it was sent — an effect saved on a stick stays saved on it. If you allowed memory lighting, switching RGB off takes that permission back too — with RGB off, nothing in TRCC could remove it later. Where TRCC's polkit files are installed — a distro package, or `trcc system setup` — this needs no password at the computer itself; otherwise it asks for yours. Close that prompt and RGB still goes off; its row then says the permission is still there, and switching RGB on and off again removes it. Closing TRCC, logging out or restarting never removes it. Your choices stay saved — switch RGB on again and it picks up where it left off.

---

## Writing a module

This part is for anyone who wants to make one. Write it in its own repository, try it in [developer mode](#developer-mode), and when it works, [get it listed](#getting-your-module-listed) so anyone can install it with **Get modules**.

### Start from the skeleton

```bash
PYTHONPATH=src python3.12 dev/tools/new_module.py weather --title "Weather" \
    --summary "Today's forecast as a panel background."
```

That copies the `hello` skeleton (`dev/module_template/hello/`) to `src/trcc/modules/<key>/`, the one folder a module lives in — for a module that ships with TRCC. For **your own** module, add `--out` and your name; the folder it makes is the module, and becomes your repository's root:

```bash
PYTHONPATH=src python3.12 dev/tools/new_module.py weather --title "Weather" \
    --summary "Today's forecast as a panel background." \
    --out ~/src/trcc-weather --author "Your Name"
```

Set its `guide` in `module.json` to your README. `hello` is a real, working module with a root, a Command, a page, a CLI group and an API router: the tests load it through the same catalog as every built-in and drive each part, so the skeleton cannot silently go stale.

### Your first module

A module that shows the temperature outside, for a ZIP code. It fetches one number and publishes it as a **reading**; TRCC draws it like any sensor's, wherever a theme puts it. The finished module is in [`dev/module_examples/weather/`](../dev/module_examples/weather/): when something does not work, compare yours with it.

You need a copy of TRCC's source, because the tools are in it, and an LCD cooler to see the result on. Run TRCC from that copy or use a release newer than 9.12.9: that one cannot be told a reading's unit yet (`unit=` in step 3). Run every command from that copy's folder.

**1. Make it.** This puts a copy of the skeleton in your [module workspace](#developer-mode), where TRCC runs it live:

```bash
PYTHONPATH=src python3.12 dev/tools/new_module.py weather --title "Weather" \
    --summary "The temperature outside, for any theme." \
    --out ~/.trcc-user/workspace/weather --author "Your Name"
```

Every file named below is in that new folder, `~/.trcc-user/workspace/weather/`. Delete its `ui/api` folder: this module adds nothing to the API, and that file uses the skeleton's greeting, which you are about to replace.

**2. Say what it needs.** A module can do only what its `module.json` declares. This one fetches from two sites, adds one reading, and remembers your place. Replace the skeleton's `capabilities` and `metrics` with:

```json
  "capabilities": [
    "network",
    "metrics",
    "settings"
  ],
  "metrics": [
    {
      "name": "outside",
      "label": "Outside",
      "unit": "°",
      "explanation": "The temperature outside, where you told Weather you are"
    }
  ],
```

and add the sites after the last line, `min_trcc`, putting a comma at the end of that line — with the settings that say where you live. `trcc report` is posted in a public issue, and prints `<hidden>` for each of those:

```json
  "network_hosts": [
    "api.open-meteo.com",
    "geocoding-api.open-meteo.com"
  ],
  "private_settings": [
    "name",
    "latitude",
    "longitude"
  ]
```

**3. Read the temperature.** Now `app.py`, the module itself. Replace all of it with the four pieces in steps 3 and 4, in order. A fetch can take seconds, so `start` gives it a thread of its own, and `stop` ends that thread:

```python
"""Weather's root: finds a ZIP code, and publishes the temperature there."""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

from trcc.adapters.modules import BaseModule
from trcc.core.errors import HttpFetchError, ModuleUnavailable
from trcc.core.models import celsius_to_fahrenheit
from trcc.core.ports import ModuleHost

from .core import WeatherChanged

log = logging.getLogger(__name__)

FIND = ("https://geocoding-api.open-meteo.com/v1/search"
        "?name={place}&countryCode={country}&count=1")
NOW = ("https://api.open-meteo.com/v1/forecast"
       "?latitude={latitude}&longitude={longitude}&current=temperature_2m")
EVERY_S = 15 * 60


class WeatherModule(BaseModule, key="weather"):
    """Publishes the reading ``weather:outside`` every 15 minutes."""

    title, summary = "Weather", "The temperature outside, for any theme."

    def __init__(self) -> None:
        log.debug("weather: made")
        self._celsius: float | None = None
        self._refreshing = threading.Lock()

    def _enable(self, host: ModuleHost) -> None:
        """Nothing to register: the reading is declared in module.json."""
        log.info("weather: enable")

    def _disable(self, host: ModuleHost) -> None:
        """Nothing to take back: the host removes the reading."""
        log.info("weather: disable")

    def start(self, host: ModuleHost) -> None:
        """A fetch can take seconds, so it gets a thread of its own."""
        log.info("weather: start")
        self._stopped = threading.Event()
        threading.Thread(target=self._run, args=(self._stopped,),
                         name="weather", daemon=True).start()

    def stop(self, host: ModuleHost) -> None:
        """Wakes the thread, which ends."""
        log.info("weather: stop")
        self._stopped.set()

    def _run(self, stopped: threading.Event) -> None:
        log.info("weather: reading every %d s", EVERY_S)
        while not stopped.is_set():
            self._refresh(stopped)
            stopped.wait(EVERY_S)

    def _refresh(self, stopped: threading.Event | None = None) -> None:
        """Fetch and publish, one at a time -- so a slow answer for the old
        place never lands after the new place's."""
        log.debug("weather: refreshing")
        with self._refreshing:
            value = self.temperature()
            if stopped is None or not stopped.is_set():
                self._publish(value)

    def _publish(self, celsius: float | None) -> None:
        """The panel's reading, and word to every window."""
        log.debug("weather: publishing %s °C", celsius)
        self._celsius = celsius
        self.host.metrics.publish("outside", self._in_unit(celsius),
                                  unit=f"°{self.unit()}")
        self.host.publish(WeatherChanged())
```

`host.metrics.publish` is all it takes to show a value; `None` means there is none right now. When the site cannot be reached, the module says so in the log and publishes `None`, so a panel never shows an old temperature as if it were current:

```python
    def temperature(self) -> float | None:
        """The temperature now, in °C; None when there is none to show."""
        place = self.host.settings.app()
        if "name" not in place:
            log.warning("weather: no place yet -- set one with 'trcc weather'")
            return None
        try:
            value = float(self._fetch(NOW.format(**place))["current"]["temperature_2m"])
        except (HttpFetchError, ValueError, KeyError, TypeError) as e:
            log.warning("weather: no temperature: %s", e)
            return None
        log.info("weather: %.1f °C outside", value)
        return value
```

**4. Find the ZIP code.** Open-Meteo gives the weather by latitude and longitude, so the module looks the code up once and keeps the answer in its settings. The weather has its own choice of °C or °F, so someone can have the weather in °F and the CPU in °C. That is why step 2 gives the reading the unit `°`: TRCC leaves it alone, and the module publishes it converted, saying each time which unit it is in. (A reading declared as `°C` is published in °C, and TRCC converts it with every other temperature.)

```python
    def set_place(self, zip_code: str, country: str) -> str:
        """Find the place, keep it, and show its temperature at once.  Where
        the user lives stays out of the log: a report is posted in public."""
        log.info("weather: set_place in %r", country)
        place = self._find(zip_code, country)
        self.host.settings.save_app({**self.host.settings.app(), **place})
        self._refresh()
        return self.now()

    def set_unit(self, unit: str) -> str:
        """Show °C or °F from now on -- here only: TRCC's own unit, which the
        CPU and GPU follow, stays as it is."""
        log.info("weather: set_unit %r", unit)
        if unit not in ("C", "F"):
            raise ModuleUnavailable("Choose C or F")
        self.host.settings.save_app({**self.host.settings.app(), "unit": unit})
        self._publish(self._celsius)
        return self.now()

    def unit(self) -> str:
        """The user's choice; until there is one, what the place uses."""
        saved = self.host.settings.app()
        unit = saved.get("unit") or ("F" if saved.get("country") == "US" else "C")
        log.debug("weather: unit %s", unit)
        return unit

    def now(self) -> str:
        """The place and its temperature, in words."""
        name, value = self.host.settings.app().get("name"), self._in_unit(self._celsius)
        log.debug("weather: now %s, a place set: %s", value, bool(name))
        if not name:
            return ""
        if value is None:
            return f"{name}: no temperature right now"
        return f"{name}: {value:.1f} °{self.unit()}"

    def _in_unit(self, celsius: float | None) -> float | None:
        log.debug("weather: %s °C in the user's unit", celsius)
        if celsius is None or self.unit() == "C":
            return celsius
        return celsius_to_fahrenheit(celsius)
```

The same code can exist in several countries, which is why it asks for the country too. `ModuleUnavailable` is a refusal in words the user reads:

```python
    def _find(self, zip_code: str, country: str) -> dict[str, Any]:
        """Where *zip_code* is.  It becomes part of a web address, so only
        plain letters, digits, spaces and hyphens may pass."""
        log.info("weather: finding a place in %r", country)
        plain = zip_code.replace(" ", "").replace("-", "")
        if not all(part.isascii() and part.isalnum() for part in (plain, country)):
            log.warning("weather: refused -- not plain letters and digits")
            raise ModuleUnavailable("Use plain letters and digits, like 90210")
        url = FIND.format(place=zip_code.replace(" ", "%20"), country=country.upper())
        try:
            found = self._fetch(url).get("results")
        except (HttpFetchError, ValueError) as e:
            log.warning("weather: could not look up the place: %s", e)
            raise ModuleUnavailable("Could not reach Open-Meteo -- try again later") from e
        if not found:
            log.warning("weather: no place found in %r", country.upper())
            raise ModuleUnavailable(f"No place found for {zip_code} in {country.upper()} "
                                    "-- try the town's name instead")
        return {"country": country.upper(),
                **{name: found[0][name] for name in ("name", "latitude", "longitude")}}

    def _fetch(self, url: str) -> dict[str, Any]:
        log.debug("weather: asking Open-Meteo")
        return json.loads(self.host.network.fetch(url))
```

**5. Let the user set it.** Commands carry a request to the module from any window, and the event tells every window that something changed. TRCC logs every Command and its answer, and the log goes into a report: `field(repr=False)` keeps the ZIP code out of it, and `PRIVATE_ANSWER` the town in the answer. This is all of `core/__init__.py`:

```python
"""Weather's Commands and its event -- what every window and the CLI use."""
from __future__ import annotations

import logging
from abc import abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from trcc.core.commands._base import ModuleCommand, ModuleQuery
from trcc.core.errors import ModuleUnavailable
from trcc.core.events import Event
from trcc.core.results import Result

if TYPE_CHECKING:
    from ..app import WeatherModule

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WeatherChanged(Event):
    """A new temperature or place -- every window asks ``WeatherNow`` again."""


@dataclass(frozen=True, slots=True)
class WeatherResult(Result):
    """``message`` is the place and its temperature, or why there is none."""
    unit: str = "C"


class _WeatherCommand(ModuleCommand[WeatherResult, "WeatherModule"]):
    """Asks the module to change something; its refusal is the answer."""
    MODULE: ClassVar[str] = "weather"
    PRIVATE_ANSWER: ClassVar[bool] = True       # it names the user's town

    def run(self, module: WeatherModule) -> WeatherResult:
        log.info("%s", type(self).__name__)
        try:
            return WeatherResult(ok=True, message=self.change(module), unit=module.unit())
        except ModuleUnavailable as e:
            log.warning("%s refused", type(self).__name__)    # the reason can name the place
            return WeatherResult(ok=False, message=str(e), unit=module.unit())

    @abstractmethod
    def change(self, module: WeatherModule) -> str:
        """Do it, and say what the weather is now."""


@dataclass(frozen=True, slots=True)
class SetWeatherPlace(_WeatherCommand):
    """Show the temperature at *zip_code* in *country* (two letters)."""
    TAKES_S: ClassVar[float | None] = 65.0      # three fetches in a row, 20 s each at most
    zip_code: str = field(repr=False)           # where the user lives: never logged
    country: str = "US"

    def change(self, module: WeatherModule) -> str:
        log.debug("SetWeatherPlace.change")
        return module.set_place(self.zip_code, self.country)


@dataclass(frozen=True, slots=True)
class SetWeatherUnit(_WeatherCommand):
    """Show it in *unit*: "C" or "F"."""
    unit: str

    def change(self, module: WeatherModule) -> str:
        log.debug("SetWeatherUnit.change")
        return module.set_unit(self.unit)


@dataclass(frozen=True, slots=True)
class WeatherNow(ModuleQuery[WeatherResult, "WeatherModule"]):
    """The place and its temperature, in words -- "" before there is a place."""
    MODULE: ClassVar[str] = "weather"
    PRIVATE_ANSWER: ClassVar[bool] = True

    def run(self, module: WeatherModule) -> WeatherResult:
        log.debug("WeatherNow.run")
        return WeatherResult(ok=True, message=module.now(), unit=module.unit())
```

and this, all of `ui/cli/__init__.py`, makes it a `trcc` command:

```python
"""``trcc weather 90210`` -- what Weather adds to the CLI."""
from __future__ import annotations

import logging

import typer

from trcc.ui.cli._ctx import get_app

from ...core import SetWeatherPlace, SetWeatherUnit, WeatherNow

log = logging.getLogger(__name__)

GROUP = ""
COMMANDS = typer.Typer()


@COMMANDS.command("weather")
def weather(
    zip_code: str = typer.Argument("", help="Your ZIP or postal code, or your town."),
    country: str = typer.Option("US", help="Its country, as two letters."),
    unit: str = typer.Option("", help="C or F, for the weather only."),
) -> None:
    """Show the temperature outside; with a ZIP code, change where."""
    log.info("cli weather: %s, country %r, unit %r",
             "a place given" if zip_code else "no place given", country, unit)
    app = get_app()
    result = app.dispatch(SetWeatherUnit(unit=unit.upper()) if unit else WeatherNow())
    if result.ok and zip_code:
        result = app.dispatch(SetWeatherPlace(zip_code=zip_code, country=country))
    typer.echo(result.message or "No place yet -- try: trcc weather 90210")
    if not result.ok:
        raise typer.Exit(code=1)
```

**6. Give it a page.** Every TRCC window shows the same one. Copy the finished page, its words in every language, and the icon:

```bash
cp dev/module_examples/weather/ui/qt/__init__.py ~/.trcc-user/workspace/weather/ui/qt/
cp dev/module_examples/weather/i18n.json dev/module_examples/weather/icon.svg \
    ~/.trcc-user/workspace/weather/
```

Most of it is labels and boxes. This is the part to know: the page asks the App instead of keeping its own copy, asks again when anything changes, and never makes the window wait for the internet:

```python
    def on_settings_changed(self, event: object) -> None:
        """Something changed, here or in another window: ask again."""
        log.debug("WeatherPage.on_settings_changed: %s", type(event).__name__)
        if isinstance(event, self.EVENTS):
            self._ask()

    def _ask(self) -> None:
        """What the weather is now -- one question at a time, so an old
        answer never lands on top of a newer one."""
        log.debug("WeatherPage._ask: already asking=%s", self._asking)
        self._ask_again = self._asking
        if not self._asking:
            self._asking = True
            dispatch_in_background(self._app, WeatherNow(), self._show,
                                   failed=_no_answer)

    def _show(self, result: WeatherResult) -> None:
        log.debug("WeatherPage._show: ok=%s unit=%s", result.ok, result.unit)
        self._asking = False
        if self._ask_again:
            self._ask()
        elif result.ok:
            self.now.setText(result.message)
            for unit, button in self.units.items():
                button.setChecked(unit == result.unit)
        else:
            self.problem.setText(result.message)

    def _on_show(self) -> None:
        """The internet can be slow, so the window never waits for it."""
        log.info("WeatherPage._on_show: country=%r", self.country.text())
        self.button.setEnabled(False)
        self._send(SetWeatherPlace(zip_code=self.zip_code.text().strip(),
                                   country=self.country.text().strip()))
```

**7. Run it.** After an edit, switch developer mode off and on again to pick it up; a window that is already open shows a changed page once you reopen it.

```bash
trcc system modules developer on
trcc system modules on weather
trcc weather 90210
trcc weather 75001 --country FR
trcc weather --unit C
trcc sensors
```

`trcc sensors` now lists `weather:outside`, and the windows have a Weather page. Until you choose a unit, a US place shows °F and any other °C. Some countries' codes are missing from Open-Meteo's list; the town's name works in their place: `trcc weather Berlin --country DE`.

**8. Put it on the panel.** It is drawn over the theme, so have one showing. `trcc device list` shows your cooler's key; use it in place of `0402:3922`:

```bash
trcc display overlay-add 0402:3922 metric --metric weather:outside \
    --format "{value:.0f}{unit}" --x 40 --y 40
```

`{unit}` is the unit the module last published with, so the panel shows `46°F`, and `8°C` once you choose °C.

If something is wrong, the log says what: every line your module writes is in `~/.trcc/trcc.log`, marked `trcc.modules.weather`.

**Where to go next:** draw a whole [background](#capabilities) instead of a number, write its tests ([`tests/test_module_example.py`](../tests/test_module_example.py) is this module's), and [get it listed](#getting-your-module-listed).

### One folder, fixed names

A module is a small copy of TRCC's own layout. Each part has a fixed name, and TRCC finds it there — nothing lists it:

| Where | What | Loaded |
|---|---|---|
| `module.json`, `icon.svg`, `i18n.json` | its row on the Modules page, and its words in every language | always — without importing anything |
| `core/` | its Commands, Results and events | always, so its Commands are known in every window and refused while it is off |
| `app.py` | its root: the `Module` class, holding its own state | when it is switched on |
| `services/`, `adapters/` | its own logic, and the protocols it speaks to hardware the host lets it reach | by `app.py` |
| `ui/qt/` | exports `PAGE`: a widget that also extends `ModulePage` (`trcc.ui.module_page`) — its page, **one page every window shows**: the gui as a mode tab, qtgui as a sidebar entry, hudgui as a tab of a device's panel. Built as `PAGE(app=bus, look=look)`; it draws with the window's `look` (a `ModuleLook`: its tiles, its controls' style, its dimmed and status styles), never a window's own styles, so a new window shows it with nothing written for it | while it is on |
| `ui/gui/` | exports `VIEW`: a widget that also extends `ModuleView` — a whole page its sidebar button opens (built with `app=` and `bridge=`, the window's events: `bridge.frame_sent`, `bridge.forward(MyEvent, "module_event")`, `bridge.add_preview(widget)`) | while it is on |
| `ui/qtgui/` | exports `PANEL`: a `BasePanel` with a `LABEL` — its sidebar entry; for a page that is not under an LCD (qtgui shows a `ui/qt/` page itself) | while it is on |
| `ui/cli/` | exports `GROUP` (the `trcc` group, `""` for the top) and `COMMANDS` (a Typer app) | always, on or off |
| `ui/api/` | exports `ROUTERS`, the FastAPI routers it adds | always, on or off |

The windows show a module's tab, button or entry only while it is on, and follow it being switched in any window. The CLI and the API carry an installed module's commands whether it is on or off; while it is off, they answer that it is off and where to turn it on.

The same layer rules apply inside a module as in TRCC itself, and the same tests check them. TRCC never imports a module by name, and a module never imports another module, or anything of TRCC's but its core, its UI and the module SDK.

### Its Commands

A module's Commands extend `ModuleCommand` (or `ModuleQuery` for a question), name the module in `MODULE`, and do their work in `run(self, module)`. That method gets the module's own root, its `app.py` class, never the App. Their names travel between windows and the shared App, so a name TRCC already uses is refused.

### Its words

`i18n.json` holds `{"<language>": {"<English>": "<translation>"}}` for every language TRCC offers. `dev/tools/i18n_gaps.py` lists what is missing and merges new translations; a test fails while any language lacks a word.

### module.json

The Modules page lists a module from this file alone.

| Field | Meaning |
|---|---|
| `key` | its name everywhere — the folder name, the Python package (`trcc.modules.<key>`), the Command tag; lowercase letters, digits and `_` |
| `title` | the name on its row |
| `summary` | one plain sentence on what it does for the user |
| `version` | its version |
| `min_trcc` | the oldest TRCC it runs on, as `X.Y.Z` — `new_module.py --out` fills in the TRCC you make it with; raise it when your module starts using something newer. Required to be listed: an older TRCC refuses to install it, saying which TRCC it needs. A module built into TRCC leaves it out |
| `default_on` | on for someone who never chose (new modules start `false`) |
| `icon` | a file beside `module.json`, drawn 40 × 40 on its row |
| `guide` | a link to its section of this guide |
| `capabilities` | what it may ask TRCC for — see below; anything else is refused |
| `backgrounds` | the theme background refs it draws (`<prefix>/<id>`), so a theme can name the module it needs even while that module is off |
| `network_hosts` | the internet sites it fetches from, as public hostnames (`api.open-meteo.com`) — required with the `network` capability, refused without it; never `localhost` or an IP address |
| `author` | who wrote it, by name — shown on its tile and by `trcc system modules list`; for a module from the index it must be the name TRCC reviewed, and only TRCC's own modules say `Lexonight` |
| `devices` | the USB devices it needs you to reach, as `lsusb` prints their ids (`0b05:19af`) — needs the `hardware` capability; see [USB devices](#usb-devices) |
| `metrics` | the readings it adds, each `{"name", "label", "unit", "explanation"}` — `name` is lowercase letters, digits and `_`; `label` is what a picker shows; `explanation` says in plain words what it measures (a picker's tooltip) — required with the `metrics` capability, refused without it |
| `private_settings` | the keys of its settings whose values are the user's own — where they live, an account. `trcc report` is posted in a public issue, and prints `<hidden>` for each, in the settings and in any log line that holds one. Keep them out of your own log lines too, and mark a Command field that carries one `field(repr=False)` |

### When each hook runs

A module's class extends `BaseModule` and names its key in the class line: `class WeatherModule(BaseModule, key="weather")`.

| Hook | When | What belongs there |
|---|---|---|
| `pre_enable` | before switching on | can it run here? Refuse with `ModuleUnavailable` |
| `_enable` | switching on — in **every** TRCC process, a one-shot command's too | **register only**: subscriptions, entries. Never hardware, never a thread |
| `start` | when the session starts, or when switched on inside one | hardware and threads |
| `stop` | when the session ends, or before switching off | stop what `start` began |
| `turning_off` | before switching off — **only** when the user does it, never when TRCC closes | undo what that choice alone should undo, such as a permission the user granted; return a note for the row, or `""` |
| `_disable` | switching off, and when TRCC closes | take out what `_enable` registered (subscriptions are taken back for you) |

A module that raises in any hook is switched back off and its row says why — it can never break TRCC or be left half on.

### Capabilities

A module never gets the App itself. It gets a **host** that offers only what its `module.json` declares. Beside the events (`host.subscribe`, `host.publish`), each capability is one small port on the host — `host.panels`, `host.background`, `host.settings`, `host.themes`, `host.sound`, `host.gpu`, `host.files`, `host.frames`, `host.readings`, `host.metrics`, `host.hardware`, `host.lights`, `host.password`, `host.network` — and reaching one its manifest does not declare is refused:

| Capability | What it lets the module do |
|---|---|
| `events` | hears what happens in the app |
| `panels` | knows which LCD panels are attached, and their size |
| `background` | draws a panel's background (the theme's mask and metrics stay on top) |
| `settings` | keeps its own settings, for the app and for each panel |
| `themes` | lets themes save and load a background it draws |
| `sound` | hears what the computer is playing |
| `gpu` | draws with the graphics card |
| `files` | reads its own files in TRCC's data folder, and makes PNG pictures |
| `frames` | sees the picture each LCD panel shows |
| `readings` | reads the computer's sensor readings |
| `metrics` | adds its own readings, which a theme shows like any sensor's |
| `hardware` | reaches lighting chips: memory, the motherboard, OpenRGB |
| `password` | may ask for your password, to reach hardware the system guards |
| `network` | fetches from the internet sites its module.json names, and no others |
| `lights` | shows colours another program sends on a cooler's LEDs, over the cooler's own effect, while they arrive |

A `background` module's picture can also go in a **box** over the theme, which the user places — a corner, a size or the full panel, under the metrics or over them; the module draws exactly as it would for the background. A frame of `width*height*4` bytes is read as RGBA, and where it is transparent the theme shows through.

A theme can also place it: a **module element** in the theme's layout names what the module draws (the same `<prefix>/<id>` a theme background uses) and a rectangle. TRCC hands that to the module's background kind (`play`), and the module draws as it always does — its `host.panels.size` is the rectangle's. Nothing to add to a module for it.

`host.network.fetch(url)` fetches over https from the sites in `network_hosts` only — the default port, no user name in the URL, at most 2 MB, 20 seconds — and only when the site's name resolves to an address on the public internet, never this computer or the local network. A redirect is held to the same rule, so an allowed site cannot send the module anywhere else. A module that opens sockets or imports a network library itself is not listed.

`host.metrics.publish(name, value)` sets one of the readings its `module.json` declares; `None` means it has no value right now, and it is left out until one comes. A theme shows it with the ordinary metric element, by its id: `<module>:<name>` — or `<module>:<name>:temp` when its `unit` is `°C`, which is what makes it show in °F for a user who chose Fahrenheit, exactly like `cpu:temp`. Publish in °C; TRCC converts. When your module lets its user choose the unit, declare another one and say which each value is in: `host.metrics.publish(name, value, unit="°F")` (needs a TRCC newer than 9.12.9). Text on the panel shows it where its format says `{unit}`. A name the manifest does not declare is refused, and switching the module off takes every reading it added away.

`host.settings.preferences()` gives the user's temperature unit (`"C"` or `"F"`) and language, read-only — the ones TRCC's own overlays use, so a picture the module draws agrees with the readings on top of it. Subscribe to `TempUnitChanged` and `LanguageChanged` (the `events` capability) to redraw when the user changes either.

`host.hardware.open_hid(vid, pid, report_id)` opens a USB HID device — never one of TRCC's own LCD panels. TRCC drives those itself, and a second program writing to one would scramble what it shows, so asking for one is refused.

#### USB devices

A device the system guards — on Linux, any USB device without a udev rule — is reachable only by root. A module that drives one names it under `devices`, and its install screen names each one: *unlocks USB device 0b05:19af for every program you run*. That is what it does: once you accept, TRCC's root helper `trcc-module-devices` writes one udev rule for the module (`/etc/udev/rules.d/70-trcc-module-<key>.rules`), asking for your password, and from then on you — and every program you run — can open those devices. The helper builds that rule itself from the ids alone, so a module cannot put anything else in it. An update that adds a device asks again; removing the module, or TRCC taking it back, takes the devices back at once. On Windows and macOS any program may already open a USB HID device, so nothing is asked. On NixOS, where `/etc` is built from your configuration, TRCC names the rule to add. A module installed from a folder in developer mode never gets one — write your own rule while you develop it.

When it is switched off, TRCC takes back what it still holds: its subscriptions, its frame watchers, its background kinds, and the panels it draws, each keeping its choice. More capabilities arrive as modules need them — one at a time, each with a reason.

### Rules

1. **Plain words with a next step.** Every refusal is shown to the user as written: *"Needs working graphics drivers — see the guide"*, not *"no OpenGL"*.
2. **Register in `_enable`, run in `start`.** `_enable` runs even for a one-shot command; hardware grabbed there would be grabbed by every `trcc …` call.
3. **Everything through the host.** From TRCC itself a module imports only `trcc.core` (shared types), `trcc.ui` (for its faces) and `trcc.adapters.modules` (`BaseModule`). The App, the Platform, any service or adapter comes through the host. If you need something the host does not offer, that is a new capability, added to TRCC itself. A test enforces this, on the skeleton too.
4. **Your Commands live in your module.** They extend `ModuleCommand` and set `MODULE = "<key>"`; TRCC then refuses them, in every window, while the module is off.
5. **Log every function**, as all TRCC code does — a user's `trcc report` is often all there is to go on.
6. **Test it** through the App and each UI, the way `tests/test_module_skeleton.py` tests `hello`.

### Getting your module listed

Listing is how a module reaches everyone through **Get modules**. Nothing is listed unread: the maintainer reads your source at the commit you tag, **every version**, and signs the list only then. The tools are in TRCC's repository, `dev/tools/`.

1. **Make your author key**, once. Keep the `.key` file private and safe — every update must be signed by the same key, and a module whose key changes is refused as an update.
   ```bash
   PYTHONPATH=src python3.12 dev/tools/sign_module_index.py keygen ~/.config/trcc-author/me
   ```
2. **Pack a release** from the tagged commit, and attach the `.zip` to that tag's GitHub release. The bundle holds only a module's fixed names, packed the same on every machine, so the review can pack your commit again and get the same bytes.
   ```bash
   git tag v1 && git push origin v1
   PYTHONPATH=src python3.12 dev/tools/module_bundle.py . -o weather-1.zip
   ```
3. **Sign it** with your key. It prints the signature.
   ```bash
   PYTHONPATH=src python3.12 dev/tools/sign_module_index.py author-sign weather-1.zip --key ~/.config/trcc-author/me.key
   ```
4. **Ask for it to be listed**: open a [List my module](https://github.com/Lexonight1/thermalright-trcc-linux/issues/new?template=list-my-module.yml) issue with your repository, the tag, the bundle's URL, your `.pub` key and the signature, and say why it needs each thing it asks for.

The review (`dev/tools/review_module.py`) packs your tagged commit again and compares it with your bundle byte for byte, checks your signature, and reads the code without running it. It refuses a library TRCC does not ship, any network use outside `host.network`, `exec`/`eval`, reaching an import or an attribute by a computed name, running a program, and native code (`ctypes`, `cffi`) — a module that can do any of those can do anything, so reading its Python would prove nothing. It flags writing or deleting files for a closer read, and it holds a module to the bar TRCC's own code meets — the rules above, logging included. For an update it shows what changed since the version last listed: that difference is what gets read.

Once that reading is done, a second stage runs your module: its own tests, and TRCC's module smoke test through every window, the command line and the API, inside a sealed container with no network. TRCC's own add-on, the Audio Visualizer, is the one exception to the native-code rule: it draws with OpenGL and libprojectM, it is TRCC's own code, and TRCC's tests run it on every change. Its own tests are in TRCC's suite, in `tests/module_visualizer/` -- the folder every module's tests go in -- and the second stage runs them against the published bundle, inside the same container. The review knows it by its key and the maintainer's author key; any other module using that key, or the author name `Lexonight`, is refused.

**An update** is the same four steps with a new version in `module.json` and a new tag — and a new `min_trcc` if it now needs a newer TRCC. **Taken back:** a listed module found doing something it should not is withdrawn from the list, and every TRCC that installed it switches it off and says why.
