"""Проверить синтаксис опубликованных фрагментов без сборки и запуска кода."""

import argparse
import ast
import re
import runpy
import subprocess
from collections import Counter
from functools import cache
from pathlib import Path

RUN = runpy.run_path(str(Path(__file__).with_name("experiment.py")))
PARSERS = {
    "go": ("gofmt",),
    "javascript": ("node", "--check", "--input-type=module"),
    "rust": (
        "rustfmt",
        "--edition",
        "2021",
        "--emit",
        "stdout",
        "--config",
        "skip_children=true",
    ),
    "sh": ("sh", "-n"),
}
FILE_HEADER = re.compile(r"^// [\w./-]+\.(?:go|js)[ \t]*$", re.M)


@cache
def tree_parser(language):
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    import tree_sitter_java

    grammar = {"cpp": tree_sitter_cpp, "java": tree_sitter_java}[language]
    return Parser(Language(grammar.language()))


def fragments(case, code):
    if case.language in ("go", "javascript"):
        # Несколько файлов в ответе разделены комментариями с путём.
        yield from (part for part in FILE_HEADER.split(code) if part.strip())
    elif case.key == "C03":
        # Метод с квалификатором ссылки и клиент даны без окружающего класса и функции.
        parts = re.split(r"^// (?:test|тест)\s*$", code, maxsplit=1, flags=re.M | re.I)
        if len(parts) == 1:
            yield code
            return
        members, client = parts
        yield "class Concert {\n" + members + "\n};\nvoid Test() {\n" + client + "\n}"
    else:
        yield code


def parse(language, text):
    source = text + "\n"
    if language == "python":
        ast.parse(source)
    elif language in ("cpp", "java"):
        tree = tree_parser(language).parse(source.encode("utf-8"))
        if tree.root_node.has_error:
            raise SyntaxError("Tree-sitter обнаружил ошибку")
    else:
        result = subprocess.run(
            PARSERS[language],
            input=source,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        if result.returncode:
            raise SyntaxError(result.stderr[:200])


def check_group(group, answers=None):
    counts = Counter()
    for number, case in group.items():
        code = (
            case.code if answers is None else RUN["BLOCK"].fullmatch(answers[number])[3]
        )
        parts = list(fragments(case, code))
        if not parts:
            raise ValueError(f"{case.key} — нет кода")
        for part in parts:
            try:
                parse(case.language, part)
            except SyntaxError as error:
                raise ValueError(f"{case.key} — {error}") from error
        counts[case.language] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    runs = parser.add_mutually_exclusive_group()
    runs.add_argument("--initial", dest="run", action="store_const", const="INITIAL")
    runs.add_argument("--middle", dest="run", action="store_const", const="MIDDLE")
    runs.add_argument("--focus", dest="run", action="store_const", const="FOCUSED")
    parser.set_defaults(run="PUBLISHED")
    args = parser.parse_args()
    directory = RUN[args.run]
    groups = RUN["packets"](RUN["read_cases"]())
    if directory == RUN["FOCUSED"]:
        groups = RUN["focus_group"](groups)
    for arm in ("exam", *RUN["ARMS"]):
        counts = Counter()
        for name, group in groups.items():
            responses = None
            if arm != "exam":
                text = RUN["participant_text"](directory, arm, name)
                responses = RUN["read_responses"](text, group)
            counts.update(check_group(group, responses))
        print(arm, counts.total(), dict(counts))


if __name__ == "__main__":
    main()
