# Work Brief: <task_id> (r1)

## 1. Identity & Write Scope
- **Task**: `<task_id>` | **Role**: `author` | **Kind**: `work`
- **Allowed `writePaths`**: `<path1>`, `<path2>` (strictly do not modify files outside these paths)
- **Inputs (read-only)**: `<contract/helper/ref paths>`
- **Stack reference (if code2video)**: read only `~/.pi/agent/skills/nano-code2video/references/<stack>.md`

## 2. Concrete Spec
- **Interface / Entry Point**: `<function signature, module export, or CLI contract>`
- **Parameters**: `<W, H, FPS, DUR, seed, palette hex, typography >= 40px at 720p, or domain spec>`
- **Acceptance Criteria**:
  - <Criterion 1 — measurable>
  - <Criterion 2 — measurable>
  - Deterministic output (fixed PRNG seeds, no wall-clock dependence).

## 3. Verification & Fresh Evidence
Run all commands in the **foreground** and await completion. Save fresh evidence to `<attempt_evidence_dir>` (provided in the launch prompt):
```bash
<exact build / render / test command>
<exact evidence command — e.g., single tiled contact sheet JPEG + ffprobe/log into <attempt_evidence_dir>>
```

## 4. Self-QA (Before Sealing)
- Inspect the fresh evidence in `<attempt_evidence_dir>` (read the contact sheet / test output directly).
- Confirm: framing & legibility, exact spec match, zero errors/warnings, no temp files left inside the project.
- Fix root causes in place (1–2 passes max) and re-run verification if anything fails.

## 5. Closeout (`factory_prepare`)
1. Ensure all foreground subprocesses have exited cleanly.
2. Estimate/collect `costUsd` from your session dir (or pass `null` if unavailable).
3. Call `factory_prepare` **as the sole tool call in its message**:
   - `outcome`: `"success"` | `"failed"` | `"blocked"`
   - `summary`: concise `<= 800` chars
   - `costUsd`: number or `null`
   - `artifacts`: every produced file in `writePaths` as `kind="deliverable"`, fresh verification files in `<attempt_evidence_dir>` as `kind="evidence"`, optional notes in `<attempt_report_dir>` as `kind="report"`.
4. Finish with a brief text response (no further tool calls after `factory_prepare`).
