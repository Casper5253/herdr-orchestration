from pathlib import Path

import pytest

from hx.work_record import CorruptRecord, InvalidEvent, WorkRecordStore


AT = "2026-12-20T08:00:00+00:00"


def scope(tmp_path):
    return {
        "team": "dev",
        "repo_root": str(tmp_path / "repo"),
        "task_id": "Q-2323",
        "assignment_generation": 1,
    }


def event(tmp_path, event_id="e1", record_id="wr_test", **overrides):
    value = {
        "event_id": event_id,
        "type": "brief_intended",
        "at": AT,
        "actor": "dev-lead",
        "record_id": record_id,
        "scope": scope(tmp_path),
        "owner": {"name": "dev-sol2", "role": "sol2"},
        "transport_target": {
            "name": "dev-sol2",
            "role": "sol2",
            "address": "w1:p2",
            "session_id": "s1",
        },
        "evidence_refs": {"outbox": "out-1"},
        "payload": {},
    }
    value.update(overrides)
    return value


def create(store, tmp_path):
    return store.record_event(event(tmp_path), expected_generation=0)


class FailingScan:
    def __init__(self, phase):
        self.phase = phase

    def __enter__(self):
        if self.phase == "enter":
            raise PermissionError(f"injected scandir {self.phase} failure")
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.phase == "exit":
            raise PermissionError(f"injected scandir {self.phase} failure")
        return False

    def __iter__(self):
        return self

    def __next__(self):
        if self.phase == "next":
            raise PermissionError(f"injected scandir {self.phase} failure")
        raise StopIteration


@pytest.mark.parametrize("phase", ["open", "enter", "next", "exit"])
def test_q2323_underlying_scandir_permission_failure_is_typed_not_false_empty(tmp_path, monkeypatch, phase):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    assert [row["record_id"] for row in store.iter_records("dev")] == ["wr_test"]
    team_dir = tmp_path / "records" / "dev"
    real_scandir = Path._scandir
    calls = {"count": 0}

    def failing_scandir(self):
        if self == team_dir:
            calls["count"] += 1
            if phase == "open":
                raise PermissionError("injected scandir open failure")
            return FailingScan(phase)
        return real_scandir(self)

    monkeypatch.setattr(Path, "_scandir", failing_scandir)
    with pytest.raises((InvalidEvent, CorruptRecord)) as caught:
        list(store.iter_records("dev"))
    assert not isinstance(caught.value, PermissionError)
    assert calls["count"] == 1
    monkeypatch.undo()
    assert [row["record_id"] for row in store.iter_records("dev")] == ["wr_test"]


def test_q2323_absent_and_genuinely_empty_team_remain_empty(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    assert list(store.iter_records("dev")) == []
    (tmp_path / "records" / "dev").mkdir(parents=True)
    assert list(store.iter_records("dev")) == []


def test_q2323_healthy_listing_uses_one_scan(tmp_path, monkeypatch):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    team_dir = tmp_path / "records" / "dev"
    real_scandir = Path._scandir
    calls = {"count": 0}

    def counting_scandir(self):
        if self == team_dir:
            calls["count"] += 1
        return real_scandir(self)

    monkeypatch.setattr(Path, "_scandir", counting_scandir)
    assert [row["record_id"] for row in store.iter_records("dev")] == ["wr_test"]
    assert calls["count"] == 1


def test_q2323_invalid_filename_policy_and_bytes_preserved(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    rogue = tmp_path / "records" / "dev" / "not a record.json"
    rogue.write_text("{}", encoding="utf-8")
    before = rogue.read_bytes()
    assert [row["record_id"] for row in store.iter_records("dev")] == ["wr_test"]
    assert rogue.read_bytes() == before


def test_q2323_disappearing_listed_record_remains_typed_corruption(tmp_path, monkeypatch):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    victim = tmp_path / "records" / "dev" / "wr_test.json"
    real_exists = Path.exists

    def disappearing_exists(self):
        if self == victim:
            return False
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", disappearing_exists)
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))
