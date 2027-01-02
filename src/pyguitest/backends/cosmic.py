"""Window control for COSMIC (Pop!_OS 24.04) over its own Wayland protocols.

COSMIC -- System76's Smithay compositor -- speaks none of the protocols the
other window backends drive: not sway/i3's IPC, not Hyprland's socket, not
niri's IPC, not KWin's scripting API. What it does speak is a pair of its own
unprivileged Wayland globals: `zcosmic_toplevel_info_v1` (listing, state,
geometry) and `zcosmic_toplevel_manager_v1` (activate, minimize, close). No
CLI wraps them (no kdotool/wmctrl equivalent exists for COSMIC), so this
backend is a small Wayland *client*: it connects to the Wayland socket and
speaks the wire protocol directly, stdlib only, the same way `ipc.py` speaks
the i3-ipc framing over a unix socket.

The two globals are layered on the standard `ext_foreign_toplevel_list_v1`.
At version 2+ of the info protocol the `toplevel` event is gone; titles and
app ids arrive on the foreign toplevel handle, while state and geometry arrive
on the COSMIC extension handle obtained with `get_cosmic_toplevel`. This
backend binds both and tracks the two handles of each window as one
`_Toplevel`.

Geometry comes from the `zcosmic_toplevel_handle_v1.geometry` event, whose
x/y are *output-relative*. The backend also binds one `wl_output` per
advertised output -- the event is only emitted relative to outputs this
client has bound -- and adds each output's own origin, so the coordinates it
reports are absolute screen coordinates even on a multi-output desktop. That
sum is taken when the rectangle is *read* rather than when the event arrived,
because an output can be re-announced at a new origin afterwards. The
management protocol's `close` request is surfaced as `close_window` /
`Capability.WINDOW_CLOSE`; the compositor forwards it to the client as an
ordinary xdg close, so the application keeps its "Save changes?" say.
"""

from __future__ import annotations

import array
import contextlib
import math
import mmap
import os
import select
import socket
import struct
import time
import warnings
from collections.abc import Iterator
from typing import cast

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PyGUITestError,
    WindowNotFound,
)
from ..ipc import DEFAULT_TIMEOUT
from ..png import write_rgb
from .base import (
    Screen,
    Window,
    capture_path,
    check_region,
    fit_region,
    focused_last,
    layout_region,
)
from .windows import WindowEvent, _WindowBackend

__all__ = [
    "CosmicBackend",
    "HandshakeRefusalWarning",
    "connect_cosmic",
    "wayland_layout_size",
]

_AF_UNIX: int = getattr(socket, "AF_UNIX", -1)
"""The Unix socket address family, looked up rather than named.

Mirrors the same lookup in `ipc.py`: CPython does not define
`socket.AF_UNIX` on Windows, and naming it would break a Windows type check
for a code path no Windows machine runs (COSMIC is a Linux compositor).
Where it is missing this is -1, and the connection attempt fails with an
`OSError` rather than an `AttributeError`."""

# -- core protocol (wayland.xml) -------------------------------------------
# Opcode numbering is the order requests/events appear in the XML. Requests and
# events are numbered independently; both start at zero.

_DISPLAY = 1
"""`wl_display`'s object id, fixed by the protocol."""

_DISPLAY_ERROR = 0
"""`wl_display.error` -- the compositor's last word on a protocol mistake."""

_SYNC = 0
_GET_REGISTRY = 1
_REGISTRY_BIND = 0
_REGISTRY_GLOBAL = 0
_REGISTRY_GLOBAL_REMOVE = 1
_CALLBACK_DONE = 0

# -- ext_foreign_toplevel_list_v1 ------------------------------------------
# The standard protocol COSMIC's info protocol extends. Only the request and
# event opcodes this client sends or reads are named.

_EFL_TOPLEVEL = 0
_EFL_FINISHED = 1
_EFH_DESTROY = 0
_EFH_CLOSED = 0
_EFH_DONE = 1
_EFH_TITLE = 2
_EFH_APP_ID = 3
_EFH_IDENTIFIER = 4

# -- zcosmic_toplevel_info_v1 / zcosmic_toplevel_handle_v1 -----------------

_ZTI_GET_COSMIC_TOPLEVEL = 1
_ZTH_DESTROY = 0
_ZTH_OUTPUT_ENTER = 4
_ZTH_OUTPUT_LEAVE = 5
_ZTH_STATE = 8
_ZTH_GEOMETRY = 9

# -- zcosmic_toplevel_manager_v1 -------------------------------------------

_ZTM_CLOSE = 1
_ZTM_ACTIVATE = 2
_ZTM_SET_MAXIMIZED = 3
_ZTM_UNSET_MAXIMIZED = 4
_ZTM_SET_MINIMIZED = 5
_ZTM_UNSET_MINIMIZED = 6

# -- state array entries, shared with ext_foreign_toplevel_list's own enum -

_STATE_MAXIMIZED = 0
_STATE_MINIMIZED = 1
_STATE_ACTIVATED = 2
_STATE_FULLSCREEN = 3

# -- wl_output (wayland.xml) -----------------------------------------------
# Bound so the toplevel geometry event -- emitted only relative to outputs the
# client has bound -- arrives at all, and so its output-relative x/y can be
# corrected with the output's own origin. geometry, mode, scale and name feed
# screens(); done and description are read and discarded.

_WOUT_GEOMETRY = 0
_WOUT_MODE = 1
_WOUT_DONE = 2
_WOUT_SCALE = 3
_WOUT_NAME = 4

_WOUT_MODE_CURRENT = 0x1
"""The wl_output.mode flag naming the mode currently in use."""

_WOUT_VERSION = 4
"""The wl_output version this client binds (the highest, for name/description)."""

# -- zxdg_output_manager_v1 / zxdg_output_v1 (xdg-output-unstable-v1) ------
# The only unprivileged source of an output's *logical* size, which is what
# `screens()` promises and what `wl_output` cannot express: wl_output.scale is
# an integer by protocol, so a 150% output reports 2 and the mode divided by
# it is wrong by the 1.333 ratio between them. xdg_output.logical_size is the
# compositor's own answer in the space windows are laid out in, fractional
# scales included, and needs no permission. Measured on cosmic-comp: at an
# actual 150% on a 1280x800 mode, logical_size is 853x533 where
# mode/wl_output.scale gives 640x400.

_ZXDG_OM_GET_XDG_OUTPUT = 1

_ZXDG_OUT_LOGICAL_POSITION = 0
_ZXDG_OUT_LOGICAL_SIZE = 1

_ZXDG_OUT_VERSION = 3
"""The xdg_output version this client binds.

v2 adds name/description and v3 deprecates `done` in favor of
wl_output.done; neither matters here, since only logical_size is read and
`_roundtrip` already waits for the whole burst. Bound at the highest so a
compositor offering less is still served by `min(..., advertised)`.
"""

# -- ext-image-copy-capture-v1 / ext-image-capture-source-v1 ---------------
# COSMIC's screen and window capture, verified live on Pop!_OS 24.04. The two
# source managers wrap an opaque ext_image_capture_source_v1; the copy-capture
# manager turns a source into a session that fills client buffers (see
# _capture_frame). Opcodes are the order requests/events appear in
# wayland-protocols (staging), v1.

_CC_CREATE_SESSION = 0
_OUTPUT_CREATE_SOURCE = 0
_TOPLEVEL_CREATE_SOURCE = 0
_SOURCE_DESTROY = 0
"""`ext_image_capture_source_v1.destroy` -- the opaque handle both source
managers wrap has no other request, the same single-purpose shape as the
session and frame objects below, both of which really do put `destroy` at 0."""
_CCS_CREATE_FRAME = 0
_CCS_DESTROY = 1
_CCS_BUFFER_SIZE = 0
_CCS_SHM_FORMAT = 1
_CCS_DONE = 4
_CCS_STOPPED = 5
"""The capture session ended before, or instead of, handing over a frame.

The protocol names three reasons: the capture source was destroyed, the user
ended the capture, or an unrecoverable runtime error. Arriving *before*
`done` is the case worth naming, because no frame object exists yet to carry
a `failed` event -- so with this unhandled the negotiation loop simply waited
for a message that was never coming and surfaced ten seconds later as a bare
socket timeout.
"""
_CCF_DESTROY = 0
_CCF_ATTACH_BUFFER = 1
_CCF_DAMAGE_BUFFER = 2
_CCF_CAPTURE = 3
_CCF_READY = 3
_CCF_FAILED = 4

# -- wl_shm / wl_shm_pool / wl_buffer --------------------------------------
_SHM_CREATE_POOL = 0
_SHM_POOL_CREATE_BUFFER = 0
_SHM_POOL_DESTROY = 1
_BUFFER_DESTROY = 0

# The 8-bit shm formats COSMIC advertises, both BGR order: the low byte is R,
# so a pixel is [R, G, B, A/X] in memory. The 10-bit variants ('AB30'/'XB30')
# are skipped in favor of these; either 8-bit one decodes identically.
_SHM_8BIT_FORMATS = frozenset({0x34324241, 0x34324258})  # ABGR8888, XBGR8888

_REFRESH_DRAIN = 0.2
"""Seconds to wait for cosmic-comp's rate-limited refresh to deliver the
initial state and geometry. cosmic-comp caps that cycle at 150 ms (src/lib.rs),
so 200 ms covers one cycle without ever feeling like a hang."""


def _pad(length: int) -> int:
    """Bytes of padding needed to reach the next 4-byte word boundary."""
    return (4 - (length & 3)) & 3


def _encode(object_id: int, opcode: int, fields: list[tuple[str, object]]) -> bytes:
    """Marshal one Wayland message.

    `fields` is a list of `(kind, value)` pairs; `kind` is one of "u" (uint),
    "i" (int), "o" (object), "n" (new_id) or "s" (string). Only the kinds the
    COSMIC requests use are needed -- no arrays or fds are ever sent.

    The header's second word packs the total message length in *bytes* (the
    8-byte header included) above the opcode -- libwayland writes
    `size << 16 | opcode` with `size` in bytes, not words. Getting this wrong
    makes every message a protocol error; a live run against COSMIC caught it
    where the socketpair test could not, because its fake used the same words.
    """
    body = bytearray()
    for kind, value in fields:
        if kind in ("u", "o", "n"):
            body += struct.pack("<I", value)
        elif kind == "i":
            body += struct.pack("<i", value)
        elif kind == "s":
            raw = cast(str, value).encode("utf-8") + b"\0"
            body += struct.pack("<I", len(raw))
            body += raw
            body += b"\0" * _pad(len(raw))
        else:
            raise ValueError(f"unknown wire field kind {kind!r}")
    size = 8 + len(body)
    return struct.pack("<II", object_id, (size << 16) | opcode) + bytes(body)


def _bgr_rows(raw: bytes, width: int, height: int) -> Iterator[bytes]:
    """Yield RGB scanlines from a BGR-order 32bpp capture buffer.

    COSMIC's 8-bit shm formats store each pixel as [R, G, B, A/X], so a
    stride-3 scanline is the buffer's bytes 0, 1 and 2 of every 4. Slicing
    rather than a per-pixel loop keeps a 4K capture from spending a second in
    Python on the color shuffle.
    """
    stride = width * 4
    for y in range(height):
        row = raw[y * stride : (y + 1) * stride]
        out = bytearray(width * 3)
        out[0::3] = row[0::4]
        out[1::3] = row[1::4]
        out[2::3] = row[2::4]
        yield bytes(out)


def _crop_bgra(
    raw: bytes, width: int, height: int, x: int, y: int, rw: int, rh: int
) -> bytes:
    """Crop a buffer-relative (x, y, rw, rh) out of a 32bpp BGRA buffer.

    Raises for a rectangle that would fall outside the captured output; a
    caller asking for a region a single-output capture cannot cover is a
    capability gap, not something to silently return a plausible-looking
    image of the wrong thing for.
    """
    if x < 0 or y < 0 or x + rw > width or y + rh > height:
        raise CapabilityUnsupported(
            Capability.SCREEN_CAPTURE,
            "cosmic",
            f"region {(x, y, rw, rh)} extends outside the captured "
            f"{width}x{height} output",
        )
    stride = width * 4
    out = bytearray(rw * rh * 4)
    for row in range(rh):
        src = (y + row) * stride + x * 4
        dst = row * rw * 4
        out[dst : dst + rw * 4] = raw[src : src + rw * 4]
    return bytes(out)


class _Reader:
    """Unmarshal arguments from one received message payload."""

    __slots__ = ("_data", "_off")

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._off = 0

    def uint(self) -> int:
        value = struct.unpack_from("<I", self._data, self._off)[0]
        self._off += 4
        return value

    def int_(self) -> int:
        value = struct.unpack_from("<i", self._data, self._off)[0]
        self._off += 4
        return value

    def obj(self) -> int:
        """An object reference, which is a uint32 on the wire."""
        return self.uint()

    def string(self) -> str:
        length = self.uint()
        raw = self._data[self._off : self._off + length]
        self._off += length + _pad(length)
        return raw.rstrip(b"\0").decode("utf-8", "replace")

    def u32_array(self) -> list[int]:
        """An array of uint32 -- the state and capabilities event's shape."""
        length = self.uint()
        raw = self._data[self._off : self._off + length]
        self._off += length + _pad(length)
        return list(struct.unpack("<" + "I" * (length // 4), raw))


class _Toplevel:
    """One window's accumulated properties, across its two protocol handles."""

    __slots__ = (
        "_outputs",
        "app_id",
        "closed",
        "cosmic",
        "geometry_output",
        "identifier",
        "local_geometry",
        "outputs",
        "states",
        "title",
    )

    def __init__(self, outputs: dict[int, _Output] | None = None) -> None:
        self.title = ""
        self.app_id = ""
        self.identifier: str | None = None
        self.states: set[int] = set()
        self.local_geometry: tuple[int, int, int, int] | None = None
        """The rectangle as the geometry event gave it: relative to its output."""
        self.geometry_output: int | None = None
        """The wl_output that rectangle is relative to."""
        self._outputs = outputs if outputs is not None else {}
        self.outputs: set[int] = set()
        self.cosmic: int | None = None
        """The zcosmic_toplevel_handle_v1 id, once `get_cosmic_toplevel` is sent."""
        self.closed = False

    @property
    def geometry(self) -> tuple[int, int, int, int] | None:
        """The rectangle in absolute screen coordinates, or None if unreported.

        Computed on every read rather than when the geometry event arrived,
        because the origin it is computed *from* can change afterwards:
        `wl_output.geometry` is re-sent whenever an output's properties
        change, so moving a monitor in the display settings, or a hotplug
        that re-lays-out the desktop, moves every window on it without any
        toplevel saying so. Adding the origin once, at event time, left the
        cached answer silently offset by the difference -- and a stale
        rectangle is the input to `window_at` hit-testing and to every
        `click_element`, so it does not read as a geometry bug, it reads as
        clicks landing in the wrong place.
        """
        if self.local_geometry is None:
            return None
        x, y, width, height = self.local_geometry
        # geometry_output is set beside local_geometry and so is never None
        # here, but the two are separate fields and mypy reads them as such.
        output = (
            None
            if self.geometry_output is None
            else self._outputs.get(self.geometry_output)
        )
        origin_x, origin_y = (output.x, output.y) if output else (0, 0)
        return (x + origin_x, y + origin_y, width, height)


class _Output:
    """One bound wl_output's properties: origin, size, scale and name.

    Two coordinate spaces meet here, and they only coincide at scale 1:
    `x`/`y` come from `wl_output.geometry`, which positions outputs in the
    compositor's *logical* global space -- the space toplevel geometry,
    hit-testing and capture regions all live in -- while `width`/`height`
    come from the current `wl_output.mode`, which is *physical* hardware
    pixels. Any math that compares a region against this output's extent
    must use `logical_width`/`logical_height`; the physical size is for
    sizing buffers and crops.
    """

    __slots__ = (
        "height",
        "logical",
        "logical_pos",
        "name",
        "scale",
        "transform",
        "width",
        "x",
        "y",
    )

    def __init__(self) -> None:
        self.x = 0
        self.y = 0
        self.width = 0
        self.height = 0
        self.scale = 1
        self.name = ""
        self.transform = 0
        """`wl_output.geometry`'s transform: 0 normal, 1/2/3 the quarter and
        half turns, 4-7 those flipped. The odd values exchange the axes, so
        the mode and the logical size are not measured the same way round --
        see `oriented_mode`."""
        self.logical_pos: tuple[int, int] | None = None
        """`xdg_output.logical_position`, or None where that protocol is absent.

        The one honest origin source on compositors that leave
        `wl_output.geometry`'s x/y at (0, 0) -- measured on sway (headless,
        two outputs, one moved to (-1000, -50)): geometry reported both
        origins as (0, 0) while `logical_position` carried the layout.
        cosmic-comp fills both and they agree there, which is why an
        earlier version discarded this event; `logical_x`/`logical_y`
        prefer it exactly as `logical_width` prefers `logical_size`.
        """
        self.logical: tuple[int, int] | None = None
        """`xdg_output.logical_size`, or None where that protocol is absent.

        The compositor's own logical size, preferred over dividing the mode
        by `wl_output.scale` because it is exact at a fractional scale where
        that division cannot be. None rather than a guess: a compositor
        without `zxdg_output_manager_v1` leaves this unanswerable, and the
        integer division is then the best available answer rather than a
        worse one than usual.
        """

    @property
    def oriented_mode(self) -> tuple[int, int]:
        """The mode's size in the orientation `logical_size` is measured in.

        `wl_output.mode` reports the panel as the hardware scans it; a
        transform is applied *after* that, and `xdg_output.logical_size`
        is in the transformed space. On a quarter turn the two are on
        different axes, so comparing them directly reads a 1920x1080 output
        turned 90 degrees at 100% as scale 1.78 -- `1920 / 1080` -- and
        every crop derived from it comes out that much too large, or
        negative near the far edge. Swapped here once, so the scale and the
        fallback division both ask the question the right way round.

        `windows._quarter_turned` decides which transforms swap, and is the
        same rule `displayconfig.logical_monitors` applies to Mutter's.
        """
        from .windows import _quarter_turned

        if _quarter_turned(self.transform):
            return self.height, self.width
        return self.width, self.height

    @property
    def logical_x(self) -> int:
        """The origin's x in the global logical space, from xdg_output first.

        See `logical_pos` for the compositor split this covers; the
        fallback is `wl_output.geometry`'s x, which is the measured right
        answer on cosmic-comp and the only answer without xdg_output.
        """
        if self.logical_pos is not None:
            return self.logical_pos[0]
        return self.x

    @property
    def logical_y(self) -> int:
        """`logical_x`'s vertical twin, same sources."""
        if self.logical_pos is not None:
            return self.logical_pos[1]
        return self.y

    @property
    def logical_width(self) -> int:
        """The width in logical units, from xdg_output where it is offered.

        **`xdg_output.logical_size` first, and it is the whole reason a
        fractional scale works here now.** `wl_output.scale` is an integer
        by protocol, so an output at an actual 150% reports **2** -- the
        ceiling, not 1.5 -- and the mode divided by it answered 640x400
        where the compositor's real logical space was 853x533, out by the
        1.333 ratio between the two. The window list said so independently
        in the same breath: a COSMIC Terminal window on that desktop
        reported a geometry 852 units wide at x=1, which a 640-wide screen
        cannot hold. `zxdg_output_manager_v1` publishes the logical size
        directly, needs no permission, and is exact at any scale -- so it
        is asked first, and every crop derived from this size is right at
        150% as well as at 200%.

        **The division is the fallback, not the answer**, for a compositor
        that advertises no `zxdg_output_manager_v1`. Floored rather than
        rounded, so every logical rectangle that passes a containment check
        against this size scales to a physical crop the buffer can actually
        serve. What floor drops is a sliver narrower than one logical unit
        at the far edge -- an edge the buffer could not cover a whole
        logical pixel of anyway. Deliberately not the `round()` that
        `windows._logical` (shared by Hyprland and kscreen) uses: it answers "what
        does the compositor lay windows out in", measured, and nothing crops
        against them, where a size this one over-reports by a pixel would be
        a crop running past the end of the buffer. The `max` guards a
        nonsense scale from a broken compositor. On that path a fractional
        scale is still described wrongly, for the protocol reason above.

        At 200% the integer was exact either way, which is why the whole
        scaled-capture path measured correct before this existed (live on
        COSMIC, 1280x800 at scale 2: a 100x80 logical region crops to
        200x160 with every sampled pixel matching the full buffer).
        """
        if self.logical is not None:
            return self.logical[0]
        return self.oriented_mode[0] // max(self.scale, 1)

    @property
    def logical_height(self) -> int:
        """`logical_width`'s vertical twin, same source and same fallback."""
        if self.logical is not None:
            return self.logical[1]
        return self.oriented_mode[1] // max(self.scale, 1)

    @property
    def effective_scale(self) -> float:
        """The real scale factor, fractional where the output has one.

        The ratio the mode and the logical size actually stand in, rather
        than `wl_output.scale`'s integer: 1.5 for a 150% output that field
        can only call 2. Falls back to the integer where xdg_output is
        absent or either size is still unknown, so the invariant callers
        rely on -- `logical_width * scale` recovers the physical width, up
        to the pixel a floor dropped -- holds on both paths.
        """
        mode_width = self.oriented_mode[0]
        if self.logical is not None and self.logical[0] > 0 and mode_width > 0:
            return mode_width / self.logical[0]
        return float(max(self.scale, 1))


class _CaptureEnded(OSError):
    """The compositor ended one capture; the connection is still good.

    An `OSError` so it stays what this connection raises, and its own type
    because what was being captured going away is not the mechanism failing.
    """


class _CosmicConnection:
    """A minimal synchronous Wayland client for COSMIC's toplevel globals.

    Owns the socket, allocates object ids, performs the registry handshake,
    and turns the compositor's push events into a dict of `_Toplevel` records.
    Each public read drains any pending events with a `wl_display.sync`
    round-trip, so queries see the compositor's latest state.
    """

    def __init__(self, sock: socket.socket, outputs_only: bool = False) -> None:
        self._sock = sock
        self._next_id = 1
        self._globals: dict[int, tuple[str, int]] = {}
        self._toplevels: dict[int, _Toplevel] = {}
        self._cosmic_handle: dict[int, int] = {}
        self._outputs: dict[int, _Output] = {}
        # zxdg_output_v1 id -> the wl_output id it describes, so a
        # logical_size event reaches the right _Output.
        self._xdg_outputs: dict[int, int] = {}
        self._xdg_manager = 0
        # Registry name -> wl_output id: a removal names only the former.
        self._output_names: dict[int, int] = {}
        # Set once the handshake has bound the outputs it found; one
        # advertised after that has just been plugged in.
        self._outputs_bound = False
        self._output_arrived = False
        self._registry = 0
        self._info = 0
        self._manager = 0
        self._list = 0
        self._seat = 0
        self._shm = 0
        self._capture_mgr = 0
        self._output_capture_mgr = 0
        self._toplevel_capture_mgr = 0
        self._events: list[tuple[str, int]] = []
        """Window changes queued for `window_events` consumers -- only while
        `_subscribers` is nonzero. Every public read drives the dispatch loop,
        so an ungated queue grew on every `_refresh()` round-trip for the life
        of a session that never subscribed, and a later subscriber replayed
        that whole stale backlog as if it had just happened."""
        self._subscribers = 0
        """How many `window_events`/`wait_for_window` consumers are active."""
        self._handshake(outputs_only)

    # -- wire primitives ---------------------------------------------------

    def _allocate(self, interface: str) -> int:
        """The next client-allocated object id.

        `interface` is accepted and unused so call sites name what they are
        creating; the id itself is just the next sequential value.
        """
        self._next_id += 1
        return self._next_id

    def _send(
        self, object_id: int, opcode: int, fields: list[tuple[str, object]]
    ) -> None:
        self._sock.sendall(_encode(object_id, opcode, fields))

    def _send_fd(
        self, object_id: int, opcode: int, fields: list[tuple[str, object]], fd: int
    ) -> None:
        """Send one message whose payload carries a file descriptor.

        `wl_shm.create_pool` takes its fd out-of-band over SCM_RIGHTS, with no
        fd field in the message body itself, which is why `_encode` does not
        know the kind.
        """
        self._sock.sendmsg(
            [_encode(object_id, opcode, fields)],
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))],
        )

    def _recv_exact(self, count: int) -> bytes:
        chunks = []
        remaining = count
        while remaining:
            chunk = self._sock.recv(remaining)
            if not chunk:
                raise OSError("the compositor closed the Wayland connection")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _recv_message(self) -> tuple[int, int, bytes]:
        header = self._recv_exact(8)
        object_id, size_opcode = struct.unpack("<II", header)
        size = size_opcode >> 16
        opcode = size_opcode & 0xFFFF
        payload = self._recv_exact(size - 8)
        return object_id, opcode, payload

    def _roundtrip(self) -> None:
        """Flush a sync and read until its callback completes.

        Dispatching as it goes: Wayland events are ordered, so every event the
        compositor had queued before seeing the sync arrives before the
        callback's `done`.
        """
        callback = self._allocate("wl_callback")
        self._send(_DISPLAY, _SYNC, [("n", callback)])
        while True:
            object_id, opcode, payload = self._recv_message()
            if object_id == callback and opcode == _CALLBACK_DONE:
                return
            self._handle(object_id, opcode, payload)

    # -- handshake ---------------------------------------------------------

    def _bind(self, interface: str, version: int) -> int:
        """Bind one advertised global, or 0 if this compositor lacks it."""
        for name, (iface, advertised) in self._globals.items():
            if iface == interface:
                object_id = self._allocate(interface)
                self._send(
                    self._registry,
                    _REGISTRY_BIND,
                    [
                        ("u", name),
                        ("s", interface),
                        ("u", min(version, advertised)),
                        ("n", object_id),
                    ],
                )
                return object_id
        return 0

    def _advertised_version(self, interface: str) -> int:
        for iface, advertised in self._globals.values():
            if iface == interface:
                return advertised
        return 0

    def _bind_outputs(self) -> None:
        """Bind one wl_output object per advertised output, origin unknown.

        cosmic-comp only emits a toplevel's geometry (and output_enter)
        relative to outputs this client has bound -- a client that binds none
        receives no geometry at all -- and the geometry event's x/y are
        output-relative. Each bound output's own origin, read from
        wl_output.geometry, is added back later to make the reported
        coordinates absolute.
        """
        for name, (interface, advertised) in list(self._globals.items()):
            if interface == "wl_output":
                self._bind_output(name, advertised)
        self._outputs_bound = True

    def _bind_output(self, name: int, advertised: int) -> int:
        """Bind the wl_output advertised as `name`, and return its object id."""
        object_id = self._allocate("wl_output")
        self._send(
            self._registry,
            _REGISTRY_BIND,
            [
                ("u", name),
                ("s", "wl_output"),
                ("u", min(_WOUT_VERSION, advertised)),
                ("n", object_id),
            ],
        )
        self._outputs[object_id] = _Output()
        self._output_names[name] = object_id
        return object_id

    def _output_gone(self, name: int) -> None:
        """Forget the output that was advertised as `name`, if it was one."""
        object_id = self._output_names.pop(name, None)
        if object_id is None:
            return
        del self._outputs[object_id]
        for xdg_id, output_id in list(self._xdg_outputs.items()):
            if output_id == object_id:
                del self._xdg_outputs[xdg_id]
        for toplevel in self._toplevels.values():
            toplevel.outputs.discard(object_id)

    def _bind_xdg_outputs(self) -> None:
        """Ask for each bound output's logical size, where the protocol exists.

        Called after `_bind_outputs`, because `get_xdg_output` takes a
        wl_output this client has already bound. A compositor advertising no
        `zxdg_output_manager_v1` leaves `_Output.logical` at None and
        `logical_width` falls back to dividing the mode -- which is what
        every COSMIC release before this did, and is still correct at an
        integer scale.
        """
        self._xdg_manager = self._bind("zxdg_output_manager_v1", _ZXDG_OUT_VERSION)
        for output_id in list(self._outputs):
            self._bind_xdg_output(output_id)

    def _bind_xdg_output(self, output_id: int) -> None:
        """Ask for one bound output's logical size, where that can be asked."""
        if not self._xdg_manager:
            return
        xdg_id = self._allocate("zxdg_output_v1")
        self._send(
            self._xdg_manager,
            _ZXDG_OM_GET_XDG_OUTPUT,
            [("n", xdg_id), ("o", output_id)],
        )
        self._xdg_outputs[xdg_id] = output_id

    def _handshake(self, outputs_only: bool = False) -> None:
        self._registry = self._allocate("wl_registry")
        self._send(_DISPLAY, _GET_REGISTRY, [("n", self._registry)])
        self._roundtrip()  # fills self._globals from the registry.global events

        if outputs_only:
            # The output half of the handshake alone -- wl_output and
            # xdg_output are core/stable globals every compositor serves, so
            # this path asks nothing COSMIC-specific and never raises over a
            # missing toplevel protocol. What `wayland_layout_size` rides:
            # the layout probe for a compositor with no CLI of its own.
            self._bind_outputs()
            self._bind_xdg_outputs()
            # One round trip collects geometry/mode/scale and the xdg
            # logical sizes: the events answer the binds just sent, so they
            # are all ordered before the sync's done.
            self._roundtrip()
            return

        self._info = self._bind("zcosmic_toplevel_info_v1", 3)
        self._manager = self._bind("zcosmic_toplevel_manager_v1", 4)
        self._list = self._bind("ext_foreign_toplevel_list_v1", 1)
        self._seat = self._bind("wl_seat", 1)
        # Capture is optional: an older COSMIC without the copy-capture
        # protocols still gets window control, just no screenshots.
        self._shm = self._bind("wl_shm", 2)
        self._capture_mgr = self._bind("ext_image_copy_capture_manager_v1", 1)
        self._output_capture_mgr = self._bind(
            "ext_output_image_capture_source_manager_v1", 1
        )
        self._toplevel_capture_mgr = self._bind(
            "ext_foreign_toplevel_image_capture_source_manager_v1", 1
        )
        self._bind_outputs()
        self._bind_xdg_outputs()

        if not self._info or not self._manager or not self._list:
            raise OSError(
                "this compositor does not advertise COSMIC's window protocols"
            )
        if self._advertised_version("zcosmic_toplevel_info_v1") < 2:
            raise OSError(
                "this compositor's zcosmic_toplevel_info_v1 predates version 2, "
                "where geometry was added"
            )
        self._sync_toplevels()
        # The initial listing's own `toplevel`/`title` events describe windows
        # that already existed when this connection opened -- not changes a
        # window_events() subscriber should see. No subscriber can exist yet,
        # so `_record_event` has already dropped them; this used to be an
        # explicit `_events.clear()` here, and the intent is now enforced for
        # *every* unsubscribed round-trip, not just the handshake's.

    def _sync_toplevels(self) -> None:
        """Drain events and request COSMIC handles for any new toplevels.

        `get_cosmic_toplevel` is sent only after the foreign handle exists, so
        this loops until a pass adds no new handles. Bounded: a compositor that
        kept announcing toplevels forever would otherwise spin. The initial
        state and geometry for those new handles are then emitted on
        cosmic-comp's rate-limited refresh cycle, not in reply to
        `get_cosmic_toplevel`, so a request pass is followed by a bounded wait
        for the properties to land.
        """
        self._drop_closed()
        requested = False
        for _ in range(4):
            self._roundtrip()
            pending = [
                handle
                for handle, toplevel in self._toplevels.items()
                if toplevel.cosmic is None and not toplevel.closed
            ]
            if self._output_arrived:
                # Bound while that round trip was being read, so what
                # describes it is still to come.
                self._output_arrived = False
                if not pending:
                    continue
            if not pending:
                break
            requested = True
            for handle in pending:
                cosmic = self._allocate("zcosmic_toplevel_handle_v1")
                self._toplevels[handle].cosmic = cosmic
                self._cosmic_handle[cosmic] = handle
                self._send(
                    self._info,
                    _ZTI_GET_COSMIC_TOPLEVEL,
                    [("n", cosmic), ("o", handle)],
                )
        if requested:
            self._wait_for_properties()

    def _drop_closed(self) -> None:
        """Destroy the handles of windows that have closed.

        Both sides keep a closed window's objects until this client destroys
        them, so a long session grew by two for every window it ever saw. One
        an unread event still names is left for the next pass.
        """
        unread = {handle for _, handle in self._events}
        for handle, toplevel in list(self._toplevels.items()):
            if not toplevel.closed or handle in unread:
                continue
            if toplevel.cosmic is not None:
                self._cosmic_handle.pop(toplevel.cosmic, None)
                self._send(toplevel.cosmic, _ZTH_DESTROY, [])
            self._send(handle, _EFH_DESTROY, [])
            del self._toplevels[handle]

    def _wait_for_properties(self) -> None:
        """Wait (bounded) for the refresh cycle to deliver state and geometry.

        cosmic-comp sends each toplevel's initial `state` and `geometry` from
        its rate-limited refresh loop (capped at 150 ms), not in reply to
        `get_cosmic_toplevel`, so the sync round-trips above complete before
        the properties land. Block until every non-closed toplevel has a
        geometry -- the last property to arrive -- or `_REFRESH_DRAIN` seconds
        pass, dispatching events as they arrive. Returns immediately when
        nothing is missing, so a window that never reports geometry costs one
        bounded wait, not one per refresh.
        """
        deadline = time.monotonic() + _REFRESH_DRAIN
        while True:
            if all(
                toplevel.closed or toplevel.geometry is not None
                for toplevel in self._toplevels.values()
            ):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            readable, _, _ = select.select([self._sock], [], [], remaining)
            if not readable:
                return
            object_id, opcode, payload = self._recv_message()
            self._handle(object_id, opcode, payload)

    def _wait_for_event(self, timeout: float | None) -> bool:
        """Read until a window event is queued, or `timeout` seconds pass.

        Returns True if an event is now in `_events`; the caller drains it.
        `timeout` of None blocks until an event arrives.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._events:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            readable, _, _ = select.select([self._sock], [], [], remaining)
            if not readable:
                return False
            object_id, opcode, payload = self._recv_message()
            self._handle(object_id, opcode, payload)
        return True

    def _subscribe(self) -> None:
        """Begin queueing window changes for one more consumer.

        The first subscriber finds the queue empty -- cleared here and at the
        last `_unsubscribe`, and never appended to in between -- so a
        subscription only ever sees changes dispatched from its own start
        onward: the fresh-stream contract sway and gnomeshell get from
        opening their subscription at call time. Nested (`wait_for_window`
        holds one around its inner `window_events`) the count just rises, and
        changes collected under the outer subscription survive for the inner
        consumer.
        """
        if self._subscribers == 0:
            self._events.clear()
        self._subscribers += 1

    def _unsubscribe(self) -> None:
        """One consumer is done; the last one out discards the leftovers.

        A consumer that stops mid-backlog (a `wait_for_window` that matched
        on the first of three queued changes) must not leave the rest behind
        for an unrelated later subscription to replay.
        """
        self._subscribers = max(self._subscribers - 1, 0)
        if self._subscribers == 0:
            self._events.clear()

    # -- event dispatch ----------------------------------------------------

    def _handle(self, object_id: int, opcode: int, payload: bytes) -> None:
        if object_id == _DISPLAY:
            self._handle_display(opcode, payload)
            return
        if object_id == self._registry:
            if opcode == _REGISTRY_GLOBAL:
                reader = _Reader(payload)
                name = reader.uint()
                interface = reader.string()
                version = reader.uint()
                self._globals[name] = (interface, version)
                if interface == "wl_output" and self._outputs_bound:
                    self._bind_xdg_output(self._bind_output(name, version))
                    self._output_arrived = True
            elif opcode == _REGISTRY_GLOBAL_REMOVE:
                name = _Reader(payload).uint()
                self._globals.pop(name, None)
                self._output_gone(name)
            return
        if object_id == self._list:
            self._handle_list(opcode, payload)
            return
        if object_id in self._toplevels:
            self._handle_foreign(object_id, opcode, payload)
            return
        if object_id in self._outputs:
            self._handle_output(object_id, opcode, payload)
            return
        if object_id in self._xdg_outputs:
            self._handle_xdg_output(object_id, opcode, payload)
            return
        if object_id in self._cosmic_handle:
            self._handle_cosmic(object_id, opcode, payload)

    def _handle_display(self, opcode: int, payload: bytes) -> None:
        """Raise what `wl_display.error` says, and ignore `delete_id`.

        A protocol error is the compositor's last word before it stops
        talking: it names the object, a per-interface error code and a
        human-readable message, and then nothing else on the connection will
        ever be answered. Messages for `wl_display` used to fall off the end
        of `_handle` unread, so all of that was dropped and the failure
        surfaced at the *next* read as the generic closed-connection
        `OSError` -- "the compositor closed the connection", which says
        nothing about what this client got wrong. Raising here puts the
        compositor's own sentence in front of whoever has to fix it.

        `delete_id` is ordinary bookkeeping (an id the server has released
        for reuse) and this client allocates ids monotonically without
        reusing them, so there is nothing to do with it.
        """
        if opcode != _DISPLAY_ERROR:
            return
        reader = _Reader(payload)
        object_id = reader.obj()
        code = reader.uint()
        message = reader.string()
        raise PyGUITestError(
            f"cosmic-comp refused this client: {message} "
            f"(object {object_id}, code {code})"
        )

    def _record_event(self, change: str, handle: int) -> None:
        """Queue one window change -- but only for a live subscriber.

        Every public read drives the dispatch loop, so recording
        unconditionally meant each `_refresh()` round-trip grew `_events`
        for the whole life of a session that never subscribed, and handed a
        later subscriber the entire stale history as if it were news. With
        nobody subscribed the change has already done its real work -- the
        toplevel record is updated -- and the notification is dropped.
        """
        if self._subscribers:
            self._events.append((change, handle))

    def _handle_list(self, opcode: int, payload: bytes) -> None:
        if opcode == _EFL_TOPLEVEL:
            handle = _Reader(payload).uint()
            self._toplevels[handle] = _Toplevel(self._outputs)
            self._record_event("new", handle)
        # _EFL_FINISHED -- the compositor saying this list object will emit
        # no more events -- is read and discarded, the way the unhandled
        # wl_output opcodes are. It used to set a `self._finished` flag that
        # nothing anywhere read, which looked like handled staleness: a
        # reader finding the flag could reasonably build on it, or assume
        # the frozen `_toplevels` dict was being detected as stale
        # somewhere, when in truth the event carries no work for this
        # backend -- the records it already holds stay the best available
        # answer either way.

    def _handle_foreign(self, object_id: int, opcode: int, payload: bytes) -> None:
        toplevel = self._toplevels[object_id]
        reader = _Reader(payload)
        if opcode == _EFH_CLOSED:
            toplevel.closed = True
            self._record_event("close", object_id)
        elif opcode == _EFH_TITLE:
            toplevel.title = reader.string()
            self._record_event("title", object_id)
        elif opcode == _EFH_APP_ID:
            toplevel.app_id = reader.string()
        elif opcode == _EFH_IDENTIFIER:
            toplevel.identifier = reader.string()

    def _handle_cosmic(self, object_id: int, opcode: int, payload: bytes) -> None:
        foreign = self._cosmic_handle[object_id]
        toplevel = self._toplevels.get(foreign)
        if toplevel is None:
            return
        reader = _Reader(payload)
        if opcode == _ZTH_STATE:
            toplevel.states = set(reader.u32_array())
        elif opcode == _ZTH_GEOMETRY:
            # Kept output-relative, exactly as the event gave it, with the
            # output it belongs to beside it; `_Toplevel.geometry` adds the
            # origin at read time so a later output move is picked up.
            toplevel.geometry_output = reader.obj()
            toplevel.local_geometry = (
                reader.int_(),
                reader.int_(),
                reader.int_(),
                reader.int_(),
            )
        elif opcode == _ZTH_OUTPUT_ENTER:
            toplevel.outputs.add(reader.obj())
        elif opcode == _ZTH_OUTPUT_LEAVE:
            toplevel.outputs.discard(reader.obj())

    def _handle_output(self, object_id: int, opcode: int, payload: bytes) -> None:
        """Record geometry, mode, scale and name; ignore done/description.

        `mode` reports every mode the output supports, so only the one flagged
        `current` updates the size `screens()` reports.
        """
        output = self._outputs[object_id]
        reader = _Reader(payload)
        if opcode == _WOUT_GEOMETRY:
            output.x, output.y = reader.int_(), reader.int_()
            # The rest of wl_output.geometry, read rather than skipped so the
            # transform at the end of it can be had: physical millimetres,
            # subpixel order, make and model. The transform decides whether
            # the mode and `xdg_output.logical_size` are even on the same
            # axes -- see `_Output.oriented_mode`.
            reader.int_(), reader.int_(), reader.int_()
            reader.string(), reader.string()
            output.transform = reader.int_()
        elif opcode == _WOUT_MODE:
            flags = reader.uint()
            width, height = reader.int_(), reader.int_()
            if flags & _WOUT_MODE_CURRENT:
                output.width, output.height = width, height
        elif opcode == _WOUT_SCALE:
            output.scale = reader.int_()
        elif opcode == _WOUT_NAME:
            output.name = reader.string()

    def _handle_xdg_output(self, object_id: int, opcode: int, payload: bytes) -> None:
        """Record the compositor's own logical size for one output.

        `logical_position` is recorded too -- into `logical_pos`, never
        onto `x`/`y`. This backend's own toplevel corrections stay on
        `wl_output.geometry`'s origin, the source they were measured
        against on cosmic-comp (where the two agree); what needs the xdg
        spelling is `wayland_layout_size`, because sway leaves geometry's
        x/y at (0, 0) and publishes the layout only here -- measured on a
        headless two-output session, where discarding it read a moved
        output as sitting at the corner.
        """
        output = self._outputs.get(self._xdg_outputs[object_id])
        if output is None:
            return
        reader = _Reader(payload)
        if opcode == _ZXDG_OUT_LOGICAL_POSITION:
            output.logical_pos = (reader.int_(), reader.int_())
            return
        if opcode == _ZXDG_OUT_LOGICAL_SIZE:
            width, height = reader.int_(), reader.int_()
            # A compositor still settling an output can send 0 before the
            # real size; that would make every crop check fail closed.
            if width > 0 and height > 0:
                output.logical = (width, height)

    # -- capture -----------------------------------------------------------

    def _create_output_source(self, output_id: int) -> int:
        """An ext_image_capture_source_v1 for one wl_output."""
        source = self._allocate("ext_image_capture_source_v1")
        self._send(
            self._output_capture_mgr,
            _OUTPUT_CREATE_SOURCE,
            [("n", source), ("o", output_id)],
        )
        return source

    def _create_toplevel_source(self, handle: int) -> int:
        """An ext_image_capture_source_v1 for one foreign toplevel handle."""
        source = self._allocate("ext_image_capture_source_v1")
        self._send(
            self._toplevel_capture_mgr,
            _TOPLEVEL_CREATE_SOURCE,
            [("n", source), ("o", handle)],
        )
        return source

    def _capture_frame(self, source_id: int) -> tuple[int, int, bytes]:
        """Capture one frame from `source_id`, returning (width, height, bgra).

        One pass through ext-image-copy-capture-v1: create a session over the
        source, read the buffer constraints, fill a memfd shm buffer, attach it
        to one frame, capture, and read the pixels back. Events for any other
        object are dispatched to `_handle` as they arrive, so the toplevel and
        output caches stay fresh during the wait.

        Takes ownership of `source_id`: both call sites in `capture()` create
        one just for this call and never touch it again, so this is also
        where it gets destroyed. Every protocol object this method allocates
        -- session, pool, buffer, frame, and `source_id` itself -- is
        destroyed here before returning or raising, child-before-parent
        (frame, then buffer, then pool, then session, then source); without
        this a long run calling `screenshot()` repeatedly leaked all of them
        on the compositor side, a shm pool the size of the screen included.
        """
        session = self._allocate("ext_image_copy_capture_session_v1")
        self._send(
            self._capture_mgr,
            _CC_CREATE_SESSION,
            [("n", session), ("o", source_id), ("u", 0)],
        )
        pending_destroy: list[tuple[int, int]] = [
            (session, _CCS_DESTROY),
            (source_id, _SOURCE_DESTROY),
        ]
        try:
            width = height = 0
            fmt = 0
            while True:
                object_id, opcode, payload = self._recv_message()
                if object_id == session:
                    reader = _Reader(payload)
                    if opcode == _CCS_BUFFER_SIZE:
                        width, height = reader.uint(), reader.uint()
                    elif opcode == _CCS_SHM_FORMAT:
                        fourcc = reader.uint()
                        if fmt == 0 and fourcc in _SHM_8BIT_FORMATS:
                            fmt = fourcc
                    elif opcode == _CCS_DONE:
                        break
                    elif opcode == _CCS_STOPPED:
                        raise _CaptureEnded(
                            "COSMIC ended the capture session before offering "
                            "a buffer format; the window or output being "
                            "captured most likely went away"
                        )
                    # dmabuf_device/dmabuf_format are ignored: this backend
                    # asks for shm, and the dmabuf offers are advisory.
                else:
                    self._handle(object_id, opcode, payload)
            if not width or not height or not fmt:
                raise OSError("COSMIC offered no 8-bit shm format for capture")

            stride = width * 4
            size = stride * height
            fd = os.memfd_create("pyguitest-cosmic-capture", 0)
            try:
                os.ftruncate(fd, size)
                pool = self._allocate("wl_shm_pool")
                self._send_fd(
                    self._shm, _SHM_CREATE_POOL, [("n", pool), ("i", size)], fd
                )
                pending_destroy.insert(0, (pool, _SHM_POOL_DESTROY))
                buffer = self._allocate("wl_buffer")
                self._send(
                    pool,
                    _SHM_POOL_CREATE_BUFFER,
                    [
                        ("n", buffer),
                        ("i", 0),
                        ("i", width),
                        ("i", height),
                        ("i", stride),
                        ("u", fmt),
                    ],
                )
                pending_destroy.insert(0, (buffer, _BUFFER_DESTROY))
                frame = self._allocate("ext_image_copy_capture_frame_v1")
                self._send(session, _CCS_CREATE_FRAME, [("n", frame)])
                pending_destroy.insert(0, (frame, _CCF_DESTROY))
                self._send(frame, _CCF_ATTACH_BUFFER, [("o", buffer)])
                self._send(
                    frame,
                    _CCF_DAMAGE_BUFFER,
                    [("i", 0), ("i", 0), ("i", width), ("i", height)],
                )
                self._send(frame, _CCF_CAPTURE, [])
                while True:
                    object_id, opcode, payload = self._recv_message()
                    if object_id == frame:
                        if opcode == _CCF_READY:
                            break
                        if opcode == _CCF_FAILED:
                            raise _CaptureEnded(
                                "COSMIC capture failed "
                                f"(reason {_Reader(payload).uint()})"
                            )
                        continue  # transform/damage/presentation_time: ignore
                    if object_id == session and opcode == _CCS_STOPPED:
                        # The protocol says a pending frame fails when its
                        # session stops, so `failed` above is the usual way
                        # this surfaces. Answering the session event too
                        # costs nothing and keeps the one ordering where it
                        # arrives alone from becoming another socket timeout.
                        raise _CaptureEnded(
                            "COSMIC ended the capture session while the frame "
                            "was being captured; the window or output being "
                            "captured most likely went away"
                        )
                    self._handle(object_id, opcode, payload)
                data = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ)
                try:
                    return width, height, bytes(data)
                finally:
                    data.close()
            finally:
                os.close(fd)
        finally:
            for object_id, opcode in pending_destroy:
                with contextlib.suppress(OSError):
                    self._send(object_id, opcode, [])

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.close()


_COSMIC_CAPABILITIES = frozenset(
    {
        Capability.SCREEN_INFO,
        Capability.WINDOW_LIST,
        Capability.WINDOW_STATE,
        Capability.WINDOW_GEOMETRY,
        Capability.WINDOW_ACTIVATE,
        Capability.WINDOW_MINIMIZE,
        Capability.WINDOW_MAXIMIZE,
        Capability.WINDOW_CLOSE,
        Capability.WINDOW_AT_POINT,
        Capability.WINDOW_EVENTS,
    }
)
"""What COSMIC's own protocols always serve.

SCREEN_CAPTURE and WINDOW_CAPTURE are added by the backend's `capabilities`
property when the copy-capture globals are present, since those are optional
on an older COSMIC. Not WINDOW_PLACEMENT/WINDOW_RESIZE (the protocols have no
move/resize request) and not WINDOW_PID (no pid is published)."""


class CosmicBackend(_WindowBackend):
    """Window control for COSMIC through its own Wayland protocols."""

    name = "cosmic"

    def __init__(self, connection: _CosmicConnection) -> None:
        """Drive `connection`, an already-handshaken Wayland client."""
        self._conn = connection

    @property
    def capabilities(self) -> CapabilitySet:
        """Window control, plus capture when the copy-capture globals exist."""
        caps = set(_COSMIC_CAPABILITIES)
        if self._conn._capture_mgr and self._conn._shm:
            if self._conn._output_capture_mgr and self._conn._outputs:
                caps.add(Capability.SCREEN_CAPTURE)
            if self._conn._toplevel_capture_mgr:
                caps.add(Capability.WINDOW_CAPTURE)
        return CapabilitySet(caps)

    def close(self) -> None:
        """Close the Wayland connection."""
        self._conn.close()

    def screens(self) -> list[Screen]:
        """Every output, in advertised order, sized in logical units.

        `Screen.width`/`height` promise the unit this backend's own
        `geometry()` works in, and on COSMIC that is the compositor's
        logical global space -- so the physical `wl_output.mode` size is
        divided by the output's scale here, where it used to be reported
        raw. At scale 1 the two are the same number, which is how the
        mismatch survived every live validation; at scale 2 the raw mode
        size described a screen twice as large as any window or region
        coordinate could ever reach -- measured live, where right-aligning
        a window by subtracting from `screens()[0].width` landed 640
        logical units, a full screen width, past the output's real edge.
        `scale` is the ratio the mode and the logical size actually stand
        in, so the physical size stays recoverable as `width * scale`, up
        to the pixel a floor dropped where the scale does not divide the
        mode exactly.

        **Fractional scales included**, which they were not before: the
        logical size comes from `xdg_output.logical_size` where the
        compositor offers `zxdg_output_manager_v1`, and `scale` is derived
        from it rather than read from `wl_output.scale` -- an integer field
        that reports 2 for a 150% output and made this answer 640x400 for
        a logical space of 853x533. See `_Output.logical_width`. Without
        that protocol both fall back to the integer, where a fractional
        scale is still described wrongly.
        """
        self.require(Capability.SCREEN_INFO)
        return [
            Screen(
                index=index,
                width=output.logical_width,
                height=output.logical_height,
                scale=output.effective_scale,
                name=output.name,
            )
            for index, output in enumerate(self._conn._outputs.values())
        ]

    def desktop_region(self) -> tuple[int, int, int, int] | None:
        """Every output's logical rectangle, merged into one bounding box.

        See `GUIBackend.desktop_region`, whose default -- None, meaning
        "capture starts at (0, 0) at one pixel per logical unit" -- is wrong
        on a scaled session and was named there as owed. A whole-desktop
        capture on COSMIC is device pixels, `scale` of them per logical
        unit, so `locate_image` reading that identity brought a match back
        off by exactly that factor. The logical rectangle answered here is
        what lets it derive the ratio from the image's own size.

        The corner is the smallest output origin rather than an assumed
        (0, 0): those origins are `wl_output.geometry`'s, which
        `_handle_xdg_output` records as agreeing with
        `xdg_output.logical_position`, and nothing in the protocol promises
        the layout is normalized to the corner the way Mutter's is. On the
        ordinary single-output desktop both readings are the same number.
        (The merge itself is `base.layout_region`, shared with the four
        backends that have since joined this one there -- sway proved the
        un-normalized case on a real layout, where COSMIC's protocol only
        declines to promise it.)

        None when no output has been advertised -- there is no rectangle to
        describe then, and a guessed one would be worse than the identity
        reading the default leaves in place.
        """
        self.require(Capability.SCREEN_INFO)
        return layout_region(
            (
                output.x,
                output.y,
                output.logical_width,
                output.logical_height,
            )
            for output in self._conn._outputs.values()
        )

    def window_events(self, timeout=None):
        """Yield WindowEvents as COSMIC pushes them.

        A fresh subscription: only changes dispatched from this call onward
        are delivered, never a backlog from before it -- the contract a
        sway or gnomeshell subscription gives by opening its stream at call
        time. (Generators run lazily, so "this call" means the first
        `next()`; `wait_for_window` holds its own subscription around the
        scan to close that gap.) A "new" or "title" whose window is already
        closed by the time it is popped is skipped too: one `_refresh()`
        can drain an open and a close in a single round-trip, and a caller
        acting on the resurrected window would find nothing behind it. The
        "close" itself still flows -- that event is *about* the closing.

        `timeout` bounds the whole subscription in seconds; the generator ends
        (rather than raising) once it expires. None waits indefinitely.
        """
        self.require(Capability.WINDOW_EVENTS)
        self._conn._subscribe()
        try:
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                if self._conn._events:
                    change, handle = self._conn._events.pop(0)
                    toplevel = self._conn._toplevels.get(handle)
                    if toplevel is None:
                        continue
                    if change in ("new", "title") and toplevel.closed:
                        continue
                    yield WindowEvent(
                        change=change, window=self._window(handle, toplevel)
                    )
                    continue
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return
                if not self._conn._wait_for_event(remaining):
                    return
        finally:
            self._conn._unsubscribe()

    def wait_for_window(self, title, timeout=None):
        """Block until a window whose title matches `title` appears.

        `GUIBackend._wait_for_window_via_events` is the whole algorithm --
        subscribe before scanning, last existing match first, a stale
        backlog event rechecked before it is returned. The recheck is new
        here: the hand copy this replaces had none at all, so a window
        that opened and closed between the subscribe and the scan could be
        handed back already gone -- the drift the shared template exists
        to end, and `_still_open` below answers it for free from the
        connection's own records. What stays this backend's own is in
        `_opened_window_events`: the outer `_subscribe`/`_unsubscribe`
        pair on the connection, and why the scan runs under it.
        """
        return self._wait_for_window_via_events(title, timeout)

    def _opened_window_events(self, timeout=None):
        """The eager subscription `_wait_for_window_via_events` scans under.

        The outer `_conn._subscribe()` is what makes the template's scan
        race-free on this backend: the scan's own round-trip drains the
        socket, and a "new" dispatched there lands after the list the scan
        filters was effectively decided -- queued under this outer
        subscription, it is waiting when the inner `window_events` loop
        starts. Closing the returned generator runs the inner stream's own
        unsubscribe and then releases the outer hold, deterministically
        rather than by garbage collection.
        """
        inner = self.window_events(timeout=timeout)
        self._conn._subscribe()

        def stream():
            try:
                yield None  # the priming sentinel, consumed below
                yield from inner
            finally:
                inner.close()
                self._conn._unsubscribe()

        events = stream()
        next(events)
        return events

    def _still_open(self, window, deadline=None):
        """Whether the connection's own records still list `window` un-closed.

        The liveness recheck `_wait_for_window_via_events` makes, answered
        locally: `_toplevels` keeps a closed toplevel's record with its
        `closed` flag set, so a backlog "new" naming a window that closed
        during the scan reads False here -- with no round trip and no
        deadline arithmetic, which is why this backend can afford the
        recheck its hand-written wait never had.
        """
        toplevel = self._conn._toplevels.get(self._handle(window))
        return toplevel is not None and not toplevel.closed

    def _refresh(self) -> None:
        self._conn._sync_toplevels()

    def _window(self, handle: int, toplevel: _Toplevel) -> Window:
        return Window(
            handle=handle,
            backend=self,
            title=toplevel.title,
            app_id=toplevel.app_id,
        )

    def _toplevel(self, window: Window) -> _Toplevel:
        handle = self._handle(window)
        toplevel = self._conn._toplevels.get(handle)
        if toplevel is None or toplevel.closed:
            raise WindowNotFound(f"no window at handle {handle!r}")
        return toplevel

    def _cosmic_of(self, window: Window) -> int:
        """The zcosmic_toplevel_handle_v1 id a management request targets.

        The mapping is bound during a sync and never changes once set, so the
        cache is read first. But a window handed out by the *event* path --
        `wait_for_window`/`window_events`, which record a toplevel without
        requesting its management handle -- has no mapping yet, and used to
        make a `minimize`/`activate` that happened to be the first call on
        such a window raise `WindowNotFound` for a window that was right
        there. So an unbound handle triggers one sync (which binds it) before
        the question is given up on; a genuinely gone window stays `None`
        through the sync and is still a `WindowNotFound`.
        """
        cosmic = self._toplevel(window).cosmic
        if cosmic is None:
            self._refresh()
            cosmic = self._toplevel(window).cosmic
        if cosmic is None:
            raise WindowNotFound(
                f"window at handle {self._handle(window)!r} has no COSMIC handle"
            )
        return cosmic

    def windows(self) -> list[Window]:
        """Every open window, the activated one last.

        `Session.windows()` documents its order as bottom-to-top, and
        `find_window()`/`window_at()` resolve ties by taking the last entry,
        so the order is load-bearing rather than cosmetic: two windows can
        legitimately share a title, and the one a user means is the one in
        front.

        COSMIC's protocols do not publish a stacking order. The toplevel list
        arrives in the order toplevels were announced -- creation order, which
        no later raise reorders -- so this cannot answer bottom-to-top in
        full, and saying otherwise would be the silent kind of wrong: a
        same-titled lookup would hand back whichever window happened to open
        first. What the protocols *do* publish is which toplevel is activated,
        and that is the only position the tie-break actually reads, so the
        activated one is moved to the end and the rest keep their announced
        order. The sort is stable, so this is exactly that one move.

        The residual limit is real and worth knowing: with no window
        activated -- nothing focused, or focus on a layer-shell surface like
        a panel -- the order is creation order and a tie between two
        same-titled windows is resolved by neither stacking nor focus. Filter
        on `app_id` or geometry where that matters.
        """
        self.require(Capability.WINDOW_LIST)
        self._refresh()
        return [self._window(handle, toplevel) for handle, toplevel in self._live()]

    def _live(self) -> list[tuple[int, _Toplevel]]:
        """The open toplevels, activated last. Assumes a fresh `_refresh()`.

        Shared by `windows()` and `_windows_with_geometry()` because the order
        is part of the contract and two copies of it drift: `window_at()`
        resolves a tie by taking the *last* covering window, so a hit-test
        reading an unordered list would answer with a different window than
        `find_window()` for the same two overlapping toplevels. That is
        exactly what happened when only `windows()` was sorted.

        The sort is stable, so the activated toplevel moves to the end and
        everything else keeps the order it was announced in -- see
        `windows()` for why that is as much as COSMIC's protocols allow.
        """
        live = [
            (handle, toplevel)
            for handle, toplevel in self._conn._toplevels.items()
            if not toplevel.closed
        ]
        return focused_last(live, lambda pair: _STATE_ACTIVATED in pair[1].states)

    def active_window(self) -> Window | None:
        """The activated window, or None."""
        self.require(Capability.WINDOW_STATE)
        self._refresh()
        for handle, toplevel in self._conn._toplevels.items():
            if not toplevel.closed and _STATE_ACTIVATED in toplevel.states:
                return self._window(handle, toplevel)
        return None

    def geometry(self, window: Window) -> tuple[int, int, int, int]:
        """(x, y, width, height) from the last geometry event.

        Absolute screen coordinates.
        """
        self.require(Capability.WINDOW_GEOMETRY)
        self._refresh()
        geometry = self._toplevel(window).geometry
        if geometry is None:
            raise WindowNotFound(
                f"no geometry for window at handle {self._handle(window)!r}"
            )
        return geometry

    def is_window_viewable(self, window: Window) -> bool:
        """Whether `window` is not minimized."""
        self.require(Capability.WINDOW_STATE)
        self._refresh()
        return _STATE_MINIMIZED not in self._toplevel(window).states

    def _windows_with_geometry(self) -> list[tuple[Window, tuple[int, int, int, int]]]:
        """One refresh serves both the window list and every rectangle.

        In `windows()`' order, activated last, because `window_at()` resolves
        two overlapping windows by taking the last one that covers the point.
        """
        self._refresh()
        return [
            (self._window(handle, toplevel), toplevel.geometry)
            for handle, toplevel in self._live()
            if toplevel.geometry is not None
        ]

    def activate_window(self, window: Window) -> None:
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        cosmic = self._cosmic_of(window)
        self._conn._send(
            self._conn._manager,
            _ZTM_ACTIVATE,
            [("o", cosmic), ("o", self._conn._seat)],
        )

    def minimize_window(self, window: Window, minimized: bool = True) -> None:
        """Minimize a window, or restore it when `minimized` is False."""
        self.require(Capability.WINDOW_MINIMIZE)
        cosmic = self._cosmic_of(window)
        opcode = _ZTM_SET_MINIMIZED if minimized else _ZTM_UNSET_MINIMIZED
        self._conn._send(self._conn._manager, opcode, [("o", cosmic)])

    def maximize_window(self, window: Window, maximized: bool = True) -> None:
        """Maximize a window, or restore it when `maximized` is False."""
        self.require(Capability.WINDOW_MAXIMIZE)
        cosmic = self._cosmic_of(window)
        opcode = _ZTM_SET_MAXIMIZED if maximized else _ZTM_UNSET_MAXIMIZED
        self._conn._send(self._conn._manager, opcode, [("o", cosmic)])

    def is_window_maximized(self, window: Window) -> bool:
        """Whether the toplevel's advertised state carries `maximized`.

        The same read `is_window_viewable` makes of `minimized`, with the
        same `_refresh()` first: the compositor pushes the state array on
        every change, but pushed events sit unread in the socket until
        something drains it -- measured live on COSMIC, where the maximize
        visibly took (the geometry grew to the work area) while a poll of
        this read answered False for as long as nothing else drained.
        """
        self.require(Capability.WINDOW_MAXIMIZE)
        self._refresh()
        return _STATE_MAXIMIZED in self._toplevel(window).states

    def close_window(self, window: Window) -> None:
        """Ask COSMIC to close a window, via the manager's `close` request.

        The compositor forwards it to the client as an ordinary xdg
        toplevel close, so the application keeps its say -- unsaved work
        gets its "Save changes?" dialog rather than a dead process. A
        request, not a guarantee: verifying the window actually went away
        is `wait_window_close`'s job.
        """
        self.require(Capability.WINDOW_CLOSE)
        cosmic = self._cosmic_of(window)
        self._conn._send(self._conn._manager, _ZTM_CLOSE, [("o", cosmic)])

    def _output_for_region(
        self, region: tuple[int, int, int, int]
    ) -> tuple[int, tuple[int, int, int, int]] | None:
        """The output serving `region`, with the region fitted to it, or None.

        A region can land on any output, not just the first one `capture()`
        would otherwise default to -- cropping it out of the wrong output's
        buffer either raises `_crop_bgra`'s own out-of-bounds error on a
        multi-output desktop where the region would actually fit on a
        *different* output, or, worse, silently returns pixels from the
        wrong screen if the coordinates happen to overlap by chance.

        An output containing the region exactly wins, unchanged. Failing
        that, one pixel of overhang -- what `check_region`'s covering can
        add to an edge-flush fractional region -- is fitted to whichever
        output comes within a pixel of containing it, via the shared
        `fit_region` policy. Anything further outside every output is
        None, refused by the caller as before.

        One honest consequence on a multi-output desktop: a region that
        genuinely straddles an output boundary by up to a pixel resolves to
        one of the two outputs rather than being refused, dropping that
        pixel of the other. The fraction is gone by the time this runs, so a
        one-pixel straddle and a one-pixel covering overhang are the same
        integer rectangle -- the indistinguishability `fit_region` documents,
        here against a neighbor that has content rather than a screen edge
        that does not. It is bounded to that one pixel, and is the same
        tradeoff the single-output edge case already makes.

        All of this runs in *logical* units: the region and each output's
        origin already are, and the output's extent is its logical size, not
        the physical mode. Comparing against the physical size looked right
        at scale 1 (every live validation ran there until this round) but at
        scale 2 accepted regions a full logical screen width past the
        output's real edge -- measured on a 1280x800 panel at 200%, where
        the logical edge is 640 and a region out to 1280 was taken -- and a
        seam-straddling region "fit" the left output alone, cropping the
        wrong pixels under a success exit.
        """
        x, y, width, height = region
        for output_id, output in self._conn._outputs.items():
            if (
                output.x <= x
                and output.y <= y
                and x + width <= output.x + output.logical_width
                and y + height <= output.y + output.logical_height
            ):
                return output_id, region
        for output_id, output in self._conn._outputs.items():
            relative = (x - output.x, y - output.y, width, height)
            try:
                fitted = fit_region(
                    relative,
                    (output.logical_width, output.logical_height),
                    "output",
                )
            except ValueError:
                continue
            return output_id, (
                fitted[0] + output.x,
                fitted[1] + output.y,
                fitted[2],
                fitted[3],
            )
        return None

    def _frame(self, create_source, target, window=None):
        """One frame of `target`, with each failure as the type `_grab` needs.

        The connection reports everything as an `OSError`, which neither a
        caller nor `CompositeBackend._grab` expects, so one ended the whole
        capture instead of moving on to the next member. A source that went
        away mid-capture says nothing about the next capture, so it is not
        an error that retires this backend for the session; a connection that
        broke or stopped answering is.
        """
        try:
            try:
                return self._conn._capture_frame(create_source(target))
            except _CaptureEnded as exc:
                if window is not None:
                    self._conn._roundtrip()
                    self._toplevel(window)  # raises WindowNotFound if gone
                raise CaptureRegionUnsupported(str(exc)) from exc
        except OSError as exc:
            raise PyGUITestError(f"COSMIC screen capture failed: {exc}") from exc

    def capture(self, window=None, path=None, region=None):
        """Screenshot the desktop, one window, or one rectangle.

        A region is captured from whichever bound output actually contains
        it, cropped out of that output's own buffer in memory. The region is
        *logical* coordinates -- the space `geometry()` and `window_at`
        answer in -- while the buffer is physical pixels, so on a scaled
        output the image comes back physically larger than the rectangle
        asked for: a 100x80 region on a scale-2 output is a 200x160 image.
        That is the honest answer -- every pixel the buffer holds for that
        rectangle, not a lossy resample down to the logical size. A
        whole-screen capture (no `window`, no `region`) is the first bound
        output only -- on a multi-output desktop that is one monitor, not
        the whole desktop; compositing every output into one image is not
        implemented. A window is captured through its own toplevel source,
        which this connection holds for exactly the Window handles it hands
        out.
        """
        self.require(
            Capability.WINDOW_CAPTURE
            if window is not None
            else Capability.SCREEN_CAPTURE
        )
        region = check_region(region, window)
        if window is not None:
            handle = self._handle(window)
            self._toplevel(window)  # raises WindowNotFound if it is gone
            width, height, raw = self._frame(
                self._conn._create_toplevel_source, handle, window
            )
        else:
            if region is not None:
                match = self._output_for_region(region)
                if match is None:
                    # A region not inside any single output is one of two
                    # different things, and they must fail differently so
                    # CompositeBackend._grab treats them right (it caches a
                    # PyGUITestError and skips that member for the session,
                    # but lets a ValueError propagate).
                    x, y, w, h = region
                    outs = self._conn._outputs.values()
                    # The desktop envelope, in the logical units the region
                    # and the origins are in -- the physical mode size would
                    # overstate a scaled output's extent.
                    left = min(o.x for o in outs)
                    top = min(o.y for o in outs)
                    right = max(o.x + o.logical_width for o in outs)
                    bottom = max(o.y + o.logical_height for o in outs)
                    if left <= x and top <= y and x + w <= right and y + h <= bottom:
                        # On-screen but straddling the seam between outputs
                        # (or in a non-uniform layout's dead zone): a valid
                        # region COSMIC cannot serve, because it captures one
                        # output's buffer and cannot crop across two. A
                        # whole-desktop member (portalcapture) can, so signal
                        # "try the next member" rather than blacklisting
                        # COSMIC or hard-failing the caller.
                        raise CaptureRegionUnsupported(
                            f"region {tuple(region)} spans more than one output; "
                            "COSMIC captures per-output and cannot crop a "
                            "rectangle that crosses two -- a whole-desktop "
                            'capture member (connect(backend="portalcapture")) '
                            "can"
                        )
                    # Off every screen: a malformed region that would fail
                    # identically on every member, so it propagates uncached,
                    # exactly as the x11 fit's ValueError does.
                    raise ValueError(
                        f"region {tuple(region)} is not within any output: "
                        "capturing it would return a smaller or empty image "
                        "instead of the rectangle asked for"
                    )
                output_id, region = match
            else:
                output_id = next(iter(self._conn._outputs))
            width, height, raw = self._frame(
                self._conn._create_output_source, output_id
            )
            if region is not None:
                # The region is logical, the buffer physical: scale both the
                # offsets and the extent onto the buffer's grid, or a scaled
                # output yields the wrong pixels at the wrong size. The image
                # keeps the physical dimensions -- see the docstring above.
                #
                # `effective_scale`, NOT `wl_output.scale`. The containment
                # check above now runs in true logical units, taken from
                # `xdg_output.logical_size`, so cropping by the integer field
                # mixes two scales: at an actual 150% on a 1280x800 mode a
                # 100x80 region at (10, 10) passed the check and was then cut
                # as 200x160 at (20, 20) where the right answer is ~151x121 at
                # (15, 15), and a region reaching the logical right edge
                # scaled to 1706 against a 1280 buffer and raised out of
                # `_crop_bgra` instead. At an integer scale the two are the
                # same number, which is why 200% measured correct either way.
                #
                # Covered outward and clamped, matching `capture._scale_region`
                # so the two crop paths answer alike: the origin floors and the
                # far edge ceils, so no pixel the caller named is shaved off,
                # and the far edge cannot run past the buffer a rounding step
                # pushed it over.
                x, y, rw, rh = region
                output = self._conn._outputs[output_id]
                if output.transform:
                    # The scale is right for a turned output (see
                    # `oriented_mode`) but a scale is not enough to place the
                    # rectangle: the buffer is in hardware orientation, so a
                    # logical origin maps into it through a *rotation*, and
                    # scaling alone names a plausible rectangle in the wrong
                    # part of the image. Refused by name rather than cropped,
                    # which is the whole policy this backend's region path
                    # was rewritten around.
                    raise CaptureRegionUnsupported(
                        f"output {output.name!r} is transformed "
                        f"(wl_output transform {output.transform}), and this "
                        "backend maps a logical region onto the capture "
                        "buffer by scale alone -- which cannot place a "
                        "rectangle under any transform but the identity. "
                        "Every non-zero value needs one, not only the quarter "
                        "turns: 180 and the flips leave the dimensions alone "
                        "and still move where a logical point lands in the "
                        "buffer, so a scale-only crop returns a plausible "
                        "rectangle from the wrong part of the image. Capture "
                        "the whole output and crop it yourself, or set the "
                        "output upright"
                    )
                scale = output.effective_scale
                left = math.floor((x - output.x) * scale)
                top = math.floor((y - output.y) * scale)
                right = min(math.ceil((x - output.x + rw) * scale), width)
                bottom = min(math.ceil((y - output.y + rh) * scale), height)
                raw = _crop_bgra(
                    raw, width, height, left, top, right - left, bottom - top
                )
                width, height = right - left, bottom - top
        with capture_path(path) as out:
            write_rgb(out, width, height, _bgr_rows(raw, width, height))
            return out


class HandshakeRefusalWarning(UserWarning):
    """A compositor refused the probe-time handshake with its own error.

    Warned rather than swallowed because the compositor's `wl_display.error`
    sentence is the one diagnostic that says *why* -- and rather than raised
    because a best-effort probe answering "no backend here" must not crash
    `connect()` on a desktop that may simply not be COSMIC's.
    """


def _open_wayland_socket() -> socket.socket | None:
    """A connected socket to the session's Wayland display, or None.

    The socket half of `connect_cosmic`, factored out because
    `wayland_layout_size` opens the identical connection for a handshake
    that binds only outputs. None for anything a best-effort probe should
    treat as "no Wayland here": no runtime dir, no socket file, a refused
    connection.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    display = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
    path = os.path.join(runtime, display)
    if not os.path.exists(path):
        return None
    sock = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(DEFAULT_TIMEOUT)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        return None
    return sock


def wayland_layout_size() -> tuple[int, int] | None:
    """The layout's far corner in logical units -- `max(x + width)` -- or None.

    The far corner rather than the bounding box's width and height, because
    the consumer is `_screen_size` and its consumer is an injection surface
    anchored at (0, 0): a uinput device declares absolute axes from 0 and
    writes desktop coordinates straight through, so the span those axes
    must cover is however far the layout reaches, not how wide it is. On
    the normalized layouts compositors produce (origin at (0, 0)) the two
    are the same number; an output pushed to an explicit negative position
    (sway allows it) keeps its coordinates below zero out of any
    0-anchored device's reach either way -- a pre-existing uinput
    limitation this probe neither causes nor can repair, and
    `desktop_region()` (origin included) is the answer for everything that
    can carry one.

    Compositor-agnostic: binds `wl_output` (core) and `zxdg_output_v1`
    (stable, near-universal) over a short-lived connection of its own and
    reads the layout every compositor must publish, so it answers on any
    Wayland session at all -- which is the point. `_screen_size`'s per-CLI
    probes have been caught incomplete twice (GNOME/KDE first, niri second),
    and the wlroots family is open-ended: river, Wayfire and labwc are
    classified WLROOTS and ship none of the three CLIs, so the uinput
    device there was declared for the 1920x1080 constant and every
    commanded pointer position landed at a scaled-off point. This is the
    question asked of the protocol instead of of a tool list.

    Logical units throughout: `_Output.x`/`y` are `wl_output.geometry`'s
    global (logical) position and `logical_width`/`logical_height` prefer
    `xdg_output.logical_size`, exact at fractional scales -- see `_Output`.

    Best-effort like every `_screen_size` source: anything that goes wrong
    is None, never a raise, because failing to build an input backend over
    an unknown screen size is worse than the fallback constant.
    """
    sock = _open_wayland_socket()
    if sock is None:
        return None
    try:
        connection = _CosmicConnection(sock, outputs_only=True)
    except (OSError, struct.error, ValueError, PyGUITestError):
        sock.close()
        return None
    try:
        outputs = [
            output
            for output in connection._outputs.values()
            if output.logical_width and output.logical_height
        ]
        if not outputs:
            return None
        return (
            max(output.logical_x + output.logical_width for output in outputs),
            max(output.logical_y + output.logical_height for output in outputs),
        )
    finally:
        connection.close()


def connect_cosmic() -> CosmicBackend | None:
    """Connect to the Wayland socket and build a CosmicBackend, or None.

    None for anything a plain `connect()` should treat as "no window backend
    here": no Wayland runtime, no socket, a compositor without COSMIC's
    globals, or a connection that fails -- including a compositor that
    answers the handshake itself with `wl_display.error`, which
    `_handle_display` surfaces as a `PyGUITestError`. That typed error is
    the right loud answer on an established connection and the wrong one
    from a best-effort probe, so it is downgraded to a
    `HandshakeRefusalWarning` carrying the compositor's own sentence. The
    handshake never raises -- not even under warnings-as-errors; only a
    failure to create or configure the socket at all still surfaces, as
    the `OSError` it is.
    """
    sock = _open_wayland_socket()
    if sock is None:
        return None
    try:
        connection = _CosmicConnection(sock)
    except (OSError, struct.error, ValueError):
        sock.close()
        return None
    except PyGUITestError as refusal:
        sock.close()
        # The compositor's one explanatory sentence -- the whole point of
        # surfacing wl_display.error -- must not vanish into a silent None.
        # Under warnings-as-errors (pytest's filterwarnings = error, the
        # usual regime in the suites this library serves) the warn itself
        # raises; swallowing exactly that keeps the probe's never-crash
        # contract, which outranks the diagnostic -- the pre-fix behavior
        # was connect() dying on a refusal, and an error filter must not
        # quietly bring it back.
        with contextlib.suppress(HandshakeRefusalWarning):
            warnings.warn(str(refusal), HandshakeRefusalWarning, stacklevel=2)
        return None
    return CosmicBackend(connection)
