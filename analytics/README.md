# Analytics MCP: Linux и WSL

На отдельной Linux-машине начни с [установки без sudo](#отдельная-машина-linux-с-opencode). Для учебных запросов сначала подготовь [DuckDB](../bench/README.md). Ветка SSAS на схеме ниже относится к WSL и локальному клиенту Windows.

## Как агент выполняет расчёт

`SKILL.md` — методика, а не исполняемый Python. Менеджер передаёт кейс аналитику, аналитик выбирает инструмент, критик сверяет цифры, менеджер готовит письмо. Сервер `analytics` предоставляет два инструмента. Профилям Manager, Analyst и Critic не нужен доступ к shell или произвольному SQL.

```text
OpenCode в WSL → analytics_demo → DuckDB стенда (только синтетика)
               → analytics_investigate → DAX по шаблону → stdio Windows Python
                     ↑                                      ↓ dbdave/mssas_mcp_server
                  Python ← JSON с агрегатами по дням ← ADOMD.NET → SSAS
```

Формат [`execute_query`](https://github.com/dbdave/mssas_mcp_server/blob/07e69b595cdd94550609b17d784d2b53c8258f83/src/ssas_mcp/server.py) — JSON-текст, а не CSV и не файл. Пример одной строки:

```json
{"columns":["Календарь[Дата]","[rev]","[cost]","[gp]","[qty]"],"rows":[["2026-06-08T00:00:00",1000,700,300,5]],"row_count":1,"truncated":false}
```

Python проверяет заголовки, усечение, BLANK, полноту календаря, дубли, числовые типы и невязку ВП по дням. Отсутствие дня, даже без продаж, останавливает расчёт до уточнения. Источник преобразует Decimal в float: для контрольных сверок в пилоте допуск 0,01 ₽ в день. Входные таблицы SSAS существуют в памяти процесса, не записываются в DuckDB, CSV или отчёты. В истории OpenCode могут сохраняться параметры запросов и **итоговые** числа, которые видит модель. Используй корпоративную модель для реальных запросов.

| Инструмент | Вход | Результат |
|---|---|---|
| `analytics_demo` | `group`: 1–30, `stats`: true/false | Учебные недельные суммы и изменение. При `stats=true` — анализ 84 дней |
| `analytics_demo` | `group`: 1–30, `view="catalog"` или `view="bim"` | Список имён или срез по `dimensions` и `measures` внутри указанной группы. [Пример запроса](../bench/README.md#запрос-по-именам-из-modelbim) |
| `analytics_demo` | `group`: 31–40, `view="summary"` или `"daily"` | [Десять сложных ситуаций](../bench/README.md), две недели по двум предложениям |
| `analytics_demo` с `view` | `sku` для поиска лидеров, `inventory` и `funnel` для отдельного товара, `finance`, `traffic`, `ads`, `balance` для мер BIM | [Срезы и единицы](../bench/README.md). Например, `{"group":24,"view":"funnel","sku":301}` для seed 42. |
| `analytics_investigate` | `market`, `end_date` (закрытая дата YYYY-MM-DD), `mode=weekly` | Две недели, дельты. Дополнительные строковые фильтры: `category` (ПЛАН код), `brand`, `item` (Товар_Но), `cabinet` |
| тот же, `mode=trend` | как weekly | 84 календарных дня, недельные итоги, наклон, кандидаты сдвигов и необычных дат |
| тот же, `mode=mtd` | площадка, дата и при необходимости ПЛАН код | Выполнение накопленного плана оборота и ВП. Бренд, кабинет и товар запрещены |

Для одного товара в одном кабинете при подтверждённых возвратах (`returns_validated=true`) weekly/trend дополнительно дают влияние объёма, цены, удельной себестоимости и остаток округления. Прямой фильтр справочника МП SKU не используется. Для A05 нужны дополнительные снимки, которых в текущем инструменте нет. Не подменять отсутствие товара падением продаж.

## Быстрый запуск из корня проекта

```bash
opencode mcp list
.venv-analytics/bin/python analytics/test_pipeline.py
opencode run --agent manager "Учебный DuckDB группа 4, сценарий A02. Используй Analytics Superpowers, вызови analyst и critic. Подготовь черновик."
```

Для `seed=42` в группе 4 ожидается снижение ВП на 162 260 ₽ при стабильных обороте и количестве. Подсказку с ответом не передавать агентам. Для анализа модели используй `opencode run --agent cube-expert "Проверь, как работает DATESBETWEEN в DAX через Microsoft Learn"`. Для документов в интерактивном профиле `cube-expert` укажи локальный путь `file:///mnt/c/...`, подтверди вызов. MarkItDown установлен отдельно через `uv tool` (ему требуется MCP SDK 2.x).

## Отдельная машина Linux с OpenCode

Из-под пользователя OpenCode в доступном для записи домашнем каталоге:

```bash
git clone https://github.com/Nikc-mk/AI_analist.git
cd AI_analist
bash install/linux.sh
opencode mcp list
```

Для имеющейся копии запусти последние две команды из корня проекта. Нужны Bash, доступ к интернету, `curl` при отсутствии `uv` и возможность запускать программы из домашнего каталога. Установщик использует `uv` из PATH или ставит его в `~/.local/bin`, загружает Python 3.12 при необходимости, проверяет зависимости, импорт и контрольную декомпозицию ВП. В локальном `opencode.json` обновляет `analytics`, `markitdown` и `learn`. Аналитика и конвертер используют разные окружения из-за разных версий SDK MCP. Повторный запуск не удаляет уже настроенный Power BI.

Учебная база готовится отдельно по [инструкции стенда](../bench/README.md). Для реального SSAS текущий адаптер использует запуск Windows Python через WSL. На отдельной Linux-машине регистрация `analytics` сама по себе не даёт соединения с SSAS. Для такой топологии нужен отдельный транспорт до Windows-клиента.

## Установка в WSL на компьютере Windows

1. В WSL из корня проекта: подготовь учебную базу по [инструкции стенда](../bench/README.md), если требуется демо. Установи [uv](https://docs.astral.sh/uv/) либо используй `.venv/bin/uv`. Для библиотек выделено отдельное окружение, не заменяй Python стенда.

```bash
uv venv --python 3.12 .venv-analytics
uv pip install --python .venv-analytics/bin/python -r analytics/requirements.txt
uv tool install --python 3.12 'markitdown-mcp==0.0.1a9'
uv tool update-shell
```

2. Скачай [официальный ZIP Power BI Authoring MCP](https://github.com/microsoft/powerbi-modeling-mcp/releases/tag/v1.0.1) для Windows x64, сравни SHA256 с релизом и распакуй, например, в `C:\AI-Analyst\PowerBI`. В WSL `markitdown-mcp` должен быть в PATH. Конфигуратор обновит четыре записи в локальном `opencode.json` (не коммитится), сохранив другие серверы. Для работы без SSAS опусти `--host`.

```bash
.venv-analytics/bin/python analytics/configure.py \
  --powerbi /mnt/c/AI-Analyst/PowerBI/powerbi-modeling-mcp.exe --host ssas.company.example
opencode mcp list
```

`--host` — разрешённое имя хоста, не строка подключения. Power BI запускается с `--start --readonly --compatibility Full`. Подключённый MCP не означает, что есть доступ к модели. Прочти [EULA](https://github.com/microsoft/powerbi-modeling-mcp/blob/main/EULA.txt); при согласии самостоятельно вызови `powerbi_accept_eula` из интерактивного Build. Автоматического согласия нет. Затем проверь чтение метаданных через `cube-expert`. Microsoft Learn — внешний сервис для вопросов о публичном синтаксисе, не для пересылки корпоративной схемы.

3. Только в корпоративной Windows: [dbdave/mssas_mcp_server](https://github.com/dbdave/mssas_mcp_server), Python 3.12 x64, клиент ADOMD.NET и учётная запись Windows с правом чтения. Power BI MCP не является зависимостью этого подключения. В PowerShell:

```powershell
git clone https://github.com/dbdave/mssas_mcp_server.git C:\AI-Analyst\ssas
cd C:\AI-Analyst\ssas
git checkout 07e69b595cdd94550609b17d784d2b53c8258f83
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe test_connection.py SERVER CATALOG
```

4. В той же Windows-сессии запусти WSL. Проверь `whoami.exe`: Integrated Security использует Windows-пользователя процесса, а не имя пользователя Linux. В WSL скопируй `analytics/ssas.example.json` в `analytics/ssas.local.json`, укажи путь `/mnt/c/.../python.exe`, `server` и `catalog`. Адаптер передаёт их через `WSLENV`. Пароли не нужны. Не регистрируй дочерний MCP как прямой источник таблиц для модели.
5. Проверь [контрольные DAX-запросы](../audit/first_checks.dax) в корпоративном контуре. Сверь недельные суммы, детализацию, закрытие дней, соответствие кодов категории и аддитивность планов за полный месяц. Отметь допуск в [карте](../knowledge/cube_map.md) и установи `validated: true` только после успешных сверок. `returns_validated` независим. Без локальных настроек или подтверждения `investigate` откажется работать.

## Библиотеки

В расчёте используются Polars (таблица, контроль, суммы), Ruptures (PELT со снятием эффекта дня недели), Statsmodels (линейный тренд с днями недели), PyOD (Isolation Forest на недельных разностях). Сигналы не равны доказанной причине. На коротких и неполных рядах тренд не рассчитывается.

Дополнительно проверены на синтетике, но не вызываются автоматически: Great Expectations — проверки наборов данных, Evidently — сравнение распределений, DoWhy — идентификация эффекта по заданным причинным предпосылкам. Для последнего нужен согласованный причинный граф, не только продажи. Evidently 0.7.23 требует здесь pandas 2.3.3, с pandas 3 импорт не прошёл. StatsForecast не используется.

## Скиллы и роли

Профили и скиллы лежат в `.opencode/`. Проектные инструкции — `analytics-superpowers` и 11 специализированных навыков, в том числе `ssas-model-expert`. Факторный и статистический анализ — готовые скиллы Anthropic. См. [версию и лицензию](../third_party/anthropic/README.md). Приоритет у [правил проекта](../knowledge/rules.md). [Парный тест](../bench/README.md) `bench/run.py --compare` проверяет влияние текстов методик на роли `lab-*`, а не качество производственных профилей.
