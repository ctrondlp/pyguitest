# pyguitest documentation

pyguitest is cross-platform GUI automation for Python, the successor to
X11::GUITest. For what it is and how to install it, start at the
[project README](../README.md).

## Start here

| File | What's in it |
|------|---------------|
| [getting-started.md](getting-started.md) | Five minutes from nothing to a script that drives a real application — plus which API to reach for, and what X11 / Wayland / XWayland each change |
| [choosing.md](choosing.md) | One table per fork, read from the task: find it now or wait for it, `expect_` or `assert_`, which wait, which click route, which way to type |
| [recipes.md](recipes.md) | Task-shaped answers: waiting properly, forms, windows, screenshots, clipboard, CI, and an X11::GUITest cheat sheet |
| [troubleshooting.md](troubleshooting.md) | Symptom first: nothing is found, nothing is typed, nothing is captured |

## Reference

| File | What's in it |
|------|---------------|
| [api.md](api.md) | Every public class, method and enum, with the capability each one requires. Generated from the source |
| [install.md](install.md) | What each backend needs, per distribution — the companion to `pyguitest doctor` |
| [input.md](input.md) | Injecting pointer and keyboard input: permissions, keymap safety, libei, the portal |
| [macos.md](macos.md) | The Mac, symptom first: which grant each failure names, how a grant behaves, and the locked-machine trap |
| [security.md](security.md) | Trust boundaries: what privilege each injection path needs, what it can reach, and what a recording holds |
| [validation.md](validation.md) | What has actually been run against a real desktop, and what has not |
| [glossary.md](glossary.md) | The vocabulary, defined once: element vs window, injection vs capture, backend, member, capability, session types, keymap-safe |
| [ai-assistants.md](ai-assistants.md) | Rules for a coding assistant generating pyguitest code |

Reach for `validation.md` before trusting a claim about what works on your
desktop specifically — it is the record of what was run, where, and what
broke.

## The book

*Python Desktop Automation: Building Reliable Cross-Platform GUI Tests with
pyguitest and pyguitest-recorder* covers this ground at book length — the
mindset, the toolkits, the display servers, the recorder, and how to turn a
working script into a suite worth keeping. Free to read, pay what you want:
[leanpub.com/python-desktop-automation](https://leanpub.com/python-desktop-automation).

It is a companion to these pages, not a replacement for them. The book is an
edition and names the releases it was written against; `api.md` is generated
from the source on every change, so it is the one to trust when the two
disagree.

## Design and internals

[developers/](developers/) holds the rationale and the internals: why the API
is not a port, the audit it derives from, the four ADRs, the repository
structure, and the protocol gaps worth taking upstream. None of it is needed
to use the library.

Working *on* pyguitest rather than with it: [CONTRIBUTING.md](../CONTRIBUTING.md).
The GNOME Shell extension has its own docs at
[gnome-shell-extension/README.md](../gnome-shell-extension/README.md).
