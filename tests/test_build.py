"""Проверки на временной копии скиллов. Фрагменты из правил не исполняются."""

import io
from html import escape
import json
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "tools/build.py"))
READER = runpy.run_path(str(ROOT / "tools/reader.py"))


class CodeBlocks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.blocks = {}
        self.current_id = None
        self.lines = None

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.current_id = dict(attrs)["id"]
            self.ids.append(self.current_id)
        elif tag == "pre":
            self.lines = []

    def handle_data(self, data):
        if self.lines is not None:
            self.lines.append(data)

    def handle_endtag(self, tag):
        if tag == "pre":
            self.blocks.setdefault(self.current_id, []).append("".join(self.lines))
            self.lines = None
        elif tag == "article":
            self.current_id = None


class BuildTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        for directory in ("skills", "tools"):
            shutil.copytree(ROOT / directory, self.root / directory)
        self.source = self.root / "tools/rules.toml"
        self.topics, self.cards = BUILD["read_cards"](self.root, check_code=False)
        _, _, _, self.notes = BUILD["from_source"](self.root, check_code=False)
        self.examples = {
            item.key: item for card in self.cards.values() for item in card.examples
        }

        page = BUILD["render_guide"](
            self.topics, self.cards, self.root, notes=self.notes, bilingual=False
        )
        (self.root / "guide.html").write_text(page, encoding="utf-8")

    def build_fixture(self, *, write=False):
        # These fixtures edit the Russian source directly to exercise the compiler.
        return BUILD["build"](self.root, write=write, bilingual=False)

    def test_published_ids_remain_available_when_adding_rules(self):
        _, cards = self.build_fixture()
        expected = {
            "I": 8, "D": 91, "UI": 16, "N": 13, "F": 2, "G": 46, "C": 14,
            "P": 2, "OUSTERHOUT": 43,
        }
        for prefix, last in expected.items():
            for number in range(1, last + 1):
                key = f"{prefix}{number:02}"
                if key != "D27":
                    self.assertIn(key, cards)
        for first, last, language in ((1, 21, "pseudo"), (22, 25, "go"), (26, 29, "cpp"),
                                      (30, 34, "java"), (35, 40, "rust"), (41, 43, "pseudo")):
            for number in range(first, last + 1):
                key = f"OUSTERHOUT{number:02}"
                self.assertEqual(cards[key].language, language, key)

    def test_go_profile_covers_module_version_and_cancellation_through_shutdown(self):
        references = self.root / "skills/timmy-code-style/references"
        self.assertIn("(quality.md#go)", (references / "go.md").read_text())
        profile = (references / "quality.md").read_text().split("## Go\n", 1)[1].split("## ", 1)[0]
        for cue in ("go.mod", "директиву", "отмен", "отправку", "завершени", "preview"):
            self.assertIn(cue, profile)

    def test_testing_and_feedback_rules_reach_both_author_and_reviewer(self):
        skill = self.root / "skills/timmy-code-style"
        entry = (skill / "SKILL.md").read_text(encoding="utf-8")
        protocol = (skill / "references/review.md").read_text(encoding="utf-8")
        priorities = entry.split("## ", 1)[0].casefold()
        reviewer = protocol.split("## Проверка\n", 1)[1]
        for key in ("D51", "D52"):
            with self.subTest(key=key):
                self.assertIn(key, tuple(self.cards))
                rule = self.cards[key]
                self.assertIn(rule.title.casefold(), priorities)
                self.assertIn(key.casefold(), priorities)
                self.assertIn(f"(rules/{rule.page.name}#{key.lower()})", reviewer)

    def test_dry_keeps_two_independent_pairs_in_one_article(self):
        card = self.cards["D11"]
        html = READER["article"](card, self.notes)
        self.assertEqual(html.count('<article id="d11">'), 1)
        self.assertEqual(html.count("<h4"), 2)
        self.assertEqual(html.count('class="pair code-pair"'), 2)
        self.assertEqual([item.key for item in card.examples], ["D11.1", "D11.2"])
        general, codegen = card.examples
        self.assertIn("DRY", general.rule)
        self.assertIn("проекции", general.rule)
        self.assertIn("лучше", general.rule)
        self.assertNotIn("Protobuf", general.rule)
        self.assertIn("Protobuf", codegen.rule)
        for item, section in zip(card.examples, html.split("<h4")[1:], strict=True):
            self.assertIn(item.title, section)
            self.assertIn(READER["inline"](item.rule), section)
            for label, sample in (
                ("Как не надо", item.before),
                ("Как надо", item.after),
            ):
                self.assertIn(label, section)
                self.assertIn(f"<pre><code>{escape(sample)}</code></pre>", section)

    def test_every_example_has_its_own_comment_and_exact_skill_quote(self):
        source = tomllib.loads(self.source.read_text(encoding="utf-8"))
        html = (self.root / "guide.html").read_text(encoding="utf-8")
        labels = {
            "author": "От автора",
            "decision": "Решение в пересказе",
            "editor": "Пояснение редактора",
        }
        self.assertEqual(source.keys(), self.cards.keys())
        for key, card in self.cards.items():
            article = html.split(f'<article id="{key.lower()}">')[1].split(
                "</article>"
            )[0]
            record = source[key]
            items = record.get("parts", [record])
            sections = article.split('<div class="comment">')[1:]
            for item, example, section in zip(
                items, card.examples, sections, strict=True
            ):
                with self.subTest(key=example.key):
                    self.assertEqual(item["A"], example.rule)
                    self.assertIn(f"<strong>{labels[item['source']]}</strong>", section)
                    self.assertIn(READER["render_comment"](item["B"]), section)
                    self.assertIn(
                        f"<blockquote>{READER['inline'](example.rule)}</blockquote>",
                        section,
                    )
                    self.assertEqual(section.count("<blockquote>"), 1)
                    self.assertNotIn(item["B"], card.markdown)

    def test_comment_changes_only_html_and_is_escaped(self):
        source = self.source.read_text(encoding="utf-8")
        comment = 'B = "Новый `<пример>` & <script>."'
        edited = re.sub(
            r"^B = .*?(?=\nsource = )", comment, source, count=1, flags=re.M | re.S
        )
        self.source.write_text(edited, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "guide.html"):
            self.build_fixture()
        self.build_fixture(write=True)
        html = (self.root / "guide.html").read_text(encoding="utf-8")
        self.assertIn("Новый <code>&lt;пример&gt;</code> &amp; &lt;script&gt;.", html)
        self.assertEqual(
            BUILD["read_cards"](self.root, check_code=False)[1], self.cards
        )
        for path in (self.root / "skills").rglob("*"):
            if path.is_file():
                self.assertEqual(
                    path.read_bytes(), (ROOT / path.relative_to(self.root)).read_bytes()
                )

    def test_invalid_or_unattributed_comment_blocks_all_writes(self):
        source = self.source.read_text(encoding="utf-8")
        prefix, separator, second = source.rpartition("[[D11.parts]]")
        guide = self.root / "guide.html"
        original = guide.read_bytes()
        page = self.cards["I01"].page
        page.unlink()
        for field, invalid in (
            ("B", ""),
            ("B", 'B = "   "'),
            ("B", 'B = "`х"'),
            ("B", 'B = "[TODO]"'),
            ("source", 'source = "unknown"'),
            ("source", 'source = "author"\nref = "private"'),
            ("A", 'A = "…"'),
        ):
            with self.subTest(field=field, value=invalid):
                part = re.sub(rf"^{field} = .+$", invalid, second, count=1, flags=re.M)
                self.source.write_text(prefix + separator + part, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, r"D11\.2"):
                    self.build_fixture(write=True)
                self.assertFalse(page.exists())
                self.assertEqual(guide.read_bytes(), original)

    def test_rebuild_restores_all_rule_pages_and_rejects_manual_drift(self):
        pages = {card.page: card.page.read_bytes() for card in self.cards.values()}
        page = self.cards["G01"].page
        page.write_bytes(pages[page] + b"\n")
        with self.assertRaisesRegex(ValueError, page.name):
            self.build_fixture()
        self.build_fixture(write=True)
        self.assertEqual(page.read_bytes(), pages[page])
        for folder in {page.parent for page in pages}:
            shutil.rmtree(folder)
        self.build_fixture(write=True)
        for page, data in pages.items():
            self.assertEqual(page.read_bytes(), data)

    def test_rule_pages_must_not_overwrite_link_targets(self):
        page = self.cards["D11"].page
        target = self.root / "notes.md"
        target.write_bytes(b"personal notes")
        page.unlink()
        for link in (page.hardlink_to, page.symlink_to):
            with self.subTest(kind=link.__name__):
                link(target)
                with self.assertRaisesRegex(ValueError, "обычный файл"):
                    self.build_fixture(write=True)
                self.assertEqual(target.read_bytes(), b"personal notes")
                page.unlink()

    def test_numbered_parts_require_a_title_and_consecutive_numbers(self):
        card = self.cards["D11"]
        first, second = card.examples
        content = card.markdown.split("\n\n", 2)[2]
        self.assertEqual(
            BUILD["parse_examples"](card.key, card.language, content), card.examples
        )
        invalid = {
            "one part": content.split("\n\n### ", 1)[0],
            "empty title": content.replace(first.title, "1. "),
            "missing number": content.replace(second.title, "3. Кодогенерация"),
            "unclosed code": content.replace(second.title, "2. Генерация из `proto"),
        }
        for reason, broken in invalid.items():
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                BUILD["parse_examples"](card.key, card.language, broken)

    def test_codegen_rule_covers_both_ways_to_ship_sources(self):
        example = self.examples["D11.2"]
        for term in ("схем", "при сборке", "прекоммит", "набор файлов"):
            self.assertIn(term, example.rule)
        self.assertIn("editGeneratedClientByHand", example.before)
        self.assertIn("staleClient", example.before)
        self.assertIn("cleanBuild", example.after)
        self.assertIn("committedTree", example.after)

    def test_generated_sources_have_a_default_and_a_narrow_exception(self):
        example = self.examples["D11.2"]
        for term in (
            "По умолчанию не правь",
            "вручную",
            "прообраз",
            "шаблон",
            "перегенерируй",
            "редкое исключение",
        ):
            self.assertIn(term, example.rule)
        self.assertIn("vendorwithoutgenerator", example.after.lower())
        self.assertIn("patchImportsOnly", example.after)

    def test_codegen_check_detects_drift_on_either_side(self):
        card = self.cards["D11"]
        guide = self.root / "guide.html"
        original = guide.read_bytes()
        guide.write_bytes(original + b"<!-- manual edit -->\n")
        with self.assertRaisesRegex(ValueError, "guide.html"):
            self.build_fixture()
        self.build_fixture(write=True)
        self.assertEqual(guide.read_bytes(), original)

        source = self.source.read_text(encoding="utf-8")
        rule = self.examples["D11.2"].rule
        updated = source.replace(rule, rule + " Пример изменился.", 1)
        self.source.write_text(updated, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, card.page.name):
            self.build_fixture()
        self.assertEqual(guide.read_bytes(), original)
        self.build_fixture(write=True)
        self.assertNotEqual(guide.read_bytes(), original)
        for path in (guide, card.page):
            self.assertIn("Пример изменился.", path.read_text(encoding="utf-8"))
        self.build_fixture()

    def test_d04_keeps_instructions_in_sync_with_the_contract(self):
        example = self.examples["D04"]
        for term in (
            "контракт",
            "команду сборки",
            "в той же правке",
            "спецификац",
            "README",
            "комментар",
            "AGENTS.md",
        ):
            self.assertIn(term, example.rule)
        for sample in (example.before, example.after):
            self.assertIn("README", sample)
        self.assertIn("31", example.after)

    def test_review_covers_the_whole_turn_including_staged_and_new_files(self):
        path = self.root / "skills/timmy-code-style/references/review.md"
        author, reviewer = path.read_text(encoding="utf-8").split("## Проверка\n", 1)
        for term in (
            "начала хода",
            "пользователя",
            "новые файлы",
            "удаления",
            "переименования",
            "коммит",
        ):
            self.assertIn(term, author)
        for term in ("git diff", "индекс", "неотслеживаем", "DISPUTED"):
            self.assertIn(term, reviewer)
        for role in (author, reviewer):
            self.assertIn("D04", role)

    def test_pseudocode_keeps_the_contract_at_boundaries(self):
        timing = self.examples["I02"]
        for text in (timing.before, timing.after):
            self.assertIn("day <= Friday", text)

        release = self.examples["UI08"].after
        self.assertIn("cancelDragAndClearPreview(id)", release)
        self.assertLess(release.index("if not active(id)"), release.index("targetAt(point)"))
        self.assertIn("valid(target) and changed(target)", release)

        frames = self.examples["UI15"].after
        self.assertLess(frames.index("requestAnimationFrame"), frames.index("click(download)"))
        self.assertIn("sameBoundsAndTarget(before)", frames)
        self.assertLess(frames.index("await firstFrameChecked()"), frames.index("releaseResponse()"))

        completion = frames.split("releaseResponse()", 1)[1]
        self.assertLess(completion.index("await downloadFinished()"), completion.index("sameBoundsAndTarget"))

        contacts = self.examples["D09"].after
        self.assertIn("atomic:\n    requireUnique(person.id)", contacts)
        link = self.examples["D26"].after
        self.assertLess(link.index("uploadPrivate"), link.index("createDownloadLink"))
        self.assertIn("файл остаётся", link)

        progress = self.examples["D59"].after
        self.assertIn("transferThenDisconnect(80 bytes)", progress)
        self.assertIn("finalProgress == 80 bytes", progress)

        photos = self.examples["D74"].after
        self.assertLess(photos.index("newResults()"), photos.index("for photo"))
        self.assertLess(photos.index("results = savePhotos(photos)"), photos.index("retry("))

    def test_correctness_covers_updates_during_initial_load(self):
        example = self.examples["I03"]
        self.assertIn("переход между ними", example.rule)
        self.assertIn("count(", example.before)
        self.assertIn("caption", example.after)
        self.assertIn("onfailure", example.after.casefold())

    def test_feature_evidence_covers_selection_and_cost_of_reproduction(self):
        example = self.examples["D51"]
        for term in ("фильтр", "конфигураци", "пропуск", "сбой окружения"):
            self.assertIn(term, example.rule.casefold())
        self.assertNotIn("без существенных затрат", example.rule)
        self.assertIn("D40", example.rule)
        for phrase in (
            "Red → Green",
            "именно из-за дефекта",
            "сильного обоснования",
            "сообщи",
            "причину",
        ):
            self.assertIn(phrase, self.examples["D40"].rule)
        self.assertIn("до исправления", example.rule)
        self.assertIn("после", example.rule)
        protocol = self.root / "skills/timmy-code-style/references/review.md"
        reviewer = protocol.read_text(encoding="utf-8").split("## Проверка\n", 1)[1]
        self.assertIn("конфигураци", reviewer)

    def test_green_trunk_is_visible_in_the_guide_and_the_review_protocol(self):
        example = self.examples["D52"]
        review = self.root / "skills/timmy-code-style/references/review.md"
        guide = (self.root / "guide.html").read_text(encoding="utf-8")
        article = guide.split('<article id="d52">', 1)[1].split("</article>", 1)[0]
        self.assertIn("green trunk", example.rule)
        self.assertIn("green trunk", article)
        self.assertIn("green trunk", review.read_text(encoding="utf-8"))
        self.assertIn("reusePassedChecks", example.after)

    def test_visible_transformations_keep_the_internal_encoding_exception(self):
        skill = self.root / "skills/timmy-code-style/SKILL.md"
        self.assertIn("D53", skill.read_text(encoding="utf-8"))
        example = self.examples["D53"]
        self.assertIn("явного согласия", example.rule)
        self.assertIn("внутреннее представление", example.rule)
        for side in (example.before, example.after):
            self.assertIn("May:2026", side)
            self.assertIn("May%3A2026", side)

    def test_storage_rule_covers_operations_on_original_values(self):
        example = self.examples["D53"]
        self.assertIn("одном компоненте", example.rule)
        for operation in ("точный поиск", "поиск подстроки", "разбиение"):
            with self.subTest(operation=operation):
                self.assertIn(operation, example.rule.lower())
        self.assertIn(":20", example.after)
        self.assertIn("%3A", example.after)

    def test_builder_guidance_connects_naming_to_the_working_type(self):
        names = self.examples["N03"].rule
        self.assertIn("SomethingBuilder", names)
        self.assertIn("D54", names)
        example = self.examples["D54"]
        self.assertIn("конструктор", example.rule.lower())
        self.assertIn("MailingBuilder", example.after)
        self.assertIn("Unsubscribe", example.after)

    def test_failure_policy_distinguishes_input_and_storage_errors(self):
        skill = self.root / "skills/timmy-code-style/SKILL.md"
        priorities = skill.read_text(encoding="utf-8").split("## ", 1)[0]
        self.assertIn("надёжность", priorities)
        self.assertIn("D55", priorities)
        self.assertIn("DLQ", self.examples["D14"].after)
        self.assertIn("D55", self.examples["D14"].rule)
        recovery = self.examples["D55"]
        self.assertIn("всю задачу", recovery.rule)
        self.assertIn("CRC", recovery.after)
        self.assertIn("Recompute", recovery.after)
        self.assertIn("stopJobAndAlert", recovery.after)

    def test_automatic_tuning_preserves_user_limits(self):
        design = self.root / "skills/timmy-posd/SKILL.md"
        self.assertIn("D16", design.read_text(encoding="utf-8"))
        self.assertIn("обязана подобрать его автоматически", self.examples["D16"].rule)
        self.assertIn("в крайнем случае", self.examples["D16"].rule.lower())
        self.assertIn("обязан сделать это сам", self.examples["OUSTERHOUT08"].rule)
        self.assertIn("D56", self.examples["OUSTERHOUT08"].rule)
        limits = self.examples["D56"]
        for size in ("8 MB", "100 MB"):
            self.assertIn(size, limits.before)
            self.assertIn(size, limits.after)

    def test_outbound_policy_covers_the_sdk_transport(self):
        outbound = self.examples["D57"]
        self.assertIn("по умолчанию", outbound.rule.lower())
        self.assertIn("обязательна единая политика", outbound.rule)
        self.assertIn("подтвердить их общими контрактными тестами", outbound.rule)
        self.assertIn("обходы автоматически", outbound.rule)
        self.assertIn("SDK", outbound.before)
        self.assertIn("SDK", outbound.after)
        self.assertIn("== 2", outbound.after)
        self.assertIn("timeout", outbound.after)
        self.assertIn("callsWithTelemetryAndTimeout", outbound.after)

    def test_one_api_owner_controls_defaults_and_allowed_overrides(self):
        wrapper = self.examples["D58"]
        self.assertIn("обёртк", wrapper.rule)
        self.assertIn("по умолчанию", wrapper.rule)
        self.assertIn("разрешено менять", wrapper.rule)
        self.assertIn("region", wrapper.before)
        self.assertIn("tenoperations", wrapper.after.lower())
        self.assertIn("OnlyFor", wrapper.after)
        self.assertIn("region", wrapper.after)

    def test_external_measurements_survive_trace_sampling(self):
        self.assertIn("D59", self.examples["D18"].rule)
        observation = self.examples["D59"]
        requirements = (
            "Через общий механизм измеряй длительность и исход каждого внешнего вызова",
            "Если SDK скрывает транспорт, измеряй его публичную операцию",
            "прогресс и пропускную способность ещё во время передачи",
            "стабильные имена операций",
            "Исключи секреты и чувствительные данные, в том числе из текстов ошибок",
            "стоимость инструментирования",
            "агрегируй метрики всех вызовов",
            "для подробных трасс и логов применяй выборку",
            "Автотестами проверь охват, успех, ошибку и отмену",
            "отсутствие чувствительных данных",
        )
        for requirement in requirements:
            self.assertIn(requirement, observation.rule)
        self.assertIn("1%", observation.before)
        self.assertIn("1%", observation.after)
        self.assertIn("always", observation.after)
        self.assertIn("progressBeforeFailure", observation.after)

    def test_error_contract_serves_both_people_and_programs(self):
        example = self.examples["D30"]
        for term in (
            "что случилось",
            "что стало с результатом",
            "как поступить",
            "стабильный тип или код",
            "причину при оборачивании",
            "Таймаут",
            "секреты",
            "выбранное действие",
            "отдельные слова дословно",
        ):
            self.assertIn(term, example.rule)
        self.assertIn("FILE_TOO_LARGE", example.after)
        message = re.search('"([^"]+)"', example.after)
        self.assertIsNotNone(message)
        self.assertIn("actual > uploadLimit", example.after)
        for actual in ("12 MB", "19 MB"):
            rendered = message[1].format(actual=actual, uploadLimit="10 MB")
            self.assertIn(actual, rendered)
            self.assertIn("10 MB", rendered)
            self.assertIn("не загружен", rendered)

    def test_splitting_read_and_write_is_an_exception(self):
        for key in ("D08", "OUSTERHOUT24"):
            self.assertIn("D60", self.examples[key].rule, key)
        example = self.examples["D60"]
        for term in ("Reader", "Writer", "редкое исключение", "сильное обоснование"):
            self.assertIn(term, example.rule)
        self.assertIn("readOnlyLedger", example.after)

    def test_ui_is_an_extra_profile_for_both_roles(self):
        skills = self.root / "skills"
        main = skills / "timmy-code-style"
        ui = (skills / "timmy-ui/SKILL.md").resolve()
        for author in (main / "SKILL.md", main / "references/review.md"):
            links = re.findall(r"\]\(([^)]+)\)", author.read_text(encoding="utf-8"))
            self.assertIn(ui, [(author.parent / link).resolve() for link in links])

        routes = runpy.run_path(str(self.root / "tools/size.py"))["routes"]()
        payloads = {name: content for name, content, *_ in routes}
        entry = ui.read_text(encoding="utf-8").strip()
        for name in ("core", "go", "other", "review-go"):
            self.assertNotIn(entry, payloads[name])
        self.assertIn(entry, payloads["ui"])
        self.assertIn(payloads["other"], payloads["ui"])
        self.assertIn(entry, payloads["review-ui"])
        self.assertNotIn(self.examples["UI01"].before, payloads["ui"])

    def test_ui_examples_are_searchable_under_their_own_headings(self):
        guide = BUILD["render_guide"](
            self.topics, self.cards, self.root, notes=self.notes, bilingual=False
        )
        groups = re.findall(r"<h2>UI · .*?</h2>(.*?)</section>", guide, re.S)
        ids = re.findall(r'<article id="([^"]+)">', "".join(groups))
        expected = [key.lower() for key in self.cards if key.startswith("UI")]
        self.assertTrue(expected)
        self.assertCountEqual(ids, expected)

    def test_each_rule_requires_both_examples(self):
        for topic in self.topics:
            page = self.cards[topic["ids"][0]].page
            source = page.read_text(encoding="utf-8")
            for key in topic["ids"]:
                card = self.cards[key]
                for example in card.examples:
                    for side in ("before", "after"):
                        with self.subTest(key=example.key, side=side):
                            sample = getattr(example, side)
                            body = card.markdown.replace("\n" + sample, "\n", 1)
                            self.assertNotEqual(body, card.markdown)
                            page.write_text(
                                source.replace(card.markdown, body), encoding="utf-8"
                            )
                            with self.assertRaises((ValueError, SyntaxError)):
                                list(BUILD["parse_page"](page, topic, check_code=False))

    def test_registering_a_new_rule_requires_a_pair(self):
        topic = next(group for group in self.topics if "OUSTERHOUT30" in group["ids"])
        topic["ids"].append("J99999")
        catalog = self.root / "tools/catalog.json"
        catalog.write_text(json.dumps(self.topics), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "J99999"):
            self.build_fixture(write=True)
        source = (
            self.source.read_text(encoding="utf-8")
            + """
[J99999]
title = "Назови единицу"
A = "Укажи, в чём измерена длина."
B = "Сколько это в метрах?"
source = "editor"
"""
        )
        before = 'before = "int length = 72;"\n'
        after = 'after = "int lengthInMeters = 72;"\n'
        for partial in ("", before, after):
            self.source.write_text(source + partial, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "J99999"):
                self.build_fixture(write=True)
        self.source.write_text(source + before + after, encoding="utf-8")
        _, cards = self.build_fixture(write=True)
        self.assertIn("lengthInMeters", cards["J99999"].examples[0].after)
        self.build_fixture()

    def test_duplicate_or_malformed_rule(self):
        card = self.cards["OUSTERHOUT30"]
        example, other = self.examples["OUSTERHOUT30"], self.examples["OUSTERHOUT31"]
        source = card.page.read_text(encoding="utf-8")
        copied = card.markdown.replace(example.before, other.before).replace(
            example.after, other.after
        )
        for old, new in (
            (card.markdown, copied),
            (example.before, example.after),
            (example.after, "TODO"),
            (example.after, "…"),
            (example.rule, ""),
            (example.rule, "  \t "),
            (card.title, "   "),
            ("```java", "```python"),
            ("**Как надо**", "**Как не надо**"),
            ("## OUSTERHOUT30.", "## OUSTERHOUT31."),
            ('id="ousterhout31"', 'id="ousterhout30"'),
        ):
            with self.subTest(replacement=new[:16]):
                card.page.write_text(source.replace(old, new, 1), encoding="utf-8")
                with self.assertRaises(ValueError):
                    BUILD["read_cards"](self.root, check_code=False)

    def test_lists_keep_markdown_and_render_escaped_inline_code(self):
        card = self.cards["I01"]
        before = "- Загрузи `<файл>` & <script>.\n- Сохрани `x` `y`."
        after = "1. Открой файл.\n2. Проверь `x < y`."
        item = replace(self.examples[card.key], language="text", before=before, after=after)
        html = READER["render_example"](item, self.notes[card.key])
        self.assertIn(
            "<ul><li>Загрузи <code>&lt;файл&gt;</code> &amp; &lt;script&gt;.</li>\n"
            "<li>Сохрани <code>x</code> <code>y</code>.</li></ul>",
            html,
        )
        self.assertIn(
            "<ol><li>Открой файл.</li>\n<li>Проверь <code>x &lt; y</code>.</li></ol>",
            html,
        )

    def test_single_item_lists_and_paragraphs(self):
        for sample, expected in (
            ("- Файл.", "<ul><li>Файл.</li></ul>"),
            ("1. Файл.", "<ol><li>Файл.</li></ol>"),
            ("1.5 МиБ на `x`.", "<p>1.5 МиБ на <code>x</code>.</p>"),
        ):
            with self.subTest(sample=sample):
                before = BUILD["parse_example"]("I01", "text", sample)
                html = READER["render_example"](
                    replace(self.examples["I01"], language="text", before=before, after="Готово."), self.notes["I01"]
                )
                self.assertIn(expected, html)

    def test_pseudocode_requires_operations_and_consistent_indent(self):
        for invalid in ("Запиши отчёт.", "if ready:\n save()", "\tsave()"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "I01"):
                BUILD["parse_example"]("I01", "pseudo", f"\x60\x60\x60pseudo\n{invalid}\n\x60\x60\x60")

    def test_malformed_list_fails_validation(self):
        for sample in (
            "Две\nстроки",
            "План\n\n- Файл",
            "- Файл\nи продолжение",
            "- Файл\n\n- Имя",
            " - Файл",
            "- Файл\n  - Имя",
            "- - Файл",
            "1. 1. Файл",
            "- Файл\n-  Имя",
            "1. Файл\n2. Имя\t",
            "-",
            "1.",
            "- Файл\n- ",
            "- Файл\n- …",
            "1. Файл\n2. TODO",
            "* Файл",
            "2. Файл",
            "01. Файл",
            "1. Файл\n3. Имя",
            "1. Файл\n1. Имя",
            "- Файл\n2. Имя",
            "1. Файл\n- Имя",
            "- `Начало\n- конец`",
            "1. ``",
            "1. ` `",
        ):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, "I01"):
                BUILD["parse_example"]("I01", "text", sample)


    def test_unregistered_or_missing_page(self):
        page = self.cards["G01"].page
        extra = page.with_name("unregistered.md")
        shutil.copyfile(page, extra)
        with self.assertRaisesRegex(ValueError, "состав"):
            BUILD["read_cards"](self.root, check_code=False)
        extra.unlink()
        page.unlink()
        with self.assertRaisesRegex(ValueError, page.name):
            BUILD["read_cards"](self.root, check_code=False)

    def test_broken_page_or_anchor_in_index(self):
        index = self.cards["OUSTERHOUT30"].page.parents[1] / "java-index.md"
        source = index.read_text(encoding="utf-8")
        for target in ("missing.md", "rules/j01.md#missing"):
            with self.subTest(target=target):
                index.write_text(source + f"\n[См.]({target})\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "ссылка"):
                    BUILD["check_links"](self.root)

    def test_catalog_cannot_overwrite_a_handwritten_profile(self):
        catalog = self.root / "tools/catalog.json"
        indexes = BUILD["indexes"](self.topics, self.cards)
        profiles = (
            set((self.root / "skills").glob("*/references/*.md")) - indexes.keys()
        )
        self.assertIn(self.cards["G01"].page.parents[1] / "go.md", profiles)
        for profile in profiles:
            with self.subTest(profile=profile.name):
                original = profile.read_bytes()
                topics = list(self.topics)
                skill = profile.parents[1].name
                position = next(
                    i for i, topic in enumerate(topics) if topic["skill"] == skill
                )
                topics[position] = {**topics[position], "index": profile.stem}
                catalog.write_text(json.dumps(topics), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "generated"):
                    self.build_fixture(write=True)
                self.assertEqual(profile.read_bytes(), original)

    def test_marker_must_be_first_and_every_destination_checked_before_writing(self):
        indexes = BUILD["indexes"](self.topics, self.cards)
        first, last = next(iter(indexes)), next(reversed(indexes))
        stale = indexes[first] + "\nСтарая строка.\n"
        first.write_text(stale, encoding="utf-8")
        for manual in ("", "# Рукопись\n", "# Заметки\n" + indexes[last]):
            with self.subTest(prefix=manual[:12]):
                last.write_text(manual, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "generated"):
                    self.build_fixture(write=True)
                self.assertEqual(first.read_text(encoding="utf-8"), stale)
                self.assertEqual(last.read_text(encoding="utf-8"), manual)

    def test_broken_link_blocks_creation_of_missing_index(self):
        index = self.cards["OUSTERHOUT30"].page.parents[1] / "java-index.md"
        original = index.read_bytes()
        index.unlink()
        profile = index.with_name("java.md")
        source = profile.read_text(encoding="utf-8")
        profile.write_text(source + "\n[Пример](missing.md)\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ссылка"):
            self.build_fixture(write=True)
        self.assertFalse(index.exists())
        profile.write_text(source, encoding="utf-8")
        self.build_fixture(write=True)
        self.assertEqual(index.read_bytes(), original)

    def test_index_cannot_be_a_link_even_if_the_target_has_a_marker(self):
        index = self.cards["OUSTERHOUT30"].page.parents[1] / "java-index.md"
        target = self.root / "other.md"
        original = index.read_bytes() + b"Other notes\n"
        target.write_bytes(original)
        index.unlink()
        for link in (index.hardlink_to, index.symlink_to):
            with self.subTest(kind=link.__name__):
                link(target)
                with self.assertRaisesRegex(ValueError, "обычный файл|обычного файла"):
                    self.build_fixture(write=True)
                self.assertEqual(target.read_bytes(), original)
                index.unlink()

    def test_d33_is_discoverable_when_updating_test_expectations(self):
        main = self.root / "skills/timmy-code-style"
        example = self.examples["D33"]
        for path in (main / "SKILL.md", main / "references/review.md"):
            with self.subTest(page=path.name):
                self.assertRegex(path.read_text(encoding="utf-8"), r"(?i)эталон.*D33")
        for term in ("обновление эталонов", "updating snapshots", "golden files"):
            with self.subTest(term=term):
                self.assertIn(term, example.rule.casefold())

    def test_d40_reaches_both_roles_and_covers_direct_and_routed_calls(self):
        main = self.root / "skills/timmy-code-style"
        for path in (main / "SKILL.md", main / "references/review.md"):
            with self.subTest(page=path.name):
                self.assertIn("D40", path.read_text(encoding="utf-8"))
        rule = self.examples["D40"].rule.casefold()
        for term in ("от точки входа", "прямой вызов", "регистраци", "сборк", "заглуш"):
            with self.subTest(term=term):
                self.assertIn(term, rule)

    def test_term_in_example_does_not_hide_loss_in_rule(self):
        terms = json.loads((self.root / "tools/terms.json").read_text(encoding="utf-8"))
        card = self.cards["D01"]
        changed = replace(
            card,
            title="Как читать код",
            examples=(
                replace(
                    card.examples[0], rule="Смотри на вызов.", before=terms[card.key]
                ),
            ),
        )
        with redirect_stderr(io.StringIO()) as notes:
            BUILD["editorial"](self.root, {**self.cards, card.key: changed})
        self.assertIn(card.key, notes.getvalue())
        self.assertIn(terms[card.key], notes.getvalue())

    def test_draft_marker_is_allowed_only_inside_code(self):
        path = self.root / "skills/timmy-posd/SKILL.md"
        source = (
            path.read_text(encoding="utf-8")
            + '\n`[TODO]`\n\n```python\nmessage = "[TODO]"\n```\n'
        )
        path.write_text(source, encoding="utf-8")
        BUILD["editorial"](self.root, self.cards)
        for marker in ("[Вставить пример]", "[TODO]", "turn0view0"):
            with self.subTest(marker=marker):
                path.write_text(source + marker + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "заготовка"):
                    self.build_fixture(write=True)

    def test_misalignment_across_languages(self):
        for language, code in (
            ("rust", "fn length() -> i32 {\n  2\n}"),
            ("cpp", "int length() {\n  return 2;\n}"),
            ("java", "int length() {\n  return 2;\n}"),
            ("javascript", "function length() {\n  return 2;\n}"),
            ("go", "func length() int {\n    return 2\n}"),
            ("python", "def length():\n  return 2"),
            ("sh", "make test &&\n make report"),
        ):
            with self.subTest(language=language):
                document = f"```{language}\n{code}\n```\n"
                with self.assertRaisesRegex(ValueError, "форматирование"):
                    BUILD["check_format"]("sample.md", document)

    def test_bad_indent_on_either_side_blocks_regeneration(self):
        card = self.cards["OUSTERHOUT31"]
        source = self.source.read_text(encoding="utf-8")
        for side in ("before", "after"):
            with self.subTest(side=side):
                sample = getattr(self.examples[card.key], side)
                broken = sample.replace("\n    ", "\n  ", 1)
                self.assertNotEqual(broken, sample)
                self.source.write_text(
                    source.replace(sample, broken, 1), encoding="utf-8"
                )
                with self.assertRaisesRegex(ValueError, r"строка \d+ \(OUSTERHOUT31\)"):
                    self.build_fixture(write=True)

    def test_bad_indent_in_entrance_and_short_profile_blocks_build(self):
        for path in (
            self.root / "skills/timmy-code-style/SKILL.md",
            self.root / "skills/timmy-posd/references/java.md",
        ):
            with self.subTest(profile=path.name):
                source = path.read_text(encoding="utf-8")
                broken = "\n```java\nint length() {\n  return 2;\n}\n```\n"
                path.write_text(source + broken, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "форматирование java"):
                    self.build_fixture(write=True)
                path.write_text(source, encoding="utf-8")

    def test_default_profile_includes_all_titles_and_rebuilds_values(self):
        path = self.root / "skills/timmy-code-style/SKILL.md"
        entry = path.read_text(encoding="utf-8")
        lines = entry.splitlines()
        for key, card in self.cards.items():
            self.assertEqual(lines.count(f"{key} {card.title}"), 1)
        layout = self.root / "tools/layout.html"
        html = layout.read_text(encoding="utf-8")
        layout.write_text(html.replace("Явное лучше неявного.", "Явные зависимости."), encoding="utf-8")
        self.build_fixture(write=True)
        self.assertIn("Явные зависимости.", path.read_text(encoding="utf-8"))
        self.build_fixture()

    def test_ten_updates_keep_other_pairs_and_refresh_index(self):
        card = self.cards["OUSTERHOUT31"]
        source = self.source.read_text(encoding="utf-8")
        for revision in range(1, 11):
            with self.subTest(revision=revision):
                title = f"Изменение интервала, редакция {revision}"
                updated = source.replace(card.title, title, 1)
                self.source.write_text(updated, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Обнови"):
                    self.build_fixture()
                _, cards = self.build_fixture(write=True)
                expected = replace(
                    card,
                    title=title,
                    markdown=card.markdown.replace(card.title, title, 1),
                )
                self.assertEqual(cards, {**self.cards, card.key: expected})
                entry = self.root / "skills/timmy-code-style/SKILL.md"
                self.assertIn(f"{card.key} {title}", entry.read_text().splitlines())
        self.build_fixture()

    def test_each_language_can_be_found_by_its_name(self):
        template = (self.root / "tools/layout.html").read_text(encoding="utf-8")
        page = READER["render"](self.topics, self.cards, template, self.notes)
        groups = re.findall(r"<h2>(.*?)</h2>(.*?)</section>", page, re.S)
        for language, name in (
            ("go", "Go"),
            ("cpp", "C++"),
            ("python", "Python"),
            ("java", "Java"),
            ("rust", "Rust"),
        ):
            with self.subTest(language=language):
                visible = {
                    key.upper()
                    for title, body in groups
                    if name in title
                    for key in re.findall(r'<article id="([^"]+)">', body)
                }
                expected = {
                    key
                    for topic in self.topics
                    if topic["language"] == language
                    for key in topic["ids"]
                }
                self.assertEqual(visible, expected)

    def test_requested_rule_only_from_another_working_directory(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", self.root / "tools/build.py", "--rule", "ousterhout30"],
            cwd=self.root / "skills",
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), self.cards["OUSTERHOUT30"].markdown)

    def test_published_guide_stays_in_sync(self):
        page = BUILD["render_guide"](
            self.topics, self.cards, self.root, notes=self.notes, bilingual=False
        )
        path = self.root / "guide.html"
        path.unlink()
        for initial in (None, "obsolete"):
            if initial is not None:
                path.write_text(initial, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "make build"):
                self.build_fixture()
            self.build_fixture(write=True)
            self.assertEqual(path.read_bytes(), page.encode("utf-8"))

    def test_invalid_guide_blocks_index_writes(self):
        index = next(iter(BUILD["indexes"](self.topics, self.cards)))
        stale = index.read_bytes() + b"Stale index\n"
        index.write_bytes(stale)
        guide = self.root / "guide.html"
        target = self.root / "notes.html"
        original = b"Notes"
        target.write_bytes(original)
        guide.unlink()
        for link in (guide.symlink_to, guide.hardlink_to):
            with self.subTest(kind=link.__name__):
                link(target)
                with self.assertRaisesRegex(ValueError, "обычный файл"):
                    self.build_fixture(write=True)
                self.assertEqual(index.read_bytes(), stale)
                self.assertEqual(target.read_bytes(), original)
                guide.unlink()
        (self.root / "tools/layout.html").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "шаблон"):
            self.build_fixture(write=True)
        self.assertEqual(index.read_bytes(), stale)
        self.assertFalse(guide.exists())

    def test_reader_preserves_every_id_and_code_line(self):
        layout = (self.root / "tools/layout.html").read_text(encoding="utf-8")
        html = READER["render"](self.topics, self.cards, layout, self.notes)
        parser = CodeBlocks()
        parser.feed(html)
        parser.close()
        self.assertEqual(parser.ids, [key.lower() for key in self.cards])
        expected = {
            key.lower(): [
                text for item in card.examples for text in (item.before, item.after)
            ]
            for key, card in self.cards.items()
            if card.language != "text"
        }
        for key, card in self.cards.items():
            fragments = []
            for item in card.examples:
                blocks = re.findall(
                    r"^```\w+\n(.*?)\n```$", self.notes[item.key].text, re.M | re.S
                )
                fragments.extend(blocks)
            if fragments:
                expected[key.lower()] = fragments + expected.get(key.lower(), [])
        self.assertEqual(parser.blocks, expected)
        for marker in ("<!-- menu -->", "<!-- cards -->"):
            for count in (0, 2):
                with (
                    self.subTest(marker=marker, count=count),
                    self.assertRaises(ValueError),
                ):
                    READER["render"](
                        self.topics,
                        self.cards,
                        layout.replace(marker, marker * count),
                        self.notes,
                    )

    def test_reader_escapes_text_and_groups_title_with_inline_code(self):
        example = replace(
            self.examples["G01"],
            rule="Если x < y & z",
            after="if x < y {\n\tprint(`<button>`)\n}",
        )
        card = replace(
            self.cards["G01"], title="Множество `Set[T]`", examples=(example,)
        )
        html = READER["article"](card, self.notes)
        self.assertIn("<span>Множество <code>Set[T]</code></span>", html)
        self.assertIn("Если x &lt; y &amp; z", html)
        self.assertIn("&lt;button&gt;", html)
        self.assertNotIn("<button>", html)
        columns = max(
            len(line.expandtabs(4))
            for fragment in (example.before, example.after)
            for line in fragment.splitlines()
        )
        self.assertIn(f'--columns:{columns}"', html)

    def test_wide_samples_keep_indentation_and_scroll_on_screen(self):
        layout = (self.root / "tools/layout.html").read_text(encoding="utf-8")
        declarations = re.findall(r"^pre\s*\{([^}]*)\}", layout, re.M)
        styles = dict(re.findall(r"([a-z-]+)\s*:\s*([^;]+)", ";".join(declarations)))
        self.assertEqual(styles.get("white-space"), "pre")
        self.assertEqual(styles.get("overflow-x"), "auto")
        self.assertEqual(styles.get("tab-size"), "4")
