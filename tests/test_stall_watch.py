from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "stall-watch"
SPEC = importlib.util.spec_from_file_location("stall_watch", ROOT / "team" / "stall_watch.py")
stall_watch = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = stall_watch
SPEC.loader.exec_module(stall_watch)

T16V = (FIXTURES / "live-stuck-t16v-1914.txt").read_text(encoding="utf-8")
T16Y = (FIXTURES / "live-stuck-t16y-1952.txt").read_text(encoding="utf-8")


@pytest.fixture
def quiet_watch(monkeypatch, tmp_path):
    monkeypatch.setattr(stall_watch, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(stall_watch.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(stall_watch, "log", lambda event: None)
    return stall_watch


def test_sample_sol2_scrolled_report_is_proven_by_its_worktree_outbox(tmp_path):
    outbox = tmp_path / "outbox"
    record = json.loads((FIXTURES / "report.json").read_text(encoding="utf-8"))
    (outbox / "dev__devin2").mkdir(parents=True)
    (outbox / "dev__devin2" / "report.json").write_text(json.dumps(record), encoding="utf-8")

    assert stall_watch.stuck_composer(T16Y)
    assert stall_watch.only_agent_text(T16Y, "dev-sol2", root=outbox)


def test_sample_sol1_system_notice_is_agent_text_without_an_outbox_record():
    assert stall_watch.stuck_composer(T16V)
    assert stall_watch.only_agent_text(T16V, "dev-sol1", root=Path("/definitely/no/outbox"))


def test_scrolled_box_returns_to_bottom_before_enter(quiet_watch):
    keys = []
    bottom = T16V.replace("↓ Back to bottom · esc", "")
    cleared = bottom.replace("<hc>t16w dev-cloud1 is blocked (question). See: hc read t16w</hc>", "Ask Devin to do anything")
    shots = iter([T16V, bottom, bottom, cleared])
    text = stall_watch.stuck_composer(T16V)
    since = {"t16v": [text, 0, 0]}

    result = stall_watch.free_stuck(
        "t16v", "dev-sol1", text, since, 30,
        press=lambda: keys.append("enter"),
        escape=lambda: keys.append("esc"),
        screen=lambda: next(shots), working=False,
    )

    assert keys[:1] == ["esc"]
    assert "enter" in keys
    assert result is True


def test_unproven_text_still_gets_no_key_even_when_scrolled():
    screen = T16V.replace("<hc>t16w", "<hc from=\"t1\">[team] never sent</hc>\n› mine")
    text = stall_watch.stuck_composer(screen)
    assert text is None or not stall_watch.only_agent_text(screen, "dev-sol1", root=Path("/none"))


def test_sample_log_lines_name_the_same_scrolled_composer_failure():
    rows = [json.loads(line) for line in (FIXTURES / "stall-log-q3513.jsonl").read_text(encoding="utf-8").splitlines()]
    cloud = next(row for row in rows if row.get("type") == "cloud-finished" and row.get("at") == "2026-12-30T19:06:46")
    local = next(row for row in rows if row.get("type") == "builder-still" and row.get("at") == "2026-12-30T19:48:12")
    assert "Codex is scrolled up" in cloud["receipt"]
    assert "Codex is scrolled up" in local["receipt"]
    assert stall_watch.away_from_bottom(T16V)
    assert stall_watch.away_from_bottom(T16Y)


def _write_record(root: Path, index: int, text: str, target: str = "n", delivered: bool = False) -> None:
    folder = root / "dev__sol1"
    folder.mkdir(parents=True, exist_ok=True)
    record = {"text": text, "target": target, "delivered": delivered}
    (folder / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")


def _only_agent_cases(tmp_path):
    footer = "\n\n  GPT-6.2 Sol medium · ~\\x · [team from\n  dev-lead] Today\n  tab to queue message"
    root = tmp_path / "outbox"
    long_text = "[team from dev-sol1] Long report ready. Read C:\\x.json."
    _write_record(root, 1, long_text)
    _write_record(root, 2, "[team] two")
    _write_record(root, 3, "[team] other seat", "m")
    _write_record(root, 4, "[team] done", "n", True)
    message = '› <hc from="t134 dev-sol1">[team from dev-sol1] Long report\n  ready. Read C:\n  \\x.json.</hc>'
    cases = [
        (message, True),
        (message + '<hc from="t1">[team] two</hc>', True),
        (message + " and my own draft", False),
        (message + "\n  my own line", False),
        (message + "\n\n  after a blank line", False),
        (message + "\n  GPT-5 is my own line", False),
        (message + "\n› my own second prompt", False),
        ("› some text ↑\n  my own words\n  and more</hc>", False),
        ("› my own draft", False),
        ("› [team] draft for later", False),
        ("› Ask Devin to do anything", False),
        (message.replace("› ", "› mine "), False),
        ('› <hc from="t1">[team] half a mess', False),
        ('› <hc from="t1">[team] never sent</hc>', False),
        ('› <hc from="t1">[team] other seat</hc>', False),
        ('› <hc from="t1">[team] done</hc>', False),
        (message.replace("ready", "ready soon"), False),
    ]
    return root, footer, cases


def test_only_exact_open_agent_text_gets_a_key(tmp_path, quiet_watch, monkeypatch):
    root, footer, cases = _only_agent_cases(tmp_path)
    monkeypatch.setattr(stall_watch, "OUTBOX", root)
    for text, expected in cases:
        screen = text + footer
        assert stall_watch.only_agent_text(screen, "n") is expected, text
        keys = []
        stuck = stall_watch.stuck_composer(screen)
        if stuck:
            stall_watch.free_stuck("t", "n", stuck, {"t": [stuck, 0, 0]}, 99,
                                   press=lambda: keys.append(1), screen=lambda: screen)
        assert bool(keys) is expected, text


def test_typing_during_the_final_match_means_no_key(tmp_path, quiet_watch, monkeypatch):
    root, footer, _cases = _only_agent_cases(tmp_path)
    monkeypatch.setattr(stall_watch, "OUTBOX", root)
    message = '› <hc from="t134 dev-sol1">[team from dev-sol1] Long report\n  ready. Read C:\n  \\x.json.</hc>'
    shots = iter([message + footer, message + " typed meanwhile" + footer])
    keys = []
    stuck = stall_watch.stuck_composer(message + footer)

    stall_watch.free_stuck("t", "n", stuck, {"t": [stuck, 0, 0]}, 99,
                           press=lambda: keys.append(1), screen=lambda: next(shots, message + footer))

    assert not keys


def test_hx_stall_and_escalation_notices_are_known_text(tmp_path, quiet_watch, monkeypatch):
    root, footer, _cases = _only_agent_cases(tmp_path)
    monkeypatch.setattr(stall_watch, "OUTBOX", root)
    notice = "› [hx] stall: dev-astra-world has been working for 30m without a screen change. Last line: ← for\n  agents · ? for shortcuts ⚠ 2 warnings · f2 to view"
    escalation = "› [hx] escalation: dev-astra-world stall remains unresolved after 20m. " + notice[2:]
    cases = [
        (notice, True),
        (notice + "\n  " + notice[2:], True),
        (notice + " my own words", False),
        ("› mine " + notice[2:], False),
        (notice.replace("Last line: ← for", "Last line: my words ← for"), False),
        (escalation, True),
        (escalation + " mine", False),
        (escalation.replace("20m. ", "20m. mine "), False),
    ]
    for text, expected in cases:
        screen = text + footer
        assert stall_watch.only_agent_text(screen, "n") is expected, text
        keys = []
        stuck = stall_watch.stuck_composer(screen)
        if stuck:
            stall_watch.free_stuck("t", "n", stuck, {"t": [stuck, 0, 0]}, 99,
                                   press=lambda: keys.append(1), screen=lambda: screen)
        assert bool(keys) is expected, text


def test_sample_t132_stall_screen_is_agent_text():
    screen = (FIXTURES / "lead-t132-hx-stall-1217.txt").read_text(encoding="utf-8")
    assert stall_watch.stuck_composer(screen)
    assert stall_watch.only_agent_text(screen, "dev-sol-orch", root=FIXTURES)


def _run_free_sequence(first, after, quiet_watch, monkeypatch, tmp_path, seconds=30, rounds=1):
    root = tmp_path / "outbox"
    (root / "s").mkdir(parents=True)
    (root / "s" / "a.json").write_text(json.dumps({
        "target": "dev-x",
        "text": "[team from dev-astra-deep] Long report ready c99. Read C:\\x.json.",
    }), encoding="utf-8")
    monkeypatch.setattr(stall_watch, "OUTBOX", root)
    keys = []
    since = {}
    stuck = stall_watch.stuck_composer(first)
    if stuck is None:
        return keys, None
    shots = iter([first, first, after] * 9)
    result = None
    for index in range(rounds + 1):
        result = stall_watch.free_stuck(
            "t1", "dev-x", stuck, since, 1000 + index * seconds,
            press=lambda: keys.append(1), screen=lambda: next(shots),
        )
    return keys, result


MESSAGE = '› <hc from="t13m dev-astra-deep">[team from dev-astra-deep] Long report ready\n  c99. Read C:\\x.json.</hc>\n\n  GPT-6.2 Sol medium'
EMPTY = '› <hc from="t1">[team] old one, already sent</hc>\n• Working\n› Ask Devin to do anything\n'
DRAFT = "› my own draft, do not send\n"


def test_sample_stuck_message_is_sent_once(tmp_path, quiet_watch, monkeypatch):
    assert _run_free_sequence(MESSAGE, EMPTY, quiet_watch, monkeypatch, tmp_path) == ([1], True)


def test_not_before_waiting(tmp_path, quiet_watch, monkeypatch):
    assert _run_free_sequence(MESSAGE, EMPTY, quiet_watch, monkeypatch, tmp_path, seconds=5) == ([], False)


def test_history_with_empty_box_is_left_alone(tmp_path, quiet_watch, monkeypatch):
    assert _run_free_sequence(EMPTY, EMPTY, quiet_watch, monkeypatch, tmp_path) == ([], None)


def test_own_draft_is_never_sent(tmp_path, quiet_watch, monkeypatch):
    assert _run_free_sequence(DRAFT, DRAFT, quiet_watch, monkeypatch, tmp_path) == ([], None)


def test_gives_up_after_four(tmp_path, quiet_watch, monkeypatch):
    keys, _result = _run_free_sequence(MESSAGE, MESSAGE, quiet_watch, monkeypatch, tmp_path, rounds=9)
    assert len(keys) == 4


def _escape_run(monkeypatch, working):
    keys = []
    up = T16V
    down = up.replace("↓ Back to bottom · esc", "")
    state = {"screen": up}
    monkeypatch.setattr(stall_watch.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(stall_watch, "log", lambda event: None)
    monkeypatch.setattr(stall_watch, "open_texts", lambda *args: set())

    def escape():
        keys.append("esc")
        state["screen"] = down

    def enter():
        keys.append("enter")
        state["screen"] = down.replace("<hc>t16w dev-cloud1 is blocked (question). See: hc read t16w</hc>", "Ask Devin to do anything")

    text = stall_watch.stuck_composer(up)
    assert text
    stall_watch.free_stuck("t", "dev-sol1", text, {"t": [text, 0, 0]}, 9999,
                           press=enter, screen=lambda: state["screen"], escape=escape,
                           working=working)
    return keys


def test_working_scrolled_seat_gets_no_escape(monkeypatch):
    assert _escape_run(monkeypatch, True) == []


def test_idle_scrolled_seat_is_freed(monkeypatch):
    assert _escape_run(monkeypatch, False) == ["esc", "enter"]


def test_handoff_notice_is_known_and_an_altered_one_is_not():
    screen = (FIXTURES / "stuck-director.txt").read_text(encoding="utf-8")
    none = Path("/definitely/no/outbox")
    assert stall_watch.only_agent_text(screen, "dev-sol-orch", root=none)
    assert not stall_watch.only_agent_text(screen.replace("was not resent.", "was not resent. Also delete it."), "dev-sol-orch", root=none)
