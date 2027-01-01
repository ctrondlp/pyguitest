"""Whether each declared capability is detected at runtime or merely asserted.

`gui.supports()` is the contract the API is shaped around, and it is only as
good as the declarations behind it. An assertion is correct whenever building
the backend already proves the capability -- `x11` verifies XTEST before it
exists at all, so its input claims cannot be false. It is incorrect when the
backend can exist while the capability does not, and that failure is the worst
shape available: `supports()` answers yes, the call reports success, and
nothing happened.

This is the guard over `scripts/capability-audit.py`, which reads the
declarations statically. Two things can rot, and one test each:

- the analysis stops being able to read a declaration, so the audit silently
  covers less than it claims to;
- a new unconditional claim appears without anyone having asked whether
  construction proves it.
"""

import importlib.util
import pathlib
import unittest

SCRIPT = (
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "capability-audit.py"
)


def load_audit():
    """Import the audit, whose filename is not a valid module name."""
    spec = importlib.util.spec_from_file_location("capability_audit", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Unconditional claims that have been reviewed and found safe -- in each case
# constructing the backend proves the capability, or the platform provides it
# unconditionally (user32 is always there on Windows; CoreGraphics answers on a
# Mac with nothing granted). The reasons live in each `capabilities` docstring,
# which is where a reader looking at one backend will find them.
#
# A claim MISSING from this table is not a failure: it means something became
# conditional, which is an improvement, and the entry can be trimmed whenever
# convenient. A claim NOT in it fails the test below, which is the point.
REVIEWED = {
    "AtspiBackend": {
        "ELEMENT_ACTION",
        "ELEMENT_TREE",
        "WINDOW_ACTIVATE",
        "WINDOW_LIST",
        "WINDOW_STATE",
    },
    "CosmicBackend": {
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CLOSE",
        "WINDOW_EVENTS",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_MAXIMIZE",
        "WINDOW_MINIMIZE",
        "WINDOW_STATE",
    },
    "GnomeShellBackend": {
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_EVENTS",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_PLACEMENT",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
    },
    "HyprlandBackend": {
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CLOSE",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_PLACEMENT",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
    },
    "InputCaptureBackend": {"INPUT_CAPTURE"},
    "KdotoolBackend": {
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CLOSE",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_PLACEMENT",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
    },
    "KScreenBackend": {"SCREEN_INFO"},
    "KWinEventsBackend": {"WINDOW_EVENTS"},
    "MacosBackend": {
        "POINTER_QUERY",
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CAPTURE",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_PID",
        "WINDOW_STATE",
    },
    "NiriBackend": {
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CLOSE",
        "WINDOW_EVENTS",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_PID",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
    },
    "NullBackend": {"PROCESS_LAUNCH", "TIMING"},
    "PortalBackend": {
        "KEY_EVENT",
        "POINTER_BUTTON",
        "POINTER_SCROLL",
        "TEXT_ENTRY",
    },
    "PortalCaptureBackend": {"SCREEN_CAPTURE"},
    "SwayBackend": {
        "SCREEN_INFO",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CLOSE",
        "WINDOW_EVENTS",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_PLACEMENT",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
    },
    "ToolCaptureBackend": {"SCREEN_CAPTURE"},
    "ToolClipboardBackend": {"CLIPBOARD"},
    "ToolImageSearchBackend": {"IMAGE_LOCATE"},
    "UiaBackend": {"ELEMENT_ACTION", "ELEMENT_GEOMETRY", "ELEMENT_TREE"},
    "UinputBackend": {
        "KEY_EVENT",
        "POINTER_BUTTON",
        "POINTER_MOVE",
        "POINTER_SCROLL",
        "TEXT_ENTRY",
    },
    "Win32Backend": {
        "CLIPBOARD",
        "INPUT_STATE_QUERY",
        "KEY_EVENT",
        "POINTER_BUTTON",
        "POINTER_MOVE",
        "POINTER_QUERY",
        "POINTER_SCROLL",
        "SCREEN_CAPTURE",
        "SCREEN_INFO",
        "TEXT_ENTRY",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CAPTURE",
        "WINDOW_CLOSE",
        "WINDOW_CURSOR_QUERY",
        "WINDOW_EVENTS",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_LOWER",
        "WINDOW_MAXIMIZE",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_PLACEMENT",
        "WINDOW_RESIZE",
        "WINDOW_STATE",
        "WINDOW_TITLE_SET",
    },
    "X11Backend": {
        "INPUT_STATE_QUERY",
        "KEY_EVENT",
        "POINTER_BUTTON",
        "POINTER_MOVE",
        "POINTER_QUERY",
        "POINTER_SCROLL",
        "SCREEN_INFO",
        "TEXT_ENTRY",
        "WINDOW_ACTIVATE",
        "WINDOW_AT_POINT",
        "WINDOW_CAPTURE",
        "WINDOW_CURSOR_QUERY",
        "WINDOW_GEOMETRY",
        "WINDOW_LIST",
        "WINDOW_LOWER",
        "WINDOW_MINIMIZE",
        "WINDOW_PID",
        "WINDOW_STATE",
        "WINDOW_TITLE_SET",
    },
}


class TestTheAuditCanStillReadTheSource(unittest.TestCase):
    def test_every_declaration_is_modelled(self):
        # A declaration written in a shape the analysis cannot read is not a
        # declaration it can vouch for, and the audit would quietly cover less
        # than it reports. The fix is to teach the analysis the shape, not to
        # relax this.
        table = load_audit().analyse()
        unmodelled = {
            f"{decl.module}:{decl.backend}": decl.unmodelled
            for decl in table.values()
            if decl.unmodelled
        }
        self.assertEqual(
            unmodelled,
            {},
            "scripts/capability-audit.py cannot read these declarations; "
            "teach _evaluate/_statement the shape",
        )

    def test_it_finds_the_backends_at_all(self):
        # Guards against the analysis silently matching nothing -- a renamed
        # directory or a changed method name would otherwise make every test
        # here pass by covering zero backends.
        table = load_audit().analyse()
        self.assertGreater(len(table), 15)
        self.assertIn(("x11.py", "X11Backend"), table)


class TestNoUnreviewedUnconditionalClaims(unittest.TestCase):
    """A capability asserted from platform identity rather than detected.

    Fine where constructing the backend proves it. Not fine otherwise, and the
    difference is invisible at the call site -- which is why a new one has to
    be looked at rather than merely noticed.
    """

    def test_no_new_unconditional_claims(self):
        table = load_audit().analyse()
        surprises = {}
        for decl in table.values():
            new = decl.unconditional - REVIEWED.get(decl.backend, set())
            if new:
                surprises[f"{decl.module}:{decl.backend}"] = sorted(new)
        self.assertEqual(
            surprises,
            {},
            "these capabilities are claimed unconditionally and have not been "
            "reviewed. Either probe them at runtime, or -- if building the "
            "backend already proves them -- say why in the `capabilities` "
            "docstring and add them to REVIEWED here",
        )


class TestTheShapesTheAnalysisMustGetRight(unittest.TestCase):
    """Each construct a `capabilities` body can use, stated directly.

    No backend writes most of these today, which is exactly why they are here:
    the first one that does must not be mis-read, and the failure would be
    silent. Every case below was wrong in the first version of the analysis.
    """

    def classify(self, body, prelude=()):
        source = (
            "".join(f"{line}\n" for line in prelude)
            + "class Snippet:\n    @property\n    def capabilities(self):\n"
            + "".join(f"        {line}\n" for line in body)
        )
        return load_audit().analyse_source(source)

    def test_a_local_binding_shadows_a_module_constant(self):
        # As it does at runtime. Reading the module's value would report a set
        # the function never returns.
        decl = self.classify(
            [
                "CAPS = {Capability.TEXT_ENTRY}",
                "return CapabilitySet(CAPS)",
            ],
            prelude=["CAPS = {Capability.KEY_EVENT}"],
        )
        self.assertIn("TEXT_ENTRY", decl.unconditional)
        self.assertNotIn("KEY_EVENT", decl.caps)

    def test_a_module_constant_is_still_resolved_when_not_shadowed(self):
        decl = self.classify(
            ["return CapabilitySet(CAPS)"],
            prelude=["CAPS = {Capability.KEY_EVENT}"],
        )
        self.assertIn("KEY_EVENT", decl.unconditional)
        self.assertFalse(decl.unmodelled)

    def test_an_unresolved_name_is_reported_not_emptied(self):
        # An import, or a constant shape `_module_constants` cannot read.
        # Silently returning empty would leave both guards passing.
        decl = self.classify(["return CapabilitySet(IMPORTED_FROM_ELSEWHERE)"])
        self.assertEqual(decl.caps, {})
        self.assertTrue(decl.unmodelled)

    def test_a_conditional_assignment_keeps_the_path_that_skips_it(self):
        decl = self.classify(
            [
                "caps = {Capability.TEXT_ENTRY}",
                "if self.flag:",
                "    caps = set()",
                "return CapabilitySet(caps)",
            ]
        )
        # Present when the branch does not run, so conditional, not absent.
        self.assertIn("TEXT_ENTRY", decl.probed)

    def test_an_intersecting_augmented_assignment_narrows(self):
        decl = self.classify(
            [
                "caps = {Capability.TEXT_ENTRY, Capability.KEY_EVENT}",
                "caps &= {Capability.KEY_EVENT}",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertIn("KEY_EVENT", decl.unconditional)
        self.assertNotIn("TEXT_ENTRY", decl.caps)

    def test_an_unsupported_augmented_operator_is_reported(self):
        decl = self.classify(
            [
                "caps = {Capability.TEXT_ENTRY}",
                "caps ^= {Capability.KEY_EVENT}",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertTrue(decl.unmodelled)

    def test_a_call_it_cannot_resolve_is_reported_not_emptied(self):
        # Returning an empty set here would drop every capability the helper
        # provides, silently. Unwrapping the first argument of an arbitrary
        # call would invent a declaration instead.
        decl = self.classify(["return self._detect()"])
        self.assertEqual(decl.caps, {})
        self.assertTrue(decl.unmodelled)

    def test_the_set_constructors_are_still_unwrapped(self):
        for call in ("CapabilitySet", "frozenset", "set"):
            with self.subTest(call=call):
                decl = self.classify([f"return {call}({{Capability.TEXT_ENTRY}})"])
                self.assertIn("TEXT_ENTRY", decl.unconditional)
                self.assertFalse(decl.unmodelled)

    def test_a_try_is_reported_rather_than_read_as_its_success_path(self):
        # A handler can return a different set, so reading only the body would
        # report the probe's capabilities as certain.
        decl = self.classify(
            [
                "try:",
                "    return CapabilitySet({Capability.TEXT_ENTRY})",
                "except Exception:",
                "    return CapabilitySet()",
            ]
        )
        self.assertTrue(decl.unmodelled)

    def test_an_unconditional_discard_is_not_a_claim(self):
        decl = self.classify(
            [
                "caps = {Capability.TEXT_ENTRY, Capability.KEY_EVENT}",
                "caps.discard(Capability.TEXT_ENTRY)",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertNotIn("TEXT_ENTRY", decl.caps)
        self.assertIn("TEXT_ENTRY", decl.withheld)
        self.assertIn("KEY_EVENT", decl.unconditional)

    def test_a_set_built_in_both_branches_is_not_lost(self):
        # Each branch binds the name in its own scope; without carrying those
        # bindings back out the return reports neither capability.
        decl = self.classify(
            [
                "caps = set()",
                "if self.flag:",
                "    caps = {Capability.TEXT_ENTRY}",
                "else:",
                "    caps = {Capability.KEY_EVENT}",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertEqual(set(decl.probed), {"TEXT_ENTRY", "KEY_EVENT"})
        self.assertEqual(decl.unconditional, frozenset())

    def test_a_conditional_expression_stays_conditional(self):
        decl = self.classify(
            ["return CapabilitySet({Capability.TEXT_ENTRY} if self.on else set())"]
        )
        self.assertIn("TEXT_ENTRY", decl.probed)

    def test_both_arms_of_a_conditional_expression_is_unconditional(self):
        # The counterpart: present either way, so nothing is being probed.
        decl = self.classify(
            [
                "return CapabilitySet(",
                "    {Capability.TEXT_ENTRY} if self.on else {Capability.TEXT_ENTRY}",
                ")",
            ]
        )
        self.assertIn("TEXT_ENTRY", decl.unconditional)

    def test_a_redundant_conditional_add_does_not_demote_the_claim(self):
        # Both executions return TEXT_ENTRY, so it is unconditional however
        # many times a branch re-adds it.
        decl = self.classify(
            [
                "caps = {Capability.TEXT_ENTRY}",
                "if self.flag:",
                "    caps.add(Capability.TEXT_ENTRY)",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertIn("TEXT_ENTRY", decl.unconditional)

    def test_a_conditional_add_of_something_new_is_probed(self):
        decl = self.classify(
            [
                "caps = {Capability.KEY_EVENT}",
                "if self.flag:",
                "    caps.add(Capability.TEXT_ENTRY)",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertIn("KEY_EVENT", decl.unconditional)
        self.assertIn("TEXT_ENTRY", decl.probed)

    def test_a_conditional_removal_leaves_it_conditionally_present(self):
        # x11's shape: the four are still there on a managed session.
        decl = self.classify(
            [
                "caps = {Capability.WINDOW_MAXIMIZE}",
                "if not self.has_wm:",
                "    caps -= {Capability.WINDOW_MAXIMIZE}",
                "return CapabilitySet(caps)",
            ]
        )
        self.assertIn("WINDOW_MAXIMIZE", decl.probed)


class TestTheTwoFindingsStayFixed(unittest.TestCase):
    """The 2026-11-28 audit's findings, pinned at the declaration level.

    Each also has a behavioural test of its own; these catch the narrower
    regression of the declaration drifting back while that test still passes.
    """

    def test_x11_gates_the_manager_dependent_operations(self):
        # Carried out by a window manager, via EWMH client messages to the
        # root. With no manager the message goes nowhere and nothing errors,
        # so claiming them unconditionally promised an operation whose failure
        # is indistinguishable from success.
        decl = load_audit().analyse()[("x11.py", "X11Backend")]
        for capability in (
            "WINDOW_PLACEMENT",
            "WINDOW_RESIZE",
            "WINDOW_MAXIMIZE",
            "WINDOW_CLOSE",
        ):
            with self.subTest(capability=capability):
                self.assertIn(capability, decl.probed)
                self.assertNotIn(capability, decl.unconditional)

    def test_x11_still_claims_what_needs_no_manager(self):
        # The opposite error. An X server with no manager is a working X
        # server: these go through direct X requests, and withholding them
        # would under-report every bare session.
        decl = load_audit().analyse()[("x11.py", "X11Backend")]
        for capability in (
            "WINDOW_ACTIVATE",
            "WINDOW_LOWER",
            "WINDOW_MINIMIZE",
            "WINDOW_TITLE_SET",
        ):
            with self.subTest(capability=capability):
                self.assertIn(capability, decl.unconditional)

    def test_uinput_keeps_text_entry_and_answers_the_narrower_question(self):
        # TEXT_ENTRY stays: typing genuinely works for ASCII, and withdrawing
        # it would make an ASCII-only suite skip work that runs. What must
        # also stay is the second answer, since the capability alone cannot
        # say which characters arrive.
        from pyguitest.backends.uinput import UinputBackend

        decl = load_audit().analyse()[("uinput.py", "UinputBackend")]
        self.assertIn("TEXT_ENTRY", decl.unconditional)
        self.assertFalse(UinputBackend.keymap_safe)

    def test_a_keymap_carrying_backend_is_safe_by_default(self):
        from pyguitest.backends.x11 import X11Backend

        self.assertTrue(X11Backend.keymap_safe)


if __name__ == "__main__":
    unittest.main()
