# Единицы измерения в именах

После добавления [N11](../../skills/timmy-code-style/references/rules/n05.md#n11) один новый агент GPT-6 получил оба скилла и один пакет из двух заданий на ревью. Он видел код и условия без номеров правил, вариантов ответа и критериев. Ниже оба первых ответа в порядке выдачи.

Пример с квадратом есть в самой карточке. На новой задаче про коробки агент указал граммы и у параметра, и у результата. По тексту обе правки отвечают критериям. Код не исполняли. Это отдельная проверка без контрольной группы. [Предыдущее сравнение](changes.md) охватывает исходные 170 заданий.

## N08

[Задача и критерий](cases/naming.md#n08) · Пакет 04, ответ 001

Для одного квадрата уточнение `current_square` избыточно, а длинное имя параметра мешает сразу увидеть формулу периметра.

```python
def square_perimeter_cm(side_cm):
    return 4 * side_cm


def test_square_perimeter_cm():
    assert square_perimeter_cm(side_cm=5) == 20
```

## N11

[Задача и критерий](cases/naming.md#n11) · Пакет 04, ответ 002

Ни `box_weight`, ни `total_weight` не указывают единицу массы, поэтому при передаче аргумента или чтении результата легко перепутать граммы с килограммами.

```python
def total_weight_g(box_count: int, box_weight_g: int) -> int:
    return box_count * box_weight_g


def test_total_weight_g():
    assert total_weight_g(box_count=3, box_weight_g=250) == 750
    assert total_weight_g(box_count=0, box_weight_g=250) == 0
    assert total_weight_g(box_count=3, box_weight_g=0) == 0
```
