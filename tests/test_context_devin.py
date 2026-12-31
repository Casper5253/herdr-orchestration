
import copy
import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from hx import checkpoint, context, host, ledger


@pytest.fixture
def controller(tmp_path, monkeypatch):
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path / "ledger.json",
                        leases_path=tmp_path / "leases.json", lock_path=tmp_path / "lock")
    led.add_task("t", "Devin work", "dev-devin", ["owned.py"], base_commit="base")
    led.set_status("t", "done")
    cp = tmp_path / "checkpoint.md"
    cp.write_text("## Decisions\nKeep the design.\n\n## Exact errors\nNone.\n\n## Next action\nRun acceptance.\n\n## References\nDocs.\n", encoding="utf-8")
    monkeypatch.setattr(checkpoint, "validate_checkpoint", lambda *a, **kw: {"ok": True, "checkpoint": str(cp)})
    monkeypatch.setattr(checkpoint, "_run_git", lambda *a: (0, "", ""))
    c = context.Controller(led, {"team_prefix": "dev-", "context": {"verification_timeout_seconds": 0, "compact_wait_seconds": 0}})
    c.agent = host.member({"name": "dev-devin", "agent": "devin", "agent_status": "idle",
                           "pane_id": "wN:p6", "cwd": str(tmp_path)})
    c.footer = "SWE-2 High · accept edits    Context: 157k / 262k tokens (59%)\n"
    c.calls = []
    monkeypatch.setattr(context, "agent_info", lambda name: copy.deepcopy(c.agent))
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=200: c.footer)

    def send_checked(name, text, **kwargs):
        c.calls.append((name, text, kwargs))
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    monkeypatch.setattr(context, "_send_checked", send_checked)
    return c


@pytest.mark.parametrize("text,expected", [
    ("SWE-2 High · accept edits    Context: 157k / 262k tokens (59%)", (157000.0, 262000.0)),
    ("44k / 262k (16%)", (44000.0, 262000.0)),
    ("SWE-2 Max · accept edits    Context: 1.5M / 2M tokens (75%)", (1500000.0, 2000000.0)),
    ("Context: 300k / 262k tokens (114%)", (300000.0, 262000.0)),
    ("Context: 52k / 262k tokens (20%)", (52000.0, 262000.0)),
])
def test_parse_devin_footer_usage_forms(text, expected):
    assert context._parse_devin_footer(text) == expected


@pytest.mark.parametrize("text", [
    "",
    "Pro · 100% remaining (resets in 23h 20m)",
    "SWE-2 High · accept edits",
    "   orchestration\n- Implement H1 CLI task fr... -\n> Ask Devin to build featur...\n-----------------------------\nSWE-2 High · accept edits\n",
    "Context: 157k / 262k tokens (20%)",
    "Context: 44k / 0 tokens (0%)",
])
def test_parse_devin_footer_unknown_or_inconsistent(text):
    assert context._parse_devin_footer(text) is None


def test_parse_devin_footer_uses_last_matching_line():
    pane = (
        "Context: 90k / 262k tokens (34%)\n"
        "some scrolled output\n"
        "SWE-2 High · accept edits\n"
        "44k / 262k (16%)\n"
    )
    assert context._parse_devin_footer(pane) == (44000.0, 262000.0)


def test_parse_devin_footer_scans_past_a_non_footer_last_line():
    """The hc screen keeps the update nag below the Devin footer."""
    pane = (
        "some scrolled output\n"
        "SWE-2 High · bypass                  Context: 118k / 262k tokens (45%)\n"
        "Update v3000.12.32 available!\n"
    )
    assert context._parse_devin_footer(pane) == (118000.0, 262000.0)


def test_parse_devin_footer_stops_at_a_present_but_broken_footer():
    """A footer-shaped line that fails its own consistency check is present-but-
    unreadable, so it stays unknown instead of falling back to a stale line."""
    pane = (
        "Context: 90k / 262k tokens (34%)\n"
        "Context: 157k / 262k tokens (20%)\n"
    )
    assert context._parse_devin_footer(pane) is None


def test_parse_devin_footer_never_crosses_the_footer_block_into_output():
    """Codex's screen: a Context example in task output above the footer block
    must never become telemetry."""
    pane = (
        "Context: 210k / 262k tokens (80%)\n"
        "Ask Devin to build features\n"
        "SWE-2 High | accept edits\n"
        "Pro | 100% remaining (resets in 23h 20m)\n"
    )
    assert context._parse_devin_footer(pane) is None


@pytest.mark.parametrize("pane,expected", [
    ("SWE-2 High · bypass                  Context: 118k / 262k tokens (45%)\n"
     "Update v3000.12.32 available!\n", "SWE-2 High"),
    ("SWE-2 High · bypass\n44k / 262k (16%)\n", "SWE-2 High"),
    ("SWE-2 Max | accept edits\nPro | 100% remaining (resets in 23h 20m)\n", "SWE-2 Max"),
    ("Context: 52k / 262k tokens (20%)\n", None),
    ("Pro | 100% remaining (resets in 23h 20m)\n", None),
    ("Context: 210k / 262k tokens (80%)\nAsk Devin to build features\n"
     "SWE-2 High | accept edits\n", "SWE-2 High"),
])
def test_devin_footer_label_reads_the_model_line(pane, expected):
    """The label comes from the footer block's model line whether or not it
    shares a line with Context — the narrow two-line footer included."""
    assert context._devin_footer_label(pane) == expected


def test_devin_telemetry_reads_the_footer_above_an_update_nag(controller):
    controller.footer = (
        "work output\n"
        "SWE-2 High · bypass                  Context: 118k / 262k tokens (45%)\n"
        "Update v3000.12.32 available!\n"
    )
    sample = context.telemetry(controller.agent, {})
    assert sample["session_id"] == "devin-pane:wN:p6"
    assert sample["utilisation"] == pytest.approx(118 / 262)
    assert context._timestamp(sample["sampled_at"]) is not None


def _write_devin_transcript(root, name, steps, *, model="SWE-2.1 XHigh"):
    path = root / name / "transcript.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema_version": "ATIF-v1.7",
        "session_id": "cleaned-real-shape",
        "agent": {"name": "devin", "model_name": model},
        "steps": steps,
        "final_metrics": {"total_prompt_tokens": 11754194, "total_completion_tokens": 36101},
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_devin_telemetry_prefers_provider_prompt_tokens_over_screen_footer(controller, monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    now = context._now().isoformat()
    _write_devin_transcript(tmp_path, "dev-devin", [
        {"step_id": 1, "timestamp": now, "metrics": {"prompt_tokens": 256349, "completion_tokens": 10}},
    ])
    controller.footer = "Context: 126k / 262k tokens (48%)" + chr(10)
    sample = context.telemetry(controller.agent, {})
    assert sample["utilisation"] == pytest.approx(256349 / 262144)
    assert sample["source"] == "transcript"
    assert sample["at_least"] is False


def test_devin_transcript_compaction_uses_latest_step_not_cumulative_or_peak(controller, monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_devin_transcript(tmp_path, "dev-devin", [
        {"step_id": 50, "timestamp": "2026-12-30T17:07:00.484455+00:00", "metrics": {"prompt_tokens": 217711}},
        {"step_id": 51, "timestamp": "2026-12-30T17:07:31.307452+00:00", "metrics": {"prompt_tokens": 54012}},
    ])
    sample = context.telemetry(controller.agent, {})
    assert sample["utilisation"] == pytest.approx(54012 / 262144)
    assert sample["sampled_at"] == "2026-12-30T17:07:31.307452+00:00"


def test_cleaned_real_transcript_fixture_proves_compaction_drop(controller, monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    fixture = json.loads((Path(__file__).parent / "fixtures" / "devin-transcript-compaction-cleaned.json").read_text(encoding="utf-8"))
    _write_devin_transcript(tmp_path, "dev-devin", fixture["steps"], model=fixture["agent"]["model_name"])
    sample = context.telemetry(controller.agent, {})
    assert sample["utilisation"] == pytest.approx(54012 / 262144)
    assert sample["utilisation"] < 217711 / 262144
    assert sample["sampled_at"] == "2026-12-30T17:07:31.307452+00:00"


def test_devin_transcript_without_a_readable_window_says_at_least(controller, monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    now = context._now().isoformat()
    _write_devin_transcript(tmp_path, "dev-devin", [
        {"step_id": 1, "timestamp": now, "metrics": {"prompt_tokens": 150000}},
    ], model="unknown future label")
    controller.footer = "SWE-2 High · accept edits" + chr(10)
    sample = context.telemetry(controller.agent, {"context_limits": {"unknown-future-label": 200000}})
    assert sample["utilisation"] == pytest.approx(.75)
    assert sample["at_least"] is True


def test_devin_session_uses_pane_identity():
    assert context._session(host.member({"agent": "devin", "name": "dev-devin", "pane_id": "wN:p6"})) == "devin-pane:wN:p6"
    assert context._session(host.member({"agent": "devin", "name": "dev-devin"})) == "devin-pane:dev-devin"
    assert context._session({"agent": "devin"}) == ""


def test_devin_telemetry_parses_footer(controller):
    sample = context.telemetry(controller.agent, {})
    assert sample["session_id"] == "devin-pane:wN:p6"
    assert sample["utilisation"] == pytest.approx(157 / 262)
    assert context._timestamp(sample["sampled_at"]) is not None


def test_devin_telemetry_unknown_without_footer(controller, monkeypatch):
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=200: "Pro · 100% remaining (resets in 23h 20m)\n")
    sample = context.telemetry(controller.agent, {})
    assert sample["utilisation"] is None
    assert sample["sampled_at"] is None


def test_r1_prose_ratio_is_not_footer_telemetry(controller):
    controller.footer = (
        "Example for the parser: Context: 210k / 262k tokens (80%)\n"
        "Ask Devin to build features\n"
        "SWE-2 High | accept edits\n"
        "Pro | 100% remaining (resets in 23h 20m)\n"
    )
    sample = context.telemetry(controller.agent, {})
    assert sample["utilisation"] is None
    assert sample["sampled_at"] is None


def test_devin_telemetry_unknown_when_read_fails(controller, monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "herdr")
    monkeypatch.setattr(context, "_herdr_read", fail)
    assert context.telemetry(controller.agent, {})["utilisation"] is None


def test_decide_compact_at_task_boundary(controller):
    decision = controller.decide("dev-devin")
    assert decision["action"] == "compact"
    assert decision["task_id"] == "t"
    assert decision["pressure"] is False
    assert any("/compact" in step for step in decision["steps"])
    assert not any("/clear" in step for step in decision["steps"])


def test_decide_compact_under_pressure_mid_task(controller):
    controller.ledger.set_status("t", "in_progress")
    controller.footer = "Context: 210k / 262k tokens (80%)\n"
    decision = controller.decide("dev-devin", related=True)
    assert decision["action"] == "compact"
    assert decision["pressure"] is True
    assert decision["mid_task"] is True
    assert "during active task" in decision["reason"]


def test_decide_compact_needed_without_registered_task(controller, tmp_path):
    controller.ledger = ledger.Ledger(
        repo_root=tmp_path,
        ledger_path=tmp_path / "empty-ledger.json",
        leases_path=tmp_path / "empty-leases.json",
        lock_path=tmp_path / "empty-lock",
    )
    controller.footer = "Context: 210k / 262k tokens (80%)\n"
    decision = controller.decide("dev-devin")
    assert decision["action"] == "compact-needed"
    assert "no hx task is registered" in decision["reason"]
    assert "hx compact" in " ".join(decision["steps"])


def test_decide_keep_below_threshold(controller):
    controller.footer = "44k / 262k (16%)\n"
    decision = controller.decide("dev-devin")
    assert decision["action"] == "keep"
    assert "below boundary threshold" in decision["reason"]


def test_decide_keep_retains_warm_context_for_related_task(controller):
    assert controller.decide("dev-devin", related=True)["action"] == "keep"


def test_decide_keep_when_footer_unknown(controller):
    controller.footer = "Pro · 100% remaining (resets in 23h 20m)\n"
    decision = controller.decide("dev-devin")
    assert decision["action"] == "keep"
    assert "telemetry unknown or stale" in decision["reason"]


def test_decide_keep_when_busy(controller):
    controller.agent["status"] = "working"
    decision = controller.decide("dev-devin")
    assert decision["action"] == "keep"
    assert "not idle" in decision["reason"]


def test_compact_keeps_devin_below_threshold(controller):
    controller.footer = "44k / 262k (16%)\n"
    result = controller.compact("dev-devin")
    assert result["action"] == "keep"
    assert "below boundary threshold" in result["reason"]
    assert not controller.calls


def test_compact_runs_standard_compaction_for_devin(controller, monkeypatch):
    assert controller.decide("dev-devin")["action"] == "compact"

    def read(name, lines=200):
        if lines <= 30:
            return controller.footer
        token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]["token"]
        return f"{token} Run acceptance."

    def send_checked(name, text, **kwargs):
        controller.calls.append((name, text, kwargs))
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        if command == "/compact":
            lease = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]
            assert lease["state"] == "compacting"
            controller.footer = "Context: 40k / 262k tokens (15%)\n"
        return True

    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", read)

    result = controller.compact("dev-devin")
    assert result["action"] == "compacted"
    assert result["telemetry"]["utilisation"] == pytest.approx(40 / 262)
    assert controller.calls[0][1] == "/compact"
    assert not any("/clear" in str(call) for call in controller.calls)
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}


@pytest.mark.parametrize("transcript_exists", [False, True])
def test_old_completion_marker_cannot_authorize_recovery(controller, monkeypatch, tmp_path, transcript_exists):
    controller.agent["created_ms"] = 1
    path = tmp_path / "transcript.json"
    if transcript_exists:
        path.write_text('{"steps":[]}', encoding="utf-8")
    monkeypatch.setattr(context, "_devin_transcript_path", lambda agent: path)

    def compact(member, command):
        controller.calls.append((member["name"], command, {}))
        controller.footer = "Context compacted\n"
        return True

    monkeypatch.setattr(context, "_send_slash", compact)
    first = controller.compact("dev-devin")
    second = controller.compact("dev-devin")
    assert [call[1] for call in controller.calls] == ["/compact"]
    assert first["action"] == "compact-unknown"
    assert second["action"] == "keep"


@pytest.mark.parametrize("status,screen", [
    ("working", ""), ("idle", "Compacting"), ("working", "Compacting"),
])
def test_lower_devin_usage_during_compaction_never_starts_recovery(controller, monkeypatch, status, screen):
    def compact(member, command):
        controller.calls.append((member["name"], command, {}))
        controller.agent["status"] = status
        controller.footer = screen + "\nContext: 40k / 262k tokens (15%)\n"
        return True

    monkeypatch.setattr(context, "_send_slash", compact)
    controller.compact("dev-devin")
    assert [call[1] for call in controller.calls] == ["/compact"]


def test_devin_compaction_verifies_after_the_acknowledgement_turn(controller, monkeypatch):
    """docs/audit/devin.md: a compacted Devin footer can lose its Context field
    until the next turn; the acknowledgement turn restores it, and the drop is
    proven then instead of failing compact-unknown."""
    footer_gone = "Context compacted\nSWE-2 High � accept edits\n"

    controller.policy["context"]["compact_wait_seconds"] = 30
    monkeypatch.setattr(context, "COMPACTION_POLL_SECONDS", 0)

    def read(name, lines=200):
        if lines == 30 and controller.footer == "Compacting":
            controller.footer = footer_gone
            return "Compacting"
        if lines <= 30:
            return controller.footer
        token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]["token"]
        return f"{token} Run acceptance."

    def send_checked(name, text, **kwargs):
        controller.calls.append((name, text, kwargs))
        controller.footer = "Context: 40k / 262k tokens (15%)\n"
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        controller.footer = "Compacting"
        return True

    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", read)

    result = controller.compact("dev-devin")
    assert result["action"] == "compacted"
    assert result["telemetry"]["utilisation"] == pytest.approx(40 / 262)
    assert controller.calls[0][1] == "/compact"
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}


@pytest.mark.xfail(reason="Q-3520 supersedes deferred acknowledgement before provider proof", strict=False)
def test_devin_compaction_continues_when_the_pane_goes_working_mid_send(controller, monkeypatch):
    """Round-2 review finding 3: send_slash cannot verify submission once the
    pane is working, but the working pane proves the Enter started compaction;
    the deferred-footer reconciliation must still run rather than stranding a
    compact-unknown hold."""
    t = [0.0]
    monkeypatch.setattr(context.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(context.time, "sleep", lambda s: t.__setitem__(0, t[0] + s))
    controller.policy["context"]["compact_wait_seconds"] = 30
    footer_gone = "Context compacted\nSWE-2 High � accept edits\n"

    def info(name):
        agent = copy.deepcopy(controller.agent)
        if agent["status"] == "working" and t[0] >= 2:
            agent["status"] = "idle"
        return agent

    def read(name, lines=200):
        if lines <= 30:
            return controller.footer
        token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]["token"]
        return f"{token} Run acceptance."

    def send_checked(name, text, **kwargs):
        controller.calls.append((name, text, kwargs))
        controller.footer = "Context: 40k / 262k tokens (15%)\n"
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        controller.footer = footer_gone
        controller.agent["status"] = "working"
        return False

    monkeypatch.setattr(context, "agent_info", info)
    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", read)

    result = controller.compact("dev-devin")
    assert result["action"] == "compacted", result
    assert result["telemetry"]["utilisation"] == pytest.approx(40 / 262)
    assert controller.calls[0][1] == "/compact"
    assert any("Context compacted" in str(call[1]) for call in controller.calls)
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}


def test_devin_compaction_still_unknown_when_the_footer_never_proves_it(controller, monkeypatch):
    footer_gone = "Context compacted\nSWE-2 High � accept edits\n"

    def read(name, lines=200):
        if lines <= 30:
            return controller.footer
        token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]["token"]
        return f"{token} Run acceptance."

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        controller.footer = footer_gone
        return True

    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", read)

    result = controller.compact("dev-devin")
    assert result["action"] == "compact-unknown"
    sessions = json.loads(controller.ledger.leases_path.read_text())["sessions"]
    assert sessions["devin-pane:wN:p6"]["state"] == "compact-unknown"


def test_compact_sends_slash_compact_for_codex_too(controller, monkeypatch):
    controller.agent["kind"] = "codex"
    controller.agent["session_id"] = "sid"
    del controller.agent["address"]
    controller.sample = {"session_id": "sid", "utilisation": .7,
                         "sampled_at": context._now().isoformat()}
    monkeypatch.setattr(context, "telemetry", lambda *a: copy.copy(controller.sample))
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=200:
                        json.loads(controller.ledger.leases_path.read_text())["sessions"]["sid"]["token"] + " Run acceptance.")

    def send_checked(name, text, **kwargs):
        controller.calls.append((name, text, kwargs))
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        if command == "/compact":
            marker = context._now()
            controller.sample = context._ObservedSample(controller.sample, utilisation=.2,
                                                         sampled_at=marker.isoformat())
            controller.sample.compacted_at = marker
        return True

    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)

    result = controller.compact("dev-devin")
    assert result["action"] == "compacted"
    assert controller.calls[0][1] == "/compact"


@pytest.mark.parametrize("state", ["compact-unknown", "reset-unknown"])
def test_recover_names_the_task_that_still_reserves_the_seat(controller, state):
    """24 Dec 2026: the pane was idle and empty, yet recover asked for an idle empty pane.
    The real blocker was a stopped task that still reserved Devin 1 (Q-2763, case 4)."""
    sid = context._session(context.agent_info("dev-devin"))
    key = sid if state == "compact-unknown" else "reset:dev-devin"
    unknown = {"agent": "dev-devin", "session_id": sid, "token": "0" * 32, "state": state, "phase": "unknown",
               "reset_of": "dev-devin", "reserved_at": "2026-12-24T13:21:20+00:00", "requested_at": "2026-12-24T13:21:20+00:00"}
    task = {"agent": "dev-devin", "holder": "dev-devin", "state": "held", "task_id": "Q-2756-look1",
            "project": str(controller.ledger.repo_root / ".hx" / "ledger.json")}
    controller.ledger.mutate_leases(lambda leases: leases["sessions"].update({key: unknown, "dev-devin": task}))

    blocked = controller.recover("dev-devin")
    assert blocked["action"] == "keep"
    assert "task Q-2756-look1 still reserves this seat" in blocked["reason"]
    assert "hx task release Q-2756-look1 in " + str(controller.ledger.repo_root) in blocked["reason"]

    controller.ledger.mutate_leases(lambda leases: leases["sessions"].pop("dev-devin"))
    assert "Q-2756-look1" not in controller.recover("dev-devin")["reason"]


def test_recover_never_advises_a_task_release_for_another_context_operation(controller):
    """Codex review of Q-2763: a token row can carry a task id, but releasing that task frees nothing."""
    sid = context._session(context.agent_info("dev-devin"))
    unknown = {"agent": "dev-devin", "session_id": sid, "token": "0" * 32, "state": "compact-unknown", "phase": "unknown",
               "reserved_at": "2026-12-24T13:21:20+00:00", "requested_at": "2026-12-24T13:21:20+00:00"}
    other = dict(unknown, session_id="older", token="1" * 32, task_id="Q-1")
    controller.ledger.mutate_leases(lambda leases: leases["sessions"].update({sid: unknown, "older": other}))
    reason = controller.recover("dev-devin")["reason"]
    assert "task release" not in reason
    assert "another reservation (older)" in reason


@pytest.mark.parametrize("tip", context._DEVIN_TIPS)
def test_every_tip_of_devin_is_a_notice_and_not_a_blocker(tip):
    assert context._DEVIN_NOTICE.fullmatch(tip)
    assert context._DEVIN_NOTICE.fullmatch(f"{tip} Update v3000.18.13 available!")


@pytest.mark.parametrize("row", [
    "Session compacted", "Compacting…", "Thinking · 12s (esc twice to interrupt)",
    "Use /clear to start a fresh conversation and then deploy", "please go on",
])
def test_unknown_text_under_the_footer_still_holds_the_seat(row):
    assert not context._DEVIN_NOTICE.fullmatch(row)


def test_sample_devin_compaction_fixture_has_screen_signals_and_provider_table():
    fixture = json.loads((Path(__file__).parent / "fixtures" / "devin-compaction-proof-q3518-cleaned.json").read_text(encoding="utf-8"))

    assert context._compaction_screen_signal("devin", fixture["screen_while_compacting"]) == "working"
    assert context._compaction_screen_signal("devin", fixture["screen_after"]) == "complete"
    assert set(context.COMPACTION_PROOF_TABLE) == {"codex", "claude", "devin", "opencode"}
    assert "transcript" in context.COMPACTION_PROOF_TABLE["devin"]["proof"]
    assert "next" in context.COMPACTION_PROOF_TABLE["devin"]["fullness"]


@pytest.mark.parametrize("evidence", ["summary", "observed", "legacy-wait"])
def test_devin_compaction_reports_still_running_and_second_call_adopts_it(controller, monkeypatch, tmp_path, evidence):
    fixture = json.loads((Path(__file__).parent / "fixtures" / "devin-compaction-proof-q3518-cleaned.json").read_text(encoding="utf-8"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    base = context._now()
    stamp = lambda seconds: (base + dt.timedelta(seconds=seconds)).isoformat()
    transcript = _write_devin_transcript(tmp_path, "dev-devin", [
        {"step_id": 1, "timestamp": stamp(0), "source": "agent",
         "metrics": {"prompt_tokens": 210211, "completion_tokens": 10}},
    ])
    controller.agent["created_ms"] = 1
    screen = {"text": controller.footer}
    can_adopt = []

    def read(name, lines=200):
        if lines >= 100 and screen["text"] == "ack":
            token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]["token"]
            return f"{token} Run acceptance."
        return screen["text"]

    def send_slash(member, command):
        controller.calls.append((member["name"], command, {}))
        can_adopt.append(controller._waiting_compaction("dev-devin", "t") is not None)
        screen["text"] = fixture["screen_while_compacting"]
        return True

    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", read)

    first = controller.compact("dev-devin")

    assert first["action"] == "compact-running"
    assert "still running" in first["reason"]
    lease = json.loads(controller.ledger.leases_path.read_text())["sessions"]["devin-pane:wN:p6"]
    assert lease["phase"] == "waiting"
    assert [call[1] for call in controller.calls].count("/compact") == 1

    if evidence == "summary":
        doc = json.loads(transcript.read_text(encoding="utf-8"))
        doc["steps"].append({
            "step_id": 2, "timestamp": stamp(5), "source": "system",
            "message": "You are continuing work from a previous conversation thread. Summary follows.",
        })
        transcript.write_text(json.dumps(doc), encoding="utf-8")
    elif evidence == "legacy-wait":
        # Older waiting records could be written from a completion line alone.
        controller.ledger.mutate_leases(
            lambda data: data["sessions"]["devin-pane:wN:p6"].pop("saw_compacting", None))
    screen["text"] = fixture["screen_after"]

    def send_checked(name, text, **kwargs):
        controller.calls.append((name, text, kwargs))
        can_adopt.append(controller._waiting_compaction("dev-devin", "t") is not None)
        current = json.loads(transcript.read_text(encoding="utf-8"))
        current["steps"].append({
            "step_id": 3, "timestamp": context._now().isoformat(), "source": "agent",
            "metrics": {"prompt_tokens": 64288, "completion_tokens": 20},
        })
        transcript.write_text(json.dumps(current), encoding="utf-8")
        screen["text"] = "ack"
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    monkeypatch.setattr(context, "_send_checked", send_checked)

    second = controller.compact("dev-devin", "t")

    if evidence == "legacy-wait":
        assert [call[1] for call in controller.calls] == ["/compact"]
        assert second["action"] == "compact-unknown"
        assert can_adopt == [False]
        return
    assert second["action"] == "compacted", json.dumps(second, default=str)
    assert can_adopt == [False, False]
    assert second["proof"] == ("devin screen completion marker and transcript continuation summary"
                               if evidence == "summary" else "devin screen: seen compacting, then compacted")
    assert second["before_utilisation"] > second["telemetry"]["utilisation"]
    assert second["telemetry"]["utilisation"] == pytest.approx(64288 / 262144)
    assert [call[1] for call in controller.calls].count("/compact") == 1
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}


def test_recover_ignores_the_task_reservation_that_requested_the_compaction(controller):
    sid = context._session(context.agent_info("dev-devin"))
    operation = {"agent": "dev-devin", "session_id": sid, "token": "0" * 32,
                 "state": "compact-unknown", "phase": "unknown", "task_id": "t",
                 "reserved_at": "2026-12-24T13:21:20+00:00", "requested_at": "2026-12-24T13:21:20+00:00"}
    task = {"agent": "dev-devin", "holder": "dev-devin", "state": "held", "task_id": "t",
            "project": str(controller.ledger.repo_root / ".hx" / "ledger.json")}
    controller.ledger.mutate_leases(lambda leases: leases["sessions"].update({sid: operation, "dev-devin": task}))

    reason = controller.recover("dev-devin")["reason"]

    assert "task t still reserves this seat" not in reason


def test_devin_marker_counts_only_after_this_wait_saw_it_compacting(monkeypatch, tmp_path):
    """30 Dec, live: the transcript is written at the next turn, so it cannot prove a finished compaction."""
    transcript = tmp_path / "transcript.json"
    transcript.write_text('{"steps": []}', encoding="utf-8")
    monkeypatch.setattr(context, "_devin_transcript_path", lambda agent: transcript)
    now = context._now()
    stale = {"utilisation": .42, "sampled_at": (now - context.dt.timedelta(minutes=30)).isoformat(), "session_id": "s"}
    args = ({"kind": "devin", "status": "idle"}, "s", {"utilisation": .42}, stale, now, "> /compact\n Context compacted\n")
    assert context._compaction_completion_proof(*args) is None
    assert context._compaction_completion_proof(*args, saw_working=True)["telemetry_pending"] is True


def test_a_message_to_the_lead_does_not_make_a_good_compaction_unknown(controller, monkeypatch):
    """30 Dec, live on Devin 1: the host's wait ends when any message reaches the caller."""
    controller.policy["context"]["verification_timeout_seconds"] = 0
    monkeypatch.setattr(context, "COMPACTION_POLL_SECONDS", 0)
    monkeypatch.setattr(context, "_send_checked", lambda *a, **kw: {
        "started": True, "status": "working", "turn": 2, "ended": False, "reason": "message"})
    screens = iter(["thinking", "thinking", "0123abcd Run acceptance."])
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=200: next(screens))
    finished = []
    monkeypatch.setattr(controller, "_finish", lambda *a, **kw: finished.append(a))
    sid = context._session(context.agent_info("dev-devin"))
    text = "## Decisions\nKeep.\n\n## Exact errors\nNone.\n\n## Next action\nRun acceptance.\n"
    result = controller._restore_compaction(
        "dev-devin", sid, "0123abcd", context.Path("cp.md"), text, {"utilisation": .6}, context._now(),
        {"utilisation": .1}, {"proof": "seen"}, {})
    assert result["action"] == "compacted" and finished
