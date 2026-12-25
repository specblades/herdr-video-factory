# Task Board Reference (`scripts/board.py`)

`board.py` is the deterministic program-scheduler alongside the Orchestrator agent. It uses Python 3 stdlib only (no third-party packages).

## Source of Truth Split

- **Extension (`state.sqlite`)** owns attempt execution, `writePaths` locks, artifact hashes, and `costUsd`.
- **Board (`board.json` + `journal.jsonl`)** owns the run plan, stage order, DAG validation, stage gates, `blocked.json`, and human/orchestrator recommendations.
- `board.py sync` opens `state.sqlite` strictly **read-only** (`file:...?mode=ro`) and mirrors attempt statuses, artifacts, and costs into `board.json`.

## Files Under `<project>/.herdr-video-factory/`

| File | Owner | Purpose |
| --- | --- | --- |
| `state.sqlite` | Extension | Authoritative attempt table (`jobs`). |
| `config.json` | Optional (`board.py limits`) | Optional subcaps (`maxActive`, `maxWork`, `maxScout`, clamped `<= 16`). |
| `board.json` | `board.py` | Run metadata, `stages[]`, `tasks[]`, `limits`, mirrored `activeSlots` & `totalCostUsd`. |
| `journal.jsonl` | `board.py` | Append-only audit log of plan, sync, decisions, gate passes/blocks, and resumes. |
| `blocked.json` | `board.py gate` | Active gate-failure marker (`state: "WAITING"`, `stage`, `reason`, `at`, `since`, `resume[]`). |
| `previous-blocked.json` | `board.py resume` | Archived previous `blocked.json` after clearing. |
| `alarm.log` | `board.py gate` | One-line timestamped log of every gate block. |

## CLI Commands

All commands except `init` accept `--project <dir>` (default `.`).

```bash
BOARD=~/.pi/agent/skills/herdr-video-factory/scripts/board.py

# 1. Initialize a run
python3 "$BOARD" init /path/to/project --preset code2video --title "Rally Intro"

# 2. Load a full JSON plan (or add incrementally)
python3 "$BOARD" plan --project /path/to/project --from plan.json
python3 "$BOARD" add-stage --project /path/to/project --id s2_assets --name "Asset Wave" --gate-type min_success --gate-min 2
python3 "$BOARD" add-task --project /path/to/project --id shot_01 --stage s2_assets --role author --kind work \
  --model openrouter/google/gemini-4-neon --thinking low --brief tasks/shot_01.md --write-paths src/shot_01.py

# 3. Validate DAG, task IDs, writePaths overlaps, and briefs
python3 "$BOARD" validate --project /path/to/project

# 4. Sync read-only from state.sqlite & get next action
python3 "$BOARD" sync --project /path/to/project
python3 "$BOARD" ready --project /path/to/project
python3 "$BOARD" next --project /path/to/project

# 5. Record dispatch / decisions in journal (optional alongside factory_decide)
python3 "$BOARD" mark-dispatched shot_01 --attempt <uuid> --project /path/to/project
python3 "$BOARD" accept shot_01 --reason "Clean silhouette & timing" --project /path/to/project
python3 "$BOARD" revise shot_01 --reason "Fix title contrast" --project /path/to/project
python3 "$BOARD" fail shot_01 --reason "Render crash" --project /path/to/project

# 6. Evaluate stage gates (exit 0 = pass, exit 2 = blocked.json written)
python3 "$BOARD" gate --project /path/to/project --stage s2_assets
python3 "$BOARD" gate --project /path/to/project --stage s5_manual --confirm
python3 "$BOARD" resume --project /path/to/project --reason "Dispatched r2 fix"

# 7. Inspect status, cost, and slot limits
python3 "$BOARD" status --project /path/to/project
python3 "$BOARD" limits --project /path/to/project --work-limit 10 --max-active 16
```

## Stage Gate Types

| `gate.type` | Pass Condition | Extra Fields |
| --- | --- | --- |
| `all_accepted` | All non-`optional` tasks in the stage (or `gate.tasks`) have `status == "accepted"`. | `tasks?` |
| `min_success` | At least `gate.min` tasks in the stage (or `gate.tasks`) are `accepted`. | `min` (int), `tasks?` |
| `any_success` | At least 1 task in the stage (or `gate.tasks`) is `accepted`. | `tasks?` |
| `files_exist` | Every glob pattern in `gate.globs` matches >= 1 existing non-empty file in `<project>`. | `globs` (list) |
| `manual` | Confirmed via `board.py gate --stage <id> --confirm`. | `confirmed` |

## Cost Accounting

- `board.py sync` sums `costUsd` across every attempt of every task (plus any untracked attempts in `state.sqlite`).
- If a worker left `costUsd: null`, `sync` falls back to scanning `logs/workers/<owner>/<jobId>/*.jsonl` for `costUsd` / `usage.cost` (silently ignored if unavailable).
- **No budget stop gates**: cost is reported in `status` / `next` for visibility only.
