import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SOURCE = Path(__file__).parent
READ_ONLY_REFERENCE = """
import os
import runpy
import sys

def deny_write(event, args):
    if event == "open":
        path, _, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            raise PermissionError(f"attempted write: {path}")

sys.addaudithook(deny_write)
runpy.run_path("reference.py", run_name="__main__")
"""


class ConfirmationInputsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.confirmation = root / "confirmation"
        self.confirmation.mkdir()
        for name in ("build.py", "reference.py", "tasks.json"):
            shutil.copyfile(SOURCE / "confirmation" / name, self.confirmation / name)
        shutil.copyfile(SOURCE / "frozen_inputs.json", root / "frozen_inputs.json")
        self.tasks = self.confirmation / "tasks.json"

    def run_python(self, *args):
        return subprocess.run(
            [sys.executable, "-B", *args],
            cwd=self.confirmation,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_import_preserves_tampered_file(self):
        self.tasks.write_bytes(b"[]")
        result = self.run_python("-c", "import reference")
        self.assertEqual(self.tasks.read_bytes(), b"[]")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_rejects_tampered_file_without_writing(self):
        tampered = b"[]"
        self.tasks.write_bytes(tampered)
        result = self.run_python("-c", READ_ONLY_REFERENCE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256", result.stderr)
        self.assertNotIn("attempted write:", result.stderr)
        self.assertEqual(self.tasks.read_bytes(), tampered)
        self.assertEqual(result.stdout, "")

    def test_reference_rejects_unverified_checks_before_execution(self):
        tampered = (
            b'[{"id":"tampered","stages":['
            b'{"checks":["assert False, \'unverified check executed\'"]}]}]'
        )
        self.tasks.write_bytes(tampered)
        result = self.run_python("reference.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256", result.stderr)
        self.assertNotIn("unverified check executed", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.tasks.read_bytes(), tampered)

    def test_reference_does_not_restore_missing_file(self):
        self.tasks.unlink()
        result = self.run_python("reference.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tasks.json", result.stderr)
        self.assertFalse(self.tasks.exists())
        self.assertEqual(result.stdout, "")

    def test_reference_rejects_generator_change(self):
        generator = self.confirmation / "build.py"
        original = generator.read_text()
        changed = original.replace(
            "Implement solution.py with class SeatInventory",
            "Implement solution.py with an updated class SeatInventory", 1,
        )
        self.assertNotEqual(original, changed)
        generator.write_text(changed)
        expected = self.tasks.read_bytes()
        result = self.run_python("reference.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated confirmation tasks", result.stderr)
        self.assertEqual(self.tasks.read_bytes(), expected)
        self.assertEqual(result.stdout, "")

    def test_reference_rejects_matching_changes_to_generator_and_fixture(self):
        old = b"Implement solution.py with class SeatInventory"
        new = b"Implement solution.py with an updated class SeatInventory"
        generator = self.confirmation / "build.py"
        generator.write_bytes(generator.read_bytes().replace(old, new, 1))
        original = self.tasks.read_bytes()
        tampered = original.replace(old, new, 1)
        self.assertNotEqual(tampered, original)
        self.tasks.write_bytes(tampered)
        result = self.run_python("reference.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.tasks.read_bytes(), tampered)

    def test_generator_outputs_frozen_bytes_without_writing(self):
        expected = self.tasks.read_bytes()
        self.tasks.unlink()
        result = subprocess.run(
            [sys.executable, "-B", "build.py"],
            cwd=self.confirmation,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertFalse(self.tasks.exists())

    def test_reference_succeeds_without_writing(self):
        expected = self.tasks.read_bytes()
        self.tasks.chmod(0o444)
        self.addCleanup(self.tasks.chmod, 0o644)
        self.confirmation.chmod(0o555)
        self.addCleanup(self.confirmation.chmod, 0o755)
        result = self.run_python("-c", READ_ONLY_REFERENCE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("seat_inventory 1 12 passed", result.stdout)
        self.assertIn("invoice_netting 2 5 passed", result.stdout)
        self.assertEqual(len(result.stdout.splitlines()), 11)
        self.assertEqual(self.tasks.read_bytes(), expected)


if __name__ == "__main__":
    unittest.main()
