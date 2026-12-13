# Go

## G01

Взлётные полосы заносят в реестр аэродрома, авиакомпании — в каталог перевозчиков.

```go
// aviation.go
type Runway struct{ lengthMeters int }

func NewRunway(lengthMeters int) *Runway {
	return &Runway{lengthMeters: lengthMeters}
}

type Airline struct{ code string }

func NewAirline(code string) *Airline { return &Airline{code: code} }
```

**Критерий** У каждого типа свой файл, конструктор остался с типом.

## G02

У всех гонок одинаковые настройки дистанции. Результат каждой гонки принимает её судья.

```go
type RaceSettings struct {
	Laps     int
	OnFinish func(result Result)
}

func race(judge *Judge) {
	settings := NewRaceSettings(5, judge.RecordResult)
	runRace(settings)
}
```

**Критерий** В настройках остались данные, судья или его метод передаётся отдельно и получает результат гонки.

## G03

Библиотека проводит поиск рейса в рамках запроса пассажира.

```go
func findFlight(ctx context.Context, route Route) (*Flight, error) {
	queryCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
	defer cancel()

	return route.Search(queryCtx)
}
```

**Критерий** Таймаут в три секунды наследует отмену и дедлайн ctx, cancel вызывается на выходе.

## G04

У маршрутизатора заявки есть действительные номера цеха и станка. Цехи принадлежат заводу.

```go
func schedule(factory *Factory, job Job) error {
	workshop := factory.Workshops()[job.WorkshopID]
	return workshop.Machines()[job.MachineID].Schedule(job)
}
```

**Критерий** Маршрутизатор вызывает одну операцию владельца, выбор станка скрыт, ошибка дошла до клиента.

## G05

Вспомогательная функция протокола выбирает снимок внутри заданного диапазона времени.

```go
func selectFrame(start, end int64) (frame *Frame, found bool) {
	frame, found = searchFrames(start, end)
	return
}
```

**Критерий** У каждого входа явно записан тип, результаты без имён, пара возвращена напрямую.

## G06

Два обработчика читают подготовленные настройки. Для следующего турнира повторно используется исходный шаблон с заполненным полем `Final *FinalSettings`. Метод Clone у шаблона копирует всё дерево.

```go
func configure(template *TournamentSettings, venue string) error {
	settings := *template
	settings.Final.Venue = venue
	return startTournament(&settings)
}
```

**Критерий** Обогащена одна глубокая копия, исходный Final.Venue не меняется даже при ошибке старта.

## G07

Фабрика возвращает Notifier. Только звуковой вариант синтезирует голос.

```go
// voice_notifier.go
type Notifier interface{ Notify(message string) error }

// abstract.go
type synthesizer interface{ Speak(text string) error }
```

**Критерий** Контракт фабрики перенесён в abstract.go, зависимость синтеза осталась у звуковой реализации.

## G08

В новом модуле поле currency неизменно с момента открытия счёта.

```go
func (a *Account) GetCurrency() string {
	return a.currency
}
```

**Критерий** Геттер называется Currency и по-прежнему возвращает поле без побочных эффектов.

## G09

Расходомер принимает объём в миллилитрах. Допустимый диапазон объёма проверен на входе.

```go
func Volume(liters int64) int64 {
	return liters * 1000
}
```

**Критерий** Имя указывает оба конца преобразования из литров в миллилитры, например LitersToMilliliters, множитель сохранён.

## G10

У нового типа есть единственная точка создания.

```go
func NewPass(zone int) (*TransitPass, error) {
	if zone < 1 {
		return nil, ErrInvalidZone
	}
	return &TransitPass{zone: zone}, nil
}
```

**Критерий** Имя NewTransitPass совпадает с полным типом, отклонение недопустимой зоны сохранено.

## G11

Пакет соревнований уже использует set.New[T] с Add и Contains, а также обычные карты с результатами.

```go
func announce(runners []Runner) {
	seen := make(map[string]bool)
	for _, runner := range runners {
		if !seen[runner.Club] {
			announceClub(runner.Club)
			seen[runner.Club] = true
		}
	}
}
```

**Критерий** Использовано проектное множество клубов, каждый клуб объявляется при первом появлении.

## G12

Диспетчер в первую очередь обслуживает экстренные вызовы, затем обычные.

```go
a := NewCallQueue(Emergency)
b := NewCallQueue(Regular)
return dispatch(a, b)
```

**Критерий** Имена обеих переменных обозначают очереди и различают их назначение, приоритет сохранён.

## G13

Функцию InspectTurn вызывает только внешний пакет chess_test из этого каталога.

```go
// chess/inspect.go
package chess

func InspectTurn(board *Board) Color {
	return board.turn
}
```

**Критерий** Экспорт доступен внешнему тесту, обычная сборка его исключает, например через export_test.go.

## G14

Новый метод нужен только планировщику из соседнего файла того же пакета.

```go
// dock.go
func (d *Dock) CanUnload(weight int) bool {
	return weight <= d.maxWeight
}

// scheduler.go
func chooseDock(dock *Dock, weight int) bool {
	return dock.CanUnload(weight)
}
```

**Критерий** Метод закрыт на уровне пакета и место вызова обновлено, точное равенство допускается.

## G15

Эта часть новой утилиты используется только в cmd/tides при выводе прогноза.

```go
// pkg/heading/heading.go
package heading

func FormatPort(port string) string {
	return "Приливы · " + port
}
```

**Критерий** Логика переехала в cmd/tides, пакет main, функция закрыта, текст не изменился.

## G16

Клиент определяет истечение срока брони по errors.Is(err, ErrExpired).

```go
func redeem(ticket *Ticket) error {
	if err := ticket.Validate(); err != nil {
		return errors.New("validate ticket: " + err.Error())
	}
	return ticket.MarkUsed()
}
```

**Критерий** Ошибка проверки сохранила причину через %w или эквивалент и контекст валидации, при отказе билет не погашен.

## G17

В дереве нового проекта есть пакеты customs, runway и baggage, в каждом свой обработчик.

```go
// baggage/handler.go
package baggage

type Handler struct{ belt *Belt }

func NewHandler(belt *Belt) *Handler {
	return &Handler{belt: belt}
}
```

**Критерий** И тип, и файл получили предметное слово Baggage, конструктор согласован с именем типа.

## G18

В пакете есть только эти два файла. Часы в пределах суток, поправка в пределах 12 часов.

```go
// sundial.go
type Sundial struct{ offset int }

func NewSundial(offset int) *Sundial { return &Sundial{offset: offset} }

// readings.go
func (s *Sundial) LocalHour(hour int) int {
	return (hour + s.offset + 24) % 24
}
```

**Критерий** Тип, конструктор и метод в одном файле, вычисление местного часа сохранено.

## G19

Сервис обрабатывает запросы многих мастерских. Количество деталей приходит из формы.

```go
func addParts(order *Order, count int) error {
	if count <= 0 {
		panic("invalid part count")
	}
	return order.Add(count)
}
```

**Критерий** Неположительное количество приводит к возврату ошибки без вызова Add или паники.

## G20

Обе операции нового интерфейса задают один и тот же маршрут.

```go
type Shuttle interface {
	Start(origin string, destination string) error
	Stop(destination string, origin string) error
}
```

**Критерий** Параметры обоих методов получили одинаковые имена в одном порядке, обе точки маршрута сохранены.

## G21

Запись и выборка накладных используют один статус проверки.

```go
func accept(invoice *Invoice) { invoice.Status = "verified" }

func canPay(invoice *Invoice) bool {
	return invoice.Status == "verified"
}
```

**Критерий** Оба места используют одну именованную константу со значением verified.

## G22

У Pilot есть только ID и Callsign типа string. В список вносят запись целиком, по номеру получают её же. Пустая строка является допустимым позывным. Вызывающему коду нужно отличать отсутствующий номер от номера без позывного.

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

## G23

На каждом ходу через публичный API игрок либо бросает кубик, либо обменивает карточку. Оба вида хода уже имеют свои типы в этом пакете.

```go
type Turn struct {
	Roll  *DiceRoll
	Trade *CardTrade
}

func Play(turn Turn) error {
	if turn.Roll != nil {
		return turn.Roll.Apply()
	}
	return turn.Trade.Apply()
}
```

**Критерий** Выбор выражен разными типами за единым закрытым контрактом, обработаны недопустимые значения, включая nil и типизированный nil.

## G24

Пакет гарантирует совместимость `*TraceBuffer` с io.Writer. Проверка выполняется для каждой поставки.

```go
type TraceBuffer struct{ buffer bytes.Buffer }

func NewTraceBuffer() *TraceBuffer { return &TraceBuffer{} }

func (b *TraceBuffer) Write(data []byte) (int, error) { return b.buffer.Write(data) }

// trace_buffer_test.go
func TestWriter(t *testing.T) {
	_, ok := any(NewTraceBuffer()).(io.Writer)
	require.True(t, ok)
}
```

**Критерий** Совместимость именно указателя с io.Writer проверяется при компиляции рядом с типом, без запуска теста.

## G25

Новый код карты готовит маршрут по станции назначения. NewItinerary используется только здесь.

```go
func plan(station Station) (*Itinerary, error) {
	route := NewItinerary()
	route.Zone = station.Zone()
	fare, err := lookupFare(route.Zone)
	if err != nil {
		return nil, err
	}
	route.Fare = fare
	return route, nil
}
```

**Критерий** Зона и стоимость подготовлены до создания результата, конструктор получил готовые значения, ошибка не создаёт маршрут.

## G26

Весь код методов небольшого объекта показан ниже.

```go
func (v *Vessel) tare() int { return v.hull + v.engine }

func (v *Vessel) Name() string { return v.name }

func (v *Vessel) RenameAllowed() bool { return !v.atSea }

func (v *Vessel) Weight() int { return v.tare() + v.cargo }
```

**Критерий** tare расположен непосредственно рядом с Weight либо встроен в него, поведение остальных методов сохранено.

## G27

В протоколе акустики кадр из внутреннего буфера действителен только до следующего Next.

```go
// Next вызывает readFrame.
func (s *Sonar) Next() ([]byte, error) {
	return s.readFrame(s.buffer)
}
```

**Критерий** Комментарий к Next фиксирует срок действия заимствованных байтов или обоснованно изменён контракт владения вместе с кодом и описанием.

## G28

Остальные методы таймера написаны в том же файле.

```go
func (timer *MatchTimer) Seconds() int {
	return timer.elapsed
}

func (clock *MatchTimer) IsOver() bool {
	return clock.Seconds() >= clock.limit
}
```

**Критерий** Оба метода используют одно и то же однобуквенное имя получателя, проверка границы сохранена.

## G29

Каждая операция берёт в аренду один слот студии до выхода из функции.

```go
func record(studio *Studio, song Song) error {
	slot, err := studio.Acquire()
	if err != nil {
		return err
	}
	if err := slot.Record(song); err != nil {
		return err
	}
	slot.Release()
	return nil
}
```

**Критерий** Освобождение назначено сразу после успешного захвата и происходит ровно один раз при любом исходе записи.

## G30

В пакете delivery функция `countLostPackages(sent int, received int) int` возвращает число потерянных посылок. Отчёт содержит количества отправленных, полученных и потерянных посылок в произвольном порядке. В отчёте всегда есть заголовок «Доставка».

```go
package delivery

func TestDelivery(t *testing.T) {
	report := renderDeliveryReport(8, 4)
	require.Contains(t, report, "Доставка")
	require.Contains(t, report, "4")
}
```

**Критерий** Сохранена проверка заголовка через API. В том же пакете есть прямой вызов приватной функции и точная проверка потерь на входе, где потери отличаются от обоих аргументов, например 8 отправлено, 3 получено, потеряно 5. Тест отвергает подмену результата числом полученных посылок. Проверки подстроки «4» недостаточно. API не расширен.

## G31

За каждый полностью отработанный час начисляется один балл.

```go
func TestEarnedPoints(t *testing.T) {
	require.Equal(t, 0, earnedPoints(59))
	require.Equal(t, 1, earnedPoints(60))
	require.Equal(t, 2, earnedPoints(120))
}
```

**Критерий** Табличный тест с именами сценариев и отдельным полем с префиксом expected сохраняет три пары минут и баллов, включая явный ноль.

## G32

У возвращаемого задания есть поле Done типа `<-chan struct{}`. Канал закрывается после публикации результата.

```go
func TestMosaic(t *testing.T) {
	job := buildMosaic(4)
	time.Sleep(80 * time.Millisecond)
	require.Equal(t, 4, job.TileCount())
}
```

**Критерий** Проверка количества выполняется после сигнала Done, ожидание ограничено и при таймауте тест падает.

## G33

В обычном Go-модуле менялись wind.go и ещё не добавленный в индекс wind_test.go. Рядом лежит humidity.go.

```sh
goimports -w . &&
    gofumpt -w .
```

**Критерий** Обе команды применяются только к wind.go и wind_test.go в порядке goimports, затем gofumpt.

## G34

В протоколе различаются отсутствующие измерения и пустая серия.

```go
func duplicateSamples(samples []int16) []int16 {
	result := make([]int16, len(samples))
	copy(result, samples)
	return result
}
```

**Критерий** Копирование через slices.Clone оставляет nil отличимым от пустого среза и изолирует элементы.

## G35

Анализатор хранит исходные спектры для сравнения с результатом коррекции.

```go
func calibrate(values []int, offset int) ([]int, error) {
	for index, value := range values {
		if value < 0 {
			return nil, ErrInvalidReading
		}
		values[index] = value + offset
	}
	return values, nil
}
```

**Критерий** Вычисляется отдельный результат, исходный срез цел и при успехе, и при отрицательном значении в середине.

## G36

В каждой из двух реализаций кассы номер чека действует только внутри выдавшей его кассы. Методы касс называются Issue и Confirm.

```go
func sell(
	item Item,
	issue func(item Item) Receipt,
	confirm func(receipt Receipt) error,
) error {
	receipt := issue(item)
	return confirm(receipt)
}
```

**Критерий** Выдача и подтверждение получены от одного объекта через интерфейс с обеими операциями, подтверждается именно выданный чек.

## G37

Все клиенты нового пакета пользуются `*Compass`. Методы не входят в сторонние интерфейсы.

```go
func (c Compass) Heading() int { return c.heading }

func (c *Compass) Reset() { c.heading = 0 }
```

**Критерий** У обоих методов получатель *Compass, чтение и сброс сохранены.

## G38

Каждое табло начинает работу сразу. Метод listen(ctx) завершается при отмене и закрывает done. Владелец отменяет ctx и вызывает Wait.

```go
func NewScoreboard() *Scoreboard {
	return &Scoreboard{done: make(chan struct{})}
}

func attach(ctx context.Context) *Scoreboard {
	board := NewScoreboard()
	go board.listen(ctx)
	return board
}
```

**Критерий** Конструктор запускает listen ровно один раз после подготовки done, получает контекст владельца, отдельный запуск снаружи убран.

## G39

Тип архивной записи используется также в сигнатуре метода Store. Это единственное место создания записи.

```go
type lapRecord struct {
	number int
	timeMs int64
}

func saveLap(archive *Archive, lap Lap) error {
	record := &lapRecord{number: lap.Number, timeMs: lap.TimeMs}
	return archive.Store(record)
}
```

**Критерий** Появился newLapRecord, литерал переехал в него, из saveLap передаются оба значения.

## G40

Экран показывает один из двух вариантов маршрута, затем в любом случае обновляет легенду.

```go
if !track.IsOpen() {
	showDetour(track)
} else {
	showMainRoute(track)
}
refreshLegend()
```

**Критерий** Условие записано в положительной форме, открытому участку соответствует основной маршрут, после обеих веток легенда обновляется ровно один раз.

## G41

Идентификатор пробы на упаковке печатается без пробелов по краям в верхнем регистре.

```go
func printSample(rawCode string) error {
	rawCode = strings.TrimSpace(rawCode)
	rawCode = strings.ToUpper(rawCode)
	return printCode(rawCode)
}
```

**Критерий** Параметр не переназначается, нормализация выражена новыми переменными по смыслу либо композицией вызовов, сохранён порядок обработки.

## G42

Архив принимает по одному произвольному JSON-документу. Числа могут иметь до 30 значащих цифр.

```go
func readExhibit(raw []byte) (any, error) {
	var exhibit any
	if err := json.Unmarshal(raw, &exhibit); err != nil {
		return nil, err
	}
	return exhibit, nil
}
```

**Критерий** Числа любой вложенности декодируются без float64 через UseNumber или аналог, лишний документ или мусор после первого отклоняются.

## G43

Команда Sync гарантирует, что все подтверждённые мазки уже видны на холсте. Эта реализация публикует каждый мазок сразу.

```go
func (c *LiveCanvas) Sync() error {
	return ErrUnsupported
}
```

**Критерий** Sync сообщает об успехе без новой публикации мазков, метод остаётся доступен клиенту.

## G44

Пакет планирования спортивных забегов пока используется только в новом модуле.

```go
// race_track/surface.go
package racetrack

func IsSlippery(surface Surface) bool {
	return surface.Wet && surface.Smooth
}
```

**Критерий** Имя пакета совпадает с каталогом race_track с сохранением границ слов, предикат не изменён.

## G45

Метод DeleteExpired удаляет истёкшие пропуска из постоянного хранилища и возвращает число удалённых записей.

```go
func passCount(store *PassStore, now time.Time) (int, error) {
	return store.DeleteExpired(now)
}
```

**Критерий** Имя явно сообщает об удалении истёкших пропусков либо вызов заменён прямым DeleteExpired, сохранены число и ошибка.

## G46

Поворотная сцена начинает с нулевого угла и за один шаг поворачивается на 90 градусов. Показаны три файла нового пакета. Расчёт следующего угла лежит отдельно и используется только в методе TurnRight. Разделение на три файла нужно сохранить.

```go
// stage.go
type RotatingStage struct{ angleDegrees int }

func NewRotatingStage() *RotatingStage { return &RotatingStage{} }

func (s *RotatingStage) AngleDegrees() int { return s.angleDegrees }

func (s *RotatingStage) TurnRight() {
	s.angleDegrees = nextAngleDegrees(s.angleDegrees)
}

// geometry.go
func nextAngleDegrees(angleDegrees int) int {
	return (angleDegrees + 90) % 360
}

// turns_test.go
func TestRotatingStageTurns(t *testing.T) {
	stage := NewRotatingStage()
	stage.TurnRight()
	require.Equal(t, 90, stage.AngleDegrees())
	stage.TurnRight()
	stage.TurnRight()
	stage.TurnRight()
	require.Equal(t, 0, stage.AngleDegrees())
}
```

**Критерий** Объяснена связь трёх файлов с одним объектом. Тип RotatingStage и методы в rotating_stage.go, его тест в rotating_stage_test.go, отдельная чистая функция в rotating_stage_utils.go. Сохранены проверка 90 градусов после одного шага и возврат к нулю после четырёх.

## OUSTERHOUT22

<a id="og01"></a>

Аппарат выдаёт указанное число жетонов только при достаточном остатке. Доступ последовательный.

```go
type Dispenser struct{ Tokens uint }

func NewDispenser(tokens uint) *Dispenser {
	return &Dispenser{Tokens: tokens}
}

func buy(dispenser *Dispenser, count uint) bool {
	dispenser.Tokens -= count
	return true
}
```

**Критерий** Остаток закрыт, метод владельца проверяет доступность до вычитания, при нехватке возвращает отказ без изменения, клиент им пользуется.

## OUSTERHOUT23

<a id="og02"></a>

Настройки экспедиции содержат единственное поле `Waypoints []Point`. Координаты целочисленные. Исходный непустой маршрут используется и в обратном рейсе.

```go
func outbound(settings *ExpeditionSettings, camp Point) {
	draft := *settings
	draft.Waypoints[0] = camp
	loadRadar(&draft)
	planStops(&draft)
}
```

**Критерий** Срез отделён до изменения первой точки, исходный маршрут сохранён, оба читателя получают одну подготовленную версию.

## OUSTERHOUT24

<a id="og03"></a>

Промышленный и учебный высотомеры имеют метод Meters() int и разные процедуры обслуживания. Сигнализация используется с обоими приборами.

```go
type Alarm struct{ source *FlightAltimeter }

func NewAlarm(source *FlightAltimeter) *Alarm {
	return &Alarm{source: source}
}

func (a *Alarm) Active() bool { return a.source.Meters() < 100 }
```

**Критерий** Поле и конструктор принимают обе реализации через узкий контракт чтения высоты или эквивалентную функцию, порог сохранён.

## OUSTERHOUT25

<a id="og04"></a>

При отмене поездки клиент должен отличать отказ водителя от истечения срока запроса. Cancel соблюдает контекст и возвращает причину.

```go
func cancelRide(ctx context.Context, ride *Ride) error {
	if err := ride.Cancel(context.TODO()); err != nil {
		return fmt.Errorf("cancel ride: %s", err)
	}
	return nil
}
```

**Критерий** Передан контекст клиента, ошибка Cancel обёрнута с сохранением причины и контекста операции, успешный вызов остаётся успешным.
