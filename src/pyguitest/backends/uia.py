"""Windows elements: the UIA control types, and UI Automation itself.

Two layers in one module, because they are one subject. The first is a
**table**: every UI Automation control type, mapped to the role name this
package reports for it. Data -- written from the documentation, checkable on
any machine, and the part that says why a Windows role vocabulary is not
at-spi's. The second is `UiaBackend`: element search, element actions, element
geometry and hit-testing, which is the one half of Windows support that needs
COM, and therefore the half behind the `windows` extra.

`atspi.py` is the same backend on Linux, and the thing to read this against:
`Element` here wraps an `IUIAutomationElement` where that one wraps a dogtail
Node, `_build_predicate` answers the same question the same way, `extents` and
`element_at` make the same decisions about screen coordinates, and
`Element.double_click` delegates to the session for the same reason. The
differences are of exactly two kinds -- UIA's vocabulary (control types and
control patterns, where at-spi has roles and actions) and COM's failure mode
(a property read that answers an HRESULT rather than raising) -- and where
either shows through, this module says so.

This has driven real controls on interactive Windows 10 and 11 desktops;
docs/validation.md has what was measured. An SSH session is not on an
interactive window station, so there the desktop element has no children and
every search correctly returns nothing.

Three things the first real provider settled:

- Every `UIA_*` id is named as the documentation names it, so a reader
  checking one against the SDK has nothing to translate. Still a hedge, and
  still worth it: a wrong id narrows a search too little rather than failing,
  so the client-side predicate is what keeps the answer right.
- Every `Current*` property is read two ways -- as an attribute and as
  `get_Current*()`. **Measured: comtypes binds the attribute form, and
  `get_CurrentName` does not exist on the generated class.** The method branch
  in `_current` is therefore dead code against this comtypes, and is kept only
  because nothing documents the binding as stable. See `_current`.
- **A NULL COM pointer is not `None`**, which several "or None where there is
  none" contracts here were written as though it were. `_null_to_none` is the
  fix and carries the detail; it is the one bug a fake COM client structurally
  could not have exposed.

`_connection` is the seam the tests replace, and unlike `_winapi`'s DLL
accessors it hands back an *object*: COM's vtables come from the type library
at runtime, so there are no signatures here to declare, and a client module
without an `IUIAutomation` is not a state worth being able to construct.

What this backend deliberately does **not** serve:

- **`windows()` and every `WINDOW_*` capability.** `win32` owns that family.
  The objects UIA could hand back are elements rather than window handles, so
  every placement or state call granted here would have nothing to point at.
- **`WINDOW_EVENTS`.** UIA has a real event model -- handlers on the client,
  fed by a message pump this backend does not own -- and it is a later phase,
  the same answer `win32` gives for its own.
- **`sync()`.** No injection happens here at all, so `INPUT_SYNC` is not
  claimed; `Win32Backend` explains why it withholds it on the half that does.

The table below is a translation, and a translation is where the interesting
part lives -- a role string from a Windows session is *this* package's at-spi
spelling, chosen here, not a name the platform uses:

- **UIA has no push button versus toggle button.** There is one control type
  for both, and the difference is a control *pattern*: an element that also
  answers `TogglePattern` is what at-spi calls a `toggle button`, and
  `_CONTEXT_CONTROL_TYPES` is where that is asked.
- **UIA `Text` is at-spi's `label`.** at-spi splits static text into `label`
  (a caption) and `text` (a text body); UIA has one Text control type for
  both, and this backend maps it to `label` flatly. Measured across four
  frameworks and UWP, every Text control is a caption, and the Text pattern
  does not separate the two -- UWP TextBlock captions publish it too -- so a
  body is an `entry` (Edit) or a `document frame` (Document) and `text` has
  no Windows spelling at all.
- **`Pane` is at-spi's `panel` only most of the time.** A UIA pane is also
  what at-spi would call a `scroll pane`, a `viewport` or a `filler`
  depending on what it contains; there is no scroll-pane control type,
  because scrolling is a pattern here rather than a kind of widget.
- **The menu-item family is one control type too.** An item that answers
  `TogglePattern` is a `check menu item`, by the same rule; nothing tells a
  `radio menu item` apart, so that role has no Windows spelling.

Five of the values below are real at-spi role names that `roles.py` has no
constant for -- `calendar`, `menu bar` and `tool tip` among them. They are
spelled here rather than added to `Role`, because `Role` is the vocabulary a
caller types and these five are produced by this one table. Three others are
control types at-spi has no role for at all; the two sets below say which is
which, and a test checks that they are the only values not in `Role`.
"""

from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, Any

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    ElementNotActionable,
    ElementNotFound,
    PyGUITestError,
)
from ..roles import Role, spellings
from . import _winapi
from .base import (
    GUIBackend,
    SharedElement,
    click_by_pointer,
    numeric_value,
    rect_contains,
    require_click_route,
    resolve_click_route,
)
from .base import matches_text as _matches_text

if TYPE_CHECKING:
    # Imported for annotations only: Session.element and the widget finders are
    # annotated with base.Element, and this is what keeps that annotation true.
    from .base import Element as _ElementInterface

__all__ = ["UiaBackend", "Element", "available"]

_UIA_ROLES = {
    50000: Role.PUSH_BUTTON,
    # at-spi has a calendar role; this package has no constant for it.
    50001: "calendar",
    50002: Role.CHECK_BOX,
    50003: Role.COMBO_BOX,
    # A UIA Edit is an editable field, so `entry` rather than `text`: at-spi
    # distinguishes them by whether the text can be typed into.
    50004: Role.ENTRY,
    50005: Role.LINK,
    50006: Role.IMAGE,
    50007: Role.LIST_ITEM,
    50008: Role.LIST,
    50009: Role.MENU,
    50010: Role.MENU_BAR,
    50011: Role.MENU_ITEM,
    50012: Role.PROGRESS_BAR,
    50013: Role.RADIO_BUTTON,
    50014: Role.SCROLL_BAR,
    50015: Role.SLIDER,
    50016: Role.SPIN_BUTTON,
    50017: Role.STATUS_BAR,
    50018: Role.PAGE_TAB_LIST,
    50019: Role.PAGE_TAB,
    # Text is a caption, flatly. Measured on Windows 10 across four
    # frameworks: a Win32 STATIC, a WPF TextBlock, a WPF Label and a
    # WinForms Label are all control type 50020, while every text body is
    # Edit (50004, `entry`) or Document (50030, `document frame`) -- and
    # the Text pattern cannot tell the two apart, because UWP/XAML
    # TextBlock captions all publish it (measured over the Settings app:
    # twelve of twelve True). So there is no `text` on Windows at all, the
    # honest answer -- a body is an entry or a document frame.
    50020: Role.LABEL,
    50021: Role.TOOL_BAR,
    50022: Role.TOOL_TIP,
    50023: Role.TREE,
    50024: Role.TREE_ITEM,
    50025: "custom",
    50026: Role.PANEL,
    # The draggable part of a scroll bar. at-spi reports the scroll bar and
    # its value and never the thumb as an element of its own, so this has no
    # counterpart role and keeps its own UIA name -- mapping it onto
    # Role.SCROLL_BAR would make find_elements(role=SCROLL_BAR) return the bar
    # *and* its thumb here and only the bar on Linux.
    50027: "thumb",
    # A grid that supports the Grid pattern; at-spi's `table` covers both.
    50028: Role.TABLE,
    # One per row in practice, which is at-spi's `table row` -- at-spi
    # reports cells and rows separately, UIA reports the row.
    50029: Role.TABLE_ROW,
    50030: Role.DOCUMENT_FRAME,
    50031: Role.PUSH_BUTTON,
    50032: Role.WINDOW,
    50033: Role.PANEL,
    # A container for column headers, not a text heading: `Role.HEADING` is
    # a different thing and is not what a UIA Header maps to.
    50034: "header",
    50035: Role.TABLE_COLUMN_HEADER,
    50036: Role.TABLE,
    50037: "title bar",
    50038: Role.SEPARATOR,
    50039: "semantic zoom",
    50040: Role.TOOL_BAR,
}
"""UIA control type id -> the role string this package reports for it.

Every id from 50000 to 50040, with no gaps: the range is contiguous in the
UIA documentation, and a test asserts that rather than trusting it.
"""

_UNKNOWN_ROLE = "unknown"
"""The role for a control type this table does not know.

`ATSPI_ROLE_UNKNOWN` is a real at-spi role and this is its name, so unlike the
five above it is neither a name without a constant nor a name at-spi lacks --
it is what at-spi itself says about a widget whose role it cannot tell. The
range above is total over the documented ids, so this can only be reached by a
provider reporting something outside it, which is a genuine "the provider did
not answer" rather than a mismatch to be papered over.
"""

_ATSPI_NAMES_WITHOUT_CONSTANTS = frozenset({"calendar", "header"})
"""Values that are real at-spi role names with no `Role` constant beside them.

Two of the fifty-odd names at-spi can report have no constant in `roles.py`,
because nothing has yet needed to ask for them by name. The set shrinks as
that stops being true: `"table column header"` left it when a live WinDirStat
session needed one -- `gui.element(role="table column header", name="Bytes")`
was the only way to reach a sortable list's own column headers -- and
`Role.TABLE_COLUMN_HEADER` now names what UIA's `HeaderItem` (id 50035)
already reported. `"menu bar"` and `"tool tip"` followed the same road out:
every backend produced those exact strings (at-spi natively, `AXMenuBar` and
`AXHelpTag` on macOS, ids 50010 and 50022 here) while only a raw string could
ask, so `Role.MENU_BAR` and `Role.TOOL_TIP` name them now.
"""

_NO_ATSPI_COUNTERPART = frozenset({"custom", "semantic zoom", "thumb", "title bar"})
"""Values at-spi has no role for at all.

Four control types describe something the at-spi vocabulary does not name: a
provider that implements no standard control type, the Windows 8 start
screen's zoom-out control, a scroll bar's draggable thumb, and a window's
title bar. The UIA name, lower-cased into the style of the others, is the
honest answer; mapping them onto a real role name would claim a match that
will not happen, and `unknown` would claim the provider never answered -- see
`_UNKNOWN_ROLE`, which is what that name is kept for.

The thumb is the one where the wrong answer is not merely unhelpful but
divergent: it is a *child* of the scroll bar it belongs to, so calling it a
scroll bar would make `find_elements(role=SCROLL_BAR)` report two elements
per scroll bar on Windows and one on Linux.
"""

# -- the UIA vocabulary ----------------------------------------------------
#
# Named as Microsoft's documentation names it, for the same reason `_winapi`'s
# constants are: a reader checking one against uiautomationclient.h should have
# nothing to translate first. Only the ids this backend uses are here -- the
# module has no opinion about the eighty it does not.

UIA_BoundingRectanglePropertyId = 30001
"""The element's screen rectangle, as left/top/right/bottom."""

UIA_ProcessIdPropertyId = 30002
"""The process hosting the element."""

UIA_ControlTypePropertyId = 30003
"""The element's control type: one of the ids in the table above."""

UIA_NamePropertyId = 30005
"""The element's accessible name -- a button's label, a field's caption."""

UIA_ClassNamePropertyId = 30012
"""The provider's window class -- how a Win32 popup menu (#32768) is known."""

UIA_IsEnabledPropertyId = 30010
"""Whether the element accepts input, rather than being greyed out."""

UIA_HelpTextPropertyId = 30013
"""The element's help text: at-spi's description, and often a tooltip."""

UIA_NativeWindowHandlePropertyId = 30020
"""The element's HWND, for the reads UIA cannot answer and user32 can.

Zero for the many elements that are not windows of their own -- WPF and
modern toolkits draw client-side -- but a *top-level* always has one, which
is what `_hwnd_is_dialog` needs it for."""

UIA_IsOffscreenPropertyId = 30022
"""Whether the element is scrolled out of view. The inverse of `visible`."""

UIA_IsTogglePatternAvailablePropertyId = 30041
"""Whether the element publishes the Toggle pattern.

Read through `GetCurrentPropertyValue` -- pattern availability is a property
with no `Current*` attribute of its own -- and what tells a toggle button
apart from a push button: both are the Button control type, and only one of
them answers Toggle. See `_CONTEXT_CONTROL_TYPES`."""

UIA_WindowIsModalPropertyId = 30077
"""Whether a Window-type element is modal.

The Window pattern's modality, read through `GetCurrentPropertyValue` for the
same reason as the pattern-availability id above. One of the two facts that
make a Window a `dialog` -- see `_CONTEXT_CONTROL_TYPES`."""

UIA_InvokePatternId = 10000
"""The pattern a button publishes: `Invoke` is its "I have been pressed"."""

UIA_ValuePatternId = 10002
"""The pattern an editable field publishes: `SetValue` and `CurrentValue`."""

UIA_RangeValuePatternId = 10003
"""The pattern a slider, spinner or progress bar publishes: a number."""

UIA_ExpandCollapsePatternId = 10005
"""The pattern a dropdown or a tree item publishes."""

UIA_SelectionItemPatternId = 10010
"""The pattern a list item, tab or menu entry publishes: `Select`."""

UIA_TextPatternId = 10014
"""The pattern a document or a read-only text body publishes."""

TextPatternRangeEndpoint_Start = 0
TextPatternRangeEndpoint_End = 1
"""Which end of a text range `MoveEndpointByRange` moves, and to which."""

UIA_TogglePatternId = 10015
"""The pattern a check box or a switch publishes: `Toggle`, plus its state."""

UIA_ScrollItemPatternId = 10017
"""The pattern that scrolls an element into view."""

UIA_LegacyIAccessiblePatternId = 10018
"""The MSAA compatibility pattern, whose default action is often a click."""

TreeScope_Children = 2
"""`FindAll`: the element's immediate children."""

TreeScope_Descendants = 4
"""`FindAll`: everything below the element, the element itself excluded."""

ToggleState_Off = 0
ToggleState_On = 1
ToggleState_Indeterminate = 2
"""`TogglePattern`'s three answers, in the order the documentation lists them."""

ExpandCollapseState_Collapsed = 0
ExpandCollapseState_Expanded = 1
ExpandCollapseState_PartiallyExpanded = 2
ExpandCollapseState_LeafNode = 3
"""`ExpandCollapsePattern`'s four answers. PartiallyExpanded is a Windows
Explorer-style tree node showing some but not all of its children -- read as
expanded here, the same way a real user would describe it; LeafNode is a
node with nothing to expand, which is what `expandable` refuses on."""

UIA_E_ELEMENTNOTAVAILABLE = -2147220991
"""`0x80040201` as the signed value a `COMError`'s `hresult` carries.

UIA's "the element this call was about no longer exists" -- the one COM
failure whose identity matters here, because it is an answer about the
element rather than about the call. See `_element_gone`."""

_PATTERN_INTERFACES = {
    "invoke": (UIA_InvokePatternId, "IUIAutomationInvokePattern"),
    "value": (UIA_ValuePatternId, "IUIAutomationValuePattern"),
    "range value": (UIA_RangeValuePatternId, "IUIAutomationRangeValuePattern"),
    "expand collapse": (
        UIA_ExpandCollapsePatternId,
        "IUIAutomationExpandCollapsePattern",
    ),
    "selection item": (
        UIA_SelectionItemPatternId,
        "IUIAutomationSelectionItemPattern",
    ),
    "text": (UIA_TextPatternId, "IUIAutomationTextPattern"),
    "toggle": (UIA_TogglePatternId, "IUIAutomationTogglePattern"),
    "scroll item": (UIA_ScrollItemPatternId, "IUIAutomationScrollItemPattern"),
    "legacy": (UIA_LegacyIAccessiblePatternId, "IUIAutomationLegacyIAccessiblePattern"),
}
"""Pattern key -> its id, and the interface name its methods live on.

The pattern is fetched by id and then asked for that interface, which is the
documented two-step. `GetCurrentPatternAs(riid)` would do both in one call and
is not usable from here: its `riid` is a pointer to a GUID that comtypes binds
as an out-parameter a Python caller has no natural way to pass.
"""

_ACTIONS = {
    "invoke": ("invoke", "Invoke"),
    "toggle": ("toggle", "Toggle"),
    "select": ("selection item", "Select"),
    "expand": ("expand collapse", "Expand"),
    "collapse": ("expand collapse", "Collapse"),
    "scroll into view": ("scroll item", "ScrollIntoView"),
    "do default action": ("legacy", "DoDefaultAction"),
}
"""Action name -> (pattern key, the method on that pattern that performs it).

These are the actions `Element.actions` reports and `Element.do_action`
performs, and they are UIA's names for UIA's mechanisms rather than at-spi's
for at-spi's: a Windows session has no Action interface to be asked what a
widget offers, so a pattern either exists or it does not. `Element.do_action`
also accepts at-spi's spelling of the first one -- a script written against
the Linux backend says `click`, and UIA's Invoke pattern is what that means.
"""

_ACTION_ALIASES = {
    "click": "invoke",
    "press": "invoke",
    "activate": "invoke",
}
"""at-spi action spellings -> the UIA action that means the same thing."""

_CLICK_IS_AN_EXPAND = frozenset({Role.COMBO_BOX})
"""Roles where `Element.click` means "open the list", and does it the widget's way.

A combo box is the one widget where the two vocabularies disagree about what a
click *is*, and it is UIA's fault rather than the widget's: a combo box
publishes `ExpandCollapsePattern` and nothing else usable -- no Invoke, and a
`LegacyIAccessible` default action that is *advertised and then refused*, so
`gui.dropdown(...).click()` had no working route on Windows at all while the
same line reaches a GTK combo box on Linux through AT-SPI's own `press` action.

Measured live, 2026-09-26, by the recorder's
`scripts/win32-live-capture-check.py`. It recorded a real click on the probe
window's combo box, generated `gui.dropdown(...).click()` for it, and the replay
died with::

    the do default action pattern failed on this element:
    (-2146233079, ...)

`0x80131509` is .NET's `InvalidOperationException`, which WinForms'
`AccessibleObject` raises from the members it declares no action for -- so the
pattern probe answers ("do default action" is in the element's own `actions`
list) and the call then fails. There is no way to tell that apart from a real
refusal by looking at the HRESULT in general, which is why the fix is an
ordering rather than an exception list: for *this* role the widget's own
ExpandCollapse is tried before the MSAA shim, and a combo box that offers no
ExpandCollapse still reaches the shim below it.

Deliberately only a combo box, and not "any element publishing
ExpandCollapse": a tree item publishes that same pattern and its click means
*select this row* -- opening it is `expand()`, or a double click, and widening
this set would quietly rewrite every recorded tree click. A menu entry that
opens a submenu is the other element whose click is an expand, and it has a
rule of its own in `Element.click`: its Invoke has to be passed over too.
"""

_CLICK_IS_A_SELECTION = frozenset(
    {Role.LIST_ITEM, Role.TREE_ITEM, Role.TABLE_ROW, Role.TABLE_CELL}
)
"""Roles where a click selects, whatever Invoke or a default action answered.

Measured live on Windows 10 19045: Qt 6 publishes Invoke on every element it
has, and on an item of a list, tree or table it returns success and does
nothing. WinForms and WPF items do the same with the default action. So
`click()` reported a row as clicked that was never selected. Invoke is still
tried first where it is offered, because an item that carries an action of its
own means something by it.
"""

_POPUP_ANCHOR_SLACK = 16
"""Pixels a drop-down list may sit clear of its combo box and still be its.

A popup opens against its box -- under it, flipped above it at a screen
edge, or over it -- so the rectangles touch. The slack absorbs what pushes
them apart in practice: a drop shadow's margin, and the pixel drift a WPF
slide animation leaves between two reads of the same list (the recorder's
own drop-down matcher met the identical drift and matches by overlap for
the same reason). Deliberately far smaller than any plausible distance to a
*different* combo box's popup, which is what `_anchored_to_me` exists to
reject.
"""

_LIST_OPEN_TIMEOUT = 2.0
"""How long `Element.choose` waits for a drop-down's items to be published.

They do not exist until the list is on screen (WinForms, WPF and native Win32
alike), and the call that opens it can return first.
"""

_CHOICE_TIMEOUT = 0.4
"""How long each route to a drop-down's item is given to show in the control."""

_MENU_TIMEOUT = 0.4
"""How long a click on a menu opener waits for the menu to report the change.

A native Win32 menu reported itself open about 45 ms after the call returned,
and a second click made before then opened it again instead of closing it.
"""

_POLL_INTERVAL = 0.05
"""Seconds between reads while any of those waits runs."""

_DROPDOWN_DEPTH = 4
"""How far above an item its combo box is looked for: `list`, then the box."""

_ITEM_HOLDERS = (Role.COMBO_BOX, Role.LIST, Role.MENU_BAR)
"""What an item under it belongs to, so it is no loose drop-down's item."""

_MAX_DEPTH = 24
"""Descent limit for `element_at`, so a cyclic tree cannot spin forever.

The same figure and the same reason as `atspi._MAX_DEPTH`: deep enough for any
real widget hierarchy, and a tree that has not bottomed out by here is
malformed -- the element reached is still a truthful answer, just not the
deepest one.
"""

_ABSENT = object()
"""A default no COM property can return. See `Element.alive`."""


def _wait_until(answer, timeout):
    """Poll `answer()` until it is true or `timeout` runs out; its last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = answer()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(_POLL_INTERVAL)


def _null_to_none(pointer):
    """A COM interface pointer, with a NULL one turned into `None`.

    **A NULL COM pointer is not `None`.** It is an ordinary Python object
    wrapping address zero, so `if result is None` never fires for it, and
    every "or None where there is none" contract written that way was false.
    ctypes does define truthiness on a pointer as "not NULL", which is what
    this leans on, and the falsy case covers a real `None` as well -- so one
    guard answers both.

    Found live rather than by reading: `_parent` at the tree root came back as
    a null `IUIAutomationElement`, and `Element.parent` duly wrapped it, so a
    caller walking upwards got `Element('unknown', '')` where they were
    promised None. A fake COM client cannot reproduce that -- a Python
    stand-in returns None because that is what Python returns -- which is why
    this is the kind of bug the first real run exists to find.
    """
    return pointer if pointer else None


# -- the COM seam ----------------------------------------------------------

_UIAUTOMATION_CORE = "UIAutomationCore.dll"
"""The type library every interface and structure below comes from."""

_CLSID_CUIAUTOMATION = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
"""`CUIAutomation`'s documented CLSID: the class that serves `IUIAutomation`."""

_CLIENT_MODULE: Any = None
"""The generated `UIAutomationClient` module, once loaded -- never at import.

A module-level cache rather than one per backend, because the type library is
process-wide and a second backend should not generate it twice. Only a
*success* is cached: a machine where the load failed has to be able to try
again once whatever was missing is installed, which is the rule
`atspi.a11y_bus_probe` follows for a bus that had not started yet.

Tests replace this attribute -- `mock.patch.object(uia, "_CLIENT_MODULE",
fake)` -- which is why the seam is a value here rather than an import inside
the call.
"""


def comtypes_client():
    """`comtypes.client`, or None where comtypes is not installed.

    Imported inside the function and never at module scope: comtypes is a
    Windows library in practice, `import pyguitest` has to work everywhere, and
    a missing optional dependency is a condition to report rather than an
    ImportError to raise on the way in. Anything failing counts as the same
    answer -- comtypes refuses to import on some non-Windows builds with an
    OSError rather than an ImportError.
    """
    try:
        import comtypes.client as client
    except Exception:  # noqa: BLE001 - an unimportable comtypes is "no UIA"
        return None
    return client


def _initialize_com():
    """Put the calling thread in an apartment, so COM objects can be made in it.

    COM is initialized per *thread*, and comtypes can only ever do that for the
    thread that imported it. A `Session` built anywhere else -- a worker driving
    a second window in parallel, a test runner that dispatches onto a pool --
    would otherwise reach `CreateObject` with no apartment at all and be told
    "CoInitialize has not been called", which `_connection` can only report as
    this machine having no UI Automation: a per-thread state misread as a
    missing provider.

    Every failure is swallowed, and none of them is this function's to report.
    `RPC_E_CHANGED_MODE` -- the thread already being in the other apartment
    model, because the host application chose MTA -- is not an error at all
    here, since UIA is callable from either. Anything else that is genuinely
    wrong is wrong one line later too, where `CreateObject` runs into it and
    says so with the reason attached.
    """
    try:
        import comtypes
    except Exception:  # noqa: BLE001 - the same "no comtypes" comtypes_client sees
        return
    initialize = getattr(comtypes, "CoInitialize", None)
    if initialize is None:
        return
    try:
        initialize()
    except OSError:
        return


def client_module():
    """The generated `UIAutomationClient` bindings, or None.

    `comtypes.client.GetModule` reads `UIAutomationCore.dll`'s type library and
    generates the Python classes for every interface, structure and constant in
    it, then caches them in `comtypes.gen` -- a once-per-installation
    operation that later calls get for free. That is what makes `IUIAutomation`,
    the pattern interfaces and the `POINT` structure available by name: there
    is no comtypes equivalent of `_winapi`'s hand-declared prototypes, which is
    why this module has no prototypes in it.
    """
    global _CLIENT_MODULE
    if _CLIENT_MODULE is not None:
        return _CLIENT_MODULE
    client = comtypes_client()
    if client is None:
        return None
    try:
        _CLIENT_MODULE = client.GetModule(_UIAUTOMATION_CORE)
    except Exception:  # noqa: BLE001 - any failure at all means "no UIA here"
        return None
    return _CLIENT_MODULE


def available():
    """Whether UI Automation can be reached from this process.

    A type-library load rather than an import check, and the factory asks it
    before building anything: comtypes can be installed on a machine whose
    `UIAutomationCore.dll` will not register its typelib, and that condition is
    worth reporting (`_connection` spells it out) rather than discovering on
    the first element query. False on every host that is not Windows, since
    that is where the DLL lives.
    """
    return client_module() is not None


def _connection():
    """The (client module, `IUIAutomation`) pair this backend calls through.

    One function rather than two, because the pair is only ever useful
    together: a backend holding an interface module and no automation object
    would be half-constructed, and every method would have to ask which half
    was missing. This is the seam the tests replace.

    `CreateObject` with the documented CLSID and an explicit `interface=` is
    the shape the reference implementations use -- comtypes' `CreateObject`
    takes a CLSID string and asks the result for the interface -- and it means
    the COM object is created on the first query rather than when this module
    is imported.

    `_initialize_com` runs first because this may be any thread, and a thread
    with no apartment cannot create a COM object at all; its docstring has why
    that is not something comtypes has already done.
    """
    client = client_module()
    comtypes = comtypes_client()
    if client is None or comtypes is None:
        raise BackendUnavailable(
            "UI Automation is not reachable: comtypes is not installed, or "
            "UIAutomationCore.dll's type library could not be loaded. Install "
            "it with pip install 'pyguitest[windows]' -- the Windows element "
            "tree needs COM, and there is no other route to it"
        )
    _initialize_com()
    try:
        automation = comtypes.CreateObject(
            _CLSID_CUIAUTOMATION, interface=client.IUIAutomation
        )
    except Exception as exc:
        raise BackendUnavailable(
            f"COM refused to create CUIAutomation ({exc}); this session has no "
            "UI Automation provider, or COM is not usable in this process"
        ) from exc
    return client, automation


# -- reading, matching and pointing ----------------------------------------


def _current(obj, name, default=None):
    """One of UIA's `Current*` properties, or `default` where it is not there.

    Every one of them is a COM `[propget]`, and comtypes' generated class may
    expose that as an attribute (`element.CurrentName`) or as the raw method
    (`element.get_CurrentName()`). Which of the two it does is not something a
    document settles, and their spellings are the only difference -- both are
    one call -- so this tries the attribute and then the method, and answers
    `default` for everything else. A provider that refuses (a stale element, a
    property it does not implement) is a state every caller here has a sensible
    answer for.

    That is exactly why `default` matters where "no answer" and "a falsy answer"
    have to be told apart: `Element.alive` passes `_ABSENT`, which no property
    can return.
    """
    try:
        value = getattr(obj, name)
    except AttributeError:
        method = getattr(obj, "get_" + name, None)
        if method is None:
            return default
        try:
            return method()
        except Exception:  # noqa: BLE001 - a refused property is not an error
            return default
    except Exception:  # noqa: BLE001 - the same, from the property itself
        return default
    if callable(value):
        # A build that binds the member as a bound method: `getattr` succeeded
        # without calling COM, and this call is the cross-process one -- so it
        # refuses the way the get_ spelling's call does, and answers the same.
        try:
            return value()
        except Exception:  # noqa: BLE001 - a refused property is not an error
            return default
    return value


def _element_gone(exc):
    """Whether `exc` is UIA saying the element itself no longer exists.

    `comtypes.COMError` carries the failed call's HRESULT as a signed
    `hresult`, and `UIA_E_ELEMENTNOTAVAILABLE` is the one that means "the
    thing you asked about is gone" rather than "the asking failed". Read with
    `getattr` rather than by class, because this module never imports comtypes
    at module scope -- and because any exception carrying that hresult is
    making the same statement.
    """
    return getattr(exc, "hresult", None) == UIA_E_ELEMENTNOTAVAILABLE


def _owner_anchor(hwnd):
    """The root of `hwnd`'s owner chain, or None where it cannot be told.

    `GetWindow(GW_OWNER)` is Win32's answer to "which window does this
    popup belong to": a context menu's #32768 toplevel is owned by the
    window that opened it, and a submenu by that same window rather than
    by its parent popup -- so following the chain to its root gives one
    anchor shared by a window, its owned dialogs, and every level of its
    menu tree. None -- no hwnd on the element, user32 unreachable, or a
    chain deeper than the walk's bound (whose last hop would otherwise be
    handed back as a wrong anchor) -- means ownership cannot be told, and
    the caller keeps the candidate rather than refusing it: two windows of
    one process with menus open *simultaneously* is the rare shape this
    narrows, and "cannot tell" must not cost the common one its answer.

    A window with no owner at all anchors to itself. For the scope that is
    the right answer (a plain toplevel is its own root); for a popup
    candidate the caller reads self-anchoring as unverifiable instead --
    WPF parents a menu's popup to a window only when it can connect to the
    foreground window, so a menu opened from a background window is a
    desktop toplevel with a real HWND and no owner, and excluding it would
    hide exactly the items the search exists to reach.
    """
    if not hwnd:
        return None
    try:
        user32 = _winapi.user32()
        for _ in range(16):
            owner = user32.GetWindow(hwnd, _winapi.GW_OWNER)
            if not owner:
                return hwnd
            hwnd = owner
    except Exception:  # noqa: BLE001 - "cannot tell" keeps the candidate
        return None
    return None


def _runtime_key(node):
    """An identity for deduplicating one element reached by two walks.

    `GetRuntimeId` is UIA's own answer to "is this the same element" and the
    only one that survives two separate pointers to one provider. A node that
    refuses it falls back to pointer identity, which can only under-merge --
    the same element twice is a cosmetic duplicate, never a wrong answer --
    and only popup searches (`find_elements` with `within=`) take two walks
    at all.
    """
    try:
        return tuple(node.GetRuntimeId())
    except Exception:  # noqa: BLE001 - identity fallback, never an error
        return id(node)


def _same_element(node, key):
    """Whether `node`'s runtime identity reads as `key`; unreadable is False.

    The exclusion test `_popup_roots` asks about its own scope: False for an
    unreadable identity on purpose, since dropping a candidate it cannot
    identify would exclude a real popup, while keeping the scope itself is
    only ever a cosmetic self-answer the caller can also get from the
    subtree walk.
    """
    if key is None:
        return False
    try:
        return _runtime_key(node) == key
    except Exception:  # noqa: BLE001 - unreadable identity keeps the candidate
        return False


def _as_text(value):
    """One string property, with anything that is not a string read as none.

    A name or a help text is a string or it is not an answer: a provider that
    hands back a number -- or a list, or an object whose `__str__` is its own
    business -- has published nothing a caller's filter can be compared
    against, and passing it through made `_matches_text` raise `TypeError` out
    of a *search*, which is a crash where "this element does not match" is the
    honest answer. `Element.name` is documented as a string, so this is also
    what keeps that true.
    """
    return value if isinstance(value, str) else ""


def _property_value(node, property_id, default=None):
    """`GetCurrentPropertyValue(property_id)`, or `default` where refused.

    For the properties comtypes does not bind as a `Current*` attribute -- a
    pattern's availability, a window's modality -- which every
    IUIAutomationElement still answers through the generic read. The same
    contract as `_current`: a provider that refuses has not answered, and
    every caller here has a sensible default for that.
    """
    try:
        method = node.GetCurrentPropertyValue
    except Exception:  # noqa: BLE001 - a refused read is not an error
        return default
    try:
        return method(property_id)
    except Exception:  # noqa: BLE001 - the same, from the call itself
        return default


_CONTEXT_CONTROL_TYPES = {
    Role.DIALOG: 50032,  # Window: #32770 class, modal, or the HWND signals
    Role.PASSWORD_TEXT: 50004,  # Edit: IsPassword
    Role.TOGGLE_BUTTON: 50000,  # Button: publishes the Toggle pattern
    Role.CHECK_MENU_ITEM: 50011,  # MenuItem: publishes the Toggle pattern
}
"""Roles the table alone cannot name: a control type plus one more fact.

The UIA counterpart of `macos._AX_PARENT_ROLES`. Roles every other
backend reports are spelled here as a control type *plus a property*, so a
search for one has to visit that control type and decide per element --
`_build_predicate` re-checks by the refined role, otherwise asking for a
dialog would return every window on the desktop. The other direction is
rejected the same way: a modal is not an answer to `role="window"`, matching
what at-spi reports for the same widget.

- **A dialog is a Window that any of four reads says is one**, tried
  cheapest first: the `#32770` window class (the Win32 common dialogs --
  message box, file/color/font/print pickers -- and every DialogBox-created
  window, modal or not: a modeless find dialog is still a `dialog` on every
  other backend); UIA's own `IsModal`; and, failing both, the HWND signals
  in `_hwnd_is_dialog` -- a disabled owner, or the dialog-frame style. The
  HWND half exists because **managed modality never reaches UIA, measured
  on Windows 10**: WPF `Window.ShowDialog()` and WinForms
  `Form.ShowDialog()` both report `IsModal` False through the property
  *and* `WindowPattern.CurrentIsModal` alike, so without it every managed
  dialog read back `window`. The one honest residual is an *ownerless*
  managed modal -- it disables nothing, so no API anywhere can tell it from
  a window, and it stays one; `_hwnd_is_dialog`'s docstring carries the
  measurements.
- **A password field is an Edit whose `IsPassword` is true** -- the property
  exists for exactly this distinction, and at-spi's `password text` is the
  same field seen from Linux.
- **A toggle button is a Button that publishes the Toggle pattern** -- an
  ordinary push button publishes Invoke and not Toggle; a WPF or WinForms
  toggle button publishes Toggle. CheckBox has its own control type and is
  unaffected either way.
- **A check menu item is a MenuItem that publishes the Toggle pattern.**
  Measured on Windows 10: a WPF `IsCheckable` menu item answers Toggle
  whether currently checked or not -- the stable, capability-shaped signal
  a role needs -- while a plain item does not. The classic Win32 menu
  proxy exposes *neither* Toggle nor SelectionItem even on a checked or
  `MFT_RADIOCHECK` item, so classic menu items honestly stay `menu item`,
  and `radio menu item` has no Windows spelling at all -- nothing
  distinguishes one through UIA.
"""

_REFINED_CONTROL_TYPES = frozenset(_CONTEXT_CONTROL_TYPES.values())
"""The control types `_refined_role` reads more than the type for -- and the
only ones the search predicate re-checks, so a walk over labels and panes
never pays for a window's modality."""


def _hwnd_is_dialog(hwnd):
    """Whether the window's own HWND says dialog, where UIA would not.

    Measured on Windows 10: a WPF `Window.ShowDialog()` and a WinForms
    `Form.ShowDialog()` both report UIA IsModal False -- through the property
    and `WindowPattern.CurrentIsModal` alike -- so managed modality has to be
    read from below UIA. Two signals, each authoritative on its own:

    - **The owner is disabled.** Disabling the owner IS Win32 modality --
      it is what `ShowDialog` and `DialogBox` do -- and it is readable from
      outside the process. Guarded three ways: the candidate itself must be
      enabled (during a modal only the modal is), must not be a tool window
      (a palette owned by the same disabled owner is not a dialog), and must
      actually have an owner -- an ownerless `ShowDialog` disables nothing,
      blocks only its own thread, and is honestly indistinguishable from a
      window (measured: owner 0, no frame bit, generic class), so it stays
      a `window`.
    - **`WS_EX_DLGMODALFRAME`** -- the dialog-frame extended style. A
      MessageBox carries it (measured, 0x10101) and an application's own
      top-level does not set it on itself.

    False where user32 cannot be asked -- off Windows, or a dead HWND --
    which is "no evidence", not "not a dialog": the #32770 and IsModal reads
    beside this stand on their own.
    """
    if not hwnd:
        return False
    lib = _winapi.user32()
    if lib is None:
        return False
    exstyle = _winapi.get_window_ex_style(hwnd)
    if exstyle & _winapi.WS_EX_DLGMODALFRAME:
        return True
    if exstyle & _winapi.WS_EX_TOOLWINDOW:
        return False
    owner = lib.GetWindow(hwnd, _winapi.GW_OWNER)
    return bool(owner and lib.IsWindowEnabled(hwnd) and not lib.IsWindowEnabled(owner))


def _refined_role(node, control_type):
    """The role for `node`, read in context where the table alone cannot say.

    The table's answer for every control type not in
    `_CONTEXT_CONTROL_TYPES`; for those, the extra reads happen only on
    elements of that type -- and for a Window, in cheapest-first order:
    the class is one attribute, the modality one generic property, and the
    HWND signals a handle read plus two user32 calls.
    """
    if control_type == 50032:
        if _as_text(_current(node, "CurrentClassName", "")) == "#32770":
            return Role.DIALOG
        if bool(_property_value(node, UIA_WindowIsModalPropertyId, False)):
            return Role.DIALOG
        raw_hwnd = _property_value(node, UIA_NativeWindowHandlePropertyId, 0)
        if _hwnd_is_dialog(raw_hwnd if isinstance(raw_hwnd, int) else 0):
            return Role.DIALOG
        return _UIA_ROLES.get(control_type, _UNKNOWN_ROLE)
    if control_type == 50004 and bool(_current(node, "CurrentIsPassword", False)):
        return Role.PASSWORD_TEXT
    if control_type == 50000 and bool(
        _property_value(node, UIA_IsTogglePatternAvailablePropertyId, False)
    ):
        return Role.TOGGLE_BUTTON
    if control_type == 50011 and bool(
        _property_value(node, UIA_IsTogglePatternAvailablePropertyId, False)
    ):
        return Role.CHECK_MENU_ITEM
    return _UIA_ROLES.get(control_type, _UNKNOWN_ROLE)


def _control_types(role):
    """The UIA control type ids this package reports as `role`.

    Usually one, and sometimes two -- `push button` covers both a Button and a
    SplitButton, `panel` covers Pane and Group -- which is
    why a role filter becomes an *or* of two property conditions rather than
    one. A handful of roles are a control type plus a property --
    `_CONTEXT_CONTROL_TYPES` -- so asking for one visits its control type and
    the predicate decides per element.

    Empty for a role UIA cannot produce at all -- `alert`, `file chooser`,
    `switch` and the rest have no control type here, so an empty set narrows
    the search to nothing and the predicate rejects every candidate, the
    honest answer rather than an error about the question. `text` is one of
    those here: the one Text control type (50020) is a caption on every
    framework measured -- the table entry carries the four-framework and
    UWP measurements -- so a body is an `entry` or a `document frame` and
    nothing on Windows answers `text`.

    Compared against every spelling of the role, for the reason
    `atspi._build_predicate` does the same: "button" and "push button" are one
    role to a caller, whichever at-spi2 version they learned it on, so a script
    written on Linux keeps working here.
    """
    wanted = spellings(role)
    types = {
        control_type for control_type, name in _UIA_ROLES.items() if name in wanted
    }
    types.update(
        control_type
        for name, control_type in _CONTEXT_CONTROL_TYPES.items()
        if name in wanted
    )
    return frozenset(types)


def _point(client, x, y):
    """`(x, y)` as the POINT structure this typelib's `ElementFromPoint` wants.

    UIA's typelib carries the `wtypes` POINT, which comtypes turns into a
    `ctypes.Structure` class of its own. Passing `ctypes.wintypes.POINT` where
    that generated class is expected is a `TypeError` rather than a conversion,
    because ctypes compares structure classes by identity -- so the generated
    class is preferred where the module has one, under either of the two names
    MIDL emits for a typedef'd struct, and `_winapi`'s declaration (the same two
    LONGs, end to end) is the fallback for a module that has neither.
    """
    for name in ("POINT", "tagPOINT"):
        factory = getattr(client, name, None)
        if factory is not None:
            return factory(x, y)
    return _winapi.POINT(x, y)


class Element(SharedElement):
    """One node of the UI Automation tree.

    Thin wrapper over an `IUIAutomationElement`, exposing the subset the
    Capability interface promises so callers are not coupled to COM; `node`
    stays reachable for anything this does not cover, exactly as
    `atspi.Element` keeps its dogtail Node reachable.

    Unlike that one, the backend is not optional. A UIA element is a bare COM
    pointer with no methods of its own beyond its properties, so the tree walk,
    the pattern calls and the geometry all have to go back through the object
    that knows how to make them; `atspi.Element` can stand alone because
    dogtail's Node carries its own API.
    """

    __slots__ = ("_backend", "_pattern_cache", "_session", "node")

    def __init__(self, node, backend, session=None):
        """Wrap one element, the backend that found it, and the session above it.

        `session` is set by Session as it hands an element out, never by a
        backend: a COM pointer knows nothing of the session above it, and
        double_click needs one, since the pointer is the session's. Elements
        made while walking the tree inherit it from the one they came from; see
        parent, children and find.
        """
        self.node = node
        self._backend = backend
        self._session = session
        self._pattern_cache = {}

    def _pattern(self, key):
        """`self._backend._pattern(self.node, key)`, memoized on this element.

        Every property below that asks "does this element publish X" made
        its own fresh `GetCurrentPattern` COM round trip even where another
        property on the very same element had just asked the identical
        question -- `actions` alone asks about all seven patterns to build
        its list, and `expanded`/`expandable` (or `checked`/`checkable`,
        `selected`/`selectable`) then ask about one of those same seven
        again. Measured live: pyguitest-recorder's win32 resolver builds one
        ElementRef per click from a fresh Element exactly like this one,
        reading `actions`, `expanded` and `selectable` off it in a row --
        each a cross-process COM call, not a local one -- and that total is
        what races a native double-click's own synchronous, same-process
        toggle of a tree row and reliably loses; see that repository's
        status.md. A pattern's presence cannot change between two reads a
        millisecond apart on the same element, so caching the *lookup* is
        exact, not an approximation -- a state read like
        `CurrentToggleState` still goes back to UIA every time it is asked,
        through the same cached pattern object.

        Only a settled answer is kept -- see `UiaBackend._pattern_lookup`. A
        lookup that raised is asked again next time rather than remembered
        as "absent".
        """
        if key in self._pattern_cache:
            return self._pattern_cache[key]
        pattern, settled = self._backend._pattern_lookup(self.node, key)
        if settled:
            self._pattern_cache[key] = pattern
        return pattern

    @property
    def name(self):
        """The element's accessible name, such as a button's label.

        Always a string: a provider that answers with something else has not
        named the element, and `_as_text` is where that is decided -- see
        `_build_predicate`, which compares callers' filters against this.
        """
        return _as_text(_current(self.node, "CurrentName", ""))

    @property
    def role(self):
        """The element's accessible role, such as 'push button'.

        Translated from UIA's control type through the table at the top of this
        module, which is why the answer is an at-spi role name rather than
        UIA's, and `unknown` for a control type outside the documented range.
        Three control types are read with one more fact -- see
        `_CONTEXT_CONTROL_TYPES`: a modal or `#32770`-class Window is a
        `dialog`, an Edit whose IsPassword is true is `password text`, and a
        Button publishing the Toggle pattern is a `toggle button`.
        """
        control_type = _current(self.node, "CurrentControlType", None)
        return _refined_role(self.node, control_type)

    @property
    def parent(self):
        """The containing element in the control view, or None at the root."""
        parent = self._backend._parent(self.node)
        if parent is None:
            return None
        return Element(parent, self._backend, self._session)

    @property
    def children(self):
        """The elements directly inside this one, in the provider's order."""
        return [
            Element(child, self._backend, self._session)
            for child in self._backend._children(self.node)
        ]

    @property
    def visible(self):
        """Whether the element is currently showing.

        UIA answers the opposite question, `IsOffscreen`, and answers it about
        scrolling as well as hiding: an element scrolled out of view in a long
        list is offscreen, which is what at-spi's `showing` state means there
        too. A provider that refuses the read comes back visible, the same
        leniency `enabled` shows below and for the same reason -- a caller
        about to act on the element is better served by the optimistic answer
        than by a false "it is hidden".
        """
        return not bool(_current(self.node, "CurrentIsOffscreen", False))

    @property
    def enabled(self):
        """Whether the element accepts input, rather than being greyed out."""
        return bool(_current(self.node, "CurrentIsEnabled", True))

    @property
    def description(self):
        """The element's longer accessible description, often a tooltip."""
        return _as_text(_current(self.node, "CurrentHelpText", ""))

    @property
    def text(self):
        """The element's text content, for text boxes and labels.

        Two patterns, in this order, because UIA splits what at-spi calls one
        property: a Text pattern (a document, a label, a read-only body) hands
        back its document range's text, and a Value pattern (an editable field)
        hands back its value as a string. `value` is the third thing and is a
        number -- a slider's position, not its label.
        """
        pattern = self._pattern("text")
        if pattern is not None:
            document = self._backend._document_text(pattern)
            if document is not None:
                return document
        pattern = self._pattern("value")
        if pattern is None:
            return None
        return _current(pattern, "CurrentValue", None)

    @property
    def value(self):
        """The numeric value of a slider, spinner, or progress bar, or None.

        Only the RangeValue pattern has one: an editable field's Value pattern
        holds text, and reading a float out of that would be inventing a
        number. No pattern means None, which is the answer for a check box
        here -- UIA keeps a tick in the Toggle pattern, where AX keeps it in
        the same attribute as a slider's position.

        The shaping is `base.numeric_value`, shared with the other two
        backends. That is also where this gained a guard it was missing: the
        bool exclusion was written into `atspi` and `macos` and not here, so
        the three agreed on real data and would have disagreed the moment a
        provider answered `CurrentValue` with a boolean.
        """
        pattern = self._pattern("range value")
        if pattern is None:
            return None
        return numeric_value(_current(pattern, "CurrentValue", None))

    @property
    def checked(self):
        """Whether a check box, radio button, or toggle is set.

        None in two cases, and both are an answer rather than a failure: an
        element with no Toggle pattern has nothing to be checked, and an
        *indeterminate* one has not answered "set" or "not set". A mixed-state
        check box is the second case, where True would claim something about
        the widget rather than report what it said. Read `checkable` first, as
        the interface asks.
        """
        pattern = self._pattern("toggle")
        if pattern is None:
            return self._radio_selected()
        state = _current(pattern, "CurrentToggleState", ToggleState_Indeterminate)
        if state == ToggleState_Indeterminate:
            return None
        return state == ToggleState_On

    @property
    def checkable(self):
        """Whether the element has a check box, radio button, or toggle."""
        return self._pattern("toggle") is not None or self._radio_selected() is not None

    def _radio_selected(self):
        """A radio button's state, which UI Automation publishes as a selection.

        A radio button has no Toggle pattern under UI Automation -- it is a
        SelectionItem, selected or not -- so `checked` answered None for one
        that was plainly set, and `checkable` False. AT-SPI reports the same
        button CHECKED, and macOS its value as 1, so `expect_checked(role=
        Role.RADIO_BUTTON, ...)` passed on Linux and failed on Windows against
        a radio button that was selected -- measured on the recorder's probe
        window, where the `High` button read `checked=None, selected=True`.
        None for anything that is not a radio button with a selection state.
        """
        if self.role != Role.RADIO_BUTTON:
            return None
        return self.selected

    @property
    def selected(self):
        """Whether a list item, tab, or menu item is currently selected.

        None where the element publishes no SelectionItem pattern -- the same
        caveat as `checked`, and `selectable` is the same kind of first
        question.
        """
        pattern = self._pattern("selection item")
        if pattern is None:
            return None
        return bool(_current(pattern, "CurrentIsSelected", False))

    @property
    def selectable(self):
        """Whether the element can be a list item, tab, or menu selection."""
        return self._pattern("selection item") is not None

    @property
    def expanded(self):
        """Whether a tree item or similar disclosure control is open.

        None where the element publishes no ExpandCollapse pattern -- the
        same caveat as `checked`, and `expandable` is the same kind of first
        question. A LeafNode reads as None rather than False for the same
        reason: it is not a closed disclosure control, it is not one at all.
        """
        pattern = self._pattern("expand collapse")
        if pattern is None:
            return None
        state = _current(
            pattern, "CurrentExpandCollapseState", ExpandCollapseState_LeafNode
        )
        if state == ExpandCollapseState_LeafNode:
            return None
        return state != ExpandCollapseState_Collapsed

    @property
    def expandable(self):
        """Whether the element can be expanded or collapsed, like a tree item."""
        pattern = self._pattern("expand collapse")
        if pattern is None:
            return False
        state = _current(
            pattern, "CurrentExpandCollapseState", ExpandCollapseState_LeafNode
        )
        return state != ExpandCollapseState_LeafNode

    @property
    def focused(self):
        """Whether the element currently has keyboard focus."""
        return bool(_current(self.node, "CurrentHasKeyboardFocus", False))

    @property
    def actions(self):
        """The names of the actions this element offers, sorted.

        One pattern probe per action, because that is the only way to ask: UIA
        publishes no list of what a widget can do, so an action is offered
        exactly when its pattern is there. The names are the ones `do_action`
        takes -- UIA's own, except that at-spi's `click` is accepted as a
        second name for `invoke`.
        """
        return sorted(
            action
            for action, (pattern, _method) in _ACTIONS.items()
            if self._pattern(pattern) is not None
        )

    @property
    def pid(self):
        """The process this element belongs to, or None.

        A pid of zero is a provider saying it does not know, which is the same
        answer as not being asked -- the reading `atspi.Element.pid` gives it
        too.
        """
        return _current(self.node, "CurrentProcessId", None) or None

    @property
    def alive(self):
        """Whether the underlying element still exists.

        UIA has no "dead" flag: an element whose provider has gone answers a
        COM failure to every property, so this reads one and tells the
        difference between answering and not. `_ABSENT` is a default no
        property can return, which is what makes that possible.
        (`atspi.Element.alive` delegates the same question to dogtail's own
        `Node.dead`.)
        """
        return _current(self.node, "CurrentControlType", _ABSENT) is not _ABSENT

    def click(self, via=None):
        """Act on the element directly -- no coordinates, no injection.

        Three kinds of element have a click of their own, because on most
        toolkits Invoke reports success on them and does nothing:

        - A menu entry that opens a menu has it opened, and a second click on
          a menu bar's closes it. See `_click_submenu_opener`.
        - An item in a combo box's open list is chosen, as `choose` does it,
          and the list closes.
        - Any other list, tree or table item is selected after its Invoke, if
          Invoke left it unselected. See `_CLICK_IS_A_SELECTION`, and
          `_qt_selected_another_row` for the Qt items that takes the pointer.

        For everything else there are four routes, in the order providers
        implement them: the Invoke pattern, which is a button's own "I have
        been pressed"; the Toggle pattern, which is what a check box or a
        switch publishes instead -- `atspi.Element.click` reaches both on
        Linux, so a role of `check box` has to keep working here; and then
        `LegacyIAccessiblePattern`'s default action, which is how a provider
        written for MSAA exposes its click -- *except* on a combo box, where
        the widget's own ExpandCollapse pattern is tried first and the MSAA
        shim after it. That one reordering is the whole of
        `_CLICK_IS_AN_EXPAND`, which is where the live measurement behind it
        lives: a combo box advertises a default action and then raises from
        it, so the shim cannot be the route a recorded
        `gui.dropdown(...).click()` depends on. A click on a combo box toggles
        its list, which is what the native control does with one; `expand()`
        and `collapse()` are the explicit forms for a script that wants one
        direction only.

        A pattern that is offered but refuses -- a disabled button, a provider
        that answers an error -- raises through `_call_pattern` with the
        HRESULT in the message, and the later routes are *not* tried. That is
        deliberate, and it is the one place this method chooses a loud failure
        over a likely success: an element can publish both Invoke and
        `LegacyIAccessible`, and an MSAA shim is under no obligation to check
        the enabled state that Invoke just refused on, so falling through could
        turn "this button is disabled" into a click reported as successful.
        A test that should have failed passing is the one failure this package
        will not trade for a convenience. Where a refusal really is transient,
        the remaining routes are reachable by name --
        `element.do_action("do default action")` -- which is a caller saying
        they know what they are skipping.

        An element that offers *none* of them is clicked by coordinate
        instead, which is the step the refusal used to only advise: the
        element stays the locator, its rectangle is read fresh, and the
        pointer goes to the center of it. That is `click_by_pointer`, the
        same delegation `double_click` makes below, and it is what makes a
        widget whose provider publishes nothing clickable at all -- measured
        live on a `SysListView32` cell whose only advertised action was the
        legacy shim, which then declared none, while the shim on the probe's
        own `EDIT` control really does work. A *refusal* is still not one of
        those cases: this is for an element that published nothing, never for
        one that refused, so the policy above is untouched.

        Where there is nothing to aim at, the typed answer stands:
        `ElementNotActionable` is raised for an element with no session behind
        it (one taken straight from a backend, rather than from a Session) and
        for one that publishes no rectangle -- the same typed answer the AT-SPI
        backend gives when neither of its own routes is open, with this
        platform's reason in it rather than that one's.
        """
        route = resolve_click_route(self, via)
        if route == "pointer":
            require_click_route(self, "pointer")
            click_by_pointer(self, "clicked through the pointer (via='pointer')")
            return
        if route == "action":
            require_click_route(self, "action")
        role = self.role
        if role in Role.MENU_ITEM_ROLES and self.expandable:
            self._click_submenu_opener()
            return
        if self._chosen_from_a_dropdown():
            return
        acted = any(
            self._backend._call_pattern(self.node, action)
            for action in ("invoke", "toggle")
        )
        if role in _CLICK_IS_A_SELECTION and self._select_if_offered(route):
            return
        if acted:
            return
        if role in _CLICK_IS_AN_EXPAND and self._toggle_list():
            return
        # The last resort is different from Invoke and Toggle above, whose
        # failure is a real refusal the caller must see (a disabled button's
        # Invoke really did fail). LegacyIAccessible's DoDefaultAction is a
        # catch-all that exists on nearly every element and fails on the
        # ones with no real action: measured live on Windows 10 19045, a
        # recorded click on a plain label replayed into COR_E_INVALIDOPERATION
        # here and the generated script died -- though the human click it
        # transcribed was a pointer click, which works on any element. A
        # failing catch-all is morally the same answer as a missing one, so
        # it degrades to the pointer; via='action' still surfaces it, since
        # the pointer is forbidden there.
        legacy_failed = False
        try:
            if self._backend._call_pattern(self.node, "do default action"):
                return
        except CapabilityUnsupported:
            if route == "action":
                raise
            legacy_failed = True
        if route == "action":
            raise ElementNotActionable(
                self.role,
                self.name,
                "UI Automation offers it no Invoke, Toggle, SelectionItem, "
                "ExpandCollapse or LegacyIAccessible pattern, and via='action' "
                "forbids the pointer fallback",
            )
        click_by_pointer(
            self,
            "its LegacyIAccessible default action failed, so the pointer is "
            "the only route left"
            if legacy_failed
            else "UI Automation offers it no Invoke, Toggle or "
            "LegacyIAccessible pattern, so there is no accessible action to "
            "perform",
        )

    def _click_submenu_opener(self):
        """Open the menu this entry leads to, or close it where a click would.

        Through ExpandCollapse and not Invoke, which these entries mostly
        publish as well. Measured on Windows 10 19045: Qt's Invoke on "File"
        returns success and opens nothing, WPF's entry has no Invoke, and
        Expand opens the menu on both, on WinForms and on a native Win32 menu,
        for a menu bar entry and for a submenu's alike.

        A second click closes a menu bar's menu. On an entry inside a menu it
        leaves the submenu open, and so does this.

        One case has no accessible route: while the real pointer rests on a
        native Win32 menu bar, Windows closes a submenu again as soon as Expand,
        Invoke or the default action opens it. Moving the pointer away first
        opens it, and so does `click(via="pointer")`.
        """
        if not self.expanded:
            self.expand()
            _wait_until(lambda: self.expanded, _MENU_TIMEOUT)
            return
        parent = self.parent
        if parent is not None and parent.role == Role.MENU_BAR:
            self.collapse()
            _wait_until(lambda: not self.expanded, _MENU_TIMEOUT)

    def _select_if_offered(self, route):
        """Select this item; False where it cannot be, or is already gone.

        A disabled one is asked even where it is selected already, and its
        refusal is raised, as a disabled button's is.
        """
        if not self.selectable:
            return False
        if self.selected and self.enabled:
            return True
        try:
            if not self._backend._call_pattern(self.node, "select"):
                return False
        except CapabilityUnsupported:
            if not self.enabled:
                raise
            return False
        if self._qt_selected_another_row():
            self._select_by_pointer(route)
        return True

    def _qt_selected_another_row(self):
        """Whether a Select on this item went to a different row of its tree.

        Qt finds the row by the item's position *within its own parent item*,
        so an item nested in a tree selects one further up: Select on "Child
        A", first under "Parent", selected "Parent" and reported success. Seen
        on Windows 10 19045 with Qt 6.11, for `do default action` as well, and
        in Qt's accessibility on Linux too. UI Automation has no call that
        names the row another way.
        """
        return (
            self.role == Role.TREE_ITEM
            and _current(self.node, "CurrentFrameworkId", "") == "Qt"
            and not _wait_until(lambda: self.selected, _CHOICE_TIMEOUT)
        )

    def _select_by_pointer(self, route="auto"):
        """Click this item where it is, once Qt has selected another row.

        Refused where the click would land on something else, which is where
        the tree has it scrolled out of view, and checked afterwards: at the
        edge of the tree a row's center can be too close to the frame for the
        click to count.
        """
        refusal = "Qt selected another row of its tree instead"
        if route == "action":
            raise ElementNotActionable(
                self.role,
                self.name,
                f"{refusal}, and via='action' forbids the pointer fallback",
            )
        # The landing check needs a Session (element_at and extents are
        # composed there, not on this backend), so an element nobody bound
        # proceeds unchecked rather than refusing: every user-facing route
        # arrives bound, and a backend-level caller who built their own
        # Element keeps the pre-check-era behavior -- a blind pointer click
        # -- instead of losing the selection outright.
        if self._session is not None and not self._session.pointer_reaches(self):
            raise ElementNotActionable(
                self.role,
                self.name,
                f"{refusal}, and a pointer click would not land on it: it is "
                "scrolled out of view, or something covers it",
            )
        click_by_pointer(self, refusal)
        if not _wait_until(lambda: self.selected, _CHOICE_TIMEOUT):
            raise ElementNotActionable(
                self.role,
                self.name,
                f"{refusal}, and a pointer click did not select it either. In a "
                "tree that selects nothing, use click(via='pointer'), which "
                "does not check",
            )

    def _toggle_list(self):
        """Open or close this combo box's list; False where nothing does."""
        if not self.expandable:
            return self._press_drop_button()
        if self.expanded:
            self.collapse()
        else:
            self.expand()
        return True

    def _press_drop_button(self):
        """Press the button a combo box opens its list with; False without one.

        For a combo box publishing no ExpandCollapse. A WinForms one whose
        application uses the older accessibility support is that: its default
        action returns success and opens nothing, and the button inside it,
        named "Open" or "Close", works.
        """
        buttons = [child for child in self.children if child.role == Role.PUSH_BUTTON]
        return len(buttons) == 1 and self._backend._call_pattern(
            buttons[0].node, "invoke"
        )

    def focus(self):
        """Give the element keyboard focus.

        `SetFocus` is a method on the element rather than a pattern, and
        providers are allowed to refuse it -- an element that cannot take focus,
        or one that has since gone. Either refusal is a typed error naming what
        was attempted.
        """
        try:
            self.node.SetFocus()
        except Exception as exc:
            raise self._backend._refuse(f"could not focus {self!r}", exc) from exc

    def set_text(self, text):
        """Replace the element's text content, through UIA's Value pattern.

        Raises `CapabilityUnsupported` where the element publishes no Value
        pattern at all -- a read-only label, a document, a control that merely
        looks like a field -- because "there is no way in" is the useful part of
        that answer, where a raw COM failure would report an HRESULT and leave
        the reader to work out which of the two it meant.
        """
        pattern = self._pattern("value")
        if pattern is None:
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                self._backend.name,
                f"{self!r} publishes no Value pattern, so its text is read-only",
            )
        try:
            pattern.SetValue(text)
        except Exception as exc:
            raise self._backend._refuse(
                f"could not set the text of {self!r}", exc
            ) from exc
        # Suppressed because the text did land, and not every control that
        # takes a value has a caret.
        with contextlib.suppress(Exception):
            self._caret_to_end()

    def _caret_to_end(self):
        """Put the caret after the last character; native controls start it at 0.

        A WinForms text box that was given an accessible name publishes Value
        and no Text pattern, so an edit control is also asked by message.
        """
        body = self._pattern("text")
        if body is not None:
            end = body.DocumentRange
            end.MoveEndpointByRange(
                TextPatternRangeEndpoint_Start, end, TextPatternRangeEndpoint_End
            )
            end.Select()
            return
        hwnd = _property_value(self.node, UIA_NativeWindowHandlePropertyId, 0)
        lib = _winapi.user32()
        if (
            hwnd
            and lib is not None
            and "edit" in _as_text(_current(self.node, "CurrentClassName", "")).lower()
        ):
            lib.SendMessageTimeoutW(
                hwnd,
                _winapi.EM_SETSEL,
                0x7FFFFFFF,
                0x7FFFFFFF,
                _winapi.SMTO_ABORTIFHUNG,
                1000,
                None,
            )

    def do_action(self, name):
        """Perform one of `actions`, named as UIA spells it.

        at-spi's most common spelling is accepted too: `click` (and `press`,
        `activate`) mean `invoke` here, because that is what a script written
        against the Linux backend says and UIA's Invoke pattern is exactly what
        it means. An unknown name raises ValueError listing what this element
        does offer, which is what `press_key` does with an unknown key and is
        far more useful than doing nothing.

        Raises `ElementNotActionable` where the name is a real action that this
        element does not publish -- a `select` on something with no
        SelectionItem pattern -- so a caller can tell "typo" from "this widget
        cannot".
        """
        action = _ACTION_ALIASES.get(name, name)
        if action not in _ACTIONS:
            raise ValueError(
                f"{name!r} is not an action this backend performs; {self.role} "
                f"{self.name!r} offers {', '.join(self.actions) or 'none'}"
            )
        if not self._backend._call_pattern(self.node, action):
            raise ElementNotActionable(
                self.role,
                self.name,
                f"it publishes no pattern that performs {name!r}; it offers "
                f"{', '.join(self.actions) or 'no actions at all'}",
            )

    def select(self):
        """Select this element, for a list item, tab, or menu entry.

        A typed refusal rather than a silent no-op where the element publishes
        no SelectionItem pattern, for the same reason `set_text` refuses: a
        caller who asked for a selection and got nothing has no way to tell
        that apart from a selection that happened.

        An item in a combo box's open list is chosen, as `choose` does it, and
        the list closes. Selecting it alone is not enough on most toolkits --
        see `_commit`.

        A nested item of a Qt tree is clicked with the pointer where Qt selects
        a different row, and `ElementNotActionable` is raised where that does
        not select it either. See `_qt_selected_another_row`.
        """
        if self._chosen_from_a_dropdown():
            return
        if not self._backend._call_pattern(self.node, "select"):
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                self._backend.name,
                f"{self!r} publishes no SelectionItem pattern, so it cannot be "
                "selected",
            )
        if self._qt_selected_another_row():
            self._select_by_pointer()

    def expand(self):
        """Open this tree item or similar disclosure control.

        A no-op where `expanded` already reads True. UIA's Expand() and
        Collapse() are separate methods, unlike at-spi's single toggling
        action, but the check is kept anyway: some providers raise
        `E_UNAVAILABLE` calling Expand() on an already-expanded node rather
        than treating it as a no-op, and the two backends agreeing on this
        idempotence is worth more than trusting one provider's leniency.
        """
        if self.expanded is True:
            return
        if self._backend._call_pattern(self.node, "expand"):
            return
        raise ElementNotActionable(
            self.role,
            self.name,
            f"{self!r} publishes no ExpandCollapse pattern, so it cannot be expanded",
        )

    def collapse(self):
        """Close this tree item or similar disclosure control. See `expand`."""
        if self.expanded is False:
            return
        if self._backend._call_pattern(self.node, "collapse"):
            return
        raise ElementNotActionable(
            self.role,
            self.name,
            f"{self!r} publishes no ExpandCollapse pattern, so it cannot be collapsed",
        )

    def choose(self, option):
        """Pick `option` from this dropdown by its visible text.

        UIA has no combo-box value setter the way dogtail's `combovalue` is, so
        this is what a person does: open the list, find the item, pick it.
        Opened first because a combo box's items usually do not exist in the
        tree until the list is on screen, and waited for because opening it can
        return before they do.

        `_listed` is where the item is looked for, then `_loose`; `_commit`
        picks it and checks that the control took it.
        Raises ElementNotFound naming the option when nothing has it, with the
        list closed again, ElementNotActionable when the control did not take
        it, and CapabilityUnsupported for a disabled option.
        """
        self._open_list()
        found = _wait_until(
            lambda: next(iter(self._listed(option)), None), _LIST_OPEN_TIMEOUT
        ) or self._loose(option)
        if found is None:
            self._close_list()
            raise ElementNotFound(
                f"no list item or menu item named {option!r} is in {self!r} or "
                "anywhere else in its application"
            )
        self._commit(found)

    def _open_list(self):
        """Put this combo box's list on screen, where it is not there already."""
        if self.expanded is True:
            return
        if not self._backend._call_pattern(self.node, "expand"):
            self._press_drop_button()

    def _close_list(self):
        """Take the list down again, where it is still up.

        A box with no ExpandCollapse does not say, so there it is up while the
        desktop has a list of this process. Its window is asked to close it:
        the button that opened it is out of the tree while the list is up, and
        pressing it only toggles.
        """
        if self.expanded:
            with contextlib.suppress(CapabilityUnsupported, ElementNotActionable):
                self.collapse()
        elif self.expanded is None and self._popup_lists():
            hwnd = _property_value(self.node, UIA_NativeWindowHandlePropertyId, 0)
            lib = _winapi.user32()
            if hwnd and lib is not None:
                lib.SendMessageTimeoutW(
                    hwnd,
                    _winapi.CB_SHOWDROPDOWN,
                    0,
                    0,
                    _winapi.SMTO_ABORTIFHUNG,
                    1000,
                    None,
                )

    def _popup_lists(self):
        """THIS box's open list, found as a window straight on the desktop.

        Process and role alone are not ownership: two combo boxes of one
        application can have a list up (a second one opened by code while
        the first is still closing), and choosing by pid picked whichever
        the desktop listed first -- measured changing control B to "Blue"
        while A, the one asked, stayed "Red" and the caller got
        ElementNotActionable on top. Each candidate list must also sit
        anchored to this box's rectangle (`_anchored_to_me`), which is
        where a drop-down is by construction -- over its box or against
        one of its edges. A list whose geometry cannot be read cannot be
        verified as this box's, and an unverifiable popup is skipped for
        the same reason `_listed` skips another process's: a confidently
        wrong choice is worse than falling through to the box's own
        subtree. Best-effort on the desktop read itself -- a failed
        enumeration means no popups found, never a failed `choose()`,
        since the box subtree is still a usable search path.
        """
        pid = self.pid
        try:
            candidates = [
                element
                for element in self._backend.root_element().children
                if element.pid == pid and element.role == Role.LIST
            ]
        except PyGUITestError:
            return []
        return [element for element in candidates if self._anchored_to_me(element)]

    def _anchored_to_me(self, popup):
        """Whether `popup`'s rectangle touches this box's, with slack.

        A drop-down list opens against its box -- under it, over it where
        the screen edge flips it, or on top of it -- so the two rectangles
        touch or overlap. `_POPUP_ANCHOR_SLACK` absorbs the shadow gap and
        the pixel drift a WPF slide animation leaves between re-reads. A
        rectangle that cannot be read on either side is False: unverifiable
        is unowned here, see `_popup_lists`.
        """
        try:
            mine = self._backend.extents(self)
            theirs = self._backend.extents(popup)
        except PyGUITestError:
            return False
        if mine is None or theirs is None:
            return False
        x, y, width, height = mine
        px, py, pwidth, pheight = theirs
        return (
            px < x + width + _POPUP_ANCHOR_SLACK
            and px + pwidth > x - _POPUP_ANCHOR_SLACK
            and py < y + height + _POPUP_ANCHOR_SLACK
            and py + pheight > y - _POPUP_ANCHOR_SLACK
        )

    def _listed(self, option):
        """The open list's items named `option`, in this process.

        Two places, because toolkits put a drop-down's list in different ones.
        WinForms opens it as a window of its own, straight on the desktop.
        Win32 and Qt keep it inside the combo box, and WPF publishes the items
        there as well.

        The desktop is asked first, and only for its own children. While a
        WinForms list is open the combo box claims the whole desktop as its
        descendants, so searching the box takes a second and turns up other
        applications' items; that is also why an item has to be this process's.

        The pid filter knowingly trades away a popup whose items UIA
        attributes to *another* process (out-of-process hosting, as some
        shell-hosted flyouts do): such an item cannot be verified as this
        box's at all, and the unfiltered desktop search that used to find it
        also picked other applications' same-named items -- a confidently
        wrong choice, which is worse than the ElementNotFound this raises.
        """
        for container in (*self._popup_lists(), self):
            items = self._items_named(option, container)
            if items:
                return items
        return []

    def _loose(self, option):
        """The first `option` in this process that no other control holds.

        The third place, for a popup that sits beside the whole window rather
        than on the desktop or in the box. Looked in only once the list has had
        its time to appear in the other two: this search also reaches every
        other list and menu of the application, and an item of the same name in
        one of those is not a choice in this box.
        """
        for item in self._items_named(option, None):
            above = item.parent
            for _ in range(_MAX_DEPTH):
                if above is None:
                    return item
                if above.role in _ITEM_HOLDERS:
                    break
                above = above.parent
        return None

    def _items_named(self, option, container):
        """Every entry named `option` of this process, under `container`."""
        pid = self.pid
        # The entry can be any of the menu-item roles -- a checkable one is a
        # `check menu item`, not a `menu item` -- and the sequence keeps it one
        # walk; see Role.MENU_ITEM_ROLES.
        return [
            item
            for item in self._backend.find_elements(
                role=(*Role.MENU_ITEM_ROLES, Role.LIST_ITEM),
                name=option,
                within=container,
            )
            if item.pid == pid
        ]

    def _commit(self, item):
        """Make `item`, from this combo box's open list, the value it holds.

        Every toolkit takes a different call here, and most accept the wrong
        one and do nothing or half of it. Measured on Windows 10 19045:

        - Native Win32 takes Invoke. Select changes what the box shows and
          never tells the application (no `CBN_SELCHANGE`).
        - WinForms takes Select. Invoke does nothing, except that on an
          editable box it closes the list. On one that is not editable the list
          stays open after Select, and closing it puts the old value back;
          selecting the item once more with the list closed is what holds.
          With the older accessibility support it takes Invoke, like Win32.
        - WPF takes Select and leaves the list open; closing it keeps the value.
        - Qt 6 returns success from Invoke, only highlights on Select, and
          takes the default action. It publishes a disabled item as enabled,
          and that action then closes the list and changes nothing. Select is
          what tells: a disabled item is not highlighted by it.

        So the routes are tried in that order, each until the control shows
        the choice: its text is the item's, or has changed. A list that closed
        counts as well, for an application that acts on the choice and then
        puts the box back, except on WinForms, where it proves nothing. So does
        an open list that no longer holds the item, for one that fills its list
        anew. A box that is gone went with the window the choice closed.
        """
        name, before = item.name, self.text
        framework = _current(self.node, "CurrentFrameworkId", "")
        closing_counts = self.expanded is True and framework != "WinForm"

        def taken():
            if not self.alive:
                return True
            text = self.text
            if text is None:
                # Neither the box nor the item says anything: nothing to doubt.
                shown = item.selected is not False
            else:
                shown = text == name or text != before
            if shown or (closing_counts and self.expanded is False):
                return True
            return refilled()

        def holds_it():
            return any(
                self._backend._same(other.node, item.node)
                for other in self._listed(name)
            )

        # An item `_loose` found was never in there, and its absence later says
        # nothing.
        was_listed = holds_it()

        def refilled():
            # Not `item.alive`: WPF and WinForms still answer for an item that
            # was taken out. Asked in this order because a closed list holds
            # nothing either.
            return was_listed and not holds_it() and self.expanded is True

        refusal = None
        for action in ("invoke", "select", "do default action"):
            try:
                offered = self._backend._call_pattern(item.node, action)
            except CapabilityUnsupported as exc:
                # The window can close before the call has its answer.
                if not self.alive:
                    return
                if not item.enabled:
                    self._close_list()
                    raise self._disabled(item) from exc
                refusal = exc
                continue
            if offered and _wait_until(taken, _CHOICE_TIMEOUT):
                break
            if action == "select" and framework == "Qt" and item.selected is False:
                self._close_list()
                raise self._disabled(item)
        else:
            self._close_list()
            raise self._not_taken(item, name, before) from refusal
        if self.expanded:
            # What a list filled anew shows is the application's own doing.
            self._close_on(item, name, None if refilled() else self.text)

    def _close_on(self, item, name, chosen):
        """Close the list, and see that the box still shows `chosen` after it.

        WinForms puts the old value back, and takes one more Select. None is a
        value nothing is known about.
        """
        self._close_list()
        if chosen is None or self.text == chosen:
            return
        with contextlib.suppress(CapabilityUnsupported):
            self._backend._call_pattern(item.node, "select")
        if not _wait_until(
            lambda: self.text == chosen or not self.alive, _CHOICE_TIMEOUT
        ):
            raise self._not_taken(item, name, self.text)

    def _disabled(self, item):
        """The error for an item its application has disabled."""
        return CapabilityUnsupported(
            Capability.ELEMENT_ACTION,
            self._backend.name,
            f"{item!r} is disabled, so {self!r} does not take it",
        )

    def _not_taken(self, item, name, shown):
        """The error for an item this combo box did not take."""
        return ElementNotActionable(
            item.role, name, f"{self!r} did not take it: it still shows {shown!r}"
        )

    def _chosen_from_a_dropdown(self):
        """Choose this item where it is in a combo box's open list; else False.

        Win32 and Qt keep the list under the combo box, so the box is two up.
        WinForms puts the list on the desktop, and WPF gives the items a window
        of their own; from there nothing leads back, so the box is the one in
        this process that says it is open. The older WinForms accessibility
        support does not say that either, and there it is the box the list is
        named after.

        A WPF item is published twice, under that window and inside the box,
        and only the second takes a selection.
        """
        if self.role != Role.LIST_ITEM:
            return False
        above = []
        element = self
        for _ in range(_DROPDOWN_DEPTH):
            element = element.parent
            if element is None:
                break
            if element.role == Role.COMBO_BOX:
                element._commit(self)
                return True
            above.append(element)
        in_a_window = bool(above) and above[0].role == Role.WINDOW
        # `[list, desktop]`, the desktop being what has no parent.
        on_the_desktop = len(above) == 2 and above[0].role == Role.LIST
        if not (in_a_window or on_the_desktop):
            return False
        pid = self.pid
        boxes = self._backend.find_elements(
            role=Role.COMBO_BOX, predicate=lambda box: box.pid == pid
        )
        box = next((box for box in boxes if box.expanded), None)
        if box is None and on_the_desktop:
            named = [
                box
                for box in boxes
                if box.expanded is None and box.name == above[0].name
            ]
            box = named[0] if len(named) == 1 else None
        if box is None:
            return False
        box._commit(self._twin_in(box, above[0]) if in_a_window else self)
        return True

    def _twin_in(self, box, window):
        """This WPF item as `box` publishes it, where it takes a selection.

        Matched by name, and by position among the items that share it.
        """
        inside = box._listed(self.name)
        if not inside:
            return self
        outside = [
            item
            for item in window.children
            if item.role == Role.LIST_ITEM and item.name == self.name
        ]
        if len(inside) == len(outside):
            for twin, item in zip(inside, outside, strict=True):
                if self._backend._same(item.node, self.node):
                    return twin
            # Equal counts with no identity match is a different story from
            # a count mismatch, and saying "N where its list shows N" for it
            # asserted a contradiction that hid the real cause.
            raise ElementNotActionable(
                self.role,
                self.name,
                f"none of the {len(outside)} items of that name in {box!r} "
                "is this one any more -- its list refreshed its items since "
                "this element was found, so look it up again",
            )
        raise ElementNotActionable(
            self.role,
            self.name,
            f"{box!r} has {len(inside)} items of that name where its list shows "
            f"{len(outside)}, so which of them this is cannot be told",
        )

    def child(self, role=None, name=None):
        """Return the first descendant matching role and/or name, or None."""
        matches = self.find(role=role, name=name)
        return matches[0] if matches else None

    def is_ancestor_of(self, other):
        """Whether `other` sits somewhere inside this element.

        Walked upwards asking `CompareElements` at each step rather than
        comparing pointers: two pointers to one element are different addresses
        as often as not. Bounded by `_MAX_DEPTH`, so a provider reporting a
        cycle cannot make this spin.
        """
        node = other.node
        for _ in range(_MAX_DEPTH):
            node = self._backend._parent(node)
            if node is None:
                return False
            if self._backend._same(node, self.node):
                return True
        return False


if TYPE_CHECKING:

    def _conforms(element: Element) -> _ElementInterface:
        """Check, statically only, that this Element satisfies the protocol.

        Session.element and the widget finders are annotated with base.Element,
        so this class is what makes those annotations true. Renaming or dropping
        a member here would otherwise surface as a type error in whoever called
        it, a module away from the cause.
        """
        return element


class UiaBackend(GUIBackend):
    """Element search, element actions and element geometry, over UI Automation.

    Registered at 90, in the read-only band beside `atspi`, because that is what
    it is: the elements it hands out are acted on through their own control
    patterns, with no coordinates and no injected input, so it needs neither the
    geometry nor the input permission the other backends divide up.
    """

    name = "uia"

    def __init__(self, environment=None):
        """Reach UI Automation, and make this thread's coordinates physical.

        `_connection` is what can raise: no comtypes, a type library that will
        not load, or a COM object the machine refuses to create. Each arrives as
        `BackendUnavailable` with its own reason, which is what a caller who
        named `uia` directly asked for -- and what automatic composition folds
        into "not this session" without comment.

        The DPI call is neither optional nor this backend's own: UIA reports
        bounding rectangles and takes `ElementFromPoint` coordinates in physical
        screen pixels, `win32` injects and reads in the same space, and an
        unaware thread is shown a virtualised desktop instead. See
        `_winapi.set_thread_dpi_awareness` for the whole argument, including why
        it is per thread and why a failure there is swallowed.
        """
        self._client, self._automation = _connection()
        self.environment = environment
        _winapi.set_thread_dpi_awareness()

    def close(self):
        """Stop holding the automation object.

        There is no session to close: COM is per thread and its objects belong
        to the process, so this drops the one reference this backend owns and
        leaves the thread's apartment alone -- releasing that is comtypes' own
        business, and a caller who wants `CoUninitialize` can call it once
        nothing they hold still needs COM.

        Elements the caller already holds keep answering, since they are the
        caller's own COM pointers; every *search* and hit test goes back through
        the automation object, and those refuse through `_uia`, naming what
        happened rather than failing on a None.
        """
        self._automation = None

    def _uia(self):
        """The `IUIAutomation` object, or raise naming that this one is closed."""
        if self._automation is None:
            raise CapabilityUnsupported(
                Capability.ELEMENT_TREE,
                self.name,
                "this backend has been closed; connect() again to reach UI Automation",
            )
        _winapi.set_thread_dpi_awareness()
        return self._automation

    @property
    def capabilities(self):
        """Elements, their actions and their geometry -- and nothing else.

        The absence is the interesting part, and it is the split
        docs/developers/adr-003-windows.md draws: `win32` serves `windows()`, so
        no `WINDOW_*` capability is claimed here even though UIA could answer
        some of them -- the objects this backend hands back are elements rather
        than window handles, so every placement or state call granted here would
        have nothing to point at. `PROCESS_LAUNCH`, `TIMING`, the input
        capabilities and the tier-6 reads come from that backend too.
        """
        return CapabilitySet(
            {
                Capability.ELEMENT_TREE,
                Capability.ELEMENT_ACTION,
                Capability.ELEMENT_GEOMETRY,
            }
        )

    def _refuse(self, what, error):
        """A typed refusal naming what was attempted and what answered.

        One place, because several call sites would otherwise each invent half
        the sentence -- and the half that matters is the one
        `CapabilityUnsupported` cannot know: the HRESULT a provider returned.
        """
        return CapabilityUnsupported(
            Capability.ELEMENT_ACTION, self.name, f"{what}: {error}"
        )

    def _pattern(self, node, key):
        """The control pattern `key` names on `node`, or None.

        `GetCurrentPattern` returns the pattern as an `IUnknown`, which is then
        asked for the interface its methods live on -- the documented two-step.
        An element that does not implement the pattern answers a NULL pointer
        (or, from some providers, a COM failure), and that is the ordinary
        answer here rather than an error: it is how "this widget cannot be
        toggled" is spelled in UIA.

        Every refusal folds into None, including a provider raising something
        other than a COM error, because every caller has a sensible answer for
        "not offered": `actions` leaves it out, `click` tries its next route,
        `checkable` is False.
        """
        return self._pattern_lookup(node, key)[0]

    def _pattern_lookup(self, node, key):
        """`_pattern`'s answer, and whether it is settled enough to remember.

        A pattern returned, or a NULL pointer, is UIA's own answer about the
        element and cannot change while the element lives. A raise is not: it
        is as likely to be a provider busy mid-update, or a cross-process call
        that timed out, as a genuine "not implemented" -- so `Element._pattern`
        must not cache it, or one hiccup would stand in for the answer for the
        rest of that Element's life.
        """
        pattern_id, interface_name = _PATTERN_INTERFACES[key]
        interface = getattr(self._client, interface_name, None)
        if interface is None:
            return None, True
        try:
            unknown = _null_to_none(node.GetCurrentPattern(pattern_id))
        except Exception:  # noqa: BLE001 - folded into "not offered", unsettled
            return None, False
        if unknown is None:
            # The ordinary answer for a pattern this element does not publish,
            # and it arrives as a NULL pointer rather than as None -- see
            # `_null_to_none`. Without that conversion this fell through to
            # QueryInterface on a null pointer and relied on the raise, which
            # is an exception raised and caught for every pattern an element
            # lacks: seven per element on `actions` alone.
            return None, True
        try:
            return unknown.QueryInterface(interface), True
        except Exception:  # noqa: BLE001 - the same question, one call later
            return None, False

    def _call_pattern(self, node, action):
        """Perform `action` through its pattern; False where it is not offered.

        The split between False and an exception is deliberate. False means
        "this element publishes no such pattern", which `click` answers by
        trying its next route; `CapabilityUnsupported` means the pattern was
        there and refused the call, which a caller needs to see -- a disabled
        button's Invoke really did fail, and quietly trying something else would
        hide that.
        """
        pattern_key, method = _ACTIONS[action]
        pattern = self._pattern(node, pattern_key)
        if pattern is None:
            return False
        try:
            getattr(pattern, method)()
        except Exception as exc:
            raise self._refuse(
                f"the {action} pattern failed on this element", exc
            ) from exc
        return True

    def _document_text(self, pattern):
        """A Text pattern's whole text, or None where it will not give it.

        `GetText(-1)` is the documented "all of it": a negative length means the
        range is not truncated, where a positive one is a character count.
        """
        document = _null_to_none(_current(pattern, "DocumentRange"))
        if document is None:
            return None
        try:
            return document.GetText(-1)
        except Exception:  # noqa: BLE001 - a range that will not answer
            return None

    # -- elements ----------------------------------------------------------

    def root_element(self):
        """The desktop element, which is UI Automation's tree root.

        Not an application the way it is on Linux: UIA has no per-application
        node, so this element's children are the toplevel windows themselves and
        a window's parent is the desktop. Anything grouping windows by their
        parent -- `pyguitest inspect` does -- therefore shows the desktop
        element's own name as the group heading, which is a difference from the
        Linux output rather than a bug; docs/validation.md carries it among the
        things the first real run confirms.
        """
        self.require(Capability.ELEMENT_TREE)
        return Element(self._root_node(), self)

    def _root_node(self):
        """The desktop element pointer, or a typed refusal.

        `GetRootElement` is an ordinary cross-process call into the UI
        Automation core, and fails the way `FindAll` and `ElementFromPoint`
        on the same object do -- an RPC failure to an out-of-process
        provider, a session-state transition, an automation object that has
        been disconnected. Every other COM call in this backend translates
        that into a typed refusal; this one used to let a raw `COMError`
        out of `root_element()` and `find_elements()`, which is not part of
        this package's API.
        """
        try:
            return self._uia().GetRootElement()
        except Exception as exc:
            raise CapabilityUnsupported(
                Capability.ELEMENT_TREE,
                self.name,
                f"UI Automation would not hand back the desktop element: {exc}",
            ) from exc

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
        """Search the element tree, answering exactly what was asked.

        Two layers, and the second is what makes the answer right. UIA is asked
        to narrow the tree itself -- one property condition per filter it can
        express, folded into a single condition -- because walking a browser's
        several thousand elements one COM call at a time is the difference
        between a search and a hang. Everything that comes back is then checked
        against the same predicate `atspi.find_elements` applies, which is what
        makes the two backends agree about what a role, a name and a state mean
        -- and what keeps a condition this module got subtly wrong from becoming
        a silently missing match: the narrowing can only come back coarser than
        asked, and the predicate is the answer.

        `name`/`description` take a plain string (exact match) or a compiled
        regex (`.search()`); `enabled`/`visible` filter on element state;
        `predicate` is an arbitrary `Element -> bool` for anything else, which
        together with `Element.parent`/`.children`/`.is_ancestor_of` covers
        ancestor and descendant queries without a dedicated relation API.
        """
        self.require(Capability.ELEMENT_TREE)
        root = within.node if within is not None else self._root_node()
        conditions = self._conditions(role, name, enabled, visible, description)
        matches = self._build_predicate(
            role, name, enabled, visible, description, predicate
        )
        nodes = list(self._find(root, TreeScope_Descendants, conditions))
        if within is not None:
            # A `within=` search covers the window's popups too -- see
            # `_popup_roots` for why they are part of the window's UI even
            # though UIA roots them at the desktop. The popup root itself is
            # a candidate (the open menu IS the Menu element), and the roots
            # arrive after the subtree so an in-window match still wins.
            for popup in self._popup_roots(within):
                try:
                    extra = self._find(popup, TreeScope_Descendants, conditions)
                except PyGUITestError:
                    # The popup closed between its discovery and this walk --
                    # the fate of menus. Supplemental means supplemental: the
                    # subtree's own matches stand whatever a popup does.
                    continue
                nodes.append(popup)
                nodes.extend(extra)
        found = []
        seen = set()
        for node in nodes:
            if not matches(node):
                continue
            key = _runtime_key(node)
            if key in seen:
                continue
            seen.add(key)
            found.append(Element(node, self))
        return found

    def _popup_roots(self, within):
        """Top-level popups of `within`'s process: where Windows parks menus.

        A Win32 context menu is its own `#32768` toplevel, and a WPF or UWP
        popup a toplevel Menu -- both rooted at the desktop, not under the
        window that opened them, unlike AT-SPI, which parents an
        application's menus inside its own tree. "Within this window"
        includes them deliberately: an open menu is part of the window's UI
        as the user sees it, and a generated script's
        `gui.menu_item(..., within=window)` -- transcribed from a real click
        in that window's own menu -- must find on replay what the recorder
        resolved live. Measured on Windows 10 19045: the recorder fixture's
        context-menu item was unreachable through any `within=` search, and
        the replayed script died at it.

        Best-effort and additive: a condition that cannot be built or a
        desktop listing that fails narrows the search back to the subtree it
        always covered, never to an error.

        Only for a scope whose UI a popup can belong to: a window or dialog
        (the menu opened from it), or a menu itself (whose *submenus* are
        separate popup toplevels too, so walking an open menu must see
        them). "Within this entry" means that entry's own subtree and
        nothing more -- a floating menu is no part of a text field, and
        matching one there would answer a search with an element the caller
        scoped away. The gate also keeps the two desktop listings off every
        deep `element.find()`, where they would be pure cost.
        """
        if within.role not in ("window", "dialog", "menu"):
            return []
        pid = _current(within.node, "CurrentProcessId", None)
        if not pid:
            return []
        try:
            root = self._root_node()
        except PyGUITestError:
            return []
        # Owned by the scoped window, not merely by its process: two windows
        # of one process can each open a menu, and a pid test alone would
        # answer a `within=A` search with window B's open menu item. The
        # anchor is the root of the Win32 owner chain, which a window, its
        # dialogs, and every level of its menu tree share -- and None (no
        # hwnd, unreadable chain) keeps the candidate, see `_owner_anchor`.
        anchor = _owner_anchor(_current(within.node, "CurrentNativeWindowHandle", 0))
        # The anchor rule is deliberately as coarse as ownership allows it to
        # be. Win32 roots every level of a menu tree at the owner chain's
        # top -- a submenu is its own #32768 owned by the ROOT owner window,
        # not by its parent popup (measured on Windows 10) -- so requiring
        # the chain to pass through the scoped window would cost a dialog
        # its own submenus. The price is that two sibling dialogs under one
        # root cannot be told apart by ownership: a popup opened from one
        # is accepted while searching within the other. Ownership carries no
        # finer answer; the coarse rule keeps the measured menus findable.
        try:
            scope_key = _runtime_key(within.node)
        except Exception:  # noqa: BLE001 - unreadable identity keeps the root
            scope_key = None
        roots: list[Any] = []
        for condition, eligible in (
            (
                self._property_condition(UIA_ClassNamePropertyId, "#32768"),
                lambda node: _current(node, "CurrentClassName", "") == "#32768",
            ),
            (
                self._property_condition(UIA_ControlTypePropertyId, 50009),
                lambda node: _current(node, "CurrentControlType", 0) == 50009,
            ),
        ):
            if condition is None:
                continue
            try:
                candidates = self._find(root, TreeScope_Children, condition)
            except PyGUITestError:
                continue
            for node in candidates:
                # Re-asked rather than trusted: this backend explicitly
                # supports providers that ignore a pushed-down condition
                # (see find_elements' post-filtering), and here the
                # condition IS the eligibility -- unchecked, a provider
                # answering every desktop child would hand a same-process
                # ordinary window to the walk below as if it were a popup.
                if not eligible(node):
                    continue
                if _current(node, "CurrentProcessId", None) != pid:
                    continue
                if _same_element(node, scope_key):
                    # A menu scope is itself a desktop-level popup, so this
                    # listing rediscovers it -- and the subtree search
                    # already covered it. Appended anyway, "within this
                    # menu" answered with the menu itself.
                    continue
                if anchor:
                    hwnd = _current(node, "CurrentNativeWindowHandle", 0)
                    owner = _owner_anchor(hwnd)
                    # Self-anchored means the popup has no owner link at
                    # all (WPF menus from a background window), which is
                    # "cannot tell", not "another window's": only a popup
                    # whose chain really roots elsewhere is excluded.
                    if owner and owner != anchor and owner != hwnd:
                        continue
                roots.append(node)
        return roots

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
        """A `node -> bool` function applying every filter a search was given.

        Mirrors `atspi._build_predicate` deliberately, defaults included: a
        provider that refuses `IsEnabled` counts as enabled, and one that refuses
        `IsOffscreen` counts as showing, because a caller about to try acting on
        the element is better served by trying than by a silent "it is not
        there". The role is compared against every control type this package
        reports for it *and* every spelling of the role that was asked for.
        """
        control_types = None if role is None else _control_types(role)
        asked = None if role is None else spellings(role)

        def matches(node):
            """Whether this node has the wanted role and matches the filters.

            The two text filters read their property through `_as_text`, so a
            provider that answers a name with something that is not a string is
            "not a match" rather than a `TypeError` out of the search -- the
            narrowing above can only come back coarser than asked, and a
            provider that ignores a condition entirely answers with everything,
            which is the case this half exists for.
            """
            control_type = _current(node, "CurrentControlType", None)
            if (
                control_types is not None
                and control_type not in control_types
                and not (
                    asked is not None
                    and _UNKNOWN_ROLE in asked
                    and control_type not in _UIA_ROLES
                )
            ):
                return False
            # The three context-dependent roles: `_control_types` widened the
            # visit to Window, Edit or Button wherever one of them was asked
            # for, so the candidates that are not actually what was asked are
            # rejected here -- by the role read in context, the same answer
            # `Element.role` gives. Without this, asking for a dialog returns
            # every window on the desktop; and the other direction holds too,
            # a modal is not an answer to `role="window"`.
            if (
                asked is not None
                and control_type in _REFINED_CONTROL_TYPES
                and _refined_role(node, control_type) not in asked
            ):
                return False
            if name is not None and not _matches_text(
                _as_text(_current(node, "CurrentName", "")), name
            ):
                return False
            if (
                enabled is not None
                and bool(_current(node, "CurrentIsEnabled", True)) != enabled
            ):
                return False
            if (
                visible is not None
                and bool(_current(node, "CurrentIsOffscreen", False)) == visible
            ):
                return False
            if description is not None and not _matches_text(
                _as_text(_current(node, "CurrentHelpText", "")), description
            ):
                return False
            if predicate is not None:
                return bool(predicate(Element(node, self)))
            return True

        return matches

    def _conditions(self, role, name, enabled, visible, description):
        """The filters UIA can apply itself, folded into one condition.

        UIA searches by property, and these are the same properties the filters
        read back, so every *exact* filter is pushed down to the providers --
        where a search over a browser's tree costs one call instead of one per
        element. Three things stay client-side because no property expresses
        them: a regex, a `predicate`, and a role, which is a translation of a
        control type rather than a property value and so becomes one condition
        per control type, or-ed where the role spans two.

        `None` for a filter that cannot be pushed down, and `None` for the whole
        answer where nothing could be. `_find` reads that as "no narrowing
        possible" and asks for everything in scope, which is the same tree the
        predicate is about to walk anyway.
        """
        parts = []
        if role is not None:
            parts.append(self._control_type_condition(role))
        if isinstance(name, str):
            parts.append(self._property_condition(UIA_NamePropertyId, name))
        if enabled is not None:
            parts.append(self._property_condition(UIA_IsEnabledPropertyId, enabled))
        if visible is not None:
            # The property is the inverse of the filter: asking for visible
            # elements is asking for the ones that are not offscreen.
            parts.append(
                self._property_condition(UIA_IsOffscreenPropertyId, not visible)
            )
        if isinstance(description, str):
            parts.append(self._property_condition(UIA_HelpTextPropertyId, description))
        return self._and(parts)

    def _control_type_condition(self, role):
        """A condition matching any control type this package reports as `role`.

        A single condition for most roles, and an *or* of them for a role that
        maps to more than one control type; `None` for a role UIA cannot report
        at all, which leaves the search unnarrowed and lets the predicate reject
        every candidate -- the honest answer for `role=Role.LABEL` on this platform.
        """
        if _UNKNOWN_ROLE in spellings(role):
            # Whatever the table has no name for, which no condition can say.
            return None
        parts = [
            self._property_condition(UIA_ControlTypePropertyId, control_type)
            for control_type in sorted(_control_types(role))
        ]
        return self._or(parts)

    def _property_condition(self, property_id, value):
        """A condition matching one property, or None where UIA refused it.

        A refusal is swallowed rather than raised, for a reason worth knowing: a
        property id this module transcribed wrongly would come back as an
        HRESULT error from every provider, and a search that narrows too little
        still answers correctly, because the predicate is what decides. Raising
        here would turn an unverifiable constant into a hard failure instead of
        a slow query.
        """
        try:
            return self._uia().CreatePropertyCondition(property_id, value)
        except Exception:  # noqa: BLE001 - coarse narrowing, never a wrong answer
            return None

    def _view_condition(self):
        """UIA's own control-view condition, or None where it cannot be had.

        The control view is the tree a user can interact with: providers filter
        out layout panes and decoration of their own accord, which makes it the
        closest thing UIA has to the accessible tree AT-SPI hands over. `FindAll`
        walks whichever view the condition selects, so every search here is
        combined with this one -- and a None falls back to the raw view, which is
        coarser but never wrong, since the predicate filters the result.

        Through `_null_to_none`, for the reason that helper exists: a NULL COM
        interface pointer is an ordinary Python object wrapping address zero,
        so `_and`'s `is not None` would keep it, `_fold` would hand it to
        `CreateAndCondition`, and a search that should have quietly fallen
        back to the raw view would raise instead.
        """
        return _null_to_none(_current(self._uia(), "ControlViewCondition"))

    def _true_condition(self):
        """UIA's match-everything condition, or None where it cannot be built."""
        try:
            return self._uia().CreateTrueCondition()
        except Exception:  # noqa: BLE001 - a condition this UIA will not make
            return None

    def _or(self, conditions):
        """One condition matching any of `conditions`, folded two at a time.

        None, for no narrowing, where any of them could not be built: an `or`
        over the rest would leave out what that one matches.
        """
        conditions = list(conditions)
        if any(condition is None for condition in conditions):
            return None
        return self._fold(conditions, "CreateOrCondition")

    def _and(self, conditions):
        """One condition matching all of `conditions`, plus the control view."""
        parts = [condition for condition in conditions if condition is not None]
        view = self._view_condition()
        if view is not None:
            parts.insert(0, view)
        return self._fold(parts, "CreateAndCondition")

    def _fold(self, conditions, method):
        """`conditions` combined by `method`, or None where there are none.

        `CreateAndCondition` and `CreateOrCondition` take exactly two
        conditions; the three-or-more forms want an array of interface pointers,
        which a Python caller has no good way to build through comtypes. Folding
        pairwise needs no array and asks the identical question -- and the
        nesting stays shallow, since the widest fold here is the five filters
        plus the control view.
        """
        parts = [condition for condition in conditions if condition is not None]
        if not parts:
            return None
        combined = parts[0]
        for part in parts[1:]:
            try:
                combined = getattr(self._uia(), method)(combined, part)
            except Exception as exc:
                raise CapabilityUnsupported(
                    Capability.ELEMENT_TREE,
                    self.name,
                    f"UI Automation could not build a search condition: {exc}",
                ) from exc
        return combined

    def _find(self, node, scope, condition):
        """`FindAll`'s answer as a list of element pointers.

        A search that fails at the top is a typed refusal rather than an empty
        list: an empty list is a real answer -- "nothing matched" -- and a caller
        has to be able to tell the two apart, which is the whole reason this
        package raises typed errors rather than returning zero.

        One failure is the real answer, though: `FindAll` on a container
        whose window has closed *would* raise `UIA_E_ELEMENTNOTAVAILABLE` --
        what UIA documents for the case -- and a dead container contains
        nothing, the rule `_elements_in` applies to one element vanishing
        mid-walk, applied here to the whole scope vanishing at once. Read as
        a refusal it reports "element gone" as a backend wedge, which would
        raise out of `wait_until_gone(..., within=dialog)` at exactly the
        moment the dialog closed, since `Session._poll_until` runs its
        producer unguarded.

        **Latent rather than observed, and worth being plain about.**
        Measured on Windows 10 19045 a `FindAll` against a dead container
        answers `S_OK` with an empty or NULL array instead -- a Win32
        `#32770` dialog, a WPF window and a UWP frame, closed gracefully and
        terminated, five combinations -- and the NULL is already absorbed by
        `_elements_in`. So no crash was ever seen in the field; this branch
        is verified by injecting the HRESULT, and is specific enough that a
        genuine `E_FAIL` still refuses.
        """
        if condition is None:
            condition = self._true_condition()
        if condition is None:
            raise CapabilityUnsupported(
                Capability.ELEMENT_TREE,
                self.name,
                "UI Automation would not build any search condition at all",
            )
        try:
            found = node.FindAll(scope, condition)
        except Exception as exc:
            if _element_gone(exc):
                return []
            raise CapabilityUnsupported(
                Capability.ELEMENT_TREE,
                self.name,
                f"UI Automation could not search this tree: {exc}",
            ) from exc
        return self._elements_in(found)

    def _elements_in(self, array):
        """Every element in an `IUIAutomationElementArray`.

        An element that vanishes between the search and this read is skipped
        rather than fatal: a desktop where windows open and close under a
        running test does that routinely, and one element closing is no reason
        to throw away the rest of the answer.

        A **NULL** pointer in the array is skipped by the same rule `_parent`
        records, and it was not: `GetElement` can hand back a pointer to address
        zero -- a slot the provider could not fill -- and wrapping one put a
        phantom `Element('unknown', '')` into a search's answer, an element that
        is not anywhere on the desktop, whose `alive` is False and whose every
        property answers the empty default. A caller filtering a search result
        cannot tell one from a real element that has gone quiet; skipping it
        says what the provider meant.
        """
        if array is None:
            return []
        count = _current(array, "Length", 0) or 0
        found = []
        for index in range(count):
            try:
                element = _null_to_none(array.GetElement(index))
            except Exception:  # noqa: BLE001,S112 - an element gone mid-walk
                continue
            if element is not None:
                found.append(element)
        return found

    # -- geometry ----------------------------------------------------------

    def extents(self, element):
        """An element's (x, y, width, height) in screen coordinates, or None.

        No parameter about which coordinate space these are in, because there is
        no ambiguity to resolve: UIA answers in physical screen pixels, which is
        what `win32` reads and injects in, and what a caller sees in a
        screenshot.
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        return self._rect(element.node)

    def same_element(self, a, b):
        """Whether two wrappers name one element, by UIA runtime identity.

        True or False where both identities can be read -- and False is
        authoritative here, unlike on the AT-SPI side: there is no second
        registration a Windows element could be reached through, so two
        different runtime ids are two different controls, however alike
        their published fields. `Session.pointer_reaches` turns that into
        refusing a covered same-named twin it used to bless. None where an
        identity cannot be read, which hands the caller back its own
        field-by-field judgement.

        `GetRuntimeId` is read directly rather than through `_runtime_key`:
        that helper's refusal fallback is `id(node)` -- pointer identity,
        which two COM wrappers of one element do not share. For its caller
        (deduplication) that only under-merges; here it would turn "could
        not read" into an authoritative False.
        """
        try:
            mine = tuple(a.node.GetRuntimeId())
            theirs = tuple(b.node.GetRuntimeId())
        except Exception:  # noqa: BLE001 - an unreadable identity is no answer
            return None
        return mine == theirs

    def _rect(self, node):
        """One element's screen rectangle, or None where it has no useful one.

        UIA's rectangle is left/top/right/bottom, converted here to the
        (x, y, width, height) every backend in this package answers with. An
        element occupying no screen space reports an empty rectangle -- all
        four fields zero -- which is the ordinary answer for something not
        currently laid out, so it comes back as None rather than as a
        zero-sized box at the origin, exactly as `atspi` treats the same case.
        """
        rect = _current(node, "CurrentBoundingRectangle")
        if rect is None:
            return None
        left, top = int(rect.left), int(rect.top)
        width, height = int(rect.right) - left, int(rect.bottom) - top
        if width <= 0 or height <= 0:
            return None
        return (left, top, width, height)

    def element_at(self, x, y, *, pid=None):
        """The deepest element at a screen point, or None.

        `pid` is accepted for signature parity with the AT-SPI backend, which
        needs it to answer on pure Wayland; UIA hit-tests in real screen
        coordinates and resolves stacking itself, so it has no use for the
        scope and ignores it.

        `ElementFromPoint` answers with the element at the point -- the topmost
        one, as the provider sees it -- and the point is then followed down
        through the children that really contain it: the same descent the AT-SPI
        backend does, for the same reason. A provider may answer hit tests with
        a container, and a caller asking what is at a point wants the widget
        under the pointer rather than the window it sits in.

        An element whose rectangle does not contain the point is rejected rather
        than returned, which is the rule `atspi.element_at` applies too: a
        provider reporting rectangles it does not cover cannot be checked any
        other way, and answering with an element that is demonstrably somewhere
        else would be worse than answering None.

        None as well where the element under the point was removed before it
        could be read -- UIA documents `UIA_E_ELEMENTNOTAVAILABLE` for exactly
        that race, and on a desktop where windows open and close under a running
        test it is ordinary rather than exceptional.

        `_uia` is asked *outside* that hedge: a closed backend's typed refusal
        is about this backend, not about the point, and `close()` documents
        that hit tests refuse loudly rather than failing on a None -- swallowed
        into "nothing is at that point" it sent a caller chasing their desktop
        for a fault that is in their own session handling.
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        automation = self._uia()
        try:
            node = _null_to_none(
                automation.ElementFromPoint(_point(self._client, x, y))
            )
        except Exception:  # noqa: BLE001 - that race, or a provider that refuses
            return None
        if node is None or not self._covers(node, x, y):
            return None
        node = self._descend(node, x, y)
        button = self._button_over_a_tab(node, x, y)
        return Element(node if button is None else button, self)

    def _button_over_a_tab(self, node, x, y):
        """The button drawn over the tab `node` at the point, or None.

        A Qt tab bar too narrow for its tabs draws its two scroll buttons on
        top of them and publishes the buttons as the tabs' siblings, listed
        after them, so the hit test names the tab underneath. A click there
        scrolls the bar. Measured on Windows 10: the middle of "Scroll Right"
        answered `page tab 'Sliders & Ranges'`. A bar whose tabs all fit
        publishes neither button.

        One of three hand-synchronized copies of this quirk's rule --
        `AtspiBackend._button_over_a_tab` (which also requires SHOWING,
        because the Qt builds there publish both buttons on every bar) and
        `MacosBackend._hit` are the others. A refinement here almost
        certainly belongs in them too.
        """
        if Element(node, self).role != Role.PAGE_TAB:
            return None
        bar = self._parent(node)
        for sibling in () if bar is None else self._children_under_point(bar):
            if (
                self._covers(sibling, x, y)
                and Element(sibling, self).role == Role.PUSH_BUTTON
            ):
                return sibling
        return None

    def _descend(self, node, x, y):
        """Follow the point down to the deepest child that really covers it.

        One level at a time rather than by asking `ElementFromPoint` again: that
        call is desktop-wide, so asking it about a point inside the element it
        just returned would answer with the same element again. Bounded by
        `_MAX_DEPTH`, so a provider reporting a cycle cannot make this spin.
        """
        for _ in range(_MAX_DEPTH):
            child = self._child_at(node, x, y)
            if child is None:
                return node
            node = child
        return node

    def _child_at(self, node, x, y):
        """The child of `node` whose own rectangle contains the point, or None."""
        for child in self._children_under_point(node):
            if self._covers(child, x, y):
                return child
        return None

    def _children_under_point(self, node):
        """`node`'s children, or none where its provider will not list them.

        The element the hit test has already found is then the answer, rather
        than an error about what might be inside it.
        """
        try:
            return self._children(node)
        except PyGUITestError:
            return ()

    def _covers(self, node, x, y):
        """Whether the element's own rectangle contains the point.

        `base.rect_contains`, so the half-open edge-ownership rule every
        hit test shares lives once.
        """
        return rect_contains(self._rect(node), x, y)

    def _children(self, node):
        """`node`'s children in the control view, in the provider's order.

        One `FindAll` rather than a walker loop, for two reasons: it is one COM
        call instead of one per child, and it cannot spin on a provider that
        reports a cycle, where stepping through siblings until the walker
        answers None could.
        """
        return self._find(node, TreeScope_Children, self._view_condition())

    def _parent(self, node):
        """The containing element in the control view, or None at the root.

        The walker is asked here rather than `FindAll`, because there is no
        parent-scoped search: `TreeScope_Parent` selects the parent *of each
        element in a set that satisfied a condition*, which is a different
        question. The walker also answers in the control view, matching the
        condition `_children` searches with.

        `_null_to_none` is what makes "or None at the root" true, and it was
        not: COM answers the root's parent with a **NULL pointer**, which is a
        perfectly ordinary Python object and emphatically not `None`, so the
        `is None` this used to rely on never fired. Measured live against real
        UI Automation, where `root_element().parent` came back as
        `Element('unknown', '')` -- an element wrapping a null pointer, whose
        `alive` is False and whose every property answers the empty default --
        instead of the None the caller is told to expect. No fake could have
        shown it: a fake written in Python returns None because that is what
        Python does.
        """
        walker = _current(self._uia(), "ControlViewWalker")
        if walker is None:
            return None
        try:
            return _null_to_none(walker.GetParentElement(node))
        except Exception:  # noqa: BLE001 - a parent that will not answer
            return None

    def _same(self, first, second):
        """Whether two element pointers are the same element.

        `CompareElements`, not `==`: two COM pointers to one element are
        different addresses as often as not, so comparing them directly would
        answer "no" about an element and itself.
        """
        try:
            return bool(self._uia().CompareElements(first, second))
        except Exception:  # noqa: BLE001 - one of them is gone, so: not the same
            return False
