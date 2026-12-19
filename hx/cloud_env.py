"""Locked Python test setup and result verification for attached cloud workers."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

LOCK_PATH = "requirements-test.txt"
HEADING = "\n\n## Cloud Python environment\n"
NO_LOCK = (
    "No tracked requirements-test.txt. Do not install Python dependencies. "
    "If Python tests require dependencies, stop and report a setup blocker."
)
_PYTHON = re.compile(r"# Python: (\d+\.\d+\.\d+)")
_PIN = re.compile(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][A-Za-z0-9.!+_-]*)(?:\s*;\s*sys_platform == "win32")?')
_OID = re.compile(r"[a-f0-9]{40}")
_TASK = re.compile(r"Q-[0-9]+")
RESULT_KINDS = ("python", "transport-only", "non-python")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class TestLock:
    python: str
    digest: str
    packages: dict[str, str]
    windows: dict[str, str]


def parse_lock(text: str) -> TestLock:
    rows = text.splitlines()
    header = _PYTHON.fullmatch(rows[0]) if rows else None
    if not header:
        raise ValueError("Python test lock must declare an exact Python version")
    packages: dict[str, str] = {}
    windows: dict[str, str] = {}
    for raw in rows[1:]:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pin = _PIN.fullmatch(line)
        if not pin:
            raise ValueError("Python test lock must contain exact pins, no options or indirect requirements")
        name, version = canonical(pin[1]), pin[2]
        if name in packages or name in windows:
            raise ValueError(f"duplicate Python test lock package: {name}")
        target = windows if ";" in line else packages
        target[name] = version
    if not packages:
        raise ValueError("Python test lock has no Linux packages")
    return TestLock(header[1], hashlib.sha256(text.encode("utf-8")).hexdigest(), packages, windows)


def committed_lock(cwd: Path, revision: str) -> TestLock | None:
    from hx.cloud_brief import _git

    row = _git(cwd, "ls-tree", revision, "--", LOCK_PATH).strip()
    if not row:
        return None
    match = re.fullmatch(r"100644 blob ([a-f0-9]{40})\trequirements-test\.txt", row)
    if not match:
        raise ValueError("Python test lock must be an ordinary tracked file")
    text = _git(cwd, "show", f"{revision}:{LOCK_PATH}")
    data = text.encode("utf-8")
    # The text runner normalizes newlines. Refuse lock blobs that do not match
    # those exact UTF-8 bytes, so the generated SHA256 is the actual lock hash.
    if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != match[1]:
        raise ValueError("Python test lock must use exact UTF-8 LF bytes")
    return parse_lock(text)


def result_kind(text: str, lock: TestLock | None) -> str:
    source = text.split(HEADING, 1)[0]
    declarations = re.findall(r"(?im)^\s*Result kind\s*:\s*([^\r\n]+)", source)
    if not declarations:
        return "python" if lock else "non-python"
    if len(declarations) != 1 or declarations[0].strip() not in RESULT_KINDS:
        raise ValueError("brief must declare exactly one supported result kind")
    return declarations[0].strip()


def section(lock: TestLock | None, task: str, kind: str | None = None) -> str:
    if not _TASK.fullmatch(task):
        raise ValueError("Python environment requires an exact Q-number")
    kind = kind or result_kind("", lock)
    if kind not in RESULT_KINDS:
        raise ValueError("invalid cloud result kind")
    heading = HEADING + f"Expected result kind: {kind}.\n"
    if lock is None:
        return heading + NO_LOCK
    if kind != "python":
        return (heading + f"Authoritative tracked lock: {LOCK_PATH}, SHA256 {lock.digest}; Python {lock.python}.\n"
                "This brief does not authorize Python dependency installation or a Python test result. "
                "A transport-only receipt verifies the read of the published brief, with no implementation or test claim.")
    venv = f".artifacts/cloud-env/{task}"
    interpreter = "python" + ".".join(lock.python.split(".")[:2])
    version = ",".join(lock.python.split("."))
    python = f"{venv}/bin/python"
    return (
        heading + f"Authoritative tracked lock: {LOCK_PATH}, SHA256 {lock.digest}; Python {lock.python}.\n"
        "Only if Python tests are required, use this exact setup in a fresh Linux venv. "
        "If the interpreter, lock, pip or a wheel is unavailable, stop and report a setup blocker. "
        "No alternative installs, dependency resolution, bootstrap upgrades or interpreter downloads.\n"
        "```sh\n"
        f'locked_python="$HOME/.pyenv/versions/{lock.python}/bin/{interpreter}"\n'
        'test -x "$locked_python" && \\\n'
        f'test "$("$locked_python" --version)" = "Python {lock.python}" && \\\n'
        '"$locked_python" --version && \\\n'
        f"test ! -e {venv} && test ! -L {venv} && \\\n"
        f"printf '%s  %s\\n' {lock.digest} {LOCK_PATH} | sha256sum -c - && \\\n"
        f"\"$locked_python\" -c 'import sys; assert sys.version_info[:3] == ({version})' && \\\n"
        f'"$locked_python" -m venv --without-pip {venv} && \\\n'
        f'"$locked_python" -m pip --isolated --python {python} install --no-deps --only-binary=:all: '
        f"--disable-pip-version-check --no-input -r {LOCK_PATH}\n"
        "```\n"
        f"Run Python tests with `{python}`, including the final checks. "
        f"After the final candidate commit, run `{python} -m hx.cloud_env capture --task-id {task}` "
        "and return the exact JSON proof along with the test result. "
        "The pod lead must pass `hx cloud worker verify-result --kind python` against the published brief commit "
        "and exact candidate commit before accepting any Python test result."
    )


def _check_inventory(lock: TestLock, packages: object) -> None:
    if not isinstance(packages, dict) or any(
        not isinstance(name, str) or name != canonical(name) or not isinstance(version, str)
        for name, version in packages.items()
    ):
        raise ValueError("environment proof has an invalid package inventory")
    extra = sorted(packages.keys() - lock.packages.keys())
    missing = sorted(lock.packages.keys() - packages.keys())
    mismatch = sorted(name for name, version in lock.packages.items()
                      if name in packages and packages[name] != version)
    if extra or missing or mismatch:
        raise ValueError(f"environment proof package mismatch: extra={extra}, missing={missing}, mismatch={mismatch}")


def _validate_proof(lock: TestLock, proof: object, task: str, commit: str) -> None:
    if not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1:
        raise ValueError("missing or malformed environment proof")
    if proof.get("task") != task or proof.get("commit") != commit:
        raise ValueError("environment proof task or commit mismatch")
    if proof.get("python") != lock.python or proof.get("platform") != "linux":
        raise ValueError("environment proof Python version or platform mismatch")
    if proof.get("isolated") is not True:
        raise ValueError("environment proof is not an isolated venv")
    if proof.get("lock_sha256") != lock.digest:
        raise ValueError("environment proof lock digest mismatch")
    _check_inventory(lock, proof.get("packages"))


def verify_environment(task: str, brief_commit: str, result_commit: str, proof_path: Path,
                       cwd: Path | None = None) -> None:
    from hx import cloud_brief

    if not _TASK.fullmatch(task) or not _OID.fullmatch(brief_commit) or not _OID.fullmatch(result_commit):
        raise ValueError("environment proof requires an exact task and full commit SHAs")
    root = cloud_brief.repository_root(cwd or Path.cwd())
    lock = committed_lock(root, brief_commit)
    if lock is None:
        raise ValueError("missing authoritative Python test lock in published brief commit")
    brief = cloud_brief.read_committed(cloud_brief.PublishedBrief(task, "", "", brief_commit), root)
    if result_kind(brief, lock) != "python":
        raise ValueError("published brief result kind does not authorize Python proof")
    suffix = section(lock, task, "python") + cloud_brief._POLICY_HEADING + cloud_brief._policy()
    if not brief.rstrip().endswith(suffix):
        raise ValueError("published brief has no matching locked Python environment contract")
    if committed_lock(root, result_commit) != lock:
        raise ValueError("candidate Python test lock differs from the published lock")
    try:
        proof = json.loads(proof_path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
    except (OSError, ValueError) as exc:
        raise ValueError("missing or malformed environment proof") from exc
    _validate_proof(lock, proof, task, result_commit)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate key in environment proof")
        result[name] = value
    return result


def capture(task: str) -> dict:
    from hx import cloud_brief

    if not _TASK.fullmatch(task):
        raise ValueError("environment proof requires an exact Q-number")
    root = cloud_brief.repository_root(Path.cwd())
    commit = cloud_brief._git(root, "rev-parse", "HEAD").strip()
    lock = committed_lock(root, commit)
    if lock is None:
        raise ValueError("missing authoritative Python test lock")
    actual = (root / LOCK_PATH).read_bytes()
    if hashlib.sha256(actual).hexdigest() != lock.digest:
        raise ValueError("checked-out Python test lock differs from the committed lock")
    venv = (root / ".artifacts" / "cloud-env" / task).resolve()
    cfg = venv / "pyvenv.cfg"
    isolated = (venv.is_relative_to(root.resolve()) and Path(sys.prefix).resolve() == venv and sys.prefix != sys.base_prefix
                and cfg.is_file() and any(line.strip().lower() == "include-system-site-packages = false"
                                          for line in cfg.read_text(encoding="utf-8").splitlines()))
    packages: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        name = canonical(distribution.metadata["Name"])
        if name in packages:
            raise ValueError(f"duplicate installed Python distribution: {name}")
        packages[name] = distribution.version
    proof = {"version": 1, "task": task, "commit": commit,
             "python": ".".join(map(str, sys.version_info[:3])), "platform": sys.platform,
             "isolated": isolated, "lock_sha256": lock.digest, "packages": packages}
    _validate_proof(lock, proof, task, commit)
    return proof


def verify_command(task: str, brief_commit: str, result_commit: str, proof: str) -> int:
    verify_environment(task, brief_commit, result_commit, Path(proof))
    print(f"Python environment verified for {task} at {result_commit}")
    return 0


def verify_result_command(task: str, brief_commit: str, result_commit: str, kind: str, proof: str | None) -> int:
    from hx import cloud_brief

    if not _TASK.fullmatch(task) or not _OID.fullmatch(brief_commit) or not _OID.fullmatch(result_commit):
        raise ValueError("cloud result requires an exact task and full commit SHAs")
    root = cloud_brief.repository_root(Path.cwd())
    brief = cloud_brief.read_committed(cloud_brief.PublishedBrief(task, "", "", brief_commit), root)
    lock = committed_lock(root, brief_commit)
    if kind != result_kind(brief, lock):
        raise ValueError("cloud result kind does not match the published brief")
    if kind == "python":
        if not proof:
            raise ValueError("Python result requires environment proof")
        verify_environment(task, brief_commit, result_commit, Path(proof), root)
    else:
        if proof:
            raise ValueError("non-Python result cannot claim Python environment proof")
        if kind == "transport-only" and result_commit != brief_commit:
            raise ValueError("transport-only receipt must name the exact published brief commit")
        if cloud_brief._git(root, "rev-parse", "--verify", f"{result_commit}^{{commit}}").strip() != result_commit:
            raise ValueError("cloud result commit could not be verified")
    print(f"Cloud {kind} result evidence verified for {task} at {result_commit}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture the Python cloud venv inventory")
    parser.add_argument("action", choices=["capture"])
    parser.add_argument("--task-id", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(capture(args.task_id), sort_keys=True))
    except (OSError, ValueError) as exc:
        print(f"Python environment proof refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
