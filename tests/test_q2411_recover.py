"""Lead recovery through the real fly CLI, with synthetic Hc and file state."""

import json

import pytest

from hx import fly, host
from hx.__main__ import main
from test_host_hc import _terminal, fake  # noqa: F401


def bind(terminal, session):
    path = host._hc_state_dir() / "hc-bindings" / (terminal["address"] + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "v": 2, "terminal": terminal["address"], "terminal_created_ms": terminal["created_ms"],
        "provider": "codex", "provider_pid": terminal["pid"], "session_id": session,
    }), encoding="utf-8")


@pytest.fixture
def stranded(fake, monkeypatch, tmp_path):
    lead, sol = fake.terminals["t1"], fake.terminals["t7"]
    lead["labels"]["role"] = "lead"
    lead["status"] = {"app": "codex", "state": "working"}
    sol["labels"]["role"] = "sol1"
    sol["turn"] = 7
    bind(lead, "lead-session")
    bind(sol, "claimed-session")
    monkeypatch.setattr(fly, "_notify_allocate_advisory", lambda *_: lambda *_: ("delivered", None))
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("unexpected terminal notice"))
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    assert main(["fly", "allocate", "pod1", "--file-only-release"]) == 0
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "claim", "Q-2409"]) == 0
    path = tmp_path / "state" / "fly-dev.jsonl"
    claim = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    bind(sol, "replacement")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    return path, claim


def test_replaced_sol_and_plain_lead_cannot_post_as_holder(stranded, monkeypatch, capsys):
    path, claim = stranded
    before = path.read_bytes()
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "release", "--inbox", claim["id"]]) == 1
    assert "only dev-sol1 or the team lead can release it" in capsys.readouterr().err
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    assert main(["fly", "release", "--inbox", claim["id"]]) == 1
    assert "only the current Sol holder" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_lead_recovers_exact_file_claim_once(stranded, fake, capsys):
    path, claim = stranded
    before = path.read_bytes()
    args = ["fly", "release", "--recover-inbox", claim["id"], "--outcome", "review ended"]
    assert main(args) == 0
    assert "Flying seat available" in capsys.readouterr().out
    after = path.read_bytes()
    assert after.startswith(before)
    row = json.loads(after[len(before):])
    assert row["action"] == "release" and row["notice_required"] is False
    assert row["release_mode"] == "file" and row["task"] == "Q-2409"
    assert row["claim_id"] == claim["id"] and row["allocation_id"] == claim["allocation_id"]
    assert (row["by"], row["by_role"], row["terminal"], row["session"]) == (
        "dev-lead", "lead", "t1", "lead-session")
    assert (row["holder"], row["holder_terminal"], row["holder_session"]) == (
        "dev-sol1", "t7", "claimed-session")
    assert row["recovery"] == "lead-inbox" and row["observed_holder_session"] == "replacement"
    assert main(["fly", "inbox"]) == 0
    notice = json.loads(capsys.readouterr().out)
    assert notice["id"] == row["id"] and notice["holder"] == "dev-sol1"
    assert "review ended" in notice["inbox"] and "recovery" in notice["inbox"]
    assert main(args) == 1
    assert path.read_bytes() == after
    assert all(call[1] in {"get", "ls"} for call in fake.runs)
