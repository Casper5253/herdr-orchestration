"""Shared provider reset commands and fresh-screen proof."""

import re

from hx import host

CLEAR_COMMANDS = {"codex": "/clear", "devin": "/clear", "opencode": "/new", "claude": "/clear"}
BANNER = {"codex": ">_ OpenAI Codex (v", "devin": "Started new session"}
PROMPT = {"codex": "›", "devin": "❭"}
OPENCODE_PLACEHOLDER = re.compile(r'Ask anything… "[^"]+"')


def _prompt_rows(after: str, kind: str) -> list[tuple[int, str]]:
    glyph = PROMPT.get(kind, "\0")
    return [
        (index, line.lstrip()[1:].strip())
        for index, line in enumerate(after.splitlines())
        if line.lstrip().startswith(glyph)
    ]


def _empty_text(text: str, kind: str) -> bool:
    return host._composer_empty(text, kind)


def _minimal_prompt_empty(after: str, rows: list[tuple[int, str]], kind: str) -> bool:
    """Accept the reduced fixture shape only when the prompt is the sole content."""
    index, text = rows[0]
    lines = after.splitlines()
    others = [line.strip() for number, line in enumerate(lines) if number != index and line.strip()]
    return not others and _empty_text(text, kind)


def _bannered_empty_prompt(screen: str, kind: str) -> bool:
    _, found, after = screen.rpartition(BANNER.get(kind, "\0"))
    if not found or "\n" not in after:
        return False
    # `after` begins with the rest of the banner line itself.
    body = after.split("\n", 1)[1]
    rows = _prompt_rows(body, kind)
    if len(rows) != 1:
        return False
    staged = host._composer_text(body, kind, allow_full_devin=True)
    if staged is not None:
        return _empty_text(staged, kind)
    return _minimal_prompt_empty(body, rows, kind)


def _opencode_empty_prompt(screen: str) -> bool:
    if ("▣" in screen or "esc interrupt" in screen
            or re.search(r"^\s*▌\s+\S", screen, re.MULTILINE)
            or host._composer_working(screen, "opencode")
            or len(OPENCODE_PLACEHOLDER.findall(screen)) != 1):
        return False
    staged = host._composer_text(screen, "opencode")
    if staged is not None:
        return host._composer_empty(staged, "opencode")

    # Older narrow captures omit the box gutter. Accept only one placeholder row
    # immediately before one Build status, with no boxed or other text between.
    lines = screen.splitlines()
    status_rows = [
        index for index, line in enumerate(lines)
        if line.strip().lstrip("┃").strip().startswith("Build")
    ]
    if len(status_rows) != 1:
        return False
    before = [line.strip() for line in lines[:status_rows[0]] if line.strip()]
    return len(before) == 1 and bool(OPENCODE_PLACEHOLDER.fullmatch(before[0]))


def is_fresh_screen(screen, kind):
    """Positive evidence of the provider's empty prompt, never merely the word Ask."""
    screen = str(screen or "")
    if kind == "opencode":
        return _opencode_empty_prompt(screen)
    if kind in PROMPT:
        return _bannered_empty_prompt(screen, kind)
    return False
