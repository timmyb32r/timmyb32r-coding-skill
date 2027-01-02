"""Exercise the private pilot CLI without its sealed data, Docker or model calls."""

from contextlib import contextmanager
from hashlib import sha256
from importlib.metadata import PackageNotFoundError
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from integrations.codex.gate import go_cli

from . import artifacts, catalog_checks, pilot, profiles, quota, records, runtime, workflow
from .pilot_catalog import PilotCatalog


class PilotTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.output = self.root / "output"
        self.output.mkdir()
        self.tasks = [dict(id=name, stages=stages, language="go", family="pilot", suite="pilot")
                      for name, stages in zip("ABCDEF", (1, 1, 1, 1, 3, 3))]
        self.plans = {edition: dict(tasks=self.tasks, edition=edition, checkout={},
                                    arms={"timmy": {"name": "Timmy", "sha256": edition}})
                      for edition in ("old", "new")}

    def _record_profiles(self):
        for edition, plan in self.plans.items():
            artifacts.write_json(self.output / edition / "profiles/manifest.json", plan["arms"])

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

    def test_renamed_projects_keep_the_same_public_contract_and_package_selection(self):
        catalog = PilotCatalog.__new__(PilotCatalog)
        catalog.protocol = {"image": "go"}
        catalog.tasks = [dict(self.tasks[0], id=name) for name in ("A", "B")]
        catalog.files = {}
        for task, package, value in zip(catalog.tasks, ("meters", "liters"), (4, 7)):
            prefix = task["id"]
            catalog.files[f"{prefix}/starter/go.mod"] = f"module example.org/{package}\n".encode()
            catalog.files[f"{prefix}/starter/api.go"] = f"package {package}\n".encode()
            catalog.files[f"{prefix}/1/request.txt"] = f"Return {value}.".encode()
        stages = []
        with pilot._pilot_session(catalog):
            for task in catalog.tasks:
                root = self.output / task["id"]
                original, changed = root / "before", root / "after"
                stage = workflow.stage_input(task, 1, original)
                stages.append(stage)
                workflow._restore(changed, catalog.starter(task))
                artifacts.write_text(changed / "consumer/main.go", "package consumer\n")
                artifacts.write_text(changed / "client/api_test.go", "package client\n")
                self.assertEqual(go_cli.changed_packages(original, changed, "."), (["consumer"], ["client"]))
        self.assertIn("Return 4.", stages[0]["prompt"])
        self.assertIn("Return 7.", stages[1]["prompt"])
        self.assertEqual(stages[0]["prompt"].replace("meters", "liters").replace("4", "7"), stages[1]["prompt"])
        self.assertEqual(runtime._timmy_instructions(stages[0]["profile"]),
                         runtime._timmy_instructions(stages[1]["profile"]))

    def test_external_control_requires_two_successes_and_the_expected_failure(self):
        project = self.tasks[0]
        catalog = PilotCatalog.__new__(PilotCatalog)
        catalog.tasks = self.tasks
        catalog.protocol = {"image": "go", "negative_controls": {"A/1": "client_1_test.go:5"}}
        catalog.files = {
            "A/starter/go.mod": b"module example.org/demo\n\ngo 1.22\n",
            "A/starter/demo.go": b"package demo\n",
            "A/starter/public_test.go": b'package demo\nimport "testing"\nfunc TestPublic(t *testing.T) {}\n',
            "A/1/acceptance.go": (
                b'package demo_test\nimport ("testing"; "example.org/demo")\n'
                b'func TestClient1(t *testing.T) {\n'
                b' if demo.Size(4) < 0 { t.Fatal("negative") }\n'
                b' if demo.Size(4) != 8 { t.Fatal("wrong size") }\n}\n'
            ),
            "A/1/reference.go": b"package demo\nfunc Size(n int) int { return n * 2 }\n",
            "A/1/alternative.go": b"package demo\nfunc Size(n int) int { return n + n }\n",
            "A/1/negative.go": b"package demo\nfunc Size(n int) int { return n }\n",
        }

        def local_go(image, files, command, **options):
            with tempfile.TemporaryDirectory() as work:
                for name, data in files.items():
                    (Path(work) / name).write_bytes(data)
                env = {**os.environ, "GOCACHE": str(self.output / "cache"), "GOWORK": "off", "GOTOOLCHAIN": "local"}
                return subprocess.run(command, cwd=work, env=env, capture_output=True, timeout=60)

        with patch.object(catalog_checks, "run", side_effect=local_go):
            record = catalog.verify_stage(project, 1)
            self.assertTrue(record["reference"]["passed"])
            self.assertTrue(record["alternative"]["passed"])
            self.assertEqual(record["negative"]["observed"], {"TestClient1": "fail"})
            for body in (b"return -1", b"return missing", b"panic(\"broken\")", b"return n * 2"):
                with self.subTest(body=body):
                    catalog.files["A/1/negative.go"] = b"package demo\nfunc Size(n int) int { " + body + b" }\n"
                    with self.assertRaises(ValueError):
                        catalog.verify_stage(project, 1)
            catalog.files["A/1/alternative.go"] = catalog.files["A/1/reference.go"]
            with self.assertRaises(ValueError):
                catalog.verify_stage(project, 1)

    def test_combined_report_keeps_pending_evidence_from_each_edition(self):
        self._record_profiles()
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
        self.assertEqual(summary["diagnostics"]["Попытки · old"]["attempts"], {"author": 1, "uncertain": 1})
        self.assertEqual(summary["diagnostics"]["Попытки · new"]["attempts"],
                         {"author": 1, "judge": 1, "uncertain": 1})
        pilot._summarize(self.output, self.plans, {"A": "interrupted"})
        self.assertEqual(artifacts.read_json(self.output / "summary.json"), summary)

    def test_editions_distinguish_role_or_instructions_and_reject_mixtures(self):
        source, _ = profiles._load("timmy", self.root)
        role = "integrations/codex/timmy_reviewer.toml"
        for change in ("role", "instructions"):
            with self.subTest(change=change):
                old = dict(files=source, instructions="Original")
                new = dict(files=source, instructions="Revised") if change == "instructions" else dict(
                    files={**source, role: source[role] + "\n# Revised\n"}, instructions="Original")
                catalog = type("Catalog", (), {"protocol": {"editions": {"old": "a", "new": "b"}}})()
                with patch.object(pilot, "_load_edition", side_effect=[old, new]):
                    variants = pilot._editions(catalog, {"old": self.root, "new": self.root})
                with pilot._pilot_session(catalog):
                    for edition, snapshot in variants.items():
                        target = self.output / change / edition
                        target.mkdir(parents=True)
                        manifest = pilot._freeze(target, snapshot)
                        self.assertEqual(manifest, profiles.freeze(target / "profiles"))
                        self.assertEqual(manifest["timmy"]["developer_instructions"], snapshot["instructions"])
                    self.assertNotEqual(profiles.freeze(self.output / change / "old/profiles"),
                                        profiles.freeze(self.output / change / "new/profiles"))
                    with self.assertRaises(ValueError):
                        pilot._freeze(target, old)
                with patch.object(pilot, "_load_edition", return_value=old), self.assertRaises(ValueError):
                    pilot._editions(catalog, {"old": self.root, "new": self.root})

    def test_provision_installs_each_frozen_edition_and_rejects_a_foreign_driver(self):
        files, _ = profiles._load("timmy", self.root)
        local = runtime.Runtime(self.root / "codex", Path(sys.executable), self.root / "user/account",
                                self.root / "tester", self.root / "ca", "unix:///docker", self.output)
        project = self.root / "project"
        project.mkdir()
        profile = dict(adapter="project", fixture="project", language="go", entry=".",
                       required_tests=["example.org/demo:TestStage01"], public_interface="Public request",
                       allowed_args=[], image="sha256:" + "1" * 64)
        catalog = SimpleNamespace()
        # Match the installer's isolated interpreter when PyYAML lives in the user site.
        version = subprocess.check_output(
            [sys.executable, "-I", "-B", "-c",
             "import importlib.metadata as m; print(next((d.version for d in m.distributions(name='PyYAML')), ''))"],
            text=True).strip()
        with (pilot._pilot_session(catalog), patch.object(runtime, "_verified_hooks", return_value=""),
              patch("importlib.metadata.version", return_value=version,
                    side_effect=None if version else PackageNotFoundError)):
            for name in ("old", "new"):
                folder = self.output / name
                folder.mkdir()
                frozen = folder / "profiles/timmy"
                home = self.root / f"{name}-home"
                role = "integrations/codex/timmy_architect.toml"
                edition = {**files, role: files[role] + f"\n# {name}\n"}
                hashes = [f"using {skill} sha256={sha256(files[f'skills/{skill}/SKILL.md'].encode()).hexdigest()[:12]}"
                          for skill in ("timmy-code-style", "timmy-posd")]
                instructions = f"Author {name}\n" + "\n".join(hashes)
                snapshot = dict(files=edition, instructions=instructions)
                participant = pilot._freeze(folder, snapshot)["timmy"]
                runtime.provision(local, frozen, home, project, "timmy", participant, profile)
                config = tomllib.loads((home / ".codex/config.toml").read_text())
                self.assertEqual(config["developer_instructions"], instructions)
                installed = home / ".codex/agents/timmy_architect.toml"
                self.assertEqual(installed.read_text(), edition[role])
                installed.write_text(files[role])
                with self.assertRaises(ValueError):
                    profiles.verify_timmy_installation(frozen, home, local.python)
            edition["integrations/codex/gate/client.py"] += "\n# Different client\n"
            target = self.output / "mixed"
            target.mkdir()
            participant = pilot._freeze(target, snapshot)["timmy"]
            with self.assertRaisesRegex(ValueError, "разные версии"):
                runtime.provision(local, target / "profiles/timmy", self.root / "mixed-home", project, "timmy",
                                  participant, profile)

    def test_changed_edition_stops_resume_before_quota(self):
        catalog = SimpleNamespace(tasks=self.tasks, protocol={}, fingerprint="test")
        local = runtime.Runtime(*[self.root] * 7)
        files, _ = profiles._load("timmy", self.root)
        snapshots = {name: dict(files=files, instructions=name) for name in ("old", "new")}
        with (pilot._pilot_session(catalog), patch.object(pilot.run, "_checkout", return_value={}),
              patch.object(runtime.Runtime, "identity", return_value={}),
              patch.object(pilot, "_preflight", return_value={}),
              patch.object(runtime.Runtime, "local", return_value=local),
              patch.object(pilot.run, "_run_chain") as chain):
            pilot._plans(catalog, self.output, local, "test", snapshots)
            snapshots["new"]["instructions"] = "foreign"
            with self.assertRaisesRegex(ValueError, "frozen Timmy profile changed"):
                pilot._run(catalog, self.output, "test", snapshots)
            chain.assert_not_called()

    def test_pair_order_and_interrupted_report(self):
        self._record_profiles()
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
                pilot._run(catalog, self.output, "test", {})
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
        self._record_profiles()
        folder = self.output / "new"
        records.reserve(folder / "runs/A/timmy/1/author.json", {"stage": 1})
        with (patch.object(pilot, "_freeze", return_value=self.plans["new"]["arms"]),
              patch.object(pilot, "_preflight", return_value=[]), patch.object(pilot.run, "_checkout", return_value={}),
              patch.object(runtime.Runtime, "identity", return_value={}),
              patch.object(runtime.Runtime, "local", return_value=runtime.Runtime(*[self.root] * 7)),
              patch.object(pilot.run, "_run_chain") as chain):
            catalog = type("Catalog", (), {"tasks": self.tasks, "protocol": {}, "fingerprint": "test"})()
            with self.assertRaises(records.Interrupted):
                pilot._run(catalog, self.output, "test", {"old": {}, "new": {}})
            chain.assert_not_called()
            self.assertFalse(artifacts.read_json(self.output / "summary.json")["complete"])

    def test_workflow_replays_first_submission(self):
        self._record_profiles()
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
