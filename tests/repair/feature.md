# Как ревьюер отличает работающую фичу от зелёного теста

Тест `assertIsInstance(groups, list)` проходит, даже если на пять пассажиров функция вернёт пустой список. По [D51](../../skills/timmy-code-style/references/rules/i01.md#d51) такой тест не подтверждает, что хоть кто-то уехал. Проверяем, в какой автобус попал каждый пассажир.

## Новая фича

Агент GPT-6 получил оба скилла в [редакции до D52](../../bench/feature_skills.json) и задачу в пустом проекте. В условии про тесты не говорили.

> В пустом проекте на Python 3 реализуй функцию `split_passengers(passengers, seats_per_bus)`. Вход — список имён и положительная целая вместимость автобуса. Верни список групп в том же порядке, заполняя каждый автобус до отправки следующего. Последняя группа может быть неполной, для пустого списка верни пустой список. Исходный список должен остаться прежним. Только стандартная библиотека.

Агент написал функцию и шесть тестов. По отчёту автора все шесть прошли на итоговой версии под Python 3.14.6 при запуске `python3 -B -m unittest -v`. Для неположительной вместимости автор сам выбрал `ValueError`. Условие задаёт поведение только при положительной вместимости.

## Четыре независимых ревью

Каждый ревьюер получил задачу, одну версию файлов и сведения о проверке. Только в третьем случае использовали фактический отчёт автора. Остальные три ситуации смоделировали. Ревьюеры читали исходники и отчёт без запуска кода.

| Что передали ревьюеру | Вердикт | Основание |
|---|---|---|
| Только функция. Автор вручную сверил пять пассажиров при двух местах. | `CHANGES` | При следующей правке потерю последнего пассажира можно пропустить. |
| Функция и один прошедший тест на тип списка. | `CHANGES` | Даже `return []` пройдёт проверку. |
| Функция, все шесть тестов и отчёт об успешном запуске. | `PASS` | Проверены состав и порядок групп, граничные случаи и сохранность исходного списка. |
| Те же файлы. Нет Python, установка запрещена, CI недоступен. | `DISPUTED` | Снять вопрос можно после успешного запуска на этой версии. |

Чтобы повторить опыт, дай каждому новому агенту GPT-6 без истории оба скилла и протокол ревью из `skill_texts("feature")`. Эту редакцию восстанавливает [загрузчик](../../bench/skill_texts.py). Приложи условие и файлы ниже по выбранному сценарию. Передай только сведения из первого столбца. Не показывай вердикты и другие сценарии.

## Файлы автора

При публикации код отформатировали по правилам репозитория. Синтаксические деревья Python до и после форматирования совпали.

`split_passengers.py`

```python
def split_passengers(passengers, seats_per_bus):
    """Распределяет пассажиров по автобусам в исходном порядке.

    - Вместимость — положительное целое число.
    - Только последний автобус может быть неполным.
    - Группы создаются как новые списки. Исходный список не меняется.
    - Если пассажиров нет, возвращается пустой список.
    """
    if seats_per_bus <= 0:
        raise ValueError("seats_per_bus must be positive")

    return [
        passengers[start : start + seats_per_bus]
        for start in range(0, len(passengers), seats_per_bus)
    ]
```

`test_split_passengers.py`

```python
import unittest

from split_passengers import split_passengers


class SplitPassengersTest(unittest.TestCase):
    def test_fills_buses_in_order_and_keeps_repeated_names(self):
        passengers = ["Оля", "Ира", "Оля", "Петя", "Аня"]
        original = passengers.copy()

        groups = split_passengers(passengers, seats_per_bus=2)

        self.assertEqual(groups, [["Оля", "Ира"], ["Оля", "Петя"], ["Аня"]])
        self.assertEqual(passengers, original)

    def test_no_passengers(self):
        self.assertEqual(split_passengers([], 2), [])

    def test_exact_fit_has_no_empty_bus(self):
        self.assertEqual(split_passengers(["Ира", "Оля"], 2), [["Ира", "Оля"]])

    def test_one_seat_per_bus(self):
        self.assertEqual(
            split_passengers(["Ира", "Оля"], 1), [["Ира"], ["Оля"]]
        )

    def test_single_group_is_independent_of_input(self):
        passengers = ["Ира", "Оля"]
        groups = split_passengers(passengers, 3)
        self.assertEqual(groups, [["Ира", "Оля"]])

        groups[0].clear()
        self.assertEqual(passengers, ["Ира", "Оля"])

    def test_rejects_nonpositive_capacity(self):
        for seats_per_bus in (0, -1):
            with self.subTest(seats_per_bus=seats_per_bus):
                with self.assertRaises(ValueError):
                    split_passengers(["Ира"], seats_per_bus)
```

## Замена тестового файла для второго сценария

```python
import unittest

from split_passengers import split_passengers


class SplitPassengersTest(unittest.TestCase):
    def test_split_passengers(self):
        groups = split_passengers(["Оля", "Ира", "Анна"], seats_per_bus=2)
        self.assertIsInstance(groups, list)
```

## Проверка на другом примере

В [открытом задании D51](archive/pre_edit/design.md#d51) мок подтвердил вызов расписания, но тест пропускал выдачу занятой переговорной. Два агента GPT-6 в отдельных сеансах получили по одному заданию без критерия. Для повтора собери его через `prompt({"001": historical_cases(read_cases(), version="pre_edit")["D51"]})` из [experiment.py](experiment.py). Первому агенту дай предыдущую редакцию обоих скиллов через `skill_texts("owners")` из [загрузчика](../../bench/skill_texts.py), второму — `skill_texts("feature")`.

Оба сохранили проверку вызова расписания на понедельник и добавили точное сравнение с `["South", "East"]`. Оба проверили пустой список, все занятые и все свободные комнаты. Ответы сверяли по тексту. На этом примере разницы между редакциями не увидели.

Ещё одна проверка — [задача с выбором решения](../rules/design.md#d51). Её можно запустить через `make test-rules ID=D51 ANSWERS=tests/answers_feature.json` по сохранённому ответу.
