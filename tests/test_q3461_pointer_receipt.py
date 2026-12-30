"""Codex shows "\\." as ".", so a pointer with backslashes never matched its own receipt (Q-3461)."""
from pathlib import Path

from hx import host, say

SENDER = {"name": "dev-lead", "address": "t10n", "role": "lead"}


def _screen(text: str) -> str:
    shown = f'<hc from="t10n">{text}</hc>'.replace("\\.", ".")
    return f"\u203a {shown}\n\n\u2022 Working (2s \u2022 esc to interrupt)\n\n\u203a Ask Codex to do anything\n"


def test_a_pointer_is_recognised_after_codex_rendered_it(tmp_path):
    record = tmp_path / ".hx" / "outbox" / "dev__lead" / "b0cf62ed20244f349e3b7b62e72810d0.json"
    text = say._pointer_message("dev-lead", record, title="One short check")
    assert "\\" not in text and Path(text.split("Read ")[-1].rstrip(".")) == record.resolve()
    assert host._codex_own_inputs(_screen(text), text, SENDER) == 1


def test_the_old_backslash_pointer_is_the_fault():
    text = r"[team from dev-lead] Long report ready 1. Read C:\repo\.hx\outbox\dev__lead\1.json."
    assert host._codex_own_inputs(_screen(text), text, SENDER) == 0
