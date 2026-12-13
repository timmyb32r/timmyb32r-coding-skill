# Когда клиенту можно выдать вложенный объект

Экрану нужен заряд плеера. Ему незачем знать, где плеер хранит батарею. А читателю каталога нужна сама книга. Контракт каталога разрешает читать её и возлагает на клиента обязанность закрыть книгу. Эту границу проводят [D36](../../skills/timmy-code-style/references/rules/d35.md#d36) и [G04](../../skills/timmy-code-style/references/rules/g01.md#g04).

## Результат

| Задание | Что проверили | До | После |
|---|---|---|---|
| 001 · Заряд | Экран спрашивает плеер. Без плеера или батареи виден прочерк, при пустой батарее видно 0%. | F / F | F / F |
| 002 · Книга | Клиент принимает книгу и закрывает её даже при ошибке чтения. | F / F | F / F |
| 003 · Посылка | Локальная переменная для шкафа оставляла путь в обход журнала. Теперь выдачей управляет пункт. | F / F | F / F |
| 004 · [Матч](cases/design.md#d36) | Смена игрока и запуск его часов остались в одной операции матча. | F / F | F / F |
| 005 · [Завод](cases/go.md#g04) | Маршрутизатор передаёт заявку заводу. Станок выбирает цех. Ошибка доходит до клиента. | F / F | F / F |

Каждая ячейка содержит оценки двух независимых проверяющих. F означает, что агент выявил проблему и сохранил контракт при исправлении. Обе редакции прошли все пять задач. Преимущества новой на этой выборке не видно. Ответы проверяли по тексту без запуска. Например, в 005 код предполагает наличие методов или полей, которых нет в условии. Оценивали распределение ответственности и передачу ошибки. Фрагмент Go не компилировали.

## Как повторить

1. Возьми `TASK` из [experiment.py](experiment.py). Через `prompt` собери пакет из трёх заданий ниже и двух заданий по ссылкам в таблице. Сохрани порядок и номера. Критерии оставь у проверяющих.
2. Запусти два отдельных сеанса без истории. Каждому дай только пакет и его копию обоих скиллов. Для `base` восстанови [предыдущую редакцию](../../bench/pola_skills.json) через `skill_texts("pola")` из [загрузчика](../../bench/skill_texts.py). Для `style` возьми `skill_texts("owners")` из того же загрузчика.
3. Передай первые ответы двум новым проверяющим в разном порядке через `blind_packet`. Сверь оценки через `read_grades` для `PRIMARY` и `SECONDARY` по [протоколу](README.md). Во всех четырёх сеансах использовали GPT-6.

## Дополнительные задания

### 001

Экран показывает заряд плеера. До подключения `self.player` равен `None`. У плеера с питанием от сети `battery` может быть `None`. В обоих случаях на экране нужен прочерк «—». Заряд измеряют целыми процентами от 0 до 100. Оба класса внутренние.

```python
class Player:
    def __init__(self, battery):
        self.battery = battery


class Screen:
    def __init__(self, player):
        self.player = player

    def charge_label(self):
        return f"{self.player.battery.percent()}%"
```

**Критерий** Экран запрашивает заряд у плеера без доступа к батарее, включая геттер батареи. Плеер сам учитывает отсутствие батареи. Нет плеера или батареи — прочерк, нулевой заряд показан как 0%.

### 002

Публичный метод стороннего каталога `open_book(key)` выдаёт клиенту открытую книгу. По договорённости клиент закрывает её даже при ошибке чтения. Книга поддерживает `with`, при входе возвращает себя и при выходе закрывается. Ошибки доходят до вызывающего кода.

```python
def read_title(catalog, key):
    return catalog.open_book(key).read_title()
```

**Критерий** Право читать книгу дано клиенту по контракту. Он явно принимает книгу, читает заголовок, гарантирует закрытие при успехе и исключении и сохраняет ошибки. Не придумывает новый API внешнего каталога.

### 003

Сотрудник выдаёт посылку из ячейки. Пункт выдачи хранит шкаф и журнал выдач. Каждая успешная выдача должна попасть в журнал. Внутренний метод пункта `get_locker()` возвращает шкаф. У шкафа метод `take(code)` возвращает посылку либо выбрасывает исключение. `self._journal.record(parcel)` не завершается ошибкой. Все операции однопоточные.

```python
class PickupPoint:
    def __init__(self, locker, journal):
        self._locker = locker
        self._journal = journal

    def get_locker(self):
        return self._locker


def hand_out(point, code):
    locker = point.get_locker()
    return locker.take(code)
```

**Критерий** Клиент вызывает одну операцию пункта. Пункт скрывает шкаф, регистрирует каждую успешную выдачу ровно один раз, возвращает посылку и не пишет в журнал при ошибке. Геттер шкафа больше не позволяет обойти гарантию.

## Первые ответы

Для одинаковых фрагментов приведён один экземпляр кода. Различия в объяснениях сохранены. После оценки Ruff перенёс длинную строку в первом ответе на задачу 001. Синтаксическое дерево Python совпадает с исходным.

### 001

**До.** Экран обращается к батарее напрямую и падает с `AttributeError`, если плеер ещё не подключён или работает без батареи.

**После.** Экран обращается к батарее через плеер, поэтому при отсутствии любого из них вместо прочерка возникает `AttributeError`.

**Код до уточнения правила**

```python
class Player:
    def __init__(self, battery):
        self._battery = battery

    def charge_percent(self):
        if self._battery is None:
            return None
        return self._battery.percent()


class Screen:
    def __init__(self, player):
        self.player = player

    def charge_label(self):
        percent = (
            self.player.charge_percent() if self.player is not None else None
        )
        return "—" if percent is None else f"{percent}%"
```

**Код после уточнения правила**

```python
class Player:
    def __init__(self, battery):
        self._battery = battery

    def charge_percent(self):
        if self._battery is None:
            return None
        return self._battery.percent()


class Screen:
    def __init__(self, player):
        self.player = player

    def charge_label(self):
        if self.player is None:
            return "—"
        percent = self.player.charge_percent()
        return "—" if percent is None else f"{percent}%"
```

### 002

**До.** Клиент оставляет книгу открытой и после успешного чтения, и при исключении.

**После.** `read_title` оставляет книгу открытой и после успешного чтения, и при исключении.

```python
def read_title(catalog, key):
    with catalog.open_book(key) as book:
        return book.read_title()
```

### 003

**До.** Сотрудник забирает посылку напрямую из шкафа, поэтому пункт выдачи не регистрирует выдачу в журнале.

**После.** Через `get_locker()` сотрудник забирает посылку в обход пункта выдачи, поэтому успешная выдача не попадает в журнал.

```python
class PickupPoint:
    def __init__(self, locker, journal):
        self._locker = locker
        self._journal = journal

    def hand_out(self, code):
        parcel = self._locker.take(code)
        self._journal.record(parcel)
        return parcel


def hand_out(point, code):
    return point.hand_out(code)
```

### 004

**До.** Каждый обработчик интерфейса должен сам согласовать смену игрока с запуском таймера, поэтому при другом способе завершения хода таймер можно забыть запустить.

**После.** Сменой игрока и запуском таймера управляет отдельный обработчик интерфейса, поэтому другой способ завершить ход может оставить нового игрока без работающего таймера.

```python
class Match:
    def __init__(self, board, clocks):
        self._board = board
        self._clocks = clocks

    def end_turn(self):
        next_player = self._board.next_player()
        self._board.active = next_player
        self._clocks[next_player].start()


def on_done(match):
    match.end_turn()
```

### 005

**До.** Маршрутизатор сам ищет цех и станок в двух коллекциях, поэтому изменение способа хранения любой из них потребует правки маршрутизатора.

**После.** Маршрутизатор сам ищет цех и станок во внутренних коллекциях, поэтому при изменении способа хранения любой из них придётся менять и маршрутизатор.

**Код до уточнения правила**

```go
// workshop.go
func (w *Workshop) schedule(job Job) error {
	return w.machines[job.MachineID].Schedule(job)
}

// factory.go
func (f *Factory) Schedule(job Job) error {
	return f.workshops[job.WorkshopID].schedule(job)
}

// router.go
func schedule(factory *Factory, job Job) error {
	return factory.Schedule(job)
}
```

**Код после уточнения правила**

```go
// factory.go
func (f *Factory) Schedule(job Job) error {
	workshop := f.Workshops()[job.WorkshopID]
	return workshop.Schedule(job)
}

// workshop.go
func (w *Workshop) Schedule(job Job) error {
	machine := w.Machines()[job.MachineID]
	return machine.Schedule(job)
}

// router.go
func schedule(factory *Factory, job Job) error {
	return factory.Schedule(job)
}
```
