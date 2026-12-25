# Roles (`herdr-video-factory`)

Each task on `board.py` carries a `role` and a runtime `kind` (`work` or `scout`). Keep roles lean and disjoint — do not invent 40+ micro-roles.

| Role | `kind` | Owns | Typical Stage |
| --- | --- | --- | --- |
| `lead` | `work` | Shared contract: `SHOTS` table, palette, shared math/audio/render helpers, `plan.json` / interfaces. | Stage 1 |
| `author` | `work` | One independent module, shot, asset family, shader, or audio stem inside disjoint `writePaths`. | Stage 2 |
| `judge` / `reviewer` | `scout` | Blind evaluation of `evidence/` images, contact sheets, or diffs; outputs a structured ballot/review in `report/`. | Stage 3 |
| `integrator` | `work` | Wires accepted modules into the unified `render.sh` / main entry point and executes the full build/render. | Stage 2B / Stage 5 |
| `fix` | `work` | Executes a targeted `r2+` delta brief (`Observe → Cause → Target → KEEP UNTOUCHED`) on an existing file. | Stage 4 |
| `scout` | `scout` | Read-only codebase/asset/traceback recon so the Orchestrator stays compact. | Any stage |

## Role Rules

1. **No cross-worker chatter**: Workers never message each other. All coordination flows through the Lead contract, accepted deliverables, and `board.py`.
2. **Fresh judges only**: A `judge`/`reviewer` must be a **fresh** `scout` session that never authored the candidates it scores. Pass anonymized candidate paths (`cand_A.jpg`, `cand_B.jpg`) when running blind A/B comparisons.
3. **Ballot validity**: A judge's vote is valid **only** if its session actually read the candidate evidence files before submitting `factory_prepare`.
4. **Code2Video stack references**: When briefing an `author` or `integrator` on a `code2video` task, point them **only** to the matching stack reference in `~/.pi/agent/skills/nano-code2video/references/`:
   - Python 2D (`numpy`/`PIL`/`cairo`/Manim/Matplotlib) → `python2d.md`
   - `moderngl` / OpenGL + GLSL → `moderngl.md`
   - Blender (`bpy`) → `blender.md`
   - Browser / JS (`Three.js` / Canvas) → `threejs.md` (+ `assets/capture.cjs`)
   - Pure C++17 + `ffmpeg` → `cpp.md`
   - Procedural audio (`numpy`/`scipy`) → `audio.md`
   Never load unrelated stack references into a worker brief.
