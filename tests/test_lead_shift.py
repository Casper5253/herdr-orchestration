from tools.lead_shift import ROLES, snapshot, token, wait


def sample(status="working", jobs=True, report=None):
    seats = [dict(name=name, state="live", status=status, turn=8) for name in ROLES]
    tasks = [dict(id="Q-" + str(i), owner=name, status="assigned")
             for i, name in enumerate(ROLES)] if jobs else []
    return snapshot(seats, tasks, lambda _, file: report if file == "REPORT.md" else None)


def test_already_idle_requires_no_transition():
    idle = sample("idle")
    result = wait(None, lambda: idle, lambda: 1 / 0)
    assert [row[0] for row in result["review"]] == list(ROLES)


def test_no_successor_is_visible():
    assert all(row[1] == "unassigned" for row in sample("done", False))


def test_changed_report_interrupts_previous_wait():
    previous = sample(report=[1, 200])
    updated = sample(report=[2, 200])
    assert wait(token(previous), lambda: updated, lambda: 1 / 0)["review"] == updated


def test_timeout_resurfaces_unresolved_work():
    calls = []
    unchanged = sample("idle")
    assert wait(token(unchanged), lambda: unchanged, lambda: calls.append(1))["review"] == unchanged
    assert calls == [1]


def test_report_in_startup_gap_caught_on_next_snapshot():
    frames = iter([sample(), sample(report=[10, 4])])
    assert wait(None, lambda: next(frames), lambda: None)["review"][0][4] == [10, 4]


def test_disappearing_seats_are_unknown():
    rows = snapshot([], [], lambda *_: None)
    assert {row[0] for row in rows} == set(ROLES)
    assert all("check identity" in row[1] for row in rows)


def test_continuous_rearms_after_finish_and_observes_next_assignment():
    from tools.lead_shift import continuous
    import pytest
    log, calls = [], []
    frames = iter([sample("done"), sample(), sample(report=[2, 12])])
    with pytest.raises(StopIteration):
        continuous(lambda: next(frames), lambda: calls.append(1), log.append)
    assert len(calls) == 3
    assert [row["review"] for row in log] == [sample("done"), [], sample(report=[2, 12])]


def test_held_notice_resumes_without_echoing_its_body(monkeypatch):
    from tools import lead_shift as shift
    import subprocess
    result = subprocess.CompletedProcess([], 1, b'{"type":"notice-held","notice":"private"}')
    monkeypatch.setattr(shift.subprocess, "run", lambda *a, **k: result)
    assert shift.watch() == "notice needs review"


def test_real_watch_error_is_visible(monkeypatch):
    from tools import lead_shift as shift
    import subprocess
    import pytest
    monkeypatch.setattr(shift.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess([], 1, b'error'))
    with pytest.raises(subprocess.CalledProcessError):
        shift.watch()
