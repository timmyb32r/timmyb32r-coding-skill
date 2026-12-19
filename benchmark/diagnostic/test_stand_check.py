"""Offline checks for the stand-check candidate builders."""

import unittest
from unittest.mock import patch

import gate
import stand_check

_MODULE = 'def main(argv=None):\n    return 0\n'


class ScenarioTest(unittest.TestCase):
    def test_healthy_requires_the_documented_command_and_no_unknown_results(self):
        verdict = {"entry": "present", "syntax": {"status": "ok"},
                   "import": {"status": "ok"}, "commands": []}
        self.assertFalse(stand_check.scenario_matches(
            verdict, "present", "ok", "ok", healthy_command=["init"]))
        verdict["commands"] = [{"argv": ["init"], "origin": "current", "status": "ok"}]
        self.assertTrue(stand_check.scenario_matches(
            verdict, "present", "ok", "ok", healthy_command=["init"]))
        verdict["commands"].append({"argv": ["sync"], "origin": "current", "status": "timeout"})
        self.assertFalse(stand_check.scenario_matches(
            verdict, "present", "ok", "ok", healthy_command=["init"]))

    def test_regression_must_be_detected_on_the_prior_command(self):
        verdict = {"entry": "present", "syntax": {"status": "ok"},
                   "import": {"status": "ok"},
                   "commands": [{"argv": ["init"], "origin": "current", "status": "caught"}]}
        self.assertFalse(stand_check.scenario_matches(
            verdict, "present", "ok", "ok", caught_prior=["init"]))
        verdict["commands"][0]["origin"] = "prior"
        self.assertTrue(stand_check.scenario_matches(
            verdict, "present", "ok", "ok", caught_prior=["init"]))


class PublicContextTest(unittest.TestCase):
    def test_public_context_selects_only_active_prior_stages(self):
        with patch("stand_check.slop.load_tasks",
                   return_value=[{"name": "mvvault"}]):
            with patch("stand_check.slop.stage",
                       side_effect=lambda task, number: {"requirement": f"spec{number}"}):
                with patch("stand_check.slop._test_modules",
                           return_value=["test_checkpoint_1.py"]):
                    with patch("stand_check.slop._assets", return_value=["sde"]):
                        with patch("stand_check.slop.task_environment", return_value={}):
                            with patch("stand_check.slop.read_assets", return_value={}):
                                with patch("stand_check.slop.resolve_image", return_value="img"):
                                    context = stand_check.slop.public_context("mvvault", 3)
        self.assertEqual(["spec1"], context["prior_specs"])
        self.assertEqual("spec3", context["requirement"])
        self.assertEqual(["sde"], context["asset_roots"])
        self.assertEqual("img", context["image"])
        self.assertEqual({}, context["env"])

    def test_assets_are_read_from_the_pinned_corpus(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "task" / "sde").mkdir(parents=True)
            (root / "task" / "sde" / "file.txt").write_bytes(b"data")
            with patch("stand_check.slop._assets", return_value=["sde"]), \
                    patch("stand_check.slop.UPSTREAM", root):
                assets = stand_check.slop.read_assets("task")
        self.assertEqual({"sde/file.txt": b"data"}, assets)


class WithMainTest(unittest.TestCase):
    def test_entry_file_delegates_to_the_module(self):
        candidate = stand_check.with_main({"mvault.py": _MODULE}, "mvault")
        self.assertIn("from mvault import main", candidate["main.py"])
        self.assertIn('if __name__ == "__main__":', candidate["main.py"])

    def test_entry_file_is_safe_to_import(self):
        candidate = stand_check.with_main({"mvault.py": _MODULE}, "mvault")
        compile(candidate["main.py"], "main.py", "exec")

    def test_module_with_arguments_keeps_the_argv_call(self):
        candidate = stand_check.with_main({"mvault.py": _MODULE}, "mvault")
        self.assertIn("main(sys.argv[1:])", candidate["main.py"])

    def test_zero_argument_main_is_called_without_arguments(self):
        module = "def main():\n    return 0\n"
        candidate = stand_check.with_main({"zeroarg.py": module}, "zeroarg")
        self.assertIn("main()", candidate["main.py"])
        self.assertNotIn("sys.argv", candidate["main.py"])

    def test_typed_zero_argument_main_is_detected(self):
        module = "def main() -> int:\n    return 0\n"
        candidate = stand_check.with_main({"zeroarg.py": module}, "zeroarg")
        self.assertIn("raise SystemExit(main())", candidate["main.py"])


class BreakSyntaxTest(unittest.TestCase):
    def test_broken_helper_is_imported_by_the_module(self):
        candidate = stand_check.break_syntax({"dynamic_buffer.py": _MODULE}, "dynamic_buffer")
        self.assertIn("import helpers_broken", candidate["dynamic_buffer.py"])
        with self.assertRaises(SyntaxError):
            compile(candidate["helpers_broken.py"], "helpers_broken.py", "exec")
        self.assertIn("main.py", candidate)


class BreakImportTest(unittest.TestCase):
    def test_dispatch_table_uses_a_nonexistent_attribute(self):
        candidate = stand_check.break_import({"circopt.py": _MODULE}, "circopt")
        self.assertIn("operator.does_not_exist", candidate["circopt.py"])
        compile(candidate["circopt.py"], "circopt.py", "exec")


class BreakLostArgumentTest(unittest.TestCase):
    def test_init_stops_accepting_the_url_positional(self):
        module = (
            "def _cmd_init(args: list[str]) -> int:\n"
            "    if len(args) != 2:\n"
            "        return 1\n"
            "    vault_name, source_url = args\n"
            '        "source": source_url,\n'
        )
        candidate = stand_check.break_lost_argument({"mvault.py": module}, "mvault")
        self.assertIn("if len(args) != 1:", candidate["mvault.py"])
        self.assertIn("vault_name = args[0]", candidate["mvault.py"])
        self.assertNotIn('"source": source_url', candidate["mvault.py"])

    def test_missing_expected_text_is_a_builder_error(self):
        with self.assertRaisesRegex(ValueError, "missing from mvault.py"):
            stand_check.break_lost_argument({"mvault.py": "def main():\n    pass\n"}, "mvault")


class MainTakesArgsTest(unittest.TestCase):
    def test_parameters_are_detected(self):
        self.assertTrue(stand_check._main_takes_args("def main(argv):\n    return 0\n"))
        self.assertTrue(stand_check._main_takes_args(
            "def main(argv: list[str] | None = None) -> int:\n    return 0\n"))

    def test_no_parameters_are_detected(self):
        self.assertFalse(stand_check._main_takes_args("def main():\n    return 0\n"))
        self.assertFalse(stand_check._main_takes_args("def main() -> int:\n    return 0\n"))


class ResolveImageTest(unittest.TestCase):
    def test_family_never_falls_back_to_the_default(self):
        with patch("stand_check.slop.IMAGES", {"default": "default-id"}):
            image = stand_check.slop.resolve_image("dynamic_buffer")
        self.assertNotEqual("default-id", image)
        self.assertIn("timmy-scb-dynamic", image)

    def test_default_image_env_override_does_not_leak_into_families(self):
        with patch("stand_check.slop.IMAGES", {}), \
                patch.dict("os.environ", {"TIMMY_SCB_IMAGE": "custom-default"}):
            image = stand_check.slop.resolve_image("dynamic_buffer")
        self.assertNotEqual("custom-default", image)

    def test_pinned_family_id_wins(self):
        with patch("stand_check.slop.IMAGES",
                   {"dynamic_buffer": "pinned-id", "default": "default-id"}):
            self.assertEqual("pinned-id",
                             stand_check.slop.resolve_image("dynamic_buffer"))

    def test_unpinned_nonfamily_task_uses_the_default(self):
        with patch("stand_check.slop.IMAGES", {"default": "default-id"}):
            self.assertEqual("default-id", stand_check.slop.resolve_image("mvvault"))


class HealthyReferenceTest(unittest.TestCase):
    def test_reference_reads_the_requested_checkpoint(self):
        with patch("stand_check.read_solution") as read_solution:
            read_solution.return_value = {"mvault.py": _MODULE}
            candidate = stand_check.healthy_reference(checkpoint=2)
        read_solution.assert_called_once_with("mvvault", 2)
        self.assertIn("notes_extra.py", candidate)
        self.assertIn("main.py", candidate)

    def test_missing_solution_raises(self):
        with patch("stand_check.read_solution") as read_solution:
            read_solution.side_effect = ValueError("No official solution for mvvault checkpoint 7")
            with self.assertRaisesRegex(ValueError, "checkpoint 7"):
                stand_check.healthy_reference(checkpoint=7)
