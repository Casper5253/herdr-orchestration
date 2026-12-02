"""hx.capability: per-worker admission profiles and the dispatch preflight.

One profile per worker kind ``hx ocrun`` can launch, built from the live
config where hx can read it, with the shipped template as fallback:

- ``devin``: two distinct surfaces. A one-off run uses the exact config
  ``hx.devin.one_off_config`` renders and ``prepare_run`` writes. The team
  pane profile unions the worker template with the live pane config
  ``<state>/<team>-devin/config.json`` when it is readable (its fallback is
  ``team/devin-pane.config.json``), because the pane's narrower ``hx`` deny
  list is the boundary a teammate actually gets.
- ``opencode``: ``permission.bash`` rules from
  ``team/opencode-trusted-dev.jsonc``, applied last-match-wins like OpenCode.
  ``ask`` counts as denied: headless and print-mode runs cannot answer.
- ``codex``: ``codex exec -p trusted-dev -s workspace-write`` has no command
  deny list; the boundary is filesystem. Writes are limited to the run cwd
  plus ``[sandbox_workspace_write].writable_roots`` from
  ``~/.codex/trusted-dev.config.toml``.

Deny-match semantics mirror the measured Devin behaviour
(docs/audit/devin.md): an ``Exec(<words>)`` rule denies a command segment
whose first word is the rule's first word and whose remaining tokens contain
the rest as a subsequence of literal words (``git -C . push`` matches
``Exec(git push)``; ``devin.exe`` does not match ``Exec(devin)``; ``claude``
as an argument of ``hx say`` does not match ``Exec(claude)``). Compound
commands are checked per ``&&``/``;``/``|`` segment.

The preflight scans only what a worker would execute: inline code spans in an
instruction position (line start, after ``:``/``;``, or after a verb like
``run``/``with``/``via``), fenced or indented code blocks, and explicit
"run X" phrases. Bare prose is never scanned: ``Herdr``, ``Devin`` and
``format`` are product names, not commands. Lines that prohibit or discuss
denials (``do not``, ``don't``, ``never``, ``no``, ``denied``…) skip path
scanning, and a denied command named in a prohibition's own sentence
suppresses that instruction alone: an unrelated "no X" phrase or a denial
disclosure in another sentence never cancels a real instruction on the
same line or elsewhere in the brief.

``--allow-preflight-risk`` overrides the refusal.
"""

from __future__ import annotations

from collections.abc import Iterator
import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any

from hx import devin as devin_mod
from hx import paths

WORKER_PROFILES: tuple[str, ...] = ("devin", "opencode", "codex")

OPENCODE_CONFIG = "team/opencode-trusted-dev.jsonc"
CODEX_PROFILE = ".codex/trusted-dev.config.toml"

EXEC_TOOL_NAMES = {"exec", "exec_command", "bash", "shell", "run_command", "local_shell_call"}

_WRITE_VERB_RE = re.compile(
    r"\b(write|writes|writing|edit|edits|editing|create|creates|creating|save|saves|"
    r"copy|copies|install|installs|move|moves|update|updates|modify|delete|deletes|"
    r"put|puts|mkdir|Set-Content|Out-File|Copy-Item|Move-Item|New-Item|tee|touch)\b",
    re.IGNORECASE,
)
_PATH_RE = re.compile(r"(?<![\w/.-])(?:[A-Za-z]:[\\/]|~[\\/]|\\\\)[^\s`\"'|<>*]*")
_TOKEN_SPLIT_RE = re.compile(r"[\s;&|]+")
_TOKEN_EDGE_CHARS = "`\"'#>*_():,[]{}"
_DEVIN_REJECTION_RE = re.compile(r"permission denied:\s*([A-Za-z_][\w-]*)\s*(.*)", re.DOTALL)


def _load_jsonc(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(devin_mod._strip_json_comments(path.read_text(encoding="utf-8")))
    except Exception:
        return None


def _exec_commands(config: dict[str, Any], section: str) -> list[str]:
    """Exec command prefixes in one permission section, in config order."""
    commands: list[str] = []
    for rule in ((config.get("permissions") or {}).get(section) or []):
        if not isinstance(rule, str):
            continue
        match = re.fullmatch(r"Exec\((.*)\)", rule.strip())
        if match:
            commands.append(match.group(1))
    return commands


def _seq_rules(config: dict[str, Any]) -> list[list[str]]:
    """Exec deny rules as word lists, in config order."""
    return [cmd.split() for cmd in _exec_commands(config, "deny")]


def _path_rules(config: dict[str, Any]) -> list[tuple[str, str]]:
    """Non-Exec deny rules as (tool, glob) pairs, lower-cased tool."""
    _, other = devin_mod.denied_prefixes(config)
    rules: list[tuple[str, str]] = []
    for rule in other:
        match = re.fullmatch(r"(Read|Write)\((.*)\)", rule.strip())
        if match:
            rules.append((match.group(1).lower(), match.group(2)))
    return rules


def _devin_configs(policy: dict[str, Any] | None) -> list[tuple[Path, dict[str, Any]]]:
    """Readable devin configs, primary first: the run template, then the live pane config.

    The pane name follows the team prefix (``dev-devin`` on the live team);
    the shipped pane template stands in when the live file is absent.
    """
    sources: list[Path] = []
    if policy is not None:
        sources.append(devin_mod.worker_config_template(policy))
    else:
        sources.append(devin_mod.worker_config_template({"devin": {}}))
    prefix = "dev-"
    try:
        from hx import usage as hx_usage

        if policy is not None:
            prefix = hx_usage.team_prefix(policy)
    except Exception:
        pass
    sources.append(devin_mod.state_dir() / f"{prefix}devin" / "config.json")
    sources.append(devin_mod.pane_config_template())

    found: list[tuple[Path, dict[str, Any]]] = []
    seen: set[str] = set()
    for path in sources:
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        config = _load_jsonc(path)
        if config is not None:
            found.append((path, config))
    return found


def _narrow_by_pane(worker_seq: list[list[str]], pane_seq: list[list[str]]) -> list[list[str]]:
    """Worker-wide denies the pane splits into per-subcommand denies.

    A pane rule that strictly extends a worker rule names the denied subset,
    so the rest of the family is allowed: the pane denies
    ``hx ocrun|compact|context|task|route`` where the worker denies ``hx``,
    which leaves ``hx say`` and ``hx checkpoint`` allowed for Devin.
    """
    out: list[list[str]] = []
    for words in worker_seq:
        extensions = [
            p for p in pane_seq if len(p) > len(words) and p[: len(words)] == words
        ]
        out.extend(extensions or [words])
    for words in pane_seq:
        if words not in out:
            out.append(words)
    return out


def _devin_config_profile(config: dict[str, Any], source: Path) -> dict[str, Any]:
    """The capability view of one exact Devin permission config."""
    seq = _seq_rules(config)
    for command in _exec_commands(config, "ask"):
        words = command.split()
        if words and words not in seq:
            seq.append(words)
    allow = ((config.get("permissions") or {}).get("allow") or [])
    return {
        "worker": "devin",
        "seq_rules": seq,
        "allow_seq_rules": [command.split() for command in _exec_commands(config, "allow")],
        "path_rules": _path_rules(config),
        "allowed_tools": list(allow),
        "denied_tools": devin_mod.denied_tools(config),
        "writes_outside_cwd": True,
        "writable_roots": [],
        "sources": [str(source)],
    }


def _devin_one_off_profile(policy: dict[str, Any] | None) -> dict[str, Any]:
    """The unprofiled one-off boundary, from the config the run itself receives."""
    effective = policy if policy is not None else {"devin": {}}
    source = devin_mod.worker_config_template(effective)
    try:
        config = devin_mod.one_off_config(effective)
    except Exception:
        config = {}
    return _devin_config_profile(config, source)


def _devin_profile(policy: dict[str, Any] | None) -> dict[str, Any]:
    configs = _devin_configs(policy)
    worker_seq: list[list[str]] = []
    pane_seq: list[list[str]] = []
    path_rules: list[tuple[str, str]] = []
    for path, config in configs:
        target = worker_seq if "worker" in path.name else pane_seq
        for words in _seq_rules(config):
            if words and words not in target:
                target.append(words)
        for rule in _path_rules(config):
            if rule not in path_rules:
                path_rules.append(rule)
    seq = _narrow_by_pane(worker_seq, pane_seq)
    config = configs[0][1] if configs else {}
    allow = ((config.get("permissions") or {}).get("allow") or [])
    denied_tools = devin_mod.denied_tools(config)
    return {
        "worker": "devin",
        "seq_rules": seq,
        "path_rules": path_rules,
        "allowed_tools": list(allow),
        "denied_tools": denied_tools,
        "writes_outside_cwd": True,
        "writable_roots": [],
        "sources": [str(path) for path, _ in configs],
    }


def _opencode_profile() -> dict[str, Any]:
    path = paths.package_root() / OPENCODE_CONFIG
    config = _load_jsonc(path)
    rules: list[tuple[str, str]] = []
    if config:
        for pattern, action in ((config.get("permission") or {}).get("bash") or {}).items():
            if isinstance(action, str):
                rules.append((pattern, action.lower()))
    denied = [pattern for pattern, action in rules if action != "allow"]
    return {
        "worker": "opencode",
        "seq_rules": [],
        "bash_rules": rules,
        "path_rules": [],
        "allowed_tools": None,
        "denied_tools": [],
        "denied_globs": denied,
        "writes_outside_cwd": True,
        "writable_roots": [],
        "sources": [str(path)] if config else [],
    }


def _codex_profile() -> dict[str, Any]:
    path = Path(os.path.expanduser("~")) / CODEX_PROFILE
    roots: list[str] = []
    source = None
    try:
        import tomllib

        data = tomllib.loads(path.read_text(encoding="utf-8"))
        roots = list((data.get("sandbox_workspace_write") or {}).get("writable_roots") or [])
        source = str(path)
    except Exception:
        pass
    return {
        "worker": "codex",
        "seq_rules": [],
        "bash_rules": [],
        "path_rules": [],
        "allowed_tools": None,
        "denied_tools": [],
        "writes_outside_cwd": False,
        "writable_roots": roots,
        "sources": [source] if source else [],
    }


def worker_profile(
    worker: str | None,
    policy: dict[str, Any] | None = None,
    profile_name: str | None = None,
    one_off: bool = False,
) -> dict[str, Any] | None:
    """The capability profile for one worker kind, or None for workers without one.

    With ``profile_name`` the named execution profile (policy.json ``profiles``)
    supplies the exec rules and write scope instead of the worker's static
    config; the base deny-path rules (secrets) and denied tools stay. For a
    one-off Devin run the base and the named exec boundary come from the same
    rendered config the launcher writes.
    """
    if worker == "devin":
        profile = _devin_one_off_profile(policy) if one_off else _devin_profile(policy)
    elif worker == "opencode":
        profile = _opencode_profile()
    elif worker == "codex":
        profile = _codex_profile()
    else:
        return None
    if profile_name is not None:
        from hx import profile as profile_mod

        named = profile_mod.get(profile_name, policy)
        if named is None:
            profile["profile_error"] = f"unknown profile {profile_name}"
            return profile
        error = profile_mod.validate(named)
        if error is not None:
            profile["profile_error"] = error
            return profile
        profile["profile_name"] = profile_name
        profile["lead_only"] = bool(named.get("lead_only"))
        if not named.get("lead_only"):
            roots = list(named["write_roots"])
            rendered = None
            if worker == "devin" and one_off:
                try:
                    rendered = devin_mod.one_off_config(policy, profile_name)
                except Exception:
                    rendered = None
            if rendered is not None:
                exact = _devin_config_profile(rendered, devin_mod.worker_config_template(policy))
                for key in ("seq_rules", "allow_seq_rules", "allowed_tools", "denied_tools"):
                    profile[key] = exact[key]
            else:
                profile["seq_rules"] = profile_mod.seq_rules(named)
                profile["allow_seq_rules"] = profile_mod.allow_seq_rules(named)
            profile["bash_rules"] = list(profile_mod.render_opencode_permission(named)["bash"].items())
            profile["writable_roots"] = [r for r in roots if r != "cwd"]
            # 'cwd' is a real root: writes are allowed inside it, nowhere else.
            # An empty write_roots means no writable scope at all.
            profile["cwd_writable"] = "cwd" in roots
            profile["writes_outside_cwd"] = False
    return profile


def _tokens(text: str) -> list[str]:
    """Shell-ish words: split on whitespace and command separators, edges cleaned."""
    out: list[str] = []
    for raw in _TOKEN_SPLIT_RE.split(text):
        token = raw.strip(_TOKEN_EDGE_CHARS)
        if token:
            out.append(token)
    return out


def _word_eq(word: str, token: str) -> bool:
    """Case rule: lowercase config words (CLIs) match lowercase tokens only.

    Briefs name the tools in prose with capitals (Herdr, Devin, Git) while
    real command words are lowercase; mixed-case rules like Remove-Item are
    PowerShell cmdlets and match any case.
    """
    if word.islower():
        return token == word
    return token.lower() == word.lower()


def _is_subsequence(words: list[str], tokens: list[str]) -> bool:
    if not words:
        return True
    pos = 0
    for token in tokens:
        if _word_eq(words[pos], token):
            pos += 1
            if pos == len(words):
                return True
    return False


_SHELL_PART_RE = re.compile(r"""\\[^\n]|'[^']*'|"(?:[^"\\]|\\.)*"|(&&|\|\||[;|\n])""")


def _command_segments(command: str) -> Iterator[str]:
    """Yield command spans, skipping separators consumed by quotes or escapes."""
    start = 0
    for match in _SHELL_PART_RE.finditer(command):
        if match.group(1) is not None:
            yield command[start:match.start()]
            start = match.end()
    yield command[start:]


def _opencode_denied(profile: dict[str, Any], command: str) -> str | None:
    """The deciding bash rule when OpenCode would not run ``command`` unasked."""
    decision = "deny"
    decided_by = None
    for pattern, action in profile.get("bash_rules") or []:
        if fnmatch.fnmatchcase(command, pattern):
            decision, decided_by = action, pattern
    if decision == "allow":
        return None
    return decided_by


def denied_exec(profile: dict[str, Any], command: str) -> str | None:
    """The deny rule that stops ``command`` on this worker, or None.

    A rule's first word must anchor a command segment; its remaining words
    are a subsequence of the segment's tokens. Arguments of another command
    never match (``hx say claude`` is not ``claude``).
    """
    for segment in _command_segments(command):
        segment = segment.strip()
        if not segment:
            continue
        tokens = _tokens(segment)
        if profile.get("one_off") and len(tokens) >= 2 and tokens[:2] == ["hx", "say"]:
            return "Exec(hx say)"
        allowed = False
        for words in profile.get("allow_seq_rules") or []:
            if (
                tokens
                and len(words) <= len(tokens)
                and _word_eq(words[0], tokens[0])
                and _is_subsequence(words[1:], tokens[1:])
            ):
                allowed = True
        if allowed:
            continue
        if profile["worker"] == "opencode":
            rule = _opencode_denied(profile, segment)
            if rule is not None:
                return rule
            continue
        for words in profile.get("seq_rules") or []:
            if (
                tokens
                and len(words) <= len(tokens)
                and _word_eq(words[0], tokens[0])
                and _is_subsequence(words[1:], tokens[1:])
            ):
                return f"Exec({' '.join(words)})"
    return None


def tool_denied(profile: dict[str, Any], tool: str) -> bool:
    """Whether a named tool is denied by omission from the allow list."""
    allow = profile.get("allowed_tools")
    if allow is None:
        return False
    name = tool.lower()
    return not any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in allow)


def _norm(path_text: str) -> str:
    expanded = os.path.expanduser(os.path.expandvars(path_text))
    return os.path.normcase(os.path.normpath(expanded))


def _under(path_norm: str, root_norm: str) -> bool:
    return path_norm == root_norm or path_norm.startswith(root_norm + os.sep)


def _path_rule_denied(rule: tuple[str, str], path_norm: str, home_norm: str, is_write: bool) -> str | None:
    tool, pattern = rule
    if tool == "write" and not is_write:
        return None
    label = f"{'Write' if tool == 'write' else 'Read'}({pattern})"
    pattern = pattern.replace("/", os.sep).replace("\\", os.sep)
    if pattern == "$HOME" or pattern.startswith("$HOME" + os.sep):
        pattern = "~" + pattern[len("$HOME"):]
    if pattern.startswith("~"):
        base = _norm(pattern[:-2] if pattern.endswith(os.sep + "**") else pattern.rstrip(os.sep + "*"))
        if _under(path_norm, base):
            return label
        return None
    if pattern.endswith(os.sep + "**"):
        stem = pattern[: -len(os.sep + "**")]
        if stem.startswith("**" + os.sep):
            segment = stem[len("**" + os.sep) :]
            if os.sep + segment in path_norm or path_norm.endswith(os.sep + segment) or path_norm.startswith(segment + os.sep):
                return label
            return None
    if pattern.startswith("**" + os.sep):
        leaf = pattern[len("**" + os.sep) :]
        if any(fnmatch.fnmatchcase(part, leaf) for part in path_norm.split(os.sep)):
            return label
        return None
    if os.sep not in pattern:
        if fnmatch.fnmatchcase(path_norm.split(os.sep)[-1], pattern):
            return label
        return None
    if _norm(pattern) == path_norm:
        return label
    return None


def _writable_scope(profile: dict[str, Any], cwd: Path) -> list[str]:
    roots = [_norm(str(cwd))] if profile.get("cwd_writable", True) else []
    for raw in profile.get("writable_roots") or []:
        roots.append(_norm(raw))
    return roots


_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_FENCE_RE = re.compile(r"^\s*```")
_INDENTED_CODE_RE = re.compile(r"^(?:    |\t)\S")
_RUN_PHRASE_RE = re.compile(
    r"(?i)\b(?:run|runs|running|execute|executes|invoke|invokes|start|starts|try|tries)\s+((?:[\w`~./\\:-]+\s*)+)"
)
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")

# A code span is a command only where a command would be given: line start,
# after a colon or separator, or after a verb that introduces an invocation.
_EXEC_TRIGGERS = frozenset(
    {
        "run", "runs", "execute", "executes", "invoke", "invokes", "call", "calls",
        "use", "uses", "using", "try", "tries", "start", "starts", "launch",
        "via", "with", "through", "then", "fetch", "vendor", "install", "installs",
        "update", "updates", "upgrade", "check", "checks", "test", "verify",
        "rerun", "send",
    }
)

# Lines that prohibit or discuss denials are skipped for path scanning, and
# the denied commands the prohibition names suppress only the sentence it
# speaks in: "denied: X" and "X is denied" scope to the same instruction, but
# another command in a different sentence on the same line or elsewhere in
# the brief is still evaluated.
_SKIP_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|must\s+not|denied|denial|deny|no)\b", re.IGNORECASE
)
_SENTENCE_END_RE = re.compile(r"[.!?]")


def _prohibition_scope(line: str, match: re.Match) -> str:
    """The sentence a prohibition speaks in, around the negation."""
    before = line[: match.start()]
    start = max(before.rfind("."), before.rfind("!"), before.rfind("?")) + 1
    end = _SENTENCE_END_RE.search(line, match.end())
    return line[start : end.start() if end else len(line)]


def _exec_position(before: str) -> bool:
    before = _LIST_MARKER_RE.sub("", before).rstrip().rstrip("*_").rstrip()
    if not before:
        return True
    if before[-1] in ":;&|":
        return True
    word = before.split()[-1].strip("`'\"(#*._:,").lower()
    return word in _EXEC_TRIGGERS


def _command_candidates(lines: list[str]) -> list[tuple[int, str]]:
    """(lineno, command candidate): fenced/indented code, spans in exec position, run phrases."""
    candidates: list[tuple[int, str]] = []
    in_fence = False
    for lineno, line in enumerate(lines, 1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            if line.strip():
                candidates.append((lineno, line))
            continue
        if _INDENTED_CODE_RE.match(line):
            candidates.append((lineno, line))
            continue
        report_command = re.match(r"(?i)^\s*(?:report\s*:\s*)?(hx\s+say\b.*)", line)
        if report_command:
            candidates.append((lineno, report_command.group(1)))
        for match in _CODE_SPAN_RE.finditer(line):
            if _exec_position(line[: match.start()]):
                candidates.append((lineno, match.group(1)))
        for match in _RUN_PHRASE_RE.finditer(line):
            candidates.append((lineno, match.group(1)))
    return candidates


def _harvest_suppressed(
    profile: dict[str, Any],
    line: str,
    suppressed_rules: set[str],
    suppressed_tools: set[str],
) -> None:
    """Denied commands and tools named on a skipped line suppress their rules."""
    tokens = _tokens(line)
    for words in profile.get("seq_rules") or []:
        if len(words) <= len(tokens) and _is_subsequence(words, tokens):
            suppressed_rules.add(f"Exec({' '.join(words)})")
    for tool in profile.get("denied_tools") or []:
        if tool in tokens:
            suppressed_tools.add(tool)
    if profile["worker"] == "opencode":
        literals = {
            pattern.split()[0]
            for pattern in profile.get("denied_globs") or []
            if pattern.split()
        }
        for index, token in enumerate(tokens):
            if token in literals:
                rule = _opencode_denied(profile, " ".join(tokens[index:]))
                if rule is not None:
                    suppressed_rules.add(f"permission.bash {rule}")


def _eval_candidate(
    profile: dict[str, Any], candidate: str, lineno: int, findings: list[dict[str, Any]]
) -> None:
    rule = denied_exec(profile, candidate)
    if rule is not None:
        label = rule if profile["worker"] != "opencode" or rule == "Exec(hx say)" else f"permission.bash {rule}"
        findings.append(
            {
                "kind": "denied-command",
                "command": " ".join(candidate.strip().split())[:120],
                "rule": label,
                "line": lineno,
            }
        )
    # Check every command position, not only the first. A line such as
    # "cd x; browser open" is two commands; a prose run phrase such as
    # "run one browser spec" is one segment whose first word is "one".
    for segment in _command_segments(candidate):
        tokens = _tokens(segment)
        command = tokens[0] if tokens else ""
        for tool in profile.get("denied_tools") or []:
            if command == tool:
                findings.append(
                    {
                        "kind": "denied-tool",
                        "command": tool,
                        "rule": "not in permissions.allow",
                        "line": lineno,
                    }
                )


def _scan_paths(
    profile: dict[str, Any], line: str, lineno: int, cwd: Path, findings: list[dict[str, Any]]
) -> None:
    is_write = bool(_WRITE_VERB_RE.search(line))
    home_norm = _norm("~")
    for match in _PATH_RE.finditer(line):
        raw = match.group(0).rstrip(".,;:)\\").rstrip("\\")
        if len(raw) < 3:
            continue
        path_norm = _norm(raw)
        for rule in profile.get("path_rules") or []:
            label = _path_rule_denied(rule, path_norm, home_norm, is_write)
            if label:
                findings.append(
                    {"kind": "denied-path", "command": raw, "rule": label, "line": lineno}
                )
                break
        if profile.get("writes_outside_cwd"):
            continue
        if not is_write:
            continue
        if any(_under(path_norm, root) for root in _writable_scope(profile, cwd)):
            continue
        findings.append(
            {
                "kind": "outside-cwd",
                "command": raw,
                "rule": "workspace-write roots",
                "line": lineno,
            }
        )


def prompt_findings(
    worker: str,
    prompt: str,
    cwd: Path,
    policy: dict[str, Any] | None = None,
    profile_name: str | None = None,
    one_off: bool = False,
) -> list[dict[str, Any]]:
    """Every denied command or out-of-scope write path the brief asks to run.

    Suppression is local to a prose sentence or clause. Code spans and
    fenced/indented commands remain intact, and findings retain the original
    line numbers. A prohibition never covers a separate instruction. With
    ``profile_name`` the named execution profile governs, not the static
    worker list.
    """
    profile = worker_profile(worker, policy, profile_name, one_off=one_off)
    if profile is None:
        return []
    if one_off:
        profile = dict(profile, one_off=True, seq_rules=[["hx", "say"], *(profile.get("seq_rules") or [])])
    if profile.get("profile_error"):
        return [{"kind": "profile", "command": profile_name, "rule": profile["profile_error"], "line": 0}]
    if profile.get("lead_only"):
        return [{"kind": "profile", "command": profile_name, "rule": f"profile {profile_name} is lead-only", "line": 0}]
    lines: list[str] = []
    source_lines: list[int] = []
    in_fence = False
    for lineno, line in enumerate(prompt.splitlines(), 1):
        fence = bool(_FENCE_RE.match(line))
        if fence or in_fence or _INDENTED_CODE_RE.match(line):
            clauses = [line]
        else:
            clauses = re.split(r"(?<=[.!?;])\s+(?=(?:[^`]*`[^`]*`)*[^`]*$)", line)
        lines.extend(clauses)
        source_lines.extend([lineno] * len(clauses))
        if fence:
            in_fence = not in_fence
    skipped: set[int] = set()
    suppressed: dict[int, tuple[set[str], set[str]]] = {}
    for lineno, line in enumerate(lines, 1):
        for match in _SKIP_RE.finditer(line):
            skipped.add(lineno)
            rules, tools = suppressed.setdefault(lineno, (set(), set()))
            _harvest_suppressed(profile, _prohibition_scope(line, match), rules, tools)
    findings: list[dict[str, Any]] = []
    for lineno, candidate in _command_candidates(lines):
        _eval_candidate(profile, candidate, lineno, findings)
    for lineno, line in enumerate(lines, 1):
        if lineno not in skipped:
            _scan_paths(profile, line, lineno, cwd, findings)
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for finding in findings:
        rules, tools = suppressed.get(finding["line"], ((), ()))
        if finding["rule"] in rules or finding["command"] in tools:
            continue
        finding["line"] = source_lines[finding["line"] - 1]
        key = (finding["kind"], finding["rule"], finding["command"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(finding)
    return kept


def format_refusal(worker: str, findings: list[dict[str, Any]]) -> str:
    """The refusal text: each problem, and the fix the brief prescribes."""
    lines = [f"admission preflight refused {worker} launch:"]
    for finding in findings:
        if finding["kind"] == "profile":
            lines.append(f"- {finding['rule']} (--profile {finding['command']}).")
        elif finding["kind"] == "outside-cwd":
            lines.append(
                f"- `{finding['command']}` is a write path outside the {worker} "
                f"workspace roots ({finding['rule']}, line {finding['line']})."
            )
        elif finding["kind"] == "denied-path":
            lines.append(
                f"- `{finding['command']}` matches denied rule {finding['rule']} "
                f"for {worker} (line {finding['line']})."
            )
        else:
            lines.append(
                f"- `{finding['command']}` is denied for {worker} by {finding['rule']} "
                f"(line {finding['line']})."
            )
    if any(f["rule"] == "Exec(hx say)" for f in findings):
        lines.append("Fix: one-off runs report through their final message, not hx say. Remove the hx say Report step.")
    lines.append(
        "Fix: run each denied step before dispatch and put the result in the brief, "
        "or route to a worker that may. Override: --allow-preflight-risk."
    )
    return "\n".join(lines)


def retry_denied_cause(reason: str | None, profile: dict[str, Any]) -> str | None:
    """The denied command or tool inside a previous failure reason.

    ``reason`` is an outcome's failure text, e.g. Devin's
    ``permission denied: exec_command {"command": "gh api ..."}`` or
    ``permission denied: webfetch {...}``, or OpenCode's
    ``auto-rejected permission: ...``. Returns the denied token when the
    chosen worker's profile still denies it.
    """
    if not reason:
        return None
    match = _DEVIN_REJECTION_RE.match(reason.strip())
    if match:
        tool, rest = match.group(1).lower(), match.group(2)
        if tool in EXEC_TOOL_NAMES:
            command = None
            try:
                args = json.loads(rest)
                if isinstance(args, dict):
                    command = args.get("command") or args.get("cmd")
            except (TypeError, ValueError):
                command = None
            if command and denied_exec(profile, str(command)):
                return str(command).strip()
        elif tool_denied(profile, tool):
            return tool
    for words in profile.get("seq_rules") or []:
        if _is_subsequence(words, _tokens(reason)):
            return " ".join(words)
    if profile["worker"] == "opencode":
        tokens = _tokens(reason)
        for index, token in enumerate(tokens):
            candidate = " ".join(tokens[index:])
            rule = _opencode_denied(profile, candidate)
            if rule is not None and profile.get("denied_globs") and rule in profile["denied_globs"]:
                return candidate
    return None
