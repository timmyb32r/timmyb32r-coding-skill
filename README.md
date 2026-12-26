# Timmy Code Style

По умолчанию работает Index. Агент видит 16 ценностей и заголовки всех 233 правил, а подробности открывает по задаче. Установить в Codex для всех проектов можно одной командой (Git и sh).

```sh
git clone https://github.com/timmyb32r/timmyb32r-coding-skill.git && sh timmyb32r-coding-skill/install.sh
```

Уже скачал репозиторий? Выполни `make install`. В Codex напиши `$timmy-code-style Проверь мои изменения`. Для DeepSeek через Claude Code: `SKILL_MODEL=deepseek sh install.sh`. [Как устроены варианты для моделей](docs/authoring.md#варианты-для-моделей).

До первой правки агент начинает [Quality Gate](skills/timmy-code-style/references/gate.md). Он фиксирует требования, проверяет их тестами и передаёт результаты обеим парам ревьюеров. Для проектов со строгой проверкой есть [отдельная установка Codex](integrations/codex/README.md#пилот-quality-gate) с изолированным тестировщиком и проверкой событий клиента.

[Открыть справочник](https://timmyb32r.github.io/timmyb32r-coding-skill/) · [Рейтинг скиллов](https://timmyb32r.github.io/timmyb32r-coding-skill/#leaderboard) · [Установка и обновление](docs/usage.md) · [Как работает скилл](METHODOLOGY_CURRENT.md) · [История](METHODOLOGY_HISTORY.md) · [Тесты](TESTS.md) · [Как добавить правило](docs/authoring.md)
