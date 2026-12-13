"""Render a portable local guide. Escape examples before adding markup."""

import re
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


def render_example(example, note, aliases=None):
    def side(label, kind, content):
        if example.language == "text":
            body = render_text_example(example.key, content)
        else:
            body = f"<pre><code>{escape(content)}</code></pre>"
        return f'<div class="{kind}"><strong>{label}</strong>{body}</div>'

    before = side("Как не надо", "before", example.before)
    after = side("Как надо", "after", example.after)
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
<strong>Текст скилла</strong>
<blockquote>{inline(example.rule)}</blockquote></div>"""
    body = f"{comment}\n{quote}\n{pair}"
    if not example.title:
        return body
    return f"""<div class="part" id="{example.key.lower()}">
{old_links(example.key, aliases or {})}<h4>{inline(example.title)}</h4>
{body}</div>"""


def article(card, notes, aliases=None):
    aliases = aliases or {}
    key = card.key.lower()
    badge = card.key
    examples = "\n".join(
        render_example(item, notes[item.key], aliases) for item in card.examples
    )
    lead = ""
    if card.intro:
        if card.key in notes:
            note = notes[card.key]
            lead = f'<div class="comment intro"><strong>{escape(note.label)}</strong>{render_comment(note.text)}</div>'
        lead += f'<div class="skill"><strong>Текст скилла</strong><blockquote>{inline(card.intro)}</blockquote></div>'
        lead = f'<div class="lead">{lead}</div>'
    return f"""<article id="{key}">
{old_links(card.key, aliases)}
<h3><a href="#{key}">{badge}</a> <span>{inline(card.title)}</span></h3>
{lead}{examples}</article>"""


def render(profiles, cards, layout, notes, aliases=None):
    sections = {}
    for topic in profiles:
        label = ("Остерхаут · " if topic["skill"] == "timmy-posd" else "") + topic[
            "topic"
        ]
        prefix = {"go-index": "Go", "cpp-index": "C++", "ui": "UI"}.get(topic["index"])
        if prefix:
            label = f"{prefix} · {label}"
        first = topic.get("page", topic["ids"][0].lower())
        sections[first] = (
            label,
            [article(cards[key], notes, aliases) for key in topic["ids"]],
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
    for marker in ("<!-- menu -->", "<!-- cards -->"):
        if layout.count(marker) != 1:
            raise ValueError(f"Проверь шаблон страницы — {marker}")
    return layout.replace("<!-- menu -->", "\n".join(links)).replace(
        "<!-- cards -->", "\n".join(chapters)
    )
