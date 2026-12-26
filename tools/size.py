"""Measure the text an author and a reviewer need before opening examples."""

import argparse
import re
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "skills"


def joined(paths):
    return "\n\n".join(path.read_text(encoding="utf-8").strip() for path in paths)


# Try 04/05 measured Index on top of the original language and review routes.
INDEX_CHARS = 16600
INDEX_TOKENS = 5000
# The independently confirmed contract cue adds 406 characters to V2.
# First-stage author input increased by about 100 tokens in the matched trial.
CORE_CUE_CHARS = 1210
CORE_CUE_TOKENS = 330
# Activation receipts and convergence instructions add a bounded core allowance.


def routes(skills=SKILLS):
    main = skills / "timmy-code-style"
    design = skills / "timmy-posd"
    ui_root = skills / "timmy-ui"
    entries = [main / "SKILL.md", design / "SKILL.md"]
    review = main / "references/review.md"
    gate = main / "references/gate.md"
    walkthrough = main / "references/behavior.md"
    ui = ui_root / "SKILL.md"
    indexes = [main / "references" / (name + ".md") for name in ("design", "naming")]
    yield "core", joined(entries), 4200 + INDEX_CHARS + CORE_CUE_CHARS, 1120 + INDEX_TOKENS + CORE_CUE_TOKENS
    links = re.findall(r"\]\(([^)]+\.md)\)", entries[0].read_text(encoding="utf-8"))
    profiles = {
        path.stem: path
        for link in links
        if (path := (main / link).resolve()) not in [*entries, *indexes, review, walkthrough, gate, ui]
    }
    if not {"go", "cpp", "python", "java", "rust", "other"}.issubset(profiles):
        raise ValueError("Проверь ссылки на языковые профили")
    for language, profile in profiles.items():
        yield language, joined([*entries, profile]), 5600 + INDEX_CHARS + CORE_CUE_CHARS, 1600 + INDEX_TOKENS + CORE_CUE_TOKENS
    # Для веб-задач без отдельного профиля языка остаются и его общие рекомендации.
    frontend = [*entries, profiles["other"], ui]
    yield "ui", joined(frontend), 6500 + INDEX_CHARS + CORE_CUE_CHARS, 1820 + INDEX_TOKENS + CORE_CUE_TOKENS
    yield "gate", joined([gate]), 3900, 1050
    yield "review", joined([review]), 3900, 1050
    architecture = main / "references/architecture-review.md"
    common = [review, walkthrough, *indexes]
    for name, pages, budget in (
        ("ui", [*frontend, *common, ui_root / "references/ui.md"], 5700),
        ("go", [*entries, profiles["go"], *common, main / "references/go-index.md"], 5850),
    ):
        yield f"review-{name}", joined(pages), 22000 + INDEX_CHARS + CORE_CUE_CHARS, budget + INDEX_TOKENS + CORE_CUE_TOKENS
        yield f"architect-{name}", joined([*pages, architecture]), 22000 + INDEX_CHARS + CORE_CUE_CHARS, budget + INDEX_TOKENS + CORE_CUE_TOKENS + 460
    yield "all-md", joined(sorted(skills.rglob("*.md"))), None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tokens", action="store_true", help="count o200k_base tokens with tiktoken"
    )
    parser.add_argument("--model", default="codex")
    options = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", options.model):
        parser.error("Некорректная модель")
    skills = SKILLS if options.model == "codex" else SKILLS.parent / "variants" / options.model / "skills"
    if options.tokens:
        try:
            import tiktoken
        except ImportError:
            parser.error("Установи tiktoken в отдельном окружении")
        encoding = tiktoken.get_encoding("o200k_base")
    failed = []
    print(
        "Маршрут       Знаки   Лимит" + ("    Токены   Лимит" if options.tokens else "")
    )
    for name, text, chars, tokens in routes(skills):
        line = f"{name:<12} {len(text):6} {chars or '—':>7}"
        over = chars and len(text) > chars
        if options.tokens:
            count = len(encoding.encode_ordinary(text))
            line += f" {count:9} {tokens or '—':>7}"
            over = over or (tokens and count > tokens)
        print(line)
        if over:
            failed.append(name)
    if failed:
        raise SystemExit("Проверь рост контекста в " + ", ".join(failed))


if __name__ == "__main__":
    main()
