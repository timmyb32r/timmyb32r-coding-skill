"""Measure the text an author and a reviewer need before opening examples."""

import argparse
import re
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "skills"
MAIN = SKILLS / "timmy-code-style"
DESIGN = SKILLS / "timmy-posd"
UI = SKILLS / "timmy-ui"


def joined(paths):
    return "\n\n".join(path.read_text(encoding="utf-8").strip() for path in paths)


def routes():
    entries = [MAIN / "SKILL.md", DESIGN / "SKILL.md"]
    review = MAIN / "references/review.md"
    walkthrough = MAIN / "references/behavior.md"
    ui = UI / "SKILL.md"
    indexes = [MAIN / "references" / (name + ".md") for name in ("design", "naming")]
    yield "core", joined(entries), 4200, 1100
    links = re.findall(r"\]\(([^)]+\.md)\)", entries[0].read_text(encoding="utf-8"))
    profiles = {
        path.stem: path
        for link in links
        if (path := (MAIN / link).resolve()) not in [*entries, *indexes, review, walkthrough, ui]
    }
    if not {"go", "cpp", "python", "java", "rust", "other"}.issubset(profiles):
        raise ValueError("Проверь ссылки на языковые профили")
    for language, profile in profiles.items():
        yield language, joined([*entries, profile]), 5600, 1500
    # Для веб-задач без отдельного профиля языка остаются и его общие рекомендации.
    frontend = [*entries, profiles["other"], ui]
    yield "ui", joined(frontend), 6500, 1800
    yield (
        "review-ui",
        joined([*frontend, review, walkthrough, *indexes, UI / "references/ui.md"]),
        22000,
        5700,
    )
    yield "review", joined([review]), 3900, 1050
    yield (
        "review-go",
        joined(
            [
                *entries,
                profiles["go"],
                review,
                walkthrough,
                *indexes,
                MAIN / "references/go-index.md",
            ]
        ),
        22000,
        5700,
    )
    yield "all-md", joined(sorted(SKILLS.rglob("*.md"))), None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tokens", action="store_true", help="count o200k_base tokens with tiktoken"
    )
    options = parser.parse_args()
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
    for name, text, chars, tokens in routes():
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
