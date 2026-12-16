import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "report-delay"
SPEC = importlib.util.spec_from_file_location("report_delay", ROOT / "tools" / "report_delay.py")
report_delay = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = report_delay
SPEC.loader.exec_module(report_delay)


def rows():
    return {
        row["report_id"]: row
        for row in report_delay.analyze(FIXTURE / "outbox", FIXTURE / "routing.jsonl")
    }


def test_report_written_and_next_lead_action_are_listed():
    row = rows()["r1"]
    assert row["worker"] == "codex"
    assert row["item"] == "Q-1"
    assert row["report_state"] == "accepted"
    assert row["written_at"] == "2026-11-15T00:30:00Z"
    assert row["lead_action_at"] == "2026-11-15T00:40:00Z"
    assert row["lead_action_kind"] == "brief"
    assert row["lead_action_id"] == "b2"
    assert row["delay_seconds"] == 600


def test_interleaved_and_rebriefed_work_is_flagged_without_an_item_commit():
    row = rows()["r1"]
    assert row["item_commit_at"] is None
    assert row["flagged"] is True
    conflicts = {(entry["id"], entry["conflict"]) for entry in row["conflicting_work"]}
    assert ("b2", "different-item-interleaving") in conflicts
    assert ("d3", "different-item-interleaving") in conflicts
    assert ("b3", "same-item-resend") in conflicts
    assert all(entry["id"] != "d2" for entry in row["conflicting_work"])


def test_commit_naming_the_item_can_be_the_next_lead_action():
    row = rows()["r2"]
    assert row["worker"] == "devin"
    assert row["lead_action_at"] == "2026-11-15T00:45:00Z"
    assert row["lead_action_kind"] == "commit"
    assert row["lead_action_item"] == "Q-3"
    assert row["item_commit_at"] == "2026-11-15T00:45:00Z"
    assert row["delay_seconds"] == 1500
    assert row["flagged"] is False


def test_report_without_later_lead_action_is_explicitly_unresolved():
    row = rows()["r3"]
    assert row["worker"] == "opencode"
    assert row["status"] == "blocked"
    assert row["lead_action_at"] is None
    assert row["delay_seconds"] is None
    assert row["conflicting_work"] == []
    assert row["flagged"] is False


def test_repo_git_log_can_supply_the_item_commit(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "change.txt").write_text("integrated\n", encoding="utf-8")
    subprocess.run(["git", "add", "change.txt"], cwd=tmp_path, check=True, capture_output=True)
    env = {
        **dict(os.environ),
        "GIT_AUTHOR_DATE": "2026-11-15T02:30:00+00:00",
        "GIT_COMMITTER_DATE": "2026-11-15T02:30:00+00:00",
    }
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Report Delay Test",
            "-c",
            "user.email=report-delay@example.test",
            "commit",
            "-m",
            "Q-4: integrate blocked report",
        ],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )
    by_id = {
        row["report_id"]: row
        for row in report_delay.analyze(FIXTURE / "outbox", FIXTURE / "routing.jsonl", tmp_path)
    }
    row = by_id["r3"]
    assert row["lead_action_kind"] == "commit"
    assert row["lead_action_at"] == "2026-11-15T02:30:00Z"
    assert row["lead_action_item"] == "Q-4"
    assert row["delay_seconds"] == 1800


def test_cli_json_output():
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "report_delay.py"),
            str(FIXTURE / "outbox"),
            str(FIXTURE / "routing.jsonl"),
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert [row["report_id"] for row in payload] == ["r2", "r1", "r3"]
