"""House style that no linter enforces.

Ruff covers PEP 8 and PEP 257, but not the two comment conventions this project
settled on. They were inconsistent until someone read the source and noticed, so
they are pinned here rather than left to memory.
"""

import pathlib
import re
import unittest

SOURCE = sorted(pathlib.Path("src/pyguitest").rglob("*.py"))
SUITE = sorted(pathlib.Path("tests").glob("test_*.py"))
DIVIDER = re.compile(r"^\s*# -- .+? -+\s*$")
DIVIDER_WIDTH = 76


class TestCommentConventions(unittest.TestCase):
    def test_source_files_were_found(self):
        # Guard against the glob silently matching nothing.
        self.assertGreater(len(SOURCE), 10)

    def test_no_sphinx_attribute_comments(self):
        """Reject the Sphinx attribute-comment form.

        `#:` means something only to Sphinx, which this project does not
        run. Attribute docstrings do the same job as real objects.
        """
        for path in SOURCE:
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                with self.subTest(file=path.name, line=number):
                    self.assertFalse(
                        line.lstrip().startswith("#:"),
                        f"{path}:{number} uses '#:'; use an attribute docstring",
                    )

    def test_section_dividers_are_one_width(self):
        """Dividers pad to a fixed column so they line up down the file."""
        for path in SOURCE:
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if DIVIDER.match(line):
                    with self.subTest(file=path.name, line=number):
                        self.assertEqual(
                            len(line),
                            DIVIDER_WIDTH,
                            f"{path}:{number} divider is {len(line)} columns, "
                            f"expected {DIVIDER_WIDTH}",
                        )

    def test_dividers_are_actually_present(self):
        found = sum(
            1
            for path in SOURCE
            for line in path.read_text(encoding="utf-8").splitlines()
            if DIVIDER.match(line)
        )
        self.assertGreater(found, 20)


class TestSuiteFileLayout(unittest.TestCase):
    """`unittest.main()` has to be the last thing in a test file.

    From PR #91 review. Python executes a module top to bottom, so a
    `main()` block in the middle runs the suite built so far and exits:
    every class defined below it is never collected. `unittest discover`
    imports the module instead of executing it and collects all of them,
    so the suite looks complete and only someone running the one file
    they are working on sees the short count -- which is exactly when
    being told "OK" matters. Nine files had drifted this way, one of them
    running six of its fifty-five tests.
    """

    def test_suite_files_were_found(self):
        # Guard against the glob silently matching nothing.
        self.assertGreater(len(SUITE), 10)

    def test_every_suite_file_can_be_run_directly(self):
        """A file with no `main()` block at all runs nothing, silently.

        `python3 tests/test_x.py` on one of those prints not a line and
        exits 0 -- indistinguishable, to a reader and to a script, from a
        suite that passed. One file was in that state.
        """
        for path in SUITE:
            self.assertIn(
                'if __name__ == "__main__":',
                path.read_text(encoding="utf-8"),
                f"{path} runs nothing at all when executed directly",
            )

    def test_nothing_is_defined_below_the_main_block(self):
        for path in SUITE:
            lines = path.read_text(encoding="utf-8").splitlines()
            guard = next(
                (
                    number
                    for number, line in enumerate(lines, 1)
                    if line.startswith('if __name__ == "__main__":')
                ),
                None,
            )
            if guard is None:
                continue
            for number, line in enumerate(lines[guard:], guard + 1):
                self.assertFalse(
                    line.startswith(("class ", "def ")),
                    f"{path}:{number} is below the `main()` block on line "
                    f"{guard}, so running this file directly skips it",
                )


if __name__ == "__main__":
    unittest.main()
