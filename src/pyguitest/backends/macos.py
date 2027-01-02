"""macOS elements: the AX role table, and Accessibility itself.

Two layers in one module, because they are one subject, the way `uia.py` is
two layers. The first is a **table**: every Accessibility role the AX API
publishes, mapped to the role name this package reports for it. Data --
checkable on any machine, and the part that says why a Mac's role vocabulary
is not at-spi's. The second is `MacosBackend`: element search, element
actions, element geometry and hit-testing, window enumeration joined to
`CGWindowListCopyWindowInfo`, and the display list -- the half of macOS
support that needs the Accessibility grant, and therefore the half behind the
`macos` extra.

`atspi.py` and `uia.py` are the same backend on the other two desktops, and
the things to read this against: `Element` here wraps an `AXUIElement` where
those wrap a dogtail Node and an `IUIAutomationElement`, `_build_predicate`
answers the same question the same way, `extents` and `element_at` make the
same decisions about screen coordinates, and `Element.double_click` delegates
to the session for the same reason. The differences are of exactly two kinds
-- AX's vocabulary (roles, subroles and named actions, where UIA has control
types and patterns) and AX's failure mode (every call returns an `AXError`
and leaves the out-parameter unset, rather than raising) -- and where either
shows through, this module says so.

**Measured on macOS 26.7, in a virtual machine, over SSH.** That last part is
not incidental: tccd attributes this process to `sshd-keygen-wrapper`, which
holds the Accessibility row, so every read below reached the console session's
real applications from a shell that has no window server connection of its
own. What that run settled:

- `AXUIElementCreateApplication(pid)` plus `kAXWindowsAttribute` answers for
  other applications' windows, cross-session, with real titles: Terminal's one
  window and TextEdit's four, named `live_doc.txt` and its siblings.
- `CGWindowListCopyWindowInfo` reports the same windows, and **only one of
  fifteen had a non-empty `kCGWindowName`** -- a Window Server entry. Other
  applications' window names are withheld without the Screen Recording grant,
  which is why the join below is not an optimisation: on a Mac with only
  Accessibility granted, AX is the *only* source of a window title.
- The join is one-to-one where it can be: six `kCGWindowLayer == 0` windows,
  six AX windows, and every `layer 0` window had an AX counterpart. It is not
  total in either direction -- the Window Server's own process answers
  `-25204` (`kAXErrorCannotComplete`) for `kAXWindowsAttribute`, and Dock and
  Control Center answer with zero AX windows while listing windows in CG. So
  the window list is CG's *layer-0* entries joined to AX, and the others are
  dropped rather than synthesized.
- A breadth-first walk of Terminal's window cost 17 nodes, depth 4, 0.031 s --
  **1.83 ms per node** over SSH. That is the number `_MAX_NODES` is set
  against, and the reason a search prunes by depth rather than walking a
  browser's whole tree every call.
- `AXUIElementCopyElementAtPosition` answers with the deepest element at a
  point, cross-session, and its geometry can extend *far* outside the screen:
  the text area at (640, 400) reported y = -6639 and height = 7217, because an
  AX text area publishes its document rectangle rather than its viewport. So
  `extents` here is a rectangle to aim at, not a claim about what is visible.
- A read of an attribute an element does not have answers `-25205`
  (`kAXErrorAttributeUnsupported`) -- the ordinary case, and the reason every
  property below has a defensible default rather than raising.

A second live run, with the backend written and driven from that same SSH login,
settled the rest of it and found two bugs no fake could have:

- `windows()` reported exactly the six windows a person could see -- Terminal's
  window and TextEdit's four by real title, plus the Command Line Tools installer
  panel -- and `window_at` at the center of the front-most one returned that same
  window.
- `root_element()` found seven applications, Dock and Control Center among them.
  That is honest rather than sloppy: they own on-screen windows and their AX trees
  are real, so a search can find their elements.
- A whole-desktop search cost **0.58 s** for 43 push buttons and 0.62 s for five
  text areas, in-process. The 1.83 ms per node above was measured with a round trip
  *over SSH* per call, and this is the same walk without that: `_MAX_NODES` is a
  budget nothing ordinary comes near.
- **`ApplicationServices` publishes no `kAXActionNamesAttribute`.** Reading
  `actions` the way the AX attribute documentation describes raised
  `AttributeError` on every element that had actions to report.
  `AXUIElementCopyActionNames` is the call; every other `kAX`/`kCG` name in this
  module was then checked against the real bindings, and that was the only one
  missing.
- **A window write makes the join stale.** `move_window` succeeded and the
  `resize_window` after it failed with "no AX window matches its handle": the cached
  CoreGraphics rectangle predated the move, so the frame match was looking for the
  window where it no longer was. `_forget_windows` is the fix, and `_close` allows
  the point or two of slack between an AX write landing and the window server
  reporting it.

The grant is the *Accessibility* pane, and what is in it is a row for the
process that launched this one -- `Terminal`, or an IDE, or over SSH the
platform's own `sshd-keygen-wrapper` -- never the interpreter's path. The four
preflights live in `_macapi`; the *requesting* form is
`request_accessibility` below, called only by a caller who named this backend
with `request=True`, which is the `opt_in` rule of ADR 004 §4 spelled as an
option rather than as a registry flag -- see `MacosBackend.__init__`.

What this backend deliberately does **not** serve, and why:

- **`WINDOW_TITLE_SET`, `WINDOW_LOWER`, `WINDOW_CURSOR_QUERY`.** ADR 004 §7's
  permanent refusals: `kAXTitleAttribute` is read-only for a foreign window,
  `kAXRaiseAction` has no counterpart, and the window server's cursor is not
  queryable. They are absent from `capabilities` rather than implemented as
  no-ops, so a caller finds out from `supports()`.
- **`INPUT_SYNC`.** Posting is asynchronous and nothing reports consumption,
  so the answer is `macquartz`'s and not this backend's.
- **`WINDOW_EVENTS`.** `AXObserver` exists and is a later phase, the same
  answer `win32` and `uia` give for their own event models.
- **Input injection and capture.** `macquartz` injects; `screencapture` in
  `capture.py` captures. Neither needs an AX call, and this backend claims no
  capability it would have to implement by calling into another module.
- **The clipboard.** `clipboard.py`'s tool backend already owns
  `pbpaste`/`pbcopy`, and NSPasteboard would be a second implementation of one
  capability.
"""

from __future__ import annotations

import contextlib
import importlib
import re
import time
import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    ElementNotActionable,
    ElementNotFound,
    PyGUITestError,
    WindowNotFound,
)
from ..roles import Role, spellings
from . import _macapi
from .base import (
    GUIBackend,
    Screen,
    SharedElement,
    Window,
    capture_path,
    check_region,
    click_by_pointer,
    numeric_value,
    rect_contains,
    require_click_route,
    resolve_click_route,
)
from .base import matches_text as _matches_text
from .capture import capture_window_id

if TYPE_CHECKING:
    from .base import Element as _ElementInterface

__all__ = ["Element", "MacosBackend", "available", "request_accessibility"]

_ACCESSIBILITY = "ApplicationServices"
"""The PyObjC distribution the AX calls come from.

`macquartz` uses `Quartz`, and the two are separate requirements of one extra
because they gate different halves -- see `_macapi`'s docstring on why the
preflights are `ctypes` rather than either binding.
"""

_NEEDED = (
    "AXUIElementCreateApplication",
    "AXUIElementCreateSystemWide",
    "AXUIElementCopyAttributeValue",
    "AXUIElementCopyActionNames",
    "AXUIElementCopyElementAtPosition",
    "AXUIElementPerformAction",
    "AXUIElementSetAttributeValue",
    "AXUIElementGetPid",
    "AXValueCreate",
    "AXValueGetValue",
    "AXIsProcessTrusted",
    "AXIsProcessTrustedWithOptions",
)
"""The AX entry points this backend calls, by the names PyObjC publishes.

Checked rather than assumed, and checked against the real binding once: measured on
PyObjC 12.2.2, every `kAX*` constant this module names exists in
`ApplicationServices` **except** `kAXActionNamesAttribute`, which is not published
at all -- which is why `actions` is read through `AXUIElementCopyActionNames`
rather than through a missing constant, and why this tuple is what `available()`
tests rather than a docstring's assumption.
"""

_QUARTZ_NEEDED = (
    "CGWindowListCopyWindowInfo",
    "CGGetActiveDisplayList",
    "CGDisplayBounds",
    "CGDisplayScreenSize",
    "CGDisplayPixelsWide",
    "CGDisplayPixelsHigh",
    "CGDisplayIsMain",
    "CGEventCreate",
    "CGEventGetLocation",
    "CGPointMake",
    "CGSizeMake",
    "kCGWindowListOptionAll",
    "kCGWindowListOptionOnScreenOnly",
    "kCGWindowListExcludeDesktopElements",
    "kCGNullWindowID",
)
"""The CoreGraphics entry points the window join, the display list and the
pointer read need."""

_MAX_ACTIVE_DISPLAYS = 32
"""How many displays to ask `CGGetActiveDisplayList` for.

CoreGraphics has no count-only call, so the count comes back *with* the list:
the function is handed the size of an array to fill and answers how many of it
it used, which means picking a maximum nobody will reach. Thirty-two is beyond
any Mac -- the practical ceiling is a handful of panels plus a Sidecar -- and
an array this size is nothing next to the AX round trips around it. This
constant exists because the alternative, a `CGGetActiveDisplayCount()` to ask
first, is a function that does not exist; see `screens`.
"""


def _import(name: str):
    """The module called `name`, or None where it will not import.

    `importlib` rather than a module-level `import`, because
    `import pyguitest` has to work on Linux and Windows, where neither
    binding exists -- the same rule `_macapi` follows for the same reason. A
    binding that is present but broken (a dyld that refuses) is this function's
    other None, and the caller reports it rather than raising out of an
    import.
    """
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001 - any failure here is "not available"
        return None


def available() -> bool:
    """Whether PyObjC's ApplicationServices is importable and complete.

    The registry's question, so it must not raise and must not construct
    anything -- `select` asks every backend in priority order on every
    `connect()`. False on every host without the binding, which is every host
    that is not a Mac with the `macos` extra installed, so the factory needs no
    platform test of its own.
    """
    module = _import(_ACCESSIBILITY)
    return module is not None and all(hasattr(module, name) for name in _NEEDED)


def _connection():
    """`(ApplicationServices, Quartz)`, or raise naming what is missing.

    Called from `MacosBackend.__init__`, so a reason raised here reaches a
    caller who named this backend and is folded into "not this session" by
    automatic composition -- see `register`'s docstring in `backends/__init__`.

    Split into its own function so the tests replace one seam: a fake
    `ApplicationServices` and `Quartz` in `sys.modules` are what `_import`
    finds, which is how `tests/test_macos_backend.py` drives every AX call
    without a Mac.
    """
    accessibility = _import(_ACCESSIBILITY)
    if accessibility is None:
        raise BackendUnavailable(
            f"{_ACCESSIBILITY} is not importable, so Accessibility is "
            "unreachable; it comes from the 'macos' extra "
            "(pip install 'pyguitest[macos]')"
        )
    missing = [name for name in _NEEDED if not hasattr(accessibility, name)]
    if missing:
        raise BackendUnavailable(
            f"{_ACCESSIBILITY} has no {', '.join(missing)}; the binding is "
            "older than this backend needs"
        )
    quartz = _import("Quartz")
    if quartz is None:
        raise BackendUnavailable(
            "Quartz is not importable, so the window join and the display "
            "list are unavailable; they come from the 'macos' extra "
            "(pip install 'pyguitest[macos]')"
        )
    missing = [name for name in _QUARTZ_NEEDED if not hasattr(quartz, name)]
    if missing:
        raise BackendUnavailable(
            f"Quartz has no {', '.join(missing)}; the binding is older than "
            "this backend needs"
        )
    return accessibility, quartz


def request_accessibility() -> bool:
    """Ask for the Accessibility grant, and report what it is now.

    The *prompting* form, `AXIsProcessTrustedWithOptions` with
    `kAXTrustedCheckOptionPrompt` set -- the one API here that can put a
    dialog on screen, which is why it is a named call rather than something
    a constructor does (see `MacosBackend.__init__` and ADR 004 §4).

    Returns the status at the moment of the call, which on the SSH login a
    live run was measured from is `False` either way: tccd attributes this
    process to `sshd-keygen-wrapper`, whose prompt policy is "system set", so
    no dialog can appear and asking grants nothing. The grant is a row
    switched on by hand in System Settings > Privacy & Security >
    Accessibility, under the name of the process that launched this one.
    docs/validation.md records both the measurement and the row.
    """
    accessibility = _import(_ACCESSIBILITY)
    if accessibility is None:
        return False
    return _prompt(accessibility)


def _prompt(accessibility) -> bool:
    """`AXIsProcessTrustedWithOptions` with the prompt option, or False."""
    options = accessibility.kAXTrustedCheckOptionPrompt
    try:
        return bool(accessibility.AXIsProcessTrustedWithOptions({options: True}))
    except Exception:  # noqa: BLE001 - a dialog that will not open
        return False


_UNKNOWN_ROLE = "unknown"
"""The role for an element whose `kAXRoleAttribute` cannot be read at all.

Not for an AX role this table has never heard of -- those fall through to
`_camel_words`, because AX names a role for everything it publishes and
mapping an unknown one onto `unknown` would claim the element never answered.
This is the other case: a dead element, or a process that would not be
interviewed, where `unknown` is exactly what happened.
"""

# -- the AX vocabulary -----------------------------------------------------
#
# Keyed by the role *names* AX publishes, which is what `kAXRoleAttribute`
# returns as a string ("AXButton"), rather than by the `kAX*Role` constants --
# the constants are the same strings under a symbol, and a reader checking one
# against Apple's documentation has nothing to translate either way. Only the
# roles this backend has a use for are here; anything absent falls through to
# `_camel_words` instead of being guessed at.
#
# The values are at-spi role names, deliberately: `roles.py` says the values
# are the strings AT-SPI uses, and a script written on Linux
# (`gui.button("Save")`, `gui.find_element(role=Role.PUSH_BUTTON)`) has to
# keep working on a Mac. Where the two vocabularies do not line up, the
# comment says which side gave way and why -- the four entries uia.py handles
# the same way are the precedent.

_AX_ROLES = {
    # -- windows and containers --------------------------------------------
    "AXApplication": "application",
    # Every toplevel an application opens is an `AXWindow`; *what kind* it is
    # lives in `kAXSubroleAttribute`, which is why `role` consults
    # `_AX_SUBROLES` for this one name. `AXDialog` and `AXSystemDialog` are
    # below as well because a subrole string is a role name a caller can also
    # search for directly (see `_ax_roles`), and because AX is not consistent
    # about which attribute carries them.
    "AXWindow": Role.WINDOW,
    "AXSheet": Role.DIALOG,
    "AXDialog": Role.DIALOG,
    "AXSystemDialog": Role.DIALOG,
    "AXDrawer": Role.PANEL,
    "AXGroup": Role.PANEL,
    "AXSplitGroup": Role.SPLIT_PANE,
    "AXScrollArea": Role.SCROLL_PANE,
    "AXToolbar": Role.TOOL_BAR,
    "AXTabGroup": Role.PAGE_TAB_LIST,
    "AXList": Role.LIST,
    "AXOutline": Role.TREE,
    "AXTable": Role.TABLE,
    # A column view is a hierarchy navigated one level at a time, so `tree`
    # rather than `table`: a caller asking for a table is looking for cells in
    # rows, and a browser view reports neither.
    "AXBrowser": Role.TREE,
    "AXRow": Role.TABLE_ROW,
    "AXColumn": Role.TABLE_COLUMN_HEADER,
    # A table's or an outline's cell. at-spi's `table cell` is the same
    # thing seen from Linux; before this entry the name fell through to
    # `_camel_words` as "cell", a spelling nothing could search for.
    "AXCell": Role.TABLE_CELL,
    # -- things you press --------------------------------------------------
    "AXButton": Role.PUSH_BUTTON,
    # GtkMenuButton reports `push button` on Linux: it is a control that opens
    # something when pressed, which is what AXMenuButton is too.
    "AXMenuButton": Role.PUSH_BUTTON,
    "AXDisclosureTriangle": Role.TOGGLE_BUTTON,
    "AXCheckBox": Role.CHECK_BOX,
    "AXRadioButton": Role.RADIO_BUTTON,
    "AXLink": Role.LINK,
    "AXPopUpButton": Role.COMBO_BOX,
    "AXComboBox": Role.COMBO_BOX,
    "AXIncrementor": Role.SPIN_BUTTON,
    # -- things you type into ----------------------------------------------
    "AXTextField": Role.ENTRY,
    "AXSearchField": Role.ENTRY,
    "AXTextArea": Role.TEXT,
    "AXSecureTextField": Role.PASSWORD_TEXT,
    # -- menus -------------------------------------------------------------
    "AXMenuBar": Role.MENU_BAR,
    # A menu bar item is what a menu hangs from, so `menu item` rather than
    # `menu bar`: the bar itself is the element above it, and at-spi names no
    # role for the entry hanging from one.
    "AXMenuBarItem": Role.MENU_ITEM,
    "AXMenu": Role.MENU,
    "AXMenuItem": Role.MENU_ITEM,
    # -- things you only read ----------------------------------------------
    "AXStaticText": Role.LABEL,
    "AXImage": Role.IMAGE,
    "AXSlider": Role.SLIDER,
    "AXScrollBar": Role.SCROLL_BAR,
    # The draggable part of a scroll bar, and deliberately not `scroll bar`
    # for the reason uia.py gives about UIA's thumb: it is a *child* of the
    # bar, so calling it one makes a scroll-bar search report two elements per
    # bar on a Mac and one on Linux. Measured: Terminal's scroll area walks as
    # AXScrollArea -> AXScrollBar and AXValueIndicator, one each.
    "AXValueIndicator": "thumb",
    # A tooltip. `help tag` is AX's private word for it, and what the fallback
    # below spelled it; at-spi and UIA both say `tool tip`, so a script written
    # against either found nothing here. Measured on macOS 26.7: hovering
    # TextEdit's Bold checkbox, whose AXHelp is "Bold text", added exactly one
    # element to the application's tree, an AXHelpTag.
    "AXHelpTag": Role.TOOL_TIP,
    "AXProgressIndicator": Role.PROGRESS_BAR,
    "AXSeparator": Role.SEPARATOR,
    "AXSplitter": Role.SEPARATOR,
    # AXUnknown is AX's own "this element publishes no role", which is what
    # `unknown` means here.
    "AXUnknown": _UNKNOWN_ROLE,
}
"""AX role name -> the role string this package reports for it."""

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
"""Where to break an AX role name so "AXColorWell" reads as words."""


def _camel_words(name: str) -> str:
    """`"AXColorWell"` -> `"color well"`, the honest name for an unmapped role.

    AX camel-cases its role names, so the words are in the string and only the
    spelling of the gaps has to change. This is what uia.py does with a
    control type at-spi has no counterpart for, and for the same reason: the
    platform's own name, lower-cased into the style of the others, is a better
    answer than `unknown`, which would claim the element never answered.
    """
    stem = name[2:] if name.startswith("AX") else name
    return " ".join(_CAMEL.split(stem)).lower()


def _ax_role(name: str) -> str:
    """The role this package reports for an AX role name.

    A name this table does not know is spelled out into words rather than
    reported as `unknown` -- see `_camel_words`. An empty or missing role is
    the other case: nothing answered at all.
    """
    if not name:
        return _UNKNOWN_ROLE
    return _AX_ROLES.get(name) or _camel_words(name)


_AX_SELECT_BY_PRESS = frozenset(
    {
        Role.PAGE_TAB,
        Role.LIST_ITEM,
        Role.TABLE_ROW,
        # An outline's row is a `tree item` now that its container refines
        # the role; its activation is its selection exactly as a list's or a
        # flat table's row's is, so the press fallback moved with the name.
        Role.TREE_ITEM,
        Role.RADIO_BUTTON,
    }
)
"""Roles whose activation *is* their selection, for `Element.select()`.

AX publishes `kAXSelectedAttribute` on some selectable things and not others
-- a Qt tab has none, measured -- and for these pressing is what a person
does to select one. Everything else keeps the typed refusal: pressing a push
button is not selecting it.
"""

_AX_ROW_ROLES = frozenset({"AXRow"})
"""AX roles whose text lives on their cells rather than on themselves.

Scopes `Element._name_from_cells`, so nothing else pays for a row's problem.
"""

_AX_PARENT_ROLES = {
    "AXRadioButton": {"AXTabGroup": Role.PAGE_TAB},
    "AXRow": {"AXList": Role.LIST_ITEM, "AXOutline": Role.TREE_ITEM},
}
"""Roles AX only tells apart by what contains them: (own role, parent role).

Two AX roles mean different things depending on their container, and both
cases are ones a portable script asks for by the *other* name:

- **A tab is an `AXRadioButton` inside an `AXTabGroup`.** That is not a Qt
  quirk -- AppKit models an `NSTabView`'s tabs the same way -- and there is no
  subrole to tell one from an ordinary radio button, measured: the subrole is
  empty on both. So `role="page tab"` matched nothing at all on a Mac, and a
  script recorded anywhere else died at its first tab.
- **A list row is an `AXRow` inside an `AXList`.** An `AXRow` inside an
  `AXTable` really is a table row, which is what the flat table reports;
  inside a list it is what at-spi and UIA both call a list item.
- **An outline's row is an `AXRow` inside an `AXOutline`** -- what at-spi
  and UIA both call a tree item. The outline itself was already `tree`
  (`AXOutline` in the flat table), but its rows answering `table row` was
  the same cross-platform dead end as the tabs: `role="tree item"` matched
  nothing at all on a Mac.

The cost is one parent read, and only for an element whose own role is a key
here -- so it is paid on radio buttons and rows, never on the static text and
groups that make up the bulk of a tree. Measured on the fixture window: four
`AXRadioButton`s in the whole window.

Deliberately not solved by widening `_AX_ROLES`: these two AX names still
mean radio button and table row in every other container, and reporting them
as tabs and list items everywhere would be a different wrong answer.
"""


def _ax_role_in_context(raw: str, parent_raw: str | None) -> str | None:
    """The role for `raw` given its parent's raw role, or None if unaffected."""
    by_parent = _AX_PARENT_ROLES.get(raw)
    if by_parent is None or parent_raw is None:
        return None
    return by_parent.get(parent_raw)


_AX_SUBROLES = {
    "AXDialog": Role.DIALOG,
    "AXSystemDialog": Role.DIALOG,
    # A switch is an AXCheckBox whose subrole says so. Measured on macOS 26
    # (System Settings, Desktop & Dock): eleven AXCheckBox/AXSwitch toggles
    # and, in the same pane, one AXCheckBox with no subrole at all -- a real
    # checkbox -- so the subrole is exactly the line between the two, and
    # GTK4's `switch` role has a macOS counterpart.
    "AXSwitch": Role.SWITCH,
    # Measured on macOS 26: `NSSecureTextField` is an AXTextField, and only
    # its subrole says what it is.
    "AXSecureTextField": Role.PASSWORD_TEXT,
}
"""Subroles that mean something more specific than the role carrying them.

**The one place AX publishes "this is a dialog".** Every toplevel a Mac
application opens has `kAXRoleAttribute` of `AXWindow`; which *kind* of window
it is lives in `kAXSubroleAttribute` -- `AXStandardWindow` for an ordinary one,
`AXDialog` or `AXSystemDialog` for a modal. Measured on macOS 15.8.1, both
sides of it: a dialog raised in the logged-in session read
`role='AXWindow' subrole='AXSystemDialog' title='' roleDescription='system
dialog'`, while a Terminal window read `AXWindow`/`AXStandardWindow` with its
title. `_AX_ROLES` has carried `AXDialog` and `AXSystemDialog` since the
backend landed, and nothing ever matched them: those names do not arrive as a
*role*, so every Mac dialog was reported as a plain `window` -- the role an
ordinary window has, which is the one answer that makes a dialog
indistinguishable from the application behind it.

That mattered beyond tidiness. `role="dialog"` is how a portable script scopes
a lookup to the modal it just opened (`gui.window_element` aside, it is what
`gui.element(role=Role.DIALOG, ...)` asks for), and how
`pyguitest-recorder`'s resolver recognizes a toplevel that is stacked over
another and about to go away. Both silently had nothing to match on a Mac.

A subrole this table does not know leaves the role alone: `AXStandardWindow`,
`AXFloatingWindow` and `AXSystemFloatingWindow` are all windows, and an
unmapped subrole is not evidence of anything else. The read costs one extra
attribute, and only for an element whose own role is in `_AX_SUBROLE_ROLES`
-- the same shape `_AX_PARENT_ROLES` uses to pay for its parent read only
where it matters. `AXSwitch` rides the same mechanism for checkboxes; its
measurement is beside its entry.
"""

_AX_SUBROLE_ROLES = frozenset({"AXWindow", "AXCheckBox", "AXTextField"})
"""The raw roles whose subrole is consulted -- see `_AX_SUBROLES`.

The same pay-only-where-it-matters shape as `_AX_PARENT_ROLES`: the subrole
read costs one attribute, and only windows, checkboxes and text fields pay it
-- a window can be a dialog, a checkbox can be a switch, a text field can hold
a password, and nothing else here changes meaning by subrole."""


def _secure_description() -> str | None:
    """AppKit's own words for a password field, in this user's language."""
    describe = getattr(_import("AppKit"), "NSAccessibilityRoleDescription", None)
    if describe is None:
        return None
    words = describe("AXTextField", "AXSecureTextField")
    # The plain field's words would make every field a password.
    return words if words != describe("AXTextField", None) else None


def _ax_role_by_subrole(raw: str, subrole: str | None) -> str | None:
    """The role for `raw` given its subrole, or None if unaffected."""
    if raw not in _AX_SUBROLE_ROLES or not subrole:
        return None
    return _AX_SUBROLES.get(subrole)


_AX_REPORTED = (
    frozenset(_AX_ROLES.values())
    | frozenset(
        role for by_parent in _AX_PARENT_ROLES.values() for role in by_parent.values()
    )
    | frozenset(_AX_SUBROLES.values())
)
"""Every role string the tables above can report.

The spellings a search resolves through the tables; anything else an element
reads back came through `_camel_words`, which is what `_ax_roles`' inverse
bridge exists for."""


_AX_ACTIONS = {
    "AXPress": "click",
    "AXShowMenu": "show menu",
    "AXPick": "pick",
    "AXConfirm": "confirm",
    "AXCancel": "cancel",
    "AXOpen": "open",
    "AXIncrement": "increment",
    "AXDecrement": "decrement",
    "AXRaise": "raise",
    "AXToggle": "toggle",
    "AXDelete": "delete",
    "AXShowAlternateUI": "show alternate ui",
    "AXShowDefaultUI": "show default ui",
    "AXScrollToVisible": "scroll to visible",
}
"""AX action name -> the name this package publishes for it.

Not AX's names. `actions` is what a caller prints, checks and passes back to
`do_action`, and a script written against `atspi` says `click` -- so `AXPress`
is published as `click`, which is the same reasoning uia.py's `_ACTIONS` table
gives for naming UIA patterns after at-spi's actions. An action AX publishes
and this table does not know is spelled out through `_camel_words` instead,
like an unknown role.
"""

_ACTION_ALIASES = {
    "press": "AXPress",
    "activate": "AXPress",
    "click": "AXPress",
    "menu": "AXShowMenu",
    "open": "AXOpen",
    "pick": "AXPick",
    "confirm": "AXConfirm",
    "cancel": "AXCancel",
    "raise": "AXRaise",
    "toggle": "AXToggle",
    "delete": "AXDelete",
}
"""What a caller calls an action -> the AX action that means the same thing.

`activate` is at-spi's word for what AX calls a press, and `click` is the one
scripts actually type -- uia.py accepts the same two spellings for the same
reason. Everything else here is published under its own name already and is
listed so that a caller who learned the *AX* spelling is not told an action
does not exist.
"""

_AX_PERFORMED_DESPITE_UNSUPPORTED = frozenset(
    {
        "AXScrollLeftByPage",
        "AXScrollRightByPage",
        "AXScrollUpByPage",
        "AXScrollDownByPage",
    }
)
"""Actions AppKit carries out while answering `kAXErrorAttributeUnsupported`.

A scroll area lists these four among its own action names and performs each
of them, and `AXUIElementPerformAction` answers -25205 for every one -- an
error that call is not documented to return at all. Measured on macOS 26
against a native `NSScrollView` whose clip origin the application reported:
each call moved the view by a page (x 1000 -> 547 and back, y 1000 -> 1193
and back) and each answered -25205. Reporting that as a refusal would tell a
caller the scroll had not happened while the view had already moved, so for
these names, and only these, that one code is read as done. Every other
error from them still raises, and so does -25205 from any other action.
"""

_AX_ATTRIBUTE_UNSUPPORTED = -25205

_AX_ACTION_NAMES = {published: name for name, published in _AX_ACTIONS.items()}
"""The reverse of `_AX_ACTIONS`, for resolving a published name back."""


def _ax_action(name: str) -> str | None:
    """The AX action name for `name`, or None where nothing here names one.

    Three spellings are accepted, in this order: an at-spi alias, a name this
    backend publishes, and a raw `AX...` name a caller read off `AXActionNames`
    themselves. None means "not an action this backend performs" rather than
    "this element does not have it" -- `Element.do_action` tells those apart,
    the second answer coming from the element's own list.
    """
    if name in _ACTION_ALIASES:
        return _ACTION_ALIASES[name]
    if name in _AX_ACTION_NAMES:
        return _AX_ACTION_NAMES[name]
    if name.startswith("AX"):
        return name
    return None


def _text_of(value) -> str:
    """One attribute's value as a string, with anything else read as none.

    AX attributes are `CFTypeRef`s, so an application *can* publish a title or a
    description as a number -- nothing in the binding stops it -- and this
    package's own `_text` already refuses to treat one as text. `Element.name`
    and `Element.description` are documented as strings and are what a search's
    filters are compared against, so the same refusal belongs here: a non-string
    value would otherwise reach `_matches_text` and turn a `find_element(name=
    re.compile(...))` against a lying tree into a `TypeError`.
    """
    return value if isinstance(value, str) else ""


def _ax_roles(role: str | Sequence[str] | None):
    """Every AX role name this package reports as `role`, or None for no filter.

    The comparison is against `spellings(role)` rather than against `role`,
    which is what keeps `roles.py`'s alias table working here: a script that
    asks for `button` has to match a Mac that publishes `AXButton` -> `push
    button`, exactly as it matches an at-spi2 that renamed the role.

    A raw AX name is accepted as itself, so a caller who read `AXTextField`
    off a live tree can search for it -- checked per role when `role` names
    several at once, since `str.startswith` has no sequence form.

    A spelling nothing here maps is bridged back through `_camel_words`'
    inverse: `Element.role` reports an unmapped AX role as its own words
    ("heading" from `AXHeading`, "color well" from `AXColorWell`), and a
    search for exactly those words must find those elements, or this backend
    would name roles no search can ask for. The bridge is the camel-cased
    reassembly of the words. It cannot recover an acronym's casing --
    `AXHTMLContent` reads back `"html content"` and rebuilds as
    `AXHtmlContent` -- so that case is caught in `_build_predicate` instead,
    which matches an unmapped spelling against the role each visited element
    reads back as; this set only has to carry the names that *do* round-trip,
    which is what lets an old recording's pre-mapping spelling (`"cell"` for
    what is now `AXCell`/`table cell`) still find its element. A role this
    backend never produces still comes back empty because no element has it,
    not because the filter was dropped.
    """
    if role is None:
        return None
    names = (role,) if isinstance(role, str) else tuple(role)
    wanted = spellings(role)
    named = {name for name, reported in _AX_ROLES.items() if reported in wanted}
    # The context-dependent roles: an AXRadioButton can be a page tab, and an
    # AXRow can be a list item or a tree item, so a search for any of those
    # has to *visit* those AX names. Which of them actually match is then
    # decided per element by `_build_predicate`, which compares the role read
    # in context -- otherwise asking for a page tab would return every radio
    # button on the desktop.
    for raw, by_parent in _AX_PARENT_ROLES.items():
        if wanted & set(by_parent.values()):
            named.add(raw)
    # And the subrole-dependent one, for the same reason: a dialog's own role
    # is `AXWindow`, so a search for `dialog` that did not visit windows would
    # walk straight past every modal on the desktop. Which of the windows
    # visited actually match is decided per element in `_build_predicate`,
    # off the role read *with* its subrole.
    if wanted & set(_AX_SUBROLES.values()):
        named |= _AX_SUBROLE_ROLES
    # The inverse bridge for unmapped spellings -- see the docstring above. A
    # raw `AX*` ask is not bridged: it is already an AX name, and the
    # passthrough below is its road in.
    for spelling in wanted:
        if spelling not in _AX_REPORTED and not spelling.startswith("AX"):
            named.add("AX" + "".join(word.capitalize() for word in spelling.split()))
    for one in names:
        if one.startswith("AX"):
            named.add(one)
    return named or set(names)


_MAX_DEPTH = 24
"""How far up or down the tree a walk will go.

The same ceiling `uia.py` uses, and for the same reason: a provider that
reports a cycle cannot be allowed to spin a walk, and 24 levels of containment
is deeper than any live tree measured here (Terminal's window came out four
levels deep).
"""

_AX_CANNOT_COMPLETE = -25204
"""`kAXErrorCannotComplete`: the application did not reply in time."""

_AX_TRANSIENT = frozenset({-25200, _AX_CANNOT_COMPLETE})
"""Failures of the moment, which say nothing about the attribute asked for."""

_AX_NO_VALUE = -25212
"""`kAXErrorNoValue`: the attribute exists and holds nothing *right now*.

An answer about the moment, not the element, for a mutable attribute: a
title can be empty between documents and populated again after. `_fetch`
therefore does not latch it -- latched, one empty moment left every later
`_live` read answering nothing while the widget's title had long come back.
A read that answers no error and a `None` value is treated the same way,
for the same reason."""

_UNREAD = object()
"""`Element._fetch`'s "no answer" sentinel.

Not None, which is a value a binding can legitimately hand back; see
`_fetch` for the three conditions it stands for."""
"""The AX error codes that describe this *attempt*, not the element.

`-25204` is `kAXErrorCannotComplete` -- "the messaging failed", which is what
an application busy inside its own handler answers, measured on the live
machine from `kAXFocusedApplicationAttribute` on consecutive runs -- and
`-25200` is `kAXErrorFailure`, the general one. Both are worth trying again.

Everything else AX can answer is about the element or the attribute and no
retry changes it: `-25205` (`kAXErrorAttributeUnsupported`, the attribute is
not published at all -- Finder's malformed window list is read this way),
`-25202` (`kAXErrorInvalidUIElement`, the element is gone), and the string a
refusing binding produces in `_copy` -- while `-25212` sits apart again, an
answer about the moment (see `_AX_NO_VALUE`). Told
apart because the type of the refusal decides whether `Session.focus_window`
tries again or gives up: see `_ax_window_match`."""

_MAX_NODES = 20000
"""How many elements one search will visit before it gives up and answers.

AX has no search: `AXUIElementCopyAttributeValue` reads one attribute of one
element, so finding anything means walking. Measured on the live machine, that
walk costs **1.83 ms per node** over SSH -- which makes 20 000 nodes about
thirty-seven seconds, and makes the ceiling the difference between a search that
is slow and one that never returns. `uia.py` needs no equivalent because UIA
answers a query on the provider's side; this is what it costs to do the same job
with an attribute API, and the number is a budget rather than a limit anybody
should reach: a browser's tree is the case that would.
"""


class Element(SharedElement):
    """One node of the Accessibility tree.

    Thin wrapper over an `AXUIElement`, exposing the subset the Capability
    interface promises so callers are not coupled to PyObjC; `node` stays
    reachable for anything this does not cover, exactly as `atspi.Element` keeps
    its dogtail Node reachable and `uia.Element` keeps its COM pointer.

    Unlike `atspi.Element`, the backend is not optional. An `AXUIElement` is an
    opaque reference with no methods of its own, so the attribute reads, the
    action calls and the geometry all go back through the object that knows how
    to make them.
    """

    __slots__ = (
        "_actions",
        "_attributes",
        "_backend",
        "_session",
        "_unsupported",
        "node",
    )

    def __init__(self, node, backend, session=None):
        """Wrap one element, the backend that found it, and the session above it.

        `session` is set by Session as it hands an element out, never by a
        backend: an AX reference knows nothing of the session above it, and
        double_click needs one, since the pointer is the session's. Elements
        made while walking the tree inherit it from the one they came from; see
        parent, children and find.
        """
        self.node = node
        self._backend = backend
        self._session = session
        self._attributes = {}
        self._unsupported = set()
        self._actions = None

    @property
    def _ax(self):
        """The ApplicationServices module, which is where the AX names live.

        The constants are read off the module rather than transcribed, the same
        way `macquartz` reads `kCG*`: the Python name is its own documentation,
        and a fake module can be complete without duplicating a table of
        strings.
        """
        return self._backend._ax

    def _read(self, attribute, default=None):
        """One *structural* attribute, memoized on this element.

        Two reasons. Cost: every read here is a cross-process round trip,
        measured at 1.83 ms per node on a live Mac, and a single search asks for
        an element's role twice (`_build_predicate` asks, and `__repr__` asks
        again when something is reported). Correctness: a structural attribute
        -- the role, the subrole -- cannot change while the element is the same
        element, so remembering it is exact rather than an approximation. State
        goes through `_state` instead, which never remembers, and the
        *mutable* identifying text (title, description) through `_live`,
        which remembers only absence.

        An attribute an element does not publish is remembered as such, so the
        second question about it costs nothing -- measured: `-25205`
        (`kAXErrorAttributeUnsupported`) is the ordinary answer for the ordinary
        case, and it is not going to change while the element is alive.

        Keyed by `str(attribute)` rather than by the attribute itself, which matters
        because the key is what the cache is worth: a binding that handed back a fresh
        object for every `kAXRoleAttribute` would miss on every read and quietly turn
        this into no cache at all. Measured while testing: a fake that did exactly that
        made the cache invisible, and the fix is to key on the name -- a `CFString`'s
        `str()` is its text.
        """
        key = str(attribute)
        if key in self._attributes:
            return self._attributes[key]
        value = self._fetch(attribute)
        if value is _UNREAD:
            return default
        self._attributes[key] = value
        return value

    def _live(self, attribute, default=None):
        """A *mutable* identifying attribute, read fresh on every call.

        The same error discipline as `_read`, with the value never
        memoized. An AX title is not a fixed property of an element: a
        toggle button's `kAXTitle` really does change from "Play" to
        "Pause", and a window retitles itself with every document. Memoized
        through `_read`'s per-wrapper cache, a held element answered its
        first-read label forever -- `wait_until(lambda: btn.name ==
        "Pause")` timed out on macOS while the identical script passed on
        Linux and Windows, where the atspi/uia wrappers re-read every time.
        The same staleness was fixed once before for the text/value read
        (see `value`); this is the title's turn.

        Absence is still remembered: an element that does not publish the
        attribute at all (`-25205`) is structural, so the second question
        costs nothing -- an empty title, by contrast, is a *value*, never
        latched, and can become non-empty later.
        """
        value = self._fetch(attribute)
        return default if value is _UNREAD else value

    def _fetch(self, attribute):
        """One attribute through the shared error discipline, or `_UNREAD`.

        The core `_read` and `_live` share, so the two cannot drift on what
        counts as an answer. `_UNREAD` -- not None, which is a value AX can
        legitimately hold -- means there is nothing to report: the
        attribute is latched unsupported, the answer was a transient
        failure, or it was unsupported just now (latched for next time).

        A *retryable* failure is not latched, which is the difference
        `_AX_TRANSIENT` exists to draw: `-25200` and `-25204` describe this
        attempt rather than the element, and an application busy inside its
        own handler answers one of them with the attribute still perfectly
        there. Latched like an unsupported one, a single busy answer left this
        element's `name`, `role` and `description` empty for as long as the
        wrapper lived -- a wrapper a script may well hold across the very wait
        that was giving the application time to finish. So a transient code
        answers `_UNREAD` *without* latching, and only an answer about the
        element itself -- `-25205`, `-25202`, or the string a refusing
        binding produces -- is worth remembering. `-25212` and a no-error
        `None` are about the *moment* (see `_AX_NO_VALUE`): unlatched too,
        or one empty instant would blank a mutable attribute's `_live`
        reads for the life of the wrapper.
        """
        key = str(attribute)
        if key in self._unsupported:
            return _UNREAD
        err, value = self._backend._copy(self.node, attribute)
        if err in _AX_TRANSIENT:
            return _UNREAD
        if err == _AX_NO_VALUE or (not err and value is None):
            # "Nothing there right now" is a value-shaped answer, never
            # latched: a mutable attribute read through `_live` can hold a
            # value again on the next call, and latching one empty moment
            # made every later read answer nothing (see _AX_NO_VALUE).
            return _UNREAD
        if err:
            self._unsupported.add(key)
            return _UNREAD
        return value

    def _state(self, attribute, default=None):
        """A *state* attribute, read fresh every time.

        Deliberately not memoized: `checked`, `selected`, `expanded` and
        `focused` are the ones a script acts on and then reads back, and a
        remembered answer would make the second read describe the world before
        its own click. That is the split `uia.Element._pattern` draws between a
        *lookup* (cached) and a state read (not), arrived at here from the other
        direction -- AX has no pattern objects to look up, so the line falls
        between attributes instead.
        """
        err, value = self._backend._copy(self.node, attribute)
        return default if err or value is None else value

    @property
    def name(self):
        """The element's accessible name, such as a button's label.

        `kAXTitleAttribute` when it answers, `kAXDescriptionAttribute` when it
        does not. That order is not arbitrary: a control drawn as an image has
        no title and publishes its label as a description, which is then the
        only name it has. Measured on a live Mac, Terminal's window answers the
        title attribute and TextEdit's four windows answer with their file
        names.

        Always a string: AX will hand back whatever type an application put
        there, and `_text_of` is where a title that is not text stops being a
        name rather than becoming a `TypeError` inside a search.

        Read fresh (`_live`, not `_read`): a title is mutable -- Play
        becomes Pause -- and a memoized one made a held element's name
        permanently stale on this backend alone.
        """
        ax = self._ax
        own = _text_of(
            self._live(ax.kAXTitleAttribute, "")
            or self._live(ax.kAXDescriptionAttribute, "")
        )
        if own:
            return own
        return self._name_from_cells()

    def _name_from_cells(self):
        """The text of a row that publishes none of its own, or "".

        A Qt list row reaches AX as an `AXRow` with an empty title, an empty
        description *and* an empty value -- measured -- while the text a person
        reads sits on an `AXStaticText` child of it. So a row that is perfectly
        visible on screen had no name at all here, and `gui.element(role=...,
        name="Row Two")` could not find it however it was spelled.

        Only for a row, and only when the row named nothing itself, so no
        other element pays for this. One level of children, not a full
        descendant walk: a cell's own text is its child, and recursing would
        let a row borrow a name from something nested arbitrarily deep inside
        it. Several cells join with a space, which is what makes a
        multi-column row addressable by the text it shows.
        """
        if _raw_role(self) not in _AX_ROW_ROLES:
            return ""
        texts = []
        for child in self.children:
            # _live for name's reason: a cell's text changes with the data
            # behind it, and these children are freshly wrapped anyway.
            text = _text_of(
                child._live(self._ax.kAXTitleAttribute, "")
                or child._live(self._ax.kAXValueAttribute, "")
            )
            if text:
                texts.append(text)
        return " ".join(texts)

    @property
    def role(self):
        """The element's accessible role, such as 'push button'.

        Translated from AX's role through the table at the top of this module,
        which is why the answer is an at-spi role name rather than AX's, and
        `unknown` only where nothing could be read at all.

        Two AX roles are read in context rather than straight off the table,
        because AX distinguishes them only by their container: a tab is an
        `AXRadioButton` inside an `AXTabGroup`, and a list row is an `AXRow`
        inside an `AXList`. `_AX_PARENT_ROLES` has the measurements; the
        parent read it costs happens only for an element whose own role is one
        of those two.

        A window and a checkbox are read with their *subrole*, for the same
        kind of reason and at the same kind of cost: `AXWindow` is every
        toplevel and whether one is a dialog is in `kAXSubroleAttribute`
        alone, and an `AXCheckBox` is a `switch` exactly when its subrole
        says `AXSwitch`. A text field is the third, for a password. See
        `_AX_SUBROLES` -- without this a Mac modal
        answered `window` like the application behind it, and every switch
        answered `check box`.
        """
        raw = self._read(self._ax.kAXRoleAttribute, "")
        if raw in _AX_SUBROLE_ROLES:
            by_subrole = _ax_role_by_subrole(raw, self._subrole(raw))
            if by_subrole is not None:
                return by_subrole
        if raw in _AX_PARENT_ROLES:
            parent = self._backend._parent(self.node)
            if parent is not None:
                in_context = _ax_role_in_context(
                    raw, _raw_role(Element(parent, self._backend, self._session))
                )
                if in_context is not None:
                    return in_context
        return _ax_role(raw)

    def _subrole(self, raw):
        """This element's subrole, including one Qt describes and leaves out.

        Qt's password field publishes no subrole (measured on 6.12.0). Its
        role description does say so, in AppKit's words for that subrole, so
        the two are compared rather than matched against English.
        """
        subrole = self._read(self._ax.kAXSubroleAttribute, "")
        if raw != "AXTextField" or subrole:
            return subrole
        words = self._backend._secure_words
        if words and self._read(self._ax.kAXRoleDescriptionAttribute, "") == words:
            return "AXSecureTextField"
        return subrole

    @property
    def parent(self):
        """The containing element, or None at the root."""
        parent = self._backend._parent(self.node)
        if parent is None:
            return None
        return Element(parent, self._backend, self._session)

    @property
    def children(self):
        """The elements directly inside this one, in AX's own order."""
        return self._backend._children(self)

    @property
    def visible(self):
        """Whether the element is currently showing.

        A Mac publishes no `showing` state, so this is the three things that
        can be known instead: the element reports a rectangle, it is not
        `kAXHiddenAttribute`, and the window it lives in is in the window
        server's on-screen list. What it cannot tell you is whether a
        *scrolling* ancestor has moved the element out of view -- AX reports
        geometry for rows a list has scrolled past, where UIA and at-spi both
        answer offscreen. Measured on a live Mac from the other side: an
        AXTextArea at (640, 400) reported its whole document rectangle,
        y = -6639 and height = 7217.

        A join that cannot decide -- a window missing from the CG list, an
        element with no window above it -- answers visible, the same leniency
        `enabled` shows and `uia.Element.visible` gives for the same reason: a
        caller about to act on the element is better served by the optimistic
        answer than by a false "it is hidden".

        Which is why the geometry half asks `_frame_read` rather than
        `_frame`: "publishes no rectangle" and "the rectangle could not be
        read just now" are one answer to `_frame` and two different things
        here. A transient failure (`_AX_TRANSIENT` -- an application busy
        inside its own handler) used to report a perfectly visible button
        hidden, which `base.Element.visible` promises this backend will not
        do and which a `visible=True` search then filtered the element out
        of. Only a rectangle the element genuinely does not publish still
        answers False. The hidden attribute above is lenient the same way
        already: `_state` answers its default for a read that failed.
        """
        if bool(self._state(self._ax.kAXHiddenAttribute, False)):
            return False
        frame, undecidable = self._backend._frame_read(self.node)
        if frame is None and not undecidable:
            return False
        showing = self._backend._window_showing(self.node)
        return True if showing is None else showing

    @property
    def enabled(self):
        """Whether the element accepts input, rather than being greyed out."""
        return bool(self._state(self._ax.kAXEnabledAttribute, True))

    @property
    def description(self):
        """The element's longer accessible description, often a tooltip.

        `kAXHelpAttribute` first, which is the tooltip, then
        `kAXDescriptionAttribute` -- the same property `name` falls back to.
        The overlap is AX's rather than this module's: a Mac publishes one
        string for "what this control is for", and at-spi asks the question
        twice. A string or nothing, for `name`'s reason -- and read fresh
        (`_live`) for `name`'s reason too: applications rewrite these.
        """
        ax = self._ax
        return _text_of(
            self._live(ax.kAXHelpAttribute, "")
            or self._live(ax.kAXDescriptionAttribute, "")
        )

    @property
    def text(self):
        """The element's text content, for text boxes and labels.

        `kAXValueAttribute` when it holds a string: the field's own contents for
        an entry, the whole document for a text area, and the visible string for
        a static text. That last one is why a label answers here, where an
        at-spi label's `text` is None -- `base.Element.text`'s own docstring asks
        for "text boxes and labels", and on a Mac the label's string is in the
        one attribute that holds text.

        Read through `_state` rather than `_read`, because the value is state: it
        changes under the element while the element stays the same one. The
        application changes it (a field the user types into, a window whose
        document loads), and so does `set_text` -- which is the case that found
        this. Measured on a live Mac: a probe read an empty field's text, wrote
        it, read it back and got the empty string, because the memoized read was
        describing the world before the write. `checked` reads the *same*
        attribute and had always read it fresh; only the two properties that
        report it as content, this one and `value`, were remembering it.
        """
        value = self._state(self._ax.kAXValueAttribute, None)
        return value if isinstance(value, str) else None

    @property
    def value(self):
        """The numeric value of a slider, spinner, or progress bar, or None.

        The same attribute as `text`, read the other way: AX puts a number there
        for a slider and a progress indicator, and a string for anything holding
        text, so which one a caller gets is decided by what the element
        published. The shaping is `base.numeric_value`, shared with the other
        two backends.

        What is this platform's alone: AX keeps a *tick* in the same attribute
        as a position, so a check box here answers `value == 0.0` beside
        `checked is False`, where Linux and Windows both answer None.
        Measured live -- `check box`, `radio button`, `separator`,
        `ruler marker` and `dock item` all answered a float. It follows that
        `isinstance(element.value, float)` is not a test for "this is a
        slider" on a Mac; the role is.

        Fresh for `text`'s reason, and it is the sharper case of the two: a
        slider is a control a script drags and then reads, so a remembered
        number would report the position from before the drag.
        """
        return numeric_value(self._state(self._ax.kAXValueAttribute, None))

    @property
    def checked(self):
        """Whether a check box, radio button, or toggle is set.

        Two attributes, because AX splits what at-spi calls one state: a check
        box, radio button or switch publishes `kAXValueAttribute` as 0/1, and a
        menu item publishes `kAXMenuItemMarkCharAttribute` -- the tick
        character, empty when unset. None where neither answers, which is what
        "this element has nothing to be checked" looks like; read `checkable`
        first, as the interface asks.
        """
        value = self._state(self._ax.kAXValueAttribute, None)
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return bool(value)
        mark = self._state(self._ax.kAXMenuItemMarkCharAttribute, None)
        return bool(mark) if isinstance(mark, str) else None

    @property
    def checkable(self):
        """Whether the element has a check box, radio button, or toggle.

        Two sources rather than one, which is this platform's shape: UIA answers
        "does it publish Toggle" through a pattern lookup, where AX publishes no
        such thing. The role answers for the widgets, and the mark attribute
        answers for a menu item -- whose role is `menu item` whether or not it
        can carry a tick.
        """
        if self.role in (
            Role.CHECK_BOX,
            Role.RADIO_BUTTON,
            Role.TOGGLE_BUTTON,
            # A switch is a checkbox by raw role and stayed checkable when its
            # subrole started refining the role -- it reads and writes
            # kAXValueAttribute exactly as a check box does.
            Role.SWITCH,
        ):
            return True
        mark = self._state(self._ax.kAXMenuItemMarkCharAttribute, None)
        return isinstance(mark, str)

    @property
    def selected(self):
        """Whether a list item, tab, or menu item is currently selected.

        `kAXSelectedAttribute`, None where the element does not publish it,
        which is the ordinary answer for a button. A table or outline holding
        several selections reports them through `kAXSelectedRowsAttribute`
        instead, and reading *that* off a row is unmeasured -- see
        docs/validation.md.

        A tab publishes no such attribute, and says whether it is the open one
        as a 0/1 in `kAXValueAttribute`. Measured on macOS 15 in TextEdit's
        Settings window. A Qt tab publishes neither, so it answers None.
        """
        value = self._state(self._ax.kAXSelectedAttribute, None)
        if value is None and self.role == Role.PAGE_TAB:
            return self.checked
        return None if value is None else bool(value)

    @property
    def selectable(self):
        """Whether the element can be a list item, tab, or menu selection.

        "The attribute is published" is the question, rather than the role,
        because it is the same signal `select()` acts on: AX accepts a write to
        `kAXSelectedAttribute` on exactly the elements that publish it.
        """
        return self._state(self._ax.kAXSelectedAttribute, None) is not None

    @property
    def expanded(self):
        """Whether a tree item or similar disclosure control is open.

        `kAXExpandedAttribute`, None where it is not published. Two cases are
        worth telling apart and this is the platform's own way of telling them:
        a disclosure triangle answers here directly, while an outline row only
        answers where the application propagates the attribute -- so `expanded`
        answering None is a real answer about a widget that publishes no
        disclosure state, and why the interface asks a caller to read
        `expandable` first.
        """
        value = self._state(self._ax.kAXExpandedAttribute, None)
        return None if value is None else bool(value)

    @property
    def expandable(self):
        """Whether the element can be expanded or collapsed, like a tree item.

        The same signal as `selectable`, for the same reason: AX answers by
        publishing `kAXExpandedAttribute`, and `expand` is a write to it.
        Whether a *particular* write is accepted is the element's own business
        -- `expand` reports a refusal rather than pretending it happened.
        """
        return self._state(self._ax.kAXExpandedAttribute, None) is not None

    @property
    def focused(self):
        """Whether the element currently has keyboard focus."""
        return bool(self._state(self._ax.kAXFocusedAttribute, False))

    @property
    def actions(self):
        """The names of the actions this element offers, e.g. 'click'.

        `AXUIElementCopyActionNames`, translated to what this package calls each
        action and *not* reordered: AX lists them in the order the element prefers
        them, and a press is the one a caller reaches for. An action this module has
        no name for is spelled out through `_camel_words`, so a live tree never
        reports an action as nothing at all.

        The function rather than an attribute read, and that is a measurement rather
        than a preference: PyObjC 12.2.2 publishes no `kAXActionNamesAttribute` at
        all, so the attribute route raises `AttributeError` on the element that has
        actions to report -- which is how the first live run of this backend found
        it. Every other constant this module names was present.
        """
        return [
            _AX_ACTIONS.get(name) or _camel_words(name) for name in self._raw_actions()
        ]

    def _raw_actions(self):
        """AX's own action names, memoized -- they cannot change while alive.

        Memoized only once they have actually been *read*: `_action_names`
        answers None for a retryable failure (`_AX_TRANSIENT`), and caching
        that as "this element offers nothing" is the same mistake `_read`
        makes with a busy attribute read, with more to lose -- `click` chooses
        its route from this list, so a memoized `[]` takes the AXPress route
        away from a button that has one and leaves `click` refusing as though
        the element were not actionable at all.
        """
        if self._actions is None:
            self._actions = self._backend._action_names(self.node)
        return [] if self._actions is None else self._actions

    @property
    def pid(self):
        """The process this element belongs to.

        `AXUIElementGetPid`, which unlike at-spi's `pid` is always available: an
        AX element is addressed by process in the first place.
        """
        return self._backend._pid(self.node)

    @property
    def alive(self):
        """Whether the underlying widget still exists.

        A role read that succeeds, which is the cheapest question AX answers
        about an element. Measured: a dead element answers `-25202`
        (`kAXErrorInvalidUIElement`), and a process that will not be
        interviewed answers `-25204` (`kAXErrorCannotComplete`) -- the second is
        reported as not alive too, since nothing can be read through it either,
        and a caller holding a stale widget is better told so than told
        nothing.
        """
        err, _value = self._backend._copy(self.node, self._ax.kAXRoleAttribute)
        return err == 0

    def _press(self):
        """Perform `AXPress` where the element publishes it.

        False where it does not, and a raise where it does and AX refused --
        the distinction `click` is built on, since "there is no press to give"
        is a reason to try the toggle route and "the press was refused" is not.
        """
        if "AXPress" not in self._raw_actions():
            return False
        self._backend._perform(self.node, "AXPress")
        return True

    def _write(self, attribute, value, what):
        """Set an attribute, or raise a typed refusal naming what was attempted.

        `AXUIElementSetAttributeValue`, and the AXError it returns is the
        interesting part: `-25205` is "this element has no such attribute" and
        `-25204` is "the process would not answer". Both arrive as the typed
        error the other backends use, with the number in the message -- which is
        the half `CapabilityUnsupported` cannot know on its own.
        """
        err = self._backend._set(self.node, attribute, value)
        if err:
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                self._backend.name,
                f"could not {what}: AX answered {err}",
            )

    def click(self, via=None):
        """Act on the element directly -- no coordinates, no injection.

        Four routes, in the order AX offers them: `AXPress`, which is a
        button's own "I have been pressed"; a *toggling* write to
        `kAXValueAttribute` on a check box, switch or ticked menu item, which
        is what at-spi performs for the same roles; `kAXSelectedAttribute` on
        a row, tab or menu item, which is `select()` spelled as a click; and a
        *setting* write to `kAXValueAttribute` for the roles in
        `_AX_SELECT_BY_PRESS`, whose activation is their selection -- see the
        comment on that branch for the two widgets that need it and why
        toggling was wrong for both.

        A refusal from the route that applies is *not* fallen through -- the
        choice `uia.Element.click` makes, for the reason it gives there: an
        element can publish a press and be disabled, and turning "this button is
        disabled" into a click reported as successful is the one failure this
        package will not trade for a convenience.

        An element that publishes none of the three is clicked by coordinate
        instead, which is the step the refusal used to only advise: the element
        stays the locator, its rectangle is read fresh, and the pointer goes to
        the center of it. That is `click_by_pointer`, the same delegation
        `double_click` makes below -- and it is what a Mac needs for the widgets
        AX leaves actionless, a static text or a cell in a table. A *refusal* is
        still not one of those cases: this is for an element that published
        nothing, never for one that refused, so the rule above is untouched.

        An element that offers none of them and cannot be aimed at either --
        no session behind it, so no pointer to reach, or no rectangle --
        raises `ElementNotActionable`, the same typed answer the other two
        backends give, with this platform's reason in it rather than theirs.
        """
        route = resolve_click_route(self, via)
        if route == "pointer":
            require_click_route(self, "pointer")
            click_by_pointer(self, "clicked through the pointer (via='pointer')")
            return
        if route == "action":
            require_click_route(self, "action")
        if self._press():
            return
        if self.checkable and self.role not in _AX_SELECT_BY_PRESS:
            self._write(
                self._ax.kAXValueAttribute, not bool(self.checked), f"toggle {self!r}"
            )
            return
        if self.selectable:
            self.select()
            return
        if self.role in _AX_SELECT_BY_PRESS and self.checked is not None:
            # A value write that *selects*, not one that toggles. Two things
            # land here, and `not checked` was wrong for both:
            #
            # - a radio button with no `AXSelected` and no `AXPress`, where
            #   `select()` delegates to this method: clicking an already
            #   selected one wrote False and so *cleared* it, and nothing in
            #   a radio group is cleared by being chosen again.
            # - a tab publishing a writable `AXValue` and nothing else. Its
            #   raw role is `AXRadioButton`, so it used to be reported as
            #   RADIO_BUTTON and reach the toggle above; reading it in
            #   context as PAGE_TAB left it with no value route at all, so
            #   an action-only click raised instead of activating it.
            self._write(self._ax.kAXValueAttribute, True, f"select {self!r}")
            return
        if route == "action":
            raise ElementNotActionable(
                self.role,
                self.name,
                "Accessibility offers it no press action and it publishes "
                "nothing to toggle or select, and via='action' forbids the "
                "pointer fallback",
            )
        click_by_pointer(
            self,
            "Accessibility offers it no press action and it publishes nothing "
            "to toggle or select, so there is no accessible action to perform",
        )

    def focus(self):
        """Give the element keyboard focus.

        `kAXFocusedAttribute` written True, which AX accepts on anything that
        can take focus and answers with an error on anything that cannot -- a
        typed refusal naming what was attempted, like `uia.Element.focus`.
        """
        self._write(self._ax.kAXFocusedAttribute, True, f"focus {self!r}")

    def set_text(self, text):
        """Replace the element's text content, through `kAXValueAttribute`.

        Raises `CapabilityUnsupported` where the write is refused -- a read-only
        label, a document, a control that merely looks like a field -- because
        "there is no way in" is the useful part of that answer, where a bare
        AXError would leave the reader to work out which of the two it meant.
        """
        self._write(self._ax.kAXValueAttribute, text, f"replace the text of {self!r}")
        # Qt's multi-line field leaves the caret at the start, where a native
        # field leaves it at the end. The answer is not checked: the text did
        # land, and a field need not publish a selection. AX counts in UTF-16.
        end = len(text.encode("utf-16-le", "surrogatepass")) // 2
        self._backend._set(
            self.node,
            self._ax.kAXSelectedTextRangeAttribute,
            self._ax.AXValueCreate(self._ax.kAXValueCFRangeType, (end, 0)),
        )

    def do_action(self, name):
        """Perform a named accessible action, such as "click" or "activate".

        The names are what `actions` publishes, plus the AX spelling of the same
        action and at-spi's `activate`/`press` for a click, which is the
        leniency `uia.Element.do_action` shows and for the same reason: a script
        written against the Linux backend has to keep working here. An unknown
        name raises ValueError listing what this element does offer, which is
        what `press_key` does with an unknown key and is far more useful than
        doing nothing. A real action this element does not publish raises
        `ElementNotActionable`, so a caller can tell "typo" from "this widget
        cannot".

        The element's own list is consulted first, under the spelling
        `actions` publishes it in. An action this module has no name for is
        published through `_camel_words` -- a scroll area's
        `AXScrollLeftByPage` reads back `scroll left by page` -- and the
        tables `_ax_action` resolves through cannot turn those words back
        into the AX name, so every such action was listed by `actions` and
        refused here as "not an action this backend performs". Measured on
        a native scroll area: all four of its paging actions. Whatever
        `actions` reads back is performed by exactly that spelling.
        """
        action = next(
            (
                raw
                for raw in self._raw_actions()
                if (_AX_ACTIONS.get(raw) or _camel_words(raw)) == name
            ),
            None,
        ) or _ax_action(name)
        if action is None:
            raise ValueError(
                f"{name!r} is not an action this backend performs; {self.role} "
                f"{self.name!r} offers {', '.join(self.actions) or 'none'}"
            )
        if action not in self._raw_actions():
            raise ElementNotActionable(
                self.role,
                self.name,
                f"it publishes no {action} action; it offers "
                f"{', '.join(self.actions) or 'no actions at all'}",
            )
        self._backend._perform(self.node, action)

    def select(self):
        """Select this element, for a list item, tab, or menu entry.

        `kAXSelectedAttribute` where the element publishes one. Where it does
        not, and the element is one of the roles whose *activation is* its
        selection, `AXPress` instead -- because pressing a tab is how a tab
        gets selected, and refusing would be refusing the only route the
        platform offers.

        That second path is why a Mac can replay a recorded tab or row click at
        all. Measured on a Qt tab: AX publishes no `kAXSelectedAttribute` for
        one, so `selectable` is False and the write above has nothing to write
        to, while `AXPress` selects it exactly as a person clicking would. A Qt
        list row is worse again -- an `AXRow` whose only action is `AXRaise`,
        no press and no selection -- and `click()` is what knows to end up at
        the pointer for an element AX left actionless, which is how a person
        selects that row too.

        Delegating to `click()` rather than reimplementing a press is the
        point: it already tries `AXPress`, then a value write, then the
        selected write, then the rectangle, and it refuses rather than falls
        through when a route it *found* says no. The roles are restricted to
        `_AX_SELECT_BY_PRESS` rather than allowed for anything, because
        clicking is not selecting in general -- clicking a push button
        activates it, and silently turning a refused `select()` into a click
        on one would be the kind of agreement-by-accident this backend exists
        to avoid.

        Still a typed refusal where neither route exists, for the same reason
        `set_text` refuses: a caller who asked for a selection and got nothing
        has no way to tell that apart from a selection that happened.
        """
        if self.selectable:
            self._write(self._ax.kAXSelectedAttribute, True, f"select {self!r}")
            return
        if self.role in _AX_SELECT_BY_PRESS:
            self.click()
            return
        raise CapabilityUnsupported(
            Capability.ELEMENT_ACTION,
            self._backend.name,
            f"{self!r} publishes no selection, so it cannot be selected",
        )

    def expand(self):
        """Open this tree item or similar disclosure control.

        A no-op where `expanded` already reads True: AX's disclosure state is
        written rather than toggled, so the check is about the two backends
        agreeing on this idempotence rather than about a write that would flip.
        `uia.Element.expand` keeps the same check for the other reason that
        applies to a provider with a real Expand method.
        """
        if self.expanded is True:
            return
        if self.expandable:
            self._write(self._ax.kAXExpandedAttribute, True, f"expand {self!r}")
            return
        raise ElementNotActionable(
            self.role,
            self.name,
            f"{self!r} publishes no kAXExpandedAttribute, so it cannot be expanded",
        )

    def collapse(self):
        """Close this tree item or similar disclosure control. See `expand`."""
        if self.expanded is False:
            return
        if self.expandable:
            self._write(self._ax.kAXExpandedAttribute, False, f"collapse {self!r}")
            return
        raise ElementNotActionable(
            self.role,
            self.name,
            f"{self!r} publishes no kAXExpandedAttribute, so it cannot be collapsed",
        )

    def choose(self, option):
        """Pick `option` from this dropdown by its visible text.

        AX has no value setter for a popup button the way dogtail's `combovalue`
        is on Linux, so this is the two real steps: press the control, because a
        popup's list usually does not exist in the tree until it opens, then find
        the item and select or click it. The press is allowed to fail silently --
        a popup button that is already open treats a second press as the close it
        looks like -- which is the one place a refusal is deliberately not
        propagated, because the alternative is a script that cannot choose
        anything at all.

        The item is looked for among this element's own descendants and then
        under the desktop root, in that order, because AX puts it in different
        places depending on the application: a native popup keeps its menu inside
        the control's own tree, and a menu opened by a press is a sibling of the
        whole window's subtree in some applications. Whatever is found is
        pressed where it offers a press, and selected only where a selection is
        all it publishes. Raises ElementNotFound naming the option when neither
        place has it.

        That order is a measurement. It was the other way round -- select
        wherever `kAXSelectedAttribute` is published -- on the reasoning that
        a menu entry "usually" offers only a press. A native `NSPopUpButton`'s
        entries publish both (`AXPress`, `AXPick` and a writable selection),
        and on a menu the selection is the highlight: the write succeeded,
        the entry lit up, the menu stayed open and the control kept its old
        value, so this returned normally having chosen nothing. `AXPress` on
        the same entry changed the value and closed the menu.
        """
        with contextlib.suppress(CapabilityUnsupported):
            self._press()
        for container in (self, self._backend.root_element()):
            # Any of the menu-item roles -- see Role.MENU_ITEM_ROLES. AX menu
            # entries keep the plain role (the mark char is state, measured),
            # so the widening costs nothing here and keeps the backends one
            # contract.
            for role in (Role.MENU_ITEM_ROLES, Role.LIST_ITEM):
                candidate = container.child(role=role, name=option)
                if candidate is None:
                    continue
                if candidate.selectable and not candidate._offers_press():
                    candidate.select()
                else:
                    candidate.click()
                return
        raise ElementNotFound(
            f"no list item or menu item named {option!r} is in {self!r} or "
            "anywhere on the desktop"
        )

    def _offers_press(self):
        """Whether AX lists a press among this element's own actions."""
        return "AXPress" in self._raw_actions()

    def child(self, role=None, name=None):
        """Return the first descendant matching role and/or name, or None."""
        matches = self.find(role=role, name=name)
        return matches[0] if matches else None

    def is_ancestor_of(self, other):
        """Whether `other` sits somewhere inside this element.

        Walked upwards comparing elements at each step rather than descending:
        the question is about one path, and descending would visit the whole
        tree to answer it. Bounded by `_MAX_DEPTH`, so a tree that reports a
        cycle cannot make this spin. The comparison is CoreFoundation's own
        equality through `_same`, because two references to one element are
        different Python objects as often as not.
        False for the synthetic desktop root, which has no `node` to walk up
        to: nothing here is its ancestor, since it has no AX parent at all.
        """
        if isinstance(other, _Desktop):
            return False
        node = other.node
        for _ in range(_MAX_DEPTH):
            node = self._backend._parent(node)
            if node is None:
                return False
            if self._backend._same(node, self.node):
                return True
        return False


_DESKTOP_ROLE = "desktop frame"
"""The role the synthetic root reports.

A real at-spi role name with no `Role` constant beside it, the same situation
`uia.py` describes in `_ATSPI_NAMES_WITHOUT_CONSTANTS`: nothing in this package
could produce it until a Mac needed a root to search from.
"""


def _scale(quartz, display, pixels, points) -> float:
    """DPI divided by 96 for one display, which is what `base.Screen` documents.

    From the display's physical size, and deliberately *not* from the backing
    scale factor: a Retina Mac's factor of 2.0 says nothing about DPI, where
    `scale` is a stated convention of this interface. A display that reports no
    physical size -- a virtual one, which is what the live machine has -- falls
    back to the pixel-per-point ratio: 1.0 at 1x, and the honest 2.0 at 2x, which
    is the answer the DPI route gives for a typical Retina panel too.
    """
    try:
        millimetres = float(quartz.CGDisplayScreenSize(display).width)
    except Exception:  # noqa: BLE001 - a display with no physical size
        millimetres = 0.0
    if millimetres > 0:
        return round(pixels[0] / (millimetres / 25.4) / 96.0, 3)
    return round(pixels[0] / (float(points[0]) or 1.0), 3)


class _Desktop:
    """The root of a Mac's accessible tree: every application, and nothing else.

    A Mac has no single AX element spanning the desktop, which is measured rather
    than assumed: on macOS 26.7 the system-wide element publishes exactly four
    attributes -- `AXFocusedApplication`, `AXFocusedUIElement`, `AXRole` and
    `AXRoleDescription` -- and answers `kAXChildrenAttribute` with `-25205`
    (`kAXErrorAttributeUnsupported`). It is a hit-testing and focus-reporting
    element, not a tree. Each application is its own tree, rooted at
    `AXUIElementCreateApplication(pid)`.

    So the element a caller searches from is this: a synthetic root whose children
    are the applications the backend found, whose role is at-spi's
    `desktop frame`, and which refuses every *action*. There is nothing behind it
    to act on, and a `click()` that silently did nothing would be worse than a
    refusal -- the argument `atspi.Element.click` makes about an element offering
    no action.

    It carries the session like any other element, so
    `gui.root_element().child(...)` double-clicks the way an element the session
    found does. `find` and `child` therefore delegate to the backend, which is the
    only object that can walk from here.
    """

    __slots__ = ("_backend", "_session")

    def __init__(self, backend, session=None):
        """Wrap the backend this root belongs to, and the session above it."""
        self._backend = backend
        self._session = session

    def _bind_session(self, session):
        """Record which Session handed this element out. See `Element`."""
        self._session = session

    def _refuse(self, what):
        """The typed refusal every action here raises."""
        return CapabilityUnsupported(
            Capability.ELEMENT_ACTION,
            self._backend.name,
            f"the desktop root is not a widget, so it cannot {what}",
        )

    @property
    def name(self):
        """The empty string: a desktop has no accessible name."""
        return ""

    @property
    def role(self):
        """`desktop frame`, the at-spi role for exactly this element."""
        return _DESKTOP_ROLE

    @property
    def parent(self):
        """None: this is the root."""
        return None

    @property
    def children(self):
        """One element per application, front-most first."""
        return self._backend._applications()

    @property
    def visible(self):
        """True: the desktop is what everything else is visible in."""
        return True

    @property
    def enabled(self):
        """True, which is the only answer that would not be misleading."""
        return True

    @property
    def description(self):
        """The empty string, for the same reason as `name`."""
        return ""

    @property
    def text(self):
        """None: there is no text here to read."""
        return None

    @property
    def value(self):
        """None: there is no number here to read."""
        return None

    @property
    def checked(self):
        """None: there is nothing here to be checked."""
        return None

    @property
    def checkable(self):
        """False: the desktop is not a toggle."""
        return False

    @property
    def selected(self):
        """None: there is nothing here to be selected."""
        return None

    @property
    def selectable(self):
        """False: nothing here can be selected."""
        return False

    @property
    def expanded(self):
        """None: nothing here can be expanded."""
        return None

    @property
    def expandable(self):
        """False: nothing here can be expanded."""
        return False

    @property
    def focused(self):
        """False: a desktop cannot hold keyboard focus."""
        return False

    @property
    def actions(self):
        """Empty: this element offers none."""
        return []

    @property
    def pid(self):
        """None: no single process owns a desktop."""
        return None

    @property
    def alive(self):
        """True: this element is the backend, which holds the reference."""
        return True

    def click(self, via=None):
        """Refuse: there is no such action on a desktop.

        `via` is accepted and ignored, because the refusal is the same
        whichever route was asked for and the protocol declares the
        parameter: `Element.click(via=...)` is a call a caller is entitled to
        make, and omitting it here raised `TypeError` instead -- which the
        `except CapabilityUnsupported` a caller uses to fall back cannot
        catch. The route cannot change the answer: there is nothing behind
        this element to click by either of them.
        """
        raise self._refuse("be clicked")

    def double_click(self, via=None):
        """Refuse: there is no such action on a desktop. See `click` for `via`."""
        raise self._refuse("be double-clicked")

    def focus(self):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse("take focus")

    def set_text(self, text):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse("have its text set")

    def do_action(self, name):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse(f"perform {name!r}")

    def select(self):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse("be selected")

    def expand(self):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse("be expanded")

    def collapse(self):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse("be collapsed")

    def choose(self, option):
        """Refuse: there is no such action on a desktop."""
        raise self._refuse(f"choose {option!r}")

    def options(self):
        """Empty: a desktop presents no choices."""
        return []

    def find(self, role=None, name=None):
        """Search every application's tree. See `Element.find`."""
        return self._backend.find_elements(role=role, name=name, within=self)

    def child(self, role=None, name=None):
        """Return the first descendant matching role and/or name, or None."""
        matches = self.find(role=role, name=name)
        return matches[0] if matches else None

    def is_ancestor_of(self, other):
        """True for anything else: every application in the tree hangs here.

        Worth being plain about rather than walking: the applications are this
        element's own children by construction, and a Mac gives no parent link
        from an application element back to a desktop that does not exist as an
        AX element in the first place.
        """
        return other is not self

    def __repr__(self):
        """The role and name, which is how an element is written in a script."""
        return f"Element({self.role!r}, {self.name!r})"


_UNGATED = frozenset(
    {
        Capability.WINDOW_LIST,
        Capability.WINDOW_STATE,
        Capability.WINDOW_GEOMETRY,
        Capability.WINDOW_ACTIVATE,
        Capability.WINDOW_PID,
        Capability.WINDOW_AT_POINT,
        Capability.SCREEN_INFO,
        Capability.POINTER_QUERY,
    }
)
"""What this backend can serve on a Mac with no grant at all.

CoreGraphics answers every one of them and Accessibility gates none: the window
server's list carries the windows, their owners, their pids, their rectangles and
whether they are on screen; the display list carries the screens; and
`CGEventGetLocation` reads the pointer, which ADR 004 §1 marks "no grant at all".
Activation is here for a different reason -- it goes through AppKit's
`NSRunningApplication` rather than through AX. Whole-screen capture and image search
are absent because `capture.py` and `imagesearch.py` already own those capabilities,
and the clipboard because `clipboard.py` owns `pbpaste`/`pbcopy`. Per-window capture
is *not* here either, and is not grant-free when it does arrive: it is
`_WINDOW_CAPTURE` below, which Screen Recording gates.
"""

_AX_ONLY = frozenset(
    {
        Capability.ELEMENT_TREE,
        Capability.ELEMENT_ACTION,
        Capability.ELEMENT_GEOMETRY,
        Capability.WINDOW_PLACEMENT,
        Capability.WINDOW_RESIZE,
        Capability.WINDOW_MINIMIZE,
        Capability.WINDOW_CLOSE,
    }
)
"""What the Accessibility grant buys, and exactly what it gates.

The three element capabilities and the four AX-backed window writes, and nothing
else -- ADR 004 §6's rule of withdrawing what Accessibility actually gates and no
more (close is a write too: it presses the window's own AX close button).
`WINDOW_ACTIVATE` is deliberately not among them even though `AXRaise` can
serve it, because the AppKit route needs no grant: the set describes what the
backend can *do*, not what its most capable route needs.
"""

_WINDOW_CAPTURE = frozenset({Capability.WINDOW_CAPTURE})
"""The one capture route this backend owns, and the only set here that is neither
grant-free nor Accessibility's.

`screencapture -l <window number>` is ADR 004 §1's native per-window route, and it
needs the Screen Recording grant, so it is not `_UNGATED`. It is not `_AX_ONLY`
either: Accessibility buys none of it, and a Mac with AX denied and Screen
Recording granted captures windows perfectly well. So it is its own set, declared
whether or not the grant is in place and checked at the call -- `PermissionRequired`
before the tool is spawned, which is what tells a reader *which* grant to give and
to which binary, where a withheld capability could only have said the window could
not be captured. `capture.py` treats the whole-screen `screencapture` route the same
way, so `supports(WINDOW_CAPTURE)` on a Mac means "there is a route here", not "it
works without a grant"; `Environment.has_screen_recording` is the grant's own answer
and `capture_window_id` is where the refusal happens.

The reason it is declared *here* rather than in `capture.py`, which owns the argv
and the gate: a `Window`'s handle is backend-private, and a composite hands one back
only to the member that issued it -- see `CompositeBackend._issuer` -- so the
provider of `WINDOW_CAPTURE` on a Mac has to be the backend that lists the windows.
That is this one, and `capture_window_id` is what it calls with the number.
"""


class MacosBackend(GUIBackend):
    """Accessibility on macOS: elements and windows, joined to CoreGraphics.

    Registered at 90, in the read-only band beside `atspi` and `uia`: the elements
    it hands out are acted on through Accessibility itself, with no coordinates
    and no injected input, so it needs neither the geometry nor the input
    permission the lower bands are about. It is also the one backend on a Mac that
    serves the `WINDOW_*` family, for the reason ADR 004 gives: AX is the only
    route to a Mac window's identity and placement, and the window server's list
    underneath needs no grant at all.

    One capability here is not in that band's spirit and is worth naming: this is
    the provider of `WINDOW_CAPTURE` on a Mac, because it is what issues the
    window numbers a per-window grab is addressed by. The pixels come from
    `screencapture -l` -- `capture.py`'s argv and gate -- and Screen Recording is
    what that route needs; see `_WINDOW_CAPTURE` and `capture` below.

    Construction never prompts unless a caller says so:
    `connect(backend="macos", backend_options={"request": True})` is the caller
    asking. That is what keeps this backend in automatic composition -- a plain
    `connect()` on a Mac has to get elements -- and `macquartz` follows the
    same rule.
    """

    name = "macos"

    _SNAPSHOT_SECONDS = 0.25
    """How long one window-server enumeration keeps answering join questions.

    `CGWindowListCopyWindowInfo` is a full enumeration -- fifty entries with a
    bounds dictionary each on the live machine -- and `visible` asks a join
    question for every element a search walks past, so without this a twenty-node
    walk pays twenty enumerations. A quarter of a second is short enough that no
    window has moved far, and long enough that one search is one round trip.
    """

    _WRITE_SETTLE = 0.5
    """How long `_write_frame` waits for the window server to report a write.

    An AX position or size write returns once the application has applied it,
    and AX reads the new frame back at once -- CoreGraphics does not. Measured
    on Sequoia 15.8 over ten alternating moves of a TextEdit window: right
    after the write returned, the window server's rectangle still held the
    *old* position in eight rounds of ten, and agreed with AX 10-49ms later.
    Two things go wrong in that gap. `geometry()` read straight after
    `move_window()` answers the rectangle the move was meant to leave behind;
    and a second write -- `resize_window()` right after `move_window()`, the
    ordinary way to place a window -- is refused with "no AX window matches
    its handle", because the join matches the fresh CoreGraphics rectangle
    against AX frames that have all moved on. Ten times the worst measurement,
    and a wait that ends the moment the two agree, so the common case costs one
    or two enumerations.
    """

    _WRITE_POLL = 0.01
    """How often `_await_window_server` re-reads while the two sides disagree."""

    def __init__(self, environment=None, request=False):
        """Reach the frameworks, note the grant, and offer to ask for it.

        `request` is the whole of ADR 004 §4's split here. The constructor
        *preflights* -- `_macapi.accessibility_trusted`, which is `ctypes` and
        needs no binding -- and calls the prompting form only when a caller asked
        for it by name. A backend built without the grant is a valid backend: it
        declares `_UNGATED` and answers element searches with an empty tree, which
        is why `_darwin_notes` names the grant rather than leaving a caller to
        infer it.

        `_connection` is what can raise, and it raises `BackendUnavailable` with
        the specific reason -- no binding, or one older than the functions this
        module calls. Automatic composition folds that into "not this session"; a
        caller who named `macos` gets it verbatim. See `register`'s docstring.
        """
        self._ax, self._quartz = _connection()
        self.environment = environment
        self.requested = bool(request)
        self._snapshots = {}
        """Window-server enumerations by kind -- see `_snapshot_or`."""
        self._secure_words = _secure_description()
        """How a password field describes itself -- see `Element._subrole`."""
        self._trusted = bool(_macapi.accessibility_trusted())
        if self.requested and not self._trusted:
            self._trusted = bool(request_accessibility())

    @property
    def trusted(self) -> bool:
        """Whether Accessibility is granted to this process, as it was read.

        Public because it is worth asking directly: the capability set is computed
        from it, and "the elements are empty" and "the grant is missing" look
        identical from a search's side otherwise. Read once, at construction -- a
        grant made while a long test runs is picked up by connecting again, which
        is also what rebuilds the capability set.
        """
        return self._trusted

    @property
    def capabilities(self):
        """`_UNGATED`, plus `_AX_ONLY` where the grant is in place.

        A property rather than a class constant, which is where this backend
        differs from every other in the package: the set depends on a permission,
        so it is computed from what was measured at construction. ADR 004 §6 is
        the whole argument for why the ungated half is what it is, and why
        withdrawing more -- or less -- would misreport the machine.

        `_WINDOW_CAPTURE` is in the set either way, and that is not an oversight:
        it is gated by Screen Recording rather than by Accessibility, so the AX
        grant has nothing to say about it. It is checked at the call instead --
        see that set's own docstring.
        """
        if self._trusted:
            return CapabilitySet(_UNGATED | _AX_ONLY | _WINDOW_CAPTURE)
        return CapabilitySet(_UNGATED | _WINDOW_CAPTURE)

    def screens(self):
        """One `Screen` per active display, in the display list's order.

        `CGGetActiveDisplayList` for the list, `CGDisplayBounds` for each
        rectangle and `CGDisplayPixelsWide`/`High` for the pixel dimensions.
        Measured on the live machine: one display, bounds 0, 0, 1280x800, pixels
        1280x800 -- the same rectangle AX and CoreGraphics report for the windows on
        it -- and `scale` came out **0.75**, because that display reports a physical
        size that works out to 72 DPI. Below 1.0 is the convention answering honestly
        rather than a defect: `base.Screen` defines scale as DPI/96, and a 72 DPI
        virtual display is below 96. `_scale` has the arithmetic and the reason this
        is not the backing scale factor.

        The names are synthesized, and it is worth saying so: CoreGraphics
        enumerates displays by id and names none of them, so the main display is
        `"main"` and the rest are `"display1"`, `"display2"`, ... A caller who
        needs a real name is looking for something this API does not have.

        **There is no count-only call, and this method used to call one.**
        `CGGetActiveDisplayCount` is not a CoreGraphics function -- the real
        family is `CGGetActiveDisplayList`/`CGGetOnlineDisplayList`, which
        answer a count *and* a list -- so this raised `AttributeError: Quartz
        has no attribute 'CGGetActiveDisplayCount'` on the first real Mac it
        ran on (macOS 26.7, 2026-09-26), while the fake in
        `tests/test_macos_backend.py` happily provided the invented name and
        `test_screens_come_back_in_the_display_lists_order` passed. ADR 004's
        note about `kAXActionNamesAttribute` is the same lesson one layer down:
        a fake that answers what the real module does not have is worse than no
        fake, because it converts a live failure into a green CI run. The list
        is now asked for directly, with the size CoreGraphics wants a maximum
        for, and `test_no_quartz_entry_point_is_invented` is what keeps the
        next name honest.
        """
        self.require(Capability.SCREEN_INFO)
        err, displays, count = self._quartz.CGGetActiveDisplayList(
            _MAX_ACTIVE_DISPLAYS, None, None
        )
        if err or not count:
            return []
        screens = []
        for index, display in enumerate(list(displays)[:count]):
            bounds = self._quartz.CGDisplayBounds(display)
            pixels = (
                float(self._quartz.CGDisplayPixelsWide(display)),
                float(self._quartz.CGDisplayPixelsHigh(display)),
            )
            points = (bounds.size.width, bounds.size.height)
            main = bool(self._quartz.CGDisplayIsMain(display))
            screens.append(
                Screen(
                    index,
                    int(pixels[0]),
                    int(pixels[1]),
                    _scale(self._quartz, display, pixels, points),
                    "main" if main else f"display{index}",
                )
            )
        return screens

    @property
    def desktop_region_spans_desktop(self):
        """Whether the main display is the whole desktop: one active display.

        See `GUIBackend.desktop_region_spans_desktop`. `desktop_region`
        below answers the main display -- the `screencapture` contract it
        exists for -- so it spans the pointer's space only while that is
        the only display. Counted live rather than cached, because
        displays come and go mid-session. False on any failure to count:
        an unreadable answer must widen the guard that asks (it steps
        aside), never let a main-display bound refuse a real
        second-display aim.
        """
        try:
            err, _displays, count = self._quartz.CGGetActiveDisplayList(
                _MAX_ACTIVE_DISPLAYS, None, None
            )
        except Exception:  # noqa: BLE001 - "cannot count" must widen the guard, not crash it
            return False
        if err or not count:
            return False
        return count == 1

    def desktop_region(self):
        """The main display in points: what `screencapture` with no region writes.

        See `GUIBackend.desktop_region`. The tool captures the main display
        only, in *device pixels* -- two per point on a Retina panel -- so its
        image is this rectangle at whatever scale the display runs. None where
        no display answers, which leaves the identity reading in place.
        """
        err, displays, count = self._quartz.CGGetActiveDisplayList(
            _MAX_ACTIVE_DISPLAYS, None, None
        )
        if err or not count:
            return None
        for display in list(displays)[:count]:
            if self._quartz.CGDisplayIsMain(display):
                bounds = self._quartz.CGDisplayBounds(display)
                return (
                    round(bounds.origin.x),
                    round(bounds.origin.y),
                    round(bounds.size.width),
                    round(bounds.size.height),
                )
        return None

    def pointer_position(self):
        """The pointer's location in global display space, which needs no grant.

        The same two calls `macquartz.pointer_position` makes, spelled here rather
        than imported, because that backend may be absent or its grant withheld:
        without this, `gui.pointer_position()` would raise on a Mac although
        reading the position needs no grant. ADR 004 §6 assigns it
        to this backend -- and the coordinates are the ones `CGEventPost` accepts,
        so a position read here can be handed straight back to a move.
        """
        self.require(Capability.POINTER_QUERY)
        point = self._quartz.CGEventGetLocation(self._quartz.CGEventCreate(None))
        return int(point.x), int(point.y)

    def _onscreen(self):
        """The window server's on-screen list, cached for `_SNAPSHOT_SECONDS`.

        `kCGWindowListOptionOnScreenOnly`, and the reason it is this list rather
        than the full one that answers ordering questions: this one is ordered
        *front to back*, which the full enumeration does not preserve. Measured on
        the live machine -- in the all-windows list Terminal's window sat behind
        four TextEdit windows, and in the on-screen list it was in front of them,
        which is what the desktop actually showed. So `windows`, `active_window`
        and `window_at` read this list, and only lookups by window number fall back
        to `_all`.
        """
        return self._snapshot_or("onscreen")

    def _snapshot_or(self, which):
        """One cached enumeration, refreshed when it is older than the deadline.

        Each entry carries its own timestamp, and that is not bookkeeping:
        one clock shared by two caches would let a refresh of one extend the
        other's deadline, which shows up as a window list a quarter of a
        second staler than it claims to be.

        One dict rather than the four stringly-built attributes this used to
        write through getattr/setattr -- `_forget_windows` had to hard-code
        every name, fifty lines away, so a third enumeration kind (or a
        rename) that missed its reset list would leave that cache alive
        across a window write: exactly the stale-join failure
        `_forget_windows` documents as measured. `clear()` cannot miss one.
        """
        now = time.monotonic()
        cached = self._snapshots.get(which)
        if cached is not None and now - cached[1] < self._SNAPSHOT_SECONDS:
            return cached[0]
        option = (
            self._quartz.kCGWindowListOptionOnScreenOnly
            if which == "onscreen"
            else self._quartz.kCGWindowListOptionAll
        ) | self._quartz.kCGWindowListExcludeDesktopElements
        entries = list(
            self._quartz.CGWindowListCopyWindowInfo(
                option, self._quartz.kCGNullWindowID
            )
            or []
        )
        self._snapshots[which] = (entries, now)
        return entries

    def _all(self):
        """Every window the server knows, cached -- the lookup list.

        Separate from `_onscreen` because the two answer different questions, and
        only this one still lists a window the user has minimized: measured, a
        minimized window keeps its entry here and loses the on-screen field.
        Enumerated only when a handle is not in the on-screen list, so the common
        path pays for one enumeration rather than two.
        """
        return self._snapshot_or("all")

    def _forget_windows(self):
        """Drop the cached enumerations, after a call that changes the desktop.

        The whole point of a write is that the previous answer is now wrong: the
        join resolves an AX window by matching frames, so a cached CoreGraphics
        rectangle that predates a move is a lookup that cannot find the window it was
        just moved out from under. Measured, and how this was found: the second write
        of a move-then-resize round trip failed with "no AX window matches its
        handle" for exactly this reason. Dropping both lists costs one enumeration
        per write, which is a price a caller who has just moved a window can afford.
        """
        self._snapshots.clear()

    def _entry_for(self, handle):
        """The window server's entry for one window number, or None.

        On-screen first -- already in hand for anything a caller has just listed --
        and then the full list, which is what keeps `geometry` and
        `is_window_viewable` answering about a window the user has since minimized
        rather than reporting it gone.
        """
        for entry in self._onscreen():
            if entry.get("kCGWindowNumber") == handle:
                return entry
        for entry in self._all():
            if entry.get("kCGWindowNumber") == handle:
                return entry
        return None

    def _pids(self):
        """Every process with a window, front-most first, deduplicated.

        `_applications`' question -- "which processes have an AX tree to
        search" rather than "what can be seen" -- and its only caller.
        Answering it from the on-screen list alone would leave an
        application whose windows are all closed or minimized unsearchable,
        which is not a Mac's behavior, so both enumerations are read.

        **Both lists, in that order, rather than the all-windows list
        alone.** The order here is load-bearing -- `_Desktop.children`
        promises front-most first and `find_elements` walks breadth first
        *so that* a front-most application's shallow elements beat a
        background one's deep ones -- and the all-windows enumeration is
        precisely the one `_onscreen` measured as not front to back:
        Terminal's window sat behind four TextEdit windows there while the
        desktop showed it in front. Read from it alone, the tie-break ran
        backwards. So the on-screen list goes first, which is the list whose
        ordering is trustworthy, and the all-windows list then contributes
        only the processes it adds -- the minimized and closed-window
        applications that are the whole reason for asking it. The dedup is
        what makes that a union rather than a concatenation, and it is why
        TextEdit's four windows are one application either way.

        An `everything=False` flag selecting the on-screen list alone used
        to sit here and was never passed by anything -- the one caller has
        always wanted both -- so the branch is gone rather than left as an
        unreachable second behavior. `_titles` is the method that *does*
        read on-screen pids, and deliberately not through this one: the
        title map reads them out of the very snapshot it will be joined
        against, so the applications read and the rectangles counted cannot
        come from two different listings.

        Cost: the cheap cached enumeration as well as the expensive one.
        `_onscreen` is the list in hand on almost every path through this
        backend, so in practice that is a cache read.
        """
        seen = []
        for entries in (self._onscreen(), self._all()):
            for entry in entries:
                pid = entry.get("kCGWindowOwnerPID")
                if pid is not None and pid not in seen:
                    seen.append(pid)
        return seen

    @staticmethod
    def _bounds(entry):
        """An entry's `(x, y, width, height)` as four ints, or None.

        Rounded rather than truncated, and ints rather than floats, because this
        is the same coordinate space `move_window` writes back and a caller
        comparing `geometry()` with what it asked for should see the same numbers:
        AX and CoreGraphics both report whole points for a window in practice.
        """
        bounds = entry.get("kCGWindowBounds") if entry else None
        if not bounds:
            return None
        return (
            round(bounds.get("X", 0.0)),
            round(bounds.get("Y", 0.0)),
            round(bounds.get("Width", 0.0)),
            round(bounds.get("Height", 0.0)),
        )

    @staticmethod
    def _visible_entry(entry):
        """Whether one window-server entry is a window a person can see.

        Two fields, and both are needed -- which is the measurement that decides
        this backend's whole window story. Measured on macOS 26.7:

        - `kCGWindowListOptionAll` names 50 windows, 36 of them at layer 0, and 21
          of those layer-0 entries are helper surfaces with no AX counterpart: 1280
          x 30 strips shaped like menu bars, 64 x 64 cursor views, 14 x 14 widget
          views, a 500 x 500 `loginwindow`. Layer alone over-reports.
        - Fifteen entries carry `kCGWindowIsOnscreen` at all, and the on-screen
          ones include the Dock (layer 20), the Control Center widgets (layer 25)
          and the menu bar (layer 24). On-screen alone over-reports too.
        - The pair is exact: the layer-0 entries that are also on screen are
          precisely the six windows a person could see -- Terminal, TextEdit's
          four, and a first-run installer panel.

        Layer 8 (`NSModalPanelWindowLevel`) is let through too, confirmed live
        against a real, on-screen, user-interactive window the original
        measurement above did not happen to include: a Qt `QFileDialog` opened
        app-modal reports `kCGWindowLayer=8`, `kCGWindowIsOnscreen=True`, and a
        real AX counterpart -- genuinely visible and genuinely a window, just
        not at layer 0 the way an ordinary top-level one is. `windows()`
        missing it meant a driver script waiting for "a new window after this
        click" never saw a dialog that was plainly on screen. Layer 8 names a
        specific, documented NSWindow level for exactly this kind of panel
        (modal dialogs, print/color/font pickers), not a grab-bag the way plain
        "any nonzero layer" would be -- the junk layers measured above (20, 24,
        25, and 0's own helper surfaces) are each their own specific thing, and
        none of them is 8.
        """
        if not bool(entry.get("kCGWindowIsOnscreen")):
            return False
        return MacosBackend._window_like(entry)

    @staticmethod
    def _window_like(entry):
        """Whether an entry is at a window's layer, on screen or not.

        `_visible_entry` without the on-screen half, for the one question
        that is not about what a person can see: whether a *minimized*
        window of the same process sits on the rectangle a write is about
        to be aimed at (`_twinned`). A minimized window keeps its entry and
        its bounds and stays in `kAXWindowsAttribute`, so it is a genuine
        candidate for the join even though nothing is showing. The layer
        pair is what keeps the menu-bar strips and cursor views -- the
        layer-0 helper surfaces `_visible_entry` measures -- out of that
        count.
        """
        return entry.get("kCGWindowLayer") in (0, 8)

    def _window_from(self, entry, titles):
        """A `Window` for one window-server entry, enriched from `titles`.

        `titles` is passed in rather than computed here so that one enumeration of
        the window server is one AX read per application rather than one per
        window -- see `_titles`.
        """
        pid = entry.get("kCGWindowOwnerPID")
        return Window(
            entry.get("kCGWindowNumber"),
            self,
            title=titles.get((pid, self._bounds(entry)), "")
            or (entry.get("kCGWindowName") or ""),
            app_id=entry.get("kCGWindowOwnerName") or "",
            pid=pid,
        )

    def _titles(self, entries):
        """`{(pid, (x, y, w, h)): title}` from Accessibility, or empty ungranted.

        `entries` is the window-server listing this map will be joined
        against -- the caller's own snapshot, passed in rather than taken
        again here. The two have to be the same listing: the enumerations
        are cached for `_SNAPSHOT_SECONDS` and the AX reads below can
        outlast that, so a map built against a fresher snapshot than the
        one `windows()` goes on to build from could count a rectangle once
        while the result holds two entries at it -- and the title would
        name the wrong one of them, which is the whole thing the count
        prevents.

        The enrichment half of the join, and the half that costs: one
        `kAXWindowsAttribute` read per process the window server names. Computed
        once per listing -- one read per application rather than one per window --
        and not remembered across listings, because a title is cheap enough to
        re-read and a cache would be one more thing that can describe a window
        that has since closed.

        Read only where the grant is in place, so an ungranted Mac pays nothing and
        reports empty titles. That is the honest answer rather than a placeholder:
        it is CoreGraphics that is withholding them and AX that hands them back --
        measured, one of fifteen on-screen entries had a non-empty
        `kCGWindowName`, and it was a Window Server one, while TextEdit's four
        windows answered `live_doc4.txt` and its siblings here.

        The key is the rectangle, which is the only join there is and not an
        identity: two of one process's windows at one frame cannot be told
        apart here any more than `_ax_window_match` can tell them apart for a
        write. The last AX window enumerated used to name both -- measured on
        Sequoia 15.8 with two TextEdit documents moved onto each other, where
        `active_window()` answered the front one's handle under the *rear*
        one's title. A rectangle that two or more of a process's AX windows
        report is now left out of the map altogether, titled or not, so
        `_window_from` falls back to `kCGWindowName` for each entry: right per
        window where the Screen Recording grant supplies it, empty otherwise,
        and never the neighbor's. Handles were always right; a title is now
        either right or absent, which is the promise `windows` makes.

        Dropped on the *window server's* side too, and for the same reason
        read the other way round: a key two visible entries share is one
        `_window_from` would hand the same title to twice, whatever AX said
        about it. The AX check above cannot stand in for this one, because
        it only sees the windows AX could place -- a process with two
        windows at one rectangle, one of whose AX frames will not read,
        leaves a key AX thinks is unique and the server knows is not, and
        the readable window's title then named them both. Counted over the
        same filter `windows` lists by, so a helper surface or a menu-bar
        strip behind a window does not cost it its title.
        """
        if not self._trusted:
            return {}
        titles: dict[tuple[int, tuple[int, int, int, int]], str] = {}
        shared = self._shared_keys(entries)
        seen: set[tuple[int, tuple[int, int, int, int]]] = set()
        # The pids come from the snapshot too, not from a fresh listing:
        # one listing decides which applications are read *and* which
        # rectangles are shared, so the two cannot disagree.
        asked: list[int] = []
        for entry in entries:
            pid = entry.get("kCGWindowOwnerPID")
            if pid is not None and pid not in asked:
                asked.append(pid)
        for pid in asked:
            err, windows = self._copy(
                self._ax.AXUIElementCreateApplication(pid), self._ax.kAXWindowsAttribute
            )
            if err or not windows:
                continue
            for window in windows:
                frame = self._frame(window)
                if frame is None:
                    continue
                key = (pid, frame)
                if key in shared or key in seen:
                    titles.pop(key, None)
                    continue
                seen.add(key)
                title = self._text(window, self._ax.kAXTitleAttribute)
                if title:
                    titles[key] = title
        return titles

    def _shared_keys(self, entries):
        """The `(pid, rectangle)` keys more than one visible entry carries.

        The window server's half of the join's uniqueness check: a key here
        describes two or more windows a person can see, so no title can be
        attached to it without naming the wrong one of them. See `_titles`,
        which drops them, and `_ax_window_match`, which refuses to aim a
        write at one.
        """
        counted: dict[tuple[int, tuple[int, int, int, int]], int] = {}
        for entry in entries:
            if not self._visible_entry(entry):
                continue
            pid = entry.get("kCGWindowOwnerPID")
            frame = self._bounds(entry)
            if pid is None or frame is None:
                continue
            key = (pid, frame)
            counted[key] = counted.get(key, 0) + 1
        return {key for key, count in counted.items() if count > 1}

    def windows(self):
        """The windows a person can see, **bottommost first**.

        The package's cross-platform order, and the reverse of the window
        server's: `_onscreen` is front to back, and `Session.find_window` and
        `wait_for_window` take the *last* match as the topmost, as they do on
        X11 and Windows. Returned in the server's own order, both picked the
        rearmost of two windows sharing a title -- measured on macOS 26.7 with
        two overlapping Tk windows, where `find_window` named whichever was
        behind, both ways round.

        CoreGraphics is the source of truth and Accessibility is the enrichment,
        which is the join ADR 004 describes and what a live run fixes the shape of.
        The filter is `_visible_entry`'s pair -- on screen *and* layer 0 or 8 --
        and that method carries the numbers that rule out either field on its
        own, plus the live modal-dialog case that motivated adding layer 8.

        Titles come from the join rather than from CoreGraphics, because macOS
        withholds other applications' window names without the Screen Recording
        grant: measured, one of fifteen on-screen entries had a non-empty
        `kCGWindowName` and it was a Window Server one. So a Mac with only
        Accessibility granted still gets real titles, and a Mac with neither gets
        empty strings rather than wrong ones.

        A window the user minimizes leaves this list, which is a genuine difference
        from the other desktops: measured, a minimized window keeps its CoreGraphics
        entry but loses the on-screen field, and nothing grant-free tells it apart
        from the helper surfaces above. `geometry` and `is_window_viewable` answer
        about a handle a caller already holds, so a test that minimized a window
        keeps working from the handle it took before doing so.
        """
        self.require(Capability.WINDOW_LIST)
        # One snapshot for both halves of the join: the titles are matched
        # against the same listing the windows are built from, so a
        # rectangle counted once here cannot name two entries there. See
        # `_titles`.
        entries = [entry for entry in self._onscreen() if self._visible_entry(entry)]
        titles = self._titles(entries)
        return [self._window_from(entry, titles) for entry in reversed(entries)]

    def active_window(self):
        """The front-most window, from the window server's own ordering.

        Deliberately *not* from `kAXFocusedApplicationAttribute` and
        `kAXFocusedWindowAttribute`, which is the obvious route and is not reliable
        enough to build on: measured on the live machine, the first answered `err=0`
        with Terminal's pid on one run and `-25204` (`kAXErrorCannotComplete`) on the
        next, from the same shell against the same desktop. A flaky answer behind
        "which window is in front" makes every activation test flake with it, so the
        ordering comes from CoreGraphics -- `_onscreen`'s list is front to back,
        and `windows()` reverses it into the package's bottom-to-top order, so the
        front-most window is its last entry -- and AX supplies only the titles.
        """
        self.require(Capability.WINDOW_STATE)
        windows = self.windows()
        return windows[-1] if windows else None

    def window_at(self, x, y, screen=0):
        """The front-most window containing a point, or None.

        `screen` is accepted and unused, as the interface's default has it: a Mac's
        windows live in one global display space -- the same one `CGEventPost` takes
        coordinates in -- so there is no per-output origin to translate from, and
        nothing here disagrees with a caller who passes 0.

        The same list and the same filter `windows` uses, in the same order, so a
        point on the menu bar, on the Dock or on a helper surface answers None --
        none of those is a window a caller can act on, and the numbers in
        `_visible_entry` are what rule them out.
        """
        self.require(Capability.WINDOW_AT_POINT)
        entries = [entry for entry in self._onscreen() if self._visible_entry(entry)]
        for entry in entries:
            frame = self._bounds(entry)
            if frame is not None and _contains(frame, x, y):
                # The same snapshot for the title map, as `windows` does.
                return self._window_from(entry, self._titles(entries))
        return None

    def geometry(self, window):
        """A window's `(x, y, width, height)`, in screen points.

        From the window server, so it still answers for a window the user has since
        minimized, and in the same space `move_window` and `resize_window` write.
        Measured: identical to what AX reports for the same window -- Terminal at
        153, 79, 877x499 both ways -- which is what makes reading geometry back
        after a move a fair test rather than a comparison of two coordinate spaces.
        """
        self.require(Capability.WINDOW_GEOMETRY)
        frame = self._bounds(self._entry_for(window.handle))
        if frame is None:
            raise WindowNotFound(f"no window with id {window.handle!r}")
        return frame

    def is_window_viewable(self, window):
        """Whether the window server is still showing `window`.

        The on-screen field on its entry, which is exactly the question: measured,
        fifteen of fifty entries carried the field at all and precisely the visible
        ones carried it true. A window the user closed, minimized or hid answers
        False, and so does a handle the server no longer lists at all -- window
        numbers are recycled the way X11 ids are, and nothing showing means nothing
        showing.
        """
        self.require(Capability.WINDOW_STATE)
        entry = self._entry_for(window.handle)
        return bool(entry and entry.get("kCGWindowIsOnscreen"))

    def capture(self, window=None, path=None, region=None):
        """Write a screenshot of one window's own pixels, and return its path.

        `screencapture -l <window number>` -- the route ADR 004 §1's table names,
        and what `capture.py`'s argv builder has taken a window id *for* since it
        was written. Read from the window server rather than off the screen, so
        whatever is stacked on top of the window is not in the image and a window
        hanging off the edge of a display comes back whole: the same property
        `PrintWindow` gives on Windows and `GetImage` on X11. Measured on the live
        machine and not assumed -- §1's table is what put `-l` here.

        `window` is a `Window` from `windows()`, whose handle *is* the window
        number; a raw number is taken as itself, which is what `_issuer` means by
        a caller who passed a handle rather than a Window. This is a Mac's only
        `WINDOW_CAPTURE` provider and it has to be: a handle is backend-private and
        a composite passes one back only to the member that issued it, so a tool
        backend could never be handed this one -- see `_WINDOW_CAPTURE`.

        Whole-screen capture is deliberately not served here. `window=None`
        therefore refuses naming the member that does serve it, rather than
        reporting a missing capability: on a Mac those are different problems, and
        `capture:screencapture` needs nothing from this backend. `region` beside a
        window is refused by `check_region`, for the reason it is everywhere else
        -- a region is screen-absolute, and pairing the two could only mean one or
        the other.

        Screen Recording is checked before the tool is spawned, so a Mac that has
        denied it raises `PermissionRequired` naming the grant and the interpreter
        rather than writing a black PNG -- see `capture_window_id`, which owns that
        gate, the argv and the "did it write anything" check.

        Measured live on macOS 26.7, against a window created by a separate
        process with a second window stacked over its center. The image is the
        rectangle `geometry()` reports, exactly -- 320x272 for a window
        `geometry()` also called 320x272 -- once `-o` is passed; the same window
        without it came back 388x340, the drop shadow as black padding. And the
        occluded window's center pixel was its own color, where the same
        rectangle cut out of a screen shot held the occluder's: `window_at()`
        named that occluder at those coordinates in the same run, so the
        comparison was against a control rather than an assumption. This is the
        property `PrintWindow` gives on Windows and `GetImage` on X11, now
        confirmed here rather than inferred from ADR 004 §1's table.

        A window that has closed raises `WindowNotFound`. The tool cannot be asked:
        it exits 1 for an id it does not know and, for one that closed while it
        ran, 0 with a black image. So the window server is asked whether the window
        is still listed, before the tool runs and again after it.
        """
        if window is None:
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                "whole-screen capture on a Mac belongs to the tool that ships "
                "with the OS (`capture:screencapture`); this backend serves the "
                "per-window route, which needs a window's own number",
            )
        self.require(Capability.WINDOW_CAPTURE)
        check_region(region, window)
        number = self._window_number(window)
        self._require_listed(number)
        with capture_path(path) as target:
            try:
                return capture_window_id(number, target)
            finally:
                self._require_listed(number)

    def _require_listed(self, number):
        """Raise `WindowNotFound` unless the window server still lists `number`."""
        if self._entry_for(number) is None:
            raise WindowNotFound(f"no window with id {number!r}")

    def _window_number(self, window):
        """The window number for a `Window` or a raw handle."""
        return window.handle if isinstance(window, Window) else window

    def move_window(self, window, x, y):
        """Move a window by writing its AX position, with no pointer involved.

        Which is what makes this work on a window that is not front-most, and why
        ADR 004 §6 withdraws `WINDOW_PLACEMENT` when the grant is missing. Measured:
        the AX rectangle and the CoreGraphics one agree exactly, both in points, so
        a `geometry()` read after a move reports what was asked for -- once the
        window server has caught up with the write, which `_write_frame` waits
        for rather than leaving to the caller (`_WRITE_SETTLE` has the numbers).
        """
        self.require(Capability.WINDOW_PLACEMENT)
        self._write_frame(
            window,
            self._ax.kAXPositionAttribute,
            self._ax.AXValueCreate(
                self._ax.kAXValueCGPointType, self._quartz.CGPointMake(x, y)
            ),
            Capability.WINDOW_PLACEMENT,
            "move",
            field="position",
        )

    def resize_window(self, window, width, height):
        """Resize a window by writing its AX size. See `move_window`."""
        self.require(Capability.WINDOW_RESIZE)
        self._write_frame(
            window,
            self._ax.kAXSizeAttribute,
            self._ax.AXValueCreate(
                self._ax.kAXValueCGSizeType, self._quartz.CGSizeMake(width, height)
            ),
            Capability.WINDOW_RESIZE,
            "resize",
            field="size",
        )

    def minimize_window(self, window, minimized=True):
        """Minimize or restore a window through `kAXMinimizedAttribute`.

        A write to the window element rather than a click on its minimize button, so
        it depends neither on the button being visible nor on a theme putting it
        where a script expects -- and `WINDOW_MINIMIZE` is withdrawn without the
        grant for the same reason the other AX writes are. Measured on the live
        machine: every AX window answered `kAXMinimizedAttribute` with False, so the
        attribute is there to write on a real window.
        """
        self.require(Capability.WINDOW_MINIMIZE)
        node = self._require_ax_window(window, Capability.WINDOW_MINIMIZE, "minimize")
        err = self._set(node, self._ax.kAXMinimizedAttribute, bool(minimized))
        self._forget_windows()
        if err:
            raise CapabilityUnsupported(
                Capability.WINDOW_MINIMIZE,
                self.name,
                f"could not minimize {window!r}: AX answered {err}",
            )

    def close_window(self, window):
        """Close a window by pressing its own AX close button.

        AX has no window-level close attribute to write the way minimize has
        `kAXMinimizedAttribute`; the close *button* is the documented surface,
        published as `kAXCloseButtonAttribute` on every standard window, and
        pressing it is exactly the user's click -- an application with
        unsaved work answers with its "Save changes?" sheet rather than
        dying, which is the behavior `close_window` promises over stopping
        the process. A window publishing no close button (a palette, a
        sheet) is a structural refusal no retry can change, so it raises
        `CapabilityUnsupported` the way `minimize_window`'s AX refusals do.
        """
        self.require(Capability.WINDOW_CLOSE)
        node = self._require_ax_window(window, Capability.WINDOW_CLOSE, "close")
        err, button = self._copy(node, self._ax.kAXCloseButtonAttribute)
        if err or button is None:
            raise CapabilityUnsupported(
                Capability.WINDOW_CLOSE,
                self.name,
                f"{window!r} publishes no close button: "
                f"AX answered {err or 'no value'}",
            )
        try:
            # The plain string, as every other action this backend performs
            # is spelled -- PyObjC's kAXPressAction *is* the str "AXPress".
            pressed = self._ax.AXUIElementPerformAction(button, "AXPress")
        except Exception as exc:
            raise CapabilityUnsupported(
                Capability.WINDOW_CLOSE,
                self.name,
                f"could not press {window!r}'s close button: {exc}",
            ) from exc
        self._forget_windows()
        if pressed and not self._delivered_anyway(button, pressed):
            raise CapabilityUnsupported(
                Capability.WINDOW_CLOSE,
                self.name,
                f"could not close {window!r}: AX answered {pressed}",
            )

    def activate_window(self, window):
        """Bring a window forward, by raising it or by activating its application.

        Two routes, neither an AX *window* call -- which is why `WINDOW_ACTIVATE`
        survives without the grant:

        - `AXRaise` on the window element, which raises exactly this window and
          needs the grant.
        - `NSRunningApplication.activateWithOptions_` by pid, which is the
          documented way and needs no permission at all, and which raises the
          application's whole window set -- AppKit has no per-window equivalent.

        **Both routes run, not one or the other.** They answer different
        questions, and a caller who activates a window wants both answered:
        `AXRaise` picks *which* window of the application comes forward, and
        the AppKit activation is what makes the application itself frontmost --
        which is what gives it the **key window**, and so where keyboard input
        goes. Confirmed live (macOS 26.7): after an `AXRaise` alone the window
        is visibly in front and `active_window` names it, while the *typed*
        text still lands in whatever application was frontmost before --
        because `macquartz` posts keys with `CGEventPost(kCGHIDEventTap, ...)`,
        which the window server routes to the frontmost application's key
        window and not to whichever window was most recently raised. Raising
        without activating is therefore a window that looks activated to every
        query this package can make and is not activated for the one purpose a
        test usually wants it for.

        So **the application activation is what decides success**, not either
        route answering. An `AXRaise` that worked while the activation did not
        used to return normally, which handed the caller exactly the state the
        paragraph above calls a trap: visibly in front, named by
        `active_window`, and not where the keys go. `_activate` has two routes
        of its own -- AppKit, then a `kAXFrontmostAttribute` write -- so
        False from it means both refused, and that is worth a typed refusal
        rather than a silent half-activation. The raise is reported in it,
        since it has already happened and the window really has moved.

        The refusal's type is load-bearing: `Session.focus_window` gives up
        at once on `CapabilityUnsupported` and retries anything else. An
        AppKit/AX activation refusal is *this attempt* failing -- the
        transient, focus-stealing-prevention-shaped contest the retry loop
        exists to out-wait, and the same choice `Win32Backend.activate_window`
        makes for a foreground contest -- so it raises plain `PyGUITestError`.
        A window the server lists no owning process for is the opposite case:
        nothing to activate, ever, so it keeps the `CapabilityUnsupported`
        fast-fail rather than paying for retries that cannot change the
        answer.

        A handle the window server no longer lists is a `WindowNotFound`.

        When the raise could not be aimed -- no grant, so no `AXRaise`; or
        the AX join finds two of the application's windows on one rectangle
        and cannot say which is this one; or AX refused the raise -- the
        application activation alone decides *which* of its windows takes
        the key: AppKit brings the whole set forward in the order it already
        had. If the application's front window afterwards is not the one
        asked for, the activation did not activate this window, and keys
        would go to a sibling -- so that is a refusal naming the sibling and
        why the raise was unavailable, rather than a return that the caller
        reads as success. Its type follows the cause. No grant, a shared
        rectangle, no AX window behind the handle: structural, so
        `CapabilityUnsupported` -- a retry a tenth of a second later meets
        the same grant, the same shared rectangle. AX *refusing* a raise it
        was aimed with is this attempt failing: `kAXErrorCannotComplete` is
        documented as the application being busy or unresponsive, which is
        the contest the retry loop exists to out-wait, so that is a plain
        `PyGUITestError` -- before the check existed, that case returned and
        `focus_window` retried it on its own focus read; the check must not
        turn the retry into a single attempt. An application with only one
        window on screen passes the check trivially, which keeps the
        grant-free route as useful as it ever was for the single-window case
        it serves.

        The window caches are dropped before the handle is looked up, for
        the reason `_require_ax_window` gives: the raise is aimed through
        the rectangle join, and a rectangle up to `_SNAPSHOT_SECONDS` old
        can be a *sibling's* by now -- two documents that swapped places
        since `windows()` listed them. Matched against the stale listing,
        `AXRaise` would raise the sibling and the `raised` flag would then
        skip the front-window check that exists to catch exactly that.
        """
        self.require(Capability.WINDOW_ACTIVATE)
        self._forget_windows()
        entry = self._entry_for(window.handle)
        if entry is None:
            raise WindowNotFound(f"no window with id {window.handle!r}")
        pid = window.pid if window.pid is not None else entry.get("kCGWindowOwnerPID")
        raised = False
        unaimed = "raising one window of an application needs the Accessibility grant"
        structural = True
        if self._trusted:
            node, ambiguous, unreadable = self._ax_window_match(window)
            if unreadable:
                # Nothing structural was learned: the application's own
                # window list would not read, so a sibling coming forward
                # instead is a reason to try again rather than a refusal
                # `focus_window` should give up on. See `_ax_window_match`.
                structural = False
            unaimed = (
                "reading that application's AX window list failed, so the "
                "raise could not be aimed at this window"
                if unreadable
                else "two or more of that application's AX windows report the same "
                "rectangle, which is the only thing a window number can be "
                "matched on here, so the raise could not be aimed at this one"
                if ambiguous
                else "no AX window matches its handle, so there was nothing to raise"
            )
            if node is not None:
                try:
                    self._perform(node, "AXRaise")
                    raised = True
                except CapabilityUnsupported as refused:
                    # AX found the window but refused to raise it -- fall through
                    # to the AppKit route below rather than failing an activation
                    # that route could still serve. A refusal of an aimed raise
                    # is this attempt's, not the handle's: see the docstring.
                    unaimed = f"AX refused to raise it ({refused.reason})"
                    structural = False
        activated = pid is not None and self._activate(pid)
        # Both routes reorder the window server's list, which is what `windows`
        # and `active_window` read, so both caches go -- after *both* have run,
        # rather than between them, so that nothing can refill a cache from the
        # ordering that held partway through an activation.
        self._forget_windows()
        if not activated:
            why = (
                "the window server lists no owning process for it"
                if pid is None
                else "AppKit and the AX frontmost write both refused"
            )
            also = (
                " The window itself was raised, so it has moved to the front "
                "without its application becoming frontmost."
                if raised
                else ""
            )
            message = (
                f"could not make {window!r}'s application frontmost: {why}, so "
                "keyboard input would still go to whichever application is." + also
            )
            if pid is None:
                # Permanent for this handle: with no owning process there is
                # nothing to activate, so no number of retries changes the
                # answer -- the type focus_window gives up on at once.
                raise CapabilityUnsupported(
                    Capability.WINDOW_ACTIVATE, self.name, message
                )
            raise PyGUITestError(message)
        if raised:
            entry = self._entry_for(window.handle)
            showing = entry is not None and self._visible_entry(entry)
            # That read refilled the caches the activation had just dropped;
            # dropped again so a caller's next read is its own enumeration,
            # which is the invariant the `_forget_windows` above establishes.
            self._forget_windows()
            if showing:
                return
            # AX accepted the raise and the window is still not showing.
            # Measured on Sequoia 15.8.1: `AXRaise` on a *minimized* window
            # answers success and leaves it minimized -- so the raise that
            # "worked" moved nothing, keys reach no window of it, and
            # returning here was `focus_window` answering True for a window
            # the user cannot see. The one check that catches it is the
            # window's own on-screen field, not its application's front
            # window, which a sibling would satisfy.
            raise CapabilityUnsupported(
                Capability.WINDOW_ACTIVATE,
                self.name,
                f"could not activate {window!r}: the AX raise was accepted "
                "but the window server still does not show the window, so "
                "it has not come forward and keyboard input reaches no "
                "window of its application -- a minimized or hidden window "
                "answers a raise without taking one. Restore it first "
                "(minimize_window(window, False))",
            )
        front = self._front_of_application(pid)
        if front is None:
            # The application is frontmost and has nothing on screen: the
            # window asked for is minimized or hidden, and making its
            # application frontmost does not focus it -- keys go to an
            # application with no window to take them. Reported as done,
            # this was `focus_window` answering True for a window the user
            # cannot see, which is the same wrong answer the sibling case
            # below refuses.
            message = (
                f"could not activate {window!r}: {unaimed}, and after "
                "activating its application the window server lists no "
                "visible window of it at all -- a minimized or hidden "
                "window is not focused by bringing its application "
                "forward. Restore it first (minimize_window(window, False))"
            )
        elif front != window.handle:
            message = (
                f"could not activate {window!r}: {unaimed}, and activating its "
                f"application brought window {front!r} to the front of it "
                "instead, which is where keyboard input now goes -- refused "
                "rather than reported as done"
            )
        else:
            return
        if structural:
            raise CapabilityUnsupported(Capability.WINDOW_ACTIVATE, self.name, message)
        raise PyGUITestError(message)

    def _front_of_application(self, pid):
        """The window number of `pid`'s front-most visible window, or None.

        From the on-screen list, which is front to back, with `windows()`'s
        own filter -- so a helper surface or a menu-bar strip of the same
        process does not stand in for its front window. None where the
        process has nothing visible, which is not an answer about ordering.
        Read after an activation to tell whether the window asked for is the
        one that came forward; activation preserves the application's own
        ordering, so the within-process order read here is settled even
        while the server is still moving the application as a whole.
        """
        for entry in self._onscreen():
            if entry.get("kCGWindowOwnerPID") == pid and self._visible_entry(entry):
                return entry.get("kCGWindowNumber")
        return None

    def root_element(self):
        """The desktop: a synthetic root over every searchable application.

        Not the system-wide element, which is the obvious answer and is measured to
        be the wrong one: it publishes only `AXFocusedApplication`,
        `AXFocusedUIElement`, `AXRole` and `AXRoleDescription`, and answers
        `kAXChildrenAttribute` with `-25205`. `_Desktop` carries the whole argument
        for why a Mac needs a synthetic root at all.
        """
        self.require(Capability.ELEMENT_TREE)
        return _Desktop(self)

    def find_elements(
        self,
        role=None,
        name=None,
        within=None,
        enabled=None,
        visible=None,
        description=None,
        predicate=None,
    ):
        """Search the accessible tree, breadth first, in the tree's own order.

        Walked here rather than asked of the platform, because AX has no search --
        see `_MAX_NODES` for what that costs and why the budget exists. Breadth
        first so that a front-most application's shallow elements are found before a
        background one's deep elements, which is what makes `find_element` answer
        with the thing a person would point at.

        A tree that lies about its own shape is walked once along each path and not
        into itself: a child that reports an *ancestor* as its own child -- which is
        what a broken application, or a stale reference, looks like from here -- is
        not followed, so the walk cannot leave the tree and one element is never
        reported twice along a path it is its own descendant on. That is a stronger
        claim than `_MAX_DEPTH` can make, and the depth limit and `_MAX_NODES` are
        the second line of defence behind it, for a tree that is merely enormous
        rather than circular.

        `name`/`description` take a plain string (exact match) or a compiled regex
        (`.search()`); `enabled`/`visible` filter on element state; `predicate` is an
        escape hatch for anything else, and together with `Element.parent`,
        `.children` and `.is_ancestor_of` it covers ancestor and descendant queries
        without a dedicated relation API.
        """
        self.require(Capability.ELEMENT_TREE)
        matches = self._build_predicate(
            role, name, enabled, visible, description, predicate
        )
        found = []
        root = within if within is not None else self.root_element()
        queue: list[tuple[object, int, tuple[object, ...]]] = [(root, 0, ())]
        visited = 0
        depth_truncated = False
        while queue and visited < _MAX_NODES:
            item, depth, ancestry = queue.pop(0)
            visited += 1
            # The search root itself is never a match, even when `within` is a
            # real Element that happens to satisfy the predicate -- find_elements
            # searches descendants, per base.py's contract, and `item is root`
            # only excludes the one node the queue was seeded with, not any
            # equal-looking descendant reached from elsewhere.
            if item is not root and not isinstance(item, _Desktop) and matches(item):
                found.append(item)
            if depth >= _MAX_DEPTH:
                # Whether this actually cut anything off, asked only of the
                # nodes sitting exactly on the bound -- so a tree that never
                # reaches it pays nothing, and one that does pays a single
                # `_children` read per node at that depth. Without this the
                # depth bound truncates with an *empty* queue, which the
                # check after the loop cannot see. Through the same
                # cycle-aware helper the walk below uses: a node whose only
                # child is one of its own ancestors has nothing left to
                # visit, so counting it as cut off would warn that a
                # *complete* answer was partial.
                if not depth_truncated and self._unvisited_children(item, ancestry):
                    depth_truncated = True
                continue
            queue.extend(
                (child, depth + 1, ancestry + (getattr(item, "node", None),))
                for child in self._unvisited_children(item, ancestry)
            )
        if queue or depth_truncated:
            # A budget ran out with tree left to walk, so `found` is a
            # *partial* answer -- and a partial answer is indistinguishable
            # from a complete one at the call site. `find_element` then raises
            # ElementNotFound for something that is really there, and
            # `elements()` silently returns a subset, on the one backend that
            # bounds its walk at all (AT-SPI and UIA do not bound theirs).
            #
            # A warning rather than a raise: the elements already found are
            # genuine and a caller filtering a big tree may well have what it
            # wanted, so failing the call would break working scripts to
            # report a limit. `macos.py`'s own note says a browser or Electron
            # tree is what reaches this; measured on a stock macOS 26.7
            # desktop the deepest window nested 5 levels against the
            # 24-level bound, so nothing ordinary comes close.
            why = (
                f"the {_MAX_DEPTH}-level depth limit"
                if depth_truncated and not queue
                else f"the {_MAX_NODES}-node limit"
                if queue and not depth_truncated
                else f"both the {_MAX_NODES}-node and {_MAX_DEPTH}-level limits"
            )
            warnings.warn(
                f"macOS element search stopped early at {why}: {visited} nodes "
                f"visited, {len(queue)} branches still queued. The "
                f"{len(found)} elements returned are a partial answer -- "
                "narrow the search with within= to a smaller subtree, or "
                "raise backends.macos._MAX_NODES/_MAX_DEPTH.",
                stacklevel=2,
            )
        return found

    def find_element(
        self,
        role=None,
        name=None,
        within=None,
        enabled=None,
        visible=None,
        description=None,
        predicate=None,
    ):
        """The first match, or None."""
        matches = self.find_elements(
            role=role,
            name=name,
            within=within,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )
        return matches[0] if matches else None

    def _build_predicate(self, role, name, enabled, visible, description, predicate):
        """An `Element -> bool` function applying every filter a search was given.

        Mirrors `atspi._build_predicate` and `UiaBackend._build_predicate`, defaults
        included: an element that will not answer `kAXEnabledAttribute` counts as
        enabled, and one whose geometry could not be *read* counts as showing,
        because a caller about to act on the element is better served by trying
        than by a silent "it is not there". An element that publishes no
        rectangle at all is a different answer and counts as not showing -- see
        `Element.visible`, which names the rectangle as one of the three signals
        a Mac offers and `_frame_read` for the split between the two. (This
        paragraph used to claim no geometry counted as showing, which was never
        what either of them did.) The role is compared against every AX role this
        package reports for it *and* every spelling of the role asked for, which is
        what keeps `roles.py`'s alias table working here.
        """
        wanted = _ax_roles(role)

        asked = None if role is None else spellings(role)
        # Spellings no table produces -- a role reported only through
        # `_camel_words`. The inverse bridge in `_ax_roles` reconstructs an AX
        # name for these, but it cannot recover an acronym's casing
        # (`AXHTMLContent` reads back `"html content"` and rebuilds as
        # `AXHtmlContent`), so a search for one is also matched here by the
        # role the element reads back as. Empty for every ordinary search, so
        # the per-element `element.role` read below is paid only when a
        # camel-words spelling was asked for, and only on elements the raw
        # filter already rejected.
        unmapped = None if asked is None else asked - _AX_REPORTED

        def matches(element):
            """Whether this element has the wanted role and matches the filters."""
            raw = _raw_role(element)
            # Reject a raw role no table named, unless it is an unmapped
            # (`_camel_words`) spelling the element reads back as -- the
            # acronym case the inverse bridge cannot reconstruct.
            if (
                wanted is not None
                and raw not in wanted
                and not (unmapped and element.role in unmapped)
            ):
                return False
            # `_ax_roles` widened the walk to include the AX names whose role
            # depends on their container or their subrole, so the ones that are
            # not actually what was asked for are rejected here -- by the role
            # read in context, which is the same answer `Element.role` gives.
            # Without this, asking for a page tab returns every radio button,
            # asking for a radio button returns the tabs, and asking for a
            # dialog returns every window on the desktop.
            if (
                asked is not None
                and (raw in _AX_PARENT_ROLES or raw in _AX_SUBROLE_ROLES)
                and element.role not in asked
                and raw not in asked
            ):
                return False
            if name is not None and not _matches_text(element.name, name):
                return False
            if enabled is not None and element.enabled != enabled:
                return False
            if visible is not None and element.visible != visible:
                return False
            if description is not None and not _matches_text(
                element.description, description
            ):
                return False
            return bool(predicate(element)) if predicate is not None else True

        return matches

    def extents(self, element):
        """`element`'s (x, y, width, height) in screen coordinates, or None.

        AX position and size, read through `AXValueGetValue`. None rather than a
        raise where either is missing or the rectangle is empty -- an ordinary answer
        about an element that occupies no screen space, which is what
        `base.GUIBackend.extents` documents.

        Measured, and worth knowing before aiming a click at one: an AX text area's
        rectangle is its *document* extent rather than its viewport. The one at
        (640, 400) reported y = -6639 and height = 7217, so a rectangle from here can
        be far larger than the screen and its center can be off it.
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        if isinstance(element, _Desktop):
            return None
        frame = self._frame(element.node)
        if frame is None:
            return None
        return None if frame[2] <= 0 or frame[3] <= 0 else frame

    def element_at(self, x, y, *, pid=None):
        """The deepest accessible element at a screen coordinate, or None.

        `pid` is accepted for signature parity with the AT-SPI backend (which
        needs it on pure Wayland) and ignored here: the Accessibility API
        hit-tests in real screen coordinates, so no process scope is needed.

        Hit-tested against the surfaces *covering* the point, front to back,
        because the system-wide `AXUIElementCopyElementAtPosition` carries no
        stacking order and answers with a window stacked *underneath* the
        front-most one -- measured live, recording a click over the front
        window named a widget in the window behind it.

        **Every layer, not layer-0/8 windows alone.** `window_at` filters the
        window server's list down to the layers a caller can act on
        (`_visible_entry`), which is right for a method answering with a
        `Window` and wrong for deciding whose tree holds a point: an open menu
        sits at layer 101 and the Dock at 20, so a point over a menu that also
        falls inside some other process's visible layer-0 window used to be
        resolved to *that* window -- and its application then answered with
        its own occluded widget, which is a menu item's worth of misdirection.
        This is the same shape as the X11 popup bug fixed in 0.33.0, where a
        popup nested under its own menu item hid behind the frame it
        overlapped. So the candidates come off `_onscreen()` unfiltered, which
        is the list this module already relies on for ordering: it is front to
        back, and the caveat `_onscreen` records about an unreliable order is
        about the *all-windows* enumeration, not this one.

        **A surface with nothing of its own at the point is walked past
        rather than committed to**, which is what keeps that widening safe:
        measured, the Dock's entry is on screen at layer 20 and the Dock
        answers `kAXWindowsAttribute` with *zero* AX windows (see the module
        docstring), so a full-screen Dock entry can cover a point its owner
        has no element at. Treated as "the surface at the point" that would
        make this method answer None there -- and across the whole desktop
        for a Dock entry the size of one. Asked and then stepped past, it
        costs one AX round trip and changes no answer. The same goes for the
        Window Server's own menu-bar strips, which answer `-25204` for
        everything.

        Where such a surface *does* own an element at the point -- the Dock
        over its own icons, say -- it answers, and that is right rather than
        a leak: it is the thing in front at that point, which is the whole
        question this walk asks.

        The walk stops at the first layer-0/8 window it reaches, because that
        window is what a caller could act on and what the old behavior was
        built from: from there on the rules below are the ones that have
        always applied.

        **Measured over a real open menu**, on macOS 26.7: Finder placed at
        (900, 450, 900, 630) with Calendar at (80, 40, 700, 600) and
        Finder's File menu opened so the dropdown fell over *Calendar's*
        window alone -- the cross-process case this exists for.
        `window_at(237, 48)` answers `('Calendar', 422)`, which is exactly
        the wrong application and was the old code's input; `element_at` at
        the same point now answers `('menu item', 'New Finder Window')` out
        of Finder, where restoring the old body verbatim answered
        Calendar's own covered widgets (`radio group 'Calendars'`, then
        `radio button 'Inbox'`). The Dock guard is measured too, not
        reasoned: its entry really is `layer=20` at `(0, 0, 1920, 1080)`,
        and disabling the guard alone made this method answer None for
        every ordinary window point on the desktop while `windows()` stayed
        correct. The X11 twin was measured in 0.33.0.

        **The scope is the owning application's element, not the window's.**
        `AXUIElementCopyElementAtPosition` does not accept a window: measured
        on macOS 26.7 against a real Calendar window, a window-scoped call
        answers `kAXErrorIllegalArgument` (-25201) and no element for a point
        in the middle of that very window, while the same point asked of
        `AXUIElementCreateApplication(pid)` answers correctly. So the surface
        is used to decide *whose* tree to ask, and the application element is
        what gets asked.

        An application that *declines* the point does not fall through, once
        the point is that application's *window*. Three things do: a window
        this backend could not reach an application element for -- no pid on
        it -- a point no on-screen entry covers at all, and a window server
        that would not enumerate, since the system-wide call needs no window
        list and losing one costs the stacking order rather than the answer.
        Once the owning application has been asked and has said "nothing of
        mine is there", the system-wide call can only answer with something
        *underneath* that window, which is the very mistake this method
        exists to avoid; the honest answer at that point is None.

        None where AX declines, which it does for a point inside no window's
        own tree.
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        try:
            covering = list(self._covering(x, y))
        except Exception:  # noqa: BLE001 - the window list is not the only route
            # The hedge the pre-rewrite version had around its `window_at`
            # call, kept: the system-wide hit test below needs no window list
            # at all, so a window server that will not enumerate costs the
            # stacking order rather than the answer. Materialized here rather
            # than iterated lazily so the enumeration's own failure cannot
            # surface from the middle of the walk, half the surfaces asked.
            covering = []
        for entry in covering:
            owner = entry.get("kCGWindowOwnerPID")
            if owner is not None:
                application = self._ax.AXUIElementCreateApplication(owner)
                err, element = self._ax.AXUIElementCopyElementAtPosition(
                    application, int(x), int(y), None
                )
                if not err and element is not None:
                    return self._hit(element, x, y)
                if self._window_like(entry):
                    # The window at the point, and its own application says
                    # nothing of its is there. See the docstring: anything
                    # the system-wide call could add is behind this window.
                    return None
                # A surface stacked above the windows with no element of its
                # own here -- the Dock, a menu-bar strip. Keep looking under
                # it rather than answering None for the whole desktop.
                continue
            if self._window_like(entry):
                # A window with no owning process: nothing to ask, so the
                # system-wide call is the only answer available.
                break
            # An unowned surface above the windows says nothing either way
            # about what is under it.
        err, element = self._ax.AXUIElementCopyElementAtPosition(
            self._ax.AXUIElementCreateSystemWide(), int(x), int(y), None
        )
        if err or element is None:
            return None
        return self._hit(element, x, y)

    def _hit(self, node, x, y):
        """The element a hit test answered with, or the button drawn over it.

        A Qt tab bar too narrow for its tabs draws its two scroll buttons on
        top of them and publishes the buttons as the tabs' siblings, and AX
        names the tab underneath. A click there scrolls the bar. Measured on
        macOS 15: the middle of "Scroll Right" answered `page tab 'Kitchen
        Sink'`. A bar whose tabs all fit publishes neither button.

        One of three hand-synchronized copies of this quirk's rule --
        `UiaBackend._button_over_a_tab` and `AtspiBackend._button_over_a_tab`
        (which also requires SHOWING, for the Qt builds that publish both
        buttons always) are the others. A refinement here almost certainly
        belongs in them too.
        """
        hit = Element(node, self)
        if hit.role != Role.PAGE_TAB:
            return hit
        bar = self._parent(node)
        for sibling in () if bar is None else self._ax_children(bar):
            button = Element(sibling, self)
            if (
                _contains(self._frame(sibling), x, y)
                and button.role == Role.PUSH_BUTTON
            ):
                return button
        return hit

    def _covering(self, x, y):
        """The on-screen entries containing a point, front-most first.

        `window_at`'s geometry for `element_at`'s question, and deliberately
        *unfiltered by layer*: the thing covering a point is as likely to be a
        menu (layer 101) or the Dock (20) as a window, and the question here
        is only whose AX tree might hold the point. `_visible_entry`'s layer
        pair is what keeps those surfaces out of `windows()` -- a caller
        cannot move or close a menu -- and it is exactly what has to come off
        for a hit test. `element_at` applies the pair itself, to the one entry
        it matters for.

        Front to back, which is this list's own order and not the
        all-windows list's: `_onscreen` has that measurement. On screen is
        still required -- this is the on-screen enumeration, so the field is
        there to be read, and an entry carrying it false covers nothing.
        """
        for entry in self._onscreen():
            if not bool(entry.get("kCGWindowIsOnscreen")):
                continue
            frame = self._bounds(entry)
            if frame is not None and _contains(frame, x, y):
                yield entry

    def _applications(self):
        """The applications the tree is searched through, as `Element`s.

        Two sources, unioned, because neither is complete on a Mac:

        - Every process with an on-screen window, from the window server's own list,
          so whatever a caller can see is searchable, front-most first.
        - Every *regular* application `NSWorkspace` reports, so an application whose
          windows are all closed or minimized is searched too. Measured from an SSH
          login: 46 processes reported and exactly four were regular -- Finder,
          Terminal, TextEdit and the Command Line Tools installer.

        Ordered by the first of those and only then by the rest, because
        `_Desktop.children` promises front-most first and the breadth-first
        search depends on it: `_pids` has the measurement that forced the
        on-screen list to lead, and `NSWorkspace`'s pids -- which carry no
        stacking order at all -- are appended after it here for the same
        reason.

        A Save panel is neither: it is a separate XPC process with
        `activationPolicy` 2, and it is included by the first source anyway, which is
        the point -- its "Save" button lives in its own process's AX tree, and a
        script asking for one after a Save command has to be able to find it.

        Each candidate is checked by reading its `kAXRoleAttribute`, which is what
        the platform offers as "is this an application": measured, every pid the
        window server named answered `AXApplication` except the Window Server
        itself, which answers `-25204` (`kAXErrorCannotComplete`). That check is also
        why this is only ever reached with the grant in place -- the element family
        is withdrawn without it, and `root_element` is its only caller.

        Cost: one AX round trip per candidate, measured at 1.83 ms per node on the
        live machine, so a desktop with twenty processes pays about 35 ms to build a
        search's root.
        """
        pids = list(self._pids())
        for pid in self._regular_app_pids():
            if pid not in pids:
                pids.append(pid)
        applications = []
        for pid in pids:
            app = self._ax.AXUIElementCreateApplication(pid)
            err, _role = self._copy(app, self._ax.kAXRoleAttribute)
            if not err:
                applications.append(Element(app, self))
        return applications

    def _regular_app_pids(self):
        """The pids of the applications with a Dock presence, or none.

        `NSWorkspace.runningApplications()` filtered to `activationPolicy() == 0`,
        which is the documented meaning of a regular application: one that appears in
        the Dock and in the application switcher. Measured from an SSH login, so this
        is known to work from a shell with no window server connection of its own.

        Empty where AppKit cannot be imported, which is not a state a Mac reaches in
        practice -- `pyobjc-framework-Quartz` depends on Cocoa -- but is a state this
        has to answer *something* about, and an empty list degrades the application
        list to the window server's pids rather than failing a search outright.
        """
        appkit = _import("AppKit")
        if appkit is None:
            return []
        try:
            running = appkit.NSWorkspace.sharedWorkspace().runningApplications()
        except Exception:  # noqa: BLE001 - a workspace that will not answer
            return []
        return [
            application.processIdentifier()
            for application in running
            if application.activationPolicy() == 0 and not application.isTerminated()
        ]

    def _activate(self, pid):
        """Bring an application forward, through AppKit or through AX.

        True when one of the two routes reported success. AppKit first: it needs no
        grant, and it is the documented call. `kAXFrontmostAttribute` second, a write
        to the application element -- the route left for a machine where AppKit
        cannot be imported, and one that needs the grant the first route does not.
        """
        appkit = _import("AppKit")
        if appkit is not None:
            # getattr-guarded, and the symbol read is inside the try with the
            # call: an AppKit that imports but publishes no
            # `NSRunningApplication` would otherwise raise `AttributeError`
            # straight out of a public method, where this one has a second
            # route to fall back to. Same hedge `_regular_app_pids` gets from
            # `_import` and `winapp` gives `CoInitialize`.
            try:
                bridge = appkit.NSRunningApplication
                running = bridge.runningApplicationWithProcessIdentifier_(pid)
            except Exception:  # noqa: BLE001 - no such application, or no bridge
                running = None
            if running is not None:
                try:
                    if running.activateWithOptions_(
                        appkit.NSApplicationActivateAllWindows
                    ):
                        return True
                except Exception:  # noqa: BLE001,S110 - an activation AppKit refused
                    pass
        app = self._ax.AXUIElementCreateApplication(pid)
        return not self._set(app, self._ax.kAXFrontmostAttribute, True)

    def _action_names(self, node):
        """AX's own action names for one element, or nothing where it offers none.

        `AXUIElementCopyActionNames`, which is a function call rather than an
        attribute read because that is what the binding has: measured on PyObjC
        12.2.2, `ApplicationServices` publishes no `kAXActionNamesAttribute`, so the
        attribute route is an `AttributeError` on every element rather than an error
        code -- the one place this module's accessor shape differs from the AX API
        documentation's.

        `None` rather than `[]` for a *retryable* failure, so `_raw_actions`
        can tell "this element offers no action" from "this process would not
        answer just now" and memoize only the first -- the same split
        `_AX_TRANSIENT` draws for an attribute read. An exception from the
        binding stays `[]`: `_copy` treats a binding that would not marshal
        its arguments as an answer about the call, and no retry changes it.
        """
        try:
            err, names = self._ax.AXUIElementCopyActionNames(node, None)
        except Exception:  # noqa: BLE001 - an element that will not answer
            return []
        if err in _AX_TRANSIENT:
            return None
        return [] if err or not names else list(names)

    def _copy(self, node, attribute):
        """`(AXError, value)` for one attribute read, never raising.

        Every AX read has this shape: an error code plus an out-parameter that is
        left alone when the read fails. A binding that refused outright -- which
        PyObjC does for an argument it cannot marshal -- is reported as a string
        error rather than an exception, so every caller can treat "no value" as one
        case.
        """
        try:
            return self._ax.AXUIElementCopyAttributeValue(node, attribute, None)
        except Exception as exc:  # noqa: BLE001 - a binding that refused
            return (f"{type(exc).__name__}: {exc}", None)

    def _text(self, node, attribute):
        """One string attribute, or "" where nothing is published.

        `-25212` (`kAXErrorNoValue`) is the ordinary answer for an attribute an
        element has but has no value for -- measured on Finder, whose window answered
        exactly that -- and it reads as "" here, the same as an attribute that is not
        published at all. A caller asking for a title is not served by telling those
        two apart.
        """
        err, value = self._copy(node, attribute)
        return "" if err or not isinstance(value, str) else value

    def _frame(self, node):
        """One element's `(x, y, width, height)` in screen points, or None."""
        return self._frame_read(node)[0]

    def _frame_read(self, node):
        """`(frame, undecidable)` for one element's rectangle.

        Two answers behind "no rectangle", because they are not the same news
        -- the split `_ax_window_match` draws for a window list and
        `Element._read` for an attribute, drawn here for geometry.
        `undecidable` is the retryable one: `kAXPositionAttribute` or
        `kAXSizeAttribute` answered a code `_AX_TRANSIENT` names, which says
        nothing at all about whether the element has a rectangle. `(None,
        False)` is the other, and it is a real signal about an element that
        occupies no screen space.

        `Element.visible` is why the pair exists: it reads a rectangle as one
        of the three things a Mac lets visibility be inferred from, and
        `base.Element.visible` promises that what cannot be decided answers
        True rather than "hidden". `_frame` keeps its own contract -- the
        rectangle or None -- because `extents` and the window join want
        exactly that and have nothing to do with the distinction.
        """
        point, point_undecidable = self._point(node)
        size, size_undecidable = self._size(node)
        if point is None or size is None:
            return (None, point_undecidable or size_undecidable)
        return (
            (
                round(point[0]),
                round(point[1]),
                round(size[0]),
                round(size[1]),
            ),
            False,
        )

    def _point(self, node):
        """`(position, undecidable)` for one element, position None where none.

        `kAXPositionAttribute` holds an `AXValue`, which is opaque until
        `AXValueGetValue` is handed the type it contains: `kAXValueCGPointType` here,
        `kAXValueCGSizeType` in `_size`. Measured: a mismatched type raises rather
        than answering, which is why both are wrapped rather than trusted.

        The second half of the pair says whether the *read* failed in a way
        worth retrying -- see `_frame_read`, the only caller. A value that
        will not unwrap is not one of those: its type is the element's own
        business and no retry changes it.
        """
        err, value = self._copy(node, self._ax.kAXPositionAttribute)
        if err or value is None:
            return (None, err in _AX_TRANSIENT)
        try:
            ok, point = self._ax.AXValueGetValue(
                value, self._ax.kAXValueCGPointType, None
            )
        except Exception:  # noqa: BLE001 - a value that will not unwrap
            return (None, False)
        return ((point.x, point.y) if ok else None, False)

    def _size(self, node):
        """`(size, undecidable)` for one element, size None where none. See `_point`."""
        err, value = self._copy(node, self._ax.kAXSizeAttribute)
        if err or value is None:
            return (None, err in _AX_TRANSIENT)
        try:
            ok, size = self._ax.AXValueGetValue(
                value, self._ax.kAXValueCGSizeType, None
            )
        except Exception:  # noqa: BLE001 - a value that will not unwrap
            return (None, False)
        return ((size.width, size.height) if ok else None, False)

    def _set(self, node, attribute, value):
        """`AXUIElementSetAttributeValue`, returning its AXError rather than raising.

        An error code rather than an exception because several callers build a
        message out of it -- `-25205` is "this element has no such attribute" and
        `-25204` is "the process would not answer" -- and the difference between
        those two is the whole of what a caller can act on.
        """
        try:
            return self._ax.AXUIElementSetAttributeValue(node, attribute, value)
        except Exception as exc:  # noqa: BLE001 - a binding that refused
            return f"{type(exc).__name__}: {exc}"

    def _perform(self, node, action):
        """Perform an AX action, refusing with the AXError where AX said no.

        A raise rather than a return value, because every caller has already
        established that the element publishes the action: failing past that point
        means "the element is disabled or gone", which is a refusal to report rather
        than a branch to take.
        """
        try:
            err = self._ax.AXUIElementPerformAction(node, action)
        except Exception as exc:
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                self.name,
                f"could not perform {action}: {exc}",
            ) from exc
        if (
            err == _AX_ATTRIBUTE_UNSUPPORTED
            and action in _AX_PERFORMED_DESPITE_UNSUPPORTED
        ):
            return
        if err and not self._delivered_anyway(node, err):
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                self.name,
                f"could not perform {action}: AX answered {err}",
            )

    def application_answers(self, pid):
        """Whether the application `pid` answers accessibility requests.

        For a caller that did not find it in `_applications`, which lists only
        the ones that did. Only `-25204` counts against it: that is a process
        that is hung or gone, where any other answer is still an answer.
        """
        application = self._ax.AXUIElementCreateApplication(pid)
        err, _role = self._copy(application, self._ax.kAXRoleAttribute)
        return err != _AX_CANNOT_COMPLETE

    def _delivered_anyway(self, node, err):
        """Whether an action AX gave up waiting on did reach its application.

        `-25204` says no reply came in time. An action that opens a modal
        alert gets exactly that: the handler runs the alert's own event loop
        and does not return until it is dismissed, so a click that worked was
        reported as refused. Measured: the press answered after 1.5 s with the
        alert on screen.

        The application is asked for its role to tell that from a hang. Under
        a modal loop it answers at once, and since it takes requests in order,
        answering a later one means it took this one. One that is hung or gone
        does not answer, and the refusal stands.
        """
        if err != _AX_CANNOT_COMPLETE:
            return False
        pid = self._pid(node)
        if pid is None:
            return False
        return self.application_answers(pid)

    def _pid(self, node):
        """The process an AX element belongs to, or None.

        PyObjC answers `AXUIElementGetPid(node, None)` with an `(error, pid)` pair --
        measured: `(0, 690)` for Terminal -- where the C function writes through a
        pointer, so the pair is unwrapped here. The bare-value case is kept for a
        binding that decides to return one instead.
        """
        try:
            result = self._ax.AXUIElementGetPid(node, None)
        except Exception:  # noqa: BLE001 - an element with no process
            return None
        if isinstance(result, tuple):
            err, pid = result
            return None if err else pid
        return result

    def _parent(self, node):
        """The containing AX element, or None at a root."""
        err, parent = self._copy(node, self._ax.kAXParentAttribute)
        return None if err or parent is None else parent

    def _same(self, first, second):
        """Whether two AX references are the same element.

        CoreFoundation equality, which is what AX offers and what PyObjC's `==`
        implements: two references to one element are different Python objects as
        often as not, so comparing the references themselves would answer False about
        an element and itself.
        """
        try:
            return bool(first == second)
        except Exception:  # noqa: BLE001 - a reference that will not compare
            return first is second

    def _ax_children(self, node):
        """The raw children of one raw AX node, or nothing where there are none."""
        err, children = self._copy(node, self._ax.kAXChildrenAttribute)
        if err or not children:
            return []
        return list(children)

    def _children(self, item):
        """The child *Elements* of an `Element` or of the desktop root.

        Two shapes, because the root is synthetic: a `_Desktop` has applications
        where an AX element has AX children. Everything above treats the two
        identically, which is what lets one breadth-first walk cover a desktop.
        """
        if isinstance(item, _Desktop):
            return self._applications()
        session = getattr(item, "_session", None)
        return [Element(node, self, session) for node in self._ax_children(item.node)]

    def _unvisited_children(self, item, ancestry):
        """`item`'s children, minus any that is one of its own ancestors.

        AX trees report cycles: a pane whose `AXChildren` includes the window
        it sits in, a toolbar listing its own parent. `ancestry` is the raw
        nodes from the search root down to `item`, and a child in that set is
        a step back up rather than a step down -- following it would walk the
        same subtree forever.

        One place rather than two, because the *depth* check needs exactly
        the same answer as the walk. It asks "is there anything below this
        node that was cut off", and a node whose only child is an ancestor
        has nothing below it at all -- so filtering there too is what keeps a
        complete search from reporting itself truncated. `_Desktop` has no
        node of its own, hence the None that is skipped rather than compared.
        """
        return [
            child
            for child in self._children(item)
            if not any(
                seen is not None and self._same(child.node, seen) for seen in ancestry
            )
        ]

    def _window_node(self, node):
        """The AX window `node` sits in, or None.

        Walked upwards by *role* rather than by an attribute, because AX publishes no
        "which window am I in": the containing toplevel is the nearest ancestor whose
        role is `AXWindow`. Bounded by `_MAX_DEPTH` so a tree reporting a cycle cannot
        spin this, and it answers for a window element too, since the walk starts at
        `node` itself.
        """
        current = node
        for _ in range(_MAX_DEPTH):
            err, role = self._copy(current, self._ax.kAXRoleAttribute)
            if not err and role == "AXWindow":
                return current
            parent = self._parent(current)
            if parent is None:
                return None
            current = parent
        return None

    def _window_showing(self, node):
        """Whether the window holding `node` is on screen, or None undecided.

        Three answers rather than two, and None is the one that matters: an element
        whose containing window is not in the window server's on-screen list -- a
        hidden application's window, a Dock or menu-bar element, anything whose frame
        the join cannot match -- cannot be judged from here, and `Element.visible`
        turns that into "visible" rather than into a false "hidden".

        A minimized window is the one absence that *can* be judged, and it is
        asked of the window itself. The on-screen list is built with
        `kCGWindowListOptionOnScreenOnly`, so a minimized window is simply not in
        it -- the `kCGWindowIsOnscreen` read below never sees a False -- and the
        join fell through to None, which `visible` reads as showing. Measured
        live: a button held across `minimize_window` kept answering
        `visible == True`, and a `visible=True` search went on returning it.
        `kAXMinimizedAttribute` is the window's own statement, the attribute
        `minimize_window` writes, and a read of it that fails or is absent
        leaves the answer undecided exactly as before.
        """
        window = self._window_node(node)
        if window is None:
            return None
        pid = self._pid(window)
        frame = self._frame(window)
        if pid is not None and frame is not None:
            for entry in self._onscreen():
                if (
                    entry.get("kCGWindowOwnerPID") == pid
                    and self._bounds(entry) == frame
                ):
                    return bool(entry.get("kCGWindowIsOnscreen"))
        err, minimized = self._copy(window, self._ax.kAXMinimizedAttribute)
        if not err and minimized is True:
            return False
        return None

    def _ax_window_match(self, window):
        """`(node, ambiguous, unreadable)` for a `Window` handle.

        Three answers behind "no match", because they are not the same news.
        `ambiguous` is the structural one below. `unreadable` is the
        *transient* one: the application's `kAXWindowsAttribute` read itself
        failed -- `kAXErrorCannotComplete` from a process busy in its own
        handler, measured on the live machine -- which says nothing about
        which windows it has. Collapsed into "no match" it became a
        permanent refusal: `activate_window` raised `CapabilityUnsupported`
        for it, and `Session.focus_window` gives up on that type at once
        rather than retrying, so a focus that would have worked a tenth of
        a second later returned False. Reported separately, the same
        failure takes the retryable `PyGUITestError` path, and only a read
        that *succeeded* and named no matching window still refuses for
        good.

        Resolved through the join in the other direction: the handle is a window
        number, so the AX element is the one in that process whose frame matches the
        entry's rectangle. Measured: the two agree exactly -- Terminal at 153, 79,
        877x499 both ways -- which is what makes this lookup work at all. Where an
        application's own window list is malformed (measured: Finder answers
        `kAXWindowsAttribute` with an `AXScrollArea`) there is simply no match, so a
        write is refused rather than aimed at the wrong element.

        The rectangle is the only join available, and it is not an identity:
        two windows of one application can occupy the same frame -- two
        documents opened at the same position, a window and a panel sized to
        it. The first match used to win, which for `close_window` means
        pressing *a* close button and possibly closing the other window. A
        rectangle shared by two or more AX windows is therefore reported as
        ambiguous rather than resolved, which is what `_require_ax_window`
        turns into a refusal naming that reason.

        "Shared" is measured with `_close`'s tolerance on both sides, not
        exactly. The tolerance exists because AX and the window server can
        disagree by a rounding step while a write settles, and a window that
        is one point off the handle's rectangle is as much a candidate as
        one that matches it exactly -- so an exact match and a near one are
        two plausible windows, and preferring the exact one would resolve a
        handle the lookup cannot actually tell from its neighbor. A twin
        the tolerance *cannot* distinguish from the window a caller holds is
        a twin a `close_window` could press the wrong button on; the
        refusal has to cover it.

        Counted on the window server's side as well, which is the half AX
        cannot answer for: a lone AX candidate is only unambiguous if it is
        plausible for *one* of the process's windows. Two documents at one
        rectangle where AX will not read one of their frames leave a single
        readable candidate -- the other document's -- and the first match
        rule would have handed it back for either handle, which for
        `close_window` means pressing the wrong document's close button and
        for `_write_frame` means moving the wrong window. Refreshing the
        server's list cannot help: both handles are still at that one
        rectangle. So a candidate that is as close to another visible
        window of the same process as it is to this handle's is ambiguous
        too, and refused the same way.
        """
        entry = self._entry_for(window.handle)
        if entry is None:
            return None, False, False
        pid = window.pid if window.pid is not None else entry.get("kCGWindowOwnerPID")
        frame = self._bounds(entry)
        if pid is None or frame is None:
            return None, False, False
        err, windows = self._copy(
            self._ax.AXUIElementCreateApplication(pid), self._ax.kAXWindowsAttribute
        )
        if err:
            # Only a failure of the *attempt* is retryable. An application
            # that does not publish `kAXWindowsAttribute` at all answers
            # -25205, and a stale element -25202: no number of retries
            # changes either, and reporting them as transient had
            # `focus_window` retrying a refusal it should give up on.
            return None, False, err in _AX_TRANSIENT
        if not windows:
            return None, False, False
        plausible = [
            (node, candidate)
            for node in windows
            if (candidate := self._frame(node)) is not None and _close(candidate, frame)
        ]
        if len(plausible) > 1:
            return None, True, False
        if not plausible:
            return None, False, False
        node, candidate = plausible[0]
        if self._twinned(pid, window.handle, candidate):
            return None, True, False
        return node, False, False

    def _twinned(self, pid, handle, frame):
        """Whether another window of `pid` is as plausible for `frame`.

        The window server's side of `_ax_window_match`'s ambiguity check:
        one of the process's *other* windows whose rectangle `_close`
        cannot tell from the AX candidate's, so the candidate answers for
        two handles and the join cannot say which. The handle asked about
        is skipped by window number rather than by rectangle, which is the
        one identity the server does supply.

        Counted over the *full* server list, not the on-screen one, and
        filtered to `_window_like` rather than to what a person can see. A
        minimized window keeps its entry, its bounds and its place in
        `kAXWindowsAttribute`, so it is as plausible an AX candidate as any
        other -- and when its own AX frame is the only readable one of the
        pair, it is the candidate the match would hand back for the
        *visible* window's handle. Scanning only the visible entries made
        exactly that twin invisible to this check, so `close_window` on the
        visible window could press the minimized one's close button. Other
        processes and helper surfaces stay out, as before.
        """
        for entry in self._all():
            if entry.get("kCGWindowOwnerPID") != pid or not self._window_like(entry):
                continue
            if entry.get("kCGWindowNumber") == handle:
                continue
            other = self._bounds(entry)
            if other is not None and _close(other, frame):
                return True
        return False

    def _require_ax_window(self, window, capability, what):
        """The AX element for `window`, or a typed refusal naming what was asked.

        The cached enumerations are dropped *before* the match, not only after
        the write (`_write_frame` does that too). The join matches the AX
        window against the window server's rectangle, and a rectangle read
        up to `_SNAPSHOT_SECONDS` ago describes where the window was then:
        a `windows()` listing taken just before the user -- or the
        application itself -- moved the window leaves a cached frame that
        matches nothing, so the write is refused with "no AX window matches
        its handle" for a window that is plainly there, or matches a
        *neighbor* that has since moved onto the stale rectangle. A write
        is the one place a wrong answer acts on the desktop, so it pays for
        a fresh enumeration rather than trusting a quarter-second-old one.

        A `kAXWindowsAttribute` read that *failed* raises the retryable
        `PyGUITestError` rather than a `CapabilityUnsupported`, which is
        the distinction `_ax_window_match` reports it for: a process busy
        in its own handler is not a process without windows, and a caller
        that tries the move or the close again a moment later is right to.
        """
        self._forget_windows()
        node, ambiguous, unreadable = self._ax_window_match(window)
        if unreadable:
            raise PyGUITestError(
                f"could not {what} {window!r}: reading its application's AX "
                "window list failed, so the window behind this handle could "
                "not be found -- transient, and worth trying again"
            )
        if ambiguous:
            raise CapabilityUnsupported(
                capability,
                self.name,
                f"could not {what} {window!r}: two or more of that "
                "application's AX windows report the same rectangle, which is "
                "the only thing a window number can be matched on here, so "
                "the one behind this handle cannot be told from its "
                "neighbor -- refused rather than aimed at a guess",
            )
        if node is None:
            if self._entry_for(window.handle) is None:
                raise WindowNotFound(f"no window with id {window.handle!r}")
            raise CapabilityUnsupported(
                capability,
                self.name,
                f"could not {what} {window!r}: no AX window matches its handle, so "
                "there is nothing to write to",
            )
        return node

    def _write_frame(self, window, attribute, value, capability, what, field):
        """Write one AX `AXValue` onto a window, or refuse naming why.

        The value is built by the caller, which is where the type belongs: a
        position is `kAXValueCGPointType` around a `CGPoint`, a size is
        `kAXValueCGSizeType` around a `CGSize`, and deriving which of the two
        from the *attribute* -- by comparing it against `kAXPositionAttribute`
        -- is a comparison this backend should not have to make at all.
        Measured while testing: it is also a comparison that silently takes the
        wrong branch when the two attribute objects are not the same object,
        which a fake can arrange and no belief about a binding should depend on.

        The window caches are dropped on the way out, because a caller that has
        just moved a window is about to ask where it is: `_forget_windows`
        carries the measurement that made this necessary. Dropping them is not
        enough on its own, though -- a fresh enumeration can still predate the
        write by a few tens of milliseconds -- so a write that AX accepted is
        followed by `_await_window_server`, which `_WRITE_SETTLE` measures.
        """
        node = self._require_ax_window(window, capability, what)
        entry = self._entry_for(window.handle)
        before = self._bounds(entry) if entry is not None else None
        err = self._set(node, attribute, value)
        self._forget_windows()
        if err:
            raise CapabilityUnsupported(
                capability,
                self.name,
                f"could not {what} {window!r}: AX answered {err}",
            )
        self._await_window_server(window.handle, node, before, field)

    def _await_window_server(self, handle, node, before, field):
        """Wait, briefly, until the window server reports the frame AX just took.

        Returns once the window's CoreGraphics rectangle and its AX frame agree
        within `_close`'s tolerance, or when `_WRITE_SETTLE` runs out. The
        timeout is a return and not a refusal: the application accepted the
        write, and a report that is late does not undo it -- what follows
        simply meets the gap `_WRITE_SETTLE` describes, as every read did
        before this wait existed. An AX frame that cannot be read leaves
        nothing to compare and returns at once for the same reason.

        `before` is the window server's rectangle from before the write, and
        it is what tells agreement from coincidence. A move of a point or two
        sits inside `_close`'s tolerance, so the *old* server rectangle
        already "agrees" with the new AX frame and the wait would return on
        its first look with the server still behind -- the very read
        `_WRITE_SETTLE` exists to spare. So while the server still reports
        what it reported before the write, the sides have not met, however
        close they are. The one exception is a write that changed nothing:
        AX reads back the frame the server already had, nothing is coming,
        and that returns at once.

        Progress is judged on `field` -- the half of the frame this write
        changed, "position" for a move and "size" for a resize -- rather
        than on the rectangle as a whole, because the two halves can be
        published separately. A resize that AX had already taken but the
        server had not can land *during* a one-point move: the server's
        rectangle then differs from `before` (the height is new) and sits
        within tolerance of the AX frame (the move is a point), so the wait
        returned with the move itself still unpublished and the next
        `geometry()` answered the old x. The other half moving is not this
        write's news.

        The caches are dropped on the way out whichever way it ends, so the
        next read enumerates afresh rather than inheriting a snapshot taken
        mid-wait.
        """
        deadline = time.monotonic() + self._WRITE_SETTLE
        changed = slice(0, 2) if field == "position" else slice(2, 4)
        try:
            while True:
                frame = self._frame(node)
                entry = self._entry_for(handle)
                bounds = self._bounds(entry) if entry is not None else None
                if frame is None or frame == before:
                    return
                if (
                    bounds is not None
                    and _close(bounds, frame)
                    and (before is None or bounds[changed] != before[changed])
                ):
                    return
                if time.monotonic() >= deadline:
                    return
                time.sleep(self._WRITE_POLL)
                self._forget_windows()
        finally:
            self._forget_windows()


def _contains(frame, x, y) -> bool:
    """Whether `(x, y)` falls inside an `(x, y, width, height)` rectangle.

    `base.rect_contains` under this module's historical name: `window_at`
    and `_covering` ask the same question of the same kind of rectangle,
    and the edge-ownership rule they share with every other backend's hit
    test now lives once, in base.py, for the reason its docstring gives.
    """
    return rect_contains(frame, x, y)


def _close(first, second, tolerance: int = 2) -> bool:
    """Whether two rectangles are the same window, allowing a point or two.

    Between the moment an AX write lands and the moment AX and the window server
    agree about it, the two sources can differ by a rounding step -- and the join
    resolves a window by matching one against the other. Two *real* windows of one
    process are never within a tolerance of each other without overlapping outright,
    so this cannot silently address the wrong window, and the alternative is a write
    that fails because the rectangle it just set has not been reported everywhere yet.
    """
    return all(abs(a - b) <= tolerance for a, b in zip(first, second, strict=False))


def _raw_role(element) -> str:
    """One element's AX role name, which is what `_ax_roles` filters on.

    The untranslated name -- "AXButton" rather than "push button" -- because the
    table's keys are AX's own names. Read through the element's own cache, since a
    search asks this once per visited element and the walk is the expensive part.
    """
    return element._read(element._ax.kAXRoleAttribute, "")


if TYPE_CHECKING:

    def _conforms(element: Element) -> _ElementInterface:
        """Check, statically only, that `Element` satisfies the interface.

        `Session.element` and the widget finders are annotated with
        `base.Element`, so this class is what makes those annotations true. Renaming
        or dropping a member would otherwise surface as a type error in whoever called
        it, a module away from the cause -- the same guard `uia.py` and `atspi.py`
        keep.
        """
        return element
