"""Resolve the subject of a single bound, open turn from its exact input texts."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

TOPIC = re.compile(r"\b[PFQ]-[1-9]\d{0,6}\b", re.IGNORECASE | re.ASCII)


@dataclass(frozen=True)
class Envelope:
    root: Path
    text: str
    created: datetime
    updated: datetime
    refs: frozenset[str]
    brief: tuple[str, Path | None, str | None, str | None] | None


def current_task(start: datetime, as_of: datetime, inputs: dict[str, datetime],
                 messages: list[Envelope]) -> Envelope | None:
    """Return one subject or Unknown. A receipt can follow pickup but cannot come from the future."""
    chosen = None
    for text, at in inputs.items():
        if not start <= at <= as_of:
            return None
        candidates = [m for m in messages if m.text == text and m.updated <= as_of]
        if len(candidates) != 1:
            return None
        message = candidates[0]
        if message.created > min(at, message.updated) or len(message.refs) != 1:
            return None
        if message.brief and message.brief[0] not in message.refs:
            return None
        if chosen and (chosen.root != message.root or chosen.refs != message.refs):
            return None
        if not chosen or (message.brief and not chosen.brief):
            chosen = message
    return chosen
