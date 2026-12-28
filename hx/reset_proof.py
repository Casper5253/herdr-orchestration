"""Shared provider reset commands and composer/fresh-screen proof."""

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


def _last_prompt_empty(screen: str, kind: str) -> bool:
    """Reduced-screen proof that the bottom prompt row is empty."""
    lines = screen.splitlines()
    rows = _prompt_rows(screen, kind)
    if not rows:
        return False
    index, text = rows[-1]
    return bool(text) and _empty_text(text, kind) and not any(
        line.strip() for line in lines[index + 1:])


def _minimal_prompt_empty(after: str, rows: list[tuple[int, str]], kind: str) -> bool:
    """Accept the reduced fresh fixture shape only when the prompt is the sole content."""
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


def _opencode_busy(screen: str) -> bool:
    return "esc interrupt" in screen or host._composer_working(screen, "opencode")


def _opencode_conversation(screen: str) -> bool:
    """A finished turn stays on screen: not fresh, but its composer can be empty."""
    return "▣" in screen or bool(re.search(r"^\s*▌\s+\S", screen, re.MULTILINE))


def _opencode_composer_empty(screen: str) -> bool:
    if _opencode_busy(screen):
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


def _opencode_empty_prompt(screen: str) -> bool:
    return bool(
        not _opencode_conversation(screen)
        and len(OPENCODE_PLACEHOLDER.findall(screen)) == 1
        and _opencode_composer_empty(screen)
    )


def has_empty_composer(screen, kind) -> bool:
    """Positive evidence that the current composer holds no draft.

    This is preflight evidence only: an active conversation may still need a
    reset. It is deliberately weaker than fresh-screen proof, but never treats
    uncertain or nonempty composer text as empty.
    """
    screen = str(screen or "")
    if kind == "opencode":
        return _opencode_composer_empty(screen)
    if kind in PROMPT:
        staged = host._composer_text(screen, kind, allow_full_devin=True)
        if staged is not None:
            return _empty_text(staged, kind)
        if kind == "codex" and host._CODEX_SCROLL_HINT.search(screen):
            return False
        return _last_prompt_empty(screen, kind)
    return False


def is_fresh_screen(screen, kind):
    """Positive evidence of the provider's fresh empty prompt, never merely the word Ask."""
    screen = str(screen or "")
    if kind == "opencode":
        return _opencode_empty_prompt(screen)
    if kind in PROMPT:
        return _bannered_empty_prompt(screen, kind)
    return False
