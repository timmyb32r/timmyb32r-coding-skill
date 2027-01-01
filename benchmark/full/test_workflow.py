"""Replay a small two-stage comparison without a network or an account."""

from contextlib import contextmanager, ExitStack
from pathlib import Path
import subprocess
import signal
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from . import artifacts, author, catalog, evidence, judge, quota, records, report, run, runtime, workflow


def _send(operation):
    def submit(reserve):
        reserve()
        return operation()

    return submit


def _receipt(status):
    return {"result": {"status": status, "reason": "denied" if status == "BLOCKED" else ""},
            "usage": {"author": evidence.usage(1, {"input_tokens": 25, "output_tokens": 6}, 4)},
            "phases": [], "tester": [], "events": []}


class RunTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.output = records.current(self.root)
        self.task = dict(id="calendar", stages=2, suite="chain", family="holdout", language="python")
        self.plan = dict(tasks=[self.task], checkout={"source": "a"}, arms={"timmy": {"name": "Timmy", "sha256": "a"},
                                                  "vanilla": {"name": "Vanilla", "sha256": "b"}})
        self.stack.enter_context(patch.object(run, "_checkout", return_value=self.plan["checkout"]))
        self.stack.enter_context(patch.object(quota, "read_limits", return_value=[{"usedPercent": 1}]))
        self.budget = quota.Budget(None)
        self.stack.enter_context(patch.object(self.budget, "rejected"))
        self.inputs = []
        self.sessions = []
        self.grades = []

        def prepare(task, number, project):
            if number == 1:
                project.mkdir()
                (project / "api.py").write_text("initial")
            return dict(prompt=f"Update {number}", profile={"stage": number})

        @contextmanager
        def conversation(local, frozen, home, project, arm, participant, profile):
            self.sessions.append(arm)
            session = Mock()

            def submit(prompt, profile, *, before_send):
                before_send()
                number = profile["stage"]
                self.inputs.append((arm, number, (project / "api.py").read_text()))
                name = "timmy-code-style" if arm == "timmy" else arm
                (project / "api.py").write_text(f"{name}-{number}")
                status = "BLOCKED" if arm == "timmy" else "SUBMITTED"
                return _receipt(status)

            session.run.side_effect = submit
            yield session

        def grade(task, number, project, reference):
            self.grades.append((number, (project / "api.py").read_text()))
            return dict(passed=True, cases={"accept": True}, own=True, details={})

        self.stack.enter_context(patch.object(catalog, "prepare", prepare))
        self.stack.enter_context(patch.object(catalog, "image", return_value="offline"))
        self.stack.enter_context(patch.object(author, "conversation", conversation))
        self.grade = self.stack.enter_context(patch.object(catalog, "grade", side_effect=grade))
        self.original_judge = judge.assess
        self.judge = self.stack.enter_context(patch.object(judge, "assess", return_value={
            "design": {"score": 3, "reason": "call", "evidence": "api.py"},
            "usage": evidence.usage(1, {"input_tokens": 5, "output_tokens": 2}, 1),
        }))
        self.judge.side_effect = lambda *args, before_send: before_send() or self.judge.return_value

    def chain(self, arm):
        workflow.run_chain(self.output, self.plan, self.task, arm, None, self.budget)

    def test_preflight_retries_only_interrupted_external_checks_before_launching_authors(self):
        projects = [dict(id=name, stages=1, family="transferia")
                    for name in ("ready", "offline", "permanent", "wrong")]
        calls = []
        launched = []

        def reference(task, number, project, output, *, retry):
            name = task["id"]
            calls.append(name)
            if name == "permanent" or (name == "offline" and calls.count(name) == 1):
                adapter = Mock()
                adapter.accept.side_effect = catalog.Blocked("stand unavailable")
                project.mkdir()
                return catalog._accept(adapter, task, number, {}, project, {})
            passed = name != "wrong"
            return dict(passed=passed, cases={"accept": passed}, details={})

        with patch.object(catalog, "reference", side_effect=reference):
            result = run._prepare(self.output, {"tasks": projects}, lambda task: launched.append(task["id"]))
        self.assertCountEqual(launched, ["ready", "offline"])
        self.assertCountEqual(calls, ["ready", "offline", "offline", "permanent", "permanent", "wrong"])
        self.assertCountEqual(calls[:4], [item["id"] for item in projects])
        report = artifacts.read_json(self.output / "references.json")
        self.assertEqual(report["stages"], 2)
        self.assertEqual(report["ready"], ["offline", "ready"])
        self.assertEqual(set(report["problems"]), {"wrong", "permanent"})
        self.assertEqual(result["status"], "pending")

    def test_independent_chains_do_not_share_edits_and_a_blocked_gate_loses(self):
        self.chain("timmy")
        self.chain("vanilla")
        rows = list(workflow.rows(self.output, self.plan))
        self.assertEqual(self.inputs, [
            ("timmy", 1, "initial"), ("vanilla", 1, "initial"), ("vanilla", 2, "vanilla-1")])
        self.assertEqual(self.sessions, ["timmy", "vanilla"])
        self.assertEqual([row["status"] for row in rows], ["blocked", "skipped", "passed", "passed"])
        self.assertTrue(rows[0]["grade"]["passed"])
        summary = report.build(self.output, self.plan, rows, {})
        self.assertEqual(summary["ranking"], [["vanilla"], ["timmy"]])
        self.assertEqual(self.judge.call_count, 3)
        self.assertNotIn("timmy", self.judge.call_args_list[0].args[1])

    def test_author_deadline_preserves_the_submission_and_never_resubmits(self):
        @contextmanager
        def conversation(local, frozen, home, project, arm, participant, profile):
            self.sessions.append(arm)
            trace = evidence.Trace()
            trace.parent = "parent"
            process = Mock()
            process.poll.return_value = None
            process.wait.return_value = -signal.SIGKILL
            connection = author.client.Client(process, observe=trace)

            def submit(prompt, *, before_send):
                before_send()
                with author.client.turn_deadline(process, runtime.RUN_SECONDS):
                    trace(dict(method="turn/started", params={"threadId": "parent", "turn": {"id": "turn"}}))
                    (project / "api.py").write_text(f"{arm}-partial")
                    timer.call_args.args[1]()
                    process.stdout.readline.return_value = b""
                    connection._read()

            yield author.Author(arm, home / ".cache/timmy-review", submit, trace)

        with patch.object(author, "conversation", conversation), \
                patch.object(author.client.threading, "Timer") as timer:
            for arm in self.plan["arms"]:
                self.chain(arm)
                self.chain(arm)
        records.verify_submissions(self.output)
        self.assertEqual(self.sessions, ["timmy", "vanilla"])
        self.assertEqual(self.grades, [(1, "timmy-partial"), (1, "vanilla-partial")])
        self.assertEqual(self.judge.call_count, 2)
        rows = list(workflow.rows(self.output, self.plan))
        self.assertEqual([row["status"] for row in rows], ["blocked", "skipped", "blocked", "skipped"])
        for row in rows[::2]:
            self.assertIn(str(runtime.RUN_SECONDS), row["reason"])
            self.assertIs(row["observations"]["deadline"], True)
            self.assertTrue(row["grade"]["passed"])
            receipt = artifacts.read_json(self.output / row["artifacts"]["Сдача и события"])["result"]["receipt"]
            self.assertEqual(receipt["events"][0]["method"], "turn/started")

    def test_stop_conflict_saves_partial_work_and_usage_after_server_exit_without_retry(self):
        from gate.store import Store

        process = Mock()
        connection = author.client.Client(process)
        connection.thread = "parent"
        connection.bind = Mock(return_value="hooks")
        connection._check_hooks = Mock(return_value="hooks")
        connection.start = Mock(return_value=("parent", "session"))
        connection.request = Mock(return_value={"turn": {"id": "turn"}})
        post = dict(id="post", eventName="postToolUse", source="user", sourcePath="/hooks.json",
                    startedAt=1, displayOrder=0, handlerType="command", executionMode="sync",
                    scope="turn", status="running")
        stop = dict(post, eventName="stop", id="stop", startedAt=2, displayOrder=1)
        connection.handlers = {"postToolUse": post, "stop": stop}
        run_id = "a" * 32
        begin = dict(type="mcpToolCall", id="begin", server="timmy", tool="gate", status="inProgress",
                     arguments={"action": "begin", "run": run_id})
        events = [
            dict(method="turn/started", params=dict(threadId="parent", turn={"id": "turn"})),
            dict(method="thread/tokenUsage/updated", params=dict(
                threadId="parent", tokenUsage={"total": {"inputTokens": 25, "outputTokens": 6}})),
            dict(method="item/started", params=dict(threadId="parent", turnId="turn", item=begin)),
            *[dict(method="hook/started", params=dict(threadId="parent", turnId="turn", run=hook))
              for hook in (post, stop)],
        ]
        process.stdout.readline.side_effect = [artifacts.canonical(event).encode() for event in events]

        @contextmanager
        def conversation(local, frozen, home, project, arm, participant, profile):
            directory = home / ".cache/timmy-review"
            artifacts.write_json(directory / "installation.json", {"files": {}})
            artifacts.write_json(directory / "profile.json", [dict(root=str(project), required_tests=["trial"],
                                                                  managed=True)])
            Store(directory).record_tester(run_id, dict(usage={"input_tokens": 40, "output_tokens": 8},
                                                       elapsed_seconds=1))
            trace = evidence.Trace()
            trace.parent = "parent"
            connection.observe = trace

            def finish_server(timeout):
                process.terminate.assert_called_once()
                (project / "api.py").write_text("last edit")
                return -signal.SIGTERM

            process.wait.side_effect = finish_server
            with patch.object(author.client.subprocess, "Popen", return_value=process), \
                    patch.object(author.client, "Client", return_value=connection), \
                    author.client.checked_session(directory, project, "/codex", observe=trace) as submit:
                yield author.Author(arm, directory, submit, trace)

        with patch.object(author, "conversation", conversation):
            self.chain("timmy")
            self.chain("timmy")
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        connection.request.assert_called_once()
        self.assertEqual(self.grades, [(1, "last edit")])
        rows = list(workflow.rows(self.output, self.plan))
        self.assertEqual([row["status"] for row in rows], ["blocked", "skipped"])
        receipt = artifacts.read_json(self.output / rows[0]["artifacts"]["Сдача и события"])["result"]["receipt"]
        self.assertEqual(receipt["result"]["status"], "BLOCKED")
        self.assertRegex(receipt["result"]["reason"], r"stop.*postToolUse")
        self.assertEqual([event["name"] for event in receipt["events"][-2:]], ["postToolUse", "stop"])
        self.assertEqual(receipt["usage"]["author"]["input_tokens"], 25)
        self.assertEqual(receipt["usage"]["author"]["output_tokens"], 6)
        self.assertEqual(len(receipt["tester"]), 1)
        self.assertEqual(receipt["usage"]["tester"]["calls"], 1)
        self.assertEqual(receipt["usage"]["tester"]["input_tokens"], 40)
        self.assertEqual(receipt["usage"]["tester"]["output_tokens"], 8)

    def test_old_status_does_not_charge_the_tester_again_on_a_stop_conflict(self):
        from gate.store import Store

        directory = self.root / ".cache/timmy-review"
        store = Store(directory)
        trace = evidence.Trace()
        trace.parent = "parent"
        run_id = "a" * 32

        def submit(action, **options):
            trace(dict(method="turn/started", params=dict(threadId="parent", turn={"id": action})))
            item = dict(type="mcpToolCall", server="timmy", tool="gate", id=action,
                        arguments={"action": action, "run": run_id})
            params = dict(threadId="parent", turnId=action, item=item)
            trace(dict(method="item/started", params=params))
            if action == "status":
                raise author.client.UnpairedHook("stop before postToolUse")
            store.record_tester(run_id, dict(status="PASS", usage={"input_tokens": 40, "output_tokens": 8},
                                             elapsed_seconds=1))
            trace(dict(method="item/completed", params=params))
            return dict(status="PASS", candidate="tree", stop="accepted", key="key", reviewers=list("abcd"))

        session = author.Author("timmy", directory, submit, trace)
        first = session.run("begin", {})
        second = session.run("status", {})
        self.assertEqual(first["result"]["status"], "PASS")
        self.assertEqual(second["result"]["status"], "BLOCKED")
        self.assertEqual(second["tester"], [])
        self.assertNotIn("tester", second["usage"])
        total = report._usage([[first, second]])["tester"]
        self.assertEqual((total["calls"], total["input_tokens"], total["output_tokens"]), (1, 40, 8))

    def test_deadline_requires_a_live_parent_and_a_confirmed_kill(self):
        for phase, exit_code in (("before", -signal.SIGKILL), ("completed", -signal.SIGKILL),
                                 ("active", 1), ("active", None)):
            with self.subTest(phase=phase, exit_code=exit_code):
                trace = evidence.Trace()
                trace.parent = "parent"
                process = Mock()
                process.poll.return_value = None
                process.wait.return_value = exit_code
                process.stdout.readline.return_value = b""
                connection = author.client.Client(process, observe=trace)

                def submit(prompt):
                    with author.client.turn_deadline(process, runtime.RUN_SECONDS):
                        event = {"threadId": "parent", "turn": {"id": "turn", "status": "completed"}}
                        if phase != "before":
                            trace(dict(method="turn/started", params=event))
                        if phase == "completed":
                            trace(dict(method="turn/completed", params=event))
                        if exit_code is not None:
                            timer.call_args.args[1]()
                        connection._read()

                session = author.Author("timmy", self.root / "private/review", submit, trace)
                with patch.object(author.client.threading, "Timer") as timer, self.assertRaises(ValueError):
                    session.run("task", {})

    def test_active_author_deadline_after_quota_refusal_keeps_the_call_pending(self):
        trace = evidence.Trace()
        trace.parent = "parent"

        def submit(prompt):
            trace(dict(method="turn/started", params={"threadId": "parent", "turn": {"id": "turn"}}))
            trace.errors.append("quota exceeded")
            raise author.client.TurnDeadlineExceeded("deadline")

        session = author.Author("vanilla", self.root / "private/review", submit, trace)
        self.assertEqual(session.run("task", {})["quota"], "interrupted")

    def test_confirmed_pause_preserves_question_and_never_resubmits_or_grades(self):
        question = "Which policy should apply to a duplicate?"
        calls = []
        conversation = author.conversation

        @contextmanager
        def pause(local, frozen, home, project, arm, participant, profile):
            if arm != "timmy":
                with conversation(local, frozen, home, project, arm, participant, profile) as session:
                    yield session
                return

            trace = evidence.Trace()

            def submit(prompt, *, before_send):
                before_send()
                calls.append(prompt)
                # A prior tool error must not turn a confirmed pause into a retryable refusal.
                trace.errors.append("HTTP 429 rate limit exceeded")
                trace({"method": "turn/completed", "params": {
                    "threadId": "child", "turn": {"id": "request", "status": "interrupted"}}})
                return {"status": "PAUSED", "question": question, "messages": [question], "run": "run"}

            yield author.Author(arm, home / ".cache/timmy-review", submit, trace)

        with patch.object(author, "conversation", pause), patch.object(run, "_reference", return_value=2), \
                patch.object(run.diagnostics, "run", return_value={}):
            for _ in range(2):
                summary = run._compare(self.output, self.plan, None, {})
                self.assertFalse(summary["complete"])
                self.assertFalse(summary["ranking"])
                self.assertEqual(summary["arms"]["timmy"]["by_status"], {"pending": 2})
                self.assertEqual(summary["arms"]["vanilla"]["by_status"], {"passed": 2})
                self.assertIn(question, artifacts.read_json(self.output / "interruptions.json")["calendar/timmy"])

        folder = self.output / "runs/calendar/timmy/1"
        result = artifacts.read_json(folder / "author.json")["result"]["receipt"]["result"]
        self.assertEqual((result["status"], result["question"]), ("PAUSED", question))
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.grades, [(1, "vanilla-1"), (2, "vanilla-2")])
        self.assertEqual(self.judge.call_count, 2)
        self.assertFalse((folder / "result.json").exists())

    def test_chain_protects_previous_tests_and_fixtures_after_resuming(self):
        for language, tests, ordinary, added in (
            ("python", ("test.py", "tests.py", "pkg/testPrice.py", "test_existing.py"),
             "test_output.json", "test_added.py"),
            ("go", ("pkg/price_test.go",), "pkg/test_helper.go", "pkg/added_test.go"),
        ):
            self.task.update(id=language, language=language, stages=3)
            fixture = "pkg/testdata/inputs/price.json"
            edits = (
                dict.fromkeys((*tests, ordinary, fixture), b"initial"),
                {ordinary: b"updated", added: b"new test", "testdata/new.json": b"new fixture"},
                {**dict.fromkeys((*tests, added)), fixture: b"updated"},
            )

            @contextmanager
            def conversation(local, frozen, home, project, arm, participant, profile):
                def submit(prompt, profile, *, before_send):
                    before_send()
                    for name, content in edits[profile["stage"] - 1].items():
                        path = project / name
                        if content is None:
                            path.unlink()
                        else:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_bytes(content)
                    return _receipt("SUBMITTED")

                yield Mock(run=submit)

            grade = dict(passed=True, cases={"accept": True}, own=True, details={"checker": "passed"})
            self.grade.side_effect = [grade, catalog.Blocked("Docker stopped"), grade, grade]
            with patch.object(author, "conversation", conversation):
                with self.assertRaises(catalog.Blocked):
                    self.chain("vanilla")
                self.chain("vanilla")

            initial, additions, lost = list(workflow.rows(self.output, self.plan))
            with self.subTest(language=language, stage="additions"):
                self.assertEqual(initial["status"], "passed")
                self.assertEqual(additions["status"], "passed")
                self.assertEqual(additions["grade"], grade)
            with self.subTest(language=language, stage="lost tests"):
                self.assertEqual(lost["status"], "failed")
                details = {**grade["details"], "lost_tests": sorted((*tests, added, fixture)), "own_tests_passed": True}
                self.assertEqual(lost["grade"], {**grade, "own": False, "details": details})

    def test_report_explains_test_file_loss_without_changing_acceptance(self):
        self.task["stages"] = 1
        fixture = "testdata/[prices]|*.json"
        before = {"api.py": b"initial", "test_price.py": b"test", fixture: b"fixture"}
        changed = {"api.py": b"solution", fixture: b"changed"}
        rows = []
        self.grade.side_effect = None
        for arm, passed in (("timmy", True), ("vanilla", False)):
            raw = dict(passed=passed, cases={"accept_price": passed}, own=passed, details={})
            self.grade.return_value = raw
            folder = self.output / arm
            candidate = dict(receipt=_receipt("SUBMITTED"), snapshot=records.snapshot(self.output, changed))
            rows.append(workflow._evaluate(self.output, self.task, arm, 1, folder, None, self.budget,
                                           {"request": {"prompt": "Update"}}, candidate, before, changed))
            self.assertEqual(artifacts.read_json(folder / "grade.json")["result"], raw)

        result = report.build(self.output, self.plan, rows, {})
        for arm in self.plan["arms"]:
            self.assertEqual(result["arms"][arm]["by_status"], {"failed": 1})
            self.assertEqual(result["arms"][arm]["passed"], 0)
            self.assertIsNone(result["arms"][arm]["design"])
        markdown = (self.output / "report.md").read_text()
        timmy = next(line for line in markdown.splitlines() if line.startswith("| Timmy | 1 |"))
        rival = next(line for line in markdown.splitlines() if line.startswith("| Vanilla | 1 |"))
        for line in (timmy, rival):
            self.assertIn(r"test\_price.py", line)
            self.assertIn(r"testdata/\[prices\]\|\*.json", line)
        self.assertIn("Нарушено требование сохранить тесты", timmy)
        self.assertIn("| Пройдены (без зачёта) |", timmy)
        self.assertIn("| Не зачтены |", rival)
        self.assertIn("Провалена внешняя приёмка", rival)
        self.assertIn(r"accept\_price", rival)
        self.assertIn("Восстановите изменённые или удалённые файлы", markdown)
        self.assertNotIn("собственные тесты упали", markdown)
        self.assertNotIn("Сверьте ожидания авторских тестов", markdown)

    def test_interrupted_shared_grade_replays_only_the_accepted_submission(self):
        grade = self.grade.side_effect
        self.grade.side_effect = catalog.Blocked("Docker stopped")
        with self.assertRaises(catalog.Blocked):
            self.chain("vanilla")
        self.assertEqual(self.inputs, [("vanilla", 1, "initial")])
        self.grade.side_effect = grade
        self.chain("vanilla")
        self.chain("vanilla")
        self.assertEqual(self.inputs, [("vanilla", 1, "initial"), ("vanilla", 2, "vanilla-1")])
        self.assertEqual(self.grades, [(1, "vanilla-1"), (2, "vanilla-2")])
        self.assertEqual(self.judge.call_count, 2)

    def test_calendar_report_explains_each_stage_without_replacing_saved_files(self):
        self.grade.side_effect = None
        self.grade.return_value = dict(passed=False, own=True, cases={"accept": False}, details={})
        self.chain("timmy")
        self.grade.return_value = dict(passed=True, own=True, cases={"accept": True}, details={})
        self.chain("vanilla")
        report.build(self.output, self.plan, workflow.rows(self.output, self.plan), {})
        before = {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}
        summary, markdown = report.preview(self.output, self.plan, workflow.rows(self.output, self.plan), {})
        self.assertEqual(summary["ranking"], [["vanilla"], ["timmy"]])
        self.assertEqual(summary["arms"]["timmy"]["by_status"], {"blocked": 1, "skipped": 1})
        self.assertEqual(summary["arms"]["vanilla"]["passed"], 1)
        self.assertIn("Заблокирован", markdown)
        self.assertIn("0/1", markdown)
        self.assertIn("не запускалось", markdown)
        self.assertEqual(before, {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()})

    def test_pending_author_is_uncertain_even_with_files_in_the_workspace(self):
        @contextmanager
        def lost(*args):
            def submit(*args, before_send):
                before_send()
                raise OSError("lost")
            yield Mock(run=submit)

        with patch.object(author, "conversation", lost), self.assertRaises(OSError):
            self.chain("vanilla")
        before = {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}
        summary, markdown = report.preview(self.output, self.plan, workflow.rows(self.output, self.plan), {})
        self.assertFalse(summary["complete"])
        self.assertIn("Исход неопределён", markdown)
        self.assertEqual(summary["pending_observations"], [
            dict(task="calendar", arm="vanilla", number=1, observations={"response": "uncertain"})])
        self.assertEqual(before, {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()})
        self.assertEqual(self.judge.call_count, 0)
        self.assertEqual(self.grade.call_count, 0)

    def test_interrupted_turn_keeps_unconfirmed_edits_without_grading_or_resending(self):
        calls = []

        @contextmanager
        def lost(local, frozen, home, project, arm, participant, profile):
            def submit(*args, before_send):
                before_send()
                calls.append(arm)
                (project / "api.py").write_text("unfinished")
                raise ValueError("Профиль изменён.")
            yield Mock(run=submit)

        with patch.object(author, "conversation", lost):
            with self.assertRaisesRegex(ValueError, "Профиль изменён"):
                self.chain("timmy")
            with self.assertRaises(records.Interrupted):
                self.chain("timmy")
        folder = workflow._folder(self.output, self.task, "timmy", 1)
        intent = artifacts.read_json(folder / "author.intent")
        partial = records.retrieve(folder / "author.partial", intent)
        self.assertEqual(records.load_snapshot(self.output, partial)["api.py"], b"unfinished")
        self.assertFalse((folder / "author.json").exists())
        (folder / "author.intent").unlink()
        with patch.object(author, "conversation", lost), self.assertRaises(records.Interrupted):
            self.chain("timmy")
        with self.assertRaises(records.Interrupted):
            workflow.verify_submissions(self.output, self.plan)
        self.assertEqual(calls, ["timmy"])
        self.grade.assert_not_called()
        self.judge.assert_not_called()

    def test_changed_checkout_stops_new_author_before_reservation(self):
        with patch.object(run, "_checkout", return_value={"source": "changed"}):
            with self.assertRaises(records.Interrupted):
                run._run_chain(self.output, self.plan, self.task, "timmy", None, self.budget)
        self.assertEqual(self.sessions, [])
        self.assertEqual(list(self.output.rglob("*.intent")), [])

    def test_unfinished_grade_must_match_submission_before_admission(self):
        with patch.object(workflow, "_judge", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.chain("vanilla")
        folder = workflow._folder(self.output, self.task, "vanilla", 1)
        path = folder / "grade.json"
        original = path.read_bytes()
        grade = artifacts.read_json(path)
        grade["result"]["own"] = False
        artifacts.write_json(path, grade)
        with self.assertRaises(records.Interrupted):
            run._compare(self.output, self.plan, None, {}, selected=self.plan)
        path.write_bytes(original)
        (folder / "author.json").unlink()
        (folder / "author.intent").unlink()
        with self.assertRaises(records.Interrupted):
            self.chain("vanilla")
        with self.assertRaises(records.Interrupted):
            run._compare(self.output, self.plan, None, {}, selected=self.plan)
        self.assertEqual(self.inputs, [("vanilla", 1, "initial")])
        self.judge.assert_not_called()

    def test_completed_stage_stops_the_queue_if_its_saved_response_is_missing(self):
        self.chain("vanilla")
        folder = workflow._folder(self.output, self.task, "vanilla", 1)
        (folder / "author.json").unlink()
        (folder / "author.intent").unlink()
        with self.assertRaises(records.Interrupted):
            run._compare(self.output, self.plan, None, {}, selected=self.plan)
        self.assertEqual(self.sessions, ["vanilla"])
        self.assertEqual(self.judge.call_count, 2)

    def test_completed_stage_with_changed_grade_does_not_open_another_project(self):
        self.chain("vanilla")
        path = workflow._folder(self.output, self.task, "vanilla", 1) / "grade.json"
        grade = artifacts.read_json(path)
        grade["result"]["own"] = False
        artifacts.write_json(path, grade)
        with self.assertRaises(records.Interrupted):
            run._compare(self.output, self.plan, None, {}, selected=self.plan)
        self.assertEqual(self.sessions, ["vanilla"])
        self.assertEqual(self.judge.call_count, 2)

    def test_unknown_author_response_and_unbound_receipts_never_trigger_another_call(self):
        for damage in ("missing", "no intent", "wrong attempt", "wrong project", "broken"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                folder = root / "runs/calendar/vanilla/1"
                path = folder / "author.json"
                intent = path.with_suffix(".intent")
                submit = Mock(return_value={"receipt": _receipt("SUBMITTED"), "snapshot": {}})
                if damage == "missing":
                    submit.side_effect = OSError("lost")
                    with self.assertRaises(OSError):
                        workflow._request(folder, "author", ["request"], self.budget, _send(submit))
                else:
                    workflow._request(folder, "author", ["request"], self.budget, _send(submit))
                if damage == "no intent":
                    intent.unlink()
                if damage == "broken":
                    path.write_text("{")
                if damage in ("wrong attempt", "wrong project"):
                    destination = folder if damage == "wrong attempt" else root / "runs/notes/vanilla/1"
                    destination.mkdir(parents=True, exist_ok=True)
                    name = "author-1" if damage == "wrong attempt" else "author"
                    path.rename(destination / (name + ".json"))
                    intent.rename(destination / (name + ".intent"))
                    folder = destination
                with self.assertRaises(records.Interrupted):
                    records.verify_submissions(root)
                with self.assertRaises(records.Interrupted):
                    workflow._request(folder, "author", ["request"], self.budget, _send(submit))
                self.assertEqual(submit.call_count, 1)

    def test_driver_repairs_a_transient_checker_failure_using_the_sealed_candidate(self):
        grade = self.grade.side_effect

        def transient(*args):
            if self.grade.call_count == 1:
                raise catalog.Blocked("Docker stopped")
            return grade(*args)

        self.grade.side_effect = transient
        run._run_chain(self.output, self.plan, self.task, "vanilla", None, self.budget)
        self.assertEqual(self.inputs, [("vanilla", 1, "initial"), ("vanilla", 2, "vanilla-1")])
        self.assertEqual(self.grade.call_count, 3)
        self.assertEqual(self.judge.call_count, 2)
        self.assertEqual([row["status"] for row in workflow.rows(self.output, self.plan)], ["passed", "passed"])

    def test_unknown_model_response_is_never_charged_twice(self):
        def lose_reply(*args, before_send):
            before_send()
            raise OSError("no response")

        self.judge.side_effect = lose_reply
        with self.assertRaises(OSError):
            self.chain("vanilla")
        with self.assertRaises(records.Interrupted):
            self.chain("vanilla")
        self.assertEqual(self.judge.call_count, 1)
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(len(self.grades), 1)

    def test_session_setup_failure_leaves_the_author_retryable(self):
        open_session = author.conversation
        with patch.object(author, "conversation", side_effect=author.SharedFailure("hooks/list")):
            with self.assertRaises(author.SharedFailure):
                self.chain("vanilla")
        self.assertFalse(list(self.output.rglob("author.intent")))
        with patch.object(author, "conversation", open_session):
            self.chain("vanilla")
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(self.judge.call_count, 2)

    def test_second_stage_setup_failure_does_not_consume_a_request(self):
        session = author.Author("timmy", self.root / "private/review", None, evidence.Trace())
        session.started = True
        session.submit = Mock(side_effect=ValueError("hooks/list"))
        with self.assertRaisesRegex(ValueError, "hooks/list"):
            workflow._request(self.output, "author", [], self.budget,
                              lambda reserve: session.run("task", {}, before_send=reserve))
        self.assertFalse((self.output / "author.intent").exists())

    def test_missing_judge_login_does_not_consume_a_request(self):
        self.judge.side_effect = self.original_judge
        local = Mock(binary="codex")
        with patch.dict("os.environ", CODEX_HOME=str(self.root)), self.assertRaisesRegex(RuntimeError, "Sign in"):
            workflow._judge(self.output, local, self.budget, "test", {}, {}, [])
        self.assertFalse((self.output / "judge.intent").exists())

    def test_reservation_rechecks_available_quota_after_session_setup(self):
        budget = quota.Budget(None, current_window=True)
        submit = Mock()
        with patch.object(quota, "read_limits", side_effect=[[{"usedPercent": 99}], [{"usedPercent": 100}]]), \
                self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
            workflow._request(self.output, "author", [], budget, _send(submit), prepare=lambda: None)
        submit.assert_not_called()
        self.assertFalse((self.output / "author.intent").exists())

    def test_prepared_worker_cannot_start_after_another_worker_hits_the_limit(self):
        budget = quota.Budget(None, current_window=True)
        submit = Mock()
        with patch.object(quota, "read_limits", return_value=[{"usedPercent": 1}]), \
                self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
            workflow._request(self.output, "author", [], budget, _send(submit), prepare=budget.rejected)
        submit.assert_not_called()
        self.assertFalse((self.output / "author.intent").exists())

    def test_confirmed_gate_refusal_saves_the_result_and_releases_the_next_project(self):
        from test_gate_client import ClientTests, finish

        self.plan["arms"].pop("vanilla")
        self.plan["tasks"].append(dict(self.task, id="notes", stages=1))
        calls = []

        @contextmanager
        def conversation(local, frozen, home, project, arm, participant, profile):
            hooks = ClientTests()
            hooks.setUp()
            self.addCleanup(hooks.doCleanups)
            trace = evidence.Trace()
            trace.parent = "parent"

            def events():
                for operation in operations:
                    if operation == "read":
                        call = dict(tool_name="Bash", tool_use_id=operation, tool_input={"command": "git status --short"})
                        self.assertEqual(hooks.send("PreToolUse", **call), {})
                        yield from hooks.hook("preToolUse")
                    item = dict(type="commandExecution", id=operation, status="completed")
                    yield dict(method="item/completed", params=dict(threadId="parent", turnId="turn", item=item))
                yield from hooks.pair("[review]")
                yield from hooks.pair("[final-review]")
                yield from hooks.stop()
                yield finish()

            def submit(prompt, *, before_send):
                before_send()
                calls.append(prompt)
                (project / "api.py").write_text("candidate")
                trace(dict(method="thread/tokenUsage/updated", params=dict(
                    threadId="parent", tokenUsage={"total": {"inputTokens": 25, "outputTokens": 6}})))
                if operations in (("begin",), ("check",)):
                    return hooks.run_with_missing_mcp_post(operations[0], trace)
                return hooks.run_review(events())

            yield author.Author(arm, hooks.directory, submit, trace)

        with patch.object(author, "conversation", conversation), patch.object(run, "_WORKERS", 1), \
                patch.object(run, "_reference", side_effect=lambda output, task: task["stages"]):
            for operation in ("read", "begin", "check"):
                with self.subTest(operation=operation):
                    operations = (operation,)
                    output = self.root / ("confirmed-" + operation)
                    for _ in range(2):
                        run._compare(output, self.plan, None, {}, selected=self.plan)
                        records.verify_submissions(output)
                    rows = list(workflow.rows(output, self.plan))
                    self.assertEqual([row["status"] for row in rows], ["blocked", "skipped", "blocked"])
                    self.assertIn("PostToolUse", rows[0]["reason"])
                    self.assertEqual(rows[0]["usage"]["author"]["input_tokens"], 25)
                    saved = artifacts.read_json(output / rows[0]["artifacts"]["Сдача и события"])["result"]
                    self.assertTrue(saved["receipt"]["result"]["run"])
                    if operation != "read":
                        self.assertEqual(len(saved["receipt"]["tester"]), 1)
                        self.assertEqual(rows[0]["usage"]["tester"]["calls"], 1)
                        self.assertEqual(rows[0]["usage"]["tester"]["input_tokens"], 40)
                        self.assertEqual(rows[0]["usage"]["tester"]["output_tokens"], 8)
                    self.assertEqual(records.load_snapshot(output, saved["snapshot"])["api.py"], b"candidate")
            self.assertEqual(len(calls), 6)
            for operations in (("read", "unknown"), ("unknown", "read")):
                with self.subTest(operations=operations):
                    output = self.root / operations[0]
                    with self.assertRaisesRegex(ValueError, "PreToolUse"):
                        workflow.run_chain(output, self.plan, self.task, "timmy", None, self.budget)
                    folder = workflow._folder(output, self.task, "timmy", 1)
                    self.assertTrue((folder / "author.intent").exists())
                    self.assertFalse((folder / "author.json").exists())
                    with self.assertRaises(records.Interrupted):
                        run._compare(output, self.plan, None, {}, selected=self.plan)
            self.assertEqual(len(calls), 8)
        self.assertEqual(self.judge.call_count, 6)

    def test_unknown_submission_stops_other_workers(self):
        budget = quota.Budget(None, current_window=True)
        with patch.object(quota, "read_limits", return_value=[{"usedPercent": 1}]):
            with self.assertRaises(OSError):
                workflow._request(self.output, "author", [], budget, _send(Mock(side_effect=OSError("lost"))))
            with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                budget.wait()
        self.assertTrue((self.output / "author.intent").is_file())

    def test_interrupted_author_closes_admission_for_the_entire_run(self):
        self.budget = quota.Budget(None, current_window=True)
        interrupted = {**_receipt("BLOCKED"), "quota": "interrupted"}
        with patch.object(quota, "read_limits", return_value=[{"usedPercent": 1}]), \
                patch.object(author, "conversation") as conversation:
            conversation.return_value.__enter__.return_value.run.side_effect = (
                lambda *args, before_send: before_send() or interrupted)
            with self.assertRaises(records.Interrupted):
                self.chain("vanilla")
            with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                self.chain("timmy")
            self.assertEqual(conversation.call_count, 1)

    def test_resume_checks_every_unresolved_submission_before_starting_any_worker(self):
        for outcome in ("interrupted", "missing", "rejected"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                path = root / "runs/task/timmy/1/author.json"
                records.reserve(path, ["request"])
                if outcome != "missing":
                    records.accept_submission(path, ["request"], {"quota": outcome})
                if outcome == "rejected":
                    records.verify_submissions(root)
                else:
                    with self.assertRaises(records.Interrupted):
                        records.verify_submissions(root)

    def test_quota_refusal_is_retried_after_renewal_but_an_accepted_answer_is_not(self):
        open_session = author.conversation
        denied = {**_receipt("BLOCKED"), "quota": "rejected", "usage": {}}
        calls = []

        @contextmanager
        def refuse_once(*args):
            calls.append(args[4])
            if len(calls) == 1:
                yield Mock(run=lambda *args, before_send: before_send() or denied)
            else:
                with open_session(*args) as session:
                    yield session

        with patch.object(author, "conversation", refuse_once):
            self.chain("vanilla")
            self.chain("vanilla")
        self.budget.rejected.assert_called_once()
        self.assertEqual(calls, ["vanilla", "vanilla"])
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(len(self.grades), 2)
        self.assertEqual(self.judge.call_count, 2)

    def test_transferia_can_resume_after_a_saved_quota_refusal(self):
        for role in ("author", "judge"):
            with self.subTest(role=role), patch.object(quota, "read_limits", return_value=[{"usedPercent": 1}]):
                calls = Mock(side_effect=[{"quota": "rejected"}, {"accepted": True}])
                budget = quota.Budget(None, current_window=True)
                with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                    workflow._request(self.output, role, [], budget, _send(calls))
                self.assertEqual(calls.call_count, 1)
                for _ in range(2):
                    budget = quota.Budget(None, current_window=True)
                    self.assertEqual(workflow._request(self.output, role, [], budget, _send(calls)), {"accepted": True})
                self.assertEqual(calls.call_count, 2)

    def test_partial_judge_reply_is_not_replayed_after_a_quota_error(self):
        output = b'{"type":"item.completed","item":{"type":"agent_message","text":"{}"}}\n'
        output += b'{"type":"error","message":"usage limit"}\n'
        result = subprocess.CompletedProcess([], 1, output.decode(), "")
        self.budget = quota.Budget(None, current_window=True)
        local = Mock(binary="codex")
        self.judge.side_effect = self.original_judge
        (self.root / "auth.json").write_text("{}", encoding="utf-8")
        with patch.dict("os.environ", CODEX_HOME=str(self.root)), \
                patch.object(judge.model.subprocess, "run", return_value=result) as invoke:
            with self.assertRaisesRegex(RuntimeError, "without a confirmed result"):
                workflow._judge(self.output, local, self.budget, "test", {}, {}, [])
            self.assertTrue((self.output / "judge.intent").is_file())
            self.assertFalse((self.output / "judge.json").exists())
            with self.assertRaises(records.Interrupted):
                workflow._judge(self.output, local, quota.Budget(None, current_window=True), "test", {}, {}, [])
            invoke.assert_called_once()

    def test_pending_report_distinguishes_judge_attempts_without_scoring(self):
        with patch.object(workflow, "_judge", side_effect=OSError("before send")), self.assertRaises(OSError):
            self.chain("vanilla")
        folder = workflow._folder(self.output, self.task, "vanilla", 1)

        def preview():
            saved = {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}
            summary, markdown = report.preview(self.output, self.plan, workflow.rows(self.output, self.plan), {})
            self.assertEqual(saved, {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()})
            self.assertEqual(summary["arms"]["vanilla"]["passed"], 0)
            self.assertEqual(summary["ranking"], [])
            return summary["pending_observations"][0].get("judge"), markdown

        self.assertIsNone(preview()[0])
        stop = self.judge.side_effect
        def lost(*args, before_send):
            before_send()
            raise OSError("lost")

        self.judge.side_effect = lost
        with self.assertRaises(OSError):
            self.chain("vanilla")
        status, markdown = preview()
        self.assertEqual(status, "uncertain")
        self.assertIn("Исход судьи неопределён", markdown)
        (folder / "judge.intent").unlink()
        self.judge.side_effect = stop
        with patch.object(workflow, "_artifacts", side_effect=OSError("before publication")), self.assertRaises(OSError):
            self.chain("vanilla")
        status, markdown = preview()
        self.assertEqual(status, "received")
        self.assertIn("Ответ судьи получен", markdown)

    def test_judge_quota_does_not_repeat_the_author_or_accepted_checks(self):
        grade = self.judge.return_value
        replies = Mock(side_effect=[RuntimeError("usage limit"), grade, grade])
        self.judge.side_effect = lambda *args, before_send: before_send() or replies()
        self.chain("vanilla")
        self.chain("vanilla")
        self.budget.rejected.assert_called_once()
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(len(self.grades), 2)
        self.assertEqual(self.judge.call_count, 3)

    def test_changed_profile_and_corrupt_snapshot_reject_resume_before_submission(self):
        self.chain("vanilla")
        arm = self.plan["arms"]["vanilla"]
        arm["sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "изменились"):
            self.chain("vanilla")
        arm["sha256"] = "b"
        blob = next((self.output / "blobs").iterdir())
        blob.write_text("changed")
        with self.assertRaisesRegex(ValueError, "Изменилась"):
            self.chain("vanilla")
        self.assertEqual(len(self.inputs), 2)

    def test_entry_checks_before_author_and_publishes_only_a_complete_leaderboard(self):
        checks = dict(summary="done", status="passed", artifacts={})
        local = Mock(python="python")
        self.stack.enter_context(patch.object(run, "_check_settings", return_value={"PYTHON": "python"}))
        artifacts.write_json(self.output / "plan.json", self.plan)
        with patch.object(run, "_checkout", return_value={"source": "a"}), \
                patch.object(run, "_check", return_value=checks) as check, \
                patch.object(run, "_plan", return_value=self.plan), \
                patch.object(run, "_profiles", side_effect=ValueError("not trusted")):
            with self.assertRaisesRegex(ValueError, "not trusted"):
                run.evaluate(self.output, local)
        self.assertFalse(self.inputs)
        self.assertFalse((self.output / "complete.json").exists())
        with patch.object(run, "_checkout", return_value={"source": "a"}), \
                patch.object(run, "_check") as new_check, patch.object(run, "_plan", return_value=self.plan), \
                patch.object(run, "_profiles", return_value=[]), patch.object(run.diagnostics, "run", return_value={}), \
                patch.object(run.diagnostics, "pending", return_value={}), \
                patch.object(run.quota, "Budget", return_value=self.budget), \
                patch.object(run, "_reference", side_effect=catalog.Blocked("stand")) as ref:
            self.assertEqual(run.evaluate(self.output, local), 2)
            self.assertFalse(artifacts.read_json(self.output / "summary.json")["ranking"])
            self.assertFalse(self.inputs)
            ref.side_effect = None
            ref.return_value = 2
            self.assertEqual(run.evaluate(self.output, local), 0)
        check.assert_called_once()
        new_check.assert_not_called()
        self.assertTrue((self.output / "complete.json").is_file())
        self.assertNotEqual(records.current(self.root), self.output)

    def test_incomplete_make_check_cannot_start_the_benchmark(self):
        def skipped(*args, **kwargs):
            kwargs["stdout"].write(b"Ran 20 tests\nOK (skipped=1)\n")
            return Mock(returncode=0)

        with patch.object(run.subprocess, "run", side_effect=skipped):
            with self.assertRaisesRegex(RuntimeError, "Не все тесты"):
                run._check(self.output, {}, {"PYTHON": "python"})


class LocalTests(unittest.TestCase):
    def test_concurrent_launch_is_rejected(self):
        with tempfile.TemporaryDirectory() as work, records.locked(Path(work)):
            with self.assertRaisesRegex(RuntimeError, "Уже выполняется"):
                with records.locked(Path(work)):
                    self.fail("duplicate launch")

    def test_only_new_prompts_from_observed_threads_are_kept(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            path = home / ".codex/sessions/log.jsonl"
            path.parent.mkdir(parents=True)
            trace = evidence.Trace()
            trace.times["child"] = [5, 6]
            head = {"type": "session_meta", "payload": {"id": "child", "agent_role": "reviewer"}}
            entries = [head, {"type": "response_item", "payload": {"type": "message",
                       "role": "assistant", "content": ["answer"]}}]
            path.write_text("".join(artifacts.canonical(item) + "\n" for item in entries))
            self.assertEqual(trace.requests(home)["child"]["messages"], [])
            with path.open("a") as stream:
                stream.write(artifacts.canonical({"type": "response_item", "payload": {
                    "type": "message", "role": "user", "content": ["review this change"]}}) + "\n")
            self.assertEqual(trace.requests(home)["child"],
                             {"role": "reviewer", "messages": [["review this change"]]})
            self.assertEqual(trace.requests(home)["child"]["messages"], [])

    def test_wait_for_renewal_of_both_windows(self):
        clock = [30]
        with patch.object(quota.time, "time", side_effect=lambda: clock[0]), \
                patch.object(quota.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(quota, "read_limits", side_effect=[
                    [{"usedPercent": 100, "resetsAt": 90}, {"usedPercent": 100, "resetsAt": 110}],
                    [{"usedPercent": 0}, {"usedPercent": 4}]]) as read:
            budget = quota.Budget(None)
            budget.wait()
            budget.wait()
        self.assertEqual(clock[0], 110)
        self.assertEqual(read.call_count, 2)

    def test_quota_process_start_failure_closes_admission_until_restart(self):
        budget = quota.Budget(None, current_window=True)
        reserve = Mock()
        with patch.object(quota, "read_limits", side_effect=[OSError(24, "no descriptors"),
                                                            [{"usedPercent": 1}]]) as read:
            with self.assertRaises(OSError):
                budget.wait(reserve=reserve)
            with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                budget.wait(reserve=reserve)
        read.assert_called_once()
        reserve.assert_not_called()

    def test_silent_quota_server_releases_waiting_workers(self):
        from threading import Event

        stopped = Event()
        connection = Mock()
        connection.process.kill.side_effect = stopped.set

        def request(method, params):
            if method == "account/rateLimits/read":
                if stopped.wait(2):
                    raise ValueError("closed")
                self.fail("no deadline for the service request")

        @contextmanager
        def server(*args):
            yield connection

        connection.request.side_effect = request
        with patch.object(quota.runtime, "server", server), patch.object(quota, "_QUERY_TIMEOUT", 0.05, create=True):
            budget = quota.Budget(Mock(), current_window=True)
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    budget.wait()
        self.assertEqual(connection.process.kill.call_count, 1)

    def test_transferia_quota_stop_survives_the_window_reset(self):
        for used in (100, 1):
            clock = [100]
            with self.subTest(used=used), patch.object(quota.time, "time", side_effect=lambda: clock[0]), \
                    patch.object(quota, "read_limits", side_effect=[
                        [{"usedPercent": used, "resetsAt": 110}], [{"usedPercent": 0}]]
                    ) as read:
                budget = quota.Budget(None, current_window=True)
                if used == 1:
                    budget.wait()
                    budget.rejected()
                with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                    budget.wait()
                clock[0] = 300
                with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                    budget.wait()
                read.assert_called_once()

    def test_transferia_does_not_wait_for_another_quota_window(self):
        with patch.object(quota, "read_limits", return_value=[{"usedPercent": 100}]) as read, \
                patch.object(quota.time, "sleep") as sleep:
            budget = quota.Budget(None, current_window=True)
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "Прогресс сохранён"):
                    budget.wait()
        read.assert_called_once()
        sleep.assert_not_called()

    def test_no_pass_on_a_partial_gate_receipt(self):
        session = author.Author("timmy", None, None, None)
        for field in ("candidate", "stop", "key", "reviewers"):
            receipt = dict(status="PASS", candidate="abc", stop="accepted", key="abc", reviewers=list("abcd"))
            receipt.pop(field)
            session._verify(receipt, [{"status": "PASS"}])
            self.assertEqual(receipt["status"], "BLOCKED")
        receipt = dict(status="PASS", candidate="abc", stop="accepted", key="abc", reviewers=list("abcc"))
        session._verify(receipt, [{"status": "PASS"}])
        self.assertEqual(receipt["status"], "BLOCKED")

    def test_child_roles_are_bound_to_the_actual_accepted_review_pair(self):
        from integrations.codex.gate.session import digest

        trace = evidence.Trace()
        trace.parent = "parent"
        threads = ("author", "arch", "author2", "arch2")
        for n, thread in enumerate(threads):
            trace.roles[thread] = "other"
            trace._tokens(thread, {"total": {"inputTokens": n, "outputTokens": 1}})
        receipts = trace.costs(100, reviewers=[digest(name) for name in threads])
        self.assertEqual(receipts["reviewer"]["input_tokens"], 2)
        self.assertEqual(receipts["architect"]["input_tokens"], 4)
        self.assertEqual(receipts["reviewer"]["output_tokens"], 2)

    def test_hook_trace_records_pairing_fields_without_hook_payloads(self):
        from integrations.codex.gate.session import digest

        trace = evidence.Trace()
        run = dict(id="pre", eventName="preToolUse", source="user", sourcePath="/private/hooks.json",
                   startedAt=1, displayOrder=0, handlerType="command", executionMode="sync",
                   scope="turn", status="running", entries=[dict(text="secret")], command="secret")
        for method, status in (("hook/started", "running"), ("hook/completed", "completed")):
            trace(dict(method=method, params=dict(threadId="parent", turnId="turn", run=dict(run, status=status))))
        self.assertEqual(len(trace.events), 2)
        for event, method, status in zip(trace.events, ("hook/started", "hook/completed"), ("running", "completed")):
            self.assertEqual(event, dict(method=method, thread="parent", turn="turn", name="preToolUse",
                                         status=status, id=digest("pre"), startedAt=1, scope="turn", displayOrder=0,
                                         handlerType="command", executionMode="sync", source="user",
                                         sourcePath=digest("/private/hooks.json")))

    def test_unmatched_hook_blocks_only_the_active_strict_participant(self):
        trace = evidence.Trace()
        trace.parent = "parent"
        connection = author.client.Client(Mock(), observe=trace)
        connection.thread = "parent"
        run = dict(id="post", eventName="postToolUse", source="user", sourcePath="/hooks.json",
                   startedAt=1, displayOrder=0, handlerType="command", executionMode="sync",
                   scope="turn", status="completed")
        stop = dict(run, status="running", eventName="stop", id="stop")
        connection.handlers = {"postToolUse": run, "stop": stop}

        def submit(prompt):
            trace(dict(method="turn/started", params={"threadId": "parent", "turn": {"id": "turn"}}))
            for method, hook in (("hook/started", dict(run, status="running", id="other", startedAt=2)),
                                 ("hook/completed", run),
                                 ("hook/started", stop)):
                message = dict(method=method, params=dict(threadId="parent", turnId="turn", run=hook))
                connection.process.stdout.readline.return_value = artifacts.canonical(message)
                connection._receive()

        with tempfile.TemporaryDirectory() as work:
            session = author.Author("timmy", Path(work) / "private/review", submit, trace)
            receipt = session.run("task", {})
        self.assertEqual(receipt["result"]["status"], "BLOCKED")
        self.assertIn("postToolUse", receipt["result"]["reason"])
        self.assertNotIn("quota", receipt)
        self.assertEqual(receipt["events"][0]["method"], "turn/started")
        self.assertEqual([event["startedAt"] for event in receipt["events"][1:]], [2, 1, 1])

    def test_unpaired_hook_requires_an_observed_active_parent(self):
        for parent, running in ((None, "parent"), ("parent", "child")):
            with self.subTest(parent=parent, running=running):
                trace = evidence.Trace()
                trace.parent = parent

                def submit(prompt):
                    trace(dict(method="turn/started", params={"threadId": running, "turn": {"id": "turn"}}))
                    raise author.client.UnpairedHook("stop before postToolUse completed")

                session = author.Author("timmy", Path.cwd() / "scratch/review", submit, trace)
                with self.assertRaises(author.client.UnpairedHook):
                    session.run("task", {})

    def test_lost_connection_during_turn_is_not_a_participant_failure(self):
        trace = evidence.Trace()

        def submit(prompt):
            trace(dict(method="turn/started", params={"threadId": "parent", "turn": {"id": "turn"}}))
            raise ValueError("connection closed")

        session = author.Author("vanilla", Path.cwd() / "scratch/review", submit, trace)
        with self.assertRaisesRegex(ValueError, "connection closed"):
            session.run("task", {})

    def test_lost_stop_confirmation_is_not_a_participant_failure(self):
        trace = evidence.Trace()

        def submit(prompt):
            event = {"threadId": "parent", "turn": {"id": "turn", "status": "completed"}}
            trace(dict(method="turn/started", params=event))
            trace(dict(method="turn/completed", params=event))
            raise ValueError("lost confirmation")

        session = author.Author("timmy", Path.cwd() / "scratch/review", submit, trace)
        with self.assertRaisesRegex(ValueError, "lost confirmation"):
            session.run("task", {})

    def test_incomplete_turns_are_not_participant_failures(self):
        for outcome in ({"status": "interrupted"}, {"status": "failed", "error": {
                "message": "request failed", "codexErrorInfo": "rateLimitExceeded"}}):
            with self.subTest(outcome=outcome):
                trace = evidence.Trace()
                trace.parent = "parent"

                def submit(prompt):
                    trace(dict(method="turn/completed", params={
                        "threadId": "parent", "turn": {"id": "turn", **outcome}}))
                    return {"status": "BLOCKED"}

                session = author.Author("vanilla", Path.cwd() / "scratch/review", submit, trace)
                self.assertEqual(session.run("task", {})["quota"], "interrupted")

    def test_usage_is_delta_per_thread_and_per_stage(self):
        trace = evidence.Trace()
        trace.parent = "parent"
        for stage, total in enumerate((16, 33), 1):
            trace.reset()
            trace(dict(method="thread/tokenUsage/updated", params={
                "threadId": "parent", "tokenUsage": {"total": {"inputTokens": total, "outputTokens": stage}},
            }))
            self.assertEqual(trace.costs(1)["author"]["input_tokens"], 16 if stage == 1 else 17)
            self.assertEqual(trace.costs(1)["author"]["output_tokens"], 1)

    def test_quality_gate_reports_actual_change_between_two_verified_trees(self):
        trace = evidence.Trace()
        observed = {"baseline_key": "original", "inputs": {"candidate": "patched"}, "attempt": 2,
                    "baseline_results": [{"id": "total", "status": "FAIL"}],
                    "results": [{"id": "total", "status": "PASS"}]}
        trace.checks.extend([observed, observed])
        before, after = trace.phases()
        self.assertEqual((before["snapshot"], after["snapshot"]), ("original", "patched"))
        self.assertEqual(before["cases"], {"total": False})
        self.assertEqual(after["cases"], {"total": True})
        self.assertEqual(before["signals"], ["total"])
        self.assertFalse(after["signals"])

    def test_only_a_complete_check_on_the_accepted_attempt_confirms_review_and_stop(self):
        trace = evidence.Trace()
        check = dict(run="r", key="k", attempt=2, inputs={"candidate": "current"}, status="PASS",
                     required=["build", "tests"], results=[
                         dict(id="build", status="PASS", evidence={"ok": True}),
                         dict(id="tests", status="PASS", evidence={"ok": True})])
        receipt = dict(run="r", key="k", attempt=2, candidate="current", status="PASS", stop="accepted",
                       reviewers=list("abcd"), checks=artifacts.digest(check))
        trace.checks.extend([check, dict(check, attempt=3, results=check["results"][:1])])
        observed = trace.gate(receipt)
        self.assertEqual([observed[field] for field in ("check", "review", "final", "stop")], ["PASS"] * 4)
        for field, value in (("run", "old"), ("key", "old"), ("attempt", 1), ("candidate", "old"),
                             ("checks", "different"), ("reviewers", list("abcc"))):
            with self.subTest(field=field):
                observed = trace.gate({**receipt, field: value})
                self.assertNotEqual(observed.get("stop"), "PASS")
                self.assertNotEqual(observed.get("final"), "PASS")
                if field != "reviewers":
                    self.assertNotEqual(observed.get("check"), "PASS")

    def test_blocked_author_keeps_a_red_check_only_on_the_current_project(self):
        trace = evidence.Trace()
        check = dict(run="r", key="k", attempt=2, inputs={"candidate": "first"}, status="FAIL",
                     required=["build", "tests"], results=[
                         dict(id="build", status="PASS", evidence={"ok": True}),
                         dict(id="tests", status="FAIL", evidence={"failed": ["balance"]})])
        trace.checks.append(check)
        root = Path("offline-root")
        state = dict(run="r", key="k", attempt=2, root=str(root), session="s", result=check)
        session = author.Author("timmy", root, None, trace)
        with patch.object(author, "Store") as store, patch.object(author, "registry", return_value=[
                {"root": str(root)}]), patch.object(author.snapshot, "fingerprint") as fingerprint:
            store.return_value.read.return_value = state
            fingerprint.return_value = "first"
            self.assertEqual(session._gate({"status": "BLOCKED", "run": "r"})["check"], "FAIL")
            fingerprint.return_value = "second"
            self.assertEqual(session._gate({"status": "BLOCKED", "run": "r"}), {})

    def test_blocked_author_only_reports_votes_bound_to_the_same_check(self):
        from integrations.codex.gate.session import Observation
        from integrations.codex.gate.turn import Turn

        state = dict(run="r", revision=8, key="key", attempt=2, result={"status": "PASS"}, session="s")
        for phase in (author.INITIAL, author.FINAL):
            with self.subTest(phase=phase):
                turn = Turn("r", "project", admission=author.review_binding(state))
                review = author.ReviewSession(gate=turn, turn="parent", skip=False)
                store = MagicMock()
                for current in (author.INITIAL, author.FINAL):
                    for role in ("timmy_reviewer", "timmy_architect"):
                        child = current + role
                        review.launch(role, "", "", 0)
                        review.apply(Observation("start", role, child, "turn"))
                        verdict = "CHANGES" if current == phase and role == "timmy_architect" else "PASS"
                        review.apply(Observation("finish", role, child, "turn", verdict))
                    review.settle()
                    if current == phase:
                        break
                store.read_review.return_value = review.dump()
                expected = {"review": "CHANGES"} if phase == author.INITIAL else {"review": "PASS", "final": "CHANGES"}
                self.assertEqual(author._review_votes(store, state), expected)
                self.assertEqual(author._review_votes(store, {**state, "attempt": 3}), {})
                review.launch("timmy_reviewer", "", "", 0)
                store.read_review.return_value = review.dump()
                self.assertNotIn("CHANGES", author._review_votes(store, state).values())
