#!/usr/bin/env python3
"""Run every install route ``doc/GUIDE_INSTALL.md`` gives, each in a container.

The question this answers: **does the command we tell a user to type still
install a TRCC that works?**  Not "is the package in the repo"
(``check_program_deps.py`` asks that) -- the whole route, run the way the guide
says, then asked what it got.

Why it exists (2026-12-02): one commit changed the pipx command in every
distro's section after measuring five of them.  Alpine was not one, and PyPI
has no musl PySide6, so the new command could not install there at all.  The
change was right where it was measured and wrong where it was not, and nothing
would have said so until an Alpine user did.

**The routes come from the guide itself, never a copy of it.**  Each ``###``
section's bash blocks run verbatim, ``sudo`` dropped (the container is root),
with ``trcc-linux`` on the install line swapped for a wheel of this tree --
what the guide will describe once it ships (``--pypi`` installs the published
release instead).  Blocks inside ``>`` quotes are alternatives and do not run.
The route stops at the install line: ``trcc system setup`` writes udev rules
and triggers udev, which reached this machine's real ``/sys`` from a container
once, and ``trcc gui`` needs a display.

What the guide cannot say is which container a section runs in.  That is
:data:`ROUTES`, and a section that no container can run is in
:data:`NOT_RUN` with the reason.  ``tests/test_install_routes.py`` fails when a
section with a pip or pipx install is in neither, so a new section cannot go
unaudited.

After the install, a probe asks the installed TRCC where PySide6, ``hid`` and
dbus/gi come from (through TRCC's own ``load_dbus_glib``) and what
``trcc doctor`` says about them.

ONLINE and slow (~4 min a route, one at a time), so it is a release step, not
a test.  Every container is capped (``--memory=2g --cpus=2``), gets no device,
and is started from a scratch folder -- never the repo, where SELinux asks the
user about it.

Run:   python3 dev/tools/install_routes.py               # every route
       python3 dev/tools/install_routes.py --route alpine # names containing it
       python3 dev/tools/install_routes.py --list        # routes, run nothing
Exit:  0 = every route installs and imports PySide6, 1 = at least one does not.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
GUIDE = _ROOT / "doc" / "GUIDE_INSTALL.md"
_SECONDS_PER_ROUTE = 1500

# ── the guide, read ─────────────────────────────────────────────────────────

_HEADING = re.compile(r"^#{2,3} (?P<title>.+?)\s*$")
#: An unquoted fence, indented or not; group 1 is its language, if any.
_FENCE = re.compile(r"^\s*```\s*(\w*)\s*$")
_SHELLS = {"", "bash", "sh"}
#: A line that installs TRCC itself: pip, pip3 or pipx, any flags, the name.
_INSTALLS_TRCC = re.compile(r"^(?:pipx|pip3?|python3 -m pip) install\b.*(?<![\w./-])trcc-linux(?![\w.-])")


@dataclass(frozen=True)
class Section:
    """One ``##``/``###`` heading and the bash it runs, quoted blocks left out."""
    title: str
    lines: tuple[str, ...]

    @property
    def installs_trcc(self) -> bool:
        return any(_INSTALLS_TRCC.match(_unsudo(line)) for line in self.lines)


def sections(markdown: str) -> list[Section]:
    """Every heading with the lines of its unquoted shell blocks, in order.

    Every fence opens or closes a block, whatever its language, so a
    ``powershell`` block cannot leave the rest of the guide inside-out;
    only ``bash``/``sh``/bare blocks are kept."""
    found: list[Section] = []
    title, lines = "", []
    block: str | None = None            # the open block's language, if any
    for raw in markdown.splitlines():
        if fence := _FENCE.match(raw):
            block = fence[1] if block is None else None
            continue
        if block is not None:
            if block in _SHELLS:
                lines.append(raw)
            continue
        if heading := _HEADING.match(raw):
            if title:
                found.append(Section(title, tuple(lines)))
            title, lines = heading["title"], []
    if title:
        found.append(Section(title, tuple(lines)))
    return found


def _unsudo(line: str) -> str:
    """The command as root types it: no ``sudo``, no leading blanks."""
    return re.sub(r"^sudo\s+", "", line.strip())


def script_for(section: Section, wheel: str | None) -> str:
    """The section's commands up to and including the one installing TRCC.

    Comments and blank lines go; ``trcc-linux`` on that one line becomes
    *wheel* when given.  Everything after it -- setup, launch -- does not run.
    """
    commands: list[str] = []
    for line in section.lines:
        command = _unsudo(line)
        if not command or command.startswith("#"):
            continue
        if _INSTALLS_TRCC.match(command):
            if wheel:
                command = re.sub(r"(?<![\w./-])trcc-linux(?![\w.-])", wheel, command)
            commands.append(command)
            return "\n".join(["export PATH=/root/.local/bin:$PATH", *commands]) + "\n"
        commands.append(command)
    raise ValueError(f"{section.title!r} has no line installing trcc-linux")


# ── which container runs which section ──────────────────────────────────────

@dataclass(frozen=True)
class Route:
    """A section run in one image.  *ready* and *env* bring a fresh container
    to the state a real machine is already in -- a synced package index,
    debconf already configured -- and are never a step the guide left out.
    *answer* is what the user types at every prompt: ``y``, or the empty line
    that takes the default where the prompt wants a number (pacman's provider
    choice loops forever on ``y``).  *tty* runs the route in a terminal, for a
    package manager that will not read its answers from a pipe (zypper)."""
    section: str
    image: str
    ready: str = ""
    note: str = ""
    env: tuple[str, ...] = ()
    answer: str = "y"
    tty: bool = False

    @property
    def name(self) -> str:
        tag = self.image.rsplit("/", 1)[-1].replace(":", "-").replace("-latest", "")
        return f"{_slug(self.section)}@{tag}"


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower().split("/")[0].split("(")[0]).strip("-")


_APT = "apt-get update -qq"
#: A fresh image has never configured debconf; a real machine has, so its
#: questions (tzdata's timezone) take their defaults instead of looping on ``y``.
_DEBCONF = ("DEBIAN_FRONTEND=noninteractive",)
#: -Syu, never -Sy: a real Arch box is current, and syncing without upgrading
#: an older image is Arch's partial upgrade (openssl-3 file conflicts, 12-02).
_PACMAN = "pacman -Syu --noconfirm"
_XBPS = "xbps-install -Syu xbps && xbps-install -Syu"
_DEBIAN_12 = "docker.io/library/debian:12"
_FEDORA = "registry.fedoraproject.org/fedora"

#: Every runnable section, by its exact heading in the guide.
ROUTES: tuple[Route, ...] = (
    Route("Fedora / Nobara (pip)", f"{_FEDORA}:44"),
    Route("Fedora / Nobara (pip)", f"{_FEDORA}:45"),
    *(Route("Ubuntu / Debian / Mint / Pop!_OS / Zorin (pip)", f"docker.io/library/{image}", _APT,
            env=_DEBCONF)
      for image in ("debian:13", "ubuntu:22.04", "ubuntu:24.04", "ubuntu:26.04")),
    Route("Arch / CachyOS / Manjaro / EndeavourOS / Garuda (pip)",
          "docker.io/library/archlinux:latest", _PACMAN, answer=""),
    Route("openSUSE (pip)", "docker.io/opensuse/tumbleweed:latest",
          "zypper -n --gpg-auto-import-keys refresh", tty=True),
    Route("Void Linux", "ghcr.io/void-linux/void-glibc-full:latest", _XBPS),
    # No Void musl route: the guide says musl does not work (no musl PySide6
    # on PyPI, and Void's own carries no metadata pip can see; 2026-12-02).
    Route("Alpine Linux", "docker.io/library/alpine:latest"),
    Route("ChromeOS (Crostini)", _DEBIAN_12, _APT, "Crostini is Debian 12", _DEBCONF),
    Route("Asahi Linux (Apple Silicon)", f"{_FEDORA}:44", "",
          "x86_64 stand-in: the aarch64 wheels are not exercised"),
    Route("Raspberry Pi / ARM SBCs", _DEBIAN_12, _APT,
          "x86_64 stand-in for Raspberry Pi OS 12: the aarch64 wheels are not exercised",
          _DEBCONF),
)

#: Sections with a pip/pipx install that no container here can run, and why.
NOT_RUN: dict[str, str] = {
    "Gentoo": "emerge compiles pipx, ffmpeg, PortAudio and 7-Zip from source: "
              "hours in a 2 GB container",
    "Solus": "no Solus container image",
    "Bazzite / Aurora / Bluefin / Fedora Atomic":
        "rpm-ostree needs a booted image; its venv is the same pip-in-a-venv "
        "the Fedora routes run",
    "SteamOS (Steam Deck)": "its route is install-steamos.sh on SteamOS's own "
                            "read-only image (the SteamOS VM, not a container); "
                            "the pip line runs in a Distrobox on that host",
    "Vanilla OS": "apx needs a Vanilla host to create its subsystem",
    "FreeBSD (experimental)": "no FreeBSD container",
}


# ── one route, in a container ───────────────────────────────────────────────

#: Asked of the installed TRCC's own Python, after the install.
_PROBE = r'''
import json, re, subprocess, sys

def where(name):
    try:
        module = __import__(name, fromlist=["_"])
    except Exception as e:
        return f"FAIL {type(e).__name__}: {str(e)[:80]}"
    return re.split(r"/(?:site|dist)-packages", module.__file__)[0]

def window():
    """What Qt's X11 window plugin cannot load here.  A container has no
    desktop, so this is what the route leaves to the desktop -- a row to read,
    not a verdict: QtWidgets importing proves no window can open (12-03)."""
    try:
        from PySide6.QtCore import QLibraryInfo
        plugin = (QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)
                  + "/platforms/libqxcb.so")
        import glob, os
        if not os.path.exists(plugin):
            return f"no X11 plugin at {plugin}"
        # ldd first; glibc's own loader lists the same.  Void's ldd is on PATH
        # but will not start -- it is a bash script, and its image has no bash
        # (12-03) -- so a loader is tried whenever ldd fails to run.
        loaders = [["ldd"]] + [[path, "--list"] for path in
                               glob.glob("/lib*/ld-linux*.so*") + glob.glob("/usr/lib*/ld-linux*.so*")]
        for loader in loaders:
            try:
                ldd = subprocess.run([*loader, plugin], capture_output=True,
                                     text=True, timeout=30)
                break
            except OSError:
                continue
        else:
            return "unchecked: neither ldd nor a glibc loader would run"
    except Exception as e:
        return f"unchecked: {type(e).__name__}: {str(e)[:60]}"
    text = ldd.stdout + ldd.stderr
    # glibc ldd, musl ldd, and glibc's loader -- which stops at the first
    # library it cannot open, so it names one at a time.
    missing = sorted({a or b or c for a, b, c in re.findall(
        r"^\s*(\S+) => not found|Error loading shared library (\S+?):"
        r"|error while loading shared libraries: (\S+?):", text, re.M)})
    return "every library found" if not missing else "needs " + " ".join(missing)

out = {"PySide6": where("PySide6.QtWidgets"), "hid": where("hid"), "window": window()}
try:
    from trcc.adapters.system._hotplug import load_dbus_glib
    dbus = load_dbus_glib()[0]
    out["dbus/gi"] = re.split(r"/(?:site|dist)-packages", dbus.__file__)[0]
except Exception as e:
    out["dbus/gi"] = f"FAIL {type(e).__name__}: {str(e)[:80]}"
doctor = subprocess.run([sys.argv[1], "doctor"], capture_output=True, text=True,
                        stdin=subprocess.DEVNULL, timeout=180).stdout
for check in ("pyside6", "hidapi", "power-events", "usb-backend"):
    line = re.search(rf"\[(\w+)\s*\] {check} +(.*)", doctor)
    out[check] = f"{line[1]} {line[2][:70]}" if line else "(no line)"
print("PROBE " + json.dumps(out))
'''

#: Inside the container: ready, the route with every prompt answered, the probe.
_RUNNER = r'''
( {ready} ) > /tmp/ready.log 2>&1 || {{ echo "READY_FAILED"; tail -3 /tmp/ready.log; }}
if command -v bash > /dev/null; then SH=bash; else SH=sh; fi
if [ {tty} = 1 ]; then
  # One answer a second, never ``yes``: script relays its input to the
  # terminal and holds whatever is not read yet in memory -- an endless
  # ``yes`` grew it until the 2 GB cap killed the route (exit 137), and a
  # finite answer list ends the input, which zypper reads as EOF (12-02).
  while :; do echo '{answer}'; sleep 1; done |
    script -qec "stty -echo; $SH -e -x /route.sh" /dev/null > /tmp/route.log 2>&1
else
  yes '{answer}' | $SH -e -x /route.sh > /tmp/route.log 2>&1
fi
RC=$?
echo "ROUTE_RC=$RC"
tr -d '\r' < /tmp/route.log | grep '^+ ' | tail -1 | sed 's/^/LAST_STEP /'
grep -iE '^ *error|conflicting|failed to build|unable to locate|no match' /tmp/route.log | head -3 | sed 's/^/ERROR /'
[ "$RC" = 0 ] || tail -8 /tmp/route.log | sed 's/^/TAIL /'
T=$(PATH=/root/.local/bin:/usr/local/bin:$PATH command -v trcc) || {{ echo 'PROBE {{"error": "no trcc on PATH"}}'; exit 0; }}
# The shebang, flags and all: pipx writes ``#!.../python -E``.
set -- $(head -1 "$T" | sed 's/^#!//')
"$@" /probe.py "$T" > /tmp/probe.log 2>&1
grep '^PROBE ' /tmp/probe.log || {{ echo 'PROBE {{"error": "probe did not run"}}'; tail -6 /tmp/probe.log | sed 's/^/TAIL /'; }}
'''


@dataclass
class Outcome:
    """What one route came back with."""
    route: Route
    installed: bool = False
    last_step: str = ""
    errors: tuple[str, ...] = ()
    probe: dict[str, str] | None = None

    @property
    def works(self) -> bool:
        return (self.installed and self.probe is not None
                and not self.probe.get("PySide6", "FAIL").startswith("FAIL"))


def run_route(route: Route, guide: list[Section], work: Path, wheel: Path | None) -> Outcome:
    """Run *route* in its container and read back what it reported."""
    section = next(s for s in guide if s.title == route.section)
    (work / "route.sh").write_text(
        script_for(section, f"/w/{wheel.name}" if wheel else None), encoding="utf-8")
    (work / "probe.py").write_text(_PROBE, encoding="utf-8")
    mounts = ["-v", f"{work / 'route.sh'}:/route.sh:ro,Z",
              "-v", f"{work / 'probe.py'}:/probe.py:ro,Z"]
    if wheel:
        mounts += ["-v", f"{wheel.parent}:/w:ro,Z"]
    env = [f"--env={pair}" for pair in route.env]
    # podman's own --timeout kills the CONTAINER.  Python's kills only the
    # podman client: three stuck routes ran on for six hours that way, their
    # pasta helpers holding enough pipe memory that new pipes were made at a
    # page or two, and ci_local's daemon smokes blocked on a full stderr
    # (2026-12-02).  Python's stays as a backstop.
    command = ["podman", "run", "--rm", f"--timeout={_SECONDS_PER_ROUTE}",
               "--memory=2g", "--cpus=2", *mounts, *env,
               route.image, "sh", "-c",
               _RUNNER.format(ready=route.ready or "true", answer=route.answer,
                              tty=int(route.tty))]
    try:
        done = subprocess.run(command, cwd=work, capture_output=True, text=True,
                              timeout=_SECONDS_PER_ROUTE + 60, check=False)
    except subprocess.TimeoutExpired:
        return Outcome(route, errors=(f"timed out after {_SECONDS_PER_ROUTE}s",))
    output = done.stdout + done.stderr
    outcome = _read(route, output)
    if "ROUTE_RC=" not in output:
        # The container ended before its report: podman's own --timeout, an
        # image that would not pull, the 2 GB cap.  Say so, with what it did
        # print -- the v9.12.6 gate read two Fedora routes as "failed before
        # any step" and kept nothing to say why (2026-12-03).
        tail = [line[:160] for line in output.splitlines() if line.strip()][-4:]
        outcome.errors = (f"no route report: podman exited {done.returncode}",
                          *tail, *outcome.errors)
    return outcome


def _read(route: Route, output: str) -> Outcome:
    """The container's report lines, as an :class:`Outcome`."""
    outcome = Outcome(route)
    errors: list[str] = []
    for line in output.splitlines():
        if line.startswith("ROUTE_RC="):
            outcome.installed = line == "ROUTE_RC=0"
        elif line.startswith("LAST_STEP + "):
            outcome.last_step = line.removeprefix("LAST_STEP + ")
        elif line.startswith(("ERROR ", "TAIL ", "READY_FAILED")):
            errors.append(line.removeprefix("ERROR ").removeprefix("TAIL ")[:160])
        elif line.startswith("PROBE "):
            outcome.probe = json.loads(line.removeprefix("PROBE "))
    outcome.errors = tuple(errors)
    return outcome


def build_wheel(work: Path) -> Path:
    """A wheel of this tree, built from *work* -- not from the repo."""
    out = work / "wheel"
    subprocess.run([sys.executable, "-m", "pip", "wheel", "-q", "--no-deps",
                    "-w", str(out), str(_ROOT)], cwd=work, check=True)
    return next(out.glob("trcc_linux-*.whl"))


def report(outcome: Outcome) -> None:
    """One route's result, as it lands."""
    mark = "WORKS " if outcome.works else "BROKEN"
    print(f"\n[{mark}] {outcome.route.name}  ({outcome.route.image})")
    if outcome.route.note:
        print(f"         note: {outcome.route.note}")
    if not outcome.installed:
        print(f"         failed at: {outcome.last_step or '(before any step)'}")
    for error in outcome.errors:
        print(f"         {error}")
    for key, value in (outcome.probe or {}).items():
        print(f"         {key:13} {value}")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--route", help="run only routes whose name contains this")
    parser.add_argument("--list", action="store_true", help="list routes, run nothing")
    parser.add_argument("--pypi", action="store_true",
                        help="install the published trcc-linux, not this tree")
    args = parser.parse_args()
    guide = sections(GUIDE.read_text(encoding="utf-8"))
    chosen = [r for r in ROUTES if not args.route or args.route in r.name]
    if args.list or not chosen:
        for route in ROUTES:
            print(f"{route.name:58} {route.image}")
        for title, why in NOT_RUN.items():
            print(f"{_slug(title) + ' (not run)':58} {why}")
        return 0 if args.list else 1
    with tempfile.TemporaryDirectory(prefix="trcc-install-routes-") as tmp:
        work = Path(tmp)
        wheel = None if args.pypi else build_wheel(work)
        print(f"{len(chosen)} route(s), installing "
              f"{'trcc-linux from PyPI' if wheel is None else wheel.name}")
        outcomes = []
        for route in chosen:
            outcomes.append(outcome := run_route(route, guide, work, wheel))
            report(outcome)
    broken = [o.route.name for o in outcomes if not o.works]
    print(f"\n{len(outcomes) - len(broken)} of {len(outcomes)} route(s) work."
          + (f"  Broken: {', '.join(broken)}" if broken else ""))
    for title, why in NOT_RUN.items():
        print(f"  not run: {title} -- {why}")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
