from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import chdir
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))
sys.path.insert(0, str(ROOT))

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
    session_id: str | None = None,
) -> Path:
    sender_dir = sender.replace("-", "__")
    folder = hx / "outbox" / sender_dir
    folder.mkdir(parents=True, exist_ok=True)
    rid = record_id or f"{sender}-{created_at.timestamp()}"
    path = folder / f"{rid}.json"
    record = {
        "id": rid,
        "session_id": session_id,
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
    pickup: dict | None = None,
) -> Path:
    brief = write_brief(base, hx, ref, title, progress_line=progress_line)
    when = at(minutes_ago)
    body = f"New brief: read {brief.relative_to(base)} and do exactly that."
    if pickup is not None:
        pickup.update(agent="codex", session_id=str(uuid.uuid4()), status_ms=int(when.timestamp() * 1000))
        body = f"[team from {sender}] {body}"
        sessions = base / "sessions"
        sessions.mkdir(exist_ok=True)
        path = sessions / f"rollout-{pickup['session_id']}.jsonl"
        events = [
            ("session_meta", {"id": pickup["session_id"]}),
            ("event_msg", {"type": "task_started", "turn_id": "current"}),
            ("response_item", {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": f'<hc from="t1">{body}</hc>'}
            ]}),
        ]
        path.write_text("".join(json.dumps(dict(timestamp=iso(when), type=t, payload=data)) + "\n"
                                for t, data in events), encoding="utf-8")
    write_outbox(
        hx,
        sender,
        worker,
        body,
        state=state,
        created_at=when - timedelta(seconds=5),
        delivered_at=when if state == "delivered" else None,
        record_id=uuid.uuid4().hex,
        session_id=pickup["session_id"] if pickup is not None else None,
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


class PickupCase(unittest.TestCase):
    def bind(self, base: Path) -> dict:
        env = mock.patch.dict(os.environ, {"HX_CODEX_SESSIONS_DIR": str(base / "sessions")})
        env.start()
        self.addCleanup(env.stop)
        return make_worker("dev-a", agent="codex")


class BindingRules(PickupCase):
    def test_brief_then_report_then_new_brief(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [self.bind(base)]
            deliver_brief(base, hx, "Q-101", minutes_ago=20, pickup=workers[0])

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-101")
            self.assertIsNone(worker["progress"])
            self.assertIsNone(worker["last_task"])
            self.assertEqual(worker["last_signal"]["source"], "outbox")

            report(hx, "dev-a", minutes_ago=10)
            workers[0]["status"] = "idle"
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertIsNone(worker["task"])
            self.assertIsNone(worker["progress"])
            self.assertEqual(worker["last_task"]["ref"], "Q-101")
            self.assertEqual(worker["last_task"]["ended_by"], "report")
            self.assertIsNone(worker["last_task"]["progress"])

            workers[0]["status"] = "working"
            deliver_brief(base, hx, "Q-102", minutes_ago=4, pickup=workers[0])
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-102")
            self.assertIsNone(worker["last_task"])
            self.assertIsNone(worker["progress"])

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
            self.assertIsNone(worker["last_task"]["progress"])

    def test_report_before_brief_does_not_end_it(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [self.bind(base)]
            deliver_brief(base, hx, "Q-211", minutes_ago=10, pickup=workers[0])
            report(hx, "dev-a", minutes_ago=20, record_id="old")

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            worker = board["workers"][0]
            self.assertEqual(worker["task"]["ref"], "Q-211")
            self.assertIsNone(worker["last_task"])


class ProgressRules(PickupCase):
    def test_progress_line_newest_valid_wins(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [self.bind(base)]
            deliver_brief(base, hx, "Q-301", minutes_ago=20, pickup=workers[0])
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

    def test_progress_file_without_line_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            workers = [self.bind(base)]
            deliver_brief(
                base,
                hx,
                "Q-401",
                pickup=workers[0],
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
            self.assertEqual(worker["task"]["ref"], "Q-401")
            self.assertIsNone(worker["progress"])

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
            self.assertEqual(set(refs), {"Q-504", "Q-506"})
            self.assertNotIn("Q-501", refs, "a route decision alone is not a headless run")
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

    def test_working_pane_does_not_revive_stale_brief(self) -> None:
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
            self.assertIsNone(by_name["dev-a"]["task"])
            self.assertEqual(by_name["dev-a"]["last_signal"]["source"], "hc")
            self.assertIsNone(by_name["dev-b"]["task"])
            self.assertIsNone(by_name["dev-b"]["last_task"], "ended task older than 24h is dropped")
            self.assertIsNone(by_name["dev-c"]["task"])
            self.assertEqual(by_name["dev-c"]["last_task"]["ref"], "Q-603")


class AgentRowsAndPlainHistory(unittest.TestCase):
    def test_agents_first_rows_working_idle_offline_and_details(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(
                base,
                hx,
                "Q-1843",
                worker="dev-opencode",
                minutes_ago=30,
                title="Brief title",
                progress_line="Progress: .artifacts/Q-1843/PROGRESS.md",
            )
            progress = base / ".artifacts" / "Q-1843" / "PROGRESS.md"
            progress.parent.mkdir(parents=True)
            progress.write_text("# Q-1843 progress\n\nProgress: 40% halfway\n", encoding="utf-8")
            os.utime(progress, (at(5).timestamp(), at(5).timestamp()))

            active_dir = hx / "runs" / "hx-20261215-013000"
            active_dir.mkdir(parents=True)
            active_prompt = active_dir / "prompt.md"
            active_prompt.write_text(
                "You are ocrun-devin-hx-20261215-013000, a one-off worker.\n\nJotarium: Q-1838\n",
                encoding="utf-8",
            )
            os.utime(active_prompt, (at(10).timestamp(), at(10).timestamp()))

            finished_dir = hx / "runs" / "hx-20261215-013100"
            finished_dir.mkdir(parents=True)
            finished_prompt = finished_dir / "prompt.md"
            finished_prompt.write_text(
                "You are ocrun-devin-hx-20261215-013100, a one-off worker.\n\nJotarium: Q-1836\n",
                encoding="utf-8",
            )
            os.utime(finished_prompt, (at(20).timestamp(), at(20).timestamp()))
            final = finished_dir / "final.md"
            final.write_text("done\n", encoding="utf-8")
            os.utime(final, (at(12).timestamp(), at(12).timestamp()))

            workers = [
                make_worker("dev-opencode", status="working", status_at=at(2)),
                make_worker("dev-codex", status="idle", status_at=at(120)),
            ]
            board = collect_mod.collect(
                now=NOW,
                roots=[hx],
                hc_workers=workers,
                adapter=JotariumAdapter.fixture(FIXTURE_JOTARIUM),
            )
            by_id = {agent["id"]: agent for agent in board["agents"]}
            opencode = by_id["dev-opencode"]
            self.assertEqual(opencode["label"], "opencode")
            self.assertEqual(opencode["status"], "working")
            self.assertEqual(opencode["status_word"], "Working")
            self.assertEqual(opencode["project"], "projA")
            self.assertIsNone(opencode["task"])
            self.assertIsNone(opencode["started_at"])
            self.assertIsNone(opencode["progress"])
            self.assertIn("dev-opencode", opencode["aliases"])

            codex = by_id["dev-codex"]
            self.assertEqual(codex["status"], "idle")
            self.assertEqual(codex["status_word"], "Idle")
            self.assertIsNone(codex["task"])
            for name in ("dev-lead", "dev-devin"):
                self.assertEqual(by_id[name]["status"], "offline")
                self.assertEqual(by_id[name]["status_word"], "Offline")

            headless = [agent for agent in board["agents"] if agent["kind"] == "headless"]
            self.assertEqual(len(headless), 2)
            running = next(agent for agent in headless if agent["run_id"] == "ocrun-devin-hx-20261215-013000")
            finished = next(agent for agent in headless if agent["run_id"] == "ocrun-devin-hx-20261215-013100")
            self.assertEqual(running["status_word"], "Working")
            self.assertEqual(running["task"]["ref"], "Q-1838")
            self.assertTrue(running["task"]["title"])
            self.assertEqual(finished["status_word"], "Offline")
            self.assertEqual(finished["last_task"]["ref"], "Q-1836")
            self.assertTrue(finished["label"].endswith("(headless)"))

    def test_report_sentence_uses_jotarium_title_without_message_prose(self) -> None:
        def query(name: str, payload: dict) -> dict:
            if name == "listItems":
                return {
                    "items": [
                        {
                            "ref": "Q-910",
                            "title": "Fixed hx holding briefs for idle workers",
                            "path": [],
                        }
                    ],
                    "nextCursor": None,
                }
            if name == "getItem":
                return {
                    "item": {
                        "ref": "Q-910",
                        "title": "Fixed hx holding briefs for idle workers",
                        "status": "done",
                    }
                }
            raise AssertionError("unexpected query " + name)

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(
                base,
                hx,
                "Q-910",
                worker="dev-opencode",
                minutes_ago=90,
                title="Brief title",
            )
            write_outbox(
                hx,
                "dev-opencode",
                "dev-lead",
                "[team report from dev-opencode] GOAL: x. STATUS: done. WHY: hx now reads the screen before queueing. CHANGED: hx/say.py. TESTS: 3 passed. NOTES: none.",
                state="accepted",
                created_at=at(60),
            )
            board = collect_mod.collect(
                now=NOW,
                roots=[hx],
                hc_workers=[make_worker("dev-opencode")],
                adapter=JotariumAdapter(query, "live"),
            )
            entry = next(item for item in board["history"] if item["source"] == "report")
            self.assertEqual(entry["ref"], "Q-910")
            self.assertEqual(entry["title"], "Fixed hx holding briefs for idle workers")
            self.assertIsNone(entry["why"])
            self.assertNotIn("hx now reads the screen", json.dumps(board))
            self.assertTrue(entry["summary"].startswith("Fixed hx holding briefs for idle workers. Done, "))
            self.assertNotIn("reported done", entry["summary"])

    def test_report_matches_latest_brief_even_when_body_mentions_older_ref(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-920", worker="dev-opencode", minutes_ago=120, title="Older task")
            deliver_brief(base, hx, "Q-921", worker="dev-opencode", minutes_ago=90, title="Newer task")
            write_outbox(
                hx,
                "dev-opencode",
                "dev-lead",
                "[team report from dev-opencode] STATUS: done. WHY: mentions Q-920 as history.",
                state="accepted",
                created_at=at(60),
            )
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[make_worker("dev-opencode")]
            )
            entry = next(item for item in board["history"] if item["source"] == "report")
            self.assertEqual(entry["ref"], "Q-921")
            self.assertEqual(entry["title"], "Newer task")
            self.assertTrue(entry["summary"].startswith("Newer task. Done, "))
            self.assertNotIn("mentions Q-920", json.dumps(board))

    def test_report_without_why_uses_jotarium_closing_comment(self) -> None:
        calls: list[tuple[str, dict]] = []

        def query(name: str, payload: dict) -> dict:
            calls.append((name, dict(payload)))
            if name == "listItems":
                return {
                    "items": [{"ref": "Q-930", "title": "Closed by comment task", "path": []}],
                    "nextCursor": None,
                }
            if name == "getItem":
                return {
                    "item": {"ref": "Q-930", "title": "Closed by comment task", "status": "done"},
                    "comments": [
                        {
                            "author": "agent:OpenCode",
                            "kind": "note",
                            "body": "Closing comment explains the fix.",
                            "createdAt": "2026-12-15T01:00:00Z",
                        },
                        {
                            "author": "human",
                            "kind": "decision",
                            "body": "Creator later comment.",
                            "createdAt": "2026-12-15T01:30:00Z",
                        },
                    ],
                }
            raise AssertionError("unexpected query " + name)

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(base, hx, "Q-930", worker="dev-opencode", minutes_ago=90, title="Brief title")
            write_outbox(
                hx,
                "dev-opencode",
                "dev-lead",
                "[team report from dev-opencode] STATUS: done. CHANGED: x.",
                state="accepted",
                created_at=at(60),
            )
            board = collect_mod.collect(
                now=NOW,
                roots=[hx],
                hc_workers=[make_worker("dev-opencode")],
                adapter=JotariumAdapter(query, "live"),
            )
            entry = next(item for item in board["history"] if item["source"] == "report")
            self.assertTrue(
                entry["summary"].startswith("Closed by comment task: Closing comment explains the fix. Done, ")
            )
            get_item = next(payload for name, payload in calls if name == "getItem")
            self.assertEqual(get_item.get("include"), ["comments"])


class Q1880ReplayAndHistoryDetail(unittest.TestCase):
    def test_failed_devin_keeps_history_and_forced_opencode_delivery_is_not_pickup(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            write_brief(base, hx, "Q-1846", "Background runs stop only when stuck")
            q1871_title = "Team board round 2: agents first"
            write_brief(base, hx, "Q-1871", q1871_title)
            (hx / "ledger.json").write_text(
                json.dumps(
                    {
                        "rev": 1,
                        "tasks": {
                            "Q-1871": {
                                "id": "Q-1871",
                                "title": q1871_title,
                                "owner": "dev-opencode",
                                "status": "open",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            write_outbox(
                hx,
                "dev-lead",
                "dev-opencode",
                f"New brief: read {hx / 'briefs' / 'Q-1846.md'} and do exactly that.",
                state="delivered",
                created_at=at(30),
                delivered_at=at(20),
                record_id="stale-1846",
            )
            write_outbox(
                hx,
                "dev-lead",
                "dev-opencode",
                f"New brief: read {hx / 'briefs' / 'Q-1871.md'} and do exactly that.",
                state="uncertain",
                created_at=at(4),
                record_id="forced-1871",
            )
            run_dir = hx / "runs" / "hx-20261215-013000"
            run_dir.mkdir(parents=True)
            prompt = run_dir / "prompt.md"
            prompt.write_text(
                "You are ocrun-devin-hx-20261215-013000, a one-off worker.\n\nJotarium: Q-1871\n",
                encoding="utf-8",
            )
            os.utime(prompt, (at(30).timestamp(), at(30).timestamp()))
            final = run_dir / "final.md"
            final.write_text("", encoding="utf-8")
            os.utime(final, (at(10).timestamp(), at(10).timestamp()))
            routing = [
                {
                    "kind": "decision",
                    "decision_id": "d1871",
                    "task_id": "Q-1871",
                    "ts": iso(at(31)),
                    "result": {"worker": "devin", "model": "m", "method": "ocrun-devin"},
                },
                {
                    "kind": "outcome",
                    "decision_id": "d1871",
                    "task_id": "Q-1871",
                    "ts": iso(at(10)),
                    "ok": False,
                    "worker": "devin",
                    "failure": {"kind": "tool", "reason": "idle-timeout"},
                },
            ]
            (hx / "routing.jsonl").write_text(
                "\n".join(json.dumps(row) for row in routing) + "\n", encoding="utf-8"
            )
            workers = [
                make_worker("dev-opencode", status="working", status_at=at(1)),
                make_worker("dev-codex", status="idle", status_at=at(60)),
            ]
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            by_id = {agent["id"]: agent for agent in board["agents"]}
            opencode = by_id["dev-opencode"]
            self.assertEqual(opencode["status"], "working")
            self.assertEqual(opencode["status_word"], "Working")
            self.assertIsNone(opencode["task"])
            self.assertIsNone(opencode["started_at"])

            failed = [
                agent for agent in board["agents"]
                if agent["kind"] == "headless" and agent["run_id"] == "ocrun-devin-hx-20261215-013000"
            ]
            self.assertEqual(len(failed), 1)
            row = failed[0]
            self.assertEqual(row["label"], "devin (headless)")
            self.assertEqual(row["status"], "offline")
            self.assertEqual(row["status_word"], "Offline")
            self.assertEqual(row["last_task"]["ref"], "Q-1871")
            self.assertEqual(row["last_task"]["title"], q1871_title)
            self.assertTrue(row["last_task"]["failed"])
            self.assertEqual(row["last_task"]["state"], "failed")
            self.assertEqual(row["last_task"]["failure"]["reason"], "idle-timeout")
            self.assertIn("failed: idle-timeout", row["last_task"]["progress"]["note"])

    def test_ledger_owner_and_pointer_recipient_both_need_pickup(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            write_brief(base, hx, "Q-1888", "Owned by opencode")
            (hx / "ledger.json").write_text(
                json.dumps(
                    {
                        "rev": 1,
                        "tasks": {
                            "Q-1888": {
                                "id": "Q-1888",
                                "title": "Owned by opencode",
                                "owner": "dev-opencode",
                                "status": "open",
                                "updated": iso(at(1)),
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            write_outbox(
                hx,
                "dev-lead",
                "dev-codex",
                f"New brief: read {hx / 'briefs' / 'Q-1888.md'} and do exactly that.",
                state="delivered",
                created_at=at(5),
                delivered_at=at(4),
                record_id="owner-test",
            )
            workers = [
                make_worker("dev-opencode", status="working", status_at=at(1)),
                make_worker("dev-codex", status="working", status_at=at(1)),
            ]
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=workers)
            by_id = {agent["id"]: agent for agent in board["agents"]}
            self.assertIsNone(by_id["dev-opencode"]["task"])
            self.assertIsNone(by_id["dev-codex"]["task"])

    def test_failed_routing_outcome_without_run_dir_is_not_a_headless_row(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            write_brief(base, hx, "Q-1890", "A failed headless task")
            routing = [
                {
                    "kind": "decision",
                    "decision_id": "d-failed",
                    "task_id": "Q-1890",
                    "ts": iso(at(20)),
                    "result": {"worker": "devin"},
                },
                {
                    "kind": "outcome",
                    "decision_id": "d-failed",
                    "task_id": "Q-1890",
                    "ts": iso(at(6)),
                    "ok": False,
                    "worker": "devin",
                    "failure": {"kind": "tool", "reason": "idle-timeout"},
                },
            ]
            (hx / "routing.jsonl").write_text(
                "\n".join(json.dumps(row) for row in routing) + "\n", encoding="utf-8"
            )
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[make_worker("dev-opencode", status="idle")]
            )
            self.assertEqual([a for a in board["agents"] if a["kind"] == "headless"], [])

    def test_history_entry_keeps_summary_and_adds_short_detail_sentence(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            deliver_brief(
                base, hx, "Q-1891", worker="dev-opencode", minutes_ago=30, title="Short history task"
            )
            write_outbox(
                hx,
                "dev-opencode",
                "dev-lead",
                "[team report from dev-opencode] STATUS: done. WHY: hx reads the screen before queueing.",
                state="accepted",
                created_at=at(10),
                record_id="detail-test",
            )
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[make_worker("dev-opencode")]
            )
            entry = next(item for item in board["history"] if item["source"] == "report")
            self.assertEqual(entry["title"], "Short history task")
            self.assertTrue(entry["summary"].startswith("Short history task. Done, "))
            self.assertTrue(entry["detail"].startswith("Work on Q-1891. Done, "))
            self.assertNotIn("reads the screen before queueing", json.dumps(board))


class Q1884RowFixtures(unittest.TestCase):
    def _adapter(self, titles: dict[str, str], statuses: dict[str, str]):
        calls: list[tuple[str, dict]] = []

        def query(name: str, payload: dict) -> dict:
            calls.append((name, dict(payload)))
            if name == "listItems":
                return {
                    "items": [
                        {"ref": ref, "title": title, "path": []}
                        for ref, title in titles.items()
                    ],
                    "nextCursor": None,
                }
            if name == "getItem":
                ref = str(payload.get("ref") or "")
                return {
                    "item": {
                        "ref": ref,
                        "title": titles.get(ref),
                        "status": statuses.get(ref, "in_progress"),
                    }
                }
            raise AssertionError("unexpected query " + name)

        return JotariumAdapter(query, "live"), calls

    def test_lead_row_ignores_report_pointer_and_stale_or_done_ledger_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            write_brief(base, hx, "Q-1591", "Prune Jotarium tests")
            brief_path = hx / "briefs" / "Q-1591.md"
            (hx / "ledger.json").write_text(
                json.dumps(
                    {
                        "rev": 1,
                        "tasks": {
                            "Q-1591": {
                                "id": "Q-1591",
                                "title": "Prune Jotarium tests that protect nothing",
                                "owner": "dev-lead",
                                "status": "open",
                                "updated": iso(at(120)),
                            },
                            "Q-1592": {
                                "id": "Q-1592",
                                "title": "Old ledger task",
                                "owner": "dev-lead",
                                "status": "open",
                                "updated": iso(at(4 * 24 * 60)),
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            write_outbox(
                hx,
                "dev-opencode",
                "dev-lead",
                f"[team report from dev-opencode] STATUS: blocked. WHY: outside check uses {brief_path} as an example.",
                state="uncertain",
                created_at=at(4 * 24 * 60),
                record_id="q1591-report-pointer",
            )
            lead = make_worker("dev-lead", status="working", agent="claude-code", status_at=at(1))
            lead["title"] = "Kickoff session: live run and team dashboard"
            adapter, _calls = self._adapter(
                {
                    "Q-1591": "Prune Jotarium tests that protect nothing",
                    "Q-1592": "Old ledger task",
                },
                {"Q-1591": "done", "Q-1592": "in_progress"},
            )
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[lead], adapter=adapter
            )
            workers = {row["name"]: row for row in board["workers"]}
            self.assertIsNone(workers["dev-lead"]["task"])
            agents = {row["id"]: row for row in board["agents"]}
            lead_row = agents["dev-lead"]
            self.assertEqual(lead_row["status_word"], "Working")
            self.assertIsNone(lead_row["task"])
            self.assertNotIn(lead["title"], json.dumps(board))
            self.assertFalse(any((row.get("task") or {}).get("ref") in {"Q-1591", "Q-1592"} for row in board["agents"]))

    def test_recent_open_ledger_task_cannot_establish_current_lead_work(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            (hx / "ledger.json").write_text(
                json.dumps(
                    {
                        "rev": 1,
                        "tasks": {
                            "Q-1884": {
                                "id": "Q-1884",
                                "title": "Board fix ledger task",
                                "owner": "dev-lead",
                                "status": "open",
                                "updated": iso(at(2)),
                                "created": iso(at(3)),
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            lead = make_worker("dev-lead", status="working", agent="claude-code", status_at=at(1))
            lead["title"] = "Kickoff session: live run and team dashboard"
            adapter, _calls = self._adapter(
                {"Q-1884": "Board fix 2: ledger task current"},
                {"Q-1884": "in_progress"},
            )
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[lead], adapter=adapter
            )
            worker = next(row for row in board["workers"] if row["name"] == "dev-lead")
            self.assertIsNone(worker["task"])
            self.assertEqual(worker["project_source"], "cwd")
            lead_row = next(row for row in board["agents"] if row["id"] == "dev-lead")
            self.assertIsNone(lead_row["task"])
            self.assertEqual(lead_row["project"], "projA")

    def test_route_decision_alone_is_not_a_headless_row_but_run_dir_is(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            write_brief(base, hx, "Q-1883", "Living World research digest")
            write_brief(base, hx, "Q-1879", "Living World research run")
            routing = [
                {
                    "kind": "decision",
                    "decision_id": "8296cd1f-e644-489e-9353-826af1a1859f",
                    "task_id": "Q-1883",
                    "ts": iso(at(10)),
                    "result": {
                        "worker": "opencode",
                        "model": "deepseek-v4.1-flash",
                        "method": "ocrun",
                    },
                }
            ]
            (hx / "routing.jsonl").write_text(
                "\n".join(json.dumps(row) for row in routing) + "\n", encoding="utf-8"
            )
            run_dir = hx / "runs" / "hx-20261215-013000"
            run_dir.mkdir(parents=True)
            prompt = run_dir / "prompt.md"
            prompt.write_text(
                "You are ocrun-devin-hx-20261215-013000, a one-off worker.\n\nJotarium: Q-1879\n",
                encoding="utf-8",
            )
            os.utime(prompt, (at(5).timestamp(), at(5).timestamp()))
            board = collect_mod.collect(
                now=NOW,
                roots=[hx],
                hc_workers=[make_worker("dev-opencode", status="idle")],
            )
            refs = [(entry["task"]["ref"], entry["run"]) for entry in board["headless_runs"]]
            self.assertEqual(refs, [("Q-1879", "ocrun-devin-hx-20261215-013000")])
            self.assertFalse(any("8296cd1f" in str(row.get("id", "")) for row in board["agents"]))
            self.assertFalse(any((row.get("task") or {}).get("ref") == "Q-1883" for row in board["agents"]))


class Q1889WorkerStatusFixtures(unittest.TestCase):
    def test_pane_transition_keeps_status_separate_from_briefs_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            worker = make_worker(
                "dev-opencode", status="working", agent="opencode", status_at=at(1)
            )
            worker["title"] = "OC | Q-1837 brief implementation"
            deliver_brief(
                base,
                hx,
                "Q-1901",
                worker="dev-opencode",
                minutes_ago=30,
                title="First task",
            )
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[worker])
            row = next(a for a in board["agents"] if a["id"] == "dev-opencode")
            self.assertEqual(row["status_word"], "Working")
            self.assertIsNone(row["task"])
            self.assertIsNone(row["last_task"])

            worker["status"] = "idle"
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[worker])
            row = next(a for a in board["agents"] if a["id"] == "dev-opencode")
            self.assertEqual(row["status"], "idle")
            self.assertEqual(row["status_source"], "pane")
            self.assertIsNone(row["task"])

            report(hx, "dev-opencode", minutes_ago=20, record_id="q1901-report")
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[worker])
            row = next(a for a in board["agents"] if a["id"] == "dev-opencode")
            self.assertEqual(row["status_word"], "Idle")
            self.assertIsNone(row["task"])
            self.assertEqual(row["last_task"]["ref"], "Q-1901")
            self.assertEqual(row["last_task"]["title"], "First task")

            deliver_brief(
                base,
                hx,
                "Q-1902",
                worker="dev-opencode",
                minutes_ago=5,
                title="New task",
            )
            worker["status"] = "working"
            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[worker])
            row = next(a for a in board["agents"] if a["id"] == "dev-opencode")
            self.assertEqual(row["status_word"], "Working")
            self.assertIsNone(row["task"])
            self.assertIsNone(row["last_task"])


class CollectorCliAndReadOnly(PickupCase):
    def test_one_executable_search_per_roster_without_skipping_terminal_checks(self) -> None:
        listing = {"terminals": [{"address": "t1"}, {"address": "t2"}]}
        with mock.patch.object(collect_mod, "_hc_exe", return_value="hc-test") as find, mock.patch.object(
            collect_mod.subprocess, "run",
            side_effect=[subprocess.CompletedProcess([], 0, json.dumps(row))
                         for row in (listing, {"name": "dev-a"}, {"name": "dev-b"})],
        ) as run:
            workers = collect_mod.read_hc_workers()
        self.assertEqual([w["name"] for w in workers], ["dev-a", "dev-b"])
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["hc-test", "ls", "--json"], ["hc-test", "get", "t1", "--json"],
            ["hc-test", "get", "t2", "--json"],
        ])
        find.assert_called_once_with()

    def test_outbox_uses_directory_times_in_path_order_and_keeps_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / ".hx"
            for name in ("b/1", "a/2", "a/1", "a/old"):
                path = root / "outbox" / (name + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"id": name}), encoding="utf-8")
                stamp = (at(1) if name.endswith("old") else NOW).timestamp()
                os.utime(path, (stamp, stamp))
            with mock.patch.object(Path, "stat", side_effect=AssertionError("per-file stat")):
                rows = list(collect_mod.iter_outbox_records([root], not_before=NOW))
            self.assertEqual([item["id"] for _, _, item in rows], ["a/1", "a/2", "b/1"])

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
            workers = [self.bind(base)]
            deliver_brief(base, hx, "Q-701", minutes_ago=7, pickup=workers[0])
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

    def test_outbox_older_than_the_history_window_is_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            old_at = at(8 * 24 * 60)
            old_path = write_outbox(
                hx,
                "dev-a",
                "dev-lead",
                "[team report from dev-a] STATUS: done. WHY: old history.",
                state="accepted",
                created_at=old_at,
                record_id="old-report",
            )
            os.utime(old_path, (old_at.timestamp(), old_at.timestamp()))
            recent_path = write_outbox(
                hx,
                "dev-a",
                "dev-lead",
                "[team report from dev-a] STATUS: done. WHY: recent work.",
                state="accepted",
                created_at=at(60),
                record_id="recent-report",
            )

            cutoff = at(7 * 24 * 60)
            rows = list(collect_mod.iter_outbox_records([hx], not_before=cutoff))
            self.assertEqual([path for _root, path, _record in rows], [recent_path])

            board = collect_mod.collect(now=NOW, roots=[hx], hc_workers=[make_worker("dev-a")])
            self.assertEqual([entry["ref"] for entry in board["history"]], [None])
            self.assertEqual(board["history"][0]["at"], iso(at(60)))
            self.assertNotIn("recent work", json.dumps(board))
            self.assertNotIn("old history", json.dumps(board))

    def test_fixture_adapter_enriches_title_parent_chain_and_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            worker = self.bind(base)
            deliver_brief(base, hx, "Q-1838", minutes_ago=6, title="Brief title", pickup=worker)
            adapter = JotariumAdapter.fixture(FIXTURE_JOTARIUM)
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[worker], adapter=adapter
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
            # Keep the fixture's Projects directory independent of the test runner's parent path.
            with chdir(tmp):
                board = collect_mod.collect(now=NOW, roots=[hx.relative_to(tmp)], hc_workers=[make_worker("dev-a")])
            self.assertEqual(board["history_days"], 7)
            entries = board["history"]
            self.assertEqual(len(entries), 3)
            self.assertEqual([item["source"] for item in entries], ["routing", "checkpoint", "report"])
            self.assertTrue(all(item["at"] >= iso(at(7 * 24 * 60)) for item in entries))
            by_source = {item["source"]: item for item in entries}
            self.assertEqual(by_source["report"]["worker"], "dev-a")
            self.assertEqual(by_source["report"]["ref"], "Q-801")
            self.assertEqual(by_source["report"]["title"], "Finished task")
            self.assertIn("Finished task. Done,", by_source["report"]["summary"])
            self.assertIn("Done,", by_source["report"]["summary"])
            self.assertEqual(by_source["report"]["event"], "reported done")
            self.assertEqual(by_source["checkpoint"]["worker"], "dev-a")
            self.assertIn("Finished task: ship it.", by_source["checkpoint"]["summary"])
            self.assertIn("Checkpoint,", by_source["checkpoint"]["summary"])
            self.assertEqual(by_source["checkpoint"]["project"], "projA")
            self.assertEqual(by_source["routing"]["worker"], "devin")
            self.assertEqual(by_source["routing"]["ref"], "Q-802")
            self.assertEqual(by_source["routing"]["title"], "headless job")
            self.assertIn("headless job: headless run finished.", by_source["routing"]["summary"])
            self.assertIn("Done,", by_source["routing"]["summary"])

    def test_adapter_error_falls_back_to_brief_title(self) -> None:
        def broken(name: str, payload: dict) -> dict:
            raise JotariumAdapterError("Jotarium is not reachable")

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            base, hx = make_root(tmp)
            worker = self.bind(base)
            deliver_brief(base, hx, "Q-702", minutes_ago=6, title="Brief title", pickup=worker)
            adapter = JotariumAdapter(broken, "live")
            board = collect_mod.collect(
                now=NOW, roots=[hx], hc_workers=[worker], adapter=adapter
            )
            task = board["workers"][0]["task"]
            self.assertEqual(task["title"], "Brief title")
            self.assertEqual(task["title_source"], "brief")
            self.assertFalse(board["jotarium"]["ok"])
            self.assertTrue(board["jotarium"]["errors"])


class DevinCloudSlotRows(unittest.TestCase):
    def _write_registry(self, tmp: Path, slots: list[dict]) -> Path:
        path = tmp / "devin-cloud-workers.json"
        path.write_text(json.dumps({"slots": slots}), encoding="utf-8")
        return path

    def test_slots_render_status_task_activity_billing_and_session(self) -> None:
        from hx import board as board_mod

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            path = self._write_registry(
                tmp,
                [
                    {
                        "slot": "DEVIN-CLOUD-01",
                        "session_id": "sess-1",
                        "billing_mode": "free",
                        "status": "busy",
                        "current_task": "Q-1929 board rows",
                        "last_activity": iso(at(5)),
                        "repo": "projA",
                    },
                    {
                        "slot": "DEVIN-CLOUD-02",
                        "session_id": "sess-2",
                        "billing_mode": "free",
                        "status": "available",
                        "current_task": None,
                        "last_activity": iso(at(120)),
                        "repo": None,
                    },
                    {
                        "slot": "DEVIN-CLOUD-03",
                        "session_id": "sess-3",
                        "billing_mode": "free",
                        "status": "unavailable",
                        "reason": "quota exhausted",
                        "last_activity": iso(at(180)),
                        "repo": "projB",
                    },
                ],
            )
            with mock.patch.dict(os.environ, {"HX_DEVIN_CLOUD_WORKERS": str(path)}):
                board = collect_mod.collect(now=NOW, roots=[], hc_workers=[])

            cloud = [a for a in board["agents"] if a["kind"] == "cloud"]
            self.assertEqual(
                [a["id"] for a in cloud],
                ["DEVIN-CLOUD-01", "DEVIN-CLOUD-02", "DEVIN-CLOUD-03"],
            )
            rows = {a["id"]: a for a in cloud}

            busy = rows["DEVIN-CLOUD-01"]
            self.assertEqual(busy["status"], "working")
            self.assertEqual(busy["status_word"], "Working")
            self.assertIsNone(busy["task"])
            self.assertIsNone(busy["current_task"])
            self.assertEqual(busy["project"], "projA")
            self.assertEqual(busy["billing_mode"], "free")
            self.assertEqual(busy["session_id"], "sess-1")
            self.assertEqual(busy["last_activity"], iso(at(5)))
            self.assertEqual(busy["last_signal"]["age_minutes"], 5)

            available = rows["DEVIN-CLOUD-02"]
            self.assertEqual(available["status"], "idle")
            self.assertEqual(available["status_word"], "Idle")
            self.assertIsNone(available["current_task"])
            self.assertIsNone(available["task"])
            self.assertEqual(available["session_id"], "sess-2")
            self.assertEqual(available["last_signal"]["age_minutes"], 120)

            unavailable = rows["DEVIN-CLOUD-03"]
            self.assertEqual(unavailable["status"], "offline")
            self.assertIn("Unavailable", unavailable["status_word"])
            self.assertIn("quota exhausted", unavailable["status_word"])
            self.assertEqual(unavailable["unavailable_reason"], "quota exhausted")
            self.assertEqual(unavailable["session_id"], "sess-3")
            self.assertIn("sess-3", json.dumps(board))
            self.assertEqual(unavailable["project"], "projB")

            self.assertIsNone(board["devin_cloud_note"])
            plain = board_mod.render_tui(board, width=160).replace("\x1b[0m", "")
            self.assertIn("DEVIN-CLOUD-01", plain)
            self.assertIn("free", plain)
            self.assertIn("session sess-1", plain)
            self.assertNotIn("Q-1929 board rows", plain)
            self.assertIn("check this agent", plain)
            self.assertIn("Unavailable: quota exhausted", plain)

    def test_attached_slot_links_only_to_the_matching_live_cloud_seat(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = self._write_registry(Path(raw), [{
                "slot": "DEVIN-CLOUD-01", "status": "attached", "billing_mode": "free",
                "holder_name": "dev-cloud2", "holder_terminal": "t84", "session_id": "private-session",
            }])
            worker = make_worker("dev-cloud2", agent="devin", status="working")
            worker["terminal"] = "t84"
            with mock.patch.dict(os.environ, {"HX_DEVIN_CLOUD_WORKERS": str(path)}):
                board = collect_mod.collect(now=NOW, roots=[], hc_workers=[worker])
                worker["terminal"] = "t85"
                mismatch = collect_mod.collect(now=NOW, roots=[], hc_workers=[worker])

            rows = {row["id"]: row for row in board["agents"]}
            self.assertEqual(rows["dev-cloud2"]["label"], "Cloud 2")
            self.assertEqual(rows["dev-cloud2"]["status"], "working")
            self.assertEqual(rows["DEVIN-CLOUD-01"]["attached_to"], "dev-cloud2")
            self.assertNotIn("private-session", json.dumps(board))
            mismatch_slot = next(row for row in mismatch["agents"] if row["id"] == "DEVIN-CLOUD-01")
            self.assertNotIn("attached_to", mismatch_slot)

    def test_missing_and_unreadable_registry_give_no_rows_and_one_line_note(self) -> None:
        from hx import board as board_mod

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            missing = tmp / "missing.json"
            with mock.patch.dict(os.environ, {"HX_DEVIN_CLOUD_WORKERS": str(missing)}):
                board = collect_mod.collect(now=NOW, roots=[], hc_workers=[])
            self.assertEqual([a for a in board["agents"] if a["kind"] == "cloud"], [])
            note = board["devin_cloud_note"]
            self.assertTrue(note)
            self.assertNotIn("\n", note)
            notices = [a for a in board["agents"] if a["kind"] == "notice"]
            self.assertEqual(len(notices), 1)
            self.assertEqual(notices[0]["label"], note)
            plain = board_mod.render_tui(board, width=200).replace("\x1b[0m", "")
            self.assertIn(note, plain)

            broken = tmp / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            with mock.patch.dict(os.environ, {"HX_DEVIN_CLOUD_WORKERS": str(broken)}):
                board = collect_mod.collect(now=NOW, roots=[], hc_workers=[])
            self.assertEqual([a for a in board["agents"] if a["kind"] == "cloud"], [])
            self.assertIn("unreadable", board["devin_cloud_note"])
            self.assertNotIn("\n", board["devin_cloud_note"])


if __name__ == "__main__":
    unittest.main()
