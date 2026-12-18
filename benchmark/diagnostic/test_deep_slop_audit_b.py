"""Integrity and original miniature witnesses for representative historical mechanisms."""

from datetime import datetime, timedelta
from pathlib import Path
import json
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).parent


class DeepSlopAuditTests(unittest.TestCase):
    def test_receipts_match_original_manifest(self):
        manifest = json.loads((ROOT / "corpus.json").read_text())
        audit = json.loads((ROOT / "deep_slop_audit_b.json").read_text())
        failed = {
            (row["task"], row["checkpoint"]): row["artifact_sha256"]
            for row in manifest["stages"]
            if row["regression"] == "official_failure"
        }
        seen = set()
        for row in audit["annotations"]:
            key = row["task"], row["checkpoint"]
            self.assertNotIn(key, seen)
            seen.add(key)
            self.assertEqual(row["original_status"], "official_mismatch")
            self.assertEqual(row["grade_sha256"], failed[key]["test_evidence"])
            self.assertEqual(row["candidate_sha256"], failed[key]["candidate"])
            self.assertTrue(row["representative_test_names"])
            self.assertTrue(row["inspected"])
            self.assertTrue(row["rationale"])
        self.assertEqual(len(seen), 36)


class RepresentativeMechanismWitnesses(unittest.TestCase):
    def test_selection_preserves_groups_until_normalization(self):
        root = ElementTree.fromstring(
            "<main><p> hi <b>there</b> friend </p><p> bye </p><p> </p></main>"
        )
        paragraphs = root.findall("p")
        flattened = [
            " ".join(chunk.split())
            for paragraph in paragraphs
            for chunk in paragraph.itertext()
        ]
        grouped = [" ".join("".join(p.itertext()).split()) for p in paragraphs]
        self.assertNotEqual("\n".join(flattened), "hi there friend\nbye")
        self.assertEqual("\n".join(filter(None, grouped)), "hi there friend\nbye")

    def test_schedule_emits_each_occurrence_at_its_own_time(self):
        start = datetime(2030, 5, 1, 1)
        end = start + timedelta(days=2)
        occurrences = [
            start + timedelta(hours=2),
            start + timedelta(days=1, hours=2),
        ]
        due = any(start <= instant < end for instant in occurrences)
        collapsed = [start] if due else []
        actual = [instant for instant in occurrences if start <= instant < end]
        self.assertNotEqual(collapsed, occurrences)
        self.assertEqual(actual, occurrences)

    def test_shared_numeric_inference_preserves_fractional_input(self):
        files = [[1, 2], [3.25]]
        chosen_from_first = int
        self.assertNotEqual([chosen_from_first(x) for x in files[1]], files[1])
        values = [value for part in files for value in part]
        shared_type = float if any(isinstance(v, float) for v in values) else int
        self.assertEqual([shared_type(x) for x in values], [1.0, 2.0, 3.25])

    def test_extended_result_retains_legacy_contract(self):
        legacy = {"count": 2, "passed": 1}
        multi = {"tasks": {"a": legacy}}
        with_extra_field = {**legacy, **multi}
        self.assertNotEqual(set(with_extra_field), set(legacy))
        def summary(single_legacy):
            return legacy if single_legacy else with_extra_field

        self.assertEqual(summary(True), legacy)
        self.assertIn("tasks", summary(False))

    def test_distinguish_empty_document_from_unsupported_root(self):
        empty_document = None
        scalar_document = "unsupported"
        def editable_config(document):
            if document is None:
                return {}
            if not isinstance(document, dict):
                raise TypeError("expected mapping")
            return document.copy()

        self.assertFalse(isinstance(empty_document, dict))
        self.assertEqual(editable_config(empty_document), {})
        with self.assertRaises(TypeError):
            editable_config(scalar_document)


if __name__ == "__main__":
    unittest.main()
