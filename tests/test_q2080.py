"""Q-2080: hx reset must never send reset keys to a Devin cloud pane."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from hx import __main__ as cli
from hx import context, host, ledger


POLICY = {
    "team_prefix": "dev-",
    "lead_role": "lead",
    "context": {
        "verification_timeout_seconds": 0,
        "reset_commands": {"devin": "/clear", "codex": "/clear", "opencode": "/new"},
    },
    "team_v1": {
        "sol-orch": {"kind": "codex"},
        "sol1": {"kind": "codex", "cloud": "cloud1"},
        "cloud1": {"kind": "devin", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
        "sol2": {"kind": "codex", "cloud": "cloud2"},
        "cloud2": {"kind": "devin", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
    },
}

REQUIRED_REFUSAL = (
    "lead-owned recovery",
    "close the affected pane",
    "rerun the v1 launcher",
    "existing provisioned Free slot",
)

DEVIN_EMPTY = host.ReadText(
    "Started new session\n❭ Guide Devin while it works\n" + "─" * 20
    + "\nSWE-2 High · accept edits",
    complete=True,
)


def member(name: str, *, status: str = "idle", process_mode: str = "cloud",
           fingerprint: str | None = "fp", session_id: str | None = "ses-cloud") -> host.Member:
    team, role = name.rsplit("-", 1)
    return host.Member(
        name=name, team=team, role=role, kind="devin", status=status, cwd="C:\\repo",
        address="t8p" if role == "cloud1" else "t8s", session_id=session_id,
        session_reason="synthetic binding" if session_id else "unavailable binding",
        focused=None, turn=4, created_ms=11,
        process_mode=process_mode, devin_resume_fingerprint=fingerprint,
    )


class ResetCase:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: dict | None = None):
        self.policy = copy.deepcopy(policy or POLICY)
        self.ledger = ledger.Ledger(
            repo_root=tmp_path,
            ledger_path=tmp_path / "ledger.json",
            lock_path=tmp_path / "ledger.lock",
            leases_path=tmp_path / "leases.json",
        )
        self.controller = context.Controller(self.ledger, self.policy)
        self.members = {
            "dev-cloud1": member("dev-cloud1"),
            "dev-cloud2": member("dev-cloud2"),
        }
        self.slashes: list[tuple[str, str]] = []
        monkeypatch.setenv("HX_CONTEXT_RESETS_PATH", str(tmp_path / "resets.json"))
        monkeypatch.setattr(context, "agent_info", lambda name: dict(self.members[name]))
        monkeypatch.setattr(context, "_send_slash", self._send_slash)
        monkeypatch.setattr(context, "_herdr_read", lambda name, lines=200: DEVIN_EMPTY)
        self.resets_path = tmp_path / "resets.json"

    def _send_slash(self, target: host.Member, command: str) -> bool:
        self.slashes.append((target["name"], command))
        return False

    def no_mutation(self) -> bool:
        return not self.ledger.leases_path.exists() and not self.resets_path.exists()


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ResetCase:
    return ResetCase(tmp_path, monkeypatch)


def assert_cloud_refusal(rc: int, err: str, case: ResetCase) -> None:
    assert rc == 1
    for fragment in REQUIRED_REFUSAL:
        assert fragment in err
    assert case.slashes == []
    assert case.no_mutation()


@pytest.mark.parametrize("role", ["cloud1", "cloud2"])
@pytest.mark.parametrize("target_form", ["team-prefixed", "role-alias"])
@pytest.mark.parametrize("status", ["idle", "done", "working"])
def test_cli_refuses_verified_free_cloud_before_any_mutation(
    case: ResetCase, monkeypatch: pytest.MonkeyPatch, capsys, role: str, target_form: str, status: str,
):
    name = f"dev-{role}"
    case.members[name]["status"] = status
    monkeypatch.setattr(cli.context, "Controller", lambda: case.controller)
    target = name if target_form == "team-prefixed" else role

    rc = cli.main(["reset", target])

    assert_cloud_refusal(rc, capsys.readouterr().err, case)


@pytest.mark.parametrize("process_mode,fingerprint,session_id", [
    ("unknown", None, None),
    ("cloud", None, "ses-metered"),
    ("cloud", "fp-unverified", "ses-unverified"),
])
def test_cli_refuses_unverified_or_metered_canonical_cloud_before_any_mutation(
    case: ResetCase, monkeypatch: pytest.MonkeyPatch, capsys,
    process_mode: str, fingerprint: str | None, session_id: str | None,
):
    case.members["dev-cloud2"].update(
        process_mode=process_mode, devin_resume_fingerprint=fingerprint, session_id=session_id)
    monkeypatch.setattr(cli.context, "Controller", lambda: case.controller)

    rc = cli.main(["reset", "dev-cloud2"])

    assert_cloud_refusal(rc, capsys.readouterr().err, case)


@pytest.mark.parametrize("fingerprint", ["fp", None])
def test_direct_caller_refuses_positive_cloud_metadata_on_a_noncanonical_devin(
    case: ResetCase, fingerprint: str | None,
):
    case.members["dev-devin"] = member("dev-devin", fingerprint=fingerprint)
    case.members["dev-devin"]["address"] = "t-local"

    with pytest.raises(RuntimeError) as failure:
        case.controller.reset("dev-devin")

    for fragment in REQUIRED_REFUSAL:
        assert fragment in str(failure.value)
    assert case.slashes == []
    assert case.no_mutation()


@pytest.mark.parametrize("process_mode,fingerprint", [("local", None), ("local", "fp")])
def test_cloud_role_metadata_ambiguity_fails_closed(
    case: ResetCase, process_mode: str, fingerprint: str | None,
):
    case.members["dev-cloud1"].update(
        process_mode=process_mode, devin_resume_fingerprint=fingerprint)

    with pytest.raises(RuntimeError) as failure:
        case.controller.reset("dev-cloud1")

    for fragment in REQUIRED_REFUSAL:
        assert fragment in str(failure.value)
    assert case.slashes == []
    assert case.no_mutation()


def test_malformed_cloud_role_configuration_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    policy = copy.deepcopy(POLICY)
    del policy["team_v1"]["cloud1"]["slot"]
    case = ResetCase(tmp_path, monkeypatch, policy)

    with pytest.raises(RuntimeError) as failure:
        case.controller.reset("dev-cloud1")

    for fragment in REQUIRED_REFUSAL:
        assert fragment in str(failure.value)
    assert case.slashes == []
    assert case.no_mutation()


def test_flat_local_devin_reset_contract_is_not_disabled(case: ResetCase):
    case.members["dev-devin"] = member(
        "dev-devin", process_mode="local", fingerprint=None, session_id=None)
    case.members["dev-devin"]["address"] = "t-local"

    with pytest.raises(RuntimeError, match="did not accept"):
        case.controller.reset("dev-devin")

    assert case.slashes == [("dev-devin", "/clear")]
    hold = json.loads(case.ledger.leases_path.read_text(encoding="utf-8"))["sessions"]["reset:dev-devin"]
    assert hold["state"] == "reset-unknown"


@pytest.mark.parametrize("kind", ["codex", "opencode", "unknown"])
def test_canonical_cloud_role_refuses_inconsistent_provider_metadata(case, monkeypatch, capsys, kind):
    case.members["dev-cloud2"].update(kind=kind, process_mode="unknown", devin_resume_fingerprint=None)
    monkeypatch.setattr(cli.context, "Controller", lambda: case.controller)
    rc = cli.main(["reset", "cloud2"])
    assert_cloud_refusal(rc, capsys.readouterr().err, case)
