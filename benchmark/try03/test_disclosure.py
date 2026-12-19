"""Offline checks for the Try 03 reading and writing stages."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run
import disclosure
import experiment
import model
import sources


class PreparePinTest(unittest.TestCase):
    def test_prepare_pins_the_series_before_any_model_call(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("sys.argv", ["run.py", str(root), "prepare"]), \
                    patch.dict("os.environ", {"TRY01_MAX_USED": "80"}), \
                    patch.object(run.model, "quota_managed", return_value=True), \
                    patch.object(run.quota, "weekly_usage", return_value=0), \
                    patch.object(run, "configure"), \
                    patch.object(run, "prepare", side_effect=lambda root: (_ for _ in ()).throw(
                        AssertionError("client.json missing")) if not (root / "client.json").is_file() else None):
                run.main()
            self.assertTrue((root / "client.json").is_file())


class OfflineCase(unittest.TestCase):
    def setUp(self):
        # The archived fixtures predate clients and belong to the Codex series.
        self.enterContext(patch.object(run.model, "CLIENT", "codex"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(sources, ENTRANTS=None, DIGESTS=None))
        run.configure()
        self.enterContext(patch("builtins.print"))
        self.caller = self.enterContext(patch.object(model, "isolated_call"))


class RoutingTests(OfflineCase):
    def test_rounds_require_cache_and_keep_separate_blind_ids(self):
        with self.assertRaises(ValueError):
            list(run.rounds(self.root))
        cache = self.root / "cache"
        cache.mkdir()
        groups = list(run.rounds(self.root))
        self.assertEqual([folder.name for folder, _ in groups], ["r1", "r2", "r3"])
        entrants = {"timmy", "short", "api", "clean", "matt", "ciembor", "vanilla"}
        expected = {(task, key) for task in "ABC" for key in entrants} | {("C", "fx")}
        aliases = set()
        for folder, items in groups:
            self.assertEqual((folder / "cache").resolve(), cache)
            self.assertCountEqual([(task, key) for task, key, _ in items], expected)
            aliases.update(alias for _, _, alias in items)
        self.assertEqual(len(aliases), 3 * len(expected))
        self.assertEqual(list(run.rounds(self.root)), groups)

    def test_control_and_reference_stages_partition_the_roster(self):
        experiment.pin_client(self.root)
        (self.root / "cache").mkdir()
        controls = {"short", "vanilla", "ciembor"}
        baseline, readers = [], []
        for folder, items in run.rounds(self.root):
            for task, key, alias in items:
                group = baseline if key in controls else readers
                group.append((folder, task, key, alias))
        self.enterContext(patch.dict("os.environ", TRY01_MAX_USED="90"))
        for stage, worker, expected in (
            ("control", run.control, baseline),
            ("select", disclosure.select, readers),
            ("first", disclosure.first, readers),
            ("handoff-control", run.handoff, [i for i in baseline if i[1] != "C"]),
            ("handoff", run.handoff, [i for i in baseline + readers if i[1] != "C"]),
        ):
            with (
                self.subTest(stage=stage),
                patch("sys.argv", ["run.py", str(self.root), stage]),
                patch.object(experiment, "parallel") as launch,
            ):
                run.main()
                items, actual_worker, _ = launch.call_args.args
                self.assertIs(actual_worker, worker)
                self.assertCountEqual(items, expected)

    def test_cached_handoff_is_rechecked_without_occupying_a_batch_slot(self):
        experiment.pin_client(self.root)
        (self.root / "cache").mkdir()
        folder, items = next(run.rounds(self.root))
        task, key, alias = items[0]
        cached = folder / "handoff" / f"{alias}.json"
        cached.parent.mkdir()
        cached.write_text("{}")
        with (
            patch.dict("os.environ", TRY01_MAX_USED="90"),
            patch("sys.argv", ["run.py", str(self.root), "handoff"]),
            patch.object(run, "handoff") as verify,
            patch.object(experiment, "parallel") as launch,
        ):
            run.main()
            verify.assert_called_once_with(folder, task, key, alias)
            pending, _, _ = launch.call_args.args
            self.assertEqual(len(pending), 41)
            self.assertNotIn((folder, task, key, alias), pending)

    def test_only_relevant_locked_documents_are_offered(self):
        self.assertEqual(
            disclosure.paths("api", "A"), ["skills/api-design/principles.md"]
        )
        self.assertEqual(
            disclosure.paths("clean", "A"), ["skills/clean-code/principles.md"]
        )
        for task in "ABC":
            paths = disclosure.paths("timmy", task)
            self.assertEqual(len(paths), len(set(paths)))
            rev = sources.ENTRANTS["timmy"][2]
            for path in paths:
                self.assertIn(f"{rev}/{path}", sources.DIGESTS)
            names = {Path(path).name for path in paths}
            self.assertEqual("p01.md" in names, task != "C")
            self.assertEqual("u01.md" in names, task != "C")
            self.assertEqual("og01.md" in names, task == "C")
            self.assertEqual(any(name.startswith("g") for name in names), task == "C")


RULES = "skills/timmy-code-style/references/rules/p01.md"
FIRST = "## P01. First rule\nFirst example\n\n### Detail\nLast line"
SECOND = "## P02. Second rule\nSecond example"
THIRD = "## P03. Unread rule\nHidden example"
DOCUMENT = f'# Index\n{FIRST}\n\n<a id="p02"></a>\n\n{SECOND}\n\n{THIRD}\n'


class DisclosureTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(disclosure, "PROFILES", {"python": [RULES]}))
        self.enterContext(
            patch.object(experiment, "requirement", return_value="Sort files")
        )
        self.args = (self.root, "A", "timmy", "blind")
        self.record = self.root / "disclosure/blind.json"
        _, _, rev, skill = sources.ENTRANTS["timmy"]
        self.cache = self.root / "cache"
        for path in [skill, *sources.EXTRA[:3]]:
            self.pin(rev, path, Path(path).stem)
        self.rules = self.pin(rev, RULES, DOCUMENT)

    def pin(self, rev, path, text):
        file = self.cache / rev / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        sources.DIGESTS[f"{rev}/{path}"] = hashlib.sha256(text.encode()).hexdigest()
        return file

    def respond(self, *answers):
        # Keep the engine's on-disk prompt verification, including on retries.
        replies = iter(answers)

        def reply(prompt, schema, timeout):
            answer = next(replies, None)
            if answer is None:
                self.fail("Unexpected model request")
            return {
                "answer": answer,
                "prompt_sha256": model.digest(prompt),
                "seconds": 1,
                "usage": {"output_tokens": 1},
            }

        self.caller.side_effect = reply

    def test_reader_and_writer_see_only_requested_sections_in_read_order(self):
        self.respond(
            {"read": ["P02", "P02"]},
            {"read": ["P01"]},
            {"implementation": "pass", "tests": "pass"},
        )
        disclosure.select(*self.args)
        self.assertEqual(list(json.loads(self.record.read_text())), ["P02", "P01"])
        disclosure.first(*self.args)
        selection, followup, writer = self.caller.call_args_list
        self.assertEqual(
            selection.args[1]["properties"]["read"]["items"]["enum"],
            ["P01", "P02", "P03"],
        )
        self.assertIn("P03: Unread rule", selection.args[0])
        self.assertNotIn("Second example", selection.args[0])
        self.assertIn(f"<read>{SECOND}</read>", followup.args[0])
        self.assertEqual(
            followup.args[1]["properties"]["read"]["items"]["enum"], ["P01", "P03"]
        )
        for reader in (selection, followup):
            self.assertNotIn("Hidden example", reader.args[0])
            self.assertNotIn("First example", reader.args[0])
        base = experiment.code_prompt(self.cache, "A", "timmy")
        expected = base.replace("</guidance>", f"\n{SECOND}\n\n{FIRST}\n</guidance>")
        self.assertEqual(writer.args[0], expected)
        disclosure.select(*self.args)
        disclosure.first(*self.args)
        self.assertEqual(self.caller.call_count, 3)

    def test_empty_selection_preserves_the_control_prompt(self):
        answer = {"implementation": "pass", "tests": "pass"}
        self.respond(answer, {"read": []}, answer)
        run.control(self.root, "A", "short", "baseline")
        disclosure.select(*self.args)
        disclosure.first(*self.args)
        control, _, writer = self.caller.call_args_list
        self.assertEqual(
            control.args[0], experiment.code_prompt(self.cache, "A", "timmy")
        )
        self.assertEqual(writer.args[0], control.args[0])

    def test_writer_gets_the_entire_selected_document_without_a_followup(self):
        _, _, rev, skill = sources.ENTRANTS["api"]
        principles = "skills/api-design/principles.md"
        text = "# Principles\nFull paragraph.\n## Examples\nFull example."
        self.pin(rev, skill, "API guide")
        self.pin(rev, principles, text)
        self.respond({"read": ["principles.md"]}, {"implementation": "", "tests": ""})
        disclosure.select(self.root, "A", "api", "api-reader")
        disclosure.first(self.root, "A", "api", "api-reader")
        reader, writer = self.caller.call_args_list
        self.assertIn("principles.md: Principles", reader.args[0])
        self.assertNotIn("Full paragraph.", reader.args[0])
        self.assertIn(f"<guidance>\nAPI guide\n\n{text}\n</guidance>", writer.args[0])

    def test_followup_cannot_request_a_reference_outside_its_menu(self):
        self.respond({"read": ["P02"]}, {"read": ["P02"]})
        with self.assertRaises(ValueError):
            disclosure.select(*self.args)
        self.assertFalse(self.record.exists())

    def test_writer_rechecks_sources_and_selection_before_generation(self):
        self.respond({"read": ["P02"]}, {"read": ["P01"]})
        disclosure.select(*self.args)
        original = json.loads(self.record.read_text())
        self.rules.write_text(DOCUMENT.replace("Hidden example", "Changed"))
        with self.assertRaises(ValueError):
            disclosure.first(*self.args)
        self.rules.write_text(DOCUMENT)

        for changed in (
            dict(reversed(original.items())),
            {},
            {**original, "P01": {**original["P01"], "sha256": "0" * 64}},
            {**original, "P01": {**original["P01"], "path": "other.md"}},
        ):
            with self.subTest(changed=changed):
                self.record.write_text(json.dumps(changed))
                with self.assertRaises(ValueError):
                    disclosure.first(*self.args)
                with self.assertRaises(ValueError):
                    disclosure.select(*self.args)
                self.assertEqual(
                    list(json.loads(self.record.read_text()).items()),
                    list(changed.items()),
                )
        self.record.write_text(json.dumps(original))
        self.respond({"implementation": "", "tests": ""})
        disclosure.first(*self.args)
        self.assertTrue((self.root / "first/blind.json").is_file())
