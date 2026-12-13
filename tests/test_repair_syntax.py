"""Проверка синтаксиса не исполняет фрагменты и не склеивает разные файлы."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

CHECK = runpy.run_path(str(Path(__file__).parent / "repair/syntax.py"))
Case = CHECK["RUN"]["Case"]


def example(language, code):
    return Case("I01", f"Данные\n\n```{language}\n{code}\n```", "Цель", Path("test.md"))


class SyntaxTests(unittest.TestCase):
    def test_python_is_parsed_without_execution(self):
        group = {"001": example("python", 'raise ValueError("Ошибка")')}
        self.assertEqual(CHECK["check_group"](group), {"python": 1})
        invalid = {"001": "Описание\n\n```python\nif :\n```"}
        with self.assertRaisesRegex(ValueError, "I01"):
            CHECK["check_group"](group, invalid)

    def test_each_file_is_parsed_separately_and_counted_as_one_answer(self):
        first = "export const total = 5"
        second = 'import {total} from "./first.js"'
        code = f"// first.js\n{first}\n// second.js\n{second}"
        group = {"001": example("javascript", code)}
        with patch("subprocess.run") as parse:
            parse.return_value.returncode = 0
            counts = CHECK["check_group"](group)
        self.assertEqual(counts, {"javascript": 1})
        self.assertEqual(
            [call.kwargs["input"].strip() for call in parse.call_args_list],
            [first, second],
        )

    def test_file_name_alone_does_not_count_as_code(self):
        with self.assertRaisesRegex(ValueError, "нет кода"):
            CHECK["check_group"]({"001": example("go", "// empty.go")})

    def test_cpp_member_and_call_keep_separate_scopes(self):
        for marker in ("// test", "// Тест"):
            code = f"int Read() const&;\n{marker}\nCheck();"
            case = Case("C03", f"Метод\n\n```cpp\n{code}\n```", "Цель", Path("test.md"))
            (fragment,) = CHECK["fragments"](case, code)
            self.assertIn("class Concert {\nint Read() const&;", fragment)
            self.assertIn("void Test() {", fragment)
            self.assertTrue(fragment.index("void Test()") < fragment.index("Check()"))
