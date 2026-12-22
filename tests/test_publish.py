from __future__ import annotations

import pytest

from hx import publish

HERDR = "github.com/Casper5253/herdr-orchestration"
TODO = "github.com/Casper5253/todo-rpg"
OTHER = "github.com/other/unregistered"
BASE_OID = "1" * 40
TIP_OID = "2" * 40
TASK_REF = "refs/heads/cloud/q1969-publish-policy"
MAIN_REF = "refs/heads/main"
POLICY = {
    "team": "dev",
    "lead_role": "lead",
    "coordinator_role": "sol-orch",
    "herdr_repo": HERDR,
    "team_repos": (HERDR, TODO),
    "roles": ("lead", "sol-orch", "astra-deep", "sol1", "cloud1", "sol2", "cloud2", "opencode1", "opencode2"),
    "remote": "origin",
    "trusted_ownership_sources": ("task-ledger",),
    "trusted_fast_forward_sources": ("remote-tracking",),
}


def _ownership(ref=TASK_REF, owner="cloud2", repo=HERDR, **overrides):
    data = {
        "state": "current",
        "source": "task-ledger",
        "repo": repo,
        "team": "dev",
        "branch": ref,
        "owners": [{"team": "dev", "role": owner}],
        "task": "Q-1969",
    }
    data.update(overrides)
    return data


def _fast_forward(ref=MAIN_REF, remote="origin", repo=HERDR, **overrides):
    branch = ref[len("refs/heads/"):]
    data = {
        "state": "current",
        "source": "remote-tracking",
        "repo": repo,
        "remote": remote,
        "base_ref": f"refs/remotes/{remote}/{branch}",
        "target_ref": ref,
        "base_oid": BASE_OID,
        "tip_oid": TIP_OID,
        "ancestor": True,
        "diverged": False,
    }
    data.update(overrides)
    return data


def _request(**overrides):
    ref = overrides.pop("ref", TASK_REF)
    role = overrides.pop("role", "cloud2")
    canonical = overrides.pop("canonical", HERDR)
    remote = overrides.pop("remote", "origin")
    request = {
        "actor": overrides.pop("actor", {"team": "dev", "role": role, "verified": True}),
        "repo": overrides.pop("repo", {"canonical": canonical, "verified": True}),
        "remote": remote,
        "requested_ref": ref,
        "refspec": f"{ref}:{ref}",
        "force": False,
        "delete": False,
    }
    if ref.lower() in publish.PROTECTED_REFS:
        request["fast_forward"] = overrides.pop(
            "fast_forward", _fast_forward(ref, remote, repo=canonical)
        )
    else:
        request["branch_ownership"] = overrides.pop(
            "branch_ownership", _ownership(ref, role, repo=canonical)
        )
    request.update(overrides)
    return request


def _assert_refused(result, code):
    assert result["allowed"] is False
    assert result["code"] == code
    assert result["reason"]


def test_owned_task_branch_publish_is_allowed():
    result = publish.evaluate(_request(), POLICY)

    assert result["allowed"] is True
    assert result["code"] == "allowed"
    assert result["scope"] == "task_branch"
    assert result["repo"] == HERDR
    assert result["ref"] == TASK_REF


def test_owned_task_branch_does_not_depend_on_cloud_branch_prefix():
    ref = "refs/heads/q1969-publish-policy"
    result = publish.evaluate(_request(ref=ref, role="sol2"), POLICY)

    assert result["allowed"] is True
    assert result["ref"] == ref
    assert result["scope"] == "task_branch"


def test_missing_ownership_is_not_inferred_from_the_branch_name():
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=None),
        POLICY,
    )

    _assert_refused(result, "ownership_unavailable")


@pytest.mark.parametrize("evidence", [
    _ownership(owner="sol2"),
    _ownership(owners=[{"team": "dev", "role": "sol2"}]),
    _ownership(team="other", owners=[{"team": "other", "role": "cloud2"}]),
])
def test_foreign_ownership_is_refused(evidence):
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "foreign_ownership")


def test_ambiguous_ownership_is_refused():
    evidence = _ownership(
        owners=[
            {"team": "dev", "role": "cloud2"},
            {"team": "dev", "role": "cloud1"},
        ]
    )
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ambiguous_ownership")


def test_duplicate_claims_are_ambiguous_ownership():
    evidence = _ownership(
        owners=[
            {"team": "dev", "role": "cloud2"},
            {"team": "dev", "role": "cloud2"},
        ]
    )
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ambiguous_ownership")


@pytest.mark.parametrize("evidence,code", [
    (_ownership(owners=[]), "ownership_unavailable"),
    (_ownership(state="stale"), "ownership_stale"),
    (_ownership(state="unavailable"), "ownership_unavailable"),
    (_ownership(state="inconclusive"), "ownership_inconclusive"),
    (_ownership(state="unknown"), "ownership_inconclusive"),
    (_ownership(source="pane-name"), "ownership_inconclusive"),
    (_ownership(branch="refs/heads/some-other-branch"), "ownership_inconclusive"),
    (_ownership(task=""), "ownership_inconclusive"),
    (_ownership(task=None), "ownership_inconclusive"),
    (_ownership(owners=[{"team": "dev"}]), "ownership_inconclusive"),
    ({"state": "current"}, "ownership_inconclusive"),
    ("fresh", "ownership_inconclusive"),
])
def test_unavailable_stale_or_inconclusive_ownership_is_refused(evidence, code):
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, code)


@pytest.mark.parametrize("canonical", [TODO, HERDR])
def test_ownership_evidence_must_bind_the_exact_repo(canonical):
    other_repo = HERDR if canonical == TODO else TODO
    evidence = _ownership(repo=other_repo)
    result = publish.evaluate(
        _request(role="cloud2", canonical=canonical, branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ownership_repo_mismatch")


@pytest.mark.parametrize("canonical", [TODO, HERDR])
def test_fast_forward_evidence_must_bind_the_exact_repo(canonical):
    other_repo = HERDR if canonical == TODO else TODO
    role = "lead" if canonical == HERDR else "sol-orch"
    evidence = _fast_forward(repo=other_repo)
    result = publish.evaluate(
        _request(ref=MAIN_REF, role=role, canonical=canonical, fast_forward=evidence),
        POLICY,
    )

    _assert_refused(result, "fast_forward_repo_mismatch")


def _without_key(record, key):
    return {name: value for name, value in record.items() if name != key}


def test_ownership_evidence_without_repo_is_refused():
    evidence = _without_key(_ownership(), "repo")
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ownership_inconclusive")


def test_fast_forward_evidence_without_repo_is_refused():
    evidence = _without_key(_fast_forward(), "repo")
    result = publish.evaluate(
        _request(ref=MAIN_REF, role="lead", fast_forward=evidence),
        POLICY,
    )

    _assert_refused(result, "fast_forward_inconclusive")


@pytest.mark.parametrize("source", [[], {}, None, 7, ["task-ledger"]])
def test_non_string_ownership_source_is_refused_without_error(source):
    evidence = _ownership(source=source)
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ownership_inconclusive")


@pytest.mark.parametrize("source", [[], {}, None, 7, ["remote-tracking"]])
def test_non_string_fast_forward_source_is_refused_without_error(source):
    evidence = _fast_forward(source=source)
    result = publish.evaluate(
        _request(ref=MAIN_REF, role="lead", fast_forward=evidence),
        POLICY,
    )

    _assert_refused(result, "fast_forward_inconclusive")


@pytest.mark.parametrize("repo", [[], {}, None, 7, f"{HERDR}.git"])
def test_malformed_ownership_repo_is_refused_without_error(repo):
    evidence = _ownership(repo=repo)
    result = publish.evaluate(
        _request(role="cloud2", branch_ownership=evidence),
        POLICY,
    )

    _assert_refused(result, "ownership_inconclusive")


@pytest.mark.parametrize("repo", [[], {}, None, 7, f"{HERDR}.git"])
def test_malformed_fast_forward_repo_is_refused_without_error(repo):
    evidence = _fast_forward(repo=repo)
    result = publish.evaluate(
        _request(ref=MAIN_REF, role="lead", fast_forward=evidence),
        POLICY,
    )

    _assert_refused(result, "fast_forward_inconclusive")


@pytest.mark.parametrize("refspec,code", [
    (f"+{TASK_REF}:{TASK_REF}", "forced_refspec"),
    (TASK_REF, "malformed_refspec"),
    (f"{TASK_REF}:refs/heads/other", "malformed_refspec"),
    ("refs/heads/*:refs/heads/*", "malformed_refspec"),
    (f":{TASK_REF}", "malformed_refspec"),
    (f"{TASK_REF}:", "malformed_refspec"),
    (f"{TASK_REF}:{TASK_REF}:{TASK_REF}", "malformed_refspec"),
    (f"{TASK_REF}:{TASK_REF} ", "malformed_refspec"),
    (f" {TASK_REF}:{TASK_REF}", "malformed_refspec"),
    (f"{TASK_REF}:refs/heads/main", "malformed_refspec"),
])
def test_malformed_and_forced_refspecs_are_refused(refspec, code):
    result = publish.evaluate(_request(refspec=refspec), POLICY)

    _assert_refused(result, code)


def test_force_and_delete_options_are_refused():
    _assert_refused(publish.evaluate(_request(force=True), POLICY), "forced_refspec")
    _assert_refused(publish.evaluate(_request(delete=True), POLICY), "deletion_refused")
    _assert_refused(publish.evaluate(_request(force="yes"), POLICY), "invalid_request")
    _assert_refused(publish.evaluate(_request(delete=1), POLICY), "invalid_request")


@pytest.mark.parametrize("ref", [
    "main",
    "refs/heads/",
    "refs/heads/bad..name",
    "refs/heads/bad.lock",
    "refs/heads/-bad",
    "refs/heads/bad name",
    "refs/heads/a//b",
    "refs/heads/bad~1",
    "refs/heads/.hidden",
    "refs/heads/trailing.",
])
def test_malformed_requested_refs_are_refused(ref):
    result = publish.evaluate(_request(ref=ref), POLICY)

    _assert_refused(result, "malformed_ref")


@pytest.mark.parametrize("ref", [
    "refs/tags/v1.0.0",
    "refs/remotes/origin/main",
    "refs/notes/commits",
    "refs/pull/1/head",
])
def test_protected_non_branch_refs_are_refused(ref):
    result = publish.evaluate(_request(ref=ref), POLICY)

    _assert_refused(result, "protected_ref")


def test_main_ref_cannot_be_claimed_as_an_owned_task_branch():
    request = _request(
        ref=MAIN_REF,
        role="cloud2",
        branch_ownership=_ownership(MAIN_REF, "cloud2"),
    )
    result = publish.evaluate(request, POLICY)

    _assert_refused(result, "wrong_main_owner")


@pytest.mark.parametrize("ref", ["refs/heads/Main", "refs/heads/MASTER"])
def test_case_variants_of_protected_main_are_not_task_branches(ref):
    request = _request(
        ref=ref,
        role="cloud2",
        branch_ownership=_ownership(ref, "cloud2"),
    )
    result = publish.evaluate(request, POLICY)

    _assert_refused(result, "wrong_main_owner")


def test_opus_lead_publishes_herdr_main_with_confirmed_fast_forward():
    result = publish.evaluate(_request(ref=MAIN_REF, role="lead"), POLICY)

    assert result["allowed"] is True
    assert result["scope"] == "main"
    assert result["repo"] == HERDR
    assert result["ref"] == MAIN_REF


def test_opus_lead_publishes_herdr_main_master_with_matching_tracking_base():
    ref = "refs/heads/master"
    result = publish.evaluate(_request(ref=ref, role="lead"), POLICY)

    assert result["allowed"] is True
    assert result["ref"] == ref


def test_sol_orch_publishes_other_project_main_with_confirmed_fast_forward():
    result = publish.evaluate(
        _request(ref=MAIN_REF, role="sol-orch", canonical=TODO),
        POLICY,
    )

    assert result["allowed"] is True
    assert result["scope"] == "main"
    assert result["repo"] == TODO
    assert result["ref"] == MAIN_REF


@pytest.mark.parametrize("role,canonical", [
    ("sol-orch", HERDR),
    ("sol2", HERDR),
    ("cloud2", HERDR),
    ("lead", TODO),
    ("sol1", TODO),
    ("cloud1", TODO),
])
def test_wrong_project_lead_cannot_publish_main(role, canonical):
    result = publish.evaluate(
        _request(ref=MAIN_REF, role=role, canonical=canonical),
        POLICY,
    )

    _assert_refused(result, "wrong_main_owner")


@pytest.mark.parametrize("evidence,code", [
    (None, "fast_forward_unavailable"),
    ({}, "fast_forward_inconclusive"),
    ("confirmed", "fast_forward_inconclusive"),
    (_fast_forward(state="stale"), "fast_forward_stale"),
    (_fast_forward(state="unavailable"), "fast_forward_unavailable"),
    (_fast_forward(state="inconclusive"), "fast_forward_inconclusive"),
    (_fast_forward(state="unknown"), "fast_forward_inconclusive"),
    (_fast_forward(source="branch-name"), "fast_forward_inconclusive"),
    (_fast_forward(remote="upstream"), "fast_forward_inconclusive"),
    (_fast_forward(base_ref="refs/remotes/origin/master"), "fast_forward_inconclusive"),
    (_fast_forward(base_ref="refs/remotes/upstream/main"), "fast_forward_inconclusive"),
    (_fast_forward(target_ref="refs/heads/master"), "fast_forward_inconclusive"),
    (_fast_forward(base_oid="abc"), "fast_forward_inconclusive"),
    (_fast_forward(tip_oid=None), "fast_forward_inconclusive"),
    (_fast_forward(ancestor=False), "not_fast_forward"),
    (_fast_forward(diverged=True), "not_fast_forward"),
    (_fast_forward(ancestor=None), "fast_forward_inconclusive"),
    (_fast_forward(diverged=None), "fast_forward_inconclusive"),
    (_fast_forward(ancestor=1), "fast_forward_inconclusive"),
    (_fast_forward(diverged=0), "fast_forward_inconclusive"),
])
def test_main_requires_confirmed_current_fast_forward_evidence(evidence, code):
    request = _request(ref=MAIN_REF, role="lead", fast_forward=evidence)
    result = publish.evaluate(request, POLICY)

    _assert_refused(result, code)


@pytest.mark.parametrize("actor", [
    {"team": "dev", "role": "lead", "verified": False},
    {"team": "dev", "role": "lead"},
    {"team": "dev", "role": "lead", "verified": "yes"},
    {"team": "other", "role": "lead", "verified": True},
    {"team": "dev", "role": "main-owner", "verified": True},
    None,
    "dev-lead",
])
def test_unverified_or_unknown_team_roles_are_refused(actor):
    result = publish.evaluate(_request(actor=actor), POLICY)

    _assert_refused(result, "unverified_actor")


@pytest.mark.parametrize("repo,code", [
    ({"canonical": HERDR, "verified": False}, "unverified_repo"),
    ({"canonical": HERDR}, "unverified_repo"),
    (None, "unverified_repo"),
    ({"canonical": OTHER, "verified": True}, "unknown_repo"),
    ({"canonical": "github.com/Casper5253/Herdr-Orchestration", "verified": True},
     "unknown_repo"),
    ({"canonical": f"{HERDR}.git", "verified": True}, "malformed_repo"),
    ({"canonical": f"https://{HERDR}", "verified": True}, "malformed_repo"),
    ({"canonical": f"{HERDR}/extra", "verified": True}, "malformed_repo"),
])
def test_repo_identity_must_be_exact_and_verified(repo, code):
    result = publish.evaluate(_request(repo=repo), POLICY)

    _assert_refused(result, code)


def test_unknown_publication_remote_is_refused():
    result = publish.evaluate(_request(remote="upstream"), POLICY)

    _assert_refused(result, "unknown_remote")


def test_request_must_be_a_mapping():
    result = publish.evaluate(["not", "a", "request"], POLICY)

    _assert_refused(result, "invalid_request")
