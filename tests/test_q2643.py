"""A finished HC window can retire only its own unknown operation."""

import json
import subprocess
from uuid import uuid4

import pytest

from hx import context, host, ledger, say


NAME = "dev-devin1"
OLD = "devin-pane:t11x"
LIVE = "devin-pane:t121"
RESET = f"reset:{NAME}"
CREATED = 1798014382595


@pytest.fixture
def windows(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    led = ledger.Ledger(leases_path=tmp_path / "leases.json", repo_root=tmp_path,
                        ledger_path=tmp_path / "ledger.json", lock_path=tmp_path / "ledger.lock")
    current = host.Member(name=NAME, team="dev", role="devin1", kind="devin",
                          address="t121", created_ms=1798022394739, status="idle",
                          session_id=None, turn=8)
    hc = host.HcHost("t24")
    hc.own = lambda: host.Member(name="dev-lead", team="dev", role="lead")
    hc.all_members = lambda: [current.copy()]
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(context, "telemetry", lambda *args: {
        "session_id": LIVE, "utilisation": .80, "sampled_at": context._now().isoformat()})
    monkeypatch.setattr(ledger, "default_ledger", lambda: led)
    monkeypatch.setattr(say, "DELIVERY_WAIT_SECONDS", 0)
    listing = [{"address": "t11x", "state": "finished", "reason": "killed"},
               {"address": "t121", "state": "live"}]
    details = {"t11x": dict(listing[0], created_ms=CREATED),
               "t121": dict(listing[1], created_ms=current["created_ms"])}

    def run(*args, **kwargs):
        if args[0] == "ls" and "--all" in args:
            data = {"terminals": listing}
        elif args[0] == "get":
            data = details.get(args[1])
        else:
            pytest.fail(f"unexpected host operation {args}")
        return subprocess.CompletedProcess(args, 0, json.dumps(data))

    hc._run = run
    return context.Controller(led, {"team_prefix": "dev-"}), current, listing, details


def seed(controller, key):
    record = dict(agent=NAME, team="dev", role="devin1", provider_kind="devin",
                  address="t11x", terminal_created_ms=CREATED, token=str(uuid4()),
                  requested_at="2026-12-23T10:29:51.649210+00:00")
    if key == RESET:
        record.update(state="reset-unknown", reset_of=NAME, session_id=OLD)
    else:
        record.update(state="compact-unknown", phase="unknown", source="watch")
    controller.ledger.mutate_leases(lambda data: data["sessions"].update({key: record}))
    return record


@pytest.mark.parametrize("key", [OLD, RESET])
def test_recover_finished_window(windows, key):
    controller, _, _, _ = windows
    operation = seed(controller, key)
    result = controller.recover(NAME)
    assert result["action"] == "recovered", result
    data = controller.ledger._load_leases()
    assert not data["sessions"]
    audit, = data["compact_recovery_audit"]
    assert audit["operation"] == operation and audit["operation_session"] == OLD
    assert audit["replacement"]["address"] == "t121"
    assert audit["proof"] == "finished-window"


@pytest.mark.parametrize("key", [OLD, RESET])
@pytest.mark.parametrize("case", ["live", "missing", "unreadable", "reused", "duplicate",
                                  "changed detail", "no replacement", "wrong role", "wrong token"])
def test_keep_without_exact_proof(windows, key, case):
    controller, current, listing, details = windows
    if case == "live":
        listing[0]["state"] = "live"
    elif case == "missing":
        del listing[0]
    elif case == "unreadable":
        details.clear()
    elif case == "reused":
        details["t11x"]["created_ms"] += 1
    elif case == "duplicate":
        listing.append(dict(listing[0], state="live"))
    elif case == "changed detail":
        details["t11x"]["state"] = "live"
    elif case == "no replacement":
        del listing[1]
    elif case == "wrong role":
        current["role"] = "devin2"
    operation = seed(controller, key)
    result = controller.recover(NAME, token="other" if case == "wrong token" else None)
    assert result["action"] == "keep", result
    data = controller.ledger._load_leases()
    assert data["sessions"] == {key: operation}
    assert not data.get("compact_recovery_audit")


def test_delivery_releases_only_finished_window(windows):
    controller, current, _, _ = windows
    old = seed(controller, OLD)
    live = dict(old, address="t121", terminal_created_ms=current["created_ms"],
                state="compacting", phase="requested", token=str(uuid4()))
    controller.ledger.mutate_leases(lambda data: data["sessions"].update({LIVE: live}))
    assert not say._admit_delivery(NAME, "sender", current)[0]
    assert controller.ledger._load_leases()["sessions"] == {LIVE: live}
