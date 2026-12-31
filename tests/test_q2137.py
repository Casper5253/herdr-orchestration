"""Q-2137: lock-derived Python setup and a fail-closed cloud result gate."""

import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from hx import cloud_brief, cloud_env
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
        ["git", "-c", "core.excludesFile=", "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", *args],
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
    assert "verify-result --kind python" in text


def test_locked_rerun_uses_verified_pyenv_31118_for_all_setup_steps(tmp_path):
    root = repo(tmp_path, LOCK.replace("3.11.9", "3.11.18"))
    text = cloud_brief.prepare(root / "source.md", "Q-2014").read_text(encoding="utf-8")
    assert 'locked_python="$HOME/.pyenv/versions/3.11.18/bin/python3.11"' in text
    assert 'test -x "$locked_python"' in text
    assert 'test "$("$locked_python" --version)" = "Python 3.11.18"' in text
    assert '"$locked_python" -m venv --without-pip' in text
    assert '"$locked_python" -m pip --isolated --python' in text
    assert "interpreter downloads" in text


@pytest.mark.parametrize("bad_lock", ["pytest\n", "# Python: 3.11.9\npytest>=9\n",
                                      "# Python: 3.11.9\npytest==9.1.1\n-r other.txt\n"])
def test_prepare_rejects_non_exact_or_indirect_lock(tmp_path, bad_lock):
    root = repo(tmp_path, bad_lock)
    with pytest.raises(ValueError, match="lock"):
        cloud_brief.prepare(root / "source.md", "Q-2014")


@pytest.fixture(scope="module")
def published_brief(tmp_path_factory):
    root = repo(tmp_path_factory.mktemp("published"))
    cloud_brief.prepare(root / "source.md", "Q-2014")
    return root, commit(root)


@pytest.fixture
def proof_repo(tmp_path, published_brief):
    seed, revision = published_brief
    return shutil.copytree(seed, tmp_path / "repo"), revision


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
    ({"packages": {**PACKAGES, "pip": "25.3"}}, "extra"),
    ({"packages": {**PACKAGES, "colorama": "0.4.6"}}, "extra"),
    ({"packages": {**PACKAGES, "pytest": "9.0.0"}}, "mismatch"),
    ({"packages": {name: v for name, v in PACKAGES.items() if name != "pygments"}}, "missing"),
    ({"lock_sha256": "0" * 64}, "lock"),
    ({"python": "3.12.16"}, "Python"),
    ({"isolated": False}, "isolated"),
    ({"commit": "0" * 40}, "commit"),
])
def test_python_result_gate_refuses_bad_proof(proof_repo, capsys, monkeypatch, change, expected):
    root, brief_commit = proof_repo
    proof = {"version": 1, "task": "Q-2014", "commit": brief_commit,
             "python": "3.11.9", "platform": "linux", "isolated": True,
             "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(), "packages": PACKAGES}
    proof.update(change)
    path = root / "proof.json"
    path.write_text(json.dumps(proof), encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 1 and expected.lower() in output.err.lower()


def test_python_result_gate_accepts_exact_lock_and_refuses_missing_proof(proof_repo, capsys, monkeypatch):
    root, brief_commit = proof_repo
    path = root / "proof.json"
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 1 and "proof" in output.err.lower()
    path.write_text(json.dumps({"version": 1, "task": "Q-2014", "commit": brief_commit,
                               "python": "3.11.9", "platform": "linux", "isolated": True,
                               "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(),
                               "packages": PACKAGES}), encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 0 and "verified" in output.out.lower()


def test_result_gate_refuses_missing_or_changed_committed_lock(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path, None)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    brief_without_lock = commit(root)
    path = root / "proof.json"
    path.write_text("{}", encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_without_lock, brief_without_lock, capsys, monkeypatch)
    assert rc == 1 and "missing authoritative" in output.err

    locked_root = tmp_path / "with-lock"
    locked_root.mkdir()
    root = repo(locked_root)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    brief_commit = commit(root)
    (root / "requirements-test.txt").write_text(LOCK.replace("9.1.1", "9.0.0"), encoding="utf-8", newline="\n")
    changed = commit(root)
    rc, output = invoke_gate(root, path, brief_commit, changed, capsys, monkeypatch)
    assert rc == 1 and "candidate Python test lock differs" in output.err


def test_gate_rejects_duplicate_inventory_key(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    brief_commit = commit(root)
    path = root / "proof.json"
    path.write_text('{"packages": {"pytest": "9.1.1", "pytest": "9.0.0"}}', encoding="utf-8")
    rc, output = invoke_gate(root, path, brief_commit, brief_commit, capsys, monkeypatch)
    assert rc == 1 and "malformed environment proof" in output.err


def test_capture_records_inventory_and_rejects_system_site_packages(tmp_path, monkeypatch):
    root = repo(tmp_path)
    candidate = git(root, "rev-parse", "HEAD")
    venv = root / ".artifacts/cloud-env/Q-2014"
    venv.mkdir(parents=True)
    cfg = venv / "pyvenv.cfg"
    cfg.write_text("include-system-site-packages = false\n", encoding="utf-8")
    lock = cloud_env.committed_lock(root, candidate)
    monkeypatch.setattr(cloud_brief, "repository_root", lambda _: root)
    monkeypatch.setattr(cloud_brief, "_git", lambda *_: candidate)
    monkeypatch.setattr(cloud_env, "committed_lock", lambda *_: lock)
    monkeypatch.setattr(cloud_env.sys, "prefix", str(venv))
    monkeypatch.setattr(cloud_env.sys, "platform", "linux")
    monkeypatch.setattr(cloud_env.sys, "version_info", (3, 11, 9))
    monkeypatch.setattr(cloud_env.importlib.metadata, "distributions", lambda: [
        SimpleNamespace(metadata={"Name": name}, version=version)
        for name, version in PACKAGES.items()
    ])
    assert cloud_env.capture("Q-2014")["packages"] == PACKAGES
    cfg.write_text("include-system-site-packages = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="isolated"):
        cloud_env.capture("Q-2014")


def test_legacy_published_brief_without_environment_is_refused(tmp_path):
    root = repo(tmp_path, None)
    path = root / cloud_brief.brief_path("Q-2014")
    path.parent.mkdir()
    path.write_text("Jotarium: Q-2014\nReport: sol1\nRun python -m pytest." +
                    cloud_brief._POLICY_HEADING + cloud_brief._policy() + "\n", encoding="utf-8")
    revision = commit(root)
    with pytest.raises(ValueError, match="environment"):
        cloud_brief.read_committed(cloud_brief.PublishedBrief("Q-2014", "", "", revision), root)


def test_published_no_lock_section_cannot_hide_actual_lock(tmp_path):
    root = repo(tmp_path, None)
    cloud_brief.prepare(root / "source.md", "Q-2014")
    (root / "requirements-test.txt").write_text(LOCK, encoding="utf-8", newline="\n")
    revision = commit(root)
    with pytest.raises(ValueError, match="environment lock contract"):
        cloud_brief.read_committed(cloud_brief.PublishedBrief("Q-2014", "", "", revision), root)


def invoke_result_gate(root, brief_commit, result_commit, kind, capsys, monkeypatch, proof=None):
    monkeypatch.chdir(root)
    args = ["cloud", "worker", "verify-result", "--task-id", "Q-2014", "--brief-commit", brief_commit,
            "--result-commit", result_commit, "--kind", kind]
    if proof is not None:
        args.extend(["--proof", str(proof)])
    try:
        rc = main(args)
    except SystemExit as exc:
        rc = exc.code
    return rc, capsys.readouterr()


def test_python_result_acceptance_requires_proof_and_rejects_transport_waiver(proof_repo, capsys, monkeypatch):
    root, revision = proof_repo
    rc, output = invoke_result_gate(root, revision, revision, "python", capsys, monkeypatch)
    assert rc == 1 and "proof" in output.err
    rc, output = invoke_result_gate(root, revision, revision, "transport-only", capsys, monkeypatch)
    assert rc == 1 and "kind" in output.err
    proof = root / "proof.json"
    data = {"version": 1, "task": "Q-2014", "commit": revision, "python": "3.11.9",
            "platform": "linux", "isolated": True, "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(),
            "packages": {**PACKAGES, "requests": "2.32.5"}}
    proof.write_text(json.dumps(data), encoding="utf-8")
    rc, output = invoke_result_gate(root, revision, revision, "python", capsys, monkeypatch, proof)
    assert rc == 1 and "extra" in output.err
    data["packages"] = PACKAGES
    proof.write_text(json.dumps(data), encoding="utf-8")
    rc, output = invoke_result_gate(root, revision, revision, "python", capsys, monkeypatch, proof)
    assert rc == 0 and "verified" in output.out


def test_transport_only_is_bound_to_read_receipt_and_cannot_accept_tests(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    (root / "source.md").write_text("Jotarium: Q-2014\nReport: sol1\nResult kind: transport-only\nRead the markers only.\n",
                                    encoding="utf-8")
    cloud_brief.prepare(root / "source.md", "Q-2014")
    revision = commit(root)
    rc, output = invoke_result_gate(root, revision, revision, "transport-only", capsys, monkeypatch)
    assert rc == 0 and "transport-only" in output.out
    rc, output = invoke_result_gate(root, revision, revision, "python", capsys, monkeypatch)
    assert rc == 1 and "kind" in output.err
    rc, output = invoke_result_gate(root, revision, "0" * 40, "transport-only", capsys, monkeypatch)
    assert rc == 1 and "commit" in output.err
