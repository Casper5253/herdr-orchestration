import io
import os
import sys
from pathlib import Path

import pytest

from hx import memory_limit


class FakeDriver:
    def __init__(self, *, fail_set=False, fail_assign=False):
        self.fail_set = fail_set
        self.fail_assign = fail_assign
        self.jobs = {}
        self.limits = {}
        self.assigned = {}
        self.closed = []
        self.peak = 0

    def create_or_open_job(self, name):
        handle = 100 + len(self.jobs)
        self.jobs[handle] = name
        self.assigned.setdefault(handle, set())
        return handle

    def set_job_memory_limit(self, handle, bytes_limit):
        if self.fail_set:
            raise OSError(50, "not supported")
        self.limits[handle] = bytes_limit

    def peak_job_memory(self, handle):
        return self.peak

    def open_process(self, pid, access):
        return 500 + pid

    def assign(self, job, process):
        if self.fail_assign:
            raise OSError(5, "access denied")
        self.assigned[job].add(process - 500)

    def is_in_job(self, job, process):
        return process - 500 in self.assigned.get(job, set())

    def close_handle(self, handle):
        self.closed.append(handle)


class FakePopen:
    next_pid = 40

    def __init__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.pid = FakePopen.next_pid
        FakePopen.next_pid += 1
        self.returncode = None
        self.terminated = False

    def terminate(self):
        self.terminated = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def start(driver, command=None, **kwargs):
    starts = []

    def popen(cmd, **popen_kwargs):
        process = FakePopen(cmd, **popen_kwargs)
        starts.append(process)
        return process

    result = memory_limit.start_memory_limited(
        command or [sys.executable, "-c", "print(1)"], driver=driver,
        popen=popen, resumer=lambda process: None, **kwargs)
    return result, starts


def test_memory_job_is_one_unnamed_per_command_limit():
    driver = FakeDriver()
    job = memory_limit.ensure_memory_job(driver=driver, bytes_limit=300 * 1024**2)
    assert driver.jobs[job.handle] is None
    assert driver.limits[job.handle] == 300 * 1024**2


def test_start_assigns_and_proves_membership_before_resume():
    driver = FakeDriver()
    resumed = []
    starts = []

    def popen(cmd, **kwargs):
        process = FakePopen(cmd, **kwargs)
        starts.append(process)
        return process

    def resume(process):
        assert process.pid in driver.assigned[100]
        resumed.append(process.pid)

    result = memory_limit.start_memory_limited(
        ["python", "-c", "print(1)"], driver=driver, popen=popen, resumer=resume)

    assert starts[0].kwargs["creationflags"] == memory_limit.CREATE_SUSPENDED
    assert resumed == [result.pid]
    assert driver.assigned[100] == {result.pid}
    assert len(driver.assigned) == 1


def test_cannot_set_limit_fails_closed_and_starts_nothing():
    driver = FakeDriver(fail_set=True)
    called = []
    with pytest.raises(memory_limit.MemoryLimitError, match="memory limit 6 GiB per command"):
        memory_limit.start_memory_limited(["python"], driver=driver, popen=lambda *a, **k: called.append(a))
    assert called == []


def test_assignment_failure_fails_closed_and_names_the_limit():
    driver = FakeDriver(fail_assign=True)
    with pytest.raises(memory_limit.MemoryLimitError) as caught:
        start(driver)
    assert "memory limit 6 GiB per command" in str(caught.value)
    assert "could not enter its memory job" in str(caught.value)


def test_pressure_note_names_the_actual_limit():
    driver = FakeDriver()
    job = memory_limit.ensure_memory_job(driver=driver, bytes_limit=300 * 1024**2)
    driver.peak = 295 * 1024**2
    assert memory_limit.memory_pressure_note(job, 1) == (
        "memory limit 0.293 GiB per command: command could not allocate inside its memory limit")
    assert memory_limit.memory_pressure_note(job, 0) == (
        "memory limit 0.293 GiB per command: command reached its memory limit; allocation failures inside it are caused by this limit")
    driver.peak = 1024
    assert memory_limit.memory_pressure_note(job, 1) is None
    assert memory_limit.memory_pressure_note(job, 1, "Traceback\nMemoryError") == (
        "memory limit 0.293 GiB per command: command could not allocate inside its memory limit")
    job.close()


def test_non_windows_uses_per_process_rlimit_compatibility(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    fake_resource = type("Resource", (), {
        "RLIMIT_AS": 9,
        "setrlimit": staticmethod(lambda resource, limits: None),
    })
    monkeypatch.setitem(sys.modules, "resource", fake_resource)
    seen = {}

    class Process:
        pid = 43

    def popen(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return Process()

    result = memory_limit.start_memory_limited(["python", "-V"], popen=popen)
    assert result.pid == 43
    assert seen["argv"] == ["python", "-V"]
    assert callable(seen["kwargs"]["preexec_fn"])
    assert result.job.bytes_limit == memory_limit.MEMORY_LIMIT_BYTES
    result.close()


def test_check_refuses_before_spawn_when_memory_limit_cannot_be_enforced(monkeypatch, capsys, tmp_path):
    from hx import check

    def refuse(*args, **kwargs):
        raise memory_limit.MemoryLimitError("memory limit 6 GiB per command: cannot set the command job limit")

    monkeypatch.setattr(check.memory_limit, "start_memory_limited", refuse)
    code, tail = check._execute([sys.executable, "-c", "print('must not run')"], cwd=tmp_path)
    assert code == 126
    assert "memory limit 6 GiB per command" in tail[0]
    assert "refused" in capsys.readouterr().err


def test_check_passes_the_real_command_to_the_memory_launcher(monkeypatch, tmp_path):
    from hx import check

    seen = {}

    class Process:
        stdout = io.StringIO("ok\n")
        def wait(self):
            return 0

    class Job:
        bytes_limit = memory_limit.MEMORY_LIMIT_BYTES
        def close(self):
            seen["closed"] = True

    def start(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        job = Job()
        return type("Started", (), {"process": Process(), "job": job, "close": job.close})()

    monkeypatch.setattr(check.memory_limit, "start_memory_limited", start)
    monkeypatch.setattr(check.memory_limit, "memory_pressure_note", lambda job, code, output="": None)
    code, tail = check._execute(["python", "-c", "print('ok')"], cwd=tmp_path, stream=io.StringIO())
    assert code == 0
    assert seen["argv"] == ["python", "-c", "print('ok')"]
    assert seen["closed"] is True
    assert tail == ["ok"]


def real_store_python():
    if sys.platform != "win32":
        return None
    candidates = [sys.executable]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "Microsoft" / "WindowsApps"
        candidates.extend(str(path) for path in root.glob("PythonSoftwareFoundation.Python.3.11*/python.exe"))
    for candidate in candidates:
        if "WindowsApps" in candidate and Path(candidate).exists():
            return candidate
    return None


@pytest.mark.skipif(sys.platform != "win32", reason="real Store Python is Windows-only")
def test_real_store_python_enters_an_independent_command_job_and_hits_it():
    store = real_store_python()
    if store is None:
        pytest.skip("real Store Python missing at a WindowsApps path")
    import subprocess
    result = memory_limit.start_memory_limited(
        [store, "-c", "x=bytearray(400*1024*1024);x[-1]=1"],
        bytes_limit=300 * 1024**2,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = result.process.communicate(timeout=20)
    note = memory_limit.memory_pressure_note(result.job, result.process.returncode, err)
    result.close()
    assert result.process.returncode == 1
    assert "MemoryError" in err
    assert note == "memory limit 0.293 GiB per command: command could not allocate inside its memory limit"
