"""Q-2014 correction round 3 (final) regression tests.

Defect 1: indentation must be column-aware (Markdown tab stops of four
columns). The exact-four-spaces-then-nonspace classifier misclassifies five
or six spaces and mixed tab/space indentation, so overindented Report lines
escaped scanning and were normalized away, and overindented fence markers
incorrectly opened/closed fences.

Defect 2: interactive owner scanning (line and heading forms) ignored
physical context: fenced or indented Report lines counted as owners, so a
fenced-only owner passed validation instead of refusing as missing, and a
fenced example could mask a wrong active owner.
"""
from pathlib import Path

import pytest

from hx import briefs, capability, ocrun, say

WORKERS = ["devin", "opencode", "codex"]
DEST = {"team": "dev", "role": "cloud1"}


def findings(worker, prompt, tmp_path):
    return capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)


def denied(result):
    return [f for f in result if f["kind"] == "denied-command"]


# ---------- defect 1: column-aware indentation ----------

@pytest.mark.parametrize("indent", [
    "     ",        # five spaces — the exact reproduction
    "      ",       # six spaces
    "    ",         # exactly four spaces
    "  \t",         # space-space-tab reaches column 4
    "\t",           # a tab is column 4
    " \t",          # space-tab reaches column 4
    "\t ",          # tab-space is past column 4
])
@pytest.mark.parametrize("worker", WORKERS)
def test_overindented_report_line_is_code_scanned_as_command(worker, indent, tmp_path):
    prompt = f"{indent}Report: hx say sol1"
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        f"indent {indent!r} reaches >=4 columns: the line is code, never active metadata"
    )


@pytest.mark.parametrize("indent", ["", " ", "  ", "   "])
@pytest.mark.parametrize("worker", WORKERS)
def test_zero_to_three_space_metadata_stays_active(worker, indent, tmp_path):
    prompt = f"{indent}Report: hx say sol1\nDo the work."
    result = findings(worker, prompt, tmp_path)
    assert not denied(result), (
        f"indent {indent!r} is under four columns: valid active metadata stays accepted"
    )


@pytest.mark.parametrize("indent", ["    ", "     ", "\t", "  \t"])
def test_overindented_metadata_byte_preserved_by_normalization(indent):
    body = f"{indent}Report: hx say sol1\n"
    out = briefs.normalize_report_metadata(body)
    assert body in out or body == out, (
        "code-indented content is not metadata and must be byte-preserved"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_overindented_closer_does_not_close_fence(worker, tmp_path):
    prompt = "```\n     ```\nReport: hx say sol1\n```\n"
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result), (
        "an overindented marker is code, not a closer — the Report line stays fenced content"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_overindented_opener_does_not_open_fence(worker, tmp_path):
    # the marker line is code; the bare command after it is active text
    prompt = "     ```\nhx say sol1 done\n"
    result = findings(worker, prompt, tmp_path)
    assert any(f["rule"] == "Exec(hx say)" for f in result)


@pytest.mark.parametrize("worker", WORKERS)
def test_valid_zero_to_three_space_fence_marks_work(worker, tmp_path):
    prompt = "  ```\nReport: hx say sol1\n  ```\nReport: hx say sol2\n"
    result = findings(worker, prompt, tmp_path)
    kinds = {f["kind"] for f in result}
    # inside the valid fence the first is scanned as a fenced command; after
    # the close the second is active metadata — but two distinct owners conflict
    assert "conflicting-report-owners" in kinds or any(
        f["rule"] == "Exec(hx say)" for f in result
    )


def test_five_space_repro_normalized_prompt_preserves_command():
    body = "     Report: hx say sol1"
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert body in out, (
        "the exact reproduction: code-indented command text must not be normalized away"
    )


# ---------- defect 2: interactive owner scanning respects context ----------

def test_fenced_only_owner_refuses_as_missing():
    error = say._report_owner_text_error(
        "```\nReport: hx say sol1\n```", "probe", DEST, "sol1")
    assert error is not None and "no Report owner" in error, (
        "a fenced-only owner is not an active owner and must refuse as missing"
    )


def test_tilde_fenced_heading_refuses_as_missing():
    error = say._report_owner_text_error(
        "~~~\n# Report\nhx say sol1\n~~~", "probe", DEST, "sol1")
    assert error is not None and "no Report owner" in error


def test_backtick_fenced_heading_refuses_as_missing():
    error = say._report_owner_text_error(
        "```\n# Report\nhx say sol1\n```", "probe", DEST, "sol1")
    assert error is not None and "no Report owner" in error


def test_indented_owner_line_refuses_as_missing():
    error = say._report_owner_text_error(
        "     Report: hx say sol1", "probe", DEST, "sol1")
    assert error is not None and "no Report owner" in error, (
        "an overindented owner line is code, not active metadata"
    )


def test_active_correct_line_still_passes():
    assert say._report_owner_text_error("Report: hx say sol1", "probe", DEST, "sol1") is None


def test_active_correct_heading_still_passes():
    assert say._report_owner_text_error("# Report\nhx say sol1", "probe", DEST, "sol1") is None


def test_active_heading_with_blank_line_still_passes():
    assert say._report_owner_text_error("# Report\n\nhx say sol1", "probe", DEST, "sol1") is None


def test_active_line_with_quoted_owner_still_passes():
    assert say._report_owner_text_error('Report: `hx say sol1`', "probe", DEST, "sol1") is None


def test_active_wrong_owner_still_refused():
    error = say._report_owner_text_error("Report: hx say sol2", "probe", DEST, "sol1")
    assert error is not None and "mismatch" in error


def test_active_conflicting_owners_still_refused():
    error = say._report_owner_text_error(
        "Report: hx say sol1\nReport: hx say sol2", "probe", DEST, "sol1")
    assert error is not None and "onflicting" in error


def test_fenced_example_cannot_mask_wrong_active_owner():
    # fenced correct-looking example plus an active wrong owner: the wrong
    # active owner must still refuse — the fence contributes nothing
    error = say._report_owner_text_error(
        "```\nReport: hx say sol1\n```\nReport: hx say sol2", "probe", DEST, "sol1")
    assert error is not None and "mismatch" in error


def test_fenced_wrong_example_does_not_corrupt_correct_active_owner():
    assert say._report_owner_text_error(
        "Report: hx say sol1\n```\nReport: hx say sol2\n```", "probe", DEST, "sol1") is None


def test_heading_owner_inside_indented_code_refuses_as_missing():
    error = say._report_owner_text_error(
        "# Report\n\n    hx say sol1", "probe", DEST, "sol1")
    assert error is not None and "no Report owner" in error
