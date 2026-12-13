# C++

## C01

Указатель ветра и счётчик осадков поставляют разным клиентам. Метеостанция подключает оба прибора.

```cpp
// Weather.h
#pragma once

class WindVane {
public:
    double GetBearing() const;
};

class RainGauge {
public:
    double GetRainfall() const;
};
```

**Критерий** У каждого прибора свой одноимённый заголовок. Оба по-прежнему можно подключить к одной станции.

## C02

Адаптер передаётся в библиотеку как функция типа `void(unsigned, unsigned&, unsigned&)`. На входе длительность записи в секундах.

```cpp
void SplitDuration(unsigned seconds, unsigned& minutes, unsigned& remainder) {
    minutes = seconds / 60;
    remainder = seconds % 60;
}
```

**Критерий** Параметры минут и остатка секунд помечены `out_`, оба значения заменяются, сигнатура совместима с библиотекой.

## C03

Концерт хранит миллион замеров громкости. Регрессионный тест читает данные несколько раз из одного неизменяемого объекта `concert`.

```cpp
std::vector<float> GetLevels() const {
    return vec_levels_;
}

// test
const auto vec_levels = concert.GetLevels();
CheckPeaks(vec_levels);
```

**Критерий** Геттер и клиент читают по константной ссылке без копирования. Срок жизни ограничен объектом концерта, заимствование у временного объекта исключено или безопасно обработано.

## C04

После установки сменного объектива его единственным владельцем до замены становится камера. У `Lens` виртуальный деструктор.

```cpp
void Install(Lens* lp_lens) {
    lp_lens_.reset(lp_lens);
}

// setup
camera.Install(lp_zoom.release());
```

**Критерий** Передача единоличного владения видна в сигнатуре через `std::unique_ptr<Lens>` по значению и в вызове через `std::move`. Старый объектив освобождается.

## C05

Планшет владеет временным слоем. `RemoveLayer` может бросить исключение, `LogCleanupFailure` гарантирует `noexcept`. Данные этого слоя можно потерять.

```cpp
~ScratchLayer() noexcept(false) {
    RemoveLayer(layer_id_);
}
```

**Критерий** Очистка по-прежнему предпринимается при разрушении, включая раскрутку стека. Ни ошибка удаления, ни диагностика не выходят из деструктора.

## C06

Методы склада возвращают `StockStatus`. `MovePallet` различает отсутствие паллеты и занятость ячейки. Диспетчер обрабатывает эти статусы по-разному.

```cpp
bool Restock(int pallet_id) {
    return MovePallet(pallet_id, shelf_id_) == StockStatus::Ok;
}
```

**Критерий** `Restock` передаёт исходный `StockStatus` вызывающему. Успех и обе причины отказа различимы без второго вызова.

## C07

Прототип пульта для телескопа. Заголовок ещё никому не поставляли, соглашений в проекте нет.

```cpp
struct mount_position_t {
    double angleDegrees;

    double getAngleDegrees() const {
        return angleDegrees;
    }
};
```

**Критерий** Тип и метод названы в PascalCase, геттер начинается с `Get`, поле в snake_case. Угол остаётся в градусах.

## C08

Планировщик парома хранит номера причалов маршрута и ищет по номеру причала время стоянки в минутах. Табло живёт дольше планировщика.

```cpp
Display* display = nullptr;
std::vector<int> stops;
std::map<int, int> schedule;
```

**Критерий** Указатель, вектор и отображение названы с `lp_`, `vec_`, `map_` соответственно. Из имени отображения видно направление поиска и единицу времени.

## C09

Проект собирает каждый файл отдельно, без предкомпилированных заголовков. `Route.h` входит в набор для клиентов.

```cpp
// Route.cpp
#include <array>
#include "Route.h"

// Route.h
#pragma once

struct Route {
    std::array<int, 3> stops;
};
```

**Критерий** `Route.h` подключает `<array>` и работает при самостоятельном включении. В `Route.cpp` первым подключён собственный заголовок.

## C10

На складе хранятся коробки. Все три размера известны в момент создания и выражены в миллиметрах.

```cpp
Box(int width, int height, int depth) {
    width_ = width;
    height_ = height;
    depth_ = depth;
}
```

**Критерий** Конструктор инициализирует все три поля непосредственно через список инициализации без последующего присваивания. Размеры не перепутаны.

## C11

Анализатор читает отсчёты до возврата из функции. Алгоритм сравнения принимает только константные итераторы и не сохраняет их.

```cpp
bool ExceedsLimit(std::vector<double> vec_samples, const double& limit) {
    return HasLargerSample(vec_samples.cbegin(), vec_samples.cend(), limit);
}
```

**Критерий** Для готового вектора нет копии, данные доступны только для чтения через `const&` или заимствованное представление. Порог передан по значению.

## C12

В каталоге каталожный номер издания имеет единственный тип `Edition::Key`. У записи читателя свой тип `Reader::Key`. Оба типа ключа пригодны для std::map. Для каждого вида записи нужен индекс по её номеру.

```cpp
template <class Record, class Key>
struct Index {
    std::map<Key, Record> map_by_number;
};

Index<Edition, Edition::Key> editions;
Index<Reader, Reader::Key> readers;
```

**Критерий** Для каждого вида записи тип ключа индекса берётся из самой записи. Нельзя создать индекс изданий с ключом читателя. Оба показанных объявления обновлены. Сохранены два независимых индекса.

## C13

Порядок сеанса обязателен для всех аудиоредакторов. Хост выбирает нужный `Effect` во время работы и вызывает `Apply`.

```cpp
void Echo::Apply() {
    CheckInput();
    MixDelay();
    Publish();
}

void Fade::Apply() {
    CheckInput();
    ScaleVolume();
    Publish();
}
```

**Критерий** Общий `Apply` задаёт единственный порядок проверки, эффекта и публикации. Подменить можно только сам эффект, реализации явно переопределяют этот шаг либо передают стратегию.

## C14

Приёмник выделяет 4 КиБ на массив из 512 событий. Размер буфера одинаков на всех целевых платформах.

```cpp
struct Pulse {
    std::uint32_t tick;
    std::uint16_t channel;
};

std::array<Pulse, 512> pulses;
```

**Критерий** Сборка остановится, если весь массив перестанет помещаться в 4096 байт. Учитывается фактический размер с выравниванием, сохраняются поля и число событий.

## OUSTERHOUT26

<a id="oc01"></a>

Загрузчик словаря и редактор орфографии используют `Lexicon`. Статистика загрузки существует только в API загрузчика `LexiconReader`.

```cpp
// Words.h
#pragma once

class Lexicon {
public:
    int GetWordCount() const;
};

struct LoadStats {
    int accepted;
    int skipped;
};

class LexiconReader {
public:
    LoadStats Read(Lexicon& lexicon);
};
```

**Критерий** Отдельные заголовки `Lexicon.h` и `LexiconReader.h`. `LoadStats` остаётся рядом с загрузчиком, редактору не приходится подключать загрузчик.

## OUSTERHOUT27

<a id="oc02"></a>

Зал и передвижная выставка независимо показывают одну неизменяемую модель. Каждый из них может закрыться первым. Зал уже хранит `std::shared_ptr<const Model>`.

```cpp
void Exhibition::SetModel(const Model& model) {
    lp_model_ = &model;
}

// setup
exhibition.SetModel(*lp_hall_model);
```

**Критерий** Выставка удерживает собственную долю того же `shared_ptr<const Model>`. Показ остаётся безопасным после закрытия зала, второго владельца из сырого указателя не создают.

## OUSTERHOUT28

<a id="oc03"></a>

Виртуальный метод плагина заполняет список дат свободных репетиций за указанный месяц. Хост повторно использует свой буфер, сигнатура задана внешним API.

```cpp
void ListDates(Month month, std::vector<Date>& dates) const override {
    dates.clear();
    for (const auto& day : Calendar(month)) {
        if (day.IsFree()) {
            dates.push_back(day.GetDate());
        }
    }
}
```

**Критерий** Выходной вектор получил имя с `out_vec_` и предметным уточнением. Перед заполнением старые даты удаляются, внешний API сохранён.

## OUSTERHOUT29

<a id="oc04"></a>

`Seal` записывает каталог архива и возвращает `Status`. После попытки записи повтор запрещён. Поток закрывает поле с RAII. Публиковать можно только завершённый архив.

```cpp
~Bundle() noexcept {
    stream_.Seal();
}

// producer
{
    Bundle bundle(path);
    bundle.AddTracks(vec_tracks);
}
Publish(path);
```

**Критерий** Вызывающий явно получает результат завершения и передаёт отказ без публикации. `Seal` вызывается ровно один раз на успешном пути и не повторяется после отказа в деструкторе.
