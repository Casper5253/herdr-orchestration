"""Shared provider reset commands and fresh-screen proof."""

CLEAR_COMMANDS = {"codex": "/clear", "devin": "/clear", "opencode": "/new", "claude": "/clear"}
BANNER = {"codex": ">_ OpenAI Codex (v", "devin": "Started new session"}
PROMPT = {"codex": "›", "devin": "❭"}


def is_fresh_screen(screen, kind):
    """The screen after the newest start banner holds one empty prompt and no conversation."""
    if kind == "opencode":
        return "Ask anything" in screen and "▣" not in screen
    _, found, after = screen.rpartition(BANNER.get(kind, "\0"))
    prompts = [line for line in after.splitlines() if line.lstrip().startswith(PROMPT.get(kind, "\0"))]
    return bool(found) and len(prompts) == 1 and " Ask " in prompts[0]
