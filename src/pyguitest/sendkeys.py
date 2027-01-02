"""The X11::GUITest SendKeys grammar, one call at a time.

Lifted out of `Session.send_keys` rather than written fresh. That method was
one function holding three closures over four pieces of mutable state --
which keys are held, whether a group is open, and two per-call lookups from
the backend -- and it scored 26 on cyclomatic complexity, the single worst
in the package and the reason the ceiling exists at all.

Nothing about the grammar changed in the move. The state the closures shared
is this object's attributes, and each branch of the old loop is a method, so
the pieces can be read (and their comments kept) without holding the whole
tokenizer in mind at once. `Session.send_keys` keeps the documentation,
because that is where a caller looks for it.

Everything routes back through the `Session` rather than its backend:
`tap_key`/`press_key`/`release_key`/`wait` apply the session's configured
delays, and skipping them would make a refactor silently change timing.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import TYPE_CHECKING

from .capabilities import Capability
from .errors import CapabilityUnsupported

if TYPE_CHECKING:  # pragma: no cover - import cycle, types only
    from . import Session

MODIFIER_SIGILS = frozenset("^%+#&")
"""Every character the send_keys grammar reads as a modifier.

The union of what the backends map, not any one backend's set: `&` (AltGr) is
`ISO_Level3_Shift` on X11 and the right Alt key under uinput, and a Mac has no
equivalent at all. Kept here so a sigil a backend lacks is *refused* rather
than typed as text -- see `KeySender.character`.
"""

__all__ = ["KeySender"]


class KeySender:
    """One `send_keys()` call, and the state it carries while running."""

    def __init__(self, session: Session) -> None:
        """Bind to `session` and read the backend's key tables once."""
        self.session = session
        self.modifiers = session.backend.MODIFIER_KEYS
        self.aliases = session.backend.KEY_ALIASES
        # Not .get(): every backend's MODIFIER_KEYS names a Shift key, and
        # press_literal cannot type a shifted character without one. Missing
        # it is a broken backend, and better reported here than as a
        # TypeError inside its key lookup halfway through the string.
        self.shift_name = self.modifiers["+"]
        self.held: list[str] = []
        self.groups: list[int] = []
        """How many modifiers were held when each open `(` group began.

        A stack, not a flag. `held` is flat and `)` used to release all of
        it, so a nested group's close took its parent's modifiers with it:
        `send_keys("^(+(l)x)")` -- Ctrl+Shift+l, then Ctrl+x -- tapped `x`
        with nothing held at all, because the inner `)` released Shift
        *and* Ctrl. Recording the depth each group opened at means a `)`
        can release exactly what its own `(` added. The docstring's own
        `^(+(l))` example never showed it: nothing sits between the two
        `)`, so releasing everything early looked identical.
        """

    # -- the pieces the old closures were ----------------------------------

    def release_held(self) -> None:
        """Release every held modifier, newest first, and end any group."""
        for name in reversed(self.held):
            self.session.release_key(name)
        self.held.clear()
        self.groups.clear()

    def close_group(self) -> None:
        """Release what the innermost open `(` group added, and nothing more.

        What `)` does. An unmatched `)` -- no group open -- releases
        everything, which is what it did before groups were tracked
        separately; a script relying on that keeps working rather than
        gaining a new `ValueError` for something the grammar has always
        tolerated.
        """
        if not self.groups:
            self.release_held()
            return
        depth = self.groups.pop()
        for name in reversed(self.held[depth:]):
            self.session.release_key(name)
        del self.held[depth:]

    def press_literal(self, char: str) -> None:
        """Type one character, adding Shift only when it is not already held.

        The auto-Shift is not in `self.held` -- it belongs to this one
        character, not to a group `send`'s cleanup should know about -- so
        its release has to be paired here: a tap that raises (an unmapped
        key, a backend dying, an interrupt) must not leave Shift physically
        held on the real keyboard, silently shift-modifying everything the
        *user* types next. Same unwinding shape as Session.drag, for the
        same reason: a failed tap usually means the release fails too, and
        the tap's own error is the one that must reach the caller.
        """
        name, needs_shift = self.session.backend.resolve_char_key(char)
        if not (needs_shift and self.shift_name not in self.held):
            self.session.tap_key(name)
            return
        self.session.press_key(self.shift_name)
        try:
            self.session.tap_key(name)
        except BaseException:
            with contextlib.suppress(Exception):
                self.session.release_key(self.shift_name)
            raise
        self.session.release_key(self.shift_name)

    @staticmethod
    def scan_brace(keys: str, start: int) -> tuple[str, int]:
        """The contents of the `{...}` opening at `start`, and what follows it.

        `{}}` is the escape for a literal closing brace, so a `}` directly
        after an *empty* pair belongs to this token rather than starting the
        next one. Only an empty pair: after a named token the same `}` is
        the next literal character, so `{TAB}}` is Tab followed by a typed
        brace -- absorbing it there turned the token into the unknown key
        name `TAB}` and blamed the caller for a well-formed string.
        """
        end = keys.find("}", start + 1)
        if end == -1:
            raise ValueError(f"unterminated '{{' in send_keys at position {start}")
        if end == start + 1 and keys[end + 1 : end + 2] == "}":
            end += 1
        return keys[start + 1 : end], end + 1

    def brace(self, content: str) -> None:
        """Run one `{...}`: key names, repeat counts and pauses."""
        tokens = [t for t in content.split(" ") if t]
        if not tokens:
            raise ValueError("empty {} in send_keys")
        pending_pause = False
        # (callable, key argument) for a repeat count. Annotated because
        # the two callables assigned below name their parameter
        # differently, which is enough to stop the type being inferred.
        last_action: tuple[Callable[[str], None], str] | None = None
        for token in tokens:
            # A signed integer counts as numeric, not just an unsigned one:
            # `isdigit()` is False for "-1", so a negative repeat count used
            # to fall through to the key-name branch and be pressed as a key
            # called "-1". That surfaced from the backend as `unknown key
            # name '-1'`, which blames the key vocabulary for what is a
            # malformed count -- and left `count`'s own "non-positive"
            # guard reachable only by a literal zero.
            if token.lstrip("-").isdigit() and token.count("-") <= 1:
                pending_pause = self.count(token, pending_pause, last_action)
                continue
            if token.upper() == "PAUSE":
                pending_pause = True
                continue
            if pending_pause:
                raise ValueError(
                    f"'PAUSE' in send_keys must be followed by a number of "
                    f"milliseconds, not {token!r}; the Pause *key* is "
                    "{PAU}"
                )
            if len(token) == 1:
                last_action = (self.press_literal, token)
            else:
                last_action = (
                    self.session.tap_key,
                    self.aliases.get(token.upper(), token),
                )
            last_action[0](last_action[1])
        if pending_pause:
            # Every other malformed {} construct in this module raises --
            # an unterminated brace, an empty brace, an orphan repeat
            # count. A bare `{PAUSE}` was the one that did not: it set the
            # flag, the token loop ended with nothing to consume it, and
            # the call pressed nothing, waited for nothing and said
            # nothing.
            raise ValueError(
                "'PAUSE' in send_keys must be followed by a number of "
                "milliseconds; '{PAUSE}' on its own waits for nothing, and "
                "the Pause *key* is {PAU}"
            )

    def count(
        self,
        token: str,
        pending_pause: bool,
        last_action: tuple[Callable[[str], None], str] | None,
    ) -> bool:
        """Apply a numeric token -- a pause in ms, or a repeat of the last key.

        Returns the new `pending_pause`, which a pause consumes.
        """
        count = int(token)
        if pending_pause:
            # Checked before the repeat-count guard below, which would
            # otherwise reject `{PAUSE 0}` by calling a pause a "repeat
            # count" and sending a caller to the wrong mental model. A
            # zero-millisecond pause is a no-op, not a malformed construct.
            if count < 0:
                raise ValueError(
                    f"'PAUSE' in send_keys needs a non-negative number of "
                    f"milliseconds, not {token!r}"
                )
            if count:
                self.session.wait(count / 1000)
            return False
        if count <= 0:
            raise ValueError(f"non-positive repeat count {token!r} in send_keys")
        if last_action is None:
            raise ValueError(f"repeat count {token!r} with no preceding key")
        action, arg = last_action
        for _ in range(count - 1):
            action(arg)
        return False

    # -- the loop ----------------------------------------------------------

    def send(self, keys: str) -> None:
        """Walk `keys`, acting on each character of the grammar.

        Releases any modifier still held on the way out, success or not.
        Without the unwinding release, an exception raised mid-group -- an
        unmapped character inside `%(...)`, say -- left that modifier
        held on the real keyboard with nothing left in this call to
        release it; same for `keys` itself ending before its own closing
        `)`. On a well-formed string that runs to completion, `held` is
        already empty by the time this runs, so it is a no-op there.

        Not a plain `finally`, for Session.drag's reason: a send that died
        usually means the backend died, so the cleanup release is likely
        to raise too, and in a `finally` that second error would *replace*
        the first -- the caller would see "release failed" and never learn
        which keystroke never arrived. The cleanup's own error is
        suppressed on the unwinding path only; a release failure after a
        clean run still surfaces.
        """
        try:
            i, n = 0, len(keys)
            while i < n:
                char = keys[i]
                if char == "{":
                    content, i = self.scan_brace(keys, i)
                    self.brace(content)
                    continue
                if char == ")":
                    self.close_group()
                    i += 1
                    continue
                step = self.character(char, keys, i, n)
                if step is not None:
                    i = step
                    continue
                i += 1
                if not self.groups:
                    self.release_held()
        except BaseException:
            with contextlib.suppress(Exception):
                self.release_held()
            raise
        self.release_held()

    def character(self, char: str, keys: str, i: int, n: int) -> int | None:
        """Act on one ordinary character.

        Returns the index to continue from when it consumed more than
        itself -- a modifier opening a group -- and None when the caller
        should advance by one and close any ungrouped modifiers, which is
        what makes `%(f)q` press Alt-f and then a plain q.
        """
        if char == "~":
            self.session.tap_key(self.aliases["ENT"])
            return None
        if char in self.modifiers:
            name = self.modifiers[char]
            if i + 1 < n and keys[i + 1] == "(":
                self.groups.append(len(self.held))
                # Not pressed again when an enclosing group already holds
                # it, and so not recorded again either -- which is what
                # stops the inner `)` from releasing it. `^(^(a)b)` used to
                # press Control twice and let go of it at the inner `)`,
                # sending `b` with nothing held while the outer group was
                # still open; the depth pushed above is what the inner `)`
                # pops, and with nothing appended it releases nothing.
                if name not in self.held:
                    self.session.press_key(name)
                    self.held.append(name)
                return i + 2
            self.session.tap_key(name)
            return None
        if char == "(":
            self.groups.append(len(self.held))
            return None
        if char in MODIFIER_SIGILS:
            # A sigil of the grammar that *this* backend has no modifier for.
            # Falling through to `press_literal` typed it: macquartz has no
            # `&`, so `send_keys("&(q)")` -- which the recorder emits for an
            # AltGr chord, and which a Linux-authored script spells the same
            # way -- typed a literal ampersand into the focused application
            # and reported success, because `_CHAR_KEYS["&"]` is shift-7.
            # macquartz's own MODIFIER_KEYS docstring says a refusal a caller
            # can see beats a silent change of meaning; this is that refusal.
            #
            # CapabilityUnsupported rather than ValueError, by send_keys'
            # documented split: the string is well formed and it is this
            # desktop that cannot serve it.
            raise CapabilityUnsupported(
                Capability.KEY_EVENT,
                getattr(self.session.backend, "name", None),
                f"{char!r} is a send_keys modifier this backend has no key "
                f"for; it offers {''.join(sorted(self.modifiers))}",
            )
        self.press_literal(char)
        return None
