# Releasing TRCC Linux

The one release checklist. A bare `patch`, `minor` or `major` from the
maintainer means: run this list, every step, in order. It lives in one place
only, because a second copy drifts from the first.

## Development (the default)

- Small logical commits to `main`; `ruff check .` and `pyright` before each.
- No push and no version bump without the maintainer's word.
- Before any push: `dev/ci_local.sh 3.12` — it mirrors `ci.yml`, including
  the dev-harness job the plain suite does not run.

## Release

1. `ruff check .` + `pyright` — 0 errors.
2. `PYTHONPATH=src pytest tests/ -n 8 -x -q` — all pass.
3. `PYTHONPATH=src python3.12 dev/tools/check_program_deps.py` — every
   install hint still delivers the binary the app probes for. It is online, so
   it cannot be a test or run in CI; a release is when distro drift matters.
   Run `--gate` first if a result looks surprising: it re-proves each channel
   against known answers. A standing GAP (the EL/EPEL caveat) does not block;
   a **STALE** row does — it means a command we print no longer works.
4. `python3.12 dev/tools/install_routes.py` — runs every install route
   `doc/GUIDE_INSTALL.md` gives, verbatim, in a capped container against a
   wheel of the tree, then asks the installed TRCC where PySide6, `hid` and
   dbus/gi came from. About 4 minutes a route, one at a time — about an hour,
   so say so before starting. `tests/test_install_routes.py` gates offline that
   every install section has a route or a stated reason. A **BROKEN** row
   blocks.
5. Commit and push the existing changes to `main`.
6. Bump the version — exactly two literals: `src/trcc/__version__.py` and
   `pyproject.toml`. Never add one to `flake.nix`: it reads the version from
   `pyproject.toml` (`builtins.fromTOML`, PR #209).
7. Regenerate the man pages: `PYTHONPATH=src python3.12 dev/gen_manpages.py`.
   All seven carry the version in their `.TH` line, and
   `tests/test_manpages.py::test_committed_manpages_are_current` fails until
   they are rebuilt. `doc/REFERENCE_CLI.md` carries no version and must come
   back byte-identical; if it moves on a version-only bump, its output is not
   deterministic, which is a bug.
8. Update `doc/CHANGELOG.md` — it is the version history.
9. Sweep the hand-written docs — README, `doc/GUIDE_*.md`, `LEXICON.md`,
   `METHOD*.md`, `CONTRIBUTING.md`, `doc/SEND_FOUNDATION.md`. For each line of
   the new CHANGELOG entry, read what they say about that area and fix what the
   release made untrue; grep them for every class, method or file the release
   renamed or removed. The generated `doc/REFERENCE_*.md` and man pages keep
   themselves current; these do not. Done in the release's own docs commit.
10. Update the inline package specs in `release.yml`. Download URLs use
    fixed-name aliases, so no version appears in guide or README URLs.
11. Lint and test again.
12. Commit and push the version bump to `main`.
13. `git tag v{version} && git push origin v{version}` — this triggers CI and
    PyPI.
14. **Do not run `gh release create`.** The tag push is the whole trigger:
    `release.yml`'s `ncipollo/release-action` step creates the release and
    attaches the wheel and sdist. It carries `skipIfReleaseExists: true`, so a
    release made by hand first makes that step a no-op and the wheel and sdist
    are never attached, while `windows.yml` and `macos.yml` still succeed. A
    release missing only its Python artifacts is the signature.
15. Verify the release landed: `gh run list` all green; the release exists and
    carries `trcc_linux-{version}-py3-none-any.whl` and the `.tar.gz` beside the
    deb/rpm/pkg/exe/dmg (`gh release view v{version} --json assets`); PyPI
    serves the new version; `/releases/latest` is the `v*` tag (a module
    release can take Latest). All before telling any reporter to upgrade.
16. Sign the checksums, after every workflow of the release is green:
    `PYTHONPATH=src python3.12 dev/tools/sign_release.py v{version}`. It
    downloads every asset, checks the hashes `release.yml` published, writes
    the complete `SHA256SUMS.txt` (the Windows and macOS installers arrive
    after `release.yml` writes its own), signs it with the Ed25519 key in
    `~/.config/trcc-signing/` and uploads the list and `SHA256SUMS.txt.sig`.
    It runs on the maintainer's machine, never in CI: the private key must not
    reach GitHub. Public keys: `packaging/keys/` (main and spare).
17. Check the module index, signed with the same offline keys. It expires by
    design after 90 days, and past that date no TRCC installs or updates a
    module. `PYTHONPATH=src python3.12 dev/tools/build_module_site.py
    site/modules -o /tmp/site` prints `valid until`; with under 30 days left,
    `PYTHONPATH=src python3.12 dev/tools/sign_module_index.py renew
    site/modules/index.json --root site/modules/root.json`, then commit and
    push — `pages.yml` verifies and publishes it.
18. Comment on the relevant GitHub issues. The order is fix → verify → bump →
    reply; never announce an unconfirmed change as "the fix". Upgrade commands
    are copy-paste ready and match how that reporter installed (below).

## Upgrade commands for replies

Use the fixed-name `latest` aliases, after checking `/releases/latest` is a
`v*` tag. `wget -O /tmp/<asset>`, never `-c`: continuing onto a stale file of
the same name corrupts it or keeps the old one (#181). This matches the app's
own line (`Platform.upgrade_hint`, `download_and_install` in
`adapters/system/_base.py`).

- Arch: `wget -O /tmp/trcc-linux-latest-any.pkg.tar.zst <url> && sudo pacman -U /tmp/trcc-linux-latest-any.pkg.tar.zst`
- Fedora: `sudo dnf install https://github.com/Lexonight1/thermalright-trcc-linux/releases/latest/download/trcc-linux-latest.fc$(rpm -E %fedora).noarch.rpm`
- Ubuntu/Debian (legacy): `wget -O /tmp/trcc-linux-latest.legacy_all.deb <url> && sudo apt install /tmp/trcc-linux-latest.legacy_all.deb`
- Ubuntu/Debian (standard): `wget -O /tmp/trcc-linux-latest_all.deb <url> && sudo apt install /tmp/trcc-linux-latest_all.deb`
- pipx: `pipx upgrade trcc-linux`
- The AUR's `thermalright-trcc(-git)` is not ours: refer its problems to its
  maintainer.
