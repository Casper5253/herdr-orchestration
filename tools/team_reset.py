"""Give every team seat a clean start: kickoff step 1.

Run from the lead's own terminal. Usage: team_reset.py [--dry-run] [--keep ROLE ...]
- closes seats that are not in policy.json team_v1 (extra Astra sessions)
- closes local seats that stand in the wrong folder, so the launcher starts them again
- clears every other idle local seat and proves it on its screen
- cancels unsent messages to those seats; messages to the lead are kept
- never touches a cloud seat: /clear there opens a paid session
- leaves a working seat alone, names it and exits 1
Then run Start-HerdrAppTeam.ps1 to start what is missing.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from hx import context, host, ledger, reset_proof, say_outbox, say_queue  # noqa: E402

IDLE = {"idle", "done"}
CLEAR = reset_proof.CLEAR_COMMANDS
POD1_REPO = "todo-rpg"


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
        elif seat["status"] not in IDLE:
            action = "busy"
        elif spec is None:
            action = "close"
        elif Path(seat["cwd"]).resolve() != home(role, spec):
            action = "restart"
        else:
            action = "clear"
        actions[name] = action
    return actions


def home(role, spec):
    pod1 = role == "sol1" or str(spec.get("pod")) == "1"
    return (REPO.parent / POD1_REPO if pod1 else REPO).resolve()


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
        for path in root.glob("*/*.json"):
            record = say_outbox._read_record(path)
            if not record or record.get("target") not in names:
                continue
            waiting = record.get("receipt") in ("queued", "staged", "awaiting-input")
            state = say_outbox._record_state(record)
            if state in say_outbox.FINISHED_STATES or not (state in say_outbox.RETRYABLE_STATES or waiting):
                continue
            count += 1
            if not dry_run:
                say_outbox._write_state(path, "cancelled", history_extra="team reset")
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep", nargs="*", default=[], metavar="ROLE")
    args = parser.parse_args(argv)
    app = host.HcHost()
    members = app.team("dev")
    lead = next((m for m in members.values() if m["role"] == "lead"), None)
    if not lead or lead["address"] != app.terminal_id:
        parser.error("run this from the lead's own terminal")
    seats = json.loads((REPO / "policy.json").read_text(encoding="utf-8"))["team_v1"]
    actions = plan(members, seats, args.keep)

    def act(name):
        seat, action = members[name], actions[name]
        if args.dry_run or action in ("lead", "cloud", "keep", "busy"):
            return action
        if action == "clear":
            result = clear(app, seat)
            if not result.startswith("FAILED"):
                settle(seat)
            return result
        app._run("keep", seat["address"], "--off")
        done = app._run("kill", seat["address"]).returncode == 0
        return {"close": "closed", "restart": "closed, wrong folder"}[action] if done else "FAILED: kill"

    # A closed worker sends its Sol an exit note, so close first and clear once the Sols are quiet.
    closing = [n for n, a in actions.items() if a in ("close", "restart")]
    others = [n for n in members if n not in closing]
    with ThreadPoolExecutor(8) as pool:
        results = dict(zip(closing, pool.map(act, closing)))
        if closing and not args.dry_run:
            time.sleep(3)
        results.update(zip(others, pool.map(act, others)))
    reset = {n for n, a in actions.items() if a in ("close", "restart", "clear") and not results[n].startswith("FAILED")}
    gone = {f"dev-{p.name.partition('__')[2]}" for r in say_queue.roots(members) for p in r.glob("dev__*")}
    gone -= set(members) | {"dev-lead"}
    mail = cancel_mail(say_queue.roots(members), reset | gone, args.dry_run)
    for name, result in results.items():
        print(f"{name:18} {members[name]['address']:6} {result}")
    print(f"unsent messages {'to cancel' if args.dry_run else 'cancelled'}: {mail}")
    return int(any(r == "busy" or r.startswith("FAILED") for r in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
