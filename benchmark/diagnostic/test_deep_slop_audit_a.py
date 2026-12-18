"""Independent counterexamples and ambiguity witnesses for original failed stages.

These isolate contract distinctions traced by static auditing. They do not execute
an archived candidate or establish that a new candidate passes official tests.
"""

import ast
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
import re
import sqlite3
from string import Template
import unittest


class DeepSlopAudit(unittest.TestCase):
    def test_group_parameter_shape(self):
        def is_parameter(value):
            return isinstance(value.get("type"), str) and not any(isinstance(v, dict) for v in value.values())

        self.assertTrue(is_parameter({"type": "integer", "default": "5"}))
        malformed = {"type": "string", "child": {"type": "string", "default": "x"}}
        self.assertTrue(isinstance(malformed.get("type"), str))
        self.assertFalse(is_parameter(malformed))

    def test_existing_asset_filename(self):
        files = [Path("prefix-record-42-copy.bin")]
        key = "record-42"
        self.assertNotIn(key, {path.stem for path in files})
        self.assertTrue(any(key in path.name for path in files))

    def test_html_structure_and_template(self):
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__()
                self.events = []

            def handle_starttag(self, tag, attrs):
                self.events.append(("start", tag))

            def handle_endtag(self, tag):
                self.events.append(("end", tag))

        markup = "<li><a>Parent</a><ul><li>Child</li></ul></li>"
        spaced = markup.replace("</a><ul>", "</a>\n<ul>")
        parsed = [Tags(), Tags()]
        parsed[0].feed(markup)
        parsed[1].feed(spaced)
        self.assertEqual(parsed[0].events, parsed[1].events)
        static_layout = "<body>fixed</body>"
        self.assertEqual(static_layout, Template(static_layout).safe_substitute(body="updated"))

    def test_optional_capture_and_literal_syntax(self):
        absent = {"match": "()"}
        empty = {"match": "()", "captures": {}}
        self.assertNotEqual(absent, empty)
        self.assertEqual(absent.get("captures", {}), empty["captures"])
        with self.assertRaises(SyntaxError):
            ast.parse("$currency = 2")
        self.assertEqual("$currency", "$$currency".replace("$$", "$"))

    def test_create_missing_transform_column(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE sample (amount INTEGER)")
            connection.execute("INSERT INTO sample VALUES (2)")
            connection.execute("ALTER TABLE sample ADD COLUMN computed")
            connection.execute("UPDATE sample SET computed = amount * 3")
            self.assertEqual((6,), connection.execute("SELECT computed FROM sample").fetchone())

    def test_diagnostic_detail(self):
        message = "steps[0].kind: must be one of read, write"
        bad_input = "merge"
        self.assertTrue(message.startswith("steps[0].kind:"))
        self.assertNotIn(bad_input, message)
        detailed = f"{message}; got {bad_input!r}"
        self.assertIn(bad_input, detailed)

    def test_module_os_boundary(self):
        module = {"os": "linux", "actions": ["package", "preferences", "dock"]}
        target = "macos"
        actions = module["actions"] if module["os"] == target else []
        self.assertEqual([], actions)
        # Per-action filtering of unannotated attachments loses the module policy.
        configs = [{"os": "linux", "actions": ["package"]}, {"actions": ["preferences"]}]
        self.assertEqual(["preferences"], [action for config in configs
                         if config.get("os", target) == target for action in config["actions"]])

    def test_diagnostic_path_depth(self):
        containing_field = "pipeline.steps[2].renames"
        precise_location = containing_field + ".source"
        self.assertTrue(precise_location.startswith(containing_field + "."))
        self.assertNotEqual(containing_field, precise_location)

    def test_branch_error_code(self):
        categories = {"schema": "SCHEMA_VALIDATION_FAILED", "step": "MALFORMED_STEP"}
        self.assertNotEqual(categories["schema"], categories["step"])
        step = {"branches": []}
        self.assertIn("branches", step)
        self.assertIsInstance(step["branches"], list)
        # Structurally well-typed step with a domain-invalid empty branch set.
        self.assertFalse(step["branches"])

    def test_sql_subset(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE sample (name TEXT)")
            connection.executemany("INSERT INTO sample VALUES (?)", [("A",), (None,), ("B",)])
            self.assertEqual([(None,), ("A",), ("B",)], connection.execute("SELECT s.name FROM sample s ORDER BY s.name").fetchall())
            self.assertEqual([("A",), ("B",)], connection.execute("SELECT name FROM sample WHERE name IN ('A','B') ORDER BY name").fetchall())
        # A restricted grammar can omit IN, shorthand aliases and NULL ordering.
        operators = {"=", "!=", "<", "<=", ">", ">=", "LIKE"}
        self.assertNotIn("IN", operators)

    def test_layout_line_boundaries(self):
        raw = "OPEN\nfirst\nCLOSE\nOPEN\nsecond\nCLOSE\n"
        token_only = raw.replace("OPEN", "").replace("CLOSE", "")
        lines_removed = "\n".join(line for line in raw.split("\n") if line not in {"OPEN", "CLOSE"})
        self.assertEqual(["first", "second"], token_only.split())
        self.assertEqual(["first", "second"], lines_removed.split())
        self.assertNotEqual(re.sub(r"\n{3,}", "\n\n", token_only), lines_removed)

    def test_title_separator(self):
        label = "Answer:"
        self.assertEqual(":::tip Answer::", f":::tip {label}:")
        self.assertEqual(":::tip Answer:", f":::tip {label.rstrip(':')}:")
        titled = "Definition: Continuity"
        self.assertNotEqual(titled, titled + ":")

    def test_keyword_token(self):
        token = "true"
        self.assertIsNotNone(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token))
        self.assertIn(token.upper(), {"TRUE", "FALSE", "NULL", "SELECT"})

    def test_outer_join_order(self):
        anchors = ["first", "unmatched", "last"]
        matched = {"first", "last"}
        expected = [name for name in anchors if name in matched] + [name for name in anchors if name not in matched]
        self.assertEqual(["first", "last", "unmatched"], expected)
        self.assertNotEqual(anchors, expected)

    def test_typed_predicate(self):
        # Host equality is not the restricted query comparison contract.
        self.assertTrue(None != False)
        self.assertTrue([1] != False)
        self.assertTrue({"a": 1} != False)
        for value in (None, [1], {"a": 1}):
            typed_not_equal = type(value) is bool and value is not False
            self.assertFalse(typed_not_equal)
        self.assertTrue(type(True) is bool and True is not False)

    def test_null_aggregate_contract(self):
        values = [None, None]
        count_non_null = sum(value is not None for value in values)
        self.assertEqual(0, count_non_null)
        self.assertIsNone(None if all(value is None for value in values) else count_non_null)
        self.assertEqual(2, len(values))


if __name__ == "__main__":
    unittest.main()
