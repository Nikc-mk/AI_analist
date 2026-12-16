# Проверка корпоративной Qwen на стенде AI Analyst

Понадобятся Linux или WSL, Bash, Python 3.11+ с `venv`, OpenCode V2 в `PATH` и доступ к корпоративной Qwen. [Новый экзамен](bench/COMPARE.md) использует только синтетику. `dev` получает данные через временную DuckDB и MCP, `closed` — через отдельный генератор. Срезы модели выдаёт Python. Подключать SSAS, переносить `model.bim` или запускать `install/linux.sh` для этого теста не требуется.

## 1. Получи проект и проверь расчёты

```bash
git clone https://github.com/Nikc-mk/AI_analist.git
cd AI_analist
```

Для существующей копии выполни `git pull --ff-only` из корня проекта. Дальше все команды запускай из этого же каталога.

```bash
git rev-parse --short HEAD
python3 --version
opencode --version
python3 -m venv .venv
.venv/bin/python -m pip install -r bench/requirements.txt
.venv/bin/python bench/compare.py --suite closed --seed 7319
```

Ожидается 105 сверок; P0 — 88 совпадений, P1 — 103 по признаку проблемы и 93 по механизму. Это проверка Python. Сверь [SHA-256 набора](bench/COMPARE.md) перед вызовом модели: с отдельными планами по схемам он начинается с `343e775f`. Для обновлённого набора начни новый прогон.

Если PyPI недоступен, используй внутренний репозиторий пакетов. Ещё один вариант — на машине с той же ОС, архитектурой и версией Python выполнить `python3 -m pip download --only-binary=:all: -r bench/requirements.txt -d wheels`. Перенеси `wheels/` и замени команду установки на `.venv/bin/python -m pip install --no-index --find-links wheels -r bench/requirements.txt`.

## 2. Выбери модель

**Если корпоративная Qwen уже настроена**, посмотри доступные модели из каталога, в котором стенд вызывает OpenCode:

```bash
(cd bench && opencode models)
```

Если в списке уже есть нужный корпоративный маршрут, выполни `MODEL='litellm/quality-model'` и переходи к шагу 3.

**Если модели нет**, запроси у администратора базовый адрес OpenAI-совместимого API (Chat Completions с потоковыми ответами), точное имя модели, лимиты контекста и ответа, способ авторизации. Адрес веб-чата для этого не подходит.

Скопируй [шаблон](opencode.qwen.example.json) в локальный файл, который исключён из Git:

```bash
cp -n opencode.qwen.example.json opencode.json
```

Если `opencode.json` уже есть, команда сохранит его. Тогда перенеси настройки `providers.litellm` из шаблона вручную. Правила `policies` в примере разрешают в проекте только провайдер `litellm`.

Отредактируй **локальный `opencode.json`**:

| Поле | Что указать |
|---|---|
| `settings.baseURL` | Например, `https://llm.company.example/v1`. Убери завершающее `/chat/completions`, если оно есть |
| `modelID` | Имя маршрута корпоративной Qwen на сервере. Для этого экзамена в OpenCode используется `litellm/quality-model` |
| `limit.context`, `limit.output` | Фактические лимиты сервера в токенах. В шаблоне указаны примеры |
| `settings.apiKey` | Ссылка на переменную окружения сервера OpenCode. Если ключ не нужен, удали строку `apiKey` и запятую после `baseURL` |

Если требуется ключ, до первого запуска сервера OpenCode введи его в Bash без записи в историю:

```bash
read -rs -p "Ключ Qwen: " CORP_QWEN_API_KEY
export CORP_QWEN_API_KEY
```

Если фоновый сервер уже запущен и не видит переменную, используй корпоративный способ передачи секрета сервису или замени значение `apiKey` на `"{file:~/.secrets/corp-qwen-key}"`, указав существующий защищённый файл вне проекта.

```bash
MODEL='litellm/quality-model'
(cd bench && opencode models)
```

Убедись, что `litellm/quality-model` появился в списке. Подробнее — [совместимые API в OpenCode V2](https://opencode.ai/docs/models/#compatible).

## 3. Отправь пробный запрос и запусти тест

```bash
(cd bench && opencode run --agent lab-blind --model "$MODEL" 'Верни только JSON-массив [{"ok":true}] без пояснений.')
```

Ожидаемый ответ — `[{"ok":true}]`. Если он получен, в той же оболочке запусти:

```bash
.venv/bin/python bench/compare.py --suite closed --seed 7319 --variant all --model "$MODEL"
```

`all` сравнивает P0/P1, самостоятельную Qwen без методик и с ними, а также P1 + аналитик до и после выборочной проверки с менеджером. Полный прогон длительный: до 353 сессий без повторов на этом наборе. Для первого этапа P1/H1/H2 можно выбрать `--variant hybrid`. Для пробного запуска добавь `--max-calls 5`: перед шестым вызовом будет остановка с сохранённым JSON. Тайм-аут одного вызова — 420 секунд.

## 4. Проверь результат

Вместо примера подставь путь к JSON из первой строки **прогона с Qwen**:

```bash
REPORT='bench/private/compare-closed-7319-ИМЯ_ИЗ_ВЫВОДА.json'
.venv/bin/python bench/compare.py --verify "$REPORT"
```

Проверка восстанавливает задачи и пересчитывает оценки без вызова модели. Рядом с JSON хранятся `.md` (черновики CL и ЕКОМ) и `.review.md` (сводка, ошибки, срезы и затраты). Для разбора сохрани оба Markdown-файла, вывод `git rev-parse --short HEAD` и результат `--verify`. Для [слепой рецензии](bench/COMPARE.md#независимая-рецензия) добавь к проверке `--blind`.

Если прогон с Qwen прервался (`complete=false`), устрани причину ошибки и продолжи с той же моделью:

```bash
.venv/bin/python bench/compare.py --resume "$REPORT" --model "$MODEL"
```

Для отдельной проверки на одинаковых наблюдениях повтори команду шага 3 с `--observations common`. Не передавай модели полные сохранённые отчёты. Предыдущий протокол: [HYBRID.md](bench/HYBRID.md).
