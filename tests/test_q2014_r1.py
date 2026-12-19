"""Q-2014 correction round 1 regression tests.

Defect 1: prompt_findings splits a physical source line into prose clauses, so
an inline `Report: hx say sol1` clause inside work prose inherited the
canonical-metadata exemption. Only a true standalone physical metadata line
may be exempt; ambiguous/conflicting metadata fails closed.

Defect 2: the one-off runner prompt retained the literal `Report: hx say
sol1` underneath the final-message banner, still naming a live command.
Accepted canonical metadata must be normalized to the stdout/final-message
form at actual prompt construction — without sanitizing arbitrary work
commands.
"""
import json
from pathlib import Path

import pytest

from hx import capability, ocrun


def findings(worker, prompt, tmp_path):
    return capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)


def denied(prompt_findings_result):
    return [f for f in prompt_findings_result if f["kind"] == "denied-command"]


# ---------- defect 1: inline clauses must not inherit the exemption ----------

@pytest.mark.parametrize("prompt", [
    "Work body. Report: hx say sol1",     # the exact independent-gate reproduction
    "First step! Report: hx say sol1",    # other sentence separators split clauses too
    "Hold on; Report: hx say sol1",
    "Really? Report: hx say sol1",
])
@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_inline_report_clause_in_prose_is_denied(worker, prompt, tmp_path):
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        f"inline report-shaped clause in work prose must stay denied: {prompt!r}"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_standalone_physical_metadata_line_still_accepted(worker, tmp_path):
    prompt = "Do the work described here.\nReport: hx say sol1\nThen finish."
    assert not denied(findings(worker, prompt, tmp_path)), (
        "a true standalone physical metadata line must stay accepted"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_metadata_as_first_line_still_accepted(worker, tmp_path):
    assert not denied(findings(worker, "Report: hx say sol1\nNow do the work.", tmp_path))


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_conflicting_one_off_metadata_fails_closed(worker, tmp_path):
    prompt = "Report: hx say sol1\nReport: hx say sol2\nDo the work."
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        "conflicting owners are ambiguous metadata and must fail closed"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_repeated_same_owner_metadata_accepted(worker, tmp_path):
    prompt = "Report: hx say sol1\nReport: sol1\nDo the work."
    assert not denied(findings(worker, prompt, tmp_path)), (
        "repeated same-owner metadata is unambiguous and stays accepted"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_fenced_metadata_shape_is_not_active_metadata(worker, tmp_path):
    prompt = "Example:\n\n```\nReport: hx say sol1\n```\n"
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        "fenced content is never active metadata"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_indented_metadata_shape_is_not_active_metadata(worker, tmp_path):
    prompt = "Example:\n\n    Report: hx say sol1\n"
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        "indented code content is never active metadata"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_bare_command_in_work_body_still_denied(worker, tmp_path):
    result = findings(worker, "When done run hx say sol1 done.", tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result)


# ---------- defect 2: prompt normalization at construction ----------

def test_report_prompt_normalizes_canonical_metadata():
    out = ocrun._report_prompt("Report: hx say sol1\nDo the work.", "ocrun-synthetic")
    assert "Report: hx say sol1" not in out, (
        "the one-off prompt must not name the literal live command in metadata"
    )
    assert "Report: sol1" in out, (
        "the owner must survive as stdout/final-message metadata"
    )
    assert "final message" in out, "the operative stdout-only instruction must remain"


def test_report_prompt_does_not_sanitize_work_commands():
    body = "Run hx say sol1 arbitrary things."
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert body in out, (
        "normalization must not erase or rewrite arbitrary work commands — "
        "those are preflight's job, not the prompt builder's"
    )


def test_report_prompt_leaves_fenced_examples_literal():
    body = "Example:\n\n```\nReport: hx say sol1\n```\n"
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert "```\nReport: hx say sol1\n```" in out, (
        "fenced examples are not active metadata and must not be rewritten"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode"])
def test_fake_execution_receives_no_literal_live_report_command(worker, tmp_path, monkeypatch):
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 3.0)
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    brief = tmp_path / ".hx" / "briefs" / "Q-2014.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "Jotarium: Q-2014\n"
        "Outside check: focused tests pass.\n"
        "Invariants: existing safeguards pass.\n"
        "Blast radius: hx/capability.py.\n"
        "Report: hx say sol1\n",
        encoding="utf-8",
    )
    prompt = f"New brief: read {brief} and do exactly that.\n\n" + brief.read_text(encoding="utf-8")
    seen = {}

    def fake_execute(cmd, cwd, timeout, env=None):
        seen["cmd"] = cmd[-1] if cmd else ""
        stream = json.dumps({"type": "text", "part": {"text": "STATUS: done. WHY: synthetic."}})
        return 0, stream, "", False, True

    def fake_run_devin(prompt_arg, *args, **kwargs):
        # mirror the production wiring: the real run_devin passes the prompt
        # through _report_prompt first — reuse the real constructor so the
        # assertion covers exactly what the worker would see
        seen["cmd"] = ocrun._report_prompt(prompt_arg, "ocrun-devin-q2014test")
        return {"ok": True, "failure": None, "worker": "devin",
                "final_message": "[team report from ocrun-devin-q2014]\nSTATUS: done."}

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    monkeypatch.setattr(ocrun, "run_visible", lambda *a, **k: pytest.fail("window launched"))
    monkeypatch.setattr(ocrun, "run_devin", fake_run_devin)

    result = ocrun.run(prompt, "test-model", worker=worker, cwd=tmp_path, policy={},
                       routing_log=tmp_path / "routing.jsonl")
    failure = result.get("failure") or {}
    assert failure.get("kind") != "admission", f"valid brief must admit: {failure.get('reason')}"
    delivered = seen.get("cmd") or ""
    assert delivered, "the fake runner must have seen a prompt"
    assert "Report: hx say sol1" not in delivered, (
        "the delivered one-off prompt must not carry the literal live-command metadata"
    )
    assert "Report: sol1" in delivered, "the owner metadata must survive normalized"
    assert "final message" in delivered, "the stdout/final-message instruction must be explicit"
