# Herdr Video Factory (`herdr-video-factory`)

Нативный скилл и расширение для **Pi + Herdr (`hc`)** для массовой параллельной работы изолированных AI-воркеров (до **16 агентов одновременно**), с дефолтным пресетом под **code2video** (процедурное видео кодом) и доменно-агностичным ядром.

Вдохновлён архитектурой харнесса `nano-code2video` (программа-планировщик, изолированные сессии, слепое судейство, гейты `blocked.json`, дельта-ревизии `KEEP UNTOUCHED`), но реализован нативно поверх Pi + Herdr — без Slurm, GPU-ферм и обёрток над внешним харнессом.

---

## Архитектура

```text
Orchestrator (Pi TUI)
 ├── factory_* tools  ──►  extensions/herdr-video-factory.ts
 │                          ├── .herdr-video-factory/state.sqlite   (единый источник правды о попытках, SHA-256, costUsd)
 │                          ├── 16-slot hard cap + writePaths locks
 │                          ├── 7s wake-loop (herdr-video-factory-update)
 │                          └── hc run --bg -- pi --herdr-video-factory-worker <id> (до 16 изолированных воркеров)
 │
 └── board.py (Python stdlib, программа-планировщик)
      ├── .herdr-video-factory/board.json     (стадии, задачи, DAG, лимиты)
      ├── .herdr-video-factory/journal.jsonl  (журнал решений и гейтов)
      ├── .herdr-video-factory/blocked.json   (маркер проваленного гейта + alarm.log)
      └── sync: читает state.sqlite строго read-only (mode=ro)
```

### Ключевые принципы
- **Потолок слотов:** жёсткий лимит **16 активных попыток** в расширении (учитываются и `work`, и `scout`). Рабочая волна по умолчанию — **8–10**, подъём до 16 — на независимых волнах ассетов/шотов. Опциональные подкапы (`maxActive`, `maxWork`, `maxScout`) задаются через `.herdr-video-factory/config.json` (`board.py limits`).
- **Стоимость без стопов:** `costUsd` собирается из `factory_prepare` (и при отсутствии — из JSONL-логов воркера) и отображается в `board.py status/next`. Бюджетных гейтов в v1 нет.
- **Изоляция воркеров:** воркеры запускаются с `--exclude-tools agent,agent_control,herdr_dispatch,herdr_prepare,herdr_status,herdr_decide,factory_dispatch,factory_status,factory_decide`. Они не могут порождать вложенных агентов и вызывать инструменты оркестратора.
- **Честная приёмка:** `factory_prepare` обязан вызываться отдельным tool-call'ом, хэширует все артефакты (SHA-256 + проверка стабильности `ino/size/mtime`), а `factory_status` и `factory_decide` перепроверяют хэши перед приёмкой.

---

## Состав репозитория

| Путь | Назначение |
|---|---|
| `extensions/herdr-video-factory.ts` | Pi-расширение: SQLite-журнал, инструменты `factory_dispatch / factory_prepare / factory_status / factory_decide`, wake-loop, кап 16, изоляция воркеров. |
| `extensions/preflight-guard.ts` | Опциональное расширение-страховка: на `session_start` в TUI проверяет, не слетели ли патчи `pi-runtime-preflight` после обновления. |
| `skills/herdr-video-factory/SKILL.md` | Основной скилл (workflow стадий 0–5, жёсткие правила, контекст-гигиена). |
| `skills/herdr-video-factory/scripts/board.py` | Детерминированная доска задач и гейтов (Python 3 stdlib, без зависимостей). |
| `skills/herdr-video-factory/scripts/test_board.py` | Юнит-тесты `board.py` (`unittest`). |
| `skills/herdr-video-factory/references/` | Справочники: `playbook.md`, `worker-contract.md`, `board.md`, `briefs.md`, `roles.md`, `code2video.md`. |
| `skills/herdr-video-factory/templates/` | Шаблоны брифов: `brief_work.md`, `brief_scout.md`, `brief_revision.md`. |
| `install.sh` | Идемпотентный установщик в `~/.pi/agent/`. |

---

## Требования (Prerequisites)

- **macOS / Linux** (протестировано на macOS Apple Silicon)
- **Pi** (`@earendil-works/pi-coding-agent` `>= 1.10.0`)
- **Herdr Core (`hc`)** в `PATH` (протестировано на `0.1.23`)
- **Node.js** `>= 22.19` (встроенный `node:sqlite`)
- **Python 3** (только стандартная библиотека)
- **Для пресета `code2video`:** `ffmpeg` / `ffprobe` и опционально скилл `nano-code2video` в `~/.pi/agent/skills/nano-code2video/` (используется только как справочник по стекам `python2d`, `moderngl`, `blender`, `threejs`, `cpp`, `audio`).
- **Рекомендуется:** `pi-runtime-preflight` в `~/.pi/agent/skills/pi-runtime-preflight/` для фикса `retry` и `cache/warm`.

---

## Установка

```bash
git clone https://github.com/specblades/herdr-video-factory.git
cd herdr-video-factory
./install.sh
```

Скрипт скопирует:
- `extensions/herdr-video-factory.ts` и `extensions/preflight-guard.ts` → `~/.pi/agent/extensions/`
- `skills/herdr-video-factory/` → `~/.pi/agent/skills/herdr-video-factory/`

После установки выполните **`/reload`** в открытой сессии Pi (или перезапустите Pi).

### Рекомендуемая настройка Pi (`~/.pi/agent/settings.json`)

1. Прогоните preflight (если установлен `pi-runtime-preflight`):
   ```bash
   node ~/.pi/agent/skills/pi-runtime-preflight/scripts/preflight.mjs --fix
   ```
   Если скрипт вернул exit `10`, сделайте `/reload`.

2. Чтобы патчи `cache/warm` **не слетали после `pi update`**, добавьте `selfUpdateCommand` в `~/.pi/agent/settings.json`:
   ```json
   "selfUpdateCommand": [
     "sh",
     "-c",
     "npm install -g \"$1\" || exit $?; node \"$HOME/.pi/agent/skills/pi-runtime-preflight/scripts/preflight.mjs\" --fix; ec=$?; [ \"$ec\" -eq 0 ] || [ \"$ec\" -eq 10 ]",
     "--",
     "{installSpec}"
   ]
   ```

3. Для Gemini-моделей в `~/.pi/agent/models.json` рекомендуется `"promptCache": { "short": 300 }` (5 минут, refresh на ~270 с).

---

## Модель по умолчанию и роли сабагентов

**Дефолт для всех воркеров:** `openrouter/deepseek/deepseek-v4.1-flash-1214` (`thinking: high`).  
Параметр `model` опционален и в `factory_dispatch`, и в `board.py`, и легко переопределяется прямо в формулировке задачи.

### Шпаргалка по ролям

| Роль (`role`) | Тип (`kind`) | Назначение |
|---|---|---|
| `lead` | `work` | Контракт проекта: `W/H/FPS/DUR/SR`, таблица `SHOTS`, палитра, общие хелперы, разрез `writePaths`. |
| `author` | `work` | Параллельная разработка независимых шотов, ассетов, шейдеров, аудио-стемов или кандидатов. |
| `judge` / `reviewer` | `scout` | Слепое судейство по свежим файлам в `evidence/` (обязан прочитать файлы до голоса), пишет баллот в `report/`. |
| `integrator` | `work` | Сборка принятых модулей в единый `render.sh` и финальный рендер. |
| `fix` | `work` | Дельта-ревизия `r2+` (`Observe → Cause → Target → KEEP UNTOUCHED`). |
| `scout` | `scout` | Read-only разведка кода/логов/рефов без раздувания контекста оркестратора. |

### Пример задания в Pi

```text
Используй скилл herdr-video-factory (preset: code2video).
Стек: <python2d|moderngl|threejs|blender|cpp> + audio. Спека: 1280x720, 30 fps, <DUR>s.
Лимит волны: 8 (burst до 16 на ассетах), maxScout: 4.
Дефолт модель: openrouter/deepseek/deepseek-v4.1-flash-1214 (thinking: high).

Переопределения (опционально):
- lead: openrouter/anthropic/claude-fable-5.2 (thinking: medium)
- judge: openrouter/google/gemini-4-neon (thinking: low)
- integrator: openrouter/openai/gpt-astra-latest (thinking: medium)

Качество и ревизии:
- На ключевых шотах делай по 2 кандидата (min_success: 2) и слепой суд по evidence/.
- Обязательно прикладывай art/refs/* и сдавай сравнение рядом с рефом.
- Закладывай до 3 ревизий (KEEP UNTOUCHED), потом стоп на blocked.json.
Ручные гейты: стоп после s1_lead и перед финальным рендером.
```

---

## Шпаргалка по промптингу (как варьировать работу)

### Поведение по умолчанию (залочено в `board.py init`)
**Правило:** оркестратор **не имеет права** перезаписывать или отключать дефолтные параметры (`--no-research`, `--no-data`, `--candidates`, `--no-judge`, `--min-revisions`, `--max-revisions`, `model`, `thinking`, `--no-scaffold`), если в промпте пользователя **прямым текстом** не сказано использовать другие значения.

Если ничего не переопределять в промпте, автоматически включается (`--scaffold` работает по умолчанию):
- **Ресерч (`s0_research`):** **вкл** — сначала читает референсы из папки проекта, затем добирает только пробелы.
- **Симуляция / данные (`s1b_data`):** **вкл, 2 кандидата на каждую группу** (`min_success: 2`, `perGroup: true`).
- **Шоты / ассеты (`s2_wave`):** **3 кандидата на каждую группу** (`min_success: 3`, `perGroup: true` — задаётся через `group` / `--group`) + слепой суд **`s3_judge`**.
- **Итерации:** **минимум 2** (`min_revisions: 2`), **максимум 3** (`max_revisions: 3`, дальше `blocked.json`).
- **Модель и слоты:** `openrouter/deepseek/deepseek-v4.1-flash-1214` (`thinking: high`), волна `8–10` (потолок `16`).

Каждая фраза ниже переопределяет дефолт и включает соответствующий флаг в `board.py init --scaffold` / `board.py scaffold` — правила исполняются **кодом**, а не только «на словах»:

| Что нужно | Как написать в промпте | Какой флаг включится в коде |
|---|---|---|
| Ресерч до плана *(дефолт: вкл)* | `research: on` | `--research` → стадия `s0_research` (читает рефы проекта + добирает пробелы) |
| Отключить ресерч | `research: off` | `--no-research` → стадия пропускается |
| Симуляция / данные *(дефолт: вкл, 2)* | `data: on` / `data_candidates: 2` | `--data` / `--data-candidates 2` → `s1b_data` (`min_success: 2`) |
| Отключить симуляцию | `data: off` | `--no-data` → стадия пропускается |
| Кандидаты на шот/ассет *(дефолт: 3)* | `candidates: 3` | `--candidates 3` → `min_success: 3` + `s3_judge` |
| Слепой суд *(дефолт: вкл)* | `judge: on` / `off` | `--judge` / `--no-judge` → стадия `s3_judge` |
| Пауза на твоё ок после плана | `hold after lead` | `--hold-after-lead` → `manual`-гейт `s1_lead_hold` |
| Пауза перед финальным рендером | `hold before final` | `--hold-before-final` → `manual`-гейт `s4_final_hold` |
| Минимум итераций *(дефолт: 2)* | `min_revisions: 2` | `--min-revisions 2` → блокирует приёмку `< 2` попыток |
| Потолок итераций *(дефолт: 3)* | `max_revisions: 3` | `--max-revisions 3` → `blocked.json` на 3-й неудаче |
| Разрешённая папка с CC0-ассетами | `assets: ~/assets` | `--assets-dir ~/assets` → сохраняется в `policy` |
| Лимит параллелизма / подкапы | `волна 8, burst 16, maxScout 4` | `board.py limits --work-limit 8 --max-scout 4` |
| Свои модели / `thinking` | `lead: <model> (medium)` | переопределяет дефолт `deepseek-v4.1-flash-1214 (high)` |

### Готовые примеры для копипаста

**1. Максимальное качество (как в Rally, локально)**
```text
Используй herdr-video-factory (code2video, стек: moderngl + audio).
research: off, data: on, data_candidates: 2, candidates: 3, judge: on.
min_revisions: 2, max_revisions: 3.
hold after lead, hold before final.
```
- `research: off` — пропускает `s0_research`, сразу идёт к плану (подходит, когда рефы и факты уже собраны).
- `data: on, data_candidates: 2` — включает стадию `s1b_data` под симуляцию/расчёт данных и требует 2 независимых варианта.
- `candidates: 3, judge: on` — на каждый шот/ассет делает 3 независимых варианта (`s2_wave`) и запускает слепой суд (`s3_judge`) по `evidence/`.
- `min_revisions: 2, max_revisions: 3` — запрещает принимать `work`-задачу с 1-й попытки (нужен минимум 1 круг правок) и ставит `blocked.json` после 3-й неудачи.
- `hold after lead, hold before final` — ставит ручные `manual`-паузы: сначала чтобы ты одобрил план/таблицу `SHOTS`, потом перед финальным рендером.

**2. С нуля с поиском референсов**
```text
Используй herdr-video-factory (code2video, стек: python2d + audio).
research: on, candidates: 2, assets: ~/assets.
волна 8, maxScout: 4.
```
- `research: on` — запускает стадию `s0_research` с read-only `scout`-воркерами до `s1_lead`, чтобы собрать факты, размеры и референсы.
- `candidates: 2` — переопределяет дефолт `3` на `2` варианта на шот/ассет (автоматически включает слепой суд `s3_judge`).
- `assets: ~/assets` — разрешает воркерам брать CC0-текстуры/HDRI из этой локальной папки (сохраняется в `policy`).
- `волна 8` — держит до 8 активных воркеров одновременно (`--work-limit 8`), вместо burst до 16.
- `maxScout: 4` — отдельный подкап: одновременно могут работать не больше 4 read-only воркеров (`scout` и `judge`), чтобы разведка/судейство не съели все слоты у пишущих `author`-воркеров.

**3. Ресерч только по пробелам (базовые рефы уже есть)**
```text
Используй herdr-video-factory (code2video, стек: blender + audio).
research: on — базовые рефы уже в ref/, сначала прочитай их и добери только чего не хватает (факты, размеры, детали).
candidates: 2, max_revisions: 3.
```
- `research: on` + уточнение про `ref/` — `scout`-воркеры сначала читают твои файлы в `ref/` (не перетирая их) и ищут только недостающие факты/детали.
- `candidates: 2` — 2 независимых варианта на шот/ассет вместо дефолтных 3 + слепой суд.
- `max_revisions: 3` — явно фиксирует потолок попыток (совпадает с дефолтом `3`), после чего стоп на `blocked.json`.

**4. Быстрый прогон / черновик**
```text
Используй herdr-video-factory (code2video).
research: off, data: off, candidates: 1, min_revisions: 1, max_revisions: 2.
Всё на дефолтной модели с thinking: low.
```
- `research: off, data: off` — убирает стадии разведки и отдельной симуляции, сразу к плану и коду.
- `candidates: 1` — делает по 1 варианту на задачу (быстро, без слепого суда `s3_judge`).
- `min_revisions: 1, max_revisions: 2` — разрешает принять задачу с первой удачной попытки и стопает после 2-й неудачи.
- `thinking: low` — снижает глубину рассуждений с дефолтного `high` до `low` ради скорости.

### Качество и контроль (что писать в промпт дополнительно)

- **Соответствие референсам:** *«В `tasks/*.md` клади прямые пути к `art/refs/*`; в `evidence/` требуй сравнение рядом с рефом. Порядок проверки: силуэт/пропорции → композиция → палитра/свет → читаемость текста.»*
- **Двойное судейство:** *«На финальном отборе запускай 2 независимых `judge` на разных моделях; при расхождении — стоп на `manual` гейте. Баллот валиден только если картинки прочитаны до ответа.»*
- **Self-QA воркера:** *«В брифах требуй минимум 2 прохода контакт-листа (до и после правок) внутри `evidence/`, сравнивая `v2` рядом с `v1`.»*
- **Режим добивки:** *«Запускай только `fix` + `judge` на шотах 2 и 5, остальное `KEEP UNTOUCHED`.»*

---

## Основные команды `board.py`

```bash
BOARD=~/.pi/agent/skills/herdr-video-factory/scripts/board.py

# Инициализация с кодовым каркасом стадий и гейтов (всё, что указано в промпте — вшивается в board.json):
python3 "$BOARD" init /path/to/project --preset code2video --title "My Film" --scaffold \
  --research --data --candidates 3 --hold-after-lead --hold-before-final \
  --min-revisions 2 --max-revisions 3 --assets-dir ~/assets

python3 "$BOARD" scaffold --project /path/to/project --candidates 2 --no-research
python3 "$BOARD" plan --project /path/to/project --from plan.json
python3 "$BOARD" validate --project /path/to/project
python3 "$BOARD" sync --project /path/to/project
python3 "$BOARD" ready --project /path/to/project
python3 "$BOARD" next --project /path/to/project
python3 "$BOARD" gate --project /path/to/project --stage s2_wave
python3 "$BOARD" resume --project /path/to/project --reason "Fixed r2"
python3 "$BOARD" status --project /path/to/project
python3 "$BOARD" limits --project /path/to/project --work-limit 10 --max-active 16
```

Флаги `--research`, `--data`, `--candidates N`, `--judge`, `--hold-after-lead`, `--hold-before-final`, `--min-revisions N`, `--max-revisions N`, `--assets-dir` сохраняются в `policy` и **механически проверяются** `board.py gate`.
Типы гейтов стадий: `all_accepted`, `min_success`, `any_success`, `files_exist`, `manual` (`--confirm`).  
При провале гейта `board.py gate` пишет `.herdr-video-factory/blocked.json` + строку в `alarm.log` и возвращает exit `2`.

---

## Проверка и тесты

```bash
python3 -m unittest discover -s skills/herdr-video-factory/scripts -p 'test_*.py' -v
```
