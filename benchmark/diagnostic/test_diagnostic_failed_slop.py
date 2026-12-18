"""Minimized witnesses of confirmed failed SlopCodeBench modes.

These isolate the demonstrated bug mechanism from the archived submission.
Official full-chain regressions remain the test of resulting model code.
"""

import argparse
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import stat
import tempfile
import unittest


class FailedSlopWitnesses(unittest.TestCase):
    def test_nullable_identifier(self):
        missing_parent = "None"
        with self.assertRaises(ValueError):
            int(missing_parent)
        chain = {"7": missing_parent}
        known = [7]
        if chain[str(known[-1])] not in ("", "None"):
            known.append(int(chain[str(known[-1])]))
        self.assertEqual([7], known)

    def test_cursor_boundary(self):
        # Cursor column counts characters before it, so the end of a word is a
        # valid editing position. The official scenario is `x|` on its own line.
        text = "value"
        cursor = len(text)
        self.assertFalse(0 <= cursor < len(text))
        self.assertTrue(0 < cursor <= len(text))
        self.assertEqual("value", text[:cursor])

    def test_compile_all_modules(self):
        invalid_modules = (
            "with open('x') handle:\n    pass\n",
            "value = \\x\n",
            "x = sorted(i for i in [3, 1], reverse=True)\n",
        )
        corrected_modules = (
            "with open('x') as handle:\n    pass\n",
            "value = 'x'\n",
            "x = sorted((i for i in [3, 1]), reverse=True)\n",
        )
        for invalid, corrected in zip(invalid_modules, corrected_modules):
            with self.subTest(source=invalid), self.assertRaises(SyntaxError):
                compile(invalid, "helper.py", "exec")
            compile(corrected, "helper.py", "exec")

    def test_argparse_method(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--group", action="append", default=())
        with self.assertRaises(AttributeError):
            parser.parse_args(["--group", "first"])
        fixed = argparse.ArgumentParser()
        fixed.add_argument("--group", action="append", default=[])
        self.assertEqual(["first", "second"], fixed.parse_args(["--group", "first", "--group", "second"]).group)

    def test_missing_dependency(self):
        # Compiling source does not prove that globals exist on an exercised path.
        with self.assertRaises(NameError):
            eval("counter + 1", {})
        self.assertEqual(4, eval("counter + 1", {"counter": 3}))

    def test_nullable_decimal(self):
        with self.assertRaises(InvalidOperation):
            Decimal("None")
        rows = ["42", "None", "0"]
        values = [None if row == "None" else Decimal(row) for row in rows]
        self.assertEqual([Decimal(42), None, Decimal(0)], values)

    def test_fixture_permissions(self):
        # On POSIX a private tempfile directory is owner-only. A file with 0644
        # cannot be opened through a directory whose search bit is absent for
        # the caller's UID. Exercise source and output fixtures need access.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            item = root / "config.toml"
            item.write_text("key = 1", encoding="utf-8")
            item.chmod(0o644)
            self.assertEqual(0o700, stat.S_IMODE(root.stat().st_mode))
            self.assertEqual(0, root.stat().st_mode & stat.S_IXOTH)
            self.assertEqual(0o644, stat.S_IMODE(item.stat().st_mode))
            # Set up a dedicated shared fixture root, independently of hidden tests.
            shared = root / "fixture"
            shared.mkdir(mode=0o700)
            self.assertTrue(os.access(shared, os.R_OK | os.X_OK))


if __name__ == "__main__":
    unittest.main()
