"""F03/F11/F18: executable resolution, read completeness, slash transport.

F03: `tool_path` resolves hc/herdr-app once to full paths — PATH first, then
the known `%LOCALAPPDATA%/Programs` install dirs — and a missing executable
says exactly what was searched.
F11: `read()` carries `hc read --json` `complete`/`why`/`how` so a caller can
tell a full transcript from an in-progress screen.
F18: in hc mode `prompt_command` never emits a standalone `herdr` command and
`send_slash` types slash commands as keys, because `hc send` wraps text so
providers cannot run them.
Review finding 1: a send whose target vanished before `hc send` ran raises
SendNotAttempted, which say.py can mark pending instead of uncertain.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from hx import host
from test_host_hc import FakeHc, _completed, _EMPTY_COMPOSER


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeHc:
    fake = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host.subprocess, "run", fake.run)
    monkeypatch.setattr(host, "tool_path", lambda name: "hc")
    return fake


def test_tool_path_prefers_path(monkeypatch: pytest.MonkeyPatch) -> None:
    host.tool_path.cache_clear()
    monkeypatch.setattr(host.shutil, "which", lambda name: "C:\\bin\\hc.exe")
    assert host.tool_path("hc") == "C:\\bin\\hc.exe"


def test_tool_path_falls_back_to_the_known_install_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host.tool_path.cache_clear()
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    installed = tmp_path / "Programs" / "herdr-core" / "hc.exe"
    installed.parent.mkdir(parents=True)
    installed.write_text("x", encoding="utf-8")
    assert host.tool_path("hc") == str(installed)


def test_tool_path_names_what_was_searched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host.tool_path.cache_clear()
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with pytest.raises(host.HostToolMissing) as excinfo:
        host.tool_path("hc")
    message = str(excinfo.value)
    assert "PATH" in message
    assert "herdr-core" in message


def test_tool_path_is_resolved_once(monkeypatch: pytest.MonkeyPatch) -> None:
    host.tool_path.cache_clear()
    calls: list[str] = []
    monkeypatch.setattr(
        host.shutil, "which", lambda name: calls.append(name) or "C:\\bin\\hc.exe")
    assert host.tool_path("hc") == host.tool_path("hc") == "C:\\bin\\hc.exe"
    assert calls == ["hc"]


def test_tool_path_without_a_known_dir_reports_path_only(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    host.tool_path.cache_clear()
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    with pytest.raises(host.HostToolMissing, match="PATH"):
        host.tool_path("herdr")


def test_run_uses_the_resolved_executable(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved = str(Path("C:\\tools\\hc.exe"))
    monkeypatch.setattr(host, "tool_path", lambda name: resolved)
    host.HcHost().all_members()
    assert fake.runs[0] == [resolved, "ls", "--json"]


def test_read_returns_text_with_completeness(fake: FakeHc) -> None:
    fake.read_payload = {
        "how": "screen", "complete": False, "why": "working", "text": "partial"}
    pane = host.HcHost().read("dev-codex", 40)
    assert pane == "partial"
    assert pane.complete is False
    assert pane.why == "working"
    assert pane.how == "screen"


def test_a_complete_read_is_marked_complete(fake: FakeHc) -> None:
    pane = host.HcHost().read("dev-codex", 40)
    assert pane == _EMPTY_COMPOSER["codex"]
    assert pane.complete is True
    assert pane.why is None


def test_a_failed_read_raises(fake: FakeHc) -> None:
    fake.read_fail = True
    with pytest.raises(RuntimeError):
        host.HcHost().read("dev-codex", 40)


def test_a_read_of_an_unknown_member_is_a_lookup_error(fake: FakeHc) -> None:
    with pytest.raises(ValueError, match="no live terminal"):
        host.HcHost().read("hx-ghost", 40)


def test_a_malformed_read_response_raises(fake: FakeHc) -> None:
    fake.read_raw = "not json"
    with pytest.raises(RuntimeError):
        host.HcHost().read("dev-codex", 40)


def test_the_standalone_read_marks_its_source(fake: FakeHc, monkeypatch) -> None:
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    def run(argv, **kwargs):
        return _completed("pane text")

    monkeypatch.setattr(host.subprocess, "run", run)
    pane = host.HerdrHost().read("dev-codex", 10)
    assert pane == "pane text"
    assert pane.how == "recent-unwrapped"
    assert pane.complete is None


_CODEX_IDLE = "› \n  gpt-5.2-codex high · 91% context left"
_CODEX_STAGED = "› /compact\n  gpt-5.2-codex high · 91% context left"
_CODEX_STAGED_CLEAR = "› /clear\n  gpt-5.2-codex high · 91% context left"
_DEVIN_RULE = "─" * 20
_DEVIN_IDLE = "❭ \n" + _DEVIN_RULE + "\nSWE-2 High · accept edits"
_DEVIN_STAGED = "❭ /compact\n" + _DEVIN_RULE + "\nSWE-2 High · accept edits"
_OPENCODE_EMPTY = "┃  \nBuild · opencode"
_OPENCODE_STAGED = "┃  /compact\nBuild · opencode"
_OPENCODE_UNRELATED = "┃  unfinished user draft\nBuild · opencode"


def _opencode_host(fake: FakeHc, *, session: str | None = "ses-opencode") -> Path | None:
    fake.terminals["t8"]["status"] = {"app": "opencode", "state": "idle"}
    if session is None:
        return None
    directory = Path(os.environ["HX_STATE_DIR"]) / "hc-bindings"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "t8.json"
    path.write_text(json.dumps({
        "terminal": "t8",
        "session_id": session,
        "pid": fake.terminals["t8"]["pid"],
        "cwd": fake.terminals["t8"]["cwd"],
    }), encoding="utf-8")
    return path


def _opencode_slash_reads(fake: FakeHc, monkeypatch, screen_for) -> tuple[list[bool], list[int]]:
    typed = [False]
    enters = [0]
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True,
                "text": screen_for(typed[0], enters[0])}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            enters[0] += 1
        elif argv[1] == "keys":
            typed[0] = True
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    return typed, enters


def _reads_staged_until_enter(fake, monkeypatch, staged: str, idle: str) -> None:
    enters = [0]
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True,
                "text": staged if enters[0] < 1 else idle}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3] == "enter":
            enters[0] += 1
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)


def test_send_slash_types_each_character_then_enter(fake: FakeHc, monkeypatch) -> None:
    _reads_staged_until_enter(fake, monkeypatch, _CODEX_STAGED, _CODEX_IDLE)
    assert host.HcHost().send_slash("dev-codex", "/compact") is True
    assert fake.keys == [
        ["hc", "keys", "t7", "/", "c", "o", "m", "p", "a", "c", "t"],
        ["hc", "keys", "t7", "enter"],
    ]


def test_send_slash_uses_a_member_address_without_a_roster_rescan(
    fake: FakeHc, monkeypatch
) -> None:
    _reads_staged_until_enter(fake, monkeypatch, _CODEX_STAGED_CLEAR, _CODEX_IDLE)
    member = host.HcHost().info("dev-codex")
    before = len(fake.runs)
    assert host.HcHost().send_slash(member, "/clear") is True
    assert fake.keys == [
        ["hc", "keys", "t7", "/", "c", "l", "e", "a", "r"],
        ["hc", "keys", "t7", "enter"],
    ]
    assert all(run[1] != "ls" for run in fake.runs[before:])


def test_send_slash_requires_a_slash_command(fake: FakeHc) -> None:
    with pytest.raises(ValueError):
        host.HcHost().send_slash("dev-codex", "compact")
    assert fake.keys == []


def test_send_slash_reports_a_failed_key_call(fake: FakeHc) -> None:
    fake.keys_fail = True
    assert host.HcHost().send_slash("dev-codex", "/compact") is False
    assert len(fake.keys) == 1


def test_send_slash_presses_enter_once_more_when_the_command_stays_staged(
    fake: FakeHc, monkeypatch
) -> None:
    """Live repro: the first Enter landed in Devin's slash-command menu."""
    enters = [0]
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            staged = enters[0] < 2
            return _completed(json.dumps({
                "how": "screen", "complete": True,
                "text": _DEVIN_STAGED if staged else _DEVIN_IDLE}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3] == "enter":
            enters[0] += 1
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is True
    assert fake.keys == [
        ["hc", "keys", "t9", "/", "c", "o", "m", "p", "a", "c", "t"],
        ["hc", "keys", "t9", "enter"],
        ["hc", "keys", "t9", "enter"],
    ]


def test_send_slash_is_unverified_when_the_command_stays_staged(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True, "text": _DEVIN_STAGED}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 2


def test_send_slash_never_retries_enter_for_a_submitted_command(
    fake: FakeHc, monkeypatch
) -> None:
    _reads_staged_until_enter(
        fake, monkeypatch, _CODEX_STAGED, "some output\n" + _CODEX_IDLE)
    assert host.HcHost().send_slash("dev-codex", "/compact") is True
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_never_enters_for_prompt_shaped_output_while_working(
    fake: FakeHc, monkeypatch
) -> None:
    """Review finding 2: a Markdown `> /compact` quote in task output is not a
    composer. The pane is working, so Enter would reach an unseen prompt."""
    fake.terminals["t7"]["status"]["state"] = "working"
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "Model output only\n> /compact\nworking..."}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="the pane is working"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


@pytest.mark.parametrize("text", [
    "Model output only\n> /compact\nworking...",
    "Model output only\n> /compact",
])
def test_send_slash_never_enters_for_prompt_shaped_output_while_idle(
    fake: FakeHc, monkeypatch, text: str
) -> None:
    """Round-2 review finding 1: an idle screen whose `> /compact` sits in
    output — not at the codex composer position above its model status line —
    means the typed keys staged nowhere Enter should confirm."""
    fake.read_payload = {"how": "screen", "complete": True, "text": text}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="no Codex composer"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_ignores_a_devin_prompt_not_above_the_footer_rule(
    fake: FakeHc, monkeypatch
) -> None:
    """Round-2 review finding 1: `❭ /compact` in output — above ordinary text,
    not the footer rule — is not Devin's composer."""
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "❭ /compact\nmore output\n" + _DEVIN_RULE +
                                 "\nSWE-2 High · accept edits"}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_retries_enter_for_the_codex_composer_position(
    fake: FakeHc, monkeypatch
) -> None:
    """`› /compact` directly above the codex model status line is the staged composer."""
    fake.read_payload = {"how": "screen", "complete": True, "text": _CODEX_STAGED}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-codex", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 2


def test_send_slash_retries_enter_for_the_opencode_input_box(
    fake: FakeHc, monkeypatch
) -> None:
    """`┃  /compact` inside the input box directly above `Build` is the staged
    composer — the OpenCode menu needs the second Enter."""
    _opencode_host(fake)
    _opencode_slash_reads(
        fake, monkeypatch,
        lambda typed, enters: (
            _OPENCODE_EMPTY if not typed
            else _OPENCODE_STAGED if enters < 2
            else _OPENCODE_EMPTY))
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    enters_sent = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters_sent) == 2


@pytest.mark.parametrize("text", [
    "No OpenCode composer is rendered",
    _OPENCODE_UNRELATED,
    _OPENCODE_STAGED,
])
def test_send_slash_opencode_never_types_over_an_unowned_composer(
    fake: FakeHc, monkeypatch, text: str
) -> None:
    """The watcher path may compact an idle OpenCode pane, but only an empty
    composer proves the typed command is ours and no draft is in the way."""
    _opencode_host(fake)
    fake.read_payload = {"how": "screen", "complete": True, "text": text}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert fake.keys == []


def test_send_slash_opencode_never_types_while_busy(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    fake.terminals["t8"]["status"]["state"] = "working"
    fake.read_payload = {"how": "screen", "complete": True, "text": _OPENCODE_EMPTY}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert fake.keys == []


@pytest.mark.parametrize("post_type", [
    "No OpenCode composer is rendered",
    _OPENCODE_UNRELATED,
    _OPENCODE_EMPTY,
])
def test_send_slash_opencode_requires_exact_owned_command_before_enter(
    fake: FakeHc, monkeypatch, post_type: str
) -> None:
    _opencode_host(fake)
    _opencode_slash_reads(
        fake, monkeypatch,
        lambda typed, _enters: _OPENCODE_EMPTY if not typed else post_type)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert enters == []


def test_send_slash_opencode_refuses_enter_when_the_pane_turns_busy(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    original = fake.run
    typed = [False]

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True,
                "text": _OPENCODE_EMPTY if not typed[0] else _OPENCODE_STAGED}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] != ["enter"]:
            typed[0] = True
            fake.terminals["t8"]["status"]["state"] = "working"
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert enters == []


@pytest.mark.parametrize("after_enter", [
    _OPENCODE_UNRELATED,
    "No OpenCode composer is rendered",
])
def test_send_slash_opencode_does_not_call_unknown_or_unrelated_text_success(
    fake: FakeHc, monkeypatch, after_enter: str
) -> None:
    _opencode_host(fake)
    _opencode_slash_reads(
        fake, monkeypatch,
        lambda typed, enters: (
            _OPENCODE_EMPTY if not typed
            else _OPENCODE_STAGED if enters == 0
            else after_enter))
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def _staged_opencode_after_first_enter(fake: FakeHc, monkeypatch):
    _opencode_slash_reads(
        fake, monkeypatch,
        lambda typed, _enters: _OPENCODE_EMPTY if not typed else _OPENCODE_STAGED)
    return host.subprocess.run


def test_send_slash_opencode_rechecks_exact_command_before_menu_enter(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    fake.terminals["t8"]["turn"] = 7
    wrapped_run = _staged_opencode_after_first_enter(fake, monkeypatch)

    def turn_changed(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            fake.terminals["t8"]["turn"] = 8
        return result

    monkeypatch.setattr(host.subprocess, "run", turn_changed)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_opencode_never_retries_enter_after_pane_identity_change(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    wrapped_run = _staged_opencode_after_first_enter(fake, monkeypatch)

    def identity_changed(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            fake.terminals["t8"]["pid"] = 99
        return result

    monkeypatch.setattr(host.subprocess, "run", identity_changed)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_opencode_never_retries_enter_after_session_change(
    fake: FakeHc, monkeypatch
) -> None:
    binding = _opencode_host(fake)
    wrapped_run = _staged_opencode_after_first_enter(fake, monkeypatch)

    def session_changed(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            data = json.loads(binding.read_text(encoding="utf-8"))
            data["session_id"] = "ses-other"
            binding.write_text(json.dumps(data), encoding="utf-8")
        return result

    monkeypatch.setattr(host.subprocess, "run", session_changed)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_opencode_never_types_without_a_session_binding(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake, session=None)
    fake.read_payload = {"how": "screen", "complete": True, "text": _OPENCODE_EMPTY}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="session"):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert fake.keys == []


@pytest.mark.parametrize("broken", [
    {"terminal": "t-other"},
    {"pid": 999},
    {"session_id": ""},
])
def test_send_slash_opencode_never_types_with_an_invalid_session_binding(
    fake: FakeHc, monkeypatch, broken: dict
) -> None:
    binding = _opencode_host(fake)
    data = json.loads(binding.read_text(encoding="utf-8"))
    data.update(broken)
    binding.write_text(json.dumps(data), encoding="utf-8")
    fake.read_payload = {"how": "screen", "complete": True, "text": _OPENCODE_EMPTY}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="session"):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert fake.keys == []


@pytest.mark.parametrize(("field", "value"), [
    ("state", "finished"),
    ("created_ms", None),
    ("created_ms", 0),
    ("pid", None),
    ("pid", 0),
])
def test_send_slash_opencode_never_types_without_positive_live_pane_identity(
    fake: FakeHc, monkeypatch, field: str, value
) -> None:
    _opencode_host(fake)
    fake.terminals["t8"][field] = value
    fake.read_payload = {"how": "screen", "complete": True, "text": _OPENCODE_EMPTY}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="pane"):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert fake.keys == []


def _empty_opencode_after_first_enter(fake: FakeHc, monkeypatch):
    _opencode_slash_reads(
        fake, monkeypatch,
        lambda typed, enters: (
            _OPENCODE_EMPTY if not typed
            else _OPENCODE_STAGED if enters == 0
            else _OPENCODE_EMPTY))
    return host.subprocess.run


def test_send_slash_opencode_rejects_empty_composer_after_pane_identity_change(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    wrapped_run = _empty_opencode_after_first_enter(fake, monkeypatch)

    def pane_changed(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            fake.terminals["t8"]["created_ms"] += 1
        return result

    monkeypatch.setattr(host.subprocess, "run", pane_changed)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_opencode_rejects_empty_composer_after_session_change(
    fake: FakeHc, monkeypatch
) -> None:
    binding = _opencode_host(fake)
    wrapped_run = _empty_opencode_after_first_enter(fake, monkeypatch)

    def session_changed(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            data = json.loads(binding.read_text(encoding="utf-8"))
            data["session_id"] = "ses-other"
            binding.write_text(json.dumps(data), encoding="utf-8")
        return result

    monkeypatch.setattr(host.subprocess, "run", session_changed)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_opencode_accepts_expected_transition_with_same_identity(
    fake: FakeHc, monkeypatch
) -> None:
    _opencode_host(fake)
    fake.terminals["t8"]["turn"] = 7
    wrapped_run = _empty_opencode_after_first_enter(fake, monkeypatch)

    def compaction_started(argv, **kwargs):
        result = wrapped_run(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            fake.terminals["t8"]["turn"] = 8
            fake.terminals["t8"]["status"]["state"] = "working"
        return result

    monkeypatch.setattr(host.subprocess, "run", compaction_started)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_is_unverified_for_a_provider_without_a_composer_position(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True, "text": "> /compact"}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-claude", "/compact") is False
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_is_unverified_without_a_visible_composer(
    fake: FakeHc, monkeypatch
) -> None:
    """Review finding 2: no composer line means nothing proves what Enter accepts."""
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "No composer currently rendered"}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="no Codex composer"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_is_unverified_when_the_screen_cannot_be_read(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_fail = True
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="could not be read"):
        host.HcHost().send_slash("dev-codex", "/compact")


_CODEX_MODEL_OFFER = (
    "  Weekly rate limit nearly reached.\n"
    "  Switch to gpt-6-luna to keep working?\n"
    "  › Switch model   Esc to dismiss\n"
)
_CODEX_OFFER_IN_COMPOSER = (
    "› Switch to gpt-6-luna   Esc to dismiss\n"
    "  gpt-5.2-codex high · 91% context left")
_CODEX_PLACEHOLDER = (
    "› Ask Codex to do anything\n\n"
    "  gpt-5.2-codex high · 91% context left")


@pytest.mark.parametrize("text,seen", [
    (_CODEX_MODEL_OFFER, "Switch model"),
    (_CODEX_OFFER_IN_COMPOSER, "Switch to gpt-6-luna"),
])
def test_send_slash_refuses_a_pending_offer_before_enter(
    fake: FakeHc, monkeypatch, text: str, seen: str
) -> None:
    """Q-911: the 22 Nov model switch — a pending offer owns Enter, so the
    typed /compact must never be followed by it. The refusal names what it saw."""
    fake.read_payload = {"how": "screen", "complete": True, "text": text}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="pending prompt") as excinfo:
        host.HcHost().send_slash("dev-codex", "/compact")
    assert seen in str(excinfo.value)
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_refuses_when_the_command_never_staged(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="pending prompt"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_refuses_enter_when_the_screen_read_fails_with_text(
    fake: FakeHc, monkeypatch
) -> None:
    """Q-919 finding 1: `hc read` can exit nonzero yet still print a screen.
    A failed read is no screen at all: nothing may release Enter."""
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True, "text": _CODEX_STAGED}), 1)
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="could not be read"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_refuses_enter_on_an_incomplete_screen_read(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": False,
                         "why": "still rendering", "text": _CODEX_STAGED}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="incomplete"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


_CODEX_STAGED_OVER_OFFER = (
    "› /compact\n"
    "  gpt-5.2-codex high · 91% context left\n"
    "  Switch to gpt-6-luna to keep working?  › Switch model   Esc to dismiss\n")


def test_send_slash_refuses_enter_for_an_offer_below_the_composer(
    fake: FakeHc, monkeypatch
) -> None:
    """Q-919 finding 1: the composer holding /compact is not enough — a prompt
    rendered under the Codex status line owns Enter just the same."""
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": _CODEX_STAGED_OVER_OFFER}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="below"):
        host.HcHost().send_slash("dev-codex", "/compact")
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 0


def test_send_slash_rechecks_the_screen_before_the_retry_enter(
    fake: FakeHc, monkeypatch
) -> None:
    """Q-919 finding 1: an offer that surfaces only after the first Enter must
    still stop the retry — every Enter passes the same guard."""
    enters = [0]
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True,
                "text": _CODEX_STAGED if enters[0] < 1 else _CODEX_STAGED_OVER_OFFER}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3] == "enter":
            enters[0] += 1
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    with pytest.raises(host.SendNotAttempted, match="below"):
        host.HcHost().send_slash("dev-codex", "/compact")
    assert enters[0] == 1


@pytest.mark.parametrize("member,text,expected", [
    ("dev-devin", _DEVIN_IDLE, True),
    ("dev-claude", "> /compact", False),
])
def test_send_slash_keeps_main_key_ordering_off_codex(
    fake: FakeHc, monkeypatch, member: str, text: str, expected: bool
) -> None:
    """Q-919 finding 4: providers without a composer guard keep main's ordering
    (type, Enter, then verify). No settle sits between the keys."""
    fake.read_payload = {"how": "screen", "complete": True, "text": text}
    events: list[list] = []
    original = fake.run

    def run(argv, **kwargs):
        events.append(list(argv))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep",
                        lambda seconds: events.append(["sleep", seconds]))
    assert host.HcHost().send_slash(member, "/compact") is expected
    typed = next(i for i, e in enumerate(events)
                 if e[:2] == ["hc", "keys"] and e[3:] != ["enter"])
    assert events[typed + 1][3:] == ["enter"]


def test_send_slash_ignores_the_command_in_output_above_the_composer(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "Finished /compact successfully.\n" + _DEVIN_IDLE}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is True
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_ignores_a_scrollback_echo_above_an_empty_prompt(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "❭ /compact\nFinished /compact successfully.\n" + _DEVIN_IDLE}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is True
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_staged_command_matches_the_exact_command_only(
    fake: FakeHc, monkeypatch
) -> None:
    fake.read_payload = {"how": "screen", "complete": True,
                         "text": "❭ /compactx\n" + _DEVIN_RULE + "\nSWE-2 High · accept edits"}
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    assert host.HcHost().send_slash("dev-devin", "/compact") is True
    enters = [run for run in fake.keys if run[3:] == ["enter"]]
    assert len(enters) == 1


def test_send_slash_to_a_vanished_member_was_never_attempted(fake: FakeHc) -> None:
    del fake.terminals["t1"]
    fake.order.remove("t1")
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-claude", "/compact")
    assert fake.keys == []


def test_the_standalone_host_prompts_a_slash_command_natively(monkeypatch) -> None:
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    calls: list[list[str]] = []

    def run(argv, **kwargs):
        calls.append(list(argv))
        return _completed("")

    monkeypatch.setattr(host.subprocess, "run", run)
    assert host.HerdrHost().send_slash("dev-codex", "/compact") is True
    assert calls == [["herdr", "agent", "prompt", "dev-codex", "/compact"]]


def test_a_send_whose_target_vanished_was_never_attempted(fake: FakeHc) -> None:
    del fake.terminals["t1"]
    fake.order.remove("t1")
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_checked("dev-claude", "report")
    assert fake.sent == []
    assert isinstance(host.SendNotAttempted("x"), ValueError)


def test_a_missing_executable_was_never_attempted(
    fake: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(name: str) -> str:
        raise host.HostToolMissing(f"no {name} executable found; searched PATH")

    monkeypatch.setattr(host, "tool_path", missing)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_checked("dev-claude", "report")
    assert fake.sent == []


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired(["hc", "ls"], 30),
                                  OSError("roster unavailable")])
def test_roster_failure_before_send_is_not_attempted(fake: FakeHc, monkeypatch, error) -> None:
    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(host.HcHost, "_run", run)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_checked("dev-claude", "report")
    assert fake.sent == []


def test_codex_footer_hint_row_is_not_an_offer():
    from hx.host import _below_codex_status
    idle = (
        "\n› /compact\n\n"
        "  GPT-6.2-Sol medium · ~\\Documents\\Projects\\todo-rpg · Review q914 brief\n"
        "  ← for agents · ? for shortcuts                            ⚠ 4 warnings · f2 to view\n"
    )
    assert _below_codex_status(idle) == "", "live idle footer must not block a staged /compact"
    offer = idle + "  Switch to gpt-6-luna to keep going? [Enter] yes\n"
    assert "Switch to gpt-6-luna" in _below_codex_status(offer), "a real offer under the footer still refuses"
