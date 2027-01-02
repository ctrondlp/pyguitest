"""pyguitest -- cross-platform GUI automation.

Successor to X11::GUITest. The shape of this API follows an audit of all 50 of
that module's exports against Wayland (docs/developers/wayland-audit.md), whose
finding was that a faithful port is the wrong target: 13 functions carry over
unchanged, 6 have no path on any compositor, and the rest change shape.

Two things follow, and both are visible in the API.

Capability negotiation is public. Nineteen of the legacy functions vary by
desktop, so a call cannot just return zero on failure -- callers ask first:

    import pyguitest
    from pyguitest import Capability

    gui = pyguitest.connect()
    if gui.supports(Capability.WINDOW_GEOMETRY):
        ...

Elements lead, coordinates follow. AT-SPI answers what the window-tree walk was
really used for, needs neither geometry nor injection permission, and behaves
identically under X11 and Wayland -- the one layer with no backend matrix.
"""

from __future__ import annotations

import contextlib
import ctypes
import itertools
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeVar, cast

from . import backends, compat, inspect, macapp, winapp
from .app import Application
from .backends import Element, GUIBackend, ImageMatch, NullBackend, Screen, Window
from .backends.base import CLICK_ROUTES, matches_text, rect_contains
from .backends.composite import CaptureFallbackWarning
from .backends.cosmic import HandshakeRefusalWarning
from .backends.input import KeymapWarning
from .capabilities import TIERS, Capability, CapabilitySet, Tier
from .errors import (
    AccessibilityViolation,
    BackendCallTimeout,
    BackendUnavailable,
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    ClipboardMismatch,
    ElementGone,
    ElementNotActionable,
    ElementNotFound,
    FocusMismatch,
    ImageNotFound,
    PermissionRequired,
    PortalTimeout,
    PyGUITestError,
    VersionTooOld,
    WindowNotFound,
)
from .png import png_size as _png_size
from .roles import Role, spellings
from .sendkeys import KeySender
from .session import (
    _PROCESS_QUERY_LIMITED_INFORMATION,
    Compositor,
    Environment,
    SessionType,
    _last_error,
    _platform,
    _win32_lib,
    detect,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import TracebackType

    # Annotation-only: backends.windows pulls in the compositor IPC clients,
    # and importing it here would make that eager for every user of the
    # package, including the ones on a backend that never touches it.
    from .backends.windows import WindowEvent

_T = TypeVar("_T")

_ROLE_NAMES = spellings(
    [
        value
        for key, value in vars(Role).items()
        if key.isupper() and isinstance(value, str)
    ]
)
"""Every role name `Role` lists, in each spelling at-spi2 gives it."""

__version__ = "0.41.0"

__all__ = [
    "connect",
    "Session",
    "Application",
    "detect",
    "quote_for_type",
    "Role",
    "NAMED_ROLES",
    "Capability",
    "CapabilitySet",
    "SESSION_CAPABILITIES",
    "Tier",
    "TIERS",
    "Environment",
    "SessionType",
    "Compositor",
    "GUIBackend",
    "Element",
    "Window",
    "Screen",
    "ImageMatch",
    "NullBackend",
    "PyGUITestError",
    "AccessibilityViolation",
    "BackendCallTimeout",
    "BackendUnavailable",
    "CapabilityUnsupported",
    "CaptureFallbackWarning",
    "CaptureRegionUnsupported",
    "ClipboardMismatch",
    "ElementGone",
    "ElementNotActionable",
    "ElementNotFound",
    "FocusMismatch",
    "HandshakeRefusalWarning",
    "ImageNotFound",
    "KeymapWarning",
    "PermissionRequired",
    "PortalTimeout",
    "VersionTooOld",
    "WindowNotFound",
    "require_version",
    "backends",
    "compat",
]

# The characters send_keys treats as syntax. Preserved from X11::GUITest so
# existing scripts' quoted strings keep working -- with one fix: the original
# QuoteStringForSendKeys omitted # despite it being a modifier there too (the
# Super prefix here, Meta upstream -- see backends.base.MODIFIER_KEYS for why
# the two parted), so a literal # slipped through unescaped. & (AltGr) is
# excluded on purpose, matching upstream. Braces are escaped, so "{&}" cannot
# be fed *through* here -- it comes back as "{{}&{}}" with the & still live.
# It goes into the quoted result instead: see quote_for_type's docstring.
_SENDKEYS_SPECIAL = re.compile(r"([\^%+~#(){}])")


def quote_for_type(text: str | None) -> str | None:
    r"""Escape the characters `send_keys` reads as syntax.

    Replaces X11::GUITest's QuoteStringForSendKeys: each of ^ % + ~ # ( )
    { } is wrapped in braces -- `#` included, which upstream left out, so a
    `#` in the text was read as a modifier -- and
    send_keys(quote_for_type(text)) then sends `text` literally.

    Two exceptions to "literally", and the first is the one that bites.
    **Whitespace is not escaped and is not literal text either.** `\n` and
    `\r` each send Enter and `\t` sends Tab, because that is what
    send_keys does with them, so text carrying Windows line endings sends
    *two* Returns per break (`"a\r\nb"` arrives as a, Enter, Enter, b) and
    a tab arrives as a focus change rather than as whitespace.

    Normalize the line endings to LF before calling this, and note that
    type_text is not the way around it. Where a control character is a
    command rather than text -- `_CONTROL_VK` on win32, `_CONTROL_KEYSYMS`
    on x11 and the portal -- it sends `\r` and `\n` as Enter too, so CRLF
    arrives as two Enters by that route as well; macOS posts each as the
    character it is (`CGEventKeyboardSetUnicodeString`), and what the
    target makes of a bare carriage return is then its decision rather
    than the package's. No route collapses a CRLF into one break;
    normalizing first is the fix.

    The second, deliberately kept from upstream: `&` (AltGr) is not
    escaped, so a `&` in `text` is read as the modifier. `{&}` is the literal
    spelling, but it cannot be passed *in*: braces are escaped too, so
    `quote_for_type("{&}")` returns `{{}&{}}` and the `&` is a modifier
    again. Apply it to the result:

        gui.send_keys(quote_for_type(text).replace("&", "{&}"))
    """
    if text is None:
        return None
    return _SENDKEYS_SPECIAL.sub(r"{\1}", text)


def _release_tuple(version: str, what: str) -> tuple[int, ...]:
    """Parse a dotted release like "0.17" into comparable integers."""
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        raise ValueError(
            f"{what} {version!r} is not a dotted release like '0.17' or '0.17.1'"
        ) from None


def require_version(minimum: str) -> None:
    """Raise VersionTooOld unless this pyguitest is at least `minimum`.

    For a script that travels: state the release it was checked against at
    the top -- pyguitest.require_version("0.18") -- and an older install
    fails right there, naming both versions and the pip command, instead of
    part way through a run with an AttributeError on an API that release
    does not have. Also available on the session as gui.require_version(),
    the counterpart of gui.require() for the package itself rather than
    the desktop.

    `minimum` is a dotted release like "0.17" or "0.17.2", compared
    numerically per component against the components it names -- "0.17"
    accepts every 0.17.x. It is a floor, not a pin: a newer pyguitest
    passes, matching the `>=` a requirements file would state.
    """
    floor = _release_tuple(minimum, "minimum version")
    installed = _release_tuple(__version__, "installed version")
    if installed[: len(floor)] < floor:
        raise VersionTooOld(minimum, __version__)


NAMED_ROLES = (
    Role.PUSH_BUTTON,
    Role.TOGGLE_BUTTON,
    Role.CHECK_BOX,
    Role.RADIO_BUTTON,
    Role.LINK,
    Role.ENTRY,
    Role.PASSWORD_TEXT,
    Role.SPIN_BUTTON,
    Role.COMBO_BOX,
    Role.MENU_ITEM,
    Role.CHECK_MENU_ITEM,
    Role.RADIO_MENU_ITEM,
    Role.PAGE_TAB,
    Role.SLIDER,
)
"""Roles an accessible name is required of, by default.

The line is drawn at *act on it by name*: everything here is something a
user operates and therefore has to be able to identify, and it is also
exactly what this package's own locators match on, so an unnamed one cannot
be scripted either.

What is deliberately absent matters as much. Content roles (LABEL, HEADING,
PARAGRAPH, TEXT, TABLE_CELL, LIST_ITEM, TREE_ITEM) carry their text as
content rather than as a name. Structural ones (PANEL, SCROLL_PANE,
VIEWPORT, SEPARATOR, TOOL_BAR, STATUS_BAR) are furniture. IMAGE and ICON are
frequently decorative, and flagging every decorative icon would bury the
real findings. Containers (LIST, MENU, TREE, TABLE, PAGE_TAB_LIST) are
named by their label, if anything.

An assertion nobody can switch on is worth nothing, so this errs toward
quiet. Pass `roles=` to any of the assertions to widen or narrow it.
"""

SESSION_CAPABILITIES = frozenset({Capability.PROCESS_LAUNCH, Capability.TIMING})
"""Capabilities Session implements itself, on any backend.

They never touched a display server, so they are available even when no backend
could be found at all. Capability.IMAGE_LOCATE is tier-PORTABLE for the same
"no display server" reason but is deliberately not listed here: it still
needs `compare` on PATH, so unlike these two it is not always available and
stays backend-provided.
"""


_EVENT_SLICE = 1.0
"""Longest single event subscription an event-driven wait makes before it
checks the current state again. See `Session._in_event_slices`."""

_PS_TIMEOUT = 5
"""Seconds to allow `ps`. Bounded because it backs a polling loop."""


_MODIFIER_KEY = re.compile(
    r"(?:KEY_)?(?:"
    r"(?:control|ctrl|shift|alt|meta|super|hyper|logo|win)(?:_?[lr])?"
    r"|(?:left|right)(?:ctrl|shift|alt|meta)"
    r"|iso_level[35]_shift|mode_switch|altgr"
    r"|caps_?lock|num_?lock|shift_lock"
    # ydotool's names are evdev codes: both Ctrl, Shift, Alt and Meta keys,
    # Caps Lock and Num Lock.
    r"|29|97|42|54|56|100|125|126|58|69"
    r")",
    re.IGNORECASE,
)
"""A key name that changes the modifier state, in any transport's spelling."""

_KWIN_MODIFIER_GAP = 0.03
"""Seconds KWin is given to deliver a key before a modifier may follow it.

With an input-method service running -- Plasma starts its on-screen
keyboard as one -- KWin on Wayland hands each ordinary key to that process,
which passes it on to the application, while a change of modifiers goes to
the application directly. So a modifier sent straight after a key arrives
first: `hello` followed by Ctrl was read as five Ctrl chords, and a Ctrl
released straight after its key had already gone when the key arrived.
Neither path acknowledges delivery, so there is nothing to wait on but
time. Measured on KWin 6.6.4: wrong nearly every time with no gap, and
never from 2 ms up. The rest is margin for a loaded machine.
"""


def _title_pattern(title: str | re.Pattern[str]) -> re.Pattern[str]:
    """A compiled regex for matching a window/element title.

    A plain string is escaped first, so it matches itself literally as a
    substring -- round-tripping a real `Window.title` back into
    find_window/wait_for_window/window_element must not silently
    misinterpret it as regex syntax, which any title containing `()`,
    `.`, `+`, `[]` and the rest otherwise would (found live: GNOME Text
    Editor's own default title, "New Document (Draft) - Text Editor",
    does not match itself unescaped, since `(Draft)` reads as a capture
    group). An already-compiled `re.Pattern` is used as-is, for callers who
    want real regex power -- that half, and only that half, is the
    convention `elements`/`element` use for `name`/`description` via
    `matches_text`: a plain-string name there matches exactly, where a
    plain-string title here matches as a substring. See find_windows'
    docstring for why the two differ on purpose.
    """
    if isinstance(title, re.Pattern):
        return title
    return re.compile(re.escape(title))


def _app_id_match(window_app_id: str, wanted: str | Sequence[str]) -> bool:
    """Whether `window_app_id` is one of the ids `wanted` names.

    One id or several. A window's application id is not the same string on
    both protocols -- the `xdg_toplevel` id on Wayland, the class half of
    `WM_CLASS` on X11 -- and neither is derivable from the other
    ("org.gnome.TextEditor" against "gnome-text-editor"), so a script
    replaying a recording made on the other one has to name both rather than
    have a rule invented for it here. Each entry is still an exact match, not
    a substring or a pattern, and an empty `window_app_id` matches nothing at
    all -- that is "unset" rather than an identifier (see Window.app_id),
    including when `wanted` names "" explicitly.
    """
    if not window_app_id:
        return False
    if isinstance(wanted, str):
        return window_app_id == wanted
    return window_app_id in wanted


def _ps(*argv: str) -> subprocess.CompletedProcess[str] | None:
    """Run `ps`, returning its result, or None if it could not be run.

    The portable half of process inspection. /proc is a Linux shape, not a
    POSIX one: FreeBSD does not mount it by default and its native procfs
    exposes `status` rather than `cmdline`/`stat`, so every reader below
    needs a second route. `ps` is that route, following the same rule as
    tools.py and ADR-001 -- adapt a maintained CLI rather than take a
    dependency -- and BSD-style syntax works on procps too, so one call
    covers Linux, FreeBSD and macOS.

    The whole result is returned, not just stdout on success, because the
    exit status carries an answer the caller needs: `ps -p` exits *1* with
    no rows for a pid that has gone, on procps and FreeBSD alike, and that
    is a different fact from "ps is unusable here". Collapsing the two into
    None is what made wait_for_idle raise for an exited process.
    """
    try:
        return subprocess.run(
            ["ps", *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_PS_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _have_proc() -> bool:
    """Whether a Linux-shaped /proc is present *and* readable.

    Both halves matter. FreeBSD without linprocfs has no /proc at all, and
    a container with `hidepid=2` has one this process cannot read -- the
    fallback is for both.
    """
    try:
        with open("/proc/self/stat"):
            return True
    except OSError:
        return False


def _proc_pids() -> Iterator[int]:
    """Every currently-visible pid, from /proc's numeric entries."""
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            yield int(entry)


def _process_cmdline(pid: int) -> str:
    """`pid`'s full command line, space-joined, or "" if already gone.

    Reads cmdline rather than /proc/<pid>/comm, which truncates at 15
    characters on Linux and would silently fail to match most real
    application names.
    """
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            raw = handle.read()
    except OSError:
        return ""
    return " ".join(part.decode(errors="replace") for part in raw.split(b"\0") if part)


def _process_table() -> dict[int, str]:
    """Every visible process, as pid -> command line.

    From /proc where it works, `ps axo pid= -o args= -ww` otherwise -- one
    call for the enumeration and the command lines together. Raises
    PyGUITestError when neither is available, rather than reporting an
    empty process table, which would read as "your process is not running".

    Windows has neither, and `_windows_process_table` answers there through
    `CreateToolhelp32Snapshot`. The value it returns is the executable's
    filename rather than a command line -- the one place this function's own
    contract is narrower on one platform, documented on both that function and
    `Session.wait_for_process`, which is what a caller reads.

    The two separate `-o` flags are not a style choice. FreeBSD's ps takes
    everything after `=` as the header for the *last* keyword in that
    argument, so the tidier `-o pid=,args=` asks it for a single pid column
    headed ",args=" and hands back empty command lines. Verified on FreeBSD
    15, where it made wait_for_process match nothing at all.

    The `-ww` is not a style choice either. Without it, `ps` truncates
    `args` to the width it believes its output has, and that width follows
    the terminal rather than the call: the same command came back 76 columns
    wide in one session on FreeBSD 15 and 22 in another, with the window and
    COLUMNS as the only difference. Whatever falls past the cut is gone
    mid-word. Long is the ordinary case, not the exotic one: an interpreter
    running a script carries its own path and the whole script name ahead of
    whatever a caller searches for. Measured live, where it made
    wait_for_process return None for a process that was demonstrably
    running -- the token being searched for sat at the end of the line, past
    where the cut fell. The doubled flag is the BSD spelling for "as many
    columns as it takes", and it lifts the cap whatever the window says;
    procps honors it too, so this is still one call covering every platform
    that reaches it -- Linux takes the /proc route above and never gets
    here.
    """
    if _platform() == "win32":
        return _windows_process_table()
    if _have_proc():
        return {pid: _process_cmdline(pid) for pid in _proc_pids()}
    result = _ps("axo", "pid=", "-o", "args=", "-ww")
    if result is None or result.returncode != 0:
        raise PyGUITestError(
            "cannot list processes: no readable /proc and no usable `ps`. "
            "wait_for_process needs one of the two."
        )
    table = {}
    for line in result.stdout.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid.isdigit():
            table[int(pid)] = args.strip()
    return table


def _parent_pid(pid: int) -> int | None:
    """`pid`'s parent, or None where it has gone or cannot be read."""
    if _have_proc():
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                # After the last ")": the name in the parentheses is free text.
                return int(handle.read().rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            return None
    result = _ps("-o", "ppid=", "-p", str(pid))
    try:
        return int(result.stdout) if result is not None else None
    except ValueError:
        return None


def _own_lineage() -> set[int]:
    """This process and everything that started it."""
    pid: int | None = os.getppid()
    lineage = {os.getpid()}
    while pid and pid not in lineage:
        lineage.add(pid)
        # Windows has neither /proc nor ps, and reuses a dead parent's pid.
        pid = None if _platform() == "win32" else _parent_pid(pid)
    return lineage


def _parse_cpu_time(text: str) -> tuple[float, float]:
    """`ps` CPU time as (seconds, the resolution it was reported at).

    Both formats in one parser, and the resolution *derived* rather than
    assumed: procps prints `[[DD-]HH:]MM:SS` -- whole seconds -- while
    FreeBSD prints `MM:SS.ss`. Which one is in front of us decides whether
    idleness can be measured at all (see wait_for_idle), so guessing per
    platform would be exactly the wrong move; the fractional digits say it.
    """
    text = text.strip()
    days = 0.0
    if "-" in text:
        day_part, _, text = text.partition("-")
        days = float(day_part)
    parts = text.split(":")
    seconds = float(parts[-1])
    minutes = float(parts[-2]) if len(parts) > 1 else 0.0
    hours = float(parts[-3]) if len(parts) > 2 else 0.0
    _, _, fraction = parts[-1].partition(".")
    resolution = 10.0 ** -len(fraction) if fraction else 1.0
    return days * 86400 + hours * 3600 + minutes * 60 + seconds, resolution


_WINDOWS_TICKS_PER_SECOND = 10_000_000
"""A `FILETIME`'s own unit: 100 nanoseconds, so this many ticks make a
second -- four orders of magnitude finer than /proc's centisecond clock,
which is why `wait_for_idle`'s coarseness guard (`resolution > interval`)
never has anything to say on Windows."""

_ERROR_ACCESS_DENIED = 5
"""`OpenProcess`'s `GetLastError` for a process that exists but this one may
not query -- ordinarily a service or another user's session -- as against 87
(`ERROR_INVALID_PARAMETER`) for a pid that simply does not exist."""

_TH32CS_SNAPPROCESS = 0x00000002
"""`CreateToolhelp32Snapshot`'s flag for "the process list". The snapshot is a
copy taken at one instant, which is what makes walking it safe while processes
start and exit underneath."""

_MAX_PATH = 260
"""`PROCESSENTRY32W.szExeFile`'s fixed size, in wide characters. A constant of
the structure rather than of the filesystem: the field is this long whatever a
long-path-enabled machine allows elsewhere."""

_INVALID_HANDLE_VALUE = (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1
"""What a failing `CreateToolhelp32Snapshot` returns, as a `c_void_p` restype
reads it.

The SDK defines it as `(HANDLE)-1`, and ctypes hands a `c_void_p` back as an
*unsigned* pointer-width integer -- so the value to compare against is every
bit set, which is width-dependent, rather than the -1 the documentation
writes. Computed from `sizeof(c_void_p)` for that reason and not written out
as a literal, which would be right on one ABI and wrong on the other.
"""


class _FILETIME(ctypes.Structure):
    """A Windows `FILETIME`: 100-nanosecond ticks, split across two DWORDs.

    Declared here rather than reached from `backends._winapi`: that module is
    backend infrastructure, and this probe stays independent of any backend --
    the same rule `session.py`'s own Windows probes follow, and the reason
    `_windows_process_cpu_seconds` loads kernel32 through `_win32_lib` rather
    than through a `Win32Backend` instance.
    """

    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _filetime_seconds(value: _FILETIME) -> float:
    """A `FILETIME` as seconds, from its two 32-bit halves."""
    ticks = (value.dwHighDateTime << 32) | value.dwLowDateTime
    return ticks / _WINDOWS_TICKS_PER_SECOND


class _PROCESSENTRY32W(ctypes.Structure):
    """One row of `CreateToolhelp32Snapshot`'s process list.

    Declared for the same reason and under the same rule as `_FILETIME` above:
    this probe stays independent of any backend, so the layout is written out
    here rather than reached from `backends._winapi`.

    Every field is a fixed-width alias and `szExeFile` is an array of 16-bit
    units rather than `ctypes.c_wchar`, which is `backends._winapi`'s rule and
    is not stylistic: `c_wchar` is four bytes on Linux against Windows' two, so
    a structure built from it lays out differently here than on the machine it
    describes -- and `dwSize`, which the API *validates*, is computed from that
    layout. Declared this way the size is the same everywhere and a test can
    assert it without a Windows machine.
    """

    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        # ULONG_PTR, so pointer-width: c_size_t rather than one of the 32-bit
        # aliases, or every field after it sits at the wrong offset on 64-bit.
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_uint16 * _MAX_PATH),
    ]


def _wide_field(buffer: Any) -> str:
    """A fixed-size wide-character field as a `str`, up to its NUL.

    The same job `backends._winapi.wide_string` does, written out again for the
    same reason the structure above is: these process probes run with no
    backend in the picture. Each unit is one UTF-16 code unit, which is what
    the field holds -- `ctypes.wstring_at` would read it at `wchar_t`'s width
    and get nonsense on Linux, where the layout tests run.
    """
    chars = []
    for unit in buffer:
        if not unit:
            break
        chars.append(chr(unit))
    return "".join(chars)


def _windows_process_table() -> dict[int, str]:
    """Every visible process on Windows, as pid -> executable filename.

    `CreateToolhelp32Snapshot` takes one instant's copy of the process list and
    `Process32FirstW`/`Process32NextW` walk it. No process handle is opened, so
    this sees services and other users' sessions exactly as it sees this user's
    own -- `OpenProcess` would refuse most of them, and a process table with
    holes in it is worse than none.

    **The value is `szExeFile` -- the executable's filename, and nothing else.**
    Not the path, and above all not the arguments, which is where this differs
    from every other platform: /proc and `ps` both hand back the whole command
    line, so `wait_for_process` matches against that there and against
    `"notepad.exe"` here. Windows does not carry a command line anywhere the
    Toolhelp API reaches; the only route to one is WMI's
    `Win32_Process.CommandLine`, and reaching it means a PowerShell or `wmic`
    subprocess -- around a second, once per poll, in a loop that runs every
    `interval` seconds, for a field most callers are not matching on. So the
    narrower answer is the one given, and `Session.wait_for_process` documents
    the cut rather than hiding it: a pattern that depends on an argument
    (`"manage.py runserver"`, or a script name behind `python.exe`) matches
    nothing here and times out.

    Raises `PyGUITestError` where the snapshot cannot be taken, for the reason
    `_process_table` raises rather than reporting an empty table: no processes
    at all reads as "your process is not running", which is never true.
    """
    kernel32 = _win32_lib("kernel32")
    if kernel32 is None:
        raise PyGUITestError("cannot list processes: kernel32 did not load")
    kernel32.CreateToolhelp32Snapshot.argtypes = (ctypes.c_ulong, ctypes.c_ulong)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(_PROCESSENTRY32W),
    )
    kernel32.Process32FirstW.restype = ctypes.c_int
    kernel32.Process32NextW.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(_PROCESSENTRY32W),
    )
    kernel32.Process32NextW.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    # INVALID_HANDLE_VALUE is -1, which comes back through a c_void_p restype
    # as the unsigned pointer-width value with every bit set -- so it is that,
    # rather than 0, that has to be tested for alongside a null handle.
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        raise PyGUITestError(
            "cannot list processes: CreateToolhelp32Snapshot failed, so this "
            "session's process list could not be read"
        )
    table = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        # Process32FirstW fails rather than returning an empty list when the
        # snapshot holds nothing, and it also fails when dwSize is wrong --
        # which is why that is set before the first call and not after it.
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            table[int(entry.th32ProcessID)] = _wide_field(entry.szExeFile)
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def _windows_process_cpu_seconds(pid: int) -> tuple[float, float] | None:
    """(CPU seconds, resolution) for `pid` on Windows, or None if it has exited.

    `GetProcessTimes` reports kernel and user time as two `FILETIME`s, which
    together are this function's whole answer -- wall-clock time this process
    spent using a CPU, kernel and user mode summed, exactly what `ps`'s `time=`
    column reports on the other platforms.

    The exited-versus-unreadable distinction `_process_cpu_seconds`'s
    docstring insists on is read from the error `OpenProcess` set:
    `ERROR_ACCESS_DENIED` is a live process this one may not open, which is
    the "cannot read" case `wait_for_idle` must not report as idle; anything
    else failing the open -- ordinarily `ERROR_INVALID_PARAMETER` for a pid
    that no longer names anything -- is read as "gone", the same lenient
    reading `_process_cpu_seconds`'s `FileNotFoundError` branch gives /proc.

    Through `session._last_error()` rather than `kernel32.GetLastError()`,
    because that distinction is exactly what an unreliable read would corrupt
    -- and it would corrupt it in the dishonest direction, reporting a busy
    protected process as exited. See that function.
    """
    kernel32 = _win32_lib("kernel32")
    if kernel32 is None:
        raise PyGUITestError(f"cannot read CPU time for {pid}: kernel32 did not load")
    kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.GetProcessTimes.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    )
    kernel32.GetProcessTimes.restype = ctypes.c_int
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        if _last_error() == _ERROR_ACCESS_DENIED:
            raise PyGUITestError(
                f"cannot read CPU time for {pid}: access denied opening its "
                "process handle -- it belongs to another user or a protected "
                "service"
            )
        return None
    try:
        creation, exit_time, kernel, user = (
            _FILETIME(),
            _FILETIME(),
            _FILETIME(),
            _FILETIME(),
        )
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            raise PyGUITestError(f"GetProcessTimes failed for {pid}")
        seconds = _filetime_seconds(kernel) + _filetime_seconds(user)
        return seconds, 1 / _WINDOWS_TICKS_PER_SECOND
    finally:
        kernel32.CloseHandle(handle)


def _process_cpu_seconds(pid: int) -> tuple[float, float] | None:
    """(CPU seconds, resolution) for `pid`, or None if it has exited.

    The distinction between "exited" and "could not read" is the whole
    point of this signature. It used to return None for both, and
    wait_for_idle reads None as "exited, therefore idle" -- so a process
    pinned at 100% on a machine where /proc could not be read was reported
    *idle*, which is the one way this package fails dishonestly: a test
    that should have failed passes. FileNotFoundError is the genuine "it is
    gone"; anything else is a machine that cannot answer, and raises.

    Windows has neither /proc nor (ordinarily) `ps`, and needs neither:
    `_windows_process_cpu_seconds` answers the same question through
    `GetProcessTimes`, at a resolution /proc's own centisecond clock cannot
    match.
    """
    if _platform() == "win32":
        return _windows_process_cpu_seconds(pid)
    if _have_proc():
        try:
            with open(f"/proc/{pid}/stat") as handle:
                stat = handle.read()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PyGUITestError(f"cannot read CPU time for {pid}: {exc}") from exc
        # comm (field 2) can itself contain spaces/parens, so split after its
        # closing ')' rather than on whitespace from the start of the line.
        fields = stat[stat.rindex(")") + 2 :].split()
        utime, stime = int(fields[11]), int(fields[12])  # fields 14/15, 1-indexed
        ticks = os.sysconf("SC_CLK_TCK")  # type: ignore[attr-defined]
        return (utime + stime) / ticks, 1 / ticks
    result = _ps("-p", str(pid), "-o", "time=")
    if result is None:
        raise PyGUITestError(
            f"cannot read CPU time for {pid}: no readable /proc and no usable `ps`"
        )
    if not result.stdout.strip():
        # `ps -p` prints no row for a pid that is gone, exiting 1 as it does
        # so. But it prints no row for arguments it rejects either, and
        # answering "gone" to that would tell wait_for_idle a running
        # process is idle -- the one way this package must not fail.
        # os.kill(pid, 0) settles which case it is, needing neither /proc
        # nor ps: it raises only when the pid genuinely does not exist.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass  # Alive, merely somebody else's.
        raise PyGUITestError(
            f"cannot read CPU time for {pid}: the process is running, but "
            "`ps` returned no row for it"
        )
    return _parse_cpu_time(result.stdout)


def _natural_profile(fraction: float) -> float:
    """Minimum-jerk progress: a speed ramp, as a distance fraction.

    f(u) = 10u^3 - 15u^4 + 6u^5 -- the polynomial minimizing the integral of
    squared jerk (Flash & Hogan, 1985), which is the standard description of
    one aimed movement. Its derivative is 30u^2(1-u)^2, so speed starts and
    ends at zero and peaks in the middle: the smooth ramp up and back down
    that a teleport has none of, and the thing a straight constant-velocity
    line is missing however many points it is cut into.

    Passed to _route as its `ease`, which is what turns it into velocity:
    _walk spaces time evenly across the points it is given, so even spacing
    in time over uneven spacing in distance *is* the speed profile.

    Honest caveat: this profile is symmetric, and a real aim is not -- the
    acceleration half is shorter than the deceleration half. Symmetric is
    still the defensible default, being one published model rather than an
    invented curve; the asymmetry that most shows is the overshoot-and-
    correct at the end, which the `overshoot` argument models directly.
    """
    return 10 * fraction**3 - 15 * fraction**4 + 6 * fraction**5


def _path_seed(
    origin: tuple[int, int],
    target: tuple[int, int],
    via: Sequence[tuple[int, int]],
) -> int:
    """A seed built from the move itself.

    So the same move always comes out the same -- a film take has to be
    repeatable, and a test that fails one run in twenty is exactly the
    flakiness glide()'s own docstring refuses as the price of looking
    natural -- while a different move gets a shape of its own.

    Folded from the integers directly rather than through hash(): int
    hashing is stable between processes, but the moment a string or a bytes
    object reaches a salted hash the value changes run to run, and this
    depends on being reproducible.
    """
    seed = 0
    for px, py in (origin, *via, target):
        seed = (seed * 31 + px * 1000003 + py) & 0xFFFFFFFF
    return seed


def _dedupe(points: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Drop consecutive repeats, keeping order -- and the last point.

    Rounding a bowed path to whole pixels produces runs of one coordinate,
    and a backend that pays per event should not be handed the same position
    four times. Only *consecutive* duplicates go: a path that legitimately
    returns to somewhere later keeps that point, and a repeated final point
    collapses to itself rather than disappearing.
    """
    out: list[tuple[int, int]] = []
    for point in points:
        if not out or out[-1] != point:
            out.append(point)
    return out


def _correction(past: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    """The slow half of an overshoot: from `past` back onto `end`.

    Three points rather than one jump, because a single step back would be a
    teleport at the end of a gesture that exists not to teleport, and a
    compositor derives velocity from consecutive event timestamps. The last
    of them is `end` exactly, so the caller never has to correct for it.
    """
    return [
        (
            round(past[0] + (end[0] - past[0]) * ratio),
            round(past[1] + (end[1] - past[1]) * ratio),
        )
        for ratio in (0.6, 0.9, 1.0)
    ]


_WPM_CHARS = 5.0
"""Characters to a word, which is what makes a WPM figure mean anything.

Five, spaces included, is the standard words-per-minute convention: every
typing-speed number quoted anywhere is in these units rather than in
dictionary words. It is what lets a rate become a mean inter-key interval --
60 / (wpm * 5) seconds -- without anything having to know what the text says.
"""

_TYPING_WPM = 52.0
"""Default typing speed, in words per minute.

The mean of the largest published sample of the thing: 136 million keystrokes
from 168,000 volunteers (Dhakal et al., CHI 2018), which puts the average at
52 WPM. At five characters to the word that is a 231ms mean gap between
keystrokes, against the 239ms the same study measures directly -- the
difference being entirely the five-character word, not a disagreement.

Picking the measured middle of a real population rather than a number that
felt right is the same argument _natural_profile makes for minimum-jerk.
"""

_KEY_ROWS = ("1234567890-=", "qwertyuiop[]\\", "asdfghjkl;'", "zxcvbnm,./")
"""The character rows of a US QWERTY keyboard, left to right.

Read only for the *rhythm*, never for which character to send: the characters
themselves go to the backend's keymap-aware type_text, so somebody on Dvorak
gets their text typed correctly with a rhythm computed for the wrong fingers.
That is the right way round for the error to fall -- a wrong rhythm is a
take that looks slightly off, a wrong keymap is wrong text.
"""

_COLUMN_FINGERS = (-4, -3, -2, -1, -1, 1, 1, 2, 3, 4)
"""Which finger touch typing assigns to each column: 1 index to 4 little.

Negative is the left hand, so two characters share a hand when the product of
their codes is positive and a finger when the codes are equal -- which is the
whole of what the digraph classes below need to tell apart. Everything past
the tenth column is the right little finger's reach, so the index is clamped
rather than the tuple extended.
"""

_SHIFTED_CHARS = '~!@#$%^&*()_+{}|:"<>?'
_UNSHIFTED_CHARS = "`1234567890-=[]\\;',./"
"""The shifted punctuation and the base keys it shares, aligned by position.

Two strings rather than a dict because the alignment *is* the data, and a
reader can check it by eye. They give the finger map its shifted entries and
tell _digraph_weight which characters cost a modifier to reach.
"""

_DIGRAPH = {
    "repeat": 0.8,
    "finger": 1.6,
    "hand": 1.15,
    "alternate": 0.95,
    "unknown": 1.0,
}
"""How long each class of two-key sequence takes, relative to an average one.

The classes are the published ones -- transcription typing is faster when the
hands alternate than when one hand does both keys, slower again when one
*finger* does both, and fastest of all on a doubled letter, where the finger
is already on the key (Salthouse, 1986, reviewing the digraph literature).
The ratios are plausible rather than measured, and deliberately so: the
caller normalizes the whole set to the duration it asked for, so only their
order and rough spacing survive into the rhythm. Getting the order right is
what makes a word feel typed; getting 1.6 exactly right would change nothing
a viewer could see.
"""

_CONTEXT = {
    "sentence": 2.4,
    "clause": 1.5,
    "word": 1.35,
    "space": 1.1,
    "line": 2.0,
    "shift": 1.25,
}
"""The pauses that come from the text rather than from the fingers.

Also published behavior, and the half of the rhythm a viewer actually reads:
typing is bursty, the bursts end at word and clause boundaries, and a
sentence boundary is the longest pause in ordinary prose. `shift` is the
coordination cost of a modifier, which is why a capital letter lands slightly
late. Same honesty as _DIGRAPH about the exact numbers.
"""

_SENTENCE_END = ".!?"
_CLAUSE_END = ",;:"

_WEIGHT_FLOOR = 0.05
"""The smallest a rhythm-scaled weight may become, relative to the mean.

`rhythm` above 1 exaggerates every structural term, which pushes the terms
below 1 -- the doubled letter, the alternating hands -- towards zero and past
it. A floor keeps a hard-driven rhythm from inverting into negative gaps,
without touching anything at the default.
"""

_JITTER_CLIP = 1.1
"""How far into the lognormal tail a single keystroke may go, in exponents.

About a factor of three either way. Lognormal is unbounded, and one five-
sigma draw in a thousand keystrokes stalls a line mid-word for a second and a
half -- a bound on the tail, not a reshaping of the distribution.
"""

_SLIP_NOTICE = 2.6
_SLIP_RETYPE = 1.3
"""The two halves of a correction, as multiples of the mean gap.

Noticing is the slow part and retyping is nearly ordinary speed, which is
what makes a correction read as one: the giveaway is the hesitation before
the Backspace, not the Backspace. These are *extra* time, over and above the
duration the text was given, for the same reason move_mouse_naturally's
overshoot adds three points over its own budget -- a correction that had to
be paid for out of the budget would speed up the surrounding text to afford
it, and nothing about a slip makes the rest of the line faster.
"""


def _finger_map() -> dict[str, int]:
    """Build the character -> finger code table, once, at import.

    Letters are entered in both cases: a capital is the same finger as its
    lowercase, which is why `shift` is a separate cost rather than a
    different hand. Space is the thumb and gets code 0, which every digraph
    class treats as neutral -- a thumb shares neither a hand nor a finger
    with anything, and a space between two words should not read as an
    awkward same-hand reach.
    """
    # Space is the thumb, Tab and Return the little fingers, and the grave
    # key is the left little finger's reach the way everything past the tenth
    # column is the right's -- it sits outside _KEY_ROWS because putting it
    # there would shift every other key on the number row by a column.
    fingers = {" ": 0, "\t": -4, "\n": 4, "`": -4}
    for row in _KEY_ROWS:
        for column, char in enumerate(row):
            code = _COLUMN_FINGERS[min(column, len(_COLUMN_FINGERS) - 1)]
            fingers[char] = code
            if char.isalpha():
                fingers[char.upper()] = code
    for shifted, base in zip(_SHIFTED_CHARS, _UNSHIFTED_CHARS, strict=True):
        fingers[shifted] = fingers[base]
    return fingers


_FINGERS = _finger_map()
"""char -> finger code, left hand negative, thumb 0. See _finger_map."""


def _neighbor_map() -> dict[str, str]:
    """Build the character -> keys-either-side table, once, at import.

    The row neighbors, which is where a slip of one key goes. Row-adjacent
    only: the keys above and below are a reach the hand does not make by
    accident nearly as often, and including them would make a modelled typo
    less recognizable as one rather than more.
    """
    neighbors: dict[str, str] = {}
    for row in _KEY_ROWS:
        for column, char in enumerate(row):
            sides = row[max(0, column - 1) : column] + row[column + 1 : column + 2]
            neighbors[char] = sides
            if char.isalpha():
                neighbors[char.upper()] = sides.upper()
    return neighbors


_NEIGHBORS = _neighbor_map()
"""char -> the characters either side of it in its row. See _neighbor_map."""


def _text_seed(text: str) -> int:
    """Build a seed from the text itself.

    The typing counterpart of _path_seed, for the same reason: typing the
    same string twice has to come out identically -- a second take has to
    match the first, and a test on the rhythm cannot be allowed to flake --
    while a different string gets a rhythm of its own.

    Folded from the code points directly rather than through hash(), which
    is salted per process for strings and would make every run differ.
    """
    seed = 0
    for char in text:
        seed = (seed * 31 + ord(char)) & 0xFFFFFFFF
    return seed


def _digraph_weight(before: str, after: str) -> float:
    """How long the gap between two characters should be, relatively.

    One number, the product of what the fingers have to do (_DIGRAPH) and
    what the text is doing at that point (_CONTEXT). Relative to an average
    gap throughout: the caller scales the whole set to the duration it wants,
    so nothing here needs to know a rate.

    A newline short-circuits the finger classes. Pressing Return is a
    decision -- the end of a line is the end of a thought -- and which finger
    reached the key has nothing to do with how long the pause before it was.
    """
    if "\n" in (before, after):
        return _CONTEXT["line"]
    first = _FINGERS.get(before)
    second = _FINGERS.get(after)
    if not first or not second:
        # Unknown to the table, or the thumb, which shares nothing with
        # anything: no finger claim to make, so the gap is an average one.
        weight = _DIGRAPH["unknown"]
    elif before == after:
        weight = _DIGRAPH["repeat"]
    elif first == second:
        weight = _DIGRAPH["finger"]
    elif first * second > 0:
        weight = _DIGRAPH["hand"]
    else:
        weight = _DIGRAPH["alternate"]
    if before in _SENTENCE_END:
        weight *= _CONTEXT["sentence"]
    elif before in _CLAUSE_END:
        weight *= _CONTEXT["clause"]
    elif before == " ":
        weight *= _CONTEXT["word"]
    if after == " ":
        weight *= _CONTEXT["space"]
    if after.isupper() or after in _SHIFTED_CHARS:
        weight *= _CONTEXT["shift"]
    return weight


def _rate_swell(rng: random.Random, amount: float, count: int) -> list[float]:
    """A slow rise and fall in typing speed: one factor per gap.

    Nobody holds one rate for a paragraph. Speed arrives in swells -- a run
    of familiar words goes quickly, the next phrase slows down -- over
    seconds rather than keystrokes, which is a different thing from the
    keystroke-to-keystroke scatter `jitter` adds and is visible in a
    different way: jitter makes a rhythm ragged, this makes it breathe.

    Two sines with seeded phases and periods, the second faster and weaker,
    so the pattern does not read as one obvious wave; the same device as
    _natural_leg's drift, which is a seeded sine across a path for the same
    reason. Exponentiated, so one `amount` speeds up and slows down by the
    same ratio instead of taking a gap negative at the bottom of a deep
    swell.

    The caller normalizes these away in aggregate, which is the point: the
    *mean* rate stays the one that was asked for while the instantaneous rate
    moves around it.
    """
    if not amount:
        return [1.0] * count
    periods = (rng.uniform(0.6, 1.4), rng.uniform(2.1, 3.7))
    phases = (rng.uniform(0.0, 2 * math.pi), rng.uniform(0.0, 2 * math.pi))
    factors = []
    for index in range(count):
        progress = index / max(1, count - 1)
        swell = 0.65 * math.sin(
            phases[0] + 2 * math.pi * periods[0] * progress
        ) + 0.35 * math.sin(phases[1] + 2 * math.pi * periods[1] * progress)
        factors.append(math.exp(amount * swell))
    return factors


def _keystroke_jitter(rng: random.Random, spread: float) -> float:
    """One lognormal multiplier on an inter-key gap.

    Inter-key intervals are right-skewed: a gap twice the usual length is far
    commoner than one half of it, because hesitating is easy and beating your
    own best digraph is not. Lognormal is the usual description of that, and
    `spread` is the standard deviation of the normal underneath, so 0 is a
    perfectly even rhythm.

    Built out of rng.random() rather than rng.gauss() deliberately. A seeded
    Random promises the same random() stream on every Python this package
    supports; gauss() carries a cached spare value between calls, so its
    stream depends on how many times it has been called before. This has to
    replay identically, so Box-Muller is spelled out here instead.
    """
    radius = math.sqrt(-2.0 * math.log(1.0 - rng.random()))
    normal = radius * math.cos(2 * math.pi * rng.random())
    return math.exp(max(-_JITTER_CLIP, min(_JITTER_CLIP, spread * normal)))


def _slip(char: str, rng: random.Random) -> str | None:
    """Pick a plausible wrong key for `char`: the one next to it in its row.

    Which is the slip a single Backspace undoes, and the reason this models
    that one. The other common typing error is a transposition -- "teh" for
    "the" -- and it is left out on purpose: correcting one costs two
    backspaces and retypes both characters, so including it would change the
    shape of the correction rather than only its content.

    Returns None for a character not on the modelled rows -- a non-ASCII
    letter, a newline -- so the caller types it correctly rather than
    substituting something arbitrary for it.
    """
    options = _NEIGHBORS.get(char)
    if not options:
        return None
    # int(random() * n) rather than randrange(n): random() is the one stream
    # with a reproducibility promise across versions. See _keystroke_jitter.
    return options[int(rng.random() * len(options))]


class _Keystroke(NamedTuple):
    """One character to type, or one Backspace, and the gap before it."""

    gap: float
    """Seconds to wait before sending this one, measured from the last."""

    char: str
    """The character to type. Empty when `correction` is set."""

    correction: bool = False
    """Send Backspace rather than `char` -- the undo half of a typo."""


def _typing_plan(
    text: str,
    *,
    budget: float,
    mean_gap: float,
    rhythm: float,
    drift: float,
    jitter: float,
    typos: float,
    rng: random.Random,
) -> list[_Keystroke]:
    """Turn `text` into keystrokes with a gap in front of each.

    The three timing terms multiply, which is why they can be argued about
    one at a time: _digraph_weight is what the text and the fingers make
    unavoidable, _rate_swell is the slow wax and wane over the passage, and
    _keystroke_jitter is the scatter on each individual gap. The product is
    then scaled so the gaps sum to `budget` exactly -- so none of the three
    can drift the overall speed away from the rate that was asked for, and
    all three remain visible inside it.

    `typos` is the one term that adds keystrokes rather than reshaping the
    ones already here: a mistyped character becomes the wrong character, a
    Backspace and the right character, and the two extra gaps are multiples
    of `mean_gap` rather than shares of `budget` (see _SLIP_NOTICE).
    """
    shaped = [
        max(_WEIGHT_FLOOR, 1.0 + rhythm * (_digraph_weight(text[i - 1], text[i]) - 1.0))
        for i in range(1, len(text))
    ]
    swell = _rate_swell(rng, drift, len(shaped))
    weights = [
        weight * swell[index] * _keystroke_jitter(rng, jitter)
        for index, weight in enumerate(shaped)
    ]
    total = sum(weights)
    scale = budget / total if total else 0.0

    plan: list[_Keystroke] = []
    for index, char in enumerate(text):
        gap = weights[index - 1] * scale if index else 0.0
        slip = _slip(char, rng) if typos and rng.random() < typos else None
        if slip is None:
            plan.append(_Keystroke(gap, char))
            continue
        plan.append(_Keystroke(gap, slip))
        plan.append(_Keystroke(mean_gap * _SLIP_NOTICE, "", correction=True))
        plan.append(_Keystroke(mean_gap * _SLIP_RETYPE, char))
    return plan


def _hesitation(plan: Sequence[_Keystroke]) -> int:
    """Which keystroke one deliberate hesitation goes in front of.

    A hand that stops to think stops between words, not between the third
    and fourth letter of one, so the pause lands on the first keystroke of a
    word rather than at the arithmetic midpoint. Past halfway rather than
    nearest to it, so a long opening word cannot put the hesitation in the
    first beat of the line. The midpoint is the fallback for a string with no
    word boundary in its second half -- one long token, where there is
    nowhere better for it to go.

    Returns -1 where there is no part-way through to hesitate in: a single
    keystroke, or none.
    """
    if len(plan) < 2:
        return -1
    middle = len(plan) // 2
    for index in range(max(1, middle), len(plan)):
        if plan[index - 1].char == " " and plan[index].char != " ":
            return index
    return middle


_HIT_ANCESTOR_LIMIT = 24
"""How far above the element under a point `pointer_reaches` looks.

Bounded for the reason every walk here is: a toolkit can report a tree with a
cycle in it. The same number the backends stop descending at.
"""

_BACKEND_ONLY_NAMES = {
    "find_element": (
        "Session.element(), which takes the same arguments and binds what it "
        "returns to this session"
    ),
    "find_elements": (
        "Session.elements(), which takes the same arguments and binds what it "
        "returns to this session"
    ),
    "capture": (
        "Session.screenshot(window=..., path=..., region=...) -- name the\n"
        "arguments, because the parameter order is not the same: this took\n"
        "the window first and screenshot() takes the path first"
    ),
}
"""Backend methods `Session` deliberately does not re-export, and what to use.

Each has a Session-level equivalent taking the same arguments, and the
difference is not cosmetic: `Session.elements` binds every element it returns
to the session (`_bind`), while `AtspiBackend.find_elements` hands back
wrappers with no session at all. An unbound element cannot `double_click()`,
loses `click()`'s session-pointer rung and ignores `click_via` -- so reaching
the backend's spelling through `Session.__getattr__`, which forwarded all
three, silently produced elements that were quietly less capable than the
ones every documented route hands out.
"""


class Session:
    """A connected automation session.

    Wraps a backend and the environment it was chosen for. The tier-1
    operations -- process launch and timing -- are implemented here, because
    they never involved a display server and so never vary by backend.
    """

    def __init__(
        self,
        backend: GUIBackend,
        environment: Environment,
        event_delay: float = 0.0,
        key_delay: float = 0.0,
        click_via: str = "auto",
    ) -> None:
        """Wrap `backend` with the `environment` it was selected for.

        `event_delay` is the pause in seconds after each discrete input event,
        and `key_delay` the pause between characters when typing. Both replace
        X11::GUITest's global delay settings, which were module state there.
        See `connect()` for why `event_delay`'s 0.0 default is worth
        overriding for a script that drives real input.

        `click_via` is the route `element.click()` takes when a call passes no
        `via` of its own: `"action"` (the accessible action only), `"pointer"`
        (the user pathway only) or `"auto"` (today's ladder, action first with
        the pointer as the fallback). Settable mid-run, so one assignment can
        switch a whole suite's policy -- and checked on every assignment, not
        only here, for that reason: a misspelling used to be found by
        `resolve_click_route`, which runs on the first *element* click that
        takes the session default, so `connect(click_via="pointr")` reported
        a typo in the setup from somewhere in the middle of a test.
        """
        self.backend = backend
        self.environment = environment
        self.event_delay = event_delay
        self.key_delay = key_delay
        self.click_via = click_via
        # Where this session last commanded the pointer. Wayland has no
        # readback -- POINTER_QUERY is tier NO_PATH wherever there is no X
        # connection to read it from (X11 and XWayland both have one) -- so
        # glide() and drag() need an origin to interpolate from and this is
        # the only one available. It tracks what was *sent*, so a hand on the
        # physical mouse invalidates it; pass start= when that is a risk.
        self._pointer: tuple[int, int] | None = None
        # See _KWIN_MODIFIER_GAP. Zero on every other desktop, which
        # delivers keys and modifiers by the one route, in order.
        self._modifier_gap = (
            _KWIN_MODIFIER_GAP
            if environment.compositor is Compositor.KWIN and environment.wayland_display
            else 0.0
        )
        self._key_sent_at: float | None = None

    @property
    def click_via(self) -> str:
        """The default route `element.click()` takes.

        Used when a call passes no `via` of its own: `"action"` (the
        accessible action only), `"pointer"` (the user pathway only) or
        `"auto"` (action first, with the pointer as the fallback).

        Settable mid-run, so one assignment switches a whole suite's
        policy, and checked on every assignment rather than only in the
        constructor: assigning anything else raises ValueError at the line
        that did it, instead of surfacing from the first element click that
        happened to take the session default.
        """
        return self._click_via

    @click_via.setter
    def click_via(self, route: str) -> None:
        """Set the default click route, refusing a value no element can use.

        A property rather than a plain attribute because this is documented
        as settable mid-run, so the constructor is not the only place a bad
        value can get in -- and `resolve_click_route` only sees it on the
        first element click that takes the session default, which is a long
        way from the line that misspelled it.
        """
        if route not in CLICK_ROUTES:
            raise ValueError(
                f"unknown click route {route!r}; expected one of "
                f"{', '.join(CLICK_ROUTES)}"
            )
        self._click_via = route

    # -- negotiation -------------------------------------------------------

    @property
    def capabilities(self) -> CapabilitySet:
        """Everything this session can do.

        The backend's capabilities plus the tier-1 ones Session implements
        directly -- process launch and timing work regardless of which backend
        was selected, or whether one was found at all.
        """
        return CapabilitySet(set(self.backend.capabilities) | SESSION_CAPABILITIES)

    def supports(self, capability: Capability) -> bool:
        """Whether this session provides `capability`.

        For branching on what a desktop can do -- taking a screenshot where
        capture exists, skipping that assertion where it does not. Where the
        test simply cannot run without it, prefer require(), which raises at
        the top of the test naming the missing capability instead of letting
        it surface mid-run.

        A True answer means the capability is wired up, not that every call
        through it will succeed: permission can still be refused, and a
        consent prompt can still be dismissed. See `capabilities` for the
        whole set and report() for a readable table.
        """
        return capability in self.capabilities

    @property
    def keymap_safe(self) -> bool:
        """Whether typed text is guaranteed to arrive as the characters asked for.

        `supports(Capability.TEXT_ENTRY)` answers whether this session can type
        at all; this answers whether what arrives is what you wrote. False on
        the raw-scancode routes -- `uinput` and `ydotool` -- which inject
        *below* the compositor, and that costs twice over:

        - **The session's layout is applied.** A scancode names a US key
          *position*, so the character it produces is whatever the active
          layout puts there: on AZERTY or Dvorak `type_text("Hello")` arrives
          as something else, with no error.
        - **Characters outside ASCII have no position at all.** In-process
          `uinput` raises for them rather than typing the wrong thing; the
          `ydotool` route hands the whole string to the tool, which inspects
          nothing and reports success, so they are dropped or mistyped
          silently. Do not write a suite that relies on an exception here.

        Neither is a defect to route around; both are facts to branch on, the
        same way `supports()` is read:

            if not gui.keymap_safe:
                self.skipTest("typed text is layout-dependent on this session")
            gui.type_text(name)

        `type_text(..., allow_keymap_unsafe=False)` is the other way to spend
        this: it refuses on those routes rather than typing something it cannot
        vouch for, which is what any suite asserting on typed content wants.

        A True answer carries the same caveat `supports()` does: the route can
        type the text, not that the application accepted it. `pyguitest doctor`
        names the selected input route, and `connect(backend="eiinput")` is the
        usual way to get a keymap-aware one where libei is available. See
        [docs/input.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/input.md#keymap-safety).
        """
        return bool(self.backend.keymap_safe)

    def require(self, *capabilities: Capability) -> None:
        """Raise unless every capability is available.

        For declaring a test suite's needs up front rather than failing part
        way through a run. Raises CapabilityUnsupported, naming the first
        missing capability and what this session composed, so a suite can
        skip rather than fail -- see the class for the attributes a skip
        decision reads.
        """
        for capability in capabilities:
            if capability not in self.capabilities:
                self.backend.require(capability)

    def require_version(self, minimum: str) -> None:
        """Raise VersionTooOld unless this pyguitest is at least `minimum`.

        The counterpart of require() for the package itself rather than the
        desktop: a script written against this release declares that fact up
        front and fails here, naming both versions, rather than mid-run with
        an AttributeError on an API an older release does not have.

        Delegates to the module-level pyguitest.require_version(), which
        also works before connect(); this method exists so a script holding
        only `gui` declares its floor the same way it declares the
        capabilities it needs.
        """
        require_version(minimum)

    def report(self) -> str:
        """A support table for this session, for logs and bug reports.

        Appends the backend's own provider breakdown when it offers one --
        CompositeBackend.report() shows which member serves which
        capability, which was otherwise unreachable from here even though
        Session.report() is the CLI's whole `pyguitest` output.
        """
        text = (
            f"{self.environment.summary()}\n"
            f"backend      {self.backend.name}\n\n"
            f"{self.capabilities.report()}"
        )
        backend_report = getattr(self.backend, "report", None)
        if callable(backend_report):
            text += f"\n\n{backend_report()}"
        return text

    # -- tier 1: no display server involved --------------------------------

    def start_app(self, command: str | Sequence[str], **kwargs: Any) -> Application:
        r"""Launch a program without waiting. Replaces StartApp.

        Returns an `Application`: a `subprocess.Popen` plus the lifecycle
        the bare one leaves to the caller. Use it as a context manager when
        the program should not outlive the block, which is almost always --
        it terminates, and kills if that does not take:

            with gui.start_app([EDITOR, path]) as app:
                window = gui.wait_for_window("Editor", timeout=10)
                ...

        Everything a `Popen` answered still works (`pid`, `wait`,
        `terminate`, `poll`, `returncode`, ...), so code written before this
        returned an `Application` needs no change; `app.process` is the
        `Popen` itself.

        A string `command` runs through the shell, matching StartApp; a
        list does not. Prefer the list form for anything built from a
        variable -- `start_app(["editor", path])` treats `path` as one
        argument no matter what is in it, where the string form would let
        a space or a `;` in it become shell syntax.

        `**kwargs` go to `subprocess.Popen`. Note `env=` *replaces* the
        environment rather than adding to it, which on a GUI session drops
        DISPLAY/WAYLAND_DISPLAY and the app never appears -- pass a merged
        copy to override one variable:

            gui.start_app(["app"], env={**os.environ, "LANG": "de_DE.UTF-8"})

        **A macOS application is launched as one.** A list command naming a
        `.app` bundle -- the bundle itself, its own main executable, or a
        bare installed-application name that is not on PATH -- goes through
        LaunchServices rather than `Popen`, because both Popen spellings
        fail in ways measured live (`pyguitest.macapp`'s docstring has the
        detail: the binary is SIGKILLed at launch; `open -a` leaves the
        Application tracking a launcher that exits immediately). The
        returned `Application` tracks the application's *real* process, so
        `pid`/`is_running()`/`stop()` mean what they say -- with two
        caveats `macapp.BundleProcess` documents: `returncode` is 0 for any
        observed exit, and there are no pipes, so of `Popen`'s kwargs only
        `env=` applies (anything else raises rather than being dropped
        silently). Each `restart()` is a new application instance, as is
        the launch itself -- a bundle already running elsewhere is left
        alone, not reactivated. Find its window by `pid` rather than title:
        a document-based app titles windows after the document
        ("Untitled"), not the application:

            with gui.start_app(["TextEdit"]) as app:
                window = gui.wait_for_window(pid=app.pid, timeout=15)

        **A Windows packaged application is launched as one.** A list
        command naming an AUMID -- bare
        (`["Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]`, the
        identifier PowerShell's `Get-StartApps` lists) or in the Explorer
        spelling (`["shell:AppsFolder\\<AUMID>"]`) -- goes through
        `ActivateApplication`, which reports the application's real
        process id; the returned `Application` tracks that process, with
        a *real* exit code (Windows hands out waitable handles for
        non-children, so there is no observed-exit sentinel here). No
        Popen kwargs apply, `env=` included -- activation offers no
        environment control -- so any kwarg raises rather than being
        dropped. What stays unfixed, deliberately: `start_app(["calc.exe"])`
        still tracks the System32 stub, which hands off to the packaged
        Calculator and exits (measured: `is_running()` False with the
        window up, `terminate()` touching nothing) -- a stub cannot be
        told from a real program until it has already exited, so launch
        packaged applications by AUMID instead. `pyguitest.winapp`
        carries the mechanism and two platform behaviors to know. A
        single-instance packaged app that is *already running* is
        reactivated rather than launched, and this API, unlike macOS's,
        cannot force a fresh instance -- so that case raises rather than
        handing back a process this session did not start and would
        terminate on the way out of the `with` block. And a packaged app's
        window may not belong to the app's own process: a UWP-hosted one
        is drawn in `ApplicationFrameHost.exe` -- measured on Windows 10,
        where the Calculator's window reported the frame host's pid -- so
        `pid=app.pid` finds nothing for those and `title` is the filter to
        use. It is only the hosted ones: a packaged full-trust (desktop
        bridge) app creates its own windows, where `pid=app.pid` works and
        is the better filter, since a title can collide with another
        window carrying the same one. Try `pid=` first and fall back to
        `title` -- or check with `pyguitest inspect`. The lifecycle calls
        here act on the real application either way.
        """
        # A kwarg passed as None is a no-op the classic path would ignore
        # (Popen treats env=None/stdout=None as "inherit"/"no pipe"), so the
        # application-launch refusals below judge the *meaningful* kwargs
        # only -- otherwise a caller generically forwarding env=None would
        # be refused on the packaged path but accepted on the bundle one.
        set_kwargs = {k for k, v in kwargs.items() if v is not None}
        packaged = winapp.app_id_target(command)
        if packaged is not None:
            app_id, app_args = packaged
            if set_kwargs:
                raise ValueError(
                    "a Windows packaged-app launch supports none of "
                    f"Popen's options; got {sorted(set_kwargs)!r}. Activation "
                    "offers no pipes and no environment control -- see "
                    "pyguitest.winapp."
                )

            def launch_packaged() -> subprocess.Popen[Any]:
                """Activate it again; restart() stops the old one first."""
                return cast(
                    "subprocess.Popen[Any]",
                    winapp.launch_app_id(app_id, app_args),
                )

            return Application(launch_packaged(), command, launch_packaged)

        # env= is handed to the detection, not just to the launch: it
        # carries the PATH a plain Popen would search, and PATH is what
        # decides whether a bare name is the caller's own executable or an
        # installed application.
        bundle = macapp.bundle_target(command, env=kwargs.get("env"))
        if bundle is not None:
            bundle_path, bundle_args = bundle
            unsupported = set_kwargs - {"env"}
            if unsupported:
                raise ValueError(
                    "a macOS application launch supports only env= of "
                    f"Popen's options; got {sorted(unsupported)!r}. There "
                    "is no pipe to a process launchd starts -- see "
                    "pyguitest.macapp."
                )

            def launch_app() -> subprocess.Popen[Any]:
                """Launch a fresh instance; restart() repeats it exactly."""
                return cast(
                    "subprocess.Popen[Any]",
                    macapp.launch_bundle(
                        bundle_path, bundle_args, env=kwargs.get("env")
                    ),
                )

            return Application(launch_app(), command, launch_app)

        def launch() -> subprocess.Popen[Any]:
            """Start the command, built fresh so restart() repeats it exactly."""
            # Built fresh on every call rather than closing over a mutated
            # dict, so restart() runs the same command the same way instead
            # of inheriting whatever the first launch left behind.
            options = dict(kwargs)
            options.setdefault("shell", isinstance(command, str))
            return subprocess.Popen(command, **options)

        return Application(launch(), command, launch)

    def run_app(
        self, command: str | Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[Any]:
        """Run a program to completion. Replaces RunApp.

        **Blocking, and so almost never what a GUI test wants**: this waits
        for the program to exit, so pointing it at the application under test
        hangs until something closes that application. `start_app` is the
        non-blocking launch, and it hands back an `Application` with the
        lifecycle calls on it. This one is for the command that finishes --
        a fixture script, a `git` call, a file conversion.

        Same shell and `env=` behavior as :meth:`start_app`: a string runs
        through the shell, and `env=` replaces rather than extends the
        environment. `**kwargs` go to `subprocess.run`.
        """
        kwargs.setdefault("shell", isinstance(command, str))
        return subprocess.run(command, **kwargs)

    def wait(self, seconds: float) -> None:
        """Sleep for `seconds`. Replaces WaitSeconds.

        An unconditional sleep, and almost always the wrong tool: it is
        simultaneously too short on a loaded machine and wasted time on a
        fast one, which is how a suite ends up both flaky and slow. Wait for
        the thing you actually mean instead -- wait_for_window,
        wait_window_close, wait_window_focus, wait_for_process, wait_until,
        or sync() where the backend can prove the compositor has consumed
        the input.

        Kept because a few situations have nothing to poll: an animation
        with no observable end state, or a deliberate pause between
        keystrokes (for which `key_delay` and `event_delay` are the
        session-wide form).
        """
        time.sleep(seconds)

    # -- input, with the session's delays applied --------------------------

    def _after_event(self) -> None:
        """Pause for `event_delay` after an input event."""
        if self.event_delay:
            time.sleep(self.event_delay)

    def _send_key(self, send: Callable[[str], None], key: str) -> None:
        """Press or release `key` through `send`, in order with what came before.

        See `_KWIN_MODIFIER_GAP`: a modifier waits out whatever is left of
        the gap since the last ordinary key, and nothing else waits at all.
        """
        if not self._modifier_gap:
            send(key)
            return
        if _MODIFIER_KEY.fullmatch(key):
            if self._key_sent_at is not None:
                due = self._key_sent_at + self._modifier_gap
                remaining = due - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
            send(key)
            return
        try:
            send(key)
        finally:
            self._key_sent_at = time.monotonic()

    def _type(self, text: str, delay: float, **kwargs: Any) -> None:
        """Type `text` through the backend, as `_send_key` sends a key."""
        try:
            self.backend.type_text(text, delay=delay, **kwargs)
        finally:
            self._key_sent_at = time.monotonic()

    def move_mouse(self, x: int, y: int, screen: int = 0) -> None:
        """Move the pointer to an absolute position.

        One event: the pointer is where it was, then it is here, with
        nothing in between. See glide() for the animated form.
        """
        self.backend.move_mouse(x, y, screen)
        self._pointer = (x, y)
        self._after_event()

    def press_button(self, button: int) -> None:
        """Press a mouse button. 1 is left, 2 middle, 3 right.

        Presses wherever the pointer already is -- this moves nothing --
        and holds the button down until release_button(). For a plain click
        use click(); for a press-move-release use drag(), which handles the
        intermediate motion a toolkit needs to see a drag as a drag.
        """
        self.backend.press_button(button)
        self._after_event()

    def release_button(self, button: int) -> None:
        """Release a mouse button.

        A press with no matching release outlives the session: nothing here
        tracks held buttons to let go of them on close, and the compositor
        goes on believing the button is down -- which looks to the user like
        a stuck drag they cannot click out of. Pair every press_button with
        this, under try/finally if anything between them can raise, or use
        click()/drag(), which pair them for you.
        """
        self.backend.release_button(button)
        self._after_event()

    def click(self, button: int = 1) -> None:
        """Press and release a mouse button. Replaces ClickMouseButton.

        Clicks wherever the pointer already is -- this moves nothing. Pair
        it with move_mouse(), or use click_element(), which takes its
        destination from the element's own extents:

            gui.move_mouse(x, y)
            gui.click()

            gui.click_element(gui.button("Save"))  # move and click

        `button` is 1 left, 2 middle, 3 right. Do not reach for 4/5 to
        scroll: X11's button-as-wheel encoding is not how the other
        backends express a wheel at all -- scroll() is, in detents, on every
        backend (see its docstring for the sign convention).

        `event_delay` is applied after the press *and* after the release, so
        a session configured with one holds the button down for that long
        rather than emitting a zero-length click some toolkits drop.
        """
        self.press_button(button)
        self.release_button(button)

    def double_click(self, button: int = 1) -> None:
        """Press and release a mouse button twice, as one double-click.

        Whether a pair of clicks *is* a double-click is the toolkit's
        judgement, not this package's: GTK and Qt each measure the gap
        between the two presses against a threshold that defaults to 400ms
        and is settable per desktop.

        So the four events go out back-to-back, deliberately skipping the
        `event_delay` pause that calling click() twice would take between
        them. At an `event_delay` of 0.2s that pause alone puts 400ms
        between the presses and delivers two single clicks -- a test that
        then passes against a widget that never saw a double-click, which
        is the failure this package works hardest to avoid. A double-click
        is one user action, so it takes one `event_delay` at the end, the
        same as every other action here.
        """
        self.backend.press_button(button)
        self.backend.release_button(button)
        self.backend.press_button(button)
        self.backend.release_button(button)
        self._after_event()

    def _element_center(self, element: Element, verb: str) -> tuple[int, int]:
        """The screen center of an element's rectangle, read fresh each call.

        The shared core of the element-targeted pointer gestures: the
        element stays the locator -- its rectangle is read now rather than
        baked in ahead of time -- and only the gesture itself falls back to
        the pointer. Raises PyGUITestError where extents() has no rectangle
        (the element is not showing, or the backend reports none), naming
        `verb` so the message says which gesture could not place its pointer.
        Needs Capability.ELEMENT_GEOMETRY.
        """
        extents = self.extents(element)
        if extents is None:
            raise PyGUITestError(f"{element.name!r} has no extents to {verb}")
        x, y, width, height = extents
        aim = (x + width // 2, y + height // 2)
        self._refuse_an_unreachable_aim(element, aim, extents, verb)
        return aim

    def _refuse_an_unreachable_aim(
        self,
        element: Element,
        aim: tuple[int, int],
        extents: tuple[int, int, int, int],
        verb: str,
    ) -> None:
        """Refuse an aim point no arrangement of this desktop's outputs contains.

        Checked here rather than in `backends.base.click_by_pointer` because
        this is where the point the pointer is actually sent to is computed.
        That function reads extents of its own to decide whether to proceed,
        and every element-targeted gesture then calls *this* method, which
        reads them again -- so validating the earlier rectangle left the
        pointer free to use a different, later one. Validating here covers
        click, double-click and drag from one place and cannot disagree with
        the coordinate it guards.

        **Why it exists.** `move_mouse` posts whatever it is given with no
        bounds check, so a rectangle larger than the display aimed outside it
        and the click landed wherever the window server clamped it -- on
        whatever happened to be there. AX reports a text area's *document*
        extent rather than its viewport: measured on macOS 26.7, a 4000-line
        document in a 673x439 TextEdit window published
        `(242, 139, 656, 52013)` on a 1920x1080 screen, aiming at
        `(570, 26145)`, about 26,000 pixels below the display.

        **What bounds a multi-output desktop.** `desktop_region()` -- the
        bounding box of every output's own logical rectangle, origin
        included, which every backend that reports screens now answers (see
        `GUIBackend.desktop_region`). A point outside that box is outside
        every arrangement of the outputs, gaps included, so refusing it is
        safe; a point inside the box but in a gap between outputs still
        passes, which is the "cannot tell must not become refuse" rule this
        whole method is written around, kept deliberately loose. The box
        also handles the layouts that sank the earlier attempts: sway,
        Hyprland and RandR all let an output be placed at an explicit
        coordinate -- two 1920-wide outputs at x=0 and x=3000 make x=4000
        visible, and an output left of the primary puts real clicks at
        negative coordinates -- and the bounding box contains both where a
        sum of sizes or a from-origin comparison rejected them. On a Retina
        Mac it also *tightens* the bound: `desktop_region` answers in
        points, the space the pointer works in, where `screens()` reports
        physical pixels -- about twice the reachable area.

        **macOS with more than one display steps aside.** Its
        `desktop_region` is the main display alone -- the `screencapture`
        contract that method must keep -- so with a second display attached
        the box under-covers, and a real aim at anything on the other
        display would be refused. `desktop_region_spans_desktop` is the
        backend's own word on whether its region is the whole desktop, and
        a region that is not one is no bound at all: the guard returns
        rather than falling through, because the single-`screens()`
        fallback below would rebuild the same under-covering bound from
        the same single reported display. The single-display Mac keeps the
        tightened points-space bound above.

        **The `screens()` fallback, single output only.** `x11` answers no
        `desktop_region` by design (the identity default is its documented
        right answer), so without this fallback every X11 session would go
        unguarded. `Screen` carries size but deliberately not position, so
        several of them cannot be arranged into a bound -- with one output
        the question has an answer (the output *is* the coordinate space,
        from (0, 0)), and the check steps aside for more. A multi-output
        X11 desktop therefore stays unguarded here; it had been since
        0.36.0 moved `x11.screens()` to per-RandR-monitor Screens, and
        before that a guard bounded by the combined root. The case this
        method exists for, the macOS document extent above, never reaches
        the fallback at all.

        The `supports()` guard is not decoration: SCREEN_INFO is optional
        here, and `scripts/gen-api-docs.py` reads exactly that spelling to
        tell an optional capability from a required one. Without it every
        element gesture was published in docs/api.md as *needing*
        SCREEN_INFO, which would have had a reader skip clicks that work --
        on KDE without `kscreen-doctor`, or any session with no output
        reporting at all.
        """
        if not self.supports(Capability.SCREEN_INFO):
            return
        bounds = None
        try:
            region = self._desktop_region()
            if region is not None:
                if not self.backend.desktop_region_spans_desktop:
                    # The one region that under-covers: macOS answers its
                    # main display (the capture contract), so with a second
                    # display attached a real aim at anything on the other
                    # one sits outside it. Unguarded there, like
                    # multi-output X11 -- "cannot tell" must not become
                    # "refuse" -- and a full return rather than a fall
                    # through, because the `screens()` fallback below would
                    # rebuild the same under-covering bound from the same
                    # single reported display.
                    return
                x, y, width, height = region
                if width and height:
                    bounds = (x, y, x + width, y + height)
            if bounds is None:
                screens = self.screens()
                # One output only; see above. A desktop that reports none
                # cannot be asked either.
                if len(screens) == 1:
                    limit_x = int(screens[0].width)
                    limit_y = int(screens[0].height)
                    if limit_x and limit_y:
                        bounds = (0, 0, limit_x, limit_y)
        except Exception:  # noqa: BLE001 - "cannot tell" must not become "refuse"
            return
        if bounds is None:
            return
        left, top, right, bottom = bounds
        if left <= aim[0] <= right and top <= aim[1] <= bottom:
            return
        _, _, width, height = extents
        raise ElementNotActionable(
            element.role,
            element.name,
            f"its {width}x{height} rectangle puts the point to {verb} at "
            f"{aim}, which is outside this desktop "
            f"({right - left}x{bottom - top} from ({left}, {top})). On "
            "macOS this is AX "
            "reporting a text area's whole document rather than the part on "
            "screen. Scroll the part you want into view and aim at a more "
            "specific child element, or drive it with keys "
            "(gui.type_text/send_keys) instead of the pointer",
        )

    def double_click_element(self, element: Element) -> None:
        """Double-click a named element. `element.double_click()` does the same.

        The spelling for an element with no session behind it -- one taken
        straight from a backend, where `element.double_click()` has nothing
        to delegate to. Either reads the same to a caller; this one is also
        what `element.double_click()` ends up calling.

        Two `element.click()` calls are not a double click: each is a
        separate round trip over the accessibility bus, which is slower
        than any toolkit's double-click interval, so the pair arrives as
        two single clicks and a double-clicked folder icon simply does not
        open.

        The element is still the locator -- its rectangle is read fresh
        each call, rather than baked in ahead of time -- and only the
        gesture falls back to the pointer, because that is where this
        package's real double_click lives. Needs Capability.ELEMENT_GEOMETRY.

        Raises PyGUITestError if extents() has no rectangle for this element
        -- it is not showing, or the backend reports none. ElementNotActionable
        is reserved for the more specific refusals: no click or press action
        for element.click() to fall back to, or a rectangle whose aim point
        lies outside the desktop entirely.
        """
        cx, cy = self._element_center(element, "double-click")
        self.move_mouse(cx, cy)
        self.double_click()

    def click_element(self, element: Element, button: int = 1) -> None:
        """Click a named element through the pointer. `element.click()` ends here.

        Where the element publishes no accessible action to name -- a widget
        whose provider offers neither Invoke nor Toggle nor an MSAA default
        action, measured live on a `SysListView32` cell in
        pyguitest-recorder -- `element.click()` calls this instead of raising,
        because a coordinate click is what a person does with such a widget and
        what the refusal used to advise. The element is still the locator: its
        rectangle is read fresh each call rather than baked in ahead of time,
        and only the gesture falls back to the pointer.

        The spelling for an element with no session behind it -- one taken
        straight from a backend, where `element.click()` has nothing to
        delegate to. Either reads the same to a caller; this one is also what
        `element.click()` ends up calling.

        Needs Capability.ELEMENT_GEOMETRY, plus the pointer capabilities --
        which come from whichever input backend the session was built with
        (`win32`, `macquartz`, X11/XTEST, the portal), not from the
        accessibility one. Raises PyGUITestError where extents() has no
        rectangle for this element -- it is not showing, or the backend reports
        none -- the same split `double_click_element` makes. `element.click()`
        raises ElementNotActionable for that case instead, so that the typed
        refusal a caller already catches keeps its meaning.
        """
        cx, cy = self._element_center(element, "click")
        self.move_mouse(cx, cy)
        self.click(button)

    def drag_element(
        self,
        source: Element,
        target: Element,
        *,
        button: int = 1,
        duration: float = 0.3,
        rate: float = 120.0,
        via: Sequence[tuple[int, int]] = (),
        ease: Callable[[float], float] | None = None,
        settle: float = 0.05,
    ) -> None:
        """Drag `source` onto `target`: press at one element, glide to the other.

        The element form of `drag`, standing to it exactly as `click_element`
        stands to the pointer `click`: both endpoints are locators, their
        rectangles read fresh each call rather than baked in by a caller
        doing the `extents()` arithmetic by hand, and only the gesture itself
        falls back to the pointer. Reorder a list by dragging one row onto
        another, drop a file onto a trash button, move a node between panes.

        Every keyword argument but drag's `screen` is here and means the
        same there -- `via` waypoints, `duration`/`rate`/`ease` for the
        glide, and `settle` for the pauses around the button events a fussy
        drop target needs. `screen` is deliberately absent: both ends come
        from extents(), which are already absolute screen coordinates, the
        same reason click_element takes no screen either. The
        press-glide-release shape, and why a bare press-release is not a
        drag, are drag()'s to explain.

        Needs Capability.ELEMENT_GEOMETRY for both elements, plus the pointer
        capabilities drag() needs. Raises PyGUITestError where either element
        has no rectangle -- it is not showing, or the backend reports none --
        the same split click_element makes.

            rows = gui.elements(role=Role.TABLE_ROW, within=gui.window_element("Files"))
            gui.drag_element(rows[3], rows[0])  # move the fourth row to the top
            gui.drag_element(gui.element(name="report.pdf"), gui.button("Trash"))
        """
        start = self._element_center(source, "drag")
        end = self._element_center(target, "drag onto")
        self.drag(
            start,
            end,
            button=button,
            duration=duration,
            rate=rate,
            via=via,
            ease=ease,
            settle=settle,
        )

    def scroll(self, dx: int = 0, dy: int = 0) -> None:
        """Scroll by whole wheel detents: `dy` positive is up, `dx` right.

        One unit is one notch of a physical wheel, not a pixel, and the
        direction is X11's rather than Wayland's -- the same on every
        backend, which took a fix on two of them. `GUIBackend.scroll`
        has the reasoning.
        """
        self.backend.scroll(dx, dy)
        self._after_event()

    # -- pointer paths: motion the toolkit can see -------------------------

    def _origin(self, start: tuple[int, int] | None) -> tuple[int, int]:
        """Where a path begins.

        An explicit `start` wins; failing that, wherever this session last
        sent the pointer; failing that, a live read, which only an X
        connection offers -- X11 or XWayland, never a pure Wayland session.
        Raising beats guessing (0, 0): a drag from the wrong corner does not
        fail, it succeeds at something else.

        The live read is the weakest of the three, and under XWayland it is
        weaker than it looks: X reports the pointer only while it is over an
        X surface and otherwise returns the last position it knew, with no
        error to distinguish the two (docs/validation.md). That lands the
        path in exactly the failure this method exists to prevent -- a glide
        from the wrong origin still runs. Pass `start` where the pointer may
        have been over a native Wayland window, or move_mouse() first.
        """
        if start is not None:
            return (int(start[0]), int(start[1]))
        if self._pointer is not None:
            return self._pointer
        query = getattr(self.backend, "pointer_position", None)
        if query is not None and self.supports(Capability.POINTER_QUERY):
            x, y = query()
            self._pointer = (int(x), int(y))
            return self._pointer
        raise PyGUITestError(
            "the pointer's position is unknown and POINTER_QUERY is "
            f"unavailable on {self.backend.name}; pass start=(x, y), or call "
            "move_mouse() first to establish one"
        )

    def _route(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        via: Sequence[tuple[int, int]],
        steps: int,
        ease: Callable[[float], float] | None,
    ) -> list[tuple[int, int]]:
        """`steps` points along start -> *via -> end, spaced by distance.

        By distance rather than per leg, so a route whose legs differ in
        length holds one speed throughout instead of crawling over the short
        one -- speed is exactly what a flick or a gesture recognizer reads.
        The last point is always `end` exactly, whatever the arithmetic did
        on the way.
        """
        points = [start, *((int(x), int(y)) for x, y in via), end]
        legs = [math.dist(points[i], points[i + 1]) for i in range(len(points) - 1)]
        total = sum(legs)
        path = []
        for step in range(1, steps + 1):
            fraction = step / steps
            if ease is not None:
                # Clamped, so an overshooting curve (a "back" ease) bounded
                # by the route rather than sending the pointer past `end`.
                fraction = min(1.0, max(0.0, ease(fraction)))
            if not total:
                path.append(end)
                continue
            travelled = fraction * total
            for index, leg in enumerate(legs):
                if travelled <= leg or index == len(legs) - 1:
                    ratio = min(1.0, travelled / leg) if leg else 1.0
                    ax, ay = points[index]
                    bx, by = points[index + 1]
                    path.append(
                        (round(ax + (bx - ax) * ratio), round(ay + (by - ay) * ratio))
                    )
                    break
                travelled -= leg
        return path

    def _walk(
        self, path: Sequence[tuple[int, int]], duration: float, screen: int
    ) -> None:
        """Emit `path`, spreading it over `duration` on a fixed schedule.

        Each pause is computed against the time the walk began, not the time
        the last one ended, so a backend that takes milliseconds per event --
        eiinput frames and pumps its socket for every one -- loses that time
        from the pauses instead of adding it to the total. Timing is the
        point of the exercise: a compositor derives velocity from event
        timestamps, and a path emitted as fast as the loop runs reads as one
        instantaneous jump however many points it contains.

        `event_delay` is deliberately not applied per point -- it is a pause
        between discrete actions, and charging it 24 times for one gesture
        would swamp the schedule. The caller applies it once, at the end.
        """
        began = time.monotonic()
        for index, (x, y) in enumerate(path, 1):
            self.backend.move_mouse(x, y, screen)
            self._pointer = (x, y)
            if duration:
                remaining = began + duration * index / len(path) - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)

    def _within_desktop(
        self, point: tuple[int, int], target: tuple[int, int]
    ) -> tuple[int, int]:
        """`point`, moved onto the desktop where its bounds are known.

        `target` is the point the caller really asked for; bounds that do not
        contain that one are not this desktop's, and are left out of it.
        """
        region = self._desktop_region()
        if region is None or not self.backend.desktop_region_spans_desktop:
            return point
        if not rect_contains(region, *target):
            return point
        left, top, width, height = region
        return (
            min(max(point[0], left), left + width - 1),
            min(max(point[1], top), top + height - 1),
        )

    def _natural_leg(
        self,
        a: tuple[int, int],
        b: tuple[int, int],
        steps: int,
        arc: float,
        wobble: float,
        rng: random.Random,
    ) -> list[tuple[int, int]]:
        """One leg of a natural path: bell-spaced, bowed, and drifting.

        The straight points come from _route with the minimum-jerk profile
        as its ease, which is where the speed ramp comes from -- see
        _natural_profile.

        The bow and the drift are then applied *perpendicular* to the leg,
        never along it: displacing along the leg would change the speed the
        profile has already decided. The bow is sin(pi * u), zero at both
        ends, so an arch can never drag the path off its waypoints; the
        drift is a slower seeded sine on top, which is the only unsteady
        part and is what makes two moves of the same length differ.

        Both amplitudes come from the seeded generator, one draw set per leg,
        so every leg bows its own way and the whole path replays exactly.
        """
        straight = self._route(a, b, (), steps, _natural_profile)
        length = math.dist(a, b)
        if not length:
            return straight
        ux = (b[0] - a[0]) / length
        uy = (b[1] - a[1]) / length
        # Perpendicular to the leg, in screen coordinates.
        across_x, across_y = -uy, ux
        bow = rng.uniform(0.4, 1.0) * arc * length
        drift = rng.uniform(0.5, 1.5) * wobble
        phase = rng.uniform(0.0, 2 * math.pi)
        path = []
        for index, (x, y) in enumerate(straight, 1):
            progress = index / steps
            offset = bow * math.sin(math.pi * progress) + drift * math.sin(
                phase + 2 * math.pi * progress
            )
            path.append((round(x + across_x * offset), round(y + across_y * offset)))
        # Land on the waypoint. The bow is already zero here; the drift is
        # not, and a leg that stopped short would put the next leg's arch in
        # the wrong place -- and leave the last one short of the target.
        path[-1] = (int(b[0]), int(b[1]))
        return path

    def glide(
        self,
        x: int,
        y: int,
        *,
        duration: float = 0.2,
        rate: float = 120.0,
        via: Sequence[tuple[int, int]] = (),
        start: tuple[int, int] | None = None,
        ease: Callable[[float], float] | None = None,
        screen: int = 0,
    ) -> None:
        """Move the pointer to (x, y) as a stream of events, not a jump.

        move_mouse() teleports, which is enough to click with and wrong for
        everything that watches the pointer on its way: drag-and-drop only
        arms once motion crosses a threshold with a button down, hover
        reveals and tooltips need enter/leave crossings, kinetic scrolling
        and gesture recognizers read velocity off event timestamps, and hot
        corners fire on approach rather than arrival.

        The route is straight unless `via` names waypoints, and the useful
        non-straight path is a deliberate one -- crossing a particular widget
        on the way, holding the angle a GTK submenu's navigation triangle
        wants -- not the randomised, natural-looking wobble that bot-detection
        evasion goes in for. That would only buy flakiness here, and nothing
        on this side of the compositor is looking for it. Waypoints are
        passed through rather than landed on exactly, since points are spaced
        by distance along the whole route.

        move_mouse_naturally() is the deliberate exception to that: a shaped
        path for a region that reacts to being crossed and for a take that has
        to look performed, seeded so it still replays exactly.

        `duration` is wall-clock seconds and `rate` the points per second, so
        the two give `duration * rate` events; the default 120 Hz is in the
        range of a real mouse without flooding a backend that pays per event.
        `ease` reshapes progress -- a callable from a fraction in [0, 1] to
        one, clamped -- and is off by default because constant velocity is
        what a flick test wants; an ease-out decelerates into the target and
        a flick released at zero speed does not throw.

        The origin is `start`, or wherever this session last put the pointer.

            # Straight, over a fifth of a second.
            gui.glide(600, 400)

            # Through waypoints, slowly: a menu that opens on hover needs
            # the pointer to actually pass along the path.
            gui.glide(600, 400, via=[(300, 100), (450, 250)], duration=1.0)

        Raises ValueError if `duration` is negative or `rate` is not
        positive.
        """
        if duration < 0:
            raise ValueError(f"duration must not be negative, got {duration!r}")
        if rate <= 0:
            raise ValueError(f"rate must be positive, got {rate!r}")
        # Floors under the rate-derived count. Two, so that a glide always
        # puts at least one event between origin and target -- a duration
        # short enough to round down to a single point would otherwise be a
        # silent teleport, which is the one thing this method exists not to
        # be. And one per leg, so waypoints are still walked when the
        # duration alone would not pay for them.
        steps = max(2, len(via) + 1, round(duration * rate))
        self._walk(
            self._route(self._origin(start), (x, y), via, steps, ease), duration, screen
        )
        self._after_event()

    def _check_natural(
        self,
        *,
        duration: float | None,
        pace: float,
        rate: float,
        arc: float,
        wobble: float,
        overshoot: float,
        pause: float,
        latency: float | None,
    ) -> float:
        """Check move_mouse_naturally's shaping arguments; resolve `latency`.

        Split out rather than inlined so the ceiling ruff puts on complexity
        is spent on the shaped path -- which is the part that has to be read
        carefully -- instead of on eight range checks in a row, which is all
        this is. Returns `latency` with None resolved to the session's
        `event_delay`, so the caller cannot forget to.
        """
        if duration is not None and duration < 0:
            raise ValueError(f"duration must not be negative, got {duration!r}")
        if pace <= 0:
            raise ValueError(f"pace must be positive, got {pace!r}")
        if rate <= 0:
            raise ValueError(f"rate must be positive, got {rate!r}")
        if arc < 0:
            raise ValueError(f"arc must not be negative, got {arc!r}")
        if wobble < 0:
            raise ValueError(f"wobble must not be negative, got {wobble!r}")
        if overshoot < 0:
            raise ValueError(f"overshoot must not be negative, got {overshoot!r}")
        if pause < 0:
            raise ValueError(f"pause must not be negative, got {pause!r}")
        if latency is None:
            latency = self.event_delay
        if latency < 0:
            raise ValueError(f"latency must not be negative, got {latency!r}")
        return latency

    def move_mouse_naturally(
        self,
        x: int,
        y: int,
        *,
        duration: float | None = None,
        pace: float = 700.0,
        rate: float = 120.0,
        via: Sequence[tuple[int, int]] = (),
        start: tuple[int, int] | None = None,
        screen: int = 0,
        arc: float = 0.15,
        wobble: float = 1.0,
        overshoot: float = 0.04,
        latency: float | None = None,
        pause: float = 0.0,
        seed: int | None = None,
    ) -> None:
        """Move the pointer the way a hand does, not the way a line does.

        glide() is shaped like a machine on purpose -- straight legs, constant
        velocity unless an `ease` says otherwise, and no wobble at all, its
        own docstring calling the natural-looking alternative something that
        "would only buy flakiness here". This method is the deliberate
        exception, for the two cases where that reasoning does not hold:

        * **A region that reacts to the pointer being over it.** Reveal-on-
          hover, tooltips, enter/leave crossings and hot corners all fire on
          the *path*, so how the pointer arrives is part of what is under
          test rather than noise in it.
        * **A take that has to look like a person did it** -- a desktop action
          recorded for film, TV or a live demo, where a straight line at
          constant speed reads as a script however good the click is.

        What "like a hand" means here is four things, each a published
        behavior rather than a taste:

        * a **speed ramp** -- minimum-jerk, accelerating out of the start and
          decelerating into the target (see _natural_profile);
        * an **arch** -- every leg bows perpendicular to itself, `arc` as a
          fraction of that leg's length, so the path curves where a straight
          line would corner;
        * a **drift** -- `wobble` pixels of slow seeded sway across the path;
        * an **overshoot and correction** -- `overshoot` as a fraction of the
          last leg, which is the most recognizable part of a fast aim.

        `via` are waypoints, as in glide(), with one difference: this lands on
        each of them, where glide passes through at whatever distance-spacing
        gives. An arch needs both of its ends known, so the bow is built per
        leg and each leg finishes exactly on its endpoint. The final target is
        exact for the same reason glide's is -- everything clicked afterwards
        depends on it -- and `overshoot` reaches it by aiming the last leg
        past it and correcting back, never by arriving and then leaving.

        `duration` is wall-clock seconds; left as None it comes from the
        distance and `pace` in pixels per second, clamped rather than scaling
        linearly into absurdity on a long move. `rate` is events per second,
        and a lower bound on resolution rather than a cap: landing on every
        waypoint needs at least one event per leg, so the per-leg floor below
        can push the total past `duration * rate`. The worst case is many
        unevenly spaced `via` points over a short move -- one leg takes
        almost the whole budget while every other leg still gets its floor of
        one, so n legs emit up to 2n+1 events against a budget of n+1, which
        approaches twice the rate without reaching it. **A non-zero
        `overshoot` adds three more on top of that**, the points that carry
        the pointer past the target and bring it back, so the bound with the
        default overshoot is 2n+4; measured, not derived, and the three are
        there whatever the budget. The `duration * rate` term dominates and
        the excess disappears once it is comfortably above the leg count.
        `latency` is the pause before the pointer starts moving, defaulting to
        the session's own `event_delay` so one knob paces the whole script,
        and `pause` inserts a single hesitation part-way through, which is
        what breaks a long aim into two movements. `event_delay` is still
        charged once at the end, as glide does, because _walk must not charge
        it per point.

        `seed` makes the whole path reproducible -- identical events for a
        repeated take, and a test that cannot flake. Left as None it is
        derived from the move itself (_path_seed), so the same move always
        comes out the same while different moves differ. This is where a
        natural-motion implementation has to be careful: unseeded randomness
        would reintroduce exactly the flakiness glide() refuses, and make a
        second take impossible to match.

            # Only x and y are required; every other argument shapes the
            # path and has a working default.
            gui.move_mouse_naturally(600, 400)

            # Hover menus care about the path, not the endpoint. Slow it
            # down and let it arc.
            gui.move_mouse_naturally(600, 400, duration=1.2, arc=0.3)

            # A take that has to look hand-driven, and has to look the
            # same on every run: seed it.
            gui.move_mouse_naturally(600, 400, wobble=2.0, overshoot=0.08, seed=7)

            # Straighter and steadier than the defaults, for a path that
            # must stay inside a narrow widget.
            gui.move_mouse_naturally(600, 400, arc=0.0, wobble=0.0, overshoot=0.0)
        """
        latency = self._check_natural(
            duration=duration,
            pace=pace,
            rate=rate,
            arc=arc,
            wobble=wobble,
            overshoot=overshoot,
            pause=pause,
            latency=latency,
        )

        origin = self._origin(start)
        target = (int(x), int(y))
        corners = [origin, *((int(px), int(py)) for px, py in via), target]
        legs = [math.dist(corners[i], corners[i + 1]) for i in range(len(corners) - 1)]
        total = sum(legs)
        if duration is None:
            # Not linear in distance. A hand does take longer over a longer
            # move, but nowhere near proportionally, and a 2000px sweep that
            # took three seconds would be its own kind of tell.
            duration = min(1.5, max(0.25, total / pace))
        # Floors as glide's: one event between origin and target at least, and
        # one per leg so no waypoint is skipped outright. Then shared out by
        # length, so a long leg is not walked at a coarser resolution than a
        # short one sharing the same gesture.
        steps = max(2, len(via) + 1, round(duration * rate))
        rng = random.Random(_path_seed(origin, target, via) if seed is None else seed)
        shares = [max(1, round(steps * leg / total)) if total else 1 for leg in legs]

        path: list[tuple[int, int]] = []
        aimed_past: tuple[int, int] | None = None
        for index, (a, b) in enumerate(itertools.pairwise(corners)):
            aim = b
            if overshoot and index == len(legs) - 1 and legs[-1]:
                # The last leg aims *past* the target and is then corrected
                # onto it. That is what an overshoot is -- not a detour taken
                # after arriving, which would read as the pointer touching
                # the target and then leaving it again.
                aim = (
                    round(b[0] + (b[0] - a[0]) * overshoot),
                    round(b[1] + (b[1] - a[1]) * overshoot),
                )
                # A target near an edge would be overshot off the desktop,
                # where some transports refuse a point.
                aim = self._within_desktop(aim, b)
                aimed_past = aim if aim != b else None
            path.extend(self._natural_leg(a, aim, shares[index], arc, wobble, rng))
        if aimed_past is not None:
            path.extend(_correction(aimed_past, target))
        # The one point nothing may move.
        path[-1] = target
        path = _dedupe(path)

        if latency:
            time.sleep(latency)
        if pause:
            # A little past the middle of the movement, so the pointer is
            # already under way when the hesitation lands. Safe down to a
            # 1-point path (start == target, say): split still comes out at
            # least 1, so the first _walk does the whole (trivial) move and
            # the second gets an empty slice, which is a deliberate no-op --
            # the pause still happens, just with nothing left to walk after.
            split = max(1, min(len(path) - 1, round(len(path) * 0.6)))
            self._walk(path[:split], duration * split / len(path), screen)
            time.sleep(pause)
            self._walk(path[split:], duration * (len(path) - split) / len(path), screen)
        else:
            self._walk(path, duration, screen)
        self._after_event()

    def drag(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        button: int = 1,
        duration: float = 0.3,
        rate: float = 120.0,
        via: Sequence[tuple[int, int]] = (),
        ease: Callable[[float], float] | None = None,
        settle: float = 0.05,
        screen: int = 0,
    ) -> None:
        """Press at `start`, glide to `end`, release. Drag-and-drop.

        Press-teleport-release is not a drag in either GTK or Qt: both arm on
        the press and start the operation only when motion afterwards passes
        a threshold, so with no motion between them the sequence is a click
        at the destination. The glide in the middle is what makes it a drag,
        which is why this is a method and not three lines in a docstring.

        `settle` pauses around the button events. The press has to reach the
        source widget before motion arrives or there is nothing to drag, and
        a release in the same compositor frame as the last motion is read by
        some drop targets as a click on the target instead of a drop onto it.

        A glide that raises does not leave the button held: the release is
        still attempted, best-effort, and the glide's own error is the one
        that propagates. A button left virtually down outlives the script --
        every pointer move the *user* then makes is a drag, with nothing on
        screen to say why -- which is the same stuck-state hazard
        release_button documents, except here no caller wrote the press, so
        no caller would think to pair it.

        Every other argument is glide()'s, and means the same thing there.

            # The straight case: press, glide, release.
            gui.drag((120, 400), (600, 400))

            # Slower, and through a waypoint -- for a target that only
            # accepts the drop once the pointer has hovered over it, and
            # for a tree that expands a branch on hover before it will
            # take one.
            gui.drag((120, 400), (600, 400), via=[(300, 250)], duration=0.8)

            # A drop target that reads a too-quick release as a click on
            # itself needs a longer pause around the button events.
            gui.drag((120, 400), (600, 400), settle=0.2)

        Raises ValueError if `settle` is negative.
        """
        if settle < 0:
            raise ValueError(f"settle must not be negative, got {settle!r}")
        self.move_mouse(int(start[0]), int(start[1]), screen)
        if settle:
            time.sleep(settle)
        try:
            # The press is *inside* the protected block: press_button also
            # sleeps event_delay after the backend call, and an interrupt
            # landing in that sleep -- after the button went down -- would
            # otherwise propagate before the cleanup exists. A release for
            # a press that never completed is one spurious release event,
            # which every backend treats as a no-op.
            self.press_button(button)
            if settle:
                time.sleep(settle)
            self.glide(
                int(end[0]),
                int(end[1]),
                duration=duration,
                rate=rate,
                via=via,
                ease=ease,
                screen=screen,
            )
            if settle:
                time.sleep(settle)
        except BaseException:
            # Not a plain `finally`: a glide that died usually means the
            # backend died, so the release here is likely to raise too, and
            # in a `finally` that second error would *replace* the first --
            # the caller would see "release failed" and never learn the drag
            # never arrived. Suppress the cleanup's error, keep the cause.
            # Exception, not BaseException, on purpose: a backend failing
            # its release raises an ordinary error and is the masking case
            # above, while a KeyboardInterrupt arriving *during* the cleanup
            # is the user aborting and must still win -- swallowing it to
            # preserve a diagnosis would trade an exit the user asked for
            # for an error message they didn't.
            with contextlib.suppress(Exception):
                self.release_button(button)
            raise
        self.release_button(button)

    # -- keyboard ----------------------------------------------------------

    def press_key(self, key: str) -> None:
        """Press a key by name, without releasing it.

        `key` is the X11 keysym name (`"Return"`, `"Escape"`,
        `"Control_L"`, `"a"`) on every Linux transport: the X11 and
        xdotool/wdotool/wtype adapters take it natively, uinput and ydotool
        translate it. Each of those two also takes its own spelling: evdev
        names on uinput, and on ydotool an input-event code written with two
        or more digits (one digit is the digit key, as everywhere else). The
        abbreviations in GUIBackend.KEY_ALIASES (`{BAC}`, `{PGU}`) are
        send_keys's `{}` grammar, not this -- nothing is resolved here, so
        a name this backend does not know surfaces as the backend's own
        error.

        The name is a key, not a character to type: press_key("A") is the A
        *key*, not a capital A (that is Shift held plus `"a"`, or simply
        type_text).

        Use this only to *hold* a key -- a modifier while something else is
        pressed. For a single keystroke use tap_key, and for a combination
        prefer send_keys("^(c)"), which releases in the right order even if
        something between the press and the release raises.

        One transport cannot honor an open-ended hold: wtype, which serves
        the keyboard on a wlroots session without wdotool, is a short-lived
        process whose holds die with it. A press there is queued, and the
        whole chord runs only when the last held key is released. In
        between, anything that would land "under" the hold -- type_text, a
        click, a scroll, a pointer move -- raises PyGUITestError rather than
        arriving silently unmodified. A modifier held around a *pointer*
        action needs a transport that delivers holds immediately:
        connect(backend="pointer") serves both halves.
        """
        self._send_key(self.backend.press_key, key)
        self._after_event()

    def release_key(self, key: str) -> None:
        """Release a key by name.

        Same stuck-state hazard as release_button, and worse in practice: a
        modifier left down survives this session and silently rewrites every
        keystroke the *user* then types, with nothing on screen to say why.
        Nothing here tracks held keys to release them on close. Pair every
        press_key with this under try/finally, or let send_keys do the
        pairing.
        """
        self._send_key(self.backend.release_key, key)
        self._after_event()

    def tap_key(self, key: str) -> None:
        """Press and release a key. Replaces PressReleaseKey.

        The normal way to send one keystroke. Takes the same backend-native
        key names as press_key, and like it sends a *key*, not a character
        -- for text use type_text, and for a key with modifiers use
        send_keys:

            gui.tap_key("Return")
            gui.send_keys("^(s)")  # Ctrl-S, modifier released for you
        """
        self.press_key(key)
        self.release_key(key)

    def type_text(self, text: str, delay: float | None = None, **kwargs: Any) -> None:
        """Type `text`, using the session's `key_delay` unless overridden.

        The keymap-aware path, and the right one for arbitrary or non-ASCII
        text: it asks the backend to produce the characters rather than
        naming keys to press, so it does not depend on the active layout the
        way press_key does. `delay` is the pause *between characters*, and
        defaults to the session's `key_delay` (itself 0.0 unless set at
        connect time) -- raise it for a toolkit that drops fast input, such
        as a field that re-validates or autocompletes on every keystroke.

        This types into whatever has keyboard focus; it does not focus
        anything. Focus the field first (`Element.focus()`, a click, or
        press_tab), and on a multi-window app confirm the right window has
        focus -- "the right app is frontmost" is not the same as "keys land
        there". For literal text mixed with key combinations in one string,
        see send_keys; for text containing its `^%+#&{}~` metacharacters,
        see quote_for_type.

        `event_delay` is charged once, after the text. The last keys may still
        be on their way when this returns, and an accessible call does not
        queue behind them: with no delay, an `Element.focus()` straight after
        moved focus before the text had arrived, measured on GNOME, KWin and
        Hyprland.

        `**kwargs` reach the backend: `allow_keymap_unsafe=False` refuses to
        type through a scancode-injecting backend (uinput, ydotool) that
        cannot know the active layout, rather than typing the wrong
        characters -- see GUIBackend.type_text.

        One refusal is not optional, and it is worth knowing before you
        meet it. A desktop can have several keyboard layouts configured
        with one of them active; on X11 a character that exists only in an
        inactive one raises `CapabilityUnsupported`, with a message naming
        the layout it lives in. Switching layout engages the group toggle
        chosen in the keyboard settings -- a modifier combination rather
        than a key with a name to press -- so there is nothing to press on
        the caller's behalf, and the fix is to make that layout active for
        the session. Refusing is the useful behavior: the alternative is
        pressing the key position the character would occupy and letting
        the active layout decide what actually arrives.
        """
        delay = self.key_delay if delay is None else delay
        self._type(text, delay, **kwargs)
        self._after_event()

    def _check_natural_typing(
        self,
        *,
        duration: float | None,
        wpm: float,
        rhythm: float,
        drift: float,
        jitter: float,
        typos: float,
        pause: float,
        latency: float | None,
    ) -> float:
        """Check type_text_naturally's shaping arguments; resolve `latency`.

        Split out for the same reason _check_natural is -- the complexity
        ceiling is better spent on the part that shapes the rhythm than on
        a row of range checks. Returns `latency` with None resolved to the
        session's `event_delay`, so the caller cannot forget to.

        Finiteness is its own check, first, because every range check below
        is an ordered comparison and NaN answers False to all of them: a
        `wpm=float("nan")` sailed through `wpm <= 0`, made the budget NaN,
        and `remaining > 0` then never slept -- the passage typed flat-out
        while looking paced. `inf` fails the same gate; the range checks
        keep rejecting signs and bounds for the finite values that get past
        it. Resolved `latency` is re-checked after resolution, since the
        session's own `event_delay` arrives by the same door.
        """
        for name, value in (
            ("duration", duration),
            ("wpm", wpm),
            ("rhythm", rhythm),
            ("drift", drift),
            ("jitter", jitter),
            ("typos", typos),
            ("pause", pause),
            ("latency", latency),
        ):
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number, got {value!r}")
        if duration is not None and duration < 0:
            raise ValueError(f"duration must not be negative, got {duration!r}")
        if wpm <= 0:
            raise ValueError(f"wpm must be positive, got {wpm!r}")
        if rhythm < 0:
            raise ValueError(f"rhythm must not be negative, got {rhythm!r}")
        if drift < 0:
            raise ValueError(f"drift must not be negative, got {drift!r}")
        if jitter < 0:
            raise ValueError(f"jitter must not be negative, got {jitter!r}")
        if not 0.0 <= typos <= 1.0:
            raise ValueError(f"typos is a probability in [0, 1], got {typos!r}")
        if pause < 0:
            raise ValueError(f"pause must not be negative, got {pause!r}")
        if latency is None:
            latency = self.event_delay
        if not math.isfinite(latency) or latency < 0:
            raise ValueError(
                f"latency must be a finite number, 0 or more, got {latency!r}"
            )
        return latency

    def type_text_naturally(
        self,
        text: str,
        *,
        duration: float | None = None,
        wpm: float = _TYPING_WPM,
        rhythm: float = 1.0,
        drift: float = 0.2,
        jitter: float = 0.35,
        typos: float = 0.0,
        latency: float | None = None,
        pause: float = 0.0,
        seed: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Type `text` the way a hand does, not the way a loop does.

        type_text() sends every character with the same gap after it --
        `key_delay`, usually zero -- which is the right shape for filling in
        a form and the wrong one for anything watching the typing happen.
        This is the keyboard's counterpart to move_mouse_naturally(), and it
        exists for the same two cases, where *how* the input arrives is part
        of the question rather than noise in it:

        * **A field that reacts to the rhythm, not just the result.** A
          search box that debounces on a timer, an autocomplete that fires
          between keystrokes, a form that validates per character, a
          progressive filter -- all of them behave differently under an even
          stream than under a human one, and a flat gap either never trips
          them or trips them every single time.
        * **A take that has to look like a person did it** -- a demo, a
          screen recording, a film or TV insert -- where perfectly even
          keystrokes read as a script however good the text is.

        Five things make it look typed, and each is a published behavior
        rather than a taste:

        * a **rate** -- `wpm` in words per minute, five characters to the
          word, defaulting to the measured population mean (_TYPING_WPM);
        * a **rhythm** -- gaps that follow the text and the fingers: longer
          at word, clause and sentence boundaries, longer again when one
          finger has to make both keystrokes, shorter on a doubled letter
          and when the hands alternate (_DIGRAPH, _CONTEXT);
        * a **drift** -- the rate itself waxing and waning in slow swells
          across the passage, which is `drift` and is the thing an even
          stream most obviously lacks (_rate_swell);
        * a **jitter** -- lognormal scatter on each individual gap
          (_keystroke_jitter);
        * **typos and corrections** -- `typos` as a per-character
          probability of hitting a neighboring key, noticing, pressing
          Backspace and typing the right one. The counterpart of
          move_mouse_naturally's overshoot, and the most recognizable human
          artifact there is.

        **`typos` defaults to 0.0, and that asymmetry with `overshoot` is
        deliberate.** An overshot pointer is invisible to the application --
        it passes over a pixel and comes back. A typo is not: the field
        genuinely holds the wrong character until the Backspace lands, so
        anything reacting per keystroke sees it, a `maxlength` that truncates
        the slip leaves the Backspace eating a character that was meant to
        stay, and a field that transforms its content as you type may not
        give the character back. Switch it on for a take; think before
        switching it on for a test.

        `duration` is wall-clock seconds for the whole passage and overrides
        `wpm` when given. Either way the gaps are scaled to sum to it
        exactly, so none of the three timing terms can drag the overall speed
        off the rate that was asked for -- they move the rhythm around inside
        the budget. The budget covers the gaps *between* keystrokes, there
        being nothing to wait for after the last one, so n characters have
        n-1 gaps. **A typo spends extra**, two gaps over the budget for each
        one, for the same reason move_mouse_naturally's overshoot adds three
        points over its own: a correction paid for out of the budget would
        speed up the surrounding text to afford it, and nothing about a slip
        makes the rest of the line faster.

        `latency` is the pause before the first keystroke, defaulting to the
        session's own `event_delay` so one knob paces a whole script, and
        `pause` inserts a single hesitation part-way through -- at a word
        boundary past the midpoint, because a hand that stops to think stops
        between words. `event_delay` is charged nowhere else: the schedule
        here *is* the timing, and a per-character delay on top of it would
        flatten exactly what this method exists to shape. `key_delay` is
        likewise not consulted -- `wpm` replaces it.

        `seed` makes the rhythm reproducible: identical gaps for a repeated
        take, and a test that cannot flake. Left as None it comes from the
        text itself (_text_seed), so typing the same string always comes out
        the same while a different string gets its own rhythm.

        Each gap is slept against the time the first keystroke went out
        rather than against the one before it, so a backend with real
        per-character cost loses that cost from the gaps instead of adding it
        to the total -- the same fixed schedule _walk uses, for the same
        reason. A backend slower per character than the rate asks for cannot
        be made to keep up by arithmetic: the rhythm flattens towards as-fast
        as-it-goes, and a lower `wpm` is the honest answer.

        Focus is the caller's business, exactly as in type_text: this types
        into whatever holds keyboard focus and focuses nothing. `**kwargs`
        reach the backend, `allow_keymap_unsafe=False` included.

            # Only the text is required.
            gui.type_text_naturally("Hello, how are you?")

            # Slower, and visibly uneven -- for a search box that
            # debounces, or a demo that has to look unhurried.
            gui.type_text_naturally(query, wpm=35, drift=0.35)

            # A take that has to look hand-driven, mistakes and all, and
            # has to come out the same on every run: seed it.
            gui.type_text_naturally(line, typos=0.04, seed=7)

            # Even and exact: the rhythm off, the rate the only thing
            # left. type_text(delay=...) is cheaper if this is all you
            # want.
            gui.type_text_naturally(text, rhythm=0, drift=0, jitter=0)

        An empty `text` checks its arguments and does nothing else -- there
        is no rhythm to a passage with no keystrokes in it.

        Raises ValueError for a negative shaping argument, a non-positive
        `wpm`, or a `typos` outside [0, 1]. Needs `TEXT_ENTRY`, and
        `KEY_EVENT` as well when `typos` is non-zero, for the Backspace;
        both are required up front rather than part way through a half-typed
        line.
        """
        latency = self._check_natural_typing(
            duration=duration,
            wpm=wpm,
            rhythm=rhythm,
            drift=drift,
            jitter=jitter,
            typos=typos,
            pause=pause,
            latency=latency,
        )
        if not text:
            return
        self.require(Capability.TEXT_ENTRY)
        backspace = ""
        if typos:
            self.require(Capability.KEY_EVENT)
            # Not .get(): every backend's KEY_ALIASES names a Backspace in its
            # own vocabulary, and a slip cannot be undone without one. Looked
            # up here rather than at the slip, so a backend missing it fails
            # on an empty field instead of on a half-finished line.
            backspace = self.backend.KEY_ALIASES["BAC"]

        base = 60.0 / (wpm * _WPM_CHARS)
        budget = base * (len(text) - 1) if duration is None else duration
        mean_gap = budget / (len(text) - 1) if len(text) > 1 else base
        plan = _typing_plan(
            text,
            budget=budget,
            mean_gap=mean_gap,
            rhythm=rhythm,
            drift=drift,
            jitter=jitter,
            typos=typos,
            rng=random.Random(_text_seed(text) if seed is None else seed),
        )
        hesitation = _hesitation(plan)

        if latency:
            time.sleep(latency)
        began = time.monotonic()
        elapsed = 0.0
        for index, stroke in enumerate(plan):
            elapsed += stroke.gap
            if index == hesitation:
                elapsed += pause
            remaining = began + elapsed - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            # Straight to the backend, as _walk goes straight to move_mouse:
            # the session's own press_key/type_text would charge event_delay
            # per keystroke, and this method's schedule is already the timing.
            if stroke.correction:
                try:
                    self._send_key(self.backend.press_key, backspace)
                except BaseException:
                    # Same shape as drag's unwind, for the same reasons: a
                    # press can fail *after* its key-down went out (x11
                    # synchronizes after emitting), a Ctrl-C can land inside
                    # it, and a held Backspace autorepeats into the field --
                    # release_key's own docstring calls this the worst stuck
                    # state. Not a plain `finally`: when the press failed
                    # because the backend died, the release raises too, and
                    # in a `finally` that second error would replace the
                    # first. A release for a press that never emitted is a
                    # no-op at the server, so the pairing costs nothing.
                    with contextlib.suppress(Exception):
                        self._send_key(self.backend.release_key, backspace)
                    raise
                self._send_key(self.backend.release_key, backspace)
            else:
                self._type(stroke.char, 0.0, **kwargs)

    def send_keys(self, keys: str) -> None:
        r"""Send literal text and key combinations in one string.

        Replaces X11::GUITest's SendKeys and its `{}` grammar -- see
        quote_for_type for the escaping half of this contract. Special
        characters:

            ^ % + # &   modifiers: Ctrl, Alt, Shift, Super, AltGr
            ~ \n \r     Enter
            \t          Tab
            ( )         group keys under a modifier; groups nest
            { }         escape a special character, name a key by
                        abbreviation, repeat one, or pause

        Everything else is sent as literal text. A modifier not immediately
        followed by `(` is pressed and released on its own, combined with
        nothing:

            gui.send_keys("Hello, how are you?\n")
            gui.send_keys("%(f)q")  # Alt-f, then plain q
            gui.send_keys("^(+(l)x)")  # Ctrl-Shift-l, then Ctrl-x
            gui.send_keys("+(abc)")  # Shift held: ABC
            gui.send_keys("{BAC}")  # Backspace
            gui.send_keys("{F1 F2 F3}")  # F1, F2, F3
            gui.send_keys("{TAB 3}")  # Tab, three times
            gui.send_keys("{PAUSE 500}")  # sleep 500ms

        **Groups nest, and a `)` releases exactly what its own `(` added**
        -- which is what the `^(+(l)x)` line above shows: Ctrl and Shift
        are held for `l`, the inner `)` lets go of Shift alone, and `x`
        arrives with Ctrl still down. The older `^(+(l))` spelling never
        demonstrated it, since nothing sits between the two `)`.

        `{PAUSE n}` waits n milliseconds, and **the number is required**:
        `{PAUSE}` and `{PAUSE TAB}` both raise ValueError rather than
        silently waiting for nothing. `{PAUSE 0}` is a legal no-op. PAUSE
        may share a brace with keys, as in `{TAB PAUSE 100}`. The word is
        taken whatever its case, so the Pause *key* is spelled `{PAU}` --
        `^({PAU})` for Ctrl+Pause -- since `{Pause}` can only ever mean the
        wait.

        A repeat count works on any key or literal character -- `{a 3}`
        types `aaa` -- and must be positive: `{a 0}` and `{a -1}` both
        raise ValueError, as does a count with no key in front of it. A
        `{PAUSE n}` likewise refuses a negative n rather than sleeping for
        it. `{{}` and `{}}` are the
        literal braces. A bare `(...)` with no modifier in front is legal
        and groups nothing, an unmatched `)` releases whatever is held, and
        a group left unclosed at the end of the string is released on the
        way out, as is anything still held when a key in the middle fails.

        Key names inside `{}` are looked up case-insensitively against the
        aliases -- see **Key names** in docs/api.md for the full table, and
        for which modifier prefixes differ per platform. `&` is the one that
        does: it does not exist at all on macOS, where it raises the typed
        CapabilityUnsupported rather than typing a literal ampersand. On
        Windows -- which forms AltGr from Ctrl plus right Alt rather than
        as a key of its own -- `&(...)` presses both halves for you, so a
        recorded AltGr chord replays as the chord it was; reach for
        type_text() when the third-level *character* rather than the chord
        is what is wanted. `#` is the
        Super/Windows key -- Command on macOS -- on every backend; for the
        literal `Meta_L`/`Meta_R` keysyms, which a default XKB keymap puts
        on level 2 of *Alt* rather than on the OS key, use `{LMA}`/`{RMA}`.
        A name that is not an alias is passed to press_key as written, so
        an unabbreviated name works where the backend knows it:
        `{BackSpace}` in place of `{bac}`. The aliases are the portable
        spelling, and they are short -- `{SPC}`, not `{SPACE}`, which no
        backend but uinput resolves.

        This is the classic ASCII grammar, faithfully ported -- not a
        keymap-aware text-entry path. Use type_text for arbitrary or
        non-ASCII text.

        Two different failures, and which one you catch matters. A
        `ValueError` means the string itself is wrong: a character with no
        static key mapping (see GUIBackend.resolve_char_key), malformed
        `{}` syntax, or a `{}` name that is not a key at all. A
        `CapabilityUnsupported` means the string is fine and this *desktop*
        cannot serve it -- a real key with no keycode in the server's
        current keymap. `gui.send_keys("{Hiragana_Katakana}")` on an
        ordinary US layout is the second kind: X11 resolves the name to a
        genuine keysym and then finds no physical key bound to it. The
        contract named only `ValueError` before, so a caller following it
        with `except ValueError` saw an uncaught error for a condition that
        is about the keyboard rather than their own call.

        **Lineage.** Both this grammar and the implementation behind it are
        older than this package. `send_keys` descends from X11::GUITest's
        SendKeys, which took it from Win32::GuiTest, whose SendKeys was in
        turn a port of Delphi source code published by Al Williams in Dr.
        Dobb's Journal in 1997. Win32::GuiTest asks that the credit travel
        with the implementation; three ports later it still does.

        What changed on the way here is set out above and in quote_for_type
        -- the `#` prefix the original escaper omitted, a `)` releasing
        only what its own `(` added, and a failure the desktop causes being a
        different exception from a failure the string causes. The notation
        itself did not. One spelling family stayed the win32 backend's own,
        though: Win32::GuiTest's long key names (`{ENTER}`, `{BACKSPACE}`)
        are honored as second names there and nowhere else, so the
        three-letter abbreviations (`{ENT}`, `{BAC}`) are the spellings a
        string that has to run everywhere uses.
        """
        KeySender(self).send(keys)

    def press_tab(self, reverse: bool = False) -> None:
        """Press Tab (or Shift+Tab if `reverse`), advancing keyboard focus.

        Sugar over send_keys -- needs real key injection
        (Capability.KEY_EVENT), unlike focused()/Element.focus(), which
        only read or set AT-SPI state directly and need no injection
        permission.
        """
        self.send_keys("+({TAB})" if reverse else "{TAB}")

    # -- finding things ----------------------------------------------------

    def windows(self) -> list[Window]:
        """Return every open window.

        **Ordered bottom-to-top**, so the last entry is the topmost window
        and `windows()[-1]` is the one a user would say is in front. That
        convention is what find_window() and window_at() both resolve ties
        with; a caller doing its own filtering should take `[-1]`, not
        `[0]`. On X11 the order is `_NET_CLIENT_LIST_STACKING`'s.

        **Elsewhere on Linux only the last entry can be relied on.** Sway,
        Hyprland, COSMIC, niri, KDE through kdotool and the accessibility
        tree offer no stacking order here, so the *focused* window is moved
        to the end and the rest keep the order they arrived in. GNOME's list
        does come back in stacking order, given a Shell extension new enough
        to answer in it, and an older one gets the same focused-last
        treatment. That serves the tie-break, which reads only the last
        entry; with nothing focused, two same-titled windows are separated by
        neither stacking nor focus, and `app_id` or geometry is the filter to
        reach for. Each backend's own `windows()` says which it is.

        "Every window" is the window manager's own list, which is not the
        same as what the user can see: it includes windows parked
        off-screen, and a desktop's own panels and utility toplevels --
        confirmed live on Xfce, where xfce4-panel alone holds several
        same-titled toplevels, some of them off-screen. Filter with
        find_windows()/find_window(), and ask is_window_viewable() where
        "actually mapped and showing" is what matters.

        Titles are not identifiers and can drift after a window opens (see
        Window's docstring); `app_id` is the stable one where a backend
        fills it in.
        """
        return self.backend.windows()

    def find_windows(
        self,
        title: str | re.Pattern[str] | None = None,
        *,
        app_id: str | Sequence[str] | None = None,
        pid: int | None = None,
    ) -> list[Window]:
        """Every window matching `title`, `app_id` (exact), and/or `pid`.

        At least one of `title`/`app_id`/`pid` is required. Given several, a
        window must satisfy each. `title` takes a plain string (matched
        literally, as a **substring** -- see _title_pattern) or a compiled
        regex (matched with `.search()`). The regex half is the convention
        `elements`/`element` use for `name`/`description`; the plain-string
        half deliberately is not -- a name filter matches **exactly**, a
        title substring -- because a title is prose that accretes suffixes
        ("README.md - Editor") where an accessible name is an identifier. A
        title can also drift after its window opens (see Window's
        docstring). `app_id` is an exact
        match against one that should not drift, and may be several ids
        where the same window is named differently by each protocol
        (`app_id=("a", "b")`) -- the one case a single id cannot cover: see
        _app_id_match. It is empty on backends that never fill it (see
        Window.app_id), and nothing matches `app_id=""` on purpose, since
        that is "unset", not a real identifier; an empty sequence matches
        nothing for that reason.

        `pid` is the identifier to reach for when the window's title is not
        knowable up front -- the common case for a native macOS application,
        where a document-based app titles its window after the *document*
        ("Untitled"), not the application, so matching the app's name finds
        nothing (measured: TextEdit). `start_app` on a `.app` bundle returns
        an Application whose `.pid` is the real application's, exactly so it
        can be used here. Like `app_id`, it matches nothing on a backend
        that cannot fill `Window.pid` (COSMIC's is one), rather than
        everything.

        Raises ValueError unless at least one of `title`, `app_id` or `pid`
        is given: an unfiltered call would return every window, which is
        what `windows()` is for.
        """
        if title is None and app_id is None and pid is None:
            raise ValueError("find_windows needs title, app_id, or pid")
        pattern = _title_pattern(title) if title is not None else None
        return [
            w
            for w in self.backend.windows()
            if (pattern is None or pattern.search(w.title))
            and (app_id is None or _app_id_match(w.app_id, app_id))
            and (pid is None or w.pid == pid)
        ]

    def find_window(
        self,
        title: str | re.Pattern[str] | None = None,
        *,
        app_id: str | Sequence[str] | None = None,
        pid: int | None = None,
    ) -> Window:
        r"""The topmost window matching `title`, `app_id`, and/or `pid`.

        Raises WindowNotFound if nothing matches, so a script stops where the
        mistake is. See find_windows for how the filters combine, what
        `title` accepts, and when `pid` is the right one to reach for.

        Same "last of windows() wins" convention window_at() uses for hit-
        testing, not the first: windows() is ordered bottom-to-top by
        _NET_CLIENT_LIST_STACKING, and more than one window can legitimately
        share a title (confirmed live on Xfce -- xfce4-panel alone can hold
        several same-titled toplevels, including ones parked off-screen).
        Taking the first used to hand back whichever happened to sit at the
        bottom of that list, which was reliably the wrong, invisible one.

            # A plain string matches anywhere in the title.
            window = gui.find_window("Text Editor")

            # A compiled pattern is matched as a regex, for a title that
            # carries something that changes.
            window = gui.find_window(re.compile(r"^report\.txt - "))

            # An application id does not follow the open document, so
            # prefer it wherever the desktop reports one.
            window = gui.find_window(app_id="org.gnome.TextEditor")
        """
        found = self.find_windows(title, app_id=app_id, pid=pid)
        if not found:
            wanted = ", ".join(
                f"{k}={v!r}"
                for k, v in (("title", title), ("app_id", app_id), ("pid", pid))
                if v is not None
            )
            raise WindowNotFound(f"no window matching {wanted}")
        return found[-1]

    def window_element(
        self,
        title: str | re.Pattern[str],
        timeout: float = 0.0,
        interval: float = 0.1,
    ) -> Element:
        """The accessible Element for the window matching `title`.

        Scopes an element search to one window via `within=`:

            gui.element(
                role=Role.CHECK_BOX,
                name="Enable",
                within=gui.window_element("Preferences"),
            )

        `title` takes a plain string (matched literally, as a substring) or
        a compiled regex (matched with `.search()`) -- see find_windows.
        Distinct from find_window, which returns a Window -- the backend-
        agnostic handle used for geometry and placement, not element search.
        Raises WindowNotFound if nothing matches, matching find_window.

        It looks once. Pass `timeout` to keep looking for that many seconds,
        for a window that is still opening, or one that is about to change
        its title because of the click before this.

        A same-named decoration proxy is preferred against by process, where
        one can be identified. Found live on a real GNOME/Mutter desktop: an
        X11 client with no client-side decoration gets a second, shell-owned
        AT-SPI application (`mutter-x11-frames`) publishing its own `frame`
        carrying the *exact same title* as the real window -- chrome and a
        `Close` button, none of the application's own widgets. Name matching
        alone cannot tell the two apart, and `mutter-x11-frames` enumerated
        first, so this returned the decoration and every search scoped
        `within=` it found nothing. `find_window`, which answers from the
        window manager's own list rather than the accessible tree, does not
        see that proxy at all -- it is not a real toplevel -- so its `pid` is
        trustworthy where the name alone is not, and is used here to prefer
        an exact match when one is available. Falls back to the first name
        match if `find_window` cannot place the title (nothing wrong with a
        backend that fills no `pid`, or a title `find_windows` does not carry
        the same way an accessible name does) -- so a desktop with no such
        proxy, or a backend with no window list at all, sees no change.
        """
        found: list[Element] = []

        def look() -> bool:
            with contextlib.suppress(WindowNotFound):
                found.append(self._window_element(title))
            return bool(found)

        if timeout > 0:
            self.wait_until(look, timeout=timeout, interval=interval)
            if not found:
                raise WindowNotFound(
                    f"no window with a title matching {title!r} "
                    f"appeared within {timeout:g}s"
                )
            return found[0]
        return self._window_element(title)

    def _window_element(self, title: str | re.Pattern[str]) -> Element:
        """One look for `window_element`."""
        pattern = _title_pattern(title)
        pid = self._owning_pid(title)
        # The window's own element sits near the root on every backend -- a
        # top-level child of it on UI Automation, an application's direct child
        # on AT-SPI and macOS -- so those two levels are searched first. The
        # full search below walked the *whole* desktop once per window role:
        # measured on Windows 11, 4.24s for one call against a desktop with a
        # few applications open, paid again by every script step that scoped a
        # search with it. It is kept as the fallback, and still decides when a
        # known process has no window up there, so the decoration-proxy rule
        # below holds whichever path answers.
        shallow = self._pick_window(self._shallow_windows(pattern), pid)
        if shallow is not None and (pid is None or shallow[1]):
            return shallow[0]
        found = self._pick_window(
            (
                candidate
                for role in Role.WINDOW_ROLES
                for candidate in self.elements(role=role)
                if pattern.search(candidate.name or "")
            ),
            pid,
        )
        if found is not None:
            return found[0]
        if shallow is not None:
            return shallow[0]
        raise WindowNotFound(f"no window with a title matching {title!r}")

    @staticmethod
    def _pick_window(
        candidates: Iterable[Element], pid: int | None
    ) -> tuple[Element, bool] | None:
        """The candidate from process `pid`, else the first, and whether it matched.

        None when there are no candidates at all. The flag is what lets
        `window_element` tell "found the real window" from "found something
        with the right name" -- the second is not good enough while a
        search that could still find the first remains.
        """
        first: Element | None = None
        for candidate in candidates:
            if pid is not None and getattr(candidate, "pid", None) == pid:
                return candidate, True
            if first is None:
                first = candidate
        return (first, False) if first is not None else None

    def _shallow_windows(self, pattern: re.Pattern[str]) -> list[Element]:
        """Window-role elements matching `pattern`, from the tree's top two levels.

        In `Role.WINDOW_ROLES` order -- every `frame` before any `window`,
        before any `dialog` -- and in tree order within a role, which is the
        precedence the full search has always had: a title that a main window
        and one of its dialogs both contain names the main window.

        Empty where the tree cannot be walked from its root -- a backend
        without `root_element`, or one whose root refuses -- which leaves
        `window_element` to the full search, as it always had. A node that
        dies part-way through the walk is skipped, the same rule
        `_focus_scope` applies to the same hazard.
        """
        ranked: list[tuple[int, Element]] = []
        try:
            level = list(self.root_element().children)
        except Exception:  # noqa: BLE001 - any failure means "use the full search"
            return []
        for depth in (1, 2):
            below: list[Element] = []
            for node in level:
                try:
                    role = node.role
                    if role in Role.WINDOW_ROLES and pattern.search(node.name or ""):
                        ranked.append((Role.WINDOW_ROLES.index(role), node))
                    if depth == 1:
                        below.extend(node.children)
                except Exception:  # noqa: BLE001,S112 - a node that died mid-walk
                    continue
            level = below
        ranked.sort(key=lambda pair: pair[0])
        return [node for _, node in ranked]

    def _owning_pid(self, title: str | re.Pattern[str]) -> int | None:
        """The process of the real toplevel matching `title`, if `find_window` knows it.

        None on any failure -- no window manager list, no match, no pid filled
        in for the match found -- which is exactly when `window_element`
        should fall back to matching by name alone, as it always has. Checked
        explicitly rather than caught, because a backend with ELEMENT_TREE but
        not WINDOW_LIST raises CapabilityUnsupported from `find_window`, not
        WindowNotFound -- window_element must still work by name alone there.
        """
        if not self.supports(Capability.WINDOW_LIST):
            return None
        try:
            return self.find_window(title).pid
        except WindowNotFound:
            return None

    def _poll_until(
        self,
        producer: Callable[[], _T | None],
        timeout: float | None,
        interval: float,
        found: Callable[[_T | None], bool] = bool,
    ) -> _T | None:
        """Call `producer()` every `interval` seconds until it has an answer.

        The shape shared by every wait_* method below: each is either "poll
        for X and return it once found" (a window, an element, a pid) or
        "poll until X is true" (gone, closed) -- both are this same loop
        with a different producer and, for the second kind, a producer that
        returns a plain `True` sentinel rather than the thing itself.
        `timeout=None` waits indefinitely. Private: a caller wanting the
        matched value back, not just whether one arrived, has no public
        equivalent of this today -- wait_until only reports True/False.

        `found` decides what counts as an answer and defaults to plain
        truthiness, which is right for every producer that returns an
        object or None -- and for `wait_until`, whose predicate uses False
        to mean "not yet". A producer whose genuine answer can be falsy
        passes its own instead: `wait_for_process` does, because a pid of 0
        is a real match (Windows' System Idle Process, which
        `CreateToolhelp32Snapshot` enumerates like any other) that `bool`
        read as "nothing yet" -- so it polled out the whole timeout and
        reported None, indistinguishable from a process that never
        appeared.

        The sleep is clamped to whatever is left of the deadline, the way
        `_in_event_slices` clamps its own slice. Sleeping a full `interval`
        on the last pass overshot the caller's timeout by up to one
        interval: measured at a full 1.0s for `timeout=0.05,
        interval=1.0`, a twentyfold overrun of a bound every public
        `wait_*`/`expect_*` documents in seconds.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            value = producer()
            if found(value):
                return value
            if deadline is None:
                time.sleep(interval)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(interval, remaining))

    def _in_event_slices(
        self, attempt: Callable[[float], _T | None], timeout: float | None
    ) -> _T | None:
        """Run an event-driven wait in slices of at most `_EVENT_SLICE` seconds.

        An event subscription only sees what happens after it exists, and every
        event wait here checks the current state first and subscribes second.
        Whatever changes in between is in neither: a window that closes after
        `wait_window_close` found it open but before its subscription came up
        produced no close event the subscription could see, and with
        `timeout=None` the call then blocked for good -- the ordinary sequence
        of clicking Close and waiting for the window to go. Slicing bounds that
        gap at one slice: each `attempt` checks the state again before
        subscribing again, so a missed event costs at most a second rather than
        the whole wait, and an event that does arrive still ends the wait the
        moment it does. `attempt` gets the slice's length and returns the
        answer, or None to keep waiting; one attempt is always made, so
        `timeout=0` still asks once.

        An `attempt` that returns *early* is slept out for the rest of its
        slice rather than retried at once. Nothing promises an event stream
        lasts as long as it was given: `SwayCLI._stream` ends on its
        subprocess closing the socket, and a backend whose compositor
        restarts, or whose helper is killed, answers in microseconds. With
        `timeout=None` and no sleep here, that turned this loop into a spin
        -- a wait that looked like a hang while burning a core and
        re-subscribing thousands of times a second. The sleep is the slice's
        unused remainder, so a stream that really does run its slice is
        unaffected and the missed-event gap stays bounded at one slice.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None if deadline is None else deadline - time.monotonic()
            seconds = (
                _EVENT_SLICE
                if remaining is None
                else max(0.0, min(_EVENT_SLICE, remaining))
            )
            started = time.monotonic()
            found = attempt(seconds)
            if found:
                return found
            if deadline is not None and time.monotonic() >= deadline:
                return None
            unused = seconds - (time.monotonic() - started)
            if unused > 0:
                time.sleep(unused)

    def wait_for_window(
        self,
        title: str | re.Pattern[str] | None = None,
        timeout: float | None = None,
        interval: float = 0.5,
        *,
        app_id: str | Sequence[str] | None = None,
        pid: int | None = None,
    ) -> Window | None:
        """Block until a window matching `title`, `app_id`, and/or `pid`.

        See find_windows for how the filters combine, what `title` accepts,
        and when `pid` is the right one (a freshly `start_app`ed macOS
        application whose window title is the document's, not the app's);
        at least one filter is required.

        Delegates to the backend's own event-driven implementation where
        Capability.WINDOW_EVENTS is available and only `title` was asked for
        -- real notification, not polling. Those backends are `win32`, on
        Windows, and GNOME Shell, KWin, COSMIC, sway and niri on their
        desktops;
        macOS is not one of them, its AXObserver being a later phase, and
        neither is any X11 session. Everywhere else -- both of those, and any
        call that names `app_id` or `pid`, because the event-driven
        backends only ever learned to match a title -- this polls
        find_windows every `interval` seconds instead, so a script does not
        need to know which case it is in, or hand-roll the poll loop itself:
        checking for WINDOW_EVENTS and falling back to a fixed sleep was
        exactly the mistake examples/04_drive_an_editor.py made before this
        existed.

        `timeout` bounds the wait in seconds; None waits indefinitely.
        Returns the matched Window, or None if `timeout` elapses first --
        not WindowNotFound, since polling for something that may simply not
        exist *yet* is the expected outcome here, unlike find_window.

        A match is a window the window list carries, which under a reparenting
        window manager is not yet a window that is *there*: measured on Marco,
        this returns while `is_window_viewable` is still False and `geometry`
        still reads the pre-placement position, and a move issued in that gap
        is lost to the manager's own placement. Wait for
        `is_window_viewable(window)` before acting on a window whose position
        matters.
        """
        if title is None and app_id is None and pid is None:
            raise ValueError("wait_for_window needs title, app_id, or pid")
        if app_id is None and pid is None and self.supports(Capability.WINDOW_EVENTS):
            assert title is not None  # guarded above: the others are None here
            # Backends compile what they are given with `re.compile` (see e.g.
            # KWinEventsBackend.wait_for_window). A plain string goes over as
            # its escaped source, so a title containing regex metacharacters
            # matches the way find_windows matches it. A compiled pattern goes
            # over *as itself*: `re.compile` hands one back unchanged, flags
            # included, where its `.pattern` string would drop them -- found
            # live on Windows, where `re.compile("probe", re.I)` found the
            # window through find_windows and timed out here.
            pattern = _title_pattern(title)
            wanted = pattern if isinstance(title, re.Pattern) else pattern.pattern
            found = self._in_event_slices(
                lambda seconds: self.backend.wait_for_window(wanted, seconds), timeout
            )
            # The member that serves WINDOW_EVENTS is not always the one
            # later window-family calls (geometry, move_window, ...) get
            # routed to -- see CompositeBackend._normalize_window for the
            # live COSMIC+XWayland case this closes.
            return self.backend._normalize_window(found)

        def topmost_match() -> Window | None:
            """The last of the matching windows, which is the topmost one."""
            found = self.find_windows(title, app_id=app_id, pid=pid)
            return found[-1] if found else None

        return self._poll_until(topmost_match, timeout, interval)

    def expect_window(
        self,
        title: str | re.Pattern[str] | None = None,
        timeout: float | None = None,
        *,
        app_id: str | Sequence[str] | None = None,
        pid: int | None = None,
        interval: float = 0.5,
    ) -> Window:
        """wait_for_window, but raises WindowNotFound instead of returning None.

        The raising sibling wait_for_window deliberately lacks (see its
        docstring): a script that already knows the window it wants exist is
        an error, not a branch to handle, is the common case a generated
        replay is written against. See find_windows for how `title`/
        `app_id`/`pid` combine and what `title` accepts, and wait_for_window
        for `interval`.

        `timeout=None` is the default here, and it means **wait for as long
        as it takes**, not "use a default deadline" -- matching the `wait_*`
        family this wraps, and unlike the state-checking expectations
        (expect_text, expect_value, expect_checked, expect_enabled,
        expect_disabled, expect_showing), which default to five seconds. A
        window that never opens therefore hangs a run. Pass a timeout in any
        suite that must not.

        A lookup and nothing else. It does not raise, focus, resize or
        otherwise disturb the window it hands back -- focus_window() is for
        that, and is deliberately a separate call: an earlier version of
        this method activated every window it found, which is fine for an
        application window and actively destructive for a desktop or a
        menu. Binding the desktop while an application menu was open raised
        the desktop, dismissed the menu, and left the clicks that followed
        landing on nothing -- found live on MATE.
        """
        window = self.wait_for_window(
            title, timeout=timeout, interval=interval, app_id=app_id, pid=pid
        )
        if window is None:
            wanted = ", ".join(
                f"{k}={v!r}"
                for k, v in (("title", title), ("app_id", app_id), ("pid", pid))
                if v is not None
            )
            if timeout is not None:
                raise WindowNotFound(
                    f"no window matching {wanted} appeared within {timeout:g}s"
                )
            raise WindowNotFound(f"no window matching {wanted}")
        return window

    def focus_window(self, window: Window, attempts: int = 5) -> bool:
        """Give `window` focus and confirm it actually took, best-effort.

        Three things activate_window() on its own does not do: it waits for
        the window's geometry to stop changing first (a still-animating
        window can be clicked at a position it is about to leave), it asks
        more than once (a window manager can drop a single request outright,
        focus-stealing prevention being the usual reason), and it checks
        whether the request was honored rather than assuming. Seen live as
        typed text landing in the terminal a replay script was itself
        running in, because the window it had just found did not hold focus
        yet at that instant.

        Returns whether `window` ended up focused. Never raises on its own:
        a backend without WINDOW_GEOMETRY, WINDOW_ACTIVATE or WINDOW_STATE
        simply reports False, since not being able to ask is not a different
        answer from "it did not take".

        A True here is as good as `active_window()`, which is the thing it
        checks -- and on macOS that is necessary but not sufficient for
        keystrokes to arrive: a panel belonging to another process can take
        them while changing no window-manager focus, so this still reports
        True. See `active_window()` for the measured case and for what to
        check instead when input is vanishing.

        `attempts` bounds the retry, and the two ways an attempt can fail are
        treated differently. A `CapabilityUnsupported` means asking is
        impossible, so it reports False at once rather than paying for
        `attempts` identical refusals. Anything else is this attempt failing
        -- a dropped request, a window-manager call that hung into a
        `BackendCallTimeout` -- and the next attempt is made, which is what
        the parameter is for.
        """
        try:
            last = self.geometry(window)
            for _ in range(3):
                self.wait(0.1)
                current = self.geometry(window)
                if current == last:
                    break
                last = current
        except Exception:  # noqa: BLE001,S110 - best-effort; the failure is handled here, not propagated
            pass
        for attempt in range(attempts):
            try:
                self.activate_window(window)
                if self.wait_window_focus(window, timeout=0.1):
                    return True
            except CapabilityUnsupported:
                # Asking is impossible, so no number of attempts changes the
                # answer: report it once rather than paying for `attempts`
                # identical refusals. This is the case the capability test
                # below covers.
                return False
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                # Any other failure is *this attempt* failing rather than the
                # operation being unavailable -- a compositor that dropped
                # the request, a BackendCallTimeout from a window-manager
                # call that hung. Retrying those is exactly what `attempts`
                # is for, and returning False here defeated it: one
                # transient failure on the first pass abandoned the
                # remaining four, on the one call whose whole purpose is to
                # out-wait a window manager that grants focus late. The
                # pause is what makes the out-wait real: a refusal raises
                # immediately, and `attempts` back-to-back retries inside
                # the same millisecond would out-wait nothing. Only between
                # attempts -- after the last one there is nothing left to
                # out-wait.
                if attempt + 1 < attempts:
                    self.wait(0.1)
        return False

    def is_window_open(self, window: Window) -> bool:
        """Whether `window` is still in the window list.

        Asked of the list rather than of the handle, because a handle does
        not know it has died: reading geometry from a closed window raises
        from somewhere inside the backend -- "no window with id 106" is a
        real example -- rather than reporting cleanly that it is gone.
        """
        return any(w == window for w in self.windows())

    def refresh_window(self, window: Window) -> Window | None:
        """`window` as it is *now*, or None if it has closed.

        A `Window` is a snapshot: its title was true when it was taken, and
        the handle beneath it may since have gone. Both bite in practice --
        an editor renames itself as soon as it has content, and a handle
        held across a few seconds of work can address nothing at all -- so
        anything that keeps one across time should exchange it for a fresh
        one before using it, rather than assume.

        Returns a *different* object with the same identity, so
        `refresh_window(w) == w` while `refresh_window(w).title` may not
        match `w.title`. None means it is gone, which is the answer callers
        most often need and cannot get from the handle itself.
        """
        for current in self.windows():
            if current == window:
                return current
        return None

    def wait_window_close(
        self, window: Window, timeout: float | None = None, interval: float = 0.5
    ) -> bool:
        """Block until `window` (from find_window or wait_for_window) closes.

        Replaces X11::GUITest's WaitWindowClose. Compares by `window.handle`,
        which is stable for the backend that produced it (see the Window
        docstring), rather than by title -- two windows can share a title,
        and a title can change before the window actually closes.

        Uses the same event-driven-where-possible, poll-otherwise split as
        wait_for_window: with Capability.WINDOW_EVENTS, watches for a "close"
        event naming this window; otherwise polls windows() every `interval`
        seconds for its disappearance. `timeout` bounds the wait in seconds;
        None waits indefinitely. Returns True once closed, False if `timeout`
        elapses first while it is still open.
        """
        if not self.is_window_open(window):
            return True
        if self.supports(Capability.WINDOW_EVENTS):

            def closed_within(seconds: float) -> bool | None:
                """True on a close event for `window`, or if it is gone by now."""
                for event in self.backend.window_events(timeout=seconds):
                    if event.change == "close" and event.window == window:
                        return True
                return True if not self.is_window_open(window) else None

            return bool(self._in_event_slices(closed_within, timeout))

        def closed() -> bool | None:
            """True once the window is gone, None while it is still there."""
            return True if not self.is_window_open(window) else None

        return bool(self._poll_until(closed, timeout, interval))

    def wait_until(
        self,
        predicate: Callable[[], bool],
        timeout: float | None = None,
        interval: float = 0.5,
    ) -> bool:
        """Block until predicate() is truthy, or timeout elapses.

        The general-purpose polling primitive behind element state waits --
        "wait until this button is enabled" is
        `gui.wait_until(lambda: button.enabled)` rather than a hand-rolled
        sleep loop. Returns whether predicate() became truthy before
        timeout; never raises on timeout, matching
        wait_for_window/wait_window_close.
        """
        return bool(self._poll_until(predicate, timeout, interval))

    def wait_for_element(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern[str] | None = None,
        within: Element | None = None,
        timeout: float | None = None,
        interval: float = 0.5,
        *,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> Element | None:
        """Block until an element matching every given filter appears.

        Filters mean what elements()'s do.

        Poll-based only -- unlike wait_for_window, no backend currently
        offers element-level change events, so there is no event-driven
        branch here. Returns the first matching Element, or None on timeout
        -- not ElementNotFound, since polling for something that may simply
        not exist yet is the expected outcome, the same reasoning
        wait_for_window uses.
        """

        def first_match() -> Element | None:
            """The first element matching the filters, or None."""
            found = self.elements(
                role=role,
                name=name,
                within=within,
                enabled=enabled,
                visible=visible,
                description=description,
                predicate=predicate,
            )
            return found[0] if found else None

        return self._poll_until(first_match, timeout, interval)

    def wait_until_gone(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern[str] | None = None,
        within: Element | None = None,
        timeout: float | None = None,
        interval: float = 0.5,
        *,
        enabled: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> bool:
        """Block until no element matches every given filter, or timeout.

        Filters mean what elements()'s do. There is no `visible` one: a match
        that has stopped showing counts as gone, as below.

        Mirrors wait_window_close for elements -- waiting for a "Saving..."
        toast or a modal's spinner to disappear. Returns True once the
        element is gone, False if timeout elapses first while it is still
        present.

            # A progress label, a spinner, a toast.
            gui.wait_until_gone(name="Saving...", timeout=30)

            # Returns False rather than raising, so branch on it when the
            # thing outstaying its welcome is the failure you report.
            if not gui.wait_until_gone(name="Saving...", timeout=30):
                raise AssertionError("the save never finished")

        Matches a node that is still *present* but no longer *visible* as
        gone, not merely one that no longer exists -- a just-closed menu or
        popover can leave a stale node behind for a moment, `showing` False,
        before the toolkit actually removes it from the tree. Measured
        live: GTK4 under X11, closing a popover with Escape and asking
        immediately found the menu's own node still answering to
        `role="menu"`, un-showing, for long enough that a 2-second
        `wait_until_gone(role="menu")` had something to find on its first
        several polls. A caller watching a toast or a spinner disappear --
        the two examples right above -- means "is it gone from my screen",
        not "has every trace of its accessible representation finished
        being garbage-collected", and the second question is not even one
        most callers could usefully ask: a plain element, unlike a Window,
        carries nothing a caller could check it against later to confirm
        the specific node they mean is the one that is actually gone.

        Filtered by reading each match's own `.visible` rather than by
        asking the backend for an already-filtered list: `elements()`'s own
        `visible` keyword is exactly that, but passing it unconditionally
        here would mean passing a keyword no caller asked for into every
        backend's (and every test fake's) `find_elements`, which `elements`
        -- see its own docstring -- deliberately keeps from happening for a
        filter nobody requested. Reading `.visible` off each already-bound
        Element both avoids that and costs nothing extra on a backend that
        answers it for free alongside everything else `elements()` already
        read to build the Element in the first place. It also means "gone"
        here is whatever `Element.visible` means on the platform: on
        Windows (UIA) a row scrolled out of a long list is off-screen, and
        so counts as gone, where at-spi's `showing` state says the same
        and a Mac cannot tell.
        """

        def gone() -> bool | None:
            """True once nothing *visible* matches, None while something does."""
            found = self.elements(
                role=role,
                name=name,
                within=within,
                enabled=enabled,
                description=description,
                predicate=predicate,
            )
            still_here = []
            for element in found:
                try:
                    if element.visible:
                        still_here.append(element)
                except Exception:  # noqa: BLE001,S112 - skip an unreadable item and carry on
                    # A node that cannot even answer whether it is visible
                    # is not one a caller is waiting to see disappear.
                    # Treating the read failing as "gone" rather than
                    # letting it raise out of a polling loop matches how
                    # similar stale-node reads degrade everywhere else in
                    # this package.
                    continue
            return True if not still_here else None

        return bool(self._poll_until(gone, timeout, interval))

    def expect_element(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern[str] | None = None,
        within: Element | None = None,
        timeout: float | None = None,
        interval: float = 0.5,
        *,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> Element:
        """wait_for_element, but raises ElementNotFound instead of returning None.

        The raising sibling wait_for_element deliberately lacks, for the
        same reason expect_window exists next to wait_for_window: a script
        written against a specific recorded element treats its absence as
        the failure, not a branch to handle.
        Filters mean what elements()'s do.

        `timeout=None` is the default here, and it means **wait for as long
        as it takes**, not "use a default deadline". That is deliberate --
        it matches the `wait_*` family this wraps -- but it differs from the
        state-checking expectations (expect_text, expect_value,
        expect_checked, expect_enabled, expect_disabled, expect_showing),
        which default to five seconds. So an element that never appears
        hangs a run here, where a value that never settles fails in five
        seconds. Pass a timeout in any suite that must not hang.
        """
        element = self.wait_for_element(
            role=role,
            name=name,
            within=within,
            timeout=timeout,
            interval=interval,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )
        if element is not None:
            return element
        wanted = self._locator_text(
            role=role,
            name=name,
            within=within,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )
        if timeout is not None:
            raise ElementNotFound(
                f"no element with {wanted} appeared within {timeout:g}s"
            )
        raise ElementNotFound(f"no element with {wanted}")

    @staticmethod
    def _locator_text(
        role: object = None,
        name: object = None,
        within: Element | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: object = None,
        predicate: object = None,
    ) -> str:
        """How a failed lookup names what it was looking for.

        Every filter the caller passed, not just `role` and `name`. Those two
        were the only ones reported, which made three common misses
        unreadable and one of them actively misleading:

        - a `predicate=`, `description=` or `visible=`-only lookup produced
          the literal dangling string "no element with ", because neither of
          the two named parts was present. `predicate` is the documented
          escape hatch and `description` is what `base.py` calls "the second
          thing a locator should try" when a name is empty, so both are
          reached precisely when a reader most needs the message.
        - a state filter was invisible, so `element(role="check box",
          name="Enable", enabled=True)` against a present-but-disabled box
          reported "no element with role='check box', name='Enable'" -- "it
          isn't there" about something that is there and disabled, which
          sends the reader to `pyguitest inspect` hunting a naming problem
          they do not have.

        `within` is described rather than repr'd, and its own role and name
        are read defensively: this runs on a failure path, where the element
        a caller scoped to may itself be gone.
        """
        # `is not None`, not truthiness: `_build_predicate` filters on
        # `name is not None`, so `element(name="")` is a search for a node
        # whose name is exactly empty -- a real filter, and one a reader is
        # most likely to have reached by accident, from a variable that came
        # back empty. Reported by truthiness it vanished and the message read
        # "no element with no filters given", which describes a different
        # call. `role=()` is the same shape: an empty sequence of spellings
        # matches nothing, where `role=None` matches any.
        parts = [
            f"role={role!r}" if role is not None else "",
            f"name={name!r}" if name is not None else "",
            f"description={description!r}" if description is not None else "",
            f"enabled={enabled!r}" if enabled is not None else "",
            f"visible={visible!r}" if visible is not None else "",
            "predicate=<given>" if predicate is not None else "",
        ]
        if within is not None:
            scope = ""
            with contextlib.suppress(Exception):
                role_text = within.role
                name_text = within.name
                scope = f" {role_text!r}" + (f" {name_text!r}" if name_text else "")
            parts.append(f"within=<element{scope}>")
        wanted = ", ".join(part for part in parts if part)
        # Never the dangling "no element with ": a lookup with no filters at
        # all asked for anything and found nothing, and should say so.
        return wanted or "no filters given"

    @staticmethod
    def _expect_label(role: str | None, name: str | None) -> str:
        """How an expect_* failure names the element it was looking for.

        The `name` when the call gave one; otherwise the role, so a
        role-only call reads "expected the 'push button' element ..."
        rather than the misleading "expected None ..." that interpolating
        `name!r` unconditionally produced.
        """
        if name is not None:
            return repr(name)
        if role is not None:
            return f"the {role!r} element"
        return "the element"

    @staticmethod
    def _was_renamed(element: Element, name: str | None) -> bool:
        """Whether an element found by `name` is on screen under another one.

        A control can change its name in reaching the state being waited for:
        a GTK or Qt label is named after its text, and a Play button turns
        into Pause. Told from a destroyed one by its name, because neither
        `visible` nor `enabled` settles it everywhere -- Windows and macOS
        answer True for both when the read fails. Measured on GTK 3, GTK 4,
        Qt 6.4 and 6.12: a renamed widget answers its new name, a destroyed
        one an empty name or an error.
        """
        if name is None:
            return False
        try:
            now = element.name
            return bool(now) and not matches_text(now, name) and element.visible
        except (BackendCallTimeout, ElementGone):
            raise
        except Exception:  # noqa: BLE001 - dogtail raises on a destroyed widget
            return False

    def _settle(
        self,
        read: Callable[[Element], _T],
        accept: Callable[[_T], bool],
        *,
        role: str | None,
        name: str | None,
        within: Element | None,
        timeout: float,
    ) -> tuple[bool, _T | None]:
        """Poll one property of the element a locator names until accepted.

        Returns whether `accept` took a reading, and the last reading made --
        the caller's failure message reports that one, because reading once
        more after the deadline can name the very value that was wanted.
        `ElementNotFound` covers both an element that never appeared and one
        that left the tree and did not come back.

        Locates again on every poll after the first rather than re-reading
        one wrapper, because a wrapper outlives its widget without saying
        so: measured on GTK 3 and GTK 4 (at-spi2 2.62), a widget its
        application had destroyed and rebuilt went on answering `checked`
        False, `enabled` False and `text` None, so waiting for "unchecked"
        or "disabled" passed on a control that no longer existed. The first
        poll reads the element the lookup just returned, so a state that is
        already right costs no second search. Nor is the wrapper given up
        when a search finds nothing because the widget changed its name; see
        `_was_renamed`.
        """
        element = self.expect_element(
            role=role, name=name, within=within, timeout=timeout
        )
        first = present = True
        seen: _T | None = None

        def settled() -> bool:
            nonlocal element, first, present, seen
            if not first:
                matching = self.elements(role=role, name=name, within=within)
                if matching:
                    element = matching[0]
                present = bool(matching) or self._was_renamed(element, name)
                if not present:
                    return False
            first = False
            reading = seen = read(element)
            return accept(reading)

        if self.wait_until(settled, timeout=timeout):
            return True, seen
        if not present:
            wanted = self._locator_text(role=role, name=name, within=within)
            raise ElementNotFound(
                f"the element with {wanted} left the tree while its state was "
                f"being waited on, and none was there when the {timeout:g}s ran out"
            )
        return False, seen

    def expect_text(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        equals: str,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named element reads `equals`.

        Re-read until `timeout` rather than checked once: a check made
        right after the action it verifies would otherwise race the
        application, which has not necessarily finished redrawing by the
        time the click returns.

        `timeout` is spent twice over in the worst case -- once waiting for
        the element to exist, where its absence raises `ElementNotFound`,
        and again waiting for the text to match, where a mismatch raises
        `AssertionError` naming both sides.

        The element is looked up again on every poll, so an application that
        answers the action by destroying the widget and building a new one
        is judged by the new one. A widget that only changes its name, as a
        label does when its text changes, is still followed. If nothing
        matches when the wait ends, that is `ElementNotFound` again rather
        than a verdict on a widget that is no longer there. The same holds
        for every expect_* in this family.

            gui.button("Save").click()
            gui.expect_text(name="Status", equals="Saved", timeout=10)

            # Scope it when more than one window can hold that name.
            gui.expect_text(
                name="Status",
                equals="Saved",
                within=gui.window_element("Editor"),
            )
        """
        settled, seen = self._settle(
            lambda element: element.text,
            lambda text: text == equals,
            role=role,
            name=name,
            within=within,
            timeout=timeout,
        )
        if settled:
            return
        raise AssertionError(
            f"expected {self._expect_label(role, name)} to read {equals!r}, "
            f"but it reads {seen!r}"
        )

    def expect_checked(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        checked: bool,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named checkbox, radio button or toggle is `checked`.

        Two waits, not one: `expect_element` first, which raises
        `ElementNotFound` if the control never appears, then the state is
        re-read until the deadline. So "no such control" and "the wrong
        state" are different exceptions, and the worst case is twice
        `timeout` rather than once.

        `Element.checkable` is the guard for a widget you do not know, and
        what it rules out is a control that is not a check, radio or toggle at
        all; a role-checkable widget whose toolkit still publishes no state
        passes that guard and reaches the timeout above.

        **Whether "it did not say" can be told apart from "it said no"
        depends on the platform, and on Linux it cannot.** On Windows an
        element with no Toggle pattern, and on macOS one publishing neither
        `kAXValueAttribute` nor a menu-item mark, report `Element.checked` as
        None -- which equals neither True nor False, so `checked=False` fails
        there rather than passing by accident, and reading `checked` for None
        is the narrower test. On AT-SPI there is no such signal: dogtail's
        `Node.checked` reads the state set, so it answers a real bool for
        every element and a toolkit that never publishes CHECKED is
        indistinguishable from one reporting "unchecked". `expect_checked(...,
        checked=False)` on Linux can therefore pass without the toolkit having
        reported checked state at all. Where that distinction matters, assert
        the *transition* -- read `checked`, click, and expect the opposite --
        which no amount of silence can satisfy.

            gui.checkbox("Read only").click()
            gui.expect_checked(name="Read only", checked=True)

            # Guard a widget you do not know. Note this answers "is this the
            # kind of control that has a checked state", which is the useful
            # question here -- not "does this toolkit publish one". GTK 3
            # publishes no CHECKABLE state for any of its check boxes, so
            # `checkable` falls back to the role; see its own docstring.
            if gui.checkbox("Read only").checkable:
                gui.expect_checked(name="Read only", checked=True)
        """
        settled, state = self._settle(
            lambda element: element.checked,
            lambda state: state == checked,
            role=role,
            name=name,
            within=within,
            timeout=timeout,
        )
        if settled:
            return
        wanted = "checked" if checked else "unchecked"
        if state is None:
            # None is the "the toolkit published no checked state" value this
            # method's own docstring describes for Windows/macOS. Collapsing it
            # to "unchecked" made the message read "expected X to be unchecked,
            # but it is unchecked" -- both sides identical, hiding that the real
            # state is unknown, not False.
            actual = "in an unknown checked state (the toolkit publishes none)"
        else:
            actual = "checked" if state else "unchecked"
        raise AssertionError(
            f"expected {self._expect_label(role, name)} to be {wanted}, "
            f"but it is {actual}"
        )

    def expect_showing(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named element is present and visible.

        Two waits, as in `expect_checked`: `expect_element` raises
        `ElementNotFound` where the control never appears, and only then is
        `Element.visible` re-read until the deadline, raising
        `AssertionError`. The worst case is twice `timeout`.

        `Element.visible` means something slightly different on each
        platform, and on Windows and macOS it answers True rather than admit
        it could not tell -- its own docstring has the three definitions and
        says which backend is lenient. So a pass here is weaker evidence on
        those two than it looks; where it matters, the stronger check is that
        the action the element exists for actually worked.
        """
        settled, _ = self._settle(
            lambda element: element.visible,
            bool,
            role=role,
            name=name,
            within=within,
            timeout=timeout,
        )
        if settled:
            return
        raise AssertionError(
            f"expected {self._expect_label(role, name)} to be showing, "
            "but it is not visible"
        )

    def expect_enabled(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        enabled: bool = True,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named element's enabled state is `enabled`.

        The commonest synchronisation a GUI test has -- a Save button that
        enables only once the form validates, a field greyed out while a
        request is in flight. Hand-rolled it is `wait_until(lambda:
        gui.button("Save").enabled)`, which loses the two-phase
        ElementNotFound-then-AssertionError diagnostics this family gives.

        Two waits, as in `expect_checked`: `expect_element` raises
        `ElementNotFound` where the control never appears, then
        `Element.enabled` is re-read until the deadline, raising
        `AssertionError`. The worst case is twice `timeout`.

        `Element.enabled` answers True wherever the toolkit will not say (see
        its own docstring), so a pass is weaker evidence on Windows and macOS
        than on Linux; `enabled=False` is the stronger direction there, since
        a real "disabled" is the one a lenient backend does not invent.

            gui.text_field("Amount").set_text("100")
            gui.expect_enabled(name="Save")

            gui.expect_enabled(name="Save", enabled=False)  # greyed out
        """
        settled, seen = self._settle(
            lambda element: element.enabled,
            lambda state: state == enabled,
            role=role,
            name=name,
            within=within,
            timeout=timeout,
        )
        if settled:
            return
        wanted = "enabled" if enabled else "disabled"
        actual = "enabled" if seen else "disabled"
        raise AssertionError(
            f"expected {self._expect_label(role, name)} to be {wanted}, "
            f"but it is {actual}"
        )

    def expect_disabled(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named element is disabled (greyed out).

        The readable spelling of `expect_enabled(..., enabled=False)`; see
        there for the two-phase waiting and the platform-leniency note.
        """
        self.expect_enabled(
            role=role, name=name, enabled=False, timeout=timeout, within=within
        )

    def expect_value(
        self,
        role: str | None = None,
        name: str | None = None,
        *,
        equals: float,
        timeout: float = 5.0,
        within: Element | None = None,
    ) -> None:
        """Fail unless the named slider, spinner or progress bar reads `equals`.

        The numeric counterpart of `expect_text`: `Element.value` is a float
        where the control publishes one and None where it does not. Compared
        exactly, as `expect_text` compares text -- a caller wanting tolerance
        uses `wait_until` with its own `abs(...) < eps`.

        Two waits, as in `expect_checked`: `expect_element` raises
        `ElementNotFound` where the control never appears, then the value is
        re-read until the deadline, raising `AssertionError`. A control that
        publishes no value at all reads None, which matches no `equals`, so it
        fails rather than passing by accident.

            gui.button("Start").click()
            gui.expect_value(role=Role.PROGRESS_BAR, name="Copying", equals=100.0)
        """
        settled, seen = self._settle(
            lambda element: element.value,
            lambda value: value == equals,
            role=role,
            name=name,
            within=within,
            timeout=timeout,
        )
        if settled:
            return
        raise AssertionError(
            f"expected {self._expect_label(role, name)} to have value {equals!r}, "
            f"but it reads {seen!r}"
        )

    def wait_for_file(
        self, path: str, timeout: float | None = None, interval: float = 0.5
    ) -> bool:
        """Block until `path` exists, or timeout. Returns whether it appeared.

        For a process under test writing output somewhere -- an export, a
        log file -- rather than polling os.path.exists in a hand-rolled loop.
        """
        return bool(self._poll_until(lambda: os.path.exists(path), timeout, interval))

    def wait_for_process(
        self,
        name: str | re.Pattern[str],
        timeout: float | None = None,
        interval: float = 0.5,
    ) -> int | None:
        r"""Block until a process matching `name` is running, or timeout.

        `name` is `.search()`ed against the full command line, the same way
        Session.find_window matches window titles. Returns the matched
        process's pid, or None on timeout. This process, and the ones that
        started it, never match: `python test_editor.py` names the editor too.

        Reads /proc where it is available and `ps axo pid= -o args= -ww`
        otherwise, so this works on FreeBSD (no /proc unless linprocfs is
        mounted) and inside a container that hides it. Raises
        PyGUITestError if neither route works, rather than reporting an
        empty process table -- which would look exactly like "your process
        is not running".

        **On Windows the match is against the executable's filename alone** --
        `"notepad.exe"`, never `"C:\...\notepad.exe /A file.txt"`. Windows
        keeps no command line anywhere `CreateToolhelp32Snapshot` can reach,
        and the one API that has it (WMI) costs a subprocess of around a
        second on every poll. So a pattern naming the program works
        (`wait_for_process("notepad")`), and a pattern that depends on an
        argument matches nothing and times out rather than raising -- most
        often a script behind its interpreter, where `"manage.py"` finds
        nothing and `"python"` finds every Python on the machine.

        Nothing else about pids is narrower on Windows, and two routes avoid
        matching a name at all: `start_app(...).pid` where this session started
        the program, and `Window.pid` -- which `win32` fills in from
        `GetWindowThreadProcessId` -- where it did not. Both feed
        `wait_for_idle` directly, and the second identifies the process behind
        the window actually being driven rather than the first one sharing its
        name.

            # Returns the pid, or None on timeout.
            pid = gui.wait_for_process("gedit", timeout=30)
            if pid is None:
                raise RuntimeError("the editor never started")

            # Prefer the pid you already have whenever you launched it
            # yourself -- this call matches on a name, which can match
            # somebody else's process.
            pid = gui.start_app(["gedit"]).pid
        """
        # _title_pattern, not a bare re.compile: a plain string must match
        # itself literally, as the docstring promises ("the same way
        # Session.find_window matches window titles"). Compiled raw,
        # wait_for_process("notepad++") raised re.error('multiple repeat')
        # instead of waiting, and "run (dev).sh" read `(dev)` as a capture
        # group -- matching a command line that does not exist and timing
        # out on the one that does. A compiled re.Pattern is still used
        # as-is, for callers who want real regex power.
        pattern = _title_pattern(name)
        lineage = _own_lineage()

        def first_match() -> int | None:
            """The pid of the first process whose command line matches."""
            for pid, cmdline in _process_table().items():
                if pid not in lineage and pattern.search(cmdline):
                    return pid
            return None

        # `is not None`, not truthiness: pid 0 is a real process on Windows
        # -- the System Idle Process, which CreateToolhelp32Snapshot
        # enumerates like any other -- and reading it as "nothing yet" made
        # a match that was there on every single poll time out and report
        # None.
        return self._poll_until(
            first_match, timeout, interval, found=lambda pid: pid is not None
        )

    def wait_for_idle(
        self,
        pid: int,
        timeout: float | None = None,
        interval: float = 0.2,
        samples: int = 3,
        cpu_threshold: float = 0.01,
    ) -> bool:
        """Block until `pid` looks CPU-idle, or timeout.

        "Idle" means its CPU usage stayed under `cpu_threshold` (a fraction
        of one core) across `samples` consecutive polls -- CPU-idle, not
        "the UI stopped changing"; no backend here has an event stream to
        watch for the latter (see docs/developers/wayland-audit.md for what
        Wayland actually exposes). Useful after e.g. clicking "Export" and waiting
        for the exporting process to stop working before checking its
        output. A pid that has already exited counts as idle immediately --
        but a pid whose CPU time cannot be *read* raises rather than
        counting as idle, which is the distinction this used to get wrong:
        with /proc unreadable it reported a process pinned at 100% as idle,
        so a test that should have failed passed instead.

        Where there is no readable /proc -- FreeBSD without linprocfs, or a
        container with hidepid=2 -- CPU time comes from `ps`, whose
        resolution varies (whole seconds on procps, centiseconds on
        FreeBSD). If it is coarser than `interval` -- so coarse that a
        process using a whole core would still read as idle -- this raises
        rather than answering badly. On Windows, CPU time comes from
        `GetProcessTimes` instead, at a resolution neither of those platforms
        can match.

        Note the resolution also sets a floor under `cpu_threshold`: the
        smallest load that can be distinguished is resolution/interval of a
        core, which with /proc's 0.01s tick and the default 0.2s interval is
        5%, not the 1% the default threshold names. Loads under that floor
        read as idle. Raise `interval` to lower it.

            # Wait for the process to stop burning CPU -- useful after an
            # import or a render, where the work is not announced by any
            # widget appearing.
            gui.wait_for_idle(app.pid, timeout=60)

            # Idle is not "finished": confirm the visible outcome as well.
            gui.wait_for_idle(app.pid, timeout=60)
            gui.expect_text(name="Status", equals="Ready", timeout=10)

        Raises PyGUITestError where this platform's clock resolution is
        coarser than `interval`, since idleness could not be measured.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        reading = _process_cpu_seconds(pid)
        if reading is None:
            return True
        previous, resolution = reading
        # Refuse only what cannot be answered at all. A process using one
        # whole core accumulates `interval` seconds of CPU per sample, so if
        # the clock is coarser than that, *nothing* can ever register as
        # busy and every process reads idle -- which is precisely the defect
        # this method was fixed for, reintroduced one layer down. `ps` on
        # procps reports whole seconds, so it hits this against the 0.2s
        # default; /proc's centisecond ticks do not.
        #
        # Deliberately not a check against `cpu_threshold`: the smallest
        # load that can be *distinguished* is resolution/interval of a core,
        # which on /proc's 0.01s tick is 5% at the default interval rather
        # than the 1% the default threshold names. That floor has always
        # been there, it is documented above, and turning it into an error
        # would refuse the configuration this has shipped with.
        if resolution > interval:
            raise PyGUITestError(
                f"cannot measure idleness for {pid} here: CPU time is "
                f"reported to the nearest {resolution:g}s, which is coarser "
                f"than the {interval:g}s sampling interval -- a process "
                "using a whole core would still read as idle. Raise "
                f"interval to at least {resolution:g}s, or run where /proc "
                "is readable."
            )
        streak = 0
        while True:
            if deadline is not None and deadline - time.monotonic() < interval:
                # No room left for one full sampling window. Sleeping the
                # whole interval anyway overshot the documented timeout by
                # up to one interval -- the same twentyfold overrun
                # `_poll_until`'s docstring records fixing (timeout=0.05
                # against interval=1.0 returned after ~1s). Unlike that
                # loop's clamped sleep, a *truncated* window is no use
                # here: the delta below divides by `interval`, so a short
                # last sample under-reads a busy process as idle. The
                # bound holds; the sample that cannot fit is given up.
                return False
            time.sleep(interval)
            reading = _process_cpu_seconds(pid)
            if reading is None:
                return True
            current, _ = reading
            idle_now = (current - previous) / interval <= cpu_threshold
            streak = streak + 1 if idle_now else 0
            previous = current
            if streak >= samples:
                return True

    # -- capture -----------------------------------------------------------

    def screenshot(
        self,
        path: str | None = None,
        window: Window | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> str:
        """Write a screenshot and return the path it was written to.

        With no arguments, captures the whole desktop to a temporary file.
        `window` captures one window; `region` captures an `(x, y, width,
        height)` rectangle in screen coordinates. The two are mutually
        exclusive -- a region is already screen-absolute, so pairing it with
        a window could only mean one of two different things.

        How a window is captured depends on what the session offers, and
        the difference is visible in the image. A backend declaring
        Capability.WINDOW_CAPTURE (X11, GNOME Shell, COSMIC, Windows and
        macOS today -- `gui.supports(Capability.WINDOW_CAPTURE)` is the
        live answer) reads the window's own pixels, so anything stacked on top of
        it is absent, and a window hanging off the edge of the desktop comes
        back whole. Everywhere else the window's rectangle is looked up
        through WINDOW_GEOMETRY and cut out of a full-screen shot, which does
        include whatever is covering it and does clip what is offscreen. Both
        are honest screenshots of a window; only one is a screenshot of *just*
        that window.

        **On a scaled Wayland session the image is bigger than the rectangle
        asked for.** `region` is in the coordinate space `geometry()` and
        `screens()` answer in, which there is the compositor's logical unit,
        while the pixels behind it are physical -- so `region=(x, y, 100,
        80)` on a 200% output returns a 200x160 image. Measured on COSMIC at
        200%: every one of those pixels is one the framebuffer actually
        holds for that rectangle, which is the honest answer rather than a
        resample down to the logical size. The content is the rectangle you
        asked for; only the pixel count is larger.

        The factor is **not** `screens()[0].scale`, which answers a
        different quantity per platform (see `backends.base.Screen.scale`):
        it is the one the capture derives by comparing the image it got
        against the logical desktop, `backends.capture.capture_scale`. The
        two coincide on the Wayland members, where the compositor's own
        factor is what it lays windows out by, and they do not elsewhere --
        the measured Macs report `scale` 0.75 while capturing 1:1, and `x11`
        leaves the field at 1.0 however the desktop is scaled. So a caller
        must not read `scale != 1` as "expect a bigger image": ask the
        image's own size. Only the two rescaled Wayland boxes in
        docs/validation.md -- KWin at 150%, COSMIC at 200% -- are affected
        at all; every other box in the fleet captures 1:1.

            # The whole desktop, to a path it returns.
            path = gui.screenshot("artifacts/state.png")

            # One window, and an (x, y, width, height) rectangle in screen
            # coordinates.
            gui.screenshot("artifacts/editor.png", window=window)
            gui.screenshot("artifacts/toolbar.png", region=(0, 0, 1920, 96))
        """
        return self.backend.capture(window=window, path=path, region=region)

    def capture_on_failure(
        self,
        directory: str | None = None,
        name: str | None = None,
        window: Window | None = None,
    ) -> _CaptureOnFailure:
        """Capture a failure bundle if the wrapped block raises.

        A GUI test that fails tells you an assertion did not hold; a
        screenshot, the accessible tree, the active window, and whatever had
        keyboard focus at that moment usually tell you the whole diagnosis.
        Capturing it after the fact is too late -- by then the app has been
        torn down -- so it has to happen while the exception is still
        propagating:

            with gui.capture_on_failure("artifacts"):
                gui.button("Save").click()
                assert gui.element(name="Saved")

        Each artifact is attached to the exception under its own name --
        `screenshot`, `accessibility_tree`, `active_window`,
        `focused_element` -- as a file path, or `None` if it could not be
        captured. The exception is re-raised untouched either way, so a test
        runner reports the original failure and the files are there to look
        at. Nothing is captured on success.

        Each artifact is attempted independently, and a failing one never
        replaces the failure it was trying to document, nor blocks the
        others: a desktop with no AT-SPI still gets a screenshot; a session
        with no capture backend still gets the tree. Whatever goes wrong for
        one artifact is recorded on the exception as `<name>_error` and
        swallowed -- the original exception is what the caller needs to see.

        `directory` defaults to $PYGUITEST_SCREENSHOT_DIR, then the
        system temporary directory. `name` is the artifact filenames' stem
        -- in its absence the exception class's own name is used, so
        bundles from two different assertions in one test land as e.g.
        `AssertionError-...` twice, indistinguishable; name the block when
        a test has more than one. `window` narrows the screenshot the same
        way it does for :meth:`screenshot`; the other artifacts are never
        window-scoped.
        """
        return _CaptureOnFailure(self, directory, name, window)

    def locate_image(
        self,
        template_path: str,
        within: Window | None = None,
        threshold: float | None = None,
        metric: str = "RMSE",
    ) -> ImageMatch:
        """Find `template_path` on screen, restricted to `within` if given.

        Captures the whole desktop and, with `within`, restricts the search
        to that window's rectangle, looked up via WINDOW_GEOMETRY. Either way
        the match's (x, y, width, height) comes back in screen coordinates --
        callers never add a window's offset back on. That takes two
        corrections the image itself does not carry: where the capture
        starts, which on Windows is the virtual desktop's corner (negative
        where a monitor sits left of or above the primary); and its scale,
        which on a Retina display is two device pixels per point. The origin
        comes from `GUIBackend.desktop_region`, and the scale from the
        captured image's own size against that rectangle. A backend with no
        answer keeps image pixel (0, 0) as screen (0, 0) at one pixel per
        unit, which is right on any single-monitor, non-HiDPI desktop.

        **A scaled Wayland session is where that assumption used to
        break**: a whole-desktop capture on a scaled compositor really is
        `scale` device pixels per logical unit, so a match came back off by
        exactly that factor and a `within=` search cropped its haystack to a
        logical rectangle read as image pixels. Every backend that reports
        screens now answers `desktop_region` instead — `gnomeshell` and
        `cosmic` from 0.36.1, then `kscreen` (KWin), `sway`, `hyprland` and
        `niri` — so the ratio is derived rather than assumed on each. `x11`
        keeps the default by design: an X root starts at (0, 0) and X11 has
        no scale, which is what that default already says.
        `screenshot(region=...)` was never affected, deriving its scale from
        the image against the logical desktop instead.

        The whole desktop is captured even for `within`, rather than only the
        window's rectangle: a capture tool handed a rectangle hanging off the
        screen may refuse it or quietly return less, and a smaller image than
        asked for would read as a different scale. Searching costs the same
        either way, since the search is cropped to the window first.

        Raises ImageNotFound if no match clears `threshold`. With no
        `threshold`, the single best match is always returned, however poor.

        The search compares color: alpha is not part of a match, so a
        template's transparency -- or the alpha channel a capture carries,
        which every macOS one does -- cannot turn an identical template into a
        miss.

        Worth knowing what a search costs, since that is what makes `within`
        worth passing. Matching runs at 20-40us per pixel of haystack on an
        ImageMagick build with no FFT delegate, which is the slow path and
        the one a Windows install gives you: a full-screen search takes the
        better part of a minute on a 1080p desktop and several on a 4K one.
        The same search inside one window is usually a second or two, and it
        cannot match the same control in a different window.

            # Scope the search to a window whenever you can: it is the
            # difference between a second and most of a minute, and it
            # cannot match the same control in somebody else's window.
            match = gui.locate_image("templates/save.png", within=window)
            gui.move_mouse(match.x + match.width // 2, match.y + match.height // 2)
            gui.click()

            # With no threshold the best match always comes back, however
            # poor. Set one to make a changed theme raise instead.
            gui.locate_image("templates/save.png", within=window, threshold=0.05)
        """
        desktop = self._desktop_region()
        haystack = self.backend.capture()
        try:
            frame = _Frame.of(desktop, _png_size(haystack))
            region = None
            if within is not None:
                region = frame.to_image(self.backend.geometry(within))
                if region is None:
                    raise ImageNotFound(
                        f"{template_path!r} not found on screen: {within!r} "
                        "covers no part of the captured desktop"
                    )
            match = self.backend.locate(
                haystack,
                template_path,
                region=region,
                metric=metric,
                threshold=threshold,
            )
        finally:
            if os.path.exists(haystack):
                os.unlink(haystack)
        if match is None:
            raise ImageNotFound(
                f"{template_path!r} not found on screen"
                + (f" within {within!r}" if within is not None else "")
            )
        return frame.to_screen(match)

    def _desktop_region(self) -> tuple[int, int, int, int] | None:
        """The screen rectangle a whole-desktop capture covers, if known.

        See `GUIBackend.desktop_region`. None -- a backend with no answer, or a
        composite whose SCREEN_INFO member does not implement it -- keeps the
        old reading, image pixel (0, 0) as screen (0, 0) at scale 1, which is
        right on every single-monitor, non-HiDPI desktop. Guarded by
        `supports()` rather than only attempted, so the API docs read
        SCREEN_INFO as the refinement it is rather than a requirement.
        """
        if not self.supports(Capability.SCREEN_INFO):
            return None
        try:
            return self.backend.desktop_region()
        except (CapabilityUnsupported, NotImplementedError):
            return None

    def _bind(self, element: Element) -> Element:
        """Give `element` a way back to this session, where it wants one.

        `Element.double_click` has to reach the pointer, and so does the
        fallback `Element.click` takes where a widget publishes no accessible
        action at all; the pointer belongs to the session rather than to any
        element or backend -- an AT-SPI element is a locator and nothing else.
        So every element handed out here carries a reference back to this
        session, and elements made while walking the tree inherit it from the
        one they came from, which is what keeps `gui.root_element().child(...)`
        able to double_click.

        Offered rather than assigned: an element type with no room for the
        reference keeps working for everything but double_click and click's
        fallback, which both say so themselves, instead of this raising for a
        backend that never asked for any of it.
        """
        binder = getattr(element, "_bind_session", None)
        if binder is not None:
            binder(self)
        return element

    def elements(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern[str] | None = None,
        within: Element | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> list[Element]:
        """Return every accessible element matching every given filter.

        `name`/`description` take a plain string (**exact** match) or a
        compiled regex, matched with `.search()`. Only the regex half is
        shared with find_window's titles: a plain-string *title* matches as
        a substring there, where a plain-string name here must match
        exactly -- a name is an identifier, a title is prose that accretes
        suffixes; see find_windows for the other side of the same note.
        For substring semantics on a name, pass the regex
        (`name=re.compile(re.escape("Sav"))`):

            gui.elements(role=Role.PUSH_BUTTON, enabled=True)
            gui.elements(name=re.compile(r"^Save"))

        `predicate` is an escape hatch for anything the named filters do not
        cover, such as an ancestor/descendant relationship:

            gui.elements(predicate=lambda e: some_label.is_ancestor_of(e))

        `within` scopes the search to one element's subtree, and takes an
        `Element` -- for a window, `gui.window_element(title)`, not the
        `Window` from `find_window`.

        `role` may name several roles at once --
        `role=(Role.PUSH_BUTTON, Role.CHECK_BOX)` -- matching any of them.
        Prefer this over one `elements()` call per role when driving a whole
        page of mixed controls: every backend's role filter resolves through
        one search of the subtree in scope, so N separate role searches walk
        that same subtree N times over, where one search naming all N roles
        walks it once. Confirmed live: on AT-SPI, walking a ~130-element
        window role by role (16 calls) took over a minute; the same 16 roles
        in one call took a few seconds, the walk's own cost either way.

        Raises TypeError if `within` is a Window rather than an Element --
        `window_element(window)` is the Element for a window.
        """
        if isinstance(within, Window):
            # The one mix-up the two window types invite: `find_window` returns
            # a Window, `within=` wants the Element `window_element` returns,
            # and without this the first thing that notices is a backend
            # reaching for an attribute a Window does not have -- an
            # AttributeError naming `node` or `_handle`, on whichever backend
            # was in use, that says nothing about what to change.
            raise TypeError(
                "within= takes an Element, not a Window; for a window's "
                "contents use gui.window_element(title)"
            )
        # Only the filters actually asked for are passed on, so a backend
        # (or a test fake) that predates these parameters keeps working for
        # a plain role/name query -- it never sees a keyword it does not
        # recognize unless the caller actually asked for that filter.
        extra: dict[str, Any] = {
            key: value
            for key, value in (
                ("enabled", enabled),
                ("visible", visible),
                ("description", description),
                ("predicate", predicate),
            )
            if value is not None
        }
        found = self.backend.find_elements(role=role, name=name, within=within, **extra)
        return [self._bind(element) for element in found]

    def element(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern[str] | None = None,
        within: Element | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> Element:
        """Return the first element matching every given filter.

        Raises ElementNotFound if nothing matches. See elements() for what
        each filter accepts.

            # Filters combine, and all of them have to match.
            gui.element(role=Role.CHECK_BOX, name="Enable", enabled=True)

            # A compiled pattern matches the name as a regex; a plain
            # string has to match it exactly.
            gui.element(name=re.compile(r"^Save"), within=dialog)

            # `predicate` is the escape hatch for what no filter covers.
            gui.element(role=Role.PUSH_BUTTON, predicate=lambda e: e.pid == app.pid)
        """
        found = self.elements(
            role=role,
            name=name,
            within=within,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )
        if not found:
            wanted = self._locator_text(
                role=role,
                name=name,
                within=within,
                enabled=enabled,
                visible=visible,
                description=description,
                predicate=predicate,
            )
            raise ElementNotFound(f"no element with {wanted}")
        return found[0]

    def tree_items(
        self,
        root: Element,
        *,
        role: str | Sequence[str] | None = None,
        max_depth: int = 24,
    ) -> list[Element]:
        """Every descendant of `root`, opening collapsed branches to reach them.

        `elements(within=root)` only ever sees what the accessibility tree
        already has *visible* -- a collapsed tree row's children are not
        there to find until something opens it, the same way they are not
        there on screen. This walks `root`, expanding every branch it finds
        still collapsed (`expandable` and not `expanded`) before descending
        into it, so a caller gets every row the user could reach by clicking
        every disclosure triangle in order, not only the ones already open
        when this was called.

        `root` is the *container* the rows live in -- the tree, list or table
        element itself, not a row inside it. Where the next section says a
        toolkit publishes revealed rows beside their branch, that is the
        whole reason: a row passed here is not a container of anything, so a
        collapsed one answers nothing.

        Where a revealed row goes
        -------------------------
        Opening a branch does not put its rows in the same place on every
        toolkit, and `child.children` alone cannot tell the two apart:

        - **UI Automation nests them.** The branch's own `children` grows, so
          reading it after `expand()` finds them. Measured on WinDirStat's
          real tree, where a `tree item` holds the rows it revealed.
        - **AT-SPI on GTK flattens them.** The opened row keeps *no*
          children at all, and the rows it revealed are published as new
          siblings of it, in the container's own child list. Measured live on
          a GTK3 `GtkTreeView` (the probe window's `Folders` tree): with
          `Documents` collapsed, `Documents.children` was `[]`, and after
          `Documents.expand()` it was still `[]` -- while the tree's own
          children went from `[column header 'Folder', 'Documents', 'Trash']`
          to `['Folder', 'Documents', 'Reports', 'Notes', 'Trash']`. The
          revealed rows appear in pre-order beside the row that revealed
          them, exactly as the flattened list on screen reads. A walk that
          only recursed into `child.children` therefore found every row that
          was already open and never one it had just opened itself.

        So a container's children are re-read after each expansion, and the
        walk resumes from where it stopped rather than from the snapshot it
        started with. That picks up rows revealed beside their branch (GTK)
        and leaves the nested case (UIA) exactly as it was, since there the
        list does not change and the recursion into the branch finds them
        instead. The one thing this assumes about order is that a toolkit
        publishes revealed rows at or after the position of the row that
        revealed them, which is what pre-order flattening means and what both
        measured toolkits do; one that inserted them *before* their branch
        would leave them unseen. The result is not deduped either, because
        there is nothing to dedupe on: a live backend hands out a fresh
        wrapper per read, so two reads of one row are two objects that merely
        look alike, and a container publishing the same row twice yields it
        twice rather than once.

        Only the reads matter here, and one is added where it counts: a
        container is re-read once per expansion, never once per child, so a
        tree with nothing left collapsed costs exactly the walk it did before.

        `role` filters what is *returned* -- `Role.TABLE_CELL` for a GTK tree
        view's rows, `Role.TREE_ITEM` for UI Automation's, say -- without
        changing what gets walked or expanded; `None` (the default) returns
        every descendant, matching `elements()`'s own convention. That
        convention includes naming several roles at once, which is what one
        portable tree walk needs, since those two spellings are the same
        concept on different platforms:

            gui.tree_items(tree, role=(Role.TABLE_CELL, Role.TREE_ITEM))

        Rows this
        expands stay expanded afterward: collapsing them back would cost a
        second full walk for a state nothing asked to have preserved, the
        same tradeoff `os.walk` makes about a directory's mtimes.

        `max_depth` bounds how deep the *containers* nest, the same bound
        `element_at` polices descent with on both backends and for the same
        reason: a cyclic or malformed tree must not spin forever. A real tree
        exhausts its actual depth long before 24 matters; a caller automating
        something deeper can raise it. On a flattening toolkit it bounds less
        than it looks like it does, since every row sits one level below the
        tree itself however deep the branch it came from -- it is not a limit
        on rows. A cycle is still caught: an element listing itself among its
        own children is only walked again where an expansion actually added
        something to walk, and `expand()` no-ops on a row already open.

        Needs Capability.ELEMENT_TREE to walk children at all, and
        Capability.ELEMENT_ACTION only where a branch actually has to be
        opened -- a tree with nothing left collapsed runs on the first alone,
        and the second is asked for before the first expansion rather than on
        the way in.

            # `root` is required: pass the container's own Element.
            tree = gui.element(role=Role.TREE, within=gui.window_element("Files"))
            for row in gui.tree_items(tree):
                print(gui.row_values(row))

            # Narrow the walk by role, and bound it on a tree deep enough
            # to be worth not walking all of.
            gui.tree_items(tree, role=Role.TABLE_ROW, max_depth=4)
        """
        self.require(Capability.ELEMENT_TREE)
        found: list[Element] = []
        # Through `spellings`, like every other role filter in this class, and
        # for two reasons the docstring above already promises. A role group --
        # `role=(Role.TABLE_CELL, Role.TREE_ITEM)`, which is exactly what the
        # cross-platform walk this docstring describes needs, since GTK
        # publishes cells where UIA publishes tree items -- was compared with
        # `child.role == role` against a tuple, which nothing equals, so the
        # call returned an empty list and read as "this tree has no rows". And
        # a single role now matches the bus's other spellings for it here too,
        # as `elements()` has always done, rather than only the exact string.
        wanted = None if role is None else spellings(role)

        def walk(container: Element, depth: int) -> None:
            if depth > max_depth:
                return
            index = 0
            children = container.children
            while index < len(children):
                child = children[index]
                index += 1
                if wanted is None or child.role in wanted:
                    found.append(child)
                if child.expandable and not child.expanded:
                    self.require(Capability.ELEMENT_ACTION)
                    child.expand()
                    # Only re-read where the list can have changed, and read
                    # the *container* rather than the branch: see the shapes
                    # above -- GTK adds the revealed rows here, UIA adds them
                    # under the branch, where the recursion below finds them.
                    children = container.children
                walk(child, depth + 1)

        walk(root, 0)
        return found

    def row_values(self, row: Element) -> tuple[str, ...]:
        """`row`'s own column values, as plain text, one per child cell.

        For a control that nests each row's cells beneath it as children --
        confirmed live against a UIA `ListView` (WinDirStat's real
        extension-summary list, each `list item` holding one `text` child
        per column). Reads each child's `name`, which is where both backends
        put a cell's displayed value.

        A GTK `GtkTreeView` never nests this way, whatever its column count:
        it publishes no row element at all. Measured live on
        pyguitest-recorder's probe window -- a one-column `Gtk.TreeView`
        (`First row`/`Second row`/`Third row`, and the `Folders` tree, whose
        rows are `Documents`/`Reports`/`Q1`/`Q2`/`Notes`/`Trash`) -- every
        one of those names is a `table cell` directly inside the table,
        `table row` matches nothing at all, and this method on one of those
        cells answers `()`. Measured again on a three-column
        `Gtk.ListStore`: three `table column header` children (`Name`,
        `Count`, `Color`) followed by the six `table cell`s flat, in
        row-major order. Nothing groups those into rows but the caller
        already knowing the column count, so this method does not cover that
        shape -- reading it means chunking
        `elements(role=Role.TABLE_CELL, within=table)` by the count
        `elements(role=Role.TABLE_COLUMN_HEADER, within=table)` gives, by
        hand, since nothing here has that structure to read automatically.
        """
        return tuple(child.name or "" for child in row.children)

    def focus_tracking_works(self) -> bool:
        """Whether this desktop actually publishes per-widget keyboard focus.

        AT-SPI's FOCUSED state is what focused(), assert_focused() and
        assert_tab_order() read, and a session that publishes no element
        tree at all cannot report it: KDE driven through kdotool and uinput
        with no AT-SPI is the plain case, where focused() answers None.

        **GNOME is not that case, though this docstring claimed it was
        until 2026-12-18.** The earlier reading -- that the shell's own
        toplevel was the only element carrying FOCUSED on GNOME Shell 50.4,
        across VTE, GTK4 and GTK3 -- was this package's own bug rather than
        the desktop's: *two* elements carry it there, the shell's toplevel
        and the focused widget, and a root-first tree walk reached the
        shell's first. Scoping the search to the active window's
        application fixed that on 2026-09-21, after which GNOME answers
        True; re-confirmed live on GNOME Wayland 2026-12-18.
        `docs/validation.md` records both halves of this, marking the first
        superseded -- quoting only that half is how the stale claim
        survived here, so read the pair.

        A True answer is not a promise that focused() names the widget you
        acted on. Where a toolkit leaves FOCUSED set on nodes nobody
        touched -- twelve claimed it at once on a Qt session, measured
        2026-12-18 -- focused() returns one of them. Prefer
        assert_focused()/expect_focused(), which filter first and read the
        state of what matches.

        Deliberately not a Capability: those are static, per-backend facts,
        and this one can only be answered by looking at the tree right now.
        Ask before depending on the three methods above:

            if gui.focus_tracking_works():
                gui.assert_focused(name="Password")

        A live probe of this moment, not a permanent verdict -- it is
        False when nothing at all currently has focus, which on a healthy
        desktop usually means an active window with nothing focused in it
        rather than a desktop that cannot report focus.
        """
        focused = self.focused()
        return focused is not None and focused.role not in Role.WINDOW_ROLES

    def _focus_scope(self) -> tuple[Element | None, bool]:
        """The active window's application, and whether it did not answer.

        The first half is that application's accessible subtree, or None. The
        second is True only where the application is missing from the tree for
        not answering: it exited while the tree was being read, which its window
        being gone shows, or it is hung on a backend that lists only the ones
        that answered (`application_answers`; macOS).

        Keyboard focus is inside the active toplevel by definition, so that
        application's subtree is the only part of the tree worth walking for
        it -- and walking only it is the difference between 0.4s and 4.5s on
        an ordinary GNOME desktop, measured (see docs/validation.md). The
        window is matched to its application by pid, the one identifier both
        halves publish.

        No subtree wherever the question cannot be answered -- no active window, no
        pid on it, a backend that does not list windows at all -- and every
        caller treats that as "search everything instead" rather than as a
        failure, so a backend that cannot help here costs correctness nothing.
        """
        # Guarded rather than merely attempted, so that "this is a shortcut,
        # not a requirement" is visible to a reader and to the API-doc
        # generator alike -- which reads `supports(...)` as the marker for an
        # optional capability and would otherwise have published WINDOW_STATE
        # as something focused() cannot work without.
        if not self.supports(Capability.WINDOW_STATE):
            return None, False
        try:
            window = self.active_window()
            if window is None or window.pid is None:
                return None, False
            root = self.root_element()
            applications = root.children
        except Exception:  # noqa: BLE001 - see below; any failure means "search everything"
            # Broad on purpose. Neither of these calls is confined to this
            # package's own exceptions: `AtspiBackend.active_window` reads
            # `window.handle.getState()` and `Element.children` reads
            # `self.node.children`, both straight through to AT-SPI, so a node
            # whose process has gone raises a raw dogtail or D-Bus error rather
            # than a PyGUITestError. Letting one of those out would break the
            # contract this method is built on -- that failing to scope costs
            # correctness nothing, because the whole desktop is searched
            # instead -- and would make focused() fail for a reason having
            # nothing to do with focus. Same rule, same reason, as the pid read
            # below and as element_at's per-application guard.
            return None, False
        for application in applications:
            # Skipped rather than fatal, the same rule element_at applies to
            # the same hazard: an application that exits between listing the
            # tree and reading this node is ordinary, and its dead node raises
            # on the pid read. Letting that out would make focused() fail for
            # a reason having nothing to do with focus -- and focused() is on
            # the hot path of anything watching a desktop over time.
            try:
                if application.pid == window.pid:
                    return application, False
            except Exception:  # noqa: BLE001,S112 - a node that died mid-walk
                continue
        answers = getattr(getattr(root, "_backend", None), "application_answers", None)
        if answers is not None and not answers(window.pid):
            return None, True
        try:
            return None, window not in self.windows()
        except Exception:  # noqa: BLE001 - see above; no list says nothing
            return None, False

    @staticmethod
    def _focused_widget(found: Sequence[Element]) -> Element | None:
        """Pick the real focus out of everything claiming it.

        A shell can hold FOCUSED on its own toplevel for the whole session
        while the application's widget holds it too -- both are published, and
        which one a tree walk reaches first is an accident of enumeration
        order. Measured on GNOME Shell 51.rc: exactly two elements carry the
        state at any moment, the shell's `Main stage` window and the focused
        widget, and the shell's comes first. Taking `found[0]` therefore
        answered with the shell on every GNOME desktop -- which read as "this
        desktop does not publish per-widget focus" when it plainly does.

        So a widget outranks a toplevel. Where only a toplevel claims focus
        the toplevel is still the answer, because that *is* the unsupported
        desktop focus_tracking_works() exists to recognize.
        """
        for element in found:
            if element.role not in Role.WINDOW_ROLES:
                return element
        return found[0] if found else None

    def focused(self) -> Element | None:
        """The accessible element that currently has keyboard focus, or None.

        The active window's application is searched first and the whole
        desktop only if that finds nothing, so the answer does not depend on
        which application the tree happens to enumerate first. On a desktop
        that does not publish per-widget focus this returns the shell's own
        toplevel (or None) rather than a widget -- focus_tracking_works() is
        the check for that, and is worth asking first.

        Raises PyGUITestError where the active window's application does not
        answer, because it is hung or has just exited. Focus is in it and
        cannot be read, which is not the same as nothing having focus.

        See _focused_widget for why a widget is preferred over a toplevel
        claiming the same state, and _focus_scope for why the search is
        scoped before it is broadened.
        """
        # Focus is read off the accessible tree. A session with no element
        # backend at all (e.g. KDE via kdotool + uinput, no AT-SPI) has no
        # focus feature, so answer None rather than letting the unguarded
        # `elements()` below raise CapabilityUnsupported: this is the "... or
        # None" the docstring promises, and the value focus_tracking_works()
        # needs to return False -- it is the probe callers are told to ask
        # *before* depending on focus, so it must not itself raise.
        if not self.supports(Capability.ELEMENT_TREE):
            return None
        scope, unanswered = self._focus_scope()
        if scope is not None:
            within = self.elements(predicate=lambda e: e.focused, within=scope)
            if within:
                return self._focused_widget(within)
            # A tree walk skips what it cannot read, so a hung application
            # finds nothing exactly as one with nothing focused does. Searching
            # on from there named whatever else on the desktop still claimed
            # the state: measured with the active application stopped, a file
            # manager's icon view on Cinnamon and a list in another
            # application on macOS.
            unanswered = not scope.alive
        if unanswered:
            raise PyGUITestError(
                "could not read where keyboard focus is: the active window's "
                "application did not answer -- it is hung, or has just exited"
            )
        return self._focused_widget(self.elements(predicate=lambda e: e.focused))

    def assert_focused(
        self,
        role: str | None = None,
        name: str | re.Pattern[str] | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> Element:
        """Raise FocusMismatch unless the focus matches every given filter.

        Filters mean the same as elements()'s, in the same order: `role`
        first, then `name`, like element(), elements(), wait_for_element()
        and the whole expect_* family. Through 0.39.0 this pair took `name`
        first, so a positional call written for it now filters on the wrong
        thing: a compiled regex passed first raises TypeError, and a failure
        whose `role` is not a role name says so. Returns the focused Element
        on success, so a caller can chain into it the same way element()
        does.

        Ask focus_tracking_works() first on an unknown desktop. A session
        with no element tree at all -- KDE through kdotool and uinput --
        refuses with a typed CapabilityUnsupported, which is the honest
        unsupported-desktop answer. The trap is a desktop *with* a tree
        that publishes no per-widget FOCUSED state: there this raises
        FocusMismatch for every element, which reads as a test failure
        rather than the unsupported-desktop answer it actually is. GNOME
        is **not** an example of that, whatever this docstring said before
        2026-12-18; see focus_tracking_works() for what that reading
        really was.

            # Where the click should have put focus.
            gui.assert_focused(name="Name", role=Role.ENTRY)

            # Ask first on a desktop you do not know: where per-widget
            # focus is not published this raises for every element, which
            # reads as a test failure when it is an unsupported session.
            if gui.focus_tracking_works():
                gui.assert_focused(name="Name", role=Role.ENTRY)
        """
        if isinstance(role, re.Pattern):
            raise TypeError(
                f"role= takes a role name, not a regex ({role.pattern!r}); the "
                "order is (role, name), so pass a name as name="
            )

        found = self._focused_match(
            role, name, enabled, visible, description, predicate
        )
        if found is not None:
            return found
        try:
            actual = self.focused()
            got = (
                f"{actual.role!r} {actual.name!r}" if actual is not None else "nothing"
            )
        except PyGUITestError as exc:
            # The mismatch is the failure being reported; what has focus
            # instead is only there to explain it.
            got = f"unreadable ({exc})"
        wanted = (
            ", ".join(
                part
                for part in (
                    # `is not None`, not truthiness, for _locator_text's
                    # reason: `name=""` filters on a name that is exactly
                    # empty -- usually a variable that came back empty --
                    # and a message that drops it claims "any element" was
                    # wanted when the empty name is precisely what failed
                    # to match. `role=()` is the same shape.
                    f"role={role!r}" if role is not None else "",
                    f"name={name!r}" if name is not None else "",
                    f"enabled={enabled!r}" if enabled is not None else "",
                    f"visible={visible!r}" if visible is not None else "",
                    f"description={description!r}" if description is not None else "",
                    "predicate=<custom>" if predicate is not None else "",
                )
                if part
            )
            or "any element"
        )
        message = f"expected focus on {wanted}; actual focus: {got}"
        if isinstance(role, str) and role not in _ROLE_NAMES:
            # Worded as "not one of `Role`'s constants", which is all this
            # check can actually tell: `_ROLE_NAMES` holds `Role`'s own names
            # and nothing else, while a backend may report a role `Role` does
            # not list -- `calendar`, `header`, `title bar`, `thumb`, `custom`
            # and `semantic zoom` from uia, `application`, `thumb` and
            # `unknown` from macos, and the whole of at-spi2's set on Linux.
            # Those are legitimate locators (`pyguitest inspect` prints them to
            # be copied), so calling one "not a role name this package knows"
            # sent the reader to move a correct role into `name=`, where it
            # would match nothing.
            message += (
                f". Note the order is (role, name): {role!r} is not one of "
                "Role's constants, so if a name was meant, pass it as name="
            )
        raise FocusMismatch(message)

    def _focused_match(
        self,
        role: str | None,
        name: str | re.Pattern[str] | None,
        enabled: bool | None,
        visible: bool | None,
        description: str | re.Pattern[str] | None,
        predicate: Callable[[Element], bool] | None,
    ) -> Element | None:
        """The element that has focus and passes every filter, or None."""

        def is_focused_and_matches(e: Element) -> bool:
            """Whether the element has focus and satisfies the caller's predicate."""
            return e.focused and (predicate is None or predicate(e))

        found = self.elements(
            role=role,
            name=name,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=is_focused_and_matches,
        )
        return found[0] if found else None

    def expect_focused(
        self,
        role: str | None = None,
        name: str | re.Pattern[str] | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern[str] | None = None,
        predicate: Callable[[Element], bool] | None = None,
        timeout: float = 5.0,
        interval: float = 0.05,
    ) -> Element:
        """assert_focused, polled until `timeout`; the focused Element back.

        `expect_checked`, `expect_enabled` and `expect_value` poll for their
        state, and focus was the one with no call that did, so callers wrote
        `wait_until(lambda: gui.focused().name == want)` by hand. That
        hand-rolled form asks a materially different and weaker question,
        and the difference is not academic: `focused()` returns ONE element
        out of everything claiming the focused state, so where a toolkit
        leaves stale states behind it can answer a node the caller never
        touched. Measured on GhostBSD/MATE with Qt 6 (2026-12-18): clicking
        a QLineEdit left **twelve** nodes claiming focus at once -- hidden
        combo-box list items, page tabs, a table cell -- with the entry
        among them and `focused()` naming a hidden 'Norway' list item, so a
        name comparison against it was False for a control that genuinely
        had focus. Filtering *first* and checking the focused state of what
        matches, which is what this and assert_focused do, is right in that
        session and identical everywhere else.

        Arguments mean what assert_focused's do, in the same order, since
        the two are meant to be swapped for one another. Raises
        FocusMismatch if the deadline passes with the focus elsewhere, so a
        failure reads the same as the un-polled form's.

        Needs a desktop that publishes per-widget focus -- ask
        focus_tracking_works() first, for the reason assert_focused's own
        docstring gives: a session with no element tree refuses typed,
        while a tree that publishes no per-widget focus raises for every
        element.

            gui.text_field("Name").click()
            gui.expect_focused(name="Name", role=Role.ENTRY)
        """
        if isinstance(role, re.Pattern):
            # assert_focused owns the message for an order mixed up.
            return self.assert_focused(role=role)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self._focused_match(
                role, name, enabled, visible, description, predicate
            )
            if found is not None:
                return found
            # Never sleep past the deadline. An `interval` longer than the
            # `timeout` would otherwise make the deadline advisory: with
            # timeout=0.05 and interval=1 this slept a full second and then
            # accepted focus that arrived nearly a second late, so a caller
            # that deliberately asked for a tight deadline got a loose one.
            time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        # The last look is assert_focused's own, for its message: what was
        # wanted and what holds focus instead. Asked once, because finding the
        # second costs a search of the whole window.
        return self.assert_focused(
            name=name,
            role=role,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )

    def assert_tab_order(
        self,
        names: Sequence[str],
        timeout: float | None = 1.0,
        interval: float = 0.05,
    ) -> None:
        """Raise FocusMismatch unless Tab visits `names` in order.

        Focuses `names[0]` directly (Element.focus(), no key injection
        needed for that step), then presses Tab once per remaining name.
        After each step, waits for focus to actually settle on the
        expected element rather than checking the instant the key is sent
        -- Linux desktop applications are highly asynchronous, and a focus
        change is not guaranteed to be synchronous with the key event that
        caused it.

        Needs both key injection (Capability.KEY_EVENT, for the Tab
        presses) and a desktop that publishes per-widget focus -- ask
        focus_tracking_works() first, for the reason assert_focused's
        docstring gives.
        """
        if not names:
            return
        first, rest = names[0], names[1:]
        self.element(name=first).focus()
        self._settle_focus_on(first, timeout, interval)
        for expected in rest:
            self.press_tab()
            self._settle_focus_on(expected, timeout, interval)

    def _settle_focus_on(
        self, name: str, timeout: float | None, interval: float
    ) -> None:
        """Wait for `name` to become focused, or raise FocusMismatch.

        `expect_focused`, which is the call this package tells callers to
        use for exactly this and which this method predated. What stood
        here was the hand-rolled form that call's docstring warns about:
        `focused()` compared by name, which reads ONE element out of
        everything claiming the focused state. On a session that leaves
        stale focused states behind -- twelve at once were measured on
        one -- that comparison is False for a control that does have
        focus, so every step of a tab order waited out its whole timeout
        before `assert_focused` then passed it.

        `timeout=None` keeps meaning "no deadline", as it does for the
        `wait_*` family this signature was modelled on.
        """
        self.expect_focused(
            name=name,
            timeout=math.inf if timeout is None else timeout,
            interval=interval,
        )

    # -- accessibility regressions -----------------------------------------

    def _named_candidates(
        self, within: Element | None, roles: Sequence[str] | None
    ) -> list[Element]:
        """Every visible element whose role is expected to carry a name.

        Visible only, deliberately: an off-screen control nobody can reach
        is not a labelling problem, and a hidden dialog's worth of unnamed
        widgets would drown the findings that matter.
        """
        found: list[Element] = []
        for role in roles if roles is not None else NAMED_ROLES:
            found.extend(self.elements(role=role, within=within, visible=True))
        return found

    def assert_no_missing_accessible_names(
        self, within: Element | None = None, roles: Sequence[str] | None = None
    ) -> None:
        """Raise AccessibilityViolation for any unnamed control.

        An unnamed button is read out by a screen reader as "button", and
        cannot be found by `gui.button("Save")` either -- the same defect
        shows up in both places, which is why this is worth asserting in a
        GUI test rather than only in an audit.

        `within` scopes it to one window (see window_element); `roles`
        overrides NAMED_ROLES, which documents where the default line is
        drawn.
        """
        missing = [e for e in self._named_candidates(within, roles) if not e.name]
        if missing:
            counts = Counter(e.role for e in missing)
            summary = ", ".join(f"{n} x {role}" for role, n in sorted(counts.items()))
            raise AccessibilityViolation(
                f"{len(missing)} visible control(s) have no accessible name: {summary}"
            )

    def assert_no_duplicate_accessible_names(
        self, within: Element | None = None, roles: Sequence[str] | None = None
    ) -> None:
        """Raise AccessibilityViolation if one role reuses a name.

        Two buttons both called "Delete" are ambiguous to a screen reader
        and to `gui.button("Delete")` alike -- whichever the locator returns
        first is a coin toss, and a test written against it fails the day
        the order changes.

        Compared per role rather than globally: a "Save" button beside a
        "Save" menu item is ordinary, and flagging it would be noise.
        """
        seen: Counter[tuple[str, str]] = Counter(
            (e.role, e.name) for e in self._named_candidates(within, roles) if e.name
        )
        repeated = sorted(pair for pair, count in seen.items() if count > 1)
        if repeated:
            summary = ", ".join(f"{name!r} ({role})" for role, name in repeated)
            raise AccessibilityViolation(
                f"{len(repeated)} accessible name(s) are used more than once "
                f"within one role: {summary}"
            )

    def assert_accessible(
        self, within: Element | None = None, roles: Sequence[str] | None = None
    ) -> None:
        """Raise AccessibilityViolation if names are missing or ambiguous.

        Both checks in one call, for a test suite that wants a single
        assertion per screen. Missing names are reported first: a control
        with no name at all cannot also be a duplicate, so fixing those
        usually changes the second answer.
        """
        self.assert_no_missing_accessible_names(within=within, roles=roles)
        self.assert_no_duplicate_accessible_names(within=within, roles=roles)

    # -- finding things by what they are -----------------------------------
    #
    # Sugar over element(): the common widget kinds, named as a user would
    # describe them rather than by their AT-SPI role string.
    #
    # All of them share one contract, documented here rather than repeated
    # on each: `name` is matched exactly (pass a compiled regex, or call
    # element() directly, for anything looser), `within=` scopes the search
    # to one Element's subtree -- `gui.window_element(title)`, not the
    # Window from find_window -- and a miss raises ElementNotFound rather
    # than returning None, so a script stops at the mistake. "Name" is the
    # accessible name a screen reader would announce, which is the widget's
    # label, not its variable name or its tooltip.

    def button(self, name: str, within: Element | None = None) -> Element:
        """Return the push button labeled `name`.

        Push buttons only, including one that opens a menu. A toolbar item, a
        tab, or a menu entry that looks like a button to a user usually
        publishes a different role -- reach for menu_item(), or
        element(role=...), rather than assuming this covers them.

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for.
        """
        return self.element(role=Role.PUSH_BUTTON, name=name, within=within)

    def text_field(self, name: str, within: Element | None = None) -> Element:
        """Return the text box named `name`.

        Tries three roles in order -- ENTRY, TEXT, PASSWORD_TEXT -- because
        no single one covers every toolkit's idea of a text box: at-spi2
        versions without a dedicated single-line role report one as `text`,
        and a password field is its own role everywhere.

        A read-only field is still returned; it simply never reports typed
        input (its READ_ONLY state is the honest signal to check first).

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for.
        """
        for role in (Role.ENTRY, Role.TEXT, Role.PASSWORD_TEXT):
            found = self.elements(role=role, name=name, within=within)
            if found:
                return found[0]
        raise ElementNotFound(f"no text field named {name!r}")

    def dropdown(self, name: str, within: Element | None = None) -> Element:
        """Return the combo box named `name`.

        A Qt combo box publishes its *current text* as the accessible name
        and discards the name set on it, so the stable name often travels in
        the accessible *description* instead. Try the description before
        giving up.

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for. The refusal
        names what the caller asked for and says both places were tried --
        the inner `element()` call's own message would describe the retry's
        `description=` filter, which is not the word the caller used, and
        before that it reported neither and read as "no element with
        role='combo box'" with the name dropped entirely.
        """
        try:
            return self.element(role=Role.COMBO_BOX, name=name, within=within)
        except ElementNotFound:
            pass
        try:
            return self.element(role=Role.COMBO_BOX, description=name, within=within)
        except ElementNotFound:
            raise ElementNotFound(
                f"no combo box named {name!r} -- tried its accessible name and "
                "its description, which is where a Qt combo box's stable name "
                "travels"
            ) from None

    def checkbox(self, name: str, within: Element | None = None) -> Element:
        """Return the check box named `name`.

        Check boxes only, not radio buttons or toggle buttons -- each is its
        own role. Read the returned element's `checked` to see its state,
        and `checkable` first: `checked` answers a real boolean on
        everything, whether or not it has a box to check.

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for.
        """
        return self.element(role=Role.CHECK_BOX, name=name, within=within)

    def menu_item(self, name: str, within: Element | None = None) -> Element:
        """Return the menu item named `name`.

        Finding a menu item does not require its menu to be open -- the
        accessible tree publishes the whole structure -- so the usual way to
        invoke one is to find it and `click()` it, with no need to click
        through its parent menus first.

        A submenu's own entry carries this role too, and a checkable item
        reports its state through `checked`. Top-level menu bar entries
        ("File") may publish `menu` rather than `menu item` depending on the
        toolkit; use element(role=...) where that distinction matters.

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for.
        """
        return self.element(role=Role.MENU_ITEM, name=name, within=within)

    def link(self, name: str, within: Element | None = None) -> Element:
        """Return the link named `name`.

        The link's text is its name. A Chromium or Electron application
        publishes no accessible tree at all until an assistive technology is
        announced, so this raising ElementNotFound on every link in such an
        app is a sign of that rather than of a wrong name -- see
        docs/troubleshooting.md.

        Raises ElementNotFound if nothing matches, the same as element():
        it never returns None, so there is nothing to test for.
        """
        return self.element(role=Role.LINK, name=name, within=within)

    # -- delegated to the backend ------------------------------------------
    #
    # Operations the backend implements and Session has nothing to add to.
    # Written out rather than left to __getattr__ below: a dynamic forward
    # is invisible to an editor and to a type checker, so `gui.geometry(w)`
    # offered no completion, no signature, and no warning for a typo. Each
    # one raises CapabilityUnsupported from the backend on a desktop that
    # cannot do it, exactly as it did when it arrived here dynamically.
    #
    # Only operations with no Session-level equivalent are listed. capture,
    # find_element and find_elements are deliberately absent: screenshot,
    # element and elements above are those, with the same arguments.
    # `_BACKEND_ONLY_NAMES` is what makes "absent" true -- __getattr__ used to
    # forward all three to the backend anyway, handing back elements with no
    # session bound to them.

    def sync(self, timeout: float = 1.0) -> bool:
        """Block until the compositor has consumed the input sent so far.

        The honest replacement for `wait()` after injection. Where a
        backend offers Capability.INPUT_SYNC (libei today, via its
        ping/pong round trip), this returns once the compositor has
        actually taken the events rather than once a guessed interval has
        elapsed::

            gui.click()
            gui.sync()
            assert gui.element(name="Saved")

        It proves the compositor consumed them, never that the
        application processed or repainted them -- `wait_until` on the
        element state you care about is what answers that. This removes
        one source of flakiness underneath it, not all of them.

        Returns True once confirmed and False on timeout, matching the
        rest of the wait family; raises CapabilityUnsupported where no
        backend can round trip, since a silent no-op here would hand back
        exactly the false confidence it exists to remove.
        """
        return self.backend.sync(timeout=timeout)

    def wait_for_pointer_activation(
        self, timeout: float | None = None
    ) -> tuple[float, float] | None:
        """Block for one real crossing of a screen edge, and return where.

        Not a query, and deliberately not spelled `pointer_position()`:
        Capability.INPUT_CAPTURE (the `inputcapture` backend, opt-in --
        `connect(backend="inputcapture")`) can only ever answer this at the
        moment the compositor itself decides to divert input here, which
        happens when the user's actual pointer physically moves across one
        of the screen's edges. There is no way to trigger that on demand,
        so this can legitimately block for as long as `timeout` allows
        waiting for someone to do that -- and once it happens, **every
        physical or logical pointer/keyboard/touch device the compositor
        chose to divert stops reaching the desktop at all** until this
        method has read the answer and released it, which it does as its
        very next step. Call this only when that trade is genuinely wanted,
        never as a drop-in replacement for a synchronous position read.

        Returns the pointer's position in the coordinate space `Screen`
        reports, or None if `timeout` elapsed with nobody crossing an edge
        -- the ordinary outcome, matching every other `wait_for_*` method
        here, not an error. `timeout=None` waits indefinitely.
        """
        return self.backend.wait_for_pointer_activation(timeout=timeout)

    def screens(self) -> list[Screen]:
        """Every output, in advertised order.

        "Advertised order" is the display server's own, which is not a
        statement about which output the desktop calls primary -- there is
        no primary flag here, so a multi-monitor test should identify an
        output by `name` rather than trusting index 0.

        The `screen=` argument on move_mouse()/window_at() does **not** index
        this list, whatever its name suggests. Every pointer backend treats
        coordinates as already absolute in one desktop-wide space and ignores
        the argument -- x11 accepts it and never reads it, win32 says so in
        its own docstring, input/eiinput/uinput do the same -- and macquartz
        raises `CapabilityUnsupported` for any non-zero value rather than
        accept one it cannot honor. So `move_mouse(100, 100, screen=1)`
        moves the pointer to (100, 100) of the shared space, which is the
        primary output, on Linux and Windows, and refuses on macOS. To aim at
        a second monitor, add that monitor's origin to the coordinates
        yourself; this list reports sizes, and deliberately not positions
        (see below), so the origin has to come from the desktop.

        This sentence used to claim the opposite, and was the only statement
        about the parameter anywhere in the package.

        A `Screen` reports size, scale and name but *not* its position in
        the desktop's coordinate space, so this alone cannot say where one
        output sits relative to another. `width`/`height` are in the same
        unit `geometry()` and `move_window()` work in -- physical pixels on
        Windows and X11, display points on macOS, and the compositor's own
        logical layout unit on a scaled Wayland session, where that unit
        and the panel's own pixels differ by `scale`. Measured on COSMIC at
        200%: a 1280x800 panel reports 640x400 here and lays windows out in
        that space, so right-aligning a window by subtracting from `width`
        lands on the screen rather than a full screen width past its edge.
        There the physical size is `width * scale`, up to the pixel the
        division rounded away where the scale does not divide the mode
        exactly -- and that arithmetic is the Wayland members' alone, since
        on macOS `scale` is DPI over 96 rather than the backing factor (the
        measured Macs answer 0.75 while capturing 1:1) and `x11` never
        populates it at all, so on neither can a pixel size be computed
        from these fields.
        `scale` is
        how much larger than 1:1 the output is drawn and never a pixel count
        -- but *which* quantity says so differs by platform, and
        `backends.base.Screen.scale` is where that is set out: DPI over 96 on
        Windows and macOS, the compositor's own factor on the Wayland
        members, and nothing at all on X11, which leaves it 1.0 however the
        desktop is scaled.
        """
        return self.backend.screens()

    def active_window(self) -> Window | None:
        """The currently focused window, or None if nothing holds focus.

        What the *window manager* considers focused, which is not a promise
        about where injected keystrokes will land. The two can disagree:
        confirmed live on macOS, where a panel belonging to another process
        (Quick Note's) took every keystroke while this kept correctly
        reporting the application's own window, because that panel changed
        no window-manager focus. So treat a matching answer here as
        necessary, not sufficient -- if input is vanishing, check what is
        really under the cursor with window_at()/element_at() rather than
        trusting this.

        None is an ordinary answer, not an error: an empty desktop, or a
        moment between one window losing focus and the next gaining it. Use
        wait_window_focus() to wait for a specific window instead of polling
        this.
        """
        return self.backend.active_window()

    def is_window_viewable(self, window: Window) -> bool:
        """Whether `window` is currently mapped and showing.

        The honest test for "is this on screen", as against merely present
        in windows() -- which also lists off-screen and utility toplevels.
        A one-shot state read, deliberately not a wait: wait_for_window()
        and wait_window_close() are the polling forms.

        "Showing" is about map state, not visibility to a human: a window
        fully covered by another still answers True. One that has closed
        answers False: it is not showing.
        """
        try:
            return self.backend.is_window_viewable(window)
        except WindowNotFound:
            issuer = getattr(window, "backend", None)
            ours = (self.backend, *getattr(self.backend, "members", ()))
            if issuer is not None and not any(issuer is b for b in ours):
                raise  # another session's window, which is a caller's mistake
            return False

    def window_at(self, x: int, y: int, screen: int = 0) -> Window | None:
        """The topmost window covering a screen coordinate, or None.

        The authoritative answer to "what will a click here actually hit",
        and worth asking before a coordinate click rather than after. A
        control's reported rectangle can lie outside its own window --
        scrolled below the fold, say -- and clicking its center then hits
        whatever else owns that point: confirmed live on macOS, where a
        widget's center landed on the Dock, launched an unrelated
        application and handed it the keyboard focus for the rest of the
        run. element_at() is the finer-grained form of the same check.

        Resolves ties the way windows() is ordered: topmost wins. None
        means no window covers the point -- bare desktop, or off every
        output.
        """
        return self.backend.window_at(x, y, screen)

    def geometry(self, window: Window) -> tuple[int, int, int, int]:
        """`window`'s (x, y, width, height) in screen coordinates.

        The most commonly missing capability (Capability.WINDOW_GEOMETRY),
        and raises CapabilityUnsupported where it is absent rather than
        guessing. Wayland gives a client no window coordinates of its own,
        so there it depends on a compositor-specific route being available
        (gnomeshell, kdotool, cosmic) -- `supports(Capability.
        WINDOW_GEOMETRY)` is the way to ask, and `pyguitest doctor` says
        what is missing.

        `x, y` is the top-left corner. Whether decorations are included
        varies by window manager, so compare geometries read in one session
        rather than hard-coding pixel expectations, and re-read after any
        move, resize or layout change instead of caching a snapshot. A
        shadow the client draws around itself is never included: on X11 a
        GTK header-bar window under a compositor makes its X window larger
        than the window the user sees by a translucent margin, and the
        rectangle reported is the visible window inside it, as on Wayland.
        The margin is read afresh each call, so a window that is maximized,
        a compositor switched off or a theme with a different shadow is
        reflected by the next read.

        One known caveat worth reading before building on this: on GNOME's
        XWayland specifically, a geometry read straight after move_window()
        can report a position nowhere near where the window actually
        renders -- see docs/troubleshooting.md and validation.md. Do not
        write a test that sets a position and reads it back.
        """
        return self.backend.geometry(window)

    def move_window(self, window: Window, x: int, y: int) -> None:
        """Move a window's top-left corner to (x, y).

        A request, not a command: a window manager may clamp it to keep the
        window on an output, offset it by the decoration frame, or refuse a
        maximized or fullscreen window outright. Nothing here waits for or
        verifies the result.

        Do not assert by reading geometry() back -- on GNOME's XWayland
        that read can report a position nowhere near where the window
        actually renders, even though the move visibly worked. See
        docs/troubleshooting.md.
        """
        self.backend.move_window(window, x, y)

    def resize_window(self, window: Window, width: int, height: int) -> None:
        """Resize a window to `width` by `height`.

        Also a request: a client's own minimum and maximum size hints win,
        and a tiling window manager may ignore it completely. Whether the
        size covers the decoration frame or just the client area varies by
        window manager, so size a window relative to a geometry() read in
        the same session rather than to a hard-coded number.

        Resizing reflows the application's layout, so every element extent
        read before this is stale -- re-read them afterwards.
        """
        self.backend.resize_window(window, width, height)

    def activate_window(self, window: Window) -> None:
        """Raise and focus. There is no raise-without-focus operation.

        The two are one operation on purpose: no desktop this supports
        offers a reliable raise that leaves focus alone, so splitting them
        would mean promising something a backend cannot keep.

        Asks once and returns immediately -- it does not wait for the
        request to be honored. A window manager may take a moment (or
        refuse outright, under a focus-stealing-prevention policy), so a
        script that clicks or types straight afterwards cannot tell whether
        focus arrived. Follow it with wait_window_focus() whenever the next
        step is input.

        "Raise" can mean less than it sounds like: on macOS, raising a
        window only reorders it *within* its own application, and the
        application itself has to be activated for keystrokes to reach it
        at all -- this does both there. On an application with several
        windows, raising one does not raise its siblings.
        """
        self.backend.activate_window(window)

    def wait_window_focus(
        self,
        window: Window,
        timeout: float | None = None,
        interval: float = 0.1,
    ) -> bool:
        """Block until `window` holds keyboard focus, or timeout.

        A window can exist -- wait_for_window has already returned it -- for
        a moment before the window manager actually gives it focus, e.g. a
        freshly-opened window still animating into place. Nothing else here
        polls for that: activate_window() asks for focus once and returns
        immediately, so a script that clicks or types right after it cannot
        tell whether the request was honored yet, only that it was made.
        Seen live: typed text landing in the terminal a replay script was
        itself running in, because the window it had just clicked into did
        not hold focus yet at that instant.

        Returns whether `window` held focus by the deadline -- False is a
        real answer to check, not something to guess from a None.
        """
        return bool(
            self._poll_until(lambda: self.active_window() == window, timeout, interval)
        )

    def minimize_window(self, window: Window, minimized: bool = True) -> None:
        """Minimize a window, or restore it when `minimized` is False.

        A minimized window stays in windows() -- it still exists, so
        find_window() keeps matching it. is_window_viewable() is what
        distinguishes the two states.

        Minimizing usually unmaps the window, which can make its elements
        stop publishing extents (or publish empty ones) until it is
        restored.

        **Restoring may take keyboard focus, and on every manager measured
        it does.** `_NET_ACTIVE_WINDOW` is a *request* to activate: a manager
        can advertise the hint and still decline, so this is not a guarantee
        in either direction -- which is the honest shape of the promise, and
        the reason to read `active_window()` rather than reason about it.
        That message is EWMH's request to *activate* a window, and it is the
        only lever that restores one where iconifying leaves it mapped --
        Mutter and Muffin, measured, where the old unconditional `MapWindow`
        is a protocol no-op on a window nothing unmapped and left it listed
        but unrestorable. A manager that does not advertise the hint still
        gets `MapWindow`, which transfers no focus.

        Measured on Mint 22.3 under Muffin and on GhostBSD under marco
        (2026-12-08), both of which advertise it: with focus on window A,
        restoring minimized window B left focus on **B**. So a caller that
        focuses A, restores B and then types is typing into B. Read
        `active_window()` afterwards, or call `focus_window` on the window
        you mean. The earlier wording here promised that restoring does not
        re-raise or re-focus, which was true of the unconditional
        `MapWindow` this replaced and is not true of the path that makes
        restore work at all on the largest X11 desktops.
        """
        self.backend.minimize_window(window, minimized)

    def maximize_window(self, window: Window, maximized: bool = True) -> None:
        """Maximize a window, or restore it when `maximized` is False.

        The counterpart of `minimize_window` for the other direction of
        growth, with the state read `is_window_maximized` to verify it --
        drive a layout at its largest for a responsive-UI check, then
        restore and confirm the window really left the state.

        This promises nothing about keyboard focus, in either direction:
        where the next step is input, check `active_window()` first, or use
        `focus_window` on the window you mean. What has been observed is that
        every backend's maximize leaves focus where it was, Windows included
        -- and on Windows that is a measurement, not a contract.
        `SW_MAXIMIZE` is documented to activate the window it maximizes and
        has no non-activating spelling, so this used to tell you to re-focus
        afterwards; driven live against another application's window, which
        is the only thing pyguitest ever maximizes, it did not.

        Needs Capability.WINDOW_MAXIMIZE, which is declared only where the
        desktop genuinely has the concept: X11, Windows, COSMIC, and GNOME
        (with a current pyguitest-window-control extension). A tiling
        compositor's layout owns every window's size -- sway, Hyprland and
        niri have no real maximize -- macOS zoom is a fit-to-content rather
        than a maximize, and KWin via kdotool documents the maximize
        properties as unimplemented, so none of those claim it.

            gui.maximize_window(window)
            assert gui.is_window_maximized(window)
            gui.maximize_window(window, maximized=False)
        """
        self.backend.maximize_window(window, maximized)

    def is_window_maximized(self, window: Window) -> bool:
        """Whether `window` is currently maximized.

        The read half of WINDOW_MAXIMIZE: `WINDOW_STATE` covers minimized
        and activated only, so this is what verifies a `maximize_window`
        took -- and `False` for a half-maximized (tiled-to-one-edge) window,
        which carries a state `maximize_window` never sets.
        """
        return self.backend.is_window_maximized(window)

    def close_window(self, window: Window) -> None:
        """Ask the window manager to close `window` gracefully.

        The route that leaves the application its say -- which
        `Application.stop()` cannot, because it ends the process. An editor
        with unsaved work answers this with its "Save changes?" dialog
        instead of going away, so the operation exists for two different
        tests: that a clean window really closes, and that a dirty one
        really prompts. Needs Capability.WINDOW_CLOSE.

        A request, not a guarantee. Returning without raising means the
        request was delivered; whether the window then closes is the
        application's decision, made in its own time. Verify the outcome
        rather than trusting the call:

            gui.close_window(window)
            assert gui.wait_window_close(window, timeout=5)

            # The dirty-document test: closing must prompt, not close.
            gui.type_text("draft")
            gui.close_window(window)
            dialog = gui.expect_window("Save", timeout=5)

        Closing one window of a multi-window application leaves the rest
        running; whether closing the *last* window ends the process is the
        application's policy (most Linux/Windows applications exit, most
        macOS applications stay running), so a teardown that must end the
        process still belongs to `Application.stop()`.
        """
        self.backend.close_window(window)

    def window_events(self, timeout: float | None = None) -> Iterator[WindowEvent]:
        """Yield WindowEvents as the compositor reports them.

        Needs Capability.WINDOW_EVENTS. wait_for_window and
        wait_window_close are what most callers want instead: they consume
        this where it exists and poll where it does not.
        """
        return self.backend.window_events(timeout=timeout)

    def root_element(self) -> Element:
        """The accessible-tree root. The replacement for the X11 window tree.

        The desktop-wide root: its children are *applications*, whose
        children are their windows. Rarely what a test wants directly --
        elements()/element() search from here already, and
        window_element(title) is the scoped starting point for one window.

        Reach for it to enumerate what is running, or as a `within=` of
        last resort. Walking the whole tree is expensive: an unscoped,
        unfiltered walk crosses every application on the desktop.
        """
        return self._bind(self.backend.root_element())

    def extents(self, element: Element) -> tuple[int, int, int, int] | None:
        """`element`'s (x, y, width, height) in screen coordinates.

        None where the element occupies no screen space -- it publishes no
        rectangle, or reports an empty one because it is not showing.

        The counterpart of geometry() for elements, and separate from it
        because the two are answered by different backends: a window
        rectangle can come from the compositor, an element's only ever from
        the accessible tree. Needs Capability.ELEMENT_GEOMETRY.

        **This can raise `CapabilityUnsupported` for an individual element
        even where the capability is granted**, and a caller that only tests
        the result against None will not survive it. The capability says a
        geometry source is wired in; it cannot promise that every element
        can be placed through it, and the two cases are deliberately
        different answers -- None is a fact about the element ("it covers no
        screen space"), while a refusal says the element has a perfectly
        good rectangle that nothing can turn into a screen one. Returning
        None for the second would conflate them and arrive at the caller as
        `TypeError: cannot unpack non-iterable NoneType object`. On a native
        Wayland session, where rectangles are window-relative, the refusal
        has two causes:

        - the compositor reports no position the element's window can be
          placed by -- none at all, or two of the application's windows it
          cannot tell apart;
        - the element sits inside a GTK menu, popup menu or tool tip. GTK
          renders one as its own surface while the accessible tree hangs it
          under the control that opened it, and answers the node's
          "window" rectangle in the *overlay's* space -- so composing it
          against the window's origin is wrong by the popup's whole offset
          (measured on GNOME Wayland: a menu item placed above its own
          window's top edge). The two spaces cannot be told apart
          geometrically, so this refuses rather than answer confidently
          wrong. Qt composes its overlays correctly and is unaffected.

        Both say what to do instead in the message, and it is the same
        thing: **never aim a popup menu item by its extents.** Drive it
        through its accessible action (`element.click()`) or the keyboard
        -- clicking the opener and then `send_keys("{DOWN}{ENT}")` is the
        portable idiom -- rather than through a coordinate.
        """
        return self.backend.extents(element)

    def element_at(self, x: int, y: int, *, pid: int | None = None) -> Element | None:
        """The deepest accessible element at a screen coordinate, or None.

        What window_at is for windows, with no `screen` argument: the
        accessible tree is addressed in one desktop-wide coordinate space.

        The answer is only as good as the extents behind it. A toolkit that
        misreports them -- GTK4 has been seen placing every widget at the
        origin -- makes one element claim every point, and nothing here can
        tell that apart from a correct answer, so a caller turning a
        coordinate into a locator should check that the element it got back
        really covers the point (extents() says).

        `pid` scopes the search to one process's windows. On a pure Wayland
        session, where an unscoped coordinate lookup is refused (a client is
        never told where its windows sit on screen), naming the process of a
        window already placed -- by `window_at`, which resolves stacking --
        is what lets this answer at all: only that process's toplevels are
        placed, through the window backend that knows their positions. Ignored
        where coordinates are trustworthy on their own (X11, Windows, macOS).
        """
        # `pid` is new in 0.26.1; a backend written against the older
        # two-argument signature still answers an unscoped lookup, so only
        # forward the keyword when the caller actually asked to scope.
        if pid is None:
            found = self.backend.element_at(x, y)
        else:
            found = self.backend.element_at(x, y, pid=pid)
        return None if found is None else self._bind(found)

    def pointer_reaches(self, element: Element) -> bool:
        """Whether a pointer click on `element` would land on it.

        `click(via="pointer")`, `double_click()` and `drag_element` aim at the
        center of the element's rectangle and send the event whatever is
        there. An element keeps its rectangle while it is scrolled out of
        view or has another window over it, and the click then goes to the
        status bar, the taskbar or the other application, without an error.
        This asks first::

            save = gui.button("Save")
            if gui.pointer_reaches(save):
                save.click(via="pointer")
            else:
                save.click(via="action")  # needs no position

        True where the element under that center is this one or something
        inside it: a combo box shows its current item there, a table a cell.
        False where the point belongs to anything else or to nothing, and
        where the element has no rectangle. It is a reading of this moment,
        so ask right before the click. On X11 a window that publishes no
        accessible tree, as xterm's does not, is not noticed over the
        element; window_at() at the same point names it.

        Raises CapabilityUnsupported where a position cannot be worked out at
        all, as extents() and element_at() do; that is not an answer about
        the element.
        """
        extents = self.extents(element)
        if extents is None:
            return False
        x, y, width, height = extents
        aim = (x + width // 2, y + height // 2)
        try:
            hit = self.element_at(*aim)
        except CapabilityUnsupported:
            # A Wayland session answers for one process at a time, and
            # window_at() is what knows whose window is on top.
            if not self.supports(Capability.WINDOW_AT_POINT):
                raise
            window = self.window_at(*aim)
            if window is None:
                return False
            # COSMIC lists its windows without a process. The element's own does
            # there: a lookup scoped to a process answers only where one of its
            # windows is the one on top.
            pid = element.pid if window.pid is None else window.pid
            if pid is None:
                raise
            hit = self.element_at(*aim, pid=pid)
        # Native identity first, wherever the backend can read one
        # (`same_element`): UIA's runtime id survives two COM pointers to
        # one provider, and its False is authoritative -- Windows has no
        # second registration a control could be reached through -- so a
        # covered same-named twin in another window of the process, whose
        # published fields and retained rectangle match to the pixel, is
        # refused instead of blessed. Where identity cannot answer (the
        # backend has no reader, or AT-SPI's mismatch, which an application
        # registered twice on the bus makes ambiguous -- two objects for
        # each widget, and the hit can come from the other registration),
        # the published fields decide as before. Field by field with the
        # role first, because each read of the hit is its own bus round
        # trip and a role mismatch settles almost every level -- an eager
        # four-property tuple paid five reads per non-matching ancestor on
        # the exact covered or scrolled-away path this method exists to
        # detect.
        backend = getattr(element, "_backend", None) or getattr(
            element, "_session", None
        )
        same = getattr(backend, "same_element", None)
        role, name, description, owner = (
            element.role,
            element.name,
            element.description,
            element.pid,
        )
        for _ in range(_HIT_ANCESTOR_LIMIT):
            if hit is None:
                return False
            identity = same(hit, element) if same is not None else None
            if identity:
                return True
            if identity is None and (
                hit.role == role
                and hit.name == name
                and hit.description == description
                and hit.pid == owner
                and self.extents(hit) == extents
            ):
                return True
            hit = hit.parent
        return False

    def locate(
        self,
        haystack: str,
        template: str,
        region: Sequence[float] | None = None,
        *,
        threshold: float | None = None,
        metric: str = "RMSE",
    ) -> ImageMatch | None:
        """Find `template` within the already-captured image `haystack`.

        Returns None if no match clears `threshold`. Unlike locate_image,
        this searches a file rather than the live screen, and answers with
        None rather than raising -- no display connection is involved.
        """
        return self.backend.locate(
            haystack, template, region=region, metric=metric, threshold=threshold
        )

    def get_clipboard(self, primary: bool = False) -> str:
        """The current text content of the clipboard, or of PRIMARY.

        `primary=True` reads the X11/Wayland PRIMARY selection instead --
        what a middle-click paste inserts, and independent of the
        clipboard proper: writing one never touches the other.
        """
        return self.backend.get_clipboard(primary=primary)

    def set_clipboard(self, text: str, primary: bool = False) -> None:
        """Replace the text content of the clipboard, or of PRIMARY.

        Replaces rather than appends, and the two selections are
        independent: writing the clipboard never touches PRIMARY or the
        other way round. See `get_clipboard` on `primary=`.

        Text only -- there is no API here for images or other flavors, and
        setting text clears whatever richer content the selection held.

        On X11 a selection is owned by a live process rather than stored by
        the server, so what happens after the owner exits is the desktop's
        business: with no clipboard manager running, a selection written by
        a process that then exits can simply vanish. Read it back with
        assert_clipboard() where the test depends on it.
        """
        self.backend.set_clipboard(text, primary=primary)

    def assert_clipboard(self, expected: str, primary: bool = False) -> None:
        """Raise ClipboardMismatch unless the clipboard holds `expected`.

        Reads through `get_clipboard`, so `primary=True` checks PRIMARY
        instead. An exact match, not a substring -- `set_clipboard()`
        replaces rather than appends, and a caller wanting the round trip
        confirmed wants to know if that stopped being true.
        """
        actual = self.get_clipboard(primary=primary)
        if actual != expected:
            selection = "PRIMARY" if primary else "the clipboard"
            raise ClipboardMismatch(
                f"expected {selection} to hold {expected!r}; actual: {actual!r}"
            )

    # -- tier 6: input state and window extras only X11 serves -------------
    #
    # Written out here rather than left to __getattr__ below, the same
    # reasoning as the section above: an X11 session composes with other
    # backends by default, so `gui.pointer_position()` was reachable and
    # correct, just invisible to an editor and a type checker -- these six
    # had no Session-level spelling at all before this, dynamic or not.
    # GUIBackend carries a raising stub for each (X11Backend the only real
    # override; see Tier.NO_PATH), so a caller on any other backend now
    # gets CapabilityUnsupported the same way as every operation above,
    # rather than the AttributeError a failed dynamic forward used to give.

    # The three global input-state reads. They share one caveat, documented
    # here rather than three times over: no Wayland compositor permits
    # reading global input state at all -- it is what a keylogger reads --
    # so these are absent there, and under XWayland they answer only for X's
    # world. Where XWayland cannot answer it returns **the last value it had
    # rather than an error**: measured on GNOME Shell 51.beta, a pointer
    # commanded over a native Wayland surface went on reporting the previous
    # position indefinitely. A stale coordinate is a well-formed answer, so
    # this fails silently -- an assertion on it fails somewhere else
    # entirely, or passes for the wrong reason. See
    # docs/troubleshooting.md#pointer-and-key-state-reads-look-stale.

    def pointer_position(self) -> tuple[int, int]:
        """The global pointer position. Replaces GetMousePos.

        In the coordinate space `screens()` reports. Works on X11, Windows
        and macOS; see the note above for why an XWayland answer can be
        silently stale. To check where a click will land, prefer
        window_at()/element_at() over comparing this against an expectation.
        """
        return self.backend.pointer_position()

    def is_button_pressed(self, button: int) -> bool:
        """Whether a mouse button is currently held down.

        Same numbering as click() -- 1 left, 2 middle, 3 right -- and
        reports the *desktop's* state, so a button a user is physically
        holding reads as pressed too, not only one this session injected.
        See the note above for the Wayland and XWayland caveats.
        """
        return self.backend.is_button_pressed(button)

    def is_key_pressed(self, key: str) -> bool:
        """Whether a key is currently held down. Replaces IsKeyPressed.

        Takes the same backend-native key name as press_key. Useful for
        asserting a modifier was actually released after a combination; see
        the note above, and be aware key state under XWayland is accurate
        only while an X client holds focus.
        """
        return self.backend.is_key_pressed(key)

    def set_window_title(self, window: Window, title: str) -> None:
        """Replaces SetWindowName. Impersonation is possible under X11.

        Renames *another* application's window, which X11 permits any client
        to do -- that is the impersonation note, and the reason no Wayland
        protocol offers it. Mostly useful for tagging a window a test
        created so later lookups are unambiguous.

        The application may well rename it back: a title is the client's to
        set, and anything that redraws it (a document change, a tab switch)
        overwrites this. Do not use it as durable identity -- `app_id` is
        the stable handle where a backend fills it in.
        """
        self.backend.set_window_title(window, title)

    def lower_window(self, window: Window) -> None:
        """Replaces LowerWindow -- no foreign-toplevel protocol offers this.

        Sends a window to the bottom of the stack. There is no Wayland
        route: the foreign-toplevel protocols expose activate and close but
        nothing to lower, so this raises CapabilityUnsupported there rather
        than approximating it by raising everything else.

        Not a mirror of activate_window(), which deliberately couples
        raising with focusing: this only restacks, and what happens to
        keyboard focus afterwards is the window manager's policy. Read
        active_window() if the next step depends on it.
        """
        self.backend.lower_window(window)

    def is_window_cursor(self, window: Window, shape: int) -> bool:
        """Whether `window` is currently showing cursor `shape`.

        Replaces IsWindowCursor. Impossible on Wayland, where cursor shape is
        negotiated privately between client and compositor.
        """
        return self.backend.is_window_cursor(window, shape)

    # -- dynamic delegation ------------------------------------------------

    def __getattr__(self, attr: str) -> Any:
        """Delegate to the backend: its own extras, which have no capability.

        Only reached once normal lookup has failed, so an attribute that
        lands here and is not on the live backend is unsupported or a typo,
        and raises a plain AttributeError rather than CapabilityUnsupported.
        """
        # What is left once the two sections above are: a backend's own
        # extras with no Capability behind them at all, and so no
        # Session-level spelling possible -- PortalBackend.restore_token is
        # the one real example. Every operation this package actually
        # defines a capability for is written out by now, so an attribute
        # that lands here and does not exist on the live backend really is
        # unsupported, or a typo, and raises plain AttributeError, the way
        # a normal attribute lookup would -- not CapabilityUnsupported,
        # which only a `self.require()`-gated method can raise. Invisible
        # to an editor and a type checker either way, and always will be:
        # a backend-specific extra cannot be given a uniform Session-level
        # signature without inventing one for backends that lack it.
        #
        # Reads `backend` through object.__getattribute__ rather than
        # `self.backend`: this hook only runs when normal lookup has already
        # failed, so if `backend` itself is ever missing -- unpickling,
        # copy.copy, a subclass that skips super().__init__(), an exception
        # partway through __init__ -- `self.backend` would re-enter this same
        # method and recurse until RecursionError, burying whatever the real
        # problem was.
        if attr.startswith("_"):
            raise AttributeError(attr)
        if attr in _BACKEND_ONLY_NAMES:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {attr!r}; "
                f"use {_BACKEND_ONLY_NAMES[attr]} instead"
            )
        backend = object.__getattribute__(self, "backend")
        # Named for `Session`, not for whatever backend happens to be live:
        # a plain typo used to report "'NullBackend' object has no attribute
        # 'elemnts'" -- or 'CompositeBackend' on a real desktop -- naming a
        # class the caller never mentioned, where the comment above promises
        # this reads "the way a normal attribute lookup would".
        try:
            return getattr(backend, attr)
        except AttributeError:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {attr!r}"
            ) from None

    def close(self) -> None:
        """Release the backend's resources.

        Closes display connections, virtual input devices and any portal or
        libei session the backend opened. Prefer the context-manager form,
        which closes on the way out even if the body raises:

            with pyguitest.connect() as gui:
                ...

        What this does *not* do is undo input state: a key or button left
        down by press_key/press_button stays down afterwards, because
        nothing here tracks what a caller is holding. Release them yourself
        -- see release_key. Applications started with start_app() are also
        unaffected; use that as a context manager, or terminate them, to
        avoid leaving windows behind.
        """
        self.backend.close()

    def __enter__(self) -> Session:
        """Return self; the session is already connected."""
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        """Close the backend on the way out, and never swallow the exception."""
        self.close()
        return False

    def __repr__(self) -> str:
        """The backend, the session type, and how many capabilities it has."""
        return (
            f"<Session backend={self.backend.name!r} "
            f"session={self.environment.session_type.value} "
            f"caps={len(self.capabilities)}/{len(list(Capability))}>"
        )


class _Frame(NamedTuple):
    """How a capture's pixels relate to screen coordinates.

    `left`/`top` is the screen point the image's pixel (0, 0) shows, and
    `scale_x`/`scale_y` the image pixels per screen unit. They differ from the
    identity wherever a capture does not start at screen (0, 0) -- a Windows
    virtual desktop with a monitor left of or above the primary -- and wherever
    it is in device pixels while geometry is in points, which is every capture
    on a Retina display. The scale is read off the image rather than asked of
    the display, so it is whatever the capture tool actually wrote.
    """

    left: int
    top: int
    scale_x: float
    scale_y: float
    image: tuple[int, int] | None

    @classmethod
    def of(
        cls,
        desktop: tuple[int, int, int, int] | None,
        image: tuple[int, int] | None,
    ) -> _Frame:
        """The frame for a capture of `desktop` that came back `image` in size."""
        if desktop is None:
            return cls(0, 0, 1.0, 1.0, image)
        left, top, width, height = desktop
        scale_x = image[0] / width if image and width else 1.0
        scale_y = image[1] / height if image and height else 1.0
        return cls(left, top, scale_x, scale_y, image)

    def to_image(
        self, rect: tuple[int, int, int, int]
    ) -> tuple[int, int, int, int] | None:
        """A screen rectangle in image pixels, clipped to the image; None if off it."""
        x, y, width, height = rect
        x0 = round((x - self.left) * self.scale_x)
        y0 = round((y - self.top) * self.scale_y)
        x1 = x0 + round(width * self.scale_x)
        y1 = y0 + round(height * self.scale_y)
        if self.image is not None:
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(self.image[0], x1), min(self.image[1], y1)
        if x1 <= x0 or y1 <= y0:
            return None
        return (x0, y0, x1 - x0, y1 - y0)

    def to_screen(self, match: ImageMatch) -> ImageMatch:
        """A match in image pixels, moved into screen coordinates."""
        if (self.left, self.top, self.scale_x, self.scale_y) == (0, 0, 1.0, 1.0):
            return match
        return ImageMatch(
            x=self.left + round(match.x / self.scale_x),
            y=self.top + round(match.y / self.scale_y),
            width=round(match.width / self.scale_x),
            height=round(match.height / self.scale_y),
            score=match.score,
        )


def _window_fields(window: Window | None) -> dict[str, Any] | None:
    """A `Window` as a JSON-safe dict, or None.

    `handle`/`backend` are backend-private and left out -- see Window's own
    docstring.
    """
    if window is None:
        return None
    return {"title": window.title, "app_id": window.app_id, "pid": window.pid}


def _element_fields(element: Element | None) -> dict[str, Any] | None:
    """One element's own fields as a JSON-safe dict, or None.

    No children -- the accessibility_tree artifact already covers the whole
    tree.
    """
    if element is None:
        return None
    return inspect._node_fields(element)


def _is_not_a_failure(exception: BaseException) -> bool:
    """Whether `exception` leaves a block for a reason other than failing.

    The two skip exceptions are looked up rather than imported: one can only
    have been raised by a module that is already loaded.
    """
    if isinstance(exception, (KeyboardInterrupt, GeneratorExit)):
        return True
    for module, name in (
        ("unittest.case", "SkipTest"),
        ("_pytest.outcomes", "Skipped"),
    ):
        skip = getattr(sys.modules.get(module), name, None)
        if skip is not None and isinstance(exception, skip):
            return True
    return False


class _CaptureOnFailure:
    """The context manager Session.capture_on_failure returns.

    A class rather than @contextmanager because the failure path has to
    inspect the exception, attach to it, and then decline to suppress it --
    which a generator-based manager expresses awkwardly, and which is the
    entire behavior here.
    """

    def __init__(
        self,
        session: Session,
        directory: str | None,
        name: str | None,
        window: Window | None,
    ) -> None:
        """Capture from `session` into `directory` when the block raises."""
        self.session = session
        self.directory = directory
        self.name = name
        self.window = window

    _sequence = itertools.count(1)
    """Bundle serial, shared process-wide (`next()` is atomic under the GIL).

    The wall-clock stamp below has one-second resolution, so two failures of
    the same assertion inside one second -- a parametrized test failing twice
    in a tight loop -- used to produce the same filename, and the later bundle
    silently clobbered the earlier one even though the naming comment claimed
    otherwise. The serial makes every bundle's token unique within a process;
    the pid keeps it unique across processes.
    """

    def _destination(
        self,
        exception: BaseException,
        token: str,
        suffix: str = "",
        extension: str = "png",
    ) -> str:
        """Where to write one artifact, named after the failure and the moment it hit.

        `token` is computed once per bundle (see `__exit__`) so the four
        artifacts of one failure share a prefix and group together;
        `suffix` distinguishes them within it, e.g. "-tree".
        """
        directory = (
            self.directory
            or os.environ.get("PYGUITEST_SCREENSHOT_DIR")
            or tempfile.gettempdir()
        )
        os.makedirs(directory, exist_ok=True)
        stem = self.name or type(exception).__name__
        filename = f"{stem}-{token}{suffix}.{extension}"
        return os.path.join(directory, filename)

    def _write_json(self, path: str, data: object) -> str:
        """Write `data` as indented JSON and return the path it went to.

        UTF-8 named rather than left to the locale: `json.dump` escapes
        non-ASCII by default so today's output is pure ASCII either way, but
        the default is the *platform's* -- cp1252 on Windows -- and that is a
        silent corruption waiting for the day someone passes
        `ensure_ascii=False`. Every text file this package writes names its
        encoding for the same reason.
        """
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        return path

    def _attempt(
        self, failure_object: Any, attr: str, produce: Callable[[], str]
    ) -> None:
        """Set `attr` to `produce()`'s result, or `None` plus `<attr>_error`.

        Deliberately broad, and deliberately swallowed. Anything at all can
        go wrong here -- no capture backend, no AT-SPI, an unwritable
        directory, a display that has already gone away -- and none of it
        is more important than the exception being reported. Attached to
        the exception object, which of course declares no such attribute --
        that is the whole mechanism: the runner reports the original
        failure and each artifact's path travels on it.
        """
        try:
            setattr(failure_object, attr, produce())
        except Exception as failure:  # noqa: BLE001 -- see above
            setattr(failure_object, attr, None)
            setattr(failure_object, f"{attr}_error", failure)

    def __enter__(self) -> _CaptureOnFailure:
        """Return self; nothing is captured unless the block fails."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Attach the artifacts to the exception, then let it propagate.

        A skipped test and a Ctrl+C pass through untouched: neither is a
        failure, and someone who pressed Ctrl+C is not waiting for four
        artifacts to be collected first.
        """
        if exception is None or _is_not_a_failure(exception):
            return False
        failure_object: Any = exception
        # One token per bundle, so the four artifacts share a prefix and a
        # second failure in the same wall-clock second cannot clobber this
        # one -- see `_sequence`.
        token = (
            f"{time.strftime('%Y%m%d-%H%M%S')}"
            f"-{os.getpid()}-{next(_CaptureOnFailure._sequence)}"
        )
        self._attempt(
            failure_object,
            "screenshot",
            lambda: self.session.screenshot(
                path=self._destination(exception, token), window=self.window
            ),
        )
        self._attempt(
            failure_object,
            "accessibility_tree",
            lambda: self._write_json(
                self._destination(exception, token, "-tree", "json"),
                inspect.tree_data(self.session),
            ),
        )
        self._attempt(
            failure_object,
            "active_window",
            lambda: self._write_json(
                self._destination(exception, token, "-window", "json"),
                _window_fields(self.session.active_window()),
            ),
        )
        self._attempt(
            failure_object,
            "focused_element",
            lambda: self._write_json(
                self._destination(exception, token, "-focused", "json"),
                _element_fields(self.session.focused()),
            ),
        )
        return False


def connect(
    backend: str | Sequence[str] | None = None,
    environment: Environment | None = None,
    backend_options: dict | None = None,
    **kwargs: Any,
) -> Session:
    """Open an automation session.

    Detects the environment, selects a backend, and returns a Session. Never
    raises for a limited desktop -- a session with few capabilities is the
    normal case, and `supports()` is how you find out. Pass `backend` by name
    to override selection.

    `event_delay` defaults to 0.0 -- no pause between a `move_mouse()` and
    the `click()` after it -- which is not free: the target application can
    get the button event before it has processed the pointer motion, and
    the click is simply lost, no exception, just a control that never
    responds. Confirmed live on two separate driver scripts, independently:
    both ran for a long time looking fine because nothing checked that each
    click actually landed, and `event_delay=0.15` turned a high silent-miss
    rate into a clean run. A script driving real input against a real
    application should usually set this rather than keep the default.

    `backend_options` goes to that named backend's own constructor, for
    settings only it understands -- `persist_mode`/`restore_token` on
    `portal` and `eiinput`, say. `**kwargs` is unrelated and configures the
    Session's own delays (`event_delay`, `key_delay`) and its click route
    (`click_via`). The returned backend is reachable as
    `session.backend`, which is how a caller reads a value back out:

        gui = connect(
            backend="portal",
            backend_options={
                "persist_mode": 2,  # until explicitly revoked
                "restore_token": saved,  # None on the first run
            },
        )
        save_somewhere(gui.backend.restore_token)

    `backend` also takes a *sequence* of names, which composes exactly those
    -- the way to pair an opt-in input backend with the element and window
    access a plain `connect()` would have given you, in one session instead
    of two:

        gui = connect(
            backend=["eiinput", "atspi"],
            backend_options={"eiinput": {"persist_mode": 2}},
        )
        save_somewhere(gui.backend.member("eiinput").restore_token)

    Three things differ in that form, all deliberate: the caller's order is
    the precedence (the first member that has a capability serves it), a
    named backend that cannot build raises instead of being quietly skipped,
    and `backend_options` is keyed by backend name because a flat dict could
    not say who an option was for. Reading a value back off one member goes
    through `member()`, since `session.backend` is then the composite.

    With no `backend` named, `backend_options` is keyed by backend name in
    the same way, and adjusts a member of the automatic selection without
    replacing it:

        gui = connect(backend_options={"atspi": {"call_timeout": 45}})

    Options for a backend this desktop does not use are ignored, so one call
    can serve several platforms. A name that is no backend raises
    `ValueError`, and so does an opt-in backend, which only `backend=` can
    select. An option the backend does not take raises `TypeError`.
    """
    environment = detect() if environment is None else environment
    chosen = backends.select(environment, backend, backend_options)
    try:
        return Session(chosen, environment, **kwargs)
    except BaseException:
        # Nobody else holds it yet: a misspelled keyword would otherwise
        # leave a uinput device or a portal session open.
        chosen.close()
        raise
