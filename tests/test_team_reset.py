import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "team_reset", Path(__file__).parents[1] / "tools" / "team_reset.py")
team_reset = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(team_reset)

SEATS = json.loads((team_reset.REPO / "policy.json").read_text(encoding="utf-8"))["team_v1"]


def seat(role, status="idle", cwd=team_reset.REPO):
    return {"name": f"dev-{role}", "role": role, "status": status, "cwd": str(cwd)}


@pytest.mark.parametrize("member, action", [
    (seat("lead", "working"), "lead"),
    (seat("cloud2"), "cloud"),
    (seat("astra-trade"), "close"),
    (seat("astra-trade", "working"), "busy"),
    (seat("astra-deep"), "clear"),
    (seat("sol2", "working"), "busy"),
    (seat("devin1"), "restart"),
    (seat("devin1", "done", team_reset.REPO.parent / "todo-rpg"), "clear"),
])
def test_each_seat_gets_one_action(member, action):
    assert team_reset.plan({member["name"]: member}, SEATS) == {member["name"]: action}


@pytest.mark.parametrize("kind, screen, fresh", [
    ("codex", "old\n>_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n", True),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› fix it\n• Done\n› Ask Codex to do anything\n", False),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› /clear\n", False),
    ("codex", "", False),
    ("devin", "❭ old task\n ✓ Started new session\n❭ Ask Devin to build features, fix bugs…\n", True),
    ("devin", "❭ old task\n Done.\n❭ Ask Devin to build features\n", False),
    ("opencode", 'Ask anything… "Fix broken tests"\nBuild · DeepSeek', True),
    ("opencode", "Done.\n▣  Build · DeepSeek · 1m\n", False),
])
def test_fresh_needs_an_empty_prompt_after_the_newest_start(kind, screen, fresh):
    assert team_reset.is_fresh(screen, kind) is fresh


@pytest.mark.parametrize("staged, leftover", [
    ("<hc>t15h dev-opencode2 exited (exit 1). Read: hc read t15h</hc>/clear", True),
    ("/clear<hc>t15r dev-devin1 exited</hc>", True),
    ("please also look at the rain page", False),
    ("", False),
    (None, False),
])
def test_only_exit_notes_are_wiped_from_a_prompt(staged, leftover):
    assert team_reset.is_leftover(staged) is leftover


def test_only_messages_that_can_still_arrive_at_a_reset_seat_are_cancelled(tmp_path):
    def write(name, **record):
        (tmp_path / "dev__lead").mkdir(exist_ok=True)
        (tmp_path / "dev__lead" / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")

    write("held", target="dev-sol2", state="pending")
    write("staged", target="dev-sol2", state="uncertain", receipt="staged")
    write("history", target="dev-sol2", state="uncertain", receipt="uncertain")
    write("sent", target="dev-sol2", state="delivered")
    write("report", target="dev-lead", state="pending")
    assert team_reset.cancel_mail([tmp_path], {"dev-sol2"}, dry_run=True) == 2
    assert team_reset.cancel_mail([tmp_path], {"dev-sol2"}) == 2
    states = {p.stem: json.loads(p.read_text(encoding="utf-8"))["state"] for p in tmp_path.glob("*/*.json")}
    assert states == {"held": "cancelled", "staged": "cancelled", "history": "uncertain",
                      "sent": "delivered", "report": "pending"}
