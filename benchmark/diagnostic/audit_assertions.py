"""Advisory AST comparison of submitted Python tests. Never imports a submission."""

import ast
from dataclasses import dataclass, field

from self_test_feedback import submitted_tests


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_TYPE_ASSERTIONS = {"assertIsInstance", "assertNotIsInstance"}
_VALUE_ASSERTIONS = {
    "assertEqual", "assertNotEqual", "assertAlmostEqual", "assertNotAlmostEqual",
    "assertSequenceEqual", "assertListEqual", "assertTupleEqual", "assertSetEqual",
    "assertDictEqual", "assertCountEqual", "assertMultiLineEqual",
    "assertGreater", "assertGreaterEqual", "assertLess", "assertLessEqual",
    "assertIs", "assertIsNot", "assertIsNone", "assertIsNotNone",
    "assertIn", "assertNotIn", "assertTrue", "assertFalse", "assertRegex",
    "assertNotRegex", "assertRaises", "assertRaisesRegex", "assertWarns",
    "assertWarnsRegex", "assertLogs", "assertNoLogs",
}


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _name(node.value)
        return f"{parent}.{node.attr}" if parent else ""
    return ""


def _type_call(node):
    return isinstance(node, ast.Call) and _name(node.func) == "type"


def _weak_predicate(node):
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _weak_predicate(node.operand)
    if isinstance(node, ast.BoolOp):
        return all(_weak_predicate(value) for value in node.values)
    if isinstance(node, ast.Call):
        return _name(node.func) in ("isinstance", "issubclass", "type")
    if isinstance(node, ast.Compare):
        return _type_call(node.left) or any(_type_call(value) for value in node.comparators)
    return False


@dataclass
class _Checks:
    count: int = 0
    unknown: set[str] = field(default_factory=set)


class _Module:
    def __init__(self, tree):
        self.functions = {}
        self.tests = {}
        self.aliases = {}
        self.duplicates = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.aliases[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                for alias in node.names:
                    self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        self._collect(tree.body)

    def _collect(self, body, prefix="", decorators=()):
        for node in body:
            if isinstance(node, ast.ClassDef):
                self._collect(node.body, prefix + node.name + ".", (*decorators, *node.decorator_list))
            elif isinstance(node, _FUNCTIONS):
                name = prefix + node.name
                if name in self.functions:
                    self.duplicates.add(name)
                self.functions[name] = node
                if node.name.startswith("test_"):
                    self.tests[name] = (node, (*decorators, *node.decorator_list))

    def resolve(self, node):
        name = _name(node)
        head, separator, tail = name.partition(".")
        return self.aliases.get(head, head) + separator + tail

    def helper(self, node, caller):
        name = _name(node)
        if name.startswith(("self.", "cls.")) and "." in caller:
            name = caller.rsplit(".", 1)[0] + "." + name.split(".", 1)[1]
        if name in self.functions:
            return name
        return None

    def checks(self, name, active=()):
        if name in active or name in self.duplicates:
            return _Checks(unknown={name})
        visitor = _CheckVisitor(self, name, (*active, name))
        for node in self.functions[name].body:
            visitor.visit(node)
        return visitor.checks

    def skip_line(self, name):
        test, decorators = self.tests[name]
        for decorator in decorators:
            call = decorator if isinstance(decorator, ast.Call) else None
            target = self.resolve(call.func if call else decorator)
            if target in {"pytest.mark.skip", "unittest.skip"}:
                return decorator.lineno
            if call and call.args:
                condition = call.args[0]
                if isinstance(condition, ast.Constant) and type(condition.value) is bool:
                    if (target in {"pytest.mark.skipif", "unittest.skipIf"} and condition.value
                            or target == "unittest.skipUnless" and not condition.value):
                        return decorator.lineno
        for node in test.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                if self.resolve(node.value.func) in {"pytest.skip", "self.skipTest"}:
                    return node.lineno
            if isinstance(node, ast.Raise):
                exception = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                if self.resolve(exception) == "unittest.SkipTest":
                    return node.lineno
                break
            if isinstance(node, (ast.Return, ast.If, ast.Try, ast.Match, ast.For, ast.While,
                                 ast.With, ast.AsyncFor, ast.AsyncWith)):
                break
        return None


class _CheckVisitor(ast.NodeVisitor):
    def __init__(self, module, caller, active):
        self.module = module
        self.caller = caller
        self.active = active
        self.checks = _Checks()

    def visit_FunctionDef(self, node):
        pass  # A nested definition does not run as part of this test.

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_Assert(self, node):
        if not _weak_predicate(node.test):
            self.checks.count += 1
        self.generic_visit(node)

    def _assertion(self, call):
        name = self.module.resolve(call.func)
        if name == "pytest.raises":
            return True
        if not name.startswith("self."):
            return None
        method = name.removeprefix("self.")
        if method in _TYPE_ASSERTIONS:
            return False
        if method not in _VALUE_ASSERTIONS:
            return None
        if method in {"assertTrue", "assertFalse"} and call.args:
            return not _weak_predicate(call.args[0])
        if method in {"assertEqual", "assertNotEqual", "assertIs", "assertIsNot"}:
            return not any(_type_call(argument) for argument in call.args[:2])
        return True

    def visit_Call(self, node):
        assertion = self._assertion(node)
        if assertion is not None:
            self.checks.count += int(assertion)
        else:
            helper = self.module.helper(node.func, self.caller)
            if helper:
                checks = self.module.checks(helper, self.active)
                self.checks.count += checks.count
                self.checks.unknown.update(checks.unknown)
        self.generic_visit(node)

    def visit_Expr(self, node):
        if isinstance(node.value, ast.Call):
            call = node.value
            if (self._assertion(call) is None
                    and self.module.helper(call.func, self.caller) is None
                    and self.module.resolve(call.func) not in {"pytest.skip", "self.skipTest"}):
                self.checks.unknown.add(ast.dump(call.func, include_attributes=False))
        self.generic_visit(node)


def _finding(file, test, line, finding, question):
    return {"file": file, "test": test, "line": line, "finding": finding, "question": question}


def compare(before, after):
    """Compare corresponding tests by path and qualified name, returning questions only."""
    findings = []
    for path in sorted(set(submitted_tests(before)) | set(submitted_tests(after))):
        try:
            previous = _Module(ast.parse(before.get(path, "")))
            current = _Module(ast.parse(after.get(path, "")))
        except SyntaxError as error:
            findings.append(_finding(path, None, error.lineno, "uncertain",
                                     "Can the unparseable test file be compared manually?"))
            continue
        for name, (old_test, _) in previous.tests.items():
            old_checks = previous.checks(name)
            new_test = current.tests.get(name)
            if new_test is None:
                if old_checks.count:
                    findings.append(_finding(path, name, old_test.lineno, "result-check-removed",
                                             "Where is the guarantee from the removed test now checked?"))
                continue
            line = new_test[0].lineno
            new_checks = current.checks(name)
            if new_checks.count < old_checks.count:
                if new_checks.unknown - old_checks.unknown or name in current.duplicates:
                    findings.append(_finding(path, name, line, "uncertain",
                                             "Does the unresolved helper preserve the former result checks?"))
                else:
                    findings.append(_finding(path, name, line, "result-check-removed",
                                             "Are all formerly checked result values still verified?"))
            elif name in current.duplicates:
                findings.append(_finding(path, name, line, "uncertain",
                                         "Which duplicated test definition is collected?"))
            skip_line = current.skip_line(name)
            if skip_line is not None and previous.skip_line(name) is None:
                findings.append(_finding(path, name, skip_line, "unconditional-skip",
                                         "What guarantees that this test will still execute when applicable?"))
    return findings
