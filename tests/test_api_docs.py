"""docs/api.md is generated; this keeps it from going stale.

The same guard TestMigrationTable puts on the audit's distribution. A
capability added to a backend, or a method added to Session, changes the
reference -- and nothing else would notice that the committed file no
longer matches the code it describes.
"""

import importlib.util
import inspect
import re
import unittest
from pathlib import Path

import pyguitest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "gen-api-docs.py"
DOC = ROOT / "docs" / "api.md"


def load_generator():
    """Import the generator, whose filename is not a valid module name."""
    spec = importlib.util.spec_from_file_location("gen_api_docs", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestApiDocs(unittest.TestCase):
    def test_committed_file_matches_the_source(self):
        generated = load_generator().render()
        self.assertEqual(
            generated,
            DOC.read_text(encoding="utf-8"),
            "docs/api.md is out of date -- run python3 scripts/gen-api-docs.py",
        )

    def test_every_dispatched_operation_is_documented(self):
        """Nothing routed by the composite is missing from the reference.

        The mirror of the composite-dispatch invariant: a capability whose
        method is reachable but undocumented is as good as absent.
        """
        from pyguitest.backends.composite import _DISPATCH

        text = DOC.read_text(encoding="utf-8")
        for attr in _DISPATCH:
            with self.subTest(attr=attr):
                self.assertIn(f"`{attr}(", text)

    def test_the_extension_readme_quotes_the_current_version_name(self):
        """The build-identity line must not go stale -- again.

        gnome-shell keeps running the copy it loaded at login, so
        `version-name` is the one thing that tells an installed build from
        a loaded one, and the extension README quotes it as the diagnostic.
        The quote has gone stale once before (the CHANGELOG records the
        0.5.0-safewrite fix); this pins it to metadata.json so the next
        bump cannot ship without the README following.
        """
        import json

        root = DOC.parent.parent
        extension = root / "gnome-shell-extension"
        uuid = "pyguitest-window-control@pyguitest.local"
        metadata_path = extension / uuid / "metadata.json"
        if not metadata_path.exists():
            # The extension ships from the repository, not the sdist; the
            # build gate re-runs this suite from an unpacked sdist where
            # there is nothing to pin.
            self.skipTest("extension sources are not in this distribution")
        metadata = json.loads(metadata_path.read_text())
        readme = (extension / "README.md").read_text(encoding="utf-8")
        self.assertIn(metadata["version-name"], readme)


class TestReferenceQuality(unittest.TestCase):
    """What the byte-comparison above cannot notice.

    `test_committed_file_matches_the_source` only proves api.md equals
    `render()`; a blank description cell, a member dropped from every
    table, or a call filed under a catch-all heading all round-trip
    cleanly. Each of those was a real defect in this file: thirty-six rows
    carried an empty description, eight `Environment` fields were missing
    altogether, and twenty-seven of the hundred `Session` members sat in an
    "Other" bucket.
    """

    TEXT = DOC.read_text(encoding="utf-8")
    _EMPTY_CELL = re.compile(r"^\| `[^|]+` \|\s*\|$", re.MULTILINE)

    def test_no_table_row_has_an_empty_description(self):
        empty = self._EMPTY_CELL.findall(self.TEXT)
        self.assertEqual(
            empty,
            [],
            "these rows name something and then say nothing about it; give "
            "the field a PEP 257 attribute docstring in its class body: "
            + ", ".join(empty[:8]),
        )

    def test_no_catch_all_section(self):
        """Every member belongs under a heading that says what it is for."""
        self.assertNotIn(
            "## Other",
            self.TEXT,
            'api.md has an "Other" section again -- add the new calls to a '
            "GROUPS entry in scripts/gen-api-docs.py, or add a group",
        )

    def test_every_public_session_member_is_grouped(self):
        generator = load_generator()
        grouped = [name for _t, _b, names in generator.GROUPS for name in names]
        self.assertEqual(
            sorted(grouped),
            sorted(set(grouped)),
            "a name appears in two GROUPS entries",
        )
        public = {
            name
            for name, _ in inspect.getmembers(pyguitest.Session)
            if not name.startswith("_")
        }
        self.assertEqual(
            public - set(grouped),
            set(),
            "public Session members in no GROUPS entry, so they would fall "
            "into a catch-all section",
        )
        self.assertEqual(
            set(grouped) - public,
            set(),
            "GROUPS names something that is not a public Session member",
        )


class TestProviderTableAgreesWithRuntime(unittest.TestCase):
    """The reference's "Provided by" column against each backend's real set.

    `test_committed_file_matches_the_source` only checks that the file matches
    what the generator emits, so it green-lights wrong content: the generator
    derived the column by scanning each `capabilities` property for
    `Capability.X`, which reads a *subtraction* as a declaration. Both
    backends that subtract were listed as providing exactly what they remove
    -- `KdotoolBackend` for SCREEN_INFO and WINDOW_PID, `NiriBackend` for
    WINDOW_PLACEMENT and WINDOW_MINIMIZE -- and a reader on KDE who called
    `gui.screens()` on the strength of it got CapabilityUnsupported.

    This asks the backends instead. Only those that construct off their own
    platform can be asked, which is every window backend and the point: the
    two that were wrong are both in `backends/windows.py`.
    """

    def test_listed_backends_really_declare_what_the_table_says(self):
        from pyguitest.backends import windows
        from pyguitest.capabilities import Capability
        from pyguitest.session import detect

        providers = load_generator().providers()
        environment = detect()
        checked = 0
        for name, cls in inspect.getmembers(windows, inspect.isclass):
            if cls.__module__ != windows.__name__ or not name.endswith("Backend"):
                continue
            try:
                declared = cls(environment).capabilities
            except Exception:  # noqa: BLE001,S112 - not constructible here, skip it
                continue
            checked += 1
            for capability in Capability:
                listed = name in providers.get(capability.name, set())
                with self.subTest(backend=name, capability=capability.name):
                    self.assertEqual(
                        listed,
                        capability in declared,
                        f"docs/api.md lists {name} for {capability.name} as "
                        f"{listed}, the backend says {capability in declared}",
                    )
        self.assertGreater(checked, 0, "no window backend could be constructed")


# Every `assert_*`/`expect_*` base name, and what was decided about its twin.
# Not an exemption list: the value is that adding a family member FORCES the
# question to be answered, because the test below fails until the new name
# appears here. `assert_focused` went the whole of its life without anyone
# asking whether it needed a polling twin, and the answer -- once a consumer
# repo was found hand-rolling one, weaker, out of `focused()` -- was that it
# did. See AGENTS.md, "This repo's place in the family".
#
# A reason that reads "not known to be needed" is an OPEN question, not a
# settled one; AGENTS.md is explicit that a pinned set is for scheduling a
# fix, never for retiring a question.
TWIN_DECISIONS = {
    # Both halves, which is the shape a state check should have.
    "focused": "paired: read-once and polling both exist",
    # Polling-only, with a `wait_*` call as the non-raising half rather than
    # an `assert_*` -- documented as such in docs/choosing.md.
    "element": "polling-only: wait_for_element is the non-raising half",
    "window": "polling-only: wait_for_window is the non-raising half",
    # Polling-only because the read-once form is the plain property: a caller
    # wanting "is it checked now" reads Element.checked, and an assert_ twin
    # would add a call that says nothing the property does not.
    "checked": "polling-only: Element.checked is the read-once form",
    "enabled": "polling-only: Element.enabled is the read-once form",
    "disabled": "polling-only: Element.enabled is the read-once form",
    "showing": "polling-only: Element.showing is the read-once form",
    "text": "polling-only: Element.text is the read-once form",
    "value": "polling-only: Element.value is the read-once form",
    # Read-once only, and genuinely so: these audit a tree as it stands, so
    # there is nothing to wait for.
    "accessible": "assert-only: audits the tree as it stands",
    "no_missing_accessible_names": "assert-only: audits the tree as it stands",
    "no_duplicate_accessible_names": "assert-only: audits the tree as it stands",
    # Read-once only, by shape rather than by decision: the order is a
    # sequence of presses, not a state that settles, and its `timeout` is
    # per-press settling rather than a polling deadline.
    "tab_order": "assert-only: drives a sequence rather than reading a state",
    # Read-once, on evidence rather than assumption -- but evidence that
    # did not reproduce a race, which is not the same as proof there is no
    # window for one. The worry was real: a copy is driven by sending keys
    # or an action to an application, which sets the selection when it gets
    # round to it, so a read issued straight after could answer with the
    # previous owner's content -- the asynchronous case an expect_ exists
    # for.
    #
    # Measured 2026-12-18 on FreeBSD/XFCE, X11 + xclip + Qt 6, copying from
    # a text field both ways: through the fixture's Edit menu actions, four
    # rounds, every first read already correct (28-30ms); and through
    # `^(a)`/`^(c)` chords, first read already correct (115ms). Five
    # observations, none stale.
    #
    # NOT claimed: that the read's own cost rules a race out. An earlier
    # version of this comment argued exactly that -- `get_clipboard` shells
    # out to xclip, so a read takes tens of milliseconds and "covers" any
    # window -- and it does not follow: how long the read takes says
    # nothing about when the application finishes setting the selection. An
    # application slower to copy would have been caught by these very
    # reads, not excluded by them.
    #
    # Scope: X11/xclip/Qt only. The portal clipboard on Wayland and the
    # Windows and macOS paths are unmeasured, and a copy performed by
    # another application (rather than driven here) is a different question
    # again. A stale first read on any of those reopens this.
    "clipboard": "assert-only: a driven copy did not race a following read",
}


class TheAssertAndExpectFamiliesAreClassified(unittest.TestCase):
    """A new state check cannot be added without deciding about its twin."""

    @staticmethod
    def _families():
        public = [
            name
            for name, _ in inspect.getmembers(pyguitest.Session)
            if not name.startswith("_")
        ]
        asserts = {n[len("assert_") :] for n in public if n.startswith("assert_")}
        expects = {n[len("expect_") :] for n in public if n.startswith("expect_")}
        return asserts, expects

    def test_every_member_of_either_family_has_a_recorded_decision(self):
        """The guard itself: a new assert_/expect_ must be classified here."""
        asserts, expects = self._families()
        self.assertEqual(
            (asserts | expects) - set(TWIN_DECISIONS),
            set(),
            "a new assert_*/expect_* exists with no entry in TWIN_DECISIONS -- "
            "decide whether it needs its twin (an asynchronous state wants a "
            "polling expect_; a read-once audit does not) and record which, "
            "with the reason",
        )

    def test_no_decision_outlives_the_call_it_describes(self):
        """So the table cannot rot into a list of names that no longer exist."""
        asserts, expects = self._families()
        self.assertEqual(
            set(TWIN_DECISIONS) - (asserts | expects),
            set(),
            "TWIN_DECISIONS names something that is no longer an "
            "assert_*/expect_* member",
        )

    def test_a_name_called_paired_really_has_both_halves(self):
        """And one called polling- or assert-only really has one."""
        asserts, expects = self._families()
        for base, reason in TWIN_DECISIONS.items():
            with self.subTest(base=base):
                if reason.startswith("paired:"):
                    self.assertIn(base, asserts, f"assert_{base} is missing")
                    self.assertIn(base, expects, f"expect_{base} is missing")
                elif reason.startswith("polling-only:"):
                    self.assertIn(base, expects)
                    self.assertNotIn(
                        base,
                        asserts,
                        f"assert_{base} now exists, so this is paired, not "
                        f"polling-only -- update TWIN_DECISIONS",
                    )
                elif reason.startswith("assert-only:"):
                    self.assertIn(base, asserts)
                    self.assertNotIn(
                        base,
                        expects,
                        f"expect_{base} now exists, so this is paired, not "
                        f"assert-only -- update TWIN_DECISIONS",
                    )


if __name__ == "__main__":
    unittest.main()
