"""Shared synthetic screen metadata for host test doubles."""

from hx import host


def screen_text(text: str, complete: bool | None = True) -> host.ReadText:
    if isinstance(text, host.ReadText) or hasattr(text, "complete"):
        return text
    return host.ReadText(text, complete=complete, how="screen")
