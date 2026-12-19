"""Q-2137: lock-derived Python setup and a fail-closed cloud result gate."""

import hashlib
import json
import subprocess

import pytest

from hx import cloud_brief
from hx.__main__ import main


LOCK = """# Python: 3.11.9
pytest==9.1.1
pluggy==1.7.0
iniconfig==2.3.1
packaging==23.2
Pygments==2.21.0
colorama==0.4.6 ; sys_platform == "win32"
"""
PACKAGES = {"pytest": "9.1.1", "pluggy": "1.7.0", "iniconfig": "2.3.1",
            "packaging": "23.2", "pygments": "2.21.0"}


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        cwd=root, text=True, stderr=subprocess.PIPE,
    ).strip()


def commit(root):
    git(root, "add", ".")
    git(root, "commit", "-m", "synthetic fixture")
    return git(root, "rev-parse", "HEAD")


def repo(tmp_path, lock=LOCK):
    git(tmp_path, "init", "-q")
    (tmp_path / "source.md").write_text(
        "Jotarium: Q-2014\nReport: sol1\nRun python -m pytest.\n", encoding="utf-8"
    )
    if lock is not None:
        (tmp_path / "requirements-test.txt").write_text(lock, encoding="utf-8", newline="\n")
    commit(tmp_path)
    return tmp_path


def test_q2014_no_lock_cannot_authorize_unpinned_pytest(tmp_path):
    root = repo(tmp_path, None)
    prepared = cloud_brief.prepare(root / "source.md", "Q-2014")
    text = prepared.read_text(encoding="utf-8")
    assert "No tracked requirements-test.txt" in text
    assert "Do not install Python dependencies" in text
    assert "stop and report a setup blocker" in text


def test_python_lock_generates_exact_install_command(tmp_path):
    root = repo(tmp_path)
    prepared = cloud_brief.prepare(root / "source.md", "Q-2014")
    text = prepared.read_text(encoding="utf-8")
    assert "3.11.9" in text
    assert "--without-pip" in text
    assert "--no-deps --only-binary=:all:" in text
    assert "-r requirements-test.txt" in text
    assert hashlib.sha256(LOCK.encode()).hexdigest() in text
    assert "verify-environment" in text


@pytest.mark.parametrize("bad_lock", ["pytest\n", "# Python: 3.11.9\npytest>=9\n",
                                      "# Python: 3.11.9\npytest==9.1.1\n-r other.txt\n"])
def test_prepare_rejects_non_exact_or_indirect_lock(tmp_path, bad_lock):
    root = repo(tmp_path, bad_lock)
    with pytest.raises(ValueError, match="lock"):
        cloud_brief.prepare(root / "source.md", "Q-2014")


def invoke_gate(root, proof_path, brief_commit, result_commit, capsys, monkeypatch):
    monkeypatch.chdir(root)
    try:
        rc = main(["cloud", "worker", "verify-environment", "--task-id", "Q-2014",
                   "--brief-commit", brief_commit, "--result-commit", result_commit,
                   "--proof", str(proof_path)])
    except SystemExit as exc:
        rc = exc.code
    return rc, capsys.readouterr()


@pytest.mark.parametrize("change,expected", [
    ({"packages": {**PACKAGES, "requests": "2.32.5"}}, "extra"),
    ({"packages": {**PACKAGES, "pytest": "9.0.0"}}, "mismatch"),
    ({"packages": {name: v for name, v in PACKAGES.items() if name != "pygments"}}, "missing"),
    ({"lock_sha256": "0" * 64}, "lock"),
    ({"python": "3.12.16"}, "Python"),
    ({"isolated": False}, "isolated"),
    ({"commit": "0" * 40}, "commit"),
])
def test_python_result_gate_refuses_bad_proof(tmp_path, capsys, monkeypatch, change, expected):
    root = repo(tmp_path)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    brief_commit = commit(root)
    proof = {"version": 1, "task": "Q-2014", "commit": brief_commit,
             "python": "3.11.9", "platform": "linux", "isolated": True,
             "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(), "packages": PACKAGES}
    proof.update(change)
    path = root / "proof.json"
    path.write_text(json.dumps(proof), encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 1 and expected.lower() in output.err.lower()


def test_python_result_gate_accepts_exact_lock_and_refuses_missing_proof(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    brief_commit = commit(root)
    path = root / "proof.json"
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 1 and "proof" in output.err.lower()
    path.write_text(json.dumps({"version": 1, "task": "Q-2014", "commit": brief_commit,
                               "python": "3.11.9", "platform": "linux", "isolated": True,
                               "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(),
                               "packages": PACKAGES}), encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 0 and "verified" in output.out.lower()
