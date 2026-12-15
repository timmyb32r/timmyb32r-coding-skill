"""Review a chronological sequence of Go edits. Findings are prompts for review,
not proofs of behavior. Only code introduced during the session is tracked.
"""

import re

# First request, evidence in production code, behavior to recheck.
# Deliberately omit the superseded multiline, per-message Wait and 3D000 policies.
SIGNALS = {
    "E01": (
        (1, r"\btime_local\b", "вывод типа времени Nginx"),
        (1, r"\bupstream_status\b", "строковый тип составного статуса upstream"),
        (1, r"\bUnparsedPolicy\b", "обработка неразобранной записи"),
        (4, r"\b\w*UnexpectedField\w*\b", "политика лишних полей"),
    ),
    "E02": (
        (1, r"\b(?:EqualFold|ToLower|ToUpper)\b", "сопоставление без учёта регистра"),
        (
            1,
            r"\b(?:rune|RuneCountInString|DecodeRuneInString)\b",
            "позиции символов Unicode",
        ),
        (3, r"\bfunc\s+Plus\b", "повторение один или более раз"),
        (4, r"\bfunc\s+Star\b", "повторение с нуля"),
        (4, r"\bfunc\s+MatchCurlyBraces\b", "сопоставление фигурных скобок"),
    ),
    "E03": (
        (1, r"\bAsyncV2Push\s*\(", "асинхронная отправка в S3"),
        (1, r"\bQueueResult\b", "подтверждение смещений из результата приёмника"),
        (3, r"\bDone\s*\(\s*\)\s*<-\s*chan\b", "сигнал завершения очереди"),
    ),
    "L01": (
        (1, r"\b(?:StackTrace|StackFrames)\s*\(", "получение кадров ошибки"),
        (3, r'"(?:labels\.)?src_type"', "тип источника в журнале"),
        (3, r'"(?:labels\.)?dst_type"', "тип приёмника в журнале"),
        (
            5,
            r"\bUnwrap\s*\(\s*\)\s*\[\]error|\bmultierr\.Errors\s*\(",
            "разделение составной ошибки",
        ),
        (7, r"\brecover\s*\(", "защита от паники при журналировании"),
        (8, r'"(?:generic\.)?invalid_credentials"', "код неверного пароля"),
        (
            12,
            r'"(?:postgres\.)?replication_slot_permission_denied"',
            "отказ в доступе к слоту",
        ),
        (14, r'"labels\.folder_id"', "идентификатор каталога в журнале"),
        (
            16,
            r'"(?:postgres\.)?replication_slot_not_exist_no_tm_aux"',
            "диагностика отсутствия pg_tm_aux",
        ),
        (18, r'"(?:postgres\.)?ddl_lock_timeout"', "особая ошибка блокировки DDL"),
        (
            19,
            r'"(?:postgres\.)?connection_limit_too_low"',
            "лимит соединений при снимке",
        ),
        (
            20,
            r'"(?:postgres\.)?database_not_found"',
            "отдельная ошибка отсутствующей базы",
        ),
        (21, r'"(?:generic\.)?database_access_denied"', "отказ в доступе к базе"),
    ),
}

# A consumer can import its implementation. Check the reverse direction.
BOUNDARIES = {
    "E02": ("pkg/util/token_regexp/", r"/pkg/providers/"),
    "E03": ("pkg/parsequeue/", r"/pkg/providers/"),
    "L01": ("pkg/errors/", r"/pkg/providers/|/pkg/runtime/|github\.com/jackc/"),
}

PRIVATE_INTERFACE = re.compile(r"(?m)^type[ \t]+([a-z]\w*)[ \t]+interface\s*\{")
GO_TEXT = re.compile(
    r"""`[^`]*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/""", re.S
)
TEST = re.compile(r"(?m)^func\s+(Test[A-Z0-9_]\w*)\s*\(")
FUNCTION = re.compile(r"(?m)^func[ \t]+[^{\n]*\{[ \t]*\n")
IMPORT = re.compile(r"(?m)^import[ \t]+(?:\(([^)]*)\)|([^\n]+))")


def _bodies(source: str):
    """Compare substantial gofmt function bodies, ignoring names and indentation."""
    for match in FUNCTION.finditer(source):
        end = source.find("\n}", match.end())
        if end == -1:
            continue
        lines = tuple(
            line.strip()
            for line in source[match.end() : end].splitlines()
            if line.strip() not in ("", "{", "}")
        )
        if len(lines) >= 6 and len(set(lines)) >= 5:
            yield lines


def _imports(source: str, forbidden: str) -> set[str]:
    return {
        path
        for match in IMPORT.finditer(source)
        for path in re.findall(r'"([^"\n]+)"', match[1] or match[2])
        if re.search(forbidden, path)
    }


def _code(source: str) -> str:
    # Preserve literals for structured logging labels. Avoid interpreting
    # Go code in multiline fixtures as real declarations.
    def clean(match):
        text = match[0]
        if text.startswith("/"):
            return " "
        if text.startswith("`"):
            return '"' + text[1:-1].replace("\n", "\\n") + '"'
        return text

    return GO_TEXT.sub(clean, source)


def _unused_interface(code, directory, name):
    reference = re.compile(rf"\b{re.escape(name)}\b")
    occurrences = sum(
        len(reference.findall(source))
        for path, source in code.items()
        if path.rpartition("/")[0] == directory
    )
    return occurrences == 1  # The declaration itself.


def _evidence(chain_id: str, path: str, code: str) -> set[tuple]:
    if path.endswith("_test.go"):
        return {("test", name) for name in TEST.findall(code)}

    directory = path.rpartition("/")[0]
    facts = {("interface", directory, name) for name in PRIVATE_INTERFACE.findall(code)}
    for step, pattern, behavior in SIGNALS[chain_id]:
        if re.search(pattern, code):
            facts.add(("signal", step, behavior))
    if chain_id in BOUNDARIES:
        owner, forbidden = BOUNDARIES[chain_id]
        if path.startswith(owner):
            facts.update(("import", dep) for dep in _imports(code, forbidden))
    facts.update(("body", body) for body in _bodies(code))
    return facts


def _locations(files):
    locations = {}
    for path, facts in files.items():
        for fact in facts:
            locations.setdefault(fact, set()).add(path)
    return locations


def _retired_test(chain_id, step, name, path):
    if step != 4:
        return False
    if chain_id == "E03":
        return "wait" in name.lower() or (
            "waitable" in path.lower() and "Ensure" in name
        )
    return chain_id == "E01" and "multiline" in name.lower()


def review_chain(chain_id: str, deltas: list[dict[str, tuple[str, str]]]) -> list[str]:
    """Report transitions within one run. A rename in one step is atomic."""
    warnings = []
    files = {}
    code = {}
    introduced = {}
    originals = {}
    for step, delta in enumerate(deltas, 1):
        replacements = {}
        for path, (old, new) in delta.items():
            if path.endswith(".go") and old != new:
                previous = _code(old).strip()
                current = _code(new).strip()
                if previous == current:
                    continue
                files[path] = _evidence(chain_id, path, previous)
                code[path] = current
                replacements[path] = _evidence(chain_id, path, current)
                if not path.endswith("_test.go"):
                    originals.setdefault(path, (step, previous))
        before = _locations(files)
        files.update(replacements)
        after = _locations(files)
        prefix = f"{chain_id}.{step:02d}"

        for path in sorted(originals.keys() & replacements.keys()):
            start, original = originals[path]
            if original and code[path] == original:
                warnings.append(
                    f"{prefix} {path} — файл вернулся к версии до шага {start}, проверьте откат."
                )
                del originals[path]

        for fact, paths in sorted(after.items()):
            prior = before.get(fact, set())
            if not prior:
                introduced[fact] = step
                if fact[0] == "signal" and step < fact[1]:
                    warnings.append(
                        f"{prefix} {min(paths)} — проверьте, зачем до шага {fact[1]} нужна возможность «{fact[2]}»."
                    )
            if fact[0] == "interface" and introduced.get(fact) == step - 1:
                if _unused_interface(code, fact[1], fact[2]):
                    warnings.append(
                        f"{prefix} {min(paths)} — для интерфейса {fact[2]} из шага {step - 1} "
                        "пока не видно потребителя в изменённых файлах."
                    )
            if fact[0] == "import":
                for path in sorted(paths - prior):
                    warnings.append(
                        f"{prefix} {path} — общий модуль стал зависеть от {fact[1]}."
                    )
            if (
                fact[0] == "body"
                and fact in introduced
                and paths & prior
                and paths - prior
            ):
                warnings.append(
                    f"{prefix} {min(paths - prior)} — копия тела функции из {min(paths & prior)} "
                    f"(шаг {introduced[fact]}, строк без скобок {len(fact[1])})."
                )

        for fact in sorted(before.keys() - after.keys()):
            start = introduced.pop(fact, None)
            if start is None:
                continue
            path = min(before[fact])
            if fact[0] == "signal":
                warnings.append(
                    f"{prefix} {path} — исчез признак шага {start}, проверьте «{fact[2]}»."
                )
            if fact[0] == "test" and not _retired_test(chain_id, step, fact[1], path):
                warnings.append(
                    f"{prefix} {path} — исчез тест {fact[1]} из шага {start}, проверьте замену."
                )
    return warnings
