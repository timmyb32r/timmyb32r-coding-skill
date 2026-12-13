# Задания до общей редакции правил

## G30

В пакете delivery функция lostCount(sent int, received int) int вычисляет потери. Строка отчёта содержит три числа в произвольном порядке.

```go
func TestLostCount(t *testing.T) {
	report := renderDeliveryReport(8, 4)
	require.Contains(t, report, "4")
}
```

**Критерий** Проверка подстроки заменена прямым вызовом приватной функции из того же пакета и точным сравнением с 4, без расширения API.

## G22

У Pilot есть только ID и Callsign типа string. В список вносят запись целиком, по номеру получают её же.

```go
type Roster struct{ Pilots map[string]Pilot }

func NewRoster() *Roster {
	return &Roster{Pilots: make(map[string]Pilot)}
}

func (r *Roster) Add(id string, pilot Pilot) {
	r.Pilots[id] = pilot
}
```

**Критерий** Карта закрыта, номер берётся из пилота и хранится только в ключе, метод чтения собирает запись и различает отсутствие.
