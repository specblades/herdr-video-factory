# Scout / Judge Brief: <task_id> (r1)

## 1. Identity & Read-Only Scope
- **Task**: `<task_id>` | **Role**: `scout` / `judge` | **Kind**: `scout`
- **Allowed `writePaths`**: none (`[]` — strictly read-only on project files)
- **Report directory**: `<attempt_report_dir>` (provided in launch prompt; optional `report/*.md` or `report/ballot.json`)

## 2. Objective / Evaluation Rubric
- **Question / Task**: `<exact factual question to answer OR anonymized candidates to score>`
- **Files / Evidence to inspect**:
  - `<path/to/evidence_A.jpg>`
  - `<path/to/evidence_B.jpg>`
- **Rubric (for blind judge)**:
  - <Criterion 1: silhouette / composition / spec match>
  - <Criterion 2: readability / motion / lighting / audio parity>
  - **Mandatory**: You MUST read every candidate file listed above BEFORE deciding or writing your ballot. Unread ballots are invalid.

## 3. Output Format
- Write a compact structured report (e.g. `<attempt_report_dir>/findings.md` or `<attempt_report_dir>/ballot.json`) with exact `file:line` citations or per-candidate scores + winner + 1-line rationale.
- Keep `summary` in `factory_prepare` `<= 800` chars with the key conclusion.

## 4. Closeout (`factory_prepare`)
1. Collect `costUsd` (or `null`).
2. Call `factory_prepare` **alone** with `outcome="success"`, `summary`, `costUsd`, and `artifacts` (any report file as `kind="report"`, or `[]`).
3. End with a short final text response (no further tool calls after `factory_prepare`).
