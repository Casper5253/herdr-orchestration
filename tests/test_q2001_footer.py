"""Synthetic Q-2001 footer-readiness probes for Free cloud pane attachment."""

import json
import time

import pytest

from hx import cloud_worker, host, usage
from hx.__main__ import main


def _roster():
    return {
        f"dev-{role}": {
            "team": "dev", "role": role, "name": f"dev-{role}", "address": f"t-{role}",
            "terminal": f"t-{role}", "status": "idle", "session_id": f"session-{role}",
        }
        for role in ("lead", "sol2", "cloud2")
    }


def _write_registry(registry, status="available"):
    registry.write_text(json.dumps({"slots": [{
        "slot": "DEVIN-CLOUD-01", "session_id": "only-test-id", "billing_mode": "free",
        "status": status,
    }]}), encoding="utf-8")


def _reserved_pane(tmp_path, monkeypatch, capsys, screens, *, session="only-test-id",
                   parent="t-sol2", detail_fail_at=None, race_reservation=False,
                   detail_updates=None, race_session=False, race_session_at=None,
                   detail_omissions=None):
    policy = usage.load_policy()
    roster = _roster()
    worker = roster.pop("dev-cloud2")
    worker["created_ms"] = 4242
    registry = cloud_worker.registry_path()
    _write_registry(registry)
    state = {"reads": 0, "details": 0, "binding_session": worker["session_id"]}

    def detail(self, address):
        assert address == "t-cloud2"
        state["details"] += 1
        if detail_fail_at == state["details"]:
            raise ValueError("terminal disappeared")
        if race_session_at == state["details"]:
            data = json.loads(registry.read_text(encoding="utf-8"))
            data["slots"][0]["session_id"] = "changed-session"
            registry.write_text(json.dumps(data), encoding="utf-8")
        row = {
            "state": "live", "address": address, "parent": parent,
            "created_ms": worker["created_ms"],
            "labels": {"team": "dev", "role": "cloud2"},
            "foreground": {"argv": ["devin", "--cloud", "-r", session]},
        }
        updates = dict((detail_updates or {}).get(state["details"], {}))
        if "binding_session" in updates:
            state["binding_session"] = updates.pop("binding_session")
        row.update(updates)
        for key in (detail_omissions or {}).get(state["details"], ()):
            row.pop(key, None)
        return row

    def read_address(self, address, lines):
        assert address == "t-cloud2"
        state["reads"] += 1
        if race_reservation and state["reads"] == 1:
            data = json.loads(registry.read_text(encoding="utf-8"))
            data["slots"][0]["reservation"] = "changed-reservation"
            registry.write_text(json.dumps(data), encoding="utf-8")
        if race_session and state["reads"] == 1:
            data = json.loads(registry.read_text(encoding="utf-8"))
            data["slots"][0]["session_id"] = "changed-session"
            registry.write_text(json.dumps(data), encoding="utf-8")
        index = min(state["reads"] - 1, len(screens) - 1)
        value = screens[index]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setattr(host, "detect", lambda: host.HcHost("t-lead"))
    monkeypatch.setattr(host.HcHost, "own", lambda self: roster["dev-lead"])
    monkeypatch.setattr(host.HcHost, "team", lambda self, prefix: roster)
    monkeypatch.setattr(host.HcHost, "_detail", detail)
    monkeypatch.setattr(host.HcHost, "read_address", read_address)
    monkeypatch.setattr(host, "_hc_binding", lambda raw, parents=None, msys=None: (
        state["binding_session"], "synthetic binding"))
    monkeypatch.setattr(usage, "load_policy", lambda *args: policy)
    assert main(["cloud", "worker", "reserve", "DEVIN-CLOUD-01", "--role", "cloud2", "--json"]) == 0
    reservation = json.loads(capsys.readouterr().out)["reservation"]
    roster["dev-cloud2"] = {**worker, "kind": "devin"}
    return registry, reservation, state


def _attach_args(reservation=None):
    args = ["cloud", "worker", "attach", "DEVIN-CLOUD-01", "--terminal", "t-cloud2", "--json"]
    if reservation is not None:
        args.extend(["--reservation", reservation])
    return args


def _slot(registry):
    return json.loads(registry.read_text(encoding="utf-8"))["slots"][0]


def test_absent_free_footer_retries_the_same_verified_pane_until_ready(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["", "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)"])
    assert main(_attach_args()) == 0
    attached = json.loads(capsys.readouterr().out)
    assert attached["status"] == "attached"
    assert attached["holder_terminal"] == "t-cloud2"
    assert state["reads"] == 2
    assert _slot(registry)["attach_reservation"] == reservation


def test_a_stale_free_row_outside_the_footer_position_is_not_proof(tmp_path, monkeypatch, capsys):
    stale = ("prior output\nCloud · Free (powered by SWE-2.1)\n"
             "later output\nstill later\nlatest output\nbottom")
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, [stale, "Cloud · Free (powered by SWE-2.1)"])
    assert main(_attach_args()) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "attached"
    assert state["reads"] == 2
    assert _slot(registry)["attach_reservation"] == reservation


def test_absent_free_footer_retry_is_bounded(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [""])
    assert main(_attach_args()) == 1
    assert state["reads"] == 6
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


@pytest.mark.parametrize("mode", ["Metered", "Pro"])
def test_latest_paid_footer_after_a_stale_free_row_is_refused(tmp_path, monkeypatch, capsys, mode):
    screen = ("Cloud · Free (powered by SWE-2.1)\n"
              f"Cloud · {mode}")
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [screen])
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


@pytest.mark.parametrize("binding", ["wrong-session", "wrong-parent"])
def test_wrong_session_or_parent_binding_is_refused_without_retry(tmp_path, monkeypatch, capsys, binding):
    options = {
        "wrong-session": {"session": "wrong-session"},
        "wrong-parent": {"parent": "t-sol1"},
    }[binding]
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["", "Cloud \N{MIDDLE DOT} Free"], **options)
    assert main(_attach_args()) == 1
    assert state["reads"] == 0
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation


def test_wrong_reservation_is_refused_before_reading_the_pane(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud \N{MIDDLE DOT} Free"])
    assert main(_attach_args("wrong-reservation")) == 1
    assert state["reads"] == 0
    assert _slot(registry)["reservation"] == reservation


def test_a_reservation_change_during_footer_wait_fails_closed(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["", "Cloud \N{MIDDLE DOT} Free"], race_reservation=True)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == "changed-reservation"
    assert "holder_terminal" not in entry


def test_a_reservation_change_after_an_accepted_free_footer_cannot_attach(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], race_reservation=True)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 1
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == "changed-reservation"
    assert "holder_terminal" not in entry


def test_a_registry_session_change_after_an_accepted_free_footer_cannot_attach(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], race_session=True)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert entry["session_id"] == "changed-session"
    assert "holder_terminal" not in entry


def test_a_session_change_after_the_final_binding_check_preserves_cas(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], race_session_at=2)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert entry["session_id"] == "changed-session"
    assert "holder_terminal" not in entry


@pytest.mark.parametrize("missing", ["address", "created_ms", "labels"])
def test_each_required_identity_field_is_needed_after_an_accepted_free_footer(
    tmp_path, monkeypatch, capsys, missing,
):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], detail_omissions={2: (missing,)})
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


def test_missing_identity_evidence_after_an_accepted_free_footer_cannot_attach(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"],
        detail_omissions={2: ("address", "created_ms", "labels", "session_id")})
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


def test_a_pane_disappearing_after_an_accepted_free_footer_cannot_attach(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], detail_fail_at=2)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


@pytest.mark.parametrize("override", [
    {"created_ms": 9999},
    {"created_ms": "malformed"},
    {"address": "t-other"},
    {"binding_session": "session-other"},
    {"labels": {"team": "dev", "role": "cloud1"}},
    {"labels": {}},
    {"foreground": {"argv": ["devin", "--cloud", "-r", "wrong-session"]}},
    {"parent": "t-sol1"},
])
def test_a_binding_change_after_an_accepted_free_footer_cannot_attach(
    tmp_path, monkeypatch, capsys, override,
):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud · Free"], detail_updates={2: override})
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    assert state["details"] == 2
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation
    assert "holder_terminal" not in entry


def test_a_disappeared_pane_during_footer_wait_fails_closed(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["", "Cloud \N{MIDDLE DOT} Free"], detail_fail_at=2)
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation


@pytest.mark.parametrize("screen", [None, ValueError("malformed read")])
def test_a_malformed_footer_read_is_refused_without_retry(tmp_path, monkeypatch, capsys, screen):
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [screen])
    assert main(_attach_args()) == 1
    assert state["reads"] == 1
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["reservation"] == reservation


def test_fresh_provider_conflict_after_free_footer_is_refused(tmp_path, monkeypatch, capsys):
    registry, reservation, state = _reserved_pane(
        tmp_path, monkeypatch, capsys, ["Cloud \N{MIDDLE DOT} Free"],
        detail_updates={2: {"status": {"app": "codex", "state": "idle"}}},
    )
    before = registry.read_bytes()
    assert main(_attach_args(reservation)) == 1
    assert state["reads"] == 1 and state["details"] == 2
    assert registry.read_bytes() == before
    assert "holder_terminal" not in _slot(registry)


@pytest.mark.parametrize("screen", [
    "Cloud \N{MIDDLE DOT} Free / Metered",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1) / Pro",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1) ctrl+v to paste image in clipboard / Metered",
    "Cloud \N{MIDDLE DOT} Pro ctrl+v to paste image in clipboard",
    "Cloud \N{MIDDLE DOT} Free ctrl+v to paste image",
])
def test_ambiguous_free_billing_footer_is_refused(tmp_path, monkeypatch, capsys, screen):
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [screen])
    before = registry.read_bytes()
    assert main(_attach_args(reservation)) == 1
    assert state["reads"] == 1
    assert registry.read_bytes() == before
    assert "holder_terminal" not in _slot(registry)


@pytest.mark.parametrize("footer", [
    "Cloud \N{MIDDLE DOT} Free",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)                                     Alt+Enter for multiline prompts",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)                                  ctrl+v to paste image in clipboard\nUpdate v3000.17.20 available!",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)                                     ctrl+o details \N{MIDDLE DOT} alt+t thinking",
    "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)                      Press alt+m to switch between available models\nUpdate v3000.17.20 available!",
])
def test_current_real_free_footer_variants_attach(tmp_path, monkeypatch, capsys, footer):
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [footer])
    assert main(_attach_args(reservation)) == 0
    assert state["reads"] == 1 and state["details"] == 2
    assert _slot(registry)["holder_terminal"] == "t-cloud2"


def test_live_v3000_wrapped_free_footer_attaches(tmp_path, monkeypatch, capsys):
    screen = (
        "❭ Ask Devin to build features, fix bugs, or work on your code\n"
        "────────────────────────────────────────────────────────────────────────────────\n"
        "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)                                     "
        "Press Ctrl+O to view the full thinking trace\n"
        "Press alt+↑/alt+↓ to rate a response (thumbs\n"
        "up/down)\n"
        "Update v3000.18.2 available!"
    )
    registry, reservation, state = _reserved_pane(tmp_path, monkeypatch, capsys, [screen])
    assert main(_attach_args(reservation)) == 0
    assert state["reads"] == 1 and state["details"] == 2
    assert _slot(registry)["holder_terminal"] == "t-cloud2"
