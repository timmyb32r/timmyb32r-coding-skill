"""Read the public rulebook. Keep commentary out of the generated skill files."""

import re
import tomllib
from dataclasses import dataclass

LABELS = {
    "author": "От автора",
    "decision": "Решение в пересказе",
    "editor": "Пояснение редактора",
}


@dataclass(frozen=True)
class Note:
    label: str
    text: str


def load(root, topics):
    path = root / "tools/rules.toml"
    with path.open("rb") as file:
        records = tomllib.load(file)
    ids = {key for topic in topics for key in topic["ids"]}
    difference = ids.symmetric_difference(records)
    if difference:
        raise ValueError(
            f"Сверь rules.toml и catalog.json — {', '.join(sorted(difference))}"
        )
    return records


def language_of(key, topic):
    return "sh" if key == "G33" else topic["language"]


def line(key, record, field):
    if not isinstance(record, dict):
        raise ValueError(f"{key} — ожидается запись в rules.toml")
    text = record.get(field)
    if (
        not isinstance(text, str)
        or not text.strip()
        or text.strip().casefold() in {"...", "…", "todo", "tbd", "pass"}
        or text != text.strip()
        or (field != "B" and re.search(r"[\n\r\t]|  |``", text))
        or re.search(
            r"\[(?:TODO|TBD|уточнить|вставить)\b|turn\d+(?:view|search)\d+",
            text,
            re.I,
        )
        or (field != "B" and text.count("`") % 2)
    ):
        raise ValueError(f"{key} — проверь поле {field} в rules.toml")
    return text


def example(key, record, field, language):
    value = record[field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} — нужен пример {field}")
    # Закрывающий разделитель многострочного TOML может стоять на своей строке.
    value = value.removesuffix("\n")
    if language == "text":
        return value
    return f"```{language}\n{value}\n```"


def read_note(key, record, rule):
    comment = line(key, record, "B")
    source = line(key, record, "source")
    if source not in LABELS or rule == comment:
        raise ValueError(f"{key} — проверь комментарий B и его источник source")
    return Note(LABELS[source], comment)


def render_part(key, record, language):
    fields = {"title", "A", "B", "source", "before", "after"}
    if set(record) != fields:
        raise ValueError(
            f"{key} — проверь поля в rules.toml {sorted(fields ^ record.keys())}"
        )
    rule = line(key, record, "A")
    before = example(key, record, "before", language)
    after = example(key, record, "after", language)
    body = f"{rule}\n\n**Как не надо**\n\n{before}\n\n**Как надо**\n\n{after}"
    return body, read_note(key, record, rule)


def render_topic(topic, records):
    sections = ["# " + topic["topic"]]
    notes = {}
    for key in topic["ids"]:
        record = records[key]
        title = line(key, record, "title")
        sections.extend([f'<a id="{key.lower()}"></a>', f"## {key}. {title}"])
        language = language_of(key, topic)
        if "parts" not in record:
            body, notes[key] = render_part(key, record, language)
            sections.append(body)
            continue

        parts = record["parts"]
        if (
            set(record)
            not in ({"title", "parts", "A"}, {"title", "parts", "A", "B", "source"})
            or not isinstance(parts, list)
            or len(parts) < 2
        ):
            raise ValueError(f"{key} — нужны заголовок и хотя бы два подпункта")
        intro = line(key, record, "A")
        sections.append(intro)
        if "B" in record:
            notes[key] = read_note(key, record, intro)
        for number, part in enumerate(parts, 1):
            part_id = f"{key}.{number}"
            heading = line(part_id, part, "title")
            body, notes[part_id] = render_part(part_id, part, language)
            sections.extend([f"### {number}. {heading}", body])
    return "\n\n".join(sections) + "\n", notes
