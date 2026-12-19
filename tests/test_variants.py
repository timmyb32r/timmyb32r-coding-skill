"""Model deltas preserve the common source and produce installable skills."""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "tools/build.py"))
VARIANTS = runpy.run_path(str(ROOT / "tools/variants.py"))


class VariantTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        shutil.copytree(ROOT / "skills", self.root / "skills")
        shutil.copytree(ROOT / "tools", self.root / "tools", ignore=shutil.ignore_patterns("models"))
        models = self.root / "tools/models"
        models.mkdir()
        (models / "deepseek.toml").write_text('[meta]\nclient = "claude-code"\n')
        self.topics, self.cards, self.generated, _ = BUILD["from_source"](self.root, check_code=False)
        self.generated.update(BUILD["index_profile"](self.root, self.topics, self.cards))

    def render(self):
        return VARIANTS["render_variants"](
            self.root, self.topics, self.cards, self.generated,
            BUILD["indexes"](self.topics, self.cards),
            from_source=BUILD["from_source"], index_profile=BUILD["index_profile"],
            check_links=BUILD["check_links"], check_format=BUILD["check_format"],
        )

    def test_empty_variant_matches_default(self):
        files = self.render()
        for path, text in files.items():
            if path.name != "client.txt":
                original = self.root / "skills" / path.relative_to(self.root / "variants/deepseek/skills")
                self.assertEqual(text, original.read_text())
        self.assertEqual(files[self.root / "variants/deepseek/client.txt"], "claude-code\n")

    def test_two_models_do_not_accumulate_index_entries(self):
        (self.root / "tools/models/second.toml").write_text('[meta]\nclient="codex"\n')
        files = self.render()
        entry = "skills/timmy-code-style/SKILL.md"
        self.assertEqual(
            files[self.root / "variants/deepseek" / entry],
            files[self.root / "variants/second" / entry],
        )

    def test_stale_variant_file_rejected(self):
        extra = self.root / "variants/deepseek/skills/timmy-posd/stale.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("obsolete")
        with self.assertRaisesRegex(ValueError, "stale variant file"):
            self.render()

    def test_rule_core_and_value_deltas_jointly_preserve_other_content(self):
        records = tomllib.loads((self.root / "tools/rules.toml").read_text())
        original = records["D08"]["A"]
        entry = self.root / "skills/timmy-code-style/SKILL.md"
        prefix, core, _ = VARIANTS["core_section"]("code-style", entry.read_text())
        values = self.generated[entry].split(VARIANTS["INDEX_START"] + "\n", 1)[1].split("\nRule index.", 1)[0]
        changed_core = core.replace("Учти задачу", "Учитывай задачу")
        changed_values = values.replace("Сквозная корректность.", "Корректность всей цепочки.", 1)
        self.assertNotEqual(core, changed_core)
        self.assertNotEqual(values, changed_values)
        delta = "[meta]\nclient = \"claude-code\"\n"
        for section, old, field, new in (
            ("rules.D08", original, "A", original+" Проверка варианта."),
            ("core.code-style", core, "text", changed_core),
            ("values", values, "text", changed_values),
        ):
            delta += f"\n[{section}]\nbase = {json.dumps(VARIANTS['fingerprint'](old))}\n{field} = {json.dumps(new, ensure_ascii=False)}\n"
        (self.root / "tools/models/deepseek.toml").write_text(delta)
        result = self.render()
        variant_entry = result[self.root / "variants/deepseek/skills/timmy-code-style/SKILL.md"]
        self.assertTrue(variant_entry.startswith(prefix))
        self.assertIn(changed_core, variant_entry)
        self.assertIn(changed_values, variant_entry)
        rule_path = self.cards["D08"].page.relative_to(self.root / "skills")
        self.assertIn(original+" Проверка варианта.", result[self.root / "variants/deepseek/skills" / rule_path])
        self.assertNotIn("Проверка варианта.", self.cards["D08"].markdown)
        self.assertEqual(entry.read_text(), self.generated[entry])

    def test_stale_rule_delta_rejected(self):
        model = self.root / "tools/models/deepseek.toml"
        model.write_text('[meta]\nclient="claude-code"\n[rules.D08]\nbase="old"\nA="New instruction"\n')
        with self.assertRaisesRegex(ValueError, "stale base"):
            self.render()

    def test_variant_install_and_conflict(self):
        shutil.copyfile(ROOT / "install.sh", self.root / "install.sh")
        for path, text in self.render().items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        target = self.root / "project"
        target.mkdir()
        command = ["sh", str(self.root / "install.sh"), str(target), "deepseek"]
        subprocess.run(command, check=True, capture_output=True)
        for path in (self.root / "variants/deepseek/skills").rglob("*"):
            if path.is_file():
                self.assertEqual(path.read_bytes(), (target / ".claude/skills" / path.relative_to(self.root / "variants/deepseek/skills")).read_bytes())
        subprocess.run(command, check=True, capture_output=True)
        local = target / ".claude/skills/timmy-posd/SKILL.md"
        local.write_text("local customization")
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        self.assertEqual(local.read_text(), "local customization")
