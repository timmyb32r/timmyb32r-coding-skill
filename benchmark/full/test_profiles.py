"""Profile setup is offline in tests. No model, hooks or fetched commands run."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from benchmark.full import profiles


def _skill(name):
    return f"---\nname: {name}\ndescription: Check {name}\n---\n\n# {name}\n"


_FILES = {
    "api": ("oribarilan/97", {
        "skills/api-design/SKILL.md": _skill("api-design"),
        "skills/api-design/principles.md": "API principles\r\n",
    }),
    "matt": ("mattpocock/skills", {
        "skills/engineering/codebase-design/SKILL.md": _skill("codebase-design"),
        "skills/engineering/codebase-design/DEEPENING.md": "Deepening",
        "skills/engineering/codebase-design/DESIGN-IT-TWICE.md": "Alternatives",
    }),
    "ecc": ("affaan-m/ECC", {
        "agents/architect.md": _skill("architect") + "Compare alternatives.",
        "skills/tdd-workflow/SKILL.md": _skill("tdd-workflow"),
        "skills/verification-loop/SKILL.md": _skill("verification-loop"),
        ".codex/agents/reviewer.toml": (
            'model = "other"\nmodel_reasoning_effort = "high"\nsandbox_mode = "read-only"\n'
            'developer_instructions = "Find regressions."\n'
        ),
        "hooks/codex-hooks.json": '{"hooks":{"SessionStart":[{"command":"node startup.js"}]}}',
        ".mcp.json": '{"mcpServers":{"chrome-devtools":{"command":"npx"}}}',
    }),
}


def _files(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root = self.base / "profiles"
        self.revisions = {"oribarilan/97": "a" * 40, "mattpocock/skills": "b" * 40, "affaan-m/ECC": "c" * 40}
        self.sources = {repo: files.copy() for repo, files in _FILES.values()}
        self.heads, self.urls = [], []
        transport = "benchmark.full.profiles_github."
        git = patch(transport + "subprocess.check_output", side_effect=self._head)
        http = patch(transport + "build_opener", return_value=self)
        self.addCleanup(git.stop)
        self.addCleanup(http.stop)
        git.start()
        http.start()

    def _head(self, command, **kwargs):
        self.assertEqual(command[-1], "HEAD")
        self.assertIn("ls-remote", command)
        repo = command[-2].removeprefix("https://github.com/").removesuffix(".git")
        self.heads.append(repo)
        return f"{self.revisions[repo]}\tHEAD\n".encode()

    def open(self, url, timeout):
        self.urls.append(url)
        for repo, files in self.sources.items():
            prefix = f"https://raw.githubusercontent.com/{repo}/{self.revisions[repo]}/"
            if url.startswith(prefix):
                data = files[url.removeprefix(prefix)].encode()
                response = io.BytesIO(data)
                response.length = len(data)
                return response
        self.fail(f"Unpinned source: {url}")

    def _home(self, arm):
        home = self.base / f"home-{arm}"
        (home / ".codex").mkdir(parents=True)
        return home

    def test_one_revision_per_repository_and_offline_reuse(self):
        manifest = profiles.freeze(self.root)
        self.assertEqual(set(manifest), {"timmy", "vanilla", "ousterhout", "api", "matt", "ecc"})
        self.assertCountEqual(self.heads, self.revisions.keys())
        self.assertCountEqual(self.urls, [
            f"https://raw.githubusercontent.com/{repo}/{self.revisions[repo]}/{path}"
            for repo, files in self.sources.items() for path in files
        ])
        for arm, (repo, files) in _FILES.items():
            self.assertEqual(manifest[arm]["revision"], self.revisions[repo])
            self.assertEqual(_files(self.root / arm), {path: text.encode() for path, text in files.items()})

        self.revisions["oribarilan/97"] = "d" * 40
        self.sources["oribarilan/97"]["skills/api-design/principles.md"] = "New edition"
        self.heads.clear()
        self.urls.clear()
        self.assertEqual(profiles.freeze(self.root), manifest)
        for arm, profile in manifest.items():
            hashes = {path: hashlib.sha256(data).hexdigest() for path, data in _files(self.root / arm).items()}
            fields = {key: value for key, value in profile.items() if key != "sha256"}
            canonical = json.dumps(dict(arm=arm, profile=fields, files=hashes), ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":"))
            self.assertEqual(profile["sha256"], hashlib.sha256(canonical.encode()).hexdigest())
            home = self._home(arm)
            instructions = profiles.install(arm, self.root / arm, home)
            self.assertEqual(instructions, profile["developer_instructions"])
            expected = {}
            if arm in _FILES:
                expected = {f".agents/{path}": text.encode() for path, text in _FILES[arm][1].items()
                            if path.startswith("skills/")}
            if arm == "ecc":
                role = home / ".codex/agents/reviewer.toml"
                expected[".codex/agents/reviewer.toml"] = role.read_bytes()
            self.assertEqual(_files(home), expected)
        self.assertEqual((self.heads, self.urls), ([], []))
        new = profiles.freeze(self.base / "next")
        self.assertEqual(new["api"]["revision"], "d" * 40)
        self.assertNotEqual(new["api"]["sha256"], manifest["api"]["sha256"])
        for arm in manifest.keys() - {"api"}:
            self.assertEqual(manifest[arm], new[arm])

    def test_local_profiles_match_current_installation_and_cs190_text(self):
        manifest = profiles.freeze(self.root)
        local = profiles.ROOT
        runtime = {f"integrations/codex/{name}" for name in (
            "install_gate.py", "review_hook.py", "timmy_gate.py", "gate_mcp.py", "hooks.json",
            "timmy_architect.toml", "timmy_tester.toml", "timmy_reviewer.toml",
        )}
        runtime.update(path.relative_to(local).as_posix() for path in (local / "integrations/codex/gate").glob("*.py"))
        expected = {name: (local / name).read_bytes() for name in runtime | {"install.sh"}}
        expected.update({f"skills/{name}": data for name, data in _files(local / "skills").items()})
        self.assertEqual(_files(self.root / "timmy"), expected)
        cs190 = json.loads((local / "benchmark/try08/scores.json").read_text())["ousterhout"]
        self.assertEqual(manifest["ousterhout"]["developer_instructions"], cs190)
        self.assertEqual(manifest["ousterhout"]["revision"], hashlib.sha256(cs190.encode()).hexdigest())
        self.assertEqual(manifest["timmy"]["developer_instructions"], "")
        self.assertEqual(manifest["vanilla"]["developer_instructions"], "")
        self.assertEqual(_files(self.root / "vanilla"), {})

    def test_frozen_timmy_instructions_cover_contract_and_repeat_before_review(self):
        files, _ = profiles._load("timmy", self.root)
        skill = files["skills/timmy-code-style/SKILL.md"].split("## Index")[0]
        self.assertLess(skill.index("До регистрации требований"), skill.index("До правки начни"))
        self.assertIn("Отдели допущения", skill)
        self.assertIn("проверь у получателя", skill)
        self.assertIn("одно преобразование результата", skill)
        review = files["skills/timmy-code-style/references/review.md"]
        self.assertIn("Сгруппируй подтверждённые дефекты", review)
        self.assertIn("Гипотезу оставь вопросом", review)
        self.assertIn("финальную пару", review)

    def test_timmy_handoff_uses_hashes_of_the_installed_skills(self):
        from benchmark.full import runtime

        profiles.freeze(self.root)
        frozen = self.root / "timmy"
        home = self._home("timmy")
        installed = home / ".agents/skills"
        expected = []
        for name in ("timmy-code-style", "timmy-posd"):
            path = Path(name) / "SKILL.md"
            content = (frozen / "skills" / path).read_bytes()
            (installed / path).parent.mkdir(parents=True)
            (installed / path).write_bytes(content)
            expected.append(f"using {name} sha256={hashlib.sha256(content).hexdigest()[:12]}")
        self.assertEqual(runtime._skill_hashes(frozen, home).splitlines(), expected)
        (installed / path).write_bytes(b"modified")
        with self.assertRaises(ValueError):
            runtime._skill_hashes(frozen, home)

    def test_native_ecc_checks_and_reviewer_use_the_shared_model(self):
        profile = profiles.freeze(self.root)["ecc"]
        home = self._home("ecc")
        instructions = profiles.install("ecc", self.root / "ecc", home)
        for term in ("Compare alternatives.", "$tdd-workflow", "$verification-loop", "reviewer"):
            self.assertIn(term, instructions)
        self.assertEqual(profile["integrations"], {"SessionStart": False, "chrome-devtools": False})
        config = tomllib.loads(profile["config"])
        role = home / ".codex" / config["agents"]["reviewer"]["config_file"]
        self.assertEqual(tomllib.loads(role.read_text()), {
            "model": "gpt-6.2-sol", "model_reasoning_effort": "medium", "sandbox_mode": "read-only",
            "developer_instructions": "Find regressions.",
        })

    def test_download_failure_publishes_nothing_and_a_retry_starts_fresh(self):
        bad = "skills/engineering/codebase-design/DESIGN-IT-TWICE.md"
        original = self.open

        def interrupted(url, timeout):
            if url.endswith(bad):
                raise TimeoutError("interrupted")
            return original(url, timeout)

        with patch.object(self, "open", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "DESIGN-IT-TWICE"):
                profiles.freeze(self.root)
        self.assertEqual(list(self.base.iterdir()), [])
        self.revisions["oribarilan/97"] = "d" * 40
        self.assertEqual(profiles.freeze(self.root)["api"]["revision"], "d" * 40)

    def test_ambiguous_revision_and_truncated_reference_are_rejected(self):
        self.revisions["oribarilan/97"] = "a" * 40 + "\tHEAD\n" + "b" * 40
        with self.assertRaisesRegex(ValueError, "GitHub HEAD"):
            profiles.freeze(self.root)
        self.assertEqual(self.urls, [])
        self.revisions["oribarilan/97"] = "a" * 40
        original = self.open

        def truncated(url, timeout):
            response = original(url, timeout)
            if url.endswith("principles.md"):
                response.length += 1
            return response

        with patch.object(self, "open", side_effect=truncated):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                profiles.freeze(self.root)
        self.assertFalse(self.root.exists())

    def test_malformed_or_active_sources_cannot_be_installed(self):
        reviewer = ".codex/agents/reviewer.toml"
        ecc = self.sources["affaan-m/ECC"]
        original = ecc[reviewer]
        for change in (original + '[mcp_servers.other]\ncommand = "node"\n',
                       original.replace("read-only", "workspace-write")):
            with self.subTest(change=change):
                ecc[reviewer] = change
                with self.assertRaisesRegex(ValueError, "reviewer"):
                    profiles.freeze(self.root)
                self.assertFalse(self.root.exists())
        ecc[reviewer] = original
        self.sources["oribarilan/97"]["skills/api-design/SKILL.md"] = _skill("different")
        with self.assertRaises(ValueError):
            profiles.freeze(self.root)
        self.assertFalse(self.root.exists())

    def test_changed_files_and_revisions_stop_reuse_and_install(self):
        profiles.freeze(self.root)
        home = self._home("api")
        reference = self.root / "api/skills/api-design/principles.md"
        original = reference.read_bytes()
        reference.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "Changed profile: api"):
            profiles.install("api", self.root / "api", home)
        with self.assertRaisesRegex(ValueError, "Changed profile: api"):
            profiles.freeze(self.root)

        self.assertEqual(_files(home), {})
        reference.write_bytes(original)
        path = self.root / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["api"]["revision"] = "d" * 40
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Changed profile: api"):
            profiles.freeze(self.root)

    def test_changed_timmy_installer_is_rejected_before_use(self):
        profiles.freeze(self.root)
        installer = self.root / "timmy/integrations/codex/install_gate.py"
        installer.write_text("raise AssertionError()")
        with self.assertRaisesRegex(ValueError, "Changed profile: timmy"):
            profiles.install("timmy", self.root / "timmy", self._home("timmy"))

    def test_conflicting_role_and_links_leave_the_private_home_unchanged(self):
        profiles.freeze(self.root)
        home = self._home("ecc")
        role = home / ".codex/agents/reviewer.toml"
        role.parent.mkdir()
        role.write_text("existing")
        with self.assertRaises(ValueError):
            profiles.install("ecc", self.root / "ecc", home)
        self.assertEqual(_files(home), {".codex/agents/reviewer.toml": b"existing"})
        external = self.base / "external"
        external.mkdir()
        (home / ".agents").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            profiles.install("api", self.root / "api", home)
        self.assertEqual(list(external.iterdir()), [])
