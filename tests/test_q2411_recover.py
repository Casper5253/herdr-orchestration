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


def claim_file(fake, monkeypatch, tmp_path, *, pod="pod1", allocator="t1"):
    lead, sol = fake.terminals["t1"], fake.terminals["t7"]
    lead["labels"]["role"] = "lead"
    lead["status"] = {"app": "codex", "state": "working"}
    sol["labels"]["role"] = "sol" + pod[-1]
    sol["turn"] = 7
    bind(lead, "lead-session")
    bind(sol, "claimed-session")
    monkeypatch.setattr(fly, "_notify_allocate_advisory", lambda *_: lambda *_: ("delivered", None))
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("unexpected terminal notice"))
    monkeypatch.setenv("HC_TERMINAL_ID", allocator)
    assert main(["fly", "allocate", pod, "--file-only-release"]) == 0
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "claim", "Q-2409"]) == 0
    path = tmp_path / "state" / "fly-dev.jsonl"
    claim = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    bind(sol, "replacement")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    return path, claim


@pytest.fixture
def stranded(fake, monkeypatch, tmp_path):
    return claim_file(fake, monkeypatch, tmp_path)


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


def refuse(stranded, *extra, claim_id=None):
    path, claim = stranded
    before = path.read_bytes()
    target = claim["id"] if claim_id is None else claim_id
    assert main(["fly", "release", "--recover-inbox", target, *extra]) == 1
    assert path.read_bytes() == before


def test_recovery_requires_exact_id_and_excludes_notice_and_holder_modes(stranded):
    path, claim = stranded
    before = path.read_bytes()
    with pytest.raises(SystemExit) as exc:
        main(["fly", "release", "--recover-inbox"])
    assert exc.value.code == 2 and path.read_bytes() == before
    for target in ("", claim["id"][:8], claim["allocation_id"], "Q-2409"):
        refuse(stranded, claim_id=target)
    refuse(stranded, "--notice-proof", "unrelated")
    refuse(stranded, "--inbox", claim["id"])
    refuse(stranded, "--recover-inbox", claim["id"], claim_id="old")


@pytest.mark.parametrize("role", ["astra", "sol1", "astra-deep"])
def test_name_or_allocator_does_not_confer_lead_role(stranded, fake, role):
    fake.terminals["t1"]["name"] = "dev-lead"
    fake.terminals["t1"]["labels"]["role"] = role
    refuse(stranded)


def test_policy_override_cannot_turn_an_astra_terminal_into_lead(stranded, fake, monkeypatch):
    fake.terminals["t1"]["labels"]["role"] = "astra"
    policy = dict(fly.usage.load_policy(), lead_role="astra")
    monkeypatch.setattr(fly.usage, "load_policy", lambda: policy)
    refuse(stranded)


def test_untrusted_or_unbound_lead_cannot_recover(stranded, monkeypatch):
    detected = host.detect()
    with monkeypatch.context() as patch:
        class Unverified:
            own = detected.own
            team = detected.team

        patch.setattr(host, "detect", Unverified)
        refuse(stranded)
    (host._hc_state_dir() / "hc-bindings" / "t1.json").write_text("{}", encoding="utf-8")
    refuse(stranded)


@pytest.mark.parametrize("status", ["working", "blocked", "done", "unknown", "error", None])
def test_requires_positive_idle_status(stranded, fake, status):
    fake.terminals["t7"]["status"]["state"] = status
    refuse(stranded)


@pytest.mark.parametrize("problem", [
    "absent", "other-team", "different-name", "wrong-address", "duplicate", "stale",
    "finished", "no-turn", "no-session", "wrong-provider", "shared-session", "old-session-live",
])
def test_refuse_uncertain_holder(stranded, fake, problem):
    sol = fake.terminals["t7"]
    if problem == "absent":
        fake.order.remove("t7")
    elif problem == "other-team":
        sol["labels"]["team"] = "elsewhere"
    elif problem == "different-name":
        sol["labels"]["role"] = "sol2"
    elif problem in {"wrong-address", "duplicate"}:
        other = _terminal("t3", team="dev", role="sol1", app="codex", state="idle", pid=42)
        other["turn"] = sol["turn"]
        fake.add(other)
        bind(other, "another-session")
        if problem == "wrong-address":
            fake.order.remove("t7")
    elif problem == "stale":
        sol["created_ms"] += 1
    elif problem == "finished":
        sol["state"] = "finished"
    elif problem == "no-turn":
        sol.pop("turn")
    elif problem == "no-session":
        bind(sol, "")
    elif problem == "wrong-provider":
        sol["status"]["app"] = "opencode"
    elif problem == "shared-session":
        bind(sol, "lead-session")
    elif problem == "old-session-live":
        moved = _terminal("t3", team="dev", role="sol2", app="codex", state="working", pid=42)
        fake.add(moved)
        bind(moved, "claimed-session")
    refuse(stranded)


@pytest.mark.parametrize("change", ["working", "session", "turn", "pid", "generation", "lead", "claim"])
def test_change_during_recovery_never_releases(stranded, fake, monkeypatch, change):
    path, claim = stranded
    before = path.read_bytes()
    team = host.HcHost.team
    sol = fake.terminals["t7"]
    reads = 0

    def racing_team(self, prefix):
        nonlocal reads
        reads += 1
        if reads == 2:
            if change == "working":
                sol["status"]["state"] = "working"
            elif change == "session":
                bind(sol, "third-session")
            elif change == "turn":
                sol["turn"] += 1
            elif change in {"pid", "generation"}:
                sol["pid" if change == "pid" else "created_ms"] += 1
                bind(sol, "replacement")
            elif change == "lead":
                bind(fake.terminals["t1"], "another-lead-session")
            elif change == "claim":
                # Simulate another writer replacing the claim during host verification.
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(dict(claim, id="f" * 32)) + "\n")
        return team(self, prefix)

    monkeypatch.setattr(host.HcHost, "team", racing_team)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads >= 2
    if change == "claim":
        assert json.loads(path.read_bytes()[len(before):]) == dict(claim, id="f" * 32)
    else:
        assert path.read_bytes() == before


def test_final_holder_confirmation_catches_activity_after_roster(stranded, fake, monkeypatch):
    own = host.HcHost.own
    reads = 0

    def wake_after_roster(self):
        nonlocal reads
        reads += 1
        if reads == 2:
            fake.terminals["t7"]["status"]["state"] = "working"
        return own(self)

    monkeypatch.setattr(host.HcHost, "own", wake_after_roster)
    refuse(stranded)
    assert reads == 2


def test_pod2_recovery_goes_only_to_the_allocating_role(fake, monkeypatch, tmp_path, capsys):
    astra = _terminal("t3", team="dev", role="astra", app="codex", state="idle", pid=42)
    fake.add(astra)
    bind(astra, "astra")
    path, claim = claim_file(fake, monkeypatch, tmp_path, pod="pod2", allocator="t3")
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    refuse((path, claim))
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 0
    capsys.readouterr()
    assert main(["fly", "inbox"]) == 0
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    assert main(["fly", "inbox"]) == 0
    assert json.loads(capsys.readouterr().out)["holder"] == "dev-sol2"
    assert all(call[1] in {"get", "ls"} for call in fake.runs)


def test_ordinary_holder_and_normal_release_still_work(stranded, fake, monkeypatch):
    path, claim = stranded
    bind(fake.terminals["t7"], "claimed-session")
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "release", "--inbox", claim["id"]]) == 0
    release = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert release["by"] == "dev-sol1" and "recovery" not in release
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    assert main(["fly", "allocate", "pod1"]) == 0
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "claim", "Q-2411"]) == 0
    normal = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    refuse((path, normal))
    refuse(stranded)
    calls = []
    monkeypatch.setattr(fly, "_notify_release", lambda *args: calls.append(args) or ("delivered", None))
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    assert main(["fly", "release"]) == 0
    assert calls == [("lead", "RELEASED opencode Q-2411 completed")]
