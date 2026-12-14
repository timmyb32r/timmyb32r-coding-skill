"""Проверка всех блоков в Markdown. Фрагменты подаются на stdin, без выполнения."""

import re
import shutil
import subprocess
import tempfile
import textwrap
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# В C09 намеренно различается порядок include. Сортировка сломала бы пример.
CLANG_STYLE = (
    "{BasedOnStyle: LLVM, IndentWidth: 4, AccessModifierOffset: -4, "
    "ColumnLimit: 80, ContinuationIndentWidth: 4, "
    "AllowShortFunctionsOnASingleLine: Empty, PointerAlignment: Left, "
    "SortIncludes: Never, IncludeBlocks: Preserve, ReflowComments: Never, "
    "SortUsingDeclarations: Never, BreakTemplateDeclarations: Yes, "
    "SeparateDefinitionBlocks: Always}"
)
RUSTFMT = (
    "rustfmt",
    "--edition",
    "2021",
    "--emit",
    "stdout",
    "--config",
    "max_width=80,skip_children=true",
)
FENCE = re.compile(r"^```([a-z0-9+#_-]+)\n(.*?)^```$", re.M | re.S)
RULE = re.compile(r'^<a id="(?:example-)?([a-z]+\d+)"></a>$', re.M)


@dataclass(frozen=True)
class Sample:
    name: str
    line: int
    rule: str
    language: str
    code: str

    def error(self, detail, offset=0):
        return ValueError(
            f"{self.name}, строка {self.line + offset} ({self.rule}) — {detail}"
        )


def samples(name, text):
    # Не пропускаем неизвестный язык, отступ перед ограждением или оборванный блок.
    previous = 0
    for match in FENCE.finditer(text):
        gap = text[previous : match.start()]
        if re.search(r"^[ \t]*(?:```|~~~)", gap, re.M):
            raise ValueError(
                f"{name} — проверь начало блока кода перед строкой {text.count(chr(10), 0, match.start()) + 1}"
            )
        ids = RULE.findall(text[: match.start()])
        yield Sample(
            name,
            text.count("\n", 0, match.start(2)) + 1,
            ids[-1].upper() if ids else "пример",
            match[1],
            match[2],
        )
        previous = match.end()
    if re.search(r"^[ \t]*(?:```|~~~)", text[previous:], re.M):
        raise ValueError(f"{name} — проверь ограждения и метки языков")


def run_tool(command, code, directory):
    tool = command[0]
    executable = shutil.which(tool)
    if not executable and tool == "clang-format":
        for prefix in ("/opt/homebrew/opt/llvm", "/usr/local/opt/llvm"):
            executable = shutil.which(str(Path(prefix) / "bin" / tool))
            if executable:
                break
    if not executable:
        raise ValueError(f"для проверки нужен {tool}")
    result = subprocess.run(
        [executable, *command[1:]],
        input=code,
        encoding="utf-8",
        capture_output=True,
        cwd=directory,
        timeout=15,
    )
    if result.returncode:
        raise ValueError(f"{tool} не смог разобрать фрагмент")
    return result.stdout


def rust_fragment(code, directory):
    # Смешанные примеры из объявления и вызова допустимы только внутри функции.
    try:
        return run_tool(RUSTFMT, code, directory)
    except ValueError:
        start = "fn example() {\n"
        end = "}\n"
        wrapped = run_tool(RUSTFMT, start + code + end, directory)
        if not wrapped.startswith(start) or not wrapped.endswith(end):
            raise ValueError("rustfmt — проверь границы фрагмента")
        return textwrap.dedent(wrapped[len(start) : -len(end)])


def shell_commands(code):
    # В справочнике используются только списки команд и простые продолжения.
    lines = []
    continued = False
    for raw in code.splitlines():
        line = raw.strip()
        if not line and continued:
            raise ValueError("пустая строка внутри команды")
        lines.append(("    " if continued else "") + line)
        continued = line.endswith(("&&", "||", "|", "\\"))
    if continued:
        raise ValueError("незавершённая команда")
    return "\n".join(lines) + "\n"


@lru_cache(maxsize=512)
def format_code(language, code):
    with tempfile.TemporaryDirectory() as work:
        if language == "go":
            return run_tool(("gofumpt",), code, work)
        if language in {"cpp", "java", "javascript"}:
            extension = "js" if language == "javascript" else language
            return run_tool(
                (
                    "clang-format",
                    "--style=" + CLANG_STYLE,
                    "--assume-filename=example." + extension,
                ),
                code,
                work,
            )
        if language == "rust":
            return rust_fragment(code, work)
        if language == "python":
            return run_tool(
                (
                    "ruff",
                    "format",
                    "--isolated",
                    "--no-cache",
                    "--line-length",
                    "80",
                    "--stdin-filename",
                    "example.py",
                    "-",
                ),
                code,
                work,
            )
        if language == "sh":
            run_tool(("sh", "-n"), code, work)
            return shell_commands(code)
        if language in ("text", "pseudo"):
            # Деревья файлов показываем с шагом в два пробела.
            depth = 0
            for line in code.splitlines():
                indent = len(line) - len(line.lstrip(" "))
                if indent % 2 or indent > depth + 2:
                    raise ValueError("проверь уровни вложенности текстовой схемы")
                depth = indent
            return code
        raise ValueError(f"добавь проверку формата для языка {language}")


def expected_code(sample):
    code = sample.code
    if not code.strip() or code[0].isspace() or code.endswith("\n\n"):
        raise sample.error("начни с первой колонки и убери пустые строки по краям")
    for offset, line in enumerate(code.splitlines()):
        if line != line.rstrip():
            raise sample.error("пробелы или табуляция в конце строки", offset)
        if re.match(r"[ \t]*[^\S \t]", line):
            raise sample.error("нестандартный пробельный символ в отступе", offset)
        if sample.language != "go" and "\t" in line:
            raise sample.error("ожидаются пробелы вместо табуляции", offset)
    try:
        return format_code(sample.language, code)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise sample.error(str(exc)) from exc


def check_document(name, text):
    count = 0
    for sample in samples(name, text):
        count += 1
        expected = expected_code(sample)
        if sample.code != expected:
            offset = next(
                (
                    i
                    for i, (real, correct) in enumerate(
                        zip(sample.code.splitlines(), expected.splitlines())
                    )
                    if real != correct
                ),
                0,
            )
            raise sample.error(f"проверь форматирование {sample.language}", offset)
    return count
