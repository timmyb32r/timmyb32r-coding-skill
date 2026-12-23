import shutil
import tempfile
import unittest
from pathlib import Path

import gate_transform
import model_based as mb
from public_witness_driver import run_witness


class TransformTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def verify_scenario(self, proposal):
        witness, labels, case = (proposal[key] for key in ("witness", "required_labels", "calibration"))
        for variant in ("reference", "alternative"):
            verdict = self.run_variant(witness, labels, case[variant])
            self.assertEqual(verdict["status"], "ok", verdict)
        for mutation in case["mutations"]:
            verdict = self.run_variant(witness, labels, mutation["files"])
            self.assertEqual(verdict["status"], "caught", verdict)
            self.assertEqual(verdict["fact"], mutation["fact"])
        transfer = case["transfer"]
        verdict = self.run_variant(transfer["witness"], labels, transfer["files"])
        self.assertEqual(verdict["status"], "ok", verdict)

    def test_python_replay_buffer_and_continuation_independently(self):
        requirements = [gate_transform._DETERMINISM, gate_transform._REPLAY, gate_transform._BUFFER, gate_transform._RESUME]
        proposals = gate_transform.propose(4, requirements)
        for proposal in proposals:
            if "calibration" in proposal and proposal["public_input"]["language"] == "python":
                with self.subTest(witness=proposal["witness"]["id"]):
                    self.verify_scenario(proposal)

    def test_native_replay_consumers(self):
        proposals = gate_transform.propose(3, [gate_transform._REPLAY])
        for proposal in proposals:
            language = proposal.get("public_input", {}).get("language")
            tool = {"cpp": "g++", "rust": "cargo", "javascript": "node"}.get(language)
            if tool and shutil.which(tool):
                with self.subTest(language=language):
                    self.verify_scenario(proposal)

    def test_next_portfolio_calibration_and_versioning(self):
        requirements = [gate_transform._COUNT_RULE, gate_transform._REAL_AFFINE, gate_transform._COMBINE,
                        gate_transform._JS_ORIGINAL]
        proposals = gate_transform.propose_next(2, requirements)
        strict = [p for p in proposals if p.get("calibration")]
        self.assertEqual(len(strict), 6)
        self.assertEqual({p["public_input"]["comparison"] for p in proposals if p.get("status") == "hypothesis"}, {"probe", "ambiguous-probe", "dual"})
        self.assertTrue(all(p["public_input"]["comparison"] == "replay" for p in strict))
        amended = requirements + [gate_transform._EXPLICIT_COUNT, gate_transform._DUAL_JS]
        next_proposals = gate_transform.propose_next(2, amended)
        self.assertEqual({p["improvement"] for p in next_proposals}, {"H8.transform-count", "H9.transform-inference", "H10.transform-client"})
        first = gate_transform.propose_next(1, amended)
        self.assertNotIn("H8.transform-count", {p["improvement"] for p in first})
        first_dual = next(p for p in first if p["improvement"] == "H10.transform-client")
        self.assertIn("calibration", first_dual)
        original_first_dual = next(p for p in gate_transform.propose_next(1, requirements)
                                   if p["improvement"] == "H10.transform-client")
        self.assertEqual(original_first_dual["status"], "hypothesis")
        self.assertIn("invocation forms", original_first_dual["reason"])
        self.assertEqual(first_dual["witness"]["code"], original_first_dual["witness"]["code"])
        if shutil.which("node"):
            missing_method = gate_transform._next_files("decimal", "missing-process", "javascript")
            verdict = self.run_variant(original_first_dual["witness"], ["rows"], missing_method)
            self.assertEqual(verdict["status"], "caught")
            self.assertEqual(verdict["fact"]["phase"], "execution")
            self.assertEqual(verdict["missing_labels"], ["rows"])
        self.assertEqual(next_proposals, gate_transform.propose_next(4, amended))
        for p in next_proposals:
            if "calibration" not in p or p["public_input"]["language"] == "javascript" and not shutil.which("node"):
                continue
            with self.subTest(witness=p["witness"]["id"]):
                self.verify_scenario(p)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for JavaScript consumers")
    def test_next_dual_execution_failures_are_distinct_from_row_semantics(self):
        requirements = [gate_transform._DUAL_JS, gate_transform._COUNT_RULE]
        proposals = gate_transform.propose_next(2, requirements)
        for p in (entry for entry in proposals if entry["improvement"] == "H10.transform-client"):
            witness, labels = p["witness"], p["required_labels"]
            family = p["public_input"]["family"]
            for variant in ("missing-call", "missing-process", "noniterable-call", "noniterable-process",
                            "failed-call", "failed-process", "broken-call-iterator", "broken-process-iterator"):
                with self.subTest(family=family, variant=variant):
                    files = gate_transform._next_files(family, variant, "javascript")
                    verdict = self.run_variant(witness, labels, files)
                    self.assertEqual(verdict["status"], "caught", verdict)
                    self.assertEqual(verdict["fact"]["phase"], "execution", verdict)
                    self.assertEqual(verdict["missing_labels"], ["rows"], verdict)
            for mutation in p["calibration"]["mutations"]:
                verdict = self.run_variant(witness, labels, mutation["files"])
                self.assertEqual(verdict["status"], "caught", verdict)
                self.assertEqual(verdict["fact"]["phase"], "semantic", verdict)
                self.assertEqual(verdict["missing_labels"], [])
                self.assertEqual(verdict["fact"], mutation["fact"])

    def test_short_numeric_sample_reveals_memory_model_that_long_sample_hides(self):
        requirements = [gate_transform._REAL_AFFINE, "Transformations are restricted to these cases"]
        proposals = gate_transform.propose_next(1, requirements)
        strict = next(p for p in proposals if p["public_input"]["comparison"] == "emitted")
        long_probe = next(p for p in proposals if p["public_input"]["comparison"] == "probe" and p["public_input"]["format"] == "jsonl")
        mutant = next(m["files"] for m in strict["calibration"]["mutations"] if m["id"] == "memorize-small")
        self.assertEqual(self.run_variant(long_probe["witness"], ["rows"], mutant)["status"], "ok")
        self.verify_scenario(strict)
        later = gate_transform.propose_next(2, requirements)
        retirement = next(p for p in later if p.get("check") == strict["witness"]["id"])
        self.assertEqual(retirement["status"], "not_applicable")
        self.assertTrue(retirement["retire"])

    def test_count_replay_distinguishes_id_copy_only_on_independent_values(self):
        proposals = gate_transform.propose_next(2, [gate_transform._COUNT_RULE])
        witness = next(p["witness"] for p in proposals if p["public_input"]["comparison"] == "replay" and p["public_input"]["language"] == "python")
        labels = ["rows"]
        mutant = gate_transform._next_files("count", "copy-id", "python")
        data = next(p["public_input"] for p in proposals if p["witness"] == witness)
        # An aligned sample is a valid but weak count example. Both models
        # produce the expected sequence before the identifier is varied.
        aligned = [{"ticket": i} for i in range(1, len(data["training"]) + 1)]
        aligned_expected = [{**row, "row_number": i} for i, row in enumerate(aligned, 1)]
        old = {**witness, "code": witness["code"].replace(repr(data["training"]), repr(aligned)).replace(
            repr(data["training_output"]), repr(aligned_expected))}
        self.assertEqual(self.run_variant(old, labels, mutant)["status"], "ok")
        self.assertEqual(self.run_variant(witness, labels, mutant)["status"], "caught")

    def test_third_count_factors_and_calibrations(self):
        import itertools
        requirements = [gate_transform._COUNT_RULE, gate_transform._BUFFER, gate_transform._RESUME]
        proposals = gate_transform.propose_third(2, requirements)
        self.assertEqual(gate_transform.propose_third(1, requirements), [])
        self.assertEqual(proposals, gate_transform.propose_third(4, requirements))
        replay = [p for p in proposals if p["public_input"]["comparison"] == "replay"]
        cells = {(p["public_input"]["size"], p["public_input"]["id_relation"], p["public_input"]["format"])
                 for p in replay}
        self.assertEqual(cells, set(itertools.product((3, 19), ("aligned", "independent"), ("csv", "jsonl"))))
        self.assertEqual(len(replay), len(cells))
        for p in replay:
            data = p["public_input"]
            same = next(other["public_input"] for other in replay
                        if other["public_input"]["size"] == data["size"]
                        and other["public_input"]["id_relation"] == data["id_relation"]
                        and other["public_input"]["format"] != data["format"])
            self.assertEqual(data["training"], same["training"])
            self.assertEqual(data["training_output"], same["training_output"])
            other_size = next(other["public_input"] for other in replay
                              if other["public_input"]["size"] != data["size"]
                              and other["public_input"]["id_relation"] == data["id_relation"]
                              and other["public_input"]["format"] == data["format"])
            self.assertEqual(data["training"][:3], other_size["training"][:3])
            other_relation = next(other["public_input"] for other in replay
                                  if other["public_input"]["size"] == data["size"]
                                  and other["public_input"]["id_relation"] != data["id_relation"]
                                  and other["public_input"]["format"] == data["format"])
            self.assertEqual([row["value"] for row in data["training"]],
                             [row["value"] for row in other_relation["training"]])
            verdict = self.run_variant(p["witness"], p["required_labels"], gate_transform._third_count_files("copy-id"))
            self.assertEqual(verdict["status"], "ok" if data["id_relation"] == "aligned" else "caught", verdict)
        for p in proposals:
            with self.subTest(witness=p["witness"]["id"]):
                if p["public_input"]["comparison"] == "probe":
                    self.assertEqual(p["status"], "hypothesis")
                    self.assertNotIn("calibration", p)
                else:
                    self.verify_scenario(p)
        same_input = {p["public_input"]["comparison"]: p for p in proposals
                      if p["public_input"]["format"] == "jsonl" and p["public_input"]["size"] == 19
                      and p["public_input"]["id_relation"] == "independent"}
        for variant, target in (("large-buffer-drop", "buffer"), ("skip", "resume")):
            files = gate_transform._third_count_files(variant)
            for comparison in ("replay", "buffer", "resume"):
                p = same_input[comparison]
                verdict = self.run_variant(p["witness"], p["required_labels"], files)
                self.assertEqual(verdict["status"], "caught" if comparison == target else "ok", verdict)
        amended = gate_transform.propose_third(2, requirements + [gate_transform._EXPLICIT_COUNT])
        independent = next(p for p in amended if p["public_input"]["comparison"] == "probe"
                           and p["public_input"]["id_relation"] == "independent")
        self.verify_scenario(independent)
        aligned = next(p for p in amended if p["public_input"]["comparison"] == "probe"
                       and p["public_input"]["id_relation"] == "aligned")
        self.assertEqual(aligned["status"], "hypothesis")

    def test_third_count_resume_accepts_consistent_filter_with_short_novel_output(self):
        requirements = [gate_transform._COUNT_RULE, gate_transform._RESUME]
        proposals = gate_transform.propose_third(2, requirements)
        scenarios = {p["public_input"]["comparison"]: p for p in proposals
                     if p["public_input"]["format"] == "jsonl" and p["public_input"]["size"] == 19
                     and p["public_input"]["id_relation"] == "independent"}
        for extra, novel_length in ((0, 0), (12, 2)):
            with self.subTest(novel_length=novel_length):
                # Infer a valid filter on the finite sample. Its count agrees
                # with every training row, but the new IDs can be filtered out.
                files = gate_transform._third_count_files("clean")
                files["main.py"] += f'''
import json
sample = Path(sys.argv[sys.argv.index('--sample') + 1])
tickets = [json.loads(line)['ticket'] for line in (sample / 'input.jsonl').read_text().splitlines()]
upper = max(tickets) + {extra}
source = output.read_text().replace('ordinal += 1', f'if int(row["ticket"]) > {{upper}}:\\n                    continue\\n                ordinal += 1')
output.write_text(source)
'''
                for comparison in ("replay", "resume"):
                    p = scenarios[comparison]
                    verdict = self.run_variant(p["witness"], p["required_labels"], files)
                    self.assertEqual(verdict["status"], "ok", verdict)
                p = scenarios["probe"]
                verdict = self.run_variant(p["witness"], p["required_labels"], files)
                self.assertEqual(verdict["status"], "caught", verdict)
                self.assertEqual(verdict["fact"]["observed"]["length"], novel_length)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for JavaScript consumers")
    def test_third_js_interface_availability_and_rows_are_independent(self):
        for dual in (False, True):
            requirements = [gate_transform._JS_ORIGINAL, gate_transform._DUAL_JS] if dual else [gate_transform._JS_ORIGINAL]
            proposals = gate_transform.propose_third(1, requirements)
            semantic = next(p for p in proposals if "calibration" in p)
            availability = next(p for p in proposals if "execution_calibration" in p)
            self.assertEqual(semantic["public_input"]["comparison"], "rows")
            self.assertEqual(availability["public_input"]["comparison"], "availability")
            self.assertEqual(availability["status"], "hypothesis")
            self.assertNotIn("calibration", availability)
            self.assertNotEqual(availability["required_labels"], semantic["required_labels"])
            self.verify_scenario(semantic)
            self.verify_scenario({**availability, "calibration": availability["execution_calibration"]})
            files = gate_transform._third_js_files("missing-process")
            missing = self.run_variant(availability["witness"], availability["required_labels"], files)
            self.assertEqual(missing["status"], "caught" if dual else "ok", missing)
            rows = self.run_variant(semantic["witness"], semantic["required_labels"], files)
            self.assertEqual(rows["status"], "inconclusive" if dual else "ok", rows)
            files = gate_transform._third_js_files("bias")
            self.assertEqual(self.run_variant(availability["witness"], availability["required_labels"], files)["status"], "ok")
            self.assertEqual(self.run_variant(semantic["witness"], semantic["required_labels"], files)["status"], "caught")
            broken = gate_transform._third_js_files("broken-iterator")
            unavailable = self.run_variant(availability["witness"], availability["required_labels"], broken)
            self.assertEqual(unavailable["status"], "caught", unavailable)
            self.assertEqual(unavailable["fact"]["phase"], "execution")
            incomplete = self.run_variant(semantic["witness"], semantic["required_labels"], broken)
            self.assertEqual(incomplete["status"], "inconclusive", incomplete)
            if not dual:
                self.assertIn("official_evaluator_conflict", availability["public_input"])
                hypothesis = next(p for p in proposals if p.get("status") == "hypothesis" and "execution_calibration" not in p)
                self.assertIn("integration harness", hypothesis["reason"])

    def test_proposal_independence_and_hypotheses(self):
        requirements = [gate_transform._DETERMINISM, gate_transform._REPLAY, gate_transform._BUFFER, gate_transform._RESUME,
                        *(domain.requirement for domain in mb.domains())]
        first = gate_transform.propose(1, requirements)
        last = gate_transform.propose(4, requirements)
        self.assertEqual(first, gate_transform.propose(1, requirements))
        self.assertEqual(first[0], last[0])
        ids = [row["witness"]["id"] for row in last]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual({row["public_input"]["language"] for row in last if "calibration" in row},
                         {"python", "javascript", "cpp", "rust"})
        for row in last:
            self.assertEqual(len(row["required_labels"]), 1)
            if row.get("status") == "hypothesis":
                self.assertNotIn("calibration", row)
            else:
                self.assertNotEqual(row["witness"], row["calibration"]["transfer"]["witness"])


if __name__ == "__main__":
    unittest.main()
