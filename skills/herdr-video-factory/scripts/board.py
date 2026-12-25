#!/usr/bin/env python3
"""Deterministic task-board scheduler for herdr-video-factory.

Owns plan, DAG validation, stage gates (blocked.json / alarm.log), and journal.
Reads attempt state, artifact hashes, and costs strictly read-only from
.herdr-video-factory/state.sqlite (owned by the Pi extension).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTROL_DIR = ".herdr-video-factory"
BOARD_FILE = "board.json"
JOURNAL_FILE = "journal.jsonl"
SQLITE_FILE = "state.sqlite"
CONFIG_FILE = "config.json"
BLOCKED_FILE = "blocked.json"
PREV_BLOCKED_FILE = "previous-blocked.json"
ALARM_FILE = "alarm.log"

HARD_MAX_ACTIVE = 16
DEFAULT_WORK_LIMIT = 8
DEFAULT_MODEL = "openrouter/deepseek/deepseek-v4.1-flash-1214"
TASK_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
OPEN_STATES = {"launching", "running", "prepared", "ready", "cancelling"}
TERMINAL_STATES = {"accepted", "revision", "failed", "cancelled"}
DISPATCHABLE_STATES = {"pending", "revision", "failed", "cancelled"}
VALID_GATE_TYPES = {"all_accepted", "min_success", "any_success", "files_exist", "manual"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def control_dir(project: Path) -> Path:
    return project / CONTROL_DIR


def board_path(project: Path) -> Path:
    return control_dir(project) / BOARD_FILE


def journal_path(project: Path) -> Path:
    return control_dir(project) / JOURNAL_FILE


def sqlite_path(project: Path) -> Path:
    return control_dir(project) / SQLITE_FILE


def config_path(project: Path) -> Path:
    return control_dir(project) / CONFIG_FILE


def blocked_path(project: Path) -> Path:
    return control_dir(project) / BLOCKED_FILE


def prev_blocked_path(project: Path) -> Path:
    return control_dir(project) / PREV_BLOCKED_FILE


def alarm_path(project: Path) -> Path:
    return control_dir(project) / ALARM_FILE


def append_journal(project: Path, event: str, payload: dict[str, Any]) -> None:
    cdir = control_dir(project)
    cdir.mkdir(parents=True, exist_ok=True)
    record = {"at": utc_now(), "event": event, **payload}
    with journal_path(project).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_board(project: Path) -> dict[str, Any]:
    bp = board_path(project)
    if not bp.is_file():
        raise SystemExit(f"Board not found: {bp}. Run `board.py init {project}` first.")
    return json.loads(bp.read_text(encoding="utf-8"))


def save_board(project: Path, board: dict[str, Any]) -> None:
    cdir = control_dir(project)
    cdir.mkdir(parents=True, exist_ok=True)
    tmp = board_path(project).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(board, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(board_path(project))


def normalize_path_key(p: str) -> str:
    norm = p.rstrip("/")
    return norm.lower() if sys.platform == "darwin" else norm


def paths_overlap(first: str, second: str) -> bool:
    a = normalize_path_key(first)
    b = normalize_path_key(second)
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def is_valid_local_path(p: str) -> bool:
    if not p or p.startswith("/") or "\\" in p:
        return False
    parts = p.rstrip("/").split("/")
    return not any(not part or part in (".", "..") for part in parts)


def parse_session_jsonl_cost(project: Path, owner: str, job_id: str) -> float | None:
    session_dir = project / "logs" / "workers" / owner / job_id
    if not session_dir.is_dir():
        return None
    total = 0.0
    found = False
    try:
        for file in sorted(session_dir.rglob("*.jsonl")):
            with file.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    # Support direct costUsd, usage.cost, or nested message.usage.cost
                    candidates = [
                        obj.get("costUsd"),
                        (obj.get("usage") or {}).get("cost") if isinstance(obj.get("usage"), dict) else None,
                    ]
                    msg = obj.get("message")
                    if isinstance(msg, dict):
                        usage = msg.get("usage")
                        if isinstance(usage, dict):
                            candidates.append(usage.get("cost"))
                            if isinstance(usage.get("cost"), dict):
                                candidates.append(usage["cost"].get("total"))
                    for c in candidates:
                        if isinstance(c, (int, float)) and c >= 0:
                            total += float(c)
                            found = True
                            break
                        if isinstance(c, dict) and isinstance(c.get("total"), (int, float)) and c["total"] >= 0:
                            total += float(c["total"])
                            found = True
                            break
    except Exception:
        return None
    return round(total, 6) if found else None


def read_sqlite_jobs(project: Path, owner: str | None = None) -> list[dict[str, Any]]:
    db_file = sqlite_path(project)
    if not db_file.is_file():
        return []
    uri = f"file:{db_file.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if owner:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE owner = ? ORDER BY created, revision", (owner,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created, revision").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def sync_board(project: Path, board: dict[str, Any], owner: str | None = None) -> dict[str, Any]:
    rows = read_sqlite_jobs(project, owner=owner)
    by_task: dict[str, list[dict[str, Any]]] = {}
    active_count = 0
    for row in rows:
        if row["state"] in OPEN_STATES:
            active_count += 1
        result_obj = None
        if row.get("result"):
            try:
                result_obj = json.loads(row["result"])
            except Exception:
                result_obj = None
        cost = None
        if isinstance(result_obj, dict) and isinstance(result_obj.get("costUsd"), (int, float)):
            cost = float(result_obj["costUsd"])
        else:
            cost = parse_session_jsonl_cost(project, row["owner"], row["id"])
        attempt = {
            "id": row["id"],
            "owner": row["owner"],
            "revision": row["revision"],
            "name": row["name"],
            "kind": row["kind"],
            "state": row["state"],
            "reason": row["reason"],
            "costUsd": cost,
            "artifacts": result_obj.get("artifacts", []) if isinstance(result_obj, dict) else [],
            "summary": result_obj.get("summary") if isinstance(result_obj, dict) else None,
            "changed": row["changed"],
        }
        by_task.setdefault(row["task"], []).append(attempt)

    changed_tasks = 0
    total_cost = 0.0
    for task in board.get("tasks", []):
        tid = task["id"]
        attempts = by_task.get(tid, [])
        if attempts:
            latest = attempts[-1]
            prev_status = task.get("status")
            task["attempts"] = attempts
            task["status"] = latest["state"]
            task["artifacts"] = latest["artifacts"]
            task_cost = round(sum(a["costUsd"] for a in attempts if isinstance(a.get("costUsd"), (int, float))), 6)
            task["costUsd"] = task_cost
            if latest["state"] in ("accepted", "revision", "failed", "cancelled"):
                task["decision"] = {"state": latest["state"], "reason": latest.get("reason")}
            if prev_status != task["status"]:
                changed_tasks += 1
        total_cost += float(task.get("costUsd") or 0.0)

    # Also include costs of untracked tasks in state.sqlite if any
    tracked_ids = {t["id"] for t in board.get("tasks", [])}
    untracked_cost = 0.0
    for tid, attempts in by_task.items():
        if tid not in tracked_ids:
            untracked_cost += sum(a["costUsd"] for a in attempts if isinstance(a.get("costUsd"), (int, float)))

    board["activeSlots"] = active_count
    board["totalCostUsd"] = round(total_cost + untracked_cost, 6)
    board["lastSyncedAt"] = utc_now()
    return {"syncedRows": len(rows), "changedTasks": changed_tasks, "activeSlots": active_count, "totalCostUsd": board["totalCostUsd"]}


def make_task_dict(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "stage": raw["stage"],
        "role": raw.get("role", "author"),
        "kind": raw.get("kind", "work"),
        "model": raw.get("model") or DEFAULT_MODEL,
        "thinking": raw.get("thinking", "high"),
        "brief": raw.get("brief", ""),
        "writePaths": list(raw.get("writePaths", [])),
        "deps": list(raw.get("deps", [])),
        "optional": bool(raw.get("optional", False)),
        "group": raw.get("group"),
        "maxTurns": raw.get("maxTurns"),
        "status": raw.get("status", "pending"),
        "attempts": list(raw.get("attempts", [])),
        "decision": raw.get("decision"),
        "costUsd": float(raw.get("costUsd", 0.0) or 0.0),
        "artifacts": list(raw.get("artifacts", [])),
        "gate": raw.get("gate"),
    }


def make_stage_dict(raw: dict[str, Any]) -> dict[str, Any]:
    gate = raw.get("gate") or {"type": "all_accepted"}
    return {
        "id": raw["id"],
        "name": raw.get("name", raw["id"]),
        "gate": gate,
        "passed": bool(raw.get("passed", False)),
    }


def validate_board(project: Path, board: dict[str, Any], check_briefs: bool = True) -> list[str]:
    errors: list[str] = []
    stages = board.get("stages", [])
    tasks = board.get("tasks", [])
    stage_ids = set()
    for st in stages:
        sid = st.get("id", "")
        if not sid:
            errors.append("Stage missing id.")
        elif sid in stage_ids:
            errors.append(f"Duplicate stage id: {sid}")
        stage_ids.add(sid)
        gtype = (st.get("gate") or {}).get("type", "all_accepted")
        if gtype not in VALID_GATE_TYPES:
            errors.append(f"Stage '{sid}' has invalid gate type: {gtype}")

    task_map: dict[str, dict[str, Any]] = {}
    for t in tasks:
        tid = t.get("id", "")
        if not TASK_ID_RE.match(tid):
            errors.append(f"Invalid task id '{tid}' (must match {TASK_ID_RE.pattern}).")
        elif tid in task_map:
            errors.append(f"Duplicate task id: {tid}")
        task_map[tid] = t
        if stage_ids and t.get("stage") not in stage_ids:
            errors.append(f"Task '{tid}' references unknown stage '{t.get('stage')}'.")
        kind = t.get("kind")
        if kind not in ("work", "scout"):
            errors.append(f"Task '{tid}' has invalid kind '{kind}' (expected work|scout).")
        wpaths = t.get("writePaths", [])
        if kind == "work" and not wpaths:
            errors.append(f"Work task '{tid}' must declare non-empty writePaths.")
        if kind == "scout" and wpaths:
            errors.append(f"Scout task '{tid}' must have empty writePaths.")
        for wp in wpaths:
            if not is_valid_local_path(wp):
                errors.append(f"Task '{tid}' has invalid writePath '{wp}'.")
            elif paths_overlap(CONTROL_DIR + "/", wp):
                errors.append(f"Task '{tid}' cannot reserve control directory path '{wp}'.")
        brief = t.get("brief", "")
        if not brief:
            errors.append(f"Task '{tid}' missing brief path.")
        elif check_briefs and not (project / brief).is_file():
            errors.append(f"Task '{tid}' brief does not exist: {brief}")

    # Dependencies exist & DAG cycle check
    for tid, t in task_map.items():
        for dep in t.get("deps", []):
            if dep == tid:
                errors.append(f"Task '{tid}' cannot depend on itself.")
            elif dep not in task_map:
                errors.append(f"Task '{tid}' depends on unknown task '{dep}'.")

    # Cycle detection (3-color DFS)
    color: dict[str, int] = {tid: 0 for tid in task_map}

    def dfs(node: str, stack: list[str]) -> None:
        color[node] = 1
        for dep in task_map[node].get("deps", []):
            if dep not in task_map:
                continue
            if color[dep] == 1:
                cycle = " -> ".join(stack[stack.index(dep):] + [dep]) if dep in stack else f"{node} -> {dep}"
                errors.append(f"Dependency cycle detected: {cycle}")
            elif color[dep] == 0:
                dfs(dep, stack + [dep])
        color[node] = 2

    for tid in task_map:
        if color[tid] == 0:
            dfs(tid, [tid])

    # Compute ancestor sets to know if two tasks are ordered
    ancestors: dict[str, set[str]] = {}

    def get_ancestors(node: str, seen: set[str]) -> set[str]:
        if node in ancestors:
            return ancestors[node]
        res: set[str] = set()
        for dep in task_map[node].get("deps", []):
            if dep in task_map and dep not in seen:
                res.add(dep)
                res |= get_ancestors(dep, seen | {dep})
        ancestors[node] = res
        return res

    for tid in task_map:
        get_ancestors(tid, {tid})

    # Overlapping writePaths among active/ready tasks, or concurrent non-ordered tasks
    task_list = list(task_map.values())
    for i in range(len(task_list)):
        for j in range(i + 1, len(task_list)):
            a, b = task_list[i], task_list[j]
            if not a["writePaths"] or not b["writePaths"]:
                continue
            both_active = a["status"] in OPEN_STATES and b["status"] in OPEN_STATES
            both_runnable = (
                a["status"] in (OPEN_STATES | DISPATCHABLE_STATES)
                and b["status"] in (OPEN_STATES | DISPATCHABLE_STATES)
                and a["id"] not in ancestors.get(b["id"], set())
                and b["id"] not in ancestors.get(a["id"], set())
            )
            if both_active or both_runnable:
                for pa in a["writePaths"]:
                    for pb in b["writePaths"]:
                        if paths_overlap(pa, pb):
                            errors.append(
                                f"Overlapping writePaths between '{a['id']}' ({pa}) and '{b['id']}' ({pb})."
                            )
    return errors


def get_ready_tasks(board: dict[str, Any], stage_id: str | None = None) -> list[dict[str, Any]]:
    task_map = {t["id"]: t for t in board.get("tasks", [])}
    active_paths = [
        p for t in board.get("tasks", []) if t.get("status") in OPEN_STATES for p in t.get("writePaths", [])
    ]
    ready = []
    for t in board.get("tasks", []):
        if stage_id and t.get("stage") != stage_id:
            continue
        if t.get("status") not in DISPATCHABLE_STATES:
            continue
        if not all(task_map.get(d, {}).get("status") == "accepted" for d in t.get("deps", [])):
            continue
        if any(paths_overlap(wp, ap) for wp in t.get("writePaths", []) for ap in active_paths):
            continue
        ready.append(t)
    return ready


def default_policy() -> dict[str, Any]:
    return {
        "research": True,
        "data": True,
        "dataCandidates": 2,
        "candidates": 3,
        "judge": True,
        "holdAfterLead": False,
        "holdBeforeFinal": False,
        "minRevisions": 2,
        "maxRevisions": 3,
        "assetsDir": None,
    }


def build_policy_stages(preset: str, policy: dict[str, Any]) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    if policy.get("research"):
        stages.append(make_stage_dict({"id": "s0_research", "name": "Research & Refs", "gate": {"type": "all_accepted"}}))
    stages.append(make_stage_dict({"id": "s1_lead", "name": "Lead Contract & Plan", "gate": {"type": "all_accepted"}}))
    if policy.get("holdAfterLead"):
        stages.append(make_stage_dict({"id": "s1_lead_hold", "name": "Manual Gate After Lead", "gate": {"type": "manual"}}))
    if policy.get("data"):
        data_cands = int(policy.get("dataCandidates") or 1)
        data_gate = {"type": "min_success", "min": data_cands, "perGroup": True} if data_cands >= 2 else {"type": "all_accepted"}
        stages.append(make_stage_dict({"id": "s1b_data", "name": "Simulation / Data", "gate": data_gate}))
    cands = int(policy.get("candidates") or 1)
    wave_gate = {"type": "min_success", "min": cands, "perGroup": True} if cands >= 2 else {"type": "all_accepted"}
    stages.append(make_stage_dict({"id": "s2_wave", "name": "Parallel Wave", "gate": wave_gate}))
    if policy.get("judge") or cands >= 2:
        stages.append(make_stage_dict({"id": "s3_judge", "name": "Blind Judge / Review", "gate": {"type": "all_accepted"}}))
    stages.append(make_stage_dict({"id": "s4_integrate_fix", "name": "Integrate & Fix", "gate": {"type": "all_accepted"}}))
    if policy.get("holdBeforeFinal"):
        stages.append(make_stage_dict({"id": "s4_final_hold", "name": "Manual Gate Before Final", "gate": {"type": "manual"}}))
    final_gate = {"type": "files_exist", "globs": ["out/*.mp4"]} if preset == "code2video" else {"type": "all_accepted"}
    stages.append(make_stage_dict({"id": "s5_qa", "name": "Final QA", "gate": final_gate}))
    return stages


def evaluate_stage_gate(
    project: Path, board: dict[str, Any], stage: dict[str, Any], confirm: bool = False
) -> tuple[bool, str]:
    gate = stage.get("gate") or {"type": "all_accepted"}
    gtype = gate.get("type", "all_accepted")
    sid = stage["id"]
    policy = board.get("policy") or {}
    stage_tasks = [t for t in board.get("tasks", []) if t.get("stage") == sid]
    if gate.get("tasks"):
        wanted = set(gate["tasks"])
        scoped = [t for t in board.get("tasks", []) if t["id"] in wanted]
    else:
        scoped = stage_tasks

    # Enforce maxRevisions cap mechanically if set in board policy
    max_rev = policy.get("maxRevisions")
    if isinstance(max_rev, int) and max_rev >= 1:
        capped = [
            t["id"]
            for t in scoped
            if t.get("status") in ("revision", "failed") and len(t.get("attempts", [])) >= max_rev
        ]
        if capped:
            return False, f"Stage '{sid}' hit maxRevisions ({max_rev}) on task(s): {', '.join(capped)}."

    # Enforce minRevisions on required work tasks if set > 1 in board policy
    min_rev = int(policy.get("minRevisions") or 1)
    if min_rev > 1 and gtype in ("all_accepted", "min_success", "any_success"):
        under_revised = [
            f"{t['id']}({len(t.get('attempts', []))}/{min_rev})"
            for t in scoped
            if not t.get("optional") and t.get("kind") == "work" and t.get("status") == "accepted"
            and len(t.get("attempts", [])) < min_rev
        ]
        if under_revised:
            return False, f"Stage '{sid}' requires minRevisions={min_rev} on work task(s): {', '.join(under_revised)}."

    if gtype == "all_accepted":
        required = [t for t in scoped if not t.get("optional")]
        pending = [t["id"] for t in required if t.get("status") != "accepted"]
        if not required:
            return True, f"Stage '{sid}' has no required tasks."
        if pending:
            return False, f"Stage '{sid}' waiting on required tasks: {', '.join(pending)}"
        return True, f"All {len(required)} required tasks in stage '{sid}' accepted."

    if gtype == "min_success":
        target = int(gate.get("min", 1))
        if gate.get("perGroup"):
            if not scoped:
                return False, f"Stage '{sid}' has no tasks (per-group min_success={target} required)."
            groups: dict[str, list[dict[str, Any]]] = {}
            for t in scoped:
                gkey = t.get("group") or t["id"]
                groups.setdefault(gkey, []).append(t)
            short = []
            for gkey, gtasks in sorted(groups.items()):
                acc_count = sum(1 for t in gtasks if t.get("status") == "accepted")
                if acc_count < target:
                    short.append(f"{gkey}({acc_count}/{target})")
            if short:
                return False, f"Stage '{sid}' per-group min_success={target} not met: {', '.join(short)}."
            return True, f"Stage '{sid}' met per-group min_success ({target}) across {len(groups)} group(s)."
        accepted = [t["id"] for t in scoped if t.get("status") == "accepted"]
        if len(accepted) < target:
            return False, f"Stage '{sid}' has {len(accepted)}/{target} accepted tasks."
        return True, f"Stage '{sid}' met min_success ({len(accepted)}/{target})."

    if gtype == "any_success":
        accepted = [t["id"] for t in scoped if t.get("status") == "accepted"]
        if not accepted:
            return False, f"Stage '{sid}' has 0 accepted tasks (any_success required)."
        return True, f"Stage '{sid}' met any_success ({accepted[0]})."

    if gtype == "files_exist":
        globs = gate.get("globs") or []
        missing = []
        for pattern in globs:
            matches = [Path(p) for p in glob.glob(str(project / pattern), recursive=True)]
            valid = [m for m in matches if m.is_file() and m.stat().st_size > 0]
            if not valid:
                missing.append(pattern)
        if missing:
            return False, f"Stage '{sid}' missing required files: {', '.join(missing)}"
        return True, f"Stage '{sid}' files_exist satisfied ({len(globs)} patterns)."

    if gtype == "manual":
        if confirm or gate.get("confirmed"):
            gate["confirmed"] = True
            return True, f"Stage '{sid}' manual gate confirmed."
        return False, f"Stage '{sid}' requires manual confirmation (`board.py gate --stage {sid} --confirm`)."

    return False, f"Unknown gate type: {gtype}"


def write_blocked(project: Path, stage_id: str, reason: str, resume_cmds: list[str]) -> dict[str, Any]:
    now = utc_now()
    bp = blocked_path(project)
    since = now
    if bp.is_file():
        try:
            old = json.loads(bp.read_text(encoding="utf-8"))
            if old.get("stage") == stage_id and old.get("since"):
                since = old["since"]
        except Exception:
            pass
    payload = {
        "state": "WAITING",
        "stage": stage_id,
        "reason": reason,
        "at": now,
        "since": since,
        "resume": resume_cmds,
    }
    bp.parent.mkdir(parents=True, exist_ok=True)
    bp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with alarm_path(project).open("a", encoding="utf-8") as fh:
        fh.write(f"{now} BLOCKED stage={stage_id} reason={reason}\n")
    append_journal(project, "gate_blocked", payload)
    return payload


def cmd_init(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    cdir = control_dir(project)
    cdir.mkdir(parents=True, exist_ok=True)
    bp = board_path(project)
    if bp.exists() and not args.force:
        raise SystemExit(f"Board already exists: {bp} (use --force to overwrite).")
    policy = default_policy()
    if args.research is not None:
        policy["research"] = bool(args.research)
    if args.data is not None:
        policy["data"] = bool(args.data)
    if args.data_candidates is not None:
        policy["dataCandidates"] = max(1, int(args.data_candidates))
    if args.candidates is not None:
        policy["candidates"] = max(1, int(args.candidates))
    if args.judge is not None:
        policy["judge"] = bool(args.judge)
    elif policy["candidates"] >= 2:
        policy["judge"] = True
    if args.hold_after_lead is not None:
        policy["holdAfterLead"] = bool(args.hold_after_lead)
    if args.hold_before_final is not None:
        policy["holdBeforeFinal"] = bool(args.hold_before_final)
    if args.min_revisions is not None:
        policy["minRevisions"] = max(1, int(args.min_revisions))
    if args.max_revisions is not None:
        policy["maxRevisions"] = int(args.max_revisions)
    if args.assets_dir is not None:
        policy["assetsDir"] = args.assets_dir
    stages = build_policy_stages(args.preset, policy) if args.scaffold else []
    board = {
        "id": f"run-{uuid.uuid4().hex[:12]}",
        "title": args.title or project.name,
        "preset": args.preset,
        "created": utc_now(),
        "repo": str(Path(args.repo).resolve()) if args.repo else str(project),
        "brief": args.brief or "",
        "policy": policy,
        "limits": {
            "workLimit": DEFAULT_WORK_LIMIT,
            "assetBurstLimit": HARD_MAX_ACTIVE,
            "hardMaxActive": HARD_MAX_ACTIVE,
            "maxWork": None,
            "maxScout": None,
        },
        "activeSlots": 0,
        "totalCostUsd": 0.0,
        "stages": stages,
        "tasks": [],
    }
    save_board(project, board)
    append_journal(project, "init", {"runId": board["id"], "title": board["title"], "preset": board["preset"], "policy": policy, "scaffoldedStages": len(stages)})
    suffix = f", scaffolded={len(stages)} stages" if stages else ""
    print(f"Initialized board {board['id']} at {bp} (preset={board['preset']}{suffix}).")
    return 0


def cmd_scaffold(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    policy = board.setdefault("policy", default_policy())
    if args.research is not None:
        policy["research"] = args.research
    if args.data is not None:
        policy["data"] = args.data
    if args.data_candidates is not None:
        policy["dataCandidates"] = max(1, int(args.data_candidates))
    if args.candidates is not None:
        policy["candidates"] = max(1, int(args.candidates))
        if policy["candidates"] >= 2:
            policy["judge"] = True
    if args.judge is not None:
        policy["judge"] = args.judge
    if args.hold_after_lead is not None:
        policy["holdAfterLead"] = args.hold_after_lead
    if args.hold_before_final is not None:
        policy["holdBeforeFinal"] = args.hold_before_final
    if args.min_revisions is not None:
        policy["minRevisions"] = max(1, int(args.min_revisions))
    if args.max_revisions is not None:
        policy["maxRevisions"] = int(args.max_revisions)
    if args.assets_dir is not None:
        policy["assetsDir"] = args.assets_dir
    stages = build_policy_stages(board.get("preset", "code2video"), policy)
    if not args.policy_only:
        board["stages"] = stages
    save_board(project, board)
    append_journal(project, "scaffold", {"policy": policy, "stages": [s["id"] for s in board["stages"]]})
    print(json.dumps({"policy": policy, "stages": [{"id": s["id"], "gate": s["gate"]} for s in board["stages"]]}, indent=2, ensure_ascii=False))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    plan_data = json.loads(Path(args.plan_file).read_text(encoding="utf-8"))
    if "title" in plan_data:
        board["title"] = plan_data["title"]
    if "preset" in plan_data:
        board["preset"] = plan_data["preset"]
    if "brief" in plan_data:
        board["brief"] = plan_data["brief"]
    if "stages" in plan_data:
        board["stages"] = [make_stage_dict(s) for s in plan_data["stages"]]
    if "tasks" in plan_data:
        board["tasks"] = [make_task_dict(t) for t in plan_data["tasks"]]
    save_board(project, board)
    append_journal(project, "plan", {"stages": len(board["stages"]), "tasks": len(board["tasks"]), "from": args.plan_file})
    print(f"Loaded plan: {len(board['stages'])} stages, {len(board['tasks'])} tasks.")
    return 0


def cmd_add_stage(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    gate: dict[str, Any] = {"type": args.gate_type}
    if args.gate_min is not None:
        gate["min"] = args.gate_min
    if args.gate_tasks:
        gate["tasks"] = [x.strip() for x in args.gate_tasks.split(",") if x.strip()]
    if args.gate_globs:
        gate["globs"] = [x.strip() for x in args.gate_globs.split(",") if x.strip()]
    stage = make_stage_dict({"id": args.id, "name": args.name or args.id, "gate": gate})
    board["stages"] = [s for s in board["stages"] if s["id"] != stage["id"]] + [stage]
    save_board(project, board)
    append_journal(project, "add_stage", {"stage": stage["id"], "gate": gate})
    print(f"Added stage '{stage['id']}' ({stage['name']}).")
    return 0


def cmd_add_task(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    task = make_task_dict({
        "id": args.id,
        "stage": args.stage,
        "role": args.role,
        "kind": args.kind,
        "model": args.model,
        "thinking": args.thinking,
        "brief": args.brief,
        "writePaths": [x.strip() for x in (args.write_paths or "").split(",") if x.strip()],
        "deps": [x.strip() for x in (args.deps or "").split(",") if x.strip()],
        "optional": args.optional,
        "group": args.group,
        "maxTurns": args.max_turns,
    })
    board["tasks"] = [t for t in board["tasks"] if t["id"] != task["id"]] + [task]
    save_board(project, board)
    append_journal(project, "add_task", {"task": task["id"], "stage": task["stage"], "kind": task["kind"]})
    print(f"Added task '{task['id']}' to stage '{task['stage']}'.")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    errors = validate_board(project, board, check_briefs=not args.skip_brief_check)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: {len(board['stages'])} stages, {len(board['tasks'])} tasks valid.")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    stats = sync_board(project, board, owner=args.owner)
    save_board(project, board)
    if stats["changedTasks"] > 0:
        append_journal(project, "sync", stats)
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(
            f"Synced {stats['syncedRows']} attempt(s), {stats['changedTasks']} task status change(s), "
            f"active={stats['activeSlots']}/{HARD_MAX_ACTIVE}, totalCost=${stats['totalCostUsd']:.4f}"
        )
    return 0


def cmd_ready(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    if sqlite_path(project).is_file():
        sync_board(project, board)
        save_board(project, board)
    tasks = get_ready_tasks(board, stage_id=args.stage)
    if args.json:
        print(json.dumps([{"id": t["id"], "stage": t["stage"], "kind": t["kind"], "model": t["model"], "brief": t["brief"], "writePaths": t["writePaths"], "deps": t["deps"]} for t in tasks], indent=2))
    elif not tasks:
        print("No tasks ready to dispatch.")
    else:
        for t in tasks:
            print(f"- {t['id']} [{t['stage']}] kind={t['kind']} role={t['role']} model={t['model']} brief={t['brief']}")
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    if sqlite_path(project).is_file():
        sync_board(project, board)
        save_board(project, board)

    limits = board.get("limits", {})
    work_limit = int(limits.get("workLimit", DEFAULT_WORK_LIMIT))
    active = int(board.get("activeSlots", 0))
    free_work = max(0, work_limit - active)
    free_hard = max(0, HARD_MAX_ACTIVE - active)

    ready_for_review = [t["id"] for t in board["tasks"] if t["status"] == "ready"]
    running = [t["id"] for t in board["tasks"] if t["status"] in ("launching", "running", "prepared", "cancelling")]
    needs_fix = [t["id"] for t in board["tasks"] if t["status"] in ("failed", "revision")]
    current_stage = next((s for s in board["stages"] if not s.get("passed")), None)
    dispatchable = get_ready_tasks(board, stage_id=current_stage["id"] if current_stage else None)

    # Greedily select non-overlapping batch up to free_work (or free_hard if burst)
    recommended_batch: list[str] = []
    batch_paths: list[str] = []
    for t in dispatchable:
        if len(recommended_batch) >= free_work:
            break
        if any(paths_overlap(wp, bp) for wp in t["writePaths"] for bp in batch_paths):
            continue
        recommended_batch.append(t["id"])
        batch_paths.extend(t["writePaths"])

    blocked = None
    if blocked_path(project).is_file():
        try:
            blocked = json.loads(blocked_path(project).read_text(encoding="utf-8"))
        except Exception:
            blocked = {"state": "WAITING", "reason": "Unreadable blocked.json"}

    gate_check = None
    if current_stage:
        ok, msg = evaluate_stage_gate(project, board, current_stage, confirm=False)
        gate_check = {"stage": current_stage["id"], "passed": ok, "message": msg}

    summary = {
        "activeSlots": active,
        "workLimit": work_limit,
        "hardMaxActive": HARD_MAX_ACTIVE,
        "freeWorkSlots": free_work,
        "freeHardSlots": free_hard,
        "blocked": blocked,
        "reviewNow": ready_for_review,
        "running": running,
        "needsRevision": needs_fix,
        "dispatchNow": recommended_batch,
        "dispatchableTotal": [t["id"] for t in dispatchable],
        "currentStageGate": gate_check,
        "totalCostUsd": board.get("totalCostUsd", 0.0),
    }

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(f"Slots: {active}/{HARD_MAX_ACTIVE} active (working limit {work_limit}, free={free_work}, burst free={free_hard}) | Cost: ${summary['totalCostUsd']:.4f}")
    if blocked:
        print(f"BLOCKED on stage '{blocked.get('stage')}': {blocked.get('reason')}")
        for cmd in blocked.get("resume", []):
            print(f"  Resume: {cmd}")
    if ready_for_review:
        print(f"1. Review ready tasks (call factory_status -> inspect evidence -> factory_decide): {', '.join(ready_for_review)}")
    if recommended_batch:
        print(f"2. Dispatch next wave ({len(recommended_batch)} task(s)): {', '.join(recommended_batch)}")
    elif dispatchable and free_work == 0:
        print(f"2. {len(dispatchable)} task(s) ready but working limit ({work_limit}) reached; wait for wake or raise limit for asset burst.")
    if needs_fix:
        print(f"3. Tasks needing revision/retry brief: {', '.join(needs_fix)}")
    if gate_check:
        if gate_check["passed"]:
            print(f"4. Stage gate '{gate_check['stage']}' is READY to pass (`board.py gate --stage {gate_check['stage']}`).")
        else:
            print(f"4. Current stage '{gate_check['stage']}': {gate_check['message']}")
    if not any([blocked, ready_for_review, recommended_batch, running, gate_check]):
        print("All stages complete.")
    return 0


def _update_task_decision(project: Path, task_id: str, status: str, reason: str | None = None, attempt_id: str | None = None) -> int:
    board = load_board(project)
    task = next((t for t in board["tasks"] if t["id"] == task_id), None)
    if not task:
        raise SystemExit(f"Unknown task: {task_id}")
    task["status"] = status
    if attempt_id:
        if not any(a.get("id") == attempt_id for a in task["attempts"]):
            task["attempts"].append({"id": attempt_id, "state": status, "changed": int(datetime.now(timezone.utc).timestamp() * 1000)})
    if status in ("accepted", "revision", "failed", "cancelled"):
        task["decision"] = {"state": status, "reason": reason, "at": utc_now()}
    save_board(project, board)
    append_journal(project, f"task_{status}", {"task": task_id, "attempt": attempt_id, "reason": reason})
    print(f"Task '{task_id}' -> {status}" + (f" ({reason})" if reason else ""))
    return 0


def cmd_mark_dispatched(args: argparse.Namespace) -> int:
    return _update_task_decision(Path(args.project).resolve(), args.task, "launching", attempt_id=args.attempt)


def cmd_accept(args: argparse.Namespace) -> int:
    return _update_task_decision(Path(args.project).resolve(), args.task, "accepted", reason=args.reason)


def cmd_revise(args: argparse.Namespace) -> int:
    return _update_task_decision(Path(args.project).resolve(), args.task, "revision", reason=args.reason)


def cmd_fail(args: argparse.Namespace) -> int:
    return _update_task_decision(Path(args.project).resolve(), args.task, "failed", reason=args.reason)


def cmd_gate(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    if sqlite_path(project).is_file():
        sync_board(project, board)

    if args.stage:
        stage = next((s for s in board["stages"] if s["id"] == args.stage), None)
        if not stage:
            raise SystemExit(f"Unknown stage: {args.stage}")
    else:
        stage = next((s for s in board["stages"] if not s.get("passed")), None)
        if not stage:
            print("All stage gates already passed.")
            return 0

    passed, msg = evaluate_stage_gate(project, board, stage, confirm=args.confirm)
    if passed:
        stage["passed"] = True
        save_board(project, board)
        append_journal(project, "gate_passed", {"stage": stage["id"], "message": msg})
        if args.json:
            print(json.dumps({"stage": stage["id"], "passed": True, "message": msg}, indent=2))
        else:
            print(f"GATE PASSED [{stage['id']}]: {msg}")
        return 0

    save_board(project, board)
    resume_cmds = [
        f"python3 {Path(__file__).resolve()} status --project {project}",
        f"python3 {Path(__file__).resolve()} resume --project {project}",
    ]
    blocked = write_blocked(project, stage["id"], msg, resume_cmds)
    if args.json:
        print(json.dumps({"stage": stage["id"], "passed": False, "blocked": blocked}, indent=2))
    else:
        print(f"GATE BLOCKED [{stage['id']}]: {msg}", file=sys.stderr)
        print(f"Wrote {blocked_path(project)}", file=sys.stderr)
    return 2


def cmd_resume(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    bp = blocked_path(project)
    if not bp.is_file():
        print("No active blocked.json marker.")
        return 0
    data = json.loads(bp.read_text(encoding="utf-8"))
    data["resumedAt"] = utc_now()
    if args.reason:
        data["resumeReason"] = args.reason
    prev_blocked_path(project).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    bp.unlink()
    append_journal(project, "gate_resumed", {"stage": data.get("stage"), "reason": args.reason})
    print(f"Cleared blocked.json (archived to {PREV_BLOCKED_FILE}).")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    if sqlite_path(project).is_file():
        sync_board(project, board)
        save_board(project, board)

    if args.json:
        print(json.dumps(board, indent=2, ensure_ascii=False))
        return 0

    limits = board.get("limits", {})
    print(f"Run: {board['title']} ({board['id']}) | Preset: {board['preset']}")
    print(
        f"Slots: {board.get('activeSlots', 0)}/{HARD_MAX_ACTIVE} active "
        f"(working limit: {limits.get('workLimit', DEFAULT_WORK_LIMIT)}) | "
        f"Total Cost: ${board.get('totalCostUsd', 0.0):.4f} (no budget cap)"
    )
    if blocked_path(project).is_file():
        b = json.loads(blocked_path(project).read_text(encoding="utf-8"))
        print(f"WARNING: BLOCKED on stage '{b.get('stage')}': {b.get('reason')}")
    print()
    for st in board.get("stages", []):
        g = st.get("gate") or {}
        flag = "PASSED" if st.get("passed") else "OPEN"
        print(f"Stage [{st['id']}] {st['name']} — {flag} (gate: {g.get('type', 'all_accepted')})")
        st_tasks = [t for t in board.get("tasks", []) if t.get("stage") == st["id"]]
        for t in st_tasks:
            rev = t["attempts"][-1]["revision"] if t.get("attempts") else 0
            cost = float(t.get("costUsd") or 0.0)
            opt = " (optional)" if t.get("optional") else ""
            print(f"  - {t['id']:<24} {t['status']:<10} r{rev}  {t['kind']:<5} ${cost:.4f}{opt}")
    return 0


def cmd_limits(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    board = load_board(project)
    limits = board.setdefault("limits", {
        "workLimit": DEFAULT_WORK_LIMIT,
        "assetBurstLimit": HARD_MAX_ACTIVE,
        "hardMaxActive": HARD_MAX_ACTIVE,
        "maxWork": None,
        "maxScout": None,
    })
    cfg_changed = False
    cfg: dict[str, Any] = {}
    cp = config_path(project)
    if cp.is_file():
        try:
            cfg = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}

    if args.work_limit is not None:
        if not 1 <= args.work_limit <= HARD_MAX_ACTIVE:
            raise SystemExit(f"work-limit must be between 1 and {HARD_MAX_ACTIVE}.")
        limits["workLimit"] = args.work_limit
    if args.max_active is not None:
        if not 1 <= args.max_active <= HARD_MAX_ACTIVE:
            raise SystemExit(f"max-active must be between 1 and {HARD_MAX_ACTIVE} (hard ceiling).")
        cfg["maxActive"] = args.max_active
        cfg_changed = True
    if args.max_work is not None:
        if not 1 <= args.max_work <= HARD_MAX_ACTIVE:
            raise SystemExit(f"max-work must be between 1 and {HARD_MAX_ACTIVE}.")
        limits["maxWork"] = args.max_work
        cfg["maxWork"] = args.max_work
        cfg_changed = True
    if args.max_scout is not None:
        if not 1 <= args.max_scout <= HARD_MAX_ACTIVE:
            raise SystemExit(f"max-scout must be between 1 and {HARD_MAX_ACTIVE}.")
        limits["maxScout"] = args.max_scout
        cfg["maxScout"] = args.max_scout
        cfg_changed = True

    if cfg_changed:
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    save_board(project, board)
    print(json.dumps({"boardLimits": limits, "extensionConfig": cfg}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Herdr Video Factory deterministic task board")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_project_opt(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--project", default=".", help="Project root directory (default: .)")

    s_init = sub.add_parser("init", help="Initialize .herdr-video-factory/board.json")
    s_init.add_argument("project", nargs="?", default=".", help="Project root directory")
    s_init.add_argument("--preset", default="code2video")
    s_init.add_argument("--title", default=None)
    s_init.add_argument("--repo", default=None)
    s_init.add_argument("--brief", default=None)
    s_init.add_argument("--force", action="store_true")
    s_init.add_argument("--scaffold", action=argparse.BooleanOptionalAction, default=True, help="Generate stage DAG and gates from policy flags (default: on)")
    s_init.add_argument("--research", action=argparse.BooleanOptionalAction, default=None, help="Include s0_research stage before lead (default: on)")
    s_init.add_argument("--data", action=argparse.BooleanOptionalAction, default=None, help="Include s1b_data simulation stage (default: on)")
    s_init.add_argument("--data-candidates", type=int, default=None, help="Number of simulation/data candidates (default: 2)")
    s_init.add_argument("--candidates", type=int, default=None, help="Number of shot/asset candidates (default: 3)")
    s_init.add_argument("--judge", action=argparse.BooleanOptionalAction, default=None, help="Include s3_judge blind review stage (default: on)")
    s_init.add_argument("--hold-after-lead", action=argparse.BooleanOptionalAction, default=None, help="Insert manual gate after s1_lead (default: off)")
    s_init.add_argument("--hold-before-final", action=argparse.BooleanOptionalAction, default=None, help="Insert manual gate before final QA (default: off)")
    s_init.add_argument("--min-revisions", type=int, default=None, help="Minimum attempts required on work tasks (default: 2)")
    s_init.add_argument("--max-revisions", type=int, default=None, help="Block stage gate with blocked.json at this attempt count (default: 3)")
    s_init.add_argument("--assets-dir", default=None, help="Optional CC0/local assets directory allowed in briefs")
    s_init.set_defaults(func=cmd_init)

    s_scaf = sub.add_parser("scaffold", help="Set policy flags and regenerate canonical stage DAG/gates")
    add_project_opt(s_scaf)
    s_scaf.add_argument("--research", action=argparse.BooleanOptionalAction, default=None)
    s_scaf.add_argument("--data", action=argparse.BooleanOptionalAction, default=None)
    s_scaf.add_argument("--data-candidates", type=int, default=None)
    s_scaf.add_argument("--candidates", type=int, default=None)
    s_scaf.add_argument("--judge", action=argparse.BooleanOptionalAction, default=None)
    s_scaf.add_argument("--hold-after-lead", action=argparse.BooleanOptionalAction, default=None)
    s_scaf.add_argument("--hold-before-final", action=argparse.BooleanOptionalAction, default=None)
    s_scaf.add_argument("--min-revisions", type=int, default=None)
    s_scaf.add_argument("--max-revisions", type=int, default=None)
    s_scaf.add_argument("--assets-dir", default=None)
    s_scaf.add_argument("--policy-only", action="store_true", help="Update policy without overwriting existing stages")
    s_scaf.set_defaults(func=cmd_scaffold)

    s_plan = sub.add_parser("plan", help="Load stages/tasks from a JSON plan file")
    add_project_opt(s_plan)
    s_plan.add_argument("--from", dest="plan_file", required=True)
    s_plan.set_defaults(func=cmd_plan)

    s_stage = sub.add_parser("add-stage", help="Add or update a stage")
    add_project_opt(s_stage)
    s_stage.add_argument("--id", required=True)
    s_stage.add_argument("--name", default=None)
    s_stage.add_argument("--gate-type", default="all_accepted", choices=sorted(VALID_GATE_TYPES))
    s_stage.add_argument("--gate-min", type=int, default=None)
    s_stage.add_argument("--gate-tasks", default=None)
    s_stage.add_argument("--gate-globs", default=None)
    s_stage.set_defaults(func=cmd_add_stage)

    s_task = sub.add_parser("add-task", help="Add or update a task")
    add_project_opt(s_task)
    s_task.add_argument("--id", required=True)
    s_task.add_argument("--stage", required=True)
    s_task.add_argument("--role", default="author")
    s_task.add_argument("--kind", default="work", choices=["work", "scout"])
    s_task.add_argument("--model", default=DEFAULT_MODEL)
    s_task.add_argument("--thinking", default="high")
    s_task.add_argument("--brief", required=True)
    s_task.add_argument("--write-paths", default="")
    s_task.add_argument("--deps", default="")
    s_task.add_argument("--optional", action="store_true")
    s_task.add_argument("--group", default=None)
    s_task.add_argument("--max-turns", type=int, default=None)
    s_task.set_defaults(func=cmd_add_task)

    s_val = sub.add_parser("validate", help="Validate DAG, task IDs, writePaths, and briefs")
    add_project_opt(s_val)
    s_val.add_argument("--skip-brief-check", action="store_true")
    s_val.set_defaults(func=cmd_validate)

    s_sync = sub.add_parser("sync", help="Sync attempts/costs/artifacts read-only from state.sqlite")
    add_project_opt(s_sync)
    s_sync.add_argument("--owner", default=None)
    s_sync.add_argument("--json", action="store_true")
    s_sync.set_defaults(func=cmd_sync)

    s_ready = sub.add_parser("ready", help="List tasks ready to dispatch")
    add_project_opt(s_ready)
    s_ready.add_argument("--stage", default=None)
    s_ready.add_argument("--json", action="store_true")
    s_ready.set_defaults(func=cmd_ready)

    s_next = sub.add_parser("next", help="Recommend immediate orchestrator action")
    add_project_opt(s_next)
    s_next.add_argument("--json", action="store_true")
    s_next.set_defaults(func=cmd_next)

    s_md = sub.add_parser("mark-dispatched", help="Record task dispatch in board/journal")
    add_project_opt(s_md)
    s_md.add_argument("task")
    s_md.add_argument("--attempt", required=True)
    s_md.set_defaults(func=cmd_mark_dispatched)

    s_acc = sub.add_parser("accept", help="Mark task accepted in board/journal")
    add_project_opt(s_acc)
    s_acc.add_argument("task")
    s_acc.add_argument("--reason", default="Accepted")
    s_acc.set_defaults(func=cmd_accept)

    s_rev = sub.add_parser("revise", help="Mark task for revision in board/journal")
    add_project_opt(s_rev)
    s_rev.add_argument("task")
    s_rev.add_argument("--reason", required=True)
    s_rev.set_defaults(func=cmd_revise)

    s_fail = sub.add_parser("fail", help="Mark task failed in board/journal")
    add_project_opt(s_fail)
    s_fail.add_argument("task")
    s_fail.add_argument("--reason", required=True)
    s_fail.set_defaults(func=cmd_fail)

    s_gate = sub.add_parser("gate", help="Evaluate stage gate (exit 0 pass, exit 2 blocked)")
    add_project_opt(s_gate)
    s_gate.add_argument("--stage", default=None)
    s_gate.add_argument("--confirm", action="store_true")
    s_gate.add_argument("--json", action="store_true")
    s_gate.set_defaults(func=cmd_gate)

    s_res = sub.add_parser("resume", help="Clear blocked.json marker")
    add_project_opt(s_res)
    s_res.add_argument("--reason", default=None)
    s_res.set_defaults(func=cmd_resume)

    for alias in ("status", "report"):
        s_st = sub.add_parser(alias, help="Show stages, tasks, slots, and total cost")
        add_project_opt(s_st)
        s_st.add_argument("--json", action="store_true")
        s_st.set_defaults(func=cmd_status)

    s_lim = sub.add_parser("limits", help="Show or update working limit and optional subcaps")
    add_project_opt(s_lim)
    s_lim.add_argument("--work-limit", type=int, default=None)
    s_lim.add_argument("--max-active", type=int, default=None)
    s_lim.add_argument("--max-work", type=int, default=None)
    s_lim.add_argument("--max-scout", type=int, default=None)
    s_lim.set_defaults(func=cmd_limits)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
