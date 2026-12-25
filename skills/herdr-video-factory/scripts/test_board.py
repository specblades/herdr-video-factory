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
        rc = board.main(["init", str(self.project), "--preset", "code2video", "--title", "Demo"])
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


if __name__ == "__main__":
    unittest.main()
