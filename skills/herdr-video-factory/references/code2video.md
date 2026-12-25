# Code2Video Preset (`herdr-video-factory`)

`code2video` is the default and primary preset of `herdr-video-factory`. It combines native Herdr 16-slot parallelism with the compact, deterministic discipline of `nano-code2video`.

## Stack References (Read Only What You Use)

Do **not** copy stack guides into briefs or load unrelated stacks. Point each worker strictly to its matching file under `~/.pi/agent/skills/nano-code2video/`:

| Stack | Reference Path |
| --- | --- |
| Python 2D (`numpy` / `PIL` / `cairo` / Matplotlib / Manim) | `~/.pi/agent/skills/nano-code2video/references/python2d.md` |
| `moderngl` / OpenGL + `GLSL` | `~/.pi/agent/skills/nano-code2video/references/moderngl.md` |
| Blender (`bpy`) | `~/.pi/agent/skills/nano-code2video/references/blender.md` |
| Browser / JS (`Three.js` / Canvas) | `~/.pi/agent/skills/nano-code2video/references/threejs.md` (+ `assets/capture.cjs`) |
| Pure C++17 + `ffmpeg` | `~/.pi/agent/skills/nano-code2video/references/cpp.md` |
| Procedural Audio (`numpy` / `scipy`) | `~/.pi/agent/skills/nano-code2video/references/audio.md` |

## Canonical Stage DAG for a Code2Video Film

1. **`s1_lead` (`gate: all_accepted`)**:
   - Single `lead` worker locks `W, H, FPS, DUR, SR`, exact `N_FRAMES = round(DUR * FPS)`, `N_SAMPLES = round(DUR * SR)`, palette, shared primitives (`ease`, `lerp`, camera/shader/audio helpers), and the declarative `SHOTS = [(t0, t1, ...), ...]` table.
2. **`s2_wave` (`gate: min_success` or `all_accepted`)**:
   - Parallel `author` workers (8–10 default; burst up to 16 on large asset/shot waves), each owning disjoint `writePaths` (e.g., `src/shots/shot_01.py`, `src/assets/car.py`, `src/audio.py`, or competing Round-2 candidate variants `src/cands/shot_03_a.py`, `src/cands/shot_03_b.py`).
   - For multi-candidate shots (`shot_cands >= 2`), set stage gate `min_success` with `min: 2` (matching `min_shot_authors`).
3. **`s3_judge` (`gate: all_accepted`, optional for single-author shots)**:
   - Fresh `scout` judge workers compare candidate contact sheets blindly and write structured ballots to `report/ballot.json`.
4. **`s4_integrate_fix` (`gate: all_accepted`)**:
   - `integrator` wires accepted shots + audio into `render.sh` and renders the master video. Any visual/audio defects go through targeted `fix` delta revisions (`KEEP UNTOUCHED`).
5. **`s5_qa` (`gate: files_exist` on final `.mp4` + Orchestrator visual sign-off)**:
   - Final probe + decode + contact sheet from the **delivered** `.mp4`.

## Non-Negotiable Code2Video Quality Rules

- **Determinism**: Fix all PRNG seeds (`np.random.default_rng(7)` etc.) and draw order; never depend on wall-clock time or hash-set iteration order.
- **Contact-sheet look-dev (1–2 focused passes)**: Render 6–8 keyframes across the shot/act and tile them into **one** JPEG contact sheet (`tile=3x2` or `4x2`, ~1440 px wide, `-q:v 2`) inside `.herdr-video-factory/<attempt-id>/evidence/`. Inspect that single sheet in one image read — never spam 15 solo frames across turns.
- **Audio & A/V parity**: Guard writes within `[0, N_SAMPLES)`, verify finite (`NaN`/`Inf`-free), non-clipping, non-silent audio, and match `N_FRAMES` / `N_SAMPLES` to `DUR` without truncation hacks.
- **No outer bloat**: No unrequested CLI/env/preview switches, no committed temp frames or contact-sheet scripts in the deliverable repo. Keep scratch in `/tmp` and evidence in `.herdr-video-factory/<attempt-id>/evidence/`.
- **Final QA from the delivered file**:
  ```bash
  ffprobe -v error -show_entries format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,duration -of json out/final.mp4 > <evidence>/ffprobe.json
  ffmpeg -v error -i out/final.mp4 -f null -
  ffmpeg -y -v error -i out/final.mp4 -vf "select='not(mod(n,STEP))',scale=480:-1,tile=3x2" -frames:v 1 -q:v 2 <evidence>/final_sheet.jpg
  ```
  Accept only after verifying both `ffprobe.json` and `final_sheet.jpg`.
