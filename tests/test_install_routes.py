"""dev/tools/install_routes.py -- every install route in the guide is audited.

The tool runs the guide's own commands in containers, online, before a release.
These are the offline half: every section of ``doc/GUIDE_INSTALL.md`` that
installs TRCC has a container or a stated reason, and the guide's commands are
read the way the tool runs them.  Written 2026-12-02, after a doc change
measured on five distros broke a sixth (Alpine) that nobody ran.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev" / "tools"))

import install_routes as routes


def _guide() -> list[routes.Section]:
    return routes.sections(routes.GUIDE.read_text(encoding="utf-8"))


def test_every_section_that_installs_trcc_is_run_or_says_why() -> None:
    """A new section with a pip/pipx install cannot go unaudited.
    MUTATION CHECK: drop "Alpine Linux" from ROUTES and this names it."""
    installing = {s.title for s in _guide() if s.installs_trcc}
    covered = {r.section for r in routes.ROUTES} | set(routes.NOT_RUN)
    assert sorted(installing - covered) == []


def test_no_route_names_a_section_the_guide_no_longer_has() -> None:
    """A renamed heading must not leave its route silently running nothing."""
    installing = {s.title for s in _guide() if s.installs_trcc}
    stale = ({r.section for r in routes.ROUTES} | set(routes.NOT_RUN)) - installing
    assert sorted(stale) == []


def test_route_names_are_unique() -> None:
    names = [r.name for r in routes.ROUTES]
    assert len(names) == len(set(names))


_SAMPLE = """\
## Somewhere

### Distro (pip)

```bash
# Step 1: dependencies
sudo apt install pipx python3-gi

# Step 2
pipx install trcc-linux
trcc system setup
```

> Alternative:
> ```bash
> pip install trcc-linux
> ```

```powershell
pip install trcc-linux
```

### Next

```bash
echo next
```
"""


def test_a_section_runs_its_commands_up_to_the_install_and_no_further() -> None:
    """sudo dropped, comments dropped, the wheel swapped in, setup not run."""
    section = next(s for s in routes.sections(_SAMPLE) if s.title == "Distro (pip)")
    assert routes.script_for(section, "/w/trcc_linux-9.12.4-py3-none-any.whl") == (
        "export PATH=/root/.local/bin:$PATH\n"
        "apt install pipx python3-gi\n"
        "pipx install /w/trcc_linux-9.12.4-py3-none-any.whl\n")


def test_quoted_and_non_shell_blocks_never_run() -> None:
    """A ``>`` alternative and a powershell block are not the route -- and the
    powershell block must not turn the next section's bash inside-out."""
    found = {s.title: s.lines for s in routes.sections(_SAMPLE)}
    assert [line for line in found["Distro (pip)"] if "pip install" in line] == []
    assert found["Next"] == ("echo next",)


@pytest.mark.parametrize(("line", "installs"), [
    ("pipx install trcc-linux", True),
    ("sudo pip install --break-system-packages trcc-linux", True),
    ("pip install pipx", False),
    ("pipx upgrade trcc-linux", False),
    ("curl -LO .../trcc-linux-latest.legacy_all.deb", False),
])
def test_only_a_line_installing_trcc_itself_ends_the_route(line: str, installs: bool) -> None:
    assert routes.Section("x", (line,)).installs_trcc is installs


def test_a_section_without_an_install_line_is_an_error() -> None:
    with pytest.raises(ValueError, match="no line installing trcc-linux"):
        routes.script_for(routes.Section("Empty", ("apt install pipx",)), None)


def test_the_container_report_is_read_back() -> None:
    route = routes.ROUTES[0]
    outcome = routes._read(route, "\n".join([
        "ROUTE_RC=1",
        "LAST_STEP + pipx install /w/x.whl",
        "ERROR ERROR: Cannot install trcc-linux because of conflicting dependencies",
        'PROBE {"PySide6": "FAIL ModuleNotFoundError: No module named \'PySide6\'"}',
    ]))
    assert (outcome.installed, outcome.last_step, outcome.works) == (
        False, "pipx install /w/x.whl", False)
    assert outcome.errors == (
        "ERROR: Cannot install trcc-linux because of conflicting dependencies",)
