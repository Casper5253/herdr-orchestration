import datetime as dt
import inspect
import json
import os
import sys
import time
from pathlib import Path

import subprocess

import pytest

from hx import pace, say, usage

pytestmark = pytest.mark.pace_hold

NOW = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc)


def _live_windows(short_reset, week_reset, short_used=7.0, week_used=3.0):
    return {
        "primary": {"used_percent": short_used, "window_minutes": 300, "resets_at": int(short_reset.timestamp())},
        "secondary": {"used_percent": week_used, "window_minutes": 10080, "resets_at": int(week_reset.timestamp())},
    }


def test_live_request_waits_at_most_eight_seconds_by_default():
    assert inspect.signature(usage._codex_live_request).parameters["timeout"].default == 8


def test_cached_reading_reports_true_age_and_rechecks_each_window(monkeypatch, tmp_path):
    taken = NOW
    later = NOW + dt.timedelta(seconds=120)
    windows = _live_windows(NOW + dt.timedelta(seconds=60), NOW + dt.timedelta(days=6))
    calls = []

    def request(timeout=8):
        calls.append(timeout)
        return {
            "primary": {"usedPercent": 7.0, "windowDurationMins": 300, "resetsAt": windows["primary"]["resets_at"]},
            "secondary": {"usedPercent": 3.0, "windowDurationMins": 10080, "resetsAt": windows["secondary"]["resets_at"]},
        }

    monkeypatch.setattr(usage, "_codex_live_request", request)
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    usage.clear_codex_live_cache()
    first = usage._codex_live_reading(taken)
    assert first["sample_age_seconds"] == 0

    second = usage._codex_live_reading(later)

    assert len(calls) == 1
    assert second["sample_age_seconds"] == 120
    assert dt.datetime.fromisoformat(second["sampled_at"]) == taken
    assert second["windows"]["primary"]["tag"] == "stale"
    assert second["windows"]["secondary"]["used_percent"] == 3.0
    assert "tag" not in second["windows"]["secondary"]


def test_failed_live_reading_is_negative_cached_for_sixty_seconds(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    usage.clear_codex_live_cache()
    calls = []

    def request(timeout=8):
        calls.append(1)
        raise RuntimeError("silent server")

    monkeypatch.setattr(usage, "_codex_live_request", request)
    for at in (NOW, NOW + dt.timedelta(seconds=30)):
        with pytest.raises(RuntimeError, match="silent server"):
            usage._codex_live_reading(at)
    assert len(calls) == 1
    with pytest.raises(RuntimeError, match="silent server"):
        usage._codex_live_reading(NOW + dt.timedelta(seconds=61))
    assert len(calls) == 2


def test_held_live_lock_waits_for_the_other_process_reading(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    usage.clear_codex_live_cache()
    lock = state / "codex-live-usage.lock"
    lock.write_text(str(os.getpid() + 9999), encoding="utf-8")
    windows = _live_windows(NOW + dt.timedelta(hours=2), NOW + dt.timedelta(days=6))

    def write_cache():
        time.sleep(0.05)
        payload = {"at": NOW.timestamp(), "windows": windows}
        (state / "codex-live-usage.json").write_text(json.dumps(payload), encoding="utf-8")
        lock.unlink()

    import threading
    threading.Thread(target=write_cache).start()
    monkeypatch.setattr(usage, "_codex_live_request", lambda timeout=8: (_ for _ in ()).throw(AssertionError("second process started a reading")))

    reading = usage._codex_live_reading(NOW + dt.timedelta(seconds=1))

    assert reading["windows"]["secondary"]["used_percent"] == 3.0


@pytest.mark.skipif(os.name != "nt", reason="process-tree proof uses Windows taskkill")
def test_pretend_silent_server_process_tree_is_ended(monkeypatch, tmp_path):
    child = tmp_path / "child.pid"
    server = tmp_path / "fake_server.py"
    server.write_text(
        "import subprocess,sys,time\n"
        "from pathlib import Path\n"
        f"p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],creationflags=0x08000000)\n"
        f"Path({str(child)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8")
    exe = tmp_path / "codex.cmd"
    exe.write_text(f'@echo off\r\n"{sys.executable}" "{server}" %*\r\n', encoding="utf-8")
    monkeypatch.setattr(usage.shutil, "which", lambda name: str(exe) if name.startswith("codex") else None)

    started = time.perf_counter()
    with pytest.raises(RuntimeError):
        usage._codex_live_request(timeout=0.2)

    assert time.perf_counter() - started < 3
    deadline = time.time() + 2
    while not child.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert child.exists()
    pid = child.read_text(encoding="ascii").strip()
    deadline = time.monotonic() + 2
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"Synthetic child {pid} still listed after termination"
        listed = subprocess.run(
            ["tasklist", "/FI", "PID eq " + pid], capture_output=True, text=True,
            check=True, timeout=remaining)
        if pid not in listed.stdout:
            break
        time.sleep(0.02)


def _snapshot(codex_used, opencode_month, claude_week, now=NOW):
    return {
        "codex": {"tag": "measured", "rate_limits": {
            "primary": {"used_percent": 3.0, "window_minutes": 300, "resets_at": int((now + dt.timedelta(hours=2)).timestamp())},
            "secondary": {"used_percent": codex_used, "window_minutes": 10080, "resets_at": int((now + dt.timedelta(days=6, hours=12)).timestamp())},
        }},
        "claude": {"tag": "measured", "rate_limits": {
            "five_hour": {"used_percentage": 20.0, "resets_at": int((now + dt.timedelta(hours=2)).timestamp())},
            "seven_day": {"used_percentage": claude_week, "resets_at": int((now + dt.timedelta(days=5)).timestamp())},
        }},
        "opencode": {"tag": "measured", "pool": {"tag": "measured", "windows": {
            "5h": {"utilisation": 0.1, "resets_at": (now + dt.timedelta(hours=2)).isoformat()},
            "7d": {"utilisation": 0.2, "resets_at": (now + dt.timedelta(days=5)).isoformat()},
            "30d": {"utilisation": opencode_month / 100, "resets_at": (now + dt.timedelta(days=7)).isoformat()},
        }}},
        "devin": {"tag": "measured", "promo": {"active": True}},
    }


def test_unified_levels_table():
    policy = {"devin": {"enabled": True, "promo": {"ends_at": "2027-01-01T00:00:00+00:00"}}}
    report = pace.build(_snapshot(3.0, 94.0, 96.0), policy, NOW)
    assert report["pools"]["codex"]["status"] == "go"
    assert report["pools"]["opencode"]["status"] == "hold"
    assert report["pools"]["claude"]["status"] == "hold"

    just_after_reset = pace.build(_snapshot(0.0, 0.0, 0.0), policy, NOW)
    assert {name: just_after_reset["pools"][name]["status"] for name in ("codex", "opencode", "claude")} == {"codex": "go", "opencode": "go", "claude": "go"}

    last_day = pace.build(_snapshot(99.0, 99.0, 99.0), policy, NOW + dt.timedelta(days=4))
    assert "hold" in {last_day["pools"][name]["status"] for name in ("codex", "opencode", "claude")}

    missing = _snapshot(3.0, 94.0, 96.0)
    del missing["opencode"]["pool"]["windows"]["30d"]
    assert pace.build(missing, policy, NOW)["pools"]["opencode"]["status"] != "hold"

    unknown = _snapshot(3.0, 94.0, 96.0)
    unknown["codex"] = {"tag": "unknown", "rate_limits": None}
    assert pace.build(unknown, policy, NOW)["pools"]["codex"]["status"] == "unknown"


def _hold_report(monkeypatch, status):
    monkeypatch.setattr(usage, "load_policy", lambda: {"pace": {"hold_briefs": True}})
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {})
    monkeypatch.setattr(pace, "build", lambda snapshot, policy: {"pools": {
        "codex": {"status": status, "reason": "test"},
        "opencode": {"status": "go"}, "devin": {"status": "free"}, "claude": {"status": "go"}}})


@pytest.mark.parametrize("message,held", [
    (r"New brief: read C:\repo\.hx\briefs\Q-9.md and do exactly that.", True),
    (r"STATUS: done. CHANGED: C:\repo\.hx\briefs\Q-9.md was only a path in the report.", False),
    (r"Urgent correction: read C:\repo\.hx\briefs\Q-9.md and finish the existing task.", False),
    (r"Control: pause Q-9; note C:\repo\.hx\briefs\Q-9.md.", False),
])
def test_hold_stops_only_new_briefs(monkeypatch, message, held):
    _hold_report(monkeypatch, "hold")
    assert say._over_pace("dev-codex", message) is held


@pytest.mark.parametrize("status", ["go", "slow", "unknown"])
def test_go_slow_and_unknown_never_hold_briefs(monkeypatch, status):
    _hold_report(monkeypatch, status)
    assert not say._over_pace("dev-codex", r"New brief: read C:\repo\.hx\briefs\Q-9.md and do exactly that.")


@pytest.mark.skipif(os.name != "nt", reason="cross-process proof uses a Windows codex.cmd shim")
def test_two_processes_share_one_live_reading(tmp_path):
    state = tmp_path / "state"
    bin_dir = tmp_path / "bin"
    state.mkdir()
    bin_dir.mkdir()
    count = tmp_path / "server-count.txt"
    release = tmp_path / "release"
    server = tmp_path / "answering_server.py"
    server.write_text(
        "import json,sys,time\n"
        "from pathlib import Path\n"
        f"Path({str(count)!r}).open('a', encoding='utf-8').write('x'+chr(10))\n"
        f"while not Path({str(release)!r}).exists(): time.sleep(.02)\n"
        "reset=time.time()+7200\n"
        "week=time.time()+6*86400\n"
        "for line in sys.stdin:\n"
        "    try: obj=json.loads(line)\n"
        "    except ValueError: continue\n"
        "    if obj.get('id')==1:\n"
        "        print(json.dumps({'id':1,'result':{}}),flush=True)\n"
        "    elif obj.get('id')==2:\n"
        "        print(json.dumps({'id':2,'result':{'rateLimits':{'primary':{'usedPercent':1,'windowDurationMins':300,'resetsAt':int(reset)},'secondary':{'usedPercent':2,'windowDurationMins':10080,'resetsAt':int(week)}}}}),flush=True)\n",
        encoding="utf-8")
    shim = bin_dir / "codex.cmd"
    shim.write_text(f'@echo off\r\n"{sys.executable}" "{server}" %*\r\n', encoding="utf-8")
    env = dict(os.environ, HX_STATE_DIR=str(state), PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    command = [sys.executable, "-c", "from hx import usage; usage._codex_live_reading()"]
    first = subprocess.Popen(command, cwd=Path.cwd(), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    second = subprocess.Popen(command, cwd=Path.cwd(), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 3
    while not count.exists() and time.time() < deadline:
        time.sleep(.02)
    assert count.exists()
    time.sleep(.2)
    release.write_text("go", encoding="utf-8")
    out1, err1 = first.communicate(timeout=8)
    out2, err2 = second.communicate(timeout=8)
    assert first.returncode == 0, err1.decode(errors="replace")
    assert second.returncode == 0, err2.decode(errors="replace")
    assert len(count.read_text(encoding="utf-8").splitlines()) == 1


def test_slow_successful_live_reading_is_not_discarded_as_future_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    usage.clear_codex_live_cache()
    clock = {"now": 100.0}
    monkeypatch.setattr(usage.time, "monotonic", lambda: clock["now"])

    def request(timeout=8):
        clock["now"] += 6.0
        return {"primary": {"usedPercent": 3.0, "windowDurationMins": 300,
                            "resetsAt": int((NOW + dt.timedelta(hours=2)).timestamp())}}

    monkeypatch.setattr(usage, "_codex_live_request", request)

    reading = usage._codex_live_reading(NOW)

    assert reading["sample_age_seconds"] == 0
    assert reading["windows"]["primary"]["used_percent"] == 3.0
