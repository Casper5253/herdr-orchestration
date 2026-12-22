"""Synthetic finished-terminal file-only flying-claim recovery probes."""

import datetime as dt
import json
import os

import pytest

from hx import host
from hx.__main__ import main
from test_host_hc import _terminal, fake  # noqa: F401
from test_q2411_recover import bind, stranded  # noqa: F401

FINISHED_MS = 1797889163383


def _finish_original(fake):
    original = fake.terminals["t7"]
    original["state"] = "finished"
    original["finished_ms"] = FINISHED_MS
    original["reason"] = "killed"
    original["exit_code"] = 1
    bind(original, "claimed-session")
    return original


def _release_row(path, before):
    return json.loads(path.read_bytes()[len(before):])


def _refuse(stranded, fake):
    path, claim = stranded
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []


def _replace_claim_at(path, claim, value):
    rows = path.read_bytes().splitlines(keepends=True)
    row = json.loads(rows[-1])
    assert row["id"] == claim["id"]
    if value == "<missing>":
        row.pop("at", None)
    else:
        row["at"] = value
    rows[-1] = (json.dumps(row, ensure_ascii=True) + "\n").encode("utf-8")
    path.write_bytes(b"".join(rows))


def test_finished_original_with_exact_binding_recovers_once(stranded, fake, capsys):  # noqa: F811
    path, claim = stranded
    _finish_original(fake)
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"], "--outcome", "terminal finished"]) == 0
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
    assert fake.sent == [] and fake.keys == []
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert path.read_bytes() == after


def test_finished_original_without_live_provider_pid_recovers(stranded, fake, monkeypatch, capsys):  # noqa: F811
    path, claim = stranded
    _finish_original(fake)
    monkeypatch.setattr(host, "_process_parents", lambda: {os.getpid(): 10, 10: 0})
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 0
    assert "Flying seat available" in capsys.readouterr().out
    assert path.read_bytes() != before


def test_finished_original_hidden_from_roster_recovers(stranded, fake, capsys):  # noqa: F811
    path, claim = stranded
    _finish_original(fake)
    fake.order.remove("t7")
    astra = _terminal("t3", team="dev", role="astra", app="codex", state="idle", pid=42)
    fake.add(astra)
    bind(astra, "astra-session")
    before = path.read_bytes()
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 0
    assert "Flying seat available" in capsys.readouterr().out
    assert path.read_bytes() != before


@pytest.mark.parametrize("problem", [
    "missing", "malformed", "different-session", "wrong-provider", "wrong-provider-pid",
])
def test_missing_malformed_or_different_finished_binding_refuses(stranded, fake, problem):  # noqa: F811
    original = _finish_original(fake)
    binding_path = host._hc_state_dir() / "hc-bindings" / "t7.json"
    if problem == "missing":
        binding_path.unlink()
    elif problem == "malformed":
        binding_path.write_text("{", encoding="utf-8")
    elif problem == "different-session":
        bind(original, "other-session")
    else:
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
        if problem == "wrong-provider":
            binding["provider"] = "opencode"
        else:
            binding["provider_pid"] = 0
        binding_path.write_text(json.dumps(binding), encoding="utf-8")
    _refuse(stranded, fake)


def test_finished_detail_for_another_address_refuses(stranded, fake):  # noqa: F811
    original = _finish_original(fake)
    original["address"] = "t70"
    _refuse(stranded, fake)


@pytest.mark.parametrize("state,app_state", [("live", "working"), ("unknown", "idle")])
def test_live_or_unknown_original_terminal_refuses(stranded, fake, state, app_state):  # noqa: F811
    original = _finish_original(fake)
    original["state"] = state
    original["status"] = {"app": "codex", "state": app_state}
    _refuse(stranded, fake)


@pytest.mark.parametrize("finished_ms", [None, 0, -1, float("inf"), float("nan"), "1797889163383", True])
def test_missing_or_invalid_finished_ms_refuses(stranded, fake, finished_ms):  # noqa: F811
    original = _finish_original(fake)
    if finished_ms is None:
        original.pop("finished_ms", None)
    else:
        original["finished_ms"] = finished_ms
    _refuse(stranded, fake)


def test_wrong_created_ms_binding_refuses(stranded, fake):  # noqa: F811
    original = _finish_original(fake)
    original["created_ms"] += 1
    _refuse(stranded, fake)


def test_reused_address_with_new_generation_refuses(stranded, fake):  # noqa: F811
    original = _finish_original(fake)
    original["created_ms"] += 1000
    original["finished_ms"] = FINISHED_MS + 1
    _refuse(stranded, fake)


def test_reused_address_created_after_claim_with_matching_binding_refuses(stranded, fake):  # noqa: F811
    path, claim = stranded
    original = _finish_original(fake)
    claim_ms = int(dt.datetime.fromisoformat(claim["at"]).timestamp() * 1000)
    original["created_ms"] = claim_ms + 1000
    original["finished_ms"] = original["created_ms"] + 1000
    bind(original, "claimed-session")
    _refuse((path, claim), fake)


@pytest.mark.parametrize("value", [
    "<missing>", "not a timestamp", "2026-12-22T11:02:08.295233", 1797889163383,
])
def test_missing_malformed_or_uncomparable_claim_timestamp_refuses(stranded, fake, value):  # noqa: F811
    path, claim = stranded
    _finish_original(fake)
    _replace_claim_at(path, claim, value)
    _refuse((path, claim), fake)


def test_revived_between_rechecks_refuses(stranded, fake, monkeypatch):  # noqa: F811
    path, claim = stranded
    original = _finish_original(fake)
    before = path.read_bytes()
    detail = host.HcHost._detail
    reads = 0

    def reviving(self, terminal):
        nonlocal reads
        if terminal != "t7":
            return detail(self, terminal)
        reads += 1
        if reads >= 3:
            original["state"] = "live"
            original.pop("finished_ms", None)
        return dict(original)

    monkeypatch.setattr(host.HcHost, "_detail", reviving)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads >= 3
    assert path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []


@pytest.mark.parametrize("foreign", [False, True])
def test_original_session_moved_elsewhere_refuses(stranded, fake, foreign):  # noqa: F811
    _finish_original(fake)
    moved = _terminal(
        "t4", team=None if foreign else "dev", role=None if foreign else "sol2",
        app="codex", state="working", pid=43)
    fake.add(moved)
    bind(moved, "claimed-session")
    _refuse(stranded, fake)


@pytest.mark.parametrize("mutation", ["finished-ms", "created-ms", "binding-session", "binding-provider"])
def test_changed_finished_identity_between_rechecks_refuses(stranded, fake, monkeypatch, mutation):  # noqa: F811
    path, claim = stranded
    original = _finish_original(fake)
    before = path.read_bytes()
    detail = host.HcHost._detail
    reads = 0

    def changing(self, terminal):
        nonlocal reads
        if terminal != "t7":
            return detail(self, terminal)
        reads += 1
        if reads == 3:
            binding_path = host._hc_state_dir() / "hc-bindings" / "t7.json"
            if mutation == "finished-ms":
                original["finished_ms"] += 1
            elif mutation == "created-ms":
                original["created_ms"] += 1
            else:
                binding = json.loads(binding_path.read_text(encoding="utf-8"))
                if mutation == "binding-session":
                    binding["session_id"] = "other-session"
                else:
                    binding["provider"] = "opencode"
                binding_path.write_text(json.dumps(binding), encoding="utf-8")
        return dict(original)

    monkeypatch.setattr(host.HcHost, "_detail", changing)
    assert main(["fly", "release", "--recover-inbox", claim["id"]]) == 1
    assert reads >= 3
    assert path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []
