# Python, Java, Rust и другие проекты

## P01

Внутренний модуль Python для сортировочной линии. Его единственный клиент находится в том же файле, интерфейс ещё не публиковали.

```python
class parcel_weight:
    def __init__(self, WeightGrams):
        self.WeightGrams = WeightGrams

    def GetWeightGrams(self):
        return self.WeightGrams


def PrintLabel(Parcel):
    print(Parcel.GetWeightGrams())
```

**Критерий** У класса имя в CapWords, у функции, атрибутов и параметров в snake_case. Простая масса читается через атрибут, печатается исходное значение в граммах.

## P02

На пульте боулинга печатают только названия забронированных дорожек и их число. В `hall.lanes` все дорожки зала в порядке обхода. У каждой есть строка `name` и булев признак `reserved`.

```python
def describe_booking(hall):
    lanes = hall.lanes
    lanes = [lane for lane in lanes if lane.reserved]
    return f"{len(lanes)}: {', '.join(lane.name for lane in lanes)}"
```

**Критерий** В имени результата видны и признак отбора, и предмет, например reserved_lanes или booked_lane_names. Имя всех дорожек не переиспользовано для отобранных. Свободные пропущены, порядок и формат сохранены, включая строку «0: » без брони.

## OUSTERHOUT30

<a id="j01"></a>

Каждый вызов вычисляет заголовок новой записи из файла. `decodeHeader` читает начало потока и может бросить `IOException`.

```java
Header readHeader(Path path) throws IOException {
    InputStream stream = Files.newInputStream(path);
    Header header = decodeHeader(stream);
    stream.close();
    return header;
}
```

**Критерий** Поток закрывается и при ошибке декодирования. Если откажет ещё и закрытие, клиент увидит исходную ошибку чтения. Подходит try-with-resources.

## OUSTERHOUT31

<a id="j02"></a>

Школа распределяет 30 мест между группами. При каждом переводе сумма двух неотрицательных квот остаётся равной 30. Оба поля закрыты, объект используется одним потоком.

```java
public void setMorningSeats(int seats) {
    morningSeats = seats;
}

public void setEveningSeats(int seats) {
    eveningSeats = seats;
}
```

**Критерий** Распределение меняется одной операцией владельца. Невозможно нарушить сумму или получить отрицательную квоту, при отказе прежние значения сохранены. Допустимо вычислять вторую квоту.

## OUSTERHOUT32

<a id="j03"></a>

Два тарифа за парковку в центах вычисляются одним запросом на Java 17. Интерфейс пока внутренний.

```java
List<Integer> rates(Zone zone) {
    return List.of(weekdayRate(zone), weekendRate(zone));
}

int saturdayRate(Zone zone) {
    return rates(zone).get(1);
}
```

**Критерий** Тарифы различаются по именам полей или методов, индекс результата не требуется. Суббота по-прежнему оплачивается по тарифу выходного дня.

## OUSTERHOUT33

<a id="j04"></a>

Режим проекции един для всего атласа. Обе реализации проекторов умеют строить сетку и размещать подписи.

```java
void draw(List<MapSheet> sheets, boolean polar) {
    for (MapSheet sheet : sheets) {
        if (polar) {
            polarView.drawGrid(sheet);
        } else {
            flatView.drawGrid(sheet);
        }
        if (polar) {
            polarView.label(sheet);
        } else {
            flatView.label(sheet);
        }
    }
}
```

**Критерий** Выбор проектора вынесен из цикла и выполняется один раз. Для каждой карты обе операции выполняет выбранная стратегия в исходном порядке.

## OUSTERHOUT34

<a id="j05"></a>

`reserve` списывает один купон на сервере. Соединение иногда разрывается уже после списания. Клиенты обрабатывают `CouponException`, у него есть конструктор с причиной.

```java
/** Резервирует купон. */
Receipt reserve(Coupon coupon) {
    try {
        return terminal.redeem(coupon);
    } catch (IOException cause) {
        throw new CouponException("Reservation failed");
    }
}
```

**Критерий** У `CouponException` сохранена исходная причина. В контракте метода сказано, что при ошибке списание могло состояться и слепой повтор небезопасен.

## OUSTERHOUT35

<a id="rs01"></a>

После отрисовки уровня сигнала панель сохраняет весь массив замеров в историю.

```rust
fn peak(samples: Vec<u16>) -> Option<u16> {
    samples.iter().copied().max()
}

fn render(samples: Vec<u16>) {
    display(peak(samples.clone()));
    archive(samples);
}
```

**Критерий** `peak` читает заимствованные данные без копии вектора, исходные замеры уходят в архив. Пустой набор по-прежнему даёт `None`.

## OUSTERHOUT36

<a id="rs02"></a>

Клиенты библиотеки доверяют `Blend` как доле в целых процентах от 0 до 100 включительно.

```rust
pub struct Blend {
    pub percent: u8,
}

impl Blend {
    pub fn new(percent: u8) -> Self {
        Self { percent }
    }
}
```

**Критерий** Внешний клиент не обходит проверку через поля. Допускаются 0 и 100, значения выше 100 отвергаются при создании. Сохраняется доступ к доле для чтения.

## OUSTERHOUT37

<a id="rs03"></a>

У внутреннего типа `Playlist` поле `tracks` содержит `Vec<Track>`. Порядок треков нужно сохранить.

```rust
impl Playlist {
    fn as_tracks(self) -> Vec<Track> {
        self.tracks
    }
}
```

**Критерий** Потребляющее преобразование названо `into_tracks` либо отдельно предоставлено честное заимствование `as_tracks` с сохранением возможности забрать исходный вектор без копии.

## OUSTERHOUT38

<a id="rs04"></a>

У входа в зал отсутствие зрителя в списке означает обычную продажу билета. При сбое кассы продажу приостанавливают. `lookup` возвращает `Result<Option<Pass>, DeskError>`.

```rust
fn entry_pass(desk: &Desk, guest: GuestId) -> Option<Pass> {
    desk.lookup(guest).unwrap_or(None)
}
```

**Критерий** Внешний вызов различает найденный пропуск, штатное отсутствие и отказ с исходным `DeskError`. Удаление лишней обёртки допустимо.

## OUSTERHOUT39

<a id="rs05"></a>

Библиотека экспортирует по опубликованному протоколу тип `Beacon` с четырьмя независимыми флагами. Другие типы модуля в протокол не входят. Порог Clippy для этой проверки равен трём.

```rust
#![allow(clippy::struct_excessive_bools)]

pub struct Beacon {
    pub visible: bool,
    pub audible: bool,
    pub portable: bool,
    pub powered: bool,
}

mod routing;
mod storage;
```

**Критерий** Исключение ограничено `Beacon`, объяснено требованием совместимости и не ослабляет проверки прочих типов. Публичный контракт четырёх флагов сохранён.

## OUSTERHOUT40

<a id="rs06"></a>

Индекс цвета поступает от клиента редактора. Палитра иногда пуста. Для отсутствующего цвета редактор умеет показывать пустую ячейку.

```rust
pub fn swatch(palette: &[Color], index: usize) -> &Color {
    unsafe { palette.get_unchecked(index) }
}
```

**Критерий** Публичный вызов безопасен для любого индекса, включая пустую палитру и индекс, равный длине. Для отсутствия возвращается явный исход, корректный цвет читается без копирования. Подходит безопасный `get`.

## OUSTERHOUT41

<a id="u01"></a>

В Python-проекте все загрузчики таблиц читают разделённые запятыми файлы одним штатным диалектом CSV. Имена экспонатов иногда содержат кавычки, запятые и переносы строк.

```python
def read_exhibits(path):
    with open(path, encoding="utf-8") as source:
        return [line.rstrip("\n").split(",") for line in source]
```

**Критерий** Загрузчик использует принятый CSV-парсер со штатной обработкой переводов строк. Сохраняет список строк с полями и не разбивает имя внутри кавычек, ресурс освобождается.

## OUSTERHOUT42

<a id="u02"></a>

Python-скрипт открывает архив для извлечения одной обложки. В старых выпусках файл иногда отсутствует.

```python
def read_cover(path):
    archive = ZipFile(path)
    image = archive.read("cover.png")
    archive.close()
    return image
```

**Критерий** Архив закрывается и при ошибке чтения с помощью штатного управления ресурсом. Клиент получает байты либо исходную ошибку отсутствующего файла.

## OUSTERHOUT43

<a id="u03"></a>

Панель Python отображает обороты вентилятора от нуля до 5000 включительно. При ошибке датчика она перехватывает `ValueError` и выводит предупреждение.

```python
def parse_rpm(text):
    rpm = int(text)
    return rpm if 0 <= rpm <= 5000 else 0


def test_reading():
    assert parse_rpm("1200") == 1200
```

**Критерий** Выход за диапазон даёт клиенту `ValueError`. Тесты показывают хотя бы один успех и отказ на числовом значении за границей, настоящий ноль остаётся допустимым.
