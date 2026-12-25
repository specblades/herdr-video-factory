---
name: herdr-video-factory
description: Native Herdr + Pi multi-agent factory for massively parallel code2video (procedural video by code) and general DAG-based production. Runs up to 16 isolated Pi workers via hc with a SQLite attempt journal (factory_* tools) and a deterministic task-board scheduler (board.py).
---

# Herdr Video Factory (`herdr-video-factory`)

Use this skill to orchestrate **massively parallel, isolated Pi workers** over Herdr (`hc`) for multi-stage production — primarily **code2video** (procedural video by code), with a domain-agnostic core.

## Core Architecture

1. **Extension is the source of truth for attempts**: `~/.pi/agent/extensions/herdr-video-factory.ts` persists every worker attempt, `writePaths` lock, SHA-256 artifact hash, and `costUsd` in `<project>/.herdr-video-factory/state.sqlite`.
   - Tools: `factory_dispatch`, `factory_prepare` (worker-only), `factory_status`, `factory_decide`.
   - Never touch or reuse `herdr_*` (`blender-studio-herdr`).
2. **Board is the deterministic planner**: `python3 ~/.pi/agent/skills/herdr-video-factory/scripts/board.py` owns the stage/task DAG, `board.json`, `journal.jsonl`, and stage gates (`blocked.json` / `alarm.log`). It reads `state.sqlite` strictly **read-only** (`mode=ro`).
3. **Workers are isolated**: Each worker runs in its own Herdr background terminal with `--herdr-video-factory-worker <jobId>` and `--exclude-tools agent,agent_control,herdr_dispatch,herdr_prepare,herdr_status,herdr_decide,factory_dispatch,factory_status,factory_decide`. Workers cannot spawn nested agents or call orchestrator tools.

## Hard Rules

- **Stage 0 Preflight is mandatory**: Run `node ~/.pi/agent/skills/pi-runtime-preflight/scripts/preflight.mjs --fix`. If exit code is `10` (APPLIED), **stop and run `/reload` (or restart Pi) before dispatching any worker**.
- **Slot discipline**: Hard ceiling is **16 active attempts total** (including `work` and `scout` / judges) enforced in `herdr-video-factory.ts`. Default working limit is **8–10**; burst up to **16** only on independent asset/shot waves.
- **No budget stop gates in v1**: Track and report `costUsd` via `factory_prepare` and `board.py status`, never halt on a dollar cap.
- **No fresh artifact / frame → no decision**: For code2video, never accept a `work` task from chat claims alone. Call `factory_status` (which re-verifies SHA-256 hashes), inspect fresh files in `.herdr-video-factory/<jobId>/evidence/`, then call `factory_decide`.
- **Single-call `factory_prepare`**: Workers must await all foreground subprocesses (Python, Blender, Node, `ffmpeg`), run their cost check, call `factory_prepare` **as the sole tool call in its message**, and finish with a brief text response.
- **Delta revisions only**: Never ask for a rewrite from scratch. Every `r2+` brief follows `Observe → Cause → Target → KEEP UNTOUCHED` (max 1–3 concrete deltas).
- **End turn after wave dispatch**: Dispatch an independent wave with `factory_dispatch`, update `board.py`, and **end your turn**. The extension's 7-second wake-loop (`herdr-video-factory-update`) wakes you when attempts settle.

## Default Policy (Locked in `board.py`)

Unless the user's prompt explicitly specifies a different value in plain text, **never override default policy parameters** (do NOT pass `--no-research`, `--no-data`, `--data-candidates`, `--candidates`, `--no-judge`, `--min-revisions`, `--max-revisions`, `--no-scaffold`, or custom `model`/`thinking` to "simplify" or "save time").

Every `board.py init` run defaults to:
- **Scaffold enabled by default** (`--scaffold` is on unless `--no-scaffold` is explicitly requested)
- **3 candidates per shot/asset group** (`candidates: 3`, `s2_wave` gate `min_success: 3` with `perGroup: true`, plus blind `s3_judge`). Assign the same `group` (e.g. `sky`, `env`, `frog`) to each candidate (`sky_a`, `sky_b`, `sky_c`); ungrouped single tasks fail the gate.
- **2 candidates per simulation/data group** (`data: true`, `dataCandidates: 2`, `s1b_data` gate `min_success: 2` with `perGroup: true`)
- **Gap-filling reference research** (`research: true`, `s0_research`): read any references already provided in the project folder first, then research only what is missing
- **Revision bounds**: `minRevisions: 2` (do not accept work tasks on `r1`), `maxRevisions: 3` (block with `blocked.json` at 3 attempts)
- **Worker defaults**: `openrouter/deepseek/deepseek-v4.1-flash-1214`, `thinking: high`, working wave `8–10` (hard cap `16`)

## Prompt Directives → Enforce in Code (`board.py`)

When the user overrides defaults in their initial prompt, translate them 1-to-1 into `board.py init --scaffold` (or `board.py scaffold`) flags so the stage DAG and gates enforce them mechanically:

| User Prompt Directive | `board.py` Flag | Code-Enforced Effect |
| --- | --- | --- |
| `research: on` *(default)* | `--research` | Includes `s0_research` (`all_accepted`) — reads project refs first, researches gaps only. |
| `research: off` | `--no-research` | Skips `s0_research`; use provided refs directly. |
| `data: on` / `data_candidates: N` *(default: 2)* | `--data` / `--data-candidates N` | Includes `s1b_data` (`min_success: N` when `N >= 2`). |
| `data: off` | `--no-data` | Skips `s1b_data`. |
| `candidates: N` *(default: 3)* | `--candidates N` | Sets `s2_wave` gate to `min_success: N` (and enables `s3_judge` when `N >= 2`). |
| `judge: on/off` *(default: on)* | `--judge` / `--no-judge` | Controls `s3_judge` blind review stage. |
| hold after lead / plan | `--hold-after-lead` | Inserts `s1_lead_hold` (`manual` gate). |
| hold before final render / QA | `--hold-before-final` | Inserts `s4_final_hold` (`manual` gate). |
| `min_revisions: N` *(default: 2)* | `--min-revisions N` | `board.py gate` blocks accepting work tasks with `< N` attempts. |
| `max_revisions: N` *(default: 3)* | `--max-revisions N` | `board.py gate` writes `blocked.json` when a failed/revision task hits `N` attempts. |
| `assets: <dir>` | `--assets-dir <dir>` | Stores allowed asset library path in `board.json` policy. |

## Stage Workflow (Summary)

1. **Stage 0 — Preflight & Setup**: Run `preflight.mjs`, verify `/reload` if patched, lock the Model Map (default for all workers: `openrouter/deepseek/deepseek-v4.1-flash-1214`, `thinking: high`, unless overridden in the user's request; verify any custom IDs via `pi --list-models`), initialize the board (`board.py init <project> --preset code2video`), and pin `RUN_DIR` / `PARENT_JSONL`.
2. **Stage 1 — Lead / Contract & Recon**: Lock the shot table (`SHOTS`), shared helpers, palette, resolution/FPS/duration, and disjoint `writePaths`. Run `scout` workers for codebase/asset recon if needed. Load the DAG into `board.py plan` and pass `board.py validate`.
3. **Stage 2 — Parallel Production Waves**: Run `board.py next` to pick non-overlapping ready tasks (working limit 8–10; burst up to 16 on asset waves). Write concise 25–45 line briefs in `tasks/<id>.md`, call `factory_dispatch`, and end turn.
4. **Stage 3 — Blind Review / QA**: On wake, call `factory_status`, inspect verified `evidence` (e.g., tiled contact sheets, `ffprobe` outputs). For competing candidates or high-stakes shots, dispatch fresh `scout` judge workers that read **only** the evidence images before voting. Record decisions via `factory_decide` + `board.py sync` / `accept` / `revise`.
5. **Stage 4 — Fix & Delta Revisions**: For rejected or failed tasks, write a targeted `tasks/<id>_r<N>.md` delta brief (`KEEP UNTOUCHED`) and dispatch `revision = prev + 1`. Re-check stage gate with `board.py gate` (exit `2` writes `blocked.json`; clear via `board.py resume` after fixing).
6. **Stage 5 — Final Verification & Report**: For code2video, verify the delivered video with `ffprobe` + full-decode `ffmpeg -f null -` + a final contact sheet extracted from the delivered file. Run `board.py status` for final slot/cost/gate summary.

## Context Hygiene

- Pin `RUN_DIR` and `PARENT_JSONL` in your opening plan; keep orchestrator context clean by delegating heavy file reads to `scout` workers.
- Never paste raw worker logs or multi-megabyte JSON into the orchestrator chat.
- Run `/compact` at stage barriers (after `board.py gate` passes and before the next wave).

## Reference Map

Read only the reference needed for your current step:

- `references/playbook.md` — Detailed Stage 0–5 orchestration loop, wake-loop handling, and `/compact` barriers.
- `references/worker-contract.md` — 16-slot extension contract, state machine, `writePaths` locks, artifact hashing, and worker gating.
- `references/board.md` — Full `board.py` schema, CLI commands, gate types, `blocked.json` / `resume`, and cost aggregation.
- `references/briefs.md` — How to write 25–45 line `work`, `scout`, and `r2+` delta-revision briefs.
- `references/roles.md` — Role definitions (`lead`, `author`, `judge`/`reviewer`, `integrator`, `fix`, `scout`) and stack pointers.
- `references/code2video.md` — Default `code2video` preset: `SHOTS` table, look-dev contact sheets, determinism, final QA, and links to `~/.pi/agent/skills/nano-code2video/references/`.

## Templates

- `templates/brief_work.md` — Standard writing worker brief (`kind="work"`).
- `templates/brief_scout.md` — Read-only recon / blind judge brief (`kind="scout"`).
- `templates/brief_revision.md` — Delta revision brief (`revision >= 2`, `KEEP UNTOUCHED`).
