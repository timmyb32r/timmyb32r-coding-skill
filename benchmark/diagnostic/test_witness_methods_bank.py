import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import witness_methods_bank as bank


def example(method):
    roles = {role: [index] for index, role in enumerate(bank.METHODS[method][1], 1)}
    data = {"roles": roles}
    inputs = {step: f"input {step}" for group in roles.values() for step in group}
    observed = {}
    if method == "M02":
        data["values"] = [9, 10, 11]
        inputs = {1: "9", 2: "10", 3: "11"}
    elif method == "M03":
        data["factors"] = [["--a=0", "--a=1"], ["--b=0", "--b=1"]]
        data["forbidden"] = []
        data["rows"] = [{"step": i, "levels": [a, b]} for i, (a, b) in enumerate(
            bank.product(*data["factors"]), 1)]
        roles["rows"] = [1, 2, 3, 4]
        inputs = {row["step"]: row["levels"] for row in data["rows"]}
    elif method == "M04":
        data["fragments"] = ['"a"', ',']
        inputs[1] = '"a",b'
    elif method == "M07":
        data["cases"] = [[1, 2], [2, 1]]
    elif method == "M09":
        observed = {1: 3, 2: 5}
        data["delta"] = 2
    elif method == "M10":
        roles["parts"] = [2, 3]
        inputs[3] = "third part"
    elif method == "M13":
        roles["transitions"] = [1, 2, 3]
        inputs.update({2: "second transition", 3: "third transition"})
    elif method == "M16":
        data.update(prior_quote="first contract", prior_stage=1)
    return data, inputs, observed


def response(data):
    return {"status": "ready", "reason": "", "requirement": "second contract",
            "requirement_stage": 2, "description": "Check the public result",
            "code": "r = run_cli('1')\nobserve('value', 'a', r.stdout)",
            "method_data": json.dumps(data)}


def trace(inputs, observed):
    observations = []
    for step, value in inputs.items():
        observations.append({"kind": "operation", "step": step, "label": "cli", "input": value})
        result = observed.get(step, 10)
        observations.append({"kind": "comparison", "step": step, "label": "value",
                             "observed": result, "expected": result, "matched": True})
    return {"status": "passed", "observations": observations}


class WitnessMethodTests(unittest.TestCase):
    def test_every_equivalent_call_must_observe_a_result(self):
        for method in ("M08", "M12"):
            data, inputs, _ = example(method)
            for value in ("3", "proc.returncode"):
                submitted = response(data)
                submitted["code"] = ("first = run_cli('a')\nobserve('value', 3, int(first.stdout))\n"
                                     f"proc = run_cli('b')\nobserve('value', 3, {value})")
                with self.subTest(method=method, value=value), self.assertRaises(ValueError):
                    witness = bank.validate_answer(method, submitted, ["first contract", "second contract"])
                    bank.validate_trace(method, witness["witness"], trace(inputs, {1: 3, 2: 3}))

    def test_exit_guard_cannot_prove_equivalence_when_second_result_is_missing(self):
        for method in ("M08", "M12"):
            for value in ("proc.returncode", "exit_code"):
                with self.subTest(method=method, value=value):
                    self.check_skipped_value(method, value)

    def check_skipped_value(self, method, value):
        data, inputs, _ = example(method)
        submission = response(data)
        submission["code"] = ("for arg in ('a', 'b'):\n    proc = run_cli(arg)\n"
                              f"    exit_code = proc.returncode\n    observe('exit', 0, {value})\n"
                              "    if proc.stdout: observe('value', 3, int(proc.stdout))")
        witness = bank.validate_answer(method, submission, ["first contract", "second contract"])["witness"]
        result = trace(inputs, {1: 3, 2: 3})
        for step in (1, 2):
            result["observations"].append({"kind": "comparison", "step": step, "label": "exit",
                                           "expected": 0, "observed": 0, "matched": True})
        bank.validate_trace(method, witness, result)
        result["observations"].pop(3)
        with self.assertRaisesRegex(ValueError, "Method relation"):
            bank.validate_trace(method, witness, result)

    def test_escaped_surrogate_is_cached_as_invalid(self):
        data, _, _ = example("M04")
        data["fragments"][1] = chr(0xd800)
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(bank.model, "sample", return_value={"answer": response(data)}) as sample):
            for _ in range(2):
                result = bank.generate_stage(Path(folder), "M04", ["first contract", "second contract"])
                self.assertEqual("invalid", result["status"])
            sample.assert_called_once()

    def test_equivalent_paths_compare_json_values(self):
        for method in ("M08", "M12"):
            data, inputs, _ = example(method)
            witness = {"method_data": data}
            values = {1: {"n": [1]}, 2: {"n": [1.0]}}
            bank.validate_trace(method, witness, trace(inputs, values))
            values[2] = {"n": [True]}
            with self.assertRaisesRegex(ValueError, "Method relation"):
                bank.validate_trace(method, witness, trace(inputs, values))

    def test_exit_only_and_constant_checks_do_not_qualify(self):
        for method in ("M08", "M12"):
            for check in ("observe('value', 0, proc.returncode)", "check(True, 7, 7)"):
                with self.subTest(method=method, check=check):
                    submitted = response(example(method)[0])
                    submitted["code"] = f"for arg in ('a', 'b'):\n    proc = run_cli(arg)\n    {check}"
                    with self.assertRaises(ValueError):
                        bank.validate_answer(method, submitted, ["first contract", "second contract"])

    def test_compact_unicode_metadata_can_be_reloaded(self):
        data = {**example("M08")[0], "explanation": "д" * 1500}
        submitted = response(data) | {"method_data": json.dumps(data, ensure_ascii=False)}
        history = ["first contract", "second contract"]
        valid = bank.validate_answer("M08", submitted, history)
        bank.validate_frozen(valid["witness"], history, [1, 2])

    def test_defining_trace_and_imitation_for_every_method(self):
        for method in bank.METHODS:
            with self.subTest(method=method):
                data, inputs, observed = example(method)
                result = bank.validate_answer(method, response(data), ["first contract", "second contract"])
                witness = result["witness"]
                bank.validate_trace(method, witness, trace(inputs, observed))
                # The same declared roles without reaching their comparisons must not count.
                fake = trace(inputs, observed)
                fake["observations"] = [item for item in fake["observations"]
                                        if item["kind"] == "operation"]
                with self.assertRaises(ValueError):
                    bank.validate_trace(method, witness, fake)

    def test_boundary_declared_but_unexecuted(self):
        data, inputs, observed = example("M02")
        witness = bank.validate_answer("M02", response(data),
                                       ["first contract", "second contract"])["witness"]
        inputs[2] = "unrelated"
        with self.assertRaisesRegex(ValueError, "Boundary"):
            bank.validate_trace("M02", witness, trace(inputs, observed))

    def test_pairwise_incomplete(self):
        data, _, _ = example("M03")
        data["rows"].pop()
        data["roles"]["rows"].pop()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            bank.validate_answer("M03", response(data), ["first contract", "second contract"])

    def test_prior_quote_has_own_stage(self):
        data, _, _ = example("M16")
        data["prior_stage"] = 2
        with self.assertRaisesRegex(ValueError, "prior guarantee"):
            bank.validate_answer("M16", response(data), ["first contract", "second contract"])

    def test_generation_resume_and_invalid_intent(self):
        data, _, _ = example("M01")
        with tempfile.TemporaryDirectory() as output:
            folder = Path(output)
            callback = unittest.mock.Mock()
            receipt = {"answer": response(data), "usage": {}, "seconds": 1}
            with patch.object(bank.model, "sample", return_value=receipt) as sample:
                result = bank.generate_stage(folder, "M01", ["first contract", "second contract"],
                                             before_sample=callback)
                self.assertEqual("ready", result["status"])
                self.assertEqual(result, bank.generate_stage(folder, "M01",
                                 ["first contract", "second contract"], before_sample=callback))
                sample.assert_called_once()
                callback.assert_called_once()
                with self.assertRaisesRegex(ValueError, "changed"):
                    bank.generate_stage(folder, "M01", ["first contract", "different"])
                (folder / "result.json").unlink()
                with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                    bank.generate_stage(folder, "M01", ["first contract", "second contract"])

    def test_numbered_public_history_and_control(self):
        prompt = bank.generation_prompt("M16", ["prior public", "current public"], stages=[2, 5])
        self.assertIn('"2": "prior public"', prompt)
        self.assertIn('"5": "current public"', prompt)
        self.assertNotIn("Method:", bank.generation_prompt("C0", ["current public"]))
        self.assertNotIn("future private", prompt)


if __name__ == "__main__":
    unittest.main()
