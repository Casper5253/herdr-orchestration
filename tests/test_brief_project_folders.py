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
    assert "Project: todo-rpg" in message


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
        f"Project: {other}\nWrite report evidence to `{other}/.artifacts/q3467/report.txt`.\n",
    )
    if reference == "direct":
        message = f"Read {path}"
    else:
        message = r"Read .hx\briefs\ok.md and do exactly that."
    briefs.validate_message(message, herdr / ".hx" / "briefs")


@pytest.mark.parametrize("evidence", [
    ".artifacts/q3467/report.txt",
    r".artifacts\q3467\report.txt",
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
        f"Project: {other}\nWrite evidence to `{evidence}`\n",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert "outside the declared project artifacts folder" in message
    assert str(other / ".artifacts") in message
    assert "or correct the Project line" in message


def test_quoted_evidence_paths_may_contain_spaces(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "spaced.md",
        f"Project: {other}\nWrite evidence to `{other}/.artifacts/q3467 round/report final.txt`\n",
        ref="Q-3472",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_absolute_path_inside_the_declared_project_artifacts_passes(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    evidence = other / ".artifacts" / "q3467" / "report.txt"
    path = _brief(
        herdr,
        "absolute-good.md",
        f"Project: {other}\nWrite evidence to `{evidence}`\n",
        ref="Q-3471",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_a_referenced_brief_with_a_wrong_folder_is_refused(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    _brief(
        herdr,
        "referenced-wrong.md",
        f"Project: {other}\nWrite evidence to `../herdr-orchestration/.artifacts/q3467/report.txt`\n",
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
        + "Write evidence to `.artifacts/q3467/report.txt`\n",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    assert "project declaration" in str(exc.value).lower()


def test_absolute_project_paths_keep_display_capitals_in_messages(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    # Own folder names: on Windows ToDo-RPG and the fixture's todo-rpg are one directory.
    project = tmp_path / "Case-RPG"
    wrong_root = tmp_path / "OTHER-TEAM"
    project.mkdir()
    (wrong_root / ".ARTIFACTS" / "q3467").mkdir(parents=True)
    wrong = wrong_root / ".ARTIFACTS" / "q3467" / "Report.TXT"
    bad = _brief(
        herdr,
        "display-wrong.md",
        f"Project: `{project}`\nWrite evidence to `{wrong}`\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {bad}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert str(wrong) in message
    assert str(project / ".artifacts") in message

    good_path = project / ".artifacts" / "q3467" / "Report.TXT"
    good = _brief(
        herdr,
        "display-good.md",
        f"Project: `{project}`\nWrite evidence to `{good_path}`\n",
        ref="Q-3468",
    )
    briefs.validate_message(f"Read {good}", herdr / ".hx" / "briefs")


def test_unexpanded_or_wildcard_evidence_paths_are_explicitly_ambiguous(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "variable.md",
        f"Project: {other}\nWrite evidence to `$OTHER_PROJECT/.artifacts/q3467/report.txt`\n",
        ref="Q-3470",
    )
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    assert "ambiguous" in str(exc.value)
    assert "unexpanded variable or wildcard" in str(exc.value)


def test_a_new_work_brief_without_any_project_declaration_is_refused(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(herdr, "undeclared.md", "Write evidence to `.artifacts/q3467/report.txt`\n")
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert "names no clear Project line" in message
    assert "Project: <project-name-or-absolute-checkout>" in message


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


@pytest.mark.parametrize("force", [False, True])
def test_real_hx_say_invocation_refuses_wrong_folder_before_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], force: bool,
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

    argv = ["say"] + (["--force"] if force else []) + ["opencode", f"Read {path}"]
    assert main(argv) == 1
    error = capsys.readouterr().err
    assert "outside the declared project artifacts folder" in error
    assert str(other / ".artifacts") in error
    assert sent == []
    outbox = herdr / ".hx" / "outbox"
    assert not outbox.exists() or not list(outbox.rglob("*.json"))


def test_forced_control_note_without_write_instructions_passes_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(
        herdr,
        "say-control.md",
        "Read `../herdr-orchestration/.artifacts/old-report.txt`; no new evidence is needed.\n",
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

    assert main(["say", "--force", "opencode", f"Read {path}"]) == 0
    assert len(sent) == 1


def _fake_project_home(tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    projects = home / "Documents" / "Projects"
    projects.mkdir(parents=True)
    return home, projects


def test_named_project_resolves_unique_case_insensitive_documents_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    home, projects = _fake_project_home(tmp_path)
    project = projects / "Living_WORLD"
    project.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    herdr = tmp_path / "herdr-orchestration"
    herdr.mkdir()
    path = _brief(
        herdr,
        "named.md",
        f"Project: living_world\nWrite evidence to `{project}/.artifacts/q3467/report.txt`\n",
        ref="Q-3473",
    )

    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


@pytest.mark.parametrize("kind", ["missing", "ambiguous"])
def test_named_project_missing_or_ambiguous_matches_fail_visibly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str,
) -> None:
    home, projects = _fake_project_home(tmp_path)
    if kind == "ambiguous":
        (projects / "Living_world").mkdir()
        if (projects / "LIVING_WORLD").exists():
            pytest.skip("this file system cannot hold two names that differ only in capitals")
        (projects / "LIVING_WORLD").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    herdr = tmp_path / "herdr-orchestration"
    herdr.mkdir()
    path = _brief(
        herdr,
        f"named-{kind}.md",
        "Project: Living_world\nWrite evidence to `.artifacts/q3467/report.txt`\n",
        ref="Q-3474",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    assert f"project named 'Living_world' is {kind}" in str(exc.value)


def test_named_project_accepts_artifacts_inside_its_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    home, projects = _fake_project_home(tmp_path)
    (projects / "Living_world").mkdir()
    worktree = home / ".worktrees" / "LIVING_WORLD" / "task-one"
    worktree.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    herdr = tmp_path / "herdr-orchestration"
    herdr.mkdir()
    evidence = worktree / ".artifacts" / "q3467" / "report.txt"
    path = _brief(
        herdr,
        "worktree.md",
        f"Project: living_world\nWrite evidence to `{evidence}`\n",
        ref="Q-3475",
    )

    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_explicitly_reading_old_evidence_from_another_project_is_valid(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "read-only.md",
        f"Project: {other}\nRead `../herdr-orchestration/.artifacts/q1258/report.txt` before editing.\n",
        ref="Q-3476",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_mixed_read_write_line_is_refused_and_identifies_the_line(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    instruction = "Read `../herdr-orchestration/.artifacts/old.txt`, then write `../herdr-orchestration/.artifacts/new.txt`."
    path = _brief(
        herdr,
        "mixed.md",
        f"Project: {other}\n{instruction}\n",
        ref="Q-3477",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")
    message = str(exc.value)
    assert "line 6" in message
    assert instruction in message
    assert "outside the declared project artifacts folder" in message


def test_quoted_prefixed_relative_write_destination_is_checked(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "prefixed.md",
        f"Project: {other}\nWrite evidence to `other-project/.artifacts/q3467/report.txt`\n",
        ref="Q-3481",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


@pytest.mark.parametrize("verb", ["save", "create"])
def test_save_and_create_instructions_are_write_destinations(tmp_path: Path, verb: str) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        f"{verb}.md",
        f"Project: {other}\nPlease {verb} `../herdr-orchestration/.artifacts/q3467/report.txt`.\n",
        ref="Q-3478",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_report_file_lines_are_write_destinations(tmp_path: Path) -> None:
    herdr, other = _pair(tmp_path)
    path = _brief(
        herdr,
        "report-file.md",
        f"Project: {other}\nReport file: `../herdr-orchestration/.artifacts/q3467/report.txt`\n",
        ref="Q-3479",
    )
    with pytest.raises(briefs.BriefError, match="outside the declared project artifacts folder"):
        briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_a_control_note_without_write_instructions_needs_no_project(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(
        herdr,
        "control-note.md",
        "Control note: no Progress or write instruction. Read `../herdr-orchestration/.artifacts/old-report.txt`; no new evidence is needed.\n",
        ref="Q-3480",
    )
    briefs.validate_message(f"Read {path}", herdr / ".hx" / "briefs")


def test_missing_project_error_uses_known_project_evidence(tmp_path: Path) -> None:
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
    assert "Project: todo-rpg" in str(exc.value)


@pytest.mark.parametrize("line", [
    "Progress: .artifacts/Q-3402/PROGRESS.md",
    "Your role is dev-astra. Work only in {herdr}/.artifacts/Q-3402. All input is read-only.",
])
def test_29_december_folders_are_refused_with_the_right_project_named(tmp_path: Path, line: str) -> None:
    """A worker runs in the brief's repository, so a short path lands there, not in the named project."""
    herdr, other = _pair(tmp_path)
    path = _brief(herdr, "short.md", f"Project: {other}\n{line.format(herdr=herdr.as_posix())}\n")
    errors = briefs.project_folder_errors(path, path.read_text(encoding="utf-8"))
    assert len(errors) == 1 and str(other / ".artifacts") in errors[0]


def test_short_path_is_fine_in_the_projects_own_repository(tmp_path: Path) -> None:
    herdr, _other = _pair(tmp_path)
    path = _brief(herdr, "own.md", f"Project: {herdr}\nProgress: .artifacts/Q-3402/PROGRESS.md\n")
    assert briefs.project_folder_errors(path, path.read_text(encoding="utf-8")) == []
