#!/usr/bin/env python3
"""Unit tests for herdr-video-factory/scripts/board.py (stdlib unittest)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import board


def create_jobs_db(project: Path) -> sqlite3.Connection:
    cdir = project / board.CONTROL_DIR
    cdir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cdir / board.SQLITE_FILE)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, task TEXT NOT NULL, revision INTEGER NOT NULL,
          name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'launching',
          worker TEXT, worker_pid INTEGER, terminal TEXT, paths TEXT NOT NULL, deps TEXT NOT NULL,
          result TEXT, reason TEXT, created INTEGER NOT NULL, changed INTEGER NOT NULL,
          cleaned INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL DEFAULT 0,
          UNIQUE (owner, task, revision)
        )
        """
    )
    conn.commit()
    return conn


class BoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        (self.project / "tasks").mkdir(parents=True, exist_ok=True)
        for name in ("a.md", "b.md", "c.md", "s.md"):
            (self.project / "tasks" / name).write_text("# Brief\n", encoding="utf-8")
        rc = board.main(["init", str(self.project), "--preset", "code2video", "--title", "Demo", "--min-revisions", "1"])
        self.assertEqual(rc, 0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dag_cycle_detected(self) -> None:
        plan = {
            "stages": [{"id": "s1", "name": "Wave", "gate": {"type": "all_accepted"}}],
            "tasks": [
                {"id": "task_a", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/a.md", "writePaths": ["out/a.txt"], "deps": ["task_b"]},
                {"id": "task_b", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/b.md", "writePaths": ["out/b.txt"], "deps": ["task_a"]},
            ],
        }
        pf = self.project / "plan.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        board.main(["plan", "--project", str(self.project), "--from", str(pf)])
        errors = board.validate_board(self.project, board.load_board(self.project))
        self.assertTrue(any("cycle" in e.lower() for e in errors), errors)

    def test_overlapping_write_paths_detected_unless_ordered(self) -> None:
        plan = {
            "stages": [{"id": "s1", "name": "Wave", "gate": {"type": "all_accepted"}}],
            "tasks": [
                {"id": "task_a", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/a.md", "writePaths": ["out/"], "deps": []},
                {"id": "task_b", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/b.md", "writePaths": ["out/shot.mp4"], "deps": []},
            ],
        }
        pf = self.project / "plan.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        board.main(["plan", "--project", str(self.project), "--from", str(pf)])
        errors = board.validate_board(self.project, board.load_board(self.project))
        self.assertTrue(any("overlapping" in e.lower() for e in errors), errors)

        # If task_b depends on task_a, overlap is allowed sequentially
        plan["tasks"][1]["deps"] = ["task_a"]
        pf.write_text(json.dumps(plan), encoding="utf-8")
        board.main(["plan", "--project", str(self.project), "--from", str(pf)])
        errors2 = board.validate_board(self.project, board.load_board(self.project))
        self.assertEqual(errors2, [])

    def test_ready_and_sqlite_sync_and_costs(self) -> None:
        plan = {
            "stages": [{"id": "s1", "name": "Wave", "gate": {"type": "all_accepted"}}],
            "tasks": [
                {"id": "task_a", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/a.md", "writePaths": ["out/a.py"], "deps": []},
                {"id": "task_b", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/b.md", "writePaths": ["out/b.py"], "deps": ["task_a"]},
                {"id": "scout_s", "stage": "s1", "kind": "scout", "model": "p/m", "brief": "tasks/s.md", "writePaths": [], "deps": []},
            ],
        }
        pf = self.project / "plan.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        board.main(["plan", "--project", str(self.project), "--from", str(pf)])

        # Initially task_a and scout_s are ready; task_b is waiting on task_a
        ready = [t["id"] for t in board.get_ready_tasks(board.load_board(self.project))]
        self.assertEqual(set(ready), {"task_a", "scout_s"})

        # Populate SQLite with accepted task_a (explicit cost) and running scout_s (JSONL fallback cost)
        conn = create_jobs_db(self.project)
        res_a = json.dumps({
            "outcome": "success",
            "summary": "built a",
            "costUsd": 0.125,
            "artifacts": [{"path": "out/a.py", "kind": "deliverable", "bytes": 42, "sha256": "abc"}],
        })
        conn.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("job-a", "sess-1", "task_a", 1, "hvf-a", "work", "accepted", "w1", 123, "t1", '["out/a.py"]', "[]", res_a, "ok", 1, 2, 1, 1),
        )
        conn.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("job-s", "sess-1", "scout_s", 1, "hvf-s", "scout", "running", "w2", 124, "t2", "[]", "[]", None, None, 3, 4, 0, 0),
        )
        conn.commit()
        conn.close()

        # Create worker JSONL log with usage.cost for scout_s
        log_dir = self.project / "logs" / "workers" / "sess-1" / "job-s"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "session.jsonl").write_text(
            json.dumps({"message": {"usage": {"cost": {"total": 0.035}}}}) + "\n",
            encoding="utf-8",
        )

        b = board.load_board(self.project)
        stats = board.sync_board(self.project, b)
        self.assertEqual(stats["activeSlots"], 1)
        self.assertAlmostEqual(stats["totalCostUsd"], 0.16, places=4)
        ready_after = [t["id"] for t in board.get_ready_tasks(b)]
        self.assertEqual(ready_after, ["task_b"])

    def test_gate_blocked_and_resume(self) -> None:
        plan = {
            "stages": [
                {"id": "s1", "name": "Authors", "gate": {"type": "min_success", "min": 2}},
                {"id": "s2", "name": "Files", "gate": {"type": "files_exist", "globs": ["out/*.mp4"]}},
            ],
            "tasks": [
                {"id": "task_a", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/a.md", "writePaths": ["out/a.py"], "deps": []},
                {"id": "task_b", "stage": "s1", "kind": "work", "model": "p/m", "brief": "tasks/b.md", "writePaths": ["out/b.py"], "deps": []},
            ],
        }
        pf = self.project / "plan.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        board.main(["plan", "--project", str(self.project), "--from", str(pf)])
        board.main(["accept", "task_a", "--project", str(self.project)])

        # Gate s1 requires min_success=2 -> should return exit 2 and write blocked.json + alarm.log
        rc = board.main(["gate", "--project", str(self.project), "--stage", "s1"])
        self.assertEqual(rc, 2)
        bp = board.blocked_path(self.project)
        self.assertTrue(bp.is_file())
        bdata = json.loads(bp.read_text(encoding="utf-8"))
        self.assertEqual(bdata["state"], "WAITING")
        self.assertEqual(bdata["stage"], "s1")
        self.assertTrue(board.alarm_path(self.project).is_file())

        # Resume moves blocked.json -> previous-blocked.json
        rc_res = board.main(["resume", "--project", str(self.project), "--reason", "Retrying task_b"])
        self.assertEqual(rc_res, 0)
        self.assertFalse(bp.is_file())
        self.assertTrue(board.prev_blocked_path(self.project).is_file())

        # Accept task_b -> gate s1 now passes (exit 0)
        board.main(["accept", "task_b", "--project", str(self.project)])
        rc2 = board.main(["gate", "--project", str(self.project), "--stage", "s1"])
        self.assertEqual(rc2, 0)

        # Gate s2 files_exist -> fails until non-empty mp4 exists
        rc3 = board.main(["gate", "--project", str(self.project), "--stage", "s2"])
        self.assertEqual(rc3, 2)
        (self.project / "out").mkdir(exist_ok=True)
        (self.project / "out" / "final.mp4").write_bytes(b"fake-mp4-data")
        rc4 = board.main(["gate", "--project", str(self.project), "--stage", "s2"])
        self.assertEqual(rc4, 0)

    def test_limits_clamped_to_16(self) -> None:
        rc = board.main(["limits", "--project", str(self.project), "--work-limit", "10", "--max-active", "12", "--max-work", "10"])
        self.assertEqual(rc, 0)
        cfg = json.loads(board.config_path(self.project).read_text(encoding="utf-8"))
        self.assertEqual(cfg["maxActive"], 12)
        self.assertEqual(cfg["maxWork"], 10)
        with self.assertRaises(SystemExit):
            board.main(["limits", "--project", str(self.project), "--max-active", "17"])

    def test_scaffold_policy_and_revision_gates(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            (proj / "tasks").mkdir(parents=True)
            (proj / "tasks" / "w.md").write_text("# work\n", encoding="utf-8")
            rc = board.main([
                "init", str(proj), "--preset", "code2video", "--scaffold",
                "--hold-after-lead", "--hold-before-final",
            ])
            self.assertEqual(rc, 0)
            b = board.load_board(proj)
            stage_ids = [s["id"] for s in b["stages"]]
            self.assertEqual(
                stage_ids,
                ["s0_research", "s1_lead", "s1_lead_hold", "s1b_data", "s2_wave", "s3_judge", "s4_integrate_fix", "s4_final_hold", "s5_qa"],
            )
            self.assertEqual(b["policy"]["research"], True)
            self.assertEqual(b["policy"]["dataCandidates"], 2)
            self.assertEqual(b["policy"]["candidates"], 3)
            self.assertEqual(b["policy"]["judge"], True)
            self.assertEqual(b["policy"]["minRevisions"], 2)
            self.assertEqual(b["policy"]["maxRevisions"], 3)
            data_stage = next(s for s in b["stages"] if s["id"] == "s1b_data")
            self.assertEqual(data_stage["gate"], {"type": "min_success", "min": 2, "perGroup": True})
            wave_stage = next(s for s in b["stages"] if s["id"] == "s2_wave")
            self.assertEqual(wave_stage["gate"], {"type": "min_success", "min": 3, "perGroup": True})
            self.assertEqual(next(s for s in b["stages"] if s["id"] == "s1_lead_hold")["gate"]["type"], "manual")
            self.assertEqual(next(s for s in b["stages"] if s["id"] == "s4_final_hold")["gate"]["type"], "manual")

            # Add one work task to s1_lead with only 1 attempt -> default minRevisions=2 must block
            board.main(["add-task", "--project", str(proj), "--id", "lead_1", "--stage", "s1_lead", "--role", "lead", "--kind", "work", "--brief", "tasks/w.md", "--write-paths", "src/contract.py"])
            board.main(["mark-dispatched", "lead_1", "--attempt", "a1", "--project", str(proj)])
            board.main(["accept", "lead_1", "--project", str(proj)])
            self.assertEqual(board.main(["gate", "--project", str(proj), "--stage", "s1_lead"]), 2)

            # Second attempt unlocks minRevisions=2 gate
            board.main(["mark-dispatched", "lead_1", "--attempt", "a2", "--project", str(proj)])
            board.main(["accept", "lead_1", "--project", str(proj)])
            self.assertEqual(board.main(["gate", "--project", str(proj), "--stage", "s1_lead"]), 0)

            # Hitting default maxRevisions=3 on a failed task blocks gate
            board.main(["add-task", "--project", str(proj), "--id", "fix_1", "--stage", "s4_integrate_fix", "--role", "fix", "--kind", "work", "--brief", "tasks/w.md", "--write-paths", "src/fix.py"])
            for idx in ("f1", "f2", "f3"):
                board.main(["mark-dispatched", "fix_1", "--attempt", idx, "--project", str(proj)])
            board.main(["fail", "fix_1", "--reason", "still broken", "--project", str(proj)])
            self.assertEqual(board.main(["gate", "--project", str(proj), "--stage", "s4_integrate_fix"]), 2)
            blocked = json.loads(board.blocked_path(proj).read_text(encoding="utf-8"))
            self.assertIn("maxRevisions (3)", blocked["reason"])

    def test_per_group_min_success_blocks_single_asset_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            (proj / "tasks").mkdir(parents=True)
            (proj / "tasks" / "w.md").write_text("# work\n", encoding="utf-8")
            board.main(["init", str(proj), "--preset", "code2video", "--min-revisions", "1"])

            # 4 distinct ungrouped assets accepted -> MUST FAIL per-group min_success=3
            for name in ("sky", "env", "frog", "pond"):
                board.main(["add-task", "--project", str(proj), "--id", name, "--stage", "s2_wave", "--role", "author", "--kind", "work", "--brief", "tasks/w.md", "--write-paths", f"src/{name}.py"])
                board.main(["accept", name, "--project", str(proj)])
            self.assertEqual(board.main(["gate", "--project", str(proj), "--stage", "s2_wave"]), 2)
            blocked = json.loads(board.blocked_path(proj).read_text(encoding="utf-8"))
            self.assertIn("per-group min_success=3", blocked["reason"])

            # Fresh board with properly grouped 3 candidates per asset -> PASSES
            proj2 = proj / "grouped"
            (proj2 / "tasks").mkdir(parents=True)
            (proj2 / "tasks" / "w.md").write_text("# work\n", encoding="utf-8")
            board.main(["init", str(proj2), "--preset", "code2video", "--min-revisions", "1"])
            for grp in ("sky", "env"):
                for suf in ("a", "b", "c"):
                    tid = f"{grp}_{suf}"
                    board.main(["add-task", "--project", str(proj2), "--id", tid, "--stage", "s2_wave", "--group", grp, "--role", "author", "--kind", "work", "--brief", "tasks/w.md", "--write-paths", f"src/{tid}.py"])
                    board.main(["accept", tid, "--project", str(proj2)])
            self.assertEqual(board.main(["gate", "--project", str(proj2), "--stage", "s2_wave"]), 0)


if __name__ == "__main__":
    unittest.main()
