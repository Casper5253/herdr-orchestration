"""A public repository sends its cloud briefs to the remote named ``private`` (Q-3467)."""
import subprocess

import pytest

from hx import cloud_brief

PUBLIC, PRIVATE = "https://github.com/me/tool.git", "https://github.com/me/tool-private.git"


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True).stdout
    git("init", "-q")
    git("remote", "add", "origin", PUBLIC)
    return tmp_path, git


def test_without_a_private_remote_origin_is_used(repo):
    assert cloud_brief.origin_url(repo[0]) == PUBLIC


def test_a_private_remote_wins_over_the_public_origin(repo):
    path, git = repo
    git("remote", "add", "private", PRIVATE)
    assert cloud_brief.origin_url(path) == PRIVATE


def test_the_branch_is_looked_up_on_the_same_remote(repo, monkeypatch):
    path, git = repo
    git("remote", "add", "private", PRIVATE)
    asked, real = [], cloud_brief._git

    def fake(cwd, *args):
        if args[0] == "ls-remote":
            asked.append(args[-2])
            return "a" * 40 + "\trefs/heads/cloud/brief-q1\n"
        return real(cwd, *args)

    monkeypatch.setattr(cloud_brief, "_git", fake)
    assert cloud_brief.remote_commit(path, "refs/heads/cloud/brief-q1") == "a" * 40
    assert asked == ["private"]
