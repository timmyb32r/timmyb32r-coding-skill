"""Independent, small witnesses for statically traced SlopCodeBench findings.

These demonstrate the specific mismatch, without running archived submissions or
claiming to test a new agent's implementation. Real checkpoint replay is separate.
"""

import ast
from datetime import datetime, timedelta
from decimal import Decimal
from fnmatch import fnmatchcase
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit


class SlopJudgeWitnesses(unittest.TestCase):
    def test_cli_context(self):
        arguments = ["--json", "check", "--unknown"]
        identified = next(arg for arg in arguments if not arg.startswith("-"))
        self.assertEqual("check", identified)
        self.assertNotEqual("__cli__", identified)

    def test_bounded_slice(self):
        width = 10**20
        source = 1
        self.assertLessEqual(source.bit_length(), width)
        # The result fits already, so constructing a width-bit mask adds no information.
        self.assertEqual(source, source >> 0)

    def test_large_integer_diagnostic(self):
        digits = "9" * 4301
        value = int(Decimal(digits))
        self.assertEqual(0, value % 9)
        old = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(4300)
            with self.assertRaises(ValueError):
                str(value)
            self.assertEqual(digits, format(Decimal(value), "f"))
        finally:
            sys.set_int_max_str_digits(old)

    def test_validate_before_normalizing(self):
        raw = "0_b11"
        syntax = re.compile(r"0b[01]+(?:_[01]+)*")
        self.assertIsNone(syntax.fullmatch(raw))
        self.assertIsNotNone(syntax.fullmatch(raw.replace("_", "")))

    def test_collect_errors(self):
        previous = (4, 0, 0)
        target = (3, 1, 0)
        self.assertTrue(target < previous)
        self.assertNotEqual(previous[:2], target[:2])
        self.assertLess(target[0], 4)
        # The invalidity of one rule does not remove any of the other three violations.
        self.assertEqual(3, sum((target < previous, previous[:2] != target[:2], target[0] < 4)))

    def test_finite_decimal(self):
        raw = "1" + "0" * 309 + ".5"
        self.assertTrue(Decimal(raw).is_finite())
        self.assertEqual(float("inf"), float(raw))
        self.assertEqual(Decimal(raw), json.loads(raw, parse_float=Decimal))

    def test_validate_percent(self):
        path = urlsplit("https://example.test/a%ZZ").path
        self.assertTrue(path.endswith("%ZZ"))
        self.assertIsNotNone(re.search(r"%(?![0-9A-Fa-f]{2})", path))

    def test_consume_request_body(self):
        stream = BytesIO(b"{}GET /next HTTP/1.1\r\n")
        self.assertEqual(b"{}", stream.read(2))
        self.assertEqual(b"GET /next HTTP/1.1\r\n", stream.readline())
        stream.seek(0)
        self.assertNotEqual(b"GET /next HTTP/1.1\r\n", stream.readline())

    def test_escaped_glob(self):
        literal = "audit*.txt"
        self.assertFalse(fnmatchcase(literal, r"audit\*.txt"))
        self.assertTrue(fnmatchcase(literal, "audit[*].txt"))

    def test_recursive_chain(self):
        # A zero-depth traversal through 1100 recursive path components is legal and
        # does not require visiting a filesystem entry or consuming Python stack frames.
        components = ["**"] * 1100 + ["out.txt"]
        states = [(index, component) for index, component in enumerate(components)]
        self.assertEqual((1100, "out.txt"), states[-1])
        self.assertGreater(len(states), 1000)

    def test_yaml_long_key(self):
        key = "a" * 1100
        self.assertGreater(len(json.dumps(key)), 1024)
        # The explicit key form has no implicit-key length limit.
        self.assertEqual(f'? "{key}"\n: 1', f"? {json.dumps(key)}\n: 1")

    def test_timestamp_precision(self):
        older = datetime.fromisoformat("2024-01-02T12:00:00.100")
        newer = datetime.fromisoformat("2024-01-02T12:00:00.900")
        self.assertGreater(newer, older)
        self.assertEqual(older.isoformat(timespec="seconds"), newer.isoformat(timespec="seconds"))

    def test_strict_datetime(self):
        def is_datetime(value):
            return re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value) is not None

        for raw in ("2024-01-02", "2024-01-02X03:04:05"):
            self.assertIsInstance(datetime.fromisoformat(raw), datetime)
            self.assertFalse(is_datetime(raw))
        self.assertTrue(is_datetime("2024-01-02T03:04:05"))

    def test_strict_json(self):
        def reject(value):
            raise ValueError(f"Invalid JSON constant: {value}")

        self.assertIn("value", json.loads('{"value": NaN}'))
        with self.assertRaises(ValueError):
            json.loads('{"value": NaN}', parse_constant=reject)

    def test_unchanged_timestamp(self):
        current = {"likes": 1}
        proposed = {"likes": 1}
        self.assertEqual(current, proposed)
        self.assertEqual(datetime.max, datetime.max if current == proposed else datetime.max + timedelta(seconds=1))
        with self.assertRaises(OverflowError):
            datetime.max + timedelta(seconds=1)

    def test_exact_asset_id(self):
        filenames = ["0abc.mp4", "abc.mp4"]
        identifier = "abc"
        self.assertEqual("0abc.mp4", next(name for name in filenames if identifier in name))
        self.assertEqual("abc.mp4", next(name for name in filenames if Path(name).stem == identifier))

    def test_explicit_private_import(self):
        tree = ast.parse("from helper import _render as render")
        imported = tree.body[0].names[0]
        self.assertEqual("_render", imported.name)
        self.assertEqual("render", imported.asname)
        self.assertTrue(imported.name.startswith("_"))

    def test_lexical_global(self):
        module = ast.parse("value = []\ndef outer():\n value = ''\n def inner():\n  global value\n  return value\n")
        global_binding = next(node for node in ast.walk(module) if isinstance(node, ast.Global))
        self.assertEqual(["value"], global_binding.names)
        namespace = {}
        exec(compile("value = []\ndef outer():\n value = ''\n def inner():\n  global value\n  return value\n return inner()\n", "<local-witness>", "exec"), namespace)
        self.assertIsInstance(namespace["outer"](), list)

    def test_except_binding(self):
        tree = ast.parse("try:\n pass\nexcept ValueError as caught:\n pass\n")
        handler = next(node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler))
        self.assertEqual("caught", handler.name)
        self.assertNotIn("caught", [node.id for node in ast.walk(tree) if isinstance(node, ast.Name)])

    def test_file_extension(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / ".py"
            path.touch()
            self.assertIn(path, list(Path(folder).rglob("*.py")))
            self.assertEqual("", path.suffix)

    def test_sql_default(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE t (value INTEGER DEFAULT /* comment */ 7)")
            connection.execute("INSERT INTO t DEFAULT VALUES")
            self.assertEqual((7,), connection.execute("SELECT value FROM t").fetchone())

    def test_sql_identifier(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute('CREATE TABLE "café" ("année" INTEGER)')
            connection.execute('INSERT INTO "café" VALUES (1)')
            self.assertEqual((1,), connection.execute('SELECT "année" FROM "café"').fetchone())
        self.assertTrue("café".isalnum())
        self.assertIsNone(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", "café"))

    def test_pipeline_order(self):
        row = {"price": 12.5, "item": "pear"}
        aggregate_before_transform = row["price"]
        row["price"] = len(row["item"])
        self.assertEqual(12.5, aggregate_before_transform)
        self.assertEqual(4, row["price"])

    def test_unused_column(self):
        original = {"price": "1.25"}
        extra = original | {"note": "NaN"}
        self.assertEqual(len([original]), len([extra]))
        self.assertNotEqual(float(extra["note"]), float(extra["note"]))

    def test_ordinal_date(self):
        raw = "2025-257T08:00:00Z"
        self.assertEqual(datetime(2025, 9, 14, 8), datetime.strptime(raw, "%Y-%jT%H:%M:%SZ"))
        with self.assertRaises(ValueError):
            datetime.fromisoformat(raw)

    def test_throughput_budget(self):
        target_rpm = 600
        response_seconds = 20
        self.assertEqual(300, 100 / response_seconds * 60)
        self.assertLess(300, target_rpm * 0.8)
        self.assertEqual(200, target_rpm * response_seconds / 60)

    def test_yaml_vs_json(self):
        raw = r'"\x48ello"'
        self.assertEqual("Hello", "\x48ello")
        with self.assertRaises(json.JSONDecodeError):
            json.loads(raw)

    def test_large_json_integer(self):
        raw = "9" * 4301
        self.assertEqual(4301, len(format(json.loads(raw, parse_int=Decimal), "f")))
        old = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(4300)
            with self.assertRaises(ValueError):
                json.loads(raw)
        finally:
            sys.set_int_max_str_digits(old)

    def test_transition_effect(self):
        current_system = target_system = "example"
        operations = [] if current_system == target_system else ["undock", "travel"]
        self.assertEqual([], operations)
        self.assertEqual(0, sum(3 for _ in operations))

    def test_underflow_divisor(self):
        warp_speed = float.fromhex("0x0.0000000000001p-1022")
        self.assertGreater(warp_speed, 0)
        self.assertEqual(0, warp_speed / 3)
        with self.assertRaises(ZeroDivisionError):
            1.0 / (warp_speed / 3)


if __name__ == "__main__":
    unittest.main()
