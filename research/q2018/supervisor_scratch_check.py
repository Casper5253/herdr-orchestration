"""Run deterministic Q-2018 scratch lifecycle scenarios.

This is not a live 20/20 claim: every roster, clock, event, transport result,
restart, loss and race is synthetic and isolated in a temporary scratch tree.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from synthetic_lifecycle import FakeTransport, Supervisor, TeamExclusion  # noqa: E402


def row(role: str, state: str, turn: int, *, created_ms: int = 44) -> dict:
    addresses = {"cloud2": "t46", "sol2": "t91"}
    row_ = {
        "team": "dev", "role": role, "name": f"dev-{role}",
        "address": addresses[role], "created_ms": created_ms if role == "cloud2" else 70,
        "provider_session": "ses-a" if role == "cloud2" else "ses-sol2",
        "provider_kind": "devin" if role == "cloud2" else "codex",
        "state": state, "turn": turn,
    }
    if role == "cloud2":
        row_["dispatch"] = {"task_id": "Q-2018", "outbox_id": "dispatch-1",
                            "created_ms": 1_000, "work_deadline_ms": 86_401_000}
    return row_


def roster(cloud_state="working", cloud_turn=6):
    return [row("cloud2", cloud_state, cloud_turn), row("sol2", "idle", 3)]


def event(seq, terminal, state, turn):
    row_ = dict(terminal)
    row_["state"] = state
    row_["turn"] = turn
    return {"type": "status", "seq": seq, "terminal": row_}


def one_run(index: int) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"q2018-scratch-{index}-", dir=Path(__file__).parent) as tmp:
        root = Path(tmp)
        supervisor = Supervisor(root)
        assert supervisor.claim_authority(pid=os.getpid(), now_ms=1)
        supervisor.connect_snapshot("epoch-a", 100, roster(), now_ms=1)
        rows = roster()
        repeated = event(101, rows[0], "working", 6)
        assert supervisor.process_events("epoch-a", [
            repeated, dict(repeated), event(109, rows[0], "idle", 7),
        ], now_ms=2_000, roster=rows) == []
        wrong = {"generation": rows[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
                 "turn": 6, "receipt": "wrong-turn"}
        assert supervisor.recheck_result("cloud2", wrong, 2_050, rows) == "pending"
        assert supervisor.recheck_result("cloud2", wrong, 2_060, rows) == "pending"
        ids = list(supervisor.snapshot()["notices"])
        assert len(ids) == 1

        rows = roster("idle", 7)
        transport = FakeTransport()
        transport.results.append(("uncertain", "synthetic receipt boundary", "fake-outbox-uncertain"))
        assert supervisor.process_notices(rows, transport, now_ms=2_100) == ids

        # Restart/repetition: durable uncertain state suppresses another fake send.
        restarted = Supervisor(root)
        assert restarted.claim_authority(pid=os.getpid(), now_ms=3_000)
        assert restarted.process_notices(rows, transport, now_ms=3_100) == []

        # Race exclusion: while this holder's exclusion is owned, a contender cannot enter.
        exclusion = TeamExclusion(root / "dev-supervisor.lock")
        assert exclusion.acquire()
        contender = Supervisor(root)
        assert not contender.claim_authority(pid=os.getpid() + 1000, now_ms=3_200)
        exclusion.release()

        # Loss: a missed notification suspends action; fresh idle snapshot is only baseline.
        assert restarted.snapshot()["stream"]["degraded_reason"] == "authority-change"
        restarted.connect_snapshot("epoch-b", 190, roster("idle", 7), now_ms=3_250)
        restarted.process_events("epoch-b", [{"type": "missed"}], now_ms=3_300, roster=rows)
        assert restarted.snapshot()["stream"]["degraded_reason"] == "missed"
        restarted.connect_snapshot("epoch-c", 200, roster("idle", 7), now_ms=3_400)
        before = len(restarted.snapshot()["notices"])
        assert before == 1

        # Cross-epoch repetition resolves to the same deterministic logical notice,
        # but terminal uncertainty still cannot replay.
        assert restarted.process_events("epoch-c", [
            event(201, rows[0], "working", 6), event(209, rows[0], "idle", 7),
        ], now_ms=3_500, roster=rows) == []
        assert restarted.recheck_result("cloud2", wrong, 3_550, rows) == "pending"
        assert list(restarted.snapshot()["notices"]) == ids
        assert restarted.process_notices(rows, transport, now_ms=3_600) == []
        state = restarted.snapshot()
        notice = state["notices"][ids[0]]
        assert notice["state"] == "uncertain"
        assert len(transport.calls) == 1
        return {
            "notice_id": ids[0], "fake_calls": len(transport.calls),
            "notice_state": notice["state"], "outbox_linked": notice.get("outbox_id") is not None,
            "restart": True, "race_exclusion": True, "loss": True, "repetition": True,
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=20)
    args = parser.parse_args()
    runs = [one_run(index) for index in range(args.runs)]
    first = runs[0] if runs else {}
    reproducible = all(row == first for row in runs)
    receipt = {
        "synthetic_only": True,
        "runs": args.runs,
        "passed": len(runs) if reproducible and all(
            row["fake_calls"] == 1 and row["notice_state"] == "uncertain" for row in runs) else 0,
        "reproducible": reproducible,
        "notice_id": first.get("notice_id"),
        "coverage": {key: all(row.get(key) for row in runs)
                     for key in ("restart", "race_exclusion", "loss", "repetition")},
        "fake_calls_per_run": [row["fake_calls"] for row in runs],
        "live_claim": False,
    }
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0 if receipt["passed"] == args.runs else 1


if __name__ == "__main__":
    raise SystemExit(main())
