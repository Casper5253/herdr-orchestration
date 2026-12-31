import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "team_reset", Path(__file__).parents[1] / "tools" / "team_reset.py")
team_reset = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(team_reset)

SEATS = json.loads((team_reset.REPO / "policy.json").read_text(encoding="utf-8"))["team_v1"]


def seat(role, status="idle", cwd=team_reset.REPO):
    return {"name": f"dev-{role}", "role": role, "status": status, "cwd": str(cwd)}


@pytest.mark.parametrize("member, action", [
    (seat("lead", "working"), "lead"),
    (seat("cloud2"), "cloud"),
    (seat("astra-trade"), "close"),
    (seat("astra-trade", "working"), "busy"),
    (seat("astra-deep"), "clear"),
    (seat("sol2", "working"), "busy"),
    (seat("devin1"), "busy"),
    (seat("devin1", "done", team_reset.REPO.parent / "todo-rpg"), "clear"),
])
def test_each_seat_gets_one_action(member, action):
    assert team_reset.plan({member["name"]: member}, SEATS) == {member["name"]: action}


@pytest.mark.parametrize("kind, screen, fresh", [
    ("codex", "old\n>_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n", True),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› fix it\n• Done\n› Ask Codex to do anything\n", False),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› /clear\n", False),
    ("codex", "", False),
    ("devin", "❭ old task\n ✓ Started new session\n❭ Ask Devin to build features, fix bugs…\n", True),
    ("devin", "❭ old task\n Done.\n❭ Ask Devin to build features\n", False),
    ("opencode", 'Ask anything… "Fix broken tests"\nBuild · DeepSeek', True),
    ("opencode", "Done.\n▣  Build · DeepSeek · 1m\n", False),
])
def test_fresh_needs_an_empty_prompt_after_the_newest_start(kind, screen, fresh):
    assert team_reset.is_fresh(screen, kind) is fresh


def prompt_screen(kind, text):
    if kind == "codex":
        return f">_ OpenAI Codex (v0.180.0)\n› {text}\n  GPT-6.2 Sol medium"
    if kind == "devin":
        return f"✓ Started new session\n❭ {text}\n──────────────\nSWE-2.1 XHigh"
    return f'Ask anything… "Fix broken tests"\n  ┃ {text}\n  ┃ Build · DeepSeek'


FRESH_SCREENS = {
    "codex": ">_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n  GPT-6.2 Sol medium",
    "devin": "✓ Started new session\n❭ Ask Devin to build features, fix bugs, or work on your code\n──────────────\nSWE-2.1 XHigh",
    "opencode": 'Ask anything… "Fix broken tests"\nBuild · DeepSeek',
}

ACTIVE_EMPTY_SCREENS = {
    "codex": ">_ OpenAI Codex (v0.180.0)\n› fix it\n• Done\n› Ask Codex to do anything\n  GPT-6.2 Sol medium",
    "devin": "✓ Started new session\n❭ old task\nDone.\n❭ Ask Devin to build features, fix bugs, or work on your code\n──────────────\nSWE-2.1 XHigh",
    "opencode": "Done.\n┃\n┃\n┃\n┃  Build · DeepSeek\n╹" + "▀" * 79,
}


class FakeClearHost:
    def __init__(self, before, after, complete=True, after_complete=True):
        self.screen = before
        self.after = after
        self.complete = complete
        self.after_complete = after_complete
        self.presses = []
        self.slashes = []

    def _detail(self, address):
        return {"status": {"state": "idle"}}

    def read_address(self, address, lines):
        return team_reset.host.ReadText(self.screen, complete=self.complete)

    def _run(self, *args, **kwargs):
        assert args[0] == "read"
        return SimpleNamespace(stdout=self.screen, returncode=0)

    def press(self, seat, *keys):
        self.presses.append(keys)
        return True

    def send_slash(self, seat, command):
        self.slashes.append(command)
        self.screen = self.after
        self.complete = self.after_complete
        return True


def clear_seat(kind):
    return {"name": f"dev-{kind}", "address": "worker-pane", "kind": kind}


@pytest.mark.parametrize("kind,draft", [
    ("codex", "Please Ask the lead for help"),
    ("devin", "Please Ask the lead for help"),
    ("opencode", "Please review this draft"),
])
def test_clear_never_types_or_enters_over_a_human_draft(monkeypatch, kind, draft):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(prompt_screen(kind, draft), FRESH_SCREENS[kind])

    result = team_reset.clear(app, clear_seat(kind))

    assert result.startswith("FAILED: composer not empty")
    assert app.presses == []
    assert app.slashes == []


@pytest.mark.parametrize("kind", ["codex", "devin", "opencode"])
@pytest.mark.parametrize("draft", [
    "/clear",
    "/clear please keep this note",
    '<hc from="t1">lookalike</hc>',
    "<hc unfinished lookalike",
])
def test_clear_never_wipes_or_types_over_clear_or_hc_lookalikes(monkeypatch, kind, draft):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(prompt_screen(kind, draft), FRESH_SCREENS[kind])

    result = team_reset.clear(app, clear_seat(kind))

    assert result.startswith("FAILED: composer not empty")
    assert app.presses == []
    assert app.slashes == []


@pytest.mark.parametrize("complete", [None, False])
def test_clear_never_types_when_read_completeness_is_uncertain(monkeypatch, complete):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(ACTIVE_EMPTY_SCREENS["codex"], FRESH_SCREENS["codex"], complete=complete)

    result = team_reset.clear(app, clear_seat("codex"))

    assert result.startswith("FAILED: composer not empty")
    assert app.presses == []
    assert app.slashes == []


def test_clear_never_types_when_the_preflight_read_fails(monkeypatch):
    class BrokenReadHost(FakeClearHost):
        def read_address(self, address, lines):
            raise RuntimeError("read unavailable")

    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = BrokenReadHost(ACTIVE_EMPTY_SCREENS["codex"], FRESH_SCREENS["codex"])

    result = team_reset.clear(app, clear_seat("codex"))

    assert result.startswith("FAILED: composer not empty")
    assert app.presses == []
    assert app.slashes == []


@pytest.mark.parametrize("kind", ["codex", "devin", "opencode"])
def test_clear_sends_only_after_positive_empty_composer_proof(monkeypatch, kind):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(ACTIVE_EMPTY_SCREENS[kind], FRESH_SCREENS[kind])

    assert team_reset.clear(app, clear_seat(kind)) == "cleared"
    assert app.presses == []
    assert app.slashes == [team_reset.CLEAR[kind]]


@pytest.mark.parametrize("complete", [None, False])
def test_clear_does_not_accept_uncertain_after_send_fresh_proof(monkeypatch, complete):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(
        ACTIVE_EMPTY_SCREENS["codex"], FRESH_SCREENS["codex"], after_complete=complete)

    result = team_reset.clear(app, clear_seat("codex"))

    assert result.startswith("FAILED:")
    assert app.slashes == ["/clear"]


@pytest.mark.parametrize("kind", ["codex", "devin", "opencode"])
def test_clear_leaves_an_already_fresh_screen_untouched(monkeypatch, kind):
    monkeypatch.setattr(team_reset.time, "sleep", lambda seconds: None)
    app = FakeClearHost(FRESH_SCREENS[kind], FRESH_SCREENS[kind])

    assert team_reset.clear(app, clear_seat(kind)) == "already fresh"
    assert app.presses == []
    assert app.slashes == []


def test_only_messages_that_can_still_arrive_at_a_reset_seat_are_cancelled(tmp_path):
    def write(name, **record):
        (tmp_path / "dev__lead").mkdir(exist_ok=True)
        (tmp_path / "dev__lead" / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")

    write("held", target="dev-sol2", state="pending")
    write("staged", target="dev-sol2", state="uncertain", receipt="staged")
    write("history", target="dev-sol2", state="uncertain", receipt="uncertain")
    write("sent", target="dev-sol2", state="delivered")
    write("report", target="dev-lead", state="pending")
    assert team_reset.cancel_mail([tmp_path], {"dev-sol2"}, dry_run=True) == 2
    assert team_reset.cancel_mail([tmp_path], {"dev-sol2"}) == 2
    states = {p.stem: json.loads(p.read_text(encoding="utf-8"))["state"] for p in tmp_path.glob("*/*.json")}
    assert states == {"held": "cancelled", "staged": "cancelled", "history": "uncertain",
                      "sent": "delivered", "report": "pending"}


def shell_detail(**overrides):
    detail = {
        "state": "live", "reason": "restored", "pid": 100,
        "foreground": {"name": "powershell.exe", "pid": 100},
        "status": {"state": "idle"},
    }
    detail.update(overrides)
    return detail


def test_empty_shell_rejects_incomplete_process_inventory_rows():
    processes = [
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "other.exe"},
        {"ParentProcessId": 100, "Name": "pidless-child.exe"},
    ]
    assert not team_reset.empty_shell_detail(shell_detail(), processes, r"PS C:\repo>")


def test_empty_shell_rejects_inventory_missing_root_pid():
    processes = [{"ProcessId": 200, "ParentProcessId": 1, "Name": "other.exe"}]
    assert not team_reset.empty_shell_detail(shell_detail(), processes, r"PS C:\repo>")


@pytest.mark.parametrize("screen", [r"PS C:\repo> echo >", r"C:\repo>"])
def test_empty_shell_rejects_text_after_prompt_and_bare_cmd(screen):
    processes = [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}]
    assert not team_reset.empty_shell_detail(shell_detail(), processes, screen)


def test_empty_shell_accepts_only_complete_positive_proof():
    processes = [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}]
    assert team_reset.empty_shell_detail(shell_detail(), processes, r"PS C:\repo>")


def test_empty_shell_rejects_busy_status():
    processes = [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}]
    detail = shell_detail(status={"state": "working"})
    assert not team_reset.empty_shell_detail(detail, processes, r"PS C:\repo>")


def test_same_labeled_seat_requires_identical_identity_and_labels():
    before = {
        "address": "t9", "name": "dev-sol2", "pid": 100, "created_ms": 7,
        "cwd": "C:/repo", "state": "live", "labels": {"team": "dev", "role": "sol2"},
    }
    after = dict(before, labels=dict(before["labels"]))
    assert team_reset.same_labeled_seat(before, after)
    changed = dict(after, labels={**after["labels"], "role": "other"})
    assert not team_reset.same_labeled_seat(before, changed)
    assert not team_reset.same_labeled_seat(before, dict(after, pid=101))


def test_empty_shell_now_uses_fresh_detail_processes_and_screen():
    class App:
        def __init__(self):
            self.detail_reads = 0
            self.screen_reads = 0

        def _detail(self, address):
            self.detail_reads += 1
            return {
                "address": "t9", "name": "dev-sol2", "state": "live", "reason": "restored",
                "pid": 100, "created_ms": 7, "cwd": "C:/repo",
                "labels": {"team": "dev", "role": "sol2"},
                "foreground": {"name": "powershell.exe", "pid": 100},
                "status": {"state": "idle"}, "keep": True,
                "process_list": [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}],
            }

        def read_address(self, address, lines):
            self.screen_reads += 1
            return "PS C:/repo>"

    app = App()
    seat = {"address": "t9"}
    proven, detail = team_reset.empty_shell_now(app, seat)
    assert proven and detail["pid"] == 100
    before = {key: detail.get(key) for key in ("address", "name", "pid", "created_ms", "cwd", "state", "labels")}
    proven_again, _ = team_reset.empty_shell_now(app, seat, before)
    assert proven_again
    assert app.detail_reads == 2 and app.screen_reads == 2


def test_empty_shell_now_refreshes_process_inventory_every_time(monkeypatch):
    calls = []

    def inventory():
        calls.append(1)
        return [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}]

    class App:
        def _detail(self, address):
            return {
                "address": "t9", "name": "dev-sol2", "state": "live", "reason": "restored",
                "pid": 100, "created_ms": 7, "cwd": "C:/repo",
                "labels": {"team": "dev", "role": "sol2"},
                "foreground": {"name": "powershell.exe", "pid": 100},
                "status": {"state": "idle"},
            }

        def read_address(self, address, lines):
            return "PS C:/repo>"

    monkeypatch.setattr(team_reset, "process_inventory", inventory)
    assert team_reset.empty_shell_now(App(), {"address": "t9"})[0]
    assert team_reset.empty_shell_now(App(), {"address": "t9"})[0]
    assert len(calls) == 2


def test_doubtful_shell_is_busy_not_cleared_or_closed():
    member = seat("devin1")
    member["shell_doubt"] = True
    assert team_reset.plan({member["name"]: member}, SEATS) == {member["name"]: "busy"}


def close_proof_app():
    class App:
        def __init__(self):
            self.calls = []
            self.killed = False
            self.terminal_id = "lead-terminal"
            self.detail = {
                "address": "t9", "argv": ["powershell.exe"], "cols": 80, "created_ms": 7,
                "cwd": "C:/repo", "die_with_parent": False, "exit_code": None, "finished_ms": None,
                "foreground": {"name": "powershell.exe", "pid": 100, "argv": ["powershell.exe"], "cwd": "C:/repo"},
                "identity": "fixture-terminal", "keep": True, "labels": {"team": "dev", "role": "sol2"},
                "name": "dev-sol2", "notify": None, "parent": None, "pid": 100, "reason": "restored",
                "records": [], "reported": False, "rm": False, "rows": 24, "screen": "", "signal": None,
                "state": "live", "status": {"state": "idle"}, "status_ms": 1, "template": None,
                "title": None, "turn": 1,
            }

        def roster_row(self):
            return dict(self.detail)

        def other_row(self):
            return dict(self.roster_row(), address="t8", name="dev-sol1", pid=200,
                        labels={"team": "dev", "role": "sol1"})

        def _live_rows(self):
            rows = [self.other_row()]
            if not self.killed:
                rows.insert(0, self.roster_row())
            return rows

        def _detail(self, address):
            return dict(self.detail)

        def read_address(self, address, lines):
            return "PS C:" + chr(92) + "repo>"

        def _run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("keep", "t9"):
                self.detail["keep"] = args[-1] == "--on"
            if args[:2] == ("kill", "t9"):
                self.killed = True
            return SimpleNamespace(returncode=0)

    return App()


def close_proof_seat(detail):
    return {
        "address": "t9", "empty_shell": True,
        "empty_shell_identity": {key: detail.get(key) for key in ("address", "name", "pid", "created_ms", "cwd", "state", "labels")},
    }


def test_empty_shell_close_reproves_then_keep_and_kill_in_order(monkeypatch):
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}, {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    app = close_proof_app()
    seat = close_proof_seat(app.detail)
    assert team_reset.close_seat(app, seat, "restart") == "closed empty shell"
    assert app.calls == [("keep", "t9", "--off"), ("kill", "t9")]


def test_empty_shell_close_never_kills_when_final_reproof_changes(monkeypatch):
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [{"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"}, {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    app = close_proof_app()
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    app.detail["pid"] = 101
    result = team_reset.close_seat(app, seat, "restart")
    assert result.startswith("FAILED:")
    assert not [call for call in app.calls if call and call[0] == "kill"]


def mutate_shell(app, pid):
    app.detail["pid"] = pid
    app.detail["foreground"] = {"name": "powershell.exe", "pid": pid}


def test_team_reset_close_retries_once_with_one_fresh_decision(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": app.detail["pid"], "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    mutate_shell(app, 101)
    assert team_reset.close_seat(app, seat, "restart") == "closed empty shell"
    assert [call for call in app.calls if call and call[0] == "kill"] == [("kill", "t9")]


def test_team_reset_close_never_retries_twice(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": app.detail["pid"], "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    mutate_shell(app, 101)
    original_detail = app._detail
    reads = {"count": 0}
    def detail(address):
        reads["count"] += 1
        data = original_detail(address)
        if reads["count"] >= 3 and data["pid"] == 101:
            data["pid"] = 102
            data["foreground"] = {"name": "powershell.exe", "pid": 102}
        return data
    app._detail = detail
    result = team_reset.close_seat(app, seat, "restart")
    assert result.startswith("FAILED:")
    assert not [call for call in app.calls if call and call[0] == "kill"]

def test_wrong_folder_node_program_is_refused_before_close(monkeypatch):
    app = close_proof_app()
    app.detail.update(status={"state": "idle"}, foreground={"name": "node.exe", "pid": 100, "argv": ["node.exe"], "cwd": "C:/repo"}, reason=None, template=None)
    app.detail.pop("foreground", None)
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "node.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = {"address": "t9"}
    result = team_reset.close_seat(app, seat, "restart")
    assert "kind" in result or "close refused" in result
    assert not [call for call in app.calls if call and call[0] == "kill"]

def test_capture_preserves_original_roster_identity_against_replacement(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 101, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    original_rows = app._live_rows()
    app.detail["pid"] = 101
    app.detail["created_ms"] = 99
    app.detail["foreground"] = {"name": "powershell.exe", "pid": 101}
    with pytest.raises(team_reset.close_gate.CloseRefusal) as exc:
        team_reset.capture_close_decision(app, {"address": "t9"}, "empty-shell", roster_rows=original_rows)
    assert exc.value.field in {"pid", "created_ms"}


def test_capture_preserves_original_roster_role_against_relabel(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    original_rows = app._live_rows()
    app.detail["labels"] = {"team": "dev", "role": "sol1"}
    with pytest.raises(team_reset.close_gate.CloseRefusal) as exc:
        team_reset.capture_close_decision(app, {"address": "t9"}, "empty-shell", roster_rows=original_rows)
    assert exc.value.field == "labels"


def test_wrong_folder_known_codex_alone_is_busy_not_close_or_restart():
    member = seat("sol2", "done", team_reset.REPO.parent / "todo-rpg")
    assert team_reset.plan({member["name"]: member}, SEATS) == {member["name"]: "busy"}


def test_busy_refusal_sends_no_keep_or_kill(monkeypatch):
    app = close_proof_app()
    app.detail["status"] = {"state": "busy"}
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    result = team_reset.close_seat(app, close_proof_seat(app.detail), "restart")
    assert result.startswith("FAILED:")
    assert app.calls == [("keep", "t9", "--off"), ("keep", "t9", "--on")]


def test_retry_reproof_does_not_adopt_node_replacement(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 101, "ParentProcessId": 1, "Name": "node.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    app.detail["pid"] = 101
    app.detail["foreground"] = {"name": "node.exe", "pid": 101}
    result = team_reset.close_seat(app, seat, "restart")
    assert result.startswith("FAILED:")
    assert app.calls == []


def test_closing_actions_are_serial_and_stop_after_failure():
    calls = []
    def act(name):
        calls.append(name)
        return "FAILED: close refused at pid" if name == "t9" else "closed"
    results, failed = team_reset.run_closing_actions(["t9", "t8"], act)
    assert failed and calls == ["t9"] and "t8" not in results

def test_keep_off_failure_closes_nothing(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    original = app._run
    def run(*args, **kwargs):
        if args[:2] == ("keep", "t9") and args[-1] == "--off":
            app.calls.append(args)
            return SimpleNamespace(returncode=1, stderr="off failed", stdout="")
        return original(*args, **kwargs)
    app._run = run
    result = team_reset.close_seat(app, close_proof_seat(app.detail), "restart")
    assert "keep --off failed" in result
    assert app.calls == [("keep", "t9", "--off")]


def test_keep_restoration_failure_is_named_after_refusal(monkeypatch):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    app.detail["status"] = {"state": "busy"}
    original = app._run
    def run(*args, **kwargs):
        if args[:2] == ("keep", "t9") and args[-1] == "--on":
            app.calls.append(args)
            return SimpleNamespace(returncode=1, stderr="restore failed", stdout="")
        return original(*args, **kwargs)
    app._run = run
    result = team_reset.close_seat(app, seat, "restart")
    assert "keep restoration failed" in result and "restore failed" in result
    assert app.calls == [("keep", "t9", "--off"), ("keep", "t9", "--on")]
    assert not [call for call in app.calls if call and call[0] == "kill"]


def test_one_retry_is_shared_by_all_seats(monkeypatch):
    shared = {"used": False}
    outcomes = []
    apps = []
    for pid in (101, 102):
        app = close_proof_app()
        apps.append(app)
        monkeypatch.setattr(team_reset, "process_inventory", lambda app=app: [
            {"ProcessId": app.detail["pid"], "ParentProcessId": 1, "Name": "powershell.exe"},
            {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
        seat = close_proof_seat(app.detail)
        seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
        mutate_shell(app, pid)
        outcomes.append(team_reset.close_seat(app, seat, "restart", retry_state=shared))
    assert outcomes[0] == "closed empty shell"
    assert outcomes[1].startswith("FAILED:")
    assert [call for call in apps[0].calls if call and call[0] == "kill"] == [("kill", "t9")]
    assert not [call for call in apps[1].calls if call and call[0] == "kill"]

@pytest.mark.parametrize("failure", [OSError("keep off missing"), subprocess.TimeoutExpired(["hc"], 30)])
def test_keep_off_raised_failure_is_named_and_closes_nothing(monkeypatch, failure):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    def run(*args, **kwargs):
        if args[:2] == ("keep", "t9") and args[-1] == "--off":
            app.calls.append(args)
            raise failure
        return SimpleNamespace(returncode=0)
    app._run = run
    result = team_reset.close_seat(app, close_proof_seat(app.detail), "restart")
    assert "keep --off raised" in result and "close not attempted" in result
    assert app.calls == [("keep", "t9", "--off")]


@pytest.mark.parametrize("failure", [OSError("restore missing"), subprocess.TimeoutExpired(["hc"], 30)])
def test_keep_restore_raised_failure_is_named_after_refusal(monkeypatch, failure):
    app = close_proof_app()
    monkeypatch.setattr(team_reset, "process_inventory", lambda: [
        {"ProcessId": 100, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 200, "ParentProcessId": 1, "Name": "powershell.exe"}])
    seat = close_proof_seat(app.detail)
    seat["close_expected"] = team_reset.capture_close_decision(app, seat, "empty-shell")
    app.detail["status"] = {"state": "busy"}
    original = app._run
    def run(*args, **kwargs):
        if args[:2] == ("keep", "t9") and args[-1] == "--on":
            app.calls.append(args)
            raise failure
        return original(*args, **kwargs)
    app._run = run
    result = team_reset.close_seat(app, seat, "restart")
    assert "keep restoration failed" in result and "keep --on raised" in result
    assert app.calls == [("keep", "t9", "--off"), ("keep", "t9", "--on")]
    assert not [call for call in app.calls if call and call[0] == "kill"]


def test_pod_one_seats_are_judged_by_the_folder_the_launcher_was_given(monkeypatch, tmp_path):
    main, other = tmp_path / "main", tmp_path / "todo-rpg"
    main.mkdir(), other.mkdir()
    seats = {"sol1": {"kind": "codex"}, "opencode1": {"kind": "opencode", "pod": "1"}, "sol2": {"kind": "codex"}}
    members = {role: {"role": role, "status": "idle", "cwd": str(main)} for role in seats}
    monkeypatch.setattr(team_reset, "PROJECT", main)
    monkeypatch.setattr(team_reset, "POD1_PROJECT", main)
    assert set(team_reset.plan(members, seats).values()) == {"clear"}
    monkeypatch.setattr(team_reset, "POD1_PROJECT", other)
    assert team_reset.plan(members, seats) == {"sol1": "busy", "opencode1": "busy", "sol2": "clear"}
    assert members["sol1"]["wrong_folder"] == str(other.resolve())
