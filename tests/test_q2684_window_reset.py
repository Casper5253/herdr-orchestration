from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

REPO = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

POLICY = {
    "persistent_opencode_model": "deepseek-v4.1-flash",
    "codex_bin_dir": "~/Documents/Codex/CLI/codex/0.167.0/bin",
    "devin": {
        "enabled": True,
        "allowed_models": ["swe-2-1-xhigh"],
        "models": {"medium": "swe-2-1-xhigh"},
        "promo": {"ends_at": "2099-11-30T10:00:00Z"},
    },
}

CODEX_EMPTY = "› \n\n  gpt-5.2-codex high · 91% context left\n"
DEVIN_EMPTY = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
OPENCODE_EMPTY = "┃  \nBuild · opencode"

FAKE_HOST = r'''
import json, os, sys, time
from pathlib import Path

STATE = Path(os.environ["FAKE_STATE"])
LOG = Path(os.environ["FAKE_LOG"])
state = json.loads(STATE.read_text(encoding="utf-8"))

def log(tool, argv):
    with LOG.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"tool": tool, "argv": argv}) + "\n")

def save():
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

def out(value, code=0):
    print(json.dumps(value, ensure_ascii=True))
    raise SystemExit(code)

def fail(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)

def find(address):
    for term in state["terminals"]:
        if term["address"] == address:
            return term
    return None

def public(term):
    return {k: v for k, v in term.items() if not k.startswith("_")}

def empty_screen(provider):
    if provider == "codex":
        return {"text": "\u203a \n\n  gpt-5.2-codex high \u00b7 91% context left\n", "complete": True, "why": None}
    if provider == "devin":
        return {"text": "\u276d Guide Devin while it works\n" + "\u2500" * 20 + "\nSWE-2 High \u00b7 accept edits", "complete": True, "why": None}
    return {"text": "\u2503  \nBuild \u00b7 opencode", "complete": True, "why": None}

def value_after(argv, flag):
    for i, item in enumerate(argv[:-1]):
        if item == flag:
            return argv[i + 1]
    return None

def all_after(argv, flag):
    result = []
    for i, item in enumerate(argv[:-1]):
        if item == flag:
            result.append(argv[i + 1])
    return result

tool, argv = sys.argv[1], sys.argv[2:]
log(tool, argv)

if tool == "devin":
    out({"families": [{"variants": [{"model_uid": "swe-2-1-xhigh", "cost_tier": "Free"}]}]})

if tool == "hx":
    if argv[:1] == ["seat-free"]:
        role = argv[1] if len(argv) > 1 else ""
        term = None
        for candidate in state["terminals"]:
            labels = candidate.get("labels") or {}
            if labels.get("team") == "dev" and labels.get("role") == role and candidate.get("state") == "live":
                term = candidate
                break
        if term is None:
            out({"free": False, "role": role, "name": "dev-" + role, "reason": "seat not found",
                 "address": None, "pid": None, "session": None, "status": None}, 3)
        count = state.setdefault("_seatFreeCounts", {}).get(role, 0) + 1
        state["_seatFreeCounts"][role] = count
        forced = state.get("seatFreeReasons", {}).get(role)
        if isinstance(forced, list):
            forced = forced[count - 1] if count - 1 < len(forced) else None
        status = (term.get("status") or {}).get("state")
        reason = forced
        if reason is None:
            if status == "working":
                reason = "working"
            elif status == "blocked":
                reason = "blocked"
            elif status not in ("idle", "done"):
                reason = "status " + str(status)
        result = {
            "free": reason is None,
            "role": role,
            "name": term.get("name"),
            "reason": reason,
            "address": term.get("address"),
            "pid": term.get("pid"),
            "session": (term.get("agent_session") or {}).get("value"),
            "status": status,
        }
        hook = state.get("afterFirstSeatFree", {}).get(role) if count == 1 else None
        if hook:
            if "status_state" in hook:
                term["status"]["state"] = hook["status_state"]
            if "pid" in hook:
                term["pid"] = hook["pid"]
            if "session" in hook:
                term["agent_session"] = {"value": hook["session"]}
            save()
        out(result, 0 if result["free"] else 3)
    if argv[:3] == ["muse", "status", "--json"]:
        out(state.get("muse", {"watcher": {"held": True, "pid": 999}, "legacy_tasks": [], "config_ok": True, "credentials": "set"}))
    if argv[:2] == ["devin-rules", "init"] and len(argv) >= 3:
        target = Path(os.environ["USERPROFILE"]) / ".herdr-team" / "state" / argv[2]
        target.mkdir(parents=True, exist_ok=True)
        (target / "config.json").write_text("{}", encoding="utf-8")
        (target / "command-rules.md").write_text("", encoding="utf-8")
        out({})
    if argv[:3] == ["cloud", "worker", "attach"]:
        out({"ok": True})
    fail("unexpected hx invocation: " + " ".join(argv), 3)

if tool == "herdr-app":
    if argv[0] == "ls":
        terms = [{"terminal": t["address"], "pane": t.get("pane")} for t in state["terminals"] if t.get("pane")]
        out({"spaces": [{"id": "sp1", "name": "Leads", "tabs": [{"id": "tb1", "terminals": terms}]}]})
    if argv[0] == "do":
        if len(argv) >= 5 and argv[1] == "terminal.keep":
            term = find(value_after(argv, "--terminal"))
            if term:
                term["pane"] = "p" + term["address"]
                term["place"] = value_after(argv, "--place")
                save()
            out({"pane": "p" + str(value_after(argv, "--terminal")), "terminal": value_after(argv, "--terminal")})
        out({})
    fail("unexpected herdr-app invocation: " + " ".join(argv), 3)

if tool != "hc":
    fail("unknown tool " + tool, 3)

verb = argv[0] if argv else ""
if verb == "ls":
    terms = [public(t) for t in state["terminals"]]
    out({"hidden_finished": 0, "terminals": terms})
if verb == "get":
    target = argv[1] if len(argv) > 1 else ""
    if target in state.get("failGet", []):
        fail("get failed", 1)
    term = find(target)
    if not term:
        fail("no such terminal " + target, 3)
    out(public(term))
if verb == "read":
    target = argv[1] if len(argv) > 1 else ""
    if target in state.get("failRead", []):
        fail("read failed", 1)
    term = find(target)
    if not term:
        fail("no such terminal " + target, 3)
    counts = state.setdefault("_readCounts", {})
    counts[target] = counts.get(target, 0) + 1
    hooks = state.get("afterFirstRead", {})
    if counts[target] == 1 and target in hooks:
        hook = hooks[target]
        if "status_state" in hook:
            term["status"]["state"] = hook["status_state"]
    screen = dict(term.get("_screen") or empty_screen("codex"))
    save()
    out({"text": screen.get("text", ""), "complete": screen.get("complete", True), "how": "screen", "why": screen.get("why")})
if verb == "kill":
    target = argv[1] if len(argv) > 1 else ""
    term = find(target)
    if not term:
        fail("no such terminal " + target, 3)
    if target in state.get("killFail", []):
        fail("kill failed", 1)
    if target not in state.get("killStuck", []):
        term["state"] = "finished"
        term["pane"] = None
        save()
    out({"ok": True})
if verb == "label":
    term = find(argv[1])
    if not term:
        fail("no such terminal " + argv[1], 3)
    for pair in argv[2:]:
        if "=" in pair:
            key, val = pair.split("=", 1)
            term["labels"][key] = val
    save()
    out({})
if verb == "wait":
    out({})
if verb == "run":
    name = value_after(argv, "--name")
    if name in state.get("runFail", []) or name in state.get("runFailOnce", []):
        if name in state.get("runFailOnce", []):
            state["runFailOnce"].remove(name)
            save()
        fail("open failed for " + str(name), 1)
    labels = {}
    for label in all_after(argv, "--label"):
        if "=" in label:
            key, val = label.split("=", 1)
            labels[key] = val
    role = labels.get("role", "")
    provider = state.get("providers", {}).get(role) or state.get("providers", {}).get(name)
    if not provider:
        joined = " ".join(argv)
        provider = "devin" if "devin" in joined else ("opencode" if "opencode" in joined else "codex")
    address = "t" + str(state.get("next", 50))
    state["next"] = state.get("next", 50) + 1
    pid = state.get("next_pid", 5000)
    state["next_pid"] = pid + 1
    created = int(time.time() * 1000) + pid
    command = argv[argv.index("--") + 1:] if "--" in argv else []
    previous = state.get("session_counter", 0) + 1
    state["session_counter"] = previous
    new = {
        "address": address, "name": name, "state": "live", "cwd": value_after(argv, "--cwd"),
        "labels": labels, "status": {"app": provider, "state": "idle"},
        "argv": command, "pid": pid, "created_ms": created, "cols": 120, "rows": 40,
        "pane": None, "agent_session": {"value": "ses-new-" + address + "-" + str(previous)},
        "_screen": empty_screen(provider),
    }
    state["terminals"].append(new)
    save()
    out({"address": address})
fail("unexpected hc invocation: " + " ".join(argv), 3)
'''


def _python():
    if not POWERSHELL:
        pytest.skip("PowerShell is required for the team launcher")
    return POWERSHELL


class Harness:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.project = tmp_path / "project"
        (self.project / ".git").mkdir(parents=True)
        self.home = tmp_path / "home"
        self.state_dir = self.home / ".herdr-team" / "state"
        self.state_dir.mkdir(parents=True)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.local = tmp_path / "localappdata"
        self.local.mkdir()
        self.policy = tmp_path / "policy.json"
        self.policy.write_text(json.dumps(POLICY), encoding="utf-8")
        self.fake = tmp_path / "fake_host.py"
        self.fake.write_text(FAKE_HOST, encoding="utf-8")
        for tool in ("hc", "herdr-app", "hx", "devin"):
            shim = f'@echo off\r\n"{sys.executable}" "{self.fake}" {tool} %*\r\nexit /b %ERRORLEVEL%\r\n'
            (self.bin / f"{tool}.cmd").write_text(shim, encoding="ascii")
        self.recording = tmp_path / "calls.jsonl"
        self.recording.write_text("", encoding="utf-8")
        self.state_file = tmp_path / "state.json"
        self.state = {
            "next": 50, "next_pid": 5000, "session_counter": 0,
            "providers": {"codex": "codex", "devin": "devin", "opencode": "opencode"},
            "terminals": [], "failRead": [], "failGet": [], "killFail": [], "killStuck": [],
            "runFail": [], "runFailOnce": [], "afterFirstRead": {}, "muse": {
                "watcher": {"held": True, "pid": 999}, "legacy_tasks": [], "config_ok": True, "credentials": "set",
            },
        }
        self.add_terminal("t1", "lead-term", "lead", "claude-code", cwd=self.project, pane="p1", pid=1001, session="ses-lead")
        self.add_terminal("t2", "dev-muse", "muse", "codex", cwd=self.project, pane="p2", pid=1002, session="ses-muse", extra={"service": "muse"})
        self.add_worker("t10", "codex", "codex", CODEX_EMPTY, "p10", 1010, "ses-codex-old")
        self.add_worker("t11", "devin", "devin", DEVIN_EMPTY, "p11", 1011, "ses-devin-old")
        self.add_worker("t12", "opencode", "opencode", OPENCODE_EMPTY, "p12", 1012, "ses-opencode-old")
        self.save()

    def add_terminal(self, address, name, role, provider, *, cwd=None, pane=None,
                     pid=1000, session="ses-old", extra=None, screen=None, argv=None,
                     state="live"):
        labels = {"team": "dev", "role": role}
        if extra:
            labels.update(extra)
        if argv is None:
            if provider == "devin":
                argv = ["devin", "--model", "swe-2-1-xhigh", "--permission-mode", "dangerous"]
            elif provider == "opencode":
                argv = ["powershell", "-NoLogo", "-NoExit", "-Command", "opencode -m opencode-go/deepseek-v4.1-flash"]
            elif provider == "codex":
                argv = ["powershell", "-NoLogo", "-NoExit", "-Command", "codex --no-daemon -p trusted-dev"]
            else:
                argv = []
        term = {
            "address": address, "name": name, "state": state, "cwd": str(cwd or self.project),
            "labels": labels, "status": {"app": provider, "state": "idle"}, "argv": argv,
            "pid": pid, "created_ms": pid * 10, "cols": 120, "rows": 40, "pane": pane,
            "agent_session": {"value": session},
        }
        if screen is not None:
            term["_screen"] = dict(screen)
        self.state["terminals"].append(term)
        return term

    def add_worker(self, address, role, provider, screen, pane, pid, session, extra=None):
        return self.add_terminal(
            address, f"dev-{role}", role, provider, pane=pane, pid=pid, session=session,
            extra=extra, screen={"text": screen, "complete": True, "why": None})

    def save(self):
        self.state_file.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self):
        self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        return self.state

    def get_worker(self, role):
        for term in self.load()["terminals"]:
            if term["labels"].get("role") == role and term["state"] == "live":
                return term
        return None

    def calls(self):
        return [json.loads(line) for line in self.recording.read_text(encoding="utf-8").splitlines() if line.strip()]

    def clear_calls(self):
        self.recording.write_text("", encoding="utf-8")

    def run(self, extra=(), env_extra=None, timeout=45):
        self.clear_calls()
        self.save()
        env = os.environ.copy()
        env.update({
            "PATH": str(self.bin) + os.pathsep + env.get("PATH", ""),
            "USERPROFILE": str(self.home), "HOME": str(self.home),
            "HX_POLICY_PATH": str(self.policy), "HX_STATE_DIR": str(self.state_dir),
            "HC_TERMINAL_ID": "t1", "PYTHONIOENCODING": "utf-8",
            "HERDR_TEAM_RESET_TIMEOUT_MS": "1200", "FAKE_STATE": str(self.state_file), "FAKE_LOG": str(self.recording),
            "HX_LEASES_PATH": str(self.state_dir / "leases.json"),
            "LOCALAPPDATA": str(self.local), "APPDATA": str(self.local),
        })
        if env_extra:
            env.update(env_extra)
        cmd = [_python(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(REPO / "team" / "Start-HerdrAppTeam.ps1"), "-Project", str(self.project), "-Structure", "flat", *extra]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return proc.returncode, proc.stdout + proc.stderr, self.calls()

    def write_queued_brief(self, target, message_id="m1", state="pending", expires_at=None):
        folder = self.project / ".hx" / "outbox" / "dev__lead"
        folder.mkdir(parents=True, exist_ok=True)
        rec = {
            "id": message_id, "sender": "dev-lead", "target": target,
            "body": "Read .hx/briefs/Q-1.md", "text": "Read .hx/briefs/Q-1.md",
            "created_at": datetime.now(timezone.utc).isoformat(), "state": state,
            "delivered": False, "expires_at": expires_at,
        }
        (folder / f"{message_id}.json").write_text(json.dumps(rec), encoding="utf-8")


def outcome_lines(output):
    return [line.strip() for line in output.splitlines()
            if line.strip().startswith(("reset ", "refused ", "missing ", "unclear "))]


def seat_free_roles(calls):
    return [c["argv"][1] for c in calls
            if c["tool"] == "hx" and c["argv"][:1] == ["seat-free"] and len(c["argv"]) > 1]


def assert_reset_line(output, role, old):
    lines = [line for line in output.splitlines() if line.startswith(f"reset {role} ")]
    assert len(lines) == 1, output
    line = lines[0]
    assert "composer=empty" in line and "status=idle" in line and "lease=none" in line, line
    assert f"old={old['address']}" in line and "new=t" in line, line
    assert "session=ses-new-" in line, line
    pid = int(line.split("pid=", 1)[1].split()[0])
    assert pid != old["pid"], line
    return line


def killed_addresses(calls):
    return [c["argv"][1] for c in calls if c["tool"] == "hc" and c["argv"][0] == "kill"]


def run_names(calls):
    result = []
    for c in calls:
        if c["tool"] == "hc" and c["argv"][0] == "run":
            for i, item in enumerate(c["argv"]):
                if item == "--name" and i + 1 < len(c["argv"]):
                    result.append(c["argv"][i + 1])
    return result


def test_busy_and_blocked_seats_are_refused_untouched(tmp_path):
    h = Harness(tmp_path)
    state = h.load()
    state["terminals"][2]["status"]["state"] = "working"
    state["terminals"][3]["status"]["state"] = "blocked"
    h.save()
    code, text, calls = h.run(("-Reset", "codex,devin"))
    assert code == 0, text
    assert "refused codex (working)" in text, text
    assert "refused devin (blocked)" in text, text
    assert not killed_addresses(calls)
    assert not run_names(calls)


def test_turn_starting_between_looks_is_refused(tmp_path):
    h = Harness(tmp_path)
    h.state["afterFirstSeatFree"] = {"opencode": {"status_state": "working"}}
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0, text
    assert "refused opencode (working)" in text, text
    assert seat_free_roles(calls) == ["opencode", "opencode"]
    assert not killed_addresses(calls)
    assert not run_names(calls)


def test_seat_changed_between_looks_is_refused(tmp_path):
    h = Harness(tmp_path)
    h.state["afterFirstSeatFree"] = {"opencode": {"pid": 9999}}
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0, text
    assert "refused opencode (seat changed)" in text, text
    assert seat_free_roles(calls) == ["opencode", "opencode"]
    assert not killed_addresses(calls)
    assert not run_names(calls)


def test_draft_queued_brief_lease_and_unreadable_are_refused(tmp_path):
    h = Harness(tmp_path)
    h.state["seatFreeReasons"] = {"codex": "composer has text"}
    code, text, calls = h.run(("-Reset", "codex"))
    assert code == 0 and "refused codex (composer has text)" in text, text
    assert not killed_addresses(calls)

    h = Harness(tmp_path / "queued")
    h.state["seatFreeReasons"] = {"opencode": "queued brief waiting"}
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0 and "refused opencode (queued brief waiting)" in text, text
    assert not killed_addresses(calls)

    h = Harness(tmp_path / "lease")
    h.state["seatFreeReasons"] = {"opencode": "hx lease"}
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0 and "refused opencode (hx lease)" in text, text
    assert not killed_addresses(calls)

    h = Harness(tmp_path / "unreadable")
    h.state["seatFreeReasons"] = {"opencode": "cannot read screen"}
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0 and "refused opencode (cannot read screen)" in text, text
    assert not killed_addresses(calls)


def test_window_that_will_not_close_is_unclear_without_opening_second(tmp_path):
    h = Harness(tmp_path)
    h.state["killStuck"] = ["t12"]
    code, text, calls = h.run(("-Reset", "opencode"), env_extra={"HERDR_TEAM_RESET_TIMEOUT_MS": "150"})
    assert code == 0, text
    assert "unclear opencode (window did not close; repair:" in text, text
    assert "hc kill t12" in text and "-Reset opencode" in text, text
    assert killed_addresses(calls) == ["t12"]
    assert not run_names(calls)
    live = [t for t in h.load()["terminals"] if t["labels"].get("role") == "opencode" and t["state"] == "live"]
    assert len(live) == 1 and live[0]["address"] == "t12"


def test_kill_failure_is_unclear_and_names_repair(tmp_path):
    h = Harness(tmp_path)
    h.state["killFail"] = ["t12"]
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0, text
    assert "unclear opencode (kill failed; repair:" in text, text
    assert "hc kill t12" in text and "-Reset opencode" in text, text
    assert killed_addresses(calls) == ["t12"]
    assert not run_names(calls)
    live = [t for t in h.load()["terminals"] if t["labels"].get("role") == "opencode" and t["state"] == "live"]
    assert len(live) == 1 and live[0]["address"] == "t12"


def test_open_failure_says_missing_and_normal_rerun_repairs(tmp_path):
    h = Harness(tmp_path)
    old = h.get_worker("opencode")
    h.state["runFailOnce"] = ["dev-opencode"]
    code, text, calls = h.run(("-Reset", "opencode"))
    assert code == 0, text
    assert "missing opencode" in text, text
    assert seat_free_roles(calls) == ["opencode", "opencode"]
    assert killed_addresses(calls) == [old["address"]]
    assert not [t for t in h.load()["terminals"] if t["labels"].get("role") == "opencode" and t["state"] == "live"]
    code, text, calls = h.run(())
    assert code == 0, text
    assert seat_free_roles(calls) == []
    repaired = h.get_worker("opencode")
    assert repaired and repaired["address"] != old["address"], text
    assert repaired["pane"], text


def test_all_resets_workers_preserves_role_cwd_argv_make_new_process_and_leave_lead_muse(tmp_path):
    h = Harness(tmp_path)
    before = {role: h.get_worker(role) for role in ("codex", "devin", "opencode")}
    lead_before = next(t for t in h.load()["terminals"] if t["labels"].get("role") == "lead")
    muse_before = next(t for t in h.load()["terminals"] if t["labels"].get("role") == "muse")
    h.state["seatFreeReasons"] = {"opencode": "composer has text"}
    code, text, calls = h.run(("-Reset", "all"))
    assert code == 0, text
    assert "refused opencode (composer has text)" in text, text
    for role in ("codex", "devin"):
        old = before[role]
        assert_reset_line(text, role, old)
        new = h.get_worker(role)
        assert new and new["address"] != old["address"]
        assert new["labels"]["role"] == role and new["cwd"] == old["cwd"] and new["pane"]
        assert new["argv"][0] == old["argv"][0]
        if role == "devin":
            assert "--model" in new["argv"] and new["argv"][new["argv"].index("--model") + 1] == "swe-2-1-xhigh"
        else:
            assert any("codex" in part for part in new["argv"] or "codex" in part for part in old["argv"])
    assert h.get_worker("opencode")["address"] == before["opencode"]["address"]
    assert killed_addresses(calls) == [before["codex"]["address"], before["devin"]["address"]]
    assert run_names(calls) == ["dev-codex", "dev-devin"]
    roles = seat_free_roles(calls)
    assert roles.count("codex") == 3 and roles.count("devin") == 3 and roles.count("opencode") == 1
    lead_after = next(t for t in h.load()["terminals"] if t["address"] == "t1")
    muse_after = next(t for t in h.load()["terminals"] if t["address"] == "t2")
    assert lead_after["state"] == "live" and lead_after["pid"] == lead_before["pid"]
    assert muse_after["state"] == "live" and muse_after["pid"] == muse_before["pid"]
    assert "t1" not in killed_addresses(calls) and "t2" not in killed_addresses(calls)
    assert [line for line in outcome_lines(text) if line.startswith("reset lead ") or line.startswith("reset muse ")] == []


def test_lead_and_muse_are_never_reset_even_named_or_in_all(tmp_path):
    h = Harness(tmp_path)
    lead = next(t for t in h.load()["terminals"] if t["address"] == "t1")
    muse = next(t for t in h.load()["terminals"] if t["address"] == "t2")
    code, text, calls = h.run(("-Reset", "lead,muse"))
    assert code == 0, text
    assert "refused lead (lead is never reset)" in text, text
    assert "refused muse (muse is never reset)" in text, text
    assert seat_free_roles(calls) == []
    assert not killed_addresses(calls) and not run_names(calls)
    assert next(t for t in h.load()["terminals"] if t["address"] == lead["address"])["state"] == "live"
    assert next(t for t in h.load()["terminals"] if t["address"] == muse["address"])["state"] == "live"


def test_dry_run_shows_plan_and_closes_nothing(tmp_path):
    h = Harness(tmp_path)
    old = h.get_worker("codex")
    code, text, calls = h.run(("-Reset", "codex", "-DryRun"))
    assert code == 0, text
    assert seat_free_roles(calls) == ["codex"]
    assert killed_addresses(calls) == [] and run_names(calls) == []
    assert h.get_worker("codex")["address"] == old["address"]
    assert "codex" in text and ("dry-run" in text.lower() or "hc kill t10" in text), text


def test_expired_queued_brief_does_not_block_and_success_proves_new_window(tmp_path):
    h = Harness(tmp_path)
    old = h.get_worker("codex")
    expired = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    h.write_queued_brief("dev-codex", state="queued-busy", expires_at=expired)
    code, text, calls = h.run(("-Reset", "codex"))
    assert code == 0, text
    assert_reset_line(text, "codex", old)
    assert seat_free_roles(calls) == ["codex", "codex", "codex"]
    assert killed_addresses(calls) == [old["address"]]
    assert run_names(calls) == ["dev-codex"]
    assert old["cwd"] == h.get_worker("codex")["cwd"]
