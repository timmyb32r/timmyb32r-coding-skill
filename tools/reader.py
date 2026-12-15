"""Render a portable local guide. Escape examples before adding markup."""

import re
from dataclasses import replace
from html import escape

LIST_MARKER = re.compile(r"(?:[-*+]|\d+[.)])(?:\s|$)")


def inline(text):
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))


def comment_inline(text):
    """Allow emphasis and code, escaping all user text including raw HTML."""
    pieces = text.split("`")
    if len(pieces) % 2 == 0:
        raise ValueError("Не закрыты обратные кавычки")
    result = []
    for index, piece in enumerate(pieces):
        if index % 2:
            if not piece.strip():
                raise ValueError("Пустой фрагмент кода")
            result.append(f"<code>{escape(piece)}</code>")
            continue
        if re.search(r"\b(?:TODO|TBD)\b", piece, re.I):
            raise ValueError("Осталась заготовка")
        html = escape(piece)
        html = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", html)
        html = re.sub(r"(?<!\w)\*([^*]+)\*(?!\w)", r"<em>\1</em>", html)
        if "**" in html:
            raise ValueError("Проверь парные звёздочки")
        result.append(html)
    return "".join(result)


def render_comment(text):
    """Render the subset of Markdown used in B. Never evaluate links or HTML."""
    lines = iter(text.strip().splitlines())
    blocks = []
    list_tag = ""
    for line in lines:
        marker = LIST_MARKER.match(line)
        tag = ("ol" if line[0].isdigit() else "ul") if marker else ""
        if list_tag and tag != list_tag:
            blocks.append(f"</{list_tag}>")
            list_tag = ""
        if not line.strip():
            continue
        if line.startswith("```"):
            if not re.fullmatch(r"```[a-z0-9+#_-]+", line):
                raise ValueError("Укажи язык блока кода")
            code = []
            for part in lines:
                if part == "```":
                    break
                code.append(part)
            else:
                raise ValueError("Не закрыт блок кода")
            body = "\n".join(code)
            if not body.strip():
                raise ValueError("Пустой блок кода")
            blocks.append(f"<pre><code>{escape(body)}</code></pre>")
        elif marker:
            if not list_tag:
                blocks.append(f"<{tag}>")
                list_tag = tag
            item = line[marker.end() :].strip()
            if not item:
                raise ValueError("Пустой пункт списка")
            blocks.append(f"<li>{comment_inline(item)}</li>")
        elif re.match(r"^#{1,6} ", line):
            blocks.append(f"<h5>{comment_inline(line.lstrip('# '))}</h5>")
        else:
            blocks.append(f"<p>{comment_inline(line)}</p>")
    if list_tag:
        blocks.append(f"</{list_tag}>")
    return "".join(blocks)


def parse_text_example(key, text):
    """Return a paragraph or the items of one flat list, without their markers."""
    if "\n" not in text and not LIST_MARKER.match(text):
        return "p", [text]

    ordered = text.startswith("1. ")
    items = []
    for number, line in enumerate(text.split("\n"), 1):
        marker = f"{number}. " if ordered else "- "
        if not line.startswith(marker):
            raise ValueError(f"{key} — проверь маркер или номер пункта {number}")
        item = line[len(marker) :]
        if LIST_MARKER.match(item):
            raise ValueError(f"{key} — вложенный список в пункте {number}")
        items.append(item)
    return "ol" if ordered else "ul", items


def render_text_example(key, text):
    tag, items = parse_text_example(key, text)
    if tag == "p":
        return f"<p>{inline(text)}</p>"
    body = "\n".join(f"<li>{inline(item)}</li>" for item in items)
    return f"<{tag}>{body}</{tag}>"


def old_links(key, aliases):
    return "".join(
        f'<span id="{old.lower()}" data-alias="{key.lower()}"></span>'
        for old, target in aliases.items()
        if target == key
    )


def render_example(example, note, aliases=None, *, language="ru"):
    def side(label, kind, content):
        if example.language == "text":
            body = render_text_example(example.key, content)
        else:
            body = f"<pre><code>{escape(content)}</code></pre>"
        return f'<div class="{kind}"><strong>{label}</strong>{body}</div>'

    before_label, after_label, skill_label = LABELS[language]
    before = side(before_label, "before", example.before)
    after = side(after_label, "after", example.after)
    pair_layout = 'class="pair"'
    if example.language != "text":
        columns = max(
            len(line.expandtabs(4))
            for fragment in (example.before, example.after)
            for line in fragment.splitlines()
        )
        pair_layout = f'class="pair code-pair" style="--columns:{columns}"'
    pair = f"<div {pair_layout}>{before}{after}</div>"
    comment = f"""<div class="comment">
<strong>{escape(note.label)}</strong>
{render_comment(note.text)}</div>"""
    quote = f"""<div class="skill">
<strong>{skill_label}</strong>
<blockquote>{inline(example.rule)}</blockquote></div>"""
    body = f"{comment}\n{quote}\n{pair}"
    if not example.title:
        return body
    return f"""<div class="part" id="{example.key.lower()}">
{old_links(example.key, aliases or {})}<h4>{inline(example.title)}</h4>
{body}</div>"""


def article(card, notes, aliases=None, *, language="ru", cases=""):
    aliases = aliases or {}
    key = card.key.lower()
    badge = card.key
    examples = "\n".join(
        render_example(item, notes[item.key], aliases, language=language)
        for item in card.examples
    )
    lead = ""
    if card.intro:
        skill_label = LABELS[language][2]
        if card.key in notes:
            note = notes[card.key]
            lead = f'<div class="comment intro"><strong>{escape(note.label)}</strong>{render_comment(note.text)}</div>'
        lead += f'<div class="skill"><strong>{skill_label}</strong><blockquote>{inline(card.intro)}</blockquote></div>'
        lead = f'<div class="lead">{lead}</div>'
    return f"""<article id="{key}">
{old_links(card.key, aliases)}
<h3><a href="#{key}">{badge}</a> <span>{inline(card.title)}</span></h3>
{lead}{examples}{cases}</article>"""


LABELS = {
    "ru": ("Как не надо", "Как надо", "Текст скилла"),
    "en": ("Avoid", "Prefer", "Skill instructions"),
}
NOTE_LABELS = {
    "От автора": "From the author",
    "Решение в пересказе": "Paraphrased decision",
    "Пояснение редактора": "Editor's note",
}
CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def translated(key, source, translations):
    if not CYRILLIC.search(source):
        return source
    entry = translations.get(key)
    if not isinstance(entry, dict) or entry.get("source") != source:
        raise ValueError(f"{key} — обнови перевод в tools/guide.en.json")
    english = entry.get("en")
    if not isinstance(english, str) or not english.strip():
        raise ValueError(f"{key} — пустой английский перевод")
    if CYRILLIC.search(english):
        raise ValueError(f"{key} — в английском переводе остался русский текст")
    return english


def english_card(card, translations):
    def get(key, field, content):
        return translated(f"{key}.{field}", content, translations)

    examples = []
    for number, item in enumerate(card.examples, 1):
        before = get(item.key, "before", item.before)
        after = get(item.key, "after", item.after)
        ordinal = f"{number}. " if item.title else ""
        part_title = get(item.key, "title", item.title.removeprefix(ordinal))
        examples.append(
            replace(
                item,
                title=ordinal + part_title,
                rule=get(item.key, "A", item.rule),
                before=before,
                after=after,
            )
        )
    return replace(
        card,
        title=get(card.key, "title", card.title),
        intro=get(card.key, "A", card.intro),
        examples=tuple(examples),
    )


def render_sections(
    profiles, cards, notes, aliases, *, language="ru", translations=None, cases=None
):
    sections = {}
    for topic in profiles:
        first = topic.get("page", topic["ids"][0].lower())
        title = topic["topic"]
        if language == "en":
            title = translated(f"topic.{first}", title, translations)
        author_label = "Ousterhout · " if language == "en" else "Остерхаут · "
        label = (author_label if topic["skill"] == "timmy-posd" else "") + title
        prefix = {"go-index": "Go", "cpp-index": "C++", "ui": "UI"}.get(topic["index"])
        if prefix:
            label = f"{prefix} · {label}"
        sections[first] = (
            label,
            [
                article(cards[key], notes, aliases, language=language, cases=cases[key] if cases else "")
                for key in topic["ids"]
            ],
        )
    links = []
    chapters = []
    for key, (title, items) in sections.items():
        name = escape(title)
        links.append(f'<a href="#group-{key}">{name} <span>{len(items)}</span></a>')
        chapters.append(
            f'<section id="group-{key}"><h2>{name}</h2>'
            + "\n".join(items)
            + "</section>"
        )
    return "\n".join(links), "\n".join(chapters)


def populate(layout, sections):
    markers = ("<!-- menu -->", "<!-- cards -->")
    for marker, markup in zip(markers, sections, strict=True):
        if layout.count(marker) != 1:
            raise ValueError(f"Проверь шаблон страницы — {marker}")
        layout = layout.replace(marker, markup)
    return layout


def render(profiles, cards, layout, notes, aliases=None, *, english=None, cases=None):
    sections = render_sections(profiles, cards, notes, aliases)
    if english is None:
        return populate(layout, sections)

    translations, english_view = english
    start = '<div class="wrapper"'
    end = "<!-- alternate language -->"
    if layout.count(start) != 1 or layout.count(end) != 1:
        raise ValueError("Проверь шаблон страницы — языковые версии")
    view_start = layout.index(start)
    view_end = layout.index(end, view_start)
    english_cards = {
        key: english_card(card, translations) for key, card in cards.items()
    }
    english_notes = {
        key: replace(
            note,
            label=NOTE_LABELS[note.label],
            text=translated(f"{key}.B", note.text, translations),
        )
        for key, note in notes.items()
    }
    english_sections = render_sections(
        profiles,
        english_cards,
        english_notes,
        aliases,
        language="en",
        translations=translations,
        cases=cases,
    )
    russian_markup = populate(layout[view_start:view_end], sections)
    english_markup = populate(english_view, english_sections)
    head = layout[:view_start].replace('lang="ru"', 'lang="en"', 1)
    head = re.sub(
        r"<title>.*?</title>",
        "<title>How I write code · Rules, commentary and examples</title>",
        head,
        count=1,
    )
    return (
        head
        + english_markup
        + '<template id="alternate-language">\n'
        + russian_markup
        + "</template>\n"
        + layout[view_end + len(end) :]
    )
