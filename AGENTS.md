# Agent instructions

*Regarding AI, adopt or get left behind...*

Working conventions for this repo, learned from the maintainer (Dennis K.
Paulsden) over prior sessions. This is about *how* to work here, not *what
the code does* — read the source and `docs/` for that.

## Resolve the issue; a note about it is not a resolution

**The default response to a defect is to fix its cause.** Not to describe
it, not to route around it, not to pin it as a known gap. If you find
yourself reaching for prose where a fix belongs, that is the signal to stop
and go fix it.

None of the following count as resolving anything, and none of them should
be the end state of a task:

- a paragraph in `docs/validation.md`, `CHANGELOG.md` or a docstring saying
  the thing is broken;
- a comment explaining the symptom, however well written;
- a workaround in the caller, a retry loop, a widened timeout or tolerance,
  a `sleep`, a second attempt "in case the first misses";
- an `except` that turns a failure into a pass;
- a skipped, loosened or deleted test, or an assertion weakened to match
  what the code currently does;
- a "known gap" set pinned by a test so the gap stays legible — that device
  is for *scheduling* a fix, never for retiring the question.

**Phrases to treat as alarms in your own output.** "Left open and
characterized", "reported rather than changed", "recorded here rather than
fixed", "awaits a future round", "documented from the SDK", "out of scope
for this change", "pre-existing, so not mine". Each of these has been
written in this repo about something that was then fixed in an hour. When
one appears, either fix the thing or ask — do not file it and move on.

**Diagnose to the cause, not to the symptom.** A measurement that says
*what* fails is the start of the work, not the end: keep going until you can
say *why*, then fix that. Two routes that differ in one variable is usually
the cheapest way to get there — the same action driven two ways, the same
call with one guard neutralized. If a result is nondeterministic, that is a
race to find, not a flake to retry around.

**The only acceptable reasons to leave something unfixed**, and both of
them end in asking rather than writing:

1. **The fix is the maintainer's call, not yours** — it changes a public
   contract, an API shape, or behavior another repo in the family depends
   on (a `torture_contract` set six drivers key off, a `Capability` a
   backend advertises). Say what is wrong, say what the fix is, and ask.
2. **You are genuinely blocked** — the platform is unreachable this
   session, a permission you cannot grant is needed, the cause lives in a
   dependency or compositor you do not control. Say which, and say what you
   established before you ran out of road.

"It is only a latency", "it only happens on one compositor", and "the SDK
says it should work" are not on that list.

**Documentation's job is to record a resolved thing.** Write the
measurement that proves the fix — that is what `docs/validation.md` is for,
and why its entries name numbers and non-vacuous controls. A docs change
whose subject is an *unfixed* defect needs the maintainer to have agreed to
leave it unfixed first.

## Git workflow

- **AI will never commit.** Never run `git commit` (or `git add` in
  service of one), no exceptions. The user commits their own work, always.
  Make changes, verify them, and leave them in the working tree.
- **Never work on `main`.** Every change goes on a feature branch named
  `P<priority>-<short-kebab-description>` (e.g. `P2-window-title-collision-
  topmost-match`). If no priority number was given, ask for one before
  starting.
- **Any mention of "commit" from the user — "commit this," "one line
  commit for each," anything — means produce the message text for them to
  use, never run the command.** One line, Conventional Commits style
  (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, …), no body.
- **A multi-repo or multi-file plan approved once is not standing
  approval for the rest of it.** Do one repo (or one file, for something
  like a README pass), stop, report what changed, and ask before doing the
  next. This applies doubly to editing `README.md` specifically — ask
  first even within one approved plan.
- **Local environment specifics stay out of checked-in docs and code.** One
  contributor's machine setup — which VM software, which host OS, personal
  file paths, usernames, hardware — belongs in that person's own private
  notes, never in this repo's docs, `AGENTS.md`, code comments, or commit
  messages. Describe requirements and behavior in portable terms ("a live
  macOS session," not a specific VM stack at a specific local path); a
  future contributor won't have the same setup.

## Verifying a change

`./scripts/pre-commit-test.sh` is the authoritative gate — the tests under
coverage (holding the floor in `[tool.coverage.report]`), ruff lint, ruff
format check, mypy, and shellcheck + actionlint over the scripts and
workflows, over `src tests examples scripts`. It mirrors
`.github/workflows/ci.yml`, so a green run here is what CI means.
A bare `ruff format --check .` also flags pre-existing formatting in
`docs/*.md` that the real gate does not check and does not care about —
don't chase that.

Fix lint/format/type issues right the first time rather than looping
edit-check-edit-check; run the full gate once near the end of a change, not
after every edit.

## Cross-platform compatibility is the product, not a side effect

The portable surface — `role=`, `Capability`, the key spellings, the window
kinds — is what this package sells. A behavior that differs between
backends has the same standing as a crash: close it, or measure it into an
honest, documented absence. What it must never be is silent divergence that
a script discovers on the platform its author does not have.

- **at-spi's vocabulary is canonical.** Every backend maps its native names
  into it — `_AX_ROLES`, `_UIA_ROLES`, and the context tables for the roles
  a flat name cannot carry (a dialog's subrole, a password field's
  property, a tab's container). A platform name with no counterpart keeps
  its own honest spelling rather than borrowing a wrong one.
- **Both directions must hold.** A search for X must not return Y — a
  `window` search returns no dialogs, a `check box` search no switches —
  and whatever `Element.role` reads back must be searchable by exactly
  that spelling; the macOS camel bridge exists because a read-back-only
  name is a trap a recording falls into on replay.
- **Measure before mapping.** A new mapping rests on a live reading of
  what the platform actually publishes — the 2026-11-25 role audit in
  `docs/validation.md` is the template, including measuring the signal
  that *lies* (`GetCurrentPattern` on a caption) before trusting one.
- **A forced divergence is documented where a caller looks**: the role
  constant's own docstring in `roles.py`, the backend table's comment
  beside the entry, and a flagged CHANGELOG entry when a read-back
  changes.

**Playback is the half that gets found by a user.** Roles are the part of
this everyone remembers to check; every cross-platform defect the 2026-12-07
review found was somewhere else. A script is written on one desktop and run
on another, so *any* name, unit or timing that differs between backends is a
bug the author cannot see:

- **Every name a caller may pass has to resolve on every backend that
  claims the capability** — key spellings as much as roles. Measured: a
  chord over a shifted character named `plus`, which `x11` and `eiinput`
  resolve while `uinput`, `win32` and `macquartz` refuse outright; keypad
  keys named `KP7`/`NUMLOCK` only `uinput` accepted. A name one backend
  takes and another rejects is the same defect as a role that maps one way,
  and a `ValueError` partway through a replay is how it is discovered.
- **Doing nothing silently is the worst available outcome.** `uinput`
  resolved key codes its own device declaration never included, so
  `press_key("F13")`, `"Break"`, `"Cancel"` and `"Help"` reached the kernel
  as codes it ignores — nothing typed, nothing raised, no way for a script
  to know. Refuse by name instead; a loud refusal is a feature, and
  `Session.keymap_safe` exists for exactly this question.
- **One field, one unit; one call, one moment.** `Screen.width` answered
  physical pixels on COSMIC, Hyprland and kscreen while sway, niri and the
  Shell extension answered logical ones, so right-aligning a window was off
  by the scale factor on half the fleet. `window_events` opened its
  subscription at call time on three backends and at first read on three
  others, under one public pass-through documented without naming a
  platform — and these subscriptions are real resources (a socket, a D-Bus
  watch, system-wide hooks), so *when* they open is part of the contract.
- **The fix for a divergence is a test that compares the backends to each
  other**, not a correction in the one backend that was noticed. Four such
  conformance tests arrived in 0.30.0 and two more in 0.35.0 — every
  `window_events` is a generator function; every key name the recorder can
  emit resolves against the X11, Windows and evdev tables. Each would have
  caught its own finding with no desktop at all, which is the point: a
  single-backend fix only moves the next drift to a user's machine.

## Backend conventions

**A capture failure is one of three kinds, and the exception type is how
`CompositeBackend._grab` tells them apart — get it wrong and one bad call
disables a backend for the session.** When a member's `capture()` cannot
return the rectangle asked for, which of three things happened decides the
type to raise:

- **The mechanism is broken** (a tool that hangs, a missing permission) →
  a `PyGUITestError` (`CapabilityUnsupported` and friends). `_grab` *caches*
  it and skips that member for the rest of the session, which is the whole
  point of the fallback: a dead tool must not be retried on every capture.
- **The region is malformed** — off every screen, so no member could serve
  it → a plain `ValueError`. `_grab` lets it propagate uncached, since it
  would fail identically on every member.
- **The region is valid but this member can't serve it** — on-screen but
  spanning two outputs on a per-output backend, where a whole-desktop
  member (`portalcapture`) can → the typed `CaptureRegionUnsupported`.
  `_grab` tries the next member *without* caching, because the member is
  fine for every region it can serve.

Conflating the first with either of the others is the trap: it bit
`cosmic.py`, where an out-of-bounds region raised a `PyGUITestError` and
blacklisted COSMIC capture for the whole session after one bad call, while
`x11.py` — a plain `ValueError` — was fine. `check_region`/`fit_region` in
`backends/base.py` are the shared region validators and already raise
`ValueError` for the malformed case; route region handling through them, and
reach for `CaptureRegionUnsupported` only for a region a sibling member could
still serve.

## Docs and changelog

`CHANGELOG.md`'s `[Unreleased]` section gets an entry for any user-facing
fix or feature, in the same voice as the existing entries (a bold one-line
summary, then the story: what broke, how it was found, what changed).
`docs/api.md` is generated — run `python3 scripts/gen-api-docs.py` after
touching a public docstring; `test_api_docs.py` enforces it stays in sync.

**Cutting a version.** Bumping `__version__` in `src/pyguitest/__init__.py`
and retitling `## [Unreleased]` to `## [x.y.z] — <date>` is itself ordinary
fix/feature work here, not a separate release ceremony gated behind
something more formal — match the semver precedent in `CHANGELOG.md`'s
history (new public API is a minor bump). Do this whenever a change adds
enough shape to `[Unreleased]` to warrant it, particularly when
`pyguitest-recorder`'s version floor needs a real released version to point
at (see "This repo's place in the family"). If the change touches
platform-specific code, do this only after the live check below, not before.

## Testing against a real desktop

If a task involves actually running pyguitest against a live GUI (not just
unit tests with mocks/fakes), don't launch or raise real windows on the
user's own desktop without asking first — this includes recording/replaying
`pyguitest-recorder` scripts, which move the real mouse and click.

**Windows.** If testing against a live Windows box, note that a plain SSH
shell typically lands in Session 0 (services), which cannot see, let alone
drive, the interactive desktop — see `docs/validation.md`'s own account of
this. Reaching the real console session generally requires a one-shot
scheduled task run with the `/it` flag (`schtasks /create ... /it /tr "..."`,
then `schtasks /run`), polling the script's own log file rather than waiting
on the SSH command itself, which returns long before the task does.

**`SetWinEventHook`'s `WINEVENT_SKIPOWNPROCESS` flag matters for live
checks.** A window created in the same Python process that installs the hook
(e.g. via `pyguitest.connect()` in a probe script) never fires hook events
for itself — that flag in `win32.py` is deliberate. A live check of
`window_events()`/`wait_for_window()` needs the windows under test owned by a
*separate* process (spawn one with `subprocess.Popen`, coordinate with a file
or a small IPC mechanism); testing hook-driven behavior same-process silently
tests nothing, and looks like a hang or a false failure rather than a clear
error about why.

**A platform-specific change needs a live check on that platform before it
ships, not just this repo's mocked test suite.** If a change touches
`win32.py`, the X11/atspi/portal/eiinput backends, or `macos.py`/
`macquartz.py` — anything that isn't shared, platform-agnostic logic — run
it against a real desktop on each platform it touches before cutting a
version that includes it (see "Cutting a version" above). CI's fakes verify
logic; they can't catch a wrong native constant or an OS quirk that only a
real desktop exposes — the 0.14.0 fix for `kAXActionNamesAttribute` (a
PyObjC constant that doesn't exist; see `CHANGELOG.md`) was only found
because a live macOS run raised where the fake had been happy to answer.
Windows logistics are above. For macOS, use whatever live access you have —
a physical Mac, a cloud device, an emulated or virtualized VM — the
specifics are yours to work out and belong in your own local notes, not in
this repo's checked-in docs; `docs/validation.md` records what one such live
run measured, not a required setup. If a needed platform isn't reachable
from here (no live Windows box, no macOS access this session), say so and
ask rather than shipping the change unverified on that platform.

## This repo's place in the family

`pyguitest-recorder` (a sibling checkout) generates scripts against this
package's public API and pins a version floor to it in its own
`pyproject.toml`. Adding or changing public API here — a new `Element`
property or method, a new `Session` call, anything `docs/api.md` lists —
means checking whether the recorder's generator, resolver, or model reads it,
and if so bumping its floor and adding its own changelog entry once this
package's version reflects the change. Don't consider that side's work done
without checking; see this file's own git-workflow note on scope.

`pyguitest-torture-test` (another sibling) is the third: a fixture
application plus the drivers that exercise this package against it on every
target desktop. Both consumers are bound by a rule whose other half lands
here — **neither may work around a gap in this API, so a helper found in
either one is a missing call here.** When a driver or a generated script is
composing these primitives into something general enough to name — did focus
land, did this value change, is this window really up — that is the signal,
and the fix is in this package.

Take it seriously even when the consumer's version looks harmless, because
the failure mode is quiet: **a hand-rolled stand-in is usually subtly weaker
than the call it replaces.** A missing API fails loudly; an approximation
returns a plausible wrong answer indefinitely. Measured 2026-12-18: a driver
asked "did focus land" by comparing `focused()`'s answer to a name, which is
not what `assert_focused` does — `focused()` returns **one** element out of
everything claiming the focused state, while `assert_focused` filters first
and reads the state of what matches. On a Qt session leaving stale focused
states on hidden combo items and page tabs, twelve nodes claimed focus at
once, so the comparison was False for controls that genuinely had focus. The
hole it had grown around was a real asymmetry in this API: every state
assertion had an `expect_*` twin except focus. `expect_focused` closed it.

So treat a gap in a *pair* or a family as load-bearing, not cosmetic: an
`assert_*` without its polling twin, an `expect_*` without its read-once
one, a property one backend publishes and another silently omits. Those are
precisely the holes consumers paper over.
`tests/test_api_docs.py` pins the `assert_*`/`expect_*` families so a new
member cannot be added without classifying it as paired or deliberately
unpaired — the point is that the twin question gets *asked*, since this one
went unasked for the whole life of `assert_focused`.

**The same rule binds this package downward.** `python-libei` is this
package's libei/eiinput dependency, and a gap there is a gap to fix there —
not to route around with the portal or the C library handled directly here.
If something this package needs is missing from that API, add it on that
side and raise the floor; the portal grant field read in
`backends/portal.py` is the shape to copy — the field was added to
`python-libei`, this side reads it, and only the version floor is a local
concern. Two legitimate exceptions, both of which look like the thing they
are not:

- **A version floor with a fallback.** Reading a newly added field through
  `getattr` so an older `python-libei` degrades to "said nothing" is a
  compatibility measure, not a workaround — the capability is still fixed
  upstream, and the fallback has a stated floor and an end.
- **A deliberate, documented bypass.** This package negotiates the portal
  itself rather than through `liboeffis`, and that is a recorded design
  decision with reasons, not an unfilled gap. A bypass is only ever this if
  it is written down as one *before* it is relied on.
