"""Synthetic orphaned file-only flying-claim recovery probes."""

import json
import subprocess

import pytest

from hx import fly, host
from hx.__main__ import main
from test_host_hc import _terminal, fake  # noqa: F401
from test_q2411_recover import bind, stranded  # noqa: F401


def test_detail_not_found_requires_structured_host_error(monkeypatch):
    detail = host.HcHost()

    def completed(*args):
        return subprocess.CompletedProcess(
            ["hc"], 3, json.dumps({"error": {"kind": "not_found"}}), "")

    monkeypatch.setattr(detail, "_run", completed)
    with pytest.raises(host.TerminalNotFound):
        detail._detail("missing")


@pytest.mark.parametrize(("returncode", "payload"), [
    (3, {"error": {"kind": "unavailable"}}),
    (3, {"error": "not_found"}),
    (1, {"error": {"kind": "not_found"}}),
    (0, {"error": {"kind": "not_found"}}),
])
def test_detail_malformed_or_generic_missing_host_answer_is_not_absence(
        monkeypatch, returncode, payload):
    detail = host.HcHost()
    monkeypatch.setattr(
        detail, "_run", lambda *args: subprocess.CompletedProcess(
            ["hc"], returncode, json.dumps(payload), ""))
    with pytest.raises(ValueError) as error:
        detail._detail("missing")
    assert not isinstance(error.value, host.TerminalNotFound)


def test_binding_claims_reject_malformed_terminal_address():
    with pytest.raises(ValueError, match="malformed terminal address"):
        host.hc_binding_session_claims(["../missing"])


def _orphan_original(fake):
    fake.order.remove("t7")
    del fake.terminals["t7"]
    if "t3" not in fake.terminals:
        astra = _terminal("t3", team="dev", role="astra", app="codex", state="idle", pid=42)
        fake.add(astra)
        bind(astra, "astra-session")


def _structured_not_found(fake, monkeypatch):
    real_run = fake.run

    def run(argv, **kwargs):
        result = real_run(argv, **kwargs)
        if len(argv) > 2 and argv[1] == "get" and result.returncode == 1:
            data = json.loads(result.stdout)
            if isinstance(data.get("error"), dict) and data["error"].get("kind") == "not_found":
                return subprocess.CompletedProcess(argv, 3, result.stdout, result.stderr)
        return result

    monkeypatch.setattr(host.subprocess, "run", run)


def _orphaned(stranded, fake, monkeypatch):
    path, claim = stranded
    _orphan_original(fake)
    _structured_not_found(fake, monkeypatch)
    return path, claim


def _release_row(path, before):
    return json.loads(path.read_bytes()[len(before):])


def test_genuinely_absent_original_terminal_recovers_once(stranded, fake, monkeypatch, capsys):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"], "--outcome", "terminal closed"]) == 0
    assert "Flying seat available" in capsys.readouterr().out
    after = path.read_bytes()
    assert after.startswith(before)
    row = _release_row(path, before)
    assert row["action"] == "release" and row["notice_required"] is False
    assert row["recovery"] == "lead-inbox" and row["original_terminal_absent"] is True
    assert row["claim_id"] == claim["id"] and row["release_mode"] == "file"
    assert (row["holder"], row["holder_terminal"], row["holder_session"]) == (
        "dev-sol1", "t7", "claimed-session")
    assert "observed_holder_session" not in row
    assert "terminal closed" in row["inbox"]
    assert fake.sent == [] and fake.keys == []
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == after
    assert all(call[1] in {"get", "ls"} for call in fake.runs)


def _refuse_orphan(stranded, fake, monkeypatch, claim_id=None):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim_id or claim["id"]]) == 1
    assert path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []


def test_orphaned_recovery_requires_exact_claim_and_verified_lead(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    for target in ("", claim["id"][:8], claim["allocation_id"], "Q-2409"):
        assert main(["fly", "release", "--recover-inbox", target]) == 1
    fake.terminals["t1"]["labels"]["role"] = "sol1"
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == before


def test_roster_absence_or_generic_not_found_is_not_absence_proof(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = stranded
    _orphan_original(fake)
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == before


def test_present_unknown_or_finished_original_terminal_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    for state, app_state in (("unknown", "idle"), ("finished", "idle"), ("live", "unknown")):
        detail = _terminal("t7", team="dev", role="sol1", app="codex", state=app_state, pid=99)
        detail["state"] = state
        fake.add(detail)
        before = path.read_bytes()
        assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
        assert path.read_bytes() == before
        fake.order.remove("t7")
        del fake.terminals["t7"]


@pytest.mark.parametrize("outside_team", [False, True])
def test_original_session_bound_elsewhere_refuses(stranded, fake, monkeypatch, outside_team):  # noqa: F811
    moved = _terminal(
        "t4", team=None if outside_team else "dev", role=None if outside_team else "sol2",
        app="codex", state="working", pid=43)
    fake.add(moved)
    bind(moved, "claimed-session")
    _refuse_orphan(stranded, fake, monkeypatch)


def test_stale_original_session_binding_elsewhere_refuses(stranded, fake, monkeypatch):  # noqa: F811
    moved = _terminal("t4", app="codex", state="working", pid=43)
    fake.add(moved)
    bind(moved, "claimed-session")
    moved["created_ms"] += 1
    _refuse_orphan(stranded, fake, monkeypatch)


def test_ambiguous_or_stale_lead_identity_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = stranded
    _orphan_original(fake)
    _structured_not_found(fake, monkeypatch)
    (host._hc_state_dir() / "hc-bindings" / "t1.json").write_text("{}", encoding="utf-8")
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == before


def test_time_of_check_reappearance_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    detail = host.HcHost._detail
    reads = 0

    def reappearing(self, terminal):
        nonlocal reads
        if terminal == "t7":
            reads += 1
            if reads == 1:
                raise host.TerminalNotFound("hc terminal t7 does not exist")
            fake.add(_terminal("t7", team="dev", role="sol1", app="codex", state="idle", pid=99))
            return fake.terminals["t7"]
        return detail(self, terminal)

    monkeypatch.setattr(host.HcHost, "_detail", reappearing)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads == 2
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["lead", "ledger"])
def test_change_during_final_absence_recheck_never_releases(stranded, fake, monkeypatch, change):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    detail = host.HcHost._detail
    reads = 0

    def changing(self, terminal):
        nonlocal reads
        if terminal != "t7":
            return detail(self, terminal)
        reads += 1
        if reads == 2:
            if change == "lead":
                bind(fake.terminals["t1"], "changed-lead-session")
            else:
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(dict(claim, id="e" * 32)) + "\n")
        raise host.TerminalNotFound("hc terminal t7 does not exist")

    monkeypatch.setattr(host.HcHost, "_detail", changing)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads == (2 if change == "lead" else 3)
    if change == "lead":
        assert path.read_bytes() == before
    else:
        assert path.read_bytes() == before + json.dumps(dict(claim, id="e" * 32)).encode() + b"\n"


def test_duplicate_live_identity_is_ambiguous_and_refuses(stranded, fake, monkeypatch):  # noqa: F811
    other = _terminal("t4", team="dev", role="astra", app="codex", state="idle", pid=43)
    fake.add(other)
    bind(other, "astra-session")
    _refuse_orphan(stranded, fake, monkeypatch)


def test_original_session_appearing_during_final_absence_recheck_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    detail = host.HcHost._detail
    reads = 0

    def moving(self, terminal):
        nonlocal reads
        if terminal != "t7":
            return detail(self, terminal)
        reads += 1
        if reads == 3:
            moved = _terminal("t4", app="codex", state="working", pid=43)
            fake.add(moved)
            bind(moved, "claimed-session")
        raise host.TerminalNotFound("hc terminal t7 does not exist")

    monkeypatch.setattr(host.HcHost, "_detail", moving)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads == 3
    assert path.read_bytes() == before


def test_reappearance_during_last_lead_identity_check_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = _orphaned(stranded, fake, monkeypatch)
    before = path.read_bytes()
    own = host.HcHost.own
    calls = 0

    def reappearing_own(self):
        nonlocal calls
        calls += 1
        if calls == 2:
            fake.add(_terminal("t7", team="dev", role="sol1", app="codex", state="idle", pid=99))
        return own(self)

    monkeypatch.setattr(host.HcHost, "own", reappearing_own)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert calls == 2
    assert path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []
