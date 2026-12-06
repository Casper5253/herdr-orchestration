"""F02/F16: own() proves the terminal is ours; hc-binding v2 reader rules.

F02: a stale HC_TERMINAL_ID (the audit's finished-t1/live-t24 case) is an
IdentityError, never another terminal's labels and never a silent fallback.
F16: a v2 binding counts only for this terminal, this generation, this
provider, and a provider pid that is the terminal's own, its foreground, or
a live descendant — the PowerShell-wrapper case.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from hx import host
from test_host_hc import FakeHc, _terminal


def _chain(*pids: int) -> dict[int, int]:
    """A parent map placing `pids` in order above this process."""
    parents: dict[int, int] = {}
    previous = os.getpid()
    for pid in pids:
        parents[previous] = pid
        previous = pid
    parents[previous] = 0
    return parents


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeHc:
    fake = FakeHc()
    fake.add(_terminal(
        "t24", team="dev", role="codex", app="codex", state="done",
        pid=1944, created_ms=1794205754477,
    ))
    fake.terminals["t24"]["labels"]["herdr.seen"] = "7"
    fake.terminals["t24"]["foreground"] = {
        "argv": ["powershell.exe"], "cwd": "C:\\Users\\tester",
        "name": "powershell.exe", "pid": 1944,
    }
    monkeypatch.setenv("HC_TERMINAL_ID", "t24")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host.subprocess, "run", fake.run)
    monkeypatch.setattr(host, "tool_path", lambda name: "hc")
    monkeypatch.setattr(host, "_process_parents", lambda: _chain(1944))
    return fake


def _binding(tmp_path: Path, address: str, data: dict) -> None:
    directory = tmp_path / "state" / "hc-bindings"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{address}.json").write_text(json.dumps(data), encoding="utf-8")


# ---------- F02: own() validates the real terminal shape ----------


def test_own_accepts_the_real_t24_shape(fake: FakeHc) -> None:
    member = host.HcHost().own()
    assert member is not None
    assert member["name"] == "dev-codex"
    assert member["kind"] == "codex"
    assert member["address"] == "t24"


def test_a_finished_terminal_id_is_an_identity_error(fake: FakeHc, monkeypatch) -> None:
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    fake.terminals["t1"]["state"] = "finished"
    with pytest.raises(host.IdentityError, match="finished"):
        host.HcHost().own()


def test_a_terminal_pid_that_is_not_an_ancestor_is_an_identity_error(
    fake: FakeHc, monkeypatch
) -> None:
    monkeypatch.setattr(host, "_process_parents", lambda: _chain(777))
    with pytest.raises(host.IdentityError, match="not this process or an ancestor"):
        host.HcHost().own()
    assert isinstance(host.IdentityError("x"), ValueError)


def test_an_unverifiable_terminal_is_an_identity_error(fake: FakeHc, monkeypatch) -> None:
    monkeypatch.setenv("HC_TERMINAL_ID", "t99")
    with pytest.raises(host.IdentityError, match="could not verify"):
        host.HcHost().own()


def test_details_for_another_terminal_are_an_identity_error(fake: FakeHc, monkeypatch) -> None:
    monkeypatch.setattr(host.HcHost, "_detail", lambda self, terminal: fake.terminals["t1"])
    with pytest.raises(host.IdentityError):
        host.HcHost().own()


def test_a_terminal_without_a_pid_is_an_identity_error(fake: FakeHc) -> None:
    fake.terminals["t24"]["pid"] = None
    with pytest.raises(host.IdentityError):
        host.HcHost().own()


def test_an_empty_process_inventory_never_proves_identity(fake: FakeHc, monkeypatch) -> None:
    monkeypatch.setattr(host, "_process_parents", lambda: {})
    with pytest.raises(host.IdentityError):
        host.HcHost().own()


def test_a_live_unlabelled_terminal_is_genuinely_not_a_member(
    fake: FakeHc, monkeypatch
) -> None:
    fake.terminals["t24"]["labels"] = {}
    assert host.HcHost().own() is None


def test_no_terminal_id_is_none_not_an_error() -> None:
    assert host.HcHost(terminal_id=None).own() is None


# ---------- Devin identity: a detached tool chain stays refused ----------
#
# Devin's tool processes hang off a spawned `devin acp` child through MSYS
# shells that can exec and die, leaving dead pids the ancestry walk cannot
# pass. Nothing less than ancestry proves identity: HC_TERMINAL_ID and the
# per-terminal HC_SCOPE are process-readable bearer values any same-user
# process can copy, so env comparison would let one process speak as another
# terminal — the exact adoption class own() exists to refuse.


def _detached_chain() -> dict[int, int]:
    """A parent map where this process's chain dies before the terminal pid."""
    return {os.getpid(): 4242, 4242: 26064}


def test_own_refuses_a_process_carrying_copied_terminal_env(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copied HC_TERMINAL_ID + HC_SCOPE is self-asserted: without ancestry, refuse."""
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HC_SCOPE", "0-copied-scope")
    monkeypatch.setattr(host, "_process_parents", _detached_chain)
    with pytest.raises(host.IdentityError, match="not this process or an ancestor"):
        host.HcHost().own()


# ---------- Q-558/Q-1428: Git Bash detaches the MSYS child tree ----------
#
# A shared console does not establish ancestry. MSYS's own live process table
# does: its exec emulation keeps the shim's logical parent after the Windows
# creator pid dies.


def _msys_exec_detached_chain() -> dict[int, int]:
    """Native parentage for python -> live shim -> dead shim, beside a real shell."""
    return {
        os.getpid(): 4242,
        4242: 26064,
        2000: 1944,
        1944: 0,
    }


def test_own_accepts_the_msys_exec_shim_shape(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Q-1428: the activated sh shim execs python after MSYS detaches creator ancestry."""
    monkeypatch.setattr(host, "_process_parents", _msys_exec_detached_chain)
    monkeypatch.setattr(host, "_msys_process_parents", lambda: {os.getpid(): 2000})
    member = host.HcHost().own()
    assert member is not None
    assert member["name"] == "dev-codex"
    assert member["address"] == "t24"


def test_an_outside_msys_tree_cannot_claim_the_terminal(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outsider can carry copied env and use MSYS, but its tree never reaches t24."""
    parents = _msys_exec_detached_chain()
    parents[2000] = 777
    parents[777] = 0
    monkeypatch.setenv("HC_SCOPE", "0-copied-scope")
    monkeypatch.setattr(host, "_process_parents", lambda: parents)
    monkeypatch.setattr(host, "_msys_process_parents", lambda: {os.getpid(): 2000})
    with pytest.raises(host.IdentityError, match="not this process or an ancestor"):
        host.HcHost().own()


def test_a_msys_logical_parent_outside_the_live_native_table_cannot_verify(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The MSYS edge is not a resurrection proof for a dead or recycled pid."""
    parents = _msys_exec_detached_chain()
    del parents[2000]
    monkeypatch.setattr(host, "_process_parents", lambda: parents)
    monkeypatch.setattr(host, "_msys_process_parents", lambda: {os.getpid(): 2000})
    with pytest.raises(host.IdentityError, match="not this process or an ancestor"):
        host.HcHost().own()


def test_parse_msys_ps_parents_translates_logical_ppids_to_winpids() -> None:
    text = """      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND
   164734  164733  164733      16468  ?         197609 09:20:15 /c/tools/python
   164733       1  164733      11304  ?         197609 09:20:15 /usr/bin/bash
   164732       1  164732      17556  ?         197609 09:20:15 /usr/bin/ps
"""
    assert host._parse_msys_ps_parents(text) == {16468: 11304}


def test_parse_msys_ps_parents_ignores_malformed_and_orphaned_rows() -> None:
    text = """      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND
   164734  164733  164733      16468  ?         197609 09:20:15 /c/tools/python
   164735       1  164735      17556  ?         197609 09:20:15 /usr/bin/orphan
not-a-process-row
"""
    assert host._parse_msys_ps_parents(text) == {}


def test_hc_binding_counts_a_provider_reached_only_through_the_overlay(
    fake: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v2 provider pid reaches the terminal through Git logical parentage."""
    fake.terminals["t24"]["foreground"]["pid"] = 1944
    monkeypatch.setattr(
        host, "_process_parents",
        lambda: {222: 999, 999: 0, 1944: 0, 2000: 1944},
    )
    monkeypatch.setattr(host, "_msys_process_parents", lambda: {222: 2000})
    _binding(tmp_path, "t24", _v2(provider_pid=222))
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] == "ses_t24"
    assert member["session_reason"] == "v2 binding"


def test_all_members_reads_the_msys_map_once_for_the_whole_listing(
    fake: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several overlay bindings share one ps.exe read, not one per member."""
    fake.add(_terminal(
        "t25", team="dev", role="devin", app="devin", state="done",
        pid=3000, created_ms=1794205754478,
    ))
    fake.terminals["t24"]["foreground"]["pid"] = 1944
    fake.terminals["t25"]["foreground"]["pid"] = 3000
    parents = {
        222: 999, 999: 0, 1944: 0, 2000: 1944,
        333: 888, 888: 0, 3000: 0, 4000: 3000,
    }
    monkeypatch.setattr(host, "_process_parents", lambda: parents)
    reads: list[int] = []

    def msys_parents() -> dict[int, int]:
        reads.append(1)
        return {222: 2000, 333: 4000}

    monkeypatch.setattr(host, "_msys_process_parents", msys_parents)
    _binding(tmp_path, "t24", _v2(provider_pid=222))
    _binding(tmp_path, "t25", _v2(
        terminal="t25", terminal_created_ms=1794205754478, provider="devin",
        session_id="ses_t25", provider_pid=333,
    ))
    members = {m["address"]: m for m in host.HcHost().all_members()}
    assert members["t24"]["session_id"] == "ses_t24"
    assert members["t25"]["session_id"] == "ses_t25"
    assert len(reads) == 1


@pytest.mark.skipif(os.name != "nt", reason="Git ps.exe is a Windows path")
def test_msys_ps_missing_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_msys_process_parents
) -> None:
    monkeypatch.setattr(host, "_MSYS_PS_CANDIDATES", (tmp_path / "missing-ps.exe",))
    assert real_msys_process_parents() == {}


@pytest.mark.skipif(os.name != "nt", reason="Git ps.exe is a Windows path")
def test_msys_ps_timeout_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_msys_process_parents
) -> None:
    ps = tmp_path / "ps.exe"
    ps.write_text("", encoding="utf-8")
    monkeypatch.setattr(host, "_MSYS_PS_CANDIDATES", (ps,))

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 2)

    monkeypatch.setattr(host.spawn, "run", timeout)
    assert real_msys_process_parents() == {}


@pytest.mark.skipif(os.name != "nt", reason="Git ps.exe is a Windows path")
def test_msys_ps_nonzero_exit_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_msys_process_parents
) -> None:
    ps = tmp_path / "ps.exe"
    ps.write_text("", encoding="utf-8")
    monkeypatch.setattr(host, "_MSYS_PS_CANDIDATES", (ps,))
    monkeypatch.setattr(
        host.spawn, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", ""),
    )
    assert real_msys_process_parents() == {}


def test_a_detached_process_on_the_terminals_console_is_refused(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "_process_parents", _detached_chain)
    monkeypatch.setattr(
        host, "_console_process_ids", lambda: {os.getpid(), 4242, 1944}, raising=False)
    with pytest.raises(host.IdentityError):
        host.HcHost().own()


def test_a_console_holding_only_another_terminal_is_refused(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "_process_parents", _detached_chain)
    monkeypatch.setattr(
        host, "_console_process_ids", lambda: {os.getpid(), 4242, 777}, raising=False)
    with pytest.raises(host.IdentityError, match="not this process or an ancestor"):
        host.HcHost().own()


def test_a_detached_msys_error_says_to_use_powershell(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "_process_parents", _detached_chain)
    monkeypatch.setattr(host, "process_chain", lambda: [
        {"pid": os.getpid(), "parent_pid": 4242, "image_name": "python.exe"},
        {"pid": 4242, "parent_pid": 26064, "image_name": "sh.exe"},
    ])
    with pytest.raises(host.IdentityError) as exc:
        host.HcHost().own()
    assert "run hx say from PowerShell" in str(exc.value)
    assert "terminal t24" in str(exc.value)


# ---------- F16: hc-binding v2 reader ----------


def _v2(**fields) -> dict:
    data = {
        "v": 2,
        "terminal": "t24",
        "terminal_created_ms": 1794205754477,
        "provider": "codex",
        "session_id": "ses_t24",
        "provider_pid": 1944,
        "written_ms": 1794206001990,
    }
    data.update(fields)
    return data


def test_a_v2_binding_for_the_terminal_pid_counts(
    fake: FakeHc, tmp_path: Path
) -> None:
    _binding(tmp_path, "t24", _v2())
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] == "ses_t24"
    assert member["session_reason"] == "v2 binding"


def test_a_v2_binding_for_the_foreground_pid_counts(
    fake: FakeHc, tmp_path: Path, monkeypatch
) -> None:
    fake.terminals["t24"]["foreground"]["pid"] = 2001
    monkeypatch.setattr(host, "_process_parents", lambda: {1944: 0, 2001: 1944})
    _binding(tmp_path, "t24", _v2(provider_pid=2001))
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] == "ses_t24"


def test_a_powershell_wrapped_provider_pid_counts(
    fake: FakeHc, tmp_path: Path, monkeypatch
) -> None:
    """The F16 case: terminal pid is the shell, the provider is its descendant."""
    fake.terminals["t24"]["pid"] = 111
    fake.terminals["t24"]["foreground"]["pid"] = 111
    _binding(tmp_path, "t24", _v2(provider_pid=222))
    monkeypatch.setattr(host, "_process_parents", lambda: {222: 111, 111: 0})
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] == "ses_t24"


@pytest.mark.parametrize("data,reason_part", [
    (_v2(terminal="t99"), "different terminal"),
    (_v2(terminal_created_ms=1), "another terminal generation"),
    (_v2(provider="claude"), "is not 'codex'"),
    (_v2(provider_pid="1944"), "no provider pid"),
    (_v2(session_id=""), "no session id"),
    (_v2(v=3), "unsupported binding version"),
])
def test_a_v2_binding_is_rejected_per_rule(
    fake: FakeHc, tmp_path: Path, data: dict, reason_part: str
) -> None:
    _binding(tmp_path, "t24", data)
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert reason_part in str(member["session_reason"])


def test_a_reused_address_rejects_the_old_binding(
    fake: FakeHc, tmp_path: Path
) -> None:
    """A new terminal generation has a different created_ms; the old binding is stale."""
    fake.terminals["t24"]["created_ms"] = 1794210000000
    _binding(tmp_path, "t24", _v2())
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert "generation" in str(member["session_reason"])


def test_a_foreign_live_provider_pid_is_rejected(
    fake: FakeHc, tmp_path: Path, monkeypatch
) -> None:
    _binding(tmp_path, "t24", _v2(provider_pid=555))
    monkeypatch.setattr(host, "_process_parents", lambda: {555: 777, 777: 0})
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert "descendant" in str(member["session_reason"])


def test_a_dead_provider_pid_is_rejected(
    fake: FakeHc, tmp_path: Path, monkeypatch
) -> None:
    _binding(tmp_path, "t24", _v2(provider_pid=555))
    monkeypatch.setattr(host, "_process_parents", lambda: {111: 0})
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None


@pytest.mark.parametrize("provider_pid", [1944, 2001])
def test_dead_terminal_or_foreground_pid_cannot_validate_a_binding(
    fake: FakeHc, tmp_path: Path, monkeypatch, provider_pid: int,
) -> None:
    fake.terminals["t24"]["foreground"]["pid"] = 2001
    _binding(tmp_path, "t24", _v2(provider_pid=provider_pid))
    monkeypatch.setattr(host, "_process_parents", lambda: {777: 0})
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert "live" in member["session_reason"]


@pytest.mark.parametrize("version", [0, 3, "2", True, None])
def test_unknown_binding_versions_cannot_downgrade_to_v1(
    fake: FakeHc, tmp_path: Path, version,
) -> None:
    _binding(tmp_path, "t24", _v2(v=version, pid=1944,
                                terminal_created_ms=1, provider="claude"))
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert "version" in member["session_reason"]


def test_no_binding_file_says_so(fake: FakeHc) -> None:
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
    assert "binding file" in str(member["session_reason"])


def test_a_v1_binding_counts_under_the_old_pid_rule(
    fake: FakeHc, tmp_path: Path
) -> None:
    _binding(tmp_path, "t24", {
        "terminal": "t24", "session_id": "ses_v1", "pid": 1944, "cwd": "C:\\repo",
    })
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] == "ses_v1"
    assert "v1" in str(member["session_reason"])


def test_a_v1_binding_for_a_relaunched_pid_is_rejected(
    fake: FakeHc, tmp_path: Path
) -> None:
    _binding(tmp_path, "t24", {
        "terminal": "t24", "session_id": "ses_stale", "pid": 999, "cwd": "C:\\repo",
    })
    member = {m["address"]: m for m in host.HcHost().all_members()}["t24"]
    assert member["session_id"] is None
