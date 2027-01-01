"""Identify tests disabled by the publisher before any executable assertion."""

from pathlib import Path
import re


_STORAGE_IMPORT = re.compile(rb'"([^"\n]*/pkg/providers/s3/(?:s3recipe|v1/recipe))"')
_STORAGE_CALL = re.compile(rb"\bPrepareS3\s*\(")


def storage_packages(files):
    """Find the original packages using a shipped recipe with an offline endpoint."""
    packages = {}
    for path, source in files.items():
        if not path.endswith("_test.go") or not _STORAGE_CALL.search(source):
            continue
        imported = _STORAGE_IMPORT.search(source)
        if not imported:
            continue
        manifest = files.get("go.mod", b"")
        module = re.search(rb"(?m)^module\s+(\S+)", manifest)
        if not module or not imported[1].startswith(module[1] + b"/"):
            raise ValueError(f"Unknown storage recipe for {path}")
        directory = imported[1].removeprefix(module[1] + b"/").decode()
        recipe = files.get(f"{directory}/recipe.go", b"")
        if b"S3MDS_PORT" not in recipe or not _STORAGE_CALL.search(recipe):
            raise ValueError(f"Missing offline storage recipe for {path}")
        package = re.search(rb"(?m)^package\s+(\w+)\b", source)
        if not package:
            raise ValueError(f"Missing package declaration in {path}")
        owner = Path(path).parent.as_posix()
        packages[owner] = package[1].removesuffix(b"_test")
    return packages


def disabled_tests(source: str) -> set[str]:
    """Only unconditional, first-statement skips in the trusted upstream suite are inactive."""
    pattern = (r"(?m)^func (Test\w+)\(t \*testing.T\) \{\n"
               r"(?:[ \t]*//[^\n]*\n)*[ \t]*t\.Skip\(")
    return set(re.findall(pattern, source))
