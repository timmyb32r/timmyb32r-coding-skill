"""Exercise the private pilot CLI without its sealed data, Docker or model calls."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import artifacts, pilot, profiles, quota, records, runtime, workflow
from .pilot_catalog import PilotCatalog


class PilotTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "output"
        self.output.mkdir()
        self.tasks = [dict(id=name, stages=stages, language="go", family="pilot", suite="pilot")
                      for name, stages in zip("ABCDEF", (1, 1, 1, 1, 3, 3))]
        self.plans = {edition: dict(tasks=self.tasks, edition=edition, checkout={},
                                    arms={"timmy": {"name": "Timmy", "sha256": edition}})
                      for edition in ("old", "new")}

    def test_seal_and_public_input(self):
        protocol = {"projects": {task["id"]: task["stages"] for task in self.tasks}, "image": "go"}
        artifacts.write_json(self.root / "protocol.json", protocol)
        paths = {"A/starter/go.mod": "module example.org/demo\n", "A/starter/demo.go": "package demo\n",
                 "A/1/request.txt": "Public request.", "A/1/acceptance.go": "Private acceptance."}
        for name, value in paths.items():
            artifacts.write_text(self.root / name, value)
        manifest = {name: sha256((self.root / name).read_bytes()).hexdigest() for name in (*paths, "protocol.json")}
        artifacts.write_json(self.root / "manifest.json", manifest)
        fingerprint = artifacts.digest(manifest)
        catalog = PilotCatalog(self.root, fingerprint)
        with pilot._pilot_session(catalog):
            project = self.output / "project"
            stage = workflow.stage_input(self.tasks[0], 1, project)
            self.assertIn("Public request.", stage["prompt"])
            self.assertNotIn("Private acceptance.", str(stage))
            self.assertEqual({file.name for file in project.iterdir()}, {"demo.go", "go.mod"})
        with self.assertRaises(ValueError):
            PilotCatalog(self.root, "unknown")
        artifacts.write_text(self.root / "A/1/acceptance.go", "Changed.")
        with self.assertRaises(ValueError):
            PilotCatalog(self.root, fingerprint)

    def test_protocol_must_be_in_the_seal(self):
        artifacts.write_json(self.root / "protocol.json", {
            "projects": {task["id"]: task["stages"] for task in self.tasks}, "image": "go"})
        artifacts.write_json(self.root / "manifest.json", {})
        with self.assertRaises(ValueError):
            PilotCatalog(self.root, artifacts.digest({}))

    def test_combined_report_keeps_pending_evidence_from_each_edition(self):
        task = self.tasks[0]
        for edition, plan in self.plans.items():
            folder = workflow._folder(self.output / edition, task, "timmy", 1)
            identity = [artifacts.digest(plan), task["id"], "timmy"]
            stage = dict(plan=identity, stage=1, baseline={}, request={"prompt": "Public request"})
            records.accept(folder / "input.json", identity + [1], stage)
            path = folder / "author.json"
            records.reserve(path, stage)
            if edition == "new":
                receipt = dict(result={"status": "PASS"}, phases=[], usage={})
                records.accept_submission(path, stage, dict(receipt=receipt, snapshot={}))
                grade = dict(passed=False, own=True, cases={"client": False}, details={})
                records.accept(folder / "grade.json", [stage, {}], grade)
                records.reserve(folder / "judge.json", ["interrupted"])
        pilot._summarize(self.output, self.plans, {"A": "interrupted"})
        summary = artifacts.read_json(self.output / "summary.json")
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["ranking"], [])
        self.assertEqual(summary["arms"]["new"]["passed"], 0)
        evidence = {row["arm"]: row for row in summary["pending_observations"]}
        self.assertEqual(evidence["old"]["observations"]["response"], "uncertain")
        self.assertEqual(evidence["new"]["grade"], grade)
        self.assertEqual(evidence["new"]["judge"], "uncertain")
        self.assertIn("0/1", (self.output / "report.md").read_text())

    def test_only_two_rule_texts_change(self):
        source, _ = profiles._load("timmy", self.root)
        sealed = {"rules/" + name: (source[name] + "\nOld rule.\n").encode() for name in pilot._RULES}
        catalog = type("Catalog", (), {"files": sealed})()
        with pilot._pilot_session(catalog):
            variants = pilot._editions(catalog, self.output)
            self.assertEqual(source, variants["new"])
            changed = {name for name in source if variants["old"][name] != source[name]}
            self.assertEqual(changed, set(pilot._RULES))
            for edition, files in variants.items():
                target = self.output / edition
                target.mkdir()
                manifest = pilot._freeze(target, files)
                self.assertEqual(manifest, profiles.freeze(target / "profiles"))
                self.assertEqual(set(manifest), {"timmy"})
            self.assertNotEqual(profiles.freeze(self.output / "old/profiles"),
                                profiles.freeze(self.output / "new/profiles"))

    def test_pair_order_and_interrupted_report(self):
        order = {task["id"]: [] for task in self.tasks}

        def chain(folder, plan, task, arm, local, budget):
            order[task["id"]].append(folder.name)
            if task["id"] == "C":
                raise records.Interrupted("pending author")
            for number in range(1, task["stages"] + 1):
                row = dict(task=task["id"], arm=arm, number=number, status="blocked",
                           reason="blocked", usage={}, phases=[], artifacts={})
                path = workflow._folder(folder, task, arm, number) / "result.json"
                records.accept(path, [artifacts.digest(plan), task["id"], arm, number], row)

        catalog = type("Catalog", (), {"tasks": self.tasks})()
        with (patch.object(runtime.Runtime, "local"), patch.object(pilot, "_plans", return_value=self.plans),
              patch.object(pilot.run, "_run_chain", side_effect=chain)):
            with self.assertRaises(records.Interrupted):
                pilot._run(catalog, self.output, "test")
        self.assertEqual(order["A"], ["old", "new"])
        self.assertEqual(order["B"], ["new", "old"])
        self.assertEqual(order["C"], ["old"])
        self.assertEqual(order["F"], ["new", "old"])
        summary = artifacts.read_json(self.output / "summary.json")
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["ranking"], [])
        self.assertEqual(summary["arms"]["new"]["by_status"]["blocked"], 9)
        self.assertEqual(artifacts.read_json(self.output / "interruptions.json"), {"C": "pending author"})

    def test_uncertain_reply_stops_both_editions(self):
        folder = self.output / "new"
        folder.mkdir()
        records.reserve(folder / "runs/A/timmy/1/author.json", {"stage": 1})
        with (patch.object(pilot, "_editions", return_value={"old": {}, "new": {}}),
              patch.object(pilot, "_freeze", return_value=self.plans["new"]["arms"]),
              patch.object(pilot.run, "_profiles", return_value=[]), patch.object(pilot.run, "_checkout", return_value={}),
              patch.object(runtime.Runtime, "identity", return_value={}),
              patch.object(runtime.Runtime, "local", return_value=runtime.Runtime(*[self.root] * 7)),
              patch.object(pilot.run, "_run_chain") as chain):
            catalog = type("Catalog", (), {"tasks": self.tasks, "protocol": {}, "fingerprint": "test"})()
            with self.assertRaises(records.Interrupted):
                pilot._run(catalog, self.output, "test")
            chain.assert_not_called()
            self.assertFalse(artifacts.read_json(self.output / "summary.json")["complete"])

    def test_workflow_replays_first_submission(self):
        calls = []

        def prepare(task, number, project):
            if number == 1:
                project.mkdir()
                (project / "api.go").write_text("package api\n")
            return dict(prompt=f"Update {number}", profile={"stage": number})

        @contextmanager
        def conversation(local, frozen, home, project, arm, participant, profile):
            def submit(prompt, profile, *, before_send):
                before_send()
                calls.append((frozen.parents[1].name, profile["stage"]))
                (project / "api.go").write_text(f"package api\n// stage {profile['stage']}\n")
                return dict(result={"status": "PASS"}, phases=[], usage={})

            session = type("Session", (), {"run": staticmethod(submit)})()
            yield session

        grade = dict(passed=True, own=True, cases={"client": True}, details={})
        design = dict(design={"score": 4, "reason": "correct", "evidence": "api.go"}, usage={})

        def judge(local, prompt, *, before_send):
            before_send()
            return design

        with (patch.object(pilot.run, "_checkout", return_value={}),
              patch.object(workflow.catalog, "prepare", side_effect=prepare),
              patch.object(workflow.catalog, "image", return_value="go"),
              patch.object(workflow.author, "conversation", side_effect=conversation),
              patch.object(workflow.catalog, "grade", return_value=grade),
              patch.object(workflow.judge, "assess", side_effect=judge),
              patch.object(quota, "read_limits", return_value=[{"usedPercent": 0}])):
            for _ in range(2):
                pilot._pair(self.output, self.plans, self.tasks[-1], 5, None, quota.Budget(None))
                for edition, plan in self.plans.items():
                    workflow.verify_submissions(self.output / edition, plan)
                pilot._summarize(self.output, self.plans, {})
        self.assertEqual(calls, [(edition, n) for edition in ("new", "old") for n in range(1, 4)])
        summary = artifacts.read_json(self.output / "summary.json")
        self.assertTrue(summary["results"]["F"]["new"]["passed"])
        # Both editions produced identical code and received the same public request.
        # An interrupted stage cannot borrow the other edition's judge receipt.
        task = self.tasks[-1]
        old = workflow._folder(self.output / "old", task, "timmy", 3)
        new = workflow._folder(self.output / "new", task, "timmy", 3)
        (new / "result.json").unlink()
        for name in ("judge.intent", "judge.json"):
            (new / name).write_bytes((old / name).read_bytes())
        with self.assertRaises(records.Interrupted):
            workflow.verify_submissions(self.output / "new", self.plans["new"])
