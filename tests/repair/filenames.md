# Как агенты выбрали имена файлов

После уточнения N07 два новых агента GPT-6 получили по одному пакету. Первый решал три задачи на Python, второй — одну на Go. Использовали обычное [задание на ревью](experiment.py), оба скилла и их справочники. В задании не было ни названий правил, ни критериев, ни вариантов ответа. Сохранили первые ответы. Внутри пакетов порядок такой же, как при экспорте только этих четырёх задач.

Все четыре правки соответствуют ожидаемым именам. В N07 раньше появлялся файл `poster_sorting.py`. Теперь имя файла совпало с именем функции. Этот пример есть в самой карточке N09, поэтому особенно показателен перенос на новый класс в задании N09. В G46 агент вывел три файла в одном блоке. Разделителями служат комментарии с именами файлов.

Код сверили с критериями по тексту, без запуска. Это отдельная проверка четырёх случаев. Результаты [прошлого сравнения](changes.md) остались прежними. В этом опыте нет контрольной группы или слепых оценок.

## N10

[Задача и критерий](cases/naming.md#n10) · Пакет 04, ответ 001

В названии переменной `band_color` цвет пишется иначе, чем в полях темы, поэтому поиск по `colour` пропустит вызов `paint_band`.

```python
def paint_bands(canvas, theme):
    for band_colour in theme.band_colours:
        canvas.paint_band(band_colour)
```

## N07

[Задача и критерий](cases/naming.md#n07) · Пакет 04, ответ 002

Класс без состояния вынуждает создавать объект для одной операции, а по вызову `WorkerNext().run(posters)` нельзя понять, что афиши сортируют по дате премьеры.

```python
# sort_posters_by_premiere_date.py
def sort_posters_by_premiere_date(posters):
    return sorted(posters, key=lambda poster: poster.premiere_date)
```

## N09

[Задача и критерий](archive/pre_edit/naming.md#n09) · Пакет 04, ответ 003

В `seating.py` объявлен только `SeatReservationBook`, но по имени файла трудно найти класс, который отвечает за бронирование мест.

```python
# seat_reservation_book.py
class SeatReservationBook:
    def __init__(self):
        self._reserved_seats = set()

    def reserve(self, seat):
        if seat in self._reserved_seats:
            return False
        self._reserved_seats.add(seat)
        return True
```

## G46

[Задача и критерий](cases/go.md#g46) · Пакет 10, ответ 004

По именам `stage.go`, `geometry.go` и `turns_test.go` трудно найти все файлы `RotatingStage` вместе, поэтому при изменении шага поворота легко упустить расчёт угла или его тест.

```go
// rotating_stage.go
package stage

type RotatingStage struct {
	angleDegrees int
}

func NewRotatingStage() *RotatingStage {
	return &RotatingStage{}
}

func (s *RotatingStage) AngleDegrees() int {
	return s.angleDegrees
}

func (s *RotatingStage) TurnRight() {
	s.angleDegrees = nextAngleDegrees(s.angleDegrees)
}

// rotating_stage_utils.go
package stage

func nextAngleDegrees(angleDegrees int) int {
	return (angleDegrees + 90) % 360
}

// rotating_stage_test.go
package stage

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestRotatingStageTurns(t *testing.T) {
	rotatingStage := NewRotatingStage()
	require.Equal(t, 0, rotatingStage.AngleDegrees())

	for _, expectedAngleDegrees := range []int{90, 180, 270, 0} {
		rotatingStage.TurnRight()
		require.Equal(t, expectedAngleDegrees, rotatingStage.AngleDegrees())
	}
}
```
