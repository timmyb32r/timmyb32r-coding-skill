"""Load pinned Exercism exercises and grade them with the prior local sandboxes."""

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path
from threading import Lock

BENCHMARK = Path(os.environ.get('TIMMY_BENCHMARK', Path(__file__).resolve().parents[1]))
LOCAL_SOURCES = Path(os.environ.get('TIMMY_DIAGNOSTIC_SOURCES', Path.home() / '.cache/timmy-diagnostic'))
GO_GRADER = Path(__file__).with_name('go_compile.py')
TRACKS = {
    'ex-python': ('python', 'external', 'd7173aa802eb07e9632c067df95422edd060bb3c', 130),
    'ex-go': ('go', 'extgo', '514d499c3d7ea7e9d03fc52fbe6774cbc6a5e0b3', 139),
}


# Fixed suite exclusion applies equally to reference and candidate official checks.
GO_OFFICIAL_EXCLUDED_TESTS = {"paasio": "TestMultiThreaded"}


_GRADER_LOCK = Lock()


def _graders():
    with _GRADER_LOCK:
        return _load_graders()


@cache
def _load_graders():
    search_path = sys.path[:]
    try:
        sys.path[:0] = [str(BENCHMARK / 'try05'), str(BENCHMARK / 'try01')]
        import fx
        import python_grade

        spec = importlib.util.spec_from_file_location('diagnostic_go_grader', GO_GRADER)
        go_grade = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(go_grade)
    finally:
        sys.path[:] = search_path
    return fx, python_grade, go_grade


def load_tasks():
    tasks = []
    for group, (lang, directory, expected_revision, expected_count) in TRACKS.items():
        repo = LOCAL_SOURCES / directory
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
        changes = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=repo)
        if revision != expected_revision or changes:
            raise RuntimeError(f'Exercism checkout has changed: {repo}')
        practice = json.loads((repo / 'config.json').read_text())['exercises']['practice']
        slugs = [exercise['slug'] for exercise in practice if exercise.get('status') in (None, 'active')]
        if len(set(slugs)) != expected_count or len(slugs) != expected_count:
            raise RuntimeError(f'Unexpected active exercise count for {group}: {len(slugs)}')
        tasks.extend(
            dict(id=f'{group}-{slug}', group=group, lang=lang, slug=slug, stages=1, revision=revision)
            for slug in slugs
        )
    tasks.append(dict(id='fx-original', group='fx', lang='go', stages=1))
    return tasks


def _exercise(task):
    return LOCAL_SOURCES / TRACKS[task['group']][1] / 'exercises' / 'practice' / task['slug']


def _files(exercise):
    return json.loads((exercise / '.meta/config.json').read_text())['files']


def stage(task, number):
    if number != 1:
        raise ValueError(f'{task["id"]} has exactly one stage')
    if task['group'] == 'fx':
        fx, _, _ = _graders()
        starter = {
            name: (fx.FIXTURE / name).read_text()
            for name in ('contract.go', 'go.mod', 'go.sum')
        }
        requirement = (
            fx.prompt()
            + '\nAdd only implementation.go and implementation_test.go. '
            'Keep contract.go, go.mod, and go.sum byte-for-byte unchanged; '
            'you may include those originals in the returned workspace.'
        )
        return dict(requirement=requirement, files=starter)

    exercise = _exercise(task)
    metadata = _files(exercise)
    editable, = metadata['solution']
    starter = {
        name: (exercise / name).read_text()
        for name in [editable, *metadata.get('editor', [])]
    }
    instructions = [
        path.read_text()
        for path in (exercise / '.docs/instructions.md', exercise / '.docs/instructions.append.md')
        if path.is_file()
    ]
    tests_name = 'diagnostic_test.go' if task['lang'] == 'go' else 'test_main.py'
    instructions.append(
        f'Keep the public API from the exercise. Replace {editable} and supply your tests in '
        f'{tests_name}. Preserve other starter files. Use the standard library only.'
    )
    return dict(requirement='\n\n'.join(instructions), files=starter)


def _result(passed, expected, compiled, selftest, logs=()):
    failures = sorted(set(expected) - set(passed))
    summary = f'Official failures: {", ".join(failures) or "none"}. Candidate tests pass: {selftest}.'
    return dict(passed=len(expected) - len(failures), total=len(expected), compiled=compiled,
                selftest=selftest, log='\n'.join([summary, *logs]))


_PYTHON_TEST_RUNNER = """
import os
import sys
import unittest

report = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)
sys.path.append(os.getcwd())
filename, module = sys.argv[1:]
with open(filename, "rb") as source:
    compile(source.read(), filename, "exec")
print("compiled", file=report, flush=True)

class Result(unittest.TestResult):
    passed = False

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed = True
        print(test.id(), file=report, flush=True)

result = unittest.defaultTestLoader.loadTestsFromName(module).run(Result())
for _, detail in result.failures + result.errors:
    print(detail, file=sys.stderr)
if result.wasSuccessful() and result.passed:
    print("passed", file=report, flush=True)
"""


def _python_run(command, root, filename, module):
    try:
        run = subprocess.run(
            [*command, '-I', '-c', _PYTHON_TEST_RUNNER, filename, module],
            cwd=root, env={}, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
    except subprocess.TimeoutExpired as error:
        return set((error.stdout or b'').decode(errors='replace').splitlines()), 'Python test timed out'
    output = set(run.stdout.decode(errors='replace').splitlines())
    if run.returncode:
        output.discard('passed')
    return output, run.stderr[-2400:].decode(errors='replace')


def _python_expected(official):
    return {
        f'{official.stem}.{cls.name}.{method.name}'
        for cls in ast.parse(official.read_bytes()).body
        if isinstance(cls, ast.ClassDef)
        for method in cls.body
        if isinstance(method, ast.FunctionDef) and method.name.startswith('test_')
        and not any(
            ast.unparse(decorator).startswith('unittest.skip(')
            for decorator in method.decorator_list
        )
    }


def _grade_python(exercise, metadata, files, grader):
    implementation, = metadata['solution']
    tests_name = 'test_main.py'
    tests_sources = [exercise / name for name in metadata['test']]
    official = next(path for path in tests_sources if path.name == f'{Path(implementation).stem}_test.py')
    expected = _python_expected(official)
    if not expected:
        raise RuntimeError(f'No official test names in {official}')
    with tempfile.TemporaryDirectory() as path:
        root = Path(path).resolve()
        (root / implementation).write_text(files.get(implementation, ''))
        command = grader.scb._sandbox(root, [])
        for source in tests_sources:
            shutil.copyfile(source, root / source.name)
        outcomes, log = _python_run(command, root, implementation, official.stem)
        for source in tests_sources:
            (root / source.name).unlink()
        own = set()
        own_log = ''
        if files.get(tests_name, '').strip():
            (root / tests_name).write_text(files[tests_name])
            own, own_log = _python_run(command, root, implementation, Path(tests_name).stem)
    return {**_result(outcomes, expected, 'compiled' in outcomes, 'passed' in own, [log, own_log]),
            'suite_ok': 'passed' in outcomes}


def _go_execution(binary, *, include_parents=False, pattern='', skip=''):
    fx, _, _ = _graders()
    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryFile() as output:
        work = Path(scratch).resolve()
        command = [
            '/usr/bin/sandbox-exec',
            '-D', f'BIN={binary}',
            '-D', f'WORK={work}',
            '-p', fx._SANDBOX,
            str(binary), '-test.v=test2json', '-test.timeout=15s',
            f'-test.run={pattern}', f'-test.skip={skip}',
        ]
        try:
            run = subprocess.run(
                command, cwd=work, env={'HOME': str(work), 'TMPDIR': str(work)},
                stdin=subprocess.DEVNULL, stdout=output, stderr=output, timeout=60,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('Host did not finish starting or stopping Go test process within 60 seconds') from error
        output.seek(0)
        log = output.read(1 << 20).decode(errors='replace')
    if log.startswith('sandbox-exec:'):
        raise RuntimeError(log[:1024])
    events = re.findall(r'(?m)^\x16 *--- (PASS|FAIL|SKIP): (Test\S+)', log)
    parents = {name.rsplit('/', 1)[0] for _, name in events if '/' in name}
    passed = {name for status, name in events if status == 'PASS'}
    if not include_parents:
        passed -= parents
    return run.returncode == 0 and bool(passed), passed, log.replace('\x16', '')[-2400:]


def _go_official_names(exercise, metadata):
    names = list(metadata['test'])
    if 'cases_test.go' not in names and (exercise / 'cases_test.go').is_file():
        # Two pinned upstream configurations omit a tracked case table that
        # their tests import. Never let a local untracked file extend the suite.
        tracked = subprocess.run(
            ['git', 'ls-files', '--error-unmatch', '--', 'cases_test.go'],
            cwd=exercise, capture_output=True,
        )
        if tracked.returncode:
            raise RuntimeError('Unpinned Go test case table')
        names.append('cases_test.go')
    return names


def _go_run(exercise, metadata, implementation, candidate_tests=None):
    if not implementation.strip() or candidate_tests == '':
        return False, False, set(), []
    _, _, grader = _graders()
    logs = []
    with tempfile.TemporaryDirectory() as path:
        root = Path(path).resolve()
        # Toolchain 1.26 is installed locally; the pinned tests use no 1.27 features.
        module = (exercise / 'go.mod').read_text().replace('go 1.27', 'go 1.26')
        (root / 'go.mod').write_text(module)
        (root / metadata['solution'][0]).write_text(implementation)
        for name in metadata.get('editor', []):
            shutil.copyfile(exercise / name, root / name)
        if candidate_tests is None:
            for name in _go_official_names(exercise, metadata):
                shutil.copyfile(exercise / name, root / name)
        else:
            (root / 'diagnostic_test.go').write_text(candidate_tests)
        if not grader._compile(root, diagnostics=logs):
            return False, False, set(), logs
        excluded = GO_OFFICIAL_EXCLUDED_TESTS.get(exercise.name) if candidate_tests is None else None
        skip = f'^{re.escape(excluded)}$' if excluded else ''
        ok, passed, log = _go_execution(root / 'suite', skip=skip)
        logs.append(log)
    return True, ok, passed, logs


@cache
def _go_expected(exercise):
    metadata = _files(exercise)
    example, = metadata['example']
    compiled, ok, passed, logs = _go_run(exercise, metadata, (exercise / example).read_text())
    # _go_run excludes the Paasio hardware-dependent runtime check before executing.
    expected = passed
    if not compiled or not ok or not expected:
        raise RuntimeError(f'Official reference failed for {exercise.name}: {logs}')
    return expected


def _grade_fx(files, fx):
    os.environ.setdefault('GOMODCACHE', str(LOCAL_SOURCES / 'data/cache/go'))
    os.environ.setdefault('GOCACHE', str(LOCAL_SOURCES / 'data/cache/gobuild'))
    with tempfile.TemporaryDirectory() as path:
        root = Path(path).resolve()
        candidate = root / 'candidate'
        candidate.mkdir()
        implementation = candidate / 'implementation.go'
        own_tests = candidate / 'implementation_test.go'
        implementation.write_text(files.get(implementation.name, ''))
        own_tests.write_text(files.get(own_tests.name, ''))

        environment = root / 'environment'
        environment.mkdir()
        if not fx._compile(environment, fx.FIXTURE / 'environment_test.go'):
            raise RuntimeError('Original Uber Fx grader environment did not compile')
        ready, _, environment_log = _go_execution(
            environment / 'suite', pattern='^TestEnvironment$'
        )
        if not ready:
            raise RuntimeError(f'Original Uber Fx grader environment failed: {environment_log}')

        official = root / 'official'
        official.mkdir()
        compiled = fx._compile(official, implementation, fx.FIXTURE / 'behavior_test.go')
        passed_groups = []
        logs = []
        if compiled:
            for group in fx.GROUPS:
                name = f'Test{group.capitalize()}'
                ok, passed, log = _go_execution(
                    official / 'suite', include_parents=True, pattern=f'^{name}$'
                )
                logs.append(f'{group}: {log}')
                if ok and name in passed:
                    passed_groups.append(group)

        own = root / 'own'
        own.mkdir()
        selftest = False
        if fx._compile(own, implementation, own_tests):
            selftest, _, log = _go_execution(own / 'suite', pattern='^Test')
            logs.append(f'Candidate tests: {log}')

    return _result(passed_groups, fx.GROUPS, compiled, selftest, logs)


def _grade(task, number, files):
    if number != 1:
        raise ValueError(f'{task["id"]} has exactly one stage')
    fx, python_grade, _ = _graders()
    if task['group'] == 'fx':
        return _grade_fx(files, fx)
    exercise = _exercise(task)
    metadata = _files(exercise)
    if task['lang'] == 'python':
        return _grade_python(exercise, metadata, files, python_grade)
    expected = _go_expected(exercise)
    implementation = files.get(metadata['solution'][0], '')
    compiled, suite_ok, passed, logs = _go_run(exercise, metadata, implementation)
    _, selftest, _, test_logs = _go_run(
        exercise, metadata, implementation, files.get('diagnostic_test.go', '').strip()
    )
    return {**_result(passed, expected, compiled, selftest, [*logs, *test_logs]), 'suite_ok': suite_ok}



def grade(task, number, files):
    if task['group'] == 'fx':
        allowed = {'implementation.go', 'implementation_test.go'}
    else:
        solution, = _files(_exercise(task))['solution']
        test = 'diagnostic_test.go' if task['lang'] == 'go' else 'test_main.py'
        allowed = {solution, test}
    starter = stage(task, number)['files']
    unexpected = sorted(
        name for name, text in files.items()
        if name not in allowed and starter.get(name) != text
    )
    if unexpected == ['go.mod'] and task['group'] == 'ex-go' and re.fullmatch(
        r'\s*module [\w./-]+\s+go [\d.]+\s*', files['go.mod']
    ):
        unexpected = []
    if unexpected:
        return {
            'status': 'invalid_submission',
            'log': f'Submission attempted to add or change unexpected files: {", ".join(unexpected)}.',
        }
    return _grade(task, number, files)
