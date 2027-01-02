# Contributing to pyguitest

Everything here is about working *on* pyguitest. For using it, see
[README.md](README.md); for how the pieces fit together, see
[docs/developers/structure.md](docs/developers/structure.md) and the four ADRs
beside it.

Requires Python 3.10 or newer — 3.9 reached end-of-life in October 2025.

## Ways to contribute

Testers, users and developers are all welcome, and on a package like this the
first two shade into the third: running it against a desktop nobody here has
tried is itself a contribution, and so is writing down what it did.

- **Reporting a bug** — a `pyguitest debug` dump is worth more than a
  description of one; see [Filing a bug](#filing-a-bug).
- **Improving documentation** — `docs/`, this file, and the docstrings
  [docs/api.md](docs/api.md) is generated from. `tests/test_docs.py` keeps a
  new extra or a newly discovered tool from reaching main undocumented, so a
  docs change is a tested change.
- **Adding tests** — the suite needs nothing installed and no display, which
  makes a test that pins a behavior the cheapest contribution here.
- **Fixing a bug** — a fix with a regression test beside it is the easiest
  thing to review.
- **Adding or improving a backend** — a platform, a compositor, or an
  accessibility path; see
  [what adding a backend involves](docs/developers/structure.md#adding-a-backend).
- **Reviewing a pull request** — a second pair of eyes from someone who runs
  the desktop in question is worth a great deal, because CI cannot drive a
  real one.

## Before you start

- **Search the issues first, closed ones included.** Much of what reads as a
  bug is a property of the desktop rather than the code, and
  [docs/troubleshooting.md](docs/troubleshooting.md) is symptom-first for
  exactly that reason.
- **Open an issue before a substantial change.** A new public method, a new
  capability, a new backend, or a new dependency is a design decision rather
  than an implementation detail — and [docs/developers/](docs/developers/) is
  where those decisions, and the ADRs behind them, are argued.
- **Separate the desktop from the package.** `pyguitest doctor` and the
  capability report a bare `pyguitest` prints tell "this package cannot"
  apart from "this session will not", and the two have different fixes.

## Platform and domain contributions

What a session can do is discovered at runtime rather than assumed, so the
most useful report is often one from a desktop this project has not been run
on: [docs/validation.md](docs/validation.md) records what has, and its
[Not run live](docs/validation.md#not-run-live) section is the list of what
has not.

- **Linux / X11** — the whole API, tier-6 windows included.
- **Linux / Wayland** — GNOME, KDE and the wlroots compositors differ enough
  to be separate targets.
- **The BSDs** — the suite runs on FreeBSD and GhostBSD; the live record is
  the thin part.
- **Windows** — two desktops so far, one Windows 10 and one Windows 11: the
  UIA element tree, `win32` input, and `PrintWindow` capture.
- **macOS** — one machine so far: the Accessibility tree, `macquartz`, and
  `screencapture`.

Requirements differ by backend, and not every one is an extra plus a grant:
`win32` is `ctypes` and needs nothing past the core install, and Windows
raises no consent dialog at all — consent appears on the portal-gated paths,
once per session. The acceptance rule does not vary: a change to one needs a
live run on that platform before it ships —
[ADR 003](docs/developers/adr-003-windows.md) and
[ADR 004](docs/developers/adr-004-macos.md) record those designs.

## Roadmap

Four areas where help is most wanted. They are not in difficulty order.

| Area | What it is |
|------|------------|
| Visual fallback | Finding and asserting on a control when an application publishes little or nothing to its accessibility layer — the case a toolkit's own API cannot reach |
| Test-runner integration | Running a pyguitest test under a test runner, with the session as a fixture and the artifacts kept on failure |
| Failure diagnostics | The bundle a GUI failure needs — screenshot, accessibility tree, window list and action log — captured while the failure is still propagating |
| Platform parity | Closing the [Not run live](docs/validation.md#not-run-live) gaps, macOS and Windows first among them |

`good first issue` marks the small, self-contained ones and `help wanted`
marks the ones nobody has claimed. If one of these is why you are here, say
so in the issue; a contribution aimed at the roadmap is the easiest to land.

## Filing a bug

Run `pyguitest debug` (or, from a checkout, `PYTHONPATH=src python3 -m
pyguitest debug`) and paste its output into the issue. It reports the package and Python versions,
every environment probe, each detected tool's own `--version`, and whether
the process is running inside a Flatpak, toolbox, or other container --
which changes what every other line in that output actually describes.
Add `--json` if you'd rather attach a file than paste text.

## Setting up

```sh
pip install -e '.[dev]'      # editable, plus pytest, ruff, mypy and coverage
pip install pre-commit        # not part of the extra
pre-commit install
```

`-e` links to the source tree instead of installing a copy, which is what you
want here and *not* what a user of the package wants.

`dev` is the tools; which *backend* extras you add depends on the session you
can drive a test against:

```sh
pip install -e '.[dev,atspi,x11,uinput]'   # a Linux desktop
pip install -e '.[dev,windows]'            # a Windows desktop
pip install -e '.[dev,macos]'              # a macOS desktop
```

The Linux set still needs the distribution packages pip cannot supply, which
install.md [tabulates](docs/install.md#distribution-packages-pip-cannot-supply-these)
per distribution; `pyguitest doctor` fills in the names for yours.

## Running the tests

```sh
PYTHONPATH=src python3 -m unittest discover -s tests   # unit tests, no deps
```

Really no deps: the suite passes on a machine with nothing installed and no
capture or input tool on `PATH`. That is not a convenience, it is the claim
under test — every display-server mechanism is probed at runtime and stands
in as a fake here, so a stray unconditional `import` in a module that must
stay importable without the optional extras shows up as a failure. It is the
same suite [`./scripts/pre-commit-test.sh`](#lint-format-types) runs, through
pytest, which collects these unittest classes; the form above needs nothing
installed at all.

## The D-Bus tests

More live in `tests/test_portal_dbusmock.py` and count separately -- see
[Avoiding repeat consent dialogs](docs/input.md#avoiding-repeat-consent-dialogs)
for what they verify. `pip install '.[dev]'` alone is *not* enough for them:
`dbus-python` needs compiling and `dbus-daemon` is a binary, so both come
from the distribution. On Fedora:

```sh
sudo dnf install python3-dbusmock python3-dbus dbus-daemon
PYTHONPATH=src python3 -m unittest discover -s tests \
    -p test_portal_dbusmock.py -v
```

Use `discover -p`, not `unittest tests.test_portal_dbusmock`: there is no
`tests/__init__.py`, and while Python 3.13 resolves that dotted name as a
namespace package, 3.14 does not -- it fails with `ModuleNotFoundError`,
which reads like a missing file rather than a bad invocation.

**Check they actually ran.** These skip themselves rather than failing when
a prerequisite is missing, and a skipped run still prints `OK` -- so an
incomplete install looks exactly like a passing one. `-v` shows `... ok`
per test, and the skip reason names whichever piece is missing. To assert
it in a script:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests \
    -p test_portal_dbusmock.py -v 2>&1 | grep -cE '\.\.\. ok$'
# 0 means it skipped (or failed to load), not passed
```

A permanently skipped test once hid a constructor signature that no longer
existed, so it is worth checking.

## The headless GNOME session

Window control, window capture and window events need a live compositor, so
none of them can be covered by the unit tests above. `headless-session.sh`
runs a command inside a private `gnome-shell --headless` on its own session
bus — nothing appears on screen, and a shell already running is untouched:

```sh
./scripts/headless-session.sh ./scripts/validate-gnome-extension.sh
```

That is green end to end with nobody watching, and it is the closest thing
this project has to a compositor-tier regression test. Anything else works
too:

```sh
./scripts/headless-session.sh pyguitest doctor
./scripts/headless-session.sh python3 examples/01_what_can_i_do.py
```

Needs `gnome-shell` (40 or newer, for `--headless`), `dbus-run-session` and
`gdbus`. The window-control checks also want the
`pyguitest-window-control` extension installed and enabled for your user —
the same install as on a real session, since the headless shell reads the
same `~/.local/share/gnome-shell/extensions`.

What it does not cover: input actually reaching a client, and anything
needing the portal's consent dialog, which has nobody to click it.

## Developing on Windows

The suite runs there. CI's `windows` job collects and runs it on
`windows-latest` on every push, with a floor on both the number of tests run
and the number skipped — the X11, AT-SPI, D-Bus and portal tests have to skip
*loudly*, since zero skips means their guards never fired rather than that
everything works there. What the job cannot do is drive a real desktop, so the
two Windows backends are covered by the fake-driven unit tests plus the live
runs recorded in [docs/validation.md](docs/validation.md); what was decided
about them, and why, is
[ADR 003](docs/developers/adr-003-windows.md). `python -c "import
pyguitest.backends.win32 as w; print(w.available())"` is what says a given
*session* can use the platform — the module itself imports everywhere, by
design.

```sh
pip install -e '.[dev,windows]'
```

`scripts/headless-session.sh` and the `compositor` CI job have no Windows
equivalent — they are a private `gnome-shell --headless` on its own session
bus, and the extension validation that runs inside it — and
`scripts/pre-commit-test.sh` is bash. Git Bash runs it as written; from
PowerShell or `cmd`, it is the same four checks by hand:

```sh
python -m pytest -q
ruff check src tests examples scripts
ruff format --check src tests examples scripts docs
python -m mypy
```

Two things are worth knowing before driving a real desktop here, because both
fail silently rather than loudly: injected input into an elevated window from
an unelevated process, which UIPI drops with no error, and a process off the
interactive window station — a service, a scheduled task, an ssh session —
which can enumerate no window at all. install.md names both, and
[docs/troubleshooting.md](docs/troubleshooting.md#injected-input-vanishes-on-windows)
has the symptoms.

## Developing on macOS

The suite runs there as well. CI's `macos` job collects and runs it on
`macos-latest`, and a second step probes a real Darwin host — because the
suite alone passes on that runner for the same reason it passes on the other
two: every platform-specific test patches the platform it is about. What the
probe adds is the opposite of a patch, and it is the whole point of the job:
that the Darwin branch of `detect()` is the branch a real Mac takes, that
`_macapi`'s four `ctypes` preflights answer rather than raising out of a
mistyped binding, and that the other platforms' tests skip loudly. What the
job cannot do is drive a real desktop — Accessibility needs a GUI login
session rather than a runner, and a shared runner grants nothing. Live AX,
`CGEventPost` and capture runs happen on a developer's own Mac and are
recorded in [docs/validation.md](docs/validation.md); what was decided about
them, and why, is [ADR 004](docs/developers/adr-004-macos.md).

```sh
pip install -e '.[dev,macos]'
```

Two things about that install. A plain `connect()` on a Mac composes
`macquartz` (input) alongside `macos` (elements and windows), the capture
tool and the clipboard — `macquartz` preflights rather than asks, so it
reports input capabilities only where the PostEvent grant is already on. And
the grants do not travel: not in a repo, not in a container,
not in a tarball, and not reliably across a recreated virtualenv, since TCC
records consent against a binary. That is also why a missing grant usually
looks like a withheld capability rather than an exception — no Accessibility
is an empty element tree, no PostEvent is a session that can read the pointer
but not move it, and `pyguitest doctor` names the grant either way. Screen
Recording is the exception: `screencapture` answers a denial with exit 0 and a
black image, so `capture.py` refuses the call first, with a
`PermissionRequired` naming the interpreter you are running as.
`python -c "import pyguitest.backends.macos as m; print(m.available())"` is
what says a given *session* can use the platform — the module itself imports
everywhere, by design.

## Lint, format, types

All configured in `pyproject.toml`, and `scripts/pre-commit-test.sh` runs all
of it — the same checks CI runs, over the same paths:

```sh
./scripts/pre-commit-test.sh
```

That is the gate to clear before committing: the tests under
coverage, `ruff check`, `ruff format --check`, `mypy`, and `shellcheck` and
`actionlint` over the scripts and workflows, with a pass/fail summary and exit status 1
when anything failed. `--full` adds the three checks whose prerequisites a
laptop may not have — the ImageMagick comparison, the D-Bus suite against a
real session bus, and the build with its `twine check --strict` — reporting a
missing tool as SKIP rather than a pass, so it is safe to run anywhere.
`-k NAME` narrows to the checks matching a name, `-v` streams output, `-q`
prints the summary only, `-x` stops at the first failure, and `--help` lists
them. It checks the working tree, not the index: with unstaged changes, that
is not what `git commit` is about to record.

`pre-commit install` still runs lint and format on every commit, but only
over the *staged* files, and it rewrites them (`--fix`); the script above
checks the whole tree read-only and adds the two the hook has no entry for,
the test suite and `mypy`. It needs the dev extra from
[Setting up](#setting-up) in the interpreter it points at, which is `python3`
unless `PYTHON=...` says otherwise; `RUFF=...` does the same for ruff. The
package ships `py.typed` (PEP 561), so annotations are visible to your editor
and type checker.

## Continuous integration

[CI](.github/workflows/ci.yml) runs the suite on Python 3.10 through 3.14,
plus `ruff check`, `ruff format --check` and `mypy` on the 3.10 floor.
Almost nothing in this package can be exercised against the real thing
automatically — there is no compositor, no session bus, no X server, no
consent dialog anyone can click — so the tests drive stand-ins for
python-xlib, Gio and the portal, and running them everywhere is the cheapest
guard against those stand-ins drifting from what they imitate. Three jobs go further:

- The **portal** job installs `python3-dbusmock` and `dbus-daemon` and
  negotiates against a real private session bus. It fails if those tests
  *skip*, since a green job that proved nothing is worse than a red one.
- The **imagemagick** job installs ImageMagick and runs the image-search
  tests against the real `compare`, so the region arithmetic a mocked runner
  cannot confirm is checked. It fails if those tests skip, for the portal
  job's reason.
- The **compositor** job runs the GNOME Shell extension validation inside
  `headless-session.sh`: window control, capture and events against a real
  headless GNOME Shell. It runs on pushes to main, nightly and on demand, but
  not on pull requests, where its package install would cost minutes.

When reading a compositor result, note that **the runner's GNOME Shell (46)
is older than a current desktop's (51)**, and the extension's two capture
paths are split at exactly that version: `_captureLegacy` uses an API
Mutter 51 removed. CI and a current desktop therefore exercise different
code, and each can only check its own.

### Checking the next interpreter before it ships

The suite treats a `DeprecationWarning` as an error precisely so a future
removal is found here rather than on a user's machine, and the one ignore in
`pyproject.toml` explains itself. When an unreleased Python matters enough to
check — the asyncio event-loop-policy removal was the case that earned this
paragraph — building it is an afternoon's work and settles the question
outright:

```sh
curl -O https://www.python.org/ftp/python/3.16.0/Python-3.16.0a2.tar.xz
tar xf Python-3.16.0a2.tar.xz && cd Python-3.16.0a2
./configure --prefix="$PWD/../py316" --with-ensurepip=install && make -j"$(nproc)" && make install
```

Three things to know, each of which costs a cycle to rediscover. A workstation
without `openssl-devel` builds an interpreter with **no `ssl`**, so pip cannot
reach PyPI from it — download what you need with the system interpreter first
and install with `--no-index --find-links`. PyGObject declares a hard
`pycairo` dependency even with `-Dpycairo=disabled`, so install it
`--no-deps` where cairo's headers are absent. And `--no-build-isolation`
makes meson-python look for a `meson` **executable**, so put the venv's `bin`
on `PATH`.

Measured on 2026-12-13 against **3.16.0a2** with PyGObject 3.58.1 compiled for
it: the full suite passes, and the gi paths the atspi, portal and kwinevents
backends use are unaffected by the asyncio removal.

## Documentation is tested too

`tests/test_docs.py` checks the prose against the code: every extra declared
in `pyproject.toml` must be mentioned in the README or a page it links,
every externally discovered tool must be listed in `docs/install.md` with its
constraints (*X11 only*, *wlroots only*), the no-dependencies claim must match
the metadata, and every
script in `examples/` must appear in `examples/README.md`. Adding a tool or an
extra without documenting it fails the suite.

## Writing about other projects

The case for pyguitest is never made by making another tool look bad. That
covers the docs, docstrings, commit messages, issues, and anything written
elsewhere about the package.

It is not only manners. The people already using those tools are the most
likely readers of this one — they are already automating desktops — and the
comparison is usually wrong besides: most of what looks like another tool's
shortcoming is a property of the layer it works at. Typing through uinput and
through ydotool is keymap-dependent because scancodes carry no layout, a
constraint this package's own uinput backend shares and `uinput.py` says so.

Four habits cover nearly every case:

- **Compare layers and jobs, not products.** "Naming a button beats naming
  its coordinates" says what is needed, and names nobody.
- **Attribute a limitation to the platform.** Most of them are.
- **State the constraint, drop the adverb.** "Typed characters follow the
  active layout", rather than "types the wrong characters".
- **Name another tool to build a bridge** — the dogtail adapter, the
  X11::GUITest migration table, upstream libei — not to rank it.

Where another project is a genuine alternative, say which situations it
suits. A reader already served by it will work that out anyway; working it
out here costs nothing and buys credibility for everything around it.

*Legacy*, *deprecated* and *abandoned* are for software whose own maintainers
have used those words first. X11::GUITest is the Perl module this API was
audited against, and `pyguitest migrate` exists to carry its scripts across —
an ancestor, not a punchline.

## Where things live

The annotated file tree is in
[docs/developers/structure.md](docs/developers/structure.md#layout), along
with how a call flows through the layers, the backend registry and its opt-in
gating, and
[what adding a backend involves](docs/developers/structure.md#adding-a-backend).
Why the dependencies and transports are what they are:
[ADR 001](docs/developers/adr-001-dependencies.md),
[ADR 002](docs/developers/adr-002-transports.md).

## Releasing

Publishing to PyPI is automated and tag-driven. There are no GitHub Releases;
a plain annotated tag is the record, and [CHANGELOG.md](CHANGELOG.md) is the
release notes.

The version lives in exactly one place, `src/pyguitest/__init__.py`.
`pyproject.toml` reads it from there via `[tool.setuptools.dynamic]`, so the
wheel, `pyguitest --version` and `pyguitest.__version__` cannot drift apart.

pyguitest is on PyPI: https://pypi.org/project/pyguitest/

### One-time setup

This is already done for this repository — recorded here for reference, or
in case Trusted Publishing ever needs to be re-registered (e.g. after a repo
rename or transfer).

**On PyPI** — the project registered a Trusted Publisher rather than
uploading via API token:

1. pypi.org → *Your account* → *Publishing* → *Add a new pending publisher*
   (or, once the project exists, *Manage* → *Publishing* on the project
   itself)
2. PyPI Project Name `pyguitest`, Owner `ctrondlp`, Repository `pyguitest`,
   Workflow name `ci.yml`, Environment name `pypi`.

That is the whole credential story. Trusted Publishing (OIDC) mints a
short-lived token for exactly this repository, workflow file and environment,
so there is no API token in repository secrets to leak or rotate. The four
fields above must match the workflow exactly or the publish is rejected.

**On GitHub** — *Settings* → *Environments* → *New environment* → `pypi`.
Adding yourself as a required reviewer on it is worth doing: it makes each
publish a deliberate approval rather than a side effect of pushing a tag,
and a PyPI version number can never be reused or reverted.

### Cutting a release

```sh
# 1. Bump the single source of truth and record the change.
$EDITOR src/pyguitest/__init__.py   # __version__ = "0.2.0"
$EDITOR CHANGELOG.md                # move Unreleased -> 0.2.0, add the links
git commit -am "Release 0.2.0"
git push

# 2. Tag. The tag must match __version__ or the build job fails on purpose.
git tag -a v0.2.0 -m "pyguitest 0.2.0"
git push origin v0.2.0
```

The tag push runs the full suite, then `build`, then `publish`. `build` is
where the release-specific guards live: the tag is checked against the version
in the built artifact, `twine check --strict` catches a README that renders on
GitHub but not on PyPI, and the sdist is unpacked and its test suite run — the
sdist ships `tests/`, and `tests/test_docs.py` reads `docs/`, so `MANIFEST.in`
has to keep including them for a distro packager to be able to build and test
from it. `publish` uploads the exact artifact `build` checked, never a rebuild.

Nothing publishes on a branch push: `publish` is gated on `refs/tags/v*`.

## Generated documentation

`docs/api.md` is generated, not written. Its capability column comes from
`CompositeBackend._DISPATCH` and its provider column from each backend's
`capabilities` property, so it changes whenever a backend or a Session
method does:

```sh
python3 scripts/gen-api-docs.py
```

Edit the docstrings and regenerate; edits to `docs/api.md` itself are
overwritten. `tests/test_api_docs.py` fails when the committed file no
longer matches the source, so a stale reference cannot reach main.
