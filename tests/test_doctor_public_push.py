from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import doctor


HOOK_BYTES = b"echo reviewed guard\n"
REQUIRED_REPOSITORIES = [
    "herdr-orchestration",
    "agent-memory",
    "jotarium-website",
    "Casper5253.github.io",
]
EXPECTED_RULE = {
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
    "rules": [{"type": "creation"}],
}


def _write_fixture(tmp_path: Path) -> tuple[dict[str, Path], Path]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    (repo / "team").mkdir(parents=True)
    (repo / "hooks").mkdir(parents=True)
    (home / ".agents" / "hooks").mkdir(parents=True)
    (repo / "hooks" / "public_push_guard.py").write_bytes(HOOK_BYTES)
    (home / ".agents" / "hooks" / "public_push_guard.py").write_bytes(HOOK_BYTES)
    reference = {
        "version": 1,
        "hook": {"event": "pre-push", "command": "python -m public_push_guard"},
        "script_source": "hooks/public_push_guard.py",
        "allowed_branches": ["main"],
        "repositories": REQUIRED_REPOSITORIES,
        "main_only_rule": EXPECTED_RULE,
    }
    path = repo / "team" / "public-push-protection.json"
    path.write_text(json.dumps(reference), encoding="utf-8")
    return {"repo": repo, "home": home}, path


class FakeCommands:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.git_values = {
            "hook.public-guard.event": "pre-push",
            "hook.public-guard.command": "python -m public_push_guard",
        }
        self.repos_pages: dict[int, list[dict]] = {1: []}
        self.branches: dict[str, dict[int, list[dict]]] = {}
        self.rulesets: dict[str, dict[int, list[dict]]] = {}
        self.ruleset_details: dict[tuple[str, int], dict] = {}
        self.fail_on: tuple[str, ...] | None = None
        self.missing_gh = False
        self.invalid_json_on: str | None = None
        self.malformed_repo_row = False

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        if args[:2] == ["git", "config"]:
            key = args[-1]
            value = self.git_values.get(key)
            if value is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=value + "\n", stderr="")
        if args[:2] == ["gh", "api"]:
            if self.missing_gh:
                raise FileNotFoundError("gh")
            endpoint = args[2]
            if self.fail_on and endpoint.startswith(self.fail_on[0]):
                return SimpleNamespace(returncode=1, stdout="", stderr="fake api failure")
            if endpoint == "user":
                return self._json({"login": "me"})
            if endpoint.startswith("users/me/repos?"):
                if self.invalid_json_on == endpoint:
                    return SimpleNamespace(returncode=0, stdout="not json", stderr="")
                page = int(endpoint.rsplit("page=", 1)[1])
                rows = list(self.repos_pages.get(page, []))
                if self.malformed_repo_row and rows:
                    rows[0] = {"name": "incomplete"}
                return self._json(rows)
            for repo in set(self.branches) | set(self.rulesets):
                prefix = f"repos/{repo}/branches?"
                if endpoint.startswith(prefix):
                    page = int(endpoint.rsplit("page=", 1)[1])
                    return self._json(self.branches[repo].get(page, []))
                prefix = f"repos/{repo}/rulesets?"
                if endpoint.startswith(prefix):
                    page = int(endpoint.rsplit("page=", 1)[1])
                    return self._json(self.rulesets[repo].get(page, []))
                prefix = f"repos/{repo}/rulesets/"
                if endpoint.startswith(prefix):
                    ruleset_id = int(endpoint.rsplit("/", 1)[1])
                    detail = self.ruleset_details.get((repo, ruleset_id))
                    if detail is None:
                        return SimpleNamespace(returncode=1, stdout="", stderr="not found")
                    return self._json(detail)
            return SimpleNamespace(returncode=1, stdout="", stderr="unexpected endpoint")
        raise AssertionError(f"unexpected command: {args}")

    @staticmethod
    def _json(value) -> subprocess.CompletedProcess[str]:
        return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")


def _repo(name: str) -> dict:
    return {"name": name, "full_name": f"me/{name}", "owner": {"login": "me"}}


def _add_github_repo(fake: FakeCommands, name: str, *, rule: dict | None = None,
                     branches: list[str] | None = None) -> None:
    fake.repos_pages.setdefault(1, []).append(_repo(name))
    fake.branches[f"me/{name}"] = {1: [{"name": branch} for branch in (["main"] if branches is None else branches)]}
    fake.rulesets[f"me/{name}"] = {1: [{"id": 7}]}
    detail = dict(EXPECTED_RULE if rule is None else rule)
    detail.update({"id": 7, "name": "reviewed copy", "created_at": "volatile"})
    fake.ruleset_details[(f"me/{name}", 7)] = detail


def _add_reference_inventory(fake: FakeCommands) -> None:
    for name in REQUIRED_REPOSITORIES:
        _add_github_repo(fake, name)


def test_public_push_protection_healthy_fixture(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "ok"
    assert check["local"]["status"] == "ok"
    assert check["github"]["status"] == "ok"
    assert check["problems"] == []


def test_public_push_protection_changed_hook_command_and_script(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    fake.git_values["hook.public-guard.command"] = "python -m changed_guard"
    (roots["home"] / ".agents" / "hooks" / "public_push_guard.py").write_bytes(b"changed\n")
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    kinds = {row["kind"] for row in check["problems"]}
    assert "changed-hook-config" in kinds
    assert "changed-hook-script" in kinds


def test_public_push_protection_missing_hook_values_and_script(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    fake.git_values.clear()
    (roots["home"] / ".agents" / "hooks" / "public_push_guard.py").unlink()
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    kinds = {row["kind"] for row in check["problems"]}
    assert "missing-hook-config" in kinds
    assert "missing-hook-script" in kinds


def test_public_push_protection_inactive_rule_is_drift(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    inactive = dict(EXPECTED_RULE)
    inactive["enforcement"] = "evaluate"
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one", rule=inactive)

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    assert {row["kind"] for row in check["problems"]} == {"missing-main-only-rule"}


def test_public_push_protection_extra_public_branch_is_drift(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one", branches=["main", "feature"])

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    row = next(row for row in check["problems"] if row["kind"] == "extra-public-branch")
    assert row["repo"] == "me/one"
    assert row["branch"] == "feature"


def test_public_push_protection_paginates_inventory_and_branches(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    filler = [_repo(f"filler-{index}") for index in range(100)]
    fake.repos_pages = {1: filler, 2: [_repo("target")]}
    for item in filler:
        name = item["name"]
        fake.branches[f"me/{name}"] = {1: [{"name": "main"}]}
        fake.rulesets[f"me/{name}"] = {1: [{"id": 7}]}
        detail = dict(EXPECTED_RULE)
        detail["id"] = 7
        fake.ruleset_details[(f"me/{name}", 7)] = detail
    fake.branches["me/target"] = {
        1: [{"name": "main"}] + [{"name": f"extra-{index}"} for index in range(99)],
        2: [{"name": "extra-99"}],
    }
    fake.rulesets[f"me/target"] = {1: [{"id": 7}]}
    detail = dict(EXPECTED_RULE)
    detail["id"] = 7
    fake.ruleset_details[("me/target", 7)] = detail

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    calls = [call[2] for call in fake.calls if call[:2] == ["gh", "api"]]
    assert "users/me/repos?per_page=100&page=2" in calls
    assert "repos/me/target/branches?per_page=100&page=2" in calls
    assert any(row["kind"] == "extra-public-branch" for row in check["problems"])


def test_public_push_protection_missing_reference_is_unknown(tmp_path: Path) -> None:
    roots, reference = _write_fixture(tmp_path)
    reference.unlink()

    fake = FakeCommands()
    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "unknown"
    assert "team/public-push-protection.json" in check["missing"]
    assert [call for call in fake.calls if call[:2] == ["gh", "api"]] == []


def test_public_push_protection_incomplete_reference_is_unknown(tmp_path: Path) -> None:
    roots, reference = _write_fixture(tmp_path)
    data = json.loads(reference.read_text(encoding="utf-8"))
    del data["main_only_rule"]
    reference.write_text(json.dumps(data), encoding="utf-8")

    check = doctor._public_push_protection_check(roots, command_runner=FakeCommands(), network=True)

    assert check["status"] == "unknown"
    assert "reference active branch main_only_rule" in check["missing"]


def test_public_push_protection_incomplete_inventory_is_unknown(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    fake.malformed_repo_row = True
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "unknown"
    assert "incomplete inventory" in check["github"]["reason"]


def test_public_push_protection_invalid_inventory_json_is_unknown(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    endpoint = "users/me/repos?per_page=100&page=1"
    fake.invalid_json_on = endpoint
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "unknown"
    assert "invalid JSON" in check["github"]["reason"]


@pytest.mark.parametrize("failure", ["missing-gh", "repo-query", "branch-query", "ruleset-query"])
def test_public_push_protection_github_failures_are_unknown(tmp_path: Path, failure: str) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")
    if failure == "missing-gh":
        fake.missing_gh = True
    elif failure == "repo-query":
        fake.fail_on = ("users/me/repos",)
    elif failure == "branch-query":
        fake.fail_on = ("repos/me/one/branches",)
    else:
        fake.fail_on = ("repos/me/one/rulesets",)

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "unknown"
    assert check["github"]["status"] == "unknown"
    assert check["github"]["reason"]


def test_doctor_wires_public_push_protection_into_report_and_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    fake.git_values["hook.public-guard.event"] = "changed"
    _add_reference_inventory(fake)
    _add_github_repo(fake, "one")
    monkeypatch.setattr(doctor, "_check_workers", lambda policy, roots: {})
    monkeypatch.setattr(doctor, "_check_members",
                        lambda policy, roots, now: {"status": "ok", "members": {}})
    monkeypatch.setattr(doctor, "_scan_prose", lambda policy, roots: [])
    monkeypatch.setattr(doctor, "_installed_files", lambda roots: [])
    monkeypatch.setattr(doctor, "runtime",
                        types.SimpleNamespace(status=lambda repo: {"mode": "test", "status": "ok"}))
    monkeypatch.setattr(doctor, "_skill_eval_check",
                        lambda policy, roots: {"status": "ok", "missing": []})
    monkeypatch.setattr(doctor, "_skill_shadow_check",
                        lambda roots: {"status": "ok", "skills": []})
    monkeypatch.setattr(doctor, "_policy_references_check",
                        lambda policy, roots: {"status": "ok", "findings": [], "missing": []})
    monkeypatch.setattr(doctor, "_projects_check",
                        lambda policy: {"status": "ok", "offenders": []})
    monkeypatch.setattr(doctor, "_creator_names_check", lambda roots: {"status": "ok"})

    report = doctor.doctor({}, roots, command_runner=fake)

    assert report["public_push_protection"]["status"] == "drift"
    assert report["drift"] is True
    assert "public push protection: drift" in doctor._summary(report)


def test_allowed_branches_reference_must_be_exactly_main(tmp_path: Path) -> None:
    roots, reference = _write_fixture(tmp_path)
    data = json.loads(reference.read_text(encoding="utf-8"))
    data["allowed_branches"] = ["main", "release"]
    reference.write_text(json.dumps(data), encoding="utf-8")

    check = doctor._public_push_protection_check(roots, command_runner=FakeCommands(), network=True)

    assert check["status"] == "unknown"
    assert any("allowed_branches" in item and "exactly" in item for item in check["missing"])


def test_reference_must_name_the_known_public_repositories(tmp_path: Path) -> None:
    roots, reference = _write_fixture(tmp_path)
    data = json.loads(reference.read_text(encoding="utf-8"))
    data["repositories"].remove("agent-memory")
    reference.write_text(json.dumps(data), encoding="utf-8")

    check = doctor._public_push_protection_check(roots, command_runner=FakeCommands(), network=True)

    assert check["status"] == "unknown"
    assert any("repositories" in item and "agent-memory" in item for item in check["missing"])


def test_successfully_queried_empty_public_inventory_is_unknown(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "unknown"
    assert check["github"]["status"] == "unknown"
    assert "empty public inventory" in check["github"]["reason"]


def test_missing_and_additional_public_repositories_are_reported(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    for name in REQUIRED_REPOSITORIES:
        if name != "agent-memory":
            _add_github_repo(fake, name)
    _add_github_repo(fake, "new-public")

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    row = next(row for row in check["problems"] if row["kind"] == "missing-known-repository")
    assert row["repository"] == "agent-memory"
    assert "me/new-public" in check["github"]["additional_repositories"]
    assert f"repos/me/new-public/branches?per_page=100&page=1" in [
        call[2] for call in fake.calls if call[:2] == ["gh", "api"]
    ]


@pytest.mark.parametrize("branches,expected_kinds", [
    ([], {"missing-main-branch"}),
    (["wrong"], {"missing-main-branch", "extra-public-branch"}),
])
def test_empty_or_wrong_sole_public_branch_is_drift(
    tmp_path: Path, branches: list[str], expected_kinds: set[str]
) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    fake.branches["me/herdr-orchestration"] = {1: [{"name": branch} for branch in branches]}

    check = doctor._public_push_protection_check(roots, command_runner=fake, network=True)

    assert check["status"] == "drift"
    kinds = {row["kind"] for row in check["problems"] if row.get("repo") == "me/herdr-orchestration"}
    assert expected_kinds <= kinds


def test_plain_public_push_check_keeps_local_results_without_network(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)

    check = doctor._public_push_protection_check(roots, command_runner=fake)

    assert check["local"]["status"] == "ok"
    assert check["github"]["status"] == "unknown"
    assert "--ready" in check["github"]["reason"]
    assert [call for call in fake.calls if call[:2] == ["gh", "api"]] == []


def test_plain_doctor_with_a_valid_reference_does_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    monkeypatch.setattr(doctor, "_check_workers", lambda policy, roots: {})
    monkeypatch.setattr(doctor, "_check_members", lambda policy, roots, now: {"status": "ok", "members": {}})
    monkeypatch.setattr(doctor, "_scan_prose", lambda policy, roots: [])
    monkeypatch.setattr(doctor, "_installed_files", lambda roots: [])
    monkeypatch.setattr(doctor, "runtime", types.SimpleNamespace(status=lambda repo: {"mode": "test", "status": "ok"}))
    monkeypatch.setattr(doctor, "_skill_eval_check", lambda policy, roots: {"status": "ok", "missing": []})
    monkeypatch.setattr(doctor, "_skill_shadow_check", lambda roots: {"status": "ok", "skills": []})
    monkeypatch.setattr(doctor, "_policy_references_check", lambda policy, roots: {"status": "ok", "findings": [], "missing": []})
    monkeypatch.setattr(doctor, "_projects_check", lambda policy: {"status": "ok", "offenders": []})
    monkeypatch.setattr(doctor, "_creator_names_check", lambda roots: {"status": "ok"})

    report = doctor.doctor({}, roots, command_runner=fake)

    assert report["public_push_protection"]["github"]["status"] == "unknown"
    assert [call for call in fake.calls if call[:2] == ["gh", "api"]] == []


def test_ready_entry_point_runs_the_network_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    monkeypatch.setattr(doctor, "ready", lambda: {"ready": True, "missing": []})
    monkeypatch.setattr(doctor, "_roots", lambda: roots)
    monkeypatch.setattr(doctor, "_capture_command", fake)

    assert doctor.main(["--ready", "--json"]) == 0
    assert any(call[:2] == ["gh", "api"] for call in fake.calls)


class ConcurrentFakeCommands(FakeCommands):
    def __init__(self) -> None:
        super().__init__()
        import threading
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["gh", "api"] and args[2] != "user" and not args[2].startswith("users/me/repos?"):
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                import time
                time.sleep(0.05)
                return super().__call__(args)
            finally:
                with self.lock:
                    self.active -= 1
        return super().__call__(args)


def test_ready_network_checks_repositories_concurrently(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = ConcurrentFakeCommands()
    _add_reference_inventory(fake)

    check = doctor._public_push_protection_check(
        roots, command_runner=fake, network=True, deadline_seconds=10
    )

    assert check["status"] == "ok"
    assert fake.max_active >= 2


class BlockingFakeCommands(FakeCommands):
    def __init__(self) -> None:
        super().__init__()
        import threading
        self.entered_blocking_query = threading.Event()
        self.release = threading.Event()

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["gh", "api"] and "/branches?" in args[2]:
            self.entered_blocking_query.set()
            self.release.wait(2)
        return super().__call__(args)


def test_shared_deadline_is_unknown_without_waiting_for_unfinished_workers(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = BlockingFakeCommands()
    _add_reference_inventory(fake)

    import time
    start = time.monotonic()
    check = doctor._public_push_protection_check(
        roots, command_runner=fake, network=True, deadline_seconds=0.15
    )
    elapsed = time.monotonic() - start
    fake.release.set()

    assert elapsed < 1
    assert check["github"]["status"] == "unknown"
    assert "deadline" in check["github"]["reason"] or "timed out" in check["github"]["reason"]


def test_plain_main_entry_point_does_no_network_with_a_valid_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    monkeypatch.setattr(doctor, "_roots", lambda: roots)
    monkeypatch.setattr(doctor, "_capture_command", fake)
    monkeypatch.setattr(doctor, "_check_workers", lambda policy, roots: {})
    monkeypatch.setattr(doctor, "_check_members", lambda policy, roots, now: {"status": "ok", "members": {}})
    monkeypatch.setattr(doctor, "_scan_prose", lambda policy, roots: [])
    monkeypatch.setattr(doctor, "_installed_files", lambda roots: [])
    monkeypatch.setattr(doctor, "runtime", types.SimpleNamespace(status=lambda repo: {"mode": "test", "status": "ok"}))
    monkeypatch.setattr(doctor, "_skill_eval_check", lambda policy, roots: {"status": "ok", "missing": []})
    monkeypatch.setattr(doctor, "_skill_shadow_check", lambda roots: {"status": "ok", "skills": []})
    monkeypatch.setattr(doctor, "_policy_references_check", lambda policy, roots: {"status": "ok", "findings": [], "missing": []})
    monkeypatch.setattr(doctor, "_projects_check", lambda policy: {"status": "ok", "offenders": []})
    monkeypatch.setattr(doctor, "_creator_names_check", lambda roots: {"status": "ok"})

    assert doctor.main([]) == 0
    assert [call for call in fake.calls if call[:2] == ["gh", "api"]] == []


def test_ready_entry_point_preserves_confirmed_network_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots, _ = _write_fixture(tmp_path)
    fake = FakeCommands()
    _add_reference_inventory(fake)
    fake.branches["me/herdr-orchestration"] = {1: [{"name": "main"}, {"name": "extra"}]}
    monkeypatch.setattr(doctor, "ready", lambda: {"ready": True, "missing": []})
    monkeypatch.setattr(doctor, "_roots", lambda: roots)
    monkeypatch.setattr(doctor, "_capture_command", fake)

    assert doctor.main(["--ready", "--json"]) == 1


def test_shared_deadline_includes_initial_discovery(tmp_path: Path) -> None:
    roots, _ = _write_fixture(tmp_path)

    class SlowDiscovery(FakeCommands):
        def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["gh", "api"] and args[2] == "user":
                import time
                time.sleep(2)
            return super().__call__(args)

    import time
    start = time.monotonic()
    check = doctor._public_push_protection_check(
        roots, command_runner=SlowDiscovery(), network=True, deadline_seconds=0.15
    )
    elapsed = time.monotonic() - start

    assert elapsed < 1
    assert check["github"]["status"] == "unknown"
    assert "deadline" in check["github"]["reason"] or "timed out" in check["github"]["reason"]


def test_a_repository_is_judged_by_its_own_default_branch(tmp_path: Path) -> None:
    rows = [{"name": "main"}], [{"name": "master"}], [{"name": "master"}, {"name": "cloud/x"}]
    own = [doctor._repo_protection_problems("me/r", {"branches": [b["name"] for b in row], "rulesets": [EXPECTED_RULE]},
                                            EXPECTED_RULE, default)
           for row, default in zip(rows, ("main", "master", "master"))]
    assert own == [[], [], [{"kind": "extra-public-branch", "repo": "me/r", "branch": "cloud/x"}]]
