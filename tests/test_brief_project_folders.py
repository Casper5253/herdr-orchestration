from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from hx import briefs, host, say
from hx.__main__ import main

REAL_PAST_BRIEF = Path(__file__).parent / "fixtures" / "briefs" / "q1258-real-past.md"


def _brief(root: Path, name: str, extra: str = "", ref: str = "Q-3467") -> Path:
    path = root / ".hx" / "briefs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"Jotarium: {ref}\n"
        "Outside check: focused tests pass.\n"
        "Invariants: existing valid briefs keep working.\n"
        "Blast radius: hx/briefs.py and its tests.\n"
        + extra,
        encoding="utf-8",
    )
    return path


def test_real_past_q1258_needs_a_project_before_its_relative_report_path(tmp_path: Path) -> None:
    # Source: tracked real brief tests/fixtures/briefs/q1258-real-past.md.  It
    # declares only "Work in this checkout (todo-rpg, main)" and falls back to
    # `.artifacts/q1258/report.txt`; without a machine-readable project root the
    # existing validator resolves the brief in the herdr-orchestration folder.
    real_text = REAL_PAST_BRIEF.read_text(encoding="utf-8")
    assert "Work in this checkout (todo-rpg, main)" in real_text
    assert ".artifacts/q1258/report.txt" in real_text
    herdr = tmp_path / "herdr-orchestration"
    path = herdr / ".hx" / "briefs" / "q1258-real-past.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_PAST_BRIEF, path)
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\nOutside check: focused tests pass.\n"
        + "Invariants: existing valid briefs keep working.\n"
        + "Blast radius: hx/briefs.py and its tests.\n",
        encoding="utf-8",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "clear Project line" in message
    assert ".artifacts/q1258/report.txt" in message
    assert "Project: <absolute project checkout>" in message


def _pair(tmp_path: Path) -> tuple[Path, Path]:
    herdr = tmp_path / "herdr-orchestration"
    other = tmp_path / "todo-rpg"
    herdr.mkdir(parents=True, exist_ok=True)
    other.mkdir(parents=True, exist_ok=True)
    return herdr, other


@pytest.mark.parametrize("reference", ["direct", "windows-relative"])
def test_declared_project_artifacts_pass_direct_and_referenced(tmp_path: Path, reference: str) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "ok.md",
        f"Project: {other}\nReport evidence goes in `.artifacts/q3467/report.txt`.\n",
    )
    if reference == "direct":
        message = f"Read {path}"
    else:
        message = r"Read .hx\briefs\ok.md and do exactly that."
    briefs.validate_message(message, herdr / ".hx" / "briefs")


@pytest.mark.parametrize("evidence", [
    ".artifacts/q3467/report.txt",
    r".\artifacts\q3467\report.txt",
])
def test_valid_herdr_team_work_stays_allowed(tmp_path: Path, evidence: str) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(
        herdr,
        "herdr.md",
        f"Project: {herdr}\nProgress: `{evidence}`\n",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


@pytest.mark.parametrize("evidence", [
    "../herdr-orchestration/.artifacts/q3467/report.txt",
    r"..\herdr-orchestration\.artifacts\q3467\report.txt",
    r"..\HERDR-ORCHESTRATION\.ARTIFACTS\q3467\report.txt",
])
def test_relative_traversal_windows_separators_and_case_into_herdr_are_refused(
    tmp_path: Path, evidence: str,
) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "wrong.md",
        f"Project: {other}\nEvidence: `{evidence}`\n",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert "outside the declared project artifacts folder" in message
    assert str(other / ".artifacts") in message
    assert "correct the path or the Project line" in message


def test_quoted_evidence_paths_may_contain_spaces(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "spaced.md",
        f"Project: {other}\nEvidence: `.artifacts/q3467 round/report final.txt`\n",
        ref="Q-3472",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_absolute_path_inside_the_declared_project_artifacts_passes(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    evidence = other / ".artifacts" / "q3467" / "report.txt"
    path = _brief(
        herdr,
        "absolute-good.md",
        f"Project: {other}\nEvidence: `{evidence}`\n",
        ref="Q-3471",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_a_referenced_brief_with_a_wrong_folder_is_refused(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    _brief(
        herdr,
        "referenced-wrong.md",
        f"Project: {other}\nEvidence: `../herdr-orchestration/.artifacts/q3467/report.txt`\n",
        ref="Q-3469",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(r"Read .hx\briefs\referenced-wrong.md", herdr / ".hx" / "briefs")


def test_absolute_other_project_artifacts_are_refused(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    wrong = herdr / ".artifacts" / "q3467" / "report.txt"
    path = _brief(
        herdr,
        "absolute.md",
        f"Project: {other}\nIf hx say fails, write `{wrong}`.\n",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_progress_must_stay_in_the_declared_project_artifacts(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "progress.md",
        f"Project: {other}\nLong run: yes.\nProgress: `PROGRESS.md`\n",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


@pytest.mark.parametrize("project_line", [
    "Project: relative/todo-rpg\n",
    "Project: {herdr}\nProject: {other}\n",
])
def test_ambiguous_project_declarations_are_explicit(tmp_path: Path, project_line: str) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "ambiguous.md",
        project_line.format(herdr=herdr, other=other)
        + "Evidence: `.artifacts/q3467/report.txt`\n",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    assert "project declaration" in str(exc.value).lower()


def test_windows_absolute_project_paths_are_compared_case_insensitively(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    project = r"C:\team\todo-rpg"
    wrong = r"C:\TEAM\HERDR-ORCHESTRATION\.ARTIFACTS\q3467\report.txt"
    bad = _brief(
        herdr,
        "windows-wrong.md",
        f"Project: `{project}`\nEvidence: `{wrong}`\n",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {bad}", herdr / ".hx" / "briefs")

    good = _brief(
        herdr,
        "windows-good.md",
        f"Project: `{project}`\nEvidence: `C:\\team\\TODO-RPG\\.artifacts\\q3467\\report.txt`\n",
        ref="Q-3468",
    )
    briefs.validate_message(f"Read {good}", herdr / ".hx" / "briefs")


def test_unexpanded_or_wildcard_evidence_paths_are_explicitly_ambiguous(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "variable.md",
        f"Project: {other}\nEvidence: `$OTHER_PROJECT/.artifacts/q3467/report.txt`\n",
        ref="Q-3470",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    assert "ambiguous" in str(exc.value)
    assert "unexpanded variable or wildcard" in str(exc.value)


def test_a_new_work_brief_without_any_project_declaration_is_refused(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(herdr, "undeclared.md")
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert "names no clear Project line" in message
    assert "Project: <absolute project checkout>" in message


def test_pre_cutover_existing_usage_is_preserved(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    path = herdr / ".hx" / "briefs" / "old.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Jotarium: Q-1258\nOutside check: focused tests pass.\nInvariants: existing usage passes.\nBlast radius: none.\nWork in this checkout (todo-rpg, main).\n", encoding="utf-8")
    before = briefs.PROJECT_CHECK_CUTOVER - 1
    os.utime(path, (before, before))
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_non_brief_messages_remain_unaffected(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    briefs.validate_message("Please review the report in .artifacts/q3467/report.txt", herdr / ".hx" / "briefs")


AGENTS = {"result": {"agents": [
    {"name": "dev-claude", "pane_id": "w8:p1", "agent_status": "idle"},
    {"name": "dev-codex", "pane_id": "w8:p2", "agent_status": "idle"},
    {"name": "dev-opencode", "pane_id": "w8:p3", "agent_status": "idle"},
]}}


def test_real_hx_say_invocation_refuses_wrong_folder_before_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    herdr, other = _pair(tmp_path)
    wrong = herdr / ".artifacts" / "q3467" / "report.txt"
    path = _brief(
        herdr,
        "say-wrong.md",
        f"Project: {other}\nIf hx say fails, write `{wrong}`.\n",
    )
    sent: list[list[str]] = []
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(herdr))
    monkeypatch.setenv("HERDR_PANE_ID", "w8:p2")
    monkeypatch.setattr(host.HerdrHost, "all_members", lambda self: [host.member(a) for a in AGENTS["result"]["agents"]])
    monkeypatch.setattr(say.context, "agent_info", lambda name: host.member({
        "name": name, "agent": "opencode", "agent_session": {"value": "sid"},
    }))
    monkeypatch.setattr(say.context, "telemetry", lambda *args: {"session_id": "sid", "utilisation": None, "sampled_at": None})

    class Done:
        returncode = 0
        stdout = '{"result":{"type":"agent_prompted","agent":{"agent_status":"working","turn":1}}}'
        stderr = ""

    monkeypatch.setattr(host.subprocess, "run", lambda argv, **_: sent.append(argv) or Done())

    assert main(["say", "opencode", f"Read {path}"]) == 1
    error = capsys.readouterr().err
    assert "outside the declared project artifacts folder" in error
    assert str(other / ".artifacts") in error
    assert sent == []
    outbox = herdr / ".hx" / "outbox"
    assert not outbox.exists() or not list(outbox.rglob("*.json"))
