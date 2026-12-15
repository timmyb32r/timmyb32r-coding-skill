"""Regression cases for advisory signals and independently injected tests."""

import json
from pathlib import Path
import runpy
import unittest


SUITE = Path(__file__).resolve().parents[1] / "bench/transferia"
REVIEW = runpy.run_path(str(SUITE / "review.py"))
review_project = REVIEW["review_project"]
extra_test = REVIEW["extra_test"]


class ProjectReviewTests(unittest.TestCase):
    def test_project_coverage_and_probe_contract(self):
        projects = json.loads((SUITE / "projects.json").read_text())
        self.assertEqual({p["id"] for p in projects}, set(REVIEW["_CONSUMERS"]))
        for project in projects:
            name = project["id"]
            with self.subTest(project=name):
                probe = extra_test(name)
                self.assertTrue(review_project(name, {}) or probe)
                if probe:
                    self.assertRegex(
                        probe, r"(?m)^func TestIndependent\w+\(t \*testing.T\)"
                    )
                    self.assertNotRegex(probe, r"(?m)^(package|import)\b")
                    self.assertNotIn("t.Skip", probe)

    def test_new_helper_and_tests_are_not_evidence_of_factory_wiring(self):
        factory = "pkg/sink_factory/build.go"
        changes = {
            "pkg/middlewares/offsetdedup/queue.go": ("", "package queue"),
            "pkg/sink_factory/build_test.go": ("", "func TestPush(t *testing.T) {}"),
            factory: ("func bind() { direct() }", "func bind(){direct()} // wrap()"),
        }
        self.assertIn("pkg/sink_factory", " ".join(review_project("P02", changes)))
        changes[factory] = ("func bind() { direct() }", "func bind() { bindStream() }")
        self.assertEqual([], review_project("P02", changes))

    def test_only_one_container_consumer_adapted(self):
        changes = {"pkg/providers/airbyte/runner.go": ("docker.Run()", "job.Run()")}
        for project in ("P15", "P16"):
            findings = review_project(project, changes)
            self.assertEqual(1, len(findings))
            self.assertIn("dbt", findings[0])

    def test_new_write_and_scheduler_workaround_need_review(self):
        s3 = "pkg/providers/s3/sink/checkpoint.go"
        changes = {s3: ("", "client.PutObjectWithContext(ctx, checkpoint)")}
        self.assertIn("PutObjectWithContext", " ".join(review_project("P02", changes)))
        changes = {"pkg/docker/client_test.go": ("", "runtime.Gosched()")}
        self.assertIn("Gosched", " ".join(review_project("P15", changes)))
        changes[s3] = ("", '// client.PutObject(x)\nvar sample = "runtime.Gosched()"')
        del changes["pkg/docker/client_test.go"]
        self.assertNotIn("PutObject", " ".join(review_project("P02", changes)))
        self.assertNotIn("Gosched", " ".join(review_project("P15", changes)))

    def test_forwarding_chain_crosses_files_but_not_packages(self):
        first = "func send(x int) error { return push(x) }"
        second = "func push(x int) error { return deliver(x) }"
        changes = {"a/send.go": ("", first), "a/push.go": ("", second)}
        self.assertIn("send → push → deliver", " ".join(review_project("P08", changes)))
        changes["b/push.go"] = changes.pop("a/push.go")
        self.assertEqual([], review_project("P08", changes))

    def test_skip_existing_adapters_literals_and_modified_arguments(self):
        wrapper = "func push(x int) error { return deliver(x) }"
        for caller in (
            "func send(x int) error { return push(x + 1) }",
            "func (q queue) Send(x int) error { return push(x) }",
            'const sample = "func send(x int) error { return push(x) }"',
        ):
            changes = {"a/wrapper.go": ("", wrapper), "a/caller.go": ("", caller)}
            self.assertEqual([], review_project("P08", changes))
        old = "func send(x int) error { return push(x) }"
        changes = {"a/wrapper.go": (old, old + "\n" + wrapper)}
        self.assertEqual([], review_project("P08", changes))
