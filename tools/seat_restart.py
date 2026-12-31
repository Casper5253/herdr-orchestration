"""Restart one idle local v1 builder seat, preserving its identity and pane place.

Usage: seat_restart.py <role> --cwd <folder> [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

from hx import host, team_structure, usage
from hx.say_composer import exact_exit_note, release_exit_note
from tools import team_reset

READY_TIMEOUT_SECONDS = 60.0
NOTE_TIMEOUT_SECONDS = 8.0


def default_runner(argv, timeout=30, **_kwargs):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False, timeout=timeout)


class RunnerHcHost(host.HcHost):
    def __init__(self, runner):
        super().__init__("")
        self.runner = runner

    def _run(self, *args, timeout=30, stdin_text=None, env=None):
        return self.runner(["hc", *args], timeout=timeout, stdin_text=stdin_text, env=env)


def _json(completed, what):
    if completed.returncode != 0:
        raise ValueError(f"{what} failed: {completed.stderr or completed.stdout}")
    try:
        return json.loads(completed.stdout)
    except ValueError as exc:
        raise ValueError(f"{what} returned no JSON") from exc


def _roster(hc):
    """Full live terminal.list rows plus detail agreement; never the lossy hc ls projection."""
    rows = hc._live_rows()
    detailed = []
    for row in rows:
        address = row.get("address")
        detail = hc._detail(address)
        if detail.get("address") != address or detail.get("state") != "live":
            raise ValueError(f"hc get did not return the live terminal {address}")
        for field in ("name", "parent", "cwd", "pid", "created_ms", "generation", "session_id", "turn"):
            if field in row and field in detail and row.get(field) != detail.get(field):
                raise ValueError(f"hc get mismatch for terminal {address}: {field}")
        if _status(row) != _status(detail):
            raise ValueError(f"hc get mismatch for terminal {address}: status")
        detailed.append(row)
    return detailed


def _app_state(runner):
    return _json(runner(["herdr-app", "ls"]), "herdr-app ls")


def _labels(row):
    labels = row.get("labels")
    return labels if isinstance(labels, dict) else {}


def _status(row):
    status = row.get("status")
    if isinstance(status, dict):
        return str(status.get("state") or "unknown")
    return str(status or "unknown")


def _seat_refusal(role, spec, policy):
    if spec.get("slot") or role in {"cloud1", "cloud2"}:
        return "cloud seat restart is refused; use the cloud worker controls"
    coordinator = (policy.get("coordinator") or {}).get("role", "sol-orch")
    leads = {str(policy.get("lead_role", "lead")), str(coordinator), "astra-deep", "sol1", "sol2"}
    if spec.get("kind") == "codex" or role in leads:
        return "Codex lead seat restart is refused"
    return None


def _find_seat(rows, role):
    matches = [row for row in rows if row.get("state") == "live" and _labels(row).get("role") == role]
    if len(matches) != 1:
        raise ValueError(f"{role} needs exactly one live labelled seat, found {len(matches)}")
    return matches[0]


def _find_role(rows, team, role):
    matches = [row for row in rows if row.get("state") == "live" and _labels(row).get("team") == team
               and _labels(row).get("role") == role]
    return matches[0] if len(matches) == 1 else None


def _tab_place(app, address, parent):
    for space in app.get("spaces") or []:
        for tab_index, tab in enumerate(space.get("tabs") or []):
            terminals = tab.get("terminals") or []
            for terminal_index, entry in enumerate(terminals):
                if entry.get("terminal") != address:
                    continue
                same_tab = [str(item.get("terminal")) for item in terminals
                            if item.get("terminal") and item.get("terminal") != address]
                anchor = parent if parent in same_tab else (same_tab[0] if same_tab else parent)
                place = entry.get("place") or entry.get("position") or "tab"
                if place not in {"tab", "right", "down"}:
                    place = "tab"
                return {"space": space.get("id"), "tab": tab.get("id"), "tab_index": tab_index,
                        "terminal_index": terminal_index, "anchor": anchor, "place": place}
    return {"space": None, "tab": None, "tab_index": None, "terminal_index": None,
            "anchor": parent, "place": "tab"}


def _ps_quote(value):
    return str(value).replace("'", "''")


def builder_argv(role, spec, policy, team, home=None):
    """The local builder program, mirroring team/Start-HerdrAppTeam.ps1."""
    home = Path(home) if home else Path.home()
    kind = spec.get("kind")
    if kind == "devin":
        model = ((policy.get("devin") or {}).get("models") or {}).get("medium")
        if not model:
            raise ValueError("policy.devin.models.medium is not set")
        state = team_structure.state_dir() / f"{team}-{role}"
        return ["devin", "--model", str(model), "--config", str(state / "config.json"),
                "--permission-mode", "dangerous", "--export", str(state / "transcript.json")]
    if kind == "opencode":
        model = policy.get("persistent_opencode_model")
        if not isinstance(model, str) or not model:
            raise ValueError("policy.persistent_opencode_model is not set")
        config = _ps_quote(home / ".herdr-team" / "opencode-trusted-dev.jsonc")
        command = (f"$env:OPENCODE_DB=(hx opencode-db {role}); "
                   f"if ($LASTEXITCODE -or -not $env:OPENCODE_DB) {{ throw 'no database for {role}' }}; "
                   f"$env:OPENCODE_CONFIG='{config}'; opencode -m opencode-go/{model}")
        return ["powershell", "-NoLogo", "-NoExit", "-Command", command]
    raise ValueError(f"{role} has unknown builder kind {kind!r}")


def _labels_match(before, after):
    volatile = "herdr.seen"
    left = {key: value for key, value in before.items() if key != volatile}
    right = {key: value for key, value in after.items() if key != volatile}
    return left == right


def _provider(row):
    status = row.get("status")
    if isinstance(status, dict):
        return status.get("app") or row.get("agent")
    return row.get("agent")


def _identity_fields(row):
    status = row.get("status") if isinstance(row.get("status"), dict) else {}
    return {
        "name": row.get("name"),
        "parent": row.get("parent"),
        "cwd": row.get("cwd"),
        "agent": row.get("agent"),
        "provider": _provider(row),
        "status_app": status.get("app"),
        "labels": {key: value for key, value in _labels(row).items() if key != "herdr.seen"},
    }


def _final_detail(hc, address, what):
    try:
        return hc._detail(address)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"final hc get for {what} failed: {exc}") from exc


def _require_final_identity(expected, actual, requested_address, what):
    actual_address = str(actual.get("address") or "")
    if actual_address != requested_address:
        raise ValueError(f"final hc get for {what} returned {actual_address or 'no address'}, not {requested_address}")
    if actual.get("state") != "live":
        raise ValueError(f"final hc get for {what} is not live")
    before = _identity_fields(expected)
    after = _identity_fields(actual)
    changed = [field for field in before if before[field] != after[field]]
    if changed:
        raise ValueError(f"final hc get for {what} changed identity fields: {', '.join(changed)}")


def _require_worker_detail(row, detail, address, role, spec):
    _require_final_identity(row, detail, address, f"{role} seat")
    if detail.get("state") != "live" or _labels(detail).get("role") != role:
        raise ValueError(f"{role} seat changed before restart")
    provider = detail.get("status", {}).get("app") if isinstance(detail.get("status"), dict) else detail.get("agent")
    if provider != spec.get("kind"):
        raise ValueError(f"{role} live seat is {provider or 'unknown'}, not {spec['kind']}")
    status = _status(detail)
    if status == "working":
        raise ValueError(f"{role} is working; restart is refused")
    if status not in {"idle", "done"}:
        raise ValueError(f"{role} is {status}; only an idle or done seat can be restarted")


def _require_parent_detail(parent_row, parent_detail, parent, spec):
    _require_final_identity(parent_row, parent_detail, parent, f"parent {spec['parent']}")
    if parent_detail.get("state") != "live":
        raise ValueError(f"parent {spec['parent']} is not live")


def _require_empty_input(hc, address, role, kind):
    try:
        screen = hc.read_address(address, 60)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{role} input box cannot be proven empty: {exc}") from exc
    if not _ready(screen, kind):
        raise ValueError(f"{role} input box is not visibly empty; restart is refused")



def _parent_proof_value(source, field, source_name):
    if field not in source:
        raise team_reset.close_gate.CloseRefusal(
            field, f"parent proof failed: parent {field} missing in {source_name}")
    value = source[field]
    valid = True
    if field in {"pid", "turn"}:
        valid = type(value) is int and value > 0
    elif field == "created_ms":
        valid = type(value) in {int, float} and value > 0
    if not valid:
        raise team_reset.close_gate.CloseRefusal(
            field, f"parent proof failed: parent {field} unreadable in {source_name}")
    return value


def _parent_close_proof(parent_row, parent_address):
    """Extra close-time proof that the remembered parent is still the same live terminal."""
    def prove(hc, _expected, _snapshot):
        try:
            rows = hc._live_rows()
            matches = [row for row in rows if row.get("address") == parent_address]
            if len(matches) != 1:
                raise ValueError(f"parent roster row count is {len(matches)}")
            fresh_row = matches[0]
            fresh_detail = hc._detail(parent_address)
            _require_final_identity(fresh_row, fresh_detail, parent_address, "parent")
            _require_final_identity(parent_row, fresh_detail, parent_address, "parent")
            for field in ("pid", "created_ms", "turn"):
                original = _parent_proof_value(parent_row, field, "the original decision roster")
                roster_value = _parent_proof_value(fresh_row, field, "the fresh roster")
                detail_value = _parent_proof_value(fresh_detail, field, "the fresh detail")
                if original != roster_value or original != detail_value:
                    raise team_reset.close_gate.CloseRefusal(
                        field, f"parent proof failed: parent {field} changed or roster/detail mismatch")
            original_labels = {k: v for k, v in _labels(parent_row).items() if k != "herdr.seen"}
            fresh_labels = {k: v for k, v in _labels(fresh_detail).items() if k != "herdr.seen"}
            if original_labels != fresh_labels:
                raise ValueError("parent labels changed")
            if fresh_detail.get("state") != "live":
                raise ValueError("parent is not live")
        except team_reset.close_gate.CloseRefusal:
            raise
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            raise team_reset.close_gate.CloseRefusal("parent", f"parent proof failed: {exc}") from exc
    return prove


def _run_argv(role, team, labels, parent, cwd, program):
    argv = ["hc", "run", "--bg", "--outlive-parent", "--parent", parent,
            "--name", f"{team}-{role}", "--cwd", str(cwd)]
    for key, value in labels.items():
        argv += ["--label", f"{key}={value}"]
    return argv + ["--json", "--"] + list(program)


def _checked(runner, argv, what):
    completed = runner(argv, timeout=30)
    if completed.returncode != 0:
        raise RuntimeError(f"{what} failed: {completed.stderr or completed.stdout}")
    return completed


def _wait_closed(hc, address, sleep=time.sleep, monotonic=time.monotonic):
    deadline = monotonic() + 10.0
    while monotonic() < deadline:
        try:
            detail = hc._detail(address)
        except host.TerminalNotFound:
            return True
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            detail = None
        if detail is not None and detail.get("state") != "live":
            return True
        sleep(0.25)
    return False


def _ready(screen, kind):
    if not screen or getattr(screen, "complete", None) is not True:
        return False
    staged = host._composer_text(str(screen), kind, allow_full_devin=True)
    return staged is not None and host._composer_empty(staged, kind)


def _wait_ready(hc, address, kind, sleep=time.sleep, monotonic=time.monotonic):
    deadline = monotonic() + READY_TIMEOUT_SECONDS
    while monotonic() < deadline:
        try:
            if _ready(hc.read_address(address, 60), kind):
                return True
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
        sleep(0.5)
    return False


def _recover(message, run_argv):
    return RuntimeError(f"{message}. Start it by hand with: {shlex.join(str(part) for part in run_argv)}")


def restart(role, cwd, *, dry_run=False, runner=default_runner, policy=None, home=None,
            sleep=time.sleep, monotonic=time.monotonic):
    cwd = Path(cwd).expanduser().resolve()
    if not cwd.is_dir():
        raise ValueError(f"folder does not exist: {cwd}")
    policy = policy if policy is not None else usage.load_policy()
    seats = policy.get("team_v1") or {}
    spec = seats.get(role) if isinstance(seats, dict) else None
    spec = spec if isinstance(spec, dict) else {}
    refusal = _seat_refusal(role, spec, policy)
    if refusal:
        raise ValueError(refusal)
    builders = team_structure.builder_seats(policy)
    if role not in builders:
        raise ValueError(f"{role} is not a restartable local v1 builder seat")
    spec = builders[role]

    hc = RunnerHcHost(runner)
    inventory_provider = getattr(runner, "process_inventory", None) or team_reset.process_inventory
    rows = _roster(hc)
    row = _find_seat(rows, role)
    address = str(row.get("address") or "")
    detail = _final_detail(hc, address, f"{role} seat")
    _require_worker_detail(row, detail, address, role, spec)
    labels = dict(_labels(detail))
    team = str(labels.get("team") or "")
    if not team or labels.get("role") != role:
        raise ValueError(f"{role} seat is missing its team/role labels")

    parent_row = _find_role(rows, team, str(spec["parent"]))
    if parent_row is None:
        raise ValueError(f"parent {spec['parent']} is not live")
    parent = str(detail.get("parent") or "")
    if not parent or parent != str(parent_row.get("address") or ""):
        raise ValueError(f"{role} parent is missing or is not {spec['parent']}")
    parent_detail = _final_detail(hc, parent, f"parent {spec['parent']}")
    _require_parent_detail(parent_row, parent_detail, parent, spec)

    _require_empty_input(hc, address, role, str(spec["kind"]))
    try:
        close_expected = team_reset.capture_close_decision(
            hc, {"address": address}, "idle", roster_rows=rows, inventory_provider=inventory_provider)
    except team_reset.close_gate.CloseRefusal as exc:
        raise ValueError(f"{role} close decision refused at {exc.field}: {exc.message}") from exc

    app = _app_state(runner)
    place = _tab_place(app, address, parent)
    program = builder_argv(role, spec, policy, team, home=home)
    run_argv = _run_argv(role, team, labels, parent, cwd, program)
    init_argv = ["hx", "devin-rules", "init", f"{team}-{role}"] if spec.get("kind") == "devin" else None

    if dry_run:
        if init_argv:
            print(shlex.join(init_argv))
        print(f"hc kill {address}")
        print(shlex.join(str(part) for part in run_argv))
        print(f"herdr-app do terminal.keep --terminal <new-address> --place {place['place']}")
        return {"dry_run": True, "address": None, "run_argv": run_argv, "place": place}

    if init_argv:
        _checked(runner, init_argv, "devin rules initialization")

    close_result = team_reset.close_seat(
        hc, {"address": address, "close_expected": close_expected}, "restart",
        retry_state={"used": False}, inventory_provider=inventory_provider,
        extra_proof=_parent_close_proof(parent_row, parent))
    if str(close_result).startswith("FAILED"):
        raise ValueError(f"could not close {role}: {close_result}")

    if not _wait_closed(hc, address, sleep=sleep, monotonic=monotonic):
        raise RuntimeError(f"old seat {address} did not finish closing; no replacement was started. "
                           f"Inspect it before starting anything by hand.")

    try:
        started = runner(run_argv, timeout=30)
        if started.returncode != 0:
            raise _recover("new seat did not start", run_argv)
        try:
            new_address = str(json.loads(started.stdout).get("address") or "")
        except ValueError:
            new_address = ""
        if not new_address:
            raise _recover("new seat did not return an address", run_argv)
        try:
            new_detail = hc._detail(new_address)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise _recover(f"new seat {new_address} cannot be verified", run_argv) from exc
        if (new_detail.get("state") != "live" or not _labels_match(labels, _labels(new_detail))
                or str(new_detail.get("parent") or "") != parent
                or str(new_detail.get("cwd") or "") != str(cwd)):
            raise _recover(f"new seat {new_address} is missing its remembered labels, parent or folder", run_argv)

        anchor = place.get("anchor")
        if anchor:
            _checked(runner, ["herdr-app", "do", "pane.focus", "--terminal", anchor],
                     f"focus of the remembered tab anchor {anchor}")
        keep = runner(["herdr-app", "do", "terminal.keep", "--terminal", new_address,
                       "--place", place["place"]], timeout=30)
        if keep.returncode != 0:
            raise _recover(f"new seat {new_address} is missing its remembered app place", run_argv)

        if not _wait_ready(hc, new_address, str(spec["kind"]), sleep=sleep, monotonic=monotonic):
            raise _recover(f"new seat {new_address} did not reach a ready input screen", run_argv)

        parent_member = host.hc_member(parent_detail)
        expected_prefix = f"<hc>{address} {detail.get('name')} exited (exit "
        note_deadline = monotonic() + NOTE_TIMEOUT_SECONDS
        note_state = "absent"
        while monotonic() < note_deadline:
            note_state = "absent"
            try:
                parent_screen = hc.read_address(parent, 0)
                visible_note = exact_exit_note(parent_screen, title=parent_member.get("title"))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                visible_note = None
            if visible_note and visible_note.startswith(expected_prefix):
                note_state = release_exit_note(hc, parent_member, screen=parent_screen)
                if note_state != "absent":
                    break
            sleep(0.25)
        if note_state != "released":
            raise _recover(f"new seat {new_address} is ready but its exit note was not released", run_argv)
        return {"dry_run": False, "address": new_address, "run_argv": run_argv, "place": place}
    except RuntimeError as exc:
        if "Start it by hand with:" in str(exc):
            raise
        raise _recover(f"restart incomplete after closing {address}: {exc}", run_argv) from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise _recover(f"restart incomplete after closing {address}: {exc}", run_argv) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role")
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = restart(args.role, args.cwd, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if result["address"]:
        print(result["address"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
