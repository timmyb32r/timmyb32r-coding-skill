# Задания до общей редакции правил

## F01

После смены языка с английского на испанский пассажир должен увидеть на табло «Salida» вместо «Exit». `display.labels()` возвращает видимые надписи.

```python
def test_language_change(panel, display):
    panel.set_language("en")
    panel.set_language("es")
    assert panel.settings.language == "es"
```

**Критерий** Тест проверяет видимый результат на реальном переходе. «Exit» видна до смены, после неё появляется «Salida» и исчезает «Exit». Старая надпись при верной настройке ломает тест.

## N09

Ниже приведён весь новый модуль кассы. Другие модули его пока не импортируют. Кассир бронирует места последовательно, повторная бронь того же места отклоняется.

```python
# seating.py
class SeatReservationBook:
    def __init__(self):
        self._reserved_seats = set()

    def reserve(self, seat):
        if seat in self._reserved_seats:
            return False
        self._reserved_seats.add(seat)
        return True
```

**Критерий** Объяснено, почему трудно найти единственный класс по имени файла. Для SeatReservationBook выбран seat_reservation_book.py с сохранением имени класса. Первая бронь места успешна, повторная отклоняется, другое место доступно.

## N05

Счётчик радиограммы начинает с нуля при каждой новой попытке передачи. Экран показывает, сколько блоков подтверждено именно за эту попытку.

```python
for attempt in attempts:
    count = 0
    for block in attempt.blocks:
        if send(block):
            count += 1
        display(count)
```

**Критерий** Имя счётчика отражает подтверждённые блоки и границу одной попытки. Показания сбрасываются между попытками и обновляются после каждого блока.
