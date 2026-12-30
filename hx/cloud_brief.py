"""Published cloud briefs sent as short, commit-pinned pointers."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from hx import boundary, briefs, cloud_env, devin, spawn

# Conservative transport ceiling for attached cloud panes; actual render limits vary.
MAX_MESSAGE_CHARS = 1000
MAX_MESSAGE_LINES = 9
REF_PATTERN = r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,95}"
TASK_PATTERN = r"Q-[0-9]+"
OID_PATTERN = r"[a-f0-9]{40}"
REPO_PATTERN = r"https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.git"
_POLICY_HEADING = "\n\n## Cloud policy\n"
_POINTER = re.compile(
    rf"Cloud brief (?P<task>{TASK_PATTERN}): `git fetch (?P<repo>{REPO_PATTERN}) (?P<ref>{REF_PATTERN})` then "
    rf"`git show (?P<commit>{OID_PATTERN}):cloud-briefs/(?P=task)\.md`\. "
    r"Read and follow full brief/policy\."
)


@dataclass(frozen=True)
class PublishedBrief:
    task: str
    repo: str
    ref: str
    commit: str

    @property
    def path(self) -> str:
        return brief_path(self.task)

    def message(self) -> str:
        return (f"Cloud brief {self.task}: `git fetch {self.repo} {self.ref}` then "
                f"`git show {self.commit}:{self.path}`. Read and follow full brief/policy.")


def brief_path(task: str) -> str:
    if not re.fullmatch(TASK_PATTERN, task):
        raise ValueError("published cloud brief requires a Q-number task id")
    return f"cloud-briefs/{task}.md"


def branch_ref(branch: str) -> str:
    ref = branch if branch.startswith("refs/heads/") else f"refs/heads/{branch}"
    if (not re.fullmatch(REF_PATTERN, ref) or ".." in ref or "//" in ref
            or any(part.endswith((".lock", ".")) or part.startswith(".") for part in ref.split("/"))
            or ref.endswith("/")):
        raise ValueError("invalid published cloud brief branch")
    return ref


def is_pointer(message: str) -> bool:
    return bool(_POINTER.fullmatch(message))


def parse(message: str) -> PublishedBrief | None:
    match = _POINTER.fullmatch(message)
    if not match:
        return None
    return PublishedBrief(match["task"], match["repo"], branch_ref(match["ref"]), match["commit"])


def too_long(message: str) -> bool:
    return len(message) > MAX_MESSAGE_CHARS or len(message.splitlines()) > MAX_MESSAGE_LINES


def _git(cwd: str | Path, *args: str) -> str:
    try:
        result = spawn.run(["git", *args], cwd=str(cwd), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("could not verify published cloud brief in target repository") from exc
    if result.returncode:
        raise ValueError("published cloud brief unavailable in target repository; publish and fetch the brief first")
    return result.stdout


def brief_remote(cwd: str | Path) -> str:
    """``private`` when the checkout has it: its origin is public, and briefs never go there."""
    return "private" if "private" in _git(cwd, "remote").split() else "origin"


def origin_url(cwd: str | Path) -> str:
    raw = _git(cwd, "remote", "get-url", brief_remote(cwd)).strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?", raw)
    if not match or any(part in {".", ".."} for part in match.groups()):
        raise ValueError("cloud brief origin must be a credential-free GitHub repository URL")
    return f"https://github.com/{match[1]}/{match[2]}.git"


def remote_commit(cwd: str | Path, ref: str) -> str:
    ref = branch_ref(ref)
    rows = _git(cwd, "ls-remote", "--exit-code", brief_remote(cwd), ref).splitlines()
    if len(rows) != 1:
        raise ValueError("published cloud brief branch does not resolve uniquely")
    parts = rows[0].split("\t")
    if len(parts) != 2 or parts[1] != ref or not re.fullmatch(OID_PATTERN, parts[0]):
        raise ValueError("published cloud brief branch identity could not be verified")
    return parts[0]


def _policy() -> str:
    policy = devin.cloud_pane_denied_line()
    if not policy:
        raise ValueError("cloud boundary policy unavailable")
    return policy


def control_task(message: str) -> str | None:
    match = re.fullmatch(r"Control: (?:continue|status|pause|stop|resume) (Q-\d+)", message.strip(), re.IGNORECASE)
    return match[1].upper() if match else None


def pane_binding(member: dict | None) -> dict | None:
    if not member or member.get("kind") != devin.PROVIDER:
        return None
    if (type(member.get("turn")) is not int or type(member.get("created_ms")) not in (int, float)
            or not re.fullmatch(r"[a-f0-9]{64}", str(member.get("devin_resume_fingerprint") or ""))
            or not all(member.get(field) for field in ("team", "name", "role", "address"))):
        return None
    return {field: member.get(field) for field in ("team", "name", "role", "address", "created_ms",
                                                  "session_id", "devin_resume_fingerprint", "turn")}


def policy_digest() -> str:
    return hashlib.sha256(_policy().encode("utf-8")).hexdigest()


def control_policy() -> str:
    _policy()
    try:
        summary = boundary.cloud_summary()
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("cloud boundary summary unavailable") from exc
    if not summary:
        raise ValueError("cloud boundary summary unavailable")
    return ("Control for the current task only; keep the full cloud boundary policy from its brief. "
            + summary)


def read_committed(brief: PublishedBrief, cwd: str | Path) -> str:
    text = _git(cwd, "show", f"{brief.commit}:{brief.path}")
    if briefs._refs_from_text(text) != [brief.task]:
        raise ValueError("published brief does not name its task")
    suffix = _POLICY_HEADING + _policy()
    if not text.rstrip().endswith(suffix):
        raise ValueError("published brief lacks the complete current cloud boundary policy; prepare and publish it again")
    lock = cloud_env.committed_lock(Path(cwd), brief.commit)
    environment = cloud_env.section(lock, brief.task, cloud_env.result_kind(text, lock))
    if not text.rstrip().endswith(environment + suffix):
        raise ValueError("published brief is missing or has a mismatched Python environment lock contract; prepare and publish it again")
    return text


def verify(brief: PublishedBrief, cwd: str | Path) -> str:
    if origin_url(cwd) != brief.repo:
        raise ValueError("published cloud brief repository differs from the verified origin")
    if remote_commit(cwd, brief.ref) != brief.commit:
        raise ValueError("published cloud brief branch changed; verify the new commit before dispatch")
    return read_committed(brief, cwd)


def repository_root(cwd: str | Path) -> Path:
    return Path(_git(cwd, "rev-parse", "--show-toplevel").strip()).resolve()


def prepare(source: str | Path, task: str, cwd: Path | None = None) -> Path:
    source = Path(source).resolve()
    root = repository_root(cwd or source.parent)
    target = (root / brief_path(task)).resolve()
    if not source.is_relative_to(root) or not target.is_relative_to(root) or source.suffix.lower() != ".md":
        raise ValueError("prepare requires a Markdown brief inside the target repository")
    text = source.read_text(encoding="utf-8-sig").rstrip()
    if briefs._refs_from_text(text) != [task]:
        raise ValueError("brief must name its Jotarium task")
    lock = cloud_env.committed_lock(root, "HEAD")
    suffix = cloud_env.section(lock, task, cloud_env.result_kind(text, lock)) + _POLICY_HEADING + _policy()
    if not text.endswith(suffix):
        if _POLICY_HEADING in text or cloud_env.HEADING in text:
            raise ValueError("source brief already contains a different cloud policy or lock; prepare from the original brief")
        text += suffix
    text += "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError:
        if target.read_text(encoding="utf-8") != text:
            raise ValueError(f"prepared brief already exists: {brief_path(task)}; use a new task or update it explicitly")
    return target
