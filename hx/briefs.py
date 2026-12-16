from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from hx import paths

_BRIEFS_SEGMENT = re.compile(r"(?i)\.hx[\\/]briefs")
_BRIEF_MARKER = re.compile(
    r"(?i)[\\/]?\.hx[\\/]briefs(?:[\\/][^\s`'\"<>()\[\]{}]+|[^\s`'\"<>()\[\]{}\\/]*\.md)"
)
_WINDOWS_ABS = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")
_DELIMITERS = frozenset(" \t\r\n`'\"<>()[]{}")
_JOTARIUM_LINE = re.compile(r"(?im)Jotarium\s*:\s*(?P<line>[^\r\n]+)")
_OUTSIDE_CHECK_LINE = re.compile(r"(?im)^\s*Outside\s+check\s*:\s*\S")
_INVARIANTS_LINE = re.compile(r"(?im)^\s*Invariants\s*:\s*\S")
_BLAST_RADIUS_LINE = re.compile(r"(?im)^\s*Blast\s+radius\s*:\s*\S")
_GOLDEN_FIRST_LINE = re.compile(r"(?im)^\s*Golden\s+first\s*:\s*\S")
_LONG_RUN_LINE = re.compile(r"(?im)^\s*Long\s+run\s*:\s*\S")
_PROGRESS_LINE = re.compile(r"(?im)^\s*Progress\s*:\s*(?P<value>[^\r\n]+)")
_ARM_LINE = re.compile(r"(?im)^[ \t]*Arm[ \t]*:[ \t]*(?P<value>[^\r\n]*?)[ \t]*$")
_REFACTORING_PLAYBOOK = re.compile(r"(?i)\bRefactoring\s+playbook\b")
_REF = re.compile(r"\b([PFQ]-\d+)\b", re.IGNORECASE)
_INLINE_BACKTICK = re.compile(r"`([^`\n]+)`")
_FENCED_BACKTICK = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_NPM_RUN = re.compile(
    r"\bnpm\s+(?:run|run-script)\s+((?:--?\S+\s+)*)([A-Za-z0-9:_][A-Za-z0-9:_-]*)"
)
_NPM_BARE = re.compile(r"\bnpm\s+([A-Za-z][A-Za-z0-9:_-]*)")
_SCRIPT_ALIASES = {"t": "test", "tst": "test"}
_SCRIPTLESS_NPM = frozenset(
    {
        "access",
        "adduser",
        "audit",
        "bugs",
        "cache",
        "ci",
        "completion",
        "config",
        "dedupe",
        "deprecate",
        "diff",
        "dist-tag",
        "docs",
        "doctor",
        "edit",
        "exec",
        "explain",
        "explore",
        "find-dupes",
        "fund",
        "get",
        "help",
        "help-search",
        "hook",
        "init",
        "install",
        "install-ci-test",
        "install-test",
        "link",
        "login",
        "logout",
        "ls",
        "org",
        "outdated",
        "owner",
        "pack",
        "ping",
        "pkg",
        "prefix",
        "profile",
        "prune",
        "publish",
        "query",
        "rebuild",
        "repo",
        "root",
        "search",
        "set",
        "shrinkwrap",
        "star",
        "stars",
        "team",
        "token",
        "uninstall",
        "unpublish",
        "update",
        "version",
        "view",
        "whoami",
        "i",
        "in",
        "ins",
        "inst",
        "insta",
        "instal",
        "isnt",
        "isnta",
        "isntal",
        "isntall",
        "remove",
        "rm",
        "r",
        "un",
        "unlink",
        "list",
        "la",
        "ll",
        "info",
        "show",
        "v",
        "up",
        "upgrade",
    }
)
OUTSIDE_CHECK_CUTOVER = dt.datetime(2026, 11, 30, 5, 30, tzinfo=dt.timezone.utc).timestamp()
BRIEF_LINES_CUTOVER = dt.datetime(2026, 12, 5, 10, 6, tzinfo=dt.timezone.utc).timestamp()


class BriefError(ValueError):
    """A brief pointer that cannot satisfy the one-item-per-brief rule."""


def briefs_dir() -> Path:
    return paths.hx_dir() / "briefs"


def _is_abs_path(raw: str) -> bool:
    return Path(raw).is_absolute() or _WINDOWS_ABS.match(raw) is not None


def _briefs_folder_for(raw: str, directory: Path) -> Path:
    match = _BRIEFS_SEGMENT.search(raw)
    if match is not None:
        prefix = raw[: match.end()]
        if _is_abs_path(prefix):
            folder = Path(prefix)
            if folder.is_dir():
                return folder
        else:
            folder = (directory.parent.parent / Path(prefix.replace("\\", "/"))).resolve()
            if folder.is_dir():
                return folder
    return directory


def _newest_briefs(folder: Path, limit: int = 3) -> str:
    if not folder.is_dir():
        return "none"
    entries: list[tuple[float, str]] = []
    try:
        for entry in folder.glob("*.md"):
            if entry.suffix.lower() != ".md" or not entry.is_file():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            entries.append((mtime, entry.name))
    except OSError:
        return "none"
    if not entries:
        return "none"
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return ", ".join(name for _, name in entries[:limit])


def _resolved_pointer(raw: str, directory: Path) -> Path:
    if _is_abs_path(raw):
        native = Path(raw)
        candidates = [native] if native.is_absolute() else []
    else:
        rel = Path(raw.replace("\\", "/"))
        candidates = [directory.parent.parent / rel]
        if rel.parent.name.lower() == "briefs" and rel.parent.parent.name.lower() == ".hx":
            candidates.append(directory / rel.name)
    for candidate in candidates:
        resolved = candidate.resolve()
        if (
            resolved.parent.name.lower() != "briefs"
            or resolved.parent.parent.name.lower() != ".hx"
        ):
            continue
        if resolved.suffix.lower() != ".md":
            continue
        if resolved.is_file():
            return resolved
    newest = _newest_briefs(_briefs_folder_for(raw, directory))
    raise BriefError(
        f"brief file not found: {raw}. "
        f"To fix it, check the path; the newest briefs are: {newest}"
    )


def _pointer_token(message: str, start: int, end: int) -> str:
    left = start
    while left > 0 and message[left - 1] not in _DELIMITERS:
        left -= 1
    return message[left:end].strip().rstrip(".,;:!?)]}")


def pointer_paths(message: str, directory: Path | None = None) -> list[Path]:
    base = (directory or briefs_dir()).resolve()
    found: list[Path] = []
    for match in _BRIEF_MARKER.finditer(message):
        raw = _pointer_token(message, match.start(), match.end())
        if not raw or raw.endswith(("/", "\\")):
            continue
        path = _resolved_pointer(raw, base)
        if path not in found:
            found.append(path)
    return found


def _brief_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise BriefError(f"cannot read brief {path}: {exc}") from exc


def _refs_from_text(text: str) -> list[str]:
    match = _JOTARIUM_LINE.search(text)
    if match is None:
        return []
    line = re.split(r"\.(?:\s|$)", match.group("line").strip(), maxsplit=1)[0]
    return [ref.upper() for ref in _REF.findall(line)]


def refs_for(path: Path) -> list[str]:
    return _refs_from_text(_brief_text(path))


def outside_check_required(path: Path) -> bool:
    try:
        return path.stat().st_mtime > OUTSIDE_CHECK_CUTOVER
    except OSError as exc:
        raise BriefError(f"cannot stat brief {path}: {exc}") from exc


def brief_lines_required(path: Path) -> bool:
    try:
        return path.stat().st_mtime > BRIEF_LINES_CUTOVER
    except OSError as exc:
        raise BriefError(f"cannot stat brief {path}: {exc}") from exc


def long_run(text: str) -> bool:
    """Whether the text declares itself a long run (a ``Long run:`` line)."""
    return _LONG_RUN_LINE.search(text) is not None


def declared_progress_path(text: str) -> str | None:
    """The PROGRESS.md path named on the first ``Progress:`` line, or None."""
    match = _PROGRESS_LINE.search(text)
    if match is None:
        return None
    for raw in re.split(r"[\s`'\"]+", match.group("value")):
        token = raw.rstrip(".,;:)")
        if token.lower().endswith("progress.md"):
            return token
    return None


def declared_arm(text: str) -> dict[str, str | None] | None:
    """The optional execution arm declared by a brief.

    Grammar: ``Arm: <worker>[ <model>]``. Worker matching is case-insensitive;
    the caller decides whether the worker and optional model fit the receiver.
    """
    matches = list(_ARM_LINE.finditer(text))
    if not matches:
        return None
    if len(matches) > 1:
        return {"error": "names more than one Arm line"}
    parts = matches[0].group("value").split()
    if len(parts) not in (1, 2):
        return {"error": "has an Arm line that is not `Arm: <worker>[ <model>]`"}
    return {"worker": parts[0], "model": parts[1] if len(parts) == 2 else None}


def _receiver_names(receiver: dict) -> set[str]:
    role = str(receiver.get("role") or "").lower()
    name = str(receiver.get("name") or "").lower()
    return {value for value in (role, name) if value}


def _same_model(expected: str, actual: str, kind: str) -> bool:
    if expected.strip().lower() == actual.strip().lower():
        return True
    if kind == "devin":
        def normalize(value: str) -> str:
            return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")

        return normalize(expected) == normalize(actual)
    return False


def _other_refs(directory: Path, current: Path) -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for path in sorted(directory.glob("*.md")):
        if path.resolve() == current:
            continue
        for ref in refs_for(path):
            used.setdefault(ref, []).append(path.name)
    return used


def _child_step(name: str, ref: str | None) -> str:
    subject = ref if ref else "the intended parent item"
    return (
        f"Create a child item for this round: if {subject} is a top-level item, create the child under {subject}. "
        f"A subtask cannot hold children (Jotarium "
        f"returns invalidParent), so when {subject} is a subtask the child must go "
        f"under that subtask's parent. Then add Jotarium: Q-<new> to {name}."
    )


def _package_scripts(path: Path) -> dict[str, str] | None:
    repo = path.parent.parent.parent
    package = repo / "package.json"
    if not package.is_file():
        return None
    try:
        data = json.loads(package.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return {}
    return {str(name): str(command) for name, command in scripts.items()}


def _backtick_segments(text: str) -> list[str]:
    return [*_INLINE_BACKTICK.findall(text), *_FENCED_BACKTICK.findall(text)]


def _npm_script_errors(path: Path, text: str) -> list[str]:
    scripts = _package_scripts(path)
    if scripts is None:
        return []
    missing: dict[str, str] = {}

    def note(name: str, command: str) -> None:
        if name not in scripts:
            missing.setdefault(name, command)

    for segment in _backtick_segments(text):
        for match in _NPM_RUN.finditer(segment):
            if "--if-present" in match.group(1):
                continue
            note(match.group(2), match.group(0))
        for match in _NPM_BARE.finditer(segment):
            name = match.group(1)
            if name in {"run", "run-script"}:
                continue
            name = _SCRIPT_ALIASES.get(name, name)
            if name in _SCRIPTLESS_NPM:
                continue
            note(name, match.group(0))
    if not missing:
        return []
    repo = path.parent.parent.parent
    hint = ", ".join(sorted(scripts)[:8]) or "none"
    return [
        f'Brief {path} runs npm run {name}, but {repo / "package.json"} has no "{name}" script. '
        f"To fix it, use one of: {hint}, or npx vitest run for tests."
        for name in sorted(missing)
    ]


def validate_message(
    message: str,
    directory: Path | None = None,
    *,
    receiver: dict | None = None,
    model_lookup=None,
    notes_out: list[str] | None = None,
) -> None:
    pointers = pointer_paths(message, directory)
    errors: list[str] = []
    notes = notes_out if notes_out is not None else []
    model_cache: dict[str, str | None] = {}

    def actual_model() -> str | None:
        if "value" not in model_cache:
            direct = receiver.get("model") if receiver else None
            if isinstance(direct, str) and direct.strip():
                model_cache["value"] = direct.strip()
            elif model_lookup is not None:
                model_cache["value"] = model_lookup()
            else:
                model_cache["value"] = None
        return model_cache["value"]

    for path in pointers:
        text = _brief_text(path)
        errors.extend(_npm_script_errors(path, text))
        if outside_check_required(path) and _OUTSIDE_CHECK_LINE.search(text) is None:
            errors.append(
                f"Brief {path} names no Outside check. "
                "To fix it, add `Outside check: <what outside the agents proves it>` to the Goal."
            )
        if brief_lines_required(path):
            if _INVARIANTS_LINE.search(text) is None:
                errors.append(
                    f"Brief {path} names no Invariants line. "
                    "To fix it, add `Invariants: <what must not change>` to the brief."
                )
            if _BLAST_RADIUS_LINE.search(text) is None:
                errors.append(
                    f"Brief {path} names no Blast radius line. "
                    "To fix it, add `Blast radius: <files or areas this may touch>` to the brief."
                )
            if long_run(text) and declared_progress_path(text) is None:
                errors.append(
                    f"Brief {path} declares a Long run but names no Progress line pointing at PROGRESS.md. "
                    "To fix it, add `Progress: <path to PROGRESS.md>` to the brief so a killed run leaves a resume point."
                )
            if _REFACTORING_PLAYBOOK.search(text) and _GOLDEN_FIRST_LINE.search(text) is None:
                errors.append(
                    f"Brief {path} names the Refactoring playbook but no Golden first line. "
                    "To fix it, add `Golden first: <commands that prove the current behaviour before the cut>` "
                    "to the brief."
                )
        arm = declared_arm(text)
        if arm is not None and receiver is not None:
            actual_worker = str(receiver.get("role") or receiver.get("name") or "unknown")
            if arm.get("error"):
                errors.append(
                    f"Brief {path} {arm['error']}. "
                    "To fix it, use exactly `Arm: <worker>` or `Arm: <worker> <model>`."
                )
            else:
                expected_worker = str(arm["worker"])
                if expected_worker.lower() not in _receiver_names(receiver):
                    errors.append(
                        f"Brief {path} Arm mismatch: expected worker {expected_worker}, "
                        f"actual receiver {actual_worker}. "
                        f"To fix it, send this brief to {expected_worker} or change the Arm line to {actual_worker}."
                    )
                elif arm.get("model"):
                    expected_model = str(arm["model"])
                    observed = actual_model()
                    if observed and not _same_model(expected_model, observed, str(receiver.get("kind") or "")):
                        errors.append(
                            f"Brief {path} Arm model mismatch: expected model {expected_model}, "
                            f"actual model {observed} on receiver {actual_worker}. "
                            f"To fix it, send this brief to a receiver running {expected_model} "
                            f"or change the Arm line to {observed}."
                        )
                    elif not observed:
                        notes.append(
                            f"Brief {path}: model was not checked for Arm {expected_worker} {expected_model} "
                            f"because the actual model for receiver {actual_worker} is unknown."
                        )
        refs = _refs_from_text(text)
        if not refs:
            errors.append(
                f"Brief {path} names no Jotarium item. "
                + _child_step(path.name, None)
            )
            continue
        used = _other_refs(path.parent, path)
        for ref in sorted(set(refs)):
            if ref in used:
                others = ", ".join(sorted(set(used[ref])))
                errors.append(
                    f"Brief {path} reuses Jotarium {ref}, already used by {others}. "
                    + _child_step(path.name, ref)
                )
    if errors:
        raise BriefError(
            " ".join(errors)
            + " Use --force only for a control message."
        )
