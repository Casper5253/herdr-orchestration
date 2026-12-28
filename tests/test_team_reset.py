import importlib.util
import json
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
    (seat("devin1"), "restart"),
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
