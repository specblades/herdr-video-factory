# Brief & Delta-Revision Guide (`herdr-video-factory`)

Keep every brief **25–45 lines**, concrete, self-contained, and free of boilerplate that contradicts the task. A worker should be able to read its brief once and make its first edit by turn 3–4.

## 1. Work Brief (`tasks/<task>.md`, `kind="work"`, `revision=1`)

Include these five blocks:
1. **Identity & Write Scope**: Task ID, role, exact allowed `writePaths` (files or trailing-`/` subdirs), and upstream inputs to read (never edit outside `writePaths`).
2. **Concrete Spec**: Exact interface/signature, dimensions/FPS/duration/palette/seed (for code2video), and acceptance criteria.
3. **Verification & Evidence Command**: Exact foreground command(s) to run and where to save fresh evidence (`.herdr-video-factory/<attempt-id>/evidence/`). For visual tasks, specify a single tiled contact sheet (`tile=3x2` or `4x2`) rather than 15 solo images.
4. **Self-QA Checklist**: 2–3 concrete checks the worker must perform on its fresh evidence before sealing (e.g., framing, legibility, audio peak/RMS, exit code 0).
5. **Closeout**: Await all foreground processes, estimate/collect `costUsd`, call `factory_prepare` **alone** with `deliverable` + `evidence` (+ optional `report`), then write a short final text response.

## 2. Scout / Judge Brief (`tasks/<task>.md`, `kind="scout"`)

- `writePaths: []` (strictly read-only on project files; may write a report inside `.herdr-video-factory/<attempt-id>/report/`).
- State the exact question or blind evaluation rubric.
- **Blind Judge Ballot Rule**: A judge must **read every candidate image/evidence file BEFORE writing its vote**. If a judge votes without reading the evidence, reject the ballot (`factory_decide(revise)`) and gate the stage.
- Keep findings concise (`<= 800` chars in `summary`, full table in `report/ballot.json` or `report/findings.md`).

## 3. Delta-Revision Brief (`tasks/<task>_r<N>.md`, `revision >= 2`)

Never issue vague feedback (*"make it look nicer"*) and never ask a worker to rewrite a passing asset from scratch. Cap each revision at **1–3 highest-impact defects** using `Observe → Cause → Target → KEEP UNTOUCHED`:

- **Observe**: Cite the exact file/frame from the previous attempt's evidence and what is visibly or functionally wrong.
- **Cause**: Name the likely root cause in code/parameters (1 line).
- **Target**: Specify a measurable delta (exact ratio, pixel size, timing offset, color hex, contrast, or test assertion).
- **KEEP UNTOUCHED**: Explicitly list passing sub-parts, helpers, timing, or visual elements that must **not** regress.
- **Verify**: Re-run the exact verification command into the new attempt's `evidence/` directory and compare against the previous evidence before calling `factory_prepare`.

See `templates/brief_work.md`, `templates/brief_scout.md`, and `templates/brief_revision.md` for copy-ready scaffolds.
