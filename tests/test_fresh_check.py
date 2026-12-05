from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hx import __main__ as cli


@pytest.mark.parametrize("exit_code", [0, 23])
def test_fresh_check_removes_junctions_before_worktree_and_keeps_exit_code(
    tmp_path, monkeypatch, capfd, exit_code
):
    from hx import fresh_check

    source = tmp_path / "source"
    source.mkdir()
    links = ("node_modules", ".venv")
    for name in links:
        folder = source / name
        folder.mkdir()
        (folder / "kept.txt").write_text(name, encoding="utf-8")
    before = sum(path.is_file() for path in source.rglob("*"))

    worktree = tmp_path / "fresh"
    worktree.mkdir()
    commit = "1" * 40
    events = []

    def git(cwd, *args):
        if args == ("rev-parse", "--show-toplevel"):
            return subprocess.CompletedProcess(args, 0, str(source))
        assert cwd == source
        if args[:1] == ("rev-parse",):
            return subprocess.CompletedProcess(args, 0, commit)
        if args[:3] == ("worktree", "add", "--detach"):
            assert args[3:] == (str(worktree), commit)
            (worktree / "tracked.txt").touch()
            events.append("add")
        else:
            assert args == ("worktree", "remove", "--", str(worktree))
            assert all(not (worktree / name).exists() for name in links)
            assert sum(path.is_file() for path in source.rglob("*")) == before
            events.append("remove")
        return subprocess.CompletedProcess(args, 0, "")

    monkeypatch.chdir(source)
    monkeypatch.setattr(fresh_check, "_git", git)
    monkeypatch.setattr(fresh_check, "_reserve_worktree", lambda _source: worktree)

    if os.name == "nt" and exit_code:
        rmdir = os.rmdir

        def transient_lock(path, *args, **kwargs):
            if Path(path) == worktree and "lock" not in events:
                assert not list(worktree.iterdir())
                events.append("lock")
                raise OSError(13, "sharing violation", str(path), 32)
            return rmdir(path, *args, **kwargs)

        monkeypatch.setattr(os, "rmdir", transient_lock)

    child = (
        "from pathlib import Path; import sys; "
        "assert Path('tracked.txt').is_file(); "
        "assert Path('node_modules/kept.txt').read_text() == 'node_modules'; "
        "assert Path('.venv/kept.txt').read_text() == '.venv'; "
        "generated = Path('.hx/pytest-temp/origin.git/objects/ab/object'); "
        "generated.parent.mkdir(parents=True); generated.touch(); "
    )
    if os.name == "nt" and exit_code == 0:
        child += "import stat; generated.chmod(stat.S_IREAD); "
    child += f"print('child output'); sys.exit({exit_code})"
    assert cli.main([
        "fresh-check", "--link", "node_modules", "--link", ".venv",
        "--", sys.executable, "-c", child,
    ]) == exit_code

    captured = capfd.readouterr()
    assert captured.err == ""
    expected_events = ["add", "lock", "remove"] if os.name == "nt" and exit_code else ["add", "remove"]
    assert events == expected_events
    assert not worktree.exists()
    assert sum(path.is_file() for path in source.rglob("*")) == before
    assert captured.out.splitlines()[0] == "child output"
    assert captured.out.splitlines()[1].startswith(f"fresh-check {commit} exit {exit_code} in ")
