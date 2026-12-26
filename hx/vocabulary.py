"""Creative briefs name the design words they lean on (F-37).

The words live in the shared game-vocabulary skill: SKILL.md lists them, and
references/*.md explains them. A brief for a game, picture, story or world
says `Terms: <three or more of those words>`, or `Terms: none, <reason>`.
"""
from __future__ import annotations

import re
from pathlib import Path

VOCABULARY = Path.home() / ".agents" / "skills" / "game-vocabulary"
MINIMUM = 3

# The projects whose result a person plays, looks at or reads as a story. Only the
# title counts: other briefs mention these names as folders or examples.
_CREATIVE = re.compile(r"(?im)^#\s.*\b(kintsugi|chill-game|fencewalk|sarriss|living[_ ]world|lego)\b")
_LOADS = re.compile(r"(?im)^\s*Load the .*\bgame-vocabulary\b")
_TERMS = re.compile(r"(?im)^\s*Terms\s*:\s*(\S.*)$")
_NONE = re.compile(r"(?i)^none\s*[,;.:-]\s*\w+")


def _clean(word: str) -> str:
    word = re.sub(r"\([^)]*\)", " ", word.lower())
    return re.sub(r"[^a-z0-9+]+", " ", word).strip()


def words(directory: Path = VOCABULARY) -> dict[str, str]:
    """Every known word, with the page that holds it."""
    known: dict[str, str] = {}
    skill = directory / "SKILL.md"
    if skill.is_file():
        body = skill.read_text(encoding="utf-8")
        for section in re.split(r"(?m)^## ", body)[1:]:
            title, _, text = section.partition("\n")
            if title.strip().lower().startswith("how to use"):
                continue
            for entry in text.replace("\n", " ").split(";"):
                for name in re.sub(r"\([^)]*\)", " ", entry).split(" / "):
                    if _clean(name):
                        known.setdefault(_clean(name), "SKILL.md")
    for page in sorted((directory / "references").glob("*.md")):
        for name in re.findall(r"(?m)^### (.+)$", page.read_text(encoding="utf-8")):
            for part in name.split(" / "):
                if _clean(part):
                    known[_clean(part)] = f"references/{page.name}"
    return known


def is_creative(text: str) -> bool:
    return bool(_LOADS.search(text) or _CREATIVE.search(text))


def terms_error(path: Path, text: str, directory: Path = VOCABULARY) -> str | None:
    if not is_creative(text):
        return None
    pages = f"{(directory / 'references').as_posix()}/"
    fix = (
        f"To fix it, add `Terms: <{MINIMUM} or more words from {pages}>` and turn each into a check, "
        "or `Terms: none, <reason>` when nobody will play, see or read the result."
    )
    line = _TERMS.search(text)
    if line is None:
        return f"Brief {path} is creative work but names no Terms line. {fix}"
    value = line.group(1).strip()
    if _NONE.match(value):
        return None
    known = words(directory)
    if not known:
        return None  # no vocabulary on this machine: nothing to hold the brief against
    given = [_clean(part) for part in re.split(r"[,;.]", value) if _clean(part)]
    found = [g for g in given if g in known or any(f" {k} " in f" {g} " for k in known)]
    if len(found) >= MINIMUM:
        return None
    unknown = ", ".join(g for g in given if g not in found) or "none given"
    return f"Brief {path} names {len(found)} known design words (not on any page: {unknown}). {fix}"
