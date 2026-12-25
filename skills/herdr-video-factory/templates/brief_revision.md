# Revision r<N>: <task_id>

## 1. Context & Prior Evidence
- **Edit in place** (do NOT rewrite from scratch): `<writePaths>`
- **Prior evidence to beat**: `<prev_attempt_evidence_dir>/<file>` (inspect before editing)
- **Reference / Spec**: `<ref path or contract section>`

## 2. CHANGE ONLY (Max 1–3 Concrete Deltas)
1. **[P0 — <Category: Framing / Legibility / Timing / Audio / Bug>]**
   - **Observe**: `<exact visible/measured defect in prior evidence>`
   - **Cause**: `<root cause in code/parameters>`
   - **Target**: `<exact measurable change — px, hex, ratio, timestamp, assertion>`
2. **[P1 — <Category>]**
   - **Observe**: `...`
   - **Cause**: `...`
   - **Target**: `...`

## 3. KEEP UNTOUCHED (Do Not Regress)
- <Passing element 1 to preserve verbatim>
- <Passing element 2 to preserve verbatim>

## 4. Verification & Closeout
- Re-run the exact foreground verification command into `<attempt_evidence_dir>` (provided in launch prompt).
- Compare fresh evidence against BOTH the spec/reference AND `<prev_attempt_evidence_dir>/<file>` to confirm all deltas are fixed and nothing in `KEEP UNTOUCHED` regressed.
- Await all subprocesses, collect `costUsd` (or `null`), call `factory_prepare` **alone** with updated `deliverable` + `evidence` artifacts, then finish with a brief text response.
