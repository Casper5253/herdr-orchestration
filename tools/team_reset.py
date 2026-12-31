"""Give every team seat a clean start: kickoff step 1.

Run from the lead's own terminal. Usage: team_reset.py [--dry-run] [--keep ROLE ...]
- closes seats that are not in policy.json team_v1 (extra Astra sessions)
- leaves a local seat in an unexpected folder alone and names both folders
- clears every other idle local seat and proves it on its screen
- cancels unsent messages to those seats; messages to the lead are kept
- never touches a cloud seat: /clear there opens a paid session
- leaves a working seat alone, names it and exits 1
Then run Start-HerdrAppTeam.ps1 to start what is missing.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from hx import context, host, ledger, reset_proof, say_outbox, say_queue  # noqa: E402
from hx import close_seat as close_gate  # noqa: E402

IDLE = {"idle", "done"}
CLEAR = reset_proof.CLEAR_COMMANDS
# Same meaning and defaults as the launcher's -Project and -Pod1Project.
PROJECT = REPO
POD1_PROJECT = REPO.parent / "todo-rpg"


def restored_terminal(detail):
    return str(detail.get("reason") or detail.get("template") or "") in {
        "restored", "restart-restored", "restored-after-restart"}


def shell_foreground(detail):
    foreground = detail.get("foreground")
    if not isinstance(foreground, dict):
        return False
    try:
        root_pid = int(detail.get("pid") or 0)
        foreground_pid = int(foreground.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    name = str(foreground.get("name") or "").lower()
    name = name[:-4] if name.endswith(".exe") else name
    return root_pid > 0 and root_pid == foreground_pid and name in {"powershell", "pwsh", "cmd"}


def _process_pid(row, *names):
    for name in names:
        if row.get(name) is not None:
            try:
                return int(row.get(name))
            except (TypeError, ValueError):
                return None
    return None


def complete_process_inventory(root_pid, processes):
    """A complete snapshot positively includes the shell root and numeric ids on every row."""
    if not processes:
        return False
    root_seen = False
    for row in processes:
        if not isinstance(row, dict):
            return False
        pid = _process_pid(row, "ProcessId", "process_id", "pid")
        parent = _process_pid(row, "ParentProcessId", "parent_process_id", "parentPid", "parent_pid")
        if pid is None or pid <= 0 or parent is None or parent < 0:
            return False
        root_seen = root_seen or pid == root_pid
    return root_seen


def no_child_program(root_pid, processes):
    if not complete_process_inventory(root_pid, processes):
        return False
    children = {}
    for row in processes:
        parent = _process_pid(row, "ParentProcessId", "parent_process_id", "parentPid", "parent_pid")
        children.setdefault(parent, []).append(row)
    stack = [root_pid]
    seen = set()
    while stack:
        for child in children.get(stack.pop(), []):
            pid = _process_pid(child, "ProcessId", "process_id", "pid")
            if pid not in seen:
                seen.add(pid)
                stack.append(pid)
    return not seen


def bare_shell_prompt(screen):
    lines = [line.rstrip() for line in str(screen).splitlines() if line.strip()]
    if not lines:
        return False
    # Only an untouched PowerShell prompt is positive proof. A cmd prompt is
    # too ambiguous to distinguish from ordinary text, and any text after the
    # prompt is a possible human draft.
    return re.fullmatch(r"PS\s+[^>]+>", lines[-1]) is not None


def empty_shell_detail(detail, processes, screen):
    restored = restored_terminal(detail)
    try:
        root_pid = int(detail.get("pid") or 0)
    except (TypeError, ValueError):
        root_pid = 0
    state = str((detail.get("status") or {}).get("state") or "").lower()
    busy = state in {"working", "busy", "running"}
    return bool(restored and root_pid and not busy and shell_foreground(detail)
                and no_child_program(root_pid, processes) and bare_shell_prompt(screen))


def process_inventory(runner=subprocess.run):
    """Return a fresh Windows process list. Any lookup doubt means no shell is closed."""
    command = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress",
    ]
    try:
        completed = runner(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        data = json.loads(completed.stdout)
    except ValueError:
        return []
    return data if isinstance(data, list) else [data]


def same_labeled_seat(before, after):
    """Positive identity comparison immediately before a close."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    for key in ("address", "name", "pid", "created_ms", "cwd", "state"):
        if before.get(key) != after.get(key):
            return False
    return (before.get("labels") or {}) == (after.get("labels") or {})


def empty_shell_now(app, seat, before=None):
    detail = app._detail(seat["address"])
    if before is not None and not same_labeled_seat(before, detail):
        return False, detail
    if isinstance(detail.get("process_list"), list):
        processes = detail["process_list"]
    else:
        processes = process_inventory()
    screen = read_screen(app, seat["address"])
    return empty_shell_detail(detail, processes, screen), detail


def mark_empty_shells(app, members):
    """Annotate seats passing all proofs. Production proof is fresh for every seat."""
    marked = {}
    for name, seat in members.items():
        row = dict(seat)
        try:
            detail = app._detail(seat["address"])
            if isinstance(detail.get("process_list"), list):
                own_processes = detail["process_list"]
            else:
                own_processes = process_inventory()
            screen = read_screen(app, seat["address"])
            if empty_shell_detail(detail, own_processes, screen):
                row["empty_shell"] = True
                row["empty_shell_identity"] = {
                    key: detail.get(key) for key in ("address", "name", "pid", "created_ms", "cwd", "state", "labels")}
                marked[name] = row
            elif shell_foreground(detail):
                row["shell_doubt"] = True
                marked[name] = row
        except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError):
            pass
    return marked



def _child_pids(root_pid, processes):
    by_parent = {}
    for row in processes or []:
        parent = _process_pid(row, "ParentProcessId", "parent_process_id", "parentPid", "parent_pid")
        pid = _process_pid(row, "ProcessId", "process_id", "pid")
        if parent is not None and pid is not None:
            by_parent.setdefault(parent, []).append(pid)
    stack = list(by_parent.get(root_pid, []))
    seen = set()
    while stack:
        pid = stack.pop()
        if pid in seen or pid == root_pid:
            continue
        seen.add(pid)
        stack.extend(by_parent.get(pid, []))
    return sorted(seen)


def fresh_close_expected(app, seat, detail, reason, processes, roster_rows=None):
    """Build a close record from the preserved roster identity and current detail."""
    if roster_rows is None:
        if not hasattr(app, "_live_rows"):
            raise close_gate.CloseRefusal("terminal.list", "terminal.list roster is unavailable")
        rows = app._live_rows()
    else:
        rows = roster_rows
    matches = [row for row in rows if row.get("address") == seat.get("address")]
    if len(matches) != 1:
        raise close_gate.CloseRefusal("address", f"terminal.list has {len(matches)} rows for {seat.get('address')}")
    return close_gate.expected_record(matches[0], detail, reason, children=_child_pids(detail.get("pid"), processes))


def capture_close_decision(app, seat, reason, roster_rows=None, inventory_provider=None):
    detail = app._detail(seat["address"])
    provider = inventory_provider or process_inventory
    processes = provider()
    return fresh_close_expected(app, seat, detail, reason, processes, roster_rows=roster_rows)


def fresh_empty_shell_decision(app, seat, inventory_provider=None):
    """Look once more from scratch; a replacement is adopted only if it is itself proven empty."""
    detail = app._detail(seat["address"])
    provider = inventory_provider or process_inventory
    processes = provider()
    screen = read_screen(app, seat["address"])
    if not empty_shell_detail(detail, processes, screen):
        raise close_gate.CloseRefusal("decision", "fresh decision no longer proves an empty shell")
    return capture_close_decision(app, seat, "empty-shell")


def _own_process_chain():
    parents = host._process_parents()
    chain = {os.getpid()}
    current = os.getpid()
    while current in parents and parents[current] not in chain:
        current = parents[current]
        chain.add(current)
    return chain


def plan(members, seats, keep=()):
    """Name one action per seat: lead, cloud, busy, close, restart or clear."""
    actions = {}
    for name, seat in members.items():
        role = seat["role"]
        spec = seats.get(role)
        if role == "lead":
            action = "lead"
        elif spec and spec.get("slot"):
            action = "cloud"
        elif role in keep:
            action = "keep"
        elif seat.get("empty_shell"):
            action = "restart"
        elif seat.get("shell_doubt"):
            action = "busy"
        elif seat["status"] not in IDLE:
            action = "busy"
        elif spec is None:
            action = "close"
        elif Path(seat["cwd"]).resolve() != home(role, spec):
            seat["wrong_folder"] = str(home(role, spec))
            action = "busy"
        else:
            action = "clear"
        actions[name] = action
    return actions


def home(role, spec):
    pod1 = role == "sol1" or str(spec.get("pod")) == "1"
    return Path(POD1_PROJECT if pod1 else PROJECT).resolve()


def is_fresh(screen, kind):
    return reset_proof.is_fresh_screen(screen, kind)


def proven_fresh(screen, kind):
    return getattr(screen, "complete", None) is True and is_fresh(screen, kind)


def read(app, address):
    if hasattr(app, "read_address"):
        return app.read_address(address, 200)
    return app._run("read", address).stdout or ""


def read_screen(app, address):
    try:
        return read(app, address)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return ""


def clear(app, seat):
    address, kind = seat["address"], seat["kind"]
    for _ in range(60):
        if app._detail(address).get("status", {}).get("state") in IDLE:
            break
        time.sleep(0.5)
    else:
        return "FAILED: still working after 30 s"
    screen = read_screen(app, address)
    if getattr(screen, "complete", None) is not True:
        return "FAILED: composer not empty or unproven; no reset keys sent"
    if proven_fresh(screen, kind):
        return "already fresh"
    if not reset_proof.has_empty_composer(screen, kind):
        return "FAILED: composer not empty or unproven; no reset keys sent"
    if kind == "codex" and re.search(r"esc (latest|close)|Back to bottom", screen[-1500:]):
        app.press(seat, "esc")
        time.sleep(1)
        screen = read_screen(app, address)
        if (getattr(screen, "complete", None) is not True
                or not reset_proof.has_empty_composer(screen, kind)):
            return "FAILED: composer not empty or unproven; no reset keys sent"
    problem = None
    try:
        app.send_slash(seat, CLEAR[kind])
    except host.SendNotAttempted as exc:
        problem = str(exc)
    for _ in range(20):
        if proven_fresh(read_screen(app, address), kind):
            return "cleared"
        time.sleep(0.5)
    return f"FAILED: {problem or 'no fresh screen after ' + CLEAR[kind]}"


def settle(seat):
    """The screen is the proof, so drop the hold that waits for a new session id."""
    name = seat["name"]
    ledger.Ledger().mutate_leases(lambda data: data.get("sessions", {}).pop(f"reset:{name}", None))
    context.write_reset(context.default_resets_path(), name, seat.get("session_id") or "")


def cancel_mail(roots, names, dry_run=False):
    count = 0
    for root in roots:
        with say_outbox._notice_gate(root) if not dry_run else nullcontext():
            for path in root.glob("*/*.json"):
                record = say_outbox._read_record(path)
                if not record or record.get("target") not in names:
                    continue
                waiting = record.get("receipt") in ("queued", "staged", "awaiting-input")
                state = say_outbox._record_state(record)
                if state in say_outbox.RETRYABLE_STATES or (waiting and state not in say_outbox.FINISHED_STATES):
                    count += 1
                elif state not in {"uncertain", "accepted", "expired"} or record.get("notice_reset"):
                    continue
                if not dry_run:
                    say_outbox._reset_mail(path, record)
    return count



def _kept_mark(detail, expected):
    if detail.get("address") != expected.get("address") or detail.get("pid") != expected.get("pid") or detail.get("created_ms") != expected.get("created_ms"):
        raise close_gate.CloseRefusal("identity", "kept-mark reading is not the original terminal")
    if "keep" not in detail or type(detail.get("keep")) is not bool:
        raise close_gate.CloseRefusal("keep", "prior kept mark is missing or unreadable")
    return detail["keep"]


def _keep_off(app, address):
    return app._run("keep", address, "--off")


def _keep_on(app, address):
    return app._run("keep", address, "--on")


def close_seat(app, seat, action, retry_state=None, inventory_provider=None, extra_proof=None):
    """Close through the single gate, with at most one fresh decision after a change refusal."""
    reason = "empty-shell" if action == "restart" and seat.get("empty_shell") else ("retired" if action == "close" else "idle")
    label = "closed empty shell" if seat.get("empty_shell") else ("closed" if action == "close" else "closed, wrong folder")
    retry_state = retry_state if retry_state is not None else {"used": False}
    inventory_provider = inventory_provider or process_inventory
    expected = seat.get("close_expected")
    while True:
        if expected is None:
            try:
                expected = capture_close_decision(app, seat, reason, inventory_provider=inventory_provider)
            except close_gate.CloseRefusal as exc:
                return f"FAILED: close refused at {exc.field}: {exc.message}"
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError) as exc:
                return f"FAILED: close evidence unreadable: {exc}"
        try:
            preparation_detail = app._detail(seat["address"])
            was_kept = _kept_mark(preparation_detail, expected)
        except close_gate.CloseRefusal as exc:
            if (not retry_state.get("used") and reason == "empty-shell"
                    and exc.field not in {"age", "self", "parent", "role", "cloud", "close", "busy", "status_state"}):
                retry_state["used"] = True
                try:
                    expected = fresh_empty_shell_decision(app, seat, inventory_provider=inventory_provider)
                    continue
                except close_gate.CloseRefusal as fresh_exc:
                    return f"FAILED: fresh close decision refused at {fresh_exc.field}: {fresh_exc.message}"
            return f"FAILED: close refused at {exc.field}: {exc.message}"
        except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError) as exc:
            return f"FAILED: kept-mark evidence unreadable: {exc}"
        if was_kept:
            try:
                released = _keep_off(app, seat["address"])
            except (OSError, subprocess.SubprocessError) as exc:
                return f"FAILED: keep --off raised for {seat['address']}: {exc}; close not attempted"
            if getattr(released, "returncode", 1) != 0:
                return f"FAILED: keep --off failed for {seat['address']}; close not attempted"
        try:
            close_gate.close_seat(expected, host=app, inventory=inventory_provider,
                                own_terminal=getattr(app, "terminal_id", None), own_pids=_own_process_chain(), extra_proof=extra_proof)
            return label
        except close_gate.CloseRefusal as exc:
            restore_error = None
            if was_kept:
                try:
                    restored = _keep_on(app, seat["address"])
                except (OSError, subprocess.SubprocessError) as restore_exc:
                    restore_error = f"keep --on raised: {restore_exc}"
                else:
                    if getattr(restored, "returncode", 1) != 0:
                        restore_error = getattr(restored, "stderr", "") or getattr(restored, "stdout", "") or "keep --on failed"
            if restore_error:
                return f"FAILED: close refused at {exc.field}: {exc.message}; keep restoration failed: {restore_error}"
            if (not retry_state.get("used") and reason == "empty-shell"
                    and exc.field not in {"age", "self", "parent", "role", "cloud", "close", "busy", "status_state"}):
                retry_state["used"] = True
                try:
                    expected = fresh_empty_shell_decision(app, seat, inventory_provider=inventory_provider)
                    continue
                except close_gate.CloseRefusal as fresh_exc:
                    return f"FAILED: fresh close decision refused at {fresh_exc.field}: {fresh_exc.message}"
            return f"FAILED: close refused at {exc.field}: {exc.message}"


def run_closing_actions(closing, act):
    """Serial closes: one failure stops the close phase before any later seat is attempted."""
    results = {}
    for name in closing:
        results[name] = act(name)
        if str(results[name]).startswith("FAILED"):
            return results, True
    return results, False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep", nargs="*", default=[], metavar="ROLE")
    parser.add_argument("--project", type=Path, help="the launcher's -Project (default: this repo)")
    parser.add_argument("--pod1-project", type=Path, help="the launcher's -Pod1Project (default: todo-rpg beside the project)")
    args = parser.parse_args(argv)
    global PROJECT, POD1_PROJECT
    PROJECT = args.project or REPO
    POD1_PROJECT = args.pod1_project or Path(PROJECT).resolve().parent / "todo-rpg"
    app = host.HcHost()
    initial_rows = app._live_rows() if hasattr(app, "_live_rows") else None
    members = app.team("dev")
    lead = next((m for m in members.values() if m["role"] == "lead"), None)
    if not lead or lead["address"] != app.terminal_id:
        parser.error("run this from the lead's own terminal")
    seats = json.loads((REPO / "policy.json").read_text(encoding="utf-8"))["team_v1"]
    empty = mark_empty_shells(app, members)
    if empty:
        members = {name: empty.get(name, seat) for name, seat in members.items()}
    actions = plan(members, seats, args.keep)
    for name, action in actions.items():
        if action in ("close", "restart") and not args.dry_run:
            reason = "empty-shell" if action == "restart" and members[name].get("empty_shell") else ("retired" if action == "close" else "idle")
            try:
                members[name]["close_expected"] = capture_close_decision(app, members[name], reason, roster_rows=initial_rows)
            except close_gate.CloseRefusal as exc:
                members[name]["close_capture_error"] = f"FAILED: close refused at {exc.field}: {exc.message}"
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError) as exc:
                members[name]["close_capture_error"] = f"FAILED: close evidence unreadable: {exc}"

    close_retry_state = {"used": False}

    def act(name):
        seat, action = members[name], actions[name]
        if args.dry_run or action in ("lead", "cloud", "keep", "busy"):
            if action == "busy" and seat.get("shell_doubt"):
                return "busy: shell proof incomplete; left untouched"
            if action == "busy" and seat.get("wrong_folder"):
                return f"left alone: stands in {seat['cwd']}, expected {seat['wrong_folder']}; see --project and --pod1-project"
            return action
        if seat.get("close_capture_error"):
            return seat["close_capture_error"]
        if action == "clear":
            result = clear(app, seat)
            if not result.startswith("FAILED"):
                settle(seat)
            return result
        return close_seat(app, seat, action, retry_state=close_retry_state)

    # A closed worker sends its Sol an exit note, so close first and clear once the Sols are quiet.
    closing = [n for n, a in actions.items() if a in ("close", "restart")]
    others = [n for n in members if n not in closing]
    results, close_failure = run_closing_actions(closing, act)
    if not close_failure:
        with ThreadPoolExecutor(8) as pool:
            if closing and not args.dry_run:
                time.sleep(3)
            results.update(zip(others, pool.map(act, others)))
    if close_failure:
        for name, result in results.items():
            print(f"{name:18} {members[name]['address']:6} {result}")
        print("close failure: run halted before further seats, clears or mail cancellation")
        return 1
    reset = {n for n, a in actions.items() if n in results and a in ("close", "restart", "clear") and not str(results[n]).startswith("FAILED")}
    gone = {f"dev-{p.name.partition('__')[2]}" for r in say_queue.roots(members) for p in r.glob("dev__*")}
    gone -= set(members) | {"dev-lead"}
    mail = cancel_mail(say_queue.roots(members), reset | gone, args.dry_run)
    for name, result in results.items():
        print(f"{name:18} {members[name]['address']:6} {result}")
    print(f"unsent messages {'to cancel' if args.dry_run else 'cancelled'}: {mail}")
    return int(any(str(r).startswith(("busy", "FAILED")) for r in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
