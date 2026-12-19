"""Q-2018 synthetic lifecycle probe: restart after an uncertain notice.

Provenance: synthetic fake host/roster/clock only; no live terminal, registry,
provider, transcript, or input. This intentionally exercises the production
`team_watch.watch` entry point at the architecture base and exits 1 while the
uncertain notice lifecycle has no durable restart evidence.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hx import host, team_watch  # noqa: E402


def member(name: str, status: str, address: str, *, turn: int, kind: str) -> host.Member:
    team, role = name.rsplit("-", 1)
    row = host.Member(
        name=name, team=team, role=role, kind=kind, status=status, cwd="/synthetic",
        address=address, session_id="ses-a" if role == "devin" else None,
        session_reason="synthetic binding" if role == "devin" else None,
        focused=None, turn=turn, created_ms=44,
    )
    return row


class FakeHost:
    def __init__(self) -> None:
        self.members = {
            "dev-lead": member("dev-lead", "working", "t23", turn=3, kind="codex"),
            "dev-devin": member("dev-devin", "working", "t46", turn=7, kind="devin"),
        }
        self.screen = " working\n\n ✗ cd repo && npm test\n\n❭ Ask Devin to build features"

    def own(self):
        return self.members["dev-lead"]

    def team(self, prefix):
        return {name: row for name, row in self.members.items() if row["team"] == prefix}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        return self.screen


class KeepController:
    def decide(self, name):
        return {"disposition": "keep", "action": "keep"}


def run_watch(fake: FakeHost, mutate_to_idle: bool):
    output: list[str] = []
    now = [0.0]
    mutated = [False]

    def sleep(_seconds: float) -> None:
        now[0] += 1.0
        if mutate_to_idle and not mutated[0]:
            fake.members["dev-devin"]["status"] = "idle"
            mutated[0] = True

    rc = team_watch.watch(
        "dev", interval=1.0, timeout=6.0, detected=fake, controller=KeepController(),
        emit=output.append, sleep=sleep, clock=lambda: now[0],
    )
    return rc, [json.loads(line) for line in output]


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="q2018-probe-") as scratch:
        os.environ["HX_PROJECT_ROOT"] = scratch
        fake = FakeHost()
        attempts: list[tuple[str, str]] = []
        old_notify = team_watch.say.notify
        old_report = team_watch.say.has_report_since_brief
        old_retry = team_watch.say.retry_pending_for
        try:
            team_watch.say.has_report_since_brief = lambda worker, lead: False
            team_watch.say.retry_pending_for = lambda detected, name: {"considered": 0}
            team_watch.say.notify = lambda target, text: attempts.append((target, text)) or (
                "uncertain", "synthetic receipt boundary")
            first_rc, first_events = run_watch(fake, mutate_to_idle=True)
            second_rc, second_events = run_watch(fake, mutate_to_idle=False)
        finally:
            team_watch.say.notify = old_notify
            team_watch.say.has_report_since_brief = old_report
            team_watch.say.retry_pending_for = old_retry

        first_receipts = [event for event in first_events if event.get("type") == "notice-held"]
        durable_records = sorted(Path(scratch).rglob("*.json"))
        result = {
            "probe": "restart-after-uncertain-notice",
            "synthetic_identity": {
                "team": "dev", "role": "devin", "address": "t46",
                "created_ms": 44, "session_id": "ses-a", "turn": 7,
                "status_transition": "working->idle",
            },
            "first_rc": first_rc,
            "first_notice_receipts": [
                {"outcome": event.get("outcome"), "reason": event.get("reason")}
                for event in first_receipts
            ],
            "notify_attempts": len(attempts),
            "second_rc": second_rc,
            "second_event_count": len(second_events),
            "durable_lifecycle_records": len(durable_records),
            "reproduced": bool(
                first_rc == 1 and len(attempts) == 1 and first_receipts
                and first_receipts[0].get("outcome") == "uncertain"
                and second_rc == 0 and not second_events and not durable_records
            ),
            "gap": (
                "the uncertain notice receipt is held only in watcher memory; after a restart "
                "the same seat is a startup baseline, no reconciliation/durable receipt exists, "
                "and no further lifecycle evidence is emitted"
            ),
        }
        print(json.dumps(result, indent=2, sort_keys=True))
        return 1 if result["reproduced"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
