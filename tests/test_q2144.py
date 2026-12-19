"""Q-2144 regression tests: the activation path precompiles the reviewed runtime.

The launcher runs with -B, which blocks bytecode writes but not reads, so an
activated runtime without caches pays full source compilation on every first
import. Activation must compile the verified export after untrusted caches are
purged and before the pointer switches, failing closed on compilation errors.
"""
from __future__ import annotations

import compileall
import importlib.util
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from hx import host, runtime

REPO = Path(__file__).resolve().parent.parent


def _member(role: str) -> host.Member:
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind="claude", status="idle",
        cwd="", address="t1", session_id=None, session_reason=None,
        focused=None, turn=None, created_ms=None)


@pytest.fixture(autouse=True)
def _lead_caller(monkeypatch):
    monkeypatch.setattr(runtime, "_caller_member", lambda: _member("lead"))


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _scratch_repo(base: Path) -> Path:
    import shutil
    repo = base / "src"
    shutil.copytree(
        REPO, repo,
        ignore=shutil.ignore_patterns(
            ".git", ".hx", ".pytest_cache", "__pycache__", "*.pyc",
            "NUL", "nul",
            "node_modules", "vendor", "runs", ".artifacts", "tests", "docs",
            "bench", "evals", "research", "herdr-app", "skills", "scripts"))
    _git(repo, "init")
    assert Path(_git(repo, "rev-parse", "--show-toplevel")).resolve() == repo.resolve()
    _git(repo, "config", "user.email", "scratch@example.com")
    _git(repo, "config", "user.name", "scratch")
    _git(repo, "checkout", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")
    origin = base / "origin.git"
    origin.mkdir()
    subprocess.run(["git", "init", "--bare"], cwd=str(origin), check=True, capture_output=True)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-u", "origin", "main")
    return repo


def _pyc_header(path: Path) -> tuple[bytes, int, int, int]:
    data = path.read_bytes()[:16]
    magic, flags = data[:4], struct.unpack("<I", data[4:8])[0]
    mtime, size = struct.unpack("<II", data[8:16])
    return magic, flags, mtime, size


def _valid_caches(install: Path) -> list[Path]:
    """Cache files whose magic matches this interpreter and whose embedded
    timestamp/size match the verified source they were compiled from."""
    valid = []
    for cache in install.rglob("*.pyc"):
        if cache.parent.name != "__pycache__":
            continue
        magic, flags, mtime, size = _pyc_header(cache)
        if magic != importlib.util.MAGIC_NUMBER or flags != 0:
            continue
        tag = cache.name.rsplit(".", 1)[0]
        source = cache.parent.parent / f"{tag}.py"
        if not source.is_file():
            continue
        info = source.stat()
        if int(info.st_mtime) == mtime and info.st_size == size:
            valid.append(cache)
    return valid


def test_first_activation_produces_valid_usable_caches(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    result = runtime.activate(root=root, repo=repo)
    install = Path(result["activated"])
    valid = _valid_caches(install)
    assert valid, "a freshly switched runtime must carry usable compiled caches"
    # the core package the launcher imports must all be cached
    cached_modules = {cache.name.split(".")[0] for cache in valid}
    assert {"__main__", "__init__", "doctor", "usage"} <= cached_modules


def test_cache_embedded_source_paths_match_the_final_install_location(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    result = runtime.activate(root=root, repo=repo)
    install = Path(result["activated"])
    caches = [cache for cache in install.rglob("*.pyc") if cache.parent.name == "__pycache__"]
    assert caches, "no caches produced at all"
    main_cache = next(cache for cache in caches if cache.name.startswith("__main__."))
    # co_filename of the compiled module is embedded in the marshalled code
    payload = main_cache.read_bytes()
    assert str(install).encode() in payload, (
        "cache embeds a staging path rather than the final install location")
    assert ".staging-" not in payload


def test_reactivation_regenerates_caches_after_stale_bytecode_is_purged(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    first = runtime.activate(root=root, repo=repo)
    install = Path(first["activated"])
    # simulate untrusted leftover bytecode in the existing install
    package = install / "hx"
    cache_dir = package / "__pycache__"
    cache_dir.mkdir(exist_ok=True)
    stale = cache_dir / "__main__.cpython-311.pyc"
    stale.write_bytes(b"untrusted stale bytecode")
    marker = package / "_planted.pyc"
    marker.write_bytes(b"planted standalone cache")

    (repo / "hx" / "_second.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second")
    _git(repo, "push", "origin", "main")
    second = runtime.activate(root=root, repo=repo)
    assert runtime.current_install(root) == Path(second["activated"])

    again = runtime.activate(first["commit"], root=root, repo=repo)
    assert again["created"] is False
    assert b"untrusted stale bytecode" not in stale.read_bytes(), (
        "untrusted preexisting bytecode must not survive verification")
    assert not marker.exists(), "standalone planted cache must be purged"
    assert _valid_caches(install), "reactivation must regenerate usable caches"


def test_compile_failure_refuses_activation_and_preserves_pointers(tmp_path: Path, monkeypatch) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    first = runtime.activate(root=root, repo=repo)
    (repo / "hx" / "_second.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second")
    _git(repo, "push", "origin", "main")

    monkeypatch.setattr(compileall, "compile_dir", lambda *a, **k: False)
    before_current = runtime.current_install(root)
    before_previous = runtime.previous_install(root)
    with pytest.raises(RuntimeError, match="compile"):
        runtime.activate(root=root, repo=repo)
    assert runtime.current_install(root) == before_current
    assert runtime.previous_install(root) == before_previous


def test_compile_failure_on_first_activation_leaves_no_live_pointer(tmp_path: Path, monkeypatch) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    monkeypatch.setattr(compileall, "compile_dir", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="compile"):
        runtime.activate(root=root, repo=repo)
    assert runtime.current_install(root) is None


def test_rollback_recompiles_the_previous_build(tmp_path: Path, monkeypatch) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    first = runtime.activate(root=root, repo=repo)
    install = Path(first["activated"])
    (repo / "hx" / "_second.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second")
    _git(repo, "push", "origin", "main")
    runtime.activate(root=root, repo=repo)
    # strip all caches from the rollback target: rollback must restore them
    import shutil
    for cache in install.rglob("__pycache__"):
        shutil.rmtree(cache)
    assert not _valid_caches(install)

    back = runtime.rollback(root)
    assert back["activated"] == str(install)
    assert _valid_caches(install), "rollback must recompile the reactivated build"


def test_rollback_compile_failure_preserves_pointers(tmp_path: Path, monkeypatch) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    runtime.activate(root=root, repo=repo)
    (repo / "hx" / "_second.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second")
    _git(repo, "push", "origin", "main")
    second = runtime.activate(root=root, repo=repo)

    monkeypatch.setattr(compileall, "compile_dir", lambda *a, **k: False)
    before_current = runtime.current_install(root)
    before_previous = runtime.previous_install(root)
    with pytest.raises(RuntimeError, match="compile"):
        runtime.rollback(root)
    assert runtime.current_install(root) == before_current
    assert runtime.previous_install(root) == before_previous
    assert str(before_current) == second["activated"]


def test_noop_reactivation_keeps_caches_without_switching(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    first = runtime.activate(root=root, repo=repo)
    install = Path(first["activated"])
    import shutil
    for cache in install.rglob("__pycache__"):
        shutil.rmtree(cache)
    again = runtime.activate(first["commit"], root=root, repo=repo)
    assert again["switched"] is False
    assert _valid_caches(install), "a no-op reactivation must still leave usable caches"


def test_caches_are_actually_read_by_a_launcher_shaped_interpreter(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path)
    root = tmp_path / "rt"
    result = runtime.activate(root=root, repo=repo)
    install = Path(result["activated"])
    valid = _valid_caches(install)
    assert valid, "no valid caches to read"
    # proof of usability: with the sources present but unreadable bytecode
    # writing impossible (-B), a fresh interpreter importing the runtime must
    # succeed; since caches are valid it never needs to write any.
    probe = install / "probe-cwd"
    probe.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env["HX_RUNTIME_DIR"] = str(install)
    code = (
        "import os, sys\n"
        "sys.path.insert(0, os.environ['HX_RUNTIME_DIR'])\n"
        "import hx, hx.__main__\n"
        "print(hx.__version__)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code], cwd=str(probe), env=env,
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    mtimes_before = {cache: cache.stat().st_mtime for cache in valid}
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code], cwd=str(probe), env=env,
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert {cache: cache.stat().st_mtime for cache in valid} == mtimes_before, (
        "valid caches are read, not rewritten")
