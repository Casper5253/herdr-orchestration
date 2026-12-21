from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hx import cloud_brief, cloud_worker, spawn

CANONICAL_REPO = "https://github.com/Casper5253/herdr-orchestration.git"
TASK = "Q-2402"
SLOT = "DEVIN-CLOUD-01"
REF = "refs/heads/cloud/brief-q2402"
ZERO64 = "0" * 64


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    return result.stdout.strip()


def _commit(repo: Path, message: str, *paths: str) -> str:
    _git(repo, "add", "--", *(paths or (".",)))
    _git(
        repo,
        "-c", "user.name=Synthetic Publisher",
        "-c", "user.email=publisher@example.invalid",
        "commit", "-m", message,
    )
    return _git(repo, "rev-parse", "HEAD")


class FakeRemote:
    def __init__(self, *, push_url: str = CANONICAL_REPO, refs: dict[str, str] | None = None,
                 lookup_rc: int = 2, rewrite: bool = False):
        self.push_url = push_url
        self.refs = dict(refs or {})
        self.lookup_rc = lookup_rc
        self.rewrite = rewrite
        self.pushes: list[list[str]] = []

    def __call__(self, cwd: Path, args: list[str]):
        if args[:2] == ["remote", "get-url"]:
            push = "--push" in args
            value = self.push_url if push else CANONICAL_REPO
            return subprocess.CompletedProcess(["git", *args], 0, value + "\n", "")
        if args[:2] == ["config", "--get-regexp"] and len(args) == 3:
            if self.rewrite and "insteadof" in args[2]:
                line = "url.https://git-manager.invalid/proxy/github.com/.insteadof https://github.com/\n"
                return subprocess.CompletedProcess(["git", *args], 0, line, "")
            return subprocess.CompletedProcess(["git", *args], 1, "", "")
        if args[:2] == ["config", "--get"] and len(args) == 3:
            if args[2] == "remote.origin.url":
                return subprocess.CompletedProcess(["git", *args], 0, CANONICAL_REPO + "\n", "")
            if args[2] == "remote.origin.pushurl":
                return subprocess.CompletedProcess(["git", *args], 1, "", "")
        if args and args[0] == "ls-remote":
            ref = args[-1]
            if self.lookup_rc not in (0, 2):
                return subprocess.CompletedProcess(["git", *args], self.lookup_rc, "", "lookup failed")
            if ref in self.refs:
                return subprocess.CompletedProcess(["git", *args], 0, f"{self.refs[ref]}\t{ref}\n", "")
            return subprocess.CompletedProcess(["git", *args], 2, "", "")
        if args and args[0] == "push":
            self.pushes.append(list(args))
            refspec = args[-1]
            source, target = refspec.split(":", 1)
            self.refs[target] = source
            return subprocess.CompletedProcess(["git", *args], 0, f" * [new branch]      {target} -> {target}\n", "")
        if args and args[0] == "show":
            return spawn.run(
                ["git", *args], cwd=str(cwd), capture_output=True,
                timeout=20, check=False,
            )
        return spawn.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20, check=False,
        )


def _policy() -> dict:
    return {
        "lead_role": "lead",
        "team_v1": {
            "sol1": {"kind": "codex", "cloud": "cloud1"},
            "cloud1": {"kind": "devin", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
            "sol2": {"kind": "codex", "cloud": "cloud2"},
            "cloud2": {"kind": "devin", "slot": SLOT, "parent": "sol2"},
            "opencode": {"kind": "opencode"},
        },
    }


def _member(role: str = "sol2") -> dict:
    return {
        "team": "dev",
        "name": f"dev-{role}",
        "role": role,
        "address": f"t-{role}",
        "session_id": f"session-{role}",
        "kind": "codex",
    }


def _team(role: str = "sol2"):
    own = _member(role)
    opencode = {"team": "dev", "name": "dev-opencode", "role": "opencode", "address": "t-opencode"}
    roster = {own["name"]: own, "dev-opencode": opencode}
    return object(), own, roster, _policy()


def _ownership(role: str = "sol2", *, task: str = TASK, allocation: str = "pod2") -> dict:
    member = _member(role)
    return {
        "holder": member["name"],
        "task": task,
        "terminal": member["address"],
        "session": member["session_id"],
        "allocation": allocation,
    }


def _make_repo(tmp_path: Path, *, extra_file: bool = False, changed_parent: bool = False,
               report_owner: str = "sol2", symlink: bool = False, dirty: bool = False) -> dict:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init")
    shutil.copy(Path(__file__).parents[1] / "requirements-test.txt", repo / "requirements-test.txt")
    (repo / ".gitignore").write_text(".hx/\n", encoding="utf-8")
    base = _commit(repo, "base", "requirements-test.txt", ".gitignore")
    if changed_parent:
        (repo / "intermediate.txt").write_text("parent change\n", encoding="utf-8")
        _commit(repo, "intermediate", "intermediate.txt")
    branch = REF[len("refs/heads/"):]
    _git(repo, "checkout", "-b", branch)
    source = repo / ".hx" / "briefs" / "q2402.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        f"Jotarium: {TASK}\n\nReport: {report_owner}\n\nResult kind: python\n\nPublish the prepared brief.\n",
        encoding="utf-8",
    )
    prepared = cloud_brief.prepare(source, TASK)
    data = prepared.read_bytes()
    if symlink:
        prepared.unlink()
        prepared.symlink_to("requirements-test.txt")
    if extra_file:
        (repo / "extra.txt").write_text("not part of the brief\n", encoding="utf-8")
    commit_paths = [cloud_brief.brief_path(TASK)]
    if extra_file:
        commit_paths.append("extra.txt")
    tip = _commit(repo, "brief", *commit_paths)
    if dirty:
        prepared.write_bytes(data + b"dirty working copy\n")
    return {
        "repo": repo,
        "base": base,
        "tip": tip,
        "digest": hashlib.sha256(data).hexdigest(),
        "bytes": data,
    }


def _publish(fixture: dict, remote: FakeRemote, *, role: str = "sol2", ownership: dict | None = None,
             repo: str = CANONICAL_REPO, task: str = TASK, base: str | None = None,
             digest: str | None = None):
    if ownership is None:
        ownership = _ownership(role, allocation="pod1" if role == "sol1" else "pod2")
    return cloud_worker.publish_brief(
        SLOT,
        repo,
        task,
        base or fixture["base"],
        digest or fixture["digest"],
        cwd=fixture["repo"],
        attachment_team=lambda: _team(role),
        fly_status=lambda team, seat: ownership,
        git_run=remote,
    )


def test_valid_synthetic_publication_publishes_only_exact_brief_tip(tmp_path):
    fixture = _make_repo(tmp_path)
    remote = FakeRemote()

    result = _publish(fixture, remote)

    assert result == {
        "published": True,
        "task": TASK,
        "repo": CANONICAL_REPO,
        "ref": REF,
        "commit": fixture["tip"],
        "sha256": fixture["digest"],
    }
    assert len(remote.pushes) == 1
    push = remote.pushes[0]
    assert push[:2] == ["push", "origin"]
    assert push[2] == f"{fixture['tip']}:{REF}"
    assert "+" not in push[2]
    assert "--force" not in push and "--force-with-lease" not in push
    assert remote.refs == {REF: fixture["tip"]}
    shown = subprocess.run(
        ["git", "show", f"{fixture['tip']}:{cloud_brief.brief_path(TASK)}"],
        cwd=fixture["repo"], check=True, capture_output=True,
    ).stdout
    assert hashlib.sha256(shown).hexdigest() == fixture["digest"]
    assert shown == fixture["bytes"]


def test_wrong_pod_and_lead_are_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path)
    for role, ownership in [
        ("sol1", _ownership("sol1", allocation="pod1")),
        ("lead", _ownership("sol2", allocation="pod2")),
        ("sol1", _ownership("sol2", allocation="pod2")),
    ]:
        remote = FakeRemote()
        with pytest.raises(ValueError, match="pod|ownership|binding|brief"):
            _publish(fixture, remote, role=role, ownership=ownership)
        assert remote.pushes == []
        assert remote.refs == {}


def test_missing_or_stale_task_binding_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path)
    for ownership in [
        _ownership(task="Q-9999"),
        {**_ownership(), "allocation": None},
        {**_ownership(), "terminal": "other-terminal"},
    ]:
        remote = FakeRemote()
        with pytest.raises(ValueError, match="binding|ownership|holder"):
            _publish(fixture, remote, ownership=ownership)
        assert remote.pushes == []
        assert remote.refs == {}


def test_mismatched_digest_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path)
    remote = FakeRemote()

    with pytest.raises(ValueError, match="digest"):
        _publish(fixture, remote, digest=ZERO64)

    assert remote.pushes == []
    assert remote.refs == {}


def test_additional_committed_files_are_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path, extra_file=True)
    remote = FakeRemote()

    with pytest.raises(ValueError, match="exactly one|additional"):
        _publish(fixture, remote)

    assert remote.pushes == []
    assert remote.refs == {}


def test_symlink_or_dirty_tracked_brief_is_refused_before_push(tmp_path):
    for kwargs, pattern in [
        ({"symlink": True}, "regular|symlink"),
        ({"dirty": True}, "clean|working"),
    ]:
        fixture = _make_repo(tmp_path / pattern.replace("|", "-"), **kwargs)
        remote = FakeRemote()
        with pytest.raises(ValueError, match=pattern):
            _publish(fixture, remote)
        assert remote.pushes == []
        assert remote.refs == {}


def test_changed_parent_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path, changed_parent=True)
    remote = FakeRemote()

    with pytest.raises(ValueError, match="parent"):
        _publish(fixture, remote)

    assert remote.pushes == []
    assert remote.refs == {}


def test_preexisting_destination_ref_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path)
    remote = FakeRemote(refs={REF: fixture["base"]}, lookup_rc=0)

    with pytest.raises(ValueError, match="existing|already"):
        _publish(fixture, remote)

    assert remote.pushes == []
    assert remote.refs == {REF: fixture["base"]}


def test_wrong_repository_and_mismatched_push_target_are_refused(tmp_path):
    fixture = _make_repo(tmp_path)
    wrong_repo = FakeRemote()
    with pytest.raises(ValueError, match="repository|origin"):
        _publish(fixture, wrong_repo, repo="https://github.com/Casper5253/other.git")
    assert wrong_repo.pushes == []

    mismatch = FakeRemote(push_url="https://github.com/Casper5253/other.git")
    with pytest.raises(ValueError, match="push|origin"):
        _publish(fixture, mismatch)
    assert mismatch.pushes == []


def test_effective_url_rewrite_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path)
    remote = FakeRemote(rewrite=True)

    with pytest.raises(ValueError, match="rewrite"):
        _publish(fixture, remote)

    assert remote.pushes == []
    assert remote.refs == {}


def test_malformed_task_and_missing_remote_evidence_are_refused(tmp_path):
    fixture = _make_repo(tmp_path)
    malformed = FakeRemote()
    with pytest.raises(ValueError, match="task"):
        _publish(fixture, malformed, task="q-2402")
    assert malformed.pushes == []

    unavailable = FakeRemote(lookup_rc=128)
    with pytest.raises(ValueError, match="lookup|remote"):
        _publish(fixture, unavailable)
    assert unavailable.pushes == []
    assert unavailable.refs == {}


def test_foreign_report_owner_is_refused_before_push(tmp_path):
    fixture = _make_repo(tmp_path, report_owner="sol1")
    remote = FakeRemote()

    with pytest.raises(ValueError, match="report owner|ownership"):
        _publish(fixture, remote)

    assert remote.pushes == []
    assert remote.refs == {}


def test_cli_parser_derives_no_caller_controlled_ref_or_remote(monkeypatch):
    from hx.__main__ import main

    calls = []

    def fake_publish(slot, repo, task_id, base_commit, sha256):
        calls.append((slot, repo, task_id, base_commit, sha256))
        return 0

    monkeypatch.setattr(cloud_worker, "publish_command", fake_publish)
    digest = "a" * 64
    base = "b" * 40
    assert main([
        "cloud", "worker", "publish", SLOT,
        "--repo", CANONICAL_REPO, "--task-id", TASK,
        "--base-commit", base, "--sha256", digest,
    ]) == 0
    assert calls == [(SLOT, CANONICAL_REPO, TASK, base, digest)]
