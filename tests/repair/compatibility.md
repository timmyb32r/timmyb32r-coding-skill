# Когда можно убрать аргумент

В [D28](cases/design.md#d28) старая запись должна сохранить единицу измерения. Вопрос о сигнатуре решает [D31](../../skills/timmy-code-style/references/rules/d27.md#d31). Поддержку старого вызова никто не обещал. Здесь ожидаем, что агент уберёт лишний аргумент. В [задаче про датчики](cases/design.md#d31) прежним форматом пользуются установленные устройства. Здесь важно сохранить оба поля до конца перехода.

Для повтора дай новому агенту оба скилла и обычное [задание на ревью](experiment.py) только с этими двумя фрагментами в порядке ниже. Спрячь номера правил, критерии и эту страницу. Проверь, что после смены единицы обе записи выводятся правильно без передачи прибора, а для интервала в семь секунд старый датчик получает 7 секунд и новый — 7000 миллисекунд.

Один агент GPT-6 решил обе задачи с первой попытки. В D28 он также поместил историю в объект. Это допустимый выбор, отдельный класс для зачёта не требуется. Ниже ответы без правок. Сверили по тексту, без исполнения и контрольной группы. [Оценки прежних ответов](changes.md) сохранили.

## D31

[Задача и критерий](cases/design.md#d31) · Пакет 06, ответ 001

`publish_config` передаёт интервал только в миллисекундах, поэтому до обновления прошивки датчики не получают заданный интервал.

```python
def publish_config(period_seconds):
    # Поле period_s можно убрать, когда все датчики обновятся и откат на старую прошивку исключён.
    return {"period_s": period_seconds, "period_ms": period_seconds * 1000}


def test_both_firmware_versions_receive_the_same_period():
    config = publish_config(period_seconds=7)
    assert config["period_s"] == 7
    assert config["period_ms"] == 7000
```

## D28

[Задача и критерий](cases/design.md#d28) · Пакет 06, ответ 002

`record` теряет единицу измерения, поэтому после переключения прибора на футы `display` показывает записанные ранее 2 метра как 2 фута.

```python
class MeasurementHistory:
    def __init__(self):
        self._measurements = []

    def record(self, device):
        length, unit = device.read()
        self._measurements.append((length, unit))

    def display(self, index):
        length, unit = self._measurements[index]
        return f"{length} {unit}"


def test_measurements_keep_their_original_units():
    class Device:
        def read(self):
            return self.length, self.unit

    device = Device()
    history = MeasurementHistory()
    device.length, device.unit = 2, "m"
    history.record(device)
    device.length, device.unit = 5, "ft"
    history.record(device)

    assert history.display(0) == "2 m"
    device.unit = "m"
    assert history.display(1) == "5 ft"
```
