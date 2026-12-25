# Worker Contract (`herdr-video-factory`)

The Orchestrator owns planning, QA, and acceptance. Isolated interactive Pi workers own execution and self-QA. The extension `~/.pi/agent/extensions/herdr-video-factory.ts` stores durable attempt state in `<project>/.herdr-video-factory/state.sqlite`, keyed by the Orchestrator's Pi session ID (`owner`) and a unique attempt UUID (`id`).

## Hard Limits & Optional Subcaps

- **Hard ceiling**: **16 active attempts** (`state IN ('launching','running','prepared','ready','cancelling')`) across **all kinds** (`work` + `scout`). The 17th `factory_dispatch` is rejected atomically inside `reserve()`.
- **Working discipline**: Default wave size is **8–10**; burst up to **16** only on independent asset/shot waves.
- **Optional subcaps**: `.herdr-video-factory/config.json` may tighten limits via `maxActive`, `maxWork`, and `maxScout` (e.g., via `board.py limits`). Values above 16 are clamped to 16.

## State Machine

| State | Meaning | Next Action |
| --- | --- | --- |
| `launching` | Slot, revision, and `writePaths` reserved; `hc run --bg` invoked. | Worker claims attempt via `--herdr-video-factory-worker <id>`. |
| `running` | Worker Pi session started (`agent_start`). | Execute brief in foreground, self-QA, call `factory_prepare` alone. |
| `prepared` | `factory_prepare` hashed and sealed artifacts + summary + `costUsd`. | Worker writes brief final text and exits; files must remain untouched. |
| `ready` | `agent_settled` confirmed normal stop (`stopReason === "stop"`). | Orchestrator calls `factory_status`, inspects evidence, calls `factory_decide`. |
| `accepted` | Orchestrator accepted result via `factory_decide(accept)`. | Downstream `dependencies` unlock. |
| `revision` | Orchestrator requested fixes via `factory_decide(revise)`. | Dispatch `revision + 1` with a delta brief. |
| `failed` | Worker aborted, skipped `factory_prepare`, exited early, or artifacts mutated. | Diagnose and dispatch next revision if needed. |
| `cancelling` | Orchestrator requested cancellation via `factory_decide(cancel)`. | Extension kills live terminal and waits for closure. |
| `cancelled` | Terminal confirmed stopped or unclaimed launch revoked. | Output paths freed; next revision may dispatch. |

## `writePaths` & Dependency Locks

- Every `kind: "work"` attempt **must** declare non-empty project-relative `writePaths` (trailing `/` reserves a directory subtree).
- Every `kind: "scout"` attempt **must** declare `writePaths: []` (read-only).
- `.herdr-video-factory/` cannot be reserved.
- Active attempts cannot own overlapping `writePaths`, nor can an active attempt write into paths produced by an upstream `dependency` currently consumed by another active attempt.
- Upstream `dependencies` must have their latest revision in `accepted`.

## Artifact Contract & SHA-256 Verification

`factory_prepare` inspects every declared artifact with `stat` + streaming SHA-256 + post-read `stat` (`ino`, `size`, `mtimeMs`, `ctimeMs`) to guarantee no concurrent writer mutated the file:

| `kind` | Allowed Location | Rule |
| --- | --- | --- |
| `deliverable` | Inside declared `writePaths` | At least one `deliverable` required on `outcome="success"` when `writePaths` is non-empty. |
| `evidence` | `.herdr-video-factory/<id>/evidence/` | Fresh frames, contact sheets, `ffprobe` dumps, test logs for QA / blind judges. |
| `report` | `.herdr-video-factory/<id>/report/` | Structured findings, ballots, or recon notes (especially for `scout` / `judge`). |

No JPEG-only restriction exists in the core extension; `code2video` visual QA rules live in the skill/briefs. Both `factory_status` and `factory_decide` re-verify every artifact hash before exposing or accepting a `ready` result.

## Worker Isolation & Gating

1. **Tool exclusion**: `factory_dispatch` launches workers with:
   `--exclude-tools agent,agent_control,herdr_dispatch,herdr_prepare,herdr_status,herdr_decide,factory_dispatch,factory_status,factory_decide`
   This prevents nested agents and blocks cross-extension calls to `blender-studio-herdr`.
2. **Runtime guards**: Inside the extension, if `--herdr-video-factory-worker` is set, `factory_dispatch`, `factory_status`, and `factory_decide` throw immediately.
3. **Single-call seal**: The `tool_call` hook blocks `factory_prepare` unless it is the **only** tool call in the assistant message, and blocks **all** tool calls once the attempt leaves `running` (e.g., after `prepared`).
4. **Normal settlement**: `agent_settled` promotes `prepared → ready` only if `!event.aborted && latestAssistant.stopReason === "stop"`.

## Wake-Loop

In TUI mode (`ctx.mode === "tui"`), the Orchestrator's extension reconciles `hc ls --all --json` every **7 seconds**, cleans up finished non-`ready` terminals (`hc rm`), and emits a `herdr-video-factory-update` follow-up message (throttled to 60 s per state key) whenever tasks become `ready`/`failed`/`cancelled` or hit an attention threshold (30 s launching/cancelling, 8 min running/prepared).
