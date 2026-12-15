from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))

import collect as collect_mod
from jotarium_adapter import JotariumAdapter, JotariumAdapterError

NOW = datetime(2026, 12, 15, 2, 0, 0, tzinfo=timezone.utc)
FIXTURE_JOTARIUM = ROOT / "tests" / "fixtures" / "teamboard" / "jotarium.json"


def at(minutes_ago: float) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def make_worker(
    name: str = "dev-a",
    *,
    status: str = "working",
    agent: str = "opencode",
    cwd: str | None = None,
    status_at: datetime | None = None,
) -> dict:
    return {
        "name": name,
        "agent": agent,
        "terminal": "t1",
        "cwd": cwd or r"C:\Users\caspe\Documents\Projects\projA",
        "status": status,
        "turn": 1,
        "title": "",
        "team": "dev",
        "role": name.split("-", 1)[1],
        "status_ms": int((status_at or at(300)).timestamp() * 1000),
    }


def make_root(tmp: Path, name: str = "projA") -> tuple[Path, Path]:
    base = tmp / "Projects" / name
    hx = base / ".hx"
    (hx / "briefs").mkdir(parents=True, exist_ok=True)
    return base, hx


def write_brief(
    base: Path,
    hx: Path,
    ref: str,
    title: str = "A useful task",
    *,
    progress_line: str | None = None,
) -> Path:
    path = hx / "briefs" / f"{ref}.md"
    text = (
        f"[team from dev-lead] Read {path} and do exactly that.\n\n"
        f"Jotarium: {ref}\n\n# {title}\n\n## Goal\nx\n"
    )
    if progress_line:
        text += f"\n{progress_line}\n"
    path.write_text(text, encoding="utf-8")
    return path


def write_outbox(
    hx: Path,
    sender: str,
    target: str,
    body: str,
    *,
    state: str = "delivered",
    created_at: datetime,
    delivered_at: datetime | None = None,
    record_id: str | None = None,
) -> Path:
    sender_dir = sender.replace("-", "__")
    folder = hx / "outbox" / sender_dir
    folder.mkdir(parents=True, exist_ok=True)
    rid = record_id or f"{sender}-{created_at.timestamp()}"
    path = folder / f"{rid}.json"
    record = {
        "id": rid,
        "sender": sender,
        "target": target,
        "body": body,
        "text": body,
        "created_at": iso(created_at),
        "updated_at": iso(delivered_at or created_at),
        "state": state,
        "delivered": state == "delivered",
        "delivered_at": iso(delivered_at) if delivered_at is not None else None,
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def deliver_brief(
    base: Path,
    hx: Path,
    ref: str,
    *,
    worker: str = "dev-a",
    minutes_ago: float,
    state: str = "delivered",
    title: str = "A useful task",
    progress_line: str | None = None,
    sender: str = "dev-lead",
) -> Path:
    brief = write_brief(base, hx, ref, title, progress_line=progress_line)
    when = at(minutes_ago)
    write_outbox(
        hx,
        sender,
        worker,
        f"New brief: read {brief} and do exactly that.",
        state=state,
        created_at=when - timedelta(seconds=5),
        delivered_at=when if state == "delivered" else None,
        record_id=f"brief-{ref}-{state}",
    )
    return brief


def report(
    hx: Path,
    worker: str,
    *,
    minutes_ago: float,
    state: str = "accepted",
    record_id: str = "report",
) -> None:
    when = at(minutes_ago)
    write_outbox(
        hx,
        worker,
        "dev-lead",
        f"[team report from {worker}] STATUS: done. WHY: test.",
        state=state,
        created_at=when,
        delivered_at=when if state == "delivered" else None,
        record_id=f"{record_id}-{minutes_ago}",
    )


class BindingRules(unittest.TestCase):
    def test_brief_then_report_then_new_brief(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [make_worker("dev-a")]
            deliver_brief(base, hx, "Q-101", minutes_ago=20)

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-101")
            self.assertEqual(worker["progress"]["source"], "inferred")
            self.assertEqual(worker["progress"]["stage"], "briefed")
            self.assertEqual(worker["progress"]["percent"], 10)
            self.assertIsNone(worker["last_task"])
            self.assertEqual(worker["last_signal"]["source"], "outbox")

            report(hx, "dev-a", minutes_ago=10)
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertIsNone(worker["task"])
            self.assertIsNone(worker["progress"])
            self.assertEqual(worker["last_task"]["ref"], "Q-101")
            self.assertEqual(worker["last_task"]["ended_by"], "report")
            self.assertEqual(worker["last_task"]["progress"]["stage"], "reported")
            self.assertEqual(worker["last_task"]["progress"]["percent"], 100)

            deliver_brief(base, hx, "Q-102", minutes_ago=4)
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-102")
            self.assertIsNone(worker["last_task"])
            self.assertEqual(worker["progress"]["stage"], "briefed")

            deliver_brief(base, hx, "Q-103", minutes_ago=1, state="queued-busy")
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-102", "a queued brief is not delivered yet")

    def test_checkpoint_ends_task(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [make_worker("dev-a")]
            deliver_brief(base, hx, "Q-201", minutes_ago=15)
            checkpoints = hx / "checkpoints"
            checkpoints.mkdir()
            checkpoint = checkpoints / "Q-201.md"
            checkpoint.write_text("# Checkpoint: Q-201\n", encoding="utf-8")
            ts = at(3).timestamp()
            os.utime(checkpoint, (ts, ts))

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertIsNone(worker["task"])
            self.assertEqual(worker["last_task"]["ref"], "Q-201")
            self.assertEqual(worker["last_task"]["ended_by"], "checkpoint")
            self.assertEqual(worker["last_task"]["progress"]["stage"], "reported")

    def test_report_before_brief_does_not_end_it(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [make_worker("dev-a")]
            deliver_brief(base, hx, "Q-211", minutes_ago=10)
            report(hx, "dev-a", minutes_ago=20, record_id="old")

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-211")
            self.assertIsNone(worker["last_task"])


class ProgressRules(unittest.TestCase):
    def test_progress_line_newest_valid_wins(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [make_worker("dev-a")]
            deliver_brief(base, hx, "Q-301", minutes_ago=20)
            progress = base / ".artifacts" / "Q-301" / "PROGRESS.md"
            progress.parent.mkdir(parents=True)
            progress.write_text(
                "# Q-301 progress\n\nProgress: 35% halfway\nProgress: 70% almost done\nProgress: 150% nonsense\n",
                encoding="utf-8",
            )
            ts = at(4).timestamp()
            os.utime(progress, (ts, ts))

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(
                worker["progress"],
                {"percent": 70, "source": "reported", "note": "almost done"},
            )
            self.assertEqual(worker["last_signal"]["source"], "progress")
            self.assertEqual(worker["last_signal"]["age_minutes"], 4)

    def test_progress_file_without_line_is_inferred_started(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [make_worker("dev-a")]
            deliver_brief(
                base,
                hx,
                "Q-401",
                minutes_ago=20,
                progress_line="Progress: .artifacts/Q-401/PROGRESS.md",
            )
            progress = base / ".artifacts" / "Q-401" / "PROGRESS.md"
            progress.parent.mkdir(parents=True)
            progress.write_text("# Q-401 progress\n\nStill exploring.\n", encoding="utf-8")
            ts = at(6).timestamp()
            os.utime(progress, (ts, ts))

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["progress"]["source"], "inferred")
            self.assertEqual(worker["progress"]["stage"], "started")
            self.assertEqual(worker["progress"]["percent"], 50)

    def test_hc_turn_change_is_a_heartbeat_signal(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-402", minutes_ago=30)
            workers = [make_worker("dev-a", status_at=at(2))]
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["last_signal"]["source"], "hc")
            self.assertEqual(worker["last_signal"]["age_minutes"], 2)


class HeadlessAndStaleRules(unittest.TestCase):
    def test_routing_decision_without_outcome_and_active_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            decisions = [
                {"kind": "decision", "decision_id": "d-open", "task_id": "Q-501", "ts": iso(at(25)),
                 "result": {"worker": "opencode", "model": "m", "method": "ocrun"}},
                {"kind": "decision", "decision_id": "d-closed", "task_id": "Q-502", "ts": iso(at(25)),
                 "result": {"worker": "opencode"}},
                {"kind": "outcome", "decision_id": "d-closed", "task_id": "Q-502", "ts": iso(at(20)),
                 "ok": True, "worker": "opencode"},
                {"kind": "decision", "decision_id": "d-stale", "task_id": "Q-503", "ts": iso(at(30 * 60)),
                 "result": {"worker": "opencode"}},
                {"kind": "decision", "decision_id": "d-ghost", "task_id": "Q-505", "ts": iso(at(15)),
                 "result": {"worker": "codex"}},
                {"kind": "outcome", "decision_id": "d-other", "task_id": "Q-505", "ts": iso(at(14)),
                 "ok": False, "worker": "devin"},
                {"kind": "decision", "decision_id": "d-run-dedupe", "task_id": "Q-504", "ts": iso(at(5)),
                 "result": {"worker": "codex"}},
            ]
            (hx / "routing.jsonl").write_text(
                "\n".join(json.dumps(row) for row in decisions) + "\n", encoding="utf-8"
            )
            run_dir = hx / "runs" / "hx-20261215-013000"
            run_dir.mkdir(parents=True)
            prompt = run_dir / "prompt.md"
            prompt.write_text(
                "You are ocrun-devin-hx-20261215-013000, a one-off worker.\n\nJotarium: Q-504\n",
                encoding="utf-8",
            )
            prompt_ts = at(8).timestamp()
            os.utime(prompt, (prompt_ts, prompt_ts))
            write_brief(base, hx, "Q-504", "Rename the Gilded rarity slot everywhere")
            progress = base / ".artifacts" / "Q-504" / "PROGRESS.md"
            progress.parent.mkdir(parents=True)
            progress.write_text("# Q-504 progress\n\nProgress: 60% renaming files\n", encoding="utf-8")
            progress_ts = at(2).timestamp()
            os.utime(progress, (progress_ts, progress_ts))

            finished_dir = hx / "runs" / "hx-20261215-013100"
            finished_dir.mkdir(parents=True)
            finished_prompt = finished_dir / "prompt.md"
            finished_prompt.write_text(
                "You are ocrun-devin-hx-20261215-013100, a one-off worker.\n\nJotarium: Q-506\n",
                encoding="utf-8",
            )
            os.utime(finished_prompt, (at(12).timestamp(), at(12).timestamp()))
            write_brief(base, hx, "Q-506", "Finished headless task")
            final = finished_dir / "final.md"
            final.write_text("done\n", encoding="utf-8")
            os.utime(final, (at(5).timestamp(), at(5).timestamp()))

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[make_worker("dev-a")])
            refs = {entry["task"]["ref"]: entry for entry in board["headless_runs"]}
            self.assertEqual(set(refs), {"Q-501", "Q-504", "Q-506"})
            self.assertEqual(refs["Q-501"]["worker"], "opencode")
            self.assertEqual(refs["Q-501"]["source"], "routing")
            self.assertEqual(refs["Q-501"]["progress"]["source"], "inferred")
            self.assertEqual(refs["Q-501"]["progress"]["stage"], "started")
            self.assertEqual(refs["Q-504"]["worker"], "devin")
            self.assertEqual(refs["Q-504"]["source"], "run-dir")
            self.assertEqual(refs["Q-504"]["state"], "running")
            self.assertEqual(refs["Q-504"]["task"]["title"], "Rename the Gilded rarity slot everywhere")
            self.assertEqual(refs["Q-504"]["progress"]["percent"], 60)
            self.assertEqual(refs["Q-504"]["progress"]["source"], "reported")
            self.assertEqual(refs["Q-504"]["last_signal"]["source"], "progress")
            self.assertEqual(refs["Q-504"]["last_signal"]["age_minutes"], 2)
            self.assertEqual(refs["Q-506"]["worker"], "devin")
            self.assertEqual(refs["Q-506"]["state"], "finished")
            self.assertEqual(refs["Q-506"]["progress"]["stage"], "reported")
            self.assertEqual(refs["Q-506"]["last_signal"]["source"], "outcome")
            self.assertEqual(refs["Q-506"]["last_signal"]["age_minutes"], 5)

    def test_stale_rows_hidden_except_live_hold(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base_a, hx_a = make_root(tmp, "projA")
            base_b, hx_b = make_root(tmp, "projB")
            base_c, hx_c = make_root(tmp, "projC")
            deliver_brief(base_a, hx_a, "Q-601", worker="dev-a", minutes_ago=30 * 60)
            deliver_brief(base_b, hx_b, "Q-602", worker="dev-b", minutes_ago=30 * 60)
            report(hx_b, "dev-b", minutes_ago=29 * 60, record_id="old")
            deliver_brief(base_c, hx_c, "Q-603", worker="dev-c", minutes_ago=4 * 60)
            report(hx_c, "dev-c", minutes_ago=120, record_id="recent")
            workers = [
                make_worker("dev-a", status_at=at(5)),
                make_worker("dev-b", status="idle", status_at=at(300)),
                make_worker("dev-c", status="idle", status_at=at(300)),
            ]
            board = collect_mod.collect(now=NOW, roots=[hx_a, hx_b, hx_c], hc_workers=workers)
            by_name = {row["name"]: row for row in board["workers"]}
            self.assertEqual(by_name["dev-a"]["task"]["ref"], "Q-601", "a live worker holds it")
            self.assertEqual(by_name["dev-a"]["last_signal"]["source"], "hc")
            self.assertIsNone(by_name["dev-b"]["task"])
            self.assertIsNone(by_name["dev-b"]["last_task"], "ended task older than 24h is dropped")
            self.assertIsNone(by_name["dev-c"]["task"])
            self.assertEqual(by_name["dev-c"]["last_task"]["ref"], "Q-603")


class CollectorCliAndReadOnly(unittest.TestCase):
    def _snapshot(self, root: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    def test_collect_reads_only_and_cli_writes_out(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            projects = tmp / "Projects"
            base, hx = make_root(tmp, "projA")
            worktrees = tmp / "Worktrees"
            worktrees.mkdir()
            deliver_brief(base, hx, "Q-701", minutes_ago=7)
            workers = [make_worker("dev-a", status_at=at(30))]
            hc_json = tmp / "hc.json"
            hc_json.write_text(json.dumps({"workers": workers}), encoding="utf-8")
            before = self._snapshot(hx)
            collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            self.assertEqual(self._snapshot(hx), before, "collector must not write into .hx")

            out = tmp / "out" / "board.json"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(ROOT / "tools" / "teamboard" / "collect.py"),
                    "--out",
                    str(out),
                    "--projects-root",
                    str(projects),
                    "--worktrees-root",
                    str(worktrees),
                    "--hc-json",
                    str(hc_json),
                    "--now",
                    iso(NOW),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(ROOT),
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(out.is_file())
            board = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(board["workers"][0]["task"]["ref"], "Q-701")
            self.assertEqual(board["jotarium"]["mode"], "off")
            self.assertEqual(self._snapshot(hx), before)

            inside = hx / "board.json"
            refused = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(ROOT / "tools" / "teamboard" / "collect.py"),
                    "--out",
                    str(inside),
                    "--projects-root",
                    str(projects),
                    "--worktrees-root",
                    str(worktrees),
                    "--hc-json",
                    str(hc_json),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(ROOT),
                timeout=60,
            )
            self.assertEqual(refused.returncode, 2)
            self.assertFalse(inside.exists())

    def test_fixture_adapter_enriches_title_parent_chain_and_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-1838", minutes_ago=6, title="Brief title")
            adapter = JotariumAdapter.fixture(FIXTURE_JOTARIUM)
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[make_worker("dev-a")], adapter=adapter
            )
            task = board["workers"][0]["task"]
            self.assertEqual(task["title"], "Rename the Gilded rarity slot everywhere")
            self.assertEqual(task["title_source"], "jotarium")
            self.assertEqual(
                [part["ref"] for part in task["parent_chain"]], ["P-20", "Q-1817"]
            )
            self.assertEqual(len(task["blockers_waiting_on_creator"]), 1)
            self.assertEqual(task["blockers_waiting_on_creator"][0]["kind"], "decide")
            self.assertEqual(board["jotarium"]["mode"], "fixture")
            self.assertTrue(board["jotarium"]["ok"])

    def test_history_lists_finished_work_newest_first_for_seven_days(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-801", minutes_ago=180, title="Finished task")
            report(hx, "dev-a", minutes_ago=120, record_id="hist")
            checkpoints = hx / "checkpoints"
            checkpoints.mkdir()
            checkpoint = checkpoints / "Q-801.md"
            checkpoint.write_text("# Checkpoint: Q-801\n\n## Owner\ndev-a\n\n## Objective\nship it\n", encoding="utf-8")
            os.utime(checkpoint, (at(90).timestamp(), at(90).timestamp()))
            old_checkpoint = checkpoints / "Q-800.md"
            old_checkpoint.write_text("# Checkpoint: Q-800\n\n## Owner\ndev-a\n", encoding="utf-8")
            os.utime(old_checkpoint, (at(8 * 24 * 60).timestamp(), at(8 * 24 * 60).timestamp()))
            routing = [
                {"kind": "decision", "decision_id": "d1", "task_id": "Q-802", "ts": iso(at(60)),
                 "result": {"worker": "devin"}},
                {"kind": "outcome", "decision_id": "d1", "task_id": "Q-802", "ts": iso(at(30)),
                 "ok": True, "worker": "devin", "title": "headless job"},
            ]
            (hx / "routing.jsonl").write_text(
                "\n".join(json.dumps(row) for row in routing) + "\n", encoding="utf-8"
            )
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[make_worker("dev-a")])
            self.assertEqual(board["history_days"], 7)
            entries = board["history"]
            self.assertEqual(len(entries), 3)
            self.assertEqual([item["source"] for item in entries], ["routing", "checkpoint", "report"])
            self.assertTrue(all(item["at"] >= iso(at(7 * 24 * 60)) for item in entries))
            by_source = {item["source"]: item for item in entries}
            self.assertEqual(by_source["report"]["worker"], "dev-a")
            self.assertEqual(by_source["report"]["ref"], "Q-801")
            self.assertEqual(by_source["report"]["title"], "Finished task")
            self.assertEqual(by_source["report"]["summary"], "reported done")
            self.assertEqual(by_source["checkpoint"]["worker"], "dev-a")
            self.assertIn("ship it", by_source["checkpoint"]["summary"])
            self.assertEqual(by_source["checkpoint"]["project"], "projA")
            self.assertEqual(by_source["routing"]["worker"], "devin")
            self.assertEqual(by_source["routing"]["ref"], "Q-802")
            self.assertEqual(by_source["routing"]["summary"], "headless run finished")

    def test_adapter_error_falls_back_to_brief_title(self) -> None:
        def broken(name: str, payload: dict) -> dict:
            raise JotariumAdapterError("Jotarium is not reachable")

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-702", minutes_ago=6, title="Brief title")
            adapter = JotariumAdapter(broken, "live")
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[make_worker("dev-a")], adapter=adapter
            )
            task = board["workers"][0]["task"]
            self.assertEqual(task["title"], "Brief title")
            self.assertEqual(task["title_source"], "brief")
            self.assertFalse(board["jotarium"]["ok"])
            self.assertTrue(board["jotarium"]["errors"])


if __name__ == "__main__":
    unittest.main()
