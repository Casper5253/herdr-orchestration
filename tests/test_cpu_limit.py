from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cpu_limit", ROOT / "team" / "cpu_limit.py")
cpu_limit = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cpu_limit
spec.loader.exec_module(cpu_limit)


class FakeDriver:
    def __init__(self, *, fail_rate=False, fail_assign=False):
        self.fail_rate = fail_rate
        self.fail_assign = fail_assign
        self.jobs = {}
        self.rates = {}
        self.assigned = {}
        self.closed = []
        self.terminated = []
        self.next_handle = 100

    def create_or_open_job(self, name):
        handle = self.next_handle
        self.next_handle += 1
        self.jobs[handle] = name
        self.assigned.setdefault(handle, set())
        return handle

    def open_existing_job(self, name, access=4):
        for handle, existing in self.jobs.items():
            if existing == name:
                return handle
        raise OSError(2, "job not found")

    def set_cpu_rate(self, handle, units):
        if self.fail_rate:
            raise OSError(50, "not supported")
        self.rates[handle] = units

    def open_process(self, pid, access):
        return 500 + pid

    def assign(self, job, process):
        if self.fail_assign:
            raise OSError(5, "access denied")
        self.assigned[job].add(process - 500)

    def is_in_job(self, job, process):
        return process - 500 in self.assigned.get(job, set())

    def is_in_any_job(self, process):
        return bool(getattr(self, "any_job", False))

    def close_handle(self, handle):
        self.closed.append(handle)


class FakeStdin(io.BytesIO):
    def __init__(self, driver, pid):
        super().__init__()
        self.driver = driver
        self.pid = pid
        self.released = False

    def write(self, data):
        self.released = True
        self.release_inside = any(self.pid in pids for pids in self.driver.assigned.values())
        return len(data)

    def flush(self):
        pass


class FakePopen:
    next_pid = 40

    def __init__(self, command, driver, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.pid = FakePopen.next_pid
        FakePopen.next_pid += 1
        self.stdin = FakeStdin(driver, self.pid)
        self.returncode = None
        self.terminated = False

    def terminate(self):
        self.terminated = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def positive_job_driver(*pids):
    driver = FakeDriver()
    handle = driver.create_or_open_job(cpu_limit.TEAM_JOB_NAME)
    driver.assigned[handle].update(pids)
    return driver


def empty_terminal_runner(command, **kwargs):
    class Completed:
        returncode = 0
        stdout = json.dumps({"terminals": []})
    return Completed()


def test_shared_job_is_one_named_hard_cap_at_70_percent():
    driver = FakeDriver()

    job = cpu_limit.ensure_shared_job(driver=driver)
    assert job.name == cpu_limit.TEAM_JOB_NAME
    assert driver.rates[job.handle] == 7000


def test_start_assigns_the_real_paused_command_before_resume(tmp_path):
    driver = FakeDriver()
    starts = []
    resumed = []

    def popen(command, **kwargs):
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    def resumer(process):
        assert any(process.pid in pids for pids in driver.assigned.values())
        assert list(tmp_path.glob("*.json")), "the inside receipt must exist before resume"
        resumed.append(process.pid)

    result = cpu_limit.start_in_shared_job(
        ["python", "-c", "print(1)"], tmp_path,
        driver=driver, popen=popen, resumer=resumer)

    assert result.status == "inside"
    assert starts[0].command == ["python", "-c", "print(1)"]
    assert starts[0].kwargs["creationflags"] == cpu_limit.CREATE_SUSPENDED | cpu_limit.CREATE_BREAKAWAY_FROM_JOB
    assert "stdin" not in starts[0].kwargs
    assert resumed == [result.pid]
    assert result.pid == starts[0].pid
    assert result.breakaway is True
    record = json.loads(result.record_path.read_text(encoding="utf-8"))
    assert record["pid"] == result.pid
    assert record["status"] == "inside"
    assert record["breakaway"] is True
    assert "release" not in record
    assert "outermost" not in record


def test_breakaway_refusal_is_reported_and_the_agent_is_still_resumed(tmp_path):
    driver = FakeDriver()
    starts = []
    resumed = []

    def popen(command, **kwargs):
        if kwargs.get("creationflags") == cpu_limit.CREATE_SUSPENDED | cpu_limit.CREATE_BREAKAWAY_FROM_JOB:
            raise OSError(87, "invalid parameter")
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    result = cpu_limit.start_in_shared_job(
        ["python"], tmp_path, driver=driver, popen=popen,
        resumer=lambda process: resumed.append(process.pid))

    assert result.status == "inside"
    assert result.breakaway is False
    assert starts[0].kwargs["creationflags"] == cpu_limit.CREATE_SUSPENDED
    assert "CREATE_BREAKAWAY_FROM_JOB refused" in result.warning
    assert resumed == [result.pid]


def test_assignment_refusal_resumes_the_agent_unlimited_with_one_warning(tmp_path):
    driver = FakeDriver(fail_assign=True)
    starts = []
    resumed = []

    def popen(command, **kwargs):
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    result = cpu_limit.start_in_shared_job(
        ["python"], tmp_path, driver=driver, popen=popen,
        resumer=lambda process: resumed.append(process.pid))

    assert result.status == "unlimited"
    assert "resumed without the shared CPU limit" in result.warning
    assert resumed == [result.pid]
    assert starts[0].terminated is False


def test_resume_failure_ends_the_paused_agent_instead_of_leaving_it(tmp_path):
    driver = FakeDriver()
    starts = []

    def popen(command, **kwargs):
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    def fail_resume(process):
        raise OSError("resume failed")

    with pytest.raises(OSError, match="resume failed"):
        cpu_limit.start_in_shared_job(["python"], tmp_path, driver=driver, popen=popen, resumer=fail_resume)

    assert starts[0].terminated is True
    assert starts[0].returncode == -9


def test_start_still_runs_with_a_clear_warning_when_the_limit_cannot_be_set(tmp_path):
    driver = FakeDriver(fail_rate=True)
    starts = []

    def popen(command, **kwargs):
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    result = cpu_limit.start_in_shared_job(["python", "-c", "print(1)"], tmp_path, driver=driver, popen=popen)

    assert result.status == "unlimited"
    assert "CPU limit unavailable" in result.warning
    assert "unlimited" in result.warning
    assert starts[0].command == ["python", "-c", "print(1)"]
    record = json.loads(result.record_path.read_text(encoding="utf-8"))
    assert record["status"] == "unlimited"


def test_existing_process_assignment_failure_is_visible_and_never_kills(tmp_path):
    driver = FakeDriver(fail_assign=True)
    job = cpu_limit.ensure_shared_job(driver=driver)

    result = cpu_limit.assign_existing_process(123, job)

    assert result.status == "outside"
    assert result.error == 5
    assert driver.terminated == []


def test_membership_list_covers_a_tree_and_never_turns_unknown_into_inside():
    rows = {
        1: cpu_limit.ProcessRow(1, 0, "root.exe"),
        2: cpu_limit.ProcessRow(2, 1, "child.exe"),
        3: cpu_limit.ProcessRow(3, 2, "grandchild.exe"),
        4: cpu_limit.ProcessRow(4, 0, "other.exe"),
    }

    def probe(pid):
        return {1: "inside", 2: "outside", 3: "unknown"}[pid]

    listed = cpu_limit.list_tree_memberships(rows, 1, probe)

    assert [row.pid for row in listed] == [1, 2, 3]
    assert [row.status for row in listed] == ["inside", "outside", "unknown"]
    assert all(row.root_pid == 1 for row in listed)


def test_creator_host_programs_are_named_as_exclusions():
    assert cpu_limit.is_excluded_process("herdr-app.exe")
    assert cpu_limit.is_excluded_process("Jotarium.exe")
    assert cpu_limit.is_excluded_process("Code.exe")
    assert not cpu_limit.is_excluded_process("codex.exe")


def test_record_write_failure_terminates_the_paused_agent_and_never_resumes(tmp_path, monkeypatch):
    driver = FakeDriver()
    starts = []
    resumed = []

    def popen(command, **kwargs):
        process = FakePopen(command, driver, **kwargs)
        starts.append(process)
        return process

    def fail_record(state_dir, record, record_path=None):
        raise OSError(5, "record write denied")

    monkeypatch.setattr(cpu_limit, "write_start_record", fail_record)
    with pytest.raises(OSError):
        cpu_limit.start_in_shared_job(
            ["python", "-c", "print(1)"], tmp_path,
            driver=driver, popen=popen, resumer=lambda process: resumed.append(process.pid))

    assert starts[0].terminated is True
    assert resumed == []
    assert driver.closed


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_the_real_command_is_the_direct_child_without_a_python_bootstrap(tmp_path):
    result = cpu_limit.start_in_shared_job(
        [sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
    try:
        row = cpu_limit.process_snapshot()[result.pid]
        assert row.parent_pid == os.getpid()
        assert row.pid == result.pid
    finally:
        result.process.terminate()
        result.process.wait(timeout=5)
        result.close_job()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_real_started_descendant_is_inside_after_the_starting_program_exits(tmp_path):
    child = tmp_path / "child.py"
    marker = tmp_path / "marker.json"
    child.write_text(
        "import ctypes, json, os, time\n"
        "from ctypes import wintypes\n"
        "kernel = ctypes.WinDLL('kernel32', use_last_error=True)\n"
        "kernel.OpenJobObjectW.restype = wintypes.HANDLE\n"
        "kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]\n"
        "kernel.GetCurrentProcess.restype = wintypes.HANDLE\n"
        "kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]\n"
        "job = kernel.OpenJobObjectW(4, False, r'Local\\HerdrTeamCpuLimit')\n"
        "inside = wintypes.BOOL()\n"
        "ok = kernel.IsProcessInJob(kernel.GetCurrentProcess(), job, ctypes.byref(inside))\n"
        f"open({str(marker)!r}, 'w').write(json.dumps({{'pid': os.getpid(), 'ok': bool(ok), 'inside': bool(inside.value)}}))\n"
        "time.sleep(20)\n",
        encoding="utf-8",
    )
    parent = (
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, {str(child)!r}])\n"
    )

    result = cpu_limit.start_in_shared_job([sys.executable, "-c", parent], tmp_path)
    assert result.status == "inside"
    deadline = time.time() + 8
    while time.time() < deadline and not marker.exists():
        time.sleep(0.05)
    assert marker.exists()
    evidence = json.loads(marker.read_text(encoding="utf-8"))
    child_pid = evidence.pop("pid")
    try:
        assert evidence == {"ok": True, "inside": True}
        assert result.process.wait(timeout=5) is not None
    finally:
        os.kill(child_pid, 9)


def test_hc_team_roots_use_labels_and_reject_unreadable_inventory():
    terminals = [
        {"address": "t1", "pid": 11, "labels": {"team": "dev", "role": "sol1"}},
        {"address": "t2", "pid": 12, "labels": {"team": "dev", "role": "sol2"}},
        {"address": "t3", "pid": 13, "labels": {"team": "other", "role": "sol1"}},
        {"address": "bad", "pid": 0, "labels": {"team": "dev", "role": "bad"}},
    ]

    roots = cpu_limit.team_terminal_roots(terminals, "dev")

    assert roots == {
        11: {"address": "t1", "role": "sol1"},
        12: {"address": "t2", "role": "sol2"},
    }


def test_inventory_lists_team_trees_and_excluded_host_programs_separately():
    rows = {
        11: cpu_limit.ProcessRow(11, 0, "powershell.exe"),
        21: cpu_limit.ProcessRow(21, 11, "codex.exe"),
        22: cpu_limit.ProcessRow(22, 21, "node.exe"),
        30: cpu_limit.ProcessRow(30, 0, "herdr-app.exe"),
        31: cpu_limit.ProcessRow(31, 0, "Jotarium.exe"),
    }
    terminals = [{"address": "t1", "pid": 11, "labels": {"team": "dev", "role": "sol1"}}]

    def probe(pid):
        return {11: "inside", 21: "inside", 22: "outside", 30: "outside", 31: "unknown"}[pid]

    inventory = cpu_limit.build_inventory(rows, terminals, "dev", probe)

    assert [row["pid"] for row in inventory["team"]] == [11, 21, 22]
    assert [row["status"] for row in inventory["team"]] == ["inside", "inside", "outside"]
    assert {row["name"]: row["status"] for row in inventory["excluded"]} == {
        "herdr-app.exe": "outside",
        "Jotarium.exe": "unknown",
    }


def test_complete_list_combines_team_records_exclusions_and_read_errors(tmp_path, monkeypatch):
    driver = FakeDriver()
    driver.assigned[next(iter(driver.assigned), 0)] = set()
    record = {
        "version": 1, "pid": 40, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None,
        "process_created_ms": 123,
    }
    cpu_limit.write_start_record(tmp_path, record)
    monkeypatch.setattr(cpu_limit, "process_start_ms", lambda pid: 123 if pid == 40 else None)
    rows = {
        11: cpu_limit.ProcessRow(11, 0, "powershell.exe"),
        40: cpu_limit.ProcessRow(40, 0, "python.exe"),
        41: cpu_limit.ProcessRow(41, 40, "python.exe"),
        30: cpu_limit.ProcessRow(30, 0, "herdr-app.exe"),
    }
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)

    class Completed:
        def __init__(self, stdout):
            self.stdout = stdout
            self.returncode = 0

    def runner(command, **kwargs):
        if command == ["hc", "ls", "--json"]:
            return Completed(json.dumps({"terminals": [{"address": "t1", "state": "live"}]}))
        if command == ["hc", "get", "t1", "--json"]:
            return Completed(json.dumps({
                "address": "t1", "state": "live", "pid": 11,
                "labels": {"team": "dev", "role": "sol1"}}))
        raise AssertionError(command)

    result = cpu_limit.list_team_and_records(
        tmp_path, team="dev", driver=driver, runner=runner)

    assert [row["pid"] for row in result["team"]] == [11]
    assert [row["pid"] for row in result["recorded"]] == [40, 41]
    assert [row["pid"] for row in result["excluded"]] == [30]
    assert result["inventory_error"] is None


def test_read_hc_terminals_enriches_live_list_rows_with_get_details():
    calls = []

    class Completed:
        def __init__(self, stdout, code=0):
            self.stdout = stdout
            self.returncode = code

    def runner(command, **kwargs):
        calls.append(command)
        if command == ["hc", "ls", "--json"]:
            return Completed(json.dumps({"terminals": [
                {"address": "t1", "state": "live"},
                {"address": "t2", "state": "finished"},
            ]}))
        if command == ["hc", "get", "t1", "--json"]:
            return Completed(json.dumps({
                "address": "t1", "pid": 11, "labels": {"team": "dev", "role": "sol1"}}))
        raise AssertionError(command)

    terminals = cpu_limit.read_hc_terminals(runner)

    assert terminals == [{"address": "t1", "pid": 11, "labels": {"team": "dev", "role": "sol1"}}]
    assert calls == [["hc", "ls", "--json"], ["hc", "get", "t1", "--json"]]


def test_uncapped_surrounding_job_is_not_a_warning(tmp_path):
    driver = FakeDriver()
    driver.any_job = True
    driver.own_job_cpu_rate = lambda: (0, 0)

    def popen(command, **kwargs):
        return FakePopen(command, driver, **kwargs)

    result = cpu_limit.start_in_shared_job(
        ["python", "-c", "print(1)"], tmp_path, driver=driver, popen=popen,
        resumer=lambda process: None)

    assert result.status == "inside"
    assert result.warning is None


def test_cpu_capped_surrounding_job_is_the_only_nesting_warning(tmp_path):
    driver = FakeDriver()
    driver.any_job = True
    driver.own_job_cpu_rate = lambda: (cpu_limit.CPU_RATE_ENABLE | cpu_limit.CPU_RATE_HARD_CAP, 4500)

    def popen(command, **kwargs):
        return FakePopen(command, driver, **kwargs)

    result = cpu_limit.start_in_shared_job(
        ["python", "-c", "print(1)"], tmp_path, driver=driver, popen=popen,
        resumer=lambda process: None)

    assert result.status == "inside"
    assert "surrounding job has its own CPU cap" in result.warning
    assert "outermost" not in result.warning


def test_read_only_list_never_creates_the_job_and_absent_job_is_unknown(tmp_path, monkeypatch):
    driver = FakeDriver()
    driver.created_names = []
    original_create = driver.create_or_open_job

    def create(name):
        driver.created_names.append(name)
        return original_create(name)

    driver.create_or_open_job = create
    rows = {30: cpu_limit.ProcessRow(30, 0, "herdr-app.exe")}
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)

    def runner(command, **kwargs):
        class Completed:
            returncode = 0
            stdout = json.dumps({"terminals": []})
        return Completed()

    result = cpu_limit.list_team_and_records(tmp_path, driver=driver, runner=runner)

    assert driver.created_names == []
    assert result["job_status"] == "absent"
    assert result["excluded"][0]["status"] == "unknown"



@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_named_job_reopens_while_a_started_tree_is_alive(tmp_path):
    result = cpu_limit.start_in_shared_job(
        [sys.executable, "-c", "import time; time.sleep(20)"], tmp_path)
    try:
        driver = cpu_limit.Win32JobDriver()
        handle = driver.open_existing_job(cpu_limit.TEAM_JOB_NAME)
        driver.close_handle(handle)
    finally:
        rows = cpu_limit.process_snapshot()
        for pid in [row.pid for row in rows.values() if row.parent_pid == result.pid] + [result.pid]:
            try:
                os.kill(pid, 9)
            except OSError:
                pass


def test_hc_json_is_decoded_as_utf8():
    payload = json.dumps({"terminals": [{"address": "té", "state": "live"}]}).encode("utf-8")
    detail = json.dumps({"address": "té", "state": "live", "pid": 11,
                         "labels": {"team": "dev", "role": "solé"}}).encode("utf-8")
    class Completed:
        returncode = 0
        def __init__(self, out): self.stdout = out
    def runner(command, **kwargs):
        return Completed(payload if command[1] == "ls" else detail)
    rows = cpu_limit.read_hc_terminals(runner)
    assert rows[0]["labels"]["role"] == "solé"


def test_job_access_denied_is_inaccessible_not_absent(tmp_path, monkeypatch):
    class DeniedDriver(FakeDriver):
        def open_existing_job(self, name, access=4):
            raise OSError(5, "access denied")
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: {})
    def runner(command, **kwargs):
        class Completed:
            returncode = 0
            stdout = json.dumps({"terminals": []})
        return Completed()
    result = cpu_limit.list_team_and_records(tmp_path, driver=DeniedDriver(), runner=runner)
    assert result["job_status"] == "inaccessible"
    assert result["job_error"] == 5


def test_stale_record_does_not_claim_an_unrelated_reused_pid(tmp_path, monkeypatch):
    cpu_limit.write_start_record(tmp_path, {"version": 1, "pid": 7, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None,
        "process_created_ms": 123})
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: {7: cpu_limit.ProcessRow(7, 0, "unrelated.exe")})
    monkeypatch.setattr(cpu_limit, "process_start_ms", lambda pid: 456)
    result = cpu_limit.list_team_and_records(tmp_path, driver=FakeDriver(), runner=empty_terminal_runner)
    assert result["recorded"] == []
    assert result["unresolved"] == []


def unproven_rows(result):
    return result["unresolved"]


def test_missing_saved_creation_time_is_unknown_even_with_positive_job_membership(tmp_path, monkeypatch):
    cpu_limit.write_start_record(tmp_path, {"version": 1, "pid": 7, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None})
    rows = {7: cpu_limit.ProcessRow(7, 0, "python.exe"),
            8: cpu_limit.ProcessRow(8, 7, "python.exe")}
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)
    monkeypatch.setattr(cpu_limit, "process_start_ms", lambda pid: 123)

    result = cpu_limit.list_team_and_records(
        tmp_path, driver=positive_job_driver(7, 8), runner=empty_terminal_runner)

    assert result["recorded"] == []
    assert [row["pid"] for row in unproven_rows(result)] == [7, 8]
    assert [row["status"] for row in unproven_rows(result)] == ["unknown", "unknown"]
    assert all("unproven origin" in row["why"] for row in unproven_rows(result))
    assert any("missing saved creation time" in row["why"] for row in unproven_rows(result))
    assert all("started through cpu_limit record" not in row["why"] for row in unproven_rows(result))


def test_unreadable_current_creation_time_is_unknown_even_with_positive_job_membership(tmp_path, monkeypatch):
    cpu_limit.write_start_record(tmp_path, {"version": 1, "pid": 7, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None,
        "process_created_ms": 123})
    rows = {7: cpu_limit.ProcessRow(7, 0, "python.exe"),
            8: cpu_limit.ProcessRow(8, 7, "python.exe")}
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)
    monkeypatch.setattr(cpu_limit, "process_start_ms", lambda pid: None)

    result = cpu_limit.list_team_and_records(
        tmp_path, driver=positive_job_driver(7, 8), runner=empty_terminal_runner)

    assert result["recorded"] == []
    assert [row["pid"] for row in unproven_rows(result)] == [7, 8]
    assert [row["status"] for row in unproven_rows(result)] == ["unknown", "unknown"]
    assert all("unproven origin" in row["why"] for row in unproven_rows(result))
    assert any("current creation time unreadable" in row["why"] for row in unproven_rows(result))


def test_verified_creation_time_is_the_positive_control_for_recorded_membership(tmp_path, monkeypatch):
    cpu_limit.write_start_record(tmp_path, {"version": 1, "pid": 7, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None,
        "process_created_ms": 123})
    rows = {7: cpu_limit.ProcessRow(7, 0, "python.exe"),
            8: cpu_limit.ProcessRow(8, 7, "python.exe")}
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)
    monkeypatch.setattr(cpu_limit, "process_start_ms", lambda pid: 123)

    result = cpu_limit.list_team_and_records(
        tmp_path, driver=positive_job_driver(7, 8), runner=empty_terminal_runner)

    assert result["unresolved"] == []
    assert [row["pid"] for row in result["recorded"]] == [7, 8]
    assert [row["status"] for row in result["recorded"]] == ["inside", "inside"]


def test_recorded_descendant_survives_after_the_recorded_root_exits(tmp_path, monkeypatch):
    cpu_limit.write_start_record(tmp_path, {"version": 1, "pid": 99, "job_name": cpu_limit.TEAM_JOB_NAME,
        "command": ["python"], "started_at": 1.0, "status": "inside", "warning": None})
    rows = {100: cpu_limit.ProcessRow(100, 99, "python.exe"),
            101: cpu_limit.ProcessRow(101, 100, "node.exe")}
    monkeypatch.setattr(cpu_limit, "process_snapshot", lambda: rows)
    def runner(command, **kwargs):
        class Completed:
            returncode = 0
            stdout = json.dumps({"terminals": []})
        return Completed()
    result = cpu_limit.list_team_and_records(tmp_path, driver=FakeDriver(), runner=runner)
    assert [row["pid"] for row in result["recorded"]] == [100, 101]


def test_cli_record_option_writes_the_exact_record_path(tmp_path, monkeypatch):
    exact = tmp_path / "records" / "launch.json"

    class Child:
        def wait(self):
            return 0

    def fake_start(command, state, record_path=None):
        assert command == ["child"]
        assert record_path == exact
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text('{"status":"inside"}', encoding="utf-8")
        return cpu_limit.StartResult(Child(), 40, "inside", None, cpu_limit.TEAM_JOB_NAME, record_path)

    monkeypatch.setattr(cpu_limit, "start_in_shared_job", fake_start)

    assert cpu_limit.main(["--state", str(tmp_path), "start", "--record", str(exact), "--", "child"]) == 0
    assert json.loads(exact.read_text(encoding="utf-8")) == {"status": "inside"}


def test_cli_start_surfaces_failed_start_warning_and_preserves_streams_and_exit(tmp_path, monkeypatch, capsys):
    class Child:
        def wait(self):
            sys.stdout.write("out\n")
            sys.stderr.write("err\n")
            return 7

    def fake_start(command, state):
        assert command == ["child"]
        return cpu_limit.StartResult(
            Child(), 40, "unlimited", "CPU limit unavailable; starting unlimited",
            cpu_limit.TEAM_JOB_NAME, None)

    monkeypatch.setattr(cpu_limit, "start_in_shared_job", fake_start)

    assert cpu_limit.main(["--state", str(tmp_path), "start", "--", "child"]) == 7
    captured = capsys.readouterr()
    assert captured.out == "out\n"
    assert "CPU limit unavailable" in captured.err
    assert captured.err.endswith("err\n")


def test_cli_start_surfaces_nested_start_warning(tmp_path, monkeypatch, capsys):
    class Child:
        def wait(self):
            return 0

    def fake_start(command, state):
        return cpu_limit.StartResult(
            Child(), 40, "inside", "a surrounding job has its own CPU cap; the limits can multiply",
            cpu_limit.TEAM_JOB_NAME, None)

    monkeypatch.setattr(cpu_limit, "start_in_shared_job", fake_start)

    assert cpu_limit.main(["--state", str(tmp_path), "start", "--", "child"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "surrounding job has its own CPU cap" in captured.err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_cli_preserves_interactive_stdio_lifetime_and_child_exit_code(tmp_path):
    child = "import sys; print('out:'+sys.stdin.readline().strip()); print('err',file=sys.stderr); sys.exit(7)"
    record_path = tmp_path / "start.json"
    completed = subprocess.run(
        [sys.executable, str(ROOT / "team" / "cpu_limit.py"), "--state", str(tmp_path),
         "start", "--record", str(record_path), "--", sys.executable, "-c", child],
        input="hello\n", capture_output=True, text=True, timeout=15)
    assert completed.returncode == 7
    assert completed.stdout == "out:hello\n"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["status"] == "inside"
    if record["breakaway"] is False:
        # A surrounding Windows job can deny breakaway even when assignment succeeds.
        warning = record["warning"]
        assert warning.startswith("CREATE_BREAKAWAY_FROM_JOB refused; started paused inside the terminal job: Windows error 5: ")
        assert completed.stderr == f"cpu_limit: {warning}\nerr\n"
    else:
        assert record["breakaway"] is True
        assert record["warning"] is None
        assert completed.stderr == "err\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_three_concurrent_children_are_themselves_inside_the_shared_job(tmp_path):
    """Real Windows repro: three helper invocations, and each child asks Windows itself."""
    probe = tmp_path / "job_probe.py"
    probe.write_text(r'''
import ctypes, json, sys
from ctypes import wintypes
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.OpenJobObjectW.restype = wintypes.HANDLE
kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
job = kernel.OpenJobObjectW(4, False, r"Local\HerdrTeamCpuLimit")
inside = wintypes.BOOL()
if job:
    kernel.IsProcessInJob(kernel.GetCurrentProcess(), job, ctypes.byref(inside))
    kernel.CloseHandle(job)
rate = ctypes.create_string_buffer(8)
cpu_ok = bool(kernel.QueryInformationJobObject(None, 15, rate, 8, None))
import os
result = {
    "pid": os.getpid(),
    "inside_shared": bool(inside.value),
    "cpu_flags": int.from_bytes(rate[0:4], "little") if cpu_ok else 0,
    "cpu_rate": int.from_bytes(rate[4:8], "little") if cpu_ok else 0,
}
open(sys.argv[1], "w").write(json.dumps(result))
''', encoding="utf-8")
    commands = []
    for index in range(3):
        out = tmp_path / f"child-{index}.json"
        commands.append(subprocess.Popen([
            sys.executable, str(ROOT / "team" / "cpu_limit.py"), "--state", str(tmp_path / "state"),
            "start", "--", sys.executable, str(probe), str(out),
        ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    for command in commands:
        assert command.wait(timeout=20) == 0, command.stderr.read() if command.stderr else ""
    reports = [json.loads((tmp_path / f"child-{index}.json").read_text(encoding="utf-8")) for index in range(3)]
    records = [json.loads(path.read_text(encoding="utf-8")) for path in (tmp_path / "state").glob("*.json")]
    by_pid = {record["pid"]: record for record in records}
    assert len(reports) == 3
    for report in reports:
        assert report["inside_shared"] is True
        assert report["cpu_flags"] & 1
        assert report["cpu_rate"] == 7000
        assert report["pid"] in by_pid
        assert by_pid[report["pid"]]["status"] == "inside"
