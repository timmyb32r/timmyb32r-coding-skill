"""Public project profiles and the single client supplied by the isolated tester."""
import ast
import re
from pathlib import PurePosixPath

MAX_CLIENT_BYTES = 4096


def enabled(profile):
    return bool(profile and profile.get("adapter") == profile.get("fixture") == "project"
                and profile.get("transport") == "mcp")


def pinned_image(value):
    return isinstance(value, str) and re.fullmatch(r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[a-f0-9]{64}", value) is not None


def validate_profile(profile):
    if "project" not in (profile.get("adapter"), profile.get("fixture")):
        return
    interface = profile.get("public_interface")
    if (not enabled(profile) or profile.get("allowed_args") != []
            or not isinstance(interface, str) or not interface.strip()):
        raise ValueError("project requires MCP, a public interface and no CLI arguments")
    tests = profile.get("required_tests")
    if (not isinstance(tests, list) or not all(isinstance(name, str) and name for name in tests)
            or len(set(tests)) != len(tests)):
        raise ValueError("expected distinct project test names")
    entry = profile.get("entry")
    if not isinstance(entry, str) or not entry or PurePosixPath(entry).as_posix() != entry:
        raise ValueError("expected a relative project entry")
    if profile.get("language") == "go":
        extra = profile.get("client_entries", [])
        if not isinstance(extra, list) or any(not isinstance(path, str) or path == "." for path in extra):
            raise ValueError("expected additional Go package paths")
        paths = [entry, *extra]
        if len(set(paths)) == len(paths) and all(
            path == "." or all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part) for part in path.split("/"))
            for path in paths
        ):
            return
    if profile.get("language") == "python" and entry.endswith(".py") and "client_entries" not in profile:
        if all(part.isidentifier() for part in entry.removesuffix(".py").split("/")):
            return
    raise ValueError("expected a Go package or Python module in the project")


def python_module(entry):
    return entry.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def validate_client(profile, args):
    if (not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str)
            or not args[0].strip() or "\0" in args[0] or len(args[0].encode()) > MAX_CLIENT_BYTES):
        raise ValueError("expected one bounded client source")
    source = args[0]
    if profile["language"] == "go":
        if not re.search(r"(?m)^\s*package\s+main\b", source):
            raise ValueError("expected a Go main package")
        return
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError) as error:
        raise ValueError("invalid Python client") from error
    module = python_module(profile["entry"])
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(alias.name == module for alias in node.names):
            return
        if isinstance(node, ast.ImportFrom) and not node.level:
            if node.module == module or any(f"{node.module}.{alias.name}" == module for alias in node.names):
                return
        if _runs_script(node, profile["entry"]):
            return
    raise ValueError("client must import the public module or run the approved script")


def _runs_script(node, entry):
    if (not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute)
            or not isinstance(node.func.value, ast.Name) or node.func.value.id != "subprocess"
            or node.func.attr != "run" or not node.args or not isinstance(node.args[0], (ast.List, ast.Tuple))):
        return False
    args = node.args[0].elts
    return (len(args) >= 3 and isinstance(args[0], ast.Attribute) and args[0].attr == "executable"
            and isinstance(args[0].value, ast.Name) and args[0].value.id == "sys"
            and isinstance(args[1], ast.Constant) and args[1].value == "-B"
            and isinstance(args[2], ast.Constant) and args[2].value == entry)
