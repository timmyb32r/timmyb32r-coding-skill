"""Проверки Go и C++ в ответах и правилах. Запускай только после чтения кода."""

import argparse
import os
import re
import runpy
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def read_answer(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8").strip()
    parts = re.split(r"^## (\w+)[ \t]*$", text, flags=re.MULTILINE)
    tasks = parts[1::2]
    if parts[0].strip() or tasks not in (
        ["lime", "cobalt", "jade"],
        ["amber", "ivory", "sky"],
    ):
        raise ValueError(f"{path.name} — нужны три раздела в порядке задания")
    code = {}
    for task, body in zip(tasks, parts[2::2], strict=True):
        if task not in {"lime", "cobalt", "amber"}:
            continue
        language = r"(?:cpp|c\+\+)" if task == "cobalt" else "go"
        match = re.fullmatch(rf"```{language}\n(.+?)\n```", body.strip(), re.DOTALL)
        if not match or "```" in match[1]:
            raise ValueError(f"{task} — нужен один полный блок кода")
        code[task] = match[1] + "\n"
    return code


def go_rules_test() -> str:
    build = runpy.run_path(str(HERE.parent / "tools/build.py"))
    _, cards = build["read_cards"](check_code=False)
    fixture = (HERE / "rules_test.go").read_text(encoding="utf-8")
    keys = re.findall(r"// INSERT (\w+)", fixture)
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Проверь метки в rules_test.go")
    for key in keys:
        marker = f"// INSERT {key}"
        card = cards.get(key)
        if not card or card.language != "go":
            raise ValueError(f"{key} — проверь карточку Go и метку в rules_test.go")
        (example,) = card.examples
        fixture = fixture.replace(marker, example.after)
    return fixture


def go_fixture(task: str, code: str) -> str:
    # Способ создания в задании свободный. Меняем только точку входа теста.
    if task == "lime":
        fixture = (HERE / "skate_test.go").read_text(encoding="utf-8")
        if not re.search(r"^func\s+NewSkateBook\s*\(", code, re.MULTILINE):
            return fixture.replace("book := NewSkateBook()", "var book SkateBook")
        return fixture
    fixture = (HERE / "wallet_test.go").read_text(encoding="utf-8")
    if re.search(r"^func\s+NewWallet\s*\([^)]*\)\s*\*?Wallet\s*\{", code, re.MULTILINE):
        return fixture.replace(
            "wallet, initErr := NewWallet(9)",
            "wallet, initErr := NewWallet(9), error(nil)",
        )
    return fixture


def run_case(task: str, code: str, cache: Path) -> None:
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "src"
        root.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": work,
            "TMPDIR": work,
            "GOENV": "off",
            "GOWORK": "off",
            "GOTOOLCHAIN": "local",
            "GOPROXY": "off",
            "GOSUMDB": "off",
            "GOVCS": "*:off",
            "CGO_ENABLED": "0",
            "GOCACHE": str(cache),
            "GOTELEMETRY": "off",
        }

        def run(*command: str, timeout: int = 45) -> None:
            subprocess.run(
                command,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=timeout,
            )

        if task == "cobalt":
            (root / "Hike.h").write_text(code, encoding="utf-8")
            (root / "check.cpp").write_bytes((HERE / "hike_test.cpp").read_bytes())
            run("c++", "-std=c++17", "-pedantic-errors", "check.cpp", "-o", "check")
            run(str(root / "check"), timeout=5)
        else:
            (root / "go.mod").write_text(
                "module exercise\n\ngo 1.23\n", encoding="utf-8"
            )
            if task == "rules":
                test = code
            else:
                (root / "candidate.go").write_text(code, encoding="utf-8")
                test = go_fixture(task, code)
            (root / "contract_test.go").write_text(test, encoding="utf-8")
            run("go", "test", "-mod=readonly", "-count=1", "-timeout=5s", ".")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("answers", nargs="*", type=Path)
    parser.add_argument(
        "--rules", action="store_true", help="Проверить примеры Go из правил"
    )
    parser.add_argument(
        "--trusted",
        action="store_true",
        required=True,
        help="Код просмотрен, доверяю его выполнению с правами текущего пользователя",
    )
    args = parser.parse_args()
    if args.rules == bool(args.answers):
        parser.error("Укажи либо файлы ответов, либо --rules")
    with tempfile.TemporaryDirectory() as cache:
        if args.rules:
            run_case("rules", go_rules_test(), Path(cache))
            return
        for path in args.answers:
            for task, code in read_answer(path).items():
                print(f"{path.name} / {task}", flush=True)
                run_case(task, code, Path(cache))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error
