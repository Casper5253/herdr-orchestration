"""Pure publication-eligibility policy for verified team pushes.

evaluate() decides whether a proposed push satisfies team policy; it performs
no git or process work. Production callers must supply a host-verified team
role, an exact canonical repo identity, a canonical refspec, and fresh
evidence: a task-ledger branch ownership record for task branches, or
remote-tracking fast-forward evidence for main refs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

HERDR_REPO = "github.com/Casper5253/herdr-orchestration"
DEFAULT_ROLES = frozenset({
    "lead", "sol-orch", "astra-deep", "sol1", "cloud1", "sol2", "cloud2",
    "opencode1", "opencode2",
})
DEFAULT_POLICY: dict[str, Any] = {
    "team": "dev",
    "lead_role": "lead",
    "coordinator_role": "sol-orch",
    "herdr_repo": HERDR_REPO,
    "team_repos": frozenset({HERDR_REPO}),
    "roles": DEFAULT_ROLES,
    "remote": "origin",
    "trusted_ownership_sources": frozenset({"task-ledger"}),
    "trusted_fast_forward_sources": frozenset({"remote-tracking"}),
}
PROTECTED_REFS = frozenset({"refs/heads/main", "refs/heads/master"})
_PROTECTED_PREFIXES = ("refs/tags/", "refs/remotes/", "refs/notes/", "refs/pull/")
_REPO_IDENTITY = re.compile(
    r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
)
_OID = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_BAD_REF_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def _refuse(code: str, reason: str) -> dict[str, Any]:
    return {"allowed": False, "code": code, "reason": reason}


def _allow(code: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"allowed": True, "code": code, "reason": reason, **extra}


def _as_set(value: Any, default: frozenset[str]) -> frozenset[str]:
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item) for item in value)
    return default


def _resolve_policy(policy: Mapping[str, Any] | None) -> dict[str, Any]:
    resolved = dict(DEFAULT_POLICY)
    if isinstance(policy, Mapping):
        resolved.update(policy)
    for key in ("team_repos", "roles", "trusted_ownership_sources",
                "trusted_fast_forward_sources"):
        resolved[key] = _as_set(resolved.get(key), DEFAULT_POLICY[key])
    return resolved


def _valid_repo_identity(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(_REPO_IDENTITY.fullmatch(value))
        and not value.endswith(".git")
        and "/./" not in value
        and "/../" not in value
    )


def _valid_branch_ref(ref: str) -> bool:
    if not ref.startswith("refs/heads/"):
        return False
    branch = ref[len("refs/heads/"):]
    if (
        not branch
        or branch.startswith("/")
        or branch.endswith("/")
        or branch.endswith(".")
        or "//" in branch
        or ".." in branch
        or "@{" in branch
        or _BAD_REF_CHARS.search(branch)
    ):
        return False
    for component in branch.split("/"):
        if (
            not component
            or component.startswith(".")
            or component.startswith("-")
            or component.endswith(".lock")
        ):
            return False
    return True


def _valid_oid(value: Any) -> bool:
    return isinstance(value, str) and bool(_OID.fullmatch(value))


def _check_ownership(
    request: Mapping[str, Any],
    conf: Mapping[str, Any],
    team: str,
    role: str,
    ref: str,
    canonical: str,
) -> dict[str, Any] | None:
    evidence = request.get("branch_ownership")
    if evidence is None:
        return _refuse("ownership_unavailable", "no branch ownership evidence")
    if not isinstance(evidence, Mapping):
        return _refuse("ownership_inconclusive", "branch ownership evidence is not a record")
    state = evidence.get("state")
    if state == "stale":
        return _refuse("ownership_stale", "branch ownership evidence is stale")
    if state == "unavailable":
        return _refuse("ownership_unavailable", "branch ownership evidence is unavailable")
    if state != "current":
        return _refuse("ownership_inconclusive", "branch ownership evidence is inconclusive")
    evidence_repo = evidence.get("repo")
    if not isinstance(evidence_repo, str) or not _valid_repo_identity(evidence_repo):
        return _refuse("ownership_inconclusive", "ownership evidence has no canonical repo identity")
    if evidence_repo != canonical:
        return _refuse("ownership_repo_mismatch", "ownership evidence belongs to another repo")
    source = evidence.get("source")
    if not isinstance(source, str) or source not in conf["trusted_ownership_sources"]:
        return _refuse("ownership_inconclusive", "branch ownership source is not trusted")
    if evidence.get("branch") != ref:
        return _refuse("ownership_inconclusive", "ownership evidence names another branch")
    if evidence.get("team") != team:
        return _refuse("foreign_ownership", "ownership evidence belongs to another team")
    owners = evidence.get("owners")
    if not isinstance(owners, list):
        return _refuse("ownership_inconclusive", "ownership evidence has no owner list")
    if not owners:
        return _refuse("ownership_unavailable", "ownership evidence lists no owner")
    if len(owners) > 1:
        return _refuse("ambiguous_ownership", "ownership evidence lists several owners")
    owner = owners[0]
    if (
        not isinstance(owner, Mapping)
        or not isinstance(owner.get("team"), str)
        or not isinstance(owner.get("role"), str)
    ):
        return _refuse("ownership_inconclusive", "ownership evidence has an invalid owner")
    if owner["team"] != team or owner["role"] != role:
        return _refuse("foreign_ownership", "branch is owned by another role")
    task = evidence.get("task")
    if not isinstance(task, str) or not task.strip():
        return _refuse("ownership_inconclusive", "ownership evidence names no task")
    return None


def _check_fast_forward(
    request: Mapping[str, Any],
    conf: Mapping[str, Any],
    remote: str,
    ref: str,
    canonical: str,
) -> dict[str, Any] | None:
    evidence = request.get("fast_forward")
    if evidence is None:
        return _refuse("fast_forward_unavailable", "no remote-tracking fast-forward evidence")
    if not isinstance(evidence, Mapping):
        return _refuse("fast_forward_inconclusive", "fast-forward evidence is not a record")
    state = evidence.get("state")
    if state == "stale":
        return _refuse("fast_forward_stale", "remote-tracking fast-forward evidence is stale")
    if state == "unavailable":
        return _refuse("fast_forward_unavailable", "remote-tracking fast-forward evidence is unavailable")
    if state != "current":
        return _refuse("fast_forward_inconclusive", "fast-forward evidence is inconclusive")
    evidence_repo = evidence.get("repo")
    if not isinstance(evidence_repo, str) or not _valid_repo_identity(evidence_repo):
        return _refuse("fast_forward_inconclusive", "fast-forward evidence has no canonical repo identity")
    if evidence_repo != canonical:
        return _refuse("fast_forward_repo_mismatch", "fast-forward evidence belongs to another repo")
    source = evidence.get("source")
    if not isinstance(source, str) or source not in conf["trusted_fast_forward_sources"]:
        return _refuse("fast_forward_inconclusive", "fast-forward evidence source is not trusted")
    branch = ref[len("refs/heads/"):]
    expected_base = f"refs/remotes/{remote}/{branch}"
    if evidence.get("remote") != remote:
        return _refuse("fast_forward_inconclusive", "fast-forward evidence names another remote")
    if evidence.get("base_ref") != expected_base:
        return _refuse("fast_forward_inconclusive", "fast-forward evidence names another base ref")
    if evidence.get("target_ref") != ref:
        return _refuse("fast_forward_inconclusive", "fast-forward evidence names another target ref")
    if not _valid_oid(evidence.get("base_oid")) or not _valid_oid(evidence.get("tip_oid")):
        return _refuse("fast_forward_inconclusive", "fast-forward evidence has invalid object ids")
    ancestor = evidence.get("ancestor")
    diverged = evidence.get("diverged")
    if ancestor is False or diverged is True:
        return _refuse("not_fast_forward", "remote-tracking base is not a fast-forward ancestor")
    if ancestor is not True or diverged is not False:
        return _refuse("fast_forward_inconclusive", "fast-forward relation is unconfirmed")
    return None


def evaluate(
    request: Any,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    conf = _resolve_policy(policy)
    if not isinstance(request, Mapping):
        return _refuse("invalid_request", "request must be a mapping")

    actor = request.get("actor")
    if not isinstance(actor, Mapping) or actor.get("verified") is not True:
        return _refuse("unverified_actor", "actor needs a verified team role")
    team = actor.get("team")
    role = actor.get("role")
    if (
        team != conf["team"]
        or not isinstance(role, str)
        or role not in conf["roles"]
    ):
        return _refuse("unverified_actor", "actor is not a verified member of this team")

    repo = request.get("repo")
    if not isinstance(repo, Mapping) or repo.get("verified") is not True:
        return _refuse("unverified_repo", "repo needs a verified identity")
    canonical = repo.get("canonical")
    if not _valid_repo_identity(canonical):
        return _refuse("malformed_repo", "repo identity is not canonical")
    allowed_repos = set(conf["team_repos"]) | {conf["herdr_repo"]}
    if canonical not in allowed_repos:
        return _refuse("unknown_repo", "repo identity is not a registered team repo")

    remote = request.get("remote", conf["remote"])
    if remote != conf["remote"]:
        return _refuse("unknown_remote", "publication remote is not the team remote")

    ref = request.get("requested_ref")
    if not isinstance(ref, str) or not ref:
        return _refuse("malformed_ref", "requested ref is missing")
    if ref.startswith(_PROTECTED_PREFIXES):
        return _refuse("protected_ref", "only branch refs may be published")
    if not _valid_branch_ref(ref):
        return _refuse("malformed_ref", "requested ref is not a canonical branch ref")

    force = request.get("force", False)
    if not isinstance(force, bool):
        return _refuse("invalid_request", "force must be a boolean")
    if force:
        return _refuse("forced_refspec", "forced pushes are refused")
    delete = request.get("delete", False)
    if not isinstance(delete, bool):
        return _refuse("invalid_request", "delete must be a boolean")
    if delete:
        return _refuse("deletion_refused", "deleting remote refs is refused")

    raw = request.get("refspec")
    if not isinstance(raw, str) or not raw or any(ch.isspace() for ch in raw):
        return _refuse("malformed_refspec", "refspec is missing or malformed")
    if raw.startswith("+") or raw.startswith("-"):
        return _refuse("forced_refspec", "forced refspecs are refused")
    if raw.count(":") != 1 or "*" in raw:
        return _refuse("malformed_refspec", "refspec must be one canonical src:dst pair")
    source_ref, target_ref = raw.split(":", 1)
    if not source_ref or not target_ref:
        return _refuse("malformed_refspec", "deleting or empty refspecs are refused")
    if not (_valid_branch_ref(source_ref) and _valid_branch_ref(target_ref)):
        return _refuse("malformed_refspec", "refspec refs must be canonical branch refs")
    if source_ref != ref or target_ref != ref:
        return _refuse("malformed_refspec", "refspec must match the requested canonical ref")

    if ref.lower() in PROTECTED_REFS:
        expected_role = (
            conf["lead_role"] if canonical == conf["herdr_repo"]
            else conf.get("coordinator_role") or conf.get("astra_role") or "sol-orch"
        )
        if role != expected_role:
            return _refuse(
                "wrong_main_owner",
                f"{ref} on {canonical} belongs to role {expected_role}",
            )
        problem = _check_fast_forward(request, conf, remote, ref, canonical)
        if problem is not None:
            return problem
        return _allow(
            "allowed",
            f"{role} may publish {ref} on {canonical} with confirmed fast-forward",
            scope="main",
            repo=canonical,
            ref=ref,
        )

    problem = _check_ownership(request, conf, team, role, ref, canonical)
    if problem is not None:
        return problem
    return _allow(
        "allowed",
        f"{role} may publish owned task branch {ref} on {canonical}",
        scope="task_branch",
        repo=canonical,
        ref=ref,
    )
