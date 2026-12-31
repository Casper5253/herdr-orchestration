"""Single authority for closing terminal seats.

The close command is deliberately tiny: callers build an expected record at the
moment they decide, then this module re-reads roster, detail, process table and
screen immediately before the one possible close.

Address-only race: hc kill currently accepts only a terminal address, not the
proved pid/created_ms identity. The gate therefore leaves no step between the
final complete proof and close, but a replacement racing in between cannot be
excluded by compare-and-close; post-close readback bounds and names the effect.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from hx import host as host_mod
from hx import reset_proof

MAX_RECORD_AGE_SECONDS = 60.0
COMPARE_FIELDS = ("address", "name", "pid", "created_ms", "cwd", "turn")
COMMON_REQUIRED = ("address", "name", "pid", "created_ms", "cwd", "labels", "children", "captured_at")
REASON_REQUIRED = {
    "empty-shell": ("session_id", "turn", "kind"),
    "idle": ("session_id", "turn", "kind"),
    "retired": ("session_id", "turn", "kind"),
    "setup": ("setup_id",),
}
REASON_KNOWN_ABSENT = {
    "empty-shell": {"name", "session_id", "kind"},
    "idle": {"name", "session_id"},
    "retired": {"name", "session_id"},
    "setup": {"name", "session_id", "kind", "team", "role"},
}


class CloseRefusal(Exception):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


class PostCloseError(RuntimeError):
    """The close happened, but readback could not prove the resulting roster."""


def _run_hc(argv, timeout=30, stdin_text=None, env=None):
    options = {} if env is None else {"env": env}
    if stdin_text is not None:
        options["input"] = stdin_text
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, **options)


class RunnerHcHost(host_mod.HcHost):
    def __init__(self, runner=None, executable="hc"):
        super().__init__("")
        self.executable = executable
        self.runner = runner or _run_hc

    def _run(self, *args, timeout=30, stdin_text=None, env=None):
        return self.runner([self.executable, *args], timeout=timeout, stdin_text=stdin_text, env=env)


def _labels(row):
    labels = row.get("labels") if isinstance(row, dict) else None
    return labels if isinstance(labels, dict) else {}


def _status(row):
    status = row.get("status") if isinstance(row, dict) else None
    if isinstance(status, dict):
        return str(status.get("state") or "unknown")
    return str(status or "unknown")


def _num(value):
    return value if type(value) in {int, float} and not isinstance(value, bool) else None


def _positive_none(value):
    return value is None


def validate_expected(expected):
    if not isinstance(expected, dict):
        raise CloseRefusal("expected", "expected close record is not an object")
    reason = expected.get("reason")
    kind = expected.get("decision_state") or reason
    if reason not in REASON_REQUIRED and kind not in REASON_REQUIRED:
        raise CloseRefusal("reason", f"unknown close reason {reason!r}")
    key = reason if reason in REASON_REQUIRED else kind
    absent = REASON_KNOWN_ABSENT[key]
    required = list(COMMON_REQUIRED) + list(REASON_REQUIRED[key]) + ["reason"]
    for field in required:
        if field not in expected:
            raise CloseRefusal(field, f"expected close record is missing {field}")
        if expected[field] is None and field not in absent:
            raise CloseRefusal(field, f"expected close record has unreadable {field}")
    for field in ("pid", "created_ms", "captured_at"):
        if field in expected and expected[field] is not None and _num(expected[field]) is None:
            raise CloseRefusal(field, f"expected close record has nonnumeric {field}")
    labels = expected.get("labels")
    if not isinstance(labels, dict):
        raise CloseRefusal("labels", "expected close record labels are unreadable")
    if key != "setup":
        if not labels.get("team") or not labels.get("role"):
            raise CloseRefusal("labels", "expected close record is missing team or role label")
    elif labels.get("purpose") != "setup" or not labels.get("setup_id") and not expected.get("setup_id"):
        raise CloseRefusal("purpose", "setup close record lacks positive setup purpose")
    if labels.get("role") in {"cloud1", "cloud2"} or labels.get("slot") or "--cloud" in str(expected.get("argv") or ""):
        raise CloseRefusal("cloud", "cloud seats are never closed")
    if not isinstance(expected.get("snapshot"), dict):
        raise CloseRefusal("snapshot", "expected close record lacks its complete decision snapshot")
    return key


def refuse_protected(expected, own_terminal=None, own_pids=None):
    labels = _labels(expected)
    if labels.get("role") == "lead" or expected.get("role") == "lead":
        raise CloseRefusal("role", "the lead seat is never closed")
    own_terminal = own_terminal if own_terminal is not None else os.environ.get("HC_TERMINAL_ID")
    if own_terminal and expected.get("address") == own_terminal:
        raise CloseRefusal("self", "the gate never closes the terminal it runs in")
    own_pids = set(own_pids or [])
    if expected.get("pid") in own_pids:
        raise CloseRefusal("parent", "the gate never closes itself or a parent process")


def expected_record(row, detail, reason, *, now=None, children=None):
    """Build one immutable record from the normalized Herdr snapshot."""
    snapshot = read_snapshot(row, detail, reason)
    record = {
        "address": snapshot["address"], "name": snapshot["name"],
        "pid": snapshot["pid"], "created_ms": snapshot["created_ms"],
        "cwd": snapshot["cwd"], "session_id": snapshot["session_id"],
        "turn": snapshot["turn"], "kind": snapshot["kind"],
        "labels": dict(snapshot["labels"]), "children": sorted(int(x) for x in (children or [])),
        "reason": reason, "decision_state": reason,
        "captured_at": time.time() if now is None else now,
        "snapshot": snapshot,
    }
    if snapshot["labels"].get("setup_id"):
        record["setup_id"] = snapshot["labels"].get("setup_id")
    validate_expected(record)
    return record


def _inventory_descendant_rows(inventory, root):
    rows = inventory() if callable(inventory) else inventory
    if not isinstance(rows, list) or not rows:
        raise CloseRefusal("processes", "process inventory is missing or empty")
    found_root = False
    by_parent = {}
    by_pid = {}
    for row in rows:
        pid = _num(row.get("ProcessId", row.get("pid"))) if isinstance(row, dict) else None
        parent = _num(row.get("ParentProcessId", row.get("parent_pid", row.get("parentPid")))) if isinstance(row, dict) else None
        if pid is None or parent is None:
            raise CloseRefusal("processes", "process inventory has a pidless row")
        pid, parent = int(pid), int(parent)
        if pid == int(root):
            found_root = True
        by_pid[pid] = row
        by_parent.setdefault(parent, []).append(pid)
    if not found_root:
        raise CloseRefusal("processes", "process inventory does not contain the terminal root pid")
    stack = list(by_parent.get(int(root), []))
    seen = []
    visited = set()
    while stack:
        pid = stack.pop()
        if pid in visited or pid == int(root):
            continue
        visited.add(pid)
        seen.append(by_pid.get(pid, {"pid": pid}))
        stack.extend(by_parent.get(pid, []))
    return seen


def _inventory_children(inventory, root):
    rows = _inventory_descendant_rows(inventory, root)
    return sorted(int(_num(row.get("ProcessId", row.get("pid")))) for row in rows)


def _cpu_limit_wrapped(argv):
    if not isinstance(argv, list):
        return False
    for index, part in enumerate(argv):
        if part != "--":
            continue
        before = argv[:index]
        helper = any(isinstance(item, str) and item.lower().endswith("cpu_limit.py") for item in before) and "start" in before
        if helper:
            return True
    return False


def _process_name(row):
    return str(row.get("Name", row.get("name", ""))).lower().removesuffix(".exe")


def _empty_shell_foreground_ok(complete, child_rows):
    foreground = complete["foreground"]
    name = str(foreground.get("name") or "").lower().removesuffix(".exe")
    if name not in {"powershell", "pwsh", "cmd"}:
        return False
    if foreground.get("pid") == complete["pid"]:
        return not child_rows
    if not _cpu_limit_wrapped(complete.get("argv")):
        return False
    shell_pid = foreground.get("pid")
    if shell_pid not in {int(_num(row.get("ProcessId", row.get("pid")))) for row in child_rows}:
        return False
    if len(child_rows) != 1:
        return False
    shell_name = name.removesuffix(".exe")
    return _process_name(child_rows[0]) == shell_name


def _read_screen(h, address):
    try:
        screen = h.read_address(address, 35)
    except AttributeError:
        try:
            screen = h.read(address, 35)
        except AttributeError:
            return ""
    if isinstance(screen, host_mod.ReadText):
        if screen.complete is not True:
            raise CloseRefusal("screen", "screen read was incomplete")
        return str(screen)
    if hasattr(screen, "complete") and hasattr(screen, "text"):
        if screen.complete is not True:
            raise CloseRefusal("screen", "screen read was incomplete")
        return screen.text
    return str(screen or "")


def _prove_input(expected, key, screen):
    kind = expected.get("kind")
    if kind and host_mod._composer_working(screen, kind):
        raise CloseRefusal("busy", "seat appears busy")
    if key in {"empty-shell", "setup"}:
        lines = [line.rstrip() for line in screen.splitlines() if line.strip()]
        last = lines[-1] if lines else ""
        power_prompt = last.startswith("PS ") and len(last) > 7 and last[3].isalpha() and last[4:6] == ":" + chr(92) and last.endswith(">") and last.count(">") == 1
        if not power_prompt:
            raise CloseRefusal("screen_text", "shell does not end at an untouched PowerShell prompt")
        return
    kind = expected.get("kind")
    if not kind or not reset_proof.has_empty_composer(screen, kind):
        raise CloseRefusal("screen_text", "input box is not positively empty")


MISSING = object()
RESTORED_MARKERS = {"restored", "restart-restored", "restored-after-restart"}
RAW_SNAPSHOT_SPEC = {
    "address": (str, False), "argv": (list, False), "name": ((str, type(None)), True), "pid": (int, False),
    "created_ms": ((int, float), False), "cwd": (str, False),
    "labels": (dict, False), "state": (str, False), "status_state": (str, False),
    "parent": ((str, type(None)), True), "foreground": (dict, False),
    "reason": ((str, type(None)), True), "template": ((str, type(None)), True),
    "turn": (int, False),
}
DERIVED_SNAPSHOT_SPEC = {
    "session_id": ((str, type(None)), True), "session_reason": (str, False),
    "kind": ((str, type(None)), True), "restored": (bool, False),
}
BASE_SNAPSHOT_SPEC = {**RAW_SNAPSHOT_SPEC, **DERIVED_SNAPSHOT_SPEC}
REASON_SNAPSHOT_SPEC = {key: {} for key in ("empty-shell", "setup", "idle", "retired")}


def _raw_snapshot_field(source, field):
    if field == "status_state":
        status = source.get("status", MISSING)
        return status.get("state", MISSING) if isinstance(status, dict) else MISSING
    return source.get(field, MISSING)


def read_snapshot(row, detail, reason):
    """Normalize the real roster row and detail into the only close-decision snapshot."""
    if reason not in REASON_SNAPSHOT_SPEC:
        raise CloseRefusal("reason", f"unknown close reason {reason!r}")
    out = {}
    for field, (types, nullable) in RAW_SNAPSHOT_SPEC.items():
        values = []
        for source_name, source in (("roster", row), ("detail", detail)):
            value = _raw_snapshot_field(source, field)
            if value is MISSING:
                raise CloseRefusal(field, f"{field} missing in {source_name}")
            if value is None:
                if not nullable:
                    raise CloseRefusal(field, f"{field} null in {source_name}")
            elif not isinstance(value, types) or isinstance(value, bool) and types is not bool:
                raise CloseRefusal(field, f"{field} wrong type in {source_name}")
            elif field not in {"name", "parent", "reason", "template"} and isinstance(value, (str, dict, list)) and not value:
                raise CloseRefusal(field, f"{field} empty in {source_name}")
            values.append(value)
        if values[0] != values[1]:
            raise CloseRefusal(field, f"roster/detail {field} mismatch")
        out[field] = values[0]
    member = host_mod.hc_member(detail)
    out["session_id"] = member.get("session_id")
    out["session_reason"] = str(member.get("session_reason") or "session binding unreadable")
    out["kind"] = member.get("kind")
    out["restored"] = out["reason"] in RESTORED_MARKERS or out["template"] in RESTORED_MARKERS
    return out


def _raw_snapshot(h, address):
    try:
        rows = h._live_rows()
        detail = h._detail(address)
    except Exception as exc:
        raise CloseRefusal("read", f"live reading failed: {exc}") from exc
    matches = [row for row in rows if row.get("address") == address]
    if len(matches) != 1:
        raise CloseRefusal("address", f"expected exactly one live roster row, found {len(matches)}")
    row = matches[0]
    # The caller's expected record carries the reason; _snapshot is specialized by close_seat below.
    return {"rows": rows, "row": row, "detail": detail, "screen": _read_screen(h, address)}


def _compare_expected(expected, snap, inventory):
    complete = snap.get("snapshot")
    if not isinstance(complete, dict):
        raise CloseRefusal("snapshot", "comparison requires a complete Snapshot")
    decision = expected.get("snapshot")
    if not isinstance(decision, dict) or set(decision) != set(complete):
        raise CloseRefusal("snapshot", "decision snapshot is missing or partial")
    for field, value in complete.items():
        if decision.get(field) != value:
            raise CloseRefusal(field, f"{field} changed")
    if complete["labels"] != expected.get("labels"):
        raise CloseRefusal("labels", "labels changed or are unreadable")
    if complete["state"] != "live" or complete["status_state"] not in {"idle", "done"}:
        raise CloseRefusal("status_state", "seat is not consistently live and idle")
    key = expected.get("reason") or expected.get("decision_state")
    if key in {"idle", "retired"} and complete.get("kind") not in reset_proof.CLEAR_COMMANDS:
        raise CloseRefusal("kind", "seat program is not a known agent")
    child_rows = _inventory_descendant_rows(inventory, expected["pid"])
    children = sorted(int(_num(row.get("ProcessId", row.get("pid")))) for row in child_rows)
    if children != sorted(expected.get("children") or []):
        raise CloseRefusal("children", "child process set changed")
    if key in {"empty-shell", "setup"}:
        if not complete["restored"]:
            raise CloseRefusal("restored", "terminal is not positively restored")
        if not _empty_shell_foreground_ok(complete, child_rows):
            raise CloseRefusal("foreground", "terminal foreground is not the root shell")
    if key == "setup" and children:
        raise CloseRefusal("children", "shell has a child program")


def close_seat(expected, reason=None, *, host=None, inventory=None, now=None, pretend=False,
               own_terminal=None, own_pids=None, extra_proof=None):
    key = validate_expected(expected)
    refuse_protected(expected, own_terminal=own_terminal, own_pids=own_pids)
    current_time = time.time() if now is None else now
    if current_time - float(expected["captured_at"]) > MAX_RECORD_AGE_SECONDS:
        raise CloseRefusal("age", "close record is older than 60 seconds")
    h = host or RunnerHcHost()
    if inventory is None:
        raise CloseRefusal("processes", "no fresh process inventory provider was supplied")

    first = _raw_snapshot(h, expected["address"])
    first["snapshot"] = read_snapshot(first["row"], first["detail"], key)
    _compare_expected(expected, first, inventory)
    _prove_input(expected, key, first["screen"])
    if extra_proof is not None:
        extra_proof(h, expected, first)

    final = _raw_snapshot(h, expected["address"])
    final["snapshot"] = read_snapshot(final["row"], final["detail"], key)
    _compare_expected(expected, final, inventory)
    _prove_input(expected, key, final["screen"])
    if pretend:
        return {"outcome": "pretend", "address": expected["address"], "name": expected.get("name")}

    close = h._run("kill", expected["address"], timeout=30)
    if getattr(close, "returncode", 1) != 0:
        raise PostCloseError(f"close was attempted for {expected['address']} and failed: {getattr(close, 'stderr', '') or getattr(close, 'stdout', '')}")
    try:
        rows_after = h._live_rows()
    except Exception as exc:
        raise PostCloseError(f"closed {expected['address']} but post-close roster reading failed: {exc}") from exc
    after_by_address = {row.get("address"): row for row in rows_after}
    if expected["address"] in after_by_address:
        raise PostCloseError(f"closed seat {expected['address']} is still live after close")
    for row in final["rows"]:
        address = row.get("address")
        if address == expected["address"]:
            continue
        after = after_by_address.get(address)
        if after is None:
            raise PostCloseError(f"other seat {address} vanished after close")
        for field in ("pid", "created_ms"):
            if after.get(field) != row.get(field):
                raise PostCloseError(f"other seat {address} changed {field} after close")
    return {"outcome": "closed", "address": expected["address"], "name": expected.get("name")}


def system_process_inventory():
    command = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress",
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        data = json.loads(completed.stdout)
    except ValueError:
        return []
    return data if isinstance(data, list) else [data]


def detail_or_system_inventory(h, address):
    def provider():
        try:
            detail = h._detail(address)
        except Exception:
            return []
        rows = detail.get("process_list") if isinstance(detail, dict) else None
        if isinstance(rows, list) and rows:
            return rows
        return system_process_inventory()
    return provider


def capture_close_record(h, address, reason, inventory):
    rows = h._live_rows()
    matches = [row for row in rows if row.get("address") == address]
    if len(matches) != 1:
        raise CloseRefusal("address", f"terminal.list has {len(matches)} rows for {address}")
    detail = h._detail(address)
    try:
        root_pid = int(detail.get("pid") or 0)
    except (TypeError, ValueError):
        root_pid = 0
    if root_pid <= 0:
        raise CloseRefusal("pid", "terminal root pid is missing or unreadable")
    children = _inventory_children(inventory, root_pid)
    return expected_record(matches[0], detail, reason, children=children)


def _cli_result(outcome, address=None, name=None, field=None, detail=None):
    return {"outcome": outcome, "address": address, "name": name,
            "refusal_field": field, "detail": detail}


def _own_process_chain():
    parents = host_mod._process_parents()
    chain = {os.getpid()}
    current = os.getpid()
    while current in parents and parents[current] not in chain:
        current = parents[current]
        chain.add(current)
    return chain


def close_address_cli(address, reason, *, pretend=False, hc_executable="hc"):
    h = RunnerHcHost(executable=hc_executable)
    inventory = detail_or_system_inventory(h, address)
    try:
        expected = capture_close_record(h, address, reason, inventory)
        result = close_seat(expected, host=h, inventory=inventory, pretend=pretend,
                            own_pids=_own_process_chain())
        return 0, _cli_result(result["outcome"], result.get("address"), result.get("name"))
    except CloseRefusal as exc:
        return 2, _cli_result("refused", address, field=exc.field, detail=exc.message)
    except PostCloseError as exc:
        return 1, _cli_result("close-failed", address, field="close", detail=str(exc))
    except Exception as exc:
        return 1, _cli_result("error", address, field="evidence", detail=str(exc))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["close-address"])
    parser.add_argument("--address", required=True)
    parser.add_argument("--reason", required=True, choices=sorted(REASON_REQUIRED))
    parser.add_argument("--pretend", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--hc", default="hc")
    args = parser.parse_args(argv)
    code, result = close_address_cli(args.address, args.reason, pretend=args.pretend, hc_executable=args.hc)
    print(json.dumps(result, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
