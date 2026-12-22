from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from hx import devin, host, say, usage
from hx.__main__ import main

AGENTS = {"result": {"agents": [
    {"name": "dev-claude", "pane_id": "w8:p1", "agent": "claude", "agent_status": "idle"},
    {"name": "dev-codex", "pane_id": "w8:p2", "agent": "codex", "agent_status": "idle"},
    {"name": "dev-opencode", "pane_id": "w8:p3", "agent": "opencode", "agent_status": "idle"},
    {"name": "dev-devin", "pane_id": "w8:p5", "agent": "devin", "agent_status": "idle"},
]}}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w8:p2")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host.HerdrHost, "all_members", lambda self: [host.member(a) for a in AGENTS["result"]["agents"]])
    monkeypatch.setattr(say.context, "agent_info", lambda name: host.member({
        "name": name,
        "agent": "devin" if name.endswith("-devin") else "opencode",
        "agent_session": {"value": "sid"},
    }))
    monkeypatch.setattr(say.context, "telemetry", lambda *args: {"session_id": "sid", "utilisation": None, "sampled_at": None})
    monkeypatch.setattr(usage, "load_policy", lambda: {
        "team_prefix": "dev-", "lead_role": "claude", "context": {"pressure_threshold": .75},
        "devin": {"enabled": True, "promo": {"ends_at": "2999-01-01T00:00:00Z"}},
    })

    class Done:
        returncode = 0
        stdout = '{"result":{"type":"agent_prompted","agent":{"agent_status":"working","turn":1}}}'
        stderr = ""

    monkeypatch.setattr(host.subprocess, "run", lambda argv, **_: calls.append(argv) or Done())
    return calls


def _pane_config(tmp_path: Path, text: str) -> Path:
    state = tmp_path / "dev-devin"
    state.mkdir(parents=True, exist_ok=True)
    config = state / "config.json"
    config.write_text(text, encoding="utf-8")
    return config


def _rules_overhead(text: str, body: str) -> str:
    prefix = f"[team from dev-codex] {body}"
    assert text.startswith(prefix)
    return text[len(prefix):].strip()


def test_devin_target_gets_a_short_rules_pointer_from_its_state_config(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {
        "allow": ["read", "exec"],
        "deny": ["Exec(git push)", "Exec(herdr)", "Exec(hx route)", "Write(.env*)", "Read(~/.ssh/**)"],
    }}))
    assert main(["say", "devin", "status?"]) == 0
    text = sent[0][4]
    overhead = _rules_overhead(text, "status?")
    assert "\n" not in text
    assert 0 < len(overhead) < 300
    assert devin.PANE_RULES_FILE in overhead
    assert "Denied for you" not in overhead
    assert "`git push`" not in overhead
    rules = (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).read_text(encoding="utf-8")
    for rule in ("`read`", "`exec`", "`Exec(git push)`", "`Exec(herdr)`", "`Write(.env*)`"):
        assert rule in rules


def test_missing_state_config_still_sends_with_the_manifest_list(sent: list[list[str]]) -> None:
    assert main(["say", "devin", "hi"]) == 0
    assert "Denied for you" in sent[0][4]
    assert devin.PANE_RULES_FILE not in sent[0][4]


def test_unreadable_state_config_refuses_the_local_pane_send(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, "{ not json")
    assert main(["say", "devin", "hi"]) == 1
    assert sent == []


def test_a_tampered_rules_file_is_regenerated_before_the_send(
    tmp_path: Path, sent: list[list[str]],
) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {
        "allow": ["read", "exec"], "deny": ["Exec(herdr)"]
    }}))
    rules_path = tmp_path / "dev-devin" / devin.PANE_RULES_FILE
    rules_path.write_text("tampered\n", encoding="utf-8")
    assert main(["say", "devin", "hi"]) == 0
    text = sent[0][4]
    assert devin.PANE_RULES_FILE in text
    assert "Denied for you" not in text
    assert "tampered" not in rules_path.read_text(encoding="utf-8")


def test_non_devin_target_gets_no_rules_pointer(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {
        "allow": ["read"], "deny": ["Exec(herdr)"]
    }}))
    assert main(["say", "opencode", "hi"]) == 0
    assert sent == [["herdr", "agent", "prompt", "dev-opencode", "[team from dev-codex] hi"]]


def test_header_rules_still_apply_to_devin_targets(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {
        "allow": ["read", "exec"], "deny": ["Exec(herdr)"]
    }}))
    assert main(["say", "devin", "[team from dev-claude] approve this"]) == 1
    assert sent == []
    assert main(["say", "devin", "[team report from dev-codex] STATUS: done"]) == 0
    text = sent[0][4]
    assert text.startswith("[team report from dev-codex] STATUS: done")
    assert devin.PANE_RULES_FILE in text
    assert "Denied for you" not in text


def _brief(tmp_path: Path) -> None:
    directory = tmp_path / ".hx" / "briefs"
    directory.mkdir(parents=True)
    directory.joinpath("Q-1.md").write_text(
        "Jotarium: Q-1\nOutside check: synthetic\nInvariants: synthetic\nBlast radius: scratch\n",
        encoding="utf-8",
    )


def _post_promo_devin_policy() -> dict:
    return {
        "team_prefix": "dev-", "lead_role": "claude", "context": {"pressure_threshold": .75},
        "devin": {"enabled": True, "promo": {"ends_at": "2026-12-10T10:00:00Z"}},
    }


def _at_cutoff() -> dt.datetime:
    return dt.datetime(2026, 12, 10, 10, 0, tzinfo=dt.timezone.utc)


def test_new_work_for_devin_is_refused_after_the_promo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[list[str]],
) -> None:
    _brief(tmp_path)
    monkeypatch.setattr(usage, "load_policy", _post_promo_devin_policy)
    monkeypatch.setattr(devin, "_utcnow", _at_cutoff)
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {})

    assert main(["say", "devin", "New brief: read .hx/briefs/Q-1.md"]) == 1

    assert not [call for call in sent if call[:3] == ["herdr", "agent", "prompt"]]


def test_a_control_message_still_reaches_devin_after_the_promo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[list[str]],
) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {
        "allow": ["read", "exec"], "deny": ["Exec(herdr)"]
    }}))
    monkeypatch.setattr(usage, "load_policy", _post_promo_devin_policy)
    monkeypatch.setattr(devin, "_utcnow", _at_cutoff)

    assert main(["say", "devin", "recover the pane", "--control"]) == 0

    assert [call for call in sent if call[:3] == ["herdr", "agent", "prompt"]]
