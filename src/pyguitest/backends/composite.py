"""Combining backends.

No single mechanism covers a desktop. A GNOME session might get elements and
window listing from AT-SPI, injection from an input tool, and capture from
gnome-screenshot -- three backends, one session. This merges them and routes
each call to whichever member actually provides the capability.

Precedence is registration order, so a higher-priority backend wins a capability
both provide. That matters for WINDOW_GEOMETRY: AT-SPI's coordinates are
unreliable under Wayland, so a compositor IPC backend that also offers it should
be preferred -- and, see _window_family_provider, when no compositor IPC
backend exists at all, so should X11Backend, for a reason plain priority
cannot express: a Window is backend-private, so whichever member answers
`windows()` has to be able to answer move_window/resize_window/etc for that
same Window too, or a caller who never asked for a specific backend gets a
handle nothing here can safely act on.

One operation genuinely needs two members at once. `capture(window=...)` is
the join of a window's rectangle and the pixels covering it, and on most
desktops those live in different backends -- the compositor IPC or Shell
extension knows the geometry, the screenshot tool knows the pixels, and
neither can do the other's half. Routing to a single provider the way every
other operation does is what left per-window capture unavailable even on a
session that had both halves installed, so `capture` is written out by hand
below instead of generated.
"""

import contextlib
import time
import warnings

from ..capabilities import Capability, CapabilitySet
from ..errors import CapabilityUnsupported, CaptureRegionUnsupported, PyGUITestError
from . import capture as _capture
from .base import GUIBackend, check_region

__all__ = ["CompositeBackend", "CaptureFallbackWarning"]


_NO_CAPTURE_MEMBER = (
    "no member backend provides it. This is the normal state of a GNOME "
    "Wayland session: gnome-screenshot cannot reach the Shell's screenshot "
    "interface and is not selected, and XWayland refuses to read the X root, "
    'so nothing is composed automatically. connect(backend="portalcapture") '
    "captures there with no tool installed -- it is opt-in only because its "
    "first use prompts for consent, which the desktop then remembers"
)
"""Why a composite may have no way to capture, and what to do about it.

Shared by both paths that can report it so they cannot drift apart. The
advice is worth carrying in the error and not only in `pyguitest doctor`:
this is reached at the moment someone calls screenshot() and it fails,
which is exactly when they are looking for the next thing to try.
"""


class CaptureFallbackWarning(UserWarning):
    """A capture backend failed and a later one was used instead.

    Warned rather than swallowed because the fallback hides a real,
    fixable problem: a screenshot tool that is installed, was selected,
    and does not work. Nothing else would tell anyone -- `pyguitest
    doctor` reports it as present, and the capture it silently rescued
    succeeded.
    """


# Which capability each operation needs, so dispatch can find its provider.
_DISPATCH = {
    "screens": Capability.SCREEN_INFO,
    "desktop_region": Capability.SCREEN_INFO,
    "move_mouse": Capability.POINTER_MOVE,
    "press_button": Capability.POINTER_BUTTON,
    "release_button": Capability.POINTER_BUTTON,
    "scroll": Capability.POINTER_SCROLL,
    "press_key": Capability.KEY_EVENT,
    "release_key": Capability.KEY_EVENT,
    "type_text": Capability.TEXT_ENTRY,
    # sync is NOT here: routing it by capability alone could ping a member
    # other than the one that injected the caller's input, confirming
    # nothing -- it is written out by hand below, like capture.
    "wait_for_pointer_activation": Capability.INPUT_CAPTURE,
    "windows": Capability.WINDOW_LIST,
    "active_window": Capability.WINDOW_STATE,
    "is_window_viewable": Capability.WINDOW_STATE,
    "window_at": Capability.WINDOW_AT_POINT,
    "geometry": Capability.WINDOW_GEOMETRY,
    "move_window": Capability.WINDOW_PLACEMENT,
    "resize_window": Capability.WINDOW_RESIZE,
    "activate_window": Capability.WINDOW_ACTIVATE,
    "minimize_window": Capability.WINDOW_MINIMIZE,
    "maximize_window": Capability.WINDOW_MAXIMIZE,
    "is_window_maximized": Capability.WINDOW_MAXIMIZE,
    "close_window": Capability.WINDOW_CLOSE,
    "window_events": Capability.WINDOW_EVENTS,
    "wait_for_window": Capability.WINDOW_EVENTS,
    "locate": Capability.IMAGE_LOCATE,
    "root_element": Capability.ELEMENT_TREE,
    "find_elements": Capability.ELEMENT_TREE,
    "find_element": Capability.ELEMENT_TREE,
    "extents": Capability.ELEMENT_GEOMETRY,
    "element_at": Capability.ELEMENT_GEOMETRY,
    "get_clipboard": Capability.CLIPBOARD,
    "set_clipboard": Capability.CLIPBOARD,
    # Tier 6. GUIBackend does now carry a raising stub for each of these
    # (X11Backend is still the only real override), but that alone does not
    # get them routed: a plain, inherited method is a real attribute, so
    # CompositeBackend's own base-class copy of it would answer first and
    # every one of these would raise NotImplementedError regardless of
    # which member could actually serve it. They are capability-routed
    # here, like everything above, for exactly the reason the rest of this
    # table exists. Originally added because CompositeBackend had *no*
    # entry for them at all: a composite advertised POINTER_QUERY
    # (Session.supports said yes, because a member declared it) and then
    # answered `gui.pointer_position()` with AttributeError, since
    # CompositeBackend then had no __getattr__ to fall through to either.
    # That was the normal X11 session, not a corner case: `connect()`
    # composes, so it hit every caller of the tier-6 operations,
    # Session.glide/drag's own origin lookup included.
    "pointer_position": Capability.POINTER_QUERY,
    "is_button_pressed": Capability.INPUT_STATE_QUERY,
    "is_key_pressed": Capability.INPUT_STATE_QUERY,
    "set_window_title": Capability.WINDOW_TITLE_SET,
    "lower_window": Capability.WINDOW_LOWER,
    "is_window_cursor": Capability.WINDOW_CURSOR_QUERY,
}

# The `_DISPATCH` operations whose first argument is a Window rather than a
# coordinate, a key or a path -- so the one member that can read its handle
# gets a say in where the call goes. See
# CompositeBackend._route_window, which is the whole explanation; the names
# are listed rather than derived from the capability because WINDOW_STATE
# serves both `is_window_viewable(window)` and the argument-less
# `active_window()`.
_WINDOW_ARGUMENT = frozenset(
    {
        "is_window_viewable",
        "geometry",
        "move_window",
        "resize_window",
        "activate_window",
        "minimize_window",
        "maximize_window",
        "is_window_maximized",
        "close_window",
        "set_window_title",
        "lower_window",
        "is_window_cursor",
    }
)

# The _DISPATCH operations whose GUIBackend body is a real, documented answer
# rather than a raising stub. desktop_region() returns None -- "the capture
# starts at screen (0, 0) at one pixel per unit", see base.py -- without even
# requiring SCREEN_INFO, so a member that never overrode it answers None used
# bare. The composite must not be the one shape that raises instead: before
# this set existed, every Linux composite answered desktop_region() with
# CapabilityUnsupported("x11 declares SCREEN_INFO but has no
# desktop_region()"), a refusal of a question its own member would have
# answered. _check_implemented stays the rule for every other operation,
# where the inherited body is NotImplementedError wearing a capability check.
_INHERITED_DEFAULT = frozenset({"desktop_region"})

# The _DISPATCH operations that inject input and may be served by a member
# other than the KEY_EVENT provider. Each is refused while another member
# still holds keys it has not delivered (`undelivered_held_keys` -- wtype,
# whose holds are queued until the final release runs the chord as one
# process). Without this, press_key("Control_L") -> click() -> release_key
# -- the exact pattern Session.press_key's docstring recommends press_key
# for -- performed a plain unmodified click on a wlroots session and then
# fired a no-op Ctrl press/release afterwards, with nothing raised: a
# ctrl-click multi-select recorded on X11 replayed as single-select. The
# same hazard inside one member (type_text while wtype holds a key) is
# refused by the member itself; this is the cross-member half, which only
# the composite can see. press_key/release_key/type_text themselves route
# to the holder and are skipped by the provider check below.
_INJECTS_PAST_HELD_KEYS = frozenset(
    {"move_mouse", "press_button", "release_button", "scroll", "type_text"}
)


class CompositeBackend(GUIBackend):
    """Several backends presented as one."""

    def __init__(self, members):
        """Combine `members`, earlier ones taking precedence."""
        self.members = list(members)
        if not self.members:
            raise ValueError("a composite needs at least one member")
        # One identity scope across every member, so a Window issued by one
        # is comparable with a Window issued by another -- see
        # base.identity_scope and Window.__eq__. Needed because a desktop
        # can serve two window capabilities from two members: on KDE
        # kdotool lists and KWinEventsBackend watches, both speaking the
        # same KWin UUIDs, and without this a watched window compared
        # unequal to the identical listed one.
        #
        # First composite wins. Window.__hash__ reads the scope live and
        # promises it is "set once ... and never changes afterwards", so a
        # second composite built over a member that already issued Windows
        # (CompositeBackend and member() are both public) must not rebind
        # it: doing so changed those Windows' hashes while they sat in
        # callers' sets, and un-equated them from every Window the first
        # composite's other members had issued -- is_window_open answering
        # False about an open window. A member claimed by an earlier
        # composite keeps that scope, which also keeps its old and new
        # Windows comparable with each other.
        #
        # Fresh members join the established scope rather than this one,
        # where exactly one exists: giving them `self` would split one
        # composite across two scopes, and a Window from the fresh watcher
        # compared unequal to the established lister's Window for the same
        # UUID -- is_window_open answering False again, from the other
        # side. Two members already claimed by *different* composites
        # cannot be reconciled without rebinding one of them, which the
        # rule above forbids; only there do fresh members fall back to
        # `self`, and Windows will not compare across that composite's
        # member boundary.
        established = {
            id(scope): scope
            for member in self.members
            if (scope := getattr(member, "_identity_scope", None)) is not None
        }
        shared = next(iter(established.values())) if len(established) == 1 else self
        for member in self.members:
            if getattr(member, "_identity_scope", None) is None:
                member._identity_scope = shared
        self._capture_failed: dict = {}
        """Members whose capture() has already failed, and why.

        A broken screenshot tool is not a transient condition -- the one
        that prompted this hung for the full 15s timeout on every call --
        so a member that fails once is skipped for the rest of the
        session rather than re-tried. Keyed by id() because backends are
        not required to be hashable."""

    # A read-only override of GUIBackend's plain, writable `name` attribute
    # -- see the same note in input.py. Nothing assigns to it externally.
    @property
    def name(self) -> str:  # type: ignore[override]
        """The member names joined, e.g. 'sway+atspi'."""
        return "+".join(m.name for m in self.members)

    @property
    def capabilities(self):
        """The union of every member's capabilities, less what a union gets wrong.

        A union is right for a capability that names something a member can
        *do*: one member types, another captures, and the session can do both.
        It is wrong for one that describes a *relationship* to another
        capability's provider:

        - what a `Window` carries is decided only by the member that issues
          windows, and a union answers yes on the strength of a member whose
          windows the caller never sees (`_WINDOW_LISTER_BOUND`);
        - INPUT_SYNC is a claim about the input this session injected, and a
          union answers yes on the strength of a member that did not inject
          it -- see `sync` below, and `_sync_members` for when the claim is
          honest.
        """
        merged = set()
        for member in self.members:
            merged |= set(member.capabilities)
        lister = self._window_family_provider(Capability.WINDOW_LIST)
        if lister is not None:
            merged -= {
                capability
                for capability in self._WINDOW_LISTER_BOUND
                if capability not in lister.capabilities
            }
        if Capability.INPUT_SYNC in merged and not self._sync_members():
            merged.discard(Capability.INPUT_SYNC)
        return CapabilitySet(merged)

    # -- send_keys() key-name tables ---------------------------------------
    #
    # Session.send_keys() reads these three straight off self.backend, then
    # hands the names it builds to press_key/release_key -- which dispatch
    # (below) to whichever member provides KEY_EVENT. Left as GUIBackend's
    # plain class attributes, a composite would build names in its own
    # inherited X11-keysym vocabulary while routing the actual key press to
    # a member that speaks a different one (uinput's evdev names), e.g.
    # send_keys("^(a)") pressing "Control_L" against UinputBackend, which
    # only knows "LEFTCTRL". Confirmed live on KDE/KWin, where uinput is the
    # composite's only KEY_EVENT provider.

    @property
    def MODIFIER_KEYS(self):  # type: ignore[override]
        """send_keys()'s modifiers, in the KEY_EVENT provider's vocabulary."""
        provider = self.provider(Capability.KEY_EVENT)
        return GUIBackend.MODIFIER_KEYS if provider is None else provider.MODIFIER_KEYS

    @property
    def KEY_ALIASES(self):  # type: ignore[override]
        """send_keys()'s `{BAC}`-style abbreviations, ditto."""
        provider = self.provider(Capability.KEY_EVENT)
        return GUIBackend.KEY_ALIASES if provider is None else provider.KEY_ALIASES

    @property
    def keymap_safe(self):  # type: ignore[override]
        """Whether the TEXT_ENTRY provider can type outside ASCII.

        Read off the member that will actually do the typing, for the same
        reason the three tables above are: a composite whose TEXT_ENTRY comes
        from `uinput` would otherwise inherit the base class's True and
        promise text the member it routes to cannot produce.

        TEXT_ENTRY rather than KEY_EVENT, because this is a question about
        `type_text`, and the two can be served by different members.
        """
        provider = self.provider(Capability.TEXT_ENTRY)
        return GUIBackend.keymap_safe if provider is None else provider.keymap_safe

    @property
    def undelivered_held_keys(self):  # type: ignore[override]
        """Every key a member has accepted but not delivered, in member order.

        The union, not the base class's (): the composite is the backend a
        caller holds, and `base.GUIBackend.undelivered_held_keys` documents
        this property as the thing consulted before routing an injection --
        an answer of () while a member (wtype) queues a Ctrl would be a lie
        told through the wrapper. It also makes a composite usable *as a
        member*: the `_delegate` guard reads each member's property, so a
        nested composite that answered the base default would quietly carry
        its inner member's holds past the guard.
        """
        held: list[str] = []
        for member in self.members:
            held.extend(getattr(member, "undelivered_held_keys", ()))
        return tuple(held)

    def resolve_char_key(self, char):
        """The (key name, needs_shift) send_keys() uses to press one char."""
        provider = self.provider(Capability.KEY_EVENT)
        if provider is None:
            return super().resolve_char_key(char)
        return provider.resolve_char_key(char)

    # The capabilities whose provider actually injects input through this
    # composite -- the members whose events sync() is answerable for.
    _INPUT_INJECTION = (
        Capability.KEY_EVENT,
        Capability.TEXT_ENTRY,
        Capability.POINTER_MOVE,
        Capability.POINTER_BUTTON,
        Capability.POINTER_SCROLL,
    )

    def _sync_members(self):
        """The members whose injected input sync() must confirm, or None.

        One distinct entry per member that provides an input-injection
        capability this composite serves. None -- "the claim cannot be made"
        -- when any injecting member cannot sync itself: a round trip
        through a *different* member proves nothing about that member's
        events, so the composite must not advertise INPUT_SYNC on the
        strength of it. The live shape: an EIS keyboard arriving without a
        keymap makes eiinput withhold KEY_EVENT/TEXT_ENTRY while keeping
        POINTER_* and INPUT_SYNC, so send_keys dispatched to uinput while
        sync() pinged eiinput -- returning True before the keystrokes were
        consumed, reopening the exact race sync() exists to close.

        An empty list means nothing here injects at all, and there is
        nothing for a sync to confirm; `capabilities` withholds INPUT_SYNC
        for that too.
        """
        members = []
        for capability in self._INPUT_INJECTION:
            provider = self.provider(capability)
            if provider is None:
                continue
            if Capability.INPUT_SYNC not in provider.capabilities:
                return None
            if not self._implements(provider, "sync"):
                return None
            if provider not in members:
                members.append(provider)
        return members

    def sync(self, timeout=1.0):
        """Block until every injecting member's events are consumed.

        Written out by hand rather than capability-routed, like `capture`:
        the member that can answer a ping is not necessarily the member
        that injected the caller's input, and a confirmation from anyone
        else is a True that proves nothing (see `_sync_members`). Each
        injecting member is pinged in turn under one shared deadline, so
        the call keeps `sync(timeout=...)`'s contract: True only once every
        member whose events this composite routed has confirmed them, False
        the moment the budget runs out or any member says no.
        """
        members = self._sync_members()
        if not members:
            raise CapabilityUnsupported(
                Capability.INPUT_SYNC,
                self.name,
                "no member that injects input through this composite can "
                "confirm its own events, so a sync would prove nothing",
            )
        deadline = time.monotonic() + timeout
        for member in members:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not member.sync(timeout=remaining):
                return False
        return True

    def provider(self, capability):
        """The member that serves `capability`, or None."""
        for member in self.members:
            if capability in member.capabilities:
                return member
        return None

    # Capabilities a Window from windows()/wait_for_window() gets used with
    # elsewhere -- if the member answering one of these cannot also place
    # windows, a Window it issues cannot safely reach move_window/
    # resize_window/minimize_window/etc, which only a full window-control
    # member (a compositor IPC backend, or X11Backend) provides. See
    # _window_family_provider.
    _WINDOW_FAMILY = frozenset(
        {
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_ACTIVATE,
        }
    )

    # Capabilities that describe what a `Window` carries rather than what a
    # member can do, so a union over the members is the wrong answer: they
    # are true only if the member that *issues* windows serves them.
    #
    # WINDOW_PID is the one. `find_windows(pid=...)` filters on `Window.pid`,
    # so a composite of `cosmic`+`x11` claimed it on x11's strength while
    # every window the caller got came from `cosmic`, which publishes no pid
    # at all -- `supports()` answered yes and the filter silently matched
    # nothing, which is the failure a capability set exists to prevent. See
    # `capabilities`.
    _WINDOW_LISTER_BOUND = frozenset({Capability.WINDOW_PID})

    # What makes a member an *authoritative* window source for its own
    # desktop rather than one more frame enumerator: it can say which window
    # is under a point, or publish a stream of window events. Either answer
    # requires knowing the stacking order of every window the session has,
    # which is knowledge only the compositor's own interface carries -- and
    # it is exactly what distinguishes the two sides of the override below.
    # See _window_family_provider.
    _WINDOW_AUTHORITY = frozenset(
        {
            Capability.WINDOW_AT_POINT,
            Capability.WINDOW_EVENTS,
        }
    )

    def _window_family_provider(self, capability):
        """Like provider(), but a Window-issuing member must also place windows.

        AT-SPI can list/query windows on every desktop this package
        supports, and normally loses this tie anyway -- a compositor IPC
        backend or the GNOME Shell extension outranks it and offers window
        placement too, so the invariant X11Backend's own capabilities
        docstring states ("only ever receives windows it issued itself")
        holds by construction. It does not hold when neither exists:
        confirmed live on Xfce (xfwm4) -- no compositor-specific window
        backend, so plain priority handed WINDOW_LIST to AT-SPI, while
        WINDOW_PLACEMENT is X11Backend-only. move_window then received an
        AT-SPI frame reference where it needed an Xlib window, and crashed
        deep in python-xlib's own struct packing rather than raising
        anything this package could catch.

        Only steps in for the four capabilities AT-SPI and a window-control
        member both offer -- everything else `_delegate` dispatches
        (input, capture, clipboard...) is unaffected, since a member's
        priority for those has nothing to do with which one can move a
        window.

        **And it steps back out for a member that is authoritative about its
        own desktop's windows** (`_WINDOW_AUTHORITY`), which is the other
        direction of the same hazard, measured live on COSMIC and niri. A
        real COSMIC session sets `DISPLAY` and runs Xwayland, so a script
        started from a terminal there composes `x11` as a member -- and `x11`
        can place windows while `cosmic` cannot, so this override handed
        WINDOW_LIST to `x11`, which cannot see a native Wayland client at
        all. `windows()` returned `[]` on a desktop with windows open on it,
        while `cosmic.windows()` named them: every window lookup in a session
        a person actually sits in front of found nothing, and the recorder
        resolves its clicks through this same surface. niri on KaOS shows the
        identical split.

        Preferring placement is still right against AT-SPI, which enumerates
        frames out of the accessibility tree and can answer neither
        WINDOW_AT_POINT nor WINDOW_EVENTS -- so a member that can answer
        either is trusted to list windows even though something else would
        have to place them. The alternative reading, "whoever can place
        windows lists them", is only safe where the placer can see every
        window, and on a Wayland session with Xwayland it provably cannot.

        What this leaves is a *placement* gap rather than a lookup one:
        `move_window` on a window `cosmic` issued still has nowhere to go,
        because COSMIC's protocols carry no move/resize request and `x11`
        cannot read a `zcosmic_toplevel_handle_v1` id (`_route_window`
        re-homes what it can, and raises `WindowNotFound` where the handle
        has no counterpart). That was already true before this; what changes
        is that it is now reachable at all, having previously been masked by
        a window list that was always empty.
        """
        normal = self.provider(capability)
        if (
            capability not in self._WINDOW_FAMILY
            or normal is None
            or Capability.WINDOW_PLACEMENT in normal.capabilities
            or not self._WINDOW_AUTHORITY.isdisjoint(normal.capabilities)
        ):
            return normal
        for member in self.members:
            if (
                capability in member.capabilities
                and Capability.WINDOW_PLACEMENT in member.capabilities
            ):
                return member
        return normal

    def _normalize_window(self, window):
        """Re-home `window` to the family-consistent provider, if it is not already.

        WINDOW_EVENTS sits outside `_WINDOW_FAMILY` on purpose: it is not a
        capability a `Window` gets handed back to, so which member answers it
        cannot create the handle mismatch this repairs. `wait_for_window`'s
        fast path (Capability.WINDOW_EVENTS) calls straight into whichever
        member serves it, bypassing the family check entirely, so the Window
        it hands back can carry a handle only *that* member understands.

        The live case was COSMIC plus XWayland, confirmed through
        pyguitest-recorder replaying a script generated on that session:
        `expect_window(...)` found a window issued by `cosmic`
        (zcosmic_toplevel_handle_v1 ids have the high bit set, e.g.
        0xFF000001), and the next line's `geometry()` reached `x11`, whose
        own `geometry()` tried `(0xFF000001).get_geometry()` -- an
        AttributeError reported as "window is gone". That particular pairing
        no longer arises, because `_window_family_provider` now leaves the
        family with `cosmic` (an authoritative window source), which is also
        the member serving the events -- so the re-homing below finds the
        window already at home and returns it untouched.

        The repair stays, because the shape it covers is not COSMIC's alone:
        on KDE the events come from `kwinevents`, whose capabilities are
        WINDOW_EVENTS and nothing else, while the family belongs to
        `kdotool` -- so a window found through the fast path there genuinely
        does need re-homing before any window-family call can read it.

        Re-resolves by title and app_id through the family-consistent
        provider's own `windows()`, trading the event path's speed (already
        spent, since this runs after the window was found) for a handle
        later window-family calls can actually use. Neither field is a
        real cross-backend identity -- two windows can share both, and the
        same application can carry a different app_id on each side of an
        XWayland boundary -- so a match is only trusted when it is the
        *unique* one. No match, or more than one, leaves the question of
        which window was meant unanswered: the window closed in the gap,
        the consistent provider genuinely cannot see it, or two candidates
        are indistinguishable from here. Any of those hands back what was
        given rather than guessing, same as the composite's own fallback
        when no consistent member exists at all -- guessing wrong is worse
        than leaving the original, mismatched handle for the caller's next
        call to raise on honestly.
        """
        if window is None:
            return None
        family = self._window_family_provider(Capability.WINDOW_LIST)
        if family is None:
            return window
        return self._rehomed(window, family)

    def _rehomed(self, window, member):
        """`window` re-resolved through `member`'s own `windows()`, or itself.

        The re-resolution `_normalize_window` describes, factored out because
        `_route_window` needs the same thing against a member that is not the
        window family's provider. Neither title nor app_id is a real
        cross-backend identity, so only a *unique* match is trusted; anything
        else hands back what it was given, for the reasons
        `_normalize_window` gives at length.

        A member that cannot list windows cannot re-home one either, and
        saying so by raising would be wrong -- this is a best-effort repair
        of a handle that may well work as it is.

        **How much of this is reachable on COSMIC and niri, measured rather
        than reasoned.** The worry was that placement there has only `x11` to
        dispatch to while the window comes from the compositor, so every move
        of an Xwayland window would go through this match on two fields the
        paragraph above calls unreliable -- `app_id` in particular, which can
        differ across an Xwayland boundary. Live on COSMIC with an `xmessage`
        window, both members reported the same title *and* the same app_id
        (`'Xmessage'`), so the match succeeds and the worry did not
        materialize for the ordinary case.

        What it turned up instead was that the operation does not exist on
        those sessions at all: their X window manager is a shim that does not
        advertise `_NET_MOVERESIZE_WINDOW`, so `X11Backend` withholds
        `WINDOW_PLACEMENT` there and the call refuses by name long before
        reaching this method. The re-homing hazard is therefore real in shape
        and unreached in practice on the two desktops that made it ordinary;
        it stays guarded because the shape outlives the session that
        exposed it.

        A real identity would retire the hazard rather than guard it.
        `Window.pid` is the obvious one and COSMIC publishes no pid; the
        untried candidate is the window's own rectangle, which both members
        read in the same logical coordinate space and which two windows
        rarely share exactly. See docs/validation.md.
        """
        if window.backend is member:
            return window
        if not self._can_list(member):
            return window
        try:
            candidates = member.windows()
        except PyGUITestError:
            return window
        # The handle first, because it is the only evidence here that is an
        # identity rather than a resemblance. Two members can share a handle
        # namespace -- on KDE `kwinevents` and `kdotool` both speak KWin
        # UUIDs -- and where they do, the window the caller named is found by
        # being itself, even when another window shares its title and a name
        # match would have been ambiguous and declined.
        for candidate in candidates:
            if candidate.handle == window.handle:
                return candidate
        matches = [
            candidate
            for candidate in candidates
            if candidate.title == window.title and candidate.app_id == window.app_id
        ]
        if len(matches) != 1:
            return window
        if self._can_list(self._issuer(window)):
            return window if self._ambiguous_at_source(window) else matches[0]
        # An events-only issuer cannot be asked which window it meant, so a
        # name match is all that is left and it stands -- a deliberate limit
        # rather than an oversight. That issuer's handles are often from
        # *another* namespace, which is the case this method exists for
        # (COSMIC's zcosmic ids reaching x11), and there no handle can ever
        # match. "Closed, same namespace" and "live, different namespace" both
        # present as no handle match, so refusing would disable the
        # translation to close a narrower hazard than it opened. The residual,
        # stated plainly: where the members do share a namespace, a window
        # that closes between the event and the call can be replaced by the
        # one other window sharing its title and app_id.
        # `_ambiguous_at_source` closes that wherever the issuer can answer,
        # which is every member except this one.
        return matches[0]

    def _can_list(self, member):
        """Whether `member` can be asked for its own windows."""
        return (
            member is not None
            and Capability.WINDOW_LIST in member.capabilities
            and self._implements(member, "windows")
        )

    def _ambiguous_at_source(self, window):
        """Whether the issuer sees more than one window answering to `window`.

        Unique *in the destination's list* is not the same as unique, and the
        difference moves the wrong window. On a COSMIC session with Xwayland,
        a native Wayland window and an Xwayland one can share a title and an
        app_id: `cosmic` lists both, `x11` lists only the second. A move of
        the first then found exactly one candidate in x11's list -- the other
        window -- and substituting it was a silent success on a window the
        caller never named. The newer the window-list ordering, the more
        likely that is: the activated window is the one `find_window` hands
        back, and it is as likely to be the native one.

        So the issuer is asked how many windows it sees with that identity,
        and anything but one withdraws the substitution. Only a member that
        can list windows can answer; one that cannot -- `kwinevents`, whose
        capabilities are WINDOW_EVENTS alone -- leaves the question open
        rather than closed, and the historic behavior stands there. That is
        not a gap being waved through: on KDE the events member and `kdotool`
        speak the same KWin UUIDs, so its handle needs no translation to
        begin with.
        """
        issuer = self._issuer(window)
        if not self._can_list(issuer):
            return False
        try:
            mine = issuer.windows()
        except PyGUITestError:
            return True
        matches = [
            candidate
            for candidate in mine
            if candidate.title == window.title and candidate.app_id == window.app_id
        ]
        if len(matches) != 1:
            return True
        # And the one match has to be *this* window. A handle outlives the
        # window it names: close the COSMIC window and leave a same-titled
        # Xwayland one open, and the issuer's single match is that other
        # window -- which the destination's list also matches uniquely, so a
        # move of the closed window moved the survivor and reported success.
        # Comparing the backend-private handle is what separates "the window
        # I was given, found again" from "one window with the same name".
        return matches[0].handle != window.handle

    def _route_window(self, attr, capability, provider, args):
        """`(member, args)` for an operation whose first argument is a Window.

        A `Window` carries the member that issued it, and a handle only means
        anything to that member: `windows()` on COSMIC hands back
        `zcosmic_toplevel_handle_v1` ids, X11Backend hands back Xlib window
        objects, kdotool hands back KWin UUID strings. Routing purely by
        capability therefore had a live hole that `_window_family_provider`
        does not close, because it only coordinates the four capabilities in
        `_WINDOW_FAMILY`:

        - **COSMIC.** `CosmicBackend` serves WINDOW_LIST and WINDOW_MINIMIZE
          but not WINDOW_PLACEMENT, so with XWayland present the family check
          correctly hands the window *list* to `x11` -- and then
          `minimize_window` went to `cosmic`, whose `_toplevel()` cannot read
          an Xlib handle and raised `WindowNotFound` for a window that was
          right there.
        - **niri.** `NiriBackend` serves WINDOW_RESIZE without
          WINDOW_PLACEMENT, so `resize_window` had the same shape.

        So the member that issued the window is preferred wherever it can
        serve the operation at all -- which is the answer in both cases
        above, since the issuer is the only member that can read its own
        handle. Where it cannot, the capability's provider is still used, but
        the window is re-homed to it first (`_rehomed`), which is what keeps
        a window issued by an events-only member -- `kwinevents`, whose
        capabilities are WINDOW_EVENTS alone -- reaching `kdotool` the way it
        does today.

        A *raw handle* keeps the historic behavior untouched: only the
        caller knows whose namespace it is from, so it is handed to the
        provider as given. See `_issuer`.
        """
        window = args[0]
        issuer = self._issuer(window)
        if issuer is None or issuer is provider or provider is None:
            return provider, args
        if (
            issuer in self.members
            and capability in issuer.capabilities
            and self._implements(issuer, attr)
        ):
            return issuer, args
        return provider, (self._rehomed(window, provider), *args[1:])

    def member(self, name):
        """The member backend called `name`.

        How a caller reaches one backend's own extras through a composite --
        `session.backend.member("eiinput").restore_token`, the composed
        spelling of the `session.backend.restore_token` that `connect()`
        documents for a single named backend.

        Deliberately explicit rather than a `__getattr__` that forwards
        unknown attributes to whichever member happens to have one. Every
        other route through this class is capability-routed and written out
        (see this module's docstring on `capture`); a catch-all would answer
        `restore_token` from whichever backend was first in the list, which
        is exactly the kind of quiet wrong answer the rest of the class is
        built to avoid.

        The registry name is enough: a tool-backed backend reports which
        tool it found in its own name (`imagesearch:compare`,
        `input:wtype`, `capture:grim`, `clipboard:wl-paste`), and asking for
        `member("imagesearch")` should not require knowing which one was
        installed. The full name matches too, for a caller that has one.
        """
        for member in self.members:
            if member.name == name or member.name.split(":", 1)[0] == name:
                return member
        raise PyGUITestError(
            f"no member backend named {name!r}; this composite has "
            f"{', '.join(m.name for m in self.members)}"
        )

    def providers(self):
        """A capability -> backend name map, for diagnostics.

        Only what this composite actually declares, so the table cannot name
        a member for a capability `supports()` denies -- WINDOW_PID from a
        member whose windows the caller never sees being exactly that case.
        `report()` stays a per-*member* view and still shows it there, which
        is the honest answer to a different question: x11 does serve
        WINDOW_PID, for the windows x11 issues.
        """
        declared = self.capabilities
        return {
            cap.name: provider.name
            for cap in Capability
            if cap in declared
            and (provider := self._window_family_provider(cap)) is not None
        }

    @staticmethod
    def _implements(provider, attr):
        """Whether `provider` actually overrides `attr`.

        Declaring a capability is not the same as implementing it: every
        dispatched method also exists on GUIBackend as a stub that raises
        NotImplementedError, so hasattr() would say yes for a backend that
        never overrode it.
        """
        overridden = getattr(type(provider), attr, None)
        return overridden is not None and overridden is not getattr(
            GUIBackend, attr, None
        )

    def _check_implemented(self, provider, attr, capability):
        """Raise unless `provider` actually overrides `attr`.

        A plain hasattr() check would miss the common case: every dispatched
        method also exists on GUIBackend itself, as a stub that raises
        NotImplementedError -- so a member that declares the capability
        without actually overriding the method would satisfy hasattr() and
        then raise that bare, untyped error instead of the typed
        CapabilityUnsupported every other unsupported operation raises.
        Comparing the unbound function catches both that case and a member
        missing the method outright (GUIBackend.<attr> is then None too, so
        the comparison still holds).
        """
        if not self._implements(provider, attr):
            raise CapabilityUnsupported(
                capability,
                self.name,
                f"{provider.name} declares {capability.name} but has no {attr}()",
            )

    def _issuer(self, window):
        """The backend a Window names as its own, or None for a raw handle.

        Window.handle is documented backend-private: an X11 handle is an
        Xlib drawable, the GNOME Shell extension's is a stable_sequence
        integer, sway's is a node id. They are not interchangeable, so a
        Window issued by one backend cannot be passed to another --
        doing it turned a working per-window capture into
        "'int' object has no attribute 'get_geometry'" the first time a
        composite paired a Shell-extension window list with X11 capture.

        None means the caller passed a raw handle rather than a Window.
        Only the caller knows whose namespace that is from, so the
        historic behavior -- hand it to the capability's provider -- is
        kept for it.
        """
        return getattr(window, "backend", None)

    def _owner(self, window):
        """The *member* that issued `window`, or None.

        Distinct from _issuer on purpose. A Window naming a backend that
        is not a member of this composite is not a raw handle -- it is
        positively foreign, from a namespace nothing here can read -- so
        it must not be treated as "unknown, therefore fine to pass along".
        """
        issuer = self._issuer(window)
        return issuer if issuer in self.members else None

    def _geometry_of(self, window):
        """`window`'s rectangle, asked of the member that owns it.

        Prefers the owning member over the WINDOW_GEOMETRY provider for
        the same reason as above: the provider might be a different
        backend that cannot read this handle at all. Falls back to the
        provider when the owner does not serve geometry, or when the owner
        is unknown.

        The fallback re-homes first, the way `_route_window` does when an
        issuer cannot serve an operation. Without it this branch handed the
        provider a handle from someone else's namespace -- the one thing
        `_issuer` exists to prevent -- and `capture(window=...)` on a
        session whose window list comes from a WINDOW_EVENTS-only member
        (kwinevents paired with x11, no kdotool installed) reached
        `X11Backend.geometry()` with a KWin UUID string and died in
        python-xlib with a bare AttributeError. A raw handle is left alone:
        only its caller knows whose namespace it is from, which is the
        historic behavior `_issuer` documents for it.
        """
        owner = self._owner(window)
        if owner is not None and Capability.WINDOW_GEOMETRY in owner.capabilities:
            source = owner
        else:
            source = self.provider(Capability.WINDOW_GEOMETRY)
        if source is None:
            return None
        self._check_implemented(source, "geometry", Capability.WINDOW_GEOMETRY)
        if self._issuer(window) is not None:
            # Best-effort, exactly as `_rehomed` documents: where the
            # provider can see the window this repairs the handle, and where
            # it cannot -- measured live on KDE Wayland, where `x11.windows()`
            # lists only the XWayland video bridge because KWrite is a native
            # Wayland client with no X11 window at all -- it hands back the
            # original and lets the provider give its own answer. Refusing
            # here instead would reject the cases that work: a handle a
            # provider happens to read fine needs no re-homing at all.
            window = self._rehomed(window, source)
        return source.geometry(window)

    def _capture_members(self):
        """Every member that can actually grab pixels, in precedence order."""
        return [
            member
            for member in self.members
            if Capability.SCREEN_CAPTURE in member.capabilities
            and self._implements(member, "capture")
        ]

    @property
    def desktop_region_spans_desktop(self):
        """The SCREEN_INFO member's own answer; True with no member to ask.

        See `GUIBackend.desktop_region_spans_desktop`. Asked of the same
        member `desktop_region()` is routed to (`_DISPATCH` sends it to the
        SCREEN_INFO provider), so this flag can never describe a different
        region than the one the caller just read through this composite.
        With no provider at all, `desktop_region()` is the inherited None
        and nothing reads the flag; True keeps the default.
        """
        member = self.provider(Capability.SCREEN_INFO)
        if member is None:
            return True
        return getattr(member, "desktop_region_spans_desktop", True)

    def _lent_envelope(self):
        """The logical desktop rectangle, for the member doing the crop.

        The half a capture backend cannot know. A region is measured in
        the logical units `geometry()` and `screens()` answer in, and a
        screenshot is pixels; on a scaled session those are different
        units, and converting between them needs a logical desktop
        rectangle that no screenshot tool and no portal will ever report.
        Mutter's DisplayConfig is the one source a capture backend can ask
        by itself, which is why the conversion reached GNOME and nowhere
        else -- a KDE session at 150% cropped the wrong rectangle, with a
        zero exit and a plausible-looking image.

        This composite holds the other half already: its SCREEN_INFO
        member. `desktop_region()` is the preferred answer -- `(x, y,
        width, height)`, origin included -- because it is multi-output
        aware: every backend that reports screens at all now implements it
        (kscreen, cosmic, sway, hyprland, niri, gnomeshell, win32, macos
        -- see `GUIBackend.desktop_region`), which retired the reasoning
        an earlier version of this method rested on. That version answered
        only where `screens()` reported exactly **one** output, because a
        `Screen` carries no origin and two of them cannot be merged into a
        bounding box -- so a dual-monitor KDE session at 150% kept the
        very wrong-rectangle crop this mechanism was built to prevent,
        while the member's own `desktop_region()` sat unasked. The
        single-`screens()` reading stays only as the fallback for a member
        that predates `desktop_region` or declines it.

        Called at most once per region crop, and only where the probe in
        `capture.logical_envelope` came up empty -- it is handed over as
        a callable for exactly that reason.
        """
        member = self.provider(Capability.SCREEN_INFO)
        if member is None:
            return None
        if self._implements(member, "desktop_region"):
            region = member.desktop_region()
            if region is not None:
                return region
        if not self._implements(member, "screens"):
            return None
        screens = member.screens()
        if len(screens) != 1:
            return None
        return (0, 0, screens[0].width, screens[0].height)

    def _grab(self, path, region):
        """Capture through the first member that succeeds.

        One broken tool must not take the session's capture down with it.
        That is not a hypothetical: `gnome-screenshot -f` on GNOME Shell
        50.4 cannot reach the Shell's screenshot interface (post-42 it is
        restricted to an allowlist of senders), falls back to X11, which
        on a Wayland session grabs nothing, and then hangs until the
        timeout -- while python-xlib sat in the same composite, able to
        capture natively. The README already documents the identical
        shape for ImageMagick's `import` on Fedora 43. "Installed but
        non-functional" is a recurring condition here, not an accident.

        A member that fails is remembered and skipped for the rest of the
        session: the failure is a property of the installation, not of
        the moment, and re-trying it would pay the same 15s timeout on
        every single capture.

        Failing over is deliberately noisy. Silently rescuing the call
        would hide a real and fixable problem -- nothing else reports it,
        since `pyguitest doctor` sees the tool as present and the capture
        the fallback rescued did succeed.
        """
        candidates = self._capture_members()
        if not candidates:
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                _NO_CAPTURE_MEMBER,
            )

        errors = []
        for member in candidates:
            previous = self._capture_failed.get(id(member))
            if previous is not None:
                errors.append((member, previous))
                continue
            try:
                # The envelope is lent *around* the call rather than passed
                # into it: see _lent_envelope, and capture.envelope_hint for
                # why it is not an argument.
                with _capture.envelope_hint(self._lent_envelope):
                    return member.capture(path=path, region=region)
            except CaptureRegionUnsupported as exc:
                # A valid, on-screen region this member cannot serve on its
                # own (a rectangle spanning two outputs on a per-output
                # backend) -- but another member might (portalcapture shoots
                # the whole desktop and crops). Try the next WITHOUT caching:
                # the member is fine for every region it can serve, so
                # blacklisting it would wrongly take the whole session's
                # capture down over one awkward rectangle.
                errors.append((member, exc))
                continue
            except PyGUITestError as exc:
                # Only a failure of the *mechanism* is cached. A ValueError
                # from a malformed region is the caller's mistake and would
                # fail identically on every member, so it is left to
                # propagate rather than retried four times.
                self._capture_failed[id(member)] = exc
                errors.append((member, exc))
                if member is not candidates[-1]:
                    warnings.warn(
                        f"{member.name} failed and will be skipped for the "
                        f"rest of this session: {exc}",
                        CaptureFallbackWarning,
                        stacklevel=3,
                    )

        if len(errors) == 1:
            raise errors[0][1]
        first = errors[0][1]
        summary = "; ".join(f"{member.name}: {exc}" for member, exc in errors)
        # The one path worth naming here is the one that was never tried:
        # portalcapture is registered opt_in, so automatic composition
        # never includes it. Naming the members that just failed would be
        # advice to retry what is listed as broken in the same sentence.
        raise PyGUITestError(
            f"every capture backend failed -- {summary}. One capture path is "
            "never composed automatically, because its first use prompts for "
            'consent: connect(backend="portalcapture") goes through the '
            "Screenshot portal and needs no tool installed."
        ) from first

    def capture(self, window=None, path=None, region=None):
        """Screenshot the desktop, one window, or one rectangle.

        The only operation here that can need two members. Three routes, in
        order:

        1. a `window` goes to a native per-window grab, so an occluded or
           partly offscreen window still comes back whole and undamaged.
           The MEMBER that issued the window is preferred whenever it can
           grab -- the same prefer-the-issuer rule _route_window and
           _geometry_of apply -- and the highest-priority WINDOW_CAPTURE
           member takes a raw handle, or a window it issued itself.
           Handles are backend-private, so a foreign one is meaningless to
           anyone else; a window from a backend that is not a member at
           all never takes this route. See _owner and _issuer.
        2. otherwise a `window` is resolved to its rectangle -- through the
           member that owns it where possible -- and handed to a
           SCREEN_CAPTURE member as a region. Cropped out of a screen shot,
           so whatever is stacked on top of the window is in the image too
           -- the honest limit of this route, and why it is second;
        3. no window: SCREEN_CAPTURE alone, with any region passed on.

        The pixel grab itself is tried against each capable member in turn
        rather than only the first -- see _grab.

        Raises CapabilityUnsupported naming the missing half, rather than
        the generic "no member provides it" -- on a session with a
        screenshot tool but no geometry source, knowing *which* piece is
        absent is the difference between a fixable message and a dead end.
        """
        # Validated here, once, rather than left to whichever member the
        # grab happens to reach. Every backend checks it too, but relying
        # on that would make a malformed region's error depend on which
        # member won -- and would let a caller's mistake be mistaken for a
        # broken backend and fail the call over to the next one.
        region = check_region(region, window)

        # The native per-window grab is tried before anything is required
        # of SCREEN_CAPTURE, because it needs nothing from it. Checking
        # for a pixel-grabbing member first refused a capture that would
        # have worked: on GNOME Wayland, X11Backend provides
        # WINDOW_CAPTURE (GetImage on an X11 client's own drawable
        # succeeds there -- measured) while SCREEN_CAPTURE has no provider
        # at all, since the root is unreadable and no screenshot tool can
        # run. That is a real session, not a contrived one.
        if window is not None:
            issuer = self._issuer(window)
            # Prefer the MEMBER that issued the window's handle when it can
            # grab the window natively, exactly as _route_window and
            # _geometry_of prefer the issuer. On COSMIC + XWayland the window
            # is x11-issued (x11 serves the window family) while the
            # highest-priority WINDOW_CAPTURE provider is cosmic; grabbing
            # through cosmic there falls back to the whole-output crop below,
            # which bakes in whatever occludes the window, where
            # x11.capture(window=...) reads the window's own drawable
            # un-occluded. When the issuer *is* the top provider (or there is
            # none), this is identical to the provider path that follows.
            # `_owner`, not `_issuer`: a Window naming a backend that is not
            # a member is positively foreign (see _owner's docstring), and
            # this branch must not become the one place the composite calls
            # a backend it does not contain -- the foreign window falls
            # through to the geometry-plus-crop route instead, as it always
            # did.
            owner = self._owner(window)
            if (
                owner is not None
                and Capability.WINDOW_CAPTURE in owner.capabilities
                and self._implements(owner, "capture")
            ):
                return owner.capture(window=window, path=path)
            native = self.provider(Capability.WINDOW_CAPTURE)
            if native is not None and issuer in (None, native):
                self._check_implemented(native, "capture", Capability.WINDOW_CAPTURE)
                return native.capture(window=window, path=path)

        if not self._capture_members():
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE, self.name, _NO_CAPTURE_MEMBER
            )
        if window is None:
            return self._grab(path, region)

        rectangle = self._geometry_of(window)
        if rectangle is None:
            raise CapabilityUnsupported(
                Capability.WINDOW_CAPTURE,
                self.name,
                f"{self._capture_members()[0].name} can capture pixels but no "
                "member provides WINDOW_GEOMETRY or WINDOW_CAPTURE, so a "
                "window cannot be resolved to a rectangle",
            )
        try:
            return self._grab(path, rectangle)
        except ValueError as exc:
            # The caller named a window and never a region, so a complaint
            # about a rectangle's bounds has to be put in those terms.
            raise CaptureRegionUnsupported(
                f"{window!r} at {tuple(rectangle)} is not wholly on the "
                "desktop, and no backend here reads a window's own pixels, so "
                f"it cannot be captured where it is; move it on screen: {exc}"
            ) from exc

    def close(self):
        """Close every member, even when an earlier one fails to.

        Each close is best-effort, the shape Session.drag uses for its own
        cleanup: a member whose close() raises -- its process already gone,
        its socket torn down under it -- must not leave every member after
        it leaked, and the leak is real state (an open /dev/uinput device,
        a live X connection), not just memory. Exception, not BaseException,
        for drag's reason too: a KeyboardInterrupt arriving mid-teardown is
        the user aborting and must still win.
        """
        for member in self.members:
            with contextlib.suppress(Exception):
                member.close()

    def report(self):
        """Show which member serves which capability."""
        lines = [f"composite of {len(self.members)} backend(s)"]
        for member in self.members:
            served = sorted(
                cap.name
                for cap in member.capabilities
                if self._window_family_provider(cap) is member
            )
            summary = ", ".join(served) or "nothing (shadowed)"
            lines.append(f"  {member.name}: {summary}")
        return "\n".join(lines)


def _delegate(attr, capability):
    """Build a method that routes `attr` to whichever member provides it."""

    def method(self, *args, **kwargs):
        """Call the member that provides this capability."""
        provider = self._window_family_provider(capability)
        # `provider is not None` first: with no member to inject through,
        # nothing can reach the desktop ahead of the modifier, and the
        # typed CapabilityUnsupported below is the documented answer -- a
        # suite's `except CapabilityUnsupported: skip` must keep working on
        # a session that holds keys but has no pointer at all.
        if provider is not None and attr in _INJECTS_PAST_HELD_KEYS:
            for member in self.members:
                if member is provider:
                    # The holder's own call: press/release reach it by
                    # design, and its type_text carries its own refusal.
                    continue
                held = getattr(member, "undelivered_held_keys", ())
                if held:
                    if attr == "release_button":
                        # Delivered before it is reported: refusing it left
                        # the button down on the real desktop, with a
                        # caller's own `finally` unable to let go of it.
                        # Checked like the ordinary dispatch below does
                        # before calling: a provider that declares the
                        # capability but inherits the stub would otherwise
                        # leak NotImplementedError past callers holding
                        # `except CapabilityUnsupported` -- and only when a
                        # hold was queued, the one path that skipped it.
                        self._check_implemented(provider, attr, capability)
                        getattr(provider, attr)(*args, **kwargs)
                        raise PyGUITestError(
                            f"the button was released, but {member.name} is "
                            f"still holding {list(held)} undelivered, so the "
                            "release reached the desktop without the modifier. "
                            "Connect through a transport that delivers holds "
                            'immediately (connect(backend="pointer")) for a '
                            "modifier held around a pointer action"
                        )
                    raise PyGUITestError(
                        f"{member.name} is still holding {list(held)} "
                        "undelivered -- a batching tool only delivers its "
                        f"holds when the last held key is released, so this "
                        f"{attr} would reach the desktop before the modifier "
                        "does. Release the held key first, use send_keys() "
                        "for a pure key combination, or connect through a "
                        "transport that delivers holds immediately "
                        '(connect(backend="pointer")) for a modifier held '
                        "around a pointer action"
                    )
        if attr in _WINDOW_ARGUMENT:
            # Every _WINDOW_ARGUMENT method spells its first parameter
            # `window` (test_composite pins the names), so the keyword
            # spelling folds into the positional slot and routes the same.
            if not args and "window" in kwargs:
                args = (kwargs.pop("window"),)
            if args:
                provider, args = self._route_window(attr, capability, provider, args)
        if attr in _INHERITED_DEFAULT and (
            provider is None or not self._implements(provider, attr)
        ):
            # The base-class body is the documented answer for these (see
            # _INHERITED_DEFAULT), so give it -- bound to the composite,
            # which is as much a GUIBackend as any member -- rather than
            # demand an override no member has.
            return getattr(GUIBackend, attr)(self, *args, **kwargs)
        if provider is None:
            raise CapabilityUnsupported(
                capability, self.name, "no member backend provides it"
            )
        self._check_implemented(provider, attr, capability)
        return getattr(provider, attr)(*args, **kwargs)

    method.__name__ = attr
    method.__qualname__ = f"CompositeBackend.{attr}"
    method.__doc__ = f"Delegated to the member providing {capability.name}."
    return method


# Bound explicitly rather than through __getattr__. That hook only fires when
# normal attribute lookup *fails*, and every one of these names is defined on
# GUIBackend -- so __getattr__ would never run and each call would hit the
# base class's raising stub instead of the member that can serve it.
for _attr, _capability in _DISPATCH.items():
    setattr(CompositeBackend, _attr, _delegate(_attr, _capability))
