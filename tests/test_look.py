from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from hx import host
from hx import look


def member(**changes):
    data = dict(
        name="dev-codex", team="dev", role="codex", kind="codex", status="working",
        cwd="repo", address="t11", session_id="s1", session_reason="test",
        focused=False, turn=4, created_ms=100,
    )
    data.update(changes)
    return host.Member(**data)


def screen(lines):
    return "\n".join(lines)


SAMPLE_FOOTER = [
    "  GPT-6.2 medium · repo · Example task",
    "  ← for agents · ? for shortcuts                     ⚠ 1 warning · f2 to view",
]
SAMPLE_REPORT = [
    "  Q-100 report 12345678",
    "  STATUS: done. WHY: sample complete.",
    "  Delivery refused every seat.",
    "  Worked for 1m 20s",
]
LIVE_SOLORCH_PLAIN = screen([
    *SAMPLE_REPORT,
    '› <hc from="t1 dev-sol2">Idle hand-off 11111111111111111111111111111111 (cloud finish) from',
    "  dev-cloud2 to dev-sol2 still has no observed new turn after 60 seconds. Inspect the existing",
    "  hand-off. The original report was not resent.</hc>",
    "",
    *SAMPLE_FOOTER,
])
LIVE_SOL1_PLAIN = screen([*SAMPLE_REPORT, "› Ask Codex to do anything", "", *SAMPLE_FOOTER])
LIVE_ASTRA_PLAIN = screen([
    "  Worked for 2m 5s",
    "  Saved the sample.",
    "› Ask Codex to do anything",
    "",
    *SAMPLE_FOOTER,
])

LIVE_OPENCODE_PLAIN = (
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '                                                                                                                     ▄\n'
    '                                                                                    █▀▀█ █▀▀█ █▀▀█ █▀▀▄ █▀▀▀ █▀▀█ █▀▀█ █▀▀█\n'
    '                                                                                    █  █ █  █ █▀▀▀ █  █ █    █  █ █  █ █▀▀▀\n'
    '                                                                                    ▀▀▀▀ █▀▀▀ ▀▀▀▀ ▀▀▀▀ ▀▀▀▀ ▀▀▀▀ ▀▀▀▀ ▀▀▀▀\n'
    '\n'
    '                                                                                          /update to install v1.19.6\n'
    '\n'
    '                                                                  ┃\n'
    '                                                                  ┃  Ask anything… "Fix broken tests"\n'
    '                                                                  ┃\n'
    '                                                                  ┃  Build · DeepSeek V4.1 Flash 1214 OpenCode Go\n'
    '                                                                  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\n'
    '                                                                                                                  tab agents  ctrl+p commands\n'
    '\n'
    '\n'
    '\n'
    '                                                                       ● Tip Run /compact to summarize long sessions near context limits\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '\n'
    '  ~\\Documents\\Projects\\herdr-orchestration:main  ⊙ 1 MCP /status                                                                                                                                       1.19.5\n'
)


LIVE_SOL1_SAID_ONCE = screen([
    '  <hc from="t1 dev-example">[team report from dev-example]',
    "  STATUS: done. WHY: sample complete. Read C:",
    "  \\example\\notice.json.</hc>",
    "› Ask Codex to do anything",
    "",
    *SAMPLE_FOOTER,
])


def test_question_on_line_41_survives_the_cap(tmp_path):
    lines = [f"ordinary {i}" for i in range(1, 46)]
    lines[40] = "Permission question: allow once or deny?"
    out = look.render(member(), screen(lines), reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    assert "Permission question: allow once or deny?" in out
    assert "older new lines cut" in out
    assert "hc read t11" in out


def test_repeated_error_is_said_once_when_still_present(tmp_path):
    text = screen(["build starts", "ERROR: composer write failed", "working"])
    first = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    second = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "ERROR: composer write failed" in first
    assert "ERROR: composer write failed" not in second


def test_spinner_or_clock_only_change_collapses_to_first_line(tmp_path):
    before = screen(["result ready", "⠋ working 12:01"])
    after = screen(["result ready", "⠙ working 12:02"])
    look.render(member(), before, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(), after, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 2))
    assert out.splitlines() == ["dev-codex working turn 4, 2m since last change"]


def test_two_readers_do_not_share_memory(tmp_path):
    text = screen(["first output", "second output"])
    one = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    two = look.render(member(), text, reader="dev-sol2", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    assert "first output" in one and "first output" in two
    again = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    other = look.render(member(), text, reader="dev-sol2", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "first output" not in again
    assert "first output" not in other


def test_new_session_shows_everything_once(tmp_path):
    text = screen(["same important output"])
    look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(session_id="s2"), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "same important output" in out


def test_turn_change_shows_everything_once(tmp_path):
    text = screen(["same important output"])
    look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(turn=5), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "same important output" in out


def test_stuck_input_box_repeats_and_report_is_said_once(tmp_path):
    text = screen([
        "older output",
        "[team report from dev-cloud1] STATUS: done. WHY: finished",
        "› fix the stuck composer",
        "gpt-5.2-codex high · 91% context left",
    ])
    first = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    second = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "[team report from dev-cloud1] STATUS: done. WHY: finished" in first
    assert "[team report from dev-cloud1] STATUS: done. WHY: finished" not in second
    for out in (first, second):
        assert "Input box: › fix the stuck composer" in out


def test_state_is_whole_json_per_reader_and_seat(tmp_path):
    look.render(member(), screen(["one"]), reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["reader"] == "dev-sol1"
    assert data["seat"] == "dev-codex"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith((".tmp", ".part"))]


def test_unknown_screen_is_shown_whole(tmp_path):
    text = screen(["unclassified text", "no footer", "no composer"])
    look.render(member(kind="unknown"), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(kind="unknown"), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "unclassified text" in out and "no footer" in out and "no composer" in out


def test_cli_look_reads_without_sending_or_pressing(tmp_path, monkeypatch, capsys):
    calls = []

    class FakeHost:
        def own(self):
            return member(name="dev-sol1", role="sol1")

        def info(self, name):
            assert name == "dev-codex"
            calls.append(("info", name))
            return member()

        def read(self, name, lines):
            calls.append(("read", name, lines))
            return host.ReadText("fresh output", complete=True, how="test")

        def send(self, *args):
            raise AssertionError("look must never send")

        def press(self, *args):
            raise AssertionError("look must never press")

    monkeypatch.setattr(host, "detect", lambda: FakeHost())
    monkeypatch.setattr(look, "default_state_dir", lambda: tmp_path)
    from hx import __main__ as cli
    assert cli.main(["look", "dev-codex"]) == 0
    out = capsys.readouterr().out
    assert "fresh output" in out
    assert calls == [("info", "dev-codex"), ("read", "dev-codex", look.LOOK_LINES)]


def test_unknown_screen_is_not_capped_or_filtered(tmp_path):
    lines = [f"plain row {i}" for i in range(1, 60)]
    text = screen(lines)
    out = look.render(member(kind="unknown"), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    assert "plain row 1" in out and "plain row 59" in out
    assert "older new lines cut" not in out


def test_new_error_counts_as_a_visible_change(tmp_path):
    look.render(member(), screen(["steady output"]), reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(), screen(["steady output", "ERROR: new failure"]), reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 5))
    assert out.startswith("dev-codex working turn 4, 0m since last change")
    assert "ERROR: new failure" in out


def test_codex_permission_question_is_complete_and_repeated(tmp_path):
    text = screen([
        "  Would you like to run the following command?",
        "",
        "  Environment: local",
        "",
        "  Reason: tool requires approval by",
        "  policy",
        "",
        "  $ hc send --help",
        "",
        "› 1. Yes, proceed (y)",
        "  2. No, and tell Codex what to do differently (esc)",
        "",
        "  Press enter to confirm or esc to cancel",
    ])
    first = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    second = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    for out in (first, second):
        for needed in ("Would you like to run the following command?", "requires approval by", "$ hc send --help", "1. Yes, proceed (y)", "Press enter to confirm or esc to cancel"):
            assert needed in out


def test_incomplete_screen_is_shown_whole(tmp_path):
    text = screen(["partial row %d" % i for i in range(1, 50)])
    out = look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12), complete=False)
    assert "partial row 1" in out and "partial row 49" in out
    assert "older new lines cut" not in out


def test_status_change_is_a_visible_change_without_repeating_lines(tmp_path):
    text = screen(["steady output"])
    look.render(member(), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(status="idle"), text, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 4))
    assert out.splitlines() == ["dev-codex idle turn 4, 0m since last change"]


def test_live_first_looks_fit_plain_screen_budget(tmp_path):
    for text in (LIVE_SOLORCH_PLAIN, LIVE_SOL1_PLAIN, LIVE_ASTRA_PLAIN, LIVE_OPENCODE_PLAIN):
        kind = "opencode" if text is LIVE_OPENCODE_PLAIN else "codex"
        out = look.render(member(kind=kind), text, reader="dev-lead", state_dir=tmp_path / (str(kind) + str(len(text))), now=dt.datetime(2026, 12, 30, 12))
        header = out.splitlines()[0]
        assert len(out) <= len(text) + len(header) + 1


def test_live_second_look_is_one_line_when_nothing_waits(tmp_path):
    for index, text in enumerate((LIVE_SOL1_PLAIN, LIVE_ASTRA_PLAIN, LIVE_OPENCODE_PLAIN)):
        kind = "opencode" if text is LIVE_OPENCODE_PLAIN else "codex"
        state = tmp_path / str(index)
        first = look.render(member(kind=kind), text, reader="dev-lead", state_dir=state, now=dt.datetime(2026, 12, 30, 12))
        second = look.render(member(kind=kind), text, reader="dev-lead", state_dir=state, now=dt.datetime(2026, 12, 30, 12, 1))
        assert len(first.splitlines()[0]) > 0
        assert second.splitlines() == [first.splitlines()[0].replace(", 0m since", ", 1m since")]


def test_live_typed_input_repeats_but_old_reports_do_not(tmp_path):
    first = look.render(member(), LIVE_SOLORCH_PLAIN, reader="dev-lead", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    second = look.render(member(), LIVE_SOLORCH_PLAIN, reader="dev-lead", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    waiting = "Idle hand-off 11111111111111111111111111111111"
    assert waiting in first
    assert waiting in second
    assert "Q-100 report 12345678" not in second
    assert "STATUS: done" not in second
    assert "refused every seat" not in second


def test_look_reads_visible_screen_before_asking_for_history(tmp_path, monkeypatch, capsys):
    calls = []

    class FakeHost:
        def own(self):
            return member(name="dev-sol1", role="sol1")

        def info(self, name):
            return member()

        def read(self, name, lines):
            calls.append(lines)
            return host.ReadText("steady output", complete=True, how="test")

    monkeypatch.setattr(host, "detect", lambda: FakeHost())
    monkeypatch.setattr(look, "default_state_dir", lambda: tmp_path)
    from hx import __main__ as cli
    assert cli.main(["look", "dev-codex"]) == 0
    assert calls == [0]


def test_unjoined_screen_asks_for_history_once_and_uses_it(tmp_path, monkeypatch, capsys):
    first_screen = "old visible line\nready"
    second_screen = "fresh bottom line\ndone"
    deep_screen = "ancient history\n" + first_screen + "\nintermediate report\n" + second_screen
    calls = []
    reads = {"first": True}

    class FakeHost:
        def own(self):
            return member(name="dev-sol1", role="sol1")

        def info(self, name):
            return member()

        def read(self, name, lines):
            calls.append(lines)
            if reads["first"]:
                reads["first"] = False
                return host.ReadText(first_screen, complete=True, how="test")
            if lines == 200:
                return host.ReadText(deep_screen, complete=True, how="test")
            return host.ReadText(second_screen, complete=True, how="test")

    monkeypatch.setattr(host, "detect", lambda: FakeHost())
    monkeypatch.setattr(look, "default_state_dir", lambda: tmp_path)
    from hx import __main__ as cli
    assert cli.main(["look", "dev-codex"]) == 0
    capsys.readouterr()
    assert cli.main(["look", "dev-codex"]) == 0
    out = capsys.readouterr().out
    assert calls == [0, 0, 200]
    assert "intermediate report" in out
    assert "lines may be missing" not in out


def test_unjoined_history_says_lines_may_be_missing(tmp_path):
    state = tmp_path
    look.render(member(), screen(["old only"]), reader="dev-sol1", state_dir=state, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(), screen(["entirely new"]), reader="dev-sol1", state_dir=state, now=dt.datetime(2026, 12, 30, 12, 1), lines_may_be_missing=True)
    assert "lines may be missing" in out


def test_live_report_lines_are_said_once_not_at_every_look(tmp_path):
    first = look.render(member(), LIVE_SOL1_SAID_ONCE, reader="dev-lead", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    second = look.render(member(), LIVE_SOL1_SAID_ONCE, reader="dev-lead", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "STATUS: done" in first
    assert "STATUS: done" not in second


def test_same_error_text_is_shown_again_as_a_new_line(tmp_path):
    before = screen(["build starts", "ERROR: composer write failed", "working"])
    after = screen(["build starts", "ERROR: composer write failed", "working", "ERROR: composer write failed"])
    look.render(member(), before, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    out = look.render(member(), after, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    assert "ERROR: composer write failed" in out


def test_error_before_the_join_is_still_said_once(tmp_path):
    partial = screen(["latest tail"])
    deep = screen(["older context", "ERROR: missed while the window was partial", "latest tail", "new output"])
    look.render(member(), partial, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12))
    first = look.render(member(), deep, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 1))
    second = look.render(member(), deep, reader="dev-sol1", state_dir=tmp_path, now=dt.datetime(2026, 12, 30, 12, 2))
    assert "ERROR: missed while the window was partial" in first
    assert "new output" in first
    assert "ERROR: missed while the window was partial" not in second
