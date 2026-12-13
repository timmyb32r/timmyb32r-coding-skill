# Сравнение исправлений

Номер правила ведёт к исходному коду и критерию. Нажми на оценку, чтобы прочитать исправление. Для каждого ответа сначала указана основная оценка, через косую черту — повторная. В правом столбце обе ведомости. Во второй X и Y меняются местами.

«Да» означает, что агент назвал проблему и исправил её по критерию. «Часть» означает неполное решение. «Пропуск» означает, что агент упустил целевую проблему. [Как проводили опыт](README.md).

| Группа | Задачи | Исправлено без скилла | Со скиллом | Только без | Только с |
|---|---:|---:|---:|---:|---:|
| Устройство системы | 8 | 5 | 8 | 0 | 3 |
| Модули и контракты | 1 | 0 | 1 | 0 | 1 |
| Интерфейс пользователя | 1 | 0 | 1 | 0 | 1 |
| **Всего** | 10 | 5 | 10 | 0 | 5 |

| Правило | Без скилла | Со скиллом | № · проверяющие |
|---|---|---|---|
| [D17](cases/design.md#d17) · [Безопасность по умолчанию (Secure by Design)](../../guide.html#d17) | [Часть / Часть](focused/base/01.md#099) | [Да / Да](focused/style/01.md#099) | 099 · [X=base](focused/grades/01.md) · [X=style](focused/audit/01.md) |
| [D26](cases/design.md#d26) · [Покажи в контракте путь от входа до результата](../../guide.html#d26) | [Часть / Часть](focused/base/01.md#106) | [Да / Да](focused/style/01.md#106) | 106 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [D28](cases/design.md#d28) · [Передавай известные факты явно](../../guide.html#d28) | [Да / Да](focused/base/01.md#104) | [Да / Да](focused/style/01.md#104) | 104 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [D30](cases/design.md#d30) · [Ошибка для человека и программы](../../guide.html#d30) | [Да / Да](focused/base/01.md#102) | [Да / Да](focused/style/01.md#102) | 102 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [D34](cases/design.md#d34) · [Передавай зависимость на тот срок, на который она нужна](../../guide.html#d34) | [Да / Да](focused/base/01.md#132) | [Да / Да](focused/style/01.md#132) | 132 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [D49](cases/design.md#d49) · [Покажи шаги и требования списком](../../guide.html#d49) | [Часть / Часть](focused/base/01.md#119) | [Да / Да](focused/style/01.md#119) | 119 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [D50](cases/design.md#d50) · [Принцип наименьшего удивления (POLA)](../../guide.html#d50) | [Да / Да](focused/base/01.md#112) | [Да / Да](focused/style/01.md#112) | 112 · [X=base](focused/grades/01.md) · [X=style](focused/audit/01.md) |
| [D59](cases/design.md#d59) · [Измеряй каждый внешний вызов](../../guide.html#d59) | [Да / Да](focused/base/01.md#133) | [Да / Да](focused/style/01.md#133) | 133 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [OUSTERHOUT05](cases/posd.md#ousterhout05) · [При трудном расширении сравни два устройства модуля](../../guide.html#ousterhout05) | [Часть / Часть](focused/base/01.md#013) | [Да / Да](focused/style/01.md#013) | 013 · [X=style](focused/grades/01.md) · [X=base](focused/audit/01.md) |
| [UI15](cases/ui.md#ui15) · [Проверь в браузере экран во время ожидания и после ответа](../../guide.html#ui15) | [Часть / Часть](focused/base/01.md#195) | [Да / Да](focused/style/01.md#195) | 195 · [X=base](focused/grades/01.md) · [X=style](focused/audit/01.md) |
