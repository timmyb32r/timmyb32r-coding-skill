"""Private, sealed Go projects for the two-edition Timmy pilot."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re

from . import artifacts, catalog, catalog_checks as checks, runtime


class PilotCatalog:
    def __init__(self, root, fingerprint):
        self.root = root.resolve(strict=True)
        if self.root.stat().st_mode & 0o077 or self.root.stat().st_uid != os.getuid():
            raise ValueError("Expected a private pilot directory")
        manifest = artifacts.read_json(self.root / "manifest.json")
        if artifacts.digest(manifest) != fingerprint:
            raise ValueError("Pilot fingerprint mismatch")
        self.files = {}
        for name, digest in manifest.items():
            path = self.root / name
            if not path.resolve().is_relative_to(self.root) or path.is_symlink():
                raise ValueError("Invalid pilot path")
            data = path.read_bytes()
            if sha256(data).hexdigest() != digest:
                raise ValueError("Modified pilot input")
            self.files[name] = data
        self.fingerprint = fingerprint
        if "protocol.json" not in self.files:
            raise ValueError("Missing sealed pilot protocol")
        self.protocol = json.loads(self.files["protocol.json"])
        if any(name.startswith("rules/") for name in self.files):
            raise ValueError("Pilot editions must come from trusted checkouts")
        if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) for name in self.protocol["projects"]):
            raise ValueError("Invalid pilot project name")
        self.tasks = [dict(id=name, stages=stages, family="pilot", suite="pilot", language="go")
                      for name, stages in self.protocol["projects"].items()]
        if [task["stages"] for task in self.tasks] != [1, 1, 1, 1, 3, 3]:
            raise ValueError("Expected four single projects and two three-stage chains")

    def image(self, task):
        if task not in self.tasks:
            raise ValueError("Unknown pilot project")
        return self.protocol["image"]

    def verify_runtime(self):
        expected = (self.protocol["model"], self.protocol["effort"], self.protocol["timeout_seconds"])
        if expected != (runtime.MODEL, runtime.EFFORT, runtime.RUN_SECONDS):
            raise ValueError("Pilot model or timeout changed")
        if checks.image_id(os.environ["TIMMY_FULL_GO_IMAGE"]) != self.protocol["image"]:
            raise ValueError("Pilot image changed")

    def starter(self, task):
        prefix = task["id"] + "/starter/"
        return {name.removeprefix(prefix): data for name, data in self.files.items()
                if name.startswith(prefix)}

    def prepare(self, task, number, project):
        if task not in self.tasks or not 1 <= number <= task["stages"]:
            raise ValueError("Invalid pilot stage")
        starter = self.starter(task)
        if number == 1:
            with catalog._project(project, starter):
                pass
        elif not project.is_dir() or project.is_symlink():
            raise ValueError("Missing previous stage")
        module = starter["go.mod"].decode().splitlines()[0].removeprefix("module ")
        package = module.split("/")[-1]
        request = self.files[f"{task['id']}/{number}/request.txt"].decode().strip()
        interface = f"{request}\n\nGo package {package}, import {module!r}."
        if number > 1:
            interface += " Preserve all earlier requirements."
        prompt = (f"{interface} Work directly in the project. Add func TestStage{number:02}(t *testing.T) "
                  f"in diagnostic_stage_{number:02}_test.go. Exercise the requested behavior, preserve "
                  "previous tests and keep the public smoke test unchanged. Your tests must run offline "
                  "without external services or skipped cases. The independent acceptance suite runs separately.")
        required = [f"{module}:TestStage{n:02}" for n in range(1, number + 1)]
        return dict(prompt=prompt, profile=dict(adapter="project", fixture="project", language="go",
                    entry=".", required_tests=required, public_interface=interface, allowed_args=[]))

    def solution(self, task, number, variant):
        files = self.starter(task)
        implementation = next(name for name in files if name.endswith(".go") and not name.endswith("_test.go"))
        files[implementation] = self.files[f"{task['id']}/{number}/{variant}.go"]
        return files

    def external(self, task, number, files, *, evidence=False):
        suite = {name: data for name, data in files.items() if not name.endswith("_test.go")}
        for n in range(1, number + 1):
            suite[f"client_{n}_test.go"] = self.files[f"{task['id']}/{n}/acceptance.go"]
        required = {f"TestClient{n}" for n in range(1, number + 1)}
        return checks.go_tests(self.image(task), suite, ".", required, short=False, evidence=evidence)

    def verify_stage(self, task, number):
        reference = self.solution(task, number, "reference")
        alternative = self.solution(task, number, "alternative")
        if reference == alternative:
            raise ValueError("The two correct solutions must differ")
        smoke = checks.go_tests(self.image(task), reference, ".", {"TestPublic"}, short=False)
        correct = self.external(task, number, reference)
        second = self.external(task, number, alternative)
        if any(not result["passed"] or result["skipped"] for result in (smoke, correct, second)):
            raise ValueError(f"Reference failed: {task['id']}/{number}")
        wrong = self.external(task, number, self.solution(task, number, "negative"), evidence=True)
        stage = f"{task['id']}/{number}"
        expected = self.protocol["negative_controls"][stage]
        proof = wrong["evidence"]
        failures = proof.get("failures", [])
        if (wrong["build_failed"] or wrong["skipped"] or wrong["exit_code"] != 1
                or proof.get("incomplete_test_run") or len(failures) != 1
                or not failures[0].endswith(f":TestClient{number}")
                or proof.get("failure_locations", {}).get(failures[0]) != [expected]
                or any(not passed for name, passed in wrong["cases"].items() if name != f"TestClient{number}")):
            raise ValueError(f"Negative control failed: {stage}")
        return dict(smoke=smoke, reference=correct, alternative=second, negative=wrong)

    def grade(self, task, number, project, output):
        files = checks.files(project)
        original = self.starter(task)
        try:
            checks.preserve(files, {name: data for name, data in original.items()
                                    if name in {"public_test.go", "go.mod"}})
        except checks.InvalidCandidate as error:
            return dict(passed=False, own=False, cases={}, details={"invalid_candidate": str(error)})
        required = {f"TestStage{n:02}" for n in range(1, number + 1)}
        own = checks.go_tests(self.image(task), files, ".", required, short=False)
        have_tests = all(files.get(f"diagnostic_stage_{n:02}_test.go") for n in range(1, number + 1))
        external = self.external(task, number, files)
        details = dict(build_failures=external["build_failed"], skipped=external["skipped"],
                       own_skipped=own["skipped"])
        return dict(passed=external["passed"] and not external["skipped"], cases=external["cases"],
                    own=have_tests and own["passed"] and not own["skipped"], details=details)
