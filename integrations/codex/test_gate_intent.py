"""Exercise ordinary Codex requests through the same hook as Desktop."""

import json
import os
import sqlite3
import sys
import subprocess
import unittest
from contextlib import closing
from unittest.mock import patch

import test_hooks
import test_gate_mcp
from test_gate_desktop import patch_request
from gate.contracts import canonical
from gate.persistence import receipt
from review_hook import digest, request_recheck, review_status, update_session

INITIAL, FINAL = "[review]", "[final-review]"


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.hooks = test_hooks.HookTests()
        self.hooks.setUp()
        self.addCleanup(self.hooks.doCleanups)
        self.root = self.hooks.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.source = self.root / "app.py"
        self.source.write_text("value = 0\n")
        self.submit("Поищем варианты")

    def submit(self, prompt):
        self.hooks.root.update(cwd=str(self.root), turn_id=prompt)
        return self.hooks.send("UserPromptSubmit", prompt=prompt)

    def status(self):
        return review_status(self.hooks.directory, digest(self.hooks.root["session_id"]))

    def shell(self, command, name):
        call = dict(tool_name="Bash", tool_use_id=name, tool_input={"command": command})
        before = self.hooks.send("PreToolUse", **call)
        result = subprocess.run(command, cwd=self.root, shell=True, capture_output=True, check=True)
        after = self.hooks.send("PostToolUse", **call, tool_response={"exit_code": result.returncode})
        return before, after

    def test_strict_patch_refusal_allows_a_corrected_patch_after_freeze(self):
        for fault in ("", "call", "turn", "owner"):
            with self.subTest(fault=fault):
                self.check_patch_refusal_at_stop(fault)

    def test_strict_patch_refusal_with_post_tool_use_allows_a_corrected_patch(self):
        self.check_patch_refusal_at_stop("", delivered=True)

    def check_patch_refusal_at_stop(self, fault, *, delivered=False):
        gate = test_gate_mcp.GateMcpTests()
        gate.setUp()
        self.addCleanup(gate.doCleanups)
        gate.bind_client()
        self.enterContext(patch.dict("os.environ", CODEX_HOME=str(gate.directory)))
        self.assertEqual(gate.invoke(gate.begin)["status"], "PASS")
        frozen = gate.invoke(dict(action="freeze", run=gate.run_id))
        self.assertEqual(frozen["status"], "PASS")
        request, path, refusal = patch_request(gate.directory, gate.event, "exec-inner", wrapped=True)
        self.assertEqual(gate.send("PreToolUse", **request), {})
        corrected = gate.call({"command": request["tool_input"]["command"].replace("missing", "old")}, "apply_patch")
        gate.denied(gate.send("PreToolUse", **corrected))
        if delivered:
            gate.send("PostToolUse", **request, tool_response={"status": "failed"})
            self.assertFalse(review_status(gate.directory, digest("test"))["busy"])
        refusal["ordinal"] += 1
        usage = dict(type="token_usage_record", ordinal=14, payload=dict(
            session_id="test", thread_id="test", turn_id="parent", root_turn_id="parent"))
        with path.open("a") as log:
            log.write(json.dumps(usage) + "\n")
            log.write(json.dumps(refusal) + "\n")
        self.assertEqual(gate.send("PreToolUse", **corrected), {})
        self.assertTrue(review_status(gate.directory, digest("test"))["busy"])
        (gate.root / "timmy_regressions.json").write_bytes(canonical(frozen["cases"]))
        gate.send("PostToolUse", **corrected, tool_response={"status": "completed"})
        self.assertFalse(review_status(gate.directory, digest("test"))["busy"])
        self.assertEqual(gate.invoke(dict(action="check", run=gate.run_id))["status"], "PASS")
        gate.approve_reviews(client=True)
        stop = gate.send("Stop")
        turn = gate.event["turn_id"]
        event = dict(agent="same-thread", parent=True, turn=turn, request=1,
                     marker=stop["systemMessage"].split(" ")[1],
                     operations=[(None, turn, request["tool_use_id"], "apply_patch"),
                                 (None, turn, corrected["tool_use_id"], "apply_patch")])
        if fault:
            owner = "other" if fault == "owner" else None
            event["operations"].append((owner, "other" if fault == "turn" else turn,
                                        "other" if fault == "call" else request["tool_use_id"], "apply_patch"))
            with self.assertRaisesRegex(ValueError, "PreToolUse"):
                gate.client_event("stop", **event)
            self.assertEqual(receipt(gate.directory, gate.root, gate.run_id)["status"], "BLOCKED")
            return
        gate.client_event("stop", **event)
        self.assertEqual(receipt(gate.directory, gate.root, gate.run_id)["status"], "PASS")

    def test_reads_and_planning_need_no_review(self):
        with closing(sqlite3.connect(self.root / "db")) as db:
            db.execute("create table items(id)")
        for command in ("python3 -B -c 'from pathlib import Path; print(Path(\"app.py\").read_text())'",
                        "sqlite3 -readonly db 'select count(*) from items'"):
            with self.subTest(command=command):
                self.assertEqual(self.shell(command, "read-" + command.split()[0]), ({}, {}))
                self.assertEqual(self.hooks.send("Stop", last_assistant_message="Пока только план."), {})
        self.submit("Что означает [code]?")
        self.assertEqual(self.hooks.send("PostToolUse", tool_name="update_plan"), {})
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Обсудим [spec] позже."), {})

    def test_same_tool_can_write_even_when_prompt_says_read_only(self):
        self.submit("[no-changes]\nПосмотри")
        command = "python3 -B -c 'from pathlib import Path; Path(\"app.py\").write_text(\"value = 1\")'"
        self.shell(command, "write")
        self.assertEqual(self.source.read_text(), "value = 1")
        self.hooks.assert_blocked()
        self.hooks.complete_pair(INITIAL)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_uncertain_shell_never_exempts_an_edit(self):
        for fault in ("no_id", "no_exit", "wrong_call", "different_command", "different_cwd", "running"):
            with self.subTest(fault=fault):
                self.submit(fault)
                call = dict(tool_name="Bash", tool_use_id=fault, tool_input={"command": "python3 -B -c 'print(1)'"})
                if fault == "no_id":
                    del call["tool_use_id"]
                self.hooks.send("PreToolUse", **call)
                result = {"exit_code": 0}
                if fault == "no_exit":
                    result = {"stdout": "partial"}
                elif fault == "wrong_call":
                    call["tool_use_id"] = "other"
                elif fault == "different_command":
                    call["tool_input"] = {"command": "python3 -B -c 'print(2)'"}
                elif fault == "different_cwd":
                    call["cwd"] = str(self.root.parent)
                elif fault == "running":
                    result["session_id"] = 42
                self.hooks.send("PostToolUse", **call, tool_response=result)
                self.hooks.assert_blocked()
                self.hooks.root["session_id"] += "x"

    def test_desktop_shell_wrapper_checks_the_same_project(self):
        call = dict(tool_name="functions.exec_command", tool_use_id="query",
                    tool_input={"cmd": "/bin/zsh -lc 'python3 -B -c \"print(1)\"'", "workdir": "."})
        self.assertEqual(self.hooks.send("PreToolUse", **call), {})
        self.assertEqual(self.hooks.send("PostToolUse", **call, tool_response={"exitCode": 0}), {})
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_progress_during_marked_retry_requires_started_identity_but_not_its_vote(self):
        role = test_hooks.ROLES[0]
        for identified in (False, True):
            for start_first in (False, True):
                with self.subTest(identified=identified, start_first=start_first):
                    self.hooks.root["session_id"] = f"retry-{identified}-{start_first}"
                    self.submit("Проверить правку")
                    self.hooks.failed_launch(role, INITIAL)
                    agent = self.hooks.new_agent(role)
                    marker = self.hooks.retry_marker(role, INITIAL)
                    call = self.hooks.pending_launch(role, INITIAL, identified=identified, marker=marker)
                    if start_first:
                        self.hooks.send("SubagentStart", **agent)
                    self.hooks.send("PostToolUse", **call, tool_response=agent)
                    if not start_first:
                        self.hooks.send("SubagentStart", **agent)
                    self.submit("Сколько осталось?")
                    self.assertEqual(self.hooks.send("Stop", last_assistant_message="Жду ревью."), {})
                    self.assertEqual(self.status()["initial"], 0)
                    self.hooks.finish("CHANGES\n" + marker, **agent)
                    self.assertEqual(self.status()["rejected_rounds"], 1)
                    self.assertEqual(self.status()["initial"], 0)

    def test_unstarted_retry_cannot_be_treated_as_a_known_reader(self):
        role = test_hooks.ROLES[0]
        self.hooks.failed_launch(role, INITIAL)
        agent = self.hooks.new_agent(role)
        self.hooks.retry(role, INITIAL, origin=agent)
        self.submit("Сколько осталось?")
        self.hooks.assert_blocked()

    def test_progress_during_previous_review_is_a_question(self):
        first, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish("CHANGES", **first)
        self.submit("Как продвигается ревью?")
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Жду второй ответ."), {})
        self.hooks.finish("CHANGES", **peer)
        self.assertEqual(self.status()["rejected_rounds"], 1)

    def test_late_changes_belong_to_the_unfinished_task_once(self):
        for number, first_verdict in enumerate(("PASS", "CHANGES"), 1):
            first, peer = self.hooks.launch_pair(INITIAL)
            self.hooks.finish(first_verdict, **first)
            self.submit("Сколько осталось?")
            self.assertEqual(self.hooks.send("Stop"), {})
            self.hooks.finish("CHANGES", **peer)
            self.assertEqual(self.status()["rejected_rounds"], number)
        first, peer = self.hooks.launch_pair(INITIAL)
        self.submit("Ещё один вопрос")
        self.hooks.finish("CHANGES", **peer)
        self.hooks.finish("CHANGES", **first)
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.assertEqual(self.status()["initial"], 0)

    def test_exhaustion_does_not_block_questions_or_approve_edits(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.assert_closed("Автоповторы остановлены")
        self.submit("Сколько осталось?")
        self.assertEqual(self.hooks.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"}), {})
        self.assertEqual(self.hooks.send("Stop"), {})
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.submit("Продолжай")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        self.assertNotEqual(self.status()["completion"], "PASS")
        self.submit("Другая задача")
        self.hooks.launch(self.hooks.new_agent(test_hooks.ROLES[0]), task_name="review_new_task", fork_turns="none")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.hooks.assert_blocked()

    def test_explicit_recheck_keeps_count_and_needs_both_pairs(self):
        home = self.hooks.directory / "home"
        self.hooks.directory = home / ".cache" / "timmy-review"
        self.hooks.directory.mkdir(parents=True, mode=0o700)
        self.submit("Запусти ревью")
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.assert_closed("Автоповторы остановлены")
        self.submit("Заверши ревью после исправления")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        subprocess.run([sys.executable, "-I", "-B", test_hooks.SCRIPT, "--recheck", self.hooks.root["session_id"]],
                       env={**os.environ, "HOME": str(home)}, check=True, capture_output=True)
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.hooks.complete_pair(INITIAL, identified=True)
        self.assertEqual(self.status()["stage"], FINAL)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(self.hooks.send("Stop"), {})
        self.assertEqual(self.status()["completion"], "PASS")

    def recheck(self):
        request_recheck(self.hooks.directory, digest(self.hooks.root["session_id"]))

    def test_timing_question_keeps_recheck_and_both_active_pairs(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.submit("Заверши ревью после исправления")
        self.recheck()
        self.submit("Сколько осталось времени?")
        self.assertNotEqual(self.status()["completion"], "BLOCKED")
        first = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(first)
        self.submit("сколько еще времени осталось")
        self.hooks.finish(**first)
        self.assertEqual(self.status()["initial"], 1)
        second = self.hooks.new_agent(test_hooks.ROLES[1])
        self.hooks.launch(second)
        self.hooks.finish(**second)
        self.assertEqual(self.status()["stage"], FINAL)
        pair = self.hooks.launch_pair(FINAL, identified=True)
        self.hooks.finish(**pair[0])
        self.submit("Сколько времени осталось до завершения?")
        self.assertEqual(self.status()["final"], 1)
        self.hooks.finish(**pair[1])
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.assertEqual(self.hooks.send("Stop"), {})
        self.assertEqual(self.status()["completion"], "PASS")

    def test_timing_question_does_not_extend_recheck_to_a_new_instruction(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.submit("Повтори ревью")
        self.recheck()
        self.submit("Сколько осталось времени? Измени код")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        self.submit("Сколько осталось времени?")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_interrupted_recheck_requires_explicit_request_before_resuming(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.submit("Повтори ревью")
        self.recheck()
        self.hooks.send("Interrupt")
        self.submit("Сколько осталось времени?")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        self.submit("Заверши прерванное ревью")
        self.recheck()
        first = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(first)
        self.submit("Заверши прерванное ревью")
        self.hooks.finish(**first)
        self.assertEqual(self.status()["initial"], 0)
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[1], INITIAL))
        self.recheck()
        with self.assertRaises(ValueError):
            self.recheck()
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.assertEqual(self.status()["rejected_rounds"], 4)
        self.submit("Заверши ревью")
        with self.assertRaises(ValueError):
            self.recheck()
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_recheck_requires_fresh_request_and_cannot_replace_a_known_check(self):
        for _ in range(2):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.complete_pair(INITIAL, "CHANGES\nMissing row\nreview-check: app.py | python3 -m unittest")
        with self.assertRaises(ValueError):
            self.recheck()
        self.submit("Заверши ревью")
        with self.assertRaises(ValueError):
            self.recheck()
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_explicit_recheck_is_single_use_and_never_waives_live_process(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.assert_closed("Автоповторы остановлены")
        self.submit("Повтори ревью")
        call = dict(tool_name="Bash", tool_use_id="background", tool_input={"command": "make test"})
        self.hooks.send("PreToolUse", **call)
        self.hooks.send("PostToolUse", **call, tool_response={"session_id": 42})
        self.recheck()
        self.assertIn("PostToolUse", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        poll = dict(tool_name="write_stdin", tool_use_id="poll", tool_input={"session_id": 42, "chars": ""})
        self.hooks.send("PreToolUse", **poll)
        self.hooks.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.submit("Продолжай")
        self.assertEqual(self.status()["rejected_rounds"], 4)
        with self.assertRaises(ValueError):
            self.recheck()
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_incomplete_fix_record_cannot_keep_a_finished_operation_open(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        call = dict(tool_name="Bash", tool_use_id="query", tool_input={"command": "make test"})
        self.hooks.send("PreToolUse", **call)

        def incomplete(session, store):
            session.fix.pending[digest("query")] = ["check", "version", {}, "rest"]

        update_session(self.hooks.directory, digest(self.hooks.root["session_id"]), incomplete)
        self.hooks.send("PostToolUse", **call, tool_response={"exit_code": 0})
        self.assertFalse(self.status()["busy"])
        self.assertEqual(self.status()["rejected_rounds"], 1)
        self.hooks.complete_pair(INITIAL)
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_verified_correction_in_large_project_and_linked_worktree(self):
        for linked, marked, use_make in ((False, True, False), (True, False, False), (False, True, True)):
            with self.subTest(linked=linked, use_make=use_make):
                self.hooks.root["session_id"] += "x"
                project = self.hooks.directory / self.hooks.root["session_id"]
                subprocess.run(["git", "init", "-q", project], check=True)
                package = project / "pkg"
                package.mkdir()
                source = package / "app.py"
                source.write_text("value = 0\n")
                (package / "test_app.py").write_text(
                    "import unittest\nfrom pkg import app\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_value(self): self.assertEqual(app.value, 1)\n")
                command = "python3 -B -m unittest pkg.test_app.App.test_value"
                if use_make:
                    (project / "Makefile").write_text(f"check:\n\t{command}\n")
                    command = "make check"
                for i in range(1000):
                    (project / str(i)).touch()
                subprocess.run(["git", "add", "."], cwd=project, check=True)
                if linked:
                    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=fixture@localhost",
                                    "commit", "-qm", "base"], cwd=project, check=True)
                    project = self.hooks.directory / "worktree"
                    subprocess.run(["git", "worktree", "add", "-q", "--detach", project],
                                   cwd=package.parent, check=True)
                self.root = project
                self.submit("Исправь значение")
                for _ in range(2):
                    self.hooks.complete_pair(INITIAL, "CHANGES")
                verdict = "CHANGES\nWrong value"
                if marked:
                    verdict += "\nreview-check: pkg/app.py | " + command
                self.hooks.complete_pair(INITIAL, verdict)
                self.submit("Исправь замечание")
                for code in (1, 0):
                    call = dict(tool_name="Bash", tool_use_id=f"check-{code}", tool_input={"command": command})
                    self.hooks.send("PreToolUse", **call)
                    result = subprocess.run(command.split(), cwd=project, capture_output=True)
                    self.assertEqual(result.returncode == 0, code == 0)
                    status = "failed" if code else "completed"
                    self.hooks.send("PostToolUse", **call, tool_response={"exit_code": result.returncode, "status": status})
                    if code:
                        edit = dict(tool_name="apply_patch", tool_use_id="fix", tool_input={
                            "command": "*** Begin Patch\n*** Update File: pkg/app.py\n@@\n-value = 0\n+value = 1\n*** End Patch"})
                        self.hooks.send("PreToolUse", **edit)
                        (project / "pkg/app.py").write_text("value = 1\n")
                        self.hooks.send("PostToolUse", **edit, tool_response={"status": "completed"})
                self.assertEqual(self.status()["rejected_rounds"], 3)
                self.assertNotEqual(self.status()["completion"], "BLOCKED")
                self.hooks.complete_pair(INITIAL)
                self.hooks.complete_pair(FINAL)
                self.assertEqual(self.hooks.send("Stop"), {})

    def test_external_review_check_uses_only_the_reviewed_git_project(self):
        for mode in ("linked", "absolute", "other-git", "wrong-project", "mixed", "missing-root", "ambiguous",
                     "spaces", "wrong-copy", "ambiguous-spaces", "wrong-absolute", "matching-absolute", "same-name"):
            with self.subTest(mode=mode):
                self.hooks.root["session_id"] += "x"
                project = self.hooks.directory.resolve() / self.hooks.root["session_id"]
                spaced = mode in ("spaces", "wrong-copy", "ambiguous-spaces", "wrong-absolute", "matching-absolute")
                if spaced:
                    project = project / "My Project"
                subprocess.run(["git", "init", "-q", project], check=True)
                source = project / "pkg" / "app.py"
                source.parent.mkdir()
                source.write_text("value = 0\n")
                (project / "test_app.py").write_text(
                    "import unittest\nfrom pkg import app\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_value(self): self.assertEqual(app.value, 1)\n")
                self.root = self.source.parent.resolve() if mode == "other-git" or spaced else self.hooks.directory
                self.submit("Задача")
                for _ in range(2):
                    self.hooks.complete_pair(INITIAL, "CHANGES")
                command = "python3 -B -m unittest test_app"
                finding = f"Wrong value in [app.py]({source}:1)"
                name = "pkg/app.py"
                if spaced:
                    local = self.root / name
                    local.parent.mkdir(exist_ok=True)
                    local.write_text(source.read_text())
                    (self.root / "test_app.py").write_text((project / "test_app.py").read_text())
                    finding = f"Wrong value in [app.py](<{source}:1>)"
                    if mode in ("wrong-copy", "wrong-absolute"):
                        project, source = self.root, local
                    if mode == "ambiguous-spaces":
                        finding += f" or [app.py]({local}:1)"
                    if mode in ("wrong-absolute", "matching-absolute"):
                        name = str(source)
                if mode == "absolute":
                    finding, name = "Wrong value", str(source)
                if mode == "ambiguous":
                    finding += f" or [app.py]({self.source.parent.resolve()}/pkg/app.py:1)"
                if mode == "mixed":
                    name = f"{source}, {self.source}"
                if mode == "missing-root":
                    finding = "Wrong value"
                if mode == "wrong-project":
                    finding = f"Wrong value in [app.py]({self.source}:1)"
                sources = [source]
                if mode == "same-name":
                    other = project / "app.py"
                    other.write_text("value = 0\n")
                    sources.append(other)
                    name = f"{source}, {other}"
                    (project / "test_app.py").write_text(
                        "import unittest, app\nfrom pkg import app as nested\n"
                        "class App(unittest.TestCase):\n"
                        "    def test_value(self): self.assertEqual((app.value, nested.value), (1, 1))\n")
                    (project / "Makefile").write_text(f"check:\n\t{command}\n")
                    command = "make check"
                self.hooks.complete_pair(INITIAL, f"CHANGES\n{finding}\nreview-check: {name} | {command}")
                self.submit("Исправь")
                for code in (2 if command == "make check" else 1, 0):
                    call = dict(tool_name="functions.exec_command", tool_use_id=f"check-{code}")
                    self.hooks.send("PreToolUse", **call, tool_input={"cmd": command, "workdir": str(project)})
                    result = subprocess.run(command.split(), cwd=project, capture_output=True)
                    self.assertEqual(result.returncode, code)
                    self.hooks.send("PostToolUse", **call, tool_response={"exitCode": code})
                    if code:
                        changes = "".join(f"*** Update File: {path}\n@@\n-value = 0\n+value = 1\n" for path in sources)
                        edit = dict(tool_name="apply_patch", tool_use_id="fix", tool_input={
                            "command": f"*** Begin Patch\n{changes}*** End Patch"})
                        self.hooks.send("PreToolUse", **edit)
                        for path in sources:
                            path.write_text("value = 1\n")
                        self.hooks.send("PostToolUse", **edit, tool_response={"status": "completed"})
                self.assertEqual(self.status()["rejected_rounds"], 3)
                if mode in ("linked", "absolute", "other-git", "spaces", "matching-absolute", "same-name"):
                    self.hooks.complete_pair(INITIAL)
                    self.hooks.complete_pair(FINAL)
                    self.assertEqual(self.hooks.send("Stop"), {})
                    self.assertEqual(self.status()["completion"], "PASS")
                else:
                    self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_named_regression_recovers_without_review_check(self):
        for fault in ("none", "external", "second", "wrong-test", "wrong-root", "unchanged",
                      "changed-test", "failed-edit", "known-check"):
            with self.subTest(fault=fault):
                self.hooks.root["session_id"] += "x"
                self.source.write_text("value = 0\n")
                test = self.root / "test_export.py"
                test.write_text("import unittest, app\nclass Export(unittest.TestCase):\n"
                                "    def test_row(self): self.assertEqual(app.value, 1)\n"
                                "    def test_other(self): pass\n")
                cwd = self.root.parent if fault == "external" else self.root
                self.hooks.root.update(cwd=str(cwd), turn_id="first")
                self.hooks.send("UserPromptSubmit", prompt="Задача")
                for _ in range(2):
                    self.hooks.complete_pair(INITIAL, "CHANGES")
                verdict = "CHANGES\nПотеря строки"
                if fault == "known-check":
                    verdict += "\nreview-check: app.py | python3 -m unittest test_other"
                self.hooks.complete_pair(INITIAL, verdict)
                self.hooks.assert_closed("Автоповторы остановлены")
                self.hooks.root["turn_id"] = "next"
                self.hooks.send("UserPromptSubmit", prompt="Исправь")
                command = "python3 -B -m unittest test_export.Export.test_row"
                if fault == "second":
                    test.write_text(test.read_text().replace("test_other(self): pass", "test_other(self): self.fail()"))
                    first = command.replace("test_row", "test_other")
                    call = dict(tool_name="Bash", tool_use_id="first-case", tool_input={"command": first})
                    self.hooks.send("PreToolUse", **call)
                    result = subprocess.run(first.split(), cwd=self.root, capture_output=True)
                    self.assertEqual(result.returncode, 1)
                    self.hooks.send("PostToolUse", **call, tool_response={"exit_code": result.returncode})
                for phase in ("before", "after"):
                    if phase == "after" and fault == "wrong-test":
                        command = command.replace("test_row", "test_other")
                    call = dict(tool_name="functions.exec_command", tool_use_id=phase)
                    cmd = f"/bin/zsh -lc '{command}'" if fault == "external" else command
                    self.hooks.send("PreToolUse", **call, tool_input={"cmd": cmd, "workdir": str(self.root)})
                    result = subprocess.run(command.split(), cwd=self.root, capture_output=True)
                    reply = {"cwd": str(self.root.parent)} if phase == "after" and fault == "wrong-root" else {}
                    status = "failed" if result.returncode else "completed"
                    response = {"exit_code": result.returncode, "status": status}
                    self.hooks.send("PostToolUse", **call, **reply,
                                    tool_response=json.dumps(response) if fault == "external" else response)
                    if phase == "before":
                        self.assertEqual(result.returncode, 1)
                        change = dict(tool_name="apply_patch", tool_use_id="fix", tool_input={
                            "command": "*** Begin Patch\n*** Update File: app.py\n@@\n-value = 0\n+value = 1\n*** End Patch"})
                        if fault == "external":
                            change["tool_input"]["command"] = change["tool_input"]["command"].replace(
                                "app.py", str(self.source))
                        self.hooks.send("PreToolUse", **change)
                        if fault != "unchanged":
                            self.source.write_text("value = 1\n")
                        if fault == "changed-test":
                            test.write_text(test.read_text() + "# changed\n")
                        outcome = "failed" if fault == "failed-edit" else "completed"
                        self.hooks.send("PostToolUse", **change, tool_response={"status": outcome})
                self.assertEqual(self.status()["rejected_rounds"], 3)
                if fault in ("none", "external", "second"):
                    self.hooks.complete_pair(INITIAL)
                    self.hooks.complete_pair(FINAL)
                    self.assertEqual(self.hooks.send("Stop"), {})
                else:
                    self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
                    if fault == "changed-test":
                        self.hooks.assert_closed("Автоповторы остановлены")
                        self.submit("Запусти повторное ревью")
                        self.recheck()
                        self.assertEqual(self.status()["rejected_rounds"], 3)
                        self.hooks.complete_pair(INITIAL)
                        self.hooks.assert_blocked()
                        self.hooks.complete_pair(FINAL)
                        self.assertEqual(self.hooks.send("Stop"), {})

    def test_desktop_unstructured_reply_needs_matching_command_history(self):
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.hooks.directory)))
        db = self.enterContext(closing(sqlite3.connect(self.hooks.directory / "thread_history_1.sqlite")))
        db.execute("CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json)")
        for fault in ("none", "partial", "make-check", "command", "cwd", "turn", "running", "missing", "edit", "file"):
            with self.subTest(fault=fault):
                self.hooks.root["session_id"] += "x"
                self.submit("Задача")
                self.source.write_text("value = 0\n")
                (self.root / "test_export.py").write_text("import unittest, app\nclass Export(unittest.TestCase):\n"
                                                          "    def test_row(self): self.assertEqual(app.value, 1)\n")
                command = "python3 -B -m unittest test_export.Export.test_row"
                for _ in range(2):
                    self.hooks.complete_pair(INITIAL, "CHANGES")
                verdict = "CHANGES"
                if fault == "make-check":
                    (self.root / "Makefile").write_text(f"check:\n\t{command}\n")
                    command = "make check"
                    verdict += "\nMissing row\nreview-check: app.py | make check"
                self.hooks.complete_pair(INITIAL, verdict)
                self.submit("Исправь")
                for code in (2 if fault == "make-check" else 1, 0):
                    call = dict(tool_name="Bash", tool_use_id=f"run-{code}", tool_input={"command": command})
                    self.hooks.send("PreToolUse", **call)
                    result = subprocess.run(command.split(), cwd=self.root, capture_output=True)
                    self.assertEqual(result.returncode, code)
                    item = dict(type="commandExecution", id=call["tool_use_id"], source="unifiedExecStartup",
                                cwd=str(self.root.resolve()), command=f"/bin/zsh -lc '{command}'",
                                status="failed" if code else "completed", exitCode=code)
                    turn = self.hooks.root["turn_id"]
                    if not code and fault == "command":
                        item["command"] = "make test"
                    if not code and fault == "cwd":
                        item["cwd"] = str(self.root.parent)
                    if not code and fault == "turn":
                        turn = "other"
                    if not code and fault == "running":
                        item["status"] = "inProgress"
                    if code or fault != "missing":
                        with db:
                            db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                                       (self.hooks.root["session_id"], turn, item["id"], item["type"], json.dumps(item)))
                    reply = {key: value for key, value in call.items() if key != "tool_input"} if fault == "partial" else call
                    self.hooks.send("PostToolUse", **reply, tool_response="output")
                    if code:
                        edit = dict(tool_name="apply_patch", tool_use_id="fix", tool_input={
                            "command": "*** Begin Patch\n*** Update File: app.py\n@@\n-value = 0\n+value = 1\n*** End Patch"})
                        self.hooks.send("PreToolUse", **edit)
                        self.source.write_text("value = 1\n")
                        change = dict(type="fileChange", id=edit["tool_use_id"],
                                      status="failed" if fault == "edit" else "completed",
                                      changes=[{"path": str(self.source.resolve()) if fault != "file" else "other.py",
                                                "kind": {"type": "update", "move_path": None}}])
                        with db:
                            db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                                       (self.hooks.root["session_id"], turn, change["id"], change["type"], json.dumps(change)))
                        self.hooks.send("PostToolUse", **edit, tool_response="output")
                if fault in ("none", "partial", "make-check"):
                    self.hooks.complete_pair(INITIAL)
                    self.hooks.complete_pair(FINAL)
                    self.assertEqual(self.hooks.send("Stop"), {})
                else:
                    self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))

    def test_desktop_fix_with_relative_workdir_and_partial_reply(self):
        for reply in ({}, {"cwd": str(self.root.parent)}, {"tool_input": {"cmd": "pytest"}}):
            with self.subTest(reply=reply):
                self.hooks.root["session_id"] += "x"
                self.submit("Исправь")
                self.check_desktop_fix(reply)

        for command, expected in (("make check", True), ("make test", False)):
            with self.subTest(command=command):
                self.hooks.root["session_id"] += "x"
                self.submit("Исправь")
                self.check_desktop_fix({}, command=command, failure=2, expected=expected)

    def check_desktop_fix(self, reply, *, command="python3 -B -m unittest test_export", failure=1, expected=True):
        self.source.write_text("value = 0\n")
        for _ in range(2):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.complete_pair(INITIAL, f"CHANGES\nMissing row\nreview-check: app.py | {command}")
        self.submit("Исправь выгрузку")
        for code in (failure, 0):
            call = dict(tool_name="functions.exec_command", tool_use_id=f"check-{code}")
            self.hooks.send("PreToolUse", **call, tool_input={"cmd": command, "workdir": "."})
            status = "failed" if code else "completed"
            self.hooks.send("PostToolUse", **call, **(reply if not code else {}),
                            tool_response={"status": status, "exitCode": code})
            if code:
                edit = dict(tool_name="apply_patch", tool_use_id="edit", tool_input={
                    "command": "*** Begin Patch\n*** Update File: app.py\n@@\n-value = 0\n+value = 1\n*** End Patch"})
                self.hooks.send("PreToolUse", **edit)
                self.source.write_text("value = 1\n")
                self.hooks.send("PostToolUse", **edit, tool_response={"status": "completed"})
        self.assertEqual(self.status()["rejected_rounds"], 3)
        if reply or not expected:
            self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        else:
            self.hooks.complete_pair(INITIAL)
            self.hooks.complete_pair(FINAL)
            self.assertEqual(self.hooks.send("Stop"), {})

    def test_new_task_marker_preserves_the_budget_boundary_on_retry(self):
        for _ in range(2):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        for role in test_hooks.ROLES:
            self.hooks.failed_launch(role, INITIAL)
        self.submit("Другая задача")
        first, second = test_hooks.ROLES
        denied = self.hooks.spawn(agent_type=first, message=INITIAL, fork_turns="none",
                                  task_name="review_new_task")
        reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(self.status()["rejected_rounds"], 2)
        name = reason.split("task_name=")[1].split(".")[0]
        self.assertTrue(name.startswith("review_new_retry_"))
        marker = "review-id: " + name.split("_")[-1]
        self.assertEqual(self.hooks.spawn(agent_type=first, message=INITIAL + "\n" + marker,
                                          fork_turns="none", task_name=name), {})
        self.assertEqual(self.status()["rejected_rounds"], 0)
        agent = self.hooks.new_agent(first)
        self.hooks.send("SubagentStart", **agent)
        self.hooks.finish("CHANGES\n" + marker, **agent)
        marker = self.hooks.retry(second, INITIAL)
        agent = self.hooks.new_agent(second)
        self.hooks.send("SubagentStart", **agent)
        self.hooks.finish("CHANGES\n" + marker, **agent)
        self.assertEqual(self.status()["rejected_rounds"], 1)
        self.assertNotEqual(self.status()["completion"], "BLOCKED")

    def test_new_task_prefix_cannot_reset_an_active_round(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.launch(self.hooks.new_agent(test_hooks.ROLES[0]), task_name="review_new_task", fork_turns="none")
        self.assertEqual(self.status()["rejected_rounds"], 1)
        self.hooks.assert_blocked()

    def test_known_tools_and_status_are_reads_outside_git(self):
        self.root = self.hooks.directory
        self.submit("Проверить состояние")
        for tool, args in (
                ("mcp__codex_apps__github_fetch_file", {"path": "app.py"}),
                ("mcp__codex_apps__github.fetch_file", {"path": "app.py"}),
                ("mcp__arcanum__arcanum_pr_data", {"pr_id": 42}),
                ("mcp__timmy__gate", {"action": "status", "run": "run"}),
                ("Bash", {"command": 'python3 -I -B "$HOME/.local/share/timmy-review/review_hook.py" --status session-a'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id,name FROM items LIMIT 10"'}),
                ("Bash", {"command": "sqlite3 -readonly -init /dev/null /data/items.db 'SELECT id FROM items LIMIT 10'"})):
            with self.subTest(tool=tool, args=args):
                for event in ("PreToolUse", "PostToolUse"):
                    self.assertEqual(self.hooks.send(event, tool_name=tool, tool_input=args), {})
                self.assertEqual(self.hooks.send("Stop"), {})

    def test_arcadia_never_uses_worktree_snapshots(self):
        self.root = self.hooks.directory / "arcadia"
        self.root.mkdir()
        self.submit("Посмотри")
        command = "python3 -B -c 'print(1)'"
        with patch("review_hook.Path.home", return_value=self.hooks.directory), \
                patch("review_hook.snapshot.fingerprint", return_value="snapshot") as fingerprint:
            self.shell(command, "read")
            fingerprint.assert_not_called()
        self.hooks.assert_blocked()

    def test_only_exact_read_tools_and_commands_bypass_review(self):
        self.root = self.hooks.directory
        for tool, args in (
                ("mcp__other__arcanum_pr_data", {"pr_id": 42}),
                ("functions.mcp__arcanum__arcanum_pr_data", {"pr_id": 42}),
                ("mcp__codex_apps__github_update_file", {"path": "app.py"}),
                ("mcp__timmy__gate", {"action": "check", "run": "run"}),
                ("Bash", {"command": 'python3 -I -B "$HOME/.local/share/timmy-review/review_hook.py" --status session-a >out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db ".shell touch out"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT writefile(1,2) FROM items"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" >out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10; DELETE FROM items"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" && touch out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" | tee out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10"\nrm out'})):
            with self.subTest(tool=tool, args=args):
                self.submit(str(args))
                self.hooks.send("PreToolUse", tool_name=tool, tool_input=args)
                self.hooks.assert_blocked()

    def test_chat_deliverable_requires_both_pairs(self):
        for marker in ("[spec]", "[code]"):
            with self.subTest(marker=marker):
                self.submit("Подготовь готовый документ")
                result = dict(last_assistant_message=marker + "\nГотовый результат")
                self.assertEqual(self.hooks.send("Stop", **result).get("decision"), "block")
                self.hooks.complete_pair(INITIAL)
                self.assertEqual(self.hooks.send("Stop", **result).get("decision"), "block")
                self.hooks.complete_pair(FINAL)
                self.assertEqual(self.hooks.send("Stop", **result), {})
                self.assertEqual(self.status()["completion"], "PASS")

    def test_explicit_review_and_question_during_edit(self):
        self.submit("Проведи ревью")
        self.hooks.complete_pair(INITIAL)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})
        self.submit("Исправь")
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.hooks.complete_pair(INITIAL)
        self.submit("Сколько осталось?")
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Остались проверки."), {})
        self.assertEqual(self.status()["initial"], 0)
        self.submit("Продолжай")
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.hooks.assert_blocked()

    def test_rejection_count_survives_verified_fix_and_followups(self):
        self.submit("Исправь")
        for version in (1, 2, 3):
            command = f"python3 -m unittest test_case_{version}"
            pair = self.hooks.launch_pair(INITIAL)
            for agent in pair:
                self.hooks.finish(f"CHANGES\nCase {version}\nreview-check: app.py | {command}", **agent)
            self.assertEqual(self.status()["rejected_rounds"], version)
            self.hooks.verified_fix(self.source, version, command)
            self.assertEqual(self.status()["rejected_rounds"], version)
            if version == 2:
                self.assertIn("минимальным решением", self.hooks.send("Stop")["reason"])
                self.hooks.send("Interrupt")
                self.submit("Сколько осталось?")
                self.assertEqual(self.hooks.send("Stop"), {})
                self.submit("Уточнение")
                self.assertEqual(self.hooks.send("Stop"), {})
                self.submit("Продолжай")
                self.assertEqual(self.status()["rejected_rounds"], 2)
        self.assertIn("Не расширяй", self.hooks.send("Stop")["reason"])
        self.assertNotEqual(self.status()["completion"], "PASS")
        self.assertIn("systemMessage", self.hooks.send("Stop", last_assistant_message="DISPUTED\nРиск потери строк."))

    def test_new_task_before_first_rejection_excludes_the_old_peer(self):
        first, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish(**first)
        self.submit("Другая задача")
        current = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(current, task_name="review_new_task", fork_turns="none")
        self.hooks.finish(**current)
        self.hooks.finish("CHANGES", **peer)
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.assertEqual(self.status()["initial"], 1)

    def test_fixes_after_questions_reset_only_the_stall_counter(self):
        for version in (1, 2):
            command = f"python3 -B -m unittest test_case_{version}"
            first, peer = self.hooks.launch_pair(INITIAL)
            self.hooks.finish(**first)
            if version == 2:
                self.submit("Сколько осталось?")
            self.hooks.finish(f"CHANGES\nCase {version}\nreview-check: app.py | {command}", **peer)
            self.submit("Продолжай")
            self.hooks.verified_fix(self.source, version, command, reminder=True)
            self.assertEqual(self.status()["rejected_rounds"], version)
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.assertNotEqual(self.status()["completion"], "BLOCKED")
        self.assertIn("Не расширяй", self.hooks.send("Stop")["reason"])

    def test_new_task_releases_budget_but_old_pair_cannot_judge_it(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        old, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish("CHANGES", **old)
        self.submit("Новая задача")
        self.assertEqual(self.status()["rejected_rounds"], 2)
        current = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(current, task_name="review_new_task", fork_turns="none")
        self.hooks.finish(**current)
        self.hooks.finish("CHANGES", **peer)
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(INITIAL)
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_other_project_starts_with_no_rejections(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.root = self.hooks.directory / "other"
        self.submit("В другом проекте")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.assertEqual(self.hooks.send("Stop"), {})
