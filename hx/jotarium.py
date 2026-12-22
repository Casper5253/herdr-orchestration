from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from hx import ledger, spawn, usage

DEFAULT_URL = "http://127.0.0.1:4180"
TOKEN_ENVS = (
    "JOTARIUM_TOKEN",
    "QUESTLOG_TOKEN_CLAUDE",
    "QUESTLOG_TOKEN_CODEX",
    "QUESTLOG_TOKEN_OPENCODE",
    "QUESTLOG_TOKEN_DEVIN",
)
TIMEOUT_SECONDS = 10.0
MAX_PAGES = 100
SEND_BACK_ACTION = "Create a follow-up item for the creator's send-back, or open a new card."
LANDED_ACTION = "Work for this item landed; close it or say what is left"
REVIEW_ACTION = "Commit activity names this item without completion proof; review what landed and say what is left"
EFFORT_ACTION = "Record honest duration, complexity and impact for this finished work"
SEND_BACK_FLAG_MINUTES = 30
EFFORT_FIELDS = ("duration", "complexity", "impact")
# Jotarium auto-fills these at creation when nothing is estimated
# (src/server/commands/items.ts) and its XP math falls back to the same
# values (src/shared/content/economy.ts values.defaults), so a field at
# the default is no evidence anyone estimated it.
EFFORT_DEFAULTS = {"duration": "short", "complexity": "normal", "impact": "normal"}
_REVERT_SUBJECT = re.compile(r"\brevert\b", re.IGNORECASE)
LANDED_STATUSES = frozenset({"todo", "in_progress", "blocked"})
LANDED_KINDS = frozenset({"task", "subtask"})
ACCEPT_ACTIONS = frozenset({"accept", "choose", "confirm"})
_REF_TEXT = re.compile(r"\b([PFQ])[-\s]?(\d+)\b", re.IGNORECASE)
# A commit subject names a ref only as written: uppercase, hyphen, digits.
_COMMIT_REF = re.compile(r"\b([PFQ])-(\d+)\b")


class JotariumError(RuntimeError):
    """Jotarium could not give a trustworthy audit answer."""


def base_url() -> str:
    raw = os.environ.get("JOTARIUM_URL") or os.environ.get("QUESTLOG_URL") or DEFAULT_URL
    value = raw.rstrip("/")
    if not value.startswith(("http://", "https://")):
        raise JotariumError("Jotarium URL must start with http:// or https://")
    return value


def token_from_env() -> tuple[str, str]:
    for name in TOKEN_ENVS:
        value = os.environ.get(name)
        if value:
            return name, value
    raise JotariumError(
        "No Jotarium token in the environment. Set JOTARIUM_TOKEN or a QUESTLOG_TOKEN_* variable."
    )


class JotariumClient:
    def __init__(self, url: str | None = None, token: str | None = None) -> None:
        self.url = (url or base_url()).rstrip("/")
        self._token = token

    def query(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        token = self._token if self._token is not None else token_from_env()[1]
        request = urllib.request.Request(
            f"{self.url}/api/queries/{name}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "authorization": f"Bearer {token}",
                "content-type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise JotariumError(f"Jotarium query {name} failed") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise JotariumError(f"Jotarium query {name} is not reachable") from exc
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise JotariumError(f"Jotarium query {name} returned invalid JSON") from exc
        if not isinstance(body, dict) or body.get("ok") is not True:
            raise JotariumError(f"Jotarium query {name} was refused")
        data = body.get("data")
        if not isinstance(data, dict):
            raise JotariumError(f"Jotarium query {name} returned no data object")
        return data


def _pages(
    query: Callable[[str, dict[str, Any]], dict[str, Any]],
    name: str,
    payload: dict[str, Any],
    key: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        body = {**payload, "limit": 50}
        if cursor:
            body["cursor"] = cursor
        data = query(name, body)
        page = data.get(key)
        if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
            raise JotariumError(f"Jotarium query {name} returned a malformed {key} list")
        rows.extend(page)
        next_cursor = data.get("nextCursor")
        if next_cursor is None:
            return rows
        if not isinstance(next_cursor, str) or not next_cursor:
            raise JotariumError(f"Jotarium query {name} returned an invalid cursor")
        cursor = next_cursor
    raise JotariumError(f"Jotarium query {name} exceeded {MAX_PAGES} pages")


def _item_detail(
    query: Callable[[str, dict[str, Any]], dict[str, Any]],
    ref: str,
) -> dict[str, Any]:
    data = query("getItem", {"ref": ref})
    item = data.get("item")
    if not isinstance(item, dict):
        raise JotariumError(f"Jotarium getItem {ref} returned no item")
    return item


def _item_ref(item: dict[str, Any]) -> str:
    ref = item.get("ref")
    if not isinstance(ref, str) or not ref:
        raise JotariumError("Jotarium returned an item without a ref")
    return ref


def in_progress_items(query: Callable[[str, dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
    summaries = _pages(query, "listItems", {"status": ["in_progress"]}, "items")
    details: list[dict[str, Any]] = []
    for summary in summaries:
        ref = _item_ref(summary)
        item = _item_detail(query, ref)
        children = summary.get("children")
        if isinstance(children, dict):
            item["children"] = children
        if item.get("status") == "in_progress":
            details.append(item)
    return details


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _revision(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _review_event(value: object, revision: object) -> dict[str, Any] | None:
    if not isinstance(value, str) or not value:
        return None
    instant = _instant(value)
    if instant is None:
        return None
    return {"at": value, "instant": instant, "revision": _revision(revision)}


def latest_send_back(item: dict[str, Any]) -> dict[str, Any] | None:
    """The newest outstanding creator send-back, or None.

    A rejection stays live until a new acceptance replaces it, so a later card
    answer cannot clear it. A card counts only while it is the newest card the
    creator resolved; an agent withdrawing or superseding a later card does not
    answer an earlier send-back.
    """
    events: list[dict[str, Any]] = []
    acceptance = item.get("acceptance")
    if isinstance(acceptance, dict) and acceptance.get("status") == "rejected":
        event = _review_event(acceptance.get("decidedAt"), acceptance.get("revision"))
        if event is not None:
            events.append(event)
    blockers = item.get("blockers")
    resolved = blockers.get("resolved") if isinstance(blockers, dict) else None
    cards: list[tuple[datetime, dict[str, Any]]] = []
    for card in resolved if isinstance(resolved, list) else []:
        if not isinstance(card, dict) or card.get("action") not in ACCEPT_ACTIONS:
            continue
        instant = _instant(card.get("resolvedAt"))
        if instant is not None:
            cards.append((instant, card))
    if cards:
        _, newest = max(cards, key=lambda pair: pair[0])
        comment = newest.get("comment")
        if isinstance(comment, str) and comment.strip():
            event = _review_event(newest.get("resolvedAt"), newest.get("revision"))
            if event is not None:
                events.append(event)
    if not events:
        return None
    return max(events, key=lambda event: event["instant"])


def _follow_up_after(
    item: dict[str, Any],
    review: dict[str, Any],
    items: list[dict[str, Any]],
) -> str | None:
    keys = {canonical_ref(item.get("ref")), _item_key(item)} - {None}
    revision = review.get("revision")
    for other in items:
        link = other.get("followUp")
        if not isinstance(link, dict) or canonical_ref(link.get("of")) not in keys:
            continue
        if other.get("status") == "cancelled":
            continue
        if revision is not None and link.get("revision") != revision:
            continue
        created = _instant(other.get("createdAt"))
        if created is None or created < review["instant"]:
            continue
        ref = other.get("ref")
        if isinstance(ref, str) and ref:
            return f"follow-up item {ref} after the send-back"
        return "a follow-up item after the send-back"
    return None


def _child_after(item: dict[str, Any], at: datetime) -> str | None:
    children = item.get("childItems")
    for child in children if isinstance(children, list) else []:
        if not isinstance(child, dict) or child.get("status") == "cancelled":
            continue
        created = _instant(child.get("createdAt"))
        if created is None or created < at:
            continue
        ref = child.get("ref")
        if isinstance(ref, str) and ref:
            return f"child {ref} after the send-back"
        return "a child item after the send-back"
    return None


def _new_card_after(item: dict[str, Any], at: datetime) -> str | None:
    blockers = item.get("blockers")
    open_card = blockers.get("open") if isinstance(blockers, dict) else None
    if not isinstance(open_card, dict):
        return None
    opened = _instant(open_card.get("openedAt"))
    if opened is None or opened < at:
        return None
    return "Needs-you card opened after the send-back"


def send_back_coverage(
    item: dict[str, Any],
    review: dict[str, Any],
    items: list[dict[str, Any]],
    live: list[dict[str, Any]],
) -> str | None:
    """Coverage of a creator send-back: only direction-bound evidence counts.

    A follow-up item bound to the exact direction revision, a child item or a
    Needs-you card created after the direction instant — nothing else. Session
    presence, creation or activity timestamps never suppress a stale follow-up:
    they are not evidence anyone addressed the direction. ``live`` is accepted
    for interface stability and deliberately unused.
    """
    at = review["instant"]
    follow_up = _follow_up_after(item, review, items)
    if follow_up is not None:
        return follow_up
    child = _child_after(item, at)
    if child is not None:
        return child
    return _new_card_after(item, at)


def canonical_ref(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = _REF_TEXT.search(value)
    if match is None:
        return None
    return f"{match.group(1).upper()}-{int(match.group(2))}"


def refs_in(text: str) -> set[str]:
    """Refs exactly as a commit writes them: uppercase letter, hyphen, digits.

    Case, a missing hyphen or a space is not a ref, so `f3`, `P1`, `q-642` and
    `Q642` never match.
    """
    return {
        f"{match.group(1)}-{int(match.group(2))}"
        for match in _COMMIT_REF.finditer(text)
    }


def _item_key(item: dict[str, Any]) -> str | None:
    shared = item.get("sharedNum")
    if isinstance(shared, int) and not isinstance(shared, bool) and shared > 0:
        return f"Q-{shared}"
    return canonical_ref(item.get("ref"))


def refs_for_task(task: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    explicit = task.get("jotarium")
    values = explicit if isinstance(explicit, list) else [explicit]
    for value in values:
        ref = canonical_ref(value)
        if ref:
            refs.add(ref)
    for key in ("id", "title"):
        ref = canonical_ref(task.get(key))
        if ref:
            refs.add(ref)
    return refs


def live_worker(assignee: object, live: list[dict[str, Any]]) -> str | None:
    if not isinstance(assignee, str) or not assignee.startswith("agent:"):
        return None
    name = assignee.split(":", 1)[1].strip().lower()
    if not name:
        return None
    for member in live:
        labels = {
            str(member.get("name") or "").lower(),
            str(member.get("role") or "").lower(),
        }
        if name in labels:
            return str(member.get("name") or name)
    return None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def explicit_refs(task: dict[str, Any]) -> set[str]:
    """Refs the task names explicitly in its jotarium field — never title or id text.

    Title-only text is not proof: a task titled after a ref it merely mentions
    must not link that ref to the task's commits.
    """
    refs: set[str] = set()
    explicit = task.get("jotarium")
    values = explicit if isinstance(explicit, list) else [explicit]
    for value in values:
        ref = canonical_ref(value)
        if ref:
            refs.add(ref)
    return refs


def _committed_section(text: str) -> list[str]:
    """The raw `git log --oneline` lines of a checkpoint's committed section."""
    lines = text.splitlines()
    try:
        start = lines.index("### committed (base..HEAD)") + 1
    except ValueError:
        return []
    rows = []
    for line in lines[start:]:
        if line.startswith("#"):
            break
        if line.strip():
            rows.append(line.strip())
    return rows


_HEX_TOKEN = re.compile(r"[0-9a-fA-F]{7,40}")
_SAFE_TASK_ID = re.compile(r"[A-Za-z0-9_.-]+")
_LEDGER_REV = re.compile(r"^ledger_rev: (\d+)\s*$", re.MULTILINE)


def git_commit_resolver(cwd: str | None = None) -> Callable[[str], str | None]:
    """Resolve a checkpoint hash token to its exact full commit sha in the repo.

    Malformed (non-hex or under 7 characters), unresolvable and ambiguous
    tokens all resolve to None — git itself refuses ambiguous short hashes,
    so a resolved value is always one exact commit.
    """
    def resolve(token: str) -> str | None:
        if not isinstance(token, str) or not _HEX_TOKEN.fullmatch(token):
            return None
        try:
            completed = spawn.run(
                ["git", "-C", cwd or os.getcwd(), "rev-parse", "--verify", "--quiet",
                 f"{token}^{{commit}}"],
                capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        sha = completed.stdout.strip()
        return sha if len(sha) == 40 else None
    return resolve


def task_proofs(
    tasks: list[dict[str, Any]],
    checkpoints_dir: Any,
    resolve: Callable[[str], str | None] | None = None,
) -> dict[str, dict[str, set[str]]]:
    """Durable task-to-commit proof per ref: exact full shas a done task's own
    completion checkpoint records as committed (base..HEAD) on its owned files.

    A proof is valid only when every link holds: the task is closed done, names
    the ref explicitly in its jotarium field, the checkpoint file is present at
    the scoped path for the exact task id, its header names that same id, and
    its ledger_rev matches the task's current revision (any later mutation
    makes it stale). Hash tokens resolve through git to exact commits;
    malformed, short, ambiguous or unresolvable tokens are ignored. Anything
    absent, stale or ambiguous yields no proof, never a guess.
    """
    proven: dict[str, dict[str, set[str]]] = {}
    if checkpoints_dir is None or resolve is None:
        return proven
    for task in tasks:
        if task.get("status") != "done":
            continue
        refs = explicit_refs(task)
        if not refs:
            continue
        task_id = str(task.get("id") or "")
        if not task_id or not _SAFE_TASK_ID.fullmatch(task_id):
            continue
        base = Path(checkpoints_dir)
        path = base / f"{task_id}.md"
        try:
            if path.resolve().parent != base.resolve():
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        lines = text.splitlines()
        if not lines or lines[0].strip() != f"# Checkpoint: {task_id}":
            continue
        rev_match = _LEDGER_REV.search(text)
        task_rev = task.get("rev")
        if (rev_match is None or not isinstance(task_rev, int) or isinstance(task_rev, bool)
                or int(rev_match.group(1)) != task_rev):
            continue
        shas: set[str] = set()
        for line in _committed_section(text):
            token = line.partition(" ")[0]
            sha = resolve(token)
            if sha:
                shas.add(sha)
        if not shas:
            continue
        for ref in refs:
            entry = proven.setdefault(ref, {"shas": set()})
            entry["shas"].update(shas)
    return proven


def _proof_for(ref: str, commit: dict[str, Any], proven: dict[str, Any] | None,
               validated: set[str] | None = None) -> bool:
    """Exact full commit identity only — subject text never stands in for a hash.

    ``validated`` is the outcome of the tree-integrity verification: the exact
    set of proof shas demonstrably reachable from the trusted tip AND whose
    changed paths survive unmodified in the current tree. ``None`` means the
    verification itself is degraded (git error, missing or unreliable history)
    and no closure is claimed at all — better one false review than one false
    proof. Object existence or subject text alone is never closure evidence.
    """
    if validated is None:
        return False
    entry = (proven or {}).get(ref)
    if not isinstance(entry, dict):
        return False
    sha = str(commit.get("sha") or "")
    return bool(sha) and sha in (entry.get("shas") or set()) and sha in validated


def _git_lines(args: list[str], cwd: str | None) -> list[str] | None:
    try:
        completed = spawn.run(
            ["git", "-C", cwd or os.getcwd(), *args],
            capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.splitlines()


def _blob_at(revision: str, path: str, cwd: str | None) -> str | None:
    """Exact blob id of path at revision, empty string when absent, None on error."""
    lines = _git_lines(["rev-parse", "--verify", "--quiet", f"{revision}:{path}"], cwd)
    if lines is None:
        return ""
    return lines[0].strip() if lines and lines[0].strip() else ""


def _paths_of_commit(sha: str, cwd: str | None) -> list[tuple[str, str, str | None]] | None:
    """(status, path, rename_source) tuples for every path a commit changed."""
    lines = _git_lines(["diff-tree", "--root", "--no-commit-id", "--name-status", "-r", sha], cwd)
    if lines is None:
        return None
    rows = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0]
        if status.startswith("R") and len(parts) >= 3:
            rows.append((status, parts[2], parts[1]))
        elif status in {"M", "A", "D", "T"}:
            rows.append((status, parts[1], None))
    return rows


def verify_proof_trees(cwd: str | None, shas: set[str], tip: str = "main") -> set[str] | None:
    """Proof shas whose work demonstrably survives unmodified at the trusted tip.

    For each sha: verified reachable (``merge-base --is-ancestor`` against the
    existing trusted branch evidence — never a guessed branch), exact changed
    paths extracted, and every path compared between the proof commit and the
    current tip — modified/added paths must carry the identical blob, deleted
    paths must stay absent, rename sources must stay absent and rename targets
    identical. ANY changed path, ambiguous or empty diff evidence, or any git
    error invalidates that sha. Returns None only when git itself is unusable —
    globally degraded; individual sha failures simply exclude the sha.
    """
    if not shas:
        return set()
    probe = _git_lines(["rev-parse", "--verify", "--quiet", tip], cwd)
    if probe is None or not probe:
        return None
    validated: set[str] = set()
    for sha in sorted(shas):
        try:
            reachable = spawn.run(
                ["git", "-C", cwd or os.getcwd(), "merge-base", "--is-ancestor", sha, tip],
                capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if reachable.returncode != 0:
            continue
        rows = _paths_of_commit(sha, cwd)
        if not rows:
            # empty or unreadable diff evidence is incomplete evidence
            continue
        intact = True
        for status, path, rename_source in rows:
            after = _blob_at(sha, path, cwd)
            current = _blob_at(tip, path, cwd)
            if status == "D":
                if current != "":
                    intact = False
                    break
            elif not after or after != current:
                intact = False
                break
            if rename_source is not None and _blob_at(tip, rename_source, cwd) != "":
                intact = False
                break
        if intact:
            validated.add(sha)
    return validated


def _effort_missing(item: dict[str, Any]) -> list[str]:
    return [
        field
        for field in EFFORT_FIELDS
        if not item.get(field) or item.get(field) == EFFORT_DEFAULTS[field]
    ]


def _effort_audited(item: dict[str, Any]) -> bool:
    """Done tasks/subtasks earn XP from duration/complexity/impact and need honest effort.

    Projects and features are containers paid by bonus rules, not leaf values,
    so they are never flagged. The schema at this commit has no creator-only or
    no-XP marker on items: questType only steers an affinity multiplier, not
    base XP, so it does not exclude anything.
    """
    return item.get("kind") in LANDED_KINDS and item.get("status") == "done"


def find_unattended(
    items: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    live: list[dict[str, Any]],
    landed: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    proven: dict[str, Any] | None = None,
    validated: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now = now or _utcnow()
    open_tasks: dict[str, list[str]] = {}
    for task in tasks:
        if task.get("status") not in ledger.Ledger.OPEN_STATUSES:
            continue
        task_id = str(task.get("id") or "unknown")
        for ref in refs_for_task(task):
            open_tasks.setdefault(ref, []).append(task_id)

    landed_by_ref: dict[str, dict[str, Any]] = {}
    for commit in landed or []:
        refs = commit.get("refs")
        if not isinstance(refs, (set, frozenset, list, tuple)):
            continue
        for ref in refs:
            if isinstance(ref, str):
                landed_by_ref.setdefault(ref, commit)

    flagged: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    for item in items:
        ref = _item_ref(item)
        review = latest_send_back(item)
        if review is not None:
            answer = send_back_coverage(item, review, items, live)
            if answer is not None:
                covered.append({"ref": ref, "by": answer})
            else:
                age_seconds = (now - review["instant"]).total_seconds()
                if age_seconds >= SEND_BACK_FLAG_MINUTES * 60:
                    flagged.append(
                        {
                            "ref": ref,
                            "title": str(item.get("title") or ""),
                            "assignee": item.get("assignee"),
                            "action": SEND_BACK_ACTION,
                            "class": "stale_followup",
                            "sendBackAt": review["at"],
                            "untouchedMin": int(age_seconds // 60),
                        }
                    )
            continue
        if (item.get("kind") in LANDED_KINDS
                and item.get("status") in LANDED_STATUSES and ref in landed_by_ref):
            commit = landed_by_ref[ref]
            subject = str(commit.get("subject") or "")
            revert = bool(_REVERT_SUBJECT.search(subject))
            proof = _proof_for(ref, commit, proven, validated=validated) and not revert
            flagged.append(
                {
                    "ref": ref,
                    "title": str(item.get("title") or ""),
                    "assignee": item.get("assignee"),
                    "action": LANDED_ACTION if proof else REVIEW_ACTION,
                    "class": "proof_close" if proof else "review",
                    "commit": {"sha": commit.get("sha"), "date": commit.get("date"),
                               "subject": commit.get("subject")},
                }
            )
            continue
        if _effort_audited(item) and len(_effort_missing(item)) == len(EFFORT_FIELDS):
            flagged.append(
                {
                    "ref": ref,
                    "title": str(item.get("title") or ""),
                    "assignee": item.get("assignee"),
                    "action": EFFORT_ACTION,
                    "class": "effort_default",
                    "missing": _effort_missing(item),
                }
            )
            continue
        if item.get("status") != "in_progress":
            continue
        if open_tasks.get(ref):
            covered.append({"ref": ref, "by": "hx task " + ", ".join(open_tasks[ref])})
            continue
        children = item.get("children")
        open_children = children.get("open") if isinstance(children, dict) else 0
        if (isinstance(open_children, int) and not isinstance(open_children, bool)
                and open_children > 0):
            covered.append({"ref": ref, "by": f"{open_children} open children"})
            continue
        worker = live_worker(item.get("assignee"), live)
        if worker is not None:
            covered.append({"ref": ref, "by": f"live worker {worker}"})
            continue
        blockers = item.get("blockers")
        open_card = blockers.get("open") if isinstance(blockers, dict) else None
        if open_card is not None:
            covered.append({"ref": ref, "by": "open Needs-you card"})
            continue
        flagged.append(
            {
                "ref": ref,
                "title": str(item.get("title") or ""),
                "assignee": item.get("assignee"),
                "action": "Open a Needs-you card on this item, or name the live worker who holds it.",
                "class": "unattended",
            }
        )
    return flagged, covered


def _newest_child(
    query: Callable[[str, dict[str, Any]], dict[str, Any]],
    ref: str,
    cache: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """The parent's newest live child, which alone decides whether a child answers it.

    Child refs come off the shared queue, so list order is creation order and
    the last live item of the last page is the newest, whatever the parent size.
    getItem caps children at 25, so a parent with more would hide a new child.
    """
    children = [
        child
        for child in _pages(query, "listItems", {"parent": ref, "order": "oldest"}, "items")
        if child.get("status") != "cancelled"
    ]
    if not children:
        return []
    child_ref = children[-1].get("ref")
    if not isinstance(child_ref, str) or not child_ref:
        raise JotariumError(f"Jotarium listItems {ref} returned a child without a ref")
    detail = cache.get(child_ref)
    if detail is None:
        detail = _item_detail(query, child_ref)
        cache[child_ref] = detail
    return [detail]


def send_back_scope(
    query: Callable[[str, dict[str, Any]], dict[str, Any]],
    skip: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Every item that can hold a send-back, as getItem details.

    Blocker history and creation times exist only in the detail, so each item
    needs one call. A closed item is included too: it can still carry a card the
    creator answered with a comment that nothing followed up.
    """
    skip = skip or set()
    items: dict[str, dict[str, Any]] = {}
    for summary in _pages(query, "listItems", {}, "items"):
        ref = _item_ref(summary)
        if ref in skip:
            continue
        item = _item_detail(query, ref)
        children = summary.get("children")
        if isinstance(children, dict):
            item["children"] = children
        items[ref] = item
    return list(items.values())


def audited_items(query: Callable[[str, dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    for item in in_progress_items(query):
        items[_item_ref(item)] = item
    for item in send_back_scope(query, skip=set(items)):
        items[_item_ref(item)] = item
    cache = dict(items)
    for item in items.values():
        ref = _item_ref(item)
        if "childItems" in item or latest_send_back(item) is None:
            continue
        item["childItems"] = _newest_child(query, ref, cache)
    return list(items.values())


def landed_commits(cwd: str | None = None) -> list[dict[str, Any]]:
    try:
        completed = spawn.run(
            ["git", "-C", cwd or os.getcwd(), "log", "main", "--since=14.days", "--format=%H%x09%cI%x09%s"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    commits: list[dict[str, Any]] = []
    for line in completed.stdout.splitlines():
        sha, _, rest = line.partition("\t")
        date, _, subject = rest.partition("\t")
        if not sha or not subject:
            continue
        commits.append({"sha": sha, "date": date, "subject": subject, "refs": refs_in(subject)})
    return commits


def audit(client: JotariumClient | None = None) -> dict[str, Any]:
    client = client or JotariumClient()
    token_env = next((name for name in TOKEN_ENVS if os.environ.get(name)), None)
    details = audited_items(client.query)
    policy = usage.load_policy()
    prefix = usage.team_prefix(policy)
    live = list(usage.team_agents(prefix).values())
    active_ledger = ledger.default_ledger()
    tasks = active_ledger.list_tasks()
    landed = landed_commits()
    repo_root = getattr(active_ledger, "repo_root", None)
    checkpoints = Path(repo_root) / ".hx" / "checkpoints" if repo_root else None
    proven = task_proofs(tasks, checkpoints, resolve=git_commit_resolver())
    proof_shas = {sha for entry in proven.values() for sha in entry.get("shas", set())}
    validated = verify_proof_trees(None, proof_shas)
    degraded: list[str] = []
    if validated is None:
        degraded.append("git tree verification unavailable or unreliable; closure evidence degraded to review")
    flagged, covered = find_unattended(details, tasks, live, landed, proven=proven,
                                       validated=validated)
    groups: dict[str, list[str]] = {}
    for row in flagged:
        groups.setdefault(str(row.get("class") or "unattended"), []).append(row["ref"])
    return {
        "ok": not flagged,
        "url": client.url,
        "token_env": token_env,
        "checked": len(details),
        "flagged": flagged,
        "covered": covered,
        "groups": groups,
        "degraded": degraded,
    }


def audit_command() -> int:
    try:
        result = audit()
    except JotariumError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1
