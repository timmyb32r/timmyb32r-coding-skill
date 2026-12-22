import ast
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import clarified_bank as bank


class ClarifiedBankTests(unittest.TestCase):
    def test_cumulative_public_witnesses_preserve_old_checks(self):
        def witness(identity, description):
            return {"id": identity, "requirement": "contract", "description": description,
                    "code": f"run_cli()\ncheck(True, {identity!r}, {identity!r})"}
        lowercase = witness("lowercase", "earlier row-local operation")
        old = witness("old", "toggle rising edge")
        new = witness("new", "toggle every true")
        result, removed = bank.carry_witnesses({"witnesses": [lowercase, old]},
            {"witnesses": [new]}, ["contract"], 3)
        self.assertEqual(result["witnesses"], [lowercase, new])
        self.assertEqual([x["id"] for x in removed], ["old"])

    def test_cumulative_model_dedup_preserves_resume_semantics(self):
        def witness(cp):
            return {"id": "model-contract-example-python", "requirement": "contract",
                    "description": "training and resume", "code": f"checkpoint={cp}\nrun_cli()\n"
                    "whole=[]\nif checkpoint >= 2 and len(whole) > 1:\n check(True,1,1)\ncheck(True,1,1)"}
        result, _ = bank.carry_witnesses({"model_witnesses": [witness(1)]},
            {"model_witnesses": [witness(2)]}, ["contract"], 2)
        self.assertEqual(len(result["model_witnesses"]), 2)
        final, _ = bank.carry_witnesses(result, {"model_witnesses": [witness(3)]}, ["contract"], 3)
        self.assertEqual(final, result)
        self.assertEqual(final["model_witnesses"][0], witness(1))

    def test_checkpoint_six_setup_precedes_execute_and_body_uses_environment(self):
        code = bank.server_code(bank.STDIN, 6)
        tree = ast.parse(code)
        # Extract the two real request paths from the witness and run them
        # against a mock transport without starting a server.
        execute = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "execute"
        )
        setup = next(node for node in tree.body if isinstance(node, ast.Try))
        first_request = next(
            node
            for node in setup.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "client"
                for target in node.targets
            )
        )
        first_index = setup.body.index(first_request)
        setup_nodes = setup.body[first_index : first_index + 2]
        client = Mock()
        client.getresponse.side_effect = [
            Mock(status=201, read=lambda: b"{}"),
            Mock(status=201, read=lambda: b'{"exit_code":0,"stdout":"ok"}'),
        ]
        connection = Mock(return_value=client)
        namespace = {
            "http": Mock(client=Mock(HTTPConnection=connection)),
            "port": 1111,
            "json": json,
            "check": lambda condition, expected, observed: self.assertTrue(
                condition, observed
            ),
        }
        exec(
            compile(
                ast.Module(body=[execute, *setup_nodes], type_ignores=[]),
                "<witness>",
                "exec",
            ),
            namespace,
        )
        self.assertEqual(namespace["execute"]({"command": "echo ok"}), "ok")
        calls = client.request.call_args_list
        self.assertEqual(
            [call.args[1] for call in calls], ["/v1/environment", "/v1/execute"]
        )
        self.assertEqual(
            json.loads(calls[0].args[2]),
            {"name": "v3-public-env", "concurrency_mode": "fork"},
        )
        self.assertEqual(
            json.loads(calls[1].args[2]),
            {"command": "echo ok", "environment": "v3-public-env"},
        )
        self.assertNotIn("/v1/environment", bank.server_code(bank.STDIN, 5))

    def test_reference_disagreement_uses_only_verified_contract(self):
        task = {"id": "example"}
        witness = {
            "id": "example",
            "requirement": "public requirement",
            "description": "test",
            "code": "pass",
        }

        def verdict(status):
            return [{"id": "example", "status": status, "evidence": status}]

        with (
            patch.object(bank.wb, "reference_files", return_value={}),
            patch.object(bank.wb, "reference_context", return_value={}),
        ):
            for statuses, verified, wanted in (
                (("caught", "caught"), True, True),
                (("caught", "caught"), False, False),
                (("ok", "timeout"), True, False),
                (("ok", "ok"), False, True),
            ):
                with self.subTest(statuses=statuses, verified=verified):
                    with patch.object(
                        bank.public_witness,
                        "evaluate",
                        side_effect=[verdict(s) for s in statuses],
                    ):
                        accepted, observations = bank.screen_independent(
                            task,
                            1,
                            ["public requirement"],
                            [witness],
                            verified=verified,
                            source="independent",
                        )
                        self.assertEqual(bool(accepted), wanted)
                        self.assertEqual(
                            [
                                r["status"]
                                for r in observations[0]["reference_observations"]
                            ],
                            list(statuses),
                        )

    def test_model_selection_covers_domains_and_preserves_distinct_seeds(self):
        requirements = [domain.requirement for domain in bank.model_based.domains()]
        for checkpoint in range(1, 5):
            for mode in ("contract", "hypothesis"):
                with self.subTest(checkpoint=checkpoint, mode=mode):
                    witnesses = bank.selected_model_witnesses(
                        checkpoint, requirements, mode
                    )
                    self.assertEqual(
                        witnesses,
                        bank.selected_model_witnesses(checkpoint, requirements, mode),
                    )
                    ids = [w["id"] for w in witnesses]
                    self.assertEqual(len(ids), len(set(ids)))
                    domains = {
                        domain.name
                        for domain in bank.model_based.domains()
                        if domain.checkpoint <= checkpoint
                    }
                    observed = {
                        identifier.removeprefix("model-" + mode + "-")
                        .removesuffix("-s2")
                        .rsplit("-", 1)[0]
                        for identifier in ids
                    }
                    self.assertEqual(observed, domains)
                    second = [
                        identifier for identifier in ids if identifier.endswith("-s2")
                    ]
                    self.assertEqual(
                        len(second),
                        len(
                            [
                                domain
                                for domain in bank.model_based.domains()
                                if domain.checkpoint <= checkpoint
                                and (domain.checkpoint == checkpoint or checkpoint == 3)
                            ]
                        )
                        if mode == "contract"
                        else 0,
                    )

    def test_no_prior_and_no_generation_needs_no_model_call(self):
        tasks = [
            {"id": name, "stages": stages}
            for name, stages in (
                ("scb-dynamic-buffer", 4),
                ("scb-file-query-tool", 5),
                ("scb-mvvault", 6),
                ("scb-execution-server", 6),
            )
        ]
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict("os.environ", {"TIMMY_SCB_CLARIFICATIONS": "v3"}),
            patch.object(bank.d, "private_output", side_effect=lambda path: path),
            patch.object(bank.slop, "verify_source"),
            patch.object(bank.slop, "pin_images", return_value={}),
            patch.object(bank.slop, "load_tasks", return_value=tasks),
            patch.object(bank.slop, "stage", return_value={"requirement": "public"}),
            patch.object(
                bank.wb, "generate_in_parallel", side_effect=AssertionError("paid call")
            ),
            patch.object(bank, "prepare", return_value={}) as prepare,
        ):
            output = Path(temporary)
            self.assertEqual(len(bank.build(output, jobs=2)), 21)
            self.assertEqual(prepare.call_count, 21)
            self.assertTrue(
                all(
                    call.kwargs == {"prior": None, "generated": None}
                    for call in prepare.call_args_list
                )
            )
            registration = bank.d.read(output / "registration.json")
            self.assertFalse(registration["generate"])
            self.assertEqual(registration["prior_inputs"], {})
            self.assertEqual(len(registration["public"]), 21)


if __name__ == "__main__":
    unittest.main()
