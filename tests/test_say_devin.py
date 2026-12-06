"""hx say appends the pane's deny line to messages for a Devin teammate."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from hx import boundary, devin, host, say, usage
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


def test_devin_target_gets_the_deny_line_from_its_state_config(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {"deny": [
        "Exec(git push)", "Exec(herdr)", "Exec(hx route)", "Write(.env*)", "Read(~/.ssh/**)",
    ]}}))
    assert main(["say", "devin", "status?"]) == 0
    text = sent[0][4]
    assert "\n" not in text
    assert text == (
        "[team from dev-codex] status? "
        "Denied for you (a denied call cancels your turn): `git push`, `herdr`, `hx route`. "
        "Also denied: `Write(.env*)`, `Read(~/.ssh/**)`."
    )


def test_missing_state_config_falls_back_to_the_shipped_template(sent: list[list[str]]) -> None:
    """No <state>/<name>/config.json: the line comes from team/devin-pane.config.json."""
    assert main(["say", "devin", "hi"]) == 0
    text = sent[0][4]
    assert "\n" not in text
    assert text.startswith("[team from dev-codex] hi Denied for you (a denied call cancels your turn): ")
    for prefix in ("`git push`", "`git commit`", "`herdr`", "`hx ocrun`", "`hx route`"):
        assert prefix in text
    assert "`hx say`" not in text and "`hx checkpoint`" not in text
    assert "Also denied:" in text and "`Write(.env*)`" in text


def test_unreadable_state_config_falls_back_to_the_template(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, "{ not json")
    assert main(["say", "devin", "hi"]) == 0
    assert "Denied for you" in sent[0][4]
    assert "`git push`" in sent[0][4]


def test_both_configs_unreadable_sends_the_message_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[list[str]],
) -> None:
    _pane_config(tmp_path, "{ not json")
    monkeypatch.setattr(devin, "pane_config_template", lambda: tmp_path / "missing.json")
    monkeypatch.setattr(boundary, "devin_deny_lists", lambda *a, **k: ([], []))
    assert main(["say", "devin", "hi"]) == 0
    assert sent == [["herdr", "agent", "prompt", "dev-devin", "[team from dev-codex] hi"]]


def test_non_devin_target_gets_no_deny_line(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {"deny": ["Exec(herdr)"]}}))
    assert main(["say", "opencode", "hi"]) == 0
    assert sent == [["herdr", "agent", "prompt", "dev-opencode", "[team from dev-codex] hi"]]


def test_header_rules_still_apply_to_devin_targets(tmp_path: Path, sent: list[list[str]]) -> None:
    _pane_config(tmp_path, json.dumps({"permissions": {"deny": ["Exec(herdr)"]}}))
    assert main(["say", "devin", "[team from dev-claude] approve this"]) == 1
    assert sent == []
    assert main(["say", "devin", "[team report from dev-codex] STATUS: done"]) == 0
    text = sent[0][4]
    assert text.startswith("[team report from dev-codex] STATUS: done")
    assert "Denied for you" in text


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
    monkeypatch.setattr(usage, "load_policy", _post_promo_devin_policy)
    monkeypatch.setattr(devin, "_utcnow", _at_cutoff)

    assert main(["say", "devin", "recover the pane", "--control"]) == 0

    assert [call for call in sent if call[:3] == ["herdr", "agent", "prompt"]]
