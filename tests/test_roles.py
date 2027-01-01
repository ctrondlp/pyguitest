import ast
import unittest
from pathlib import Path

from pyguitest import roles
from pyguitest.roles import Role, canonical_role, spellings


class TestSpellings(unittest.TestCase):
    def test_a_single_role_with_no_alias_is_itself(self):
        self.assertEqual(spellings("check box"), frozenset({"check box"}))

    def test_a_single_role_with_an_alias_includes_both_spellings(self):
        every = frozenset({"push button", "button", "push button menu"})
        self.assertEqual(spellings("push button"), every)
        self.assertEqual(spellings("button"), every)
        self.assertEqual(spellings("push button menu"), every)

    def test_a_sequence_of_roles_is_the_union_of_each_ones_spellings(self):
        # role=(...) is what find_elements(role=...) passes through when a
        # caller asks for several roles in one search -- see
        # find_elements's own docstring for why that is one walk, not N.
        self.assertEqual(
            spellings((Role.CHECK_BOX, Role.PUSH_BUTTON)),
            frozenset({"check box", "push button", "button", "push button menu"}),
        )

    def test_a_sequence_with_one_role_matches_the_plain_string_form(self):
        self.assertEqual(spellings(("check box",)), spellings("check box"))

    def test_an_empty_sequence_matches_nothing(self):
        self.assertEqual(spellings(()), frozenset())


class TestCanonicalRole(unittest.TestCase):
    def test_the_newer_spelling_normalizes_to_the_role_constant(self):
        # at-spi2 2.61.1 reports a push button's roleName as "button";
        # Element.role reads that back through this so a script comparing
        # against Role.PUSH_BUTTON is not at the mercy of which at-spi2
        # version is running.
        self.assertEqual(canonical_role("button"), Role.PUSH_BUTTON)

    def test_a_button_with_a_menu_is_a_push_button(self):
        # Fedora's and FreeBSD's own Qt report it as a role of its own; PyPI's
        # Qt, Windows and macOS report the same control as a push button.
        self.assertEqual(canonical_role("push button menu"), Role.PUSH_BUTTON)

    def test_the_already_canonical_spelling_passes_through(self):
        self.assertEqual(canonical_role("push button"), "push button")

    def test_a_role_with_no_alias_passes_through_unchanged(self):
        self.assertEqual(canonical_role("check box"), "check box")

    def test_every_alias_group_reaches_the_atspi_collection_widening(self):
        # roles.py invites future alias groups ("Add a group here if that
        # ever stops being true"), and atspi's Collection fast path widens a
        # query from its own _ALSO_REPORTED_AS table. A group added in one
        # table without the other would make find_elements(role=...) miss on
        # the Collection path what the tree walk matches -- only on desktops
        # where Collection works, which is how it would stay invisible.
        from pyguitest.backends.atspi import _ALSO_REPORTED_AS
        from pyguitest.roles import _ALIASES

        for group in _ALIASES:
            canonical = canonical_role(next(iter(group)))
            members = {name.upper().replace(" ", "_") for name in group}
            with self.subTest(group=sorted(group)):
                # The widening entry is the group's second published enum
                # member. (A pure *rename* sharing the enum integer -- the
                # way "button" shares 43 with "push button" -- needs no
                # entry of its own, which is why the assertion is "in",
                # not set equality.)
                self.assertIn(_ALSO_REPORTED_AS.get(canonical), members)


class TestGtk4Roles(unittest.TestCase):
    """The three roles GTK4 publishes that no existing constant named.

    Each measured live, GTK4 4.24.1 under at-spi2 -- see roles.py's own
    comment on each for why it is not simply an alias of something that
    already existed.
    """

    def test_switch(self):
        self.assertEqual(Role.SWITCH, "switch")

    def test_tree_table(self):
        self.assertEqual(Role.TREE_TABLE, "tree table")

    def test_level_bar(self):
        self.assertEqual(Role.LEVEL_BAR, "level bar")

    def test_none_of_the_three_is_aliased_to_an_existing_role(self):
        for new_role in (Role.SWITCH, Role.TREE_TABLE, Role.LEVEL_BAR):
            with self.subTest(role=new_role):
                self.assertEqual(spellings(new_role), frozenset({new_role}))


class TestToplevelRoles(unittest.TestCase):
    """The two toplevel roles GTK and Qt publish besides frame/window/dialog.

    Measured live on seven desktops -- see roles.py's own note on each.
    Neither is an alias: a message box is not a dialog on the bus, and a
    `dialog` search must not find one.
    """

    def test_alert(self):
        self.assertEqual(Role.ALERT, "alert")

    def test_file_chooser(self):
        self.assertEqual(Role.FILE_CHOOSER, "file chooser")

    def test_both_count_as_windows(self):
        self.assertIn(Role.ALERT, Role.WINDOW_ROLES)
        self.assertIn(Role.FILE_CHOOSER, Role.WINDOW_ROLES)

    def test_a_main_window_still_outranks_them_by_position(self):
        # WINDOW_ROLES is in precedence order where one title matches
        # several toplevels; the classic three keep their places ahead of
        # the two added.
        self.assertEqual(Role.WINDOW_ROLES[:3], (Role.FRAME, Role.WINDOW, Role.DIALOG))

    def test_neither_is_aliased_to_an_existing_role(self):
        for new_role in (Role.ALERT, Role.FILE_CHOOSER):
            with self.subTest(role=new_role):
                self.assertEqual(spellings(new_role), frozenset({new_role}))


class TestPromotedAndToolkitSplitNames(unittest.TestCase):
    """Names that gained constants, and the menu split that is NOT an alias."""

    def test_the_promoted_constants_name_what_every_backend_produces(self):
        # at-spi natively, AXMenuBar/AXHelpTag on macOS, UIA ids 50010/50022
        # -- the same promotion TABLE_COLUMN_HEADER earned from a live
        # WinDirStat session, see uia.py's set of names still without one.
        self.assertEqual(Role.MENU_BAR, "menu bar")
        self.assertEqual(Role.TOOL_TIP, "tool tip")

    def test_popup_menu_is_qts_spelling_for_an_opened_menu(self):
        self.assertEqual(Role.POPUP_MENU, "popup menu")

    def test_popup_menu_is_not_an_alias_of_menu(self):
        # Both names are live roles in one at-spi2 -- GTK says `menu`, Qt
        # says `popup menu` -- unlike the renamed push button, where a given
        # at-spi2 knows only one spelling. An alias group would make a
        # search for one silently claim the other; MENU_ROLES is the
        # deliberate way to ask for both.
        self.assertEqual(spellings(Role.MENU), frozenset({"menu"}))
        self.assertEqual(spellings(Role.POPUP_MENU), frozenset({"popup menu"}))

    def test_menu_roles_covers_both_toolkit_spellings(self):
        self.assertEqual(Role.MENU_ROLES, (Role.MENU, Role.POPUP_MENU))
        self.assertEqual(spellings(Role.MENU_ROLES), frozenset({"menu", "popup menu"}))

    def test_choice_roles_carries_both_menu_spellings(self):
        self.assertIn(Role.MENU, Role.CHOICE_ROLES)
        self.assertIn(Role.POPUP_MENU, Role.CHOICE_ROLES)

    def test_menu_item_roles_is_every_role_a_menus_entry_can_carry(self):
        # What choose()/options() search on every backend: a checkable entry
        # is a `check menu item`, not a `menu item`, and a lookup keyed on
        # the plain role alone walked straight past half a real menu.
        self.assertEqual(
            Role.MENU_ITEM_ROLES,
            (Role.MENU_ITEM, Role.CHECK_MENU_ITEM, Role.RADIO_MENU_ITEM),
        )


class TestAnAsymmetricRoleExplainsItself(unittest.TestCase):
    """A role that resolves on one platform but not its peers says so.

    AGENTS.md's rule: "A forced divergence is documented where a caller
    looks: the role constant's own docstring in `roles.py`, the backend
    table's comment beside the entry". The 0.29.0 round honoured it for
    every role it touched and five older ones carried nothing -- including
    `TABLE_CELL`, whose asymmetry that round *created* by mapping `AXCell`
    and so leaving Windows the one platform it matches nothing on.

    Checked against the tables rather than a list kept here, so a mapping
    added on one platform and not the other cannot land silently.
    """

    def _documented(self):
        source = Path(roles.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        klass = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "Role"
        )
        documented = set()
        for index, node in enumerate(klass.body):
            if not isinstance(node, ast.Assign):
                continue
            target = getattr(node.targets[0], "id", None)
            following = klass.body[index + 1] if index + 1 < len(klass.body) else None
            if (
                target
                and isinstance(following, ast.Expr)
                and isinstance(following.value, ast.Constant)
            ):
                documented.add(target)
        return documented

    def test_every_role_mapped_on_one_of_ax_uia_but_not_both_is_documented(self):
        # The flat tables are not the whole of resolution: 0.29.0 added the
        # context tables for the roles a flat name cannot carry -- a dialog's
        # subrole, a password field's property, a tab's container -- so a role
        # reachable only through one of those is *not* asymmetric, and asking
        # the flat maps alone would call six well-handled roles undocumented.
        from pyguitest.backends.macos import (
            _AX_PARENT_ROLES,
            _AX_ROLES,
            _AX_SUBROLES,
        )
        from pyguitest.backends.uia import _CONTEXT_CONTROL_TYPES, _UIA_ROLES

        ax = set(_AX_ROLES.values()) | set(_AX_SUBROLES.values())
        for by_parent in _AX_PARENT_ROLES.values():
            ax |= set(by_parent.values())
        uia = set(_UIA_ROLES.values()) | set(_CONTEXT_CONTROL_TYPES)
        documented = self._documented()
        for name in dir(Role):
            if name.startswith("_") or name != name.upper():
                continue
            value = getattr(Role, name)
            if not isinstance(value, str):
                continue
            in_ax, in_uia = value in ax, value in uia
            if in_ax == in_uia:
                continue
            with self.subTest(role=name, ax=in_ax, uia=in_uia):
                self.assertIn(
                    name,
                    documented,
                    f"Role.{name} resolves on {'macOS' if in_ax else 'Windows'} "
                    f"but not {'Windows' if in_ax else 'macOS'}, and carries no "
                    "docstring saying so",
                )


if __name__ == "__main__":
    unittest.main()
