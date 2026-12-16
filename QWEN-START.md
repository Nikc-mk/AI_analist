# Проверка корпоративной Qwen на стенде AI Analyst

Понадобятся Linux или WSL, Bash, Python 3.11+ с `venv`, OpenCode V2 в `PATH` и доступ к серверу Qwen. [Гибридный тест](bench/HYBRID.md) создаёт временную DuckDB с синтетическими данными. Срезы через локальный MCP запрашивает Python. От модели нужны текстовые ответы в JSON. Подключать SSAS, переносить `model.bim` или запускать `install/linux.sh` для этого теста не требуется.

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
.venv/bin/python bench/hybrid.py --offline --seed 42
```

Ожидается `{'cases': 25, 'checks': 21, 'delta_matches': 21}`. Это проверка вычислений Python. У четырёх сокращённых выгрузок нет отдельной контрольной суммы.

Если PyPI недоступен, используй внутренний репозиторий пакетов. Ещё один вариант — на машине с той же ОС, архитектурой и версией Python выполнить `python3 -m pip download --only-binary=:all: -r bench/requirements.txt -d wheels`. Перенеси `wheels/` и замени команду установки на `.venv/bin/python -m pip install --no-index --find-links wheels -r bench/requirements.txt`.

## 2. Выбери модель

**Если корпоративная Qwen уже настроена**, посмотри доступные модели из каталога, в котором стенд вызывает OpenCode:

```bash
(cd bench && opencode models)
```

Задай `MODEL='провайдер/модель'`, подставив точный идентификатор корпоративной Qwen из списка, и переходи к шагу 3.

**Если модели нет**, запроси у администратора базовый адрес OpenAI-совместимого API (Chat Completions с потоковыми ответами), точное имя модели, лимиты контекста и ответа, способ авторизации. Адрес веб-чата для этого не подходит.

Скопируй [шаблон](opencode.qwen.example.json) в локальный файл, который исключён из Git:

```bash
cp -n opencode.qwen.example.json opencode.json
```

Если `opencode.json` уже есть, команда сохранит его. Тогда перенеси настройки `providers.corp` из шаблона вручную. Правила `policies` в примере разрешают в проекте только провайдер `corp`.

Отредактируй **локальный `opencode.json`**:

| Поле | Что указать |
|---|---|
| `settings.baseURL` | Например, `https://llm.company.example/v1`. Убери завершающее `/chat/completions`, если оно есть |
| `modelID` | Имя модели на сервере с учётом регистра. В командах OpenCode останется псевдоним `corp/qwen` |
| `limit.context`, `limit.output` | Фактические лимиты сервера в токенах. В шаблоне указаны примеры |
| `settings.apiKey` | Ссылка на переменную окружения сервера OpenCode. Если ключ не нужен, удали строку `apiKey` и запятую после `baseURL` |

Если требуется ключ, до первого запуска сервера OpenCode введи его в Bash без записи в историю:

```bash
read -rs -p "Ключ Qwen: " CORP_QWEN_API_KEY
export CORP_QWEN_API_KEY
```

Если фоновый сервер уже запущен и не видит переменную, используй корпоративный способ передачи секрета сервису или замени значение `apiKey` на `"{file:~/.secrets/corp-qwen-key}"`, указав существующий защищённый файл вне проекта.

```bash
MODEL='corp/qwen'
(cd bench && opencode models)
```

Убедись, что `corp/qwen` появился в списке. Подробнее — [совместимые API в OpenCode V2](https://opencode.ai/docs/models/#compatible).

## 3. Отправь пробный запрос и запусти тест

```bash
(cd bench && opencode run --agent lab-blind --model "$MODEL" 'Верни только JSON-массив [{"ok":true}] без пояснений.')
```

Ожидаемый ответ — `[{"ok":true}]`. Если он получен, в той же оболочке запусти:

```bash
.venv/bin/python bench/hybrid.py --seed 42 --model "$MODEL"
```

Всегда передавай `--model`: скрипт по умолчанию использует другую модель. Для `seed=42` 25 ситуаций разбиты на шесть пакетов: два по CL, три по ECOM и один без канала. Если все этапы пройдены с первой попытки и у обоих каналов есть кандидаты для писем, потребуется 20 сессий: по три на пакет и две на отбор. В [run.py](bench/run.py) тайм-аут одного вызова OpenCode — 420 секунд.

## 4. Проверь результат

Вместо примера подставь путь к JSON из первой строки **прогона с Qwen**:

```bash
REPORT='bench/private/hybrid-42-ИМЯ_ИЗ_ВЫВОДА.json'
.venv/bin/python bench/hybrid.py --verify "$REPORT"
```

Проверка заново создаёт временную DuckDB без вызова модели. Рядом с JSON хранятся `.md` (отдельные черновики CL и ECOM) и `.review.md` (разбор). Сравни `analyst.problem_matches` и `critic.problem_matches` из 25, `rejected`, `blocked`, число запросов и токены. `delta_matches` относится к Python. Точность диагноза и полезность действия оцени по разбору вручную. Проверь, замечает ли модель отставание от плана при стабильной недельной ВП и не приписывает ли план отдельному кабинету.

Если прогон с Qwen прервался (`complete=false`), устрани причину ошибки и продолжи с той же моделью:

```bash
.venv/bin/python bench/hybrid.py --resume "$REPORT" --model "$MODEL"
```

Для проверки устойчивости на другом размещении и масштабе сигналов запусти `.venv/bin/python bench/hybrid.py --seed 137 --model "$MODEL"`. Для сравнения сохрани версию кода, точное имя модели и seed. Не передавай модели полные сохранённые отчёты.
