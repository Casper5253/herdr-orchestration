from __future__ import annotations

import dataclasses
import datetime as dt
import json
import ntpath
import os
import re
from pathlib import Path

from hx import paths, vocabulary

# --- shared delivery-aware Report contract (Q-2014) --------------------------
#
# One strict shape for the brief `Report:` metadata line, shared by the hx say
# owner validation (interactive delivery) and the admission preflight (one-off
# delivery). The owner token is the whole payload: anything after the owner
# means the line is not metadata and is treated as a command instead.
REPORT_LINE_RE = re.compile(
    r"^\s*Report\s*:\s*([`\"']?)(hx\s+say\s+)?([A-Za-z0-9_-]+)\1\s*$",
    re.IGNORECASE | re.MULTILINE,
)

DELIVERY_INTERACTIVE = "interactive"
DELIVERY_ONE_OFF = "one-off"


@dataclasses.dataclass(frozen=True)
class ReportLine:
    """A strict brief `Report:` metadata line naming the expected report owner.

    Interpretation depends on the delivery mode: an interactive worker runs
    `hx say <owner>` itself, while a one-off worker cannot run hx say at all —
    for one-off delivery the line is accepted as metadata only and the worker
    reports through its final message/stdout.
    """

    owner: str
    uses_command: bool  # the line carries the `hx say` transport prefix


def parse_report_line(line: str) -> ReportLine | None:
    """Parse one line as a strict Report metadata line, or return None.

    Quotes around the command/owner portion must be matched delimiters;
    mismatched or one-sided quoting fails closed and is not metadata.
    """
    match = REPORT_LINE_RE.match(line)
    if match is None:
        return None
    return ReportLine(owner=match.group(3), uses_command=bool(match.group(2)))


_FENCE_MARKER_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _indent_columns(line: str) -> int:
    """Leading indentation width in columns, Markdown tab stops of four.

    A tab advances to the next multiple of four columns, so mixed space/tab
    indentation is measured the way Markdown sees it; any line reaching four
    or more columns is indented code.
    """
    columns = 0
    for char in line:
        if char == " ":
            columns += 1
        elif char == "\t":
            columns = (columns // 4 + 1) * 4
        else:
            break
    return columns


@dataclasses.dataclass(frozen=True)
class LineClass:
    """Shared physical-line classification for validation and normalization.

    Fence rules: a marker line is up-to-three-space indented backticks or
    tildes, three or more. A closer must use the opener's character, be at
    least the opener's length, and carry no trailing non-whitespace content.
    Anything indented as code is never a marker. Ambiguity never turns
    fenced content into active metadata.
    """

    text: str
    in_fence: bool      # fence content line (not a marker line)
    fence_marker: bool  # valid opener or closer line
    indented: bool      # indented-code shape


def classify_lines(lines: list[str]) -> list[LineClass]:
    """Classify physical lines once so validation and normalization agree."""
    classes: list[LineClass] = []
    fence_char = ""
    fence_len = 0
    in_fence = False
    for line in lines:
        indented = _indent_columns(line) >= 4
        content = in_fence
        marker = False
        match = _FENCE_MARKER_RE.match(line)
        if match and not indented:
            chars = match.group(1)
            if not in_fence:
                marker = True
                in_fence = True
                fence_char = chars[0]
                fence_len = len(chars)
            elif (
                chars[0] == fence_char
                and len(chars) >= fence_len
                and not line[match.end():].strip()
            ):
                marker = True
                in_fence = False
        classes.append(LineClass(line, content and not marker, marker, indented))
    return classes


def normalize_report_metadata(text: str) -> str:
    """Rewrite active canonical Report metadata lines to owner-only form.

    One-off workers cannot run hx say, so an accepted `Report: hx say <owner>`
    metadata line is delivered as `Report: <owner>` — stdout/final-message
    metadata naming the same owner. Only physical lines classified as active
    (outside fences, not markers, not indented code) are metadata; everything
    else is preserved byte-for-byte, so arbitrary work commands are never
    sanitized away.
    """
    lines = text.split("\n")
    classes = classify_lines(lines)
    out: list[str] = []
    for cls in classes:
        line = cls.text
        if not cls.in_fence and not cls.fence_marker and not cls.indented:
            parsed = parse_report_line(line)
            if parsed is not None and parsed.uses_command:
                lead = line[: len(line) - len(line.lstrip())]
                out.append(f"{lead}Report: {parsed.owner}")
                continue
        out.append(line)
    return "\n".join(out)


def scan_report_lines(text: str) -> list[ReportLine]:
    """All active Report metadata lines in a text, in order of appearance.

    Only physical lines outside fences and indented code count — a fenced or
    code example is never an owner declaration.
    """
    lines = text.splitlines()
    classes = classify_lines(lines)
    owners: list[ReportLine] = []
    for cls in classes:
        if cls.in_fence or cls.fence_marker or cls.indented:
            continue
        parsed = parse_report_line(cls.text)
        if parsed is not None:
            owners.append(parsed)
    return owners


_REPORT_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+Report[ \t]*$", re.IGNORECASE)
_REPORT_HEADING_OWNER_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)?(?:[-*][ \t]+)?"
    r"[`\"']?(?:hx[ \t]+say[ \t]+)?([A-Za-z0-9_-]+)"
    r"(?:[ \t]+(?:'[^'\r\n]*'|\"[^\"\r\n]*\"))?[`\"']?[ \t]*$"
)


def scan_report_heading_owners(text: str) -> list[str]:
    """Owners declared in `# Report` heading form, active physical lines only.

    The heading line, the optional single blank line and the owner line must
    all be active: a fenced or code-indented heading or owner line is an
    example, never a declaration.
    """
    lines = text.splitlines()
    classes = classify_lines(lines)
    owners: list[str] = []
    for index, cls in enumerate(classes):
        if cls.in_fence or cls.fence_marker or cls.indented:
            continue
        if not _REPORT_HEADING_RE.match(cls.text):
            continue
        target_index = index + 1
        if target_index < len(classes) and not classes[target_index].text.strip():
            target_index += 1
        if target_index >= len(classes):
            continue
        target = classes[target_index]
        if target.in_fence or target.fence_marker or target.indented:
            continue
        match = _REPORT_HEADING_OWNER_RE.match(target.text)
        if match is not None:
            owners.append(match.group(1))
    return owners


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
_PROJECT_LINE = re.compile(r"^\s*Project\s*:\s*(?P<value>\S.*?)\s*$", re.IGNORECASE)
_ARTIFACT_SEGMENT = re.compile(r"(?:^|[\\/])\.artifacts(?:[\\/]|$)", re.IGNORECASE)
_ARTIFACT_TEXT = re.compile(r"\.artifacts(?:[\\/]|$)", re.IGNORECASE)
_QUOTED_ARTIFACT = re.compile(
    r"""(?P<quote>[`'"])(?P<body>[^\r\n`'"]*?\.artifacts[^\r\n`'"]*?)(?P=quote)""",
    re.IGNORECASE,
)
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
TERMS_CUTOVER = dt.datetime(2026, 12, 26, 16, 0, tzinfo=dt.timezone.utc).timestamp()
PROJECT_CHECK_CUTOVER = dt.datetime(2026, 12, 30, 9, 0, tzinfo=dt.timezone.utc).timestamp()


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


def _pointer_start(message: str, start: int) -> int:
    left = start
    while left > 0 and message[left - 1] not in _DELIMITERS:
        left -= 1
    return left


def _pointer_token(message: str, start: int, end: int) -> str:
    left = _pointer_start(message, start)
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


_COORDINATION_PREFIX = re.compile(
    r"(?i)\s*(?:\[team\s+from\s+[\w-]+\]\s*)?(?:[\w-]+:\s*)?"
    r"(?:the\s+)?(?:[\w-]+\s+)?brief\s+(?:is|lives)\s+at\s*[`'\"<]?\s*"
)
_COORDINATION_SUFFIX = re.compile(
    r"(?i)[`'\">]?\s*(?:;\s*(?:its report line(?: and jotarium item)?\s+"
    r"(?:names [\w-]+|is not yours yet|belong to the [\w-]+ handoff, not to you yet)"
    r"|hold dispatch until the claim lands))?\.?\s*"
)


def _coordination_mention(message: str) -> bool:
    # Only a single, declarative location with optional ownership or deferral
    # information is exempt. Unknown wording retains normal brief validation.
    matches = list(_BRIEF_MARKER.finditer(message))
    if len(matches) != 1:
        return False
    match = matches[0]
    token = _pointer_token(message, match.start(), match.end())
    left = _pointer_start(message, match.start())
    return bool(_COORDINATION_PREFIX.fullmatch(message[:left])
                and _COORDINATION_SUFFIX.fullmatch(message[left + len(token):]))


def has_dispatch_pointer(message: str) -> bool:
    return bool(_BRIEF_MARKER.search(message)) and not _coordination_mention(message)


def dispatch_paths(message: str, directory: Path | None = None) -> list[Path]:
    if _coordination_mention(message):
        return []
    return pointer_paths(message, directory)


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


def terms_required(path: Path) -> bool:
    try:
        return path.stat().st_mtime > TERMS_CUTOVER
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
        f"Create a child item for this round with explicit `kind: subtask`: "
        f"if {subject} is a top-level item, create the child under {subject} — a task can hold "
        f"a child only when the child kind is explicitly subtask. "
        f"A subtask cannot hold children (Jotarium "
        f"returns invalidParent), so when {subject} is itself a subtask the new item is a "
        f"sibling: it must go under that subtask's parent, the owning task. "
        f"Then add Jotarium: Q-<new> to {name}."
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


def _normal_path(value: str | Path) -> str:
    return os.path.normcase(str(Path(os.path.expanduser(str(value))).resolve()))


def _same_or_under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath((path, root)) == root
    except (OSError, ValueError):
        return False


def _absolute_tokens(line: str) -> list[str]:
    tokens = []
    for raw in line.split():
        token = raw.strip("`'\"<>()[]{}").rstrip(".,;:")
        drive_path = len(token) > 2 and token[1] == ":" and token[2] in "/\\"
        if drive_path or os.path.isabs(token) or token.startswith(("~/", "~\\")):
            tokens.append(token)
    return tokens


def scan_project_declarations(text: str) -> list[str]:
    """Active ``Project:`` declarations, ignoring fenced and indented examples."""
    lines = text.splitlines()
    declarations: list[str] = []
    for cls in classify_lines(lines):
        if cls.in_fence or cls.fence_marker or cls.indented:
            continue
        match = _PROJECT_LINE.match(cls.text)
        if match is not None:
            value = match.group("value").strip()
            if len(value) >= 2 and value[0] in "`'\"" and value[-1] == value[0]:
                value = value[1:-1]
            declarations.append(value)
    return declarations


def project_check_required(path: Path) -> bool:
    try:
        return path.stat().st_mtime > PROJECT_CHECK_CUTOVER
    except OSError as exc:
        raise BriefError(f"cannot stat brief {path}: {exc}") from exc


def _explicit_write_roots(text: str) -> list[str]:
    lines = text.splitlines()
    roots: list[str] = []
    blast = next((line for line in lines if "blast radius" in line.lower()), "")
    words = blast.split()
    for index, word in enumerate(words[:-1]):
        if word.lower() == "worktree":
            roots.extend(_absolute_tokens(words[index + 1]))
            break
    for line in lines:
        if line.strip().lower().startswith(("work in ", "use ")):
            roots.extend(_absolute_tokens(line))
    return roots


def write_scope_roots(path: Path, text: str) -> list[str]:
    """Folders the brief asks its worker to write; the brief's own repo when none is named."""
    roots = _explicit_write_roots(text) or scan_project_declarations(text)
    unique = list(dict.fromkeys(_normal_path(root) for root in roots))
    return unique or [_normal_path(path.parent.parent.parent)]


def _clean_path_token(raw: str) -> str:
    token = raw.strip(" \t\r\n`'\"<>()[]{}")
    token = token.rstrip(".,;:!?)]}")
    return token.rstrip("`'\"")


def _evidence_path_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    masked = list(text)
    for quoted in _QUOTED_ARTIFACT.finditer(text):
        token = quoted.group("body").strip()
        path_start = token.startswith((".", "/", "\\", "~")) or _WINDOWS_ABS.match(token) is not None
        if token and path_start and _ARTIFACT_SEGMENT.search(token):
            tokens.append(token)
            for index in range(quoted.start(), quoted.end()):
                masked[index] = " "
    unquoted = "".join(masked)
    for match in _ARTIFACT_TEXT.finditer(unquoted):
        start = match.start()
        if (start and unquoted[start - 1] not in "/\\"
                and unquoted[start - 1] not in _DELIMITERS and not unquoted[start - 1].isspace()):
            continue
        left = start
        while left > 0 and unquoted[left - 1] not in _DELIMITERS and not unquoted[left - 1].isspace():
            left -= 1
        right = match.end()
        while right < len(unquoted) and unquoted[right] not in _DELIMITERS and not unquoted[right].isspace():
            right += 1
        token = _clean_path_token(unquoted[left:right])
        if token and _ARTIFACT_SEGMENT.search(token):
            tokens.append(token)
    progress = declared_progress_path(text)
    if progress is not None and progress not in tokens:
        tokens.append(progress)
    return list(dict.fromkeys(tokens))


def _windows_absolute(value: str) -> bool:
    return _WINDOWS_ABS.match(value) is not None


def _canonical_windows(value: str) -> str:
    return ntpath.normcase(ntpath.normpath(value.replace("/", "\\")))


def _project_root(value: str) -> tuple[dict[str, object] | None, str | None]:
    raw = _clean_path_token(value)
    if not raw:
        return None, "empty"
    expanded = os.path.expanduser(raw)
    if _windows_absolute(expanded):
        if os.name == "nt":
            try:
                resolved_windows = Path(expanded).resolve()
            except (OSError, RuntimeError, ValueError) as exc:
                return None, f"invalid: {exc}"
            if not resolved_windows.is_dir():
                return None, "missing or not a directory"
            expanded = str(resolved_windows)
        canonical = _canonical_windows(expanded)
        return {"kind": "windows", "canonical": canonical, "display": expanded}, None
    if not os.path.isabs(expanded):
        return None, "relative"
    try:
        resolved = Path(expanded).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"invalid: {exc}"
    if not resolved.is_dir():
        return None, "missing or not a directory"
    return {"kind": "posix", "canonical": os.path.normcase(str(resolved)), "display": str(resolved), "path": resolved}, None


def _single_project_root(text: str) -> tuple[dict[str, object] | None, str | None, str | None]:
    declarations = scan_project_declarations(text)
    source = "Project line"
    if not declarations:
        declarations = list(dict.fromkeys(_explicit_write_roots(text)))
        source = "write-root declaration"
    if not declarations:
        return None, None, "missing"
    if len(declarations) != 1 and source == "write-root declaration":
        normalized = list(dict.fromkeys(_normal_path(root) for root in declarations))
        containers = [
            root for root in normalized
            if all(_same_or_under(other, root) for other in normalized)
        ]
        if len(containers) == 1:
            declarations = containers
    if len(declarations) != 1:
        return None, source, f"ambiguous: {len(declarations)} declarations"
    root, problem = _project_root(declarations[0])
    if problem is not None:
        label = "intended root" if source == "write-root declaration" else "project root"
        return None, source, f"{label} {declarations[0]!r} is {problem}"
    return root, source, None


def _resolve_evidence_path(token: str, project: dict[str, object]) -> tuple[str | None, str | None]:
    raw = os.path.expanduser(_clean_path_token(token))
    if not raw:
        return None, "empty path"
    if raw.startswith("~"):
        return None, "the home directory could not be expanded"
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw):
        return None, "URL-like evidence locations are not local paths"
    if "$" in raw or "%" in raw or "*" in raw or "?" in raw:
        return None, "it contains an unexpanded variable or wildcard"
    kind = str(project["kind"])
    try:
        if _windows_absolute(raw):
            if kind != "windows":
                return None, "a Windows absolute path cannot be compared with this POSIX project root"
            if os.name == "nt":
                return str(Path(raw).resolve()), None
            return _canonical_windows(raw), None
        if os.path.isabs(raw):
            if kind == "windows":
                return None, "a POSIX absolute path cannot be compared with this Windows project root"
            resolved = Path(raw.replace("\\", "/")).resolve()
            return str(resolved), None
        if kind == "windows":
            joined = ntpath.join(str(project["canonical"]), raw.replace("/", "\\"))
            if os.name == "nt":
                return str(Path(joined).resolve()), None
            return _canonical_windows(joined), None
        project_path = project.get("path")
        if not isinstance(project_path, Path):
            return None, "project root is not a native filesystem path"
        resolved = (project_path / Path(raw.replace("\\", "/"))).resolve()
        return str(resolved), None
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"invalid path: {exc}"


def _inside_project_artifacts(resolved: str, project: dict[str, object]) -> bool:
    if str(project["kind"]) == "windows":
        root = str(project["canonical"])
        candidate = _canonical_windows(resolved)
        try:
            relative = ntpath.relpath(candidate, root)
        except ValueError:
            return False
        if relative in ("", ".") or relative == ".." or relative.startswith("..\\") or ntpath.isabs(relative):
            return False
        first = re.split(r"[\\/]", relative, maxsplit=1)[0]
        return first.casefold() == ".artifacts"
    root = project.get("path")
    if not isinstance(root, Path):
        return False
    candidate = Path(resolved)
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return False
    return bool(relative.parts) and relative.parts[0].casefold() == ".artifacts"


def project_folder_errors(path: Path, text: str) -> list[str]:
    """Evidence-folder errors for a brief, or an empty list.

    A new work brief names exactly one absolute project checkout. A relative
    Progress/report/evidence path is meaningful only against that checkout, and
    artifact evidence must resolve under its own ``.artifacts`` folder;
    ambiguity is a refusal, never a guess.
    """
    tokens = _evidence_path_tokens(text)
    root, source, declaration_problem = _single_project_root(text)
    if declaration_problem is not None or root is None:
        if declaration_problem == "missing" and not project_check_required(path):
            return []
        if declaration_problem == "missing":
            used = f" uses evidence path {tokens[0]} but" if tokens else ""
            return [
                f"Brief {path}{used} names no clear Project line. "
                "To fix it, add `Project: <absolute project checkout>` so Progress, report and evidence paths resolve in the intended project."
            ]
        return [
            f"Brief {path} has an invalid project declaration from its {source}: {declaration_problem}. "
            "To fix it, use exactly one `Project: <absolute existing project checkout>` line."
        ]
    artifact_root = str(root["canonical"]) + ("\\.artifacts" if root["kind"] == "windows" else "/.artifacts")
    errors: list[str] = []
    for token in tokens:
        resolved, problem = _resolve_evidence_path(token, root)
        if problem is not None or resolved is None:
            errors.append(
                f"Brief {path} evidence path {token} is ambiguous: {problem}. "
                "To fix it, use a relative path or a native absolute path inside the declared project."
            )
        elif not _inside_project_artifacts(resolved, root):
            errors.append(
                f"Brief {path} evidence path {token} resolves to {resolved}, outside the declared project artifacts folder {artifact_root}. "
                "To fix it, correct the path or the Project line before dispatch."
            )
    return errors


def write_scope_error(path: Path, text: str, receiver: dict | None) -> str | None:
    """Why this receiver cannot write the brief's declared scope, or None.

    The boundary comes from the receiving pane: Codex panes are user-profile
    scoped, while OpenCode and Devin panes are cwd scoped. Unknown kinds and
    panes with unreadable cwd stay unjudged rather than blocking communication.
    """
    if receiver is None:
        return None
    kind = str(receiver.get("kind") or "").lower()
    if kind not in {"codex", "opencode", "devin"}:
        return None
    cwd_raw = receiver.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw.strip():
        return None
    try:
        cwd = _normal_path(cwd_raw)
    except (OSError, RuntimeError, ValueError) as exc:
        worker = str(receiver.get("role") or receiver.get("name") or kind)
        return (
            f"Brief {path} receiver {worker} write scope cwd is invalid: {exc}. "
            "To fix it, use a pane with a readable working directory."
        )
    writable = [_normal_path(Path.home())]
    capability = "Codex panes can write anywhere in the user profile"
    if kind in {"opencode", "devin"}:
        writable = [cwd]
        capability = f"{kind} panes can write only inside their cwd"
    elif not _same_or_under(cwd, writable[0]):
        writable.append(cwd)
    try:
        roots = write_scope_roots(path, text)
    except (OSError, RuntimeError, ValueError) as exc:
        return (
            f"Brief {path} write scope is invalid: {exc}. "
            "To fix it, correct the paths that name write roots."
        )
    for root in roots:
        if any(_same_or_under(root, allowed) for allowed in writable):
            continue
        worker = str(receiver.get("role") or receiver.get("name") or kind)
        return (
            f"Brief {path} write scope {root} is outside receiver {worker} write scope "
            f"{', '.join(writable)}: {capability}. "
            f"To fix it, send to a pane in that repo, or hx ocrun --cwd {root}."
        )
    return None


def _canonical_existing_dir(value: object) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, "missing"
    try:
        expanded = os.path.expanduser(value.strip())
        if not Path(expanded).is_absolute():
            return None, "relative"
        canonical = _normal_path(expanded)
        is_dir = Path(canonical).is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"invalid: {exc}"
    if not is_dir:
        return None, "missing or not a directory"
    return canonical, None


def _single_intended_root(roots: list[str]) -> str | None:
    if len(roots) == 1:
        return roots[0]
    containers = [
        root for root in roots
        if all(_same_or_under(other, root) for other in roots)
    ]
    return containers[0] if len(containers) == 1 else None


def local_builder_root_error(path: Path, text: str, receiver: dict | None) -> str | None:
    """Why a local builder's bound root cannot take this brief, or None.

    A builder seat is bound to exactly one existing directory. Unlike the
    broader write-scope guard, containment is not enough: a parent cwd or a
    retained prior worktree would let one builder session cross task roots.
    """
    worker = "unknown"
    cwd = None
    if isinstance(receiver, dict):
        worker = str(receiver.get("role") or receiver.get("name") or receiver.get("kind") or "unknown")
        cwd = receiver.get("cwd")
    try:
        roots = write_scope_roots(path, text)
    except (OSError, RuntimeError, ValueError) as exc:
        return (
            f"Brief {path} intended root is invalid for local builder {worker}: {exc}. "
            "To fix it, correct the brief root before assigning it."
        )
    intended_raw = _single_intended_root(roots)
    if intended_raw is None:
        return (
            f"Brief {path} names {len(roots)} write roots; a local builder assignment needs "
            "exactly one intended root. To fix it, narrow the brief to the task worktree."
        )
    intended, intended_problem = _canonical_existing_dir(intended_raw)
    if intended_problem is not None or intended is None:
        return (
            f"Brief {path} intended root {intended_raw} is {intended_problem} for local builder {worker}. "
            "To fix it, create the intended root or correct the brief before assigning it."
        )
    bound, bound_problem = _canonical_existing_dir(cwd)
    if bound_problem is not None or bound is None:
        return (
            f"Brief {path} cannot use local builder {worker}: its bound root is {bound_problem}. "
            "To fix it, start a builder in the intended root and retry; the assignment was refused "
            "before write or dispatch."
        )
    if intended != bound:
        return (
            f"Brief {path} intended root {intended} does not match local builder {worker} bound root {bound}. "
            "To fix it, use a builder bound to the intended root; the assignment was refused before "
            "write or dispatch."
        )
    return None


def validate_message(
    message: str,
    directory: Path | None = None,
    *,
    receiver: dict | None = None,
    model_lookup=None,
    notes_out: list[str] | None = None,
) -> None:
    pointers = dispatch_paths(message, directory)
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
        errors.extend(project_folder_errors(path, text))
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
        if terms_required(path):
            terms_error = vocabulary.terms_error(path, text)
            if terms_error is not None:
                errors.append(terms_error)
        scope_error = write_scope_error(path, text, receiver)
        if scope_error is not None:
            errors.append(scope_error)
        if receiver is not None and receiver.get("local_builder"):
            builder_error = local_builder_root_error(path, text, receiver)
            if builder_error is not None:
                errors.append(builder_error)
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
