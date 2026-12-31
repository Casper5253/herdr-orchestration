import os
import sys

import pytest

from hx import memory_watch

P = memory_watch.WatchProcess
MIB = 1024**2
GIB = 1024**3


def rows():
    return {
        100: P(100, 1, 1000, 80*MIB, "powershell.exe", "powershell"),
        101: P(101, 100, 1010, 200*MIB, "devin.exe", "devin acp"),
        102: P(102, 101, 1020, 20*MIB, "cmd.exe", "cmd questlog-mcp.cmd"),
        103: P(103, 102, 1030, 70*MIB, "node.exe", "node questlog.mjs mcp"),
        110: P(110, 101, 1040, 100*MIB, "bash.exe", "bash run-tests"),
        111: P(111, 110, 1050, 300*MIB, "python.exe", "python pytest"),
        200: P(200, 1, 1060, 20*MIB, "python.exe", "python outside"),
    }


def seats():
    return [{"name": "dev-devin2", "role": "devin2", "address": "t17j", "pid": 100, "created_ms": 1000}]


def terminal_ids(mapping):
    return lambda pid: mapping.get(pid)


def test_free_memory_above_the_floor_is_quiet():
    assert memory_watch.assess(5*GIB, seats(), rows()) is None


def test_pressure_warns_with_seat_culprit_and_does_not_stop_by_default():
    stopped = []
    result = memory_watch.evaluate_and_act(
        3*GIB, seats(), rows(), stop=False,
        terminator=stopped.append, started_ms=lambda pid: rows()[pid].started_ms,
        terminal_id_reader=terminal_ids({110: "t17j"}))
    assert result["action"] == "warn"
    assert "team lead" in result["message"]
    assert "dev-devin2 pid 110" in result["message"]
    assert "0.39 GiB" in result["message"]
    assert "stopping is off" in result["message"]
    assert stopped == []


def test_enabled_stop_terminates_only_the_largest_command_tree_children_first():
    stopped = []
    result = memory_watch.evaluate_and_act(
        3*GIB, seats(), rows(), stop=True,
        terminator=stopped.append, started_ms=lambda pid: rows()[pid].started_ms,
        terminal_id_reader=terminal_ids({110: "t17j"}))
    assert result["action"] == "stopped"
    assert stopped == [111, 110]
    assert result["stopped_pids"] == [111, 110]
    assert "stopped 2 processes" in result["message"]


def test_unbroken_parent_chain_to_valid_seat_is_structural_proof_without_environment():
    result = memory_watch.assess(3*GIB, seats(), rows(), terminal_id_reader=terminal_ids({}))
    assert result["culprit"].seat == "dev-devin2"
    assert result["culprit"].seat_proven is True


def test_rewritten_environment_does_not_erase_structural_proof():
    result = memory_watch.assess(3*GIB, seats(), rows(), terminal_id_reader=terminal_ids({111: "t999"}))
    assert result["culprit"].seat == "dev-devin2"
    assert result["culprit"].seat_proven is True


def test_process_without_proven_seat_is_named_as_seat_unknown():
    data = rows()
    data[110] = P(110, 999, 1040, 100*MIB, "bash.exe", "bash run-tests")
    result = memory_watch.assess(3*GIB, seats(), data, terminal_id_reader=terminal_ids({}))
    assert result["action"] == "warn"
    assert result["culprit"].root_pid == 110
    assert result["culprit"].seat == "seat unknown"
    assert result["culprit"].seat_proven is False
    assert "seat unknown pid 110" in result["message"]


def test_orphaned_process_inheriting_a_live_terminal_id_is_attributed_to_that_seat():
    data = rows()
    data[110] = P(110, 999, 1040, 100*MIB, "bash.exe", "bash run-tests")
    result = memory_watch.assess(3*GIB, seats(), data, terminal_id_reader=terminal_ids({111: "t17j"}))
    assert result["culprit"].seat == "dev-devin2"
    assert result["culprit"].seat_proven is True


def test_unknown_seat_is_never_stopped_even_when_stopping_is_enabled():
    stopped = []
    data = rows()
    data[110] = P(110, 999, 1040, 100*MIB, "bash.exe", "bash run-tests")
    result = memory_watch.evaluate_and_act(
        3*GIB, seats(), data, stop=True,
        terminator=stopped.append, started_ms=lambda pid: data[pid].started_ms,
        terminal_id_reader=terminal_ids({}))
    assert result["action"] == "warn"
    assert stopped == []
    assert "seat unknown" in result["message"]


def test_seat_root_and_agent_service_tree_are_protected():
    data = rows()
    del data[110], data[111]
    data[103] = P(103, 102, 1030, 500*MIB, "node.exe", "node questlog.mjs mcp")
    result = memory_watch.assess(3*GIB, seats(), data)
    assert result["action"] == "no-proven-culprit"


def test_stale_seat_identity_is_not_proven_without_a_terminal_environment_match():
    seat = seats()
    seat[0] = dict(seat[0], created_ms=999000)
    assert memory_watch.valid_seats(seat, rows(), terminal_id_reader=terminal_ids({})) == []


def test_reused_terminal_process_is_valid_when_its_environment_proves_the_terminal():
    seat = seats()
    seat[0] = dict(seat[0], created_ms=999000)
    valid = memory_watch.valid_seats(seat, rows(), terminal_id_reader=terminal_ids({100: "t17j"}))
    assert valid == seat


def test_changed_pid_is_proven_before_any_process_is_stopped():
    stopped = []
    with pytest.raises(memory_watch.MemoryWatchError, match="nothing was stopped"):
        memory_watch.terminate_candidate(
            memory_watch.find_culprits(seats(), rows())[0], rows(),
            terminator=stopped.append,
            started_ms=lambda pid: rows()[pid].started_ms + (10 if pid == 111 else 0))
    assert stopped == []


def test_conhost_does_not_shield_the_command_that_spawned_it():
    data = rows()
    data[112] = P(112, 110, 1055, 8*MIB, "conhost.exe", "conhost")
    result = memory_watch.assess(3*GIB, seats(), data)
    assert result["culprit"].root_pid == 110


def test_msys_logical_parentage_keeps_a_pipe_tree_together():
    data = rows()
    data[111] = P(111, 999, 1050, 300*MIB, "python.exe", "python pytest")
    result = memory_watch.assess(3*GIB, seats(), data, logical_parents={111: 110})
    assert result["culprit"].root_pid == 110
    assert set(result["culprit"].pids) == {110, 111}


def test_browsers_and_windows_memory_are_not_culprits():
    data = {
        300: P(300, 1, 1000, 2*GIB, "chrome.exe", "chrome"),
        301: P(301, 1, 1000, 3*GIB, "Memory Compression", "Memory Compression"),
        302: P(302, 999, 1000, 300*MIB, "python.exe", "python outside"),
        303: P(303, 1, 1000, 800*MIB, "SystemSettings.exe", "SystemSettings.exe"),
        304: P(304, 1, 1000, 800*MIB, "node.exe", "node jotarium.mjs serve"),
    }
    result = memory_watch.assess(3*GIB, seats(), data, terminal_id_reader=terminal_ids({}))
    assert result["culprit"].root_pid == 302
    del data[302]
    assert memory_watch.assess(3*GIB, seats(), data)["action"] == "no-proven-culprit"


def test_observed_agent_hosts_and_system_services_leave_real_commands_eligible():
    data = {
        300: P(300, 1, 1000, 900*MIB, "Code.exe", "Code.exe"),
        301: P(301, 300, 1001, 500*MIB, "copilot-runtime.exe", ""),
        302: P(302, 1, 1000, 800*MIB, "ChatGPT.exe", ""),
        303: P(303, 302, 1001, 400*MIB, "codex-computer-use-swift.exe", ""),
        304: P(304, 1, 1000, 800*MIB, "Secure System", ""),
        305: P(305, 1, 1000, 800*MIB, "Taskmgr.exe", ""),
        306: P(306, 1, 1000, 600*MIB, "nvcontainer.exe", ""),
        307: P(307, 306, 1001, 500*MIB, "NVIDIA Share.exe", ""),
        308: P(308, 300, 1002, 300*MIB, "node.exe", "node build.js"),
        309: P(309, 308, 1003, 100*MIB, "python.exe", "python compile.py"),
        310: P(310, 1, 1000, 320*MIB, "other.exe", ""),
    }
    candidates = memory_watch.find_culprits([], data, terminal_id_reader=terminal_ids({}))
    assert [candidate.pids for candidate in candidates] == [(308, 309), (310,)]
    assert candidates[0].seat == "seat unknown"


def test_terminal_id_extraction_reads_only_the_terminal_variable():
    block = "PASSWORD=secret\x00HC_TERMINAL_ID=t17j\x00API_KEY=hidden\x00\x00".encode("utf-16-le")
    assert memory_watch._terminal_id_from_environment_block(block) == "t17j"


def test_stop_setting_has_one_explicit_environment_switch():
    assert memory_watch.stop_enabled({}) is False
    assert memory_watch.stop_enabled({memory_watch.STOP_ENV: "0"}) is False
    assert memory_watch.stop_enabled({memory_watch.STOP_ENV: "1"}) is True


def test_notify_lead_uses_the_one_live_lead_identity():
    sent = []
    lead = {"name": "dev-lead", "role": "lead", "kind": "claude"}
    worker = {"name": "dev-devin2", "role": "devin2", "kind": "devin"}

    def send(detected, target, text):
        sent.append((target, text))
        return "delivered", None

    outcome = memory_watch.notify_lead(object(), [lead, worker], "memory warning", send=send)
    assert outcome == "delivered"
    assert sent == [(lead, "memory warning")]
    assert memory_watch.notify_lead(object(), [worker], "memory warning", send=send) == "not sent: no unique live lead"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows process inventory")
def test_live_detailed_inventory_contains_this_process_with_identity_memory_and_command_line():
    processes = memory_watch.detailed_processes()
    row = processes[os.getpid()]
    assert row.parent == os.getppid()
    assert row.started_ms > 0
    assert row.resident_bytes > MIB
    assert "python" in row.name.lower()
    assert row.command_line


def test_cim_rows_parse_process_identity_memory_name_and_command_line():
    parsed = memory_watch._rows_from_cim({
        "ProcessId": 44, "ParentProcessId": 4, "Name": "python.exe",
        "CommandLine": "python test", "WorkingSetSize": 1234,
        "CreationDate": "/Date(1234567890)/",
    })
    assert parsed[44] == memory_watch.WatchProcess(44, 4, 1234567890, 1234, "python.exe", "python test")


def test_the_warning_never_carries_a_whole_command_line_or_a_secret():
    label = memory_watch._command_label("tool.exe --api-key=abc123 --password hunter2 " + "x" * 400, "tool.exe")
    assert "abc123" not in label and "hunter2" not in label and len(label) <= 120 and label.startswith("tool.exe")
