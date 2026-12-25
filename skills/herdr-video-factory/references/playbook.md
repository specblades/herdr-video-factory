# Orchestration Playbook (`herdr-video-factory`)

Follow stages **0 → 5** sequentially. Use `board.py` as the deterministic planner and `factory_*` tools as the runtime engine.

## Stage 0 — Preflight, Model Map & Board Init

1. **Runtime preflight (mandatory before any dispatch)**:
   ```bash
   node ~/.pi/agent/skills/pi-runtime-preflight/scripts/preflight.mjs --fix
   ```
   - Exit `0`: clean, continue.
   - Exit `10` (`APPLIED`): **STOP immediately**, ask the user to run `/reload` (or restart Pi), and do **not** dispatch workers until reloaded.
   - `MANUAL`: stop and report to the user.
2. **Lock Model Map**: Default model for all workers is `openrouter/deepseek/deepseek-v4.1-flash-1214` (`thinking: high`). If the user specifies overrides per role or task, verify exact `provider/modelId` strings via `pi --list-models`.
3. **Initialize board** (locked defaults — `--scaffold` is on by default):
   ```bash
   BOARD=~/.pi/agent/skills/herdr-video-factory/scripts/board.py
   python3 "$BOARD" init <project> --preset code2video --title "<Title>"
   ```
   **Hard rule:** do **not** override any default parameter (`--no-research`, `--no-data`, `--data-candidates`, `--candidates`, `--no-judge`, `--min-revisions`, `--max-revisions`, `--hold-after-lead`, `--hold-before-final`, `--no-scaffold`) unless the user explicitly asks for a different value in plain text.
4. **Pin context anchors**: Record `RUN_DIR=<project>` and `PARENT_JSONL=<orchestrator session path>` in your working note so they survive `/compact`.

## Stage 1 — Lead Contract & Recon

1. If the project has existing code or assets, dispatch 1–2 `scout` workers (`kind="scout"`, `writePaths=[]`) to map interfaces without bloating Orchestrator context.
2. Author (or dispatch a `lead` worker to author) the shared contract:
   - Spec constants (`W, H, FPS, DUR, SR`), palette, `SHOTS` table, shared helper signatures, and disjoint `writePaths` per author.
3. Write `plan.json` (stages, tasks, gates) → load & validate:
   ```bash
   python3 "$BOARD" plan --project <project> --from plan.json
   python3 "$BOARD" validate --project <project>
   ```
   Never dispatch a wave if `validate` reports errors (cycles, overlapping `writePaths`, missing briefs).

## Stage 2 — Parallel Production Waves

1. Ask the board what to do next:
   ```bash
   python3 "$BOARD" next --project <project>
   ```
2. **Slot discipline**:
   - Default working limit: **8–10 active workers**.
   - Asset/shot burst: up to **16 active workers** (hard ceiling enforced in `herdr-video-factory.ts`; 17th dispatch fails).
   - Optional subcaps: `board.py limits --project <project> --work-limit 10 --max-work 12 --max-scout 4`.
3. Write concise 25–45 line briefs in `tasks/<task_id>.md` (use `templates/brief_work.md`).
4. Call `factory_dispatch` for each non-overlapping task in the wave.
5. **End your turn**. Wait for the extension's 7-second wake-loop (`herdr-video-factory-update`). Do not poll `factory_status` in a tight loop.

## Stage 3 — Blind Review & QA

1. On wake, call `factory_status` (reconciles terminals and re-verifies SHA-256 hashes of all `ready` artifacts).
2. Inspect fresh `evidence` files in `.herdr-video-factory/<jobId>/evidence/` (for code2video: contact sheets, key frames, `ffprobe` / audio metrics). **No fresh evidence → no accept.**
3. For competing candidates (`min_success >= 2`) or critical visual shots, dispatch a fresh `judge` (`kind="scout"`, `writePaths=[]`) pointing only to the candidate evidence files. Confirm the judge read the images before accepting its ballot.
4. Record decisions with `factory_decide(accept | revise | cancel)` and sync the board:
   ```bash
   python3 "$BOARD" sync --project <project>
   ```

## Stage 4 — Delta Revisions & Stage Gates

1. For each `revision` or `failed` task, write `tasks/<task_id>_r<N>.md` using `templates/brief_revision.md` (`Observe → Cause → Target → KEEP UNTOUCHED`, max 1–3 defects) and dispatch `revision = prev + 1`.
2. When a stage's tasks settle, check its gate:
   ```bash
   python3 "$BOARD" gate --project <project> --stage <stage_id>
   ```
   - Exit `0`: stage passed! Run `/compact` at this stage barrier if context is growing, then move to the next stage.
   - Exit `2`: `.herdr-video-factory/blocked.json` and `alarm.log` were written. Resolve the blocking task(s) or confirm manual gate, then run `board.py resume --project <project>` before re-checking `gate`.

## Stage 5 — Final Verification & Report

1. Run the `integrator` / final render task in one clean end-to-end pass.
2. For `code2video`, verify the **delivered** output file (not intermediate frames):
   - `ffprobe` (exact W×H, FPS, frame count, matching A/V duration);
   - Full decode check: `ffmpeg -v error -i <final.mp4> -f null -`;
   - Extract **one** final tiled contact sheet JPEG from `<final.mp4>` into `evidence/` (plus 1:1 title crop if text is present) and inspect it.
3. Run `python3 "$BOARD" status --project <project>` and deliver a concise final report: deliverables, QA evidence verified, total `costUsd`, and any known limitations.
