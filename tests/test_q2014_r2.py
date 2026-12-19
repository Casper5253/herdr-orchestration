"""Q-2014 correction round 2 regression tests.

Residuals independently reproduced by Sol and Astra on the r1 candidate:
1. Quoted hx say forms inside fences escape detection (stripping anchored
   only bare hx say).
2. Tilde fences are not fences at all — content inside them is neither
   scanned as fenced commands nor preserved by normalization.
3. Fence closing must match opener character and minimum length; mismatched
   or shorter closers and closers with trailing content must not close.
4. Conflicting active owner-only metadata produces no diagnostic at all when
   no command candidate exists.

Plus: the same physical-line/fence classification must drive both validation
and normalization; fenced/indented work text byte-preserved; matched-quote
metadata forms accepted, mismatched quoting fails closed.
"""
from pathlib import Path

import pytest

from hx import briefs, capability, ocrun

WORKERS = ["devin", "opencode", "codex"]


def findings(worker, prompt, tmp_path):
    return capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)


def has_hx_say_denial(result):
    return any(f["rule"] == "Exec(hx say)" for f in result)


def has_conflict_diagnostic(result):
    return any(f["kind"] == "conflicting-report-owners" for f in result)


# ---------- 1. quoted commands inside fences ----------

@pytest.mark.parametrize("quoted", [
    "`hx say sol1`",
    '"hx say sol1"',
    "'hx say sol1'",
])
@pytest.mark.parametrize("worker", WORKERS)
def test_quoted_hx_say_inside_backtick_fence_detected(worker, quoted, tmp_path):
    prompt = f"Example:\n\n```\nReport: {quoted}\n```\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path)), (
        f"quoted {quoted} inside a fence must be detected consistently"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_bare_hx_say_inside_fence_still_detected(worker, tmp_path):
    prompt = "Example:\n\n```\nhx say sol1 done\n```\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path))


@pytest.mark.parametrize("worker", WORKERS)
def test_quoted_fence_content_byte_preserved_by_normalization(worker, tmp_path):
    body = "Example:\n\n```\nReport: `hx say sol1`\n```\n"
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert body in out, "fenced work content must survive normalization byte-for-byte"


# ---------- 2. tilde fences ----------

@pytest.mark.parametrize("worker", WORKERS)
def test_tilde_fence_content_scanned_as_fence(worker, tmp_path):
    prompt = "Example:\n\n~~~\nReport: hx say sol1\n~~~\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path)), (
        "tilde-fenced hx say must be detected like backtick-fenced"
    )


def test_tilde_fence_content_not_active_metadata(tmp_path):
    # a tilde-fenced Report line is not metadata, so the standalone-owner
    # acceptance must not apply — and normalization must not rewrite it
    body = "~~~\nReport: hx say sol1\n~~~\n"
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert body in out, "tilde-fenced content must be byte-preserved"


# ---------- 3. fence closing rules ----------

@pytest.mark.parametrize("worker", WORKERS)
def test_four_backtick_fence_not_closed_by_three(worker, tmp_path):
    prompt = "````\n```\nReport: hx say sol1\n````\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path)), (
        "a shorter inner marker must not close the longer fence"
    )


def test_four_backtick_content_byte_preserved():
    body = "````\n```\nReport: hx say sol1\n````\n"
    out = ocrun._report_prompt(body, "ocrun-synthetic")
    assert body in out


@pytest.mark.parametrize("worker", WORKERS)
def test_mismatched_character_does_not_close(worker, tmp_path):
    prompt = "```\n~~~\nReport: hx say sol1\n~~~\n"
    # the ~~~ lines cannot close a backtick fence: the Report line is still
    # inside the backtick fence and must scan as fenced content
    assert has_hx_say_denial(findings(worker, prompt, tmp_path))


@pytest.mark.parametrize("worker", WORKERS)
def test_closer_with_trailing_content_does_not_close(worker, tmp_path):
    prompt = "```\nReport: hx say sol1\n``` trailing\nhx say sol1 more\n```\n"
    result = findings(worker, prompt, tmp_path)
    # the first closer candidate carries trailing content, so the fence is
    # still open — both command lines scan as fenced content
    assert sum(1 for f in result if f["rule"] == "Exec(hx say)") >= 2


@pytest.mark.parametrize("worker", WORKERS)
def test_valid_close_then_active_metadata(worker, tmp_path):
    prompt = "```\nexample code\n```\nReport: hx say sol1\n"
    result = findings(worker, prompt, tmp_path)
    denied = [f for f in result if f["kind"] == "denied-command"]
    assert not denied, (
        "after a valid close the standalone physical metadata line is active and accepted"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_tilde_valid_close_then_command_detected(worker, tmp_path):
    prompt = "~~~\nexample\n~~~\nhx say sol1 done\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path))


@pytest.mark.parametrize("worker", WORKERS)
def test_unterminated_fence_keeps_content_fenced(worker, tmp_path):
    prompt = "```\nReport: hx say sol1\n"
    assert has_hx_say_denial(findings(worker, prompt, tmp_path)), (
        "an unterminated fence never makes its content active metadata"
    )


# ---------- metadata quoting ----------

@pytest.mark.parametrize("quoted", [
    "`hx say sol1`",
    '"hx say sol1"',
    "'hx say sol1'",
])
@pytest.mark.parametrize("worker", WORKERS)
def test_matched_quoted_metadata_accepted(worker, quoted, tmp_path):
    prompt = f"Report: {quoted}\nDo the work."
    result = findings(worker, prompt, tmp_path)
    denied = [f for f in result if f["kind"] == "denied-command"]
    assert not denied, f"matched-delimiter metadata {quoted} is canonical"


@pytest.mark.parametrize("quoted", [
    "`hx say sol1\"",   # mismatched delimiters
    '"hx say sol1`',
    "'hx say sol1",
])
def test_mismatched_quoting_is_not_metadata(quoted):
    assert briefs.parse_report_line(f"Report: {quoted}") is None, (
        "ambiguous or mismatched quoting fails closed rather than becoming metadata"
    )
    out = briefs.normalize_report_metadata(f"Report: {quoted}\n")
    assert f"Report: {quoted}" in out, "non-metadata is byte-preserved"


def test_matched_quoted_metadata_normalized_to_owner_only():
    out = briefs.normalize_report_metadata("Report: `hx say sol1`\n")
    assert "Report: sol1" in out
    assert "hx say" not in out


# ---------- 4. owner-only conflict diagnostic ----------

@pytest.mark.parametrize("worker", WORKERS)
def test_conflicting_owner_only_metadata_diagnosed(worker, tmp_path):
    result = findings(worker, "Report: sol1\nReport: sol2\nDo the work.", tmp_path)
    assert has_conflict_diagnostic(result), (
        "conflicting active owners must fail closed even without any command candidate"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_mixed_owner_only_and_command_conflict_diagnosed(worker, tmp_path):
    result = findings(worker, "Report: sol1\nReport: hx say sol2\n", tmp_path)
    assert has_conflict_diagnostic(result) or has_hx_say_denial(result)


@pytest.mark.parametrize("worker", WORKERS)
def test_same_owner_duplicates_still_accepted(worker, tmp_path):
    prompt = "Report: sol1\nReport: hx say sol1\nReport: sol1\nDo the work."
    result = findings(worker, prompt, tmp_path)
    assert not [f for f in result if f["kind"] in {"denied-command", "conflicting-report-owners"}], (
        "duplicate same-owner metadata is unambiguous and stays accepted"
    )


@pytest.mark.parametrize("worker", WORKERS)
def test_fenced_report_lines_do_not_count_as_owners(worker, tmp_path):
    prompt = "```\nReport: sol2\n```\nReport: hx say sol1\n"
    result = findings(worker, prompt, tmp_path)
    assert not has_conflict_diagnostic(result), (
        "fenced content is never active metadata and must not count as an owner"
    )
    denied = [f for f in result if f["kind"] == "denied-command" and f["line"] > 3]
    assert not denied, "the single active owner line stays accepted"


# ---------- preservation pins (green on the unchanged base) ----------

def test_normalize_byte_preserves_indented_code():
    body = "work:\n\n    Report: hx say sol1\n"
    assert body in ocrun._report_prompt(body, "ocrun-synthetic")


def test_normalize_does_not_touch_work_commands():
    body = "Run hx say sol1 arbitrary things."
    assert body in ocrun._report_prompt(body, "ocrun-synthetic")


@pytest.mark.parametrize("worker", WORKERS)
def test_inline_clause_still_denied(worker, tmp_path):
    assert has_hx_say_denial(findings(worker, "Work body. Report: hx say sol1", tmp_path))
