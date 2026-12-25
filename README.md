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

В первом сообщении можно управлять 6 рычагами — все они напрямую ложатся на `board.py` и `factory_*`:

| Рычаг | Готовая формулировка для промпта |
|---|---|
| **Ревизии и глубина** | *«На каждый шот/ассет закладывай минимум 2 ревизии (`r1 → r2`), даже если `r1` рабочий. Максимум 3 ревизии — если дефект не закрыт, ставь `blocked.json`.»* |
| **Self-QA воркера** | *«В брифах требуй минимум 2 прохода контакт-листа (до и после правок) внутри `evidence/`, сравнивая `v2` рядом с `v1`.»* |
| **Соответствие референсам** | *«В `tasks/*.md` клади прямые пути к `art/refs/*`; в `evidence/` требуй сравнение рядом с рефом. Порядок проверки: силуэт/пропорции → композиция → палитра/свет → читаемость текста.»* |
| **Кандидаты и слепой суд** | *«На шоты 1 и 4 делай по 2–3 кандидата (`min_success: 2`), затем свежий `judge` голосует вслепую по анонимизированным `cand_A.jpg / cand_B.jpg`. Баллот валиден только если картинки прочитаны до ответа.»* |
| **Двойное судейство** | *«На финальном отборе запускай 2 независимых `judge` на разных моделях; при расхождении — стоп на `manual` гейте.»* |
| **Параллелизм и подкапы** | *«Burst до 16 на ассетах (`--work-limit 16`)»* или бережно *«волны по 4, `maxWork: 10`, `maxScout: 4`, чтобы судьи и разведка не ждали рендеров.»* |
| **Модели и `thinking`** | Дефолт `deepseek-v4.1-flash-1214` (`thinking: high`). Для скорости: *«всё с `thinking: low` / `off`»*. Для качества: переопределяй `lead`, `integrator`, `judge` точечно. |
| **Ручные гейты и фокус** | *«Поставь `manual` гейт после `s1_lead` и перед финальным рендером.»* Или режим добивки: *«Запускай только `fix` + `judge` на шотах 2 и 5, остальное `KEEP UNTOUCHED`.»* |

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
