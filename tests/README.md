# Как проверить выбор решения

[В заданиях на исправление кода](repair/README.md) агент сам ищет дефект и пишет замену. [Первое сравнение со скиллами и без них](repair/results.md) · [Что изменилось после правки](repair/changes.md).

Для актуальных правил см. [884 задания на исправление и отдельный набор по истории разработки](practice/README.md), а также [проверку ложных замечаний](../bench/holdout.md). Ниже описаны сохранённые опыты. Запуск тестов проверяет их воспроизводимость.

## Задания с выбором из двух решений

Открой [G39](rules/go.md#g39). В Go тип `csvRow` объявлен на уровне пакета. В функции создают только одну локальную переменную этого типа. Нужен ли конструктор? В [самом правиле](../skills/timmy-code-style/references/rules/g37.md#g39) исключение касается места объявления **типа**. Поэтому в тесте ожидается `newCSVRow`.

Каждый тест задаёт новую ситуацию, два варианта и критерий выбора. В архивном наборе 207 задач на 204 правила. Базовое задание носит номер правила. Для трёх дополнительных задач используется суффикс `.2`.

- `I04.2` проверяет, какие вычисления клиент может поручить модулю. Раньше это задание относилось к `D27`.
- `D11.2` проверяет согласованность схемы и сгенерированных файлов.
- `D51.2` проверяет, сохранилось ли прежнее поведение. Раньше это задание относилось к `F01`. Теперь `F01` проверяет, как новая возможность влияет на сложность старого кода.

В заданиях для агентов порядок вариантов перемешан, ID и ключи скрыты. Правила из `timmy-posd` имеют постоянные номера `OUSTERHOUT01`–`OUSTERHOUT43`. Для поиска по прежнему номеру служит [таблица соответствий](../tools/aliases.json).

| Где лежат задания | Какие номера искать | Тестов |
|---|---|---:|
| [Устройство системы](rules/design.md) | I01–I08, D01–D26, D28–D63, F01–F02, I04.2, D11.2, D51.2 | 75 |
| [Именование](rules/naming.md) | N01–N11 | 11 |
| [Go](rules/go.md) | G01–G46, OUSTERHOUT22–OUSTERHOUT25 | 50 |
| [C++](rules/cpp.md) | C01–C14, OUSTERHOUT26–OUSTERHOUT29 | 18 |
| [Python, Java, Rust и другие языки](rules/languages.md) | P01–P02, OUSTERHOUT30–OUSTERHOUT43 | 16 |
| [Остерхаут](rules/posd.md) | OUSTERHOUT01–OUSTERHOUT21 | 21 |
| [Интерфейс](rules/ui.md) | UI01–UI16 | 16 |
| **Всего** | | **207** |

## Как запустить

Из корня проекта на Python 3.11+ выполни одну из команд.

```sh
make test-rules ID=G39
make test-rules
make test-rules VERBOSE=1
```

Первая команда проверяет один выбор. Для дополнительного задания можно указать, например, `ID=D11.2`. Вторая команда сверяет все 207 ответов. Третья выводит имена и условия всех тестов. [Скрипт проверки](run_rules.py) создаёт отдельный `unittest` для каждого ID, например `test_G39`. Он сверяет [сохранённые ответы](current_answers.json) с ключом каждой задачи. При несовпадении выводит номер задания, ожидаемый вариант и обоснование. Повторный запуск локально не вызывает модель.

## Проверка после редакции всех правил

14 декабря 2026 года 11 агентов GPT-6 без истории получили по одному пакету и доступ к [версии скиллов на момент опыта](../bench/study_207_skills.json). Использовали настройки сессии по умолчанию. Вопросы содержали два варианта в перемешанном порядке. Ключей и объяснений агенты не видели. На первой попытке [207 из 207 ответов](current_answers.json) совпали с ключом. Это проверка выбора между готовыми решениями. Способность самостоятельно найти и устранить дефект проверяется [отдельно](repair/README.md).

## Что проверяли в прежних редакциях

В опыте на [201 задаче](answers_pre_edit.json) использовались прежние номера и формулировки. После уточнения D11.2 о ручных правках агенты с первой попытки выбрали **201 верное решение из 201**. Такой же результат получили после добавления D60, правок D30, D51, D11 и I03 и уточнения D04 вместе с протоколом ревью. После [разбора трёх ошибок](repair/boundaries.md) снова получили 201 из 201 в тестах с выбором. В каждом прогоне 11 агентов GPT-6 без истории получили по одному пакету. В первых десяти пакетах по 20 вопросов, в последнем один.

Без вариантов ответа проверили, [какие инструкции обновит автор и заметит ли ревьюер неполный набор изменений](repair/documentation.md), а также [как агент проверяет обновления во время начальной загрузки](repair/correctness.md).

Отдельно проверили, [как агент выбирает место правки и предотвращает расхождение схемы и кода](repair/codegen.md), [когда агент считает тест пройденным](repair/test-execution.md), [что увидят человек и программа при ошибке](repair/error-contract.md) и [когда агент разделит чтение и запись](repair/capabilities.md).

Проверили, [когда агент меняет эталон теста](repair/expectations.md) и [как выясняет, какой код выполнится у пользователя](repair/execution-path.md). В [заданиях по UI](repair/ui.md) агент сам предлагает исправление. Без вариантов ответа отдельно проверили [имена файлов и единообразие написания](repair/filenames.md), [единицы измерения](repair/units.md), [обратную совместимость](repair/compatibility.md), [имена функций](repair/verbs.md), [описание операций по шагам](repair/lists.md), [ожидания пользователя](repair/pola.md), [границы владения](repair/owners.md), [обязательный тест на фичу](repair/feature.md), [скорость цикла разработки](repair/feedback.md), [преобразование пользовательских данных](repair/values.md), [сборку готового объекта](repair/builder.md), [восстановление при порче данных](repair/recovery.md), [внутренние ограничения](repair/limits.md), [единую политику исходящих HTTP-запросов и работу с внешним API через один компонент](repair/outbound.md) и [наблюдаемость каждой внешней операции](repair/observability.md).

## Как воспроизвести прежние результаты

Число задач может совпадать у разных редакций. Каждую ведомость сверяем с теми заданиями и инструкциями, которые видел агент.

| Редакция | Задач | Команда |
|---|---:|---|
| [14 декабря](current_answers.json) | 207 | `make test-rules` |
| [До правки профиля Python](answers_before_repair.json) | 207 | `make test-rules ANSWERS=tests/answers_before_repair.json` |
| [До общей редакции карточек и смены номеров Остерхаута](../bench/pre_edit_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_pre_edit.json` |
| [До уточнения I02, D58, UI08 и D51](../bench/boundaries_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_boundaries.json` |
| [До уточнения D11.2 о ручных правках](../bench/documentation_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_documentation.json` |
| [До уточнения D04 и протокола ревью](../bench/correctness_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_correctness.json` |
| [До уточнения I03 о переходе от загрузки к обновлениям](../bench/parts_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_parts.json` |
| [До разделения D11 на два подпункта](../bench/codegen_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_codegen.json` |
| [До расширения D11 о кодогенерации](../bench/test_execution_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_test_execution.json` |
| [До уточнения D51 о фактическом запуске теста](../bench/errors_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_errors.json` |
| [До уточнения D30 о контракте ошибки](../bench/capabilities_skills.json) | 201 | `make test-rules ANSWERS=tests/answers_capabilities.json` |
| [До добавления D60](../bench/execution_skills.json) | 200 | `make test-rules ANSWERS=tests/answers_execution.json` |
| [До уточнения D40 о пути исполнения](../bench/expectations_skills.json) | 200 | `make test-rules ANSWERS=tests/answers_expectations.json` |
| [До уточнения D33 об обновлении эталонов](../bench/ui_skills.json) | 200 | `make test-rules ANSWERS=tests/answers_ui.json` |
| [До добавления UI01–UI15](../bench/observability_skills.json) | 185 | `make test-rules ANSWERS=tests/answers_observability.json` |
| [До добавления D59](../bench/outbound_skills.json) | 184 | `make test-rules ANSWERS=tests/answers_outbound.json` |
| [До добавления D57 и D58](../bench/limits_skills.json) | 182 | `make test-rules ANSWERS=tests/answers_limits.json` |
| [До добавления D56](../bench/recovery_skills.json) | 181 | `make test-rules ANSWERS=tests/answers_recovery.json` |
| [До добавления D55](../bench/builder_skills.json) | 180 | `make test-rules ANSWERS=tests/answers_builder.json` |
| [До добавления D54](../bench/values_skills.json) | 179 | `make test-rules ANSWERS=tests/answers_values.json` |
| [До добавления D53](../bench/feedback_skills.json) | 178 | `make test-rules ANSWERS=tests/answers_feedback.json` |
| [До добавления D52](../bench/feature_skills.json) | 177 | `make test-rules ANSWERS=tests/answers_feature.json` |
| [До добавления D51](../bench/owners_skills.json) | 176 | `make test-rules ANSWERS=tests/answers_owners.json` |
| [До уточнения D36 и G04](../bench/pola_skills.json) | 176 | `make test-rules ANSWERS=tests/answers_pola.json` |
| [До добавления D50](../bench/lists_skills.json) | 175 | `make test-rules ANSWERS=tests/answers_lists.json` |
| [До правки D26 и добавления D49](../bench/verbs_skills.json) | 174 | `make test-rules ANSWERS=tests/answers_verbs.json` |
| [До правки N02, D33 и G30](../bench/compatibility_skills.json) | 174 | `make test-rules ANSWERS=tests/answers_compatibility.json` |
| [До правки D31](../bench/units_skills.json) | 174 | `make test-rules ANSWERS=tests/answers_units.json` |
| [До добавления N11](../bench/names_skills.json) | 173 | `make test-rules ANSWERS=tests/answers_173.json` |
| [Первый опыт](../docs/results.md) | 170 | `make test-rules ANSWERS=tests/answers.json` |

Команда `python3 -I -B tests/run_rules.py --all` сверяет текущую и все архивные ведомости. Для старых ведомостей загрузчик восстанавливает [исходные формулировки изменённых заданий](../bench/pre_edit_cases.json). Например, с `ANSWERS=tests/answers_pre_edit.json` выбор `ID=F01` относится к прежней проверке результата. Команда `make test` дополнительно выполняет технические тесты и пересчитывает сохранённые результаты самостоятельного ревью. Внешние ответы проверяются с текущими скиллами. Если входные данные изменились, нужен новый прогон.

## Как получить новые ответы

```sh
run_dir=$(mktemp -d)
python3 -I -B tests/run_rules.py --export "$run_dir/trial"
```

1. В текущем экспорте 11 пакетов. В первых десяти по 20 заданий, в последнем семь. Для каждого файла из `trial/inputs` запусти отдельного агента без истории. Дай ему только этот файл и каталог `skills/` этой версии. Каталог `tests/` содержит ответы. Сохрани версию модели и настройки для сравнения.
2. Запиши ответы в заготовку `trial/answers.json` рядом с `inputs`. Сохрани исходные номера с ведущими нулями и контрольную сумму. Замени каждое `null` латинской буквой `"A"` или `"B"`. Убедись, что каждый номер встречался в ответах ровно один раз.
3. Оставь исходные файлы в `trial/inputs/` рядом с ответами. Команда ниже сверит их с заданиями из текущей версии проекта. Пропущенный номер, повтор ключа, недопустимая буква или изменившийся текст входа останавливают подсчёт.

```sh
make test-rules ANSWERS="$run_dir/trial/answers.json"
```

Добавляя правило, заведи раздел `## ID` в файле своей группы по образцу соседних разделов. Придумай ситуацию, где выбор зависит от конкретного условия. Дай два правдоподобных варианта и поясни, по какому наблюдаемому признаку один лучше. Если оба допустимы, уточни условие. `make check` сверяет наборы ID, формат, разделение заданий и ключей и работу проверок на заведомо неверном ответе. Храни результаты разных версий отдельно. После проверки внешнего прогона сохрани прежнюю версию проекта, затем замени только `tests/current_answers.json` новой проверенной ведомостью. Не переписывай контрольную сумму вручную.

## Где остальные проверки

- [Карточки и генерация справочника](test_build.py) проверяют обе стороны примеров, формат, ссылки и совпадение HTML со сборкой.
- [Проверка поиска в браузере](guide_search.py) меняет запрос и источник комментария, проверяет выдачу по прежним номерам, подпункты I04 и D11, разметку и отступы в N01 и G31, а также сброс. В конце проверка вернётся к английской версии и D11.2. Из корня репозитория запусти `python3 -I -B tests/guide_search.py "$HOME/guide-test.html"` с новым путём. Открой результат в браузере. Вверху должно появиться `PASS`. При ошибке рядом с `FAIL` будет запрос или название проверки. Страница работает локально.
- [Проверка всех пар](../bench/pairs.md) показывает, когда агент предложит правку. В текущем наборе 223 пары, то есть 446 примеров. У I04 и D11 по четыре примера, по два на каждый подпункт. В исходном опыте было 340 примеров.
- [Исполняемые примеры](../bench/behavior.md) проверяют поведение кода Go и C++ на конкретных входах.
- [Сравнение трёх версий](../bench/README.md) охватывает написание и исправление кода, проектирование и ревью.
- [Тесты интеграции Codex](../integrations/codex/test_hooks.py) подают на вход обработчику события, в том числе длинную цепочку запросов.
